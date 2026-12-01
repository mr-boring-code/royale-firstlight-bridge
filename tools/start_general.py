"""Run the tested General stack behind BuildABot's built-in browser UI."""

from __future__ import annotations

import argparse
import json
import logging
import os
import socket
import subprocess
import threading
import time
import webbrowser
from contextlib import contextmanager
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING
from unittest.mock import patch
from urllib.request import urlopen

import uvicorn
from loguru import logger

import clashroyalebuildabot.bot.controller as controller_module
from bridge.config import BridgeConfig
from bridge.observation import ObservationAdapter
from bridge.policy import PolicyBridge, SubprocessPolicy
from bridge.runner import BuildABotClient, _python_for, validate
from clashroyalebuildabot.api import EventHub, create_app
from clashroyalebuildabot.api.operations import operations
from clashroyalebuildabot.api.schemas import ActionsOut, StateOut
from clashroyalebuildabot.bot.bot import Bot, Observation
from clashroyalebuildabot.bot.controller import BotController, BotStatus
from clashroyalebuildabot.config import load_config
from clashroyalebuildabot.constants.paths import ADB_PATH
from clashroyalebuildabot.emulator import Emulator
from clashroyalebuildabot.game.cards import Cards
from clashroyalebuildabot.game.screens import ScreenName
from clashroyalebuildabot.game.state import State
from clashroyalebuildabot.game.timer import Timer
from clashroyalebuildabot.game.towers import Towers
from clashroyalebuildabot.install import adb_up_to_date
from clashroyalebuildabot.utils.logger import follow_log_level

if TYPE_CHECKING:
    from collections.abc import Generator, Sequence

    from clashroyalebuildabot.actions.generic.action import Action
    from clashroyalebuildabot.bot.bot import ObservationCallback
    from clashroyalebuildabot.bot.policy import Policy
    from clashroyalebuildabot.bot.visualizer import FrameCallback
    from clashroyalebuildabot.config import Config

REPO = Path(__file__).resolve().parents[1]
HOST = "127.0.0.1"
UI_PORT = 8765
ADB_PORT = 5038
RESULT_SCREENS = {ScreenName.END_OF_GAME, ScreenName.BYPASS_END_OF_GAME}


class GeneralLogs(logging.Handler):
    def emit(self, record: logging.LogRecord) -> None:
        logger.opt(depth=1).log(record.levelname, record.getMessage())


class TargetEmulator(Emulator):
    def _restart_server(self) -> None:
        if not self._device_reachable():
            raise RuntimeError(
                f"MuMu device {self.device_serial} disconnected"
            )

    def _get_valid_device_serial(self) -> str:
        return self.device_serial


class ManualMenuBot(Bot):
    def __init__(
        self,
        *,
        actions: Sequence[type[Action]],
        config: Config,
        bridge_config: BridgeConfig,
        on_frame: FrameCallback | None = None,
        on_observation: ObservationCallback | None = None,
        policy: Policy | None = None,
    ) -> None:
        check_settings(config, bridge_config)
        deck = tuple(action.CARD.id_ for action in actions)
        if deck != bridge_config.own_deck:
            raise RuntimeError(
                "bot.deck and bridge own_deck must contain the same cards in the same order"
            )
        device = TargetEmulator(
            device_serial=config.adb.device_serial, frame_source="screencap"
        )
        try:
            super().__init__(
                actions=actions,
                config=config,
                device=device,
                on_frame=on_frame,
                on_observation=on_observation,
                policy=policy,
            )
        except BaseException:
            device.close()
            raise

    def _click_screen(self, name: ScreenName) -> None:
        logger.debug("Menu action left to the player on {}", name)


def check_settings(config: Config, bridge_config: BridgeConfig) -> None:
    if (
        config.bot.policy != "external"
        or config.bot.auto_start_game
        or config.bot.load_deck
    ):
        raise RuntimeError(
            "General needs external policy with auto_start_game and load_deck disabled"
        )
    if not config.adb.device_serial or config.adb.frame_source != "screencap":
        raise RuntimeError(
            "Set adb.device_serial for your emulator and adb.frame_source to screencap"
        )
    if (
        bridge_config.checkpoint.parent.name != "General"
        or not bridge_config.force_act_after_wait
    ):
        raise RuntimeError(
            "The bridge configuration must select General and enable force_act_after_wait"
        )


