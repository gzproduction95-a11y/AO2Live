"""Round-trip embedded picture essence in synthetic OMF 2 fixtures."""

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


FPS = Time(24000, 1001)
FRAME = 1 / FPS
FRAME_COUNT = 9
SAMPLES = int(FRAME_COUNT * FRAME * RATE)
IMPULSES = {4011: (2000,), 10014: (-3210,)}


def typed_bento(fixture, frame_index_width):
    # Bento's global type names are object names under property 23, separate
    # from the usual globally named properties under property 24.
    names = {
        "OMFI:JPEG:FrameIndex": f"omfi:Position{frame_index_width}Array",
        "OMFI:IDAT:ImageData": "omfi:DataValue",
        "OMFI:DIDD:FrameLayout": "omfi:LayoutType",
        "OMFI:DIDD:Compression": "omfi:String",
    }
    property_types = {fixture.properties[name]: number for number, name in enumerate(names, 90)
                      if name in fixture.properties}
    type_objects = {number: {23: type_name.encode() + b"\0"}
                    for number, type_name in enumerate(names.values(), 90)}
    property_objects = {number: {24: name.encode() + b"\0"} for name, number in fixture.properties.items()}
    values, toc = bytearray(), bytearray()
    for obj, properties in {**fixture.objects, **type_objects, **property_objects}.items():
        for index, (property_id, value) in enumerate(properties.items()):
            toc += bytes([1]) + fixture.number(obj, property_id) if index == 0 else bytes([2]) + fixture.number(property_id)
            type_id = property_types.get(property_id, 32)
            toc += fixture.number(type_id) + bytes([5]) + fixture.number(len(values), len(value))
            values.extend(value)
    label = bytes.fromhex("a4434da5486472d7")
    return bytes(values + toc) + label + struct.pack(fixture.order + "HHHHII", 0, 16, 2, 0, len(values), len(toc))


def jpeg_frames(folder):
    frames = folder / "JPEG Frames"
    frames.mkdir()
    ffmpeg("-f", "lavfi", "-i", f"color=red:s=320x180:r={FPS}",
           "-f", "lavfi", "-i", f"color=blue:s=320x180:r={FPS}",
           "-filter_complex", "[0:v]trim=end_frame=4[r];[1:v]trim=end_frame=4[b];[r][b]concat=n=2:v=1:a=0,"
           "drawbox=x=3:y=3:w=9:h=9:color=white:t=fill:enable='eq(n,3)+eq(n,6)'[v]",
           "-map", "[v]", "-r", FPS, "-frames:v", 8, "-threads:v", 1,
           "-c:v", "mjpeg", "-pix_fmt", "yuvj422p", "-q:v", 3, frames / "frame-%02d.jpg")
    encoded = [path.read_bytes() for path in sorted(frames.glob("*.jpg"))]
    assert len(encoded) == 8 and all(frame.startswith(b"\xff\xd8") and frame.endswith(b"\xff\xd9")
                                     for frame in encoded)
    assert len({len(frame) for frame in encoded}) > 1
    shutil.rmtree(frames)
    return encoded


