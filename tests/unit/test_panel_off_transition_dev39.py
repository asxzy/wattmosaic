"""Item 213 panel surface: an identified OFF reads as OFF plus its decrease.

A stored negative point backed by a measured joint delta now reads from the
engine with ``unavailable_reason = "off_transition_identified"``, the level
unknown/non-negative (never 0 W, never negative) and additive transition
fields (``transition``, ``decrease_w``, ``transition_confidence`` ...).  These
tests run the real panel modules under node and pin that:

* the device adapter carries the transition fields and still has no power;
* card, hero, estimate card and evidence card explain the transition in plain
  words with its magnitude and never print a negative watt or the raw code;
* the history table Reason cell and the Debug device-estimates table say
  "Identified OFF" with the decrease while the power stays an em dash;
* ``absentReason`` / ``absentNextStep`` give a plain reason and no-action step;
* Help mentions the identified OFF wording without dropping its pinned copy.
"""

from __future__ import annotations

import pytest

from tests.unit.panel_harness import EVENT_DOM_SHIM, lit, node_path, run_esm

REASON = "off_transition_identified"
NEGATIVE_REASON = "negative_estimate"
DEVICE = "dev_auto_basement_bathroom_basement_bathroom_toilet_pot_lights"
READER = "refoss_main_panel_lights_ct1"

_WALK = r"""
const walk = (n, out = []) => { if (!n) return out; out.push(n); for (const c of n.children || []) if (c instanceof Node) walk(c, out); return out; };
"""

_FETCH_STUB = r"""
globalThis.__api = {};
globalThis.fetch = async (url, init) => {
  const method = (init && init.method) || 'GET';
  const path = String(url).replace(/^.*\/api\/v1/, '');
  const key = path.split('?')[0];
  if (method === 'GET' && key in globalThis.__api) {
    const body = JSON.stringify(globalThis.__api[key]);
    return { ok: true, status: 200, text: async () => body };
  }
  return { ok: false, status: 404, text: async () => '{"error":"not_found"}' };
};
"""


def _require_node() -> None:
    if not node_path():
        pytest.skip("node is not installed; the panel does not need it at runtime")


def _identified_off_estimate() -> dict:
    """The engine's read-time view of the toilet OFF record (item 213)."""
    return {
        "subject_kind": "device",
        "subject_id": DEVICE,
        "display_name": "Basement Bathroom Toilet Pot Lights",
        "point_w": None,
        "bounds": {"lower_w": 0.0, "upper_w": None, "basis": "non_negativity"},
        "status": "unknown",
        "identifiability": "insufficient_evidence",
        "group_id": None,
        "level": None,
        "method": "none",
        "allocation_rule": None,
        "confidence": {},
        "source_reader_ids": [READER],
        "evidence_refs": [
            {"kind": "observation", "id": READER},
            {"kind": "ha_event", "id": "hae-8e72a145f05548a5"},
        ],
        "versions": {
            "topology_version_id": "topo-1864",
            "mapping_version_id": "map-361",
            "model_set_id": "mset-1c413b5770f0",
        },
        "model_version_id": None,
        "updated_at": "2026-12-29T06:07:12.291416Z",
        "provisional": False,
        "unavailable_reason": REASON,
        "transition": "off",
        "transition_identifiable": True,
        "decrease_w": 9.994500000000016,
        "transition_delta_w": -9.994500000000016,
        "transition_method": "joint_delta",
        "transition_confidence": {
            "measurement_quality": 0.98,
            "event_association": None,
            "model_fit": None,
            "topology_consistency": 0.3,
            "identifiability": 1.0,
            "sample_coverage": None,
            "freshness": 0.9765786068554665,
        },
    }


def _identified_off_record() -> dict:
    """The device_records_from_v3 entry (flat row has no signed delta)."""
    estimate = _identified_off_estimate()
    return {
        "record_id": "rec-250ffd184173",
        "event_group_id": "grp-ace019660b4c69e7",
        "interpretation_revision": 5,
        "previous_record_id": "rec-ca666b3dd71e",
        "reason": "window_closed",
        "created_at": "2026-12-29T06:07:12.291416Z",
        "status": "confirmed",
        "record_status": "confirmed",
        "result_status": "confirmed",
        "point_w": None,
        "power_w": None,
        "previous_power_w": None,
        "estimate_status": "unknown",
        "identifiability": "insufficient_evidence",
        "method": "none",
        "bounds": {"lower_w": 0.0, "upper_w": None, "basis": "non_negativity"},
        "confidence": {},
        "confidence_json": "{}",
        "unavailable_reason": REASON,
        "versions": estimate["versions"],
        "updated_at": estimate["updated_at"],
        "estimate": estimate,
        "device_estimates": [estimate],
        "transition": "off",
        "transition_identifiable": True,
        "decrease_w": 9.994500000000016,
        "transition_method": "joint_delta",
        "transition_confidence": estimate["transition_confidence"],
        "device_id": DEVICE,
        "timestamp": "2026-12-29T06:07:12.291416Z",
        "revision": 5,
    }


