"""dev.72 panel fixes (item 478, failing-first).

A placed load whose row is withheld as ``implausible_ct_mapping`` must not
also claim it is "not placed on the active topology yet — it has no circuit
mapping edge" (device page, devices card and matrix cell/row drills).  The
non-lighting-circuit caveat stays, but the reader label picker prefers a
circuit-scope (or legacy/unknown scope) non-lighting label and never promotes
a ``panel_feed`` or ``single_subject`` endpoint label (so a panel feed leg is
never named as the non-lighting load circuit); with no circuit-scope label
the generic sentence is used.  Unplaced implausible rows (dev.65) keep their
exact copy.

Everything executes the real shipped ES modules under node via
``tests.unit.panel_harness``.
"""

from __future__ import annotations

import pytest

from tests.unit.panel_harness import lit, node_path, run_esm
from tests.unit.test_panel_dev43_devices import _SHIM
from tests.unit.test_panel_dev65 import (
    BAR,
    BAR_LABEL,
    HINT,
    L2,
    NOTE,
    REASON_WITH_LABEL,
    SHOWER,
    SHOWER_NAME,
    STEP_WITH_LABEL,
    _live_shower_cell,
    _live_shower_row,
    _render_device_detail,
    _render_devices_detail,
    _shower_api,
)

STRIP = "dev_auto_upstairs_hallway_upstairs_hallway_strip_light"
STRIP_NAME = "Upstairs Hallway Strip Lights"
LIGHTS_CT2 = "refoss_main_panel_lights_ct2"
MAIN_L2 = "refoss_main_panel_l2"
GENERIC_NOTE = (
    "Mapped to a declared non-lighting circuit; this light cannot be on it, "
    "so no wattage is shown."
)
GENERIC_CAVEAT = (
    "Mapped to a declared non-lighting circuit; this light cannot be on it, "
    "so no wattage is shown."
)


def _require_node() -> None:
    if not node_path():
        pytest.skip("node is not installed; the panel does not need it at runtime")


def _placed_api(
    *,
    device_id: str = SHOWER,
    name: str = SHOWER_NAME,
    evidence_ids: list[str] | None = None,
    endpoints: list[dict] | None = None,
) -> dict:
    """A placed implausible row (dev.71 live shape, panel half).

    The row is placed on ``refoss_main_panel_lights_ct2`` (circuit scope,
    display_name "lights") while its evidence may cite the main-panel panel
    feed endpoint ``refoss_main_panel_l2`` (scope "panel_feed", display_name
    "l2") alongside a declared load circuit.
    """
    api = _shower_api()
    row = dict(_live_shower_row())
    row["subject_id"] = device_id
    row["display_name"] = name
    evidence = [{"kind": "observation", "id": eid} for eid in (
        evidence_ids if evidence_ids is not None else [BAR, MAIN_L2]
    )]
    evidence.append({"kind": "ha_event", "id": "hae-70c4d569dd34514f"})
    row["evidence_refs"] = evidence
    cell = dict(_live_shower_cell())
    cell["row_id"] = device_id
    cell["reader_id"] = MAIN_L2
    default_endpoints = [
        {"endpoint_id": BAR, "kind": "ct", "display_name": BAR_LABEL, "scope": "circuit"},
        {"endpoint_id": LIGHTS_CT2, "kind": "ct", "display_name": "lights", "scope": "circuit"},
        {"endpoint_id": MAIN_L2, "kind": "ct", "display_name": "l2", "scope": "panel_feed"},
    ]
    eps = endpoints if endpoints is not None else default_endpoints
    api = dict(api)
    api["/devices"] = [row]
    api["/endpoints"] = {"endpoints": eps}
    api["/matrix"] = {
        "rows": [{"kind": "device", "node_id": f"row::{device_id}", "row_id": device_id,
                  "label": name, "children": []}],
        "columns": [
            {"node_id": "col::bar", "level": "L4", "kind": "reader", "label": BAR_LABEL,
             "reader_id": BAR, "children": []},
            {"node_id": "col::main_l2", "level": "L4", "kind": "reader",
             "label": "Refoss main panel L2", "reader_id": MAIN_L2, "children": []},
        ],
        "cells": [cell],
        "versions": {"topology_version_id": "topo-1", "mapping_version_id": "map-1"},
        "stale_sources": [],
    }
    api["/topology/tree"] = {
        "stats": {"panels": 1, "circuits": 1, "devices": 1, "unplaced_devices": 0},
        "roots": [
            {"id": "panel:refoss_main_panel", "kind": "panel", "label": "Refoss main panel",
             "children": [
                 {"id": f"reader:{LIGHTS_CT2}", "kind": "circuit", "label": "lights",
                  "children": [
                      {"id": f"device:{device_id}@{LIGHTS_CT2}", "kind": "device", "label": name,
                       "device_id": device_id, "reader_id": LIGHTS_CT2, "children": []},
                  ]},
             ]},
        ],
    }
    # Keep the detail routes keyed to the device under test.
    for key in list(api):
        if key.startswith("/devices/") and key.endswith("/records"):
            api.pop(key)
        if key.startswith("/matrix/rows/"):
            api.pop(key)
    api[f"/devices/{device_id}/records"] = []
    api[f"/matrix/rows/{device_id}"] = {
        **cell, "row_id": device_id, "kind": "device", "label": name,
        "observed_readers": [MAIN_L2], "cells": [cell],
    }
    return api


