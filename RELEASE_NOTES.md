# Release Notes

## Unreleased — dev.73: matrix cell drill footer reports the published contradiction total and names mapping-history transitions

### Panel

- **Cell drill reason footer counts the published total (Round 25 Dev obs 2, Ben obs, Amara observation; item 480).** `addon/ui/matrix-drill.js` gains `_contradictionTotal(published, detail)`: `_reasonList()` now reads `detail.contradictions_total` when it is a finite non-negative integer and falls back to the published list length for legacy payloads (absent, null, negative, float, string, `NaN`, `Infinity` all fall back). The shown slice (`REASON_LIMIT = 5`) and the hidden count are unchanged. The footer now names the entries plainly: a positive total reads `N mapping-history transition(s)` (singular for 1), `0` keeps `0 contradictions`. On the dev.73 payload the Upstairs Hallway Strip × `lights_ct2` cell drill footer reads `… and 199 more (4 uncertainty reasons and 377 mapping-history transitions published in total).` instead of `200`; the other five truncated payload cells (`200/1166`, `200/206`, `200/206`, `200/995`, `200/1226`) report their true totals too (on the dev.72 payload the same six cells read `200/377`, `200/206`, `200/206`, `200/922`, `200/1155`, `200/1111` — the fix is payload-driven, never hard-coded). No engine change, no contract change (4.5.0).

### Tests

- New failing-first file: `tests/unit/test_panel_dev73_drill_counts.py` (20 tests, 1 skipped on clean checkouts when the gitignored dev.72 raw fixture is absent, 1 amended existing string pin in `tests/unit/test_panel_dev38_records.py` line 346 from `2493 contradictions` to `2493 mapping-history transitions`, same count). No other pin amended.

## Unreleased — dev.72: carried CT classification only from load-circuit readers; placed implausible rows/cells never claim "not placed"; not-fresh stored estimates caveated on every panel surface

### Engine

- **Carried/source-reader CT classification only from load circuits (Round 24 Amara N1, Ben F1, Chloe N1, Dev obs 1, item 478).** `electrical/ct_class.py:source_reader_contradiction_map` gains the optional keyword `reader_scopes` and a pure predicate `reader_scope_can_classify` (`NON_LOAD_READER_SCOPES = {"panel_feed", "single_subject"}`). `core/ct_guard.py:implausible_ct_map` passes each endpoint's `scope` alongside its label. A cited reader whose endpoint scope is explicitly `panel_feed` or `single_subject` no longer classifies a light subject as `implausible_ct_mapping`; `circuit`, `unknown` and absent/legacy scope metadata keep the dev.64 behaviour, and the in-force edge path (`contradiction_map`) is unchanged. The Upstairs Hallway Strip's stored scene placeholder (`unavailable_reason: "multi_light_scene"`, `source_reader_ids` citing the main-panel feed `refoss_main_panel_l2` plus the circuit `refoss_main_panel_lights_ct2`) now keeps its stored reason on `/devices`, `/snapshot` and device detail, and its grid cells are neutralised in the current view to `unknown`/`unknown` with no invented watts and no implausible uncertainty text (the dev.65 concrete-scene demotion of the stored scene row; the stored `matrix_cells` rows and cell-version history are untouched and keep the raw `confirmed`/`direct` mapping). No stored-history mutation, no contract change (4.5.0).

### Panel

- **Placed implausible rows/cells never say "not placed" and never name a panel feed as the load circuit (item 478).** Device detail (`view-devices.js`) renders the `Also not placed on the active topology yet` hint only for an off-tree implausible row; cards already gated on off-tree. `matrix-drill.js:_offTreeCaveat` takes an optional `endpoints` argument and drops the `Not in the active topology` prefix and not-placed suffix for a placed implausible row while keeping the non-lighting-circuit caveat; `view-matrix.js` tolerantly fetches `/endpoints` and threads it into cell/row drill contexts. `labels.js` gains `readerScopeMap`/`readerScopeAllowed`/`evidenceReaderLabel`; `_rowEvidenceReaderLabel`, `_cardReaderLabel`, `_offTreeEntry`, device-detail `reader_label` and the `matrix-drill.js` label loop skip `panel_feed`/`single_subject` endpoints, prefer a circuit-scope non-lighting label, and fall back to the generic sentence (never a raw id, never a feed label). Unplaced shower copy unchanged.
- **Not-fresh stored estimates carry a visible caveat wherever shown as current (Round 24 Chloe N3, Amara C5, item 479).** `labels.js` gains `isStaleStoredEstimate` (numeric non-zero power with finite `confidence.freshness < 0.5`), `storedEstimateCaveat` (`Stored estimate — freshness 0% (not a live reading).`), `storedEstimateCellTooltip` and `storedEstimateListCaveat`. Wired into: Devices cards (`view-devices.js`), Matrix compact cell marker + tooltip (`matrix-cell.js`) and row drill (`matrix-drill.js`), Overview top-consumer mini rows, Matrix summary and Reconciliation `Identified` caveat lines and the first-run `Accounted for says …` sentence (`view-overview.js`). Values, counts, `identified_w` and reconciliation are unchanged; fresh measured/direct readings are never caveated; device page and cell drill keep their existing wording.

### Tests

- New failing-first files: `tests/unit/test_dev72_ct_class_scope.py` (11), `tests/unit/test_panel_dev72_implausible.py` (10), `tests/unit/test_panel_dev72_freshness.py` (12). No existing pins were amended.

## Unreleased — dev.71: legacy topology versions say they are live (tree + Topology page); device detail and records honour `?snapshot_id=` so a captured device stays on its snapshot instant

### Engine

- **A legacy/unpinned topology version is labelled live on every topology surface (Round 23 Amara O6, Ben F1, Chloe N1, Dev obs 1, item 469).** `SnapshotMixin.panel_tree` (`/topology/tree`) now sets `live_diagnostics: true` when the active topology version has no pinned snapshot (legacy metadata) and `false` when pinned; `/topology/versions` rows carry the same flag; `/topology/v3` keeps its existing field. The panel Topology view (`addon/ui/view-topology.js`) shows a plain-English "Live diagnostics" notice — placements and edge evidence are recomputed from current evidence and not pinned to this version — only when the flag is true (absent/false renders nothing). No schema/contract change (4.5.0); live `topo-1891` stays unpinned until a new version is created.
- **Device detail and records can be pinned to a snapshot instant (Round 23 Amara O7, Chloe N2, Dev obs 2, item 470).** `GET /devices/{id}?snapshot_id=<snap>` resolves the device row from the persisted snapshot through the same decode path as matrix drills (stale-reader neutralisation and freshness decay at `computed_at`, `updated_at` clamped to the pin; newer live stored records never contribute), and `GET /devices/{id}/records?snapshot_id=<snap>` clamps the chain to rows at/before the pinned instant. Without `snapshot_id` both behave as before; an unknown pin falls back to the live read (matrix-drill convention). The panel pins its device records fetch to the snapshot the device page is showing. Stored rows are never mutated; contract 4.5.0.

### Panel

- **Topology page shows the live-diagnostics note for legacy versions (item 469).** `topologyLiveDiagnostics`/`topologyLiveDiagnosticsNote` in `view-topology.js`, rendered as an info notice only when `live_diagnostics === true`; pinned or older payloads render nothing.

### Tests

- New failing-first files: `tests/unit/test_dev71_topology_live_label.py` (3), `tests/unit/test_panel_dev71.py` (4), `tests/unit/test_dev71_device_detail_freeze.py` (9), `tests/unit/test_panel_dev71_device_detail.py` (2). No existing pins were amended.

## Unreleased — dev.70: stale-reader demotion wins over the older-version cell branch (dev.69 item 463 follow-up)

### Engine

- **A stale-reader cell that is also an older-version cell is demoted, not merely neutralised (item 463 follow-up, found on live dev.69 verify).** The four stale plugs' stored cells carry `topo-1883` provenance while the active topology is `topo-1891`, so `MatrixService._neutralise_current_cells` hit the `older` branch first and kept `mapping_status confirmed` / `observability direct` / `relation_type direct_endpoint` beside an em-dash estimate. The stale-reader check now runs before the older-version branch and renders the cell demoted (mapping/observability/relation_type/mapping_confidence/visual unknown/null); older-version cells from a fresh reader keep their existing dev.36 neutralisation.

### Tests

- `tests/unit/test_dev69_stale_mapping_reason.py` gains a failing-first regression pin for the older-version stale-reader cell in the grid and pinned cell drill (79 targeted tests passed, ruff clean).

## Unreleased — dev.69: pinned `?snapshot_id=` drills freeze to the snapshot instant; topology placements/edges pinned per version; stale-reader cells neutralised and always carry `stale_reader_measurement`; Quality page shows a measured 0.0 W as 0.00 W

### Engine

- **A pinned drill never shows a newer row than the snapshot it replays (Round 22 Ben F1 MINOR, Chloe NIT, Dev obs 3, item 459).** `MatrixService` (`engine/wattmosaic_engine/mapping/service.py`) resolves the current grid, `cell_detail`, `row_detail` and `reader_detail` at the pinned `snapshot.computed_at` instant when a snapshot is pinned: a stored row newer than the pin is replaced by the newest `mapping_history` row at or before the pin (or its stamps are clamped to the pin), a bounded `detail_window` whose newest row postdates the pin falls back to the full history clamped to the pin, and empty-detail stamps use the pin. Unpinned/current-view reads are unchanged, stored rows are never mutated. (Device-detail `/devices/{id}` `updated_at` is outside the matrix service and stays as-is.)
- **Topology placements, edge facts and pair diagnostics are pinned per stored topology version (Round 22 Amara O6, Chloe, Dev obs 1, item 460).** New `versioning/topology_pin.py` stores a snapshot of the version's edges, placements, leg index, health book and pair evidence in the existing `topology_versions_v3.metadata_json` when the version is proposed (rollback inherits it; no schema migration, no contract change). `/topology/v3`, `/topology/tree`, `/health`, roots, matrix graph and snapshot display tree serve the pinned facts first; legacy unpinned versions (including live `topo-1891`) keep live diagnostics and are labelled `live_diagnostics: true` on `/topology/v3`. User placement overrides, disabled sensors, out-of-version suggestions and SAME_CONDUCTOR live fits stay live by design.
- **A stale-reader cell no longer shows Confirmed/Direct mapping beside an em-dash (Round 22 Amara O1, Chloe, item 463).** `MatrixService._neutralise_current_cells` neutralises stale-reader current-view cells like demoted cells (`mapping_status`/`observability`/`relation_type`/`mapping_confidence`/`visual` unknown, power unknown) in the grid and pinned current-view drills; `mapping_history`, `at=` and stored rows stay raw, and older-version cells keep their existing neutralisation.
- **Every stale point-less UNKNOWN row says why: `stale_reader_measurement` (item 463).** `core/snapshot.py` `_neutralise_stale_read_row` adds `stale_reader_measurement` to non-measured UNKNOWN rows whose source reader is stale when the reason was absent or a weak generic blocker, on `/snapshot`, `/devices` and `/devices/{id}`; stronger stored reasons (`negative_estimate`, `multi_light_scene`, `implausible_ct_mapping`, `shared_ct_mapping_unconfirmed`, …) are preserved.

### Panel

- **Quality page renders a measured 0.0 W as `0.00 W` instead of `<0.01 W` (Round 22 Chloe NIT, item 461).** `addon/ui/view-quality.js` `_qualityWatts`: null/undefined/empty/non-finite stay `—`, an exact zero (including `-0`) renders `watts(0, 2)` = `0.00 W`, and only a strictly positive sub-resolution value keeps the `<threshold W` text.

### Tests

- New failing-first files: `tests/unit/test_dev69_pinned_drill_freeze.py` (5 tests, 4 failed pre-fix), `tests/unit/test_dev69_stale_mapping_reason.py` (4 tests, 3 failed pre-fix), `tests/unit/test_dev69_topology_placement_pin.py` (5 tests, 4 failed pre-fix; reproduces the dev.67 warm high-band vs dev.68 cold low-band drift and conflicted-edge removal), `tests/unit/test_panel_dev69.py`. Amended pins with rationale: `test_panel_quality13` (zero now expects `0.00 W`, tiny positive still `<0.01 W`), `test_panel_dev15_fixes` (threshold inputs changed to positive `0.0001`), and the two topology health/edge-strength integration fixtures clearing `metadata_json` after injecting a raw legacy blob.

## Unreleased — dev.68: one reading instant for the measured plug (snapshot == point == cell == column == drills, snapshot_id parity, non-negative residuals); placed concrete-blocked closet demoted and surfaced on /snapshot; cold /snapshot estimate scan bounded to 3 ms

### Engine

- **A directly measured plug publishes one truth across snapshot, matrix, cells, columns and drills (Round 21 Amara F1, Ben F1, Chloe F1, Dev F1, live E1, item 446).** `RuntimeMixin` adds a short bounded steady wake (`_steady_wake_debounce_s = 1.0`, `_steady_wake`, tracked on `_ever_exclusive_readers`) so an exclusive measured reader whose held level changed republishes in ~1 s instead of waiting `steady_heartbeat_s` (60 s); the heartbeat cadence, `heartbeats` counter and the 3σ gate for non-exclusive circuit CTs are unchanged. Event-driven publishes now use `_canonical_held` (the published `_last_direct_w` for exclusive readers, `None`/missing after a retraction) so a fresh reading is never overlaid onto older cells or residuals. Exclusive-reader residual series points clamp negative residual to `0.0` (stored history is never mutated; `ReaderResidualEngine` stays signed). `mapping/projection.py` replaces the dev.67 measured-only proportional cap with point-level single truth (cells render the snapshot's own confirmed point, the column renders the reader's reading; never `known > measured`), and `_estimate_bounds` repairs a stale interval that does not bracket the estimate so a single-instant `/snapshot` + `/matrix` read cannot fail `MappingCell` validation.
- **A placed load whose newest stored record is a concrete blocker shows an honest UNKNOWN cell and a `/snapshot` row (Round 21 Amara F2, Ben F2, Chloe F2, Dev F2, item 449).** `MappingApiMixin._matrix_demoted_subjects` now also demotes placed subjects absent from `/snapshot` when the newest stored record is a concrete blocker (`_concrete_record_reason`), covering the live Master Bedroom Closet (`multi_light_scene`). `snapshot_v3` calls `_with_placed_concrete_placeholders` so the read view surfaces the placed concrete-blocker row matching `/devices` (persisted snapshot untouched; historical `at=` views and stored rows stay raw). Three dev.43/45/62 pins amended with rationale: the `/snapshot` read view now includes placed concrete-blocker rows.
- **Cold `/snapshot` estimate scan is bounded by the subject index (item 448).** `evidence.subject_entries_newest_first` orders the v036 subject join on `s.created_at` (index `idx_event_record_subjects_subject`) instead of sorting the full record chain by `r.created_at`, streams rows instead of `fetchall` up to 2000, and stops scanning older rows once the newest record is already a concrete blocker or confirmed numeric. Byte-identical `/snapshot` and `/devices` JSON; fixture cold `snapshot_v3` 429.23 ms → 2.87 ms, cold `_estimate_read_state` 445.30 ms → 1.31 ms. One perf pin amended (`test_readpath_perf_dev46.py`: the dock newest record is a concrete blocker).

### Tests

- New failing-first files: `tests/unit/test_dev68_plug_live_consistency.py` (17 tests), `tests/unit/test_dev68_closet_demoted_and_snapshot_row.py`, `tests/unit/test_dev68_snapshot_latency.py`. Amended pins with rationale in SUMMARYs: `test_devices_concrete_reason_dev43.py`, `test_devices_scene_placeholder_dev62.py`, `test_estimate_visibility_dev45.py`, `test_readpath_perf_dev46.py`, `test_matrix_reader_detail_contributions_dev55.py` (fixture reading aligned with its stored cell; the pin's `updated_at` stamp intent is unchanged).

## Unreleased — dev.67: measured plug never contradicts itself; demoted cells mapping unknown; topology evidence stops churning; Matrix drill survives Refresh; zero-cell caveat; shower hero names bar fridge 1

### Engine

- **A directly measured reader never contradicts itself (Round 20 Dev F1, Amara M1, Chloe F1, Ben F1, item 442).** `RuntimeMixin._steady_solve` no longer applies the 3σ baseline gate to an exclusive measured reader: every changed level (>1e-6) republishes, an unchanged level is still deduplicated, non-exclusive readers keep 3σ and retraction stays unknown/null. `totals_from_snapshot` bounds a measured-only reader's known total by its live reading (scaling the measured contribution entries) so `known_contrib_w > measured_w`, a negative residual or the "exceeds the measured reading" note can never appear; mixed/estimated readers keep the honest null residual. `MatrixService.reader_detail` carries the capped contributions so the grid and reader drill agree.
- **Demoted current-view cells stop saying Mapping status Confirmed (Round 20 Dev F2, Amara m2, Ben F2, item 442).** `_demoted_cell` now neutralises the mapping block too (`mapping_status`/`observability` unknown, `relation_type`/`mapping_confidence` none, `visual` unknown) beside the withheld power; row/cell `mapping_history`, the `at=` historical view, the measured plug cell and non-demoted provisional cells stay as stored.
- **Topology evidence stops churning without a configuration change (item 224).** Decaying evidence weights are used whenever the window has weight (a legitimate 0.0 side no longer re-injects lifetime counts); detector verdicts are de-duplicated and stamped on analysis time; established STRUCTURAL same-conductor / CONTAINS parents hold with `KEEP_CONFLICT_RATIO_ESTABLISHED = 0.30` hysteresis; a broken-health incumbent is excluded from the retained count; no-incumbent ties break deterministically on `(level, edge_id)`.

### Panel

- **Matrix row, reader and cell drills survive Refresh (Round 20 Chloe F2, Ben F5, item 443).** `renderMatrix` re-derives the pending drill from the hash route when the one-shot request is spent, so Refresh and the Diagnostic / Raw IDs toggles keep the drawer and its pinned detail; Close and Escape still clear the hash to `#/matrix` so a Refresh after closing stays closed.
- **Unplaced zero-cell row drills keep the off-tree caveat (Round 20 Amara m3, Ben F3, Dev obs, item 443).** `matrixRowDrill` appends `_offTreeCaveat` before "No cells published for this row." for an unplaced/off-tree device row; placed zero-cell rows, reader_residual and summary rows are unchanged.
- **The shower hero line names bar fridge 1 (Round 20 Dev F3, Amara m4, Chloe F3, Ben F4, item 443).** `implausibleResult.unavailable_detail` is rebuilt after `model.reader_label` is final; the unlabelled fallback is unchanged and raw ids are never used as the label.
- **Reader-residual row-drill titles use the declared reader label (Round 19 F6 carry, item 443).** A `reader_residual` row title reads `<declared reader label> residual` with the raw id kept as the quiet secondary line (visible only with Raw IDs on).

### Tests

- New failing-first files: `tests/unit/test_topo_churn_residual_dev67.py` (11 tests), `tests/unit/test_dev67_plug_arithmetic_and_demoted_mapping.py` (12 tests), `tests/unit/test_panel_dev67.py` (12 tests). Three pins amended with rationale: measured-only plug known 0.1→0.0 and residual none→0.0 in `test_engine_grid_drill_dev58.py` / `test_engine_grid_drill_replay_point_bounds_dev59.py`, and the dev.37 race pin no longer expects a single prelude publish.


## Unreleased — dev.66: pinned matrix drills apply the read layer; /snapshot names + stairs reason; row-drill caveat, strip note, scene parity, shower hero, vanity model line

### Engine

- **Pinned-snapshot matrix drills (`?snapshot_id=`) now apply the same read layer as `/snapshot` and the grid (Round 19 Amara F1, Ben F1, Chloe F1/F3/F3b, Dev F1, item 428).** `MatrixMixin._matrix_view_entry` runs the `snapshot_v3` read-layer chain on a copy of the captured snapshot (numeric row older than the subject's newest concrete record demoted; placeholder reasons normalised; stale readers neutralised; implausible CT withheld; freshness decayed; unknown confidence cleared) before deriving the demoted subjects passed to the frozen `MatrixService`. Reader drills on the dev.65 payload (`ct1`, `ct3`, `ct2`, `humidifier`) now report `known_contrib_w: null`, empty contributions and `residual_w == measured_w` under the grid `snapshot_id`; the 6 demoted cell details (toilet 9.743, master bedroom 78.731, vanity 80.932, theater 9.8995, upper office 39.035, strip 0.0) are unknown/null with no confidence; the measured plug stays measured. Historical `?at=` views stay raw, the persisted snapshot row and stored cells are never mutated, and a test double without the helpers (or a failing evidence repository) degrades to the raw replay. Contract stays 4.5.0.
- **Row-drill mapping history no longer advertises demoted or off-tree watts (item 428).** `MatrixService.row_detail` publishes `estimated_power_w: null` in `mapping_history` for a demoted subject or an off-tree row (upper laundry 226.979 / 0.0 and strip 0.0 on the live payload), keeping `mapping_status` and `updated_at`; measured plug history and `cell_detail.mapping_history` stay raw.
- **`/snapshot` read view agrees with `/devices` on reasons and display names (Round 19 Dev F1, Amara, Ben F6, item 428).** `snapshot_v3` normalises placeholder reasons like `/devices` (stairs scene + shared reads `multi_light_scene`; scene `negative_estimate` stays; plain shared stays) and applies `_with_display_names` to the final read view, so all 22 live `/snapshot` rows carry the same `display_name` as `/devices`; an absent entity table degrades to no names and an unchanged read view still returns the persisted object.

### Panel

- **Matrix row drills stop claiming every load is not in the active topology; the shower row drill names bar fridge 1 (Round 19 Amara F2, Ben F2, Chloe F6, Dev F5, item 429).** `matrix-drill.js` emits the off-tree caveat only for a neutralised cell, an explicitly unplaced row, or an `implausible_ct_mapping` row (the labelled `Mapped to bar fridge 1 — a declared non-lighting circuit; … Also not placed on the active topology yet` caveat), never on placed rows; `view-matrix.js` passes `devices` through all four row-drill paths (drawer refresh, row click, deep link, bulk Row detail) so the shower row drill resolves its evidence label.
- **The strip no longer shows a false implausible-CT note (Round 19 Amara F3, Ben F3, Chloe F5, Dev F2, item 429).** Card and page `.implausible-ct-note` are gated strictly on the engine's `unavailable_reason === 'implausible_ct_mapping'`; the reader-label fallback heuristic is removed, so the placed `Upstairs Hallway Strip Lights` (`multi_light_scene` on `Refoss main panel L2`) shows no non-lighting note and only the shower carries one.
- **Theater and vanity cards use the scene wording shown on their pages (Round 19 Amara, Ben F4, Chloe F2, Dev F4, item 429).** `renderDevices` also fetches `/devices/{id}/records` for placed `negative_estimate` rows and sets the scene flag when the newest record is a scene, so the card reason and next step match the page scene wording; non-scene negative rows keep the negative wording.
- **Shower hero no longer doubles "declared as a declared" (Round 19 Amara, Ben F5, Chloe F4, Dev F3, item 429).** `_v3UnavailableText` for `implausible_ct_mapping` uses the declared label when present (`…on a circuit declared as bar fridge 1; …`) and the clean fallback `…on a circuit declared as non-lighting; …` otherwise; no raw ids.
- **No-estimate rows no longer print a stale estimate model (Round 19 Amara S10, Dev F6, item 429).** `deviceSourceCard` prints the `Estimate from model …` provenance row only when the row carries a numeric estimate; the live vanity placeholder no longer shows `Estimate from model v7 (active model v10)` while Point is `—`, and the numeric vanity case is unchanged.
- **Optional clarity items (item 429):** Help glossary entry for `implausible_ct_mapping` (`view-help.js`), and `/topology` opens the Unplaced devices group by default so the 16 unplaced device names are visible without expanding. The optional shower cell-drill headline/CTA change was skipped and remains an open Round 19 finding (F8).

### Tests

- New failing-first files: `tests/unit/test_dev66_pinned_drills_and_snapshot_read_view.py` (10 tests: pinned S1 drills demote 7 stale rows, measured plug stays, `at=` raw, generic newer record no demotion, missing helper/failing repo fallback, S1/S2 isolation, row-detail history neutralised for demoted/off-tree only, `/snapshot` reason + display name parity, reconciliation closes with the remaining plug) and `tests/unit/test_panel_dev66.py` (row drills placed/unplaced/shower + view paths, strip note, theater/vanity scene parity, shower hero clean fallback, vanity model line). Amended pins with rationale: `test_panel_dev63_implausible_ct.py::test_devices_list_card_fallback_note_for_light_on_non_lighting_reader` (old reader-label fallback removed), `test_engine_stale_freshness_dev54.py` and `test_identified_balance_dev46.py` (identity fixtures carry the read-view display name), `test_device_estimate_display_name.py` and `test_engine_unknown_state_honesty_dev58.py` (read-view display name and newest-record reason parity). Contract stays 4.5.0; schema export unchanged.

## Unreleased — dev.65: newest stored interpretation record is the truth; shower panel shows implausible CT + bar fridge 1; stairs scene parity; confirmed-only numeric record wording; solver-split precision

### Engine

- **The newest stored interpretation record is the read-layer truth (Round 18 Ben F3 MAJOR/F4, item 420).** A confirmed numeric stored record no longer replaces or outranks a newer concrete placeholder (`CONCRETE_RECORD_REASONS` or `is_scene_estimate: true`; scene + `shared_ct_mapping_unconfirmed` normalises to `multi_light_scene`) on `/snapshot`, `/devices`, `/devices/{id}`, `/matrix` current view and `SnapshotAssembler.on_result` carry-forward. The live dev.64 payload published 8 stale numeric rows from older records (theater, vanity, toilet, master_bedroom_main, humidifier, air_handler, upper_office, strip; 9 numeric rows summing 472.253 W) while each subject's newest record was a 2027-01-01 placeholder. A published snapshot numeric row is now demoted in the read view when that subject's newest stored record is a newer concrete placeholder: honest unknown placeholder (`point_w: null`, `bounds [0, null]`, `insufficient_evidence`, method `none`, empty confidence/sources, reason from the newest record, newer `updated_at`), never mutating stored rows; `/matrix` current view neutralises the demoted subject's stored numeric cell and excludes its watts from reader/grid totals; historical `?at=` views stay raw; `/snapshot` reconciliation excludes demoted watts and stays closed. Generic newer rows (`not_yet_estimated`, plain UNKNOWN, stale reader) still allow the older confirmed numeric to surface (AT-17); absent records keep the published numeric; the measured 0.1 W plug stays numeric.
- **The unplaced shower keeps its implausible CT reason in `/topology/tree` and helpers (Round 18 Dev F1, item 420).** `_unplaced_devices` / `_known_unplaced_estimates` / `panel_tree` previously stamped the generic `unplaced_no_mapping_edge` on all 16 unplaced devices; the shower now carries `implausible_ct_mapping` (other 15 unchanged, `stats.unplaced_devices` 16, `/devices` reason counts unchanged).
- **Scene + shared mapping normalises to `multi_light_scene` (Round 18 Amara F2, Dev F2, item 420).** Stairs (`rec-32ec5454977e` rev 7, `is_scene_estimate: true` + `shared_ct_mapping_unconfirmed`) now reads `multi_light_scene` on `/devices` and `/devices/{id}`; a `negative_estimate` scene keeps its reason; a non-scene shared row keeps `shared_ct_mapping_unconfirmed`.

### Panel

- **Implausible CT outranks off-tree masking on the live shower card, page and cell drill (Round 18 Amara F1, Ben item 1, Dev F1, item 421).** Live `/topology/tree` lists the shower under `group:Unplaced devices:1`, so `labels.js` marked it `off_tree` and the card/page took off-tree branches first: generic `Not placed…` copy, no implausible note, false `No matrix cell observes this device yet.` / `No mapping cells published.`, `Shared CT mapping unconfirmed` as the explanation, and reader label `Refoss sub panel L2`. Now the implausible reason, Topology next step and one plain note are shown on card, page and cell-drill caveat, naming the contradicting reader from the row `evidence_refs` observation (`refoss_sub_panel_bar_fridge_1` → `bar fridge 1`), with hero/card `Power —`, a separate "also not placed" hint, mapping facts kept, and the false shared/no-cell copy removed.
- **Card and page agree on scene steps (Round 18, item 421).** The card derives a scene step from the row's `multi_light_scene` reason or from the newest record's scene flag when records are present, matching the page (stairs).
- **Confirmed numeric record wording is confirmed-only and matches the displayed point (Round 18 Ben F3/F3b, item 421).** `numericRec` accepts only `record_status: confirmed` (unresolved/provisional rejected; `_recordIsNumericPlaceholder` treats unresolved as placeholder) and picks the confirmed record matching the displayed point/stamp (vanity now cites `rec-91ab1b3d89be` 05:17:20Z 80.932 W, never unresolved `rec-bca4…` 2.879 W); `numeric_model_version_id` falls back to the detail model id so model lines agree (`Estimate from model v7 (active model v10)`), and no confirmed-record claim is made without a matching confirmed record.
- **Wording fixes (Round 18 Amara):** implausible-CT fallback no longer doubles "declared"; raw reader/endpoint ids (`refoss_*`, snake ids) are rejected as declared labels and fall back to the plain phrase.
- **Debug solver-split values stay distinct when rounded (Round 18 Amara):** `view-debug.js` `_wattsDistinct` prints extra decimals until the reader measured step and solver unknown delta differ (`1,629.6 W` / `1,630.2 W`), in visible text and `title`; distinct-rounded values keep the original wording.

### Tests

- New failing-first files: `tests/unit/test_newest_record_truth_dev65.py` (19 tests; 11 failed / 8 passed pre-fix: live shapes, newer-vs-older snapshot demotion, generic newer rows, measured plug, assembler carry-forward, `_override_placeholder` pure unit, shower unplaced reason, scene normalisation, `/matrix` current vs historical `?at=`, edges) and `tests/unit/test_panel_dev65.py` (10 tests; 7 failed pre-fix: live shower card/page/cell, wording and raw-id rejection, stairs parity, numericRec/model id, solver-split precision). Amended pins with rationale: `test_estimate_visibility_dev45.py`, `test_devices_scene_placeholder_dev62.py`, `test_devices_concrete_reason_dev43.py`, `test_engine_unknown_state_honesty_dev58.py`, `test_readpath_perf_dev46.py`, `test_panel_dev63_implausible_ct.py` (fallback strings de-doubled). `test_implausible_ct_dev63.py` and `test_implausible_carried_dev64.py` unchanged and green. Contract stays 4.5.0; schema export unchanged.

## Unreleased — dev.64: carried stored estimates on a retired-contradiction CT withheld (shower 21.644 W fix after dev.63 repair)

### Engine

- **A carried/persisted estimate whose own source readers contradict the load class is withheld even after the mapping edge is retired (owner report follow-up 2027-01-01, item 410).** dev.63 live verify showed the startup repair retired the shower -> `refoss_sub_panel_bar_fridge_1` auto edge (map-367) and `/matrix` stopped publishing the bar-fridge cell, but the stored snapshot estimate (point 21.644 W, `source_reader_ids: ["refoss_sub_panel_bar_fridge_1"]`, versions map-364) was still carried on `/devices`, `/devices/{id}` and `/snapshot` and counted in `identified_w` because withholding classified only through in-force edges of the active mapping. New pure `source_reader_contradiction_map` (`electrical/ct_class.py`) classifies each estimate row's own `source_reader_ids` against declared non-blank non-lighting reader labels for subjects with an open linked `light.*` HA entity; `core/ct_guard.py` `implausible_ct_map(..., estimates=...)` merges it with the active-edge map; `core/snapshot.py` passes the rows in `snapshot_v3` and `devices_v3` before withholding (withheld row: `point_w: null`, `status: unknown`, `identifiability: insufficient_evidence`, `method: none`, empty confidence, `source_reader_ids: []`, bounds `[0, null]`, `unavailable_reason: "implausible_ct_mapping"`), so `/snapshot` reconciliation excludes the withheld watts (`identified_w` drops, `unknown_w` stays null, `balance_error_w` null, `main_w == identified_w + group_w + residual_w`). `core/mapping_api.py` `_matrix_implausible_ct` also feeds the raw snapshot estimates so a stored numeric cell on the retired-edge pair is neutralised in the current view and its reader totals exclude it. No contract change, no stored history or snapshot mutation.

### Tests

- New failing-first file `tests/unit/test_implausible_carried_dev64.py` (13 tests: 4 failed / 9 passed pre-fix; live-shaped carried row with retired edge, confirmed stored record after repair, `/snapshot` withholding + reconciliation closure, `/matrix` stored numeric cell after repair; non-over-classification: non-light load on bar fridge stays numeric, blank/absent label, unlinked subject, lighting circuit, empty source readers legacy row). All 15 `test_implausible_ct_dev63.py` pins unchanged and green; required regression suite 65 passed, full unit 5269 passed / 23 skipped, ruff clean.

## Unreleased — dev.63: implausible CT mapping withheld as unknown (shower -> bar fridge 1); unknown-estimate own-delta/basis disclosure; Debug solver-split wording

### Engine

- **A light fixture mapped to a declared non-lighting circuit is never published as a numeric estimate (owner report 2027-01-01, item 406).** One shared pure predicate in `electrical/ct_class.py` (`light.*` fixture on a reader whose declared display label lacks `light|lamp|lighting`; blank/absent label is never classified) is now used by: the runtime `_maybe_adopt_clean_single_toggle_placement` guard in `core/runtime.py` (no new auto-placement candidate edge for such a pair); the read layer in `core/snapshot.py` (`_withhold_implausible_estimates`), so a stored confirmed numeric record on a contradicting mapping is withheld on `/devices`, `/devices/{id}` and `/snapshot` as `point_w: null`, `status: unknown`, `identifiability: insufficient_evidence`, `method: none`, empty confidence, `source_reader_ids: []`, `bounds [0, null]`, `unavailable_reason: "implausible_ct_mapping"` (new additive string value; no contract bump), and `/snapshot` reconciliation excludes the withheld watts (`unknown_w: null`, `balance_error_w: null`); and `/matrix` grid + cell drill + reader detail (`mapping/service.py`, `mapping/projection.py`, `core/mapping_api.py`): the contradicting cell is null/unknown/insufficient_evidence with `mapping_status: unknown`, empty confidence and the uncertainty reason `mapped to declared non-lighting circuit 'bar fridge 1' while the load is a light fixture — estimate withheld as implausible`, and reader totals exclude the withheld cell.
- **Append-only repair for the existing wrong auto edge.** `retire_implausible_auto_placement_edges` (`core/discovery_api.py`) runs on engine start (`RuntimeMixin.start`) and retires only in-force `auto_placement` edges whose pair is a class contradiction (never user edges), promoting a new mapping version; repeated calls are a no-op.
- **Unknown estimate rows disclose their basis and own reader delta (item 205).** `UnknownEstimate` gains additive-optional `own_reader_delta_w` (the scope's own numeric reader delta for the group/revision, else `None`) and `basis` (`"own_step"` when `delta_w` matches it within 1e-6 W, `"solver_split"` when both are numeric and differ, `None` otherwise), populated in `inference/orchestrator.py` `_unknown_estimates`; `result_id` excludes the disclosure fields; `delta_w`, `unknown_w`, `unknown_share` and the learning gate are unchanged. Schema snapshots regenerated; CONTRACT_VERSION stays 4.5.0.

### Panel

- **The devices page/card and next step explain an implausible CT mapping instead of showing watts (item 407).** `absentReason` and `absentNextStep` (`addon/ui/reasons.js`) handle `implausible_ct_mapping` with the circuit label when known; `view-devices.js` threads the declared reader label, renders one plain note (`Mapped to bar fridge 1 — a declared non-lighting circuit; this light cannot be on it, so no wattage is shown.`), labels the hero stat `Power` on unknown rows, and shows the Topology next step. The matrix cell drill already renders the published uncertainty reason verbatim.
- **Debug shows a solver-split unknown row side by side (`addon/ui/view-debug.js`).** When an unknown row carries a numeric `own_reader_delta_w` that differs from its `delta_w` (or `basis === "solver_split"`), the Debug unknown-estimates table adds a sub-row naming the reader's measured step beside the solver unknown figure and explains it is the part of the step not explained by modelled loads — not a second measurement. Matching (`own_step`), absent-own and legacy rows render as before.

### Tests

- New failing-first files: `tests/unit/test_implausible_ct_dev63.py` (15: 9 failed pre-fix; shared predicate, planner wording, `/devices` + `/devices/{id}` withholding, stored confirmed numeric record withholding, `/snapshot` withholding + reconciliation, `/matrix` cell/detail/totals, runtime auto-placement refusal, append-only repair idempotence and non-auto edge untouched), `tests/unit/test_panel_dev63_implausible_ct.py` (9: 5 failed pre-fix; reason/next-step label and fallback, old branch order unchanged, devices page one note/no numeric, list card, grid cell, cell drill verbatim line), `tests/unit/test_unknown_basis_dev63.py` + `tests/unit/test_panel_dev63_item205.py` (12 failed pre-fix; solver_split, own_step, absent own delta, unresolved, legacy record, round-trip, determinism, Debug disclosure rows).
- Amended pin: `tests/unit/test_estimate_visibility_dev44.py` `SHOWER_READER` fixture label is a lighting label so its legitimate lighting pin is not a class contradiction.

## Unreleased — dev.62: stale-reader next step wins on shared-mapping rows; scene placeholder reason on `/devices`; empty Debug records count node omitted

### Engine

- **A placeheld scene member reuses `multi_light_scene` from the newest record's flat scene flag (Round 16 Amara F1 MINOR / Ben NIT / Chloe N1 NIT).** The device read layer (the same cached newest-record pass that feeds `_concrete_record_reason`) now also records whether the newest stored record carries flat `is_scene_estimate: true`. A placed load with no concrete stored reason (`None`/`not_yet_estimated`) whose newest record is a scene now gets placeholder `unavailable_reason: "multi_light_scene"` on `GET /devices` and `GET /devices/{id}`, so the Master Bedroom Closet Light Devices card says `What to do: no action needed — several loads changed at once in one scene…` like its device page instead of `wait for learning` (1 of 38 cards fixed; the other 37 unchanged). A concrete stored reason (e.g. `shared_ct_mapping_unconfirmed` on scene siblings), a non-scene newest record, or a missing/failing/malformed read stays as before; the published snapshot and contract (4.5.0) are unchanged.

### Panel

- **A stale reader's next step outranks the shared-mapping blocker (Round 16 Amara F2 MINOR / Ben / Chloe / Dev).** In `absentNextStep` (`addon/ui/reasons.js`) the shared-mapping branch is gated with `!stale`, so the three loads whose only matrix cell is on the stale reader `refoss_main_panel_kitchen_plug_ct2` (`dev_auto_boiler_burner_flame`, `dev_auto_boiler_zone_1_heating`, `dev_auto_fan_socket_1`) now say `What to do: check readers in Topology — a stale reader cannot feed an estimate.` on the device page and Devices card instead of the shared-mapping step. Unplaced, scene, negative/OFF reasons and every non-stale shared-mapping pin are unchanged.
- **Debug groups with 10 or fewer records no longer render an empty `.debug-records-count` paragraph (Dev observation).** `_pagedRegion` (`addon/ui/view-debug.js`) creates the status line only when its text is non-empty and removes it while empty; groups with more than 10 records keep the same truncation disclosure and update after `Show 10 more`.

### Tests

- New failing-first files: `tests/unit/test_devices_scene_placeholder_dev62.py` (8: 3 failed pre-fix with `not_yet_estimated` vs `multi_light_scene`; scene member on devices/device/HTTP, stored reason wins, live scene siblings keep shared reason, non-scene stays generic, newest ordering both ways, missing/failing/malformed read degrades), `tests/unit/test_panel_dev62_fixes.py` (7: 4 failed pre-fix; stale vs shared-mapping next step direct + stale shared-mapping device page + grid card, non-stale shared-mapping guard, scene/unplaced precedence guards, ≤10-record Debug group has no count node, 12-record disclosure unchanged). No existing pins superseded.

## Unreleased — dev.61: reader residuals name their basis kind; stale-reader next step; Debug records pager disclosure; Events coverage note under the table

### Engine

- **Reader-points residual payloads carry `basis_kind: "signed_residual"` (Round 15 Chloe F1 MINOR).** Every `GET /api/v1/residuals?reader_id=<id>` response — bounded `limit=`, full series, and an unknown/empty reader (`200`, `points: []`) — now includes an additive top-level `"basis_kind": "signed_residual"`, matching the global no-`reader_id` components branch. Device-page residual cards read `data.basis_kind` and now print `Basis: signed residual — unexplained load` instead of `Basis: unknown — no residual model yet` (350/350 rows on the dev.60 payload). `points` (each point's own measurement `basis` stays as stored), `points_total`, `limit`, `unknown_prior`, `diagnostics`, the global components branch and the DB schema are unchanged; no contract or schema change.

### Panel

- **A stale reader's next step wins over a learned model (Round 15 Chloe F2 NIT).** The three `absentNextStep` calls on the device pages (Devices grid card, detail "No estimate yet" step, detail with no result power) now pass `stale` / `stale_reason`; in `reasons.js` the stale branch is evaluated before the `has_model` branch, so the 4 stale-reader plugs say `What to do: check readers in Topology — a stale reader cannot feed an estimate.` instead of `wait for learning` or `no action needed`. Fresh-reader `wait for learning` / `no action needed` wording is unchanged.
- **Debug interpretation records pager discloses truncation (Round 15 Chloe F5 NIT).** On a group with more than 10 records the records card states `Showing the oldest 10 of N interpretation records; K newer revisions are behind Show 10 more.` and updates to `Showing all N interpretation records.` after expanding. Nothing changes for ≤10-record groups; `DEBUG_PAGE_SIZE`, row order, footer and other paged regions are unchanged.
- **Events coverage note renders under the table (Round 15 Ben F3).** The single `events-coverage-note` paragraph now sits after the events table and older-groups disclosure (or last when a filter matches no rows), matching the spec and release-note wording. Text and single rendering are unchanged.

### Tests

- New failing-first files: `tests/unit/test_reader_residual_basis_kind_dev61.py` (6: 5 failed pre-fix with `KeyError: basis_kind`; bounded/full/unknown reader, one-arg stub facade, global branch regression, null/negative values), `tests/unit/test_panel_dev61_fixes.py` (8: 6 failed pre-fix; stale plug detail + grid next step, stale vs learned model precedence, fresh reader guards, 12-record Debug disclosure default → expanded, ≤10 no note, Events note document order + zero-row filter). No existing pins superseded.

## Unreleased — dev.60: UNKNOWN cells stop publishing confidence; bounded reader residuals for the device page; Round 14 honesty minors

### Engine

- **Non-numeric UNKNOWN matrix cells publish no confidence (Round 14 F1 MAJOR, Amara + Ben).** One shared `_clear_unknown_cell_confidence` helper in `mapping/service.py` uses the dev.58 snapshot guard (`power.estimated_power_w is None` and `measurement_status == "unknown"`, copies only when confidence is non-empty) and is applied in the current matrix read views only: `payload()` (non-`at=` branch, after neutralisation/decay, before `_filter_cells` so `min_confidence` sees the cleared vector), `cell_detail()` (both return sites; `confidence_components` derives from the cleared cell), `row_detail()` and `reader_detail()`. Live dev.59 published stale vectors on 21 of 33 UNKNOWN cells (16 old-provenance `MQ 0.98 / EA 0.8 / ident 0.5 / freshness 0.0`, 2 old EA-only, 3 current-provenance EA-only: dock mop 1.0, upper floor ventilator 0.4/1.0, theater 1.0). Numeric ESTIMATED/MEASURED cells, stored rows, `mapping_history`, persisted snapshots and historical `at=` views stay raw; status, bounds, `unavailable_reason`, categorical identifiability, events, timestamps and provenance are untouched. No contract or schema change.
- **Bounded `GET /api/v1/residuals?reader_id=<id>&limit=<n>` for the device page (Round 14 F2 MAJOR).** `limit` is a soft integer 1..500 (out-of-range clamps, non-numeric/fractional/blank falls back to no limit; never 400/500 on the reader branch; the no-`reader_id` component-history branch keeps its strict `_bounded_float`). `points` are the newest `n` points still oldest-first, with additive `points_total` (true stored count) and `limit` (applied integer); `unknown_prior` and `diagnostics` stay computed over the FULL series via new `ResidualRepository.series_stats` SQL aggregates + `assignment_diagnostics_from_totals` (shared arithmetic with `assignment_diagnostics`) and the bounded `series_tail` read. Without `limit` the response is the full series plus additive `points_total` (`limit` key absent). Live dev.59 was 33,346–35,090 rows / 7.5–8 MB per reader; a synthetic 33,346-row reader drops from 7.19 MB / 437 ms to 5.8 KB / 12 ms at `limit=25` with zero unbounded `series()` calls. Runtime adds `reader_residual_points(reader_id, *, limit=None)` and `reader_residual_series_info(reader_id)`; stub facades with the one-arg hook keep working. Unknown/empty readers return `200` with `points: []`, `points_total: 0`; nulls and sign are preserved. No contract or schema change.

### Panel

- **Device residual decomposition card reads the real reader-points shape (Round 14 F2 MAJOR, Amara + Ben).** `renderDevice` requests `GET /residuals?reader_id=<encoded>&limit=25` (only when the load has a source reader and is not off-tree; quiet on 404/failure/empty). `residualDecompositionCard` learns `{points, points_total, limit}`: newest-first rows `Time, Residual, Baseline, Dynamic, Noise, Basis` (Reader column only when points span multiple readers), totals from `points_total` (fallback `points.length`), `Showing latest N of T` / `Showing all N of N`, basis_kind-aware wording, null watts as `—`, and a visible cut note `33,321 older points in this reader's series are not listed here — only the latest 25 are shown.` A reader-query payload carrying only the legacy global `components` shape is treated as unusable and omitted quietly, so a static fixture can no longer mask the bug; the global components payload still renders unchanged on Overview and other callers.
- **Device page matrix drills are pinned.** `/matrix/rows/{id}` carries `?snapshot_id=<matrix.snapshot_id>` when the matrix payload has a `snapshot_id` and no `at=` (same rule as the matrix view), so a device page opened from the grid replays the same captured view; old payloads and historical `at=` keep the plain URL.
- **Home Assistant not-connected card on `/events`, `/help` and `/device/<id>` (Ben F3, Chloe F4).** The three views now fetch `/health` + `/status` (tolerated null) and show the shared status banner under the page head when non-null; the device unknown-id path keeps its exact five base requests.
- **Device page next step agrees with the Devices card (Dev F-E).** Both `absentNextStep` calls in `renderDevice` pass `has_model` from the learned-model summary, so the theater (confirmed mapping + learned model) says "no action needed" as the grid card does; without a model the "wait for learning" wording stays.
- **Debug unknown-scope counters (Chloe F2/F3, Dev F-B, Amara F4, Dev F-C).** Top Attribution on a mixed group appends the unknown-scope clause (`N unknown-scope delta(s) published (no point estimate), M placeholder(s) only`) after the device estimate; the per-record block adds one stat-hint unknown sentence after a device table when the revision has unknown rows; the all-placeholder Attribution branch reads `P device placeholder(s) only` and adds `; U unknown-scope placeholder(s) only` from the shared classifier. `confidence: {}` is treated like all-null in the device source / v3 estimate cards (no crash, no confidence row).
- **Events list coverage note (Chloe F5).** One sentence under the table notes each row shows the stored list status at read time and the trace's newest detail status can differ for a group that closed after the list was taken; no per-row detail fetch and no mismatch count.

### Tests

- New failing-first files: `tests/unit/test_engine_matrix_unknown_confidence_dev60.py` (11; pre-fix 7 failed), `tests/unit/test_reader_residual_limit_dev60.py` (19; pre-fix 17 failed / 1 guard passed), `tests/unit/test_panel_dev60_honesty.py` (new; pre-fix 18 failed across dev60 + dev58 files). Updated: `tests/unit/test_panel_dev58_honesty.py` device tests moved to the real reader-points shape (`points_total 33346`, `limit 25`, cut note, components-only omitted), `tests/unit/test_engine_cell_freshness_dev55.py` older-version decay test now asserts the cleared current-view cell while history stays raw, stub-only `/health` additions in `test_panel_dev32_fixes_combined.py` and `test_panel_dev36_fixes.py`.

## Unreleased — dev.59: pinned matrix drill replay decodes persisted snapshots with point bounds

### Engine

- **`?snapshot_id=` drill replay works after the captured view leaves the in-memory cache (dev.58 live verify).** `core/mapping_api.py` `_matrix_current_view` decoded the persisted `inference_snapshots` row with a bare `InferenceSnapshot.model_validate(row["payload"])`. Persisted MEASURED/IDENTIFIABLE estimates carry zero-width point `Bounds` whose private `Bounds._point` flag is not serialised, so validation raised (`a zero-width interval requires the private allow_point path`) and the broad fallback served the **current** view instead of the captured one: live dev.58 drills with the grid's `snapshot_id` returned a newer `generated_at` for 44/45 readers and 49 numeric field mismatches once the 1–2 entry view cache no longer held that view (toilet cell freshness 8.84e-31 grid vs 8.12e-31 drill). Replay now decodes through `SnapshotAssembler._decode_validated` (the shared `storage.repositories.inference.repair_point_bounds` gate used by `/snapshot` and the evidence reader); truly bad/unknown ids still fall back to the current view and never 500. No contract, schema or panel change.

### Tests

- New failing-first file: `tests/unit/test_engine_grid_drill_replay_point_bounds_dev59.py` (6: real `Database` + `InferenceRepository.put_snapshot`/`snapshot_by_id` decode with point-width device and group estimate bounds, evicted view cache, pinned reader/row/cell drills replay the old `generated_at`, totals, `known_contributions` and cell freshness vs the old `/matrix` grid; non-point snapshot regression guard; unknown/malformed ids fall back to current; HTTP route over `APIServer` with the real repository decode). Pre-fix run: 3 failed / 3 passed; with the fix 38 passed across the dev.59 + dev.58 grid/drill + matrix numeric + results-repository files; ruff clean.

## Unreleased — dev.58: matrix grid/drill parity, Debug and device honesty, unique `result_id`

### Engine

- **Reader/row/cell drills render the exact frozen matrix grid view (Chloe F2).** `MatrixPayload` gains the additive optional `snapshot_id` (contract 4.5.0, default `None`; `data/schemas/matrix_payload.json` regenerated). `_matrix_current_view` keeps a bounded (1–2 entry) captured-view cache keyed on snapshot id/computed_at + active version triple + cell/write/reset generations, and the drill facades accept an optional `snapshot_id` that replays that exact captured view — from the cache or the persisted snapshot via new `InferenceRepository.snapshot_by_id` — with the same frozen service clock (`generated_at`), versions, cells and reader totals as `/matrix`. Unknown/unresolvable/absent ids fall back to the current view (never 500). `GET /matrix/readers/{id}`, `/matrix/rows/{id}` and `/matrix/cells/{row}/{reader}` forward the optional `snapshot_id` query. On the live dev.55 payload this removes the 29/45 reader discrepancies (54 number fields) and the 48 s `generated_at` drift between the grid and every drill.
- **Numeric estimated cells carry the estimate's decayed freshness (Chloe F4a).** When `_overlay_confirmed_numeric` overlays a confirmed numeric estimate onto a stored/non-numeric cell, the cell's `confidence.freshness` becomes `min(estimate freshness, exp(-age_s / 300))` from the estimate's own `updated_at` (never raising a lower stored value; direct measured fresh cells unaffected; no double decay on synthesized cells). The 6 live numeric estimated cells that served `freshness: null` (toilet, master bedroom, shower, air handler, upper office, strip) now publish a numeric freshness matching the device page; storage rows and history stay raw.
- **Non-numeric UNKNOWN rows stop publishing stale confidence/freshness (Dev F-A).** `snapshot_v3` and `devices_v3` clear the confidence vector of any `DeviceEstimate` with `status == UNKNOWN` and `point_w is None` (all 7 dimensions `None`, e.g. the theater and vanity rows that served `measurement_quality 0.98`, `identifiability 0.5`, `freshness 0.218`), so `/snapshot`, `/devices`, `/devices/{id}` and the matrix current view agree. `unavailable_reason` (null stays null), status, point, bounds, categorical identifiability and method are untouched; numeric ESTIMATED/MEASURED rows and dev.54/dev.55 decay/stale-measured rules are unchanged; persisted snapshots, inference records, residual estimates and `snapshot_as_of` stay raw.
- **`result_id` is a full-content hash (Chloe F8).** `JointInferenceResult._derive_result_id` now hashes the canonical full payload — status, group/unknown estimates, candidates, matches, `residual_w_by_reader`, plus the existing group id/revision/versions/device estimates — order-independently, excluding only `computed_at` (replay determinism) and `result_id` itself. Adjacent revisions that differed only in status (80 reused ids over 160 dev.55 records) now get distinct ids; persisted records keep their stored ids and `core/runtime.py`'s status check remains for legacy rows.

### Panel

- **Debug's top Attribution block counts numeric unknown-scope rows (Chloe F1 MAJOR, Dev F-B, Amara F1).** A shared unknown-scope classifier/wording helper counts rows with finite `delta_w` or `point_w` and all-null placeholders; the top block and per-record block both use it, so a group that publishes numeric unknown rows never says "no numeric estimate published" or unqualified "no watts were invented" (17 of 35 confirmed groups on the dev.55 payload). Delta-only numeric rows read `N unknown-scope delta(s) published (no point estimate)` (Ben F1); mixed numeric+placeholder lists state both counts; all-null lists stay placeholder-only.
- **Debug revision header/table/foot no longer contradict the rendered records (Chloe F3).** The header reads `Latest group revision`; when the newest rendered interpretation record is not in the Stored revisions table or lags the header (`grp-1a68` header 1 / record revision 2; `grp-d780` header 11 / record revision 10), a disclosure states that plainly and the foot no longer claims "the latest stored record is for the live group revision". No rows are invented.
- **Matrix drill null-freshness wording (Dev F-C).** An estimated cell with no published freshness renders a single dash: `Freshness — no freshness published for this cell`; the measured-contribution negative-residual note now names the measured contribution with its date like the estimated-only branch.
- **Unknown-status device pages hide stale confidence and only the newest record explains a load (Dev F-A, Chloe F4b).** `deviceSourceCard` hides the confidence/freshness dimension rows (and the scalar fallback) for a page with no honest device-level value; `newestWithReason` uses only the newest stored record's own reason, so an older record's `multi_light_scene`/`negative_estimate` no longer resurfaces past a newer record with no reason. Measured/estimated pages keep their confidence vector.
- **Device residual decomposition card is wired (Chloe F5, Dev F-D, Amara F3, Ben F3).** `renderDevice` fetches `GET /residuals?reader_id=<source reader>` only when the load has a source reader and appends `residualDecompositionCard` when components are present; missing reader, empty or failed fetch omits the card quietly with no console error.
- **Overview says "no numeric unknown load is published right now" once (Chloe F6).** The phrase lives only in the residual tile hint; the legend reads `not attributed to any device`, the reconciliation row `not yet known`, and the residual note no longer repeats it. The residual decomposition discloses rows below the newest-25 cut (`N more rows in the window are not listed here`, Amara F4).

### Tests

- New failing-first files: `tests/unit/test_engine_grid_drill_dev58.py` (10), `tests/unit/test_engine_grid_drill_dev58_http.py` (real aiohttp route forwarding/replay/fallback), `tests/unit/test_panel_dev58_matrix.py` (4), `tests/unit/test_engine_unknown_state_honesty_dev58.py` (50), `tests/unit/test_contracts_inference_dev58.py` (11), `tests/unit/test_panel_dev58_honesty.py` (18).
- Updated copy pins only where the superseded wrong copy was pinned (`test_panel_dev30/31/32`, `test_panel_dev54_minors.py`, `test_panel_dev55_freshness_debug.py`, `test_panel_live_1224.py`, `test_panel_live_dev13.py`, `test_panel_overview_v3.py`, `test_panel_reconcile.py`); no engine pin relaxed.

## Unreleased — dev.57: exact device name decides rename matches; repair mis-linked live `load_state` links

### Engine

- **Exact device name now decides a renamed-entity match.** `reconcile_load_state_links` takes `device_names` (`physical_devices.name`, which equals the HA friendly/registry name) and scores an exact normalized device-name match against the live entity's friendly/registry/device name (string equality > stemmed token-set equality, score 1.0) as decisive; it no longer lets an "observed" entity outrank a name match, the containment-only acceptance path is removed, and observed candidates must clear name Jaccard ≥ 0.6. A bulk unlinked-state burst (more than 20 observed entities in the window) is ignored as evidence. Two candidates within the 0.05 margin stay `ambiguous_candidate` / untouched.
- **`unlinked_ha_event_entities` returns only entities with a real toggle.** One bounded query, only `linked = 0` rows whose recent state change is `on→off` or `off→on`; `on→on`, `unavailable→on`, `off→off` bursts from HA relogins are no longer treated as rename evidence.
- **Live wrong links are repaired append-only.** `reconcile_load_state_links` also runs a conservative repair pass over open `load_state` + device links whose live entity's name does not match the device's stored name: when exactly one unlinked live entity's name matches the device name exactly, the old link is closed at `max(now, valid_from + 1µs)`, a new link with the same target/role/`declared_by` is appended and the `ha_entities` row is ensured (`repoint_open_entity_link`); ties or no exact match stay untouched and are reported in `unresolved` (`name_mismatch_no_successor`). The cached quick path now checks name agreement too, so a correct cache is still a zero-RPC no-op.
- **Fixes the dev.56 live mis-links:** 4 of the 13 links reconciled at the dev.56 startup (2026-12-31T05:48:28Z) pointed at the wrong room because a mass unlinked HA state burst (05:11:26Z / 05:15:26Z) made nearly every light "observed": Downstairs Hallway Lights → `light.gym_upstairs_hallway_east_pot_lights` (now `light.downstairs_hallway_downstairs_hallway_lights`), Upstairs Hallway East Pot Lights → `light.nook_nook_pot_lights` (now `light.gym_upstairs_hallway_east_pot_lights`), Master Ensuite Bathroom Pot Lights → `..._bathroom_vanity_lights` (now `light.master_ensuite_master_ensuite_bathroom_pot_lights`), Master Ensuite Bathroom Strip Lights → `light.hallway_hallway_bathroom_strip_light` (now `light.master_ensuite_master_ensuite_bathroom_strip_lights`). The toilet light and the other 8 correct links are unchanged.

### Tests

- New failing-first file: `tests/unit/test_link_reconcile_dev57.py` (19: 4 live regressions, strip plural vs singular look-alike, burst guard, toggle-only observation, containment rejection, ambiguous/no-match guards, toilet rename kept, `unlinked_ha_event_entities` burst exclusion, repair helper 4-link repoint + untouched correct links + tie/no-successor unresolved, runtime startup repair append-only + idempotent second pass + zero-RPC quick path, 11-device stale fixture keeps the toilet linked while repairing all 4 mis-links).
- Targeted run with `test_stale_load_state_link_reconcile_dev56.py`, `test_live_shape_stale_link_reconcile_dev56.py`, `test_endpoint_reconcile_dev50.py` and `test_single_light_noise_isolation_dev55.py`: 76 passed; ruff clean on changed files. No contract, schema, panel, integration, addon or migration change.

## Unreleased — dev.56: reconcile renamed HA state-entity links (stale `load_state` links)

### Engine

- **Renamed Home Assistant entities are re-linked conservatively and append-only.** `ingestion/link_reconcile.py` (new) matches an open `load_state` + `target_kind='device'` link whose entity is absent from the live HA states and registry to the live successor entity: candidate entities must be live same-domain registry entities with a `device_id`, not already linked to another subject, and not already claimed; token match (normalized entity + device/friendly-name tokens, singularised trailing `s`) uses Jaccard ≥ 0.6 with contiguity/containment ≥ 0.5 when an unlinked HA event was observed in `ha_events_v3` (observed candidates outrank look-alikes) and Jaccard ≥ 0.9 without an observation. Ambiguity margin < 0.05, duplicate targets and multi-open-link-by-old-entity refuse to guess and report `ambiguous_candidate` / `duplicate_target` / `no_candidate`. Live links (present in states or registry) are never touched; user-declared links keep their `declared_by`.
- **Reconciliation is append-only and idempotent.** `entities.repoint_open_entity_link` closes the old row at `max(now, valid_from + 1µs)`, inserts the new link with the same target/role/`declared_by`, and `INSERT OR IGNORE`s the `ha_entities` row (fills a null `ha_device_id`); a replay inserts nothing. `evidence.unlinked_ha_event_entities` supplies recent unlinked HA event entities; `discovery_api.reconcile_load_state_links` / `maybe_reconcile_load_state_links` run at startup after `reconcile_endpoint_entities` and each maintenance tick (300 s rate limit, zero-RPC no-op when every open link is present in the HA caches), log a `system_events` row `"load_state entity links reconciled after HA rename"` with `{reconciled, unresolved}`, and return that dict.
- **Live dev.55 failure fixed in replay.** After the HA rename of `light.basement_bathroom_basement_bathroom_toilet_pot_lights` → `light.basement_bathroom_master_ensuite_bathroom_toilet_pot_lights` (2026-12-30 ~05:15Z) events arrived `linked: false`, `_ha_subjects` resolved no subject and the dev.55 clean single-candidate path returned `None`. With reconciliation applied, the exact live ON group `grp-9c3846ad3e5fb721` resolves the toilet to **+9.614 W** (`joint_delta`, `ESTIMATED`, `IDENTIFIABLE`, CT1, σ 1.0) with one confirmed learning observation and all other candidates `UNKNOWN`/null; the OFF group `grp-1fc0bc195d9ae9ee` resolves **−9.932 W** with the six `automation.* on→on` `ha_attribute` events treated as non-behavioural; the primed-only group `grp-b451e8210a817972` stays `UNRESOLVED` with no numeric and no observation. Honesty guards (no deterministic successor → still `linked: false`/`None`; multi-behavioural scene; two lights on one CT) stay blocked.
- **11 stale mapped devices:** the pass reconciles only the determinable ones (toilet → `..._master_ensuite_bathroom_toilet_pot_lights`, closet main → `light.master_bedroom_closet_master_bedroom_closet_light`, upstairs hallway strip → `light.upstairs_hallway_upstairs_hallway_strip_lights`); the other 8 (`master bedroom main`, `ensuite shower`, `ensuite vanity`, `NW bedroom main`, `boiler burner flame`, `boiler zone 1 heating`, `fan socket 1`, `hrv upper socket 1`) stay untouched as `no_candidate` until an unlinked observed event or a deterministic match exists.

### Tests

- New failing-first files: `tests/unit/test_stale_load_state_link_reconcile_dev56.py` (19) and `tests/unit/test_live_shape_stale_link_reconcile_dev56.py` (8). Targeted run with `test_single_light_noise_isolation_dev55.py` and `test_endpoint_reconcile_dev50.py`: 57 passed; ruff clean on changed files. No panel, integration, addon, contract or schema change.

## Unreleased — dev.55: single-light noise isolation, cell freshness consistency, Debug copy

### Engine

- **Single light toggled amid concurrent reader noise is isolated without ambiguity.** An unconfirmed CANDIDATE mapping's own direct operator entry is no longer treated as a confirmed consumer in I2 term B (`_has_unconfirmed_direct_mapping`, `inference/evidence.py`), so a clean finalized numeric step on that light's mapped CT (+6.954 W sigma 1.0 in the live `grp-a7befe11ace1c816`) is solved by the clean single-candidate path instead of being hard-rejected as `sign_disagreement_confirmed_consumer_on` while six unrelated readers stepped; the clean path also rejects primed-only / evidence-not-finalized groups and non-complete deltas and compares the serialized match identifiability enum (`inference/orchestrator.py`). The linked light gets +6.954 W with confidence and one confirmed learning observation; the five other candidates stay UNKNOWN with no numeric watts and all unknown deltas `None`; honesty guards (two lights on one CT, missing step, unrelated-only step, primed, unfinalized, sign mismatch, zero-width, untouched shared-CT load, negative ancestor delta as penalty) are pinned.
- **Stored matrix cell freshness decays in the read layer, and a fresh direct measured reading is not decayed.** `_decay_cell_freshness` decays any current-view cell's `confidence.freshness` against its own `timestamps.updated_at` (fallback last/first observed) and the matrix `generated_at` (`exp(-age_s/300)`, capped, never raised), applied to `payload()` (no `at=`), `cell_detail()`, `reader_detail()` and `row_detail()` cells without rewriting stored rows or history; old-version cells (20/47 in the dev.54 payload, 137–188 h old) no longer serve 0.775–0.9986 as current. `_is_fresh_direct_measured` keeps a fresh `status measured` / `method direct_reading` estimate at its stored freshness on `/snapshot`, `/devices` and `/devices/{id}` (the live 0.1 W plug stays 0.99897 instead of 44%); stale/missing direct readings and all stored estimates still decay (humidifier ~0).
- **`ReaderDetail.known_contributions` entries now carry `updated_at`** via the shared `_known_contribution` builder, matching the grid `reader_totals` shape.

### Panel

- **Older-version cell drills show timestamp and not-fresh cue.** `_cellFreshnessRows` adds an `Older version` cue when the cell is skewed and renders `Freshness — — no freshness published for this cell` for an estimated cell with null freshness; the no-estimate drill branch now renders the "Cell timestamps & freshness" block before Event groups; reader drill contributions append `· from YYYY-MM-DD` when `updated_at` is parseable.
- **Measured direct readings get measured wording.** `deviceHero` renders `Directly measured reading — one reader sees this load alone, so the reading is the estimate (… freshness)` for measured direct records; estimated records keep the "confirmed stored record" sentence. Stale-reader copy aligned to `This last stored value is not a fresh reading.`
- **Debug primed-only note no longer denies Home Assistant events that exist.** The note says `despite N Home Assistant event(s)` when the group has events and keeps `and it has no Home Assistant events` only when empty (1 uses the singular).
- **Debug counts numeric unknown estimates, not all-null placeholders.** `unknownNumeric` counts only finite numeric `delta_w`/`point_w`; all-null lists read `N unknown-scope placeholder(s) only (no numeric estimate published)`, mixed lists count numeric entries, candidate-only lists read `N unknown-scope candidate(s) evaluated, no numeric estimate published`; the same numeric-only wording is used by the attribution block.
- **Non-numeric cell drills say `No current reading`** instead of `Stored estimate` (mirrors `labels.js` `lossFields(..., numeric)`), with plural readers and `not_reporting` text handled.

### Tests

- New failing-first files: `tests/unit/test_single_light_noise_isolation_dev55.py` (16), `tests/unit/test_engine_cell_freshness_dev55.py` (8), `tests/unit/test_engine_read_freshness_measured_dev55.py` (6), `tests/unit/test_matrix_reader_detail_contributions_dev55.py` (3), `tests/unit/test_panel_dev55_chloe.py` (5), `tests/unit/test_panel_dev55_freshness_debug.py` (19).
- Updated pins: `test_matrix_reader_known_contributions_dev54.py` and `test_humidifier_cell_consistency_dev52.py` (five-key contribution entry with `updated_at`), `test_panel_dev51_honesty.py` (numeric measured cell for the old-freshness pin), `test_panel_dev54_minors.py` (all-null unknown row → placeholder wording).

## Unreleased — dev.54: stale read freshness, current-generation contradictions, known-contribution detail

### Engine

- **F4 — primed-only groups no longer store CONFIRMED or a numeric unknown delta.** `_step_primed` now trusts a `primed` quality flag on the cited evidence row even when the step journal has an entry without it (the window propagates `primed` from a pre-window sample while P3's journal reads only the sample at `onset_hi`), and a group whose steps are all primed is never confirmed: it closes UNRESOLVED with `primed_only_evidence` (also beside an HA sub-event), so its stored records stay non-confirmed and `unknown_estimates[].delta_w` stays `null`; a real non-primed step or a primed seed followed by a real non-primed step still confirms, and the read-layer safety net for legacy rows is unchanged.
- **F1 — `/snapshot`, `/devices` and `/devices/{id}` decay stale freshness by real age.** A stored estimate kept the freshness it had when it was computed, so the live humidifier (39 h old) served `confidence.freshness 0.9897` on the device reads while the matrix cell had already decayed to `4.63e-207`. The presentation read views now decay `confidence.freshness` as `exp(-age_s / 300.0)` against the snapshot `computed_at` (the core clock only when no snapshot instant exists), capped by the stored value (never increased) and touching no other field: other confidence components, `updated_at`, watts, bounds and versions pass through unchanged; an age-zero or missing-freshness estimate is returned as the same object. Persisted snapshot rows, assembled estimates and the stored-estimate cache stay raw. The dev.46 identity pin is updated to stamp its estimates fresh at the snapshot instant so the no-decay identity still holds (a genuinely stale estimate copies by design).
- **F2 — cell-drill contradictions describe only the current mapping generation.** `GET /matrix/cells/{row}/{reader}` counted every stored status change as a current contradiction (`retired -> *` for vanity/air handler, thousands of `confirmed -> provisional` for laundry, old-version cells under `map-78` while active is `map-366`). A contradiction now requires the row's mapping version to equal the rendered cell's mapping generation (and the active mapping version), the rendered cell not to be retired, the row to be non-retired, and the row's own `updated_at` to be at or after the rendered cell's `mapping.valid_from`; a retired or old-provenance rendered cell reports zero contradictions. `mapping_history`, `mapping_history_total`, `contradictions` entries' shape and the raw SQLite history rows are unchanged; the SQL read stays bounded (`COUNT(*)` plus `LIMIT`, narrow columns) and the in-memory `StoreCellSource` mirrors the same filter.
- **F3 — reader totals carry the additive known-contribution detail (contract 4.5.0 additive).** `ReaderColumnSummary` gains `known_contributions: list[dict] = []` (entries `{row_kind, row_id, estimated_power_w, measurement_status, updated_at}` for every device/component cell with a point, measured and estimated; residual and unknown-profile cells excluded, `updated_at` a UTC `Z`-form ISO stamp) and `known_contributions_estimated: bool | None = None` (`True` when every entry is estimated, `False` when any is measured, `None` when there are no contributions). `reader_totals_from_cells` builds them and `totals_from_snapshot` propagates them, so the panel's grid note can say *Estimated contribution 117 W (from 2026-12-28) exceeds the measured reading 4.30 W by 112 W — residual not reported*. `ReaderDetail.known_contributions` keeps its four-key shape and schemas are regenerated under contract 4.5.0.

### Tests

- New failing-first pins: `tests/unit/test_engine_stale_freshness_dev54.py` (4), `tests/unit/test_matrix_history_contradictions_dev54.py` (7), `tests/unit/test_matrix_reader_known_contributions_dev54.py` (7).
- New failing-first pins: `tests/unit/test_group_write_primed_only_dev54.py` (5: primed evidence row with unflagged journal unresolved/no numeric unknown, real step confirms, primed seed + real step confirms, HA+primed unresolved, learning gate does not advance).
- Updated pin: `tests/unit/test_identified_balance_dev46.py` closed-snapshot identity case now stamps the persisted estimates fresh at the snapshot instant so the identity check still pins the no-decay path.

## Unreleased — dev.54: Round 11 panel wording and count honesty (F3–F10)

### Panel

- **F3 — primed-only events no longer claim unfinalized evidence or a stored confirmation (Debug and Help).** A primed-only group's evidence may be finalized while the primed seed is still not a measured switch; the note now says the window is finalized (or not yet) and that a primed seed is not a measured switch. The status reads `primed evidence only — read-layer status Unresolved`, and names the stored record (`stored record: Confirmed`) only when the newest stored record differs. Help's `primedEvidence` entry drops `finalized=false` and explains the read-layer/stored split.
- **F4 — grid reader residual note uses the contribution fields when present.** `negativeResidualNote` treats `known_contributions_estimated: true` (with no measured contribution) as estimated-only, matching the reader drill detail; payloads without the additive fields keep the generic wording.
- **F5 — residual basis rows and reconciliation no longer contradict each other (Overview).** A component with `basis: "unknown"` and a named `basis_kind` (e.g. `signed_residual`) reads `Basis: signed residual — unexplained load (basis_kind signed_residual)` instead of `no residual model yet`; the measured-residual note and Unknown-loads explanation no longer say "no numeric unknown load published right now".
- **F6 — residual basis line names its window (Overview).** The basis line appends the engine's `window_hours` and `count` when present (`Basis: signed residual (newest rows in the window) — last 24 h, 500 rows.`); absent fields leave the line unchanged.
- **F7 — learned-model hint keeps the null-provenance clause (Devices).** A provisional/stale or mapping-provisional estimate that recorded no model version now ends `; no model version recorded for this estimate`, so the active learned model is not read as its source.
- **F8 — ambiguous device candidate is not reported as "no mapped candidate matched" (Debug).** When the record's candidates/matches mark a device match `ambiguous` (and no `confirmed_basis` reason is present), the record reason says `Candidate device match is ambiguous (…)` or `mixed — N of M …`, keeping any unknown-scope estimate count.
- **F9 — quality header separates current readings from stale/stored values.** With the additive `/quality` counts and channel `status`/`fresh`, the header reads `30 of 45 enabled endpoints have a current reading · 1 stale · 14 missing · 40 channels audited (30 with a current reading, 37 with a stored value) · score …`; a stale held channel is never called "measured this cycle". Legacy payloads keep the old count and wording.
- **F10 — device detail with no estimate never claims a latest reading.** The Estimate card foot on the no-estimate path (unplaced/unknown/off-tree) now reads `No estimate yet — the engine has not published a numeric estimate for this load.`
- **Round 11 follow-up — non-numeric device pages never claim a stored estimate, and the device residual card uses the basis kind.** A load with no numeric estimate now says `No current reading — its source reader … has no current reading.` instead of `Stored estimate — … not live` (matching the /devices list); `residualDecompositionCard` labels a `basis: "unknown"` row with a named `basis_kind` as `Basis: signed residual — unexplained load (basis_kind signed_residual)` like the Overview; Debug singularises `1 candidate was evaluated`; numeric device pages keep the stored-estimate caveat.

### Tests

- New failing-first pins: `tests/unit/test_panel_dev54_minors.py` (17 tests, F3–F10, inline fixtures only). Updated assertions that pinned the old buggy wording: `tests/unit/test_panel_dev51_honesty.py` (F9), `tests/unit/test_panel_dev34_fixes.py` and `tests/unit/test_panel_help_dev13.py` (F10).

## Unreleased — dev.53: honest endpoint coverage counts and residual basis labelling

### Engine

- **Diagnostics endpoint coverage agrees with `/quality` (E6).** `GET /diagnostics` `endpoints` now counts `with_current_reading` as good **and** `fresh` channels only, and reports stale and missing separately: additive `stale`, `missing_count` and `stale_endpoints` (`{endpoint_id, display_name, status, reason, age_seconds}`), with `stale_or_missing = stale + missing_count` and the existing `missing` list kept for genuinely missing endpoints. A stale held channel (floor heating: `value_w 0.0`, `fresh false`, `status stale`) is no longer hidden inside `with_current_reading`; the dev.52 live counts read `enabled 45, with_current_reading 30, stale 1, missing_count 14, stale_or_missing 15` instead of `31 / 14`. `/quality` gains additive `endpoints_stale` and `endpoints_missing`, and `endpoints_with_sample` now excludes stale channels too.
- **`GET /residuals` labels its components as signed residuals (E7).** The Overview compared `residuals.json` main-L2 `1117.257 W` with the snapshot reader measurement `1126.52 W`; the 9.263 W difference is the accounted child reader `refoss_main_panel_lights_ct2`. The residual formula `R_r = Y_r − Σ_c β·Y_c − Σ_i H_ri·P_i` and the stored rows are unchanged; additive `basis_kind: "signed_residual"`, `definition` (formula in prose) and `aggregation: "newest_rows_in_window"` are now on the payload and each component so a client labels the value as a residual, not measured power.

### Tests

- New failing-first pins: `tests/unit/test_diagnostics_coverage_and_residual_basis_dev53.py`.
## Unreleased — dev.53: events read-layer honesty (legacy HA+primed, list basis, per-record basis)

### Engine

- **Legacy HA groups on primed evidence no longer read cleanly confirmed (E3).** `_is_primed_only` now also covers a stored CONFIRMED group with HA sub-events when every numeric reader delta cites an `event_evidence` row carrying the `primed` quality flag: the read view presents it as `status: "unresolved"` with `primed_only_evidence` in `grouping_reasons`, omits `confirmed_basis`/`confirmation_state`, and matches the reader-only legacy behavior. A group with any non-primed numeric delta, no numeric delta (HA-only), or a missing/unresolvable reference keeps its stored status; stored rows and records are never rewritten.
- **`/events` list `confirmed_basis` agrees with `/events/{id}` (E4).** New cheap `EvidenceRepository.latest_record(group_id)` returns the newest interpretation record; the list path derives its `confirmed_basis` from that record's (reinterpreted) result instead of passing `None`, so `reason` and `candidate_devices` match the detail payload. Without a stored record both fields are omitted (unknown), never asserted as `no_mapped_candidate`.
- **`confirmed_basis` is stamped on the newest confirmed record only (E5).** Earlier `detected`/`provisional` records in `GET /events/{id}` keep their own revision's result untouched; the additive basis is attached only when the latest record's result status is `confirmed`.

### Tests

- New failing-first pins: `tests/unit/test_engine_events_honesty_dev53.py` (9 tests: E3 HA+primed unresolved, mixed/plain/HA-only/missing-ref guards, E4 list==detail basis and omission without record, E5 per-record basis). `tests/unit/test_debug_trace.py` fixture evidence is unflagged (was `primed`) so its legacy confirmed HA group remains the control.
## Unreleased — dev.53

### Engine

- **Synthesized matrix cells carry the estimate's real age.** A read-time synthesized cell now stamps `mapping.valid_from` and `timestamps.first_observed_at`/`last_observed_at`/`updated_at` from the estimate's own `updated_at` (falling back to the snapshot instant when the estimate has no timestamp) and recomputes `confidence.freshness` as exponential decay `exp(-age/300 s)` against the snapshot instant, so a 36 h-old stored estimate is no longer presented as a 39 s-old fresh cell (`freshness 0.9897`). The other confidence components, the estimate's watts/bounds and the reader's `known_contrib_w` stay unchanged, so a stored estimate older than the measured reading still yields an honest null residual and matches `/snapshot.reconciliation`.
- **A retired stored cell no longer shadows the current cell in the cell drill.** In the current view (snapshot present) `GET /matrix/cells/{row}/{reader}` treats a stored history row whose status is `retired` as history, not as the current cell: the drill runs the same neutralise/off-tree/synthesize pipeline as `/matrix` and returns the synthesized `PROVISIONAL`/`INFERRED` current cell (identical to the grid cell) when a confirmed numeric estimate exists, or an honest empty `unknown`/`not_observable` cell when none does. `mapping_history` and `mapping_history_total` stay raw, and historical transitions over a synthesized or retired current cell are no longer reported as current `contradictions` (`contradictions: []`, `contradictions_total: 0`). `cell_detail` without a snapshot keeps the raw stored cell.

### Tests

- New failing-first pins: `tests/unit/test_matrix_cell_detail_stale_honesty_dev53.py`.

## Unreleased — dev.52: unknown provenance, missing matrix cell synthesis, quality freshness

### Engine

- **Numeric `unknown_w` / `unknown_estimates` require a settled group.** An `UNRESOLVED` group (or one whose `grouping_reasons` include `primed_only_evidence`) no longer publishes solver unknown-scope values as numeric unknowns: `infer_group` leaves every unknown scope with `delta_w=None`, and the snapshot assembler defensively ignores unknown estimates from an `UNRESOLVED` result. When no constrained scope remains, `reconciliation.unknown_w` and `snapshot.unknown_estimates` stay `null` (absent, never a fabricated `0.0`), while a `CONFIRMED` group keeps its numeric values and constrained `0.0` (HB §18, dev.51 decision B). Provenance entries only ever come from settled constrained scopes; legacy snapshots with a numeric `unknown_w` and no `unknown_estimates` still parse and keep `null` provenance.
- **A confirmed numeric estimate always has its matrix cell.** In the current view (published snapshot present, no `at=`), a placed device/component with a confirmed numeric snapshot estimate on a single non-stale source reader and no stored cell for that `(row, reader)` pair gets a read-time synthesized cell shared by `/matrix` and the `cell`/`reader`/`row` drill-downs. The synthesized cell is honestly `PROVISIONAL` / `INFERRED` / visual `provisional` (never fabricated `CONFIRMED` / `DIRECT`), carries the estimate's bounds and confidence, the active version triple as provenance, and a timestamp from the snapshot `computed_at`. No duplicate `(row_id, reader_id)` cell is emitted and stored rows plus `mapping_history` stay raw. Stale readers, off-tree rows, historical `at=` views and estimates without a confirmed numeric point never synthesize; grid and drill reader totals and `physical_total` agree with each other and the reconciliation stays authoritative. Duck-typed point bounds (`lower == upper` as plain data) now build cleanly too.
- **Quality channel `fresh` follows the reported status.** `fresh` is `true` only when the channel's existing freshness check holds **and** the final computed status is `good`; a `degraded`/`stale`/`bad` power or energy channel now reports `fresh: false` while keeping its status, score, issues and held `value_w` / `value_kwh` for audit. Healthy channels, including a genuine `0.0 W` reading, stay `fresh: true`.

### Tests

- New failing-first pins: `tests/unit/test_unknown_w_provenance_dev52.py`, `tests/unit/test_humidifier_cell_consistency_dev52.py`, `tests/unit/test_floor_heating_quality_stale_dev52.py`.

## Unreleased — dev.52

- **A superseding step finalizes the previous window.** `WindowCollector.open` now closes/finalizes a reader's still-open window at the new step's instant (clamped to the old window's `close_at`) before opening the next one, so the superseded evidence row is finalized instead of silently overwritten and never left unfinalized; replaying the superseded event returns no live window, and `on_late_sample` refuses samples past a finalized window end.
- **The replay harness wires the runtime's finalize hook.** `EngineHarness.start` passes `core._finalize_group_evidence` into `GroupingEngine`, so harness-built groups finalize their cited windows on close and confirm on tick exactly like the production runtime.
- **Rebind never confirms unfinalized evidence.** `GroupingEngine.rebind` requires the group's cited numeric evidence to be finalized before closing CONFIRMED; otherwise the group closes UNRESOLVED with `evidence_not_finalized` (churn/primed reasons unchanged).
- **accuracy_v3 unknown-load gate updated to the new measured value.** With numeric unknown published only from a CONFIRMED group, the HB §17 fridge step contributes 0.007290 kWh (7 samples from confirmation at record 156) instead of the 0.008332 kWh dev.51 measured from a PROVISIONAL group; the `hb17_co_switched`/`hb17_solo_switches` floor moved 0.0075→0.0065 (~10 % headroom), ceiling unchanged.
- **Primed-only groups are never persisted CONFIRMED.** A P3 step is recognised as primed from the stored evidence row's `primed` quality flag when the bounded step journal has no entry (the normal state after a restart), so a journal-less reader-only primed group closes UNRESOLVED with `primed_only_evidence`. Stored legacy CONFIRMED rows whose evidence rows carry the `primed` flag (finalized or not) read as UNRESOLVED with `primed_only_evidence` and no `confirmed_basis`.
- **Confirmation requires finalized numeric evidence.** A quiet numeric group whose cited evidence rows are not yet finalized stays PROVISIONAL with the additive reason `evidence_not_finalized` and is promoted to CONFIRMED on a later tick once the evidence is finalized (the runtime finalizes a group's windows at close first, preserving the `window_end <= closed_at` clamp). Read layer: additive `confirmation_state` (`"confirmed"` or `"confirmed_unfinalized"`) on `/events` rows and `/events/{id}`, `confirmed_basis.finalized` (bool, whether every numeric basis reader is finalized) and per-reader `confirmed_basis.readers[].finalized`.
- **`window_end` never sits past `closed_at`.** `EvidenceRepository.upsert_evidence` clamps `window_end` to the earliest `closed_at` of a closed group citing that evidence id on every write (finalized or not), `finalize_evidence` never pushes a clamped row later, and `/events/{id}` serializes clamped rows with additive `window_end_clamped` (per evidence row and top-level).
- **Still-open groups keep unfinalized evidence.** `WindowCollector.tick` skips windows whose evidence is still cited by an open/non-terminal group, so a provisional group's evidence finalizes when the group closes rather than at the end of the post-window.

## Unreleased — dev.51

- **Unread enabled endpoints are now reported honestly.** Every enabled measurement endpoint with no current sample appears in the quality report, snapshot `stale_sources` and `/quality` additive counts (`endpoints_enabled`, `endpoints_with_sample`), with the reason classified from Home Assistant state (`sensor_missing`, `sensor_unavailable`, `sensor_unknown`, or the existing `missing_sample` when a reading simply missed the window). Disabled endpoints are never listed, `overall_score` now includes missing channels in its denominator, and `/diagnostics` adds an `endpoints` coverage block (`enabled`, `with_current_reading`, `stale_or_missing`, bounded `missing` list).

## Unreleased — dev.49: functional-correctness fixes from the dev.48 confirm round + release-tag safety

### Engine — mapping correctness and latency

Three engine correctness/performance fixes (no contract or payload change):

- **A group-scoped mapping update no longer retires cells of uncovered readers.** `MatrixUpdater.apply` retired every stored cell for a subject that the current projection no longer produced, even when the update's observation operator did not cover that reader; a humidifier cell dropped from `/matrix` after an unrelated group-scoped update. Retirement now requires the cell's reader to be a row of the update's operator, the subject to appear in the result, and the current projection to no longer produce the cell; genuine lifecycle retirement (retired/rejected edge, relocation) is unchanged.
- **A restarted engine keeps a cell's `mapping.valid_from` / `valid_until`.** `MatrixStore` now hydrates its current cells read-only from the persisted `matrix_cells` rows on construction (never the full `matrix_cell_versions` history, no writes), so the first write after restart compares against the previous mapping block instead of stamping a fresh `mapping.valid_from`. Changed mapping blocks (status, observability, relation, group) still take the new timestamp.
- **Bounded SQL for cell drill-downs.** `GET /matrix/cells/{row_id}/{reader_id}` no longer reads and decodes the entire append-only history of a cell before slicing the newest 50 `mapping_history` rows and 200 `contradictions`. It now fetches the newest rows with `LIMIT`, counts totals with `COUNT(*)`, scans only narrow contradiction rows, and caches the window (migration 37 adds `idx_cell_versions_cell_id` for the cell's append-order tail and contradiction count). Payload shape, values and totals are identical; heavy cells (8k+ history rows) return in milliseconds instead of seconds.

### Panel — truth and disclosure


- **Debug revision truth (finding 1).** `_debugRevisionState` compares the newest record's `result.event_group_revision` (the revision it was computed for) against the live group revision, falling back to `interpretation_revision` only when `event_group_revision` is absent, so 52/200 live groups no longer show a false "projection has not yet caught up" note. When the newest record's written `result.status` differs from the group's current status, the Stored revisions area now says `The newest stored record wrote status X; the group is now Y.`; the rows are not rewritten.
- **Stale cue per record row (finding 2).** `v3HistoryCard` builds a fresh `Stored record — reader stale` badge for every stored record row instead of reusing one DOM node (which was moved into the last row only).
- **Reader labels for an estimate with zero cells (finding 3).** `deviceEntries` labels the entry's own `source_reader_ids` (not only matrix cell readers), and the device-card raw fallback appends flat `id, id` spans, so a humidifier-shaped estimate renders its reader label and never `[object HTMLSpanElement]`.
- **`ago()` over 24 h (finding 4).** Ages ≥24 h print an explicit UTC calendar date (`YYYY-MM-DD UTC`) from `getUTC*` instead of a locale date; under 24 h keeps relative wording and `<5 s` future / invalid / absent keep `clock` / `—`.
- **Negative residual disclosure (finding 5).** When `measured_w` and `known_contrib_w` are present and known exceeds measured while `residual_w` is null, the Matrix reader drill and grid add `Known contributions exceed the measured reading by X W — residual not reported` without changing any cell values (`mappingBlocksDiffer` / `negativeResidualNote` in `matrix-model.js`).
- **Cell mapping vs mapping history (finding 6).** Both cell-drill branches say when the read-time cell mapping differs from the newest stored `mapping_history` row: `The current cell is the read-time view (it can overlay the latest numeric estimate); the newest stored history row shows the persisted mapping.`
- **Topology hidden-edge breakdown (finding 7).** The collapsed edge summary counts provisional/other over the hidden remainder only (`Show 27 more edges (19 provisional, 8 other) — 35 non-conflicted edges in the live graph`).
- **Tests.** New `tests/unit/test_panel_debug_revisions_dev49.py` and `tests/unit/test_panel_dev49_fixes.py`; updated dev.36/dev.43 Debug pins, the `ago()` UTC date pin in `test_panel_live_1224.py` and the snapshot date comment in `test_panel_dev31_fixes_g1.py`.
- **Pruned prereleases keep their git tags.** The release `prune` job now deletes only the old GitHub Release (`gh release delete <tag> --repo … --yes`), leaving the git tag immutable and installable by tag name; `KEEP_PRERELEASES` stays 10 and the 30-entry Marketplace window still sees only the newest development Releases. Previously `--cleanup-tag` deleted the tag too, so a client holding a stale offer (an HA offline ~29 h still offered `v0.3.0-dev.36`) tried to fetch `hacs.json` at the missing tag and failed with "missing the hacs.json file". A client that still offers an older dev tag can now install it instead.


## Unreleased — dev.48: balance honesty, bounded cell drills, stable placeholder stamps, mapping windows, Events tab and UTC panel copy

Contract **4.5.0** (additive: `CellDetail` gains `mapping_history_total` and `contradictions_total`).

### Engine A — reconciliation read view, matrix totals, reader residual arithmetic

Fix batch from the dev.47 functional-correctness review (Engine A).

- **The `/snapshot` read view no longer fabricates `unknown_w: 0.0`.** When no unknown-load model/estimate exists, `reconciliation.unknown_w` stays `null`; the read view closes `residual_w = main_w - identified_w - group_w` when `unknown_w` is `null` (or `- unknown_w` when present), so the unmodelled gap stays visible in the residual. `balance_error_w` stays `null` while any term is `null`. Raw per-reader `residual_estimates` are untouched.
- **`/matrix.physical_total` folds the same read view as `/snapshot`.** `MappingApiMixin._matrix_current_view` prefers `snapshot_v3()` (falling back to the persisted `_v3_snapshot()`), and its cache key includes `db._write_generation`; the grid total agrees with `/snapshot.reconciliation` (measured + identified + group + unknown (null) + residual).
- **Per-reader residual totals are arithmetic: `measured - known - unknown`.** New shared `reader_residual_from_components` (`mapping/projection.py`) is used by `totals_from_snapshot`, `reader_totals_from_cells`, the reader detail and cell detail, replacing the duplicated derivation in `mapping/service.py`. A negative result (or stale reader) is `null`, never a negative load or fabricated `0.0`; `known_contrib_w` remains the sum of device/component cells (including measured cells).
- **Tests and docs.** Added `tests/unit/test_engine_balance_dev48.py` (failing-first pins for the read-view null unknown, matrix/snapshot total agreement at live-shaped numbers, and the reader residual arithmetic); updated dev.46 balance pins (`test_identified_balance_dev46.py`, `test_z4_residual_and_model_set.py`, `test_matrix_numeric_dev46.py`); documented in `docs/api.md` §3.3, `docs/user_guide.md` §9 and `docs/interface_contracts.md`.

### Engine B — bounded cell drills, placeholder updated_at, mapping valid_from


Contract **4.5.0** (additive: `CellDetail` gains `mapping_history_total` and
`contradictions_total`).

- **Cell drill payload and latency are bounded (dev.47 F4).**
  `GET /matrix/cells/{row}/{reader}` serialized every stored history row
  (dock_mop: 8,267 rows / 12.75 MB / 2.84 s) and every status-change
  contradiction (1,801 entries). `CellDetail.mapping_history` now carries the
  newest 50 rows in chronological order and `contradictions` the newest 200
  entries; the additive totals `mapping_history_total` / `contradictions_total`
  report the full stored counts. Small histories are unchanged, empty details
  stay honest (`[]`, totals `0`), and `MatrixStore.history` / the stored
  `matrix_cell_versions` rows are untouched.
- **Placeholder `updated_at` is deterministic (dev.47 chloe F6).** Known-unplaced
  and not-yet-estimated rows on `/devices` / `/devices/{id}` now take
  `updated_at` from the published snapshot's `computed_at` (falling back to the
  clock only when no snapshot timestamp exists), so list, detail and repeated
  reads agree for one snapshot; real published estimates keep their own stamp.
- **Cell `mapping.valid_from` no longer churns (dev.47 ben F4).**
  `MatrixUpdater.apply` and `MatrixStore.apply_cells` keep the previous
  `mapping.valid_from` / `valid_until` when a recomputed cell's mapping block
  (status, observability, relation type, group) is unchanged; a changed mapping
  block or a new cell takes the new observation time, and
  `timestamps.updated_at` still moves with each write.

### Panel — Events tab, UTC timestamps, stale history cue, totals labels, edge wording, freshness

- **Events is a primary navigation tab (`#/events`).** New flat ES module `addon/ui/view-events.js` renders the newest 200 event groups returned by `GET /events`: clickable status count tiles for all five lifecycle states (unresolved, confirmed, detected, provisional, revised, zero counts included) plus All, a plain text search matching a raw group id or any sub-event/entity/reader-delta string, newest-first rows (`opened_at`) with plain `Group N` labels (raw group id hidden behind the Raw IDs switch), revision, `statusBadge`, explicit UTC opened/closed stamps (`—` when open), sub-event and reader-delta counts, and an *Open trace* link to `#/debug?group=<id>`. The first 50 rows paint directly with a `Showing latest 50 of N` hint and a disclosure for the rest while all 200 stay filterable; a filter that matches nothing offers to clear itself, and the exact empty-state copy is kept. A fetch failure goes through core's error state, never a silent empty list. Wired in `index.html` (after Devices), `core.js`, `slots.js` and `main.js`; not behind Advanced; `#/events` keeps the pinned `{view, deviceId: null}` route shape and a `#/events?status=&q=` deep link seeds the filter.
- **Fully empty export coverage note.** `exportCoverageNote` now says `no stored inference results, learning observations or model versions are in this export yet.` when all three keys are present and empty arrays; a partial export keeps the existing `no stored inference results are in this export yet; it includes N learning observations and M model versions.` and an export that simply omits the learning keys keeps its empty note.
- **Stale-plug history rows keep their rows and carry a cue.** When the reader is stale (`m.stale === true`), every stored record row in Mapping & model history shows `Stored record — reader stale` beside its status badge and a caption above the table says these saved records are history, not a fresh reading. Fresh readers keep the original copy.
- **Every panel timestamp is explicit UTC.** `clock()` prints `HH:MM:SS UTC` (24 h UTC regardless of the browser's locale) and the device `_stamp` prints `YYYY-MM-DD HH:MM:SS UTC`; the Events opened/closed stamps use the same full UTC form. `ago()` keeps its relative wording. Pinned under `TZ=America/Chicago`.
- **Matrix view stamp and totals hints.** The Mapping matrix card prints `Matrix view generated at YYYY-MM-DD HH:MM:SS UTC` from `physical_total`'s payload `generated_at` (raw ISO value in the title), Total's hint reads `Physical total (= mains: identified + residual)` and Residual's hint reads `Main − identified − group (− unknown when known) — same view as Reconciliation`; absent values still print `—`.
- **Overview Matrix summary no longer claims "Same figures as Reconciliation" unconditionally.** It compares the matrix totals (measured + identified, group, unknown, residual and total, nulls treated as absent, 0.01 W tolerance) against the snapshot reconciliation and says `Total, group and residual match Reconciliation; the identified figure here excludes directly measured loads (reported separately as Measured).` only when they agree; when they disagree it says so and names the matrix `generated_at` stamp and the snapshot stamp so each read keeps its own provenance. The foot lines are unchanged.
- **Topology edge wording and version history column.** The collapsed edge summary now reads `N non-conflicted edges in the live graph` instead of `N in force`, and the version history table column is `Edge ids in this version` with a foot note that the edge count is the ids recorded on that version while the live graph also carries provisional and conflicted evidence edges.
- **Stale-numeric freshness clause.** A permanently confirmed numeric device estimate older than 24 h appends `(N day(s) ago — stored estimate, not refreshed by current readings)` to the hero's confirmed-record line; `numericFreshness(confirmed_at, now)` is exported for tests (23 h → no clause, 25 h → 1 day, 3 days → 3 days).
- **No double punctuation in reason notes.** `_trimStop` trims a trailing `.`/`;` before the placeholder history note and the newest-event evidence line join their own punctuation, so a `shared_ct_mapping_unconfirmed` reason no longer yields `confirmed yet.;`.
- **Docs/tests.** `docs/user_guide.md` §0.5 names the Events tab, puts Matrix with the primary tabs and states the panel timestamps are UTC; `tests/unit/test_panel_events_dev48.py` covers every item; `tests/unit/test_panel.py` nav pins include Events.

## Unreleased — dev.47: read-view balance closes even when no hydration merge occurs (dev.46 follow-up)

- **`snapshot_v3` always reconciles the read view against mains.** dev.46 closed `residual_w = main_w - identified_w - group_w - unknown_w` only on the hydration path, so the live read still published `main 2712.28 - identified 373.175 - residual 2114.953 = 224.15 W` (root residuals excluding a nested child residual). The read view now closes in every case while leaving raw per-reader `residual_estimates` untouched and the assembler publish semantics (root residual) unchanged; `tests/integration/test_z4_residual_and_model_set.py` read-view pins updated to the closed value (`balance_error_w 0.0`).

## Unreleased — dev.46: identified_w balance + stale measured plugs + matrix numeric cells + panel story coherence + read-path stalls

Fix batch from the dev.45 functional-correctness review (`specs/iteration-1/user-sim-findings-func-dev45.md`). Contract stays 4.4.0 — no schema change; one additive `unavailable_reason` string.

- **`snapshot.reconciliation.identified_w` counts every published non-stale numeric estimate (dev.45 F2 MAJOR).** Hydrated stored estimates (live humidifier 116.6715 W, air_handler 137.141 W) are published by the snapshot read view, but the persisted reconciliation was computed before hydration and omitted them (120.0625 W instead of 351.63 W without the stale plug), leaving `main - identified - residual` at −110.42 W. The read view now recomputes `identified_w`/`group_w` from the final published device/group set and closes `residual_w = main_w − identified_w − group_w − unknown_w` when unknown is known; assembler publishes also recompute identified/group and the root residual from the same final sets.
- **A MEASURED estimate from a stale/missing reader is no longer Confirmed watts (dev.45 stale plug `8cca` 0.6 W).** When the reader is in `stale_sources` or has a non-live quality status (`bad`/`degraded`/`stale`/`missing`), a `measured`/`direct_reading` estimate is published on `/snapshot`, `/devices` and `/devices/{id}` as an honest UNKNOWN row (`point_w: null`, non-negativity bounds, `insufficient_evidence`, method `none`, additive `unavailable_reason: "stale_reader_measurement"`), not counted in `identified_w`. Applied to both the assembler and the dev.45 stored-estimate override path (`_override_placeholder`/`_confirmed_stored_estimates`), so an old confirmed measured record for a now-stale reader does not resurface. Fresh measured plugs (including fresh 0.0 W) stay measured/identified; estimated (model/delta) lights whose source reader is stale are left as estimated, since they are not direct reader claims.

- **Matrix cells carry confirmed numeric estimates (dev.45 MAJOR).** `mapping/projection.py` now emits a confirmed numeric `DeviceEstimate` on its source-reader cell even under a provisional/candidate mapping (mapping stays honest: `provisional`, observability `inferred`, recomputed visual), never on group/placeholder/ancestor rows and keeping E3 bounds honesty for non-numeric cells. The read layer overlays the current snapshot's confirmed numerics onto old-version/stale-neutralised cells in grid, cell, reader and row drills (re-stamping provenance to the active topology/mapping versions; history stays raw, historical `at=` untouched).
- **Matrix grid and drills share one current view.** `MappingApiMixin` caches a deep-copied snapshot + frozen clock in `db._matrix_view_cache` keyed on snapshot id/computed_at + active versions + cell/reset generation, invalidated on cell write/remove, reset and snapshot publish, so grid totals and reader/cell/row drills agree within a generation.
- **Panel numeric story coherence (dev.45 F2/F3/panel).** Device hero and list cards describe the confirmed stored numeric estimate ("Confirmed numeric estimate — from the confirmed stored record at …") and list the newest event as a separate line; learned-model hint no longer says "no device estimate yet" beside a numeric; stale plug reads "Reader stale — missing_sample…" with no Confirmed/Direct badge; topology rows with null actor/change event read "Structural inference update"; export coverage note keys on empty `inference_results`; model-version honesty; events status drift + Events navigation; old version triples labelled.

- **`/diagnostics` no longer blocks the event loop and no longer rescans the
  database file.**  `quality` and `diagnostics` routes run the facade call off
  loop via `asyncio.to_thread`; `EngineCore.diagnostics` reuses the startup
  `verify_integrity` report (`_cached_integrity_report`) instead of running a
  second whole-file `PRAGMA integrity_check`/`quick_check`; storage health scans
  every registered table on one pooled read-only `database._reader()`
  connection (falling back to `_locked_table_health` when no reader is
  available) rather than holding the writer lock across the scan.  Direct
  `collect_diagnostics` callers without a core still run the integrity probe
  once and get identical payload shapes.
- **`/devices/{id}` (toilet-shaped 40k-record / 200-subject DB) decodes only
  what the read layer uses.**  `EvidenceRepository.subject_entries_newest_first`
  builds one full entry for the newest row plus only the first qualifying
  confirmed numeric row newest-first (`_row_is_confirmed_numeric` tests skipped
  rows without building entries), and `_known_unplaced_estimates` calls
  `_unplaced_devices(include_toggles=False)` so `/devices` stops running one HA
  event query per unplaced device (the explicit `_unplaced_devices()` listing
  still carries `recent_toggles` for `panel_tree`).
- **Matrix cell drills cache decoded history and the built `MatrixService`.**
  `SqliteCellSource.history` memoises decoded cells keyed by
  `(row_id, reader_id, row_kind, _matrix_cell_generation, _reset_generation)`
  (bounded to 64 entries), and `MappingApiMixin._matrix_service` reuses the
  built service/trees/placement set.  `MappingRepository.upsert_cells` /
  `remove_cells` bump the cell generation and clear both caches through
  `_note_cell_write`; `Database.reset` bumps the generation and clears them
  too; mapping-version changes and a reset enter the cell-history cache key,
  so a version change or reset never serves stale decoded history.
- **Tests:** `tests/unit/test_readpath_perf_dev46.py` pins bounded query and
  entry-build counts, the off-loop route dispatch, `/health` staying
  responsive while `/diagnostics` runs, cached-integrity reuse, lock-free
  storage health, and cache invalidation on cell write/remove, mapping
  version and reset.


## Unreleased — dev.45: confirmed numeric estimates surface past newer placeholders, indexed subject record lookup + off-loop reads, reason agreement, confirm-round panel fixes (dev.44 confirm round, items 261/266)

Fix batch from the dev.44 functional-correctness confirmation round (amara,
ben, chloe, dev reports; `specs/iteration-1/user-sim-findings-func-dev44.md`).
Contract stays 4.4.0 — no schema change; one derived table migration (v036).

- **Confirmed numeric estimates surface even behind newer non-numeric rows
  (dev.44 E2 not landed; chloe F1/F4, ben F1 BLOCKER, amara F3, dev F2).** The
  read layer now finds a subject's newest confirmed numeric stored record
  beyond the newest-20 window (shower 21.644 W, toilet 6.8875 W, air_handler
  137.141 W behind 138 newer placeholders, vanity 80.93 W, theater 9.90 W,
  strip 0.0 W in the live DB) and replaces an honest placeholder row
  (`shared_ct_mapping_unconfirmed`, `not_yet_estimated`,
  `negative_transition_published_as_unknown`, `negative_estimate`,
  `off_transition_identified`, `multi_light_scene`) in place on `/devices`,
  `/devices/{id}`, `/snapshot.device_estimates` and assembler carry-forward.
  A plain UNKNOWN row for a stale/missing reader is never replaced (AT-17
  regression test); provisional / reasoned numeric rows never surface.
- **Read-path latency regression fixed (live `/devices` 19–32 s, `/health`
  8–36 s).** New migration **v036** adds the derived
  `event_inference_record_subjects(record_id, subject_id, created_at)` join
  table (PK `(record_id, subject_id)`, index `(subject_id, created_at DESC)`,
  backfilled idempotently, maintained by `put_record` and pruned with its
  parent record); `device_records_from_v3` reads the subject index (fallback to
  the JSON1 scan when the table is absent). Confirmed-estimate and reason maps
  are computed once per database generation and cached. `GET /devices`,
  `GET /devices/{id}`, `GET /snapshot` and the `/matrix` facade calls now run
  in a worker thread (`asyncio.to_thread`) so `/health` is never blocked
  behind them.
- **One reason story per device (vanity/theater V1).** Snapshot placeholder
  rows carry the newest stored record's reason when that reason is newer than
  the published row; `/devices`, `/devices/{id}`, `/snapshot` and the records
  read layer agree (vanity `off_transition_identified` + `decrease_w 72.131`
  vs the stale `negative_transition_published_as_unknown`).
- **Panel (dev.44 confirm round).** Vanity/device hero, Estimate card,
  Why-this-number and next-step follow the newest stored
  `off_transition_identified` record when it refines a stale placeholder
  reason (no more "Switched off" beside "Identified OFF — 72.1 W decrease").
  Device record links to groups outside the newest-200 events
  (`#/debug?group=…`) fetch that group's detail with a notice instead of
  silently showing another group. Device cards and Debug records table use
  scene wording for scene rows. Overview no longer mixes snapshot mains with
  matrix meter totals from another instant (snapshot breakdown from snapshot
  reader measurements; matrix totals labelled "Matrix view at …").
  Diagnostics header reflects degraded/reconnecting state from the
  diagnostics payload. Matrix counter keeps readers/cells counts.

## Unreleased — dev.44: shared-reader OFF guard + noise floor, confirmed estimate visibility, auto_placement opt-in at runtime, panel scene-first hero + Debug refs (items 254–257 findings E1–E5, P1–P3)

Fix batch from the dev.43 functional-correctness confirmation round (amara,
ben, chloe, dev reports). Contract stays 4.4.0 — additive values/behaviour
only; no schema change.

- **One noisy shared-CT step can no longer be published as two identified
  OFFs (amara F1, dev #1, MAJOR).** `negative_records.is_scene_estimates` now
  also treats a stored result as a shared step when two or more distinct
  `subject_id`s each carry a negative `point_w` on the same `source_reader_ids`
  reader, regardless of whether `ha_event` refs exist (the dev.43
  `grp-a2863878a479759e` −0.116 W vanity/theater case had only `observation`
  refs). A measured `off_transition_identified` decrease must now also clear
  `OFF_TRANSITION_MIN_DECREASE_W = 1.0 W`, `OFF_TRANSITION_MIN_LEVEL_FRACTION
  = 0.10` of the subject's known/learned ON level when known, and
  `OFF_TRANSITION_MIN_SIGMA_MULTIPLE = 3.0` times the reader step sigma when
  known (unknown level/sigma skip only their own guard; the absolute floor and
  shared-reader rule always apply). A single-light OFF like the toilet
  6.899 W vs learned 9.7 W stays identified; debug event traces pass the same
  levels/sigmas so records and events agree.
- **`/devices` reason matches the newest stored record for
  `negative_transition_published_as_unknown` (amara F2, chloe F2, dev #2).**
  `snapshot.CONCRETE_RECORD_REASONS` adds that additive string so list and
  detail rows reuse the newest record reason instead of `not_yet_estimated` /
  stale `multi_light_scene`.
- **Confirmed stored estimates are published, not hidden (chloe F1, ben F1,
  dev S7).** A confirmed positive stored estimate (the shower 21.644 W record
  `rec-7766efef9d8c`) and zero-watt measured plugs now surface as numeric
  `DeviceEstimate` rows on `/devices`, `/devices/{id}`, `/snapshot` and matrix
  current-view cells; `SnapshotAssembler` carries confirmed stored estimates
  across a restart (`_current = None` no longer drops them); matrix
  current-view cells clear stale point-only bounds/identifiability when no
  point exists.
- **Runtime `auto_placement` honours the stored opt-in (ben F2, MAJOR).**
  `_maybe_adopt_clean_single_toggle_placement` / `_offer_step_to_grouping`
  now check `config.auto_placement` (default false) before writing any
  `auto_placement` candidate mapping edge, and reject noisy multi-reader /
  automation-attribute groups even when enabled; `map-364`'s pre-install
  shower→`refoss_sub_panel_bar_fridge_1` candidate edge came from this path.
- **Panel device hero scene-first + Debug evidence refs (amara F3, ben F5).**
  Strip scene page hero/Estimate/next-step all read as a scene (no "Stored
  negative reading" under the scene next-step); `negative_transition_published_as_unknown`
  with a scene newest record stays scene-first; Debug device/group estimate
  tables render evidence refs as DOM nodes (no `[object HTMLSpanElement]`).
  `Older versions` badge already version-conditional; no-matrix-cell copy
  unchanged.

## dev.43 — own-output leak fix (safe suffix + mid-run registry refresh), concrete /devices reasons + scene siblings, stale matrix drills, panel honesty round 3 (items 224, 242, 243) own-output leak fix (safe suffix + mid-run registry refresh), concrete /devices reasons + scene siblings, stale matrix drills, panel honesty round 3 (items 224, 242, 243)

Fix batch from the dev.42 functional-correctness confirmation round (ben F1–F7,
amara/ chloe/ dev findings). Contract stays 4.4.0 — only existing additive
values/flags; no schema change.

- **WattMosaic's own output entities can no longer leak into HA events (ben F1,
  MAJOR).** `is_own_output_entity_id` / `OWN_ENTITY_SAFE_SUFFIXES` in
  `ingestion/normalize.py` (reused by `inference/orchestrator.py`
  `_is_own_ha_entity`) recognises slug-named per-load output without registry
  metadata — `sensor.<slug>_{estimate_status,identifiability,measurement_source,
  evidence_tier,model_validity,data_quality,confidence,operating_stage,
  last_inference,sample_count,source,tier}(_N)?` and
  `binary_sensor.<slug>_running_running(_N)?` — while `_power`, `_energy` and
  bare `_running` stay excluded (real `binary_sensor.file_editor_running`,
  `sensor.kettle_plug_power`, etc.). `HASource` refreshes the entity registry
  mid-run (single-flight background task, deferred replay, 2 s min interval,
  teardown/stop cancellation, failures swallowed) so an entity created after
  `_prime` (e.g. `sensor.<slug>_power` from the integration) is skipped rather
  than ingested; known entities never trigger a refresh. Fixes live group
  `grp-95d60fd2355d70c2` (confirmed from own events only).
- **`/devices` placeholder rows name the newest stored record's concrete
  reason, and every scene member row is flagged (bench findings 2/3, amara
  F1).** Placeholder rows reuse `off_transition_identified`,
  `shared_ct_mapping_unconfirmed`, `negative_estimate` or `multi_light_scene`
  from the subject's newest record (else `not_yet_estimated`), still
  `point_w: null`, bounds `0..null`, unknown/insufficient evidence, no schema
  field. `_device_record_entry` sets flat `is_scene_estimate: true` on every
  unknown-level member record of a scene result (negative strip row and its
  `shared_ct_mapping_unconfirmed` siblings); stored estimates untouched.
- **Panel device page honesty (amara F2–F4, ben findings 2/3/5/6).** Scene
  siblings (flat flag or `multi_light_scene`) read as a scene on cards, hero,
  Estimate/Why, next-step and history (scene step before the shared-mapping
  step; plain shared-mapping rows keep dev.42 wording). Learned-model hint
  names the active-level MAD, sample count and learned OFF step when published
  (`about 9.70 W when on ± 0.22 W MAD, 3 readings; learned OFF step about
  9.75 W (7 changes)`), keeping the mapping blocker sentence and legacy
  wording when fields are absent. History rows computed on older
  topology/mapping versions carry an "Older versions" badge (versions in
  title).
- **Matrix reader/row drills consume the stamped detail endpoints (dev F3,
  239B).** `fetchReaderDetail`/`fetchRowDetail` in `view-matrix.js` fetch
  `/matrix/readers/{id}` and `/matrix/rows/{id}` for clicked and deep-linked
  drills (shared token, hidden-host guard, 404/error leaves the local card);
  `matrixReaderDrill`/`matrixRowDrill` take an optional detail arg and render
  fresh totals/cells with `Stamped <generated_at> · Topology vN / Mapping vN /
  Model …`. Debug revision notice for stored revision newer than the live group
  is neutral timing wording instead of "ahead".
- **Topology residual churn coalesced (item 224).** `_propose_version` retains
  inferred transitions suppressed inside the 900 s debounce and publishes once
  at debounce expiry, clearing pending on revert; live check pending release.

## Unreleased — dev.42: binary_sensor clean-path honesty, panel scene/OFF/mapping copy round 2, matrix detail snapshot stamps, event-evidence topology version (items 238, 239)

Fix batch from the dev.41 functional-correctness confirmation round. Contract
4.4.0 (additive: `ReaderDetail`/`RowDetail` gain optional `generated_at` and
`versions`).

- **A `binary_sensor` running-state toggle never enters the clean
  single-candidate numeric path or earns an auto_placement edge (item 239).**
  `_clean_single_behavioural_candidate` in `inference/orchestrator.py` rejects a
  lone `binary_sensor.*` HA event after the single-behavioural gate, so the
  air-handler shape (`binary_sensor.upper_floor_air_handler_running`, candidate
  `auto_placement` edge on `upper_floor_furance`) stays honest UNKNOWN with
  `shared_ct_mapping_unconfirmed` and produces no learning observation; the
  clean light/switch/humidifier candidate path (item 221 slice B) keeps its
  numeric point. `_maybe_adopt_clean_single_toggle_placement` in
  `core/runtime.py` also skips `binary_sensor` toggles so they never create
  candidate edges; a concurrent `binary_sensor` change still blocks a clean
  light toggle through the behavioural-count rule. Existing map-362 edge and
  historical records stay (append-only).
- **Matrix drill-downs carry the same snapshot stamps as `/matrix` (item 239).**
  `ReaderDetail` and `RowDetail` add `generated_at` and `versions`
  (`VersionTriple`) populated from the same snapshot/version info as
  `/matrix` (placeholder fallback from a view cell for empty readers), reader
  totals use `column_reader_ids` so `/matrix/readers/{id}` agrees with
  `/matrix` `reader_totals` for every reader; contract 4.4.0, schemas and docs
  pins regenerated.
- **Event evidence stamps the active topology version (item 239).**
  `_on_reading_event` passes `version_service.current().topology_version_id`
  to `window_collector.on_detected` (degrading to the collector default when
  no version service exists) instead of writing `topo-0`; existing historical
  `topo-0` evidence rows are kept.
- **Panel copy round 2 (item 238).** A multi-light scene record
  (`negative_estimate` + `is_scene_estimate: true`) reads as a scene on the
  device hero, Estimate card, next-step and "Why this number" ("unknown
  (several loads changed together in one scene — the step stays shared)"), not
  as one stored negative reading; plain non-scene stored-negative rows keep
  their wording. A concrete record reason (identified OFF, scene, mapping
  blocker) no longer sits beside the generic "Not yet estimated — this load is
  placed on the active topology…" line. `/devices` cards name the mapping
  blocker ("not yet an estimate (shared circuit mapping is not confirmed
  yet)") and learned-model hints say "mapping not confirmed yet" / "no device
  estimate yet; mapping confirmed" instead of "wait for learning"; a
  learned-model load on a confirmed mapping with unidentifiable neighbours says
  the mapping is confirmed and the engine still has to tell it apart. Topology
  version history uses neutral labels ("Automatic" / "Automated update") unless
  a change event or real creator/summary exists; the records-table Reason
  prefers a concrete `shared_ct_mapping_unconfirmed` over "Window Closed".
- **Capture script `specs/iteration-1/capture_ui_dev43.py`** saves
  `/devices/{id}/recent-events` for all devices and additionally captures the
  newest confirmed/revised event details (operator-only; not run against live
  by the worker).

## Unreleased — dev.41: full device inventory, runtime auto-placement for unmapped lights, leg-unidentified tree node drawn once, panel copy honesty, topology churn, disjoint grouping evidence (items 221 slice B, 224, 229, 230, 231, 233)

Fix batch from the dev.40 functional-correctness confirmation round. Contract stays 4.3.0.

- **A clean single-light toggle of an unmapped linked light gets placed at
  runtime (item 221, slice B).** `_maybe_adopt_clean_single_toggle_placement`
  in `core/runtime.py` (called from `_offer_step_to_grouping`) accepts a clean
  single-toggle unmapped light, validates it against the unique branch reader
  and applies only that subject via `_apply_auto_placement_mapping(...,
  only_subject=...)`, producing a CANDIDATE `auto_placement` edge on the
  unique branch reader (never the mains row, never a panel feed). Promotion
  closes the in-flight group under the old triple and `GroupingEngine.
  adopt_preformed` forms a fresh group under the new triple and publishes the
  numeric point. Multi-light scenes get no edge and no point, gym panel_feed
  stays unplaced, confirmed user edges are untouched. Event-driven: the next
  qualifying toggle triggers placement (no retroactive backfill).
- **Published topology versions never drop a live established parent, and a
  structural parent beats a provisional rival (item 224 follow-up).**
  `_settle` keeps a retained structural parent over a provisional rival, and
  `_propose_version` retains active inferred parents whose ledger edge is still
  live and not conflicted; when the retained edge set equals the active version
  no version is published. Fixes live 1875 -> 1876 dropping the garage parent
  while its edge stayed live (0 configuration events, 0 mapping versions).
- **Every known load is listed in `GET /devices` (item 229).** The API returns
  the full non-retired inventory: published estimates, then known-unplaced
  loads (`unavailable_reason: unplaced_no_mapping_edge`, unchanged), then placed
  loads with no published estimate as honest read-layer rows
  (`unavailable_reason: not_yet_estimated`, `point_w: null`, non-negativity
  bounds `0..null`, unknown/insufficient evidence, method none, empty
  confidence and evidence). No `subject_id` repeats, retired subjects are
  excluded, and `GET /devices/{id}` returns 200 for every `/devices` row (only
  unknown ids stay 404). Placeholders live only in the `/devices` read layer;
  `/snapshot`, `/matrix` and `/topology/tree` shapes are unchanged.
- **Devices panel counts reconcile with the API list.** The Devices stat shows
  the full row count with a placed/unplaced split (live: `38 loads · 20 placed
  · 18 unplaced`); the "Not yet estimated" hint splits the 19 placed loads
  awaiting an estimate from the 18 not placed yet. Placed-not-yet-estimated
  cards and detail explain "placed on the active topology, but the engine has
  not published a power estimate for it yet" with a wait-for-learning next
  step, and placed zero-cell rows say "No matrix cell yet" instead of claiming
  they are not placed.
- **A leg-unidentified 240 V reader is drawn once with an explicit leg chip
  (item 230).** A `both_legs` placement nests under one deterministic primary
  leg (the candidate not itself nested under another candidate leg, else the
  sorted first; live `[L2, sub_l1]` -> L2) with node id `reader:<id>` (no
  `@parent` suffix) and a chip "240 V, leg not identifiable — either <parent A>
  or <parent B>" in plain labels (no raw ids). The duplicate device node is
  gone: 39 device nodes -> 38 for 38 unique devices; `placement_nests` stays
  true for `both_legs` (items 222/219 hold) and the reader is not listed under
  Unplaced measurements.
- **Panel copy honesty (items 233).** A shared-circuit load with an unconfirmed
  mapping names the real blocker ("shares a circuit ... mapping is not
  confirmed yet", open Topology) instead of "wait for learning", even when a
  learned model exists; the status banner separates current-run activity
  (`samples_seen`) from all-time stored learning counts; multi-light scene rows
  on the device page use the scene wording via the additive read-layer
  `is_scene_estimate` flag instead of "Negative stored reading"; a mapped load
  with no matrix cell says "No matrix cell yet" instead of "Not placed on a
  circuit yet"; the Topology header shows the real placed count (`20 placed of
  38`), always fetches `/topology/versions` and renders a bounded version
  history with plain provenance (change event / "automatic, evidence changed").
  Optional Soffit South look-alike pair and `#/debug?group=` deep link remain
  open.
- **Grouping evidence is disjoint across groups (item 231).** A contended
  reader step no longer gets copied as a sub-event into every contending
  group: at most one owner per `reader_step` evidence id, the other group gets
  the existing ambiguity treatment without a synthetic id copy. A primed step
  followed by a later finalized step of the same reader supersedes it in the
  group's deltas (`_primed_supersession`, no ambiguous collapse); `_revise`
  never copies an id owned by another live group; `adopt_preformed` releases
  the pre-promotion group sharing the same HA event and never steals steps
  from unrelated live groups (`StepMatcher.release_evidence`). Fixes the live
  dev.40 shapes (`sub_l1` +91.766 primed vs -95.165 final in one group; 19
  ids shared across 16 groups).

## Unreleased — dev.40: dev.39 live-verify regressions (items 222, 223, 224) and known-unplaced devices (item 221, slice A)

Fix batch from the dev.39 live verification. Contract stays 4.3.0.

- **Low-confidence placements never nest a mains root (item 222).** One
  shared confidence rule (`placement_nests`: structural, high band, medium
  band with rounded score >= 0.05, or both_legs; low/low_confidence never
  nests) is used by `placed_child_readers`, the placement-tree roots and the
  panel Overview Included meters. The stale candidate edge
  `refoss_main_panel_kitchen_plug_ct2 -> refoss_main_panel_l2` (score 0.0)
  no longer drops the main L2 feed leg from `main_w`/`residual_w` (live
  regression: main_w 9 784.784 = L1 only vs L1+L2 17 995.743).
- **Historical multi-light scene rows stay `negative_estimate` (item 223).**
  Read-time scene detection (`is_scene_estimates`, a result citing >= 2
  behavioural HA events) prevents a stored scene negative row (7-light
  `grp-0ebd1258be9d4513`, hallway strip -170.408 W) from being over-read as
  `off_transition_identified`; the single-light toilet OFF still reads as an
  identified OFF on both `/events/{gid}` and `/devices/{id}/records`.
- **Residual topology churn stopped (item 224).** `_settle` stage 1 never
  promotes a provisional rival to structural while the child already has a
  retained structural parent, and `_ambiguous_children` requires equal
  lifecycle standing, so the garage_plug structural `sub_l2` parent beats the
  provisional `main_l1` rival without flipping versions on unchanged evidence.
- **Known-unplaced devices are reported honestly (item 221, slice A).**
  Linked Home Assistant loads with no in-force mapping edge are counted in
  `stats.unplaced_devices` and resolve in `/devices` and `/devices/{id}` as a
  known-unplaced estimate (`unavailable_reason: unplaced_no_mapping_edge`,
  no watts) with recent HA toggles via `GET /devices/{id}/recent-events`; the
  Devices list/detail show them instead of a 404.

## Unreleased — dev.39: multi-light scene honesty, identified single-light OFF, observation dedupe, residual topology churn (items 212, 213, 214, 216)

Fix batch from the dev.38 functional-correctness confirmation round and the
natural light-toggle evidence in the 06:16Z payload. Contract stays 4.3.0.

- **Multi-light scenes never assign a shared-CT step to one toggled light
  (item 212).** When a group has two or more distinct linked toggled device
  subjects (`_multi_behavioural_scene`), the clean single-light path is
  suppressed and the step is not given to one device on the strength of its
  mapping edge alone; confirmed blocked subjects report
  `unavailable_reason: multi_light_scene` (point null, unknown,
  insufficient evidence, method none), candidate subjects keep
  `shared_ct_mapping_unconfirmed`, group estimates and learning observations
  are not fabricated. Only a group whose lights each have their own distinct
  direct reader stays numeric. Panel labels explain `multi_light_scene`.
- **A clean measured single-light OFF is identified honestly (item 213).**
  Stored signed OFF steps (e.g. toilet OFF −9.9945 W, `grp-ace019660b4c69e7`)
  now read with `unavailable_reason: off_transition_identified` plus additive
  `transition: off`, `transition_identifiable: true`, `decrease_w`
  (positive magnitude), `transition_method` and stored
  `transition_confidence`; the power level stays non-negative
  (`point_w: null`, bounds 0..null, non-negativity, empty level confidence).
  Unverifiable or sign-conflicting negative rows stay `negative_estimate`.
  Device, Events, Debug and Help copy explain an identified OFF.
- **One learning observation per event group and subject (item 214).**
  `put_observation` enforces at most one runtime row per
  `(subject_kind, subject_id, event_group_ref.id)`: equivalent content is a
  no-op, a changed revision replaces the row in place, different groups stay
  separate; duplicate confirmations no longer re-queue or promote a second
  model version. Pre-existing duplicates are untouched.
- **Multi-light scenes keep provenance, group sums and unknown load (item 220).**
  Scene-blocked subjects re-enter the solve/analyzer and are then post-processed
  to null points, so HB17/accuracy_v3 contracts hold: provenance names the
  scene readers (`source_reader_ids`), a history-backed co-toggle pair on one
  shared CT publishes its GROUP_IDENTIFIABLE sum (members stay null), and the
  HB17 fridge unknown load is counted once. The live 7-light scene still has no
  group sum, no point and no learning observation.
- **Mains total excludes nested readers everywhere (item 219).** One shared
  root definition (`root_readers_with_placements`): a reader placed as a child
  in the active topology tree is never added to `main_w`/reconciliation, and
  the Overview "Included meters" list uses the same placement-aware rule
  (nested readers move to the "Nested readers" note). Live-shaped case:
  main_w 13 877.522 -> 13 608.927 W (L1+L2).
- **Unmapped pot lights: placement rules pinned (item 215).** The planning
  tests pin great-room placement on `lights_ct2` (never the main `l2` row) and
  the main-row refusal for gym; the live runtime path (automatic candidate
  placement for a clean single-light toggle of an unmapped linked light, and
  honest unplaced-device accounting instead of "Device not found") is the
  follow-up item 221.
- **Residual inferred-edge churn stopped (item 216, item 197 residual).**
  `resolve()` receives rolling health and uses E4 mirror asymmetry as a
  decisive tie-break in `score_of` / `_disagreement` / `_ambiguous_parent` /
  `_structural_ok`; structural confirmation is refused when the recent
  conflict ratio is ≥ 0.10 or health is degraded/broken. The garage_plug
  main_l1↔sub_l2 flip and the degraded bidet structural addition no longer
  version with zero configuration events; real changes still version.

## Unreleased — dev.38: single-light onset envelope, topology hysteresis, rebind-confirmed records, negative-record honesty, panel records (items 196, 197, 202, 203, 204, 206, 207)

Fix batch from the dev.37 functional-correctness review and the live
single-light toggle re-test. Contract stays 4.3.0. Stored rows stay
immutable; negative-watt quirks are reinterpreted at read time.

- **Step closeness uses the P3 onset envelope (item 196).** A reader step and
  an HA toggle belong together when the step falls within the toggle's
  measured onset envelope (half-open, one cadence), not a fixed window; the
  narrow-envelope rule stays for 3+ rapid toggles. The single-light path
  claims the right step for the right toggle.
- **Inferred topology flips are debounced with hysteresis (item 197).**
  Structural-unconfirm needs a 0.05 fit margin and every inferred transition
  (including structural → provisional removals) debounces before a new
  topology version, so the active topology no longer churns every 2–5 min
  with no configuration change.
- **Rebind-closed CONFIRMED groups reach inference (item 202).**
  `_refresh_grouping_versions` now delivers CONFIRMED closes returned by
  `grouping.rebind()` through `on_group_ready` (same path as `tick_groups`);
  UNRESOLVED closes stay single-delivered via `on_ha_group`. Confirmed groups
  get a `confirmed` / `window_closed` record and learning observations can
  resume instead of stalling behind `provisional`/`initial` records.
- **Stored negative device watts shown as honest unknown (item 204).**
  Pre-dev.37 records that stored a negative consumer point (e.g. vanity
  −72.104 W) are reinterpreted at read time in `/devices/{id}/records`,
  `/events/{id}` and `/export`: point null, bounds 0..unknown
  (`basis: non_negativity`), `insufficient_evidence`, `unavailable_reason:
  negative_estimate`, method none; reader residuals and raw `result_json`
  untouched; positive/zero estimates unchanged.
- **One reader delta per group (item 206).** Every grouping build path
  (`form_groups`, `_update_deltas`, `_append_delta`) collapses a reader to at
  most one delta; identical step re-deliveries dedupe, two distinct
  unresolved steps become one `delta_w: null` / `missing` entry with
  `ambiguous_step`.
- **Device page shows newest records + panel honesty minors (items 203, 207).**
  Inference records and history render newest-first, capped at 12 with an
  honest "Showing the latest 12 of N interpretation records" note; directly
  measured plug copy matches its record table; Quality footer is
  order-neutral; Diagnostics names the empty aligner buffer when channels are
  audited; cell drill caps reason/contradiction lists at 5 with "… and N
  more" and the published totals.

## Unreleased — dev.37: step-claim race, off-tree rows, direct-measured plug, API honesty minors (items 189–191, 193)

Third batch from the dev.36 functional-correctness review and the live
single-light toggle re-test. Contract stays 4.3.0.

- **Reader step can no longer be claimed by an unrelated attribute-only group
  (item 193).** While a churn-only group (no genuine behavioural HA state
  change) sits open, a fresh reader step is no longer attached to it as
  `late_data`; the step stays available for the real device toggle that
  follows (e.g. a light whose CT step lands seconds before its HA state
  event), so the single-light path confirms a numeric watt value instead of
  revising the churn group.
- **Off-tree devices are neutralised at read time (item 190).** Matrix cells
  and device/component rows whose device is not in the active topology tree
  publish no estimate, bounds or `identifiable` state (measurement_status
  `unknown`) and are labelled "Not in the active topology"; Devices/Overview
  counts follow the active topology (20 of 38 placed on dev.15 data);
  `reader_totals` includes every topology column leaf (45, including 4
  `vec_*` leaves with null vectors) and the matrix drill fetches
  `/topology/tree` tolerantly.
- **Directly-measured plug agrees across every surface (item 189).** A
  single-subject direct reading keeps `identifiable` confidence 1.0 and its
  matrix cell shows the measured 0.0 W with 0.0..0.0 bounds; fresh direct
  readings are re-published under the active triple after a real
  topology/mapping/model-set change (serialised publish, relocated mapping
  edge confirmed before promotion).
- **API honesty minors (item 191).** `/matrix` `physical_total` agrees with
  the published reconciliation; `stale_sources` lists one entry per reader;
  `/diagnostics` carries the same `learning` block as `/status`; new
  read-only `GET /api/v1/mapping` summary (`active_version_id`, `edge_count`,
  `lifecycle_counts`, `observability_counts`, `recent_versions`); Overview
  shows "Not live — last known snapshot …" for Main power when HA is down and
  the Matrix reader drawer notes nested-child residuals.

## Unreleased — dev.36: single-device disaggregation + functional-correctness fix batch (items 155, 161–171)

Engine + panel fix batch from the owner's single-light rule and the functional
review round on live dev.34. Contract stays 4.3.0. All changes are additive in
behaviour; no schema migration.

- **Single light / single candidate device (items 155, 170).** A device on a
  candidate (unconfirmed) DIRECT mapping with exactly ONE genuine behavioural
  HA state change naming it (light, humidifier, switch, …) and a complete,
  numeric, sign-consistent delta on its mapped CT now resolves to a signed
  numeric point (= the CT delta), IDENTIFIABLE, confidence populated, CT
  residual ≈ 0 and no unknown leakage into other loads; an observation is
  emitted. Multi-light scenes, concurrent behavioural changes, plug steps,
  unlinked events, sign conflicts and zero/zero-width/missing deltas stay
  honest UNKNOWN (`shared_ct_mapping_unconfirmed`).
- **Clean groups reach CONFIRMED and learn (item 171).** A PROVISIONAL group
  with numeric reader watts was being closed UNRESOLVED on a version rebind,
  so the learning gate rejected the observation as `group_not_confirmed`.
  Rebind now confirms PROVISIONAL+watts like `tick()`; clean single-device
  toggles accumulate confirmed observations toward the 5-event promotion gate.
- **No-load churn never confirms a group (item 167).** CONFIRMED now requires
  a numeric delta AND either a genuine behavioural HA state change or no HA
  sub-event at all. Attribute-only, availability-only, same-state and
  automation-sync churn closes UNRESOLVED with the plain reason
  `no_behavioural_state_change`; churn is no longer an unexplained sibling in
  the learning independence gate. Shared `ingestion.normalize` helpers.
- **Learning observations backstop (item 163).** A churn-only group creates no
  learning observation row at all (runtime backstop), and the clean candidate
  path persists observations that reach the gate.
- **unknown_estimates no longer invent or split deltas (item 162).** A numeric
  unknown delta is published only for a scope whose OWN reader row stepped
  (and is active in the solve); nested parent/child duplicate scopes no longer
  split one step (e.g. 4×20 W or 12 scopes for 2 deltas); synthetic
  missing-child scopes are omitted. Absent stays `None`.
- **Stale matrix cells neutralised (item 161).** Current-view cells whose
  provenance topology/mapping/model differs from the active triple, or whose
  reader is stale/missing, no longer publish estimated watts, bounds or
  `identifiable` (measurement_status `unknown`, identifiability
  `insufficient_evidence`); stored history and `at=` views are untouched.
  Matrix header `versions.model_set_id` now reports the active model set id
  instead of `mset-unknown`.
- **Per-cell event association (item 169).** `event_association` counts and
  `last_matched_at` are per (row, reader) cell: a group credits only the
  cells whose subject took part; untouched loads on the same reader stay 0.
- **Matrix reader drill totals (item 165).** `/matrix/readers/{id}` folds the
  published snapshot like `/matrix`, so measured/residual totals match the
  matrix header instead of showing null.
- **Panel honesty minors (items 164, 166).** Diagnostics learning copy says
  when learning has stalled (no confirmed reading since …) instead of
  implying only a few loads are left; device history copy keys on real
  records; event detail/Debug notes when the live group revision is ahead of
  the latest stored record and shows record/result/sub-event ids in Advanced
  (raw ids stay hidden elsewhere).
- **Tests**: new unit suites `test_single_light_candidate_dev35.py`,
  `test_unknown_estimates_scope_dev36.py`, `test_matrix_stale_cells_dev36.py`,
  `test_event_association_per_cell_dev36.py`,
  `test_grouping_no_load_churn_dev36.py`, `test_clean_candidate_extend_dev36.py`,
  `test_learning_observations_dev36.py`, `test_panel_dev36_fixes.py` plus
  integration matrix API cases.

## Unreleased — dev.34: panel-only polish pass (J1–J5: Overview "Accounted for" through live polls, phone topbar with Advanced open, Diagnostics Refresh, Debug reader members, device-detail footnote)

Panel-only release (addon ingress UI, `addon/ui/*`); no engine, API, contract
or schema change (contract stays 4.3.0, schema 35), and the live panel
payload is unchanged from dev.33.

- **J1 Overview "Accounted for" through live polls.** The tile keeps
  `Accounted for <1%` (with the "Under 0.5% of main power is attributed to a
  device yet" hint) after the 8 s live refresh instead of flipping to `0%`,
  and the Still-learning notice says `Accounted for says <1% …` — one shared
  `accountedText(value, legacy)` rule in `core.js` drives first paint, the
  poll and the notice (an exact zero reads `0%`, absent stays `—`, numeric
  and legacy cases unchanged).
- **J2 Phone topbar with Advanced open.** At ≤480 px the expanded Advanced
  row (Diagnostics/Debug) now fits the same two 44 px rows (133 px tall
  instead of 177 px), with all nine links visible and tappable and no
  horizontal overflow.
- **J3 Diagnostics Refresh.** Diagnostics gets an in-page `Refresh` button
  that reloads its data without jumping to the top, matching the other tabs.
- **J4 Debug reader members.** In "Recorded group members" the Subject
  column names the reader (e.g. "main floor humidifier") via `reader_id`
  instead of a generic "Reader evidence"; raw `evd-…` evidence ids stay
  hidden in `.raw-id` while Raw IDs is off, and an unmapped reader falls back
  to "Reader evidence".
- **J5 Device-detail footnote.** The "No estimate yet for this device"
  footnote reads `Status and bounds come from the engine’s latest reading for
  this load.` (plain words; Help link, explanation and What to do kept, status
  chip unchanged).
- **Tests** (`tests/unit/test_panel_dev34_fixes.py`, plus updated panel
  expectations).

## Unreleased — dev.33: panel-only fix pass (I1–I5: Overview residual tile poll, Debug provenance, Refresh scroll, residual decomposition, Matrix drill focus)

Panel-only release (addon ingress UI, `addon/ui/*`); no engine, API, contract
or schema change (contract stays 4.3.0, schema 35), and the live panel
payload is unchanged from dev.32.

- **I1 Overview residual tile through live polls.** The "Measured residual /
  Unknown loads" top tile keeps its number and W unit after the 8 s live
  refresh (previously the null-`unknown_w` case blanked to "—" while the rest
  of the page still showed 20,258 W); one shared `residualStat` rule drives
  initial paint and live updates (`updateOverviewLive` rewrites
  label/unit/hint), and a numeric Unknown loads estimate keeps its two
  decimals (6.06 W), legacy shape unchanged.
- **I2 Debug provenance.** Reader-kind members in "Recorded group members"
  show a plain "Reader evidence" label instead of a raw `evd-…` id while Raw
  IDs is off; raw evidence ids stay in the hidden `.raw-id` span and appear
  again with Raw IDs on.
- **I3 Refresh keeps your place.** Every in-page Refresh / Re-evaluate / live
  poll repaint uses `render({ keepScroll: true })` on Overview, Matrix and the
  other tabs, so Refresh no longer jumps to the top of the page (the topbar
  refresh already kept position); changing tabs still starts at the top.
- **I4 Residual decomposition.** The expanded "Show latest N of M rows" list
  shows only the remaining rows after the top 3 (≤480 px) or 8 (wide) already
  displayed above, and its summary text matches the remaining count.
- **I5 Matrix drill focus.** Closing a row or reader drill with Escape/Close
  returns keyboard focus to the header that opened it via index-based
  selectors (cell drills already did); a deep link returns focus to the
  matching header or the Matrix heading, never the page body.
- **Tests** (`tests/unit/test_panel_dev33_fixes.py`, plus updated panel
  expectations).

## Unreleased — dev.32: panel-only fix pass (H1–H4: navigation/Help/topbar, Overview, raw ids/provenance, Devices/Diagnostics)

Panel-only release (addon ingress UI, `addon/ui/*`); no engine, API, contract
or schema change (contract stays 4.3.0, schema 35), and the live panel
payload is unchanged from dev.31.

- **H1 Navigation/Help/topbar.** Every route change resets the page scroll to
  the top (previously a tab click kept the old scroll so a new page opened
  mid-way); Quality's "Help: Excessive noise" link opens Help with the
  Excessive noise entry in view (topical anchor/query) instead of landing at
  the old scroll position; on a phone (≤480 px) the topbar nav wraps so every
  tab (Overview … Help, Advanced) is visible without clipping or sideways
  scrolling.
- **H2 Overview.** With a published unknown-load estimate (e.g. 6.06 W) the
  top tile is labelled "Unknown loads" and its hint names the measured
  residual (14,516 W, 96.5% of mains) so the two numbers cannot be confused,
  and the tile keeps two decimals across the live poll (it no longer drifts to
  the whole-watt value); when Home Assistant is disconnected the Engine card's
  Learning badge says Paused (matching Diagnostics) instead of Active; the
  opened residual decomposition stacks readably on a phone (every cell
  labelled, no clipped header / sideways scrolling, bounded vertical scroll).
- **H3 raw ids/provenance.** Matrix header hover titles/aria no longer expose
  raw plug ids with Raw IDs off; DOM `data-*` raw reader/row ids on
  Matrix/Topology are omitted with Raw IDs off (non-raw keys drive handlers
  and drill focus); cell drill and Debug group provenance show plain version
  numbers (`v220`, `v30`, `v1446`, `v302`, `Group N`) instead of dashes, with
  raw values kept in hidden raw spans; Topology VERSION tile shows a plain
  "Active" hint instead of a lone dash.
- **H4 Devices/Diagnostics.** The two "Soffit South" cards are distinguishable
  in plain words (no cryptic hex suffixes) and open usable detail pages;
  unknown device URLs produce zero 404 requests / console errors (detail
  probes skipped); Cybertruck-style loads with only a reader-ceiling bound get
  a plain bounds explanation and What-to-do parity; Diagnostics "Channel
  health" uses plain wording (no "event-aligner/structural" jargon in visible
  text).
- **Tests** (`tests/unit/test_panel_dev32_fixes_h1.py`, `_h2.py`, `_h3.py`,
  `_h4.py`, `tests/unit/test_panel_dev32_fixes_combined.py`, plus updated
  panel expectations).

## Unreleased — dev.31: panel-only trust pass (Overview residual/nav, Devices detail, Matrix/Topology/Debug, plain copy/Help/Quality/Diagnostics)

Panel-only release (addon ingress UI, `addon/ui/*`); no engine, API, contract
or schema change (contract stays 4.3.0, schema 35), and the live panel
payload is unchanged from dev.30.

- **G1 Overview.** With no unknown-load model the stat shows "Measured
  residual 2,512 W" (a real number, never "Unknown residual — not yet
  known") with one plain sentence, and "Where the watts went" has a Measured
  residual row.  Residual decomposition shows its largest rows immediately
  (3 on phones / 8 wider) with the full latest 25 rows behind a closed "Show
  latest 25 of 500 rows" disclosure instead of a tiny empty scroll box.
  Version rows show `v1386`/`v292` (raw ids hidden until Raw IDs is on);
  "Show all" summary says what it does ("Show all N — collapse" when open);
  the phone topbar is 91 px instead of 163 px (single-row nav, 44 px
  targets); a plain nested-reader note explains why a sub-panel reader
  inside a root meter is not added twice; the snapshot time is shown in UTC
  with a freshness hint.
- **G2 Devices/detail.** Device detail no longer requests `/models/{id}` for
  model-less devices (no 404 console noise; the theater still loads its
  learned model, 1 request); the measured Plug page says it is read from a
  plug (no empty estimate history); phone-width device tables keep their
  labels readable; look-alike device names show their Home Assistant entity
  id and a plain note; measured devices sort first; the theater card says a
  learned model exists (v5, 5 learned readings); raw-id device URLs resolve
  (e.g. `plug_2b1a…` → the Plug device) and unknown ids give a clean "Device
  not found"; footnote is plain words.
- **G3 Matrix/Topology/Debug.** The "Which versions?" disclosure opens with
  visible content (the Raw IDs off sentence, or the raw version lines when
  on); a matrix cell with a published estimate (e.g. 227 W) opens to its
  estimate/bounds/identifiability instead of "Not yet estimated — cell
  evidence only"; evidence chips never render a bare `observation:` prefix;
  the matrix drill is a `role="dialog"` with focus moved in on open and
  returned to the cell on close (Escape still closes, deep links reopen);
  raw engine ids are gone from hover `title`/`aria-label` on
  Matrix/Topology/Debug while Raw IDs is off (plain names, `v1386`/`v292`);
  Topology says "Same wire" / "Feeds" / "Topology edges" without "(v3)" or
  "state structural", and the DEVICES tile no longer contradicts itself with
  "0 devices unplaced" above the 18-of-38 explanation.
- **G4 plain copy / Help / Quality / Diagnostics.** Banner and Diagnostics
  say "Learning has 508 readings stored: 21 confirmed, 487 rejected, mostly
  because another load changed at the same time" and "4 loads are still
  learning — each needs 5 confirmed on/off changes…" (no "persisted
  observations", "promotion gate", "subjects"); Diagnostics learned-models
  table stacks readably on phones; Help gains "Estimate" plus plain entries
  (Excessive noise, Same wire, Feeds, Paired leg, Shared reading, Nested
  reader, Active model, Still learning, Confirmed reading, Measured residual)
  and a search box; Quality's Excessive noise finding gives a concrete
  remedy with Topology/Help links, unknown codes say "no automatic fix";
  HA-down Diagnostics shows Paused; raw ids gone from Diagnostics titles.
- **Tests** (`tests/unit/test_panel_dev31_fixes_g1.py`, `_g2.py`, `_g3.py`,
  `_g4.py`, `tests/unit/test_panel_dev31_fixes_combined.py`, plus updated
  panel expectations and the trimmed fixture
  `tests/fixtures/v3_live_dev30_2026-12-27/`).

## Unreleased — dev.30: panel-only trust pass (Diagnostics honesty, learned model on device page, honest Overview residual story, raw ids off + Matrix accessibility)

Panel-only release (addon ingress UI, `addon/ui/*`); no engine, API, contract
or schema change (contract stays 4.3.0, schema 35), and the live panel
payload is unchanged from dev.29.

- **F1 Diagnostics trust + plain rejection words.** Diagnostics and Debug
  banners share the snapshot estimate count (no more "0 of 38" beside "1 of
  38").  The Diagnostics learning card leads with active models by plain
  device name ("1 model active: Basement Theater Pot Lights (v5)") and lists
  every awaiting subject with no raw ids; "No model version yet" appears only
  when no active model exists.  Rejection codes map to plain words everywhere
  ("mostly because another load changed at the same time") with Help glossary
  entries, raw codes only behind Engine detail.  The Overview first-run notice
  no longer repeats the banner's persisted sentence.  The Diagnostics
  learned-models table uses plain-name links at 44 px and scrolls inside the
  wrapper at 390 px; `#/discover` routes to Topology.
- **F2 Learned model on the device page + consistency.** Device detail always
  asks `/models/{id}` (404 is an honest "no learned model published yet",
  network error is reported as such).  The theater shows "Learned model —
  Active — v5 — Fixed level · On/off changes — When on ~91.7 W — 5 learned
  readings" plus on/off/step transitions and the 5-version list (raw ids
  behind Raw IDs/title).  "No estimate yet" copy is concrete (model active,
  shares a reader) with a real next step, never "reason not reported" or a
  generic Help fallback.  Shared `boundsText` makes card and detail agree
  (Cybertruck "Bounds —"); Plug history wording; plain footnote.
- **F3 Overview reconciliation / unknown residual / top consumers /
  SAME_CONDUCTOR.** "Main (L1 + L2)" becomes "Measured mains (all root CTs)
  2,339 W" with the included root meters (946 + 354 + 215 + 824 W) and why
  reader rows need not add up.  The unknown-residual stat leads with the
  measured residual ("2,329 W (99.6% of mains) not yet attributed to any
  device; not split into unknown loads (no unknown-load model configured)").
  Top consumers shows the largest reader residuals ("Not yet attributed —
  reader residual") when no device has a real value (a measured 0 W plug only
  when residual is zero).  Residual decomposition renders the latest 25 rows
  (or the card is omitted).  Matrix annotation chips render "Same wire" /
  "Paired leg" instead of `SAME_CONDUCTOR` (raw code in `data-kind`/title).
- **F4 Raw ids off + Matrix a11y + Quality/Topology counts + naming.** Raw
  ids are hidden by default in Matrix drill subtitles, the skew badge, Topology
  hierarchy at all widths, version history (shows v352), and short-id
  fragments ("Plug (2b1a…)"); empty evidence chips are dropped.  Matrix
  rows/cells are `role=button` with aria-labels; a click drill updates the
  hash, Back/Escape closes it, and a deep-link refresh reopens it.  Quality
  remedies are truthful and link to Topology readers (phase says there is no
  phase control; HA-down score annotated).  The Topology DEVICES tile
  separates "devices unplaced" from "circuit measurements unplaced" (0
  devices / 12 circuit measurements).  Devices summary "Not yet estimated"
  with a learned-model hint; Power sort ties name-ordered with a hint;
  case-only duplicate name note.
- **Tests** (`tests/unit/test_panel_dev30_fixes_f1.py`, `_f2.py`, `_f3.py`,
  `_f4.py`, `tests/unit/test_panel_dev30_fixes_combined.py`, plus updated
  panel expectations and the trimmed fixture
  `tests/fixtures/v3_live_dev29_2026-12-27/`).

## Unreleased — dev.29: learning gate ignores HA noise, untouched models stay unattributed, honest learning status, degenerate delta priors (items 106–109)

An `not_independent` learning rejection is now reserved for genuine
behavioural state changes of an unexplained sibling; attribute-only updates,
availability flaps, own-output entities and telemetry-domain chatter no longer
block learning.  A modeled device with no event evidence in a group is no
longer solved when another subject has event evidence, so an untouched
theater light stops absorbing a shared-CT step from another toggle.  A
transition-delta statistic is consulted as a consistency prior only with a
finite signed centre, non-negative finite width, `n >= 2` and not the legacy
synthetic zero, which neutralises the live theater v5 `delta {9.8995, mad 0,
n 1}` without a retrain.  Learning status reports `blocked` only when the
rejection tally triggers *and* there are no trainable confirmed observations
and no active model; otherwise the state stays `learning` with
`mostly_rejected` information and since-start counters.  No contract or schema
change (stays 4.3.0, schema 35).

- **Runtime/ingestion: HA noise is not a load switch for the `not_independent`
  gate** (`core/runtime.py` `_independent_subjects`, `ingestion/normalize.py`
  `is_own_entity`, item 107).  The gate ignores `HA_ATTRIBUTE` sub-events
  (attribute-only `on->on` automation updates), availability flaps
  (`unavailable`/`unknown`/None/empty either side), unlinked WattMosaic
  own-output entities (`sensor`/`binary_sensor` `wattmosaic_*`, `dev_auto_*`,
  `pd_from_ha_*`, also by prefix without platform metadata; linked real
  entities keep behavioural status), and non-behavioural telemetry domains
  (`sensor`, `select`, `input_select`, `update`, `number`, `automation`).
  Only genuine behavioural state changes (light, switch, fan, climate, cover,
  lock, media_player, vacuum, humidifier, water_heater, input_boolean,
  binary_sensor) of an unexplained sibling still reject `not_independent`;
  linked concurrent changes pass, noise-only groups are not independent, and
  a group with no HA sub-events stays independent.  Live read-only estimate:
  289 rejected `not_independent` groups, 115 pure attribute-only, ~37 genuine
  unlinked blocking groups remain.
- **Inference: untouched modeled devices are admitted only without competing
  event evidence** (`inference/orchestrator.py` `_group_has_event_evidence`,
  item 108).  A modeled device with only mapping/topology visibility is
  admitted by model support only when the group has no event evidence at all
  (reader-step-only / no-HA level report) or is a group-level CONFIRMED bundle
  with no sub-events.  When another subject has event evidence in the group,
  a modeled untouched device is no longer solved, so the theater light stops
  absorbing the toilet toggle's `ct1` step.
- **Models: usable transition-delta priors only** (`models/fixed.py`,
  `models/numeric.py`, `models/prediction.py`, `replay.py`, item 106).  A
  transition-delta stat is usable as a consistency prior only with finite
  signed centre, non-negative finite width, `n >= 2`, and not the legacy
  synthetic zero `{0, 0, n}`; `fit_fixed_spec` carries the learned level's
  width/count into derived on/off transition deltas.  Existing live theater
  v5 `delta {9.8995, mad 0, n 1}` is neutralised by the code guard (no retrain
  needed) while real on/off priors (`on 91.75` / `off −91.67`) still reject
  genuinely inconsistent deltas.
- **Learning reporting, API, panel and HA entity: honest `learning` status**
  (`learning/reporting.py`, `core/diagnostics_api.py`, `addon/ui/reasons.js`,
  `view-overview.js`, `view-diagnostics.js`,
  `custom_components/wattmosaic/entity_values.py`, `binary_sensor.py`, item
  109).  `blocked` is reported only when the rejection tally triggers AND
  there are no trainable confirmed observations AND no active model;
  otherwise the state stays `learning` with `mostly_rejected` informative and
  a rejection-aware summary.  Top-level `/api/v1/status learning` now carries
  additive since-start counters (`samples_seen`, `samples_accepted`,
  `samples_rejected`, `acceptance_rate`, `rejection_reasons`, `dominant_*`,
  `blocked_by`, `mostly_rejected`, `active_model_count`, `counters_scope`).
  The panel and `binary_sensor.wattmosaic_integration_active_learning` no
  longer show blocked/off beside trainable observations or an active model;
  new attributes `mostly_rejected` and `active_model_count`.  "No model
  version yet" copy is unchanged.
- **Tests** (`tests/unit/test_not_independent_gate_dev29.py`,
  `tests/unit/test_shared_ct_untouched_model_support_dev29.py`,
  `tests/unit/test_learning_single_sample_delta_prior_2026_12_27.py`,
  `tests/unit/test_learning_honest_status_dev29.py`,
  `tests/unit/test_panel_honest_status_dev29.py`,
  `tests/integration/test_honest_status_dev29_api.py`,
  `tests/integration/test_learning_status.py`).

## Unreleased — dev.28: missing reader evidence is never a 0 W estimate or delta prior (item 99)

An untouched, mapping-only device whose mapped reader had a missing delta
(`delta_w: null`, `completeness: missing`) no longer inherits the solver's
lower-bound filler `0.0 W`: the runtime publishes absent/`None` (UNKNOWN, not
proposed) instead of a numeric zero estimate, builds no learning observation
from a missing reader delta, and never confirms a synthetic `transition=delta`,
`delta_w 0.0` row or promotes a `transition_delta.delta {0, mad 0}` prior.  The
existing live theater v4 raw spec keeps its legacy `delta {0, mad 0, n 1}` stat,
but `DeltaPrior` lookup and `transition_prior_for_spec` now ignore a degenerate
zero-mean/zero-width prior, so the real ON/OFF priors (`on 91.746`, `off −91.667`,
`levels.active 91.746`) stay consultable and fresh toggle observations keep
learning.  No contract or schema change (stays 4.3.0, schema 35).

- **Inference: publish a single-subject point only when an active row
  constrains the column** (`inference/orchestrator.py`).  A finite solver
  `x[column]` with no active measurement row touching that subject column is a
  lower-bound filler, not evidence (HB §18); it now reports `point_w None` /
  UNKNOWN and is not proposed.
- **Runtime/learning: reader-delta provenance** (`core/runtime.py`,
  `learning/observations.py`).  The learning gate requires the observation
  endpoint to have a complete finite reader delta in the group (otherwise
  rejected as `measurement_quality`); the observation builder emits nothing for
  a missing reader delta and stamps `attributes["reader_delta_complete"]=True`
  on complete ones so a genuinely measured `0.0 W` stays learnable.
- **Fitters/worker ignore legacy synthetic zeros** (`models/numeric.py`
  `is_legacy_synthetic_zero_delta`, `learning/incremental.py`, `models/fixed.py`,
  `learning/worker.py`).  Rows with `transition delta`, `delta_w 0.0` and no
  `reader_delta_complete` marker are skipped in batch/incremental fits and
  worker used-evidence (existing immutable rows stay in the DB).
- **Models: neutralise degenerate zero-width delta priors** (`models/fixed.py`,
  `models/prediction.py`).  A prior with `mean == 0.0 and mad == 0.0` is never
  consulted at prediction time; real off/on and nonzero zero-MAD priors are
  untouched.  `MIN_INDEPENDENT_EVENTS=5` is preserved.
- **Tests** (`tests/unit/test_learning_synthetic_zero_delta_2026_12_27.py`).
  Covers the live untouched-theater shape, genuinely measured zero delta,
  runtime gate rejection, fitters/worker skipping the legacy row, promotion
  without a synthetic delta prior, and degenerate-prior neutralisation.

## Unreleased — dev.27: grouping reader-step target selection applies relevance scope (item 97)

A reader step now joins the open group whose HA change is in that reader's
mapping/topology relevance scope (Item 23), not an unrelated unlinked HA-only
group whose change merely falls inside the P3 onset envelope or the
cadence-aware window.  On the approved basement theater pot-lights toggle, the
HA toggle event and its mapped `refoss_main_panel_lights_ct1` step land in the
same group in both directions: the candidate carries a real `transition`, the
active v3 model prior is consulted (the estimate stamps `model_version_id`),
and a fresh learning observation is emitted instead of a null-transition /
`not_independent` rejection.  Genuine ambiguity rules are unchanged: two
relevant groups inside one envelope stay ambiguous, no wired scope view keeps
the old all-readers behaviour, and an unlinked-only candidate set (owner replay
`ambiguous_step 0`) still keeps its prior candidate set and ambiguity outcome.
No contract or schema change (stays 4.3.0, schema 35).

- **Grouping: relevance-scope preference in `on_reader_step`**
  (`realtime/grouping.py`).  New `_entry_accepts_reader` / `_prefer_relevant`
  helpers reuse the existing `_relevant_readers` mapping/topology scope in the
  envelope bracket, physical overlap / topology co-movement, UNRESOLVED reopen
  and cadence-aware window target passes.  When a relevant candidate exists it
  wins; when none is relevant (or no mapping edges / scope view are wired) the
  previous candidate set and its ambiguity rules stand.
- **Tests** (`tests/unit/test_grouping_toggle_step_relevance_2026_12_27.py`).
  Pins the live dev.26 shape: the ON and OFF ct1 steps join the theater toggle
  group rather than the unrelated garage-unavailable or climate/HRV groups, and
  two relevant groups inside one envelope remain contestable/ambiguous.

## Unreleased — dev.26: learning honesty, real inference status counters, consulted-prior model attribution (item 96)

The model-consistency sigma now has a 3 W floor so a zero-width learned
transition prior no longer rejects the model's own fresh observation for
sub-watt jitter, while genuine wrong-watt or wrong-direction deviations are
still rejected as `model_inconsistent`. `/api/v1/status` inference `last_run_at`
and `cycles` now advance on real inference runs and persist across restart.
Device estimates stamp the active `model_version_id` only when that model
prior was actually consulted, and the worker's `last_report.trained[]`
includes `validation_metrics`. No contract or schema change (contract stays
4.3.0, schema 35).

- **Learning: model-consistency sigma floor** (`learning/sample_filter.py`,
  `learning/thresholds.py`).  A FIXED transition prior with MAD 0 gave a
  zero-width sigma, so a fresh OFF reading 0.595 W away from the learned mean
  (−91.747 W) failed `model_inconsistent`.  `model_consistency_min_sigma_w =
  3.0` floors the combined sigma; a 30 W deviation or a wrong-direction step
  still exceeds 4σ and stays rejected.
- **Runtime: real inference run counters** (`core/runtime.py`).  `/api/v1/status`
  `inference.last_run_at` and `inference.cycles` advance on real `infer_group`
  and `infer_steady` runs and are persisted/restored across restart (they were
  previously initialized once and never updated).
- **Inference: stamp `model_version_id` only for consulted priors**
  (`inference/orchestrator.py`, `inference/estimates.py`).  An estimate carries
  the active model version id only when that subject's transition or level
  prior was actually consulted; otherwise it stays null.
- **Learning: worker report validation metrics** (`learning/promotion.py`,
  `learning/worker.py`).  `PromotionDecisionV2.metrics` carries the finite
  numeric validation metrics (relative_mae, outlier_count,
  robust_relative_mae, n, r2, mae, rmse, …) and `worker.status()["last_report"]
  ["trained"][]` exposes them as `validation_metrics` (dict or null when no
  decision was made).

## Unreleased — dev.25: FIXED validation bounded outlier tolerance (item 94)

FIXED validation now tolerates a bounded fraction (≤25%) of wrong-watt
observations when the inlier relative MAE still meets the original 15% gate
and there are at least `min_frozen_samples` (5) frozen samples. A single
coincident-load outlier (a +208 W humidifier overlap among six ±91–92 W
theater pot-lights events) no longer blocks a clean model from promoting.
Overall metrics and the outlier count stay reported so the +208 W row remains
visible; more than a quarter wrong, a poor inlier fit, or an overall
`relative_mae <= 0.15` (unchanged gate) still blocks. No contract or schema
change (contract stays 4.3.0, schema 35); the 0.15 threshold, independence
and promotion gates are unchanged.

- **Learning: bounded outlier fraction in FIXED validation**
  (`learning/validation.py`).  `ClassCriteria.fixed_max_outlier_fraction =
  0.25`; `evaluate_frozen` for FIXED adds `outlier_count`, `inlier_fraction`,
  `outlier_fraction` and `robust_relative_mae` (inliers are rows within the
  existing 15% relative tolerance).  `per_class_accepts` for FIXED, when the
  overall `relative_mae > 0.15`, accepts only if `outlier_fraction <= 0.25`,
  `robust_relative_mae <= 0.15` and `n >= min_frozen_samples` (5); otherwise
  the original `fixed_relative_mae:…>0.15` reason is returned.  Overall mean
  metrics are unchanged.  Not a uniform loosening: scattered or majority
  wrong rows and the dev.23 off-level bug stay blocked.

## Unreleased — dev.24: FIXED-OFF learning promotion validation fix + honest readiness (item 93)

A device whose confirmed observations include FIXED OFF transitions now has
those observations scored against the learned signed transition delta instead
of the ACTIVE level fallback, so it can train and promote a v3 model version.
Learning readiness, diagnostics, `no_models_reason` and the panel now report
validation-blocked subjects honestly with their reason, and the learning
worker retains its last job report across idle cycles. No contract or schema
change (contract stays 4.3.0, schema 35); validation, independence and the
promotion gate are unchanged.

- **Learning: FIXED OFF observations scored against `transition_delta`**
  (`learning/incremental.py` `predict_spec`).  For a FIXED power model the
  learned `transition_delta[transition]` is consulted before the level
  fallback.  `_level_for("off")` is `None`, so OFF observations previously
  fell back to the ACTIVE level (~+92 W) and were scored against a target of
  about -91.587 W; `evaluate_frozen` then rejected the learned candidate with
  `per_class_criterion_failed:fixed_relative_mae:0.857>0.15`.  Live theater
  pot lights (5 independent confirmed events; +92.008 W on, -91.587 W off)
  now validate and promote a v3 model version.
- **Honest validation-blocked readiness**
  (`learning/promotion.py` pure `candidate_promotability`,
  `learning/reporting.py`, `core/models_api.py`,
  `addon/ui/view-diagnostics.js`).  Subjects with enough independent events
  are re-validated: a validation-blocked subject reports
  `blocked_by_validation`, its `blocked_count`, and the real reason, never
  "awaiting"; a subject with an active model reports `ready=false` with
  `reason="active_model"`.  The summary distinguishes awaiting vs
  validation-blocked vs ready-pending, `no_models_reason` reflects blocked
  or ready-pending state, and the panel exports
  `promotionReadinessSentence(learning)` and per-subject
  `(failed validation: reason)` / `(active model)` annotations.
- **Worker retains its last job report** (`learning/worker.py`).  `drain`
  keeps `last_report` across empty idle cycles, and
  `status()["last_report"]["active"]` lists the current active pairs.
  Absent DB stays `available=false` with `None` aggregates.

## Unreleased — dev.23: single-toggle grouping step + learning promotion-readiness reporting (item 83/84)

A single-touch light toggle now attaches its reader step to the light's own
event group even when an older open group is nearby, and learning status,
diagnostics and panel state why confirmed evidence has not produced a model
version yet. No contract or schema change (contract stays 4.3.0, schema 35);
the promotion gate is unchanged.

- **Grouping: reader step follows the one group its arrival brackets**
  (`realtime/grouping.py` `on_reader_step`).  When the step matcher is
  active, a unique open (or reopenable `UNRESOLVED`) group whose HA change
  lies inside the step's one-cadence onset envelope (widened by
  `step_coincidence_s`) now receives the reader delta, ahead of the older
  "open group with a topology-related reader step within
  `context_max_spread_s`" path.  Live 2026-12-26: an OFF→ON basement pot
  light toggle producing a +91.86 W step on `refoss_main_panel_lights_ct1`
  is no longer swallowed by the HRV group; both directions produce a numeric
  device estimate and learning observations.  Zero or multiple bracketing
  groups fall through to the existing ambiguous/sequential logic, so owner
  replay (`ambiguous_step`) and the narrower dev.19 envelope are unchanged.
- **Learning: promotion readiness and worker last-job reasons**
  (`learning/reporting.py`, `learning/worker.py`,
  `storage/repositories/learning.py`, `backend/learning.py`,
  `core/diagnostics_api.py`, `core/models_api.py`,
  `addon/ui/view-diagnostics.js`).  When confirmed observations exist but no
  v3 model version is promoted, learning status, `/api/v1/diagnostics` and
  the panel now state the promotion gate (5 independent confirmed events per
  subject, DEC-32), with per-subject independent event-group counts against
  the required 5 (e.g. theater pot lights 1/5), the worker's `last_report`
  reasons (e.g. `insufficient_independent_events:1<5`) and `active_models`.
  Missing data stays unavailable (`None`), never zero; the promotion gate is
  not weakened and no model is fabricated.

## Unreleased — dev.22: inference term B scope + honest learning status (item 72/77)

Confirmed-mapped lights toggle back into numeric device estimates, and the
learning status, diagnostics and panel now report the persisted observations
instead of claiming none exist. No contract or schema change (contract stays
4.3.0, schema 35).

- **Inference: term B sign checks scoped to observing readers**
  (`inference/evidence.py` `_term_b`).  A reader's signed delta is only
  treated as a sign disagreement (hard reject / penalty for term B) when that
  reader actually observes the candidate column: its own mapped CT, a sharing
  partner, or a `CONTAINS` ancestor.  An unrelated reader turning negative no
  longer rejects a confirmed-mapped candidate, so the vanity (rev5) toggle
  produces a numeric `ESTIMATED` device estimate again (52.3625 W in the
  live shape, previously none).  An own-reader clearly-negative ON still
  hard-rejects, and when the operator/columns carry no coefficient the old
  group-wide rule is kept.
- **Honest where evidence is missing (HB §18).**  Own-CT-negative closet stays
  unattributed; the retired-mapping office pot with garage plug -2.282 W stays
  no numeric; missing delta/sigma stays `None`.
- **Learning status from persisted rows** (`storage/repositories/learning.py`
  `persisted_summary()`, `learning/reporting.py` `build_learning_status(...,
  persisted=...)`, `backend/learning.py`, `core/diagnostics_api.py`).
  Additive fields only: `counters_scope: "since_start"`, top-level
  `newest_observation_at`, and `persisted: {available, reason, total,
  confirmed, trainable_confirmed, rejected, provisional, group_only,
  rejection_reasons, dominant_rejection_reason, dominant_rejection_count,
  newest_observation_at}`.  When the DB, table or connection is unavailable
  the persisted block is `None` with a reason, never zeros.  The blocked
  state reflects the persisted tally.
- **Diagnostics `models` reports the live v3 registry** (`core/models_api.py`
  `models_summary()`).  `available: true` even for an empty registry
  (`model_set_id mset-e3b0c44298fc`, `count` 0, `version_count`, `subjects`,
  `devices`); the old fallback is kept only when the registry is absent, so
  "no model registry wired" is no longer reported on a healthy engine.
- **Panel states persisted learning evidence** (`addon/ui/reasons.js`,
  `view-overview.js`, `view-diagnostics.js`).  The banner and first-run notice
  show persisted observation counts and the dominant rejection reason (or the
  unavailable sentence) instead of "learning has not accepted a sample yet" /
  "no sample has been offered yet" while observations exist; "Still learning"
  remains while accounted < 0.5.

## Unreleased — dev.21: Supervisor Unix socket transport (item 73/76)

The Home Assistant App no longer uses the deprecated Supervisor token over TCP.
The App declares `supervisor_api_tcp: false`, so the Supervisor stops injecting
`SUPERVISOR_TOKEN`/`HASSIO_TOKEN`, and Supervisor/Core access moves to the
mounted Supervisor Unix socket (`/run/supervisor/api/supervisor.sock`). No
contract or schema change (contract stays 4.3.0, schema 35).

- **Root-run socket relay** (`addon/supervisor_proxy.py`).  The Supervisor
  socket is `0600 root:root`, so `addon/run.sh` (still root, before its
  privilege drop) starts a tiny asyncio relay on `/run/wm/supervisor.sock`
  (0600, chowned to uid/gid 10001) and forwards raw bytes to the upstream
  socket; payloads, headers and tokens are never logged, and uid 10001
  processes only ever see the bridge path.
- **Engine WebSocket over the socket** (`WM_HA_WS_SOCKET`,
  `ingestion/ha_source.py`).  When the bridge exists and `ha_token` is empty,
  the engine dials `ws://localhost/core/websocket` via `websockets.unix_connect`
  with an empty token (the mount is the authentication) and keeps the 64 MiB
  frame cap.
- **Discovery over the socket** (`addon/discovery.py`).  `GET /addons/self/info`
  and `POST /discovery` use raw HTTP over the bridge socket with no credential,
  falling back to the legacy TCP token only when the socket is unreachable or
  on older Supervisors.
- **Compatibility preserved.**  An explicit `ha_token` option or custom `ha_url`
  never switches to socket mode; standalone Docker, a missing Supervisor socket
  on an old Supervisor, and an absent socket without any token (clear startup
  error) behave as before.

## Unreleased — dev.20: grouping matcher step-to-group window

A narrow-envelope step (P3's one-cadence onset interval from dev.19) can still
span several sequential HA changes faster than a CT cadence, so the grouping
matcher's near-filter could leave it ambiguous across a rapid-toggle run.
No contract or schema change (contract stays 4.3.0, schema 35).

- **Nearest sequential toggle for narrow steps** (`realtime/grouping.py`
  `_open_step_targets`).  Narrowness is computed from the step's own aligned
  envelope (width <= 2 x reader cadence), and the existing near-filter (HA
  change inside the step envelope +/- `step_coincidence_s`) still runs first.
  When more than one candidate survives and the envelope is narrow, the step
  now targets deterministically the candidate whose HA change is nearest the
  trigger (`onset_hi`) -- but only when a coincident group exists or the broad
  window holds a run of rapid toggles (more than two candidates).  In the
  owner replay this cuts `ambiguous_step` groups from 12 to 0 (31 total groups:
  12 HA-bearing, 16 reader sub-events).
- **Ambiguity kept where it is real (HB §18).**  Exactly two non-coincident
  candidates and wide or absent envelopes remain ambiguous; genuine
  same-reader contention (several candidate steps of one reader for the same
  change) still stays ambiguous at attach time.  Grouping policy from item 61
  is unchanged (simultaneity 1.0 s / step coincidence 2.0 s).
- **Still open (not changed here).**  The 0.0 s-width settling reversal
  sub-event observed in the dev.19 live check is a detector-side shape and is
  not addressed by this grouping change.

## Unreleased — dev.19: narrower step-detector onset envelope

A step transition's onset envelope is now dated from the last pre-step sample
to the trigger (first changed) sample — one reader cadence wide — instead of
the previous 30 s padded span that reached backward from the last pre sample
and forward to the sample after the trigger.  No contract or schema change
(contract stays 4.3.0, schema 35).

- **Narrow onset envelope** (`realtime/detection.py`).  `_open_suspect` sets
  `onset_lo` to the last pre-step sample's timestamp without subtracting
  `onset_padding_s`, and a new `_ReaderSM.onset_hi` records the trigger
  sample's timestamp; `_onset_bounds` and `_pre_post_samples` return that same
  envelope.  `onset_hi` is cleared with `onset_lo` on reset, confirm and
  abort.  `onset_padding_s` stays in `DetectorConfig` for configuration
  compatibility only and no longer widens the emitted onset.  On a 3 s
  cadence the emitted span shrinks from 36.0 s to 3.0 s; on a 15.7 s cadence
  from 61.4 s to 15.7 s.  Why: three-second sequential toggles should not
  overlap each other's onset windows and read as one ambiguous change.
- **Integration test anchor** (`tests/integration/test_topology_parent_flat_lag.py`).
  The opposite-step test that makes the parent's wide-window move net to ~0
  now places the opposite step at `STEP_S - 20` (inside the new anchored
  pre window) rather than `STEP_S - 70` (inside the old padded span); the
  neutral outcome (support = 1, conflict = 0) is unchanged.
- **Honest limit (unchanged here).**  A full 36-step owner replay can still
  report `ambiguous_step` from the grouping matcher's step-to-group cadence
  window (`grouping.py` `_open_step_targets`, ~72 s half-window), not from
  the detector envelope.  That grouping window is tracked separately and is
  deliberately not changed in this release.

## Unreleased — dev.18: shared-CT untouched devices, discovery apply no-op and panel polish

The dev.17 live checks and the 2026-12-25 owner light-off run left three
groups of defects, one per area.  No contract or schema change (contract stays
4.3.0, schema 35).

- **Shared-CT inference no longer leaks watts or a fabricated 0.0 W onto an
  untouched device** (`inference/orchestrator.py`).  A device that is only
  mapped or visible on a shared CT (no event/HA sub-event, no model support and
  no confirmed group-level evidence bundle) is gated out of the event solve
  instead of being solved from the circuit's total.  In the owner light-off
  run the untouched upstairs strip had been published as -516 W / -708 W /
  0.0 W on the shared lighting CT; it now gives no numeric estimate at all
  (absent, never 0, HB §18).  Item-30 unconfirmed-mapping UNKNOWN behaviour and
  the unknown-scope solve for event-driven groups are preserved.
- **Discovery apply is a true no-op when nothing changed and auto-placement
  mapping is converged by diff** (`core/discovery_api.py`,
  `versioning/service.py`, ADR-0051).  An unchanged `apply: true` run no longer
  retires and re-declares every `auto_placement` edge (the 1 µs placeholder
  retire/recreate churn, a fresh mapping version, a `system_events` row and
  promotion hooks every time); unchanged edges keep their row in place, only
  removed/moved subjects are retired append-only via
  `retire_auto_placement_mapping_edges(ids=...)`, only new/moved ones are
  declared collision-free, and a dropped fixture's stale discovery
  `load_state` link is closed while user and discovery `power_measurement`
  links are never touched.  Honest note from the light-off run: 13 toggled
  lights remain unlinked — discovery refuses to place them without solo
  history or a shared-CT/grouping answer, and that refusal is kept rather than
  papered over.
- **Panel dev.18 polish** (`addon/ui/*`).  Raw engine ids are hidden by default
  outside the shared Raw IDs toggle (Matrix drills, device-detail chips and
  mapping/history, Topology hierarchy/feeds/channels, Overview residual and
  top consumers) while staying in titles for auditing; the estimate-count
  builder is shared so the Overview notice and status banner always agree;
  Topology explains "measurement circuits" (not missing devices) and
  disambiguates duplicate Plug labels; Matrix adds a stale note and explains
  cell-vs-drill reconciliation; Plug identifiability wording is explained;
  Matrix headers are `role=button` with 44 px targets and the phone banner is
  compacted.

## Unreleased — panel dev.17 live-review leftovers (dev.16 persona confirmation)

The dev.16 persona confirmation on the live install left a short list of
panel-only defects. No contract, API, engine or integration change.

- **Health-driven banners** (`view-matrix.js`, `view-quality.js`). Matrix and
  Data quality now fetch `/health` and feed `statusBanner`, so an HA-down
  state shows the disconnected banner instead of the engine-unreachable shell.
- **Single Overview still-learning notice** (`reasons.js`, `view-overview.js`).
  The zero-samples banner counts measured progress (excluding
  `insufficient_evidence`, on the topology universe) and the first-run detail
  is merged into that one status banner instead of stacking a second notice.
- **Matrix cell drill for cell-only rows** (`matrix-drill.js`). When no
  device-level estimate is published the drill shows "Not yet estimated — cell
  evidence only", per-reader bounds as evidence text, and no device grade;
  Diagnostics reads "Report generated" rather than "Report OK" beside
  Degraded.
- **Measured zero and confidence component explanation** (`view-devices.js`).
  Device detail explains a measured 0.00 W as a real zero and the 0%
  Identifiability component as an engineering score separate from the
  Identifiability grade; lone-pairing grammar fixed.
- **Matrix stale cells and copy** (`view-matrix.js`). Stale cells read "Older
  version" with raw ids kept in the title; the filter placeholder is shortened;
  the Overview matrix-summary footnote no longer names the endpoint.
- **Show-more controls and 44 px tap targets** (`app.css`). The hidden
  show-more buttons now actually disappear after expansion (`.btn` override
  fixed, regression from dev.16) and the footer, skip, Help and hierarchy links
  reach 44 px tap targets.

## Unreleased — panel dev.15 persona review: trust, numbers and phone layout/a11y

The dev.15 live UI review (persona walk-through on the live install) found a
set of trust/copy/number problems and phone layout/accessibility regressions.
Panel-only fixes, no contract or API change.

- **P0 — trust, copy and numbers** (`view-overview.js`, `view-devices.js`,
  `view-quality.js`, `view-diagnostics.js`, `view-help.js`, `view-topology.js`,
  `view-matrix.js`, `matrix-cell.js`, `reasons.js`, `labels.js`, `app.css`).
  Device cards without an estimate no longer grade "Identifiable"/"Confirmed"
  and duplicates are disambiguated; Topology relates the HA device, placed
  circuit and unplaced measurement counts; the Help glossary is expanded in
  plain language with raw engine field names behind a closed "Engine detail";
  the Diagnostics Engine card reads live `/health` and "Reset database" is
  collapsed behind a disclosure; the Overview Engine card leads with plain
  state and keeps backend counters in a closed detail; reconciliation parts
  are explained against the main feed and the unknown-loads card is aligned;
  Overview counts agree on the topology universe and stay silent on first run
  while HA is down; the unknown residual renders with a single unit; the
  Quality score/raw readings are explained and Matrix "Raw IDs" is independent
  of Diagnostic; and the confirm-placements dead end points at honest next
  steps.
- **P1 — layout and accessibility** (`app.css`, `matrix.css`, `core.js`,
  `main.js`, `index.html`, `matrix-drill.js`, `view-matrix.js`,
  `view-devices.js`, `view-quality.js`). Matrix is promoted to a primary tab
  (only Diagnostics/Debug stay in Advanced) and its grid is readable on phones
  and desktops with tidied drill-downs; every interactive control on the six
  primary views is at least 44x44 px on a phone; Devices and Data quality keep
  a bounded first batch on phones with a 44 px "Show N more" button and stay
  unbatched on desktop; and Overview, Topology and all six primary phone pages
  stay under 4,500 px tall at 390x844. The new Help/Engine/Reset `<summary>`
  disclosures also get a 44 px tap target.
- **Browser tests** (`test_panel_matrix_e2e.py`, `test_panel_topology_v3.py`).
  The older Playwright drivers carry the UI bundle in a temp file instead of
  base64 `argv` (macOS Node `-e` argv hits a stack limit once the merged panel
  crossed ~955 KB); assertions are unchanged.

## Unreleased — panel dev.10 live-review defects (A–I)

The dev.10 live UI review on a real install found the panel's Advanced nav
disclosure never collapsed, two 404s and raw ids in device detail, generic
device-card reasons and duplicate names, contradictory Overview copy (unknown
residual glued to `W`, a "check HA connection" banner while HA was connected,
98% vs 0% quality), an unconstrained 17k-px Matrix grid with stale-provenance
cells, raw Topology roots/endpoint labels and excessive height, and 40 repeated
Quality issue rows. Panel-only fixes, no contract or API change.

- **A — Advanced nav disclosure starts closed** (`index.html`, `app.css`,
  `core.js`, `main.js`). A styled summary no longer defeats the native
  `<details>` state; links are hidden until opened, the router opens the group
  for Diagnostics/Matrix/Debug deep links and collapses it on primary tabs.
- **I — docs** (`addon/README.md`, `docs/user_guide.md`,
  `docs/installation.md`) describe the collapsible Advanced group.
- **B — device-detail 404s are an expected absence** (`core.js`). `fetchDevice`
  treats a 404 on `/devices/{id}` and `/models/{id}` as `null` (an honest
  absence) instead of an unhandled rejection; a genuine 500 still surfaces,
  `/models` stays best-effort and an abort still propagates.
- **C — device detail explains the absence from the matrix** (`view-devices.js`,
  `labels.js`, `app.css`). A load without a published estimate reads its matrix
  cells' identifiability, bounds and readers instead of `Status Unknown /
  Bounds — – —`; bounds name an unknown upper/lower bound rather than joining a
  dash to a unit; the human name replaces the raw-id subtitle; and the detail
  panes and table wrappers stay inside a 320 px viewport so wide tables scroll
  internally.
- **D — Devices cards use the matrix facts** (`labels.js`, `view-devices.js`).
  Matrix-only loads carry their cells' identifiability, bounds, mapping status,
  readers and update time so the card gives the engine's reason instead of
  "reason not reported"; duplicate names (`Plug` ×3, `Soffit South` ×2) are
  disambiguated with a short-id suffix; and the raw id is no longer printed on
  the card (it stays in the link target and filter).
- **E — Overview no longer contradicts itself** (`view-overview.js`,
  `reasons.js`, `view-quality.js`, `core.js`, `app.css`). With no
  unknown-load model the Unknown residual stat is an em dash with no `W` unit
  and the reason in its hint, while the measured residual has its own row and
  stays in the hero; the snapshot quality stat is labelled "Snapshot quality"
  and the Data quality card explains that its channel audit counts stale and
  missing readers; the 0-samples banner only tells you to check the Home
  Assistant connection when the engine reports HA disconnected, and otherwise
  says learning is running with no sample offered yet; "Residual by reader"
  lists only readers that published a residual, six inline with the rest
  behind a closed disclosure, and the decomposition receives the reader label
  map.
- **F — Matrix grid is bounded, readable and flags stale provenance**
  (`matrix-model.js`, `matrix-cell.js`, `matrix-drill.js`, `view-matrix.js`,
  `matrix.css`). The 41-reader grid gets fixed column widths and scrolls inside
  a capped wrapper with the identity and Now columns pinned (17,119 px table
  becomes 5,552 px inside a scrollable pane at any viewport); headers keep
  their own case with the human label primary and the raw reader id as a quiet
  secondary; cell/reader/row drills lead with the human name and name an
  unknown bound ("0.00 W – upper bound unknown") instead of `0.00 W – —`; and
  the version skew between the matrix header and cells computed under older
  topology/mapping versions is shown as a summary badge plus a per-cell marker
  and an explicit line in the cell drill.
- **G — Topology tab humanises names, splits unplaced counts and bounds its lists**
  (`view-topology.js`, `app.css`). Panel roots and circuit rows take their human
  label from `/topology/v3.primary_display_tree` (raw reader id stays as the
  quiet secondary line); endpoint rows lead with a readable channel name instead
  of a bare phase like `l1`, keeping the endpoint and entity ids as sublines; the
  Devices tile reports `2 unplaced devices · 10 unplaced measurements` rather
  than summing them into "12 unplaced"; the 45-row endpoint table and the
  actionable v3 edges are bounded behind closed disclosures ("Show 35 more
  endpoints", "Show … more edges") so the tab drops from 9,684 px to ~3,235 px
  desktop (17,550 px → ~7,535 px mobile at 320 px); and each edge's Matrix
  columns link names both endpoints instead of repeating one label 72 times.
- **H — Data quality groups duplicate issues and names channels**
  (`view-quality.js`, `app.css`). Raw `/quality` issue strings are grouped by
  issue type and humanised age (40 live issues become 2 rows: “No sample in
  the window · 39 channels” and “No channels available”), each row names the
  affected channels with the long tail behind a closed disclosure
  (“Show 27 more channels”), engine-wide code-only issues are humanised
  instead of printed raw, and the caption states the grouping instead of
  claiming the engine deduplicated them. Channel rows lead with their human
  label (from the Matrix column tree and endpoint display names, cached or
  fetched once best-effort with no new polling route) while the raw id stays a
  quiet secondary line.

## Unreleased — panel dev.13 live-review fixes

Second live UI review on a real dev.13 install (three user sims) found two
P0 trust defects and raw ids left across several views.  Panel-only; no
contract, API or engine change.

- **HA-disconnected banner and live Diagnostics** (`reasons.js`,
  `view-diagnostics.js`).  `health.ha_connected:false` now overrides a stale
  `/status` `ha_connected:true`, the banner says plainly that Home Assistant
  is not connected with a Home Assistant check link, and Diagnostics fetches
  `/health` so its Home Assistant row reads the live state instead of the
  cached support bundle.
- **First-run state** (`reasons.js`, `view-overview.js`).  With no readings
  the banner says "Still learning." and "No readings yet — 0 of N loads
  estimated." with Devices, Data quality and Diagnostics links (Debug never
  first).
- **Overview contradictions** (`view-overview.js`).  Matrix summary and
  Reconciliation read the same `snapshot.reconciliation` figures and labels
  (Identified / Group / Unknown loads / Measured residual) so they can no
  longer disagree (Identified — vs 0.30 W).  Under 0.5% Accounted for reads
  `<1%` rather than 0%; the first-run notice states "Still learning — 1 of 34
  devices measured yet" and explains that Snapshot quality is reader
  freshness, not explained power.
- **Topology errors, versions and labels** (`view-topology.js`,
  `view-devices.js`).  A failed `GET /topology/v3` shows one plain sentence
  plus a sanitised one-line technical detail behind a closed `<details>`
  (never a URL or pydantic dump).  Only on that failure path the panel reads
  `/topology/versions`, so Status/Version and the Version history card show
  the active record (`topo-315`, 15 edges) instead of a placeholder row, and
  endpoint names are humanised from their ids when v3 labels are missing.
- Tests: new `tests/fixtures/v3_live_2026-12-25/` payloads and
  `tests/unit/test_panel_live_dev13.py`; `test_diagnostics_raw_capture.py`
  pins the `engineHealth.raw_capture` row.

P1 follow-up on the same review:

- **Device-detail 404 noise** (`core.js::fetchDevice`, `view-devices.js`).
  The device detail derives its base from `GET /devices` and only probes
  `/models/{id}` when `model_version_id` is present; absent devices and
  model-less loads no longer issue 404 GETs.
- **Devices cards** (`labels.js::deviceEstimate`, `view-devices.js`).  Cards
  carry the matrix facts for a measured plug (tier, watts, bounds, mapping
  status, readers, updated time) and drop the blanket "No learned model"
  footer; unknown cards state identifiability/bounds/mapping/readers plainly.
- **Raw-id leaks** (`view-topology.js`, `view-matrix.js`, `matrix-cell.js`,
  `view-quality.js`, `view-overview.js`, `labels.js`).  Human names are the
  primary text everywhere (hierarchy, matrix headers/drills, residual rows,
  quality issues, top consumers); raw ids are quiet secondary lines or inside
  a closed disclosure only, and duplicate names are disambiguated.
- **Navigation** (`core.js::parseHash/applyRoute`, `view-matrix.js`,
  `view-overview.js`).  `#/matrix?filter=Plug` lands on Matrix with the filter
  applied, `#/matrix/readers/<id>` and `#/matrix/rows/<id>` open the matching
  drill (scrolled into view), and Overview's residual decomposition is behind
  a closed disclosure by default.
- **Mobile Matrix** (`matrix.css`, `view-matrix.js`, `matrix-cell.js`).  At
  390 px the grid fits its pane (`scrollWidth == clientWidth`), data cells stay
  readable and the sticky `Now` column no longer eats data width.
- **Copy export** (`core.js::copyWithFallback`, `view-devices.js`).  A
  rejected clipboard shows a visible selectable textarea and a "Copy failed —
  select and copy below" message; JSON download is the primary path.
- **Quality** (`view-quality.js`).  Issue counts are computed from the payload,
  sub-resolution watts read `<0.01 W`, `phase_unknown` reads "Phase could not
  be determined", and single-channel groups state "1 channel".
- **Help and plain next steps** (`view-help.js`, `reasons.js`,
  `view-devices.js`, `view-quality.js`, `index.html`, `app.css`).  A Help
  view (`#/help`, linked from the nav, footer and unknown states) explains
  identifiability, Estimate (v3), bounds, matrix cells, phase and what to do
  when a value is missing; unavailable/unknown states link to one concrete
  next step (wait for learning, check readers in Topology, confirm placements
  in Devices).
- **Topology counts and phone height** (`view-topology.js`, `app.css`).
  Unplaced counts read in payload terms ("0 devices / 15 measurements
  unplaced"), one line relates Home Assistant devices, placed devices and
  measurement endpoints, the first panel opens to its direct circuits only,
  five endpoint rows stay visible behind >= 44 px disclosures (active version
  kept visible), the row count is a visible quiet line (no clipped
  `24 rows shown.`), and live dev.13 Topology at 390 px drops from 5,351 px to
  ~3,458 px.
- Tests: `test_panel_help_dev13.py`, `test_panel_topology12.py`, and
  extended live dev.13 / matrix e2e / topology v3 / live 12-24 cases.

## Unreleased — grouping joins only physically simultaneous or CT-coincident changes (HB §6.6, §18, DEC-15/19)

A live owner light-off recording (16 manual on→off toggles, 3+ s apart,
distinct context ids) collapsed into one group carrying every toggle and a
dozen reader steps, with all numeric deltas wiped to `None`/missing
(`ambiguous_step`, `temporal_overlap`, `context_id`).  Three fixed-window
grouping rules chained sequential physical switches, and an `ambiguous_step`
mark on one group could poison unrelated groups and real numeric CT deltas.

- **Grouping now joins only physical simultaneity or CT step coincidence**
  (`grouping.py`).  With the cadence-aware step matcher active,
  `GroupConfig.simultaneity_s` (1.0 s) bounds context/HA-change joins (the
  five-soffit cluster fired within 0.19 s; the fastest sequential pair was
  1.51 s), and `GroupConfig.step_coincidence_s` (2.0 s) bounds HA-change to
  reader-step joins instead of the widened 2×`tolerance_s` or 60 s context
  spread.  Same-entity bounce keeps its 2×`tolerance_s` join.  A sequential
  light-off recording now forms 12 groups (11 single lights + the 5-soffit
  cluster), keeping numeric deltas `complete` on their own groups
  (l1 -27.91 / l2 -708.19, sub_l1 -196.83 / bar_fridge -22.04, hrv +6.73,
  main_floor_plug +11.59); pure `form_groups` and existing pinned grouping
  tests are unchanged.  Adds the sanitised `tests/fixtures/owner_light_off_2026_12_25/`
  fixture (provenance README) and failing-first replay
  `tests/unit/test_grouping_owner_light_off_2026_12_25.py`.
- **`ambiguous_step` is group-scoped and relevance-filtered** (`step_matching.py`,
  `grouping.py`, `core/runtime.py`, `realtime/harness.py`).  A step mark for
  group A no longer poisons group B; only a genuinely contended relevant step
  marks both groups.  The runtime and harness wire an optional relevance view
  (mapping + entity-link resolver) so journal steps are filtered to the linked
  subject's most-specific reader and its structural CONTAINS ancestors,
  skipping retired/rejected edges; no view, mapping or linked subject keeps
  the old candidate set, and an unlinked HA event still groups, persists and
  evidences.  Reader-only targets keep distinct readers' numeric deltas and
  join the relevant/closest HA change; already-ambiguous readers stay
  ambiguous; mapping-only promotions refresh the relevance view.  Tests:
  `tests/unit/test_grouping_ambiguous_step_fix.py` (failing-first on `6a93a2d`).

## Unreleased — honest shared lighting CT attribution (contract 4.3.0)

A shared lighting circuit has several candidate-mapped lights and at most one
confirmed light.  The matrix projection previously derived CONFIRMED/DIRECT
cells from any DIRECT mapping metadata, so a candidate/provisional mapping
could show a confirmed watt number for a light the shared CT cannot separate,
and a lifecycle change never refreshed the cells.

- Matrix projection now treats only a CONFIRMED mapping edge as CONFIRMED /
  DIRECT; candidate/provisional/conflicted mappings are PROVISIONAL with
  ``None`` power, retired/rejected mappings are absent from the view's
  observable pairs and the operator, and ``MatrixUpdater`` refreshes affected
  cells when a mapping lifecycle changes (candidate→confirmed or
  confirmed→retired).
- Inference excludes unconfirmed-mapping subjects from the joint solve and
  publishes them as UNKNOWN with ``point_w=None`` and
  ``DeviceEstimate.unavailable_reason = "shared_ct_mapping_unconfirmed"``
  (contract 4.3.0 adds the optional field).  With no confirmed mapping the
  unknown split stays ``None`` (never 0 or negative); a confirmed mapping
  resolves the light's watts and confidence; an event-less group or a group
  with no measured reader delta publishes no fabricated device, group, unknown
  or residual value (HB §18).

## Unreleased — long recorder history queries survive one slow slice

A 168 h placement-discovery query returned `{"skipped": {"reason": "history query
did not complete", "detail": "slice 2 of 14 … failed: TimeoutError"}}` on live
dev.11, with failures at slices 2, 4, 6, 9 and 13 of 14 across attempts. The
history budget `max(60, 2.5 s/h)` was split evenly across the 12 h slices, so
every slice of a 72 h or 168 h query got 30 s (`420 / 14`); one slow slice
discarded the whole window, and no slice was retried.

- **Each history slice now gets up to 60 s** (`HISTORY_SLICE_MAX_TIMEOUT_S`),
  and the caller's `timeout_s` is enforced as a wall-clock deadline over the
  whole history call, not spread evenly up front. The per-hour history budget
  rises from 2.5 s to 5.0 s (`HISTORY_TIMEOUT_PER_HOUR_S`), so 168 h gets
  840 s = 14 slices × 60 s; the gateway and HA client mirror the same number
  (gateway socket-read budget 12000 s for the 2160 h maximum).
- **A failed slice is retried once** after a short backoff
  (`HISTORY_SLICE_RETRIES = 1`, `HISTORY_SLICE_RETRY_BACKOFF_S = 1.0`), within
  the same deadline. A partial window is still never returned: any slice that
  fails twice returns `{}` and names the slice, attempt count and elapsed time
  in `last_history_error`.
- **Stale diagnostics are cleared on every history call** (`403cf0d`): a later
  call made while disconnected or with no entity ids no longer reports the
  previous call's slice error.
- **Retired topology edges are closed at settle and backfilled** (`d6c5232`,
  migration v035): `valid_until` is set when an edge becomes `RETIRED`, and
  existing databases have NULL `valid_until` on retired edges backfilled.

## Unreleased — derived-table retention no longer blocks `/health` or the HA heartbeat

Every 60 s the background derived-table retention job could hold the SQLite
writer lock for 20–40 s on a database with normal history: it rebuilt the
live-group protection set by reading every wide `event_groups` row and then
rescanning it per live group (O(n²)), scanned `event_inference_records` for
active revision-chain records, and probed candidate timestamps on unindexed
columns. `Database.ping()` on `/api/v1/health` waited on the same lock, so the
App watchdog saw 24–40 s health stalls and the HA websocket dropped on a PONG
timeout.

- **Migration v034 adds the retention indexes** (DDL only, idempotent, no row
  or version rewritten): the partial `idx_event_groups_live`,
  partial `idx_event_records_previous`, and `idx_inference_snapshots_created`,
  `idx_ha_events_v3_observed`, `idx_reader_residual_series_at`.
- **Quiet passes do no protection work.** Each derived table first probes its
  indexed age column and skips protection scans, snapshot decoding and write
  transactions when nothing has aged out.
- **Protected rows cannot starve pruning.** Live groups, active records and
  snapshot-cited ids are excluded in SQL before the bounded `LIMIT`, and
  finalized groups seek `idx_event_groups_status` in age order.
- **The writer lock is held per table, not across the pass.** Each table with
  candidates commits its own short transaction, so `/health` and `/snapshot`
  interleave between tables instead of waiting out a multi-second scan. No
  contract change (4.2.0); latest schema was 34 at this change.

## Unreleased — HA integration surface: honest unavailable reasons, human device names and diagnostic categories

The live dev.11 capture found the HA surface diverging from the docs: unavailable
sensors carried no `unavailable_reason` (0/204), 17 of 19 devices showed raw
engine ids, the hub device shared the App's name so 14 whole-home entities got
`_2` ids, unknown power could publish a negative value, and provenance sensors
of device bases that were never re-added kept no `entity_category`. No contract
change (4.2.0).

- **Unavailable reasons survive HA's state calculation.** `capability_attributes`
  is merged even while an entity is unavailable, so the sensor and binary_sensor
  bases expose `unavailable_reason` there (merged with super(), guarded
  `extra_state_attributes` kept for legacy readers) with honest reasons for
  global and group entities (HB §18). Platforms also re-add registered
  entities missing from the current results/groups so restored placeholders
  execute entity code and publish fresh capabilities.
- **Category reconcile and entity-id migration no longer fail silently.** Read
  failures, per-entity update failures and planned/applied/failed counts are
  logged at INFO and startup continues; `entity_migration` still writes only
  `entity_category` during reconcile and never changes unique ids.
- **Unknown/unattributed power is never negative.** A signed residual sum below
  zero is reported as absent; floating-point noise around zero is a real 0 W,
  and the integration guards defensively against an older payload.
- **Device names are humanised** from the engine `display_name`, then the
  `/matrix` label, then a readable fallback, without changing unique_ids or
  entity_id slugs. On setup existing load devices whose registry name is still
  a raw engine id or the readable fallback are updated from the engine label
  through the same pure planner; human labels, `name_by_user` and the App
  device are preserved.
- **The hub device is named "WattMosaic Integration"**, distinct from the App
  device; on setup the old shipped hub name is replaced through an explicit
  hub-only registry update (a user-chosen name and the App device are never
  touched), and existing `_2` entity ids stay untouched pending owner choice.
- **Existing provenance entries get `entity_category: diagnostic`** filled in
  once at setup by `async_reconcile_entity_categories` (only unset categories;
  user-chosen categories and ids untouched) — 110 entities planned on the live
  install.
- Docs in `docs/user_guide.md` and `docs/integration.md` qualify names, ids,
  categories, the hub, restored-entity reasons and unknown power to match the
  shipped behaviour.

## Unreleased — discovery apply is idempotent and startup heals prior auto placements

Re-running discovery placement apply on the live install accumulated state
instead of converging: each applying run promoted a mapping version with only
its own `auto_placement` edges while the earlier auto edges stayed in force as
orphans, the mapping-edge writer used `INSERT OR REPLACE` (rewriting history),
and discovery appended a fresh open `load_state` link per entity per run. The
dev.10 live check found 13 orphan in-force auto edges, 3 subjects with two live
edges and 12 duplicate open discovery links — 28 validator problems that
blocked the repair apply and the toggle (ADR-0049).

- **Prior auto state is retired, never deleted or overwritten.** Each applying
  run closes in-force `declared_by="auto_placement"` mapping edges
  (`lifecycle='retired'`, `valid_until` strictly past `valid_from`) and closes
  open discovery `load_state` links through
  `EntitiesRepository.close_discovery_load_state_links`, keeping the newest
  link. User/non-auto edges and discovery `power_measurement` links are never
  touched, and a subject with an in-force user edge is not auto-placed.
- **New edges are declared with collision-free ids** (`me::<device>-><reader>`
  when free, otherwise the next `-rN` suffix), matching the repair tool.
- **Every applying return path honours the opt-in**, including empty plans and
  short-circuits, which withdraw the prior auto state. `apply: false` or the
  opt-in off writes nothing.
- **Data-only migration v033** heals databases written before this change
  (orphan/duplicate in-force auto edges, duplicate open discovery links) at
  startup, logs the counts, and is a no-op on a clean database. No schema or
  contract change (contract stays 4.2.0).

## Unreleased — a restart resumes step detection instead of relearning noise

With the production default `raw_capture_days: 0` (ADR-0042) there is no
`ct_samples` history, and the restart path only ever seeded P2 from that history.
So after every restart it seeded nothing, primed nothing, and P3 sat in its
`sigma_warmup_samples` (64) gate — ~19 minutes at HA's observed ~18 s CT cadence
in which no step could be detected. A basement-light toggle on the live install
landed inside exactly that blind window.

P2 already had a checksummed snapshot and a place to keep it
(`engine_state.reader_state_v1`); the runtime now uses both (ADR-0048):

- **Periodic, off the fast path.** The maintenance tick hands
  `_persist_reader_state` to the single background executor and P2's own
  10-minute `should_persist()` deadline gates the write, so a 60 s tick costs one
  attribute read when it is not due and `on_reading` never writes. The blob is a
  few KB per reader and does not grow with history.
- **On clean shutdown**, forced past the deadline and after the last samples are
  ingested, so a restart resumes from the newest state rather than from up to ten
  minutes before it.
- **Restored at start, per reader**, after the disabled-sensor reconcile and
  before the `ct_samples` warm start. Only configured, enabled, not-configured-off
  readers are restored, and only when their newest sample is younger than 30
  minutes (the same horizon the warm start uses: a level from a longer outage
  would make the first live sample look like a step). A missing, corrupt or
  older-format blob is ignored and every reader warms up normally.
- **`samples_seen`** counts forward observations that advanced the reader's
  newest observation — never the bounded ring length, never a re-offered
  backfill — so restoring state and then replaying the same `ct_samples` rows
  does not double count the detector's warm-up.

The snapshot no longer carries its writer's `config` (`_SNAPSHOT_VERSION` 2), so
a blob written by a differently configured engine cannot silently change the
restoring engine's hold policy, σ floor, τ or ring bounds; an older blob is
rejected cleanly and the reader warms up. No schema change and no new option:
`raw_capture_days` stays off by default and `ct_samples` stays optional.

## Unreleased — the replay surface now replays real HA evidence

Two defects in the audit replay path (`tools/audit/replay_capture.py`,
`engine/wattmosaic_engine/replay.py`), both of which made a real capture replay
to a well-formed but **empty** derived run:

- **The loader dropped every HA transition.** `load_capture_db` read only
  `ct_samples` and always returned `Capture.ha_messages == []`. The v3 replay
  derives *every* event group from an HA `on`/`off` transition, so a real
  database replayed to zero evidence and zero estimates no matter how much
  reader data it held — silently, because an empty run is valid. It now lifts
  the transitions from `ha_events_v3` (or legacy `device_events` on a pre-v3
  capture), read-only.
- **One transition became one group per frame.** An observation frame is a
  snapshot and carries every HA message received so far, so `_evidence_from_frames`
  re-counted each transition in every later frame: 242 evidence groups for 4
  real transitions on the HB §17 house, and a derived run carrying each subject
  once per duplicate. Evidence is now bound to the transition's
  `(time, entity, state)` identity.

`tests/simulation/test_real_topology.py::test_absent_estimates_are_none_not_zero`
asserted non-empty estimates from a capture whose schema predates the v3 version
tables; replay then uses the simulator's declared scenario, whose entity links
the capture does not share, so the assertion could never hold. It is now gated on
the precondition it actually needs (`requires_v3_capture`) rather than weakened.
Both fixes are pinned by CI-runnable tests that fail on the previous code.

## Unreleased — peak CPU: dense event groups no longer cost O(N²)

The second half of the CPU investigation. Where the pooled-reader change below
fixed the *steady* customer, this fixes the *busy* one: an install whose HA feed
produces thousands of interleaved state changes. A dense event group is normal —
one automation fanning out, a scene, a busy Zigbee network — and the engine
handled each one by rescanning the whole group.

Four hot paths were measured on a production-like peak run (12 readers, 100 HA
events/s, 300 simulated seconds) and are now sublinear:

- **P5 grouping.** `GroupingEngine._Entry` answered every join by scanning the
  group's entire HA event list: `on_ha_event` was 50 000 calls / **354 s** of CPU.
  `_Entry` now carries the indices that question actually needs — a sorted
  `ha_times`, block-min `_TimeIndex` context buckets keyed by `context_id` and
  `context_parent_id`, an interval prefix-max over reader-step onsets, and an
  incremental `max_sub_end`. `_context_target`, `_temporal_target`,
  `_entry_overlaps_step` and `_entry_has_ha_in_window` are now `bisect`/
  bucket queries. Semantics are unchanged and pinned: first matching entry in
  insertion order, direct `context_id` ahead of a parent link, the strict 60 s
  context spread (exactly 60 s does not group), `tolerance_s` widening on both
  sides, and the `max_span_s` gate. A 20 000-sub-event group now takes 0.9 s to
  build where it took 102 s.
- **Model registry.** `active_version` rebuilt a subject's whole version history
  from the repository on every call (one `versions` query plus one `events` query
  per version), and `transition_prior` called it again: ~25 000 + ~106 000 calls,
  **60.5 s** of CPU. Both are memoised per subject (and per `(subject,
  transition)`), with a generation counter so a reader racing an invalidation
  cannot repopulate a stale value. Every lifecycle operation that can change the
  answer — `activate`, `reject`, `rollback`, `mark_polarity_defect`, `freeze`,
  `unfreeze`, `refresh()`, `invalidate()` — clears it, and a test asserts the
  cached and uncached registries give identical answers through a full lifecycle.
- **Candidates.** Source 3 resolved the learned prior once per *(reader,
  sub-event)* pair — each a registry read — so a group cost O(readers ×
  sub-events) database round trips (**60.9 s**). It resolves once per sub-event
  and matches the readers against it; the set of `add` calls is identical.
  Separately, an HA sub-event that references its event by opaque id no longer
  has that id parsed as a device: with `ha_subjects` supplied (the runtime
  always supplies it) subjects come from `ha_entity_links` at the event instant,
  so a dense group no longer invents thousands of devices named after event ids
  and looks up a prior for each.
- **Entity and evidence reads.** `links_for_entity` was called once per HA
  sub-event of every input bundle (214 592 calls / **2.06 s**) and
  `endpoint_revision_at` once per P1 reading (6 000 / **1.40 s**);
  `EvidenceRepository._evidence_columns` ran `PRAGMA table_info` on every window
  upsert. All three are memoised over read-only, append-only rows, keyed on the
  row data rather than a clock, and dropped by the writes that can change them.
  The repositories live in `Repositories._cache` and survive `Database.reset()`,
  so a new `Database._reset_generation` also drops them — otherwise a reset
  install would serve links and revisions from a database that no longer exists.

Publishing a group also re-offered every HA event it held, `INSERT OR IGNORE` per
event in its own implicit transaction: 160 977 calls / **3.675 s**, almost all of
them duplicates of rows already stored. A group's HA events are now written as
one `INSERT OR IGNORE` batch inside a single transaction, and a bounded set of
already-written event ids makes a repeat publish free. Only a committed batch is
remembered, so a failed transaction is retried rather than silently skipped, and
`INSERT OR IGNORE` still arbitrates on the primary key (DEC-17 ring persistence
and the `ha_event_record` provenance are unchanged).

One real bug surfaced while measuring: `on_reader_step` opened a fresh reader
group without computing its deltas, so a group with watts stayed `DETECTED`
instead of reaching `MATCHING` — no `reader_deltas` for inference to solve. Fixed
and pinned by a test.

Measured on the peak harness, per unit of work — the number that matters, because
the engine is no longer saturated and now completes the work instead of
coalescing it away:

| stage | CPU per publish | publishes completed | sub-events processed |
|---|---|---|---|
| before | 4239 ms | 53 | 190 823 |
| + grouping / registry / candidates | 130 ms | 59 | 214 536 |
| + repository memos / batched HA writes | **21 ms** | **1 212** | **7 378 876** |

That is **200× less CPU per publish** while completing 23× more publishes and
34× more sub-events in the same simulated time, on the same workload. Group
inference p95 fell from 269 ms to 59 ms and publish p95 from 382 ms to 20 ms.

## Unreleased — sustained CPU: pooled read connections, not one per query

A reference install was spending a third of its CPU on metadata reads that change
about once a day. `Database._reader()` opened a fresh `sqlite3` connection for
every call. Opening it was cheap (~0.1 ms), but the **first read on a cold
connection** re-parses the schema and faults pages back in: measured 3.84 ms at
an 88 MB database, 2.18 ms at 375 MB and 3.01 ms at 1.1 GB, against ~6 us for the
same read on a warm connection — a 350–470x tax on every `endpoints()`,
`revisions()`, `endpoint_revision_at()`, `links_for_entity()`, `_topology_health()`
and `db.stats()`. Instrumenting the real seams over a production-like run found
~17 of those calls per second (one per sample for the S13 revision, one per
reader per quality tick, one per health/status/snapshot poll).

The seam now lends out a small pool of `query_only` connections
(`READER_POOL_SIZE = 4`) instead of opening one per call. The guarantee the seam
exists for is preserved: each caller still gets a connection to itself, WAL still
keeps readers off the writer, `query_only` still makes "never writes" enforced,
and past the pool size a call still gets its own short-lived connection, so a
long scan never queues a probe behind itself. Reuse is safe because every release
rolls back an open transaction, so the next caller always sees the latest commit.

A lent-out connection is **retired, never closed underneath its thread**.
`close()` and `reset()` legitimately run while background jobs are in flight, and
closing a `sqlite3` connection that another thread is executing on is undefined
behaviour: the first version of this change segfaulted the interpreter in the
full unit run. `_drain_readers` therefore closes idle connections immediately and
only marks in-flight ones stale, to be closed by the thread that owns them when
it returns them. Regression tests cover reuse, overlap, write visibility,
`reset()`, in-flight close, and a concurrent stress case.

Measured on a production-like workload (12 readers, 3 HA events/s, panel at 8 s,
real `EngineCore`, real file-backed SQLite, real aiohttp handlers), CPU per
simulated second fell from **0.1119 to 0.0152 (−86 %)** while doing ~3x the
inference work (85 publishes vs 28); peak mode fell from **0.0922 to 0.0166
(−82 %)**. Three of the caches that were planned to accompany this — endpoint
rows, `db.stats()` and the topology health probe — became redundant once pooling
landed (`endpoints()` 831 us → 41 us, `db.stats()` 34 us) and were dropped rather
than added.

Two further changes were kept because they still pay or remove a stall:

- `Registry`-bound priors in I1 are now resolved once per sub-event instead of
  once per (sub-event, affected reader). The prior cannot depend on the reader,
  and the old loop made source 3 cost O(readers x sub-events) model-registry
  reads — each a database round trip — so a dense group (500 sub-events x 12
  readers) spent more time in the registry than in inference. Candidate output is
  byte-identical; a test pins that the registry read count no longer grows with
  the number of readers.
- `db.prune()` runs on the background executor instead of inline in
  `_maintenance_loop`. The first pass after a long gap is the expensive one
  (measured 1.36 s of synchronous SQLite work) and it was stalling the asyncio
  loop that serves `/health` and therefore the Supervisor watchdog (DEC-37,
  ADR-0033).

Packaging: the container `HEALTHCHECK` interval is now 15 s with
`start-period=45s`, `retries=2` (worst case 91 s, inside the Supervisor's 120 s
window), because every probe is a fresh `python3` process — ~35 ms of CPU on a
development machine and several times that on App hardware, 12 times a minute at
the old 5 s. The panel's matrix-version probe moved from 5 s to 15 s; it only
detects a mapping-version change and triggers the real refetch.

## Unreleased — one CT + one device places (E6, ranked placement consumer)

Auto placement now consumes the confidence-ranked switch→CT hypotheses
(`CorrelationReport.matches`) instead of the gate path's `candidates`, so the
simplest install finally works: one CT, one switch and a single clean on/off
cycle places the device on that row with its measured step. Previously the gate
path rejected that single cycle as `too_few_corroborations` (it needs three
independent pairs) and the plan was empty; the ranked evidence was there and was
discarded one function later.

The write keeps one configurable **auto-place floor** (`AUTO_PLACE_FLOOR`,
default 0.75) as a parameter of `plan_placements`, so ranking everything does not
turn every weak hypothesis into a device. Every refusal the old path made is kept
verbatim — main row, reader owned by a confirmed single-subject declaration,
entity already linked by a user, non-positive measured step — and each now names
the ranking's true reason. A hypothesis below the floor is reported with its
rank, so the panel can say "best match 0.62, below your auto-place floor" instead
of "nothing": the discovery payload gains an additive `ranked` list and per
placement `confidence` plus its seven-component vector. `corroborations` and
`specificity_z` are gate-path vocabulary with no ranked equivalent, so they are
`None` rather than a differently-meaning number under the same name; `off_w` is
`None` because the ranked match measures one median step, not a separate off
measurement (HB §18). No contract change: the single number stays a sort key in
this layer (ADR-0007, DEC-24). `report.candidates` stays for now as a producer
with no production consumer, to be retired once the kernel work lands.

## Unreleased — synchronous topology evidence (E6b, ADR-0045)

Co-sampling is now tracked cheaply in the runtime from sample timestamps: two
readers are co-sampled when at least 90 % of their samples coincide within 2 s.
For co-sampled pairs the T5 ledger uses a **synchronous verdict** measured
across exactly the child's sample pair — no anchored window and no P6 spread
veto — with calibrated support/conflict tolerances. Non-co-sampled pairs keep
the anchored-window verdict. A bounded per-reader pulse ring lets a confirmed
single-sample pulse (a step reversed at the next sample) produce two synchronous
verdicts instead of being dropped as a transient; P3's detector behaviour is
unchanged. Placement applies contrast ranking, discounting a co-sampled parent's
score by its synchronous conflict ratio. The inferred SAME_CONDUCTOR detector is
now wired into the live runtime at aligned rebuilds: an inferred affine copy
enters the T5 ledger through the normal lifecycle (declarations win), and an
inferred alias that reaches STRUCTURAL is suppressed like a declared one.
No contract change; all new fields live in API payload dicts.

## Unreleased — placement and calibrated thresholds (E6a, ADR-0045)

Topology now computes exactly one **placement** per reader at every settle, at
any confidence, for display and diagnostics only: scored by chance-corrected
lift and evidence, preferring the deeper parent in a chain, with high / medium /
low / unplaced bands and a `both_legs` placement for a leg-unidentified child.
The panel hierarchy is drawn from these placements (solid / dashed / dotted
links and explicit confidence chips); the observation operator H is unchanged.
Lifecycle thresholds are calibrated from the reference replay (ADR-0045 amends
DEC-10): PROVISIONAL needs support_w ≥ 2 with r ≤ 0.34, STRUCTURAL support_w ≥ 3
with r ≤ 0.10, and the containment veto needs ≥10 per 1000 informative buckets.
Raw current from the companion ring adds an informative containment veto, a
set-current KCL alongside the power KCL, and per-reader rating classes and role
hints; absent current is a silent skip. SAME_CONDUCTOR can now be inferred from
a non-co-sampled affine copy, and the leg classifier never uses a reader's own
voltage group. No contract change; all new fields live in API payload dicts.

## Unreleased — dynamic topology (contract 4.0.0, ADR-0043)

Topology is now dynamic: an edge's state is recomputed from recent evidence at
every settle and can move up or down. The topology `CONFIRMED` state is renamed
`STRUCTURAL` and means only that H uses the edge right now; mapping confirmation
is unchanged. Evidence decays by verdict count (never wall clock), the sticky
structure-decision lock is gone, and inferred topology versions are debounced.
The confirmation vocabulary is removed from the engine API, learning gate, HA
integration and panel; edges now publish their state, strength and conflict
ratio, and the pin is the only freeze. Migration v029 rewrites stored topology
lifecycles and seeds decaying evidence weights; no mapping row is touched.

### Companion quantities, live factors and voltage-sag legs (contract 4.1.0, ADR-0044)

A CT reader can now declare the monitor's voltage, current and power-factor
entities. The integration resolves them on the same HA device and sends the
entity ids with the endpoint declaration; the engine never reads HA's
registries. Companion samples update a per-reader record and a bounded ring,
are never readers, and annotate a power sample only when at most 30 s old.
An hourly background job derives monitor-applied factors from the aligned
series (never overwriting a user factor), and an aligned-rebuild-only classifier
assigns each reader a mains leg (`L`/`R`/`both`/`unknown`) and a branch-current
tag used as T5 tie-breaks and vetoes. Migration v030 adds the optional endpoint
columns; the schemas are regenerated for contract 4.1.0.

## v0.3.0-dev.73 — 2027-01-02 (development channel)

Automatic development build.

### Changes

- docs(release): dev.73 release notes
- Merge dev73-drill-counts: item 480 cell drill footer uses contradictions_total + names mapping-history transitions
- fix(panel): name mapping-history transitions and use published contradictions_total in cell drill footer (dev.73 item 480)
- test(panel): pin cell drill footer counts against published contradictions_total (dev.73 item 480)
- docs(release): correct dev.72 strip grid-cell wording to the neutralised current view

## v0.3.0-dev.72 — 2027-01-02 (development channel)

Automatic development build.

### Changes

- docs(release): dev.72 release notes
- Merge dev72-panel-honesty: item 479 not-fresh stored-estimate caveat on panel surfaces
- fix(panel): caveat not-fresh stored estimates on every panel surface (dev.72 item 479)
- test(panel): pin not-fresh stored estimate caveat on panel surfaces (dev.72 item 479)
- Merge dev72-ct-class: item 478 carried CT classification only from load-circuit scopes
- fix(engine): classify carried CT contradictions only from load-circuit readers (dev.72 item 478)
- test(engine): pin carried CT classification to load-circuit readers only (dev.72 item 478)
- Merge dev72-panel-implausible: item 478 placed implausible row/cell copy and circuit-scope label picker
- fix(panel): thread endpoint scopes into matrix drills so a panel feed leg is never named
- fix(panel): placed implausible rows never claim not-placed and never name a panel feed leg (item 478)
- test(panel): dev.72 item 478 placed implausible row copy and panel-feed label picker

## v0.3.0-dev.71 — 2027-01-02 (development channel)

Automatic development build.

### Changes

- Merge branch asxzy/dev71-device-detail follow-up (teach panel route guard query-suffix templates, dev.71 item 470)
- fix(panel-guard): treat trailing template placeholders as query suffixes (item 470)
- test(panel): pin query-suffix template resolution in the API route guard (item 470)
- docs(release): dev.71 notes (topology live_diagnostics label on tree/panel, device detail records snapshot pin)
- Merge branch asxzy/dev71-device-detail (dev.71 item 470 device detail/records pinned blast)
- fix(devices): device detail and records honour ?snapshot_id= (item 470)
- test(devices): pin device detail and records to a snapshot (item 470)
- Merge branch asxzy/dev71-topo-label (dev.71 item 469 topology live_diagnostics label)
- fix(topology): label live_diagnostics on /topology/tree, versions rows and panel Topology view (item 469)
- test(topology): pin live_diagnostics on /topology/tree and panel note (item 469)

## v0.3.0-dev.70 — 2027-01-02 (development channel)

Automatic development build.

### Changes

- docs(release): dev.70 notes (stale-reader demotion before older-version branch)
- Merge follow-up: stale-reader demotion before older-version branch (dev.69 item 463)
- fix(engine): stale-reader demotion wins over older-version cell branch (item 463 follow-up)
- test(engine): pin older-version stale-reader cell demotion over dev.36 mapping (item 463)

## v0.3.0-dev.69 — 2027-01-02 (development channel)

Automatic development build.

### Changes

- Merge follow-up: dev.55 fixture pinned at cell stamp (dev.69 item 459)
- test(mapping): pin dev.55 stored-cell reader fixture at the cell stamp (dev.69 item 459)
- docs(release): dev.69 notes (pinned drill freeze, topology pin per version, stale-reader mapping/reason, Quality 0.0 W)
- Merge branch asxzy/dev69-topo-drift (dev.69 item 460 topology placement pin)
- Merge branch asxzy/dev69-quality-stale (dev.69 items 461, 463)
- Merge branch asxzy/dev69-pinned-drill (dev.69 item 459 pinned drill freeze)
- fix(topology): dev.69 item 460 pin placements and edge facts per stored version
- test(engine): dev.69 pin topology placements and edge facts per version
- fix(mapping): clamp pinned drill grid/history/reader timestamps to snapshot.computed_at (dev.69 item 459)
- test(mapping): pinned snapshot drills freeze cell/row/reader timestamps (dev.69 item 459)
- fix(engine): neutralise stale-reader mapping and publish stale_reader_measurement (item 463)
- test(engine): pin dev.69 item 463 stale mapping and reason
- fix(panel): render measured 0.0 W on Quality page as 0.00 W (item 461)
- test(panel): pin dev.69 item 461 zero-watt Quality value formatting

## v0.3.0-dev.68 — 2027-01-01 (development channel)

Automatic development build.

### Changes

- docs(release): dev.68 notes — note dev55 pin fixture alignment
- Merge branch 'asxzy/dev68-plugfix'
- fix(engine): dev.68 gate follow-up (partial-init core, dev55 pin, ruff)
- docs(release): dev.68 notes (measured plug single truth, closet demotion + snapshot row, bounded snapshot scan)
- Merge branch 'asxzy/dev68-plugfix'
- Merge branch 'asxzy/dev68-snapshotperf'
- Merge branch 'asxzy/dev68-closet'
- fix(engine): dev.68 measured plug live consistency
- test(engine): dev.68 failing-first pins for measured plug live consistency
- fix(engine): bound /snapshot cold estimate scan on subject index (dev.68)
- fix(dev68): demote placed concrete-blocked cells and surface them on /snapshot
- test(dev68): failing-first pins for placed concrete closet matrix demotion and /snapshot row

## v0.3.0-dev.67 — 2027-01-01 (development channel)

Automatic development build.

### Changes

- Merge dev.67 engine follow-up: hb17 walkthrough expectations for measured-cell noise
- test(e2e): walkthrough allows the measured plug cell to track its reading (dev67 E1)
- docs(release): dev.67 notes (measured reader arithmetic, demoted mapping status, topology hysteresis, drill Refresh, zero-cell caveat, shower hero, residual titles)
- Merge dev.67 panel: drill Refresh, zero-cell caveat, shower hero, residual titles (item 443)
- Merge dev.67 engine: measured-reader arithmetic + demoted mapping status (item 442)
- Merge dev.67 topology churn fix (item 224)
- fix(panel): reader_residual row drill title uses declared reader label (P4)
- fix(engine): republish exclusive measured changes and demote mapping status (dev67 E1/E2)
- fix(panel): keep Matrix drills on refresh, zero-cell off-tree caveat, labelled shower hero
- test(engine): pin dev67 plug arithmetic and demoted mapping status
- test(panel): add failing-first dev.67 regressions (P1/P2/P3)
- fix(topology): sticky same-conductor and established-parent hysteresis, stop residual publish-on-drift (item 224, dev.67)
- test(topology): pin dev.67 residual publish-on-drift (item 224, dev.67)

## v0.3.0-dev.66 — 2027-01-01 (development channel)

Automatic development build.

### Changes

- style(tests): sort imports in dev.66 panel test (ruff I001/F401)
- docs(release): dev.66 notes (pinned drills read layer, snapshot names + stairs reason, row-drill caveat, strip note, scene parity, hero copy, model line)
- Merge dev.66 panel: row-drill caveat, strip note gate, scene parity, hero copy, model line, Help glossary, topology unplaced names (item 429)
- Merge dev.66 engine pin amendments (E2/E3 read-view pins)
- test(engine): align dev.66 read-view pins for E2 reason and E3 display name
- feat(panel): dev.66 optional help glossary entry and visible unplaced device names on /topology
- fix(panel): dev.66 row-drill caveat, CT note, scene parity, hero copy and model line (REPORT findings 2-5)
- test(panel): add failing dev.66 regressions for row drills, CT note, scene parity, hero copy and model line
- Merge dev.66 engine: pinned matrix drills apply read layer, /snapshot reasons + display names (item 428)
- fix(engine): apply snapshot read layer to pinned matrix drills and /snapshot rows
- test(engine): pin dev.66 pinned drills and snapshot read view

## v0.3.0-dev.65 — 2027-01-01 (development channel)

Automatic development build.

### Changes

- docs(release): dev.65 notes (newest stored record truth, implausible CT outranks off-tree, stairs parity, confirmed-only numeric record, solver-split precision)
- Merge dev.65 panel: implausible CT outranks off-tree + bar fridge label, stairs parity, confirmed-only numericRec, wording, solver-split precision (item 421)
- Merge dev.65 engine: newest stored record is the read-layer truth, unplaced implausible reason, stairs scene reason (item 420)
- fix(snapshot,matrix): newest stored interpretation record is truth (item 420)
- fix(panel): dev.65 implausible-CT precedence, scene parity, confirmed-only numericRec and solver split precision
- test(panel): dev.65 failing-first panel tests for implausible/off-tree, scene parity, numeric record and solver split
- test(dev65): failing-first pins for newest record truth (item 420)

## v0.3.0-dev.64 — 2027-01-01 (development channel)

Automatic development build.

### Changes

- docs(release): dev.64 notes (carried stored estimate withheld after CT repair)
- Merge dev.64 engine: withhold carried stored estimates whose own readers contradict the load class (item 410)
- fix(snapshot,matrix): withhold carried stored estimates whose own readers contradict the load class (item 410)
- test(dev64): failing-first pins for withheld carried stored estimates after CT repair (item 410)

## v0.3.0-dev.63 — 2027-01-01 (development channel)

Automatic development build.

### Changes

- docs(release): dev.63 notes (implausible CT mapping withheld, unknown basis disclosure, Debug solver-split wording)
- Merge dev.63 item 205: unknown-estimate own-delta/basis disclosure + Debug solver-split wording
- Merge dev.63 panel: implausible CT mapping copy — device page/card, cell drill, next step (item 407)
- Merge dev.63 engine: implausible CT guard, read-layer withholding, append-only repair (item 406)
- fix(panel): explain implausible CT mapping instead of showing an estimate (item 407)
- test(panel): pin dev63 implausible CT mapping copy
- fix(engine): withhold and repair implausible CT class mappings (dev.63 item 406)
- test(engine): pin implausible CT class contradiction (dev63)
- fix(dev63): disclose own reader delta and solver-split basis on unknown rows; Debug side-by-side wording (item 205)
- test(dev63): failing-first unknown-row own-delta/basis and Debug solver-split disclosure (item 205)

## v0.3.0-dev.62 — 2026-12-31 (development channel)

Automatic development build.

### Changes

- docs(release): dev.62 notes (stale vs shared-mapping next step, scene placeholder reason, empty debug count node)
- Merge dev.62 engine: scene placeholder reuses multi_light_scene from newest flat scene flag
- Merge dev.62 panel: stale next step outranks shared-mapping branch; empty Debug records-count node omitted
- fix(panel): stale next step outranks shared-mapping; empty Debug records count omitted
- fix(devices): dev.62 scene placeholder reuses multi_light_scene from newest flat scene flag
- test(panel): dev.62 failing-first stale-vs-shared next step and empty debug records count
- test(devices): dev.62 failing-first scene placeholder reason tests

## v0.3.0-dev.61 — 2026-12-31 (development channel)

Automatic development build.

### Changes

- docs(release): dev.61 notes (reader residuals basis_kind, stale next step, debug records disclosure, events note placement)
- merge: dev.61 panel stale next-step precedence, Debug records pager disclosure, Events coverage note placement
- merge: dev.61 engine additive basis_kind=signed_residual on reader residual points
- fix(panel): dev.61 stale next-step precedence, debug record truncation disclosure, events coverage note placement
- test(panel): dev.61 failing-first tests (stale next-step precedence, debug records disclosure, events note placement)
- fix(api): additive basis_kind signed_residual on reader residual payload (dev.61 Round 15 Chloe F1)
- test(api): failing-first pins for reader residual payload basis_kind (dev.61 Round 15 Chloe F1)

## v0.3.0-dev.60 — 2026-12-31 (development channel)

Automatic development build.

### Changes

- docs(release): dev.60 notes (UNKNOWN cell confidence cleared, bounded reader residuals, panel honesty minors)
- merge: dev.60 panel reader-points residual card + Round 14 honesty minors
- merge: dev.60 engine bounded GET /residuals?reader_id=&limit= (Round 14 F2)
- merge: dev.60 engine clears confidence on non-numeric UNKNOWN matrix cells (Round 14 F1)
- feat(residuals): bounded reader residual points for the device page (dev.60)
- test(residuals): dev.60 failing-first bounded reader residual limit contract
- fix(matrix): clear confidence on non-numeric UNKNOWN cells (dev.60 F1)
- test(matrix): failing-first regressions for unknown cell confidence (dev.60)
- fix(panel): dev.60 reader-points residual card, pinned device matrix row, HA-down banners, has_model next step, debug unknown counters, events coverage note
- test(panel): dev.60 failing-first honesty tests (reader points, pinned row, banners, debug wording, events note)

## v0.3.0-dev.59 — 2026-12-31 (development channel)

Automatic development build.

### Changes

- docs(release): dev.59 notes (snapshot_id replay decodes point-bounds snapshots)
- merge: dev.59 engine snapshot_id drill replay decodes persisted point-bounds snapshots
- fix(matrix): decode persisted snapshot replay through shared point-bounds repair (dev.59)
- test(matrix): dev.59 failing-first pinned drill replay of persisted point-bounds snapshots

## v0.3.0-dev.58 — 2026-12-31 (development channel)

Automatic development build.

### Changes

- chore(schemas): regenerate result_id description after dev.58 full-content hash
- docs(release): dev.58 notes (grid/drill snapshot parity, Debug/device honesty, full-content result_id)
- Merge asxzy/dev58-panel-debug (dev.58 panel Debug/device/Overview/matrix honesty fixes)
- fix(panel): dev.58 Debug attribution/revision honesty, matrix dash, device freshness/residual card, single overview unknown phrase
- Merge asxzy/dev58-engine-grid-drill (dev.58 grid/drill snapshot parity + estimated cell freshness)
- fix(matrix): pin grid/drill snapshot view and decay estimated cell freshness
- test(panel): dev.58 failing-first honesty tests for Debug, Matrix drill, Devices, Overview, residual card
- Merge asxzy/dev58-engine-state (dev.58 clear stale confidence on non-numeric UNKNOWN rows)
- fix(engine): clear stale confidence on non-numeric UNKNOWN read rows (dev.58 F-A)
- test(panel): failing-first dev.58 snapshot_id drills and dated residual note
- Merge asxzy/dev58-engine-result-id (dev.58 result_id full-content hash)
- fix(contracts): hash full result payload into result_id (dev.58 F8)
- test(matrix): failing-first dev.58 grid/drill parity and estimated freshness
- test(engine): pin dev.58 F-A empty confidence on non-numeric UNKNOWN read rows

## v0.3.0-dev.57 — 2026-12-31 (development channel)

Automatic development build.

### Changes

- docs(release): dev.57 notes (exact device-name rename matching, live link repair)
- Merge asxzy/dev57-link-fix (dev.57 safer rename matcher + live load_state link repair)
- fix(discovery): safer load_state rename matcher and live-link repair pass (dev.57)

## v0.3.0-dev.56 — 2026-12-31 (development channel)

Automatic development build.

### Changes

- docs(release): dev.56 notes (renamed HA state-entity link reconciliation)
- Merge asxzy/dev56-stale-links (dev.56 stale renamed HA load_state link reconciliation)
- fix(ingestion): reconcile stale load_state links after HA rename (dev.56)

## v0.3.0-dev.55 — 2026-12-31 (development channel)

Automatic development build.

### Changes

- docs(release): dev.55 notes (single-light noise isolation, cell freshness consistency, Debug copy)
- Merge asxzy/dev55-single-light-noise (dev.55 single-light noise isolation)
- fix(inference): isolate single clean light CT step from reader noise
- Merge asxzy/dev55-panel-residuals (dev.55 freshness + Debug residuals)
- chore(panel): drop unused Debug unknown placeholder local
- fix(panel): show decayed cell freshness, measured-reading copy and honest Debug counts
- fix(engine): decay stored cell freshness in read view and keep fresh direct measured readings

## v0.3.0-dev.54 — 2026-12-30 (development channel)

Automatic development build.

### Changes

- Merge asxzy/dev54-gate-fixes (dev.54 gate fixes)
- test(panel): dev.54 update device-footnote pin for the no-estimate foot (F10)
- fix(engine): dev.54 hold the shared DB lock across put_record transaction
- test(engine): dev.54 failing-first pin for put_record shared-connection lock race
- Merge asxzy/dev54-engine-primed-write-b (dev.54 F4)
- fix(engine): dev.54 F4 primed evidence row never stores confirmed or numeric unknown
- test(engine): dev.54 F4 failing-first pins for primed-only write path
- Merge asxzy/dev54-engine-stale-honesty (dev.54)
- feat(engine): dev.54 F3 additive known-contribution detail on reader totals
- fix(engine): dev.54 F2 cell-drill contradictions describe current mapping generation only
- fix(engine): dev.54 F1 decay stale freshness in snapshot/device read views
- test(engine): fix dev.54 F2 pin fixtures (UNKNOWN cell has no point; 8 seeded rows)
- test(engine): dev.54 failing-first pins for stale freshness, history contradictions, known contributions
- Merge asxzy/dev54-panel-minors (dev.54)
- fix(panel): dev.54 follow-up non-numeric loss caveat, device residual basis_kind, singular candidate
- test(panel): dev.54 follow-up failing-first pins (non-numeric loss caveat, device residual basis, candidate grammar)
- fix(panel): dev.54 Round 11 wording and count honesty (F3-F10)
- test(panel): dev.54 failing-first pins for Round 11 panel minors (F3-F10)

## v0.3.0-dev.53 — 2026-12-30 (development channel)

Automatic development build.

### Changes

- Merge asxzy/dev53-panel (dev.53)
- fix(panel): dev.53 honesty for events/debug, devices foot, overview unknown copy, diagnostics, learned model wording
- Merge asxzy/dev53-engine-matrix (dev.53)
- Merge asxzy/dev53-engine-events (dev.53)
- Merge asxzy/dev53-engine-coverage (dev.53)
- fix(matrix): honest age/freshness and retired-cell detail for synthesized cells
- test(matrix): pin dev.53 synthesized-cell age and retired-detail honesty
- fix(events): honest primed-only HA groups, list basis agreement, per-record confirmed_basis (dev.53 E3/E4/E5)
- fix(diagnostics): dev.53 E6/E7 honest endpoint coverage counts and residual basis labelling

## v0.3.0-dev.52 — 2026-12-30 (development channel)

Automatic development build.

### Changes

- Merge asxzy/dev52-gate-fix (dev.52 gate: window supersede finalize, harness hook, rebind guard)
- test(simulation): update accuracy_v3 HB17 unknown-load floor to dev.52 measured 0.007290 kWh; pin CONFIRMED-only unknown
- fix(events): finalize superseded windows, wire harness finalize hook, require finalized evidence on rebind (dev.52 gate)
- test(events): dev.52 gate fix failing-first checks for window supersede finalize, harness hook and rebind honesty
- Merge asxzy/dev52-engine-events (dev.52)
- fix(events): dev.52 primed-only never confirmed, confirm on finalized evidence, window_end clamp on every row (dev.52 F1/F2/F3/F5)
- Merge asxzy/dev52-panel (dev.52)
- Merge asxzy/dev52-engine-state (dev.52)
- fix(engine): gate unknown provenance, synthesize missing numeric cells, tie quality freshness to status
- test(events): dev.52 failing-first confirmation/finalization/window clamp checks
- test(engine): pin dev.52 unknown provenance, cell consistency and quality freshness
- fix(panel): dev.52 honesty rendering fixes across debug, diagnostics, devices, overview, matrix, events and help
- test(panel): failing-first dev.52 honesty checks

## v0.3.0-dev.51 — 2026-12-30 (development channel)

Automatic development build.

### Changes

- Merge asxzy/dev51-panel-honesty (dev.51)
- fix(panel): align quality, events and debug with dev.51 engine payloads
- Merge asxzy/dev51-engine-consistency (dev.51)
- Merge asxzy/dev51-engine-events (dev.51)
- Merge asxzy/dev51-engine-stale (dev.51)
- feat(quality): report unread enabled endpoints in quality, stale_sources and diagnostics
- fix(events): reconcile reader_deltas with finalized evidence, guard primed-only confirmation, clamp window_end at close, state confirmed basis
- fix(engine): dev.51 consistency — unknown_w provenance, placeholder and matrix snapshot stamps
- test(quality): dev.51 unread endpoint coverage failing-first pins
- test(events): dev51 failing-first coverage for finalized deltas, primed-only confirmation, window clamp and confirmed attribution
- fix(panel): dev.51 honesty caveats, coverage, versions and attribution copy
- test(dev51): failing regressions for unknown_w provenance, placeholder and matrix snapshot stamps
- test(panel): dev.51 honesty failing-first tests (D items 1-9)

## v0.3.0-dev.50 — 2026-12-30 (development channel)

Automatic development build.

### Changes

- Merge asxzy/dev50-endpoint-reconcile (gate fixes: perf benchmark reader resolver, test lint)
- fix(dev): bind perf benchmark reader resolver and drop unused test imports
- Merge asxzy/dev50-endpoint-reconcile: reconcile renamed endpoint entity ids, drop fabricated power reader ids
- Merge asxzy/dev50-engine-crash: engine supervision, DDL-only migration backup skip, snapshot hash dedupe, drop redundant residual index
- fix(discovery): reconcile renamed endpoint entity ids and drop fabricated power reader ids (dev.50)
- test(discovery): failing coverage for dev.50 endpoint rename reconciliation and unowned power readings
- docs(addon): document engine supervision and Supervisor watchdog default
- fix(storage): strip residual at timestamp from snapshot content hash
- fix(storage): skip full backup for DDL-only v038 and dedupe volatile snapshot fields
- fix(addon): supervise and restart the engine from run.sh
- fix(storage): drop redundant residual-series index in migration 38

## v0.3.0-dev.49 — 2026-12-30 (development channel)

Automatic development build.

### Changes

- Merge asxzy/dev49-release-tags: keep git tags when pruning old prerelease Releases
- fix(release): keep git tags when pruning old prereleases
- Merge asxzy/dev49-engine-cell: dev.49 engine — scoped cell retirement, store hydration, bounded SQL cell_detail
- Merge asxzy/dev49-panel: dev.49 panel — Debug revision truth, per-row stale cue, reader labels, UTC dates, residual disclosure, cell-vs-history note, topology hidden counts
- fix(mapping): dev.49 bounded SQL cell_detail, cell-version index, release notes
- test(mapping): dev.49 failing pins — cell_detail bounded in SQL/decode
- fix(mapping): dev.49 hydrate MatrixStore current cells read-only on construction
- fix(mapping): dev.49 scope stale-cell retirement to the update's operator rows
- test(mapping): dev.49 failing pins — retire scope is the update's operator
- fix(panel): dev.49 panel fixes — per-row stale cue, reader labels, UTC ago, negative residual and mapping-history disclosure, topology hidden-edge counts
- fix(panel): dev.49 Debug revision truth — compare record computed-for egr, status-differs hint

## v0.3.0-dev.48 — 2026-12-30 (development channel)

Automatic development build.

### Changes

- Merge asxzy/dev48-panel: dev.48 panel — Events tab, export note, stale records, UTC stamps, totals labels, freshness
- Merge asxzy/dev48-payload: dev.48 engine B — bounded cell drills, placeholder updated_at, mapping valid_from
- Merge asxzy/dev48-balance: dev.48 engine A — unknown_w null, matrix==snapshot, reader residual arithmetic
- fix(mapping): dev.48 bounded cell drills, stable placeholder stamps, mapping valid_from
- test(dev48): failing-first pins for cell drill payload bound, placeholder updated_at and mapping valid_from churn
- fix(dev48): balance honesty — keep unknown_w null, fold matrix read view, reader residual arithmetic
- fix(panel): dev.48 Events tab, UTC stamps, stale history cue and copy honesty
- test(dev48): failing pins for balance honesty — unknown_w null, matrix fold, reader residual arithmetic
- test(panel): dev.48 failing-first Events tab, UTC stamps and copy honesty

## v0.3.0-dev.47 — 2026-12-30 (development channel)

Automatic development build.

### Changes

- docs: dev.46 follow-up note — snapshot_v3 closes read-view balance in every case
- Merge asxzy/dev46-recon-a: dev.46 A1 follow-up — snapshot_v3 always closes read-view balance
- fix(snapshot): close read-view balance even when no hydration merge occurs (dev46 A1 follow-up)
- test(dev46): failing pin for snapshot_v3 balance close when no hydration merge

## v0.3.0-dev.46 — 2026-12-30 (development channel)

Automatic development build.

### Changes

- test: relax dev.46 dock-mop wall-clock bounds for loaded full-suite runs
- docs: dev.46 release notes unified (A1 + A2 + panel + perf)
- chore: dev.46 lint fixes + accept numeric cells under provisional/candidate mapping in remaining pins
- test: dev.46 acceptance for source-reader numeric cells under provisional mapping + ruff import tidy
- Merge asxzy/dev46-recon-b: dev.46 matrix numeric cells + shared grid/drill view + current-version provenance
- fix(matrix): publish confirmed numeric estimates on unconfirmed cells and share one current view (dev.46 A2)
- Merge branch 'main' into asxzy/dev46-recon-b
- Merge asxzy/dev46-engine-perf: dev.46 read-path perf (diagnostics, device detail, matrix caches)
- Merge asxzy/dev46-panel: dev.46 panel numeric story coherence + honesty
- Merge asxzy/dev46-recon-a: dev.46 identified_w/residual identity + stale measured plug honesty
- fix(snapshot): count hydrated estimates in identified_w and neutralise stale measured plugs (dev46 A1)
- test(dev46): failing pins for identified_w hydration and stale measured plugs
- fix(panel): dev.46 numeric story coherence and honesty
- test(matrix): dev.46 A2 failing pins for confirmed numeric matrix cells and shared view
- perf(engine): cache MatrixService build and bound cell history copies (dev.46)
- perf(engine): cache read paths for diagnostics, device detail and matrix drills (dev.46)

## v0.3.0-dev.45 — 2026-12-29 (development channel)

Automatic development build.

### Changes

- docs: dev.45 release notes + contract notes (no version bump; CI bumps)
- Revert "Release 0.3.0-dev.45 notes + contract notes"
- Release 0.3.0-dev.45 notes + contract notes
- Merge asxzy/dev45-readpath: AT-17 placeholder-only stored-estimate override
- fix(dev45): only replace known placeholder rows with stored numeric estimates (AT-17)
- Merge asxzy/dev45-panel: dev.45 panel dev.44 confirm fixes (vanity hero, debug deep-link, scene wording, Overview/Diagnostics/matrix copy)
- fix(panel): resolve dev.45 confirm-round contradictions (vanity hero, debug deep link, scene rows, mixed instants, diagnostics, matrix counter)
- Merge asxzy/dev45-readpath: dev.45 engine confirmed-estimate visibility, indexed subject record lookup, off-loop read handlers, reason agreement
- test(dev45): focused v036 migration/backfill coverage
- fix(dev45): indexed subject record lookup, cached confirmed estimates, off-loop reads, reason agreement
- test(dev45): failing-first pins for estimate visibility, read-path latency and reason agreement

## v0.3.0-dev.44 — 2026-12-29 (development channel)

Automatic development build.

### Changes

- Merge asxzy/dev44-gatefix: dev.44 non-point cell bounds expectation + panel test imports
- test(panel): sort and prune dev.44 panel test imports
- test(matrix): dev.44 non-point cell bounds expectation
- docs: dev.44 release notes + interface contract additive value notes
- Merge asxzy/dev44-panel: scene-first device hero + Debug evidence refs (item 260, dev.44)
- fix(panel): keep negative-transition detail scene-first when newest record is a scene (dev.44)
- Merge asxzy/dev44-autoplace: auto_placement opt-in honored + confirmed estimate visibility (item 259, dev.44)
- fix(engine): honor auto_placement opt-in and surface confirmed estimates (dev.44)
- fix(panel): scene-first device hero and Debug evidence refs (dev.44)
- Merge asxzy/dev44-sharedoff: shared-reader OFF guard + noise floor + concrete published reason (item 258, dev.44)
- fix(negative-records): shared-reader multi-subject OFF guard + noise floor + concrete published reason (dev.44 items 254/256/257)

## v0.3.0-dev.43 — 2026-12-29 (development channel)

Automatic development build.

### Changes

- docs: dev.43 release notes + interface contract additive value notes
- Merge asxzy/dev43-ownleak: own-output safe-suffix predicate + mid-run registry refresh (item 246, dev.43)
- fix(ingestion): refresh registry mid-run so post-prime own entities are skipped (dev.43)
- fix(ingestion): shared own-output predicate covers slug-named per-load diagnostics (dev.43)
- Merge asxzy/dev43-paneldev: device page honesty — scene sibling, learned-model range, old-version record cue (item 242, dev.43)
- feat(panel): dev.43 device page honesty — scene sibling, learned-model range, old-version cue
- Merge asxzy/dev43-panelmd: stamped matrix reader/row drills + neutral Debug revision notice (item 239B, dev.43)
- fix(panel): fetch stamped reader/row drill details; neutral Debug revision notice (item 239B, dev.43)
- Merge asxzy/dev43-devevice: /devices concrete record reasons + scene sibling flag (items 242/243, dev.43)
- fix(devices): reuse newest concrete record reason on placeholders and flag scene siblings (item 242/243, dev.43)
- Merge asxzy/dev43-topochurn: publish coalesced topology transitions once at debounce expiry (item 224, dev.43)
- fix(topology): publish coalesced transitions once at debounce expiry (item 224, dev.43)

## v0.3.0-dev.42 — 2026-12-29 (development channel)

Automatic development build.

### Changes

- docs: RELEASE_NOTES entry + contract 4.4.0 doc fix for dev.42 (items 238, 239)
- Merge asxzy/dev42-engine-api: binary_sensor candidate honesty, matrix detail stamps, evidence topology version (item 239)
- Merge asxzy/dev42-panel-copy: panel copy round 2 — scene/OFF/shared-CT wording, history labels, device cards (item 238)
- feat(contracts): 4.4.0 detail stamps, doc pins, schemas (dev.42)
- fix(engine): candidate binary_sensor honesty, detail stamps, evidence topology version (dev.42)
- fix(panel): scene, mapping and history copy honesty (dev.42)

## v0.3.0-dev.41 — 2026-12-29 (development channel)

Automatic development build.

### Changes

- Merge asxzy/dev41-carryfix: pin declared-carry semantics for live established inferred parents (item 224 dev.41 fix)
- fix(topology): pin declared-carry semantics for live established parents (dev.41)
- docs: RELEASE_NOTES entry for dev.41 (item 231 disjoint grouping evidence)
- Merge asxzy/dev41-groupdisjoint: disjoint reader-step evidence across groups, no duplicate same-reader overlapping steps (item 231)
- fix(grouping): disjoint reader-step evidence across groups and no duplicate same-reader steps in a group (dev.41)
- docs: RELEASE_NOTES entry for dev.41 (items 221 slice B, 224, 229, 230, 233)
- Merge asxzy/dev41-copy: panel copy honesty (mapping-vs-learning blocker, current learning counts, scene wording, mapped-no-cell copy, topology counts + version history) (item 233)
- fix(panel): honest mapping-vs-learning blocker copy, current learning counts, scene wording, mapped-no-cell copy, topology counts + version history (dev.41)
- Merge asxzy/dev41-bothlegs: leg-unidentified both_legs reader drawn once with leg chip (item 230)
- fix(topology): draw a leg-unidentified both_legs reader once with an explicit leg chip (dev.41)
- Merge asxzy/dev41-devices: full device inventory with not_yet_estimated rows and detail 200 (item 229)
- fix(devices): full device inventory and honest not-yet-estimated rows (dev.41)
- Merge asxzy/dev40-topochurn: item 224 topology churn fixes (keep structural parent over provisional rival; retain live established parent in published version)
- fix(topology): retain live established parent in published versions (item 224, dev.40)
- Merge asxzy/dev39-unmapped2: runtime auto-placement for clean single-toggle unmapped lights (item 221 slice B)
- feat(discovery): auto-place clean single-toggle unmapped lights at runtime (item 221)

## v0.3.0-dev.40 — 2026-12-29 (development channel)

Automatic development build.

### Changes

- test(routes): include /devices/{id}/recent-events in route snapshot (item 221)
- docs: RELEASE_NOTES entry for dev.40 (items 221 slice A, 222, 223, 224)
- Merge asxzy/dev39-unmapped2: known-unplaced devices slice A (item 221)
- Merge asxzy/dev40-topochurn
- Merge asxzy/dev40-sceneoff
- Merge asxzy/dev40-mainw
- fix(topology): keep structural parent over provisional rival, stop garage churn (item 224, dev.40)
- fix(read): scene negative rows stay negative_estimate, not identified OFF (item 223, dev.40)
- fix(snapshot): low-confidence placement never nests a structural root reader (item 222, dev.40)
- feat(devices): report linked unmapped devices as known-unplaced (item 221)

## v0.3.0-dev.39 — 2026-12-29 (development channel)

Automatic development build.

### Changes

- docs: RELEASE_NOTES entry for dev.39 items 215, 219, 220
- Merge asxzy/dev39-gatereconcile: keep scene provenance, group sums and unknown load under multi-light rules (item 220)
- fix(inference): keep scene provenance, group sums and unknown load under multi-light rules (item 220)
- Merge asxzy/dev39-unmapped: pin unmapped pot-light placement rules (item 215)
- test(discovery): pin unmapped pot-light placement rules (item 215)
- Merge asxzy/dev39-mainw: main_w excludes nested placed readers + Overview root meters (item 219)
- fix(panel): derive Included meters from placement-aware root readers (item 219, dev.39)
- fix(snapshot): exclude nested placed readers from main_w (item 219, dev.39)
- docs: RELEASE_NOTES entry for dev.39 batch (items 212, 213, 214, 216)
- Merge asxzy/dev39-topores: residual inferred-edge churn mirror/health gate (item 216)
- Merge asxzy/dev39-obsdedupe: one learning observation per group+subject (item 214)
- Merge asxzy/dev39-offid: identified single-light OFF transition (item 213)
- Merge asxzy/dev39-multilight: multi-light scene no single-device attribution (item 212)
- fix(topology): stop residual inferred-edge churn from mirror-blind confirmation
- fix(learning): dedupe learning observations per event group and subject (item 214, dev.39)
- fix(inference): multi-light group must not assign shared-CT step to one toggled light (item 212)
- feat(panel): explain an identified OFF with its measured decrease (item 213)
- feat(negative-records): present a measured clean OFF as identified transition, not just unknown (item 213)

## v0.3.0-dev.38 — 2026-12-29 (development channel)

Automatic development build.

### Changes

- docs: RELEASE_NOTES entry for dev.38 batch (items 196, 197, 202, 203, 204, 206, 207)
- revert(inference): drop item 205 solver-override that broke learning gate (reconcile at publish, not in record)
- Merge branch 'asxzy/dev38-minors': dedupe reader deltas and reconcile unknown delta with own reader delta (items 205, 206, dev.38)
- fix(inference): dedupe reader deltas and reconcile unknown deltas (items 206, 205)
- Merge branch 'asxzy/dev38-negrec': reinterpret stored negative device estimates as unknown at read time (item 204, dev.38)
- Merge branch 'asxzy/dev38-panelrec': newest inference records + panel honesty minors (items 203, 207, dev.38)
- Merge branch 'asxzy/dev38-rebind': deliver CONFIRMED closes from version rebind to inference (item 202, dev.38)
- fix(records): reinterpret stored negative device estimates as unknown (item 204, dev.38)
- fix(panel): show newest inference records and honest quality, buffer and drill copy (items 203, 207, dev.38)
- fix(runtime): deliver CONFIRMED closes from version rebind to inference (item 202, dev.38)
- Merge branch 'asxzy/dev38-topochurn': hysteresis + debounce for inferred edge flips (item 197, dev.38)
- Merge branch 'asxzy/dev38-envelope': step closeness uses P3 onset envelope (item 196, dev.38)
- fix(topology): debounce/hysteresis for inferred edge flips (dev.38)
- fix(grouping): step closeness uses P3 onset envelope (dev.38 single-light)

## v0.3.0-dev.37 — 2026-12-29 (development channel)

Automatic development build.

### Changes

- Merge branch 'asxzy/dev37-refreshrace': only refresh already-published direct readings under active triple (item 189 CI race)
- fix(runtime): only refresh already-published direct readings (189 race)
- docs: RELEASE_NOTES entry for dev.37 batch (items 189-191, 193)
- Merge release 0.3.0-dev.36 into main
- Merge branch 'asxzy/dev37-plug': directly-measured plug confidence identifiable + refresh direct readings under active triple (189)
- Merge branch 'asxzy/dev37-offtree': off-tree rows neutralised + labelled Not in the active topology, reader_totals include all column leaves (190)
- fix(runtime): refresh direct readings under active triple (item 189)
- fix(panel): neutralise off-tree rows and make placement copy conditional (item 190)
- Merge branch 'asxzy/dev37-minors-engine': physical_total agrees with reconciliation, stale_sources dedup, diagnostics learning block, GET /mapping (191 part A)
- feat(mapping): add read-only GET /mapping summary route (item 191)
- fix(matrix): neutralise off-tree cells and include column leaves in reader totals (item 190)
- fix(matrix): physical_total agrees with the published reconciliation (item 191)
- fix(inference): keep measured direct plug confidence identifiable
- fix(diagnostics): carry the same learning block as /status (item 191)
- fix(snapshot): emit stale_sources once per reader with a single reason (item 191)
- Merge branch 'asxzy/dev37-minors-panel': HA-down Overview Main power Not live + reader drawer nested-child residual note (191 part B)
- Merge branch 'asxzy/dev38-stepclaim': churn-only unrelated group cannot claim a reader step (193)
- fix(panel): mark cached Main power not live when HA is down; note nested reader residuals (item 191)
- fix(grouping): churn-only unrelated group cannot claim a reader step (item 193)
- Merge branch 'asxzy/dev37-panel': neutralised cell visual + drill uncertainty reasons + Older version caveat (186,187,169 panel)
- Merge branch 'asxzy/dev37-records': /devices/{id}/records from v3 event_inference_records + panel history card + Debug group link (182)
- Merge branch 'asxzy/dev37-removal2': reader-removal self-heal idempotent + burst coalescing (188)
- Merge branch 'asxzy/dev37-unknown': unknown split identical-support collapse (185)
- Merge branch 'asxzy/dev37-off': OFF negative publish as unknown with reason (181)
- Merge branch 'asxzy/dev37-churn': persist churn reason + legacy read-time classification + churn close record (183,184)
- fix(self-heal): coalesce reader-removal bursts into one version pair and confirm each reader once (item 188)
- fix(records): serve device interpretation chain from v3 event records (item 182)
- fix(runtime): publish negative consumer transitions as UNKNOWN with a reason (item 181)
- fix(grouping): persist churn close reason and reinterpret legacy confirmed rows (items 183-184)
- fix(panel): neutralised cells drop stale visual; drill shows published reasons (items 186, 187)
- fix(inference): reconcile unknown split across identical-support scopes (item 185)

## v0.3.0-dev.36 — 2026-12-29 (development channel)

Automatic development build.

### Changes

- test(panel): pin Date.now for Snapshot quality hint age forms
- fix(panel): neutralised cells drop stale visual; drill shows published reasons (items 186, 187)
- fix(records): serve device interpretation chain from v3 event records (item 182)
- fix(self-heal): coalesce reader-removal bursts into one version pair and confirm each reader once (item 188)
- fix(inference): reconcile unknown split across identical-support scopes (item 185)
- fix(runtime): publish negative consumer transitions as UNKNOWN with a reason (item 181)
- fix(grouping): persist churn close reason and reinterpret legacy confirmed rows (items 183-184)

## v0.3.0-dev.35 — 2026-12-28 (development channel)

Automatic development build.

### Changes

- fix(matrix): keep active service versions authoritative over a lagging snapshot triple (hb17 step10)
- docs(release): dev.36 notes (single-device clean path, no-load churn, unknown split, stale cells, per-cell event association, panel minors)
- Merge branch 'asxzy/dev36-learn': item 163 learning observation churn backstop + clean candidate tests
- Merge branch 'asxzy/dev36-panel': items 164/165/166 panel copy, Debug ids, reader drill totals
- Merge branch 'asxzy/dev36-assoc': item 169 per-cell matrix event_association
- Merge branch 'asxzy/dev36-confirm': item 167 no-load churn must not confirm groups
- Merge branch 'asxzy/dev36-clean': items 170/171 clean candidate non-light + rebind CONFIRMED
- Merge branch 'asxzy/stale': item 161 stale matrix cell neutralisation + header model_set_id
- Merge branch 'asxzy/dev36-unknown': item 162 unknown_estimates own-step scope gating
- Merge branch 'asxzy/dev35': item 155 clean single-light candidate disaggregation (dev.35 base)
- fix(panel): honest diagnostics, history, Debug ids and reader totals (items 164-166)
- fix(matrix): neutralise stale cells in current view
- fix(learning): admit clean single-device candidates and stop churn rejecting samples (dev.36, item 163)
- fix(matrix): per-cell event association on shared readers (item 169)
- fix(grouping): confirm provisional reader groups on version rebind (dev.36 items 170, 171)
- fix(grouping): reject HA churn as a load trigger (dev.36, items 167/163)
- fix(inference): publish unknown deltas only for a scope's own stepped row (item 162; HB §18)
- fix(inference): admit clean single-light candidate mapping on measured CT step (dev.35)
- test(inference): failing-first clean single-light candidate dev.35 pins

## v0.3.0-dev.34 — 2026-12-28 (development channel)

Automatic development build.

### Changes

- docs(release): dev.34 notes (panel polish J1-J5: Overview accounted rule, phone topbar, Diagnostics Refresh, Debug reader members, device-detail footnote)
- Merge branch 'asxzy/dev34': dev.34 panel polish J1-J5 (Overview accounted rule, phone topbar, Diagnostics Refresh, Debug reader members, device-detail footnote)
- test(panel): ruff-clean dev.34 panel tests
- fix(panel): plain device-detail estimate footnote, keep Help link and explanation (J5)
- fix(panel): Debug reader-kind member Subject names the reader via reader_id (J4)
- fix(panel): Diagnostics head-actions Refresh keeps scroll and reloads data (J3)
- fix(panel): fit open-Advanced 390 topbar in the same two nav rows (J2)
- fix(panel): shared accounted-percent rule across Overview tile, poll and notice (J1)

## v0.3.0-dev.33 — 2026-12-28 (development channel)

Automatic development build.

### Changes

- docs(release): dev.33 notes (panel fix pass I1-I5: Overview residual tile poll, Debug provenance, Refresh scroll, residual decomposition, Matrix drill focus)
- Merge branch 'asxzy/dev33': dev.33 panel fixes I1-I5 (Overview residual tile poll, Debug reader provenance, Refresh scroll, residual decomposition, Matrix drill focus)
- fix(panel): return focus to row/reader header on Matrix drill Close/Escape (I5)
- fix(panel): exclude displayed top rows from the residual decomposition disclosure (I4)
- fix(panel): keep scroll position on every in-page Refresh (I3)
- fix(panel): hide raw evidence ids in Debug recorded group members (I2)
- fix(panel): keep Overview residual tile through the 8s poll with a shared residualStat rule (I1)

## v0.3.0-dev.32 — 2026-12-28 (development channel)

Automatic development build.

### Changes

- docs(release): dev.32 notes (panel fix pass H1-H4: navigation/Help/topbar, Overview residual/decomp/HA-down, raw ids/provenance, Devices/Diagnostics)
- Merge branch 'asxzy/dev32-integration': dev.32 panel fixes H1-H4 (navigation/Help/topbar, Overview residual/decomp/HA-down, raw ids/provenance, Devices/Diagnostics)
- test(panel): combined dev.32 H1-H4 behaviour on the live payload
- fix(panel): keep two decimals on the Overview Unknown loads tile across live polls (dev.32 H2)
- Merge branch 'asxzy/redshank': dev.32 H4 Soffit labels/devices detail/channel health
- Merge branch 'asxzy/fix-panel-h3-raw': dev.32 H3 raw ids/provenance
- Merge branch 'asxzy/teal': dev.32 H2 Overview residual/decomp/HA-down
- Merge branch 'asxzy/saltmarsh': dev.32 H1 navigation/scroll/help/topbar
- fix(panel): preserve drill return-focus selector across deep-link re-render
- fix(panel): hide raw ids in Matrix/Topology DOM and show plain provenance (dev.32 H3)
- test(panel): dev32 H4 regressions (Soffit twins, unknown id, Cybertruck bounds, channel health)
- fix(panel): skip detail probes for unknown device ids, plain channel health copy
- fix(panel): plain distinct Soffit South labels and reader-ceiling bounds text
- fix(panel): wrap the topbar nav at <=480px so every tab is visible (dev.32 H1)
- fix(panel): reset scroll on route change and land Help topical links on the entry (dev.32 H1)
- fix(panel): stack Overview residual decomposition at <=480 px (dev.32 H2)
- fix(panel): Overview residual decomposition labels every td (dev.32 H2)
- fix(panel): Overview names Unknown loads and measured residual; HA-down Learning Paused (dev.32 H2)

## v0.3.0-dev.31 — 2026-12-28 (development channel)

Automatic development build.

### Changes

- docs(release): dev.31 notes (panel trust pass: Overview residual/nav, Devices detail, Matrix/Topology/Debug, plain copy/Help/Quality/Diagnostics)
- Merge branch 'asxzy/dev31-integration': dev.31 panel fixes G1-G4 (Overview residual/nav, Devices detail, Matrix/Topology/Debug, plain copy/Help/Quality/Diagnostics)
- test(panel): dev.31 combined cross-fix coverage (G1+G2+G3+G4 on dev.30 payload)
- fix(panel): dev.31 integration — raw-id titles off on Overview and device model meta, plain Help note
- Merge branch 'asxzy/fix-panel-plain-word' into asxzy/dev31-integration
- Merge branch 'asxzy/sanderling' into asxzy/dev31-integration
- Merge branch 'asxzy/dev-31-g3-matrix' into asxzy/dev31-integration
- Merge branch 'asxzy/turnstone' into asxzy/dev31-integration
- fix(panel): restore Matrix drill focus to the matching trigger after Escape/Close re-render
- fix(panel): iterate real DOM children for drill focus and keep version-history raw titles off until Raw IDs is on
- test(panel): tidy dev.31 G3 test imports and lint
- fix(panel): Topology plain edge wording, honest Devices tile split and v1386 label
- fix(panel): keep raw ids out of Matrix and Debug titles/tooltips until Raw IDs is on
- fix(panel): drill drawer is a modal dialog with focus in, restore on close and Escape
- fix(panel): drop bare kind: evidence chips; plain kind label or raw id only
- fix(panel): cell drill shows published estimate, bounds and identifiability instead of cell-evidence-only
- fix(panel): Matrix Which versions? shows fallback sentence (el children array)
- test(panel): dev.31 G3 failing-first tests + dev.30 fixture
- fix(panel): dev.31 G4 make Help search a 44 px control
- test(panel): update pinned dev.31 G1 expectations
- fix(panel): dev.31 G1 overview first-screen trust and phone header
- chore(panel): ruff rename in dev31 G2 test
- fix(panel): dev.31 G2 device detail model gate, phone tables, look-alike names, power sort, raw-id URL
- fix(panel): dev.31 G4 plain-word banner and Diagnostics, Help glossary+search, Excessive noise remedy, 390 models table, raw-id titles
- test(panel): dev.31 G1 failing-first tests and dev.30 live fixture
- test(panel): dev.31 G4 failing-first tests for plain copy, Help search and noise remedy
- test(panel): dev.31 G2 failing-first coverage for Devices/detail fixes

## v0.3.0-dev.30 — 2026-12-27 (development channel)

Automatic development build.

### Changes

- docs(release): dev.30 notes (panel trust pass: Diagnostics, device learned model, Overview residual, raw ids off)
- Merge branch 'asxzy/dev30-integration': dev.30 panel fixes F1-F4 (Diagnostics trust, device learned model, Overview reconciliation, raw ids/a11y/Quality/Topology)
- fix(panel): dev.30 hide remaining raw ids in overview/debug and add combined tests
- Merge branch 'asxzy/fix-panel-dev30-rawids': dev.30 F4 hide raw ids and drill routes
- Merge branch 'asxzy/fix-panel-dev30-overview': dev.30 F3 honest overview residual story
- Merge branch 'asxzy/fix-panel-dev30-learning-surface': dev.30 F2 device learning surface
- Merge branch 'asxzy/fix-panel-dev30-trust': dev.30 F1 panel trust fixes
- fix(panel): dev.30 F3 honest overview residual story and plain annotation chips
- test(panel): dev.30 F3 overview reconciliation, residual and top-consumer expectations
- fix(panel): rename Devices Unknown count, keep ties name-ordered, explain the topology device universes
- fix(panel): surface learned models and plain absent reasons on device detail
- fix(panel): make Quality remedies truthful, link Topology readers, annotate HA-down score
- fix(panel): hide raw ids in Matrix drills and Topology, name Matrix controls, wire drill hash/Escape
- test(panel): browser check for Diagnostics phone readability, 44 px model link and discover route
- fix(panel): plain-name readiness, rejection wording, single Overview notice, discover route
- fix(panel): share snapshot estimate count on Diagnostics and Debug banners

## v0.3.0-dev.29 — 2026-12-27 (development channel)

Automatic development build.

### Changes

- docs(release): dev.29 notes (learning gate noise, untouched-model support, degenerate delta prior, honest learning status)
- Merge branch 'asxzy/dev29-integration': dev.29 learning gate noise, untouched-model support, delta prior, honest learning status (items 106-109)
- Merge branch 'asxzy/fix-honest-learning-status' into asxzy/dev29-integration
- Merge branch 'asxzy/lynx' into asxzy/dev29-integration
- Merge branch 'asxzy/fix-untouched-model-support' into asxzy/dev29-integration
- Merge branch 'asxzy/fix-not-independent-gate' into asxzy/dev29-integration
- fix(runtime): ignore HA noise in the not_independent learning gate
- fix(ingestion): recognise WattMosaic own outputs by prefix without platform metadata
- docs(topology): document SAME_CONDUCTOR canonical -> alias and POST /topology/edges
- fix(topology): store SAME_CONDUCTOR canonical -> alias (source = canonical)
- fix(learning): never turn a one-sample transition delta into a consistency prior
- docs(factor): align factor semantics with shipped wiring
- fix(integration): keep active learning on when an older engine reports blocked with trainable data (dev.29 D)
- fix(panel): never show blocked learning beside trainable observations or an active model (dev.29 D)
- fix(learning): report learning while trainable observations or an active model exist (dev.29 D)
- fix(inference): stop untouched modeled device absorbing shared-CT step

## v0.3.0-dev.28 — 2026-12-27 (development channel)

Automatic development build.

### Changes

- docs(release): dev.28 notes (missing reader evidence never a 0 W estimate or delta prior)
- Merge branch 'asxzy/fix-untouched-device-zero': dev.28 stop missing reader evidence becoming a 0 W delta prior (Item 99)
- fix(learning): stop missing reader evidence becoming a 0 W delta prior
- test(learning): pin synthetic zero-delta observation from missing reader evidence

## v0.3.0-dev.27 — 2026-12-27 (development channel)

Automatic development build.

### Changes

- docs(release): dev.27 notes (grouping reader-step relevance scope)
- Merge branch 'asxzy/fix-group-ha-toggle': dev.27 grouping relevance-scope fix (Item 97)
- fix(grouping): prefer relevant scope when a reader step targets an open group
- test(grouping): pin dev.26 toggle step landing in unrelated HA group

## v0.3.0-dev.26 — 2026-12-27 (development channel)

Automatic development build.

### Changes

- docs(release): dev.26 notes
- Merge branch 'asxzy/fix-item96-learning-honesty': dev.26 learning honesty, status counters, consulted-prior model attribution
- fix(runtime): record real inference runs in status counters
- fix(inference): stamp model_version_id only for consulted priors
- fix(learning): floor the zero-width model-consistency sigma
- test(learning): pin dev.25 zero-sigma consistency and attribution defects
- feat(learning): expose validation metrics in the worker report

## v0.3.0-dev.25 — 2026-12-27 (development channel)

Automatic development build.

### Changes

- docs(release): dev.25 notes
- Merge branch 'asxzy/fix-learning-outlier-blocks' into main
- fix(learning): bound FIXED outlier fraction in validation so one wrong-watt row cannot block
- test(learning): failing-first fixture for one wrong-watt outlier blocking FIXED promotion

## v0.3.0-dev.24 — 2026-12-27 (development channel)

Automatic development build.

### Changes

- docs(release): dev.24 notes
- Merge branch 'asxzy/fix-learning-promotion-theater': learning promotion OFF validation fix + honest readiness
- fix(panel): report validation-blocked promotion readiness with its reason
- fix(learning): report validation-blocked readiness honestly and retain last worker report
- fix(learning): score FIXED OFF transitions against signed transition_delta
- test(learning): failing-first fixture for ready 5/5 theater pot lights promotion

## v0.3.0-dev.23 — 2026-12-27 (development channel)

Automatic development build.

### Changes

- docs(release): dev.23 notes (grouping single-toggle step + learning readiness reporting)
- Merge branch 'asxzy/fix-learning-worker-v3' (Item 84 learning promotion readiness reporting)
- Merge branch 'asxzy/fix-grouping-light-toggle' (Item 83 single-toggle step)
- fix(learning): expose promotion readiness and worker last-job reasons
- fix(grouping): attach reader step to the unique HA group inside its onset envelope (Item 83)
- test(learning): pin why confirmed evidence yields no model version (dev.22)
- test(grouping): failing-first replay of single-touch OFF->ON step landing on HRV group (Item 83)

## v0.3.0-dev.22 — 2026-12-26 (development channel)

Automatic development build.

### Changes

- docs(release): dev.22 release notes (inference term B scope + honest learning status)
- Merge feat-honest-learning-status: honest persisted learning status, diagnostics models summary, panel copy
- Merge fix-inference-regression-no: scope term B sign disagreement to readers observing the candidate
- fix(inference): scope term B sign disagreement to readers observing the candidate
- test(inference): dev.18 regression — unrelated reader negative must not reject confirmed-mapped light
- fix(panel): state persisted learning evidence instead of no-sample copy
- fix(diagnostics): report the live v3 model registry in models summary
- fix(learning): report persisted observations in learning status
- test(learning): pin persisted learning status, diagnostics registry and panel copy (RED)

## v0.3.0-dev.21 — 2026-12-26 (development channel)

Automatic development build.

### Changes

- test(addon): ignore reset while closing probe client on Linux
- test(addon): tolerate Linux Unix-socket reset on closed upstream probe
- docs(release): dev.21 release notes (Supervisor Unix socket transport)
- test(addon): isolate Supervisor socket config tests from repo .env
- merge: item 73 Supervisor Unix socket transport (dev.21)
- docs(addon): Supervisor Unix socket transport notes; gate checks and lint (item 73)
- feat(addon): Supervisor Unix socket bridge, socket websocket, discovery over socket (item 73)
- test(addon): failing-first tests for Supervisor Unix socket mode (item 73)

## v0.3.0-dev.20 — 2026-12-26 (development channel)

Automatic development build.

### Changes

- docs(release): dev.20 release notes (grouping matcher narrow-envelope step target)
- merge: item 68 grouping matcher step-to-group window (dev.20)
- fix(grouping): keep two non-coincident narrow-step targets ambiguous
- fix(grouping): narrow-envelope steps pick nearest sequential toggle
- test(grouping): tighten owner replay numeric-delta assertion
- test(grouping): failing-first owner replay with narrow onset envelopes

## v0.3.0-dev.19 — 2026-12-26 (development channel)

Automatic development build.

### Changes

- docs(release): dev.19 release notes (narrower step-detector onset envelope)
- merge: item 64 narrower step-detector onset envelope (dev.19)
- test(topology): anchor the opposite-step window to the narrowed onset envelope
- fix(detection): onset envelope spans last pre sample to trigger sample
- test(detection): failing-first narrow onset envelope tests

## v0.3.0-dev.18 — 2026-12-26 (development channel)

Automatic development build.

### Changes

- docs(release): dev.18 release notes (shared-CT untouched devices, discovery apply no-op, panel polish)
- merge: panel dev.18 polish (raw ids default-hidden, shared counts, matrix clarity, accessibility)
- merge: inference no longer attributes shared-CT power to untouched devices
- merge: discovery apply no-op and converged auto placement (ADR-0051)
- docs(placement): ADR-0051 no-op apply and converged auto placement
- fix(placement): converge auto-placement mapping instead of churning on every apply
- fix(panel): tighten matrix footer and stale line; compact phone banner
- fix(panel): explain stale only when stale cells or readers show; lint test
- fix(panel): dev.18 polish — raw ids default-hidden, shared counts, matrix clarity
- test(panel): dev.18 failing-first coverage for polish findings
- fix(inference): stop attributing shared-CT power to untouched devices
- test(inference): pin untouched shared-CT device never gets invented watts

## v0.3.0-dev.17 — 2026-12-25 (development channel)

Automatic development build.

### Changes

- docs(release): dev.17 panel leftovers release notes
- merge: panel dev.17 fixes (zero-samples/health banners, cell-drill, zero explanation, show-more, 44px tap targets)
- fix(panel): hide expanded show-more control and bring remaining tap targets to 44px
- fix(panel): explain measured zeros and confidence scores; fix lone-pairing grammar
- fix(panel): use live health in Matrix/Quality banners and explain cell-only drills
- fix(panel): show measured progress in the zero-samples banner and merge the first-run notice into the Overview banner

## v0.3.0-dev.16 — 2026-12-25 (development channel)

Automatic development build.

### Changes

- fix(panel): resolve dev.16 merge checks: 44px disclosure targets, argv-safe browser tests, release notes
- merge: panel P1 layout/a11y fixes (persona dev.15)
- merge: panel P0 trust/copy/numbers fixes (persona dev.15)
- fix(panel): lead the Overview Engine card with plain state and hide backend counters in a closed detail
- fix(panel): use live /health for Diagnostics Engine card and collapse Reset database disclosure
- fix(panel): expand the Help glossary and keep raw engine enums in a closed Engine detail
- fix(panel): relate Topology HA device, placed circuit and unplaced measurement counts
- fix(panel): explain Quality score/raw readings and make Raw IDs independent of Diagnostic
- fix(panel): stop no-estimate cards grading Identifiable/Confirmed and disambiguate duplicates
- fix(panel): bound Overview and Topology phone heights under 4,500px
- fix(panel): bound Devices and Data quality lists on phones
- fix(panel): make phone tap targets at least 44px across all six primary views
- fix(panel): make the Matrix grid readable on phones and desktops and tidy its drills
- fix(panel): replace the confirm-placements dead end with honest next steps
- fix(panel): explain reconciliation parts against main and align the unknown loads card
- fix(panel): unify overview counts on the topology universe and stay silent on first-run while HA is down
- fix(panel): render unknown residual watts with one unit
- fix(panel): promote Matrix to a primary tab and keep only Diagnostics/Debug in Advanced

## v0.3.0-dev.15 — 2026-12-25 (development channel)

Automatic development build.

### Changes

- docs(release): record grouping simultaneity and relevance-scoped ambiguous_step fixes
- merge: panel P0+P1 usability fixes (items 59, 26)
- merge: grouping simultaneity + relevance-scoped ambiguous_step (items 61, 23)
- fix(grouping): scope ambiguous_step to relevant readers and contending groups
- docs(fixture): clarify owner context ids and linked flag in light-off README
- fix(panel): every disclosure summary is at least 44 px tall (P1-12)
- fix(grouping): merge only on physical simultaneity or CT cadence ambiguity
- docs(release): document the dev.13 P1 panel fixes in the Unreleased section
- fix(panel): Topology states unplaced counts in payload terms and cuts phone height (P1-12)
- feat(panel): add in-panel Help view with plain-language next steps for unknown values (P1-8)
- fix(panel): Quality issue labels read in plain words and single-channel groups name their channel count (P1-13)
- fix(panel): compute Quality issue counts from payload and show sub-resolution watts honestly (P1-13)
- fix(panel): clipboard failures fall back to a selectable textarea, add JSON export download (P1-11)
- fix(panel): shrink mobile Matrix pinned columns and stop Now column intercepting reader clicks (P1-9/P11)
- fix(panel): route matrix filter and drill deep links, scroll cell drill into view, bound residual decomposition (P1-10)
- fix(panel): device detail derives tier, explanation, confidence and model facts from the v3 estimate (P1-7)
- fix(panel): overview residuals, decomposition and reader chips use disambiguated human names with readable row layout (P1-7)
- fix(panel): quality labels sensor_unavailable and keeps raw issue codes out of titles (P1-7)
- fix(panel): matrix rows and reader headers use human disambiguated labels with human-only titles (P1-7)
- fix(panel): human topology endpoint and hierarchy labels from endpoints and matrix, raw ids only secondary (P1-7)
- fix(panel): device cards show measured status, tier and matrix facts instead of blanket No learned model (P1-6)
- fix(panel): derive device detail from /devices list, never probe missing /devices/{id} or /models/{id} (P1-5)
- fix(panel): bound Topology version history to active + 8, rest behind a closed disclosure
- test(panel): ruff-clean banner tests; release notes for dev.13 panel fixes
- fix(panel): reconcile Overview summary with Reconciliation, plain Topology errors and version fallback
- fix(panel): honest HA-down banner, first-run still-learning copy and live Diagnostics health

## v0.3.0-dev.14 — 2026-12-25 (development channel)

Automatic development build.

### Changes

- merge: long-history discovery + retired-edge valid_until backfill (item 37)
- fix(ingestion): give 168 h history slices 60 s and retry a failed slice once
- fix(topology): close RETIRED edges at settle and backfill NULL valid_until (v035)
- fix(ingestion): clear stale last_history_error on every history call

## v0.3.0-dev.13 — 2026-12-25 (development channel)

Automatic development build.

### Changes

- merge: panel dev.10 defect fixes A-I (item 50)
- merge: HA integration live-apply surface fixes (item 49)
- merge: honest shared-CT projection and attribution (item 30), contract 4.3.0
- docs(release): record live-apply findings for item 34 in Unreleased notes
- fix(device-names): rename existing hub and generated load device names on setup (item 49)
- fix(entity-registry): surface category reconcile failures and refresh restored entities (item 49)
- fix(inference): honest shared-CT projection and attribution
- fix(panel): group and humanise Data quality issues (dev.10 defect H)
- fix(panel): humanise Topology labels, split unplaced counts and bound the lists (dev.10 defect G)
- fix(panel): bound the Matrix grid, humanise headers and drills, flag version skew (dev.10 defect F)
- fix(panel): stop the Overview contradicting itself (dev.10 defect E)
- fix(panel): explain device estimates from matrix cells and stop device-detail 404s (dev.10 defects B–D)
- fix(panel): start the Advanced nav disclosure closed and open it only on demand (dev.10 defects A, I)

## v0.3.0-dev.12 — 2026-12-24 (development channel)

Automatic development build.

### Changes

- docs(release): group the item 34 integration-surface notes under Unreleased
- merge: HA integration surface fixes (item 34)
- merge: indexed, lazy derived retention (item 35, ADR-0050)
- fix(storage): make derived retention indexed, lazy and lock-bounded per table (item 35)
- test(entity-registry): use a synthetic non-ULID config-entry id in the category test
- docs(user-guide): qualify unavailable_reason, names/ids, categories, hub and unknown power
- fix(unknown-power): treat floating-point noise around zero as 0 W, not absent
- fix(entity-registry): fill in diagnostic category for existing provenance entries (P1-3)
- fix(hub-device): name the integration hub 'WattMosaic Integration' to stop _2 collisions (P1 / UI review F4)
- fix(device-names): humanise HA device names from /matrix labels and readable fallback (P1-1)
- fix(ha-entities): expose unavailable_reason via capability_attributes (P1-2)
- fix(unknown-power): never publish a negative unknown load (HB §18)

## v0.3.0-dev.11 — 2026-12-24 (development channel)

Automatic development build.

### Changes

- docs(release): note idempotent discovery apply and v033 healing migration
- merge: idempotent discovery apply and healing migration v033 (item 32)
- fix(discovery): make placement apply idempotent over auto-placement state

## v0.3.0-dev.10 — 2026-12-23 (development channel)

Automatic development build.

### Changes

- merge: group delta attribution and candidate transitions (item 23 partial)
- merge: placement class guard and solo floor (item 25)
- merge: repair and validator tools (item 24)
- merge: persist and restore reader state across restart (item 22)
- merge: integration discovery token confirmation (item 21)
- fix(inference): carry ordered linked HA transition and attrs into candidates
- fix(realtime): scope step ambiguity and keep numeric group deltas
- fix(panel): reconcile P0/P1 — empty states, hidden cards, absent reasons, labels, banner
- merge: UI P1 (status banner, absent reasons, human labels, integration unavailable_reason, docs)
- merge: UI P0 (contract 4.2.0, display_name, Overview/Devices/Matrix/Quality)
- docs: align user-facing guides with contract 4.1.0 and the shipped panel (P1-6)
- feat(panel): group advanced views behind one nav disclosure (P1-5)
- feat(panel): collapse conflicted topology edges and hide empty cards (P1-5)
- feat(panel): cap debug trace lists and space the selected badge (P1-5, P2-2)
- feat(panel): human labels for loads and readers in matrix, debug, discover (P1-4)
- docs: align user-facing guides with contract 4.2.0 and the shipped panel
- fix(panel): mount the Matrix drill host, humanise quality issues and fix footers
- feat(panel): read ReconciliationV3 and DeviceEstimate in Overview and Devices
- feat(contract): add optional DeviceEstimate.display_name (4.2.0) and HA device names
- feat(integration): expose unavailable_reason and diagnostic categories (P1-2, P1-3)
- feat(panel): show absent-value reasons in matrix cells (P1-2)
- feat(panel): plain-language status banner and absent-value reasons (P1-1, P1-2)
- fix(discovery): refuse class contradictions and sub-floor solo placements
- fix(tools): repair attribution gates and report honest light validation
- fix(runtime): resume P2/P3 from persisted reader state after a restart
- fix(integration): accept an API token in discovery confirmation

## v0.3.0-dev.9 — 2026-12-22 (development channel)

Automatic development build.

### Changes

- merge: omit disabled L2/L4 retention options from shipped App options
- merge: topology tree stats and v3 edge strength fixes
- fix(addon): omit disabled L2/L4 horizons from shipped options
- test(addon): pin the Supervisor options/schema contract for L2/L4 horizons
- fix(topology): expose strength and conflict_ratio on /topology/v3 edges
- fix(topology): recompute /topology/tree stats from the placement tree

## v0.3.0-dev.8 — 2026-12-22 (development channel)

Automatic development build.

### Changes

- merge: resource-footprint fixes
- merge: topology audit fixes
- merge: placement audit fixes
- merge: event-pipeline fixes
- fix(placement): surface ranked refusals, groups and manual-confirm actions in the repair plan
- test(topology): pin asymmetric mutual-containment resolution
- fix(tools): report and exit honestly on light-toggle ingestion
- docs: amend DEC-17 for eager HA event persistence and honest HA-only records
- fix(runtime): persist every emitted HA event promptly and record HA-only groups honestly
- fix(ingestion): suppress historical HA events during startup prime
- fix(topology): count in-version inferred edges in the discovery summary
- fix(topology): start edge health on the verdict that makes an edge STRUCTURAL
- fix(placement): stop the light-toggle validator reading deferred evidence as a loss
- fix(topology): read evidence_json in /health edge states
- chore(tests): drop an unused import left by the declaration-carry test
- fix(topology): apply E6 §4/§6 rules on the legacy infer_topology path and expose duplicate fits
- fix(topology): fold inferred SAME_CONDUCTOR runs through the evidence lifecycle
- fix(placement): run the L4 learning gate on the confirmed publish path and report real accounting
- fix(placement): keep group-only evidence out of the learner's device dirty set
- fix(topology): exclude co-sampled legs from live inferred duplicates
- fix(topology): run the live inferred-duplicate detector on the 30 s grid over the whole memory
- fix(topology): bucket inferred-duplicate means by time from the 30 s grid
- fix(topology): accept numpy level series in containment, scaled-copy and co-response checks
- fix(topology): scale only CONTAINS children in the containment series
- fix(placement): persist confirmed event observations to S18 with their real HA transition
- fix(placement): key the steady solve's confidence inputs by subject, not reader
- fix(placement): adopt the stored record chain with real records on restart
- fix(topology): build the fold factor registry from the whole table
- fix(placement): hand runtime inference the event-window samples, HA event and reader quality
- fix(placement): classify an HA state toggle as a state sub-event even when attributes change alongside it
- fix(topology): carry only live declarations into a new topology version
- fix(topology): do not re-emit an inferred duplicate pair a stored row rejects
- fix(topology): only start the duplicate-detector interval after a successful run
- fix(topology): persist inferred SAME_CONDUCTOR edges added by the live fold
- fix(topology): stop double-applying monitor scale in co-sampled sync verdicts
- fix(topology): bound pulse drain and apply monitor factor and beta to co-sampled pulses
- fix(placement): append the inferred result as the record revision so status and reason track the group lifecycle
- feat(addon): expose derived-table and evidence retention as App options
- perf(storage): compress snapshot payloads and evidence samples at rest
- feat(panel): show devices, current power, mapping status and reader totals in the matrix
- fix(matrix): serve reader and physical totals from the snapshot; rebuild rows on new devices
- fix(endpoints): confirming a single-subject scope maps the subject on the endpoint (DEC-05)
- Merge pull request #12 from asxzy/asxzy/improve-ui-for-debugging
- docs(api): renumber the write-route sections after adding GET /samples
- feat(api,panel): add debug trace view and samples read route
- feat(api): declarative write surfaces and runtime-owned learning status
- feat(storage): append-only device and entity-link declaration primitives
- feat(api): map UnprocessableRequest to HTTP 422
- fix(runtime): persist linked HA events when grouping accepts them
- fix(integration): retry failed state-link syncs and expose endpoint entity fields
- feat(tools): add live attribution repair and light-toggle validation
- fix(integration): declare valid load_state links and sync them hourly

## v0.3.0-dev.7 — 2026-12-17 (development channel)

Automatic development build.

### Changes

- feat(realtime): cadence-aware timestamp-lag matching with bounded step journal
- perf(engine): cut sustained and peak CPU; fix replay dropping real HA evidence (#11)
- fix(matrix,tests): keep matrix reads inside budget and make best-match fixture non-degenerate (#10)
- docs(spec): add the minimal HA setup specification
- build(make): add developer entry points for the dev stacks and CI gates
- chore(git): ignore agent tooling state
- fix(correlation): pair readings by the row's own cadence and pool its plateaus
- test(correlation): bound the jitter guard by the estimator's real ceiling
- merge: real-world correlation fixes (bounded tie tolerance, individual evidence over group, guards)
- Merge branch 'asxzy/task-m-guards' into integration/e10-realworld
- Merge branch 'asxzy/task-l-group' into integration/e10-realworld
- feat(placement): individual evidence outranks co-toggle grouping
- test(correlation): add real-world regression guards
- fix(correlation): bound the tie tolerance in absolute watts
- docs(spec): fix the lead-in sentence for the expanded §8a tie table
- fix(correlation): the measured LEVEL decides which tied row is the parent
- docs(spec): task J - the measured LEVEL decides which tied row is the parent
- test(correlation): RED - the LEVEL must settle a parent/child tie, not id order
- feat(correlation): a declared parent/child CT pair places on the child
- docs(spec): task I - a declared parent/child CT pair places on the child
- test(correlation): RED for a declared parent/child CT pair refusing to place
- feat(correlation): a dynamic-watts load reports its running peak
- fix(correlation): a dimmable match reports its full-output draw
- docs(spec): task H - a dimmer reports its full-output draw
- test(correlation): RED for a dimmer placing at the median of its sampled levels
- feat(disaggregation): a co-toggling group is one group at the measured total
- docs(spec): task G - a co-toggling group is one group at the measured total
- test(correlation): RED for a co-toggling group crediting one step to every member
- fix(disaggregation): prune unplaceable rows from a tie before refusing it
- test(correlation): RED for a main row blocking a tie it can never win
- fix(correlation): refuse a lock-step containment of two credible rows
- docs(spec): task E correction — credibility of the contained row decides
- fix(correlation): refuse an unsupported containment instead of preferring the smaller row
- docs(spec): task E decision — scope the refusal to lock-step containment
- docs(spec): task E — containment inferred from watts inverts a sibling scene
- test(correlation): RED for containment inverting a sibling scene; fix ruff I001
- fix(correlation): stop rewarding a container row for being larger
- test(correlation): RED for a containing parent outranking the child that carries the load
- fix(correlation): collapse retry bursts and express nested-row ties
- docs(spec): refresh task B against the landed kernel (rev 2)
- fix(correlation): score the aggregate step, not a per-sample floor
- feat(placement): place devices from confidence-ranked matches
- fix(correlation): score the aggregate step, not a per-sample floor
- docs(spec): scope task C to stop consuming report.candidates
- docs(spec): split the E6 ranking work into three dispatchable tasks
- test(correlation): RED contract for the one-CT one-device case and §8a ranking defects
- feat(correlation): rank switch-to-reader matches by confidence (additive)

## v0.3.0-dev.6 — 2026-11-24 (development channel)

### Fix — boot crash on legacy edge evidence

The engine could fail to start on any install whose stored topology edges carry
the `evidence.source` key that migrations 14 and 15 wrote during backfill.
`EdgeEvidence` has no such field and every contract model forbids unknown keys,
so rebuilding an edge raised `ValidationError: evidence.source  Extra inputs are
not permitted` inside `topology_view`, and the engine died at startup instead of
degrading. Migration 29 made it worse by copying the whole evidence dict forward
when it seeded the decay weights, so the key survived into the current schema.
One affected row was enough to take the install down; the reporter's topology had
16 channels with `paired_ct_id`.

Two changes, either of which alone restores the boot:

- **Read side:** stored evidence is now sanitised against
  `EdgeEvidence.model_fields` before it is splatted into a contract, on every
  stored-row edge path (`_edge_contract`, `_map_edge_contract`, and the core
  `_edge_row` / `_matrix_edge_row` helpers). Valid keys and their values are
  preserved; `extra="forbid"` is untouched, so a genuine contract violation
  elsewhere still raises. The allow-list is read from the model, so a future
  evidence field is accepted immediately.
- **Data side:** migration 31 strips non-contract keys from
  `topology_edges.evidence_json` and `mapping_edges.evidence_json`. It rewrites a
  row only when a key was dropped, so clean rows stay byte-identical, leaves
  unparseable JSON untouched, and is a no-op on re-run.

The legacy `source` value is dropped rather than preserved: it never was a
contract field, and what it recorded is already durable in `declared_by`,
`valid_from`, the deterministic edge id and the derived `relation`. Per-table
counts and the dropped key names are logged at INFO.

## v0.3.0-dev.5 — 2026-11-20 (development channel)

Automatic development build.

### Changes

- ci(release): release on demand via workflow_dispatch, never on push
- fix(packaging): ship inference/evidence_weights.json in the wheel

## v0.3.0-dev.4 — 2026-11-20 (development channel)

Automatic development build.

### Changes

- Merge remote-tracking branch 'origin/main' into feat/realtime-v3
- docs(claude): refresh CLAUDE.md for the contract-3.0 runtime

## v0.3.0-dev.3 — 2026-11-20 (development channel)

Automatic development build.

### Changes

- Merge remote-tracking branch 'origin/main' into feat/realtime-v3
- fix(gateway): answer 404 for nested /ui paths instead of proxying them upstream

## v0.3.0-dev.2 — 2026-11-20 (development channel)

Automatic development build.

### Changes

- fix(tests): Python 3.11 rejects MappingProxyType dataclass defaults; use default_factory

## v0.3.0-dev.1 — 2026-11-19 (development channel)

**This release breaks the API contract: `CONTRACT_VERSION` 2.x → 3.0.0.** It is
the real-time, topology-aware cutover. The **engine and the integration must be
updated together** — a 3.0 engine rejects a 2.x integration, and a 3.0
integration refuses an incompatible contract rather than misreading data. All
product documentation has been rewritten for 3.0, linking the
[technical handbook](docs/specs/realtime-topology-disaggregation/handbook.md)
and its [implementation spec](docs/specs/realtime-topology-disaggregation/README.md).

### Breaking changes

- **Contract 3.0.0.** Legacy contract models, their v2 forms, the legacy HA
  topology-confirmation endpoint and the `/mapping` route are removed. Engine
  and integration are released and upgraded as one unit. Update both together;
  check `x-wattmosaic-contract-version: 3.0.0` on a health response to confirm.
- **`/mapping` → `/matrix`.** The device-by-reader mapping matrix is served from
  `/api/v1/matrix` with drill-down routes (`/matrix/cells/...`,
  `/matrix/readers/{id}`, `/matrix/rows/{id}`). Clients using `/mapping` must
  switch (DEC-28).
- **Discovery no longer creates one device per CT.** A CT is a Measurement
  Endpoint; unexplained load on it is a Reader Residual row or an Unknown Load
  Profile, not a fabricated device. Existing device ids are preserved verbatim,
  so HA entity ids and long-term statistics survive (DEC-04).

### What you will notice in Home Assistant

- **Unknown is shown as unknown, not 0 W.** A device power sensor publishes a
  point only for `MEASURED`, or `ESTIMATED` and `IDENTIFIABLE`; every other case
  (including ALLOCATED shares and non-identifiable members) publishes `None`.
  Non-identifiable subjects get justified bounds as attributes. Past 0 W history
  is **not rewritten**: going forward those sensors leave **gaps** in HA
  statistics, which is the honest representation of what the engine cannot know.
  Energy integration never integrates a null (DEC-25).
- **New group sensors.** Each identified but non-separable device group gets one
  group power sensor on a synthetic "WattMosaic group" device, keyed by a stable
  `group_id`. Adding groups never changes a pre-existing device entity's unique
  id (DEC-25).
- **`MEASURED` via single-subject endpoints.** A confirmed smart plug or
  appliance monitor whose scope is exactly one device reads it directly. A
  circuit CT never qualifies automatically (DEC-05).
- **Four estimate statuses** — `MEASURED`, `ESTIMATED`, `ALLOCATED`, `UNKNOWN` —
  with identifiability reported independently and a seven-component confidence
  vector that is explicitly not a probability.

### Learning and models

- **Legacy learned models retired.** Whole-circuit absolute models are kept
  read-only and flagged `LEGACY_ABSOLUTE`; they are not served as validated power
  and are retrained from device-attributed **delta (ΔP) evidence** (DEC-31).
  `WM_INFERENCE_INTERVAL_S` is deprecated and ignored — the three-loop runtime
  runs inference per event group, not on a fixed timer (DEC-03).

### Storage and retention

- **Raw-sample retention now defaults to 7 days** (was 30). Raw CT samples are
  ~88 % of database growth (≈ 710 MB/day at 30 samples/s), so 30 days meant a
  21–28 GB steady state — too large for Pi-class hosts. The accepted range is
  1–90 days, now mirrored by the add-on `retention_days_raw` option (the add-on
  previously allowed up to 3650, which the engine refused at startup). Evidence
  summaries still live 400 days (DEC-30).
- **Derived tables are now age-pruned.** `inference_snapshots`,
  `event_inference_records`, `ha_events_v3`, `event_groups`/`event_group_members`
  and `reader_residual_series` grew without bound (~69 MB/day, ≈25 GB/year).
  They now have configurable horizons (`WM_RETENTION_DAYS_SNAPSHOTS` / `_RECORDS`
  / `_HA_EVENTS` / `_GROUPS` / `_RESIDUAL_SERIES`; defaults 90/90/90/90/30 days),
  pruned in bounded chunks by the background job (DEC-37). Provenance wins over
  age: rows still cited by the current snapshot, a non-finalized group, or an
  active version/record are never deleted. See [`docs/configuration.md`](docs/configuration.md).

### Upgrading, backup and rollback

- **Automatic pre-migration backup.** Before any migration numbered 13 or above
  the engine writes `<db>.pre-vNNN.<UTC-timestamp>.bak` beside the database
  (after a WAL checkpoint, newest three kept). A failed backup aborts startup —
  a destructive migration never runs without a rollback point.
- **Rollback (DEC-02).** There are **no down-migrations**. To roll back, reinstall
  the previous engine version **and restore the matching pre-migration backup**:
  stop the container, replace `/data/wattmosaic.db` with the `.bak` file, remove
  any stale `-wal`/`-shm` sidecars, then start the older image. Never run an older
  engine against a newer-schema database. If a migration fails mid-apply,
  `user_version` is left unchanged. Legacy tables were archived (renamed
  `*_legacy`, read-only) by migration v025; no table was dropped. See
  [`docs/deployment.md`](docs/deployment.md) for the full procedure.

---

## v0.2.1-dev.42 — 2026-11-18 (development channel)

Automatic development build.

### Changes

- feat(learning): make training and reanalysis realtime on matured events
- feat(ui): poll async discovery jobs instead of blocking the request
- feat(api): run placement discovery as an async background job
- test(mapping): cover the native bulk matrix read and lightweight poll
- perf(ui/api): stop polling mapping/residuals and bulk-read models
- feat(ui): render the matrix as a device-by-reader pivot grid
- fix(mapping): make CTs the reader axis and real devices the matrix rows
- fix(ui): present topology as dynamic instead of confirmation-gated
- feat(learning): make topology dynamic and remove the confirmation gate
- perf(storage): remove the full-table scan from latest-inference-results

## v0.2.1-dev.41 — 2026-11-18 (development channel)

Automatic development build.

### Changes

- feat(ui): add typed-confirmation reset database button
- feat(storage): add a guarded full database reset with safety backup
- fix(disaggregation): coerce LoadShape repr strings without failing the batch
- fix(ui): keep Matrix tab clickable by wrapping nav at mid widths

## v0.2.1-dev.40 — 2026-11-18 (development channel)

Automatic development build.

### Changes

- fix(ui): add a static Matrix nav link so the tab is always visible

## v0.2.1-dev.39 — 2026-11-18 (development channel)

Automatic development build.

### Changes

- feat(ui): add a matrix diagnostic view for the internal process

## v0.2.1-dev.38 — 2026-11-17 (development channel)

Automatic development build.

### Changes

- docs: record final decisions and honest deployment report
- feat(models): implement delayed and always-on response as orthogonal parameters
- docs: reconcile task trackers with completion sprint outcomes
- docs: add final verification report with orchestrator gate evidence
- feat(deploy): add a unified workflow and a post-deploy smoke script
- test: add replay-identical, migration-matrix and performance gates
- test(simulator): add a deterministic builder for every scenario id
- feat(topology): reconcile mapping and inference history after a version change
- feat(ui): render version history, suspected changes and event evidence
- feat(ui): render residual decomposition, mapping and identifiability ranges
- feat(topology): detect configuration changes as suspected typed events
- feat(contracts): add typed status and confidence to configuration changes
- feat(api): expose the derived mapping matrix read path
- feat(disaggregation): publish non-fabricating group estimates with bounds
- feat(disaggregation): publish every inference source used and unused
- feat(disaggregation): derive the device-reader mapping matrix
- feat(contracts): extend the mapping-cell contract for the mapping matrix
- feat(models): generalize adjustable power response beyond dimmable lights
- test(residual): verify the production baseline window and decomposition
- feat(residual): feed a real baseline window into the production residual path
- feat(contracts): settle additive residual-noise and inference-output shapes
- docs: completion gap analysis and dependency-ordered completion plan

## v0.2.1-dev.37 — 2026-11-17 (development channel)

Automatic development build.

### Changes

- Merge pull request #6 from asxzy/feat/retention-horizon-app-options
- feat(addon): expose the L2/L4 retention horizons as app options
- docs: update progress and traceability to actual implementation status
- fix(simulation): correct the state-lag test so a genuine lag is withheld
- feat(models): add the load-shape axis, the device power profile and version reversal
- feat(events): name every event kind, group automations and derive the window on the live path
- feat(electrical): enforce the containment evidence bar and once-only contribution
- feat(topology): version the topology with a deterministic diff
- feat(topology): resolve every edge to one relation kind with an explicit lifecycle
- feat(residual): pin the signed residual, its decomposition and the unresolved state
- feat(storage): add the four-tier registry, per-tier retention and payload encoding
- docs(spec): clarify the two cadence defaults are independent by design
- feat(engine): make the leg pair atomic and publish the reader declaration
- feat(sync): publish the resolved cadence with its source and gate the 2s assumption
- feat(engine): enforce the measurement unit whitelist and phase declaration
- feat(engine): add the machine-readable four-state power label
- feat(contracts): add the circuit-aware topology and evidence contracts
- docs(spec): add the circuit-aware load disaggregation specification set

## v0.2.1-dev.36 — 2026-11-16 (development channel)

Automatic development build.

### Changes

- docs: align the retirement spec with migration v11

## v0.2.1-dev.35 — 2026-11-16 (development channel)

Automatic development build.

### Changes

- docs: add the dedicated-CT retirement specification set

## v0.2.1-dev.34 — 2026-11-16 (development channel)

Automatic development build.

### Changes

- Merge pull request #5 from asxzy/feature/retire-dedicated-device-w1
- test: align the suite with the retired dedicated-CT concept
- feat(integration)!: drop the retired role, monitoring level and mapping step
- feat(panel): drop the retired dedicated-CT wording and gate regression
- docs: retire the dedicated-device vocabulary from shipped docs
- docs: state the branch-only vocabulary and record the supersession
- feat(schemas)!: regenerate the public contract at 2.0.0 and rebase the examples
- feat(api): stop publishing the retired monitoring level
- feat(engine): remove the Level-1 direct measurement path
- fix(electrical): stop the declared split scaling a complete leg pair
- test: close out Wave 2 by re-basing suites onto branch-only CTs
- refactor(contracts)!: narrow CT channels to branch-only and drop dedicated device
- test: adapt six pinning tests to the retired dedicated-device role
- feat(storage): add schema 9 migration retiring the dedicated-device role

## v0.2.1-dev.34 — 2026-11-15 (development channel)

**This release breaks the API contract: `CONTRACT_VERSION` 1.5.0 → 2.0.0.** The
"dedicated device" CT concept is removed in full, including the direct
measurement capability it gated. Read the migration section before upgrading.

### What changed

A CT channel is now `main`, `branch` or `unknown`. There is no fourth role, and
no declaration creates one. A circuit that feeds exactly one appliance is a
`branch` row with exactly one declaring device — the solver already detects that
shape structurally, so the product no longer needs a distinction that only a
person could assert.

`MonitoringLevel` loses `dedicated`. A stored `"dedicated"` declaration resolves
to `unknown` and is then derived from the graph, which yields `shared` for any
device with attribution rows.

`DeviceTopology.dedicated_ct_ids` is gone; attribution lives entirely in
`branch_ct_ids`.

### What you lose, stated plainly

Devices that were previously read directly now report `inferred`. They are still
solved — a device alone on its row gets a whole-row fit — but at the tier their
evidence supports and **without** the former 0.55 direct-measurement confidence
floor. An OFF device on a solo row can now report `unexplained_load_on_device_circuit`
and become `unknown`. That is the honest answer under ADR-0026, and it was
accepted deliberately (ADR-0034).

### Migration

Both migrations run automatically; neither is optional.

1. **Engine database schema v9** demotes stored channel roles to `branch`, moves
   `dedicated_ct_ids` into `branch_ct_ids`, and rewrites stored device
   configurations and historical inference rows so they still validate.
2. **Home Assistant config entry** has its stored CT assignments rewritten on
   upgrade, so a legacy entry does not fail validation.

Existing database rows with `source = "direct_measured"` remain readable: the
enum member is retained, and such rows keep the grade they were given.

### If you have an API client

- `dedicated_ct_ids` in a device payload is gone. Read `branch_ct_ids`.
- `PUT /topology` rejects `ct_type: "dedicated_device"` with a 400.
- `monitoring` never returns `"dedicated"`.
- `GET /health` reports `contract_version: "2.0.0"`.

The generated schemas under `data/schemas/` are regenerated at 2.0.0. If you
validate against them, re-vendor them.

### A note on the decision record's number

The specification authorising this work calls the decision "ADR-0027". It ships
as **ADR-0034**. ADR-0027 (the App panel), ADR-0028 (device links), ADR-0029
(deprecating the declaration), and ADR-0030 through ADR-0033 were accepted first
and are cited elsewhere in `PROJECT_STATUS.md`, so renumbering them to free the
slot would rewrite accepted history. The retirement record takes the next free id
and says so in its own body; ADR-0025 and ADR-0026 carry supersession banners
pointing at it. Nothing about the decision itself depends on the number.

### Not in this release

The App panel still prints the old wording, and the Home Assistant options flow
still offers the old role; both are removed in the immediately following work,
with the config-entry migration above keeping existing entries valid until then.

---

## v0.2.1-dev.33 — 2026-11-14 (development channel)

Automatic development build.

### Changes

- test(correlation): prove the pairing's work is window-shaped, not ratio-timed

## v0.2.1-dev.32 — 2026-11-14 (development channel)

Automatic development build.

### Changes

- docs: record the real 504 cause (blocked event loop), not a timeout budget

## v0.2.1-dev.31 — 2026-11-14 (development channel)

Automatic development build.

### Changes

- test(correlation): measure pairing cost with headroom for a shared runner

## v0.2.1-dev.30 — 2026-11-14 (development channel)

Automatic development build.

### Changes

- perf(discovery): pair transitions by index and keep the loop free

## v0.2.1-dev.29 — 2026-11-14 (development channel)

Automatic development build.

### Changes

- fix(timeouts,panel): follow the work, not the path; recover an expired session

## v0.2.1-dev.28 — 2026-11-14 (development channel)

Automatic development build.

### Changes

- fix(disaggregation): bound configured priors by the row that carries them

## v0.2.1-dev.27 — 2026-11-13 (development channel)

Automatic development build.

### Changes

- Fix a health-probe regression introduced in 0.2.1-dev.26 (the deprecation release). `/health` no longer reads the `device_configurations` table on every poll; the deprecated-declaration list is cached and refreshed only when the topology or a device configuration changes.
- Add a regression test that pins the positive case: a topology *with* a declaration must answer from cache, not from the database.
- Add `WM_DEPRECATE_DEDICATED_DECLARATION` (default true) to silence deprecation notices; it never changes watts.
- Deprecate the manual `dedicated_device` CT declaration. The measurement capability it enables is unchanged and still reports; nothing is auto-converted.
- Expose `deprecations` in engine health diagnostics with the replacement path named.
- Mark the role as deprecated in the setup wizard help text; the option stays selectable.
- Record the decision as ADR-0029, including the evidence that the live install depends on the direct path.

No measurement, threshold, inference or confidence arithmetic changes in this release. Cases that previously reported `direct_measured` still do.

## v0.2.1-dev.26 — 2026-11-13 (development channel)

Automatic development build.

### Changes

- Deprecate the manual `dedicated_device` CT declaration. The measurement capability it enables is **unchanged** and still reports; nothing is auto-converted.
- Emit one deprecation notice per CT at topology install, deduplicated across the three places the declaration is stored
- Expose `deprecations` in engine health diagnostics with the replacement path named
- Add `WM_DEPRECATE_DEDICATED_DECLARATION` (default true) to silence notices; it never changes watts
- Mark the role as deprecated in the setup wizard help text; the option stays selectable
- Record the decision as ADR-0029, including the evidence that the live install depends on the direct path

No measurement, threshold, inference or confidence arithmetic changes in this release. Cases that previously reported `direct_measured` still do.

## v0.2.1-dev.25 — 2026-11-13 (development channel)

Automatic development build.

### Changes

- Add Refoss factor semantics: four explicit measurement bases (`CT_MEASURED`, `MONITOR_REPORTED`, `FACTOR_ADJUSTED`, `ESTIMATED_APPLIANCE_TOTAL`, `UNKNOWN`), per-sample factor-in-force resolution, and refusal to double-apply or apply retroactively
- Add event isolation with `ISOLATED` / `CONTAMINATED` / `INSUFFICIENT_DATA`, configurable analysis offset and isolation window, per-device and per-device-class overrides, and multi-entity to one-physical-device collapse
- Repair the learning concurrency guard: `SampleRejection.CONCURRENT_EVENTS` can now fire (it was unreachable in production)
- Add device-to-CT association discovery with evidence-bearing, versioned relations and explicit ambiguity
- Add circuit classification: `DEDICATED` / `SHARED` / `PARTIALLY_UNDERSTOOD` / `UNKNOWN` with independent per-circuit confidence
- Add residual decomposition: signed, never clamped, baseline/dynamic split, and an explicit unresolved state
- Add conservative CT hierarchy discovery with cycle prevention and declared-edge precedence
- Add versioned inference records (`InferenceRecord`) with algorithm version, revision chain, confidence deltas, reasons and resolvable evidence references
- Add five read-only API routes: `/circuits`, `/relations`, `/devices/{id}/records`, `/residuals`, `/isolation`
- Fix device history always returning empty (`since=utcnow()` excluded every stored row)
- Add simulator factor channels, the Hot Tub regression fixture and 21 household strata with enforced ground-truth separation

Contract version advances to `1.6.0`; schema to migration 10. All changes are additive.

---

## v0.2.1-dev.24 — 2026-11-12 (development channel)

You can now choose how much history discovery reads, and that choice is what
makes shared-light-circuit disaggregation reachable from the panel. **No
measurement, threshold, or fitted wattage changes in this release.**

### The feature was shipped but unreachable from the UI

The Discover button always read **24 hours**. Discovery's evidence grows
strongly with the window, so the default was hiding nearly all of it. Measured
on the production install against real recorder history:

| window | time | placed | groups | groups on light CTs |
| --- | --- | --- | --- | --- |
| 24 h | 14 s | 0 | 3 | **0** |
| 48 h | 20 s | 0 | 14 | 10 |
| 7 days | 155 s | 1 | 76 | **60** |

At the shipped default the panel found **nothing** on the light circuits — the
exact case this whole line of work exists to solve. A week of history finds 60
groups there. The engine had accepted `lookback_hours` all along; only the panel
never asked.

The card now has a **Window** selector — 24 h, 48 h, 72 h, 7 days — defaulting to
24 h so a first look stays fast. The selection is intent, not action: it takes
effect when you press Discover, so a two-and-a-half-minute request cannot start
by accident.

### An apply writes the window you reviewed

The selector would be a trap if the numbers on screen came from one window and
Apply wrote another. The window a run actually read is pinned when the request
starts, and Apply reuses that pinned value — changing the selector afterwards
cannot move a write onto history the card never showed. The footer names the
window the numbers came from, so a result is never anonymous about its evidence.

### A long window says it is long

A week of history measured 155 s on production, and the engine answers only when
the whole window is read. Loading now states that, keeps the spinner moving, and
counts real elapsed time. There is deliberately no percentage or estimate: the
engine reports nothing until it is done, so a progress bar would be invented.

## v0.2.1-dev.23 — 2026-11-12 (development channel)

`dev.22` fixed a false success on Apply and, in doing so, introduced a false
alarm. This release corrects that and two further messages that described a
measurement nobody made. **No measurement, threshold, or fitted wattage changes;
nothing is placed or withheld differently.**

### Discover warned about a write nobody asked for

`dev.22` made the card show the engine's `detail` whenever it was present, to
stop hiding a refusal. But the ordinary **Discover** button is a read-only
request, and the engine answers *any* read-only run that found something with

```json
{"ok": true, "applied": false, "accepted": [ ... ],
 "detail": "apply is false; pass apply=true to write these placements"}
```

So every successful discovery warned **"Nothing written yet — apply is false"**.
The user had not attempted a write; they had pressed Discover. A normal analysis
looked like something went wrong.

The card notice is back to the hard-precondition case only (`ok: false`, where
the run produced no result at all). A refusal explanation belongs to the apply
action that can actually hit it, and `dev.22` already put it there: pressing
Apply with the option off says **"Nothing changed"** and relays the switch to
turn on. Nothing is lost — a refusal can only happen when at least one placement
was accepted, so the Apply button is always on screen when that message exists.

### "No topology" claimed a comparison that never ran

With no active topology the engine answers `ok: false` before reading a single
transition, and every collection in the response is empty. That is
indistinguishable from a completed run that proved nothing — except by `ok`. The
card treated both the same and said *"The engine compared every fixture
transition it has with every branch CT row and found nothing it could prove. That
is a measurement result, not an error."* Nothing had been compared.

The two states now read differently: a hard precondition says discovery could
not run and why; only an `ok: true` run may describe a completed comparison. The
precondition's sentence also appeared twice on the card — once as the notice and
once in the engine notes — so the footer drops a note identical to the detail it
already showed.

## v0.2.1-dev.22 — 2026-11-12 (development channel)

The Discover card no longer claims things that did not happen. Verification on
`dev.21` found one serious false success and three places where the card hid or
mangled the engine's own explanation. **No measurement, threshold, or fitted
wattage changes in this release; nothing is placed or withheld differently.**

### Apply said "Placements applied" when it had written nothing

The Apply button treated any HTTP 2xx as a write:

```js
await post(DISCOVER_PATH, { apply: true });
notify('Placements applied', 'The engine wrote every proven placement ...');
```

But a refusal is a **200 with `applied: false`** — the engine also returns a
`detail` explaining the refusal. With the App option off, pressing Apply told
the user the engine had written every proven placement, when it had written
nothing and the topology was unchanged. That is the worst kind of lie this panel
can tell: it reports a mutation of the user's house that did not occur.

The toast is now chosen by `applied`, not by the status code. A real write keeps
the existing wording (including the honest "the engine writes the proven set
together" for the per-row button). A refusal now says **"Nothing changed"**,
relays the engine's explanation, and adds the one mechanical fact: no placement
was made and the topology is unchanged.

### The explanation was unreachable

The card only rendered `detail` when `ok === false`, but a refusal comes back
`ok: true` with `detail` set — so the one message that tells the user which
switch to turn on was never displayed. With the option off the card showed an
empty result and no reason at all. It now shows `detail` whenever it is present,
with the tone following `ok`: a hard precondition reads as a problem, a refusal
as an explanation. A successful apply sets no `detail`, so it cannot sprout a
spurious notice.

### Raw reason codes in the footer

The card footer printed the engine's `notes` verbatim, which on production was 25
raw strings:

```
Engine notes: light.double_garage: too_few_corroborations light.exterior_exterior_front_fixture: too_few_corroborations ...
```

Entity notes are now phrased with the same table the Withheld rows use, and when
there are many they are grouped by reason with a count, which still states
exactly how many entries each reason covered:

```
Engine notes: 24 entries not placed, by reason: Too few independent transitions
to prove it (15); Several rows could explain it equally well (6); ...
```

Prose notes — the `max_candidates` truncation, panel and alias notes — pass
through untouched, because a count is accurate where title-casing a sentence
would not be.

### "Already written" no longer implies a fresh proof

Both empty-state messages said the fixtures this window *proved* were already
written. An already-declared entity is refused at the candidate layer **before
any measurement**, so in the real run those fixtures were never measured in that
window. The wording now states the mechanical fact — they are refused as
duplicates, so nothing new was placed — and makes no claim either way about
whether a measurement happened.

## v0.2.1-dev.21 — 2026-11-12 (development channel)

The Discover card now explains itself correctly in every state. Three messages
were false after `dev.20` began writing devices, and one of them was made false
by `dev.20` itself. **No measurement, threshold, or fitted wattage changes in
this release; nothing new is placed or withheld.**

### The refusal named a switch that cannot enable it

`dev.20` exposed `auto_placement` as an App option, because the engine requires
two independent consents before it writes:

```python
allow_apply = apply is True and bool(self.config.auto_placement)
```

The refusal message still said

```
auto placement is disabled in the integration options; enable it ...
```

which points at the integration's checkbox. That checkbox only supplies the
first consent (`apply`); it cannot turn on the engine's flag, so following the
instruction never worked. The message now names both consents and where the one
that gates the write actually lives: the `auto_placement` App option, plus
`apply=true` in the request.

### "Nothing placed" blamed the evidence when the answer was "already written"

Applying writes devices. Run discovery again and those fixtures are correctly
refused as `already_declared_state_entity` — the engine will not create the same
device twice — so **Placed** is empty even though the evidence was perfect. The
card said *"No fixture met the evidence bar for a measured placement"*, which is
false in exactly the case where the feature worked.

The empty state now reads the reasons. When everything this window proved is
already written it says so; when the reasons are mixed it claims only that fact
and points at Withheld. The old wording survives as the conservative fallback
for an engine that reports nothing recognisable, so an older engine still reads
correctly.

One further overstatement came out of measuring the real response rather than
reasoning about it: the mixed case had said the *other* rows "did not reach the
evidence bar". On production those 759 rows are 3 already-written fixtures and
756 refusals that were never load candidates at all — plain automations, and
entities Home Assistant marks `config` or `diagnostic`. They were never
measured, so they cannot have missed a measurement bar. The mixed case now makes
no measurement claim about them and defers to each row's own reason.

### Raw reason codes no longer reach the screen

Withheld rows rendered `already_declared_state_entity` as **"Already Declared
State Entity"**. The candidate-refusal codes now read as sentences — a mode
control, a setting rather than a load, the integration's own output, an entity
already configured — and the parameterised `identified_by_aggregate_fit_on_<ct>`
names its circuit. A genuinely unknown future code still falls back to title
case, so a newer engine stays legible instead of showing a blank.

These are copy changes: which candidates are accepted, which are withheld, and
every fitted wattage are untouched. A drift guard compares the panel's phrasing
table against the engine's reason constants, so a new refusal code cannot ship
unexplained.

## v0.2.1-dev.20 — 2026-11-12 (development channel)

The Discover card can now actually create the devices it finds. It has been able
to *find* them since `dev.18`, but the button that writes them could never
succeed on an App install, and once a device was written the tree showed a raw
internal id and a fabricated `0 W`. All three are fixed. **No measurement,
threshold, or fitted wattage changes in this release.**

### The Apply button was not wired to anything

The card's **Apply** posts `apply: true`. The engine requires two independent
consents before it writes:

```python
allow_apply = apply is True and bool(self.config.auto_placement)
```

The second consent came from `WM_AUTO_PLACEMENT`, which the App never set — the
option did not exist in `addon/config.yaml` or the entrypoint's option table. So
on every App install the flag was permanently false, and Apply returned

```
applied: false
detail: "auto placement is disabled in the integration options; enable it and
         pass apply=true to write these placements"
```

— an instruction to enable something that could not be reached. Measured on
production `0.2.1-dev.19` through ingress. The integration's own "Automatically
create devices" checkbox was inert for the same reason: it only supplies the
first consent.

`auto_placement` is now an App option, mapped to `WM_AUTO_PLACEMENT`, **off by
default**. Off is the point: this writes device configurations, and a write must
be something the user asked for. Both switches still have to be on, so the
two-consent design is unchanged — it is now reachable rather than theoretical.
Verified end-to-end against a copy of the production database with the option
enabled: `applied: true`, two fixtures written, both appearing under their
circuits in the tree.

### A device was named after its own id, and shown as 0 W

Two display defects appeared the moment auto placement had written something:

```
[circuit] Refoss - Main Panel Lights CT1 power
  [device] dev_auto_master_ensuite_bathroom_master_ensuite_bathroom_vanity_lights
```

The placement had reported the friendly name — *Master Ensuite Bathroom Vanity
Lights* — but materialisation wrote `name=device_id`, so the tree had only the
slug. The plan now carries the name it was given and stores it on the device row;
applying a second time repairs rows an older build already stored with the id.
When no friendly name exists the engine keeps the id and does not invent one — a
title-cased slug is not a name.

The same node reported `latest_power_w: 0.0, source: "unknown",
sample_count: 0`. The panel's own first design rule is that an unknown device says
*unknown*, not `0 W`; `unknown` is a non-null source, so the node passed the
"measured" test and rendered a fabricated zero. Device nodes now state their
`measurement` (`measured` / `inferred` / `prior` / `none`) and an unmeasured node
carries `latest_power_w: null`. A genuine measured zero is preserved and still
renders as `0 W` — the fix removes the claim, not the reading. The field is
additive and the contract stays at `1.5.0`; `export_schemas.py --check` confirms
the schemas are unchanged.

## v0.2.1-dev.19 — 2026-11-12 (development channel)

Discovering devices over more than a day of history now works. It did not fail
because the analysis was wrong — it was being cut off at 30 seconds by two
separate timeouts before it could finish. Both are fixed. **No measurement,
threshold, or fitted wattage changes in this release.**

### Two 30-second caps, measured

The panel reaches the engine through the Home Assistant ingress gateway, so every
request passes two independent budgets. Both were 30 s, and placement discovery is
one of the few calls that legitimately runs for minutes: it reads a whole-house
recorder window and writes nothing until the analysis is done.

Measured end-to-end on the production install through the panel, before the fix:

| lookback | before |
| --- | --- |
| 24 h | 200 in 9.8 s |
| 48 h | 502 at 30.02 s |
| 72 h | 502 at 30.02 s |
| 168 h | 502 at 30.05 s |

Re-measured with both fixes in place, engine and gateway chained against a copy of
the production database:

| lookback | after | placed | groups |
| --- | --- | --- | --- |
| 48 h | **200 in 10.6 s** | 2 | 11 |
| 72 h | **200 in 14.1 s** | 2 | 19 |
| 168 h | **200 in 43.9 s** | 2 | 31 |

The 168 h request is the proof: it ran for 43.9 s, which the old chain could not
have answered at all. Every reported group fit is bounded by its row's observed
maximum (largest 283.5 W), and `skipped.reason` is `null` at every window — no
window was silently shortened.

The first cap was the gateway's `ClientTimeout(sock_read=30)`. A socket-read
timeout only counts silence, and the engine is silent by design while it works,
so a healthy engine was killed and reported as **"engine is not reachable"** — a
lie about the engine and a misleading one about what to do. The gateway now
derives its analysis budget from the engine's own history formula plus a fitting
allowance (6600 s, which covers the largest window the API accepts, 2160 h), and
distinguishes the two failures: a timeout is now `504 upstream_timeout`, while
"not reachable" is reserved for a connection that actually failed. `/healthz`
keeps a 4 s budget, because it backs the Supervisor watchdog and must not inherit
a seven-minute allowance; a dead engine still gets restarted promptly.

The second cap was the engine's own `DEFAULT_REQUEST_TIMEOUT_S = 30.0`, applied
unconditionally by the auth middleware. The engine had already granted a 168 h
query a 420 s history budget and then killed the request at 30 s before it could
use it. Discovery now has a route-level budget derived from the same constants
(6600 s); every other endpoint keeps the 30 s default, so a hung engine still
frees the panel in under a minute. The two history constants moved to
`engine/wattmosaic_engine/api/timeouts.py` because the API cannot import
`main.py` (which imports the API) — one source of truth, still re-exported from
`main` so nothing else moves.

### Why this is not "just raise the timeout"

A proxy with no bound turns a hung engine into a hung panel forever. These are
still real bounds, sized from measured cost: 6600 s is 15.7× the 420 s the engine
grants a 168 h query and 220× the 30 s that failed, and the connect timeout
stays at 5 s so a genuinely dead container is detected immediately. What changed
is whose budget governs: the endpoint that is defined to be slow, not the default
meant for endpoints that answer in milliseconds.

## v0.2.1-dev.18 — 2026-11-12 (development channel)

The Topology tab can now find fixtures that share a circuit. Before this release
the engine could only attribute a device that had a CT of its own: 28 of them were
found, and the dozens of lights behind the three lighting circuits were invisible.
They are now placed where the measurement supports it, grouped where it does not,
and listed with the reason in both cases. **Measured device watts are unchanged
from v0.2.1-dev.14; this release adds evidence, it does not change attribution.**

### The blocker was candidate starvation, not resolution

The working theory was that a ~9 W LED was below the CT's resolution. That was
wrong by four orders of magnitude. The lighting rows resolve 0.043 / 0.073 /
0.099 W (1σ), so a 9 W step sits 91–209σ above the floor, and the engine recovers
a 10.2 W fixture at 237σ. The `resolution_w: 12.0` reported for the install
belongs to the three `main_load_manager_*` aggregates only; all 33 Refoss CTs are
continuous floats.

What actually blocked the feature was that only **one** of 28 devices declared any
state entity, so the correlation had almost nothing to correlate. Candidate
selection asked the topology which entities it already linked instead of asking
Home Assistant which fixtures exist. It now enumerates `light`/`switch`/`fan`/
`input_boolean` entities and keeps those whose state proves runtime, refusing mode
entities with a reason (ADR-0012) and refusing entities Home Assistant marks
`entity_category: config` or `diagnostic`, which are device settings and telemetry
rather than loads. On the production install that is 178–181 candidates — all 75
lights and all 63 Lutron devices — where there was 1. The range is live state
drifting between runs, not a modelling choice.

### Two tiers, because one of them would have had to lie

**Measured (may become a device).** A fixture is placed only when its own
transitions repeatedly moved one row, in the right direction, by enough, and no
other row moved with it. Two gates were added after measuring 48 h of recorder
data: on/off symmetry ≥ 0.70 and specificity ≥ 20× the next-best row. Every false
positive measured below 0.5 symmetry and ≈ 1× specificity; every trusted pair was
≥ 0.845 and 84–608×. A candidate also has to be *specific*, which is why a scene
that switches ten lights at once places none of them.

**Grouped (never becomes a device).** Where fixtures toggle together their
individual wattages are not identifiable — one step pays for all of them. These
are fitted as an aggregate energy balance and reported as advisory groups. A group
whose members carry a coefficient the fit actually separated is marked
`individually_identifiable: true`; the rest are `false`, and their per-member
wattage stays `null` rather than being divided out of the total. Two numbers that
are true beat six that are not. A group is never written, never counted as user
knowledge, and never raises a confidence tier.

Both are returned by one call:

```
POST /api/v1/discover/placements
```

It is read-only unless you pass `apply: true` *and* enabled auto placement, and it
reports what it refused and why. The Topology tab gains a **Discover devices**
button that shows the three sections — Placed, Groups, Withheld — with the
measured evidence on each row.

### What the production install actually yields

Run against real recorder history, end-to-end through the engine:

| window | placed | advisory groups | largest group |
| --- | --- | --- | --- |
| 24 h | 1 | 6 | 281.7 W |
| 72 h | 2 | 20 | 363.6 W |
| 168 h | 2 | 32 | 283.6 W |

A longer window finds more, and never loses what a shorter one found: 72 h places
the ensuite vanity (75.5 W) and Office Lights (73.1 W), and 168 h keeps both. Every
reported wattage is bounded by the row's own observed maximum.

The honest summary is that this install has *few* separately measurable fixtures,
and the reason is now visible rather than silent: 56 of 81 lights never changed
state in the window, 67% of the transitions that did occur were within 5 s of
another light, and roughly six lights sit on conductors the monitored CTs do not
see. Those limits are properties of the wiring and the schedule, not of the
inference. A longer history helps, but it will not invent evidence that is not
there.

### Fixes

- A fixture placed by tier A is no longer also reported as a group member. Real
  data produced both a measured and a fitted wattage for one lamp.
- `individually_identifiable` now reports what the fit actually identified instead
  of always `false`. Measured at 72 h, 16 of 20 production groups are
  single-fixture and 14 carry an identified coefficient.
- A single-fixture group is withheld as `identified_by_aggregate_fit_on_<row>`
  rather than claiming it co-toggles with another fixture.
- Tier B can no longer emit a group for a `main` or `dedicated_device` row, which
  would have attributed the whole installation, or a second device's circuit, to a
  fixture.
- The Topology tab now distinguishes *measured* from *inferred* devices, so an
  unmeasured fixture no longer shows a bare `—` in the watts column or a green
  "confirmed" pill beside a value that was not measured. Badge tooltips are
  rendered instead of silently dropped, and the engine's `muted` tone is accepted.
- Learning status now names the cause when it is blocked on an unconfirmed
  topology, instead of only reporting the rejection counter.
- The Discover card no longer blankets every group with "not individually
  identifiable". Each row is badged from its own `individually_identifiable` —
  `identified` where the fit separated a coefficient, `grouped` where it did not —
  and the section banner only claims what the rows actually show. A single-member
  identified group shows its measured wattage; no multi-member group ever shows a
  derived per-member figure.

### Four defects the first pass hid

**A device setting was treated as a load.** `entity_category: config` and
`diagnostic` entities were candidates, because they are still `switch`/`light`
domains. On this install that was 229 of 410 candidates: 98 Sonos
crossfade/loudness switches, 92 Frigate camera flags, Roborock child locks, IKEA
buzzer toggles, Ubiquiti status LEDs. None of them draws wall power — a `detect`
flag arms a camera. Worse, the 92 Frigate flags toggle together when one
automation fires, so they merged into a single 92-member "group" that inflated the
row's shuffled null and hid real lighting circuits. Refusing them is a declared
registry rule, not a name heuristic, and it leaves 178–181 candidates: all 75
lights, all 63 Lutron devices, and a largest genuine co-toggle group of 4.

**Adding candidates removed accepted evidence.** The null R² was computed with
unconstrained least squares while the fit used NNLS, and the upper bound drifted as
the design grew: sweeping `max_candidates` 60 → 181 moved the null +0.0475 and
turned an accepted lighting row into a refusal. More evidence producing less output
is indefensible. The null now runs through the same NNLS pipeline as the fit
(same rank cut, same min-norm projection, same residual formula), so it drifts
+0.0120 instead. The gate threshold is unchanged at 0.15 — the estimator was the
bug. The estimator-consistent null is more expensive, so the per-row work was
reduced to keep the two-second budget: the design's eigenbasis is a pure function
of a row's usable mask, and is now computed once per distinct mask instead of once
per row, and a row that cannot clear the R² gate no longer pays for a null it will
never report. Together those took a 32-row, 200-entity install from 3.0 s to
1.4 s, with every coefficient and R² bit-identical to the uncached path.

**A week of history did not fit in a frame.** Placement discovery asks for
`include_attributes`, which makes the response 4.5× larger: 39.7 MB at 24 h, 79.6 MB
at 48 h, 282.5 MB at 168 h. The connection's frame cap is 64 MiB, so any window
past ~40 h closed the socket. Chunking by entity count does not help — a handful of
dense power sensors dominate the bytes. History is now sliced into 12 h windows
(half-open, so a transition on a seam appears once) and merged; the largest observed
request is 20.1 MB, with 3.2× headroom. The cap itself is unchanged: the fix is
smaller requests, not a bigger limit.

**A timeout was reported as an empty recorder.** `history()` returns `{}` for any
failure, by design, so a query that had not finished was indistinguishable from a
recorder holding nothing — and the engine said "no recorded history". Discovery now
distinguishes the two ("history query did not complete", with the cause), gives the
query a budget that scales with the window, and treats any failed slice as a failed
fetch rather than returning the slices that succeeded. A partial window is not a
smaller true answer.

### Upgrading

No database migration. Existing device configurations and topology revisions are
read unchanged; new placements are additive and retractable. Nothing is written
until you press apply.

## v0.2.1-dev.14 — 2026-11-11 (development channel)

The Topology tab now draws the hierarchy the engine already knows, and it draws
it in about a second instead of twelve. The two were the same defect seen from
two ends: the panel was re-deriving structure from CT names, and the scan behind
it was running on the event loop. **Device watts and energy are unchanged from
v0.2.1-dev.13.**

### The hierarchy is computed once, in the engine

The panel used to infer panels, circuits and nesting by parsing entity ids and
friendly names. That guesses, and it guessed wrong: a branch appeared under a
board that does not feed it, devices repeated, and a second monitor on the same
service entrance looked like a second panel. Structure is now read from declared
facts only -- `panel_id`, `parent_ct_id`, `alias_of_ct_id`, and device
attribution -- in a new read-time builder, served by a new endpoint:

```
GET /api/v1/topology/tree?include_nesting=false
```

It returns one tree of four node kinds (`panel`, `circuit`, `device`, `group`),
plus `stats`, a `flat` list for filtering, and `notes` that say when it had to
fall back. `parent_ct_id` is never written: the view is read-time only. The
panel paints `roots` verbatim and never re-derives anything.

Rules worth knowing, because they decide what you see:

* A circuit's children are its devices, then nested circuits. A panel is never
  nested under a circuit.
* Empty groups are omitted. Every device and circuit appears **exactly once**.
* Two CTs on the same conductors are an **alias**, not two panels. On the live
  install `refoss_main_panel_l1/l2` duplicates `main_load_manager_l1/l2`, so the
  two monitors merge into one board with a "2 monitors" badge.
* Nesting suggestions remain advisory and are shown outside the tree; they never
  become an edge.

### It was slow because the expensive part ran on the event loop

Nesting inference over 12 h of samples took **11.7 s** and blocked the loop while
it ran, so `/health` stalled with it. The kernels are now vectorised and the
container filter runs before the scan: **12 h → ~0.47 s**, 6 h → 70 ms. The
endpoint moved to a worker thread, and the tree no longer triggers nesting at all
unless asked.

`/devices` was also paying an N+1: one `GROUP BY` over `inference_results` per
device, ~670 ms for 28 devices against 343k rows. It is now one query, indexed
once, **~25 ms**.

### Two defects found while integrating

* **Panel identity did not survive a save.** `panel_id`/`panel_name` were on
  `CTChannel` but had no columns, so `save_topology`'s explicit column list
  dropped them and every reload rebuilt the tree as one implicit board -- the
  flat list again, after the first restart. Schema 8 adds both columns.
* **The tree reported 0 W after a restart.** It read only the in-memory latest
  results, which are empty until the first inference cycle, while `/devices`
  read the database. Two answers for one install, and 0 W is a false claim.
  Both now share one lookup, with the fresher in-memory value winning.

### Schema 8

Two nullable columns on `ct_channels`. Schema 7 (the residual split) is
untouched; this is a separate migration precisely because a reused version number
would be skipped on any install that already ran 7, leaving every topology write
to fail with *no column named panel_id*. That failure is silent at startup, so
it is pinned by a regression test that starts from a schema-7 database.

> **Rollback.** Keep the same rule as dev.13: restore the pre-deploy backup.
> In-place downgrade is not supported.

### Contract 1.5.0 (additive, unchanged)

`CTChannel.panel_id` and `panel_name` are optional; a topology that never
declared them still validates and the tree falls back to one implicit board.
Panels whose feed declares no parent are only labelled "service entry" when
exactly one board qualifies -- when discovery infers no containment at all, every
board would, and the tree says so in `notes` rather than claiming three service
entries.

## v0.2.1-dev.13 — 2026-11-11 (development channel)

Two defects that each hid themselves. The residual split was computed correctly
and then thrown away by storage; the learning pipeline was alive and never
offered a single sample. Both are now fixed and both are proved end-to-end
rather than at the boundary where they were noticed. **Device watts and energy
are unchanged from v0.2.1-dev.12.**

### Schema 7 — the residual split was stored wrong (first schema bump since 0.1.6)

`insert_reconciliation` writes an explicit column list. `reconciliation_results`
never had the newer columns, so SQLite did what it does with an unknown column:
it failed only if you named one, and here the columns were simply *absent from
the list*, so five fields were silently dropped on every write:

| Field | Introduced in | Symptom when dropped |
| --- | --- | --- |
| `unmonitored_w` | 1.4.0 | the split read back as `0.0` from every API path |
| `meter_disagreement_w` | 1.4.0 | same |
| `configured_prior_w` | 1.1.0 | accounted power under-stated (it is part of `accounted`) |
| `measurement_uncertainty_w` | 1.2.0 | fit uncertainty always 0 |
| `topology_confirmed` | 1.3.0 | a confirmed balance read back as a `candidate` hypothesis |

Migration 7 adds seven columns. Five are the truncated fields above, plus
`meter_spread_w` and `meter_spread_exceeds_residual` from the 1.5.0 algebra,
folded into the same version on purpose — see below. **This is the first schema
bump since 0.1.6.** Schema 7 was authored but never deployed, so extending it in
place is safe and avoids a version 8 that no reader would ever want.

> **Rollback caveat.** A downgrade from schema 7 to 6 in place is **not
> supported** — the v6 code has no column list for the new fields, and the
> SQLite file will keep them while the old code ignores them, which looks like
> working software. Restoring the **pre-deploy backup** is the only supported
> rollback path. Take one before updating.

### The residual algebra was unsatisfiable; it is now exact

The old identity was `unmonitored_w + meter_disagreement_w == unknown_residual_w`
with `meter_disagreement_w = |canonical - alias|`. On the live install the
residual is 166.4 W and the meter spread is 348.9 W: `meter_disagreement` was
clipped to the residual, `unmonitored` went to 0, and the identity still came
out at 348.9 ≠ 166.4. The two numbers were never the same kind of quantity.

Contract 1.5.0 separates them:

| Field | Definition | Bounded? |
| --- | --- | --- |
| `meter_spread_w` | `|canonical feed total − aliased feed total|` | **unbounded** diagnostic |
| `meter_disagreement_w` | `min(spread, max(0, residual))` — the spread's contribution to the residual | `[0, residual]` |
| `unmonitored_w` | `residual − meter_disagreement_w` | `[0, residual]` |

So `unmonitored_w + meter_disagreement_w == unknown_residual_w` holds exactly,
`meter_spread_w` never gets summed into it, and a new additive flag
`meter_spread_exceeds_residual` says when the meters disagree by more than the
whole residual — which is the case where `unmonitored_w == 0` means "we cannot
tell", not "everything is metered". The published "Unknown / unattributed power"
number is unchanged; its attributes now tell the truth.

### Learning intake unblocked — but learning is still blocked

`samples_seen: 0` with `samples_rejected: 0` for days. A `candidate` topology
rejects *every* sample it is offered, so zero rejected is proof the offer stage
was empty, not that the filter was selective.

Root cause: `device_links` stores Home Assistant **device-registry ids**
(32 hex characters, no domain). Nothing expanded them, so no device had a
runtime state entity, every transition returned early at the
`power_events_not_state` bridge, and no sample was ever offered.

Only HA's entity registry can expand that id, and the engine runs outside HA
(architecture §1), so resolution now happens at the integration boundary in a
new pure module (`state_links.py`); only the resolved entity ids cross into the
topology as `metadata.link_state_entity_ids`. Refusals are never guessed at: a
link that resolves to nothing is listed in `devices_without_state_entity` with a
reason code and surfaced in diagnostics.

**Learning will still be blocked after this update** until a human confirms the
topology. That is by design — confirmation is a human decision, never automatic.
What changes is the evidence you can check:

* `samples_rejected > 0` with `dominant_rejection_reason: ambiguous_topology` —
  the pipeline is **alive**; samples reach the filter and are refused for the
  documented reason. This is the state you should now see instead of
  `seen: 0, rejected: 0`.
* `samples_accepted > 0` — only after you press **Confirm topology**, which is
  what promotes the engine's `candidate` topology to `confirmed`.

### Contract 1.4.0 → 1.5.0 (additive)

Three new `Reconciliation` fields (`meter_spread_w`,
`meter_spread_exceeds_residual`) and a corrected `meter_disagreement_w`
definition. The per-device state-entity link travels in the existing
`metadata` object, so it needs no contract field. Schemas regenerated; the
`x-contract-version` marker moved to 1.5.0 in all 19 files.

## v0.2.1-dev.12 — 2026-11-11 (development channel)

Round 2 of the electrical-core work: honest learning status, a way to unblock
it, and two silent-accounting defects closed. **Device watts and energy are
unchanged from v0.2.1-dev.11** — the roll-up fix that removed the 2.15–2.44x
over-count is untouched here. Everything in this build either adds a field,
splits an existing one, or reports a fact that was previously hidden.

### The residual is now split, not re-estimated

`Reconciliation.unknown_residual_w` has always been the whole gap between
measured main power and everything the engine can attribute. It is now
decomposed into two physically different quantities (contract 1.4.0, additive):

| Field | Meaning |
| --- | --- |
| `meter_disagreement_w` | Two CTs on the *same* conductors report different totals. Nothing is missing; two instruments disagree. |
| `unmonitored_w` | The remainder — genuinely unclamped load. |
| `unknown_residual_w` | Unchanged. Still the whole gap; `unmonitored_w + meter_disagreement_w == unknown_residual_w`. |

On the live installation the residual is ~600 W, of which the **median
instrument disagreement is 164 W**; ~470 W is genuinely unclamped. The published
"Unknown / unattributed power" number does not move — only its explanation
becomes visible, as `unmonitored_w` / `meter_disagreement_w` attributes on the
summary sensors. The balance identity `accounted + unknown_residual ==
main_power_w` still holds exactly.

### Leg skew in the direct path now matches the solver path

The Level-1 direct path (`electrical/direct.py`) used a single per-leg power
value where the solver path used the measured per-leg split. On a split-phase
service the two legs are not equal, so a device on the heavier leg was
under-counted and one on the lighter leg over-counted. This was **latent**: with
today's readings it produces 0 W of difference, because no direct-path device
currently has a meaningful L1/L2 skew. It is fixed now because the failure mode
is expensive — a missed Refoss poll on a 3–5 kW hot tub would have been
attributed with the wrong leg share, and the error would have looked like a
modelling problem rather than an arithmetic one. `l1`/`l2` precedence is pinned
by tests.

### `active_learning` now tells the truth

`binary_sensor.wattmosaic_engine_active_learning` used to mean "a learning loop
exists". On the live install it read **on** while the topology was still a
`candidate`: the filter stamped every sample `ambiguous_topology` and rejected
it (correctly), `device_models` stayed empty, and `model_estimated_power` stayed
0 W forever. A running pipeline that accepts nothing was indistinguishable from
a working one.

The entity now means "samples are being accepted". The engine reports
`details.learning_status` with an `effective_state`:

* **`learning`** — running and accepting samples;
* **`blocked`** — running but rejecting (essentially) all of them, with the
  dominant reason and a plain-language remedy;
* **`off`** — the pipeline is disabled or paused.

The verdict is a pure function of two monotonic counters, so it cannot oscillate
between polls, and one accepted sample after a long block does not flip it to
`learning` (acceptance must exceed 5 % over at least 10 samples). The live
numbers were 0 accepted, ~100 % `ambiguous_topology`.

### New: `button.wattmosaic_confirm_topology`

The remedy is now a button. Pressing it confirms the topology the user already
declared, which is what unblocks model learning:

```
press -> PUT /topology (confirmed=True) -> POST /topology/confirm
      -> CONF_TOPOLOGY_CONFIRMED=True -> entry reload
      -> engine reports "confirmed" -> learning samples are accepted
```

It is idempotent (a second press writes nothing), it only ever confirms the
declaration already stored in the config entry (it never invents one), and it
refuses to set the entry flag unless the engine itself reports `confirmed`
afterwards. This build also fixes a defect found while tracing that chain: after
the coordinator had settled on "the declaration matches", the replay's
idempotency guard answered a *confirming* request from that cached verdict, so
the press reported "nothing was written" and learning stayed blocked. The guard
is now scoped to the intent that produced it.

### Contract 1.3.0 → 1.4.0

Two additive fields (`unmonitored_w`, `meter_disagreement_w`) plus the additive
`details.learning_status` object. An older reader ignores both and keeps
working; the schemas are regenerated from the contract.

### Verified

1872 passed, 9 skipped. See `PROJECT_STATUS.md` for the dated evidence section
and the still-open items (eight frozen Refoss CTs, a topology that still needs a
user confirm, and no models yet).

## v0.2.1-dev.11 — 2026-11-11 (development channel)

Automated development build of the four electrical-core lanes: roll-up,
energy quality, event anchoring and HA topology push.

### What this build fixes

**The whole-home total no longer counts the panel tree more than once (E2-1).**
The installed topology declares six independent mains; physically there is one
service feed, one main panel and one sub panel. Summing all six gave a total
2.5x the real draw. `electrical/main_power.py` now groups the feeds into
measurement nodes and resolves which one is outermost **from the measurements**,
naming the excluded feeds in `notes`. When containment cannot be decided it
still refuses (`parallel_mains_without_declared_relation`) rather than guessing.

**The solver terminates on real data (E2-2).** Root cause was scipy's
trust-region line search backtracking forever on a numerically dead direction
(|p| ~ 1e-15, cost_change -0.0) produced by duplicated rows. `electrical/solver.py`
now preconditions duplicate rows, drops zero-norm columns, caps iterations and
maps non-convergence to an explicit warning.

**A refused total is never averaged in as 0 W.** The real-capture replay harness
counted an engine refusal as a measurement of zero and averaged it, inventing a
collapse to no load. Refused windows are now counted
(`n_unavailable_windows`) and excluded from every mean, and two topology
variants are compared per shared instant rather than as two means over different
window sets.

**A missing main feed can no longer be silently absorbed.** When one feed of a
provably additive group (or of an undecidable same-leg group) has no reading,
the roll-up used to drop it and still report `complete=True` -- publishing a
partial total as the whole-home power. `complete` is now `False` and the
unmeasured feed is named in `notes` as `feed_group_unmeasured`.

**Energy is never integrated from a non-measurement.** `Source.UNKNOWN`, a
placeholder watt value, and `bad`/`missing` quality contribute no kWh; an
interval is additionally clamped to the freshness of its newest measurement, so
a CT that stops updating stops accruing energy instead of integrating frozen
watts. `Database.energy_total` sums exactly one bucket size, so the same energy
stored at two resolutions is counted once (real capture: 56.94 -> 31.12 kWh,
selecting the 300 s series across all 28 devices).

**A 0 W direct measurement now says why.** The Level-1 path requires a
`DEDICATED_DEVICE` channel, and 10 of this installation's circuits are `branch`
by declaration (ADR-0026), so a 0 W direct count can be legitimate. The batch
diagnostics now carry `direct_availability`
(`measured` / `explained_unavailable` / `no_dedicated_ct` /
`unexplained_unavailable`), `direct_capable_count` and
`unexplained_direct_devices`, and `Reconciliation.explanation` names the count
by reason. A permanently-dead direct path is distinguishable from an install
that genuinely has no dedicated CTs.

**HA topology push replays the stored declaration.** The integration pushes the
topology on setup and on a version change, with a bounded replay
(`TOPOLOGY_PUSH_TIMEOUT = 15.0` s, `TOPOLOGY_RECHECK_POLLS = 60`,
`MAX_IDENTICAL_PUSHES = 2`) and a poll re-check, instead of assuming the first
refresh landed.

### Measured on the real capture (120 minutes, 13 681 samples, 459 windows)

```text
naive sum of all six mains   3943.3 W mean   (2.512x the resolved total)
resolved whole-home total    1568.9 W mean
  as-shipped  main 1568.9 W  accounted 1033.8 W  residual 535.2 W  11.8 s
              24/459 windows refused (excluded from the mean)
  nested      main 1599.1 W  accounted 1082.9 W  residual 516.2 W  10.1 s
  paired on 435 shared instants: 1568.9 W vs 1555.0 W, ratio 1.009
```

Attribution coverage 0.659, unknown-load share 0.341, false attribution 0.
The 24 refusals are honest: on those instants the three panel feeds sit inside
the 30 W / 2 % containment tolerance and the engine declines to state a total.

### Verified

Full suite and all release gates pass; see `PROJECT_STATUS.md` for the dated
evidence section, the negative verification of each new guard, and the residual
risks.

## v0.2.1-dev.10 — 2026-11-10 (development channel)

Automatic development build.

### Changes

- Merge pull request #1 from asxzy/feature/app-ui
- Give the App a real panel, and stop the engine from misreporting its version

## v0.2.1-dev.9 — 2026-11-10 (development channel)

Automatic development build.

### Changes

- Delete the app and its data outright; keep the entry and every statistic

## v0.2.1-dev.8 — 2026-11-10 (development channel)

Automatic development build.

### Changes

- Reset the engine database without touching the install

## v0.2.1-dev.7 — 2026-11-10 (development channel)

Automatic development build.

### Changes

- Clear the 26 provably redundant stranded statistics

## v0.2.1-dev.6 — 2026-11-10 (development channel)

Automatic development build.

### Changes

- Investigate the stranded statistics instead of guessing at them
- Record verification gate results for ADR-0026
- Treat every CT as a circuit and attribute the measured step (ADR-0026)

## v0.2.1-dev.5 — 2026-11-10 (development channel)

Automatic development build.

### Changes

- Correct the glued-counter claim in the v0.2.1-dev.1 notes

## v0.2.1-dev.4 — 2026-11-10 (development channel)

Automatic development build.

### Changes

- Record the prune fail-open the first real release run exposed

## v0.2.1-dev.3 — 2026-11-10 (development channel)

Automatic development build.

### Changes

- Make the prune job fail closed, and give it a repository to talk to

## v0.2.1-dev.2 — 2026-11-10 (development channel)

Automatic development build.

### Changes

- Regenerate verification data after the merge
- Join main's history so the v0.1.6 record is not orphaned
- Carry the v0.1.6 release notes onto the development line
- Record the branch rework and the two premises it falsified
- Make main the development line and release every push from one workflow
- Stop using the deprecated via_device pair, which took 276 sensors offline
- Close the stale-image guard's fail-open, and record the release work
- Make the stale-image guard fail closed, and prove it against the registry
- Record both channels naming a version, and the harness/CI gap
- Lint the release tests, and make the harness run the linter
- Lint the release tests, and make the harness run the linter
- Release 0.1.6: automate the stable channel's tags and releases

## v0.2.1-dev.1 — 2026-11-09 (development channel)

Home Assistant was showing this integration's version as a **commit hash**
(`eec273d`), not `0.2.0-dev9`. The code was correct: every version field said
`0.2.0-dev9` and the matching image had been published for each of the fifteen
releases. What was missing was **metadata**. Home Assistant, HACS and the
Marketplace do not read a version out of the tree — they read the repository's
git tags and GitHub Releases, and this repository had never created a single one
of either. With nothing to resolve, they fell back to the branch head and
displayed its commit SHA. **This is a prerelease. It is installed from the `dev`
branch and does not replace the stable integration or App.**

### Added

- **A release pipeline.** `.github/workflows/release.yaml` runs on `main` and
  `dev` and, when the version changes, creates an annotated `v<version>` tag and
  a GitHub Release whose body is taken from this file. The tag is derived from
  `manifest.json`, so the version a user is offered and the version in the tree
  cannot disagree. Stable versions (`X.Y.Z`) publish as "latest"; `-devN`
  versions publish with `--prerelease --latest=false`, so a development build can
  never be offered to someone tracking stable.
- **A release-contract gate,** `tools/dev/check_release.py`, in CI and in
  `tools/dev/verify.py`. It checks that `manifest.json`, `const.py`,
  `addon/config.yaml`, `pyproject.toml` and the engine's `__version__` all state
  the same version; that `RELEASE_NOTES.md` documents it; that a candidate tag
  matches the tree; and that `main` carries only stable versions while `dev`
  carries only prereleases.

### Fixed

- **The dev channel stopped incrementing at `dev10`, and nothing said so.**
  SemVer 2.0.0 compares a prerelease identifier that contains letters
  **lexically**, so `0.2.0-dev10` sorts *below* `0.2.0-dev9`. An updater that
  orders releases by version therefore keeps offering `dev9` as the newest
  release and never installs `dev10` — even though the tag, the Release and the
  image all exist. This was found by building it and watching Home Assistant
  resolve `latest_version: v0.2.0-dev9` twice, including after a probe release
  created with the newest timestamp was ignored. That probe is the evidence:
  ordering is by SemVer, not by date, so the numbering had to change.
  The counter is now its own numeric identifier (`-dev.1`, `-dev.2`, …), which
  compares numerically and keeps incrementing. `check_release.py` rejects the
  glued form (`-dev10`) so this cannot be reintroduced.

  > **Correction (2026-11-10).** The *symptom* above was real — the update entity
  > did keep resolving `dev9` — but the mechanism given here is **wrong**. The
  > Marketplace compares versions with **AwesomeVersion**
  > (`marketplace/utils/version.py::is_newer_version`), not raw SemVer, and it
  > orders `v0.2.0-dev10 > v0.2.0-dev9` correctly. The dot form is kept because
  > it is unambiguous and already published, not because the glued form is
  > broken here. Some other cause produced the stuck `dev9`; it has not been
  > identified, and this note should not be cited for the ordering claim.
- **The version fields had silently drifted, and nothing noticed.** The gate
  found two on its first run: `pyproject.toml` was still `0.2.0-dev4` (five
  releases behind) and `engine/wattmosaic_engine/__init__.py` was `0.1.3` (three
  releases behind). Both are now checked, so neither can drift again.
- **A documentation-only push turned the App-image run red.** That workflow runs
  on every push because the repository history is replaced rather than appended,
  so a path filter can never be trusted — but its stale-tag check compared the
  published commit SHA against `HEAD`. A commit that touched only
  `PROJECT_STATUS.md` therefore failed while building a byte-identical image.
  The check now compares the paths that actually enter the image, so a docs-only
  push reports "nothing to rebuild" instead of an error, and a real engine change
  without a version bump still fails.

### Backfill

Tags and Releases are created for the history that is still reachable and
publishable. `0.1.0` and `0.1.1`/`0.1.2` are **not** tagged: the `0.1.0` commits
are reachable only from a local branch that holds real household data, and
`0.1.1`/`0.1.2` were never committed to this repository's history. Tagging them
would publish either a household inventory or a tag with no code behind it.

## v0.2.0-dev9 — 2026-11-09 (development channel)

One defect, found while performing the operation dev8's release notes said could
not be performed: the wizard could demote a `dedicated_device` CT to `branch`,
and doing so silently cut the device off from every measurement. **This is a
prerelease. It is installed from the `dev` branch and does not replace the stable
integration or App.**

### Fixed

- **Demoting a CT to `branch` orphaned its device.** The channel wizard mirrors
  `dedicated_device` assignments onto the device's `dedicated_ct_ids`. Changing
  the role to `branch` removed the CT from that list — and never added it to
  `branch_ct_ids`, which is where a shared row lives. The result looked correct
  in the UI: the channel said `branch`, the device still existed, the save
  succeeded. Behind it the graph resolved **zero** attribution rows for that
  device (`('ct1',)` → `()`), so the fixture would have reported nothing forever
  while the wizard reported success. This is the shape the reclassification
  itself needs, so it blocked the operation rather than merely complicating it.
  A demoted CT now moves to `branch_ct_ids` and keeps measuring the circuit.
  Turning the CT into a `main` feed or reassigning it to a different device still
  removes it from this device's rows, which is correct: a feed is a containment
  constraint, not a measurement.

### Notes

- The code comment at that site already described the intended behaviour
  ("the device silently keeps zero attribution"); only the `dedicated_ct_ids`
  half was ever implemented.
- Negative verification: restoring the old block makes the new integration test
  fail (`[] == ['ct_lights']`).

## v0.2.0-dev8 — 2026-11-09 (development channel)

Discovery was calling every single-channel CT a **private measurement**. It had
no evidence for that — the only test was "this channel is not a `ct1`/`ct2`
pair", which every one-CT lighting circuit passes — and the claim was the sole
reason 15 correlated fixtures could not be placed. Reclassifying exposed a real
fabrication behind it, which this release also fixes. **This is a prerelease. It
is installed from the `dev` branch and does not replace the stable integration or
App.**

### Fixed

- **A single CT is a circuit, not an appliance.** `discovery.py` emitted
  `CTType.DEDICATED_DEVICE` for every single-channel load and created a device
  that claimed the row as its own measurement. On the reference installation the
  three lighting rows declared this way each resolved 7, 3 and 2 independent
  fixtures, and one peaked at 221 % of what its claimants summed to. The
  fallback now emits `branch`: the circuit may feed zero or more devices, which
  is what a single conductor actually establishes. The device is still created
  so the circuit is visible and the topology validates, but it owns the row as a
  shared circuit (`branch_ct_ids`, `shared_circuit: True`) and no channel
  carries a `device_id`. Only a declaration produces `dedicated_device`. This
  alone takes auto-placement from **0 accepted / 15 refused** to **15 accepted /
  0 refused**.
- **A whole shared row could be credited to one fixture.** With the corrected
  topology, one lighting row peaked at 1 036 W while its three fixtures declared
  243.6 / 112.3 / 112.7 W. One fixture ON, its siblings positively OFF, and the
  solver handed that lamp the entire row — 4.25× its declared draw, graded
  `tier_3_measured`. The same shape appeared on other circuits at 402 %, 250 %
  and 217 % of their claimants' declared draw. This was pre-existing; the
  reclassification is what made it reach a named fixture on a branch row. A
  declared wattage is now a **non-relaxable upper bound** on a shared row:
  applied to every configured claimant that is not alone on its row and not
  state-pinned, and never widened by the model-relaxation pass. When it binds
  and leaves power unexplained the value is reported as `configured_prior` /
  `tier_1_modelled` with `declared_wattage_bounds_row_attribution` — the surplus
  is undeclared load, not that lamp's draw. Reaching the ceiling with the row
  fully explained is still a real measurement.
- **An ambiguous match could reach the wrong engine and report success.** See
  v0.2.0-dev7 for the routing fix; nothing here changes that path.

### Notes

- `config_ceiling_w` existed since 0.1.5 and was never read. It is now the
  mechanism above, which is why the safeguard needed no new contract field.
- Adding a slack to every branch row was measured and **rejected**: three 156 W
  lamps on a 468 W row collapsed to 117 W each and the solver reported an
  infeasible problem. The row is genuinely separable while the reading is within
  what the claimants could draw.
- The stored configuration of a *confirmed* installation is not rewritten by
  this release. A topology that already declares a single-channel row
  `dedicated_device` keeps that declaration until it is changed deliberately.

## v0.2.0-dev7 — 2026-11-09 (development channel)

Three defects found by replaying the full 11-day history against every declarable
entity. One was a double-count in the correlation itself; the other two were
failures to *report* a problem that already existed. **This is a prerelease. It
is installed from the `dev` branch and does not replace the stable integration or
App.**

### Fixed

- **One step could be paid twice.** Two fixtures on one circuit driven by one
  scene each see the row rise by the sum of both, so each independently explains
  the whole step and each is credited the whole step. No single candidate looks
  wrong; the row is simply counted twice once they are summed. On the reference
  install two scene-driven fixtures on one lighting row toggled 12/12 together
  (median 0.55 s) yet each was credited ~86 W from a row averaging 26.5 W.
  Fixtures that share a row but switch independently overlap only a few percent,
  so timing separates the two cases: two candidates on one row are now withheld
  when at least 80 % of one side's transitions have a partner within 5 s.
  **Both** are withheld — choosing which fixture owns the step would be a guess.
  Over the 11-day replay this withholds exactly the two scene-driven pairs and
  leaves the independent ones untouched, taking accepted candidates from 19 to
  15. They remain reportable as `unresolved` so the wiring can be declared by
  hand.
- **A service call could silently reach the wrong engine.** With a stable and a
  development App both configured, `_resolve_entry` fell back to the first entry
  whenever the target did not resolve. Both Apps publish the same engine device
  ids (28 of 30 collide), so a bare id matched both and the stable engine won:
  probes returned contract `1.1.0` for a bare id and `1.2.0` only for the fully
  qualified identifier. `target.device` from the UI was ignored outright, because
  it is an HA registry id and never an identifier value. Routing now refuses
  rather than guessing — `engine_ambiguous`, `ambiguous_target` or
  `unknown_target` — and a device picked in the UI is translated back to the
  engine id the entry published, so it reaches the engine that owns it.
- **A load row declared `normal` that reads negative was never flagged.** Two
  branch rows report 245 negative readings and zero positive (about −1190 W)
  while declared `polarity: normal`. The quality engine only checked the inverse
  case, so these passed silently; downstream the direct path clips them to 0 W
  and the circuit vanishes from every total while still claiming good quality.
  The check is now symmetric for `branch` and `dedicated_device` rows. A `main`
  row is excluded deliberately: negative power there is real export, and flagging
  it would mark every exporting installation defective. The rows are currently
  inert for reporting, so no published number was wrong — but the defect was one
  declaration away from being invisible loss.

### Notes

- The reversed reading is the hardware's own classification: the Refoss
  accumulators report `this_month_return_energy` 0.956/0.961 kWh against
  `this_month_energy` 0.0, i.e. the meter itself calls that flow return.
  Correcting the declaration is a user decision and is not done here.
- `1344` unit and integration tests pass. Each fix is negatively verified:
  disabling the co-toggle filter accepts both gym fixtures at 80 W each;
  restoring the first-entry fallback fails 6 routing tests; removing the polarity
  check hides the real −1210 W reading, and extending it to mains flags
  legitimate export.

### Follow-up, same day

- **A HomeKit device identifier turned every routing error into an opaque 500.**
  The routing code unpacked each device-registry identifier as a
  `(domain, value)` pair. Home Assistant does not enforce that length — the
  HomeKit controller stores three-element tuples — and this installation has two
  of them, so every `device_id` lookup raised `ValueError: too many values to
  unpack`. A correct `ambiguous_target` refusal surfaced as
  `500 Internal Server Error` with an empty body. Identifiers are now normalised
  to their first two elements with malformed entries skipped, so one bad device
  cannot break a lookup over the whole registry. Found by probing the deployed
  system; the suite cannot import Home Assistant and never sees real registry
  contents. `1355` tests pass.

## v0.2.0-dev6 — 2026-11-09 (development channel)

Publishes the two accounting fixes that `v0.2.0-dev5` announced but never
shipped: the dev5 image was built before they landed, and the release pipeline
had no way to notice. That pipeline defect is fixed too. **This is a
prerelease. It is installed from the `dev` branch and does not replace the
stable integration or App.**

### Fixed

- **A published version could silently contain older code.** `0.2.0-dev5` was
  built from the commit before the history-correlation and double-pole fixes.
  The fix commit pushed to `dev` without bumping `version:` in
  `addon/config.yaml`, so the image workflow found the tag already present,
  published nothing, and still reported success. The live app kept running
  pre-fix code while the Home Assistant update entity advertised `0.2.0-dev5`,
  and the repaired commands were still rejected. Images are now stamped with
  `org.opencontainers.image.revision`, and an existing tag is accepted only when
  that label names the commit being built; otherwise the workflow fails with the
  version-bump instruction instead of quietly doing nothing.
- The two accounting fixes described under `v0.2.0-dev5` — history correlation
  on sparse-publishing channels, and double-pole pairs being counted twice — are
  now actually present in a published image.

`1324` unit and integration tests pass. The stale-tag guard is negatively
verified: removing the revision label or the non-zero exit makes
`tests/integration/test_release_pipeline.py` fail.

## v0.2.0-dev5 — 2026-11-08 (development channel)

Learns which fixtures sit on which circuit from observed co-movement, so a bank
of dimmers on one CT row no longer requires a manual map — and a dimmer records
the watts it draws at each brightness level rather than a single full-on number.
**This is a prerelease. It is installed from the `dev` branch and does not
replace the stable integration or App.**

### Added

- **Circuit membership from history.** The engine can now watch recorded history
  for a switch that repeatedly tracks one CT row and place the fixture there.
  A candidate requires the switch to have moved, the row to move beyond its own
  measured noise in the expected direction, at least three independent on/off
  *pairs*, at least 80 % agreement, and no competing row. Anything less is
  reported as `unknown` with the reason. Rows measuring the whole installation,
  rows already owned by a single device, and devices you configured yourself are
  never touched.
- **Dimmer watts per level.** When brightness is reported, each cycle records
  `(level, watts)` and the engine interpolates the measured curve at
  attribution time. A light at 40 % reports its watts at 40 %, not its full-on
  value. Without a reported level the full-on value is used and the reason says
  so.
- **An opt-in that fails closed.** "Automatically create devices" is off by
  default. Analysing history is always allowed; creating devices requires the
  option *and* `confirm: true` on the new `wattmosaic.discover_placements`
  service.
- **Devices that only a declaration defines are materialised.** A fixture behind
  a circuit has no channel of its own and previously produced no topology row,
  so its configuration was saved and silently did nothing. It now inherits the
  phase from its CT row and disappears when the declaration is removed.

### Fixed

- **History correlation could never run on a real install.** An observation was
  abandoned unless *every* CT row had a reading on both sides of the transition.
  Many channels publish only on change — one had 8 samples in 24 h — so on a
  real installation 1629 observations collapsed to 0 and the feature silently
  did nothing. A row that did not report is now absent from the observation
  rather than fatal to it; only an observation with no measured row at all is
  dropped.
- **Two circuits paired as one double-pole load were counted twice.** A pair is
  the two legs of *one* device, but nothing enforced it: the discovery heuristic
  pairs anything named `..._ct1`/`..._ct2`, and the engine summed the declared
  partner unconditionally. Two devices declared as a pair therefore each reported
  the other's power as well. The live integration's own energy entities showed
  it — two separate lighting devices both reached 5.0904 kWh. A partner is now a
  leg only when it names the same device, and the wizard rejects the pairing at
  entry.
- **Demoting a dedicated CT left a stale owner.** The channel became a branch
  row while the placeholder still declared the CT as its own, which the graph
  rejected as a type mismatch. The mirror is now rebuilt rather than only
  appended.
- **A brightness change was dropped as attribute churn.** A dimmer that stayed
  `on` and dimmed moved the CT row while nothing recorded why, so the level was
  invisible to inference. A level change is now a real event.

`1435` tests pass and `tools/dev/verify.py` reports **11/11 gates**. Twenty-four
new guards were negatively verified for this change; three clauses that no test
could distinguish were removed instead of kept. See ADR-0024.

## v0.2.0-dev4 — 2026-11-08 (development channel)

Adds the missing control that makes the shared-circuit case configurable at all.
The engine already understood it; no form ever sent it. **This is a prerelease.
It is installed from the `dev` branch and does not replace the stable integration
or App.**

### Fixed

- **A shared circuit could not be declared.** The per-device form offered
  `monitoring: shared` but never sent the CT ids that declare it, and the channel
  wizard's device slot holds exactly one id — so the second lamp on a circuit had
  nowhere to go, and a branch channel's device id is inert even for that one
  device. The device form now offers the engine's CT channels as a multi-select
  and sends `monitored_by_ct_ids`. A CT id is validated as an engine token, not
  an entity id: the engine drops an unknown id silently, so a pasted
  `sensor.foo` would save cleanly and change nothing.
- **Entering the device step directly left the CT picker empty.** The channels
  were only normalised when the wizard had already run, so coming back to edit
  one device — the case the feature exists for — offered nothing. The step now
  loads the topology when it is not already loaded.

`1331` tests pass and `tools/dev/verify.py` reports **11/11 gates**. Seven new
guards were negatively verified for this change; the full table is under
v0.2.0-dev3 below (20 guards in total for the feature).

## v0.2.0-dev3 — 2026-11-08 (development channel)

A WattMosaic measurement is only useful where the appliance already is. Power
**and** energy now attach to the user's existing Home Assistant device, and a
declared switch can settle a shared circuit. **This is a prerelease. It is
installed from the `dev` branch and does not replace the stable integration or
App.**

### Added

- **Power and energy on the real device.** The per-device configuration step now
  offers a Home Assistant device. Selecting one moves the load's power *and*
  energy entities onto that device's page. Source, confidence, evidence tier,
  sample count and the other diagnostics stay on the synthetic "Inferred load"
  device: a model's self-assessment must not look like telemetry from the
  appliance.
- **The picker reaches every real device.** Candidates are the devices that own
  a declared state entity first, then the rest of the registry (a hot tub on its
  own CT usually has no switch). Devices owned by WattMosaic are never offered.
- **Clearing a link moves the entity back.** Dropping a link or removing the
  state entity that justified it returns the measurement to its own WattMosaic
  device. Only `device_id` is written; the entity ID never changes, so long-term
  statistics are not orphaned.

### Fixed

- **A declared CT never reached attribution.** `project_configuration` recorded
  the CTs only in `metadata["monitored_by_ct_ids"]`, which the matrix graph never
  reads. Declaring "this CT measures that device" therefore changed nothing — no
  direct measurement, no attribution row. Declared CTs are now mirrored onto the
  device's `dedicated_ct_ids` or `branch_ct_ids`, with exactly what was added
  recorded so removal retracts only that and leaves wizard-assigned CTs intact.
- **A switch-only shared circuit could never be identified.** The OFF pin
  required a learnt model, so a bank of dimmers on one circuit stayed
  permanently unidentifiable even though the state said which lamps were dark.
  A declared load entity is evidence in its own right and now triggers the pin.
- **An OFF device could be credited power it was not drawing.** The cap was
  `max(off_tolerance, 2 × standby)`, which is still positive with no stated
  standby, so the solver's least-norm tie-break split a row 190/10 and gave 10 W
  to a lamp the user said was off. A device with no stated standby is now pinned
  at zero; a stated standby is honoured (196/4 for a 3 W standby).
- **The relaxation pass could widen a state pin.** It exists because a learnt
  model's bound may be wrong; a state declaration is not a prior. State-pinned
  devices are excluded, and `relaxed_bounds` now names only what was widened.
- **`source` could not report `configured_prior`.** The integration's enum
  omitted a value the engine really returns, so a stated value reported
  `unknown`. The options now derive from the contract.
- **"Measured — dedicated CT" was wrong for a shared row.** The engine promotes a
  corroborated shared-channel estimate to tier 3, but the label claimed a
  dedicated CT. It now reads "Measured — CT row or corroborated share";
  `source` stays `inferred`, which is what the "Measurement source" field shows.
- **A stale device link could pin an entity to a vanished device.** Links are
  re-validated on every start and fall back to entity resolution.
- **A shared circuit could not be declared at all.** The form offered
  `monitoring: shared` but never sent the CT ids that declare it, and the channel
  wizard's device slot holds only one id — so the second lamp on a circuit had
  nowhere to go and the feature existed without a way to reach it. The device
  form now offers the engine's CT channels and sends `monitored_by_ct_ids`. A CT
  id is validated as an engine token, not an entity id, because the engine drops
  an unknown id silently.

### Measured

The projection was exercised against the live installation's real topology. The
hot tub is two paired branch CTs; 600 W + 600 W projected to 1 200 W, and a `2.0`
circuit multiplier applied once gave 2 400 W. Declaring the pair as
`dedicated_device` yields a direct measurement; declaring it as `branch` yields
an attribution row and no direct measurement.

### Verification

1331 tests pass; `tools/dev/verify.py` reports **11/11 gates** (10/10 required);
`ruff check custom_components engine tests` is clean. Twenty guards were
negatively verified — each was removed and its test failed:

| Guard removed | Tests that fail |
| --- | --- |
| CT mirror onto the device list | 8 |
| retraction limited to projected CTs | 1 |
| disabled-channel exclusion | 1 |
| OFF pin on a declared load signal | 3 |
| zero pin | 5 |
| state pin excluded from relaxation | 1 |
| `relaxed_bounds` reports what was relaxed | 1 |
| `configured_prior` in the source enum | 1 |
| `BINDABLE_KEYS` | 1 |
| explicit-link precedence | 2 |
| `CONF_DEVICE_LINKS` on a finish path | 1 |
| unlink returns the entity | 1 |
| stale-link validation | 1 |
| the CT list is emitted to the engine | 2 |
| CT-id shape validation | 1 |
| a direct visit loads the CT channels | 1 |
| projection retraction | 2 |
| an unchanged selection states nothing | 1 |
| clearing the selection is an instruction | 3 |
| a stored CT is only pre-filled when offered | 1 |

### Verified live

`0.2.0-dev3` was installed through the Marketplace and Home Assistant restarted.
The double-pole case was then driven end to end through the options flow, not a
scripted shortcut:

- the device picker offered 461 options (460 real devices plus "keep on the
  WattMosaic device");
- submitting a link alone persisted it on the entry;
- power **and** energy moved to the real appliance's page, while all nine
  provenance entities stayed on the synthetic device;
- entity IDs were unchanged and the energy statistic survived the move;
- the two CTs, declared `dedicated_device`, produced `direct_measured` /
  `tier_3_measured`, and the reported watts equalled leg 1 + leg 2 to within
  0.06 W across six samples.

### Not yet verified

The shared-circuit case (many switches, several CTs, one circuit) can now be
configured but has **no live confirmation**, and it cannot be manufactured: the
Home Assistant registry holds no circuit membership for the 157 dimmer devices,
so assigning a fixture to a CT would be a guess. It needs the user to state which
fixtures each CT feeds, or a switching experiment. Per-device accuracy remains
**unverified**: it needs household ground truth.

A device pinned OFF reports `unknown` / `0.0`, not a measured `0 W`, and the
row's power stays in the residual as `unexplained_load_on_device_circuit`.
Reporting a hard zero would claim a measurement the engine did not make.

A separate, pre-existing limitation was found while probing the dimming case:
with two or more lamps on one row the system is genuinely unidentifiable and the
engine falls back to `model_estimated`, which is **not** clamped by the CT row.
Three dimmers whose models say 100/60/40 W report 200 W on a 120 W row. The
value is labelled `model_estimated` (never `inferred` or `direct_measured`) and
`reconciliation_error_w` exposes the mismatch, so it is not hidden — but it must
not be described as a measurement. Clamping it is a separate engine task; it
would change every model-estimated device in the product and needs its own
negative verification.

## v0.2.0-dev2 — 2026-11-08 (development channel)

Installing the dev build on the live installation exposed that the nested-feed
and duplicate-feed fix **could not take effect through the product surface**.
Two independent wiring defects made the declarations vanish. Both are fixed
here, and both were verified by proving the test fails when the guard is
removed. **This is a prerelease. It is installed from the `dev` branch and does
not replace the stable integration or App.**

### Fixed

- **A declared alias or multiplier was silently discarded.** `CTChannel` has
  carried `alias_of_ct_id` and `measurement_multiplier` since contract 1.2.0,
  but `ct_channels` had no columns for them. `save_topology()` writes an
  explicit column list, so both fields were dropped on every write and
  `load_topology()` rebuilt each channel with the defaults. A user could declare
  "these two CTs measure the same conductor", the wizard would accept it, and
  the engine would still count the wire twice. Migration 6 adds both columns.
- **A nested topology could not be saved at all.** `ct_channels.parent_ct_id`
  is a self-referencing foreign key with `PRAGMA foreign_keys=ON`, and channels
  were inserted in payload order. The wizard sends channels in discovery order,
  which puts a sub-panel feed *before* the service feed it hangs from, so the
  write aborted with `FOREIGN KEY constraint failed`. `save_topology()` now
  inserts parents before children (cycle-safe), and the rejected-cycle path was
  proven to roll back atomically rather than emptying the topology.
- **The options flow could never be opened.** `async_get_options_flow` was a
  module-level function, but Home Assistant looks it up on the config-flow
  class: `OptionsFlowManager` calls `handler.async_get_options_flow(entry)` and
  `async_supports_options_flow` decides `supports_options` by comparing it with
  the base method. The entry therefore advertised `supports_options: false` and
  every options request was rejected with `Invalid handler specified` — a user
  could never change CT assignments or energy toggles after installing. It is
  now a `@staticmethod` on `WattMosaicConfigFlow`, with a test asserting the
  registration shape so it cannot drift back.

### Measured

Replayed over the reference installation's 48-hour history, now going through
the **real storage layer** rather than an in-memory topology:

| | feeds summed | median whole-home |
| --- | --- | --- |
| before, no declarations persisted | 6 | 4975 W |
| after, alias + parent stored and reloaded | 2 | 2100 W |

The notes are emitted as `duplicate_feeds_counted_once` and
`nested_feeds_not_summed`. On the live system the same defect read as ~13 kW
while the canonical feed alone was ~4.9 kW.

### Verification

1256 tests pass; `tools/dev/verify.py` reports **11/11 gates** (10/10 required).
Every new guard was negatively verified: removing the write path, the read path,
the migration, the insertion ordering or the options-flow registration each
makes its test fail, and restoring it makes it pass.

### Measured on the live installation

Both artifacts were installed alongside the untouched stable pair and the four
proven declarations were applied **through the options flow** — the surface that
had been unreachable before this release. At one sampled instant, reading the raw
CT sensors and the integration's own entities in the same response:

| Reading | Value |
| --- | --- |
| service feed L1 (raw CT) | 1128.0 W |
| dev entry `l1_power` | 1128.0 W (exact) |
| service feed L2 (raw CT) | 1536.0 W |
| dev entry `l2_power` | 1536.0 W (exact) |
| **dev entry total** | **2664.0 W** = L1 + L2 exactly |
| sub-panel legs (nested) | 1172.1 W — excluded |
| main-panel legs (alias) | 2584.7 W — excluded |
| naive six-feed sum | 6420.9 W |
| stable entry (0.1.5) | 6434.8 W |

The dev total equals the canonical service feed to the watt while the other four
feeds are present and excluded. Both entries now report
`supports_options: true`.

---

## v0.2.0-dev1 — 2026-11-08 (development channel)

The first build on the `dev` channel. It fixes the two defects that made the
live install report wrong numbers: nested panel feeds were summed as if they
were parallel, and a duplicate measurement of the same conductors was counted
twice. **This is a prerelease. It is installed from the `dev` branch and does
not replace the stable integration or App.**

### Fixed

- **Nested feeds were added together.** A sub-panel feed is measured *again* by
  the CT on the feed that supplies it, so adding every `main` channel counted
  the same watts at two levels. `main_power_w()` now sums only feeds that have no
  `main` ancestor (``effective_feeds()``), and reports what it excluded in
  `MainPower.notes`. On the reference installation the whole-home feed count
  dropped from 6 to 2 and the reported total from ~14.9 kW to ~2.1 kW.
- **The same conductors could be counted twice.** Two CTs reading one wire
  (a load-manager tap and the panel feed it sits on) were both summed. Such a
  pair is now a *duplicate* candidate: reported, never silently merged, and only
  proposed when both feeds are active together, agree instant by instant, and
  are not a constant multiple of one another.
- **A circuit multiplier is no longer inferred.** Some CT hardware publishes the
  already-multiplied value. `measurement_multiplier` therefore defaults to `1.0`
  and is applied exactly once, only when the user sets it. Inferring it from
  `phase` or `ct_type` multiplied real readings by two.

### Added

- **Nesting candidates in the wizard.** `GET /topology/nesting` returns parent
  candidates (a `main` CT measured inside another `main` CT) and alias
  candidates (a duplicate measurement of the same conductors). Both pre-select in
  the wizard and neither is ever written without confirmation.
- **Honest "not inferable" reporting.** A load's level cannot be measured from
  power alone, so branch and dedicated-device CTs are listed under
  `not_inferable` instead of being guessed. Ambiguous parents are reported as
  ambiguous rather than resolved arbitrarily.

### Not changed

- No API version change (`/api/v1` stays at 1.1.0). The topology contract moves
  to `1.2.0`, which adds fields and changes no existing one.

## v0.1.6 — 2026-11-09

Home Assistant was showing this integration's version as a **commit hash**
(`eec273d`), not `0.1.5`. Nothing in the tree was wrong: every version field said
`0.1.5` and the matching container image was published. What was missing was
**metadata** — Home Assistant, HACS and the Marketplace resolve the displayed
version from the repository's git tags and GitHub Releases, and this repository
had never created either. With nothing to resolve they fell back to the branch
head and displayed its SHA. No engine or API change (`/api/v1` stays at 1.1.0).

### Added

- **A release pipeline.** Every release now gets an annotated git tag and a
  GitHub Release whose body is taken from `RELEASE_NOTES.md`, so the version a
  user is offered and the version in the tree cannot disagree. `main` publishes
  stable versions as "latest"; the `dev` branch publishes `-dev.N` builds as
  prereleases, which are never offered as "latest".
- **A release-contract check** (`tools/dev/check_release.py`) that runs in CI
  and in the verification harness. It fails if `manifest.json`, `const.py`,
  `addon/config.yaml`, `pyproject.toml` and the engine `__version__` disagree,
  if the release notes do not document the current version, or if the branch
  carries a version of the wrong kind.

### Fixed

- **The version fields had silently drifted.** The new check found two on its
  first run: `pyproject.toml` and `engine/wattmosaic_engine/__init__.py` both
  still said `0.1.3`, two releases behind. Both now track the release.
- **A documentation-only push could turn the App-image run red.** Its stale-tag
  check compared the published commit SHA against `HEAD`, so a commit that
  touched only documentation failed while building a byte-identical image. It
  now compares the paths that actually enter the image.

### Note for the development channel

`dev` builds numbered `0.2.0-dev1` … `0.2.0-dev9` exist and are unrelated to this
stable release. They remain prereleases and are not offered to stable users.

## v0.1.5 — 2026-11-08

An App install now announces itself, so the integration can be added from a
confirmation screen instead of a container hostname typed by hand — and energy
entities can no longer lose their recorded history when they move onto a real
device. No engine or API change (`/api/v1` stays at 1.1.0).

### Fixed

- **Binding an energy sensor to a real device could orphan its statistics.** The
  energy sensor was attached to the user's device *before* Home Assistant
  registered it. Home Assistant derives a `has_entity_name` entity's `entity_id`
  from the device it is created on, so the same load got
  `sensor.<real device>_estimated_energy` when its declaration resolved and
  `sensor.<engine device>_estimated_energy` when it did not. Declaring a device
  after the first start therefore changed the entity ID, and because the recorder
  migrates statistics only on an explicit rename, every kilowatt-hour already
  recorded stayed behind under the old ID. Entities are now always created on the
  WattMosaic device and *moved* afterwards through the registry
  (`device_id` only), which changes placement but never identity. On the live
  installation this would have orphaned up to 0.47 kWh per device already bound.
  A reload also adopts the stored device rather than moving the entity out and
  back, and a no-op move writes nothing.

### Added

- **The App announces itself (App installs).** `addon/discovery.py` tells the
  Supervisor the app's host and port once the engine answers `/healthz`, which
  Home Assistant turns into a **Discovered** card: one confirmation, no address
  to look up. The host is taken from the Supervisor's own record of the app,
  falling back to the container hostname and then the slug rule, because a
  locally installed app's name carries a repository-hash prefix nothing in the
  UI shows. Only a host and a port are announced — no token, no household data.
  The integration still probes the engine before creating an entry, so a stale
  announcement produces the ordinary connection error instead of a broken entry,
  and a discovered and a hand-typed entry for the same engine cannot duplicate.
  Every failure path is non-fatal: on plain Docker there is no Supervisor to
  announce to and the app still boots.
- **Manual setup is unchanged.** Both paths normalise the URL the same way, so
  they produce the same config entry; the installation guide now covers both.

### Known limitation

Discovery needs `ghcr.io/asxzy/wattmosaic-engine:0.1.5`, which is built only by
the release workflow on a push to `main`. Until that image is published the live
App keeps running `0.1.3` and will not announce itself; add the integration by
hand in the meantime.

### Also fixed

- **A deprecated Home Assistant API call.** Multi-engine service routing used
  `device_registry.async_get_device()` and `device.config_entries`, both
  deprecated in Home Assistant 2026.11 and removed in 2027.8 / 2027.10. The
  replacements do not exist in the 2024.11 minimum, so the lookup is an
  iteration of the registry instead; a static test now fails if any of the three
  deprecated registry APIs reappears (the third is using `registry.devices` as a
  mapping, removed in 2027.9).

## v0.1.4 — 2026-11-08

Per-device energy entities stop freezing after an engine reset, can be turned
off per device, and now attach to the physical Home Assistant device they
describe. No engine, API or contract change (`/api/v1` stays at 1.1.0), so the
App image is unaffected.

### Fixed

- **The energy meter froze permanently after any engine-side reset.** The
  integration pinned a `total_increasing` sensor at its previous value whenever
  the engine reported anything lower, on the belief that Home Assistant "adds
  the whole total again" on a decrease. It does not: HA detects a meter reset
  and continues the sum from the new value. The measured effect was worse than
  the problem — a series of `12.6 → 0.0 → 0.1 → 0.2 → 0.5` kWh published `12.6`
  at every step, so the meter never advanced again and every future kilowatt-hour
  was lost. The engine's total is now published unmodified when the reading is
  publishable, so a reset is visible and statistics resume.
- **A degraded reading could corrupt the energy total.** Stale, missing and
  bad-quality readings are now held: the previous total is republished rather
  than forwarding an untrustworthy value to HA's statistics engine.
- **Editing a device no longer re-enables its energy entity.** The opt-in
  checkbox had a fixed default of on, so turning energy off and later editing
  any other field on the same device would silently turn it back on. The form
  now shows the stored choice.
- **Changing the scan interval no longer discards every energy choice.** Home
  Assistant replaces a config entry's options wholesale, and the settings step
  is a separate branch from the per-device form, so it was dropping the whole
  per-device map. Both paths now carry it through.
- **A stored choice can no longer be misread as "enabled".** The opt-in map was
  re-coerced with `bool()`, under which the string `"false"` is true; options
  restored from an older entry could therefore keep creating an entity the user
  had turned off. The merge is now pure logic and coerces consistently.

### Added

- **Energy entity opt-out per device.** "Create an energy (kWh) entity"
  (default on) lets a load be excluded from the Energy Dashboard. Stored in the
  config entry; never sent to the engine.
- **Energy entities attach to the physical device.** When a device's declared
  state entity belongs to a real Home Assistant device, the energy sensor is
  created on that device instead of a synthetic "Inferred load" device. Power
  and diagnostic entities stay on the synthetic device so inference provenance
  is never mistaken for hardware telemetry.

### Known limitation

Because a decrease is forwarded, a *transient* dip that recovers is counted by
Home Assistant as a reset plus new energy, so it is double-counted. This is
HA's `total_increasing` contract (powercalc behaves the same way); the quality
gate is the mitigation.

## v0.1.3 — 2026-11-07

Fixes the reason a fresh install published no per-device power or energy at
all. No API or contract change (`/api/v1` stays at 1.1.0).

### Fixed

- **A fresh install never bootstrapped a topology.** The engine shipped
  `discover_candidate_topology` and the installation docs promised that it
  "discovers CT channels and proposes device mappings", but nothing called it —
  its only importer was its own unit test. With an empty database every
  inference cycle returned `{"skipped": "no topology configured"}`, that return
  value was never logged, and `/health` still reported `ok`. The integration only
  creates per-device entities from `snapshot.results`, so it published no
  per-device power or energy. Discovery now runs at startup when no topology is
  stored, waits up to 30 s for the first Home Assistant subscription, retries at
  most once per 60 s while nothing is configured, and logs the outcome.
- **Discovery produced an unusable topology.** Its classifier treated any
  channel whose id contained `"main"` as an incoming service feed, which on a
  real 36-channel installation classified 21 channels as mains (every
  `main_area_*` load), and it emitted `devices: []`, which the API rejects
  ("topology must contain at least one device"). Roles are now derived from
  position within the monitor: the shortest paired `ct1`/`ct2` stem is the panel
  feed, exactly two legs are one 240 V device, three or more legs are separate
  circuits sharing a name (defect #28), monitor aggregates are never circuits,
  and every non-main channel is owned by a device.
- **A reversed CT was published as a good zero.** Discovery now derives polarity
  from the observed reading. With the default `normal` polarity a negative
  reading is clipped to zero and reported as `direct_measured` 0 W with
  `quality: good`, which also hides that channel's share of the residual.
- **Vendor hardware names were hard-coded in two published modules.** The setup
  wizard filtered a fixed list of monitor brands from device candidates, and the
  audit tool recognised monitors by brand. Both now use the structural rule: a
  monitor is one hardware device publishing several power entities, and the
  wizard filters the token set shared by every channel. On a real snapshot the
  old brand list matched 33 devices where 4 were monitors.
- **A missing topology reported healthy.** `/api/v1/health` now exposes
  `details.topology = {configured, status, version, channels, devices}` and
  returns `degraded`, with the reason attached, when no topology is configured.
  The silent skip in the inference cycle logs a warning once per process.

### Verified

- Against a saved snapshot of the live installation: 38/38 channels and 28/28
  devices matched the stored topology, zero role disagreements, zero duplicate
  ids, matrix 32 × 28 with no unobserved devices. A real inference run produced
  28 per-device results summing to the measured 5 274.7 W, with the 9 770 W
  residual preserved rather than redistributed (reconciliation error 0.23 %).
- 28 new tests in `tests/unit/test_topology_bootstrap.py`; 15 guards each
  confirmed to fail when removed and pass when restored.
- 953 tests pass; all 10 required gates pass, `validate_addon.sh --no-build`
  59/59 with and without an operator `.env`.

## v0.1.2 — 2026-11-07

Fixes a defect that 0.1.1 exposed. No API or contract change (`/api/v1` stays
at 1.1.0).

### Fixed

- **The health probe re-scanned the whole database every 5 s.** `/api/v1/health`
  ran `PRAGMA integrity_check`, which reads the entire file. On a 392 MB
  database that measured ~1.2 s per call (6.8 s cold), synchronously on the
  event loop. This was harmless while the probe could never authenticate
  (0.1.0), but 0.1.1 fixed the probe, so the container `HEALTHCHECK` began
  polling `/healthz` → `/api/v1/health` every 5 s. Each poll blocked ingestion
  for over a second, and on slow App storage could exceed the 8 s probe timeout
  and flip a healthy engine to `unhealthy`, which lets the Supervisor watchdog
  restart it. Health now runs a cheap liveness query (`SELECT 1`) and reports
  the verdict of a single integrity scan performed at startup; the full scan is
  still available on demand from diagnostics. Measured cost per health call
  dropped from ~1200 ms to 0.006 ms.

## v0.1.1 — 2026-11-07

Fixes the defects that stopped a stock Home Assistant App install from
starting. No API or contract change (`/api/v1` stays at 1.1.0).

### Fixed

- **App never became healthy.** The container `HEALTHCHECK` called
  `/api/v1/health` directly with `WM_API_TOKEN`. That variable is set by
  `run.sh` inside PID 1, and a Docker health probe does not inherit it, so the
  request was always unauthenticated and returned 401. The probe now uses the
  gateway's `/healthz`, which performs the same upstream check with the token
  held in the gateway process. Probe timing was also tightened so a terminal
  health state is reached well inside the Supervisor's 120 s startup window.
- **Core-proxy URL was mangled.** `EngineConfig.from_env` appended `:8123` to
  any URL that had no port, turning `http://supervisor/core` into
  `http://supervisor/core:8123`. `urlsplit` reads the latter as host
  `supervisor` with path `/core:8123`, which the Supervisor rejects with HTTP
  401, so ingestion never connected when `ha_token` was left empty. The default
  port is now applied only to a bare host with no path.
- **Empty `api_token` denied every peer.** The gateway refused all clients when
  no token was configured, contradicting its own log line and breaking the
  integration on a default install. It now serves loopback and the Supervisor's
  internal network (`172.30.32.0/23`) and refuses everything else, so a
  published host port still fails closed.
- **Storage write test ran as root.** `run.sh` checked `/data` writability as
  root and then dropped to UID 10001; a volume owned by the wrong user passed
  the check and the engine died opening the database. The test now runs as the
  service user.

## v0.1.0 — 2026-11-05

First engineering-complete release of WattMosaic.

### Added

**Engine** (`wattmosaic-engine`)

- Read-only Home Assistant ingestion over WebSocket (`get_states`, registry
  queries, `state_changed` subscription). No service-call code path exists.
- Per-channel sample alignment with bounded buffers, staleness and
  repeated-value detection.
- Electrical topology model: mains, branches, dedicated CTs, nested circuits,
  L1/L2 phases, double-pole 240 V loads.
- Measurement matrix `y = A x` with constraints and non-negativity.
- Constrained NNLS disaggregation with identifiability analysis and explicit
  ambiguity reporting.
- Residual analysis that preserves unknown power instead of distributing it.
- Engineering confidence scoring (explicitly not a calibrated probability).
- Device model framework: binary, dimmable, variable-speed, multi-state,
  composite, time-varying appliance, residual.
- Learning pipeline: sample collection, rejection with reason codes, training,
  hold-out validation, promotion with margin, freeze and rollback.
- Operating-stage recognition for multi-stage appliances.
- Energy aggregation with trapezoidal integration over actual elapsed time,
  gap suppression, restart-safe bucket recomputation.
- Versioned SQLite schema (WAL) with migrations, integrity checks, retention,
  model history and export.
- Versioned HTTP API `/api/v1` with optional shared-token auth.
- Diagnostics with full secret redaction.

**Home Assistant integration**

- Config flow and options flow for engine connection, CT roles, phases,
  polarity, double-pole pairing and device mapping (candidates require explicit
  confirmation).
- Per-device sensors: power, energy, source, confidence, sample count, model
  validity, operating stage, running status, last inference, data quality.
- Whole-home sensors: L1, L2, total, direct, inferred, unknown residual,
  reconciliation error, quality score, engine status, learning status.
- Twelve services, with `confirm: true` required for destructive operations.
- Diagnostics download (secrets redacted).
- Entities become unavailable when results are stale or the engine is down.

**Deployment**

- Home Assistant OS App packaging (`addon/`) with ingress, watchdog, persistent
  `/data`, options schema.
- Standalone `Dockerfile` and `docker-compose.yml`.
- Health checks and graceful shutdown.

**Tooling**

- Read-only HA environment auditor (entities, devices, areas, CT inventory,
  duplicates, mapping candidates).
- Passive CT sampling collector and update profiler.
- Passive real-HA validation harness.
- Topology candidate builder from the real audit.
- Synthetic household simulator with ground truth and realistic imperfections.
- Verification harness (`tools/dev/verify.py`) and secret scanner.
- GitHub Actions CI.

### Observed characteristics of a typical multi-channel CT install

| Fact | Value |
| --- | --- |
| Home Assistant | 2026.11.0 |
| Power entities | 58 |
| Energy-monitor panels | 2 (panel A, panel B) + one feed CT pair |
| CT power channels | 36 |
| Typical median CT state-update interval | **15.7 s** |
| Distinct update bursts | yes — up to 69 entities in one poll cycle |
| Original ~2 s sampling assumption | **not supported** |

### Known limitations

- Topology is candidate until confirmed by the user. Auto-derived mappings are
  evidence-based suggestions, not facts.
- No per-device ground truth exists in a real home; accuracy figures come from
  synthetic data and are labelled as such.
- Double-pole pairing is inferred from channel naming.
- Confidence is an engineering score, not a probability.
- Deep learning is intentionally absent; the solvers are interpretable.

### Security

- Read-only toward Home Assistant; no actuation path.
- `.env` gitignored; `.env.example` contains placeholders only.
- Tokens redacted from logs, diagnostics and exports.
- Optional shared-token auth on the engine API.

### Upgrade notes

- This is the first release; no migrations from earlier versions.
- Future releases migrate the database forward automatically. Back up before
  downgrading — migrations are forward-only.
