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


def probe(path):
    result = command(["ffprobe", "-v", "error", "-protocol_whitelist", "file",
                      "-show_streams", "-show_format", "-of", "json", str(path)])
    return json.loads(result.stdout)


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

    def _matches_audio(self, candidate, expected):
        if candidate not in self.audio_formats:
            try:
                stream = next((item for item in probe(candidate).get("streams", ())
                               if item["codec_type"] == "audio"), {})
                rate = int(stream.get("sample_rate") or 0)
                count = None
                codec = stream.get("codec_name", "")
                if rate and (codec.startswith("pcm_") or codec == "flac"):
                    length = duration(stream)
                    if length is not None and (length * rate).denominator == 1:
                        count = int(length * rate)
                self.audio_formats[candidate] = {
                    "channels": int(stream.get("channels") or 0),
                    "sample_rate": rate,
                    "bit_depth": int(stream.get("bits_per_raw_sample") or stream.get("bits_per_sample") or 0),
                    "sample_frames": count,
                }
            except (ConversionError, KeyError, ValueError, TypeError):
                self.audio_formats[candidate] = {}
        actual = self.audio_formats[candidate]
        return all(not actual.get(key) or actual[key] == value for key, value in expected.items())

    def resolve(self, locators, fallback, kind="audio", expected=None):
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
        if label in self.overrides:
            override = self.overrides[label]
            if not override.is_file():
                raise ConversionError(f"Relink override does not exist: {override}")
            return override
        direct = set()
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
        if len(direct) == 1:
            return direct.pop()
        if not direct:
            if self.index is None:
                self._build_index()
            names = names or {name_key(Path(fallback).name)}
            direct = {candidate.resolve() for name in names for candidate in self.index.get(name, ())
                      if candidate.is_file()}
        if direct and expected and kind == "audio":
            possible = {candidate for candidate in direct if self._matches_audio(candidate, expected)}
            if len(possible) == 1:
                candidate = possible.pop()
                if len(direct) == 1 or all(self.audio_formats[candidate].get(key) == value
                                           for key, value in expected.items()):
                    return candidate
            elif not possible:
                self.unresolved[kind, label] = {
                    "kind": kind, "locator": label, "status": "mismatched",
                    "error": "Same-name audio does not match the format or sample count declared by the source.",
                    "candidates": sorted(map(str, direct)), "expected": expected,
                    "candidate_formats": {str(candidate): self.audio_formats[candidate] for candidate in sorted(direct)},
                }
                return None
        elif len(direct) == 1:
            return direct.pop()
        self.unresolved[kind, label] = {"kind": kind, "locator": label, "status": "ambiguous" if direct else "missing",
                                  "candidates": sorted(map(str, direct))}
        return None
