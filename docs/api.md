# Engine HTTP API (v1)

Reference for the HTTP surface exposed by `engine/wattmosaic_engine/api/`.
This is the interface the Home Assistant integration and any operator tooling use.

- **Base path:** `/api/v1`
- **Contract version:** `4.5.0` (`wattmosaic_engine.CONTRACT_VERSION`)
- **Transport:** HTTP/1.1, JSON (`application/json`) except `/metrics`
  (`text/plain; charset=utf-8`)
- **Bind:** `127.0.0.1:8787` by default (`WM_API_HOST` / `WM_API_PORT`); port `0`
  binds an ephemeral port and the resolved port is readable after `start()`.

The authoritative payload schemas live in `wattmosaic_engine/contracts.py`
(see also `docs/interface_contracts.md` §2.2).

---

## 1. Authentication

Every request is authenticated when a token is configured (`WM_API_TOKEN`).

| Header | Required | Notes |
| --- | --- | --- |
| `X-API-Token` | when `WM_API_TOKEN` is set | Compared with `hmac.compare_digest` (constant time). |
| `X-WattMosaic-Contract-Version` | response only | Always set on responses, including errors. |

If no token is configured the server allows anonymous access (suitable for
loopback-only deployments). A missing or wrong token yields:

```http
HTTP/1.1 401 Unauthorized
X-WattMosaic-Contract-Version: 4.5.0
Content-Type: application/json

{"error": "unauthorized", "detail": "missing or invalid X-API-Token", "retryable": false}
```

---

## 2. Error model

All failures — 4xx and 5xx — return the same shape:

```json
{"error": "bad_request", "detail": "human readable explanation", "retryable": false}
```

| Status | `error` | When |
| --- | --- | --- |
| 400 | `bad_request` | Missing or malformed JSON body; schema validation failure on legacy routes (`/commands`, topology and audit routes). |
| 409 | `conflict` | A declaration contradicts an existing record (different fields under the same `device_id`, or a mapping for a subject/endpoint already mapped). |
| 422 | `unprocessable_entity` | A parsed JSON object that is not a valid declaration, on the declarative write routes only (`POST /physical-devices`, `/entity-links`, `/mapping-edges`). |
| 401 | `unauthorized` | Missing/invalid `X-API-Token`. |
| 404 | `not_found` | Unknown route, or a facade method returned `None` (e.g. unknown `device_id`). |
| 405 | `method_not_allowed` | Wrong HTTP method for a known path. |
| 500 | `internal_error` | Unexpected engine error; the message is not leaked to the client. |
| 503 | `engine_unavailable` | No inference backend / facade not wired yet. |
| 503 | `server_busy` | Bounded-concurrency limit reached; retry shortly. |
| 504 | `timeout` | The request exceeded the engine request timeout. |

Client guidance: treat `retryable: true` as "retry with backoff", everything else
as a permanent failure for that request. Never retry `401` until the token is
fixed.

### Validation errors

Request bodies are parsed and validated with pydantic. Declarative write routes
(`POST /physical-devices`, `POST /entity-links`, `POST /mapping-edges`) answer
**422** for a parsed object that violates the contract; every other route
(including `/commands`) keeps mapping validation failures to **400**. A body
that is not JSON at all, or is not a JSON object on a declaration route, is
**400**.

```bash
curl -sS -X POST http://127.0.0.1:8787/api/v1/commands \
  -H 'X-API-Token: secret' -H 'Content-Type: application/json' \
  -d '{"command": "not_a_command"}' -i
```

```http
HTTP/1.1 400 Bad Request
X-WattMosaic-Contract-Version: 4.5.0

{"error": "bad_request", "detail": "[{\"type\":\"literal_error\",\"loc\":[\"command\"],...}]", "retryable": false}
```

---

## 3. Endpoints

### 3.1 `GET /health`

Liveness/readiness without touching the inference path. `status` is one of
`ok`, `degraded`, `error`.

```json
{
  "status": "ok",
  "contract_version": "4.5.0",
  "engine_version": "0.3.0-dev.7",
  "database": "ok",
  "ha_connected": true,
  "ha_last_event_at": "2026-11-05T23:40:45.916958+00:00",
  "uptime_seconds": 42.5,
  "queue_depth": 0,
  "inference_last_run_at": "2026-11-05T23:40:43.001122+00:00",
  "learning_active": false,
  "details": {
    "inference_backend": "WattMosaicBackend",
    "inference_error": null,
    "ha_state": "connected",
    "samples_ingested": 443,
    "events_ingested": 7459,
    "topology": {
      "configured": true,
      "status": "candidate",
      "version": 1,
      "channels": 38,
      "devices": 28
    }
  }
}
```

`degraded` means one of: inference backend missing, Home Assistant
disconnected, database unhealthy, the persistence queue is more than half
full, or **no topology configured**. The last one matters: a topology-less
engine answers every probe, ingests every sample and emits no device at all, so
reporting `ok` there would describe a service that is not doing its job. When
`details.topology.configured` is `false`, `details.topology.reason` says why
(e.g. no multi-channel energy monitor was found).
`error` means the database failed the integrity check performed at
startup.

`database` is a cheap liveness verdict, not a fresh scan: this endpoint is
polled every few seconds by the App watchdog, and `PRAGMA integrity_check` reads
the whole file (~1.2 s on a 392 MB database). The one full scan runs at startup
and its result is reported here; `/api/v1/status` and the diagnostics report
expose the full detail on demand.

### 3.2 `GET /status`

Operational summary: engine, database, ingestion and inference counters.

```json
{
  "status": "ok",
  "contract_version": "4.5.0",
  "engine_version": "0.3.0-dev.7",
  "started_at": "2026-11-05T23:39:59.100000+00:00",
  "uptime_seconds": 128.4,
  "ha_connected": true,
  "queue_depth": 0,
  "inference": {
    "backend": "WattMosaicBackend",
    "degraded": false,
    "error": null,
    "last_run_at": "2026-11-05T23:42:07.000000+00:00",
    "cycles": 12,
    "backend_status": {
      "backend": "WattMosaicBackend",
      "disaggregation": "DisaggregationEngine",
      "model_registry": true,
      "learning": false
    }
  },
  "learning": {"active": false},
  "database": {"samples": 18234, "events": 90211},
  "quality": {"overall_score": 0.72, "issues": 3},
  "ingestion": {"samples_ingested": 443, "events_ingested": 7459}
}
```

`inference.backend_status` is the backend's own `status()` dict, redacted:
values under sensitive keys (`token`, `api_key`, `password`, …) are replaced by
`"***"`.

### 3.3 `GET /snapshot`

The latest published v3 `InferenceSnapshot` (HB §12.1): the device, group and
residual estimates of one cycle, plus the reconciled home balance.  Every watt
term is nullable; absent stays `null`, never `0` (HB §18).

