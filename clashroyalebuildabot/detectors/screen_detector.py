"""Tell which screen a frame shows from a few fixed parts of it.

A battle is recognised by its HUD, read with the models the bot reads it
with anyway: the timer shows a time, read for sure, and the elixir bar is
there (its number, or its pink fill). Both are needed. The timer stays on
screen, frozen, through the end-of-battle animation and onto the results
screen, after the card and elixir bars have gone; and menus have pink of
their own. Deciding from the frame itself means the bot plays as soon as a
battle starts and stops as soon as it ends.

Outside a battle, the bot only acts on three screens: the lobby, where it
taps Battle, and the two layouts of the results screen, where it taps Play
Again or OK. Each is recognised by its buttons, which look the same whatever
the arena, event or background behind them. Anything else is UNKNOWN, which
the bot waits through.

Each button check compares a small thumbnail of where the button should be
with its own thumbnail, in constants/screen_hashes.py. All of it costs next
to nothing, so every frame is classified as it arrives.
"""

import json
from pathlib import Path

import numpy as np

from clashroyalebuildabot.constants.screen_hashes import BUTTON_HASHES
from clashroyalebuildabot.constants.screenshot import (
    ELIXIR_NUMBER_BOX,
    LOBBY_BATTLE_BOX,
    RESULTS_CENTRE_OK_BOX,
    RESULTS_OK_BOX,
    RESULTS_PLAY_AGAIN_BOX,
    TIMER_BOX,
)
from clashroyalebuildabot.detectors import (
    digit_model,
    elixir_reader,
    timer_reader,
)
from clashroyalebuildabot.game import ScreenName
from clashroyalebuildabot.utils.image import Box, crop
from clashroyalebuildabot.utils.logger import logger
from clashroyalebuildabot.utils.thumbnail import from_hex, thumbnail

CALIBRATION_PATH = (
    Path(__file__).resolve().parents[2] / "screen_overrides.json"
)

THUMBNAIL_SIZE = (16, 6)
CALIBRATION_KEYS = frozenset(
    {"battle", "desktop_battle", "ok", "play_again", "centre_ok", "result_ok"}
)
# Current English lobby UI. Only the button and selected navigation icon
# are sampled. Both anchors must match for the new lobby layout.
LOBBY_TAB_BOX = (164, 592, 207, 628)
LOBBY_TAB_SIZE = (8, 6)
LOBBY_TAB = from_hex(
    "748a94afc9d3e1f0f47485957a8e9fc0d9e6eaf8fc7c8a994b657d859ba7a5bbc9baccdbc0d4e3d9edf58a9ba5476684516674495d6f97a5b8c0cfe0dcedf8b6c1ca51626f526a797c5f37b0a184c1cdded1e0eda9b7ccd5dde8ecd278787c5f435b6e9f7f51d8bc8a6a777e8a8372deb25cb565514e5d793d7294415d74635748636a647d6f4d646c6657455ca24b50",
    LOBBY_TAB_SIZE,
)
MODERN_BATTLE = from_hex(
    "fbb800ded1b7d6cbbcd5bb84cbb68cd1ba88d5b979eee5d2cfb06cf3efe6cdb687cfb57dd6c6a6d4c3a1fab700ffbb00ffbb00e9d4a4e5ddd1c8b695cbbeaaeae4d9b29767d9cbb0a78443e8e0d3b79a64d0be9ceae5dce2daccf3b202ffbb00ffbb00e9d5a6ddd2c2d4c9b9ede8dfece6dcdbae3fe9d29be8ad11e9dec5e2b84dc7b493ebe5dbb79e73f9b600ffbb00ffbb00be8e1fb1872eb3800baa780da97910d79c06bf890aeead02b27f0ed89d05bd8607ae7b0ab98612ffbb00ffbb00ffbb00ffbb00ffbb00ffbb00ffbb00ffbb00ffbb00ffbb00ffbb00ffbb00ffbb00ffbb00ffbb00ffbb00ffbb00ffbb00ffbb00ffbb00ffbb00ffbb00ffbb00ffbb00ffbb00ffbb00ffbb00ffbb00ffbb00ffbb00ffbb00ffbb00ffbb00ffbb00",
    THUMBNAIL_SIZE,
)
LOBBY_TAB_LIMIT = 18
CALIBRATED_BUTTON_LIMIT = 12

# How sure of the time the timer model must be to call it a battle. On
# battle frames it's 0.99 or more; on menus it reads nothing.
BATTLE_TIMER_CONFIDENCE = 0.95


def screen_thumbnail(
    image: np.ndarray, box: Box, size: tuple[int, int] = THUMBNAIL_SIZE
) -> np.ndarray:
    """A box of the frame as colour pixels, 16x6 unless ``size`` is given."""
    return thumbnail(crop(image, box), size)


