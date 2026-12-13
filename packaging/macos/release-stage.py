#!/usr/bin/env python3
"""Stage release materials for the local ARM64 build without modifying it."""

import argparse
import hashlib
import json
from pathlib import Path
import plistlib
import re
import shutil
import subprocess
import tarfile
from tempfile import mkdtemp


PROJECT = Path(__file__).resolve().parents[2]
FFMPEG = "9.1"
FFMPEG_SOURCE_SHA256 = "1a4d394ae63d190a526cd052eb4415c156b5c5e2df37efab41a7de0b8fde2433"
FFMPEG_FLAGS = (
    "--disable-autodetect", "--disable-gpl", "--disable-nonfree", "--disable-version3",
    "--disable-doc", "--disable-ffplay", "--disable-network", "--enable-videotoolbox",
    "--enable-audiotoolbox",
)
FRAMEWORK = "Frameworks/Python.framework/Versions/3.12/Python"
COMPONENTS = (
    ("CPython", "3.12.16", "PSF and bundled notices", "python@3.12", "LICENSE",
     {"Python.framework/Versions/3.12/Python": FRAMEWORK}),
    ("OpenSSL", "3.6.5", "Apache-2.0", "openssl@3", "LICENSE.txt",
     {name: f"lib/{name}" for name in ("libssl.3.dylib", "libcrypto.3.dylib")}),
    ("liblzma", "5.8.4", "0BSD", "xz", "COPYING.0BSD", {"liblzma.5.dylib": "lib/liblzma.5.dylib"}),
    ("mpdecimal", "4.0.1", "BSD-2-Clause", "mpdecimal", "COPYRIGHT.txt",
     {"libmpdec.4.dylib": "lib/libmpdec.4.dylib"}),
)


def sha256(path):
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def arm64_uuid(path):
    output = subprocess.check_output(["/usr/bin/dwarfdump", "--uuid", path], text=True)
    match = re.fullmatch(r"UUID: ([A-Fa-f0-9-]+) \(arm64\) .+\n", output)
    if not match:
        raise ValueError(f"Expected a thin ARM64 Mach-O: {path.name}")
    return match[1]


def inventory(app):
    contents = {}
    for path in sorted(app.rglob("*")):
        name = str(path.relative_to(app))
        if path.is_symlink():
            if not path.resolve(strict=True).is_relative_to(app):
                raise ValueError(f"External symbolic link in app: {name}")
            contents[name] = {"symlink": str(path.readlink())}
        elif path.is_file():
            contents[name] = {"sha256": sha256(path), "bytes": path.stat().st_size}
    return contents


def check_native_components(app, runtime, brew_opt):
    components = []
    licenses = {}
    for name, version, license_name, formula, license_file, libraries in COMPONENTS:
        root = (brew_opt / formula).resolve(strict=True)
        if root.name != version:
            raise ValueError(f"Need the exact build's {formula} {version} keg")
        notice_path = f"licenses/{name}-{version}-{license_file}"
        licenses[notice_path] = (root / license_file).read_bytes()
        files = {}
        for relative, source in libraries.items():
            packaged = runtime / relative
            identity = arm64_uuid(packaged)
            if identity != arm64_uuid(root / source):
                raise ValueError(f"Packaged {relative} differs from the specified Homebrew build")
            files[str(packaged.relative_to(app))] = {"mach_o_uuid": identity, "keg_relative_path": source}
        components.append({"name": name, "version": version, "license": license_name, "notice": notice_path,
                           "source_keg": formula, "files": files, "provenance": "matching ARM64 Mach-O UUID"})
    return components, licenses


def check_ffmpeg(engine, archive, build):
    if sha256(archive) != FFMPEG_SOURCE_SHA256:
        raise ValueError("FFmpeg source archive does not match the recorded FFmpeg 9.1 release SHA-256")
    configure = " ".join(FFMPEG_FLAGS)
    config = set((build / "ffbuild/config.mak").read_text().splitlines())
    if not {f"FFMPEG_CONFIGURATION={configure}", "CONFIG_STATIC=yes", "!CONFIG_SHARED=yes",
            "!CONFIG_GPL=yes", "!CONFIG_NONFREE=yes", "!CONFIG_VERSION3=yes", "!CONFIG_NETWORK=yes"} <= config:
        raise ValueError("FFmpeg build configuration does not match the qualified offline profile")
    hashes = {}
    for name in ("ffmpeg", "ffprobe"):
        digest = sha256(engine / "codec" / name)
        if digest != sha256(build / name):
            raise ValueError(f"Packaged {name} differs from the supplied FFmpeg build")
        hashes[name] = digest
    checked = 0
    license_text = None
    with tarfile.open(archive, "r|xz") as source:
        for member in source:
            if not member.isfile():
                continue
            relative = Path(member.name).relative_to(f"ffmpeg-{FFMPEG}")
            with source.extractfile(member) as source_file:
                if relative == Path("COPYING.LGPLv2.1"):
                    license_text = source_file.read()
                    digest = hashlib.sha256(license_text).hexdigest()
                else:
                    digest = hashlib.file_digest(source_file, "sha256").hexdigest()
            if digest != sha256(build / relative):
                raise ValueError(f"FFmpeg source in the build tree differs from the archive: {relative}")
            checked += 1
    if license_text is None:
        raise ValueError("Missing LGPL license text in source archive")
    return hashes, configure, license_text, checked


