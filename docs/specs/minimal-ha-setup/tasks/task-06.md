# task-06 — Entities: match predicate, trimmed set, no synthetic devices

**Wave:** 4 · **Depends on:** task-05 · **Owner:** build agent

## Objective
Create per-device entities only for App-matched devices, attached to the real HA device, limited to power/energy/running/source, with no synthetic "Inferred load" devices.

## Context
`sensor.py`/`binary_sensor.py` create a synthetic device per snapshot device (`sensor.py:302-314`, `binary_sensor.py:179-186`) and 10 sensors + 1 binary each (`entity_defs.py:16-109,219-225`), gated only by "device id in results". The energy sensor is suppressed when `create_energy_sensor=false` (`sensor.py:96-99`). Binding to a real HA device already exists (`sensor.py:394-421`).

## Scope
In scope: match predicate, per-device entity set, device_info, energy gating removal. Out of scope: global/hub entities (unchanged), coordinator (task-05), confirm button recovery behaviour (verify only).

## Files owned
- `custom_components/wattmosaic/sensor.py`
- `custom_components/wattmosaic/binary_sensor.py`
- `custom_components/wattmosaic/entity_defs.py`
- `custom_components/wattmosaic/button.py` (only verify confirm button still works with the five-key entry)

## Steps
1. Implement the match predicate from `interfaces.md §4` using coordinator device configurations + entity registry: device in `results` AND at least one `state_entity_ids`/`load_entity_ids` resolves to a non-integration-owned HA device. Skip all unmatched devices.
2. In the per-device creation loops, replace the synthetic device identifier/model with the matched real device's identifiers/device_id so entities attach to it. Do not call `async_get_or_create` with `(DOMAIN, f"{entry_id}_{device_id}")` anywhere. Keep unique ids `f"{entry_id}_{device_id}_{key}"` for stability.
3. Trim per-device entities to `power`, `energy`, `source` (sensors) and `running` (binary). Remove the 7 dropped sensor definitions from the creation path (`confidence`, `confidence_tier`, `sample_count`, `model_validity`, `operating_stage`, `last_inference`, `data_quality`). Leave their definition constants only if still needed by globals (they are per-device only — remove).
4. Remove the energy gating: delete the `if key == "energy" and not energy_enabled(...): continue` branch (`:96-99`); every matched device gets the energy sensor. Keep `published_energy` / restore / availability behaviour intact.
5. Keep global/hub entities (15) and the confirm-topology button unchanged. Verify `button.py` availability logic doesn't require the removed `ct_assignments` richness (it only needs the key present, which the five-key entry provides).

## Tests
- New source-shape test: no synthetic device identifier/model emitted; only 3 per-device sensor keys + 1 binary in creation path.
- New match-predicate test (mocked coordinator + entity registry): matched device → 4 entities attached to real device; unmatched → 0 entities.
- `tests/integration/test_ha_energy_availability.py` and `test_entity_id_stability.py` must remain green (energy pass-through semantics unchanged).
- `tests/integration/test_hub_device_link.py`: hub wiring still correct for the remaining entities.

## Acceptance criteria
- No synthetic per-device device is created.
- Matched device → exactly `power`, `energy`, `running`, `source` on its real device; unmatched → none.
- Energy sensor always present for matched devices; no toggle read anywhere.
- Global/hub entities unchanged.
- Tests green.
