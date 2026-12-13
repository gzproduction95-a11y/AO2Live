import io
from fractions import Fraction
from pathlib import Path
import struct
from tempfile import TemporaryDirectory
import unittest
import wave

from sessionconvert._omaaudio.omf_import import AUDITION_WRITER, ImportFailure, Reader
from tests.fixtures import BentoFixture, RATE


class EffectFixture(BentoFixture):
    """A mono OMF edit with a track mixer, an animated clip and a crossfade."""

    def __init__(self, order):
        super().__init__(order)
        self.next_object = 1000

    def object(self, kind, **properties):
        object_id = self.next_object
        self.next_object += 1
        return self.obj(object_id, kind, **properties)

    def rational(self, num, den):
        return struct.pack(self.order + "ii", num, den)

    def constant(self, value):
        return self.object("CVAL", **{"OMFI:CVAL:Value": self.rational(*value)})

    def varying(self, controls, interpolation):
        points = tuple(self.object("CTLP", **{
            "OMFI:CTLP:Time": self.rational(*time),
            "OMFI:CTLP:Value": self.rational(*value),
        }) for time, value in controls)
        return self.object("VVAL", **{
            "OMFI:VVAL:Interpolation": struct.pack(self.order + "H", interpolation),
            "OMFI:VVAL:PointList": points,
        })

    def effect(self, kind, length, name, args):
        definition = self.object("EDEF", **{"OMFI:EDEF:EffectID": "omfi:effect:" + name})
        slots = tuple(self.object("ESLT", **{
            "OMFI:ESLT:ArgID": struct.pack(self.order + "i", number),
            "OMFI:ESLT:ArgValue": value,
        }) for number, value in args)
        return self.object("EFFE", **{
            "OMFI:CPNT:Length": length, "OMFI:CPNT:DataKind": kind,
            "OMFI:EFFE:EffectKind": definition, "OMFI:EFFE:EffectSlots": slots,
        })

    def audition_scope(self, clip, mono, scope_slot):
        properties = {"OMFI:CPNT:DataKind": mono, "OMFI:CPNT:Length": 4800}
        reference = self.object("SREF", **properties, **{
            "OMFI:SREF:RelativeScope": 0, "OMFI:SREF:RelativeSlot": scope_slot,
        })
        pan = self.effect(mono, 4800, "MonoAudioPan", [
            (-1, reference), (1, self.constant((3, 4))), (2, self.varying([((1, 1), (3, 4))], 2)),
        ])
        gain = self.effect(mono, 4800, "MonoAudioGain", [(-1, reference), (-1, pan), (1, self.constant((1, 2)))])
        return self.object("NEST", **properties, **{"OMFI:NEST:Slots": (clip, gain)})

    def build(self, pan=(3, 4), interpolation=2, dissolve=(1, 1), audition=False, scope_slot=1, toolkit_pan=False):
        mono = self.object("DDEF", **{"OMFI:DDEF:DataKindID": "omfi:data:Sound"})
        uid = (2, 3, 4)
        if audition:
            # A raw 24-bit AIFF payload has an odd byte count and remains big-endian.
            extended_rate = struct.pack(">HQ", 16383 + 15, RATE << (63 - 15))
            summary = b"FORM" + bytes(4) + b"AIFFCOMM" + struct.pack(">IHIH", 18, 1, 6001, 24) + extended_rate
            media = self.object("AIFC", **{"OMFI:MDAT:MobID": uid, "OMFI:AIFC:AudioData": b"\x10\0\0" * 6001})
            source_descriptor = self.object("AIFD", **{"OMFI:MDFL:IsOMFI": 0, "OMFI:AIFD:Summary": summary})
        else:
            wav = io.BytesIO()
            with wave.open(wav, "wb") as audio:
                audio.setparams((1, 2, RATE, 0, "NONE", "not compressed"))
                audio.writeframes(struct.pack("<h", 4096) * 6000)
            media = self.object("WAVE", **{"OMFI:MDAT:MobID": uid, "OMFI:WAVE:AudioData": wav.getvalue()})
            source_descriptor = self.object("WAVD", **{"OMFI:MDFL:IsOMFI": 1})
        track_descriptor = self.object("TRKD", **{"OMFI:TRKD:TrackID": 1, "OMFI:TRKD:TrackName": "Dialog"})
        underlying_source = self.object("SCLP", **{
            "OMFI:CPNT:Length": 6000, "OMFI:CPNT:DataKind": mono,
        })
        source_slot = self.object("MSLT", **{
            "OMFI:MSLT:TrackDesc": track_descriptor, "OMFI:MSLT:EditRate": (RATE, 1),
            "OMFI:MSLT:Segment": underlying_source,
        })
        source_mob = self.object("SMOB", **{
            "OMFI:MOBJ:MobID": uid, "OMFI:MOBJ:Slots": source_slot,
            "OMFI:SMOB:MediaDescription": source_descriptor,
        })
        clip_properties = {
            "OMFI:CPNT:Length": 4800, "OMFI:CPNT:DataKind": mono,
            "OMFI:SCLP:SourceID": uid, "OMFI:SCLP:SourceTrackID": 1,
        }
        first = self.object("SCLP", **clip_properties)
        if audition:
            root = self.audition_scope(first, mono, scope_slot)
        else:
            root = self.crossfade_mixer(first, clip_properties, mono, pan, interpolation, dissolve, toolkit_pan)
        slot = self.object("MSLT", **{
            "OMFI:MSLT:TrackDesc": track_descriptor, "OMFI:MSLT:EditRate": (RATE, 1),
            "OMFI:MSLT:Segment": root,
        })
        composition = self.object("CMOB", **{
            "OMFI:MOBJ:MobID": (1, 3, 4), "OMFI:MOBJ:Name": "Effects", "OMFI:MOBJ:Slots": slot,
        })
        props = {
            "OMFI:HEAD:ByteOrder": b"II" if self.order == "<" else b"MM",
            "OMFI:HEAD:Mobs": (composition, source_mob),
            "OMFI:HEAD:PrimaryMobs": composition,
            "OMFI:HEAD:MediaData": media,
            "OMFI:HEAD:Version": b"\x02\x00",
        }
        if audition:
            props["OMFI:HEAD:IdentificationList"] = self.object("IDNT", **{"OMFI:IDNT:ProductName": AUDITION_WRITER})
        self.obj(1, "HEAD", **props)
        return self.bytes()

    def crossfade_mixer(self, first, clip_properties, mono, pan, interpolation, dissolve, toolkit_pan):
        stereo = self.object("DDEF", **{"OMFI:DDEF:DataKindID": "omfi:data:StereoSound"})
        second = self.object("SCLP", **clip_properties)
        envelope = self.varying([((1, 4), (1, 1)), ((3, 4), (1, 2))], interpolation)
        first = self.effect(mono, 4800, "MonoAudioGain", [(-1, first), (1, envelope)])
        level = self.varying([((0, 1), (0, 1)), ((1, 1), dissolve)], 2)
        effect = self.effect(mono, 2400, "SimpleMonoAudioDissolve", [(-3, level)])
        transition = self.object("TRAN", **{"OMFI:CPNT:Length": 2400, "OMFI:TRAN:Effect": effect})
        sequence = self.object("SEQU", **{
            "OMFI:CPNT:Length": 7200, "OMFI:CPNT:DataKind": mono if pan is not None else stereo,
            "OMFI:SEQU:Components": (first, transition, second),
        })
        if pan is None:
            return sequence
        gain = self.effect(mono, 7200, "MonoAudioGain", [(-1, sequence), (1, self.constant((1, 4)))])
        control = self.varying(pan, 2) if isinstance(pan, list) else self.constant(pan)
        return self.effect(mono if toolkit_pan else stereo, 7200, "MonoAudioPan", [(-1, gain), (1, control)])


