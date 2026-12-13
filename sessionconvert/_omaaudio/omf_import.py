#!/usr/bin/env python3
"""Read an OMF 2.x interchange file into the session-import manifest.

Adapted from OmaAudio 0.2.0-beta.1 (MIT). The caller owns the scratch directory
and receives source and timeline positions as rational seconds.

Written from the OMF Interchange Specification 2.1 (Avid, 1997) and the Bento
container layout (Apple, Bento 1.0d5): a label at the end of the file locates a
table of contents that lists every object's properties and where each value's
bytes are. Object references are 4-byte keys resolved through a per-value
reference list. Audio and direct cuts to external or embedded video are read.
"""
from bisect import bisect_right
from contextlib import contextmanager
from fractions import Fraction
from itertools import accumulate
from pathlib import Path
from tempfile import TemporaryDirectory
import os
import struct
import wave

from ..media import ConversionError, ffmpeg
from ..timeline import DROP_FRAME_RATES, FRAME_RATES, ZERO, automation_interval, automation_points
from ..video import check_video, picture

MAX_CLIPS = 100000
MAX_SOURCES = 10000
MAX_TRACKS = 256
MAX_OBJECTS = 2_000_000
MAX_TOC = 256 * 1024 * 1024
MAX_VALUE = 4 * 1024**3
MAGIC = b"\xa4CM\xa5Hdr\xd7"
LABEL_SIZE = 24

# Bento TOC codes and standard ids.
NEW_OBJECT, NEW_PROPERTY, NEW_TYPE, EXPLICIT_GEN = 1, 2, 3, 4
OFFSET4_LEN4, CONT_OFFSET4_LEN4, OFFSET8_LEN4, CONT_OFFSET8_LEN4 = 5, 6, 7, 8
IMMEDIATE0, IMMEDIATE4, CONT_IMMEDIATE4 = 9, 13, 14
REFERENCE_LIST_ID, END_OF_BUFFER, NOOP = 15, 24, 0xFF
PROP_GLOBAL_TYPE_NAME, PROP_GLOBAL_PROPERTY_NAME, PROP_OBJ_REFERENCES = 23, 24, 31

DISSOLVES = {"omfi:effect:SimpleMonoAudioDissolve", "omfi:effect:SimpleStereoAudioDissolve",
             "omfi:effect:MonoAudioDissolve", "omfi:effect:StereoAudioDissolve"}
MONO_GAIN = "omfi:effect:MonoAudioGain"
GAINS = {MONO_GAIN, "omfi:effect:StereoAudioGain"}
MONO_PAN = "omfi:effect:MonoAudioPan"
AUDITION_WRITER = "Adobe Audition OMFsession OMF Converter"
MONO_SOUND, STEREO_SOUND = "omfi:data:Sound", "omfi:data:StereoSound"
SOUND = {MONO_SOUND, STEREO_SOUND}
PICTURE = "omfi:data:Picture"
TIMECODE = "omfi:data:Timecode"
PICTURE_DESCRIPTORS = {"DIDD", "CDCI", "RGBA", "JPED", "MPGI", "TIFD"}
JPEG_INDEX_TYPES = {"omfi:Position32Array": "I", "omfi:Position64Array": "Q"}
MAX_PICTURE_FRAME = 64 * 1024 * 1024


class ImportFailure(Exception):
    pass


class Value:
    __slots__ = ("type", "segments", "references")

    def __init__(self, type_id, references):
        self.type = type_id
        self.segments = []          # (offset, length) or bytes for immediates
        self.references = references


def segment_boundaries(value):
    return tuple(accumulate((len(s) if isinstance(s, bytes) else s[1] for s in value.segments), initial=0))


def jpeg_image(sample, width, height):
    """Remove optional OMF fill and verify a complete, correctly sized JPEG sample."""
    start = sample.find(b"\xff\xd8")
    end = sample.rfind(b"\xff\xd9") + 2
    if (start < 0 or end <= start + 2 or sample[:start].strip(b"\x00\xff")
            or sample[end:].strip(b"\x00\xff")):
        raise ConversionError("An indexed OMF JPEG frame has invalid boundaries.")
    image = sample[start:end]
    at = 2
    while at + 4 <= len(image) and image[at] == 0xff:
        while at < len(image) and image[at] == 0xff:
            at += 1
        if at + 3 > len(image) or image[at] in (0xda, 0xd9):
            break
        marker = image[at]
        size = int.from_bytes(image[at + 1:at + 3], "big")
        if size < 2 or at + 1 + size > len(image):
            break
        if marker in (0xc0, 0xc1, 0xc2):
            if size < 8 or struct.unpack_from(">BHH", image, at + 3) != (8, height, width):
                raise ConversionError("An OMF JPEG frame does not match its descriptor dimensions or bit depth.")
            return image
        at += 1 + size
    raise ConversionError("An indexed OMF JPEG frame lacks a supported image header.")


