"""dev.33 panel fixes I1–I5.

Executes the real shipped ES modules under node through ``panel_harness``:

* I1 — Overview residual tile keeps its value/unit/hint through the 8 s poll
  when ``unknown_w`` is null (and keeps 6.06 W when numeric, and the legacy
  shape unchanged); both null stays an em dash with no unit.
* I2 — Debug "Recorded group members" never shows a raw ``evd-`` id (or any
  raw token) while Raw IDs is off; Raw IDs on still reveals it.
* I3 — every in-page Refresh / Re-evaluate button repaints with
  ``render({ keepScroll: true })``; route changes still reset the scroll.
* I4 — the residual-decomposition disclosure never repeats the top rows.
* I5 — Matrix row and reader drills return focus to the invoking header on
  Close/Escape (and deep-link Escape focuses the matching header or the
  Matrix heading, never BODY).
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from tests.unit.panel_harness import EVENT_DOM_SHIM, lit, node_path, run_esm

REPO_ROOT = Path(__file__).resolve().parents[2]
UI_DIR = REPO_ROOT / "addon" / "ui"
DEV30_DIR = REPO_ROOT / "tests" / "fixtures" / "v3_live_dev30_2026-12-27"

LIVE_RECON = {
    "main_w": 20267.721,
    "identified_w": 0.0,
    "group_w": 0.0,
    "unknown_w": None,
    "residual_w": 20258.328,
    "export_w": None,
    "meter_spread_w": None,
}

NUMERIC_RECON = {
    "main_w": 15040.198,
    "identified_w": 0.0,
    "group_w": 0.0,
    "unknown_w": 6.057962137736632,
    "residual_w": 14516.475,
    "export_w": None,
    "meter_spread_w": None,
}

LEGACY_RECON = {
    "main_power_w": 1500.0,
    "accounted_fraction": 0.6,
    "unknown_residual_w": 600.0,
    "direct_measured_w": 400.0,
    "inferred_w": 300.0,
    "model_estimated_w": 150.0,
    "configured_prior_w": 50.0,
    "reconciliation_error_w": 5.0,
}

RAW_ID_RE = r"refoss_|plug_?[0-9a-f]{6,}|pd_from_ha_|dev_auto_|mdl-|mset-|topo-\d|map-\d|hae-|evd-|vec_\d"


def _require_node() -> None:
    if not node_path():
        pytest.skip("node is not installed; the panel does not need it at runtime")


def _load(name: str):
    return json.loads((DEV30_DIR / f"{name}.json").read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def dev30() -> dict:
    names = ("health", "status", "snapshot", "devices", "matrix", "endpoints",
             "residuals", "quality", "diagnostics", "topology_tree",
             "topology_v3", "topology_versions")
    return {name: _load(name) for name in names}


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
    if (!n) return;
    if (n instanceof Node) {
      if (hiddenOf(n)) return;
      for (const c of n.children || []) {
        if (c instanceof Node) rec(c); else parts.push(String(c));
      }
      if (n._text && !(n.children || []).length) parts.push(String(n._text));
    } else { parts.push(String(n)); }
  };
  rec(root);
  return parts.join(' ').replace(/\s+/g, ' ').trim();
};
const statsOf = (root) => walk(root).filter((n) => hasClass(n, 'stat')).map((c) => {
  const kids = c.children || [];
  const label = (kids.find((n) => hasClass(n, 'stat-label')) || {}).textContent || '';
  const val = kids.find((n) => hasClass(n, 'stat-value')) || { children: [] };
  const units = (val.children || []).filter((n) => hasClass(n, 'unit')).map((n) => n.textContent);
  const value = (val._text || '') + (val.children || []).filter((n) => typeof n === 'string' || !hasClass(n, 'unit'))
    .map((n) => (typeof n === 'string' ? n : n.textContent)).join('');
  const hint = (kids.find((n) => hasClass(n, 'stat-hint')) || {}).textContent || '';
  return { label, value, units, hint };
});
"""

_TILE_SHIM = EVENT_DOM_SHIM + r"""
if (!('hidden' in Node.prototype)) {
  Object.defineProperty(Node.prototype, 'hidden', {
    get() { return this._hidden === true; },
    set(v) { this._hidden = Boolean(v); },
    configurable: true,
  });
}
Node.prototype.removeAttribute = function () {};
Node.prototype.setAttribute = function (k, v) { this.attrs[k] = String(v); if (k === 'id') this.id = String(v); };
const _origGet = document.getElementById.bind(document);
document.getElementById = (id) => _origGet(id) || null;
if (!document.querySelector) document.querySelector = () => null;
if (!document.querySelectorAll) document.querySelectorAll = () => [];
const __matches = (n, part) => {
  if (!(n instanceof Node)) return false;
  const cls = part.startsWith('.') ? part.slice(1) : null;
  if (cls && !cls.includes('.')) return hasClass(n, cls);
  if (cls) return cls.split('.').every((c) => hasClass(n, c));
  return String(n.tagName || '').toLowerCase() === String(part).toLowerCase();
};
const __findAll = (node, parts, out) => {
  for (const c of node.children || []) {
    if (!(c instanceof Node)) continue;
    if (__matches(c, parts[0])) {
      if (parts.length === 1) out.push(c);
      else __findAll(c, parts.slice(1), out);
    } else {
      __findAll(c, parts, out);
    }
  }
  return out;
};
Node.prototype.querySelector = function (sel) {
  return __findAll(this, String(sel).trim().split(/\s+/), [])[0] || null;
};
Node.prototype.querySelectorAll = function (sel) {
  return __findAll(this, String(sel).trim().split(/\s+/), []);
};
"""


