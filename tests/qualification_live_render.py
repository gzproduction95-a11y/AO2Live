"""Compare the numbered AV test fixture with a Live Main audio/video render."""

import argparse
from array import array
from fractions import Fraction
import json
from pathlib import Path
import sys

from sessionconvert.media import command, probe


def decode(path, stream, *output):
    return command(["ffmpeg", "-v", "error", "-i", str(path), "-map", stream, *output, "pipe:1"]).stdout


def frame_masks(path):
    # Scale both videos to the same canvas and retain just the white frame number.
    data = decode(path, "0:v:0", "-vf", "scale=320:180:flags=bilinear,crop=100:38:94:14,format=gray",
                  "-f", "rawvideo")
    size = 100 * 38
    assert len(data) % size == 0
    threshold = bytes(value >= 190 for value in range(256))
    return [int.from_bytes(data[offset:offset + size].translate(threshold), "little")
            for offset in range(0, len(data), size)]


def check_video(reference, render):
    sources = frame_masks(reference)
    observed = frame_masks(render)
    assert len(sources) == 300 and len(observed) == 360
    for path, rate in ((reference, 25), (render, 30)):
        stream = next(stream for stream in probe(path)["streams"] if stream["codec_type"] == "video")
        assert Fraction(stream["avg_frame_rate"]) == rate and Fraction(stream["start_time"]) == 0, path
    deviations, distances = [], []
    for index, frame in enumerate(observed):
        ranked = sorted(((frame ^ source).bit_count(), number) for number, source in enumerate(sources))
        distance, number = ranked[0]
        assert distance < ranked[1][0], f"Ambiguous frame number for rendered frame {index}"
        distances.append(distance)
        deviations.append(abs(number - Fraction(index * 25, 30)))
    assert max(deviations) <= 1, "Rendered picture exceeded one source frame of error."
    assert max(distances) <= 100, "Rendered frame numbers differ too much from the source."

    colors = decode(render, "0:v:0", "-vf", "scale=320:180,crop=2:2:10:120,format=rgb24", "-f", "rawvideo")
    changes = []
    previous = None
    for index in range(len(observed)):
        rgb = colors[index * 12:index * 12 + 3]
        dominant = "RGB"[max(range(3), key=rgb.__getitem__)]
        if dominant != previous:
            changes.append((index, str(Fraction(index, 30)), dominant))
            previous = dominant
    assert changes == [(0, "0", "R"), (120, "4", "G"), (240, "8", "B")], changes
    return {"source_frames": len(sources), "rendered_frames": len(observed), "rendered_frame_rate": 30,
            "maximum_source_frame_error": str(max(deviations)), "picture_changes": changes}


def read_audio(path, channels):
    stream = probe(path)["streams"][0]
    assert (int(stream["sample_rate"]), int(stream["channels"])) == (48000, channels), path
    data = array("f")
    data.frombytes(decode(path, "0:a:0", "-f", "f32le"))
    if sys.byteorder != "little":
        data.byteswap()
    assert len(data) == 576000 * channels, path
    return data


def check_audio(stems, render):
    mono, = stems.glob("01_*.wav")
    stereo, = stems.glob("02_*.wav")
    center = read_audio(mono, 1)
    sides = read_audio(stereo, 2)
    main = read_audio(render, 2)
    result = {}
    for index, channel in enumerate(("left", "right")):
        output = main[index::2]
        residual = max(abs(actual - (mono_sample + side_sample)) for actual, mono_sample, side_sample in
                       zip(output, center, sides[index::2]))
        peak = max(map(abs, output))
        assert residual == 0.0, f"Rendered {channel} samples differ from the summed stems."
        assert 0 < peak < 1, f"Rendered {channel} was silent or clipped."
        result[channel] = {"samples": len(output), "peak_linear": peak, "max_sample_error": residual}
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("reference", type=Path, help="Numbered 25 fps reference video collected in the generated project")
    parser.add_argument("stems", type=Path, help="Matching converter WAV stem output directory")
    parser.add_argument("video", type=Path, help="30 fps video exported in Live")
    parser.add_argument("wav", type=Path, help="WAV exported from Live Main with the picture")
    args = parser.parse_args()
    report = {"video": check_video(args.reference, args.video), "audio": check_audio(args.stems, args.wav),
              "checked_live_render": True, "checked_floating_video_window": False}
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
