from __future__ import annotations

import threading
import time
from pathlib import Path

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import GLib, Gtk  # noqa: E402

from .core import BuildCancelled, BuilderError, LinuxBuilder, Release

BUILDER_ID = "dev.jacob.ModrinthLinuxBuilder"


class BuilderWindow(Gtk.ApplicationWindow):
    PACKAGE_MODES = ("desktop", "appimage")

    def __init__(self, application: Gtk.Application, builder: LinuxBuilder) -> None:
        super().__init__(application=application, title="Modrinth Linux Builder")
        self.set_icon_name(BUILDER_ID)
        self.builder = builder
        self.release: Release | None = None
        self.set_default_size(760, 690)
        self.set_size_request(620, 460)

        header = Gtk.HeaderBar()
        header.set_show_title_buttons(True)
        self.set_titlebar(header)

        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=18)
        root.set_margin_top(26)
        root.set_margin_bottom(26)
        root.set_margin_start(30)
        root.set_margin_end(30)
        page = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER)
        page.set_child(root)
        self.set_child(page)

        heading = Gtk.Label(label="Build the Modrinth App for Linux")
        heading.add_css_class("title-1")
        heading.set_xalign(0)
        root.append(heading)

        description = Gtk.Label(
            label=(
                "Downloads the latest stable source, applies the Linux Chromium compatibility "
                "patch, and builds it locally. Existing working builds are kept safe."
            )
        )
        description.set_wrap(True)
        description.set_xalign(0)
        description.add_css_class("dim-label")
        root.append(description)

        version_grid = Gtk.Grid(column_spacing=18, row_spacing=8)
        version_grid.add_css_class("card")
        root.append(version_grid)

        latest_title = Gtk.Label(label="Latest stable source")
        latest_title.set_xalign(0)
        latest_title.add_css_class("dim-label")
        self.latest_value = Gtk.Label(label="Checking…")
        self.latest_value.set_xalign(0)
        self.latest_value.add_css_class("heading")
        version_grid.attach(latest_title, 0, 0, 1, 1)
        version_grid.attach(self.latest_value, 0, 1, 1, 1)

        installed_title = Gtk.Label(label="Installed build")
        installed_title.set_xalign(0)
        installed_title.add_css_class("dim-label")
        self.installed_value = Gtk.Label(label="None")
        self.installed_value.set_xalign(0)
        self.installed_value.add_css_class("heading")
        version_grid.attach(installed_title, 1, 0, 1, 1)
        version_grid.attach(self.installed_value, 1, 1, 1, 1)

        self.status = Gtk.Label(label="Ready")
        self.status.set_xalign(0)
        self.status.set_wrap(True)
        root.append(self.status)

        self.progress = Gtk.ProgressBar()
        self.progress.set_visible(False)
        root.append(self.progress)
        self.estimate = Gtk.Label(xalign=0)
        root.append(self.estimate)
        self.build_started: float | None = None

        buttons = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        root.append(buttons)

        self.check_button = Gtk.Button(label="Check for updates")
        self.check_button.connect("clicked", self.on_check)
        buttons.append(self.check_button)

        self.build_button = Gtk.Button(label="Build latest")
        self.build_button.add_css_class("suggested-action")
        self.build_button.set_sensitive(False)
        self.build_button.connect("clicked", self.on_build)
        buttons.append(self.build_button)

        self.launch_button = Gtk.Button(label="Launch")
        self.launch_button.connect("clicked", self.on_launch)
        buttons.append(self.launch_button)

        backup_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        root.append(backup_row)
        self.backup_choice = Gtk.DropDown()
        backup_row.append(self.backup_choice)
        self.backup_button = Gtk.Button(label="Launch backup")
        self.backup_button.connect("clicked", self.on_launch_backup)
        backup_row.append(self.backup_button)

        self.folder_button = Gtk.Button(label="Open build folder")
        self.folder_button.connect("clicked", self.on_open_folder)
        buttons.append(self.folder_button)

        self.cancel_button = Gtk.Button(label="Cancel")
        self.cancel_button.add_css_class("destructive-action")
        self.cancel_button.set_visible(False)
        self.cancel_button.connect("clicked", self.on_cancel)
        buttons.append(self.cancel_button)

        root.append(Gtk.Separator())
        extras_heading = Gtk.Label(label="Extras", xalign=0)
        extras_heading.add_css_class("title-3")
        root.append(extras_heading)

        self.self_hosting = Gtk.CheckButton(label="Include self-hosted servers (experimental)")
        self.self_hosting.set_sensitive(False)
        root.append(self.self_hosting)

        package_separator = Gtk.Separator(orientation=Gtk.Orientation.HORIZONTAL)
        root.append(package_separator)

        package_heading = Gtk.Label(label="Install or package")
        package_heading.add_css_class("title-3")
        package_heading.set_xalign(0)
        root.append(package_heading)

        package_description = Gtk.Label(
            label=(
                "Add it to the application menu or create a portable AppImage. "
                "Packaging keeps the original build available."
            )
        )
        package_description.set_wrap(True)
        package_description.set_xalign(0)
        package_description.add_css_class("dim-label")
        root.append(package_description)

        package_buttons = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        root.append(package_buttons)

        self.package_choice = Gtk.DropDown.new_from_strings(
            [
                "Application menu (current user)",
                "Portable AppImage",
            ]
        )
        self.package_choice.set_selected(0)
        package_buttons.append(self.package_choice)

        self.package_button = Gtk.Button(label="Install / create")
        self.package_button.add_css_class("suggested-action")
        self.package_button.connect("clicked", self.on_package)
        package_buttons.append(self.package_button)

        self.packages_folder_button = Gtk.Button(label="Open packages folder")
        self.packages_folder_button.connect("clicked", self.on_open_packages_folder)
        package_buttons.append(self.packages_folder_button)

        details = Gtk.Expander(label="Build details")
        details.set_vexpand(True)
        root.append(details)

        scroller = Gtk.ScrolledWindow()
        scroller.set_min_content_height(180)
        scroller.set_vexpand(True)
        details.set_child(scroller)

        self.log_buffer = Gtk.TextBuffer()
        log_view = Gtk.TextView(buffer=self.log_buffer)
        log_view.set_editable(False)
        log_view.set_cursor_visible(False)
        log_view.set_monospace(True)
        log_view.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
        scroller.set_child(log_view)

        self._refresh_installed()
        GLib.idle_add(self._start_check)

    def _set_busy(self, busy: bool) -> None:
        self.check_button.set_sensitive(not busy)
        self.build_button.set_sensitive(
            not busy and self.release is not None and self.builder.patch_for(self.release.tag) is not None
        )
        self.backup_button.set_sensitive(not busy and bool(self.backup_builds))
        self.self_hosting.set_sensitive(
            not busy and self.release is not None
            and self.builder.self_hosting_patch(self.release.tag) is not None
        )
        self.launch_button.set_sensitive(not busy and self.builder.installed_build() is not None)
        self.folder_button.set_sensitive(not busy and self.builder.installed_build() is not None)
        self.package_choice.set_sensitive(not busy and self.builder.installed_build() is not None)
        self.package_button.set_sensitive(not busy and self.builder.installed_build() is not None)
        self.packages_folder_button.set_sensitive(not busy)
        self.cancel_button.set_visible(busy)
        self.progress.set_visible(busy)
        if busy:
            self.progress.pulse()
            GLib.timeout_add(120, self._pulse)

    def _pulse(self) -> bool:
        if not self.progress.get_visible():
            return False
        self.progress.pulse()
        if self.build_started is not None:
            elapsed = int(time.monotonic() - self.build_started)
            estimate = self.builder.estimated_build_seconds()
            message = f"Elapsed {elapsed // 60}m {elapsed % 60:02d}s"
            if estimate is None:
                message += " · Estimate available after the first successful build"
            elif estimate > elapsed:
                message += f" · About {max(1, (estimate - elapsed + 59) // 60)} min remaining"
            else:
                message += " · Running longer than the last build"
            self.estimate.set_text(message)
        return True

    def _refresh_installed(self) -> None:
        self.backup_builds = self.builder.backups()
        self.backup_choice.set_model(Gtk.StringList.new([
            f"{build.tag} ({build.patch_digest[:10]})" for build in self.backup_builds
        ]))
        self.backup_button.set_sensitive(bool(self.backup_builds))
        installed = self.builder.installed_build()
        self.installed_value.set_text(installed.tag if installed else "None")
        self.launch_button.set_sensitive(installed is not None)
        self.folder_button.set_sensitive(installed is not None)
        self.package_choice.set_sensitive(installed is not None)
        self.package_button.set_sensitive(installed is not None)

    def _append_log(self, message: str) -> bool:
        end = self.log_buffer.get_end_iter()
        self.log_buffer.insert(end, message + "\n")
        return False

    def _set_status(self, message: str) -> bool:
        self.status.set_text(message)
        return False

    def _start_check(self) -> bool:
        self.on_check()
        return False

    def on_check(self, _button: Gtk.Button | None = None) -> None:
        self._set_busy(True)
        self.status.set_text("Checking GitHub for the latest stable release…")

        def work() -> None:
            try:
                release = self.builder.latest_release()
                GLib.idle_add(self._check_finished, release, None)
            except Exception as error:
                GLib.idle_add(self._check_finished, None, error)

        threading.Thread(target=work, daemon=True).start()

    def _check_finished(self, release: Release | None, error: Exception | None) -> bool:
        self._set_busy(False)
        if error is not None:
            self.latest_value.set_text("Unavailable")
            self.status.set_text(str(error))
            return False
        assert release is not None
        self.release = release
        self.latest_value.set_text(release.tag)
        installed = self.builder.installed_build()
        if self.builder.patch_for(release.tag) is None:
            self.status.set_text(f"No patch available for {release.tag} yet. You can keep using your installed build.")
        elif installed and installed.tag == release.tag:
            self.status.set_text(f"{release.tag} is already built and ready to launch.")
        else:
            self.status.set_text(f"{release.tag} is available to build.")
        self._set_busy(False)
        return False

    def on_build(self, _button: Gtk.Button) -> None:
        if self.release is None:
            return
        release = self.release
        self_hosting = self.self_hosting.get_active() and self.self_hosting.get_sensitive()
        self.build_started = time.monotonic()
        self.log_buffer.set_text("")
        self._set_busy(True)

        def status(message: str) -> None:
            GLib.idle_add(self._set_status, message)

        def log(message: str) -> None:
            GLib.idle_add(self._append_log, message)

        def work() -> None:
            try:
                self.builder.build(release, status, log, self_hosting=self_hosting)
                GLib.idle_add(self._build_finished, None)
            except Exception as error:
                GLib.idle_add(self._build_finished, error)

        threading.Thread(target=work, daemon=True).start()

    def _build_finished(self, error: Exception | None) -> bool:
        self.build_started = None
        self.estimate.set_text("")
        self._set_busy(False)
        self._refresh_installed()
        if error is None:
            self.status.set_text("Build complete. The launcher is ready.")
        elif isinstance(error, BuildCancelled):
            self.status.set_text("Build cancelled. Your previous working build was kept.")
        else:
            self.status.set_text(str(error))
            self._append_log(f"ERROR: {error}")
        return False

    def on_cancel(self, _button: Gtk.Button) -> None:
        self.status.set_text("Cancelling…")
        self.builder.cancel()

    def on_launch(self, _button: Gtk.Button) -> None:
        try:
            self.builder.launch()
            self.status.set_text("Launcher started.")
        except BuilderError as error:
            self.status.set_text(str(error))

    def on_launch_backup(self, _button: Gtk.Button) -> None:
        selected = self.backup_choice.get_selected()
        if selected < len(self.backup_builds):
            try:
                self.builder.launch(self.backup_builds[selected])
                self.status.set_text(f"Started backup {self.backup_builds[selected].tag}.")
            except (OSError, BuilderError) as error:
                self.status.set_text(str(error))

    def on_open_folder(self, _button: Gtk.Button) -> None:
        try:
            self.builder.open_build_folder()
        except BuilderError as error:
            self.status.set_text(str(error))

    def on_package(self, _button: Gtk.Button) -> None:
        selected = self.package_choice.get_selected()
        if selected >= len(self.PACKAGE_MODES):
            return
        mode = self.PACKAGE_MODES[selected]
        self.log_buffer.set_text("")
        self._set_busy(True)

        def status(message: str) -> None:
            GLib.idle_add(self._set_status, message)

        def log(message: str) -> None:
            GLib.idle_add(self._append_log, message)

        def work() -> None:
            try:
                result = self.builder.package(mode, status, log)
                GLib.idle_add(self._package_finished, mode, result, None)
            except Exception as error:
                GLib.idle_add(self._package_finished, mode, None, error)

        threading.Thread(target=work, daemon=True).start()

    def _package_finished(
        self,
        mode: str,
        result: Path | None,
        error: Exception | None,
    ) -> bool:
        self._set_busy(False)
        if error is None:
            if mode == "desktop":
                self.status.set_text("Installed in your application menu.")
            else:
                self.status.set_text(f"AppImage created: {result}")
        elif isinstance(error, BuildCancelled):
            self.status.set_text("Packaging cancelled. The completed build was not changed.")
        else:
            self.status.set_text(str(error))
            self._append_log(f"ERROR: {error}")
        return False

    def on_open_packages_folder(self, _button: Gtk.Button) -> None:
        try:
            self.builder.open_packages_folder()
        except BuilderError as error:
            self.status.set_text(str(error))


class BuilderApplication(Gtk.Application):
    def __init__(self, builder: LinuxBuilder) -> None:
        super().__init__(application_id=BUILDER_ID)
        self.builder = builder

    def do_activate(self) -> None:
        window = self.props.active_window
        if window is None:
            window = BuilderWindow(self, self.builder)
            Gtk.IconTheme.get_for_display(window.get_display()).add_search_path(
                str(self.builder.patch_file.parent.parent)
            )
        window.present()


def run(patch_file: Path, data_dir: Path | None = None) -> int:
    application = BuilderApplication(LinuxBuilder(patch_file, data_dir))
    return application.run(None)

