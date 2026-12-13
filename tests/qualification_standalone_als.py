"""Verify standalone ALS exports offline, independently of installed Ableton templates."""

import argparse
from filecmp import cmp
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from unittest.mock import patch

from sessionconvert.timeline import Time, ticks
from tests.fixtures import RATE, make_aaf


TEMPO = 121
VIDEO_OFFSET = 2
TIME_TOLERANCE = Time(1, 10**9)


def guarded_cli():
    """Run the real CLI and fail if Python attempts to inspect installed apps."""
    app_roots = tuple(path.resolve() for path in (
        Path("/Applications"), Path("/System/Applications"), Path("/System/Volumes/Data/Applications"),
        Path.home() / "Applications",
    ))

    def guard(event, args):
        if event in {"open", "os.scandir", "os.listdir"} and isinstance(args[0], (str, bytes, os.PathLike)):
            path = Path(os.path.realpath(os.fsdecode(args[0])))
            if any(path.is_relative_to(root) for root in app_roots):
                raise AssertionError(f"CLI accessed an installed app directory: {path}")

    sys.addaudithook(guard)
    from sessionconvert import als
    from sessionconvert.cli import main

    with patch.object(als, "find_template", create=True,
                      side_effect=AssertionError("CLI attempted to look up a template file.")):
        raise SystemExit(main())


def run_cli(engine, *arguments, accepted=(0,)):
    command = [str(engine)] if engine else [
        sys.executable, "-c", "from tests.qualification_standalone_als import guarded_cli; guarded_cli()",
    ]
    result = subprocess.run([*command, *map(str, arguments)], capture_output=True, text=True, timeout=90)
    if result.returncode not in accepted:
        raise RuntimeError(result.stdout + result.stderr)
    return json.loads(result.stdout)


def read_report(folder):
    return json.loads((folder / "Conversion_Report.json").read_text(encoding="utf-8"))


def close_to(actual, expected):
    assert abs(actual - expected) < TIME_TOLERANCE, (actual, expected)


def check_als(folder, info, timeline, origin, video):
    from sessionconvert.als import ARRANGEMENT, field, read_xml

    live = read_xml(folder / info["path"]).find("LiveSet")
    assert Time(field(live, "MainTrack/DeviceChain/Mixer/Tempo/Manual")) == TEMPO
    tracks = live.findall("Tracks/AudioTrack")
    assert len(tracks) == len(timeline["tracks"]) + bool(video)
    assert info["template_source"] == "standalone", info
    assert not info["live_playback_verified"]
    assert not info["rendered_clips"] and not info["multichannel_tracks"], info
    count = 0
    for track, source_track in zip(tracks, timeline["tracks"]):
        assert field(track, "Name/EffectiveName") == source_track["name"]
        events = list(track.find(ARRANGEMENT))
        expected = sorted(source_track["clips"], key=lambda clip: Time(clip["start"]))
        assert len(events) == len(expected)
        count += len(events)
        for event, clip in zip(events, expected):
            start = Time(clip["start"]) - origin
            length = Time(clip["length"])
            rate = int(field(event, "SampleRef/DefaultSampleRate"))
            assert rate == timeline["sources"][clip["source"]]["sample_rate"]
            close_to(Time(field(event, "CurrentStart")) * 60 / TEMPO, start)
            close_to(Time(field(event, "CurrentEnd")) * 60 / TEMPO, start + length)
            offset = Time(ticks(Time(clip["offset"]), rate), rate)
            close_to(Time(field(event, "Loop/LoopStart")), offset)
            close_to(Time(field(event, "Loop/LoopEnd")), offset + length)
            assert field(event, "IsWarped") == field(event, "Loop/LoopOn") == "false"

    for reference in live.iter("FileRef"):
        assert not field(reference, "Path"), "Unexpected absolute media reference"
        relative = Path(field(reference, "RelativePath"))
        if relative.parts:
            assert relative.parts[:2] == ("Samples", "Imported") and ".." not in relative.parts
            assert (folder / relative).is_file(), relative
    if video:
        video_track = tracks[-1]
        assert field(video_track, "Name/EffectiveName") == "Reference Video"
        clip, = video_track.find(ARRANGEMENT)
        assert field(clip, "SampleRef/FileRef/RelativePath") == video["path"] == info["reference_video"]
        assert Time(field(clip, "CurrentStart")) == 0
        close_to(Time(field(clip, "CurrentEnd")) * 60 / TEMPO, Time(video["frames"], Time(video["frame_rate"])))
    else:
        assert info["reference_video"] is None
    return count


