"""Debug trace view (#/debug) renders the stored event chain.

The panel ships flat ES modules; these tests execute the real
``addon/ui/view-debug.js`` under node with a scripted ``fetch`` (see
``tests/unit/panel_harness.py``) and pin the trace contract:

* the view reads only existing engine routes (``/events``,
  ``/events/{group_id}``, ``/samples``, ``/runtime-metrics``, ``/health``) with
  GET and never writes;
* a full trace shows Home Assistant events, evidence windows, interpretation
  records and device/group estimates in one page;
* absent values (``point_w`` / ``active_power_w`` null) render as an em dash,
  never as a fabricated ``0 W``;
* raw CT capture off (ADR-0042 default) renders the honest off explanation even
  though ``ct_samples`` is empty;
* the static shell and router wire ``#/debug`` alongside Matrix.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from tests.unit.panel_harness import EVENT_DOM_SHIM, lit, node_path, run_esm

REPO_ROOT = Path(__file__).resolve().parents[2]
UI_DIR = REPO_ROOT / "addon" / "ui"

VT = {
    "topology_version_id": "topo-1",
    "mapping_version_id": "map-1",
    "model_set_id": "mset-1",
}

T_OPEN = "2026-01-01T12:00:00+00:00"
T_CLOSE = "2026-01-01T12:00:30+00:00"
T_WIN_START = "2026-01-01T11:59:50+00:00"
T_WIN_END = "2026-01-01T12:00:10+00:00"

_FETCH_STUB = r"""
const __requests = [];
globalThis.__api = {};
globalThis.fetch = async (url, init) => {
  const method = (init && init.method) || 'GET';
  const path = String(url).replace(/^.*\/api\/v1/, '');
  __requests.push([method, path]);
  const key = path.split('?')[0];
  if (method === 'GET' && key in globalThis.__api) {
    const value = globalThis.__api[key];
    const body = JSON.stringify(value);
    return { ok: true, status: 200, text: async () => body };
  }
  return { ok: false, status: 404, text: async () => '{"error":"not_found"}' };
};
"""


def _require_node() -> None:
    if not node_path():
        pytest.skip("node is not installed; the panel does not need it at runtime")


def _sub_event(ha_event_id: str = "ha-1") -> dict:
    return {
        "sub_event_id": "sub-ha",
        "kind": "ha_state",
        "ref": {"kind": "ha_event", "id": ha_event_id},
        "observed_at": T_OPEN,
        "timestamp_uncertainty_s": 0.5,
    }


def _reader_delta(evidence_id: str | None = "evd-1") -> dict:
    return {
        "reader_id": "ct_a",
        "delta_w": 45.0,
        "sigma_w": 1.5,
        "completeness": "complete",
        "evidence_ref": {"kind": "event_evidence", "id": evidence_id}
        if evidence_id
        else None,
    }


def _group(group_id: str = "grp-a", *, revision: int = 2, status: str = "confirmed",
           ha_event_id: str = "ha-1", evidence_id: str | None = "evd-1") -> dict:
    return {
        "group_id": group_id,
        "revision": revision,
        "status": status,
        "opened_at": T_OPEN,
        "closed_at": T_CLOSE,
        "sub_events": [_sub_event(ha_event_id)],
        "reader_deltas": [_reader_delta(evidence_id)],
        "grouping_reasons": ["temporal_overlap"],
        "versions": VT,
    }


def _device_estimate(subject_id: str = "lamp", *, point_w: float | None = 45.0,
                     identifiability: str = "identifiable",
                     status: str = "estimated",
                     group_id: str | None = None) -> dict:
    return {
        "subject_kind": "device",
        "subject_id": subject_id,
        "point_w": point_w,
        "bounds": {
            "lower_w": 0.0 if point_w is not None else None,
            "upper_w": 100.0,
            "basis": "non_negativity",
        },
        "status": status,
        "identifiability": identifiability,
        "group_id": group_id,
        "level": None,
        "method": "joint_delta" if point_w is not None else "none",
        "allocation_rule": None,
        "confidence": {"measurement_quality": 0.9},
        "source_reader_ids": ["ct_a"],
        "evidence_refs": [{"kind": "event_evidence", "id": "evd-1"}],
        "versions": VT,
        "model_version_id": None,
        "updated_at": T_OPEN,
        "provisional": False,
    }


def _group_estimate(group_id: str = "grp-shared", point_w: float | None = 120.0) -> dict:
    return {
        "group_id": group_id,
        "member_ids": ["lamp", "tv"],
        "point_w": point_w,
        "bounds": {"lower_w": 0.0, "upper_w": 200.0, "basis": "group_sum"},
        "identifiability": "group_identifiable",
        "source_reader_ids": ["ct_a"],
        "evidence_refs": [{"kind": "event_evidence", "id": "evd-1"}],
        "versions": VT,
        "updated_at": T_OPEN,
    }


def _record(revision: int = 1, *, previous: str | None = None, reason: str = "initial",
            devices: list[dict] | None = None,
            groups: list[dict] | None = None) -> dict:
    return {
        "record_id": f"rec-{revision}",
        "event_group_id": "grp-a",
        "interpretation_revision": revision,
        "previous_record_id": previous,
        "result": {
            "result_id": f"res-{revision}",
            "event_group_id": "grp-a",
            "event_group_revision": revision,
            "status": "confirmed",
            "device_estimates": devices if devices is not None else [
                _device_estimate(),
                _device_estimate(
                    "tv",
                    point_w=None,
                    identifiability="non_identifiable",
                    status="unknown",
                    group_id="grp-shared",
                ),
            ],
            "group_estimates": groups if groups is not None else [_group_estimate()],
            "unknown_estimates": [],
            "candidates": [],
            "matches": {},
            "residual_w_by_reader": {"ct_a": 0.0},
            "versions": VT,
            "computed_at": T_CLOSE,
        },
        "reason": reason,
        "created_at": T_CLOSE,
    }


def _evidence(evidence_id: str = "evd-1") -> dict:
    return {
        "evidence_id": evidence_id,
        "reader_id": "ct_a",
        "measurement_event_id": "mev-1",
        "window_start": T_WIN_START,
        "window_end": T_WIN_END,
        "samples": [[T_WIN_START, 100.0], [T_WIN_END, 145.0]],
        "baseline_w": 100.0,
        "sigma_w": 1.5,
        "delta_w": 45.0,
        "quality_flags": ["primed"],
        "topology_version_id": "topo-1",
        "finalized": True,
    }


def _ha_event(event_id: str = "ha-1") -> dict:
    return {
        "event_id": event_id,
        "entity_id": "light.lamp",
        "observed_at": T_OPEN,
        "received_at": T_OPEN,
        "from_state": "off",
        "to_state": "on",
        "attributes_delta": {},
        "context_id": "ctx-1",
        "context_parent_id": None,
        "context_user_id": None,
        "linked": True,
    }


def _reading(reader_id: str = "ct_a", power: float | None = 100.0,
             *, current: float | None = 0.5) -> dict:
    return {
        "reader_id": reader_id,
        "observed_at": T_WIN_START,
        "received_at": T_WIN_START,
        "active_power_w": power,
        "current_rms_a": current,
        "voltage_rms_v": 230.4,
        "reactive_power_var": None,
        "power_factor": None,
        "energy_wh": None,
        "phase": "l1",
        "leg": None,
        "voltage_reference_v": None,
        "measurement_type": "instantaneous",
        "measurement_window_ms": 1000,
        "calibration_version": "cal-1",
        "measurement_basis": "ct_measured",
        "quality_flags": [],
        "sequence": 1,
    }


def _health(*, days: int = 0) -> dict:
    return {
        "status": "ok",
        "engine_version": "0.3.0-dev.7",
        "contract_version": "4.4.0",
        "details": {"raw_capture": {"days": days, "enabled": days > 0}},
    }


def _render(api: dict) -> dict:
    _require_node()
    program = (
        "import { renderDebug } from './view-debug.js';\n"
        f"globalThis.__api = {lit(api)};\n"
        "const root = document.createElement('div');\n"
        "document.body.append(root);\n"
        "const ctl = new AbortController();\n"
        "await renderDebug(root, ctl.signal);\n"
        "console.log(JSON.stringify({ text: root.textContent, requests: __requests }));\n"
    )
    return run_esm(program, shim=EVENT_DOM_SHIM + _FETCH_STUB)


def test_debug_empty_state_explains_no_events_and_raw_capture_off() -> None:
    result = _render({
        "/events": [],
        "/runtime-metrics": {"loop_lag_s": {"fast": 0.0}, "event_queue": {"depth": 0}},
        "/health": _health(days=0),
        "/samples": {
            "samples": [],
            "count": 0,
            "reader_id": None,
            "since": None,
            "until": None,
            "limit": 200,
            "raw_capture": {"days": 0, "enabled": False},
        },
    })
    text = result["text"]
    assert "Debug trace" in text
    assert "No event groups to trace" in text
    assert "Raw CT capture" in text
    assert "Off (history comes from the Home Assistant recorder)" in text
    assert "No raw reader samples are stored while capture is off." in text
    assert "0.3.0-dev.7" in text and "4.4.0" in text
    assert "No event groups yet" not in text
    requests = result["requests"]
    assert all(method == "GET" for method, _ in requests), requests
    paths = [path for _, path in requests]
    assert "/events" in paths
    assert "/samples?limit=200" in paths
    assert not any(path.startswith("/events/") for path in paths), paths


def test_debug_full_trace_renders_chain_and_dashes_for_absent_values() -> None:
    group = _group("grp-a", revision=2)
    api = {
        "/events": [group],
        "/events/grp-a": {
            "group_id": "grp-a",
            "group_revision": 2,
            "status": "confirmed",
            "versions": VT,
            "latest_group": group,
            "revisions": [_group("grp-a", revision=1, status="matching")],
            "records": [
                _record(1),
                _record(
                    2,
                    previous="rec-1",
                    reason="window_closed",
                    devices=[
                        _device_estimate("lamp", point_w=45.0),
                        _device_estimate(
                            "tv",
                            point_w=None,
                            identifiability="non_identifiable",
                            status="unknown",
                            group_id="grp-shared",
                        ),
                    ],
                ),
            ],
            "event_evidence": [_evidence()],
            "ha_events": [_ha_event()],
            "members": [
                {
                    "subject_kind": "device",
                    "subject_id": "lamp",
                    "delta_w": 45.0,
                    "sigma_w": 1.5,
                    "reader_id": "ct_a",
                }
            ],
        },
        "/runtime-metrics": {
            "loop_lag_s": {"fast": 0.001, "event": 0.0, "background": 0.0},
            "event_queue": {"depth": 0, "maxsize": 64},
            "persist_queue": {"depth": 1},
            "groups_dropped": 0,
            "groups_superseded": 2,
            "infer_group_calls": 3,
        },
        "/health": _health(days=0),
        "/samples": {
            "samples": [],
            "count": 0,
            "reader_id": "ct_a",
            "since": T_WIN_START,
            "until": T_WIN_END,
            "limit": 200,
            "raw_capture": {"days": 0, "enabled": False},
        },
    }
    result = _render(api)
    text = result["text"]
    # Trace chain card.
    assert "Trace chain" in text
    assert "Home Assistant events" in text
    assert "Reader evidence windows" in text
    assert "Interpretation records" in text
    # HA state change and sub-event.
    assert "light.lamp" in text
    assert "off → on" in text
    assert "ha_event:ha-1" in text
    # Evidence window fields shown verbatim.
    assert "evd-1" in text
    assert "Baseline" in text and "Sigma" in text and "Delta" in text
    assert "100 W" in text
    assert "45.0 W" in text
    assert "1.50 W" in text
    assert "primed" in text
    assert "Retained samples (2)" in text
    # Interpretation records: revisions oldest first with estimates.
    assert "Revision 1" in text and "Revision 2" in text
    assert "Window Closed" in text
    assert "Device estimates" in text and "Group estimates" in text
    assert "device:lamp" in text
    assert "device:tv" in text
    assert "Non-identifiable" in text
    assert "grp-shared" in text
    assert "120 W" in text
    # Absent points/bounds render as em dashes, never as a fabricated zero.
    # Only a present, stored lower bound (0.00 W) may print as zero.
    assert "— – 100 W" in text
    assert "device:tv—— – 100 W" in text
    # Capture off explains the empty raw sample list.
    assert "Off (history comes from the Home Assistant recorder)" in text
    # Only GET reads on the focused window.
    requests = result["requests"]
    assert all(method == "GET" for method, _ in requests), requests
    paths = [path for _, path in requests]
    assert "/events" in paths
    assert "/events/grp-a" in paths
    sample_request = next(path for path in paths if path.startswith("/samples?"))
    assert sample_request.startswith("/samples?reader_id=ct_a&since=")
    assert "&until=" in sample_request and sample_request.endswith("&limit=200")
    assert "/runtime-metrics" in paths and "/health" in paths


def test_debug_raw_capture_on_renders_samples_with_null_fields_as_dash() -> None:
    result = _render({
        "/events": [],
        "/runtime-metrics": {},
        "/health": _health(days=3),
        "/samples": {
            "samples": [_reading("ct_a", None, current=None), _reading("ct_a", 100.0)],
            "count": 2,
            "reader_id": None,
            "since": None,
            "until": None,
            "limit": 200,
            "raw_capture": {"days": 3, "enabled": True},
        },
    })
    text = result["text"]
    assert "On, keeping 3 days" in text
    assert "Raw CT capture is off" not in text
    assert "Active power" in text
    assert "100 W" in text
    assert "0.50" in text
    assert "230.4" in text
    assert "No raw reader samples are stored while capture is off." not in text
    # The null point/current cells are dashes; the stored voltage stays.
    assert "ct_a——230.4l1" in text
    assert "100 W" in text


def test_debug_samples_route_failure_falls_back_to_health_capture_state() -> None:
    result = _render({
        "/events": [],
        "/runtime-metrics": {},
        "/health": _health(days=0),
        # /samples is intentionally absent from the stub API (404).
    })
    text = result["text"]
    assert "Off (history comes from the Home Assistant recorder)" in text
    assert "No event groups to trace" in text


def test_debug_pure_helpers_cover_capture_and_selection() -> None:
    _require_node()
    program = (
        "import { debugCaptureState, debugRawCaptureText, debugChosenGroup, debugSampleFocus } from './view-debug.js';\n"
        f"const off = debugCaptureState({{raw_capture: {{days: 0, enabled: false}}}}, {lit(_health(days=0))});\n"
        f"const fromHealth = debugCaptureState(null, {lit(_health(days=3))});\n"
        "const unknown = debugCaptureState(null, {details: {}});\n"
        "const events = [{group_id: 'g1'}, {group_id: 'g2'}];\n"
        "console.log(JSON.stringify({\n"
        "  off, fromHealth, unknown,\n"
        "  texts: {\n"
        "    unknown: debugRawCaptureText(unknown),\n"
        "    off: debugRawCaptureText(off),\n"
        "    oneDay: debugRawCaptureText({known: true, days: 1, enabled: true}),\n"
        "    threeDays: debugRawCaptureText(fromHealth),\n"
        "    noDays: debugRawCaptureText({known: true, days: null, enabled: true}),\n"
        "  },\n"
        "  chosen: [\n"
        "    debugChosenGroup(events, 'g2'),\n"
        "    debugChosenGroup(events, 'missing'),\n"
        "    debugChosenGroup([], 'g1'),\n"
        "    debugChosenGroup(null, null),\n"
        "  ],\n"
        f"  focusFromEvidence: debugSampleFocus({{event_evidence: [{lit(_evidence())}]}}),\n"
        f"  focusFromGroup: debugSampleFocus({{event_evidence: [], latest_group: {lit(_group())}}}),\n"
        "  focusEmpty: debugSampleFocus({event_evidence: [], latest_group: {reader_deltas: []}}),\n"
        "}));\n"
    )
    result = run_esm(program, shim=EVENT_DOM_SHIM)
    assert result["off"] == {"known": True, "days": 0, "enabled": False}
    assert result["fromHealth"] == {"known": True, "days": 3, "enabled": True}
    assert result["unknown"] == {"known": False, "days": None, "enabled": False}
    assert result["texts"] == {
        "unknown": "—",
        "off": "Off (history comes from the Home Assistant recorder)",
        "oneDay": "On, keeping 1 day",
        "threeDays": "On, keeping 3 days",
        "noDays": "On",
    }
    # dev.45: a selection not in the newest-200 list is returned verbatim so
    # the view fetches its detail instead of silently showing the newest group.
    assert result["chosen"] == ["g2", "missing", None, None]
    assert result["focusFromEvidence"] == {
        "readerId": "ct_a",
        "since": T_WIN_START,
        "until": T_WIN_END,
    }
    assert result["focusFromGroup"] == {
        "readerId": "ct_a",
        "since": T_OPEN,
        "until": T_CLOSE,
    }
    assert result["focusEmpty"] == {"readerId": None, "since": None, "until": None}


def test_router_parses_debug_and_keeps_other_sections() -> None:
    _require_node()
    program = (
        "import { parseHash } from './core.js';\n"
        "const out = {};\n"
        "for (const hash of ['#/debug', '#/matrix', '#/device/light.kitchen', '#/nope']) {\n"
        "  globalThis.location.hash = hash;\n"
        "  out[hash] = parseHash();\n"
        "}\n"
        "console.log(JSON.stringify(out));\n"
    )
    result = run_esm(program, shim=EVENT_DOM_SHIM)
    assert result["#/debug"] == {"view": "debug", "deviceId": None}
    assert result["#/matrix"] == {"view": "matrix", "deviceId": None}
    assert result["#/device/light.kitchen"] == {
        "view": "device",
        "deviceId": "light.kitchen",
    }
    assert result["#/nope"] == {"view": "overview", "deviceId": None}


def test_debug_is_wired_into_the_shell_and_router() -> None:
    shell = (UI_DIR / "index.html").read_text(encoding="utf-8")
    nav = re.search(r"<nav\b[^>]*>(.*?)</nav>", shell, re.DOTALL)
    assert nav is not None
    links = re.findall(r"<a\b[^>]*>", nav.group(1))
    debug_links = [
        link
        for link in links
        if re.search(r"""href\s*=\s*["']#/debug["']""", link)
        and re.search(r"""data-nav\s*=\s*["']debug["']""", link)
    ]
    assert len(debug_links) == 1, debug_links
    for name in ("overview", "devices", "topology", "quality", "diagnostics", "matrix"):
        assert any(f'data-nav="{name}"' in link for link in links), name

    core = (UI_DIR / "core.js").read_text(encoding="utf-8")
    assert "'debug'" in core
    assert "slots.renderDebug(root, signal)" in core

    slots = (UI_DIR / "slots.js").read_text(encoding="utf-8")
    assert "renderDebug: null" in slots

    main = (UI_DIR / "main.js").read_text(encoding="utf-8")
    assert "import { renderDebug } from './view-debug.js';" in main
    assert "renderDebug," in main[main.index("Object.assign(slots,"):]