class Bento:
    """The container: objects -> property id -> values, and the name tables."""

    def __init__(self, path):
        self.file = open(path, "rb")
        self.size = os.fstat(self.file.fileno()).st_size
        self.objects = {}           # object id -> {property id: Value}
        self.names = {}             # property/type object id -> name
        self.order = "<"
        try:
            self._read()
        except BaseException:
            self.file.close()
            raise

    def close(self):
        self.file.close()

    def _label(self):
        if self.size < LABEL_SIZE:
            raise ImportFailure("This is not an OMF file: it is too small.")
        self.file.seek(self.size - LABEL_SIZE)
        label = self.file.read(LABEL_SIZE)
        if label[:8] != MAGIC:
            # Some writers pad after the label; look back a bounded distance.
            span = min(self.size, 1024 * 1024)
            self.file.seek(self.size - span)
            tail = self.file.read(span)
            at = tail.rfind(MAGIC)
            if at < 0 or at + LABEL_SIZE > len(tail):
                raise ImportFailure("This is not an OMF file: no Bento container label was found.")
            label = tail[at:at + LABEL_SIZE]
        for order in ("<", ">"):
            flags, block, major, _minor, offset, size = struct.unpack(order + "HHHHII", label[8:])
            if major == 2 and block and flags in (0, 0x0101):
                self.order = order
                return block * 1024, offset, size
        raise ImportFailure("This OMF file uses an unsupported container version.")

    def _read(self):
        block, offset, size = self._label()
        if size > MAX_TOC or offset > self.size or size > self.size - offset:
            raise ImportFailure("The OMF table of contents is outside the file.")
        self.file.seek(offset)
        toc = self.file.read(size)
        if len(toc) != size:
            raise ImportFailure("The OMF table of contents is truncated.")
        at = 0

        def code():
            nonlocal at
            while True:
                if at >= len(toc):
                    return None
                value = toc[at]
                at += 1
                if value == END_OF_BUFFER:
                    at = ((at + block - 1) // block) * block
                    continue
                if value == NOOP:
                    continue
                return value

        def dword():
            nonlocal at
            if at + 4 > len(toc):
                raise ImportFailure("The OMF table of contents is truncated.")
            value = struct.unpack_from(self.order + "I", toc, at)[0]
            at += 4
            return value

        def qword():
            nonlocal at
            if at + 8 > len(toc):
                raise ImportFailure("The OMF table of contents is truncated.")
            value = struct.unpack_from(self.order + "Q", toc, at)[0]
            at += 8
            return value

        look = code()
        while look == NEW_OBJECT:
            obj = dword()
            if len(self.objects) >= MAX_OBJECTS:
                raise ImportFailure("The OMF file contains too many objects.")
            properties = self.objects.setdefault(obj, {})
            look = NEW_PROPERTY
            while look == NEW_PROPERTY:
                prop = dword()
                look = NEW_TYPE
                while look == NEW_TYPE:
                    type_id = dword()
                    look = code()
                    references = 0
                    if look == EXPLICIT_GEN:
                        dword()
                        look = code()
                    if look == REFERENCE_LIST_ID:
                        references = dword()
                        look = code()
                    value = Value(type_id, references)
                    while look is not None and OFFSET4_LEN4 <= look <= CONT_IMMEDIATE4:
                        if look in (OFFSET4_LEN4, CONT_OFFSET4_LEN4):
                            start, length = dword(), dword()
                            value.segments.append((start, length))
                        elif look in (OFFSET8_LEN4, CONT_OFFSET8_LEN4):
                            start = qword()
                            length = dword()
                            value.segments.append((start, length))
                        else:
                            length = 0 if look == IMMEDIATE0 else (4 if look in (IMMEDIATE4, CONT_IMMEDIATE4) else look - IMMEDIATE0)
                            if length:
                                if at + 4 > len(toc):
                                    raise ImportFailure("The OMF table of contents is truncated.")
                                value.segments.append(bytes(toc[at:at + length]))
                                at += 4
                        look = code()
                    if prop in (PROP_GLOBAL_PROPERTY_NAME, PROP_GLOBAL_TYPE_NAME):
                        self.names[obj] = self.raw(value)[:4096].split(b"\0", 1)[0].decode("ascii", "replace")
                    else:
                        # A property with several values keeps the first (OMF uses one).
                        properties.setdefault(prop, value)
        if look is not None:
            raise ImportFailure("The OMF table of contents is malformed.")
        self.by_name = {}
        for obj, name in self.names.items():
            self.by_name.setdefault(name, obj)

    def raw(self, value, limit=MAX_VALUE):
        total = sum(len(s) if isinstance(s, bytes) else s[1] for s in value.segments)
        if total > limit:
            raise ImportFailure("An OMF value exceeds the supported size.")
        parts = []
        for segment in value.segments:
            if isinstance(segment, bytes):
                parts.append(segment)
                continue
            start, length = segment
            if start > self.size or length > self.size - start:
                raise ImportFailure("An OMF value lies outside the file.")
            self.file.seek(start)
            data = self.file.read(length)
            if len(data) != length:
                raise ImportFailure("An OMF value is truncated.")
            parts.append(data)
        return b"".join(parts)

    def raw_interval(self, value, boundaries, start, end):
        """Read one indexed frame of a value, including frames split across Bento segments."""
        data = bytearray()
        while start < end:
            index = bisect_right(boundaries, start) - 1
            segment = value.segments[index]
            offset = start - boundaries[index]
            size = min(end, boundaries[index + 1]) - start
            if isinstance(segment, bytes):
                data.extend(segment[offset:offset + size])
            else:
                physical = segment[0] + offset
                if physical > self.size or size > self.size - physical:
                    raise ConversionError("Embedded OMF picture data lies outside its file.")
                self.file.seek(physical)
                part = self.file.read(size)
                if len(part) != size:
                    raise ConversionError("Embedded OMF picture data is truncated.")
                data.extend(part)
            start += size
        return data

    def stream(self, value, target):
        """Copy a large value (embedded audio) without holding it in memory."""
        for segment in value.segments:
            if isinstance(segment, bytes):
                target.write(segment)
                continue
            start, length = segment
            if start > self.size or length > self.size - start:
                raise ImportFailure("Embedded OMF audio lies outside the file.")
            self.file.seek(start)
            while length:
                chunk = self.file.read(min(length, 1024 * 1024))
                if not chunk:
                    raise ImportFailure("Embedded OMF audio is truncated.")
                target.write(chunk)
                length -= len(chunk)

    def reference_map(self, value):
        if not value.references:
            return {}
        holder = self.objects.get(value.references, {})
        listing = holder.get(PROP_OBJ_REFERENCES)
        if listing is None:
            return {}
        data = self.raw(listing, 64 * 1024 * 1024)
        pairs = {}
        for at in range(0, len(data) - 7, 8):
            key, target = struct.unpack_from(self.order + "II", data, at)
            pairs[key] = target
        return pairs


class Omf:
    """OMF objects addressed by property name, with byte order from the header."""

    def __init__(self, bento):
        self.b = bento
        self.order = bento.order
        self.ids = bento.by_name
        header = self.find_class("HEAD")
        if header is None:
            if "OMFI:ObjID" in self.ids:
                raise ImportFailure("This is an OMF 1.0 file. Export OMF 2.0 from the editing application.")
            raise ImportFailure("This file has no OMF header.")
        self.header = header
        version = self.data(header, "OMFI:HEAD:Version", 2)
        self.version = None
        if version is not None:
            if len(version) != 2:
                raise ImportFailure("The OMF header version is malformed.")
            major, minor = version
            if major == 1:
                raise ImportFailure("This is an OMF 1.0 file. Export OMF 2.0 from the editing application.")
            if major != 2:
                raise ImportFailure(f"Unsupported OMF version: {major}.{minor}.")
            self.version = f"{major}.{minor}"
        order = self.data(header, "OMFI:HEAD:ByteOrder")
        if order and order[:2] in (b"II", b"MM"):
            self.order = "<" if order[:2] == b"II" else ">"

    def value(self, obj, name):
        prop = self.ids.get(name)
        return None if prop is None else self.b.objects.get(obj, {}).get(prop)

    def data(self, obj, name, limit=16 * 1024 * 1024):
        value = self.value(obj, name)
        return None if value is None else self.b.raw(value, limit)

    def int(self, obj, name, default=None, signed=True):
        data = self.data(obj, name, 16)
        if data is None:
            return default
        if len(data) == 8:
            return struct.unpack(self.order + ("q" if signed else "Q"), data)[0]
        if len(data) == 4:
            return struct.unpack(self.order + ("i" if signed else "I"), data)[0]
        if len(data) == 2:
            return struct.unpack(self.order + ("h" if signed else "H"), data)[0]
        if len(data) == 1:
            return data[0]
        raise ImportFailure(f"OMF property {name} has an unexpected size.")

    def string(self, obj, name, default=""):
        data = self.data(obj, name, 64 * 1024)
        if data is None:
            return default
        return data.split(b"\0", 1)[0].decode("utf-8", "replace") or default

    def rational(self, obj, name):
        data = self.data(obj, name, 16)
        if data is None or len(data) != 8:
            raise ImportFailure(f"OMF {name} is missing or invalid.")
        num, den = struct.unpack(self.order + "ii", data)
        if den <= 0:
            raise ImportFailure(f"OMF {name} has an invalid denominator.")
        return Fraction(num, den)

    def uid(self, obj, name):
        data = self.data(obj, name, 16)
        if data is None or len(data) != 12:
            return None
        return struct.unpack(self.order + "iii", data)

    def cls(self, obj):
        data = self.data(obj, "OMFI:OOBJ:ObjClass", 8)
        return data[:4].decode("ascii", "replace") if data else ""

    def ref(self, obj, name):
        value = self.value(obj, name)
        if value is None:
            return None
        data = self.b.raw(value, 16)
        if len(data) < 4:
            return None
        key = struct.unpack(self.b.order + "I", data[:4])[0]
        target = self.b.reference_map(value).get(key, key)
        return target if target in self.b.objects else None

    def refs(self, obj, name):
        value = self.value(obj, name)
        if value is None:
            return []
        data = self.b.raw(value, 64 * 1024 * 1024)
        mapping = self.b.reference_map(value)
        # Writers may prefix the array with a 4- or 2-byte count, or not at all.
        # Prefer the reading whose keys are exactly the value's reference list.
        candidates = []
        for width, fmt in ((4, "I"), (2, "H")):
            if len(data) >= width and (len(data) - width) % 4 == 0:
                count = struct.unpack_from(self.b.order + fmt, data, 0)[0]
                if count == (len(data) - width) // 4:
                    candidates.append(struct.unpack_from(self.b.order + "%dI" % count, data, width))
        if len(data) % 4 == 0:
            candidates.append(struct.unpack(self.b.order + "%dI" % (len(data) // 4), data))
        if not candidates:
            raise ImportFailure(f"OMF {name} is not a valid list of objects.")
        keys = candidates[0]
        if mapping:
            exact = [c for c in candidates if len(c) == len(mapping) and all(k in mapping for k in c)]
            if exact:
                keys = exact[0]
        result = []
        for key in keys:
            target = mapping.get(key, key)
            if target not in self.b.objects:
                raise ImportFailure(f"OMF {name} refers to a missing object.")
            result.append(target)
        return result

    def find_class(self, name):
        for obj in self.b.objects:
            if self.cls(obj) == name:
                return obj
        return None


class Reader:
    def __init__(self, path, scratch, relinker):
        self.path = Path(path)
        self.scratch = Path(scratch)
        self.relinker = relinker
        self.sources, self.source_ids, self.extracted = [], {}, {}
        self.channel_maps = {}
        self.picture_media = {}
        self.picture_timecodes = {}
        self.warnings, self.visits, self.count = [], 0, 0

    def warn(self, text):
        if text not in self.warnings and len(self.warnings) < 50:
            self.warnings.append(text)

    # --- mobs ------------------------------------------------------------------
    def kind(self, obj):
        definition = self.o.ref(obj, "OMFI:CPNT:DataKind")
        return self.o.string(definition, "OMFI:DDEF:DataKindID") if definition else ""

    def slot_named(self, mob, track):
        for slot in self.o.refs(mob, "OMFI:MOBJ:Slots"):
            desc = self.o.ref(slot, "OMFI:MSLT:TrackDesc")
            if desc is not None and self.o.int(desc, "OMFI:TRKD:TrackID", -1, False) == track:
                return slot
        return None

    def slot_origin(self, slot):
        desc = self.o.ref(slot, "OMFI:MSLT:TrackDesc")
        return self.o.int(desc, "OMFI:TRKD:Origin", 0)

    def source_component_at(self, segment, position, kind):
        """Locate one linear component, in the owning slot's edit units."""
        o = self.o
        if not 0 <= position < o.int(segment, "OMFI:CPNT:Length", 0):
            return None, ZERO
        if o.cls(segment) != "SEQU":
            return (segment, position) if o.cls(segment) == kind else (None, ZERO)
        children = o.refs(segment, "OMFI:SEQU:Components")
        if len(children) > MAX_CLIPS:
            return None, ZERO
        for child in children:
            tag = o.cls(child)
            length = o.int(child, "OMFI:CPNT:Length", -1)
            if tag not in (kind, "FILL") or length < 0:
                break
            if position < length:
                return (child, position) if tag == kind else (None, ZERO)
            position -= length
        return None, ZERO

    def timecode_at(self, slot, position):
        o = self.o
        rate = o.rational(slot, "OMFI:MSLT:EditRate")
        frame = position * rate + self.slot_origin(slot)
        if rate not in FRAME_RATES or frame.denominator != 1:
            return None
        segment = o.ref(slot, "OMFI:MSLT:Segment")
        tc, frame = self.source_component_at(segment, frame, "TCCP")
        if tc is None:
            return None
        start = o.int(tc, "OMFI:TCCP:Start")
        nominal = o.int(tc, "OMFI:TCCP:FPS", signed=False)
        drop = o.int(tc, "OMFI:TCCP:Drop", signed=False)
        if start is None or nominal != round(rate) or drop not in (0, 1) or (drop and rate not in DROP_FRAME_RATES):
            return None
        return {"frames": start + int(frame), "rate": rate, "nominal": nominal, "drop": bool(drop)}

    def source_time_reference(self, mob, slot):
        """Trace file sample zero back to an unambiguous physical clock."""
        o = self.o
        position = ZERO
        visited = set()
        try:
            while slot is not None and (mob, slot) not in visited and len(visited) < 64:
                visited.add((mob, slot))
                edit_rate = o.rational(slot, "OMFI:MSLT:EditRate")
                segment = o.ref(slot, "OMFI:MSLT:Segment")
                source, local = self.source_component_at(segment, position * edit_rate, "SCLP")
                if source is None or edit_rate <= 0:
                    return None
                clocks = []
                for candidate in o.refs(mob, "OMFI:MOBJ:Slots"):
                    item = o.ref(candidate, "OMFI:MSLT:Segment")
                    if o.cls(item) == "TCCP" or (o.cls(item) == "SEQU" and self.kind(item) == TIMECODE):
                        clocks.append(candidate)
                if clocks:
                    at = position - Fraction(self.slot_origin(slot)) / edit_rate
                    values = [self.timecode_at(clock, at) for clock in clocks]
                    return values[0] if all(value == values[0] for value in values) else None
                mob = self.mobs.get(o.uid(source, "OMFI:SCLP:SourceID"))
                track = o.int(source, "OMFI:SCLP:SourceTrackID", -1, False)
                slot = self.slot_named(mob, track)
                if slot is not None:
                    next_rate = o.rational(slot, "OMFI:MSLT:EditRate")
                    position = ((local + o.int(source, "OMFI:SCLP:StartTime", 0)) / edit_rate
                                + Fraction(self.slot_origin(slot)) / next_rate)
        except (ImportFailure, ZeroDivisionError):
            # Broken or ambiguous metadata must not move or drop the media edit.
            return None
        return None

    def file_channels(self, mob):
        if mob not in self.channel_maps:
            slots = {}
            for slot in self.o.refs(mob, "OMFI:MOBJ:Slots"):
                if self.kind(self.o.ref(slot, "OMFI:MSLT:Segment")) == MONO_SOUND:
                    track = self.o.ref(slot, "OMFI:MSLT:TrackDesc")
                    if track is not None:
                        slots[slot] = (self.o.int(track, "OMFI:TRKD:TrackID", 0, False),
                                       self.o.int(track, "OMFI:TRKD:PhysicalTrack", 0, False))
            numbers = {}
            if len(slots) > 1:
                logical, physical = zip(*slots.values())
                if not any(physical) and set(logical) == set(range(1, len(slots) + 1)):
                    # Avid's toolkit also supports sequential file track IDs as channel numbers.
                    physical = logical
                if (not all(logical) or len(set(logical)) != len(slots)
                        or not all(physical) or len(set(physical)) != len(slots)):
                    raise ImportFailure("OMF file tracks share interleaved audio but have no unambiguous channel mapping.")
                numbers = dict(zip(slots, (number - 1 for number in physical)))
            self.channel_maps[mob] = numbers
        return self.channel_maps[mob]

    def media(self, mob, slot):
        key = (mob, slot)
        if key in self.source_ids:
            return self.source_ids[key]
        if len(self.sources) >= MAX_SOURCES:
            raise ImportFailure("The OMF contains too many audio sources.")
        descriptor = self.o.ref(mob, "OMFI:SMOB:MediaDescription")
        kind = self.o.cls(descriptor) if descriptor else ""
        if kind not in ("WAVD", "AIFD"):
            raise ImportFailure(f"Unsupported OMF audio media ({kind or 'none'}). Export WAVE or AIFC audio.")
        uid = self.o.uid(mob, "OMFI:MOBJ:MobID")
        if uid in self.duplicate_media_ids:
            raise ImportFailure("An OMF audio source has more than one media object.")
        embedded = self.mobdata.get(uid)
        name = self.o.string(mob, "OMFI:MOBJ:Name")
        # Audition marks encapsulated AIFF as raw, despite including a MediaData
        # object with the exact source Mob ID and the complete AIFF payload.
        audition_aiff = self.audition and kind == "AIFD" and self.o.cls(embedded) == "AIFC"
        if embedded is not None and (audition_aiff or self.o.int(descriptor, "OMFI:MDFL:IsOMFI", 1, False)):
            path = self.extract(self.o, embedded, descriptor, kind)
            original = str(self.path)
        else:
            path = self.locate(descriptor, name)
            original = self.last_locator
            if (path and self.o.int(descriptor, "OMFI:MDFL:IsOMFI", 0, False)
                    and not (self.audition and self.is_standalone_audio(path, kind))):
                with self.linked_media(path, uid, name, "audio") as (sidecar, data_obj):
                    path = self.extract(sidecar, data_obj, descriptor, kind)
        channel = self.file_channels(mob).get(slot, -1)
        entry = {"path": path, "original": original, "name": name or Path(path).name, "channel": channel,
                 "timecode": self.source_time_reference(mob, slot)}
        self.sources.append(entry)
        self.source_ids[key] = len(self.sources) - 1
        return self.source_ids[key]

    @staticmethod
    def is_standalone_audio(path, kind):
        # Audition sometimes sets IsOMFI for ordinary external media.
        with Path(path).open("rb") as source:
            header = source.read(12)
        if kind == "WAVD":
            return header[:4] in (b"RIFF", b"RF64", b"BW64") and header[8:] == b"WAVE"
        return header[:4] == b"FORM" and header[8:] in (b"AIFF", b"AIFC")

    def extract(self, source, data_obj, descriptor, kind):
        key = (source.b.file.name, data_obj)
        if key in self.extracted:
            return self.extracted[key]
        is_wave = kind == "WAVD"
        output = self.scratch / f"essence-{len(self.extracted)}{'.wav' if is_wave else '.aif'}"
        expected_class = "WAVE" if is_wave else "AIFC"
        if source.cls(data_obj) != expected_class:
            raise ImportFailure(f"OMF {kind} audio descriptor does not match its {expected_class} media object.")
        audio = source.value(data_obj, f"OMFI:{expected_class}:AudioData")
        if audio is None:
            raise ImportFailure("Embedded OMF audio is missing its data.")
        prefix = self.peek(source.b, audio, 12)
        full_file = prefix[:4] == b"RIFF" if is_wave else (
            prefix[:4] == b"FORM" and prefix[8:12] in (b"AIFF", b"AIFC")
        )
        with output.open("xb") as target:
            length = self.length(audio)
            if not full_file:
                property_name = "OMFI:WAVD:Summary" if is_wave else "OMFI:AIFD:Summary"
                summary = self.o.data(descriptor, property_name, 1024 * 1024) or b""
                if is_wave:
                    self.write_wave_header(target, *self.wave_format(summary), length)
                else:
                    self.write_aiff_header(target, *self.aifc_format(summary), length)
            source.b.stream(audio, target)
            if not full_file and length & 1:
                target.write(b"\0")
        self.extracted[key] = str(output)
        return str(output)

    @staticmethod
    def peek(bento, value, count):
        out = b""
        for segment in value.segments:
            if isinstance(segment, bytes):
                out += segment
            else:
                start, length = segment
                bento.file.seek(start)
                out += bento.file.read(min(length, count - len(out)))
            if len(out) >= count:
                break
        return out[:count]

    @staticmethod
    def length(value):
        return sum(len(s) if isinstance(s, bytes) else s[1] for s in value.segments)

    def wave_format(self, summary):
        at = 12 if summary[:4] == b"RIFF" else 0
        while at + 8 <= len(summary):
            chunk, size = summary[at:at + 4], struct.unpack_from("<I", summary, at + 4)[0]
            if chunk == b"fmt " and size >= 16:
                tag, channels, rate, _avg, _align, bits = struct.unpack_from("<HHIIHH", summary, at + 8)
                if tag != 1 or not 1 <= channels <= 32 or bits not in (8, 16, 24, 32):
                    raise ImportFailure("Embedded OMF WAVE audio is not uncompressed PCM.")
                return channels, rate, bits
            at += 8 + size + (size & 1)
        raise ImportFailure("Embedded OMF WAVE audio has no format description.")

    def aifc_format(self, data):
        if data[:4] != b"FORM" or data[8:12] not in (b"AIFF", b"AIFC"):
            raise ImportFailure("Embedded OMF AIFC audio has no format description.")
        at = 12
        while at + 8 <= len(data):
            chunk, size = data[at:at + 4], struct.unpack_from(">I", data, at + 4)[0]
            if chunk == b"COMM" and size >= 18 and at + 26 <= len(data):
                channels, _, bits = struct.unpack_from(">HIH", data, at + 8)
                sample_rate = data[at + 16:at + 26]
                exponent, mantissa = struct.unpack(">HQ", sample_rate)
                exponent -= 16383
                if not 12 <= exponent <= 19 or mantissa < 2**63:
                    raise ImportFailure("Embedded OMF AIFC audio has an invalid sample rate.")
                rate = Fraction(mantissa, 1 << (63 - exponent))
                if data[8:12] == b"AIFC" and (size < 22 or data[at + 26:at + 30] not in (b"NONE", b"twos")):
                    raise ImportFailure("Embedded OMF AIFC audio is compressed.")
                if 1 <= channels <= 32 and bits in (8, 16, 24, 32) and 8000 <= rate <= 768000:
                    return channels, bits, sample_rate
                raise ImportFailure("Embedded OMF AIFC audio has an unsupported format.")
            at += 8 + size + (size & 1)
        raise ImportFailure("Embedded OMF AIFC audio has no format description.")

    @staticmethod
    def write_aiff_header(target, channels, bits, sample_rate, length):
        align = channels * (bits // 8)
        container_size = 46 + length + (length & 1)
        if length <= 0 or length % align or container_size >= 2**32:
            raise ImportFailure("Embedded OMF AIFF audio has invalid or oversized PCM data.")
        target.write(b"FORM" + struct.pack(">I", container_size) + b"AIFFCOMM" +
                     struct.pack(">IHIH", 18, channels, length // align, bits) + sample_rate +
                     b"SSND" + struct.pack(">III", length + 8, 0, 0))

    @staticmethod
    def write_wave_header(target, channels, rate, bits, length):
        align = channels * (bits // 8)
        container_size = 36 + length + (length & 1)
        if length <= 0 or length % align or container_size >= 2**32 or not 8000 <= rate <= 768000:
            raise ImportFailure("Embedded OMF WAVE audio has invalid or oversized PCM data.")
        target.write(b"RIFF" + struct.pack("<I", container_size) + b"WAVEfmt " + struct.pack(
            "<IHHIIHH", 16, 1, channels, rate, rate * align, align, bits) + b"data" + struct.pack("<I", length))

    def locate(self, descriptor, fallback, kind="audio"):
        locators = []
        for locator in self.o.refs(descriptor, "OMFI:MDES:Locator"):
            locator_class = self.o.cls(locator)
            raw = {"UNXL": "OMFI:UNXL:PathName", "DOSL": "OMFI:DOSL:PathName", "WINL": "OMFI:WINL:PathName",
                   "TXTL": "OMFI:TXTL:Name", "NETL": "OMFI:NETL:URLString"}.get(locator_class)
            if locator_class == "MACL":
                text = self.o.string(locator, "OMFI:MACL:PathName") or self.o.string(locator, "OMFI:MACL:FileName")
                text = text.replace(":", "/")
            elif raw:
                text = self.o.string(locator, raw)
            else:
                continue
            if text:
                locators.append(text)
        self.last_locator = locators[0] if locators else None
        expected = None
        if kind == "audio" and (self.audition or not self.o.int(descriptor, "OMFI:MDFL:IsOMFI", 0, False)):
            expected = self.external_audio_format(descriptor)
        return str(self.relinker.resolve(locators, fallback or "unnamed OMF media", kind, expected) or "")

    def external_audio_format(self, descriptor):
        kind = self.o.cls(descriptor)
        summary = self.o.data(descriptor, f"OMFI:{kind}:Summary", 1024 * 1024)
        if not summary:
            return {}
        try:
            descriptor_rate = self.o.rational(descriptor, "OMFI:MDFL:SampleRate")
        except ImportFailure:
            descriptor_rate = None
        try:
            if kind == "WAVD":
                channels, rate, bits = self.wave_format(summary)
            else:
                channels, bits, _ = self.aifc_format(summary)
                rate = descriptor_rate
        except (ImportFailure, struct.error):
            return {}
        expected = {"channels": channels, "bit_depth": bits}
        if rate and rate == int(rate):
            expected["sample_rate"] = int(rate)
            length = self.o.int(descriptor, "OMFI:MDFL:Length", 0)
            if length > 0 and descriptor_rate == rate:
                expected["sample_frames"] = length
        return expected

    def picture_geometry(self, descriptor):
        o = self.o
        width = o.int(descriptor, "OMFI:DIDD:StoredWidth", 0, False)
        height = o.int(descriptor, "OMFI:DIDD:StoredHeight", 0, False)
        frames = o.int(descriptor, "OMFI:MDFL:Length", 0)
        sample_rate = o.rational(descriptor, "OMFI:MDFL:SampleRate")
        if not width or not height or frames <= 0:
            raise ConversionError("The embedded OMF picture has invalid dimensions or frame count.")
        if sample_rate not in FRAME_RATES:
            raise ImportFailure("The embedded OMF picture uses an unsupported frame rate. Use a rendered reference video.")
        for kind in ("Sampled", "Display"):
            if (o.int(descriptor, f"OMFI:DIDD:{kind}Width", width) != width
                    or o.int(descriptor, f"OMFI:DIDD:{kind}Height", height) != height
                    or o.int(descriptor, f"OMFI:DIDD:{kind}XOffset", 0)
                    or o.int(descriptor, f"OMFI:DIDD:{kind}YOffset", 0)):
                raise ImportFailure("The embedded OMF picture uses a cropped display aperture. Use a rendered reference video.")
        aspect = Fraction(width, height)
        if o.value(descriptor, "OMFI:DIDD:ImageAspectRatio") is not None:
            aspect = o.rational(descriptor, "OMFI:DIDD:ImageAspectRatio")
        if aspect <= 0:
            raise ConversionError("The embedded OMF picture has an invalid aspect ratio.")
        return width, height, frames, sample_rate, aspect

    def jpeg_picture(self, descriptor, source, data_obj):
        o = self.o
        if o.int(descriptor, "OMFI:DIDD:FrameLayout") != 0:
            raise ImportFailure("This OMF picture is not full-frame indexed JPEG. Use a rendered reference video.")
        width, height, frames, sample_rate, aspect = self.picture_geometry(descriptor)
        essence = source.value(data_obj, "OMFI:IDAT:ImageData")
        index = source.value(data_obj, "OMFI:JPEG:FrameIndexExt") or source.value(data_obj, "OMFI:JPEG:FrameIndex")
        index_type = JPEG_INDEX_TYPES.get(source.b.names.get(index.type)) if index is not None else None
        if essence is None or index_type is None:
            raise ConversionError("The embedded OMF JPEG picture has no supported frame index or image data.")
        boundaries = segment_boundaries(essence)
        index_format = source.order + index_type
        index_bytes = source.b.raw(index, 16 * 1024 * 1024)
        item_size = struct.calcsize(index_format)
        if len(index_bytes) not in (2 + frames * item_size, 2 + (frames + 1) * item_size):
            raise ConversionError("The embedded OMF JPEG frame index does not match the declared frame count.")
        offsets = [value for (value,) in struct.iter_unpack(index_format, memoryview(index_bytes)[2:])]
        # The array's UInt16 element count may wrap for long clips.
        if struct.unpack_from(source.order + "H", index_bytes)[0] != len(offsets) % 65536:
            raise ConversionError("The embedded OMF JPEG frame index has an invalid element count.")
        # The specification lists frame starts; the toolkit also writes the terminal position.
        if len(offsets) == frames:
            offsets.append(boundaries[-1])
        if offsets[-1] != boundaries[-1] or any(not 0 < end - start <= MAX_PICTURE_FRAME
                                                for start, end in zip(offsets, offsets[1:])):
            raise ConversionError("The embedded OMF JPEG frame index is out of bounds or unordered.")

        output = self.scratch / f"omf-picture-{len(self.picture_media)}.mov"
        with TemporaryDirectory(prefix="omf-jpeg-", dir=self.scratch) as folder:
            raw = Path(folder) / "essence.mjpg"
            with raw.open("xb") as target:
                for start, end in zip(offsets, offsets[1:]):
                    sample = source.b.raw_interval(essence, boundaries, start, end)
                    target.write(jpeg_image(sample, width, height))
            try:
                ffmpeg("-protocol_whitelist", "file", "-fflags", "+genpts", "-f", "mjpeg", "-framerate", sample_rate,
                       "-i", raw, "-map", "0:v:0", "-an", "-c:v", "copy", "-aspect", aspect,
                       "-video_track_timescale", sample_rate.numerator, output)
                result = check_video(output, sample_rate, frames)
                ffmpeg("-protocol_whitelist", "file", "-err_detect", "explode", "-i", output,
                       "-map", "0:v:0", "-f", "null", "-")
            except ConversionError as exc:
                detail = str(exc).replace(str(raw), "JPEG essence").replace(str(output), "picture stream")
                raise ConversionError(f"The embedded OMF JPEG could not be read: {detail}") from exc
        if result.codec != "mjpeg" or (result.width, result.height, result.sar) != (width, height, aspect * height / width):
            raise ConversionError("The embedded OMF JPEG does not match its declared picture geometry.")
        return result

    def uncompressed_picture(self, descriptor, source, data_obj, compression):
        o = self.o
        if (o.int(descriptor, "OMFI:DIDD:FrameLayout") != 0
                or o.int(descriptor, "OMFI:CDCI:ComponentWidth") != 8
                or o.int(descriptor, "OMFI:CDCI:HorizontalSubsampling") != 2
                or o.int(descriptor, "OMFI:CDCI:VerticalSubsampling", 1) != 1
                or o.int(descriptor, "OMFI:CDCI:ColorSiting", 0) != 0
                or o.int(descriptor, "OMFI:CDCI:PaddingBits", 0) != 0
                or o.int(descriptor, "OMFI:CDCI:BlackReferenceLevel") != 16
                or o.int(descriptor, "OMFI:CDCI:WhiteReferenceLevel") != 235
                or o.int(descriptor, "OMFI:CDCI:ColorRange") != 225):
            raise ImportFailure("The uncompressed OMF picture requires full-frame, studio-range 8-bit 4:2:2. "
                                "Use a rendered reference video.")
        if (o.int(descriptor, "OMFI:DIDD:FirstFrameOffset", 0)
                or o.int(descriptor, "OMFI:DIDD:ClientFillStart", 0)
                or o.int(descriptor, "OMFI:DIDD:ImageAlignmentFactor", 1) != 1):
            raise ImportFailure("The uncompressed OMF picture uses an unsupported frame offset or alignment. "
                                "Use a rendered reference video.")
        width, height, frames, sample_rate, aspect = self.picture_geometry(descriptor)
        frame_size = width * height * 2
        # Older Avid files omit ClientFillEnd even when their AUNC frames carry four trailing bytes.
        fill = o.int(descriptor, "OMFI:DIDD:ClientFillEnd", 4 if compression == "AUNC" else 0)
        if width % 2 or fill < 0 or frame_size + fill > MAX_PICTURE_FRAME:
            raise ConversionError("The uncompressed OMF picture has an invalid frame size.")
        stride = frame_size + fill
        essence = source.value(data_obj, "OMFI:IDAT:ImageData")
        if essence is None:
            raise ConversionError("The uncompressed OMF picture has no image data.")
        boundaries = segment_boundaries(essence)
        if boundaries[-1] != frames * stride:
            raise ConversionError("The uncompressed OMF picture byte count differs from its frame layout.")

        output = self.scratch / f"omf-picture-{len(self.picture_media)}.mov"
        with TemporaryDirectory(prefix="omf-cdci-", dir=self.scratch) as folder:
            raw = Path(folder) / "essence.uyvy"
            with raw.open("xb") as target:
                for start in range(0, boundaries[-1], stride):
                    target.write(source.b.raw_interval(essence, boundaries, start, start + frame_size))
            # MOV's 2vuy tag specifies co-sited studio-range UYVY.
            try:
                ffmpeg("-protocol_whitelist", "file", "-f", "rawvideo", "-pixel_format", "uyvy422",
                       "-video_size", f"{width}x{height}", "-framerate", sample_rate, "-i", raw,
                       "-map", "0:v:0", "-c:v", "rawvideo", "-pix_fmt", "uyvy422", "-vtag", "2vuy",
                       "-aspect", aspect, "-video_track_timescale", sample_rate.numerator, output)
                result = check_video(output, sample_rate, frames)
            except ConversionError as exc:
                detail = str(exc).replace(str(raw), "CDCI essence").replace(str(output), "picture stream")
                raise ConversionError(f"The uncompressed OMF picture could not be read: {detail}") from exc
        if (result.codec != "rawvideo" or result.stream.get("pix_fmt") != "uyvy422"
                or (result.width, result.height, result.sar) != (width, height, aspect * height / width)):
            raise ConversionError("The uncompressed OMF picture does not match its declared picture geometry.")
        return result

    def extract_picture(self, descriptor, source, data_obj):
        if self.o.cls(descriptor) == "CDCI":
            compression = self.o.string(descriptor, "OMFI:DIDD:Compression")
            data_class = source.cls(data_obj)
            if data_class == "JPEG" and compression == "JPEG":
                return self.jpeg_picture(descriptor, source, data_obj)
            if data_class == "IDAT" and compression in ("", "AUNC"):
                return self.uncompressed_picture(descriptor, source, data_obj, compression)
        raise ImportFailure("Unsupported embedded OMF picture codec. Use a rendered reference video.")

    def load_picture(self, uid, descriptor, name):
        data_obj = self.mobdata.get(uid)
        if uid in self.duplicate_media_ids:
            raise ConversionError(f"More than one OMF media object belongs to {name!r}.")
        if data_obj is not None:
            return self.extract_picture(descriptor, self.o, data_obj), True
        path = self.locate(descriptor, name, "video")
        if not path:
            return None, False
        if not self.o.int(descriptor, "OMFI:MDFL:IsOMFI", 1, False):
            return picture(Path(path)), False
        with self.linked_media(path, uid, name, "picture") as (sidecar, data_obj):
            return self.extract_picture(descriptor, sidecar, data_obj), True

    @contextmanager
    def linked_media(self, path, uid, name, kind):
        try:
            container = Bento(path)
        except OSError as exc:
            raise ConversionError(f"Cannot read the linked OMF {kind}: {name!r}.") from exc
        try:
            sidecar = Omf(container)
            matches = [obj for obj in sidecar.refs(sidecar.header, "OMFI:HEAD:MediaData")
                       if sidecar.uid(obj, "OMFI:MDAT:MobID") == uid]
            if len(matches) != 1:
                raise ConversionError(f"The linked OMF file does not contain one matching {kind} source for {name!r}.")
            yield sidecar, matches[0]
        finally:
            container.close()

    def walk_picture(self, segment, edit_rate, begin, duration, timeline, chain=()):
        o = self.o
        self.visits += 1
        if len(chain) > 64 or self.visits > MAX_CLIPS * 10 or segment in chain:
            raise ImportFailure("The OMF picture has a cyclic or excessively complex timeline.")
        if duration <= 0:
            return []
        segment_class = o.cls(segment)
        length = Fraction(o.int(segment, "OMFI:CPNT:Length", 0)) / edit_rate
        if begin < 0 or begin + duration > length:
            raise ImportFailure("A picture edit lies outside its OMF source.")
        if segment_class == "FILL":
            return []
        chain += (segment,)
        if segment_class == "SEQU":
            shots = []
            cursor = Fraction(0)
            for component in o.refs(segment, "OMFI:SEQU:Components"):
                part = Fraction(o.int(component, "OMFI:CPNT:Length", 0)) / edit_rate
                if part < 0:
                    raise ImportFailure("An OMF picture segment has a negative length.")
                if o.cls(component) == "TRAN":
                    raise ImportFailure("OMF picture transitions require a rendered reference video.")
                left, right = max(cursor, begin), min(cursor + part, begin + duration)
                if right > left:
                    shots.extend(self.walk_picture(component, edit_rate, left - cursor, right - left,
                                                   timeline + left - begin, chain))
                cursor += part
            if cursor != length:
                raise ImportFailure("An OMF picture sequence length differs from its component lengths.")
            return shots
        if segment_class == "SLCT":
            selected = o.ref(segment, "OMFI:SLCT:Selected")
            if selected is not None:
                return self.walk_picture(selected, edit_rate, begin, duration, timeline, chain)
        if segment_class != "SCLP":
            effect = self.effect_id(segment) if segment_class == "EFFE" else segment_class
            raise ImportFailure(f"Unsupported OMF picture element {effect or 'unnamed'}. Use a rendered reference video.")

        uid = o.uid(segment, "OMFI:SCLP:SourceID")
        mob = self.mobs.get(uid)
        track = o.int(segment, "OMFI:SCLP:SourceTrackID", -1, False)
        slot = self.slot_named(mob, track) if mob is not None else None
        inner = o.ref(slot, "OMFI:MSLT:Segment")
        if inner is None or self.kind(inner) != PICTURE:
            raise ImportFailure("An OMF picture clip has no referenced picture source. Use a rendered reference video.")
        source_rate = o.rational(slot, "OMFI:MSLT:EditRate")
        if not 0 < source_rate <= 120:
            raise ImportFailure("An OMF picture source has an invalid edit rate.")
        track_desc = o.ref(slot, "OMFI:MSLT:TrackDesc")
        origin = Fraction(o.int(track_desc, "OMFI:TRKD:Origin", 0)) / source_rate
        start = Fraction(o.int(segment, "OMFI:SCLP:StartTime", 0)) / edit_rate + begin + origin
        descriptor = o.ref(mob, "OMFI:SMOB:MediaDescription")
        if o.cls(mob) != "SMOB" or o.cls(descriptor) not in PICTURE_DESCRIPTORS:
            return self.walk_picture(inner, source_rate, start, duration, timeline, chain)
        name = o.string(mob, "OMFI:MOBJ:Name", "Unnamed OMF picture")
        if mob not in self.picture_media:
            self.picture_media[mob] = self.load_picture(uid, descriptor, name)
        media, embedded = self.picture_media[mob]
        key = mob, slot
        if key not in self.picture_timecodes:
            self.picture_timecodes[key] = self.source_time_reference(mob, slot)
        if media is not None and (start < 0 or start + duration > media.length):
            raise ImportFailure(f"Picture edit lies outside {name}.")
        self.count += 1
        if self.count > MAX_CLIPS:
            raise ImportFailure("The OMF contains too many clips.")
        return [{"path": str(media.path) if media else None, "name": name, "embedded": embedded,
                 "time": timeline, "offset": start, "duration": duration,
                 "timecode": self.picture_timecodes[key]}]

    def reference_video(self, slots):
        o = self.o
        for index, (slot, segment) in enumerate(slots):
            rate, origin, length = None, Fraction(0), Fraction(0)
            track_desc = o.ref(slot, "OMFI:MSLT:TrackDesc")
            name = o.string(track_desc, "OMFI:TRKD:TrackName", "OMF picture track")
            try:
                rate = o.rational(slot, "OMFI:MSLT:EditRate")
                if not 0 < rate <= 120:
                    raise ImportFailure("The OMF picture track has an invalid edit rate.")
                origin = -Fraction(o.int(track_desc, "OMFI:TRKD:Origin", 0)) / rate
                length = Fraction(o.int(segment, "OMFI:CPNT:Length", 0)) / rate
                if length < 0:
                    raise ImportFailure("The OMF picture track has a negative length.")
                shots = self.walk_picture(segment, rate, Fraction(0), length, origin)
                if not shots:
                    continue
            except (ImportFailure, ConversionError) as exc:
                shots = [{"path": None, "name": name, "time": origin, "offset": Fraction(0), "duration": length,
                          "issue": {"kind": "video", "status": "unsupported" if isinstance(exc, ImportFailure) else "invalid",
                                    "locator": name, "error": str(exc)}}]
            if index + 1 < len(slots):
                self.warn("Multiple OMF picture tracks are present; only the first with picture is available as a reference.")
            return {"rate": rate, "shots": shots}
        return None

    # --- timeline ------------------------------------------------------------------
    def fade(self, clip, direction, length, offset):
        if length <= 0 or offset >= length:
            return
        key = "fade_" + direction
        if clip[key]:
            raise ImportFailure("Overlapping OMF fades must be rendered before export.")
        clip[key] = length
        clip[key + "_offset"] = offset

    def effect_id(self, effect):
        definition = self.o.ref(effect, "OMFI:EFFE:EffectKind")
        return self.o.string(definition, "OMFI:EDEF:EffectID") if definition else ""

    def effect_args(self, effect):
        args = {}
        for arg, value in self.effect_slots(effect):
            if arg is None or arg in args or value is None:
                raise ImportFailure("An OMF effect has invalid or duplicate arguments.")
            args[arg] = value
        return args

    def effect_slots(self, effect):
        return [(self.o.int(slot, "OMFI:ESLT:ArgID"), self.o.ref(slot, "OMFI:ESLT:ArgValue"))
                for slot in self.o.refs(effect, "OMFI:EFFE:EffectSlots")]

    def single_input_effect(self, effect):
        args = self.effect_args(effect)
        if args.keys() != {-1, 1}:
            raise ImportFailure("An OMF gain or pan effect needs one input and one control.")
        return args[-1], args[1]

    def constant_control(self, value, maximum):
        if self.o.cls(value) != "CVAL":
            raise ImportFailure("Expected a constant OMF effect control.")
        control = self.o.rational(value, "OMFI:CVAL:Value")
        if not 0 <= control <= maximum:
            raise ImportFailure("An OMF effect control is out of range.")
        return control

    def varying_control(self, value, maximum, *, automation=False):
        o = self.o
        modes = (1, 2) if automation else (2,)
        mode = o.int(value, "OMFI:VVAL:Interpolation", signed=False)
        if o.cls(value) != "VVAL" or mode not in modes:
            raise ImportFailure("Unsupported OMF effect interpolation.")
        points = []
        for point in o.refs(value, "OMFI:VVAL:PointList"):
            if o.cls(point) != "CTLP":
                raise ImportFailure("An OMF effect references an invalid control point.")
            time = o.rational(point, "OMFI:CTLP:Time")
            control = o.rational(point, "OMFI:CTLP:Value")
            if ((not automation and not 0 <= time <= 1) or not 0 <= control <= maximum
                    or (points and time < points[-1][0])
                    or (points and time == points[-1][0]
                        and (not automation or (len(points) > 1 and time == points[-2][0])))):
                raise ImportFailure("An OMF effect's control points are invalid or out of order.")
            points.append((time, control))
        if not points or len(points) > MAX_CLIPS:
            raise ImportFailure("An OMF effect has an invalid number of control points.")
        return automation_points(points, stepped=mode == 1)

    def track_mixer(self, segment, name, start, duration):
        """Lift panning and a gain wrapper around the whole sequence into the mixer."""
        o = self.o
        length = o.int(segment, "OMFI:CPNT:Length", 0)
        mixer = {}
        # The OMF Toolkit writes Sound here even though the pan effect outputs StereoSound.
        mono_pan = o.cls(segment) == "EFFE" and self.effect_id(segment) == MONO_PAN
        if self.kind(segment) == STEREO_SOUND and not mono_pan:
            raise ImportFailure("Native OMF stereo tracks are not supported. Export one track per channel.")
        if mono_pan:
            segment, value = self.single_input_effect(segment)
            if self.kind(segment) != MONO_SOUND or o.int(segment, "OMFI:CPNT:Length") != length:
                raise ImportFailure("An OMF track pan does not wrap a matching mono segment.")
            if o.cls(value) == "VVAL":
                try:
                    if duration <= 0 or o.int(value, "OMFI:CPNT:Length", length) != length:
                        raise ImportFailure("The control must span the same nonempty interval as its track.")
                    points = self.varying_control(value, 1, automation=True)
                except ImportFailure as exc:
                    self.warn(f"Track {name}: OMF pan automation is not preserved. {exc}")
                else:
                    curve = [(position * duration, float(2 * pan - 1)) for position, pan in points]
                    envelope = automation_interval(curve, ZERO, duration)
                    mixer["pan"] = envelope[0][1]
                    if any(pan != envelope[0][1] for _, pan in envelope):
                        mixer["pan_envelope"] = [(start + time, pan) for time, pan in envelope]
            else:
                mixer["pan"] = float(2 * self.constant_control(value, 1) - 1)
        if o.cls(segment) == "EFFE" and self.effect_id(segment) in GAINS:
            inner, value = self.single_input_effect(segment)
            if o.cls(inner) == "SEQU" and o.int(inner, "OMFI:CPNT:Length") == length:
                segment = inner
                if o.cls(value) == "VVAL":
                    try:
                        if duration <= 0 or o.int(value, "OMFI:CPNT:Length", length) != length:
                            raise ImportFailure("The control must span the same nonempty interval as its track.")
                        points = self.varying_control(value, 64, automation=True)
                    except ImportFailure as exc:
                        self.warn(f"Track {name}: OMF track gain automation is not preserved. {exc}")
                    else:
                        curve = [(position * duration, float(level)) for position, level in points]
                        if curve[0][0] < 0 or curve[-1][0] > duration:
                            curve = automation_interval(curve, ZERO, duration)
                        mixer["volume"] = curve[0][1]
                        mixer["volume_envelope"] = [(start + time, level) for time, level in curve]
                else:
                    mixer["volume"] = float(self.constant_control(value, 64))
        return segment, mixer

    def apply_gain_curve(self, clips, value, length, begin, timeline):
        points = self.varying_control(value, 64, automation=True)

        for clip in clips:
            if clip.get("envelope"):
                raise ImportFailure("An OMF clip has nested gain automation. Render it before export.")
            start = (begin + clip["time"] - timeline) / length
            end = start + clip["duration"] / length
            clip["envelope"] = [((time - start) * length, float(gain))
                                for time, gain in automation_interval(points, start, end)]

    def audition_scoped_gain(self, slots, length):
        """Recognize Audition's nested pan and gain around one dry source."""
        o = self.o
        source, effect = slots
        pairs = self.effect_slots(effect)
        controls = [value for argument, value in pairs if argument == 1]
        references = [value for argument, value in pairs if argument == -1 and o.cls(value) == "SREF"]
        pans = [value for argument, value in pairs if argument == -1 and self.effect_id(value) == MONO_PAN]
        if len(pairs) != 3 or len(controls) != 1 or len(references) != 1 or len(pans) != 1:
            raise ImportFailure("An Audition OMF gain scope has an unexpected effect layout.")
        pan_args = self.effect_args(pans[0])
        if pan_args.keys() != {-1, 1, 2} or o.cls(source) != "SCLP":
            raise ImportFailure("An Audition OMF gain scope has an unexpected pan or source.")
        references.append(pan_args[-1])
        if any(o.cls(ref) != "SREF" or o.int(ref, "OMFI:SREF:RelativeScope", signed=False) != 0
               or o.int(ref, "OMFI:SREF:RelativeSlot", signed=False) != 1 for ref in references):
            raise ImportFailure("An Audition OMF effect does not reference its preceding source slot.")
        if any(o.int(node, "OMFI:CPNT:Length") != length for node in (source, effect, pans[0], *references)):
            raise ImportFailure("An Audition OMF effect has mismatched source and effect lengths.")
        pan = self.constant_control(pan_args[1], 1)
        if any(value != pan for _, value in self.varying_control(pan_args[2], 1, automation=True)):
            raise ImportFailure("An Audition OMF pan curve changes within a clip. Render that pan before export.")
        return source, controls[0], float(2 * pan - 1)

    def walk_gain(self, source, value, length, edit_rate, begin, duration, timeline, gain, depth, chain):
        if self.o.cls(value) == "VVAL":
            if length <= 0 or begin + duration > length:
                raise ImportFailure("An OMF gain automation edit lies outside its effect.")
            clips = self.walk(source, edit_rate, begin, duration, timeline, gain, depth + 1, chain)
            self.apply_gain_curve(clips, value, length, begin, timeline)
            return clips
        gain *= float(self.constant_control(value, 64))
        return self.walk(source, edit_rate, begin, duration, timeline, gain, depth + 1, chain)

    def walk(self, segment, edit_rate, begin, duration, timeline, gain=1.0, depth=0, chain=()):
        self.visits += 1
        if depth > 64 or self.visits > MAX_CLIPS * 10:
            raise ImportFailure("The OMF contains a cyclic or excessively complex timeline.")
        if duration <= 0:
            return []
        if begin < 0:
            raise ImportFailure("The OMF requests audio before the beginning of a source.")
        o = self.o
        kind = o.cls(segment)
        length = Fraction(o.int(segment, "OMFI:CPNT:Length", 0)) / edit_rate
        if kind == "FILL":
            return []
        if kind == "SEQU":
            if begin + duration > length:
                raise ImportFailure("An OMF reference lies outside its sequence.")
            output, groups, transitions, cursor = [], [], [], Fraction(0)
            for component in o.refs(segment, "OMFI:SEQU:Components"):
                part = Fraction(o.int(component, "OMFI:CPNT:Length", 0)) / edit_rate
                if part < 0:
                    raise ImportFailure("An OMF segment has a negative length.")
                if o.cls(component) == "TRAN":
                    cursor -= part
                    transitions.append((cursor, cursor + part, component, len(groups)))
                    continue
                left, right = max(cursor, begin), min(cursor + part, begin + duration)
                clips = self.walk(component, edit_rate, left - cursor, right - left, timeline + left - begin,
                                  gain, depth + 1, chain) if right > left else []
                groups.append((cursor, cursor + part, clips))
                output.extend(clips)
                cursor += part
            for start, end, transition, index in transitions:
                if index == 0 or index >= len(groups) or groups[index - 1][1] != end or groups[index][0] != start:
                    raise ImportFailure("An OMF transition has no matching adjacent clips.")
                if end <= begin or start >= begin + duration:
                    continue
                effect = o.ref(transition, "OMFI:TRAN:Effect")
                name = self.effect_id(effect) if effect else ""
                if name not in DISSOLVES:
                    raise ImportFailure(f"Unsupported OMF transition: {name or 'unnamed'}. Render it before export.")
                args = self.effect_args(effect)
                if args.keys() - {-3}:
                    raise ImportFailure("An OMF dissolve with explicit inputs must be rendered before export.")
                if -3 in args:
                    points = self.varying_control(args[-3], 1)
                    if points[0][0] != 0 or points[-1][0] != 1 or any(time != level for time, level in points):
                        raise ImportFailure("A non-standard OMF dissolve must be rendered before export.")
                a, b = timeline + start - begin, timeline + end - begin
                for clip in groups[index - 1][2]:
                    self.fade(clip, "out", end - start, b - clip["time"] - clip["duration"])
                for clip in groups[index][2]:
                    self.fade(clip, "in", end - start, clip["time"] - a)
            return output
        if kind == "SCLP":
            uid = o.uid(segment, "OMFI:SCLP:SourceID")
            if uid is None or uid == (0, 0, 0):
                return []  # original source: nothing further to read
            mob = self.mobs.get(uid)
            if mob is None:
                raise ImportFailure("An OMF clip refers to a missing source description.")
            track = o.int(segment, "OMFI:SCLP:SourceTrackID", -1, False)
            slot = self.slot_named(mob, track)
            if slot is None:
                raise ImportFailure("An OMF clip refers to a missing source track.")
            key = (uid, track)
            if key in chain:
                raise ImportFailure("The OMF source references contain a cycle.")
            # StartTime is in this clip's own edit units.
            start = Fraction(o.int(segment, "OMFI:SCLP:StartTime", 0)) / edit_rate + begin
            source_rate = o.rational(slot, "OMFI:MSLT:EditRate")
            desc = o.ref(slot, "OMFI:MSLT:TrackDesc")
            origin = Fraction(o.int(desc, "OMFI:TRKD:Origin", 0)) / source_rate if desc is not None else Fraction(0)
            if o.cls(mob) == "SMOB" and o.ref(mob, "OMFI:SMOB:MediaDescription") is not None \
                    and o.cls(o.ref(mob, "OMFI:SMOB:MediaDescription")) in ("WAVD", "AIFD"):
                self.count += 1
                if self.count > MAX_CLIPS:
                    raise ImportFailure("The OMF contains too many clips.")
                clips = [{"source": self.media(mob, slot), "time": timeline, "offset": start + origin,
                          "duration": duration, "gain": gain, "fade_in": Fraction(0), "fade_out": Fraction(0),
                          "fade_in_offset": Fraction(0), "fade_out_offset": Fraction(0)}]
            else:
                inner = o.ref(slot, "OMFI:MSLT:Segment")
                if inner is None:
                    raise ImportFailure("An OMF source track has no content.")
                clips = self.walk(inner, source_rate, start + origin, duration, timeline, gain, depth + 1, chain + (key,))
            for direction, label in (("in", "In"), ("out", "Out")):
                fade = Fraction(o.int(segment, f"OMFI:SCLP:Fade{label}Length", 0)) / edit_rate
                kind_value = o.int(segment, f"OMFI:SCLP:Fade{label}Type", 0)
                if not fade or not kind_value:
                    continue
                if kind_value != 1 or not 0 < fade <= length:
                    raise ImportFailure("A non-linear or invalid OMF clip fade must be rendered before export.")
                for clip in clips:
                    offset = (begin + clip["time"] - timeline if direction == "in"
                              else length - begin - (clip["time"] + clip["duration"] - timeline))
                    if offset < 0:
                        raise ImportFailure("An OMF fade extends outside its clip.")
                    self.fade(clip, direction, fade, offset)
            return clips
        if kind == "SLCT":
            selected = o.ref(segment, "OMFI:SLCT:Selected")
            if selected is None:
                raise ImportFailure("An OMF selector has no chosen audio.")
            return self.walk(selected, edit_rate, begin, duration, timeline, gain, depth + 1, chain)
        if kind == "NEST":
            slots = o.refs(segment, "OMFI:NEST:Slots")
            if not slots:
                raise ImportFailure("An OMF nested scope is empty.")
            if self.audition and len(slots) == 2 and self.effect_id(slots[-1]) == MONO_GAIN:
                source, value, pan = self.audition_scoped_gain(slots, o.int(segment, "OMFI:CPNT:Length"))
                clips = self.walk_gain(source, value, length, edit_rate, begin, duration, timeline, gain, depth, chain)
                for clip in clips:
                    clip["pan"] = pan
                return clips
            return self.walk(slots[-1], edit_rate, begin, duration, timeline, gain, depth + 1, chain)
        if kind == "EFFE":
            name = self.effect_id(segment)
            rendering = o.ref(segment, "OMFI:EFFE:FinalRendering")
            if name in GAINS:
                source, value = self.single_input_effect(segment)
                return self.walk_gain(source, value, length, edit_rate, begin, duration, timeline, gain, depth, chain)
            slots = o.refs(segment, "OMFI:EFFE:EffectSlots")
            inputs = [o.ref(s, "OMFI:ESLT:ArgValue") for s in slots if o.int(s, "OMFI:ESLT:ArgID", 0) == -1]
            if rendering is not None:
                self.warn(f"Using rendered audio for {name or 'an effect'}.")
                return self.walk(rendering, edit_rate, begin, duration, timeline, gain, depth + 1, chain)
            if len(inputs) == 1:
                self.warn(f"Effect omitted: {name or 'unnamed'}. Render it before export if it must be preserved.")
                return self.walk(inputs[0], edit_rate, begin, duration, timeline, gain, depth + 1, chain)
            raise ImportFailure(f"Unsupported OMF effect: {name or 'unnamed'}. Render it before export.")
        raise ImportFailure(f"Unsupported OMF audio structure: {kind or 'unknown'}. Render its audio before export.")

    def read(self):
        bento = Bento(self.path)
        try:
            self.o = Omf(bento)
            o = self.o
            writers = o.refs(o.header, "OMFI:HEAD:IdentificationList")
            self.audition = any(o.string(item, "OMFI:IDNT:ProductName") == AUDITION_WRITER for item in writers)
            self.mobs, self.mobdata = {}, {}
            self.duplicate_media_ids = set()
            for mob in o.refs(o.header, "OMFI:HEAD:Mobs"):
                uid = o.uid(mob, "OMFI:MOBJ:MobID")
                if uid is not None:
                    self.mobs[uid] = mob
            for data in o.refs(o.header, "OMFI:HEAD:MediaData"):
                uid = o.uid(data, "OMFI:MDAT:MobID")
                if uid is not None:
                    if uid in self.mobdata:
                        self.duplicate_media_ids.add(uid)
                    self.mobdata[uid] = data
            compositions = [m for m in self.mobs.values() if o.cls(m) == "CMOB"]
            primary = [m for m in o.refs(o.header, "OMFI:HEAD:PrimaryMobs") if o.cls(m) == "CMOB"]
            referenced = set()
            for mob in compositions:
                stack = [o.ref(s, "OMFI:MSLT:Segment") for s in o.refs(mob, "OMFI:MOBJ:Slots")]
                seen = 0
                while stack and seen < 100000:
                    item = stack.pop(); seen += 1
                    if item is None:
                        continue
                    if o.cls(item) == "SCLP":
                        uid = o.uid(item, "OMFI:SCLP:SourceID")
                        if uid in self.mobs:
                            referenced.add(self.mobs[uid])
                    for name in ("OMFI:SEQU:Components", "OMFI:NEST:Slots", "OMFI:EFFE:EffectSlots"):
                        stack.extend(o.refs(item, name))
                    for name in ("OMFI:SLCT:Selected", "OMFI:ESLT:ArgValue", "OMFI:TRAN:Effect"):
                        stack.append(o.ref(item, name))
            def audible(mob):
                return any(self.kind(s) in SOUND or self.kind(o.ref(s, "OMFI:MSLT:Segment") or s) in SOUND
                           for s in o.refs(mob, "OMFI:MOBJ:Slots"))
            choices = [m for m in (primary or [m for m in compositions if m not in referenced]) if audible(m)]
            if len(choices) != 1:
                raise ImportFailure("Export one audio timeline per OMF; no unique audio composition was found.")
            composition = choices[0]
            tracks = []
            boundaries = [(Fraction(0), Fraction(0))]
            timecodes = []
            picture_slots = []
            for slot in o.refs(composition, "OMFI:MOBJ:Slots"):
                segment = o.ref(slot, "OMFI:MSLT:Segment")
                if segment is not None and o.cls(segment) == "TCCP":
                    frames = o.int(segment, "OMFI:TCCP:Start")
                    nominal = o.int(segment, "OMFI:TCCP:FPS", signed=False)
                    drop = o.int(segment, "OMFI:TCCP:Drop", signed=False)
                    desc = o.ref(slot, "OMFI:MSLT:TrackDesc")
                    rate = o.rational(slot, "OMFI:MSLT:EditRate")
                    origin = o.int(desc, "OMFI:TRKD:Origin", 0) if desc is not None else 0
                    if frames is not None and nominal and drop in (0, 1) and rate > 0 and nominal == round(rate):
                        timecodes.append({"frames": frames, "rate": rate, "nominal": nominal,
                                          "drop": bool(drop), "position": -Fraction(origin) / rate})
                    else:
                        self.warn("OMF timecode metadata is incomplete or inconsistent.")
                    continue
                kind = self.kind(segment)
                if kind == PICTURE:
                    picture_slots.append((slot, segment))
                    continue
                if kind not in SOUND:
                    if segment is not None:
                        self.warn("Markers and other non-audio OMF segments are not imported.")
                    continue
                if len(tracks) >= MAX_TRACKS:
                    raise ImportFailure("The OMF contains more than 256 audio tracks.")
                edit_rate = o.rational(slot, "OMFI:MSLT:EditRate")
                if not 0 < edit_rate <= 768000:
                    raise ImportFailure("An OMF track has an invalid edit rate.")
                desc = o.ref(slot, "OMFI:MSLT:TrackDesc")
                origin = Fraction(o.int(desc, "OMFI:TRKD:Origin", 0)) / edit_rate if desc is not None else Fraction(0)
                length = Fraction(o.int(segment, "OMFI:CPNT:Length", 0)) / edit_rate
                name = o.string(desc, "OMFI:TRKD:TrackName") if desc is not None else ""
                name = name or f"Audio {len(tracks) + 1}"
                segment, mixer = self.track_mixer(segment, name, -origin, length)
                raw = self.walk(segment, edit_rate, Fraction(0), length, -origin)
                pans = {clip.pop("pan", None) for clip in raw}
                if pans - {None}:
                    if len(pans) != 1 or "pan" in mixer:
                        raise ImportFailure(f"Audition OMF track {name!r} has different clip pans. "
                                            "Render the clip pans before export.")
                    mixer["pan"] = pans.pop()
                boundaries.append((-origin, length - origin))
                for clip in raw:
                    if clip["offset"] < 0 or clip["duration"] <= 0:
                        raise ImportFailure("An OMF clip has an invalid source interval.")
                tracks.append({"name": name, "clips": raw, **mixer})
            if not any(t["clips"] for t in tracks):
                raise ImportFailure("The OMF contains no usable audio clips.")
            timecode = timecodes[0] if timecodes else None
            if timecodes and any(tc != timecode for tc in timecodes[1:]):
                self.warn("OMF composition has conflicting timecode slots.")
                timecode = None
            return {"version": o.version, "name": o.string(composition, "OMFI:MOBJ:Name") or self.path.stem,
                    "start": min(start for start, _ in boundaries),
                    "end": max(end for _, end in boundaries), "time_reference": timecode, "sources": self.sources,
                    "tracks": tracks, "warnings": self.warnings, "video": self.reference_video(picture_slots)}
        finally:
            bento.close()
