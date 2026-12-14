# AO2Live 0.3.0 Beta · FCPXML qualification

[简体中文](fcpxml-qualification.md) · English

AO2Live imports `.fcpxml` files and `.fcpxmld` bundles, lets you choose a timeline in a multi-project document, and locates original media. You can export aligned WAV stems, an editable Ableton Live Set, or both. Each output has its own channel setting. Add a separate reference movie when you need picture.

| Check | Result |
| --- | --- |
| Resolve exports | Tested actual FCPXML 1.8, 1.9, and 1.10 exports from DaVinci Resolve Studio 21.2.1.7 at 25, 23.976, 29.97 NDF, and 29.97 DF. The 1.10 export used a bundle. |
| Audio and picture alignment | Compared the 25 fps project with a 99-frame Resolve reference render and a linked AAF from the same timeline. WAV impulses, clip placement, source trims, and reference cuts matched the expected positions. The AAF describes the mono signal as dual mono, and the FCPXML describes it as mono. |
| Channels | All four combinations of WAV and ALS channel settings passed for each Resolve XML version. Synthetic tests also verified selecting the second audio stream with a 480-sample delay, preserving L/R order, and retaining clip names. |
| Long timeline | A Resolve-exported 29.97 DF project ran about 16 minutes and 44 seconds. The WAV contained 48,176,128 mono samples. All six markers at the beginning, middle, and end matched at the sample level. ALS clip placement and source trims passed offline checks. |
| Ambiguous recordings | One Resolve test export described two distinct recordings as the same channel of one file. AO2Live reported the ambiguity and blocked conversion. It also blocked conflicting relinks that would have combined streams from different files. |
| Relocation | A real Resolve bundle was converted with the packaged ARM64 engine. Content verification passed after moving the WAV and ALS output folders, including their reference videos. |
| Regression and packaging | All 117 Python tests passed with the bundled FFmpeg 9.1 on the ARM64 test Mac. The extracted application and its nested engine passed signature verification. The packaged engine reported version 0.3.0b1. |
| App workflow | Tested bundle input, timeline selection, reference video, independent channel settings, and output verification with the native conversion model and extracted engine. The app launched and its file chooser showed the Resolve bundle. UI automation timed out while confirming the selection. |

### Compatibility still to verify

- **Final Cut Pro native exports.** End-to-end verification requires an original Final Cut export and its source media. AO2Live can run without Final Cut Pro installed.
- **Live playback and editing.** FCPXML-generated Sets passed offline clip placement, source trim, and collected-media checks. Opening, playing, and editing those Sets in Live are still pending.

Audio retiming and nested audio that the importer cannot resolve block conversion. If only unsupported audio effects are affected, the app can export dry audio after review. See the [user guide](../USAGE.en.md).
