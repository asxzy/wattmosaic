"""dev.65 panel fixes (failing-first).

F1: implausible CT mapping outranks off-tree masking:
- widget/page never say Not yet estimated / generic off-tree primary copy;
- the declared reader label (bar fridge 1) comes from the row's observation
  evidence even when the matrix cell is on another reader (refoss_sub_panel_l2);
- note shown exactly once; no raw reader id visible;
- mapping facts stay visible (no false "No mapping cells published.");
- matrix cell/row drills name the implausible caveat and also-not-placed hint.

F2: stairs card/page scene parity: a placed shared row whose newest stored
record is a confirmed scene step reads as a scene on the card as well.

F3b: confirmed-only numericRec + model id consistency:
- an unresolved numeric record never wins the confirmed story;
- the confirmed record matching the displayed point wins;
- model version from the record estimate / row, model lines agree;
- unknown-model phrase shown once;
- no false confirmed timestamp when no confirmed matching record exists.

Solver split: differing decimals are printed until distinct.
"""

from __future__ import annotations

import pytest

from tests.unit.panel_harness import lit, node_path, run_esm
from tests.unit.test_panel_dev43_devices import (
    _FETCH,
    _SHIM,
    _WALK,
    _cell,
    _detail_api,
    _row,
    _tree,
)
from tests.unit.test_panel_dev46_fixes import (
    LIGHTS_READER,
    VANITY,
    _models_payload,
    _numeric_record,
    _numeric_row,
)

SHOWER = "dev_auto_master_ensuite_bathroom_master_ensuite_bathroom_shower_lights"
SHOWER_NAME = "Master Ensuite Bathroom Shower Pot Lights"
BAR = "refoss_sub_panel_bar_fridge_1"
L2 = "refoss_sub_panel_l2"
BAR_LABEL = "bar fridge 1"
STAIRS = "dev_auto_stairs_stairs_lower_pot_lights"
PLAIN_SHARED = "dev_auto_basement_bathroom_basement_bathroom_toilet_pot_lights"
THEATER = "dev_auto_media_room_basement_theater_pot_lights"

REASON_WITH_LABEL = (
    "unknown — this load is a light, but it is mapped to a circuit declared as a "
    "non-lighting circuit (bar fridge 1); the reading is withheld as implausible"
)
STEP_WITH_LABEL = (
    "What to do: the circuit mapping is implausible — this light cannot be on a "
    "circuit declared as bar fridge 1; open Topology to check or change the mapping."
)
NOTE = (
    "Mapped to bar fridge 1 — a declared non-lighting circuit; this light cannot "
    "be on it, so no wattage is shown."
)
HINT = "Also not placed on the active topology yet — it has no circuit mapping edge."


def _require_node() -> None:
    if not node_path():
        pytest.skip("node is not installed; the panel does not need it at runtime")


_RENDER_DEVICES = (
    _FETCH
    + _WALK
    + "import { state } from './core.js';\n"
    + "import { renderDevices } from './view-devices.js';\n"
    + "Object.assign(__api, API);\n"
    + "state.matrix.showRawIds = false; state.devicesFilter = ''; state.devicesSort = 'name';\n"
    + "const root = document.createElement('div'); document.body.append(root);\n"
    + "await renderDevices(root, new AbortController().signal);\n"
    + "const cards = walk(root).filter((n) => hasClass(n, 'device-card'));\n"
    + "const byId = {};\n"
    + "for (const c of cards) {\n"
    + "  const href = String((c.attrs && c.attrs.href) || '');\n"
    + "  byId[decodeURIComponent(href.split('#/device/')[1] || '')] = {\n"
    + "    text: c.textContent, visible: visibleText(c), cls: String(c.className || ''),\n"
    + "  };\n"
    + "}\n"
    + "console.log(JSON.stringify({ cards: byId, requests: __requests.slice() }));\n"
)


def _render_devices_detail(api: dict) -> dict:
    return run_esm(_RENDER_DEVICES.replace("API", lit(api)), shim=_SHIM)


