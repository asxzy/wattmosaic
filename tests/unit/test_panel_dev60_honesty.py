"""dev.60 panel: Round 14 findings — real reader-residual shape on the device
page plus honesty minors.

Failing-first regressions for the six Round 14 panel findings:

1. The device page fetches ``/residuals?reader_id=<encoded>&limit=25`` and
   ``residualDecompositionCard`` learns the real reader-points shape
   ``{points: [...], points_total, limit, unknown_prior, diagnostics}`` alongside
   the global components shape.  A reader-query payload that carries only the
   global ``components`` shape is unusable and omitted quietly (never renders
   other readers' components).  Points are shown newest-first, cut disclosure
   names the true total, null watts stay ``—``, and basis_kind wording is
   reused.  (The companion assertion for the request is in
   ``test_panel_dev58_honesty.py`` item 7.)
2. The device page threads ``/matrix.snapshot_id`` (when present and ``at`` is
   absent) onto ``/matrix/rows/{id}?snapshot_id=<encoded>``; old payloads keep
   the plain URL.
3. ``/events``, ``/help`` and ``/device/<id>`` (known-load path) show the shared
   ``statusBanner`` HA-not-connected card and render no banner when healthy.
   The unknown-id path keeps its exact five base requests.
4. The device page passes ``has_model`` to both ``absentNextStep`` calls so a
   confirmed mapping with a learned model says "no action needed — the circuit
   mapping is confirmed and a learned model exists..." like the Devices card;
   a page without a model keeps "wait for learning".
5. Debug top Attribution names unknown-scope rows on a mixed group with numeric
   device estimates; device-only groups have no unknown clause.
6. Debug per-record block appends the unknown-scope sentence after a device
   table when the revision has unknown rows; none when it has none.
7. Debug all-placeholder Attribution counts device/group placeholders as
   ``P placeholder(s) only`` and adds ``U unknown-scope placeholder(s) only``.
8. Events list carries one coverage note about stored list status vs newest
   detail status (no per-row detail fetch, no mismatch count).
9. A ``confidence: {}`` v3 estimate is treated like all-null (no crash, no
   confidence dimension rows).

Everything executes the shipped ES modules under node.
"""

from __future__ import annotations

import pytest

from tests.unit.panel_harness import lit, node_path, run_esm
from tests.unit.test_panel_dev43_devices import (
    _SHIM,
    _WALK,
    _detail_api,
    _models_payload,
    _render_device,
    _render_devices,
    _row,
)

DEGREE = "°"


def _require_node() -> None:
    if not node_path():
        pytest.skip("node is not installed; the panel does not need it at runtime")


HA_DOWN = {
    "status": "degraded",
    "ha_connected": False,
    "details": {"ha_state": "disconnected"},
}
HA_DOWN_STATUS = {
    "status": "degraded",
    "ha_connected": False,
}
HA_OK = {"status": "ok", "ha_connected": True, "details": {"ha_state": "connected"}}
HA_OK_STATUS = {"status": "ok", "ha_connected": True}


def _points_payload(*, points: list | None = None, total: int | None = 33346,
                    limit: int | None = 25) -> dict:
    if points is None:
        points = [
            {"reader_id": "r1", "at": "2026-12-31T04:47:27Z", "residual_w": 8.0,
             "baseline_w": 6.0, "dynamic_w": 2.0, "noise_sigma_w": 1.0,
             "topology_version_id": "topo-1", "basis": "unknown"},
            {"reader_id": "r1", "at": "2026-12-31T04:47:37Z", "residual_w": 12.0,
             "baseline_w": 10.0, "dynamic_w": 2.0, "noise_sigma_w": 1.0,
             "topology_version_id": "topo-1", "basis": "unknown"},
        ]
    payload: dict = {
        "points": points,
        "unknown_prior": {"scope_reader_id": "r1", "mu_w": 0.0, "sigma_w": 1.0,
                          "lambda_u": 1.0, "step_rate_per_h": 1.0},
        "diagnostics": [],
        "basis_kind": "signed_residual",
    }
    if total is not None:
        payload["points_total"] = total
    if limit is not None:
        payload["limit"] = limit
    return payload


