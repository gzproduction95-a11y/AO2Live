import argparse
from functools import partial
from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
import signal
import sys
from tempfile import TemporaryDirectory

from . import __version__
from .audio import ANY_CHANNEL_LAYOUT, CODECS, check_wav, render_stems
from .importer import FCPXML_SUFFIXES, check_intervals, load_timeline
from .media import ConversionError, name_key, safe_name
from .timeline import Time, Timecode, json_value
from .video import H264_ENCODERS, check_video, picture, render_picture, select_picture

REPORT = "Conversion_Report.json"
RATES = ("44100", "48000", "88200", "96000", "192000", "source")
CANCEL_SIGNALS = {signal.SIGINT, signal.SIGTERM}


class Parser(argparse.ArgumentParser):
    def error(self, message):
        raise ConversionError(message)


def parser():
    root = Parser(prog="sessionconvert", description="Offline AAF, OMF and FCPXML session conversion")
    root.add_argument("--version", action="version", version=__version__)
    root.add_argument("--job", metavar="FILE", help="Read a conversion job from JSON")
    commands = root.add_subparsers(dest="command", required=True)
    for name in ("inspect", "validate", "relink", "convert"):
        sub = commands.add_parser(name)
        sub.add_argument("inputs", nargs="+", type=Path)
        sub.add_argument("--json", action="store_true", help="Output machine-readable JSON (default)")
        sub.add_argument("--progress-json", action="store_true", help="Write progress events as JSON lines to stderr")
        sub.add_argument("--media-root", action="append", type=Path, default=[])
        sub.add_argument("--relink-map", type=Path, help="JSON object mapping reported locators to exact local files")
        sub.add_argument("--no-recursive", action="store_true")
        sub.add_argument("--fcpx-project", action="append", default=[], metavar="[INPUT=]ID",
                         help="Select a project ID returned by inspect. For batches, prefix the ID with INPUT=.")
        if name == "inspect":
            sub.add_argument("--video", type=Path, help="Also read metadata from one optional reference movie")
    convert = commands.choices["convert"]
    convert.add_argument("--output", type=Path, required=True)
    convert.add_argument("--export", choices=("stems", "als", "stems,als", "als,stems"), default="stems")
    convert.add_argument("--sample-rate", choices=RATES, default="48000")
    convert.add_argument("--bit-depth", choices=tuple(CODECS), default="24")
    convert.add_argument("--stems-mode", choices=("pre-fader", "post-fader"), default="pre-fader",
                         help="Apply source track gain, pan and mute in Post-Fader mode")
    convert.add_argument("--stems-channels", choices=("preserve", "split-lr"), default="preserve",
                         help="Keep stereo WAVs or export separate mono L/R files")
    convert.add_argument("--als-channels", choices=("preserve", "split-lr"), default="preserve",
                         help="Keep stereo clips or create separate mono L/R tracks in the Live project")
    convert.add_argument("--video", type=Path)
    convert.add_argument("--audio-only", action="store_true",
                         help="Export audio while leaving source picture out")
    sync = convert.add_mutually_exclusive_group()
    sync.add_argument("--video-offset", type=int, help="Reference start in video frames relative to the project start")
    sync.add_argument("--video-timecode", help="SMPTE label of the reference's first frame")
    convert.add_argument("--video-format", choices=("auto", "mov-h264", "mov-prores-proxy", "mp4-h264"),
                         default="auto")
    convert.add_argument("--h264-encoder", choices=("auto", *H264_ENCODERS), default="auto",
                         help="Encoder to use when re-encoding video to H.264")
    convert.add_argument("--keep-video-audio", action="store_true")
    convert.add_argument("--origin", choices=("project", "video", "earliest"), default="project")
    convert.add_argument("--origin-timecode", help="SMPTE label for the output time origin")
    convert.add_argument("--tempo", type=Time, default=Time(120))
    convert.add_argument("--als-template", type=Path)
    convert.add_argument("--accept-dry-audio", action="store_true",
                         help="Export FCPXML audio with the unsupported audio effects listed by inspect omitted")
    check = commands.add_parser("verify")
    check.add_argument("paths", nargs="+", type=Path)
    check.add_argument("--json", action="store_true")
    check.add_argument("--progress-json", action="store_true", help="Write progress events as JSON lines to stderr")
    return root


