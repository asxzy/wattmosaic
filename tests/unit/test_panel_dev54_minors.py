"""dev.54 panel minors: failing-first tests for the Round 11 panel findings
(F3-F10).

Every test executes the shipped ES modules under node against inline fixtures
we control; additive engine fields are optional so dev.53 payloads keep
rendering.  Nothing here depends on the parallel engine branches.
"""

from __future__ import annotations

import pytest

from tests.unit.panel_harness import EVENT_DOM_SHIM, lit, node_path, run_esm
from tests.unit.test_panel_dev43_devices import (
    _SHIM,
    _WALK,
    _detail_api,
    _render_device,
    _render_devices,
    _row,
    _tree,
)
from tests.unit.test_panel_dev46_fixes import (
    LIGHTS_READER,
    _numeric_row,
)
from tests.unit.test_panel_dev53_honesty import (
    _debug_api_for,
    _debug_program,
    _shim,
)

READER = "refoss_main_panel_upper_floor_furance"
UNPLACED = "dev_auto_unknown_model_40a6a7"


def _require_node() -> None:
    if not node_path():
        pytest.skip("node is not installed; the panel does not need it at runtime")


# --------------------------------------------------------------------------- #
# F3: primed-only Debug copy does not claim "no finalized evidence"
# --------------------------------------------------------------------------- #


def _primed_detail(*, finalized: bool, record_status: str = "confirmed") -> dict:
    return {
        "group_id": "grp-primed",
        "group_revision": 1,
        "status": "unresolved",
        "confirmation_state": None,
        "confirmed_basis": None,
        "window_end_clamped": False,
        "versions": {"topology_version_id": "topo-1", "mapping_version_id": "map-1"},
        "latest_group": {
            "group_id": "grp-primed", "revision": 1, "status": "unresolved",
            "opened_at": "2026-12-30T13:36:20Z", "closed_at": "2026-12-30T13:38:40Z",
            "sub_events": [], "grouping_reasons": ["primed_only_evidence"],
            "reader_deltas": [{"reader_id": READER, "delta_w": 153.04, "sigma_w": 3.0,
                               "completeness": "complete"}],
        },
        "revisions": [{"revision": 1, "status": "unresolved"}],
        "records": [
            {"record_id": "rec-1", "interpretation_revision": 1, "reason": "initial",
             "created_at": "2026-12-30T13:36:21Z",
             "result": {"status": "provisional", "computed_at": "2026-12-30T13:36:21Z",
                        "device_estimates": [], "group_estimates": [],
                        "unknown_estimates": [], "candidates": [], "matches": {},
                        "residual_w_by_reader": {}}},
            {"record_id": "rec-2", "interpretation_revision": 2, "reason": "window_closed",
             "created_at": "2026-12-30T13:38:41Z",
             "result": {"status": record_status, "computed_at": "2026-12-30T13:38:41Z",
                        "device_estimates": [], "group_estimates": [],
                        "unknown_estimates": [], "candidates": [], "matches": {},
                        "residual_w_by_reader": {}}},
        ],
        "event_evidence": [{
            "evidence_id": "evd-1", "reader_id": READER,
            "window_start": "2026-12-30T13:36:20Z", "window_end": "2026-12-30T13:38:40Z",
            "delta_w": 153.04, "sigma_w": 3.0, "quality_flags": ["primed"],
            "finalized": finalized,
        }],
        "ha_events": [], "members": [],
    }


def test_debug_finalized_primed_row_never_says_no_finalized_evidence() -> None:
    _require_node()
    detail = _primed_detail(finalized=True)
    out = run_esm(_debug_program(_debug_api_for(detail), "grp-primed"), shim=_shim())
    visible = out["visible"]
    assert "Not confirmed" in visible, visible[:3000]
    assert "primed evidence only" in visible.lower(), visible[:3000]
    # F3: the row says Finalized; the note must not claim "no finalized evidence".
    assert "no finalized evidence" not in visible.lower(), visible[:3000]
    assert "primed seed" in visible.lower() or "not a measured switch" in visible.lower(), visible[:3000]
    # Stored record (Confirmed) is named separately from the read-layer status.
    assert "read-layer status Unresolved" in visible, visible[:3000]
    assert "stored record: Confirmed" in visible, visible[:3000]
    assert "stored status Unresolved" not in visible, visible[:3000]


