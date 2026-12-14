"""Offline writer for Live 12 Arrangement documents."""

from bisect import bisect_right
from copy import deepcopy
from dataclasses import replace
import gzip
from itertools import count
import math
from pathlib import Path, PurePosixPath
import shutil
from tempfile import TemporaryDirectory
import xml.etree.ElementTree as ET

from .audio import DecodedSources, gain_points, render_clip_gain, sample_automation, stereo_balance
from .als_template import make_template
from .media import ConversionError, audio_stream, duration, ffmpeg, probe, safe_name
from .timeline import Clip, Time, ZERO, automation_points, automation_value, ticks
from .video import picture


ARRANGEMENT = "DeviceChain/MainSequencer/Sample/ArrangerAutomation/Events"
IMPORTED = Path("Samples/Imported")
RENDERED = IMPORTED / "Rendered"
VIDEO_SUFFIXES = {".mov", ".mp4"}
LIMIT = 64 * 1024 * 1024
TOLERANCE = Time(1, 10**9)
BEFORE_ARRANGEMENT = -63072000
# Live interpolates its fader position. Closely spaced level ratios keep a
# native ramp close to the source's linear amplitude ramp between knots.
VOLUME_STEP_RATIO = 1.08
MAX_VOLUME_POINTS = 100000


def read_xml(path):
    try:
        with gzip.open(path, "rb") as handle:
            xml = handle.read(LIMIT + 1)
        if len(xml) > LIMIT or b"<!DOCTYPE" in xml:
            raise ConversionError("Unsupported ALS XML document.")
        root = ET.fromstring(xml)
    except (OSError, EOFError, ET.ParseError) as exc:
        raise ConversionError(f"Cannot read ALS {path}: {exc}") from exc
    if root.tag != "Ableton" or root.find("LiveSet/Tracks") is None:
        raise ConversionError(f"ALS has no Live Set track list: {path}")
    return root


def required(element, path):
    child = element.find(path)
    if child is None:
        raise ConversionError(f"ALS is missing {element.tag}/{path}.")
    return child


def field(element, path):
    value = required(element, path).get("Value")
    if value is None:
        raise ConversionError(f"ALS value is missing: {element.tag}/{path}.")
    return value


def change(element, **values):
    for path, value in values.items():
        required(element, path).set("Value", value)


def number(value):
    return format(float(value), ".17g")


def flag(value):
    return "true" if value else "false"


def pointees(element):
    return [node for node in element.iter() if "Id" in node.attrib and
            (node.tag in ("Pointee", "AutomationTarget") or node.tag.endswith("ModulationTarget"))]


def get_template(template):
    if template is None:
        return make_template()
    root = read_xml(Path(template))
    creator = root.get("Creator", "")
    if not creator.startswith("Ableton Live 12"):
        raise ConversionError("The prototype expects a Live 12 ALS template.")
    live = required(root, "LiveSet")
    tracks = required(live, "Tracks")
    if any(track.tag != "AudioTrack" for track in tracks):
        raise ConversionError("The ALS template must contain only ordinary audio tracks.")
    if live.findall(".//DeviceChain/DeviceChain/Devices/*"):
        raise ConversionError("Choose an audio template without devices.")

    candidates = [(track, required(track, ARRANGEMENT)) for track in tracks]
    donor = next((clip for _, events in candidates for clip in events
                  if clip.tag == "AudioClip" and field(clip, "IsWarped") == "false"
                  and field(clip, "Loop/LoopOn") == "false"), None)
    if donor is None:
        raise ConversionError("The ALS template needs an unwarped, non-looping Arrangement audio clip.")
    audio_track = next((track for track, events in candidates if not len(events)), candidates[0][0])
    return root, deepcopy(audio_track), deepcopy(donor)


def stream_metadata(path, ordinal=0, *, probes=None):
    data = probe(path, cache=probes)
    stream = audio_stream(data, ordinal)
    if stream is None:
        raise ConversionError(f"Audio stream {ordinal + 1} is absent from ALS media: {path.name}.")
    return stream, data["format"]["format_name"].split(",")


def sample_info(stream):
    try:
        rate = int(stream["sample_rate"])
        length = duration(stream)
        channels = int(stream["channels"])
    except (KeyError, ValueError, TypeError, ZeroDivisionError) as exc:
        raise ConversionError("ALS media has invalid audio stream metadata.") from exc
    if rate <= 0 or length is None or length <= 0 or channels not in (1, 2):
        raise ConversionError("ALS media needs known-duration mono or stereo audio.")
    return rate, ticks(length, rate)


