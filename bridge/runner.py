"""HTTP/NDJSON runner for the BuildABot visual FirstLight bridge.

This module never starts or stops BuildABot. Start BuildABot separately with
``bot.policy: external``; this process only reads state and submits plays.
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from .config import ROOT, BridgeConfig
from .policy import PolicyBridge, SubprocessPolicy

if TYPE_CHECKING:
    from collections.abc import Mapping


class BuildABotHttpError(RuntimeError):
    def __init__(
        self, status: int, message: str, reason: str | None = None
    ) -> None:
        super().__init__(message)
        self.status = status
        self.reason = reason


class BuildABotClient:
    def __init__(self, base_url: str, timeout: float = 10.0) -> None:
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout

    def _request(
        self,
        method: str,
        path: str,
        payload: Mapping[str, object] | None = None,
    ) -> dict[str, Any]:
        body = None if payload is None else json.dumps(payload).encode("utf-8")
        request = Request(
            self.base_url + path,
            data=body,
            method=method,
            headers={"Content-Type": "application/json"},
        )
        try:
            with urlopen(request, timeout=self.timeout) as response:
                return json.loads(response.read().decode("utf-8"))
        except HTTPError as error:
            raw = error.read().decode("utf-8", errors="replace")
            try:
                detail = json.loads(raw)
            except ValueError:
                detail = {}
            message = detail.get("message", raw or str(error))
            raise BuildABotHttpError(
                error.code, message, detail.get("reason")
            ) from error
        except URLError as error:
            raise BuildABotHttpError(0, str(error.reason)) from error

    def state(self) -> dict:
        return self._request("GET", "/state")

    def meta(self) -> dict:
        return self._request("GET", "/meta")

    def actions(self) -> dict:
        return self._request("GET", "/actions")

    def snapshot(self) -> tuple[dict, dict] | None:
        state = self.state()
        actions = self.actions()
        if (
            state.get("screen") == "in_game"
            and state["frame"] != actions["frame"]
        ):
            return None
        return state, actions

    def play(
        self,
        *,
        hand_index: int,
        tile_x: int,
        tile_y: int,
        frame: int,
        max_age: float,
        expected_card_id: int | None = None,
    ) -> dict:
        payload = {
            "hand_index": hand_index,
            "tile_x": tile_x,
            "tile_y": tile_y,
            "frame": frame,
            "max_age": max_age,
        }
        if expected_card_id is not None:
            payload["expected_card_id"] = expected_card_id
        return self._request("POST", "/play", payload)


def _python_for(firstlight: Path) -> str:
    windows = firstlight / ".venv/Scripts/python.exe"
    if windows.is_file():
        return str(windows)
    posix = firstlight / ".venv/bin/python"
    if posix.is_file():
        return str(posix)
    return sys.executable


def validate(config: BridgeConfig) -> dict:
    semantics = json.loads(config.semantics_path.read_text(encoding="utf-8"))
    if semantics.get("schema") != "firstlight-buildabot-unit-map.v1":
        raise ValueError("unsupported bridge semantics schema")
    if not config.checkpoint.is_file():
        raise FileNotFoundError(config.checkpoint)
    if not config.firstlight_root.is_dir():
        raise FileNotFoundError(config.firstlight_root)
    return semantics


def run(config: BridgeConfig) -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
    )
    semantics = validate(config)
    client = BuildABotClient(config.buildabot_url, config.request_timeout)
    meta = client.meta()
    if meta.get("policy") != "external":
        raise RuntimeError(
            "BuildABot must be restarted with bot.policy: external"
        )
    deck_ids = [card["card_id"] for card in meta["deck"]]
    if deck_ids != list(config.own_deck):
        raise RuntimeError(
            f"BuildABot deck {deck_ids} differs from bridge deck {list(config.own_deck)}"
        )

    policy = SubprocessPolicy(
        config, python_executable=_python_for(config.firstlight_root)
    )
    bridge = PolicyBridge(config, semantics, client, policy)
    try:
        while True:
            snapshot = client.snapshot()
            if snapshot is not None:
                state, actions = snapshot
                results = bridge.step(state, meta, actions)
                if results:
                    print(
                        json.dumps(
                            {"frame": state["frame"], "results": results}
                        ),
                        flush=True,
                    )
            time.sleep(config.poll_interval)
    except KeyboardInterrupt:
        pass
    finally:
        bridge.close()
        policy.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--config", type=Path, default=ROOT / "bridge/config.json"
    )
    parser.add_argument(
        "--validate",
        action="store_true",
        help="validate local files without contacting BuildABot",
    )
    args = parser.parse_args()
    config = BridgeConfig.from_json(args.config)
    if args.validate:
        semantics = validate(config)
        print(
            json.dumps(
                {
                    "ok": True,
                    "units": len(semantics["units"]),
                    "checkpoint": str(config.checkpoint),
                }
            )
        )
        return 0
    run(config)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
