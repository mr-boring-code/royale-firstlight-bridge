"""Run the installed General model behind the desktop window."""

from __future__ import annotations

import json
import logging
import os
import socket
import subprocess
import time
from contextlib import ExitStack, contextmanager
from functools import partial
from pathlib import Path
from queue import Empty, Queue
from threading import Event, Lock, Thread
from typing import TYPE_CHECKING, Any
from unittest.mock import patch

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
from clashroyalebuildabot.emulator import (
    Emulator,
    ScreencapScreen,
    decode_screencap,
    parse_wm_size,
)
from clashroyalebuildabot.game.cards import Card, Cards
from clashroyalebuildabot.game.screens import ScreenName
from clashroyalebuildabot.install import models_installed
from clashroyalebuildabot.jpeg_screen import (
    NO_NEW_IMAGE,
    Frame,
    ScreenServerError,
)
from clashroyalebuildabot.utils.image import resize
from tools.start_general import warm_general

from .deck import DeckError, load_ids, save_ids, validated_settings
from .deck_screen import read_deck_png

if TYPE_CHECKING:
    from collections.abc import (
        Callable,
        Collection,
        Generator,
        Iterable,
        Mapping,
        Sequence,
    )

    import numpy as np

    from clashroyalebuildabot.actions.generic.action import Action
    from clashroyalebuildabot.bot.policy import Policy
    from clashroyalebuildabot.game.state import State

