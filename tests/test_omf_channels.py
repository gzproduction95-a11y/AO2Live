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
from tests.fixtures import BentoFixture, RATE, write_pcm


def make_source(folder, mapping):
    media = folder / "Shared stereo.wav"
    write_pcm(media, 1000, 2, {200: (9000, 0), 360: (0, -13000)})
    fixture = BentoFixture("<")
    obj = fixture.obj
    uid = (3, 7, 19)
    obj(1, "HEAD", **{"OMFI:HEAD:ByteOrder": b"II", "OMFI:HEAD:Version": b"\x02\x00",
                      "OMFI:HEAD:Mobs": (2, 3), "OMFI:HEAD:PrimaryMobs": 2, "OMFI:HEAD:MediaData": 4})
    obj(2, "CMOB", **{"OMFI:MOBJ:MobID": (1, 3, 4), "OMFI:MOBJ:Name": "Interleaved",
                      "OMFI:MOBJ:Slots": (10, 20)})
    obj(3, "SMOB", **{"OMFI:MOBJ:MobID": uid, "OMFI:MOBJ:Name": "Shared stereo",
                      "OMFI:MOBJ:Slots": (40, 30), "OMFI:SMOB:MediaDescription": 5})
    obj(4, "WAVE", **{"OMFI:MDAT:MobID": uid, "OMFI:WAVE:AudioData": media.read_bytes()})
    obj(5, "WAVD", **{"OMFI:MDFL:IsOMFI": 1, "OMFI:MDFL:Length": 1000})
    sound = obj(6, "DDEF", **{"OMFI:DDEF:DataKindID": "omfi:data:Sound"})
    for index, ((track, physical), name) in enumerate(zip(mapping, ("Left", "Right"))):
        number = (index + 1) * 10
        obj(number, "MSLT", **{"OMFI:MSLT:TrackDesc": number + 1, "OMFI:MSLT:EditRate": (RATE, 1),
                               "OMFI:MSLT:Segment": number + 2})
        obj(number + 1, "TRKD", **{"OMFI:TRKD:TrackID": index + 1, "OMFI:TRKD:TrackName": name})
        obj(number + 2, "SCLP", **{"OMFI:CPNT:Length": 500, "OMFI:CPNT:DataKind": sound,
                                  "OMFI:SCLP:SourceID": uid, "OMFI:SCLP:SourceTrackID": track,
                                  "OMFI:SCLP:StartTime": 100})
        obj(number + 20, "MSLT", **{"OMFI:MSLT:TrackDesc": number + 21, "OMFI:MSLT:EditRate": (RATE, 1),
                                    "OMFI:MSLT:Segment": number + 22})
        props = {"OMFI:TRKD:TrackID": track}
        if physical is not None:
            props["OMFI:TRKD:PhysicalTrack"] = physical
        obj(number + 21, "TRKD", **props)
        obj(number + 22, "SCLP", **{"OMFI:CPNT:Length": 1000, "OMFI:CPNT:DataKind": sound})
    project = folder / "Interleaved.omf"
    project.write_bytes(fixture.bytes())
    media.unlink()
    return project