def _render_device_detail(api: dict, device_id: str) -> dict:
    program = (
        _FETCH
        + _WALK
        + "import { state } from './core.js';\n"
        + "import { renderDevice } from './view-devices.js';\n"
        + f"Object.assign(__api, {lit(api)});\n"
        + "state.matrix.showRawIds = false;\n"
        + f"state.deviceId = {lit(device_id)};\n"
        + "const root = document.createElement('div'); document.body.append(root);\n"
        + "await renderDevice(root, new AbortController().signal);\n"
        + "console.log(JSON.stringify({ visible: visibleText(root), text: root.textContent, requests: __requests.slice() }));\n"
    )
    return run_esm(program, shim=_SHIM)


# --------------------------------------------------------------------------- #
# Fixtures
# --------------------------------------------------------------------------- #


def _live_shower_row() -> dict:
    return {
        "subject_kind": "device",
        "subject_id": SHOWER,
        "display_name": SHOWER_NAME,
        "point_w": None,
        "bounds": {"lower_w": 0.0, "upper_w": None, "basis": "non_negativity"},
        "status": "unknown",
        "identifiability": "insufficient_evidence",
        "method": "none",
        "confidence": {},
        "source_reader_ids": [],
        "evidence_refs": [
            {"kind": "observation", "id": BAR},
            {"kind": "ha_event", "id": "hae-70c4d569dd34514f"},
        ],
        "versions": {
            "topology_version_id": "topo-1",
            "mapping_version_id": "map-1",
            "model_set_id": "mset-1",
        },
        "updated_at": "2026-12-29T17:53:11Z",
        "provisional": False,
        "unavailable_reason": "implausible_ct_mapping",
        "model_version_id": None,
    }


def _live_shower_cell() -> dict:
    return {
        "row_kind": "device",
        "row_id": SHOWER,
        "reader_id": L2,
        "mapping": {"observability": "unknown", "mapping_status": "unknown"},
        "power": {
            "measurement_status": "unknown",
            "estimated_power_w": None,
            "bounds": None,
        },
        "identifiability": "insufficient_evidence",
        "group_id": None,
        "confidence": {},
        "visual": "unknown",
        "timestamps": {"updated_at": "2026-12-29T17:53:11Z"},
    }


def _shower_records() -> list[dict]:
    def rec(rid: str, created: str, status: str) -> dict:
        return {
            "record_id": rid,
            "created_at": created,
            "status": status,
            "record_status": status,
            "result_status": status,
            "point_w": None,
            "estimate_status": "unknown",
            "identifiability": "insufficient_evidence",
            "unavailable_reason": "shared_ct_mapping_unconfirmed",
            "provisional": status == "provisional",
            "is_scene_estimate": False,
            "estimate": {
                "subject_kind": "device",
                "subject_id": SHOWER,
                "point_w": None,
                "status": "unknown",
                "unavailable_reason": "shared_ct_mapping_unconfirmed",
            },
        }
    return [
        rec("rec-50e198433c04", "2026-12-29T17:40:00Z", "confirmed"),
        rec("rec-9173ddb183fe", "2026-12-29T17:42:00Z", "provisional"),
        rec("rec-b7c4f89297fc", "2026-12-29T17:44:00Z", "provisional"),
    ]


