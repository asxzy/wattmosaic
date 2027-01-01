"""dev.66 panel fixes (failing-first).

Regressions from the dev.65 functional review (REPORT.md findings 2-5):

P1: row-drill off-tree caveat regression.  Placed rows were caveated "Not in
    the active topology" because matrix-drill.js forced ``off_tree: true`` on
    every row line, and the Matrix view re-rendered the row drawer without the
    device list.  Placed rows show no caveat; unplaced rows keep the generic
    caveat; the shower row names the implausible CT mapping and bar fridge 1
    (never a raw reader id).

P2: strip card/page false implausible-CT note.  The note only shows when the
    engine withheld the reading with ``implausible_ct_mapping``, never merely
    because a light sits on a reader label that does not say "light".

P3: card/page scene parity for theater and vanity.  A placed ``negative_estimate``
    row whose newest stored record is a scene step reads as a scene on the
    card too; a plain non-scene negative keeps the dev.38 wording.

P4: shower hero no longer doubles ``declared as a declared non-lighting
    circuit``; a labelled circuit reads ``declared as bar fridge 1``.

P5: vanity no-estimate page no longer prints ``Estimate from model v7 (active
    model v10)`` on a row with no numeric estimate; numeric rows keep the
    model line.

Everything executes the real shipped ES modules under node.
"""

from __future__ import annotations

import pytest

from tests.unit.panel_harness import lit, node_path, run_esm
from tests.unit.test_panel_dev43_devices import (
    _SHIM as _DEVICES_SHIM,
    _tree,
)
from tests.unit.test_panel_dev43_matrix import (
    _SHIM,
    _base_api,
    _view_program,
)
from tests.unit.test_panel_dev46_fixes import (
    LIGHTS_READER,
    VANITY,
    _models_payload,
    _numeric_record,
    _numeric_row,
)
from tests.unit.test_panel_dev65 import (
    BAR,
    BAR_LABEL,
    HINT,
    L2,
    NOTE,
    PLAIN_SHARED,
    REASON_WITH_LABEL,
    SHOWER,
    SHOWER_NAME,
    STEP_WITH_LABEL,
    THEATER,
    _live_shower_cell,
    _live_shower_row,
    _live_vanity_api,
    _render_device_detail,
    _render_devices_detail,
    _scene_record,
    _shower_api,
)

STRIP = "dev_auto_upstairs_hallway_upstairs_hallway_strip_light"
STRIP_NAME = "Upstairs Hallway Strip Lights"
THEATER_NAME = "Basement Theater Pot Lights"
VANITY_NAME = "Master Ensuite Bathroom Vanity Lights"
L2_LABEL = "Refoss main panel L2"
SCENE_HERO = "unknown (several loads changed together in one scene — the step stays shared)"
SCENE_STEP = (
    "What to do: no action needed — several loads changed at once in one scene, "
    "so the step stays shared until they switch separately."
)
NEGATIVE_HERO = "unknown (the stored reading was a negative power, not a real load level)"
NEGATIVE_STEP = "a saved negative reading is not a real power level"
GENERIC_OFFTREE = (
    "Not in the active topology — this load is not placed on the active topology, "
    "so stored confirmation and measurement are not shown here."
)


def _require_node() -> None:
    if not node_path():
        pytest.skip("node is not installed; the panel does not need it at runtime")


# --------------------------------------------------------------------------- #
# Fixtures
# --------------------------------------------------------------------------- #


def _placed_row(device_id: str, name: str, reason: str | None = None, *,
                point_w: float | None = None, model_version_id: str | None = None) -> dict:
    return {
        "subject_kind": "device",
        "subject_id": device_id,
        "display_name": name,
        "point_w": point_w,
        "bounds": {"lower_w": 0.0, "upper_w": None, "basis": "non_negativity"},
        "status": "unknown" if point_w is None else "estimated",
        "identifiability": "insufficient_evidence" if point_w is None else "identifiable",
        "method": "none",
        "confidence": {},
        "source_reader_ids": [] if point_w is None else [LIGHTS_READER],
        "evidence_refs": [],
        "versions": {
            "topology_version_id": "topo-1",
            "mapping_version_id": "map-1",
            "model_set_id": "mset-1",
        },
        "updated_at": "2027-01-01T05:17:20Z",
        "provisional": False,
        "unavailable_reason": reason,
        "model_version_id": model_version_id,
    }