# --------------------------------------------------------------------------- #
# P1-5 / P2-2: debug readability — spacing, copy id, caps, zero-count chain
# --------------------------------------------------------------------------- #


def _render_dom(api: dict, *, clipboard: bool = False) -> dict:
    """Render the debug view and return DOM probes plus a click helper."""
    _require_node()
    clip_setup = (
        "const copied = [];\n"
        "Object.defineProperty(globalThis, 'navigator', { configurable: true, value: {\n"
        "  clipboard: { writeText: async (text) => { copied.push(String(text)); } },\n"
        "} });\n"
        if clipboard
        else ""
    )
    program = (
        "import { renderDebug } from './view-debug.js';\n"
        f"globalThis.__api = {lit(api)};\n"
        f"{clip_setup}"
        "const root = document.createElement('div');\n"
        "document.body.append(root);\n"
        "const ctl = new AbortController();\n"
        "await renderDebug(root, ctl.signal);\n"
        "const walk = (n, pred, out = []) => {\n"
        "  if (n instanceof Node && pred(n)) out.push(n);\n"
        "  for (const c of n.children || []) walk(c, pred, out);\n"
        "  return out;\n"
        "};\n"
        "const byClass = (cls) => walk(root, (n) => String(n.className || '').split(/\\s+/).includes(cls));\n"
        "const byPage = (name) => walk(root, (n) => n.dataset && n.dataset.debugPage === name);\n"
        "const pager = (name) => byPage(name)[0] || null;\n"
        "const pageRows = (name) => {\n"
        "  const p = pager(name);\n"
        "  if (!p) return [];\n"
        "  return walk(p, (n) => n.tagName === 'tr' && (n.children || []).some((c) => c.tagName === 'td')).map((n) => n.textContent);\n"
        "};\n"
        "const moreButtons = () => walk(root, (n) => n.tagName === 'button' && /^Show \\d+ more$/.test(n.textContent));\n"
        "const buttonByText = (text) => walk(root, (n) => n.tagName === 'button' && n.textContent === text)[0] || null;\n"
        "const clickMore = (name) => {\n"
        "  const p = pager(name);\n"
        "  if (!p) return null;\n"
        "  const b = walk(p, (n) => n.tagName === 'button' && /^Show \\d+ more$/.test(n.textContent))[0];\n"
        "  if (!b) return null;\n"
        "  const label = b.textContent;\n"
        "  b.fire('click');\n"
        "  return label;\n"
        "};\n"
        "const cards = {};\n"
        "for (const c of byClass('card')) {\n"
        "  const h = walk(c, (n) => n.tagName === 'h2')[0];\n"
        "  if (h) cards[h.textContent] = c.textContent;\n"
        "}\n"
        "const dataRows = (p) => walk(p, (n) => n.tagName === 'tr' && (n.children || []).some((c) => c.tagName === 'td'));\n"
        "const groupCell = (() => {\n"
        "  const groups = byPage('event-groups');\n"
        "  if (!groups.length) return null;\n"
        "  const tr = dataRows(groups[0])[0];\n"
        "  return tr ? tr.children[0].textContent : null;\n"
        "})();\n"
        "const selectedOperators = byPage('event-groups')\n"
        "  .flatMap((p) => dataRows(p))\n"
        "  .map((tr) => tr.children[0].children.map((c) => c.textContent));\n"
        "const before = {\n"
        "  groupRows: pageRows('event-groups'),\n"
        "  revisionRows: pageRows('revisions'),\n"
        "  subEventRows: pageRows('sub-events'),\n"
        "  readerDeltaRows: pageRows('reader-deltas'),\n"
        "  memberRows: pageRows('members'),\n"
        "  haRows: pageRows('ha-events'),\n"
        "  rawRows: pageRows('raw-samples'),\n"
        "  recordText: pager('records') ? pager('records').textContent : '',\n"
        "  evidenceText: pager('evidence') ? pager('evidence').textContent : '',\n"
        "  moreCount: moreButtons().length,\n"
        "  moreLabels: moreButtons().map((b) => b.textContent),\n"
        "};\n"
        "const clicked = { eventGroups: clickMore('event-groups'), revisions: clickMore('revisions'), raw: clickMore('raw-samples'), records: clickMore('records'), evidence: clickMore('evidence') };\n"
        "const after = {\n"
        "  groupRows: pageRows('event-groups'),\n"
        "  revisionRows: pageRows('revisions'),\n"
        "  rawRows: pageRows('raw-samples'),\n"
        "  recordText: pager('records') ? pager('records').textContent : '',\n"
        "  evidenceText: pager('evidence') ? pager('evidence').textContent : '',\n"
        "  moreCount: moreButtons().length,\n"
        "};\n"
        "const copy = buttonByText('Copy group id');\n"
        "if (copy) { copy.fire('click'); await new Promise((r) => setTimeout(r, 0)); }\n"
        "console.log(JSON.stringify({\n"
        "  text: root.textContent,\n"
        "  groupCell,\n"
        "  selectedOperators,\n"
        "  hasCopy: Boolean(copy),\n"
        "  copied: typeof copied === 'undefined' ? [] : copied,\n"
        "  before, after, clicked, cards,\n"
        "  requests: __requests,\n"
        "}));\n"
    )
    return run_esm(program, shim=EVENT_DOM_SHIM + _FETCH_STUB)


