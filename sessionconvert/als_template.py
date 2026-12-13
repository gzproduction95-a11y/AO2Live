"""Device-free Arrangement document constructed from Live 12 format fields."""

from itertools import count
from xml.etree.ElementTree import Element, SubElement


def values(parent, **fields):
    for name, value in fields.items():
        SubElement(parent, name, Value=str(value))


def section(parent, tag, **fields):
    node = SubElement(parent, tag)
    values(node, **fields)
    return node


def target(parent, tag, ids):
    node = SubElement(parent, tag, Id=str(next(ids)))
    values(node, LockEnvelope=0)


def parameter(parent, tag, ids, manual, limits=None, *, modulation=True):
    node = section(parent, tag, LomId=0, Manual=manual)
    if limits and modulation:
        section(node, "MidiControllerRange", Min=limits[0], Max=limits[1])
    target(node, "AutomationTarget", ids)
    if limits:
        if modulation:
            target(node, "ModulationTarget", ids)
        else:
            section(node, "MidiControllerRange", Min=limits[0], Max=limits[1])
    if manual in ("true", "false"):
        section(node, "MidiCCOnOffThresholds", Min=64, Max=127)


def routing(chain, tag, route, upper, lower=""):
    node = section(chain, tag, Target=route, UpperDisplayString=upper, LowerDisplayString=lower)
    section(node, "MpeSettings", ZoneType=0, FirstNoteChannel=1, LastNoteChannel=15)
    values(node, MpePitchBendUsesTuning="true")


def device(parent, tag, ids):
    node = section(parent, tag, LomId=0, LomIdView=0, IsExpanded="true", BreakoutIsExpanded="false")
    parameter(node, "On", ids, "true")
    values(node, ModulationSourceCount=0)
    SubElement(node, "ParametersListWrapper", LomId="0")
    SubElement(node, "Pointee", Id=str(next(ids)))
    values(node, LastSelectedTimeableIndex=0, LastSelectedClipEnvelopeIndex=0)
    SubElement(SubElement(node, "LastPresetRef"), "Value")
    SubElement(node, "LockedScripts")
    values(node, IsFolded="false", ShouldShowPresetName="false", UserName="", Annotation="")
    SubElement(SubElement(node, "SourceContext"), "Value")
    values(node, MpePitchBendUsesTuning="true", ViewData="{}")
    return node


def sequencer(chain, tag, ids, *, playback):
    node = device(chain, tag, ids)
    slot = SubElement(SubElement(node, "ClipSlotList"), "ClipSlot", Id="0")
    values(slot, LomId=0)
    SubElement(SubElement(slot, "ClipSlot"), "Value")
    values(slot, HasStop="true")
    values(node, MonitoringEnum=2 if playback else 1, KeepRecordMonitoringLatency="true")
    arrangement = SubElement(SubElement(node, "Sample"), "ArrangerAutomation")
    SubElement(arrangement, "Events")
    transform = section(arrangement, "AutomationTransformViewState", IsTransformPending="false")
    SubElement(transform, "TimeAndValueTransforms")
    for name in ("Volume", "Transposition", "TransientEnvelope", "GrainSize", "Flux", "SampleOffset",
                 "ComplexProFormants", "ComplexProEnvelope"):
        target(node, f"{name}ModulationTarget", ids)
    values(node, PitchViewScrollPosition=-1073741824, SampleOffsetModulationScrollPosition=-1073741824)
    section(node, "Recorder", IsArmed="false", TakeCounter=0)
    return node


