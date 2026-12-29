"""Item 182 panel surface: the v3 interpretation chain and its Debug deep link.

The engine's ``GET /devices/{id}/records`` now serves the v3
``event_inference_records`` chain instead of the empty legacy table.  These
tests execute the real panel modules under node and pin:

* the Mapping & model history table shows each v3 record's record status,
  estimate status (kept distinct from the record status), point power (null
  stays an em dash, never 0 W), interpretation revision, created time and a
  clickable event-group link (``#/debug?group=<id>``);
* raw record/group ids stay out of visible text and wrapper titles while Raw
  IDs is off, while the hidden ``.raw-id`` spans still carry them in the DOM;
* a minimal record row (only ``record_id``/``reason``/``created_at``) still
  renders every heading with em dashes;
* the router parses ``#/debug?group=<id>`` without changing the pinned plain
  ``#/debug`` shape, and Debug selects the linked group once; a plain
  ``#/debug`` keeps the newest-first selection.
"""

from __future__ import annotations

import re

import pytest

from tests.unit.panel_harness import EVENT_DOM_SHIM, lit, node_path, run_esm

_RAW_ID_PATTERN = r"(refoss_|plug_[0-9a-f]|dev_auto_|pd_from_ha_|mdl-|mset-|topo-|map-|hae-)"

_HIDDEN_PATCH = r"""
if (!('hidden' in Node.prototype)) {
  Object.defineProperty(Node.prototype, 'hidden', {
    get() { return this._hidden === true; },
    set(v) { this._hidden = Boolean(v); },
    configurable: true,
  });
}
"""

_WALK = r"""
const walk = (n, out = []) => { if (!n) return out; out.push(n); for (const c of n.children || []) if (c instanceof Node) walk(c, out); return out; };
const hasClass = (n, cls) => String((n && n.className) || '').split(/\s+/).includes(cls);
const hiddenOf = (n) => Boolean(n && (n.hidden === true || (n.attrs && n.attrs.hidden !== undefined)));
const visibleText = (root) => {
  const parts = [];
  const rec = (n) => {
    if (!(n instanceof Node)) return;
    if (hiddenOf(n)) return;
    if (n._text) parts.push(String(n._text));
    for (const c of n.children || []) { if (c instanceof Node) rec(c); else parts.push(String(c)); }
  };
  rec(root);
  return parts.join(' ').replace(/\s+/g, ' ').trim();
};
"""


def _require_node() -> None:
    if not node_path():
        pytest.skip("node is not installed; the panel does not need it at runtime")


def _v3_records() -> list[dict]:
    """Two realistic v3 chain entries as the engine now serves them."""
    return [
        {
            "record_id": "rec-a1b2c3d4e5f6",
            "event_group_id": "grp-row-02",
            "interpretation_revision": 2,
            "previous_record_id": "rec-000000000001",
            "reason": "late_data",
            "created_at": "2026-12-28T10:00:00Z",
            "status": "revised",
            "record_status": "revised",
            "result_status": "revised",
            "point_w": 42.5,
            "estimate_status": "estimated",
            "identifiability": "identifiable",
            "method": "joint_delta",
            "bounds": {"lower_w": 0.0, "upper_w": 100.0, "basis": "non_negativity"},
            "confidence": {"measurement_quality": 0.9},
            "unavailable_reason": None,
            "versions": {
                "topology_version_id": "topo-1",
                "mapping_version_id": "map-1",
                "model_set_id": "mset-1",
            },
            "updated_at": "2026-12-28T10:00:01Z",
            "estimate": {
                "subject_kind": "device",
                "subject_id": "dev_auto_bathroom_toilet_pot_lights",
                "point_w": 42.5,
                "status": "estimated",
            },
            "device_estimates": [
                {
                    "subject_kind": "device",
                    "subject_id": "dev_auto_bathroom_toilet_pot_lights",
                    "point_w": 42.5,
                    "status": "estimated",
                }
            ],
            "device_id": "dev_auto_bathroom_toilet_pot_lights",
            "timestamp": "2026-12-28T10:00:00Z",
            "revision": 2,
            "power_w": 42.5,
            "previous_power_w": None,
            "confidence_json": "{\"measurement_quality\": 0.9}",
        },
        {
            "record_id": "rec-a1b2c3d4e5f7",
            "event_group_id": "grp-row-03",
            "interpretation_revision": 3,
            "previous_record_id": "rec-a1b2c3d4e5f6",
            "reason": "late_data",
            "created_at": "2026-12-28T10:05:00Z",
            "status": "confirmed",
            "record_status": "confirmed",
            "result_status": "confirmed",
            "point_w": None,
            "estimate_status": "unknown",
            "identifiability": "non_identifiable",
            "method": "none",
            "bounds": {"lower_w": None, "upper_w": 100.0, "basis": "non_negativity"},
            "confidence": {},
            "unavailable_reason": "group_not_identifiable",
            "versions": None,
            "updated_at": "2026-12-28T10:05:01Z",
            "estimate": {
                "subject_kind": "device",
                "subject_id": "dev_auto_bathroom_toilet_pot_lights",
                "point_w": None,
                "status": "unknown",
            },
            "device_estimates": [
                {
                    "subject_kind": "device",
                    "subject_id": "dev_auto_bathroom_toilet_pot_lights",
                    "point_w": None,
                    "status": "unknown",
                }
            ],
            "device_id": "dev_auto_bathroom_toilet_pot_lights",
            "timestamp": "2026-12-28T10:05:00Z",
            "revision": 3,
            "power_w": None,
            "previous_power_w": 42.5,
            "confidence_json": "{}",
        },
    ]