def test_debug_unfinalized_primed_row_is_not_confirmed_and_says_unfinalized() -> None:
    _require_node()
    detail = _primed_detail(finalized=False)
    out = run_esm(_debug_program(_debug_api_for(detail), "grp-primed"), shim=_shim())
    visible = out["visible"]
    assert "Not confirmed" in visible, visible[:3000]
    assert "primed evidence only" in visible.lower(), visible[:3000]
    assert "no finalized evidence" not in visible.lower(), visible[:3000]
    assert "not finalized" in visible.lower(), visible[:3000]


def test_debug_primed_badge_does_not_name_stored_record_when_it_agrees() -> None:
    _require_node()
    detail = _primed_detail(finalized=True, record_status="unresolved")
    out = run_esm(_debug_program(_debug_api_for(detail), "grp-primed"), shim=_shim())
    visible = out["visible"]
    assert "read-layer status Unresolved" in visible, visible[:3000]
    assert "stored record: Confirmed" not in visible, visible[:3000]
    assert "stored status Unresolved" not in visible, visible[:3000]


def test_help_primed_evidence_does_not_claim_always_unfinalized() -> None:
    _require_node()
    program = (
        _WALK
        + "import { renderHelpBody } from './view-help.js';\n"
        + "const root = document.createElement('div');\n"
        + "for (const n of renderHelpBody()) root.append(n);\n"
        + "console.log(JSON.stringify({ text: root.textContent }));\n"
    )
    text = run_esm(program, shim=EVENT_DOM_SHIM)["text"].lower()
    assert "primed evidence only" in text, text[:2000]
    assert "no finalized evidence" not in text, text[:2000]
    assert "primed seed" in text or "not a measured switch" in text, text[:2000]


# --------------------------------------------------------------------------- #
# F4: negative-residual wording reaches the matrix grid when reader_totals
# carries known_contributions
# --------------------------------------------------------------------------- #


def _matrix_payload(reader_total: dict) -> dict:
    return {
        "rows": [{"kind": "device", "row_id": "dev_x", "label": "Humidifier", "children": []}],
        "columns": [{
            "node_id": "col-r", "level": "L4", "label": "Humidifier CT", "kind": "reader",
            "reader_id": "humid_reader", "children": [], "annotations": [],
        }],
        "cells": [],
        "reader_totals": {"humid_reader": reader_total},
        "versions": {"topology_version_id": "topo-1", "mapping_version_id": "map-1"},
    }


def _grid_notes(payload: dict) -> dict:
    program = (
        _WALK
        + "import { matrixGridCard } from './view-matrix.js';\n"
        + f"const p = {lit(payload)};\n"
        + "const card = matrixGridCard(p, () => {}, {}, () => {});\n"
        + "const notes = walk(card).filter((n) => hasClass(n, 'matrix-negative-residual-note'));\n"
        + "console.log(JSON.stringify({ notes: notes.map((n) => n.textContent), text: card.textContent }));\n"
    )
    return run_esm(program, shim=_SHIM)


def test_matrix_grid_negative_note_uses_known_contributions_when_present() -> None:
    _require_node()
    payload = _matrix_payload({
        "measured_w": 4.297, "known_contrib_w": 116.6715,
        "residual_w": None, "unknown_w": None,
        "known_contributions": [{
            "row_kind": "device", "row_id": "dev_humid",
            "estimated_power_w": 116.6715, "measurement_status": "estimated",
            "updated_at": "2026-12-28T22:03:06Z",
        }],
        "known_contributions_estimated": True,
    })
    out = _grid_notes(payload)
    assert any(
        "Estimated contribution 117 W (from 2026-12-28) exceeds the measured reading 4.30 W by 112 W — residual not reported" in note
        for note in out["notes"]
    ), out["notes"]


def test_matrix_grid_negative_note_uses_estimated_flag_when_present() -> None:
    _require_node()
    payload = _matrix_payload({
        "measured_w": 4.297, "known_contrib_w": 116.6715,
        "residual_w": None, "unknown_w": None,
        "known_contributions_estimated": True,
    })
    out = _grid_notes(payload)
    assert any(
        "Estimated contribution 117 W exceeds the measured reading 4.30 W by 112 W — residual not reported" in note
        for note in out["notes"]
    ), out["notes"]