def _unplaced_tree(*device_ids: str, placed_id: str | None = None, placed_reader: str = LIGHTS_READER) -> dict:
    roots = []
    if placed_id:
        roots.append({
            "id": f"reader:{placed_reader}", "kind": "circuit", "label": "Lights", "children": [
                {"id": f"device:{placed_id}@{placed_reader}", "kind": "device", "label": placed_id,
                 "device_id": placed_id, "reader_id": placed_reader, "children": []},
            ],
        })
    unplaced = [
        {"id": f"device:{did}@unplaced", "kind": "device", "label": did, "device_id": did,
         "reader_id": "unplaced", "children": [], "unavailable_reason": "unplaced_no_mapping_edge"}
        for did in device_ids
    ]
    if unplaced:
        roots.append({"id": f"group:Unplaced devices:{len(unplaced)}", "kind": "group",
                      "label": "Unplaced devices", "children": unplaced})
    return {"stats": {"panels": 1, "circuits": 1, "devices": len(device_ids) + (1 if placed_id else 0),
                      "unplaced_devices": len(device_ids)}, "roots": roots}


def _tree_entry(reader_id: str, label: str) -> dict:
    return {"id": f"reader:{reader_id}", "kind": "circuit", "label": label, "children": []}


def _matrix_with_reader(tree: dict, *, reader_id: str = LIGHTS_READER,
                        reader_label: str = "Lights") -> dict:
    """Rewrite a matrix fixture's column/endpoint label to a declared reader."""
    api = _base_api()
    api["/topology/tree"] = tree
    api["/endpoints"] = {"endpoints": [
        {"endpoint_id": reader_id, "kind": "ct", "display_name": reader_label},
    ]}
    # Ensure the matrix has at least one column labelled with the reader.
    columns = api["/matrix"].get("columns")
    if isinstance(columns, list):
        for col in columns:
            if isinstance(col, dict) and col.get("reader_id") == reader_id:
                col["label"] = reader_label
    return api


# --------------------------------------------------------------------------- #
# P1: row-drill off-tree caveat
# --------------------------------------------------------------------------- #


def test_row_drill_placed_row_has_no_off_tree_caveat() -> None:
    _require_node()
    api = _base_api()
    api["/devices"] = [_placed_row("pd_tv", "Television")]
    api["/topology/tree"] = _tree([("pd_tv", "Television", "ct_main")])
    program = (
        "import { matrixRowDrill } from './matrix-drill.js';\n"
        "import { neutraliseOffTreeCells } from './matrix-model.js';\n"
        "import { placedDeviceIds } from './labels.js';\n"
        f"const payload = {lit(api['/matrix'])};\n"
        f"const devices = {lit(api['/devices'])};\n"
        f"const tree = {lit(api['/topology/tree'])};\n"
        "const neutral = neutraliseOffTreeCells(payload, placedDeviceIds(tree));\n"
        "const node = matrixRowDrill(neutral, 'pd_tv', null, devices);\n"
        "console.log(JSON.stringify({ text: node.textContent }));\n"
    )
    out = run_esm(program, shim=_SHIM)
    assert "Not in the active topology" not in out["text"], out["text"]
    assert out["text"].strip(), out


def test_row_drill_unplaced_row_keeps_generic_off_tree_caveat() -> None:
    _require_node()
    api = _base_api()
    # dev15 shape: a neutralised cell on a row that is not placed in the tree.
    api["/matrix"]["cells"][0]["off_tree"] = True
    api["/devices"] = [_placed_row("pd_light_1", "Living Lights")]
    api["/topology/tree"] = _unplaced_tree("pd_light_1")
    program = (
        "import { matrixRowDrill } from './matrix-drill.js';\n"
        "import { neutraliseOffTreeCells } from './matrix-model.js';\n"
        "import { placedDeviceIds } from './labels.js';\n"
        f"const payload = {lit(api['/matrix'])};\n"
        f"const devices = {lit(api['/devices'])};\n"
        f"const tree = {lit(api['/topology/tree'])};\n"
        "const neutral = neutraliseOffTreeCells(payload, placedDeviceIds(tree));\n"
        "const node = matrixRowDrill(neutral, 'pd_light_1', null, devices);\n"
        "console.log(JSON.stringify({ text: node.textContent }));\n"
    )
    out = run_esm(program, shim=_SHIM)
    assert GENERIC_OFFTREE in out["text"], out["text"]
    assert "bar fridge" not in out["text"], out["text"]


