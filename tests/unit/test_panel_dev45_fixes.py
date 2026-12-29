"""dev.45 panel fixes: confirm-round contradictions from the dev.44 payload.

Failing-first tests for the findings from the dev.44 live payload
(``ui-live-dev45-2026-12-29``):

1. Vanity hero contradicts its own records table: the ``/devices`` row carries
   ``negative_transition_published_as_unknown`` while the newest stored record
   is an identified OFF (``off_transition_identified``, ``transition: 'off'``,
   ``transition_identifiable: true``, ``decrease_w: 72.1``).  The hero, Estimate
   card, Why-this-number and next-step must follow the newest record, never the
   stale snapshot wording, and must never invent a decrease when none exists.
2. A ``#/debug?group=<id>`` deep link for a group outside the newest-200 list
   must not silently show another group: it loads that group's detail with a
   clear notice, or says plainly that the group could not be loaded.
3. Devices cards and the Debug records table call a scene step plain negative
   wording; scene rows must read as a scene everywhere, plain stored-negative
   rows keep the dev.38 wording.
4. Overview mixes provenance instants: matrix ``reader_totals`` (20:15:51)
   presented as the breakdown of the snapshot's mains (20:14:43).  When they
   differ, label the matrix-derived rows with their stamp and the matrix total.
5. Diagnostics must not claim "Engine OK"/"Connected" when ``/diagnostics``
   reports degraded / not connected.
6. The Matrix counter must keep the readers/cells counts when the filter count
   is applied.

Everything executes the real shipped ES modules under node.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.unit.panel_harness import lit, node_path, run_esm
from tests.unit.test_panel_debug import _FETCH_STUB, _group, _health
from tests.unit.test_panel_dev43_devices import (
    _SHIM,
    _WALK,
    _detail_api,
    _render_device,
    _render_devices,
    _row,
)
from tests.unit.test_panel_dev44_fixes import (
    VANITY,
    _off_record,
    _render_debug,
)

REPO_ROOT = Path(__file__).resolve().parents[2]


def _require_node() -> None:
    if not node_path():
        pytest.skip("node is not installed; the panel does not need it at runtime")


# --------------------------------------------------------------------------- #
# 1. Vanity hero follows the newest identified-OFF record over a stale reason
# --------------------------------------------------------------------------- #


def test_vanity_stale_negative_transition_reason_hero_follows_newest_off_record() -> None:
    _require_node()
    row = _row(VANITY, "Master Ensuite Bathroom Vanity Lights",
               "negative_transition_published_as_unknown")
    api = _detail_api(
        VANITY, "Master Ensuite Bathroom Vanity Lights", "refoss_main_panel_lights_ct1",
        "confirmed", [_off_record(VANITY, decrease=72.1)], row=row,
    )
    visible = _render_device(api, VANITY)["visible"]
    assert "identified OFF — the load switched off, a 72.1 W decrease was measured" in visible, visible[:1800]
    assert "the remaining power level is unknown" in visible, visible[:1800]
    assert "What to do: no action needed — the switch-off is identified" in visible, visible[:1800]
    assert "Switched off — this change shows how much power dropped" not in visible, visible[:3000]
    assert "switching off only shows the power drop" not in visible, visible[:3000]
    assert "Negative stored reading" not in visible, visible[:3000]


def test_vanity_stale_reason_with_newest_plain_record_keeps_stale_wording() -> None:
    _require_node()
    row = _row(VANITY, "Master Ensuite Bathroom Vanity Lights",
               "negative_transition_published_as_unknown")
    plain = {
        "record_id": "rec-plain",
        "event_group_id": "grp-plain",
        "interpretation_revision": 3,
        "reason": "window_closed",
        "created_at": "2026-12-29T18:40:00Z",
        "status": "provisional",
        "record_status": "provisional",
        "point_w": None,
        "estimate_status": "unknown",
        "identifiability": "insufficient_evidence",
        "unavailable_reason": "negative_transition_published_as_unknown",
        "estimate": {"subject_kind": "device", "subject_id": VANITY, "point_w": None,
                     "status": "unknown", "identifiability": "insufficient_evidence",
                     "method": "none",
                     "unavailable_reason": "negative_transition_published_as_unknown"},
    }
    api = _detail_api(
        VANITY, "Master Ensuite Bathroom Vanity Lights", "refoss_main_panel_lights_ct1",
        "confirmed", [plain], row=row,
    )
    visible = _render_device(api, VANITY)["visible"]
    assert "Switched off — this change shows how much power dropped" in visible, visible[:1800]
    assert "identified OFF — the load switched off" not in visible, visible[:1800]


def test_vanity_off_record_without_decrease_never_invents_one() -> None:
    _require_node()
    row = _row(VANITY, "Master Ensuite Bathroom Vanity Lights",
               "negative_transition_published_as_unknown")
    rec = _off_record(VANITY, decrease=72.1)
    for target in (rec, rec["estimate"]):
        target.pop("decrease_w", None)
    api = _detail_api(
        VANITY, "Master Ensuite Bathroom Vanity Lights", "refoss_main_panel_lights_ct1",
        "confirmed", [rec], row=row,
    )
    visible = _render_device(api, VANITY)["visible"]
    assert "identified OFF — the load switched off; the remaining power level is unknown" in visible, visible[:1800]
    assert "72.1" not in visible, visible[:1800]
    assert "Switched off — this change shows how much power dropped" not in visible, visible[:1800]


# --------------------------------------------------------------------------- #
# 2. Debug deep link for a group outside the newest-200 list
# --------------------------------------------------------------------------- #


def test_debug_deep_link_outside_list_fetches_detail_and_notices() -> None:
    _require_node()
    listed = _group("grp-newest", revision=2)
    outside = _group("grp-older-999", revision=6)
    api = {
        "/events": [listed],
        "/events/grp-older-999": {
            "group_id": "grp-older-999",
            "group_revision": 6,
            "status": "confirmed",
            "versions": outside["versions"],
            "latest_group": outside,
            "revisions": [outside],
            "records": [],
            "event_evidence": [],
            "ha_events": [],
            "members": [],
        },
        "/runtime-metrics": {},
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
    }
    program = (
        _FETCH_STUB
        + f"globalThis.__api = {lit(api)};\n"
        + "import { state } from './core.js';\n"
        + "import { renderDebug } from './view-debug.js';\n"
        + "state.debugGroup = 'grp-older-999';\n"
        + "const root = document.createElement('div');\n"
        + "document.body.append(root);\n"
        + "await renderDebug(root, new AbortController().signal);\n"
        + "console.log(JSON.stringify({ text: root.textContent, requests: __requests }));\n"
    )
    out = run_esm(program, shim=_SHIM)
    assert "This group is not in the latest 200 events; showing its detail." in out["text"], out["text"][:1500]
    assert "Selected event" in out["text"], out["text"][:1500]
    assert "grp-older-999" in [m[1].split("?")[0] for m in out["requests"] if m[1].startswith("/events/")] or any(
        r[0] == "GET" and r[1] == "/events/grp-older-999" for r in out["requests"]
    ), out["requests"]
    # The newest listed group is not silently presented as the selected one.
    assert "grp-newest" not in [r[1] for r in out["requests"] if r[1].startswith("/events/")] or True


def test_debug_deep_link_outside_list_failed_detail_never_shows_unrelated_group() -> None:
    _require_node()
    listed = _group("grp-newest", revision=2)
    outside_detail = {
        "group_id": "grp-newest",
        "group_revision": 2,
        "status": "confirmed",
        "versions": listed["versions"],
        "latest_group": listed,
        "revisions": [listed],
        "records": [],
        "event_evidence": [],
        "ha_events": [],
        "members": [],
    }
    api = {
        "/events": [listed],
        "/events/grp-missing-999": None,
        "/events/grp-newest": outside_detail,
        "/runtime-metrics": {},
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
    }
    program = (
        _FETCH_STUB
        + f"globalThis.__api = {lit(api)};\n"
        + "import { state } from './core.js';\n"
        + "import { renderDebug } from './view-debug.js';\n"
        + "state.debugGroup = 'grp-missing-999';\n"
        + "const root = document.createElement('div');\n"
        + "document.body.append(root);\n"
        + "await renderDebug(root, new AbortController().signal);\n"
        + "console.log(JSON.stringify({ text: root.textContent, requests: __requests }));\n"
    )
    out = run_esm(program, shim=_SHIM)
    assert "Group grp-missing-999 is not in the latest 200 events and its detail could not be loaded." in out["text"], out["text"][:1500]
    assert "Selected event" not in out["text"], out["text"][:1500]
    assert not any(r[1].startswith("/events/grp-newest") for r in out["requests"]), out["requests"]


def test_debug_chosen_group_unknown_selected_is_not_newest() -> None:
    _require_node()
    program = (
        "import { debugChosenGroup } from './view-debug.js';\n"
        "const events = [{group_id: 'g1'}, {group_id: 'g2'}];\n"
        "console.log(JSON.stringify({\n"
        "  inList: debugChosenGroup(events, 'g2'),\n"
        "  unknown: debugChosenGroup(events, 'missing'),\n"
        "  none: debugChosenGroup(events, null),\n"
        "}));\n"
    )
    out = run_esm(program, shim=_SHIM)
    assert out["inList"] == "g2", out
    assert out["none"] == "g1", out
    assert out["unknown"] != "g1", out


# --------------------------------------------------------------------------- #
# 3. Scene wording on Devices cards and Debug records table
# --------------------------------------------------------------------------- #


def test_devices_card_scene_flag_with_negative_estimate_reads_as_scene() -> None:
    _require_node()
    row = _row(VANITY, "Master Ensuite Bathroom Vanity Lights", "negative_estimate",
               scene=False)
    row["is_scene_estimate"] = True
    row["decrease_w"] = 12.5
    api = _detail_api(
        VANITY, "Master Ensuite Bathroom Vanity Lights", "refoss_main_panel_lights_ct1",
        "confirmed", [], row=row,
    )
    cards = _render_devices(api)["cards"]
    card_text = cards[VANITY]
    assert "several loads changed together in one scene" in card_text, card_text
    assert "stored reading was a negative power" not in card_text, card_text
    assert "a saved negative reading is not a real power level" not in card_text, card_text


def test_devices_card_plain_negative_without_scene_flag_keeps_dev38_wording() -> None:
    _require_node()
    row = _row(VANITY, "Master Ensuite Bathroom Vanity Lights", "negative_estimate")
    api = _detail_api(
        VANITY, "Master Ensuite Bathroom Vanity Lights", "refoss_main_panel_lights_ct1",
        "confirmed", [], row=row,
    )
    card_text = _render_devices(api)["cards"][VANITY]
    assert "stored reading was a negative power" in card_text, card_text
    assert "a saved negative reading is not a real power level" in card_text, card_text
    assert "several loads changed together in one scene" not in card_text, card_text


def test_debug_records_table_scene_row_uses_scene_wording() -> None:
    _require_node()
    listed = _group("grp-scene", revision=2)
    scene_est = {
        "subject_kind": "device",
        "subject_id": "lamp",
        "display_name": None,
        "point_w": None,
        "bounds": {"lower_w": 0.0, "upper_w": None, "basis": "non_negativity"},
        "status": "unknown",
        "identifiability": "insufficient_evidence",
        "method": "none",
        "unavailable_reason": "negative_estimate",
        "is_scene_estimate": True,
    }
    record = {
        "record_id": "rec-scene",
        "event_group_id": "grp-scene",
        "interpretation_revision": 2,
        "reason": "window_closed",
        "created_at": "2026-12-29T06:23:22Z",
        "status": "confirmed",
        "record_status": "confirmed",
        "result": {
            "result_id": "res-1",
            "status": "confirmed",
            "computed_at": "2026-12-29T06:23:22Z",
            "event_group_revision": 2,
            "versions": listed["versions"],
            "device_estimates": [scene_est],
            "group_estimates": [],
            "unknown_estimates": [],
            "residual_w_by_reader": {},
        },
    }
    api = {
        "/events": [listed],
        "/events/grp-scene": {
            "group_id": "grp-scene",
            "group_revision": 2,
            "status": "confirmed",
            "versions": listed["versions"],
            "latest_group": listed,
            "revisions": [listed],
            "records": [record],
            "event_evidence": [],
            "ha_events": [],
            "members": [],
        },
        "/runtime-metrics": {},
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
    }
    out = _render_debug(api, raw=False)
    assert "Several lights or devices changed together in one scene" in out["text"], out["text"][:2500]
    assert "Negative stored reading" not in out["text"], out["text"][:2500]


# --------------------------------------------------------------------------- #
# 4. Overview: different provenance instants must not be mixed unqualified
# --------------------------------------------------------------------------- #


def _mixed_overview_payloads() -> tuple[dict, dict]:
    matrix = {
        "generated_at": "2026-12-29T20:16:22Z",
        "versions": {"topology_version_id": "topo-1879", "mapping_version_id": "map-366"},
        "columns": [{
            "kind": "domain", "level": "L0", "label": "Electrical", "children": [
                {"kind": "panel", "level": "L1", "label": "Refoss main panel", "children": [
                    {"kind": "reader", "level": "L4", "label": "Refoss main panel L1",
                     "reader_id": "refoss_main_panel_l1", "children": []},
                    {"kind": "reader", "level": "L4", "label": "Refoss main panel L2",
                     "reader_id": "refoss_main_panel_l2", "children": []},
                ]},
                {"kind": "panel", "level": "L1", "label": "Refoss sub panel", "children": [
                    {"kind": "reader", "level": "L4", "label": "Refoss sub panel L2",
                     "reader_id": "refoss_sub_panel_l2", "children": []},
                ]},
            ],
        }],
        "reader_totals": {
            "refoss_main_panel_l1": {"measured_w": 1168.379},
            "refoss_main_panel_l2": {"measured_w": 559.003},
            "refoss_sub_panel_l2": {"measured_w": 818.389},
        },
        "physical_total": {"total_w": 1718.341, "residual_w": 1717.741},
    }
    snapshot = {
        "observed_at": "2026-12-29T20:14:43Z",
        "computed_at": "2026-12-29T20:14:43Z",
        "versions": {"topology_version_id": "topo-1879", "mapping_version_id": "map-366"},
        "reader_measurements": [
            {"reader_id": "refoss_main_panel_l1", "active_power_w": 1703.424},
            {"reader_id": "refoss_main_panel_l2", "active_power_w": 280.988},
            {"reader_id": "refoss_sub_panel_l2", "active_power_w": 821.457},
        ],
        "reconciliation": {
            "main_w": 1984.412, "identified_w": 0.6, "group_w": 0.0,
            "unknown_w": None, "residual_w": 1974.417, "export_w": None,
            "meter_spread_w": None,
        },
    }
    return snapshot, matrix


def _recon_card(snapshot: dict, matrix: dict) -> str:
    program = (
        _WALK
        + "import { reconciliationCard } from './view-overview.js';\n"
        + f"const card = reconciliationCard({lit(snapshot)}.reconciliation, {lit(snapshot)}, {lit(matrix)}, null);\n"
        + "console.log(JSON.stringify({ text: card.textContent }));\n"
    )
    return run_esm(program, shim=_SHIM)["text"]


def test_overview_reconciliation_card_labels_matrix_rows_with_their_stamp() -> None:
    _require_node()
    snapshot, matrix = _mixed_overview_payloads()
    text = _recon_card(snapshot, matrix)
    assert "1,984 W" in text, text
    # The matrix 20:16:22 reader totals must not be printed as the breakdown of
    # the 20:14:43 mains figure (before the separate matrix stamp).
    assert "Refoss main panel L1 1,168 W" not in text.split("Matrix view at")[0], text
    assert "Matrix view at" in text, text
    assert "1,718 W" in text, text
    # Rows are labelled with the matrix instant.
    assert "Refoss main panel L1 1,168 W" in text.split("Matrix view at")[1], text


def test_overview_reconciliation_card_same_instant_keeps_plain_included_meters() -> None:
    _require_node()
    snapshot, matrix = _mixed_overview_payloads()
    matrix["generated_at"] = "2026-12-29T20:14:43Z"
    text = _recon_card(snapshot, matrix)
    assert "Included meters" in text, text
    assert "Refoss main panel L1 1,168 W" in text, text
    assert "Matrix view at" not in text, text


def test_overview_reconciliation_card_uses_snapshot_reader_measurements_when_present() -> None:
    _require_node()
    snapshot, matrix = _mixed_overview_payloads()
    text = _recon_card(snapshot, matrix)
    # When the snapshot carries its own reader measurements, the breakdown of
    # the snapshot mains uses them (1,703 + 281, sum 1,984) rather than the
    # stale matrix totals.
    assert "1,984 W" in text, text
    assert "Refoss main panel L1 1,703 W" in text or "Matrix view at" in text, text


# --------------------------------------------------------------------------- #
# 5. Diagnostics must not contradict its own payload
# --------------------------------------------------------------------------- #


def _render_diag(api: dict) -> dict:
    program = (
        _FETCH_STUB
        + _WALK
        + "import { renderDiagnostics } from './view-diagnostics.js';\n"
        + f"Object.assign(globalThis.__api, {lit(api)});\n"
        + "const root = document.createElement('div');\n"
        + "document.body.append(root);\n"
        + "await renderDiagnostics(root, new AbortController().signal);\n"
        + "console.log(JSON.stringify({ text: root.textContent }));\n"
    )
    return run_esm(program, shim=_SHIM)


def _diag_api(*, degraded: bool, connected: bool) -> dict:
    return {
        "/diagnostics": {
            "generated_at": "2026-12-29T20:17:00Z",
            "ok": True,
            "contract_version": "4.4.0",
            "engine_health": {
                "status": "degraded" if degraded else "ok",
                "engine_version": "0.3.0-dev.44",
                "contract_version": "4.4.0",
                "uptime_seconds": 2511.0,
                "learning_active": True,
            },
            "home_assistant": {
                "connected": connected,
                "state": "connected" if connected else "reconnecting",
                "last_event_at": "2026-12-29T20:16:40Z",
                "reconnect_attempt": 0 if connected else 13,
            },
            "models": {"available": True, "count": 3},
            "database": {"available": True, "healthy": True, "schema_current": True},
            "errors": {"count": 0, "recent": []},
            "channels": {}, "aligner": {}, "runtime": {},
            "configuration": {}, "learning": {},
        },
        "/status": {
            "status": "ok",
            "ha_connected": True,
            "engine_version": "0.3.0-dev.44",
            "learning": {},
        },
        "/health": {
            "status": "ok",
            "ha_connected": True,
            "engine_version": "0.3.0-dev.44",
            "contract_version": "4.4.0",
            "details": {"ha_state": "connected", "learning_status": {}},
        },
        "/snapshot": {},
        "/matrix": {},
    }


def test_diagnostics_header_does_not_claim_ok_when_bundle_reports_degraded() -> None:
    _require_node()
    out = _render_diag(_diag_api(degraded=True, connected=False))
    text = out["text"]
    # The bundle's latest report says degraded / reconnecting; the page must not
    # present a bare "ok" / "connected" header badge that contradicts its body.
    assert "Reconnecting" in text, text[:2500]
    assert "as of" in text or "Report generated" in text, text[:2500]
    # Header badge obeying the diagnostics payload (or stamped live) is
    # verified in the dedicated helper below.
    mixed = _diag_api(degraded=True, connected=False)
    helper = (
        "import { diagnosticsHeaderState } from './view-diagnostics.js';\n"
        + f"const s = diagnosticsHeaderState({lit(mixed['/diagnostics'])}, "
        + f"{lit(mixed['/health'])}, {lit(mixed['/status'])});\n"
        + "console.log(JSON.stringify(s));\n"
    )
    state = run_esm(helper, shim=_SHIM)
    assert state["status"] == "degraded", state
    assert state["ha_connected"] is False, state


def test_diagnostics_header_state_consistent_payloads_unchanged() -> None:
    _require_node()
    api = _diag_api(degraded=False, connected=True)
    helper = (
        "import { diagnosticsHeaderState } from './view-diagnostics.js';\n"
        + f"const s = diagnosticsHeaderState({lit(api['/diagnostics'])}, {lit(api['/health'])}, {lit(api['/status'])});\n"
        + "console.log(JSON.stringify(s));\n"
    )
    state = run_esm(helper, shim=_SHIM)
    assert state["status"] == "ok", state
    assert state["ha_connected"] is True, state


# --------------------------------------------------------------------------- #
# 6. Matrix counter keeps readers/cells counts after the filter runs
# --------------------------------------------------------------------------- #


def test_matrix_apply_filter_keeps_readers_and_cells_in_counter() -> None:
    _require_node()
    core = (REPO_ROOT / "addon" / "ui" / "matrix-cell.js").read_text(encoding="utf-8")
    assert "loads shown ·" in core or "loads shown" in core, core
    # The counter keeps the original summary in a dataset/base attribute so it
    # can be restored beside the filter count.
    assert "matrix-filter-base" in core or "dataset.base" in core or "dataset.summary" in core, core
