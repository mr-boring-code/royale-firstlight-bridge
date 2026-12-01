"""Local Windows setup state and privately managed policy dependencies."""

from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
import sys
import tempfile
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING
from zipfile import ZipFile

import requests

from bridge.config import ROOT, BridgeConfig
from clashroyalebuildabot.install import MODEL_FILES, MODELS_DIR, _file_sha256

if TYPE_CHECKING:
    from threading import Event

STATE_DIR = ROOT / "debug" / "general-desktop"
PROFILE_PATH = STATE_DIR / "setup.json"
FIRSTLIGHT_REVISION = "4c82496ad5af49a3c7ea2392f26ff7bac33d9707"
FIRSTLIGHT_URL = (
    "https://codeload.github.com/Jaasssoooonnnnn/FirstLight_CR/zip/"
    + FIRSTLIGHT_REVISION
)
CHECKPOINT = Path("checkpoints/General/checkpoint-step-00000460.pt")
CHECKPOINT_SHA256 = (
    "2fb7a94fa5df0f12bd72433874487bc7d84a4efb2a6dac827d7adff0a5eef083"
)
SOURCE_FILE = Path("native_runner/training/v4/serve_policy.py")
COMPETITIVE_DATA = Path("native_runner/data/competitive")
COMPETITIVE_FILES = (
    "manifest.json",
    "card_logic.json.gz",
    "card_specs.json.gz",
    "card_support.json",
    "effects.json.gz",
    "form_evidence.json",
    "model_catalogs.json.gz",
    "projectiles.json.gz",
    "runtime.json",
)
MANAGED_SOURCE = STATE_DIR / "FirstLight_CR"
POLICY_ENV = STATE_DIR / "policy-env"
STEPS = (
    ("vision", "画面识别模型"),
    ("firstlight", "FirstLight 环境与 General 权重"),
    ("compatibility", "FirstLight 策略兼容"),
    ("inference", "实际推理"),
    ("adb", "MuMu 实例与 ADB"),
    ("android", "Android 12L（SDK 32）"),
    ("game", "皇室战争"),
    ("capture", "游戏画面"),
    ("deck", "核对八张出战卡牌"),
    ("lobby", "识别大厅与 Battle 按钮"),
)


@dataclass
class SetupOptions:
    root: Path
    device: str = "cuda"
    serial: str = ""
    managed: bool = False
    complete: bool = False
    instance_id: str = ""
    model_source: Path | None = None
    download_models: bool = False
    install_policy: bool = False

    @classmethod
    def load(cls, baseline: BridgeConfig) -> SetupOptions:
        if PROFILE_PATH.is_file():
            raw = json.loads(PROFILE_PATH.read_text(encoding="utf-8"))
            return cls(
                Path(raw["root"]),
                raw["device"],
                raw["serial"],
                raw["managed"],
                raw["complete"],
                raw.get("instance_id", ""),
            )
        root = baseline.firstlight_root
        if not (root / SOURCE_FILE).is_file() and MANAGED_SOURCE.is_dir():
            root = MANAGED_SOURCE
        return cls(root, device=baseline.device)

    def save(self) -> None:
        data = asdict(self)
        data["root"] = str(self.root)
        del data["model_source"]
        del data["download_models"]
        del data["install_policy"]
        PROFILE_PATH.parent.mkdir(parents=True, exist_ok=True)
        pending = PROFILE_PATH.with_suffix(".tmp")
        pending.write_text(json.dumps(data, indent=2), encoding="utf-8")
        pending.replace(PROFILE_PATH)

    def apply(self, baseline: BridgeConfig) -> BridgeConfig:
        return replace(
            baseline,
            firstlight_root=self.root,
            checkpoint=self.root / CHECKPOINT,
            device=self.device,
        )


def import_models(source: Path) -> None:
    destination = Path(MODELS_DIR)
    for name, expected in MODEL_FILES.items():
        if _file_sha256(source / name) != expected:
            raise ValueError(f"所选文件夹的模型缺失或校验失败：{name}")
    destination.mkdir(parents=True, exist_ok=True)
    for name, expected in MODEL_FILES.items():
        target = destination / name
        if _file_sha256(target) != expected:
            temporary = target.with_suffix(target.suffix + ".tmp")
            shutil.copyfile(source / name, temporary)
            if _file_sha256(temporary) != expected:
                temporary.unlink()
                raise ValueError(f"复制时模型内容发生变化：{name}")
            temporary.replace(target)


def verify_source(root: Path) -> None:
    if not (root / SOURCE_FILE).is_file():
        raise FileNotFoundError(
            "找不到 FirstLight 源码。请选择解压后的 FirstLight 文件夹。"
        )
    for name in COMPETITIVE_FILES:
        if not (root / COMPETITIVE_DATA / name).is_file():
            raise FileNotFoundError(
                f"FirstLight 的策略数据不完整：{name}。请选择完整目录或下载固定版本。"
            )
    weight = root / CHECKPOINT
    if not weight.is_file():
        raise FileNotFoundError(
            "找不到 General 权重。可下载固定版本或选择完整目录。"
        )
    with weight.open("rb") as file:
        digest = hashlib.file_digest(file, "sha256").hexdigest()
    if digest != CHECKPOINT_SHA256:
        raise ValueError("General 权重校验失败。请使用固定版本的完整权重。")