def _console_device_program(device_id: str) -> str:
    from tests.unit.test_panel_dev43_devices import _FETCH as FETCH
    return (
        FETCH
        + _WALK
        + "const __consoleErrors = [];\n"
        + "console.error = (...args) => { __consoleErrors.push(args.map(String).join(' ')); };\n"
        + "import { state } from './core.js';\n"
        + "import { renderDevice } from './view-devices.js';\n"
        + "Object.assign(__api, API);\n"
        + "state.matrix.showRawIds = false;\n"
        + f"state.deviceId = {lit(device_id)};\n"
        + "const root = document.createElement('div'); document.body.append(root);\n"
        + "await renderDevice(root, new AbortController().signal);\n"
        + "console.log(JSON.stringify({ visible: visibleText(root), text: root.textContent, requests: __requests.slice(), consoleErrors: __consoleErrors }));\n"
    )


def _device_api_with_residual(device_id: str, reader: str, payload: dict) -> dict:
    dev = _row(device_id, "Residual Load", "")
    dev["unavailable_reason"] = None
    dev["point_w"] = 6.89
    dev["status"] = "estimated"
    dev["source_reader_ids"] = [reader]
    api = _detail_api(device_id, "Residual Load", reader, "confirmed", [], row=dev)
    api["/residuals"] = payload
    return api


def _device_text_with_residual(payload: dict) -> dict:
    api = _device_api_with_residual("dev_res", "refoss_lights_ct_1", payload)
    program = _console_device_program("dev_res").replace(
        "Object.assign(__api, API);", f"Object.assign(__api, {lit(api)});")
    return run_esm(program, shim=_SHIM)


def _decomp_text(payload: dict) -> str:
    program = (
        _WALK
        + "import { residualDecompositionCard } from './view-devices.js';\n"
        + f"const payload = {lit(payload)};\n"
        + "const card = residualDecompositionCard(payload, null);\n"
        + "console.log(JSON.stringify({ text: card.textContent, headings: walk(card).filter((n) => n.tagName === 'th').map((n) => n.textContent), rows: walk(card).filter((n) => n.tagName === 'tr' && n.children.length && n.children[0].tagName === 'td').map((r) => r.children.map((c) => c.textContent)) }));\n"
    )
    return run_esm(program, shim=_SHIM)


# --------------------------------------------------------------------------- #
# 1. Device page residual decomposition: real reader-points shape
# --------------------------------------------------------------------------- #


def test_device_page_requests_limit_25_and_renders_reader_points_newest_first() -> None:
    _require_node()
    out = _device_text_with_residual(_points_payload())
    assert "/residuals?reader_id=refoss_lights_ct_1&limit=25" in out["requests"], out["requests"]
    assert out["consoleErrors"] == [], out["consoleErrors"]
    text = out["visible"]
    assert "Residual decomposition" in text, text[:3000]
    # The two points' values are rendered (residual/baseline/dynamic/noise).
    assert "12.0 W" in text and "10.0 W" in text and "8.00 W" in text and "6.00 W" in text, text[:3000]
    # Newest first: the 04:47:37 row precedes the 04:47:27 row in the text.
    assert text.index("04:47:37 UTC") < text.index("04:47:27 UTC"), text[:3000]
    # Real total disclosed, never silently truncated.
    assert "Showing latest 2 of 33,346" in text, text[:3000]
    assert "33,344 older points" in text and "not listed here" in text, text[:3000]
    # Basis wording uses basis_kind (signed residual), never "no residual model yet".
    assert "Basis: signed residual — unexplained load (basis_kind signed_residual)" in text, text[:3000]
    assert "no residual model yet" not in text.lower(), text[:3000]


def test_device_page_reader_query_with_only_global_components_is_omitted() -> None:
    _require_node()
    # The static fixture / old engine shape serves the global 500-row components
    # payload for any reader query; the device page must treat it as unusable.
    global_payload = {
        "window_hours": 24.0, "count": 500, "basis_kind": "signed_residual",
        "components": [
            {"reader_id": "r1", "at": "2026-12-31T04:47:37Z", "residual_w": 12.0,
             "baseline_w": 10.0, "dynamic_w": 2.0, "noise_sigma_w": 1.0,
             "basis": "unknown", "basis_kind": "signed_residual"},
        ],
    }
    out = _device_text_with_residual(global_payload)
    assert "Residual decomposition" not in out["visible"], out["visible"][:3000]
    assert out["consoleErrors"] == [], out["consoleErrors"]