def _drill_program(
    api: dict,
    device_id: str,
    *,
    with_endpoints: bool = True,
) -> str:
    endpoints_expr = lit(api["/endpoints"]["endpoints"]) if with_endpoints else "null"
    return (
        "import { placedDeviceIds } from './labels.js';\n"
        "import { neutraliseOffTreeCells } from './matrix-model.js';\n"
        "import { matrixDrillDrawer, matrixRowDrill } from './matrix-drill.js';\n"
        f"const payload = {lit(api['/matrix'])};\n"
        f"const devices = {lit(api['/devices'])};\n"
        f"const tree = {lit(api['/topology/tree'])};\n"
        f"const rowId = {lit(device_id)};\n"
        f"const endpoints = {endpoints_expr};\n"
        "const placed = placedDeviceIds(tree);\n"
        "const neutral = neutraliseOffTreeCells(payload, placed);\n"
        "const neutralCell = neutral.cells[0];\n"
        "const cellNode = matrixDrillDrawer('cell', { cell: neutralCell, payload: neutral, "
        "devices, snapshot: null, detail: null, endpoints });\n"
        "const rowNode = matrixRowDrill(neutral, rowId, null, devices, endpoints);\n"
        "const rowDrawer = matrixDrillDrawer('row', { payload: neutral, rowId, detail: null, "
        "devices, endpoints });\n"
        "console.log(JSON.stringify({ cell: cellNode.textContent, row: rowNode.textContent, "
        "rowDrawer: rowDrawer.textContent, offTree: Boolean(neutralCell.off_tree) }));\n"
    )


def _entries_program(api: dict, device_id: str) -> str:
    return (
        "import { deviceEntries, placedDeviceIds } from './labels.js';\n"
        f"const devices = {lit(api['/devices'])};\n"
        f"const matrix = {lit(api['/matrix'])};\n"
        f"const endpoints = {lit(api['/endpoints'])};\n"
        f"const tree = {lit(api['/topology/tree'])};\n"
        "const placed = placedDeviceIds(tree);\n"
        "const entries = deviceEntries(devices, matrix, endpoints, placed);\n"
        "const entry = entries.find((e) => String(e.id) === "
        + lit(device_id)
        + ");\n"
        "console.log(JSON.stringify({ entry: entry ? { id: entry.id, off: entry.off_tree, "
        "reason: entry.unavailable_reason, reader_label: entry.reader_label, "
        "reader_labels: entry.reader_labels } : null }));\n"
    )


# --------------------------------------------------------------------------- #
# 1. Placed implausible row: device page and card never claim "not placed"
# --------------------------------------------------------------------------- #


