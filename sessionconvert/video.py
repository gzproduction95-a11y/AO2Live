from dataclasses import dataclass
from math import ceil, floor
from pathlib import Path
import subprocess

from .media import ConversionError, duration, ffmpeg, probe
from .timeline import FRAME_RATES, Shot, Time, Timecode, ZERO, ticks


H264_ENCODERS = {
    "libx264": ("libx264", "-crf", "18", "-preset", "fast"),
    "videotoolbox": ("h264_videotoolbox", "-q:v", "65", "-allow_sw", "1"),
}


@dataclass(frozen=True)
class VideoSource:
    path: Path
    rate: Time
    length: Time
    width: int
    height: int
    codec: str
    stream: dict
    audio: dict
    timecode: str

    @property
    def rate_differs(self):
        declared = self.stream.get("r_frame_rate")
        average = self.stream.get("avg_frame_rate")
        return (declared not in (None, "0/0") and average not in (None, "0/0")
                and Time(declared) != Time(average))

    @property
    def sar(self):
        value = self.stream.get("sample_aspect_ratio")
        return Time(value.replace(":", "/")) if value not in (None, "N/A", "0:1") else Time(1)

    @property
    def rotation(self):
        return next((item["rotation"] for item in self.stream.get("side_data_list", ())
                     if "rotation" in item), 0)


def picture(path):
    if not path.is_file():
        raise ConversionError(f"Video file not found: {path}")
    metadata = probe(path)
    streams = metadata["streams"]
    stream = next((s for s in streams if s["codec_type"] == "video"
                   and not s.get("disposition", {}).get("attached_pic")), None)
    if not stream:
        raise ConversionError(f"No video stream: {path}")
    rate = Time(stream.get("avg_frame_rate", "0").replace("0/0", "0"))
    if rate not in FRAME_RATES:
        declared = Time(stream.get("r_frame_rate", "0").replace("0/0", "0"))
        if declared in FRAME_RATES:
            rate = declared
    length = duration(stream)
    if rate <= 0 or not length or length <= 0:
        raise ConversionError(f"Video frame rate or duration could not be read: {path}")
    timecode = next((s.get("tags", {}).get("timecode") for s in [stream, *streams, metadata["format"]]
                     if s.get("tags", {}).get("timecode")), None)
    audio = next((s for s in streams if s["codec_type"] == "audio"), None)
    return VideoSource(path, rate, length, int(stream["width"]), int(stream["height"]),
                       stream["codec_name"], stream, audio, timecode)


def select_picture(timeline, reference, offset, smpte):
    if reference is None:
        return timeline.shots, timeline.frame_rate, f"{timeline.format} picture track" if timeline.shots else None
    video = picture(reference)
    if offset is not None:
        start = timeline.start + Time(offset, video.rate)
        basis = "manual frame offset"
    else:
        tc = timeline.timecode
        label = smpte or video.timecode
        if not tc or not label or (smpte is None and tc.rate != video.rate):
            raise ConversionError("Reference video needs --video-offset FRAMES or compatible SMPTE timecodes.")
        reference_tc = Timecode.parse(label, video.rate)
        if reference_tc.drop != tc.drop or tc.rate != video.rate or reference_tc.nominal != tc.nominal:
            raise ConversionError("Reference and project timecode counting modes differ. Set --video-offset.")
        start = tc.position + reference_tc.time - tc.time
        basis = "manual SMPTE timecode" if smpte else "embedded timecode"
        day = tc.day_duration
        # Solve for day offsets where the two half-open intervals overlap.
        first_day = floor((timeline.start - start - video.length) / day) + 1
        last_day = ceil((timeline.end - start) / day) - 1
        if first_day == last_day:
            if first_day:
                start += first_day * day
                basis += " (midnight rollover)"
        elif first_day < last_day or abs(start - timeline.start) >= day / 2:
            raise ConversionError("Timecodes do not establish a unique day for this reference. Set --video-offset.")
    return (Shot(reference, reference.name, start, ZERO, video.length),), video.rate, basis