def test_row_drill_shower_lists_implausible_caveat_and_hint_without_raw_id() -> None:
    _require_node()
    api = _shower_api()
    program = (
        "import { matrixRowDrill } from './matrix-drill.js';\n"
        "import { neutraliseOffTreeCells } from './matrix-model.js';\n"
        "import { placedDeviceIds } from './labels.js';\n"
        f"const payload = {lit(api['/matrix'])};\n"
        f"const devices = {lit(api['/devices'])};\n"
        f"const tree = {lit(api['/topology/tree'])};\n"
        f"const rowId = {lit(SHOWER)};\n"
        "const neutral = neutraliseOffTreeCells(payload, placedDeviceIds(tree));\n"
        "const node = matrixRowDrill(neutral, rowId, null, devices);\n"
        "console.log(JSON.stringify({ text: node.textContent }));\n"
    )
    out = run_esm(program, shim=_SHIM)
    text = out["text"]
    assert "Not in the active topology" in text, text
    assert f"Mapped to {BAR_LABEL}" in text, text
    assert HINT in text, text
    assert BAR not in text, text


def _row_click_program(api: dict, *, row_label: str) -> str:
    return _view_program(
        api,
        "const th = walk(root).find((n) => hasClass(n, 'matrix-row-clickable') && String(n.attrs['aria-label'] || '').includes("
        + lit(row_label)
        + "));\n"
        "th._listeners.click[0]({ target: th });\n"
        "const host = () => walk(root).find((n) => n.id === 'matrix-drill-host');\n"
        "await new Promise((r) => setTimeout(r, 120));\n"
        "console.log(JSON.stringify({ text: visibleText(host()), requests: __requests.map((r) => r[1]) }));\n",
    )


def test_matrix_view_row_click_passes_devices_to_row_drawer() -> None:
    _require_node()
    api = _base_api()
    api["/devices"] = [_live_shower_row()]
    api["/topology/tree"] = _shower_api()["/topology/tree"]
    api["/endpoints"] = _shower_api()["/endpoints"]
    # Add the shower row/cell to the fixture matrix.
    api["/matrix"]["rows"].append(
        {"kind": "device", "node_id": "row::shower", "row_id": SHOWER, "label": SHOWER_NAME, "children": []}
    )
    api["/matrix"]["cells"].append(_live_shower_cell())
    api["/matrix"]["columns"].append(
        {"node_id": "col::l2", "level": "L4", "kind": "reader", "label": "Refoss sub panel L2",
         "reader_id": L2, "children": []}
    )
    api["/matrix"]["columns"].append(
        {"node_id": "col::bar", "level": "L4", "kind": "reader", "label": BAR_LABEL,
         "reader_id": BAR, "children": []}
    )
    api[f"/matrix/rows/{SHOWER}"] = {
        **_live_shower_cell(), "row_id": SHOWER, "kind": "device", "label": SHOWER_NAME,
        "observed_readers": [L2], "cells": [_live_shower_cell()],
    }
    out = run_esm(_row_click_program(api, row_label=SHOWER_NAME), shim=_SHIM)
    text = out["text"]
    assert f"Mapped to {BAR_LABEL}" in text, text
    assert HINT in text, text
    assert BAR not in text, text