class OmfEffectsTests(unittest.TestCase):
    def read_fixture(self, order="<", **kwargs):
        with TemporaryDirectory() as scratch:
            directory = Path(scratch)
            path = directory / "effects.omf"
            path.write_bytes(EffectFixture(order).build(**kwargs))
            return Reader(path, directory, None).read()

    def test_extracts_mixer_separately_from_clip_envelope_and_dissolve(self):
        for order in ("<", ">"):
            with self.subTest(order=order):
                manifest = self.read_fixture(order)
                self.assertEqual(manifest["warnings"], [])
                self.assertEqual(manifest["end"], Fraction(3, 20))
                (track,) = manifest["tracks"]
                self.assertEqual(track["pan"], 0.5)
                self.assertEqual(track["volume"], 0.25)
                first, second = track["clips"]
                self.assertEqual(first["gain"], 1.0)
                self.assertEqual(first["envelope"], [
                    (Fraction(0), 1.0), (Fraction(1, 40), 1.0),
                    (Fraction(3, 40), 0.5), (Fraction(1, 10), 0.5),
                ])
                self.assertEqual(first["fade_out"], Fraction(1, 20))
                self.assertEqual(second["fade_in"], Fraction(1, 20))
                self.assertEqual(second["time"], Fraction(1, 20))

    def test_rejects_unmapped_stereo_and_nonstandard_effects(self):
        cases = [
            ({"pan": None}, "Native OMF stereo tracks"),
            ({"pan": (5, 4)}, "control is out of range"),
            ({"interpolation": 4}, "Unsupported OMF effect interpolation"),
            ({"dissolve": (3, 4)}, "non-standard OMF dissolve"),
        ]
        for settings, error in cases:
            with self.subTest(settings=settings), self.assertRaisesRegex(ImportFailure, error):
                self.read_fixture(**settings)

    def test_stepped_clip_gain_holds_until_next_point(self):
        manifest = self.read_fixture(interpolation=1)
        track, = manifest["tracks"]
        self.assertEqual(track["clips"][0]["envelope"], [
            (0, 1.0), (Fraction(1, 40), 1.0), (Fraction(3, 40), 1.0),
            (Fraction(3, 40), 0.5), (Fraction(1, 10), 0.5),
        ])
        self.assertEqual(manifest["warnings"], [])

    def test_linear_track_pan_preserves_internal_points_and_clips_outside_knots(self):
        controls = [((-1, 2), (0, 1)), ((1, 2), (1, 2)), ((3, 2), (1, 1))]
        for order, toolkit_pan in (("<", True), (">", False)):
            with self.subTest(order=order, toolkit_pan=toolkit_pan):
                manifest = self.read_fixture(order, pan=controls, toolkit_pan=toolkit_pan)
                track, = manifest["tracks"]
                self.assertEqual(track["pan"], -0.5)
                self.assertEqual(track["pan_envelope"], [(0, -0.5), (Fraction(3, 40), 0.0), (Fraction(3, 20), 0.5)])
                self.assertEqual(track["volume"], 0.25)
                self.assertEqual(len(track["clips"]), 2)
                self.assertEqual(manifest["warnings"], [])

    def test_recovers_audition_nested_pan_and_raw_embedded_aiff(self):
        with TemporaryDirectory() as scratch:
            folder = Path(scratch)
            path = folder / "audition.omf"
            path.write_bytes(EffectFixture("<").build(audition=True))
            manifest = Reader(path, folder, None).read()
            (track,) = manifest["tracks"]
            self.assertEqual(track["pan"], 0.5)
            (clip,) = track["clips"]
            self.assertEqual((clip["gain"], clip["duration"]), (0.5, Fraction(1, 10)))
            audio = Path(manifest["sources"][0]["path"]).read_bytes()
            self.assertEqual(audio[8:12], b"AIFF")
            self.assertEqual(struct.unpack_from(">I", audio, 4)[0], len(audio) - 8)
            self.assertEqual(audio[54:], b"\x10\0\0" * 6001 + b"\0")

    def test_rejects_audition_gain_from_unverified_scope_slot(self):
        with self.assertRaisesRegex(ImportFailure, "preceding source slot"):
            self.read_fixture(audition=True, scope_slot=2)
