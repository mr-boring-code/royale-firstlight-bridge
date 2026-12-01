import copy

import pytest

from bridge.config import ROOT, BridgeConfig
from bridge.observation import ObservationAdapter
from bridge.policy import PolicyBridge
from clashroyalebuildabot.api.schemas import ActionsOut, StateOut, meta
from clashroyalebuildabot.bot.bot import Observation
from clashroyalebuildabot.game.cards import Cards
from tests.conftest import make_state

DECK = [
    26000000,
    26000001,
    26000005,
    28000001,
    28000000,
    26000003,
    26000018,
    26000014,
]
SEMANTICS = {
    "units": {
        "knight": {
            "native_data_global_id": 34000000,
            "archetype_key": "form:Knight",
            "entity_kind": "troop",
        }
    }
}
META = {
    "deck": [
        {
            "name": "knight",
            "card_id": DECK[0],
            "cost": 3,
            "target_anywhere": False,
            "units": ["knight"],
        },
        {
            "name": "archers",
            "card_id": DECK[1],
            "cost": 3,
            "target_anywhere": False,
            "units": ["archer"],
        },
        {
            "name": "minions",
            "card_id": DECK[2],
            "cost": 3,
            "target_anywhere": False,
            "units": ["minion"],
        },
        {
            "name": "arrows",
            "card_id": DECK[3],
            "cost": 3,
            "target_anywhere": True,
            "units": [],
        },
        {
            "name": "fireball",
            "card_id": DECK[4],
            "cost": 4,
            "target_anywhere": True,
            "units": [],
        },
        {
            "name": "giant",
            "card_id": DECK[5],
            "cost": 5,
            "target_anywhere": False,
            "units": ["giant"],
        },
        {
            "name": "minipekka",
            "card_id": DECK[6],
            "cost": 4,
            "target_anywhere": False,
            "units": ["minipekka"],
        },
        {
            "name": "musketeer",
            "card_id": DECK[7],
            "cost": 4,
            "target_anywhere": False,
            "units": ["musketeer"],
        },
    ],
    "grid": {
        "towers": {
            "ally_king": {"centre": [9, 3]},
            "left_ally_princess": {"centre": [3.5, 6.5]},
            "right_ally_princess": {"centre": [14.5, 6.5]},
            "enemy_king": {"centre": [9, 29]},
            "left_enemy_princess": {"centre": [3.5, 25.5]},
            "right_enemy_princess": {"centre": [14.5, 25.5]},
        }
    },
}


def state(tick=0, *, pending=None, screen="in_game"):
    battle = None
    if screen == "in_game":
        battle = {
            "elixir": 4,
            "elixir_rate": {"multiplier": 1},
            "timer": {"time_left": None, "overtime": False},
            "next_card": "musketeer",
            "next_card_id": DECK[7],
            "hand": [
                {
                    "hand_index": 0,
                    "card": "knight",
                    "card_id": DECK[0],
                    "cost": 3,
                    "playable": True,
                },
                {
                    "hand_index": 1,
                    "card": "archers",
                    "card_id": DECK[1],
                    "cost": 3,
                    "playable": True,
                },
                {
                    "hand_index": 2,
                    "card": "minions",
                    "card_id": DECK[2],
                    "cost": 3,
                    "playable": False,
                },
                {
                    "hand_index": 3,
                    "card": "arrows",
                    "card_id": DECK[3],
                    "cost": 3,
                    "playable": False,
                },
            ],
            "towers": {
                "ally_king": {"destroyed": False, "hp": None, "level": 11},
                "left_ally_princess": {
                    "destroyed": False,
                    "hp": 2434,
                    "level": 11,
                },
                "right_ally_princess": {
                    "destroyed": False,
                    "hp": 2434,
                    "level": 11,
                },
                "enemy_king": {"destroyed": False, "hp": None, "level": 11},
                "left_enemy_princess": {
                    "destroyed": False,
                    "hp": 2434,
                    "level": 11,
                },
                "right_enemy_princess": {
                    "destroyed": False,
                    "hp": 2434,
                    "level": 11,
                },
            },
            "allies": [
                {
                    "unit": "knight",
                    "track_id": 7,
                    "tile_x": 4,
                    "tile_y": 5,
                    "conf": 0.9,
                }
            ],
            "enemies": [],
        }
    return {
        "frame": tick + 1,
        "time": 1000 + tick / 20,
        "screen": screen,
        "battle": battle,
        "pending_play": pending,
        "battle_elapsed": tick / 20 if screen == "in_game" else None,
    }


