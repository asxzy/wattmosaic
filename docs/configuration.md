# Configuration Reference

WattMosaic is configured entirely through environment variables. On Home
Assistant OS, the App options UI maps to these variables (see
`addon/config.yaml`); the integration has its own small options flow for
connection, endpoints and topology.

> Secrets (`HA_TOKEN`, `WM_API_TOKEN`) are never logged, never written to the
> database and never included in diagnostics or exports.

The authoritative source is `engine/wattmosaic_engine/config/settings.py`.
The contract 3.0 cutover replaced the old timer-driven solver with a
three-loop runtime (the current contract is `4.3.0`); several settings below
are new, and `WM_INFERENCE_INTERVAL_S` is deprecated.

## Home Assistant connection

| Variable | Required | Default | Description |
| --- | --- | --- | --- |
| `HA_URL` | one of | — | Full base URL, e.g. `http://homeassistant.local:8123`. Takes precedence over `HA_HOST`. |
| `HA_HOST` | one of | — | Host or `host:port`. If no port is given, `8123` is used. A host without a scheme is treated as `http://`. |
| `HA_TOKEN` | yes | — | Long-lived access token. A read-only user is sufficient. |
| `WM_HA_TOKEN` | no | — | Overrides `HA_TOKEN` when both are present. |
| `WM_HA_VERIFY_SSL` | no | `true` | Verify TLS certificates. Only disable for a trusted local self-signed setup. |

The engine validates the URL and reports a precise error instead of retrying
forever with a bad URL. `--check-config` prints the redacted effective config.

## Engine API

| Variable | Default | Description |
| --- | --- | --- |
| `WM_API_HOST` | `0.0.0.0` | Bind address. |
| `WM_API_PORT` | `8787` | Bind port. |
| `WM_API_TOKEN` | empty | When set, every request must send `X-API-Token`. Strongly recommended on HA OS. Compared with `hmac.compare_digest`. |

The API speaks contract `4.3.0`: base path `/api/v1`, every response carries
`X-WattMosaic-Contract-Version: 4.3.0`. The integration refuses to run against an
incompatible contract major version. The `/mapping` endpoint and v2 forms were
removed at contract 3.0 — use `/matrix` and its drill-down routes.

## Storage and retention tiers

| Variable | Default | Description |
| --- | --- | --- |
| `WM_DATABASE_PATH` | `data/wattmosaic.db` | SQLite file. On HA OS use `/data/wattmosaic.db` (persistent volume). |
| `WM_RAW_CAPTURE_DAYS` | `0` | Debug only. Days of full-rate canonical CT readings kept in `ct_samples`. 0 = not persisted; the Home Assistant recorder is the production history (ADR-0042). 0–90; App option `raw_capture_days`. |
| `WM_RETENTION_DAYS_RAW` | `7` | L1 raw retention for `device_state_samples`, `inference_results`, `reconciliation_results`, `data_quality_events` and `system_events`. It no longer governs `ct_samples`. The validator accepts 1–90 days. The add-on `retention_days_raw` option has the same bounds. |
| `WM_RETENTION_DAYS_AGGREGATES` | `730` | L3 aggregate retention (30–36500 days). |
| `WM_RETENTION_DAYS_EVIDENCE` | unset | L2 event-evidence horizon in days. Empty disables it: evidence is long-term and only an explicit operator action bounds it. App option `retention_days_evidence` (1–3650 days; omitted from the shipped App options, so a fresh install starts disabled). |
| `WM_RETENTION_DAYS_VERSIONS` | unset | L4 version-history horizon in days. Empty disables it, for the same reason. App option `retention_days_versions` (1–3650 days; omitted from the shipped App options, so a fresh install starts disabled). |
| `WM_EVIDENCE_RETENTION_DAYS` | `400` | Derived-evidence horizon (DEC-30) for `event_evidence` summary rows. App option `evidence_retention_days`. |
| `WM_EVIDENCE_RAW_RETENTION_DAYS` | `30` | Thins the high-resolution points inside `event_evidence.samples_json`; expires sooner than derived evidence. It no longer deletes `ct_samples`. App option `evidence_raw_retention_days`. |
| `WM_RETENTION_DAYS_SNAPSHOTS` | `90` | Age horizon for `inference_snapshots` (~7.2 MB/day compressed at the heavy synthetic load). App option `retention_days_snapshots`. |
| `WM_RETENTION_DAYS_RECORDS` | `90` | Age horizon for `event_inference_records`. App option `retention_days_records`. |
| `WM_RETENTION_DAYS_HA_EVENTS` | `90` | Age horizon for `ha_events_v3`. App option `retention_days_ha_events`. |
| `WM_RETENTION_DAYS_GROUPS` | `90` | Age horizon for `event_groups` and `event_group_members`. App option `retention_days_groups`. |
| `WM_RETENTION_DAYS_RESIDUAL_SERIES` | `30` | Age horizon for `reader_residual_series` (change-point series; cheap). App option `retention_days_residual_series`. |

