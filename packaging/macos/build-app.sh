#!/bin/sh
set -eu

if [ "$#" -ne 1 ]; then
    printf 'Usage: %s ENGINE_DIRECTORY\n' "$0" >&2
    exit 2
fi

packaging=$(CDPATH= cd -- "$(/usr/bin/dirname -- "$0")" && pwd -P)
project=$(CDPATH= cd -- "$packaging/../.." && pwd -P)
engine=$(CDPATH= cd -- "$1" && pwd -P)
helper="$(/usr/bin/dirname -- "$engine")/sessionconvert-engine.app"
resources="$project/macos/Resources"
if [ "$(/usr/bin/uname -s)" != Darwin ] || [ "$(/usr/bin/uname -m)" != arm64 ]; then
    printf 'Run this build from a native ARM64 terminal on macOS.\n' >&2
    exit 2
fi
if [ ! -x "$engine/sessionconvert" ]; then
    printf 'Expected a CLI package with an executable sessionconvert launcher at %s.\n' "$engine" >&2
    exit 2
fi
if [ ! -x "$helper/Contents/MacOS/sessionconvert-engine" ]; then
    printf 'Rebuild the CLI package with build-cli.sh to generate the adjacent runtime application.\n' >&2
    exit 2
fi
for executable in "$helper/Contents/MacOS/sessionconvert-engine" "$engine/codec/ffmpeg" "$engine/codec/ffprobe"; do
    if [ ! -x "$executable" ] || [ "$(/usr/bin/lipo -archs "$executable")" != arm64 ]; then
        printf '%s must be an ARM64 executable.\n' "$executable" >&2
        exit 2
    fi
done

set -- "$project"/macos/Sources/*.swift
if [ ! -f "$1" ]; then
    printf 'No Swift sources found in %s/macos/Sources.\n' "$project" >&2
    exit 2
fi
for locale in en zh-Hans; do
    /usr/bin/plutil -lint -- "$resources/$locale.lproj/Localizable.strings" >&2
done
/usr/bin/plutil -lint -- "$packaging/Info.plist" >&2

mkdir -p "$project/build"
build=$(mktemp -d "$project/build/macos-app.XXXXXXXX")
complete=0
trap 'if [ "$complete" -eq 0 ]; then rm -rf -- "$build"; fi' EXIT
app="$build/AO2Live.app"
contents="$app/Contents"
engine_resources="$contents/Resources/Engine"
mkdir -p "$contents/MacOS" "$contents/Helpers" "$engine_resources"
cp "$packaging/Info.plist" "$contents/Info.plist"
cp -R "$resources/." "$contents/Resources/"
iconset="$build/AppIcon.iconset"
/usr/bin/xcrun --sdk macosx swift -module-cache-path "$build/module-cache" \
    "$packaging/render-icon.swift" "$iconset"
/usr/bin/iconutil -c icns "$iconset" -o "$contents/Resources/AppIcon.icns"
rm -r -- "$iconset"
cp -R "$helper" "$contents/Helpers/"
cp "$engine/codec/ffmpeg" "$engine/codec/ffprobe" "$contents/Helpers/"
cp "$engine/sessionconvert" "$engine/build-info.txt" "$engine/THIRD_PARTY_LICENSES.md" "$engine_resources/"
cp "$project/LICENSE" "$engine_resources/"
cp -R "$engine/licenses" "$engine_resources/"
# The launcher and codec paths are also used by the standalone CLI package.
ln -s ../../Helpers "$engine_resources/codec"
ln -s ../../Helpers/sessionconvert-engine.app/Contents/MacOS/sessionconvert-engine \
    "$engine_resources/sessionconvert-engine"

/usr/bin/xcrun --sdk macosx swiftc -target arm64-apple-macosx15.0 \
    -O -parse-as-library -module-name SessionConvert -module-cache-path "$build/module-cache" \
    "$@" -o "$contents/MacOS/SessionConvert"
/usr/bin/codesign --force --sign - "$app"
/usr/bin/codesign --verify --strict --deep "$app"
/usr/bin/env -i PATH=/usr/bin:/bin "$contents/Resources/Engine/sessionconvert" --version >&2
rm -rf -- "$build/module-cache"
complete=1
printf '%s\n' "$app"