def actions():
    return {
        "frame": 1,
        "blocked_by": None,
        "cards": [
            {
                "hand_index": 0,
                "card": "knight",
                "card_id": DECK[0],
                "cost": 3,
                "tiles": [[4, 5]],
            },
            {
                "hand_index": 1,
                "card": "archers",
                "card_id": DECK[1],
                "cost": 3,
                "tiles": [[5, 6]],
            },
        ],
    }


def config():
    return BridgeConfig(own_deck=tuple(DECK), opponent_deck=tuple(DECK))


def test_observation_adapter_builds_a_strict_visual_contract():
    adapter = ObservationAdapter(config(), SEMANTICS)

    observation = adapter.build(
        state(20), META, actions(), episode_id="episode-test"
    )

    assert observation["version"] == "observation.v1"
    assert observation["tier"] == "fair"
    assert observation["tick"] == 20
    assert observation["owner"] == 0
    assert observation["players"][0]["hand"] == tuple(DECK[:4])
    assert observation["players"][0]["cycle"] == [
        DECK[7],
        DECK[4],
        DECK[5],
        DECK[6],
    ]
    assert observation["players"][0]["elixir_exact"] == 4
    assert observation["players"][0]["metadata"]["hand_slot_by_card"] == {
        str(DECK[0]): 0,
        str(DECK[1]): 1,
        str(DECK[2]): 2,
        str(DECK[3]): 3,
    }
    entity = observation["entities"][0]
    assert entity["entity_id"] == 1_000_007
    assert entity["native_data_global_id"] == 34000000
    assert entity["position"] == (4500, 5500)
    assert observation["towers"][0]["max_hitpoints"] == 4000
    assert observation["action_mask"]["reasons"]["effective_elixir"] == 4
    assert observation["action_mask"]["placement_masks"]["0"]["row_major"][5][
        4
    ]
    assert not observation["action_mask"]["placement_masks"]["0"]["row_major"][
        0
    ][0]


def test_tower_first_read_as_destroyed_keeps_a_positive_maximum():
    adapter = ObservationAdapter(config(), SEMANTICS)
    # The live trace first read the enemy right tower after it fell.
    before = state(2444) | {"frame": 287}
    before["battle"]["towers"]["right_enemy_princess"] = {
        "destroyed": False,
        "hp": None,
        "level": None,
    }
    adapter.build(before, META, actions(), episode_id="live-frame-288")

    destroyed = state(2452) | {"frame": 288}
    destroyed["battle"]["towers"]["right_enemy_princess"] = {
        "destroyed": True,
        "hp": 0.0,
        "level": None,
    }
    observation = adapter.build(
        destroyed, META, actions(), episode_id="live-frame-288"
    )
    tower = next(
        tower
        for tower in observation["towers"]
        if tower["owner"] == 1 and tower["tower_kind"] == "princess_right"
    )
    assert (tower["hitpoints"], tower["max_hitpoints"], tower["active"]) == (
        0.0,
        2434.0,
        False,
    )


def test_entity_track_id_is_stable_between_frames():
    adapter = ObservationAdapter(config(), SEMANTICS)
    first = adapter.build(
        state(20), META, actions(), episode_id="episode-test"
    )["entities"][0]
    second = adapter.build(
        state(25), META, actions(), episode_id="episode-test"
    )["entities"][0]
    assert first["entity_id"] == second["entity_id"] == 1_000_007


def test_unknown_unit_semantics_are_skipped_and_counted():
    adapter = ObservationAdapter(config(), SEMANTICS)
    current = state(20)
    current["battle"]["allies"][0]["unit"] = "mystery"

    observation = adapter.build(
        current, META, actions(), episode_id="episode-test"
    )

    assert observation["entities"] == []
    assert observation["metadata"]["unknown_entity_count"] == 1