def test_residual_card_points_shape_all_shown_no_cut_note_and_null_watts_stay_dash() -> None:
    _require_node()
    payload = _points_payload(
        points=[
            {"reader_id": "r1", "at": "2026-12-31T04:47:37Z", "residual_w": None,
             "baseline_w": None, "dynamic_w": 0.0, "noise_sigma_w": None,
             "basis": "unknown"},
        ],
        total=1,
        limit=25,
    )
    out = _decomp_text(payload)
    text = out["text"]
    assert "Showing all 1 of 1" in text, text
    assert "older points" not in text, text
    # Null residual/baseline/noise are em dashes, never 0 W; the real 0.0 W
    # dynamic stays 0.00 W.
    row = out["rows"][0]
    assert row[1] == "—" and row[2] == "—" and row[4] == "—", row
    assert row[3] == "0.00 W", row
    # Points table has no Reader column when single-reader.
    assert "Reader" not in out["headings"], out["headings"]
    assert out["headings"][:6] == ["Time", "Residual", "Baseline", "Dynamic", "Noise", "Basis"], out["headings"]


def test_residual_card_points_shape_handles_multi_reader_rows_and_absent_total() -> None:
    _require_node()
    payload = _points_payload(
        points=[
            {"reader_id": "r1", "at": "2026-12-31T04:47:27Z", "residual_w": 1.0,
             "baseline_w": 1.0, "dynamic_w": 0.0, "noise_sigma_w": 0.5, "basis": "unknown"},
            {"reader_id": "r2", "at": "2026-12-31T04:47:37Z", "residual_w": 2.0,
             "baseline_w": 2.0, "dynamic_w": 0.0, "noise_sigma_w": 0.5, "basis": "unknown"},
        ],
        total=None,
        limit=None,
    )
    out = _decomp_text(payload)
    text = out["text"]
    # Absent points_total falls back to points.length and says all shown.
    assert "Showing all 2 of 2" in text, text
    assert "Reader" in out["headings"], out["headings"]
    # Newest first across readers.
    assert text.index("04:47:37 UTC") < text.index("04:47:27 UTC"), text


def test_residual_card_components_shape_unchanged_and_empty_points_omits_in_device() -> None:
    _require_node()
    # Global components payload still renders as before (Overview / other callers).
    payload = {
        "window_hours": 24.0, "count": 2, "basis_kind": "signed_residual",
        "components": [
            {"reader_id": "r1", "at": "2026-12-31T04:47:37Z", "residual_w": 12.0,
             "baseline_w": 10.0, "dynamic_w": 2.0, "noise_sigma_w": 1.0,
             "basis": "unknown", "basis_kind": "signed_residual"},
            {"reader_id": "r1", "at": "2026-12-31T04:47:27Z", "residual_w": 8.0,
             "baseline_w": 6.0, "dynamic_w": 2.0, "noise_sigma_w": 1.0,
             "basis": "unknown", "basis_kind": "signed_residual"},
        ],
    }
    out = _decomp_text(payload)
    assert "Reader" in out["headings"], out["headings"]
    assert "Showing all 2 of 2" in out["text"], out["text"]
    # Empty reader points omit the card quietly.
    out2 = _device_text_with_residual({"points": [], "points_total": 0, "limit": 25})
    assert "Residual decomposition" not in out2["visible"], out2["visible"][:2000]
    assert out2["consoleErrors"] == [], out2["consoleErrors"]


def test_device_residual_request_encodes_reader_id_with_limit() -> None:
    _require_node()
    api = _device_api_with_residual("dev_res", "r 1/+x", _points_payload())
    program = _console_device_program("dev_res").replace(
        "Object.assign(__api, API);", f"Object.assign(__api, {lit(api)});")
    out = run_esm(program, shim=_SHIM)
    assert "/residuals?reader_id=r%201%2F%2Bx&limit=25" in out["requests"], out["requests"]


# --------------------------------------------------------------------------- #
# 2. Device page /matrix/rows/{id} pinned with matrix.snapshot_id
# --------------------------------------------------------------------------- #


def _device_api_with_snapshot(matrix_extra: dict) -> dict:
    dev = _row("dev_pin", "Pinned Load", "")
    dev["unavailable_reason"] = None
    dev["point_w"] = 6.89
    dev["status"] = "estimated"
    api = _detail_api("dev_pin", "Pinned Load", "r1", "confirmed", [], row=dev)
    api["/matrix"].update(matrix_extra)
    return api


