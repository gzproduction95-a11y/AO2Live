#!/usr/bin/env python3
"""Read an AAF into a bounded interchange manifest; audio decoding stays native.

Adapted from OmaAudio 0.2.0-beta.1 (MIT). The caller owns the scratch directory
and receives source and timeline positions as rational seconds.
"""
from fractions import Fraction
from pathlib import Path
import math
from tempfile import TemporaryDirectory
import wave

import aaf2
from aaf2 import components as C, mobs as M, essence as E, video as dnx
from aaf2.exceptions import AAFError
from aaf2.misc import ConstantValue, TaggedValue, VaryingValue
from aaf2.mobslots import TimelineMobSlot

from ..media import ConversionError, ffmpeg
from ..timeline import DROP_FRAME_RATES, FRAME_RATES, ZERO, automation_interval, automation_points
from ..video import check_video

MAX_CLIPS = 100000
MAX_SOURCES = 10000
MAX_TRACKS = 256
DNX_HEADER_SIZE = 640
PICTURE_READ_SIZE = 1024 * 1024
GAIN_IDS = {'9d2ea894-0968-11d3-8a38-0050040ef7d2','9d2ea895-0968-11d3-8a38-0050040ef7d2'}
# Level parameters: the SMPTE amplitude multiplier and Avid's clip-gain ratio (both linear).
AMPLITUDE_ID = 'e4962321-2267-11d3-8a4c-0050040ef7d2'
AMPLITUDE_IDS = {AMPLITUDE_ID, '47c00f7d-fb55-11d3-9ff7-0004ac969f50'}
GAIN_FLAG_IDS = {'922d458d-8f22-11d4-a03c-0004ac969f50'}   # Avid PanVol_IsTrimGainEffect
# Avid Media Composer audio-dissolve controls: Curve Type, AFX_TRANS_LEN,
# AvidParameterByteOrder, AvidEffectID and MC AVX2 EFFECT VERSION.
AVID_CURVE_TYPE = '8134fc48-3bd6-4904-9520-7a6360cc7127'
AVID_DISSOLVE_METADATA = {AVID_CURVE_TYPE, '8ba0916a-7c0b-41e4-b2da-c817048cbf5d', 'c0038672-a8cf-11d3-a05b-006094eb75cb',
                          '93994bd6-a81d-11d3-a05b-006094eb75cb', '8af7a5dc-367b-4919-afc7-5ca00a5bd558'}
DISSOLVE_IDS = {'0c3bea41-fc05-11d2-8a29-0050040ef7d2','0c3bea42-fc05-11d2-8a29-0050040ef7d2'}
COMBINER_ID = '6b46dd7a-132d-4856-ab21-8b751d8462ec'
LINEAR_ID = '5b6c85a4-0ede-11d3-80a9-006008143e6f'
CONSTANT_ID = '5b6c85a5-0ede-11d3-80a9-006008143e6f'
MONO_PAN_ID = '9d2ea893-0968-11d3-8a38-0050040ef7d2'
PAN_ID = 'e4962322-2267-11d3-8a4c-0050040ef7d2'
RATIONAL_ID = '03010100-0000-0000-060e-2b3401040101'
INT32_ID = '01010700-0000-0000-060e-2b3401040101'
AVID_TIMELINE_ATTRIBUTES = '107f8331-1914-4234-b2c4-5a3eb755b7ca'
AVID_PANNER_KIND = 'c72888dd-e6d7-4dce-85ce-cece8c2949e5'
AVID_PANNER_KIND_TYPE = '3659b342-4f19-4316-9309-f139434a94e5'
# Avid Media Composer's stereo panner adds surround controls and a default pan.
# Read the actual Pan value only for the identified stereo panner.
AVID_STEREO_PAN_METADATA = {
    '9900d01e-ed98-4ed0-8154-5c570966978a',  # AvidLFEGain
    '00e66930-3804-4c78-a69a-9c2fbf994e01',  # AvidCh1DivergenceFront
    '27a3aa5f-82da-4937-8cd9-225e06a3e87d',  # AvidCh1PositionRear
    'e9e9f37e-1029-4cf3-8ab8-6ec719e07647',  # AvidDefaultPan
    '362ff27f-507e-4a22-bc2c-154b4d93c45b',  # AvidCh1DivergenceFrontRear
    'c86a0c96-3e8b-4bab-9791-c337c9575316',  # AvidCh1PositionFrontRear
    '81ae2ba3-7ddc-41bf-bb21-512d538d1f1f',  # AvidCh1FrontCenterPercent
    'a6de37cc-0c3f-4ba1-86f1-17db7a153cb2',  # AvidCh1SideCenterPercent
    'a7c17fcc-d77e-4892-a653-688bd618aa41',  # AvidCh1DivergenceRear
}


class ImportFailure(Exception):
    pass


class UnsupportedPicture(ConversionError):
    pass


def prop(obj, key, default=None):
    p = obj.get(key, None)
    return default if p is None or p.value is None else p.value


def fraction(value):
    try:
        result = Fraction(value)
    except (ValueError, TypeError, ZeroDivisionError, OverflowError) as exc:
        raise ImportFailure("The AAF contains an invalid time or sample rate.") from exc
    if abs(result.numerator) > 2**63 or result.denominator > 10**9:
        raise ImportFailure("An AAF time value exceeds the supported range.")
    return result


def rate(slot):
    value = fraction(prop(slot, "EditRate", 0))
    if not 0 < value <= 768000:
        raise ImportFailure("An AAF track has an invalid edit rate.")
    return value


def references_audio(segment, depth=0):
    """True when a segment (searched a few levels deep) points at a real source."""
    if segment is None or depth > 12:
        return False
    if isinstance(segment, C.SourceClip):
        try:
            return segment.mob is not None
        except Exception:
            return False
    children = []
    if isinstance(segment, C.Sequence): children = list(segment.components)
    elif isinstance(segment, C.OperationGroup): children = list(segment.segments)
    elif isinstance(segment, C.NestedScope): children = [s.segment for s in segment.slots]
    elif isinstance(segment, C.Selector): children = [prop(segment, 'Selected', None)]
    return any(references_audio(child, depth + 1) for child in children)


def picture(obj):
    return str(getattr(obj, "media_kind", "")).lower() == "picture"


def sound(obj):
    return str(getattr(obj, "media_kind", "")).lower() in ("sound", "legacysound")