def test_unknown_unit_semantics_can_fail_closed():
    strict = BridgeConfig(
        own_deck=tuple(DECK),
        opponent_deck=tuple(DECK),
        skip_unknown_entities=False,
    )
    adapter = ObservationAdapter(strict, SEMANTICS)
    current = state(20)
    current["battle"]["allies"][0]["unit"] = "mystery"
    with pytest.raises(ValueError, match="mystery"):
        adapter.build(current, META, actions(), episode_id="episode-test")


class FakeClient:
    def __init__(self):
        self.plays = []

    def play(
        self,
        *,
        hand_index,
        tile_x,
        tile_y,
        frame,
        max_age,
        expected_card_id=None,
    ):
        self.plays.append((hand_index, tile_x, tile_y, frame, max_age))
        return {"card": "knight"}


class FakePolicy:
    def __init__(self, responses=()):
        self.requests = []
        self.responses = list(responses)

    def request(self, payload):
        self.requests.append(copy.deepcopy(payload))
        if payload["op"] == "act" and self.responses:
            return self.responses.pop(0)
        if "observation" in payload:
            return {
                "ok": True,
                "tick": payload["observation"]["tick"],
                "actions": [],
            }
        return {"ok": True}


def play_action(slot=0, card_id=DECK[0], x=4, y=5, offset=1):
    return {
        "owner": 0,
        "kind": "play_card",
        "hand_slot": slot,
        "card_id": card_id,
        "target_kind": "grid",
        "target_grid": [x, y],
        "execute_offset_ticks": offset,
        "next_decision_ticks": 5,
    }


@pytest.mark.parametrize(
    "slot_fields",
    [{}, {"hand_slot": None}, {"hand_slot": "wrong"}, {"hand_slot": 4}],
)
def test_bad_hand_slot_rejects_decision_before_queuing_any_card(slot_fields):
    malformed = play_action(offset=0)
    del malformed["hand_slot"]
    malformed.update(slot_fields)
    client = FakeClient()
    policy = FakePolicy(
        [{"ok": True, "actions": [play_action(offset=0), malformed]}]
    )
    bridge = PolicyBridge(config(), SEMANTICS, client, policy)
    with pytest.raises(ValueError, match="hand_slot"):
        bridge.step(state(90), META, actions())
    assert not bridge.scheduler.queued
    assert not client.plays


def test_policy_bridge_runs_warmup_then_executes_a_model_action():
    client = FakeClient()
    policy = FakePolicy([{"ok": True, "actions": [play_action()]}])
    bridge = PolicyBridge(config(), SEMANTICS, client, policy)

    bridge.step(state(0), META, actions())
    bridge.step(state(5), META, actions())
    bridge.step(state(90), META, actions())
    bridge.step(state(95), META, actions())

    assert [request["op"] for request in policy.requests] == [
        "start",
        "observe",
        "act",
    ]
    assert client.plays == [(0, 4, 5, 96, 1.5)]


def test_policy_bridge_serializes_two_actions_while_pending():
    client = FakeClient()
    policy = FakePolicy(
        [
            {
                "ok": True,
                "actions": [play_action(), play_action(1, DECK[1], 5, 6)],
            }
        ]
    )
    bridge = PolicyBridge(config(), SEMANTICS, client, policy)
    bridge.step(state(90), META, actions())
    bridge.step(state(95), META, actions())
    pending = {"card": "knight", "hand_index": 0}
    bridge.step(state(100) | {"pending_play": pending}, META, actions())
    bridge.step(state(105) | {"pending_play": pending}, META, actions())
    bridge.step(state(110), META, actions())

    assert client.plays == [(0, 4, 5, 96, 1.5), (1, 5, 6, 111, 1.5)]


class ReceiptClient(FakeClient):
    def play(self, *, expected_card_id=None, **kwargs):
        return super().play(**kwargs) | {"frame": kwargs["frame"]}