def _tile_walk(recon: dict, snapshot: dict | None = None) -> dict:
    """Render ``overviewStats`` then run the 8 s ``updateOverviewLive`` poll on it."""
    _require_node()
    health = {"status": "ok", "engine_version": "0.3.0-dev.33",
              "details": {"topology": {"status": "structural"}}}
    snap = snapshot if snapshot is not None else {
        "reconciliation": recon, "system_quality": {"overall_score": 0.96},
    }
    program = (
        _WALK
        + "import { overviewStats } from './view-overview.js';\n"
        + "import { state, updateOverviewLive } from './core.js';\n"
        + f"const health = {lit(health)};\n"
        + f"const snap = {lit(snap)};\n"
        + f"const recon = {lit(recon)};\n"
        + "const statsNode = overviewStats(health, null, recon, snap);\n"
        + "const before = statsOf(statsNode);\n"
        + "// Paint it into a #view root so the live poll updates the real nodes.\n"
        + "const root = document.createElement('div'); root.id = 'view'; document.body.append(root);\n"
        + "root.append(statsNode);\n"
        + "state.view = 'overview';\n"
        + "updateOverviewLive(health, null, snap, []);\n"
        + "const after = statsOf(root);\n"
        + "// A second tick with changed live values must keep the tile honest too.\n"
        + "const changed = { ...snap, reconciliation: { ...(snap.reconciliation || (snap.count ? {} : recon)), residual_w: 19000.5 } };\n"
        + "if (recon.main_power_w !== undefined) {\n"
        + "  changed.reconciliation = { ...recon, unknown_residual_w: 610 };\n"
        + "}\n"
        + "updateOverviewLive(health, null, changed, []);\n"
        + "const again = statsOf(root);\n"
        + "console.log(JSON.stringify({ before, after, again }));\n"
    )
    return run_esm(program, shim=_TILE_SHIM)


# --------------------------------------------------------------------------- #
# I1 — Overview residual tile survives the poll for every reconciliation shape
# --------------------------------------------------------------------------- #


def test_i1_null_unknown_w_tile_keeps_measured_residual_and_w_after_poll() -> None:
    out = _tile_walk(LIVE_RECON)
    for phase in ("before", "after"):
        tile = out[phase][2]
        assert tile["label"] == "Measured residual", (phase, tile)
        assert tile["value"] == "20,258", (phase, tile)
        assert tile["units"] == ["W"], (phase, tile)
        assert tile["hint"] == (
            "Not yet attributed to any device; no numeric unknown load is published right now, "
            "so it is not split into unknown loads (100.0% of mains)."
        ), (phase, tile)
        assert "Not yet known" not in tile["value"] + tile["hint"], (phase, tile)
    again = out["again"][2]
    assert again["value"] == "19,001" and again["units"] == ["W"], again
    assert "93.7% of mains" in again["hint"], again


def test_i1_numeric_unknown_w_tile_keeps_unknown_loads_value_unit_and_hint_after_poll() -> None:
    out = _tile_walk(NUMERIC_RECON)
    for phase in ("before", "after"):
        tile = out[phase][2]
        assert tile["label"] == "Unknown loads", (phase, tile)
        assert tile["value"] == "6.06", (phase, tile)
        assert tile["units"] == ["W"], (phase, tile)
        assert "Measured residual 14,516 W (96.5% of mains)" in tile["hint"], (phase, tile)
        assert "not yet attributed" in tile["hint"].lower(), (phase, tile)
    again = out["again"][2]
    assert again["label"] == "Unknown loads" and again["value"] == "6.06", again
    assert again["units"] == ["W"], again


def test_i1_both_null_tile_is_em_dash_no_unit_and_no_contradictory_hint() -> None:
    recon = {**LIVE_RECON, "residual_w": None}
    out = _tile_walk(recon)
    for phase in ("before", "after"):
        tile = out[phase][2]
        assert tile["label"] == "Measured residual", (phase, tile)
        assert tile["value"] == "—", (phase, tile)
        assert tile["units"] == [], (phase, tile)
        assert tile["hint"] == "Not yet attributed to any device; no numeric unknown load is published right now.", (phase, tile)
        assert "mains" not in tile["hint"], (phase, tile)


def test_i1_legacy_unknown_residual_keeps_its_wording_through_poll() -> None:
    out = _tile_walk(LEGACY_RECON, snapshot={"reconciliation": LEGACY_RECON})
    for phase in ("before", "after"):
        tile = out[phase][2]
        assert tile["label"] == "Unknown residual", (phase, tile)
        assert tile["value"] == "600", (phase, tile)
        assert tile["units"] == ["W"], (phase, tile)
        assert tile["hint"] == "Never redistributed", (phase, tile)
    assert out["again"][2]["value"] == "610", out["again"][2]