def track(parent, kind, name, ids):
    if kind == "AudioTrack":
        node = SubElement(parent, kind, Id=str(next(ids)))
    else:
        node = SubElement(parent, kind)
    values(node, LomId=0, LomIdView=0, IsContentSelectedInDocument="false", PreferredContentViewMode=0)
    section(node, "TrackDelay", Value=0, IsValueSampleBased="false")
    section(node, "Name", EffectiveName=name, UserName="", Annotation="", MemorizedFirstClipName="")
    values(node, Color=0 if kind == "AudioTrack" else -1)
    SubElement(SubElement(node, "AutomationEnvelopes"), "Envelopes")
    values(node, TrackGroupId=-1, TrackUnfolded="false")
    for label in ("Devices", "ClipSlots", "ArrangementClips", "TakeLanes"):
        SubElement(node, f"{label}ListWrapper", LomId="0")
    values(node, ViewData="{}")
    lanes = SubElement(node, "TakeLanes")
    SubElement(lanes, "TakeLanes")
    values(lanes, AreTakeLanesFolded="true")
    values(node, LinkedTrackGroupId=-1)
    if kind == "AudioTrack":
        values(node, SavedPlayingSlot=-1, SavedPlayingOffset=0, Freeze="false", PostProcessFreezeClips=0)

    chain = SubElement(node, "DeviceChain")
    automation = SubElement(chain, "AutomationLanes")
    lane = SubElement(SubElement(automation, "AutomationLanes"), "AutomationLane", Id="0")
    values(lane, SelectedDevice=1, SelectedEnvelope=0, IsContentSelectedInDocument="false", LaneHeight=72)
    values(automation, AreAdditionalAutomationLanesFolded="false")
    section(chain, "ClipEnvelopeChooserViewState", SelectedDevice=0, SelectedEnvelope=0, PreferModulationVisible="false")
    routing(chain, "AudioInputRouting", "AudioIn/None", "No Input")
    routing(chain, "MidiInputRouting", "MidiIn/External.All/-1", "Ext: All Ins")
    if kind == "AudioTrack":
        routing(chain, "AudioOutputRouting", "AudioOut/Main", "Main")
    else:
        routing(chain, "AudioOutputRouting", "AudioOut/External/S0", "Ext. Out", "1/2")
    routing(chain, "MidiOutputRouting", "MidiOut/None", "None")

    mixer = device(chain, "Mixer", ids)
    SubElement(mixer, "Sends")
    parameter(mixer, "Speaker", ids, "true")
    values(mixer, SoloSink="false", PanMode=0)
    parameter(mixer, "Pan", ids, 0, (-1, 1))
    parameter(mixer, "SplitStereoPanL", ids, -1, (-1, 1))
    parameter(mixer, "SplitStereoPanR", ids, 1, (-1, 1))
    parameter(mixer, "Volume", ids, 1, (0.00031622776, 1.99526238))
    values(mixer, ViewStateSessionTrackWidth=90)
    parameter(mixer, "CrossFadeState", ids, 1, (0, 2), modulation=False)
    SubElement(mixer, "SendsListWrapper", LomId="0")
    if kind == "AudioTrack":
        sequencer(chain, "MainSequencer", ids, playback=True)
        sequencer(chain, "FreezeSequencer", ids, playback=False)
        values(node, IsTuned="false")
    elif kind == "MainTrack":
        parameter(mixer, "Tempo", ids, 120, (60, 200))
        parameter(mixer, "TimeSignature", ids, 201, (0, 494), modulation=False)
        parameter(mixer, "GlobalGrooveAmount", ids, 100, (0, 130))
        parameter(mixer, "CrossFade", ids, 0, (-1, 1))
        values(mixer, TempoAutomationViewBottom=60, TempoAutomationViewTop=200)
        freeze = sequencer(SubElement(chain, "FreezeSequencer"), "AudioSequencer", ids, playback=False)
        freeze.set("Id", "0")
    devices = SubElement(chain, "DeviceChain")
    SubElement(devices, "Devices")
    SubElement(devices, "SignalModulations")
    return node


def follow_action(parent):
    section(parent, "FollowAction", FollowTime=4, IsLinked="true", LoopIterations=1, FollowActionA=4,
            FollowActionB=0, FollowChanceA=100, FollowChanceB=0, JumpIndexA=0, JumpIndexB=0,
            FollowActionEnabled="false")


def grid(parent):
    section(parent, "Grid", FixedNumerator=1, FixedDenominator=16, GridIntervalPixel=20, Ntoles=2,
            SnapToGrid="true", Fixed="false")


