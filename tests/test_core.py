import io
import json
import tarfile
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from modrinth_linux_builder.core import (
    BuilderError,
    InstalledBuild,
    LinuxBuilder,
    Release,
    parse_release,
    patch_digest,
    required_node_version,
)


class ReleaseTests(unittest.TestCase):
    def test_build_refuses_release_without_matching_patch(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            with patch.object(LinuxBuilder, "prerequisites", return_value=[]):
                builder = LinuxBuilder(root / "tauri3-chromium.patch", root)
                with patch.object(builder, "_download_source") as download:
                    with self.assertRaisesRegex(BuilderError, "No compatibility patch"):
                        builder.build(Release("v0.26.0", ""), print, print)
                download.assert_not_called()

    def test_accepts_stable_release(self) -> None:
        release = parse_release(
            {
                "tag_name": "v0.24.0",
                "html_url": "https://github.com/modrinth/code/releases/tag/v0.24.0",
                "draft": False,
                "prerelease": False,
            }
        )
        self.assertEqual(release.tag, "v0.24.0")

    def test_rejects_prerelease(self) -> None:
        with self.assertRaises(BuilderError):
            parse_release(
                {
                    "tag_name": "v0.25.0-beta.1",
                    "html_url": "https://example.invalid",
                    "draft": False,
                    "prerelease": True,
                }
            )


class SourceDownloadTests(unittest.TestCase):
    def test_archive_fallback_after_git_failures(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            builder = LinuxBuilder(root / "patch", root)
            builder.sources_dir.mkdir()
            staging = builder.sources_dir / "staging"
            payload = io.BytesIO()
            with tarfile.open(fileobj=payload, mode="w:gz") as archive:
                for name in ("Cargo.toml", "package.json"):
                    entry = tarfile.TarInfo(f"code-0.25.0/{name}")
                    entry.size = 2
                    archive.addfile(entry, io.BytesIO(b"{}"))
            payload.seek(0)
            with patch.object(builder, "_run", side_effect=BuilderError("connection lost")) as run:
                with patch("urllib.request.urlopen", return_value=payload) as download:
                    builder._download_source(Release("v0.25.0", ""), staging, lambda _: None)
            self.assertEqual(run.call_count, 2)
            self.assertIn("http.version=HTTP/1.1", run.call_args.args[0])
            self.assertTrue(download.call_args.args[0].full_url.endswith("/refs/tags/v0.25.0"))
            self.assertTrue((staging / "Cargo.toml").is_file())


class StateTests(unittest.TestCase):
    def test_activation_preserves_previous_build_for_backup(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            builder = LinuxBuilder(root / "patch", root)
            old = builder.sources_dir / "v0.24.0-aaaaaaaaaa"
            current = builder.sources_dir / "v0.25.0-bbbbbbbbbb"
            other = builder.sources_dir / "custom"
            for folder in (old, current, other):
                binary = folder / "target/release/theseus_gui"
                binary.parent.mkdir(parents=True)
                binary.touch()
            installed = InstalledBuild(
                "v0.25.0", current, current / "target/release/theseus_gui", "b" * 64
            )
            builder._activate_build(installed, lambda _: None, lambda _: None)
            self.assertEqual(builder.installed_build(), installed)
            self.assertTrue(old.exists())
            self.assertEqual([build.source_dir for build in builder.backups()], [old])
            self.assertTrue(other.exists())

    def test_reads_completed_build(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            patch = root / "change.patch"
            patch.write_text("patch", encoding="utf-8")
            source = root / "source"
            binary = source / "target" / "release" / "theseus_gui"
            binary.parent.mkdir(parents=True)
            binary.write_bytes(b"binary")
            builder = LinuxBuilder(patch, root / "data")
            builder.data_dir.mkdir(parents=True)
            builder.state_file.write_text(
                json.dumps(
                    {
                        "tag": "v0.24.0",
                        "source_dir": str(source),
                        "binary": str(binary),
                        "patch_digest": patch_digest(patch),
                    }
                ),
                encoding="utf-8",
            )
            installed = builder.installed_build()
            self.assertIsNotNone(installed)
            assert installed is not None
            self.assertEqual(installed.tag, "v0.24.0")


class NodeRuntimeTests(unittest.TestCase):
    def test_reads_exact_minimum_node_version(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            package = Path(temporary) / "package.json"
            package.write_text(
                json.dumps({"engines": {"node": ">=24.15.0"}}),
                encoding="utf-8",
            )
            self.assertEqual(required_node_version(package), "24.15.0")

    def test_rejects_missing_node_version(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            package = Path(temporary) / "package.json"
            package.write_text("{}", encoding="utf-8")
            with self.assertRaises(BuilderError):
                required_node_version(package)


if __name__ == "__main__":
    unittest.main()