def _shower_api() -> dict:
    cell = _live_shower_cell()
    return {
        "/devices": [_live_shower_row()],
        "/matrix": {
            "rows": [{"kind": "device", "node_id": "row::shower", "row_id": SHOWER,
                      "label": SHOWER_NAME, "children": []}],
            "columns": [
                {"node_id": "col::l2", "level": "L4", "kind": "reader", "label": "Refoss sub panel L2",
                 "reader_id": L2, "children": []},
                {"node_id": "col::bar", "level": "L4", "kind": "reader", "label": BAR_LABEL,
                 "reader_id": BAR, "children": []},
            ],
            "cells": [cell],
            "versions": {"topology_version_id": "topo-1", "mapping_version_id": "map-1"},
            "stale_sources": [],
        },
        "/endpoints": {
            "endpoints": [
                {"endpoint_id": BAR, "kind": "ct", "display_name": BAR_LABEL},
                {"endpoint_id": L2, "kind": "ct", "display_name": "l2"},
            ],
        },
        "/diagnostics": {"models": {"available": True, "devices": {}, "subjects": []}},
        "/status": {},
        "/health": {},
        "/snapshot": {},
        # The tree places the row under unplaced only (not on a circuit).
        "/topology/tree": {
            "stats": {"panels": 1, "circuits": 1, "devices": 1, "unplaced_devices": 1},
            "roots": [
                {"id": "reader:refoss_main_panel_l1", "kind": "circuit", "label": "l1", "children": [
                    {"id": "device:other@refoss_main_panel_l1", "kind": "device", "label": "Other Load",
                     "device_id": "dev_auto_other_placed_load", "reader_id": "refoss_main_panel_l1",
                     "children": []},
                ]},
                {"id": "group:Unplaced devices:1", "kind": "group", "label": "Unplaced devices", "children": [
                    {"id": f"device:{SHOWER}@unplaced", "kind": "device", "label": SHOWER_NAME,
                     "device_id": SHOWER, "reader_id": "unplaced", "children": [],
                     "unavailable_reason": "unplaced_no_mapping_edge"},
                ]},
            ],
        },
        f"/devices/{SHOWER}/records": _shower_records(),
        f"/matrix/rows/{SHOWER}": {**cell, "row_id": SHOWER, "kind": "device", "label": SHOWER_NAME,
                                   "observed_readers": [L2], "cells": [cell]},
    }


def _stairs_row(*, scene: bool = False) -> dict:
    row = _row(STAIRS, "Stairs Lower Pot Lights", None if scene else "shared_ct_mapping_unconfirmed")
    row.update({
        "point_w": None,
        "status": "unknown",
        "identifiability": "insufficient_evidence",
        "source_reader_ids": [],
        "evidence_refs": [],
        "model_version_id": None,
    })
    if scene:
        row["is_scene_estimate"] = True
    return row


def _scene_record(rid: str, created: str, status: str, *, scene: bool = True) -> dict:
    return {
        "record_id": rid,
        "created_at": created,
        "status": status,
        "record_status": status,
        "result_status": status,
        "point_w": None,
        "estimate_status": "unknown",
        "identifiability": "insufficient_evidence",
        "unavailable_reason": "shared_ct_mapping_unconfirmed",
        "provisional": status == "provisional",
        "is_scene_estimate": scene,
        "estimate": {
            "subject_kind": "device",
            "subject_id": STAIRS,
            "point_w": None,
            "status": "unknown",
            "unavailable_reason": "shared_ct_mapping_unconfirmed",
            "is_scene_estimate": scene,
        },
    }


def _stairs_api(*, scene: bool = True, plain: bool = False) -> dict:
    records = [
        _scene_record("rec-9f692b1c84e7", "2026-12-29T12:53:06Z", "provisional", scene=scene and not plain),
        _scene_record("rec-32ec5454977e", "2026-12-29T12:55:07Z", "confirmed", scene=scene and not plain),
    ]
    row = _stairs_row(scene=scene and not plain)
    cell = _cell(STAIRS, LIGHTS_READER, "provisional")
    api = _detail_api(STAIRS, "Stairs Lower Pot Lights", LIGHTS_READER, "provisional", records, row=row)
    api["/matrix"]["cells"] = [cell]
    api["/matrix/rows"] = [{"kind": "device", "row_id": STAIRS, "label": "Stairs Lower Pot Lights", "children": []}]
    api["/matrix/columns"] = [{"kind": "reader", "reader_id": LIGHTS_READER, "label": "Lights", "children": []}]
    api["/topology/tree"] = _tree([(STAIRS, "Stairs Lower Pot Lights", LIGHTS_READER)])
    api[f"/devices/{STAIRS}/records"] = records
    api[f"/matrix/rows/{STAIRS}"] = {**cell, "row_id": STAIRS, "kind": "device",
                                     "label": "Stairs Lower Pot Lights",
                                     "observed_readers": [LIGHTS_READER], "cells": [cell]}
    return api