def test_failed_play_gets_one_retry_at_a_different_current_legal_tile():
    client = ReceiptClient()
    decision = {"ok": True, "actions": [play_action(x=9, y=0, offset=0)]}
    bridge = PolicyBridge(
        config(), SEMANTICS, client, FakePolicy([decision] * 3)
    )
    legal = actions()
    legal["cards"][0]["tiles"] = [[9, 0], [8, 0], [9, 5]]

    bridge.step(state(90), META, legal)
    bridge.step(
        state(95, pending={"card": "knight", "hand_index": 0}), META, legal
    )
    failed = {"frame": 91, "card_id": DECK[0], "status": "failed"}
    bridge.step(state(125) | {"last_play_resolution": failed}, META, legal)

    assert client.plays == [(0, 9, 0, 91, 1.5), (0, 9, 5, 126, 1.5)]

    retry_failed = failed | {"frame": 126}
    bridge.step(
        state(160) | {"last_play_resolution": retry_failed}, META, legal
    )
    bridge.step(state(165) | {"last_play_resolution": failed}, META, legal)
    assert len(client.plays) == 2


@pytest.mark.parametrize(
    ("frame", "card_id", "status"),
    [
        (90, DECK[0], "failed"),
        (91, DECK[1], "failed"),
        (91, DECK[0], "confirmed"),
        (91, DECK[0], "unconfirmed"),
    ],
)
def test_retry_requires_a_matching_failed_receipt(frame, card_id, status):
    client = ReceiptClient()
    decision = {"ok": True, "actions": [play_action(x=9, y=0, offset=0)]}
    bridge = PolicyBridge(
        config(), SEMANTICS, client, FakePolicy([decision] * 2)
    )
    legal = actions()
    legal["cards"][0]["tiles"] = [[9, 0], [9, 5]]
    bridge.step(state(90), META, legal)

    resolution = {"frame": frame, "card_id": card_id, "status": status}
    [result] = bridge.step(
        state(125) | {"last_play_resolution": resolution}, META, legal
    )

    assert result["reason"] == "card_already_submitted"
    assert client.plays == [(0, 9, 0, 91, 1.5)]


def test_policy_bridge_submits_a_card_once_while_it_remains_in_hand():
    client = FakeClient()
    decision = {"ok": True, "actions": [play_action(offset=0)]}
    bridge = PolicyBridge(
        config(), SEMANTICS, client, FakePolicy([decision] * 2)
    )

    bridge.step(state(90), META, actions())
    pending = {"card": "knight", "hand_index": 0}
    bridge.step(state(95, pending=pending), META, actions())
    result = bridge.step(state(290), META, actions())

    assert client.plays == [(0, 4, 5, 91, 1.5)]
    assert result == [
        {
            "status": "dropped",
            "reason": "card_already_submitted",
            "card_id": DECK[0],
        }
    ]


@pytest.mark.parametrize("obscured_screen", ["in_game", "unknown"])
def test_policy_bridge_allows_the_card_back_after_a_confirmed_rotation(
    obscured_screen,
):
    client = FakeClient()
    decision = {"ok": True, "actions": [play_action(offset=0)]}
    bridge = PolicyBridge(
        config(), SEMANTICS, client, FakePolicy([decision] * 3)
    )

    bridge.step(state(90), META, actions())
    obscured = state(91, screen=obscured_screen)
    other_actions = actions()
    other_actions["cards"].pop(0)
    if obscured_screen == "in_game":
        obscured["battle"]["hand"][0]["card_id"] = None
    bridge.step(obscured, META, other_actions)
    assert bridge.step(state(95), META, actions())[0]["status"] == "dropped"

    rotated = state(96)
    rotated["battle"]["hand"][0].update(
        card="fireball", card_id=DECK[4], cost=4
    )
    bridge.step(rotated, META, other_actions)
    assert bridge.step(state(300), META, actions())[0]["status"] == "played"
    assert [play[3] for play in client.plays] == [91, 301]


WAIT_DECISION = {"ok": True, "actions": [{"kind": "wait"}]}


def general_config():
    return BridgeConfig.from_json(ROOT / "bridge/config.json")


