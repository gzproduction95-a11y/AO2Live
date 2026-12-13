"""Verify embedded DNxHR picture through the AAF reader and both exports."""

import hashlib
import json
from pathlib import Path
import shutil
import struct
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
import wave

import aaf2

from sessionconvert.als import ARRANGEMENT, field, read_xml
from sessionconvert.media import command, ffmpeg
from sessionconvert.timeline import Time
from tests.fixtures import RATE, write_pcm


FPS = Time(24000, 1001)
FRAME = 1 / FPS
FRAME_COUNT = 9
SAMPLES = int(FRAME_COUNT * FRAME * RATE)
IMPULSES = {4011: (2000,), 10014: (-3210,)}


def embed_dnx_picture(folder, use_speed_effect=False):
    source_picture = folder / "red-blue.dnx"
    ffmpeg("-f", "lavfi", "-i", f"color=red:s=320x180:r={FPS}",
           "-f", "lavfi", "-i", f"color=blue:s=320x180:r={FPS}",
           "-filter_complex", "[0:v]trim=end_frame=4[r];[1:v]trim=end_frame=4[b];[r][b]concat=n=2:v=1:a=0[v]",
           "-map", "[v]", "-r", FPS, "-frames:v", 8, "-threads:v", 1,
           "-c:v", "dnxhd", "-profile:v", "dnxhr_lb", "-pix_fmt", "yuv422p", "-f", "dnxhd", source_picture)
    source_audio = folder / "impulses.wav"
    write_pcm(source_audio, SAMPLES, 1, IMPULSES)
    project = folder / "embedded.aaf"
    with aaf2.open(str(project), "w") as aaf:
        composition = aaf.create.CompositionMob("Embedded DNxHR")
        audio = aaf.create.MasterMob("Sync Audio")
        picture = aaf.create.MasterMob("Red Blue DNxHR")
        aaf.content.mobs.extend([composition, audio, picture])

        audio_source = audio.import_audio_essence(str(source_audio))
        audio_track = composition.create_sound_slot(RATE)
        audio_track.name = "Sync"
        audio_track.segment.components.append(audio.create_source_clip(audio_source.slot_id, length=SAMPLES))
        audio_track.segment.length = SAMPLES

        picture_source = picture.import_dnxhd_essence(str(source_picture), str(FPS))
        picture_track = composition.create_picture_slot(str(FPS))
        picture_track.name = "Picture"
        first = picture.create_source_clip(picture_source.slot_id, start=4, length=2)
        if use_speed_effect:
            operation = aaf.create.OperationDef("9d2ea890-0968-11d3-8a38-0050040ef7d2", "VideoSpeedControl", "")
            operation.media_kind = "picture"
            operation["IsTimeWarp"].value = True
            operation["NumberInputs"].value = 1
            aaf.dictionary.register_def(operation)
            effect = aaf.create.OperationGroup(operation, length=2)
            effect.segments.append(first)
            first = effect
        picture_track.segment.components.extend([
            aaf.create.Filler("picture", 2),
            first,
            aaf.create.Filler("picture", 1),
            picture.create_source_clip(picture_source.slot_id, start=1, length=2),
        ])
        picture_track.segment.length = 7
    source_picture.unlink()
    source_audio.unlink()
    return project


