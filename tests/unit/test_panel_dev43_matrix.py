"""dev.43 panel fixes — stamped reader/row drills (finding 4 / 239B) and the
neutral Debug revision notice (ben finding 7 / dev F5).

* ``GET /matrix/readers/{id}`` and ``GET /matrix/rows/{id}`` carry the fresh
  totals / cells with ``generated_at`` and ``versions``.  ``matrixReaderDrill``
  and ``matrixRowDrill`` take an optional detail third argument: with a
  detail matching the id they show its fresh values and a stamp note; without
  one (or with a mismatched id) they render exactly as before.
* The Matrix view fetches the matching detail when a reader/row drill opens
  (clicked or deep-linked), re-renders the card in place when it arrives, and
  leaves the local card untouched on a 404/error.  A response that arrives
  after the drill was closed or replaced never re-shows the host.
* Debug: a stored revision ahead of the live group revision reads as normal
  projection timing, never as an anomaly.

Everything executes the real shipped ES modules under node via
``tests.unit.panel_harness``.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from tests.unit.panel_harness import EVENT_DOM_SHIM, lit, node_path, run_esm

REPO_ROOT = Path(__file__).resolve().parents[2]
FIXTURE = REPO_ROOT / "tests" / "fixtures" / "matrix" / "hb17_payload.json"

_EXTRA_SHIM = r"""
if (!('hidden' in Node.prototype)) {
  Object.defineProperty(Node.prototype, 'hidden', {
    get() { return this._hidden === true; },
    set(v) { this._hidden = Boolean(v); },
    configurable: true,
  });
}
if (typeof Node.prototype.focus !== 'function') {
  Node.prototype.focus = function focus() { this._focused = true; };
}
"""

_SHIM = EVENT_DOM_SHIM + _EXTRA_SHIM

#: Same fetch double shape as test_panel_dev37_fixes.py; unmatched routes 404.
_FETCH = r"""
const __requests = [];
globalThis.__api = API;
globalThis.fetch = async (url, init) => {
  const path = String(url).replace(/^.*\/api\/v1/, '');
  __requests.push([(init && init.method) || 'GET', path]);
  const key = path.split('?')[0];
  const hit = (k) => Object.prototype.hasOwnProperty.call(globalThis.__api, k)
    && globalThis.__api[k] !== null;
  if (hit(key)) {
    const body = globalThis.__api[key];
    if (body && typeof body === 'object' && body.__delay_ms) {
      await new Promise((r) => setTimeout(r, body.__delay_ms));
      return { ok: true, status: 200, text: async () => JSON.stringify(body.body || {}) };
    }
    return { ok: true, status: 200, text: async () => JSON.stringify(body) };
  }
  return { ok: false, status: 404, text: async () => '{"error":"not_found"}' };
};
if (!document.querySelector) document.querySelector = () => null;
if (!document.querySelectorAll) document.querySelectorAll = () => [];
Node.prototype.scrollIntoView = function () {};
Node.prototype.focus = function () { globalThis.__active = this; };
Node.prototype.querySelectorAll = function () { return []; };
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


def _require_node() -> None:
    if not node_path():
        import pytest

        pytest.skip("node is not installed; the panel does not need it at runtime")


def _run(program: str) -> dict:
    _require_node()
    return run_esm(program, shim=_SHIM)


def _payload() -> dict:
    p = json.loads(FIXTURE.read_text(encoding="utf-8"))
    # Reader totals present for ct_main; add generated_at/versions on the list
    # so the "list values, not stamped detail" fallback is exercised honestly.
    p["generated_at"] = "2026-12-29T15:23:42.911989Z"
    p["versions"] = {
        "topology_version_id": "topo-1878",
        "mapping_version_id": "map-363",
        "model_set_id": "mset-e9154fe84743",
    }
    return p


def _reader_detail(reader_id: str = "ct_main") -> dict:
    return {
        "reader_id": reader_id,
        "scope": "Main panel",
        "topology_relations": [],
        "measured_w": 4321.0,
        "known_contrib_w": 3100.0,
        "known_contributions": [
            {"row_kind": "device", "row_id": "pd_tv", "estimated_power_w": 77.0,
             "measurement_status": "measured"},
        ],
        "residual_w": 1221.0,
        "unknown_w": 55.0,
        "generated_at": "2026-12-29T15:26:35.185215Z",
        "versions": {
            "topology_version_id": "topo-1878",
            "mapping_version_id": "map-363",
            "model_set_id": "mset-e9154fe84743",
        },
    }