def build_notes(configure, hashes, checked):
    return f"""# FFmpeg {FFMPEG} 对应源代码

源码归档 `ffmpeg-{FFMPEG}.tar.xz` 的 SHA-256 为 `{FFMPEG_SOURCE_SHA256}`。
它对应本次放入应用的独立程序。两个程序的 SHA-256 见下表。

| 文件 | SHA-256 |
| --- | --- |
| `ffmpeg` | `{hashes['ffmpeg']}` |
| `ffprobe` | `{hashes['ffprobe']}` |

在 Apple Silicon macOS 15.7.7 使用 Apple Clang 17.0.0（clang-1700.6.4.2）构建。归档中的 {checked:,} 个普通文件与构建目录中的对应文件逐一匹配。

```sh
tar -xJf ffmpeg-{FFMPEG}.tar.xz
cd ffmpeg-{FFMPEG}
./configure {configure}
make -j 6 ffmpeg ffprobe
```

FFmpeg 库静态链接进各自的命令行程序。应用通过子进程运行这两个独立程序。
对应源代码可以离线解包并重建。编译器、SDK 或签名变化可能改变二进制哈希。
"""


def transfer_notes(app, bundle, components):
    name = bundle["CFBundleDisplayName"]
    dependency_lines = "\n".join(
        f"| {c['name']} {c['version']} | {c['license']} | `{c['notice']}` |" for c in components
    )
    return f"""# {name} 本地发行准备材料

此目录对应 `{app.name}`，版本 {bundle['CFBundleShortVersionString']}，适用 ARM64 和 macOS {bundle['LSMinimumSystemVersion']} 或更新版本。
`manifest.json` 记录已核对应用每个文件的 SHA-256 或符号链接目标。生成过程只读取应用。

| 已识别组件 | 许可 | 随附文本 |
| --- | --- | --- |
| OmaAudio AAF/OMF 读取器 | MIT | `licenses/OmaAudio-MIT.txt` |
| pyaaf2 1.7.1 | MIT | `licenses/pyaaf2-MIT.txt` |
{dependency_lines}
| FFmpeg / FFprobe {FFMPEG} | LGPL-2.1-or-later | `ffmpeg/COPYING.LGPLv2.1` |

Python 来自 Homebrew 的 CPython {COMPONENTS[0][1]}。冻结引擎使用 PyInstaller 6.22.3。PyInstaller 有面向生成程序的分发许可例外。CPython 标准库及打包产物中其他可能内含的第三方版权声明还需最后审核。
系统框架由 macOS 提供。H.264 的发行条件仍需按目标市场核查。 [PyInstaller 许可](https://pyinstaller.org/en/stable/license.html) · [FFmpeg 许可说明](https://ffmpeg.org/legal.html)

转交审核时可以将 `ffmpeg/` 整目录与相应二进制一起提供，支持离线获取对应源码。若经授权通过下载页发放，也可以在同一发放位置提供这份对应源码和构建说明，并在下载页标明来源。 [FFmpeg 分发清单](https://ffmpeg.org/legal.html)

分发采用 GPL v3 的 {name} 安装包时，按许可提供与该构建对应的完整源码和构建脚本。 [GPL v3 全文](https://www.gnu.org/licenses/gpl-3.0.html)

本地应用使用 ad hoc 签名。正式发行仍需确定签名团队和最终包标识，检查嵌套 Mach-O 布局，按由内向外的顺序以 Developer ID 签名并验证 Hardened Runtime 与可信时间戳。完成公证及装订后，应在干净的 macOS 环境验证首次启动。签名会改变代码文件的哈希，最终发行清单需要重新生成。 [Apple 公证说明](https://developer.apple.com/documentation/security/notarizing-macos-software-before-distribution) · [Apple 应用包布局](https://developer.apple.com/documentation/bundleresources/placing-content-in-a-bundle)
"""