def read_overrides(path):
    if not path:
        return {}
    values = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(values, dict) or any(not isinstance(value, str) for value in values.values()):
        raise ConversionError("A relink map must be a JSON object with local file paths as values.")
    return {key: (path.parent / value).resolve() for key, value in values.items()}


def origin_for(timeline, shots, args):
    earliest_audio = min((clip.start for track in timeline.tracks for clip in track.clips), default=None)
    earliest_video = min((shot.start for shot in shots), default=None)
    candidates = [value for value in (earliest_audio, earliest_video) if value is not None]
    if not candidates:
        raise ConversionError("The selected project has no enabled audio clips to convert.")
    if args.origin_timecode:
        if not timeline.timecode or args.origin != "project":
            raise ConversionError("A custom origin needs known project timecode and no other origin selection.")
        base = timeline.timecode
        requested = Timecode.parse(args.origin_timecode, base.rate)
        if requested.drop != base.drop:
            raise ConversionError("Custom and project timecode counting modes differ.")
        origin = base.position + requested.time - base.time
    elif args.origin == "earliest":
        origin = min(candidates)
    elif args.origin == "video":
        if earliest_video is None:
            raise ConversionError("Video origin selected, but the session has no reference video.")
        origin = earliest_video
    else:
        origin = timeline.start
    if origin > min(candidates):
        raise ConversionError("The chosen output origin would cut existing material. Choose an earlier origin.")
    return origin


def report_file(output, name):
    relative = Path(name)
    if relative.is_absolute() or ".." in relative.parts:
        raise ConversionError(f"Invalid output path in report: {name}")
    result = (output / relative).resolve()
    if not result.is_relative_to(output.resolve()) or not result.is_file():
        raise ConversionError(f"Report points to a missing or external file: {name}")
    return result


def verify_media_contents(output, names, report, *, collect):
    expected = report.get("media_sha256")
    if not collect and "media_sha256" not in report:
        return {}
    if not collect and (not isinstance(expected, dict) or set(expected) != names):
        raise ConversionError("Output media list differs from the recorded checksums.")
    checksums = {}
    for name in sorted(names):
        digest = sha256()
        with report_file(output, name).open("rb") as handle:
            for block in iter(lambda: handle.read(1024 * 1024), b""):
                digest.update(block)
        checksum = digest.hexdigest()
        if collect:
            checksums[name] = checksum
        elif checksum != expected[name]:
            raise ConversionError(f"Media content differs from the recorded checksum: {name}")
    result = {"media_integrity": {"algorithm": "sha256", "files": len(names)}}
    if collect:
        result["media_sha256"] = checksums
    return result


def verify_output(path, *, collect_media=False):
    if path.is_file() and path.suffix.lower() == ".als":
        from .als import verify_als

        return {"status": "pass", **verify_als(path)}
    report = json.loads((path / REPORT).read_text(encoding="utf-8"))
    outputs = report["outputs"]
    video = outputs.get("video")
    if video:
        check_video(report_file(path, video["path"]), Time(video["frame_rate"]), video["frames"])
    if report["mode"] == "als":
        from .als import verify_als

        als_report = outputs["als"]
        set_info = verify_als(report_file(path, als_report["path"]))
        for parameter in ("volume", "pan"):
            key = f"track_{parameter}_automation"
            if key in als_report and set_info[key] != als_report[key]:
                raise ConversionError(f"ALS {parameter} automation differs from the conversion report.")
        checked_dry = set()
        media_paths = set(set_info["media_paths"])
        for clip in als_report.get("rendered_clips", ()):
            dry = clip["original_media"], clip["original_size"]
            if dry not in checked_dry:
                if report_file(path, dry[0]).stat().st_size != dry[1]:
                    raise ConversionError(f"Retained original media has changed: {dry[0]}")
                checked_dry.add(dry)
                media_paths.add(dry[0])
        if "reference_video_in_arrangement" in report:
            has_video_clip = report["reference_video_in_arrangement"]
            expected = video["path"] if video and has_video_clip else None
            if bool(set_info["reference_video"]) != has_video_clip or set_info["reference_video"] != expected:
                raise ConversionError("ALS reference video differs from the conversion report.")
        if video:
            media_paths.add(video["path"])
        integrity = verify_media_contents(path, media_paths, report, collect=collect_media)
        return {"status": "pass", "mode": "als", "directory": str(path), "video": bool(video), **integrity}
    if report["mode"] != "stems":
        raise ConversionError(f"Unknown report mode: {report['mode']}")
    stems = outputs["stems"]
    if not stems or len(stems) != report.get("stem_count", report["track_count"]):
        raise ConversionError("Output stem count differs from the report.")
    paths = {item["path"] for item in stems}
    if len(paths) != len(stems):
        raise ConversionError("More than one stem references the same output file.")
    for stem in stems:
        check_wav(report_file(path, stem["path"]), report["sample_rate"], report["audio_frames"],
                  stem["channels"], report["bit_depth"], stem.get("channel_layout", ANY_CHANNEL_LAYOUT))
    if video:
        paths.add(video["path"])
    integrity = verify_media_contents(path, paths, report, collect=collect_media)
    return {"status": "pass", "mode": "stems", "directory": str(path),
            "stems": len(stems), "video": bool(video), **integrity}