def test_matrix_view_deep_link_and_bulk_row_detail_pass_devices() -> None:
    _require_node()
    api = _base_api()
    api["/devices"] = [_live_shower_row()]
    api["/topology/tree"] = _shower_api()["/topology/tree"]
    api["/endpoints"] = _shower_api()["/endpoints"]
    api["/matrix"]["rows"].append(
        {"kind": "device", "node_id": "row::shower", "row_id": SHOWER, "label": SHOWER_NAME, "children": []}
    )
    api["/matrix"]["cells"].append(_live_shower_cell())
    api["/matrix"]["columns"].append(
        {"node_id": "col::l2", "level": "L4", "kind": "reader", "label": "Refoss sub panel L2",
         "reader_id": L2, "children": []}
    )
    api["/matrix"]["columns"].append(
        {"node_id": "col::bar", "level": "L4", "kind": "reader", "label": BAR_LABEL,
         "reader_id": BAR, "children": []}
    )
    api[f"/matrix/rows/{SHOWER}"] = {
        **_live_shower_cell(), "row_id": SHOWER, "kind": "device", "label": SHOWER_NAME,
        "observed_readers": [L2], "cells": [_live_shower_cell()],
    }
    out = run_esm(_view_program(
        api,
        "const host = () => walk(root).find((n) => n.id === 'matrix-drill-host');\n"
        "location.hash = '#/matrix/rows/" + SHOWER + "';\n"
        "state.matrix.drill = { kind: 'row', rowId: " + lit(SHOWER) + " };\n"
        "root.children.length = 0;\n"
        "await renderMatrix(root, new AbortController().signal);\n"
        "await new Promise((r) => setTimeout(r, 120));\n"
        "const deep = visibleText(host());\n"
        "const bulkBtn = walk(root).find((n) => hasClass(n, 'btn') && String(n.textContent || '') === 'Row detail');\n"
        "bulkBtn._listeners.click[0]({ target: bulkBtn });\n"
        "await new Promise((r) => setTimeout(r, 120));\n"
        "const bulk = visibleText(host());\n"
        "console.log(JSON.stringify({ deep, bulk }));\n",
    ), shim=_SHIM)
    for name in ("deep", "bulk"):
        text = out[name]
        assert f"Mapped to {BAR_LABEL}" in text, (name, text)
        assert HINT in text, (name, text)
        assert BAR not in text, (name, text)


# --------------------------------------------------------------------------- #
# P2: strip card/page false implausible note; implausible rows still noted
# --------------------------------------------------------------------------- #


def _strip_api() -> dict:
    row = _placed_row(STRIP, STRIP_NAME, "multi_light_scene")
    cell = {
        "row_kind": "device",
        "row_id": STRIP,
        "reader_id": L2,
        "mapping": {"observability": "unknown", "mapping_status": "unknown"},
        "power": {"measurement_status": "unknown", "estimated_power_w": None, "bounds": None},
        "identifiability": "insufficient_evidence",
        "group_id": None,
    }
    return {
        "/devices": [row],
        "/matrix": {
            "rows": [{"kind": "device", "node_id": "row::strip", "row_id": STRIP,
                      "label": STRIP_NAME, "children": []}],
            "columns": [
                {"node_id": "col::l2", "level": "L4", "kind": "reader", "label": L2_LABEL,
                 "reader_id": L2, "children": []},
            ],
            "cells": [cell],
            "stale_sources": [],
        },
        "/endpoints": {"endpoints": [
            {"endpoint_id": L2, "kind": "ct", "display_name": L2_LABEL},
        ]},
        "/diagnostics": {"models": {"available": True, "devices": {}, "subjects": []}},
        "/status": {},
        "/health": {},
        "/snapshot": {},
        "/topology/tree": _tree([(STRIP, STRIP_NAME, L2)]),
        f"/devices/{STRIP}/records": [],
        f"/matrix/rows/{STRIP}": [cell],
    }


def test_strip_card_and_page_have_no_false_implausible_note() -> None:
    _require_node()
    api = _strip_api()
    card = _render_devices_detail(api)["cards"][STRIP]["visible"]
    assert NOTE not in card and "Mapped to" not in card, card
    assert SCENE_HERO in card, card
    assert SCENE_STEP in card, card
    page = _render_device_detail(api, STRIP)["visible"]
    assert NOTE not in page and "Mapped to" not in page, page
    assert SCENE_HERO in page, page
    assert SCENE_STEP in page, page