def _row_detail(row_id: str = "pd_tv") -> dict:
    cell = {
        "row_kind": "device",
        "row_id": row_id,
        "reader_id": "ct_main",
        "mapping": {"observability": "direct", "relation_type": "direct_endpoint",
                    "mapping_status": "confirmed", "mapping_confidence": None,
                    "valid_from": "2026-12-29T12:00:00Z", "valid_until": None},
        "power": {"measurement_status": "measured", "estimated_power_w": 311.0,
                  "bounds": {"lower_w": 311.0, "upper_w": 311.0},
                  "standby_power_w": None, "operating_state": None,
                  "expected_profile_ref": None, "uncertainty_w": 0.0},
        "identifiability": "identifiable",
        "group_id": None,
        "event_association": {},
        "confidence": {},
        "provenance": {"sources_used": ["direct_reading"], "evidence_refs": [],
                       "topology_version_id": "topo-1878", "model_version_id": "mset-e9154fe84743",
                       "mapping_version_id": "map-363"},
        "visual": "directly_measured",
    }
    return {
        "row_id": row_id,
        "kind": "device",
        "label": "TV",
        "operating_state": None,
        "power_profile_ref": None,
        "observed_readers": ["ct_main", "ct_subpanel"],
        "mapping_history": [],
        "cells": [cell],
        "generated_at": "2026-12-29T15:26:26.962760Z",
        "versions": {
            "topology_version_id": "topo-1878",
            "mapping_version_id": "map-363",
            "model_set_id": "mset-e9154fe84743",
        },
    }


# --------------------------------------------------------------------------- #
# 1. Pure drill renders with and without a stamped detail.
# --------------------------------------------------------------------------- #


def test_reader_drill_with_detail_uses_fresh_totals_and_stamp() -> None:
    payload = _payload()
    detail = _reader_detail()
    out = _run(
        _WALK
        + "import { matrixReaderDrill } from './matrix-drill.js';\n"
        f"const p = {lit(payload)};\n"
        f"const d = {lit(detail)};\n"
        "const node = matrixReaderDrill(p, 'ct_main', d);\n"
        "const stamp = walk(node).find((n) => hasClass(n, 'matrix-drill-stamp'));\n"
        "console.log(JSON.stringify({ text: visibleText(node), all: node.textContent,\n"
        "  stamp: stamp ? stamp.textContent : null, title: stamp ? stamp.attrs.title : null }));\n"
    )
    text = out["text"]
    # Fresh stamped totals replace the stale list values (1,500 / 600 / 120).
    assert "4,321 W" in text and "3,100 W" in text and "1,221 W" in text and "55.0 W" in text, text
    assert "1,500 W" not in text and "600 W" not in text, text
    # Stamp note: absolute UTC + relative + short versions, full ISO in title.
    assert "Stamped 2026-12-29 15:26:35Z" in (out["stamp"] or ""), out["stamp"]
    assert "Topology v1878 / Mapping v363" in (out["stamp"] or ""), out["stamp"]
    assert "2026-12-29T15:26:35.185215Z" in (out["title"] or ""), out["title"]
    # Known contributions come from the detail, raw row ids stay hidden.
    assert "Known contributions" in out["all"]
    assert "pd_tv" not in text, text
    assert "77.0 W" in text and "Television" in text, text


def test_reader_drill_without_detail_is_unchanged() -> None:
    payload = _payload()
    out = _run(
        _WALK
        + "import { matrixReaderDrill } from './matrix-drill.js';\n"
        f"const p = {lit(payload)};\n"
        "const node = matrixReaderDrill(p, 'ct_main');\n"
        "const stamp = walk(node).find((n) => hasClass(n, 'matrix-drill-stamp'));\n"
        "console.log(JSON.stringify({ text: visibleText(node), stamp: Boolean(stamp) }));\n"
    )
    assert "1,500 W" in out["text"] and "600 W" in out["text"] and "120 W" in out["text"], out["text"]
    # dev.51 item 9: the drill header and the grid total header show the same
    # instant; with no detail the payload's own generated_at stamp is used.
    assert "Stamped 2026-12-29 15:23:42Z" in out["text"], out["text"]
    assert out["stamp"] is True, out