def portable_timeline(timeline):
    data = json_value(timeline)
    data["duration"] = str(timeline.end - timeline.start)
    data["timecode_label"] = timeline.timecode.label if timeline.timecode else None
    for key, source in data["sources"].items():
        timecode = timeline.sources[key].timecode
        source["timecode_label"] = timecode.label if timecode else None
        if source["embedded"]:
            source["path"] = None  # scratch files exist only while the importer is open
    for shot, original in zip(data["shots"], timeline.shots):
        shot["timecode_label"] = original.timecode.label if original.timecode else None
        if shot["embedded"]:
            shot["path"] = None
    return data


def progress_event(args, path, phase, *, mode=None, done=0, total=0):
    if args.progress_json:
        event = {"phase": phase, "input": str(path), "mode": mode, "done": done, "total": total}
        print(json.dumps(event, ensure_ascii=False), file=sys.stderr, flush=True)


def publish_output(staged, destination, record):
    # Commit the directory and its result before a pending cancellation can unwind the job.
    previous = signal.pthread_sigmask(signal.SIG_BLOCK, CANCEL_SIGNALS)
    try:
        destination.mkdir()
        try:
            os.rename(staged, destination)
        except OSError:
            destination.rmdir()
            raise
        record()
    finally:
        signal.pthread_sigmask(signal.SIG_SETMASK, previous)


def batch_output_name(timeline, project, used_names):
    base = safe_name(timeline.name)
    if name_key(base) in used_names:
        stem = safe_name(project.stem)
        base = stem
        number = 2
        while name_key(base) in used_names:
            suffix = f" ({number})"
            base = stem[:56 - len(suffix)] + suffix
            number += 1
    used_names.add(name_key(base))
    return base