def test_device_page_requests_matrix_row_pinned_when_snapshot_id_present() -> None:
    _require_node()
    api = _device_api_with_snapshot({"snapshot_id": "snap-abc /+x"})
    program = _console_device_program("dev_pin").replace(
        "Object.assign(__api, API);", f"Object.assign(__api, {lit(api)});")
    out = run_esm(program, shim=_SHIM)
    assert "/matrix/rows/dev_pin?snapshot_id=snap-abc%20%2F%2Bx" in out["requests"], out["requests"]


def test_device_page_requests_matrix_row_plain_without_snapshot_or_with_at_history() -> None:
    _require_node()
    api = _device_api_with_snapshot({})
    program = _console_device_program("dev_pin").replace(
        "Object.assign(__api, API);", f"Object.assign(__api, {lit(api)});")
    out = run_esm(program, shim=_SHIM)
    row_requests = [p for p in out["requests"] if p.startswith("/matrix/rows/dev_pin")]
    assert row_requests == ["/matrix/rows/dev_pin"], out["requests"]
    # A historical at= view keeps the plain URL.
    api2 = _device_api_with_snapshot({"snapshot_id": "snap-abc", "at": "2026-12-31T00:00:00Z"})
    program2 = _console_device_program("dev_pin").replace(
        "Object.assign(__api, API);", f"Object.assign(__api, {lit(api2)});")
    out2 = run_esm(program2, shim=_SHIM)
    row_requests2 = [p for p in out2["requests"] if p.startswith("/matrix/rows/dev_pin")]
    assert row_requests2 == ["/matrix/rows/dev_pin"], out2["requests"]


# --------------------------------------------------------------------------- #
# 3. HA-not-connected banner on /events, /help and /device/<id>
# --------------------------------------------------------------------------- #

_HA_DEVICE_PROGRAM = (
    "import { renderDevice } from './view-devices.js';\n"
    "import { state } from './core.js';\n"
)


def _banner_text(html: str) -> str:
    return html


def test_events_view_shows_ha_down_banner_and_quiet_when_healthy() -> None:
    _require_node()
    from tests.unit.test_panel_events_dev48 import (
        _EVENTS_FETCH,
        _EVENTS_SHIM,
        _events_payload,
    )
    base = _WALK + _EVENTS_FETCH
    program = lambda api: (  # noqa: E731
        base
        + "import { state } from './core.js';\n"
        + "import { renderEvents } from './view-events.js';\n"
        + f"Object.assign(globalThis.__api, {lit(api)});\n"
        + "state.matrix.showRawIds = false;\n"
        + "const root = document.createElement('div'); document.body.append(root);\n"
        + "await renderEvents(root, new AbortController().signal);\n"
        + "const links = walk(root).filter((n) => n.tagName === 'a').map((n) => ({ href: n.attrs.href, text: n.textContent }));\n"
        + "console.log(JSON.stringify({ visible: visibleText(root), text: root.textContent, banners: walk(root).filter((n) => hasClass(n, 'status-banner')).length, links, requests: __requests.slice() }));\n"
    )
    events = _events_payload()
    down = program({"/events": events, "/matrix": None, "/endpoints": None,
                    "/health": HA_DOWN, "/status": HA_DOWN_STATUS})
    out = run_esm(down, shim=_EVENTS_SHIM)
    assert out["banners"] == 1, out["banners"]
    assert "Home Assistant is not connected." in out["visible"], out["visible"][:600]
    assert "WattMosaic cannot see live readings until Home Assistant reconnects." in out["visible"], out["visible"][:900]
    assert any(link["href"] == "#/diagnostics" for link in out["links"]), out["links"]
    ok = program({"/events": events, "/matrix": None, "/endpoints": None,
                  "/health": HA_OK, "/status": HA_OK_STATUS})
    out_ok = run_esm(ok, shim=_EVENTS_SHIM)
    assert out_ok["banners"] == 0, out_ok["banners"]
    assert "Home Assistant is not connected." not in out_ok["visible"]


