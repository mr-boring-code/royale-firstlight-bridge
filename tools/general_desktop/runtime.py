"""Run the installed General model behind the desktop window."""

from __future__ import annotations

import json
import logging
import os
import socket
import subprocess
import time
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, replace
from functools import partial
from pathlib import Path
from queue import Empty, Queue
from threading import Event, Lock, Thread
from typing import TYPE_CHECKING, Any
from unittest.mock import patch

import cv2
import numpy as np
from loguru import logger

import clashroyalebuildabot.bot.controller as controller_module
import clashroyalebuildabot.detectors.state_reader as state_reader_module
from bridge.config import ROOT as REPO
from bridge.config import BridgeConfig
from bridge.policy import PolicyBridge
from bridge.runner import _python_for, validate
from clashroyalebuildabot.actions import actions_for_deck
from clashroyalebuildabot.api.schemas import (
    ActionsOut,
    PlayIn,
    PlayOut,
    StateOut,
    meta,
)
from clashroyalebuildabot.bot.bot import (
    Bot,
    FrameCallback,
    ObservationCallback,
)
from clashroyalebuildabot.bot.controller import BotController, BotStatus
from clashroyalebuildabot.bot.plays import Play
from clashroyalebuildabot.config import Config, load_config
from clashroyalebuildabot.constants.device_screen import (
    DISPLAY_HEIGHT,
    DISPLAY_WIDTH,
    TILE_HEIGHT,
    TILE_WIDTH,
)
from clashroyalebuildabot.constants.paths import ADB_PATH
from clashroyalebuildabot.constants.screenshot import (
    SCREENSHOT_HEIGHT,
    SCREENSHOT_WIDTH,
)
from clashroyalebuildabot.detectors.screen_detector import (
    CALIBRATED_BUTTON_LIMIT,
    CALIBRATION_PATH,
    ScreenDetector,
    load_calibration,
)
from clashroyalebuildabot.emulator import (
    Emulator,
    ScreencapScreen,
    decode_screencap,
    parse_wm_size,
)
from clashroyalebuildabot.game.cards import Card, Cards
from clashroyalebuildabot.game.screens import ScreenName
from clashroyalebuildabot.install import (
    install_models,
    models_installed,
    models_up_to_date,
)
from clashroyalebuildabot.jpeg_screen import (
    NO_NEW_IMAGE,
    Frame,
    ScreenServerError,
)
from clashroyalebuildabot.utils.image import resize
from tools.start_general import warm_general

from .deck import DeckError, load_ids, save_ids, validated_settings
from .deck_screen import read_deck_png
from .first_run import (
    SetupOptions,
    fetch_firstlight,
    import_models,
    install_policy_environment,
    policy_python,
    verify_source,
)

if TYPE_CHECKING:
    from collections.abc import (
        Callable,
        Collection,
        Generator,
        Iterable,
        Mapping,
        Sequence,
    )

    from clashroyalebuildabot.actions.generic.action import Action
    from clashroyalebuildabot.bot.policy import Policy
    from clashroyalebuildabot.game.state import State

HOST = "127.0.0.1"
STATE_DIR = REPO / "debug" / "general-desktop"
DECK_PATH = STATE_DIR / "deck.json"
MUMU_MANAGER = (
    Path(os.environ.get("PROGRAMFILES", "C:/Program Files"))
    / "Netease/MuMu/nx_main/MuMuManager.exe"
)
GAME_PACKAGE = "com.supercell.clashroyale"
GAME_ACTIVITY = f"{GAME_PACKAGE}/com.supercell.titan.GameApp"
RESULT_SCREENS = {ScreenName.END_OF_GAME, ScreenName.BYPASS_END_OF_GAME}
ENDED_PHASES = {"finished", "finished_existing", "lobby_after"}
DECK_READABLE_PHASES = {"waiting", "ready", "matching"}
SIZE = SCREENSHOT_WIDTH, SCREENSHOT_HEIGHT
type DeckSettings = tuple[list[Card], Config, BridgeConfig]


class Shutdown(Exception):
    pass


class PolicyRejected(DeckError):
    pass