def make_embedded_omf(folder, order="<", index_width=32, *, corrupt_index=False, layout=0,
                      sidecar=False, mismatched_uid=False, terminal_offset=True, uncompressed=False,
                      truncated=False):
    audio = folder / "sync.wav"
    write_pcm(audio, SAMPLES, 1, IMPULSES)
    fixture = BentoFixture(order)
    obj = fixture.obj
    audio_file, picture_file = (2, 3, 4), (2, 3, 5)
    picture_rate = (FPS.numerator, FPS.denominator)
    byte_order = b"II" if order == "<" else b"MM"
    descriptor = {
        "OMFI:MDFL:IsOMFI": b"\x01", "OMFI:MDFL:Length": 8, "OMFI:MDFL:SampleRate": picture_rate,
        "OMFI:DIDD:StoredWidth": 320, "OMFI:DIDD:StoredHeight": 180,
        "OMFI:DIDD:FrameLayout": struct.pack(order + "H", layout),
        "OMFI:CDCI:ComponentWidth": 8, "OMFI:CDCI:HorizontalSubsampling": 2,
    }
    if uncompressed:
        media_class = "IDAT"
        descriptor.update({"OMFI:DIDD:Compression": "AUNC", "OMFI:CDCI:BlackReferenceLevel": 16,
                           "OMFI:CDCI:WhiteReferenceLevel": 235, "OMFI:CDCI:ColorRange": 225})
        # Studio-range BT.601 red and blue, each frame followed by AUNC's default client fill.
        red = bytes((90, 81, 240, 81)) * (320 * 180 // 2) + bytes.fromhex("ffffffd9")
        blue = bytes((240, 41, 110, 41)) * (320 * 180 // 2) + bytes.fromhex("ffffffd9")
        pixels = red * 4 + blue * 4
        image_data = {"OMFI:IDAT:ImageData": pixels[:-1] if truncated else pixels}
    else:
        media_class = "JPEG"
        descriptor["OMFI:DIDD:Compression"] = "JPEG"
        frames = jpeg_frames(folder)
        offsets = [0]
        for frame in frames:
            offsets.append(offsets[-1] + len(frame))
        if corrupt_index:
            offsets[2] = offsets[1]
        if not terminal_offset:
            offsets.pop()
        offset_format = "I" if index_width == 32 else "Q"
        index = struct.pack(order + "H" + offset_format * len(offsets), len(offsets), *offsets)
        image_data = {"OMFI:IDAT:ImageData": b"".join(frames), "OMFI:JPEG:FrameIndex": index}

    def slot(number, rate, segment, track, name, origin=0):
        obj(number, "MSLT", **{"OMFI:MSLT:TrackDesc": number + 1, "OMFI:MSLT:EditRate": rate,
                              "OMFI:MSLT:Segment": segment})
        obj(number + 1, "TRKD", **{"OMFI:TRKD:TrackID": track, "OMFI:TRKD:TrackName": name,
                                  "OMFI:TRKD:Origin": origin})

    def component(number, component_class, length, kind, **properties):
        return obj(number, component_class, **{"OMFI:CPNT:Length": length, "OMFI:CPNT:DataKind": kind, **properties})

    def reference(number, length, kind, uid, track, start):
        return component(number, "SCLP", length, kind, **{"OMFI:SCLP:SourceID": uid,
                                                         "OMFI:SCLP:SourceTrackID": track,
                                                         "OMFI:SCLP:StartTime": start})

    obj(1, "HEAD", **{"OMFI:HEAD:ByteOrder": byte_order,
                      "OMFI:HEAD:Version": bytes((2, 0)), "OMFI:HEAD:Mobs": (2, 3, 4),
                      "OMFI:HEAD:PrimaryMobs": 2, "OMFI:HEAD:MediaData": 5 if sidecar else (5, 6)})
    obj(2, "CMOB", **{"OMFI:MOBJ:MobID": (1, 3, 4), "OMFI:MOBJ:Name": "Embedded OMF JPEG",
                      "OMFI:MOBJ:Slots": (10, 20)})
    obj(3, "SMOB", **{"OMFI:MOBJ:MobID": audio_file, "OMFI:MOBJ:Name": "Sync audio",
                      "OMFI:MOBJ:Slots": 13, "OMFI:SMOB:MediaDescription": 16})
    obj(4, "SMOB", **{"OMFI:MOBJ:MobID": picture_file, "OMFI:MOBJ:Name": "JPEG picture",
                      "OMFI:MOBJ:Slots": 30, "OMFI:SMOB:MediaDescription": 33})
    obj(5, "WAVE", **{"OMFI:MDAT:MobID": audio_file, "OMFI:WAVE:AudioData": audio.read_bytes()})
    if not sidecar:
        obj(6, media_class, **{"OMFI:MDAT:MobID": picture_file, **image_data})
    sound = obj(7, "DDEF", **{"OMFI:DDEF:DataKindID": "omfi:data:Sound"})
    picture = obj(8, "DDEF", **{"OMFI:DDEF:DataKindID": "omfi:data:Picture"})
    slot(10, (RATE, 1), 12, 1, "Sync", origin=int(FRAME * RATE))
    reference(12, SAMPLES, sound, audio_file, 1, 0)
    slot(13, (RATE, 1), 15, 1, "Source audio")
    component(15, "SCLP", SAMPLES, sound)
    obj(16, "WAVD", **{"OMFI:MDFL:IsOMFI": b"\x01"})

    slot(20, picture_rate, 22, 2, "Picture", origin=1)
    component(22, "SEQU", 7, picture, **{"OMFI:SEQU:Components": (23, 24, 25, 26)})
    component(23, "FILL", 2, picture)
    reference(24, 2, picture, picture_file, 2, 3)
    component(25, "FILL", 1, picture)
    reference(26, 2, picture, picture_file, 2, 0)
    slot(30, picture_rate, 32, 2, "Source picture", origin=1)
    component(32, "SCLP", 8, picture)
    if sidecar:
        media_path = folder / "图片源素材.omf"
        media = BentoFixture(order)
        media.properties.update(fixture.properties)
        media.objects.update({number: fixture.objects[number] for number in (8, 30, 31, 32)})
        media_uid = (4, 5, 6) if mismatched_uid else picture_file
        media.obj(1, "HEAD", **{"OMFI:HEAD:ByteOrder": byte_order, "OMFI:HEAD:Version": bytes((2, 0)),
                               "OMFI:HEAD:Mobs": 4, "OMFI:HEAD:MediaData": 6})
        media.obj(4, "SMOB", **{"OMFI:MOBJ:MobID": media_uid, "OMFI:MOBJ:Name": "JPEG picture",
                               "OMFI:MOBJ:Slots": 30, "OMFI:SMOB:MediaDescription": 33})
        media.obj(6, media_class, **{"OMFI:MDAT:MobID": media_uid, **image_data})
        media.obj(33, "CDCI", **descriptor)
        media_path.write_bytes(typed_bento(media, index_width))
        descriptor["OMFI:MDES:Locator"] = 37
        obj(37, "NETL", **{"OMFI:NETL:URLString": media_path.as_uri()})
    obj(33, "CDCI", **descriptor)
    project = folder / f"embedded-{media_class.lower()}.omf"
    project.write_bytes(typed_bento(fixture, index_width))
    audio.unlink()
    return project


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg tools required")
class EmbeddedOMFPictureTest(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory(prefix="sessionconvert-omf-jpeg-test-")
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()

    def cli(self, *args, codes=(0,)):
        result = subprocess.run([sys.executable, "-m", "sessionconvert", *map(str, args)],
                                capture_output=True, text=True, timeout=45)
        self.assertIn(result.returncode, codes, result.stdout + result.stderr)
        return json.loads(result.stdout)

    def report(self, folder):
        return json.loads((folder / "Conversion_Report.json").read_text(encoding="utf-8"))

    def test_embedded_picture_is_sample_aligned_and_stays_portable_in_both_modes(self):
        for order, width, sidecar, terminal_offset, uncompressed in (
            ("<", 32, False, True, False), (">", 64, False, False, False), ("<", 32, True, True, False),
            (">", 32, False, True, True),
        ):
            with self.subTest(order=order, width=width, sidecar=sidecar, uncompressed=uncompressed):
                case = self.root / f"Case {width} sidecar {sidecar} raw {uncompressed}"
                inputs = case / "Inputs"
                inputs.mkdir(parents=True)
                project = make_embedded_omf(inputs, order, width, sidecar=sidecar, terminal_offset=terminal_offset,
                                            uncompressed=uncompressed)
                self.assertEqual(set(inputs.iterdir()), {project, inputs / "图片源素材.omf"} if sidecar else {project})
                timeline = self.cli("inspect", project)["timeline"]
                self.assertEqual(timeline["unresolved"], [])
                self.assertEqual((Time(timeline["start"]), Time(timeline["frame_rate"])), (-FRAME, FPS))
                shots = timeline["shots"]
                self.assertEqual([(Time(shot["start"]), Time(shot["offset"]), Time(shot["length"])) for shot in shots],
                                 [(FRAME, 4 * FRAME, 2 * FRAME), (4 * FRAME, FRAME, 2 * FRAME)])
                self.assertTrue(all(shot["embedded"] and shot["path"] is None for shot in shots), shots)

                result = self.cli("convert", project, "--export", "stems,als", "--output", case / "Exports",
                                  "--bit-depth", 16, "--video-format", "mov-prores-proxy", codes=(3,))
                stems, ableton = (Path(result["exports"][mode]["directory"]) for mode in ("stems", "als"))
                stem_report, als_report = map(self.report, (stems, ableton))
                self.assertEqual(stem_report["video_sync"], "OMF picture track")
                self.assertEqual(stem_report["extracted_picture_sources"], 1)
                self.assertEqual(Time(stem_report["video_minus_audio_duration"]), 0)
                stem_video, als_video = (report["outputs"]["video"] for report in (stem_report, als_report))
                self.assertEqual((stem_video["frames"], Time(stem_video["frame_rate"])), (FRAME_COUNT, FPS))
                self.assertTrue(als_report["reference_video_in_arrangement"])
                self.assertEqual((stems / stem_video["path"]).read_bytes(), (ableton / als_video["path"]).read_bytes())

                stems = stems.rename(case / "Moved Stems")
                ableton = ableton.rename(case / "Moved Ableton")
                shutil.rmtree(inputs)
                self.assertEqual(frame_colors(stems / stem_video["path"]), "KKBBKRRKK")
                stem, = stem_report["outputs"]["stems"]
                with wave.open(str(stems / stem["path"]), "rb") as wav:
                    self.assertEqual((wav.getnframes(), wav.getframerate(), wav.getsampwidth()), (SAMPLES, RATE, 2))
                    samples = struct.iter_unpack("<h", wav.readframes(SAMPLES))
                    self.assertEqual({sample: value for sample, value in enumerate(samples) if value[0]}, IMPULSES)
                als = ableton / als_report["outputs"]["als"]["path"]
                _, video_track = read_xml(als).findall("LiveSet/Tracks/AudioTrack")
                clip, = video_track.find(ARRANGEMENT)
                self.assertEqual(field(clip, "SampleRef/FileRef/RelativePath"), als_video["path"])
                self.assertEqual(field(clip, "CurrentStart"), "0")
                checks = self.cli("verify", stems, ableton, als)
                self.assertEqual([check["status"] for check in checks], ["pass", "pass", "pass"])

    def test_truncated_uncompressed_picture_fails_before_export(self):
        project = make_embedded_omf(self.root, uncompressed=True, truncated=True)
        result = self.cli("convert", project, "--output", self.root / "Exports", codes=(2,))
        issue = next(item for item in result["unresolved"] if item["kind"] == "video")
        self.assertEqual(issue["status"], "invalid")
        self.assertIn("byte count", issue["error"])

    def test_non_increasing_jpeg_index_reports_invalid_picture(self):
        project = make_embedded_omf(self.root, corrupt_index=True)
        timeline = self.cli("validate", project, codes=(2,))["timeline"]
        issue = next(item for item in timeline["unresolved"] if item["kind"] == "video")
        self.assertEqual(issue["status"], "invalid")
        self.assertIn("index", issue["error"].lower())
        output = self.root / "Exports"
        result = self.cli("convert", project, "--output", output, codes=(2,))
        self.assertIn(issue, result["unresolved"])
        result = self.cli("convert", project, "--audio-only", "--output", output, codes=(3,))
        stems = Path(result["exports"]["stems"]["directory"])
        report = self.report(stems)
        self.assertIn(issue, report["source_picture_issues"])
        self.assertIsNone(report["outputs"]["video"])
        self.assertEqual(report["audio_frames"], SAMPLES)

    def test_interlaced_layout_can_use_a_user_reference(self):
        project = make_embedded_omf(self.root, layout=1)
        timeline = self.cli("validate", project, codes=(2,))["timeline"]
        issue = next(item for item in timeline["unresolved"] if item["kind"] == "video")
        self.assertEqual(issue["status"], "unsupported")
        self.assertRegex(issue["error"].lower(), "progressive|interlac|layout|full-frame")
        reference = self.root / "replacement.mov"
        ffmpeg("-f", "lavfi", "-i", f"color=red:s=320x180:r={FPS}", "-frames:v", FRAME_COUNT,
               "-c:v", "prores_ks", "-profile:v", "proxy", "-pix_fmt", "yuv422p10le", reference)
        result = self.cli("convert", project, "--output", self.root / "Exports", "--video", reference,
                          "--video-offset", 0, "--video-format", "mov-prores-proxy", codes=(0, 3))
        stems = Path(result["exports"]["stems"]["directory"])
        report = self.report(stems)
        self.assertIn(issue, report["source_picture_issues"])
        self.assertEqual(report["video_sync"], "manual frame offset")
        self.assertEqual(frame_colors(stems / report["outputs"]["video"]["path"]), "R" * FRAME_COUNT)

    def test_sidecar_with_unrelated_mob_uid_is_rejected(self):
        project = make_embedded_omf(self.root, sidecar=True, mismatched_uid=True)
        timeline = self.cli("validate", project, codes=(2,))["timeline"]
        issue = next(item for item in timeline["unresolved"] if item["kind"] == "video")
        self.assertIn(issue["status"], ("missing", "invalid"))
        self.assertTrue(issue["error"])
        result = self.cli("convert", project, "--output", self.root / "Exports", codes=(2,))
        self.assertIn(issue, result["unresolved"])
