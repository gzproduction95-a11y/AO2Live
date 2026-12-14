from bisect import bisect_left, bisect_right
from dataclasses import dataclass, fields, is_dataclass
from fractions import Fraction
from itertools import groupby
from math import inf
from pathlib import Path
from typing import Optional

Time = Fraction
ZERO = Time()
# Older OMF writers can store the decimal approximation as an exact edit rate.
FRAME_RATES = set(map(Time, ("24000/1001", "24", "25", "2997/100", "30000/1001", "30",
                            "50", "60000/1001", "60")))
DROP_FRAME_RATES = {Time(2997, 100), Time(30000, 1001), Time(60000, 1001)}


def ticks(time, rate):
    """Quantize an absolute boundary to the nearest tick, with ties toward +∞."""
    value = time * rate + Time(1, 2)
    return value.numerator // value.denominator


def automation_points(points, *, stepped=False):
    """Keep one value at a continuous point and the left and right limits at a jump."""
    result = []
    previous = None
    for time, group in groupby(points, key=lambda point: point[0]):
        first = last = next(group)[1]
        for _, value in group:
            last = value
        before = previous if stepped and previous is not None else first
        result.append((time, before))
        if before != last:
            result.append((time, last))
        previous = last
    return result


def automation_value(points, time):
    right = bisect_right(points, (time, inf))
    if right == 0:
        return points[0][1]
    if right == len(points):
        return points[-1][1]
    left_time, left = points[right - 1]
    right_time, next_value = points[right]
    return left + (next_value - left) * float((time - left_time) / (right_time - left_time))


def automation_interval(points, start, end):
    """Clip an ordered envelope while retaining a jump at the end for the left limit."""
    first = bisect_right(points, (start, inf))
    last = bisect_left(points, (end, -inf))
    after = bisect_right(points, (end, inf))
    end_points = points[last:after] or [(end, automation_value(points, end))]
    return [(start, automation_value(points, start)), *points[first:last], *end_points]


@dataclass(frozen=True)
class Timecode:
    frames: int
    rate: Time
    nominal: int
    drop: bool
    position: Time = ZERO

    @property
    def time(self):
        return self.frames / self.rate

    @property
    def day_duration(self):
        minutes = 24 * 60
        skipped = self.nominal // 15 * (minutes - minutes // 10) if self.drop else 0
        return Time(minutes * 60 * self.nominal - skipped, self.rate)

    @property
    def label(self):
        display = self.frames
        separator = ":"
        if self.drop:
            separator = ";"
            skipped = self.nominal // 15
            minute = self.nominal * 60 - skipped
            blocks, remainder = divmod(display, minute * 10 + skipped)
            display += skipped * (9 * blocks + max(0, (remainder - skipped) // minute))
        seconds, frame = divmod(display, self.nominal)
        minutes, second = divmod(seconds, 60)
        hour, minute = divmod(minutes, 60)
        return f"{hour % 24:02d}:{minute:02d}:{second:02d}{separator}{frame:02d}"

    @classmethod
    def parse(cls, text, rate):
        import re

        match = re.fullmatch(r"(\d{2}):(\d{2}):(\d{2})([:;])(\d{2})", text)
        if not match or rate not in FRAME_RATES:
            raise ValueError(f"Invalid SMPTE timecode or frame rate: {text} ({rate})")
        h, m, s, separator, f = match.groups()
        h, m, s, f = map(int, (h, m, s, f))
        nominal = round(rate)
        drop = separator == ";"
        if h >= 24 or m >= 60 or s >= 60 or f >= nominal:
            raise ValueError(f"Invalid SMPTE timecode: {text}")
        dropped = 0
        if drop:
            if rate not in DROP_FRAME_RATES:
                raise ValueError("Drop-frame timecode requires 29.97 or 59.94 fps.")
            per_minute = nominal // 15
            if m % 10 and s == 0 and f < per_minute:
                raise ValueError(f"Skipped drop-frame label: {text}")
            minutes = 60 * h + m
            dropped = per_minute * (minutes - minutes // 10)
        return cls(((60 * h + m) * 60 + s) * nominal + f - dropped, rate, nominal, drop)


@dataclass(frozen=True)
class Source:
    id: str
    name: str
    path: Optional[Path]
    original: Optional[str]
    embedded: bool
    channel: int = -1
    channel_sources: tuple = ()
    sample_rate: Optional[int] = None
    bit_depth: Optional[int] = None
    channels: Optional[int] = None
    duration: Optional[Time] = None
    channel_layout: Optional[str] = None
    timecode: Optional[Timecode] = None
    audio_stream: int = 0  # Zero-based index among the file's audio streams.


@dataclass(frozen=True)
class Clip:
    id: str
    source: str
    start: Time
    offset: Time
    length: Time
    gain: float
    fade_in: Time
    fade_out: Time
    fade_in_offset: Time
    fade_out_offset: Time
    envelope: tuple = ()
    name: Optional[str] = None

    @property
    def end(self):
        return self.start + self.length


@dataclass(frozen=True)
class Track:
    id: str
    name: str
    clips: tuple
    channels: Optional[int]
    volume: Optional[float] = None
    pan: Optional[float] = None
    mute: Optional[bool] = None
    volume_envelope: tuple = ()  # Absolute timeline seconds and linear amplitudes.
    pan_envelope: tuple = ()  # Absolute timeline seconds and linear positions from -1 to 1.


@dataclass(frozen=True)
class Shot:
    path: Optional[Path]
    name: str
    start: Time
    offset: Time
    length: Time
    embedded: bool = False
    timecode: Optional[Timecode] = None


@dataclass(frozen=True)
class Timeline:
    name: str
    format: str
    version: Optional[str]
    start: Time
    end: Time
    timecode: Optional[Timecode]
    source_rate: Optional[int]
    frame_rate: Optional[Time]
    tracks: tuple
    sources: dict
    shots: tuple
    warnings: tuple
    unresolved: tuple
    issues: tuple = ()


def json_value(value):
    if isinstance(value, (Fraction, Path)):
        return str(value)
    if is_dataclass(value):
        return {field.name: json_value(getattr(value, field.name)) for field in fields(value)}
    if isinstance(value, dict):
        return {key: json_value(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [json_value(item) for item in value]
    return value
