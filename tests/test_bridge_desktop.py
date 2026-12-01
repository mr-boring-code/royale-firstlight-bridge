from unittest.mock import Mock

import cv2
import numpy as np
import pytest

from clashroyalebuildabot.game.cards import Cards
from clashroyalebuildabot.game.screens import ScreenName
from tools.general_desktop import deck_screen
from tools.general_desktop.deck import DeckError
from tools.general_desktop.runtime import BattleGate


def test_deck_read_disarms_and_requires_a_new_confirmed_lobby():
    gate = BattleGate(Mock())
    gate.observe(ScreenName.LOBBY)
    gate.observe(ScreenName.LOBBY)
    gate.observe(ScreenName.UNKNOWN)
    gate.begin_deck_read()
    gate.observe(ScreenName.IN_GAME)
    assert gate.phase == "reading_deck"
    assert not gate.armed

    gate.end_deck_read()
    gate.observe(ScreenName.IN_GAME)
    assert gate.phase == "spectating"
    with pytest.raises(DeckError, match="正在对局"):
        gate.begin_deck_read()


def test_deck_page_reads_cards_row_by_row(monkeypatch):
    names = (
        "archers",
        "goblin_hut",
        "giant",
        "knight",
        "fireball",
        "arrows",
        "goblins",
        "goblin_cage",
    )
    width, height = deck_screen.SIZE
    picture = np.zeros((height, width, 3), dtype=np.uint8)
    for slot, (left, top, right, bottom) in enumerate(deck_screen.CARD_BOXES):
        picture[top:bottom, left:right] = slot + 1
    _, data = cv2.imencode(".png", picture)
    vectors = np.eye(len(names))
    model = Mock()
    model.embed.side_effect = lambda crops: vectors[
        [int(crop[0, 0, 0]) - 1 for crop in crops]
    ]
    monkeypatch.setattr(deck_screen, "matches", lambda *_args: True)
    monkeypatch.setattr(deck_screen, "card_vectors", lambda: (names, vectors))
    monkeypatch.setattr(deck_screen, "embedder", lambda: model)
    assert deck_screen.read_deck_png(data.tobytes()) == tuple(
        Cards.by_name(name).id_ for name in names
    )


def test_existing_battle_and_settlement_do_not_arm_a_second_match():
    emit = Mock()
    gate = BattleGate(emit)
    for screen in (ScreenName.IN_GAME, ScreenName.UNKNOWN, ScreenName.IN_GAME):
        gate.observe(screen)
        assert gate.phase == "spectating"
    gate.observe(ScreenName.BYPASS_END_OF_GAME)
    gate.observe(ScreenName.LOBBY)
    gate.observe(ScreenName.LOBBY)
    assert gate.phase == "finished_existing"
    assert not gate.armed

    gate = BattleGate(emit)
    for screen in (
        ScreenName.LOBBY,
        ScreenName.LOBBY,
        ScreenName.UNKNOWN,
        ScreenName.IN_GAME,
        ScreenName.END_OF_GAME,
        ScreenName.LOBBY,
        ScreenName.LOBBY,
        ScreenName.IN_GAME,
    ):
        gate.observe(screen)
    assert gate.phase == "finished"
    assert emit.call_args_list.count((("phase", "playing"),)) == 1


def test_choose_mumu_requires_explicit_choice_for_multiple_running(
    monkeypatch, tmp_path
):
    from tools.general_desktop import runtime
    from tools.general_desktop.first_run import SetupOptions

    first = runtime.MuMuInstance("1", "First", "12.0", "127.0.0.1:16416", True)
    second = runtime.MuMuInstance(
        "2", "Second", "12.0", "127.0.0.1:16448", True
    )
    other = runtime.MuMuInstance("3", "Other", "15.0", "127.0.0.1:16480", True)
    stopped = runtime.MuMuInstance("4", "Saved", "12.0", "", False)
    monkeypatch.setattr(
        runtime.MuMu, "discover", lambda: [first, second, other, stopped]
    )
    options = SetupOptions(tmp_path)
    emit = Mock()
    launcher = runtime.Runtime(emit, Mock(), options)
    launcher.commands.put(("choose_device", "3"))
    launcher.commands.put(("choose_device", "2"))
    assert launcher.choose_device(options) == second
    emit.assert_any_call("phase", "choose_device")

    options.complete = True
    options.instance_id = stopped.index
    assert launcher.choose_device(options) == stopped


@pytest.mark.parametrize("launch_code", [0, 61003])
def test_saved_mumu_can_resolve_adb_after_launch_without_game_input(
    monkeypatch,
    launch_code,
):
    from threading import Event

    from tools.general_desktop import runtime

    mumu = runtime.MuMu("", "4")
    info = Mock(
        side_effect=[
            {"is_process_started": False},
            {
                "is_process_started": False,
                "is_android_started": False,
                "adb_host_ip": "127.0.0.1",
                "adb_port": 16384,
            },
            {
                "is_process_started": True,
                "is_android_started": False,
                "pid": 34,
                "adb_host_ip": "127.0.0.1",
                "adb_port": 16384,
            },
            {
                "is_process_started": True,
                "is_android_started": True,
                "pid": 34,
                "adb_host_ip": "127.0.0.1",
                "adb_port": 16448,
            },
        ]
    )
    launch = Mock()
    if launch_code:
        launch.side_effect = runtime.subprocess.CalledProcessError(
            launch_code, "MuMuManager launch"
        )
    target = Mock(side_effect=["device", "1"])
    monkeypatch.setattr(mumu, "info", info)
    monkeypatch.setattr(mumu, "connect", Mock())
    monkeypatch.setattr(runtime.subprocess, "run", launch)
    monkeypatch.setattr(runtime, "target", target)
    assert mumu.prepare(Event(), Event())
    assert mumu.owned == (launch_code == 0)
    assert mumu.device == "127.0.0.1:16448"
    assert all(call.args[0] == mumu.device for call in target.call_args_list)
    assert launch.call_args.args[0][-1] == "launch"
    assert [call.args[1:] for call in target.call_args_list] == [
        ("get-state",),
        ("shell", "getprop", "sys.boot_completed"),
    ]


@pytest.mark.parametrize(
    "result",
    [ScreenName.END_OF_GAME, ScreenName.BYPASS_END_OF_GAME, ScreenName.LOBBY],
)
def test_finished_session_ignores_late_battle_and_lobby_frames(result):
    emit = Mock()
    gate = BattleGate(emit)
    for screen in [
        ScreenName.LOBBY,
        ScreenName.LOBBY,
        ScreenName.IN_GAME,
        result,
    ]:
        gate.observe(screen)
    phase = gate.phase
    assert phase == (
        "lobby_after" if result == ScreenName.LOBBY else "finished"
    )
    emit.reset_mock()
    for screen in [
        ScreenName.IN_GAME,
        ScreenName.LOBBY,
        ScreenName.LOBBY,
        ScreenName.IN_GAME,
    ]:
        gate.observe(screen)
    assert gate.phase == phase
    emit.assert_not_called()
