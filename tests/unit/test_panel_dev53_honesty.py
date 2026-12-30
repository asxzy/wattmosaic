"""dev.53 panel honesty: failing-first tests for the dev.53 Round 10 panel
findings (P1-P7, P10, P12, P4 panel side) against the merged dev.53 engine
fields (E1-E8).

Every test executes the shipped ES modules under node.  Live dev.52 payloads
are optional; synthetic fixtures pin the same shapes so the tests also run on
a clean checkout.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

from tests.unit.panel_harness import EVENT_DOM_SHIM, lit, node_path, run_esm
from tests.unit.test_panel_dev43_devices import (
    _FETCH,
    _WALK,
    _cell,
    _detail_api,
    _render_device,
    _render_devices,
    _row,
)
from tests.unit.test_panel_dev46_fixes import (
    LIGHTS_READER,
    _numeric_record,
    _numeric_row,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
LIVE_DEV52 = Path("/Users/asxzy/src/wattmosaic/data/raw/ui-live-dev52-2026-12-30/api")

TOILET = "dev_auto_basement_bathroom_basement_bathroom_toilet_pot_lights"
THEATER = "dev_auto_media_room_basement_theater_pot_lights"
CLOSET = "dev_auto_master_bedroom_closet_master_bedroom_closet_main_lights"
VANITY = "dev_auto_master_ensuite_bathroom_master_ensuite_bathroom_vanity_lights"
HUMIDIFIER = "dev_auto_main_floor_humidifier_running"
HUMIDIFIER_READER = "refoss_sub_panel_main_floor_humidifier"


def _require_node() -> None:
    if not node_path():
        pytest.skip("node is not installed; the panel does not need it at runtime")


def _shim() -> str:
    return EVENT_DOM_SHIM


def _live(name: str):
    path = LIVE_DEV52 / f"{name}.json"
    if not path.exists():
        pytest.skip("live dev.52 payload is not available")
    return json.loads(path.read_text(encoding="utf-8"))


def _live_detail(kind: str, ident: str):
    path = LIVE_DEV52 / "detail" / f"{kind}__{ident}.json"
    if not path.exists():
        pytest.skip("live dev.52 detail is not available")
    return json.loads(path.read_text(encoding="utf-8"))


def _debug_program(api: dict, selected: str) -> str:
    return (
        _FETCH + _WALK
        + "import { state } from './core.js';\n"
        + "import { renderDebug } from './view-debug.js';\n"
        + f"Object.assign(__api, {lit(api)});\n"
        + "state.matrix.showRawIds = false;\n"
        + f"location.hash = '#/debug?group={selected}';\n"
        + "const root = document.createElement('div'); document.body.append(root);\n"
        + "await renderDebug(root, new AbortController().signal);\n"
        + "console.log(JSON.stringify({ visible: visibleText(root), text: root.textContent }));\n"
    )


def _debug_api_for(detail: dict, extra: dict | None = None) -> dict:
    gid = detail["group_id"]
    row = {
        "group_id": gid, "revision": detail.get("group_revision", 1),
        "status": detail.get("status", "confirmed"),
        "opened_at": detail["latest_group"].get("opened_at"),
        "closed_at": detail["latest_group"].get("closed_at"),
        "grouping_reasons": detail["latest_group"].get("grouping_reasons", []),
        "confirmation_state": detail.get("confirmation_state"),
    }
    api = {
        "/events": [row], f"/events/{gid}": detail,
        "/runtime-metrics": {}, "/samples": {"samples": [], "count": 0},
        "/health": {"engine_version": "0.3.0-dev.53", "contract_version": "4.5.0"},
    }
    if extra:
        api.update(extra)
    return api


def _render_events(rows: list[dict]) -> dict:
    api = {"/events": rows, "/matrix": {"rows": [], "columns": [], "cells": []}, "/endpoints": []}
    program = (
        _FETCH + _WALK
        + "import { state } from './core.js';\n"
        + "import { renderEvents } from './view-events.js';\n"
        + f"Object.assign(__api, {lit(api)});\n"
        + "state.matrix.showRawIds = false;\n"
        + "const root = document.createElement('div'); document.body.append(root);\n"
        + "await renderEvents(root, new AbortController().signal);\n"
        + "const tbody = walk(root).filter((n) => n.tagName === 'tr' && n.children.length === 8 && n.children[0].tagName === 'td');\n"
        + "const chips = walk(root).filter((n) => n.tagName === 'button' && String(n.className).includes('events-count-tile'))\n"
        + "  .map((n) => ({ status: (n.dataset && n.dataset.eventStatus) || '', text: n.textContent }));\n"
        + "console.log(JSON.stringify({ rows: tbody.map((r) => r.children.map((c) => c.textContent)), chips }));\n"
    )
    return run_esm(program, shim=_shim())


def _event_row(group_id: str, status: str, **extra) -> dict:
    row = {
        "group_id": group_id, "revision": 1, "status": status,
        "opened_at": "2026-12-30T11:36:21Z", "closed_at": "2026-12-30T11:39:14Z",
        "sub_events": [], "reader_deltas": [],
    }
    row.update(extra)
    return row


# --------------------------------------------------------------------------- #
# P1: clean Confirmed even when a reader row has no reading (delta null)
# --------------------------------------------------------------------------- #


def test_events_clean_confirmed_with_missing_reader_is_not_flagged_unfinalized() -> None:
    _require_node()
    rows = [
        _event_row(
            "grp-clean", "confirmed",
            confirmation_state="confirmed",
            confirmed_basis={"finalized": True, "readers": [
                {"reader_id": "r1", "delta_w": -3.1, "completeness": "complete", "finalized": True},
                {"reader_id": "r2", "delta_w": None, "completeness": "missing", "finalized": False},
            ]},
        ),
        _event_row(
            "grp-unfin", "confirmed",
            confirmation_state="confirmed_unfinalized",
            confirmed_basis={"finalized": False, "readers": [
                {"reader_id": "r1", "delta_w": 1.9, "completeness": "complete", "finalized": False},
            ]},
        ),
        _event_row(
            "grp-other", "confirmed",
            confirmation_state="something_new",
            confirmed_basis={"finalized": True, "readers": [
                {"reader_id": "r1", "delta_w": 2.0, "completeness": "complete", "finalized": True},
            ]},
        ),
    ]
    out = _render_events(rows)
    by_group = {r[0].split(" ")[-1]: r for r in out["rows"]}
    assert by_group["grp-clean"][2] == "Confirmed", by_group["grp-clean"]
    assert "unfinalized" in by_group["grp-unfin"][2].lower(), by_group["grp-unfin"]
    # An unknown non-clean confirmation state never reads as clean Confirmed.
    assert "unfinalized" in by_group["grp-other"][2].lower() or by_group["grp-other"][2] != "Confirmed", \
        by_group["grp-other"]


def test_events_live_dev52_only_confirmed_unfinalized_rows_are_flagged() -> None:
    _require_node()
    events = _live("events")
    out = _render_events(events)
    by_group = {r[0].split(" ")[-1]: r for r in out["rows"]}
    flagged = [g for g, r in by_group.items() if "unfinalized" in r[2].lower()]
    expected = sorted(e["group_id"] for e in events
                      if e.get("status") == "confirmed"
                      and e.get("confirmation_state") == "confirmed_unfinalized")
    assert sorted(flagged) == expected, (sorted(flagged), expected)
    clean = [g for g in by_group if g == "grp-32d134a072366337"]
    if clean:
        assert by_group["grp-32d134a072366337"][2] == "Confirmed", by_group["grp-32d134a072366337"]


def test_debug_clean_basis_with_missing_reader_shows_no_unfinalized_warning() -> None:
    _require_node()
    detail = {
        "group_id": "grp-clean", "group_revision": 1, "status": "confirmed",
        "confirmation_state": "confirmed",
        "window_end_clamped": False,
        "versions": {"topology_version_id": "topo-1", "mapping_version_id": "map-1"},
        "latest_group": {
            "group_id": "grp-clean", "revision": 1, "status": "confirmed",
            "opened_at": "2026-12-30T11:36:21Z", "closed_at": "2026-12-30T11:39:14Z",
            "sub_events": [], "grouping_reasons": [],
            "reader_deltas": [{"reader_id": "r1", "delta_w": -3.1, "sigma_w": 1.0,
                               "completeness": "complete"}],
        },
        "confirmed_basis": {
            "finalized": True, "step_w": -3.1, "candidate_devices": [],
            "reason": "no_mapped_candidate",
            "readers": [
                {"reader_id": "r1", "delta_w": -3.1, "sigma_w": 1.0,
                 "completeness": "complete", "finalized": True},
                {"reader_id": "r2", "delta_w": None, "sigma_w": None,
                 "completeness": "missing", "finalized": False},
            ],
        },
        "revisions": [],
        "records": [{
            "record_id": "rec-1", "interpretation_revision": 1,
            "created_at": "2026-12-30T11:39:15Z", "reason": "window_closed",
            "result": {"status": "confirmed", "computed_at": "2026-12-30T11:39:15Z",
                       "device_estimates": [], "group_estimates": [],
                       "unknown_estimates": [], "candidates": [], "matches": [],
                       "residual_w_by_reader": {}},
        }],
        "event_evidence": [
            {"evidence_id": "e1", "reader_id": "r1", "window_start": "2026-12-30T11:36:21Z",
             "window_end": "2026-12-30T11:39:14Z", "delta_w": -3.1, "quality_flags": [],
             "finalized": True, "window_end_clamped": False},
        ],
        "ha_events": [], "members": [],
    }
    out = run_esm(_debug_program(_debug_api_for(detail), "grp-clean"), shim=_shim())
    visible = out["visible"]
    assert "unfinalized evidence" not in visible.lower(), visible[:2500]
    assert "Confirmed on reader deltas" in visible, visible[:2500]


# --------------------------------------------------------------------------- #
# P2: per-row window clamp; no false positive from the group-level flag
# --------------------------------------------------------------------------- #


def _clamp_detail() -> dict:
    return {
        "group_id": "grp-clamp", "group_revision": 1, "status": "confirmed",
        "confirmation_state": "confirmed_unfinalized",
        "window_end_clamped": True,
        "versions": {"topology_version_id": "topo-1", "mapping_version_id": "map-1"},
        "latest_group": {
            "group_id": "grp-clamp", "revision": 1, "status": "confirmed",
            "opened_at": "2026-12-30T11:36:21Z", "closed_at": "2026-12-30T11:39:14Z",
            "sub_events": [], "grouping_reasons": [],
            "reader_deltas": [
                {"reader_id": "ensuite", "delta_w": -30.88, "sigma_w": 6.23, "completeness": "complete"},
                {"reader_id": "furnace", "delta_w": 1.9, "sigma_w": 1.0, "completeness": "complete"},
            ],
        },
        "confirmed_basis": {
            "finalized": False, "step_w": -28.97, "candidate_devices": [],
            "reason": "no_mapped_candidate",
            "readers": [
                {"reader_id": "ensuite", "delta_w": -30.88, "sigma_w": 6.23,
                 "completeness": "complete", "finalized": True},
                {"reader_id": "furnace", "delta_w": 1.9, "sigma_w": 1.0,
                 "completeness": "complete", "finalized": False},
            ],
        },
        "revisions": [],
        "records": [{
            "record_id": "rec-1", "interpretation_revision": 1,
            "created_at": "2026-12-30T11:39:15Z", "reason": "window_closed",
            "result": {"status": "confirmed", "computed_at": "2026-12-30T11:39:15Z",
                       "device_estimates": [], "group_estimates": [],
                       "unknown_estimates": [], "candidates": [], "matches": [],
                       "residual_w_by_reader": {}},
        }],
        "event_evidence": [
            {"evidence_id": "e1", "reader_id": "ensuite", "window_start": "2026-12-30T11:36:21Z",
             "window_end": "2026-12-30T11:38:51.978143Z", "delta_w": -30.88,
             "quality_flags": [], "finalized": True, "window_end_clamped": False},
            {"evidence_id": "e2", "reader_id": "furnace", "window_start": "2026-12-30T11:36:36Z",
             "window_end": "2026-12-30T11:39:14.529657Z", "delta_w": 1.9,
             "quality_flags": [], "finalized": False, "window_end_clamped": True},
        ],
        "ha_events": [], "members": [],
    }


def test_debug_counts_only_clamped_rows_and_notes_once() -> None:
    _require_node()
    detail = _clamp_detail()
    out = run_esm(_debug_program(_debug_api_for(detail), "grp-clamp"), shim=_shim())
    visible = out["visible"]
    assert "1 evidence window" in visible, visible[:3000]
    assert "2 evidence windows" not in visible, visible[:3000]
    assert "11:38:51" in visible, visible[:3000]
    # The clamp note appears once (attribution block), not again on the
    # selected-evidence card.
    assert visible.count("evidence window_end is later than the group closed_at") == 0, visible[:3000]
    assert visible.count("shown clamped to closed_at") == 1, visible[:3000]


def test_debug_selected_non_clamped_row_keeps_its_stored_window_end() -> None:
    _require_node()
    detail = _clamp_detail()
    # Remove the clamp note from the attribution path (no reader deltas) so
    # the only clamp text left can come from the evidence row itself.
    detail["confirmed_basis"] = None
    detail["latest_group"]["reader_deltas"] = []
    out = run_esm(_debug_program(_debug_api_for(detail), "grp-clamp"), shim=_shim())
    visible = out["visible"]
    # The clamped row is labelled once; the non-clamped row's own end time
    # 11:38:51 renders without "(window_end clamped to closed_at)".
    assert "1 evidence window" in visible, visible[:3000]
    assert "2 evidence windows" not in visible, visible[:3000]
    assert "window_end clamped to closed_at" in visible, visible[:3000]
    idx = visible.find("11:38:51")
    assert idx >= 0, visible[:3000]
    assert "clamped to closed_at" not in visible[idx:idx + 80], visible[idx - 80:idx + 120]


# --------------------------------------------------------------------------- #
# P3: placeholder device estimates are never "Attributed to N device estimates"
# --------------------------------------------------------------------------- #


def _placeholder_detail() -> dict:
    detail = _clamp_detail()
    detail["group_id"] = "grp-place"
    detail["latest_group"]["group_id"] = "grp-place"
    detail["records"][-1]["result"]["device_estimates"] = [
        {"subject_kind": "device", "subject_id": "d1", "point_w": None,
         "status": "unknown", "identifiability": "insufficient_evidence",
         "unavailable_reason": "shared_ct_mapping_unconfirmed"},
        {"subject_kind": "device", "subject_id": "d2", "point_w": None,
         "status": "unknown", "identifiability": "insufficient_evidence",
         "unavailable_reason": "shared_ct_mapping_unconfirmed"},
    ]
    detail["records"][-1]["result"]["candidates"] = [
        {"subject_kind": "device", "subject_id": "d1", "match": "ambiguous"},
        {"subject_kind": "device", "subject_id": "d2", "match": "ambiguous"},
    ]
    return detail


def test_debug_placeholder_estimates_do_not_claim_attribution() -> None:
    _require_node()
    detail = _placeholder_detail()
    out = run_esm(_debug_program(_debug_api_for(detail), "grp-place"), shim=_shim())
    visible = out["visible"]
    assert "Attributed to 2 device estimates" not in visible, visible[:3500]
    assert "no numeric estimate" in visible.lower() or "placeholder" in visible.lower(), visible[:3500]
    assert "2 candidate devices" in visible.lower() or "2 candidate" in visible.lower(), visible[:3500]


def test_debug_numeric_estimate_still_says_attributed() -> None:
    _require_node()
    detail = _placeholder_detail()
    detail["records"][-1]["result"]["device_estimates"] = [
        {"subject_kind": "device", "subject_id": "d1", "point_w": 42.5,
         "status": "estimated", "identifiability": "identifiable"},
    ]
    out = run_esm(_debug_program(_debug_api_for(detail), "grp-place"), shim=_shim())
    assert "Attributed to 1 device estimate" in out["visible"], out["visible"][:3000]


def test_record_block_tolerates_absent_confirmed_basis_on_earlier_records() -> None:
    _require_node()
    detail = _placeholder_detail()
    earlier = copy.deepcopy(detail["records"][-1])
    earlier["record_id"] = "rec-0"
    earlier["interpretation_revision"] = 0
    earlier["result"].pop("confirmed_basis", None)
    detail["records"].insert(0, earlier)
    out = run_esm(_debug_program(_debug_api_for(detail), "grp-place"), shim=_shim())
    assert "object Object" not in out["text"] and "[object " not in out["text"], out["text"][:1500]


# --------------------------------------------------------------------------- #
# P5: device foot (not_yet_estimated) never says "latest reading"
# --------------------------------------------------------------------------- #


def test_not_yet_estimated_device_foot_does_not_claim_a_latest_reading() -> None:
    _require_node()
    row = _row(CLOSET, "Closet main lights", "not_yet_estimated")
    rec = {
        "record_id": "rec-1", "event_group_id": "grp-1", "interpretation_revision": 1,
        "reason": "not_yet_estimated", "created_at": "2026-12-30T10:00:00Z",
        "status": "unresolved", "record_status": "unresolved",
        "point_w": None, "estimate_status": "unknown",
        "identifiability": "insufficient_evidence", "method": "none",
        "versions": None,
    }
    api = _detail_api(CLOSET, "Closet main lights", LIGHTS_READER, "confirmed", [rec], row=row)
    api["/snapshot"] = {"computed_at": "2026-12-30T11:44:20Z"}
    visible = _render_device(api, CLOSET)["visible"]
    idx = visible.find("Estimate")
    foot = visible[idx:] if idx >= 0 else visible
    assert "latest reading for this load" not in foot.lower(), foot[:2000]
    assert "No estimate yet" in foot or "not published a numeric estimate" in foot.lower(), foot[:2000]


# --------------------------------------------------------------------------- #
# P6: unknown-load copy never invents a "no unknown-load model" cause
# --------------------------------------------------------------------------- #


def test_overview_unknown_null_copy_is_honest_and_keeps_attribution_phrase() -> None:
    _require_node()
    recon = {"main_w": 1500.0, "identified_w": 0.0, "group_w": 0.0,
             "unknown_w": None, "residual_w": 1480.0}
    snap = {"computed_at": "2026-12-30T11:44:20Z", "reconciliation": recon}
    program = (
        _WALK
        + "import { overviewStats, reconciliationCard, reconciliationBreakdown, overviewHero, matrixSummaryCard } from './view-overview.js';\n"
        + f"const recon = {lit(recon)};\n"
        + f"const snap = {lit(snap)};\n"
        + "const health = {status: 'ok', details: {topology: {status: 'structural'}}};\n"
        + "const stats = overviewStats(health, null, recon, snap);\n"
        + "const statCards = walk(stats).filter((n) => hasClass(n, 'stat'));\n"
        + "const labels = statCards.map((c) => ((c.children || []).find((n) => hasClass(n, 'stat-label')) || {}).textContent || '');\n"
        + "const hints = statCards.map((c) => ((c.children || []).find((n) => hasClass(n, 'stat-hint')) || {}).textContent || '');\n"
        + "console.log(JSON.stringify({\n"
        + "  labels, hints,\n"
        + "  recon: reconciliationCard(recon, snap, null, null).textContent,\n"
        + "  breakdown: reconciliationBreakdown(recon, snap).textContent,\n"
        + "  hero: overviewHero(recon, health, snap).textContent,\n"
        + "  matrix: matrixSummaryCard({summary: {}}, {fromMatrix: true, snapshot: snap}).textContent,\n"
        + "}));\n"
    )
    out = run_esm(program, shim=_shim())
    all_text = " | ".join(out["hints"] + [out["recon"], out["breakdown"], out["hero"], out["matrix"]])
    assert "no unknown-load model" not in all_text.lower(), all_text[:3000]
    assert "not attributed to any device" in all_text.lower(), all_text[:3000]
    assert "not yet known" in all_text.lower(), all_text[:3000]
    hint = out["hints"][out["labels"].index("Measured residual")]
    assert "not split into unknown loads" in hint, hint
    assert "Nothing is split into unknown loads" in all_text or "nothing is split into unknown loads" in all_text.lower(), all_text[:3000]


# --------------------------------------------------------------------------- #
# P7: endpoint coverage counts good/fresh separately from stale and missing
# --------------------------------------------------------------------------- #


def _render_diagnostics(diag: dict) -> str:
    api = {
        "/diagnostics": diag, "/status": {}, "/health": {"engine_version": "0.3.0-dev.53",
        "contract_version": "4.5.0", "status": "ok", "ha_connected": True},
        "/snapshot": {"computed_at": "2026-12-30T11:44:20Z"},
        "/matrix": {"rows": [], "columns": [], "cells": []},
    }
    program = (
        _FETCH + _WALK
        + "import { renderDiagnostics } from './view-diagnostics.js';\n"
        + "import { state } from './core.js';\n"
        + f"Object.assign(__api, {lit(api)});\n"
        + "state.matrix.showRawIds = false;\n"
        + "const root = document.createElement('div'); document.body.append(root);\n"
        + "await renderDiagnostics(root, new AbortController().signal);\n"
        + "console.log(JSON.stringify({ visible: visibleText(root) }));\n"
    )
    return run_esm(program, shim=_shim())["visible"]


def _dev53_diag() -> dict:
    return {
        "generated_at": "2026-12-30T11:44:20Z", "ok": True,
        "engine_health": {"status": "ok", "learning_active": False},
        "home_assistant": {"connected": True, "state": "connected"},
        "database": {"available": True, "healthy": True, "schema_current": True},
        "models": {"available": True, "count": 0, "devices": {}, "subjects": []},
        "runtime": {"samples_ingested": 408},
        "aligner": {"channels": 0, "samples": 0},
        "channels": {}, "errors": {},
        "endpoints": {
            "enabled": 45,
            "with_current_reading": 31,
            "stale": 2,
            "missing_count": 1,
            "stale_or_missing": 3,
            "stale_endpoints": [
                {"endpoint_id": "ep_stale_a", "display_name": "Old plug",
                 "status": "stale", "reason": "repeated_sample", "age_seconds": 125},
                {"endpoint_id": "ep_stale_b", "display_name": "Drift meter",
                 "status": "stale", "reason": "timestamp_skew", "age_seconds": 600},
            ],
            "missing": [
                {"endpoint_id": "ep_miss", "display_name": "Cybertruck", "reason": "sensor_missing"},
            ],
        },
    }


def test_diagnostics_endpoint_coverage_separates_stale_and_missing() -> None:
    _require_node()
    visible = _render_diagnostics(_dev53_diag())
    assert "45 enabled endpoints" in visible, visible[:3000]
    assert "31 have a current reading" in visible, visible[:3000]
    assert "2 stale" in visible, visible[:3000]
    assert "1 missing" in visible, visible[:3000]
    assert "Old plug" in visible and "repeated sample" in visible.lower(), visible[:3000]
    assert "Drift meter" in visible and "timestamp skew" in visible.lower(), visible[:3000]
    assert "Cybertruck" in visible and "entity missing" in visible.lower(), visible[:3000]
    assert "3 stale or missing" not in visible, visible[:3000]


def test_diagnostics_old_endpoint_shape_keeps_stale_or_missing_tally() -> None:
    _require_node()
    diag = _dev53_diag()
    diag["endpoints"] = {
        "enabled": 45, "with_current_reading": 8, "stale_or_missing": 37,
        "missing": [{"endpoint_id": "ep_miss", "display_name": "Cybertruck",
                     "reason": "sensor_missing"}],
    }
    visible = _render_diagnostics(diag)
    assert "45 enabled endpoints" in visible and "8 have a current reading" in visible, visible[:2500]
    assert "37 stale or missing" in visible, visible[:2500]


# --------------------------------------------------------------------------- #
# P10: Events summary Confirmed tile splits unfinalized evidence
# --------------------------------------------------------------------------- #


def test_events_summary_confirmed_tile_splits_unfinalized() -> None:
    _require_node()
    rows = [
        _event_row("grp-1", "confirmed", confirmation_state="confirmed"),
        _event_row("grp-2", "confirmed", confirmation_state="confirmed_unfinalized"),
        _event_row("grp-3", "confirmed", confirmation_state="confirmed_unfinalized"),
        _event_row("grp-4", "unresolved"),
    ]
    out = _render_events(rows)
    chips = {c["status"]: c["text"] for c in out["chips"]}
    assert "3" in chips["confirmed"], chips
    assert "2 unfinalized" in chips["confirmed"], chips


# --------------------------------------------------------------------------- #
# P12: active learned model named when the estimate recorded none
# --------------------------------------------------------------------------- #


def _model_payload(device_id: str, version: int) -> dict:
    return {
        "subject_id": device_id,
        "active": {
            "version_id": f"mdl-{device_id}-{version}", "number": version,
            "model_class": "FIXED", "basis": "DELTA", "status": "active",
            "spec": {"kind": "fixed", "levels": {"active": {"median_w": 9.7, "n": 5}}},
            "created_at": "2026-12-29T12:00:00+00:00",
        },
        "versions": [{"version_id": f"mdl-{device_id}-{version}", "number": version,
                      "model_class": "FIXED", "spec": {"kind": "fixed"}}],
    }


def test_device_with_null_estimate_model_names_active_learned_model() -> None:
    _require_node()
    old_triple = {"topology_version_id": "topo-1", "mapping_version_id": "map-1",
                  "model_set_id": "mset-1"}
    active_triple = {"topology_version_id": "topo-2", "mapping_version_id": "map-2",
                     "model_set_id": "mset-2"}
    row = _numeric_row(THEATER, "Basement Theater Pot Lights", 9.9,
                       model_version_id=None, versions=old_triple)
    rec = _numeric_record(THEATER, 9.9, created_at="2026-12-29T11:51:11+00:00",
                          versions=old_triple, record_id="rec-theater")
    api = _detail_api(THEATER, "Basement Theater Pot Lights", LIGHTS_READER,
                      "confirmed", [rec], row=row, models=_model_payload(THEATER, 7))
    cell = _cell(THEATER, LIGHTS_READER, "confirmed")
    cell["power"] = {"measurement_status": "estimated", "estimated_power_w": 9.9,
                     "bounds": {"lower_w": 8.0, "upper_w": 12.0, "basis": "posterior"}}
    cell["identifiability"] = "identifiable"
    api["/matrix"]["cells"] = [cell]
    api["/matrix"]["columns"] = [{"kind": "reader", "reader_id": LIGHTS_READER, "label": "Lights", "children": []}]
    api["/matrix"]["versions"] = active_triple
    api["/diagnostics"]["models"]["devices"][THEATER] = {"version": 7, "sample_count": 5}
    visible = _render_device(api, THEATER)["visible"]
    assert "No model version recorded for this estimate" in visible, visible[-2200:]
    assert "active learned model is v7" in visible, visible[-2200:]
    # The device model card also names the active learned model.
    model_card = visible[visible.index("Model Type"):]
    assert "did not record a model version" in model_card or "active learned model is v7" in model_card, model_card[:900]


def test_devices_card_learned_hint_keeps_substring_and_adds_provenance_caveat() -> None:
    _require_node()
    row = _numeric_row(THEATER, "Basement Theater Pot Lights", 9.9, model_version_id=None)
    api = _detail_api(THEATER, "Basement Theater Pot Lights", LIGHTS_READER,
                      "confirmed", [], row=row)
    api["/diagnostics"]["models"]["devices"][THEATER] = {"version": 7, "sample_count": 5}
    card = _render_devices(api)["cards"][THEATER]
    assert "Learned model v7 (5 learned readings) — estimate from a confirmed stored record" in card, card
    assert "no model version recorded" in card.lower(), card


# --------------------------------------------------------------------------- #
# E7: residual decomposition carries basis/definition/aggregation/note
# --------------------------------------------------------------------------- #


def test_residual_decomposition_shows_basis_kind_and_definition() -> None:
    _require_node()
    payload = {
        "window_hours": 24.0, "count": 2,
        "basis_kind": "signed_residual",
        "aggregation": "newest_rows_in_window",
        "note": "Residual, not measured power.",
        "definition": "Residual, not measured power: R_r = Y_r - sum(child beta * Y_c).",
        "components": [
            {"reader_id": "r1", "at": "2026-12-30T11:44:20Z", "residual_w": -32.03,
             "baseline_w": -32.03, "dynamic_w": 0.0, "noise_sigma_w": 1.0, "basis": "unknown"},
            {"reader_id": "r2", "at": "2026-12-30T11:44:20Z", "residual_w": 726.07,
             "baseline_w": 726.07, "dynamic_w": 0.0, "noise_sigma_w": 22.75, "basis": "unknown"},
        ],
    }
    program = (
        _WALK
        + "import { overviewResidualDecomposition } from './view-overview.js';\n"
        + f"const p = {lit(payload)};\n"
        + "const node = overviewResidualDecomposition(p, null);\n"
        + "console.log(JSON.stringify({ text: node.textContent }));\n"
    )
    text = run_esm(program, shim=_shim())["text"]
    assert "Residual, not measured power" in text, text[:2500]
    assert "signed residual" in text.lower() or "Signed residual" in text, text[:2500]
    assert "newest rows" in text.lower(), text[:2500]


# --------------------------------------------------------------------------- #
# P4: stale synthesized cell detail shows its age/freshness honestly and the
# stored contribution wording never claims a current reading
# --------------------------------------------------------------------------- #


def test_matrix_cell_drill_shows_cell_age_and_low_freshness() -> None:
    _require_node()
    cell = {
        "row_kind": "device", "row_id": HUMIDIFIER, "reader_id": HUMIDIFIER_READER,
        "mapping": {"observability": "inferred", "mapping_status": "provisional"},
        "power": {"measurement_status": "estimated", "estimated_power_w": 116.67,
                  "bounds": {"lower_w": 116.67, "upper_w": 116.67, "basis": "posterior"}},
        "identifiability": "identifiable",
        "timestamps": {
            "first_observed_at": "2026-12-28T22:03:06Z",
            "last_observed_at": "2026-12-28T22:03:06Z",
            "updated_at": "2026-12-28T22:03:06Z",
        },
        "confidence": {"freshness": 0.0001, "event_association": None},
    }
    payload = {
        "generated_at": "2026-12-30T11:44:20Z",
        "rows": [{"kind": "device", "row_id": HUMIDIFIER, "label": "Humidifier", "children": []}],
        "columns": [{"kind": "reader", "reader_id": HUMIDIFIER_READER, "label": "Humidifier CT", "children": []}],
        "cells": [cell],
        "versions": {"topology_version_id": "topo-1", "mapping_version_id": "map-1"},
    }
    program = (
        "import { matrixCellDrill } from './matrix-drill.js';\n"
        + f"const p = {lit(payload)};\n"
        + "console.log(JSON.stringify({ text: matrixCellDrill(p.cells[0], p).textContent }));\n"
    )
    text = run_esm(program, shim=_shim())["text"]
    assert "2026-12-28" in text, text[:2500]
    assert "Freshness" in text or "freshness" in text, text[:2500]
    assert "0%" in text, text[:2500]
    assert "not fresh" in text.lower() or "stale" in text.lower(), text[:2500]


def test_negative_residual_reader_note_marks_estimated_contribution() -> None:
    _require_node()
    payload = {
        "rows": [{"kind": "device", "row_id": HUMIDIFIER, "label": "Humidifier", "children": []}],
        "columns": [{"kind": "reader", "reader_id": HUMIDIFIER_READER, "label": "Humidifier CT", "children": []}],
        "cells": [],
        "reader_totals": {},
    }
    detail = {
        "reader_id": HUMIDIFIER_READER,
        "measured_w": 4.297, "known_contrib_w": 116.6715,
        "residual_w": None, "unknown_w": None,
        "generated_at": "2026-12-30T11:44:20Z",
        "known_contributions": [
            {"row_kind": "device", "row_id": HUMIDIFIER,
             "estimated_power_w": 116.6715, "measurement_status": "estimated",
             "updated_at": "2026-12-28T22:03:06Z"},
        ],
    }
    program = (
        "import { matrixReaderDrill } from './matrix-drill.js';\n"
        + f"const p = {lit(payload)};\n"
        + f"const d = {lit(detail)};\n"
        + "console.log(JSON.stringify({ text: matrixReaderDrill(p, 'refoss_sub_panel_main_floor_humidifier', d).textContent }));\n"
    )
    text = run_esm(program, shim=_shim())["text"]
    assert "Estimated contribution" in text, text[:2500]
    assert "112 W" in text, text[:2500]
    assert "residual not reported" in text, text[:2500]
