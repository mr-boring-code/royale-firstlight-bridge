import json
import subprocess
from pathlib import Path

from bridge.config import BridgeConfig
from bridge.observation import ObservationAdapter
from tests.test_bridge import DECK, META, SEMANTICS, actions, state

FIRSTLIGHT = Path(__file__).resolve().parents[2] / "FirstLight_CR"
PYTHON = FIRSTLIGHT / ".venv/Scripts/python.exe"


def test_bridge_payload_satisfies_firstlight_contracts():
    config = BridgeConfig(own_deck=tuple(DECK), opponent_deck=tuple(DECK))
    adapter = ObservationAdapter(config, SEMANTICS)
    observation = adapter.build(
        state(90), META, actions(), episode_id="contract-test"
    )
    payload = {
        "observation": observation,
        "episode": config.episode("contract-test"),
    }
    code = """
import json, sys
from native_runner.contracts import EpisodeConfigV1, ObservationV1
payload = json.load(sys.stdin)
observation = ObservationV1.from_mapping(payload['observation'])
episode = EpisodeConfigV1.from_mapping(payload['episode'])
print(json.dumps({'tick': observation.tick, 'entities': len(observation.entities), 'deck': episode.deck0}))
"""
    completed = subprocess.run(
        [str(PYTHON), "-c", code],
        cwd=FIRSTLIGHT,
        input=json.dumps(payload),
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=30,
    )
    assert completed.returncode == 0, completed.stderr
    result = json.loads(completed.stdout)
    assert result == {"tick": 90, "entities": 1, "deck": DECK}