def test_help_view_shows_ha_down_banner_and_quiet_when_healthy() -> None:
    _require_node()
    from tests.unit.test_panel_help_dev13 import _SHIM as HELP_SHIM
    fetch = r"""
const __requests = [];
globalThis.__api = {};
globalThis.fetch = async (url, init) => {
  const path = String(url).replace(/^.*\/api\/v1/, '');
  __requests.push(path);
  const key = path.split('?')[0];
  if (key in globalThis.__api && globalThis.__api[key] !== null) {
    return { ok: true, status: 200, text: async () => JSON.stringify(globalThis.__api[key]) };
  }
  return { ok: false, status: 404, text: async () => '{"error":"not_found"}' };
};
"""
    base = _WALK + fetch
    program = lambda api: (  # noqa: E731
        base
        + "import { renderHelp } from './view-help.js';\n"
        + f"Object.assign(globalThis.__api, {lit(api)});\n"
        + "const root = document.createElement('div'); document.body.append(root);\n"
        + "await renderHelp(root, new AbortController().signal);\n"
        + "const links = walk(root).filter((n) => n.tagName === 'a').map((n) => ({ href: n.attrs.href, text: n.textContent }));\n"
        + "console.log(JSON.stringify({ visible: visibleText(root), banners: walk(root).filter((n) => hasClass(n, 'status-banner')).length, links, requests: __requests.slice() }));\n"
    )
    down = run_esm(program({"/health": HA_DOWN, "/status": HA_DOWN_STATUS}), shim=HELP_SHIM)
    assert down["banners"] == 1, down["banners"]
    assert "Home Assistant is not connected." in down["visible"], down["visible"][:600]
    assert "WattMosaic cannot see live readings until Home Assistant reconnects." in down["visible"], down["visible"][:900]
    assert any(link["href"] == "#/diagnostics" for link in down["links"]), down["links"]
    assert "/health" in down["requests"] and "/status" in down["requests"], down["requests"]
    ok = run_esm(program({"/health": HA_OK, "/status": HA_OK_STATUS}), shim=HELP_SHIM)
    assert ok["banners"] == 0, ok["banners"]
    assert "Home Assistant is not connected." not in ok["visible"]


def test_help_view_honors_abort_without_rendering() -> None:
    _require_node()
    program = (
        "import { renderHelp } from './view-help.js';\n"
        "const ac = new AbortController(); ac.abort();\n"
        "const root = document.createElement('div');\n"
        "await renderHelp(root, ac.signal);\n"
        "console.log(JSON.stringify({ children: root.children.length }));\n"
    )
    out = run_esm(program, shim=_SHIM)
    assert out["children"] == 0, out


def test_device_page_shows_ha_down_banner_on_known_load_and_keeps_unknown_requests() -> None:
    _require_node()
    dev = _row("dev_banner", "Banner Load", "")
    dev["unavailable_reason"] = None
    dev["point_w"] = 6.89
    dev["status"] = "estimated"
    api = _detail_api("dev_banner", "Banner Load", "r1", "confirmed", [], row=dev)
    api["/health"] = HA_DOWN
    api["/status"] = HA_DOWN_STATUS
    out = _render_device(api, "dev_banner")
    assert "Home Assistant is not connected." in out["visible"], out["visible"][:800]
    assert "WattMosaic cannot see live readings until Home Assistant reconnects." in out["visible"], out["visible"][:1200]
    assert "#/diagnostics" in out["text"] or "Check the Home Assistant connection" in out["visible"]
    # Healthy health renders no banner.
    api_ok = dict(api)
    api_ok["/health"] = HA_OK
    api_ok["/status"] = HA_OK_STATUS
    out_ok = _render_device(api_ok, "dev_banner")
    assert "Home Assistant is not connected." not in out_ok["visible"]
    # Unknown-id path keeps its exact five base requests (no /health).
    out_unknown = _render_device(
        {"/devices": [], "/matrix": {"rows": [], "cells": []}, "/endpoints": [],
         "/diagnostics": None, "/status": None, "/health": HA_DOWN},
        "does_not_exist_xyz",
    )
    assert out_unknown["requests"] == [
        "/devices", "/matrix", "/endpoints", "/diagnostics", "/status",
    ], out_unknown["requests"]
    assert "Home Assistant is not connected." not in out_unknown["visible"]


# --------------------------------------------------------------------------- #
# 4. Device page next-step agrees with the Devices card when a model exists
# --------------------------------------------------------------------------- #


def _theater_row() -> dict:
    row = _row("dev_theater", "Basement Theater Pot Lights", "")
    row["unavailable_reason"] = None
    row["point_w"] = None
    row["status"] = "unknown"
    row["identifiability"] = "insufficient_evidence"
    row["source_reader_ids"] = []
    return row


