#!/bin/sh
set -eu

if [ "$#" -ne 2 ]; then
    printf 'Usage: %s BUILD_PYTHON FFMPEG_DIRECTORY\n' "$0" >&2
    exit 2
fi

python=$1
project=$(CDPATH= cd -- "$(/usr/bin/dirname -- "$0")/../.." && pwd -P)
media_tools=$(CDPATH= cd -- "$2" && pwd -P)
if [ "$(/usr/bin/uname -m)" != arm64 ]; then
    printf 'Run this build from a native ARM64 terminal on macOS.\n' >&2
    exit 2
fi
for name in ffmpeg ffprobe; do
    if [ "$(/usr/bin/lipo -archs "$media_tools/$name")" != arm64 ]; then
        printf '%s must be an ARM64 executable.\n' "$media_tools/$name" >&2
        exit 2
    fi
done

mkdir -p "$project/build"
build=$(mktemp -d "$project/build/macos-cli.XXXXXXXX")
config="$build/pyinstaller-config"
trap 'rm -rf -- "$build/work" "$config"' EXIT
cat > "$build/entry.py" <<'PYTHON'
from sessionconvert.cli import main

raise SystemExit(main())
PYTHON

PYINSTALLER_CONFIG_DIR="$config" "$python" -m PyInstaller \
    --noconfirm --clean --onedir --windowed --target-arch arm64 --name sessionconvert-engine \
    --osx-bundle-identifier local.sessionconvert.engine \
    --paths "$project" --workpath "$build/work" --distpath "$build/dist" \
    --specpath "$build" "$build/entry.py"

runtime="$build/dist/sessionconvert-engine"
mkdir "$runtime/codec"
cp "$media_tools/ffmpeg" "$media_tools/ffprobe" "$runtime/codec/"
cp -R "$project/licenses" "$runtime/licenses"
cp "$project/LICENSE" "$project/THIRD_PARTY_LICENSES.md" "$runtime/"
cp "$project/packaging/macos/launch-cli.sh" "$runtime/sessionconvert"
chmod +x "$runtime/sessionconvert"
{
    "$python" --version
    "$python" -m PyInstaller --version
    "$runtime/codec/ffmpeg" -version
    "$runtime/codec/ffprobe" -version
} > "$runtime/build-info.txt"

/usr/bin/env -i PATH=/usr/bin:/bin "$runtime/sessionconvert" --version >&2
printf '%s\n' "$runtime"
