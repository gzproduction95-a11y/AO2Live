import json
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

import aaf2

from sessionconvert.timeline import Time, Timecode
from tests.fixtures import RATE, make_omf, write_pcm
from tests.test_sessionconvert import impulse_positions, read_wav


def make_tape_aaf(root, *, alternate=False, primary=True):
    wav = root / "Source.wav"
    write_pcm(wav, 9600, 1, {2 * 1920 + 11: (10000,)})
    project = root / "Timecoded.aaf"
    with aaf2.open(str(project), "w") as aaf:
        composition = aaf.create.CompositionMob("Independent clocks")
        master = aaf.create.MasterMob("Recorder")
        tape = aaf.create.SourceMob()
        aaf.content.mobs.extend((composition, master, tape))
        tape_audio, tape_tc = tape.create_tape_slots("Recorder clock", 25, 25, media_kind="sound", length=100)
        tape_audio["Origin"].value = 20
        tape_tc["Origin"].value = 2
        tape_tc.segment.start = Timecode.parse("03:01:02:05", Time(25)).frames
        if primary:
            tape_tc["PhysicalTrackNumber"].value = 1
        if alternate:
            auxiliary = tape.create_timecode_slot(25, 25, length=100)
            auxiliary.segment.start = Timecode.parse("07:18:31:00", Time(25)).frames
            auxiliary["PhysicalTrackNumber"].value = 2

        # File media starts one frame into the tape reference, while the
        # timeline clip independently reads from two frames into the WAV.
        imported = master.import_audio_essence(str(wav))
        file_slot = imported.segment.slot
        file_slot.segment = tape.create_source_clip(tape_audio.slot_id, start=1920, length=9600)
        record_tc = composition.create_timeline_slot(25)
        record_tc.segment = aaf.create.Timecode(25, length=4)
        record_tc.segment.start = 90000
        audio = composition.create_sound_slot(25)
        audio.name = "Track"
        audio.segment.components.extend((
            aaf.create.Filler("sound", 1),
            master.create_source_clip(imported.slot_id, start=2, length=3),
        ))
        audio.segment.length = 4
    return project


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg tools required")
class SourceTimecodeTests(unittest.TestCase):
    def cli(self, *args):
        result = subprocess.run([sys.executable, "-m", "sessionconvert", *map(str, args)],
                                capture_output=True, text=True, timeout=20, check=True)
        return json.loads(result.stdout)

    def test_tape_timecode_is_retained_separately_from_sample_offset(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            project = make_tape_aaf(root, alternate=True)
            timeline = self.cli("inspect", project)["timeline"]
            self.assertEqual(timeline["timecode_label"], "01:00:00:00")
            clip, = timeline["tracks"][0]["clips"]
            self.assertEqual((clip["start"], clip["offset"]), ("1/25", "2/25"))
            self.assertEqual(timeline["sources"][clip["source"]]["timecode_label"], "03:01:02:08")

            result = self.cli("convert", project, "--audio-only", "--sample-rate", RATE, "--bit-depth", 16,
                              "--output", root / "Output")
            stems = Path(result["exports"]["stems"]["directory"])
            report = json.loads((stems / "Conversion_Report.json").read_text())
            self.assertEqual(report["source_media_timecodes"]["audio"][clip["source"]]["label"], "03:01:02:08")
            samples, _, _ = read_wav(stems / "01_Track.wav")
            self.assertEqual(impulse_positions(samples), {1920 + 11: (10000,)})

    def test_conflicting_source_clocks_without_primary_stay_unknown(self):
        with TemporaryDirectory() as folder:
            project = make_tape_aaf(Path(folder), alternate=True, primary=False)
            timeline = self.cli("inspect", project)["timeline"]
            source, = timeline["sources"].values()
            self.assertIsNone(source["timecode"])
            self.assertIsNone(source["timecode_label"])

    def test_omf_media_origin_selects_the_matching_timecode_section(self):
        for order in ("<", ">"):
            with self.subTest(order=order), TemporaryDirectory() as folder:
                project = make_omf(Path(folder), order=order, source_tape_frame=27)
                timeline = self.cli("inspect", project)["timeline"]
                self.assertEqual(timeline["timecode_label"], "01:00:00:00")
                source, = timeline["sources"].values()
                self.assertEqual(source["timecode_label"], "04:25:06:05")
                clip, = timeline["tracks"][0]["clips"]
                self.assertEqual((clip["start"], clip["offset"]), ("1/10", "1/48"))

    def test_omf_media_in_a_timecode_gap_remains_unknown(self):
        with TemporaryDirectory() as folder:
            project = make_omf(Path(folder), source_tape_frame=3)
            timeline = self.cli("inspect", project)["timeline"]
            source, = timeline["sources"].values()
            self.assertIsNone(source["timecode"])
            self.assertIsNone(source["timecode_label"])
