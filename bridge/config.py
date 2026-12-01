"""Configuration for the visual BuildABot to FirstLight bridge."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Mapping

ROOT = Path(__file__).resolve().parents[1]
FIRSTLIGHT_ROOT = ROOT.parent / "FirstLight_CR"
ACCOUNT_DECK = (
    26_000_000,
    26_000_001,
    26_000_005,
    28_000_001,
    28_000_000,
    26_000_003,
    26_000_018,
    26_000_014,
)


@dataclass(frozen=True)
class BridgeConfig:
    buildabot_url: str = "http://127.0.0.1:8000/api"
    firstlight_root: Path = FIRSTLIGHT_ROOT
    checkpoint: Path = (
        FIRSTLIGHT_ROOT / "checkpoints/General/checkpoint-step-00000460.pt"
    )
    semantics_path: Path = ROOT / "bridge/semantics.json"
    device: str = "cuda"
    own_deck: tuple[int, ...] = ACCOUNT_DECK
    opponent_deck: tuple[int, ...] = ACCOUNT_DECK
    opponent_initial_elixir: float = 5.0
    ruleset_id: str = "buildabot-visual-v1"
    episode_prefix: str = "buildabot"
    seed: int = 1
    poll_interval: float = 0.2
    request_timeout: float = 10.0
    max_action_age: float = 1.5
    skip_unknown_entities: bool = True
    force_act_after_wait: bool = False
    prioritize_defense: bool = False
    tower_max_hitpoints: Mapping[str, float] = field(
        default_factory=lambda: {"princess": 2434.0, "king": 4000.0}
    )

    def __post_init__(self) -> None:
        for label, deck in (
            ("own_deck", self.own_deck),
            ("opponent_deck", self.opponent_deck),
        ):
            if (
                len(deck) != 8
                or len(set(deck)) != 8
                or any(card <= 0 for card in deck)
            ):
                raise ValueError(
                    f"{label} must contain eight unique positive card IDs"
                )
        if (
            self.poll_interval <= 0
            or self.request_timeout <= 0
            or self.max_action_age <= 0
        ):
            raise ValueError(
                "bridge timeouts and poll interval must be positive"
            )
        if not 0 <= self.opponent_initial_elixir <= 10:
            raise ValueError("opponent_initial_elixir must be in 0..10")
        if set(self.tower_max_hitpoints) != {"princess", "king"}:
            raise ValueError("tower_max_hitpoints requires princess and king")
        if any(value <= 0 for value in self.tower_max_hitpoints.values()):
            raise ValueError("tower maximum hitpoints must be positive")

    @classmethod
    def from_json(cls, path: str | Path) -> BridgeConfig:
        data: dict[str, Any] = json.loads(
            Path(path).read_text(encoding="utf-8")
        )
        for key in ("firstlight_root", "checkpoint", "semantics_path"):
            if key in data:
                data[key] = Path(data[key])
        if "own_deck" in data:
            data["own_deck"] = tuple(data["own_deck"])
        if "opponent_deck" in data:
            data["opponent_deck"] = tuple(data["opponent_deck"])
        return cls(**data)

    def episode(self, episode_id: str) -> dict:
        return {
            "version": "episode-config.v1",
            "ruleset_id": self.ruleset_id,
            "deck0": list(self.own_deck),
            "deck1": list(self.opponent_deck),
            "seed": self.seed,
            "observation_tier": "fair",
            "game_mode": 72_000_006,
            "arena": 54_000_001,
            "map_id": "standard-1v1",
            "tick_ms": 50,
            "decision_hz": 4.0,
            "event_driven_decisions": False,
            "latency": None,
            "environment": None,
            "policy_hashes": {},
            "render_mode": "headless",
            "deterministic": True,
            "tags": {
                "deck0_form_availability": [0] * 8,
                "deck1_form_availability": [0] * 8,
                "observation_source": "buildabot-visual",
            },
        }