def test_reader_drill_ignores_mismatched_detail_id() -> None:
    payload = _payload()
    detail = _reader_detail("ct_other")
    out = _run(
        _WALK
        + "import { matrixReaderDrill } from './matrix-drill.js';\n"
        f"const p = {lit(payload)};\n"
        f"const d = {lit(detail)};\n"
        "const node = matrixReaderDrill(p, 'ct_main', d);\n"
        "const stamp = walk(node).find((n) => hasClass(n, 'matrix-drill-stamp'));\n"
        "console.log(JSON.stringify({ text: visibleText(node), stamp: Boolean(stamp) }));\n"
    )
    assert "1,500 W" in out["text"] and "4,321 W" not in out["text"], out["text"]
    # A mismatched detail is ignored; the payload list stamp is shown instead.
    assert out["stamp"] is True and "Stamped 2026-12-29 15:23:42Z" in out["text"], out
    assert "15:26:35Z" not in out["text"], out["text"]


def test_row_drill_with_detail_uses_detail_cells_and_stamp() -> None:
    payload = _payload()
    detail = _row_detail("pd_tv")
    out = _run(
        _WALK
        + "import { matrixRowDrill } from './matrix-drill.js';\n"
        f"const p = {lit(payload)};\n"
        f"const d = {lit(detail)};\n"
        "const node = matrixRowDrill(p, 'pd_tv', d);\n"
        "const stamp = walk(node).find((n) => hasClass(n, 'matrix-drill-stamp'));\n"
        "console.log(JSON.stringify({ text: visibleText(node), all: node.textContent,\n"
        "  stamp: stamp ? stamp.textContent : null }));\n"
    )
    text = out["text"]
    assert "Row drill-down" in text and "TV" in text, text
    assert "Directly measured" in text, text
    assert "Stamped 2026-12-29 15:26:26Z" in (out["stamp"] or ""), out["stamp"]
    assert "Topology v1878 / Mapping v363" in (out["stamp"] or ""), out["stamp"]
    # Observed reader from the detail not backed by a cell is still shown.
    assert "Subpanel A" in text, text
    # The detail label ("TV") is used for the row title instead of the list label.
    assert "Television" not in text, text


def test_row_drill_without_detail_or_mismatched_stays_local() -> None:
    payload = _payload()
    detail = _row_detail("pd_other")
    out = _run(
        _WALK
        + "import { matrixRowDrill } from './matrix-drill.js';\n"
        f"const p = {lit(payload)};\n"
        f"const d = {lit(detail)};\n"
        "const a = matrixRowDrill(p, 'pd_tv');\n"
        "const b = matrixRowDrill(p, 'pd_tv', d);\n"
        "const stamp = walk(b).find((n) => hasClass(n, 'matrix-drill-stamp'));\n"
        "console.log(JSON.stringify({ a: a.textContent, b: b.textContent, stamp: Boolean(stamp) }));\n"
    )
    assert "Stamped " not in out["a"] and "Subpanel A" not in out["a"], out["a"]
    assert "Stamped " not in out["b"] and "Subpanel A" not in out["b"], out["b"]
    assert out["stamp"] is False, out


# --------------------------------------------------------------------------- #
# 2. View-level: clicking / deep-linking fetches the stamped detail.
# --------------------------------------------------------------------------- #


def _view_program(api: dict, body: str) -> str:
    return (
        _WALK
        + _FETCH.replace("API", lit(api))
        + "import { state } from './core.js';\n"
        + "import { renderMatrix } from './view-matrix.js';\n"
        + "import { slots } from './slots.js';\n"
        + "slots.renderMatrix = renderMatrix;\n"
        + "slots.isHidden = () => false;\n"
        + "slots.topbarHeight = () => 0;\n"
        + "if (!Node.prototype.removeAttribute) Node.prototype.removeAttribute = function () {};\n"
        + "const root = document.createElement('div'); root.id = 'view'; document.body.append(root);\n"
        + "state.view = 'matrix'; location.hash = '#/matrix';\n"
        + "await renderMatrix(root, new AbortController().signal);\n"
        + body
    )