class DesktopPolicy:
    """Use the existing NDJSON transport with deadlines and cancellable reads."""

    def __init__(
        self, config: BridgeConfig, shutdown: Event, python: Path | None = None
    ) -> None:
        self.shutdown = shutdown
        self.timeout = config.request_timeout
        self.responses = Queue()
        self.building_offsets: dict[int, tuple[float, float]] = {}
        self.process = subprocess.Popen(
            [
                str(python)
                if python is not None
                else _python_for(config.firstlight_root),
                "-B",
                "-u",
                str(Path(__file__).with_name("policy_service.py")),
                str(config.checkpoint),
                config.device,
            ],
            cwd=config.firstlight_root,
            env={
                **os.environ,
                "PYTHONPATH": str(config.firstlight_root),
                "PYTHONNOUSERSITE": "1",
            },
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            text=True,
            encoding="utf-8",
        )
        assert self.process.stdin is not None
        assert self.process.stdout is not None
        self.stdin = self.process.stdin
        self.stdout = self.process.stdout
        self.reader = Thread(target=self._read, daemon=True)
        self.reader.start()

    def _read(self) -> None:
        try:
            for line in self.stdout:
                self.responses.put(line)
        finally:
            self.responses.put(None)

    def request(
        self, payload: Mapping[str, Any], *, timeout: float | None = None
    ) -> dict[str, Any]:
        if self.shutdown.is_set():
            raise Shutdown()
        self.stdin.write(json.dumps(payload) + "\n")
        self.stdin.flush()
        deadline = time.monotonic() + (
            timeout if timeout is not None else self.timeout
        )
        while not self.shutdown.is_set():
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise RuntimeError(f"General 响应超时（{payload['op']}）。")
            try:
                line = self.responses.get(timeout=min(0.1, remaining))
            except Empty:
                continue
            if line is None:
                raise RuntimeError("FirstLight 策略服务提前退出。")
            response = json.loads(line)
            if not response["ok"]:
                raise PolicyRejected(
                    f"FirstLight 拒绝了请求：{response['error']}"
                )
            return response
        raise Shutdown()

    def close(self) -> None:
        try:
            self.stdin.close()
        except BrokenPipeError:
            logger.debug("FirstLight closed its input before shutdown.")
        finally:
            try:
                self.process.wait(timeout=10)
            except subprocess.TimeoutExpired as error:
                # A Windows venv executable starts another Python process.
                # Terminating only the redirector can leave CUDA running.
                result = subprocess.run(
                    [
                        "taskkill.exe",
                        "/PID",
                        str(self.process.pid),
                        "/T",
                        "/F",
                    ],
                    capture_output=True,
                    timeout=8,
                    check=False,
                )
                if result.returncode and self.process.poll() is None:
                    raise RuntimeError(
                        f"无法结束 General 的进程树（PID {self.process.pid}）。"
                    ) from error
                self.process.wait(timeout=8)
            finally:
                self.reader.join(timeout=2)
                if not self.reader.is_alive():
                    self.stdout.close()


def adb_executable() -> Path:
    installed = Path(ADB_PATH)
    bundled = MUMU_MANAGER.with_name("adb.exe")
    if installed.is_file():
        return installed
    if not bundled.is_file():
        raise FileNotFoundError(
            "找不到 ADB。请安装并打开 Windows 版 MuMu 12L。"
        )
    return bundled


def adb(*args: str, check: bool = True) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(
        [adb_executable(), *args],
        capture_output=True,
        check=check,
        timeout=10,
    )


def target(device: str, *args: str, check: bool = True) -> str:
    return adb("-s", device, *args, check=check).stdout.decode("utf-8").strip()


def port_open(port: int) -> bool:
    with socket.socket() as probe:
        probe.settimeout(0.2)
        return probe.connect_ex((HOST, port)) == 0


@contextmanager
def dedicated_adb(shutdown: Event) -> Generator[None]:
    executable = adb_executable()
    with socket.socket() as reservation:
        reservation.bind((HOST, 0))
        port = reservation.getsockname()[1]
    process = subprocess.Popen(
        [executable, "-L", f"tcp:{port}", "nodaemon", "server"],
        stdout=subprocess.DEVNULL,
    )
    try:
        deadline = time.monotonic() + 8
        while not port_open(port):
            if shutdown.wait(0.1):
                raise Shutdown()
            if process.poll() is not None or time.monotonic() >= deadline:
                raise RuntimeError("General 的专用 ADB 未能启动。")
        with patch.dict(os.environ, ADB_SERVER_SOCKET=f"tcp:{HOST}:{port}"):
            yield
    finally:
        if process.poll() is None:
            process.terminate()
            process.wait(timeout=8)


@dataclass(frozen=True)
class MuMuInstance:
    index: str
    name: str
    version: str
    address: str
    running: bool

    @property
    def suitable(self) -> bool:
        return self.version.split(".")[0] == "12"


def mumu_address(status: dict[str, Any]) -> str:
    if status.get("adb_host_ip") == HOST and status.get("adb_port"):
        return f"{HOST}:{status['adb_port']}"
    return ""


