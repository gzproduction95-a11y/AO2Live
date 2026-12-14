# 兼容性与 Phase 0 调研

简体中文 · [English](COMPATIBILITY.en.md) · [项目首页](README.md)

## FCPXML · 0.3.0 Beta

已验证 DaVinci Resolve Studio 21.2.1.7 实际导出的 1.8、1.9 文件和 1.10 文件包。Final Cut Pro 原生样本仍待验证。 [支持范围与验收结果](docs/fcpxml-qualification.md)

## AAF 与 OMF 2

调研日期为 2026-12-12。本机为 Apple Silicon ARM64、macOS 15.7.7。Live 12.4.16 已验收测试工程独立打开、播放、搬移及浮动视频窗口跳转。实际移动和裁切剪辑及任务书目标版本 12.4.6 仍待复验。

## OmaAudio 源码和移植边界

调研锁定 `v0.2.0-beta.1`（`61d7aad6e2c4b057a73139b75dcdef774821fd83`）。GitHub Issues 搜索连接器对该库返回 0 条可见结果，浏览器可访问的仓库主页有 Issues 入口，单独页面未能读取。兼容性判断依据下列代码和上游发布记录。 [源码快照](https://github.com/28allday/omaaudio/tree/61d7aad6e2c4b057a73139b75dcdef774821fd83) · [GitHub Issues](https://github.com/28allday/omaaudio/issues)

| 范围 | 源码观察 |
| --- | --- |
| AAF 读取、提取和定位 | `Reader.locate`、`Reader.media` 经 pyaaf2 读取 SourceMob、Locator、Essence，流式导出内嵌 PCM 或容器音频。对外链原实现按候选顺序取首个存在的路径，另有文件名搜索。转换器接管定位与歧义处理。 [AAF 源码 L147–270](https://github.com/28allday/omaaudio/blob/61d7aad6e2c4b057a73139b75dcdef774821fd83/tools/aaf_import.py#L147-L270) |
| AAF 时间线与视频 | `Reader.walk` 沿 SourceClip 和 Sequence 还原间隔、裁切及淡化，支持一部分增益和包络。对变速明确拒绝。视频解析支持源引用和片段序列，对内嵌视频和部分视频效果有缺口。上游导入描述在出口按项目采样率舍入，视频片段还转浮点秒，本原型保留解析阶段的精确有理数。 [时间线 L299–477](https://github.com/28allday/omaaudio/blob/61d7aad6e2c4b057a73139b75dcdef774821fd83/tools/aaf_import.py#L299-L477) · [视频及导入结果 L479–661](https://github.com/28allday/omaaudio/blob/61d7aad6e2c4b057a73139b75dcdef774821fd83/tools/aaf_import.py#L479-L661) |
| OMF 读取、提取和时间线 | 自有 Python Bento 目录读取器加 OMF 对象层，支持 OMF 2.x 的 WAV/AIFC 音频路径、内嵌提取、序列、部分线性淡化和固定增益。代码明确拒绝 OMF 1.0、原生 StereoSound 轨和若干效果。上游发布说明提到时间码，实际返回字段 `time_reference` 恒为 `None`。原型补充了组合轨直接 TCCP 的时间码读取。发布记录明确说明未用真实 OMF 导出做过测试。 [Bento 和对象层 L65–355](https://github.com/28allday/omaaudio/blob/61d7aad6e2c4b057a73139b75dcdef774821fd83/tools/omf_import.py#L65-L355) · [素材层 L389–558](https://github.com/28allday/omaaudio/blob/61d7aad6e2c4b057a73139b75dcdef774821fd83/tools/omf_import.py#L389-L558) · [时间线 L574–785](https://github.com/28allday/omaaudio/blob/61d7aad6e2c4b057a73139b75dcdef774821fd83/tools/omf_import.py#L574-L785) · [发布说明](https://github.com/28allday/omaaudio/blob/61d7aad6e2c4b057a73139b75dcdef774821fd83/docs/release-0.2.0-beta.1.md#L77-L109) |
| 视频合成 | `src/aafimport.cpp` 由 Qt 启动 FFmpeg、按片段生成参考片再拼接，属于原编辑器的安装流程。原型自己调用 FFmpeg 并保留同一时间原点。 [视频合成源码](https://github.com/28allday/omaaudio/blob/61d7aad6e2c4b057a73139b75dcdef774821fd83/src/aafimport.cpp#L105-L217) |
| 轨道、剪辑、分轨和 CLI | 编辑器内部剪辑、轨道和渲染数据位于 `engine/src/session`。`agentcli.cpp` 和 `backend.cpp` 把分轨委托给编辑器后端。整个编辑器迁移会引入 Qt、PipeWire、Wayland、Vulkan、LV2 等依赖。本机可直接运行独立 Python 读取器和 ARM64 FFmpeg，避免移植编辑器运行时。 [Clip 模型](https://github.com/28allday/omaaudio/blob/61d7aad6e2c4b057a73139b75dcdef774821fd83/engine/src/session/clip.h#L72) · [Track 模型](https://github.com/28allday/omaaudio/blob/61d7aad6e2c4b057a73139b75dcdef774821fd83/engine/src/session/track.h#L168) · [CLI 分轨入口](https://github.com/28allday/omaaudio/blob/61d7aad6e2c4b057a73139b75dcdef774821fd83/src/agentcli.cpp#L437-L469) · [导出后端](https://github.com/28allday/omaaudio/blob/61d7aad6e2c4b057a73139b75dcdef774821fd83/src/backend.cpp#L5438) · [构建依赖](https://github.com/28allday/omaaudio/blob/61d7aad6e2c4b057a73139b75dcdef774821fd83/pkgbuild/PKGBUILD#L8-L28) |

## 真实夹具与初步结果

| 范围 | 样本和证据 |
| --- | --- |
| Media Composer 23.12 画面 AAF | 原生 AAF 的 4 个常速镜头可重连，位置和源裁切均可读取。37 个 Motion Control 变速镜头需使用渲染后的参考片。使用同次导出的完整参考片时，画面直拷 3,197 帧并与两条对齐的 WAV 和 ALS 一同通过校验。 [OpenTimelineIO 测试工程](https://github.com/jminor/otio-time-warp-test-suite) · [实测](TEST_REPORT.md#media-composer-2312-画面-aaf) |
| AAF、OMF 2 画面 | 合成 AAF 的逐行 DNxHR-LB 和 DNxHD、合成 OMF 2 的外链 MOV、Avid OMF Toolkit 独立写入的逐行 JPEG 和标准视频电平 8 位未压缩 4:2:2 CDCI 均完成双导出。隔行封装、其他 OMF 封装画面和复杂效果需使用编辑软件渲染的参考片。原生编辑软件导出的内嵌 AAF 和含画面 OMF 仍待验收。 [实测](TEST_REPORT.md#内嵌与外链画面回归) |
| AAF / OMF 2 整轨音量 | 合成样本验证了线性整轨曲线和剪辑增益可同时存在。Post-Fader 应用整轨曲线，Live 支持推子范围内的可编辑曲线。其余超出范围的曲线保留听感和干声。非线性自动化仍待支持。 [实测](TEST_REPORT.md#轨道音量自动化) |
| Premiere 与 Media Composer AAF 静态混音 | 按 AS-01 Mono Audio Pan 读取可确认的单声道整轨静态声像。原生 Premiere 和 Avid AAF 的静态声像已验证。Avid 明确存储的轨道静音已通过 WAV 与 Live 检查，Solo 会给出提示。 [AS-01 声像约定](https://static.amwa.tv/as-01-aaf-edit-protocol-spec.pdf#page=48) · [实测](TEST_REPORT.md#premiere-与-media-composer-aaf-声像静音) |
| AAF / OMF 2 整轨声像 | 支持单声道整轨渐变、瞬时跳变和边界插值。Media Composer 原生样本的渐变已在 WAV 与 Live 回读验证，音频素材使用替代 PCM。Avid OMF Toolkit 独立写入样本的跳变也已验证。其他插值方式仍有诊断。 [渐变实测](TEST_REPORT.md#整轨声像自动化) · [跳变实测](TEST_REPORT.md#音量与声像跳变) |
| Pro Tools 和 Logic Pro OMF 2 | PRONOM 研究归档的 `ProTools9-Sample02.omf` 的生产者标识为 Digidesign DigiTranslator 1.0，`LogicPro-omfv2.OMF` 标识为 Logic Pro 8.0.0 1437。两份均含内嵌 AIFC，分轨逐采样匹配，独立剪辑和搬移后的素材引用通过离线核对。样本分别覆盖小端和大端。 [样本来源](https://github.com/thorsted/PRONOM_Research/tree/8b3e3e4e23910e869193b767515eef0afce2055b/Submissions/Open%20Media%20Framework%20Interchange/Samples) · [实测](TEST_REPORT.md#pro-tools-和-logic-pro-原生-omf) |
| Premiere Pro AAF | 公开 `PR_WAV_Internal.aaf`、`PR_AIFF_Internal.aaf`、`PR_WAV_External_sub_sub_directory_UTF8.aaf` 可解析并解析出素材。 `PR_Fades.aaf` 非标准溶解和 `PR_Clip_length_beyond_EOF.aaf` 越界引用明确拒绝。 [LibAAF 测试目录](https://github.com/agfline/LibAAF/tree/7925dff4026be06b4edfacdfe458887c2d6503ca/test/aaf) |
| Pro Tools AAF | 公开 `PT_PCM_Internal.aaf`、两个同目录及子目录 WAV 工程和 `PT_UTF8_EssencePath.aaf` 可解析并定位素材。立体声、5.1、7.1 组合轨用替代 PCM 核对了多文件声道顺序。部分淡化和外链变体仍需补齐原媒体。 [LibAAF 测试目录](https://github.com/agfline/LibAAF/tree/7925dff4026be06b4edfacdfe458887c2d6503ca/test/aaf) |
| Media Composer AAF | 公开夹具覆盖 23.976、25、29.97 DF/NDF、50、59.94 DF/NDF 等时间码以及 Audio Warp、静音、声像、淡化。这批普通时间码样本能解析工程信息，多数缺少对应原媒体。 [LibAAF 测试目录](https://github.com/agfline/LibAAF/tree/7925dff4026be06b4edfacdfe458887c2d6503ca/test/aaf) |
| DaVinci Resolve AAF | 立体声、5.1 和 7.1 的公开 AAF 使用已知采样位置的替代 PCM 通过通道顺序、裁切和独立剪辑测试。原始外链录音未随这些夹具提供。其他定位、音量和 MP3 外链变体的原媒体仍待补齐。 [LibAAF 测试目录](https://github.com/agfline/LibAAF/tree/7925dff4026be06b4edfacdfe458887c2d6503ca/test/aaf) |
| DaVinci Resolve 21.2.1 原生导出 | 通过 Resolve MCP 编辑并导出真实 AAF，使用原配单双声道 WAV 和外链 MOV。原生参考片的 01:00:00:00 时码通过自动同步。已确认某种原生淡出到静音比 Resolve 自身渲染晚一帧开始，仅在 21.2.1 可识别的写法上补回。0 dB 音频交叉淡化按导出的长度还原。 [双导出和原生渲染对照](TEST_REPORT.md#davinci-resolve-原生导出) |
| AAF 源素材时码 | Resolve 原生 AAF 的工程、相机 MOV 和录音 BWF 具有不同起点，三组时码均在分析和转换报告中保留。支持沿直接源引用读取连续时码。找不到明确主时间码、来源有冲突或结构不适用时保留为未知。源时码与源裁切偏移分别保存。 [实测](TEST_REPORT.md#davinci-resolve-原生导出) |
| OMF 源素材时码 | 从 OMF 2 文件媒体追到原始磁带时间码，读取媒体开始处所对应的时码段。Avid OMF Toolkit 独立制作带断点的样本，数值与其读回一致。时间码空白段、冲突或无法定位时显示未知。 [实测](TEST_REPORT.md#omf-源素材时码) |
| 外链音频重连 | Resolve 原生 AAF 用于验证同名不同 PCM 长度的素材拒绝和选择，以及相同格式和长度的候选仍需明确路径。Audition 原生 OMF 外链普通 WAV 通过回归。独立 OMF 容器按媒体 ID 绑定。 |
| 其他公开 AAF | AMWA 提供历史互通样本索引，包括 Avid NewsCutter、Xpress DV、Symphony 及 Quantel。pyaaf2 仓库有 CFB 结构和重定时测试文件。 [AMWA 下载索引](https://aafassociation.org/download/index.html) · [pyaaf2 夹具](https://github.com/markreidvfx/pyaaf2/tree/08dcc3dfe823ea5781db1cb657d9c2606557fcdc/tests/test_files) |
| Adobe Audition OMF 2 | 本机 Audition 23.5 从两轨三剪辑测试会话导出内嵌 AIFF 和外链 WAV，两种导出都由 Adobe 拆为四条单声道轨和六个剪辑。转换器已验证两个实际文件的源裁切、时间线位置、左右声道和逐采样结果。Audition 的嵌套剪辑增益和固定声像已读取，单轨内声像随剪辑或时间变化的文件会报告具体问题。 [Audition 导出 OMF](https://helpx.adobe.com/audition/desktop/saving-and-exporting/saving-exporting-files1.html#export_sessions_to_omf_or_final_cut_pro_interchange_format) · [实测](TEST_REPORT.md#adobe-audition-235-原生-omf) |
| OMF 2 独立生成对照 | Wabcut 的公开 `audiopost.omf`（SHA-256 `31be37ac198ed89eeb6a9b8b4473fc37cf4ba76db1921e596abcaac8877f163c`）实查为 2.0 大端。四条物理单声道轨的顶层效果 MonoAudioPan 声明 StereoSound 输出，其中两条还含可变 MonoAudioGain 和转场。0.2.0 开发版可读取该封装，并逐采样验证了四轨 Pre-Fader 与 Post-Fader。原生交错立体声轨、轨道自动化及非线性转场仍有明确诊断。FilmCraft 的独立写入路径也支持内嵌及外链 AIFF，可另作对照。 [Wabcut 夹具](https://github.com/sorsama/wabcut/blob/main/tests/interchange/fixtures/export/audiopost.omf) · [Wabcut 写入说明](https://github.com/sorsama/wabcut/blob/main/docs/interchange.md) · [FilmCraft 互操作测试](https://git.tfserver.net/thibault/filmcraft/src/commit/b74202696d7c4874d027a0ae56891ae093f9c7b5/crates/interchange/README.md) |
| OMF 2 共享交错音频 | Avid OMF Toolkit 独立写出一份立体声 WAV 媒体，两个文件轨用独立的物理声道号引用。右声道排在左声道之前，且两轨源裁切不同。转换器在 WAV 和 Live 工程中保留了顺序、信号和裁切。独立逻辑 `StereoSound` 轨及其他布局仍需真实样本。 [实测](TEST_REPORT.md#omf-2-共享交错音频) |
| OMF 2 外链音频 | Avid OMF Toolkit 写出一个工程和四个外链文件，覆盖封装 OMF 的 WAV 和 AIFC 以及普通 WAV 和 AIFC。四轨分轨和 ALS 源裁切均逐采样匹配。交换两个 OMF 素材文件会触发媒体 ID 诊断。 [实测](TEST_REPORT.md#omf-2-外链音频容器) |

对 LibAAF `7925dff4026be06b4edfacdfe458887c2d6503ca` 的 65 个 AAF 执行过一次 `load_timeline` 只读扫描。解析并定位素材 7 个，读出结构并报告未定位素材 51 个，拒绝 7 个。拒绝的文件含空工程、只含标记的工程、非标准转场、变速与源范围越界。此扫描仅覆盖解析、提取与定位，WAV 和 ALS 的输出验证见 [TEST_REPORT.md](TEST_REPORT.md)。

Audition 文件用同一作用域的前一插槽引用原音频，并在增益节点中重复记录干声引用和带声像的输入。读取器先确认生产软件、对象类型、引用位置和长度都匹配，再执行一次音频读取。内嵌 AIFF 用实际媒体对象和源 Mob ID 匹配。该具体导出把内嵌数据的 `IsOMFI` 标志设成了 0。 [OMF Scope Reference 规范](https://www.cubase.it/wp/wp-content/uploads/2014/12/omfspec21.pdf#page=202) · [媒体描述符规范](https://www.cubase.it/wp/wp-content/uploads/2014/12/omfspec21.pdf#page=179)

## Ableton Live 文件结构

`.als` 是 gzip 压缩的 XML。本机安装包的默认空白模板 XML 标记为 Live 12.1d1。原生 `Driver Error Compensation.als` 和 Live 12 演示工程标记为 12.4d1，其 Arrangement AudioClip 位于 `AudioTrack/DeviceChain/MainSequencer/Sample/ArrangerAutomation/Events`。原型的音频 XML 以本机工厂工程为依据。当前 Live 12.4.16 的浏览器已读出生成 ALS 内的两条音轨及一条视频轨。 [Live 12 项目与文件管理手册](https://www.ableton.com/en/live-manual/12/managing-files-and-sets/)

DawVert 的输出器提供 Live 11 结构对照。dawproject_to_als 记录了 Live 12 音频剪辑、素材 FileRef 和打包方法。视频结构取自用户在 Live 12.4.16 中导出的原生 `Reference_Video.alc`，其中 `AudioClip/SampleRef/FileRef` 直接引用项目内 MOV 文件。Live 手册记录了 Arrangement 视频和独立 Video Window 的使用方式。 [DawVert 写入器](https://github.com/DawVert/DawVert/blob/main/plugins/output/ableton.py) · [dawproject_to_als 写入器](https://github.com/blablack/dawproject_to_als/blob/main/dawproject_to_als.py) · [Ableton Live 12 视频手册](https://www.ableton.com/en/live-manual/12/working-with-video/)

生成工程最初在 Live 12.4.16 通过合并测试观察独立音频剪辑及时间点切换，之后完成了单独打开与实机迁移。

当前默认工程骨架由 `als_template.py` 生成。已在 Live 12.4.16 独立打开原址和搬移副本。搬移后的测试工程保留 16 个音频剪辑和 1 个参考视频剪辑，Live 主轨原生渲染的音频和逐帧画面通过对照。浮动视频窗口在七次乱序跳转中最多偏差一个源帧，连续播放时画面更新。 [测试记录](TEST_REPORT.md#live-独立打开及搬移验收)

Live 的原生淡化控件限制两端淡化相互重叠。另有公开实测记录未 Warp 的音频剪辑可能不播放写入的 Clip Gain 包络。当前转换保持 Warp 关闭，按原采样率渲染线性剪辑包络、部分淡化和重叠淡化，并保留未处理媒体及源参数。复杂曲线和原生可编辑轨道自动化仍待验证。 [Ableton 淡化手册](https://www.ableton.com/en/live-manual/12/arrangement-view/#68-audio-clip-fades-and-crossfades) · [LYNX-SHARE 音量包络实测记录](https://github.com/Ka1-S/LYNX-SHARE/blob/main/docs/analise/ALS_FORMAT.md)
