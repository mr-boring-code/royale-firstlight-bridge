"""One offline V4 decision for bridge contract smoke testing.

Run with FirstLight_CR/.venv Python. Reads a JSON payload from stdin; performs
no game, device, network, or match operation.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import torch

FIRSTLIGHT_ROOT = Path(__file__).resolve().parents[2] / "FirstLight_CR"
sys.path.insert(0, str(FIRSTLIGHT_ROOT))


def main() -> int:
    from native_runner.contracts import EpisodeConfigV1, ObservationV1
    from native_runner.training.v4.factory import build_episode_tensorizer_v4
    from native_runner.training.v4.policy_session import (
        PolicySessionV4,
        load_policy_v4,
    )

    payload = json.load(sys.stdin)
    observation = ObservationV1.from_mapping(payload["observation"])
    episode = EpisodeConfigV1.from_mapping(payload["episode"])
    device = "cuda" if torch.cuda.is_available() else "cpu"
    loaded = load_policy_v4(payload["checkpoint"], device=device)
    tensorizer = build_episode_tensorizer_v4(episode, actor_owner=0)
    session = PolicySessionV4(loaded.model, tensorizer, device=device)
    session.start_episode(
        observation,
        initial_elixir={
            0: payload["initial_elixir"]["0"],
            1: payload["initial_elixir"]["1"],
        },
    )
    decision = session.decide(observation)
    print(
        json.dumps(
            {
                "ok": True,
                "device": device,
                "inference_ms": decision.inference_ms,
                "actions": [
                    action.to_dict() for action in decision.decoded.actions
                ],
            }
        ),
        flush=True,
    )
    session.end_episode()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