# --------------------------------------------------------------------------- #
# I2 — Debug "Recorded group members" never shows a raw id while Raw IDs is off
# --------------------------------------------------------------------------- #

_DEBUG_FETCH = r"""
const __requests = [];
globalThis.__api = {};
globalThis.__state = null;
globalThis.fetch = async (url, init) => {
  const method = (init && init.method) || 'GET';
  const path = String(url).replace(/^.*\/api\/v1/, '');
  __requests.push([method, path]);
  const key = path.split('?')[0];
  if (method === 'GET' && key in globalThis.__api) {
    const body = JSON.stringify(globalThis.__api[key]);
    return { ok: true, status: 200, text: async () => body };
  }
  return { ok: false, status: 404, text: async () => '{"error":"not_found"}' };
};
"""

_DEBUG_WALK = r"""
const walk = (n, out = []) => {
  if (!(n instanceof Node)) return out;
  out.push(n);
  for (const c of n.children || []) if (c instanceof Node) walk(c, out);
  return out;
};
const hasClass = (n, cls) => String((n && n.className) || '').split(/\s+/).includes(cls);
const isHidden = (n) => {
  for (let p = n; p instanceof Node; p = p._parent) {
    if (p.hidden === true || (p.attrs && p.attrs.hidden !== undefined)) return true;
  }
  return false;
};
const visibleTextOf = (root) => {
  const parts = [];
  const rec = (n) => {
    if (!(n instanceof Node)) return;
    if (isHidden(n)) return;
    if (n._text) parts.push(String(n._text));
    for (const c of n.children || []) {
      if (c instanceof Node) rec(c); else parts.push(String(c));
    }
  };
  rec(root);
  return parts.join(' ').replace(/\s+/g, ' ').trim();
};
const fullTextOf = (n) => String(n.textContent || '');
const rawTokens = (s) => {
  const re = /refoss_|plug_?[0-9a-f]{6,}|pd_from_ha_|dev_auto_|mdl-|mset-|topo-\d|map-\d|hae-|evd-|vec_\d/g;
  return (String(s || '').match(re) || []);
};
const hiddenRawText = (root) => walk(root)
  .filter((n) => hasClass(n, 'raw-id') && isHidden(n))
  .map((n) => fullTextOf(n)).join('|');
const visibleAttrHits = (root) => {
  const hits = [];
  for (const n of walk(root)) {
    if (isHidden(n)) continue;
    for (const k of ['title', 'aria-label']) {
      const v = n.attrs ? n.attrs[k] : undefined;
      if (v && rawTokens(v).length) hits.push([k, v]);
    }
    for (const [k, v] of Object.entries(n.dataset || {})) {
      if (rawTokens(v).length) hits.push(['data-' + k, v]);
    }
  }
  return hits;
};
const findTable = (root, headingText) => {
  for (const n of walk(root)) {
    if (String(n.tagName || '').toLowerCase() === 'h3' && fullTextOf(n).trim() === headingText) {
      let p = n._parent;
      while (p && !hasClass(p, 'card')) p = p._parent;
      return p || null;
    }
  }
  return null;
};
const findSectionHeading = (root, headingText) => {
  for (const n of walk(root)) {
    if (String(n.tagName || '').toLowerCase() === 'h3' && fullTextOf(n).trim() === headingText) {
      let p = n._parent;
      while (p && !hasClass(p, 'card')) p = p._parent;
      return p || null;
    }
  }
  return null;
};
"""