def test_general_first_giant_deployment_can_select_the_confirmed_retry_tile():
    # Frame 20 offered Giant at 9 elixir. (9, 0) failed, then (11, 1) landed.
    visual = make_state(
        elixir=9,
        cards=[
            Cards.MINIPEKKA,
            Cards.GIANT,
            Cards.KNIGHT,
            Cards.ARCHERS,
            Cards.FIREBALL,
        ],
        ready=[0, 1, 2, 3],
    )
    snapshot = Observation(20, 1000.0, 0.0, visual, None, 4.65)
    legal = ActionsOut(
        frame=20, blocked_by=None, cards=ActionsOut.legal_cards(visual)
    )
    observation = ObservationAdapter(general_config(), SEMANTICS).build(
        StateOut.of(snapshot).model_dump(mode="json"),
        META,
        legal.model_dump(mode="json"),
        episode_id="live-frame-20",
    )

    masks = observation["action_mask"]["placement_masks"]
    assert not any(masks["0"]["row_major"][0])
    assert masks["0"]["row_major"][1][11]
    assert masks["3"]["row_major"][0][9]


def state_at_elixir(tick, elixir=7, *, pending=None):
    current = state(tick, pending=pending)
    current["battle"]["elixir"] = elixir
    return current


def defense_state(tick, hp, elixir, positions, *, right_hp=1624):
    current = state_at_elixir(tick, elixir)
    battle = current["battle"]
    battle["hand"][2].update(card="arrows", card_id=DECK[3])
    battle["hand"][3].update(card="giant", card_id=DECK[5], cost=5)
    battle["towers"]["left_ally_princess"].update(hp=hp, destroyed=hp == 0)
    battle["towers"]["right_ally_princess"]["hp"] = right_hp
    battle["enemies"] = [
        {
            "unit": name,
            "track_id": track,
            "tile_x": x,
            "tile_y": y,
            "conf": 0.7,
        }
        for name, track, x, y in positions
    ]
    return current


def defense_actions():
    return {
        **actions(),
        "cards": [
            {
                "hand_index": 0,
                "card_id": DECK[0],
                "cost": 3,
                "tiles": [[3, 8], [4, 8], [14, 8]],
            },
            {
                "hand_index": 1,
                "card_id": DECK[1],
                "cost": 3,
                "tiles": [[3, 8], [14, 8]],
            },
            {
                "hand_index": 2,
                "card_id": DECK[3],
                "cost": 3,
                "tiles": [[2, 13], [16, 13], [3, 22]],
            },
            {
                "hand_index": 3,
                "card_id": DECK[5],
                "cost": 5,
                "tiles": [[3, 8], [2, 13]],
            },
        ],
    }


@pytest.fixture
def defense_meta():
    by_id = {card.id_: card for card in Cards.all()}
    return meta([by_id[card_id] for card_id in DECK], "external").model_dump(
        mode="json"
    )


@pytest.mark.parametrize(
    (
        "tick",
        "before_hp",
        "after_hp",
        "elixir",
        "enemies",
        "card_slot",
        "target",
    ),
    [
        (
            1339,
            1413,
            1375,
            6,
            [("spear_goblin", 35, 4, 13), ("spear_goblin", 36, 1, 13)],
            2,
            (2, 13),
        ),
        (3717, 441, 346, 8, [("knight", 168, 3, 10)], 0, (3, 8)),
    ],
)
def test_general_prioritizes_the_pressure_lane_before_the_wait_timeout(
    defense_meta,
    tick,
    before_hp,
    after_hp,
    elixir,
    enemies,
    card_slot,
    target,
):
    client = ReceiptClient()
    card_id = DECK[0] if card_slot == 0 else DECK[3]
    policy = FakePolicy(
        [
            WAIT_DECISION,
            {
                "ok": True,
                "actions": [
                    play_action(card_slot, card_id, *target, offset=0)
                ],
            },
        ]
    )
    bridge = PolicyBridge(general_config(), SEMANTICS, client, policy)
    legal = defense_actions()
    bridge.step(
        defense_state(tick - 7, before_hp, elixir, enemies),
        defense_meta,
        legal,
    )
    bridge.step(
        defense_state(tick, after_hp, elixir, enemies), defense_meta, legal
    )

    first, defense = [
        request for request in policy.requests if request["op"] == "act"
    ]
    assert not first.get("force_act")
    assert defense["force_act"] is True
    placements = defense["observation"]["action_mask"]["placement_masks"]
    assert "3" not in placements  # Giant can only attack buildings.
    assert all(
        not any(row[9:])
        for item in placements.values()
        for row in item["row_major"]
    )
    assert ("2" in placements) == (
        card_slot == 2
    )  # Damage spells need a cluster.
    assert client.plays == [(card_slot, *target, tick + 1, 1.5)]