def fetch_firstlight(shutdown: Event) -> Path:
    if MANAGED_SOURCE.exists():
        verify_source(MANAGED_SOURCE)
        return MANAGED_SOURCE
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=STATE_DIR) as folder:
        temporary = Path(folder)
        archive = temporary / "firstlight.zip"
        with requests.get(
            FIRSTLIGHT_URL, stream=True, timeout=(15, 45)
        ) as response:
            response.raise_for_status()
            with archive.open("wb") as output:
                for chunk in response.iter_content(chunk_size=1024 * 1024):
                    if shutdown.is_set():
                        raise InterruptedError("已取消 FirstLight 下载。")
                    output.write(chunk)
        extracted = temporary / "source"
        with ZipFile(archive) as package:
            for member in package.infolist():
                relative = Path(*Path(member.filename).parts[1:])
                parts = relative.parts
                if (
                    member.is_dir()
                    or not parts
                    or ".." in parts
                    or relative.anchor
                ):
                    continue
                if parts[0] != "native_runner" and relative not in {
                    CHECKPOINT,
                    Path("LICENSE"),
                    Path("NOTICE"),
                }:
                    continue
                # Only Python policy/runtime assets are needed from native_runner.
                if (
                    parts[0] == "native_runner"
                    and relative.parent != COMPETITIVE_DATA
                    and relative.suffix
                    not in {
                        ".py",
                        ".json",
                        ".csv",
                        ".npy",
                        ".npz",
                        ".txt",
                        ".yaml",
                        ".yml",
                    }
                ):
                    continue
                target = extracted / relative
                target.parent.mkdir(parents=True, exist_ok=True)
                with (
                    package.open(member) as source,
                    target.open("wb") as output,
                ):
                    shutil.copyfileobj(source, output)
        verify_source(extracted)
        extracted.replace(MANAGED_SOURCE)
    return MANAGED_SOURCE


def policy_python(options: SetupOptions) -> Path:
    managed = POLICY_ENV / options.device / "Scripts/python.exe"
    if options.device == "cpu" and not managed.is_file() and options.managed:
        managed = POLICY_ENV / "cuda/Scripts/python.exe"
    if options.managed or (
        managed.is_file()
        and not (options.root / ".venv/Scripts/python.exe").is_file()
    ):
        interpreter = managed
    else:
        interpreter = options.root / ".venv/Scripts/python.exe"
    if not interpreter.is_file():
        raise FileNotFoundError(
            "这份 FirstLight 没有可用的 Python 环境。请选择已有环境或安装私有依赖。"
        )
    return interpreter


def install_policy_environment(device: str, shutdown: Event) -> None:
    destination = POLICY_ENV / device
    destination.parent.mkdir(parents=True, exist_ok=True)
    python = Path(sys.base_prefix) / "python.exe"
    if not python.is_file():
        raise FileNotFoundError(
            "缺少启动器附带的 Python 3.12。请重新解压玩家版。"
        )

    def run(args: list[str | Path]) -> None:
        # Use the local process log. The venv is private to this player copy.
        process = subprocess.Popen(args, cwd=STATE_DIR)
        while process.poll() is None:
            if shutdown.wait(0.25):
                subprocess.run(
                    ["taskkill.exe", "/PID", str(process.pid), "/T", "/F"],
                    check=False,
                    capture_output=True,
                    timeout=10,
                )
                process.wait(timeout=10)
                raise InterruptedError("已取消 FirstLight 环境安装。")
        if process.returncode:
            raise RuntimeError(
                "FirstLight 依赖安装失败。请查看本地日志后重试。"
            )

    interpreter = destination / "Scripts/python.exe"
    if (
        not interpreter.is_file()
        or not (destination / "Lib/site-packages/pip").is_dir()
    ):
        run([python, "-I", "-m", "venv", destination])
    pip = [
        interpreter,
        "-I",
        "-m",
        "pip",
        "--isolated",
        "--disable-pip-version-check",
        "--no-cache-dir",
    ]
    index = "cu124" if device == "cuda" else "cpu"
    run(
        [
            *pip,
            "install",
            "--index-url",
            f"https://download.pytorch.org/whl/{index}",
            "torch==2.5.1",
        ]
    )
    run(
        [
            *pip,
            "install",
            "--index-url",
            "https://pypi.org/simple",
            "numpy==2.1.2",
            "orjson==3.10.16",
            "pillow==11.0.0",
            "safetensors==0.4.5",
            "pyarrow==19.0.0",
            "sc-compression==0.6.5",
            "zstandard==0.25.0",
            "tzdata",
        ]
    )