def _large_debug_api(*, groups: int = 15, revisions: int = 12, sub_events: int = 12,
                     deltas: int = 12, members: int = 12, ha_events: int = 12,
                     evidence: int = 12, records: int = 12, samples: int = 25) -> dict:
    event_rows = [
        _group(f"grp-row-{i:02d}", revision=i + 1)
        for i in range(groups)
    ]
    chosen = event_rows[0]["group_id"]
    revs = [_group(chosen, revision=i + 1) for i in range(revisions)]
    detail = {
        "group_id": chosen,
        "group_revision": revisions,
        "status": "confirmed",
        "versions": VT,
        "latest_group": revs[-1],
        "revisions": revs,
        "records": [
            _record(i + 1, devices=[], groups=[])
            for i in range(records)
        ],
        "event_evidence": [
            _evidence(f"evd-{i:02d}") for i in range(evidence)
        ],
        "ha_events": [
            _ha_event(f"ha-{i:02d}") for i in range(ha_events)
        ],
        "members": [
            {
                "subject_kind": "device",
                "subject_id": f"lamp-{i:02d}",
                "reader_id": "ct_a",
                "delta_w": 10.0 + i,
                "sigma_w": 1.0,
                "member_id": f"member-{i:02d}",
            }
            for i in range(members)
        ],
    }
    detail["latest_group"] = {
        **revs[-1],
        "sub_events": [
            {**_sub_event(f"ha-{i:02d}"), "sub_event_id": f"sub-{i:02d}"}
            for i in range(sub_events)
        ],
        "reader_deltas": [
            {**_reader_delta(f"evd-{i:02d}"), "delta_w": 10.0 + i, "delta_id": f"delta-{i:02d}"}
            for i in range(deltas)
        ],
    }
    return {
        "/events": event_rows,
        f"/events/{chosen}": detail,
        "/runtime-metrics": {},
        "/health": _health(days=0),
        "/samples": {
            "samples": [
                {**_reading("ct_a", 100.0 + i), "sequence": i + 1, "observed_at": f"2026-01-01T12:00:{i:02d}+00:00"}
                for i in range(samples)
            ],
            "count": samples,
            "reader_id": "ct_a",
            "since": T_WIN_START,
            "until": T_WIN_END,
            "limit": 200,
            "raw_capture": {"days": 1, "enabled": True},
        },
    }


