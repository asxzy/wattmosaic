"""dev.32 panel fix H2 — Overview unknown-loads tile wording, HA-down Learning
Paused, and the 390 px residual decomposition readable without sideways scroll.

Failing-first tests for the H2 section of
``specs/iteration-1/user-sim-findings-dev31.md``.  Every test runs the real
shipped ES modules under node through ``panel_harness``.
"""

from __future__ import annotations

import re
from pathlib import Path

from tests.unit.panel_harness import EVENT_DOM_SHIM, lit, node_path, run_esm

REPO_ROOT = Path(__file__).resolve().parents[2]
UI_DIR = REPO_ROOT / "addon" / "ui"

LIVE_RECON = {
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

_WALK = r"""
const __walk = (n, out = []) => {
  if (!n) return out;
  out.push(n);
  for (const c of n.children || []) if (c instanceof Node) __walk(c, out);
  return out;
};
const __hasClass = (n, cls) => String((n && n.className) || '').split(/\s+/).includes(cls);
const __stats = (root) => __walk(root).filter((n) => __hasClass(n, 'stat')).map((c) => {
  const kids = c.children || [];
  const label = (kids.find((n) => __hasClass(n, 'stat-label')) || {}).textContent || '';
  const val = kids.find((n) => __hasClass(n, 'stat-value')) || { children: [] };
  const units = (val.children || []).filter((n) => __hasClass(n, 'unit')).map((n) => n.textContent);
  const value = (val.children || []).filter((n) => typeof n === 'string' || !__hasClass(n, 'unit'))
    .map((n) => (typeof n === 'string' ? n : n.textContent)).join('');
  const hint = (kids.find((n) => __hasClass(n, 'stat-hint')) || {}).textContent || '';
  const tone = (c.dataset && c.dataset.tone) || '';
  return { label, value, units, hint, tone };
});
const __kv = (root) => {
  const pairs = [];
  const nodes = __walk(root);
  for (let i = 0; i < nodes.length; i += 1) {
    if (nodes[i].tagName !== 'dt') continue;
    const dd = nodes.slice(i + 1).find((n) => n.tagName === 'dd');
    if (dd) pairs.push({ key: nodes[i].textContent, value: dd.textContent, text: dd.textContent });
  }
  return pairs;
};
const __badges = (node) => __walk(node).filter((n) => n.tagName === 'span' && __hasClass(n, 'badge'))
  .map((n) => ({ text: n.textContent.replace(/\s+/g, ' ').trim(), tone: (n.dataset && n.dataset.tone) || '' }));
const __hidden = (n) => Boolean(n && ((n.attrs && n.attrs.hidden !== undefined) || n.hidden === true));
const __visibleText = (n) => {
  if (!n) return '';
  if (__hidden(n)) return '';
  let out = n._text || '';
  for (const c of n.children || []) {
    if (c instanceof Node) out = (out + ' ' + __visibleText(c)).trim();
    else out = String(out + ' ' + c).trim();
  }
  return out.replace(/\s+/g, ' ').trim();
};
"""


def _require_node() -> None:
    if not node_path():
        import pytest

        pytest.skip("node is not installed; the panel does not need it at runtime")


# --------------------------------------------------------------------------- #
# 1. Overview unknown-loads tile wording
# --------------------------------------------------------------------------- #


def _tile(recon: dict, *, snapshot: dict | None = None) -> dict:
    _require_node()
    health = {"status": "ok", "engine_version": "0.3.0-dev.31", "details": {"topology": {"status": "structural"}}}
    snap = snapshot if snapshot is not None else {"reconciliation": recon, "system_quality": {"overall_score": 0.96}}
    program = (
        _WALK
        + "import { overviewStats } from './view-overview.js';\n"
        + f"const health = {lit(health)};\n"
        + f"const snap = {lit(snap)};\n"
        + f"const recon = {lit(recon)};\n"
        + "const node = overviewStats(health, null, recon, snap);\n"
        + "console.log(JSON.stringify({ stats: __stats(node), text: node.textContent }));\n"
    )
    out = run_esm(program, shim=EVENT_DOM_SHIM)
    return {"stats": out["stats"], "text": out["text"]}


def test_tile_unknown_loads_names_the_measured_residual_and_share() -> None:
    """Live dev.31 shape: unknown_w 6.06 W beside a 14,516 W residual (96.5%)."""
    out = _tile(LIVE_RECON)
    stats = {s["label"]: s for s in out["stats"]}
    assert "Unknown residual" not in stats, out["stats"]
    tile = stats["Unknown loads"]
    assert tile["value"] == "6.06", tile
    assert tile["units"] == ["W"], tile
    assert tile["tone"] == "warn", tile
    hint = tile["hint"]
    assert "Measured residual" in hint, hint
    assert "14,516" in hint, hint
    assert "96.5%" in hint, hint
    assert "Unknown residual" not in hint, hint
    assert "Not yet attributed to any device" in hint or "not yet attributed to any device" in hint, hint
    assert hint != "Never redistributed", hint
    assert "not yet known" not in hint, hint
    assert "Unknown residual" not in out["text"], out["text"]


def test_tile_unknown_loads_without_a_residual_never_lies_about_a_gap() -> None:
    out = _tile({**LIVE_RECON, "residual_w": None})
    tile = next(s for s in out["stats"] if s["label"] == "Unknown loads")
    assert tile["value"] == "6.06", tile
    assert "Measured residual" not in tile["hint"], tile
    assert "not yet known" not in tile["hint"], tile


def test_tile_unknown_null_leads_with_measured_residual() -> None:
    recon = {**LIVE_RECON, "unknown_w": None}
    out = _tile(recon)
    stats = {s["label"]: s for s in out["stats"]}
    assert "Unknown residual" not in stats, out["stats"]
    assert "Unknown loads" not in stats, out["stats"]
    tile = stats["Measured residual"]
    assert tile["value"] == "14,516", tile
    assert tile["units"] == ["W"], tile
    assert tile["tone"] == "warn", tile
    assert tile["hint"] == (
        "Not yet attributed to any device; no numeric unknown load is published right now, "
        "so it is not split into unknown loads (96.5% of mains)."
    ), tile


def test_tile_unknown_and_residual_both_null_keeps_the_fallback() -> None:
    out = _tile({**LIVE_RECON, "unknown_w": None, "residual_w": None})
    tile = next(s for s in out["stats"] if s["label"] == "Measured residual")
    assert tile["value"] == "—", tile
    assert tile["units"] == [], tile
    assert tile["hint"] == "Not yet attributed to any device; no numeric unknown load is published right now.", tile


def test_tile_legacy_shape_keeps_its_wording() -> None:
    out = _tile(LEGACY_RECON, snapshot={})
    tile = next(s for s in out["stats"] if s["label"] == "Unknown residual")
    assert tile["value"] == "600", tile
    assert tile["units"] == ["W"], tile
    assert tile["hint"] == "Never redistributed", tile


# --------------------------------------------------------------------------- #
# 2. HA-down Engine card: Learning Paused, never Active
# --------------------------------------------------------------------------- #


_PERSISTED = {
    "available": True,
    "total": 508,
    "confirmed": 21,
    "trainable_confirmed": 21,
    "rejected": 487,
    "provisional": 0,
    "dominant_rejection_reason": "not_independent",
}


def _learning(**overrides) -> dict:
    learning = {
        "enabled": True,
        "active": True,
        "effective_state": "learning",
        "samples_seen": 0,
        "active_model_count": 1,
        "persisted": _PERSISTED,
        "summary": "Learning is running; 487 of 508 persisted observations were rejected.",
    }
    learning.update(overrides)
    return learning


def _system(health: dict, status: dict) -> dict:
    _require_node()
    program = (
        _WALK
        + "import { systemCard } from './view-overview.js';\n"
        + f"const health = {lit(health)};\n"
        + f"const status = {lit(status)};\n"
        + "const card = systemCard(health, status, null);\n"
        + "const learning = __kv(card).find((p) => p.key === 'Learning') || null;\n"
        + "console.log(JSON.stringify({\n"
        + "  text: card.textContent,\n"
        + "  learning,\n"
        + "  badges: __badges(card),\n"
        + "  ha: __kv(card).find((p) => p.key === 'Home Assistant') || null,\n"
        + "}));\n"
    )
    return run_esm(program, shim=EVENT_DOM_SHIM)


def _health(ha_connected: bool = True, learning: dict | None = None) -> dict:
    return {
        "status": "ok" if ha_connected else "degraded",
        "ha_connected": ha_connected,
        "engine_version": "0.3.0-dev.31",
        "database": "ok",
        "details": {
            "ha_state": "connected" if ha_connected else "disconnected",
            "topology": {"status": "structural", "version": "topo-1446"},
            "learning_status": learning or _learning(),
        },
    }


def _status(ha_connected: bool = True, learning: dict | None = None) -> dict:
    return {
        "status": "ok" if ha_connected else "degraded",
        "ha_connected": ha_connected,
        "learning": learning or _learning(),
    }


def test_system_card_pauses_learning_when_ha_is_disconnected() -> None:
    out = _system(_health(ha_connected=False), _status(ha_connected=False))
    assert out["ha"]["value"] == "Home AssistantDisconnected" or "Disconnected" in out["ha"]["value"], out
    learning = out["learning"]
    assert learning is not None, out
    assert "Paused" in learning["value"], learning
    assert "Active" not in learning["value"], learning
    assert "Learning" in out["text"] and "Paused" in out["text"], out["text"]
    badge = next(b for b in out["badges"] if b["text"] == "Paused")
    assert badge["tone"] == "mute", badge
    assert not any(b["text"] in ("Active", "Blocked", "Still learning") for b in out["badges"]), out["badges"]


def test_system_card_pauses_learning_even_when_status_is_stale_and_says_connected() -> None:
    """The HA-down fixture overrides only /health; /status may still say connected."""
    out = _system(_health(ha_connected=False), _status(ha_connected=True))
    learning = out["learning"]
    assert "Paused" in learning["value"], learning
    assert "Active" not in learning["value"], learning


def test_system_card_shows_active_when_ha_connected_and_observations_persisted() -> None:
    out = _system(_health(ha_connected=True), _status(ha_connected=True))
    learning = out["learning"]
    assert "Active" in learning["value"], learning
    assert "Paused" not in learning["value"], learning
    assert any(b["text"] == "Active" and b["tone"] == "ok" for b in out["badges"]), out["badges"]
    assert not any(b["text"] == "Paused" for b in out["badges"]), out["badges"]


def test_system_card_waiting_for_readings_when_connected_with_no_observations() -> None:
    fresh = _learning(persisted={"available": True, "total": 0, "confirmed": 0, "rejected": 0}, samples_seen=0)
    out = _system(_health(learning=fresh), _status(learning=fresh))
    learning = out["learning"]
    assert "Waiting for readings" in learning["value"], learning
    assert "Paused" not in learning["value"], learning


def test_system_card_idle_when_learning_is_not_active_and_connected() -> None:
    idle = _learning(active=False)
    out = _system(_health(learning=idle), _status(learning=idle))
    learning = out["learning"]
    assert "Idle" in learning["value"], learning
    assert "Active" not in learning["value"], learning
    assert "Paused" not in learning["value"], learning


def test_system_card_blocked_when_connected_and_learning_is_blocked() -> None:
    blocked = _learning(
        effective_state="blocked",
        active_model_count=0,
        persisted={"available": True, "total": 3, "confirmed": 0, "trainable_confirmed": 0, "rejected": 3},
        samples_seen=3,
    )
    out = _system(_health(learning=blocked), _status(learning=blocked))
    learning = out["learning"]
    assert "Blocked" in learning["value"], learning
    assert "Paused" not in learning["value"], learning


# --------------------------------------------------------------------------- #
# 3. Residual decomposition: data-labels + 390 px stacked CSS
# --------------------------------------------------------------------------- #


def _decomp(components: list[dict]) -> dict:
    _require_node()
    program = (
        _WALK
        + "import { overviewResidualDecomposition } from './view-overview.js';\n"
        + f"const payload = {lit({'count': len(components), 'components': components})};\n"
        + "const node = overviewResidualDecomposition(payload, null);\n"
        + "const tables = __walk(node).filter((n) => n.tagName === 'table');\n"
        + "console.log(JSON.stringify({\n"
        + "  tables: tables.map((t) => ({\n"
        + "    cls: String(t.className || ''),\n"
        + "    headings: __walk(t).filter((n) => n.tagName === 'th').map((n) => n.textContent),\n"
        + "    rows: __walk(t).filter((n) => n.tagName === 'tbody').flatMap((b) => b.children.filter((r) => r.tagName === 'tr'))\n"
        + "      .map((r) => r.children.filter((c) => c.tagName === 'td').map((c) => ({\n"
        + "        label: (c.attrs && c.attrs['data-label']) || '', text: c.textContent,\n"
        + "        visibleText: __visibleText(c),\n"
        + "      }))),\n"
        + "  })),\n"
        + "  details: __walk(node).filter((n) => n.tagName === 'details').map((d) => ({ open: Boolean(d.open || (d.attrs && d.attrs.open !== undefined)) })),\n"
        + "}));\n"
    )
    return run_esm(program, shim=EVENT_DOM_SHIM)


def _basis_component(i: int) -> dict:
    return {
        "reader_id": f"refoss_reader_{i}",
        "at": f"2026-12-28T02:44:{i:02d}+00:00",
        "residual_w": 11641.071 + i,
        "baseline_w": 11641.071,
        "dynamic_w": 0.0,
        "noise_sigma_w": 1.0,
        "topology_version_id": "topo-1446",
        "basis": "unknown",
    }


def _legacy_component(i: int) -> dict:
    return {
        "timestamp": f"2026-12-28T02:44:{i:02d}+00:00",
        "residual_w": 120.5 + i,
        "baseline_w": 100.0,
        "dynamic_w": 20.5,
        "noise_w": 1.0,
        "baseline_estimator": "rolling_median",
        "resolved": i % 2 == 0,
        "kind": "plug",
    }


def test_decomposition_labels_every_td_for_the_basis_shape() -> None:
    # dev.33 I4: the disclosure only adds rows beyond the top rows, so a
    # 4-row payload (all in the top table) has no disclosure; 12 rows keeps
    # top 8 + a 4-row closed disclosure and still exercises every cell label.
    out = _decomp([_basis_component(i) for i in range(12)])
    assert out["details"] == [{"open": False}], out["details"]
    top = next(t for t in out["tables"] if "residual-decomposition-top" in t["cls"].split())
    more = next(t for t in out["tables"] if "residual-decomposition-top" not in t["cls"].split())
    for table in (top, more):
        assert "overview-decomp-table" in table["cls"].split(), table["cls"]
        assert table["headings"] == ["Time", "Reader", "Residual", "Baseline", "Dynamic", "Noise", "Basis"], table["headings"]
        assert table["rows"], table
        for row in table["rows"]:
            assert len(row) == len(table["headings"]), row
            assert [c["label"] for c in row] == table["headings"], row
            assert all(c["label"] for c in row), row
            assert all(c["visibleText"] for c in row), row


def test_decomposition_labels_every_td_for_the_legacy_shape() -> None:
    # 12 rows: top 8 + a 4-row disclosure, each with the legacy headings.
    out = _decomp([_legacy_component(i) for i in range(12)])
    headings = ["Time", "Residual", "Baseline", "Dynamic", "Noise", "Estimator", "State", "Kind"]
    for table in out["tables"]:
        assert "overview-decomp-table" in table["cls"].split(), table["cls"]
        assert table["headings"] == headings, table["headings"]
        for row in table["rows"]:
            assert len(row) == len(headings), row
            assert [c["label"] for c in row] == headings, row
            assert all(c["visibleText"] for c in row), row


def _phone_css() -> str:
    css = (UI_DIR / "app.css").read_text(encoding="utf-8")
    blocks = re.findall(r"@media\s*\(max-width:\s*480px\)\s*\{(.*?)\n\}", css, re.DOTALL)
    assert blocks, "app.css has no <=480px media block"
    return "\n".join(blocks)


def test_app_css_stacks_overview_decomp_table_at_phone_without_horizontal_scroll() -> None:
    css = (UI_DIR / "app.css").read_text(encoding="utf-8")
    phone = _phone_css()
    assert "overview-decomp-table" in phone, "no <=480px rule for the decomposition table"
    assert "table.data.overview-decomp-table" in phone
    assert re.search(r"table\.data\.overview-decomp-table\s*\{[^}]*min-width:\s*0", phone, re.DOTALL), phone
    assert re.search(r"table\.data\.overview-decomp-table\s+thead\s*\{[^}]*display:\s*none", phone, re.DOTALL), phone
    assert re.search(r"table\.data\.overview-decomp-table\s+td::before\s*\{[^}]*content:\s*attr\(data-label\)", phone, re.DOTALL), phone
    # Rows stack as blocks; cells no longer right-align their numbers.
    assert re.search(r"table\.data\.overview-decomp-table\s+tr\s*\{", phone), phone
    assert re.search(r"table\.data\.overview-decomp-table\s+td\s*\{", phone), phone
    # The phone wrapper stays bounded vertically but shows several stacked rows.
    m = re.search(r"details\.decomp-more\.overview-decomp\s+\.decomp-more-body\s+\.table-wrap\s*\{([^}]*)\}", phone)
    assert m, phone
    assert "max-height" in m.group(1) and "overflow-y: auto" in m.group(1), m.group(1)
    # Desktop (outside <=480) keeps the bounded 220px wrapper and the normal table.
    assert "details.decomp-more.overview-decomp .decomp-more-body .table-wrap { max-height: 220px; }" in css
    desktop = css.split("@media (max-width: 480px)")[0]
    assert "table.data.overview-decomp-table" not in desktop, desktop
    # The default top-3 phone rows stay hidden even with the stacked display rule.
    assert re.search(
        r"table\.data\.overview-decomp-table\.residual-decomposition-top\s+tbody\s+tr:nth-child\(n\+4\)\s*\{\s*display:\s*none",
        phone,
    ), phone
    assert ".residual-decomposition-top" in phone and "nth-child(n+4)" in phone


def test_update_overview_live_keeps_unknown_loads_two_decimals() -> None:
    """The 8 s poll used to rewrite "6.06 W" to "6 W" (dev.32 H2 regression).

    ``overviewStats`` formats unknown_w below 10 W with two decimals; the live
    updater must use the same rule so the tile does not lose precision on the
    first poll tick.
    """
    _require_node()
    program = (
        "import { state, updateOverviewLive } from './core.js';\n"
        f"const snapshot = {lit({'reconciliation': LIVE_RECON, 'system_quality': {'overall_score': 0.96}})};\n"
        "const health = { status: 'ok' };\n"
        "const makeNode = (text, unit) => ({\n"
        "  textContent: text, children: [], unit: unit || null,\n"
        "  append(child) { this.children.push(child); },\n"
        "  querySelector(sel) { return sel === '.unit' ? this.unit : null; },\n"
        "});\n"
        "const root = (() => {\n"
        "  const total = makeNode('—');\n"
        "  const units = [0, 1, 2, 3, 4].map(() => makeNode(''));\n"
        "  const values = [0, 1, 2, 3, 4].map((i) => makeNode('—', units[i]));\n"
        "  const stats = [0, 1, 2, 3, 4].map(() => ({}));\n"
        "  return { total, values,\n"
        "    querySelector(sel) { return sel === '.hero-total .watts' ? total : null; },\n"
        "    querySelectorAll(sel) { return sel === '.stat .stat-value' ? values : sel === '.stat' ? stats : []; } };\n"
        "})();\n"
        "const original = document.getElementById;\n"
        "document.getElementById = (id) => (id === 'view' ? root : original(id));\n"
        "state.view = 'overview';\n"
        "updateOverviewLive(health, null, snapshot, []);\n"
        "const unknown = root.values[2].textContent;\n"
        "// >= 10 W keeps one decimal, >= 100 W rounds to whole watts.\n"
        "const at10 = { reconciliation: { ...snapshot.reconciliation, unknown_w: 12.34 } };\n"
        "updateOverviewLive(health, null, at10, []);\n"
        "const ten = root.values[2].textContent;\n"
        "const at100 = { reconciliation: { ...snapshot.reconciliation, unknown_w: 123.6 } };\n"
        "updateOverviewLive(health, null, at100, []);\n"
        "const hundred = root.values[2].textContent;\n"
        "console.log(JSON.stringify({ unknown, ten, hundred }));\n"
    )
    out = run_esm(program, shim=EVENT_DOM_SHIM)
    assert out["unknown"] == "6.06", out
    assert out["ten"] == "12.3", out
    assert out["hundred"] == "124", out
