"""Recurrent FirstLight session and ordered action execution for BuildABot."""

from __future__ import annotations

import json
import logging
import subprocess
import sys
import uuid
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any, Protocol

from .defense import plan_defense
from .observation import ObservationAdapter

if TYPE_CHECKING:
    from collections.abc import Mapping

    from .config import BridgeConfig

FIRST_DECISION_TICK = 90
DECISION_TICKS = 5
FORCE_ACT_WAIT_TICKS = 40  # Two seconds at 20 Hz.
FORCE_ACT_MIN_ELIXIR = 7
DEFENSE_MAX_GAP_TICKS = 20  # One second between consecutive decisions.
logger = logging.getLogger("bridge.policy")


class PlayClient(Protocol):
    def play(
        self,
        *,
        hand_index: int,
        tile_x: int,
        tile_y: int,
        frame: int,
        max_age: float,
        expected_card_id: int | None = None,
    ) -> dict[str, Any]: ...


class PolicyTransport(Protocol):
    def request(self, payload: Mapping[str, Any]) -> dict[str, Any]: ...


class SubprocessPolicy:
    """One FirstLight serve_policy process, addressed by NDJSON request/response."""

    def __init__(
        self, config: BridgeConfig, *, python_executable: str | None = None
    ) -> None:
        self.process = subprocess.Popen(
            [
                python_executable or sys.executable,
                "-m",
                "native_runner.training.v4.serve_policy",
                "--checkpoint",
                str(config.checkpoint),
                "--device",
                config.device,
            ],
            cwd=config.firstlight_root,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            bufsize=1,
        )

    def request(self, payload: Mapping[str, Any]) -> dict:
        if self.process.stdin is None or self.process.stdout is None:
            raise RuntimeError("FirstLight policy pipes are unavailable")
        self.process.stdin.write(json.dumps(payload) + "\n")
        self.process.stdin.flush()
        line = self.process.stdout.readline()
        if not line:
            raise RuntimeError("FirstLight policy process closed its output")
        response = json.loads(line)
        if not response.get("ok"):
            raise RuntimeError(
                f"FirstLight policy rejected the request: {response}"
            )
        return response

    def close(self) -> None:
        if self.process.poll() is None:
            if self.process.stdin is not None:
                self.process.stdin.close()
            try:
                self.process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait()


@dataclass(frozen=True)
class ScheduledAction:
    card_id: int
    hand_slot: int
    tile_x: int
    tile_y: int
    due_tick: int
    defense_tracks: frozenset[int] = frozenset()
    defense_tiles: frozenset[tuple[int, int]] | None = None


@dataclass(frozen=True)
class SubmittedAction:
    action: ScheduledAction
    frame: int
    retry: bool


