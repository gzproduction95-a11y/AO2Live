# 第三方许可证清单

简体中文 · [English](THIRD_PARTY_LICENSES.en.md) · [项目首页](README.md)

AO2Live 自有代码采用 [GNU GPL v3（GPL-3.0-only）](LICENSE)。以下第三方组件按其各自的许可提供，原版权及许可声明随发行物保留。

## 原型采用的代码和工具

| 项目 | 用法和许可 | 依据 |
| --- | --- | --- |
| OmaAudio `v0.2.0-beta.1`，`61d7aad6e2c4b057a73139b75dcdef774821fd83` | MIT，Copyright (c) 2026 Gavin Nugent。转换器修改了两个 Python 读取器，随发行物保留原始版权和 MIT 文本。OmaAudio 编辑器及其余第三方组件未随原型引入。 | [上游 LICENSE](https://github.com/28allday/omaaudio/blob/61d7aad6e2c4b057a73139b75dcdef774821fd83/LICENSE) · [本地许可文本](licenses/OmaAudio-MIT.txt) · [上游第三方依赖清单](https://github.com/28allday/omaaudio/blob/61d7aad6e2c4b057a73139b75dcdef774821fd83/docs/third-party-notices.md) |
| pyaaf2 `1.7.1` | MIT，Copyright (c) 2017 Mark Reid。AAF 读取器通过 Python 包导入。此版本没有其他运行时 Python 包依赖。分发时保留原始版权和 MIT 文本。 | [上游 LICENSE](https://github.com/markreidvfx/pyaaf2/blob/08dcc3dfe823ea5781db1cb657d9c2606557fcdc/LICENSE) · [PyPI 1.7.1](https://pypi.org/project/pyaaf2/1.7.1/) · [本地许可文本](licenses/pyaaf2-MIT.txt) |
| FFmpeg 和 FFprobe | 原型在本机调用独立可执行程序。上游默认构建为 LGPL-2.1-or-later，可选代码和第三方库会改变具体构建的许可。本机 FFmpeg 6.0 带有 `--enable-gpl`、`--enable-version3`、`--enable-nonfree` 和 `--enable-libx264`；上游明示带 `--enable-nonfree` 的构建不可再分发。 | [FFmpeg LICENSE.md](https://github.com/FFmpeg/FFmpeg/blob/master/LICENSE.md) · [上游分发清单](https://www.ffmpeg.org/legal.html) |

打包 FFmpeg 前应对实际构建的配置、编解码器和依赖逐项确认。分发 LGPL 构建时，根据实际版本和分发方式落实版权、许可证、对应源代码及适用的替换或重新链接要求。GPL 构建还需落实 GPL 对所分发作品的许可和对应源代码义务。H.264 编解码器以及所用平台的分发和专利条件应按发行目标核查。Python 安装包依赖外部 FFmpeg 和 FFprobe，本地 ARM64 命令行测试包收集指定构建的这两个可执行文件。

本机独立测试使用从官网下载的 FFmpeg 9.1 源码。测试构建关闭 GPL、nonfree、version3 和网络支持，配置结果为 LGPL 2.1 或后续版本，H.264 编码由系统 VideoToolbox 提供。该构建的配置与验证结果见 [测试报告](TEST_REPORT.md#apple-silicon-上的-videotoolbox-h264)。 [FFmpeg 官方源码下载](https://ffmpeg.org/download.html)

本地 ARM64 命令行测试包使用 PyInstaller 6.22.3 和 CPython 3.12.16。PyInstaller 上游记录了生成可执行包的许可例外。CPython 适用 PSF License 2，所纳入的第三方组件另有各自条款。外发前需按正式构建实际收集的组件核对许可文件，含 OpenSSL、XZ 和 libmpdec，以及配套的 FFmpeg 许可证和对应源码。 [PyInstaller 许可](https://pyinstaller.org/en/stable/license.html) · [Python 许可](https://docs.python.org/3.12/license.html)

## 调研用途

| 项目 | 核对到的许可和取舍 | 依据 |
| --- | --- | --- |
| LibAAF | 根许可证为 GPL v2，抽查 C 文件允许使用 GPL v2 或后续版本。保留作真实 AAF 夹具和行为对照。未引入库或其代码。 | [LICENSE](https://github.com/agfline/LibAAF/blob/7925dff4026be06b4edfacdfe458887c2d6503ca/LICENSE) · [源码声明](https://github.com/agfline/LibAAF/blob/7925dff4026be06b4edfacdfe458887c2d6503ca/src/AAFIface/ProTools.c) · [测试夹具](https://github.com/agfline/LibAAF/tree/7925dff4026be06b4edfacdfe458887c2d6503ca/test/aaf) |
| reAAF | GPLv3+。作为 REAPER 扩展依赖 LibAAF、REAPER SDK 和 WDL。用于比较外部 AAF 行为。 | [LICENSE](https://github.com/smandrap/reAAF/blob/main/LICENSE) · [依赖清单](https://github.com/smandrap/reAAF#dependencies) |
| Ardour | 根许可说明为 GPL v2 或后续版本。其 AAF 导入和会话代码依赖 Ardour 的构建和工程模型。 | [COPYING](https://github.com/Ardour/ardour/blob/master/COPYING) · [AAF 构建入口](https://github.com/Ardour/ardour/tree/master/libs/aaf) |
| Omfoo | David Miller 的自定义许可允许商业使用。衍生时有来源致谢、标记修改、保留许可文本、避免复用原接口 IID 和限制商标使用的条件。实现依赖 Windows COM。 | [LICENSE.md](https://github.com/OmfooGuy/Omfoo/blob/main/LICENSE.md) · [COM 接口说明](https://github.com/OmfooGuy/Omfoo) |
| DawVert | 根 LICENSE 是 GPL v3。Ableton 导出源码声明 GPL-3.0-or-later，主要用于对照 Live 11 写入路径和事件布局。 | [LICENSE](https://github.com/DawVert/DawVert/blob/main/LICENSE) · [Ableton 导出入口](https://github.com/DawVert/DawVert/blob/main/plugins/output/ableton.py) |
| dawproject_to_als | 仓库根清单未列许可证，GitHub 的 `LICENSE` 路径返回 404，项目元数据未声明许可。公开实现仅用于研究 gzip/XML、Arrangement 剪辑和项目相对媒体引用。 | [仓库根目录](https://github.com/blablack/dawproject_to_als) · [项目元数据](https://github.com/blablack/dawproject_to_als/blob/main/pyproject.toml) · [写入实现](https://github.com/blablack/dawproject_to_als/blob/main/dawproject_to_als.py#L429-L442) |
| Wabcut | 根许可证为 GPL v3。仅取得单一公开 OMF 夹具用于当前本机兼容性测试。其代码与夹具均未纳入发行物。 | [LICENSE](https://github.com/sorsama/wabcut/blob/main/LICENSE) · [OMF 夹具](https://github.com/sorsama/wabcut/blob/main/tests/interchange/fixtures/export/audiopost.omf) |
| PRONOM 研究归档 OMF 样本 | 公开识别样本用于本机测试 Pro Tools 和 Logic Pro OMF。本项目保留固定下载位置及验证脚本，样本音频和工程未纳入发行物。 | [归档样本目录](https://github.com/thorsted/PRONOM_Research/tree/8b3e3e4e23910e869193b767515eef0afce2055b/Submissions/Open%20Media%20Framework%20Interchange/Samples) |
| Ableton Live | 本机安装包里的原生 ALS 供离线结构观察。其二进制、工厂工程、工厂素材不随原型分发。 | [Live 12 视频操作手册](https://www.ableton.com/en/live-manual/12/working-with-video/) |

LibAAF 及其他外部工程夹具保存在研发临时区。将其纳入可分发测试包前需为每个夹具与附属媒体单独确认来源和授权。
