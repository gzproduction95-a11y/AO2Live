# How to use AO2Live

[简体中文](USAGE.md) · English · [Project home](README.en.md)

## When would I use it?

Say you’ve cut a short film in DaVinci Resolve. The dialogue, ambience, and temp music are already in place. You want to score, design sounds, or mix in Ableton Live while keeping those edits where they are. Export an **AAF** from your editor and give it to AO2Live. If someone sent you an **OMF**, that works too.

When you open the resulting Live Set, the dialogue and ambience are still individual clips you can move and trim. If you need to work to picture, the Set can include a synchronized reference video track.

## Opening the app for the first time

This beta runs on Apple Silicon with macOS 15 or later. Download the ZIP, unzip it, and drag `AO2Live.app` into Applications. The app opens in English by default. To switch to Simplified Chinese, choose **Language → 简体中文** in the macOS menu bar. The app remembers your choice. [GitHub Releases](https://github.com/gzproduction95-a11y/AO2Live/releases/tag/v0.3.0-beta)

![AO2Live’s main window showing the project, reference, media folder, WAV Stems, and Live Project controls](docs/assets/ao2live-main-window.jpg)

## Start with the project and see what’s missing

1. **Drop the edit into Project.** You can use an `.aaf`, `.omf`, or `.fcpxml` file, or an `.fcpxmld` bundle. Keep the original media with any FCPXML handoff.
2. **Click Analyze.** Check the tracks and media. If it reports missing files, add the folder that holds the originals under **Media Folder** and analyze again. If everything was found, you can leave it empty.
3. **Add picture if you need it.** If AO2Live can read the picture in the AAF, it’ll use it. If you have a separate reference movie from the editor, add that `.mov` or `.mp4` under **Reference** and set its sync as described below.
4. **Choose an output folder, check Live Project, and click Convert.** If you only need the Live Set, you can turn off **WAV Stems**, which is checked by default. Keep both checked if you also need aligned WAVs.
5. **Open the `.als` in the `ProjectName_Ableton` folder.** Listen to a few clips and check a few picture cuts in Live. To hand off the Set or move it to another computer, copy the whole `ProjectName_Ableton` folder. The audio and reference video are inside `Samples/Imported`.

## What goes in Media Folder and Reference?

| What you have | Where it goes |
| --- | --- |
| `ShortFilm.aaf`, `ShortFilm.omf`, `ShortFilm.fcpxml`, or `ShortFilm.fcpxmld` | **Project** |
| A folder with the original dialogue, recordings, or video the AAF points to, such as `Audio Files` | **Media Folder**. Add more than one folder if the originals are in different places. |
| A complete `Reference.mov` exported by the picture editor | **Reference**. AO2Live will use this movie for picture. |

For example, if someone sends you `ShortFilm.aaf`, `Audio Files`, and `Reference.mov`, drop each one into the matching row above. If the audio is embedded in the AAF, you can leave **Media Folder** empty. If AO2Live can also read the picture from the AAF, you can leave **Reference** empty too.

## Hand off audio with FCPXML

Starting in 0.3.0 Beta, drop a `.fcpxml` file or the entire `.fcpxmld` bundle into **Project** and click **Analyze**. If the XML has several timelines, choose one under **Timeline**. Expand **Audio Tracks** to see names, channel counts, and clip counts. Add the folders containing the originals under **Media Folder** if they have moved.

- AO2Live groups audio by role and subrole where it can identify them. Otherwise, Analyze shows the groups inferred from the storylines. Resolve exports can omit roles or original track names, so check the groups before converting.
- Add a reference movie of the same cut if you need picture. Without it, the export is audio-only. WAV and Live exports each have their own stereo preservation or L/R split setting.
- Analyze flags ambiguous recordings in multi-stream media, retimed audio, and nested audio it cannot resolve. Ask the editor to export discrete audio or render the affected clips before exporting a new XML. If only an unsupported audio effect is affected, you can review it and approve a dry-audio export.

Actual Resolve exports in FCPXML 1.8, 1.9, and 1.10 have been tested. Native Final Cut Pro exports still need separate qualification. You can run AO2Live on a Mac without Final Cut Pro. [FCPXML qualification](docs/fcpxml-qualification.en.md)

## What if my AAF already has video?

**If AO2Live can read it, you’re good to go.** When the AAF contains embedded video in a supported format, AO2Live uses the picture from its edit timeline. An AAF can also point to video files stored elsewhere. Add their location under **Media Folder** to help AO2Live find them.

If you don’t have the original footage, or the analysis flags speed changes, complex effects, or picture that AO2Live can’t read, ask the editor to export a complete reference movie of that same cut. Drop it under **Reference** and AO2Live will use it. If you just need the sound, choose **Advanced → Audio Only**.

## How do I line up a separate reference movie?

- **The first frame of the movie is the start of the project.** Under **Video Sync**, choose **Frame Offset** and enter `0`.
- **The movie has the correct embedded timecode.** Choose **Embedded Timecode** so AO2Live can line it up with the project timecode.
- **The movie has a slate or starts somewhere else.** If you know the offset in frames, enter it. You can also enter a known timecode for the movie’s first frame. If you’re unsure, ask for a new reference export that starts at the project start.

## What should I check after conversion?

- **Need to deliver WAVs too?** Turn on **WAV Stems** for a separate `ProjectName_Stems` folder. The WAVs have the same start and length, so they line up when you drop them at the same point.
- **Want to hear the movie’s own audio?** Before converting, enable **Keep Reference Audio** under **Advanced**. The reference video track starts muted in Live. Unmute it to listen.
- **See Partial Success?** Open the report to see what happened. It can also be a reminder to open the generated Set in Live and check playback, media, and sync for this project.
- **Someone moved the whole project folder?** Run **Verify Output** to check the collected media, then open the `.als`.

See [Compatibility](COMPATIBILITY.en.md) for tested formats and versions and [Command line](README.en.md#command-line) for scripting.