def test_device_page_next_step_uses_has_model_and_matches_devices_card() -> None:
    _require_node()
    row = _theater_row()
    models = _models_payload("dev_theater", 5)
    api = _detail_api("dev_theater", "Basement Theater Pot Lights", "r1", "confirmed", [], row=row, models=models)
    card_out = _render_devices(api)
    card_text = card_out["cards"]["dev_theater"]
    detail = _render_device(api, "dev_theater")
    expected = "no action needed — the circuit mapping is confirmed and a learned model exists for this load"
    assert expected in card_text, card_text
    assert expected in detail["visible"], detail["visible"][:3000]
    assert "wait for learning" not in detail["visible"], detail["visible"][:3000]


def test_device_page_next_step_without_model_keeps_wait_for_learning() -> None:
    _require_node()
    row = _theater_row()
    api = _detail_api("dev_theater", "Basement Theater Pot Lights", "r1", "confirmed", [], row=row)
    # No learned model anywhere: no /models payload and no diagnostics entry.
    api["/diagnostics"] = {"models": {"available": True, "devices": {}, "subjects": []}}
    detail = _render_device(api, "dev_theater")
    assert "wait for learning" in detail["visible"], detail["visible"][:3000]
    assert "a learned model exists for this load" not in detail["visible"], detail["visible"][:3000]


# --------------------------------------------------------------------------- #
# 5-7. Debug attribution / record-block unknown-scope honesty
# --------------------------------------------------------------------------- #

from tests.unit.test_panel_dev58_honesty import (  # noqa: E402
    _debug_detail,
    _debug_visible,
    _delta_only_unknown_delta,
)


def test_debug_attribution_mixed_numeric_device_numeric_unknown_and_placeholder() -> None:
    _require_node()
    rec = _delta_only_unknown_delta()
    res = rec["result"]
    res["status"] = "confirmed"
    res["device_estimates"] = [{
        "subject_kind": "device", "subject_id": "dev_x", "point_w": 80.9,
        "status": "estimated", "identifiability": "identifiable",
    }]
    res["unknown_estimates"] = [
        {"scope_reader_id": "a", "delta_w": 3.5, "point_w": None, "sigma_w": None},
        {"scope_reader_id": "b", "delta_w": -27.7, "point_w": None, "sigma_w": None},
        {"scope_reader_id": "c", "delta_w": None, "point_w": None, "sigma_w": None},
    ]
    res["candidates"] = [
        {"candidate_id": "cand::device::x", "subject_kind": "device", "subject_id": "dev_x"},
    ]
    res["confirmed_basis"] = {
        "reason": "identified", "step_w": 81.0, "finalized": True,
        "readers": [{"reader_id": "refoss_sub_panel_l1", "delta_w": 81.0,
                     "sigma_w": 1.0, "finalized": True}],
        "candidate_devices": res["candidates"],
    }
    detail = _debug_detail("grp-mixed", group_revision=1, revisions=[1], records=[rec],
                           bases=[res["confirmed_basis"]])
    visible = _debug_visible(detail)["visible"]
    attribution = visible[:visible.index("Stored revisions")]
    assert "Attributed to 1 device estimate" in attribution, attribution
    assert "2 unknown-scope deltas published (no point estimate), 1 placeholder only" in attribution, attribution
    assert "no numeric estimate published" not in attribution, attribution


def test_debug_attribution_numeric_device_only_has_no_unknown_clause() -> None:
    _require_node()
    rec = _delta_only_unknown_delta()
    res = rec["result"]
    res["status"] = "confirmed"
    res["device_estimates"] = [{
        "subject_kind": "device", "subject_id": "dev_x", "point_w": 80.9,
        "status": "estimated", "identifiability": "identifiable",
    }]
    res["unknown_estimates"] = []
    res["confirmed_basis"] = {
        "reason": "identified", "step_w": 81.0, "finalized": True,
        "readers": [{"reader_id": "refoss_sub_panel_l1", "delta_w": 81.0,
                     "sigma_w": 1.0, "finalized": True}],
        "candidate_devices": res["candidates"],
    }
    detail = _debug_detail("grp-devonly", group_revision=1, revisions=[1], records=[rec],
                           bases=[res["confirmed_basis"]])
    visible = _debug_visible(detail)["visible"]
    attribution = visible[:visible.index("Stored revisions")]
    assert "Attributed to 1 device estimate" in attribution, attribution
    assert "unknown-scope" not in attribution, attribution