def track_effect_input(segment, allowed_inner):
    inputs = list(segment.segments)
    if len(inputs) != 1 or not sound(inputs[0]) or inputs[0].length != segment.length:
        return None
    inner = inputs[0]
    if isinstance(inner, C.Sequence):
        return inner
    if (isinstance(inner, C.OperationGroup) and str(inner.operation.auid) in allowed_inner
            and not prop(inner.operation, "IsTimeWarp", False) and prop(inner, "Rendering") is None):
        wrapped = list(inner.segments)
        if (len(wrapped) == 1 and isinstance(wrapped[0], C.Sequence) and sound(wrapped[0])
                and wrapped[0].length == inner.length):
            return inner
    return None


def media_locators(descriptor):
    return [str(location) for locator in prop(descriptor, "Locator", [])
            if (location := prop(locator, "URLString", prop(locator, "Path", "")))]


def source_time_reference(mob, media_slot):
    """Read the timecode at the first sample or frame of a file source."""
    position = ZERO
    visited = set()
    try:
        while mob is not None and isinstance(media_slot, TimelineMobSlot):
            key = str(mob.mob_id), media_slot.slot_id
            if key in visited or len(visited) >= 64:
                return None
            visited.add(key)
            edit_rate = rate(media_slot)
            slots = [slot for slot in mob.slots
                     if isinstance(slot, TimelineMobSlot) and isinstance(slot.segment, C.Timecode)]
            if slots:
                primary = [slot for slot in slots if prop(slot, "PhysicalTrackNumber") == 1]
                choices = primary or slots
                if len(choices) != 1:
                    return None
                tc_slot = choices[0]
                tc_rate = rate(tc_slot)
                tc = tc_slot.segment
                frame = (position - fraction(prop(media_slot, "Origin", 0)) / edit_rate
                         + fraction(prop(tc_slot, "Origin", 0)) / tc_rate) * tc_rate
                if (tc_rate not in FRAME_RATES or tc.fps != round(tc_rate)
                        or (tc.drop and tc_rate not in DROP_FRAME_RATES)
                        or frame.denominator != 1 or not 0 <= frame < tc.length):
                    return None
                return {"frames": tc.start + int(frame), "rate": tc_rate, "nominal": tc.fps,
                        "drop": tc.drop}
            segment = media_slot.segment
            if not isinstance(segment, C.SourceClip) or not 0 <= position < segment.length / edit_rate:
                return None
            mob, media_slot = segment.mob, segment.slot
            if media_slot is None:
                return None
            position += fraction(segment.start) / edit_rate + fraction(prop(media_slot, "Origin", 0)) / rate(media_slot)
    except (AAFError, ImportFailure, KeyError, TypeError, ValueError, AttributeError, IndexError):
        # Optional provenance must not stop extraction of otherwise valid essence.
        return None
    return None


def gain_curve(parameter):
    try:
        curve = [(fraction(prop(point, "Time", 0)), float(prop(point, "Value", 0)))
                 for point in prop(parameter, "PointList", [])]
    except (TypeError, ValueError, OverflowError) as exc:
        raise ImportFailure("An AAF gain keyframe is invalid.") from exc
    if not curve or any(not math.isfinite(value) or value < 0 for _, value in curve):
        raise ImportFailure("An AAF gain keyframe is invalid.")
    return curve


def pan_controls(parameter, start, length):
    """Read AS-01 static, linear, or stepped track pan positions."""
    if not isinstance(parameter, (ConstantValue, VaryingValue)) or str(parameter.typedef.auid) != RATIONAL_ID:
        raise ValueError("unsupported pan parameter")
    if isinstance(parameter, ConstantValue):
        interpolation = None
        values = [prop(parameter, "Value")]
    else:
        interpolation = prop(parameter, "Interpolation")
        if interpolation is None or str(interpolation.auid) not in (CONSTANT_ID, LINEAR_ID):
            raise ValueError("unsupported pan interpolation")
        points = [(prop(point, "Time"), prop(point, "Value")) for point in prop(parameter, "PointList", [])]
        times = [time for time, _ in points]
        if (len(points) > MAX_CLIPS
                or any(not isinstance(time, Fraction) for time in times)
                or any(first > second for first, second in zip(times, times[1:]))):
            raise ValueError("invalid pan keyframes")
        values = [value for _, value in points]
    if not values or any(not isinstance(value, Fraction) or not 0 <= value <= 1 for value in values):
        raise ValueError("invalid pan value")
    if all(value == values[0] for value in values):
        return {"pan": float(2 * values[0] - 1)}
    curve = automation_points(((time * length, float(2 * value - 1)) for time, value in points),
                              stepped=str(interpolation.auid) == CONSTANT_ID)
    envelope = [(start + time, value) for time, value in automation_interval(curve, ZERO, length)]
    return {"pan": envelope[0][1], "pan_envelope": envelope}


def picture_issue(timeline, duration, name, status, error):
    return {"time": timeline, "offset": Fraction(0), "duration": duration, "path": None, "name": name,
            "issue": {"kind": "video", "status": status, "locator": name, "error": error}}