def test_debug_selected_badge_is_spaced_and_group_id_can_be_copied() -> None:
    api = _large_debug_api()
    result = _render_dom(api, clipboard=True)
    # The Selected badge is a separate element with a space between it and the
    # group id, so the row does not read "grp-row-00Selected".
    assert result["groupCell"] is not None
    assert "grp-row-00 Selected" in result["groupCell"], result["groupCell"]
    assert "grp-row-00Selected" not in result["groupCell"]
    ops = result["selectedOperators"][0]
    # The raw group id stays in the DOM (hidden until Raw IDs is on), behind
    # the plain "Group 1" label; the Selected badge remains a separate node.
    assert ops[1:] == [" ", "Selected"], ops
    assert "Group 1" in ops[0], ops
    # Copy group id writes the traced group id through the clipboard API.
    assert result["hasCopy"] is True
    assert result["copied"] == ["grp-row-00"], result["copied"]


def test_debug_copy_group_id_does_not_throw_without_clipboard() -> None:
    api = _large_debug_api()
    # No clipboard shim is installed: node's navigator has no clipboard.
    result = _render_dom(api)
    assert result["hasCopy"] is True
    assert result["copied"] == []
    # Still only GET reads.
    assert all(method == "GET" for method, _ in result["requests"]), result["requests"]