```json
{
  "snapshot_id": "snap-9233f6ca6f613fbe",
  "observed_at": "2026-12-22T13:46:39.700889Z",
  "computed_at": "2026-12-22T13:46:39.705242Z",
  "versions": {
    "topology_version_id": "topo-10",
    "mapping_version_id": "map-7",
    "model_set_id": "mset-e3b0c44298fc"
  },
  "reader_measurements": [
    {"reader_id": "plug_2b1a8126a74b6d8e4baab1d4ac93c8bf", "active_power_w": 0.1, "phase": "unknown"}
  ],
  "device_estimates": [
    {
      "subject_kind": "device",
      "subject_id": "pd_from_ha_2b1a8126a74b6d8e4baab1d4ac93c8bf",
      "display_name": "Plug",
      "point_w": 0.0,
      "bounds": {"lower_w": 0.0, "upper_w": 0.0, "basis": "posterior"},
      "status": "measured",
      "identifiability": "identifiable",
      "method": "direct_reading",
      "confidence": {"measurement_quality": 1.0, "identifiability": 0.0, "freshness": 0.997},
      "source_reader_ids": ["plug_2b1a8126a74b6d8e4baab1d4ac93c8bf"],
      "evidence_refs": [{"kind": "observation", "id": "plug_2b1a8126a74b6d8e4baab1d4ac93c8bf"}],
      "versions": {
        "topology_version_id": "topo-10",
        "mapping_version_id": "map-6",
        "model_set_id": "mset-e3b0c44298fc"
      },
      "updated_at": "2026-12-22T13:45:39.517689Z",
      "provisional": false
    }
  ],
  "group_estimates": [],
  "residual_estimates": [
    {
      "reader_id": "plug_2b1a8126a74b6d8e4baab1d4ac93c8bf",
      "at": "2026-12-22T13:46:39.700889Z",
      "residual_w": 0.1,
      "baseline_w": 0.1,
      "dynamic_w": 0.0,
      "noise_sigma_w": 1.0,
      "topology_version_id": "topo-10",
      "basis": "unknown"
    }
  ],
  "reconciliation": {
    "main_w": 2105.221,
    "identified_w": 0.0,
    "group_w": 0.0,
    "unknown_w": null,
    "residual_w": 2063.246,
    "export_w": null,
    "meter_spread_w": null
  },
  "system_quality": {"timestamp": "2026-12-22T13:46:34.720405Z", "overall_score": 0.9597, "channels": {}, "issues": []},
  "stale_sources": ["refoss_main_panel_ensuite_in_floor_heating: stale_sample (age=312.7s)"],
  "unresolved_events": [],
  "unknown_estimates": null
}
```

`reconciliation` is the `ReconciliationV3` balance:
`main = identified + group + unknown + residual`. Each term is `null` when the
engine has no value for it; the balance is **never** filled with a fabricated
zero. `unknown_w` is the sum of the newest inference result's constrained
unknown-scope estimates (each `UnknownEstimate`'s `delta_w`/`point_w`): it is
numeric only when at least one such estimate exists and every one is
constrained, and `null` when the set is empty or any estimate is unconstrained
(one missing term makes the whole sum unknown, HB §18). Only a settled
(`CONFIRMED`, not `primed_only_evidence`) group publishes numeric unknown
estimates; an `UNRESOLVED` / primed-only group leaves every scope at
`delta_w: null` and the total `null`. A reader residual alone
is never split into unknown loads. When `unknown_w` is numeric and non-empty,
the additive top-level `snapshot.unknown_estimates` lists the same scopes and
values used in the sum, plus the source `event_group_id` and `versions`; it is
`null` when `unknown_w` is `null` and never contains a fabricated entry. The
read view counts every published non-stale ESTIMATED/MEASURED device point once
in `identified_w` (group sums in `group_w`) and closes the residual against
mains: `residual_w = main_w − identified_w − group_w` when `unknown_w` is
`null`, or `residual_w = main_w − identified_w − group_w − unknown_w` when a
numeric unknown estimate is present. `balance_error_w` stays `null` while any
term is `null`. The close runs in every case, including when the persisted
snapshot already carries every estimate, and the raw per-reader
`residual_estimates` points stay untouched. The residual is reported per
reader, never redistributed across devices. Snapshot schemas are
`data/schemas/inference_snapshot.json`, `reconciliation_v3.json`,
`unknown_estimate.json` and `device_estimate_v3.json`.

`GET /matrix` takes the same read view as `/snapshot`: `physical_total` folds
the current snapshot's published points (each load once: measured devices in
`measured_w`, estimated devices in `identified_w`, group sums in `group_w`,
root residual in `residual_w`, with `unknown_w` `null` unless the newest
inference result published constrained unknown-scope estimates) and a reader
total's residual is the arithmetic `measured − known_contrib − unknown` (`null`
when that would be negative or when the reader is stale). `/matrix` and the
reader/row drills (`generated_at`) carry the snapshot's `computed_at` when one
is published, so grid and drill readings share one captured snapshot instant;
the request clock is only a fallback when the snapshot has no timestamp.

### 3.4 `GET /devices`

Array of `DeviceEstimate` objects from the latest v3 snapshot. `display_name`
(contract 4.4.0, additive; unchanged in 4.5.0) is the human label of the physical device and is
`null` when none is known.

The list is the full honest inventory of every known non-retired load, in three
read-layer groups (dev.41, additive, no contract bump):

1. **Published estimates** from the latest snapshot, in snapshot order.
2. **Known-unplaced loads** (`unavailable_reason: "unplaced_no_mapping_edge"`,
   `point_w: null`, non-negativity bounds `0..null`) — linked loads with no
   in-force mapping edge.
3. **Placed loads without a published estimate**
   (`unavailable_reason: "not_yet_estimated"`, `point_w: null`, non-negativity
   bounds `0..null`, `status: "unknown"`,
   `identifiability: "insufficient_evidence"`, `method: "none"`, empty
   confidence and evidence, current matrix versions) — loads with an active
   mapping edge whose `DeviceEstimate` has not been published yet.

No `subject_id` appears twice, and retired devices/components/edges are
excluded. Placeholder rows are built only in this read layer: `/snapshot` (and
its `device_estimates`) and `/matrix` are unchanged, so a placeholder never
counts as an estimate.

```json
[
  {
    "subject_kind": "device",
    "subject_id": "pd_from_ha_2b1a8126a74b6d8e4baab1d4ac93c8bf",
    "display_name": "Plug",
    "point_w": 0.0,
    "bounds": {"lower_w": 0.0, "upper_w": 0.0, "basis": "posterior"},
    "status": "measured",
    "identifiability": "identifiable",
    "group_id": null,
    "level": null,
    "method": "direct_reading",
    "allocation_rule": null,
    "confidence": {
      "measurement_quality": 1.0,
      "event_association": null,
      "model_fit": null,
      "topology_consistency": null,
      "identifiability": 0.0,
      "sample_coverage": null,
      "freshness": 0.997
    },
    "source_reader_ids": ["plug_2b1a8126a74b6d8e4baab1d4ac93c8bf"],
    "evidence_refs": [{"kind": "observation", "id": "plug_2b1a8126a74b6d8e4baab1d4ac93c8bf"}],
    "versions": {
      "topology_version_id": "topo-10",
      "mapping_version_id": "map-6",
      "model_set_id": "mset-e3b0c44298fc"
    },
    "model_version_id": null,
    "updated_at": "2026-12-22T13:45:39.517689Z",
    "provisional": false
  }
]
```

### 3.5 `GET /devices/{device_id}`

One `DeviceEstimate` (same shape as an element of `/devices`), or `404` when
the snapshot has no such subject.

- **200** — the row exists in `/devices`, including a known-unplaced or
  not-yet-estimated read-layer row (dev.41: every `/devices` row resolves).
- **404** — unknown `subject_id`; the facade raises `NotFound`, which the
  server converts centrally to an `ErrorResponse`.

```json
{"error": "not_found", "detail": "device 'nope' not found in the v3 snapshot", "retryable": false}
```

### 3.6 `GET /topology`

The active `Topology`:

```json
{
  "version": 1,
  "created_at": "2026-11-05T23:09:38.111690+00:00",
  "status": "candidate",
  "channels": [
    {
      "ct_id": "panel_a_l1",
      "entity_id": "sensor.panel_a_ct1_power",
      "name": "Panel A L1",
      "ct_type": "main",
      "phase": "l1",
      "parent_ct_id": null,
      "polarity": "normal",
      "enabled": true,
      "expected_interval_s": 15.7,
      "reliability": 0.9,
      "topology_status": "candidate"
    }
  ],
  "devices": [
    {"device_id": "dev_fridge", "name": "Fridge", "branch_ct_ids": ["br_fridge"]}
  ],
  "notes": []
}
```

### 3.7 `GET /topology/tree`

The engine-owned panel → circuits → devices hierarchy. The client paints this
verbatim: it never re-derives structure from entity-id prefixes or friendly
names, which is how the previous view produced a branch under a panel that does
not feed it and repeated devices. The tree is computed at read time from
declared topology facts only (`panel_id`, `parent_ct_id`, `alias_of_ct_id`,
device attribution); the endpoint writes nothing and never modifies
`parent_ct_id`.