class Reader:
    def __init__(self, path, scratch, relinker):
        self.path = Path(path).resolve(strict=True)
        self.scratch = Path(scratch).resolve(strict=True)
        self.relinker = relinker
        self.sources = []
        self.source_ids = {}
        self.extracted = {}
        self.picture_sources = {}
        self.picture_bytes = 0
        self.combined = {}
        self.warnings = []
        self.count = 0
        self.visits = 0
        self.resolve_tail_fade = False

    def warn(self, message):
        if message not in self.warnings:
            if len(self.warnings) >= 200:
                raise ImportFailure("The AAF has too many unsupported elements to import reliably.")
            self.warnings.append(message)

    def clip_envelope(self, curve, length):
        """Clip-local rational seconds and gain, clipped to the edit."""
        result = []
        for f, v in automation_interval(curve, ZERO, length):
            if v > 4:
                self.warn("AAF volume keyframes above +12 dB were limited to +12 dB.")
                v = 4.0
            result.append((f, v))
        return [list(point) for point in automation_points(result)]

    def track_gain(self, segment, start, length, name):
        """Lift the outer AS-01 gain wrapper into the track mixer."""
        if (not isinstance(segment, C.OperationGroup) or str(segment.operation.auid) not in GAIN_IDS
                or prop(segment.operation, "IsTimeWarp", False) or prop(segment, "Rendering") is not None):
            return segment, {}
        source = track_effect_input(segment, {MONO_PAN_ID})
        if source is None or length <= 0:
            return segment, {}
        parameters = list(segment.parameters)
        if len(parameters) != 1 or str(parameters[0].parameterdef.auid) != AMPLITUDE_ID:
            return segment, {}

        parameter = parameters[0]
        if parameter.__class__.__name__ == 'ConstantValue':
            try:
                gain = float(prop(parameter, "Value"))
            except (TypeError, ValueError, OverflowError) as exc:
                raise ImportFailure("An AAF track gain is invalid.") from exc
            if not math.isfinite(gain) or gain < 0:
                raise ImportFailure("An AAF track gain is invalid.")
            return source, {"volume": gain}
        if parameter.__class__.__name__ != 'VaryingValue':
            return segment, {}

        interpolation = prop(parameter, "Interpolation")
        curve = gain_curve(parameter)
        kind = str(interpolation.auid) if interpolation else None
        if (kind not in (LINEAR_ID, CONSTANT_ID)
                or any(t0 > t1 for (t0, _), (t1, _) in zip(curve, curve[1:]))):
            self.warn(f"AAF track {name!r} has unsupported volume keyframes. Gain stays on its source clips.")
            return segment, {}
        points = automation_points(((time * length, value) for time, value in curve), stepped=kind == CONSTANT_ID)
        envelope = [(start + time, value) for time, value in automation_interval(points, ZERO, length)]
        return source, {"volume": envelope[0][1], "volume_envelope": envelope}

    def track_pan(self, segment, start, length, name, avid):
        if (not isinstance(segment, C.OperationGroup) or str(segment.operation.auid) != MONO_PAN_ID
                or prop(segment.operation, "NumberInputs") != 1
                or prop(segment.operation, "IsTimeWarp", False) or prop(segment, "Rendering") is not None):
            return segment, {}
        source = track_effect_input(segment, GAIN_IDS)
        if source is None or length <= 0:
            return segment, {}
        try:
            parameters = {str(parameter.auid): parameter for parameter in segment.parameters}
            pan = parameters.pop(PAN_ID, None)
            if parameters:
                panner = parameters.pop(AVID_PANNER_KIND, None)
                if (not avid or not isinstance(panner, ConstantValue)
                        or str(panner.typedef.auid) != AVID_PANNER_KIND_TYPE
                        or prop(panner, "Value") != "AvidPannerKind_Stereo"
                        or parameters.keys() - AVID_STEREO_PAN_METADATA):
                    raise ValueError("unsupported panner metadata")
            mixer = pan_controls(pan, start, length)
        except (AAFError, KeyError, TypeError, ValueError, ZeroDivisionError) as exc:
            detail = str(exc) if type(exc) is ValueError else "invalid pan metadata"
            self.warn(f"AAF track {name!r} has {detail}. Supply rendered audio to preserve its pan.")
            mixer = {}
        return source, mixer

    def avid_track_mute(self, slot, name):
        if not isinstance(slot, TimelineMobSlot):
            return {}
        attributes = slot.get("TimelineMobAttributeList")
        if attributes is None or str(attributes.propertydef.auid) != AVID_TIMELINE_ATTRIBUTES:
            return {}
        flags = {}
        for label in ("Mute", "Solo"):
            matches = [tag for tag in (attributes.value or []) if isinstance(tag, TaggedValue)
                       and tag.name == f"AudioMixerComp{label}"]
            if not matches:
                continue
            tag = matches[0]
            try:
                value = tag.value
                if (len(matches) != 1 or str(getattr(tag.value_typedef, "auid", None)) != INT32_ID
                        or type(value) is not int or value not in (0, 1)):
                    raise ValueError("invalid mixer flag")
            except (AAFError, KeyError, TypeError, ValueError):
                self.warn(f"AAF track {name!r} has invalid Avid {label.lower()} metadata.")
                continue
            flags[label] = bool(value)
        if flags.get("Solo"):
            self.warn(f"AAF track {name!r} is soloed in Media Composer. Solo was not applied.")
        return {"mute": flags["Mute"]} if "Mute" in flags else {}

    def locate(self, descriptor, mob, kind="audio"):
        locators = media_locators(descriptor)
        self.last_locator = locators[0] if locators else None
        expected = {}
        if kind == "audio":
            channels = int(prop(descriptor, "Channels", 0))
            rate = fraction(prop(descriptor, "AudioSamplingRate", 0))
            bits = int(prop(descriptor, "QuantizationBits", 0))
            if channels > 0:
                expected["channels"] = channels
            if rate > 0 and rate.denominator == 1:
                expected["sample_rate"] = int(rate)
                length = int(prop(descriptor, "Length", 0))
                if length > 0 and fraction(prop(descriptor, "SampleRate", 0)) == rate:
                    expected["sample_frames"] = length
            if bits > 0:
                expected["bit_depth"] = bits
        return str(self.relinker.resolve(locators, mob.name or "unnamed source", kind, expected) or "")

    def media(self, mob, slot):
        descriptor = mob.descriptor
        if isinstance(descriptor, E.MultipleDescriptor):
            descriptors = list(prop(descriptor, "FileDescriptors", []))
            matches = [d for d in descriptors if prop(d, "LinkedSlotID") == slot.slot_id]
            if not matches and not any(prop(d, "LinkedSlotID") is not None for d in descriptors):
                # Unlinked (Avid camera media: one picture and one multichannel
                # sound descriptor): the only sound descriptor serves every sound
                # track, which picks its channel by physical track number.
                matches = [d for d in descriptors if isinstance(d, (E.SoundDescriptor, E.WAVEDescriptor, E.AIFCDescriptor))]
            if len(matches) != 1:
                raise ImportFailure("An AAF multichannel source has an ambiguous descriptor. Export one track per channel from the editing application.")
            descriptor = matches[0]
        if not isinstance(descriptor, (E.SoundDescriptor, E.WAVEDescriptor, E.AIFCDescriptor)):
            raise ImportFailure(f"Unsupported AAF audio container: {descriptor.__class__.__name__}. Export WAV audio from the editing application.")
        channels = int(prop(descriptor, "Channels", 0))
        physical = prop(slot, "PhysicalTrackNumber", None)
        channel = int(physical)-1 if physical is not None and channels != 1 else -1
        if channel < -1 or (channels and channel >= channels):
            raise ImportFailure("An AAF source refers to an invalid audio channel.")
        key = (str(mob.mob_id), channel)
        if key in self.source_ids:
            return self.source_ids[key]
        if len(self.sources) >= MAX_SOURCES:
            raise ImportFailure("The AAF contains too many audio sources.")
        essence = mob.essence
        if essence is not None:
            mob_key = str(mob.mob_id)
            if mob_key not in self.extracted:
                output = self.scratch / f"essence-{len(self.extracted)}.wav"
                stream = essence.open('r')
                if isinstance(descriptor, E.PCMDescriptor):
                    sample_rate = fraction(prop(descriptor, "AudioSamplingRate", prop(descriptor, "SampleRate", 0)))
                    bits = int(prop(descriptor, "QuantizationBits", 0))
                    align = int(prop(descriptor, "BlockAlign", 0))
                    if not 1 <= channels <= 32 or sample_rate.denominator != 1 or not 8000 <= sample_rate <= 768000 or bits not in (8,16,24,32) or align != channels*(bits//8):
                        raise ImportFailure("The embedded AAF PCM layout is unsupported. Export separate WAV media.")
                    # Streams may be padded to the container's block size; the
                    # descriptor's Length (frames) says how much is audio.
                    declared = int(prop(descriptor, "Length", 0) or 0)
                    remaining = declared * align if declared > 0 else None
                    with wave.open(str(output), 'wb') as wav:
                        wav.setparams((channels,bits//8,int(sample_rate),0,'NONE','not compressed'))
                        while remaining is None or remaining > 0:
                            want = align * 16384 if remaining is None else min(align * 16384, remaining)
                            block = stream.read(want)
                            if not block: break
                            if remaining is not None: remaining -= len(block)
                            elif len(block) % align:
                                block = block[:len(block) - len(block) % align]   # trailing padding
                            wav.writeframesraw(block)
                        if remaining:
                            raise ImportFailure("The embedded AAF audio is truncated.")
                else:
                    with output.open('xb') as target:
                        while True:
                            block = stream.read(1024*1024)
                            if not block: break
                            target.write(block)
                self.extracted[mob_key] = str(output)
            path = self.extracted[mob_key]
            original = str(self.path)
        else:
            path = self.locate(descriptor,mob)
            original = self.last_locator
        entry = {"path":path,"original":original,"name":mob.name or Path(path).name,"channel":channel,
                 "mono": channel >= 0 or channels == 1, "timecode": source_time_reference(mob, slot)}
        index = len(self.sources)
        self.sources.append(entry)
        self.source_ids[key] = index
        return index

    def fade(self, clip, direction, length, offset):
        if length <= 0 or offset >= length:
            return
        key = 'fade_' + direction
        if clip[key]:
            raise ImportFailure("Overlapping AAF fade envelopes must be rendered in the editing application before export.")
        clip[key] = length
        clip[key+'_offset'] = offset

    def source_fades(self, segment, clips, edit_rate, begin, duration, timeline):
        length = fraction(segment.length)/edit_rate
        for direction, label in (('in','In'),('out','Out')):
            fade = fraction(prop(segment,'Fade'+label+'Length',0))/edit_rate
            if not fade:
                continue
            kind = prop(segment,'Fade'+label+'Type',None)
            if kind == 'FadeNone':
                continue
            if kind != 'FadeLinearAmp' or not 0 < fade <= length:
                raise ImportFailure("A non-linear or invalid AAF source fade must be rendered in the editing application before export.")
            for clip in clips:
                offset = (begin+clip['time']-timeline if direction=='in' else
                          length-begin-(clip['time']+clip['duration']-timeline))
                if offset < 0:
                    raise ImportFailure("An AAF fade extends outside its source clip.")
                self.fade(clip,direction,fade,offset)
        return clips

    def walk(self, segment, edit_rate, begin, duration, timeline, gain=1.0, depth=0, chain=()):
        """Flatten a selected interval, with all positions kept as exact seconds."""
        self.visits += 1
        if depth > 64 or self.visits > MAX_CLIPS*10:
            raise ImportFailure("The AAF contains a cyclic or excessively complex timeline.")
        if duration <= 0:
            return []
        if begin < 0:
            raise ImportFailure("The AAF requests audio before the beginning of a source.")
        if isinstance(segment,C.Filler):
            return []
        if isinstance(segment,C.Sequence):
            if begin+duration > fraction(segment.length)/edit_rate:
                raise ImportFailure("An AAF source reference lies outside its sequence.")
            output = []
            groups = []
            transitions = []
            cursor = Fraction(0)
            for component in segment.components:
                length = fraction(component.length)/edit_rate
                if length < 0:
                    raise ImportFailure("An AAF segment has a negative length.")
                if isinstance(component,C.Transition):
                    cursor -= length
                    transitions.append((cursor,cursor+length,component,len(groups)))
                    continue
                left,right = max(cursor,begin),min(cursor+length,begin+duration)
                clips = self.walk(component,edit_rate,left-cursor,right-left,timeline+left-begin,gain,depth+1,chain) if right > left else []
                groups.append((cursor,cursor+length,clips,isinstance(component,C.Filler)))
                output.extend(clips)
                cursor += length
            for start,end,transition,index in transitions:
                if index==0 or index>=len(groups) or groups[index-1][1]!=end or groups[index][0]!=start:
                    raise ImportFailure("An AAF transition has no matching adjacent clips.")
                operation = prop(transition,"OperationGroup",None)
                # Resolve 21.2.1 exports a linear tail-to-silence one edit unit
                # shorter than its rendered fade. Keep the edit boundary fixed.
                tail_extension = Fraction(0)
                if (self.resolve_tail_fade and groups[index][3] and not groups[index-1][3]
                        and operation is not None and str(operation.operation.auid) == '0c3bea41-fc05-11d2-8a29-0050040ef7d2'
                        and prop(transition, "CutPoint") == transition.length
                        and start - groups[index-1][0] >= 1 / edit_rate):
                    tail_extension = 1 / edit_rate
                if end <= begin or start - tail_extension >= begin+duration: continue
                name = str(operation.operation.name if operation else "")
                # Where it is, from the timeline's start, so it can be found in the editor.
                seconds = int(max(Fraction(0), timeline+start-begin))
                at = f"{seconds//3600:02d}:{seconds//60%60:02d}:{seconds%60:02d}"
                if operation is None or str(operation.operation.auid) not in DISSOLVE_IDS:
                    raise ImportFailure(f"Unsupported AAF transition: {name or 'unnamed'}, {at} into the timeline. Render the transition in the editing application before export.")
                parameters = list(operation.parameters)
                resolve_percent_ramp = False
                for parameter in parameters:
                    parameter_id = str(parameter.parameterdef.auid)
                    if parameter_id in AVID_DISSOLVE_METADATA:
                        # Avid Media Composer's dissolve carries its own descriptive
                        # controls instead of a Level curve.
                        if parameter_id == AVID_CURVE_TYPE:
                            self.warn("Avid audio dissolves were imported as linear crossfades; listen to each join.")
                        continue
                    points = list(prop(parameter,"PointList",[]))
                    interpolation = prop(parameter,'Interpolation',None)
                    def near(value, expected):
                        try: return abs(float(value) - expected) < 1e-6
                        except (TypeError, ValueError, OverflowError): return False
                    # A straight ramp from silence to full: Level 0 to 1 as the AAF
                    # standard has it, or 0 to 100 (per cent) as Resolve writes it.
                    full = 100 if len(points)==2 and near(prop(points[1],'Value',-1), 100) else 1
                    if (parameter_id != 'e4962320-2267-11d3-8a4c-0050040ef7d2'
                        or len(points)!=2 or interpolation is None or str(interpolation.auid)!=LINEAR_ID
                        or not all(near(prop(pt,'Time',-1), t) and near(prop(pt,'Value',-1), v)
                                   for pt, (t, v) in zip(points, ((0, 0), (1, full))))):
                        raise ImportFailure(f"A non-standard AAF transition ({name or 'unnamed'}, {at} into the timeline) must be rendered in the editing application before export.")
                    resolve_percent_ramp = len(parameters) == 1 and full == 100
                a,b = timeline+start-begin,timeline+end-begin
                fade_out_length = end - start + (tail_extension if resolve_percent_ramp else 0)
                for clip in groups[index-1][2]:
                    self.fade(clip,'out',fade_out_length,b-clip['time']-clip['duration'])
                for clip in groups[index][2]:
                    self.fade(clip,'in',end-start,clip['time']-a)
            return output
        if isinstance(segment,C.SourceClip):
            # Resolve can round a reference length at each edit rate. Validate
            # the final sample interval against decoded media in the native reader.
            mob = segment.mob
            if mob is None:
                # An all-zero SourceID is AAF's "no further source": silence, like a filler.
                source_id = prop(segment,'SourceID',None)
                if source_id is None or set(str(source_id).replace('urn:smpte:umid:','').replace('.','')) <= {'0'}:
                    return []
                raise ImportFailure("An audio clip refers to missing AAF source metadata.")
            slot = segment.slot
            if slot is None:
                raise ImportFailure("An audio clip refers to a missing AAF source slot.")
            key = (str(mob.mob_id),int(slot.slot_id))
            if key in chain:
                raise ImportFailure("The AAF source references contain a cycle.")
            source_rate = rate(slot)
            start = fraction(segment.start)/edit_rate + begin
            origin = fraction(prop(slot,'Origin',0))/source_rate
            if isinstance(mob,M.SourceMob) and mob.descriptor is not None and (mob.essence is not None or isinstance(mob.descriptor,(E.SoundDescriptor,E.WAVEDescriptor,E.AIFCDescriptor,E.MultipleDescriptor))):
                self.count += 1
                if self.count > MAX_CLIPS: raise ImportFailure("The AAF contains too many clips.")
                clip = {'source':self.media(mob,slot),'time':timeline,'offset':start+origin,'duration':duration,'gain':gain,
                        'fade_in':Fraction(0),'fade_out':Fraction(0),
                        'fade_in_offset':Fraction(0),'fade_out_offset':Fraction(0)}
                clips = [clip]
            else:
                clips = self.walk(slot.segment,source_rate,start+origin,duration,timeline,gain,depth+1,chain+(key,))
            return self.source_fades(segment,clips,edit_rate,begin,duration,timeline)
        if isinstance(segment,C.Selector):
            selected = prop(segment,'Selected',None)
            if selected is None: raise ImportFailure("An AAF selector has no chosen audio.")
            return self.walk(selected,edit_rate,begin,duration,timeline,gain,depth+1,chain)
        if isinstance(segment,C.OperationGroup):
            name = str(segment.operation.name)
            if bool(prop(segment.operation,'IsTimeWarp',False)):
                raise ImportFailure(f"AAF time effect {name} must be rendered in the editing application before export.")
            rendering = prop(segment,'Rendering',None)
            if rendering is not None:
                self.warn(f"Using rendered audio for {name}.")
                return self.walk(rendering,edit_rate,begin,duration,timeline,gain,depth+1,chain)
            inputs = list(segment.segments)
            if str(segment.operation.auid) == COMBINER_ID:
                if not 1 <= len(inputs) <= 32:
                    raise ImportFailure("The AAF channel combiner has an invalid channel count.")
                channels = [self.walk(part,edit_rate,begin,duration,timeline,gain,depth+1,chain) for part in inputs]
                if any(len(c)!=1 for c in channels):
                    raise ImportFailure("An AAF channel combiner spans multiple edits. Export one track per channel from the editing application.")
                first = channels[0][0]
                fields = ('time','offset','duration','gain','fade_in','fade_out','fade_in_offset','fade_out_offset',
                          'envelope')
                if any(any(c[0].get(field)!=first.get(field) for field in fields) for c in channels[1:]):
                    raise ImportFailure("The AAF's combined channels have different timing or gain. Export one track per channel from the editing application.")
                key = tuple(c[0]['source'] for c in channels)
                if key not in self.combined:
                    if len(self.sources)>=MAX_SOURCES: raise ImportFailure("The AAF contains too many audio sources.")
                    self.combined[key] = len(self.sources)
                    self.sources.append({'channels':list(key),'name':self.sources[key[0]]['name']})
                return [{**first,'source':self.combined[key]}]
            if len(inputs)!=1:
                raise ImportFailure(f"AAF effect {name} has an unsupported channel layout. Export one track per channel from the editing application.")
            envelope = None
            if str(segment.operation.auid) in GAIN_IDS:
                for parameter in segment.parameters:
                    parameter_id = str(parameter.parameterdef.auid)
                    if parameter_id in GAIN_FLAG_IDS:
                        continue   # Avid's "is trim gain" marker: not a level
                    if parameter_id not in AMPLITUDE_IDS:
                        raise ImportFailure("An AAF gain parameter is unsupported. Render the effect in the editing application before export.")
                    if parameter.__class__.__name__ == 'VaryingValue':
                        curve = gain_curve(parameter)
                        if all(abs(v - curve[0][1]) < 1e-9 for _, v in curve):
                            value = curve[0][1]
                        else:
                            # Clip volume keyframes (Avid's clip gain automation) become
                            # the clip's volume envelope, times relative to this effect.
                            if envelope is not None:
                                raise ImportFailure("An AAF clip has more than one gain automation curve. Render its audio before export.")
                            interpolation = prop(parameter,'Interpolation',None)
                            kind = str(interpolation.auid) if interpolation else None
                            if kind not in (None, LINEAR_ID, CONSTANT_ID):
                                self.warn("Curved AAF volume keyframes were imported as straight lines between points.")
                            envelope = automation_points(sorted(curve, key=lambda point: point[0]),
                                                         stepped=kind == CONSTANT_ID)
                            value = 1.0
                    elif parameter.__class__.__name__ == 'ConstantValue':
                        value = float(prop(parameter,'Value',1))
                    else:
                        raise ImportFailure("An AAF gain parameter is unsupported.")
                    if not math.isfinite(value) or value < 0 or value > 64:
                        raise ImportFailure("An AAF clip gain is invalid.")
                    gain *= value
            else:
                self.warn(f"Effect omitted: {name}. Render this effect in the editing application if it must be preserved.")
            clips = self.walk(inputs[0],edit_rate,begin,duration,timeline,gain,depth+1,chain)
            if envelope:
                # VaryingValue times run 0..1 across the whole effect; place them on the timeline.
                length = fraction(segment.length)/edit_rate
                origin = timeline - begin
                for clip in clips:
                    if clip.get('envelope'):
                        raise ImportFailure("An AAF clip has nested gain automation. Render its audio before export.")
                    clip['envelope'] = [(origin + t*length - clip['time'], v) for t, v in envelope]
            return clips
        if isinstance(segment,C.NestedScope) and len(segment.slots)==1:
            return self.walk(segment.slots[0],edit_rate,begin,duration,timeline,gain,depth+1,chain)
        raise ImportFailure(f"Unsupported AAF audio structure: {segment.__class__.__name__}. Render its audio in the editing application before export.")

    def embedded_picture(self, descriptor, essence, source_rate):
        if not isinstance(descriptor, E.CDCIDescriptor):
            raise UnsupportedPicture("Only raw DNxHD and DNxHR picture essence are supported. "
                                     "Provide a rendered reference video.")
        sample_rate = fraction(prop(descriptor, "SampleRate", 0))
        if sample_rate not in FRAME_RATES or sample_rate != source_rate:
            raise UnsupportedPicture("The embedded picture sample rate is unsupported or differs from its source edit "
                                     "rate. Provide a rendered reference video.")
        count = prop(descriptor, "Length", 0)
        width, height = (prop(descriptor, key, 0) for key in ("StoredWidth", "StoredHeight"))
        declared_frame_size = prop(descriptor, "FrameSampleSize", 0)
        component_depth = prop(descriptor, "ComponentWidth", 0)
        compression = prop(descriptor, "Compression")
        if count <= 0 or width <= 0 or height <= 0 or declared_frame_size < 0:
            raise ConversionError("The embedded picture descriptor has invalid frame count, dimensions or frame size.")
        stream = essence.open("r")
        size = stream.seek(0, 2)
        stream.seek(0)
        if (size < count * DNX_HEADER_SIZE or size + self.picture_bytes > self.path.stat().st_size
                or (declared_frame_size and size != count * declared_frame_size)):
            raise ConversionError("The embedded picture stream size does not match its frame descriptor.")
        output = self.scratch / f"picture-{len(self.picture_sources)}.mov"
        try:
            with TemporaryDirectory(prefix="aaf-dnx-", dir=self.scratch) as directory:
                raw = Path(directory) / "essence.dnxhd"
                first = None
                with raw.open("xb") as target:
                    for index in range(count):
                        header = stream.read(DNX_HEADER_SIZE)
                        if len(header) != DNX_HEADER_SIZE:
                            raise ConversionError("The embedded DNx picture has a truncated frame header.")
                        if index == 0 and not dnx.valid_dnx_prefix(int.from_bytes(header[:6], "big") & ~255):
                            if compression in dnx.dnx_compression_auids.values():
                                raise ConversionError("The embedded DNx picture does not start with a valid frame.")
                            raise UnsupportedPicture("The embedded picture is not raw DNxHD or DNxHR. "
                                                     "Provide a rendered reference video.")
                        try:
                            fields = dnx.read_dnx_frame_header(header)
                            cid, frame_width, frame_height, depth, interlaced = fields
                            frame_size = dnx.dnx_frame_size(cid, frame_width, frame_height)
                        except (KeyError, NotImplementedError) as exc:
                            raise UnsupportedPicture("The embedded DNx profile is unsupported. "
                                                     "Provide a rendered reference video.") from exc
                        if interlaced:
                            raise UnsupportedPicture("Interlaced embedded DNx picture is unsupported. "
                                                     "Provide a rendered reference video.")
                        if first is None:
                            first = fields
                            if frame_size * count != size:
                                raise ConversionError("The embedded DNx stream size does not match its frame count.")
                        remaining = frame_size - DNX_HEADER_SIZE
                        if (fields != first or (frame_width, frame_height) != (width, height)
                                or (component_depth and depth != component_depth)
                                or (declared_frame_size and frame_size != declared_frame_size)
                                or not 0 <= remaining <= size - stream.tell()):
                            raise ConversionError("An embedded DNx frame does not match its AAF picture descriptor.")
                        target.write(header)
                        while remaining:
                            block = stream.read(min(remaining, PICTURE_READ_SIZE))
                            if not block:
                                raise ConversionError("The embedded DNx picture has a truncated frame.")
                            target.write(block)
                            remaining -= len(block)
                    if stream.tell() != size:
                        raise ConversionError("The embedded DNx stream has data beyond its declared frame count.")
                ffmpeg("-protocol_whitelist", "file", "-f", "dnxhd", "-framerate", sample_rate, "-i", raw,
                       "-map", "0:v:0", "-c:v", "copy", "-video_track_timescale", sample_rate.numerator, output)
                decoded = check_video(output, sample_rate, count)
                if decoded.codec != "dnxhd" or (decoded.width, decoded.height) != (width, height):
                    raise ConversionError("The extracted DNx picture codec or dimensions changed during remuxing.")
        except BaseException:
            output.unlink(missing_ok=True)
            raise
        self.picture_bytes += size
        return str(output)

    def picture_source(self, mob, slot, source_rate):
        key = str(mob.mob_id), slot.slot_id
        if key not in self.picture_sources:
            if len(self.picture_sources) >= MAX_SOURCES:
                raise ImportFailure("The AAF contains too many picture sources.")
            name = str(mob.name or "unnamed picture")
            descriptor = mob.descriptor
            path = issue = None
            essence = mob.essence
            embedded = essence is not None
            if embedded:
                try:
                    path = self.embedded_picture(descriptor, essence, source_rate)
                except UnsupportedPicture as exc:
                    issue = {"kind": "video", "status": "unsupported", "locator": name, "error": str(exc)}
                except (AAFError, ConversionError, ImportFailure, OSError, ValueError, TypeError, IndexError) as exc:
                    detail = str(exc).replace(f"{self.scratch}/", "")
                    issue = {"kind": "video", "status": "invalid", "locator": name, "error": detail}
            else:
                locators = media_locators(descriptor)
                if isinstance(descriptor, E.MultipleDescriptor):
                    for child in prop(descriptor, "FileDescriptors", []):
                        if isinstance(child, E.DigitalImageDescriptor) and prop(child, "LinkedSlotID") in (None, slot.slot_id):
                            locators.extend(media_locators(child))
                locator = locators[0] if locators else name
                path = self.relinker.resolve(locators, name, "video") if locators or mob.name else None
                if not path:
                    missing = self.relinker.unresolved.pop(("video", locator), {})
                    candidates = missing.get("candidates", [])
                    issue = {"kind": "video", "status": "ambiguous" if candidates else "missing", "locator": locator,
                             "error": ("Multiple files match this picture. Select an exact relink path or a rendered "
                                       "reference video." if candidates else
                                       "The linked picture file was not found. Relink it or provide a rendered reference video.")}
                    if candidates:
                        issue["candidates"] = candidates
            self.picture_sources[key] = (str(path) if path else None, embedded, issue, source_time_reference(mob, slot))
        return self.picture_sources[key]

    def picture_clips(self, segment, edit_rate, begin, duration, timeline, depth=0, chain=()):
        """Read selected picture shots and report edits that need a rendered reference."""
        self.visits += 1
        if depth > 64 or self.visits > MAX_CLIPS*10:
            raise ImportFailure("The AAF contains a cyclic or excessively complex timeline.")
        if duration <= 0 or isinstance(segment, C.Filler):
            return []
        if isinstance(segment, C.Sequence):
            groups, cursor = [], Fraction(0)
            cuts = []
            for component in segment.components:
                length = fraction(component.length)/edit_rate
                if isinstance(component, C.Transition):
                    # It overlaps the shots either side; the picture cuts at its cut point.
                    cuts.append(cursor - length + fraction(prop(component, 'CutPoint', 0))/edit_rate)
                    cursor -= length
                    self.warn("Video dissolves are shown as cuts in the reference video.")
                    continue
                groups.append((cursor, cursor+length, component))
                cursor += length
            output = []
            for index, (start, end, component) in enumerate(groups):
                # Shots that meet at a dissolve end and begin at its cut.
                for cut in cuts:
                    if index > 0 and groups[index-1][1] > cut >= start: start = max(start, cut)
                    if index+1 < len(groups) and groups[index+1][0] < cut <= end: end = min(end, cut)
                left, right = max(start, begin), min(end, begin+duration)
                if right > left:
                    output.extend(self.picture_clips(component, edit_rate, left-groups[index][0], right-left,
                                                     timeline+left-begin, depth+1, chain))
            return output
        if isinstance(segment, C.SourceClip):
            mob = segment.mob
            slot = segment.slot if mob is not None else None
            if slot is None or not picture(slot):
                return [picture_issue(timeline, duration, str(mob.name or "picture source") if mob else "picture source",
                                      "invalid", "The picture clip has an invalid source reference. "
                                      "Provide a rendered reference video.")]
            key = (str(mob.mob_id), int(slot.slot_id))
            if key in chain:
                raise ImportFailure("The AAF source references contain a cycle.")
            source_rate = rate(slot)
            start = fraction(segment.start)/edit_rate + begin
            origin = fraction(prop(slot, 'Origin', 0))/source_rate
            if isinstance(mob, M.SourceMob) and mob.descriptor is not None:
                path, embedded, issue, timecode = self.picture_source(mob, slot, source_rate)
                return [{"time": timeline, "offset": start + origin, "duration": duration, "path": path,
                         "name": str(mob.name or (Path(path).name if path else "unnamed picture")),
                         "embedded": embedded, "issue": issue, "timecode": timecode}]
            return self.picture_clips(slot.segment, source_rate, start+origin, duration, timeline, depth+1, chain+(key,))
        if isinstance(segment, C.Selector):
            selected = prop(segment, 'Selected', None)
            if selected is not None:
                return self.picture_clips(selected, edit_rate, begin, duration, timeline, depth+1, chain)
            return [picture_issue(timeline, duration, "Selector", "invalid",
                                  "The picture selector has no selected input. Provide a rendered reference video.")]
        if isinstance(segment, C.NestedScope) and len(segment.slots) == 1:
            return self.picture_clips(segment.slots[0], edit_rate, begin, duration, timeline, depth+1, chain)
        if isinstance(segment, C.OperationGroup):
            inputs = list(segment.segments)
            name = str(segment.operation.name or "unnamed picture effect")
            if (prop(segment.operation, "IsTimeWarp", False) or len(inputs) != 1 or not picture(inputs[0])
                    or fraction(inputs[0].length) != fraction(segment.length)):
                return [picture_issue(timeline, duration, name, "unsupported",
                                      f"AAF picture effect {name} needs a rendered reference video.")]
            self.warn(f"AAF picture effect {name} is omitted. The reference video uses its source at the original timing.")
            return self.picture_clips(inputs[0], edit_rate, begin, duration, timeline, depth+1, chain)
        name = type(segment).__name__
        return [picture_issue(timeline, duration, name, "unsupported",
                              f"AAF picture structure {name} needs a rendered reference video.")]

    def reference_video(self, composition):
        """The picture to play beside the session. One clip of one file is that
        file, placed so its own zero sits where the timeline puts it. An edited
        picture (cuts, several files) is a list of shots the application builds
        into one video. None when there is no picture."""
        slots = [slot for slot in composition.slots if picture(slot)]
        for index, slot in enumerate(slots):
            try:
                edit_rate = rate(slot)
                origin = fraction(prop(slot, "Origin", 0)) / edit_rate
                length = fraction(slot.segment.length) / edit_rate
                clips = self.picture_clips(slot.segment, edit_rate, Fraction(0), length, -origin)
                if len(clips) > MAX_CLIPS:
                    raise ImportFailure("The AAF's picture track has too many shots.")
            except (AAFError, ConversionError, ImportFailure, AttributeError, IndexError, KeyError, TypeError, ValueError) as exc:
                name = str(slot.name or "AAF picture track")
                detail = str(exc).replace(f"{self.scratch}/", "") or type(exc).__name__
                issue = picture_issue(Fraction(0), Fraction(0), name, "invalid",
                                      f"The AAF picture track could not be read: {detail} Provide a rendered reference video.")
                return {"rate": None, "shots": [issue]}
            if clips:
                if index + 1 < len(slots):
                    self.warn("Multiple picture tracks are present; only the first picture track with edits is imported.")
                if edit_rate not in FRAME_RATES:
                    name = str(slot.name or "AAF picture track")
                    message = f"The AAF picture edit rate {edit_rate} is unsupported. Provide a rendered reference video."
                    clips = [picture_issue(-origin, length, name, "unsupported", message)]
                return {"rate": edit_rate, "shots": clips}
        return None

    def read(self):
        with aaf2.open(str(self.path),'r') as f:
            identifications = prop(f.header, "IdentificationList", [])
            producer = identifications[-1] if identifications else None
            avid = (producer is not None and prop(producer, "CompanyName") == "Avid Technology, Inc."
                    and str(prop(producer, "ProductName", "")).startswith("Avid Media Composer"))
            product_version = prop(producer, "ProductVersion", {}) if producer is not None else {}
            self.resolve_tail_fade = (
                producer is not None
                and prop(producer, "CompanyName") == "Blackmagic Design"
                and prop(producer, "ProductName") == "DaVinci Resolve"
                and str(prop(producer, "ProductID")) == "01006878-0001-0000-68be-6b6f01000000"
                and isinstance(product_version, dict)
                and tuple(product_version.get(part) for part in ("major", "minor", "tertiary")) == (21, 2, 1)
            )
            toplevel = list(f.content.toplevel())
            everything = list(f.content.compositionmobs())
            choices = [m for m in (toplevel or everything) if any(sound(s) for s in m.slots)]
            if not choices and not toplevel:
                choices = [m for m in everything if any(sound(s) for s in m.slots)]
            clip_only = False
            if not choices and not (toplevel or everything):
                # An exported clip rather than a sequence: its master clip becomes a
                # track starting at the session start.
                masters = list(f.content.mastermobs())
                choices = [m for m in masters if any(sound(s) for s in m.slots)]
                clip_only = bool(choices)
                if not choices and masters:
                    raise ImportFailure("This AAF has no audio tracks, only video, markers or other data. "
                                        "Include the audio tracks when exporting it.")
            if not choices:
                if toplevel or everything:
                    raise ImportFailure("This AAF has no audio tracks, only video, markers or other data. "
                                        "Include the audio tracks when exporting it.")
                raise ImportFailure("This AAF contains no timeline. Export the sequence itself, not only its media.")
            if clip_only:
                self.warn("This AAF holds a clip rather than a sequence; it was placed at the start of new tracks.")
            # Prefer timelines whose audio tracks actually reference audio (a nested or
            # placeholder sequence can carry empty sound tracks).
            choices.sort(key=lambda m: not any(references_audio(slot.segment) for slot in m.slots if sound(slot)))
            composition = choices[0]
            if len(choices) > 1:
                # Several sequences (Avid can export a bin of them): take the first, say which.
                others = ", ".join(repr(str(m.name or "Untitled")) for m in choices[1:4]) + (" …" if len(choices) > 4 else "")
                self.warn(f"This AAF holds {len(choices)} timelines; imported {str(composition.name or 'the first')!r}. "
                          f"Export {others} separately to import them.")
            tracks = []
            # Editors keep a primary timecode track and often auxiliary ones (Avid's TC2–TC4,
            # pulldown and edge code); the primary one (physical track 1, else the first) places the timeline.
            timecodes = [slot for slot in composition.slots if isinstance(slot.segment,C.Timecode)]
            primary = next((slot for slot in timecodes if prop(slot,'PhysicalTrackNumber',None)==1), timecodes[0] if timecodes else None)
            time_reference = None
            if primary is not None:
                tc_rate = rate(primary)
                time_reference = {"frames": primary.segment.start, "rate": tc_rate,
                                  "nominal": primary.segment.fps, "drop": primary.segment.drop,
                                  "position": -fraction(prop(primary, "Origin", 0)) / tc_rate}
                if primary.segment.fps != round(tc_rate):
                    self.warn("AAF timecode nominal FPS differs from the timecode slot edit rate.")
            boundaries = [(Fraction(0), Fraction(0))]
            for slot in composition.slots:
                if isinstance(slot.segment,C.Timecode):
                    continue
                if not sound(slot):
                    if not isinstance(slot.segment,C.Timecode) and not picture(slot):
                        self.warn("Markers and other non-audio tracks are not imported.")
                    continue
                if len(tracks)>=MAX_TRACKS: raise ImportFailure("The AAF contains more than 256 audio tracks.")
                edit_rate = rate(slot)
                # The slot origin locates sample zero within the sequence.
                origin = fraction(prop(slot,'Origin',0))/edit_rate
                length = fraction(slot.segment.length)/edit_rate
                name = slot.name or f"Audio {len(tracks)+1}"
                segment, mixer = self.track_pan(slot.segment, -origin, length, name, avid)
                segment, gain = self.track_gain(segment, -origin, length, name)
                mixer.update(gain)
                if gain:
                    segment, inner_pan = self.track_pan(segment, -origin, length, name, avid)
                    mixer.update(inner_pan)
                if avid and not clip_only:
                    mixer.update(self.avid_track_mute(slot, name))
                raw = self.walk(segment,edit_rate,Fraction(0),length,-origin)
                if "pan" in mixer and any(not self.sources[clip["source"]].get("mono") for clip in raw):
                    self.warn(f"AAF track {name!r} requires confirmed mono clips for Mono Audio Pan. "
                              "The source channel layout was preserved.")
                    mixer.pop("pan")
                    mixer.pop("pan_envelope", None)
                boundaries.append((-origin, length - origin))
                for clip in raw:
                    if clip["offset"] < 0 or clip["duration"] <= 0:
                        raise ImportFailure("An AAF clip has an invalid source interval.")
                    if clip.get("envelope"):
                        clip["envelope"] = self.clip_envelope(clip["envelope"], clip["duration"])
                tracks.append({"name": name, "clips": raw, **mixer})
            if not any(t['clips'] for t in tracks): raise ImportFailure("The AAF's audio tracks are empty: they hold no audio clips.")
            video = self.reference_video(composition)
            version = prop(f.header, "Version", None)
            if isinstance(version, dict):
                version = f"{version['major']}.{version['minor']}"
            return {'version': version, 'name':composition.name or self.path.stem,
                    'start': min(start for start, _ in boundaries),
                    'end': max(end for _, end in boundaries), 'time_reference':time_reference,
                    'sources':self.sources,'tracks':tracks,'warnings':self.warnings,'video':video}
