"""dev.37 panel minors (item 191, part B).

Failing-first tests for the two remaining dev.36 panel review findings:

* Finding 4 — while Home Assistant is disconnected the Overview "Main power"
  tile still showed the cached snapshot as a live number with only the normal
  "Sum of confirmed main CTs" hint.  With HA down it must be marked as not
  live / last known, with the snapshot timestamp, and the 8 s poll must keep
  that marker on first paint and on every live update.
* Finding 5 — the Matrix reader drawer never said that a parent reader's
  total includes the residuals of nested child readers.  The plain note must
  appear only when the selected reader actually has child readers feeding it,
  and it must not leak raw child reader ids while Raw IDs is off.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tests.unit.panel_harness import EVENT_DOM_SHIM, lit, node_path, run_esm

REPO_ROOT = Path(__file__).resolve().parents[2]
DEV30_DIR = REPO_ROOT / "tests" / "fixtures" / "v3_live_dev30_2026-12-27"
HB17_FIXTURE = REPO_ROOT / "tests" / "fixtures" / "matrix" / "hb17_payload.json"


def _require_node() -> None:
    if not node_path():
        pytest.skip("node is not installed; the panel does not need it at runtime")


def _load(name: str):
    return json.loads((DEV30_DIR / f"{name}.json").read_text(encoding="utf-8"))


_WALK = r"""
const walk = (n, out = []) => {
  if (!n || !(n instanceof Node)) return out;
  out.push(n);
  for (const c of n.children || []) if (c instanceof Node) walk(c, out);
  return out;
};
const hasClass = (n, cls) => String((n && n.className) || '').split(/\s+/).includes(cls);
const statsOf = (root) => walk(root).filter((n) => hasClass(n, 'stat')).map((c) => {
  const kids = c.children || [];
  const label = (kids.find((n) => hasClass(n, 'stat-label')) || {}).textContent || '';
  const val = kids.find((n) => hasClass(n, 'stat-value')) || { children: [] };
  const units = (val.children || []).filter((n) => hasClass(n, 'unit')).map((n) => n.textContent);
  const value = (val._text || '') + (val.children || []).filter((n) => typeof n === 'string' || !hasClass(n, 'unit'))
    .map((n) => (typeof n === 'string' ? n : n.textContent)).join('');
  const hint = (kids.find((n) => hasClass(n, 'stat-hint')) || {}).textContent || '';
  const tone = c.dataset ? c.dataset.tone : null;
  return { label, value, units, hint, tone };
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
Node.prototype.removeAttribute = function () {};
"""

#: dev.30 live snapshot/status shapes (captured 2026-12-27), with HA
#: reported down on the health endpoint exactly like the live App.
NOW_ISO = "2026-12-27T23:20:00Z"


def _overview_poll(health: dict, status: dict, snapshot: dict) -> dict:
    """Render overviewStats first paint, then run the 8 s live poll twice."""
    _require_node()
    program = (
        _WALK
        + f"Date.now = () => Date.parse({lit(NOW_ISO)});\n"
        + "import { overviewStats } from './view-overview.js';\n"
        + "import { state, updateOverviewLive } from './core.js';\n"
        + f"const health = {lit(health)};\n"
        + f"const status = {lit(status)};\n"
        + f"const snap = {lit(snapshot)};\n"
        + "const statsNode = overviewStats(health, status, snap.reconciliation, snap);\n"
        + "const before = statsOf(statsNode);\n"
        + "const root = document.createElement('div'); root.id = 'view'; document.body.append(root);\n"
        + "root.append(statsNode);\n"
        + "state.view = 'overview';\n"
        + "updateOverviewLive(health, status, snap, []);\n"
        + "const after = statsOf(root);\n"
        + "updateOverviewLive(health, status, snap, []);\n"
        + "const again = statsOf(root);\n"
        + "console.log(JSON.stringify({ before, after, again }));\n"
    )
    return run_esm(program, shim=_TILE_SHIM)


def _down_health() -> dict:
    return {
        "status": "degraded",
        "ha_connected": False,
        "engine_version": "0.3.0-dev.36",
        "details": {
            "ha_connected": False,
            "ha_state": "disconnected",
            "topology": {"status": "structural"},
        },
    }


# --------------------------------------------------------------------------- #
# Finding 4 — cached Main power is clearly marked last-known when HA is down
# --------------------------------------------------------------------------- #


def test_ha_down_main_power_tile_is_marked_last_known_on_paint_and_poll() -> None:
    _require_node()
    snapshot = _load("snapshot")
    status = _load("status")
    out = _overview_poll(_down_health(), status, snapshot)
    for phase in ("before", "after", "again"):
        tile = out[phase][0]
        assert tile["label"] == "Main power", (phase, tile)
        # The cached number stays visible, but it is no longer presented as live.
        assert tile["value"] == "2,522", (phase, tile)
        assert tile["units"] == ["W"], (phase, tile)
        hint = tile["hint"]
        assert "Not live" in hint or "not live" in hint, (phase, tile)
        assert "last known" in hint.lower(), (phase, tile)
        # The snapshot timestamp is named, not just a vague "cached".
        assert "23:09 UTC" in hint, (phase, tile)


def test_ha_down_main_power_hides_cached_number_when_snapshot_has_no_time() -> None:
    _require_node()
    recon = {"main_w": 1200.0, "identified_w": 0.0, "group_w": 0.0,
             "unknown_w": None, "residual_w": 1200.0, "export_w": None,
             "meter_spread_w": None}
    snapshot = {"reconciliation": recon, "system_quality": {"overall_score": 0.9}}
    out = _overview_poll(_down_health(), {}, snapshot)
    for phase in ("before", "after", "again"):
        tile = out[phase][0]
        assert tile["label"] == "Main power", (phase, tile)
        # No timestamp means no age to show: never print an unqualified number.
        assert tile["value"] == "—", (phase, tile)
        assert tile["units"] == [], (phase, tile)
        assert "not live" in tile["hint"].lower(), (phase, tile)
        assert "no timestamp" in tile["hint"].lower(), (phase, tile)


def test_ha_connected_main_power_tile_keeps_its_live_hint() -> None:
    _require_node()
    health = {
        "status": "ok",
        "ha_connected": True,
        "engine_version": "0.3.0-dev.36",
        "details": {"ha_state": "connected", "topology": {"status": "structural"}},
    }
    out = _overview_poll(health, _load("status"), _load("snapshot"))
    for phase in ("before", "after", "again"):
        tile = out[phase][0]
        assert tile["value"] == "2,522", (phase, tile)
        assert tile["hint"] == "Sum of confirmed main CTs", (phase, tile)
        assert "Not live" not in tile["hint"], (phase, tile)


# --------------------------------------------------------------------------- #
# Finding 5 — reader drawer notes nested child residuals are in the total
# --------------------------------------------------------------------------- #


def _reader_drill(payload: dict, reader_id: str | None, *, raw_on: bool = False) -> dict:
    _require_node()
    program = (
        "import { state } from './core.js';\n"
        "import { matrixReaderDrill } from './matrix-drill.js';\n"
        f"state.matrix = {lit({'showRawIds': raw_on})};\n"
        f"const d = {lit(payload)};\n"
        f"const card = matrixReaderDrill(d, {lit(reader_id)});\n"
        "const find = (n, cls, out = []) => {\n"
        "  if (!n || !(n instanceof Node)) return out;\n"
        "  if (String(n.className || '').split(/\\s+/).includes(cls)) out.push(n);\n"
        "  for (const c of n.children || []) find(c, cls, out);\n"
        "  return out;\n"
        "};\n"
        "const notes = find(card, 'matrix-reader-nested-note').map((n) => n.textContent);\n"
        "console.log(JSON.stringify({ text: card.textContent, notes }));\n"
    )
    return run_esm(program, shim=_TILE_SHIM)


def test_reader_drill_notes_nested_child_residuals_for_parent_reader() -> None:
    payload = json.loads(HB17_FIXTURE.read_text(encoding="utf-8"))
    # hb17: ct_main (L1 root) has ct_subpanel (L2 subpanel) and the circuit
    # readers under it; ct_circuit_c has no child readers of its own.
    parent = _reader_drill(payload, "ct_main")
    assert len(parent["notes"]) == 1, parent["notes"]
    note = parent["notes"][0]
    assert "residual" in note.lower() and "child reader" in note.lower(), note
    assert "included" in note.lower(), note
    # Raw IDs off: the note must not leak a child reader id into the drawer.
    for child in ("ct_subpanel", "ct_circuit_a", "ct_circuit_b", "ct_circuit_c", "plug_tv"):
        assert child not in parent["text"], f"reader drill note leaked {child}"


def test_reader_drill_omits_nested_note_for_leaf_or_unknown_reader() -> None:
    payload = json.loads(HB17_FIXTURE.read_text(encoding="utf-8"))
    leaf = _reader_drill(payload, "ct_circuit_a")
    assert leaf["notes"] == [], leaf["notes"]
    assert "child reader" not in leaf["text"].lower()
    unknown = _reader_drill(payload, "ct_nope")
    assert unknown["notes"] == [], unknown["notes"]
    # The full table (no reader id) has no single reader total to qualify.
    every = _reader_drill(payload, None)
    assert every["notes"] == [], every["notes"]


def test_reader_drill_omits_nested_note_when_child_has_no_published_total() -> None:
    payload = {
        "columns": [{
            "node_id": "col-panel", "level": "L1", "label": "Main panel",
            "kind": "panel", "reader_id": None,
            "children": [
                {"node_id": "col-reader-main", "level": "L4", "label": "Main CT",
                 "kind": "reader", "reader_id": "main_ct", "children": []},
                {"node_id": "col-sub", "level": "L2", "label": "Subpanel",
                 "kind": "subpanel", "reader_id": None,
                 "children": [
                     {"node_id": "col-reader-sub", "level": "L4", "label": "Subpanel",
                      "kind": "reader", "reader_id": "sub_ct", "children": []},
                 ]},
            ],
        }],
        "reader_totals": {
            "main_ct": {"measured_w": 1000.0, "known_contrib_w": 100.0,
                        "residual_w": 900.0, "unknown_w": None},
            "sub_ct": {"measured_w": None, "known_contrib_w": None,
                       "residual_w": None, "unknown_w": None},
        },
    }
    out = _reader_drill(payload, "main_ct")
    assert out["notes"] == [], out["notes"]