def _render_debug_members(show_raw: bool = False) -> dict:
    """Render Debug with recorded members: reader evidence subject + raw reader ids."""
    _require_node()
    group_id = "grp-1"
    evidence_id = "evd-mev-1b7476221661472f-20261228T055536087300Z"
    reader_id = "refoss_main_panel_ev_charger"
    detail = {
        "group_id": group_id,
        "group_revision": 1,
        "status": "confirmed",
        "versions": {"topology_version_id": "topo-1",
                     "mapping_version_id": "map-1", "model_set_id": "mset-1"},
        "latest_group": {
            "group_id": group_id, "revision": 1, "status": "confirmed",
            "opened_at": "2026-01-01T12:00:00+00:00",
            "closed_at": "2026-01-01T12:00:30+00:00",
            "grouping_reasons": ["temporal_overlap"],
            "sub_events": [], "reader_deltas": [],
        },
        "revisions": [],
        "records": [],
        "event_evidence": [],
        "ha_events": [],
        "members": [
            {
                "subject_kind": "reader",
                "subject_id": evidence_id,
                "reader_id": reader_id,
                "delta_w": 12.5,
                "sigma_w": 1.0,
                "member_id": "m-evidence",
            },
            {
                "subject_kind": "device",
                "subject_id": "pd_from_ha_2b1a8126a74b6d8e4baab1d4ac93c8bf",
                "reader_id": reader_id,
                "delta_w": 45.0,
                "sigma_w": 1.5,
                "member_id": "m-device-raw",
            },
            {
                "subject_kind": "reader_residual",
                "subject_id": evidence_id,
                "reader_id": reader_id,
                "delta_w": -3.0,
                "sigma_w": 0.5,
                "member_id": "m-residual",
            },
        ],
    }
    api = {
        "/events": [{"group_id": group_id, "revision": 1, "status": "confirmed",
                     "opened_at": "2026-01-01T12:00:00+00:00",
                     "closed_at": "2026-01-01T12:00:30+00:00",
                     "sub_events": [], "reader_deltas": []}],
        f"/events/{group_id}": detail,
        "/runtime-metrics": {},
        "/health": {"status": "ok", "engine_version": "0.3.0-dev.33"},
        "/samples": {"samples": [], "count": 0},
    }
    program = (
        _DEBUG_WALK
        + "import { renderDebug } from './view-debug.js';\n"
        + "import { state } from './core.js';\n"
        + f"globalThis.__api = {lit(api)};\n"
        + f"state.matrix.showRawIds = {'true' if show_raw else 'false'};\n"
        + "const root = document.createElement('div');\n"
        + "document.body.append(root);\n"
        + "const ctl = new AbortController();\n"
        + "await renderDebug(root, ctl.signal);\n"
        + "const card = findSectionHeading(root, 'Recorded group members');\n"
        + "console.log(JSON.stringify({\n"
        + "  cardFound: Boolean(card),\n"
        + "  visible: card ? visibleTextOf(card) : '',\n"
        + "  visibleAll: visibleTextOf(root),\n"
        + "  allText: fullTextOf(root),\n"
        + "  hiddenRaw: card ? hiddenRawText(card) : '',\n"
        + "  attrHits: visibleAttrHits(root),\n"
        + "  visibleHits: rawTokens(card ? visibleTextOf(card) : ''),\n"
        + "  pageVisibleHits: rawTokens(visibleTextOf(root)),\n"
        + "}));\n"
    )
    return run_esm(program, shim=EVENT_DOM_SHIM + _DEBUG_FETCH)


def test_i2_debug_members_hide_raw_evidence_id_while_raw_ids_off() -> None:
    out = _render_debug_members(show_raw=False)
    assert out["cardFound"], out
    # No raw id in the card's visible text, nor anywhere on the page while Raw IDs is off.
    assert out["visibleHits"] == [], out["visible"]
    assert out["pageVisibleHits"] == [], out["visibleAll"]
    assert out["attrHits"] == [], out["attrHits"]
    # Plain placeholders carry the row instead of an opaque/evidence id.
    assert "Reader evidence" in out["visible"], out["visible"]
    assert "Unlabelled load" in out["visible"], out["visible"]
    assert "evd-" not in out["visible"], out["visible"]
    assert "pd_from_ha_" not in out["visible"], out["visible"]
    # The raw ids stay in hidden raw-id spans (available when Raw IDs is on).
    assert "evd-mev-1b7476221661472f-20261228T055536087300Z" in out["hiddenRaw"], out["hiddenRaw"]
    assert out["hiddenRaw"], out["hiddenRaw"]


def test_i2_debug_members_reveal_raw_evidence_id_when_raw_ids_on() -> None:
    out = _render_debug_members(show_raw=True)
    assert out["cardFound"], out
    assert "evd-mev-1b7476221661472f-20261228T055536087300Z" in out["visible"], out["visible"]
    assert "pd_from_ha_2b1a8126a74b6d8e4baab1d4ac93c8bf" in out["visible"], out["visible"]


# --------------------------------------------------------------------------- #
# I3 — every in-page Refresh / Re-evaluate repaints with keepScroll
# --------------------------------------------------------------------------- #


def test_i3_in_page_refresh_buttons_keep_scroll() -> None:
    """Refresh / Re-evaluate must not jump to the top; route changes still reset."""
    files = {
        "view-overview.js": ["'Refresh'"],
        "view-matrix.js": ["'Refresh'"],
        "view-quality.js": ["'Re-evaluate view'"],
        "view-diagnostics.js": ["'Reload panel'"],
    }
    for name, labels in files.items():
        src = (UI_DIR / name).read_text(encoding="utf-8")
        for label in labels:
            idx = src.index(label)
            # Look back at the button's onclick (the handler sits just before the label).
            window = src[max(0, idx - 400): idx]
            assert "keepScroll: true" in window, (name, label, window)
            # No data-refresh button calls a plain render() any more.
            assert not re.search(r"onclick:\s*\(\)\s*=>\s*render\(\)", window), (name, label)
    matrix = (UI_DIR / "view-matrix.js").read_text(encoding="utf-8")
    poll = matrix[matrix.index("function startMatrixPoll") if "function startMatrixPoll" in matrix else matrix.index("MATRIX_POLL_MS"):]
    assert "render({ keepScroll: true })" in poll, poll[:1200]
    # Route changes still reset through applyRoute() -> resetScrollTop().
    core = (UI_DIR / "core.js").read_text(encoding="utf-8")
    apply_route = core[core.index("function applyRoute()"):]
    assert "resetScrollTop();" in apply_route, apply_route[:300]


