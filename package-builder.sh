#!/bin/sh
set -eu

source_dir=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
output_dir=${1:?Pass an absolute output directory}
mkdir -p "$output_dir"
output_dir=$(realpath "$output_dir")
stage=$(mktemp -d)
trap 'rm -r -- "$stage"' EXIT
id=dev.jacob.ModrinthLinuxBuilder

install_payload() {
    mkdir -p "$1/patches" "$1/modrinth_linux_builder"
    install -m755 "$source_dir/run.py" "$1/run.py"
    install -m644 "$source_dir"/patches/*.patch "$1/patches/"
    install -m644 "$source_dir"/modrinth_linux_builder/*.py "$1/modrinth_linux_builder/"
}

desktop_entry() {
    sed 's|^Exec=.*|Exec=modrinth-linux-builder|' "$source_dir/Modrinth Linux Builder.desktop"
}

case ${2:-deb} in
deb)
    root="$stage/deb"
    install_payload "$root/usr/lib/modrinth-linux-builder"
    mkdir -p "$root/DEBIAN" "$root/usr/bin" "$root/usr/share/applications"
    ln -s ../lib/modrinth-linux-builder/run.py "$root/usr/bin/modrinth-linux-builder"
    desktop_entry > "$root/usr/share/applications/$id.desktop"
    printf '%s\n' 'Package: modrinth-linux-builder' 'Version: 1.1.0' \
        'Architecture: all' 'Maintainer: Modrinth Linux Builder contributors' \
        'Depends: python3 (>= 3.12), python3-gi, gir1.2-gtk-4.0, git' \
        'Description: Build patched Modrinth launcher releases for Linux' > "$root/DEBIAN/control"
    dpkg-deb --root-owner-group --build "$root" "$output_dir/modrinth-linux-builder_1.1.0_all.deb"
    ;;
flatpak)
    root="$stage/flatpak"
    install_payload "$root/files/lib/modrinth-linux-builder"
    mkdir -p "$root/files/bin" "$root/export/share/applications"
    install -m755 "$source_dir/flatpak-entry.sh" "$root/files/bin/modrinth-linux-builder"
    desktop_entry > "$root/export/share/applications/$id.desktop"
    branch=${FLATPAK_RUNTIME_BRANCH:-25.08}
    printf '%s\n' '[Application]' "name=$id" \
        "runtime=org.freedesktop.Platform/$(flatpak --default-arch)/$branch" \
        'command=modrinth-linux-builder' '[Context]' \
        'filesystems=xdg-data/modrinth-linux-builder:create;' \
        '[Session Bus Policy]' 'org.freedesktop.Flatpak=talk' > "$root/metadata"
    flatpak build-export --disable-sandbox "$stage/repo" "$root" stable
    flatpak build-bundle "$stage/repo" "$output_dir/$id.flatpak" "$id" stable
    ;;
*)
    echo 'Choose deb or flatpak.' >&2
    exit 2
    ;;
esac