def _record_detail_with_devices(devices: list, unknowns: list, *, gid: str = "grp-recd",
                                candidates: list | None = None) -> dict:
    from tests.unit.test_panel_dev55_freshness_debug import _record_detail
    detail = _record_detail(unknowns=unknowns, candidates=candidates)
    detail["group_id"] = gid
    detail["latest_group"]["group_id"] = gid
    detail["records"][-1]["result"]["device_estimates"] = devices
    return detail


def _record_block_of(detail: dict) -> str:
    from tests.unit.test_panel_dev55_freshness_debug import _record_block_text
    return _record_block_text(detail)


def test_debug_record_block_with_device_table_appends_numeric_delta_unknown_sentence() -> None:
    _require_node()
    detail = _record_detail_with_devices(
        devices=[{"subject_kind": "device", "subject_id": "dev_a", "point_w": 80.9,
                  "status": "estimated", "identifiability": "identifiable"}],
        unknowns=[
            {"scope_reader_id": "a", "delta_w": 3.5, "point_w": None, "sigma_w": None},
            {"scope_reader_id": "b", "delta_w": -27.7, "point_w": None, "sigma_w": None},
        ],
    )
    block = _record_block_of(detail)
    assert "80.9 W" in block, block[:800]
    assert "2 unknown-scope deltas published (no point estimate)" in block, block[:800]


def test_debug_record_block_with_device_table_appends_all_null_unknown_sentence() -> None:
    _require_node()
    detail = _record_detail_with_devices(
        devices=[{"subject_kind": "device", "subject_id": "dev_a", "point_w": 80.9,
                  "status": "estimated", "identifiability": "identifiable"}],
        unknowns=[
            {"scope_reader_id": "a", "delta_w": None, "point_w": None, "sigma_w": None},
            {"scope_reader_id": "b", "delta_w": None, "point_w": None, "sigma_w": None},
        ],
    )
    block = _record_block_of(detail)
    assert "2 unknown-scope placeholders only (no numeric estimate published)" in block, block[:800]


def test_debug_record_block_with_device_table_and_no_unknowns_has_no_sentence() -> None:
    _require_node()
    detail = _record_detail_with_devices(
        devices=[{"subject_kind": "device", "subject_id": "dev_a", "point_w": 80.9,
                  "status": "estimated", "identifiability": "identifiable"}],
        unknowns=[],
        candidates=[{"candidate_id": "cand::device::a", "subject_kind": "device",
                     "subject_id": "dev_a"}],
    )
    block = _record_block_of(detail)
    assert "80.9 W" in block, block[:800]
    assert "unknown-scope" not in block, block[:800]


def test_debug_attribution_all_placeholder_counts_unknown_placeholders_and_device_placeholder() -> None:
    _require_node()
    rec = _delta_only_unknown_delta()
    res = rec["result"]
    res["status"] = "confirmed"
    res["device_estimates"] = [{
        "subject_kind": "device", "subject_id": "dev_x", "point_w": None,
        "status": "unknown", "identifiability": "insufficient_evidence",
    }]
    res["unknown_estimates"] = [
        {"scope_reader_id": "a", "delta_w": None, "point_w": None, "sigma_w": None},
        {"scope_reader_id": "b", "delta_w": None, "point_w": None, "sigma_w": None},
        {"scope_reader_id": "c", "delta_w": None, "point_w": None, "sigma_w": None},
    ]
    res["confirmed_basis"] = {
        "reason": "no_mapped_candidate", "step_w": 12.0, "finalized": True,
        "readers": [{"reader_id": "refoss_sub_panel_l1", "delta_w": 12.0,
                     "sigma_w": 1.0, "finalized": True}],
        "candidate_devices": [],
    }
    detail = _debug_detail("grp-allnull", group_revision=1, revisions=[1], records=[rec],
                           bases=[res["confirmed_basis"]])
    visible = _debug_visible(detail)["visible"]
    attribution = visible[:visible.index("Stored revisions")]
    assert "no numeric estimate published" in attribution, attribution
    assert "1 device placeholder only" in attribution, attribution
    assert "3 unknown-scope placeholders only" in attribution, attribution
    assert "no_mapped_candidate" in attribution or "no mapped candidate" in attribution
    assert "no watts were invented" in attribution, attribution