def collect_media(timeline, source, project, cache, input_probes, *, stereo_side=None):
    parts = tuple(timeline.sources[item] for item in source.channel_sources) or (source,)
    if len(parts) > 2 or any(part.path is None or part.channel_sources for part in parts):
        raise ConversionError(f"Unsupported media layout for ALS: {source.name}.")
    stream_keys = tuple((part.path, part.audio_stream) for part in parts)
    extraction = [part.channel for part in parts]
    key = stereo_side, tuple(zip(stream_keys, extraction))
    if key in cache:
        return cache[key]
    streams = [stream_metadata(path, ordinal, probes=input_probes) for path, ordinal in stream_keys]
    first, formats = streams[0]
    try:
        rates = [int(stream["sample_rate"]) for stream, _ in streams]
        counts = [int(stream["channels"]) for stream, _ in streams]
    except (KeyError, ValueError, TypeError) as exc:
        raise ConversionError(f"Unknown source layout for ALS: {source.name}.") from exc
    if len(set(rates)) != 1:
        raise ConversionError(f"Combined source channels have different rates: {source.name}.")
    for channel, channels in zip(extraction, counts):
        if channel >= channels or (channel < 0 and channels != 1 and len(parts) == 2):
            raise ConversionError(f"Invalid source channel selection: {source.name}.")

    direct = (len(parts) == 1 and (extraction[0] < 0 or counts[0] == 1))
    if len(parts) == 2 and stream_keys[0] == stream_keys[1] and counts[0] == 2 and extraction == [0, 1]:
        parts, extraction, direct = parts[:1], [-1], True
    if direct:
        key = stereo_side, ((stream_keys[0], -1),)
        if key in cache:
            return cache[key]
    suffix = next((kind for kind in ("wav", "aiff", "flac") if kind in formats), None)
    unchanged = direct and not parts[0].audio_stream and suffix and first["codec_name"] in (
        "pcm_u8", "pcm_s16le", "pcm_s24le", "pcm_s32le", "pcm_f32le",
        "pcm_s8", "pcm_s16be", "pcm_s24be", "pcm_s32be", "pcm_f32be", "flac",
    )
    source_name = Path(source.name)
    name = safe_name(source_name.stem if source_name.suffix.lower() in (".wav", ".aif", ".aiff", ".flac")
                     else source_name.name)
    if stereo_side:
        name = f"{name}_{stereo_side}"
    relative = IMPORTED / f"{len(cache) + 1:04d}_{name}.{suffix if unchanged else 'wav'}"
    target = project / relative
    if unchanged:
        sample_info(first)
        shutil.copyfile(parts[0].path, target)
    else:
        filters = []
        inputs = []
        for index, (part, selected) in enumerate(zip(parts, extraction)):
            inputs += ["-protocol_whitelist", "file", "-i", part.path]
            if len(parts) == 2 or selected >= 0:
                # Joined channels share the same sample zero as stem rendering.
                reset = ",asetpts=PTS-STARTPTS" if len(parts) == 2 else ""
                filters.append(f"[{index}:a:{part.audio_stream}]pan=mono|c0=c{max(selected, 0)}{reset}[ch{index}]")
        if len(parts) == 2:
            filters.append("[ch0][ch1]join=inputs=2:channel_layout=stereo:map=0.0-FL|1.0-FR[out]")
            mapping = "[out]"
        elif filters:
            mapping = "[ch0]"
        else:
            if counts[0] not in (1, 2):
                raise ConversionError(f"ALS source has more than two channels: {source.name}.")
            mapping = f"0:a:{parts[0].audio_stream}"
        args = ["-filter_complex", ";".join(filters)] if filters else []
        codec = "pcm_f32le"
        if len(parts) == 1 and extraction[0] >= 0:
            original_codec = first["codec_name"]
            if original_codec == "pcm_u8" or original_codec == "pcm_s8":
                codec = "pcm_u8"
            elif original_codec in {"pcm_s16le", "pcm_s16be", "pcm_s24le", "pcm_s24be", "pcm_s32le", "pcm_s32be"}:
                codec = original_codec[:-2] + "le"
        ffmpeg(*inputs, *args, "-map", mapping, "-map_metadata", "-1", "-c:a", codec,
               "-rf64", "auto", target)
    stream, _ = stream_metadata(target)
    rate, frames = sample_info(stream)
    if rate != rates[0]:
        raise ConversionError(f"Unexpected sample-rate change: {source.name}.")
    info = (relative, rate, frames, target.stat().st_size, int(target.stat().st_mtime), not unchanged)
    cache[key] = info
    return info


def lanes_for(clips):
    lanes = []
    for clip in sorted(clips, key=lambda item: item.start):
        lane = next((items for items in lanes if items[-1].end <= clip.start), None)
        if lane is None:
            lane = []
            lanes.append(lane)
        lane.append(clip)
    return lanes or [[]]