def test_matrix_grid_negative_note_falls_back_generic_without_new_fields() -> None:
    _require_node()
    payload = _matrix_payload({
        "measured_w": 4.297, "known_contrib_w": 116.6715,
        "residual_w": None, "unknown_w": None,
    })
    out = _grid_notes(payload)
    assert any(
        "Known contributions exceed the measured reading by 112 W — residual not reported" in note
        for note in out["notes"]
    ), out["notes"]
    assert all("Estimated contribution" not in note for note in out["notes"]), out["notes"]


# --------------------------------------------------------------------------- #
# F5 / F6: Overview decomposition basis row, window duration, recon dedupe
# --------------------------------------------------------------------------- #


def _decomp_text(payload: dict) -> str:
    program = (
        _WALK
        + "import { overviewResidualDecomposition } from './view-overview.js';\n"
        + f"const p = {lit(payload)};\n"
        + "const node = overviewResidualDecomposition(p, null);\n"
        + "console.log(JSON.stringify({ text: node.textContent }));\n"
    )
    return run_esm(program, shim=_shim())["text"]


def test_overview_decomposition_row_says_signed_residual_and_window() -> None:
    _require_node()
    payload = {
        "window_hours": 24.0, "count": 500,
        "basis_kind": "signed_residual",
        "aggregation": "newest_rows_in_window",
        "definition": "Residual, not measured power.",
        "components": [{
            "reader_id": "r1", "at": "2026-12-30T11:44:20Z", "residual_w": 726.07,
            "baseline_w": 726.07, "dynamic_w": 0.0, "noise_sigma_w": 22.75,
            "basis": "unknown", "basis_kind": "signed_residual",
            "aggregation": "newest_rows_in_window",
        }],
    }
    text = _decomp_text(payload)
    assert "no residual model yet" not in text.lower(), text[:2500]
    assert "Basis: signed residual — unexplained load (basis_kind signed_residual)" in text, text[:2500]
    assert "last 24 h" in text, text[:2500]
    assert "500 rows" in text, text[:2500]
    assert "newest rows" in text.lower(), text[:2500]


def test_overview_decomposition_legacy_payload_keeps_unknown_basis_and_no_window() -> None:
    _require_node()
    payload = {
        "window_hours": 24.0, "count": 500,
        "components": [{
            "reader_id": "r1", "at": "2026-12-27T20:09:52Z", "residual_w": 0.0,
            "baseline_w": 0.0, "dynamic_w": 0.0, "noise_sigma_w": 1.0,
            "basis": "unknown",
        }],
    }
    text = _decomp_text(payload)
    assert "Basis: unknown — no residual model yet" in text, text[:2500]
    assert "last 24 h" not in text, text[:2500]


def test_reconciliation_shows_numeric_unknown_load_phrase_once() -> None:
    _require_node()
    recon = {"main_w": 1500.0, "identified_w": 0.0, "group_w": 0.0,
             "unknown_w": None, "residual_w": 1480.0}
    snap = {"computed_at": "2026-12-30T11:44:20Z", "reconciliation": recon}
    program = (
        _WALK
        + "import { reconciliationCard } from './view-overview.js';\n"
        + f"const recon = {lit(recon)};\n"
        + f"const snap = {lit(snap)};\n"
        + "console.log(JSON.stringify({ text: reconciliationCard(recon, snap).textContent }));\n"
    )
    text = run_esm(program, shim=_shim())["text"]
    assert "no numeric unknown load is published right now" not in text, text
    assert "Unknown loads" in text and "not yet known" in text, text
    assert "not yet known — no numeric unknown load is published right now" not in text, text
    assert "not split into unknown loads" in text, text
    assert "not yet attributed to any device" in text, text
    assert "nothing is split into unknown loads" in text.lower(), text


# --------------------------------------------------------------------------- #
# F7: toilet Devices card names missing model provenance under provisional
# --------------------------------------------------------------------------- #