def test_shower_card_and_page_still_show_one_implausible_note() -> None:
    _require_node()
    api = _shower_api()
    card = _render_devices_detail(api)["cards"][SHOWER]["visible"]
    assert card.count(NOTE) == 1, card
    assert REASON_WITH_LABEL in card and STEP_WITH_LABEL in card and HINT in card, card
    page = _render_device_detail(api, SHOWER)["visible"]
    assert page.count(NOTE) == 1, page


# --------------------------------------------------------------------------- #
# P3: theater/vanity card/page scene parity
# --------------------------------------------------------------------------- #


def _scene_negative_api(device_id: str, name: str, *, scene: bool) -> dict:
    row = _placed_row(device_id, name, "negative_estimate")
    record = _scene_record("rec-a77f161091f3", "2027-01-01T05:33:59.895527Z", "confirmed",
                           scene=scene)
    record["unavailable_reason"] = "negative_estimate" if scene else "negative_estimate"
    record["estimate"]["subject_id"] = device_id
    record["estimate"]["unavailable_reason"] = "negative_estimate"
    if scene:
        record["is_scene_estimate"] = True
        record["estimate"]["is_scene_estimate"] = True
    else:
        record["is_scene_estimate"] = False
        record["estimate"]["is_scene_estimate"] = False
    cell = {
        "row_kind": "device",
        "row_id": device_id,
        "reader_id": LIGHTS_READER,
        "mapping": {"observability": "unknown", "mapping_status": "confirmed"},
        "power": {"measurement_status": "unknown", "estimated_power_w": None, "bounds": None},
        "identifiability": "insufficient_evidence",
        "group_id": None,
    }
    return {
        "/devices": [row],
        "/matrix": {
            "rows": [{"kind": "device", "node_id": f"row::{device_id}", "row_id": device_id,
                      "label": name, "children": []}],
            "columns": [{"kind": "reader", "reader_id": LIGHTS_READER, "label": "Lights", "children": []}],
            "cells": [cell],
            "stale_sources": [],
        },
        "/endpoints": {"endpoints": [
            {"endpoint_id": LIGHTS_READER, "kind": "ct", "display_name": "Lights"},
        ]},
        "/diagnostics": {"models": {"available": True, "devices": {}, "subjects": []}},
        "/status": {},
        "/health": {},
        "/snapshot": {},
        "/topology/tree": _tree([(device_id, name, LIGHTS_READER)]),
        f"/devices/{device_id}/records": [record],
        f"/matrix/rows/{device_id}": [cell],
    }


def test_theater_and_vanity_cards_read_scene_like_their_pages() -> None:
    _require_node()
    for device_id, name in ((THEATER, THEATER_NAME), (VANITY, VANITY_NAME)):
        api = _scene_negative_api(device_id, name, scene=True)
        card = _render_devices_detail(api)["cards"][device_id]["visible"]
        assert SCENE_HERO in card, (device_id, card)
        assert SCENE_STEP in card, (device_id, card)
        assert NEGATIVE_HERO not in card, (device_id, card)
        assert NEGATIVE_STEP not in card, (device_id, card)
        page = _render_device_detail(api, device_id)["visible"]
        assert SCENE_HERO in page, (device_id, page)
        assert SCENE_STEP in page, (device_id, page)
        assert NEGATIVE_HERO not in page, (device_id, page)
        assert NEGATIVE_STEP not in page, (device_id, page)


def test_plain_negative_non_scene_row_keeps_negative_card_wording() -> None:
    _require_node()
    api = _scene_negative_api(THEATER, THEATER_NAME, scene=False)
    card = _render_devices_detail(api)["cards"][THEATER]["visible"]
    assert NEGATIVE_HERO in card, card
    assert NEGATIVE_STEP in card, card
    assert SCENE_STEP not in card, card


