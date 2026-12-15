# Interfaces — Minimal HA setup

## 1. Config entry contract

### 1.1 Keys written by the minimal setup

| Key | Constant | Container | Value |
| --- | --- | --- | --- |
| `base_url` | `CONF_BASE_URL` | `data` | normalised engine URL (also unique id) |
| `api_token` | `CONF_API_TOKEN` | `data` | token or `None` |
| `ct_assignments` | `CONF_CT_ASSIGNMENTS` | `data` | `{ct_id: {parent_ct_id: str\|None, enabled: bool}}` |
| `topology_confirmed` | `CONF_TOPOLOGY_CONFIRMED` | `data` | `True` (written after automatic confirm) |
| `topology_version` | `CONF_TOPOLOGY_VERSION` | `data` | version returned by `POST /topology/confirm` |

Config entry `VERSION` stays `2` (no migration; users re-add). Nothing writes `entry.options` in the new flow.

### 1.2 Legacy keys (no longer written; tolerated on read)

`scan_interval`, `stale_after`, `unavailable_after`, `energy_entities`, `device_links`, `auto_placement`, `configure_device`. The coordinator merge `{**data, **options}` (`coordinator.py:115`) means an old value still present after a partial re-add is harmless: thresholds would be honoured, energy would still be gated per-device. To guarantee the "handled automatically" guarantee for re-added entries, the build agent must ensure a fresh re-add creates **no** options with those keys (delete the old entry first). No code path should read them for newly created entries.

- `scan_interval`/`stale_after`/`unavailable_after`: coordinator falls back to `DEFAULT_*` (`coordinator.py:116-120`) when absent.
- `energy_entities`: reader `coordinator.py:175` (`entry.options.get`) → absent means `merge_energy_choice(..., None, ...)` → `energy_enabled(...)` defaults True → energy sensor for all matched devices.
- `device_links`: absent → no explicit HA-device binding (matching relies on the engine configuration's state entity — see §4).
- `auto_placement`: removed entirely. Matching is App-owned (decision D6); the HA integration no longer reads or injects this flag. The App's own `auto_placement` option must be enabled for matched devices to appear.

## 2. CT step contract

### 2.1 Inputs available to the step

- `topology.channels[]`: `ct_id`, `entity_id`, `name`, `ct_type`, `phase`, `polarity`, `parent_ct_id`, `paired_ct_id`, `alias_of_ct_id`, `measurement_multiplier`, `device_id`, `enabled`, `topology_status`, `metadata` (newly preserved).
- `nesting_candidates()` response: `candidate_parents: {child: [parent,...]}`, `candidate_aliases`, `ambiguous`, `not_inferable`, `nodes` (`main.py:1985-2012`).

### 2.2 Form schema (step `cts`, one per channel)

```python
vol.Schema({
    vol.Optional("parent_ct_id", default=inferred_parent): SelectSelector(
        options=[{"", "— none (top level) —"}] + non_descendant_channels
    ),
    vol.Optional("enabled", default=True): BooleanSelector(),
})
```

Only these two fields. No role/phase/polarity/pair/alias/multiplier/device fields.

### 2.3 Assignment stored

```json
{
  "<ct_id>": {"parent_ct_id": "<parent_ct_id>" | null, "enabled": true}
}
```

Defaults: `assignment_defaults` reduced to `{parent_ct_id: engine parent or inferred, enabled: True}`; `normalise_assignment` reduced accordingly.

### 2.4 `build_topology_update` (minimal merge, new behaviour)

For each channel in `base topology.channels`:

```
if channel.ct_id not in assignments: keep verbatim
else:
    a = assignments[channel.ct_id]
    channel.parent_ct_id = a.parent_ct_id       # may be None
    channel.enabled = a.enabled
    # leave ct_type, phase, polarity, paired_ct_id, alias_of_ct_id,
    # measurement_multiplier, device_id EXACTLY as the engine reported them
```

Disabled channels are **not removed** from the topology document (the engine's validator requires ≥1 main channel + ≥1 device; removing rows risks invalidity) — they are simply marked `enabled=false`. If the engine honours `enabled=false` downstream, that is its existing behaviour; this spec does not change it.

Before PUT: validate no parent cycles and that parents are containers (`main`/`branch`) — reuse `descendant_ids` / cycle checks from `flow_logic.py:736-747`.

## 3. Engine API calls (unchanged endpoints)

| Call | When | Purpose |
| --- | --- | --- |
| `GET /health`, `GET /snapshot` | probe | mandatory liveness/data check |
| `GET /topology` | probe | CT list + discovery-derived fields |
| `GET /topology/nesting?hours=...` | probe | parent proposals (tolerant) |
| `GET /devices` | probe + runtime poll | device metadata/configuration |
| `PUT /topology` | finish | write minimal CT declaration |
| `POST /topology/confirm` | finish | mark topology confirmed (silent) |

No new endpoints. `GET /topology/tree` is not required.

## 4. Match predicate (runtime)

```
matched(device) :=
    device.id in coordinator.data.results
    AND exists e in (configuration.state_entity_ids ∪ configuration.load_entity_ids):
        er.async_get(hass).async_get(e) is not None
        AND registry_entry.device_id is not None
        AND that device is not owned by DOMAIN
```

Signals explicitly **not** used: `configured_by` (absent from `/devices` payload), `latest_result` alone (present for unmatched devices too), `source`/`confidence` values.

## 5. Entity contract (per matched device)

| Key | Platform | Class | Device | Notes |
| --- | --- | --- | --- | --- |
| `power` | sensor | W measurement | real HA device | existing `power` definition; attributes `supporting_ct_channels`, explanation, provenance |
| `energy` | sensor | kWh `total_increasing` | real HA device | always present; `published_energy(engine energy_kwh)`; restore last state |
| `source` | sensor | enum | real HA device | existing `source` definition |
| `running` | binary_sensor | — | real HA device | existing `running` definition (power>1W and source≠unknown) |

Unique ids keep the existing pattern `f"{entry_id}_{device_id}_{key}"` to preserve entity-id stability. Global/hub entities (15) and the hub device are unchanged.

No synthetic device: do not call `async_get_or_create` with `(DOMAIN, f"{entry_id}_{device_id}")` in `sensor.py:302-314` or `binary_sensor.py:179-186`.

## 6. Translation keys

New / kept under `strings.json` + `translations/en.json`:

- `config.step.user`, `config.step.hassio_confirm` (drop `{channel_count}` placeholder), `config.step.cts` (`data.parent_ct_id`, `data.enabled`), `config.step.reconfigure`.
- Errors: existing engine error keys, `invalid_url`, `invalid_token`, `already_configured`. Remove `invalid_mapping` and device-branch errors (`device_required`, `engine_rejected`) if no longer produced.
- Remove: `config.step.settings`, `config.step.channels`, `config.step.confirm`, all `options.step.*` keys (init/device_config/device_config_details/channels/confirm) when the options flow is removed.
- Fix gap: add labels for `parent_ct_id` (now the only CT field) — today it has no translation entry (`strings.json:38-45`).

## 7. Diagnostic exposure

`diagnostics.py:61` dumps the merged config. With only five keys written, the dump naturally drops energy/link/settings keys for fresh entries. No code change required beyond leaving the generic redaction in place.