def frame_colors(path):
    data = command(["ffmpeg", "-v", "error", "-i", str(path), "-map", "0:v:0", "-vf", "scale=1:1,format=rgb24",
                    "-f", "rawvideo", "pipe:1"]).stdout
    return "".join("K" if max(red, green, blue) < 12 else "R" if red > blue else "B"
                   for red, green, blue in struct.iter_unpack("BBB", data))


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg tools required")
class EmbeddedAAFVideoTest(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory(prefix="sessionconvert-dnxhr-test-")
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        self.inputs = self.root / "Inputs"
        self.inputs.mkdir()
        self.output = self.root / "Exports"

    def cli(self, *args, code=0):
        result = subprocess.run([sys.executable, "-m", "sessionconvert", *map(str, args)],
                                capture_output=True, text=True, timeout=45)
        self.assertEqual(result.returncode, code, result.stdout + result.stderr)
        return json.loads(result.stdout)

    def report(self, folder):
        return json.loads((folder / "Conversion_Report.json").read_text(encoding="utf-8"))

    def test_embedded_dnxhr_edit_offsets_and_gap_survive_relocation(self):
        project = embed_dnx_picture(self.inputs)
        original = hashlib.sha256(project.read_bytes()).digest()
        self.assertEqual(list(self.inputs.iterdir()), [project])
        inspection = self.cli("inspect", project)["timeline"]
        self.assertEqual(inspection["unresolved"], [])
        self.assertEqual(Time(inspection["frame_rate"]), FPS)
        shots = inspection["shots"]
        self.assertEqual(len(shots), 2)
        self.assertEqual([(Time(shot["start"]), Time(shot["offset"]), Time(shot["length"])) for shot in shots],
                         [(2 * FRAME, 4 * FRAME, 2 * FRAME), (5 * FRAME, FRAME, 2 * FRAME)])
        self.assertTrue(all(shot["embedded"] and shot["path"] is None for shot in shots), shots)

        job = self.cli("convert", project, "--export", "stems,als", "--output", self.output,
                       "--bit-depth", 16, "--video-format", "mov-prores-proxy", code=3)
        stems, ableton = (Path(job["exports"][mode]["directory"]) for mode in ("stems", "als"))
        stems_report, als_report = map(self.report, (stems, ableton))
        stem_video, als_video = (report["outputs"]["video"] for report in (stems_report, als_report))
        self.assertEqual(stems_report["video_sync"], "AAF picture track")
        self.assertEqual(stems_report["extracted_picture_sources"], 1)
        self.assertEqual((stem_video["frames"], Time(stem_video["frame_rate"])), (FRAME_COUNT, FPS))
        self.assertEqual(Time(stems_report["video_minus_audio_duration"]), 0)
        self.assertTrue(als_report["reference_video_in_arrangement"])
        self.assertEqual((stems / stem_video["path"]).read_bytes(), (ableton / als_video["path"]).read_bytes())
        self.assertEqual(hashlib.sha256(project.read_bytes()).digest(), original)

        stems = stems.rename(self.root / "Relocated Stems")
        ableton = ableton.rename(self.root / "Relocated Ableton")
        shutil.rmtree(self.inputs)
        self.assertEqual(frame_colors(stems / stem_video["path"]), "KKBBKRRKK")
        stem, = stems_report["outputs"]["stems"]
        with wave.open(str(stems / stem["path"]), "rb") as wav:
            self.assertEqual((wav.getnframes(), wav.getframerate(), wav.getsampwidth()), (SAMPLES, RATE, 2))
            samples = struct.iter_unpack("<h", wav.readframes(SAMPLES))
            self.assertEqual({index: sample for index, sample in enumerate(samples) if sample[0]}, IMPULSES)

        als = ableton / als_report["outputs"]["als"]["path"]
        audio_track, video_track = read_xml(als).findall("LiveSet/Tracks/AudioTrack")
        self.assertEqual(len(audio_track.find(ARRANGEMENT)), 1)
        self.assertEqual(field(video_track, "Name/EffectiveName"), "Reference Video")
        clip, = video_track.find(ARRANGEMENT)
        self.assertEqual(field(clip, "SampleRef/FileRef/RelativePath"), als_video["path"])
        self.assertEqual(field(clip, "CurrentStart"), "0")
        self.assertAlmostEqual(float(field(clip, "CurrentEnd")), float(2 * FRAME_COUNT * FRAME), places=9)
        checks = self.cli("verify", stems, ableton, als)
        self.assertEqual([check["status"] for check in checks], ["pass", "pass", "pass"])

    def test_unsupported_picture_effect_reports_error_and_allows_explicit_bypasses(self):
        project = embed_dnx_picture(self.inputs, use_speed_effect=True)
        timeline = self.cli("validate", project, code=2)["timeline"]
        diagnostic = next(item for item in timeline["unresolved"] if item["kind"] == "video"
                          and item["status"] == "unsupported")
        self.assertTrue(diagnostic["error"])
        result = self.cli("convert", project, "--output", self.output, code=2)
        self.assertEqual(result["status"], "Failed")
        self.assertIn(diagnostic, result["unresolved"])

        result = self.cli("convert", project, "--audio-only", "--output", self.output, code=3)
        stems = Path(result["exports"]["stems"]["directory"])
        report = self.report(stems)
        self.assertTrue(report["audio_only_requested"])
        self.assertIsNone(report["outputs"]["video"])
        self.assertIn(diagnostic, report["source_picture_issues"])
        self.assertEqual(report["audio_frames"], SAMPLES)
        self.assertEqual(self.cli("verify", stems)["status"], "pass")

        reference = self.inputs / "replacement.mov"
        ffmpeg("-f", "lavfi", "-i", f"color=blue:s=320x180:r={FPS}", "-frames:v", FRAME_COUNT,
               "-c:v", "prores_ks", "-profile:v", "proxy", "-pix_fmt", "yuv422p10le", reference)
        result = self.cli("convert", project, "--output", self.root / "External Reference Export",
                          "--video", reference, "--video-offset", 0, "--video-format", "mov-prores-proxy")
        stems = Path(result["exports"]["stems"]["directory"])
        report = self.report(stems)
        self.assertEqual(report["video_sync"], "manual frame offset")
        self.assertEqual(report["outputs"]["video"]["frames"], FRAME_COUNT)
        self.assertIn(diagnostic, report["source_picture_issues"])
        self.assertEqual(frame_colors(stems / report["outputs"]["video"]["path"]), "B" * FRAME_COUNT)
