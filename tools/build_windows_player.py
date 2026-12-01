"""Build a portable x64 player ZIP from a locked Windows Python 3.12 env."""

from __future__ import annotations

import argparse
import importlib.metadata
import os
import subprocess
import sys
import tomllib
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

from packaging.requirements import Requirement
from packaging.utils import canonicalize_name

ROOT = Path(__file__).resolve().parents[1]
APP_FILES = ("pyproject.toml", "LICENSE.md", "README.md", "README.zh-CN.md")
APP_DIRS = ("bridge", "clashroyalebuildabot", "media")
TOOLS = (
    "tools/start_general.py",
    "tools/general_desktop/__init__.py",
    "tools/general_desktop/__main__.py",
    "tools/general_desktop/deck.py",
    "tools/general_desktop/deck_screen.py",
    "tools/general_desktop/first_run.py",
    "tools/general_desktop/policy_service.py",
    "tools/general_desktop/runtime.py",
)


def dependencies() -> set[Path]:
    package = tomllib.loads(
        (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    )
    pending = [
        Requirement(item) for item in package["project"]["dependencies"]
    ]
    processed: set[tuple[str, str]] = set()
    files = set()
    packages = (Path(sys.prefix) / "Lib/site-packages").resolve()
    while pending:
        requirement = pending.pop()
        name = canonicalize_name(requirement.name)
        installed = importlib.metadata.distribution(name)
        if installed.version not in requirement.specifier:
            raise ValueError(
                f"{requirement} is required, found {installed.version}"
            )
        for extra in {""} | requirement.extras:
            if (name, extra) in processed:
                continue
            processed.add((name, extra))
            for line in installed.requires or ():
                child = Requirement(line)
                if child.marker is None or child.marker.evaluate(
                    {"extra": extra}
                ):
                    pending.append(child)
        for member in installed.files or ():
            path = Path(str(installed.locate_file(member))).resolve()
            if path.is_relative_to(packages) and allowed(path):
                files.add(path)
    return files


def allowed(path: Path) -> bool:
    return (
        path.is_file()
        and "__pycache__" not in path.parts
        and path.suffix not in {".pyc", ".pyo", ".log", ".pt", ".ndjson"}
    )


def build(out: Path) -> None:
    if sys.platform != "win32" or sys.version_info[:2] != (3, 12):
        raise RuntimeError(
            "Build with the locked Windows x64 Python 3.12 environment."
        )
    subprocess.run(
        [sys.executable, "-m", "tools.build_scheduler"], cwd=ROOT, check=True
    )
    runtime = Path(sys.base_prefix)
    compiler = (
        Path(os.environ["WINDIR"])
        / "Microsoft.NET/Framework64/v4.0.30319/csc.exe"
    )
    out.parent.mkdir(parents=True, exist_ok=True)
    temporary = out.with_suffix(".tmp")
    executable = out.with_name(".general-build.exe")
    try:
        subprocess.run(
            [
                compiler,
                "/nologo",
                "/target:winexe",
                "/platform:x64",
                "/reference:System.Windows.Forms.dll",
                f"/out:{executable}",
                ROOT / "tools/general_desktop/GeneralLauncher.cs",
            ],
            check=True,
        )
        with ZipFile(temporary, "w", ZIP_DEFLATED, compresslevel=5) as archive:
            archive.write(executable, "General.exe")
            for path in APP_FILES + TOOLS:
                archive.write(ROOT / path, path)
            for directory in APP_DIRS:
                for path in sorted((ROOT / directory).rglob("*")):
                    if allowed(path):
                        archive.write(path, path.relative_to(ROOT).as_posix())
            for path in sorted(runtime.iterdir()):
                if (
                    path.suffix in {".exe", ".dll"}
                    or path.name == "LICENSE.txt"
                ):
                    archive.write(path, f"runtime/{path.name}")
            for directory in ("DLLs", "Lib", "tcl"):
                for path in sorted((runtime / directory).rglob("*")):
                    relative = path.relative_to(runtime)
                    if relative.parts[:2] in {
                        ("Lib", "site-packages"),
                        ("Lib", "test"),
                    }:
                        continue
                    if allowed(path):
                        archive.write(path, f"runtime/{relative.as_posix()}")
            site = (Path(sys.prefix) / "Lib/site-packages").resolve()
            for path in sorted(dependencies()):
                archive.write(
                    path,
                    f"runtime/Lib/site-packages/{path.relative_to(site).as_posix()}",
                )
        temporary.replace(out)
    finally:
        executable.unlink(missing_ok=True)
        temporary.unlink(missing_ok=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    build(args.output.resolve())


if __name__ == "__main__":
    main()