The five derived-table horizons (Z11) were previously unbounded (~69 MB/day,
≈25 GB/year). They are pruned by the same background retention job as evidence,
in bounded chunks (DEC-37, ≤ 2 s CPU per pass). **Provenance always wins over
age:** a row still cited by the current inference snapshot, a non-finalized group
(or a group with a newer revision), an unreferenced-but-active inference record,
or an active version is never pruned even when it is older than its horizon.
Each derived, derived-evidence and evidence-samples horizon is validated in the
range 1–3650 days. All seven are App options (`retention_days_snapshots`,
`retention_days_records`, `retention_days_ha_events`, `retention_days_groups`,
`retention_days_residual_series`, `evidence_retention_days`,
`evidence_raw_retention_days`) with the same bounds and the shipped defaults
(90/90/90/90/30 and 400/30 days), so an upgrade changes nothing until an operator
lowers them. `retention_days_evidence` / `retention_days_versions` above are
separate opt-in L2/L4 version-history horizons, not these derived-table tiers:
both are optional (`int(1,3650)?`) App options that are left out of the shipped
`options:` block, so they stay unset (disabled) on a fresh install and only take
a value when the user sets one.

Steady-state trade-off at the heavy synthetic load (`tools/dev/perf_runtime.py`,
seed 20261119: 40 readers × 1 Hz, 500 HA entities, 30 events/s): the default
90-day snapshot horizon plus the 400-day evidence horizon imply **≈ 0.65 GB**
(`inference_snapshots`, 7.2 MB/day) + **≈ 1.14 GB** (`event_evidence`, 2.85 MB/day)
= **≈ 1.79 GB** steady state after the `Z1:` compression (≈ 20.8 GB before
it). Lowering `retention_days_snapshots` is the main lever; lowering
`evidence_retention_days` trades replay/audit history for disk.

The two dominant derived JSON columns are compressed at rest through the
transparent `Z1:` payload codec (`WM_RETENTION_DAYS_SNAPSHOTS` and
`WM_RETENTION_DAYS_HA_EVENTS` aside, no new setting): `inference_snapshots.payload_json`
and `event_evidence.samples_json` store a row's full snapshot or window samples
through `encode_if_worthwhile` (only when compression saves ≥ 10 %) and every
reader decodes both the encoded and legacy plain-JSON forms. On the synthetic
40-reader / 500-entity / 30 events-per-second run (`tools/dev/perf_runtime.py`,
seed 20261119) growth fell from **134.2 MB/day** to **14.7 MB/day** (9.1×):
`inference_snapshots` 99.8 → 7.2 MB/day, `event_evidence` 29.6 → 2.85 MB/day.
No historical row is rewritten; the codec is a write-path marker.

An explicit L2/L4 horizon must be at least as long as the raw horizon: evidence
that does not outlive the raw window it explains cannot be audited.
Before any migration numbered ≥ 13 the engine automatically writes a
pre-migration backup next to the database (see [`docs/deployment.md`](deployment.md)).

### What survives a restart

The engine persists its per-reader detection state (P2: the recent-sample ring,
the EWMA baseline, σ, the hold state and how many samples the reader has seen) in
`engine_state` under `reader_state_v1`, and restores it at startup (ADR-0048).
This is what lets step detection resume in seconds after a restart instead of
re-learning noise for ~19 minutes; it is also the *only* restart evidence when
`raw_capture_days` is 0, because then there is no `ct_samples` history to seed
from.

- **Cadence.** The state is written at most every 10 minutes from the
  maintenance loop (on the background executor, never on the sample path) and
  once on clean shutdown, so a restart resumes from the newest state.
- **Size.** A few KB per reader, independent of how long the engine has run: the
  ring is bounded by age and count and nothing in the blob is proportional to
  history.