def _live_vanity_api(*, include_matching: bool = True, include_unresolved: bool = True) -> dict:
    point = 80.93205311687169
    row = _numeric_row(
        VANITY, "Master Ensuite Bathroom Vanity Lights", point,
        model_version_id=f"mdl-{VANITY}-7",
    )
    row["updated_at"] = "2027-01-01T05:17:20.731410Z"
    records = [
        _numeric_record(
            VANITY, point,
            created_at="2027-01-01T05:17:20.731410+00:00",
            model_version_id=None,
            record_id="rec-91ab1b3d89be",
        ),
    ]
    # Live shape: the model id lives on the record estimate, not flat.
    records[0]["model_version_id"] = None
    records[0]["estimate"]["model_version_id"] = f"mdl-{VANITY}-7"
    if include_unresolved:
        unresolved = _numeric_record(
            VANITY, 2.879,
            created_at="2027-01-01T05:23:32.977534+00:00",
            model_version_id=None,
            record_id="rec-bca4f64a60c9",
        )
        unresolved["status"] = "unresolved"
        unresolved["record_status"] = "unresolved"
        unresolved["result_status"] = "unresolved"
        records.append(unresolved)
    negative = _numeric_record(
        VANITY, 0.0,
        created_at="2027-01-01T05:33:59.895527+00:00",
        model_version_id=None,
        record_id="rec-a77f161091f3",
    )
    negative["point_w"] = None
    negative["unavailable_reason"] = "negative_estimate"
    negative["estimate"].update({"point_w": None, "unavailable_reason": "negative_estimate", "status": "unknown"})
    records.append(negative)
    if not include_matching:
        records = [r for r in records if r["record_id"] != "rec-91ab1b3d89be"]
    models = _models_payload(VANITY, 10)
    api = _detail_api(VANITY, "Master Ensuite Bathroom Vanity Lights", LIGHTS_READER,
                      "confirmed", records, row=row, models=models)
    cell = _cell(VANITY, LIGHTS_READER, "confirmed")
    cell["mapping"] = {"observability": "direct", "mapping_status": "confirmed"}
    cell["power"] = {"measurement_status": "estimated", "estimated_power_w": point,
                     "bounds": {"lower_w": point, "upper_w": point, "basis": "posterior"}}
    cell["identifiability"] = "identifiable"
    api["/matrix"]["cells"] = [cell]
    api["/matrix"]["columns"] = [{"kind": "reader", "reader_id": LIGHTS_READER, "label": "Lights", "children": []}]
    api["/diagnostics"]["models"]["devices"][VANITY] = {"version": 10, "sample_count": 6}
    return api


# --------------------------------------------------------------------------- #
# F1: implausible outranks off-tree
# --------------------------------------------------------------------------- #


def test_devices_card_implausible_unplaced_uses_power_dash_note_once_and_hint() -> None:
    _require_node()
    card = _render_devices_detail(_shower_api())["cards"][SHOWER]
    visible = card["visible"]
    assert NOTE in visible and visible.count(NOTE) == 1, visible
    assert REASON_WITH_LABEL in visible, visible
    assert STEP_WITH_LABEL in visible, visible
    assert HINT in visible and visible.count(HINT) == 1, visible
    assert "Not yet estimated" not in visible, visible
    assert "Not placed on the active topology yet —" not in visible, visible
    assert "place this load on a circuit in Topology" not in visible, visible
    assert "Power" in visible and "—" in visible, visible
    assert BAR not in visible, visible
    assert "refoss_sub_panel" not in visible, visible
    assert "Power Power" not in " ".join(visible.split()), visible


def test_device_page_implausible_unplaced_hero_note_hint_and_mapping_facts() -> None:
    _require_node()
    out = _render_device_detail(_shower_api(), SHOWER)
    visible = out["visible"]
    assert NOTE in visible and visible.count(NOTE) == 1, visible
    assert REASON_WITH_LABEL in visible, visible
    assert STEP_WITH_LABEL in visible, visible
    assert HINT in visible and visible.count(HINT) == 1, visible
    assert NOTE not in visible.split("Observed by readers")[0] or visible.count(NOTE) == 1
    assert "Estimated power" not in visible, visible
    assert "Confirmed numeric estimate" not in visible, visible
    assert "read from" not in visible, visible
    assert "Shared CT mapping unconfirmed" not in visible, visible
    assert "This load is not placed on the active topology yet" not in visible, visible
    assert "What to do: place this load on a circuit in Topology" not in visible, visible
    assert "No mapping cells published." not in visible, visible
    assert "No matrix cell observes this device yet." not in visible, visible
    assert BAR_LABEL in visible, visible
    assert "refoss_sub_panel" not in visible, visible
    # Hero shows Power —, not a watt.
    assert "Estimated power" not in out["text"], out["text"][:500]