def scale(parent):
    section(parent, "ScaleInformation", Root=0, Name=0)


def audio_clip():
    clip = Element("AudioClip", Id="0", Time="0")
    values(clip, LomId=0, LomIdView=0, CurrentStart=0, CurrentEnd=0)
    section(clip, "Loop", LoopStart=0, LoopEnd=0, StartRelative=0, LoopOn="false",
            OutMarker=0, HiddenLoopStart=0, HiddenLoopEnd=0)
    values(clip, Name="", Annotation="", Color=0, LaunchMode=0, LaunchQuantisation=0)
    signatures = SubElement(SubElement(clip, "TimeSignature"), "TimeSignatures")
    values(SubElement(signatures, "RemoteableTimeSignature", Id="0"), Numerator=4, Denominator=4, Time=0)
    SubElement(SubElement(clip, "Envelopes"), "Envelopes")
    section(clip, "ScrollerTimePreserver", LeftTime=0, RightTime=0)
    section(clip, "TimeSelection", AnchorTime=0, OtherTime=0)
    values(clip, Legato="false", Ram="false")
    section(clip, "GrooveSettings", GrooveId=-1)
    values(clip, Disabled="false", VelocityAmount=0)
    follow_action(clip)
    grid(clip)
    values(clip, FreezeStart=0, FreezeEnd=0, IsWarped="false", TakeId=0, IsInKey="false")
    scale(clip)
    SubElement(clip, "AutomationEnvelopesListWrapper", LomId="0")
    sample = SubElement(clip, "SampleRef")
    section(sample, "FileRef", RelativePathType=3, RelativePath="", Path="", Type=2,
            LivePackName="", LivePackId="", OriginalFileSize=0, OriginalCrc=0, SourceHint="")
    values(sample, LastModDate=0)
    SubElement(sample, "SourceContext")
    values(sample, SampleUsageHint=0, DefaultDuration=0, DefaultSampleRate=44100, SamplesToAutoWarp=0)
    onsets = SubElement(clip, "Onsets")
    SubElement(onsets, "UserOnsets")
    values(onsets, HasUserOnsets="false")
    values(clip, WarpMode=0, GranularityTones=30, GranularityTexture=65, FluctuationTexture=25,
           TransientResolution=6, TransientLoopMode=2, TransientEnvelope=100, ComplexProFormants=100,
           ComplexProEnvelope=128, Sync="true", HiQ="true", Fade="false")
    section(clip, "Fades", FadeInLength=0, FadeOutLength=0, ClipFadesAreInitialized="true",
            CrossfadeInState=0, FadeInCurveSkew=0, FadeInCurveSlope=0,
            FadeOutCurveSkew=0, FadeOutCurveSlope=0, IsDefaultFadeIn="false", IsDefaultFadeOut="false")
    values(clip, PitchCoarse=0, PitchFine=0, SampleVolume=1)
    SubElement(clip, "WarpMarkers")
    SubElement(clip, "SavedWarpMarkersForStretched")
    values(clip, MarkersGenerated="false", IsSongTempoLeader="false")
    return clip


