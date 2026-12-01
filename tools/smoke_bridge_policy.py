"""Run one offline bridge-to-V4 decision using synthetic visual state."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

from bridge.config import BridgeConfig
from bridge.observation import ObservationAdapter
from tests.test_bridge import DECK, META, SEMANTICS, actions, state

ROOT = Path(__file__).resolve().parents[1]
FIRSTLIGHT = ROOT.parent / "FirstLight_CR"


def main() -> int:
    config = BridgeConfig(own_deck=tuple(DECK), opponent_deck=tuple(DECK))
    adapter = ObservationAdapter(config, SEMANTICS)
    observation = adapter.build(
        state(90), META, actions(), episode_id="offline-smoke"
    )
    payload = {
        "checkpoint": str(config.checkpoint),
        "episode": config.episode("offline-smoke"),
        "observation": observation,
        "initial_elixir": {"0": 4, "1": 5},
    }
    completed = subprocess.run(
        [
            str(FIRSTLIGHT / ".venv/Scripts/python.exe"),
            str(ROOT / "bridge/firstlight_smoke.py"),
        ],
        cwd=FIRSTLIGHT,
        input=json.dumps(payload),
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=180,
    )
    if completed.returncode != 0:
        print(completed.stderr, file=__import__("sys").stderr)
        return completed.returncode
    print(completed.stdout.strip())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
