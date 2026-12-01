"""Expose the installed FirstLight service and its local deck validation."""

import inspect
import json
import sys
from typing import Any

import torch
from native_runner.arena import NATIVE_BUILDING_FOOTPRINTS_V15
from native_runner.contracts import EpisodeConfigV1, ObservationV1
from native_runner.training.v4.expert import FIRST_POLICY_DECISION_TICK
from native_runner.training.v4.factory import build_episode_tensorizer_v4
from native_runner.training.v4.policy_session import (
    PolicySessionV4,
    load_policy_v4,
)
from native_runner.training.v4.serve_policy import PolicyService


def add_visual_building_footprints(observation: dict[str, Any]) -> None:
    """Supply native building geometry while retaining the visual tile mask."""
    for entry in observation["action_mask"]["placement_masks"].values():
        if entry["algorithm"] != "buildabot-visual-tiles-v1":
            continue
        footprint = NATIVE_BUILDING_FOOTPRINTS_V15.get(entry["card_id"])
        if footprint is not None:
            entry.update(
                footprint_width_tiles=footprint.width_tiles,
                footprint_height_tiles=footprint.height_tiles,
                model_subcell_offset=footprint.model_subcell_offset,
            )


class VisualPolicyService(PolicyService):
    """Honor force_act from the visual bridge on the pinned stock checkout."""

    def handle(self, request: dict[str, Any]) -> dict[str, Any]:
        if request["op"] != "act" or "force_act" not in request:
            return super().handle(request)
        force_act = request["force_act"]
        if not isinstance(force_act, bool):
            raise ValueError("force_act must be a boolean")
        if self.session is None:
            raise ValueError("start an episode before inference")
        observation = ObservationV1.from_mapping(request["observation"])
        if observation.owner != self.session.actor_owner:
            raise ValueError(
                "observation owner differs from the active episode"
            )
        if observation.tick < FIRST_POLICY_DECISION_TICK:
            raise ValueError("use observe during the initial warmup ticks")
        decision = self.session.decide(observation, force_act=force_act)
        return {
            "ok": True,
            "tick": observation.tick,
            "actions": [
                action.to_dict() for action in decision.decoded.actions
            ],
            "inference_ms": decision.inference_ms,
        }


def main() -> None:
    checkpoint, device = sys.argv[1:]
    torch.set_num_threads(1)
    loaded = None
    service = None
    try:
        for line in sys.stdin:
            try:
                request = json.loads(line)
                if request["op"] == "environment":
                    result = {"ok": True, "torch": torch.__version__}
                elif request["op"] == "compatibility":
                    if (
                        "force_act"
                        not in inspect.signature(
                            PolicySessionV4.decide
                        ).parameters
                    ):
                        raise ValueError(
                            "FirstLight policy is missing force_act"
                        )
                    result = {"ok": True}
                elif request["op"] == "catalog":
                    if device == "cuda" and not torch.cuda.is_available():
                        raise ValueError(
                            "CUDA 不可用。可以切换到 CPU 并重新验证。"
                        )
                    loaded = load_policy_v4(checkpoint, device=device)
                    service = VisualPolicyService(loaded, device=device)
                    result = {
                        "ok": True,
                        "cards": loaded.model.catalog.raw_card_ids,
                        "building_offsets": {
                            card_id: footprint.model_subcell_offset
                            for card_id, footprint in NATIVE_BUILDING_FOOTPRINTS_V15.items()
                        },
                    }
                elif service is None:
                    raise ValueError(
                        "load the General checkpoint before inference"
                    )
                elif request["op"] == "validate_deck":
                    episode = EpisodeConfigV1.from_mapping(request["episode"])
                    tensorizer = build_episode_tensorizer_v4(
                        episode, actor_owner=0
                    )
                    result = {"ok": True, "deck": list(tensorizer.deck)}
                else:
                    if request["op"] in {"start", "observe", "act"}:
                        add_visual_building_footprints(request["observation"])
                    result = service.handle(request)
            except (
                ValueError,
                TypeError,
                KeyError,
                RuntimeError,
                OSError,
            ) as error:
                if service is not None:
                    service.end()
                result = {"ok": False, "error": str(error)}
            print(json.dumps(result), flush=True)
    finally:
        if service is not None:
            service.end()


if __name__ == "__main__":
    main()
