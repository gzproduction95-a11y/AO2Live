from fractions import Fraction
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from sessionconvert.media import ConversionError, command, ffmpeg
from sessionconvert.timeline import Shot, Time, Timecode, ZERO
from sessionconvert.video import h264_options, picture, render_picture, select_picture


class ReferenceTimecode(unittest.TestCase):
    @patch("sessionconvert.video.picture")
    def test_requires_frame_offset_when_more_than_one_day_fits(self, picture):
        rate = Time(25)
        timecode = Timecode.parse("00:00:00:00", rate)
        picture.return_value = SimpleNamespace(rate=rate, length=Time(4), timecode=timecode.label)
        timeline = SimpleNamespace(timecode=timecode, start=ZERO, end=timecode.day_duration + 1)
        with self.assertRaisesRegex(ConversionError, "unique day"):
            select_picture(timeline, Path("Reference.mov"), None, None)

        (shot,), _, basis = select_picture(timeline, Path("Reference.mov"), 25, None)
        self.assertEqual((shot.start, basis), (Time(1), "manual frame offset"))


class H264EncoderSelection(unittest.TestCase):
    @patch("sessionconvert.video.ffmpeg")
    def test_auto_selects_available_h264_encoder(self, ffmpeg):
        ffmpeg.return_value.stdout = b" V....D h264_videotoolbox    VideoToolbox H.264 Encoder (codec h264)\n"
        self.assertEqual(h264_options("auto")[0], "h264_videotoolbox")
        with self.assertRaisesRegex(ConversionError, "requested H.264 encoder: libx264"):
            h264_options("libx264")
        ffmpeg.return_value.stdout += b" V....D libx264              libx264 H.264 / AVC (codec h264)\n"
        self.assertEqual(h264_options("auto")[0], "libx264")
        self.assertEqual(h264_options("videotoolbox")[0], "h264_videotoolbox")

    @patch("sessionconvert.video.ffmpeg")
    def test_reports_missing_encoders(self, ffmpeg):
        ffmpeg.return_value.stdout = b" V....D libx264rgb           libx264 H.264 RGB (codec h264)\n"
        with self.assertRaisesRegex(ConversionError, "Select mov-prores-proxy"):
            h264_options("auto")


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg tools are required")
class VideoRoundTrip(unittest.TestCase):
    rate = Fraction(24000, 1001)

    def setUp(self):
        self.directory = TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.source = self.root / "source.mov"
        ffmpeg("-f", "lavfi", "-i", f"color=red:s=64x48:r={self.rate}",
               "-f", "lavfi", "-i", f"color=blue:s=64x48:r={self.rate}",
               "-f", "lavfi", "-i", "sine=f=440:r=48000",
               "-filter_complex", "[0:v]trim=end_frame=4[r];[1:v]trim=end_frame=4[b];[r][b]concat=n=2:v=1:a=0[v]",
               "-map", "[v]", "-map", "2:a", "-r", self.rate, "-frames:v", 8,
               "-c:v", "prores_ks", "-profile:v", "proxy", "-pix_fmt", "yuv422p10le",
               "-c:a", "aac", "-shortest", self.source)

    def frame_colors(self, path):
        # The middle pixel of each decoded frame. Dominant channels identify the cuts.
        decoded = command(["ffmpeg", "-v", "error", "-i", str(path), "-an",
                           "-vf", "scale=1:1", "-pix_fmt", "rgb24", "-f", "rawvideo", "pipe:1"]).stdout
        return list(zip(decoded[0::3], decoded[1::3], decoded[2::3]))

    def test_picture_in_frame_order_with_head_and_tail_black(self):
        frame = 1 / self.rate
        shots = (
            Shot(self.source, "Blue", 2 * frame, 4 * frame, 2 * frame),
            Shot(self.source, "Red", 5 * frame, frame, 2 * frame),
        )
        info = render_picture(shots, self.rate, ZERO, 9 * frame, "mov-h264", False, self.root)
        result = self.root / info["path"]
        self.assertEqual(info["frames"], 9)
        self.assertEqual(info["time_quantization_error"], "0")
        self.assertIsNone(picture(result).audio)
        colors = []
        for red, green, blue in self.frame_colors(result):
            colors.append("K" if max(red, green, blue) < 12 else "R" if red > blue else "B")
        self.assertEqual("".join(colors), "KKBBKRRKK")

    def test_auto_copies_native_cfr_with_reference_audio_on_request(self):
        length = 8 / self.rate
        shot = Shot(self.source, "Source", ZERO, ZERO, length)
        info = render_picture((shot,), self.rate, ZERO, length, "auto", True, self.root)
        self.assertFalse(info["reencoded"])
        self.assertEqual(info["encoder"], "copy")
        self.assertTrue(info["reference_audio"])
        self.assertIsNotNone(picture(self.root / info["path"]).audio)

    def test_prores_proxy_keeps_source_vertical_chroma_resolution(self):
        source = self.root / "alternating-chroma.mov"
        ffmpeg("-f", "lavfi", "-i",
               "nullsrc=s=64x48:r=25,format=yuv422p10le,geq=lum=512:cb='256+512*mod(Y,2)':cr=512",
               "-frames:v", 2, "-c:v", "prores_ks", "-profile:v", "proxy", source)
        oracle = self.root / "direct-proxy.mov"
        ffmpeg("-i", source, "-c:v", "prores_ks", "-profile:v", "proxy", "-pix_fmt", "yuv422p10le", oracle)
        length = Time(2, 25)
        shot = Shot(source, "Alternating chroma", ZERO, ZERO, length)
        info = render_picture((shot,), Time(25), ZERO, length, "mov-prores-proxy", False, self.root)
        actual, expected = (ffmpeg("-i", path, "-pix_fmt", "yuv422p10le", "-f", "rawvideo", "-").stdout
                            for path in (self.root / info["path"], oracle))
        self.assertEqual(len(actual), 2 * 64 * 48 * 4)
        self.assertEqual(actual, expected)

    def test_rejects_unsynchronizable_audio_option(self):
        length = 8 / self.rate
        shot = Shot(self.source, "Source", Time(1, 10), ZERO, length)
        with self.assertRaisesRegex(ConversionError, "full-length"):
            render_picture((shot,), self.rate, ZERO, length + Time(1, 10), "auto", True, self.root)
