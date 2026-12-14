# FCPXML 导入调研

AO2Live 可以把 FCPXML 接成第三种输入，直接沿用现有的 WAV 分轨和 Ableton Live 工程导出。已有开源实现可以借用，但本轮查过的候选里，没有一个能直接交付我们需要的音频角色、源裁切、声道和采样级时间精度。推荐在 Python 引擎增加一个小型读取器，重点参考 OpenFCPXMLKit 的时间线展开逻辑，以及现成 Python 解析器的基础读取和测试案例。

## 输入格式与规范

- **两种文件形态。** 单文件 `.fcpxml` 可以直接读。Final Cut Pro 以 1.10 及以后版本导出时使用 `.fcpxmld` 文件包，入口是根目录的 `Info.fcpxml`。素材可能仍在库包或其他卷上。导入时解析项目和素材引用，沿用现有素材目录与重连报告。带多个项目的包应让用户明确选时间线。 [苹果导出指南](https://support.apple.com/en-us/guide/final-cut-pro/verdbd66ae/mac) · [文件包规范](https://developer.apple.com/documentation/professional-video-applications/fcpxml-bundle-reference)
- **素材定位。** 旧版 `asset@src` 和新版 `media-rep@src` 都要识别。多表示版本优先选原创媒体（`original-media`）；如果原片缺失，报告并提示重连。把素材文件路径、同一个媒体容器内的音频流，以及流内声道分开识别。 [苹果 asset 规范](https://developer.apple.com/documentation/professional-video-applications/asset)
- **音频编辑。** FCPXML 的主故事线、附着剪辑和次要故事线构成树。时间线位置、媒体源起点和剪辑裁切是独立的时间坐标。音频轨按 Role／Subrole（例如对白、音乐、音效）组织，比直接按 `lane` 编号分轨更贴近声音交接。音视频同源素材、独立录音和禁用声道需要区分。 [苹果时间属性](https://developer.apple.com/documentation/professional-video-applications/timing-attributes) · [苹果 DTD](https://developer.apple.com/documentation/professional-video-applications/document-type-definition) · [X2Pro5 角色映射](https://x2pro.net/configuration/)
- **时间精度。** XML 时间是有理数秒。使用 `Fraction` 一直保存到输出边界，分别处理 `offset`、`start`、`duration`、素材起始时间和工程 `tcStart`。23.976、29.97 DF/NDF、混合帧率和帧内音频裁切列入验收。 [苹果时间属性](https://developer.apple.com/documentation/professional-video-applications/timing-attributes)
- **验收版本。** 建议优先收集 1.9 单文件、1.10 或以上文件包、1.14 实际导出，以及 1.15 实际导出。苹果发布说明确认过 1.14；FCP Cafe 有 Final Cut Pro 13 内含 1.15 DTD 的实查记录。能读取版本号、通过 DTD 校验、正确转换音频是不同的验收结果。 [苹果发布说明](https://support.apple.com/en-us/102825) · [FCP Cafe 的 1.15 记录](https://fcp.cafe/news/20261119/)

## 开源候选

| 项目 | 可借用的部分 | 接入判断 |
| --- | --- | --- |
| [OpenFCPXMLKit](https://github.com/TheAcharya/OpenFCPXMLKit)（原 Pipeline Neo，Swift，MIT） | `.fcpxmld` 入口、素材引用、角色与声道模型、嵌套坐标、J/L Cut，以及复合剪辑和多机位的时间映射。上游主分支文档列出 1.5–1.15 DTD。 | 优先参考其 [Timeline Projection](https://github.com/TheAcharya/OpenFCPXMLKit/blob/main/Documentation/Manual/12-Timeline-Projection.md) 和测试。公开覆盖表将 `audio-channel-source` 的展开标为部分，`audio-role-source` 可读但没有生成时间窗口，接入后仍要实现音频转换语义。整个 Swift 包会给现有 Python CLI 增加跨语言桥接和打包工作。 [覆盖表](https://github.com/TheAcharya/OpenFCPXMLKit/blob/main/Documentation/Coverage.md) |
| [DareDev256/fcp-mcp-server](https://github.com/DareDev256/fcp-mcp-server)（Python，MIT） | [解析模块](https://github.com/DareDev256/fcp-mcp-server/blob/main/fcpxml/parser.py) 已读两种输入形态、资源、角色、附着剪辑和多项目，容易挑取小段逻辑。 | 先看代码再挑取。源码会取第一条 `media-rep`，对某些复合剪辑／机位只保留首个素材引用。适合参考 XML 结构、遍历和基础读取，不足以作为音频交接的真值。 [许可证](https://github.com/DareDev256/fcp-mcp-server/blob/main/LICENSE) |
| [OpenTimelineIO FCP X XML 适配器](https://github.com/OpenTimelineIO/otio-fcpx-xml-adapter)（Python，Apache-2.0） | 有剪辑、空隙、标记、层级的代码和样本，可以做早期交叉对照。 | 检查的上游读取路径只从 `asset@src` 取文件，把帧率和部分剪辑时间截成整数。上游功能表也缺过渡、效果和变速。按其算法独立复算，29.97 被转成整数 29，长度为一帧的 `1001/30000s` 会被一条转换路径截成 0 帧。直接接入会丢现代素材引用或音频精度。另一个名为 `fcp_xml` 的适配器读的是 FCP 7 XML。 [FCP X 源码](https://github.com/OpenTimelineIO/otio-fcpx-xml-adapter/blob/main/src/otio_fcpx_xml_adapter/fcpx_xml.py) · [FCP 7 适配器](https://github.com/OpenTimelineIO/otio-fcp-adapter) |

按候选的 MIT 或 Apache-2.0 许可，可以借用相关源码并保留原许可、版权及适用的 NOTICE。AO2Live 自有代码继续用 GPL-3.0-only。若引入含苹果 DTD 或额外样本的包，需要分别检查这些文件的来源和许可。 [AO2Live 许可说明](../THIRD_PARTY_LICENSES.md) · [Apache 与 GPLv3 兼容性](https://www.apache.org/licenses/GPL-compatibility)

商业工具 X2Pro5 和 fcp2aaf 已有 FCPXML 到 AAF 的交接流程，适合拿来比对角色分轨、源时间码、淡化、标记与异常提示。本轮未找到可借用的转换引擎源码。 [X2Pro5 的转换范围](https://x2pro.net/faqs/) · [fcp2aaf 手册](https://fcp2aaf.com/docs/)

## AO2Live 中的接入边界

**可以沿用。** [导入入口](../sessionconvert/importer.py) 已将格式读取器结果归一成 [Timeline、Track、Clip 和 Source](../sessionconvert/timeline.py)。可继续使用 [素材重连](../sessionconvert/media.py)、报告、WAV 渲染、ALS 打包，以及两个导出模式独立的声道选项。

**需要实现。** 增加 FCPXML 读取与展开、文件包入口，以及 app 的选择和拖放类型。把角色、工程时间码、剪辑位置和源范围正确映射到统一模型。当前导入探测按文件取第一条音频流，素材模型能选流内声道；FCPXML 里若同一个 MOV 有多条独立音频流，要验证并补充流选择，否则可能拿到机内麦而非指定的录音。 [当前导入探测](../sessionconvert/importer.py) · [现有素材模型](../sessionconvert/timeline.py)

**首轮范围建议。** 单条明确选定的时间线，普通素材剪辑、贴在画面或空隙上的音频、基本 Role／Subrole、源裁切、禁用状态和静态音量。有可靠样本后逐项加入淡化和音量关键帧。画面用 Final Cut 导出的参考 MOV 对齐，覆盖已合成的转场、字幕和特效。遇到会改变音频结果的复合／同步／多机位剪辑、变速或效果，先在分析报告标明具体剪辑和时间，再按样本逐项支持。无法确认源音频或时间映射时，不猜测输出。

## 最小验收

1. **真实来源。** 从 Final Cut Pro 导出一个单文件和一个现代文件包；再用已有的 DaVinci Resolve 导出单独一组样本。两者分开记录版本和通过范围。
2. **一条可测时间线。** 在素材里做已知采样位置的短脉冲，覆盖 29.97 DF、非零工程和素材起点、帧内音频裁切、接在 gap 下的音频、对白与音乐重叠、单声道与立体声、原片与代理同时存在。
3. **检查两个输出。** WAV 核对脉冲采样位置和声道。Live 核对 Arrangement 上的剪辑位置、源裁切、可编辑性和参考视频对齐。再拿一个包含复合剪辑、多机位或变速的项目，确认分析能明确指出超出支持的区段。

本轮做了源码走读、时间截断复算和 AO2Live 接口核对，尚未接入 FCPXML、安装候选依赖或做真实工程的端到端转换。
