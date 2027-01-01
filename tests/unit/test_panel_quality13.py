"""P1-13: Quality counts are computed from the payload and low watts read
honestly.

The live dev.13 payload carries 41 issues in 3 types (27 phase_unknown,
13 missing_sample, 1 sensor_unavailable).  The Issues card footer and row
counts come from that data — a synthetic payload with a different split
changes the text — and a channel whose reported value rounds to 0.00 W reads
"<0.01 W" instead of a misleading "0.00 W" beside a device card saying 0.30 W.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tests.unit.panel_harness import EVENT_DOM_SHIM, lit, node_path, run_esm

REPO_ROOT = Path(__file__).resolve().parents[2]
FIXTURE_DIR = REPO_ROOT / "tests" / "fixtures" / "v3_live_2026-12-25"

_EXTRA_SHIM = r"""
if (!('hidden' in Node.prototype)) {
  Object.defineProperty(Node.prototype, 'hidden', {
    get() { return this._hidden === true; },
    set(v) { this._hidden = Boolean(v); },
    configurable: true,
  });
}
"""
_SHIM = EVENT_DOM_SHIM + _EXTRA_SHIM


def _require_node() -> None:
    if not node_path():
        pytest.skip("node is not installed; the panel does not need it at runtime")


def _run(program: str) -> dict:
    _require_node()
    return run_esm(program, shim=_SHIM)


def test_issue_counts_are_computed_from_the_payload_not_hardcoded() -> None:
    """P1-13: footer counts and per-group channel counts follow the input."""
    _require_node()
    synthetic = [
        "plug_a: phase_unknown (topology phase unconfirmed)",
        "plug_b: phase_unknown (topology phase unconfirmed)",
        "plug_c: missing_sample (no sample in window)",
        "plug_c: missing_sample (no sample in window)",
        "plug_c: missing_sample (no sample in window)",
        "plug_d: sensor_unavailable (sensor offline)",
    ]
    program = (
        "import { qualityIssuesCard } from './view-quality.js';\n"
        f"const synthetic = {lit(synthetic)};\n"
        "const single = qualityIssuesCard(['plug_a: phase_unknown (topology phase unconfirmed)'], false);\n"
        "const card = qualityIssuesCard(synthetic, false);\n"
        "const empty = qualityIssuesCard([], false);\n"
        "console.log(JSON.stringify({ synthetic: card.textContent, single: single.textContent, empty: empty.textContent }));\n"
    )
    out = _run(program)
    assert "6 reported issues grouped into 3 types" in out["synthetic"], out["synthetic"]
    assert "Phase could not be determined · 2 channels" in out["synthetic"], out["synthetic"]
    # One channel reported the missing_sample issue three times: the row says
    # 3 reports, not a fake "3 channels".
    assert "No sample in the window · 3 reports" in out["synthetic"], out["synthetic"]
    assert "Sensor unavailable · 1 channel" in out["synthetic"], out["synthetic"]
    assert "1 reported issue grouped into 1 type" in out["single"], out["single"]
    assert "no data-quality issues" in out["empty"].lower(), out["empty"]


def test_live_issue_groups_match_the_real_41_issues_in_3_types() -> None:
    """P1-13: the real dev.13 /quality payload yields 41 issues in 3 types
    with the exact per-type channel counts (27 / 13 / 1)."""
    _require_node()
    quality = json.loads((FIXTURE_DIR / "quality.json").read_text(encoding="utf-8"))
    matrix = json.loads((FIXTURE_DIR / "matrix.json").read_text(encoding="utf-8"))
    endpoints = json.loads((FIXTURE_DIR / "endpoints.json").read_text(encoding="utf-8"))
    program = (
        "import { qualityIssuesCard } from './view-quality.js';\n"
        "import { buildLabelMaps } from './labels.js';\n"
        f"const q = {lit(quality)};\n"
        f"const maps = buildLabelMaps({lit(matrix)}, {lit(endpoints)});\n"
        "const card = qualityIssuesCard(q.issues, false, maps);\n"
        "const walk = (n, pred, out = []) => { if (pred(n)) out.push(n); for (const c of n.children || []) if (c instanceof Node) walk(c, pred, out); return out; };\n"
        "const labels = walk(card, (n) => String(n.className || '').split(/\\s+/).includes('issue-label')).map((n) => n.textContent);\n"
        "console.log(JSON.stringify({ labels, text: card.textContent }));\n"
    )
    out = _run(program)
    assert len(out["labels"]) == 3, out["labels"]
    assert any(lbl == "Phase could not be determined · 27 channels" for lbl in out["labels"]), out["labels"]
    assert any(lbl.startswith("No sample in the window · 13 channels") for lbl in out["labels"]), out["labels"]
    assert any(lbl == "Sensor unavailable · 1 channel" for lbl in out["labels"]), out["labels"]
    assert "41 reported issues grouped into 3 types" in out["text"], out["text"]
    # Human names primary: raw plug_/refoss_ ids do not lead the chips (the
    # duplicate-disambiguated short id "Plug (2b1a…)" is the display name).
    assert "Plug (2b1a" in out["text"] and "Refoss main panel L1" in out["text"], out["text"][:800]
    assert "plug_2b1a8126a74b6d8e4baab1d4ac93c8bf" not in out["text"], out["text"][:800]
    assert "refoss_main_panel_" not in out["text"], out["text"][:800]


def test_low_watts_in_quality_channels_read_below_resolution_not_zero() -> None:
    """P1-13: a strictly positive channel value below resolution shows
    "<0.01 W", and 0.3 W reads "0.30 W" like the device cards.

    Dev.69 item 461 amended the zero half of this pin: a channel that reports
    an exact measured 0.0 W (the live measured plug at 0.1 W resolution) is a
    real zero reading and now renders "0.00 W", not "<0.01 W"; only a positive
    sub-resolution value stays "<0.01 W"."""
    _require_node()
    program = (
        "import { qualityChannelRow } from './view-quality.js';\n"
        "const labels = () => [];\n"
        "const row = (ch) => qualityChannelRow('plug_x', ch);\n"
        "const valueOf = (r) => {\n"
        "  const walk = (n, out = []) => { out.push(n); for (const c of n.children || []) if (c instanceof Node) walk(c, out); return out; };\n"
        "  const nodes = walk(r);\n"
        "  return nodes.filter((n) => String(n.className || '').split(/\\s+/).includes('stat-hint')).map((n) => n.textContent).join('|');\n"
        "};\n"
        "const out = {\n"
        "  zero: valueOf(row({ status: 'good', value_w: 0.0, value_kwh: null, score: 0.98 })),\n"
        "  tiny: valueOf(row({ status: 'good', value_w: 0.004, value_kwh: null, score: 0.98 })),\n"
        "  small: valueOf(row({ status: 'good', value_w: 0.3, value_kwh: null, score: 0.98 })),\n"
        "  absent: valueOf(row({ status: 'missing', value_w: null, value_kwh: null, score: 0.0 })),\n"
        "};\n"
        "console.log(JSON.stringify(out));\n"
    )
    out = _run(program)
    assert out["zero"] == "0.00 W", out
    assert out["tiny"] == "<0.01 W", out
    assert out["small"] == "0.30 W", out
    assert out["absent"] == "—", out
    assert "0.00 W" not in out["tiny"], out
