from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
import unittest

from sessionconvert.audio import AudioFileHandles
from sessionconvert.importer import load_timeline
from sessionconvert.media import Relinker
from tests.fixtures import make_aaf, write_pcm


@unittest.skipUnless(shutil.which("ffprobe"), "FFprobe is required")
class RelinkMetadataTest(unittest.TestCase):
    def test_aaf_uses_source_format_to_distinguish_identically_named_media(self):
        with TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            aaf, correct = make_aaf(root)
            other = root / "Another delivery" / correct.name
            other.parent.mkdir()
            write_pcm(other, 4000, 1, {}, rate=44100)
            scratch = root / "scratch"
            scratch.mkdir()
            timeline = load_timeline(aaf, scratch)
            self.assertEqual(timeline.unresolved, ())
            paths = [source.path for source in timeline.sources.values() if not source.embedded]
            self.assertEqual(paths, [correct])

    def test_remote_locator_resolves_only_against_local_files(self):
        with TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            path = root / "Source Tone.wav"
            path.touch()
            relinker = Relinker(root / "project.aaf", (), {}, True)
            self.assertEqual(relinker.resolve(["file://editor-nas/Media/Source%20Tone.wav"], "Source"), path)

    def test_aaf_does_not_relink_to_a_same_name_pcm_file_with_the_wrong_length(self):
        with TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            aaf, correct = make_aaf(root)
            replacement = root / "Different take" / correct.name
            replacement.parent.mkdir()
            write_pcm(replacement, 5000, 2, {})
            scratch = root / "scratch"
            scratch.mkdir()

            timeline = load_timeline(aaf, scratch)
            self.assertEqual(timeline.unresolved, ())
            self.assertEqual([source.path for source in timeline.sources.values() if not source.embedded], [correct])
            correct.rename(correct.with_suffix(".backup"))
            second_scratch = root / "second scratch"
            second_scratch.mkdir()
            timeline = load_timeline(aaf, second_scratch)
            issue, = timeline.unresolved
            self.assertEqual(issue["status"], "mismatched")
            self.assertEqual(issue["expected"]["sample_frames"], 4000)
            self.assertEqual(issue["candidate_formats"][str(replacement)]["sample_frames"], 5000)


class AudioHandleTest(unittest.TestCase):
    def test_recent_handles_reopen_at_the_limit_and_all_close_at_exit(self):
        with TemporaryDirectory() as directory:
            paths = [Path(directory) / str(i) for i in range(3)]
            for path in paths:
                path.write_bytes(path.name.encode())
            with AudioFileHandles(limit=2) as files:
                first = files.get(paths[0])
                older = files.get(paths[1])
                self.assertIs(files.get(paths[0]), first)
                third = files.get(paths[2])
                self.assertTrue(older.closed)
                self.assertFalse(first.closed)
                self.assertEqual(third.read(), b"2")
            self.assertTrue(first.closed)
            self.assertTrue(third.closed)