Query parameter: `include_nesting` (`bool`, default `false`). `1`, `true`,
`yes` and `on` are true; any other value, including an empty one, is false.
The default is false because nesting runs a multi-second CT sample scan.
When true the scan's duplicate candidates can merge panels whose feeds alias
each other — the merged node lists every feed in `feed_ct_ids` and, when more
than one distinct monitor name contributed, carries a `"<n> monitors"` badge —
and a `suggestions` object is added. A suggestion is advisory: a candidate
parent never becomes a tree edge, and a duplicate is an alias, so circuit and
device counts are unchanged. Declared `alias_of_ct_id` merges apply whether or
not nesting is requested; the scan only contributes what the stored topology
does not already declare. A merge can lower `stats.panels` and raise
`stats.duplicate_feeds`; `stats.circuits` and `stats.devices` cannot move.

Every node carries the same seven fields:

| Field | Meaning |
| --- | --- |
| `id` | Stable `"<kind>:<identifier>"` key, e.g. `circuit:br_fridge`. |
| `kind` | `panel`, `circuit`, `device` or `group`. |
| `label` | Display name; falls back to the underlying id when none is declared. |
| `subtitle` | Short secondary line, e.g. `"branch · l1"` or `"2 node(s)"`. |
| `badges` | `[{"text": ..., "tone": ...}]`; tone is `ok`, `warn`, `bad`, `info` or `muted`. |
| `depth_hint` | 0-based depth, for indentation without measuring the tree. |
| `children` | Always present, `[]` for a leaf. |

Kind-specific fields:

| `kind` | Additional fields |
| --- | --- |
| `panel` | `panel_id`, `monitor`, `monitors`, `feed_ct_ids`, `is_service_entry` |
| `circuit` | `ct_id`, `ct_type`, `phase`, `entity_id`, `enabled`, `parent_ct_id`, `paired_ct_id`, `alias_of_ct_id`, `topology_status`, `polarity`, `measurement_multiplier`, `latest_power_w` |
| `device` | `device_id`, `phase`, `topology_status`, `source`, `latest_power_w`, `confidence`, `via_ct_id`, and `double_pole` only when true |
| `group` | `role`: `circuits`, `devices` or `subpanels`. The trailing fallback group for unplaceable rows is labelled `Unattributed`. |

Empty groups are omitted, not rendered as empty nodes. A device appears
exactly once: under the single circuit it references, or in the panel's
`DEVICES` group when it spans two CTs or references no single circuit of that
board. A device whose CTs resolve to no panel is listed under `Unattributed`
and counted in `stats.unplaced_devices`. A circuit node carries
`latest_power_w` for shape compatibility but does not populate it; the live
reading lives on the device node.

Top-level fields:

| Field | Meaning |
| --- | --- |
| `version` | Payload schema version (currently `2`). |
| `status` | Topology status: `candidate`, `confirmed` or `rejected`. |
| `generated_at` | ISO-8601 UTC, `Z`-suffixed. |
| `topology_version` | Stored topology version; `0` when none is configured. |
| `stats` | Counts: `panels`, `circuits`, `devices`, `unplaced_devices`, `unplaced_circuits`, `max_depth`, `duplicate_feeds`, plus `channels`/`feed_circuits` (present for a built tree). |
| `roots` | Root `panel` nodes; the service entry is first, then name order. |
| `flat` | Every panel, circuit and device as a summary row, in tree order. |
| `notes` | Diagnostics about fallbacks, merges, cycles and dropped ids. |
| `suggestions` | Only when nesting was requested and a topology exists: `candidate_parents`, `duplicate_aliases`, `applied`, `note`. |

`flat` exists so a client can build a filter or a list view from one pass over
the summaries instead of walking `roots`, and without duplicating the tree in
its own state.

```json
{
  "version": 2,
  "status": "confirmed",
  "generated_at": "2026-11-11T22:25:35.431020Z",
  "topology_version": 3,
  "stats": {
    "panels": 1,
    "circuits": 1,
    "devices": 1,
    "unplaced_devices": 0,
    "unplaced_circuits": 0,
    "max_depth": 3,
    "duplicate_feeds": 0,
    "channels": 2,
    "feed_circuits": 1
  },
  "roots": [
    {
      "id": "panel:main_panel",
      "kind": "panel",
      "label": "Main Panel",
      "subtitle": "service entry · 1 circuits",
      "badges": [],
      "depth_hint": 0,
      "children": [
        {
          "id": "group:main_panel:circuits",
          "kind": "group",
          "label": "CIRCUITS",
          "subtitle": "1 node(s)",
          "badges": [],
          "depth_hint": 1,
          "children": [
            {
              "id": "circuit:br_fridge",
              "kind": "circuit",
              "label": "Fridge",
              "subtitle": "branch · l1",
              "badges": [{"text": "confirmed", "tone": "ok"}],
              "depth_hint": 2,
              "children": [
                {
                  "id": "device:dev_fridge",
                  "kind": "device",
                  "label": "Fridge",
                  "subtitle": "l1",
                  "badges": [{"text": "confirmed", "tone": "ok"}],
                  "depth_hint": 3,
                  "children": [],
                  "device_id": "dev_fridge",
                  "phase": "l1",
                  "topology_status": "confirmed",
                  "source": null,
                  "latest_power_w": null,
                  "confidence": null,
                  "via_ct_id": "br_fridge"
                }
              ],
              "ct_id": "br_fridge",
              "ct_type": "branch",
              "phase": "l1",
              "entity_id": "sensor.br_fridge_power",
              "enabled": true,
              "parent_ct_id": "main_l1",
              "paired_ct_id": null,
              "alias_of_ct_id": null,
              "topology_status": "confirmed",
              "polarity": "normal",
              "measurement_multiplier": 1.0,
              "latest_power_w": null
            }
          ],
          "role": "circuits"
        }
      ],
      "panel_id": "main_panel",
      "monitor": "Main Panel",
      "monitors": ["Main Panel"],
      "feed_ct_ids": ["main_l1"],
      "is_service_entry": true
    }
  ],
  "flat": {
    "panels": [
      {"id": "panel:main_panel", "panel_id": "main_panel", "label": "Main Panel", "monitor": "Main Panel", "feed_ct_ids": ["main_l1"], "is_service_entry": true, "depth": 0}
    ],
    "circuits": [
      {"id": "circuit:br_fridge", "ct_id": "br_fridge", "label": "Fridge", "ct_type": "branch", "phase": "l1", "parent_ct_id": "main_l1", "topology_status": "confirmed", "depth": 2}
    ],
    "devices": [
      {"id": "device:dev_fridge", "device_id": "dev_fridge", "label": "Fridge", "phase": "l1", "topology_status": "confirmed", "via_ct_id": "br_fridge", "latest_power_w": null, "confidence": null, "source": null, "depth": 3}
    ]
  },
  "notes": [
    "Read-time view: parent_ct_id is never modified by this endpoint.",
    "A panel's feed is the set of 'main' CTs declaring that panel.",
    "A duplicate feed is an alias, not a child: panels measured by two monitors are merged into one node.",
    "Devices spanning two CTs (double-pole) are listed in the panel's DEVICES group; no single circuit owns them."
  ]
}
```

- **200** — the tree.
- **200** — with empty `roots` when no topology is configured. This is not an
  error: `status` is `candidate`, `topology_version` is `0`, `stats` counts are
  zero (and omit `channels`/`feed_circuits`), and `notes` is
  `["no topology configured"]`.
- **503** — no inference backend/facade is wired (same as every endpoint).

Ordering is deterministic for a given topology and latest-results map: roots,
circuits, devices and flat rows are sorted by stable keys, so two responses
differ only in `generated_at` and can be diffed directly.

### 3.8 `POST /discover/placements`

