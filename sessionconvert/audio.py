from array import array
from bisect import bisect_right
from collections import OrderedDict
from contextlib import ExitStack, contextmanager
from itertools import repeat
import math
from pathlib import Path
import struct
import subprocess
from tempfile import TemporaryFile

from .media import ConversionError, audio_stream, duration, ffmpeg, probe, safe_name
from .timeline import Time, ZERO, automation_points, ticks

CODECS = {"16": "pcm_s16le", "24": "pcm_s24le", "float32": "pcm_f32le"}
BLOCK = 8192
OPEN_AUDIO_FILES = 32
ANY_CHANNEL_LAYOUT = object()


class DecodedSources:
    """Resample each selected stream once and store its interleaved float samples."""

    def __init__(self, scratch, rate):
        self.scratch = scratch
        self.rate = rate
        self.files = {}
        self.probes = {}

    def get(self, path, ordinal=0):
        key = path, ordinal
        if key not in self.files:
            stream = audio_stream(probe(path, cache=self.probes), ordinal)
            if stream is None or not stream.get("channels"):
                raise ConversionError(f"Audio stream {ordinal + 1} is absent or unreadable: {path.name}.")
            channels = int(stream["channels"])
            target = self.scratch / f"audio-{len(self.files)}.f32"
            ffmpeg("-protocol_whitelist", "file", "-i", path, "-map", f"0:a:{ordinal}",
                   "-ar", self.rate, "-c:a", "pcm_f32le", "-f", "f32le", target)
            self.files[key] = (target, channels, target.stat().st_size // (channels * 4))
        return self.files[key]


class AudioFileHandles:
    def __init__(self, limit=OPEN_AUDIO_FILES):
        self.limit = limit
        self.files = OrderedDict()

    def __enter__(self):
        return self

    def __exit__(self, *exc_info):
        for handle in self.files.values():
            handle.close()

    def get(self, path):
        if path in self.files:
            self.files.move_to_end(path)
        else:
            if len(self.files) >= self.limit:
                self.files.popitem(last=False)[1].close()
            self.files[path] = path.open("rb")
        return self.files[path]


def prepare_source(source, timeline, decoded):
    parts = [timeline.sources[item] for item in source.channel_sources] or [source]
    if any(not part.path or not part.channels for part in parts):
        raise ConversionError(f"Unresolved audio: {source.name}")
    return [(decoded.get(part.path, part.audio_stream), part.channel) for part in parts]


def gain_values(points, start, length):
    """Evaluate an envelope at discrete samples, taking the right value at a jump."""
    point = max(0, bisect_right(points, (start, math.inf)) - 1)
    for index in range(start, start + length):
        while point + 1 < len(points) and points[point + 1][0] <= index:
            point += 1
        x, value = points[point]
        if index >= x and point + 1 < len(points):
            x1, value1 = points[point + 1]
            value += (value1 - value) * (index - x) / (x1 - x)
        yield value


def add_clip(buffer, output_channels, start, count, placed, handles, rate):
    clip, clip_start, clip_end, source_start, parts, points = placed
    left = max(start, clip_start)
    right = min(start + count, clip_end)
    local = left - clip_start
    length = right - left
    if length <= 0:
        return
    fade_in, fade_out, in_offset, out_offset = (
        ticks(value, rate) for value in (clip.fade_in, clip.fade_out, clip.fade_in_offset, clip.fade_out_offset)
    )
    envelope = []
    values = gain_values(points, local, length) if points else None
    for index in range(local, local + length):
        gain = clip.gain
        if fade_in:
            gain *= min(1.0, (index + in_offset) / fade_in)
        if fade_out:
            gain *= min(1.0, (clip_end - clip_start - index + out_offset) / fade_out)
        if values is not None:
            gain *= next(values)
        envelope.append(gain)

    destination_channel = 0
    pcm_blocks = {}
    for (path, channels, frames), selected in parts:
        if path not in pcm_blocks:
            begin_frame = source_start + local
            expected = min(length, max(0, frames - begin_frame))
            handle = handles.get(path)
            handle.seek(begin_frame * channels * 4)
            data = array("f")
            data.frombytes(handle.read(expected * channels * 4))
            if len(data) != expected * channels:
                raise ConversionError(f"Decoded audio is truncated: {clip.id}")
            pcm_blocks[path] = (expected, data)
        expected, data = pcm_blocks[path]
        indexes = range(channels) if selected < 0 else (selected,)
        for channel in indexes:
            for i in range(expected):
                out = (left - start + i) * output_channels + destination_channel
                buffer[out] += data[i * channels + channel] * envelope[i]
            destination_channel += 1


def stereo_balance(pan):
    gain = math.cos(pan * math.pi / 2) if abs(pan) < 1 else 0.0
    return (gain, 1.0) if pan > 0 else (1.0, gain)


def fader_gains(track, channels):
    """Convert normalized track pan to mono pan or stereo balance."""
    volume = 1.0 if track.volume_envelope or track.volume is None else track.volume
    pan = 0.0 if track.pan is None else track.pan
    if not math.isfinite(volume) or volume < 0 or not -1 <= pan <= 1:
        raise ConversionError(f"Invalid mixer settings on track: {track.name}")
    volume = 0.0 if track.mute else volume
    if channels == 1 and track.pan is not None:
        return volume * (1 - pan) / 2, volume * (1 + pan) / 2
    if not pan:
        return (volume,) * channels
    if channels == 2:
        return tuple(volume * gain for gain in stereo_balance(pan))
    raise ConversionError(f"Post-fader pan requires mono or stereo: {track.name}")


@contextmanager
def wav_writer(path, rate, channels, bit_depth, channel_layout=None):
    args = ["ffmpeg", "-hide_banner", "-nostdin", "-v", "error", "-xerror", "-n",
            "-f", "f32le", "-ar", str(rate), "-ac", str(channels)]
    if channel_layout:
        args.extend(["-channel_layout", channel_layout])
    args.extend(["-i", "pipe:0", "-map_metadata", "-1", "-c:a", CODECS[bit_depth],
                 "-rf64", "auto", str(path)])
    with TemporaryFile() as stderr:
        try:
            process = subprocess.Popen(args, stdin=subprocess.PIPE, stderr=stderr)
        except FileNotFoundError as exc:
            raise ConversionError("FFmpeg is required for WAV output.") from exc
        try:
            yield process.stdin
            process.stdin.close()
            if process.wait():
                stderr.seek(0)
                raise ConversionError(stderr.read().decode(errors="replace").strip())
        except BrokenPipeError as exc:
            process.wait()
            stderr.seek(0)
            raise ConversionError(stderr.read().decode(errors="replace").strip()) from exc
        finally:
            if process.poll() is None:
                process.kill()
                process.wait()
            if not process.stdin.closed:
                process.stdin.close()


def clear_channel_mask(path):
    """Mark the generated WAVEFORMATEXTENSIBLE stream as positional channels."""
    with path.open("r+b") as handle:
        header = handle.read(12)
        if header[:4] in (b"RIFF", b"RF64") and header[8:] == b"WAVE":
            while len(chunk := handle.read(8)) == 8:
                name, size = struct.unpack("<4sI", chunk)
                if name == b"fmt ":
                    if size >= 40 and handle.read(2) == b"\xfe\xff":
                        handle.seek(18, 1)
                        handle.write(bytes(4))
                        return
                    break
                if name == b"data":
                    break
                handle.seek(size + (size & 1), 1)
    raise ConversionError(f"Output WAV has no multichannel format header: {path.name}")


def sample_automation(points, rate, origin=ZERO):
    return tuple(automation_points((ticks(time - origin, rate), value) for time, value in points))


def gain_points(clip, rate):
    return sample_automation(clip.envelope, rate)


def render_clip_gain(clip, source, target, decoded, rate, *, track_points=()):
    """Apply a clip's linear gain and fades to only its edited source interval."""
    part = decoded.get(source)
    _, channels, source_frames = part
    offset = ticks(clip.offset, rate)
    frames = math.ceil(clip.length * rate)
    if not (0 <= offset < source_frames and 0 < frames <= source_frames - offset + 1):
        raise ConversionError(f"Clip requests samples outside source media: {clip.id}")
    placed = (clip, 0, frames, offset, [(part, -1)], gain_points(clip, rate))
    with AudioFileHandles() as handles, wav_writer(target, rate, channels, "float32") as wav:
        for start in range(0, frames, BLOCK):
            count = min(BLOCK, frames - start)
            block = array("f", [0.0]) * (count * channels)
            add_clip(block, channels, start, count, placed, handles, rate)
            if track_points:
                block = array("f", (block[frame * channels + channel] * level
                                    for frame, level in enumerate(gain_values(track_points, start, count))
                                    for channel in range(channels)))
            if not math.isfinite(max(abs(min(block)), abs(max(block)))):
                raise ConversionError(f"Invalid float audio in clip: {clip.id}")
            wav.write(block.tobytes())
    check_wav(target, rate, frames, channels, "float32")
    return frames


def render_stems(timeline, origin, end, rate, bit_depth, output, scratch, post_fader=False, *,
                 split_stereo=False, track_progress=None):
    total_frames = ticks(end - origin, rate)
    if total_frames <= 0:
        raise ConversionError("The selected interval rounds to zero audio samples.")
    decoded = DecodedSources(scratch, rate)
    results = []
    for number, track in enumerate(timeline.tracks, 1):
        channels = track.channels or (1 if not track.clips else None)
        if not channels:
            raise ConversionError(f"Track has mixed or unknown channel layouts: {track.name}")
        gains = fader_gains(track, channels) if post_fader else None
        automation = sample_automation(track.volume_envelope, rate, origin) if post_fader else ()
        panning = sample_automation(track.pan_envelope, rate, origin) if post_fader else ()
        if panning and (channels != 1 or any(not -1 <= pan <= 1 for _, pan in panning)):
            raise ConversionError(f"Invalid mono pan automation on track: {track.name}")
        if panning and len(gains) == 1:
            gains = (gains[0], 0.0)
        output_channels = len(gains) if gains else channels
        layouts = {timeline.sources[clip.source].channel_layout for clip in track.clips} if channels > 2 else set()
        layout = layouts.pop() if len(layouts) == 1 else None
        name = f"{number:02d}_{safe_name(track.name)}"
        split = split_stereo and output_channels == 2
        sides = ("L", "R") if split else (None,)
        paths = [output / (f"{name}_{side}.wav" if side else f"{name}.wav") for side in sides]
        file_channels = 1 if split else output_channels
        placements = []
        for clip in track.clips:
            first = ticks(clip.start - origin, rate)
            last = ticks(clip.end - origin, rate)
            offset = ticks(clip.offset, rate)
            if last <= first:
                raise ConversionError(f"Clip is shorter than one output sample: {clip.id}")
            parts = prepare_source(timeline.sources[clip.source], timeline, decoded)
            for (_, _, frames), _ in parts:
                if offset >= frames or offset + last - first > frames + 1:
                    raise ConversionError(f"Clip requests samples outside source media: {clip.id}")
                if offset + last - first == frames + 1:
                    results.append({"warning": f"One silent sample substituted at source EOF: {clip.id}"})
            points = gain_points(clip, rate)
            placements.append((clip, first, last, offset, parts, points))
        placements.sort(key=lambda item: item[1])
        minimums = [0.0] * len(paths)
        maximums = [0.0] * len(paths)
        with AudioFileHandles() as handles, ExitStack() as stack:
            writers = [stack.enter_context(wav_writer(path, rate, file_channels, bit_depth, layout))
                       for path in paths]
            active = []
            next_clip = 0
            for start in range(0, total_frames, BLOCK):
                count = min(BLOCK, total_frames - start)
                active = [clip for clip in active if clip[2] > start]
                while next_clip < len(placements) and placements[next_clip][1] < start + count:
                    active.append(placements[next_clip])
                    next_clip += 1
                out = array("f", [0.0]) * (count * channels)
                if not gains or any(gains):
                    for clip in active:
                        add_clip(out, channels, start, count, clip, handles, rate)
                if panning and active and any(gains):
                    levels = gain_values(automation, start, count) if automation else repeat(1.0)
                    scale = sum(gains) / 2
                    out = array("f", (sample * level * scale * balance
                                      for sample, level, pan in zip(out, levels, gain_values(panning, start, count))
                                      for balance in (1 - pan, 1 + pan)))
                elif automation and active and any(gains):
                    out = array("f", (out[channel % channels + frame * channels] * level * gain
                                      for frame, level in enumerate(gain_values(automation, start, count))
                                      for channel, gain in enumerate(gains)))
                elif gains and output_channels != channels:
                    left_gain, right_gain = gains
                    out = array("f", (sample * gain for sample in out for gain in (left_gain, right_gain)))
                elif gains and active and any(gain != 1.0 for gain in gains):
                    out = array("f", (sample * gains[i % channels] for i, sample in enumerate(out)))
                blocks = (out[::2], out[1::2]) if split else (out,)
                for index, (wav, block) in enumerate(zip(writers, blocks)):
                    if active:
                        low, high = min(block), max(block)
                        if not math.isfinite(low) or not math.isfinite(high):
                            raise ConversionError(f"Invalid float audio in track: {track.name}")
                        minimums[index] = min(minimums[index], low)
                        maximums[index] = max(maximums[index], high)
                    wav.write(block.tobytes())
        for target, side, minimum, maximum in zip(paths, sides, minimums, maximums):
            if file_channels > 2 and not layout:
                clear_channel_mask(target)
            check_wav(target, rate, total_frames, file_channels, bit_depth, layout)
            item = {"path": target.name, "frames": total_frames, "channels": file_channels, "sample_rate": rate,
                    "channel_layout": layout, "track_id": track.id,
                    "mixer": {"pan": track.pan, "volume": track.volume, "mute": track.mute,
                              "volume_envelope": track.volume_envelope,
                              "pan_envelope": track.pan_envelope} if post_fader else None,
                    "peak_linear": max(-minimum, maximum), "clipping_risk": bit_depth != "float32"
                    and (minimum < -1 or maximum > 1 - 2 ** (1 - int(bit_depth)))}
            if side:
                item["stereo_side"] = side
            results.append(item)
        if track_progress:
            track_progress(done=number, total=len(timeline.tracks))
    return results


def check_wav(path, rate, frames, channels, bit_depth, channel_layout=ANY_CHANNEL_LAYOUT):
    stream = probe(path)["streams"][0]
    actual = duration(stream)
    if (int(stream["sample_rate"]) != rate or int(stream["channels"]) != channels
            or stream["codec_name"] != CODECS[bit_depth] or actual != Time(frames, rate)
            or (channels > 2 and channel_layout is not ANY_CHANNEL_LAYOUT
                and stream.get("channel_layout") != channel_layout)):
        raise ConversionError(f"Output WAV verification failed: {Path(path).name}")