def arrangement_channels(track, sources, *, split_stereo=False):
    """Keep ordinary clips together and allocate separate lanes for split channels."""
    surround = {}
    ordinary = []
    stereo = []
    for clip in track.clips:
        channels = sources[clip.source].channels or 0
        if channels == 2 and split_stereo:
            stereo.append(clip)
        elif channels <= 2:
            ordinary.append(clip)
        else:
            for channel in range(channels):
                surround.setdefault(channel, []).append(clip)
    groups = [(track.name, None, None, ordinary)] if ordinary or not (stereo or surround) else []
    if stereo:
        groups.extend((f"{track.name}_{side}", channel, side, stereo) for channel, side in enumerate(("L", "R")))
    groups.extend((f"{track.name} (ch {channel + 1:02d})", channel, None, clips)
                  for channel, clips in surround.items())
    return groups


def channel_source(timeline, source, channel):
    if source.channel_sources:
        return timeline.sources[source.channel_sources[channel]]
    return replace(source, channel=channel, channels=1, channel_layout=None)


def overlapping_clips(clips):
    ordered = sorted(clips, key=lambda clip: clip.start)
    furthest_end = None
    overlap = set()
    for index, clip in enumerate(ordered):
        previous_overlaps = furthest_end is not None and furthest_end > clip.start
        next_overlaps = index + 1 < len(ordered) and ordered[index + 1].start < clip.end
        if previous_overlaps or next_overlaps:
            overlap.add(clip.id)
        furthest_end = clip.end if furthest_end is None else max(furthest_end, clip.end)
    return overlap


def preserve_clip_gain(clip, media, overlaps, project, scratch, decoded, edits, track_envelope=()):
    relative, rate, _, size, _, _ = media
    fades_overlap = overlaps or clip.fade_in + clip.fade_out > clip.length
    fade_in = bool(clip.fade_in and (clip.fade_in_offset or fades_overlap))
    fade_out = bool(clip.fade_out and (clip.fade_out_offset or fades_overlap))
    if not (clip.envelope or fade_in or fade_out or track_envelope):
        return clip, media, None

    processing = replace(clip, gain=1.0,
                         fade_in=clip.fade_in if fade_in else ZERO,
                         fade_out=clip.fade_out if fade_out else ZERO,
                         fade_in_offset=clip.fade_in_offset if fade_in else ZERO,
                         fade_out_offset=clip.fade_out_offset if fade_out else ZERO)
    first = max(0, bisect_right(track_envelope, (clip.start, math.inf)) - 1)
    last = bisect_right(track_envelope, (clip.end, math.inf)) + 1
    track_points = sample_automation(track_envelope[first:last], rate, clip.start)
    key = (relative, clip.offset, clip.length, processing.fade_in, processing.fade_out,
           processing.fade_in_offset, processing.fade_out_offset, gain_points(clip, rate), track_points)
    if key not in edits:
        if rate not in decoded:
            folder = scratch / str(rate)
            folder.mkdir()
            decoded[rate] = DecodedSources(folder, rate)
        rendered = RENDERED / f"{len(edits) + 1:04d}_{relative.stem}.wav"
        target = project / rendered
        target.parent.mkdir(exist_ok=True)
        frames = render_clip_gain(processing, project / relative, target, decoded[rate], rate,
                                  track_points=track_points)
        stat = target.stat()
        edits[key] = (rendered, rate, frames, stat.st_size, int(stat.st_mtime), False)
    processed_clip = replace(clip, offset=ZERO, envelope=(),
                             fade_in=ZERO if fade_in else clip.fade_in,
                             fade_out=ZERO if fade_out else clip.fade_out,
                             fade_in_offset=ZERO, fade_out_offset=ZERO)
    rendered_media = edits[key]
    effects = {}
    if clip.envelope:
        effects["gain_envelope"] = [{"seconds": str(time), "gain": gain} for time, gain in clip.envelope]
    if fade_in:
        effects["fade_in"] = {"duration_seconds": str(clip.fade_in), "offset_seconds": str(clip.fade_in_offset)}
    if fade_out:
        effects["fade_out"] = {"duration_seconds": str(clip.fade_out), "offset_seconds": str(clip.fade_out_offset)}
    if track_envelope:
        effects["track_volume_rendered"] = True
    entry = {"clip": clip.id, "original_media": relative.as_posix(), "original_size": size,
             "rendered_media": rendered_media[0].as_posix(), "original_offset_seconds": str(clip.offset),
             "length_seconds": str(clip.length), "effects": effects}
    return processed_clip, rendered_media, entry