@pytest.mark.parametrize(
    "case",
    [
        "stable_hp",
        "opposite_lane",
        "new_track",
        "air_without_counter",
        "pending",
    ],
)
def test_general_needs_observed_pressure_and_a_ready_defender(
    defense_meta, case
):
    before = [("knight", 168, 3, 10)]
    after = before
    hp = 346
    legal = defense_actions()
    if case == "stable_hp":
        hp = 441
    elif case == "opposite_lane":
        before = after = [("knight", 168, 14, 10)]
    elif case == "new_track":
        after = [("knight", 169, 3, 10)]
    elif case == "air_without_counter":
        before = after = [("minion", 168, 3, 10)]
        legal["cards"] = legal["cards"][:1]
    first = defense_state(90, 441, 6, before)
    next_state = defense_state(97, hp, 6, after)
    if case == "pending":
        next_state["pending_play"] = {"card": "knight", "hand_index": 0}
    client = ReceiptClient()
    policy = FakePolicy([WAIT_DECISION] * 2)
    bridge = PolicyBridge(general_config(), SEMANTICS, client, policy)

    bridge.step(first, defense_meta, legal)
    bridge.step(next_state, defense_meta, legal)

    assert not any(request.get("force_act") for request in policy.requests)
    assert not client.plays


def test_defense_queues_one_play_and_retries_once_in_the_same_lane(
    defense_meta,
):
    enemies = [("knight", 168, 3, 10)]
    client = ReceiptClient()
    policy = FakePolicy(
        [
            WAIT_DECISION,
            {
                "ok": True,
                "actions": [
                    play_action(offset=0, x=3, y=10),
                    play_action(1, DECK[1], 3, 8, offset=0),
                ],
            },
            WAIT_DECISION,
            WAIT_DECISION,
            WAIT_DECISION,
            WAIT_DECISION,
        ]
    )
    bridge = PolicyBridge(general_config(), SEMANTICS, client, policy)
    legal = defense_actions()
    # (3, 11) is closer to the failed tap, but behind the approaching knight.
    legal["cards"][0]["tiles"] = [[3, 10], [3, 11], [4, 8], [14, 8]]
    bridge.step(defense_state(90, 750, 6, enemies), defense_meta, legal)
    bridge.step(defense_state(97, 650, 6, enemies), defense_meta, legal)
    pending = defense_state(102, 625, 6, enemies)
    pending["pending_play"] = {"card": "knight", "hand_index": 0}
    bridge.step(pending, defense_meta, legal)
    failed = {"frame": 98, "card_id": DECK[0], "status": "failed"}
    [retry] = bridge.step(
        defense_state(120, 500, 6, enemies) | {"last_play_resolution": failed},
        defense_meta,
        legal,
    )
    for tick, hp in [(125, 475), (130, 450), (135, 425)]:
        bridge.step(
            defense_state(tick, hp, 6, enemies)
            | {"last_play_resolution": failed | {"frame": 121}},
            defense_meta,
            legal,
        )

    assert retry["retry"] is True
    assert client.plays == [(0, 3, 10, 98, 1.5), (0, 4, 8, 121, 1.5)]
    assert (
        sum(bool(request.get("force_act")) for request in policy.requests) == 1
    )


def test_general_forces_one_decision_after_two_seconds_of_eligible_wait():
    client = FakeClient()
    decision = {"ok": True, "actions": [play_action(offset=0)]}
    policy = FakePolicy([WAIT_DECISION] * 8 + [decision, WAIT_DECISION])
    bridge = PolicyBridge(general_config(), SEMANTICS, client, policy)

    for tick in range(90, 136, 5):
        bridge.step(state_at_elixir(tick), META, actions())

    requests = [r for r in policy.requests if r["op"] == "act"]
    assert [r["observation"]["tick"] for r in requests] == list(
        range(90, 136, 5)
    )
    assert [
        r["observation"]["tick"] for r in requests if r.get("force_act")
    ] == [130]
    assert client.plays == [(0, 4, 5, 131, 1.5)]