def test_cards_fetch_records_for_negative_and_shared_placed_rows_only() -> None:
    _require_node()
    theater = _placed_row(THEATER, THEATER_NAME, "negative_estimate")
    shared = _placed_row(PLAIN_SHARED, "Basement Toilet Pot Lights",
                         "shared_ct_mapping_unconfirmed")
    plain = _placed_row("dev_auto_plain_plug", "Plain Plug", None, point_w=12.0)
    unplaced = _placed_row("dev_auto_unplaced", "Unplaced Load", "unplaced_no_mapping_edge")
    api = {
        "/devices": [theater, shared, plain, unplaced],
        "/matrix": {
            "rows": [
                {"kind": "device", "node_id": "row::theater", "row_id": THEATER,
                 "label": THEATER_NAME, "children": []},
                {"kind": "device", "node_id": "row::shared", "row_id": PLAIN_SHARED,
                 "label": "Basement Toilet Pot Lights", "children": []},
                {"kind": "device", "node_id": "row::plain", "row_id": "dev_auto_plain_plug",
                 "label": "Plain Plug", "children": []},
                {"kind": "device", "node_id": "row::unplaced", "row_id": "dev_auto_unplaced",
                 "label": "Unplaced Load", "children": []},
            ],
            "columns": [{"kind": "reader", "reader_id": LIGHTS_READER, "label": "Lights", "children": []}],
            "cells": [
                {
                    "row_kind": "device", "row_id": did, "reader_id": LIGHTS_READER,
                    "mapping": {"observability": "unknown", "mapping_status": "unknown"},
                    "power": {"measurement_status": "unknown", "estimated_power_w": None},
                    "identifiability": "insufficient_evidence", "group_id": None,
                }
                for did in (THEATER, PLAIN_SHARED, "dev_auto_plain_plug")
            ],
            "stale_sources": [],
        },
        "/endpoints": {"endpoints": [
            {"endpoint_id": LIGHTS_READER, "kind": "ct", "display_name": "Lights"},
        ]},
        "/diagnostics": {"models": {"available": True, "devices": {}, "subjects": []}},
        "/status": {},
        "/health": {},
        "/snapshot": {},
        "/topology/tree": _tree([
            (THEATER, THEATER_NAME, LIGHTS_READER),
            (PLAIN_SHARED, "Basement Toilet Pot Lights", LIGHTS_READER),
            ("dev_auto_plain_plug", "Plain Plug", LIGHTS_READER),
        ]),
        f"/devices/{THEATER}/records": [],
        f"/devices/{PLAIN_SHARED}/records": [],
    }
    out = _render_devices_detail(api)
    requests = out["requests"]
    assert f"/devices/{THEATER}/records" in requests, requests
    assert f"/devices/{PLAIN_SHARED}/records" in requests, requests
    assert "/devices/dev_auto_plain_plug/records" not in requests, requests
    assert "/devices/dev_auto_unplaced/records" not in requests, requests


# --------------------------------------------------------------------------- #
# P4: shower hero no doubled "declared as a declared"
# --------------------------------------------------------------------------- #


def _shower_api_no_label() -> dict:
    api = _shower_api()
    row = api["/devices"][0]
    row["evidence_refs"] = []
    api["/endpoints"] = {"endpoints": [
        {"endpoint_id": BAR, "kind": "ct", "display_name": BAR},
        {"endpoint_id": L2, "kind": "ct", "display_name": L2},
    ]}
    for col in api["/matrix"]["columns"]:
        if col.get("reader_id") == BAR:
            col["label"] = BAR
        elif col.get("reader_id") == L2:
            col["label"] = L2
    return api


def test_shower_page_unlabelled_hero_reads_clean_fallback() -> None:
    _require_node()
    visible = _render_device_detail(_shower_api_no_label(), SHOWER)["visible"]
    assert "declared as a declared" not in visible, visible[:3000]
    assert (
        "Implausible CT mapping — this light cannot be on a circuit declared as "
        "non-lighting; the reading is withheld as implausible."
    ) in visible, visible[:3000]
    assert BAR not in visible, visible[:3000]


# --------------------------------------------------------------------------- #
# P5: no-estimate vanity page has no stale Estimate-from-model row
# --------------------------------------------------------------------------- #