def convert_one(project, timeline, args, scratch, *, output_name=None, export_results=None):
    roots = args.output.resolve()
    if output_name is None:
        output_name = safe_name(timeline.name)
    modes = args.export.split(",")
    shot_source = args.video.resolve(strict=True) if args.video else None
    if not shot_source and (args.video_offset is not None or args.video_timecode):
        raise ConversionError("Video synchronization options require --video.")
    if shot_source and len(args.inputs) > 1:
        raise ConversionError("A manual reference video applies to only one input at a time.")
    if args.audio_only and (shot_source or args.keep_video_audio or args.origin == "video"):
        raise ConversionError("--audio-only cannot be combined with a reference video or video origin.")
    if args.audio_only:
        shots, frame_rate, sync_basis = (), None, None
    else:
        shots, frame_rate, sync_basis = select_picture(timeline, shot_source, args.video_offset, args.video_timecode)
    missing = [item for item in timeline.unresolved
               if item["kind"] != "video" or not (shot_source or args.audio_only)]
    if missing or any(shot.path is None for shot in shots):
        return {"status": "Failed", "error": "Some referenced media is missing, ambiguous, invalid, or unsupported.",
                "unresolved": missing, "warnings": timeline.warnings}
    source_picture_issues = [item for item in timeline.unresolved if item["kind"] == "video"]
    if shot_source:
        video_source = {"kind": "reference", "name": shot_source.name}
    elif shots:
        video_source = {"kind": "picture_track", "format": timeline.format,
                        "files": sorted({shot.name for shot in shots})}
    else:
        video_source = None
    origin = origin_for(timeline, shots, args)
    end = max([timeline.end, *(shot.start + shot.length for shot in shots)])
    roots.mkdir(parents=True, exist_ok=True)
    picture_cache = scratch / "reference-picture"
    picture_result = picture_error = None

    emit = partial(progress_event, args, project)

    def aligned_picture(mode):
        nonlocal picture_result, picture_error
        if not shots:
            return None
        if picture_result is None and picture_error is None:
            emit("picture", mode=mode)
            picture_cache.mkdir()
            try:
                picture_result = render_picture(shots, frame_rate, origin, end, args.video_format,
                                                args.keep_video_audio, picture_cache, h264_encoder=args.h264_encoder)
            except ConversionError as exc:
                picture_error = str(exc)
        if picture_error is not None:
            raise ConversionError(picture_error)
        return picture_cache / picture_result["path"]

    results = {} if export_results is None else export_results
    source_timecodes = {
        "audio": {source.id: {"name": source.name, "timecode": source.timecode, "label": source.timecode.label}
                  for source in timeline.sources.values() if source.timecode},
        "picture": [{"name": name, "timecode": timecode, "label": timecode.label}
                    for name, timecode in dict.fromkeys((shot.name, shot.timecode)
                                                      for shot in timeline.shots if shot.timecode)],
    }
    for mode in modes:
        suffix = "Stems" if mode == "stems" else "Ableton"
        destination = roots / f"{output_name}_{suffix}"
        if destination.exists() or destination.is_symlink():
            results[mode] = {"status": "Failed", "error": f"Output already exists: {destination}"}
            continue
        warnings = list(timeline.warnings)
        approved_dry_audio = args.accept_dry_audio and any(
            issue["severity"] == "dry_audio" for issue in timeline.issues)
        if approved_dry_audio:
            warnings.append("The approved dry-audio export leaves out the effects listed in the conversion report.")
        if args.audio_only and (timeline.shots or source_picture_issues):
            warnings.append("Source picture was left out by --audio-only.")
        with TemporaryDirectory(prefix=".sessionconvert-", dir=roots) as stage:
            staged = Path(stage)
            report = {
                "engine_version": __version__, "status": "Success", "mode": mode,
                "source_file": project.name, "source_format": timeline.format, "source_version": timeline.version,
                "source_sample_rate": timeline.source_rate, "source_frame_rate": timeline.frame_rate,
                "timecode": timeline.timecode, "source_media_timecodes": source_timecodes,
                "origin": origin, "duration": end - origin,
                "track_count": len(timeline.tracks), "clip_count": sum(len(track.clips) for track in timeline.tracks),
                "extracted_media": len({source.path for source in timeline.sources.values() if source.embedded}),
                "extracted_picture_sources": len({shot.path for shot in shots if shot.embedded}),
                "source_picture_issues": source_picture_issues,
                "missing_media": len(missing), "video_present": bool(shots), "video_sync": sync_basis,
                "video_source": video_source,
                "audio_only_requested": args.audio_only,
                "video_start_from_origin": min((shot.start - origin for shot in shots), default=None),
                "warnings": warnings,
            }
            if timeline.format == "FCPXML":
                report["issues"] = timeline.issues
                report["dry_audio_accepted"] = approved_dry_audio
                def audio_reference(source):
                    if source.channel_sources:
                        return {"source": source.name, "channels": [
                            audio_reference(timeline.sources[member]) for member in source.channel_sources]}
                    return {"source": source.name, "audio_stream": source.audio_stream, "channel": source.channel,
                            "original": source.original}

                report["audio_tracks"] = [
                    {"name": track.name, "channels": track.channels, "clips": [
                        {"name": clip.name, **audio_reference(timeline.sources[clip.source]),
                         "position": clip.start, "offset": clip.offset, "duration": clip.length}
                        for clip in track.clips]}
                    for track in timeline.tracks
                ]
            mixer_parameters = ("volume", "pan", "mute")
            unknown_mixer = {track.id: [field for field in mixer_parameters if getattr(track, field) is None]
                             for track in timeline.tracks}
            report["unknown_track_mixer_parameters"] = {key: value for key, value in unknown_mixer.items() if value}
            report["unmapped_track_parameters"] = ["pan_automation", "mute_automation"]
            try:
                if mode == "stems":
                    rate = timeline.source_rate if args.sample_rate == "source" else int(args.sample_rate)
                    if not rate:
                        raise ConversionError("No unique source sample rate was established.")
                    post_fader = args.stems_mode == "post-fader"
                    report["stems_mode"] = args.stems_mode
                    report["stems_channels"] = args.stems_channels
                    if not post_fader:
                        report["unmapped_track_parameters"].extend((*mixer_parameters, "volume_automation"))
                    elif report["unknown_track_mixer_parameters"]:
                        warnings.append("Post-fader used unity, center, or unmuted defaults where source mixer metadata is unknown.")
                    track_progress = partial(emit, "stems", mode=mode)
                    track_progress(done=0, total=len(timeline.tracks))
                    stems = render_stems(timeline, origin, end, rate, args.bit_depth, staged, scratch,
                                         post_fader=post_fader, split_stereo=args.stems_channels == "split-lr",
                                         track_progress=track_progress)
                    for item in stems:
                        if "warning" in item:
                            warnings.append(item["warning"])
                        elif item["clipping_risk"]:
                            warnings.append(f"Integer clipping risk in {item['path']}.")
                    stems = [item for item in stems if "path" in item]
                    report.update(sample_rate=rate, bit_depth=args.bit_depth, audio_frames=stems[0]["frames"],
                                  stem_count=len(stems),
                                  resampled=any(source.sample_rate not in (None, rate)
                                                for source in timeline.sources.values()))
                    audio_time = Time(report["audio_frames"], rate)
                    report["audio_time_quantization_error"] = audio_time - (end - origin)
                    aligned = aligned_picture(mode)
                    video = None
                    if aligned:
                        shutil.copyfile(aligned, staged / aligned.name)
                        video = picture_result
                        video_time = Time(video["frames"], Time(video["frame_rate"]))
                        report["video_minus_audio_duration"] = video_time - audio_time
                    report["outputs"] = {"stems": stems, "video": video}
                else:
                    from .als import write_als

                    report["als_channels"] = args.als_channels
                    aligned = None
                    try:
                        aligned = aligned_picture(mode)
                    except ConversionError as exc:
                        if timeline.format == "FCPXML" and shot_source:
                            raise
                        warnings.append(f"Could not collect the aligned reference picture: {exc}")
                    track_progress = partial(emit, "ableton", mode=mode)
                    track_progress(done=0, total=len(timeline.tracks))
                    als = write_als(timeline, origin, args.tempo, staged, scratch,
                                    template=args.als_template, reference_video=aligned,
                                    split_stereo=args.als_channels == "split-lr", track_progress=track_progress)
                    warnings.extend(als["warnings"])
                    video = {**picture_result, "path": als["reference_video"]} if aligned else None
                    report["structural_changes"] = als.get("structural_changes", [])
                    report["reference_video_in_arrangement"] = bool(als["reference_video"])
                    report["outputs"] = {"als": als, "video": video}
                if warnings or mode == "als":
                    report["status"] = "Partial Success"
                (staged / REPORT).write_text(json.dumps(json_value(report), ensure_ascii=False, indent=2) + "\n",
                                             encoding="utf-8")
                emit("verify", mode=mode)
                report["verification"] = verify_output(staged, collect_media=True)
                report["media_sha256"] = report["verification"].pop("media_sha256")
                report["verification"]["directory"] = str(destination)
                (staged / REPORT).write_text(json.dumps(json_value(report), ensure_ascii=False, indent=2) + "\n",
                                             encoding="utf-8")
                outcome = {"status": report["status"], "directory": str(destination), "warnings": warnings}
                publish_output(staged, destination, partial(results.__setitem__, mode, outcome))
            except (ConversionError, OSError, ValueError) as exc:
                results[mode] = {"status": "Failed", "error": str(exc)}
    states = {item["status"] for item in results.values()}
    status = states.pop() if len(states) == 1 else "Partial Success"
    result = {"status": status, "exports": results}
    if timeline.format == "FCPXML":
        result["audio_only"] = not shots
        result["issues"] = timeline.issues
    return result