def test_devices_card_provisional_mapping_also_names_missing_model_version() -> None:
    _require_node()
    row = _numeric_row(UNPLACED, "Master Ensuite Bathroom Toilet Pot Lights", 6.89,
                       mapping="provisional", model_version_id=None)
    api = _detail_api(UNPLACED, "Master Ensuite Bathroom Toilet Pot Lights", LIGHTS_READER,
                      "provisional", [], row=row)
    api["/diagnostics"]["models"]["devices"][UNPLACED] = {"version": 6, "sample_count": 3}
    card = _render_devices(api)["cards"][UNPLACED]
    assert "Learned model v6 (3 learned readings) — estimate from a confirmed stored record; mapping provisional; no model version recorded for this estimate" in card, card
    assert "Mapping provisional" in card, card


def test_devices_card_provisional_mapping_with_recorded_model_keeps_no_caveat() -> None:
    _require_node()
    row = _numeric_row(UNPLACED, "Toilet Pot Lights", 6.89, mapping="provisional",
                       model_version_id="mdl-toilet-6")
    api = _detail_api(UNPLACED, "Toilet Pot Lights", LIGHTS_READER, "provisional", [], row=row)
    api["/diagnostics"]["models"]["devices"][UNPLACED] = {"version": 6, "sample_count": 3}
    card = _render_devices(api)["cards"][UNPLACED]
    assert "mapping provisional" in card, card
    assert "no model version recorded" not in card, card


# --------------------------------------------------------------------------- #
# F8: Debug historical revision fallback names the ambiguous device candidate
# --------------------------------------------------------------------------- #


def _ambiguous_earlier_record_detail() -> dict:
    detail = _primed_detail(finalized=True, record_status="confirmed")
    detail["group_id"] = "grp-hist"
    detail["latest_group"]["group_id"] = "grp-hist"
    detail["latest_group"]["grouping_reasons"] = []
    detail["status"] = "confirmed"
    detail["latest_group"]["status"] = "confirmed"
    detail["records"] = [{
        "record_id": "rec-2", "interpretation_revision": 2, "reason": "initial",
        "created_at": "2026-12-30T13:00:00Z",
        "result": {
            "status": "provisional", "computed_at": "2026-12-30T13:00:00Z",
            "device_estimates": [], "group_estimates": [],
            "unknown_estimates": [{"scope_reader_id": "refoss_sub_panel_boiler",
                                   "delta_w": None, "point_w": None, "sigma_w": None,
                                   "profile_id": "unknown_scope"}],
            "candidates": [
                {"candidate_id": "cand::device::humid",
                 "subject_kind": "device", "subject_id": "dev_humid"},
                {"candidate_id": "cand::unknown::boiler",
                 "subject_kind": "unknown_scope", "subject_id": "refoss_sub_panel_boiler"},
            ],
            "matches": {"cand::device::humid": "ambiguous",
                        "cand::unknown::boiler": "ambiguous"},
            "residual_w_by_reader": {},
        },
    }]
    detail["records"][0]["result"].pop("confirmed_basis", None)
    detail["event_evidence"] = []
    return detail


def test_debug_historical_revision_ambiguous_candidate_is_not_no_mapped_candidate() -> None:
    _require_node()
    detail = _ambiguous_earlier_record_detail()
    out = run_esm(_debug_program(_debug_api_for(detail), "grp-hist"), shim=_shim())
    visible = out["visible"]
    block = visible[visible.index("Device estimates"):]
    assert "No mapped candidate device matched this step" not in visible, visible[:4000]
    assert "candidate device match is ambiguous" in block.lower(), block[:800]
    # dev.55 item 4: the record's only unknown entry is all-null (delta_w and
    # point_w absent), so it is a placeholder only, never a published estimate.
    assert "1 unknown-scope placeholder only (no numeric estimate published)" in block, block[:800]
    assert "unknown-scope estimate" not in block, block[:800]


def test_debug_historical_revision_without_device_candidates_still_says_no_mapped() -> None:
    _require_node()
    detail = _ambiguous_earlier_record_detail()
    detail["records"][0]["result"]["candidates"] = [
        {"candidate_id": "cand::unknown::boiler",
         "subject_kind": "unknown_scope", "subject_id": "refoss_sub_panel_boiler"},
    ]
    detail["records"][0]["result"]["matches"] = {"cand::unknown::boiler": "ambiguous"}
    out = run_esm(_debug_program(_debug_api_for(detail), "grp-hist"), shim=_shim())
    visible = out["visible"]
    assert "No mapped candidate device matched this step" in visible, visible[:4000]


