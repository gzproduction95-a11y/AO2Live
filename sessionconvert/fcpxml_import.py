"""Project selection and audio projection for FCPXML interchange documents."""

from __future__ import annotations

from dataclasses import dataclass, replace
from math import isfinite
from pathlib import Path
import re
from urllib.parse import unquote, urlsplit
from xml.etree import ElementTree as ET

from .media import ConversionError, Relinker
from .timeline import DROP_FRAME_RATES, Time, Timecode, ZERO, ticks


STORY = {
    "asset-clip", "audio", "audition", "caption", "clip", "gap", "mc-clip",
    "ref-clip", "spine", "sync-clip", "title", "transition", "video",
}
NESTED_MEDIA = {"mc-clip", "ref-clip", "sync-clip"}
AUDIO_EFFECTS = {
    "adjust-EQ", "adjust-loudness", "adjust-humReduction", "adjust-matchEQ",
    "adjust-noiseReduction", "adjust-panner", "adjust-voiceIsolation", "filter-audio", "mute",
}
DEFAULT_ROLES = {"dialogue", "music", "effects"}
MAX_DEPTH = 80
TIME_VALUE = re.compile(r"^[+-]?\d+(?:/\d+)?s$")


def _time(node, key, default=None):
    value = node.get(key)
    if value is None:
        return default
    if len(value) <= 32 and TIME_VALUE.fullmatch(value):
        try:
            return Time(value[:-1])
        except (ValueError, ZeroDivisionError):
            pass
    raise ConversionError(f"Invalid FCPXML {key} {value!r} on {node.get('name', node.tag)!r}.")


def _number(value):
    return int(value) if value and value.isascii() and value.isdecimal() and len(value) <= 8 else None


def _enabled(node):
    return node.get("enabled", "1") != "0" and node.get("active", "1") != "0"


def _source_audio(asset):
    if asset is None:
        return True  # An unknown reference needs a diagnostic.
    return (asset.get("hasAudio") == "1" or
            (asset.get("hasAudio") != "0" and bool(_number(asset.get("audioSources")) or
                                                    _number(asset.get("audioChannels")))))


def _components(node):
    return tuple(child for child in node if child.tag in ("audio-channel-source", "audio-source"))


def _asset_audio(node, asset, components):
    if components:
        return any(map(_enabled, components))
    if asset is not None and asset.get("hasAudio") is None and node.get("audioRole"):
        return True
    return _source_audio(asset)


def _duration(node, resources):
    value = _time(node, "duration")
    if value is None and node.tag == "asset-clip":
        asset = resources.get(node.get("ref"))
        if asset is not None:
            value = _time(asset, "duration")
    if value is not None and value < ZERO:
        raise ConversionError(f"Negative FCPXML duration on {node.get('name', node.tag)!r}.")
    return value


def _document(path):
    path = Path(path)
    if path.suffix.lower() == ".fcpxmld":
        path = path / "Info.fcpxml"
    try:
        root = ET.parse(path).getroot()
    except (OSError, ET.ParseError, ValueError) as exc:
        raise ConversionError(f"Cannot read FCPXML document {path}: {exc}") from exc
    if root.tag != "fcpxml":
        raise ConversionError(f"Expected an FCPXML document; found {root.tag!r} in {path.name}.")
    resources = {}
    for item in root.findall("resources/*"):
        if resource_id := item.get("id"):
            if resource_id in resources:
                raise ConversionError(f"Duplicate FCPXML resource ID: {resource_id}.")
            resources[resource_id] = item
    projects = []

    for child in root:
        if child.tag == "project":
            projects.append((f"project-{len(projects) + 1}", None, child))
        events = child.findall("event") if child.tag == "library" else (child,) if child.tag == "event" else ()
        for event in events:
            for project in event.findall("project"):
                projects.append((f"project-{len(projects) + 1}", event.get("name"), project))
    return path, root.get("version"), resources, projects


def _sequence(project):
    sequence = project.find("sequence")
    if sequence is None or sequence.find("spine") is None:
        raise ConversionError(f"FCPXML project {project.get('name', 'Untitled')!r} has no timeline spine.")
    return sequence


def _sequence_duration(sequence, resources):
    declared = _duration(sequence, resources)
    if declared is not None:
        return declared
    start = end = _time(sequence, "tcStart", ZERO)
    for item in sequence.find("spine"):
        if item.tag in STORY:
            position = _time(item, "offset", end)
            end = max(end, position + (_duration(item, resources) or ZERO))
    return end - start


