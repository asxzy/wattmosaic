"""dev.37 panel fixes — neutralised matrix cells, published drill reasons, Event
Association caveat (items 186 and 187).

Failing-first tests for the dev.36 review findings:

* dev F2 / S8: a neutralised cell (``measurement_status: unknown``, no
  estimate) still carried the stored ``visual`` category (``directly_measured``
  ● or ``confirmed_inferred`` ◆).  The grid, the compact cell and the category
  filter must not show a measured / confirmed-inferred category or glyph for
  it, and the filter count must follow the honest state.
* dev F3 / ben F4 / chloe F1: the cell drill built its reasons from local
  flags and printed "No uncertainty or contradiction reason published." for
  every cell while the published ``/matrix/cells/{row}/{reader}`` detail had
  non-empty ``uncertainty_reasons`` and ``contradictions``.  The drill fetches
  the published detail when opened and renders both lists; the fallback line
  stays only when both are empty.
* chloe F1: a neutralised cell computed under older versions printed its
  stored ``Event Association`` percentage as if it were current.  Keep the
  stored counts, but show the "Older version" caveat beside Event Association.

Everything executes the real shipped ES modules under node through
``tests.unit.panel_harness``; the live dev.36 shapes are reconstructed from the
captured payload.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from tests.unit.panel_harness import EVENT_DOM_SHIM, lit, node_path, run_esm

REPO_ROOT = Path(__file__).resolve().parents[2]
DEV30_DIR = REPO_ROOT / "tests" / "fixtures" / "v3_live_dev30_2026-12-27"

PLUG = "pd_from_ha_2b1a8126a74b6d8e4baab1d4ac93c8bf"
PLUG_READER = "plug_2b1a8126a74b6d8e4baab1d4ac93c8bf"
THEATER = "dev_auto_media_room_basement_theater_pot_lights"
TOILET = "dev_auto_basement_bathroom_basement_bathroom_toilet_pot_lights"
CT1 = "refoss_main_panel_lights_ct1"
DOCK = "dev_auto_basement_laundry_basement_dock_mop_drying"

ACTIVE = {"topology_version_id": "topo-1748", "mapping_version_id": "map-348",
          "model_set_id": "mset-8bd7f0514944"}
OLD = {"topology_version_id": "topo-1600", "mapping_version_id": "map-316",
       "model_version_id": "mset-8bd7f0514944"}


def _require_node() -> None:
    if not node_path():
        import pytest

        pytest.skip("node is not installed; the panel does not need it at runtime")


def _neutralised_cell(
    row_id: str,
    reader_id: str,
    visual: str,
    *,
    mapping_status: str = "confirmed",
    observability: str = "direct",
    event_association: dict[str, Any] | None = None,
    confidence: dict[str, Any] | None = None,
    provenance: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """A dev.36 neutralised read-time cell: no estimate, old ``visual`` kept."""
    return {
        "row_kind": "device",
        "row_id": row_id,
        "load_component_id": None,
        "reader_id": reader_id,
        "mapping": {
            "observability": observability,
            "relation_type": "direct_endpoint",
            "mapping_status": mapping_status,
            "mapping_confidence": None,
            "valid_from": "2026-12-28T08:00:37.388415Z",
            "valid_until": None,
        },
        "power": {
            "measurement_status": "unknown",
            "estimated_power_w": None,
            "bounds": None,
            "standby_power_w": None,
            "operating_state": None,
            "expected_profile_ref": None,
            "uncertainty_w": None,
        },
        "identifiability": "insufficient_evidence",
        "group_id": None,
        "event_association": event_association or {
            "matched_event_count": 9,
            "confirmed_match_count": 4,
            "provisional_match_count": 0,
            "avg_response_delay_ms": None,
            "response_signature": None,
            "last_matched_at": "2026-12-28T08:00:37.388415Z",
        },
        "confidence": confidence or {
            "measurement_quality": None,
            "event_association": 0.8,
            "model_fit": None,
            "topology_consistency": None,
            "identifiability": None,
            "sample_coverage": None,
            "freshness": None,
        },
        "provenance": {
            "sources_used": [],
            "evidence_refs": [],
            **(provenance or OLD),
        },
        "timestamps": {
            "first_observed_at": "2026-12-28T07:54:05.468195Z",
            "last_observed_at": "2026-12-28T08:00:37.388415Z",
            "last_validated_at": None,
            "updated_at": "2026-12-28T08:00:37.388415Z",
        },
        "visual": visual,
        "derived": False,
    }


def _measured_plug_cell() -> dict[str, Any]:
    """A healthy directly-measured plug cell (measured 0.30 W)."""
    return {
        "row_kind": "device",
        "row_id": PLUG,
        "load_component_id": None,
        "reader_id": PLUG_READER,
        "mapping": {
            "observability": "direct",
            "relation_type": "direct_endpoint",
            "mapping_status": "confirmed",
            "mapping_confidence": None,
            "valid_from": "2026-12-28T08:00:37Z",
            "valid_until": None,
        },
        "power": {
            "measurement_status": "measured",
            "estimated_power_w": 0.3,
            "bounds": {"lower_w": 0.3, "upper_w": 0.3, "basis": "direct_reading"},
            "standby_power_w": None,
            "operating_state": "active",
            "expected_profile_ref": None,
            "uncertainty_w": 0.0,
        },
        "identifiability": "identifiable",
        "group_id": None,
        "event_association": {
            "matched_event_count": 0,
            "confirmed_match_count": 0,
            "provisional_match_count": 0,
            "avg_response_delay_ms": None,
            "response_signature": None,
            "last_matched_at": None,
        },
        "confidence": {},
        "provenance": {
            "sources_used": ["direct_reading"],
            "evidence_refs": [{"kind": "observation", "id": PLUG_READER}],
            **ACTIVE,
        },
        "timestamps": {
            "first_observed_at": "2026-12-28T08:00:37Z",
            "last_observed_at": "2026-12-28T08:00:37Z",
            "last_validated_at": None,
            "updated_at": "2026-12-28T08:00:37Z",
        },
        "visual": "directly_measured",
        "derived": False,
    }


def _payload(cells: list[dict[str, Any]], rows: list[tuple[str, str]] | None = None,
             readers: list[tuple[str, str]] | None = None) -> dict[str, Any]:
    leaves = [
        {"node_id": f"n_{rid}", "level": "L4", "label": name, "kind": "reader",
         "reader_id": rid, "annotations": [], "children": []}
        for rid, name in (readers or [])
    ]
    columns = []
    if leaves:
        columns = [{
            "node_id": "domain", "level": "L0", "label": "Home", "kind": "domain",
            "reader_id": None, "annotations": [], "children": [{
                "node_id": "panel", "level": "L1", "label": "Panel", "kind": "panel",
                "reader_id": None, "annotations": [], "children": leaves,
            }],
        }]
    rows_out = []
    for rid, name in (rows or []):
        rows_out.append({"node_id": f"row_{rid}", "kind": "device", "label": name,
                         "row_id": rid, "children": []})
    return {
        "columns": columns,
        "rows": rows_out,
        "cells": cells,
        "versions": dict(ACTIVE),
        "mapping_version_id": ACTIVE["mapping_version_id"],
        "reader_totals": {},
        "physical_total": {},
        "stale_sources": [],
    }


def _detail(
    cell: dict[str, Any],
    uncertainty_reasons: list[str] | None = None,
    contradictions: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    return {
        "cell": cell,
        "mapping_history": [cell],
        "event_groups": [{"event_group_id": None, "matched": 9, "confirmed": 4, "provisional": 0}],
        "evidence_refs": list((cell.get("provenance") or {}).get("evidence_refs") or []),
        "confidence_components": cell.get("confidence") or {},
        "uncertainty_reasons": (
            ["identifiability is insufficient_evidence",
             "no point estimate (absent, not zero)",
             "no justified bounds"]
            if uncertainty_reasons is None else uncertainty_reasons
        ),
        "contradictions": [] if contradictions is None else contradictions,
    }


_FETCH = r"""
const __requests = [];
globalThis.__api = API;
globalThis.fetch = async (url, init) => {
  const path = String(url).replace(/^.*\/api\/v1/, '');
  __requests.push([(init && init.method) || 'GET', path]);
  const key = path.split('?')[0];
  if (key in globalThis.__api && globalThis.__api[key] !== null) {
    return { ok: true, status: 200, text: async () => JSON.stringify(globalThis.__api[key]) };
  }
  return { ok: false, status: 404, text: async () => '{"error":"not_found"}' };
};
if (!document.querySelector) document.querySelector = () => null;
if (!document.querySelectorAll) document.querySelectorAll = () => [];
if (!document.getElementById) document.getElementById = () => null;
const _origGetById = document.getElementById.bind(document);
document.getElementById = (id) => _origGetById(id) || null;
Node.prototype.scrollIntoView = function () {};
Node.prototype.focus = function () { globalThis.__active = this; };
Node.prototype.querySelectorAll = function () { return []; };
"""

_SHIM = EVENT_DOM_SHIM + r"""
if (!('hidden' in Node.prototype)) {
  Object.defineProperty(Node.prototype, 'hidden', {
    get() { return this._hidden === true; },
    set(v) { this._hidden = Boolean(v); },
    configurable: true,
  });
}
document.activeElement = null;
"""

_WALK = r"""
const walk = (n, out = []) => {
  if (!n || !(n instanceof Node)) return out;
  out.push(n);
  for (const c of n.children || []) if (c instanceof Node) walk(c, out);
  return out;
};
const hasClass = (n, cls) => String((n && n.className) || '').split(/\s+/).includes(cls);
const hiddenOf = (n) => Boolean(n && (n.hidden === true || (n.attrs && n.attrs.hidden !== undefined)));
const visibleText = (root) => {
  const parts = [];
  const rec = (n) => {
    if (!n || hiddenOf(n)) return;
    if (n instanceof Node) {
      if (n.children && n.children.length) { for (const c of n.children) rec(c); }
      else if (n._text) parts.push(String(n._text));
    } else { parts.push(String(n)); }
  };
  rec(root);
  return parts.join(' ');
};
"""


# --------------------------------------------------------------------------- #
# 1. Neutralised cells never display a measured / confirmed-inferred category.
# --------------------------------------------------------------------------- #


def _view(cell: dict[str, Any]) -> dict[str, Any]:
    program = (
        "import { cellView } from './matrix-model.js';\n"
        f"const cell = {lit(cell)};\n"
        "console.log(JSON.stringify(cellView(cell)));\n"
    )
    return run_esm(program, shim=_SHIM)


def test_neutralised_cell_ignores_stale_directly_measured_visual() -> None:
    """dev F2: plug cell visual=directly_measured with no estimate is Unknown."""
    _require_node()
    view = _view(_neutralised_cell(PLUG, PLUG_READER, "directly_measured"))
    assert view["category"] == "unknown", view
    assert view["text"] == "Unknown", view
    assert view["glyph"] == "?", view
    assert view["value"] == "—", view


def test_neutralised_cell_ignores_stale_confirmed_inferred_visual() -> None:
    """dev F2: 4 cells keep visual=confirmed_inferred while null/unknown."""
    _require_node()
    for reader in ("refoss_main_panel_l1", "refoss_sub_panel_main_floor_bidet"):
        view = _view(_neutralised_cell(DOCK, reader, "confirmed_inferred"))
        assert view["category"] == "unknown", (reader, view)
        assert view["glyph"] == "?", (reader, view)
        assert "Confirmed inferred" not in view["text"], (reader, view)


def test_neutralised_cell_provisional_visual_stays_provisional() -> None:
    """A provisional mapping with no estimate is still honestly Provisional."""
    _require_node()
    view = _view(_neutralised_cell(TOILET, CT1, "provisional",
                                   mapping_status="provisional", observability="unknown"))
    assert view["category"] == "provisional", view
    assert view["glyph"] == "◇", view
    assert view["value"] == "—", view


def test_measured_cell_keeps_directly_measured_category() -> None:
    """A cell that does publish a measurement keeps its real category."""
    _require_node()
    view = _view(_measured_plug_cell())
    assert view["category"] == "directly_measured", view
    assert view["glyph"] == "●", view
    assert "0.3" in view["value"], view


def test_compact_cell_neutralised_shows_no_directly_measured_glyph_or_text() -> None:
    _require_node()
    cell = _neutralised_cell(PLUG, PLUG_READER, "directly_measured")
    program = (
        "import { matrixCompactCell } from './matrix-cell.js';\n"
        f"const node = matrixCompactCell({lit(cell)});\n"
        "const glyph = node.children[0].children[0].textContent;\n"
        "console.log(JSON.stringify({ cls: node.className, text: node.textContent, glyph, title: node.attrs.title }));\n"
    )
    out = run_esm(program, shim=_SHIM)
    assert out["cls"] == "matrix-cell-compact matrix-cat-unknown", out
    assert out["glyph"] == "?", out
    assert "Directly measured" not in out["text"], out
    assert "●" not in out["text"], out
    assert "Directly measured" not in out["title"], out


def test_grid_cell_neutralised_has_no_directly_measured_class_or_glyph() -> None:
    _require_node()
    cells = [
        _neutralised_cell(PLUG, PLUG_READER, "directly_measured"),
        _neutralised_cell(TOILET, CT1, "provisional", mapping_status="provisional",
                          observability="unknown"),
    ]
    payload = _payload(cells, rows=[(PLUG, "Plug"), (TOILET, "Toilet pot lights")],
                       readers=[(PLUG_READER, "Cybertruck"), (CT1, "Lights CT1")])
    program = (
        _WALK
        + "import { matrixGridCard } from './view-matrix.js';\n"
        + f"const payload = {lit(payload)};\n"
        + "const card = matrixGridCard(payload, () => {}, {}, () => {});\n"
        + "const btns = walk(card).filter((n) => hasClass(n, 'matrix-cell-btn'));\n"
        + "console.log(JSON.stringify({ out: btns.map((b) => ({ cls: b.className, category: b.dataset.category, text: b.textContent, glyph: walk(b).find((n) => hasClass(n, 'matrix-cell-glyph')).textContent })) }));\n"
    )
    out = run_esm(program, shim=_SHIM)["out"]
    by_text = {b["text"]: b for b in out}
    plug = next(b for b in out if b["category"] == "unknown")
    assert "matrix-cat-unknown" in plug["cls"], plug
    assert "matrix-cat-directly_measured" not in plug["cls"], plug
    assert plug["glyph"] == "?", plug
    assert "●" not in plug["text"] and "Directly measured" not in plug["text"], plug
    assert any(b["category"] == "provisional" and b["glyph"] == "◇" for b in out), by_text


def test_category_filter_excludes_neutralised_directly_measured_cell() -> None:
    """Legend/filter count follows the honest state, not the stale visual."""
    _require_node()
    cells = [
        _neutralised_cell(PLUG, PLUG_READER, "directly_measured"),
        _neutralised_cell(TOILET, CT1, "confirmed_inferred"),
        _measured_plug_cell(),
    ]
    program = (
        "import { applyFilters, cellView } from './matrix-model.js';\n"
        f"const payload = {lit(_payload(cells))};\n"
        "const direct = applyFilters(payload, { category: 'directly_measured' }).cells;\n"
        "const inferred = applyFilters(payload, { category: 'confirmed_inferred' }).cells;\n"
        "const unknown = applyFilters(payload, { category: 'unknown' }).cells;\n"
        "const counts = {};\n"
        "payload.cells.forEach((c) => { const k = cellView(c).category; counts[k] = (counts[k] || 0) + 1; });\n"
        "console.log(JSON.stringify({ direct: direct.map((c) => c.row_id), inferred: inferred.map((c) => c.row_id), unknown: unknown.length, counts }));\n"
    )
    out = run_esm(program, shim=_SHIM)
    assert out["direct"] == [PLUG], out
    assert out["inferred"] == [], out
    assert out["unknown"] == 2, out
    assert out["counts"] == {"unknown": 2, "directly_measured": 1}, out


# --------------------------------------------------------------------------- #
# 2. Drill shows published uncertainty_reasons / contradictions.
# --------------------------------------------------------------------------- #


def _drill(cell: dict[str, Any], context: dict[str, Any] | None = None,
           payload: dict[str, Any] | None = None) -> str:
    program = (
        _WALK
        + "import { state } from './core.js';\n"
        + "import { matrixCellDrill } from './matrix-drill.js';\n"
        + f"const cell = {lit(cell)};\n"
        + f"const payload = {lit(payload or _payload([cell]))};\n"
        + f"const context = {lit(context)};\n"
        + "state.matrix.showRawIds = false;\n"
        + "const node = matrixCellDrill(cell, payload, context);\n"
        + "console.log(JSON.stringify({ text: node.textContent, visible: visibleText(node) }));\n"
    )
    return run_esm(program, shim=_SHIM)


def test_drill_renders_published_uncertainty_reasons_and_contradictions() -> None:
    _require_node()
    cell = _neutralised_cell(TOILET, CT1, "provisional", mapping_status="provisional",
                             observability="unknown")
    period = [
        {"at": "2026-12-26T01:44:19.051319+00:00", "from": "retired", "to": "provisional"},
        {"at": "2026-12-27T14:37:03.66+00:00", "from": "retired", "to": "provisional"},
    ]
    detail = _detail(cell, uncertainty_reasons=[
        "mapping status is provisional",
        "identifiability is insufficient_evidence",
        "no point estimate (absent, not zero)",
        "no justified bounds",
    ], contradictions=period)
    payload = _payload([cell], rows=[(TOILET, "Toilet pot lights")],
                       readers=[(CT1, "Lights CT1")])
    payload["cells"] = [cell]
    # The published detail is the contract (as /matrix/cells/{row}/{reader} serves it).
    out = _drill(cell, {"devices": [], "snapshot": None, "detail": detail}, payload)
    text = out["text"]
    assert "No uncertainty or contradiction reason published." not in text, text
    for reason in ("mapping status is provisional",
                   "identifiability is insufficient_evidence",
                   "no point estimate (absent, not zero)",
                   "no justified bounds"):
        assert reason in text, (reason, text)
    assert "retired" in text and "provisional" in text, text
    assert period[0]["at"] in text or "2026-12-26" in text, text


def test_drill_without_published_lists_keeps_honest_fallback_line() -> None:
    _require_node()
    cell = _neutralised_cell(PLUG, PLUG_READER, "directly_measured")
    detail = _detail(cell, uncertainty_reasons=[], contradictions=[])
    payload = _payload([cell], rows=[(PLUG, "Plug")], readers=[(PLUG_READER, "Cybertruck")])
    out = _drill(cell, {"devices": [], "snapshot": None, "detail": detail,
                        "payload": payload, "cell": cell}, payload)
    text = out["text"]
    assert "No uncertainty or contradiction reason published." in text, text


def test_drill_published_only_reasons_still_hides_fallback_line() -> None:
    """Non-empty uncertainty reasons with empty contradictions never show 'No ...'."""
    _require_node()
    cell = _neutralised_cell(PLUG, PLUG_READER, "directly_measured")
    detail = _detail(cell, uncertainty_reasons=["identifiability is insufficient_evidence"],
                     contradictions=[])
    payload = _payload([cell], rows=[(PLUG, "Plug")], readers=[(PLUG_READER, "Cybertruck")])
    out = _drill(cell, {"devices": [], "snapshot": None, "detail": detail,
                        "payload": payload, "cell": cell}, payload)
    text = out["text"]
    assert "identifiability is insufficient_evidence" in text, text
    assert "No uncertainty or contradiction reason published." not in text, text


def test_drill_published_only_contradictions_still_hides_fallback_line() -> None:
    _require_node()
    cell = _neutralised_cell(DOCK, "refoss_main_panel_l1", "confirmed_inferred")
    detail = _detail(cell, uncertainty_reasons=[], contradictions=[
        {"at": "2026-12-26T01:44:19.051319+00:00", "from": "retired", "to": "confirmed"},
    ])
    payload = _payload([cell], rows=[(DOCK, "Dock mop drying")],
                       readers=[("refoss_main_panel_l1", "L1")])
    out = _drill(cell, {"devices": [], "snapshot": None, "detail": detail,
                        "payload": payload, "cell": cell}, payload)
    text = out["text"]
    assert "No uncertainty or contradiction reason published." not in text, text
    assert "retired" in text and "confirmed" in text, text


def test_drill_summary_for_neutralised_plug_does_not_claim_directly_measured() -> None:
    _require_node()
    cell = _neutralised_cell(PLUG, PLUG_READER, "directly_measured")
    payload = _payload([cell], rows=[(PLUG, "Plug")], readers=[(PLUG_READER, "Cybertruck")])
    out = _drill(cell, {"devices": [], "snapshot": None,
                        "payload": payload, "cell": cell}, payload)
    # The summary block in the no-device-estimate branch must not show the old
    # ● Directly measured category.
    assert "Directly measured" not in out["visible"], out["visible"]
    assert "●" not in out["visible"], out["visible"]


# --------------------------------------------------------------------------- #
# 3. Matrix view fetches the published cell detail when a cell drill opens.
# --------------------------------------------------------------------------- #


def test_matrix_view_fetches_published_cell_detail_on_drill_open() -> None:
    _require_node()
    cell = _neutralised_cell(TOILET, CT1, "provisional", mapping_status="provisional",
                             observability="unknown")
    payload = _payload([cell], rows=[(TOILET, "Toilet pot lights")],
                       readers=[(CT1, "Lights CT1")])
    detail = _detail(cell, uncertainty_reasons=[
        "mapping status is provisional",
        "identifiability is insufficient_evidence",
        "no point estimate (absent, not zero)",
        "no justified bounds",
    ], contradictions=[{"at": "2026-12-26T01:44:19.051319+00:00",
                        "from": "retired", "to": "provisional"}])
    api = {
        "/matrix": payload,
        "/devices": [],
        "/snapshot": {},
        "/status": {},
        "/health": {"status": "ok", "ha_connected": True},
        f"/matrix/cells/{TOILET}/{CT1}": detail,
    }
    program = (
        _WALK
        + _FETCH.replace("API", lit(api))
        + "import { state } from './core.js';\n"
        + "import { renderMatrix } from './view-matrix.js';\n"
        + "import { slots } from './slots.js';\n"
        + "slots.renderMatrix = renderMatrix;\n"
        + "slots.isHidden = () => false;\n"
        + "slots.topbarHeight = () => 0;\n"
        + "const root = document.createElement('div'); root.id = 'view'; document.body.append(root);\n"
        + "state.view = 'matrix'; location.hash = '#/matrix';\n"
        + "await renderMatrix(root, new AbortController().signal);\n"
        + "const btn = walk(root).find((n) => hasClass(n, 'matrix-cell-btn'));\n"
        + "btn._listeners.click[0]({ target: btn });\n"
        + "await new Promise((r) => setTimeout(r, 80));\n"
        + "const host = walk(root).find((n) => n.id === 'matrix-drill-host');\n"
        + "console.log(JSON.stringify({ host: visibleText(host), requests: __requests.map((r) => r[1]) }));\n"
    )
    out = run_esm(program, shim=_SHIM)
    assert f"/matrix/cells/{TOILET}/{CT1}" in out["requests"], out["requests"]
    host = out["host"]
    assert "mapping status is provisional" in host, host
    assert "no justified bounds" in host, host
    assert "retired" in host and "provisional" in host, host
    assert "No uncertainty or contradiction reason published." not in host, host


def test_matrix_view_missing_cell_detail_does_not_break_drill() -> None:
    _require_node()
    cell = _neutralised_cell(PLUG, PLUG_READER, "directly_measured")
    payload = _payload([cell], rows=[(PLUG, "Plug")], readers=[(PLUG_READER, "Cybertruck")])
    api = {
        "/matrix": payload,
        "/devices": [],
        "/snapshot": {},
        "/status": {},
        "/health": {"status": "ok", "ha_connected": True},
    }
    program = (
        _WALK
        + _FETCH.replace("API", lit(api))
        + "import { state } from './core.js';\n"
        + "import { renderMatrix } from './view-matrix.js';\n"
        + "import { slots } from './slots.js';\n"
        + "slots.renderMatrix = renderMatrix;\n"
        + "slots.isHidden = () => false;\n"
        + "slots.topbarHeight = () => 0;\n"
        + "const root = document.createElement('div'); root.id = 'view'; document.body.append(root);\n"
        + "state.view = 'matrix'; location.hash = '#/matrix';\n"
        + "await renderMatrix(root, new AbortController().signal);\n"
        + "const btn = walk(root).find((n) => hasClass(n, 'matrix-cell-btn'));\n"
        + "btn._listeners.click[0]({ target: btn });\n"
        + "await new Promise((r) => setTimeout(r, 80));\n"
        + "const host = walk(root).find((n) => n.id === 'matrix-drill-host');\n"
        + "console.log(JSON.stringify({ hidden: host.hidden, host: visibleText(host) }));\n"
    )
    out = run_esm(program, shim=_SHIM)
    assert out["hidden"] is False, out
    assert "No uncertainty or contradiction reason published." in out["host"], out["host"][:1200]
    assert "Directly measured" not in out["host"], out["host"][:1200]


# --------------------------------------------------------------------------- #
# 4. Neutralised old-provenance cell shows "Older version" beside Event Association.
# --------------------------------------------------------------------------- #


def test_drill_old_provenance_neutralised_marks_event_association_older_version() -> None:
    _require_node()
    cell = _neutralised_cell(TOILET, CT1, "provisional", mapping_status="provisional",
                             observability="unknown")
    payload = _payload([cell], rows=[(TOILET, "Toilet pot lights")],
                       readers=[(CT1, "Lights CT1")])
    payload["versions"] = dict(ACTIVE)
    out = _drill(cell, {"devices": [], "snapshot": None,
                        "payload": payload, "cell": cell}, payload)
    text = out["visible"]
    # Stored count is kept (item 169 owns provenance); the association value is
    # still shown, with a visible "Older version" caveat beside it.
    assert "Event Association" in text, text
    assert "80%" in text, text
    assert "Older version" in text, text


def test_drill_current_provenance_cell_has_no_older_version_caveat_by_association() -> None:
    _require_node()
    cell = _measured_plug_cell()
    payload = _payload([cell], rows=[(PLUG, "Plug")], readers=[(PLUG_READER, "Cybertruck")])
    out = _drill(cell, {"devices": [], "snapshot": None,
                        "payload": payload, "cell": cell}, payload)
    assert "Older version" not in out["visible"], out["visible"]


def test_drill_older_provenance_caveat_is_next_to_event_association_entry() -> None:
    """The caveat sits in the Event Association confidence row, not only in the skew note."""
    _require_node()
    cell = _neutralised_cell(TOILET, CT1, "provisional", mapping_status="provisional",
                             observability="unknown")
    payload = _payload([cell], rows=[(TOILET, "Toilet pot lights")],
                       readers=[(CT1, "Lights CT1")])
    program = (
        _WALK
        + "import { matrixCellDrill } from './matrix-drill.js';\n"
        + f"const cell = {lit(cell)};\n"
        + f"const payload = {lit(payload)};\n"
        + "const node = matrixCellDrill(cell, payload, { devices: [], snapshot: null, payload, cell });\n"
        + "const dts = walk(node).filter((n) => n.tagName === 'dt');\n"
        + "const ea = dts.find((n) => String(n.textContent).includes('Event Association'));\n"
        + "const dd = ea ? ea._parent.children[1] : null;\n"
        + "console.log(JSON.stringify({ dt: ea ? ea.textContent : null, dd: dd ? dd.textContent : null }));\n"
    )
    out = run_esm(program, shim=_SHIM)
    assert out["dt"] is not None, out
    assert "Older version" in out["dt"] or "Older version" in (out["dd"] or ""), out


# --------------------------------------------------------------------------- #
# 5. Regression: the live dev.30 measured payload still reads correctly.
# --------------------------------------------------------------------------- #


def test_dev30_measured_cells_keep_their_categories() -> None:
    """The fixture's measured/estimated cells are not falsely downgraded."""
    _require_node()
    matrix = json.loads((DEV30_DIR / "matrix.json").read_text(encoding="utf-8"))
    program = (
        "import { cellView } from './matrix-model.js';\n"
        f"const d = {lit(matrix)};\n"
        "const out = d.cells.map((c) => [c.row_id, c.reader_id, cellView(c).category]);\n"
        "console.log(JSON.stringify({ out }));\n"
    )
    out = run_esm(program, shim=_SHIM)["out"]
    plugs = [c for c in matrix["cells"] if c.get("visual") == "directly_measured"]
    assert plugs, "fixture must contain a directly measured cell"
    for row_id, reader_id, category in out:
        for c in plugs:
            if c["row_id"] == row_id and c["reader_id"] == reader_id:
                assert category == "directly_measured", (row_id, reader_id, category)
    # Every neutralised fixture cell is not presented as directly measured.
    for c in matrix["cells"]:
        if (c.get("power") or {}).get("measurement_status") == "unknown":
            cat = next(x[2] for x in out if x[0] == c["row_id"] and x[1] == c["reader_id"])
            assert cat not in ("directly_measured", "confirmed_inferred"), (c["row_id"], cat)


