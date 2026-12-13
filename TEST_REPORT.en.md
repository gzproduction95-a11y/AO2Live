# Converter verification report

[简体中文](TEST_REPORT.md) · English · [Project home](README.en.md)

This report records automated regression tests and hands-on DAW checks. Reproducible tests are included in the repository. Original DAW projects, media, installers, and detailed run records are kept locally.

Testing took place on 2026-12-12 and 2026-12-13 on Apple Silicon ARM64 with macOS 15.7.7, Python 3.12.16, and pyaaf2 1.7.1. Media tools included local FFmpeg 6.0 and a separately built ARM64 FFmpeg 9.1. Ableton Live and LivePilot reported version 12.4.16. Early tests used an unsaved Set. Later standalone opening, relocation, and playback tests used test copies.

## Reproducible automated checks

```sh
.venv/bin/python -m unittest discover -v
.venv/bin/sessionconvert --version
```

The initial 0.1.0 suite passed 17 tests. The tests generate deterministic AAF, OMF, and picture fixtures. Later 0.2.0 runs are recorded below.

- Mixed embedded AAF and linked media with Chinese paths, including mono and stereo, known single-sample impulses, trims, leading and trailing gaps, reused references, and exact WAV sample counts.
- AAF cross-rate trims from a 25 fps edit slot to a 48 kHz source. StartTime uses the SourceClip’s owning slot rate. A 44.1 kHz to 48 kHz test checks the resampled impulse position.
- OMF 2 Bento in both byte orders, embedded WAV, gain fades, a nonzero timecode-slot start, and explicit rejection of OMF 1 headers.
- 29.97 and 59.94 DF counts, skipped frame labels, and independent rounding over long timelines. The math test covers two million frames, or about 9.3 to 23.2 hours at the test rates. Continuous long-video playback remains untested.
- Wrong-match prevention, missing and ambiguous media, relink maps, malformed files, output collisions, and input integrity.
- A 29.97 fps reference with leading and trailing black, with all six frames decoded and checked. A 23.976 fps sequence checked trims, stitching, and a one-frame black gap. Stream copy and retaining reference audio were tested separately.
- ALS separates Arrangement beats from source seconds, with Warp and Loop off. Checks cover overlapping tracks, media deduplication, relocation without original media, and missing-media errors.

### Separate channel settings for WAV and Live

All 98 regression tests passed. A mono/stereo AAF verified WAV-only and Live-only L/R splitting, including exact samples, channel lengths, and filenames. The Live checks covered pan, clip positions, trims, relative paths, and relocation. With both splits on, 5.1 followed the existing surround rules.

The updated ARM64 ZIP was unpacked into a path with Chinese characters and spaces. The app passed strict signature verification and was launched and quit from that folder. The bundled engine checked WAV-only split, Live-only split, and both together. This Live validation covered structure and media. Playback of these split-channel examples remained pending.

### VideoToolbox H.264 on Apple Silicon

