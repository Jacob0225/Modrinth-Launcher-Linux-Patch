# Modrinth Linux Builder

A small GTK 4 application that downloads the latest stable Modrinth App source,
applies the Linux Chromium compatibility patch, and builds the launcher locally.

Each upstream version and patch revision builds in its own source directory under:

```text
~/.local/share/modrinth-linux-builder/
```

If a future stable release conflicts with the patch, the builder stops and keeps
the last working build available.

## Run

The system needs Git, pnpm, Rust, the Tauri Linux prerequisites, GTK 4, and
PyGObject. The exact Node.js version required by each Modrinth release is
downloaded from nodejs.org, checksum-verified, and kept private to the builder.
Install the builder from the GitHub release, or run it from this checkout:

```bash
./run.py
```

The first build is large because Chromium/CEF and the Rust dependencies must be
downloaded and compiled. Build output and logs are stored separately from this
application, so replacing or updating the builder does not erase the last
working launcher.

The patch is intentionally applied only by this Linux-only builder. It is not a
cross-platform replacement for the official Modrinth App, and it does not alter
an existing official installation.

## Updating

The patched launcher's update prompt opens the builder. Use **Check for updates**,
then **Build latest** when a matching patch is available. If the Git download
fails, the builder retries with HTTP/1.1 and can fall back to the source archive.
Failed builds leave the current launcher available. Successful builds refresh the
desktop shortcut and keep prior builds under **Launch backup**. The estimate
uses the last successful build time on this machine.

New backups store only the executable, Chromium runtime, and launcher icon.
The source checkout and intermediate build files are discarded after the
runtime is saved. If `strip` is available, the builder removes Chromium's
debug sections from its saved copy to reduce disk usage further.

## Builder packages

Run `sh package-builder.sh "$PWD/dist" deb` or
`sh package-builder.sh "$PWD/dist" flatpak` from this directory. The Flatpak
uses the Freedesktop 25.08 runtime and permission to launch the builder on the host
with `flatpak-spawn --host`. Both packages need the normal host build tools and
GTK 4/PyGObject. They package the builder itself.

## Self-hosted servers (experimental)

For Modrinth App v0.25.0 or v0.25.1, tick **Include self-hosted servers** before building.
The build appears separately from the standard launcher. In Hosting, choose
an existing Minecraft Java server JAR from its server folder. The launcher
uses the system's Java, checks the folder's EULA acceptance, and gives you
start, stop, and console output. The self-hosted panel uses local server data.
For remote players, configure a playit.gg tunnel separately and save the
public address in the panel.

## Launcher installation formats

After a successful build, the application can:

- add a normal launcher to the current user's application menu;
- create a portable AppImage in the builder's `packages` folder.

The normal installation references the completed build instead of duplicating
the large Chromium runtime. AppImage creation requires `squashfs-tools`.

## Branding

This tool downloads upstream source for personal local builds. Do not distribute
the resulting modified launcher with Modrinth branding unless you have permission
from Rinth, Inc. Review the upstream `COPYING.md` before distributing a build.

