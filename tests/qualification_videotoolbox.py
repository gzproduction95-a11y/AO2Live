"""Qualify both CLI exports with an ARM64 FFmpeg build without libx264."""

import argparse
from fractions import Fraction
import json
from pathlib import Path
import platform
import shutil
import struct
import subprocess
import sys
from tempfile import TemporaryDirectory
import wave

from sessionconvert.als import ARRANGEMENT, field, read_xml
from sessionconvert.media import ffmpeg
from tests.fixtures import RATE, make_aaf


FPS = Fraction(24000, 1001)
WIDTH, HEIGHT = 320, 180
VIDEO_OFFSET = 2
SOURCE_COLORS = "RRRRRRBBBBBB"
OUTPUT_COLORS = "K" * VIDEO_OFFSET + SOURCE_COLORS
OUTPUT_SAMPLES = int(len(OUTPUT_COLORS) * RATE / FPS)
EXPECTED_STEMS = ({4900: (16384,), 7600: (-8192,)}, {333: (8192, -4096)})
EXPECTED_CLIPS = ((4800, 7400), (200,))


def runtime():
    if (platform.system(), platform.machine()) != ("Darwin", "arm64"):
        raise RuntimeError("This qualification requires an Apple Silicon Mac.")
    listed = subprocess.check_output(["ffmpeg", "-hide_banner", "-encoders"], text=True, timeout=10)
    encoders = {parts[1] for line in listed.splitlines()
                if len(parts := line.split()) >= 2 and len(parts[0]) == 6 and parts[0][0] == "V"}
    if "libx264" in encoders or "h264_videotoolbox" not in encoders:
        raise RuntimeError("Put a VideoToolbox-capable FFmpeg build without libx264 first on PATH.")
    ffmpeg_info = subprocess.check_output(["ffmpeg", "-version"], text=True, timeout=10).splitlines()
    ffprobe_info = subprocess.check_output(["ffprobe", "-version"], text=True, timeout=10).splitlines()
    return {
        "architecture": platform.machine(),
        "macos": platform.mac_ver()[0],
        "ffmpeg": ffmpeg_info[0],
        "ffprobe": ffprobe_info[0],
        "configuration": next(line.removeprefix("configuration: ") for line in ffmpeg_info
                              if line.startswith("configuration: ")),
        "libx264_available": False,
    }


def source_picture(path):
    ffmpeg("-f", "lavfi", "-i", f"color=red:s={WIDTH}x{HEIGHT}:r={FPS}",
           "-f", "lavfi", "-i", f"color=blue:s={WIDTH}x{HEIGHT}:r={FPS}",
           "-filter_complex", "[0:v]trim=end_frame=6[r];[1:v]trim=end_frame=6[b];[r][b]concat=n=2:v=1:a=0[v]",
           "-map", "[v]", "-r", FPS, "-frames:v", len(SOURCE_COLORS), "-c:v", "mpeg4", path)


def cli(engine, *args, accepted=(0,)):
    result = subprocess.run([*engine, *map(str, args)],
                            capture_output=True, text=True, timeout=90)
    if result.returncode not in accepted:
        raise RuntimeError(result.stdout + result.stderr)
    return json.loads(result.stdout)


def check_picture(path):
    actual = json.loads(subprocess.check_output([
        "ffprobe", "-v", "error", "-select_streams", "v:0", "-show_packets",
        "-show_streams", "-show_entries", "stream=codec_name,width,height,avg_frame_rate,time_base:packet=pts",
        "-of", "json", path,
    ], timeout=30))
    stream, = actual["streams"]
    assert stream["codec_name"] == "h264", stream
    assert (stream["width"], stream["height"]) == (WIDTH, HEIGHT), stream
    assert Fraction(stream["avg_frame_rate"]) == FPS, stream
    timestamps = sorted(int(packet["pts"]) * Fraction(stream["time_base"]) for packet in actual["packets"])
    assert timestamps == [index / FPS for index in range(len(OUTPUT_COLORS))], timestamps

    rgb = subprocess.check_output([
        "ffmpeg", "-v", "error", "-i", path, "-map", "0:v:0", "-vf", "scale=1:1,format=rgb24",
        "-f", "rawvideo", "pipe:1",
    ], timeout=30)
    colors = "".join("K" if max(red, green, blue) < 12 else "R" if red > blue else "B"
                     for red, green, blue in struct.iter_unpack("BBB", rgb))
    assert colors == OUTPUT_COLORS, colors
    return colors


