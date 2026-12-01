"""Expose the installed FirstLight service and its local deck validation."""

import json
import sys
from typing import Any

import torch
from native_runner.arena import NATIVE_BUILDING_FOOTPRINTS_V15
from native_runner.contracts import EpisodeConfigV1
from native_runner.training.v4.factory import build_episode_tensorizer_v4
from native_runner.training.v4.serve_policy import (
    PolicyService,
    load_policy_v4,
)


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


def main() -> None:
    checkpoint, device = sys.argv[1:]
    torch.set_num_threads(1)
    loaded = load_policy_v4(checkpoint, device=device)
    service = PolicyService(loaded, device=device)
    try:
        for line in sys.stdin:
            try:
                request = json.loads(line)
                if request["op"] == "catalog":
                    result = {
                        "ok": True,
                        "cards": loaded.model.catalog.raw_card_ids,
                        "building_offsets": {
                            card_id: footprint.model_subcell_offset
                            for card_id, footprint in NATIVE_BUILDING_FOOTPRINTS_V15.items()
                        },
                    }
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
            except (ValueError, TypeError, KeyError) as error:
                service.end()
                result = {"ok": False, "error": str(error)}
            print(json.dumps(result), flush=True)
    finally:
        service.end()


if __name__ == "__main__":
    main()
