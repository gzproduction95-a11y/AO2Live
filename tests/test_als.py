from array import array
from dataclasses import replace
import gzip
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
import wave
import xml.etree.ElementTree as ET

from sessionconvert.als import ARRANGEMENT, verify_als, write_als
from sessionconvert.cli import REPORT, verify_output
from sessionconvert.media import ConversionError
from sessionconvert.timeline import Clip, Source, Time, Timeline, Track, ticks


class AbletonWriterTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not shutil.which("ffprobe") or not shutil.which("ffmpeg"):
            raise unittest.SkipTest("FFmpeg and ffprobe are required.")

    def setUp(self):
        directory = tempfile.TemporaryDirectory(prefix="sessionconvert-als-")
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.source_path = self.root / "原始.wav"
        with wave.open(str(self.source_path), "wb") as wav:
            wav.setparams((1, 2, 48000, 0, "NONE", "not compressed"))
            wav.writeframes(b"\x02\x00" * 48000)
        self.source = Source("1", "原始", self.source_path, None, False,
                             sample_rate=48000, channels=1, duration=Time(1))

    def timeline(self, clips):
        return Timeline("测试", "AAF", None, Time(0), Time(1), None, 48000, None,
                        (Track("1", "对话", clips, 1),), {"1": self.source}, (), (), ())

    @staticmethod
    def clip(clip_id, start, offset, length, gain=1.0):
        return Clip(clip_id, "1", start, offset, length, gain,
                    Time(0), Time(0), Time(0), Time(0))

    def write(self, model, reference_video=None):
        folder = self.root / "project"
        report = write_als(model, Time(0), Time(121), folder, self.root, reference_video=reference_video)
        return folder / report["path"], report

    def test_overlap_positions_trim_gain_and_moved_project(self):
        clips = (
            self.clip("a", Time(1, 5), Time(3, 10), Time(1, 2), 0.5),
            self.clip("b", Time(4, 10), Time(2, 10), Time(1, 2)),
            self.clip("c", Time(7, 10), Time(0), Time(1, 10)),
        )
        output, report = self.write(self.timeline(clips))
        self.assertEqual((report["track_count"], report["clip_count"], report["media_count"]), (2, 3, 1))
        self.assertTrue(report["structural_changes"])
        with gzip.open(output, "rb") as handle:
            root = ET.parse(handle).getroot()
        first = root.find(f"LiveSet/Tracks/AudioTrack/{ARRANGEMENT}/AudioClip")
        time_from_beats = lambda value: Time(value) * 60 / 121
        self.assertAlmostEqual(time_from_beats(first.get("Time")), clips[0].start)
        self.assertAlmostEqual(time_from_beats(first.find("CurrentEnd").get("Value")), clips[0].end)
        self.assertAlmostEqual(Time(first.find("Loop/LoopStart").get("Value")), clips[0].offset)
        self.assertEqual(first.find("SampleVolume").get("Value"), "0.5")
        self.assertEqual(first.find("IsWarped").get("Value"), "false")
        self.assertEqual(first.find("Loop/LoopOn").get("Value"), "false")
        self.assertEqual(next(output.parent.glob("Samples/Imported/*")).read_bytes(),
                         self.source_path.read_bytes())
        relocated = self.root / "moved"
        output.parent.rename(relocated)
        self.source_path.unlink()
        self.assertEqual(verify_als(relocated / output.name)["media_count"], 1)

    def test_missing_collected_media_fails_verification(self):
        output, _ = self.write(self.timeline((self.clip("a", Time(0), Time(0), Time(1)),)))
        next(output.parent.glob("Samples/Imported/*")).unlink()
        with self.assertRaisesRegex(ConversionError, "ALS media is missing"):
            verify_als(output)

    def test_default_arrangement_zoom_grows_with_project_duration(self):
        short = self.timeline((self.clip("a", Time(0), Time(0), Time(1)),))
        long = replace(self.timeline((self.clip("a", Time(180), Time(0), Time(1)),)), end=Time(181))
        zoom_path = "LiveSet/SequencerNavigator/BeatTimeHelper/CurrentZoom"
        zoom = []
        for folder_name, timeline in (("short", short), ("long", long)):
            folder = self.root / folder_name
            report = write_als(timeline, Time(0), Time(120), folder, self.root)
            with gzip.open(folder / report["path"], "rb") as handle:
                zoom.append(float(ET.parse(handle).find(zoom_path).get("Value")))
        self.assertGreaterEqual(zoom[0] * 400, 16)
        self.assertAlmostEqual(zoom[1] * 400, float(long.end) * 2)

    def test_saved_set_uses_relative_media_even_with_an_absolute_fallback(self):
        path, _ = self.write(self.timeline((self.clip("a", Time(0), Time(0), Time(1)),)))
        with gzip.open(path, "rb") as handle:
            root = ET.parse(handle)
        reference = root.find(f"LiveSet/Tracks/AudioTrack/{ARRANGEMENT}/AudioClip/SampleRef/FileRef")
        relative = Path(reference.find("RelativePath").get("Value"))
        fallback = path.parent / relative
        reference.find("Path").set("Value", str(fallback))
        moved = self.root / "Resaved and moved"
        shutil.copytree(path.parent, moved)
        with gzip.open(moved / path.name, "wb") as handle:
            root.write(handle, encoding="utf-8", xml_declaration=True)
        self.assertEqual(verify_als(moved / path.name)["media_count"], 1)
        with self.assertRaisesRegex(ConversionError, "project-relative"):
            verify_als(moved / path.name, generated=True)
        (moved / relative).unlink()
        self.assertTrue(fallback.is_file())
        with self.assertRaisesRegex(ConversionError, "ALS media is missing"):
            verify_als(moved / path.name)

    def test_verify_checks_integer_post_freeze_mode(self):
        output, _ = self.write(self.timeline((self.clip("a", Time(0), Time(0), Time(1)),)))
        with gzip.open(output, "rb") as handle:
            root = ET.parse(handle)
        mode = root.find("LiveSet/Tracks/AudioTrack/PostProcessFreezeClips")
        mode.set("Value", "false")
        with gzip.open(output, "wb") as handle:
            root.write(handle, encoding="utf-8", xml_declaration=True)
        with self.assertRaisesRegex(ConversionError, "post-freeze processing mode must be an integer"):
            verify_als(output)

    def test_source_trim_on_half_sample_uses_the_later_sample(self):
        with wave.open(str(self.source_path), "wb") as wav:
            wav.setparams((1, 2, 44100, 0, "NONE", "not compressed"))
            wav.writeframes(b"\x02\x00" * 44100)
        clip = self.clip("half", Time(0), Time(1, 24), Time(1, 4))
        path, _ = self.write(self.timeline((clip,)))
        with gzip.open(path, "rb") as handle:
            node = ET.parse(handle).find(f"LiveSet/Tracks/AudioTrack/{ARRANGEMENT}/AudioClip")
        self.assertEqual(ticks(Time(node.find("Loop/LoopStart").get("Value")), 44100), 1838)

    def read_floats(self, path):
        audio = subprocess.check_output(["ffmpeg", "-v", "error", "-i", path,
                                         "-f", "f32le", "-c:a", "pcm_f32le", "pipe:1"],
                                        timeout=15)
        result = array("f")
        result.frombytes(audio)
        return result

    def test_gain_and_partial_fade_preserve_dry_media_and_reuse_render(self):
        with wave.open(str(self.source_path), "wb") as wav:
            wav.setparams((1, 2, 48000, 0, "NONE", "not compressed"))
            wav.writeframes(b"\x00\x04" * 24000 + b"\x00\x20" * 24000)
        clip = replace(self.clip("a", Time(1, 5), Time(1, 2), Time(1, 4), 0.5),
                       fade_in=Time(1, 8), fade_in_offset=Time(1, 16), fade_out=Time(1, 20),
                       envelope=((Time(0), 0.5), (Time(1, 4), 1.5)))
        other = replace(clip, id="b", start=Time(1, 2))
        path, report = self.write(self.timeline((clip, other)))
        a, b = report["rendered_clips"]
        self.assertEqual(a["rendered_media"], b["rendered_media"])
        self.assertEqual(a["effects"], {
            "gain_envelope": [{"seconds": "0", "gain": 0.5}, {"seconds": "1/4", "gain": 1.5}],
            "fade_in": {"duration_seconds": "1/8", "offset_seconds": "1/16"},
        })
        self.assertEqual(a["original_offset_seconds"], "1/2")
        self.assertEqual((path.parent / a["original_media"]).read_bytes(), self.source_path.read_bytes())
        floats = self.read_floats(path.parent / a["rendered_media"])
        self.assertEqual(len(floats), 12000)
        self.assertLess(max(abs(value - 0.25 * (0.5 + i / 12000) * min(1, (i + 3000) / 6000))
                            for i, value in enumerate(floats)), 2e-8)
        with gzip.open(path, "rb") as handle:
            node = ET.parse(handle).find(f"LiveSet/Tracks/AudioTrack/{ARRANGEMENT}/AudioClip")
        self.assertEqual(a["arrangement_clip_id"], int(node.get("Id")))
        self.assertEqual(node.find("Loop/LoopStart").get("Value"), "0")
        self.assertEqual(node.find("SampleVolume").get("Value"), "0.5")
        self.assertEqual(node.find("IsWarped").get("Value"), "false")
        self.assertAlmostEqual(Time(node.find("Fades/FadeOutLength").get("Value")) * 60 / 121,
                               clip.fade_out)
        (path.parent / REPORT).write_text(json.dumps({"mode": "als", "outputs": {"als": report}}))
        self.assertEqual(verify_output(path.parent)["status"], "pass")
        (path.parent / a["original_media"]).unlink()
        with self.assertRaisesRegex(ConversionError, "missing or external file"):
            verify_output(path.parent)

    def test_crossfade_renders_complementary_linear_fades_on_separate_tracks(self):
        first = replace(self.clip("a", Time(0), Time(0), Time(1, 2)), fade_out=Time(1, 4))
        second = replace(self.clip("b", Time(1, 4), Time(0), Time(1, 2)), fade_in=Time(1, 4))
        path, report = self.write(self.timeline((first, second)))
        a, b = report["rendered_clips"]
        self.assertEqual((report["track_count"], report["clip_count"]), (2, 2))
        self.assertEqual(set(a["effects"]), {"fade_out"})
        self.assertEqual(set(b["effects"]), {"fade_in"})
        self.assertNotEqual(a["rendered_media"], b["rendered_media"])
        fade_out = self.read_floats(path.parent / a["rendered_media"])[12000:]
        fade_in = self.read_floats(path.parent / b["rendered_media"])[:12000]
        self.assertEqual(len(fade_in), 12000)
        self.assertLess(max(abs(x + y - 2 / 32768) for x, y in zip(fade_out, fade_in)), 5e-12)

    def test_fractional_frame_video_uses_video_duration_and_audio_sample_rate(self):
        video = self.root / "Reference_Video.mp4"
        subprocess.run(
            ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=blue:s=64x48:r=30000/1001",
             "-f", "lavfi", "-i", "sine=sample_rate=48000", "-t", "1", "-frames:v", "7",
             "-c:v", "mpeg4", "-c:a", "aac", str(video)],
            check=True, timeout=15,
        )
        output, report = self.write(self.timeline((self.clip("a", Time(0), Time(0), Time(1)),)),
                                    reference_video=video)
        self.assertEqual(report["reference_video"], "Samples/Imported/Reference_Video.mp4")
        with gzip.open(output, "rb") as handle:
            tracks = ET.parse(handle).find("LiveSet/Tracks")
        clip = tracks[-1].find(f"{ARRANGEMENT}/AudioClip")
        self.assertEqual(clip.find("SampleRef/DefaultSampleRate").get("Value"), "48000")
        self.assertEqual(clip.find("SampleRef/DefaultDuration").get("Value"), "11211")
        self.assertAlmostEqual(Time(clip.find("Loop/LoopEnd").get("Value")), Time(7007, 30000))
        self.assertAlmostEqual(Time(clip.find("CurrentEnd").get("Value")) * 60 / 121, Time(7007, 30000))

    def test_stereo_source_and_same_file_channel_pair_share_copy(self):
        with wave.open(str(self.source_path), "wb") as wav:
            wav.setparams((2, 2, 48000, 0, "NONE", "not compressed"))
            wav.writeframes(b"\x02\x00\x04\x00" * 48000)
        source = Source("a", "Stereo", self.source_path, None, False,
                        channels=2, sample_rate=48000, duration=Time(1))
        left = Source("l", "Left", self.source_path, None, False, 0, channels=1)
        right = Source("r", "Right", self.source_path, None, False, 1, channels=1)
        pair = Source("b", "Combined", None, None, False, channel_sources=("l", "r"), channels=2)
        clips = tuple(
            Clip(item, item, Time(index, 2), Time(0), Time(1, 2), 1,
                 Time(0), Time(0), Time(0), Time(0))
            for index, item in enumerate(("a", "b"))
        )
        model = Timeline("Stereo", "AAF", None, Time(0), Time(1), None, 48000, None,
                         (Track("1", "Stereo", clips, 2),), {s.id: s for s in (source, left, right, pair)},
                         (), (), ())
        path, report = self.write(model)
        self.assertEqual((report["clip_count"], report["media_count"], report["collected_media_reformatted"]),
                         (2, 1, 0))
        self.assertEqual(next(path.parent.glob("Samples/Imported/*")).read_bytes(),
                         self.source_path.read_bytes())
        split_folder = self.root / "split"
        split = write_als(model, Time(0), Time(121), split_folder, self.root, split_stereo=True)
        self.assertEqual((split["track_count"], split["clip_count"], split["media_count"]), (2, 4, 2))
        for side, sample in (("L", b"\x02\x00"), ("R", b"\x04\x00")):
            media, = (split_folder / "Samples/Imported").glob(f"*_{side}.wav")
            with wave.open(str(media), "rb") as wav:
                self.assertEqual(wav.getnchannels(), 1)
                self.assertEqual(wav.readframes(48000), sample * 48000)
