"""dev.38 panel fixes — newest inference records and honesty minors (203, 207).

Failing-first tests for the dev.37 functional-confirm review findings:

* item 203: the device page Inference Records table rendered the OLDEST 12
  rows of an oldest-first chain.  It must show the newest rows first, cap at
  12 and state the count honestly ("Showing the latest 12 of 200 ...").  The
  legacy recent-history table is also newest-first and capped honestly.
* item 207a: a measured plug page said the engine keeps no estimate history
  for it while 151 stored records were listed below.  With stored records it
  must say they are direct measured readings, not estimates; with none it
  keeps the plain no-history sentence.
* item 207b: the Quality footer reversed the plug values (channel 0.00 W vs
  device estimate 0.10 W).  The copy must be order-neutral.
* item 207c: Diagnostics said no reading channels were buffered beside
  "41 channels are audited".  Distinguish the empty aligner buffer from the
  audited readers.
* item 207d: a cell drill printed 2,493 contradiction rows verbatim.  It must
  show a short list plus a "… and N more" summary that keeps the total count.

Everything executes the real shipped ES modules under node.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.unit.panel_harness import EVENT_DOM_SHIM, lit, node_path, run_esm

REPO_ROOT = Path(__file__).resolve().parents[2]
UI_DIR = REPO_ROOT / "addon" / "ui"
DEV15_DIR = REPO_ROOT / "tests" / "fixtures" / "v3_live_dev15_2026-12-25"
PLUG = "pd_from_ha_2b1a8126a74b6d8e4baab1d4ac93c8bf"
PLUG_READER = "plug_2b1a8126a74b6d8e4baab1d4ac93c8bf"


def _require_node() -> None:
    if not node_path():
        pytest.skip("node is not installed; the panel does not need it at runtime")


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
const walk = (n, out = []) => { if (!n || !(n instanceof Node)) return out; out.push(n); for (const c of n.children || []) if (c instanceof Node) walk(c, out); return out; };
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


def _record(i: int) -> dict:
    """One oldest-first chain row; higher i is newer."""
    return {
        "record_id": f"rec-{i:04d}",
        "event_group_id": f"grp-{i:04d}",
        "interpretation_revision": 1,
        "reason": "window_closed",
        "created_at": f"2026-12-{20 + (i // 24):02d}T{(i % 24):02d}:00:00+00:00",
        "record_status": "confirmed" if i % 2 else "unknown",
        "estimate_status": "measured" if i % 2 else "unknown",
        "point_w": 0.1 if i % 2 else None,
        "status": "confirmed" if i % 2 else "unknown",
    }


def _render_history(records) -> dict:
    _require_node()
    program = (
        _WALK
        + "import { state } from './core.js';\n"
        + "import { v3HistoryCard } from './view-devices.js';\n"
        + f"const records = {lit(records)};\n"
        + "state.matrix.showRawIds = false;\n"
        + "const node = v3HistoryCard({ records, observed_by: [], models: [] }, null);\n"
        + "const rows = walk(node).filter((n) => n.tagName === 'tr' && (n.children || []).some((c) => c.tagName === 'td'));\n"
        + "console.log(JSON.stringify({ visible: visibleText(node), rows: rows.map((tr) => tr.children.map((c) => c.textContent)) }));\n"
    )
    return run_esm(program, shim=EVENT_DOM_SHIM + _HIDDEN_PATCH)


# --------------------------------------------------------------------------- #
# 1. Item 203 — Inference Records shows the newest rows first, capped honestly.
# --------------------------------------------------------------------------- #


def test_inference_records_show_newest_12_of_200_with_honest_count() -> None:
    records = [_record(i) for i in range(200)]
    out = _render_history(records)
    rows = out["rows"]
    assert len(rows) == 12, len(rows)
    # The newest record (rev of index 199) is first, not the oldest index 0.
    assert rows[0][5] == "Rev 1"
    assert rows[0][1] == "Window Closed", rows[0]
    assert rows[0][4] == "0.10 W", rows[0]
    # 199 is confirmed/measured; 198 unknown with an em dash power.
    assert rows[1][4] == "—", rows[1]
    assert out["visible"].count("Window Closed") == 12
    assert "Showing the latest 12 of 200 interpretation records, newest first." in out["visible"], out["visible"][:800]


def test_inference_records_absent_or_empty_do_not_error_and_keep_empty_line() -> None:
    for records in (None, []):
        out = _render_history(records)
        assert out["rows"] == [], out["rows"]
        assert "No event inference records published." in out["visible"], out["visible"]
        assert "Showing the latest" not in out["visible"], out["visible"]


def test_inference_records_short_chain_shows_all_rows_newest_first() -> None:
    records = [_record(i) for i in (0, 5, 9)]
    out = _render_history(records)
    rows = out["rows"]
    assert len(rows) == 3, rows
    # Index 9 is newest (confirmed/measured), index 0 oldest (unknown/em dash).
    assert rows[0][4] == "0.10 W" and rows[1][4] == "0.10 W" and rows[2][4] == "—", rows
    assert "Showing all 3 interpretation records, newest first." in out["visible"], out["visible"]


# --------------------------------------------------------------------------- #
# 1b. Recent history table is newest-first too and capped with a count.
# --------------------------------------------------------------------------- #


_SVG_PATCH = r"""
if (!document.createElementNS) {
  document.createElementNS = (ns, tag) => document.createElement(tag);
}
"""


def _render_device_history(device) -> dict:
    _require_node()
    program = (
        _WALK
        + "import { deviceHistoryCard } from './view-devices.js';\n"
        + f"const device = {lit(device)};\n"
        + "const node = deviceHistoryCard(device);\n"
        + "const table = walk(node).find((n) => n.tagName === 'table');\n"
        + "const rows = table\n"
        + "  ? walk(table).filter((n) => n.tagName === 'tr' && (n.children || []).some((c) => c.tagName === 'td'))\n"
        + "  : [];\n"
        + "console.log(JSON.stringify({ visible: visibleText(node), rows: rows.map((tr) => tr.children.map((c) => c.textContent)) }));\n"
    )
    return run_esm(program, shim=EVENT_DOM_SHIM + _HIDDEN_PATCH + _SVG_PATCH)


def test_recent_history_table_is_newest_first_and_states_the_cap() -> None:
    history = [
        {
            "timestamp": f"2026-12-28T{i:02d}:00:00Z",
            "power_w": float(i),
            "source": "direct_measured",
            "confidence": 0.9,
            "quality_status": "good",
            "operating_stage": None,
        }
        for i in range(20)
    ]
    out = _render_device_history({"history": history})
    rows = out["rows"]
    assert len(rows) == 12, len(rows)
    assert rows[0][1] == "19.0 W", rows[0]
    assert rows[11][1] == "8.00 W", rows[11]
    assert "Showing the latest 12 of 20 results, newest first." in out["visible"], out["visible"][:800]


# --------------------------------------------------------------------------- #
# 2. Item 207a — measured plug history copy is truthful about stored records.
# --------------------------------------------------------------------------- #


def _render_history_card(device, context=None) -> str:
    _require_node()
    program = (
        _WALK
        + "import { deviceHistoryCard } from './view-devices.js';\n"
        + f"const device = {lit(device)};\n"
        + f"const context = {lit(context)};\n"
        + "const node = context === null ? deviceHistoryCard(device) : deviceHistoryCard(device, context);\n"
        + "console.log(JSON.stringify({ visible: visibleText(node) }));\n"
    )
    return run_esm(program, shim=EVENT_DOM_SHIM + _HIDDEN_PATCH)["visible"]


def test_measured_plug_with_stored_records_does_not_claim_no_history() -> None:
    device = {
        "device_id": PLUG,
        "history": [],
        "latest_result": {"status": "measured", "source": "direct_reading"},
        "estimate": {"status": "measured", "source": "direct_reading"},
    }
    records = [_record(i) for i in range(151)]
    text = _render_history_card(device, {"records": records})
    assert "keeps no estimate history for it" not in text, text
    assert "151 stored records" in text, text
    assert "plug" in text.lower(), text
    assert "direct measured readings, not estimates" in text, text
    assert "listed below" in text, text


def test_measured_plug_without_stored_records_keeps_plain_no_history_line() -> None:
    device = {"latest_result": {"status": "measured", "source": "direct_measured"}}
    text = _render_history_card(device)
    assert "Measured directly — this load is read from a plug, so the engine keeps no estimate history for it." in text, text


# --------------------------------------------------------------------------- #
# 3. Item 207b — Quality footer is order-neutral about plug values.
# --------------------------------------------------------------------------- #


def test_quality_footer_does_not_hardcode_reversed_plug_values() -> None:
    _require_node()
    src = (UI_DIR / "view-quality.js").read_text(encoding="utf-8")
    assert "0.10 W as a channel and 0.00 W as a device estimate" not in src
    program = (
        _WALK
        + "import { qualityScoreCard } from './view-quality.js';\n"
        + f"const report = {lit({'overall_score': 0.9, 'timestamp': '2026-12-29T03:08:00Z', 'channels': {PLUG_READER: {'status': 'good', 'value_w': 0.0}}, 'issues': []})};\n"
        + "const node = qualityScoreCard(report);\n"
        + "console.log(JSON.stringify({ visible: visibleText(node) }));\n"
    )
    text = run_esm(program, shim=EVENT_DOM_SHIM + _HIDDEN_PATCH)["visible"]
    assert "a plug channel reading and its device estimate are two different published facts" in text, text
    assert "not disagreeing" in text.lower(), text
    assert "0.10 W" not in text and "0.00 W as a device estimate" not in text, text


# --------------------------------------------------------------------------- #
# 4. Item 207c — Diagnostics distinguishes the empty buffer from audited readers.
# --------------------------------------------------------------------------- #


def test_channel_health_empty_buffer_with_audited_channels_is_one_coherent_line() -> None:
    _require_node()
    quality = {}
    for i in range(28):
        quality[f"ch{i:02d}"] = {"status": "good"}
    for i in range(13):
        quality[f"ch{100 + i:03d}"] = {"status": "missing"}
    program = (
        _WALK
        + "import { channelHealthCard } from './view-diagnostics.js';\n"
        + f"const node = channelHealthCard({{}}, {{channels: 0, samples: 0}}, {lit(quality)});\n"
        + "console.log(JSON.stringify({ visible: visibleText(node), text: node.textContent }));\n"
    )
    out = run_esm(program, shim=EVENT_DOM_SHIM + _HIDDEN_PATCH + _DETAILS_HIDE)
    text = out["visible"]
    assert "No reading channels have been buffered yet" not in text, text
    assert "event aligner holds no reading channels" in text, text
    assert "41 channels are audited on the Data quality tab: 28 good, 13 missing." in text, text


_DETAILS_HIDE = r"""
const __detailsHidden = (n) => {
  for (let p = n; p && p instanceof Node; p = p._parent) {
    if (p.tagName === 'details') return true;
  }
  return false;
};
"""


# --------------------------------------------------------------------------- #
# 5. Item 207d — cell drill caps long contradiction lists and keeps the count.
# --------------------------------------------------------------------------- #


def _drill(contradictions: list[dict]) -> dict:
    _require_node()
    cell = {
        "row_kind": "device",
        "row_id": "dev_auto_upper_floor_ventilator_call",
        "reader_id": "refoss_sub_panel_upper_floor_hrv",
        "mapping": {"observability": "inferred", "relation_type": "shared_leg",
                    "mapping_status": "provisional"},
        "power": {"measurement_status": "unknown", "estimated_power_w": None},
        "identifiability": "insufficient_evidence",
        "group_id": None,
        "event_association": {"matched_event_count": 0, "confirmed_match_count": 0,
                              "provisional_match_count": 0},
        "confidence": {},
        "provenance": {},
    }
    detail = {
        "cell": cell,
        "mapping_history": [cell],
        "event_groups": [],
        "evidence_refs": [],
        "confidence_components": {},
        "uncertainty_reasons": [
            "mapping status is provisional",
            "identifiability is insufficient_evidence",
            "no point estimate (absent, not zero)",
            "no justified bounds",
        ],
        "contradictions": contradictions,
    }
    payload = {"columns": [], "rows": [], "cells": [cell], "versions": {},
               "reader_totals": {}, "physical_total": {}, "stale_sources": []}
    program = (
        _WALK
        + "import { state } from './core.js';\n"
        + "import { matrixCellDrill } from './matrix-drill.js';\n"
        + f"const cell = {lit(cell)};\n"
        + f"const payload = {lit(payload)};\n"
        + f"const detail = {lit(detail)};\n"
        + "state.matrix.showRawIds = false;\n"
        + "const node = matrixCellDrill(cell, payload, { devices: [], snapshot: null, detail, payload, cell });\n"
        + "const lists = walk(node).filter((n) => n.tagName === 'ul' && hasClass(n, 'matrix-reasons'));\n"
        + "const items = lists.flatMap((ul) => walk(ul).filter((n) => n.tagName === 'li').map((n) => n.textContent));\n"
        + "console.log(JSON.stringify({ visible: visibleText(node), items }));\n"
    )
    return run_esm(program, shim=EVENT_DOM_SHIM + _HIDDEN_PATCH)


def test_cell_drill_caps_2493_contradictions_and_keeps_total_count() -> None:
    contradictions = [
        {"at": "2026-12-23T23:22:52.811285+00:00", "from": "confirmed", "to": "unknown"}
        for _ in range(2493)
    ]
    out = _drill(contradictions)
    assert len(out["items"]) == 5, out["items"]
    assert "… and 2492 more" in out["visible"], out["visible"][-800:]
    assert "4 uncertainty reasons and 2493 mapping-history transitions published in total" in out["visible"], out["visible"][-800:]


def test_cell_drill_keeps_a_small_reason_list_intact() -> None:
    out = _drill([{"at": "2026-12-26T01:44:19+00:00", "from": "retired", "to": "provisional"}])
    assert len(out["items"]) == 5, out["items"]
    assert "more" not in out["visible"].split("Reasons for uncertainty")[-1], out["visible"][-800:]


def test_cell_drill_short_reasons_only_has_no_more_line() -> None:
    out = _drill([])
    assert len(out["items"]) == 4, out["items"]
    assert "and " not in out["visible"].split("Reasons for uncertainty")[-1].split("No more")[0] or "more" not in out["visible"].split("Reasons for uncertainty")[-1], out["visible"][-600:]
