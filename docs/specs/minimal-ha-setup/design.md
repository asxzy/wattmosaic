# Design — Minimal HA setup

## 1. Problem statement

Investigation of the current integration established:

- Setup = connection → `settings` (3 polling thresholds) → `channels` (one dialog per CT with 9 fields: role, phase, polarity, parent, multiplier, pair, alias, device, enabled) → `confirm` (multiline summary + uncertainty checkbox) (`config_flow.py:8-20,493-668`).
- Options = settings + `auto_placement` + `configure_device`, plus a `device_config` → `device_config_details` branch with ~17 fields that sends a `set_device_configuration` engine command and stores an energy toggle and device link (`config_flow.py:971-1170`).
- The config entry stores 9 keys (`const.py:40-64`); the coordinator merges `{**data, **options}` (`coordinator.py:115`).
- Device/entity creation: 1 hub + 1 synthetic "Inferred load" device per snapshot device, 10 sensors + 1 binary each, plus 15 global entities (`sensor.py:91-105`, `entity_defs.py:16-109,219-253`). There is no removal path.
- The energy sensor republishes the engine's lifetime `InferenceResult.energy_kwh` verbatim (`sensor.py:521-529`), gated by a per-device `create_energy_sensor` toggle (`CONF_ENERGY_ENTITIES`, `coordinator.py:175` → `sensor.py:96-99`), which defaults to ON.
- CT/device discovery is automatic at engine startup (`main.py:680-764`, `discovery.py:208-459`), producing a `candidate` topology. Matching HA fixtures to CT rows is a separate opt-in engine analysis (`discover_placements`) gated by the App's `auto_placement` option, writing `DeviceConfiguration(configured_by="auto", state_entity_ids=[...], monitored_by_ct_ids=[...])` (`auto_placement.py:241-261`).
- Parent/child wiring (`parent_ct_id`) is the one CT fact the engine never infers into the topology; `GET /topology/nesting` returns read-only proposals and the user must supply the link (`contracts.py:1544-1548`, `main.py:1860-2012`).

User decisions (this session):

> "I think we only need to add the CT. Potentially with parent/child info. All other info and the energy sensor should be handled automatically."
>
> Setup: **Connection + CTs only.** Remove per-device energy toggle; auto-create kWh sensors for devices discovered/matched by the App. Pain: both the per-device form and the number of HA devices/entities. Migration: **break and re-add.**
>
> Entity reduction: **attach a trimmed set (power + energy + running + source) to App-matched real devices; drop unmatched devices entirely.**
>
> CT source: **user provides CTs and optionally parent/child; when not provided, CT relationship should be inferred.**

## 2. Goal

A fresh setup asks only for the connection and the CT list (with an optional parent per CT). Everything else — device discovery/matching, energy sensors, sensor placement, polling defaults — is automatic. The resulting Home Assistant device/entity registry is small and contains only App-matched devices.

## 3. Non-goals

- Engine behaviour, App UI, inference/learning semantics (see README).
- Engine-side per-device configuration (the `set_device_configuration` command survives).
- Backward compatibility / migration of config entries (users re-add).

## 4. Functional design

### 4.1 Setup flow (two user-facing steps)

| Step | id | Asked | On submit |
| --- | --- | --- | --- |
| Connection | `user` | `base_url` (URL), `api_token` (optional password, never pre-filled) | validate locally, set unique id = normalised base URL, abort if duplicate, probe engine |
| Discovery | `hassio` / `hassio_confirm` | confirm of announced host/port; optional `api_token` password when the App requires one | same probe; empty token for an unprotected engine; token re-probed and stored on the flow when supplied |
| CTs | `cts` | one dialog per CT: a parent dropdown (prefilled from inference when unambiguous); plus "enabled" checkbox; **no other fields** | store minimal assignment, advance to next CT |
| Finish | (automatic) | nothing | write `PUT /topology` with inferred parent links, then `POST /topology/confirm` silently, create the entry |