def _base_api(payload: dict | None = None) -> dict[str, Any]:
    return {
        "/matrix": payload if payload is not None else _payload(),
        "/devices": [],
        "/snapshot": {},
        "/status": {},
        "/health": {"status": "ok", "ha_connected": True},
    }


def test_clicking_reader_header_fetches_stamped_detail_and_replaces_card() -> None:
    api = _base_api()
    api["/matrix/readers/ct_main"] = _reader_detail()
    out = _run(_view_program(
        api,
        "const th = walk(root).find((n) => hasClass(n, 'matrix-hdr-clickable') && String(n.attrs['aria-label'] || '').includes('Main CT'));\n"
        "th._listeners.click[0]({ target: th });\n"
        "const host = () => walk(root).find((n) => n.id === 'matrix-drill-host');\n"
        "const before = visibleText(host());\n"
        "await new Promise((r) => setTimeout(r, 120));\n"
        "const h = host();\n"
        "const stamp = walk(h).find((n) => hasClass(n, 'matrix-drill-stamp'));\n"
        "const cards = walk(h).filter((n) => hasClass(n, 'card')).length;\n"
        "console.log(JSON.stringify({ before, after: visibleText(h), hidden: h.hidden, cards,\n"
        "  stamp: stamp ? stamp.textContent : null, requests: __requests.map((r) => r[1]) }));\n",
    ))
    assert "/matrix/readers/ct_main" in out["requests"], out["requests"]
    assert "1,500 W" in out["before"], out["before"]
    assert out["hidden"] is False
    assert out["cards"] == 1, out
    assert "4,321 W" in out["after"] and "1,500 W" not in out["after"], out["after"]
    assert "Stamped 2026-12-29 15:26:35Z" in (out["stamp"] or ""), out["stamp"]


def test_clicking_row_header_fetches_stamped_detail_and_replaces_card() -> None:
    api = _base_api()
    api["/matrix/rows/pd_tv"] = _row_detail()
    out = _run(_view_program(
        api,
        "const th = walk(root).find((n) => hasClass(n, 'matrix-row-clickable') && String(n.attrs['aria-label'] || '').includes('Television'));\n"
        "th._listeners.click[0]({ target: th });\n"
        "const host = () => walk(root).find((n) => n.id === 'matrix-drill-host');\n"
        "const before = visibleText(host());\n"
        "await new Promise((r) => setTimeout(r, 120));\n"
        "const h = host();\n"
        "const stamp = walk(h).find((n) => hasClass(n, 'matrix-drill-stamp'));\n"
        "console.log(JSON.stringify({ before, after: visibleText(h), hidden: h.hidden,\n"
        "  stamp: stamp ? stamp.textContent : null, requests: __requests.map((r) => r[1]) }));\n",
    ))
    assert "/matrix/rows/pd_tv" in out["requests"], out["requests"]
    assert out["hidden"] is False
    assert "Stamped 2026-12-29 15:26:26Z" in out["after"] and "Stamped " not in out["before"], (out["before"], out["after"])
    assert "Stamped 2026-12-29 15:26:26Z" in (out["stamp"] or ""), out["stamp"]


def test_reader_detail_404_leaves_local_card_without_error() -> None:
    api = _base_api()
    out = _run(_view_program(
        api,
        "const th = walk(root).find((n) => hasClass(n, 'matrix-hdr-clickable') && String(n.attrs['aria-label'] || '').includes('Main CT'));\n"
        "th._listeners.click[0]({ target: th });\n"
        "const host = () => walk(root).find((n) => n.id === 'matrix-drill-host');\n"
        "const before = visibleText(host());\n"
        "await new Promise((r) => setTimeout(r, 120));\n"
        "const h = host();\n"
        "console.log(JSON.stringify({ before, after: visibleText(h), hidden: h.hidden,\n"
        "  requests: __requests.map((r) => r[1]) }));\n",
    ))
    assert "/matrix/readers/ct_main" in out["requests"], out["requests"]
    assert out["hidden"] is False
    assert out["after"] == out["before"], (out["before"], out["after"])
    assert "1,500 W" in out["after"] and "4,321 W" not in out["after"], out["after"]
    # The 404 leaves the payload-stamped local card, never the detail stamp.
    assert "Stamped 2026-12-29 15:23:42Z" in out["after"] and "15:26:35Z" not in out["after"], out["after"]


