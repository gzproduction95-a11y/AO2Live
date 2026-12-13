import gzip
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
import wave
import xml.etree.ElementTree as ET

import aaf2

from sessionconvert.timeline import Shot, Time, Timecode, ZERO, ticks
from sessionconvert.video import picture

from tests.fixtures import RATE, make_aaf, make_cross_rate_aaf, make_multichannel_aaf, make_omf, write_pcm


def read_wav(path):
    with wave.open(str(path), "rb") as wav:
        width, channels, rate = wav.getsampwidth(), wav.getnchannels(), wav.getframerate()
        samples = wav.readframes(wav.getnframes())
    frames = [tuple(int.from_bytes(samples[index + channel * width:index + (channel + 1) * width],
                                  "little", signed=True) for channel in range(channels))
              for index in range(0, len(samples), channels * width)]
    return frames, width, rate


def impulse_positions(frames):
    return {i: frame for i, frame in enumerate(frames) if any(frame)}


class TimeTests(unittest.TestCase):
    def test_drop_frame_skips_labels_not_frames(self):
        rate = Time(30000, 1001)
        before = Timecode.parse("00:00:59;29", rate)
        after = Timecode.parse("00:01:00;02", rate)
        self.assertEqual(after.frames - before.frames, 1)
        self.assertEqual(after.time - before.time, 1 / rate)
        self.assertEqual(Timecode.parse("01:00:00;00", rate).frames, 107892)
        self.assertEqual(Timecode.parse("01:00:00:00", rate).frames, 108000)
        for label in ("00:00:00;00", "00:01:00;02", "00:09:59;29", "01:00:00;00", "01:00:00:00"):
            self.assertEqual(Timecode.parse(label, rate).label, label)
        with self.assertRaises(ValueError):
            Timecode.parse("00:01:00;01", rate)
        with self.assertRaises(ValueError):
            Timecode.parse("00:01:00;03", Time(60000, 1001))
        self.assertEqual(Timecode.parse("00:01:00;04", Time(60000, 1001)).frames, 3600)

    def test_quantization_uses_absolute_boundaries_for_long_sessions(self):
        for rate in (Time(24000, 1001), Time(30000, 1001), Time(60000, 1001)):
            with self.subTest(rate=rate):
                start, end = 123, 2_000_000
                self.assertEqual(ticks(start / rate, rate), start)
                self.assertEqual(ticks(end / rate, rate), end)
                error = Time(ticks(end / rate, RATE), RATE) - end / rate
                self.assertLessEqual(abs(error), Time(1, 2 * RATE))
                split_frame = 1_234_567
                self.assertEqual(ticks(split_frame / rate, RATE)
                                 + (ticks(end / rate, RATE) - ticks(split_frame / rate, RATE)),
                                 ticks(end / rate, RATE))
        self.assertEqual(ticks(Time(-1, 2), 1), 0)

    def test_legacy_omf_drop_frame_uses_its_declared_edit_rate(self):
        legacy_rate = Time(2997, 100)
        timecode = Timecode.parse("00:10:00;00", legacy_rate)
        self.assertEqual((timecode.frames, timecode.time, timecode.label), (17982, 600, "00:10:00;00"))


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg tools required")
class ConversionTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.output = self.root / "output"

    def cli(self, *args, code=0):
        result = subprocess.run([sys.executable, "-m", "sessionconvert", *map(str, args), "--json"],
                                capture_output=True, text=True, timeout=45)
        self.assertEqual(result.returncode, code, result.stdout + result.stderr)
        return json.loads(result.stdout)

    def convert(self, project, *args, code=0):
        return self.cli("convert", project, "--export", "stems", "--sample-rate", RATE,
                        "--bit-depth", 24, "--output", self.output, *args, code=code)

    def test_conversion_progress_is_separate_from_json_result(self):
        project, _ = make_aaf(self.root)
        result = subprocess.run([sys.executable, "-m", "sessionconvert", "convert", str(project),
                                 "--audio-only", "--progress-json", "--output", str(self.output)],
                                capture_output=True, text=True, timeout=45, check=True)
        self.assertEqual(json.loads(result.stdout)["status"], "Success")
        events = [json.loads(line) for line in result.stderr.splitlines()]
        self.assertEqual([event["phase"] for event in events],
                         ["read", "stems", "stems", "stems", "verify", "finished"])
        self.assertEqual([(event["done"], event["total"]) for event in events[1:4]], [(0, 2), (1, 2), (2, 2)])
        self.assertTrue(all(event["input"] == str(project) for event in events))

    def test_batch_with_matching_composition_names_keeps_both_outputs(self):
        first = self.root / "first"
        second = self.root / "second"
        for folder in (first, second):
            folder.mkdir()
        first_project, _ = make_aaf(first)
        second_project, _ = make_aaf(second)
        output = self.cli("convert", first_project, second_project, "--audio-only", "--output", self.output)
        self.assertEqual([project["status"] for project in output], ["Success", "Success"])
        directories = [Path(project["exports"]["stems"]["directory"]) for project in output]
        self.assertEqual([folder.name for folder in directories], ["混合_Stems", "mixed_Stems"])
        self.assertEqual([self.cli("verify", folder)["status"] for folder in directories], ["pass", "pass"])

    def test_mixed_aaf_inspect_and_sample_exact_stems(self):
        project, linked = make_aaf(self.root)
        original = [hashlib.sha256(path.read_bytes()).digest() for path in (project, linked)]
        timeline = self.cli("inspect", project)["timeline"]
        self.assertEqual(timeline["timecode"], {"frames": 107892, "rate": "30000/1001", "nominal": 30,
                                               "drop": True, "position": "0"})
        self.assertEqual([track["name"] for track in timeline["tracks"]], ["内嵌轨", "立体声"])
        first, second = timeline["tracks"][0]["clips"]
        self.assertEqual((first["start"], first["offset"]), ("1/10", "1/48"))
        self.assertEqual((second["start"], second["offset"]), ("37/240", "3/32"))
        self.assertEqual(first["source"], second["source"])
        self.assertEqual(self.cli("validate", project)["status"], "Success")

        job = self.convert(project)
        output = Path(job["exports"]["stems"]["directory"])
        mono, width, rate = read_wav(output / "01_内嵌轨.wav")
        stereo, stereo_width, stereo_rate = read_wav(output / "02_立体声.wav")
        self.assertEqual((len(mono), len(stereo), width, stereo_width, rate, stereo_rate),
                         (10100, 10100, 3, 3, RATE, RATE))
        self.assertEqual(impulse_positions(mono), {4900: (4194304,), 7600: (-2097152,)})
        self.assertEqual(impulse_positions(stereo), {333: (2097152, -1048576)})
        self.assertEqual(self.cli("verify", output)["status"], "pass")
        self.assertEqual([hashlib.sha256(path.read_bytes()).digest() for path in (project, linked)], original)
        self.convert(project, code=2)  # Collision leaves the first export intact.
        self.assertEqual(self.cli("verify", output)["status"], "pass")
        (output / "01_内嵌轨.wav").rename(output / "renamed.wav")
        self.assertEqual(self.cli("verify", output, code=2)["status"], "Failed")

    def test_aaf_clip_offset_uses_owning_slot_edit_rate(self):
        project = make_cross_rate_aaf(self.root)
        timeline = self.cli("inspect", project)["timeline"]
        clip = timeline["tracks"][0]["clips"][0]
        self.assertEqual((clip["start"], clip["offset"], clip["length"]), ("2/25", "1/25", "2/25"))
        job = self.convert(project)
        output = Path(job["exports"]["stems"]["directory"])
        frames, _, _ = read_wav(output / "01_Track.wav")
        self.assertEqual(len(frames), 7680)
        self.assertEqual(impulse_positions(frames), {4320: (4194304,)})

    def test_wav_and_live_stereo_splitting_are_independent_and_sample_exact(self):
        from sessionconvert.als import ARRANGEMENT, field, read_xml

        project, source = make_aaf(self.root)
        for split_stems in (True, False):
            with self.subTest(split_stems=split_stems):
                option = "--stems-channels" if split_stems else "--als-channels"
                job = self.cli("convert", project, "--export", "stems,als", option, "split-lr",
                               "--audio-only", "--bit-depth", 16, "--output", self.root / option[2:], code=3)
                stems = Path(job["exports"]["stems"]["directory"])
                ableton = Path(job["exports"]["als"]["directory"])
                report = json.loads((stems / "Conversion_Report.json").read_text())
                self.assertEqual(report["track_count"], 2)
                self.assertEqual(report["stem_count"], 3 if split_stems else 2)
                self.assertEqual(impulse_positions(read_wav(stems / "01_内嵌轨.wav")[0]),
                                 {4900: (16384,), 7600: (-8192,)})
                tracks = read_xml(ableton / "混合.als").findall("LiveSet/Tracks/AudioTrack")
                self.assertEqual(field(tracks[0], "Name/EffectiveName"), "内嵌轨")
                if split_stems:
                    for side, level in (("L", 8192), ("R", -4096)):
                        samples, width, rate = read_wav(stems / f"02_立体声_{side}.wav")
                        self.assertEqual((len(samples), width, rate), (10100, 2, RATE))
                        self.assertEqual(impulse_positions(samples), {333: (level,)})
                    self.assertEqual(len(tracks), 2)
                    clip, = tracks[1].find(ARRANGEMENT)
                    reference = ableton / field(clip, "SampleRef/FileRef/RelativePath")
                    self.assertEqual(reference.read_bytes(), source.read_bytes())
                else:
                    samples, _, _ = read_wav(stems / "02_立体声.wav")
                    self.assertEqual(impulse_positions(samples), {333: (8192, -4096)})
                    self.assertEqual(len(tracks), 3)
                    for track, side, pan, level in zip(tracks[1:], ("L", "R"), (-1, 1), (8192, -4096)):
                        self.assertEqual(field(track, "Name/EffectiveName"), f"立体声_{side}")
                        self.assertEqual(field(track, "DeviceChain/Mixer/Pan/Manual"), str(pan))
                        clip, = track.find(ARRANGEMENT)
                        self.assertEqual(ticks(Time(field(clip, "CurrentStart")) / 2, RATE), 200)
                        self.assertEqual(ticks(Time(field(clip, "CurrentEnd")) / 2, RATE), 1400)
                        self.assertEqual(ticks(Time(field(clip, "Loop/LoopStart")), RATE), 200)
                        reference = ableton / field(clip, "SampleRef/FileRef/RelativePath")
                        self.assertTrue(reference.name.endswith(f"_{side}.wav"))
                        samples, width, rate = read_wav(reference)
                        self.assertEqual((len(samples), width, rate), (4000, 2, RATE))
                        self.assertEqual(impulse_positions(samples), {333: (level,)})
                self.assertEqual(self.cli("verify", stems)["status"], "pass")
                moved = ableton.with_name("Moved Ableton project")
                ableton.rename(moved)
                self.assertEqual(self.cli("verify", moved)["status"], "pass")

    def test_integer_full_scale_endpoints_do_not_trigger_clipping_warning(self):
        project, linked = make_aaf(self.root)
        write_pcm(linked, 4000, 2, {333: (32767, -32768), 334: (-32768, 32767)})
        for bit_depth, scale in ((16, 1), (24, 256)):
            with self.subTest(bit_depth=bit_depth):
                job = self.cli("convert", project, "--audio-only", "--export", "stems", "--bit-depth", bit_depth,
                               "--output", self.root / str(bit_depth))
                output = Path(job["exports"]["stems"]["directory"])
                report = json.loads((output / "Conversion_Report.json").read_text())
                stereo = report["outputs"]["stems"][1]
                self.assertEqual(report["status"], "Success")
                self.assertEqual(stereo["peak_linear"], 1.0)
                self.assertFalse(stereo["clipping_risk"])
                samples, _, _ = read_wav(output / stereo["path"])
                self.assertEqual(samples[333:335], [(32767 * scale, -32768 * scale), (-32768 * scale, 32767 * scale)])

    def test_embedded_multichannel_aaf_keeps_stem_order_and_split_clip_samples(self):
        from sessionconvert.als import ARRANGEMENT, field, read_xml

        project = make_multichannel_aaf(self.root)
        job = self.cli("convert", project, "--export", "stems,als",
                       "--stems-channels", "split-lr", "--als-channels", "split-lr",
                       "--bit-depth", 16, "--output", self.output, code=3)
        stems = Path(job["exports"]["stems"]["directory"])
        als = Path(job["exports"]["als"]["directory"])
        wav = stems / "01_Surround.wav"
        data = wav.read_bytes()
        format_start = data.index(b"fmt ") + 8
        self.assertEqual(data[format_start + 20:format_start + 24], bytes(4))
        raw = subprocess.check_output(["ffmpeg", "-v", "error", "-i", wav, "-f", "s16le", "pipe:1"], timeout=15)
        stem_samples = memoryview(raw).cast("h")
        self.assertEqual(len(stem_samples), 180)
        tracks = read_xml(als / "Surround.als").findall("LiveSet/Tracks/AudioTrack")
        self.assertEqual(len(tracks), 6)
        for channel, track in enumerate(tracks):
            with self.subTest(channel=channel):
                self.assertEqual(field(track, "Name/EffectiveName"), f"Surround (ch {channel + 1:02d})")
                clip, = track.find(ARRANGEMENT)
                media = als / field(clip, "SampleRef/FileRef/RelativePath")
                samples, bits, rate = read_wav(media)
                self.assertEqual((bits, rate), (2, RATE))
                expected = 1000 * (channel + 1)
                self.assertEqual(impulse_positions(samples), {12 + channel: (expected,)})
                self.assertEqual(stem_samples[(12 + channel) * 6 + channel], expected)
                self.assertEqual(ticks(Time(field(clip, "Loop/LoopStart")), RATE), 10)
                self.assertEqual(ticks(Time(field(clip, "CurrentStart")) / 2, RATE), 10)
        self.assertEqual(sum(sample != 0 for sample in stem_samples), 6)
        self.assertEqual(self.cli("verify", stems)["status"], "pass")
        self.assertEqual(self.cli("verify", als)["status"], "pass")

    def test_resampled_impulse_peak_keeps_its_timeline_position(self):
        project = make_cross_rate_aaf(self.root, 44100)
        job = self.convert(project)
        output = Path(job["exports"]["stems"]["directory"])
        frames, _, rate = read_wav(output / "01_Track.wav")
        report = json.loads((output / "Conversion_Report.json").read_text())
        self.assertEqual((report["source_sample_rate"], report["resampled"]), (44100, True))
        self.assertEqual((len(frames), rate), (7680, RATE))
        peak = max(range(len(frames)), key=lambda i: abs(frames[i][0]))
        self.assertEqual(peak, 4320)
        self.assertGreater(frames[peak][0], 4000000)

    def test_relink_ambiguity_and_exact_override(self):
        project, linked = make_aaf(self.root)
        duplicate = self.root / "duplicate" / linked.name
        duplicate.parent.mkdir()
        write_pcm(duplicate, 4000, 2, {})
        duplicate_error = self.cli("relink", project, code=2)["unresolved"]
        self.assertEqual([issue["status"] for issue in duplicate_error], ["ambiguous"])
        self.assertEqual(set(duplicate_error[0]["candidates"]), {str(linked), str(duplicate)})
        self.convert(project, code=2)
        relink_map = self.root / "links.json"
        locator = duplicate_error[0]["locator"]
        relink_map.write_text(json.dumps({locator: str(linked.relative_to(self.root))}), encoding="utf-8")
        self.assertEqual(self.cli("relink", project, "--relink-map", relink_map)["links"], {locator: str(linked)})
        self.assertEqual(self.cli("validate", project, "--relink-map", relink_map)["status"], "Success")
        linked.unlink()
        duplicate.unlink()
        self.assertEqual(self.cli("relink", project, code=2)["unresolved"][0]["status"], "missing")

    def test_omf_bento_both_endiannesses_and_fade(self):
        for order in ("<", ">"):
            with self.subTest(order=order):
                folder = self.root / ("little" if order == "<" else "big")
                folder.mkdir()
                self.output = folder / "output"
                project = make_omf(folder, order)
                timeline = self.cli("inspect", project)["timeline"]
                self.assertEqual((timeline["format"], timeline["version"]), ("OMF", "2.0"))
                self.assertEqual(timeline["timecode"], {"frames": 90000, "rate": "25", "nominal": 25,
                                                       "drop": False, "position": "-2/25"})
                clip = timeline["tracks"][0]["clips"][0]
                self.assertEqual((clip["start"], clip["offset"], clip["fade_in"]), ("1/10", "1/48", "1/240"))
                result = self.convert(project)
                output = Path(result["exports"]["stems"]["directory"])
                mono, width, rate = read_wav(output / "01_音轨.wav")
                self.assertEqual((len(mono), width, rate), (7100, 3, RATE))
                self.assertEqual(impulse_positions(mono), {4900: (2097152,)})
                self.assertEqual(self.cli("verify", output)["status"], "pass")

    def test_omf_header_version_is_distinct_from_bento_version(self):
        project = make_omf(self.root, header_version=(1, 0))
        rejected = self.cli("inspect", project, code=2)
        self.assertIn("1.0", rejected["error"])
        without_version = self.root / "without-version"
        without_version.mkdir()
        timeline = self.cli("inspect", make_omf(without_version, header_version=None))["timeline"]
        self.assertIsNone(timeline["version"])

    def test_both_exports_and_portable_ableton_references(self):
        project, linked = make_aaf(self.root)
        video = self.root / "reference.mov"
        subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=c=red:s=64x48:r=25",
                        "-frames:v", "5", "-c:v", "mpeg4", str(video)], check=True, timeout=15)
        job = self.cli("convert", project, "--export", "stems,als", "--tempo", "121",
                       "--output", self.output,
                       "--video", video, "--video-offset", 1, code=3)
        self.assertEqual(job["exports"]["stems"]["status"], "Success")
        self.assertEqual(job["exports"]["als"]["status"], "Partial Success")
        folder = Path(job["exports"]["als"]["directory"])
        report = json.loads((folder / "Conversion_Report.json").read_text())
        als = report["outputs"]["als"]
        self.assertEqual(als["template_source"], "standalone")
        self.assertEqual((als["tempo"], als["track_count"], als["clip_count"], als["media_count"]),
                         ("121", 3, 4, 3))
        self.assertFalse(als["live_playback_verified"])
        self.assertTrue(report["reference_video_in_arrangement"])
        collected_video = Path(report["outputs"]["video"]["path"])
        self.assertEqual(als["reference_video"], collected_video.as_posix())
        self.assertEqual(collected_video.parent, Path("Samples/Imported"))
        stems_folder = Path(job["exports"]["stems"]["directory"])
        self.assertEqual((folder / collected_video).read_bytes(), (stems_folder / collected_video.name).read_bytes())
        moved = self.root / "移动后"
        folder.rename(moved)
        project.unlink()
        linked.unlink()
        video.unlink()
        self.assertTrue(self.cli("verify", moved)["video"])
        self.assertEqual(self.cli("verify", moved / als["path"])["reference_video"], collected_video.as_posix())
        (moved / collected_video).unlink()
        self.assertEqual(self.cli("verify", moved / als["path"], code=2)["status"], "Failed")
        self.assertEqual(self.cli("verify", moved, code=2)["status"], "Failed")

    def test_audio_only_can_export_when_recorded_picture_is_missing(self):
        from dataclasses import replace

        from sessionconvert.cli import convert_one, parser
        from sessionconvert.importer import load_timeline

        project, _ = make_aaf(self.root)
        scratch = self.root / "extracted"
        scratch.mkdir()
        timeline = replace(load_timeline(project, scratch),
                           shots=(Shot(None, "Unresolved video", ZERO, ZERO, Time(1)),),
                           unresolved=({"kind": "video", "status": "missing", "locator": "picture.mov"},))
        commands = ["convert", str(project), "--output", str(self.output)]
        result = convert_one(project, timeline, parser().parse_args(commands), scratch)
        self.assertEqual(result["status"], "Failed")
        args = parser().parse_args([*commands, "--audio-only"])
        result = convert_one(project, timeline, args, scratch)["exports"]["stems"]
        self.assertEqual(result["status"], "Partial Success")
        report = json.loads((Path(result["directory"]) / "Conversion_Report.json").read_text())
        self.assertTrue(report["audio_only_requested"])
        self.assertIsNone(report["outputs"]["video"])

    def test_corrupt_interchange_is_a_structured_failure(self):
        for suffix in ("aaf", "omf"):
            path = self.root / f"truncated.{suffix}"
            path.write_bytes(b"\0" * 16)
            self.assertIn("import failed", self.cli("validate", path, code=2)["error"])

    def test_explicit_video_alignment_pads_black_at_fractional_frame_rate(self):
        project, _ = make_aaf(self.root)
        video = self.root / "reference.mov"
        subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=c=white:s=64x48:r=30000/1001",
                        "-frames:v", "4", "-c:v", "mpeg4", str(video)], check=True, timeout=15)
        self.assertIn("timecode", self.convert(project, "--video", video, code=2)["error"])
        job = self.convert(project, "--video", video, "--video-offset", 1)
        output = Path(job["exports"]["stems"]["directory"])
        report = json.loads((output / "Conversion_Report.json").read_text())
        picture = report["outputs"]["video"]
        self.assertEqual((picture["frames"], picture["frame_rate"], picture["reencoded"]), (6, "30000/1001", True))
        self.assertFalse(picture["reference_audio"])
        self.assertLessEqual(abs(Time(report["video_minus_audio_duration"])), Time(1001, 30000))
        frames = subprocess.check_output(["ffmpeg", "-v", "error", "-i", str(output / picture["path"]),
                                          "-pix_fmt", "gray", "-f", "rawvideo", "pipe:1"], timeout=15)
        self.assertEqual(len(frames), 6 * 64 * 48)
        self.assertEqual([frames[i * 64 * 48] > 128 for i in range(6)], [False, True, True, True, True, False])
        self.assertEqual(self.cli("verify", output)["status"], "pass")

    def test_auto_video_checks_late_packet_timing_when_rates_match(self):
        project, _ = make_aaf(self.root)
        for irregular in (False, True):
            with self.subTest(irregular=irregular):
                video = self.root / f"Reference {irregular}.mov"
                pts = "N*40+if(eq(N,197),10,0)" if irregular else "N*40"
                filters = f"drawbox=color=white:t=fill:enable='eq(n,197)',settb=1/1000,setpts='{pts}'"
                subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=black:s=96x64:r=25",
                                "-vf", filters, "-frames:v", "200", "-fps_mode", "passthrough",
                                "-enc_time_base", "1/1000", "-c:v", "prores_ks", "-profile:v", "proxy", video],
                               check=True, timeout=15)
                source = picture(video)
                self.assertEqual(source.rate, 25)
                self.assertFalse(source.rate_differs)
                job = self.cli("convert", project, "--video", video, "--video-offset", 0, "--export", "stems,als",
                               "--output", self.root / str(irregular), code=3)
                stems, ableton = (Path(job["exports"][kind]["directory"]) for kind in ("stems", "als"))
                report, als_report = (json.loads((folder / "Conversion_Report.json").read_text())
                                      for folder in (stems, ableton))
                video_info = report["outputs"]["video"]
                self.assertEqual((video_info["reencoded"], video_info["frames"], report["audio_frames"]),
                                 (irregular, 200, 8 * RATE))
                movie = stems / video_info["path"]
                self.assertEqual(movie.read_bytes(), (ableton / als_report["outputs"]["video"]["path"]).read_bytes())
                levels = subprocess.check_output(["ffmpeg", "-v", "error", "-i", movie, "-vf", "scale=1:1,format=gray",
                                                  "-f", "rawvideo", "pipe:1"], timeout=15)
                self.assertEqual([index for index, level in enumerate(levels) if level > 128], [197])

    def test_midnight_reference_keeps_drop_frame_offsets_in_both_directions(self):
        rate = Time(30000, 1001)
        cases = (
            ("23:59:59;27", "00:00:00;00", [], "embedded timecode (midnight rollover)", 3, "KKKWWWW"),
            ("00:00:00;01", "23:59:59;29", ["--origin", "earliest", "--video-timecode", "23:59:59;29"],
             "manual SMPTE timecode (midnight rollover)", 0, "WWWWKKKK"),
        )
        for index, (project_tc, reference_tc, options, basis, video_start, colors) in enumerate(cases):
            with self.subTest(project_start=project_tc):
                directory = self.root / f"Rollover {index}"
                directory.mkdir()
                project, _ = make_aaf(directory)
                with aaf2.open(str(project), "rw") as aaf:
                    timeline, = aaf.content.compositionmobs()
                    timeline.slots[0].segment.start = Timecode.parse(project_tc, rate).frames
                video = directory / "Reference.mov"
                subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=white:s=64x48:r=30000/1001",
                                "-frames:v", "4", "-c:v", "prores_ks", "-profile:v", "proxy",
                                "-timecode", reference_tc, str(video)], check=True, timeout=15)
                result = self.cli("convert", project, "--video", video, "--video-format", "mov-prores-proxy",
                                  "--output", directory / "Result", *options)
                output = Path(result["exports"]["stems"]["directory"])
                report = json.loads((output / "Conversion_Report.json").read_text())
                self.assertEqual(report["video_sync"], basis)
                self.assertEqual(Time(report["video_start_from_origin"]), Time(video_start, rate))
                rendered = output / report["outputs"]["video"]["path"]
                frames = subprocess.check_output(["ffmpeg", "-v", "error", "-i", rendered, "-vf", "scale=1:1",
                                                  "-pix_fmt", "gray", "-f", "rawvideo", "pipe:1"], timeout=15)
                self.assertEqual("".join("W" if sample > 128 else "K" for sample in frames), colors)
                self.assertEqual(self.cli("verify", output)["status"], "pass")

    def test_both_export_reports_detect_same_size_audio_changes_after_moving(self):
        project, source = make_aaf(self.root)
        video = self.root / "Reference.mov"
        subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=white:s=64x48:r=30000/1001",
                        "-frames:v", "4", "-c:v", "prores_ks", "-profile:v", "proxy", str(video)],
                       check=True, timeout=15)
        result = self.cli("convert", project, "--video", video, "--video-offset", 0, "--export", "stems,als",
                          "--video-format", "mov-prores-proxy", "--output", self.output, code=3)
        project.unlink()
        source.unlink()
        video.unlink()
        for mode in ("stems", "als"):
            with self.subTest(mode=mode):
                folder = Path(result["exports"][mode]["directory"]).rename(self.root / f"Moved {mode}")
                report_path = folder / "Conversion_Report.json"
                report = json.loads(report_path.read_text())
                checksums = report["media_sha256"]
                self.assertEqual(len(checksums), 3)
                self.assertIn(report["outputs"]["video"]["path"], checksums)
                self.assertEqual(self.cli("verify", folder)["media_integrity"], {"algorithm": "sha256", "files": 3})
                modified = next(folder / name for name in checksums if name.endswith(".wav"))
                original = modified.read_bytes()
                changed = original[:-1] + bytes([original[-1] ^ 1])
                modified.write_bytes(changed)
                self.assertEqual(modified.stat().st_size, len(original))
                error = self.cli("verify", folder, code=2)["error"]
                self.assertIn("Media content differs", error)
                self.assertIn(modified.name, error)

                modified.write_bytes(original)
                self.assertEqual(self.cli("verify", folder)["status"], "pass")
                del report["media_sha256"]
                report_path.write_text(json.dumps(report), encoding="utf-8")
                self.assertNotIn("media_integrity", self.cli("verify", folder))

    def test_retained_reference_audio_is_muted_in_live_and_remains_in_the_movie(self):
        project, _ = make_aaf(self.root)
        video = self.root / "Reference with audio.mov"
        subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=white:s=64x48:r=25",
                        "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=0.32",
                        "-map", "0:v", "-map", "1:a", "-t", "0.32", "-c:v", "prores_ks", "-profile:v", "proxy",
                        "-c:a", "pcm_s16le", str(video)], check=True, timeout=15)
        for keep_audio in (False, True):
            with self.subTest(keep_audio=keep_audio):
                selection = ["--keep-video-audio"] if keep_audio else []
                job = self.cli("convert", project, "--video", video, "--video-offset", 0, "--export", "stems,als",
                               "--output", self.root / str(keep_audio), *selection, code=3)
                stems, ableton = (Path(job["exports"][mode]["directory"]) for mode in ("stems", "als"))
                stem_report, als_report = (
                    json.loads((folder / "Conversion_Report.json").read_text()) for folder in (stems, ableton)
                )
                self.assertEqual(stem_report["outputs"]["video"]["reference_audio"], keep_audio)
                movie = stems / stem_report["outputs"]["video"]["path"]
                collected = ableton / als_report["outputs"]["video"]["path"]
                self.assertEqual(bool(picture(movie).audio), keep_audio)
                self.assertEqual(movie.read_bytes(), collected.read_bytes())
                self.assertEqual(als_report["outputs"]["als"]["reference_video_muted"], keep_audio)
                set_path = ableton / als_report["outputs"]["als"]["path"]
                self.assertEqual(self.cli("verify", set_path)["reference_video_muted"], keep_audio)
                if keep_audio:
                    document = ET.fromstring(gzip.decompress(set_path.read_bytes()))
                    video_track = document.findall("LiveSet/Tracks/AudioTrack")[-1]
                    video_track.find("DeviceChain/Mixer/Speaker/Manual").set("Value", "true")
                    set_path.write_bytes(gzip.compress(ET.tostring(document)))
                    self.assertFalse(self.cli("verify", set_path)["reference_video_muted"])
                    self.assertEqual(self.cli("verify", ableton)["status"], "pass")


if __name__ == "__main__":
    unittest.main()
