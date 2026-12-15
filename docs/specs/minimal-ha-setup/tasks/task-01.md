# task-01 — Config keys and reduced CT assignment shape

**Wave:** 1 · **Depends on:** none · **Owner:** build agent

## Objective
Stop producing removed config keys and reduce the CT assignment payload to `{parent_ct_id, enabled}`, while preserving nesting metadata needed for parent inference.

## Context
Today the flow writes nine config keys and a nine-field CT assignment (`const.py:40-64`, `flow_logic.py:600-612`). `normalise_channels` drops `metadata` (`flow_logic.py:300-323`), which makes `suggested_parent` always return empty — a live defect. The minimal flow needs only five keys, two CT fields, and working nesting suggestions.

## Scope
In scope: constants, pure logic helpers for channel normalisation and assignment shape, nesting inference helper. Out of scope: config flow steps (task-03), topology PUT merge (task-02), coordinator readers (task-05).

## Files owned
- `custom_components/wattmosaic/const.py`
- `custom_components/wattmosaic/flow_logic.py` (only: `normalise_channels`, `assignment_defaults`, `normalise_assignment`, `validate_assignments`, new parent-inference helper)

## Steps
1. In `const.py`: keep `CONF_BASE_URL`, `CONF_API_TOKEN`, `CONF_CT_ASSIGNMENTS`, `CONF_TOPOLOGY_CONFIRMED`, `CONF_TOPOLOGY_VERSION`. Remove the other CONF_* definitions only if no remaining code references them (check `grep -r` across `custom_components/` first; if still referenced by coordinator during the transition, leave the constant but ensure no writer emits it — task-05 removes the readers).
2. `normalise_channels`: copy `channel["metadata"]` when present (dict) into the normalised channel. Add a test-visible guarantee that nesting proposals survive.
3. Reduce `assignment_defaults(channel, stored)` to return only `{"parent_ct_id": ..., "enabled": ...}`: parent from stored → engine `channel["parent_ct_id"]` → unambiguous nesting proposal → `None`; enabled default `True`.
4. Add helper `inferred_parent(channel, channels, nesting_response)` returning the single unambiguous `candidate_parents[ct_id]` value when exactly one candidate and ct_id not in `ambiguous`/`not_inferable`; else `None`. Reuse `descendant_ids`/cycle logic to exclude invalid parents.
5. Reduce `normalise_assignment` and `validate_assignments` to the two fields; validation only checks parent exists, is a container, and introduces no cycle. Drop role/phase/polarity/pair/alias/multiplier validation.
6. Leave `merge_energy_choice`/`energy_enabled` in place for now (task-05 removes their consumers). `auto_placement_enabled` / `placement_request_parameters` are dead under decision D6 and are deleted in task-04 with the options flow.

## Tests
- `tests/unit/test_config_flow_logic.py` (rewrite beginning): `normalise_channels` preserves metadata; `inferred_parent` returns sole candidate, returns `None` when ambiguous/absent; reduced `assignment_defaults`/`normalise_assignment`/`validate_assignments` behaviour; cycle rejection.

## Acceptance criteria
- A nesting proposal survives `normalise_channels` and produces a parent default.
- Assignment dicts contain only `parent_ct_id` and `enabled`.
- No writer emits removed config keys (grep of flow writers).
- `python -m pytest -q` green for the new unit tests.
