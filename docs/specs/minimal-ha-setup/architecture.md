# Architecture — Minimal HA setup

## 1. Component map

```
Supervisor discovery ─► hassio / hassio_confirm ─┐
Manual ────────────────► user (URL + token) ─────┤
                                                  ▼
                                          connection probe
                                    (health + snapshot +
                                     topology + devices +
                                     nesting proposals)
                                                  │
                                                  ▼
                                     cts step (per CT):
                                       parent dropdown
                                       (+ inferred default)
                                       enabled checkbox
                                                  │
                                                  ▼
                              build_topology_update (minimal merge)
                                                  │
                              PUT /topology ─► POST /topology/confirm
                                                  │
                                                  ▼
                                    create entry (5 keys)
```

Runtime:

```
coordinator (poll snapshot + health, devices every 20th)
        │
        ├──► match predicate: results ∩ resolvable state entity ─► real HA device
        │                                    │
        │                                    ▼
        │                       4 entities attached to real device
        │                       (power, energy, running, source)
        │
        └──► global/hub entities (15) ─► hub device
```

## 2. What is removed

| Area | Removed | Kept |
| --- | --- | --- |
| Setup steps | `settings`, `channels`, `confirm` | `user`, `hassio`, `hassio_confirm`, `reconfigure` |
| Options steps | `init` settings fields, `device_config`, `device_config_details`, per-device `channels`/`confirm` branch | options flow either removed entirely or reduced to no-op/reconfigure (see decision D5) |
| Config keys written | `scan_interval`, `stale_after`, `unavailable_after`, `energy_entities`, `device_links`, `auto_placement`, `configure_device` | `base_url`, `api_token`, `ct_assignments`, `topology_confirmed`, `topology_version` |
| CT assignment fields | `role`, `phase`, `polarity`, `measurement_multiplier`, `paired_ct_id`, `alias_of_ct_id`, `device_id` | `parent_ct_id`, `enabled` (+ `ct_id` identity) |
| Entities | 6 of 10 per-device sensors (`confidence`, `confidence_tier`, `sample_count`, `model_validity`, `operating_stage`, `last_inference`, `data_quality` → actually 7; keep only power/energy/source, plus `running` binary), synthetic per-device device | power, energy, source, running; 15 global; hub device |
| Energy toggle | `create_energy_sensor` field, `merge_energy_choice`, `energy_enabled` gating | always-on energy sensor |
| Docs/tests | per-device form docs, obsolete tests | engine-total energy tests, entity-id stability |

Note on the per-device sensor trim: current per-device sensors are `power`, `energy`, `source`, `confidence`, `confidence_tier`, `sample_count`, `model_validity`, `operating_stage`, `last_inference`, `data_quality` (10) plus binary `running`. We keep `power`, `energy`, `source` + `running`. The other 7 are dropped.

## 3. Data flow for the CT step

1. `_probe_engine` (config_flow) calls `health()`, `snapshot()`, and tolerantly `topology()`, `devices()`, `nesting_candidates()`.
2. `apply_nesting_candidates` attaches proposals to a **copy** of the topology as `channel["metadata"]["nesting_candidates"]` / `["alias_candidates"]`.
3. `normalise_channels` is fixed to **preserve** `metadata` so `suggested_parent` works (fixes the live defect where it was always `[]`).
4. The CT step, per channel:
   - parent options = all other channels that are not descendants of this CT (`descendant_ids`);
   - default = stored parent, else unambiguous `suggested_parent`, else none;
   - user may override or accept the inferred default.
5. On finish, `build_topology_update` takes the engine topology as the base and, for each enabled assignment, sets only `parent_ct_id` (and `topology_status` handling per confirm). Other engine fields are left verbatim.

## 4. Match predicate and entity placement

- Inputs: `coordinator.data.results` (device → latest `InferenceResult`) and `coordinator.device_configurations` / metadata from `GET /devices` (polled every 20 cycles, `coordinator.py:462-474`).
- Match: for a device id in results, gather `configuration.state_entity_ids` + `configuration.load_entity_ids`; resolve each via `homeassistant.helpers.entity_registry`; a device is matched if at least one resolves to a registry entry with a non-null `device_id` whose device is **not** owned by this integration (exclude synthetic devices).
- Placement: create the four entities with `device_info` pointing at that real device's identifiers/device_id (the existing `sensor.py:394-421` binding path). Do not create any `(DOMAIN, f"{entry_id}_{device_id}")` synthetic device.
- Unmatched: skip entity creation entirely (no synthetic fallback).

Rationale: the App already records the matched state entity in `DeviceConfiguration.state_entity_ids` when `discover_placements` applies (`auto_placement.py:241-261`), so resolving it is the authoritative "matched by the App" signal. `configured_by == "auto"` is not currently exposed in `/devices` payload (`main.py:1597-1621`), so we do not rely on it.

## 5. Technology choices

- Keep the existing platform architecture (`sensor.py`, `binary_sensor.py`, `button.py`, `coordinator.py`); change only the creation loops and definitions used.
- Reuse existing entity definitions and `published_energy` / availability logic — no new energy integration code.
- Keep `voluptuous` + HA selectors for the two-step form; pure validation still lives in `flow_logic.py` (unit-testable without HA installed).
- Keep `CONTRACT_VERSION` untouched — this change does not alter the engine API contract (only how the client writes topology and publishes entities).

## 6. Risks / tensions

- **Inference vs "never invents wiring":** the engine documents that it never writes parent links. This spec uses its *proposals* as defaults, which is inference-by-suggestion, not invention; ambiguous cases are left unset. See decision D3.
- **Engine overwrites CT fields:** if `build_topology_update` is not carefully reduced, it will reset role/phase/etc. to `unknown` (the current behaviour), destroying discovery data. Task-04 covers this explicitly.
- **HA device ownership:** adding entities to a device owned by another integration is supported via `device_id`/identifiers, but the device must not be redefined (no `via_device`, no model/name changes).
- **No entity-removal path:** stale entities from devices that stop matching remain (unchanged from today). Explicitly out of scope.
- **Options flow fate:** removing all its steps may leave a meaningless options screen. Decision D5 resolves this (remove options flow entirely; use `reconfigure` for URL/token).
