# AO2Live

[简体中文](README.md) · English

<img src="docs/assets/ao2live-icon.png" alt="AO2Live app icon" width="88">

**Convert AAF, OMF, and FCPXML into editable Ableton Live Sets.**

AO2Live brings an edit timeline or an audio session into Live for scoring, sound design, or mixing. It rebuilds the audio tracks and individual clips in Arrangement View, preserving their placement and source trims. Open the generated `.als` to move, trim, and edit each clip.

New here? Start with the [plain-language user guide](USAGE.en.md) · [中文使用指南](USAGE.md).

![The AO2Live main window on macOS](docs/assets/ao2live-main-window.jpg)

## What it does

- **Builds portable Live Sets.** Audio and reference video are collected in `Samples/Imported` and travel with the `.als`.
- **Syncs picture.** Use supported picture from the source project or add a separate reference movie. AO2Live can align the movie by SMPTE timecode or a frame offset and place it on a dedicated track in Live.
- **Exports aligned WAV stems on request.** Each audio track becomes a WAV with the same start and length. You can export stems alongside the Live Set and choose original channels or split L/R separately for each output.
- **Runs offline.** Use the native macOS app or the command line. Both support batch conversion, locating linked media, and verifying outputs.

## Quick start on macOS

The current version is **0.3.0 Beta** for Apple Silicon and macOS 15 or later. Download the macOS ZIP, unzip it, and drag `AO2Live.app` into Applications. This beta is locally signed and has yet to be notarized by Apple. [GitHub Releases](https://github.com/gzproduction95-a11y/AO2Live/releases/tag/v0.3.0-beta) · [Build instructions](#build-a-local-arm64-cli-package) · [Development status](DEVELOPMENT_STATUS.en.md)

The app opens in English by default. Use **Language → 简体中文** in the macOS menu bar to switch to Simplified Chinese. The app remembers your choice. AO2Live can generate an `.als` on a Mac without Live installed. Use Ableton Live to open, play, and edit the Set.

1. Add or drop in your `.aaf`, `.omf`, `.fcpxml`, or `.fcpxmld` bundle. Add any folders holding separate originals to **Media Folder**. Click **Analyze** to inspect tracks, duration, starting timecode, and missing media. Choose a timeline if the FCPXML document contains several.
2. If you need a separate reference movie, add it for one project and choose timecode or a frame offset. Enter `0` only when its first frame lines up with the project start. For projects that cross midnight, auto-sync works when the project and movie overlap on a single date. If the app reports ambiguous dates, use **Frame Offset**.
3. Choose an output folder, check **Live Project**, and select **WAV Stems** if you also want WAVs. Both exports are on by default. Click **Convert**. **Audio Only** and **Live Template** are under **Advanced**.
4. Open `ProjectName_Ableton/ProjectName.als` and check the clips, media, and picture sync in Live. Copy the entire `ProjectName_Ableton` folder when moving or handing off the project.

## Export settings and compatibility

The WAV and Live channel settings both offer **Keep original** and **Split Stereo to Mono (L/R)**. The default keeps the original channels. Split WAVs end in `_L` and `_R`. The Live Set collects mono files with the same suffixes and creates separate hard-left and hard-right tracks, retaining clip placement and trims. [Channel settings tests](TEST_REPORT.en.md#separate-channel-settings-for-wav-and-live)

Reference movies are silent by default. To keep the movie’s original audio, enable **Keep Reference Audio**. The file retains its audio, and the video track in Live starts muted while the picture plays. Use the track activator in Live to hear the reference audio.

Recent reports record content checksums for stems, reference movies, and collected Live media. After moving a project, use **Verify Output** on the whole folder to check the media for completeness and matching content. Verifying an individual `.als` checks its structure and relative media paths. Older reports still support checks of structure and file properties.

- **Live Sets.** AAF and OMF test projects were opened and played in Live 12.4.16, including relocated copies. FCPXML-generated Sets have passed clip position and media checks. Playback and editing in Live are pending for those Sets. [Live test results](TEST_REPORT.en.md#opening-and-moving-a-live-set)
- **AAF and OMF 2.** Tested workflows cover embedded and linked audio. AAF samples include native DaVinci Resolve exports. OMF 2 samples include Audition, Pro Tools, Logic Pro, and Wabcut. WAV and AIFC can be read from separate OMF media files. When multiple mono tracks share one interleaved media file, channel selection follows the source channel numbers. [Compatibility and samples](COMPATIBILITY.en.md)
- **FCPXML.** Tested with DaVinci Resolve exports in versions 1.8, 1.9, and 1.10. AO2Live reads recognizable audio roles, clip positions, and source trims. Add a reference movie when you need picture. Native Final Cut Pro exports still need separate verification. [FCPXML qualification](docs/fcpxml-qualification.en.md)
- **Picture.** AO2Live reads embedded progressive DNxHD/DNxHR in AAF, embedded progressive JPEG and standard-range uncompressed 8-bit 4:2:2 CDCI in OMF 2, and external video linked by OMF 2 picture tracks. Use a rendered reference movie from the editor for interlaced containers, speed changes, or complex composites. [Picture tests](TEST_REPORT.en.md#embedded-and-linked-picture)

## Command line

The CLI is `sessionconvert`. It requires Python 3.9 or later, pyaaf2 1.7.1, and `ffmpeg` and `ffprobe` on your `PATH`. Installing dependencies may require an internet connection. Conversion runs locally.

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -e .
.venv/bin/sessionconvert inspect input.aaf --json
```

If you already have a virtual environment with pyaaf2, you can use `.venv/bin/python -m sessionconvert` from the project directory.

Use `inspect edit.fcpxmld` to read FCPXML timelines and media. If a bundle contains several timelines, choose one of the reported IDs with `--fcpx-project project-2`. To export both WAV and Live, run `convert edit.fcpxmld --export stems,als --output ./Converted`.

This example builds a Live Set with a reference movie whose first frame matches the start of the project.

```sh
.venv/bin/sessionconvert convert input.aaf --export als \
  --video reference.mov --video-offset 0 --output ./Converted
```

```sh
.venv/bin/sessionconvert validate input.omf --media-root ./Media
.venv/bin/sessionconvert relink input.aaf --media-root ./Media --relink-map relink.json
.venv/bin/sessionconvert convert input.aaf --export stems \
  --video reference.mov --video-offset 0 --video-format mov-h264 \
  --sample-rate 48000 --bit-depth 24 --output ./Converted
.venv/bin/sessionconvert convert input.omf --export stems \
  --stems-mode post-fader --audio-only --output ./Converted-OMF
.venv/bin/sessionconvert verify './Converted/Source_Name_Stems'
```

`--video-offset 0` explicitly places the first frame of the reference at the project start. Other integers are offsets in video frames. Compatible, reliable project and video timecodes can align automatically. Use `--video-timecode` to specify the label of the reference movie’s first frame. If the output origin would cut off media, the conversion reports an error. `--origin earliest` can include media that starts earlier. Use `--keep-video-audio` to retain the audio of a single aligned reference movie with the same duration. Its reference track starts muted in Live.

For H.264 encoding, AO2Live tries FFmpeg’s `libx264` first and uses macOS VideoToolbox when it is unavailable. Use `--h264-encoder videotoolbox` or `--h264-encoder libx264` to override that choice. The report records the actual encoder or a stream copy. ProRes Proxy uses FFmpeg’s `prores_ks`.

Stems use `pre-fader` by default. `--stems-mode post-fader` applies readable track volume, pan, and mute, including supported ramps and steps. Reports list missing mix parameters and the defaults applied. Use `--audio-only` to leave out picture, for example when the source video is missing.

`--stems-channels split-lr` splits stereo WAVs, including stereo created by post-fader panning of mono tracks. `--als-channels split-lr` splits stereo media inside the Live Set. Both default to `preserve` and can be set independently in one job.

The report flags any 16-bit or 24-bit WAV stem that exceeds the integer range. Choose `--bit-depth float32` to retain levels over full scale. AO2Live preserves the original gain.

Use `--export stems,als` to create both outputs. Each mode gets its own folder and report. The movie is processed once. Choose a fresh destination if the target folder already exists. AO2Live writes Live 12.4 structure by default. To use another local Live 12 Set as a template, pass `--als-template`. The template needs a device-free audio track with an Arrangement audio clip whose Warp and Loop are off.

Static clip gain and ordinary fades use Live controls. Compatible linear track-volume curves use editable Live Track Volume automation. Post-fader stems also apply the curves. Clip gain envelopes, track curves beyond the fader range, cropped fades, and overlapping fades are rendered into the affected clips at their source sample rates. The clips remain individually movable and trimmable. Dry media is also collected. The report lists the processed clips, source offsets, and effect parameters so you can return to the originals.

Mono track pan from AAF or OMF becomes editable Pan automation in Live, including ramps and steps. Post-fader WAV uses the source format’s left/right proportions. Live uses its own equal-power panning law, so levels can differ. [Pan tests](TEST_REPORT.en.md#track-pan-automation) · [Step changes](TEST_REPORT.en.md#volume-and-pan-steps) · [Ableton’s panning notes](https://www.ableton.com/en/live-manual/12/audio-fact-sheet/#panning)

Multichannel WAV stems follow the channel order in the AAF and preserve a known speaker layout. Live’s native audio files are mono or stereo. For wider material, AO2Live assigns clips to named per-channel mono tracks and records the mapping. Assign the physical speaker outputs in Live for surround playback. [Ableton audio formats](https://help.ableton.com/hc/en-us/articles/211427589-Supported-Audio-File-Formats)

For relinking, a reported `locator` can be a key in the JSON map. Relative paths in the map are resolved from the map file’s directory. Filename matches are checked against the source’s declared audio format and PCM sample count. When multiple candidates still match, specify the exact path. Final JSON goes to stdout and progress to stderr. `--progress-json` streams the stage and track progress as JSON lines. Exit codes are `0` for success, `2` for failure, `3` for partial success, and `130` for cancellation. Completed exports remain available after cancellation and appear in CLI `results` and in the app. Batch inputs are processed in order. For duplicate internal project names, later inputs use their filenames to generate distinct output directories.

### JSON jobs

Save this example as `job.json` and run `.venv/bin/sessionconvert --job job.json`. Relative paths in a job use the current directory.

```json
{
  "command": "convert",
  "inputs": ["input.aaf"],
  "options": {
    "export": "stems,als",
    "sample_rate": 48000,
    "output": "./Converted",
    "media_root": ["./Media"]
  }
}
```

### Build a local ARM64 CLI package

On Apple Silicon, use Python 3.12.16 and an ARM64 build of `ffmpeg` and `ffprobe`. The test report documents the FFmpeg 9.1 build. Build dependencies are pinned by version and SHA-256. [FFmpeg configuration](TEST_REPORT.en.md#videotoolbox-h264-on-apple-silicon)

```sh
python3.12 -m venv build/macos-build-venv
build/macos-build-venv/bin/python -m pip install --only-binary=:all: --require-hashes \
  -r packaging/macos/requirements.txt
/bin/sh packaging/macos/build-cli.sh build/macos-build-venv/bin/python /path/to/ffmpeg-9.1
```

The script prints the path to the local test package. Run `sessionconvert` from that directory and move the whole directory when relocating it. The package includes Python, FFmpeg, and FFprobe. See the development status for signing and licensing work associated with distribution. [Development status](DEVELOPMENT_STATUS.en.md)

Use the printed directory to build the SwiftUI app. The CLI script creates an adjacent `sessionconvert-engine.app` for this step. Xcode Command Line Tools compile the app and apply a local signature. The app bundles the Python engine, FFmpeg, and FFprobe in `Contents/Helpers`. Python dynamic libraries are in the engine app’s `Contents/Frameworks`. [Apple bundle layout](https://developer.apple.com/documentation/bundleresources/placing-content-in-a-bundle)

```sh
/bin/sh packaging/macos/build-app.sh /path/to/sessionconvert-engine
```

Use `packaging/macos/release-stage.py` to prepare local release materials. It checks components and hashes from the `.app` and collects the matching FFmpeg source and license text. Direct distribution with signing and notarization requires an Apple Developer ID Application certificate. [Build and release status](DEVELOPMENT_STATUS.en.md) · [Apple Developer ID certificates](https://developer.apple.com/help/account/certificates/create-developer-id-certificates/)

## Project documentation

| Document | English | 简体中文 |
| --- | --- | --- |
| User guide | [User guide](USAGE.en.md) | [使用指南](USAGE.md) |
| Architecture | [Architecture](ARCHITECTURE.en.md) | [架构](ARCHITECTURE.md) |
| Compatibility | [Compatibility](COMPATIBILITY.en.md) | [兼容性](COMPATIBILITY.md) |
| Development status | [Development status](DEVELOPMENT_STATUS.en.md) | [开发状态](DEVELOPMENT_STATUS.md) |
| Test report | [Test report](TEST_REPORT.en.md) | [测试报告](TEST_REPORT.md) |
| Third-party licenses | [Third-party notices](THIRD_PARTY_LICENSES.en.md) | [许可清单](THIRD_PARTY_LICENSES.md) |
| Changelog | [Changelog](CHANGELOG.en.md) | [变更记录](CHANGELOG.md) |

## Tests and license

Run `python -m unittest discover -v`. The tests generate AAF, OMF, and reference video fixtures and require FFmpeg and FFprobe on your `PATH`. GitHub Actions runs the Python suite. Local tests cover playback in Live and the macOS app. [Test report](TEST_REPORT.en.md)

AO2Live’s own code is licensed under **GNU GPL v3 (GPL-3.0-only)** and can be used commercially. When distributing binaries or modified versions, provide the corresponding source and retain the applicable license and copyright notices as required by GPL v3. Bundled third-party components have their own licenses. [GNU GPL v3 text](LICENSE) · [Third-party notices](THIRD_PARTY_LICENSES.en.md)