- **Freshness.** An entry whose newest sample is older than 30 minutes is not
  restored. After a longer outage the level may no longer describe the house, and
  restoring it would make the first live sample look like a step; the reader
  warms up normally instead.
- **Scope.** Only readers that are still configured, enabled and not matched by
  `WM_DISABLED_SENSORS` are restored. A missing, corrupt or older-format blob is
  ignored silently and every reader warms up normally.

No configuration is needed: there is no option to turn this on or off, and it
does not require `raw_capture_days` (ADR-0042 stands). Deleting the
`reader_state_v1` row from `engine_state` is equivalent to a fresh start.

### Debugging production with Home Assistant history

By default the engine does not persist raw CT readings (`WM_RAW_CAPTURE_DAYS=0`,
ADR-0042). HA's recorder already holds the same `state_changed` stream, so it is
the production raw history. To debug a production issue, first check that the
recorder actually holds the CT entities, then replay from that history. Both
tools read HA history over the WebSocket API and take the HA connection from the
environment (or a `.env` file): `HA_URL` (or `HA_HOST`) and a long-lived access
token in `HA_TOKEN`. Neither writes to a live install and neither reads HA
registries. On the database side, replay takes the wiring and the version triple
from `--db`; the coverage probe takes only the CT entity ids from the latest
`topology_versions` in `--db`.

Check coverage (per CT entity: row count, first/last timestamp, largest gap and
an `ok` / `short` / `missing` status; exits non-zero if any entity is `missing`).
Options include `--days` (default 10), `--entities ID ...` to supply ids directly
instead of reading them from `--db`, and `--json` for machine-readable output:

```bash
python tools/audit/check_recorder_coverage.py --db <copy> [--days 10] [--entities ID ...] [--json]
```

Replay the last hour of recorder history (wiring and versions come from `--db`):

```bash
python tools/audit/replay_capture.py --ha-history --db <copy> --minutes 60 [--end 2026-11-19T12:00:00]
```

Three caveats apply (ADR-0042):

1. **Recorder exclusions.** Users who exclude 1 Hz power sensors from the recorder
   or lower `purge_keep_days` have no HA history. The coverage probe detects it;
   such users can set `raw_capture_days` to keep a debug capture in the engine.
2. **Not byte-identical.** HA history has no engine `received_at`, so a replay
   loses arrival delay and reordering. Timing bugs need `raw_capture_days > 0`
   to reproduce.
3. **No deep re-detection.** After a detector fix, previously missed events can
   be recovered only within the recorder window (10 days by default). Learning
   continues from live data.

Turn on `raw_capture_days` when the recorder excludes the CT entities or when
reproducing an arrival-time or reordering bug. Deleting captured rows reuses
SQLite pages, so the database file stops growing but does not shrink; a manual
`VACUUM` with the engine stopped reclaims the disk. No automated shrink runs.

## Behaviour

| Variable | Default | Description |
| --- | --- | --- |
| `WM_LEARNING_ENABLED` | `true` | Master switch for learning. Inference continues when disabled. |
| `WM_STALE_AFTER_S` | `120` | A reading older than this is `stale`: excluded from learning, quality reduced, entity marked unavailable. |
| `WM_DEFAULT_SAMPLE_INTERVAL_S` | `10` | Last-resort fallback for a CT publish interval when no observed cadence is available. Not a measurement. |
| `WM_QUEUE_MAX_SIZE` | `5000` | Bounded ingestion queue; oldest items dropped on overflow with a counted metric. |
| `WM_AUTO_PLACEMENT` | `false` | Allows discovery to **write device configurations** when a request also sends `apply: true`. Off by default because a write must be requested. Each apply is idempotent over its own previous auto placements: the active `auto_placement` mapping edges are diffed against the plan (unchanged rows are kept in place; only removed/moved subjects are retired append-only, only new/moved ones are declared), a matching discovery `load_state` link is reused and stale ones for dropped fixtures are closed append-only, user/non-auto edges and discovery `power_measurement` links are preserved, and a user-linked entity is never re-placed (ADR-0049, ADR-0051). An unchanged `apply: true` run is a true no-op (no new version, event or promotion hook). An explicit `apply: true` with no placements still withdraws the prior auto state. |
| `WM_DISABLED_SENSORS` | empty | Sensors the engine ignores: comma-separated endpoint ids or HA entity ids, case-insensitive `fnmatch` globs allowed (e.g. `meter_b_l1,meter_b_l2,sensor.*charger_power`). App option `disabled_sensors`. At startup each match is disabled (marked `disabled_by: config`), purged from the topology structure memory and kept out of ingestion, discovery, inference, topology placements, `/topology/tree` and the matrix; the tree lists them in its notes. Removing an entry re-enables the sensor on the next restart; an endpoint that was already disabled for another reason is never re-enabled by this list. Use it for a second meter on a feed another meter already measures (disable one of the duplicates) or a power sensor that is not a CT. Entries that match nothing are logged as a warning. |
| `WM_TOPOLOGY_BOOTSTRAP` | `true` | Discover candidate endpoints/topology at startup when the database has none. Disabling leaves a fresh install with nothing to infer; `/health` reports `degraded` with `details.topology.configured = false`. |
| `WM_LOG_LEVEL` | `INFO` | `DEBUG`, `INFO`, `WARNING`, `ERROR`. |
| `WM_LOG_JSON` | `true` | Structured JSON logs for the App; `false` for human-readable local logs. |