class MuMu:
    def __init__(self, device: str, index: str | None = None) -> None:
        self.device = device
        self.index = index
        self.owned = False
        self.pid = None

    @staticmethod
    def info(index: str) -> dict[str, Any]:
        status = json.loads(
            subprocess.check_output(
                [str(MUMU_MANAGER), "info", "-v", index],
                encoding="utf-8",
                timeout=12,
            )
        )
        return status.get(index, status)

    @classmethod
    def discover(cls) -> list[MuMuInstance]:
        if not MUMU_MANAGER.is_file():
            raise FileNotFoundError(
                "找不到 MuMu 实例管理器。请安装并打开 MuMu 12L。"
            )
        statuses = cls.info("all")
        if "index" in statuses:
            statuses = {statuses["index"]: statuses}
        return [
            MuMuInstance(
                str(index),
                str(status["name"]),
                str(status["android_version"]),
                mumu_address(status),
                bool(status["is_android_started"]),
            )
            for index, status in statuses.items()
        ]

    def connect(self) -> None:
        if ":" in self.device:
            adb("connect", self.device, check=False)

    def prepare(self, shutdown: Event, halt_game: Event) -> bool:
        def cancelled() -> bool:
            return shutdown.is_set() or halt_game.is_set()

        if cancelled():
            return False
        assert self.index is not None
        status = self.info(self.index)
        if not status["is_process_started"]:
            if cancelled():
                return False
            self.owned = True
            subprocess.run(
                [str(MUMU_MANAGER), "control", "-v", self.index, "launch"],
                check=True,
                timeout=30,
            )
        deadline = time.monotonic() + 75
        while not cancelled():
            status = self.info(self.index)
            if (
                self.owned
                and self.pid is None
                and status["is_process_started"]
            ):
                self.pid = status["pid"]
            self.device = mumu_address(status)
            if self.device:
                self.connect()
                if (
                    target(self.device, "get-state", check=False) == "device"
                    and target(
                        self.device,
                        "shell",
                        "getprop",
                        "sys.boot_completed",
                        check=False,
                    )
                    == "1"
                ):
                    break
            if time.monotonic() >= deadline:
                raise RuntimeError("MuMu 未启动完成，或实例未启用 ADB。")
            shutdown.wait(1)
        if cancelled():
            return False
        if self.owned and self.pid is None:
            assert self.index is not None
            self.pid = self.info(self.index)["pid"]
        return not cancelled()

    def close(self) -> None:
        if self.owned:
            assert self.index is not None
            current = self.info(self.index)
            if current["is_process_started"] and (
                self.pid is None or current["pid"] == self.pid
            ):
                subprocess.run(
                    [
                        str(MUMU_MANAGER),
                        "control",
                        "-v",
                        self.index,
                        "shutdown",
                    ],
                    check=True,
                    timeout=30,
                )
                deadline = time.monotonic() + 15
                while time.monotonic() < deadline:
                    status = self.info(self.index)
                    if (
                        not status["is_process_started"]
                        or status["pid"] != current["pid"]
                    ):
                        return
                    time.sleep(0.5)
                raise RuntimeError(
                    "MuMu 已收到关闭命令，但在等待时间内仍未退出。"
                )


class NativeScreencap(ScreencapScreen):
    """Read the existing display without triggering an Android resize."""

    def __init__(self, serial: str, width: int, height: int) -> None:
        super().__init__(serial)
        self.width, self.height = width, height

    def frame(self) -> Frame:
        if self._closed.is_set():
            return Frame(None, time.monotonic(), NO_NEW_IMAGE)
        try:
            raw = adb("-s", self.device_serial, "exec-out", "screencap").stdout
            image = decode_screencap(raw, self.width, self.height)
        except (OSError, subprocess.SubprocessError, ValueError) as error:
            self._failures += 1
            if self._failures >= 5:
                raise ScreenServerError(
                    "MuMu 连续五次未返回有效截图。"
                ) from error
            return Frame(None, time.monotonic(), NO_NEW_IMAGE)
        self._failures = 0
        return Frame(resize(image, SIZE), time.monotonic(), len(raw))


class TargetEmulator(Emulator):
    def __init__(
        self, device_serial: str, may_play: Callable[[], bool]
    ) -> None:
        self.may_play = may_play
        super().__init__(device_serial=device_serial, frame_source="screencap")

    def _check_adb(self) -> None:
        # The launcher established and checked its own dedicated server.
        if target(self.device_serial, "get-state") != "device":
            raise RuntimeError("专用 ADB 无法连接 MuMu。")

    def _restart_server(self) -> None:
        pass

    def _get_valid_device_serial(self) -> str:
        return self.device_serial

    def _set_display(self) -> None:
        override, physical = parse_wm_size(
            target(self.device_serial, "shell", "wm", "size")
        )
        self.width, self.height = map(int, (override or physical).split("x"))

    def _start_screen(self) -> None:
        self.screen = NativeScreencap(
            self.device_serial, self.width, self.height
        )

    def _run_command(self, command: list[str]) -> str:
        return target(self.device_serial, *command)

    def _start_input_shell(self) -> subprocess.Popen:
        return subprocess.Popen(
            [adb_executable(), "-s", self.device_serial, "shell", "-T"],
            cwd=REPO,
            stdin=subprocess.PIPE,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )

    def tap_sequence(self, points: Sequence[tuple[float, float]]) -> None:
        if self.may_play():
            super().tap_sequence(
                [
                    (
                        x * self.width / DISPLAY_WIDTH,
                        y * self.height / DISPLAY_HEIGHT,
                    )
                    for x, y in points
                ]
            )