def test_debug_chain_lists_are_capped_at_ten_with_show_more() -> None:
    api = _large_debug_api()
    result = _render_dom(api)
    before = result["before"]
    # Every long list starts with ten rows.
    assert len(before["groupRows"]) == 10, before["groupRows"]
    assert len(before["revisionRows"]) == 10
    assert len(before["subEventRows"]) == 10
    assert len(before["readerDeltaRows"]) == 10
    assert len(before["memberRows"]) == 10
    assert len(before["haRows"]) == 10
    assert len(before["rawRows"]) == 10
    # Records and evidence blocks are also capped at ten.
    assert "Revision 10" in before["recordText"]
    assert "Revision 11" not in before["recordText"]
    assert "evd-09" in before["evidenceText"]
    assert "evd-10" not in before["evidenceText"]
    # The eleventh group is not rendered until asked for.
    assert "grp-row-10" not in " ".join(before["groupRows"])
    assert "Show 10 more" in before["moreLabels"], before["moreLabels"]
    assert before["moreCount"] >= 7
    after = result["after"]
    assert len(after["groupRows"]) == 15
    assert any("grp-row-14" in row for row in after["groupRows"])
    assert len(after["revisionRows"]) == 12
    assert len(after["rawRows"]) == 20
    assert "Revision 11" in after["recordText"] and "Revision 12" in after["recordText"]
    assert "evd-11" in after["evidenceText"]
    # Clicking "Show 10 more" never triggers a write or a new fetch.
    assert all(method == "GET" for method, _ in result["requests"]), result["requests"]


