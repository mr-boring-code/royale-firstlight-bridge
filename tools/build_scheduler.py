"""Build the native General scheduler for the current Python platform."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def build_scheduler() -> Path:
    target = ROOT / "build" / "rust"
    subprocess.run(
        [
            "cargo",
            "build",
            "--locked",
            "--release",
            "--manifest-path",
            str(ROOT / "native/scheduler/Cargo.toml"),
            "--target-dir",
            str(target),
        ],
        env={**os.environ, "PYO3_PYTHON": sys.executable},
        check=True,
    )
    if sys.platform == "win32":
        library, module = "_scheduler.dll", "_scheduler.pyd"
    elif sys.platform.startswith("linux"):
        library, module = "lib_scheduler.so", "_scheduler.abi3.so"
    else:
        raise RuntimeError(f"Unsupported player platform: {sys.platform}")
    return Path(
        shutil.copy2(target / "release" / library, ROOT / "bridge" / module)
    )


if __name__ == "__main__":
    print(build_scheduler())
