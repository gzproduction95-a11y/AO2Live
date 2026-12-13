"""Small source projects with known samples and positions, created per test."""

import struct
import wave

import aaf2

RATE = 48000
MONO_IMPULSES = {1100: (16384,), 4700: (-8192,), 9500: (20000,)}
STEREO_IMPULSES = {333: (8192, -4096)}


def write_pcm(path, length, channels, impulses, rate=RATE):
    samples = bytearray(length * channels * 2)
    for frame, values in impulses.items():
        struct.pack_into("<" + "h" * channels, samples, frame * channels * 2, *values)
    with wave.open(str(path), "wb") as wav:
        wav.setparams((channels, 2, rate, length, "NONE", "not compressed"))
        wav.writeframes(samples)


def make_aaf(folder):
    mono = folder / "内嵌源.wav"
    write_pcm(mono, 12000, 1, MONO_IMPULSES)
    library = folder / "外部素材" / "媒体"
    library.mkdir(parents=True)
    stereo = library / "对白.wav"
    write_pcm(stereo, 4000, 2, STEREO_IMPULSES)
    project = folder / "mixed.aaf"
    with aaf2.open(str(project), "w") as aaf:
        composition = aaf.create.CompositionMob("混合")
        aaf.content.mobs.append(composition)
        timecode = composition.create_timeline_slot("30000/1001")
        timecode.segment = aaf.create.Timecode(30, drop=True, length=7)
        timecode.segment.start = 107892
        timecode["PhysicalTrackNumber"].value = 1
        for index, (path, name, parts) in enumerate([
            (mono, "内嵌轨", (4800, (1000, 1800), 800, (4500, 2200), 500)),
            (stereo, "立体声", (200, (200, 1200))),
        ]):
            master = aaf.create.MasterMob(path.stem)
            aaf.content.mobs.append(master)
            imported = master.import_audio_essence(str(path), offline=index == 1)
            if index == 1:
                locator = aaf.create.NetworkLocator()
                locator["URLString"].value = "Z:/Original/" + stereo.name
                imported.segment.mob.descriptor["Locator"].append(locator)
            track = composition.create_sound_slot(RATE)
            track.name = name
            length = 0
            for part in parts:
                if isinstance(part, int):
                    component = aaf.create.Filler("sound", part)
                else:
                    offset, duration = part
                    component = master.create_source_clip(imported.slot_id, start=offset, length=duration)
                track.segment.components.append(component)
                length += component.length
            track.segment.length = length
    mono.unlink()
    return project, stereo


