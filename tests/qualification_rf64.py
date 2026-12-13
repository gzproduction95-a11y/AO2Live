"""Optional two-hour 96 kHz stereo RF64 and picture qualification.

Pass a fresh working directory and the packaged arm64 engine. The working
directory retains the output for follow-up checks and needs about 6 GiB free.
"""

from fractions import Fraction
import json
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import time
import wave

import aaf2

from sessionconvert.als import ARRANGEMENT, field, read_xml
from tests.qualification_hour import FPS, START_TIMECODE


RATE = 96000
VIDEO_FRAMES = 215784
MARKS = (17, 35963, 107863, 167600, 167610, 196607, 215770)
PULSE = (12000, -8000)
PULSE_LENGTH = 256


def sample_for(frame):
    return int(Fraction(frame * RATE, FPS) + Fraction(1, 2))


def make_aaf(root):
    sound = root / "Pulse.wav"
    with wave.open(str(sound), "wb") as wav:
        wav.setparams((2, 2, RATE, 0, "NONE", "not compressed"))
        wav.writeframes(struct.pack("<2h", *PULSE) + bytes(4 * (PULSE_LENGTH - 1)))
    project = root / "Two Hour RF64.aaf"
    with aaf2.open(str(project), "w") as file:
        composition = file.create.CompositionMob(project.stem)
        file.content.mobs.append(composition)
        timecode = composition.create_timeline_slot(str(FPS))
        timecode.segment = file.create.Timecode(30, drop=True, length=VIDEO_FRAMES)
        timecode.segment.start = VIDEO_FRAMES // 2
        pulse = file.create.MasterMob("Stereo pulse")
        file.content.mobs.append(pulse)
        source = pulse.import_audio_essence(str(sound))
        track = composition.create_sound_slot(RATE)
        track.name = "Stereo sync"
        cursor = 0
        for frame in MARKS:
            sample = sample_for(frame)
            track.segment.components.append(file.create.Filler("sound", sample - cursor))
            track.segment.components.append(pulse.create_source_clip(source.slot_id, start=0, length=PULSE_LENGTH))
            cursor = sample + PULSE_LENGTH
        total = sample_for(VIDEO_FRAMES)
        track.segment.components.append(file.create.Filler("sound", total - cursor))
        track.segment.length = total
    sound.unlink()
    return project


def make_picture(root):
    movie = root / "Two Hour Reference.mov"
    flashes = "+".join(f"eq(n,{frame})" for frame in MARKS)
    subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi", "-i", f"color=black:s=96x64:r={FPS}",
                    "-vf", f"drawbox=color=white:t=fill:enable='{flashes}'", "-filter_threads", "1",
                    "-frames:v", str(VIDEO_FRAMES), "-c:v", "prores_ks", "-threads", "4", "-profile:v", "proxy",
                    "-timecode", START_TIMECODE, movie], check=True, timeout=240)
    return movie


def verify_audio(path):
    total = sample_for(VIDEO_FRAMES)
    with path.open("rb") as audio:
        assert audio.read(12) == b"RF64\xff\xff\xff\xffWAVE"
        assert audio.read(4) == b"ds64"
        ds64_length, = struct.unpack("<I", audio.read(4))
        sizes = audio.read(ds64_length)
        riff_size, data_size, sample_count = struct.unpack_from("<QQQ", sizes)
        assert (riff_size + 8, data_size, sample_count) == (path.stat().st_size, total * 8, total)
        assert data_size > 2 ** 32
        while True:
            chunk, size = struct.unpack("<4sI", audio.read(8))
            if chunk == b"data":
                assert size == 2 ** 32 - 1
                payload = audio.tell()
                break
            audio.seek(size + size % 2, 1)
        assert payload + data_size == path.stat().st_size
        for frame in MARKS:
            audio.seek(payload + (sample_for(frame) - 1) * 8)
            expected = (0, 0, PULSE[0] / 32768, PULSE[1] / 32768, 0, 0)
            assert struct.unpack("<6f", audio.read(24)) == expected
        audio.seek(-8, 2)
        assert audio.read(8) == bytes(8)
    return {"container": "RF64", "channels": 2, "sample_rate": RATE,
            "samples_per_channel": sample_count, "file_size": riff_size + 8, "data_size": data_size,
            "data_offset": payload}


