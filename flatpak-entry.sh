#!/bin/sh
set -eu

# The build runs on the host with its Rust, pnpm and system libraries.
host_data=$(flatpak-spawn --host sh -c 'printf "%s" "${XDG_DATA_HOME:-$HOME/.local/share}"')
payload="$host_data/modrinth-linux-builder/flatpak-patcher"
mkdir -p "$payload"
cp -R /app/lib/modrinth-linux-builder/. "$payload/"
exec flatpak-spawn --host --directory="$payload" python3 "$payload/run.py"
