from __future__ import annotations

import hashlib
import json
import os
import platform
import re
import selectors
import shlex
import shutil
import signal
import subprocess
import tarfile
import tempfile
import threading
import time
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Sequence


UPSTREAM_REPOSITORY = "https://github.com/modrinth/code.git"
LATEST_RELEASE_API = "https://api.github.com/repos/modrinth/code/releases/latest"
APPIMAGE_RUNTIME_API = (
    "https://api.github.com/repos/AppImage/type2-runtime/releases/tags/continuous"
)
STABLE_TAG = re.compile(r"^v\d+\.\d+\.\d+$")
NODE_VERSION = re.compile(r"(?:>=|\^|~)?\s*(\d+\.\d+\.\d+)")
APP_ID = "dev.jacob.ModrinthChromium"
CEF_RUNTIME_FILES = (
    "CREDITS.html",
    "chrome-sandbox",
    "chrome_100_percent.pak",
    "chrome_200_percent.pak",
    "icudtl.dat",
    "libcef.so",
    "libvk_swiftshader.so",
    "libvulkan.so.1",
    "resources.pak",
    "v8_context_snapshot.bin",
    "vk_swiftshader_icd.json",
)
CEF_RUNTIME_DIRECTORIES = ("locales",)


class BuilderError(RuntimeError):
    pass


class BuildCancelled(BuilderError):
    pass


@dataclass(frozen=True)
class Release:
    tag: str
    page_url: str


@dataclass(frozen=True)
class InstalledBuild:
    tag: str
    source_dir: Path
    binary: Path
    patch_digest: str


LogCallback = Callable[[str], None]
StatusCallback = Callable[[str], None]


def default_data_dir() -> Path:
    data_home = os.environ.get("XDG_DATA_HOME")
    base = Path(data_home) if data_home else Path.home() / ".local" / "share"
    return base / "modrinth-linux-builder"


def parse_release(payload: dict[str, object]) -> Release:
    tag = payload.get("tag_name")
    page_url = payload.get("html_url")
    if payload.get("draft") or payload.get("prerelease"):
        raise BuilderError("GitHub did not return a stable release.")
    if not isinstance(tag, str) or not STABLE_TAG.fullmatch(tag):
        raise BuilderError(f"Unexpected stable release tag: {tag!r}")
    if not isinstance(page_url, str):
        raise BuilderError("The release page URL is missing.")
    return Release(tag=tag, page_url=page_url)