def run_case(root, engine):
    inputs = root / "Inputs"
    inputs.mkdir()
    source = make_aaf(inputs)
    picture = make_picture(inputs)
    run_engine = ["/usr/bin/env", "-i", "PATH=/usr/bin:/bin", engine]
    start = time.monotonic()
    completed = subprocess.run([*run_engine, "convert", source, "--video", picture, "--video-format", "mov-h264",
                                "--sample-rate", str(RATE), "--bit-depth", "float32", "--export", "stems,als",
                                "--output", root / "Output", "--progress-json"],
                               capture_output=True, text=True, timeout=600)
    elapsed = time.monotonic() - start
    (root / "convert.log").write_text(completed.stderr + completed.stdout, encoding="utf-8")
    assert completed.returncode == 3, completed.stdout
    job = json.loads(completed.stdout)
    assert job["exports"]["stems"]["status"] == "Success"
    assert job["exports"]["als"]["status"] == "Partial Success"
    moved = (root / "Output").rename(root / "双导出 · 搬移后")
    inputs.rename(root / "输入已移走")
    stems, ableton = (moved / Path(job["exports"][mode]["directory"]).name for mode in ("stems", "als"))
    report, als_report = (json.loads((folder / "Conversion_Report.json").read_text()) for folder in (stems, ableton))
    video = report["outputs"]["video"]
    assert video["frames"] == VIDEO_FRAMES and video["reencoded"]
    assert report["video_sync"] == "embedded timecode" and Fraction(report["video_start_from_origin"]) == 0
    assert report["audio_frames"] == sample_for(VIDEO_FRAMES)
    assert abs(Fraction(report["video_minus_audio_duration"])) < Fraction(1, RATE)
    als_video = als_report["outputs"]["video"]["path"]
    assert report["media_sha256"][video["path"]] == als_report["media_sha256"][als_video]
    reference = stems / video["path"]
    wav = stems / report["outputs"]["stems"][0]["path"]
    observed_audio = verify_audio(wav)
    observed_video = [frame + offset for frame in MARKS for offset in (-1, 0, 1)]
    selection = "+".join(f"eq(n\\,{frame})" for frame in observed_video)
    levels = subprocess.check_output(["ffmpeg", "-v", "error", "-i", reference, "-vf",
                                      f"select={selection},crop=2:2:46:30,format=gray",
                                      "-fps_mode", "passthrough", "-f", "rawvideo", "pipe:1"], timeout=140)
    assert len(levels) == len(observed_video) * 4
    assert tuple(frame for index, frame in enumerate(observed_video) if levels[index * 4] > 128) == MARKS
    set_file = ableton / als_report["outputs"]["als"]["path"]
    live = read_xml(set_file).find("LiveSet")
    clips = list(live.find("Tracks/AudioTrack").find(ARRANGEMENT))
    assert len(clips) == len(MARKS)
    errors = []
    for frame, clip in zip(MARKS, clips):
        sample = sample_for(frame)
        position = Fraction(field(clip, "CurrentStart")) * 60 * RATE / Fraction(als_report["outputs"]["als"]["tempo"])
        error = abs(position - sample)
        assert error < 1
        errors.append({"video_frame": frame, "audio_sample": sample, "pcm_byte_offset": observed_audio["data_offset"] + sample * 8,
                       "frame_to_sample_error": float(sample - Fraction(frame * RATE, FPS)), "als_sample_error": float(error)})
    assert errors[0]["pcm_byte_offset"] < 2 ** 32 < errors[-1]["pcm_byte_offset"]
    verified = [json.loads(subprocess.check_output([*run_engine, "verify", path], text=True, timeout=120))
                for path in (stems, ableton, set_file)]
    assert all(item["status"] == "pass" for item in verified)
    return {"elapsed_seconds": round(elapsed, 2), "audio": {**observed_audio, "path": str(wav)},
            "video": {**video, "path": str(reference)}, "input_timecode": START_TIMECODE,
            "video_minus_audio_duration_seconds": report["video_minus_audio_duration"],
            "sync_marks": errors, "verification": verified, "engine": str(engine)}


def main():
    root = Path(sys.argv[1]).resolve()
    engine = Path(sys.argv[2]).resolve(strict=True)
    root.mkdir(parents=True, exist_ok=False)
    assert shutil.disk_usage(root).free > 7 * 1024 ** 3, "Need 7 GiB of free disk space."
    result = run_case(root, engine)
    (root / "result.json").write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(json.dumps(result, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