def test_placed_implausible_device_page_and_card_keep_placement_without_hint() -> None:
    _require_node()
    api = _placed_api()
    page = _render_device_detail(api, SHOWER)["visible"]
    assert "Placement: this load is in the active topology." in page, page
    assert NOTE in page and page.count(NOTE) == 1, page
    assert REASON_WITH_LABEL in page, page
    assert STEP_WITH_LABEL in page, page
    assert "Also not placed" not in page, page
    assert "not placed on the active topology yet" not in page, page
    assert "no circuit mapping edge" not in page, page
    assert BAR not in page, page
    assert "Mapped to l2" not in page, page

    card = _render_devices_detail(api)["cards"][SHOWER]["visible"]
    assert NOTE in card and card.count(NOTE) == 1, card
    assert REASON_WITH_LABEL in card, card
    assert STEP_WITH_LABEL in card, card
    assert "Also not placed" not in card, card
    assert "not placed on the active topology yet" not in card, card
    assert "no circuit mapping edge" not in card, card
    assert BAR not in card, card
    assert "Mapped to l2" not in card, card


def test_placed_strip_with_panel_feed_evidence_uses_generic_note_and_no_hint() -> None:
    _require_node()
    api = _placed_api(
        device_id=STRIP,
        name=STRIP_NAME,
        evidence_ids=[LIGHTS_CT2, MAIN_L2],
    )
    page = _render_device_detail(api, STRIP)["visible"]
    assert "Placement: this load is in the active topology." in page, page
    assert GENERIC_NOTE in page and page.count(GENERIC_NOTE) == 1, page
    assert "Mapped to l2" not in page, page
    assert "Mapped to lights" not in page, page
    assert MAIN_L2 not in page, page
    assert "Also not placed" not in page, page
    assert "not placed on the active topology yet" not in page, page

    card = _render_devices_detail(api)["cards"][STRIP]["visible"]
    assert GENERIC_NOTE in card and card.count(GENERIC_NOTE) == 1, card
    assert "Mapped to l2" not in card, card
    assert "Mapped to lights" not in card, card
    assert "Also not placed" not in card, card
    assert "not placed on the active topology yet" not in card, card


def test_unplaced_implausible_shower_keeps_dev65_copy_and_hint_once() -> None:
    _require_node()
    api = _shower_api()
    page = _render_device_detail(api, SHOWER)["visible"]
    assert NOTE in page and page.count(NOTE) == 1, page
    assert HINT in page and page.count(HINT) == 1, page
    assert "Placement: this load is in the active topology." not in page, page
    assert "This load is not placed on the active topology yet" not in page, page
    card = _render_devices_detail(api)["cards"][SHOWER]["visible"]
    assert NOTE in card and card.count(NOTE) == 1, card
    assert HINT in card and card.count(HINT) == 1, card


# --------------------------------------------------------------------------- #
# 2. Matrix cell/row drills for a placed implausible row
# --------------------------------------------------------------------------- #


def test_placed_implausible_matrix_cell_and_row_drills_keep_caveat_without_not_placed() -> None:
    _require_node()
    api = _placed_api()
    out = run_esm(_drill_program(api, SHOWER), shim=_SHIM)
    assert out["offTree"] is False, out
    for name in ("cell", "row", "rowDrawer"):
        text = out[name]
        assert "Not in the active topology" not in text, (name, text)
        assert "Also not placed" not in text, (name, text)
        assert "not placed on the active topology yet" not in text, (name, text)
        assert "Mapped to bar fridge 1 — a declared non-lighting circuit" in text, (name, text)
        assert BAR not in text, (name, text)
        assert "Mapped to l2" not in text, (name, text)


def test_placed_strip_matrix_drill_uses_generic_caveat_without_panel_feed_label() -> None:
    _require_node()
    api = _placed_api(
        device_id=STRIP,
        name=STRIP_NAME,
        evidence_ids=[LIGHTS_CT2, MAIN_L2],
    )
    out = run_esm(_drill_program(api, STRIP), shim=_SHIM)
    assert out["offTree"] is False, out
    for name in ("cell", "row", "rowDrawer"):
        text = out[name]
        assert "Not in the active topology" not in text, (name, text)
        assert "Also not placed" not in text, (name, text)
        assert GENERIC_CAVEAT in text, (name, text)
        assert "Mapped to l2" not in text, (name, text)
        assert "Mapped to lights" not in text, (name, text)
        assert f"Mapped to {MAIN_L2}" not in text, (name, text)