def test_device_entries_keep_implausible_reason_evidence_and_label() -> None:
    _require_node()
    api = _shower_api()
    program = (
        "import { deviceEntries, placedDeviceIds } from './labels.js';\n"
        f"const devices = {lit(api['/devices'])};\n"
        f"const matrix = {lit(api['/matrix'])};\n"
        f"const endpoints = {lit(api['/endpoints'])};\n"
        f"const placed = placedDeviceIds({lit(api['/topology/tree'])});\n"
        "const entries = deviceEntries(devices, matrix, endpoints, placed);\n"
        "console.log(JSON.stringify({ entries: entries.map((e) => ({ id: e.id, off: e.off_tree, reason: e.unavailable_reason, "
        "evidence: e.evidence_refs, reader_label: e.reader_label, reader_labels: e.reader_labels })) }));\n"
    )
    out = run_esm(program, shim=_SHIM)
    entry = next(e for e in out["entries"] if e["id"] == SHOWER)
    assert entry["off"] is True, entry
    assert entry["reason"] == "implausible_ct_mapping", entry
    assert entry["evidence"], entry
    assert entry["reader_label"] == BAR_LABEL or BAR_LABEL in (entry["reader_labels"] or []), entry
    dumped = str(entry)
    assert "refoss_sub_panel" not in dumped.replace(BAR, ""), entry


def test_matrix_cell_and_row_drills_implausible_caveat() -> None:
    _require_node()
    api = _shower_api()
    cell = _live_shower_cell()
    matrix = api["/matrix"]
    devices = api["/devices"]
    # Dev.65: the Matrix view neutralises off-tree cells; the drill receives the
    # neutralised cell and the row's device facts so the implausible caveat wins.
    placed_ids = [c["row_id"] for c in matrix["cells"]
                  if c["row_id"] != SHOWER]
    placed = {"size": 1}
    program = (
        "import { placedDeviceIds } from './labels.js';\n"
        "import { neutraliseOffTreeCells } from './matrix-model.js';\n"
        "import { matrixDrillDrawer, matrixRowDrill } from './matrix-drill.js';\n"
        f"const cell = {lit(cell)};\n"
        f"const payload = {lit(matrix)};\n"
        f"const devices = {lit(devices)};\n"
        f"const tree = {lit(api['/topology/tree'])};\n"
        f"const rowId = {lit(SHOWER)};\n"
        "const placed = placedDeviceIds(tree);\n"
        "const neutral = neutraliseOffTreeCells(payload, placed);\n"
        "const neutralCell = neutral.cells[0];\n"
        "const cellNode = matrixDrillDrawer('cell', { cell: neutralCell, payload: neutral, devices, snapshot: null, detail: null });\n"
        "const rowNode = matrixRowDrill(neutral, rowId, null, devices);\n"
        "console.log(JSON.stringify({ cell: cellNode.textContent, row: rowNode.textContent }));\n"
    )
    _ = placed_ids, placed
    out = run_esm(program, shim=_SHIM)
    for name in ("cell", "row"):
        text = out[name]
        assert "Not in the active topology" in text, (name, text[:800])
        assert NOTE in text or "Mapped to bar fridge 1" in text, (name, text[:800])
        assert HINT in text, (name, text[:800])
        assert BAR not in text, (name, text[:800])


# --------------------------------------------------------------------------- #
# F2: stairs card/page scene parity
# --------------------------------------------------------------------------- #


