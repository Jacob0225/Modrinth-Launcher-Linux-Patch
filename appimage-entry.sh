#!/bin/sh
set -eu
root=${APPDIR:-$(dirname "$(readlink -f "$0")")}
exec /usr/bin/python3 "$root/usr/lib/modrinth-linux-builder/run.py" "$@"
