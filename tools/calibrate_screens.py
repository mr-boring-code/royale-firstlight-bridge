"""Calibrate ScreenDetector button thumbnails against this client build.

The bundled BUTTON_HASHES were generated from the author's screenshots of an
older game UI. Our client draws the same buttons slightly differently (font,
size, padding), so the fixed boxes fall outside the default match threshold.
This tool takes a screenshot of a known screen and regenerates the thumbnail
for the button that screen shows, writing it to ``screen_overrides.json`` at
the repository root, which ``ScreenDetector`` merges over the defaults.

Usage:
    python tools/calibrate_screens.py <screenshot.png> <button>
        <button> is one of: battle, play_again, ok, centre_ok, result_ok
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import TYPE_CHECKING

from clashroyalebuildabot.constants import screenshot as S
from clashroyalebuildabot.detectors.screen_detector import (
    THUMBNAIL_SIZE,
    _differs,
    screen_thumbnail,
)
from clashroyalebuildabot.utils.image import load, resize

if TYPE_CHECKING:
    import numpy as np

ROOT = Path(__file__).resolve().parent.parent
OVERRIDES = ROOT / "screen_overrides.json"

BOXES = {
    "battle": S.LOBBY_BATTLE_BOX,
    "play_again": S.RESULTS_PLAY_AGAIN_BOX,
    "ok": S.RESULTS_OK_BOX,
    "centre_ok": S.RESULTS_CENTRE_OK_BOX,
    "result_ok": S.RESULTS_CENTRE_OK_BOX,
}


def to_hex(thumbnail: np.ndarray) -> str:
    return "".join(
        f"{int(value):02x}" for value in thumbnail.reshape(-1, 3).flatten()
    )


def main(argv: list[str]) -> int:
    if len(argv) < 3:
        print(__doc__)
        return 2
    path, button = argv[1], argv[2]
    if button not in BOXES:
        print(f"unknown button {button!r}; choose from {sorted(BOXES)}")
        return 2
    image = load(path)
    height, width = image.shape[:2]
    if (width, height) != (S.SCREENSHOT_WIDTH, S.SCREENSHOT_HEIGHT):
        image = resize(image, (S.SCREENSHOT_WIDTH, S.SCREENSHOT_HEIGHT))
        print(f"resized {path} to {S.SCREENSHOT_WIDTH}x{S.SCREENSHOT_HEIGHT}")
    thumb = screen_thumbnail(image, BOXES[button], THUMBNAIL_SIZE)
    data = {}
    if OVERRIDES.exists():
        data = json.loads(OVERRIDES.read_text(encoding="utf-8"))
    data[button] = to_hex(thumb)
    OVERRIDES.write_text(
        json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    print(f"wrote {button} thumbnail from {path} -> {OVERRIDES}")
    print(f"box {BOXES[button]} size {THUMBNAIL_SIZE}")

    from clashroyalebuildabot.constants.screen_hashes import BUTTON_HASHES
    from clashroyalebuildabot.utils.thumbnail import from_hex

    reference = from_hex(
        BUTTON_HASHES.get(button, BUTTON_HASHES["ok"]), THUMBNAIL_SIZE
    )
    print(f"diff against bundled reference: {_differs(thumb, reference):.2f}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