def _render_history(records: list[dict], *, show_raw: bool = False) -> dict:
    _require_node()
    program = (
        _WALK
        + "import { state } from './core.js';\n"
        + "import { v3HistoryCard } from './view-devices.js';\n"
        + f"const records = {lit(records)};\n"
        + "state.matrix.showRawIds = " + ("true" if show_raw else "false") + ";\n"
        + "const node = v3HistoryCard({ records, observed_by: [], models: [] }, null);\n"
        + "const tables = walk(node).filter((n) => n.tagName === 'table');\n"
        + "const rows = walk(node).filter((n) => n.tagName === 'tr' && (n.children || []).some((c) => c.tagName === 'td'));\n"
        + "const attrs = walk(node)\n"
        + "  .filter((n) => n.attrs && (n.attrs.title !== undefined || n.attrs['aria-label'] !== undefined))\n"
        + "  .map((n) => ({ cls: String(n.className || ''), title: n.attrs.title === undefined ? null : String(n.attrs.title), aria: n.attrs['aria-label'] === undefined ? null : String(n.attrs['aria-label']) }));\n"
        + "console.log(JSON.stringify({\n"
        + "  visible: visibleText(node),\n"
        + "  allText: node.textContent,\n"
        + "  tables: tables.map((t) => ({\n"
        + "    headings: walk(t).filter((n) => n.tagName === 'th').map((n) => n.textContent),\n"
        + "    cells: walk(t).filter((n) => n.tagName === 'td').map((n) => ({ label: (n.attrs && n.attrs['data-label']) || '', text: n.textContent })),\n"
        + "  })),\n"
        + "  rows: rows.map((tr) => tr.children.map((c) => c.textContent)),\n"
        + "  links: walk(node).filter((n) => n.tagName === 'a').map((n) => ({ href: (n.attrs && n.attrs.href) || n.href || '', text: n.textContent })),\n"
        + "  spans: walk(node).filter((n) => hasClass(n, 'raw-id')).map((n) => ({ text: n.textContent, hidden: hiddenOf(n), title: (n.attrs && n.attrs.title) || '' })),\n"
        + "  attrs,\n"
        + "}));\n"
    )
    return run_esm(program, shim=EVENT_DOM_SHIM + _HIDDEN_PATCH)


def test_v3_history_card_renders_chain_status_power_revision_and_group_link() -> None:
    out = _render_history(_v3_records())
    tables = out["tables"]
    assert len(tables) == 1, tables
    headings = tables[0]["headings"]
    assert headings == [
        "Record",
        "Reason",
        "Record status",
        "Estimate status",
        "Power",
        "Revision",
        "When",
        "Event group",
    ], headings
    # Every cell's data-label comes from the matching heading (phone layout).
    for cell in tables[0]["cells"]:
        assert cell["label"] in headings, cell
    rows = out["rows"]
    assert len(rows) == 2, rows
    first, second = rows
    # The chain is served oldest-first; the panel shows the newest row first.
    assert first[1] == "Late Data", first
    assert first[2] == "Confirmed", first
    assert first[3] == "Unknown", first
    # Absent point power stays an em dash, never 0 W.
    assert first[4] == "—", first
    assert first[5] == "Rev 3", first
    assert first[6] and first[6] != "—", first
    # Record status and estimate status stay separate columns.
    assert second[1] == "Late Data", second
    assert second[2] == "Revised", second
    assert second[3] == "Estimated", second
    assert second[4] == "42.5 W", second
    assert second[5] == "Rev 2", second
    # Both event groups link to the Debug trace deep link.
    links = out["links"]
    hrefs = [link["href"] for link in links]
    assert "#/debug?group=grp-row-02" in hrefs, links
    assert "#/debug?group=grp-row-03" in hrefs, links
    # Raw ids are not visible text while Raw IDs is off; the hidden spans hold them.
    visible = out["visible"]
    for raw in ("rec-a1b2c3d4e5f6", "grp-row-02", "grp-row-03"):
        assert raw not in visible, (raw, visible[:500])
    spans = out["spans"]
    assert any(s["text"] == "grp-row-02" for s in spans), spans
    assert any(s["text"] == "rec-a1b2c3d4e5f6" for s in spans), spans
    assert all(s["hidden"] for s in spans), spans
    # Wrapper titles contain no raw engine ids while Raw IDs is off.
    for attr in out["attrs"]:
        for value in (attr["title"], attr["aria"]):
            if value:
                assert not re.search(_RAW_ID_PATTERN, value), attr
                assert "grp-row-" not in value and "rec-a1b2" not in value, attr


