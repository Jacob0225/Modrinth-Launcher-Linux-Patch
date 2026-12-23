#!/bin/sh
set -eu

source_dir=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
output_dir=${1:?Pass an absolute output directory}
mkdir -p "$output_dir"
output_dir=$(realpath "$output_dir")
stage=$(mktemp -d)
trap 'rm -r -- "$stage"' EXIT
id=dev.jacob.ModrinthLinuxBuilder
version=1.1.0
icon="$stage/$id.png"
convert "$source_dir/$id.png" -resize 256x256 "$icon"

install_payload() {
    mkdir -p "$1/patches" "$1/modrinth_linux_builder"
    install -m755 "$source_dir/run.py" "$1/run.py"
    install -m644 "$icon" "$1/$id.png"
    install -m644 "$source_dir"/patches/*.patch "$1/patches/"
    install -m644 "$source_dir"/modrinth_linux_builder/*.py "$1/modrinth_linux_builder/"
}

desktop_entry() {
    sed -e 's|^Exec=.*|Exec=modrinth-linux-builder|' \
        -e "s|^Icon=.*|Icon=$id|" "$source_dir/Modrinth Linux Builder.desktop"
}

case ${2:-deb} in
deb)
    root="$stage/deb"
    install_payload "$root/usr/lib/modrinth-linux-builder"
    mkdir -p "$root/DEBIAN" "$root/usr/bin" "$root/usr/share/applications"
    ln -s ../lib/modrinth-linux-builder/run.py "$root/usr/bin/modrinth-linux-builder"
    desktop_entry > "$root/usr/share/applications/$id.desktop"
    install -Dm644 "$icon" "$root/usr/share/icons/hicolor/256x256/apps/$id.png"
    printf '%s\n' 'Package: modrinth-linux-builder' "Version: $version" \
        'Architecture: all' 'Maintainer: Modrinth Linux Builder contributors' \
        'Depends: python3 (>= 3.12), python3-gi, gir1.2-gtk-4.0, git' \
        'Description: Build patched Modrinth launcher releases for Linux' > "$root/DEBIAN/control"
    dpkg-deb --root-owner-group --build "$root" "$output_dir/modrinth-linux-builder_${version}_all.deb"
    ;;
flatpak)
    root="$stage/flatpak"
    install_payload "$root/files/lib/modrinth-linux-builder"
    mkdir -p "$root/files/bin" "$root/export/share/applications"
    install -m755 "$source_dir/flatpak-entry.sh" "$root/files/bin/modrinth-linux-builder"
    desktop_entry > "$root/export/share/applications/$id.desktop"
    for location in files export; do
        install -Dm644 "$icon" "$root/$location/share/icons/hicolor/256x256/apps/$id.png"
    done
    branch=${FLATPAK_RUNTIME_BRANCH:-25.08}
    printf '%s\n' '[Application]' "name=$id" \
        "runtime=org.freedesktop.Platform/$(flatpak --default-arch)/$branch" \
        'command=modrinth-linux-builder' '[Context]' \
        'filesystems=xdg-data/modrinth-linux-builder:create;' \
        '[Session Bus Policy]' 'org.freedesktop.Flatpak=talk' > "$root/metadata"
    flatpak build-export --disable-sandbox "$stage/repo" "$root" stable
    flatpak build-bundle "$stage/repo" "$output_dir/$id.flatpak" "$id" stable
    ;;
appimage)
    arch=$(uname -m)
    runtime=${APPIMAGE_RUNTIME:?Set APPIMAGE_RUNTIME to the AppImage Type 2 runtime for this architecture}
    root="$stage/AppDir"
    install_payload "$root/usr/lib/modrinth-linux-builder"
    install -m644 "$icon" "$root/$id.png"
    ln -s "$id.png" "$root/.DirIcon"
    desktop_entry > "$root/$id.desktop"
    install -m755 "$source_dir/appimage-entry.sh" "$root/AppRun"
    mksquashfs "$root" "$stage/payload.squashfs" -noappend -root-owned -comp zstd -processors 2
    output="$output_dir/Modrinth-Linux-Builder-$version-$arch.AppImage"
    cat "$runtime" "$stage/payload.squashfs" > "$output"
    chmod 755 "$output"
    ;;
*)
    echo 'Choose deb, flatpak, or appimage.' >&2
    exit 2
    ;;
esac