def test_unplaced_implausible_matrix_drill_keeps_dev65_wording() -> None:
    _require_node()
    api = _shower_api()
    out = run_esm(_drill_program(api, SHOWER, with_endpoints=False), shim=_SHIM)
    assert out["offTree"] is True, out
    for name in ("cell", "row", "rowDrawer"):
        text = out[name]
        assert "Not in the active topology — " in text, (name, text)
        assert "Mapped to bar fridge 1 — a declared non-lighting circuit" in text, (name, text)
        assert HINT in text, (name, text)
        assert BAR not in text, (name, text)


# --------------------------------------------------------------------------- #
# 3. Reader label picker never promotes a panel feed / single-subject endpoint
# --------------------------------------------------------------------------- #


def test_label_picker_prefers_circuit_scope_over_panel_feed() -> None:
    _require_node()
    api = _placed_api(evidence_ids=[MAIN_L2, BAR])
    entries = run_esm(_entries_program(api, SHOWER), shim=_SHIM)["entry"]
    assert entries.get("reader_label") == BAR_LABEL, entries
    assert entries.get("off") is not True, entries

    card = _render_devices_detail(api)["cards"][SHOWER]["visible"]
    assert NOTE in card and card.count(NOTE) == 1, card
    assert "Mapped to l2" not in card, card
    page = _render_device_detail(api, SHOWER)["visible"]
    assert NOTE in page and page.count(NOTE) == 1, page
    assert "Mapped to l2" not in page, page


def test_label_picker_panel_feed_only_falls_back_to_generic_sentence() -> None:
    _require_node()
    api = _placed_api(evidence_ids=[MAIN_L2])
    entries = run_esm(_entries_program(api, SHOWER), shim=_SHIM)["entry"]
    assert entries.get("reader_label") in (None, ""), entries

    card = _render_devices_detail(api)["cards"][SHOWER]["visible"]
    assert GENERIC_NOTE in card and card.count(GENERIC_NOTE) == 1, card
    assert "Mapped to l2" not in card, card
    assert MAIN_L2 not in card, card
    page = _render_device_detail(api, SHOWER)["visible"]
    assert GENERIC_NOTE in page and page.count(GENERIC_NOTE) == 1, page
    assert "Mapped to l2" not in page, page
    assert MAIN_L2 not in page, page


def test_label_picker_skips_single_subject_endpoint() -> None:
    _require_node()
    api = _placed_api(
        evidence_ids=[MAIN_L2],
        endpoints=[
            {"endpoint_id": BAR, "kind": "ct", "display_name": BAR_LABEL,
             "scope": "single_subject"},
            {"endpoint_id": LIGHTS_CT2, "kind": "ct", "display_name": "lights", "scope": "circuit"},
            {"endpoint_id": MAIN_L2, "kind": "ct", "display_name": "l2", "scope": "panel_feed"},
        ],
    )
    entries = run_esm(_entries_program(api, SHOWER), shim=_SHIM)["entry"]
    assert entries.get("reader_label") in (None, ""), entries
    page = _render_device_detail(api, SHOWER)["visible"]
    assert "Mapped to bar fridge 1" not in page, page
    assert "Mapped to l2" not in page, page
    assert GENERIC_NOTE in page, page


def test_unplaced_implausible_panel_feed_only_evidence_uses_generic_sentence() -> None:
    _require_node()
    api = _shower_api()
    row = dict(_live_shower_row())
    row["evidence_refs"] = [
        {"kind": "observation", "id": L2},
        {"kind": "ha_event", "id": "hae-70c4d569dd34514f"},
    ]
    api["/devices"] = [row]
    api["/endpoints"] = {"endpoints": [
        {"endpoint_id": BAR, "kind": "ct", "display_name": BAR_LABEL, "scope": "circuit"},
        {"endpoint_id": L2, "kind": "ct", "display_name": "l2", "scope": "panel_feed"},
    ]}
    card = _render_devices_detail(api)["cards"][SHOWER]["visible"]
    assert GENERIC_NOTE in card and card.count(GENERIC_NOTE) == 1, card
    assert "Mapped to l2" not in card, card
    assert HINT in card and card.count(HINT) == 1, card
    page = _render_device_detail(api, SHOWER)["visible"]
    assert GENERIC_NOTE in page and page.count(GENERIC_NOTE) == 1, page
    assert "Mapped to l2" not in page, page
    assert HINT in page and page.count(HINT) == 1, page
