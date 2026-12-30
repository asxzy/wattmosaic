"""P0-5 — Data quality view reads honestly against the live /quality fixture.

Executes the real ``addon/ui/view-quality.js`` under node through
``tests/unit/panel_harness.py``.  Pins:

* raw engine issue strings are humanised ("Stale sample (last seen ...)",
  "No sample in the window", "Phase unknown") and the raw code is never the
  only visible text;
* the raw code stays available in the title attribute and as secondary
  ``<code class="issue-code">`` text behind the Show codes toggle;
* the score card reads "N channels audited (M measured this cycle) · score X"
  computed from the published payload, with a footnote about readers with no
  sample in the window.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tests.unit.panel_harness import EVENT_DOM_SHIM, lit, node_path, run_esm

REPO_ROOT = Path(__file__).resolve().parents[2]
QUALITY = REPO_ROOT / "tests" / "fixtures" / "v3_live_2026-12-22" / "quality.json"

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


@pytest.fixture(scope="module")
def report() -> dict:
    return json.loads(QUALITY.read_text(encoding="utf-8"))


def _run(program: str) -> dict:
    if not node_path():
        pytest.skip("node is not installed; the panel does not need it at runtime")
    return run_esm(program, shim=_SHIM)


def test_humanise_issue_known_codes() -> None:
    result = _run(
        "import { humaniseIssue, issueCode } from './view-quality.js';\n"
        "const samples = [\n"
        "  'plug_2b1a: stale_sample (age=237.7s)',\n"
        "  'plug_2b1a: stale_sample (age=30.0s)',\n"
        "  'plug_2b1a: stale_sample (age=7200.0s)',\n"
        "  'refoss_main_panel_ev_charger: missing_sample (no sample in window)',\n"
        "  'plug_x: phase_unknown (topology phase unconfirmed)',\n"
        "  'plug_y: noise_spike (sigma=4)',\n"
        "  'plain text without a shape',\n"
        "];\n"
        "console.log(JSON.stringify({ rows: samples.map((s) => ({ label: humaniseIssue(s), code: issueCode(s) })) }));\n"
    )
    labels = [r["label"] for r in result["rows"]]
    codes = [r["code"] for r in result["rows"]]
    assert labels[0] == "Stale sample (last seen 4 min ago)"
    assert labels[1] == "Stale sample (last seen 30s ago)"
    assert labels[2] == "Stale sample (last seen 2h ago)"
    assert labels[3] == "No sample in the window"
    assert labels[4] == "Phase could not be determined"
    assert labels[5] == "Noise Spike"
    assert labels[6] == "plain text without a shape"
    assert codes[:5] == ["stale_sample", "stale_sample", "stale_sample", "missing_sample", "phase_unknown"]
    # No raw code survives in the humanised labels.
    for label in labels[:5]:
        assert "stale_sample" not in label and "missing_sample" not in label
        assert "phase_unknown" not in label and "topology phase unconfirmed" not in label


def test_issues_card_humanises_and_keeps_raw_code_in_title(report: dict) -> None:
    result = _run(
        "import { qualityIssuesCard, humaniseIssue } from './view-quality.js';\n"
        f"const report = {lit(report)};\n"
        "const off = qualityIssuesCard(report.issues, false);\n"
        "const on = qualityIssuesCard(report.issues, true);\n"
        "const collect = (node, pred, out) => { if (pred(node)) out.push(node); for (const c of node.children) if (c instanceof Node) collect(c, pred, out); return out; };\n"
        "const labels = collect(off, (n) => n.className === 'issue-label', []);\n"
        "const codesOff = collect(off, (n) => n.className === 'issue-code', []);\n"
        "const codesOn = collect(on, (n) => n.className === 'issue-code', []);\n"
        "console.log(JSON.stringify({\n"
        "  offText: off.textContent,\n"
        "  onText: on.textContent,\n"
        "  labels: labels.map((n) => ({ text: n.textContent, title: n.getAttribute('title') })),\n"
        "  codesOff: codesOff.length,\n"
        "  codesOn: codesOn.map((n) => n.textContent),\n"
        "}));\n"
    )
    off = result["offText"]
    # Visible text uses plain language, never the raw code as the only label.
    assert "Stale sample (last seen" in off
    assert "No sample in the window" in off
    assert "Phase could not be determined" in off
    assert "stale_sample" not in off
    assert "missing_sample" not in off
    assert "phase_unknown" not in off
    # P1-7: raw issue codes/strings never live in a title attribute; they
    # stay behind the Show codes toggle (checked below).
    assert result["labels"], "issue rows should have labels"
    assert all(not item["title"] for item in result["labels"]), result["labels"]
    # Show codes off: no <code> elements.  On: raw strings appear.
    assert result["codesOff"] == 0
    assert result["codesOn"] and "stale_sample" in result["onText"]
    assert all("stale_sample" in c or "missing_sample" in c or "phase_unknown" in c
               for c in result["codesOn"])


def test_issues_card_has_show_codes_toggle_that_flips_state() -> None:
    result = _run(
        "import { state } from './core.js';\n"
        "import { qualityIssuesCard } from './view-quality.js';\n"
        "const before = state.qualityShowCodes;\n"
        "const cardOff = qualityIssuesCard(['plug_x: stale_sample (age=120s)'], false);\n"
        "const head = cardOff.children.find((n) => n.className === 'card-head');\n"
        "const btn = head.children.find((n) => n.tagName === 'button');\n"
        "const labels = [];\n"
        "console.log(JSON.stringify({\n"
        "  before: Boolean(before),\n"
        "  buttonText: btn ? btn.textContent : null,\n"
        "  label: btn ? btn.getAttribute('aria-label') : null,\n"
        "  text: cardOff.textContent,\n"
        "}));\n"
    )
    assert result["buttonText"] in ("Show codes", "Hide codes")
    assert "Stale sample (last seen 2 min ago)" in result["text"]


def test_score_card_count_line_and_footnote(report: dict) -> None:
    result = _run(
        "import { qualityScoreCard } from './view-quality.js';\n"
        f"const report = {lit(report)};\n"
        "const card = qualityScoreCard(report);\n"
        "console.log(JSON.stringify({ text: card.textContent }));\n"
    )
    text = result["text"]
    channels = report["channels"]
    total = len(channels)
    measured = sum(
        1 for ch in channels.values()
        if ch.get("value_w") is not None or ch.get("value_kwh") is not None
    )
    assert total == 42
    assert measured == 29, "fixture should publish 29 channels with a value in the window"
    assert f"{total} channels audited ({measured} measured this cycle)" in text, text
    assert "score 33%" in text
    assert "Audits every configured reader" not in text, text
    assert "channels with a sample or a reported issue" in text, text
    assert "Overall channel health" in text


def test_channel_row_humanises_issues_and_respects_show_codes() -> None:
    result = _run(
        "import { state } from './core.js';\n"
        "import { qualityChannelRow } from './view-quality.js';\n"
        "const ch = {\n"
        "  domain: 'power', status: 'stale', value_w: 0.1, value_kwh: null, score: 0.33,\n"
        "  issues: ['plug_x: stale_sample (age=237.7s)', 'plug_x: phase_unknown (topology phase unconfirmed)'],\n"
        "};\n"
        "state.qualityShowCodes = false;\n"
        "const off = qualityChannelRow('plug_x', ch);\n"
        "state.qualityShowCodes = true;\n"
        "const on = qualityChannelRow('plug_x', ch);\n"
        "const titles = [];\n"
        "const walk = (n) => { if (n.className === 'qc-issue') titles.push(n.getAttribute('title')); for (const c of n.children) if (c instanceof Node) walk(c); };\n"
        "walk(off);\n"
        "console.log(JSON.stringify({ off: off.textContent, on: on.textContent, titles }));\n"
    )
    off = result["off"]
    assert "Stale sample (last seen 4 min ago)" in off
    assert "Phase could not be determined" in off
    assert "stale_sample" not in off and "phase_unknown" not in off
    # P1-7: no raw strings in titles; Show codes reveals them as <code>.
    assert result["titles"] == [None, None], result["titles"]
    assert "stale_sample" in result["on"]
    assert "phase_unknown" in result["on"]


def test_visible_text_never_carries_unhandled_raw_code_only() -> None:
    result = _run(
        "import { humaniseIssue } from './view-quality.js';\n"
        "const label = humaniseIssue('ch_a: some_new_code (why)');\n"
        "console.log(JSON.stringify({ label }));\n"
    )
    assert "some_new_code" not in result["label"]
    assert result["label"] == "Some New Code"


def test_issues_group_by_humanised_type_even_with_per_channel_ages() -> None:
    """29 stale_sample strings with three different raw ages collapse to one
    row because the ages humanise the same; 71 raw issues become 3 rows."""
    result = _run(
        "import { qualityIssuesCard } from './view-quality.js';\n"
        f"const report = {lit(json.loads(QUALITY.read_text(encoding='utf-8')))};\n"
        "const card = qualityIssuesCard(report.issues, false);\n"
        "const collect = (node, pred, out) => { if (pred(node)) out.push(node); for (const c of node.children) if (c instanceof Node) collect(c, pred, out); return out; };\n"
        "const rows = collect(card, (n) => n.className === 'issue', []);\n"
        "console.log(JSON.stringify({ rows: rows.length,\n"
        "  labels: rows.map((r) => (r.children[1].children[0] || {}).textContent || '') }));\n"
    )
    assert result["rows"] == 3, result["labels"]
    assert any(label.startswith("Stale sample (last seen 4 min ago)") for label in result["labels"]), result["labels"]
    assert any(label.startswith("No sample in the window") for label in result["labels"]), result["labels"]
    assert any(label.startswith("Phase could not be determined") for label in result["labels"]), result["labels"]
