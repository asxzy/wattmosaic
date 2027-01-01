# Interface Contracts (authoritative)

**Contract version: `4.5.0`** — mirrors `engine/wattmosaic_engine/contracts/foundation.py` (re-exported by `engine/wattmosaic_engine/contracts/__init__.py`).

The `contracts/` package is the single source of truth. JSON schemas are exported
from it to `data/schemas/` by `tools/dev/export_schemas.py`. No component may
define a competing schema. The complete, normative shapes and handoffs are in the
[specification's `interfaces.md`](specs/realtime-topology-disaggregation/interfaces.md);
algorithm semantics are in the
[technical handbook](specs/realtime-topology-disaggregation/handbook.md) (HB §n).

Contract 3.0 was the **breaking cutover**: engine and integration update
together across a major version. Legacy contract models, the `/mapping`
endpoint, v2 forms and the legacy HA confirm endpoint were removed at that
cutover. Legacy tables were archived by migration v025 and are read-only for one
release; no down-migration exists. The current contract is **4.5.0**; 4.1.0
added optional companion-quantity entity ids to endpoint config revisions
(ADR-0044), 4.2.0 added the optional `DeviceEstimate.display_name` (additive,
default `None`) carrying the human label of the estimate's physical device, and
4.3.0 added the optional `DeviceEstimate.unavailable_reason` (additive,
default `None`). dev.41 makes `GET /devices` the full known-load inventory at
the read layer by adding rows that use the existing `unavailable_reason` string
values (`unplaced_no_mapping_edge`, and the new additive value
`not_yet_estimated` for placed loads without a published estimate, with
`point_w: null` and non-negativity bounds); no schema field is added,
`/snapshot` is unchanged and the contract stays 4.3.0. Contract **4.4.0** adds
optional `generated_at` and `versions` (`VersionTriple`) to `ReaderDetail` and
`RowDetail` (both additive, default `null`) so `/matrix/readers/{id}` and
`/matrix/rows/{id}` carry the same snapshot view stamps as `/matrix`; all
existing fields are unchanged. dev.43 (no contract or schema change, already
covered by the existing optional strings/flags): `/devices` and `/devices/{id}`
placeholder rows (point `null`, bounds `0..null`, unknown/insufficient
evidence, method none) reuse the subject's newest stored record
`unavailable_reason` when it is one of the existing additive values
`off_transition_identified`, `shared_ct_mapping_unconfirmed`,
`negative_estimate`, `multi_light_scene` (otherwise `not_yet_estimated`); the
read layer sets the additive flat `is_scene_estimate: true` on every
unknown-level member record of a multi-behavioural scene result (the negative
strip row and its `shared_ct_mapping_unconfirmed` siblings), while the stored
estimate dicts stay unchanged. dev.44 (no contract or schema change):
`unavailable_reason` gains the additive value `negative_transition_published_as_unknown`
for `/devices` and `/devices/{id}` placeholder rows reusing a newest stored record
with that runtime reason, and a confirmed stored positive estimate (e.g. the
shower 21.644 W record) now surfaces as the existing numeric `DeviceEstimate`
row on `/devices`/`/devices/{id}`/`/snapshot`/matrix instead of a placeholder;
the read layer's `off_transition_identified` now requires a measured decrease of
at least 1.0 W, at least 10% of the subject's known/learned ON level when known,
and at least 3x the reader step sigma when known; two or more distinct subjects
with negative estimates on the same shared reader are treated as a shared step
(never identified OFF). The runtime `auto_placement` candidate path honours
`config.auto_placement: false`.

dev.45 (no contract or schema change): a confirmed numeric stored record now
replaces a published placeholder row on `/devices`, `/devices/{id}`,
`/snapshot.device_estimates` and assembler carry-forward even when newer
non-numeric placeholder records exist (newest confirmed numeric wins; a plain
UNKNOWN row for a stale/missing reader is never replaced; provisional or
reasoned numeric rows never surface); placeholder rows and the records read
layer use the newest stored record's concrete reason when it is newer than the
published row. Storage migration v036 adds the derived
`event_inference_record_subjects(record_id, subject_id, created_at)` join
table (backfilled, maintained on record insert, pruned with the parent record)
that `device_records_from_v3` reads via `(subject_id, created_at DESC)`.

dev.46 (no contract or schema change): `unavailable_reason` gains the additive
value `stale_reader_measurement` for a `measured`/`direct_reading` estimate whose
single source reader is currently stale or missing (`stale_sources` or a
non-live `system_quality.channels` status). Such a row is published as UNKNOWN
with `point_w: null`, non-negativity bounds, `insufficient_evidence`, method
`none`, and is not counted in `reconciliation.identified_w`; fresh measured
plugs (including 0.0 W) are unchanged, and estimated (model/delta) lights whose
reader is stale stay estimated. The read view's `reconciliation` keeps
`unknown_w` `null` when no unknown-load model exists (never a fabricated
`0.0`), counts every published non-stale ESTIMATED/MEASURED device point once,
and closes `residual_w = main_w - identified_w - group_w` when `unknown_w` is
`null` (or `residual_w = main_w - identified_w - group_w - unknown_w` when an
unknown estimate is present). `balance_error_w` stays `null` while any term is
`null`. This close runs in every case, including when the persisted snapshot
already carries every estimate (no hydration merge), while the raw per-reader
`residual_estimates` points are left untouched. `/matrix` folds the same read
view as `/snapshot` for `physical_total`, and per-reader residuals (grid, reader
detail, cell detail) use `measured - known_contrib - unknown`, reported as
`null` when negative or when the reader is stale.

dev.48 (contract **4.5.0**, additive): `CellDetail` gains optional integer `mapping_history_total` and `contradictions_total` (both default `0`), and the serialized `GET /matrix/cells/{row}/{reader}` now carries only the newest 50 `mapping_history` rows (chronological order) and the newest 200 `contradictions` entries while the additive totals report the full counts; the stored history (`MatrixStore.history` / `matrix_cell_versions`) is unchanged. Placeholder `DeviceEstimate` rows on `/devices` and `/devices/{id}` take `updated_at` from the published snapshot's `computed_at` (clock only when no snapshot timestamp exists), so list and detail agree per snapshot. An unchanged cell mapping block (status, observability, relation type, group) keeps its previous `mapping.valid_from` / `valid_until` across `MatrixUpdater.apply` and `MatrixStore.apply_cells`; a changed mapping block or new cell takes the new observation time, and `timestamps.updated_at` still moves with every write.

dev.51 (no contract version bump; additive-optional fields in **4.5.0**):
`InferenceSnapshot` gains optional `unknown_estimates: list[UnknownEstimate] | None`
(default `null`); `UnknownEstimate` gains optional `event_group_id` and
`versions` (both default `null`). `reconciliation.unknown_w` is the sum of the
newest inference result's constrained unknown-scope estimates and is `null`
when the set is empty or any estimate is unconstrained (never a fabricated
`0.0`; a known-constrained `0.0` and a tiny negative rounding sum clamped to
`0.0` remain numeric). When `unknown_w` is numeric, `snapshot.unknown_estimates`
lists the same scopes/values (float-equal sum) plus source group/versions; when
`unknown_w` is `null`, provenance is `null` and never fabricated. The balance
stays `main_w = identified_w + group_w + unknown_w + residual_w`, with the
read view closing `residual_w` against mains when all terms are present;
`reconciliation_from_estimates` follows the same empty/unconstrained/negative
rules as the assembler. One captured snapshot is used per `/devices` read so
placeholder rows on `/devices` and `/devices/{id}` share its `computed_at`
(clock fallback only when the snapshot has no usable timestamp). `/matrix` and
the reader/row drills render the captured snapshot with `generated_at =
snapshot.computed_at` when present (clock fallback otherwise), keeping the grid
and drill totals and instant stamp consistent.

dev.52 (no contract version bump):
- A numeric `unknown_w` / `unknown_estimates` entry only comes from a settled
  group (`CONFIRMED` and no `primed_only_evidence` grouping reason); an
  `UNRESOLVED` group leaves every scope `delta_w: null` and the total `null`.
- In the current view (published snapshot, no `at=`), each confirmed numeric
  estimate from a placed device/component on one non-stale source reader with
  no stored cell gets a read-time synthesized `PROVISIONAL` / `INFERRED` cell
  (visual `provisional`, active-version provenance, snapshot `computed_at`
  timestamps) shared by `/matrix` and the cell/reader/row drills. No duplicate
  `(row, reader)` cell is emitted; stored rows and history stay raw; stale
  readers, off-tree rows, historical views and missing estimates never
  synthesize.
- Quality channels report `fresh: true` only when the channel is available and
  the computed status is `good`; degraded/stale/bad channels keep their status,
  score, issues and held value with `fresh: false`.

dev.63 (no contract version bump; additive-optional fields in **4.5.0**):
`UnknownEstimate` gains optional `own_reader_delta_w` and `basis` (both default
`null`). `own_reader_delta_w` is the scope's own numeric reader delta for the
group/revision, or `null` when it has none (never a fabricated `0.0`); `basis`
is `"own_step"` when the published `delta_w` matches that own delta (within
1e-6 W), `"solver_split"` when a numeric own delta exists and `delta_w` differs
(the solver's ΔU split — the part of the reader's step not explained by
modelled loads), and `null` when there is no own delta or no published
`delta_w` (unresolved/placeholder rows). `delta_w`, `unknown_w`,
`unknown_share`, the learning gate and reconciliation are unchanged, and
`result_id` excludes the two disclosure fields so existing result ids stay
stable. `infer_group` populates the fields from the group's `reader_deltas`;
legacy persisted records without them load with both fields `null`.

## 1. Ownership map

| Module | Owner | Files |
| --- | --- | --- |
| Contracts | Orchestrator | `engine/wattmosaic_engine/contracts/` |
| Config | Orchestrator | `engine/wattmosaic_engine/config/` |
| Storage | Orchestrator | `engine/wattmosaic_engine/storage/` |
| Ingestion / sync / API / quality / diagnostics / main | Agent D | `ingestion/`, `synchronization/`, `api/`, `diagnostics/`, `main.py` |
| Detection / events / topology / inference | Agents B–E | `core/`, `topology/`, `inference/`, `events/` |
| Mapping / matrix | Agent E | `mapping/` |
| Models / learning | Agent F | `models/`, `learning/` |
| Versioning / residual | Agents A, C | `versioning/`, `residual/` |
| HA integration | Agent C | `custom_components/wattmosaic/` |
| Add-on | Agent H | `addon/`, `docker-compose.yml`, `Dockerfile*` |
| Simulator + tests | Agent I | `tools/simulator/`, `tests/` |
| Docs | Agent J | `README.md`, `docs/*.md` (except contracts/architecture) |

## 2. Engine ↔ Home Assistant

### 2.1 Ingestion (engine → HA, read-only)

- WebSocket `ws(s)://<ha>/api/websocket`, `auth` with a long-lived token.
- Commands used: `get_states`, `config/*_registry/list`, `subscribe_events`
  (`state_changed`), non-destructive reads only.
- **No service calls.** The engine has no code path that can actuate a device.
- Reconnect: exponential backoff 1 s → 60 s, jittered, unlimited retries.
- Each observation carries `observed_at`, `received_at` and the endpoint
  calibration revision used to interpret it. Non-finite/out-of-range readings are
  quarantined and counted, never passed to reader state.

### 2.2 Integration → engine (HTTP, `X-API-Token` when configured)

Base path `/api/v1`. Every response carries `X-WattMosaic-Contract-Version: 4.5.0`.
Error shape: `ErrorResponse` with HTTP 4xx/5xx.

| Method | Path | Purpose |
| --- | --- | --- |
| GET | `/health`, `/status` | health + engine/DB/learning summary |
| GET | `/snapshot` | `InferenceSnapshot` — latest persisted estimates + groups + residual |
| GET | `/devices`, `/devices/{id}` | `DeviceEstimate[]` / one `DeviceEstimate` (with optional `display_name`); every `/devices` row, including known-unplaced and not-yet-estimated read-layer rows, resolves with `200` |
| GET | `/devices/{id}/records` | the device's v3 interpretation chain from `event_inference_records`, oldest first (newest `limit`, default 200, max 5000) |
| GET | `/groups`, `/groups/{id}` | `DeviceGroupEstimate` |
| GET | `/events`, `/events/{group_id}` | event groups + record revisions |
| GET | `/endpoints`, `POST /endpoints/{id}/scope` | endpoints; confirm/reject single-subject scope |
| GET | `/topology/endpoints`, `/topology/v3`, `/topology/tree`, `/topology/versions` | endpoints, active topology, primary tree, history |
| POST | `/topology/edges`, `.../{id}/pin`, `.../{id}/reject`, `/topology/circuits/{reader_id}/parent` | typed edges, per-edge user authority, drag-to-reparent |
| PUT | `/topology/endpoints/{id}/config` | append-only endpoint configuration revision |
| POST | `/discover/placements` | preview/apply discovery of devices and placements |
| GET | `/configuration-events` | typed configuration-change events |
| GET | `/matrix`, `/matrix/cells/{row}/{reader}`, `/matrix/readers/{id}`, `/matrix/rows/{id}` | mapping matrix + drill-down |
| GET | `/mapping` | read-only active mapping summary: active version, edge counts by lifecycle/observability, recent versions |
| GET | `/residuals`, `/unknown-profiles` | per-reader residual points, unknown-load profiles |
| GET | `/models/{subject_id}` | model versions + model events |
| GET | `/provenance/{kind}/{id}` | resolved evidence (HB §18) |
| GET | `/events`, `/runtime-metrics`, `/metrics` | event groups, loop metrics, Prometheus text |

**Removed at contract 3.0:** the legacy `/mapping` bulk projection (the path
now serves only the small read-only summary above), `PUT /topology`,
`POST /topology/confirm`, `/topology/nesting`, `/confidence_tiers`,
`/relations`. Clients must use the matrix and the v3 topology/endpoint routes
above.

### 2.3 Integration behaviour

- Polls `/snapshot` on `scan_interval` (default 30 s); never computes inference.
- Publishes a device power sensor from `DeviceEstimate.point_w`, applying the
  single HA publication rule: the point is published only for `MEASURED`, or
  `ESTIMATED` + `IDENTIFIABLE`; every other combination publishes `None`
  (`unknown`). `ALLOCATED` shares and non-identifiable members are never
  published as device watts.
- Attributes carry `status`, `identifiability`, `lower_w`, `upper_w`,
  `bounds_basis`, `group_id`, the version triple and `provisional`.
- One group power sensor per stable `DeviceGroupEstimate.group_id`, on a
  synthetic "WattMosaic group" device (DEC-25). Existing entity unique ids are
  unchanged; past 0 W history becomes gaps going forward, not rewritten.
- Marks entities `unavailable` when the engine is unreachable beyond
  `unavailable_after` or the result is older than `stale_after`.

## 3. Engine internal module interfaces

These are the Python call boundaries; they are stable and type-annotated. Full
type signatures and fakes are in the spec's
[`interfaces.md`](specs/realtime-topology-disaggregation/interfaces.md) §3–§8 and
`engine/wattmosaic_engine/runtime/`.

### 3.1 Ingestion (`ingestion/`)

Normalizes HA states and events into `ReaderMeasurement` and `HAEvent`, applying
endpoint revisions exactly once. Events of unlinked entities go to a bounded ring
for grouping and candidate generation; every emitted HA event is persisted eagerly
(DEC-17 as amended by ADR-0047).

### 3.2 Synchronization (`synchronization/`)

`ReaderStateStore` keeps one bounded ring per endpoint with zero-order hold;
noise σ_r and baseline b_r are maintained per reader and persisted so a restart
has no hidden state. A reader transitions held → stale → missing; missing yields
`None`, never 0.

### 3.3 Topology (`topology/`)

A typed graph built from mapping edges filtered by lifecycle. `LifecycleStatus`
places edges at CANDIDATE / PROVISIONAL / CONFIRMED / REJECTED; one event never
promotes an edge past CANDIDATE. The observation operator
`H(T, M, t)` applies time-scoped factors. PROVISIONAL edges are soft.

### 3.4 Inference (`inference/`)

Candidate generation, temporal/response matching (evidence A–H), a joint robust
signed solver with unknown-load columns, identifiability, and estimate assembly.
Output: `DeviceEstimate` (status + identifiability + justified `Bounds` +
`ConfidenceVectorV3` + evidence refs + version triple), `DeviceGroupEstimate`,
and reader residuals. A non-identifiable member has `point_w = None`.

### 3.5 Mapping (`mapping/`)

`MappingCell` v3 with column/row trees, drill-down payloads and an event-driven
updater/deterministic reconciler. The ETag of `/matrix` is the
`mapping_version_id`; topology, mapping and model versions are independent.

### 3.6 Models and learning (`models/`, `learning/`)

A discriminated spec union (`FIXED`, `ADJUSTABLE`, `DYNAMIC`, `RESPONSE_KERNEL`,
`COMPONENT_SUM`) with append-only versions and observable predictions. Learning
observations are delta-basis; an `ABSOLUTE_ANCHOR` basis is used only for a
confirmed single-subject endpoint. Legacy whole-circuit models are flagged
`LEGACY_ABSOLUTE`, read-only, and retrained from delta evidence (DEC-31).

## 4. Error and null semantics

- Never raise from one device's inference into the loop; isolate per device.
- Every estimate's point value is `float | None`. Missing is `None`, never 0
  (HB §18); a null-policy reflective test enforces this across all contracts.
- Bounds are justified (`BoundsBasis`); model priors are never bounds.
- Confidence components are engineering scores in `[0, 1]` or `None`, explicitly
  **not** probabilities; there is no blended scalar.

## 5. Change protocol

1. Bump `CONTRACT_VERSION` in `contracts/foundation.py` and the integration's
   mirror `custom_components/wattmosaic/const.py` together (Z1).
2. Regenerate `data/schemas/`.
3. Update `docs/interface_contracts.md` and the spec it mirrors.
4. Run the contract tests and `tools/dev/check_release.py`.
5. Run `tools/dev/verify.py` (orchestrator-owned) — it gates spec status, schema
   sync and the Z1 no-legacy-symbol check.

Steps 1–3 are the contract change; steps 4–5 prove that both halves of the
system and the specification stay in lockstep.