def test_debug_attribution_device_placeholder_only_has_no_unknown_clause() -> None:
    _require_node()
    rec = _delta_only_unknown_delta()
    res = rec["result"]
    res["status"] = "confirmed"
    res["device_estimates"] = [{
        "subject_kind": "device", "subject_id": "dev_x", "point_w": None,
        "status": "unknown", "identifiability": "insufficient_evidence",
    }]
    res["unknown_estimates"] = []
    res["confirmed_basis"] = {
        "reason": "no_mapped_candidate", "step_w": 12.0, "finalized": True,
        "readers": [{"reader_id": "refoss_sub_panel_l1", "delta_w": 12.0,
                     "sigma_w": 1.0, "finalized": True}],
        "candidate_devices": [],
    }
    detail = _debug_detail("grp-phonly", group_revision=1, revisions=[1], records=[rec],
                           bases=[res["confirmed_basis"]])
    visible = _debug_visible(detail)["visible"]
    attribution = visible[:visible.index("Stored revisions")]
    assert "no numeric estimate published" in attribution, attribution
    assert "1 device placeholder only" in attribution, attribution
    assert "unknown-scope" not in attribution, attribution


# --------------------------------------------------------------------------- #
# 8. Events list coverage note (list status vs newest detail status)
# --------------------------------------------------------------------------- #

EVENTS_COVERAGE_NOTE = (
    "Each row shows the stored list status at the time the list was read; "
    "open the trace to see the newest detail status, which can differ for a "
    "group that closed after the list was taken."
)


def test_events_list_shows_one_status_coverage_note_without_detail_fetches() -> None:
    _require_node()
    from tests.unit.test_panel_events_dev48 import _events_payload, _render_events
    out = _render_events({"/events": _events_payload(), "/matrix": None, "/endpoints": None})
    assert EVENTS_COVERAGE_NOTE in out["visible"], out["visible"][:2000]
    assert out["visible"].count(EVENTS_COVERAGE_NOTE) == 1, out["visible"][:2000]
    # No per-row detail fetches and no mismatch count.
    paths = [path for _, path in out["requests"]]
    assert not any(path.startswith("/events/") for path in paths), paths
    assert "mismatch" not in out["visible"].lower(), out["visible"][:2000]


# --------------------------------------------------------------------------- #
# 9. confidence: {} is treated like all-null (no crash, no confidence rows)
# --------------------------------------------------------------------------- #


def test_v3_device_estimate_card_and_source_card_tolerate_empty_confidence_object() -> None:
    _require_node()
    from tests.unit.test_panel_dev38_negatives import _reinterpreted_estimate
    estimate = _reinterpreted_estimate()
    assert estimate["confidence"] == {}
    row = _row("dev_emptyconf", "Empty Confidence", "")
    row["confidence"] = {}
    row["unavailable_reason"] = None
    api = _detail_api("dev_emptyconf", "Empty Confidence", "refoss_lights_ct1", "confirmed", [], row=row)
    out = _render_device(api, "dev_emptyconf")
    assert "NaN" not in out["text"] and "undefined" not in out["text"], out["text"][:2000]
    assert "Measurement quality" not in out["text"], out["text"][:2000]
    assert "Freshness" not in out["text"], out["text"][:2000]
    # The rebuilt product-view card with confidence: {} does not crash either.
    program = (
        "import { deviceSourceCard, v3DeviceEstimateCard } from './view-devices.js';\n"
        "import { deviceEstimate } from './labels.js';\n"
        f"const raw = {lit(estimate)};\n"
        "const adapted = deviceEstimate(raw, {});\n"
        "const card = deviceSourceCard({ v3: true, source: 'unknown', method: 'none', status: 'unknown', identifiability: 'insufficient_evidence', confidence: {} }, adapted);\n"
        "const est = v3DeviceEstimateCard(adapted);\n"
        "console.log(JSON.stringify({ source: card.textContent, estimate: est.textContent }));\n"
    )
    rendered = run_esm(program, shim=_SHIM)
    assert "NaN" not in rendered["source"] and "undefined" not in rendered["source"], rendered["source"]
    assert "NaN" not in rendered["estimate"] and "undefined" not in rendered["estimate"], rendered["estimate"]
    assert "Measurement quality" not in rendered["source"], rendered["source"]
    assert "Freshness" not in rendered["source"], rendered["source"]