Removed steps: `settings`, `channels`, `confirm`, `device_config`, `device_config_details` (setup and options). `reconfigure` (URL/token only) is kept.

The CT step is intentionally not per-field rich. The CT list itself comes from the topology the engine already discovered at startup (`main.py:680-764`) and that the user provides/confirms in this step. If the engine reports no CTs, the step is skipped and the entry is created with an empty declaration (same short-circuit as today, `config_flow.py:851-856,779-780`).

### 4.2 CT fields kept

Today a CT assignment carries nine fields (`flow_logic.py:600-612`): `role`, `phase`, `polarity`, `parent_ct_id`, `measurement_multiplier`, `paired_ct_id`, `alias_of_ct_id`, `device_id`, `enabled`.

New assignment keeps only:

| Field | Rule |
| --- | --- |
| `ct_id` | identity |
| `parent_ct_id` | optional; from the user's selection, else inferred (§4.3) |
| `enabled` | default `True`; disabled CTs are filtered out of the PUT |

All other fields are no longer asked. The engine keeps its own discovery-derived values (role/phase/polarity/pair/alias/multiplier/device) from the candidate topology; the integration must not overwrite them with `unknown`/defaults. Consequence: `build_topology_update` must be simplified to merge only `parent_ct_id` + `enabled` into the engine's channels, not to reset other fields.

### 4.3 Parent/child inference

When the user does not choose a parent for a CT:

1. Read the engine's nested-candidate proposals (`GET /topology/nesting?hours=...`, `api_client.py:360-376`) in the connection probe. Today these are written into a *copy* of the topology as `channel["metadata"]["nesting_candidates"]` but then silently dropped because `normalise_channels` discards `metadata` (`flow_logic.py:300-323`, `config_flow.py:432-436`) — a live defect. This spec fixes that path.
2. For each CT, take the unambiguous proposal (exactly one `candidate_parents` entry, not in `ambiguous`/`not_inferable`) as the inferred `parent_ct_id`.
3. Validate no cycles and that the parent is a container (`main`/`branch`) using the existing `descendant_ids` logic (`config_flow.py:555-556`).
4. If ambiguous or absent, leave `parent_ct_id` unset — the engine continues to treat it as top-level. The user can still pick in the CT step.

This deliberately makes inference a convenience, never a guess: ambiguous relationships are left alone, consistent with the engine's "never invents wiring" rule.

### 4.4 Device and entity creation at runtime

Today entity creation keys on "device id appears in `coordinator.data.results`" with no match check (`sensor.py:91`, `binary_sensor.py:53`). New rule:

- A device is **matched** when its engine `configuration` resolves to a real Home Assistant device via a declared `state_entity_id` (or `load_entity_ids`), i.e. `state_links.resolve_links` produces a binding (fallback: App-provided `configured_by == "auto"` with a resolvable state entity). Concretely: the device appears in `coordinator.data.results` **and** its `configuration.state_entity_ids`/`load_entity_ids` resolve to an entity in the HA entity registry whose `device_id` is a real device.
- For each matched device, attach entities to that real HA device (`sensor.py:394-421` explicit/source binding path already exists) and create **only**:
  - `power` (W) — existing `power` entity definition
  - `energy` (kWh, `total_increasing`) — always created for a matched device (no toggle)
  - `running` (binary)
  - `source` (enum)
- **No synthetic "Inferred load" device** is created (`sensor.py:302-314`, `binary_sensor.py:179-186`). The hub device and global/hub entities remain (15 entities).
- **Unmatched devices get no per-device entities** — they are visible only through the global/hub sensors (total power, reconciliation, etc.). There is no fallback synthetic device.
- Since the real device is owned by another integration, follow HA device-registry rules: add these entities to the existing device via `device_id`, never create/modify that device's identity.
- No entity-removal path is added in this change (out of scope, see Open questions in decisions.md); if a device stops matching, its already-created entities simply stop updating (existing behaviour for vanished devices).

