from pathlib import Path

from .media import ConversionError, Relinker, duration, probe
from .timeline import Clip, Shot, Source, Time, Timecode, Timeline, Track


def load_timeline(project, scratch, roots=(), overrides=None, recursive=True):
    project = project.resolve(strict=True)
    if not project.is_file():
        raise ConversionError(f"Input must be a file: {project}")
    format_name = project.suffix.lower()[1:]
    if format_name == "aaf":
        from ._omaaudio import aaf_import as reader
    elif format_name == "omf":
        from ._omaaudio import omf_import as reader
    else:
        raise ConversionError(f"Unknown session format: {project.suffix}")
    relinker = Relinker(project, roots, overrides or {}, recursive)
    try:
        manifest = reader.Reader(project, scratch, relinker).read()
    except ConversionError:
        raise
    except Exception as exc:
        detail = str(exc) or type(exc).__name__
        raise ConversionError(f"{format_name.upper()} import failed: {detail}") from exc

    sources = {}
    streams = {}
    unresolved = list(relinker.unresolved.values())
    for index, entry in enumerate(manifest["sources"]):
        source_id = f"media-{index + 1}"
        group = tuple(f"media-{child + 1}" for child in entry.get("channels", ()))
        path = Path(entry["path"]) if entry.get("path") else None
        channel = entry.get("channel", -1)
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
            if (parts[0].path and all(part.path == parts[0].path and part.channel == index
                                      for index, part in enumerate(parts))):
                stream = streams[parts[0].path]
                if stream and int(stream["channels"]) == channels:
                    channel_layout = stream.get("channel_layout") or None
        elif path:
            try:
                if path not in streams:
                    streams[path] = next((s for s in probe(path)["streams"] if s["codec_type"] == "audio"), None)
                stream = streams[path]
                if not stream:
                    raise ConversionError("No decodable audio stream")
                physical_channels = int(stream["channels"])
                if channel >= physical_channels:
                    raise ConversionError(f"Source channel {channel + 1} is absent")
                channels = physical_channels if channel < 0 else 1
                if channel < 0:
                    channel_layout = stream.get("channel_layout") or None
                rate = int(stream["sample_rate"])
                bits = int(stream.get("bits_per_raw_sample") or stream.get("bits_per_sample") or 0) or None
                length = duration(stream)
            except (ConversionError, KeyError, ValueError) as exc:
                unresolved.append({"kind": "audio", "status": "invalid", "locator": str(path), "error": str(exc)})
        sources[source_id] = Source(source_id, str(entry["name"]), path, entry.get("original"),
                                    embedded, channel, group, rate, bits, channels, length, channel_layout, timecode)

    tracks = []
    warnings = list(manifest["warnings"])
    for ti, track in enumerate(manifest["tracks"], 1):
        clips = tuple(
            Clip(f"{ti}-{ci}", f"media-{item['source'] + 1}", item["time"], item["offset"],
                 item["duration"], item["gain"], item["fade_in"], item["fade_out"],
                 item["fade_in_offset"], item["fade_out_offset"], tuple(item.get("envelope", ())))
            for ci, item in enumerate(track["clips"], 1)
        )
        layouts = {sources[clip.source].channels for clip in clips}
        channels = layouts.pop() if len(layouts) == 1 else None
        pan, pan_envelope = track.get("pan"), tuple(track.get("pan_envelope", ()))
        if pan_envelope and channels not in (1, None):
            warnings.append(f"Track {track['name']!r}: Mono pan automation requires mono source audio.")
            pan, pan_envelope = None, ()
        tracks.append(Track(str(ti), track["name"], clips, channels,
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
    return Timeline(str(manifest["name"]), format_name.upper(),
                    str(manifest["version"]) if manifest["version"] is not None else None,
                    manifest["start"], max(manifest["end"], *(clip.end for track in tracks for clip in track.clips)),
                    timecode, rates.pop() if len(rates) == 1 else None,
                    video.get("rate") or (timecode.rate if timecode else None),
                    tuple(tracks), sources, tuple(shots), tuple(warnings), tuple(unresolved))


def check_intervals(timeline):
    for track in timeline.tracks:
        for clip in track.clips:
            source = timeline.sources[clip.source]
            if source.duration is None or source.sample_rate is None:
                continue  # The renderer checks the decoded interval when metadata is incomplete.
            tolerance = Time(1, source.sample_rate)
            if clip.offset >= source.duration or clip.offset + clip.length > source.duration + tolerance:
                raise ConversionError(f"Track {track.name}, clip {clip.id}, requests audio outside {source.name}.")