Learns which fixtures sit on which shared CT row from recorded history, and
reports what it could not prove. Analysis always writes nothing; a write
requires `apply: true` **and** the engine's `auto_placement` option enabled.

Every field is optional, so `{}` is a valid "show me what you would place"
request:

```json
{"lookback_hours": 24, "apply": false, "include_groups": true, "max_candidates": 200}
```

- `apply` defaults to **false**.
- `include_groups` defaults to **true**; it controls only the tier-B advisory
  groups (the long-window aggregate fit), which never become devices. A group
  the ranked path proves from one measured event (`source: "co_toggle"`) is
  always reported: it is what *decides* its members are not placed, so hiding it
  would leave their refusal without its measurement. Neither kind becomes a
  device.
- `lookback_hours` must be finite, greater than `0` and at most `2160`
  (90 days); anything else is `400`.
- `max_candidates` must be a positive integer. A run that had more candidates
  than the limit analyses the first `max_candidates` (sorted by entity id) and
  says so in `notes`; the omitted entities are not silently treated as analysed.

Response (frozen shape; `accepted`, `refused`, `groups`, `withheld` and
`skipped` are always present):

```json
{
  "ok": true,
  "applied": false,
  "lookback_hours": 24,
  "topology_version": 3,
  "stats": {
    "candidate_entities": 81, "refused_entities": 4,
    "branch_rows": 32, "observations": 132,
    "accepted": 8, "groups": 3, "withheld": 14
  },
  "accepted": [
    {
      "device_id": "dev_auto_kitchen_island_lights",
      "entity_id": "light.kitchen_kitchen_island_lights",
      "name": "Kitchen Island Lights",
      "ct_id": "refoss_main_panel_lights_ct1",
      "ct_label": "Lights CT1",
      "panel_name": "Refoss - Main Panel",
      "on_w": 74.2,
      "off_w": 73.4,
      "symmetry": 0.989,
      "agreement": 0.912,
      "corroborations": 11,
      "specificity_z": 405.2,
      "dimmable": false,
      "evidence": ["Measured 74.2 W ...", "..."],
      "applied": false
    }
  ],
  "refused": {"light.x": "already configured by the user; left unchanged"},
  "groups": [
    {
      "ct_id": "refoss_main_panel_lights_ct2",
      "ct_label": "Lights CT2",
      "panel_name": "Refoss - Main Panel",
      "total_w": 363.8,
      "r2": 0.7912,
      "r2_null_p95": 0.1447,
      "r2_margin": 0.647,
      "individually_identifiable": false,
      "members": [
        {"entity_id": "light.basement_basement_bar_pot_lights",
         "name": "Basement Bar Pot Lights", "estimated_w": null}
      ],
      "evidence": ["5 of 6 group members co-toggle within 5 s; ..."]
    }
  ],
  "withheld": {"light.y": "co_toggles_with_another_fixture_on_lights_ct2"},
  "skipped": {},
  "notes": ["..."]
}
```

- `accepted[].applied` reflects whether *that* device was actually written.
  When the write is declined (opt-in disabled, or `apply: false`) the analysis is
  still returned, with a `detail` explaining the refusal.
- Applying is idempotent over prior auto placements (ADR-0049, ADR-0051). The
  active `auto_placement` mapping edges are converged by diff: an unchanged
  subject keeps its existing row in place, while only removed or moved subjects
  are retired append-only (they keep their rows, lifecycle `retired` /
  `valid_until`) and only new/moved subjects get a fresh collision-free row. A
  matching discovery `load_state` link is reused instead of appending a second
  open one, and a dropped fixture's stale open discovery link is closed
  append-only; user/non-auto edges and discovery `power_measurement` links are
  never touched, and a subject that already has an in-force user edge is not
  auto-placed. An unchanged `apply: true` run is a true no-op: `applied` is
  still `true`, but no mapping version, `mapping_version_id`, system event,
  promotion hook or background job is produced. A later `apply: true` run whose
  plan or short-circuit is empty withdraws the prior auto state; `apply: false`,
  `apply` omitted or the opt-in off writes nothing. When a mapping version was
  appended the response carries the additive `mapping_version_id`.
- `groups` is always present. It is empty when there is nothing to report; it is
  not emptied by `include_groups: false`, which suppresses only the tier-B
  aggregate fit. A group is **evidence only**: its members' individual wattages
  are not identifiable, so no device is created from one.
- Each entry in `groups` carries, additively, a `source`: `"co_toggle"` for a
  group the ranked path proved from one measured event (the members switched
  together and the row moved once by their sum), or `"aggregate_fit"` for a
  tier-B group separated by a long-window fit. A `"co_toggle"` group has
  `r2`, `r2_null_p95` and `r2_margin` set to `null` — no fit produced it — and
  its `total_w` is the measured step, never a sum of per-member guesses. Its
  members are always listed, each with `estimated_w: null`. A grouped entity
  never appears in `accepted`, its `ranked[]` entry has `typical_w: null`, and
  its entry gains `grouped_with` (the member ids), so no ranked row claims the
  whole shared step.
- `withheld` names candidates that were seen but not offered as a device.
- `refused` names candidates declined by a rule, with the reason. A refusal is
  never silent.
- `stats.refused_entities` counts every state entity looked at and declined,
  including domains that can never be a fixture (a whole-house snapshot has
  hundreds of sensors that are not worth listing individually).

Candidates come from Home Assistant state **domains** (`light`, `switch`, `fan`,
`input_boolean`) and their evidentiary role — never from a friendly name, an HA
area, a manufacturer or a registry device. An entity the user already declared,
or WattMosaic's own output, is not a candidate.

An entity whose registry `entity_category` is `config` or `diagnostic` is also
not a candidate (`not_a_load_entity_category`). Those are settings and telemetry
for a device, not loads it draws: a Sonos `crossfade` switch changes how the
speaker mixes a source, and a Frigate `detect` switch arms a camera's motion
detector. Neither adds watts to a circuit. The distinction is a declared
registry field, not a name heuristic, and it matters to the *fit* as well as the
placement: on the reference install these entities were 229 of 410 candidates and
they all toggle together when their automation fires, so they formed one
92-member "group" that inflated the row's shuffled null and hid real lighting
circuits. Refusing them leaves 181 candidates — still including all 75 lights and
all 63 Lutron switches — and the largest genuine co-toggle group is 4.

An entity with **no** registry row is still a candidate: the domain check runs
regardless, because the state alone is evidence that something is switching.

- **200** — the analysis result (possibly with no placements). A missing topology
  is reported in the body (`"ok": false`, `"detail": "no topology to place
  devices on"`, and the same keys with empty/zero values), never as a `404`.
- **400** — invalid `lookback_hours`/`apply`/`include_groups`/`max_candidates`.
- **503** — no inference backend/facade is wired.

### 3.9 `PUT /topology`

Replaces the topology. The body is a complete `Topology` document; unknown
fields are rejected.

Semantic requirements (enforced by the API, beyond schema validation):

1. `channels` must be non-empty.
2. At least one channel must have `ct_type: "main"` — reconciliation needs a
   power reference.
3. `devices` must be non-empty — there must be something to disaggregate.

Because every `Topology` field has a default, `{}` would otherwise be accepted;
it is rejected with `400`:

```json
{"error": "bad_request", "detail": "topology must contain at least one channel; topology must contain at least one device", "retryable": false}
```

Minimal valid request:

```bash
curl -sS -X PUT http://127.0.0.1:8787/api/v1/topology \
  -H 'X-API-Token: secret' -H 'Content-Type: application/json' \
  -d '{
    "channels": [
      {"ct_id": "main_l1", "entity_id": "sensor.m1", "ct_type": "main", "phase": "l1"},
      {"ct_id": "br_fridge", "entity_id": "sensor.br1", "ct_type": "branch", "phase": "l1", "parent_ct_id": "main_l1"}
    ],
    "devices": [{"device_id": "dev_fridge", "branch_ct_ids": ["br_fridge"]}]
  }'
```

Returns the stored topology (with the database-assigned `version`).

