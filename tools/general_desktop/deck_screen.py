"""Read the visible eight-card roster on this MuMu game's Decks page."""

from functools import cache

import cv2
import numpy as np

from clashroyalebuildabot.detectors.card_detector import (
    CardDetector,
    art_embeddings,
)
from clashroyalebuildabot.detectors.screen_detector import screen_thumbnail
from clashroyalebuildabot.game.cards import Cards
from clashroyalebuildabot.utils.image import resize

from .deck import DeckError

SIZE = (720, 1280)
THUMB_SIZE = (12, 6)
# Stable regions from the local client's Decks header, deck controls, and empty
# default Princess Tower card frame. Each is a 12×6 RGB thumbnail.
DECK_HEADER = (
    (76, 100, 345, 166),
    "2c9cd42e9ad32e9ad32e9ad32e9ad42e9bd42e9bd42e9bd42e9ad42e9ad42e9ad42799cd2c8bcc2c8acc2c8acc3382b93084be2c8acc2c82be2c8acc2c8acc2c8acc2c8acc2a8ecd2481c52481c42481c48dadc5a2b2be7999b099aab76f94af4380ad2481c42481c42385c71d78be1e78be1e78be78a1c1c8ced2aeb3b68fa2b1919ba35d8fb51e78be1e78be1c7cc0136cb5136db4136db540719842647f4166854b688145647c246599136db4136db51471b80d65af0d65af0d65af0d65af0d65af0d65af0d65af0d65af0d65af0d65af0d65af0e6ab2",
)
DECK_CONTROLS = (
    (537, 182, 624, 257),
    "0172f90362d7034fb4044bad034cae034caf034caf034cae044bad0451b70365dd0073fb0563d804409b09429b3f6aaf406baf4068adbac5e4829ccb3761aa04409a04439f0468e2075fcf03439e124ca1658ac2698bc46888c0d7e1f8a9bce15e82bf06459e04439e0664da065ac90346a10648a33f6eb688a5d3aab8d8446caf3c6db33568b20347a30345a1065ed30756c60346a20f4ea46c90c6b9c9e8cad5ef6c8ec76c8fc76488c20849a20345a20658cf0458d70756be034dac024ca90249a60e4da4014dab024dab024ca9034ead0758c30356d8",
)
PRINCESS_TOWER = (
    (566, 1040, 670, 1147),
    "55667641434256504059514522211e201c192e271f211a1418141230292154442f8882787e7d9caca99247403e3c2a2156392b58392b3f342c573f34422a20211c192b251f473b32a7a9b0626b6c5c4c4846312c5a3628a6634b89584358392c4e3226301e17130e0e17120e343b42523d44ad6450ae6c55a65c4df6b093d18d71b3846c654b3d5941361f1714221d18959faa49434a965a4f8d4f3daa604cd38c6fcf8a6cda9276df947ccf917735221a201b17767e9b373c52493a3d69473f8b5d4899674f8055427850434a35351d1a29231f2750422e",
)

CARD_BOXES = tuple(
    (25 + x, 329 + y, 168 + x, 504 + y)
    for y in (0, 280)
    for x in (0, 174, 348, 522)
)


def matches(
    frame: np.ndarray,
    reference: tuple[tuple[int, int, int, int], str],
    threshold: float,
) -> bool:
    box, encoded = reference
    pixels = (
        screen_thumbnail(frame, box, THUMB_SIZE).astype(np.float32).ravel()
    )
    expected = np.frombuffer(bytes.fromhex(encoded), dtype=np.uint8)
    return float(np.mean(np.abs(pixels - expected))) < threshold


@cache
def card_vectors() -> tuple[tuple[str, ...], np.ndarray]:
    known = dict(art_embeddings())
    # The installed embeddings contain exactly identical art under these
    # aliases. Use the normal card's label for the ordinary Decks screen.
    del known["fire_spirits"]
    del known["raging_prince"]
    return tuple(known), np.stack(tuple(known.values()))


@cache
def embedder() -> CardDetector:
    return CardDetector(())


def read_deck_png(raw: bytes) -> tuple[int, ...]:
    if not raw.startswith(b"\x89PNG\r\n\x1a\n"):
        raise DeckError("MuMu 没有返回有效的游戏截图。")
    decoded = cv2.imdecode(
        np.frombuffer(raw, dtype=np.uint8), cv2.IMREAD_COLOR
    )
    if decoded is None:
        raise DeckError("MuMu 截图无法解码，请重试。")
    frame = resize(cv2.cvtColor(decoded, cv2.COLOR_BGR2RGB), SIZE)
    if not (
        matches(frame, DECK_HEADER, 22) and matches(frame, DECK_CONTROLS, 22)
    ):
        raise DeckError(
            "请打开游戏底部的卡牌页，选中「卡组（Decks）」并回到页面顶部。"
        )
    if not matches(frame, PRINCESS_TOWER, 28):
        raise DeckError(
            "画面未确认使用默认公主塔。请检查塔兵，并让卡组页完整显示。"
        )

    names, vectors = card_vectors()
    crops = [
        frame[top:bottom, left:right]
        for left, top, right, bottom in CARD_BOXES
    ]
    similarities = embedder().embed(crops) @ vectors.T
    cards = []
    for slot, scores in enumerate(similarities, 1):
        runner_up, best = np.argsort(scores)[-2:]
        if scores[best] < 0.72 or scores[best] - scores[runner_up] < 0.14:
            raise DeckError(
                f"第 {slot} 张牌看不清。请关掉弹窗，确保八张牌完整显示后重试。"
            )
        name = names[best]
        if name == "blank" or "_ev" in name:
            raise DeckError(
                f"第 {slot} 张牌为空或显示为进化形态。请在游戏里使用普通卡组。"
            )
        try:
            cards.append(Cards.by_name(name))
        except KeyError as error:
            raise DeckError(f"第 {slot} 张牌的形态目前不受支持。") from error
    if len(set(cards)) != len(CARD_BOXES):
        raise DeckError("识别结果有重复卡牌。请确认八张牌完整显示后重试。")
    return tuple(card.id_ for card in cards)