def clip_node(donor, clip, track_color, name, media, origin, beats_per_second, ids, warnings,
              video_length=None):
    relative, rate, frames, size, mtime, _ = media
    media_length = Time(frames, rate) if video_length is None else video_length
    length = clip.length
    if clip.start < origin or clip.offset < 0 or length <= 0:
        raise ConversionError(f"Invalid ALS clip position: {clip.id}.")
    # Use the same source-sample boundary as stem rendering. A fractional
    # half-sample rounded through XML can otherwise land on the preceding sample.
    offset = Time(ticks(clip.offset, rate), rate) if video_length is None else clip.offset
    overrun = offset + length - media_length
    if overrun > Time(1, rate) or overrun >= length:
        raise ConversionError(f"ALS clip exceeds its source media: {clip.id}.")
    if overrun > 0:
        length -= overrun
        warnings.append(f"ALS clip {clip.id} was shortened by {overrun} s at source EOF.")
    if not math.isfinite(clip.gain) or clip.gain < 0:
        raise ConversionError(f"Invalid ALS clip gain: {clip.id}.")

    node = deepcopy(donor)
    node.set("Id", str(next(ids)))
    start = number((clip.start - origin) * beats_per_second)
    end = number((clip.start - origin + length) * beats_per_second)
    node.set("Time", start)
    change(node, CurrentStart=start, CurrentEnd=end, Name=name, Color=track_color,
           Annotation="", SampleVolume=number(clip.gain), IsWarped="false", Disabled="false",
           PitchCoarse="0", PitchFine="0", IsSongTempoLeader="false", TakeId="0",
           FreezeStart="0", FreezeEnd="0", IsInKey="false")
    stop_offset = number(offset + length)
    change(required(node, "Loop"), LoopStart=number(offset), LoopEnd=stop_offset,
           StartRelative="0", LoopOn="false", OutMarker=stop_offset, HiddenLoopStart="0",
           HiddenLoopEnd=number(media_length))
    sample = required(node, "SampleRef")
    change(required(sample, "FileRef"), RelativePathType="3", RelativePath=relative.as_posix(), Path="",
           Type="2", LivePackName="", LivePackId="", OriginalFileSize=str(size), OriginalCrc="0")
    hint = sample.find("FileRef/SourceHint")
    if hint is not None:
        hint.set("Value", "")
    change(sample, LastModDate=str(mtime), DefaultDuration=str(frames), DefaultSampleRate=str(rate),
           SamplesToAutoWarp="0")
    required(sample, "SourceContext").clear()

    fade_in, fade_out = min(clip.fade_in, length), min(clip.fade_out, length)
    change(node, Fade=flag(bool(fade_in or fade_out)))
    change(required(node, "Fades"), FadeInLength=number(fade_in * beats_per_second),
           FadeOutLength=number(fade_out * beats_per_second), ClipFadesAreInitialized="true",
           CrossfadeInState="0", FadeInCurveSkew="0", FadeInCurveSlope="0", FadeOutCurveSkew="0",
           FadeOutCurveSlope="0", IsDefaultFadeIn="false", IsDefaultFadeOut="false")
    required(node, "Envelopes/Envelopes").clear()
    required(node, "Onsets/UserOnsets").clear()
    change(node, **{"Onsets/HasUserOnsets": "false"})
    required(node, "SavedWarpMarkersForStretched").clear()
    markers = required(node, "WarpMarkers")
    markers.clear()
    # The native unwarped clip has two identity markers. Keep their slope
    # consistent with the requested set tempo in case Warp is later enabled.
    sec = Time(1, 64)
    for index, position in enumerate((Time(0), sec)):
        ET.SubElement(markers, "WarpMarker", Id=str(index), SecTime=number(position),
                      BeatTime=number(position * beats_per_second))
    change(node, MarkersGenerated="true")
    if video_length is not None:
        change(node, WarpMode="4", **{"SampleRef/SampleUsageHint": "0", "SampleRef/SamplesToAutoWarp": "1",
                                     "ScrollerTimePreserver/LeftTime": "0",
                                     "ScrollerTimePreserver/RightTime": stop_offset})
    return node


def add_track(tracks, track_template, name, ids):
    node = deepcopy(track_template)
    node.set("Id", str(next(ids)))
    change(node, IsContentSelectedInDocument=flag(not len(tracks)), SavedPlayingSlot="-1",
           **{"Name/UserName": name, "Name/EffectiveName": name,
              "Name/MemorizedFirstClipName": "", "Name/Annotation": ""})
    for item in pointees(node):
        item.set("Id", str(next(ids)))
    required(node, "AutomationEnvelopes/Envelopes").clear()
    required(node, "TakeLanes/TakeLanes").clear()
    for slot in node.findall("DeviceChain/MainSequencer/ClipSlotList/ClipSlot/ClipSlot/Value"):
        slot.clear()
    events = required(node, ARRANGEMENT)
    events.clear()
    tracks.append(node)
    return node, events


def shifted_automation(points, origin):
    right = bisect_right(points, (origin, math.inf))
    initial = automation_value(points, origin)
    return [(ZERO, initial), *((time - origin, value) for time, value in points[right:])]


def volume_automation_points(points, origin):
    source = shifted_automation(points, origin)
    shifted = source[:1]
    for end, level in source[1:]:
        start, start_level = shifted[-1]
        ratio = level / start_level if end > start else 1.0
        divisions = max(1, math.ceil(abs(math.log(ratio)) / math.log(VOLUME_STEP_RATIO)))
        if len(shifted) + divisions > MAX_VOLUME_POINTS:
            return ()
        for step in range(1, divisions):
            gain = start_level * ratio ** (step / divisions)
            position = Time((gain - start_level) / (level - start_level))
            shifted.append((start + (end - start) * position, gain))
        shifted.append((end, level))
    return shifted