## Three-loop runtime

| Variable | Default | Description |
| --- | --- | --- |
| `WM_INFERENCE_INTERVAL_S` | `5` | **Deprecated and ignored.** Accepted (for one release, so App config validation keeps working) with a startup warning. Inference now runs per event group, not on a timer. Its value is parsed but cannot drive a loop. |
| `WM_EVENT_QUEUE_MAX` | `1000` | Maximum ready/revised event groups held for the event loop. Overflow drops the oldest group and increments `groups_dropped`. |
| `WM_STEADY_HEARTBEAT_S` | `60` | Seconds between staleness-only heartbeats. A heartbeat publishes `stale_sources`/aging only; it never runs a full solve. |
| `WM_LAG_MATCHING_ENABLED` | `true` | Match an HA change to the reader steps it caused across the cadence-aware window below. Off means the fixed grouping tolerance is the only temporal rule; a slow reader's confirm time then silently drops its late step. |
| `WM_LAG_WINDOW_FLOOR_S` | `5` | Minimum half-window, in seconds, of the step-matching window. A reader with no observed cadence still gets a usable window; it is a floor, never the whole window. |
| `WM_LAG_WINDOW_CADENCE_FACTOR` | `1` | How many observed cadences the window spans either side: the reader needs at least one interval to *report* a change. |
| `WM_LAG_WINDOW_SKEW_BUDGET_S` | `5` | Fixed allowance for timestamp skew that is not measurable. A reading stamped *ahead* of its receipt by more than this, or that carries a skew/out-of-order quality flag, contributes its measured offset on top. An unflagged late backfill is delivery latency, not clock skew, and is not shifted. |
| `WM_LAG_WINDOW_MAX_S` | `900` | Upper bound on either half-window, in seconds. A pathological cadence or confirm time cannot produce a minutes-long match. |
| `WM_RESPONSE_DELAY_S` | `0` | A declared device response delay, in seconds: the load reacts this long *after* the control change, so only the late (post-event) side of the window is extended. `0` means "responds immediately". |
| `WM_STEP_JOURNAL_MAX_AGE_S` | `900` | How long a P3 step stays matchable. The journal is bounded by time **and** count: the old fixed 64-entry deque covered ~16 minutes at the real cadence and hours on a slow reader. |
| `WM_STEP_JOURNAL_MAX_COUNT` | `256` | Hard cap on retained P3 steps per reader (a second, independent bound). |
| `WM_UNKNOWN_PENALTY_SCALE` | `1.0` | Multiplier on the unknown-load penalty in the joint solve. `1.0` is neutral; never a measurement and never `0` for a missing value. |
| `WM_HA_EVENT_DOMAINS` | control/state-machine domains | Comma-separated HA domains whose state changes are grouped as HA events (replaces the default). The default is `alarm_control_panel, automation, binary_sensor, button, climate, cover, fan, humidifier, input_boolean, input_button, input_number, input_select, lawn_mower, light, lock, media_player, number, remote, scene, script, select, siren, switch, vacuum, valve, water_heater`, plus `sensor` entities whose `device_class` is `enum`. Numeric `sensor.*` telemetry, `image`, `camera`, `weather`, `sun` and `update` changes are measurements or noise, not events, and are dropped. An entity with an HA entity link whose role is behavioural (e.g. `load_state`, `mode_only`) is an event source whatever its domain; a link whose only roles are `power_measurement`/`energy_counter` declares a reading, not an event. Measurement endpoints always arrive as readings. |