### 3.10 `POST /topology/confirm`

Promotes the current candidate topology to `confirmed`. No body required.

```json
{"status": "confirmed"}
```

`404` when no topology is configured.

### 3.11 `GET /quality`

`DataQualityReport` for the latest evaluation:

```json
{
  "timestamp": "2026-11-05T23:42:08.000000+00:00",
  "overall_score": 0.72,
  "channels": {
    "room_a_power": {
      "domain": "power",
      "unit": "W",
      "score": 0.55,
      "status": "degraded",
      "value_w": 6.42,
      "value_kwh": null,
      "reliability_factor": 0.55,
      "repeated": false,
      "issues": ["room_a_power: measurement_overlap (cluster size 10)"]
    },
    "panel_a_energy": {
      "domain": "energy",
      "unit": "kWh",
      "score": 1.0,
      "status": "good",
      "value_w": null,
      "value_kwh": 1426.0,
      "monotonic": true,
      "reset_count": 0,
      "max_drop_kwh": 0.0,
      "issues": []
    }
  },
  "issues": [
    "measurement_overlap (identical value 6.420 W at the same instant across 10 entities (size=10, members=room_a_power,room_b_power,...): identical simultaneous values across independent entities indicate a shared template or duplicate source; they are not independent measurements and must not be used as direct measurements. Reliability contribution reduced.)"
  ]
}
```

Notes:

- **Power and energy are separate domains.** Energy counters are reported as
  `value_kwh` with `"unit": "kWh"`; `value_w` is always `null` for them.
- Identical simultaneous power values are grouped into **one** issue per
  cluster, listing every member and the cluster size; channels are kept but
  their reliability is reduced.
- Repeated identical values are flagged `repeated: true` and are not treated as
  new measurements.
- **Additive endpoint counts (dev.51, amended dev.53 E6).** The payload also
  carries `endpoints_enabled`, `endpoints_with_sample`, `endpoints_stale` and
  `endpoints_missing`. `endpoints_with_sample` counts only enabled endpoints
  whose channel is `good` **and** `fresh` (the same rule as the channel
  `fresh` flag); a `stale` channel with a held `value_w` is counted in
  `endpoints_stale`, not in `endpoints_with_sample`. The counts sum:
  `endpoints_with_sample + endpoints_stale + endpoints_missing = endpoints_enabled`.

### 3.12 `GET /diagnostics`

Redacted support bundle: engine health, Home Assistant status, per-channel
health, model state, database integrity, recent errors, configuration, and the
inference backend self-description.

```json
{
  "generated_at": "2026-11-05T23:42:12.000000+00:00",
  "ok": true,
  "engine_health": {"status": "ok", "uptime_seconds": 132.6},
  "home_assistant": {"connected": true, "state": "connected", "reconnect_attempt": 0},
  "channels": {"room_a_power": {"channel": "room_a_power", "sample_count": 214}},
  "aligner": {"channels": 60, "samples": 4100},
  "models": {"devices": {}, "count": 0},
  "inference_quality": {"available": true, "report": {}},
  "database": {"available": true, "schema_current": true},
  "errors": {"available": true, "recent_system_events": [], "recent_quality_events": []},
  "configuration": {"ha_url": "http://homeassistant.local:8123", "api_token": "***"},
  "inference_backend": {
    "backend": "WattMosaicBackend",
    "disaggregation": "DisaggregationEngine",
    "model_registry": true,
    "learning": false
  }
}
```

Every sensitive value (tokens, passwords, keys) is replaced by `"***"`
recursively before the response is written.

**Additive `endpoints` coverage block (dev.51, amended dev.53 E6).**
`endpoints` reports enabled-endpoint coverage consistent with `/quality`
channel statuses:

| Field | Meaning |
| --- | --- |
| `enabled` | enabled measurement endpoints |
| `with_current_reading` | endpoints whose quality channel is `good` **and** `fresh` (not `stale`/`degraded`/`bad`/`missing`) |
| `stale` | count of endpoints whose channel has a held value but is not current (`fresh: false`) |
| `missing_count` | count of endpoints whose channel is `missing` / has no value |
| `stale_or_missing` | `stale + missing_count` |
| `stale_endpoints` | list of `{endpoint_id, display_name, status, reason, age_seconds}` for the stale endpoints |
| `missing` | list of `{endpoint_id, display_name, reason}` for the missing endpoints |

`with_current_reading + stale + missing_count = enabled`. Example (dev.52 live
payload): `enabled 45, with_current_reading 30, stale 1, missing_count 14,
stale_or_missing 15`; the stale floor-heating channel is listed in
`stale_endpoints`, not hidden in `with_current_reading`.

### 3.13 `GET /models/{device_id}`

Model versions available for a device, with the currently active one.

```json
{
  "device_id": "dev_fridge",
  "active": {
    "device_id": "dev_fridge",
    "model_type": "binary",
    "version": 2,
    "status": "active",
    "sample_count": 148,
    "confidence": 0.91
  },
  "versions": [
    {"device_id": "dev_fridge", "model_type": "binary", "version": 1, "status": "rolled_back"},
    {"device_id": "dev_fridge", "model_type": "binary", "version": 2, "status": "active"}
  ]
}
```

- **200** — at least one version exists.
- **404** — no model has been learned for the device yet (facade returns
  `None`/raises `NotFound`).

### 3.14 `POST /commands`

Sends a `ServiceCommand`. The body is validated; unknown commands or fields are
`400`, never `422` (this route is not a declarative write route).

```json
{
  "command": "start_learning",
  "device_id": "dev_fridge",
  "parameters": {}
}
```

Allowed values: `start_learning`, `pause_learning`, `resume_learning`,
`accept_sample`, `reject_sample`, `rebuild_model`, `reset_device_model`,
`freeze_model`, `unfreeze_model`, `rebuild_topology`, `run_diagnostics`,
`export_device_data`, `discover_placements`.

`discover_placements` also has a dedicated route (`POST /discover/placements`,
§3.8); the command form accepts the same `lookback_hours`/`apply` parameters and
is kept for clients that already speak `POST /commands`.

Response is a `ServiceResult`:

```json
{"ok": true, "command": "start_learning", "detail": "learning active", "data": null}
```

A recognised but unsupported command returns **200** with `"ok": false` and a
reason — it is a valid request that the engine declined, not a malformed one:

```json
{"ok": false, "command": "rebuild_model", "detail": "rebuild_model requires the learning backend, which is not installed"}
```

### 3.15 `GET /export/{device_id}`

JSON export of everything the engine knows about a device: samples, inferred
results, learning samples, model versions and metadata.

```json
{
  "device_id": "dev_fridge",
  "exported_at": "2026-11-05T23:42:15.000000+00:00",
  "inference_results": [],
  "learning_samples": [],
  "model_versions": [],
  "topology": {}
}
```

`404` when the device is unknown to both the database and the topology.

### 3.16 `GET /metrics`

Prometheus exposition format (`text/plain`). Example:

```text
# HELP wattmosaic_up Engine process is up (1) or unavailable (0)
# TYPE wattmosaic_up gauge
wattmosaic_up 1
# HELP wattmosaic_engine_status Engine status as a label
# TYPE wattmosaic_engine_status gauge
wattmosaic_engine_status{status="ok"} 1
# HELP wattmosaic_ha_connected Home Assistant WebSocket connected
# TYPE wattmosaic_ha_connected gauge
wattmosaic_ha_connected 1
# HELP wattmosaic_queue_depth Ingestion queue depth
# TYPE wattmosaic_queue_depth gauge
wattmosaic_queue_depth 0
# HELP wattmosaic_uptime_seconds Engine uptime
# TYPE wattmosaic_uptime_seconds counter
wattmosaic_uptime_seconds 132.6
# HELP wattmosaic_contract_info Contract version
# TYPE wattmosaic_contract_info gauge
wattmosaic_contract_info{version="4.5.0",engine="0.3.0-dev.7"} 1
```