def test_i3_refresh_button_passes_keep_scroll_to_render() -> None:
    """Click the real Overview header Refresh under the DOM shim and observe render's opts."""
    _require_node()
    program = (
        _WALK
        + "import { overviewHeader } from './view-overview.js';\n"
        + "import { slots } from './slots.js';\n"
        + "const head = overviewHeader();\n"
        + "const buttons = walk(head).filter((n) => String(n.tagName || '').toLowerCase() === 'button');\n"
        + "const refresh = buttons.find((b) => String(b.textContent || '').trim() === 'Refresh');\n"
        + "if (!refresh) throw new Error('no Refresh button');\n"
        + "const calls = [];\n"
        + "globalThis.__renderCalls = calls;\n"
        + "const root = document.getElementById('view') || document.createElement('div');\n"
        + "if (!root.id) { root.id = 'view'; document.body.append(root); }\n"
        + "slots.renderOverview = async () => {};\n"
        + "globalThis.fetch = async () => ({ ok: false, status: 500, text: async () => '{}' });\n"
        + "refresh.fire('click', { target: refresh });\n"
        + "await new Promise((r) => setTimeout(r, 10));\n"
        + "console.log(JSON.stringify({ clicked: true, y: globalThis.scrollY, calls: globalThis.__scrollCalls }));\n"
    )
    out = run_esm(
        program,
        shim=_TILE_SHIM
        + "globalThis.__scrollCalls = []; globalThis.scrollY = 1600;\n"
        + "globalThis.window = globalThis; globalThis.window.scrollTo = (x, y) => { globalThis.__scrollCalls.push([x, y]); globalThis.scrollY = y; };\n"
        + "globalThis.document.hidden = false;\n",
    )
    assert out["clicked"] is True, out
    # The Refresh restored the pre-click scroll offset (1600) after repainting.
    assert out["calls"] == [[0, 1600]], out
    assert out["y"] == 1600, out


# --------------------------------------------------------------------------- #
# I4 — the residual decomposition disclosure never repeats the top rows
# --------------------------------------------------------------------------- #

_DECOMP_WALK = r"""
const walk = (n, out = []) => {
  if (!(n instanceof Node)) return out;
  out.push(n);
  for (const c of n.children || []) if (c instanceof Node) walk(c, out);
  return out;
};
const hasClass = (n, cls) => String((n && n.className) || '').split(/\s+/).includes(cls);
const rowsOf = (table) => {
  const tb = walk(table).find((n) => n.tagName === 'tbody');
  if (!tb) return [];
  return (tb.children || []).filter((r) => r.tagName === 'tr').map((r) => {
    const tds = (r.children || []).filter((c) => c.tagName === 'td');
    return tds.map((c) => c.textContent);
  });
};
const readDecomp = (node) => {
  const tables = walk(node).filter((n) => n.tagName === 'table');
  const top = tables.find((t) => hasClass(t, 'residual-decomposition-top'));
  const more = tables.find((t) => !hasClass(t, 'residual-decomposition-top'));
  const details = walk(node).find((n) => n.tagName === 'details');
  const summary = details ? (walk(details).find((n) => n.tagName === 'summary') || {}).textContent : null;
  return {
    top: top ? rowsOf(top) : [],
    more: more ? rowsOf(more) : [],
    details: Boolean(details),
    open: details ? Boolean(details.open || (details.attrs && details.attrs.open !== undefined)) : null,
    summary,
    labels: walk(top || node).filter((n) => n.tagName === 'td').slice(0, 3)
      .map((n) => (n.attrs && n.attrs['data-label']) || ''),
  };
};
"""


def _decomp_rows(components: list[dict]) -> dict:
    _require_node()
    program = (
        _DECOMP_WALK
        + "import { overviewResidualDecomposition } from './view-overview.js';\n"
        + f"const payload = {lit({'count': len(components), 'components': components})};\n"
        + "const node = overviewResidualDecomposition(payload, null);\n"
        + "console.log(JSON.stringify(readDecomp(node)));\n"
    )
    return run_esm(program, shim=EVENT_DOM_SHIM)


def _basis_rows(n: int) -> list[dict]:
    return [
        {
            "reader_id": f"refoss_reader_{i:02d}",
            "at": f"2026-12-28T02:44:{i:02d}+00:00",
            "residual_w": float((i * 37) % 211 + 1),
            "baseline_w": 100.0,
            "dynamic_w": 5.0,
            "noise_sigma_w": 1.0,
            "basis": "unknown",
        }
        for i in range(n)
    ]


