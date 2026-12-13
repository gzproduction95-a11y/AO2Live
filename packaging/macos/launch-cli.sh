#!/bin/sh
set -eu

directory=$(CDPATH= cd -- "$(/usr/bin/dirname -- "$0")" && pwd -P)
PATH="$directory/codec:/usr/bin:/bin"
export PATH
exec "$directory/sessionconvert-engine" "$@"
