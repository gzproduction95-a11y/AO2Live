"""Check the authored Live 12.4 seed against observed native XML field types."""

import unittest

from sessionconvert.als_template import make_template


class StandaloneTemplateDialectTest(unittest.TestCase):
    def setUp(self):
        root, self.audio, self.clip = make_template()
        self.live = root.find("LiveSet")
        self.main = self.live.find("MainTrack")
        self.cue = self.live.find("PreHearTrack")

    def value(self, parent, path):
        node = parent.find(path)
        self.assertIsNotNone(node, path)
        self.assertIn("Value", node.attrib, path)
        return node.attrib["Value"]

    def test_freeze_post_processing_is_an_integer_enum(self):
        # Native 12.4 track saves encode the adjacent Freeze flag and processing
        # mode differently. Live rejects the literal "false" for the mode.
        self.assertEqual(self.value(self.audio, "Freeze"), "false")
        self.assertEqual(self.value(self.audio, "PostProcessFreezeClips"), "0")
        self.assertIn(self.value(self.audio, "IsTuned"), {"true", "false"})
        self.assertEqual(self.value(self.audio, "SavedPlayingSlot"), "-1")

    def test_track_lane_lists_precede_their_fold_flags(self):
        # The one-track native Set and the native video ALC agree on this order.
        for track in (self.audio, self.main, self.cue):
            for path, container, flag in (
                ("TakeLanes", "TakeLanes", "AreTakeLanesFolded"),
                ("DeviceChain/AutomationLanes", "AutomationLanes", "AreAdditionalAutomationLanesFolded"),
            ):
                with self.subTest(track=track.tag, path=path):
                    node = track.find(path)
                    self.assertIsNotNone(node, path)
                    self.assertEqual([child.tag for child in node if child.tag in {container, flag}],
                                     [container, flag])
                    self.assertIn(self.value(node, flag), {"true", "false"})

    def test_arrangement_and_freeze_sequencers_have_distinct_roles(self):
        arrangement = self.audio.find("DeviceChain/MainSequencer")
        freeze = self.audio.find("DeviceChain/FreezeSequencer")
        self.assertEqual(self.value(arrangement, "MonitoringEnum"), "2")
        self.assertEqual(self.value(freeze, "MonitoringEnum"), "1")
        master_freeze = self.main.find("DeviceChain/FreezeSequencer/AudioSequencer[@Id='0']")
        self.assertIsNotNone(master_freeze)
        scenes = [scene.get("Id") for scene in self.live.findall("Scenes/Scene")]
        for sequencer in (arrangement, freeze, master_freeze):
            slots = sequencer.findall("ClipSlotList/ClipSlot")
            self.assertEqual([slot.get("Id") for slot in slots], scenes)
            self.assertTrue(slots)
            self.assertIsNotNone(slots[0].find("ClipSlot/Value"))
            self.assertEqual(self.value(slots[0], "HasStop"), "true")
        self.assertIsNotNone(arrangement.find("Sample/ArrangerAutomation/Events"))

    def test_clip_transport_and_output_fields_use_native_literals(self):
        for parent, path, expected in (
            (self.clip, "IsWarped", "false"),
            (self.clip, "Loop/LoopOn", "false"),
            (self.clip, "SampleRef/SamplesToAutoWarp", "0"),
            (self.clip, "SampleRef/FileRef/RelativePathType", "3"),
            (self.clip, "SampleRef/FileRef/Type", "2"),
            (self.live, "Transport/LoopOn", "false"),
            (self.main, "DeviceChain/Mixer/TimeSignature/Manual", "201"),
            (self.audio, "DeviceChain/AudioOutputRouting/Target", "AudioOut/Main"),
            (self.main, "DeviceChain/AudioOutputRouting/Target", "AudioOut/External/S0"),
            (self.cue, "DeviceChain/AudioOutputRouting/Target", "AudioOut/External/S0"),
        ):
            with self.subTest(node=parent.tag, path=path):
                self.assertEqual(self.value(parent, path), expected)


if __name__ == "__main__":
    unittest.main()