class ManualMenuBot(Bot):
    def __init__(
        self,
        *,
        actions: Sequence[type[Action]],
        config: Config,
        bridge_config: BridgeConfig,
        may_play: Callable[[], bool],
        building_offsets: dict[int, tuple[float, float]],
        on_frame: FrameCallback | None = None,
        on_observation: ObservationCallback | None = None,
        policy: Policy | None = None,
    ) -> None:
        if (
            tuple(action.CARD.id_ for action in actions)
            != bridge_config.own_deck
        ):
            raise RuntimeError("BuildABot 与 FirstLight 的卡组顺序不一致。")
        self.building_offsets = building_offsets
        device = TargetEmulator(config.adb.device_serial, may_play)
        try:
            super().__init__(
                actions,
                config,
                device=device,
                on_frame=on_frame,
                on_observation=on_observation,
                policy=policy,
            )
        except BaseException:
            device.close()
            raise

    def _click_screen(self, name: ScreenName) -> None:
        pass

    def play(self, play: Play) -> None:
        # External plays are validated against this observation's hand by Bot.
        assert self.observation is not None
        card = self.observation.state.cards[play.hand_index + 1]
        assert card is not None
        offset_x, offset_y = self.building_offsets.get(card.id_, (0.0, 0.0))
        x, y = self._get_tile_centre(play.tile_x, play.tile_y)
        self.emulator.tap_sequence(
            [
                self._get_card_centre(play.hand_index),
                (x + offset_x * TILE_WIDTH, y - offset_y * TILE_HEIGHT),
            ]
        )

    def compute_state(self) -> State | None:
        state = super().compute_state()
        return state if self._fresh_frame else None


class BattleGate:
    """Arm on fresh lobby observations, then allow at most one battle."""

    def __init__(self, emit: Callable[[str, Any], None]) -> None:
        self.emit = emit
        self.phase = "waiting"
        self.armed = False
        self.lobby_frames = 0
        self.lock = Lock()

    def observe(self, screen: ScreenName) -> None:
        with self.lock:
            self._observe(screen)

    def _observe(self, screen: ScreenName) -> None:
        if self.phase in ENDED_PHASES | {"reading_deck", "reconfiguring"}:
            return
        if self.phase == "playing":
            if screen in RESULT_SCREENS:
                self.set_phase("finished")
            elif screen == ScreenName.LOBBY:
                self.set_phase("lobby_after")
            return
        if screen == ScreenName.LOBBY:
            self.lobby_frames += 1
            if self.lobby_frames >= 2:
                self.armed = True
                self.set_phase("ready")
        else:
            self.lobby_frames = 0
            if screen == ScreenName.IN_GAME:
                self.set_phase("playing" if self.armed else "spectating")
            elif screen in RESULT_SCREENS:
                self.armed = False
                self.set_phase(
                    "finished_existing"
                    if self.phase == "spectating"
                    else "waiting"
                )
            elif self.phase != "spectating":
                self.set_phase("matching" if self.armed else "waiting")

    def set_phase(self, value: str) -> None:
        if self.phase != value:
            self.phase = value
            self.emit("phase", value)

    def begin_deck_read(self) -> None:
        with self.lock:
            if self.phase not in DECK_READABLE_PHASES:
                raise DeckError(
                    "当前正在对局，请等结算或停止 General 后再读取。"
                )
            self.armed = False
            self.lobby_frames = 0
            self.set_phase("reading_deck")

    def end_deck_read(self) -> None:
        with self.lock:
            if self.phase == "reading_deck":
                self.set_phase("waiting")

    def begin_swap(self, from_screen: bool = False) -> None:
        with self.lock:
            required_phase = "reading_deck" if from_screen else "ready"
            if self.phase != required_phase:
                raise DeckError("画面已离开大厅。请在停止后重新导入。")
            self.phase = "reconfiguring"

    def cancel_swap(self) -> None:
        with self.lock:
            if self.phase == "reconfiguring":
                self.armed = False
                self.lobby_frames = 0
                self.set_phase("waiting")


class LocalPlayClient:
    def __init__(
        self, controller: BotController, may_play: Callable[[], bool]
    ) -> None:
        self.controller = controller
        self.may_play = may_play

    def play(self, **payload: int | float | None) -> dict[str, Any]:
        if not self.may_play():
            raise RuntimeError("当前对局没有启用 General 出牌。")
        request = PlayIn.model_validate(payload)
        result = self.controller.submit_play(
            Play(request.hand_index, request.tile_x, request.tile_y),
            frame=request.frame,
            max_age=request.max_age,
            expected_card_id=request.expected_card_id,
        )
        return PlayOut.of(result).model_dump(mode="json")


def require_models() -> None:
    if not models_installed():
        raise RuntimeError("本机 BuildABot 的画面识别模型不完整。")


def base_settings() -> tuple[Config, BridgeConfig]:
    config = load_config()
    config.bot.policy = "external"
    config.bot.auto_start_game = False
    config.bot.load_deck = False
    config.adb.frame_source = "screencap"
    config.visuals.show_images = True
    config.visuals.save_images = False
    config.visuals.save_labels = False
    return config, BridgeConfig.from_json(REPO / "bridge/config.json")