def qualify(workspace, engine, original_omf, original_video):
    from sessionconvert.video import picture

    sources = workspace / "Sources"
    sources.mkdir(parents=True)
    if original_omf:
        project = Path(shutil.copyfile(original_omf, sources / original_omf.name))
    else:
        project, _ = make_aaf(sources)
    inspection = run_cli(engine, "inspect", project, accepted=(0, 3))
    timeline = inspection["timeline"]
    assert not timeline["unresolved"], timeline["unresolved"]
    assert timeline["format"] == ("OMF" if original_omf else "AAF")
    assert bool(timeline["tracks"]) and all(
        clip["envelope"] == [] and timeline["sources"][clip["source"]]["channels"] <= 2
        for track in timeline["tracks"] for clip in track["clips"]
    ), "Use a native sample with embedded mono/stereo media and simple clip edits."
    origin = Time(timeline["start"])
    duration = Time(timeline["end"]) - origin
    video_rate = None
    if original_video:
        reference = Path(shutil.copyfile(original_video, sources / ("Picture" + original_video.suffix)))
        source_video = picture(reference)
        video_rate = source_video.rate
        duration = max(duration, VIDEO_OFFSET / video_rate + source_video.length)
        video_args = ["--video", reference, "--video-offset", VIDEO_OFFSET, "--video-format", "mov-prores-proxy"]
    else:
        video_args = ["--audio-only"]

    result = run_cli(engine, "convert", project, "--output", workspace / "Converted", "--export", "stems,als",
                     "--tempo", TEMPO, "--sample-rate", RATE, "--bit-depth", 16, *video_args, accepted=(0, 3))
    outputs = result["exports"]
    assert all(outputs[mode]["status"] in {"Success", "Partial Success"} for mode in ("stems", "als")), outputs
    stems, ableton = (Path(outputs[mode]["directory"]) for mode in ("stems", "als"))
    assert stems != ableton and stems.parent == ableton.parent == workspace / "Converted"
    stems_report, als_report = map(read_report, (stems, ableton))
    assert Time(als_report["origin"]) == Time(stems_report["origin"]) == origin
    assert stems_report["audio_frames"] == ticks(duration, RATE)
    assert len(stems_report["outputs"]["stems"]) == len(timeline["tracks"])
    video = als_report["outputs"]["video"]
    assert bool(video) == bool(original_video) == als_report["reference_video_in_arrangement"]
    if video:
        stem_video = stems_report["outputs"]["video"]
        assert Time(als_report["video_start_from_origin"]) == VIDEO_OFFSET / video_rate
        assert Time(video["frame_rate"]) == video_rate and video["frames"] == ticks(duration, video_rate)
        assert cmp(stems / stem_video["path"], ableton / video["path"], shallow=False)

    relocated = ableton.rename(workspace / "Relocated Ableton Project")
    shutil.rmtree(sources)
    info = als_report["outputs"]["als"]
    clips = check_als(relocated, info, timeline, origin, video)
    assert clips > 0
    verification = run_cli(engine, "verify", stems, relocated, relocated / info["path"])
    assert len(verification) == 3 and all(item["status"] == "pass" for item in verification), verification
    return {"format": timeline["format"], "audio_tracks": len(timeline["tracks"]), "audio_clips": clips,
            "samples_per_stem": stems_report["audio_frames"], "video_frames": video["frames"] if video else None,
            "relocated_als_verified_offline": True, "live_playback_verified": False}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--native-omf", type=Path, help="Add a DAW-exported OMF with embedded media and simple edits")
    parser.add_argument("--video", type=Path, help="Use a reference video in every test case")
    parser.add_argument("--engine", type=Path, help="Use a packaged CLI executable (skip source-process audit)")
    args = parser.parse_args()
    omf = args.native_omf.resolve(strict=True) if args.native_omf else None
    video = args.video.resolve(strict=True) if args.video else None
    engine = args.engine.resolve(strict=True) if args.engine else None
    with TemporaryDirectory(prefix="sessionconvert-standalone-als-") as directory:
        workspace = Path(directory).resolve()
        cases = [qualify(workspace / "AAF", engine, None, video)]
        if omf:
            cases.append(qualify(workspace / "OMF", engine, omf, video))
    print(json.dumps({"offline_only": True, "source_process_app_access_guarded": engine is None,
                      "cases": cases}, indent=2))


if __name__ == "__main__":
    main()