def test_adapter_carries_transition_and_keeps_level_unknown() -> None:
    _require_node()
    estimate = _identified_off_estimate()
    program = (
        "import { deviceEstimate } from './labels.js';\n"
        f"const adapted = deviceEstimate({lit(estimate)});\n"
        "console.log(JSON.stringify(adapted));\n"
    )
    out = run_esm(program, shim=EVENT_DOM_SHIM)
    assert out["point_w"] is None
    assert out["has_power"] is False
    assert out["status"] == "unknown"
    assert out["identifiability"] == "insufficient_evidence"
    assert out["unavailable_reason"] == REASON
    assert out["transition"] == "off"
    assert out["transition_identifiable"] is True
    assert out["decrease_w"] == pytest.approx(9.994500000000016)
    assert out["transition_confidence"]["measurement_quality"] == pytest.approx(0.98)


def test_cards_show_identified_off_with_decrease_and_unknown_level() -> None:
    _require_node()
    estimate = _identified_off_estimate()
    program = (
        _WALK
        + "import { deviceEstimate } from './labels.js';\n"
        + "import { absentNextStep, absentReason } from './reasons.js';\n"
        + "import { deviceCard, deviceEvidenceCard, deviceHero, v3DeviceEstimateCard, v3DeviceModel } from './view-devices.js';\n"
        + f"const estimate = {lit(estimate)};\n"
        + "const adapted = deviceEstimate(estimate);\n"
        + "const card = deviceCard(adapted);\n"
        + "const hero = deviceHero({ device_id: estimate.subject_id, name: estimate.display_name, estimate }, {\n"
        + "  power_w: null, source: 'unknown', identifiability: 'insufficient_evidence', status: 'unknown',\n"
        + "  unavailable_reason: estimate.unavailable_reason, power_w_is_placeholder: true, confidence_tier: null,\n"
        + "  timestamp: estimate.updated_at, v3: true });\n"
        + "const model = v3DeviceModel({ device_id: estimate.subject_id, name: estimate.display_name, estimate }, [], [], null, []);\n"
        + "const evidence = deviceEvidenceCard({ v3: true, status: 'unknown', method: 'none', confidence: {},\n"
        + "  unavailable_reason: estimate.unavailable_reason }, model);\n"
        + "const estimateCard = v3DeviceEstimateCard(model);\n"
        + "const reason = absentReason('card', { unavailable_reason: estimate.unavailable_reason, identifiability: 'insufficient_evidence', decrease_w: estimate.decrease_w, transition: estimate.transition });\n"
        + "const step = absentNextStep({ identifiability: 'insufficient_evidence', unavailable_reason: estimate.unavailable_reason, decrease_w: estimate.decrease_w });\n"
        + "console.log(JSON.stringify({\n"
        + "  card: card.textContent, hero: hero.textContent,\n"
        + "  evidence: evidence.textContent, estimate: estimateCard.textContent,\n"
        + "  reason, step, modelReason: model.unavailable_reason, modelDecrease: model.decrease_w,\n"
        + "}));\n"
    )
    out = run_esm(program, shim=EVENT_DOM_SHIM)
    for surface in ("card", "hero", "evidence", "estimate"):
        text = out[surface]
        assert REASON not in text, (surface, text)
        assert NEGATIVE_REASON not in text, (surface, text)
        assert "identified off" in text.lower(), (surface, text)
        assert "9.99 W" in text, (surface, text)
        assert "unknown" in text.lower(), (surface, text)
        # No negative watt ever reaches the face (the bound 0.00 W is honest;
        # a signed -9.99 W power level is not).
        assert "-9.99" not in text and "-10" not in text, (surface, text)
    assert out["modelReason"] == REASON
    assert out["modelDecrease"] == pytest.approx(9.994500000000016)
    assert REASON not in out["reason"]
    assert "identified off" in out["reason"].lower()
    assert "9.99 W" in out["reason"]
    assert "unknown" in out["reason"].lower()
    assert "no action needed" in out["step"]["text"].lower(), out["step"]
    assert "wait for learning" not in out["step"]["text"].lower(), out["step"]
    assert out["step"]["href"] == "#/help"


