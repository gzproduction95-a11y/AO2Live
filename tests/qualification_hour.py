"""Optional real one-hour AAF and MOV conversion and sync qualification."""

from fractions import Fraction as F
import hashlib
import json
from pathlib import Path
import struct
import subprocess
import sys
from tempfile import TemporaryDirectory
import time
import wave

import aaf2

from sessionconvert.als import ARRANGEMENT, field, read_xml


RATE = 48000
FPS = F(30000, 1001)
COUNT = 107892
START_TIMECODE = "01:00:00;00"
MARKS = [(17, 25), (35963, 36010), (72001, 72021), (107863, 107888)]
WIDTH, HEIGHT = 96, 64


def audio_index(frame):
    ideal = frame * RATE / FPS
    return (2 * ideal.numerator + ideal.denominator) // (2 * ideal.denominator)


def generate_aaf(case):
    source_audio = case / "click.wav"
    with wave.open(str(source_audio), "wb") as wav:
        wav.setparams((1, 2, RATE, 0, "NONE", "not compressed"))
        wav.writeframes(struct.pack("<256h", 12000, *([0] * 255)))
    project = case / "hour.aaf"
    with aaf2.open(str(project), 'w') as aaf:
        composition = aaf.create.CompositionMob("Hour Synchronization")
        aaf.content.mobs.append(composition)
        timeline_tc = composition.create_timeline_slot(str(FPS))
        timeline_tc.segment = aaf.create.Timecode(30, drop=True, length=COUNT)
        timeline_tc.segment.start = COUNT
        master = aaf.create.MasterMob("Sync Pulse")
        aaf.content.mobs.append(master)
        input_slot = master.import_audio_essence(str(source_audio))
        total = audio_index(COUNT)
        for track_index, frames in enumerate(zip(*MARKS), 1):
            track = composition.create_sound_slot(RATE)
            track.name = f"Sync {track_index}"
            event_end = 0
            for frame in frames:
                sample = audio_index(frame)
                track.segment.components.append(aaf.create.Filler("sound", sample - event_end))
                track.segment.components.append(master.create_source_clip(input_slot.slot_id, start=0, length=256))
                event_end = sample + 256
            track.segment.components.append(aaf.create.Filler("sound", total - event_end))
            track.segment.length = total
    source_audio.unlink()
    return project


def generate_video(case):
    source_movie = case / "reference.mov"
    marks = "+".join(f"eq(n,{frame})" for pair in MARKS for frame in pair)
    video_filter = ("drawtext=fontfile=/System/Library/Fonts/Menlo.ttc:text=%{n}:x=4:y=3:fontsize=15:"
                    f"fontcolor=white,drawbox=x=0:y=26:w=iw:h=38:color=white:t=fill:enable='{marks}'")
    subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi", "-i",
                    f"color=black:s={WIDTH}x{HEIGHT}:r={FPS}", "-vf", video_filter,
                    "-filter_threads", "2", "-frames:v", str(COUNT),
                    "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
                    "-timecode", START_TIMECODE, source_movie], check=True, timeout=90)
    return source_movie


def verify_roundtrip(base, project, picture):
    start = time.monotonic()
    process = subprocess.run([sys.executable, "-m", "sessionconvert", "convert", project, "--video", picture,
                              "--video-format", "mov-h264", "--bit-depth", "16", "--sample-rate", str(RATE),
                              "--export", "stems,als", "--output", base / "converted"],
                             check=False, capture_output=True, text=True, timeout=180)
    outputs = json.loads(process.stdout)
    if process.returncode != 3:
        raise RuntimeError(process.stderr + process.stdout)
    stems, als = (Path(outputs["exports"][mode]["directory"]) for mode in ("stems", "als"))
    report = json.loads((stems / "Conversion_Report.json").read_text())
    assert report["video_sync"] == "embedded timecode"
    assert report["timecode"]["frames"] == COUNT
    assert F(report["video_start_from_origin"]) == 0
    assert report["audio_frames"] == audio_index(COUNT)
    assert report["outputs"]["video"]["frames"] == COUNT
    assert report["outputs"]["video"]["reencoded"]
    assert abs(F(report["video_minus_audio_duration"])) <= F(1, RATE)
    set_info = json.loads((als / "Conversion_Report.json").read_text())
    assert set_info["reference_video_in_arrangement"]
    live = read_xml(als / set_info["outputs"]["als"]["path"]).find("LiveSet")
    tracks = live.findall("Tracks/AudioTrack")
    assert len(tracks) == 3
    assert hashlib.sha256((stems / report["outputs"]["video"]["path"]).read_bytes()).digest() == hashlib.sha256(
        (als / set_info["outputs"]["video"]["path"]).read_bytes()).digest()
    marks_to_check = sorted({frame + shift for group in MARKS for frame in group for shift in (-1, 0, 1)})
    select = "+".join(f"eq(n\\,{frame})" for frame in marks_to_check)
    decoded = subprocess.check_output(
        ["ffmpeg", "-v", "error", "-i", stems / report["outputs"]["video"]["path"],
         "-vf", f"select={select},crop=2:2:48:46,format=gray", "-fps_mode", "passthrough",
         "-f", "rawvideo", "pipe:1"], timeout=60,
    )
    assert len(decoded) == len(marks_to_check) * 4
    white_frames = [frame for i, frame in enumerate(marks_to_check) if decoded[4 * i] > 128]
    assert white_frames == sorted(frame for group in MARKS for frame in group)
    results = []
    for track, stem, frame_numbers in zip(tracks, report["outputs"]["stems"], zip(*MARKS)):
        clips = list(track.find(ARRANGEMENT))
        assert len(clips) == len(frame_numbers)
        with wave.open(str(stems / stem["path"]), "rb") as audio:
            assert audio.getnframes() == audio_index(COUNT)
            for clip, frame in zip(clips, frame_numbers):
                expected = audio_index(frame)
                audio.setpos(expected - 4)
                block = struct.unpack("<9h", audio.readframes(9))
                assert block == (0, 0, 0, 0, 12000, 0, 0, 0, 0)
                live_position = F(field(clip, "CurrentStart")) * RATE / 2
                sample_error = abs(live_position - expected)
                assert sample_error < 1
                ideal = frame * RATE / FPS
                results.append({"track": stem["track_id"], "video_frame": frame, "audio_sample": expected,
                                "audio_video_offset_samples": float(expected - ideal),
                                "als_position_error_samples": float(sample_error)})
    return {"elapsed_seconds": round(time.monotonic() - start, 2),
            "video_frame_rate": str(FPS), "video_frame_count": COUNT,
            "source_timecode": START_TIMECODE, "audio_sample_rate": RATE,
            "audio_samples_per_track": audio_index(COUNT), "video_reencoded": True,
            "format": "AAF + H.264 MOV",
            "audio_video_duration_difference_seconds": report["video_minus_audio_duration"], "sync_marks": results}


def main():
    with TemporaryDirectory(prefix="sessionconvert-hour-") as directory:
        case = Path(directory)
        result = verify_roundtrip(case, generate_aaf(case), generate_video(case))
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
