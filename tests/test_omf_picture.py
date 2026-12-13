"""Exercise external OMF 2 picture imports with a synthetic Bento fixture."""

import json
from pathlib import Path
import shutil
import struct
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
import wave

from sessionconvert.als import ARRANGEMENT, field, read_xml
from sessionconvert.media import ffmpeg
from sessionconvert.timeline import Time
from tests.fixtures import RATE, BentoFixture, write_pcm
from tests.test_aaf_picture import frame_colors


FPS = 25
FRAME = Time(1, FPS)
FRAME_COUNT = 9
SAMPLES = FRAME_COUNT * RATE // FPS
IMPULSES = {3841: (2000,), 9602: (-3210,)}


def make_omf_picture(folder, use_speed_effect=False):
    media = folder / "External Media"
    media.mkdir()
    reference = media / "编辑参考.mov"
    ffmpeg("-f", "lavfi", "-i", f"color=red:s=320x180:r={FPS}",
           "-f", "lavfi", "-i", f"color=blue:s=320x180:r={FPS}",
           "-filter_complex", "[0:v]trim=end_frame=4[r];[1:v]trim=end_frame=4[b];[r][b]concat=n=2:v=1:a=0[v]",
           "-map", "[v]", "-r", FPS, "-frames:v", 8,
           "-c:v", "prores_ks", "-profile:v", "proxy", "-pix_fmt", "yuv422p10le", reference)
    audio = folder / "sync.wav"
    write_pcm(audio, SAMPLES, 1, IMPULSES)

    bento = BentoFixture("<")
    obj = bento.obj
    audio_file, picture_file, master, picture_tape = (2, 3, 4), (2, 3, 5), (2, 3, 6), (2, 3, 7)

    def slot(number, rate, segment, track, name, origin=0):
        obj(number, "MSLT", **{"OMFI:MSLT:TrackDesc": number + 1, "OMFI:MSLT:EditRate": (rate, 1),
                              "OMFI:MSLT:Segment": segment})
        obj(number + 1, "TRKD", **{"OMFI:TRKD:TrackID": track, "OMFI:TRKD:TrackName": name,
                                  "OMFI:TRKD:Origin": origin})

    def component(number, component_class, length, kind, properties=None):
        return obj(number, component_class, **{"OMFI:CPNT:Length": length, "OMFI:CPNT:DataKind": kind,
                                                **(properties or {})})

    def reference_clip(number, length, kind, uid, track, start):
        return component(number, "SCLP", length, kind, {"OMFI:SCLP:SourceID": uid,
                                                       "OMFI:SCLP:SourceTrackID": track,
                                                       "OMFI:SCLP:StartTime": start})

    obj(1, "HEAD", **{"OMFI:HEAD:ByteOrder": b"II", "OMFI:HEAD:Version": bytes((2, 0)),
                      "OMFI:HEAD:Mobs": (2, 3, 4, 5, 50), "OMFI:HEAD:PrimaryMobs": 2, "OMFI:HEAD:MediaData": 6})
    obj(2, "CMOB", **{"OMFI:MOBJ:MobID": (1, 3, 4), "OMFI:MOBJ:Name": "Linked OMF Picture",
                      "OMFI:MOBJ:Slots": (10, 20)})
    obj(3, "SMOB", **{"OMFI:MOBJ:MobID": audio_file, "OMFI:MOBJ:Name": "Sync audio",
                      "OMFI:MOBJ:Slots": 13, "OMFI:SMOB:MediaDescription": 16})
    obj(4, "SMOB", **{"OMFI:MOBJ:MobID": picture_file, "OMFI:MOBJ:Name": "Picture file",
                      "OMFI:MOBJ:Slots": 33, "OMFI:SMOB:MediaDescription": 36})
    obj(5, "MMOB", **{"OMFI:MOBJ:MobID": master, "OMFI:MOBJ:Name": "Picture master", "OMFI:MOBJ:Slots": 30})
    obj(6, "WAVE", **{"OMFI:MDAT:MobID": audio_file, "OMFI:WAVE:AudioData": audio.read_bytes()})
    sound, picture = (obj(number, "DDEF", **{"OMFI:DDEF:DataKindID": kind})
                      for number, kind in ((7, "omfi:data:Sound"), (8, "omfi:data:Picture")))
    slot(10, RATE, 12, 1, "Sync", origin=RATE // FPS)
    reference_clip(12, SAMPLES, sound, audio_file, 1, 0)
    slot(13, RATE, 15, 1, "Source audio")
    component(15, "SCLP", SAMPLES, sound)
    obj(16, "WAVD", **{"OMFI:MDFL:IsOMFI": b"\x01"})

    slot(20, FPS, 22, 2, "Picture", origin=1)
    component(22, "SEQU", 7, picture, {"OMFI:SEQU:Components": (23, 40 if use_speed_effect else 24, 25, 26)})
    component(23, "FILL", 2, picture)
    reference_clip(24, 2, picture, master, 2, 2)
    component(25, "FILL", 1, picture)
    reference_clip(26, 2, picture, master, 2, 0)
    slot(30, FPS, 32, 2, "Master picture")
    reference_clip(32, 6, picture, picture_file, 2, 1)
    slot(33, FPS, 35, 2, "Source picture", origin=1)
    reference_clip(35, 8, picture, picture_tape, 2, 3)
    obj(36, "CDCI", **{"OMFI:MDFL:IsOMFI": b"\x00", "OMFI:MDFL:Length": 8,
                       "OMFI:MDFL:SampleRate": (FPS, 1), "OMFI:MDES:Locator": 37})
    obj(37, "NETL", **{"OMFI:NETL:URLString": reference.as_uri()})
    obj(50, "SMOB", **{"OMFI:MOBJ:MobID": picture_tape, "OMFI:MOBJ:Slots": (51, 54)})
    slot(51, FPS, 53, 2, "Original picture", origin=2)
    component(53, "SCLP", 100, picture)
    slot(54, FPS, 56, 3, "Source timecode", origin=3)
    timecode = obj(57, "DDEF", **{"OMFI:DDEF:DataKindID": "omfi:data:Timecode"})
    component(56, "TCCP", 100, timecode, {"OMFI:TCCP:Start": 180000, "OMFI:TCCP:FPS": struct.pack("<H", 25),
                                        "OMFI:TCCP:Drop": b"\0"})
    if use_speed_effect:
        component(40, "EFFE", 2, picture, {"OMFI:EFFE:EffectKind": 41, "OMFI:EFFE:EffectSlots": 42})
        obj(41, "EDEF", **{"OMFI:EDEF:EffectID": "omfi:effect:VideoSpeedControl"})
        obj(42, "ESLT", **{"OMFI:ESLT:ArgID": struct.pack("<i", -1), "OMFI:ESLT:ArgValue": 24})
    project = folder / "linked.omf"
    project.write_bytes(bento.bytes())
    audio.unlink()
    return project, reference


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg tools required")
class LinkedOMFVideoTest(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory(prefix="sessionconvert-omf-picture-test-")
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        self.inputs = self.root / "Inputs"
        self.inputs.mkdir()

    def cli(self, *args, codes=(0,)):
        result = subprocess.run([sys.executable, "-m", "sessionconvert", *map(str, args)],
                                capture_output=True, text=True, timeout=45)
        self.assertIn(result.returncode, codes, result.stdout + result.stderr)
        return json.loads(result.stdout)

    def report(self, folder):
        return json.loads((folder / "Conversion_Report.json").read_text(encoding="utf-8"))

    def test_picture_track_origins_master_offset_gap_and_moved_outputs(self):
        project, source_movie = make_omf_picture(self.inputs)
        timeline = self.cli("inspect", project)["timeline"]
        self.assertEqual(timeline["unresolved"], [])
        self.assertEqual((Time(timeline["start"]), Time(timeline["frame_rate"])), (-FRAME, FPS))
        self.assertEqual([(Time(shot["start"]), Time(shot["offset"]), Time(shot["length"]))
                          for shot in timeline["shots"]], [(FRAME, 4 * FRAME, 2 * FRAME), (4 * FRAME, 2 * FRAME, 2 * FRAME)])
        self.assertTrue(all(shot["path"] == str(source_movie) and not shot["embedded"] for shot in timeline["shots"]))
        self.assertEqual([shot["timecode_label"] for shot in timeline["shots"]], ["02:00:00:06"] * 2)

        result = self.cli("convert", project, "--export", "stems,als", "--output", self.root / "Exports",
                          "--bit-depth", 16, "--video-format", "mov-prores-proxy", codes=(3,))
        stems, ableton = (Path(result["exports"][mode]["directory"]) for mode in ("stems", "als"))
        stems_report, als_report = map(self.report, (stems, ableton))
        self.assertEqual(Time(stems_report["origin"]), -FRAME)
        self.assertEqual(stems_report["video_sync"], "OMF picture track")
        self.assertEqual(Time(stems_report["video_minus_audio_duration"]), 0)
        self.assertEqual(stems_report["extracted_picture_sources"], 0)
        for report in (stems_report, als_report):
            picture_clock, = report["source_media_timecodes"]["picture"]
            self.assertEqual(picture_clock["label"], "02:00:00:06")
        stem_video, als_video = (report["outputs"]["video"] for report in (stems_report, als_report))
        self.assertEqual((stem_video["frames"], Time(stem_video["frame_rate"])), (FRAME_COUNT, FPS))
        self.assertEqual((stems / stem_video["path"]).read_bytes(), (ableton / als_video["path"]).read_bytes())
        self.assertTrue(als_report["reference_video_in_arrangement"])

        stems = stems.rename(self.root / "Moved Stems")
        ableton = ableton.rename(self.root / "Moved Ableton")
        shutil.rmtree(self.inputs)
        self.assertEqual(frame_colors(stems / stem_video["path"]), "KKBBKRRKK")
        stem, = stems_report["outputs"]["stems"]
        with wave.open(str(stems / stem["path"]), "rb") as wav:
            self.assertEqual((wav.getnframes(), wav.getframerate(), wav.getsampwidth()), (SAMPLES, RATE, 2))
            samples = struct.iter_unpack("<h", wav.readframes(SAMPLES))
            self.assertEqual({index: sample for index, sample in enumerate(samples) if sample[0]}, IMPULSES)
        als = ableton / als_report["outputs"]["als"]["path"]
        _, video_track = read_xml(als).findall("LiveSet/Tracks/AudioTrack")
        video_clip, = video_track.find(ARRANGEMENT)
        self.assertEqual(field(video_clip, "SampleRef/FileRef/RelativePath"), als_video["path"])
        self.assertEqual(field(video_clip, "CurrentStart"), "0")
        checks = self.cli("verify", stems, ableton, als)
        self.assertEqual([check["status"] for check in checks], ["pass", "pass", "pass"])

    def test_unsupported_picture_effect_can_be_replaced_with_user_reference(self):
        project, reference = make_omf_picture(self.inputs, use_speed_effect=True)
        timeline = self.cli("validate", project, codes=(2,))["timeline"]
        diagnostic = next(item for item in timeline["unresolved"] if item["kind"] == "video"
                          and item["status"] == "unsupported")
        self.assertTrue(diagnostic["error"])
        output = self.root / "Exports"
        result = self.cli("convert", project, "--output", output, codes=(2,))
        self.assertEqual(result["status"], "Failed")
        self.assertIn(diagnostic, result["unresolved"])

        result = self.cli("convert", project, "--output", output, "--video", reference, "--video-offset", 0,
                          "--video-format", "mov-prores-proxy", codes=(0, 3))
        stems = Path(result["exports"]["stems"]["directory"])
        report = self.report(stems)
        self.assertIn(diagnostic, report["source_picture_issues"])
        self.assertEqual(report["video_sync"], "manual frame offset")
        self.assertEqual(frame_colors(stems / report["outputs"]["video"]["path"]), "RRRRBBBBK")