def adb(*args: str, check: bool = True) -> str:
    call = [ADB_PATH, "-P", str(ADB_PORT), *args]
    result = subprocess.run(
        call, capture_output=True, text=True, timeout=12, check=False
    )
    if check and result.returncode:
        raise RuntimeError(
            f"ADB {args[0]} failed: {result.stderr.strip() or result.stdout.strip()}"
        )
    return result.stdout.strip()


def connect_target(device: str) -> None:
    if ":" in device:
        adb("connect", device, check=False)
    if adb("-s", device, "get-state", check=False) != "device":
        raise RuntimeError(
            f"Start your Android emulator and check adb.device_serial: {device}"
        )
    sdk = adb("-s", device, "shell", "getprop", "ro.build.version.sdk")
    if sdk != "32":
        raise RuntimeError(
            f"Expected Android 12L (SDK 32), found SDK {sdk} on {device}"
        )
    logger.info(
        "Android 12L ready at {}. The player controls the game menus.", device
    )


@contextmanager
def dedicated_adb(device: str) -> Generator[None, None, None]:
    if not adb_up_to_date():
        raise RuntimeError(
            f"The baseline's platform-tools installation is missing: {ADB_PATH}"
        )
    with socket.socket() as probe:
        if probe.connect_ex((HOST, ADB_PORT)) == 0:
            raise RuntimeError(
                f"ADB port {ADB_PORT} is already in use. Close the other launcher first."
            )
    server = subprocess.Popen(
        [ADB_PATH, "-L", f"tcp:{ADB_PORT}", "nodaemon", "server"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=subprocess.CREATE_NO_WINDOW,
    )
    try:
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            if server.poll() is not None:
                raise RuntimeError(
                    f"Dedicated ADB failed to start on port {ADB_PORT}"
                )
            with socket.socket() as probe:
                if probe.connect_ex((HOST, ADB_PORT)) == 0:
                    break
            time.sleep(0.1)
        else:
            raise RuntimeError(
                f"Could not reach dedicated ADB on port {ADB_PORT}"
            )
        with patch.dict(
            os.environ, ADB_SERVER_SOCKET=f"tcp:{HOST}:{ADB_PORT}"
        ):
            connect_target(device)
            yield
    finally:
        if server.poll() is None:
            server.terminate()
            server.wait(timeout=8)


def warm_general(
    policy: SubprocessPolicy, config: BridgeConfig, semantics: dict, meta: dict
) -> None:
    # A synthetic hand exercises the actual configured deck and the force-act transport.
    by_id = {card.id_: card for card in Cards.all()}
    deck = [by_id[card_id] for card_id in config.own_deck]
    state = State(
        [],
        [],
        10,
        Towers(),
        Timer(),
        [deck[4], *deck[:4]],
        [0, 1, 2, 3],
        ScreenName.IN_GAME,
    )
    episode_id = "launcher-warmup"
    adapter = ObservationAdapter(config, semantics)
    legal = ActionsOut.legal_cards(state)

    def observation(frame: int, elapsed: float) -> dict:
        snapshot = Observation(
            frame, 1000 + elapsed, elapsed, state, None, elapsed
        )
        return adapter.build(
            StateOut.of(snapshot).model_dump(mode="json"),
            meta,
            ActionsOut(frame=frame, blocked_by=None, cards=legal).model_dump(
                mode="json"
            ),
            episode_id=episode_id,
        )

    logger.info("Loading General on {}", config.device)
    policy.request(
        {
            "op": "start",
            "episode": config.episode(episode_id),
            "observation": observation(1, 0),
            "initial_elixir": {"0": 10, "1": 5},
        }
    )
    result = policy.request(
        {"op": "act", "observation": observation(2, 4.5), "force_act": True}
    )
    policy.request({"op": "end"})
    if not any(action["kind"] == "play_card" for action in result["actions"]):
        raise RuntimeError(
            "General did not honor force_act on the warmup hand. Check the FirstLight compatibility patch."
        )
    logger.info(
        "General ready. Click Start in the UI, then start the match manually in the emulator."
    )


@contextmanager
def run_ui(
    controller: BotController, port: int
) -> Generator[tuple[uvicorn.Server, str], None, None]:
    hub = EventHub()
    follow_log_level(controller, [hub.log_sink])
    bridge_logger = logging.getLogger("bridge.policy")
    bridge_logger.addHandler(GeneralLogs())
    bridge_logger.setLevel(logging.INFO)
    with socket.socket() as listener:
        listener.bind((HOST, port))
        port = listener.getsockname()[1]
        server = uvicorn.Server(
            uvicorn.Config(
                create_app(controller, hub),
                host=HOST,
                port=port,
                log_level="warning",
            )
        )
        thread = threading.Thread(
            target=server.run, kwargs={"sockets": [listener]}, daemon=True
        )
        thread.start()
        try:
            deadline = time.monotonic() + 15
            while not server.started:
                if not thread.is_alive() or time.monotonic() >= deadline:
                    raise RuntimeError("BuildABot UI could not start")
                time.sleep(0.05)
            yield server, f"http://{HOST}:{port}"
        finally:
            server.should_exit = True
            thread.join(timeout=12)


def run_bridge(
    controller: BotController,
    bridge: PolicyBridge,
    meta: dict,
    server: uvicorn.Server,
) -> None:
    last_frame = None
    in_match = False
    while not server.should_exit:
        status = controller.status
        observation = controller.observation
        if status == BotStatus.STOPPED:
            if last_frame is not None:
                bridge.close()
                last_frame = None
                in_match = False
        elif (
            status == BotStatus.RUNNING
            and observation is not None
            and observation.frame != last_frame
        ):
            last_frame = observation.frame
            screen = observation.state.screen
            if screen == ScreenName.IN_GAME:
                in_match = True
            elif in_match and (
                screen in RESULT_SCREENS or screen == ScreenName.LOBBY
            ):
                controller.stop()
                bridge.close()
                logger.info(
                    "Battle ended. The result screen is left for the player."
                )
                continue
            state = StateOut.of(observation).model_dump(mode="json")
            cards = (
                ActionsOut.legal_cards(observation.state)
                if screen == ScreenName.IN_GAME
                else []
            )
            blocked = (
                "play_pending"
                if observation.pending
                else (None if cards else "no_affordable_card")
            )
            actions = ActionsOut(
                frame=last_frame, blocked_by=blocked, cards=cards
            ).model_dump(mode="json")
            for result in bridge.step(state, meta, actions):
                logger.info("General play: {}", json.dumps(result))
        time.sleep(0.08)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--check",
        action="store_true",
        help="test General and the UI without connecting to MuMu",
    )
    args = parser.parse_args()
    if not (REPO / "config.yaml").is_file():
        raise RuntimeError(
            "Copy config.example.yaml to config.yaml and set the emulator serial first"
        )
    config = load_config()
    bridge_config = BridgeConfig.from_json(REPO / "bridge/config.json")
    check_settings(config, bridge_config)
    semantics = validate(bridge_config)
    controller = BotController(config)
    meta = next(
        op.fn for op in operations(controller) if op.path == "/meta"
    )().model_dump(mode="json")
    if [card["card_id"] for card in meta["deck"]] != list(
        bridge_config.own_deck
    ):
        raise RuntimeError("bot.deck and bridge own_deck do not match")
    patch_bot = patch.object(
        controller_module,
        "Bot",
        partial(ManualMenuBot, bridge_config=bridge_config),
    )
    with (
        patch_bot,
        run_ui(controller, 0 if args.check else UI_PORT) as (server, url),
    ):
        policy = SubprocessPolicy(
            bridge_config,
            python_executable=_python_for(bridge_config.firstlight_root),
        )
        try:
            warm_general(policy, bridge_config, semantics, meta)
            if args.check:
                with urlopen(url, timeout=5) as response:
                    page = response.read()
                with urlopen(f"{url}/api/status", timeout=5) as response:
                    status = json.load(response)
                if b'id="startstop"' not in page or status != {
                    "status": "stopped"
                }:
                    raise RuntimeError(f"Unexpected UI response: {status}")
                print(
                    "CHECK PASSED: General inference, built-in UI, and stopped bot; no device connection."
                )
                return 0
            with dedicated_adb(config.adb.device_serial):
                logger.info(
                    "General UI: {} (Ctrl+C closes this launcher)", url
                )
                webbrowser.open(url)
                client = BuildABotClient(
                    f"{url}/api", bridge_config.request_timeout
                )
                bridge = PolicyBridge(bridge_config, semantics, client, policy)
                try:
                    run_bridge(controller, bridge, meta, server)
                finally:
                    controller.close(timeout=8)
                    if policy.process.poll() is None:
                        bridge.close()
        finally:
            policy.close()
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        print("General stopped.")
    except (OSError, RuntimeError, subprocess.SubprocessError) as error:
        logger.error("{}", error)
        raise SystemExit(1) from None
