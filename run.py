#!/usr/bin/env python3
from pathlib import Path

from modrinth_linux_builder.app import run


if __name__ == "__main__":
    raise SystemExit(run(Path(__file__).resolve().parent / "patches" / "tauri3-chromium.patch"))

