"""Build the native General scheduler for the current Python platform."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def build_scheduler() -> Path:
    target = ROOT / "build" / "rust"
    manifest = ROOT / "native/scheduler/Cargo.toml"
    if sys.platform == "win32":
        suffix, module = ".dll", "_scheduler.pyd"
    elif sys.platform.startswith("linux"):
        suffix, module = ".so", "_scheduler.abi3.so"
    else:
        raise RuntimeError(f"Unsupported player platform: {sys.platform}")
    result = subprocess.run(
        [
            "cargo",
            "build",
            "--locked",
            "--release",
            "--message-format=json-render-diagnostics",
            "--manifest-path",
            str(manifest),
            "--target-dir",
            str(target),
        ],
        env={**os.environ, "PYO3_PYTHON": sys.executable},
        check=True,
        stdout=subprocess.PIPE,
        text=True,
        encoding="utf-8",
    )
    for line in result.stdout.splitlines():
        message = json.loads(line)
        if (
            message["reason"] == "compiler-artifact"
            and Path(message["manifest_path"]) == manifest
            and "cdylib" in message["target"]["crate_types"]
        ):
            for filename in message["filenames"]:
                if Path(filename).suffix == suffix:
                    return Path(
                        shutil.copy2(filename, ROOT / "bridge" / module)
                    )
    raise RuntimeError(
        f"Cargo did not report a scheduler {suffix} for {manifest}"
    )


if __name__ == "__main__":
    print(build_scheduler())
