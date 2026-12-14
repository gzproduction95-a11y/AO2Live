from collections import defaultdict
from pathlib import Path

from .media import ConversionError, Relinker, audio_stream, duration, probe, stream_start
from .timeline import Clip, Shot, Source, Time, Timecode, Timeline, Track


FCPXML_SUFFIXES = {".fcpxml", ".fcpxmld"}


def load_timeline(project, scratch, roots=(), overrides=None, recursive=True, fcpx_project=None):
    project = project.resolve(strict=True)
    fcpx = project.suffix.lower() in FCPXML_SUFFIXES
    if not project.is_file() and not (fcpx and project.is_dir() and project.suffix.lower() == ".fcpxmld"):
        raise ConversionError(f"Input must be a file: {project}")
    format_name = "fcpxml" if fcpx else project.suffix.lower()[1:]
    if fcpx:
        from . import fcpxml_import as reader
    elif format_name == "aaf":
        from ._omaaudio import aaf_import as reader
    elif format_name == "omf":
        from ._omaaudio import omf_import as reader
    else:
        raise ConversionError(f"Unknown session format: {project.suffix}")
    document = project / "Info.fcpxml" if fcpx and project.is_dir() else project
    relinker = Relinker(document, roots, overrides or {}, recursive)
    try:
        if fcpx:
            manifest = reader.read_fcpxml(project, project_id=fcpx_project, relinker=relinker)
        else:
            manifest = reader.Reader(project, scratch, relinker).read()
    except ConversionError:
        raise
    except Exception as exc:
        detail = str(exc) or type(exc).__name__
        raise ConversionError(f"{format_name.upper()} import failed: {detail}") from exc

    sources = {}
    probes = {}
    streams = {}
    stream_offsets = {}
    unresolved = list(relinker.unresolved.values())
    issues = list(manifest.get("issues", ()))
    for index, entry in enumerate(manifest["sources"]):
        source_id = f"media-{index + 1}"
        group = tuple(f"media-{child + 1}" for child in entry.get("channels", ()))
        path = Path(entry["path"]) if entry.get("path") else None
        channel = entry.get("channel", -1)
        ordinal = entry.get("audio_stream", 0)
        embedded = bool(path and path.is_relative_to(scratch))
        bits = channels = rate = length = None
        channel_layout = None
        timecode = Timecode(**entry["timecode"]) if entry.get("timecode") else None
        if group:
            parts = [sources[member] for member in group]
            if any(part.channels not in (None, 1) for part in parts):
                raise ConversionError(f"Combined source needs one mono signal for each channel: {entry['name']}.")
            rates = {part.sample_rate for part in parts}
            rate = rates.pop() if len(rates) == 1 else None
            codes = {part.timecode for part in parts}
            timecode = codes.pop() if len(codes) == 1 else None
            channels = len(parts)
            if all(part.duration is not None for part in parts):
                length = min(part.duration for part in parts)
            offsets = {stream_offsets[part.id] for part in parts if part.id in stream_offsets}
            if len(offsets) > 1:
                unresolved.append({"kind": "audio", "status": "invalid", "locator": str(entry["name"]),
                                   "error": "The selected channels have different audio stream start times."})
            if offsets:
                stream_offsets[source_id] = min(offsets)
            if (parts[0].path and all(part.path == parts[0].path and part.channel == index
                                      and part.audio_stream == parts[0].audio_stream
                                      for index, part in enumerate(parts))):
                stream = streams.get((parts[0].path, parts[0].audio_stream))
                if stream and int(stream["channels"]) == channels:
                    channel_layout = stream.get("channel_layout") or None
        elif path:
            try:
                media = probe(path, cache=relinker.probes if fcpx else probes)
                if fcpx and not entry.get("explicit_audio_stream"):
                    if sum(s["codec_type"] == "audio" for s in media["streams"]) > 1:
                        raise ConversionError("The XML does not identify which recording to use in this multi-stream file. "
                                              "Assign explicit audio components or export the audio as separate media.")
                key = path, ordinal
                if key not in streams:
                    streams[key] = audio_stream(media, ordinal)
                stream = streams[key]
                if not stream:
                    raise ConversionError(f"Audio stream {ordinal + 1} is absent or cannot be decoded.")
                physical_channels = int(stream["channels"])
                if channel >= physical_channels:
                    raise ConversionError(f"Source channel {channel + 1} is absent")
                channels = physical_channels if channel < 0 else 1
                if channel < 0:
                    channel_layout = stream.get("channel_layout") or None
                rate = int(stream["sample_rate"])
                bits = int(stream.get("bits_per_raw_sample") or stream.get("bits_per_sample") or 0) or None
                length = duration(stream)
                if fcpx:
                    start = stream_start(stream)
                    if start is None and any(s["codec_type"] == "video" for s in media["streams"]):
                        raise ConversionError("The selected audio stream has no readable start time.")
                    container_start = media.get("format", {}).get("start_time")
                    stream_offsets[source_id] = (start or Time()) - Time(
                        container_start if container_start not in (None, "N/A") else 0)
                    declared = entry.get("expected_channels")
                    if declared is not None and channels != declared:
                        raise ConversionError(f"Expected {declared} channel(s) in the selected recording, found {channels}.")
            except (ConversionError, KeyError, ValueError) as exc:
                unresolved.append({"kind": "audio", "status": "invalid", "locator": str(path), "error": str(exc)})
        sources[source_id] = Source(source_id, str(entry["name"]), path, entry.get("original"),
                                    embedded, channel, group, rate, bits, channels, length, channel_layout, timecode,
                                    audio_stream=ordinal)

    if fcpx:
        matches = defaultdict(set)
        for source in sources.values():
            if source.original and source.path and not source.channel_sources:
                matches[source.original].add(source.path.resolve())
        for original, candidates in matches.items():
            if len(candidates) > 1:
                unresolved.append({"kind": "audio", "status": "ambiguous", "locator": original,
                                   "candidates": sorted(map(str, candidates)),
                                   "error": "The XML references one original recording, but its audio streams matched "
                                            "different files. Relink the original recording as a single file."})

    tracks = []
    warnings = list(manifest["warnings"])
    for ti, track in enumerate(manifest["tracks"], 1):
        clips = []
        for ci, item in enumerate(track["clips"], 1):
            source_id = f"media-{item['source'] + 1}"
            source = sources[source_id]
            name = item.get("name")
            offset = item["offset"] - stream_offsets.get(source_id, Time())
            if fcpx and offset < 0:
                position = item["time"]
                if source.sample_rate and offset >= -Time(1, source.sample_rate):
                    offset = Time()
                else:
                    issues.append({"severity": "blocking", "status": "invalid_audio_range",
                                   "clip": name or source.name, "position": position,
                                   "reason": "The edit begins before the selected recording. Check the source or render the edit."})
            clips.append(Clip(f"{ti}-{ci}", source_id, item["time"], offset, item["duration"],
                              item["gain"], item["fade_in"], item["fade_out"],
                              item["fade_in_offset"], item["fade_out_offset"], tuple(item.get("envelope", ())),
                              name=name))
        layouts = defaultdict(list)
        for clip in clips:
            layouts[sources[clip.source].channels].append(clip)
        split = fcpx and len(layouts) > 1
        groups = layouts.items() if split else [(next(iter(layouts)) if len(layouts) == 1 else None, clips)]
        for channels, group in groups:
            name = track["name"]
            if split:
                layout = {1: "Mono", 2: "Stereo", None: "Unknown"}.get(channels, f"{channels} ch")
                name = f"{name} ({layout})"
            pan, pan_envelope = track.get("pan"), tuple(track.get("pan_envelope", ()))
            if pan_envelope and channels not in (1, None):
                warnings.append(f"Track {name!r}: Mono pan automation requires mono source audio.")
                pan, pan_envelope = None, ()
            tracks.append(Track(str(len(tracks) + 1), name, tuple(group), channels,
                                volume=track.get("volume"), pan=pan, mute=track.get("mute"),
                                volume_envelope=tuple(track.get("volume_envelope", ())), pan_envelope=pan_envelope))

    video = manifest.get("video") or {}
    shots = []
    picture_issues = {}
    for item in video.get("shots", ()):
        path = Path(item["path"]) if item["path"] else None
        timecode = Timecode(**item["timecode"]) if item.get("timecode") else None
        shots.append(Shot(path, item["name"], item["time"], item["offset"], item["duration"],
                          item.get("embedded", False), timecode))
        if issue := item.get("issue"):
            key = issue["status"], issue["locator"], issue.get("error")
            summary = picture_issues.setdefault(key, {**issue, "first_position": item["time"], "shot_count": 0})
            summary["first_position"] = min(summary["first_position"], item["time"])
            summary["shot_count"] += 1
    unresolved.extend(picture_issues.values())
    timecode = Timecode(**manifest["time_reference"]) if manifest.get("time_reference") else None
    rates = {source.sample_rate for source in sources.values()}
    end = max([manifest["end"], *(clip.end for track in tracks for clip in track.clips)])
    return Timeline(str(manifest["name"]), format_name.upper(),
                    str(manifest["version"]) if manifest["version"] is not None else None,
                    manifest["start"], end,
                    timecode, rates.pop() if len(rates) == 1 else None,
                    video.get("rate") or (timecode.rate if timecode else None),
                    tuple(tracks), sources, tuple(shots), tuple(warnings), tuple(unresolved), tuple(issues))


def check_intervals(timeline):
    for track in timeline.tracks:
        for clip in track.clips:
            source = timeline.sources[clip.source]
            if source.duration is None or source.sample_rate is None:
                continue  # The renderer checks the decoded interval when metadata is incomplete.
            tolerance = Time(1, source.sample_rate)
            if clip.offset >= source.duration or clip.offset + clip.length > source.duration + tolerance:
                raise ConversionError(f"Track {track.name}, clip {clip.id}, requests audio outside {source.name}.")
