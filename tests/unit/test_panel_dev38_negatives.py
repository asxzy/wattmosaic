"""Item 204 panel surface: stored negative records read as unknown on cards.

The engine now reinterprets a stored negative consumer device point (pre-dev.37
rows) as an honest unknown at read time with ``unavailable_reason =
"negative_estimate"``.  These tests execute the real panel modules under node
and pin that:

* a device card, hero, evidence card and estimate card built from that unknown
  row never print a negative watt value and never print the raw reason code,
  and explain the reason in plain words with a no-action next step;
* the Mapping & model history row keeps its pinned headings, shows the power as
  an em dash and the estimate status as Unknown, with a plain Reason cell;
* the Debug device-estimates table shows the plain reason beside the unknown
  row and leaves the signed reader residual in the result untouched;
* Help keeps its pinned wording and mentions the saved negative reading.
"""

from __future__ import annotations

import pytest

from tests.unit.panel_harness import EVENT_DOM_SHIM, lit, node_path, run_esm

REASON = "negative_estimate"
DEVICE = "dev_auto_media_room_basement_theater_pot_lights"
READER = "refoss_main_panel_lights_ct1"

_WALK = r"""
const walk = (n, out = []) => { if (!n) return out; out.push(n); for (const c of n.children || []) if (c instanceof Node) walk(c, out); return out; };
const hasClass = (n, cls) => String((n && n.className) || '').split(/\s+/).includes(cls);
"""

_FETCH_STUB = r"""
const __requests = [];
globalThis.__api = {};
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


def _require_node() -> None:
    if not node_path():
        pytest.skip("node is not installed; the panel does not need it at runtime")


def _reinterpreted_estimate() -> dict:
    """The engine's read-time view of a stored negative consumer point."""
    return {
        "subject_kind": "device",
        "subject_id": DEVICE,
        "display_name": "Basement Theater Pot Lights",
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
            {"kind": "ha_event", "id": "hae-c122501de1d4f3fb"},
        ],
        "versions": {
            "topology_version_id": "topo-1749",
            "mapping_version_id": "map-348",
            "model_set_id": "mset-8bd7f0514944",
        },
        "model_version_id": None,
        "updated_at": "2026-12-28T19:34:03.812559Z",
        "provisional": False,
        "unavailable_reason": REASON,
    }


def _reinterpreted_record() -> dict:
    """The device_records_from_v3 entry for the stored negative row."""
    estimate = _reinterpreted_estimate()
    return {
        "record_id": "rec-cc622c6f692b",
        "event_group_id": "grp-neg-1",
        "interpretation_revision": 2,
        "previous_record_id": "rec-neg-prev",
        "reason": "initial",
        "created_at": "2026-12-28T05:39:12Z",
        "status": "provisional",
        "record_status": "provisional",
        "result_status": "provisional",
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
        "device_id": DEVICE,
        "timestamp": "2026-12-28T05:39:12Z",
        "revision": 2,
    }