def test_i4_disclosure_excludes_rows_already_shown_above() -> None:
    comps = _basis_rows(25)
    out = _decomp_rows(comps)
    assert len(out["top"]) == 8, out["top"]
    assert out["details"] is True and out["open"] is False, out
    assert len(out["more"]) == 17, out["more"]
    # Every top row is among the latest 25, and the disclosure holds only the rest.
    top_keys = {(r[0], r[1], r[2]) for r in out["top"]}
    more_keys = {(r[0], r[1], r[2]) for r in out["more"]}
    assert not (top_keys & more_keys), top_keys & more_keys
    # Together they are the latest 25 rows, no duplicates.
    assert len(top_keys | more_keys) == 25
    # The summary names the counts truthfully (17 rows in the disclosure, 8 above).
    assert out["summary"] == "Show 17 more of the latest 25 rows — top 8 shown above", out["summary"]
    # Top table is sorted by absolute residual descending.
    residuals = [float(r[2].replace(",", "").replace(" W", "")) for r in out["top"]]
    assert residuals == sorted(residuals, reverse=True), residuals


def test_i4_disclosure_absent_when_every_latest_row_is_shown_above() -> None:
    out = _decomp_rows(_basis_rows(5))
    assert len(out["top"]) == 5, out["top"]
    assert out["details"] is False and out["more"] == [], out


# --------------------------------------------------------------------------- #
# I5 — Matrix row/reader drills return focus to their invoking header
# --------------------------------------------------------------------------- #

_MATRIX_DOM = r"""
if (!('hidden' in Node.prototype)) {
  Object.defineProperty(Node.prototype, 'hidden', {
    get() { return this._hidden === true; },
    set(v) { this._hidden = Boolean(v); },
    configurable: true,
  });
}
if (!('focused' in Node.prototype)) { Node.prototype.focused = false; }
Node.prototype.focus = function focus() {
  this.focused = true;
  globalThis.__active = this;
  document.activeElement = this;
};
Node.prototype.scrollIntoView = function () {};
Node.prototype.removeAttribute = function (k) {
  delete this.attrs[k];
};
Node.prototype.getAttribute = function (k) {
  return Object.prototype.hasOwnProperty.call(this.attrs, k) ? this.attrs[k] : null;
};
const _matchSimple = (n, sel) => {
  if (!(n instanceof Node)) return false;
  const m = /^([a-z0-9]*)?(?:#([A-Za-z0-9_-]+))?((?:\.[A-Za-z0-9_-]+)*)((?:\[[^\]]+\])*)$/i.exec(sel);
  if (!m) return false;
  const [, tag, id, classes, attrs] = m;
  if (tag && String(n.tagName || '').toLowerCase() !== tag.toLowerCase()) return false;
  if (id && n.id !== id) return false;
  if (classes) {
    for (const c of classes.split('.').filter(Boolean)) {
      if (!String(n.className || '').split(/\s+/).includes(c)) return false;
    }
  }
  if (attrs) {
    for (const part of attrs.match(/\[[^\]]+\]/g) || []) {
      const am = /^\[([A-Za-z0-9_-]+)(?:="([^"]*)")?\]$/.exec(part);
      if (!am) return false;
      const key = am[1];
      let val = n.attrs ? n.attrs[key] : undefined;
      if (val === undefined && key.startsWith('data-')) {
        const camel = key.slice(5).replace(/-([a-z])/g, (_, c) => c.toUpperCase());
        if (n.dataset && n.dataset[camel] !== undefined) val = n.dataset[camel];
      }
      if (val === undefined) return false;
      if (am[2] !== undefined && String(val) !== am[2]) return false;
    }
  }
  return true;
};
const _descendants = (root, out = []) => {
  for (const c of root.children || []) {
    if (!(c instanceof Node)) continue;
    out.push(c);
    _descendants(c, out);
  }
  return out;
};
const _matches = (n, sel) => {
  const parts = String(sel).trim().split(/\s+/);
  if (!_matchSimple(n, parts[parts.length - 1])) return false;
  if (parts.length === 1) return true;
  let idx = parts.length - 2;
  for (let p = n._parent; p && idx >= 0; p = p._parent) {
    if (_matchSimple(p, parts[idx])) idx -= 1;
  }
  return idx < 0;
};
document.querySelector = (sel) => _descendants(document.body).find((n) => _matches(n, sel)) || null;
document.querySelectorAll = (sel) => _descendants(document.body).filter((n) => _matches(n, sel));
Node.prototype.querySelectorAll = function (sel) { return _descendants(this).filter((n) => _matches(n, sel)); };
Node.prototype.querySelector = function (sel) { return _descendants(this).find((n) => _matches(n, sel)) || null; };
document._listeners = {};
document.addEventListener = (t, fn) => { (document._listeners[t] ||= []).push(fn); };
if (!document.getElementById) document.getElementById = () => null;
const __origGet = document.getElementById.bind(document);
document.getElementById = (id) => __origGet(id) || _descendants(document.body).find((n) => n.id === id) || null;
Node.prototype.closest = function (sel) {
  const parts = String(sel).split(',').map((s) => s.trim());
  for (let n = this; n instanceof Node; n = n._parent) {
    if (parts.some((p) => _matchSimple(n, p))) return n;
  }
  return null;
};
if (!('classList' in Node.prototype)) {
  Object.defineProperty(Node.prototype, 'classList', {
    get() {
      const self = this;
      return {
        contains: (c) => String(self.className || '').split(/\s+/).includes(c),
      };
    },
    configurable: true,
  });
}
globalThis.__scrollCalls = [];
globalThis.scrollY = 0;
globalThis.window = globalThis;
globalThis.window.scrollTo = (x, y) => { globalThis.__scrollCalls.push([x, y]); globalThis.scrollY = y; };
globalThis.window.innerHeight = 900;
"""

