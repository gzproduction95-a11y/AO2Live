# Changelog

[简体中文](CHANGELOG.md) · English · [Project home](README.en.md)

## AO2Live 0.3.0 Beta · 2026-12-14

- Import `.fcpxml` files and `.fcpxmld` bundles, inspect audio tracks, choose a timeline, and relink original media. The importer preserves supported roles, clip placements, and source trims.
- Export aligned WAV stems and editable ALS files together. Each output has an independent original-channel or L/R split setting. A separate reference movie is optional.
- Use multiple audio streams when the XML identifies the recordings. Ambiguous streams, conflicting relinks, and edits with unresolved audio timing are reported before conversion.
- Native Resolve exports in FCPXML 1.8, 1.9, and 1.10 passed conversion and media verification after relocation. Native Final Cut Pro exports and playback and editing of FCPXML-generated Sets in Live still need verification. [FCPXML qualification](docs/fcpxml-qualification.en.md)

## AO2Live 0.2.0 Beta · 2026-12-13

- Adopted the AO2Live name and app icon for the project and macOS application. The CLI command is `sessionconvert`.
- Updated the macOS conversion window. It starts in English, supports switching to Simplified Chinese from the menu, and remembers the language choice.
- Added drag and drop for media folders, with a dashed outline while a folder is over the drop target.

## 0.2.0 development build · 2026-12-12