# --------------------------------------------------------------------------- #
# F9: Quality header counts a current reading separately from a stored value
# --------------------------------------------------------------------------- #


def _quality_program(report: dict) -> dict:
    program = (
        "import { qualityScoreCard } from './view-quality.js';\n"
        + f"const card = qualityScoreCard({lit(report)});\n"
        + "console.log(JSON.stringify({ text: card.textContent }));\n"
    )
    return run_esm(program, shim=_SHIM)


def test_quality_header_with_engine_fields_never_calls_stale_measured() -> None:
    _require_node()
    report = {
        "timestamp": "2026-12-30T13:38:40Z",
        "overall_score": 0.6607,
        "endpoints_enabled": 45,
        "endpoints_with_sample": 30,
        "endpoints_stale": 1,
        "endpoints_missing": 14,
        "channels": {
            **{f"g{i}": {"value_w": 10.0, "value_kwh": 0.1, "status": "good", "fresh": True, "score": 0.98} for i in range(30)},
            "floor_heating": {"value_w": 0.0, "status": "stale", "fresh": False, "score": 0.33},
            **{f"m{i}": {"value_w": None, "status": "missing", "fresh": False, "score": 0.0} for i in range(14)},
        },
        "issues": [],
    }
    text = _quality_program(report)["text"]
    assert "30 of 45 enabled endpoints have a current reading" in text, text
    assert "1 stale" in text and "14 missing" in text, text
    assert "31 measured this cycle" not in text, text
    assert "31 with a stored value" in text, text
    assert "45 channels audited" in text, text
    assert "30 with a current reading" in text, text
    assert "score 66%" in text, text
    assert "mean of all 45 audited channels" in text, text
    assert "including 14 channels with no value" in text, text


def test_quality_header_without_engine_fields_keeps_legacy_count_line() -> None:
    _require_node()
    report = {
        "timestamp": "2026-12-30T13:38:40Z",
        "overall_score": 0.5,
        "channels": {
            **{f"g{i}": {"value_w": 10.0, "status": "good", "score": 0.98} for i in range(10)},
            **{f"s{i}": {"value_w": 0.0, "status": "stale", "score": 0.33} for i in range(2)},
        },
        "issues": [],
    }
    text = _quality_program(report)["text"]
    assert "12 channels audited (12 measured this cycle)" in text, text


# --------------------------------------------------------------------------- #
# F10: unplaced device page foot never claims a latest reading
# --------------------------------------------------------------------------- #


def test_unplaced_device_estimate_foot_is_no_estimate_yet() -> None:
    _require_node()
    row = _row(UNPLACED, "Soffit South (auto-added load)", "unplaced_no_mapping_edge")
    api = _detail_api(UNPLACED, "Soffit South (auto-added load)", LIGHTS_READER,
                      "unconfirmed", [], row=row)
    api["/topology/tree"] = _tree([("dev_placed", "Placed Load", LIGHTS_READER)])
    api[f"/devices/{UNPLACED}/recent-events"] = []
    visible = _render_device(api, UNPLACED)["visible"]
    assert "No estimate yet for this device" in visible, visible[:1500]
    assert "No estimate yet — the engine has not published a numeric estimate for this load." in visible, visible[-1800:]
    assert "latest reading for this load" not in visible, visible[-1800:]


# --------------------------------------------------------------------------- #
# F5 MINOR (Round 11 follow-up): device page non-numeric rows use the
# non-numeric loss caveat, never "Stored estimate ... not live"
# --------------------------------------------------------------------------- #


def _loss_snapshot(reader_id: str, power: float | None = None) -> dict:
    return {
        "computed_at": "2026-12-30T13:38:40Z",
        "observed_at": "2026-12-30T13:38:40Z",
        "reader_measurements": [{"reader_id": reader_id, "active_power_w": power}],
        "stale_sources": [f"{reader_id}: missing_sample (no sample in window)"],
    }


