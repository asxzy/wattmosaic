"""dev.15 user-simulation fixes (Dana / Marcus / Priya, 2026-12-25).

Each test here reproduces one of the trust / copy / number defects observed on
the real dev.15 live payload under ``tests/fixtures/v3_live_dev15_2026-12-25/``
and pins the honest panel output after the fix.  All tests execute the real
shipped ES modules under node through ``tests/unit/panel_harness.py``.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tests.unit.panel_harness import DOM_SHIM, EVENT_DOM_SHIM, lit, node_path, run_esm

REPO_ROOT = Path(__file__).resolve().parents[2]
UI_DIR = REPO_ROOT / "addon" / "ui"
DEV15_DIR = REPO_ROOT / "tests" / "fixtures" / "v3_live_dev15_2026-12-25"


def _load(name: str) -> dict:
    return json.loads((DEV15_DIR / f"{name}.json").read_text(encoding="utf-8"))


def _require_node() -> None:
    if not node_path():
        pytest.skip("node is not installed; the panel does not need it at runtime")


@pytest.fixture(scope="module")
def dev15() -> dict[str, dict]:
    names = (
        "health", "status", "snapshot", "devices", "matrix", "endpoints",
        "residuals", "quality", "diagnostics", "topology_tree", "topology_v3",
    )
    return {name: _load(name) for name in names}


_STAT_CARDS_JS = r"""
const __walk = (n, out = []) => {
  if (!n) return out;
  out.push(n);
  for (const c of (n.children || [])) if (c instanceof Node) __walk(c, out);
  return out;
};
const __statCards = (node) => __walk(node)
  .filter((n) => n.tagName === 'div' && String(n.className || '').split(' ').includes('card') && String(n.className || '').split(' ').includes('stat'))
  .map((c) => {
    const kids = c.children || [];
    const label = (kids.find((n) => n.className === 'stat-label') || {}).textContent || '';
    const val = kids.find((n) => n.className === 'stat-value') || { children: [] };
    const units = (val.children || []).filter((n) => n.className === 'unit').map((n) => n.textContent);
    const hint = (kids.find((n) => n.className === 'stat-hint') || {}).textContent || '';
    const value = (val.children || []).filter((n) => n.className !== 'unit' && typeof n === 'string').join('')
      || (val.children || []).filter((n) => n.className !== 'unit' && n.textContent !== undefined).map((n) => n.textContent).join('');
    return { label, value, units, text: val.textContent, hint };
  });
"""


# --------------------------------------------------------------------------- #
# 1. Overview "UNKNOWN RESIDUAL 102 W W" — unit printed twice
# --------------------------------------------------------------------------- #


def test_overview_unknown_residual_prints_the_watt_unit_once(dev15: dict) -> None:
    """dev.15: the Unknown residual stat rendered ``102 W`` plus the unit ``W``.

    ``_unknownText`` returned ``watts(value)`` (already ending in `` W``) while
    ``overviewStats`` passed ``unit: 'W'`` to ``statCard``, so the card read
    "102 W W".  The stat value is the number only; the unit sits in its span.
    An absent unknown model keeps the em dash and no unit.
    """
    _require_node()
    program = (
        _STAT_CARDS_JS
        + "import { overviewStats } from './view-overview.js';\n"
        + f"const health = {lit(dev15['health'])};\n"
        + f"const status = {lit(dev15['status'])};\n"
        + f"const snapshot = {lit(dev15['snapshot'])};\n"
        + "const cards = __statCards(overviewStats(health, status, snapshot.reconciliation, snapshot));\n"
        + "const absent = __statCards(overviewStats(health, status, { ...snapshot.reconciliation, unknown_w: null }, snapshot));\n"
        + "console.log(JSON.stringify({ cards, absent }));\n"
    )
    out = run_esm(program, shim=DOM_SHIM)
    unknown = next(c for c in out["cards"] if c["label"] == "Unknown residual")
    assert unknown["units"] == ["W"], unknown
    assert unknown["value"] == "102", unknown
    assert "W" not in unknown["value"], unknown
    assert "102 W W" not in unknown["text"], unknown
    assert "102 W" not in unknown["hint"], unknown
    # Absent unknown model (None, never 0): em dash, no unit, reason in hint.
    absent = next(c for c in out["absent"] if c["label"] == "Unknown residual")
    assert absent["value"] == "—", absent
    assert absent["units"] == [], absent
    assert "not yet known — no unknown-load model" in absent["hint"], absent


def test_overview_legacy_unknown_residual_also_prints_one_unit() -> None:
    """A legacy reconciliation payload with unknown_residual_w must not double W."""
    _require_node()
    legacy = {
        "main_power_w": 1500.0,
        "accounted_fraction": 0.6,
        "unknown_residual_w": 600.0,
        "direct_measured_w": 400.0,
        "inferred_w": 300.0,
        "model_estimated_w": 150.0,
        "configured_prior_w": 50.0,
        "reconciliation_error_w": 5.0,
    }
    health = {"status": "ok", "contract_version": "3.9.0", "details": {"topology": {"status": "active"}}}
    program = (
        _STAT_CARDS_JS
        + "import { overviewStats } from './view-overview.js';\n"
        + f"const legacy = {lit(legacy)};\n"
        + f"const health = {lit(health)};\n"
        + "const cards = __statCards(overviewStats(health, null, legacy));\n"
        + "console.log(JSON.stringify({ cards }));\n"
    )
    out = run_esm(program, shim=DOM_SHIM)
    unknown = next(c for c in out["cards"] if c["label"] == "Unknown residual")
    assert unknown["units"] == ["W"], unknown
    assert unknown["value"] == "600", unknown