The fast loop is O(1) per sample; the event loop runs inference on grouped
measurement events; the background loop runs learning, retention and
reconciliation. See [`docs/data_flow.md`](data_flow.md) and HB §5.

## Learning thresholds

These are code-level constants in `EngineConfig`, documented here because they
determine what the system is willing to claim.

| Constant | Default | Meaning |
| --- | --- | --- |
| `min_samples_for_model` | `12` | Below this, a device keeps `model_status=pending`. |
| `min_validation_r2` | `0.70` | Hold-out R² required for a candidate model to be promotable. |
| `promotion_margin` | `0.05` | A candidate must also beat the active model by this margin. |
| `max_sample_rejection_ratio` | `0.60` | Above this rejection rate the trainer reports a data-quality problem. |

Legacy models fitted on whole-circuit power are read-only (`LEGACY_ABSOLUTE`);
models are retrained from device-attributed delta evidence.

## Placement thresholds

Auto placement consumes the confidence-ranked switch→CT hypotheses
(`CorrelationReport.matches`) and writes a device only for the top hypothesis of
each fixture. Ranking scores every pairing, so the *write* needs one threshold:

| Constant | Default | Meaning |
| --- | --- | --- |
| `AUTO_PLACE_FLOOR` | `0.75` | Minimum ranked confidence for a hypothesis to become a device. It is the default of `plan_placements(min_confidence=…)` — a parameter, never a stored setting, so one caller cannot change another's decision. A weaker hypothesis is reported with its rank and left alone, so the panel can say "best match 0.62, below your auto-place floor" instead of "nothing" (design OPEN-1). |
| `MIN_RESPONSE_W` | `1.0` | Minimum measured step (W) for a response, reused by `plan_placements` as the solo-step floor: a co-toggle member placed from its own solo transition must have moved the row by at least this much, so a ~0.1 W flicker is refused instead of becoming a fixture's wattage. |

### Class contradiction guard

A `light.*` fixture cannot be auto-placed on a row whose declared endpoint
metadata (`MeasurementEndpoint.display_name`) names a non-lighting circuit such
as a kitchen plug, bidet, in-floor heating or phantom screen. The rule is
deliberately narrow and uses declared data only:

- only `light.*` fixtures are checked; `switch.*`, `binary_sensor.*` and every
  other domain are unaffected (a switch may legitimately control a lamp or a
  plug);
- the row's declared label (with its endpoint id) must contain a lighting marker
  (`light`, `lamp`, `lighting`, case-insensitive substring — so the label
  `lights` matches); otherwise the placement is refused with the row and label
  named;
- absent or blank metadata (`display_name` is `None` or empty) is never
  classified: the guard does not infer a circuit class from an endpoint id alone,
  and keeps the pre-existing behaviour;
- smart plugs are already refused as non-branch rows (`ROLE_OTHER`/owned); the
  class guard does not change that;
- the guard runs in both placement branches — the ordinary ranked placement and
  the solo-step placement — and a refused fixture remains in `ranked` with
  `placed: false` and its `reason`, not in `unresolved`;
- no contract change is needed: the endpoint's declared `display_name` is the
  metadata the discovery API passes as `reader_labels` to `plan_placements`.

The ranking's components are reported as the contract's seven-component
`ConfidenceVectorV3` (`response_rate`→`event_association`, `strength`→
`measurement_quality`, `specificity`→`identifiability`, `corroboration`→
`sample_coverage`, `agreement`→`topology_consistency`). No contract gains a
blended scalar (ADR-0007, DEC-24); the single number stays a sort key in the
discovery layer.

## App-install discovery

| Variable | Default | Description |
| --- | --- | --- |
| `WM_DISCOVERY_ENABLED` | `true` | Publish the announcement so the integration can be added by confirming one screen. |
| `WM_DISCOVERY_HOST` | resolved | Override the announced host; normally unset. A value that is not a bare host name, or that is loopback, is skipped in favour of the next candidate. |
| `WM_DISCOVERY_PORT` | `8787` | Announced port; must match `ingress_port` in `addon/config.yaml`. |
| `WM_DISCOVERY_SERVICE` | `wattmosaic` | Announced service name; must equal the integration domain. |
| `WM_DISCOVERY_WAIT_S` | `120` | How long to wait for `/healthz` before announcing anyway. |