def test_non_numeric_device_page_never_calls_reader_loss_a_stored_estimate() -> None:
    _require_node()
    row = _row("dev_auto_boiler_burner_flame", "Boiler Burner flame",
               "shared_ct_mapping_unconfirmed")
    api = _detail_api("dev_auto_boiler_burner_flame", "Boiler Burner flame",
                      LIGHTS_READER, "provisional", [], row=row)
    api["/endpoints"] = [{"endpoint_id": LIGHTS_READER, "display_name": "Lights"}]
    api["/snapshot"] = _loss_snapshot(LIGHTS_READER, None)
    out = _render_device(api, "dev_auto_boiler_burner_flame")
    visible = out["visible"]
    assert "No estimate yet — the engine has not published a numeric estimate for this load." in visible
    assert "Stored estimate" not in visible, visible[:2500]
    assert "not live" not in visible, visible[:2500]
    assert "No current reading — its source reader" in visible, visible[:2500]
    assert "has no current reading." in visible, visible[:2500]


# --------------------------------------------------------------------------- #
# F6 MINOR (Round 11 follow-up): device-page residual decomposition uses the
# basis_kind-aware row wording too
# --------------------------------------------------------------------------- #


def _device_decomp_text(payload: dict) -> str:
    program = (
        _WALK
        + "import { residualDecompositionCard } from './view-devices.js';\n"
        + f"const payload = {lit(payload)};\n"
        + "const card = residualDecompositionCard(payload, null);\n"
        + "console.log(JSON.stringify({ text: card.textContent }));\n"
    )
    return run_esm(program, shim=_SHIM)["text"]


def test_device_decomposition_row_says_signed_residual_when_basis_kind_present() -> None:
    _require_node()
    payload = {
        "window_hours": 24.0, "count": 500,
        "basis_kind": "signed_residual",
        "aggregation": "newest_rows_in_window",
        "components": [{
            "reader_id": "r1", "at": "2026-12-30T11:44:20Z", "residual_w": 726.07,
            "baseline_w": 726.07, "dynamic_w": 0.0, "noise_sigma_w": 22.75,
            "basis": "unknown", "basis_kind": "signed_residual",
        }],
    }
    text = _device_decomp_text(payload)
    assert "no residual model yet" not in text.lower(), text[:2500]
    assert "Basis: signed residual — unexplained load (basis_kind signed_residual)" in text, text[:2500]


def test_device_decomposition_legacy_payload_keeps_unknown_basis() -> None:
    _require_node()
    payload = {
        "window_hours": 24.0, "count": 1,
        "components": [{
            "reader_id": "r1", "at": "2026-12-27T20:09:52Z", "residual_w": 0.0,
            "baseline_w": 0.0, "dynamic_w": 0.0, "noise_sigma_w": 1.0,
            "basis": "unknown",
        }],
    }
    text = _device_decomp_text(payload)
    assert "Basis: unknown — no residual model yet" in text, text[:2500]


# --------------------------------------------------------------------------- #
# F9 NIT: singular "1 candidate was evaluated", plural "2 candidates were"
# --------------------------------------------------------------------------- #


def _one_candidate_detail(match: str) -> dict:
    detail = _ambiguous_earlier_record_detail()
    detail["records"][0]["result"]["candidates"] = [
        {"candidate_id": "cand::device::humid",
         "subject_kind": "device", "subject_id": "dev_humid"},
    ]
    detail["records"][0]["result"]["matches"] = {"cand::device::humid": match}
    detail["records"][0]["result"]["unknown_estimates"] = []
    return detail


def test_debug_singular_candidate_evaluated_uses_was() -> None:
    _require_node()
    detail = _one_candidate_detail("unmatched")
    out = run_esm(_debug_program(_debug_api_for(detail), "grp-hist"), shim=_shim())
    visible = out["visible"]
    block = visible[visible.index("Device estimates"):]
    assert "1 candidate was evaluated (1 device) with no device estimate." in block, block[:800]
    assert "1 candidate were evaluated" not in visible, block[:800]


def test_debug_plural_candidates_evaluated_still_uses_were() -> None:
    _require_node()
    detail = _one_candidate_detail("unmatched")
    detail["records"][0]["result"]["candidates"].append(
        {"candidate_id": "cand::device::boiler",
         "subject_kind": "device", "subject_id": "dev_boiler"},
    )
    detail["records"][0]["result"]["matches"] = {
        "cand::device::humid": "unmatched", "cand::device::boiler": "unmatched"}
    out = run_esm(_debug_program(_debug_api_for(detail), "grp-hist"), shim=_shim())
    visible = out["visible"]
    block = visible[visible.index("Device estimates"):]
    assert "2 candidates were evaluated (2 devices) with no device estimate." in block, block[:800]