FFmpeg 6.0 and the separately compiled 9.1 build both passed 34 tests. The 9.1 `ffmpeg` and `ffprobe` are ARM64 and dynamically link only to macOS system libraries. They were built using Xcode’s macOS 26.2 SDK and declare macOS 15.0 as the minimum. They ran on macOS 15.7.7. [FFmpeg sources](https://ffmpeg.org/download.html)

```sh
# Run in the unpacked FFmpeg 9.1 source directory.
./configure --disable-autodetect --disable-gpl --disable-nonfree \
  --disable-version3 --disable-doc --disable-ffplay --disable-network \
  --enable-videotoolbox --enable-audiotoolbox
make -j 6 ffmpeg ffprobe

# In the converter directory, use the absolute path to the FFmpeg build.
PATH="/path/to/ffmpeg-9.1:/usr/bin:/bin" .venv/bin/python -m unittest discover -v
PATH="/path/to/ffmpeg-9.1:/usr/bin:/bin" .venv/bin/python -m tests.qualification_videotoolbox
```

- The 9.1 build had no `libx264`. A mixed-media AAF was exported to MOV with auto selection and to MP4 with explicit VideoToolbox selection. For each format the WAV and ALS outputs shared a byte-identical reference movie.
- Each export produced 14 frames at `24000/1001`, with the expected timestamps and black, red, and blue picture sequence. The two stems had 28,028 samples each, with exact impulse positions and levels. The ALS retained three individual clips and passed offline verification after relocation and deletion of source media.
- AVFoundation checked six out-of-order seeks for each format. Returned timestamps and frame colors matched. These macOS decode checks did not exercise Live’s video window. [AVAssetImageGenerator](https://developer.apple.com/documentation/avfoundation/avassetimagegenerator)

### ARM64 CLI test package

The build script packaged CPython 3.12.16, pyaaf2 1.7.1, and FFmpeg 9.1. The package was about 62 MiB. All 52 Mach-O files were ARM64, with no absolute links to Homebrew or the user directory in dynamic links or run paths. [Build instructions](README.en.md#build-a-local-arm64-cli-package)

- Copied the package to a directory with Chinese characters and spaces. With inherited environment variables removed and only system `PATH` available, `inspect`, `validate`, and dual export worked on synthetic AAF and OMF. The AAF produced 61 ProRes Proxy frames and two 122,122-sample WAVs. The OMF produced a 7,100-sample WAV. All four outputs verified after moving them and removing sources.
- The relocated package passed `qualification_videotoolbox --engine` for both MOV and MP4, including frames, samples, and individual clips. The ALS used a local Live 12 template. Opening and playback in Live were still pending for this build.

### Native Pro Tools and Logic Pro OMF

The two PRONOM OMF 2 fixtures contain 44.1 kHz, 16-bit embedded audio. Extracted AIFF/AIFC was decoded and compared sample by sample with the stems. Five pieces of media collected by the two Sets also matched the original PCM. Both Sets verified offline after removing the original projects and moving the outputs to a path with Chinese characters and spaces. [Sample notes](https://preservation.tylerthorsted.com/2023/04/28/open-media-framework/) · [Pinned fixtures](https://github.com/thorsted/PRONOM_Research/tree/8b3e3e4e23910e869193b767515eef0afce2055b/Submissions/Open%20Media%20Framework%20Interchange/Samples)

| Sample | Reproducible result |
| --- | --- |
| `ProTools9-Sample02.omf` | Digidesign DigiTranslator 1.0, little-endian, 29.97 NDF. Two mono tracks of 66,216 samples each and four individual clips. |
| `LogicPro-omfv2.OMF` | Logic Pro 8.0.0 1437, big-endian, 25 fps. One track and one clip, with exactly 88,200 samples trimmed from the start of the source and 382,751 output samples. |

Place both pinned fixtures in one folder and run `.venv/bin/python -m tests.qualification_pronom /path/to/fixtures`. The script checks SHA-256 before running. Local verification results are kept with the research records.

### ARM64 SwiftUI app

On macOS 15.7.7 the locally signed ARM64 `SessionConvert.app` used its Chinese interface and bundled FFmpeg 9.1. It passed strict signature verification. Both export modes were on by default.

- The GUI analyzed a mixed AAF and movie as two tracks and two media sources at 23.976 fps with DF timecode. With frame offset 0 and MOV H.264, the output had two 122,122-sample stems and byte-identical 61-frame reference movies using `h264_videotoolbox`. The Set contained three individual audio clips and video. Both outputs verified in the app.
- A native OMF batch selected two files with the same internal name, `ProTools9-Sample02`. Analysis showed both input filenames, and the app produced two separate WAV and two separate ALS folders at 44.1 kHz. All four verified in the app.
- The Swift process bridge was exercised with the real CLI and per-track progress. Cancellation waits for the child to exit. A one-hour synthetic AAF canceled during stem rendering exited with 130, cleaned up temporary files, and kept the source SHA-256 intact.
- That engine revision passed 36 tests. Initial UI tests used the file picker. In a later UI test, a one-hour 192 kHz, 24-bit WAV-only job was canceled after progress reached track 0 of 2. The app showed **Canceled** and re-enabled **Convert**. No final or temporary files remained, and the source hash was unchanged. Finder drag and drop was still unconfirmed.
- In a dual-export batch, a short AAF completed both outputs before a one-hour AAF was canceled during rendering. The app kept both completed results visible. Both verified using the bundled CLI, and they were the only outputs on disk. SIGTERM at the publish boundary also preserved completed results and returned `130`. [Cancellation tests](tests/test_cancellation.py)

### Unpacking the ARM64 ZIP

The zoom-adjusted build passed AAF and OMF dual export and nested signature checks after unpacking, and 95 source tests passed. A 12-second Set used an initial zoom of 0.06, close to Live’s saved Fit Width value of 0.06051. The two-hour Set used about 36. Live 12.4.16 opened both bundled-engine outputs and read one and seven individual clips, respectively. The last long-project clip was at `1:59:59.526`. Screenshots taken while Live was in the background showed the preceding Set and were excluded and removed. The original test Set was restored. Actual initial visible range requires a foreground test.

The nested-code layout passed strict `codesign` checks of the engine, FFmpeg, and FFprobe in a path with Chinese characters and spaces. App resources contained no Mach-O files. The Swift `EngineRunner` completed an AAF with reference audio and embedded Audition OMF. All four results verified, and 83 files and links matched the manifest before and after. That revision passed 94 source tests. The distribution check found no notarization ticket, and the local machine had no Developer ID Application certificate.

The builds below were unpacked in paths with Chinese characters and spaces and passed strict local signature checks. Bundled-engine tests used only the system `PATH`. The intermediate test ZIPs and their release materials were cleaned up where noted in the original records.

| Build | Packaged checks and regression results |
| --- | --- |
| Reference audio | ARM64 checked. Dual export verified both relocated folders and the ALS. Both 300-frame MOVs decoded to PCM with the same SHA-256 as the source movie. FFmpeg 9.1 regression: 94. |
| Media content checksums | ARM64 checked. Both native Resolve outputs verified after relocation. Flipping one WAV byte or substituting same-size, same-rate, same-frame-count black MOVs produced four file-specific errors. Changing dry crossfade media also failed verification. All passed again after restoring media. Regression: 93. |
| Relinking | ARM64 checked. Native Resolve tests covered missing media, same-name length mismatches, ambiguous same-name matches, and exact relinking. Embedded and linked native Audition OMFs matched sample by sample. Both outputs from all three projects verified after relocation. Regression: 92. |
| Midnight sync | ARM64 checked. Dual export from native Resolve AAF passed using both external reference and AAF picture. Frame and sample checks after relocation matched source runs. Regression: 90. |
| OMF source timecode | Dual export of the Toolkit discontinuity OMF and three-timecode Resolve AAF passed relocation verification. All five OMF impulses and media-start timecode matched Toolkit read-back. AAF still matched prior frame and sample checks. Regression: 88. |
| AAF source timecode | The native Resolve AAF passed analysis and dual export. Both relocated folders and the ALS verified. The 49 video frames, 94,080 samples per channel, and both reports matched the source run. Regression: 86. |
| Resolve fades | The three native cut, clip fade, and 0 dB crossfade examples passed dual export and all nine checks after relocation. Exact-cut stems matched sample by sample. Picture retained both shots and the 12-frame gap. The fade and crossfade WAVs differed from Resolve by at most one 16-bit unit, and summing the ALS crossfade media on the timeline matched exactly. Regression: 84. |
| Volume and pan steps | Four OMF tracks passed dual export with 48,000 frames each. Two hold curves were exact, and two linear curves with steps differed by at most one 16-bit unit. Verified both output folders, source media, and same-beat keys. |
| Track pan | Dual export tested a native Media Composer AAF, two OMF pan encodings, interleaved and linked audio, and two embedded OMF picture fixtures. |
| OMF audio | Shared stereo, four linked tracks, embedded JPEG, and embedded 4:2:2 CDCI passed dual export. WAV and Live folders and individual ALS files verified. Both audio projects also matched per-channel trims and samples. |
| Embedded OMF picture | ARM64 checked. Both Toolkit-authored OMFs passed dual export and folder and ALS checks. The release materials matched package hashes and FFmpeg sources. |
| Earlier local test ZIP | Passed conversion, relocation, and cancellation. Checked 68 app items, 10 release-material files, and matching FFmpeg sources. Regression: 63. |

### Installing locally from a ZIP

The nested-code test ZIP was copied to `/Applications/SessionConvert.app` and opened as its own window on Apple Silicon and macOS 15.7.7. Its bundled engine analyzed and exported an AAF with reference video and an embedded Audition OMF. All four outputs verified, and the signed files and links matched the manifest before and after conversion. The system’s security settings were used. The installed app and evidence were kept, and temporary copies and conversion files were cleaned up.

The local installation was updated to the zoom-corrected build after checking manifests and closing the idle app. The new instance opened at the same path and passed both dual exports again. A later update fixed integer full-scale warnings. After launch, the bundled engine again passed the AAF and Audition OMF export checks and the app manifest check.

A macOS process sandbox was used to deny network access and reads from the Ableton installation. Control tests confirmed both denials. The engine still exported AAF with VideoToolbox picture and native Audition OMF. All four results verified. The restriction covered the test process and its children.

## AO2Live conversion window

On macOS 15.7.7 a copy with isolated preferences opened in English. Switching to Simplified Chinese preserved the 96 kHz setting, original WAV channels, and L/R splitting for Live. A fresh launch also restored the selected language.

A native test with reference video and external audio completed both exports. WAVs kept their original channels and Live collected L/R mono files. The unpacked ZIP passed ARM64 and strict signature checks. The bundled engine verified media content for both outputs. All 98 Python tests passed.

The Media Folder drop target displays a dashed black outline. Folder selection was verified in the window. Automation did not reproduce a complete Finder-to-window drag gesture.

### Integer full scale and clipping warnings

The installed build identified the affected 16- and 24-bit stems when an AAF reached ±1.25 or an OMF crossfade reached 1.25. Integer samples reached their representable limits and 32-bit float kept the over-range values. The AAF’s 0.25 sample agreed across bit depths. Exactly −1.0 retained its original negative full-scale samples and stopped triggering a false warning. The full suite passed 97 tests. Generated media and outputs were removed. [Endpoint regression](tests/test_sessionconvert.py)

### Irregular frame intervals with matching rate headers

Two eight-second MOVs reported an average and declared rate of 25 fps. One was CFR and the other had a 10 ms timestamp step at frame 197. The installed engine stream-copied the first and re-encoded the second with VideoToolbox. Both dual exports had 200 frames on a packet-verified zero-based 25 fps grid. The bright frame remained at frame 197. Both stems had 384,000 samples with silent tails and both exports verified.

### Standalone ALS generation

The default skeleton is generated in code for Live 12.4. `tests.qualification_standalone_als` blocks reads from the Live application install and calls the real CLI. A mixed AAF and native Audition OMF completed both modes. Nine clip positions and trims were checked, with each fixture aligned to 63 video frames and 126,126 samples per track. All relocated outputs verified without the test inputs. The bundled engine reported `template_source=standalone` for AAF and native DigiTranslator OMF.

The signed `.app` was moved to a path with Chinese characters and spaces. With only system `PATH`, the bundled engine exported the native Logic Pro 8 OMF and verified both WAV and ALS folders. The full suite passed 41 tests.

The first candidate wrote `PostProcessFreezeClips` as a Boolean. Live 12.4.16 crashed when expanding it in the browser. The field was corrected to an integer, with node order and freeze track structure fixed. Offline validation now rejects that field error. A recovery copy of the previous nine-track Set remained local. Testing continued in a blank Set after restart. [Ableton recovery notes](https://help.ableton.com/hc/en-us/articles/115001878844-Recovering-a-Set-manually-after-a-crash)

The corrected candidate expanded in Live 12.4.16 with two audio tracks, a reference video track, and the main track. For the same AAF and movie the default export XML matched except for media modification timestamps. The next standalone opening test identified and fixed the slot count.

### Opening and moving a Live Set

Live 12.4.16 initially rejected the Set because it had fewer freeze slots than scenes. The writer now generates matching slots for the two audio tracks, the video track, and the main track. `verify` rejects a bad audio-track slot count. The corrected Set opened from Live’s File menu both in place and from a relocated path with Chinese characters. LivePilot read 125 BPM, two tracks with eight audio clips each, and one reference video from 0 to 12 seconds.

- With the original export and test inputs moved away and the previously opened copy archived, two LivePilot passes checked audio regions, L/R levels, and seeks at 1, 6, and 10 seconds. The reference track audio stayed silent. Playback was stopped and the original cursor restored.
- Live’s native main-track render from the relocated Set had 576,000 samples per channel, exactly equal to the sum of the two stems. Live rendered the 25 fps source at 30 fps. All 360 numbered frames were compared, with a maximum difference of 5/6 of one source frame. Color changes stayed at 4 and 8 seconds. [Render comparison](tests/qualification_live_render.py)
- Live saved a separate test copy after renaming the first clip through LivePilot. After opening a different Set and returning, the name, original positions, all 16 audio clips, and the independent video track remained. The original Set hash was unchanged. Live’s save added absolute media paths. Verification still checks the relative project files and reports missing ones. [Path regression](tests/test_als.py)
- After relocating that edited Set and moving the media at all three stored absolute paths, Live kept the names and positions and played both tracks. File handles showed it using two WAVs and one MOV in the new folder. At 6.24 seconds the window displayed frame 156, matching the corresponding source picture. The original project and media were restored with unchanged hashes.
- Opening another relocated copy displayed the floating video window from saved settings. Five of seven out-of-order paused seeks matched exact source frame numbers. The other two showed the previous frame, a maximum difference of one frame at 25 fps. Playback from the last point showed frames 34, 50, and 65 in the expected time ranges. The previous Set was restored.
- In a separate Set, the user moved a clip one beat later, shortened it by one beat, and ran **Collect All and Save**. LivePilot read the change from beat 8 to 9 and from eight beats to seven. Live 12.4.16 reopened the moved folder with the edit, video position, and both media SHA-256 hashes intact. The installed verifier also passed. The previous Set was restored.

A new target-version Set was produced with the media checksum test package and verified in a relocated Chinese path. The same copy passed the Live 12.4.16 baseline with 16 audio clips, one video clip, correct audio in three regions, and silent reference audio. After restoring the previous Set, rechecked media and Set hashes were unchanged. The official 12.4.6 disk image passed its internal checksum. Mounting it requires checking the image’s license terms. Live 12.4.6 remains pending.

### Keeping reference audio

A 12-second 440 Hz reference and a 660 Hz program track present only in the middle were dual-exported. Both MOVs kept their source PCM. In Live 12.4.16, the relocated Set played with silence before and after the program region, signal on the program and main tracks in the middle, and zero audio on the reference track at every checkpoint. A seek to 6.24 seconds showed the expected frame 155 in this fixture. The previous Set was restored and both ALS hashes were unchanged.

### Track volume automation

Synthetic AAF and both OMF byte orders verified independent track and clip volume. Post-fader WAV evaluates track curves per sample. Pre-fader still applies clip gain and leaves track curves to mixing. Linear curves within fader range become editable Track Volume. Out-of-range curves are rendered to clips while keeping dry media and original keys. Reviewed real Avid, Premiere, Resolve, Pro Tools, Audition, and Wabcut files did not supply usable linear track-volume fixtures, so coverage for this behavior comes from synthetic files. [AAF test](tests/test_aaf_track_volume.py) · [OMF test](tests/test_omf_track_volume.py) · [Export test](tests/test_track_volume_exports.py)

Live 12.4.16 interpolated the midpoint of a 25% to 75% two-point ramp at about 43%. After compensation, the eight-second test retained all five source nodes and wrote 24 editable points. The fader readouts for 50% at three and eight seconds differed by 0.000171. The 48 kHz native master render had 384,000 samples per channel with identical L/R. Two constant regions matched sample by sample. Relative RMS error for the whole render was about 0.030%. The native video had 240 frames at 30 fps and changed colors at two, four, and six seconds.

The corrected build passed 55 tests with ARM64 FFmpeg 9.1 and local app signature checks. The bundled engine ran dual export with system `PATH` alone. Both modes and a Set saved by Live again passed relative media checks after relocation. The local test build was cleaned up.

## Professional editor fixtures

### Premiere and Media Composer AAF pan and mute

Three native LibAAF projects completed both modes. The left-panned Premiere track used its original mono WAV and read back at `-0.5` in Live 12.4.16. The hard-right Media Composer stem had zero signal on the left, and its muted stem was silent. Live read the first track as active and the second as muted. Avid Solo is reported. The missing Premiere stereo media and Avid MXF used the substitutes listed in the reports. The tests checked pan position and mute. [Native AAF samples](https://github.com/agfline/LibAAF/tree/7925dff4026be06b4edfacdfe458887c2d6503ca/test/aaf)

### Track pan automation

A native Media Composer 23.12 AAF yielded six dynamic pan keys. The Live export wrote seven editable keys to hold the last value through the end. The missing MXF was replaced with a known 48 kHz mono square wave. Two post-fader WAVs were checked over 96,096 frames each. Dynamic pan differed from the independent nearest-sample grid by at most one 16-bit unit. The static hard-right track matched exactly. Both relocated folders and the standalone ALS verified after the input copy was moved away.

Live 12.4.16 opened the relocated Set and reported dynamic pan and signal during playback while track two stayed hard right. Seven paused seeks to left, right, center, or intermediate positions matched the source pan curve within 0.0000002 on a −1 to +1 scale. The prior Set was restored. This check measured pan position. Live and the post-fader stems use their respective pan laws. [Live panning notes](https://www.ableton.com/en/live-manual/12/audio-fact-sheet/#panning)

Avid OMF Toolkit 2.2 wrote two OMF 2 projects using its default data-kind tags and the specification’s stereo-output tags. Their post-fader WAVs were byte-identical, with at most one 16-bit unit of error against the independent 48,000-frame stereo calculation. The moved Live Set kept the original mono source, trims, and three pan keys. Five checks in Live 12.4.16 matched exactly for the default Toolkit form.

Automated tests cover keys outside the exported interval, source track start, independent pan and volume curves, and WAV rendering with both. [AAF test](tests/test_aaf_track_mixer.py) · [OMF test](tests/test_omf_effects.py) · [Export test](tests/test_track_volume_exports.py)

### Native DaVinci Resolve export

DaVinci Resolve Studio 21.2.1.7 created and exported the test project via its connector, with original mono and stereo WAVs, two linked MOVs, and a gap. The actual clip positions were recorded independently. The timeline was 100 frames at 25 fps from `01:00:00:00`. Each stem had 192,000 sample frames matching the source trims. The reference had 50 red, 12 black, and 38 blue frames. The Set retained four clips, source cut points, and a separate video track. Both outputs verified after relocation and removal of the source copy.

An independent native ProRes reference from Resolve carried `01:00:00:00`. Selecting it produced auto-sync at zero offset with 100 frames at 25 fps, and both output folders verified.

A separate native AAF checked media relinking. With the original WAV archived, analysis first reported it missing. A same-name candidate at the correct rate and depth but twice as long yielded expected and actual counts of 48,000 and 96,000 samples and was rejected. One correctly sized match relinked automatically. Adding a second same-length recording produced ambiguity and no output. Supplying the exact recording put the WAV impulse at sample 3,941, retained ALS placement and trim, and passed all three relocation checks. [AAF media rate and length](https://aafassociation.org/html/specs/aafspec-v1.0.1.pdf#page=66)

A 25 fps Resolve project started at `23:59:59:22` and used a four-frame movie from `00:00:00:00`, placed at frame 3. External auto-sync and direct AAF picture both passed WAV and ALS export. The movies were byte-identical at three black, four blue, and three black frames. Each audio channel had 19,200 samples matching the source. Additional 29.97 DF tests covered both directions across midnight and asked for frame offset when more than one date overlapped. [SMPTE 24-hour timecode](https://pub.smpte.org/latest/st12-1/st0012-1-2014.pdf#page=9)

A native AAF with separate project, camera, and recorder timecodes used `01:00:00:00`, `03:12:34:05`, and `01:22:30:00`. Analysis and conversion retained all three by following file-source and physical-source references. Both reference outputs had 49 frames, with source ranges 9–20 and 45–63 and black at the edges and between shots. Split mono WAVs had 94,080 samples per channel matching independent calculations. The ALS clip started at project frame 1 with a six-frame source trim. [Source timecode tests](tests/test_source_timecodes.py)

Resolve supplied mono and stereo renders of three fades in and three fades out. This release’s AAF fade to silence was one frame shorter than the native render. Fade-ins agreed. The correction targets the Resolve 21.2.1 linear 0–100 fade-to-silence signature only. Compared 192,000 sample frames per track after removing Resolve’s −3 dB per side for mono. Mono error fell from 1,207 to at most one 16-bit unit, and stereo from 1,336 units to exact. Clip boundaries stayed the same. [Regression test](tests/test_resolve_fades.py)

A native 10-frame 0 dB crossfade ran from frame 45 through 55. Across 172,800 sample frames, the WAV differed by at most one 16-bit unit after accounting for mono center attenuation. The ALS kept two editable clips with rendered overlap gain and dry media. Live 12.4.16 opened the relocated Set and read the two clips, an overlap from beat 3.6 to 4.4, and a reference track. Playback showed signal on both audio tracks. The exact overlap waveform was checked offline. The prior Set was restored.

### OMF source timecode

Avid OMF Toolkit 2.2 wrote embedded 48 kHz, 16-bit PCM in an OMF 2 project starting at `01:00:00:00`. The media started at tape frame 27 after a discontinuity at frame 20. The Toolkit read frame 397,657, or `04:25:06:07`. Analysis and both export reports matched, and the relocated exports verified. All five impulses matched in the 11,520-sample output. The ALS clip started at project frame 1 with a two-frame source trim. Its 19,200 collected source samples matched.

The tests also cover both byte orders, a source starting in a tape timecode gap, and the start of linked picture. Source timecode is unknown when media starts in a gap. The nine-frame picture sequence, source trims, and black remained correct. The source timecode describes media start. OMF clip placement and trim still determine the edit. [OMF 2.1 source coordinates](https://www.cubase.it/wp/wp-content/uploads/2014/12/omfspec21.pdf#page=210) · [Timecode regression](tests/test_source_timecodes.py) · [Linked video regression](tests/test_omf_picture.py)

### Volume and pan steps

Avid OMF Toolkit 2.2 wrote four tracks with hold volume, coincident linear volume points, hold pan, and coincident linear pan points. Each switched at the intended sample at 48 kHz. At sample 24,000, hold pan switched from `(12000, 0)` to `(0, 12000)`. Synthetic AAF covers holds and equal-time keys. ARM64 FFmpeg 9.1 passed 82 tests. [AAF parser test](tests/test_aaf_track_mixer.py) · [Export and sample tests](tests/test_track_volume_exports.py)

Live 12.4.16 opened the relocated output. At beat 1 the hold pan switched left to right, the other pan jumped from about −0.51 to +0.5, and both volume tracks stepped. At beat 1.5 hold pan returned to center and hold volume switched to its next value. The prior Set was restored. In-range track steps stay editable. Out-of-range curves and clip volume can be rendered with dry audio retained.

### Media Composer 23.12 picture AAF

The OpenTimelineIO retiming fixture and matching Avid reference were pinned to `237e9bec0245b6a3dafabf63edc5eb28235e64ac`. With the independent reference, each WAV had 6,394,000 samples and the movie was copied for all 3,197 frames at 24 fps, with matching packet hashes. The ALS had 31 audio clips and one video clip. Both outputs verified offline. [Fixture](https://github.com/jminor/otio-time-warp-test-suite)

Direct AAF picture relinked four normal-speed shots and retained trims. The 37 Motion Control shots were reported together, starting at `19/3` seconds, and export stopped at the picture diagnostic. The reference override kept the diagnostics in the report and yielded byte-identical packets for all 3,197 frames in both modes.

### Embedded and linked picture

- Synthetic AAF embedded encoded DNxHR-LB at `24000/1001`. Both shots retained trims and the gap. The outputs shared nine frames, and stems had 18,018 samples per channel. Black, blue, red, and both impulses appeared at the expected positions. Synthetic 1080p25 DNxHD also passed both modes. [AAF test](tests/test_aaf_picture.py)
- A synthetic little-endian OMF 2 picture track referenced a MOV via a Master Mob. Both start offsets and trims were retained. Both modes shared a nine-frame 25 fps reference, with 17,280 samples per stem channel. [OMF test](tests/test_omf_picture.py) · [OMF 2.1 reference spec](https://www.cubase.it/wp/wp-content/uploads/2014/12/omfspec21.pdf#page=202)
- Synthetic OMF 2 embedded picture covered little-endian 32-bit and big-endian 64-bit JPEG indexes, Unicode OMF media filenames with matching IDs, and padded uncompressed 4:2:2 frames. Trims and black were in order, with nine frames at `24000/1001` and 18,018 samples per track. Both moved outputs verified without inputs. Bad indexes, mismatched IDs, interlaced JPEG, and truncated uncompressed data produce diagnostics. [Embedded OMF test](tests/test_omf_embedded_picture.py)
- Toolkit 2.2 independently wrote a 24-frame, 24 fps JPEG OMF with 48,000 samples and an eight-frame, 25 fps CDCI OMF with 15,360 samples. All 24 JPEG packets, 49,152 UYVY bytes, and PCM samples matched originals exactly. Both export modes verified after relocation and removal of input copies. Audio and picture durations matched in both fixtures. These are independently authored Toolkit samples. Native embedded export from editors such as Media Composer is pending. [Toolkit](https://github.com/LWKS-Software/omfkt22/tree/4216021db63f3ef6f094b24f260fbdd67f4cb7e2)
- ProRes Proxy stopped downsampling via a 4:2:0 intermediate and stays in 10-bit 4:2:2. Decoded RGB from both OMF conversions matched direct ProRes Proxy encodes frame by frame. The 70-test ARM64 FFmpeg 9.1 suite and six related FFmpeg 6.0 tests passed. [Chroma regression](tests/test_video.py)
- Live 12.4.16 opened the relocated JPEG OMF Set. LivePilot read one audio and one video clip, both spanning beat 0 to 2, or one second at 120 BPM. Audio played and the video track stayed silent. The previous Set was restored and hashes were unchanged. Direct observation of this fixture’s video window remained pending.
- Of 117 public AAFs from LibAAF, pyaaf2, OpenTimelineIO, and Avid retiming fixtures, 46 had digital picture source descriptors. Only one contained video data. It was authored by PyAAF and had 25 frames of 1080p24 DNxHD and no audio. The search did not find a native embedded audio/video sample from the four editors checked. [Avid embedded picture export](https://kb.avid.com/pkb/articles/en_US/Knowledge/How-to-export-an-AAF)

### OMF 2 shared interleaved audio

Toolkit 2.2 authored a 48 kHz, 16-bit stereo WAV with a left impulse at sample 600 and a right impulse at sample 2,300. The tracks used right first, with source trims of 100 and 200 samples. The aligned mono stems were 4,000 samples each, with the right and left impulses at 2,200 and 400. ALS collected each full mono source, retained both trims, and verified offline. The Toolkit’s own reader did not validate the logical stereo experiment, so that fixture covers file tracks with explicit channel mappings. [Dual-export test](tests/test_omf_channels.py)

Regression coverage includes different physical and logical numbers, reversed order, consecutive tracks with unspecified physical numbers, and missing, duplicate, or out-of-range mappings. Live 12.4.16 opened the relocated Set and read both clips in order at 4,000 samples each at 48 kHz.

### OMF 2 external audio containers

Toolkit 2.2 authored a four-track project with WAV and AIFC in OMF containers plus ordinary WAV and AIFC. The Toolkit read 8,192 samples from each source. Both exports matched a 6,000-sample region from source sample 1,200 on all four tracks. The two containers reused the same numeric object ID but matched their separate source Mob IDs. Both relocated outputs verified without the test inputs. Swapping a container produced the expected media ID error.

Live 12.4.16 opened the relocated Set and read four separate clips of 0.125 seconds starting at the Arrangement origin. The prior Set was restored. All 73 tests passed with ARM64 FFmpeg 9.1.

### LibAAF regression fixtures

Fixtures used LibAAF `7925dff4026be06b4edfacdfe458887c2d6503ca`. See [Compatibility](COMPATIBILITY.en.md) for the broader scan.

| Sample | Reproducible result |
| --- | --- |
| Premiere Pro `PR_WAV_Internal.aaf` | Embedded mono, 172,847,875 samples at 48 kHz. Clip start 172,799,827, source offset 1,602, and end 172,847,875. Each is one sample away from LibAAF’s reference, and both use a length of 48,048 samples. Before the fix, AO2Live read the offset as one sample. [LibAAF expected values](https://github.com/agfline/LibAAF/blob/7925dff4026be06b4edfacdfe458887c2d6503ca/test/expected/PR_WAV_Internal.aaf.expected#L56) |
| Premiere Pro `PR_WAV_External_sub_sub_directory_UTF8.aaf` | Found linked media in a Unicode subfolder. The 48 kHz stem had 3,840 samples. |
| Pro Tools `PT_PCM_Internal.aaf` | Embedded 16 kHz audio, 3,600 seconds of leading silence, and 172,896,000 output samples at 48 kHz. |
| Pro Tools `PT_WAV_External_same_directory.aaf` | Linked 32 kHz WAV and a 48 kHz output with 172,896,000 samples. |
| DaVinci Resolve `DR_Mono_Clip_Positioning.aaf` | Linked through LibAAF’s `test/res`. Four distinct clips shared one collected source in the experimental 127 BPM ALS and passed structure validation. |
| Media Composer `MC_TC_29.97_DF.aaf` | Read the DF start and clip placement. The missing MXF was reported. |
| Wabcut `audiopost.omf` | Independently exported OMF 2, SHA-256 `31be37ac198ed89eeb6a9b8b4473fc37cf4ba76db1921e596abcaac8877f163c`. Version 0.1.0 rejected top-level StereoSound pan. The 0.2.0 development results are below. |

## 0.1.0 example dual export

A synthetic mixed AAF yielded one mono and one stereo stem, each 122,122 samples at 48 kHz and 24-bit. Its silent reference MOV had 61 frames at `24000/1001`, with zero duration difference from the audio. The same 61 input frames were also tested in MOV/ProRes Proxy and MP4/H.264.

The experimental ALS had two audio tracks, three individual clips, and two collected files. It passed structure validation and remained marked `Partial Success`. The active Live Set was preserved. Full opening, playback, video window, editing, resaving, and relocation had yet to be verified at this stage.

## Audition in the active unsaved Live 12.4.16 Set

Two WAVs and one H.264 MOV from a synthetic AAF were manually imported from the Live browser. Each lasted 12 seconds. Each WAV had 576,000 samples. The silent 25 fps MOV had 300 frames and changed color at frames 100 and 200.

Live enabled Warp and Loop on manually imported WAVs, producing 32 beats or 15.36 seconds at 125 BPM. Turning both off gave all three clips the same 1.1.1 start and a length of 25 beats, or 12 seconds. The video was already unwarped.

LivePilot recorded left/right levels during playback. Only the mono stem played at the start, both played in the middle, and only stereo played at the end. The video track stayed silent. Playback returned to 1.1.1 and stopped. This check covered importing stems and a MOV into an existing arrangement. Frame-by-frame window checks, standalone ALS opening, and relocation were still pending at this point.

## 0.2.0 incremental verification

An early 0.2.0 run passed 32 tests, with zero failures and skips. Coverage included multichannel source samples, WAV channel layout, ALS splitting, half-sample trim agreement, Audition nested pan and AIFF, plus aligned stems, video sync, relinking, relocation, linear gain, and crossfades. The relocated ALS was checked after removal of input media. Missing collected MOV and dry audio both produced errors. The early wheel installed offline into a fresh environment from the local cache and reported the expected version and verified a sample.

All four Wabcut stems had 38,400 samples at 48 kHz. Compared with samples independently computed from trim, linear gain, and fades, maximum absolute error was `1.491e-8` pre-fader and `2.319e-8` post-fader. The unused hard-pan channel was silent.

Live 12.4.16 saved the current Arrangement video clip as an `.alc`. XML referenced `Samples/Imported/Reference_Video.mov` with relative path type 3 and Warp and Loop off. The 12-second silent clip had 44,100 Hz and 529,200 samples of metadata, an Arrangement span of 0 to 25 beats, and source bounds of 0 to 12 seconds. This native clip informed the converter’s XML.

After re-exporting the 12-second test, both modes shared a byte-identical 300-frame H.264 MOV with SHA-256 `cc4daee8ec8e61d7a22a5831f8f848b3d369609cd5731ec804864c129ccb315b`. The ALS had two source tracks and one `Reference Video` track, all visible when expanded in the Live browser.

### Merging the generated ALS into the current Live Set

The generated `.als` was dragged into the current Set. LivePilot read eight clips on each of the two audio tracks and a 12-second MOV from 1.1.1 on the third track. The movie showed the filmstrip clip border. With the three previous manually imported tracks temporarily inactive, measured levels matched mono at the start, both tracks in the middle, and stereo at the end. Video audio was silent. Seeks at one, six, and ten seconds worked. The earlier track states and cursor were restored and the original Set remained unsaved. [Live video clips](https://www.ableton.com/en/live-manual/12/working-with-video/#2821-video-clips-in-the-arrangement-view)

Live’s **Export Audio/Video** rendered the merged `Reference Video` track to a 12-second MOV. Frame checks confirmed color changes at four and eight seconds. The track’s WAV was silent. Live rendered 4K at 30 fps using local settings, and the converted reference was 640×360 at 25 fps. The current Set also contained a manually imported copy of the same video. Standalone opening, opening after moving, and floating window seek checks were still pending at that stage.

### Wabcut gain and crossfades

Four source tracks became six Arrangement tracks, with individual overlapping clips. Four clips applied linear gain or fades, keeping original sample rate and dry media. Reconstructing two crossfaded tracks from ALS placement, trims, and Clip Gain yielded 38,400 samples per track and at most `1.4901161193847656e-8` error relative to pre-fader WAVs. The renamed Set verified offline and removing dry media produced an error. Reports map clip IDs to original files, trim offsets, and gain settings. Playback of this fixture remains pending.

### One-hour AAF picture sync

`.venv/bin/python -m tests.qualification_hour` generates two mono tracks, eight single-sample impulses, and numbered 29.97 fps picture. Both the AAF and MOV start at `01:00:00;00`. This run used embedded timecode sync and forced a re-encode.

Both modes shared a 107,892-frame MOV. The two WAVs had 172,799,827 samples each. All eight frames and neighboring frames matched, and audio impulses hit their expected samples. The worst audio-to-frame-boundary difference was 0.4 samples. ALS positions differed by less than `1e-8` samples. The movie was about 4.17 microseconds longer than the WAVs. Conversion and offline read-back covered the full hour. [One-hour script](tests/qualification_hour.py)

The OMF source-timecode build regenerated the Set with its bundled engine. After the inputs were archived, Live 12.4.16 opened the moved output and read all eight clips. The maximum position difference was about 0.00275 samples. Out-of-order window captures at frames 17, 72,001, 35,963, 107,863, and 107,888 matched the expected frame numbers. Continuous one-hour playback remains pending.

### Two-hour AAF and WAV over 4 GiB

An ARM64 test package synced to embedded timecode and exported 215,784 frames of 29.97 DF picture via VideoToolbox and a stereo 96 kHz 32-bit float RF64. The WAV had 5,529,594,622 bytes and 691,199,309 samples per channel. The dual export took about 118 seconds. Seven markers were read across the 4 GiB file boundary at the expected samples. The maximum video-to-audio marker difference was 0.4 samples. Both moved outputs and the ALS verified after removing the input. [Reproduction script](tests/qualification_rf64.py)

Resolve Studio 21.2.1 imported the MOV and RF64 at a shared origin. Both covered 215,784 frames. A 33-frame render near the end aligned a picture marker and the stereo impulse beyond 4 GiB on exactly the same 48 kHz sample. Testing used a separate Resolve project and restored the previous empty project afterward.

Live 12.4.16 opened the moved Set and read the local WAV and MOV. LivePilot read seven individual audio clips with a maximum position discrepancy of 0.006 samples. Fifteen seeks across five visual markers and their neighbors matched. Playback at frames 196,607 and 215,770 showed signal on the stems and main track with silent reference audio. The prior Set was restored. This check covered seeking and playback near the end.

Generated media, both exports, and the tail render were cleaned up. The reproduction script, reports, test records, and screenshots were kept. Redundant builds and partial download files for the 12.4.6 disk image were removed, and the complete image was retained for future retesting.

### Dual export of 128 tracks

The synthetic AAF used 64 mono and 64 stereo tracks, 768 clips, and eight reused embedded sources. Both outputs shared a 200-frame movie. Independent checks covered 73,728,000 WAV sample values, 1,536 event markers, and each ALS clip’s position, trim, and relative media link. Eight WAV sources were collected once each. Both relocated outputs verified after inputs were removed.

The ARM64 FFmpeg 9.1 run took about 15.46 seconds and peaked at 137.6 MiB of resident memory. Stems occupied 142.2 MiB and the Live Set 8.24 MiB. This exercise covers eight seconds of dense tracks and file writes. The separate one-hour fixture covers long duration. [Reproduction script](tests/qualification_multitrack.py)

Live 12.4.16 opened a new 128-track Set in a path with Chinese characters after the input directory was removed. LivePilot read all 768 audio clips and one video clip, with maximum position discrepancy of about 0.006 samples. All 128 tracks showed signal during eight seconds of sequential playback. The ALS hash was checked and the prior Set restored.

After adding media checksums, the offline repeat took about 15.34 seconds and both relocated outputs passed. The 64-track, 60-second variant checked 48 clips per track, 3,072 clips total, 6,144 markers, 276,480,000 PCM sample values, and 1,500 video frames. All moved results verified without source files. It took about 35.31 seconds and peaked at 341.8 MiB resident memory.

### Native Adobe Audition 23.5 OMF

Audition 23.5.0.48 exported little-endian OMF 2.0 with embedded AIFF and with linked WAV. The two-track, three-clip native session used explicit trims, reused sources, and different impulses in each channel. Audition exported four mono tracks and six clips. Both OMFs were moved, and the linked media resolved from the new path.

The same 30 fps timecoded movie was used for verification. Both files produced four 48 kHz stems of 88,800 samples. All four post-fader stems matched sample by sample, including impulse position, amplitude, and channel. The reference had 56 frames and a 1/60 second duration difference due to quantization. Both Sets had four tracks, six separate clips, and a movie track from 1.1.1. Renamed outputs passed offline verification after deleting test inputs.

Use `.venv/bin/python -m tests.qualification_audition local-fixtures/adobe-audition-omf` to repeat the offline check. At this stage, Audition ALS playback, additional native Premiere and Pro Tools OMF qualification, and varying pan in Audition still needed separate validation. [Native Audition script](tests/qualification_audition.py)

After support for separate OMF containers was added, a descriptor mislabel caused rejection of some plain Audition WAVs. The reader now checks actual WAV or AIFF headers for that exporter and retains the media ID check for real OMF containers. The bundled engine retest matched all 88,800 samples per channel, retained six clips and 56 video frames, and passed all six relocated folder and individual ALS checks. [Regression test](tests/test_omf_channels.py)

### Resolve and Pro Tools multichannel AAF

Six native LibAAF structures tested stereo, 5.1, and 7.1. Resolve clips came from single interleaved files and Pro Tools clips from separate mono channel files. The original linked recordings were unavailable. Substitutes matched names and format and used separate impulses with known positions and amplitudes on each channel.

The four multichannel Sets expanded to six or eight tracks. The two stereo Sets stayed on one track. Both outputs checked all 32 channels. Each one-frame tail clip in the three Pro Tools AAFs was preserved, and combined durations matched the reference records. All six renamed and relocated Sets verified offline after deleting input media. Unknown speaker layouts were omitted. A separate regression verified retention of the known 5.1 side layout in WAV. [LibAAF fixtures](https://github.com/agfline/LibAAF/tree/7925dff4026be06b4edfacdfe458887c2d6503ca/test/aaf) · [Multichannel script](tests/qualification_multichannel.py)

Live 12.4.16 opened the relocated Resolve 7.1 sample and read all eight mono tracks with one clip each. All tracks showed signal during playback. This used substitute PCM and ordinary track outputs. Surround speaker routing remains untested.