# --------------------------------------------------------------------------- #
# 6. Item 189: a live measured 0.0 W plug agrees across every panel surface.
# --------------------------------------------------------------------------- #


def _measured_zero_plug() -> tuple[dict[str, Any], dict[str, Any], dict[str, Any], dict[str, Any], dict[str, Any]]:
    """The fixed engine shape for a fresh 0.0 W single-subject plug reading."""
    confidence = {
        "measurement_quality": 1.0,
        "event_association": None,
        "model_fit": None,
        "topology_consistency": None,
        "identifiability": 1.0,
        "sample_coverage": None,
        "freshness": 0.991543,
    }
    estimate = {
        "subject_kind": "device",
        "subject_id": PLUG,
        "display_name": "Plug",
        "point_w": 0.0,
        "bounds": {"lower_w": 0.0, "upper_w": 0.0, "basis": "posterior"},
        "status": "measured",
        "identifiability": "identifiable",
        "group_id": None,
        "level": None,
        "method": "direct_reading",
        "allocation_rule": None,
        "confidence": confidence,
        "source_reader_ids": [PLUG_READER],
        "evidence_refs": [{"kind": "observation", "id": PLUG_READER}],
        "versions": dict(ACTIVE),
        "model_version_id": None,
        "updated_at": "2026-12-28T19:30:00Z",
        "provisional": False,
        "unavailable_reason": None,
    }
    cell = _measured_plug_cell()
    cell["power"] = {
        "measurement_status": "measured",
        "estimated_power_w": 0.0,
        "bounds": {"lower_w": 0.0, "upper_w": 0.0, "basis": "posterior"},
        "standby_power_w": None,
        "operating_state": None,
        "expected_profile_ref": None,
        "uncertainty_w": 0.0,
    }
    cell["confidence"] = confidence
    payload = _payload([cell], rows=[(PLUG, "Plug")], readers=[(PLUG_READER, "Plug")])
    payload["topology_version_id"] = ACTIVE["topology_version_id"]
    payload["physical_total"] = {
        "measured_w": 0.0, "identified_w": 0.0, "group_w": None,
        "unknown_w": None, "residual_w": 0.0,
    }
    payload["reader_totals"] = {
        PLUG_READER: {"measured_w": 0.0, "known_contrib_w": 0.0,
                      "residual_w": 0.0, "unknown_w": None},
    }
    snapshot = {
        "snapshot_id": "snap-item189",
        "observed_at": "2026-12-28T19:30:00Z",
        "computed_at": "2026-12-28T19:30:00Z",
        "versions": dict(ACTIVE),
        "reader_measurements": [],
        "device_estimates": [estimate],
        "group_estimates": [],
        "residual_estimates": [],
        "reconciliation": {
            "main_w": 500.0, "identified_w": 0.0, "group_w": 0.0,
            "unknown_w": None, "residual_w": 500.0,
        },
        "system_quality": {"overall_score": 0.98},
        "stale_sources": [],
        "unresolved_events": [],
    }
    detail = _detail(cell, uncertainty_reasons=[], contradictions=[])
    return estimate, cell, payload, snapshot, detail