def _differs(a: np.ndarray, reference: np.ndarray) -> float:
    """Mean difference per colour channel, out of 255."""
    return float(np.mean(np.abs(a.astype(np.float32) - reference)))


def load_calibration(path: Path | None = None) -> dict[str, str]:
    """Per-install button thumbnails, as name -> hex, from screen_overrides.json.

    A different game build draws the same buttons a few pixels differently,
    which pushes an otherwise correct button past the match threshold. The
    file is produced by tools/calibrate_screens.py from a screenshot of the
    screen in question, and missing names keep the bundled thumbnails.
    """
    target = Path(path) if path is not None else CALIBRATION_PATH
    if not target.exists():
        return {}
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        logger.warning(f"Ignoring unusable {target}: {e!s}")
        return {}
    return {
        name: value
        for name, value in data.items()
        if isinstance(value, str) and name in CALIBRATION_KEYS
    }


class ScreenDetector:
    def __init__(
        self, threshold: float = 20, calibration: bool = True
    ) -> None:
        # On real frames a button matches its thumbnail within 5, and
        # anything else differs by 38 or more.
        self.threshold = threshold
        hashes = dict(BUTTON_HASHES)
        # The centred OK uses the same bundled appearance as the results OK
        # until this client supplies its own calibration.
        hashes["centre_ok"] = hashes["ok"]
        hashes["result_ok"] = hashes["ok"]
        if calibration:
            # A different game build draws the same buttons a few pixels
            # differently. tools/calibrate_screens.py records this
            # install's version of them in screen_overrides.json.
            hashes.update(load_calibration())
        self.references = {
            name: from_hex(value, THUMBNAIL_SIZE)
            for name, value in hashes.items()
        }
        self.timer = digit_model.load(
            timer_reader.MODEL_PATH, timer_reader.CHARS
        )
        self.elixir = digit_model.load(elixir_reader.MODEL_PATH)

    def lobby_calibration(self, image: np.ndarray) -> np.ndarray | None:
        """Collect a button only on the selected Battle tab with a gold button."""
        if self.run(image) != ScreenName.UNKNOWN or not self._lobby_tab(image):
            return None
        button = screen_thumbnail(image, LOBBY_BATTLE_BOX)
        red, green, blue = button.astype(np.int16).transpose(2, 0, 1)
        gold = (red > 195) & (green > 125) & (red - green > 20) & (blue < 85)
        light_text = (red > 160) & (green > 155) & (blue > 115)
        if gold[-2:].mean() < 0.8 or light_text[:3, 2:-2].mean() < 0.18:
            return None
        return button

    def _lobby_tab(self, image: np.ndarray) -> bool:
        actual = screen_thumbnail(image, LOBBY_TAB_BOX, LOBBY_TAB_SIZE)
        return _differs(actual, LOBBY_TAB) < LOBBY_TAB_LIMIT

    def _modern_lobby(self, image: np.ndarray) -> bool:
        if not self._lobby_tab(image):
            return False
        actual = screen_thumbnail(image, LOBBY_BATTLE_BOX)
        calibrated = self.references.get("desktop_battle")
        return _differs(actual, MODERN_BATTLE) < self.threshold or (
            calibrated is not None
            and _differs(actual, calibrated) < CALIBRATED_BUTTON_LIMIT
        )

    def in_battle(self, image: np.ndarray) -> bool:
        """The timer shows a time, read for sure, and the elixir bar is
        there."""
        ((text, confidence),) = self.timer.read_scored(
            [crop(image, TIMER_BOX)]
        )
        if (
            timer_reader.parse(text) is None
            or confidence < BATTLE_TIMER_CONFIDENCE
        ):
            return False
        (number,) = self.elixir.read([crop(image, ELIXIR_NUMBER_BOX)])
        return number is not None or elixir_reader.bar_shows(image)

    def _shows(self, image: np.ndarray, button: str, box: Box) -> bool:
        diff = _differs(screen_thumbnail(image, box), self.references[button])
        return diff < self.threshold

    def run(self, image: np.ndarray) -> ScreenName:
        if self.in_battle(image):
            return ScreenName.IN_GAME
        if self._shows(image, "ok", RESULTS_OK_BOX) and self._shows(
            image, "play_again", RESULTS_PLAY_AGAIN_BOX
        ):
            return ScreenName.END_OF_GAME
        if self._shows(
            image, "centre_ok", RESULTS_CENTRE_OK_BOX
        ) or self._shows(image, "result_ok", RESULTS_CENTRE_OK_BOX):
            return ScreenName.BYPASS_END_OF_GAME
        if self._shows(
            image, "battle", LOBBY_BATTLE_BOX
        ) or self._modern_lobby(image):
            return ScreenName.LOBBY
        return ScreenName.UNKNOWN