def qualify(engine, workspace, project, video, container, template, encoder=None):
    options = ["--als-template", template] if template else []
    if encoder:
        options += ["--h264-encoder", encoder]
    result = cli(engine, "convert", project, "--export", "stems,als", "--output", workspace,
                 "--video", video, "--video-offset", VIDEO_OFFSET, "--video-format", f"{container}-h264",
                 "--sample-rate", RATE, "--bit-depth", 16, *options, accepted=(0, 3))
    outputs = result["exports"]
    assert outputs["stems"]["status"] == "Success", outputs
    stems, ableton = (Path(outputs[mode]["directory"]) for mode in ("stems", "als"))
    stems_report, als_report = (json.loads((path / "Conversion_Report.json").read_text(encoding="utf-8"))
                               for path in (stems, ableton))
    stem_outputs, als_outputs = stems_report["outputs"], als_report["outputs"]
    assert stems_report["video_sync"] == "manual frame offset"
    assert Fraction(stems_report["video_start_from_origin"]) == VIDEO_OFFSET / FPS
    assert Fraction(stems_report["video_minus_audio_duration"]) == 0
    assert als_report["reference_video_in_arrangement"], als_report["warnings"]
    for report in (stem_outputs["video"], als_outputs["video"]):
        assert report["reencoded"] and report["encoder"] == "h264_videotoolbox", report
        assert report["frames"] == len(OUTPUT_COLORS) and Fraction(report["frame_rate"]) == FPS, report

    stem_video = stems / stem_outputs["video"]["path"]
    project_video = ableton / als_outputs["video"]["path"]
    assert stem_video.suffix == project_video.suffix == f".{container}"
    assert stem_video.read_bytes() == project_video.read_bytes()
    colors = check_picture(stem_video)

    wavs = stem_outputs["stems"]
    assert len(wavs) == len(EXPECTED_STEMS)
    for stem, expected in zip(wavs, EXPECTED_STEMS):
        with wave.open(str(stems / stem["path"]), "rb") as wav:
            rate, samples, channels = wav.getframerate(), wav.getnframes(), wav.getnchannels()
            assert (rate, samples) == (RATE, OUTPUT_SAMPLES)
            frames = struct.iter_unpack("<" + "h" * channels, wav.readframes(samples))
            assert {index: frame for index, frame in enumerate(frames) if any(frame)} == expected

    tracks = read_xml(ableton / als_outputs["als"]["path"]).findall("LiveSet/Tracks/AudioTrack")
    assert len(tracks) == len(EXPECTED_CLIPS) + 1
    for track, positions in zip(tracks[:-1], EXPECTED_CLIPS):
        clips = list(track.find(ARRANGEMENT))
        assert len(clips) == len(positions)
        for clip, position in zip(clips, positions):
            assert abs(Fraction(field(clip, "CurrentStart")) * RATE / 2 - position) < Fraction(1, 2)
    video_clip, = tracks[-1].find(ARRANGEMENT)
    assert field(video_clip, "CurrentStart") == "0"
    assert abs(Fraction(field(video_clip, "CurrentEnd")) / 2 - len(OUTPUT_COLORS) / FPS) < Fraction(1, 10**12)
    assert field(video_clip, "SampleRef/FileRef/RelativePath") == als_outputs["video"]["path"]
    assert cli(engine, "verify", stems)["status"] == "pass"
    return ableton, {"format": container, "encoder_preference": encoder or "auto",
                     "encoder": stem_outputs["video"]["encoder"], "frame_colors": colors,
                     "audio_samples_per_stem": OUTPUT_SAMPLES, "audio_clips": sum(map(len, EXPECTED_CLIPS))}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--als-template", type=Path, help="Use a specific Ableton Live 12 template file")
    parser.add_argument("--engine", type=Path, help="Test a packaged sessionconvert launcher")
    args = parser.parse_args()
    engine = [str(args.engine.resolve(strict=True))] if args.engine else [sys.executable, "-m", "sessionconvert"]
    version = runtime()
    with TemporaryDirectory(prefix="sessionconvert-videotoolbox-") as directory:
        workspace = Path(directory).resolve()
        sources = workspace / "Source media"
        sources.mkdir()
        project, _ = make_aaf(sources)
        video = sources / "MPEG-4 input.mov"
        source_picture(video)
        cases = [qualify(engine, workspace / container, project, video, container, args.als_template, encoder)
                 for container, encoder in (("mov", None), ("mp4", "videotoolbox"))]
        shutil.rmtree(sources)
        for ableton, report in cases:
            moved = ableton.rename(ableton.with_name("Relocated Ableton Project"))
            assert cli(engine, "verify", moved)["status"] == "pass"
            report["moved_als_verified_offline"] = True
    print(json.dumps({"runtime": version, "packaged_engine": args.engine is not None,
                      "frame_rate": str(FPS), "frame_count": len(OUTPUT_COLORS),
                      "cases": [report for _, report in cases]}, indent=2))


if __name__ == "__main__":
    main()