HOST = "127.0.0.1"
ADB_PORT = 5038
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

    def __init__(self, config: BridgeConfig, shutdown: Event) -> None:
        self.shutdown = shutdown
        self.timeout = config.request_timeout
        self.responses = Queue()
        self.building_offsets: dict[int, tuple[float, float]] = {}
        self.process = subprocess.Popen(
            [
                _python_for(config.firstlight_root),
                "-B",
                "-u",
                str(Path(__file__).with_name("policy_service.py")),
                str(config.checkpoint),
                config.device,
            ],
            cwd=config.firstlight_root,
            env={**os.environ, "PYTHONPATH": str(config.firstlight_root)},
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


def adb(*args: str, check: bool = True) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(
        [ADB_PATH, "-P", str(ADB_PORT), *args],
        capture_output=True,
        check=check,
        timeout=10,
    )


def target(device: str, *args: str, check: bool = True) -> str:
    return adb("-s", device, *args, check=check).stdout.decode("utf-8").strip()


def port_open() -> bool:
    with socket.socket() as probe:
        probe.settimeout(0.2)
        return probe.connect_ex((HOST, ADB_PORT)) == 0


@contextmanager
def dedicated_adb(shutdown: Event) -> Generator[None]:
    if not Path(ADB_PATH).is_file():
        raise RuntimeError("找不到本机 BuildABot 的 ADB。")
    if port_open():
        raise RuntimeError(
            f"ADB 端口 {ADB_PORT} 已被占用。请关闭正在使用该端口的启动器。"
        )
    process = subprocess.Popen(
        [ADB_PATH, "-L", f"tcp:{ADB_PORT}", "nodaemon", "server"],
        stdout=subprocess.DEVNULL,
    )
    try:
        deadline = time.monotonic() + 8
        while not port_open():
            if shutdown.wait(0.1):
                raise Shutdown()
            if process.poll() is not None or time.monotonic() >= deadline:
                raise RuntimeError("General 的专用 ADB 未能启动。")
        with patch.dict(
            os.environ, ADB_SERVER_SOCKET=f"tcp:{HOST}:{ADB_PORT}"
        ):
            yield
    finally:
        if process.poll() is None:
            process.terminate()
            process.wait(timeout=8)


class MuMu:
    def __init__(self, device: str) -> None:
        self.device = device
        self.index = None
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

    def connect(self) -> None:
        if ":" in self.device:
            adb("connect", self.device, check=False)

    def prepare(self, shutdown: Event, halt_game: Event) -> bool:
        def cancelled() -> bool:
            return shutdown.is_set() or halt_game.is_set()

        if cancelled():
            return False
        self.connect()
        if target(self.device, "get-state", check=False) != "device":
            if not MUMU_MANAGER.is_file():
                raise RuntimeError(
                    f"请打开模拟器，并检查 config.yaml 的 ADB 地址：{self.device}"
                )
            instances = self.info("all")
            matching = [
                (index, status)
                for index, status in instances.items()
                if f"{status['adb_host_ip']}:{status['adb_port']}"
                == self.device
            ]
            if len(matching) != 1:
                raise RuntimeError(
                    f"找不到 ADB 地址为 {self.device} 的 MuMu 实例。"
                )
            self.index, status = matching[0]
            if not status["is_process_started"]:
                if cancelled():
                    return False
                self.owned = True
                self.pid = None
                subprocess.run(
                    [str(MUMU_MANAGER), "control", "-v", self.index, "launch"],
                    check=True,
                    timeout=30,
                )
        deadline = time.monotonic() + 75
        while not cancelled():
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
                raise RuntimeError(
                    f"MuMu 尚未启动完成，ADB 无法连接 {self.device}。"
                )
            shutdown.wait(1)
        if cancelled():
            return False
        if self.owned and self.pid is None:
            assert self.index is not None
            self.pid = self.info(self.index)["pid"]
        sdk = target(self.device, "shell", "getprop", "ro.build.version.sdk")
        if sdk != "32":
            raise RuntimeError(
                f"需要 Android 12L（SDK 32），当前为 SDK {sdk}。"
            )
        activities = target(
            self.device, "shell", "dumpsys", "activity", "activities"
        )
        resumed = next(
            (
                line
                for line in activities.splitlines()
                if "topResumedActivity=" in line
            ),
            "",
        )
        if cancelled():
            return False
        if GAME_PACKAGE not in resumed:
            response = target(
                self.device, "shell", "am", "start", "-n", GAME_ACTIVITY
            )
            if "Error" in response:
                raise RuntimeError(f"无法打开皇室战争：{response}")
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
    if not config.adb.device_serial:
        raise RuntimeError(
            "请在 config.yaml 中设置模拟器的 adb.device_serial。"
        )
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


class Runtime:
    def __init__(
        self,
        emit: Callable[[str, Any], None],
        display: Callable[[np.ndarray | None], None],
    ) -> None:
        self.emit, self.display = emit, display
        self.shutdown = Event()
        self.halt_game = Event()
        self.commands = Queue()
        self.thread = Thread(target=self.run)

    def run(self) -> None:
        try:
            self.work()
        except Shutdown:
            pass
        except Exception as error:
            logger.exception("General desktop runtime")
            self.emit("error", f"General 启动或运行失败。\n{error}")
        finally:
            self.emit("closed", None)

    def work(self) -> None:
        self.emit("phase", "loading")
        require_models()
        config, baseline = base_settings()
        semantics = validate(baseline)
        if (
            baseline.checkpoint.parent.name != "General"
            or not baseline.force_act_after_wait
        ):
            raise RuntimeError("本机桥接配置没有选用预期的 General 检查点。")
        with ExitStack() as stack:
            policy = DesktopPolicy(baseline, self.shutdown)
            stack.callback(policy.close)
            catalog = prepare_policy(policy, baseline, semantics)
            self.emit("catalog", catalog)
            try:
                default_ids = tuple(
                    action.CARD.id_
                    for action in actions_for_deck(config.bot.deck)
                )
                ids = load_ids(DECK_PATH, default_ids)
                current = validated_settings(ids, config, baseline, catalog)
                confirm_policy_deck(policy, current[2])
            except (ValueError, OSError) as error:
                self.emit("notice", str(error))
                current = None
            mumu = MuMu(config.adb.device_serial)
            adb_ready = False

            def ensure_adb() -> None:
                nonlocal adb_ready
                if not adb_ready:
                    stack.enter_context(dedicated_adb(self.shutdown))
                    stack.callback(mumu.close)
                    adb_ready = True

            start = current is not None
            if current is not None:
                self.emit("deck", current[0])
            while not self.shutdown.is_set():
                if (
                    start
                    and current is not None
                    and not self.halt_game.is_set()
                ):
                    ensure_adb()
                    self.emit("phase", "connecting")
                    if mumu.prepare(self.shutdown, self.halt_game):
                        applied = self.session(
                            current,
                            policy,
                            semantics,
                            config,
                            baseline,
                            catalog,
                        )
                        if applied is not None:
                            current = applied
                            continue
                    elif not self.shutdown.is_set():
                        self.emit("phase", "stopped")
                else:
                    self.emit("phase", "stopped")
                start = False
                while not self.shutdown.is_set():
                    try:
                        command, value = self.commands.get(timeout=0.1)
                    except Empty:
                        continue
                    if command == "read_deck":
                        ensure_adb()
                        mumu.connect()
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
                    elif command == "start" and current is not None:
                        start = True
                        break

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
