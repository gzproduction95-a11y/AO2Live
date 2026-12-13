from pathlib import Path
import shutil
import struct
from tempfile import TemporaryDirectory
import unittest

from sessionconvert.audio import render_stems
from sessionconvert.media import command, probe
from sessionconvert.timeline import Clip, Source, Time, Timeline, Track, ZERO
from tests.fixtures import RATE, write_pcm


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg tools are required")
class PostFaderTest(unittest.TestCase):
    def test_declared_surround_layout_and_sample_order_are_preserved(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            media = root / "surround.wav"
            write_pcm(media, 8, 6, {2: (100, 200, 300, 400, 500, 600)})
            length = Time(8, RATE)
            source = Source("src", "Surround", media, None, False, sample_rate=RATE, bit_depth=16,
                            channels=6, duration=length, channel_layout="5.1(side)")
            clip = Clip("clip", source.id, ZERO, ZERO, length, 1.0, ZERO, ZERO, ZERO, ZERO)
            track = Track("1", "Surround", (clip,), 6, volume=0.5, mute=False)
            timeline = Timeline("Audio", "AAF", None, ZERO, length, None, RATE, None,
                                (track,), {source.id: source}, (), (), ())
            output, = render_stems(timeline, ZERO, length, RATE, "16", root, root, post_fader=True)
            wav = root / output["path"]
            self.assertEqual(probe(wav)["streams"][0]["channel_layout"], "5.1(side)")
            data = command(["ffmpeg", "-v", "error", "-i", wav, "-f", "s16le", "pipe:1"]).stdout
            self.assertEqual(struct.unpack_from("<6h", data, 24), (50, 100, 150, 200, 250, 300))

    def test_output_preserves_clip_gain_then_applies_track_gain_pan_and_mute(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            media = root / "source.wav"
            write_pcm(media, 8, 1, {0: (16384,)})
            length = Time(8, RATE)
            source = Source("src", "Tone", media, None, False, sample_rate=RATE,
                            bit_depth=16, channels=1, duration=length)
            clip = Clip("clip", source.id, ZERO, ZERO, length, 0.5, ZERO, ZERO, ZERO, ZERO)
            tracks = (
                Track("1", "Pan", (clip,), 1, volume=0.5, pan=0.5, mute=False),
                Track("2", "Muted", (clip,), 1, volume=1, mute=True),
                Track("3", "Center", (clip,), 1, volume=1, pan=0, mute=False),
            )
            timeline = Timeline("Audio", "OMF", "2.0", ZERO, length, None, RATE, None,
                                tracks, {source.id: source}, (), (), ())
            pre, post, pre_scratch, post_scratch = [root / name for name in ("pre", "post", "pre-temp", "post-temp")]
            for folder in (pre, post, pre_scratch, post_scratch):
                folder.mkdir()
            dry = render_stems(timeline, ZERO, length, RATE, "16", pre, pre_scratch)
            mixed = render_stems(timeline, ZERO, length, RATE, "16", post, post_scratch, post_fader=True)

            def samples(folder, result):
                data = command(["ffmpeg", "-v", "error", "-i", str(folder / result["path"]),
                                "-f", "s16le", "pipe:1"]).stdout
                return struct.unpack("<" + "h" * (len(data) // 2), data)

            self.assertEqual([row["channels"] for row in dry], [1, 1, 1])
            self.assertTrue(all(samples(pre, row) == (8192,) + (0,) * 7 for row in dry))
            self.assertEqual([row["channels"] for row in mixed], [2, 1, 2])
            self.assertEqual(samples(post, mixed[0]), (1024, 3072) + (0,) * 14)
            self.assertEqual(samples(post, mixed[1]), (0,) * 8)
            self.assertEqual(samples(post, mixed[2]), (4096, 4096) + (0,) * 14)