def fcpxml_selections(inputs, values):
    xml_paths = {path.resolve() for path in inputs if path.suffix.lower() in FCPXML_SUFFIXES}
    selected = {}
    for value in values:
        path, marker, identifier = value.rpartition("=")
        if not marker and len(xml_paths) == 1:
            project = next(iter(xml_paths))
        elif marker and Path(path).resolve() in xml_paths:
            project = Path(path).resolve()
        else:
            raise ConversionError("--fcpx-project needs an unambiguous FCPXML input. Use INPUT=ID for batches.")
        if not identifier or project in selected:
            raise ConversionError("Provide one FCPXML project ID per input.")
        selected[project] = identifier
    return selected


def run(args, results=None):
    results = [] if results is None else results
    if args.command == "verify":
        for path in args.paths:
            progress_event(args, path, "verify")
            results.append(guard(path, lambda: verify_output(path)))
            progress_event(args, path, "finished")
        return results
    roots = [path.resolve(strict=True) for path in args.media_root]
    if any(not root.is_dir() for root in roots):
        raise ConversionError("Every --media-root must be a local directory.")
    overrides = read_overrides(args.relink_map)
    selections = fcpxml_selections(args.inputs, args.fcpx_project)
    used_names = set()
    active = None
    try:
        for project in args.inputs:
            exports = {}
            active = (len(results), project, exports)
            progress_event(args, project, "read")

            def execute():
                with TemporaryDirectory(prefix="sessionconvert-") as folder:
                    scratch = Path(folder).resolve()
                    fcpx = project.suffix.lower() in FCPXML_SUFFIXES
                    selection = selections.get(project.resolve()) if fcpx else None
                    if fcpx:
                        from .fcpxml_import import list_fcpxml_projects

                        choices = list_fcpxml_projects(project)
                        if len(choices) > 1 and selection is None:
                            return {"status": "Needs Project Selection" if args.command == "inspect" else "Failed",
                                    "fcpx_projects": choices}
                    timeline = load_timeline(project, scratch, roots, overrides, not args.no_recursive,
                                             fcpx_project=selection)
                    blocked = any(item["severity"] == "blocking" for item in timeline.issues)
                    dry_audio = any(item["severity"] == "dry_audio" for item in timeline.issues)
                    if fcpx and args.command == "convert" and (blocked or (dry_audio and not args.accept_dry_audio)):
                        return {"status": "Failed", "issues": timeline.issues, "unresolved": timeline.unresolved,
                                "requires_dry_audio": dry_audio and not blocked,
                                "error": ("Unsupported edits prevent accurate audio conversion." if blocked else
                                          "Review the listed audio effects before exporting dry audio.")}
                    if not any(track.clips for track in timeline.tracks):
                        if args.command != "inspect" or not blocked:
                            raise ConversionError("The selected project has no enabled audio clips to convert.")
                    if args.command in ("convert", "validate") and not any(
                            item["kind"] == "audio" for item in timeline.unresolved) and not blocked:
                        check_intervals(timeline)
                    if args.command == "convert":
                        if not args.progress_json:
                            print(f"Converting {project.name}", file=sys.stderr)
                        name = batch_output_name(timeline, project, used_names)
                        return convert_one(project, timeline, args, scratch, output_name=name, export_results=exports)
                    status = ("Failed" if timeline.unresolved or blocked else
                              "Partial Success" if timeline.warnings or dry_audio else "Success")
                    if args.command == "relink":
                        return {"status": status, "unresolved": timeline.unresolved,
                                "links": {source.original: source.path for source in timeline.sources.values()
                                          if source.original and source.path and not source.embedded},
                                "warnings": timeline.warnings, "issues": timeline.issues}
                    result = {"status": status, "timeline": portable_timeline(timeline)}
                    if fcpx:
                        result["issues"] = timeline.issues
                        result["requires_dry_audio"] = dry_audio and not blocked
                        result["audio_only"] = not (args.command == "inspect" and args.video)
                    if args.command == "inspect" and args.video:
                        try:
                            source = picture(args.video)
                        except ConversionError as exc:
                            result["reference_video_error"] = str(exc)
                            if status != "Failed":
                                result["status"] = "Partial Success"
                        else:
                            result["reference_video"] = {"path": source.path, "frame_rate": source.rate,
                                                         "duration": source.length, "timecode": source.timecode}
                    return result
            results.append(guard(project, execute))
            progress_event(args, project, "finished")
    except KeyboardInterrupt:
        if active is not None:
            index, project, exports = active
            published = {mode: item for mode, item in exports.items() if "directory" in item}
            if index == len(results) and published:
                results.append({"input": str(project), "status": "Cancelled", "exports": published})
        raise
    return results


