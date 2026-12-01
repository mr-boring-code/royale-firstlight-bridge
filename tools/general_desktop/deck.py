"""Parse and store the ordered deck shared by the two local engines."""

import json
import os
import re
import tempfile
from collections.abc import Collection, Iterable
from dataclasses import replace
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

from bridge.config import BridgeConfig
from clashroyalebuildabot.actions import actions_for_deck
from clashroyalebuildabot.config import Config
from clashroyalebuildabot.detectors.card_detector import art_embeddings
from clashroyalebuildabot.game.cards import DECK_SIZE, Card, Cards

CARD_BY_ID = {card.id_: card for card in Cards.all()}
CHINESE_NAMES = {
    "knight": "骑士",
    "archers": "弓箭手",
    "minions": "亡灵",
    "arrows": "万箭齐发",
    "fireball": "火球",
    "giant": "巨人",
    "goblin_hut": "哥布林小屋",
    "goblin_cage": "哥布林牢笼",
    "goblins": "哥布林",
    "musketeer": "火枪手",
    "minipekka": "迷你皮卡",
    "cannon": "加农炮",
    "valkyrie": "女武神",
    "baby_dragon": "飞龙宝宝",
    "mirror": "镜像法术",
}


class DeckError(ValueError):
    pass


def card_name(card: Card) -> str:
    return CHINESE_NAMES.get(card.name, card.name.replace("_", " ").title())


def parse_link(clipboard: str) -> tuple[int, ...]:
    text = clipboard.strip()
    links = re.findall(
        r"""(?:https?://|clashroyale://)[^\s<>"'，。！？、）】]+""",
        text,
        re.IGNORECASE,
    )
    if len(links) != 1:
        raise DeckError("请在游戏里复制一条卡组分享链接，再点导入。")
    try:
        url = urlsplit(links[0])
        if (
            url.scheme == "https"
            and url.netloc.lower() == "link.clashroyale.com"
        ):
            query = url.query
            if not query.lower().startswith("clashroyale://copydeck?"):
                decoded = unquote(query)
                if decoded.lower().startswith("clashroyale://copydeck?"):
                    query = decoded
            if query.lower().startswith("clashroyale://copydeck?"):
                url = urlsplit(query)
            elif not re.fullmatch(r"/deck(?:/[a-zA-Z-]+)?/?", url.path):
                raise DeckError("这不是皇室战争的卡组分享链接。")
        elif url.scheme != "clashroyale":
            raise DeckError("这不是皇室战争的卡组分享链接。")
        if url.scheme == "clashroyale" and (
            url.netloc.lower() != "copydeck" or url.path
        ):
            raise DeckError("这不是皇室战争的卡组分享链接。")
        params = parse_qs(url.query, keep_blank_values=True)
    except DeckError:
        raise
    except ValueError as error:
        raise DeckError("无法读取卡组分享链接。") from error
    if len(params.get("deck", [])) != 1:
        raise DeckError("链接必须包含一套完整卡组。")
    ids = params["deck"][0].split(";")
    if len(ids) != DECK_SIZE or any(
        not re.fullmatch(r"[0-9]{8}", value) for value in ids
    ):
        raise DeckError("链接必须包含八个有效的卡牌编号。")
    if "slots" in params:
        slots = params["slots"]
        if len(slots) != 1 or slots[0] != ";".join(["0"] * DECK_SIZE):
            raise DeckError(
                "当前版本支持普通卡组。请在游戏里移除进化或英雄槽后再复制。"
            )
    if "tt" in params and params["tt"] != ["159000000"]:
        raise DeckError(
            "当前版本仅支持默认公主塔。请在游戏里换回默认公主塔再复制。"
        )
    return tuple(map(int, ids))


def validated_settings(
    ids: Iterable[int],
    buildabot: Config,
    bridge: BridgeConfig,
    policy_cards: Collection[int],
) -> tuple[list[Card], Config, BridgeConfig]:
    ids = tuple(ids)
    if len(ids) != DECK_SIZE or any(
        type(card_id) is not int for card_id in ids
    ):
        raise DeckError("卡组必须包含八个有效的卡牌编号。")
    if len(set(ids)) != DECK_SIZE:
        repeats = dict.fromkeys(
            CARD_BY_ID.get(i) or i for i in ids if ids.count(i) > 1
        )
        names = "、".join(
            str(card) if isinstance(card, int) else card_name(card)
            for card in repeats
        )
        raise DeckError(f"卡组里有重复卡牌：{names}。")
    cards = []
    unsupported = []
    known_art = art_embeddings()
    for card_id in ids:
        card = CARD_BY_ID.get(card_id)
        if card is None:
            unsupported.append(str(card_id))
        elif (
            card.name == "mirror"
            or card.name not in known_art
            or card_id not in policy_cards
        ):
            unsupported.append(f"{card_name(card)}（{card_id}）")
        else:
            cards.append(card)
    if unsupported:
        raise DeckError(
            f"当前识别模型或 General 不支持：{'、'.join(unsupported)}。"
        )
    config = buildabot.model_copy(deep=True)
    config.bot.deck = [card.name for card in cards]
    if (
        tuple(action.CARD.id_ for action in actions_for_deck(config.bot.deck))
        != ids
    ):
        raise DeckError("BuildABot 无法按分享顺序加载这套卡组。")
    return cards, config, replace(bridge, own_deck=ids)


def load_ids(path: Path, default: Iterable[int]) -> Iterable[int]:
    if not path.exists():
        return default
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, list):
        raise DeckError("桌面版保存的卡组格式无效。请导入一套卡组重新保存。")
    return data


def save_ids(path: Path, ids: Iterable[int]) -> None:
    with tempfile.NamedTemporaryFile(
        mode="w",
        encoding="utf-8",
        dir=path.parent,
        prefix=".deck-",
        suffix=".tmp",
        delete=False,
    ) as file:
        pending = file.name
        try:
            json.dump(list(ids), file)
            file.write("\n")
            file.close()
            os.replace(pending, path)
        finally:
            if os.path.exists(pending):
                os.unlink(pending)