def _no_estimate_vanity_api() -> dict:
    row = _placed_row(VANITY, VANITY_NAME, "negative_estimate",
                      model_version_id=f"mdl-{VANITY}-7")
    cell = {
        "row_kind": "device",
        "row_id": VANITY,
        "reader_id": LIGHTS_READER,
        "mapping": {"observability": "unknown", "mapping_status": "confirmed"},
        "power": {"measurement_status": "unknown", "estimated_power_w": None, "bounds": None},
        "identifiability": "insufficient_evidence",
        "group_id": None,
    }
    record = _scene_record("rec-a77f161091f3", "2027-01-01T05:33:59.895527Z", "confirmed", scene=True)
    record["estimate"]["subject_id"] = VANITY
    record["estimate"]["model_version_id"] = f"mdl-{VANITY}-7"
    return {
        "/devices": [row],
        "/matrix": {
            "rows": [{"kind": "device", "node_id": "row::vanity", "row_id": VANITY,
                      "label": VANITY_NAME, "children": []}],
            "columns": [{"kind": "reader", "reader_id": LIGHTS_READER, "label": "Lights", "children": []}],
            "cells": [cell],
            "stale_sources": [],
        },
        "/endpoints": {"endpoints": [
            {"endpoint_id": LIGHTS_READER, "kind": "ct", "display_name": "Lights"},
        ]},
        "/diagnostics": {"models": {"available": True, "devices": {
            VANITY: {"version": 10, "sample_count": 5},
        }, "subjects": [VANITY]}},
        "/status": {},
        "/health": {},
        "/snapshot": {},
        "/topology/tree": _tree([(VANITY, VANITY_NAME, LIGHTS_READER)]),
        f"/devices/{VANITY}/records": [record],
        f"/matrix/rows/{VANITY}": [cell],
        f"/models/{VANITY}": _models_payload(VANITY, 10),
    }


def test_no_estimate_vanity_page_never_prints_estimate_from_model() -> None:
    _require_node()
    visible = _render_device_detail(_no_estimate_vanity_api(), VANITY)["visible"]
    assert "Estimate from model" not in visible, visible[-3500:]
    assert "Model v7" not in visible, visible[-3500:]
    assert "No estimate yet" in visible or "Model v10 learned" in visible or "learned model" in visible.lower(), visible[-3500:]


def test_numeric_vanity_and_unknown_model_rows_keep_model_line() -> None:
    _require_node()
    visible = _render_device_detail(_live_vanity_api(), VANITY)["visible"]
    assert "Estimate from model v7 (active model v10)" in visible, visible[-3500:]
    # Unknown-model phrase still shown once for a numeric estimate with no id.
    old_triple = {"topology_version_id": "topo-1268", "mapping_version_id": "map-267",
                  "model_set_id": "mset-114e6a351a81"}
    row = _numeric_row(THEATER, THEATER_NAME, 9.9,
                       model_version_id=None, versions=old_triple)
    rec = _numeric_record(THEATER, 9.9, created_at="2026-12-27T11:51:11+00:00",
                          versions=old_triple, record_id="rec-theater")
    api = _strip_api()
    api["/devices"] = [row]
    api["/matrix"]["rows"] = [{"kind": "device", "node_id": "row::theater", "row_id": THEATER,
                               "label": THEATER_NAME, "children": []}]
    api["/matrix"]["cells"] = [{
        "row_kind": "device", "row_id": THEATER, "reader_id": LIGHTS_READER,
        "mapping": {"observability": "direct", "mapping_status": "confirmed"},
        "power": {"measurement_status": "estimated", "estimated_power_w": 9.9,
                  "bounds": {"lower_w": 8.0, "upper_w": 12.0, "basis": "posterior"}},
        "identifiability": "identifiable", "group_id": None,
    }]
    api["/matrix"]["columns"] = [{"kind": "reader", "reader_id": LIGHTS_READER, "label": "Lights", "children": []}]
    api["/topology/tree"] = _tree([(THEATER, THEATER_NAME, LIGHTS_READER)])
    api["/endpoints"]["endpoints"][0]["endpoint_id"] = LIGHTS_READER
    api[f"/devices/{THEATER}/records"] = [rec]
    api[f"/matrix/rows/{THEATER}"] = api["/matrix"]["cells"]
    api["/diagnostics"]["models"]["devices"][THEATER] = {"version": 7, "sample_count": 5}
    api[f"/models/{THEATER}"] = _models_payload(THEATER, 7)
    text = _render_device_detail(api, THEATER)["visible"]
    assert text.count("No model version recorded for this estimate") == 1, text[-3500:]
