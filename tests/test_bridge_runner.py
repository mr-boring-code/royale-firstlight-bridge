import io
import json
from email.message import Message
from urllib.error import HTTPError

import pytest

from bridge.config import BridgeConfig
from bridge.runner import BuildABotClient, BuildABotHttpError, validate
from tests.test_bridge import DECK


class Response:
    def __init__(self, payload):
        self.body = io.BytesIO(json.dumps(payload).encode())

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self):
        return self.body.getvalue()


def test_client_submits_a_play_with_frame_and_age(monkeypatch):
    captured = {}

    def open_request(request, timeout):
        captured["request"] = request
        captured["timeout"] = timeout
        return Response({"card": "knight"})

    monkeypatch.setattr("bridge.runner.urlopen", open_request)
    client = BuildABotClient("http://localhost:8000/api", timeout=3)

    result = client.play(
        hand_index=1, tile_x=4, tile_y=5, frame=42, max_age=1.5
    )

    assert result == {"card": "knight"}
    assert captured["request"].full_url == "http://localhost:8000/api/play"
    assert captured["timeout"] == 3
    assert json.loads(captured["request"].data) == {
        "hand_index": 1,
        "tile_x": 4,
        "tile_y": 5,
        "frame": 42,
        "max_age": 1.5,
    }


def test_client_preserves_play_rejection_reason(monkeypatch):
    def reject(request, timeout):
        raise HTTPError(
            request.full_url,
            409,
            "Conflict",
            Message(),
            io.BytesIO(b'{"reason":"play_pending","message":"pending"}'),
        )

    monkeypatch.setattr("bridge.runner.urlopen", reject)
    with pytest.raises(BuildABotHttpError) as caught:
        BuildABotClient("http://localhost:8000/api").play(
            hand_index=0, tile_x=4, tile_y=5, frame=1, max_age=1
        )
    assert caught.value.status == 409
    assert caught.value.reason == "play_pending"


def test_validate_checks_local_checkpoint_and_semantics():
    config = BridgeConfig(own_deck=tuple(DECK), opponent_deck=tuple(DECK))
    semantics = validate(config)
    assert semantics["schema"] == "firstlight-buildabot-unit-map.v1"
    assert "knight" in semantics["units"]


@pytest.mark.parametrize("action_frame", [41, 42])
def test_http_snapshot_requires_same_battle_frame(monkeypatch, action_frame):
    client = BuildABotClient("http://localhost:8000/api")
    state = {"screen": "in_game", "frame": 42}
    actions = {"frame": action_frame, "cards": []}
    monkeypatch.setattr(client, "state", lambda: state)
    monkeypatch.setattr(client, "actions", lambda: actions)

    assert client.snapshot() == (
        (state, actions) if action_frame == 42 else None
    )