def test_item189_measured_zero_plug_panel_surfaces_agree() -> None:
    """dev.37 item 189: the live fixed 0.0 W plug is Measured + 100% everywhere.

    Before the engine fix the same payload had confidence identifiability 0.0,
    a neutralised matrix cell (unknown / null / insufficient_evidence) and an
    older topology provenance.  With the fixed engine shape the device page,
    cell drill and Overview must all report the same measured zero, and the
    dev.17/dev.18 fallback explanation must not appear for a 100% score.
    """
    _require_node()
    estimate, cell, payload, snapshot, detail = _measured_zero_plug()
    api = {
        "/devices": [estimate],
        "/matrix": payload,
        "/snapshot": snapshot,
        "/residuals": None,
        "/health": {
            "status": "ok", "ha_connected": True,
            "details": {
                "topology": {"configured": True, "devices": 1},
                "learning_status": {"samples_seen": 1},
            },
        },
        "/status": {"status": "ok", "ha_connected": True},
        "/endpoints": [],
        f"/matrix/rows/{PLUG}": [cell],
        f"/devices/{PLUG}/records": [],
        f"/matrix/cells/{PLUG}/{PLUG_READER}": detail,
    }
    program = (
        _WALK
        + _FETCH.replace("API", lit(api))
        + "import { state } from './core.js';\n"
        + "import { renderOverview, v3ViewModel, overviewDevices } from './view-overview.js';\n"
        + "import { renderDevice, deviceSourceCard } from './view-devices.js';\n"
        + "import { matrixCellDrill } from './matrix-drill.js';\n"
        + "import { cellView } from './matrix-model.js';\n"
        + f"const device = {lit(estimate)};\n"
        + f"const cell = {lit(cell)};\n"
        + f"const payload = {lit(payload)};\n"
        + f"const snapshot = {lit(snapshot)};\n"
        + f"const detail = {lit(detail)};\n"
        + "const view = cellView(cell);\n"
        + "const drill = matrixCellDrill(cell, payload, { devices: [device], snapshot, detail, payload, cell });\n"
        + "const source = deviceSourceCard({ ...device, source: 'direct_measured', v3: true }, { status: 'measured' });\n"
        + "const ovRoot = document.createElement('div');\n"
        + "document.body.append(ovRoot);\n"
        + "await renderOverview(ovRoot, new AbortController().signal);\n"
        + "const model = v3ViewModel(payload);\n"
        + "const top = overviewDevices([device], snapshot, payload);\n"
        + "const devRoot = document.createElement('div');\n"
        + "document.body.append(devRoot);\n"
        + f"state.deviceId = {lit(PLUG)};\n"
        + "await renderDevice(devRoot, new AbortController().signal);\n"
        + "console.log(JSON.stringify({\n"
        + "  view,\n"
        + "  drillText: drill.textContent,\n"
        + "  drillVisible: visibleText(drill),\n"
        + "  sourceText: source.textContent,\n"
        + "  devText: devRoot.textContent,\n"
        + "  overviewText: ovRoot.textContent,\n"
        + "  topText: top.textContent,\n"
        + "  ha: model.ha_attributes,\n"
        + "  rendered: model.rendered_numbers,\n"
        + "}));\n"
    )
    out = run_esm(program, shim=_SHIM)

    # Matrix cell: measured 0.00 W, identifiable, Directly measured ●.
    view = out["view"]
    assert view["category"] == "directly_measured", view
    assert view["glyph"] == "●", view
    assert view["value"] == "0.00 W", view
    assert view["text"] == "Directly measured", view

    # Cell drill: no neutralised fallback, Measured + Identifiable + 0.00 W.
    drill = out["drillText"]
    compact_drill = "".join(drill.split())
    assert "Not yet estimated — cell evidence only" not in drill, drill[:1200]
    assert "MeasurementstatusMeasured" in compact_drill, drill[:1200]
    assert "IdentifiabilityIdentifiable" in compact_drill, drill[:1200]
    assert "0.00 W" in drill, drill[:1200]
    assert "Identifiability100%" in compact_drill, drill[:1600]
    assert "Not yet estimated" not in out["drillVisible"], out["drillVisible"][:1200]

    # Device detail: measured 0.00 W, Identifiable, 100% identifiability score,
    # and none of the old 0% explanatory fallback.
    dev = out["devText"]
    assert "0.00 W" in dev and "Measured" in dev and "Identifiable" in dev, dev[:1600]
    assert "Identifiabilityscore100%" in "".join(dev.split()), dev[:3000]
    assert "separate from the categorical identifiability grade" not in dev.lower(), dev[:3000]
    assert "0%" not in out["sourceText"].replace("100%", ""), out["sourceText"]

    # Overview: the rendered plug row and HA attributes agree with /devices
    # and the matrix cell.
    rendered = out["rendered"]
    assert len(rendered) == 1, rendered
    plug = rendered[0]
    assert plug["value"] == "0.00 W", plug
    assert plug["watts"] == 0.0, plug
    assert plug["identifiability"] == "identifiable", plug
    assert plug["status_text"] == "Directly measured", plug
    assert plug["versions_present"] is True, plug
    ha = out["ha"][PLUG]
    assert ha["status"] == "measured" and ha["identifiability"] == "identifiable", ha
    assert ha["point_w"] == 0.0 and ha["lower_w"] == 0.0 and ha["upper_w"] == 0.0, ha
    assert ha["topology_version_id"] == ACTIVE["topology_version_id"], ha
    assert ha["mapping_version_id"] == ACTIVE["mapping_version_id"], ha
    assert ha["model_version_id"] == ACTIVE["model_set_id"], ha
    top = out["topText"]
    assert "Direct measured" in top or "Directly measured" in top, top
    assert "0.00 W" in top, top
    assert "0.00 W" in out["overviewText"], out["overviewText"][:1200]
    assert "Not yet estimated" not in top, top
