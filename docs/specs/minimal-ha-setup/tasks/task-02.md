# task-02 — Minimal topology merge

**Wave:** 1 · **Depends on:** task-01 · **Owner:** build agent

## Objective
Rewrite `build_topology_update` so it sets only `parent_ct_id` and `enabled` on the engine's channels, leaving every discovery-derived field untouched, and validates parent integrity before writing.

## Context
The current `build_topology_update` overwrites role/phase/polarity/pair/alias/multiplier/device with user assignments, defaulting them to `unknown` etc. (`flow_logic.py:1000-1090`, `config_flow.py:630-648`). With the rich CT form removed, those assignments no longer exist; a naive reuse would destroy discovery data.

## Scope
In scope: the topology-update builder and its validation. Out of scope: the flow that calls it (task-03), coordinator replay (task-05).

## Files owned
- `custom_components/wattmosaic/flow_logic.py` (only `build_topology_update` and any directly needed validation helpers)

## Steps
1. Base the output on a deep copy of the input topology (`version`, `channels`, `devices`, `notes`, etc. preserved).
2. For each channel: if its `ct_id` is in assignments, set `parent_ct_id = a["parent_ct_id"]` and `enabled = a["enabled"]`; leave all other fields byte-identical to the input. Do not remove channels.
3. Validate before returning: every non-null parent exists in channels, is a container (`main`/`branch`), and no parent cycle is introduced (reuse `descendant_ids`). On failure raise the existing validation error consumed by the flow.
4. Preserve the `notes` behaviour (flow passes a note about the wizard) but make note text neutral ("Updated from the Home Assistant integration") since there is no confirmation decision to record.
5. Do not call `PUT`/`confirm` here — that stays in the flow (task-03).

## Tests
- `tests/integration/test_ha_integration.py` → `TestTopologyUpdate` (rewrite): given a topology whose channels have non-default role/phase/polarity/pair/alias/multiplier/device, assert the updated topology returns those fields unchanged and only `parent_ct_id`/`enabled` differ; assert version/devices preserved; assert cycle/unknown-parent raises.

## Acceptance criteria
- Non-parent channel fields are byte-identical to input after update.
- Parent cycles and unknown/non-container parents are rejected.
- No network calls from the builder.
- Tests green.