def test_history_card_shows_identified_off_and_unknown_power() -> None:
    _require_node()
    records = [_identified_off_record()]
    program = (
        _WALK
        + "import { state } from './core.js';\n"
        + "import { v3HistoryCard } from './view-devices.js';\n"
        + f"const records = {lit(records)};\n"
        + "state.matrix.showRawIds = false;\n"
        + "const node = v3HistoryCard({ records, observed_by: [], models: [] }, null);\n"
        + "const tables = walk(node).filter((n) => n.tagName === 'table');\n"
        + "const rows = walk(node).filter((n) => n.tagName === 'tr' && (n.children || []).some((c) => c.tagName === 'td'));\n"
        + "console.log(JSON.stringify({\n"
        + "  headings: walk(tables[0]).filter((n) => n.tagName === 'th').map((n) => n.textContent),\n"
        + "  rows: rows.map((tr) => tr.children.map((c) => c.textContent)),\n"
        + "  text: node.textContent,\n"
        + "}));\n"
    )
    out = run_esm(program, shim=EVENT_DOM_SHIM)
    assert out["headings"] == [
        "Record",
        "Reason",
        "Record status",
        "Estimate status",
        "Power",
        "Revision",
        "When",
        "Event group",
    ]
    row = out["rows"][0]
    assert row[1] == "Identified OFF — 9.99 W decrease", row
    assert row[2] == "Confirmed", row
    assert row[3] == "Unknown", row
    assert row[4] == "—", row
    assert row[5] == "Rev 5", row
    text = out["text"]
    assert REASON not in text, text
    assert "-9.99" not in text, text


def test_debug_device_estimates_show_identified_off_and_keep_signed_residual() -> None:
    _require_node()
    estimate = _identified_off_estimate()
    record = {
        "record_id": "rec-250ffd184173",
        "event_group_id": "grp-ace019660b4c69e7",
        "interpretation_revision": 5,
        "previous_record_id": "rec-ca666b3dd71e",
        "reason": "window_closed",
        "created_at": "2026-12-29T06:07:12.291416Z",
        "status": "confirmed",
        "record_status": "confirmed",
        "result_status": "confirmed",
        "result": {
            "result_id": "res-off-5",
            "event_group_id": "grp-ace019660b4c69e7",
            "event_group_revision": 3,
            "status": "confirmed",
            "device_estimates": [estimate],
            "group_estimates": [],
            "unknown_estimates": [],
            "candidates": [],
            "matches": {},
            "residual_w_by_reader": {"ct_a": -12.5},
            "versions": estimate["versions"],
            "computed_at": "2026-12-29T06:07:10Z",
        },
    }
    group = {
        "group_id": "grp-ace019660b4c69e7",
        "revision": 3,
        "status": "confirmed",
        "opened_at": "2026-12-29T06:04:56Z",
        "closed_at": "2026-12-29T06:07:10Z",
        "sub_events": [],
        "reader_deltas": [],
        "grouping_reasons": ["cadence_lag", "temporal_overlap"],
        "versions": estimate["versions"],
    }
    api = {
        "/events": [group],
        "/events/grp-ace019660b4c69e7": {
            "group_id": "grp-ace019660b4c69e7",
            "group_revision": 3,
            "status": "confirmed",
            "versions": estimate["versions"],
            "latest_group": group,
            "revisions": [group],
            "records": [record],
            "ha_events": [],
            "event_evidence": [],
            "members": [
                {
                    "subject_kind": "device",
                    "subject_id": DEVICE,
                    "delta_w": -9.9945,
                    "sigma_w": 1.0,
                    "reader_id": "ct_a",
                }
            ],
        },
        "/runtime-metrics": {"loop_lag_s": {"fast": 0.0}, "event_queue": {"depth": 0}},
        "/health": {"status": "ok", "details": {"raw_capture": {"days": 0, "enabled": False}}},
        "/samples": {
            "samples": [],
            "count": 0,
            "reader_id": None,
            "since": None,
            "until": None,
            "limit": 200,
            "raw_capture": {"days": 0, "enabled": False},
        },
    }
    program = (
        _FETCH_STUB
        + f"globalThis.__api = {lit(api)};\n"
        + "import { renderDebug } from './view-debug.js';\n"
        + "const root = document.createElement('div');\n"
        + "document.body.append(root);\n"
        + "await renderDebug(root, new AbortController().signal);\n"
        + "console.log(JSON.stringify({ text: root.textContent }));\n"
    )
    text = run_esm(program, shim=EVENT_DOM_SHIM)["text"]
    assert "Device estimates" in text
    assert "Identified OFF — 9.99 W decrease" in text, text
    assert REASON not in text, text
    # The device-estimates row renders the point as an em dash and its bounds
    # start at 0.00 W (never a negative point); the signed reader delta in the
    # recorded group members stays verbatim as stored, and the signed residual
    # stays untouched in the record header.
    assert "—0.00 W – —" in text.replace("\n", ""), text
    assert "-12.5 W" in text, text


def test_help_mentions_identified_off_and_keeps_pinned_copy() -> None:
    _require_node()
    program = (
        "import { renderHelp } from './view-help.js';\n"
        "const root = document.createElement('div');\n"
        "await renderHelp(root, new AbortController().signal);\n"
        "console.log(JSON.stringify({ text: root.textContent }));\n"
    )
    text = run_esm(program, shim=EVENT_DOM_SHIM)["text"]
    assert "just switched off" in text
    assert "not shown as 0 W" in text
    assert "saved negative reading" in text.lower()
    assert "identified OFF" in text
    assert REASON not in text