class PolicyBridge:
    """Own episode timing, hold-latest observations and a serialized action queue."""

    def __init__(
        self,
        config: BridgeConfig,
        semantics: Mapping[str, Any],
        client: PlayClient,
        policy: PolicyTransport,
    ) -> None:
        self.config = config
        self.adapter = ObservationAdapter(config, semantics)
        self.client = client
        self.policy = policy
        self.active = False
        self.episode_id: str | None = None
        self.next_observe_tick = 5
        self.next_decision_tick = FIRST_DECISION_TICK
        self.last_tick = -1
        self.last_frame: int | None = None
        self.queue: list[ScheduledAction] = []
        self.submitted_cards: set[int] = set()
        self.last_submission: SubmittedAction | None = None
        self.retryable: dict[int, ScheduledAction] = {}
        self.wait_started_tick: int | None = None
        self.last_wait_battle: Mapping[str, Any] | None = None
        self.defended_tracks: set[int] = set()

    def _end(self, *, battle_ended: bool = True) -> None:
        if self.active:
            self.policy.request({"op": "end"})
        self.active = False
        self.episode_id = None
        self.queue.clear()
        self.wait_started_tick = None
        self.last_wait_battle = None
        if battle_ended:
            self.submitted_cards.clear()
            self.last_submission = None
            self.retryable.clear()
            self.defended_tracks.clear()
        self.last_tick = -1
        self.last_frame = None
        self.adapter.reset()

    def close(self) -> None:
        self._end()

    def _start(
        self,
        state: Mapping[str, Any],
        meta: Mapping[str, Any],
        actions: Mapping[str, Any],
        tick: int,
    ) -> None:
        self.adapter.reset()
        self.episode_id = f"{self.config.episode_prefix}-{uuid.uuid4().hex}"
        observation = self.adapter.build(
            state, meta, actions, tick=tick, episode_id=self.episode_id
        )
        self.policy.request(
            {
                "op": "start",
                "episode": self.config.episode(self.episode_id),
                "observation": observation,
                "initial_elixir": {
                    "0": float(state["battle"]["elixir"]),
                    "1": float(self.config.opponent_initial_elixir),
                },
            }
        )
        self.active = True
        logger.info(
            "episode_start %s",
            json.dumps(
                {
                    "episode_id": self.episode_id,
                    "tick": tick,
                    "frame": state["frame"],
                    "elixir": state["battle"]["elixir"],
                    "entities": len(observation["entities"]),
                    "unknown_entities": observation["metadata"][
                        "unknown_entity_count"
                    ],
                },
                sort_keys=True,
            ),
        )
        self.next_observe_tick = tick + DECISION_TICKS
        self.next_decision_tick = max(FIRST_DECISION_TICK, tick)
        self.last_tick = tick
        self.last_frame = state["frame"]

    def _observe(
        self,
        state: Mapping[str, Any],
        meta: Mapping[str, Any],
        actions: Mapping[str, Any],
        tick: int,
    ) -> None:
        observation = self.adapter.build(
            state, meta, actions, tick=tick, episode_id=self.episode_id
        )
        self.policy.request({"op": "observe", "observation": observation})
        self.last_tick = tick
        self.last_frame = state["frame"]

    def _available_cards(
        self,
        state: Mapping[str, Any],
        actions: Mapping[str, Any],
        hand: Mapping[int, Mapping[str, Any]],
    ) -> list[Mapping[str, Any]]:
        if (
            state.get("pending_play") is not None
            or self.queue
            or actions.get("blocked_by") is not None
        ):
            return []
        return [
            card
            for card in actions.get("cards", [])
            if card.get("card_id") in hand
            and hand[card["card_id"]]["hand_index"] == card["hand_index"]
            and card["card_id"] not in self.submitted_cards
            and card["tiles"]
        ]

    def _decide(
        self,
        state: Mapping[str, Any],
        meta: Mapping[str, Any],
        actions: Mapping[str, Any],
        tick: int,
        force_cards: list[Mapping[str, Any]],
        available: list[Mapping[str, Any]],
    ) -> None:
        battle = state["battle"]
        defense = None
        if (
            self.config.prioritize_defense
            and self.last_wait_battle is not None
            and 0 < tick - self.last_tick <= DEFENSE_MAX_GAP_TICKS
        ):
            defense = plan_defense(
                self.last_wait_battle,
                battle,
                meta,
                available,
                self.defended_tracks,
            )
        force_act = defense is not None or (
            self.wait_started_tick is not None
            and tick - self.wait_started_tick >= FORCE_ACT_WAIT_TICKS
        )
        request: dict[str, Any] = {"op": "act"}
        if force_act:
            request["force_act"] = True
            actions = {
                **actions,
                "cards": defense.cards if defense else force_cards,
            }
        observation = self.adapter.build(
            state, meta, actions, tick=tick, episode_id=self.episode_id
        )
        request["observation"] = observation
        response = self.policy.request(request)
        decoded = response.get("actions", [])
        waited = bool(decoded) and all(
            action.get("kind") == "wait" for action in decoded
        )
        self.last_wait_battle = battle if waited else None
        if force_cards and not force_act and waited:
            if self.wait_started_tick is None:
                self.wait_started_tick = tick
        else:
            self.wait_started_tick = None
        logger.info(
            "model_decision %s",
            json.dumps(
                {
                    "tick": tick,
                    "frame": state["frame"],
                    "inference_ms": response.get("inference_ms"),
                    "force_act": force_act,
                    "defense_lane": defense.lane if defense else None,
                    "elixir": state["battle"]["elixir"],
                    "entities": len(observation["entities"]),
                    "towers": state["battle"]["towers"],
                    "enemies": state["battle"]["enemies"],
                    "unknown_entities": observation["metadata"][
                        "unknown_entity_count"
                    ],
                    "legal_slots": observation["action_mask"]["hand_slots"],
                    "actions": [
                        {
                            "kind": action.get("kind"),
                            "card_id": action.get("card_id"),
                            "hand_slot": action.get("hand_slot"),
                            "target_grid": action.get("target_grid"),
                            "execute_offset_ticks": action.get(
                                "execute_offset_ticks"
                            ),
                        }
                        for action in decoded
                    ],
                },
                sort_keys=True,
            ),
        )
        for action in decoded:
            kind = action.get("kind")
            if kind == "wait":
                continue
            if kind != "play_card":
                raise RuntimeError(
                    f"BuildABot visual bridge cannot execute action kind {kind!r}"
                )
            target = action.get("target_grid")
            if target is None:
                raise RuntimeError("play_card action has no grid target")
            defense_tiles = None
            if defense is not None:
                defense_tiles = frozenset(
                    (x, y)
                    for card in defense.cards
                    if card["card_id"] == action["card_id"]
                    for x, y in card["tiles"]
                )
                if tuple(target) not in defense_tiles:
                    raise RuntimeError(
                        "FirstLight returned a play outside the defense mask"
                    )
            self.queue.append(
                ScheduledAction(
                    card_id=int(action["card_id"]),
                    hand_slot=int(action["hand_slot"]),
                    tile_x=int(target[0]),
                    tile_y=int(target[1]),
                    due_tick=tick + int(action.get("execute_offset_ticks", 0)),
                    defense_tracks=defense.tracks if defense else frozenset(),
                    defense_tiles=defense_tiles,
                )
            )
            if defense is not None:
                break
        self.last_tick = tick
        self.last_frame = state["frame"]
        self.next_decision_tick = tick + DECISION_TICKS

    def _execute_due(
        self,
        state: Mapping[str, Any],
        tick: int,
        hand: Mapping[int, Mapping[str, Any]],
    ) -> list[dict]:
        if state.get("pending_play") is not None or not self.queue:
            return []
        action = self.queue[0]
        if action.due_tick > tick:
            return []
        if action.card_id not in hand:
            self.queue.pop(0)
            return [
                {
                    "status": "dropped",
                    "reason": "card_not_in_hand",
                    "card_id": action.card_id,
                }
            ]
        if action.card_id in self.submitted_cards:
            self.queue.pop(0)
            return [
                {
                    "status": "dropped",
                    "reason": "card_already_submitted",
                    "card_id": action.card_id,
                }
            ]
        self.queue.pop(0)
        return self._submit(action, state, hand[action.card_id])

    def _submit(
        self,
        action: ScheduledAction,
        state: Mapping[str, Any],
        card: Mapping[str, Any],
        *,
        retry: bool = False,
    ) -> list[dict]:
        options = {"expected_card_id": action.card_id} if retry else {}
        try:
            response = self.client.play(
                hand_index=int(card["hand_index"]),
                tile_x=action.tile_x,
                tile_y=action.tile_y,
                frame=int(state["frame"]),
                max_age=self.config.max_action_age,
                **options,
            )
        except Exception as error:
            return [
                {
                    "status": "rejected",
                    "reason": getattr(error, "reason", type(error).__name__),
                    "card_id": action.card_id,
                    **({"retry": True} if retry else {}),
                }
            ]
        self.submitted_cards.add(action.card_id)
        self.defended_tracks.update(action.defense_tracks)
        # Older clients may not return a receipt; those taps stay protected.
        frame = response.get("frame")
        self.last_submission = (
            SubmittedAction(action, frame, retry)
            if frame is not None
            else None
        )
        return [
            {
                "status": "played",
                "card_id": action.card_id,
                "hand_index": int(card["hand_index"]),
                "tile_x": action.tile_x,
                "tile_y": action.tile_y,
                "response": response,
                **({"retry": True} if retry else {}),
            }
        ]

    def _read_play_resolution(self, state: Mapping[str, Any]) -> None:
        receipt = self.last_submission
        resolution = state.get("last_play_resolution")
        if (
            receipt is None
            or resolution is None
            or resolution["frame"] != receipt.frame
            or resolution["card_id"] != receipt.action.card_id
        ):
            return
        self.last_submission = None
        logger.info(
            "play_resolution %s", json.dumps(resolution, sort_keys=True)
        )
        if resolution["status"] == "failed" and not receipt.retry:
            self.retryable[receipt.action.card_id] = receipt.action

    def _retry_failed_play(
        self,
        state: Mapping[str, Any],
        actions: Mapping[str, Any],
        hand: Mapping[int, Mapping[str, Any]],
    ) -> list[dict]:
        if not self.retryable or actions.get("blocked_by") is not None:
            return []
        for legal in actions.get("cards", []):
            card_id = legal.get("card_id")
            previous = self.retryable.get(card_id)
            card = hand.get(card_id)
            if (
                previous is None
                or card is None
                or legal["hand_index"] != card["hand_index"]
            ):
                continue
            origin = (previous.tile_x, previous.tile_y)
            places = [
                (x, y)
                for x, y in legal["tiles"]
                if (x, y) != origin
                and (previous.tile_y != 0 or y > 0)
                and (
                    previous.defense_tiles is None
                    or (x, y) in previous.defense_tiles
                )
            ]
            if not places:
                continue
            x, y = min(
                places,
                key=lambda tile: (
                    abs(tile[0] - origin[0]) + abs(tile[1] - origin[1]),
                    tile,
                ),
            )
            del self.retryable[card_id]
            self.wait_started_tick = None
            return self._submit(
                replace(previous, tile_x=x, tile_y=y), state, card, retry=True
            )
        return []

    def step(
        self,
        state: Mapping[str, Any],
        meta: Mapping[str, Any],
        actions: Mapping[str, Any],
    ) -> list[dict]:
        screen = state.get("screen")
        if screen != "in_game":
            # An unreadable screen can interrupt an ongoing battle.
            self._end(battle_ended=screen != "unknown")
            return []
        tick = self.adapter.tick_for(state)
        hand = {
            item["card_id"]: item
            for item in state["battle"]["hand"]
            if item.get("card_id") is not None
        }
        self._read_play_resolution(state)
        # A partial hand read cannot establish that a card has left the hand.
        if len(hand) == 4:
            self.submitted_cards.intersection_update(hand)
            self.retryable = {
                card_id: action
                for card_id, action in self.retryable.items()
                if card_id in hand
            }
        if state.get("pending_play") is None:
            retry = self._retry_failed_play(state, actions, hand)
            if retry:
                return retry
        available = self._available_cards(state, actions, hand)
        force_cards = (
            available
            if self.config.force_act_after_wait
            and state["battle"]["elixir"] >= FORCE_ACT_MIN_ELIXIR
            else []
        )
        # A full window without any new decision does not establish a WAIT streak.
        if not force_cards or tick - self.last_tick >= FORCE_ACT_WAIT_TICKS:
            self.wait_started_tick = None
        if self.active and state.get("pending_play") is not None:
            return []
        if self.active and self.queue and self.queue[0].due_tick <= tick:
            return self._execute_due(state, tick, hand)
        if not self.active:
            self._start(state, meta, actions, tick)
            if tick >= FIRST_DECISION_TICK:
                self._decide(
                    state, meta, actions, tick, force_cards, available
                )
        elif state["frame"] != self.last_frame and tick > self.last_tick:
            if tick < FIRST_DECISION_TICK and tick >= self.next_observe_tick:
                self._observe(state, meta, actions, tick)
                self.next_observe_tick = tick + DECISION_TICKS
            elif tick >= self.next_decision_tick:
                self._decide(
                    state, meta, actions, tick, force_cards, available
                )
        return self._execute_due(state, tick, hand)
