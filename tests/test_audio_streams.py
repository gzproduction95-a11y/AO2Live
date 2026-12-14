import gzip
import json
from pathlib import Path
import shutil
import struct
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
import xml.etree.ElementTree as ET

from sessionconvert.als import ARRANGEMENT, write_als
from sessionconvert.audio import render_stems
from sessionconvert.media import Relinker
from sessionconvert.timeline import Clip, Source, Time, Timeline, Track, ZERO
from tests.fixtures import write_pcm


RATE = 48000


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg tools required")
class AudioStreamTest(unittest.TestCase):
    cli_command = (sys.executable, "-m", "sessionconvert")

    @classmethod
    def setUpClass(cls):
        workspace = TemporaryDirectory()
        cls.addClassCleanup(workspace.cleanup)
        cls.root = Path(workspace.name).resolve()
        mono, stereo, alternate = (cls.root / name for name in ("mono.wav", "stereo.wav", "alternate.wav"))
        write_pcm(mono, 2048, 1, {53: (16384,)}, rate=44100)
        write_pcm(stereo, 4096, 2, {333: (8192, -4096), 3500: (4096, -8192)})
        write_pcm(alternate, 3500, 2, {333: (-8192, 2048)})
        cls.capture = cls.root / "original" / "capture.mov"
        cls.capture.parent.mkdir()
        subprocess.run([
            "ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=s=32x32:r=25:d=0.12", "-i", mono,
            "-itsoffset", "0.010", "-i", stereo, "-itsoffset", "0.020", "-i", alternate,
            "-map", "0:v:0", "-map", "1:a:0", "-map", "2:a:0", "-map", "3:a:0",
            "-c:v", "mpeg4", "-c:a", "copy", cls.capture,
        ], check=True, timeout=15)

    def setUp(self):
        workspace = TemporaryDirectory()
        self.addCleanup(workspace.cleanup)
        self.output = Path(workspace.name).resolve()

    def model(self):
        mono = Source("mono", "Original", self.capture, None, False, sample_rate=44100,
                      channels=1, duration=Time(2048, 44100))
        stereo = Source("stereo", "Original", self.capture, None, False, sample_rate=RATE, channels=2,
                        duration=Time(4096, RATE), audio_stream=1)
        tracks = (Track("1", "Camera", (self.clip("a", mono.id, 100, 0),), 1),
                  Track("2", "Recorder", (self.clip("b", stereo.id, 200, 256, "First edit"),
                                          self.clip("c", stereo.id, 900, 3450, "Second edit")), 2))
        return Timeline("Example", "FCPXML", None, ZERO, Time(1500, RATE), None, None, None, tracks,
                        {source.id: source for source in (mono, stereo)}, (), (), ())

    @staticmethod
    def clip(clip_id, source, start, trim, name=None):
        return Clip(clip_id, source, Time(start, RATE), Time(trim, RATE), Time(500, RATE), 1.0,
                    ZERO, ZERO, ZERO, ZERO, name=name)

    @staticmethod
    def impulses(path, channels):
        pcm = subprocess.check_output(["ffmpeg", "-v", "error", "-i", path, "-f", "s16le", "pipe:1"], timeout=15)
        return {index: frame for index, frame in enumerate(struct.iter_unpack("<" + "h" * channels, pcm))
                if any(frame)}

    def fcpxml(self, name, asset_audio, edits, *, locator=None):
        path = self.output / f"{name}.fcpxml"
        path.write_text(f'''<fcpxml version="1.10"><resources>
          <format id="r1" frameDuration="1/25s"/>
          <asset id="r2" name="Original" start="90s" duration="3/25s" hasVideo="1" hasAudio="1" {asset_audio}>
            <media-rep kind="original-media" src="{locator or self.capture.as_uri()}"/>
          </asset></resources>
          <project name="{name}"><sequence format="r1" tcStart="3600s" duration="1/25s">
            <spine>{edits}</spine>
          </sequence></project>
        </fcpxml>''', encoding="utf-8")
        return path

    def cli(self, *arguments):
        result = subprocess.run([*self.cli_command, *map(str, arguments)], capture_output=True, text=True, timeout=20)
        try:
            return result.returncode, json.loads(result.stdout)
        except ValueError:
            self.fail(result.stdout + result.stderr)

    def test_fcpxml_cli_applies_selected_stream_start_to_stems_and_als(self):
        project = self.fcpxml("Selected recording", 'audioSources="3" audioRate="48000"', '''
          <audio ref="r2" srcID="2" srcCh="1,2" role="Music.Live" name="First edit"
                 offset="864001/240s" start="135023/1500s" duration="1/96s"/>
          <audio ref="r2" srcID="2" srcCh="1,2" role="Music.Live" name="Second edit"
                 offset="576003/160s" start="144131/1600s" duration="1/96s"/>
        ''')
        output = self.output / "export"
        code, result = self.cli("convert", project, "--output", output, "--export", "stems,als", "--bit-depth", "16")
        self.assertIn(code, (0, 3), result)
        stems = Path(result["exports"]["stems"]["directory"])
        stem, = stems.glob("*.wav")
        self.assertEqual(self.impulses(stem, 2), {277: (8192, -4096), 950: (4096, -8192)})
        report = json.loads((stems / "Conversion_Report.json").read_text(encoding="utf-8"))
        reported_clips = report["audio_tracks"][0]["clips"]
        for clip in reported_clips:
            self.assertEqual([(part["audio_stream"], part["channel"]) for part in clip["channels"]], [(1, 0), (1, 1)])
        ableton = Path(result["exports"]["als"]["directory"])
        live_set, = ableton.glob("*.als")
        with gzip.open(live_set, "rb") as handle:
            clips = ET.parse(handle).findall(f"LiveSet/Tracks/AudioTrack/{ARRANGEMENT}/AudioClip")
        self.assertEqual([clip.find("Name").get("Value") for clip in clips], ["First edit", "Second edit"])
        self.assertEqual([round(Time(clip.get("Time")) * RATE / 2) for clip in clips], [200, 900])
        offsets = [round(Time(clip.find("Loop/LoopStart").get("Value")) * RATE) for clip in clips]
        self.assertEqual(offsets, [256, 3450])
        names = {clip.find("SampleRef/FileRef/RelativePath").get("Value") for clip in clips}
        audio, = names
        self.assertEqual(self.impulses(ableton / audio, 2), {333: (8192, -4096), 3500: (4096, -8192)})
        code, verification = self.cli("verify", stems, ableton)
        self.assertEqual(code, 0, verification)
        self.assertEqual([result["status"] for result in verification], ["pass", "pass"])

    def test_fcpxml_cli_blocks_undeclared_audio_streams_even_if_xml_claims_one(self):
        project = self.fcpxml("Ambiguous recording", 'audioSources="1" audioChannels="2" audioRate="48000"', '''
          <asset-clip ref="r2" name="Unknown recording" offset="3600s" start="90s" duration="1/25s"/>
        ''')
        output = self.output / "export"
        code, result = self.cli("convert", project, "--output", output, "--export", "stems,als")
        self.assertEqual(code, 2, result)
        issue, = result["unresolved"]
        self.assertIn("does not identify which recording", issue["error"])
        self.assertEqual(list(output.iterdir()) if output.exists() else [], [])

    def test_fcpxml_cli_cannot_relink_an_asset_to_different_files_for_different_streams(self):
        reordered = self.output / self.capture.name
        subprocess.run(["ffmpeg", "-v", "error", "-i", self.capture, "-map", "0:v:0", "-map", "0:a:1",
                        "-map", "0:a:0", "-c", "copy", reordered], check=True, timeout=15)
        project = self.fcpxml("Moved recording", 'audioSources="2" audioRate="48000"', '''
          <audio ref="r2" srcID="1" role="Music.Live" name="First recording"
                 offset="864001/240s" start="135023/1500s" duration="1/96s"/>
          <audio ref="r2" srcID="2" role="Music.Live" name="Second recording"
                 offset="576003/160s" start="144131/1600s" duration="1/96s"/>
        ''', locator="file:///unmounted/capture.mov")
        output = self.output / "export"
        code, result = self.cli("convert", project, "--media-root", self.capture.parent, "--output", output,
                                "--export", "stems,als")
        self.assertEqual(code, 2, result)
        issue, = result["unresolved"]
        self.assertEqual(issue["status"], "ambiguous")
        self.assertEqual(set(issue["candidates"]), {str(self.capture), str(reordered)})
        self.assertEqual(list(output.iterdir()) if output.exists() else [], [])

    def test_stems_select_the_audio_stream_before_splitting_channels(self):
        timeline = self.model()
        for split in (False, True):
            with self.subTest(split=split):
                output = self.output / str(split)
                output.mkdir()
                render_stems(timeline, ZERO, timeline.end, RATE, "16", output, output, split_stereo=split)
                self.assertTrue(self.impulses(output / "01_Camera.wav", 1))
                if split:
                    self.assertEqual(self.impulses(output / "02_Recorder_L.wav", 1), {277: (8192,), 950: (4096,)})
                    self.assertEqual(self.impulses(output / "02_Recorder_R.wav", 1), {277: (-4096,), 950: (-8192,)})
                else:
                    self.assertEqual(self.impulses(output / "02_Recorder.wav", 2),
                                     {277: (8192, -4096), 950: (4096, -8192)})

    def test_als_keeps_individual_clip_names_and_collects_each_audio_stream(self):
        timeline = self.model()
        for split in (False, True):
            with self.subTest(split=split):
                output = self.output / str(split)
                result = write_als(timeline, ZERO, 120, output, self.output, split_stereo=split)
                with gzip.open(output / result["path"], "rb") as handle:
                    clips = ET.parse(handle).findall(f"LiveSet/Tracks/AudioTrack/{ARRANGEMENT}/AudioClip")
                names = [item.find("Name").get("Value") for item in clips]
                paths = [item.find("SampleRef/FileRef/RelativePath").get("Value") for item in clips]
                self.assertEqual(names, (["Original", "First edit_L", "Second edit_L", "First edit_R", "Second edit_R"]
                                         if split else ["Original", "First edit", "Second edit"]))
                self.assertEqual(paths[1], paths[2])
                self.assertNotEqual(paths[0], paths[1])
                self.assertEqual(self.impulses(output / paths[0], 1), {53: (16384,)})
                self.assertEqual(clips[0].find("SampleRef/DefaultSampleRate").get("Value"), "44100")
                self.assertEqual(clips[1].find("SampleRef/DefaultSampleRate").get("Value"), "48000")
                self.assertAlmostEqual(Time(clips[1].find("Loop/LoopStart").get("Value")), Time(256, RATE))
                if split:
                    self.assertEqual(paths[3], paths[4])
                    self.assertNotEqual(paths[1], paths[3])
                    self.assertEqual(self.impulses(output / paths[1], 1), {333: (8192,), 3500: (4096,)})
                    self.assertEqual(self.impulses(output / paths[3], 1), {333: (-4096,), 3500: (-8192,)})
                else:
                    self.assertEqual(self.impulses(output / paths[1], 2), {333: (8192, -4096), 3500: (4096, -8192)})

    def test_als_joins_channels_from_distinct_streams_in_the_same_file(self):
        left = Source("left", "Main", self.capture, None, False, channel=0, channels=1, audio_stream=1)
        right = Source("right", "Alternate", self.capture, None, False, channel=1, channels=1, audio_stream=2)
        pair = Source("pair", "Pair", None, None, False, channel_sources=("left", "right"), channels=2)
        track = Track("1", "Pair", (self.clip("a", pair.id, 100, 256),), 2)
        timeline = Timeline("Example", "FCPXML", None, ZERO, Time(1500, RATE), None, None, None, (track,),
                            {source.id: source for source in (left, right, pair)}, (), (), ())
        result = write_als(timeline, ZERO, 120, self.output / "joined", self.output)
        media, = result["media_paths"]
        self.assertEqual(self.impulses(self.output / "joined" / media, 2), {333: (8192, 2048)})

    def test_relink_compares_format_start_and_length_on_the_selected_audio_stream(self):
        swapped = self.output / "swapped" / self.capture.name
        later = self.output / "later" / self.capture.name
        for output, index in ((swapped, 0), (later, 2)):
            output.parent.mkdir()
            subprocess.run(["ffmpeg", "-v", "error", "-i", self.capture, "-map", "0:v:0", "-map", "0:a:1",
                            "-map", f"0:a:{index}", "-c", "copy", output], check=True, timeout=15)
        relinker = Relinker(self.output / "project.fcpxml", (self.capture.parent,), {}, True)
        locators = ["file:///unmounted/capture.mov"]
        mono = {"channels": 1, "sample_rate": 44100, "start": "0", "sample_frames": 2048}
        stereo = {"channels": 2, "sample_rate": RATE}
        self.assertEqual(relinker.resolve(locators, self.capture.name, expected=mono, audio_stream=0), self.capture)
        self.assertEqual(relinker.resolve(locators, self.capture.name, expected=mono, audio_stream=1), swapped)
        self.assertEqual(relinker.resolve(locators, self.capture.name, expected={**stereo, "start": "1/100"},
                                          audio_stream=1), self.capture)
        self.assertEqual(relinker.resolve(locators, self.capture.name, expected={**stereo, "duration": "7/96"},
                                          audio_stream=1), later)
        self.assertIsNone(relinker.resolve([self.capture.as_uri()], self.capture.name, audio_stream=3))
        issue, = relinker.unresolved.values()
        self.assertEqual((issue["status"], issue["audio_stream"]), ("mismatched", 3))