def test_closing_before_detail_arrives_never_reshows_hidden_host() -> None:
    api = _base_api()
    api["/matrix/readers/ct_main"] = {"__delay_ms": 120, "body": _reader_detail()}
    out = _run(_view_program(
        api,
        "const th = walk(root).find((n) => hasClass(n, 'matrix-hdr-clickable') && String(n.attrs['aria-label'] || '').includes('Main CT'));\n"
        "th._listeners.click[0]({ target: th });\n"
        "const host = () => walk(root).find((n) => n.id === 'matrix-drill-host');\n"
        "host().hidden = true;\n"
        "await new Promise((r) => setTimeout(r, 220));\n"
        "const h = host();\n"
        "console.log(JSON.stringify({ hidden: h.hidden, text: h.textContent,\n"
        "  requests: __requests.map((r) => r[1]) }));\n",
    ))
    assert "/matrix/readers/ct_main" in out["requests"], out["requests"]
    assert out["hidden"] is True, out
    assert "4,321 W" not in out["text"] and "1,500 W" in out["text"], out["text"]


def test_deep_linked_reader_and_row_fetch_stamped_detail() -> None:
    api = _base_api()
    api["/matrix/readers/ct_main"] = _reader_detail()
    api["/matrix/rows/pd_tv"] = _row_detail()
    out = _run(_view_program(
        api,
        "const host = () => walk(root).find((n) => n.id === 'matrix-drill-host');\n"
        "location.hash = '#/matrix/readers/ct_main';\n"
        "state.matrix.drill = { kind: 'reader', readerId: 'ct_main' };\n"
        "root.children.length = 0;\n"
        "await renderMatrix(root, new AbortController().signal);\n"
        "await new Promise((r) => setTimeout(r, 120));\n"
        "const readerText = visibleText(host());\n"
        "const readerStamp = walk(host()).find((n) => hasClass(n, 'matrix-drill-stamp'));\n"
        "location.hash = '#/matrix/rows/pd_tv';\n"
        "state.matrix.drill = { kind: 'row', rowId: 'pd_tv' };\n"
        "root.children.length = 0;\n"
        "await renderMatrix(root, new AbortController().signal);\n"
        "await new Promise((r) => setTimeout(r, 120));\n"
        "const rowText = visibleText(host());\n"
        "const rowStamp = walk(host()).find((n) => hasClass(n, 'matrix-drill-stamp'));\n"
        "console.log(JSON.stringify({ readerText, rowText,\n"
        "  readerStamp: readerStamp ? readerStamp.textContent : null,\n"
        "  rowStamp: rowStamp ? rowStamp.textContent : null,\n"
        "  requests: __requests.map((r) => r[1]) }));\n",
    ))
    assert "/matrix/readers/ct_main" in out["requests"], out["requests"]
    assert "/matrix/rows/pd_tv" in out["requests"], out["requests"]
    assert "4,321 W" in out["readerText"] and "Stamped 2026-12-29 15:26:35Z" in (out["readerStamp"] or ""), out
    assert "Observed readers" in out["rowText"] and "Stamped 2026-12-29 15:26:26Z" in (out["rowStamp"] or ""), out