def patch_digest(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as patch_file:
        for block in iter(lambda: patch_file.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def required_node_version(package_file: Path) -> str:
    try:
        package = json.loads(package_file.read_text(encoding="utf-8"))
        requirement = package["engines"]["node"]
    except (OSError, KeyError, TypeError, ValueError) as error:
        raise BuilderError("The source does not declare a usable Node.js version.") from error
    if not isinstance(requirement, str):
        raise BuilderError("The source has an invalid Node.js version requirement.")
    match = NODE_VERSION.search(requirement)
    if match is None:
        raise BuilderError(f"Unsupported Node.js version requirement: {requirement}")
    return match.group(1)


class LinuxBuilder:
    def __init__(self, patch_file: Path, data_dir: Path | None = None) -> None:
        self.patch_file = patch_file.resolve()
        appimage = os.environ.get("APPIMAGE")
        self.entry_point = Path(appimage) if appimage else self.patch_file.parent.parent / "run.py"
        self.data_dir = (data_dir or default_data_dir()).resolve()
        self.sources_dir = self.data_dir / "sources"
        self.logs_dir = self.data_dir / "logs"
        self.state_file = self.data_dir / "installed.json"
        self._cancel = threading.Event()
        self._process_lock = threading.Lock()
        self._process: subprocess.Popen[str] | None = None

    def prerequisites(self) -> list[str]:
        problems: list[str] = []
        if platform.system() != "Linux":
            problems.append("This builder only supports Linux.")
        if not self.patch_file.is_file():
            problems.append(f"The bundled patch is missing: {self.patch_file}")
        for command in ("git", "pnpm", "cargo"):
            if shutil.which(command) is None:
                problems.append(f"Required command not found: {command}")
        return problems

    def latest_release(self) -> Release:
        request = urllib.request.Request(
            LATEST_RELEASE_API,
            headers={
                "Accept": "application/vnd.github+json",
                "User-Agent": "modrinth-linux-builder/1.0",
                "X-GitHub-Api-Version": "2022-11-28",
            },
        )
        try:
            with urllib.request.urlopen(request, timeout=20) as response:
                payload = json.load(response)
        except Exception as error:
            raise BuilderError(f"Could not check the latest Modrinth release: {error}") from error
        if not isinstance(payload, dict):
            raise BuilderError("GitHub returned an unexpected release response.")
        return parse_release(payload)

    def installed_build(self) -> InstalledBuild | None:
        try:
            payload = json.loads(self.state_file.read_text(encoding="utf-8"))
            source_dir = Path(payload["source_dir"])
            binary = Path(payload["binary"])
            installed = InstalledBuild(
                tag=payload["tag"],
                source_dir=source_dir,
                binary=binary,
                patch_digest=payload["patch_digest"],
            )
        except (OSError, KeyError, TypeError, ValueError):
            return None
        if not source_dir.is_dir() or not binary.is_file():
            return None
        return installed

    def cancel(self) -> None:
        self._cancel.set()
        with self._process_lock:
            process = self._process
        if process is not None and process.poll() is None:
            try:
                os.killpg(process.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass

    def patch_for(self, tag: str) -> Path | None:
        if not STABLE_TAG.fullmatch(tag):
            return None
        exact = self.patch_file.with_name(f"tauri3-chromium-{tag}.patch")
        candidate = self.patch_file if tag == "v0.24.0" and not exact.is_file() else exact
        return candidate if candidate.is_file() else None

    def backups(self) -> list[InstalledBuild]:
        current = self.installed_build()
        builds = []
        for folder in self.sources_dir.glob("v*"):
            tag, _, digest = folder.name.partition("-")
            binary = folder / "target/release/theseus_gui"
            if (not folder.is_symlink() and STABLE_TAG.fullmatch(tag)
                and re.fullmatch(r"[a-f0-9]{10}", digest) and binary.is_file()
                and (current is None or folder != current.source_dir)):
                builds.append(InstalledBuild(tag, folder, binary, digest))
        return sorted(builds, key=lambda build: build.binary.stat().st_mtime, reverse=True)

    def estimated_build_seconds(self) -> int | None:
        try:
            return int((self.data_dir / "last-build-seconds").read_text())
        except (OSError, ValueError):
            return None

    def self_hosting_patch(self, tag: str) -> Path | None:
        if not STABLE_TAG.fullmatch(tag):
            return None
        extra = self.patch_file.with_name(f"self-hosting-{tag}.patch")
        return extra if extra.is_file() else None

    def build(
        self,
        release: Release,
        on_status: StatusCallback,
        on_log: LogCallback,
        force: bool = False,
        self_hosting: bool = False,
    ) -> InstalledBuild:
        problems = self.prerequisites()
        if problems:
            raise BuilderError("\n".join(problems))

        self._cancel.clear()
        source_patch = self.patch_for(release.tag)
        if source_patch is None:
            raise BuilderError(f"No compatibility patch for {release.tag}. Your installed build is still available.")
        started = time.monotonic()
        digest = patch_digest(source_patch)
        extra = self.self_hosting_patch(release.tag) if self_hosting else None
        if self_hosting:
            if extra is None:
                raise BuilderError(f"Self-hosting is unavailable for {release.tag}.")
            digest = hashlib.sha256((digest + patch_digest(extra)).encode("ascii")).hexdigest()
        build_name = f"{release.tag}-{digest[:10]}"
        destination = self.sources_dir / build_name
        binary = destination / "target" / "release" / "theseus_gui"
        if not force and binary.is_file():
            installed = InstalledBuild(release.tag, destination, binary, digest)
            self._activate_build(installed, on_status, on_log)
            on_status(f"{release.tag} is already built")
            return installed

        self.sources_dir.mkdir(parents=True, exist_ok=True)
        self.logs_dir.mkdir(parents=True, exist_ok=True)
        staging = self.sources_dir / f".{build_name}.staging-{os.getpid()}"
        if staging.exists():
            shutil.rmtree(staging)

        log_path = self.logs_dir / f"build-{release.tag}-{time.strftime('%Y%m%d-%H%M%S')}.log"

        def logged(message: str) -> None:
            on_log(message)
            with log_path.open("a", encoding="utf-8") as log_file:
                log_file.write(message + "\n")

        try:
            logged(f"Selected patch for {release.tag}: {source_patch.name} ({digest[:10]})")
            on_status(f"Downloading Modrinth App {release.tag}")
            self._download_source(release, staging, logged)

            on_status("Applying the Linux Chromium patch")
            try:
                self._apply_source_patch(staging, source_patch, logged)
                if extra is not None:
                    self._apply_source_patch(staging, extra, logged)
            except BuildCancelled:
                raise
            except BuilderError as error:
                raise BuilderError(
                    f"The patch does not apply cleanly to {release.tag}. "
                    f"The installed build was kept. See {log_path} for details."
                ) from error

            environment_file = staging / "packages" / "app-lib" / ".env"
            production_environment = staging / "packages" / "app-lib" / ".env.prod"
            if not production_environment.is_file():
                raise BuilderError("The upstream .env.prod file is missing.")
            shutil.copy2(production_environment, environment_file)

            node_version = required_node_version(staging / "package.json")
            on_status(f"Preparing Node.js {node_version}")
            node_bin = self._ensure_node_runtime(node_version, logged)
            build_environment = os.environ.copy()
            build_environment["PATH"] = (
                str(node_bin.parent) + os.pathsep + build_environment.get("PATH", "")
            )

            on_status("Installing pinned dependencies")
            self._run(
                ["pnpm", "install", "--frozen-lockfile"],
                staging,
                logged,
                environment=build_environment,
            )

            on_status("Preparing language data")
            self._run(
                ["pnpm", "i18n:coverage"],
                staging,
                logged,
                environment=build_environment,
            )

            on_status("Building the launcher interface")
            self._run(
                ["pnpm", "--filter", "@modrinth/app-frontend", "build"],
                staging,
                logged,
                environment=build_environment,
            )

            on_status("Building the Chromium launcher")
            self._run(
                ["cargo", "build", "--release", "-p", "theseus_gui"],
                staging,
                logged,
                environment=build_environment,
            )

            staged_binary = staging / "target" / "release" / "theseus_gui"
            staged_cef = staging / "target" / "release" / "libcef.so"
            if not staged_binary.is_file() or not staged_cef.is_file():
                raise BuilderError("The build completed without producing the expected launcher files.")

            if destination.exists():
                raise BuilderError(f"A build directory already exists at {destination}.")
            on_status("Saving the launcher and discarding build files")
            staged = InstalledBuild(release.tag, staging, staged_binary, digest)
            with tempfile.TemporaryDirectory(dir=self.sources_dir) as directory:
                payload = Path(directory) / "payload"
                self._store_runtime(staged, payload, logged)
                payload.rename(destination)
            installed = InstalledBuild(release.tag, destination, binary, digest)
            self._activate_build(installed, on_status, logged)
            try:
                (self.data_dir / "last-build-seconds").write_text(str(round(time.monotonic() - started)))
            except OSError as error:
                logged(f"Could not save build timing: {error}")
            on_status(f"Modrinth App {release.tag} is ready")
            logged(f"Build ready: {binary}")
            return installed
        except BuildCancelled:
            raise
        finally:
            if staging.exists():
                shutil.rmtree(staging, ignore_errors=True)

    def _activate_build(
        self, installed: InstalledBuild, on_status: StatusCallback, on_log: LogCallback
    ) -> None:
        self._save_installed(installed)
        shortcut = self.data_dir / "launchers" / "modrinth-chromium"
        if shortcut.is_file():
            try:
                self._install_desktop(installed, on_status, on_log)
            except (OSError, BuilderError) as error:
                on_log(f"Keeping previous builds because the desktop shortcut could not be updated: {error}")
                return

    def _download_source(
        self, release: Release, staging: Path, on_log: LogCallback
    ) -> None:
        if not STABLE_TAG.fullmatch(release.tag):
            raise BuilderError(f"Invalid stable release tag: {release.tag!r}")
        clone = [
            "clone", "--depth", "1", "--single-branch", "--branch", release.tag,
            UPSTREAM_REPOSITORY, str(staging),
        ]
        for git in (["git"], ["git", "-c", "http.version=HTTP/1.1"]):
            try:
                self._run([*git, *clone], self.sources_dir, on_log)
                return
            except BuildCancelled:
                raise
            except BuilderError as error:
                on_log(str(error))
                if staging.exists():
                    shutil.rmtree(staging)

        on_log("Git download failed twice. Trying GitHub's tagged source archive.")
        url = f"https://codeload.github.com/modrinth/code/tar.gz/refs/tags/{release.tag}"
        try:
            with tempfile.TemporaryDirectory(dir=self.sources_dir) as directory:
                temporary = Path(directory)
                archive_path = temporary / "source.tar.gz"
                request = urllib.request.Request(
                    url, headers={"User-Agent": "modrinth-linux-builder/1.0"}
                )
                with urllib.request.urlopen(request, timeout=60) as response, archive_path.open(
                    "wb"
                ) as output:
                    while block := response.read(1024 * 1024):
                        if self._cancel.is_set():
                            raise BuildCancelled("Build cancelled.")
                        output.write(block)
                with tarfile.open(archive_path, "r:gz") as archive:
                    archive.extractall(temporary, filter="data")
                roots = [entry for entry in temporary.iterdir() if entry.is_dir()]
                if len(roots) != 1 or not all(
                    (roots[0] / name).is_file() for name in ("Cargo.toml", "package.json")
                ):
                    raise BuilderError("The tagged source archive has an unexpected layout.")
                roots[0].rename(staging)
        except (OSError, tarfile.TarError) as error:
            raise BuilderError(f"Could not download {release.tag} from GitHub: {error}") from error

    def _apply_source_patch(self, staging: Path, source_patch: Path, on_log: LogCallback) -> None:
        try:
            self._run(["git", "apply", "--check", str(source_patch)], staging, on_log)
        except BuildCancelled:
            raise
        except BuilderError:
            if source_patch != self.patch_file:
                raise
            on_log("Patch context changed. Trying a three-way merge using the original source.")
            if not (staging / ".git").exists():
                self._run(["git", "init"], staging, on_log)
                self._run(["git", "add", "-f", "--all"], staging, on_log)
            self._run(
                ["git", "-c", "http.version=HTTP/1.1", "fetch", "--depth", "1", "--no-tags",
                 UPSTREAM_REPOSITORY, "refs/tags/v0.24.0"],
                staging,
                on_log,
            )
            self._run(["git", "apply", "--3way", str(source_patch)], staging, on_log)
        else:
            self._run(["git", "apply", str(source_patch)], staging, on_log)

    def launch(self, installed: InstalledBuild | None = None) -> None:
        build = installed or self.installed_build()
        if build is None:
            raise BuilderError("No completed launcher build was found.")
        release_dir = build.binary.parent
        subprocess.Popen(
            [str(build.binary)],
            cwd=release_dir,
            env={**os.environ, "MODRINTH_LINUX_BUILDER": str(self.entry_point)},
            start_new_session=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )

    def open_build_folder(self, installed: InstalledBuild | None = None) -> None:
        build = installed or self.installed_build()
        if build is None:
            raise BuilderError("No completed launcher build was found.")
        opener = shutil.which("xdg-open")
        if opener is None:
            raise BuilderError("xdg-open is not installed.")
        subprocess.Popen(
            [opener, str(build.binary.parent)],
            start_new_session=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )

    def package(
        self,
        mode: str,
        on_status: StatusCallback,
        on_log: LogCallback,
        installed: InstalledBuild | None = None,
    ) -> Path:
        build = installed or self.installed_build()
        if build is None:
            raise BuilderError("Build the launcher before packaging it.")
        self._cancel.clear()
        if mode == "desktop":
            return self._install_desktop(build, on_status, on_log)
        if mode == "appimage":
            return self._create_appimage(build, on_status, on_log)
        raise BuilderError(f"Unknown package type: {mode}")

    def open_packages_folder(self) -> None:
        packages_dir = self.data_dir / "packages"
        packages_dir.mkdir(parents=True, exist_ok=True)
        opener = shutil.which("xdg-open")
        if opener is None:
            raise BuilderError("xdg-open is not installed.")
        subprocess.Popen(
            [opener, str(packages_dir)],
            start_new_session=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )

    def _install_desktop(
        self,
        build: InstalledBuild,
        on_status: StatusCallback,
        on_log: LogCallback,
    ) -> Path:
        on_status("Installing in the application menu")
        data_home = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share"))
        applications_dir = data_home / "applications"
        icon_dir = data_home / "icons" / "hicolor" / "256x256" / "apps"
        launcher_dir = self.data_dir / "launchers"
        applications_dir.mkdir(parents=True, exist_ok=True)
        icon_dir.mkdir(parents=True, exist_ok=True)
        launcher_dir.mkdir(parents=True, exist_ok=True)

        launcher = launcher_dir / "modrinth-chromium"
        release_dir = build.binary.parent
        launcher.write_text(
            "#!/bin/sh\n"
            f"export MODRINTH_LINUX_BUILDER={shlex.quote(str(self.entry_point))}\n"
            f"cd {shlex.quote(str(release_dir))}\n"
            f"exec {shlex.quote(str(build.binary))} \"$@\"\n",
            encoding="utf-8",
        )
        launcher.chmod(0o755)

        icon = icon_dir / f"{APP_ID}.png"
        shutil.copy2(self._icon_source(build), icon)
        desktop = applications_dir / f"{APP_ID}.desktop"
        desktop.write_text(self._desktop_entry(str(launcher), APP_ID), encoding="utf-8")
        desktop.chmod(0o755)
        updater = shutil.which("update-desktop-database")
        if updater is not None:
            subprocess.run(
                [updater, str(applications_dir)],
                check=False,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        on_log(f"Desktop application installed: {desktop}")
        return desktop

    def _create_appimage(
        self,
        build: InstalledBuild,
        on_status: StatusCallback,
        on_log: LogCallback,
    ) -> Path:
        mksquashfs = shutil.which("mksquashfs")
        if mksquashfs is None:
            raise BuilderError("AppImage creation requires the squashfs-tools package.")
        packages_dir = self.data_dir / "packages"
        packages_dir.mkdir(parents=True, exist_ok=True)
        name = f"Modrinth-Chromium-{build.tag}-{platform.machine()}.AppImage"
        output = packages_dir / name
        app_dir = packages_dir / f".{name}.AppDir-{os.getpid()}"
        squashfs = packages_dir / f".{name}.squashfs-{os.getpid()}"
        temporary_output = packages_dir / f".{name}.tmp-{os.getpid()}"
        try:
            on_status("Preparing the AppImage files")
            runtime_dir = app_dir / "usr" / "lib" / "modrinth-app"
            self._copy_runtime_payload(build, runtime_dir)
            icon_name = f"{APP_ID}.png"
            shutil.copy2(self._icon_source(build), app_dir / icon_name)
            (app_dir / f"{APP_ID}.desktop").write_text(
                self._desktop_entry("AppRun", APP_ID), encoding="utf-8"
            )
            app_run = app_dir / "AppRun"
            app_run.write_text(
                "#!/bin/sh\n"
                'APPDIR="$(dirname "$(readlink -f "$0")")"\n'
                'cd "$APPDIR/usr/lib/modrinth-app"\n'
                'export LD_LIBRARY_PATH="$PWD${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"\n'
                'exec ./theseus_gui "$@"\n',
                encoding="utf-8",
            )
            app_run.chmod(0o755)

            on_status("Compressing the AppImage")
            self._run(
                [
                    mksquashfs,
                    str(app_dir),
                    str(squashfs),
                    "-noappend",
                    "-root-owned",
                    "-comp",
                    "zstd",
                ],
                packages_dir,
                on_log,
            )
            on_status("Adding the verified AppImage runtime")
            runtime = self._ensure_appimage_runtime(on_log)
            with temporary_output.open("wb") as package_file, runtime.open("rb") as runtime_file:
                shutil.copyfileobj(runtime_file, package_file)
                with squashfs.open("rb") as squash_file:
                    shutil.copyfileobj(squash_file, package_file)
            temporary_output.chmod(0o755)
            temporary_output.replace(output)
            on_log(f"AppImage created: {output}")
            return output
        finally:
            if app_dir.exists():
                shutil.rmtree(app_dir, ignore_errors=True)
            squashfs.unlink(missing_ok=True)
            temporary_output.unlink(missing_ok=True)

    def _store_runtime(
        self, build: InstalledBuild, destination: Path, on_log: LogCallback
    ) -> None:
        release_dir = destination / "target/release"
        self._copy_runtime_payload(build, release_dir)
        icon = self._icon_source(build)
        stored_icon = destination / icon.relative_to(build.source_dir)
        stored_icon.parent.mkdir(parents=True)
        shutil.copy2(icon, stored_icon)
        strip = shutil.which("strip")
        if strip:
            library = release_dir / "libcef.so"
            compact = release_dir / "libcef.stripped"
            try:
                self._run([strip, "--strip-debug", "-o", str(compact), str(library)], release_dir, on_log)
                if compact.stat().st_size < library.stat().st_size:
                    compact.chmod(library.stat().st_mode & 0o777)
                    compact.replace(library)
            except BuildCancelled:
                raise
            except (BuilderError, OSError) as error:
                on_log(f"Keeping the original Chromium library: {error}")
            finally:
                compact.unlink(missing_ok=True)

    def _copy_runtime_payload(self, build: InstalledBuild, destination: Path) -> None:
        source = build.binary.parent
        destination.mkdir(parents=True, exist_ok=True)
        shutil.copy2(build.binary, destination / "theseus_gui")
        for name in CEF_RUNTIME_FILES:
            item = source / name
            if not item.is_file():
                raise BuilderError(f"The Chromium runtime file is missing: {item}")
            shutil.copy2(item, destination / name)
        for name in CEF_RUNTIME_DIRECTORIES:
            item = source / name
            if not item.is_dir():
                raise BuilderError(f"The Chromium runtime directory is missing: {item}")
            shutil.copytree(item, destination / name, dirs_exist_ok=True)

    def _icon_source(self, build: InstalledBuild) -> Path:
        icon = build.source_dir / "apps" / "app" / "icons" / "icon.png"
        if not icon.is_file():
            raise BuilderError(f"The application icon is missing: {icon}")
        return icon

    @staticmethod
    def _desktop_entry(executable: str, icon: str) -> str:
        return (
            "[Desktop Entry]\n"
            "Type=Application\n"
            "Name=Modrinth App (Chromium)\n"
            "Comment=Launch the locally built Modrinth App with Chromium\n"
            f"Exec={executable} %U\n"
            f"Icon={icon}\n"
            "Terminal=false\n"
            "Categories=Game;\n"
            "StartupNotify=true\n"
        )

    def _ensure_appimage_runtime(self, on_log: LogCallback) -> Path:
        architecture = {
            "x86_64": "x86_64",
            "amd64": "x86_64",
            "aarch64": "aarch64",
            "arm64": "aarch64",
        }.get(platform.machine().lower())
        if architecture is None:
            raise BuilderError(f"Unsupported AppImage architecture: {platform.machine()}")
        asset_name = f"runtime-{architecture}"
        payload = json.loads(self._download_bytes(APPIMAGE_RUNTIME_API))
        assets = payload.get("assets") if isinstance(payload, dict) else None
        if not isinstance(assets, list):
            raise BuilderError("GitHub returned invalid AppImage runtime metadata.")
        asset = next(
            (item for item in assets if isinstance(item, dict) and item.get("name") == asset_name),
            None,
        )
        if asset is None:
            raise BuilderError(f"The official AppImage runtime is missing {asset_name}.")
        url = asset.get("browser_download_url")
        digest = asset.get("digest")
        if not isinstance(url, str) or not isinstance(digest, str) or not digest.startswith("sha256:"):
            raise BuilderError("The AppImage runtime does not include verifiable release metadata.")
        expected = digest.removeprefix("sha256:")
        runtimes_dir = self.data_dir / "runtimes"
        runtimes_dir.mkdir(parents=True, exist_ok=True)
        runtime = runtimes_dir / asset_name
        if runtime.is_file() and patch_digest(runtime) == expected:
            return runtime
        on_log(f"Downloading official AppImage runtime: {asset_name}")
        data = self._download_bytes(url)
        if hashlib.sha256(data).hexdigest() != expected:
            raise BuilderError("The AppImage runtime failed checksum verification.")
        temporary = runtime.with_suffix(f".tmp-{os.getpid()}")
        temporary.write_bytes(data)
        temporary.chmod(0o755)
        temporary.replace(runtime)
        on_log(f"Verified AppImage runtime: {runtime}")
        return runtime

    def _save_installed(self, installed: InstalledBuild) -> None:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        temporary = self.state_file.with_suffix(".tmp")
        temporary.write_text(
            json.dumps(
                {
                    "tag": installed.tag,
                    "source_dir": str(installed.source_dir),
                    "binary": str(installed.binary),
                    "patch_digest": installed.patch_digest,
                },
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )
        temporary.replace(self.state_file)

    def _ensure_node_runtime(self, version: str, on_log: LogCallback) -> Path:
        architecture = {
            "x86_64": "x64",
            "amd64": "x64",
            "aarch64": "arm64",
            "arm64": "arm64",
        }.get(platform.machine().lower())
        if architecture is None:
            raise BuilderError(f"Unsupported processor architecture: {platform.machine()}")

        folder_name = f"node-v{version}-linux-{architecture}"
        runtimes_dir = self.data_dir / "runtimes"
        destination = runtimes_dir / folder_name
        node_bin = destination / "bin" / "node"
        if node_bin.is_file():
            return node_bin

        runtimes_dir.mkdir(parents=True, exist_ok=True)
        archive_name = f"{folder_name}.tar.xz"
        base_url = f"https://nodejs.org/dist/v{version}"
        archive_path = runtimes_dir / f".{archive_name}.{os.getpid()}.download"
        extract_dir = runtimes_dir / f".{folder_name}.{os.getpid()}.extract"
        try:
            on_log(f"Downloading official Node.js {version} runtime")
            checksum_text = self._download_bytes(f"{base_url}/SHASUMS256.txt").decode("utf-8")
            expected = None
            for line in checksum_text.splitlines():
                fields = line.split()
                if len(fields) == 2 and fields[1] == archive_name:
                    expected = fields[0]
                    break
            if expected is None:
                raise BuilderError(f"Node.js did not publish a checksum for {archive_name}.")

            digest = hashlib.sha256()
            request = urllib.request.Request(
                f"{base_url}/{archive_name}",
                headers={"User-Agent": "modrinth-linux-builder/1.0"},
            )
            try:
                with urllib.request.urlopen(request, timeout=60) as response, archive_path.open(
                    "wb"
                ) as archive_file:
                    while block := response.read(1024 * 1024):
                        if self._cancel.is_set():
                            raise BuildCancelled("Build cancelled.")
                        archive_file.write(block)
                        digest.update(block)
            except BuildCancelled:
                raise
            except Exception as error:
                raise BuilderError(f"Could not download Node.js {version}: {error}") from error

            if digest.hexdigest() != expected:
                raise BuilderError("The downloaded Node.js archive failed checksum verification.")

            extract_dir.mkdir(parents=True, exist_ok=True)
            with tarfile.open(archive_path, mode="r:xz") as archive:
                archive.extractall(extract_dir, filter="data")
            extracted = extract_dir / folder_name
            if not (extracted / "bin" / "node").is_file():
                raise BuilderError("The downloaded Node.js archive has an unexpected layout.")
            if destination.exists():
                shutil.rmtree(destination)
            extracted.rename(destination)
            on_log(f"Verified Node.js runtime: {node_bin}")
            return node_bin
        finally:
            archive_path.unlink(missing_ok=True)
            if extract_dir.exists():
                shutil.rmtree(extract_dir, ignore_errors=True)

    def _download_bytes(self, url: str) -> bytes:
        request = urllib.request.Request(
            url,
            headers={"User-Agent": "modrinth-linux-builder/1.0"},
        )
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                return response.read()
        except Exception as error:
            raise BuilderError(f"Could not download {url}: {error}") from error

    def _run(
        self,
        command: Sequence[str],
        cwd: Path,
        on_log: LogCallback,
        environment: dict[str, str] | None = None,
    ) -> None:
        if self._cancel.is_set():
            raise BuildCancelled("Build cancelled.")
        on_log(f"$ {' '.join(command)}")
        process = subprocess.Popen(
            list(command),
            cwd=cwd,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            bufsize=1,
            start_new_session=True,
            env=environment,
        )
        with self._process_lock:
            self._process = process

        assert process.stdout is not None
        selector = selectors.DefaultSelector()
        selector.register(process.stdout, selectors.EVENT_READ)
        try:
            while process.poll() is None:
                if self._cancel.is_set():
                    try:
                        os.killpg(process.pid, signal.SIGTERM)
                    except ProcessLookupError:
                        pass
                    try:
                        process.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        try:
                            os.killpg(process.pid, signal.SIGKILL)
                        except ProcessLookupError:
                            pass
                    raise BuildCancelled("Build cancelled.")
                for key, _ in selector.select(timeout=0.25):
                    line = key.fileobj.readline()
                    if line:
                        on_log(line.rstrip())
            for line in process.stdout:
                on_log(line.rstrip())
        finally:
            selector.close()
            with self._process_lock:
                self._process = None

        if process.returncode != 0:
            raise BuilderError(
                f"Command failed with exit code {process.returncode}: {' '.join(command)}"
            )