def stage(app, archive, build, brew_opt):
    with (app / "Contents/Info.plist").open("rb") as file:
        bundle = plistlib.load(file)
    engine = app / "Contents/Resources/Engine"
    runtime = app / "Contents/Helpers/sessionconvert-engine.app/Contents/Frameworks"
    if not runtime.is_dir():
        runtime = engine / "_internal"
    runtime_info = (engine / "build-info.txt").read_text().splitlines()
    if runtime_info[:2] != ["Python 3.12.16", "6.22.3"]:
        raise ValueError("Unexpected frozen runtime. Review the exact Python and PyInstaller versions.")
    subprocess.run(["/usr/bin/codesign", "--verify", "--strict", "--deep", app], check=True)
    signature = subprocess.check_output(["/usr/bin/codesign", "--display", "--verbose=2", app],
                                        stderr=subprocess.STDOUT, text=True)
    if "\nSignature=adhoc\n" not in signature:
        raise ValueError("This preparation script expects the locally signed test build")
    arm64_uuid(app / "Contents/MacOS" / bundle["CFBundleExecutable"])
    contents = inventory(app)
    native, licenses = check_native_components(app, runtime, brew_opt)
    hashes, configure, ffmpeg_license, source_files = check_ffmpeg(engine, archive, build)
    for name in ("OmaAudio-MIT.txt", "pyaaf2-MIT.txt"):
        licenses[f"licenses/{name}"] = (engine / "licenses" / name).read_bytes()
    components = list(native)
    app_license = engine / "LICENSE"
    if app_license.is_file():
        license_text = app_license.read_bytes()
        if license_text != (PROJECT / "LICENSE").read_bytes():
            raise ValueError("The application license differs from the project license")
        notice = "licenses/Application-GPL-3.0.txt"
        licenses[notice] = license_text
        components.insert(0, {"name": bundle["CFBundleDisplayName"], "version": bundle["CFBundleShortVersionString"],
                              "license": "GPL-3.0-only", "notice": notice})

    stage_root = PROJECT / "build"
    stage_root.mkdir(exist_ok=True)
    output = Path(mkdtemp(prefix="macos-release-materials.", dir=stage_root))
    try:
        (output / "licenses").mkdir()
        (output / "ffmpeg").mkdir()
        for path, data in licenses.items():
            (output / path).write_bytes(data)
        (output / "ffmpeg/COPYING.LGPLv2.1").write_bytes(ffmpeg_license)
        copied_source = output / "ffmpeg" / f"ffmpeg-{FFMPEG}.tar.xz"
        shutil.copyfile(archive, copied_source)
        if sha256(copied_source) != FFMPEG_SOURCE_SHA256:
            raise ValueError("Staged FFmpeg source archive hash differs")
        (output / "ffmpeg/BUILD.md").write_text(build_notes(configure, hashes, source_files), encoding="utf-8")
        (output / "README.md").write_text(transfer_notes(app, bundle, components), encoding="utf-8")
        metadata = {
            "app": app.name,
            "bundle_id": bundle["CFBundleIdentifier"],
            "version": bundle["CFBundleShortVersionString"],
            "minimum_macos": bundle["LSMinimumSystemVersion"],
            "architecture": "arm64",
            "signature": "ad-hoc",
            "app_contents": contents,
            "native_python_components": native,
            "ffmpeg": {"version": FFMPEG, "license": "LGPL-2.1-or-later", "configure": list(FFMPEG_FLAGS),
                       "source_sha256": FFMPEG_SOURCE_SHA256, "source_files_matched": source_files,
                       "packaged_binary_sha256": hashes},
            "staged_files_sha256": {str(p.relative_to(output)): sha256(p)
                                    for p in sorted(output.rglob("*")) if p.is_file()},
        }
        (output / "manifest.json").write_text(json.dumps(metadata, ensure_ascii=False, indent=2) + "\n",
                                              encoding="utf-8")
    except BaseException:
        shutil.rmtree(output)
        raise
    return output


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--app", required=True, type=Path, help="locally signed ARM64 app produced by build-app.sh")
    parser.add_argument("--ffmpeg-source", required=True, type=Path, help="unmodified official FFmpeg 9.1 tar.xz")
    parser.add_argument("--ffmpeg-build", required=True, type=Path, help="FFmpeg build directory used for this app")
    parser.add_argument("--brew-opt", default=Path("/opt/homebrew/opt"), type=Path,
                        help="prefix containing the exact Homebrew kegs used by the Python runtime")
    args = parser.parse_args()
    try:
        print(stage(args.app.resolve(strict=True), args.ffmpeg_source.resolve(strict=True),
                    args.ffmpeg_build.resolve(strict=True), args.brew_opt.resolve(strict=True)))
    except (OSError, ValueError, KeyError, subprocess.CalledProcessError, tarfile.TarError) as error:
        parser.exit(2, f"Unable to stage release materials: {error}\n")


if __name__ == "__main__":
    main()
