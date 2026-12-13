# SessionConvert

离线转换 AAF 和 OMF，输出齐头 WAV 分轨、参考视频与可编辑的 Ableton Live 工程。提供命令行和 macOS 原生界面，当前为 0.2.0 开发版。应用已在 Apple Silicon 和 macOS 15.7.7 上验证。 [项目架构](ARCHITECTURE.md) · [验收记录](TEST_REPORT.md)

- 分轨模式输出等长 WAV，可按明确的帧偏移或 SMPTE 时间码合成同起点参考视频。
- Ableton 模式生成独立 Arrangement 音频剪辑和从 1.1.1 开始的参考视频轨，素材收集到 `Samples/Imported`。本机 Live 12.4.16 已独立打开并播放原址及搬移后的测试工程，原生渲染的音画通过对照。逐项目的输出报告保留 `Partial Success`，提示仍需在 Live 核验当前工程的实际播放。
- OMF 2 已验证 Audition 23.5 的内嵌 AIFF、外链 WAV，以及 Pro Tools、Logic Pro 和 Wabcut 的音频工程。支持独立 OMF 素材文件中的 WAV 和 AIFC。多个单声道轨共用一份交错音频时，按源文件的声道编号选取。专业工作流覆盖见 [兼容性表](COMPATIBILITY.md)。
- 能直接使用 AAF 内嵌的逐行 DNxHD/DNxHR、OMF 2 内嵌的逐行 JPEG 和符合标准视频电平的 8 位未压缩 4:2:2 CDCI，以及 OMF 2 Picture 轨关联的独立视频。遇到隔行封装、变速或复杂合成时，可指定剪辑软件输出的参考片。 [画面测试](TEST_REPORT.md#内嵌与外链画面回归)

## 安装与使用 macOS 应用

在 Apple Silicon Mac 的 macOS 15 或更新版本上，解开安装 ZIP，将 `SessionConvert.app` 拖到「应用程序」，然后打开。应用安装包单独交付，也可以按仓库中的说明从源码构建。 [构建说明](#构建本地-arm64-命令行包) · [声道选项验收](TEST_REPORT.md#wav-与-live-独立声道选项)

1. 在 `SessionConvert.app` 添加或拖入 AAF、OMF，按需添加素材目录。点击「分析工程」查看轨道、媒体、时长、帧率、起始时间码及缺失素材。
2. 可为单份工程添加参考视频，选择内嵌时间码、已知帧偏移或手动时间码同步。跨午夜时，如工程与参考片只在一个日期重叠，转换器会按该日期对齐。如提示日期不明确，改用「帧偏移」。帧偏移 `0` 表示把参考视频第一帧对齐工程起点。
3. 选择输出目录和所需导出模式。两种模式默认同时启用。点击「开始转换」，完成后可分别打开目录、打开报告或校验输出。纯音频及 Live 模板选项在「高级设置」。

「WAV 分轨声道」和「Live 工程声道」可以分别设为「保留原声道」或「拆为左右单声道（L/R）」。默认保留。拆分时，WAV 的两个单声道文件分别以 `_L` 和 `_R` 结尾。Live 工程会收集相同后缀的单声道素材，创建左右两条独立音轨，保留每个剪辑的时间位置和裁切。两条轨分别设为硬左和硬右。

Finder 中的 `工程名_Ableton` 是完整工程文件夹。双击里面的 `工程名.als` 打开 Live 工程。需要移动时，请带走整个文件夹，音频和参考视频都在里面的 `Samples/Imported`。

参考片默认去掉原声。需要保留时，可启用「保留参考视频音频」。参考文件会保留原声，Ableton 工程中的参考视频轨默认静音，画面照常显示。需要试听原声时，在 Live 里打开参考视频轨的轨道激活开关。

新版转换报告会记录分轨、参考视频以及 Ableton 工程收集素材的内容校验值。工程搬移后，可选择整个输出文件夹做「校验输出」，检查素材是否完整且内容一致。直接校验单个 ALS 会检查工程结构和相对媒体路径。旧报告仍可做结构和文件属性校验。

当前 `.app` 是 Apple Silicon 本地签名测试版，自带转换运行时，界面按系统语言提供简体中文和英文。应用可在未安装 Live 的 Mac 上生成 ALS。用于编辑或播放生成工程时，需要 Ableton Live。 [阶段验收](DEVELOPMENT_STATUS.md)

## 命令行

需要 Python 3.9 或更新版本、pyaaf2 1.7.1，以及 PATH 中的 `ffmpeg` 和 `ffprobe`。安装依赖时可联网，转换过程本地执行。

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -e .
.venv/bin/sessionconvert inspect input.aaf --json
```

已有 venv 和 pyaaf2 时，可以从项目目录用 `.venv/bin/python -m sessionconvert` 代替安装命令。

```sh
.venv/bin/sessionconvert validate input.omf --media-root ./Media
.venv/bin/sessionconvert relink input.aaf --media-root ./Media --relink-map relink.json
.venv/bin/sessionconvert convert input.aaf --export stems \
  --video reference.mov --video-offset 0 --video-format mov-h264 \
  --sample-rate 48000 --bit-depth 24 --output ./Converted
.venv/bin/sessionconvert convert input.aaf --export als --tempo 127 \
  --video reference.mov --video-offset 0 --output ./Converted
.venv/bin/sessionconvert convert input.omf --stems-mode post-fader --audio-only --output ./Converted
.venv/bin/sessionconvert verify './Converted/Source_Name_Stems'
.venv/bin/python -m unittest discover -v
```

`--video-offset 0` 表示主动确认视频第一帧对齐工程起点。其他整数表示相对工程起点的帧数。可靠的同率项目和视频时间码可自动定位，也可用 `--video-timecode` 提供参考视频首帧标签。会切掉已有素材的输出原点会报错，可用 `--origin earliest` 保留前置素材。单一、齐头、等长的参考片可用 `--keep-video-audio` 保留原声。对应的 Ableton 参考视频轨默认静音。

需要重编码为 H.264 时，自动优先用 FFmpeg 的 `libx264`，缺少它时使用 macOS VideoToolbox。`--h264-encoder videotoolbox` 或 `--h264-encoder libx264` 可以指定编码器。转换报告会记录实际使用的编码器或直拷。ProRes Proxy 使用 FFmpeg 的 `prores_ks`。

分轨默认采用 `pre-fader`。使用 `--stems-mode post-fader` 可写入能读取的轨道音量、声像和静音，包括渐变和瞬时跳变。工程缺失的混音参数及默认处理会列在报告里。源视频缺失时，可以用 `--audio-only` 明确只导出音频。

`--stems-channels split-lr` 拆开输出中的立体声 WAV，包括 Post-Fader 把单声道声像写成立体声的情况。`--als-channels split-lr` 拆开 Live 工程里的立体声素材。两项默认均为 `preserve`，可以在同一任务中分别指定。

16-bit 或 24-bit WAV 的信号超出整数范围时，转换报告会指出对应分轨。需要保留超过满幅的电平时，可选择 `32-bit float`（命令行 `--bit-depth float32`）。转换器保留原增益。

可同时选择两种模式，使用 `--export stems,als`。每种模式使用独立子目录和报告，参考视频只处理一次。目标目录已存在时需选新目录。转换器默认按 Live 12.4 文件结构生成工程，可用 `--als-template` 指定另一个本地 Live 12 Set。自选模板要求普通音轨、无设备、有一段关闭 Warp 和 Loop 的 Arrangement 音频剪辑。

Ableton 工程的静态 Clip Gain 和普通淡化使用 Live 控件。兼容的整轨线性音量写成可编辑的 Live Track Volume。Post-Fader 分轨也会应用整轨曲线。剪辑增益包络、超出推子范围的整轨曲线、被裁切的淡化和重叠剪辑的淡化按原采样率写进相关片段。剪辑仍可分别移动和裁短。干声也会收集进工程，报告列出处理过的剪辑、源偏移和效果参数，方便回到原素材重新编辑。

AAF / OMF 的单声道整轨声像写成 Live 的可编辑 Pan 自动化，支持渐变和瞬时跳变。Post-Fader WAV 用源格式的左右分配比例，Live 用自身的等功率声像，响度可能不同。 [声像验收](TEST_REPORT.md#整轨声像自动化) · [跳变验收](TEST_REPORT.md#音量与声像跳变) · [Live 声像说明](https://www.ableton.com/en/live-manual/12/audio-fact-sheet/#panning)

多声道 AAF 的 WAV 分轨按工程中的声道顺序写入同一个文件。能够确认的扬声器布局会随 WAV 保留。Live 原生音频素材支持单声道和立体声，因此 ALS 会把超过两个声道的剪辑分配到逐声道命名的单声道轨，并在报告中记录对应关系。环绕播出时需要在 Live 中指定实际扬声器输出。 [Ableton 音频格式说明](https://help.ableton.com/hc/en-us/articles/211427589-Supported-Audio-File-Formats)

重连时，`relink` 报告的 `locator` 可以作为 JSON 对象的键，相对值以该映射文件所在目录为准。按名称查找音频时，会核对来源已声明的格式和 PCM 采样数。若仍有多个候选，需要指定精确路径。命令输出 JSON 到 stdout，转换进度写 stderr。使用 `--progress-json` 可逐行读取阶段及已处理的轨道数。退出码 `0` 表示成功，`2` 表示失败，`3` 表示部分成功，`130` 表示取消。取消后已完成的导出仍可使用，CLI 会把这些结果放进 `results`，界面也会保留结果。批量输入依次处理。同批多个工程的内部名称相同时，后续工程使用输入文件名生成独立目录。

### JSON 作业

把以下内容保存成 `job.json`，执行 `.venv/bin/sessionconvert --job job.json`。作业中的相对路径以当前工作目录为准。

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

### 构建本地 ARM64 命令行包

在 Apple Silicon Mac 上用 Python 3.12.16 和已构建的 ARM64 `ffmpeg`、`ffprobe` 执行下列命令。可按测试报告编译 FFmpeg 9.1。依赖轮包的版本和 SHA-256 已锁定。 [FFmpeg 构建配置](TEST_REPORT.md#apple-silicon-上的-videotoolbox-h264)

```sh
python3.12 -m venv build/macos-build-venv
build/macos-build-venv/bin/python -m pip install --only-binary=:all: --require-hashes \
  -r packaging/macos/requirements.txt
/bin/sh packaging/macos/build-cli.sh build/macos-build-venv/bin/python /path/to/ffmpeg-9.1
```

脚本生成本地测试包并打印目录。从该目录运行 `sessionconvert`，可以把整个目录一起搬移。运行时使用包里的 Python、FFmpeg 和 FFprobe。该命令行构建用于本机验收，正式发布所需的许可核查和签名另列于开发状态。 [开发状态](DEVELOPMENT_STATUS.md)

使用上面打印的目录构建原生应用。`build-cli.sh` 同时生成相邻的 `sessionconvert-engine.app`，供应用打包使用。Xcode 命令行工具会编译 SwiftUI 界面并生成本地签名的 `.app`。应用将 Python 引擎、FFmpeg 和 FFprobe 放在 `Contents/Helpers`，Python 动态库位于引擎应用的 `Contents/Frameworks`。 [Apple 应用包布局](https://developer.apple.com/documentation/bundleresources/placing-content-in-a-bundle)

```sh
/bin/sh packaging/macos/build-app.sh /path/to/sessionconvert-engine
```

本地发行材料可用 `packaging/macos/release-stage.py` 生成。脚本按当前 `.app` 核对组件和哈希，收集与 FFmpeg 二进制匹配的源码及许可文本。正式直签和公证需要 Apple Developer ID Application。 [构建与发行状态](DEVELOPMENT_STATUS.md) · [Apple Developer ID 证书说明](https://developer.apple.com/help/account/certificates/create-developer-id-certificates/)

[架构](ARCHITECTURE.md) · [开发状态](DEVELOPMENT_STATUS.md) · [第三方许可证](THIRD_PARTY_LICENSES.md) · [变更记录](CHANGELOG.md)

## 测试与许可

执行 `python -m unittest discover -v` 运行回归测试。测试生成 AAF、OMF 和参考视频样本，需在 PATH 上提供 FFmpeg 和 FFprobe。仓库配置了 GitHub Actions 运行 Python 回归。Live 播放及 macOS 应用另有本机验收记录。 [验收记录](TEST_REPORT.md)

SessionConvert 自有代码采用 **GNU GPL v3（GPL-3.0-only）**。可以商用。分发二进制或修改版时，按 GPL v3 提供对应源码并保留适用的许可和版权声明。随仓库和应用提供的第三方组件适用各自的许可。 [GPL v3 全文](LICENSE) · [第三方许可证](THIRD_PARTY_LICENSES.md)
