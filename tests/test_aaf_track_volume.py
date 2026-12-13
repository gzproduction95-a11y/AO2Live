"""Focused AS-01 AAF track-volume import tests with synthetic embedded PCM."""

from fractions import Fraction
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import aaf2

from sessionconvert._omaaudio.aaf_import import Reader
from sessionconvert.media import Relinker
from tests.fixtures import RATE, write_pcm


def make_levels_aaf(folder, track_level, *, stepped=False, nested_curve=True):
    source = folder / "source.wav"
    write_pcm(source, 16000, 1, {1500: (1000,)})
    project = folder / "levels.aaf"
    with aaf2.open(str(project), "w") as aaf:
        amplitude = aaf.create.ParameterDef("e4962321-2267-11d3-8a4c-0050040ef7d2", "Amplitude", "", "Rational")
        gain = aaf.create.OperationDef("9d2ea894-0968-11d3-8a38-0050040ef7d2", "Mono Audio Gain", "")
        gain.media_kind = "sound"
        gain["NumberInputs"].value = 1
        gain["IsTimeWarp"].value = False
        linear = aaf.create.InterpolationDef("5b6c85a4-0ede-11d3-80a9-006008143e6f", "LinearInterp", "")
        step = aaf.create.InterpolationDef("5b6c85a5-0ede-11d3-80a9-006008143e6f", "ConstantInterp", "")
        for definition in (amplitude, gain, linear, step):
            aaf.dictionary.register_def(definition)
        gain.parameters.append(amplitude)

        def with_gain(segment, level, interpolation=linear):
            effect = aaf.create.OperationGroup(gain, length=segment.length, media_kind="sound")
            effect.segments.append(segment)
            if isinstance(level, list):
                parameter = aaf.create.VaryingValue(amplitude, interpolation)
                for time, value in level:
                    parameter.add_keyframe(time, value)
            else:
                parameter = aaf.create.ConstantValue(amplitude, level)
            effect.parameters.append(parameter)
            return effect

        composition = aaf.create.CompositionMob("Track Level")
        master = aaf.create.MasterMob("Sync PCM")
        aaf.content.mobs.extend([composition, master])
        source_slot = master.import_audio_essence(str(source))
        track = composition.create_timeline_slot(RATE)
        track.name = "Fader"
        track["Origin"].value = 4800
        sequence = aaf.create.Sequence("sound")
        sequence["Components"].value = []
        first = master.create_source_clip(source_slot.slot_id, start=1200, length=4800)
        second = master.create_source_clip(source_slot.slot_id, start=2400, length=9600)
        if nested_curve:
            second = with_gain(second, [(0, Fraction(1, 4)), (1, Fraction(3, 4))])
        sequence.components.extend([
            aaf.create.Filler("sound", 4800), with_gain(first, Fraction(1, 2)),
            aaf.create.Filler("sound", 4800), second,
        ])
        sequence.length = 24000
        track.segment = with_gain(sequence, track_level, step if stepped else linear)
    source.unlink()
    return project


class AAFTrackVolumeTest(unittest.TestCase):
    def read(self, level, **options):
        with TemporaryDirectory(prefix="sessionconvert-aaf-volume-") as location:
            folder = Path(location)
            project = make_levels_aaf(folder, level, **options)
            scratch = folder / "Scratch"
            scratch.mkdir()
            return Reader(project, scratch, Relinker(project, (), {}, True)).read()

    def test_track_curve_uses_slot_origin_and_keeps_clip_curve_independent(self):
        manifest = self.read([(Fraction(1, 4), Fraction(1, 2)), (Fraction(3, 4), Fraction(3, 2))])
        track, = manifest["tracks"]
        self.assertEqual(track["volume"], 0.5)
        self.assertEqual(track["volume_envelope"], [
            (Fraction(-1, 10), 0.5), (Fraction(1, 40), 0.5),
            (Fraction(11, 40), 1.5), (Fraction(2, 5), 1.5),
        ])
        first, second = track["clips"]
        self.assertEqual((first["time"], first["offset"], first["gain"]), (0, Fraction(1, 40), 0.5))
        self.assertNotIn("envelope", first)
        self.assertEqual((second["time"], second["offset"], second["gain"]),
                         (Fraction(1, 5), Fraction(1, 20), 1.0))
        self.assertEqual(second["envelope"], [[0, 0.25], [Fraction(1, 5), 0.75]])
        self.assertEqual(manifest["warnings"], [])

    def test_static_track_gain_does_not_multiply_the_clip_gains_on_import(self):
        track, = self.read(Fraction(1, 4))["tracks"]
        self.assertEqual(track["volume"], 0.25)
        self.assertNotIn("volume_envelope", track)
        self.assertEqual([clip["gain"] for clip in track["clips"]], [0.5, 1.0])

    def test_out_of_range_points_only_set_edit_boundary_values(self):
        track, = self.read([
            (Fraction(-1, 4), Fraction(1, 4)), (Fraction(1, 4), Fraction(3, 4)),
            (Fraction(3, 4), Fraction(1, 4)), (Fraction(5, 4), Fraction(3, 4)),
        ])["tracks"]
        self.assertEqual(track["volume_envelope"], [
            (Fraction(-1, 10), 0.5), (Fraction(1, 40), 0.75),
            (Fraction(11, 40), 0.25), (Fraction(2, 5), 0.5),
        ])

    def test_stepped_volume_remains_separate_from_clip_gain(self):
        manifest = self.read([(0, Fraction(1, 2)), (Fraction(1, 2), Fraction(3, 2))], stepped=True)
        track, = manifest["tracks"]
        self.assertEqual(track["volume_envelope"], [
            (Fraction(-1, 10), 0.5), (Fraction(3, 20), 0.5), (Fraction(3, 20), 1.5), (Fraction(2, 5), 1.5),
        ])
        self.assertEqual(track["clips"][0]["gain"], 0.5)
        self.assertEqual(track["clips"][1]["envelope"], [[0, 0.25], [Fraction(1, 5), 0.75]])
        self.assertEqual(manifest["warnings"], [])
