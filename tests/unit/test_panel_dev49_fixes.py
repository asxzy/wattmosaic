"""dev.49 panel fixes from the live dev.48 confirm round.

Failing-first tests for findings 2–7 of the dev.48 functional review:

2. A stale device's stored record rows each carry the stale cue — one DOM
   node reused across rows left only the last row with the cue.
3. A device estimate with ``source_reader_ids`` and zero matrix cells renders
   the human reader label (no ``[object HTMLSpanElement]``), and the raw-id
   fallback renders flat ids joined by commas.
4. ``ago()`` over 24 h prints an explicit UTC calendar date (``YYYY-MM-DD
   UTC``) regardless of the local timezone; under 24 h keeps relative wording.
5. A null residual where known contributions exceed the measured reading is
   disclosed in the matrix reader drill and the grid, without changing
   numbers; normal / absent / residual-present rows carry no disclosure.
6. A cell drill says when the read-time cell mapping differs from the newest
   stored ``mapping_history`` row, and stays quiet when they agree.
7. The topology hidden-edge breakdown counts the hidden remainder only.

Everything executes the real shipped ES modules under node.
"""

from __future__ import annotations

import copy
import json
import os
from pathlib import Path

import pytest

from tests.unit.panel_harness import lit, node_path, run_esm
from tests.unit.test_panel_dev43_devices import (
    _FETCH,
    _SHIM,
    _WALK,
    _render_devices,
    _tree,
)
from tests.unit.test_panel_dev46_fixes import (
    PLUG,
    _numeric_row,
    _plug_detail_api,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
MATRIX_FIXTURE = REPO_ROOT / "tests" / "fixtures" / "matrix" / "hb17_payload.json"

HUMID = "dev_auto_main_floor_humidifier_running"
HUMID_READER = "refoss_sub_panel_main_floor_humidifier"
STALE_CUE = "Stored record — reader stale"
NEGATIVE_FURNACE = "Known contributions exceed the measured reading by 121 W — residual not reported"
NEGATIVE_PLUG = "Known contributions exceed the measured reading by 0.10 W — residual not reported"
HISTORY_NOTE = (
    "The current cell is the read-time view (it can overlay the latest numeric "
    "estimate); the newest stored history row shows the persisted mapping."
)


def _require_node() -> None:
    if not node_path():
        pytest.skip("node is not installed; the panel does not need it at runtime")


def _matrix_payload() -> dict:
    return json.loads(MATRIX_FIXTURE.read_text(encoding="utf-8"))


# --------------------------------------------------------------------------- #
# 2. Stale cue per record row (fresh node for every row)
# --------------------------------------------------------------------------- #


def _three_record_stale_api(*, stale: bool) -> dict:
    api = _plug_detail_api(stale=stale)
    records = api[f"/devices/{PLUG}/records"]
    base = records[0]
    for idx, (record_id, when) in enumerate((
        ("rec-plug-2", "2026-12-28T18:37:18+00:00"),
        ("rec-plug-3", "2026-12-28T17:37:18+00:00"),
    ), start=1):
        clone = copy.deepcopy(base)
        clone["record_id"] = record_id
        clone["created_at"] = when
        clone["updated_at"] = when
        clone["interpretation_revision"] = 12 - idx
        records.append(clone)
    return api


def _render_status_cells(api: dict) -> dict:
    program = (
        _FETCH
        + _WALK
        + "import { state } from './core.js';\n"
        + "import { renderDevice } from './view-devices.js';\n"
        + f"Object.assign(__api, {lit(api)});\n"
        + "state.matrix.showRawIds = false;\n"
        + f"state.deviceId = {lit(PLUG)};\n"
        + "const root = document.createElement('div'); document.body.append(root);\n"
        + "await renderDevice(root, new AbortController().signal);\n"
        + "const cells = walk(root).filter((n) => hasClass(n, 'record-status')).map((n) => n.textContent);\n"
        + f"const cueText = {lit(STALE_CUE)};\n"
        + "const cues = walk(root).filter((n) => hasClass(n, 'badge') && n.textContent === cueText);\n"
        + "// Real DOM append moves a shared node into its last parent; the shim\n"
        + "// keeps references, so distinct cue instances prove per-row nodes.\n"
        + "const distinct = new Set(walk(root).filter((n) => hasClass(n, 'record-status'))\n"
        + "  .map((s) => walk(s).find((n) => hasClass(n, 'badge') && n.textContent === cueText)).filter(Boolean)).size;\n"
        + "console.log(JSON.stringify({ cells, cues: cues.length, distinct, visible: visibleText(root) }));\n"
    )
    return run_esm(program, shim=_SHIM)


def test_stale_device_every_record_row_carries_the_stale_cue() -> None:
    _require_node()
    out = _render_status_cells(_three_record_stale_api(stale=True))
    cells = out["cells"]
    assert len(cells) == 3, cells
    for cell in cells:
        assert STALE_CUE in cell, cell
    assert out["distinct"] == 3, out
    # The caption above the table is still present once, plus three cues.
    history = out["visible"][out["visible"].index("Inference records"):]
    assert history.count(STALE_CUE) >= 4, history[:1600]
    assert "0.60 W" in history and "Rev 12" in history, history[:1200]


def test_fresh_device_record_rows_have_no_stale_cue() -> None:
    _require_node()
    out = _render_status_cells(_three_record_stale_api(stale=False))
    assert out["cells"] == [], out["cells"]
    history = out["visible"][out["visible"].index("Inference records"):]
    assert STALE_CUE not in history, history[:1200]
    assert "0.60 W" in history and "Rev 12" in history, history[:1200]


# --------------------------------------------------------------------------- #
# 3. Reader labels for an estimate with zero cells; flat raw-id fallback
# --------------------------------------------------------------------------- #


def _humidifier_api() -> dict:
    row = _numeric_row(HUMID, "Main Floor Humidifier Running", 116.6715,
                       reader=HUMID_READER)
    return {
        "/devices": [row],
        "/matrix": {
            "rows": [{"kind": "device", "row_id": HUMID,
                      "label": "Main Floor Humidifier Running", "children": []}],
            "columns": [{"kind": "reader", "reader_id": HUMID_READER,
                         "label": "Main floor humidifier", "children": []}],
            "cells": [],
            "reader_totals": {
                HUMID_READER: {"measured_w": 4.16, "known_contrib_w": None,
                               "residual_w": 4.16, "unknown_w": None},
            },
            "stale_sources": [],
        },
        "/endpoints": [],
        "/diagnostics": {"models": {"available": True, "devices": {}, "subjects": []}},
        "/status": {},
        "/health": {},
        "/snapshot": {},
        "/topology/tree": _tree([(HUMID, "Main Floor Humidifier Running", HUMID_READER)]),
    }


def test_estimate_with_source_reader_ids_and_no_cells_renders_human_reader_label() -> None:
    _require_node()
    cards = _render_devices(_humidifier_api())["cards"]
    card = cards[HUMID]
    assert "Reader Main floor humidifier" in card, card
    assert "[object" not in card, card
    assert HUMID_READER not in card, card


def test_device_card_raw_reader_fallback_is_flat_joined_ids() -> None:
    _require_node()
    device = {
        "adapted": True,
        "id": "dev_hum",
        "name": "Humidifier",
        "kind": "device",
        "status": "unknown",
        "point_w": None,
        "bounds": None,
        "has_power": False,
        "has_estimate": False,
        "identifiability": "unknown",
        "source_reader_ids": ["raw_reader_a", "raw_reader_b"],
        "reader_labels": [],
        "cell_count": 0,
        "cell_numeric": False,
        "updated_at": None,
        "unavailable_reason": "not_yet_estimated",
        "mapped": True,
        "stale": False,
        "mapping_status": None,
        "provisional": False,
        "group_id": None,
    }
    program = (
        _WALK
        + "import { deviceCard } from './view-devices.js';\n"
        + f"const dev = {lit(device)};\n"
        + "const card = deviceCard(dev);\n"
        + "const fallback = walk(card).find((n) => hasClass(n, 'dc-reader-fallback'));\n"
        + "console.log(JSON.stringify({\n"
        + "  text: card.textContent,\n"
        + "  fallbackText: fallback ? fallback.textContent : null,\n"
        + "  children: fallback ? fallback.children.length : 0,\n"
        + "}));\n"
    )
    out = run_esm(program, shim=_SHIM)
    assert "[object" not in out["text"], out["text"]
    assert out["fallbackText"] == "raw_reader_a, raw_reader_b", out
    assert out["children"] == 3, out
    assert "raw_reader_a, raw_reader_b" in out["text"], out["text"]


# --------------------------------------------------------------------------- #
# 4. ago() over 24 h: explicit UTC calendar date
# --------------------------------------------------------------------------- #


def test_ago_over_a_day_is_explicit_utc_date_under_chicago_timezone() -> None:
    _require_node()
    program = (
        "Date.now = () => Date.parse('2026-12-30T02:30:00Z');\n"
        "import { ago } from './core.js';\n"
        "console.log(JSON.stringify({\n"
        "  day25: ago('2026-12-29T01:24:18Z'),\n"
        "  day30: ago('2026-11-30T01:19:27Z'),\n"
        "  at24: ago('2026-12-29T02:30:00Z'),\n"
        "  h23: ago('2026-12-29T03:30:00Z'),\n"
        "  m5: ago('2026-12-30T02:25:00Z'),\n"
        "  future: ago('2026-12-30T02:31:00Z'),\n"
        "  invalid: ago('not a date'),\n"
        "  absent: ago(null),\n"
        "}));\n"
    )
    old_tz = os.environ.get("TZ")
    os.environ["TZ"] = "America/Chicago"
    try:
        out = run_esm(program, shim=_SHIM)
    finally:
        if old_tz is None:
            os.environ.pop("TZ", None)
        else:
            os.environ["TZ"] = old_tz
    # UTC date is 2026-12-29 even though the Chicago local date is 12/28/2026.
    assert out["day25"] == "2026-12-29 UTC", out
    assert out["day30"] == "2026-11-30 UTC", out
    assert out["at24"] == "2026-12-29 UTC", out
    assert out["h23"] == "23h ago", out
    assert out["m5"] == "5m ago", out
    assert out["future"] == "02:31:00 UTC", out
    assert out["invalid"] == "—" and out["absent"] == "—", out


# --------------------------------------------------------------------------- #
# 5. Negative residual disclosure (reader drill and matrix grid)
# --------------------------------------------------------------------------- #


def _negative_payload() -> dict:
    payload = _matrix_payload()
    payload["reader_totals"].update({
        "refoss_main_panel_upper_floor_furance": {
            "measured_w": 16.623, "known_contrib_w": 137.141,
            "residual_w": None, "unknown_w": None,
        },
        "plug_2b1a": {
            "measured_w": 0.0, "known_contrib_w": 0.1,
            "residual_w": None, "unknown_w": None,
        },
        "normal_reader": {
            "measured_w": 100.0, "known_contrib_w": 40.0,
            "residual_w": 60.0, "unknown_w": None,
        },
        "measured_missing": {
            "measured_w": None, "known_contrib_w": 10.0,
            "residual_w": None, "unknown_w": None,
        },
        "residual_present": {
            "measured_w": 10.0, "known_contrib_w": 20.0,
            "residual_w": 0.0, "unknown_w": None,
        },
        "known_equal": {
            "measured_w": 3.0, "known_contrib_w": 3.0,
            "residual_w": None, "unknown_w": None,
        },
    })
    return payload


def test_negative_residual_helper_conditions() -> None:
    _require_node()
    program = (
        "import { negativeResidualNote, mappingBlocksDiffer } from './matrix-model.js';\n"
        "const r = (o) => negativeResidualNote(o);\n"
        "console.log(JSON.stringify({\n"
        "  furnace: r({ measured_w: 16.623, known_contrib_w: 137.141, residual_w: null }),\n"
        "  plug: r({ measured_w: 0.0, known_contrib_w: 0.1, residual_w: null }),\n"
        "  normal: r({ measured_w: 100, known_contrib_w: 40, residual_w: 60 }),\n"
        "  absent: r({ measured_w: null, known_contrib_w: 10, residual_w: null }),\n"
        "  present: r({ measured_w: 10, known_contrib_w: 20, residual_w: 0 }),\n"
        "  equal: r({ measured_w: 3, known_contrib_w: 3, residual_w: null }),\n"
        "  differ: mappingBlocksDiffer({ observability: 'inferred', mapping_status: 'provisional' },\n"
        "                               { observability: 'unknown', mapping_status: 'provisional' }),\n"
        "  same: mappingBlocksDiffer({ observability: 'inferred', mapping_status: 'provisional', valid_from: 't1' },\n"
        "                             { observability: 'inferred', mapping_status: 'provisional', valid_from: 't1' }),\n"
        "}));\n"
    )
    out = run_esm(program, shim=_SHIM)
    assert out["furnace"] == NEGATIVE_FURNACE, out
    assert out["plug"] == NEGATIVE_PLUG, out
    assert out["normal"] is None and out["absent"] is None, out
    assert out["present"] is None and out["equal"] is None, out
    assert out["differ"] is True and out["same"] is False, out


def test_reader_drill_discloses_negative_residual_per_reader() -> None:
    _require_node()
    payload = _negative_payload()
    program = (
        "import { matrixReaderDrill } from './matrix-drill.js';\n"
        f"const p = {lit(payload)};\n"
        "const out = {\n"
        "  furnace: matrixReaderDrill(p, 'refoss_main_panel_upper_floor_furance').textContent,\n"
        "  plug: matrixReaderDrill(p, 'plug_2b1a').textContent,\n"
        "  normal: matrixReaderDrill(p, 'normal_reader').textContent,\n"
        "  missing: matrixReaderDrill(p, 'measured_missing').textContent,\n"
        "  present: matrixReaderDrill(p, 'residual_present').textContent,\n"
        "  equal: matrixReaderDrill(p, 'known_equal').textContent,\n"
        "  all: matrixReaderDrill(p).textContent,\n"
        "};\n"
        "console.log(JSON.stringify(out));\n"
    )
    out = run_esm(program, shim=_SHIM)
    assert NEGATIVE_FURNACE in out["furnace"], out["furnace"]
    assert NEGATIVE_PLUG in out["plug"], out["plug"]
    assert "Known contributions exceed" not in out["normal"], out["normal"]
    assert "Known contributions exceed" not in out["missing"], out["missing"]
    assert "Known contributions exceed" not in out["present"], out["present"]
    assert "Known contributions exceed" not in out["equal"], out["equal"]
    # The all-readers table labels each disclosure with its own reader.
    assert NEGATIVE_FURNACE in out["all"] and NEGATIVE_PLUG in out["all"], out["all"]
    assert "refoss_main_panel_upper_floor_furance: " + NEGATIVE_FURNACE in out["all"], out["all"]
    # Numbers are unchanged: the residual cell still prints an em dash.
    assert "—" in out["furnace"], out["furnace"]


def test_matrix_grid_discloses_negative_residual_without_changing_cells() -> None:
    _require_node()
    payload = _matrix_payload()
    payload["reader_totals"]["ct_circuit_b"] = {
        "measured_w": 16.623, "known_contrib_w": 137.141,
        "residual_w": None, "unknown_w": None,
    }
    plain = _matrix_payload()
    program = (
        _WALK
        + "import { matrixGridCard } from './view-matrix.js';\n"
        + f"const withNeg = {lit(payload)};\n"
        + f"const plain = {lit(plain)};\n"
        + "const cardNeg = matrixGridCard(withNeg, () => {}, {}, () => {});\n"
        + "const cardPlain = matrixGridCard(plain, () => {}, {}, () => {});\n"
        + "const negNotes = walk(cardNeg).filter((n) => hasClass(n, 'matrix-negative-residual-note'));\n"
        + "const plainNotes = walk(cardPlain).filter((n) => hasClass(n, 'matrix-negative-residual-note'));\n"
        + "const residualRow = walk(cardNeg).find((n) => n.dataset && n.dataset.total === 'residual_w');\n"
        + "const cells = residualRow ? residualRow.children.filter((c) => c.tagName === 'td' && !hasClass(c, 'matrix-grid-now')) : [];\n"
        + "console.log(JSON.stringify({\n"
        + "  negText: cardNeg.textContent,\n"
        + "  negNotes: negNotes.map((n) => n.textContent),\n"
        + "  plainText: cardPlain.textContent,\n"
        + "  plainNotes: plainNotes.length,\n"
        + "  cells: cells.map((c) => c.textContent),\n"
        + "}));\n"
    )
    out = run_esm(program, shim=_SHIM)
    assert "Circuit B: " + NEGATIVE_FURNACE in out["negText"], out["negText"]
    assert out["negNotes"] == ["Circuit B: " + NEGATIVE_FURNACE], out["negNotes"]
    assert out["plainNotes"] == 0, out["plainNotes"]
    assert "Known contributions exceed" not in out["plainText"], out["plainText"]
    # The residual cell itself still shows the absent em dash, not a number.
    assert "—" in out["cells"], out["cells"]


# --------------------------------------------------------------------------- #
# 6. Cell drill: read-time cell mapping vs newest stored history row
# --------------------------------------------------------------------------- #


def _drill_program(payload: dict) -> str:
    cell_common = {
        "row_kind": "device",
        "row_id": "pd_tv",
        "reader_id": "plug_tv",
        "mapping": {
            "observability": "inferred",
            "relation_type": None,
            "mapping_status": "provisional",
            "mapping_confidence": None,
            "valid_from": "2026-12-30T02:53:48.509873Z",
            "valid_until": None,
        },
        "power": {
            "measurement_status": "estimated",
            "estimated_power_w": 76.569,
            "bounds": {"lower_w": 76.569, "upper_w": 76.569, "basis": "posterior"},
        },
        "identifiability": "identifiable",
        "group_id": None,
        "confidence": {},
        "event_association": {},
        "provenance": {
            "sources_used": [], "evidence_refs": [],
            "topology_version_id": "topo-3", "model_version_id": None,
            "mapping_version_id": "map-7",
        },
        "timestamps": {},
    }
    no_est = copy.deepcopy(cell_common)
    no_est["power"] = {"measurement_status": "unknown", "estimated_power_w": None,
                       "bounds": None}
    no_est["identifiability"] = "insufficient_evidence"
    detail_diff = {
        "row_kind": "device", "row_id": "pd_tv", "reader_id": "plug_tv",
        "mapping_history": [{
            "mapping": {
                "observability": "unknown",
                "relation_type": None,
                "mapping_status": "provisional",
                "mapping_confidence": None,
                "valid_from": "2026-12-30T02:53:48.509873Z",
                "valid_until": None,
            },
        }],
    }
    detail_same = copy.deepcopy(detail_diff)
    detail_same["mapping_history"][0]["mapping"] = copy.deepcopy(cell_common["mapping"])
    return (
        _WALK
        + "import { matrixCellDrill } from './matrix-drill.js';\n"
        + f"const payload = {lit(payload)};\n"
        + f"const est = {lit(cell_common)};\n"
        + f"const noEst = {lit(no_est)};\n"
        + f"const diff = {lit(detail_diff)};\n"
        + f"const same = {lit(detail_same)};\n"
        + "const estDiff = matrixCellDrill(est, payload, { devices: [], snapshot: null, detail: diff });\n"
        + "const estSame = matrixCellDrill(est, payload, { devices: [], snapshot: null, detail: same });\n"
        + "const estNoHistory = matrixCellDrill(est, payload, { devices: [], snapshot: null, detail: { mapping_history: [] } });\n"
        + "const noEstDiff = matrixCellDrill(noEst, payload, { devices: [], snapshot: null, detail: diff });\n"
        + "const signs = (n) => walk(n).filter((x) => hasClass(x, 'matrix-cell-mapping-history-note')).map((x) => x.textContent);\n"
        + "console.log(JSON.stringify({\n"
        + "  estDiffNotes: signs(estDiff), estDiffText: estDiff.textContent,\n"
        + "  estSameNotes: signs(estSame), estSameText: estSame.textContent,\n"
        + "  estNoHistoryNotes: signs(estNoHistory),\n"
        + "  noEstDiffNotes: signs(noEstDiff), noEstDiffText: noEstDiff.textContent,\n"
        + "}));\n"
    )


def test_cell_drill_shows_mapping_history_hint_only_when_mapping_differs() -> None:
    _require_node()
    out = run_esm(_drill_program(_matrix_payload()), shim=_SHIM)
    # Estimated branch: differing observability -> one hint.
    assert out["estDiffNotes"] == [HISTORY_NOTE], out["estDiffNotes"]
    assert HISTORY_NOTE in out["estDiffText"], out["estDiffText"]
    # Equal mapping blocks with no newest history numeric value: the current
    # numeric cell still differs from the newest (absent) history numeric, so
    # dev.51 item 8 keeps the read-time overlay note.
    assert out["estSameNotes"] == [HISTORY_NOTE], out["estSameNotes"]
    assert HISTORY_NOTE in out["estSameText"], out["estSameText"]
    # No stored history rows -> no hint.
    assert out["estNoHistoryNotes"] == [], out["estNoHistoryNotes"]
    # No-estimate branch: the current cell has no numeric estimate, so the
    # read-time-vs-history hint never appears.
    assert out["noEstDiffNotes"] == [], out["noEstDiffNotes"]
    assert HISTORY_NOTE not in out["noEstDiffText"], out["noEstDiffText"]


# --------------------------------------------------------------------------- #
# 7. Topology hidden-edge breakdown counts the hidden remainder only
# --------------------------------------------------------------------------- #


def _edges(count: int, provisional_count: int) -> list[dict]:
    edges = []
    for idx in range(count):
        provisional = idx < provisional_count
        edges.append({
            "edge_id": f"edge-{idx}",
            "parent": {"kind": "reader", "id": "ct_a"},
            "child": {"kind": "device", "id": f"dev-{idx}"},
            "lifecycle": "provisional" if provisional else "structural",
            "provisional": provisional,
            "edge_type": "contains",
            "confidence": 0.9,
            "strength": 0.9,
            "conflict_ratio": 0.0,
            "evidence_count": 3,
            "source": "structural",
            "version_id": "topo-1",
            "matrix_drill": "#/matrix",
        })
    return edges


def test_topology_hidden_edges_breakdown_counts_only_hidden_remainder() -> None:
    _require_node()
    # 35 actionable: 8 shown (all provisional), hidden 27 = 19 provisional + 8 structural.
    program = (
        _WALK
        + "import { v3EdgesCard } from './view-topology.js';\n"
        + f"const model = {{ edges: {json.dumps(_edges(35, 27, ))}, reader_labels: null, discovery: null }};\n"
        + "const card = v3EdgesCard(model);\n"
        + "console.log(JSON.stringify({ text: card.textContent }));\n"
    )
    out = run_esm(program, shim=_SHIM)
    text = out["text"]
    assert (
        "Show 27 more edges (19 provisional, 8 other) — "
        "35 non-conflicted edges in the live graph"
    ) in text, text[:1200]
    assert "27 provisional" not in text, text[:1200]


def test_topology_hidden_edges_breakdown_singular_plural_stable() -> None:
    _require_node()
    # 9 actionable: 8 shown, 1 hidden provisional edge.
    program = (
        _WALK
        + "import { v3EdgesCard } from './view-topology.js';\n"
        + f"const model = {{ edges: {json.dumps(_edges(9, 9))}, reader_labels: null, discovery: null }};\n"
        + "const card = v3EdgesCard(model);\n"
        + "console.log(JSON.stringify({ text: card.textContent }));\n"
    )
    out = run_esm(program, shim=_SHIM)
    text = out["text"]
    assert (
        "Show 1 more edge (1 provisional, 0 other) — "
        "9 non-conflicted edges in the live graph"
    ) in text, text[:1200]
