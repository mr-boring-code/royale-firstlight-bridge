# BuildABot to FirstLight bridge

The bridge converts visual BuildABot state to FirstLight's recurrent FAIR `observation.v1` format. It sends legal plays to the external-policy API and reads a separate screen-based outcome for each tap. See the [Windows setup](../README.md) for the CMD launcher.

## Runtime settings

- `own_deck` contains the eight equipped card IDs in the same order as `bot.deck`. The runner checks them against `/api/meta`.
- `opponent_deck` supplies the policy's opponent deck prior. The visual detector does not know the opponent's full deck at the start.
- `tower_max_hitpoints` supplies positive maximum HP when the tower's maximum has not been observed. A destroyed tower remains inactive with zero current HP.
- `force_act_after_wait` requests a legal play after a two-second WAIT streak at seven or more elixir. It requires a playable card and a clear submission queue.
- `prioritize_defense` can act after a WAIT when the same enemy is tracked across two observations and the friendly princess tower in that lane loses HP. It limits candidates to cards and tiles that cover that threat and adds one early play per tracked wave.
- `model_decision` logs the decoded action, `force_act`, and the defensive lane when selected. `play_resolution` records the screen-based outcome.

Confirmed or inconclusive submissions remain protected until the card leaves a complete hand. A confirmed failure can be retried once at a different legal tile. A defensive retry is limited to the original defensive coverage.

## Data limits

The adapter receives visual hand, elixir, tower HP, and detected enemy positions. It infers the tail of the card cycle, keeps unobserved entity HP unknown, and uses BuildABot's visual placement masks. Unknown unit labels are counted and skipped by default. Change `skip_unknown_entities` to `false` to surface them as an error.

## Offline validation

From a source checkout, build the scheduler with Rust 1.82 or newer and a native linker before running the bridge checks.

```cmd
uv run python -m tools.build_scheduler
uv run python -m bridge.runner --validate
uv run pytest tests/test_bridge.py tests/test_bridge_contract.py tests/test_bridge_runner.py
```

The FirstLight contract test expects a configured FirstLight environment beside this checkout.