def test_detail_responds_only_when_drill_token_matches() -> None:
    """Click reader then row: the row drill wins and the reader detail is stale."""
    api = _base_api()
    api["/matrix/readers/ct_main"] = _reader_detail()
    api["/matrix/rows/pd_tv"] = _row_detail()
    out = _run(_view_program(
        api,
        "const rth = walk(root).find((n) => hasClass(n, 'matrix-hdr-clickable') && String(n.attrs['aria-label'] || '').includes('Main CT'));\n"
        "const dth = walk(root).find((n) => hasClass(n, 'matrix-row-clickable') && String(n.attrs['aria-label'] || '').includes('Television'));\n"
        "rth._listeners.click[0]({ target: rth });\n"
        "dth._listeners.click[0]({ target: dth });\n"
        "await new Promise((r) => setTimeout(r, 120));\n"
        "const h = walk(root).find((n) => n.id === 'matrix-drill-host');\n"
        "console.log(JSON.stringify({ text: visibleText(h), requests: __requests.map((r) => r[1]) }));\n",
    ))
    assert "/matrix/readers/ct_main" in out["requests"], out["requests"]
    assert "/matrix/rows/pd_tv" in out["requests"], out["requests"]
    assert "Stamped 2026-12-29 15:26:26Z" in out["text"], out["text"]
    assert "4,321 W" not in out["text"], out["text"]


# --------------------------------------------------------------------------- #
# 3. Debug revision notice: storedRev > liveRev reads as neutral timing.
# --------------------------------------------------------------------------- #


def test_debug_stored_revision_ahead_is_neutral_timing_notice() -> None:
    detail = {
        "group_id": "grp-x",
        "group_revision": 3,
        "status": "detected",
        "versions": {"topology_version_id": "topo-1", "mapping_version_id": "map-1",
                     "model_set_id": "mset-1"},
        "latest_group": {
            "group_id": "grp-x", "revision": 3, "status": "detected",
            "opened_at": "2026-12-29T15:59:00Z", "closed_at": None,
            "grouping_reasons": ["temporal_overlap"], "sub_events": [], "reader_deltas": [],
        },
        "revisions": [
            {"group_id": "grp-x", "revision": i, "status": st,
             "opened_at": "2026-12-29T15:59:00Z", "closed_at": None,
             "sub_events": [], "reader_deltas": [], "grouping_reasons": []}
            for i, st in ((1, "detected"), (2, "detected"), (3, "detected"))
        ],
        "records": [{
            "record_id": "rec-4", "event_group_id": "grp-x",
            "interpretation_revision": 4, "previous_record_id": "rec-3",
            "reason": "initial", "created_at": "2026-12-29T16:00:00Z",
            "result": {
                "result_id": "res-4", "event_group_id": "grp-x",
                "event_group_revision": 4, "status": "confirmed",
                "computed_at": "2026-12-29T16:00:01Z",
                "versions": {"topology_version_id": "topo-1", "mapping_version_id": "map-1",
                             "model_set_id": "mset-1"},
                "device_estimates": [], "group_estimates": [], "unknown_estimates": [],
                "residual_w_by_reader": {},
            },
        }],
        "event_evidence": [], "ha_events": [], "members": [],
    }
    api = {
        "/events": [{"group_id": "grp-x", "revision": 3, "status": "detected",
                     "opened_at": "2026-12-29T15:59:00Z", "closed_at": None,
                     "sub_events": [], "reader_deltas": []}],
        "/events/grp-x": detail,
        "/runtime-metrics": {},
        "/health": {"status": "ok", "engine_version": "0.3.0-dev.43"},
        "/samples": {"samples": [], "count": 0},
        "/matrix": {"rows": [], "columns": [], "cells": []},
        "/endpoints": {"endpoints": []},
        "/snapshot": {},
    }
    program = (
        _WALK
        + _FETCH.replace("API", lit(api))
        + "import { state } from './core.js';\n"
        + "import { renderDebug } from './view-debug.js';\n"
        + "state.matrix.showRawIds = false; state.matrix.debug = false;\n"
        + "const root = document.createElement('div'); document.body.append(root);\n"
        + "await renderDebug(root, new AbortController().signal);\n"
        + "console.log(JSON.stringify({ visible: visibleText(root) }));\n"
    )
    out = _run(program)
    text = out["visible"]
    assert "The newest stored record was computed for group revision 4 (Confirmed) — the current live group revision is 3." in text, text[:2500]
    assert "the group projection has not yet caught up with the stored interpretation." not in text, text[:2500]
    assert "ahead" not in text.lower(), text[:2500]
    assert "a stored record can lag the live group revision" in text, text[:2500]