Metrics must never fail a scrape: if the backend cannot produce them, a
fallback exposition built from `/health` is returned with status `200`.

---

### 3.17 `GET /circuits`

Stored circuit scopes derived by the analysis pass (`contracts.py:691`,
`main.py:2052`). **Bare JSON array**, ordered by `circuit_id`
(`database.py:1005`).

A circuit is written only after a pass had the evidence to name a class, and
`classification_status` stays `candidate` until a user confirms it
(`api/server.py:543`). Nothing here classifies or writes.

```json
[
  {
    "circuit_id": "cir_4b1e…",
    "name": null,
    "panel_id": "panel_a",
    "classification": "dedicated",
    "classification_status": "candidate",
    "parent_circuit_id": null,
    "measurement_basis": "ct_measured",
    "updated_at": "2026-11-13T12:00:00+00:00",
    "ct_ids": ["br_fridge"],
    "device_ids": ["dev_fridge"],
    "metadata": {"classification_confidence": 0.82}
  }
]
```

- Empty database → **`[]`**. There is no fabricated placeholder circuit: "no
  pass has run" and "no circuit exists" are the same honest answer here.
- A read failure is also `[]` (`main.py:2061`), because inventing an error
  payload would make a transient storage problem look like a topology fact.
- `503` when the facade does not implement the method (`NullFacade`).

### 3.18 `GET /relations?kind=`

Stored typed edges, **grouped by kind** (`main.py:2065`). The four kinds are
never merged: `DEVICE_CT_ASSOCIATION`, `CT_MEASUREMENT_OVERLAP`,
`ELECTRICAL_PARENT_CHILD` and `CIRCUIT_MEMBERSHIP` answer different questions
(`api/server.py:559`).

Query parameter: `kind` (optional, exact enum value). Without it, every kind
with at least one row is reported. With it, the requested kind is always present
— as `[]` when empty — so a caller can distinguish "none of this kind" from
"filter ignored".

```json
{
  "kinds": {
    "device_ct_association": [
      {
        "relation_id": "dca_7f2a…",
        "kind": "device_ct_association",
        "subject_id": "dev_fridge",
        "object_id": "br_fridge",
        "status": "candidate",
        "confidence": 0.949375,
        "requires_confirmation": true,
        "declared_by": "inference",
        "algorithm_version": "assoc:disagg@2.0",
        "valid_from": "2026-11-13T11:40:00+00:00",
        "valid_to": null,
        "created_at": "2026-11-13T12:00:00+00:00",
        "evidence": {"verdict": "supported", "stats": {"lag_s": 0.0}}
      }
    ]
  },
  "counts": {"device_ct_association": 1},
  "requires_confirmation": ["dev_fridge"]
}
```

| Key | Meaning |
| --- | --- |
| `kinds` | `{kind: [edges]}`; `evidence` is decoded JSON, `requires_confirmation` is a bool |
| `counts` | `{kind: len(edges)}` for the kinds present |
| `requires_confirmation` | sorted, de-duplicated `subject_id`s of edges still awaiting a user |

The third key exists so a client does not have to re-derive "which of these is a
proposal". Everything the pass emits is a proposal until confirmed
(`docs/limitations_v2.md` §4).

### 3.19 `GET /devices/{device_id}/records?limit=`

The v3 append-only interpretation chain for one device, read from
`event_inference_records` (`api/routes/devices.py:60`,
`core/diagnostics_api.py:347`, `storage/repositories/evidence.py:660`).
**Bare JSON array**, oldest first by `created_at`.

A device's chain is every `event_inference_records` row whose
`result_json.device_estimates` holds an entry with `subject_id == device_id`
(component-subject entries with the same `subject_id` match too). A numeric
JSON `subject_id` never matches a string device id. The SQLite JSON1 predicate
is pushed into the query when the bundled library has it, otherwise a bounded
scan over the created-time index stops at `limit` matches; either way only the
newest `limit` matching rows are decoded and the output is reversed to oldest
first.

Query parameter: `limit` (numeric, default `200`, range `1`–`5000`). The bound
keeps the *newest* rows, then the payload is returned in the order it happened
(`api/routes/devices.py:63`, `api/server.py:354`). The read runs in a worker
thread (`asyncio.to_thread`), never on the event loop.

```json
[
  {
    "record_id": "rec-a1b2c3…",
    "event_group_id": "grp-7d1e…",
    "interpretation_revision": 2,
    "previous_record_id": "rec-0001…",
    "reason": "late_data",
    "created_at": "2026-12-28T10:05:00Z",
    "status": "revised",
    "record_status": "revised",
    "result_status": "revised",
    "point_w": 42.5,
    "estimate_status": "estimated",
    "identifiability": "identifiable",
    "method": "joint_delta",
    "bounds": {"lower_w": 0.0, "upper_w": 100.0, "basis": "non_negativity"},
    "confidence": {"measurement_quality": 0.9},
    "unavailable_reason": null,
    "versions": {
      "topology_version_id": "topo-1",
      "mapping_version_id": "map-1",
      "model_set_id": "mset-1"
    },
    "updated_at": "2026-12-28T10:05:01Z",
    "estimate": {"subject_kind": "device", "subject_id": "dev_fridge", "point_w": 42.5, "status": "estimated"},
    "device_estimates": [
      {"subject_kind": "device", "subject_id": "dev_fridge", "point_w": 42.5, "status": "estimated"}
    ],
    "event_group_revision": 1,
    "result_id": "res-…",
    "device_id": "dev_fridge",
    "timestamp": "2026-12-28T10:05:00Z",
    "revision": 2,
    "power_w": 42.5,
    "previous_power_w": 40.0,
    "confidence_json": "{\"measurement_quality\": 0.9}"
  }
]
```