def make_cross_rate_aaf(folder, source_rate=RATE):
    source = folder / "source.wav"
    write_pcm(source, 12000, 1, {source_rate // 32: (9000,), source_rate // 20: (16384,)}, rate=source_rate)
    project = folder / "cross-rate.aaf"
    with aaf2.open(str(project), "w") as aaf:
        composition = aaf.create.CompositionMob("Cross Rate")
        master = aaf.create.MasterMob("Source")
        aaf.content.mobs.append(composition)
        aaf.content.mobs.append(master)
        source_slot = master.import_audio_essence(str(source))
        owner = composition.create_sound_slot(25)
        owner.name = "Track"
        owner.segment.components.extend([
            aaf.create.Filler("sound", 2),
            master.create_source_clip(source_slot.slot_id, start=1, length=2),
        ])
        owner.segment.length = 4
    source.unlink()
    return project


def make_multichannel_aaf(folder):
    source = folder / "surround.wav"
    write_pcm(source, 64, 6, {
        12 + channel: tuple(1000 * (channel + 1) if item == channel else 0 for item in range(6))
        for channel in range(6)
    })
    project = folder / "surround.aaf"
    with aaf2.open(str(project), "w") as aaf:
        composition = aaf.create.CompositionMob("Surround")
        master = aaf.create.MasterMob("Surround Media")
        aaf.content.mobs.append(composition)
        aaf.content.mobs.append(master)
        media_slot = master.import_audio_essence(str(source))
        slot = composition.create_sound_slot(RATE)
        slot.name = "Surround"
        slot.segment.components.extend([
            aaf.create.Filler("sound", 10),
            master.create_source_clip(media_slot.slot_id, start=10, length=20),
        ])
        slot.segment.length = 30
    source.unlink()
    return project


class BentoFixture:
    """A minimal OMF 2 Bento container with offset-based values."""

    def __init__(self, byte_order):
        self.order = byte_order
        self.properties = {}
        self.objects = {}

    def number(self, *values):
        return struct.pack(self.order + "I" * len(values), *values)

    def obj(self, object_id, class_name, **properties):
        props = {"OMFI:OOBJ:ObjClass": class_name.encode(), **properties}
        self.objects[object_id] = {}
        for name, value in props.items():
            if name not in self.properties:
                self.properties[name] = 200 + len(self.properties)
            if isinstance(value, int):
                value = self.number(value)
            elif isinstance(value, tuple):
                value = self.number(*value)
            elif isinstance(value, str):
                value = value.encode() + b"\0"
            self.objects[object_id][self.properties[name]] = value
        return object_id

    def bytes(self):
        offset_values = bytearray()
        toc = bytearray()
        objects = {**self.objects, **{i: {24: name.encode() + b"\0"} for name, i in self.properties.items()}}
        for obj, properties in objects.items():
            for index, (prop, value) in enumerate(properties.items()):
                toc += bytes([1]) + self.number(obj, prop) if index == 0 else bytes([2]) + self.number(prop)
                toc += self.number(32) + bytes([5]) + self.number(len(offset_values), len(value))
                offset_values.extend(value)
        label = bytes.fromhex("a4434da5486472d7")
        return bytes(offset_values + toc) + label + struct.pack(
            self.order + "HHHHII", 0, 16, 2, 0, len(offset_values), len(toc)
        )


def make_omf(folder, order="<", header_version=(2, 0), *, source_tape_frame=None):
    source_wave = folder / "audio.wav"
    write_pcm(source_wave, 12000, 1, MONO_IMPULSES)
    bento = BentoFixture(order)
    obj = bento.obj
    source_id = (2, 3, 4)
    tape_id = (2, 3, 5)
    obj(1, "HEAD", **{
        "OMFI:HEAD:ByteOrder": b"II" if order == "<" else b"MM",
        "OMFI:HEAD:Mobs": (2, 3) if source_tape_frame is None else (2, 3, 20),
        "OMFI:HEAD:PrimaryMobs": 2, "OMFI:HEAD:MediaData": 4,
        **({"OMFI:HEAD:Version": bytes(header_version)} if header_version is not None else {}),
    })
    obj(2, "CMOB", **{"OMFI:MOBJ:MobID": (1, 3, 4), "OMFI:MOBJ:Name": "样本", "OMFI:MOBJ:Slots": (5, 16)})
    obj(3, "SMOB", **{"OMFI:MOBJ:MobID": source_id, "OMFI:MOBJ:Name": "合成音频", "OMFI:MOBJ:Slots": 6,
                      "OMFI:SMOB:MediaDescription": 7})
    obj(4, "WAVE", **{"OMFI:MDAT:MobID": source_id, "OMFI:WAVE:AudioData": source_wave.read_bytes()})
    obj(5, "MSLT", **{"OMFI:MSLT:TrackDesc": 8, "OMFI:MSLT:EditRate": (RATE, 1), "OMFI:MSLT:Segment": 10})
    obj(6, "MSLT", **{"OMFI:MSLT:TrackDesc": 9, "OMFI:MSLT:EditRate": (RATE, 1), "OMFI:MSLT:Segment": 11})
    obj(7, "WAVD", **{"OMFI:MDFL:IsOMFI": 1})
    obj(8, "TRKD", **{"OMFI:TRKD:TrackID": 1, "OMFI:TRKD:TrackName": "音轨"})
    obj(9, "TRKD", **{"OMFI:TRKD:TrackID": 1})
    obj(10, "SEQU", **{"OMFI:CPNT:Length": 7100, "OMFI:CPNT:DataKind": 12, "OMFI:SEQU:Components": (13, 14, 15)})
    tape_ref = {} if source_tape_frame is None else {
        "OMFI:SCLP:SourceID": tape_id, "OMFI:SCLP:SourceTrackID": 1,
        "OMFI:SCLP:StartTime": source_tape_frame * (RATE // 25),
    }
    obj(11, "SCLP", **{"OMFI:CPNT:Length": 12000, "OMFI:CPNT:DataKind": 12, **tape_ref})
    obj(12, "DDEF", **{"OMFI:DDEF:DataKindID": "omfi:data:Sound"})
    obj(13, "FILL", **{"OMFI:CPNT:Length": 4800, "OMFI:CPNT:DataKind": 12})
    obj(14, "SCLP", **{"OMFI:CPNT:Length": 1800, "OMFI:CPNT:DataKind": 12, "OMFI:SCLP:SourceID": source_id,
                       "OMFI:SCLP:SourceTrackID": 1, "OMFI:SCLP:StartTime": 1000,
                       "OMFI:SCLP:FadeInLength": 200, "OMFI:SCLP:FadeInType": 1})
    obj(15, "FILL", **{"OMFI:CPNT:Length": 500, "OMFI:CPNT:DataKind": 12})
    obj(16, "MSLT", **{"OMFI:MSLT:TrackDesc": 18, "OMFI:MSLT:EditRate": (25, 1), "OMFI:MSLT:Segment": 17})
    obj(17, "TCCP", **{"OMFI:CPNT:Length": 4, "OMFI:CPNT:DataKind": 19, "OMFI:TCCP:Start": 90000,
                       "OMFI:TCCP:FPS": struct.pack(order + "H", 25), "OMFI:TCCP:Drop": b"\0"})
    obj(18, "TRKD", **{"OMFI:TRKD:TrackID": 1, "OMFI:TRKD:TrackName": "Timecode", "OMFI:TRKD:Origin": 2})
    obj(19, "DDEF", **{"OMFI:DDEF:DataKindID": "omfi:data:Timecode"})
    if source_tape_frame is not None:
        obj(20, "SMOB", **{"OMFI:MOBJ:MobID": tape_id, "OMFI:MOBJ:Slots": (21, 24)})
        obj(21, "MSLT", **{"OMFI:MSLT:TrackDesc": 22, "OMFI:MSLT:EditRate": (RATE, 1), "OMFI:MSLT:Segment": 23})
        obj(22, "TRKD", **{"OMFI:TRKD:TrackID": 1, "OMFI:TRKD:Origin": 200})
        obj(23, "SCLP", **{"OMFI:CPNT:Length": RATE * 6, "OMFI:CPNT:DataKind": 12})
        obj(24, "MSLT", **{"OMFI:MSLT:TrackDesc": 25, "OMFI:MSLT:EditRate": (25, 1), "OMFI:MSLT:Segment": 26})
        obj(25, "TRKD", **{"OMFI:TRKD:TrackID": 2, "OMFI:TRKD:Origin": struct.pack(order + "i", -2)})
        obj(26, "SEQU", **{"OMFI:CPNT:Length": 120, "OMFI:CPNT:DataKind": 19,
                          "OMFI:SEQU:Components": (27, 28, 29)})
        obj(27, "FILL", **{"OMFI:CPNT:Length": 2, "OMFI:CPNT:DataKind": 19})
        for number, count, start in ((28, 18, 196500), (29, 100, 397650)):
            obj(number, "TCCP", **{"OMFI:CPNT:Length": count, "OMFI:CPNT:DataKind": 19,
                                   "OMFI:TCCP:Start": start, "OMFI:TCCP:FPS": struct.pack(order + "H", 25),
                                   "OMFI:TCCP:Drop": b"\0"})
    project = folder / "sample.omf"
    project.write_bytes(bento.bytes())
    source_wave.unlink()
    return project