def test_v3_history_raw_ids_on_reveals_record_and_group_ids() -> None:
    out = _render_history(_v3_records(), show_raw=True)
    spans = out["spans"]
    assert spans and all(s["hidden"] is False for s in spans), spans
    titles = [a["title"] for a in out["attrs"] if a["title"]]
    assert any("grp-row-02" in t for t in titles), titles
    assert any("rec-a1b2c3d4e5f6" in t for t in titles), titles
    # The raw ids live in title only once Raw IDs is on; the link href is unchanged.
    assert any(link["href"] == "#/debug?group=grp-row-02" for link in out["links"])


def test_v3_history_minimal_record_renders_dashes_and_keeps_reason_label() -> None:
    records = [{"record_id": "rec-1", "reason": "confirmed", "created_at": "2026-12-27T17:00:00Z"}]
    out = _render_history(records)
    headings = out["tables"][0]["headings"]
    assert headings == [
        "Record",
        "Reason",
        "Record status",
        "Estimate status",
        "Power",
        "Revision",
        "When",
        "Event group",
    ], headings
    row = out["rows"][0]
    assert row[1] == "Confirmed", row
    # Every absent v3 column renders an em dash.
    assert row[2] == "—", row
    assert row[3] == "—", row
    assert row[4] == "—", row
    assert row[5] == "—", row
    assert row[7] == "—", row
    assert "0 W" not in out["visible"]


# --------------------------------------------------------------------------- #
# Debug deep link
# --------------------------------------------------------------------------- #


_ROUTER_SHIM = EVENT_DOM_SHIM + _HIDDEN_PATCH + r"""
globalThis.window = globalThis;
globalThis.window.scrollTo = () => {};
globalThis.window.innerHeight = 800;
document.querySelector = () => null;
document.querySelectorAll = () => [];
if (!Node.prototype.removeAttribute) Node.prototype.removeAttribute = function () {};
Node.prototype.querySelector = function () { return null; };
Node.prototype.querySelectorAll = function () { return []; };
const _root = document.createElement('div');
_root.id = 'view';
document.body.append(_root);
"""


def test_debug_group_query_is_parsed_and_plain_debug_shape_is_unchanged() -> None:
    _require_node()
    program = (
        "import { parseHash } from './core.js';\n"
        "const out = {};\n"
        "for (const hash of ['#/debug', '#/debug?group=grp-row-02', '#/debug?group=grp%20row%2F02', '#/debug?group=', '#/debug?topic=x', '#/matrix?group=grp-row-02', '#/overview?group=x']) {\n"
        "  globalThis.location.hash = hash;\n"
        "  out[hash] = parseHash();\n"
        "}\n"
        "console.log(JSON.stringify(out));\n"
    )
    res = run_esm(program, shim=EVENT_DOM_SHIM)
    assert res["#/debug"] == {"view": "debug", "deviceId": None}
    assert res["#/debug?group=grp-row-02"] == {
        "view": "debug",
        "deviceId": None,
        "group": "grp-row-02",
    }
    assert res["#/debug?group=grp%20row%2F02"]["group"] == "grp row/02"
    assert "group" not in res["#/debug?group="], res["#/debug?group="]
    assert "group" not in res["#/debug?topic=x"], res["#/debug?topic=x"]
    assert res["#/matrix?group=grp-row-02"] == {"view": "matrix", "deviceId": None}
    assert res["#/overview?group=x"] == {"view": "overview", "deviceId": None}


