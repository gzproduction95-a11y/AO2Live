"""Qualify 128 tracks and shared embedded audio through the AAF conversion CLI."""

from dataclasses import dataclass
from fractions import Fraction
import json
from pathlib import Path
import platform
import re
import shutil
import struct
import subprocess
import sys
from tempfile import TemporaryDirectory
import time
import wave

import aaf2

from sessionconvert.als import ARRANGEMENT, field, read_xml
from sessionconvert.media import ffmpeg
from tests.fixtures import RATE, write_pcm


TRACKS = 128
EDITS_PER_TRACK = 6
SOURCES = 8
TEMPO = 125
SECONDS = 8
VIDEO_FPS = 25
ORIGIN_SAMPLES = 12000
TOTAL_SAMPLES = RATE * SECONDS
SOURCE_SAMPLES = RATE * EDITS_PER_TRACK
MEASURED_CONVERT = """
import resource
import sys
from sessionconvert.cli import main

status = main()
engine = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
children = resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss
print(f'sessionconvert_rss {engine} {children}', file=sys.stderr)
raise SystemExit(status)
"""


@dataclass(frozen=True)
class Edit:
    source: int
    start: int
    offset: int
    length: int


def track_name(number):
    return f"资格验收 {number + 1:03d}"


def track_edits(number):
    return tuple(Edit(
        source=(number + 2 * edit) % SOURCES,
        start=edit * 60000 + 1000 + (number * 283 + edit * 733) % 4000,
        offset=edit * RATE + 100 + (number * 101 + edit * 17) % 1024,
        length=24000 + (number * 101 + edit * 37) % 4096,
    ) for edit in range(EDITS_PER_TRACK))


def source_marks(number):
    markers = {}
    for edit in range(EDITS_PER_TRACK):
        base = edit * RATE
        first = (5000 + number * 701 + edit * 139, -(4000 + number * 307 + edit * 53))
        second = (-(3000 + number * 601 + edit * 67), 2000 + number * 197 + edit * 37)
        channels = 1 + number % 2
        markers[base + 4096 + number * 13] = first[:channels]
        markers[base + 12013 + edit * 11] = second[:channels]
    return markers


def make_inputs(inputs):
    inputs.mkdir()
    project = inputs / "128 Track Qualification.aaf"
    with aaf2.open(str(project), "w") as aaf:
        composition = aaf.create.CompositionMob(project.stem)
        aaf.content.mobs.append(composition)
        sources = []
        for index in range(SOURCES):
            name = f"Shared {index + 1:02d}"
            pcm = inputs / f"{name}.wav"
            write_pcm(pcm, SOURCE_SAMPLES, 1 + index % 2, source_marks(index))
            master = aaf.create.MasterMob(name)
            aaf.content.mobs.append(master)
            source = master.import_audio_essence(str(pcm))
            sources.append((master, source.slot_id))
            pcm.unlink()
        for number in range(TRACKS):
            slot = composition.create_sound_slot(RATE)
            slot.name = track_name(number)
            slot["Origin"].value = ORIGIN_SAMPLES
            cursor = 0
            for edit in track_edits(number):
                slot.segment.components.append(aaf.create.Filler("sound", edit.start - cursor))
                master, source_slot = sources[edit.source]
                slot.segment.components.append(master.create_source_clip(source_slot, start=edit.offset,
                                                                        length=edit.length))
                cursor = edit.start + edit.length
            slot.segment.components.append(aaf.create.Filler("sound", TOTAL_SAMPLES - cursor))
            slot.segment.length = TOTAL_SAMPLES

    video = inputs / "Picture.mov"
    ffmpeg("-f", "lavfi", "-i", f"testsrc2=s=320x180:r={VIDEO_FPS}", "-frames:v", SECONDS * VIDEO_FPS,
           "-c:v", "prores_ks", "-profile:v", "proxy", "-pix_fmt", "yuv422p10le", video)
    return project, video


