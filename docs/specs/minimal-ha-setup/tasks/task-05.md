# task-05 — Coordinator: drop energy/link reads, expose match inputs

**Wave:** 3 · **Depends on:** task-02, task-03 · **Owner:** build agent

## Objective
Make the coordinator work with the fresh five-key entry and expose device configuration metadata needed by the match predicate.

## Context
`coordinator.py` reads `CONF_ENERGY_ENTITIES` (`:175`), `CONF_DEVICE_LINKS` (`:187,246,274`) and thresholds (`:116-120`), and replays topology from `ct_assignments` (`:301-324`). With the new entry, energy/link keys are absent (energy must default on), thresholds must use `DEFAULT_*`, and replay must use the reduced assignment shape. `sensor.py` task-06 needs the `/devices` configuration payload for matching.

## Scope
In scope: coordinator config reads, topology replay inputs, device metadata exposure. Out of scope: entity creation (task-06), flow writers (task-03).

## Files owned
- `custom_components/wattmosaic/coordinator.py`
- `custom_components/wattmosaic/entity_values.py` (only energy/link helpers that become dead)

## Steps
1. Remove the `CONF_ENERGY_ENTITIES` read (`device_configuration()` at `:161-177`) so `device_configuration()` returns the engine configuration without merging a local toggle; energy entities are always enabled.
2. Remove `CONF_DEVICE_LINKS` reads (`:187,246,274`) and the state-link replay inputs that depend on them; the App-provided state entities in the engine configuration are the sole source for matching.
3. Keep threshold reads with `DEFAULT_*` fallbacks (`:116-120`) — with absent keys these already produce correct defaults; no code change needed beyond leaving them.
4. Keep topology replay (`:300-324`) reading `ct_assignments`, `topology_confirmed`, `topology_version`, but update it for the reduced assignment shape from `build_topology_update` (task-02). Preserve idempotency (version drift detection).
5. Ensure the coordinator exposes, per device, the `configuration` payload from `GET /devices` (already fetched every 20th poll, `:462-474`) in a form the match predicate can consume (e.g. `device_configurations` map). Preserve `device_names`/`device_areas` usage.

## Tests
- `tests/integration/test_topology_push.py`: replay with reduced assignments; no `device_links`/`energy_entities` in entry; `reason="no_assignments"` for empty declaration.
- `tests/integration/test_learning_status.py`: remove `energy_entities` from options payload.
- `tests/integration/test_ha_integration.py` → `TestEnergyWiring` rewrite: energy default-on with no toggle key.

## Acceptance criteria
- Fresh five-key entry: thresholds are `DEFAULT_*`, energy enabled, no device-link logic.
- Replay still PUTs/confirms topology from reduced assignments and detects version drift.
- Match-consumable device configurations are available.
- Tests green.