def prepare_policy(
    policy: DesktopPolicy, bridge: BridgeConfig, semantics: dict[str, Any]
) -> set[int]:
    catalog = policy.request({"op": "catalog"}, timeout=150)
    policy.building_offsets = {
        int(card_id): (offset[0], offset[1])
        for card_id, offset in catalog["building_offsets"].items()
    }
    by_id = {card.id_: card for card in Cards.all()}
    metadata = meta(
        [by_id[card_id] for card_id in bridge.own_deck], "external"
    ).model_dump(mode="json")
    original_timeout = policy.timeout
    policy.timeout = max(original_timeout, 120)
    try:
        warm_general(policy, bridge, semantics, metadata)
    finally:
        policy.timeout = original_timeout
    return set(catalog["cards"])


def confirm_policy_deck(policy: DesktopPolicy, bridge: BridgeConfig) -> None:
    response = policy.request(
        {
            "op": "validate_deck",
            "episode": bridge.episode("desktop-validation"),
        },
        timeout=30,
    )
    if response["deck"] != list(bridge.own_deck):
        raise DeckError("FirstLight 无法按分享顺序加载这套卡组。")


def check_offline() -> None:
    require_models()
    config, bridge = base_settings()
    policy = DesktopPolicy(bridge, Event())
    try:
        catalog = prepare_policy(policy, bridge, validate(bridge))
        configured = tuple(
            action.CARD.id_ for action in actions_for_deck(config.bot.deck)
        )
        ids = load_ids(DECK_PATH, configured)
        _, _, selected = validated_settings(ids, config, bridge, catalog)
        confirm_policy_deck(policy, selected)
    finally:
        policy.close()
    print(
        "Desktop launcher check passed: General inference and the configured deck."
    )


def read_game_deck(device: str) -> tuple[int, ...]:
    try:
        data = adb("-s", device, "exec-out", "screencap", "-p").stdout
    except (OSError, subprocess.SubprocessError) as error:
        raise DeckError(
            "暂时读不到 MuMu 画面。请确认游戏已打开，再重试。"
        ) from error
    return read_deck_png(data)


def capture_game(device: str) -> np.ndarray:
    raw = adb("-s", device, "exec-out", "screencap", "-p").stdout
    if not raw.startswith(b"\x89PNG\r\n\x1a\n"):
        raise RuntimeError("ADB 没有返回有效的 PNG 截图。")
    decoded = cv2.imdecode(
        np.frombuffer(raw, dtype=np.uint8), cv2.IMREAD_COLOR
    )
    if (
        decoded is None
        or not 0.50 < decoded.shape[1] / decoded.shape[0] < 0.62
    ):
        raise RuntimeError("截图无法读取或不是竖屏。请让 MuMu 保持竖屏。")
    return resize(cv2.cvtColor(decoded, cv2.COLOR_BGR2RGB), SIZE)


def save_lobby_button(button: np.ndarray) -> None:
    calibration = load_calibration()
    calibration["desktop_battle"] = button.tobytes().hex()
    pending = CALIBRATION_PATH.with_suffix(".tmp")
    pending.write_text(json.dumps(calibration, indent=2), encoding="utf-8")
    pending.replace(CALIBRATION_PATH)