def test_debug_trace_chain_hides_zero_count_stages() -> None:
    # Empty debug page: no chain stages at all, just the honest hint.
    empty = _render_dom({"/events": [], "/runtime-metrics": {}, "/health": _health(days=0)})
    chain = empty["cards"].get("Trace chain", "")
    assert "Trace chain" in empty["text"]
    assert "Home Assistant events" not in chain, chain
    assert "Reader evidence windows" not in chain, chain
    assert "Raw reader samples" not in chain, chain
    # Full trace: the nonzero stages remain, the zero raw-sample stage is gone.
    api = _large_debug_api()
    full = _render_dom(api)
    chain_full = full["cards"].get("Trace chain", "")
    assert "Home Assistant events" in chain_full
    assert "Reader evidence windows" in chain_full
    assert "Interpretation records" in chain_full
    # The raw-samples card title still exists, but the chain stage with count 0
    # is omitted when the samples list is empty.
    api_zero = _large_debug_api(samples=0)
    api_zero["/samples"]["raw_capture"] = {"days": 0, "enabled": False}
    no_samples = _render_dom(api_zero)
    chain_no_samples = no_samples["cards"].get("Trace chain", "")
    assert "Home Assistant events" in chain_no_samples
    assert "Raw reader samples" not in chain_no_samples, chain_no_samples


def test_debug_page_labels_its_list_sections() -> None:
    api = _large_debug_api()
    result = _render_dom(api)
    # Every capped list carries a visible section label.
    for heading in ("Stored revisions", "Sub-events", "Reader deltas", "Recorded group members"):
        assert heading in result["text"], heading
    assert "Home Assistant events" in result["text"]
    assert "Reader evidence windows" in result["text"]
    assert "Interpretation records" in result["text"]
    assert "Raw reader samples" in result["text"]
