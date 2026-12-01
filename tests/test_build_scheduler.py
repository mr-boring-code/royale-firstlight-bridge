import json
import subprocess
import sys
from pathlib import Path
from unittest.mock import Mock

import pytest

from tools import build_scheduler


def test_copies_library_reported_by_cargo(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    name = "_scheduler.dll" if sys.platform == "win32" else "lib_scheduler.so"
    target = tmp_path / "build/rust"
    stale = target / "release" / name
    current = target / "host-triple/release" / name
    for path, contents in ((stale, b"old"), (current, b"new")):
        path.parent.mkdir(parents=True)
        path.write_bytes(contents)
    (tmp_path / "bridge").mkdir()
    message = {
        "reason": "compiler-artifact",
        "manifest_path": str(tmp_path / "native/scheduler/Cargo.toml"),
        "target": {"crate_types": ["cdylib"]},
        "filenames": [str(current)],
    }
    run = Mock(
        return_value=subprocess.CompletedProcess(
            [], 0, stdout=json.dumps(message)
        )
    )
    monkeypatch.setattr(build_scheduler, "ROOT", tmp_path)
    monkeypatch.setattr(subprocess, "run", run)
    assert build_scheduler.build_scheduler().read_bytes() == b"new"
    assert "--message-format=json-render-diagnostics" in run.call_args.args[0]