def list_fcpxml_projects(path):
    """List projects by document order, keeping same-name projects distinguishable."""
    _, _, resources, projects = _document(path)
    return [{"id": project_id, "name": project.get("name") or "Untitled", "event": event,
             "duration": _sequence_duration(_sequence(project), resources)}
            for project_id, event, project in projects]


def read_fcpxml(path, project_id=None, relinker=None):
    """Read one timeline using the importer's common interchange manifest."""
    path, version, resources, projects = _document(path)
    if not projects:
        raise ConversionError("FCPXML has no timeline project. Select a timeline in the editor and export XML again.")
    if project_id is None and len(projects) != 1:
        raise ConversionError("FCPXML contains multiple timeline projects; select one before conversion.")
    for candidate_id, event, project in projects:
        if project_id is None or candidate_id == project_id:
            resolve = relinker if relinker is not None else Relinker(path, (), {}, True)
            return _Reader(resources, resolve).read(version, candidate_id, event, project)
    raise ConversionError(f"Unknown FCPXML timeline project ID: {project_id!r}.")


@dataclass(frozen=True)
class _Context:
    origin: Time
    lower: Time
    upper: Time | None = None
    lanes: tuple = ()
    name: str | None = None
    adjustments: tuple = ()
    components: tuple = ()

    def window(self, start, end):
        return max(start, self.lower), min(end, self.upper) if self.upper is not None else end


