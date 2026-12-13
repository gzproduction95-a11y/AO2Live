# 转换器架构

简体中文 · [English](ARCHITECTURE.en.md) · [项目首页](README.md)

`SwiftUI 或命令行 → 同一 CLI 引擎 → AAF / OMF 读取器 → 统一时间线 → WAV / 参考视频渲染或 ALS 写入 → 校验 → 发布输出`

## macOS 应用

`macos/Sources/` 管理拖放、设置、报告和进度。应用用参数数组启动内置 CLI，分别读取 stdout 的最终 JSON 和 stderr 的逐行进度。文件选择和进度显示不计算实际时间坐标。取消会向引擎发送 SIGTERM，等待子进程退出并清空管道。`packaging/macos/` 将 Python 引擎、FFmpeg、FFprobe 和双语界面构建为 ARM64 `.app`。

## 导入与素材

- `sessionconvert/_omaaudio/` 保留两份 OmaAudio MIT Python 读取器并接入本项目的素材定位。AAF 通过 pyaaf2 读取 CFB。OMF 2 通过 Bento 和 OMF 对象层读取。两者使用只读输入句柄，并分块提取内嵌音频到当次临时目录。
- AAF 内嵌的逐行 DNxHD/DNxHR 按帧检查帧头、字节数、帧率和显示尺寸，再封装为临时 MOV。OMF 2 的 Picture 轨沿标准 SourceClip 引用找外链视频或同一媒体 ID 的 OMF 素材。逐行 JPEG 按 32 位或 64 位帧索引提取并验证解码。符合标准视频电平的逐行 8 位 4:2:2 CDCI 去掉逐帧尾部填充，保留原像素并写成临时 UYVY MOV。旧 OMF 声明的 `2997/100` 精确保留到同步计算。转换报告记录需要独立参考片的剪辑。 [OMF 2.1 Source Clip 规范](https://www.cubase.it/wp/wp-content/uploads/2014/12/omfspec21.pdf#page=202) · [JPEG 帧索引](https://www.cubase.it/wp/wp-content/uploads/2014/12/omfspec21.pdf#page=171) · [MOV 的 2vuy 布局](https://developer.apple.com/library/archive/technotes/tn2162/_index.html#//apple_ref/doc/uid/DTS10003111-CH1-2VUY_422_COMPRESSION_TYPE)
- `importer.py` 将解析结果变成统一模型，利用 FFprobe 查声道、采样率、位深和素材时长。`media.py` 处理内嵌以外的本地定位。精确路径优先，唯一的文件名匹配可自动关联。AAF 同名候选可以用源声道数、采样率和位深缩小范围，剩余多候选和缺失以 JSON 报告。用户可通过外部 JSON 批量指定精确映射。
- OmaAudio AAF 和 OMF 适配器的素材、淡化和时间坐标原本先量化到项目采样率。本原型保留解析阶段的有理数，直到选择输出时再量化。
- 符合格式约定的整轨增益封装与剪辑增益分别读取。整轨曲线以绝对时间和线性振幅保存，Post-Fader 按输出采样位置求值，Live 数据则换算为 Arrangement 拍数。 [AAF AS-01 整轨增益](https://static.amwa.tv/as-01-aaf-edit-protocol-spec.pdf#page=46) · [OMF 2.1 音量增益](https://www.cubase.it/wp/wp-content/uploads/2014/12/omfspec21.pdf#page=253)
- 单声道整轨线性声像以绝对秒和归一化位置保存。区间外控制点参与边界插值，超过首尾控制点的时间保持端点值。Post-Fader 在每个输出采样处按左右比例分配，并与轨道音量和静音合用。ALS 将同一位置曲线写入正常立体声 Pan 目标，使用 Live 自身的声像增益。 [AAF AS-01 声像约定](https://static.amwa.tv/as-01-aaf-edit-protocol-spec.pdf#page=48) · [OMF 2.1 声像约定](https://www.cubase.it/wp/wp-content/uploads/2014/12/omfspec21.pdf#page=255) · [Live 声像说明](https://www.ableton.com/en/live-manual/12/audio-fact-sheet/#panning)
- 保持型插值和线性曲线的瞬时跳变统一保存为相同时间的两个有序点。第一个点用于计算跳变前的值，第二个点从该时间起生效。WAV 在最近的输出采样点切换。ALS 写入同一拍的两个关键点，音量的渐变补点仅用于跨时间的区间。 [AAF 控制点](https://aafassociation.org/html/specs/aafspec-v1.0.1.pdf#page=38) · [OMF 控制点](https://www.cubase.it/wp/wp-content/uploads/2014/12/omfspec21.pdf#page=95)
- OMF 中多个单声道文件轨共用一份交错媒体时，用文件轨的 `PhysicalTrack` 选声道。所有物理号都缺省且文件轨逻辑号恰好从 1 连续编号时，按 Avid 工具包的兼容约定用逻辑号。源 PCM 保持原采样，分轨及 ALS 音频仅取指定声道。重复、不完整或越界的映射会报告。 [Avid 工具包物理声道编号](https://github.com/LWKS-Software/omfkt22/blob/4216021db63f3ef6f094b24f260fbdd67f4cb7e2/kitomfi/omMobBld.c#L1147)
- 外链 OMF 音频根据媒体描述符的 `IsOMFI` 选择读取器。封装素材只有在外链文件的媒体表中匹配唯一的源 Mob ID 时才提取。普通 WAV、AIFF 或 AIFC 直接解码。提取缓存使用容器路径和对象 ID，两份文件即使重复使用数字对象 ID 也分别读取。 [OMF 2.1 文件链接说明](https://www.cubase.it/wp/wp-content/uploads/2014/12/omfspec21.pdf#page=48)

## 时间坐标

`timeline.py` 以 Python `Fraction` 表示时间线起点、结束位置、剪辑位置、源偏移、时长和帧率。SMPTE 时间码包含帧计数、精确帧率、名义 FPS、DF/NDF 与其在工程中的时间坐标。DF 规则只改变标签。AAF SourceClip 的 StartTime 使用其所在槽位的编辑率，沿引用递归后才使用被引用槽位的编辑率。

从原点到剪辑的每个绝对边界独立做最近整数舍入，半整数向正方向舍入。视频拼接时重新布置每帧 PTS，输出节拍计算在 ALS 的写入边界进行。Arranger 使用拍坐标，未 Warp 音频裁切存储秒数。报告里的有理数以字符串表示，`null` 表示源数据未知或未解析。

## 导出与校验

未 Warp 的源起始偏移统一量化到原素材的采样边界。分轨和 ALS 对恰好落在两个采样之间的裁切选用同一个采样。剪辑在 Arrangement 的位置依旧依据原时间线计算。

多声道分轨保持源轨的声道顺序。只有整条轨内的素材布局一致且已确认时才写入扬声器布局。Live 不直接播放多声道素材，ALS 将涉及的剪辑逐声道分配到单声道轨，保留裁切、增益、淡化和同轨重叠。每种原媒体和声道选择只收集一份素材。

- `audio.py` 将每个物理源音频一次性解码到可寻址的临时浮点文件，避免把整个素材载入内存。同轨重叠在固定大小的音频块内相加，按淡化与 clip 增益包络计算增益，未覆盖区间补零。PCM 写入无需归一化，整数溢出风险进入报告。Post-Fader 可追加源轨音量、声像和静音，缺失静态参数按默认值处理并写入报告。同轨读取按需打开素材，最多保留 32 个文件句柄。大文件可由 FFmpeg 选择 RF64。
- `video.py` 对齐参考视频或解析到的 AAF、OMF 镜头，支持同显示几何的拼接、源裁切和黑场。仅在源文件起点与原点一致、时长相等、编码兼容且逐包时间戳位于 CFR 网格等条件满足时进行流复制。其他路径编码成 CFR，并按帧数、帧率和起点校验。
- `als_template.py` 生成 Live 12.4 格式的空工程、音轨和剪辑节点。`als.py` 写入普通音轨和未 Warp 的 Arrangement 剪辑，可选用显式指定的模板。按输入素材路径和声道映射收集媒体，同轨重叠分配到额外音轨。线性增益包络和无法直接表达的淡化调用分轨渲染器，按素材采样率生成独立浮点 WAV。相同源裁切和处理参数共用 WAV，同一工程保留干声。静态 Clip Gain 留在剪辑上。参考视频根据 Live 12.4.16 原生 MOV Clip 的结构写入独立轨道。静音视频按 44.1 kHz 填写采样元数据，实际时间边界按视频帧计算。验证器回读 XML、时间关系、内部 ID、相对路径与素材元数据，工程目录校验也检查报告中保留的干声。
- `cli.py` 发布前在同文件系统的临时目录里验证输出，随后占用目标名称并重命名。各模式独立发布，双导出共享同一次参考视频处理，随后把它复制到各自目录。失败或取消会清理该次转换的临时目录。报告包含已检测的兼容性差异和结构变更。候选程序崩溃或机器掉电后的临时文件恢复尚未验收。

Live 在关键帧之间按推子位置插值。`als.py` 在源线性斜坡上增加中间点，同时保留原始关键帧与各自的位置。超出推子范围或节点上限的曲线以浮点片段渲染，并收集干声。用 Live 原生保存后产生的绝对路径可以保留，校验始终读取工程目录内的相对副本。 [Live 原生工程参考](https://www.ableton.com/en/blog/download-the-live-set-of-hiroko-yamamuras-new-track/)
