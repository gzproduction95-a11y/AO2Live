import json
import os
from pathlib import Path
import re
import subprocess
import unicodedata
from urllib.parse import unquote, urlsplit

from .timeline import Time


class ConversionError(Exception):
    pass


def command(args):
    try:
        return subprocess.run(args, check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    except FileNotFoundError as exc:
        raise ConversionError(f"Required tool is missing: {args[0]}") from exc
    except subprocess.CalledProcessError as exc:
        detail = exc.stderr.decode(errors="replace").strip()[-1600:]
        raise ConversionError(f"{args[0]} failed: {detail}") from exc


def ffmpeg(*args):
    return command(["ffmpeg", "-hide_banner", "-nostdin", "-v", "error", "-xerror", "-n", *map(str, args)])


def probe(path, *, cache=None):
    if cache is not None and path in cache:
        return cache[path]
    result = command(["ffprobe", "-v", "error", "-protocol_whitelist", "file",
                      "-show_streams", "-show_format", "-of", "json", str(path)])
    data = json.loads(result.stdout)
    if cache is not None:
        cache[path] = data
    return data


def audio_stream(data, ordinal=0):
    """Select the same zero-based audio ordinal as FFmpeg's 0:a:<ordinal>."""
    for index, stream in enumerate(item for item in data.get("streams", ()) if item.get("codec_type") == "audio"):
        if index == ordinal:
            return stream
    return None


def stream_start(stream):
    if stream.get("start_pts") not in (None, "N/A") and stream.get("time_base"):
        return int(stream["start_pts"]) * Time(stream["time_base"])
    if stream.get("start_time") not in (None, "N/A"):
        return Time(stream["start_time"])
    return None


def duration(stream):
    if stream.get("duration_ts") not in (None, "N/A") and stream.get("time_base"):
        return int(stream["duration_ts"]) * Time(stream["time_base"])
    if stream.get("duration") not in (None, "N/A"):
        return Time(stream["duration"])
    return None


def safe_name(name):
    cleaned = re.sub(r'[\x00-\x1f<>:"/\\|?*]', "_", name).strip(" .")[:56]
    return cleaned or "Untitled"


def name_key(name):
    return unicodedata.normalize("NFC", name).casefold()


class Relinker:
    def __init__(self, project, roots, overrides, recursive):
        self.roots = tuple(dict.fromkeys([project.parent, *roots]))
        self.overrides = overrides
        self.recursive = recursive
        self.index = None
        self.unresolved = {}
        self.probes = {}
        self.audio_formats = {}

    def _build_index(self):
        self.index = {}
        visited = 0
        for root in self.roots:
            for directory, folders, files in os.walk(root, followlinks=False):
                folders[:] = [name for name in folders if self.recursive and not name.startswith(".")]
                visited += len(files) + 1
                if visited > 100000:
                    raise ConversionError("Media search exceeded 100,000 entries. Select a narrower folder.")
                for name in files:
                    self.index.setdefault(name_key(name), []).append(Path(directory) / name)

    def _audio_format(self, candidate, ordinal):
        key = candidate, ordinal
        if key not in self.audio_formats:
            try:
                stream = audio_stream(probe(candidate, cache=self.probes), ordinal) or {}
                rate = int(stream.get("sample_rate") or 0)
                count = None
                codec = stream.get("codec_name", "")
                length = duration(stream)
                start = stream_start(stream)
                if (rate and length is not None and (codec.startswith("pcm_") or codec == "flac")
                        and (length * rate).denominator == 1):
                    count = int(length * rate)
                self.audio_formats[key] = {
                    "channels": int(stream.get("channels") or 0),
                    "sample_rate": rate,
                    "bit_depth": int(stream.get("bits_per_raw_sample") or stream.get("bits_per_sample") or 0),
                    "sample_frames": count,
                    "start": str(start) if start is not None else None,
                    "duration": str(length) if length is not None else None,
                }
            except (ConversionError, KeyError, ValueError, TypeError, ZeroDivisionError):
                self.audio_formats[key] = {}
        return self.audio_formats[key]

    def resolve(self, locators, fallback, kind="audio", expected=None, *, audio_stream=None):
        explicit = kind == "audio" and audio_stream is not None
        paths = []
        names = set()
        for raw in locators:
            uri = urlsplit(raw)
            windows_path = re.match(r"^[A-Za-z]:[/\\]", raw)
            location = unquote(raw if not uri.scheme or windows_path else uri.path).replace("\\", "/")
            basename = Path(location).name
            if basename:
                names.add(name_key(basename))
            if (not uri.scheme or windows_path
                    or (uri.scheme == "file" and uri.netloc in ("", "localhost"))):
                paths.append(location)
        label = locators[0] if locators else fallback
        direct = set()
        if label in self.overrides:
            override = self.overrides[label]
            if not override.is_file():
                raise ConversionError(f"Relink override does not exist: {override}")
            if not explicit:
                return override
            direct.add(override)
            paths.clear()
        for raw in paths:
            candidate = Path(raw)
            if candidate.is_absolute():
                if candidate.is_file():
                    direct.add(candidate.resolve())
            elif not re.match(r"^[A-Za-z]:", raw):
                for root in self.roots:
                    target = root / candidate
                    if target.is_file():
                        direct.add(target.resolve())
        if len(direct) == 1 and not explicit:
            return direct.pop()
        if not direct:
            if self.index is None:
                self._build_index()
            names = names or {name_key(Path(fallback).name)}
            direct = {candidate.resolve() for name in names for candidate in self.index.get(name, ())
                      if candidate.is_file()}
        issue_key = (kind, label, audio_stream) if explicit else (kind, label)
        issue = {"kind": kind, "locator": label, "candidates": sorted(map(str, direct))}
        if explicit:
            issue["audio_stream"] = audio_stream
        if direct and kind == "audio" and (expected or explicit):
            expected = {key: str(Time(value)) if key in ("start", "duration") else value
                        for key, value in (expected or {}).items()}
            formats = {candidate: self._audio_format(candidate, audio_stream or 0) for candidate in direct}
            if explicit:
                possible = {candidate for candidate, actual in formats.items()
                            if actual.get("sample_rate") and actual.get("channels")
                            and all(actual.get(key) == value for key, value in expected.items())}
            else:
                possible = {candidate for candidate, actual in formats.items()
                            if all(not actual.get(key) or actual[key] == value for key, value in expected.items())}
            if len(possible) == 1:
                candidate = possible.pop()
                if explicit or len(direct) == 1 or all(formats[candidate].get(key) == value
                                                       for key, value in expected.items()):
                    return candidate
            elif not possible:
                self.unresolved[issue_key] = {
                    **issue, "status": "mismatched", "expected": expected,
                    "error": ("The requested audio stream is absent or does not match the declared format or timing."
                              if explicit else "Same-name audio does not match the format or sample count declared by the source."),
                    "candidate_formats": {str(candidate): formats[candidate] for candidate in sorted(direct)},
                }
                return None
        elif len(direct) == 1:
            return direct.pop()
        self.unresolved[issue_key] = {**issue, "status": "ambiguous" if direct else "missing"}
        return None