### 4.5 Energy sensor

- Always created for each matched device. No `create_energy_sensor` toggle, no `CONF_ENERGY_ENTITIES` key written.
- Behaviour is unchanged: `sensor.py:521-529` publishes the engine's `InferenceResult.energy_kwh` lifetime total; `util.published_energy` gates staleness/resets; `RestoreEntity` restores the last total on restart. Do **not** introduce local Riemann-sum integration.

### 4.6 Polling / freshness defaults

The three thresholds (`scan_interval`, `stale_after`, `unavailable_after`) are no longer asked. The coordinator already falls back to `DEFAULT_*` constants when the keys are absent (`coordinator.py:116-120`, `const.py:70-72`), so omitting them is sufficient. Diagnostics that display them should show the effective defaults.

### 4.7 Topology confirmation

The user-facing `confirm` step is removed, but the topology **must still be confirmed** — the engine requires `TopologyStatus.CONFIRMED` before nested totals and learning are authoritative (`contracts.py:1544-1548`, `main.py:1805-1821`). The flow performs `POST /topology/confirm` automatically at finish and stores `topology_confirmed=True`, `topology_version=<returned version>` in the entry. The existing confirm-topology **button/service** (`button.py`, `topology_confirm.py`) is kept for recovery (e.g. engine DB reset); it still reads/writes those keys.

## 5. Edge cases and failure modes

| Case | Behaviour |
| --- | --- |
| Engine has no CTs / no topology at setup | CT step skipped; entry created with empty declaration; replay short-circuits `reason="no_assignments"` (`coordinator.py:305-309`). |
| Engine unreachable at probe | Standard error keys (`cannot_connect`, `invalid_auth`, `contract_mismatch`, `invalid_response`); no entry created. |
| Duplicate URL | Abort `already_configured` — discovery after manual setup still aborts (unique id = base URL). |
| Nesting proposals ambiguous / absent | Parent left unset; CT stays top-level; no guess. |
| Device in snapshot but no resolvable state entity | Unmatched → no per-device entities (per §4.4). |
| Energy value null (inference hasn't run) | Entity exists but reports unavailable; restored last value used if present. |
| Legacy config entry from old version | No migration; user removes and re-adds. Extra stored keys are ignored by the coordinator merge. |
| Real HA device changed/removed after match | Existing entity rows keep their device link (no removal path added). |
| App option `auto_placement` off | The App does not run placement analysis, so no devices are matched by it; devices with user-declared state entities may still resolve. With neither, no per-device entities appear. Matching is App-owned (decision D6) — this is an App configuration prerequisite, not an HA setup step. |

## 6. Acceptance criteria

1. A new setup via `user` shows exactly the connection form then the CT form(s); no settings/confirm screens appear. Discovery path shows `hassio_confirm` then CT form(s).
2. A CT form exposes only a parent dropdown and an enabled checkbox; all nine→two field reduction is verified by a source-shape test.
3. Submitting the CT step writes `PUT /topology` containing each enabled CT with only its engine-derived fields plus the chosen/inferred `parent_ct_id`, then `POST /topology/confirm`; the entry stores only `base_url`, `api_token`, `ct_assignments`, `topology_confirmed`, `topology_version`.
4. Setup with zero CTs completes without error and with an empty declaration.
5. No `settings`, `confirm`, `device_config`, `device_config_details` step ids or their translation keys remain; `reconfigure` still works.
6. At runtime no device with identifier `(DOMAIN, f"{entry_id}_{device_id}")` and model `Inferred load` is created.
7. For an App-matched device, exactly four per-device entities exist — `power`, `energy`, `running`, `source` — attached to the real HA device resolved from its state entity.
8. An energy sensor exists for every matched device with no toggle and no `CONF_ENERGY_ENTITIES` key written.
9. An unmatched device produces zero per-device entities.
10. `python -m pytest -q` passes after obsolete tests are removed and new tests added.
