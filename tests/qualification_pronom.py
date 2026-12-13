"""Qualify the published PRONOM Pro Tools and Logic Pro OMF 2 samples."""

import argparse
from fractions import Fraction
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import wave

from sessionconvert._omaaudio.omf_import import Bento, Omf
from sessionconvert.als import ARRANGEMENT, field, read_xml
from sessionconvert.media import command


RATE = 44100
PT_FRAME = Fraction(1001, 30000)
SAMPLE_URL = ("https://github.com/thorsted/PRONOM_Research/blob/8b3e3e4e23910e869193b767515eef0afce2055b/"
              "Submissions/Open%20Media%20Framework%20Interchange/Samples/")
CASES = (
    (
        "ProTools9-Sample02.omf",
        "2752a694f3b5aafcb876764d0d31cc7220d1cd62c1766013a9c8be1b75366ac9",
        ("Digidesign", "DigiTranslator", "1.0", "MacOS"), "<",
        (((850, 0, 44 * PT_FRAME), (133382, 0, PT_FRAME)),
         ((136424, 0, 44 * PT_FRAME), (268956, 0, PT_FRAME))),
    ),
    (
        "LogicPro-omfv2.OMF",
        "27cee6c4e050663774e9c0c84e15a49dffc0998845bdb51a57feebd1a521e0b2",
        ("Apple Inc.", "Logic Pro", "8.0.0 1437", "MacOS"), ">",
        (((1121, 2, Fraction(382751, RATE)),),),
    ),
)


def cli(*args, accepted=(0,)):
    result = subprocess.run([sys.executable, "-m", "sessionconvert", *map(str, args)],
                            capture_output=True, text=True, timeout=90)
    if result.returncode not in accepted:
        raise RuntimeError(result.stdout + result.stderr)
    return json.loads(result.stdout)


def decode(path):
    return command(["ffmpeg", "-v", "error", "-i", path, "-f", "s16le", "pipe:1"]).stdout


def verify_producer(path, producer, order):
    bento = Bento(path)
    try:
        omf = Omf(bento)
        assert (omf.version, omf.order) == ("2.0", order)
        writer, = omf.refs(omf.header, "OMFI:HEAD:IdentificationList")
        properties = ("CompanyName", "ProductName", "ProductVersionString", "Platform")
        assert tuple(omf.string(writer, f"OMFI:IDNT:{key}") for key in properties) == producer
    finally:
        bento.close()


def qualify(directory, fixtures, case):
    name, digest, producer, order, expected_tracks = case
    sources = list(fixtures.rglob(name))
    if len(sources) != 1:
        raise RuntimeError(f"Expected one copy of {name} under {fixtures}. Found {len(sources)}.")
    data = sources[0].read_bytes()
    if hashlib.sha256(data).hexdigest() != digest:
        raise RuntimeError(f"{name} differs from the pinned PRONOM sample.")
    directory.mkdir()
    project = directory / name
    project.write_bytes(data)
    verify_producer(project, producer, order)
    job = cli("convert", project, "--export", "stems,als", "--audio-only", "--sample-rate", "source",
              "--bit-depth", 16, "--output", directory / "Converted", accepted=(0, 3))
    assert job["exports"]["stems"]["status"] == "Success"
    stems, ableton = (Path(job["exports"][mode]["directory"]) for mode in ("stems", "als"))
    als, = ableton.glob("*.als")
    tracks = read_xml(als).findall("LiveSet/Tracks/AudioTrack")
    wavs = sorted(stems.glob("*.wav"))
    assert len(tracks) == len(wavs) == len(expected_tracks)

    stem_results = []
    for track, wav, expected_edits in zip(tracks, wavs, expected_tracks):
        clips = track.findall(f"{ARRANGEMENT}/AudioClip")
        assert len(clips) == len(expected_edits)
        time = Fraction(0)
        expected = bytearray()
        for clip, (position, trim, length) in zip(clips, expected_edits):
            assert abs(Fraction(field(clip, "CurrentStart")) / 2 - time) < Fraction(1, 10**12)
            assert abs(Fraction(field(clip, "CurrentEnd")) / 2 - time - length) < Fraction(1, 10**12)
            assert Fraction(field(clip, "Loop/LoopStart")) == trim
            assert field(clip, "IsWarped") == field(clip, "Loop/LoopOn") == "false"

            # Read the original AIFF-C container by its known byte offset, outside the converter's media extractor.
            assert data[position:position + 4] == b"FORM" and data[position + 8:position + 12] == b"AIFC"
            size = int.from_bytes(data[position + 4:position + 8], "big") + 8
            audio = directory / f"{position}.aifc"
            audio.write_bytes(data[position:position + size])
            pcm = decode(audio)
            assert decode(ableton / field(clip, "SampleRef/FileRef/RelativePath")) == pcm
            count = round((time + length) * RATE) - round(time * RATE)
            first = int(trim * RATE) * 2
            expected.extend(pcm[first:first + count * 2])
            time += length

        with wave.open(str(wav), "rb") as audio:
            frames = round(time * RATE)
            assert (audio.getframerate(), audio.getnchannels(), audio.getsampwidth(), audio.getnframes()) == (
                RATE, 1, 2, frames
            )
            actual = audio.readframes(frames)
        assert len(actual) == frames * 2 and actual == expected and any(actual)
        stem_results.append({"samples": frames, "pcm_sha256": hashlib.sha256(actual).hexdigest()})

    moved = ableton.rename(directory / "工程 搬移")
    project.unlink()
    for audio in directory.glob("*.aifc"):
        audio.unlink()
    assert cli("verify", moved)["status"] == "pass"
    return {"sample": name, "source": SAMPLE_URL + name, "sha256": digest, "producer": producer,
            "byte_order": "little" if order == "<" else "big", "clips": sum(map(len, expected_tracks)),
            "stems": stem_results, "moved_verified_without_original_inputs": True}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("fixtures", type=Path, help="Local directory containing the two pinned OMF samples")
    args = parser.parse_args()
    with TemporaryDirectory(prefix="sessionconvert-pronom-qualification-") as folder:
        cases = [qualify(Path(folder) / str(index), args.fixtures, case) for index, case in enumerate(CASES)]
    print(json.dumps({"sample_rate": RATE, "cases": cases}, indent=2))


if __name__ == "__main__":
    main()