def write_mixer_automation(track_node, parameter, points, beats_per_second):
    initial = points[0][1]
    control = required(track_node, f"DeviceChain/Mixer/{parameter}")
    change(control, Manual=number(initial))
    target_id = required(control, "AutomationTarget").attrib["Id"]
    envelopes = required(track_node, "AutomationEnvelopes/Envelopes")
    envelope = ET.SubElement(envelopes, "AutomationEnvelope", Id=str(len(envelopes)))
    ET.SubElement(ET.SubElement(envelope, "EnvelopeTarget"), "PointeeId", Value=target_id)
    automation = ET.SubElement(envelope, "Automation")
    events = ET.SubElement(automation, "Events")
    positioned = automation_points((float(time * beats_per_second), level) for time, level in points)
    for index, (time, level) in enumerate([(BEFORE_ARRANGEMENT, initial), *positioned]):
        ET.SubElement(events, "FloatEvent", Id=str(index), Time=number(time), Value=number(level))
    transform = ET.SubElement(automation, "AutomationTransformViewState")
    ET.SubElement(transform, "IsTransformPending", Value="false")
    ET.SubElement(transform, "TimeAndValueTransforms")


def mixer_limits(node, parameter):
    control = required(node, f"DeviceChain/Mixer/{parameter}/MidiControllerRange")
    return float(field(control, "Min")), float(field(control, "Max"))


def verify_mixer_automation(track, parameter):
    target = required(track, f"DeviceChain/Mixer/{parameter}/AutomationTarget").attrib["Id"]
    envelopes = [envelope for envelope in track.findall("AutomationEnvelopes/Envelopes/AutomationEnvelope")
                 if field(envelope, "EnvelopeTarget/PointeeId") == target]
    if not envelopes:
        return 0
    if len(envelopes) != 1:
        raise ConversionError(f"ALS has more than one {parameter.lower()} envelope for a track.")
    lower, upper = mixer_limits(track, parameter)
    events = list(required(envelopes[0], "Automation/Events"))
    ids = set()
    last_time = BEFORE_ARRANGEMENT - 1
    last_level = None
    coincident = False
    for event in events:
        event_id, time, level = int(event.attrib["Id"]), Time(event.attrib["Time"]), float(event.attrib["Value"])
        same_time = time == last_time
        if (event.tag != "FloatEvent" or event_id in ids or event_id < 0
                or time < last_time or not lower <= level <= upper
                or (same_time and (time < 0 or coincident or level == last_level))):
            raise ConversionError(f"ALS track {parameter.lower()} automation has an invalid event.")
        ids.add(event_id)
        last_time, last_level, coincident = time, level, same_time
    if not events or Time(events[0].attrib["Time"]) != BEFORE_ARRANGEMENT:
        raise ConversionError(f"ALS track {parameter.lower()} automation is missing its starting value.")
    return len(events) - 1  # Excludes Live's pre-Arrangement starting value.


def movie_info(path):
    video = picture(path)
    # Live 12 represents a movie with no audio stream as a 44.1 kHz AudioClip.
    rate = int(video.audio["sample_rate"]) if video.audio else 44100
    if rate <= 0:
        raise ConversionError(f"ALS reference video has an invalid sample rate: {path.name}.")
    return rate, ticks(video.length, rate), video.length, video.audio is not None


def write_als(timeline, origin, tempo, output, scratch, template=None, reference_video=None, *,
              split_stereo=False, track_progress=None):
    """Write independent audio clips and an optional rendered reference movie."""
    with TemporaryDirectory(prefix="als-audio-", dir=scratch) as directory:
        return _write_als(timeline, origin, tempo, Path(output), Path(directory), template, reference_video,
                          split_stereo, track_progress)


