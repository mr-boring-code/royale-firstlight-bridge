"""Adapt BuildABot's visual state to FirstLight's strict FAIR ObservationV1."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Mapping

    from .config import BridgeConfig

TOWER_LAYOUT = (
    ("ally_king", 0, "king", 0),
    ("left_ally_princess", 0, "princess_left", 1),
    ("right_ally_princess", 0, "princess_right", 2),
    ("enemy_king", 1, "king", 3),
    ("left_enemy_princess", 1, "princess_left", 4),
    ("right_enemy_princess", 1, "princess_right", 5),
)
ENTITY_ID_BASE = {0: 1_000_000, 1: 2_000_000}


class ObservationAdapter:
    """Stateful only for tower maxima observed at the start of a battle."""

    def __init__(
        self, config: BridgeConfig, semantics: Mapping[str, Any]
    ) -> None:
        self.config = config
        self.units = semantics["units"]
        self._tower_max: dict[str, float] = {}
        self._episode_id: str | None = None

    def reset(self) -> None:
        self._tower_max.clear()
        self._episode_id = None

    @staticmethod
    def tick_for(state: Mapping[str, Any]) -> int:
        elapsed = state.get("battle_elapsed")
        if elapsed is None:
            raise ValueError("an in-game state requires battle_elapsed")
        return max(0, round(float(elapsed) * 20))

    def _entity(self, detection: Mapping[str, Any], owner: int) -> dict | None:
        name = detection["unit"]
        semantic = self.units.get(name)
        if semantic is None:
            if self.config.skip_unknown_entities:
                return None
            raise ValueError(
                f"unit {name!r} has no exact FirstLight semantic mapping"
            )
        track_id = detection.get("track_id")
        if track_id is None:
            raise ValueError(f"unit {name!r} has no stable track_id")
        return {
            "entity_id": ENTITY_ID_BASE[owner] + int(track_id),
            "owner": owner,
            "card_id": None,
            "entity_kind": semantic["entity_kind"],
            "position": (
                (int(detection["tile_x"]) + 0.5) * 1000,
                (int(detection["tile_y"]) + 0.5) * 1000,
            ),
            "hitpoints": None,
            "max_hitpoints": None,
            "native_data_global_id": semantic["native_data_global_id"],
            "visible": True,
        }

    def _towers(
        self, battle: Mapping[str, Any], meta: Mapping[str, Any]
    ) -> list[dict]:
        grid = meta["grid"]["towers"]
        towers = []
        for name, owner, kind, entity_id in TOWER_LAYOUT:
            detected = battle["towers"][name]
            hp = detected.get("hp")
            # The first readable HP can be zero when a tower falls unseen.
            if hp is not None and hp > 0:
                self._tower_max[name] = max(
                    self._tower_max.get(name, 0.0), float(hp)
                )
            maximum = self._tower_max.get(
                name,
                float(
                    self.config.tower_max_hitpoints[
                        "king" if kind == "king" else "princess"
                    ]
                ),
            )
            current = (
                0.0
                if detected["destroyed"]
                else (float(hp) if hp is not None else maximum)
            )
            centre = grid[name]["centre"]
            towers.append(
                {
                    "entity_id": entity_id,
                    "owner": owner,
                    "tower_kind": kind,
                    "position": (
                        float(centre[0]) * 1000,
                        float(centre[1]) * 1000,
                    ),
                    "hitpoints": current,
                    "max_hitpoints": maximum,
                    "tower_troop_id": None if kind == "king" else 159_000_000,
                    "active": not detected["destroyed"],
                }
            )
        return towers

    def _action_mask(
        self,
        state: Mapping[str, Any],
        meta: Mapping[str, Any],
        actions: Mapping[str, Any],
    ) -> dict:
        battle = state["battle"]
        hand = {item["hand_index"]: item for item in battle["hand"]}
        cards = {item["card_id"]: item for item in meta["deck"]}
        slots = [False] * 4
        placements: dict[str, Any] = {}
        reasons = {str(index): "not_in_hand" for index in range(4)}
        for legal in actions.get("cards", []):
            slot = int(legal["hand_index"])
            detected = hand.get(slot)
            if detected is None or detected.get("card_id") != legal.get(
                "card_id", detected.get("card_id")
            ):
                raise ValueError(
                    f"legal action slot {slot} disagrees with the observed hand"
                )
            card_id = detected["card_id"]
            spec = cards.get(card_id)
            if spec is None:
                raise ValueError(
                    f"hand card {card_id} is absent from /api/meta"
                )
            rows = [[False] * 18 for _ in range(32)]
            for x, y in legal["tiles"]:
                rows[int(y)][int(x)] = True
            slots[slot] = True
            reasons[str(slot)] = "legal"
            placements[str(slot)] = {
                "card_id": card_id,
                "shape": [32, 18],
                "row_major": rows,
                "placement_rule": "anywhere"
                if spec["target_anywhere"]
                else "own_territory",
                "accuracy": "visual-coarse",
                "mask_id": f"buildabot:{card_id}:{slot}",
                "algorithm": "buildabot-visual-tiles-v1",
                "collision_radius_units": None,
                "footprint_width_tiles": None,
                "footprint_height_tiles": None,
                "model_subcell_offset": None,
                "form": "base",
                "effective_cost": float(legal["cost"]),
                "form_code": 0,
                "source_native_hand_slot": slot,
                "reasons": ["buildabot_visual_tiles"],
            }
        return {
            "kinds": {
                "wait": True,
                "wait_until_affordable": False,
                "play_card": any(slots),
                "activate_ability": False,
            },
            "hand_slots": slots,
            "placement_masks": placements,
            "ability_sources": [],
            "target_entities": [],
            "reasons": {
                "effective_elixir": float(battle["elixir"]),
                "reserved_elixir": 0.0,
                "slots": reasons,
                "source": "buildabot-visual",
            },
        }

    def build(
        self,
        state: Mapping[str, Any],
        meta: Mapping[str, Any],
        actions: Mapping[str, Any],
        *,
        tick: int | None = None,
        episode_id: str | None = None,
    ) -> dict:
        if state.get("screen") != "in_game" or state.get("battle") is None:
            raise ValueError(
                "ObservationV1 requires an in_game state with battle data"
            )
        battle = state["battle"]
        actual_tick = self.tick_for(state) if tick is None else int(tick)
        if actual_tick < 0:
            raise ValueError("observation tick must be non-negative")
        if episode_id is not None:
            self._episode_id = episode_id
        if not self._episode_id:
            raise ValueError(
                "an episode_id is required before building an observation"
            )

        hand = [
            item for item in battle["hand"] if item.get("card_id") is not None
        ]
        hand_ids = tuple(int(item["card_id"]) for item in hand)
        hand_set = set(hand_ids)
        cycle = [
            card_id
            for card_id in self.config.own_deck
            if card_id not in hand_set
        ]
        next_card = battle.get("next_card_id")
        if next_card in cycle:
            cycle.remove(next_card)
            cycle.insert(0, next_card)
        detected = [self._entity(item, 0) for item in battle["allies"]]
        detected.extend(self._entity(item, 1) for item in battle["enemies"])
        unknown_count = sum(item is None for item in detected)
        entities = [item for item in detected if item is not None]
        entity_ids = [item["entity_id"] for item in entities]
        if len(entity_ids) != len(set(entity_ids)):
            raise ValueError("visual entity IDs are duplicated in one frame")

        timer = battle["timer"]
        multiplier = float(
            (battle.get("elixir_rate") or {}).get("multiplier", 1)
        )
        own = {
            "owner": 0,
            "crowns": 0,
            "tower_ids": [0, 1, 2],
            "elixir_exact": float(battle["elixir"]),
            "elixir_visible": float(battle["elixir"]),
            "hand": hand_ids,
            "next_card": battle.get("next_card_id"),
            "deck": list(self.config.own_deck),
            "cycle": cycle,
            "revealed_cards": [],
            "private_state_visible": True,
            "metadata": {
                "hand_slot_count": len(hand),
                "hand_slot_by_card": {
                    str(item["card_id"]): int(item["hand_index"])
                    for item in hand
                },
                "hand_runtime_by_slot": {
                    str(item["hand_index"]): {
                        "hand_slot": int(item["hand_index"]),
                        "visible_card_id": int(item["card_id"]),
                        "effective_card_id": int(item["card_id"]),
                        "effective_cost": float(item["cost"]),
                        "form_code": 0,
                    }
                    for item in hand
                },
                "native_hand_capacity": 4,
                "cycle_available": True,
                "cycle_tail_order_inferred": True,
                "observation_source": "buildabot-visual",
            },
        }
        opponent = {
            "owner": 1,
            "crowns": 0,
            "tower_ids": [3, 4, 5],
            "elixir_visible": None,
            "private_state_visible": False,
        }
        return {
            "version": "observation.v1",
            "tier": "fair",
            "tick": actual_tick,
            "owner": 0,
            "time": {
                "elapsed_ms": actual_tick * 50,
                "remaining_ms": (
                    int(float(timer["time_left"]) * 1000)
                    if timer.get("time_left") is not None
                    else None
                ),
                "capture_time_ms": int(float(state["time"]) * 1000),
                "elixir_multiplier": multiplier,
                "tick_ms": 50,
            },
            "phase": "overtime" if timer.get("overtime") else "battle",
            "players": [own, opponent],
            "towers": self._towers(battle, meta),
            "entities": entities,
            "events": [],
            "opponent_belief": None,
            "action_mask": self._action_mask(state, meta, actions),
            "pending_actions": [],
            "terminal": {
                "ended": False,
                "winner": None,
                "result_by_owner": [0.0, 0.0],
                "reason": None,
                "terminal_tick": None,
            },
            "ruleset_id": self.config.ruleset_id,
            "episode_id": self._episode_id,
            "raster": None,
            "truncated": False,
            "metadata": {
                "frame": state["frame"],
                "source": "buildabot-visual",
                "unknown_entity_count": unknown_count,
            },
        }
