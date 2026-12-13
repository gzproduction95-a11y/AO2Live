"""Qualify native Adobe Audition OMF exports made from the known QA session."""

from array import array
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import wave

from sessionconvert.als import ARRANGEMENT, field, read_xml
from sessionconvert.cli import verify_output
from sessionconvert.importer import load_timeline
from sessionconvert.timeline import Time, ticks


NAME = "Audition Native Verify.omf"
RATE = 48000
FRAMES = 88800
TRACKS = ("QA Mono_L", "QA Mono_R", "QA Stereo_L", "QA Stereo_R")
PAN = (-1, 1, -1, 1)
CUE_SAMPLES = (
    {12277: 8192, 60000: -4096, 84100: -4096},
    {12277: 8192, 60000: -4096, 84100: -4096},
    {18002: 12000, 41900: -3000, 64800: 7000},
    {18002: -6000, 41900: 18000, 64800: 14000},
)
INTERVALS = (((12000, 100, 48100), (84000, 48000, 4800)),) * 2 + (((18000, 200, 47000),),) * 2


def float_samples(wav):
    result = array("f")
    result.frombytes(subprocess.check_output([
        "ffmpeg", "-v", "error", "-i", wav, "-map", "0:a:0", "-f", "f32le", "pipe:1",
    ]))
    return result


def check_stems(folder):
    report = json.loads((folder / "Conversion_Report.json").read_text())
    assert report["audio_frames"] == FRAMES
    assert report["video_sync"] == "embedded timecode"
    video = report["outputs"]["video"]
    assert video["frames"] == 56 and video["frame_rate"] == "30"
    assert Time(report["video_minus_audio_duration"]) == Time(1, 60)
    hashes, errors = [], []
    stems = report["outputs"]["stems"]
    assert len(stems) == len(TRACKS)
    for item, name, pan, cues in zip(stems, TRACKS, PAN, CUE_SAMPLES):
        path = folder / item["path"]
        audio = float_samples(path)
        assert name in path.name and len(audio) == FRAMES * 2
        side = int(pan == 1)
        error = max(abs(sample - (cues.get(index // 2, 0) / 32768 if index % 2 == side else 0))
                    for index, sample in enumerate(audio))
        assert error <= 1 / 8388608, (name, error)
        assert all(audio[index] == 0 for index in range(1 - side, len(audio), 2))
        hashes.append(hashlib.sha256(audio.tobytes()).hexdigest())
        errors.append(error)
    assert verify_output(folder)["status"] == "pass"
    return {"pcm_sha256": hashes, "max_absolute_sample_error": errors, "video_frames": video["frames"]}


def check_als(folder):
    report = json.loads((folder / "Conversion_Report.json").read_text())
    path = folder / report["outputs"]["als"]["path"]
    tracks = read_xml(path).findall("LiveSet/Tracks/AudioTrack")
    assert len(tracks) == len(TRACKS) + 1
    assert report["reference_video_in_arrangement"]
    video_track = tracks[-1]
    assert field(video_track, "Name/EffectiveName") == "Reference Video"
    video_clip, = video_track.find(ARRANGEMENT)
    assert field(video_clip, "CurrentStart") == "0"
    assert abs(Time(field(video_clip, "CurrentEnd")) / 2 - Time(56, 30)) < Time(1, 10**12)
    for track, name, pan, intervals in zip(tracks[:-1], TRACKS, PAN, INTERVALS):
        assert field(track, "Name/EffectiveName") == name
        assert float(field(track, "DeviceChain/Mixer/Pan/Manual")) == pan
        events = track.find(ARRANGEMENT)
        assert len(events) == len(intervals)
        for clip, (start, offset, length) in zip(events, intervals):
            assert field(clip, "IsWarped") == "false"
            first = Time(field(clip, "CurrentStart"))
            last = Time(field(clip, "CurrentEnd"))
            assert ticks(first / 2, RATE) == start and ticks((last - first) / 2, RATE) == length
            assert ticks(Time(field(clip, "Loop/LoopStart")), RATE) == offset
    return sum(len(track.find(ARRANGEMENT)) for track in tracks[:-1])


def run_case(original, workspace, embedded):
    inputs = (workspace / "Relocated source files").resolve()
    shutil.copytree(original, inputs)
    project = inputs / NAME
    scratch = workspace / "inspect"
    scratch.mkdir()
    model = load_timeline(project, scratch)
    assert not model.unresolved and len(model.sources) == 6
    assert all(source.embedded == embedded for source in model.sources.values())
    if embedded:
        assert all(source.path.suffix == ".aif" for source in model.sources.values())
    else:
        assert all(source.path.is_relative_to(inputs) for source in model.sources.values())
    picture = inputs / "Reference.mov"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=96x64:r=30",
                    "-frames:v", "55", "-c:v", "libx264", "-timecode", "00:00:00:00", picture],
                   check=True, timeout=15)
    converted = workspace / "output"
    process = subprocess.run([
        sys.executable, "-m", "sessionconvert", "convert", project, "--export", "stems,als", "--stems-mode",
        "post-fader", "--bit-depth", "float32", "--video", picture, "--output", converted,
    ], capture_output=True, text=True, timeout=40)
    assert process.returncode == 3, process.stdout + process.stderr
    results = json.loads(process.stdout)["exports"]
    stems = check_stems(Path(results["stems"]["directory"]))
    new_project = Path(results["als"]["directory"]).rename(workspace / "Renamed Ableton Project")
    assert check_als(new_project) == 6
    shutil.rmtree(inputs)
    shutil.rmtree(scratch)
    assert verify_output(new_project)["status"] == "pass"
    return {"omf_sha256": hashlib.sha256((original / NAME).read_bytes()).hexdigest(),
            "embedded_sources": sum(source.embedded for source in model.sources.values()),
            "audio_frames": FRAMES, "clips": 6, "renamed_als_verified_offline": True, **stems}


def main():
    source = Path(sys.argv[1]).resolve(strict=True)
    with wave.open(str(source / "QA Mono.wav"), "rb") as audio:
        assert audio.getparams()[:4] == (1, 2, RATE, RATE * 2)
    with TemporaryDirectory(prefix="sessionconvert-audition-") as location:
        workspace = Path(location)
        embedded = run_case(source / "Embedded", workspace / "embedded", True)
        referenced = run_case(source / "Referenced" / "Audition Native Verify", workspace / "linked", False)
    assert embedded["pcm_sha256"] == referenced["pcm_sha256"]
    print(json.dumps({"embedded": embedded, "referenced": referenced, "stems_pcm_identical": True}, indent=2))


if __name__ == "__main__":
    main()