def make_template():
    """Return new document, plain audio track, and unwarped clip nodes."""
    # The header names the target file-format revision used by Live 12.4.
    root = Element("Ableton", MajorVersion="5", MinorVersion="12.0_12402",
                   SchemaChangeCount="1", Creator="Ableton Live 12.4d1")
    live = section(root, "LiveSet", NextPointeeId=0, OverwriteProtectionNumber=3077, LomId=0, LomIdView=0)
    tracks = SubElement(live, "Tracks")
    ids = count(100)
    audio = track(tracks, "AudioTrack", "Audio", ids)
    track(live, "MainTrack", "Main", ids)
    track(live, "PreHearTrack", "Cue", ids)
    SubElement(live, "SendsPre")
    scene = SubElement(SubElement(live, "Scenes"), "Scene", Id="0")
    follow_action(scene)
    values(scene, Name="", Annotation="", Color=-1, Tempo=120, IsTempoEnabled="false",
           TimeSignatureId=201, IsTimeSignatureEnabled="false", LomId=0)
    SubElement(scene, "ClipSlotsListWrapper", LomId="0")
    section(live, "Transport", PhaseNudgeTempo=10, LoopOn="false", LoopStart=0, LoopLength=8,
            LoopIsSongStart="false", CurrentTime=0, PunchIn="false", PunchOut="false",
            MetronomeTickDuration=0, DrawMode="false")
    SubElement(live, "SessionScrollPos", X="0", Y="0")
    values(live, SelectedBreakpointValue=0)
    SubElement(live, "SignalModulations")
    values(live, GlobalQuantisation=4, AutoQuantisation=0)
    grid(live)
    scale(live)
    values(live, InKey="false", SmpteFormat=0)
    section(live, "TimeSelection", AnchorTime=0, OtherTime=0)
    navigator = SubElement(live, "SequencerNavigator")
    section(navigator, "BeatTimeHelper", CurrentZoom=0.00005)
    SubElement(navigator, "ScrollerPos", X="0", Y="0")
    SubElement(navigator, "ClientSize", X="800", Y="500")
    values(live, IsContentSplitterOpen="false", IsExpressionSplitterOpen="false")
    SubElement(live, "ExpressionLanes")
    SubElement(live, "ContentLanes")
    values(live, ViewStateFxSlotCount=4, ViewStateSessionMixerVolumeSectionHeight=104,
           ViewStateArrangerMixerVolumeSectionHeight=112, ShouldSceneTempoAndTimeSignatureBeVisible="false",
           WaveformVerticalZoomFactor=1, IsWaveformVerticalZoomActive="false")
    SubElement(SubElement(live, "Locators"), "Locators")
    SubElement(live, "DetailClipKeyMidis")
    for name in ("Tracks", "VisibleTracks", "ReturnTracks", "Scenes", "CuePoints"):
        SubElement(live, f"{name}ListWrapper", LomId="0")
    values(live, SelectedDocumentViewInMainWindow=0, Annotation="", SoloOrPflSavedValue="true",
           SoloInPlace="true", CrossfadeCurve=2, LatencyCompensation=2, HighlightedTrackIndex=0)
    grooves = section(live, "GroovePool", LomId=0)
    SubElement(grooves, "Grooves")
    values(grooves, DefaultGrooveId=-1)
    SubElement(grooves, "GroovesListWrapper", LomId="0")
    values(live, AutomationMode="false", SnapAutomationToGrid="true", ArrangementOverdub="false",
           ColorSequenceIndex=0)
    section(live, "AutoColorPickerForPlayerAndGroupTracks", NextColorIndex=0)
    section(live, "AutoColorPickerForReturnAndMainTracks", NextColorIndex=0)
    values(live, ViewData="{}", ResetNonautomatedMidiControllersOnClipStarts="false", MidiFoldIn="false",
           MidiFoldMode=-99, MultiClipFocusMode="false", MultiClipLoopBarHeight=0, MidiPrelisten="false")
    SubElement(live, "LinkedTrackGroups")
    values(live, NoteSpellingPreference=0, AccidentalSpellingPreference=3, PreferFlatRootNote="false",
           UseWarperLegacyHiQMode="false")
    SubElement(live, "VideoWindowRect", Top="-2147483648", Left="-2147483648",
               Bottom="-2147483648", Right="-2147483648")
    values(live, ShowVideoWindow="false")
    SubElement(live, "TuningSystems")
    values(live, TrackHeaderWidth=96, ViewStateMainWindowClipDetailOpen="false",
           ViewStateMainWindowHiddenOtherDocViewTypeClipDetailOpen="false",
           ViewStateMainWindowHiddenOtherDocViewTypeDeviceDetailOpen="false",
           ViewStateMainWindowDeviceDetailOpen="false", ViewStateSecondWindowClipDetailOpen="false",
           ViewStateSecondWindowDeviceDetailOpen="false")
    SubElement(live, "ViewStates")
    SubElement(live, "NoteAlgorithms")
    live.find("NextPointeeId").set("Value", str(next(ids)))
    return root, audio, audio_clip()
