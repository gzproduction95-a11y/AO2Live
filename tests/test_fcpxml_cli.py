import json
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import unittest
import wave


class FCPXMLCLITests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.media = self.root / "原声.wav"
        with wave.open(str(self.media), "wb") as out:
            out.setparams((1, 2, 48000, 0, "NONE", "not compressed"))
            out.writeframes(bytes(24000) + struct.pack("<h", 20000) + bytes(71998))

    def xml(self, *, multiple=False, bundle=False, effect=""):
        path = self.root / "Interview.fcpxml"
        if bundle:
            path = self.root / "Interview.fcpxmld"
            path.mkdir()
        entry = path / "Info.fcpxml" if bundle else path
        item = f'''
          <project name="Interview"><sequence format="r1" duration="2s" tcStart="3600s" tcFormat="NDF">
            <spine><gap offset="3600s" duration="1/2s"/>
              <asset-clip name="VO cut" ref="r2" offset="7201/2s" start="1/4s" duration="1/2s"
                          audioRole="dialogue.narrator">{effect}</asset-clip>
              <gap offset="3601s" duration="1s"/>
            </spine>
          </sequence></project>'''
        entry.write_text(f'''<?xml version="1.0"?>
        <!DOCTYPE fcpxml>
        <fcpxml version="1.10"><resources>
          <format id="r1" frameDuration="1/25s" width="1920" height="1080"/>
          <asset id="r2" name="VO" start="0s" duration="1s" hasAudio="1" audioSources="1"
                 audioChannels="1" audioRate="48000">
            <media-rep kind="original-media" src="{self.media.as_uri()}"/>
          </asset>
        </resources><library><event name="Editorial">{item}{item if multiple else ''}</event></library>
        </fcpxml>''', encoding="utf-8")
        return path

    def cli(self, command, path, *args):
        result = subprocess.run([sys.executable, "-m", "sessionconvert", command, *args, "--", str(path)],
                                capture_output=True, text=True, check=False)
        try:
            return result.returncode, json.loads(result.stdout)
        except ValueError:
            self.fail(result.stdout + result.stderr)

    def test_bundle_conversion_keeps_leading_and_trailing_silence(self):
        project = self.xml(bundle=True)
        output = self.root / "Output"
        code, result = self.cli("convert", project, "--output", str(output), "--bit-depth", "16")
        self.assertIn(code, (0, 3), result)
        where = Path(result["exports"]["stems"]["directory"])
        with wave.open(str(next(where.glob("*.wav"))), "rb") as wav:
            self.assertEqual((wav.getnchannels(), wav.getnframes()), (1, 96000))
            self.assertEqual(wav.readframes(96000), bytes(48000) + struct.pack("<h", 20000) + bytes(143998))
        report = json.loads((where / "Conversion_Report.json").read_text())
        self.assertEqual(report["source_format"], "FCPXML")
        self.assertEqual(report["origin"], "3600")
        self.assertEqual(report["audio_tracks"][0]["clips"][0]["name"], "VO cut")

    def test_multi_project_file_needs_explicit_selection_before_conversion(self):
        project = self.xml(multiple=True)
        code, result = self.cli("inspect", project)
        self.assertEqual(code, 0, result)
        self.assertEqual(result["status"], "Needs Project Selection")
        choices = result["fcpx_projects"]
        self.assertEqual([choice["name"] for choice in choices], ["Interview", "Interview"])
        self.assertEqual(len({choice["id"] for choice in choices}), 2)
        output = self.root / "Output"
        code, blocked = self.cli("convert", project, "--output", str(output))
        self.assertEqual(code, 2, blocked)
        self.assertEqual(blocked["fcpx_projects"], choices)
        self.assertFalse(output.exists())
        code, selected = self.cli("inspect", project, "--fcpx-project", choices[1]["id"])
        self.assertIn(code, (0, 3), selected)
        self.assertEqual(selected["timeline"]["name"], "Interview")

    def test_unhandled_retime_blocks_conversion_with_clip_position(self):
        project = self.xml(effect='''
          <timeMap><timept time="0s" value="0s" interp="linear"/>
                   <timept time="1s" value="2s" interp="linear"/></timeMap>''')
        output = self.root / "Output"
        code, result = self.cli("convert", project, "--output", str(output))
        self.assertEqual(code, 2, result)
        self.assertEqual(result["issues"][0]["clip"], "VO cut")
        self.assertEqual(result["issues"][0]["position"], "7201/2")
        self.assertFalse(output.exists())

    def test_approved_dry_audio_is_still_marked_partial(self):
        project = self.xml(effect='<filter-audio ref="unsupported" name="Noise Gate"/>')
        output = self.root / "Output"
        code, result = self.cli("convert", project, "--output", str(output))
        self.assertEqual(code, 2, result)
        self.assertTrue(result["requires_dry_audio"])
        self.assertFalse(output.exists())
        code, result = self.cli("convert", project, "--output", str(output), "--accept-dry-audio")
        self.assertEqual(code, 3, result)
        self.assertEqual(result["exports"]["stems"]["status"], "Partial Success")
        report = Path(result["exports"]["stems"]["directory"]) / "Conversion_Report.json"
        self.assertTrue(json.loads(report.read_text())["dry_audio_accepted"])