def make_wrapped_sidecars(folder, *, audition_wav=False):
    composition = BentoFixture("<")
    obj = composition.obj
    identification = {"OMFI:HEAD:IdentificationList": 4} if audition_wav else {}
    obj(1, "HEAD", **{"OMFI:HEAD:ByteOrder": b"II", "OMFI:HEAD:Version": b"\x02\x00", **identification,
                      "OMFI:HEAD:Mobs": (2, 10, 20), "OMFI:HEAD:PrimaryMobs": 2})
    if audition_wav:
        obj(4, "IDNT", **{"OMFI:IDNT:ProductName": "Adobe Audition OMFsession OMF Converter"})
    obj(2, "CMOB", **{"OMFI:MOBJ:MobID": (2, 7, 1), "OMFI:MOBJ:Name": "Wrapped Media",
                      "OMFI:MOBJ:Slots": (13, 23)})
    sound = obj(3, "DDEF", **{"OMFI:DDEF:DataKindID": "omfi:data:Sound"})
    for index, (name, sample) in enumerate((("对白", 10000), ("Foley", -11000)), 1):
        first = index * 10
        uid = (2, 7, first)
        path = folder / f"{name}.wav"
        write_pcm(path, 500, 1, {100 * index: (sample,)})
        wave_data = path.read_bytes()
        if not audition_wav:
            media = BentoFixture(">")
            media.obj(1, "HEAD", **{"OMFI:HEAD:ByteOrder": b"MM", "OMFI:HEAD:Version": b"\x02\x00",
                                   "OMFI:HEAD:MediaData": 3})
            # Identical numeric media object IDs in distinct files.
            media.obj(3, "WAVE", **{"OMFI:MDAT:MobID": uid, "OMFI:WAVE:AudioData": wave_data})
            path.write_bytes(media.bytes())
        obj(first, "SMOB", **{"OMFI:MOBJ:MobID": uid, "OMFI:MOBJ:Name": name, "OMFI:MOBJ:Slots": first + 1,
                             "OMFI:SMOB:MediaDescription": first + 6})
        obj(first + 1, "MSLT", **{"OMFI:MSLT:TrackDesc": first + 4, "OMFI:MSLT:EditRate": (RATE, 1),
                                 "OMFI:MSLT:Segment": first + 2})
        obj(first + 2, "SCLP", **{"OMFI:CPNT:Length": 500, "OMFI:CPNT:DataKind": sound})
        obj(first + 3, "MSLT", **{"OMFI:MSLT:TrackDesc": first + 4, "OMFI:MSLT:EditRate": (RATE, 1),
                                 "OMFI:MSLT:Segment": first + 5})
        obj(first + 4, "TRKD", **{"OMFI:TRKD:TrackID": index, "OMFI:TRKD:TrackName": name})
        obj(first + 5, "SCLP", **{"OMFI:CPNT:Length": 400, "OMFI:CPNT:DataKind": sound,
                                 "OMFI:SCLP:SourceID": uid, "OMFI:SCLP:SourceTrackID": index,
                                 "OMFI:SCLP:StartTime": 50})
        obj(first + 6, "WAVD", **{"OMFI:MDFL:IsOMFI": 1, "OMFI:MDES:Locator": first + 7,
                                "OMFI:MDFL:Length": 500, "OMFI:MDFL:SampleRate": (RATE, 1),
                                "OMFI:WAVD:Summary": wave_data[:44]})
        locator = f"Z:/Session/{path.name}" if audition_wav else path.name
        obj(first + 7, "UNXL", **{"OMFI:UNXL:PathName": locator})
    project = folder / "Wrapped.omf"
    project.write_bytes(composition.bytes())
    return project


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg tools required")
class OMFChannelTest(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()

    def cli(self, *args, status=0):
        result = subprocess.run([sys.executable, "-m", "sessionconvert", *map(str, args)],
                                capture_output=True, text=True, timeout=45)
        self.assertEqual(result.returncode, status, result.stdout + result.stderr)
        return json.loads(result.stdout)

    def mono_samples(self, path, count):
        with wave.open(str(path), "rb") as wav:
            self.assertEqual((wav.getnchannels(), wav.getframerate(), wav.getnframes(), wav.getsampwidth()),
                             (1, RATE, count, 2))
            return {i: value for i, (value,) in enumerate(struct.iter_unpack("<h", wav.readframes(count))) if value}

    def test_interleaved_media_uses_physical_numbers_instead_of_slot_order(self):
        for variant, mapping in (("physical", ((99, 1), (10, 2))), ("sequential", ((1, None), (2, None)))):
            with self.subTest(variant=variant):
                case = self.root / variant
                case.mkdir()
                project = make_source(case, mapping)
                result = self.cli("convert", project, "--output", case / "Exports", "--export", "stems,als",
                                  "--bit-depth", "16", status=3)
                stems, ableton = (Path(result["exports"][mode]["directory"]) for mode in ("stems", "als"))
                stems, ableton = stems.rename(case / "Moved stems"), ableton.rename(case / "Moved Ableton")
                project.unlink()
                report = json.loads((stems / "Conversion_Report.json").read_text())
                rendered = [self.mono_samples(stems / row["path"], 500) for row in report["outputs"]["stems"]]
                self.assertEqual(rendered, [{100: 9000}, {260: -13000}])
                als, = ableton.glob("*.als")
                tracks = read_xml(als).findall("LiveSet/Tracks/AudioTrack")
                references = [field(track.find(ARRANGEMENT).find("AudioClip"), "SampleRef/FileRef/RelativePath")
                              for track in tracks]
                collected = [self.mono_samples(ableton / path, 1000) for path in references]
                self.assertEqual(collected, [{200: 9000}, {360: -13000}])
                self.assertEqual([row["status"] for row in self.cli("verify", stems, ableton)], ["pass", "pass"])

    def test_invalid_interleaved_mapping_is_rejected(self):
        for index, mapping in enumerate((((99, 1), (10, None)), ((99, 1), (10, 1)))):
            folder = self.root / str(index)
            folder.mkdir()
            project = make_source(folder, mapping)
            error = self.cli("convert", project, "--output", folder / "Exports", status=2)
            self.assertIn("channel mapping", error["error"])

        out_of_range = self.root / "Out of range"
        out_of_range.mkdir()
        project = make_source(out_of_range, ((99, 1), (10, 3)))
        result = self.cli("validate", project, status=2)
        issue, = result["timeline"]["unresolved"]
        self.assertEqual(issue["status"], "invalid")
        self.assertIn("channel 3 is absent", issue["error"].lower())

    def test_omf_audio_sidecars_are_bound_by_mob_id_and_container(self):
        inputs = self.root / "Input media"
        inputs.mkdir()
        project = make_wrapped_sidecars(inputs)
        result = self.cli("convert", project, "--output", self.root / "Exports", "--export", "stems,als",
                          "--bit-depth", "16", status=3)
        stems, ableton = (Path(result["exports"][mode]["directory"]) for mode in ("stems", "als"))
        stems, ableton = stems.rename(self.root / "Moved stems"), ableton.rename(self.root / "Moved Ableton")
        # A locator alone cannot substitute another OMF file with a different media ID.
        shutil.copyfile(inputs / "Foley.wav", inputs / "对白.wav")
        rejected = self.cli("validate", project, status=2)
        self.assertIn("matching audio source", rejected["error"])
        shutil.rmtree(inputs)
        report = json.loads((stems / "Conversion_Report.json").read_text())
        self.assertEqual([self.mono_samples(stems / row["path"], 400) for row in report["outputs"]["stems"]],
                         [{50: 10000}, {150: -11000}])
        als, = ableton.glob("*.als")
        tracks = read_xml(als).findall("LiveSet/Tracks/AudioTrack")
        imported = [field(track.find(ARRANGEMENT).find("AudioClip"), "SampleRef/FileRef/RelativePath")
                    for track in tracks]
        self.assertEqual([self.mono_samples(ableton / path, 500) for path in imported],
                         [{100: 10000}, {200: -11000}])
        self.assertEqual([row["status"] for row in self.cli("verify", stems, ableton)], ["pass", "pass"])

    def test_audition_raw_linked_wav_is_accepted_even_with_the_container_flag(self):
        inputs = self.root / "Input media"
        inputs.mkdir()
        project = make_wrapped_sidecars(inputs, audition_wav=True)
        result = self.cli("convert", project, "--output", self.root / "Exports", "--export", "stems,als",
                          "--bit-depth", "16", status=3)
        stems = Path(result["exports"]["stems"]["directory"])
        report = json.loads((stems / "Conversion_Report.json").read_text())
        self.assertEqual([self.mono_samples(stems / row["path"], 400) for row in report["outputs"]["stems"]],
                         [{50: 10000}, {150: -11000}])

        write_pcm(inputs / "Foley.wav", 550, 1, {})
        inspected = self.cli("relink", project, status=2)
        issue, = inspected["unresolved"]
        self.assertEqual((issue["status"], issue["expected"]["sample_frames"]), ("mismatched", 500))
