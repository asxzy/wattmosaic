"""dev.34 panel polish J1–J5.

Every test executes the real shipped ES modules under node through
``tests.unit.panel_harness`` (and Chromium via Playwright where noted):

* J1 — one shared accounted-percent rule for the Overview "Accounted for"
  tile (first paint + 8 s live poll), the Still-learning notice, and legacy
  payloads unchanged.
* J2 — 390 px topbar height budget with Advanced open (all 9 links visible,
  >= 44 px tall, no horizontal overflow, closed unchanged).
* J3 — Diagnostics head-actions Refresh button repaints with keepScroll.
* J4 — Debug reader-kind member rows show the plain reader name, never a raw
  evidence id while Raw IDs is off.
* J5 — device-detail estimate footnote plain wording.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from tests.unit.panel_harness import EVENT_DOM_SHIM, lit, node_path, run_esm

REPO_ROOT = Path(__file__).resolve().parents[2]
UI_DIR = REPO_ROOT / "addon" / "ui"
DEV30_DIR = REPO_ROOT / "tests" / "fixtures" / "v3_live_dev30_2026-12-27"

RAW_ID_RE = r"refoss_|plug_?[0-9a-f]{6,}|pd_from_ha_|dev_auto_|mdl-|mset-|topo-\d|map-\d|hae-|evd-|vec_\d"

LIVE_DEV33_RECON = {
    "main_w": 8247.393,
    "identified_w": 0.2,
    "group_w": 0.0,
    "unknown_w": None,
    "residual_w": 8237.755000000001,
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

_OK_HEALTH = {
    "status": "ok",
    "engine_version": "0.3.0-dev.33",
    "details": {"topology": {"status": "structural"}},
}


# --------------------------------------------------------------------------- #
# J1 — shared accounted-percent rule across first paint, poll and notice
# --------------------------------------------------------------------------- #


def _accounted_poll(recon: dict, snapshot: dict | None = None, health: dict | None = None) -> dict:
    """Render overviewStats, then run updateOverviewLive twice (same live data)."""
    _require_node()
    h = health if health is not None else _OK_HEALTH
    snap = snapshot if snapshot is not None else {
        "reconciliation": recon,
        "system_quality": {"overall_score": 0.96},
    }
    program = (
        _WALK
        + "import { overviewStats } from './view-overview.js';\n"
        + "import { state, updateOverviewLive } from './core.js';\n"
        + f"const health = {lit(h)};\n"
        + f"const snap = {lit(snap)};\n"
        + f"const recon = {lit(recon)};\n"
        + "const statsNode = overviewStats(health, null, recon, snap);\n"
        + "const before = statsOf(statsNode);\n"
        + "const root = document.createElement('div'); root.id = 'view'; document.body.append(root);\n"
        + "root.append(statsNode);\n"
        + "state.view = 'overview';\n"
        + "updateOverviewLive(health, null, snap, []);\n"
        + "const after = statsOf(root);\n"
        + "updateOverviewLive(health, null, snap, []);\n"
        + "const again = statsOf(root);\n"
        + "console.log(JSON.stringify({ before, after, again }));\n"
    )
    return run_esm(program, shim=_TILE_SHIM)


def _accounted_notice(recon: dict) -> str | None:
    """Still-learning notice text for a live-shaped snapshot (one device load)."""
    _require_node()
    health = {
        "status": "ok",
        "ha_connected": True,
        "engine_version": "0.3.0-dev.33",
        "details": {
            "topology": {"configured": True, "devices": 38, "status": "structural"},
            "learning_status": {"active": True, "persisted": {"total": 0}},
        },
    }
    status = {"learning": {"active": True}, "inference": {}}
    snapshot = {
        "reconciliation": recon,
        "system_quality": {"overall_score": 0.96},
        "device_estimates": [
            {"subject_kind": "device", "subject_id": "dev_auto_load_a",
             "status": "unknown", "identifiability": "insufficient_evidence",
             "point_w": None, "method": "none"},
        ],
    }
    program = (
        "import { overviewFirstRunState } from './view-overview.js';\n"
        + f"const node = overviewFirstRunState({lit(health)}, {lit(status)}, "
        + f"{lit(recon)}, {lit(snapshot)});\n"
        + "console.log(JSON.stringify({ text: node ? node.textContent : null }));\n"
    )
    out = run_esm(program, shim=EVENT_DOM_SHIM)
    return out["text"]


def test_j1_live_poll_keeps_under_one_percent_on_tile() -> None:
    out = _accounted_poll(LIVE_DEV33_RECON)
    for phase in ("before", "after", "again"):
        tile = out[phase][1]
        assert tile["label"] == "Accounted for", (phase, tile)
        assert tile["value"] == "<1%", (phase, tile)
        # The tile has no unit, and the poll must not duplicate or blank it.
        assert tile["units"] == [], (phase, tile)
        assert tile["hint"] == "Under 0.5% of main power is attributed to a device yet", (phase, tile)


def test_j1_live_poll_notice_says_under_one_percent() -> None:
    text = _accounted_notice(LIVE_DEV33_RECON) or ""
    assert "Still learning" in text, text
    assert "Accounted for says <1%" in text, text
    assert "Accounted for says 0%" not in text, text
    assert "only 0.20 W of 8,247 W" in text, text


@pytest.mark.parametrize(
    "recon, value, hint",
    [
        ({**LIVE_DEV33_RECON, "identified_w": 0.0}, "0%", "Attributed to a device"),
        ({**LIVE_DEV33_RECON, "identified_w": 0.0049 * 8247.393, "group_w": 0.0}, "<1%",
         "Under 0.5% of main power is attributed to a device yet"),
        ({**LIVE_DEV33_RECON, "identified_w": 0.005 * 8247.393, "group_w": 0.0}, "1%",
         "Attributed to a device"),
        ({**LIVE_DEV33_RECON, "identified_w": 4123.6965, "group_w": 0.0}, "50%",
         "Attributed to a device"),
        ({**LIVE_DEV33_RECON, "identified_w": None, "group_w": None}, "—",
         "Attributed to a device"),
    ],
)
def test_j1_accounted_boundaries_and_poll_agree(recon, value, hint) -> None:
    out = _accounted_poll(recon)
    for phase in ("before", "after", "again"):
        tile = out[phase][1]
        assert tile["value"] == value, (phase, tile)
        assert tile["units"] == [], (phase, tile)
        assert tile["hint"] == hint, (phase, tile)


def test_j1_direct_boundaries_for_shared_accounted_rule() -> None:
    _require_node()
    cases = [
        [None, "—"],
        [0, "0%"],
        [0.0049, "<1%"],
        [0.005, "1%"],
        [0.5, "50%"],
        [0.0024, "<1%"],
    ]
    program = (
        "import { accountedText, percent } from './core.js';\n"
        f"const cases = {lit(cases)};\n"
        "const out = cases.map(([v]) => [v, accountedText(v, false), accountedText(v, true)]);\n"
        "console.log(JSON.stringify({ out, p005: percent(0.005, 0), p05: percent(0.5, 0) }));\n"
    )
    out = run_esm(program, shim=EVENT_DOM_SHIM)
    rows = {r[0]: r for r in out["out"]}
    assert rows[None][1] == "—" and rows[None][2] == "—", rows
    assert rows[0][1] == "0%" and rows[0][2] == "0%", rows
    assert rows[0.0049][1] == "<1%", rows
    assert rows[0.005][1] == "1%" and rows[0.005][2] == "1%", rows
    assert rows[0.5][1] == "50%" and rows[0.5][2] == "50%", rows
    assert rows[0.0024][1] == "<1%", rows
    # Legacy keeps the old rounding rule: a tiny legacy fraction stays 0%.
    assert rows[0.0049][2] == "0%", rows
    assert out["p005"] == "1%" and out["p05"] == "50%", out


def test_j1_legacy_shape_unchanged_through_poll() -> None:
    out = _accounted_poll(LEGACY_RECON, snapshot={"reconciliation": LEGACY_RECON})
    for phase in ("before", "after", "again"):
        tile = out[phase][1]
        assert tile["value"] == "60%", (phase, tile)
        assert tile["hint"] == "Attributed to a device", (phase, tile)
    # Legacy tiny fraction unchanged (old rounding -> 0%, not "<1%").
    tiny = {**LEGACY_RECON, "accounted_fraction": 0.004}
    out2 = _accounted_poll(tiny, snapshot={"reconciliation": tiny})
    for phase in ("before", "after", "again"):
        assert out2[phase][1]["value"] == "0%", (phase, out2[phase][1])
        assert out2[phase][1]["hint"] == "Attributed to a device", (phase, out2[phase][1])


def test_j1_ha_down_poll_keeps_under_one_percent() -> None:
    down = {
        "status": "degraded",
        "ha_connected": False,
        "engine_version": "0.3.0-dev.33",
        "details": {"ha_connected": False, "ha_state": "disconnected", "topology": {"status": "structural"}},
    }
    out = _accounted_poll(LIVE_DEV33_RECON, health=down)
    for phase in ("before", "after", "again"):
        tile = out[phase][1]
        assert tile["value"] == "<1%", (phase, tile)
        assert tile["hint"] == "Under 0.5% of main power is attributed to a device yet", (phase, tile)