def guard(path, operation):
    try:
        return {"input": str(path), **operation()}
    except (ConversionError, OSError, ValueError, KeyError, TypeError) as exc:
        return {"input": str(path), "status": "Failed", "error": str(exc) or type(exc).__name__}


def _interrupt(signum, frame):
    raise KeyboardInterrupt


def job_arguments(argv):
    if not argv or argv[0] != "--job":
        return argv
    if len(argv) != 2:
        raise ConversionError("--job requires a JSON file and is used by itself.")
    job = json.loads(Path(argv[1]).read_text(encoding="utf-8"))
    if not isinstance(job, dict) or set(job) - {"command", "inputs", "options"}:
        raise ConversionError("A job needs command, inputs, and optional options.")
    command_name = job.get("command")
    if command_name not in {"inspect", "validate", "relink", "convert", "verify"}:
        raise ConversionError("Unknown JSON job command.")
    inputs = job.get("inputs")
    options = job.get("options", {})
    if (not isinstance(inputs, list) or not inputs
            or any(not isinstance(item, str) or not item for item in inputs)
            or not isinstance(options, dict)):
        raise ConversionError("Job inputs must be file paths and options must be an object.")
    args = [command_name]
    for key, value in options.items():
        flag = "--" + key.replace("_", "-")
        if flag in {"--help", "--job", "--version"}:
            raise ConversionError(f"Unsupported job option: {key}")
        if isinstance(value, bool):
            if value:
                args.append(flag)
            continue
        values = value if isinstance(value, list) else [value]
        for item in values:
            if type(item) not in (int, float, str):
                raise ConversionError(f"Invalid JSON value for job option: {key}")
            args.append(f"{flag}={item}")
    return [*args, "--", *inputs]


def finish_response(payload, code):
    response = json.dumps(json_value(payload), ensure_ascii=False, indent=2)
    previous = signal.pthread_sigmask(signal.SIG_BLOCK, CANCEL_SIGNALS)
    try:
        print(response, flush=True)
    finally:
        try:
            signal.pthread_sigmask(signal.SIG_SETMASK, previous)
        except KeyboardInterrupt:
            pass  # This response is already committed to stdout.
    return code


def main():
    signal.signal(signal.SIGTERM, _interrupt)
    results = []
    try:
        args = parser().parse_args(job_arguments(sys.argv[1:]))
        run(args, results)
        if all(item["status"] == "Failed" for item in results):
            code = 2
        else:
            code = 3 if any(item["status"] in {"Failed", "Partial Success"} for item in results) else 0
        return finish_response(results[0] if len(results) == 1 else results, code)
    except (ConversionError, OSError, ValueError, ZeroDivisionError, TypeError) as exc:
        return finish_response({"status": "Failed", "error": str(exc)}, 2)
    except KeyboardInterrupt:
        cancelled = {"status": "Cancelled"}
        if results and args.command == "convert":
            cancelled["results"] = results
        return finish_response(cancelled, 130)