_MATRIX_FETCH = r"""
const __requests = [];
globalThis.__api = {};
globalThis.fetch = async (url, init) => {
  const method = (init && init.method) || 'GET';
  const path = String(url).replace(/^.*\/api\/v1/, '');
  __requests.push([method, path]);
  const key = path.split('?')[0];
  if (method === 'GET' && key in globalThis.__api && globalThis.__api[key] !== null) {
    return { ok: true, status: 200, text: async () => JSON.stringify(globalThis.__api[key]) };
  }
  return { ok: false, status: 404, text: async () => '{"error":"not_found"}' };
};
"""

# The live dev30 matrix + devices/status/health/snapshot payloads, loaded in
# Python so the JS program stays small.
def _matrix_api() -> dict:
    return {
        "/health": _load("health"),
        "/status": _load("status"),
        "/snapshot": _load("snapshot"),
        "/devices": _load("devices"),
        "/matrix": _load("matrix"),
        "/endpoints": _load("endpoints"),
    }


def _matrix_ids() -> tuple[str, str]:
    matrix = _load("matrix")
    row_id = None
    for row in matrix["rows"]:
        if row.get("row_id") and row.get("kind") not in ("room", "summary"):
            row_id = row["row_id"]
            break
    assert row_id

    def find_reader(nodes):
        for n in nodes:
            if n.get("reader_id"):
                return n["reader_id"]
            hit = find_reader(n.get("children") or [])
            if hit:
                return hit
        return None

    reader_id = find_reader(matrix["columns"])
    assert reader_id
    return row_id, reader_id


_MATRIX_SHIM = EVENT_DOM_SHIM + _MATRIX_DOM + _MATRIX_FETCH


def _i5_program(body: str) -> str:
    api = _matrix_api()
    return (
        "import { state, applyRoute, parseHash } from './core.js';\n"
        + "import { renderMatrix } from './view-matrix.js';\n"
        + "import { slots } from './slots.js';\n"
        + "slots.isHidden = () => false;\n"
        + "slots.topbarHeight = () => 0;\n"
        + "slots.discoverWindowSelect = () => null;\n"
        + "slots.topologyDiscoverSlot = () => null;\n"
        + "slots.topologyLearningBanner = () => null;\n"
        + "slots.runDiscovery = () => {};\n"
        + f"globalThis.__api = {lit(api)};\n"
        + "const banner = document.createElement('div'); banner.id = 'banner'; document.body.append(banner);\n"
        + "const root = document.createElement('div'); root.id = 'view'; document.body.append(root);\n"
        + "slots.renderMatrix = renderMatrix;\n"
        + body
    )


def _describe_active() -> str:
    return (
        "const describe = (n) => n && ({ tag: String(n.tagName || '').toLowerCase(), "
        "text: String(n.textContent || '').trim().slice(0, 60), "
        "cls: String(n.className || ''), "
        "rowIndex: n.dataset ? n.dataset.rowIndex : undefined, "
        "colIndex: n.dataset ? n.dataset.colIndex : undefined, "
        "isBody: n.tagName === 'BODY' || n === document.body });\n"
    )


def test_i5_row_drill_escape_returns_focus_to_row_header() -> None:
    _require_node()
    row_id, _ = _matrix_ids()
    program = _i5_program(
        "state.view = 'matrix'; location.hash = '#/matrix';\n"
        "state.matrix.showRawIds = false;\n"
        "await renderMatrix(root, new AbortController().signal);\n"
        "const rowTh = document.querySelector('th.matrix-row-clickable');\n"
        "rowTh._listeners.click[0]({ target: rowTh });\n"
        "const host = document.getElementById('matrix-drill-host');\n"
        "const open = { hidden: host.hidden, activeIsHeading: globalThis.__active === host ? false : (String((globalThis.__active || {}).tagName || '').toLowerCase() === 'h2' || String((globalThis.__active || {}).tagName || '').toLowerCase() === 'h3') };\n"
        "// The hashchange re-renders the Matrix grid (fresh nodes); run applyRoute.\n"
        "applyRoute();\n"
        "await new Promise((r) => setTimeout(r, 80));\n"
        "globalThis.__active = null; document.activeElement = null;\n"
        "for (const fn of document._listeners.keydown || []) fn({ key: 'Escape' });\n"
        + _describe_active()
        + "console.log(JSON.stringify({ open, hash: location.hash, escape: describe(globalThis.__active), body: describe(document.body) })); process.exit(0);\n"
    )
    out = run_esm(program, shim=_MATRIX_SHIM)
    assert out["open"]["hidden"] is False, out
    esc = out["escape"]
    assert esc is not None and not esc["isBody"], out
    assert esc["tag"] == "th", out
    assert "matrix-row-clickable" in esc["cls"], out
    assert esc["rowIndex"] is not None, out
    assert out["hash"] == "#/matrix", out