def _write_als(timeline, origin, tempo, output, scratch, template, reference_video, split_stereo, track_progress):
    tempo = Time(str(tempo))
    if not 20 <= tempo <= 999:
        raise ConversionError("ALS tempo must be between 20 and 999 BPM.")
    beats_per_second = tempo / 60
    root, track_template, donor = get_template(template)
    live = required(root, "LiveSet")
    main = required(live, "MainTrack")
    change(live, HighlightedTrackIndex="0", **{"Transport/LoopOn": "false",
           "Transport/CurrentTime": "0"})
    tempo_node = required(main, "DeviceChain/Mixer/Tempo")
    change(tempo_node, Manual=number(tempo))
    tempo_id = required(tempo_node, "AutomationTarget").get("Id")
    envelopes = required(main, "AutomationEnvelopes/Envelopes")
    for envelope in list(envelopes):
        if field(envelope, "EnvelopeTarget/PointeeId") == tempo_id:
            envelopes.remove(envelope)
    tracks = required(live, "Tracks")
    tracks.clear()
    ids = count(int(field(live, "NextPointeeId")))
    cache, input_probes = {}, {}
    (output / IMPORTED).mkdir(parents=True)
    (output / "Ableton Project Info").mkdir()
    warnings = ["Opening and playing the complete ALS in Live requires a separate check."]
    changes = []
    rendered_clips = []
    rendered_track_automation = []
    source_track_automation = []
    source_pan_automation = []
    multichannel_tracks = []
    stereo_tracks = []
    decoded, edits = {}, {}
    arrangement_duration = timeline.end - origin

    for track_number, track in enumerate(timeline.tracks, 1):
        automation = track.volume_envelope
        native_automation = ()
        baked_automation = ()
        pan_automation = ()
        if track.pan_envelope:
            lower, upper = mixer_limits(track_template, "Pan")
            if track.channels != 1 or any(not lower <= pan <= upper for _, pan in track.pan_envelope):
                raise ConversionError(f"Invalid mono pan automation on track {track.name!r}.")
            pan_automation = shifted_automation(track.pan_envelope, origin)
            source_pan_automation.append({"track_id": track.id, "name": track.name, "source_points": track.pan_envelope})
        if automation:
            lower, upper = mixer_limits(track_template, "Volume")
            if any(not math.isfinite(level) or level < 0 for _, level in automation):
                raise ConversionError(f"Invalid volume automation on track {track.name!r}.")
            if any(not (0 < level and lower <= level <= upper) for _, level in automation):
                reason = "the source levels are outside Live's fader range"
            else:
                native_automation = volume_automation_points(automation, origin)
                reason = "the editable envelope would require too many points" if not native_automation else None
            source_track_automation.append({"track_id": track.id, "name": track.name, "source_points": automation})
            if reason:
                baked_automation = automation
                rendered_track_automation.append({"track_id": track.id, "name": track.name, "reason": reason})
                warnings.append(f"Track {track.name!r}: Volume automation was rendered into the affected audio "
                                f"clips because {reason}.")
        overlap = overlapping_clips(track.clips)
        channel_groups = arrangement_channels(track, timeline.sources, split_stereo=split_stereo)
        discrete = []
        stereo_split = []
        for label, channel, side, channel_clips in channel_groups:
            pan = track.pan or 0
            balance = 1.0
            if side:
                balance = stereo_balance(pan)[channel]
                pan = -1 if side == "L" else 1
            elif channel is not None:
                pan = 0
            lanes = lanes_for(channel_clips)
            if len(lanes) > 1:
                changes.append(f"Track {label!r} uses {len(lanes)} Arrangement tracks to preserve overlaps.")
            for lane_index, clips in enumerate(lanes):
                track_name = label if not lane_index else f"{label} (overlap {lane_index + 1})"
                node, events = add_track(tracks, track_template, track_name, ids)
                volume = 1 if baked_automation or track.volume is None else track.volume
                mixer = required(node, "DeviceChain/Mixer")
                change(mixer,
                       **{"Volume/Manual": number(volume),
                          "Pan/Manual": number(pan), "Speaker/Manual": flag(not track.mute)})
                if (side or track.pan is not None or pan_automation) and mixer.find("PanMode") is not None:
                    change(mixer, PanMode="0")
                if native_automation:
                    write_mixer_automation(node, "Volume", native_automation, beats_per_second)
                if pan_automation and channel is None:
                    write_mixer_automation(node, "Pan", pan_automation, beats_per_second)
                if channel is not None:
                    entry = {"source_channel": channel + 1, "arrangement_track": track_name,
                             "arrangement_track_id": int(node.get("Id"))}
                    if side:
                        stereo_split.append({**entry, "stereo_side": side})
                    else:
                        discrete.append(entry)
                for clip in clips:
                    source = timeline.sources[clip.source]
                    selected = source if channel is None else channel_source(timeline, source, channel)
                    if side:
                        selected = replace(selected, name=source.name)
                    media = collect_media(timeline, selected, output, cache, input_probes, stereo_side=side)
                    adjusted, clip_media, rendered = preserve_clip_gain(
                        clip, media, clip.id in overlap, output, scratch, decoded, edits, baked_automation
                    )
                    clip_name = clip.name or source.name
                    if side:
                        clip_name = f"{clip_name}_{side}"
                        adjusted = replace(adjusted, gain=adjusted.gain * balance)
                    event = clip_node(donor, adjusted, field(node, "Color"), clip_name, clip_media, origin,
                                      beats_per_second, ids, warnings)
                    if rendered:
                        rendered_clips.append({"track": track.id,
                                               "time_from_origin_seconds": str(clip.start - origin),
                                               "arrangement_clip_id": int(event.get("Id")), **rendered})
                    events.append(event)
        if stereo_split:
            stereo_tracks.append({"track_id": track.id, "name": track.name, "tracks": stereo_split})
            changes.append(f"Track {track.name!r} uses separate left and right mono tracks for its stereo clips.")
        if discrete:
            multichannel_tracks.append({"track_id": track.id, "name": track.name, "tracks": discrete})
            changes.append(f"Track {track.name!r} uses discrete mono tracks for its multichannel clips.")
            if track.pan:
                warnings.append(f"Multichannel pan on {track.name!r} has no equivalent in the split mono tracks.")
        if track_progress:
            track_progress(done=track_number, total=len(timeline.tracks))
    if reference_video is not None:
        relative = IMPORTED / reference_video.name
        target = output / relative
        shutil.copyfile(reference_video, target)
        rate, frames, length, has_audio = movie_info(target)
        arrangement_duration = max(arrangement_duration, length)
        stat = target.stat()
        media = (relative, rate, frames, stat.st_size, int(stat.st_mtime), False)
        clip = Clip("reference-picture", "", origin, ZERO, length, 1.0, ZERO, ZERO, ZERO, ZERO)
        node, events = add_track(tracks, track_template, "Reference Video", ids)
        change(node, **{"DeviceChain/Mixer/Volume/Manual": "1", "DeviceChain/Mixer/Pan/Manual": "0",
                        "DeviceChain/Mixer/Speaker/Manual": flag(not has_audio)})
        events.append(clip_node(donor, clip, field(node, "Color"), target.stem, media, origin,
                                beats_per_second, ids, warnings, video_length=length))
        change(live, ShowVideoWindow="true")
    if template is None:
        # Fit the timeline into a conservative Arrangement width on first open.
        visible_beats = max(16, arrangement_duration * beats_per_second)
        change(live, **{"SequencerNavigator/BeatTimeHelper/CurrentZoom": number(visible_beats / 400)})
    change(live, NextPointeeId=str(next(ids)))
    path = output / f"{safe_name(timeline.name)}.als"
    with path.open("xb") as handle:
        with gzip.GzipFile(filename="", fileobj=handle, mode="wb", mtime=0) as payload:
            payload.write(ET.tostring(root, encoding="utf-8", xml_declaration=True))
    result = verify_als(path, generated=True)
    if rendered_clips:
        changes.append(f"Rendered gain or fades for {len(rendered_clips)} clips with Warp off. "
                       "Dry media and original offsets are listed in the report.")
    result["template_creator"] = root.get("Creator")
    result["template_source"] = "standalone" if template is None else "file"
    result["warnings"] = warnings
    result["structural_changes"] = changes
    result["collected_media_reformatted"] = sum(bool(entry[-1]) for entry in cache.values())
    result["rendered_clips"] = rendered_clips
    result["source_track_volume_automation"] = source_track_automation
    result["source_track_pan_automation"] = source_pan_automation
    result["rendered_track_volume_automation"] = rendered_track_automation
    result["multichannel_tracks"] = multichannel_tracks
    result["stereo_tracks"] = stereo_tracks
    if multichannel_tracks:
        warnings.append("Split multichannel tracks play through the template's normal stereo output. "
                        "Assign speaker outputs explicitly for surround playback.")
    return result


