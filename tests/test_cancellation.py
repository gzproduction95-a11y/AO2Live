import json
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from sessionconvert.cli import verify_output
from tests.fixtures import make_aaf


# Deliver a real SIGTERM at a deterministic point in the conversion subprocess.
CANCEL_JOB = """
import os
from pathlib import Path
import signal
import sys

from sessionconvert import cli


target = sys.argv.pop(1)
if target == 'before-publish':
    def cancel_render(*args, **kwargs):
        os.kill(os.getpid(), signal.SIGTERM)

    cli.render_stems = cancel_render
else:
    rename = os.rename

    def cancel_after_rename(source, destination):
        rename(source, destination)
        if Path(destination).name == target:
            os.kill(os.getpid(), signal.SIGTERM)

    cli.os.rename = cancel_after_rename

raise SystemExit(cli.main())
"""


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg tools required")
class CancellationTest(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        self.output = self.root / "Output"

    def project(self, name):
        folder = self.root / name
        folder.mkdir()
        return make_aaf(folder)[0]

    def cancel(self, target, *inputs):
        response = subprocess.run([sys.executable, "-c", CANCEL_JOB, target, "convert", *map(str, inputs),
                                   "--export", "stems,als", "--audio-only", "--progress-json",
                                   "--output", str(self.output)], capture_output=True, text=True, timeout=30)
        self.assertEqual(response.returncode, 130, response.stdout + response.stderr)
        return json.loads(response.stdout)

    def test_cancel_during_publish_keeps_prior_project_and_committed_mode(self):
        first = self.project("First")
        second = self.project("Second")
        result = self.cancel("mixed_Stems", first, second)
        self.assertEqual(result["status"], "Cancelled")
        earlier, active = result["results"]
        self.assertEqual(earlier["input"], str(first))
        self.assertEqual(earlier["status"], "Partial Success")
        self.assertEqual(set(earlier["exports"]), {"stems", "als"})
        self.assertEqual(active["input"], str(second))
        self.assertEqual(active["status"], "Cancelled")
        self.assertEqual(set(active["exports"]), {"stems"})

        published = {Path(item["directory"]) for project in (earlier, active) for item in project["exports"].values()}
        self.assertEqual(published, {self.output / name for name in ("混合_Stems", "混合_Ableton", "mixed_Stems")})
        self.assertEqual(set(self.output.iterdir()), published)
        for directory in published:
            self.assertEqual(verify_output(directory)["status"], "pass")

    def test_cancel_before_publish_cleans_staged_output(self):
        project = self.project("Early")
        self.assertEqual(self.cancel("before-publish", project), {"status": "Cancelled"})
        self.assertEqual(list(self.output.iterdir()), [])
