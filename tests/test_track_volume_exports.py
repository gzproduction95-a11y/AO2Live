"""Verify WAV fader rendering and editable or rendered ALS track-volume export."""

from dataclasses import replace
import gzip
import json
from pathlib import Path
import shutil
import struct
from tempfile import TemporaryDirectory
import unittest
import wave
import xml.etree.ElementTree as ET

from sessionconvert.als import ARRANGEMENT, field, read_xml
from sessionconvert.cli import convert_one, parser, verify_output
from sessionconvert.media import ConversionError, command, probe
from sessionconvert.timeline import Clip, Source, Time, Timeline, Track, ZERO
from tests.fixtures import RATE, write_pcm


UNIT = Time(1, 64)
SAMPLE_UNIT = 750  # UNIT at 48 kHz.
ORIGIN = Time(3, 8)
END = ORIGIN + 7 * UNIT
TEMPO = 150
MEDIA_FRAMES = 7 * SAMPLE_UNIT


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg tools required")
class TrackVolumeExportsTest(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory(prefix="sessionconvert-track-volume-")
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        self.media = self.root / "dry.wav"
        write_pcm(self.media, MEDIA_FRAMES, 1, {
            index: (16384,) for index in (750, 1125, 1500, 1875, 3000, 3750, 4125)
        })
        self.source = Source("source", "Dry", self.media, None, False, sample_rate=RATE, bit_depth=16,
                             channels=1, duration=7 * UNIT)
        self.clips = (
            Clip("first", self.source.id, ORIGIN + UNIT, UNIT, 2 * UNIT, 0.5, ZERO, ZERO, ZERO, ZERO),
            Clip("second", self.source.id, ORIGIN + 4 * UNIT, 4 * UNIT, 2 * UNIT, 1, ZERO, ZERO, ZERO, ZERO),
        )

    def timeline(self, levels=(0.25, 0.75, 1.25), *, clip_curve=False):
        points = tuple(zip((ORIGIN - 2 * UNIT, ORIGIN + 2 * UNIT, ORIGIN + 4 * UNIT), levels))
        clips = self.clips
        if clip_curve:
            clips = (replace(clips[0], envelope=((ZERO, 0.5), (2 * UNIT, 1.5))), clips[1])
        track = Track("1", "Fader", clips, 1, volume=levels[0], pan=0.5, mute=False, volume_envelope=points)
        return Timeline("Fader Test", "AAF", None, ORIGIN, END, None, RATE, None,
                        (track,), {self.source.id: self.source}, (), (), ())

    def export(self, timeline, name, mode, *, post_fader=False):
        # Exercise the CLI's normal export path with the normalized source timeline.
        scratch = self.root / f"{name} scratch"
        scratch.mkdir()
        project = self.root / "Source.aaf"
        settings = parser().parse_args([
            "convert", str(project), "--output", str(self.root / name), "--export", mode,
            "--tempo", str(TEMPO), "--sample-rate", str(RATE), "--bit-depth", "16",
            "--stems-mode", "post-fader" if post_fader else "pre-fader",
        ])
        result = convert_one(project, timeline, settings, scratch)["exports"][mode]
        self.assertIn(result["status"], ("Success", "Partial Success"), result)
        output = Path(result["directory"])
        report = json.loads((output / "Conversion_Report.json").read_text(encoding="utf-8"))
        return output, report

    def read_stem(self, folder, stem, channels):
        with wave.open(str(folder / stem["path"]), "rb") as wav:
            self.assertEqual((wav.getnframes(), wav.getframerate(), wav.getsampwidth(), wav.getnchannels()),
                             (MEDIA_FRAMES, RATE, 2, channels))
            frames = struct.iter_unpack("<" + "h" * channels, wav.readframes(MEDIA_FRAMES))
            return {index: frame for index, frame in enumerate(frames) if any(frame)}

    def test_als_volume_target_and_shifted_knots_keep_two_independent_dry_clips(self):
        folder, report = self.export(self.timeline(), "Editable", "als")
        als = report["outputs"]["als"]
        track, = read_xml(folder / als["path"]).findall("LiveSet/Tracks/AudioTrack")
        envelopes = track.findall("AutomationEnvelopes/Envelopes/AutomationEnvelope")
        envelope, = envelopes
        mixer = track.find("DeviceChain/Mixer")
        volume_target = mixer.find("Volume/AutomationTarget").get("Id")
        self.assertEqual(field(envelope, "EnvelopeTarget/PointeeId"), volume_target)
        self.assertNotEqual(volume_target, mixer.find("Pan/AutomationTarget").get("Id"))
        self.assertEqual((field(mixer, "Volume/Manual"), field(mixer, "Pan/Manual")), ("0.5", "0.5"))
        events = envelope.findall("Automation/Events/FloatEvent")
        start, *knots = [(Time(event.get("Time")), Time(event.get("Value"))) for event in events]
        self.assertEqual(start, (Time(-63072000), Time(1, 2)))
        source_knots = [(ZERO, Time(1, 2)), (Time(5, 64), Time(3, 4)), (Time(5, 32), Time(5, 4))]
        self.assertTrue(set(source_knots).issubset(knots))
        self.assertEqual((knots[0], knots[-1]), (source_knots[0], source_knots[-1]))
        for (previous_time, previous_gain), (time, gain) in zip(knots, knots[1:]):
            self.assertLess(previous_time, time)
            self.assertLessEqual(max(gain, previous_gain) / min(gain, previous_gain), 1.080000000001)
        for (left, left_gain), (right, right_gain) in zip(source_knots, source_knots[1:]):
            intermediate = [(time, gain) for time, gain in knots if left < time < right]
            self.assertTrue(intermediate)
            for time, gain in intermediate:
                expected = left_gain + (right_gain - left_gain) * (time - left) / (right - left)
                self.assertAlmostEqual(gain, expected, places=12)
        self.assertEqual(als["track_volume_automation"], [{"arrangement_track_id": int(track.get("Id")),
                                                          "point_count": len(knots)}])
        self.assertEqual(als["source_track_volume_automation"], [{
            "track_id": "1", "name": "Fader", "source_points": [["11/32", 0.25], ["13/32", 0.75], ["7/16", 1.25]],
        }])

        first, second = track.find(ARRANGEMENT)
        self.assertNotEqual(first.get("Id"), second.get("Id"))
        for node, beats, offset, gain in ((first, (Time(5, 128), Time(15, 128)), UNIT, 0.5),
                                         (second, (Time(5, 32), Time(15, 64)), 4 * UNIT, 1)):
            actual = tuple(Time(field(node, key)) for key in ("CurrentStart", "CurrentEnd"))
            self.assertEqual(actual, beats)
            self.assertEqual(Time(field(node, "Loop/LoopStart")), offset)
            self.assertEqual(float(field(node, "SampleVolume")), gain)
            self.assertEqual(field(node, "IsWarped"), "false")
            media = folder / field(node, "SampleRef/FileRef/RelativePath")
            self.assertEqual(media.read_bytes(), self.media.read_bytes())
        self.assertEqual(als["rendered_clips"], [])
        moved = folder.rename(self.root / "Moved Editable")
        self.media.unlink()
        self.assertEqual(verify_output(moved)["status"], "pass")
        set_path = moved / als["path"]
        root = read_xml(set_path)
        target = root.find("LiveSet/Tracks/AudioTrack/AutomationEnvelopes/Envelopes/"
                           "AutomationEnvelope/EnvelopeTarget/PointeeId")
        target.set("Value", mixer.find("Pan/AutomationTarget").get("Id"))
        with gzip.open(set_path, "wb") as handle:
            ET.ElementTree(root).write(handle, encoding="utf-8")
        with self.assertRaisesRegex(ConversionError, "pan automation has an invalid event"):
            verify_output(moved)

    def test_wav_pre_fader_keeps_clip_curve_and_post_applies_track_curve_and_pan(self):
        timeline = self.timeline(clip_curve=True)
        pre, pre_report = self.export(timeline, "Pre", "stems")
        post, post_report = self.export(timeline, "Post", "stems", post_fader=True)
        pre_stem, = pre_report["outputs"]["stems"]
        post_stem, = post_report["outputs"]["stems"]
        self.assertIsNone(pre_stem["mixer"])
        self.assertEqual(post_stem["mixer"]["pan"], 0.5)
        self.assertEqual(post_stem["mixer"]["volume_envelope"], [["11/32", 0.25], ["13/32", 0.75], ["7/16", 1.25]])
        self.assertEqual(self.read_stem(pre, pre_stem, 1), {
            750: (4096,), 1125: (6144,), 1500: (8192,), 1875: (10240,),
            3000: (16384,), 3750: (16384,), 4125: (16384,),
        })
        self.assertEqual(self.read_stem(post, post_stem, 2), {
            750: (640, 1920), 1125: (1056, 3168), 1500: (1536, 4608), 1875: (2240, 6720),
            3000: (5120, 15360), 3750: (5120, 15360), 4125: (5120, 15360),
        })

    def test_varying_pan_and_volume_export_separately_and_render_together(self):
        timeline = self.timeline(clip_curve=True)
        track, = timeline.tracks
        points = tuple(zip((ORIGIN - 2 * UNIT, ORIGIN + 2 * UNIT, ORIGIN + 4 * UNIT), (-1.0, 1.0, -0.5)))
        timeline = replace(timeline, tracks=(replace(track, pan=-1.0, pan_envelope=points),))
        folder, report = self.export(timeline, "Pan Stems", "stems", post_fader=True)
        stem, = report["outputs"]["stems"]
        self.assertEqual(stem["mixer"]["pan_envelope"], [["11/32", -1.0], ["13/32", 1.0], ["7/16", -0.5]])
        self.assertEqual(self.read_stem(folder, stem, 2), {
            750: (640, 1920), 1125: (528, 3696), 1500: (0, 6144), 1875: (1680, 7280),
            3000: (15360, 5120), 3750: (15360, 5120), 4125: (15360, 5120),
        })
        folder, report = self.export(timeline, "Pan Live Set", "als")
        als = report["outputs"]["als"]
        node, = read_xml(folder / als["path"]).findall("LiveSet/Tracks/AudioTrack")
        envelopes = node.findall("AutomationEnvelopes/Envelopes/AutomationEnvelope")
        self.assertEqual(len(envelopes), 2)
        self.assertNotEqual(envelopes[0].get("Id"), envelopes[1].get("Id"))
        mixer = node.find("DeviceChain/Mixer")
        pan_target = mixer.find("Pan/AutomationTarget").get("Id")
        pan_envelope, = [item for item in envelopes if field(item, "EnvelopeTarget/PointeeId") == pan_target]
        events = pan_envelope.findall("Automation/Events/FloatEvent")
        self.assertEqual(field(mixer, "Pan/Manual"), "0")
        self.assertEqual([(Time(event.get("Time")), Time(event.get("Value"))) for event in events],
                         [(Time(-63072000), ZERO), (ZERO, ZERO), (Time(5, 64), Time(1)), (Time(5, 32), Time(-1, 2))])
        self.assertEqual(als["track_pan_automation"], [{"arrangement_track_id": int(node.get("Id")), "point_count": 3}])
        self.assertEqual(verify_output(folder)["status"], "pass")

    def test_automation_jumps_at_the_sample_and_remains_editable(self):
        samples = (1124, 1125, 1126, 1499, 1500, 1501)
        write_pcm(self.media, MEDIA_FRAMES, 1, {index: (16384,) for index in samples})
        before, after = (ORIGIN + Time(index, RATE) for index in (1125, 1500))
        times = (ORIGIN, before, before, after, after)
        timeline = self.timeline()
        track, = timeline.tracks
        track = replace(track, volume=0.25, pan=-1, volume_envelope=tuple(zip(times, (.25, .25, 1, 1, .5))),
                        pan_envelope=tuple(zip(times, (-1, -1, 1, 1, 0))))
        timeline = replace(timeline, tracks=(track,))
        stems, report = self.export(timeline, "Step Stems", "stems", post_fader=True)
        stem, = report["outputs"]["stems"]
        self.assertEqual(self.read_stem(stems, stem, 2), {
            1124: (2048, 0), 1125: (0, 8192), 1126: (0, 8192), 1499: (0, 8192),
            1500: (2048, 2048), 1501: (2048, 2048),
        })

        folder, report = self.export(timeline, "Step Live Set", "als")
        als = report["outputs"]["als"]
        path = folder / als["path"]
        root = read_xml(path)
        node, = root.findall("LiveSet/Tracks/AudioTrack")
        for parameter, levels in (("Volume", (.25, .25, 1, 1, .5)), ("Pan", (-1, -1, 1, 1, 0))):
            self.assertEqual(als[f"track_{parameter.lower()}_automation"][0]["point_count"], 5)
            target_id = node.find(f"DeviceChain/Mixer/{parameter}/AutomationTarget").get("Id")
            envelope, = (item for item in node.findall("AutomationEnvelopes/Envelopes/AutomationEnvelope")
                         if field(item, "EnvelopeTarget/PointeeId") == target_id)
            events = list(envelope.find("Automation/Events"))
            self.assertEqual([Time(event.get("Time")) for event in events[1:]],
                             [(time - ORIGIN) * TEMPO / 60 for time in times])
            self.assertEqual([float(event.get("Value")) for event in events[1:]], list(levels))
        self.assertEqual(verify_output(folder)["status"], "pass")

        points = envelope.find("Automation/Events")
        points.insert(3, ET.Element("FloatEvent", Id="99", Time=events[2].get("Time"), Value="0.75"))
        with gzip.open(path, "wb") as handle:
            ET.ElementTree(root).write(handle, encoding="utf-8")
        with self.assertRaisesRegex(ConversionError, "pan automation"):
            verify_output(folder)

    def test_stepped_volume_fallback_preserves_the_silent_side_and_dry_source(self):
        write_pcm(self.media, MEDIA_FRAMES, 1, {1124: (16384,), 1125: (16384,)})
        jump = ORIGIN + Time(1125, RATE)
        timeline = self.timeline()
        track, = timeline.tracks
        track = replace(track, volume=1, volume_envelope=((ORIGIN, 1), (jump, 1), (jump, 0)))
        folder, report = self.export(replace(timeline, tracks=(track,)), "Silent Step", "als")
        als = report["outputs"]["als"]
        self.assertEqual(als["track_volume_automation"], [])
        self.assertEqual(als["rendered_track_volume_automation"][0]["track_id"], "1")
        first = als["rendered_clips"][0]
        self.assertEqual((folder / first["original_media"]).read_bytes(), self.media.read_bytes())
        audio = command(["ffmpeg", "-v", "error", "-i", folder / first["rendered_media"], "-f", "f32le", "pipe:1"]).stdout
        frames = dict(enumerate(value for value, in struct.iter_unpack("<f", audio)))
        self.assertEqual({index: sample for index, sample in frames.items() if sample}, {374: .5})
        self.assertEqual(verify_output(folder)["status"], "pass")

    def test_out_of_range_track_curve_preserves_dry_media_and_renders_unclipped_float(self):
        folder, report = self.export(self.timeline(levels=(0.5, 4.5, 5.0), clip_curve=True), "Rendered", "als")
        als = report["outputs"]["als"]
        self.assertEqual(als["source_track_volume_automation"], [{
            "track_id": "1", "name": "Fader", "source_points": [["11/32", 0.5], ["13/32", 4.5], ["7/16", 5.0]],
        }])
        automation, = als["rendered_track_volume_automation"]
        self.assertEqual((automation["track_id"], automation["name"]), ("1", "Fader"))
        self.assertIn("outside Live's fader range", automation["reason"])
        self.assertTrue(any("outside Live's fader range" in warning for warning in report["warnings"]))
        track, = read_xml(folder / als["path"]).findall("LiveSet/Tracks/AudioTrack")
        self.assertEqual(field(track, "DeviceChain/Mixer/Volume/Manual"), "1")
        self.assertEqual(track.findall("AutomationEnvelopes/Envelopes/AutomationEnvelope"), [])
        first, second = als["rendered_clips"]
        first_clip, second_clip = track.find(ARRANGEMENT)
        self.assertNotEqual(first_clip.get("Id"), second_clip.get("Id"))
        for entry, clip, offset in ((first, first_clip, UNIT), (second, second_clip, 4 * UNIT)):
            self.assertTrue(entry["effects"]["track_volume_rendered"])
            self.assertEqual(Time(entry["original_offset_seconds"]), offset)
            self.assertEqual(field(clip, "SampleRef/FileRef/RelativePath"), entry["rendered_media"])
            self.assertEqual(Time(field(clip, "Loop/LoopStart")), ZERO)
            self.assertEqual((folder / entry["original_media"]).read_bytes(), self.media.read_bytes())
        self.assertEqual(field(first_clip, "SampleVolume"), "0.5")
        self.assertEqual(field(second_clip, "SampleVolume"), "1")
        moved = folder.rename(self.root / "Moved Rendered")
        self.media.unlink()
        for entry, expected in ((first, {0: 0.875, 375: 1.5, 750: 2.25, 1125: 2.890625}),
                                (second, {0: 2.5, 750: 2.5, 1125: 2.5})):
            rendered = moved / entry["rendered_media"]
            stream, = probe(rendered)["streams"]
            self.assertEqual(stream["codec_name"], "pcm_f32le")
            audio = command(["ffmpeg", "-v", "error", "-i", rendered, "-f", "f32le", "pipe:1"]).stdout
            values = [value for value, in struct.iter_unpack("<f", audio)]
            self.assertEqual(len(values), 2 * SAMPLE_UNIT)
            self.assertEqual({i: value for i, value in enumerate(values) if value}, expected)
        self.assertEqual(verify_output(moved)["status"], "pass")
        (moved / first["original_media"]).unlink()
        with self.assertRaisesRegex(ConversionError, "missing or external"):
            verify_output(moved)
