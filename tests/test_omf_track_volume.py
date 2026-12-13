from fractions import Fraction
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from sessionconvert._omaaudio.omf_import import Reader
from tests.test_omf_effects import EffectFixture


class TrackVolumeFixture(EffectFixture):
    def __init__(self, order, track_interpolation):
        super().__init__(order)
        self.track_interpolation = track_interpolation
        self.track_segment = None

    def object(self, kind, **properties):
        if kind == "MSLT" and self.track_segment is not None and properties.get("OMFI:MSLT:Segment") == self.track_segment:
            # Give the composition track an origin independent of the source track.
            properties["OMFI:MSLT:TrackDesc"] = self.object(
                "TRKD", **{"OMFI:TRKD:TrackID": 1, "OMFI:TRKD:TrackName": "Dialog", "OMFI:TRKD:Origin": 2400}
            )
        return super().object(kind, **properties)

    def crossfade_mixer(self, first, clip_properties, mono, pan, interpolation, dissolve, toolkit_pan):
        stereo = self.object("DDEF", **{"OMFI:DDEF:DataKindID": "omfi:data:StereoSound"})
        clip_envelope = self.varying([((0, 1), (1, 1)), ((1, 1), (1, 4))], 2)
        first = self.effect(mono, 4800, "MonoAudioGain", [(-1, first), (1, clip_envelope)])
        gap = self.object("FILL", **{"OMFI:CPNT:Length": 1200, "OMFI:CPNT:DataKind": mono})
        second = self.object("SCLP", **clip_properties)
        sequence = self.object("SEQU", **{
            "OMFI:CPNT:Length": 10800, "OMFI:CPNT:DataKind": mono,
            "OMFI:SEQU:Components": (first, gap, second),
        })
        track_envelope = self.varying([((1, 8), (1, 2)), ((1, 2), (3, 4)), ((7, 8), (1, 8))],
                                      self.track_interpolation)
        gain = self.effect(mono, 10800, "MonoAudioGain", [(-1, sequence), (1, track_envelope)])
        self.track_segment = self.effect(mono if toolkit_pan else stereo, 10800, "MonoAudioPan",
                                         [(-1, gain), (1, self.constant(pan))])
        return self.track_segment


class OmfTrackVolumeTest(unittest.TestCase):
    def read_fixture(self, order="<", interpolation=2):
        with TemporaryDirectory() as scratch:
            directory = Path(scratch)
            source = directory / "track-volume.omf"
            source.write_bytes(TrackVolumeFixture(order, interpolation).build())
            return Reader(source, directory, None).read()

    def test_absolute_track_gain_curve_stays_separate_from_clip_gain(self):
        for order in ("<", ">"):
            with self.subTest(order=order):
                result = self.read_fixture(order)
                self.assertEqual(result["warnings"], [])
                track, = result["tracks"]
                self.assertEqual(track["pan"], 0.5)
                self.assertEqual(track["volume"], 0.5)
                self.assertEqual(track["volume_envelope"], [
                    (Fraction(-7, 320), 0.5), (Fraction(1, 16), 0.75), (Fraction(47, 320), 0.125),
                ])
                first, second = track["clips"]
                self.assertEqual((first["time"], second["time"]), (Fraction(-1, 20), Fraction(3, 40)))
                self.assertEqual(first["envelope"], [(Fraction(0), 1.0), (Fraction(1, 10), 0.25)])
                self.assertNotIn("envelope", second)

    def test_non_linear_track_control_reports_warning_and_preserves_clips(self):
        result = self.read_fixture(interpolation=4)
        track, = result["tracks"]
        self.assertNotIn("volume_envelope", track)
        self.assertNotIn("volume", track)
        self.assertEqual(track["pan"], 0.5)
        self.assertEqual(len(track["clips"]), 2)
        self.assertEqual(len(track["clips"][0]["envelope"]), 2)
        self.assertEqual(len(result["warnings"]), 1)
        self.assertIn("OMF track gain automation", result["warnings"][0])
        self.assertIn("interpolation", result["warnings"][0])

    def test_stepped_track_gain_keeps_two_values_at_each_jump(self):
        result = self.read_fixture(interpolation=1)
        track, = result["tracks"]
        self.assertEqual(track["volume_envelope"], [
            (Fraction(-7, 320), 0.5), (Fraction(1, 16), 0.5), (Fraction(1, 16), 0.75),
            (Fraction(47, 320), 0.75), (Fraction(47, 320), 0.125),
        ])
        self.assertEqual(result["warnings"], [])