def test_cards_and_detail_render_negative_estimate_as_unknown_plainly() -> None:
    _require_node()
    estimate = _reinterpreted_estimate()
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
        + "const reason = absentReason('card', { unavailable_reason: estimate.unavailable_reason, identifiability: 'insufficient_evidence' });\n"
        + "const step = absentNextStep({ identifiability: 'insufficient_evidence', unavailable_reason: estimate.unavailable_reason });\n"
        + "console.log(JSON.stringify({\n"
        + "  adaptedPoint: adapted.point_w, adaptedHasPower: adapted.has_power,\n"
        + "  modelPoint: model.point_w, modelReason: model.unavailable_reason, modelStatus: model.status,\n"
        + "  modelIdent: model.identifiability, modelBounds: model.bounds,\n"
        + "  card: card.textContent, hero: hero.textContent,\n"
        + "  evidence: evidence.textContent, estimate: estimateCard.textContent,\n"
        + "  reason, step,\n"
        + "}));\n"
    )
    out = run_esm(program, shim=EVENT_DOM_SHIM)
    assert out["adaptedPoint"] is None and out["adaptedHasPower"] is False
    assert out["modelPoint"] is None
    assert out["modelReason"] == REASON
    assert out["modelStatus"] == "unknown"
    assert out["modelIdent"] == "insufficient_evidence"
    assert out["modelBounds"] == {"lower_w": 0.0, "upper_w": None, "basis": "non_negativity"}
    for surface in ("card", "hero", "evidence", "estimate"):
        text = out[surface]
        assert REASON not in text, (surface, text)
        assert "negative" in text.lower(), (surface, text)
        assert "Stored negative reading" in text or "stored reading was a negative power" in text, (
            surface,
            text,
        )
        # No negative watt value and no fabricated zero ever reach the face.
        assert "-72" not in text and "-91" not in text, (surface, text)
        assert "0.00 W – 0.00 W" not in text, (surface, text)
        assert "—" in text, (surface, text)
    # Card and hero carry the plain reason and the no-action next step.
    assert "unknown (the stored reading was a negative power" in out["card"], out["card"]
    assert "unknown (the stored reading was a negative power" in out["hero"], out["hero"]
    assert "0.00 W – upper bound unknown" in out["estimate"], out["estimate"]
    assert "Bounds come from non-negativity" in out["evidence"], out["evidence"]
    # Pinned estimate-card copy stays intact.
    assert "Status and bounds come from the engine’s latest reading for this load." in out["estimate"]
    assert "Identifiability means whether the engine can tell this load’s power apart" in out["estimate"]
    assert "Bounds are the lowest and highest watts it can honestly give." in out["estimate"]
    assert REASON not in out["reason"]
    assert "saved negative reading" not in out["reason"]
    assert "negative power" in out["reason"]
    assert "no action needed" in out["step"]["text"].lower(), out["step"]
    assert "wait for learning" not in out["step"]["text"].lower(), out["step"]
    assert out["step"]["href"] == "#/help"


def test_history_card_shows_unknown_power_and_plain_reason_for_negative_record() -> None:
    _require_node()
    records = [_reinterpreted_record()]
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
    assert row[1] == "Negative stored reading — shown as unknown", row
    assert row[2] == "Provisional", row
    assert row[3] == "Unknown", row
    assert row[4] == "—", row
    assert row[5] == "Rev 2", row
    text = out["text"]
    assert REASON not in text, text
    assert "negative_estimate" not in text, text
    assert "-72" not in text and "-91" not in text, text


def test_help_keeps_pinned_copy_and_mentions_saved_negative_reading() -> None:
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
    assert REASON not in text


def test_debug_device_estimates_show_plain_negative_reason_and_keep_signed_residual() -> None:
    _require_node()
    estimate = _reinterpreted_estimate()
    record = {
        "record_id": "rec-neg-1",
        "event_group_id": "grp-a",
        "interpretation_revision": 2,
        "previous_record_id": "rec-neg-0",
        "reason": "initial",
        "created_at": "2026-12-28T05:39:12Z",
        "status": "provisional",
        "record_status": "provisional",
        "result_status": "provisional",
        "result": {
            "result_id": "res-neg-2",
            "event_group_id": "grp-a",
            "event_group_revision": 2,
            "status": "provisional",
            "device_estimates": [estimate],
            "group_estimates": [],
            "unknown_estimates": [],
            "candidates": [],
            "matches": {},
            # Signed reader residual is not a device point and stays negative.
            "residual_w_by_reader": {"ct_a": -12.5},
            "versions": estimate["versions"],
            "computed_at": "2026-12-28T05:39:10Z",
        },
    }
    group = {
        "group_id": "grp-a",
        "revision": 2,
        "status": "provisional",
        "opened_at": "2026-12-28T05:39:00Z",
        "closed_at": "2026-12-28T05:39:12Z",
        "sub_events": [],
        "reader_deltas": [],
        "grouping_reasons": ["temporal_overlap"],
        "versions": estimate["versions"],
    }
    api = {
        "/events": [group],
        "/events/grp-a": {
            "group_id": "grp-a",
            "group_revision": 2,
            "status": "provisional",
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
                    "delta_w": -72.104,
                    "sigma_w": 1.5,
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
    assert "Negative stored reading — shown as unknown" in text, text
    assert REASON not in text, text
    # The device row never prints the stored negative point; the signed reader
    # residual stays untouched in the record header.
    assert "-72.104" not in text, text
    assert "-12.5 W" in text, text
    assert "0.00 W – —" in text, text