def observed_video_packets(path):
    result = subprocess.check_output([
        "ffprobe", "-v", "error", "-select_streams", "v:0", "-show_packets",
        "-show_data_hash", "SHA256", "-show_entries", "packet=pts,data_hash", "-of", "json", path,
    ], timeout=30)
    return json.loads(result)["packets"]


def expected_audio(channels, count, markers):
    encoded = bytearray(count * channels * 2)
    for sample, values in markers.items():
        struct.pack_into("<" + "h" * channels, encoded, sample * channels * 2, *values)
    return encoded


def check_wav(path, channels, count, markers):
    with wave.open(str(path), "rb") as wav:
        assert (wav.getnchannels(), wav.getsampwidth(), wav.getframerate(), wav.getnframes()) == (channels, 2, RATE, count)
        assert wav.readframes(count) == expected_audio(channels, count, markers), path


def check_tracks(stems, ableton, stem_report, als_report):
    tracks = read_xml(ableton / als_report["outputs"]["als"]["path"]).findall("LiveSet/Tracks/AudioTrack")
    stem_outputs = stem_report["outputs"]["stems"]
    assert len(stem_outputs) == len(tracks) - 1 == TRACKS
    source_refs = {}
    errors = []
    for number, (track, stem) in enumerate(zip(tracks[:-1], stem_outputs)):
        assert field(track, "Name/EffectiveName") == track_name(number)
        edits = track_edits(number)
        events = list(track.find(ARRANGEMENT))
        assert len(events) == len(edits)
        markers = {}
        for event, edit in zip(events, edits):
            arrangement_samples = [Fraction(field(event, key)) * RATE * 60 / TEMPO
                                   for key in ("CurrentStart", "CurrentEnd")]
            media_samples = [Fraction(field(event, key)) * RATE for key in ("Loop/LoopStart", "Loop/LoopEnd")]
            expected = [edit.start, edit.start + edit.length, edit.offset, edit.offset + edit.length]
            errors.extend(abs(actual - target) for actual, target in zip(arrangement_samples + media_samples, expected))
            assert field(event, "IsWarped") == field(event, "Loop/LoopOn") == "false"
            assert field(event, "SampleRef/FileRef/Path") == ""
            relative = Path(field(event, "SampleRef/FileRef/RelativePath"))
            assert relative.parts[:2] == ("Samples", "Imported") and ".." not in relative.parts
            assert source_refs.setdefault(edit.source, relative) == relative
            markers.update({edit.start + sample - edit.offset: values
                            for sample, values in source_marks(edit.source).items()
                            if edit.offset <= sample < edit.offset + edit.length})
        assert len(markers) == 2 * EDITS_PER_TRACK
        channels = 1 + number % 2
        assert stem["channels"] == channels
        check_wav(stems / stem["path"], channels, TOTAL_SAMPLES, markers)
    assert max(errors) <= 1
    assert len(source_refs) == len(set(source_refs.values())) == SOURCES
    assert len(list((ableton / "Samples/Imported").glob("*.wav"))) == SOURCES
    for number, relative in source_refs.items():
        check_wav(ableton / relative, 1 + number % 2, SOURCE_SAMPLES, source_marks(number))
    assert field(tracks[-1], "Name/EffectiveName") == "Reference Video"
    video_event, = tracks[-1].find(ARRANGEMENT)
    assert field(video_event, "SampleRef/FileRef/RelativePath") == als_report["outputs"]["video"]["path"]
    assert Fraction(field(video_event, "CurrentStart")) == 0
    assert abs(Fraction(field(video_event, "CurrentEnd")) * 60 / TEMPO - SECONDS) < Fraction(1, RATE)
    return float(max(errors))


def read_report(folder):
    return json.loads((folder / "Conversion_Report.json").read_text(encoding="utf-8"))


def tree_bytes(folder):
    return sum(path.stat().st_size for path in folder.rglob("*") if path.is_file())