def test_apply_route_sets_and_clears_debug_group() -> None:
    _require_node()
    program = (
        "import { applyRoute, state } from './core.js';\n"
        "import { slots } from './slots.js';\n"
        "slots.renderOverview = async () => {};\n"
        "slots.renderDebug = async () => {};\n"
        "slots.renderHelp = async () => {};\n"
        "slots.renderDevices = async () => {};\n"
        "const go = async (hash) => {\n"
        "  globalThis.location.hash = hash;\n"
        "  applyRoute();\n"
        "  await new Promise((r) => setTimeout(r, 10));\n"
        "  return { view: state.view, debugGroup: state.debugGroup };\n"
        "};\n"
        "const out = {};\n"
        "out.linked = await go('#/debug?group=grp-row-02');\n"
        "out.plain = await go('#/debug');\n"
        "out.other = await go('#/overview?group=grp-row-02');\n"
        "out.linkedAgain = await go('#/debug?group=grp-row-03');\n"
        "console.log(JSON.stringify(out));\n"
    )
    out = run_esm(program, shim=_ROUTER_SHIM)
    assert out["linked"] == {"view": "debug", "debugGroup": "grp-row-02"}, out
    assert out["plain"] == {"view": "debug", "debugGroup": None}, out
    assert out["other"] == {"view": "overview", "debugGroup": None}, out
    assert out["linkedAgain"] == {"view": "debug", "debugGroup": "grp-row-03"}, out


def _debug_api() -> dict:
    def group(gid: str, revision: int, marker: str) -> dict:
        return {
            "group_id": gid,
            "revision": revision,
            "status": "confirmed",
            "opened_at": "2026-12-28T10:00:00Z",
            "closed_at": "2026-12-28T10:00:30Z",
            "sub_events": [],
            "reader_deltas": [],
            "grouping_reasons": [marker],
        }

    def detail(gid: str, marker: str) -> dict:
        latest = group(gid, 1, marker)
        return {
            "group_id": gid,
            "group_revision": 1,
            "status": "confirmed",
            "versions": {
                "topology_version_id": "topo-1",
                "mapping_version_id": "map-1",
                "model_set_id": "mset-1",
            },
            "latest_group": latest,
            "revisions": [latest],
            "records": [],
            "event_evidence": [],
            "ha_events": [],
            "members": [],
        }

    return {
        "/events": [
            group("grp-row-00", 1, "newest-group-marker"),
            group("grp-row-01", 1, "middle-group-marker"),
            group("grp-row-02", 1, "linked-group-marker"),
        ],
        "/events/grp-row-00": detail("grp-row-00", "newest-group-marker"),
        "/events/grp-row-01": detail("grp-row-01", "middle-group-marker"),
        "/events/grp-row-02": detail("grp-row-02", "linked-group-marker"),
        "/runtime-metrics": {},
        "/health": {"status": "ok", "engine_version": "0.4.0", "contract_version": "4.4.0", "details": {}},
        "/matrix": {"rows": [], "columns": [], "cells": []},
        "/endpoints": {"endpoints": []},
        "/snapshot": {},
        "/samples": {"samples": [], "count": 0},
    }


_DEBUG_FETCH = r"""
const __requests = [];
globalThis.__api = API;
globalThis.fetch = async (url) => {
  const path = String(url).replace(/^.*\/api\/v1/, '');
  __requests.push(path);
  const key = path.split('?')[0];
  if (key in globalThis.__api) {
    return { ok: true, status: 200, text: async () => JSON.stringify(globalThis.__api[key]) };
  }
  return { ok: false, status: 404, text: async () => '{"error":"not_found"}' };
};
document.querySelector = () => null;
document.querySelectorAll = () => [];
if (!document.getElementById) document.getElementById = () => null;
Node.prototype.scrollIntoView = function () {};
Node.prototype.focus = function () {};
Node.prototype.querySelectorAll = function () { return []; };
"""


def _render_debug(debug_group: str | None) -> dict:
    _require_node()
    api = _debug_api()
    program = (
        _DEBUG_FETCH.replace("API", lit(api))
        + "import { state } from './core.js';\n"
        + "import { renderDebug } from './view-debug.js';\n"
        + f"state.debugGroup = {lit(debug_group)};\n"
        + "state.matrix.showRawIds = false;\n"
        + "const root = document.createElement('div'); document.body.append(root);\n"
        + "await renderDebug(root, new AbortController().signal);\n"
        + "console.log(JSON.stringify({ text: root.textContent, requests: __requests.slice() }));\n"
    )
    return run_esm(program, shim=EVENT_DOM_SHIM + _HIDDEN_PATCH)


def test_debug_deep_link_selects_the_linked_group_over_the_newest() -> None:
    out = _render_debug("grp-row-02")
    assert "/events/grp-row-02" in out["requests"], out["requests"]
    assert "/events/grp-row-00" not in out["requests"], out["requests"]
    assert "linked-group-marker" in out["text"], out["text"][:1500]
    assert "newest-group-marker" not in out["text"], out["text"][:1500]


def test_plain_debug_still_selects_the_newest_group() -> None:
    out = _render_debug(None)
    assert "/events/grp-row-00" in out["requests"], out["requests"]
    assert "/events/grp-row-02" not in out["requests"], out["requests"]
    assert "newest-group-marker" in out["text"], out["text"][:1500]