def verify_als(path, *, generated=False):
    path = Path(path)
    try:
        return _verify_als(path, generated=generated)
    except (KeyError, ValueError, ZeroDivisionError, TypeError) as exc:
        raise ConversionError(f"Invalid ALS data: {exc}") from exc


def _verify_als(path, *, generated):
    root = read_xml(path)
    live = required(root, "LiveSet")
    tracks = list(required(live, "Tracks"))
    if not tracks or any(track.tag != "AudioTrack" for track in tracks):
        raise ConversionError("Expected a set of Arrangement audio tracks.")
    if live.findall(".//DeviceChain/DeviceChain/Devices/*"):
        raise ConversionError("Unexpected device dependency in ALS.")

    track_ids = [int(track.attrib["Id"]) for track in tracks]
    if len(track_ids) != len(set(track_ids)):
        raise ConversionError("ALS contains duplicate track IDs.")
    pointee_ids = [int(element.attrib["Id"]) for element in pointees(live)]
    pointee_set = set(pointee_ids)
    if len(pointee_ids) != len(pointee_set) or (
        pointee_ids and max(pointee_ids) >= int(field(live, "NextPointeeId"))
    ):
        raise ConversionError("ALS contains invalid global pointee IDs.")
    for target in live.iter("PointeeId"):
        if int(target.attrib["Value"]) not in pointee_set:
            raise ConversionError("ALS automation points to an unknown target.")

    tempo = Time(field(live, "MainTrack/DeviceChain/Mixer/Tempo/Manual"))
    if tempo <= 0 or field(live, "Transport/LoopOn") != "false":
        raise ConversionError("Invalid ALS tempo or active Arrangement loop.")
    scene_count = len(live.findall("Scenes/Scene"))
    refs = {}
    clip_ids = set()
    clip_refs = set()
    videos = []
    reference_video_muted = None
    automation = {"track_volume_automation": [], "track_pan_automation": []}
    for track in tracks:
        for parameter in ("Volume", "Pan"):
            point_count = verify_mixer_automation(track, parameter)
            if point_count:
                automation[f"track_{parameter.lower()}_automation"].append({
                    "arrangement_track_id": int(track.attrib["Id"]), "point_count": point_count})
        for sequencer in ("MainSequencer", "FreezeSequencer"):
            slots = track.findall(f"DeviceChain/{sequencer}/ClipSlotList/ClipSlot")
            if len(slots) != scene_count:
                raise ConversionError(f"ALS {sequencer} slot count does not match the scene count.")
        if track.find("PostProcessFreezeClips") is not None:
            try:
                int(field(track, "PostProcessFreezeClips"))
            except ValueError as exc:
                raise ConversionError("ALS post-freeze processing mode must be an integer.") from exc
        previous_end = Time(0)
        for clip in required(track, ARRANGEMENT):
            clip_id = int(clip.attrib["Id"])
            if clip.tag != "AudioClip" or clip_id < 0 or clip_id in clip_ids:
                raise ConversionError("Invalid or duplicate Arrangement audio clip.")
            clip_ids.add(clip_id)
            if field(clip, "IsWarped") != "false" or field(clip, "Loop/LoopOn") != "false":
                raise ConversionError("ALS clip unexpectedly has Warp or Loop enabled.")
            start, end = (Time(field(clip, key)) for key in ("CurrentStart", "CurrentEnd"))
            if start < previous_end or end <= start or start != Time(clip.attrib["Time"]):
                raise ConversionError("ALS clip overlaps another clip or has incorrect Arrangement times.")
            previous_end = end
            sample = required(clip, "SampleRef")
            reference = required(sample, "FileRef")
            clip_refs.add(reference)
            relative = PurePosixPath(field(reference, "RelativePath"))
            if (relative.parts[:2] != ("Samples", "Imported") or ".." in relative.parts
                    or field(reference, "RelativePathType") != "3" or (generated and field(reference, "Path"))):
                raise ConversionError("ALS clip lacks a project-relative media reference.")
            # Live writes an absolute fallback when saving. Verify the relative copy alone.
            is_video = relative.suffix.lower() in VIDEO_SUFFIXES
            if relative not in refs:
                media = (path.parent / relative).resolve()
                if not media.is_relative_to(path.parent.resolve()) or not media.is_file():
                    raise ConversionError(f"ALS media is missing or outside the project: {relative}.")
                if is_video:
                    rate, frames, media_length, has_audio = movie_info(media)
                else:
                    stream, _ = stream_metadata(media)
                    rate, frames = sample_info(stream)
                    media_length = Time(frames, rate)
                    has_audio = False
                refs[relative] = (rate, frames, media_length, media.stat().st_size, has_audio)
            rate, frames, media_length, size, has_audio = refs[relative]
            if (int(field(sample, "DefaultSampleRate")), int(field(sample, "DefaultDuration")),
                    int(field(reference, "OriginalFileSize"))) != (rate, frames, size):
                raise ConversionError(f"Incorrect ALS sample metadata: {relative}.")
            offset, stop = (Time(field(clip, key)) for key in ("Loop/LoopStart", "Loop/LoopEnd"))
            play_time = (end - start) * 60 / tempo
            if (offset < 0 or stop > media_length + TOLERANCE
                    or abs((stop - offset) - play_time) > TOLERANCE):
                raise ConversionError("ALS clip has inconsistent playback bounds or source offset.")
            if is_video:
                if start != 0 or offset != 0 or abs(stop - media_length) > TOLERANCE:
                    raise ConversionError("The ALS reference video must be full length and start at 1.1.1.")
                speaker = field(track, "DeviceChain/Mixer/Speaker/Manual")
                if speaker not in ("true", "false"):
                    raise ConversionError("The ALS reference video track has an invalid activator state.")
                reference_video_muted = speaker == "false"
                if generated and has_audio and not reference_video_muted:
                    raise ConversionError("Retained reference audio must be muted in a newly generated ALS.")
                videos.append(relative.as_posix())
    if len(videos) > 1:
        raise ConversionError("Expected at most one ALS reference video.")
    if not clip_ids or len(clip_ids) != len(list(live.iter("AudioClip"))):
        raise ConversionError("ALS contains no audio clips or unexpected non-Arrangement audio clips.")
    for reference in live.iter("FileRef"):
        if reference in clip_refs:
            continue
        if any(node.get("Value") for node in reference if node.tag in ("Path", "RelativePath")):
            raise ConversionError("Unexpected media reference outside the Arrangement.")
    return {"path": path.name, "track_count": len(tracks), "clip_count": len(clip_ids),
            "media_count": len(refs), "media_paths": sorted(relative.as_posix() for relative in refs),
            "tempo": str(tempo),
            **automation,
            "reference_video": videos[0] if videos else None, "reference_video_muted": reference_video_muted,
            "verification": "structure_and_project_relative_media", "live_playback_verified": False}