def run(work):
    inputs = work / "Inputs"
    project, video = make_inputs(inputs)
    project_bytes, video_bytes = project.stat().st_size, video.stat().st_size
    packet_signature = observed_video_packets(video)
    assert len(packet_signature) == SECONDS * VIDEO_FPS

    engine = [sys.executable, "-m", "sessionconvert"]
    start = time.monotonic()
    process = subprocess.run([
        sys.executable, "-c", MEASURED_CONVERT, "convert", project, "--video", video, "--video-offset", "0",
        "--sample-rate", str(RATE), "--bit-depth", "16", "--export", "stems,als",
        "--tempo", str(TEMPO), "--output", work / "Exported",
    ], capture_output=True, text=True, timeout=300)
    elapsed = time.monotonic() - start
    if process.returncode not in (0, 3):
        raise RuntimeError(process.stdout + process.stderr)
    rss = re.search(r"^sessionconvert_rss (\d+) (\d+)$", process.stderr, re.MULTILINE)
    assert rss, process.stderr
    rss_unit = 1 if platform.system() == "Darwin" else 1024
    result = json.loads(process.stdout)["exports"]
    assert result["stems"]["status"] == "Success", result
    assert result["als"]["status"] in {"Success", "Partial Success"}, result
    stems = Path(result["stems"]["directory"]).rename(work / "Relocated Stems")
    ableton = Path(result["als"]["directory"]).rename(work / "Relocated Ableton")
    shutil.rmtree(inputs)

    check_start = time.monotonic()
    stem_report, als_report = map(read_report, (stems, ableton))
    assert stem_report["audio_frames"] == TOTAL_SAMPLES
    assert Fraction(stem_report["origin"]) == -Fraction(ORIGIN_SAMPLES, RATE)
    assert stem_report["video_sync"] == "manual frame offset"
    assert Fraction(stem_report["video_minus_audio_duration"]) == 0
    assert stem_report["extracted_media"] == SOURCES
    assert als_report["outputs"]["als"]["media_count"] == SOURCES + 1
    assert als_report["reference_video_in_arrangement"]
    movie = stems / stem_report["outputs"]["video"]["path"]
    assert movie.read_bytes() == (ableton / als_report["outputs"]["video"]["path"]).read_bytes()
    assert observed_video_packets(movie) == packet_signature
    sample_error = check_tracks(stems, ableton, stem_report, als_report)
    verification = json.loads(subprocess.check_output([*engine, "verify", stems, ableton], timeout=180))
    assert [item["status"] for item in verification] == ["pass", "pass"], verification
    check_time = time.monotonic() - check_start
    return {
        "fixture": "Synthetic AAF with shared embedded PCM and external ProRes",
        "architecture": platform.machine(),
        "ffmpeg": subprocess.check_output(["ffmpeg", "-version"], text=True, timeout=10).splitlines()[0],
        "tracks": TRACKS, "independent_audio_clips": TRACKS * EDITS_PER_TRACK,
        "embedded_audio_sources": SOURCES, "collected_audio_files": SOURCES,
        "audio_sample_rate": RATE, "samples_per_stem": TOTAL_SAMPLES,
        "video_frames": len(packet_signature), "video_frame_rate": VIDEO_FPS,
        "wav_samples_checked": TOTAL_SAMPLES * (TRACKS // 2) * 3,
        "event_markers_verified": TRACKS * EDITS_PER_TRACK * 2,
        "max_clip_position_or_trim_error_samples": sample_error,
        "conversion_elapsed_seconds": round(elapsed, 3),
        "verification_elapsed_seconds": round(check_time, 3),
        "conversion_engine_max_rss_bytes": int(rss.group(1)) * rss_unit,
        "conversion_max_child_rss_bytes": int(rss.group(2)) * rss_unit,
        "input_aaf_bytes": project_bytes, "input_video_bytes": video_bytes,
        "final_stems_directory_bytes": tree_bytes(stems), "final_ableton_directory_bytes": tree_bytes(ableton),
        "relocated_both_outputs_verified_offline": True, "live_playback_verified": False,
    }


def main():
    with TemporaryDirectory(prefix="sessionconvert-128-track-") as directory:
        result = run(Path(directory).resolve())
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
