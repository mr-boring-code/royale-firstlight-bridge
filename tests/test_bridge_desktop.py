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