Outside the Supervisor there is neither a Supervisor Unix socket nor a legacy
`SUPERVISOR_TOKEN`, so the publisher logs one line and exits 0 — it never blocks
startup. Inside the App it uses `WM_SUPERVISOR_SOCKET` (the bridge exported by
`run.sh`) with no credential, and falls back to `SUPERVISOR_TOKEN` over TCP only
when the bridge is unreachable (old Supervisors).

## Integration options

Configured in **Settings → Devices & Services → WattMosaic → Configure**. An App
install normally arrives pre-filled through discovery.

| Option | Default | Description |
| --- | --- | --- |
| Engine URL | — | The address the *HA host* can reach, e.g. `http://f48de52e-wattmosaic-engine:8787`. |
| API token | — | Must match `WM_API_TOKEN`. Stored in the config entry; redacted in diagnostics. |
| Scan interval | `30` s | Snapshot poll period. Does not affect engine cadence. |
| Stale after | `120` s | Result age at which entities become unavailable. |
| Unavailable after | `120` s | Engine-unreachable duration before entities become unavailable. |
| Endpoints | discovered | Accept HA power entities as measurement endpoints; only accepted endpoints are ingested. |
| Endpoint scope / plug | candidate | Confirm a `SINGLE_SUBJECT` scope so a smart plug or appliance monitor yields `MEASURED`. |
| Topology edges | candidate | Review and pin/reject typed edges; engine proposals stay soft until confirmed. |
| Create energy entity (per device) | `true` | Adds a kWh sensor. Attached to the real HA device after registration, so the entity id never changes (ADR-0021). |
| Automatically create devices | `false` | Stored as `auto_placement`; requires both the integration consent and `WM_AUTO_PLACEMENT` before a write. |

## Per-device configuration

Each device is described on three independent axes (ADR-0011). All fields default
to `unknown`, so a partial configuration is honest.

```jsonc
{
  "device_id": "pd_panel_a_lighting_3",
  "device_type": "light",
  "connectivity": "connected",        // connected | not_connected | unknown
  "monitoring": "shared",             // shared | home_total_only | unmonitored | unknown
  "behavior": "variable",             // fixed | variable | complex | unknown

  "state_entity_ids": ["light.panel_a_lighting_3"],
  "mode_entity_ids": [],
  "controllable_entity_ids": [],
  "expected": {"on_w": 40.0, "idle_w": null, "standby_w": null},
  "light": {"light_type": "led", "bulb_count": 6, "watts_per_bulb_on": 9.0},
  "controller": null,
  "notes": []
}
```

`monitoring: shared` stops the whole row being read as this device's power — the
row becomes an upper bound and the device can only report a configured prior.
There is no private-measurement level. A power sensor is never a state entity:
availability blips would manufacture false transitions. A confirmed controller
label with `role=load` is the one declaration that may supply watts on its own.

## Monitor companion quantities (ADR-0044)

An endpoint config revision accepts three optional companion entity ids for a
CT monitor. The Home Assistant integration resolves them from the power
sensor's own device (`device_class` `voltage`, `current`, `power_factor`) and
sends them with the endpoint declaration; the engine never reads HA's
registries (ADR-0028 is unchanged).

```jsonc
// PUT /api/v1/topology/endpoints/{id}/config
{
  "voltage_entity_id": "sensor.ct_kitchen_voltage",       // or null
  "current_entity_id": "sensor.ct_kitchen_current",      // or null
  "power_factor_entity_id": "sensor.ct_kitchen_pf"       // or null
}
```

All three default to `null` (absent). Companion entities are never readers and
never emit a power reading. A power sample is annotated with V/I/PF only when
the companion value is at most 30 s older than the sample; otherwise those
fields stay `null`. An hourly background job derives monitor-applied factors
from the aligned companion series (never overwriting a user-declared factor),
and the per-aligned-rebuild leg classifier publishes each reader's `leg`,
`leg_n` and `not_branch_circuit` tag in the topology health payload. Readers
without declared companions are unaffected.

## Read endpoints and confidence

| Endpoint | Returns |
| --- | --- |
| `GET /api/v1/devices` | Devices with their latest `DeviceEstimate` (status, identifiability, bounds, version triple). |
| `GET /api/v1/snapshot` | Latest estimates, group estimates and residual. |
| `GET /api/v1/groups` | One group power estimate per `group_id`. |

Confidence is a seven-component `ConfidenceVectorV3` (HB §9.6), each component in
`[0, 1]` or `None`. There is no blended scalar and it is **not** a probability.
A non-identifiable device publishes `None` with justified bounds, never `0 W`.