class Runtime:
    def __init__(
        self,
        emit: Callable[[str, Any], None],
        display: Callable[[np.ndarray | None], None],
        options: SetupOptions | None = None,
    ) -> None:
        self.emit, self.display = emit, display
        self.options = options
        self.step = None
        self.shutdown = Event()
        self.halt_game = Event()
        self.commands = Queue()
        self.thread = Thread(target=self.run)

    def run(self) -> None:
        try:
            self.work()
        except (Shutdown, InterruptedError):
            pass
        except Exception as error:
            logger.exception("General desktop runtime")
            if self.step is not None:
                self.emit("check", (self.step, "error", str(error)))
            self.emit("error", f"General 启动或运行失败。\n{error}")
        finally:
            self.emit("closed", None)

    def checking(self, name: str, detail: str) -> None:
        self.step = name
        self.emit("check", (name, "running", detail))

    def checked(self, detail: str) -> None:
        self.emit("check", (self.step, "ok", detail))
        self.step = None

    def choose_device(self, options: SetupOptions) -> MuMuInstance:
        self.checking("adb", "正在查找本机 MuMu 实例。")
        instances = MuMu.discover()
        self.emit("instances", instances)
        if options.complete:
            for instance in instances:
                if instance.suitable and (
                    instance.index == options.instance_id
                    or (
                        not options.instance_id
                        and instance.address == options.serial
                    )
                ):
                    return instance
        running = {
            instance.index: instance
            for instance in instances
            if instance.running and instance.suitable and instance.address
        }
        if len(running) == 1:
            return next(iter(running.values()))
        if not running:
            raise RuntimeError(
                "请先打开一个已启用 ADB 的 Android 12L 实例，再重试连接。"
            )
        self.emit("phase", "choose_device")
        while not self.shutdown.is_set() and not self.halt_game.is_set():
            try:
                command, value = self.commands.get(timeout=0.1)
            except Empty:
                continue
            if command == "choose_device" and value in running:
                return running[value]
        raise Shutdown()

    def connect_read_only(
        self, mumu: MuMu, *, reopen: bool = False
    ) -> np.ndarray:
        self.checking("adb", f"正在只读连接 {mumu.device}。")
        mumu.connect()
        if target(mumu.device, "get-state", check=False) != "device":
            raise RuntimeError(
                f"ADB 无法连接 {mumu.device}。请检查 MuMu 的 ADB 开关与实例端口。"
            )
        self.checked(mumu.device)
        self.checking("android", "正在读取 Android SDK。")
        sdk = target(mumu.device, "shell", "getprop", "ro.build.version.sdk")
        if sdk != "32":
            raise RuntimeError(
                f"需要 Android 12L（SDK 32），当前为 SDK {sdk}。"
            )
        self.checked("Android 12L · SDK 32")
        self.checking("game", "正在查看前台应用。")
        if not target(
            mumu.device, "shell", "pm", "path", GAME_PACKAGE, check=False
        ).startswith("package:"):
            raise RuntimeError("所选 MuMu 实例中找不到皇室战争。")

        def foreground() -> bool:
            activities = target(
                mumu.device, "shell", "dumpsys", "activity", "activities"
            )
            return any(
                "topResumedActivity=" in line and GAME_PACKAGE in line
                for line in activities.splitlines()
            )

        if not foreground():
            if not reopen:
                raise RuntimeError(
                    "请在所选 MuMu 实例打开皇室战争，再点「重试检查」。"
                )
            launch = target(
                mumu.device, "shell", "am", "start", "-n", GAME_ACTIVITY
            )
            if "Error" in launch:
                raise RuntimeError(f"无法打开皇室战争：{launch}")
            deadline = time.monotonic() + 20
            while not foreground():
                if self.shutdown.wait(0.5):
                    raise Shutdown()
                if time.monotonic() >= deadline:
                    raise RuntimeError(
                        "游戏尚未显示在前台。请在 MuMu 打开游戏并重试。"
                    )
        self.checked("游戏安装且在前台")
        self.checking("capture", "正在读取一帧竖屏画面。")
        image = capture_game(mumu.device)
        self.checked("已读取游戏画面")
        return image

    def work(self) -> None:
        self.emit("phase", "loading")
        config, defaults = base_settings()
        options = self.options or SetupOptions.load(defaults)
        self.checking("vision", "正在核对识别模型文件。")
        if not models_up_to_date():
            if options.model_source is not None:
                import_models(options.model_source)
            elif not options.download_models:
                raise RuntimeError(
                    "已缓存的画面识别模型不完整。请点「下载识别模型」。"
                )
            else:
                install_models(
                    base_url="https://huggingface.co/PBatch23888/clashroyale/resolve/main"
                )
        require_models()
        ScreenDetector()
        self.checked("模型校验通过")

        self.checking(
            "firstlight",
            "正在核对 FirstLight 源码、General 权重和 Python 环境。",
        )
        if options.install_policy:
            try:
                verify_source(options.root)
            except (FileNotFoundError, ValueError):
                options.root = fetch_firstlight(self.shutdown)
                self.emit("options", replace(options))
            install_policy_environment(options.device, self.shutdown)
            options.managed = True
            self.emit("options", replace(options))
        else:
            verify_source(options.root)
        interpreter = policy_python(options)
        baseline = options.apply(defaults)
        semantics = validate(baseline)
        with ExitStack() as stack:
            policy = DesktopPolicy(baseline, self.shutdown, interpreter)
            stack.callback(policy.close)
            environment = policy.request({"op": "environment"}, timeout=90)
            self.checked(
                f"General 权重校验通过 · PyTorch {environment['torch']}"
            )
            self.checking(
                "compatibility", "正在检查策略服务协议和 force_act。"
            )
            policy.request({"op": "compatibility"}, timeout=30)
            self.checked("策略协议支持 force_act")
            self.checking(
                "inference", f"正在用 {options.device.upper()} 执行离线推理。"
            )
            catalog = prepare_policy(policy, baseline, semantics)
            self.checked(f"{options.device.upper()} 实际推理通过")
            self.emit("catalog", catalog)
            self.emit("phase", "connecting")
            self.checking("adb", "正在启动专用 ADB 服务。")
            stack.enter_context(dedicated_adb(self.shutdown))
            selected = self.choose_device(options)
            saved = options.complete and (
                selected.index == options.instance_id
                or (
                    not options.instance_id
                    and selected.address == options.serial
                )
            )
            options.complete = saved
            options.instance_id = selected.index
            mumu = MuMu(selected.address, selected.index)
            if saved and not selected.running:
                stack.callback(mumu.close)
                if not mumu.prepare(self.shutdown, self.halt_game):
                    return
            options.serial = mumu.device
            config.adb.device_serial = options.serial
            self.emit("device", options.serial)
            self.emit("options", replace(options))
            image = self.connect_read_only(mumu, reopen=saved)
            configured = tuple(
                action.CARD.id_ for action in actions_for_deck(config.bot.deck)
            )
            current = None
            if options.complete:
                try:
                    ids = (
                        load_ids(DECK_PATH, configured)
                        if DECK_PATH.is_file()
                        else ()
                    )
                    current = validated_settings(
                        ids, config, baseline, catalog
                    )
                    confirm_policy_deck(policy, current[2])
                except (ValueError, OSError) as error:
                    current = None
                    self.emit("notice", str(error))
            while not self.shutdown.is_set():
                current = self.preflight(
                    image, current, policy, config, baseline, catalog
                )
                if (
                    current is not None
                    and not self.halt_game.is_set()
                    and not self.shutdown.is_set()
                ):
                    options.complete = True
                    options.save()
                    self.emit("options", replace(options))
                    while (
                        not self.shutdown.is_set()
                        and not self.halt_game.is_set()
                    ):
                        applied = self.session(
                            current,
                            policy,
                            semantics,
                            config,
                            baseline,
                            catalog,
                        )
                        if applied is None:
                            break
                        current = applied
                while not self.shutdown.is_set():
                    try:
                        command, value = self.commands.get(timeout=0.1)
                    except Empty:
                        continue
                    if command == "read_deck":
                        self.preview_visible_deck(config, baseline, catalog)
                    elif command in {"apply", "apply_seen"}:
                        applied = self.apply_deck(
                            value,
                            policy,
                            config,
                            baseline,
                            catalog,
                            from_screen=command == "apply_seen",
                        )
                        if applied is not None:
                            current = applied
                    elif command == "start":
                        image = self.connect_read_only(mumu)
                        break

    def preflight(
        self,
        image: np.ndarray,
        current: DeckSettings | None,
        policy: DesktopPolicy,
        config: Config,
        baseline: BridgeConfig,
        catalog: Collection[int],
    ) -> DeckSettings | None:
        self.display(image)
        if current is None:
            self.checking("deck", "请在游戏打开 Decks 页，完整显示八张牌。")
            self.emit("phase", "setup_deck")
        else:
            self.emit("deck", current[0])
            self.checking("deck", "正在确认已保存的卡组。")
            self.checked("八张已确认的出战牌")
        detector = ScreenDetector()
        consecutive = 0
        candidate = None
        phase = None
        previous_screen = None
        if current is not None:
            self.checking("lobby", "请回到显示 Battle 按钮的大厅。")
        while not self.shutdown.is_set() and not self.halt_game.is_set():
            try:
                command, value = self.commands.get(timeout=0.25)
            except Empty:
                command, value = "", ()
            if command == "read_deck":
                self.preview_visible_deck(config, baseline, catalog)
            elif command == "apply_seen":
                applied = self.apply_deck(
                    value, policy, config, baseline, catalog, from_screen=True
                )
                if applied is not None:
                    current = applied
                    self.checked("已核对并保存八张牌")
                    self.checking("lobby", "请回到显示 Battle 按钮的大厅。")
            elif command == "calibrate" and current is not None:
                observed = capture_game(config.adb.device_serial)
                candidate = detector.lobby_calibration(observed)
                if candidate is None:
                    self.emit(
                        "import_rejected",
                        "未找到已选战斗页与金色 Battle 按钮。请回到大厅后重试。",
                    )
                else:
                    self.emit("lobby_preview", observed)
            elif command == "confirm_lobby" and candidate is not None:
                observed = capture_game(config.adb.device_serial)
                second = detector.lobby_calibration(observed)
                if (
                    second is None
                    or float(
                        np.abs(candidate.astype(np.float32) - second).mean()
                    )
                    >= CALIBRATED_BUTTON_LIMIT
                ):
                    self.emit(
                        "import_rejected",
                        "预览之后画面已经变化。请重新预览 Battle 按钮。",
                    )
                else:
                    save_lobby_button(candidate)
                    detector = ScreenDetector()
                    self.emit("calibrated", None)
                candidate = None
            elif command == "cancel_lobby":
                candidate = None
            image = capture_game(config.adb.device_serial)
            self.display(image)
            if current is None:
                continue
            screen = detector.run(image)
            if screen != previous_screen and screen == ScreenName.UNKNOWN:
                self.emit(
                    "check",
                    (
                        "lobby",
                        "waiting",
                        "未识别到大厅。请回到 Battle 页，必要时校准按钮。",
                    ),
                )
            previous_screen = screen
            if screen == ScreenName.LOBBY and candidate is None:
                consecutive += 1
                if consecutive == 2:
                    self.checked("连续两次识别到大厅与 Battle 按钮")
                    return current
            else:
                consecutive = 0
            next_phase = (
                "spectating" if screen == ScreenName.IN_GAME else "setup_lobby"
            )
            if next_phase != phase:
                self.emit("phase", next_phase)
                phase = next_phase
        if not self.shutdown.is_set():
            self.step = None
            self.emit("phase", "stopped")
        return current

    def preview_visible_deck(
        self,
        config: Config,
        baseline: BridgeConfig,
        catalog: Collection[int],
        gate: BattleGate | None = None,
    ) -> None:
        try:
            if gate is not None:
                gate.begin_deck_read()
            ids = read_game_deck(config.adb.device_serial)
            cards, _, _ = validated_settings(ids, config, baseline, catalog)
        except DeckError as error:
            if gate is not None:
                gate.end_deck_read()
            self.emit("import_rejected", str(error))
        else:
            self.emit("deck_preview", cards)

    def apply_deck(
        self,
        ids: Iterable[int],
        policy: DesktopPolicy,
        config: Config,
        baseline: BridgeConfig,
        catalog: Collection[int],
        gate: BattleGate | None = None,
        from_screen: bool = False,
    ) -> DeckSettings | None:
        try:
            if gate is not None:
                gate.begin_swap(from_screen=from_screen)
            updated = validated_settings(ids, config, baseline, catalog)
            confirm_policy_deck(policy, updated[2])
            if from_screen and read_game_deck(
                config.adb.device_serial
            ) != tuple(ids):
                raise DeckError("游戏里的卡组已变化，请重新读取并核对八张牌。")
            save_ids(DECK_PATH, ids)
        except (DeckError, OSError) as error:
            if gate is not None:
                gate.cancel_swap()
                if from_screen:
                    gate.end_deck_read()
            logger.warning("Deck import rejected: {}", error)
            self.emit("import_rejected", f"卡组未保存。\n{error}")
            return None
        self.emit("deck", updated[0])
        self.emit(
            "notice", "八张牌已保存。BuildABot 和 FirstLight 使用同一顺序。"
        )
        return updated

    def session(
        self,
        current: DeckSettings,
        policy: DesktopPolicy,
        semantics: dict[str, Any],
        base_config: Config,
        baseline: BridgeConfig,
        catalog: Collection[int],
    ) -> DeckSettings | None:
        cards, config, bridge_config = current
        gate = BattleGate(self.emit)
        self.display(None)
        self.emit("phase", "waiting")

        def may_play() -> bool:
            return (
                gate.phase == "playing"
                and not self.halt_game.is_set()
                and not self.shutdown.is_set()
            )

        def frame_listener(frame: np.ndarray) -> None:
            if gate.phase not in ENDED_PHASES:
                self.display(frame)

        controller = BotController(config)
        controller.add_frame_listener(frame_listener)
        controller.add_observation_listener(
            lambda obs: gate.observe(obs.state.screen)
        )
        bridge = PolicyBridge(
            bridge_config,
            semantics,
            LocalPlayClient(controller, may_play),
            policy,
        )
        metadata = meta(cards, "external").model_dump(mode="json")
        build_bot = partial(
            ManualMenuBot,
            bridge_config=bridge_config,
            may_play=may_play,
            building_offsets=policy.building_offsets,
        )
        with (
            patch.object(controller_module, "Bot", build_bot),
            patch.object(state_reader_module, "ensure_models", require_models),
        ):
            controller.start()
            last_frame = None
            try:
                while (
                    not self.shutdown.is_set() and not self.halt_game.is_set()
                ):
                    if gate.phase in ENDED_PHASES:
                        break
                    if controller.status == BotStatus.STOPPED:
                        raise RuntimeError("BuildABot 的画面读取已中止。")
                    try:
                        command, value = self.commands.get_nowait()
                    except Empty:
                        pass
                    else:
                        if command == "read_deck":
                            self.preview_visible_deck(
                                base_config, baseline, catalog, gate
                            )
                        elif command == "cancel_deck_read":
                            gate.end_deck_read()
                        elif command in {"apply", "apply_seen"}:
                            updated = self.apply_deck(
                                value,
                                policy,
                                base_config,
                                baseline,
                                catalog,
                                gate=gate,
                                from_screen=command == "apply_seen",
                            )
                            if updated is not None:
                                return updated
                    observation = controller.observation
                    if (
                        may_play()
                        and observation is not None
                        and observation.frame != last_frame
                    ):
                        last_frame = observation.frame
                        state = StateOut.of(observation).model_dump(
                            mode="json"
                        )
                        legal = (
                            ActionsOut.legal_cards(observation.state)
                            if observation.state.screen == ScreenName.IN_GAME
                            else []
                        )
                        blocked = (
                            "play_pending"
                            if observation.pending
                            else (None if legal else "no_affordable_card")
                        )
                        actions = ActionsOut(
                            frame=last_frame, blocked_by=blocked, cards=legal
                        ).model_dump(mode="json")
                        for result in bridge.step(state, metadata, actions):
                            logging.getLogger(__name__).info(
                                "General play: %s", result
                            )
                    self.shutdown.wait(0.08)
            finally:
                controller.close(timeout=14)
            if not self.shutdown.is_set():
                bridge.close()
        if self.halt_game.is_set():
            self.emit("phase", "stopped")
        return None
