"""Qualify real Resolve and Pro Tools channel structures with labelled local PCM."""

from array import array
import hashlib
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from urllib.parse import unquote, urlsplit

from sessionconvert.als import ARRANGEMENT, field, read_xml
from sessionconvert.cli import verify_output
from sessionconvert.timeline import Time, ticks
from tests.fixtures import write_pcm


MEDIA = re.compile(
    r'Format: WAVE - (\d+) ch - (\d+) Hz - 16 bits\s+Length: (\d+)\s+Name: "([^"]+)"[^\n]+\n'
    r'\s*└── File: "([^"]+)"'
)
EDITS = re.compile(r"Clip \(1\):  Start: (\d+)  Len: (\d+)  End: \d+  SourceOffset: (\d+)  Channels: (\d+)")
ORDER = re.compile(r'SourceFile \[ch 1\]: "([^"]+)"')
CASES = (
    *(f"DR_Multichannel_{width}_single_source" for width in ("stereo", "5.1", "7.1")),
    *(f"PT_Multichannel_{width}_multi_source" for width in ("stereo", "5.1", "7.1")),
)


def fixture_media(expected, folder, channels, original_offset, interleaved):
    folder.mkdir()
    files = {}
    marked = {}
    for count, rate, length, label, url in MEDIA.findall(expected):
        count, rate, length = map(int, (count, rate, length))
        path = folder / Path(unquote(urlsplit(url).path)).name
        files[label] = path
        if path not in marked:
            channel_marks = []
            pulses = {}
            for channel in range(count):
                offset = original_offset + 2048 + len(marked) * 61 + channel * 503
                amplitude = 12000 - len(marked) * 317 - channel * 631
                if offset < length:
                    pulses[offset] = tuple(amplitude if item == channel else 0 for item in range(count))
                channel_marks.append((offset, amplitude))
            write_pcm(path, length, count, pulses, rate=rate)
            marked[path] = (rate, channel_marks)
    if interleaved:
        assert len(marked) == 1
        rate, marks = next(iter(marked.values()))
    else:
        order = ORDER.findall(expected)
        rate = marked[files[order[0]]][0]
        marks = [marked[files[label]][1][0] for label in order]
    assert len(marks) == channels and len(set(marks)) == channels
    return rate, marks


def decoded(path):
    audio = array("h")
    audio.frombytes(subprocess.check_output([
        "ffmpeg", "-v", "error", "-i", path, "-map", "0:a:0", "-f", "s16le", "pipe:1",
    ]))
    return audio


def qualify(directory, sample, workspace):
    project = directory / "aaf" / (sample + ".aaf")
    expected = (directory / "expected" / (project.name + ".expected")).read_text()
    start, length, source_offset, channels = map(int, EDITS.search(expected).groups())
    media = workspace / "PCM"
    rate, signals = fixture_media(expected, media, channels, source_offset, sample.startswith("DR_"))
    # The Resolve result files express edit positions at 44.1 kHz, including
    # the stereo fixture that links to a 22.05 kHz source.
    reference_rate = 44100 if sample.startswith("DR_") else rate
    result = subprocess.run([
        sys.executable, "-m", "sessionconvert", "convert", project, "--media-root", media,
        "--origin", "earliest", "--audio-only", "--export", "stems,als", "--sample-rate", "source",
        "--bit-depth", "16", "--output", workspace / "output",
    ], capture_output=True, text=True, timeout=60)
    if result.returncode != 3:
        raise RuntimeError(result.stderr + result.stdout)
    outputs = json.loads(result.stdout)["exports"]
    assert outputs["stems"]["status"] == "Success", outputs
    stems = Path(outputs["stems"]["directory"])
    folder = Path(outputs["als"]["directory"]).rename(workspace / "Renamed Ableton Project")
    stem_report = json.loads((stems / "Conversion_Report.json").read_text())
    info = json.loads((folder / "Conversion_Report.json").read_text())["outputs"]["als"]
    wav, = stem_report["outputs"]["stems"]
    assert wav["channels"] == channels and wav["channel_layout"] is None
    rendered = decoded(stems / wav["path"])
    tracks = read_xml(folder / info["path"]).findall("LiveSet/Tracks/AudioTrack")
    split = channels > 2
    assert len(tracks) == (channels if split else 1)
    clip_count = 2 if sample.startswith("PT_") else 1
    offsets = []
    for index, (file_position, amplitude) in enumerate(signals):
        track = tracks[index] if split else tracks[0]
        clips = list(track.find(ARRANGEMENT))
        assert len(clips) == clip_count
        clip = clips[0]
        assert field(clip, "IsWarped") == "false" and field(clip, "CurrentStart") == "0"
        trim = ticks(Time(field(clip, "Loop/LoopStart")), rate)
        clip_length = ticks(Time(field(clip, "CurrentEnd")) / 2, rate)
        offsets.append(trim)
        assert abs(ticks(Time(stem_report["origin"]), reference_rate) - start) <= 1
        # The Pro Tools AAFs contain a one-frame second edit. The LibAAF report
        # combines its duration with the first edit, so compare the full span.
        if clip_count == 2:
            assert field(clips[-1], "CurrentStart") == field(clip, "CurrentEnd")
            assert field(clips[-1], "IsWarped") == "false"
        assert abs(ticks(Time(field(clips[-1], "CurrentEnd")) / 2, reference_rate) - length) <= 1
        assert abs(ticks(Time(field(clip, "Loop/LoopStart")), reference_rate) - source_offset) <= 1
        if split:
            assert info["multichannel_tracks"][0]["tracks"][index]["source_channel"] == index + 1
        path = folder / field(clip, "SampleRef/FileRef/RelativePath")
        source_audio = decoded(path)
        assert (source_audio[file_position] if split else source_audio[2 * file_position + index]) == amplitude
        position = file_position - trim
        assert 0 <= position < clip_length
        assert rendered[position * channels + index] == amplitude, (sample, index + 1, position)
        assert rendered[(position - 1) * channels + index] == rendered[(position + 1) * channels + index] == 0
    assert sum(value != 0 for value in rendered) == channels
    assert verify_output(stems)["status"] == "pass"
    shutil.rmtree(media)
    assert verify_output(folder)["status"] == "pass"
    return {"aaf_sha256": hashlib.sha256(project.read_bytes()).hexdigest(), "source_sample_rate": rate,
            "original_channel_count": channels, "als_track_count": len(tracks), "clips_per_als_track": clip_count,
            "reference_position_sample_rate": reference_rate, "reference_source_offset_samples": source_offset,
            "observed_source_offset_samples_at_native_rate": offsets[0], "verified_channel_marks": len(signals),
            "relocated_als_verified": True}


def main():
    directory = Path(sys.argv[1]).resolve(strict=True)
    requested = sys.argv[2:] or CASES
    with TemporaryDirectory(prefix="sessionconvert-multichannel-") as location:
        base = Path(location)
        results = {}
        for sample in requested:
            if sample not in CASES:
                raise ValueError(f"No multichannel qualification case named {sample!r}.")
            workspace = base / sample
            workspace.mkdir()
            results[sample] = qualify(directory, sample, workspace)
    print(json.dumps(results, indent=2))


if __name__ == "__main__":
    main()
