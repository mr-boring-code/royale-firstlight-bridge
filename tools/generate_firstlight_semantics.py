"""Generate the frozen BuildABot-unit to FirstLight-archetype mapping.

Run with the BuildABot environment:

    uv run python tools/generate_firstlight_semantics.py

The input is the sibling FirstLight_CR checkout's verified competitive
catalog. Ambiguous visual names are reported instead of guessed.
"""

from __future__ import annotations

import argparse
import gzip
import json
import re
from collections import defaultdict
from pathlib import Path

from clashroyalebuildabot.detectors.unit_detector import DETECTOR_UNITS

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_FIRSTLIGHT = ROOT.parent / "FirstLight_CR"
DEFAULT_OUTPUT = ROOT / "bridge" / "semantics.json"

# Visual names whose card/runtime name changed. Values are exact runtime form
# names from model_catalogs.json.gz, never inferred by stripping suffixes.
FORM_ALIASES = {
    "bandit": "Assassin",
    "brawler": "GoblinBrawler",
    "dart_goblin": "BlowdartGoblin",
    "elite_barbarian": "AngryBarbarian",
    "elixir_golem_large": "ElixirGolem4",
    "elixir_golem_medium": "ElixirGolem2",
    "elixir_golem_small": "ElixirGolem1",
    "golden_knight": "GoldenKnight",
    "goblin_drill": "GoblinDrill",
    "guard": "SkeletonWarrior",
    "ice_spirit": "IceSpirits",
    "lava_pup": "LavaPups",
    "lumberjack": "RageBarbarian",
    "magic_archer": "EliteArcher",
    "ram_rider": "RamRider",
    "royal_ghost": "Ghost",
    "royal_recruit": "Recruit",
    "rune_giant": "GiantBuffer",
    "skeleton_barrel": "DartBarrell",
    "sparky": "ZapMachine",
}


def normalize(value: str) -> str:
    return re.sub(r"[^a-z0-9]", "", value.casefold())


def read_json_gzip(path: Path) -> dict:
    return json.loads(gzip.decompress(path.read_bytes()))


def card_aliases(spec: dict) -> set[str]:
    attributes = spec.get("attributes") or {}
    aliases = {spec["name"]}
    for key in ("Name", "IconFile", "Stats", "TID"):
        value = attributes.get(key)
        if isinstance(value, str) and value:
            aliases.add(value.removeprefix("TID_SPELL_"))
    image = attributes.get("HighresImageFilename")
    if isinstance(image, str) and image:
        aliases.add(Path(image).stem)
    return aliases


def generate(firstlight: Path) -> dict:
    data_root = firstlight / "native_runner" / "data" / "competitive"
    catalogs = read_json_gzip(data_root / "model_catalogs.json.gz")
    specs = read_json_gzip(data_root / "card_specs.json.gz")["specs"]
    archetype = catalogs["catalogs"]["entity_archetype_catalog"]
    global_by_form = {
        name: int(global_id)
        for global_id, name in archetype["character_global_ids"]
    }
    metadata = {
        row["archetype_key"]: row for row in archetype["archetype_metadata"]
    }

    candidates: dict[str, set[tuple[int, str]]] = defaultdict(set)
    for name, global_id in global_by_form.items():
        candidates[normalize(name)].add((global_id, f"form:{name}"))
    for spec in specs:
        forms = spec.get("summoned_forms") or []
        if len(forms) != 1 or forms[0] not in global_by_form:
            continue
        row = (global_by_form[forms[0]], f"form:{forms[0]}")
        for alias in card_aliases(spec):
            candidates[normalize(alias)].add(row)

    units = {}
    unresolved = {}
    for unit in DETECTOR_UNITS:
        options = set(candidates.get(normalize(unit.name), set()))
        explicit = FORM_ALIASES.get(unit.name)
        if explicit is not None:
            if explicit not in global_by_form:
                raise ValueError(
                    f"explicit form {explicit!r} is absent from the catalog"
                )
            options = {(global_by_form[explicit], f"form:{explicit}")}
        if len(options) != 1:
            unresolved[unit.name] = [
                {"native_data_global_id": global_id, "archetype_key": key}
                for global_id, key in sorted(options)
            ]
            continue
        global_id, key = next(iter(options))
        child_kind = metadata.get(key, {}).get("child_kind")
        units[unit.name] = {
            "native_data_global_id": global_id,
            "archetype_key": key,
            "entity_kind": child_kind or unit.category.value,
        }

    return {
        "schema": "firstlight-buildabot-unit-map.v1",
        "source_release": catalogs["source_release"],
        "entity_archetype_catalog_id": catalogs["catalog_ids"][
            "entity_archetype_catalog"
        ],
        "name_normalization": "lowercase_ascii_alnum",
        "missing_policy": "error",
        "units": dict(sorted(units.items())),
        "unresolved": dict(sorted(unresolved.items())),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--firstlight", type=Path, default=DEFAULT_FIRSTLIGHT)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    args = parser.parse_args()
    mapping = generate(args.firstlight)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(
        json.dumps(mapping, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    print(f"wrote {len(mapping['units'])} units to {args.output}")
    print(f"unresolved: {', '.join(mapping['unresolved']) or 'none'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