def test_i5_reader_drill_escape_returns_focus_to_reader_header() -> None:
    _require_node()
    _, reader_id = _matrix_ids()
    program = _i5_program(
        "state.view = 'matrix'; location.hash = '#/matrix';\n"
        "state.matrix.showRawIds = false;\n"
        "await renderMatrix(root, new AbortController().signal);\n"
        "const header = document.querySelector('th.matrix-hdr-clickable');\n"
        "header._listeners.click[0]({ target: header });\n"
        "const host = document.getElementById('matrix-drill-host');\n"
        "const open = { hidden: host.hidden, title: String(host.textContent || '').slice(0, 80) };\n"
        "applyRoute();\n"
        "await new Promise((r) => setTimeout(r, 80));\n"
        "globalThis.__active = null; document.activeElement = null;\n"
        "for (const fn of document._listeners.keydown || []) fn({ key: 'Escape' });\n"
        + _describe_active()
        + "console.log(JSON.stringify({ open, hash: location.hash, escape: describe(globalThis.__active) })); process.exit(0);\n"
    )
    out = run_esm(program, shim=_MATRIX_SHIM)
    assert out["open"]["hidden"] is False, out
    esc = out["escape"]
    assert esc is not None and not esc["isBody"], out
    assert esc["tag"] == "th", out
    assert "matrix-hdr-clickable" in esc["cls"], out
    assert esc["colIndex"] is not None, out
    assert out["hash"] == "#/matrix", out


def test_i5_cell_drill_escape_still_returns_focus_to_cell_button() -> None:
    _require_node()
    program = _i5_program(
        "state.view = 'matrix'; location.hash = '#/matrix';\n"
        "state.matrix.showRawIds = false;\n"
        "await renderMatrix(root, new AbortController().signal);\n"
        "const btn = document.querySelector('.matrix-cell-btn');\n"
        "btn._listeners.click[0]({ target: btn });\n"
        "applyRoute();\n"
        "await new Promise((r) => setTimeout(r, 80));\n"
        "globalThis.__active = null; document.activeElement = null;\n"
        "for (const fn of document._listeners.keydown || []) fn({ key: 'Escape' });\n"
        + _describe_active()
        + "console.log(JSON.stringify({ hash: location.hash, escape: describe(globalThis.__active) })); process.exit(0);\n"
    )
    out = run_esm(program, shim=_MATRIX_SHIM)
    esc = out["escape"]
    assert esc is not None and not esc["isBody"], out
    assert esc["tag"] == "button", out
    assert "matrix-cell-btn" in esc["cls"], out


def test_i5_deep_link_escape_focuses_matching_reader_header_or_matrix_heading() -> None:
    _require_node()
    _, reader_id = _matrix_ids()
    # 1. Deep link to a reader that exists: Escape focuses that reader header.
    url = f"#/matrix/readers/{reader_id}"
    program = _i5_program(
        f"state.view = 'matrix'; location.hash = {lit(url)};\n"
        "state.matrix.showRawIds = false; state.matrix.drill = parseHash().drill;\n"
        "await renderMatrix(root, new AbortController().signal);\n"
        "const host = document.getElementById('matrix-drill-host');\n"
        "const open = { hidden: host.hidden };\n"
        "globalThis.__active = null; document.activeElement = null;\n"
        "for (const fn of document._listeners.keydown || []) fn({ key: 'Escape' });\n"
        + _describe_active()
        + "console.log(JSON.stringify({ open, hash: location.hash, escape: describe(globalThis.__active) })); process.exit(0);\n"
    )
    out = run_esm(program, shim=_MATRIX_SHIM)
    assert out["open"]["hidden"] is False, out
    esc = out["escape"]
    assert esc is not None and not esc["isBody"], out
    assert esc["tag"] == "th" and "matrix-hdr-clickable" in esc["cls"], out

    # 2. Deep link to an absent reader: Escape focuses the Matrix heading, never BODY.
    absent = "#/matrix/readers/refoss_not_a_reader"
    program = _i5_program(
        f"state.view = 'matrix'; location.hash = {lit(absent)};\n"
        "state.matrix.showRawIds = false; state.matrix.drill = parseHash().drill;\n"
        "await renderMatrix(root, new AbortController().signal);\n"
        "const h1 = document.querySelector('#view h1');\n"
        "const host = document.getElementById('matrix-drill-host');\n"
        "const open = { hidden: host.hidden };\n"
        "globalThis.__active = null; document.activeElement = null;\n"
        "for (const fn of document._listeners.keydown || []) fn({ key: 'Escape' });\n"
        + _describe_active()
        + "console.log(JSON.stringify({ open, hash: location.hash, escape: describe(globalThis.__active), heading: h1 ? describe(h1) : null })); process.exit(0);\n"
    )
    out = run_esm(program, shim=_MATRIX_SHIM)
    assert out["open"]["hidden"] is False, out
    esc = out["escape"]
    assert esc is not None and not esc["isBody"], out
    assert esc["tag"] == "h1", out
    assert esc["text"] == "Matrix", out
