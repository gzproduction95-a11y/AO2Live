"""Qualify the SessionConvert AV Test fixture in an explicitly identified Live Set."""

import argparse
import json
import math
from pathlib import Path
import time


MONO, STEREO, VIDEO = TRACK_NAMES = ("SC Beep Mono", "SC Beep Stereo", "Reference Video")
INTERVALS = (range(8), range(4, 12), (0,))
WINDOWS = ((0.25, 3.8, (MONO,)), (4.25, 7.8, (MONO, STEREO)), (8.5, 11.8, (STEREO,)))
TEMPO = 125
SEEK_TOLERANCE = 0.02
SIGNAL_FLOOR = 0.03


def require(condition, error):
    if not condition:
        raise RuntimeError(error)


def current_set(client, expected_id):
    session = client.send_command("get_session_info")
    actual = session.get("session_instance_id")
    require(actual == expected_id, f"Live Set identity changed or did not match. Expected {expected_id}, got {actual}.")
    return session


def inspect_arrangement(client, session):
    indices, arrangement = {}, {}
    for name, starts in zip(TRACK_NAMES, INTERVALS):
        matching = [track for track in session["tracks"] if track["name"] == name]
        require(len(matching) == 1, f"Expected one track named {name}, found {len(matching)}.")
        indices[name] = matching[0]["index"]
        result = client.send_command("get_arrangement_clips", {"track_index": indices[name]})
        clips = sorted(result["clips"], key=lambda clip: clip["start_time"])
        require(len(clips) == len(starts), f"{name} has {len(clips)} clips, expected {len(starts)}.")
        duration = 12 if name == VIDEO else 1
        arrangement[name] = []
        for clip, start in zip(clips, starts):
            first, last = (clip[key] * 60 / TEMPO for key in ("start_time", "end_time"))
            require(clip["is_audio_clip"] and not clip.get("looping"), f"{name} has a non-audio or looping clip.")
            require(math.isclose(first, start, rel_tol=0, abs_tol=1e-8) and
                    math.isclose(last, start + duration, rel_tol=0, abs_tol=1e-8),
                    f"{name} clip {clip['name']} occupies {first}–{last}s, expected {start}–{start + duration}s.")
            arrangement[name].append({"start_seconds": first, "end_seconds": last, **clip})
    return indices, arrangement


def verify_disk(path):
    from sessionconvert.als import read_xml, verify_als

    info = verify_als(path)
    require(info["track_count"] == 3 and info["clip_count"] == 17 and info["reference_video"],
            f"On-disk file does not match the AV test fixture: {path}.")
    references = sorted({
        ref.find("RelativePath").get("Value")
        for ref in read_xml(path).findall(".//AudioClip/SampleRef/FileRef")
    })
    return {"path": str(path), "project_media_paths": references, "all_project_media_found": True,
            "warp_and_loop_off_in_file": True, "reference_video": info["reference_video"]}


def seek(client, expected_id, beat):
    require(not current_set(client, expected_id)["is_playing"], "Seeking requires a stopped transport.")
    client.send_command("jump_to_time", {"beat_time": beat})
    expected = beat * 60 / TEMPO
    deadline = time.monotonic() + 2
    while True:
        state = current_set(client, expected_id)
        actual = state["current_song_time"] * 60 / TEMPO
        if abs(actual - expected) < SEEK_TOLERANCE or time.monotonic() >= deadline:
            break
        time.sleep(0.05)
    require(not state["is_playing"] and abs(actual - expected) < SEEK_TOLERANCE,
            f"Expected stopped transport at {expected:.3f}s, read {actual:.3f}s.")
    return {"expected_seconds": round(expected, 12), "actual_seconds": actual}