def check_video(path, rate, frames):
    actual = picture(path)
    declared_frames = int(actual.stream.get("nb_frames", 0) or 0)
    if actual.length != Time(frames, rate) or actual.rate != rate or declared_frames != frames:
        raise ConversionError(f"Output video failed frame count or rate validation: {path.name}")
    if Time(actual.stream.get("start_time", "0")) != 0:
        raise ConversionError(f"Output video starts after time zero: {path.name}")
    return actual


def h264_options(preference):
    listing = ffmpeg("-encoders").stdout.decode(errors="replace")
    available = {fields[1] for line in listing.splitlines()
                 if len(fields := line.split(None, 2)) == 3 and fields[0].startswith("V")}
    choices = H264_ENCODERS if preference == "auto" else (preference,)
    for name in choices:
        options = H264_ENCODERS[name]
        if options[0] in available:
            return options
    if preference != "auto":
        raise ConversionError(f"FFmpeg does not include the requested H.264 encoder: {H264_ENCODERS[preference][0]}")
    raise ConversionError("FFmpeg needs libx264 or h264_videotoolbox for H.264 output. "
                          "Select mov-prores-proxy to use ProRes instead.")


def render_picture(shots, rate, origin, end, format_name, keep_audio, output, *, h264_encoder="auto"):
    pictures = {path: picture(path) for path in dict.fromkeys(shot.path for shot in shots if shot.path)}
    if not pictures:
        raise ConversionError("No source picture is available. Provide a synchronized reference video.")
    primary = next(iter(pictures.values()))
    rate = rate or primary.rate
    if rate not in FRAME_RATES:
        raise ConversionError(f"The picture uses an unsupported frame rate: {rate}")
    geometry = primary.width, primary.height, primary.sar
    if any((item.width, item.height, item.sar) != geometry for item in pictures.values()):
        raise ConversionError("Picture sources have different display geometry. Use one editorial reference video.")
    total = ticks(end - origin, rate)
    if total <= 0:
        raise ConversionError("The selected interval rounds to zero video frames.")
    extension = ".mp4" if format_name == "mp4-h264" else ".mov"
    target = output / ("Reference_Video" + extension)
    only = shots[0] if len(shots) == 1 and shots[0].path else None
    source_full_length = bool(only and only.length == primary.length == Time(total, rate))
    audio_start = Time(primary.audio.get("start_time", "0")) if primary.audio else ZERO
    if keep_audio and (not only or not source_full_length or only.start != origin or only.offset or audio_start):
        raise ConversionError("Keeping video audio requires a single full-length reference starting at the output origin.")
    # Keep Auto conservative: exact geometry and source video packet timestamps are needed for stream copy.
    if (format_name == "auto" and only and only.start == origin and not only.offset
            and source_full_length and primary.codec in {"h264", "prores"} and primary.rate == rate
            and not primary.rate_differs and primary.stream.get("nb_frames") == str(total)
            and Time(primary.stream.get("start_time", "0")) == 0
            and primary.path.suffix.lower() in {".mov", ".mp4"}
            and _uniform_packets(primary, rate)):
        copy = ["-map", f"0:{primary.stream['index']}", "-c:v", "copy"]
        if keep_audio and primary.audio:
            copy.extend(["-map", f"0:{primary.audio['index']}", "-c:a", "copy"])
        ffmpeg("-protocol_whitelist", "file", "-i", primary.path, *copy, "-map_metadata", "-1",
               "-movflags", "+faststart", target)
        encoder = "copy"
    else:
        if any(source.rotation for source in pictures.values()):
            raise ConversionError("Re-encoding rotated picture is unsupported. Provide an upright editorial reference.")
        pixel_format = "yuv422p10le" if format_name == "mov-prores-proxy" else "yuv420p"
        args = ["-filter_complex_threads", "2"]
        inputs = {path: index for index, path in enumerate(pictures)}
        for path in inputs:
            args += ["-protocol_whitelist", "file", "-i", path]
        graph = []
        labels = []
        cursor = 0

        def black(frames):
            label = f"segment{len(labels)}"
            graph.append(f"color=c=black:s={primary.width}x{primary.height}:r={rate},"
                         f"trim=end_frame={frames},setsar={primary.sar}:max=65535,format={pixel_format}[{label}]")
            labels.append(f"[{label}]")

        for shot in sorted(shots, key=lambda item: item.start):
            left = max(0, ticks(shot.start - origin, rate))
            right = min(total, ticks(shot.start + shot.length - origin, rate))
            if right <= left or not shot.path:
                continue
            if left < cursor:
                raise ConversionError("Overlapping picture edits require one editorial reference video.")
            if left > cursor:
                black(left - cursor)
            source = pictures[shot.path]
            first = ticks(shot.offset + max(ZERO, origin - shot.start), rate)
            length = right - left
            if first < 0 or first + length > ticks(source.length, rate):
                raise ConversionError(f"Picture edit extends outside source: {shot.name}")
            label = f"segment{len(labels)}"
            graph.append(f"[{inputs[shot.path]}:{source.stream['index']}]setpts=PTS-STARTPTS,fps={rate},"
                         f"trim=start_frame={first}:end_frame={first + length},setpts=PTS-STARTPTS,"
                         f"setsar={primary.sar}:max=65535,format={pixel_format}[{label}]")
            labels.append(f"[{label}]")
            cursor = right

        if cursor < total:
            black(total - cursor)
        join = f"concat=n={len(labels)}:v=1:a=0" if len(labels) > 1 else "null"
        graph.append("".join(labels) + f"{join},settb=1/{rate.numerator},setpts=N*{rate.denominator}[v]")
        args += ["-filter_complex", ";".join(graph), "-map", "[v]"]
        if keep_audio and primary.audio:
            args += ["-map", f"0:{primary.audio['index']}", "-c:a", "aac"]
        if format_name == "mov-prores-proxy":
            encoder = "prores_ks"
            args += ["-c:v", encoder, "-profile:v", "proxy"]
        else:
            options = h264_options(h264_encoder)
            encoder = options[0]
            args += ["-c:v", *options]
        args += ["-pix_fmt", pixel_format, "-r", str(rate), "-frames:v", str(total), "-map_metadata", "-1",
                 "-movflags", "+faststart", target]
        ffmpeg(*args)
    observed = check_video(target, rate, total)
    if (observed.width, observed.height, observed.sar) != geometry:
        raise ConversionError("Output video altered the source display geometry.")
    return {"path": target.name, "width": observed.width, "height": observed.height,
            "sample_aspect_ratio": str(observed.sar), "frames": total, "frame_rate": str(rate),
            "reencoded": encoder != "copy", "encoder": encoder,
            "time_quantization_error": str(Time(total, rate) - (end - origin)),
            "source_rate_discrepancy": any(item.rate_differs for item in pictures.values()),
            "reference_audio": bool(keep_audio and primary.audio)}


def _uniform_packets(source, rate):
    """Qualify stream copy only when every presentation timestamp is on the CFR grid."""
    step = Time(1) / (rate * Time(source.stream["time_base"]))
    if step.denominator != 1:
        return False
    args = ["ffprobe", "-v", "error", "-protocol_whitelist", "file",
            "-select_streams", str(source.stream["index"]), "-show_entries",
            "packet=pts", "-of", "csv=p=0", str(source.path)]
    with subprocess.Popen(args, stdout=subprocess.PIPE, text=True) as process:
        try:
            pending = set()
            next_index = 0
            for line in process.stdout:
                if not line.strip():
                    continue
                try:
                    value = int(line.partition(",")[0])
                except ValueError:
                    return False
                index, remainder = divmod(value, step.numerator)
                if remainder or not next_index <= index <= next_index + 64 or index in pending:
                    return False
                pending.add(index)
                while next_index in pending:
                    pending.remove(next_index)
                    next_index += 1
            return process.wait() == 0 and not pending and next_index == int(source.stream["nb_frames"])
        finally:
            if process.poll() is None:
                process.kill()