- WAV stems and Live Sets can independently keep the original channels or split stereo into L and R mono. Live keeps each clip’s position and pans the tracks hard left and right.
- Added OMF outer mono pan, fixed track volume, linear clip gain envelopes, and standard linear dissolves. Checked sample by sample with the Wabcut OMF 2 fixture.
- Added post-fader stems with readable source mute, volume, and pan. Audio format checks can rule out incorrect AAF media with duplicate names.
- ALS export places a separate reference clip at 1.1.1. Both modes share one picture encode or copy. Added explicit audio-only export for missing source picture.
- Merged 16 generated audio clips and one video clip into Live 12.4.16, with playback, seeking, and reference renders recorded. Standalone opening and video-window seeking were pending at that point.
- Preserved the sound of linear clip gain, selected fades, and overlapping fades. Affected clips are rendered at the source sample rate, with individual clips, dry media, and source effect parameters retained.
- Added Audition 23.5 nested clip gain, fixed pan, and embedded AIFF. AIFF is extracted by streaming and retains the original PCM. Native embedded and linked OMFs passed offline checks for both outputs.
- Added per-channel Live clips for AAF layouts such as 5.1 and 7.1. WAV stems preserve channel order and known layouts. ALS and WAV now round source trims consistently at half-sample boundaries.
- Added macOS VideoToolbox H.264 encoding, with the selected encoder recorded in the report. ARM64 FFmpeg 9.1 without `libx264` passed MOV and MP4 export and precise frame positioning.
- Added ARM64 CLI test packaging with pinned Python build dependencies, runtime, and local codec tools.
- Checked Pro Tools and Logic Pro embedded OMF 2 audio sample by sample using PRONOM research samples. Both modes completed, and offline verification passed with the output moved and source media removed.
- Added the native SwiftUI 0.2.0 test app with drag and drop, two languages, both export modes, per-track progress, cancellation, reports, and standalone verification.
- Batch jobs save inputs with duplicate internal names separately. Analysis shows the original filename and retains the internal project name.
- Generate the default Live Set from a Live 12.4 skeleton. The writer works without a Live installation or factory Set. Custom templates remain available, with their source recorded in reports.
- Fixed scene and freeze slot counts for Live 12.4. A relocated Set was opened, played, and rendered in Live. Audio and picture matched sample by sample and frame by frame.
- Set the default Arrangement zoom from the audio and picture duration. Moving and trimming clips, collecting and saving, and reopening after relocation were verified.
- Fixed false WAV clipping warnings at exactly negative full scale. The 16- and 24-bit modes warn for out-of-range samples. 32-bit float preserves over-range levels.
- Added local release staging that checks app hashes and matching FFmpeg source, and collects license text and build configuration.
- Packaged Python, FFmpeg, and FFprobe in macOS nested-code directories. Unpacked output passed strict signature verification and dual export through the SwiftUI app’s engine.
- Added embedded progressive DNxHD/DNxHR in AAF and external video on standard OMF 2 picture tracks. Reports identify shots that require a rendered movie from the editor. A replacement reference or explicit audio-only mode allows conversion.
- Added OMF 2 embedded progressive JPEG and standard-range uncompressed 8-bit 4:2:2 CDCI. Media can come from the main file or a matching OMF media file. Legacy `2997/100` frame rate stays exact. Two Avid Toolkit-authored audio and picture examples passed dual export.
- Preserved 10-bit 4:2:2 through ProRes Proxy stitching and black-frame insertion.
- Added channel selection for multiple OMF mono tracks sharing interleaved media. It uses the file-track channel number and retains each trim. Both export modes passed sample-by-sample comparison against an independently written Avid Toolkit fixture.
- Added WAV and AIFC in external OMF containers, matched by media ID. Four combinations of container and ordinary external media passed dual export and relocation checks.
- Added linear mono track pan for AAF and OMF. Post-fader applies it per sample and Live keeps editable keyframes. A native Media Composer curve passed WAV checks and read-back in Live 12.4.16.
- Added supported step changes in AAF and OMF volume and mono track pan. WAV uses the right-hand value at the step. Live writes two keys at the same beat for supported track controls. Clip volume and out-of-range track curves are rendered at the step and dry media is collected.
- Corrected a specific fade-to-silence from DaVinci Resolve 21.2.1 by starting it one frame earlier to match Resolve’s render. The original clip and cut remain. A native AAF, 0 dB crossfade, and an independent timecoded movie were compared.
- Added readable continuous AAF source timecode to analysis and both export reports, separately storing project timecode and each clip’s source trim. Verified a camera MOV and BWF from a native Resolve AAF frame by frame and sample by sample.
- Added readable OMF 2 media-start timecode to analysis and both export reports. The file start can map to a continuous section after a tape timecode jump. Avid Toolkit timecodes, WAV markers, and ALS trims were checked.
- Fixed SMPTE reference sync across midnight by using overlap between the project and movie. Ambiguous dates ask for a frame offset. Native Resolve and 29.97 DF sync in both directions passed.
- Fixed an Audition native OMF case where external WAV was mistaken for Bento. Separate OMF containers still use media ID checks.
- Filename-based relinking checks declared channel count, rate, bit depth, and sample count. Reports list mismatches. Use an exact path if more than one candidate still matches.
- Added SHA-256 verification of WAVs, picture, and collected source media to both export reports. Content changes are detected even when size and format still match.
- With **Keep Reference Audio** enabled, both output movies retain their original audio and the Ableton video track starts muted.
- Added standard AAF and OMF 2 linear track volume. Post-fader applies it per sample and Live keeps editable nodes. Tested compensation for Live’s fader interpolation and verified renaming, saving, and reopening clips.
- Added static AAF mono track pan and explicit Avid mute. Verified a left-panned Premiere track and an Avid muted track in Live.
- Cancellation during dual export or a batch keeps completed results and cleans up the active output directory. Completed 128-track short and 64-track one-minute stress tests.

## 0.1.0 · 2026-12-12

- Initialized the local repository and prototype CLI.
- Adapted the OmaAudio AAF and OMF audio readers, with rational clip positions and durations.
- Added local lookup for external media, ambiguity reports, explicit relink mappings, and embedded audio extraction.
- Added pre-fader WAVs, a reference movie sharing the output origin, reports, and verification.
- Added an experimental ALS writer using a local Live 12 audio template with individual clips and self-contained media paths.
- Recorded initial results using public AAF projects and reproducible AAF, OMF, and movie fixtures.
