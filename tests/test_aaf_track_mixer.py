"""AAF pan scope, linear automation and explicitly tagged Avid track mute."""

from fractions import Fraction
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import aaf2

from sessionconvert._omaaudio.aaf_import import Reader
from sessionconvert.media import Relinker
from tests.fixtures import RATE, write_pcm


class AAFTrackMixerTest(unittest.TestCase):
    def read(self, *, pan=None, avid=False, flags=(), clip_effect=False, channels=1, pan_times=(0, 1),
             stepped=False, origin=0, gain_layer=None):
        with TemporaryDirectory(prefix="sessionconvert-aaf-mixer-") as location:
            folder = Path(location)
            source = folder / "audio.wav"
            write_pcm(source, RATE, channels, {2000: (1000,) * channels})
            project = folder / "mixer.aaf"
            with aaf2.open(str(project), "w") as aaf:
                if avid:
                    producer = aaf.header["IdentificationList"].value[-1]
                    producer["CompanyName"].value = "Avid Technology, Inc."
                    producer["ProductName"].value = "Avid Media Composer 23.12"
                comp = aaf.create.CompositionMob("Track Mixer")
                master = aaf.create.MasterMob("PCM")
                aaf.content.mobs.extend([comp, master])
                local = master.import_audio_essence(str(source))
                clip = master.create_source_clip(local.slot_id, start=1000, length=4000)
                sequence = aaf.create.Sequence("sound")
                sequence.length = clip.length
                track = comp.create_timeline_slot(RATE)
                track.name = "Test Track"
                track["Origin"].value = origin
                track.segment = sequence
                if flags:
                    tags = [aaf.create.TaggedValue(name, value, aaf.metadict.lookup_typedef(typedef))
                            for name, value, typedef in flags]
                    track["TimelineMobAttributeList"].extend(tags)
                if pan is None:
                    sequence.components.append(clip)
                else:
                    operation = aaf.create.OperationDef("9d2ea893-0968-11d3-8a38-0050040ef7d2",
                                                        "Mono Audio Pan", "")
                    operation.media_kind = "sound"
                    operation["NumberInputs"].value = 1
                    parameter = aaf.create.ParameterDef("e4962322-2267-11d3-8a4c-0050040ef7d2",
                                                        "Pan", "", "Rational")
                    aaf.dictionary.register_def(operation)
                    aaf.dictionary.register_def(parameter)
                    operation.parameters.append(parameter)
                    effect = aaf.create.OperationGroup(operation, length=sequence.length, media_kind="sound")
                    if isinstance(pan, tuple):
                        kind = "5b6c85a5" if stepped else "5b6c85a4"
                        interpolation = aaf.create.InterpolationDef(
                            f"{kind}-0ede-11d3-80a9-006008143e6f", "Constant" if stepped else "Linear", "")
                        aaf.dictionary.register_def(interpolation)
                        value = aaf.create.VaryingValue(parameter, interpolation)
                        nodes = [value.add_keyframe(index, position) for index, position in enumerate(pan)]
                        for node, time in zip(nodes, pan_times):
                            node.time = time
                    else:
                        value = aaf.create.ConstantValue(parameter, pan)
                    effect.parameters.append(value)
                    if clip_effect:
                        effect.segments.append(clip)
                        sequence.components.append(effect)
                    else:
                        sequence.components.append(clip)
                        if gain_layer:
                            gain = aaf.create.OperationDef("9d2ea894-0968-11d3-8a38-0050040ef7d2",
                                                           "Mono Audio Gain", "")
                            gain.media_kind = "sound"
                            gain["NumberInputs"].value = 1
                            amplitude = aaf.create.ParameterDef("e4962321-2267-11d3-8a4c-0050040ef7d2",
                                                                "Amplitude", "", "Rational")
                            aaf.dictionary.register_def(gain)
                            aaf.dictionary.register_def(amplitude)
                            gain.parameters.append(amplitude)
                            gain_effect = aaf.create.OperationGroup(gain, length=sequence.length, media_kind="sound")
                            gain_effect.parameters.append(aaf.create.ConstantValue(amplitude, Fraction(1, 2)))
                            outer, inner = (gain_effect, effect) if gain_layer == "outer" else (effect, gain_effect)
                            track.segment = outer
                            outer.segments.append(inner)
                            inner.segments.append(sequence)
                        else:
                            track.segment = effect
                            effect.segments.append(sequence)
            scratch = folder / "Scratch"
            scratch.mkdir()
            manifest = Reader(project, scratch, Relinker(project, (), {}, True)).read()
            track, = manifest["tracks"]
            imported, = track["clips"]
            self.assertEqual((imported["time"], imported["offset"], imported["duration"], imported["gain"]),
                             (-Fraction(origin, RATE), Fraction(1000, RATE), Fraction(4000, RATE), 1.0))
            return track, manifest["warnings"]

    def test_constant_and_flat_track_pan(self):
        for pan, expected in [(Fraction(1, 4), -0.5), ((Fraction(1), Fraction(1)), 1.0)]:
            with self.subTest(pan=pan):
                track, warnings = self.read(pan=pan)
                self.assertEqual(track["pan"], expected)
                self.assertEqual(warnings, [])

    def test_varying_track_pan_preserves_keyframes(self):
        track, warnings = self.read(pan=(Fraction(0), Fraction(1)))
        self.assertEqual(track["pan"], -1.0)
        self.assertEqual(track["pan_envelope"], [(0, -1.0), (Fraction(4000, RATE), 1.0)])
        self.assertEqual(warnings, [])

    def test_pan_points_outside_edit_define_the_boundaries_at_slot_origin(self):
        track, warnings = self.read(pan=(Fraction(0), Fraction(1)), pan_times=(Fraction(-1, 2), Fraction(3, 2)),
                                    origin=2000)
        self.assertEqual(track["pan"], -0.5)
        self.assertEqual(track["pan_envelope"], [(Fraction(-2000, RATE), -0.5), (Fraction(2000, RATE), 0.5)])
        self.assertEqual(warnings, [])

    def test_track_gain_and_pan_survive_either_wrapper_order(self):
        for gain_layer in ("inner", "outer"):
            with self.subTest(gain_layer=gain_layer):
                track, warnings = self.read(pan=(Fraction(0), Fraction(1)), gain_layer=gain_layer)
                self.assertEqual(track["pan_envelope"], [(0, -1.0), (Fraction(4000, RATE), 1.0)])
                self.assertEqual(track["volume"], 0.5)
                self.assertEqual(track["clips"][0]["gain"], 1.0)
                self.assertEqual(warnings, [])

    def test_stepped_and_coincident_linear_pan_preserve_order(self):
        for times, values, stepped in (
            ((0, Fraction(1, 2), 1), (1, 0, 0), True),
            ((0, Fraction(1, 2), Fraction(1, 2), 1), (1, 1, 0, 0), False),
        ):
            with self.subTest(stepped=stepped):
                track, warnings = self.read(pan=values, pan_times=times, stepped=stepped)
                self.assertEqual(track["pan"], 1.0)
                self.assertEqual(track["pan_envelope"], [(0, 1.0), (Fraction(1, 24), 1.0),
                                                         (Fraction(1, 24), -1.0), (Fraction(1, 12), -1.0)])
                self.assertEqual(warnings, [])

    def test_clip_pan_does_not_become_track_pan(self):
        track, warnings = self.read(pan=Fraction(1, 4), clip_effect=True)
        self.assertNotIn("pan", track)
        self.assertTrue(any("Effect omitted: Mono Audio Pan" in warning for warning in warnings))

    def test_stereo_source_keeps_its_original_layout(self):
        track, warnings = self.read(pan=Fraction(1, 4), channels=2)
        self.assertNotIn("pan", track)
        self.assertTrue(any("source channel layout was preserved" in warning for warning in warnings))

    def test_explicit_avid_mute_and_solo_have_separate_meanings(self):
        flags = (("AudioMixerCompMute", 0, "aafInt32"), ("AudioMixerCompSolo", 1, "aafInt32"))
        track, warnings = self.read(avid=True, flags=flags)
        self.assertIs(track["mute"], False)
        self.assertTrue(any("Solo was not applied" in warning for warning in warnings))
        track, warnings = self.read(avid=True, flags=(("AudioMixerCompMute", 1, "aafInt32"),))
        self.assertIs(track["mute"], True)
        self.assertEqual(warnings, [])

    def test_mute_requires_avid_provenance_and_int32_flag(self):
        flags = (("AudioMixerCompMute", 1, "aafInt32"),)
        track, warnings = self.read(flags=flags)
        self.assertNotIn("mute", track)
        self.assertEqual(warnings, [])
        track, warnings = self.read(avid=True, flags=(("AudioMixerCompMute", 1, "aafInt16"),))
        self.assertNotIn("mute", track)
        self.assertTrue(any("invalid Avid mute metadata" in warning for warning in warnings))