def test_devices_card_scene_from_newest_record_and_requests() -> None:
    _require_node()
    api = _stairs_api()
    api["/devices"] = [_stairs_row(scene=False), _row(PLAIN_SHARED, "Basement Toilet Pot Lights",
                                                      "shared_ct_mapping_unconfirmed")]
    api["/matrix"]["rows"].append({"kind": "device", "row_id": PLAIN_SHARED,
                                   "label": "Basement Toilet Pot Lights", "children": []})
    # Both shared rows are placed on the active topology: the scene difference
    # comes from the newest stored record, not from off-tree masking.
    api["/topology/tree"] = _tree([
        (STAIRS, "Stairs Lower Pot Lights", LIGHTS_READER),
        (PLAIN_SHARED, "Basement Toilet Pot Lights", LIGHTS_READER),
    ])
    api[f"/devices/{PLAIN_SHARED}/records"] = [
        _scene_record("rec-plain", "2026-12-29T12:55:07Z", "confirmed", scene=False)
    ]
    out = _render_devices_detail(api)
    stairs_card = out["cards"][STAIRS]["visible"]
    assert "several loads changed together in one scene" in stairs_card, stairs_card
    assert "no action needed — several loads changed at once in one scene" in stairs_card, stairs_card
    assert "shares a circuit with other loads and its mapping is not confirmed yet" not in stairs_card, stairs_card
    plain_card = out["cards"][PLAIN_SHARED]["visible"]
    assert "shares a circuit with other loads and its mapping is not confirmed yet" in plain_card, plain_card
    assert "one scene" not in plain_card, plain_card
    assert f"/devices/{STAIRS}/records" in out["requests"], out["requests"]
    assert f"/devices/{PLAIN_SHARED}/records" in out["requests"], out["requests"]


def test_device_page_stairs_scene_parity() -> None:
    _require_node()
    visible = _render_device_detail(_stairs_api(), STAIRS)["visible"]
    assert "Several lights or devices changed together in one scene" in visible, visible[:2500]
    assert "Shared CT mapping unconfirmed" not in visible, visible[:2500]
    assert "no action needed — several loads changed at once in one scene" in visible, visible[:2500]


# --------------------------------------------------------------------------- #
# F3b: confirmed-only numericRec + model id consistency
# --------------------------------------------------------------------------- #


def test_vanity_confirmed_record_wins_over_newer_unresolved_and_model_ids_agree() -> None:
    _require_node()
    visible = _render_device_detail(_live_vanity_api(), VANITY)["visible"]
    assert "Estimated power 80.9 W" in visible, visible[:1200]
    assert "Confirmed numeric estimate — from the confirmed stored record at 2027-01-01 05:17:20 UTC" in visible, visible[:1600]
    assert "Confirmed numeric estimate from the stored record at 2027-01-01 05:17:20 UTC" in visible, visible[:2600]
    assert "2.879" not in visible and "2.88" not in visible, visible[:2600]
    assert "rec-bca" not in visible, visible[:2600]
    assert "Estimate from model v7 (active model v10)" in visible, visible[-2500:]
    assert "The current estimate came from model v7; the active learned model is v10" in visible, visible[-2500:]
    assert "This estimate came from model v7; the active learned model is v10." in visible, visible[-2500:]
    assert "No model version recorded for this estimate" not in visible, visible[-2500:]
    assert "did not record a model version" not in visible, visible[-2500:]


def test_vanity_without_matching_confirmed_record_is_honest_about_stored_estimate() -> None:
    _require_node()
    visible = _render_device_detail(_live_vanity_api(include_matching=False), VANITY)["visible"]
    assert "Estimated power 80.9 W" in visible, visible[:1200]
    assert "Confirmed numeric estimate" not in visible, visible[:2600]
    assert "confirmed stored record" not in visible, visible[:2600]
    assert "Stored numeric estimate" in visible, visible[:2600]
    assert "2027-01-01 05:23:32 UTC" not in visible, visible[:2600]