## Versioned audit and analysis pass

| Variable | Default | Description |
| --- | --- | --- |
| `WM_AUDIT_ENABLED` | `true` | Master switch for verdict/evidence writing. |
| `WM_AUDIT_ISOLATION_ENABLED` | `true` | Persist isolation verdicts. |
| `WM_AUDIT_ASSOCIATION_ENABLED` | `true` | Persist device→endpoint association relations. |
| `WM_AUDIT_CIRCUITS_ENABLED` | `true` | Persist classified circuits. |
| `WM_AUDIT_RESIDUAL_ENABLED` | `true` | Persist residual observations. |
| `WM_AUDIT_HIERARCHY_ENABLED` | `true` | Persist hierarchy/overlap edges. |
| `WM_AUDIT_RECORDS_ENABLED` | `true` | Persist the append-only inference record trail. |
| `WM_ANALYSIS_OFFSET_S` | `0` | Seconds between an event and the start of its analysis window. |
| `WM_ISOLATION_WINDOW_S` | `30` | Width of the "was anything else changing?" window. |
| `WM_ISOLATION_POWER_WINDOW_S` | `60` | Window whose readings are attributed to the event; must be ≥ `WM_ISOLATION_WINDOW_S`. |
| `WM_ISOLATION_BY_CLASS`, `WM_ISOLATION_BY_DEVICE` | empty | JSON timing overrides (keys `analysis_offset_s`, `isolation_window_s`, `power_window_s`). |
| `WM_ISOLATION_DEVICE_CLASSES` | empty | JSON `device_id → [class labels]` for the class layer. |
| `WM_AUDIT_ALGORITHM_VERSION` | `disagg@2.0` | Version stamped on every audit artifact; a replay is comparable only under the same value. |
| `WM_REANALYSIS_INTERVAL_S` | `0` | Event-driven reanalysis: `0` means immediate; a positive value is only a minimum-gap debounce, never a periodic trigger. |
| `WM_REANALYSIS_LOOKBACK_S` | `21600` | How much stored raw history one reanalysis reads. |
| `WM_TRAIN_INTERVAL_S` | `0` | Event-driven training: `0` immediate; positive is an optional debounce. |
| `WM_HISTORY_LOOKBACK_S` | `86400` | How far back history reads default to (a lower bound is required; `since=now` matched nothing). |

Each `WM_AUDIT_*_ENABLED` flag gates **writing that family only**; the algorithms
still run, because a family not written may still feed one that is. The master
switch is `AND`-ed with each per-artifact flag.

## Validation

`EngineConfig.validate` reports rather than clamps:

- `stale_after_s`, `event_queue_max`, `steady_heartbeat_s` must be positive;
- `unknown_penalty_scale` must be finite and non-negative;
- the lag window terms (`lag_window_floor_s`, `lag_window_cadence_factor`,
  `lag_window_skew_budget_s`, `response_delay_s`) must be finite and
  non-negative, `lag_window_max_s` must be positive and at least the floor,
  `step_journal_max_age_s` must be positive and `step_journal_max_count` a
  positive integer;
- `retention_days_raw` must be in 1–90, aggregates in 30–36500, each derived
  horizon in 1–3650, and the evidence horizons (`evidence_retention_days`,
  `evidence_raw_retention_days`) in 1–3650;
- an explicit L2/L4 horizon must be ≥ the raw horizon;
- isolation windows must be finite, non-negative, and the power window ≥ the
  isolation window; isolation override maps may only use known timing keys.

`--check-config` prints the redacted effective config and these validation errors.

## Recommended starting configuration

```bash
HA_URL=http://192.168.1.10:8123
HA_TOKEN=<long-lived token>
WM_API_TOKEN=<random 32+ chars>
WM_DATABASE_PATH=/data/wattmosaic.db
WM_LEARNING_ENABLED=true
WM_STALE_AFTER_S=120
WM_RAW_CAPTURE_DAYS=0
WM_RETENTION_DAYS_RAW=7
WM_EVENT_QUEUE_MAX=1000
WM_STEADY_HEARTBEAT_S=60
WM_UNKNOWN_PENALTY_SCALE=1.0
WM_LOG_LEVEL=INFO
```

Generate the API token with:

```bash
python -c "import secrets; print(secrets.token_urlsafe(32))"
```