def verify_meters(readings):
    results = []
    for start, end, active in WINDOWS:
        meters = [levels for position, levels in readings if start <= position < end]
        require(meters, f"No live meter readings in {start}–{end}s.")
        peaks = {name: {channel: max(row[name][channel] for row in meters) for channel in ("left", "right")}
                 for name in TRACK_NAMES}
        for name, channels in peaks.items():
            heard = tuple(level >= SIGNAL_FLOOR for level in channels.values())
            require(heard == ((name in active,) * 2), f"Unexpected L/R peaks at {start}–{end}s on {name}: {channels}.")
        results.append({"seconds": [start, end], "meter_reads": len(meters), "stereo_meter_peaks": peaks})
    return results


def verify_transport(client, session, indices):
    expected_id = session["session_instance_id"]
    session = current_set(client, expected_id)
    require(not any(session[key] for key in ("is_playing", "record_mode", "session_record", "loop")),
            "Playback check needs a stopped transport with recording and Arrangement loop off.")
    readings = []
    try:
        seek(client, expected_id, 0)
        client.send_command("continue_playback")
        deadline = time.monotonic() + 16
        while time.monotonic() < deadline:
            state = current_set(client, expected_id)
            position = state["current_song_time"] * 60 / TEMPO
            if position >= 12.1:
                break
            if state["is_playing"]:
                meters = client.send_command("get_track_meters", {"include_stereo": True})["tracks"]
                indexed = {meter["index"]: meter for meter in meters}
                require(all(indexed[index]["name"] == name for name, index in indices.items()),
                        "Track indices changed during the meter check.")
                readings.append((position, {name: indexed[index] for name, index in indices.items()}))
            time.sleep(0.05)
        else:
            raise RuntimeError("Playback did not reach the end of the AV fixture.")
        client.send_command("stop_playback")
        seeks = [seek(client, expected_id, seconds * TEMPO / 60) for seconds in (1, 6, 10)]
    finally:
        # Do not stop or move another set if a session switch happened during the test.
        current_set(client, expected_id)
        client.send_command("stop_playback")
        restored = seek(client, expected_id, session["current_song_time"])
    return {"playback": verify_meters(readings), "seeks": seeks, "restored_cue": restored, "transport_stopped": True}


def qualify(client, session_id, set_file=None, als_path=None, inspect_only=False):
    session = current_set(client, session_id)
    require(math.isclose(session["tempo"], TEMPO, rel_tol=0, abs_tol=1e-8),
            f"Expected {TEMPO} BPM, found {session['tempo']}.")
    file_path = session.get("file_path") or None
    if set_file:
        require(file_path and Path(file_path).resolve() == set_file, f"Expected Live Set {set_file}, found {file_path}.")
    indices, arrangement = inspect_arrangement(client, session)
    current_set(client, session_id)
    disk = als_path or set_file
    report = {
        "session_instance_id": session_id, "set_file_path": file_path, "live_version": session.get("live_version"),
        "tempo": session["tempo"], "inspect_only": inspect_only,
        "clip_counts": {name: len(clips) for name, clips in arrangement.items()}, "arrangement": arrangement,
        "looping_enabled_reported": False,
        "live_arrangement_warp_and_media_status": "Not exposed by the LivePilot Arrangement clip readback.",
        "on_disk_als": verify_disk(disk) if disk else None,
        "floating_video_render_verified": False,
    }
    if not inspect_only:
        report.update(verify_transport(client, session, indices))
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--session-id", required=True, help="Exact session_instance_id recorded from get_session_info")
    parser.add_argument("--set-file", type=Path, help="Require Live to report this loaded .als path and verify it on disk")
    parser.add_argument("--als", type=Path, help="Independently verify an exported .als on disk for a merged test")
    parser.add_argument("--inspect-only", action="store_true", help="Read tracks and clips without moving playback")
    args = parser.parse_args()
    from mcp_server.connection import AbletonConnection

    set_file = args.set_file.resolve(strict=True) if args.set_file else None
    als_path = args.als.resolve(strict=True) if args.als else None
    client = AbletonConnection()
    try:
        report = qualify(client, args.session_id, set_file, als_path, args.inspect_only)
        print(json.dumps(report, ensure_ascii=False, indent=2))
    finally:
        client.disconnect()


if __name__ == "__main__":
    main()