def test_device_page_unknown_model_phrase_shown_once() -> None:
    _require_node()
    old_triple = {"topology_version_id": "topo-1268", "mapping_version_id": "map-267",
                  "model_set_id": "mset-114e6a351a81"}
    row = _numeric_row(THEATER, "Basement Theater Pot Lights", 9.9,
                       model_version_id=None, versions=old_triple)
    rec = _numeric_record(THEATER, 9.9, created_at="2026-12-27T11:51:11+00:00",
                          versions=old_triple, record_id="rec-theater")
    api = _detail_api(THEATER, "Basement Theater Pot Lights", LIGHTS_READER,
                      "confirmed", [rec], row=row, models=_models_payload(THEATER, 7))
    cell = _cell(THEATER, LIGHTS_READER, "confirmed")
    cell["power"] = {"measurement_status": "estimated", "estimated_power_w": 9.9,
                     "bounds": {"lower_w": 8.0, "upper_w": 12.0, "basis": "posterior"}}
    cell["identifiability"] = "identifiable"
    api["/matrix"]["cells"] = [cell]
    api["/matrix"]["columns"] = [{"kind": "reader", "reader_id": LIGHTS_READER, "label": "Lights", "children": []}]
    api["/diagnostics"]["models"]["devices"][THEATER] = {"version": 7, "sample_count": 5}
    visible = _render_device_detail(api, THEATER)["visible"]
    assert visible.count("No model version recorded for this estimate") == 1, visible[-2500:]
    assert "The current estimate has no model version recorded; the active learned model is v7" in visible, visible[-2500:]
    assert "This stored estimate did not record a model version; the active learned model is v7" in visible, visible[-2500:]


# --------------------------------------------------------------------------- #
# Solver split precision
# --------------------------------------------------------------------------- #


def test_solver_split_watts_printed_until_distinct() -> None:
    _require_node()
    detail = {
        "group_id": "grp-split",
        "group_revision": 9,
        "status": "confirmed",
        "confirmation_state": "confirmed",
        "latest_group": {
            "group_id": "grp-split", "opened_at": "2026-12-30T13:00:00Z",
            "closed_at": "2026-12-30T13:00:05Z", "grouping_reasons": [], "status": "confirmed",
        },
        "records": [{
            "record_id": "rec-split", "interpretation_revision": 9, "reason": "window_closed",
            "created_at": "2026-12-30T13:00:05Z",
            "result": {
                "status": "confirmed", "computed_at": "2026-12-30T13:00:05Z",
                "event_group_revision": 9,
                "device_estimates": [], "group_estimates": [],
                "unknown_estimates": [{
                    "scope_reader_id": "refoss_sub_panel_l1", "delta_w": 1630.2,
                    "own_reader_delta_w": 1629.6, "basis": "solver_split",
                    "point_w": None, "sigma_w": 2.0, "profile_id": "unknown_scope",
                }],
                "candidates": [{"candidate_id": "cand::unknown::l1", "subject_kind": "unknown_scope",
                                "subject_id": "refoss_sub_panel_l1"}],
                "matches": {}, "residual_w_by_reader": {},
            },
        }],
        "event_evidence": [],
    }
    api = {
        "/events": [{
            "group_id": "grp-split", "revision": 9, "status": "confirmed",
            "opened_at": "2026-12-30T13:00:00Z", "closed_at": "2026-12-30T13:00:05Z",
            "grouping_reasons": [], "confirmation_state": "confirmed",
        }],
        "/events/grp-split": detail,
        "/runtime-metrics": {}, "/samples": {"samples": [], "count": 0},
        "/health": {"engine_version": "0.3.0-dev.65", "contract_version": "4.5.0"},
    }
    program = (
        _FETCH + _WALK
        + "import { state } from './core.js';\n"
        + "import { renderDebug } from './view-debug.js';\n"
        + f"Object.assign(__api, {lit(api)});\n"
        + "state.matrix.showRawIds = false;\n"
        + "location.hash = '#/debug?group=grp-split';\n"
        + "const root = document.createElement('div'); document.body.append(root);\n"
        + "await renderDebug(root, new AbortController().signal);\n"
        + "const nodes = walk(root).filter((n) => hasClass(n, 'debug-unknown-basis'));\n"
        + "console.log(JSON.stringify({ visible: visibleText(root), basis: nodes.map((n) => ({ text: n.textContent, title: (n.attrs && n.attrs.title) || '' })) }));\n"
    )
    out = run_esm(program, shim=_SHIM)
    assert out["basis"], out["visible"][:1500]
    basis = out["basis"][0]
    assert "Reader measured step 1,629.6 W; solver unknown delta 1,630.2 W" in basis["text"], basis
    assert "Reader measured step 1,629.6 W; solver unknown delta 1,630.2 W" in basis["title"], basis