- Each entry exposes the record fields (`record_id`, `event_group_id`,
  `interpretation_revision`, `previous_record_id`, `reason`, `created_at`), the
  record status (`status`/`record_status`/`result_status`, from
  `result_json.status`) kept distinct from the estimate status
  (`estimate_status`, from the matched estimate's `status`), the matched
  estimate fields (`point_w`, `identifiability`, `method`, `bounds`,
  `confidence`, `unavailable_reason`, `versions`, `updated_at`) and cheap
  legacy aliases (`device_id`, `timestamp`, `revision`, `power_w`,
  `previous_power_w`, `confidence_json`).
- **Absent is `null`.** A non-identifiable or unknown estimate carries
  `point_w: null` (never `0`), justified `bounds` and its `unavailable_reason`.
- **Stored negative device points read as unknown.** A row saved before dev.37
  with a negative consumer `point_w` is returned as `point_w: null`,
  `estimate_status: unknown`, `identifiability: insufficient_evidence`,
  `method: none`, `bounds: {lower_w: 0.0, upper_w: null, basis:
  "non_negativity"}`, empty `confidence` (and `confidence_json: "{}"`) and
  `unavailable_reason: "negative_estimate"`; `GET /events/{id}` returns the
  same view in `records[].result.device_estimates`. The record lifecycle
  `status`/`record_status`/`result_status`, `event_group_id`, revision,
  group estimates and signed reader residuals are unchanged, and the stored
  row is not rewritten.
- **Unknown `device_id` → `200` + `[]`**, not `404`. A direct-measured plug
  with no v3 interpretation records also answers `200` + `[]`; a device with no
  record is not a missing resource, it is a device with no history.
- A malformed `result_json` row is skipped rather than raised.
- A non-numeric `limit` → `400 bad_request`, and an out-of-range value →
  `400` with the bound in `detail` (`api/server.py:354`).
- Revisions are append-only: `interpretation_revision` (`revision` alias)
  strictly increases within an event group, `previous_record_id` cites the row
  it supersedes, and `record_id` is a stable hash of the group, revision,
  result id and reason (`inference/records.py:249`).

### 3.20 `GET /residuals?hours=&limit=`

Recent residual observations, newest first (`main.py:2114`).

| Parameter | Default | Range |
| --- | --- | --- |
| `hours` | `24` | `0`–`2160` |
| `limit` | `500` | `1`–`5000` |

```json
{
  "window_hours": 24.0,
  "count": 1,
  "components": [
    {
      "id": 41,
      "timestamp": "2026-11-13T12:00:00+00:00",
      "reconciliation_id": null,
      "residual_w": -125.0,
      "kind": "negative",
      "resolved": false,
      "unresolved_since": "2026-11-13T11:59:00+00:00",
      "quality_status": "good",
      "basis": "ct_measured",
      "baseline_w": null,
      "dynamic_w": null,
      "explained_by_device_w": {}
    }
  ],
  "note": "A residual is signed: …"
}
```

A residual is **signed and never clamped**: a positive value is unaccounted
load, a negative value is measured load no device explains
(`main.py:2125-2128`). `resolved` is a stored boolean; `false` is a legitimate
permanent state, not a queue item (`docs/residual_analysis.md`).

**Additive basis labelling (dev.53 E7).** Each component's `residual_w` is a
**signed residual**, not the reader's measured power:
`R_r = Y_r − Σ_c β·Y_c − Σ_i H_ri·P_i` (the reader's measured power minus its
accounted child readers and directly observed subject estimates). A main
reader's residual is therefore smaller than its snapshot
`reader_measurements[].active_power_w` by the accounted child/subject power
(dev.52 main L2: `1126.52 − 9.263 = 1117.257 W`). The payload and every
component now carry additive fields so a client can label the value honestly:

| Field | Value | Meaning |
| --- | --- | --- |
| `basis_kind` | `"signed_residual"` | the value is a residual, not a measurement |
| `definition` | string | the formula above, in prose |
| `aggregation` | `"newest_rows_in_window"` | rows are the newest points in the `hours` window across readers, not a per-reader average or the latest reading only |

The stored rows and the arithmetic are unchanged (`window_hours` is still the
look-back window, `components` are still ordered newest first).

Storage failure returns `{"window_hours": …, "count": 0, "components": []}`
without the `note` (`main.py:2120`) — the count is a count, never an estimate.

### 3.21 `GET /isolation`

Isolation verdict counts from the last analysis pass, plus the individual
verdicts (`main.py:2132`, `audit.py:979`).

```json
{
  "at": "2026-11-13T12:00:00+00:00",
  "mode": "incremental",
  "source": "last_analysis_pass",
  "scope": "retained_verdicts",
  "algorithm_version": "disagg@2.0",
  "counts": {"analysed": 3, "isolated": 2, "contaminated": 1, "insufficient_data": 0},
  "verdicts": [
    {
      "event_id": "dev_fridge@2026-11-13T11:59:30+00:00",
      "device_id": "dev_fridge",
      "status": "isolated",
      "reason": "isolated",
      "occurred_at": "2026-11-13T11:59:30+00:00",
      "window_start": "2026-11-13T11:59:30+00:00",
      "window_end": "2026-11-13T12:00:30+00:00",
      "competing_device_ids": [],
      "power_window_contaminated": false
    }
  ]
}
```

`source` is the honesty field, and its four values mean different things:

| `source` | Meaning | Emitted by |
| --- | --- | --- |
| `last_analysis_pass` | a pass has run; counts cover the retained verdicts (`scope="retained_verdicts"`) | `audit.py:1011` |
| `no_analysis_pass_yet` | the pass exists but has not run since start | `audit.py:992`, `integration.py:888` |
| `no_analysis_pass` | the backend exposes no isolation status at all | `main.py:2137` |
| `unavailable` | the pass raised while answering | `main.py:2150` |

`analysed == 0` with `source="no_analysis_pass_yet"` is **not** an all-clear:
nothing has been analysed. That distinction is the reason the endpoint exists in
this shape (`api/server.py:596`).

`event_id` is the source's own id when it has one; a transition bridged from
`main.py` carries none, so the isolator synthesises a deterministic
`device@timestamp` identity instead of a UUID (`isolation.py:356`).

`verdicts` is sorted by `(occurred_at, device_id, event_id)`, so the payload is
stable across calls. The retained set is bounded by
`DEFAULT_VERDICT_HISTORY = 512` (`audit.py:93`) — this is the last few minutes of
analysis, not all history.

### 3.22 Read-only audit surface: shared rules

The five routes above (`/circuits`, `/relations`, `/devices/{id}/records`,
`/residuals`, `/isolation`) share three properties:

1. **Read-only.** None triggers analysis or a write (`api/server.py:718`), so a
   UI refresh cannot become an unbounded operation on the event loop. The
   records route reads the v3 `event_inference_records` chain (§3.19); its
   SQLite read runs in a worker thread (`asyncio.to_thread`), so a dense
   history never blocks the loop.
2. **`503` without a facade.** `NullFacade` has no audit methods, so each route
   answers `503` rather than an empty `200` (`test_audit_api_e2e.py:328`).
   `StubFacade` returns an empty list for `/devices/{id}/records`.
3. **Contract header preserved.** Every response, including these, carries
   `X-WattMosaic-Contract-Version` (`test_audit_api_e2e.py:282`).

Bad numeric query parameters are transported as `400` with
`{"error": "bad_request", "detail": …}`; this audit surface never answers `422`.

### 3.23 `GET /samples`

Raw reader samples stored in `ct_samples`, **oldest first**
(`api/routes/samples.py`, `core/debug_api.py`). This is the raw-capture read the
`#/debug` view uses to show the readings behind an event window; the HA
recorder remains the production history, so raw CT capture is off by default
(ADR-0042).

| Parameter | Default | Notes |
| --- | --- | --- |
| `reader_id` | all readers | exact reader id; an unknown reader is `200` + `[]` |
| `since` | unbounded | ISO-8601 inclusive lower bound on `observed_at` (naive = UTC) |
| `until` | unbounded | ISO-8601 inclusive upper bound on `observed_at` (naive = UTC) |
| `limit` | `200` | integer, clamped to `1`–`500` |

The `limit` keeps the **newest** rows inside the window, then the rows are
returned oldest-first so the page can replay them in order. A malformed
timestamp, a malformed `limit`, or `since` after `until` is `400 bad_request`.

```json
{
  "samples": [
    {
      "reader_id": "ct_kitchen",
      "observed_at": "2026-01-01T12:00:00Z",
      "received_at": "2026-01-01T12:00:01Z",
      "active_power_w": 412.5,
      "current_rms_a": null,
      "voltage_rms_v": null,
      "reactive_power_var": null,
      "power_factor": null,
      "energy_wh": null,
      "phase": "l1",
      "leg": null,
      "voltage_reference_v": null,
      "measurement_type": "instantaneous",
      "measurement_window_ms": null,
      "calibration_version": "cal-3",
      "measurement_basis": "ct_measured",
      "quality_flags": [],
      "sequence": 7
    }
  ],
  "count": 1,
  "reader_id": null,
  "since": null,
  "until": null,
  "limit": 200,
  "raw_capture": {"days": 2, "enabled": true}
}
```

- **Absent is `null`, never `0`.** An unsupported measurement (`active_power_w`,
  `current_rms_a`, …) stays `null` rather than being fabricated as zero
  (HB §18).
- **`raw_capture` is the honesty field.** With capture off the default answer is
  `samples: []`, `count: 0`, with `{"days": 0, "enabled": false}` — an off
  capture is not a fault. It mirrors the `raw_capture` detail in `GET /health`
  (and `report.engine_health.raw_capture` in `GET /diagnostics`). When the
  backend has no sample read (a bare `NullFacade`), the route still answers
  `200` with an empty list and `raw_capture: null`.
- **Bounded read.** The read runs off the event loop, over the pooled read
  connection, and ordered by `observed_at DESC, sequence DESC` so the indexes
  added in migration 32 (`idx_ct_samples_observed`,
  `idx_ct_samples_ct_observed`) let it stop at `limit` instead of sorting the
  whole capture horizon.

### 3.24 `POST /physical-devices`

Declare a physical device (append-only). The body is validated by the
contract; a create answers **201** with `{"device": {...}, "created": true}`.

```json
{"device_id": "pd_toaster", "name": "Toaster"}
```

`device_id` is optional (an omitted id generates a `pd_<ULID>`); `origin`
defaults to `"user"`, and `created_at` is server-owned. Repeating the identical
declaration (explicit `device_id`, same fields) is an idempotent **201** replay
with `"created": false` and the stored row. A *different* declaration under an
existing `device_id` answers **409** `conflict`; nothing is overwritten.
Unknown keys, invalid enum values or missing required fields are **422**
`unprocessable_entity`.

### 3.25 `POST /entity-links`

Declare that an HA entity drives a device or component target (append-only,
contiguous supersession for same-target role changes).

```json
{
  "entity_id": "switch.kettle",
  "target_kind": "device",
  "target_id": "pd_kettle",
  "role": "load_state"
}
```

`target_kind` is `device` or `component`; `role` defaults to `"load_state"`;
`declared_by` defaults to `"user"`. Response (`201`):

```json
{
  "link": {"entity_id": "switch.kettle", "target_kind": "device", "target_id": "pd_kettle",
           "role": "power_measurement", "valid_from": "…", "valid_until": null, "declared_by": "user"},
  "created": true,
  "superseded": []
}
```

- **201** — created, or an idempotent replay (`"created": false`, `"superseded": []`).
- **201 with `superseded`** — a same-entity, same-target declaration with a
  different role closes the old open row at the replacement's `valid_from`
  (keeping it in history) and appends the new row; `superseded` lists the
  closed rows.
- **404** — the target device/component is unknown (`not_found`).
- **422** — invalid role, missing field or unknown key (`unprocessable_entity`).
- **400** — missing/malformed or non-object JSON.

### 3.26 `POST /mapping-edges`

Declare a mapping edge between a subject (device, component or unknown
profile) and a measurement endpoint. A new declaration appends a candidate
mapping version; `promote: true` activates it.

```json
{
  "subject_kind": "device",
  "subject_id": "pd_kettle",
  "endpoint_id": "ct_kettle",
  "observability": "direct",
  "promote": true
}
```

- **201** — `{"edge": {...}, "mapping_version_id": "map-N", "created": true, "promoted": true}`.
  `promote` defaults to `false`; an explicit `lifecycle` is also accepted
  (defaults to `candidate`, or `confirmed` with `promote: true`).
- **201 replay** — an identical open declaration returns the stored edge and
  version with `"created": false`; a replay with `promote: true` promotes that
  version if it is not already active (`"promoted": true`).
- **201 new edge after closed history** — if a prior edge for the same
  subject/endpoint was retired (`valid_until` set), a differing declaration is
  stored under a fresh id (`…#2`) and never rewrites the old row.
- **409** — an open edge for the same subject/endpoint exists with differing
  fields (`conflict`).
- **404** — unknown endpoint, subject device/component, or unknown profile.
- **422** — missing `observability`, invalid observability/lifecycle,
  caller-supplied `mapping_edge_id`, non-boolean `promote`, non-object
  `evidence`, or `valid_until <= valid_from`.
- **400** — missing/malformed or non-object JSON.

### 3.27 `POST /topology/edges`

Declare a user topology edge. The body names the relation and its endpoints;
`declared_by` defaults to `"user"`.

```json
{
  "relation": "same_conductor",
  "source": "ct_main_panel",
  "target": "ct_main_copy",
  "declared_by": "user"
}
```

A SAME_CONDUCTOR edge is stored canonical -> alias (source = canonical
conductor, target = alias); legacy `alias_of_ct_id` rows are normalised at read
time. The write validates the edge, records a `declared` `ConfigurationEvent`,
and appends and promotes a topology version (**201**
`{"version_id": "topo-N", "event_id": "evt-declare-…", "edge_id": "te-…"}`).
Re-declaring the same logical edge closes the prior row with `valid_until` and
writes a new `edge_id`; the old row stays in history. An unknown relation,
empty/self endpoint or CONTAINS cycle is **400**.

The four declarative write routes (and all routes) require `X-API-Token` when
a token is configured (**401** otherwise).


### 3.28 `GET /mapping`

Read-only, small summary of the active mapping: the active mapping version id,
the active edges' counts by lifecycle and observability, and up to five recent
mapping versions newest first. This is not the removed legacy matrix
projection; use `GET /matrix` for cells, rows and reader totals.

```json
{
  "active_version_id": "map-3",
  "edge_count": 3,
  "lifecycle_counts": {
    "candidate": 0, "provisional": 1, "confirmed": 2, "conflicted": 0,
    "suspected_change": 0, "rejected": 0, "retired": 0
  },
  "observability_counts": {
    "direct": 1, "expected": 1, "inferred": 0, "partial": 1,
    "unknown": 0, "not_observable": 0, "conflicted": 0
  },
  "recent_versions": [
    {"version_id": "map-3", "number": 3, "status": "active",
     "created_at": "2026-01-01T00:00:00+00:00", "digest": "…", "edge_count": 3}
  ]
}
```

- **200** — the summary above; one mapping read and one versions read.
- **401** — missing or invalid `X-API-Token` when a token is configured.
- **503** — backend not wired yet (`retryable: true`).

### 3.29 `GET /matrix` drill-downs (dev.48 bounds)

`GET /matrix` returns the grid; the drill-down rows `GET /matrix/cells/{row}/{reader}`,
`GET /matrix/readers/{id}` and `GET /matrix/rows/{id}` share the same captured
current view (same `generated_at` and version triple). A cell drill's
`mapping_history` is the newest 50 stored history rows in chronological order
and `contradictions` the newest 200 status-change entries; the additive integer
fields `mapping_history_total` and `contradictions_total` (contract 4.5.0)
report the full counts, so a bounded payload never hides how much history
exists. Small histories are unchanged (`mapping_history[0]` is still the oldest
row).

Placeholder rows on `GET /devices` / `GET /devices/{id}` (known-unplaced and
not-yet-estimated) carry `updated_at` equal to the published snapshot's
`computed_at`, so the list and detail agree within one snapshot; real published
estimates keep their own `updated_at`.

## 4. Versioning

`CONTRACT_VERSION` (`4.5.0`) follows semantic versioning:

| Change | Version bump |
| --- | --- |
| Removing a field, renaming a field, changing a type, removing an endpoint | major |
| Adding an optional field or a new endpoint | minor |
| Behavioural fix with no schema change | patch |

Every response carries `X-WattMosaic-Contract-Version`. Clients should reject
responses whose **major** version differs from what they were built for, and
tolerate a higher minor/patch (extra fields are additive).

---

## 5. Operational notes

- **Bounded concurrency:** in-flight requests are limited (constructor kwarg
  `max_concurrency`, default 32). Beyond that the server answers
  `503 server_busy` with `retryable: true` rather than queueing without bound.
- **Request timeout:** constructor kwarg `request_timeout_s` (default 30 s) →
  `504 timeout`.
- **Idempotent shutdown:** `APIServer.stop()` may be called repeatedly; the
  second call is a no-op.
- **Ephemeral ports:** construct with `port=0` for tests; `server.port` is
  updated to the actually bound port after `start()`.
- **Read-only toward Home Assistant:** the HTTP API exposes no endpoint that
  can actuate a Home Assistant device. Commands control the *engine's* learning
  lifecycle only; the declarative write routes (§3.24–§3.27) record the user's
  own topology/device declarations in the engine's database.

## 6. Minimal client example

```python
import aiohttp

async def fetch_health(base_url: str, token: str) -> dict:
    headers = {"X-API-Token": token}
    async with aiohttp.ClientSession() as session:
        async with session.get(f"{base_url}/api/v1/health", headers=headers) as resp:
            if resp.status == 401:
                raise RuntimeError("engine rejected the token")
            if resp.status >= 400:
                raise RuntimeError((await resp.json())["error"])
            return await resp.json()
```