class _Reader:
    def __init__(self, resources, relinker):
        self.resources = resources
        self.relinker = relinker
        self.sources = []
        self.source_index = {}
        self.audio = []
        self.issues = []
        self.warnings = []
        self.rate = None
        self.drop = False

    def issue(self, severity, status, name, position, reason):
        issue = {"kind": "audio", "severity": severity, "status": status, "clip": name,
                 "position": position, "reason": reason, "error": reason}
        if self.rate:
            issue["timecode"] = Timecode(ticks(position, self.rate), self.rate, round(self.rate), self.drop).label
        if issue not in self.issues:
            self.issues.append(issue)

    def read(self, version, project_id, event, project):
        sequence = _sequence(project)
        start = _time(sequence, "tcStart", ZERO)
        end = start + _sequence_duration(sequence, self.resources)
        format_node = self.resources.get(sequence.get("format"))
        frame_duration = _time(format_node, "frameDuration") if format_node is not None else None
        if not frame_duration and format_node is not None:
            name_rate = re.search(r"p(2398|2997|5994|24|25|30|50|60)$", format_node.get("name", ""))
            if name_rate:
                token = name_rate[1]
                frame_duration = {"2398": Time(1001, 24000), "2997": Time(1001, 30000),
                                  "5994": Time(1001, 60000)}.get(token, Time(1, int(token)))
        self.rate = 1 / frame_duration if frame_duration and frame_duration > ZERO else None
        if self.rate is not None and round(self.rate) < 1:
            raise ConversionError(f"Invalid FCPXML project frame duration: {frame_duration}s.")
        self.drop = sequence.get("tcFormat") == "DF" and self.rate in DROP_FRAME_RATES
        if sequence.get("tcFormat") == "DF" and not self.drop:
            self.warnings.append("FCPXML drop-frame timecode requires a 29.97 or 59.94 fps project format.")
        timecode = None
        if self.rate:
            frames = ticks(start, self.rate)
            timecode = dict(frames=frames, rate=self.rate, nominal=round(self.rate), drop=self.drop, position=start)
        self.children(sequence.find("spine"), _Context(ZERO, start), depth=0, cursor=start)
        tracks = self.tracks()
        if not tracks and not self.issues:
            self.issue("blocking", "no_audio", project.get("name") or "Untitled", start,
                       "The selected timeline contains no enabled audio components.")
        end = max([end, *(item[2]["time"] + item[2]["duration"] for item in self.audio)])
        return dict(name=project.get("name") or "Untitled", version=version, start=start, end=end,
                    project_id=project_id, event=event, time_reference=timecode,
                    video={"rate": self.rate}, sources=self.sources, tracks=tracks,
                    issues=self.issues, warnings=self.warnings)

    def tracks(self):
        observed_roles = {role.casefold() for role, _, _ in self.audio if role}
        generic_only = len(observed_roles) <= 1 and observed_roles.issubset(DEFAULT_ROLES)
        roles = {}
        lane_names = {}
        for role, lanes, clip in self.audio:
            if role and not generic_only:
                key = ("role", role)
                name = " · ".join(role.split("."))
                basis = "role"
            else:
                key = ("storyline", lanes)
                name = lane_names.setdefault(lanes, f"Unassigned {len(lane_names) + 1:02d}")
                basis = "storyline"
            track = roles.setdefault(key, dict(name=name, role=role if basis == "role" else None,
                                               grouping=basis, lanes=lanes if basis == "storyline" else (), clips=[]))
            track["clips"].append(clip)
        for track in roles.values():
            track["clips"].sort(key=lambda clip: clip["time"])
        if lane_names:
            self.warnings.append("Unassigned audio groups were inferred from FCPXML storyline positions.")
        return list(roles.values())

    def children(self, node, context, depth, cursor=None):
        if depth > MAX_DEPTH:
            raise ConversionError("FCPXML storyline exceeds the supported nesting depth.")
        items = [item for item in node if item.tag in STORY]
        if node.tag == "audition":
            items = items[:1]  # The active choice precedes the alternatives.
        for item in items:
            position = self.walk(item, context, depth, cursor)
            if cursor is not None and position is not None:
                cursor = max(cursor, position)

    def walk(self, node, context, depth, cursor):
        tag = node.tag
        offset = _time(node, "offset", cursor if cursor is not None else ZERO)
        position = context.origin + offset
        length = _duration(node, self.resources)
        if tag != "spine" and length is None and tag != "audition":
            if _enabled(node) and self.possible_audio(node):
                self.issue("blocking", "missing_duration", node.get("name", tag), position,
                           "Audio edit duration is missing. Re-export the selected timeline.")
            return offset
        if not _enabled(node):
            return offset + (length or ZERO)
        source_start = _time(node, "start", ZERO)
        origin = position - source_start
        lane = node.get("lane", "0")
        anchored = lane != "0"
        lanes = context.lanes + (lane,) if anchored else context.lanes
        asset = self.resources.get(node.get("ref"))
        name = (node.get("name") or (context.name if not anchored else None) or
                (asset.get("name") if asset is not None else None) or node.get("ref") or tag)
        if tag == "spine":
            self.children(node, replace(context, origin=origin, lanes=lanes), depth + 1, cursor=ZERO)
            return offset
        if tag == "audition":
            self.children(node, replace(context, origin=origin, lanes=lanes, name=name), depth + 1)
            return offset + (length or ZERO)
        audio_start = _time(node, "audioStart", source_start)
        audio_end = audio_start + _time(node, "audioDuration", length)
        if audio_end < audio_start:
            raise ConversionError(f"Negative FCPXML audioDuration on {name!r}.")
        own_start, own_end = origin + audio_start, origin + audio_end
        left, right = context.window(own_start, own_end)
        conform = node.find("conform-rate")
        retimed = node.find("timeMap") is not None or (conform is not None and conform.get("scaleEnabled", "1") != "0")
        if retimed and self.possible_audio(node):
            self.issue("blocking", "retiming", name, left,
                       "Audio timing may change in this edit. Render or flatten the edit in the source editor.")
            return offset + length
        if tag in NESTED_MEDIA and left < right and self.possible_audio(node, include_anchors=False):
            self.issue("blocking", "nested_audio", name, left,
                       f"Audio in a {tag} needs to be flattened or rendered in the source editor.")
        elif tag == "transition" and left < right and any(map(_enabled, node.findall("filter-audio"))):
            self.issue("dry_audio", "audio_transition", name, left,
                       "Audio transition is unsupported. Render it in the source editor to retain the crossfade.")
        components = tuple((component, origin) for component in _components(node))
        contains_audio = tag == "audio" or (tag == "asset-clip" and _asset_audio(node, asset, _components(node)))
        adjustments = () if anchored else context.adjustments
        if tag in ("clip", "audio", "asset-clip"):
            adjustments += ((node, own_start, own_end),)
        if contains_audio and node.get("srcEnable") not in ("video", "none") and left < right:
            self.emit(node, asset, name, origin, audio_start, audio_end, context, lanes, adjustments,
                      components or (context.components if not anchored else ()))
        if tag in NESTED_MEDIA:
            items = [item for item in node if item.tag in STORY and item.get("lane", "0") != "0"]
        else:
            items = [item for item in node if item.tag in STORY]
        contained = [item for item in items if item.get("lane", "0") == "0" and self.possible_audio(item)]
        child_components = components if tag == "clip" else ()
        if child_components and (len(contained) != 1 or contained[0].tag not in ("audio", "asset-clip")):
            if contained and left < right:
                self.issue("blocking", "channel_mapping", name, left,
                           "Cannot map this clip's channel components to its contained audio. Flatten the clip first.")
            child_components = ()
        if depth >= MAX_DEPTH and items:
            raise ConversionError("FCPXML storyline exceeds the supported nesting depth.")
        for item in items:
            anchored_child = item.get("lane", "0") != "0"
            child_context = replace(context, origin=origin, lanes=lanes, name=None,
                                    adjustments=(), components=())
            if not anchored_child and tag == "clip":
                child_context = replace(child_context, lower=left, upper=right, name=node.get("name") or context.name,
                                        adjustments=adjustments, components=child_components)
            self.walk(item, child_context, depth + 1, None)
        return offset + length

    def possible_audio(self, node, visited=frozenset(), depth=0, *, include_anchors=True):
        """Identify provably picture-only structures without collecting unselected media."""
        if depth > MAX_DEPTH:
            return True
        if not _enabled(node):
            return False
        tag = node.tag
        ref = node.get("ref")
        source_enabled = node.get("srcEnable") not in ("video", "none")
        if tag == "audio" and source_enabled:
            return True
        if tag == "asset-clip" and source_enabled and _asset_audio(node, self.resources.get(ref), _components(node)):
            return True
        if tag in NESTED_MEDIA and source_enabled and ref:
            resource = self.resources.get(ref)
            if resource is None or ref in visited or not len(resource):
                return True
            if self.possible_audio(resource, visited | {ref}, depth + 1):
                return True
        if tag in ("ref-clip", "mc-clip") and source_enabled and not ref:
            return True
        return any(self.possible_audio(child, visited, depth + 1) for child in node
                   if (child.tag in STORY or child.tag in ("sequence", "multicam", "mc-angle"))
                   and (include_anchors or child.get("lane", "0") == "0"))

    def emit(self, node, asset, name, origin, start, end, context, lanes, adjustments, components):
        position = max(context.lower, origin + start)
        if asset is None or asset.tag != "asset":
            self.issue("blocking", "missing_asset", name, position,
                       f"Audio source {node.get('ref', '(no reference)')!r} is not a file asset. Render the edit first.")
            return
        if components and not any(_enabled(component) for component, _ in components):
            return
        original = [media.get("src") for media in asset.findall("media-rep")
                    if media.get("kind") == "original-media" and media.get("src")]
        if not original and asset.get("src"):
            original.append(asset.get("src"))
        if not original:
            self.issue("blocking", "missing_original", name, position,
                       "Audio asset has no original-media locator. Relink the original in the source editor and re-export.")
            return
        proxies = set(media.get("src") for media in asset.findall("media-rep[@kind='proxy-media']")) - {None, *original}
        proxy_paths = {self.local_path(locator) for locator in proxies}
        asset_start = _time(asset, "start", ZERO)
        declared_streams = _number(asset.get("audioSources"))
        separate_channels = _number(asset.get("audioChannels")) if declared_streams in (None, 1) else None
        role = node.get("audioRole") or node.get("audio-role") or node.get("role") or asset.get("audioRole")
        display_name = name if name != node.get("ref") else unquote(Path(urlsplit(original[0]).path).name) or name
        source_name = asset.get("name") or unquote(Path(urlsplit(original[0]).path).name) or display_name
        for component, component_origin in (components or ((node, origin),)):
            if not _enabled(component):
                continue
            component_start = start
            component_end = end
            effects = adjustments
            if component is not node:
                component_start = _time(component, "start", origin + start - component_origin) + component_origin - origin
                component_duration = _time(component, "duration", end - component_start)
                component_end = component_start + component_duration
                effects += ((component, origin + component_start, origin + component_end),)
            left, right = context.window(origin + max(start, component_start), origin + min(end, component_end))
            if left >= right:
                continue
            xml_stream = component.get("srcID", node.get("srcID"))
            stream = _number(xml_stream) if xml_stream is not None else 1
            channels = self.channels(component.get("srcCh") or node.get("srcCh"))
            if (not stream or channels is None or (declared_streams and stream > declared_streams) or
                    (xml_stream is None and declared_streams and declared_streams > 1) or
                    (separate_channels and channels and max(channels) >= separate_channels)):
                self.issue("blocking", "channel_mapping", display_name, left,
                           "Audio stream or channel selection is ambiguous or invalid. Export discrete audio or flatten the clip.")
                continue
            source_offset = left - origin - asset_start
            if source_offset < ZERO:
                self.issue("blocking", "source_range", display_name, left,
                           "The audio edit starts before the original recording. Check the edit and export it again.")
                continue
            out_channels = tuple(part.strip() for part in (component.get("outCh") or node.get("outCh", "")).split(","))
            if out_channels not in (("",), ("X",), ("L", "R")):
                self.issue("dry_audio", "audio_routing", display_name, left,
                           "Explicit audio output-channel routing could not be reproduced.")
            expected = {"channels": separate_channels} if separate_channels else {}
            if sample_rate := _number(asset.get("audioRate")):
                expected["sample_rate"] = sample_rate
            source = self.source(original, source_name, stream - 1, xml_stream is not None, declared_streams,
                                 channels, expected)
            picked_path = self.sources[source]["path"]
            if picked_path and Path(picked_path).resolve() in proxy_paths:
                self.issue("blocking", "proxy_only", display_name, left,
                           "Relinking found a declared proxy, but the original recording is missing. Relink the original media.")
                continue
            gain, fade_in, fade_out, fade_in_offset, fade_out_offset = self.effects(effects, display_name, left, right)
            clip = dict(source=source, name=display_name, time=left, offset=source_offset, duration=right - left,
                        gain=gain, fade_in=fade_in, fade_out=fade_out, fade_in_offset=fade_in_offset,
                        fade_out_offset=fade_out_offset, role=component.get("role") or role)
            self.audio.append((clip["role"], lanes, clip))

    def local_path(self, locator):
        parsed = urlsplit(locator)
        if parsed.scheme not in ("", "file") or parsed.netloc not in ("", "localhost"):
            return None
        path = Path(unquote(parsed.path if parsed.scheme else locator))
        return (self.relinker.roots[0] / path).resolve()

    @staticmethod
    def channels(selection):
        if not selection:
            return ()
        numbers = tuple(_number(part.strip()) for part in selection.split(","))
        if not all(numbers) or len(numbers) > 32 or len(set(numbers)) != len(numbers):
            return None
        return tuple(channel - 1 for channel in numbers)

    def source(self, original, name, stream, explicit, declared, channels, expected):
        key = (tuple(original), stream, explicit, declared, channels, tuple(expected.items()))
        if key in self.source_index:
            return self.source_index[key]
        channel = channels[0] if len(channels) == 1 else -1
        if len(channels) > 1:
            group = tuple(self.source(original, name, stream, explicit, declared, (index,), expected) for index in channels)
            path = self.sources[group[0]]["path"]
        else:
            group = ()
            path = self.relinker.resolve(original, name, expected=expected, audio_stream=stream if explicit else None)
        index = len(self.sources)
        self.sources.append(dict(name=name, original=original[0], path=str(path) if path else None,
                                 channel=channel, channels=group, audio_stream=stream,
                                 expected_channels=expected.get("channels") if not channels else len(channels),
                                 explicit_audio_stream=explicit, declared_audio_streams=declared))
        self.source_index[key] = index
        return index

    def effects(self, adjustments, name, left, right):
        gain = 1.0
        fades = {"fadeIn": [], "fadeOut": []}
        for owner, origin, end in adjustments:
            for effect in owner:
                if effect.tag in AUDIO_EFFECTS and _enabled(effect):
                    self.issue("dry_audio", "audio_effect", name, left, f"Audio adjustment {effect.tag!r} is unsupported.")
            volume = owner.find("adjust-volume")
            if volume is None or not _enabled(volume):
                continue
            amount_param = volume.find("param[@name='amount']")
            amount = amount_param.get("value") if amount_param is not None else None
            amount = (amount or volume.get("amount") or "0dB").strip().lower().removesuffix("db")
            try:
                db = float(amount.replace("−", "-"))
                scale = 10 ** (db / 20)
                if not isfinite(scale) or not isfinite(gain * scale):
                    raise ValueError
                gain *= scale
            except (ValueError, OverflowError):
                self.issue("dry_audio", "volume_value", name, left, "Clip gain could not be interpreted.")
            if volume.find(".//keyframeAnimation") is not None:
                self.issue("dry_audio", "volume_animation", name, left, "Volume automation could not be reproduced.")
            for tag, edge in (("fadeIn", left - origin), ("fadeOut", end - right)):
                for fade in volume.iter(tag):
                    length = _time(fade, "duration", ZERO)
                    if length and (fade.get("type") != "linear" or length < ZERO or edge < ZERO):
                        self.issue("dry_audio", "fade_shape", name, left,
                                   "Only linear volume fades at the edge of the clip can be reproduced.")
                    elif length > edge:
                        fades[tag].append((length, edge))
        for tag, values in fades.items():
            if len(values) > 1:
                self.issue("dry_audio", "layered_fades", name, left, "Layered volume fades could not be reproduced.")
                fades[tag] = []
        fade_in, offset_in = next(iter(fades["fadeIn"]), (ZERO, ZERO))
        fade_out, offset_out = next(iter(fades["fadeOut"]), (ZERO, ZERO))
        return gain, fade_in, fade_out, offset_in, offset_out
