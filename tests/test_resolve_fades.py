from fractions import Fraction
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import aaf2
from aaf2.auid import AUID

from sessionconvert._omaaudio.aaf_import import Reader
from sessionconvert.media import Relinker
from tests.fixtures import write_pcm


class ResolveFadeTest(unittest.TestCase):
    def read_fades(self, *, tertiary=1, full=100, next_clip=False):
        with TemporaryDirectory() as location:
            folder = Path(location)
            source = folder / "Source.wav"
            project = folder / "Native fade.aaf"
            write_pcm(source, 192000, 1, {10000: (3000,)})
            with aaf2.open(str(project), "w") as aaf:
                producer = aaf.header["IdentificationList"].value[-1]
                producer["CompanyName"].value = "Blackmagic Design"
                producer["ProductName"].value = "DaVinci Resolve"
                producer["ProductID"].value = AUID("01006878-0001-0000-68be-6b6f01000000")
                producer["ProductVersion"].value = {
                    "major": 21, "minor": 2, "tertiary": tertiary, "patchLevel": 0, "type": "VersionReleased",
                }
                dissolve = aaf.create.OperationDef("0c3bea41-fc05-11d2-8a29-0050040ef7d2",
                                                   "Avid Audio Dissolve", "")
                dissolve.media_kind = "sound"
                dissolve["NumberInputs"].value = 2
                linear = aaf.create.InterpolationDef("5b6c85a4-0ede-11d3-80a9-006008143e6f", "Linear", "")
                level = aaf.create.ParameterDef("e4962320-2267-11d3-8a4c-0050040ef7d2", "Level", "", "Rational")
                for definition in (dissolve, linear, level):
                    aaf.dictionary.register_def(definition)

                def transition(length, cutpoint):
                    fade = aaf.create.Transition("sound", length)
                    fade.cutpoint = cutpoint
                    operation = aaf.create.OperationGroup(dissolve, length=length, media_kind="sound")
                    ramp = aaf.create.VaryingValue(level, linear)
                    ramp.add_keyframe(0, Fraction(0))
                    ramp.add_keyframe(1, Fraction(full))
                    operation.parameters.append(ramp)
                    fade["OperationGroup"].value = operation
                    return fade

                composition = aaf.create.CompositionMob("Native fade")
                master = aaf.create.MasterMob("Source")
                aaf.content.mobs.extend([composition, master])
                imported = master.import_audio_essence(str(source), edit_rate=25)
                track = composition.create_timeline_slot(25)
                sequence = aaf.create.Sequence("sound", 62)
                track.segment = sequence
                tail = (master.create_source_clip(imported.slot_id, start=60, length=14)
                        if next_clip else aaf.create.Filler("sound", 14))
                sequence.components.extend([aaf.create.Filler("sound", 8), transition(3, 0),
                                            master.create_source_clip(imported.slot_id, start=6, length=48),
                                            transition(5, 5), tail])
            scratch = folder / "scratch"
            scratch.mkdir()
            return Reader(project, scratch, Relinker(project, (), {}, True)).read()["tracks"][0]["clips"]

    def test_resolve_percent_tail_to_silence_starts_one_frame_earlier(self):
        clip, = self.read_fades()
        self.assertEqual((clip["time"], clip["offset"], clip["duration"]),
                         (Fraction(1, 5), Fraction(6, 25), Fraction(48, 25)))
        self.assertEqual((clip["fade_in"], clip["fade_out"], clip["fade_out_offset"]),
                         (Fraction(3, 25), Fraction(6, 25), 0))

    def test_other_versions_standard_ramps_and_clip_crossfades_keep_exported_lengths(self):
        for choices in ({"tertiary": 2}, {"full": 1}, {"next_clip": True}):
            with self.subTest(choices=choices):
                clip = self.read_fades(**choices)[0]
                self.assertEqual((clip["fade_in"], clip["fade_out"]), (Fraction(3, 25), Fraction(5, 25)))