@pytest.mark.parametrize(
    "interruption", ["low_elixir", "no_legal_card", "pending", "unknown"]
)
def test_general_restarts_wait_timer_when_eligibility_is_interrupted(
    interruption,
):
    policy = FakePolicy([WAIT_DECISION] * 20)
    bridge = PolicyBridge(general_config(), SEMANTICS, FakeClient(), policy)

    for tick in range(90, 130, 5):
        bridge.step(state_at_elixir(tick), META, actions())

    interrupted_actions = actions()
    interrupted_state = state_at_elixir(127)
    if interruption == "low_elixir":
        interrupted_state["battle"]["elixir"] = 6
    elif interruption == "no_legal_card":
        interrupted_actions["cards"] = []
    elif interruption == "pending":
        interrupted_state["pending_play"] = {"card": "knight", "hand_index": 0}
    else:
        interrupted_state = state(127, screen="unknown")
    bridge.step(interrupted_state, META, interrupted_actions)

    for tick in range(130, 176, 5):
        bridge.step(state_at_elixir(tick), META, actions())

    forced = [r for r in policy.requests if r.get("force_act")]
    assert [r["observation"]["tick"] for r in forced] == [170]


def test_general_does_not_accumulate_wait_with_a_queued_play():
    decision = {"ok": True, "actions": [play_action(offset=50)]}
    policy = FakePolicy(
        [WAIT_DECISION] * 7 + [decision] + [WAIT_DECISION] * 25
    )
    client = FakeClient()
    bridge = PolicyBridge(general_config(), SEMANTICS, client, policy)

    for tick in range(90, 226, 5):
        bridge.step(state_at_elixir(tick), META, actions())

    forced = [r for r in policy.requests if r.get("force_act")]
    assert [r["observation"]["tick"] for r in forced] == [220]
    assert client.plays == [(0, 4, 5, 176, 1.5)]


def test_general_only_forces_cards_outside_repeat_submission_protection():
    knight = {"ok": True, "actions": [play_action(offset=0)]}
    archers = {
        "ok": True,
        "actions": [play_action(1, DECK[1], 5, 6, offset=0)],
    }
    policy = FakePolicy(
        [knight] + [WAIT_DECISION] * 8 + [archers] + [WAIT_DECISION] * 10
    )
    client = FakeClient()
    bridge = PolicyBridge(general_config(), SEMANTICS, client, policy)

    for tick in range(90, 186, 5):
        bridge.step(state_at_elixir(tick), META, actions())

    [forced] = [r for r in policy.requests if r.get("force_act")]
    assert forced["observation"]["tick"] == 135
    assert forced["observation"]["action_mask"]["hand_slots"] == [
        False,
        True,
        False,
        False,
    ]
    assert client.plays == [(0, 4, 5, 91, 1.5), (1, 5, 6, 136, 1.5)]


def test_bridge_can_keep_unmodified_wait_behavior_in_other_profiles():
    policy = FakePolicy([WAIT_DECISION] * 10)
    bridge = PolicyBridge(config(), SEMANTICS, FakeClient(), policy)

    for tick in range(90, 136, 5):
        bridge.step(state_at_elixir(tick), META, actions())

    assert not any(r.get("force_act") for r in policy.requests)


def test_general_does_not_count_a_full_wait_window_without_a_decision():
    policy = FakePolicy([WAIT_DECISION] * 10)
    bridge = PolicyBridge(general_config(), SEMANTICS, FakeClient(), policy)

    bridge.step(state_at_elixir(90), META, actions())
    for tick in range(140, 181, 5):
        bridge.step(state_at_elixir(tick), META, actions())

    forced = [r for r in policy.requests if r.get("force_act")]
    assert [r["observation"]["tick"] for r in forced] == [180]


def test_policy_bridge_ends_the_episode_outside_battle():
    policy = FakePolicy()
    bridge = PolicyBridge(config(), SEMANTICS, FakeClient(), policy)
    bridge.step(state(0), META, actions())
    bridge.step(state(screen="end_of_game"), META, actions())
    assert [request["op"] for request in policy.requests] == ["start", "end"]
