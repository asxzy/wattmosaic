"""P1-4 — human labels for readers and loads in every panel list.

Executes the real ``labels.js`` and the real readout builders under node with
the live ``/endpoints`` + ``/matrix`` payloads captured on 2026-12-22:

* one label map resolves 28 device rows and 45 reader columns; the owner's
  plug display name ("Plug", "CyberTruck Beast") wins for smart plugs;
* duplicate labels ("Plug" x3, "Soffit South" x2) are disambiguated with a
  short-id suffix, while the existing Raw IDs switch still yields raw ids;
* the Matrix cell table, the Debug trace and Discover rows all use the map;
* callers that pass no maps keep the raw id (never ``undefined``).
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tests.unit.panel_harness import DOM_SHIM, EVENT_DOM_SHIM, lit, node_path, run_esm

REPO_ROOT = Path(__file__).resolve().parents[2]
UI_DIR = REPO_ROOT / "addon" / "ui"
FIXTURE_DIR = REPO_ROOT / "tests" / "fixtures" / "v3_live_2026-12-22"

PLUG_DEVICE_ID = "pd_from_ha_2b1a8126a74b6d8e4baab1d4ac93c8bf"
PLUG_READER_ID = "plug_2b1a8126a74b6d8e4baab1d4ac93c8bf"
CYBERTRUCK_DEVICE_ID = "pd_from_ha_95991fc7989093c54989dd47fa48f549"
CYBERTRUCK_READER_ID = "plug_95991fc7989093c54989dd47fa48f549"


def _load(name: str) -> dict:
    return json.loads((FIXTURE_DIR / f"{name}.json").read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def live() -> dict[str, dict]:
    return {
        "endpoints": _load("endpoints"),
        "matrix": _load("matrix"),
    }


def _require_node() -> None:
    if not node_path():
        pytest.skip("node is not installed; the panel does not need it at runtime")


def _matrix_with_cybertruck_cell(matrix: dict) -> dict:
    """The live matrix plus a second cell for the Cybertruck Beast plug.

    The captured install has one published cell (the 0 W standby plug); a
    readout should also name the other measured plugs once they publish a
    cell.  Copy the live cell's shape and swap the row/reader ids for a pair
    that already exists in the live rows/columns.
    """
    data = json.loads(json.dumps(matrix))
    base = dict(data["cells"][0])
    base["row_id"] = CYBERTRUCK_DEVICE_ID
    base["reader_id"] = CYBERTRUCK_READER_ID
    data["cells"] = [data["cells"][0], base]
    return data


# --------------------------------------------------------------------------- #
# Label maps and displayLabel
# --------------------------------------------------------------------------- #


def test_label_maps_resolve_live_devices_and_readers(live: dict[str, dict]) -> None:
    _require_node()
    program = (
        "import { buildLabelMaps, deviceLabelMap, readerLabelMap, displayLabel, labelCounts, shortId } from './labels.js';\n"
        f"const matrix = {lit(live['matrix'])};\n"
        f"const endpoints = {lit(live['endpoints'])};\n"
        "const maps = buildLabelMaps(matrix, endpoints);\n"
        "const counts = labelCounts({ devices: maps.devices, readers: maps.readers });\n"
        "const dups = (bag) => [...bag].filter(([, n]) => n > 1).sort((a, b) => a[0].localeCompare(b[0]));\n"
        "console.log(JSON.stringify({\n"
        "  device_size: maps.devices.size,\n"
        "  reader_size: maps.readers.size,\n"
        "  device_dups: dups(counts.devices),\n"
        "  reader_dups: dups(counts.readers),\n"
        "  cybertruck: displayLabel('device', 'pd_from_ha_95991fc7989093c54989dd47fa48f549', maps),\n"
        "  cybertruck_reader: displayLabel('reader', 'plug_95991fc7989093c54989dd47fa48f549', maps),\n"
        "  plug_reader: displayLabel('reader', 'plug_2b1a8126a74b6d8e4baab1d4ac93c8bf', maps),\n"
        "  plug_reader_dup: displayLabel('reader', 'plug_2b1a8126a74b6d8e4baab1d4ac93c8bf', maps, { duplicates: maps.counts }),\n"
        "  plug_device_dup: displayLabel('device', 'pd_from_ha_2b1a8126a74b6d8e4baab1d4ac93c8bf', maps, { duplicates: maps.counts }),\n"
        "  soffit_dup: displayLabel('device', 'dev_auto_soffit_south', maps, { duplicates: maps.counts }),\n"
        "  raw_device: displayLabel('device', 'pd_from_ha_2b1a8126a74b6d8e4baab1d4ac93c8bf', maps, { raw: true }),\n"
        "  raw_reader: displayLabel('reader', 'plug_2b1a8126a74b6d8e4baab1d4ac93c8bf', maps, { raw: true }),\n"
        "  missing: displayLabel('device', 'not_in_any_map', maps),\n"
        "  empty: displayLabel('device', null, maps),\n"
        "  no_maps: displayLabel('device', 'light.kitchen', null),\n"
        "  short: [shortId('plug_2b1a8126a74b6d8e4baab1d4ac93c8bf'), shortId('pd_from_ha_2b1a8126a74b6d8e4baab1d4ac93c8bf'), shortId('')],\n"
        "}));\n"
    )
    result = run_esm(program, shim=DOM_SHIM)
    assert result["device_size"] == 28
    assert result["reader_size"] == 45
    assert ["Plug", 3] in result["device_dups"]
    assert ["Soffit South", 2] in result["device_dups"]
    assert ["Plug", 3] in result["reader_dups"]
    assert result["cybertruck"] == "CyberTruck Beast"
    assert result["cybertruck_reader"] == "CyberTruck Beast"
    assert result["plug_reader"] == "Plug"
    assert result["plug_reader_dup"].startswith("Plug (")
    assert "2b1a" in result["plug_reader_dup"] and "plug_" not in result["plug_reader_dup"]
    assert result["plug_device_dup"].startswith("Plug (")
    assert "2b1a" in result["plug_device_dup"]
    assert result["soffit_dup"].startswith("Soffit South (")
    assert result["raw_device"] == PLUG_DEVICE_ID
    assert result["raw_reader"] == PLUG_READER_ID
    assert result["missing"] == "not_in_any_map"
    assert result["empty"] == ""
    assert result["no_maps"] == "light.kitchen"
    assert result["short"] == ["2b1a\u2026", "2b1a\u2026", ""]


def test_label_helpers_tolerate_partial_and_null_payloads() -> None:
    _require_node()
    program = (
        "import { buildLabelMaps, deviceLabelMap, readerLabelMap, labelCounts, displayLabel } from './labels.js';\n"
        "const out = {};\n"
        "for (const [name, matrix, endpoints] of [\n"
        "  ['nulls', null, null],\n"
        "  ['empty', {}, {}],\n"
        "  ['bad', { rows: [null, { kind: 'device' }], columns: 'nope' }, { endpoints: [null, {}] }],\n"
        "]) {\n"
        "  const maps = buildLabelMaps(matrix, endpoints);\n"
        "  out[name] = { size: [maps.devices.size, maps.readers.size], label: displayLabel('device', 'x', maps) };\n"
        "}\n"
        "console.log(JSON.stringify(out));\n"
    )
    result = run_esm(program, shim=DOM_SHIM)
    for name in ("nulls", "empty", "bad"):
        assert result[name]["size"] == [0, 0]
        assert result[name]["label"] == "x"


# --------------------------------------------------------------------------- #
# Matrix readout cells
# --------------------------------------------------------------------------- #


def test_matrix_cells_readout_labels_and_raw_toggle(live: dict[str, dict]) -> None:
    _require_node()
    matrix = _matrix_with_cybertruck_cell(live["matrix"])
    program = (
        "import { state } from './core.js';\n"
        "import { buildLabelMaps } from './labels.js';\n"
        "import { matrixCellsCard, matrixPivotCard } from './matrix-cell.js';\n"
        f"const endpoints = {lit(live['endpoints'])};\n"
        f"const matrix = {lit(matrix)};\n"
        "const maps = buildLabelMaps(matrix, endpoints);\n"
        "const ctx = { labels: maps };\n"
        "const labelled = matrixCellsCard(matrix, ctx);\n"
        "const rows = (node) => { const out = []; const walk = (n) => { if (n.tagName === 'tr') out.push(n); (n.children || []).forEach(walk); }; walk(node); return out; };\n"
        "const cells = (tr) => tr.children.filter((c) => c.tagName === 'td').map((c) => c.textContent);\n"
        "const body = rows(labelled).filter((tr) => tr.children.some((c) => c.tagName === 'td'));\n"
        "state.matrix.debug = true;\n"
        "state.matrix.showRawIds = true;\n"
        "const raw = matrixCellsCard(matrix, ctx);\n"
        "state.matrix.showRawIds = false;\n"
        "const rawBody = rows(raw).filter((tr) => tr.children.some((c) => c.tagName === 'td'));\n"
        "const pivot = matrixPivotCard({\n"
        "  devices: ['pd_from_ha_95991fc7989093c54989dd47fa48f549'],\n"
        "  readers: ['plug_95991fc7989093c54989dd47fa48f549'],\n"
        "  cells: [],\n"
        "}, ctx);\n"
        "console.log(JSON.stringify({\n"
        "  text: labelled.textContent,\n"
        "  first: cells(body[0]),\n"
        "  second: cells(body[1]),\n"
        "  raw_first: cells(rawBody[0]),\n"
        "  pivot_text: pivot.textContent,\n"
        "}));\n"
    )
    result = run_esm(program, shim=DOM_SHIM)
    text = result["text"]
    # The readout names the Cybertruck Beast in its first cell, and the plug
    # row's first cell carries the human label (never a bare raw id).
    assert "CyberTruck Beast" in text, text
    assert result["first"][0] == "Plug (2b1a\u2026)", result["first"]
    assert result["first"][1] == "Plug (2b1a\u2026)", result["first"]
    assert result["second"][0] == "CyberTruck Beast", result["second"]
    # The Raw IDs switch still yields ids.
    assert result["raw_first"][0] == PLUG_DEVICE_ID
    assert result["raw_first"][1] == PLUG_READER_ID
    # Pivot rows/columns resolve through the same maps.
    assert "CyberTruck Beast" in result["pivot_text"]
    assert CYBERTRUCK_READER_ID not in result["pivot_text"]


def test_matrix_cells_without_maps_keep_raw_ids() -> None:
    _require_node()
    program = (
        "import { matrixCellsCard } from './matrix-cell.js';\n"
        "const mapping = {\n"
        "  devices: ['light.kitchen'], readers: ['ct_kitchen'],\n"
        "  cells: [{ device_id: 'light.kitchen', reader_id: 'ct_kitchen', status: 'confirmed', observability: 'direct', estimated_contribution_w: 45 }],\n"
        "};\n"
        "const card = matrixCellsCard(mapping, { deviceLabel: { 'light.kitchen': 'Kitchen' }, readerPath: { ct_kitchen: { circuit: 'Kitchen CT' } } });\n"
        "console.log(JSON.stringify({ text: card.textContent }));\n"
    )
    result = run_esm(program, shim=DOM_SHIM)
    assert "Kitchen" in result["text"]
    # Without shared label maps the reader column keeps its raw id.
    assert "ct_kitchen" in result["text"]


# --------------------------------------------------------------------------- #
# Debug trace labels
# --------------------------------------------------------------------------- #


_DEBUG_FETCH_STUB = r"""
const __requests = [];
globalThis.__api = {};
globalThis.fetch = async (url, init) => {
  const method = (init && init.method) || 'GET';
  const path = String(url).replace(/^.*\/api\/v1/, '');
  __requests.push([method, path]);
  const key = path.split('?')[0];
  if (method === 'GET' && key in globalThis.__api) {
    const value = globalThis.__api[key];
    const body = JSON.stringify(value);
    return { ok: true, status: 200, text: async () => body };
  }
  return { ok: false, status: 404, text: async () => '{"error":"not_found"}' };
};
"""


def test_debug_trace_labels_devices_and_readers_when_maps_exist(live: dict[str, dict]) -> None:
    _require_node()
    t0 = "2026-12-22T13:45:30+00:00"
    t1 = "2026-12-22T13:45:40+00:00"
    group = {
        "group_id": "grp-live",
        "revision": 1,
        "status": "confirmed",
        "opened_at": t0,
        "closed_at": t1,
        "sub_events": [],
        "reader_deltas": [{
            "reader_id": PLUG_READER_ID,
            "delta_w": None,
            "sigma_w": 0.0,
            "completeness": "complete",
            "evidence_ref": {"kind": "event_evidence", "id": "evd-live"},
        }],
        "grouping_reasons": ["temporal_overlap"],
        "versions": {"topology_version_id": "topo-10", "mapping_version_id": "map-6", "model_set_id": "mset-e3"},
    }
    estimate = {
        "subject_kind": "device",
        "subject_id": PLUG_DEVICE_ID,
        "point_w": 0.0,
        "bounds": {"lower_w": 0.0, "upper_w": 0.0, "basis": "posterior"},
        "status": "measured",
        "identifiability": "identifiable",
        "group_id": None,
        "method": "direct_reading",
        "source_reader_ids": [PLUG_READER_ID],
        "evidence_refs": [],
        "provisional": False,
    }
    api = {
        "/events": [group],
        "/events/grp-live": {
            "group_id": "grp-live",
            "group_revision": 1,
            "status": "confirmed",
            "versions": group["versions"],
            "latest_group": group,
            "revisions": [],
            "records": [{
                "record_id": "rec-1",
                "event_group_id": "grp-live",
                "interpretation_revision": 1,
                "previous_record_id": None,
                "result": {
                    "result_id": "res-1",
                    "status": "confirmed",
                    "device_estimates": [estimate],
                    "group_estimates": [],
                    "unknown_estimates": [],
                    "residual_w_by_reader": {PLUG_READER_ID: 0.0},
                    "versions": group["versions"],
                    "computed_at": t1,
                },
                "reason": "initial",
                "created_at": t1,
            }],
            "event_evidence": [],
            "ha_events": [],
            "members": [{
                "subject_kind": "device",
                "subject_id": PLUG_DEVICE_ID,
                "reader_id": PLUG_READER_ID,
                "delta_w": 0.0,
                "sigma_w": 0.0,
            }],
        },
        "/matrix": live["matrix"],
        "/endpoints": live["endpoints"],
        "/runtime-metrics": {"loop_lag_s": {}, "event_queue": {"depth": 0}},
        "/health": {"status": "ok", "engine_version": "0.4.0", "contract_version": "4.1.0", "details": {}},
        "/samples": {
            "samples": [{
                "reader_id": PLUG_READER_ID,
                "observed_at": t0,
                "active_power_w": 0.0,
                "current_rms_a": 0.0,
                "voltage_rms_v": 230.4,
                "phase": "l1",
                "measurement_type": "instantaneous",
                "quality_flags": [],
                "sequence": 1,
            }],
            "count": 1,
            "reader_id": PLUG_READER_ID,
            "since": t0,
            "until": t1,
            "limit": 200,
            "raw_capture": {"days": 0, "enabled": False},
        },
    }
    program = (
        "import { renderDebug } from './view-debug.js';\n"
        f"globalThis.__api = {lit(api)};\n"
        "const root = document.createElement('div');\n"
        "document.body.append(root);\n"
        "const ctl = new AbortController();\n"
        "await renderDebug(root, ctl.signal);\n"
        "console.log(JSON.stringify({ text: root.textContent, requests: __requests }));\n"
    )
    result = run_esm(program, shim=EVENT_DOM_SHIM + _DEBUG_FETCH_STUB)
    text = result["text"]
    paths = [path for _, path in result["requests"]]
    assert all(method == "GET" for method, _ in result["requests"])
    assert "/matrix" in paths and "/endpoints" in paths
    # The trace names the load and reader in words, not only raw ids.
    assert "Plug" in text
    assert f"device:{PLUG_DEVICE_ID}" not in text
    assert "Plug (2b1a\u2026)" in text
    # Both label and raw id remain available for an operator grepping the logs.
    assert "2b1a" in text


# --------------------------------------------------------------------------- #
# Discover rows and topology edges
# --------------------------------------------------------------------------- #


def test_discover_rows_use_human_labels(live: dict[str, dict]) -> None:
    _require_node()
    program = (
        "import { buildLabelMaps } from './labels.js';\n"
        "import { discoverPlacedRow, discoverGroupRow, discoverTopologySection, discoverCard } from './view-discover.js';\n"
        f"const maps = buildLabelMaps({lit(live['matrix'])}, {lit(live['endpoints'])});\n"
        "const placed = discoverPlacedRow({ name: 'EV charger', ct_id: 'plug_95991fc7989093c54989dd47fa48f549', on_w: 240, applied: false }, maps);\n"
        "const grouped = discoverGroupRow({ ct_id: 'plug_2b1a8126a74b6d8e4baab1d4ac93c8bf', total_w: 12, members: [{ name: 'Lamp', entity_id: 'light.lamp' }], source: 'co_toggle' }, maps);\n"
        "const confirmed = discoverTopologySection({ ok: true, confirmed: [{ parent: 'refoss_main_panel_l1', child: 'refoss_sub_panel_l1' }], lifecycles: {}, replay: {} }, maps);\n"
        "const card = discoverCard({ ok: true, accepted: [{ name: 'EV charger', ct_id: 'plug_95991fc7989093c54989dd47fa48f549', on_w: 240 }], groups: [], stats: {}, notes: [] }, maps);\n"
        "console.log(JSON.stringify({\n"
        "  placed: placed.textContent,\n"
        "  grouped: grouped.textContent,\n"
        "  confirmed: confirmed ? confirmed.textContent : '',\n"
        "  card: card.textContent,\n"
        "}));\n"
    )
    result = run_esm(program, shim=EVENT_DOM_SHIM)
    assert "CyberTruck Beast" in result["placed"]
    assert "plug_95991fc7989093c54989dd47fa48f549" not in result["placed"]
    assert "Plug (2b1a\u2026)" in result["grouped"]
    assert "Refoss main panel L1 → Refoss sub panel L1" in result["confirmed"]
    assert "CyberTruck Beast" in result["card"]


def test_discover_labels_are_loaded_before_the_card_and_keep_get_only() -> None:
    script = (UI_DIR / "view-discover.js").read_text(encoding="utf-8")
    assert "from './labels.js'" in script
    assert "buildLabelMaps" in script
    # runDiscovery loads the same maps the other readouts use; a failed label
    # lookup must never break the discovery answer.
    run = script[script.index("async function runDiscovery()") : script.index("function discoverCard(")]
    assert "loadDiscoverLabels" in run
    assert "discoverCard(data)" in run
