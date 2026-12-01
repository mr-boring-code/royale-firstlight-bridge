"""Limit an early defensive decision to plays that can cover one threatened lane."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from clashroyalebuildabot.constants.device_screen import (
    N_HEIGHT_TILES,
    N_WIDE_TILES,
)

if TYPE_CHECKING:
    from collections.abc import Mapping


@dataclass(frozen=True)
class DefensePlan:
    lane: str
    tracks: frozenset[int]
    cards: list[Mapping[str, Any]]


def _defensive_cards(
    cards: list[Mapping[str, Any]],
    meta: Mapping[str, Any],
    lane: str,
    enemies: list[Mapping[str, Any]],
) -> list[Mapping[str, Any]]:
    units = {unit["name"]: unit for unit in meta["units"]}
    deck = {card["card_id"]: card for card in meta["deck"]}
    tower = meta["grid"]["towers"][f"{lane}_ally_princess"]
    result = []
    for card in cards:
        spec = deck[card["card_id"]]
        targets = {units[name]["target"] for name in spec["units"]}
        spell = spec["name"] in {"arrows", "fireball"}
        tiles = []
        for x, y in card["tiles"]:
            if (x < N_WIDE_TILES // 2) != (
                lane == "left"
            ) or not 0 < y < N_HEIGHT_TILES:
                continue
            if spell:
                # Use damage spells on clusters, with both targets close to impact.
                covers = (
                    sum(
                        (x - enemy["tile_x"]) ** 2 + (y - enemy["tile_y"]) ** 2
                        <= 4
                        for enemy in enemies
                    )
                    >= 2
                )
            else:
                covers = any(
                    (
                        "all" in targets
                        or units[enemy["unit"]]["transport"] in targets
                    )
                    and abs(x - enemy["tile_x"]) <= 3
                    and min(tower["y_min"], enemy["tile_y"])
                    <= y
                    <= max(tower["y_max"], enemy["tile_y"])
                    for enemy in enemies
                )
            if covers:
                tiles.append([x, y])
        if tiles:
            result.append({**card, "tiles": tiles})
    return result


def plan_defense(
    previous: Mapping[str, Any],
    battle: Mapping[str, Any],
    meta: Mapping[str, Any],
    available_cards: list[Mapping[str, Any]],
    defended_tracks: set[int],
) -> DefensePlan | None:
    if not previous["enemies"] or not battle["enemies"]:
        return None
    mobile = {
        unit["name"]
        for unit in meta["units"]
        if unit["transport"] in ("ground", "air")
    }

    def same_lane(
        snapshot: Mapping[str, Any], lane: str
    ) -> dict[int, Mapping[str, Any]]:
        return {
            enemy["track_id"]: enemy
            for enemy in snapshot["enemies"]
            if enemy["track_id"] is not None
            and enemy["unit"] in mobile
            and enemy["conf"] >= 0.60
            and 0 <= enemy["tile_y"] < N_HEIGHT_TILES
            and (enemy["tile_x"] < N_WIDE_TILES // 2) == (lane == "left")
        }

    plans = []
    for lane in ("left", "right"):
        current = same_lane(battle, lane)
        if current.keys() & defended_tracks:
            # New arrivals overlapping an already defended group are part of that wave.
            defended_tracks.update(current)
            continue
        tower = f"{lane}_ally_princess"
        hp = battle["towers"][tower]["hp"]
        previous_hp = previous["towers"][tower]["hp"]
        if hp is None or previous_hp is None or not 0 < hp < previous_hp:
            continue
        previous_enemies = same_lane(previous, lane)
        stable = [
            enemy
            for track, enemy in current.items()
            if track in previous_enemies
        ]
        if stable:
            cards = _defensive_cards(available_cards, meta, lane, stable)
            if cards:
                plans.append(
                    (hp, DefensePlan(lane, frozenset(current), cards))
                )
    return min(plans, key=lambda item: item[0])[1] if plans else None
