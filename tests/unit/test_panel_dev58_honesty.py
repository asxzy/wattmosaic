"""dev.58 panel honesty: failing-first tests for the Round 13 findings.

1. Debug Attribution never says "no numeric estimate published" / "no watts
   were invented" when the newest record carries numeric unknown-scope rows.
   Numeric = finite delta_w OR point_w; all-null rows are placeholders only.
2. Per-record delta-only unknown rows say "delta(s) published (no point
   estimate)"; point/mixed numeric keeps estimate wording; numeric + null
   placeholder rows state both counts.
3. Debug "Latest revision" / Stored revisions / foot never contradict the
   rendered interpretation records; a newest record revision not represented in
   the Stored revisions table (or differing from the header) is disclosed and
   the foot does not claim the stored record is the live revision.
4. matrix-drill estimated cell with null freshness shows a single dash
   "— no freshness published for this cell" (no double em dash).
5. Unknown/null-point device pages hide confidence/freshness dimension rows
   (no freshness % on a no-estimate page); measured/estimated pages keep them.
   `newestWithReason` reads only the newest stored record, never resurrecting
   an older record's reason when the newest one has none.
6. Overview repeats "no numeric unknown load is published right now" once,
   not four times; the legend says "not attributed to any device" and the
   reconciliation row says "not yet known".
7. Device page fetches `/residuals?reader_id=<source reader>&limit=25` after
   detail loads and shows the Residual decomposition card from the real
   reader-points shape; a components-only reader payload is omitted quietly
   (dev.60 item 1), as are an absent reader or failed/empty fetch.

Everything executes the shipped ES modules under node.
"""

from __future__ import annotations

import pytest

from tests.unit.panel_harness import EVENT_DOM_SHIM, lit, node_path, run_esm
from tests.unit.test_panel_dev31_fixes_g1 import (
    _FETCH as _OVERVIEW_FETCH,
)
from tests.unit.test_panel_dev31_fixes_g1 import (
    _WALK as _OVERVIEW_WALK,
)
from tests.unit.test_panel_dev43_devices import (
    _detail_api,
    _render_device,
    _row,
)
from tests.unit.test_panel_dev53_honesty import (
    _debug_api_for,
    _debug_program,
    _shim,
)
from tests.unit.test_panel_dev55_chloe import (
    _cell as _drill_cell,
)
from tests.unit.test_panel_dev55_chloe import (
    _context,
    _drill,
    _payload,
    _snapshot,
)
from tests.unit.test_panel_dev55_freshness_debug import (
    _record_block_text,
    _record_detail,
)


def _require_node() -> None:
    if not node_path():
        pytest.skip("node is not installed; the panel does not need it at runtime")


# --------------------------------------------------------------------------- #
# Shared live-shaped Debug group fixtures (dev.55 capture shapes)
# --------------------------------------------------------------------------- #


def _delta_only_unknown_delta(reader: str = "refoss_sub_panel_l1") -> dict:
    return {
        "record_id": "rec-1", "interpretation_revision": 1, "reason": "initial",
        "created_at": "2026-12-30T13:00:00Z",
        "result": {
            "status": "provisional", "computed_at": "2026-12-30T13:00:00Z",
            "event_group_revision": 1,
            "device_estimates": [], "group_estimates": [],
            "unknown_estimates": [{"scope_reader_id": reader, "delta_w": 42.5,
                                   "point_w": None, "sigma_w": 2.0,
                                   "profile_id": "unknown_scope"}],
            "candidates": [
                {"candidate_id": "cand::device::x", "subject_kind": "device",
                 "subject_id": "dev_x"},
                {"candidate_id": "cand::unknown::l1", "subject_kind": "unknown_scope",
                 "subject_id": reader},
            ],
            "matches": {"cand::device::x": "ambiguous"},
            "residual_w_by_reader": {},
        },
    }


def _debug_detail(group_id: str, *, group_revision: int, revisions: list[int],
                  records: list[dict], status: str = "confirmed",
                  confirmation_state: str | None = "confirmed",
                  bases: list[dict] | None = None) -> dict:
    return {
        "group_id": group_id,
        "group_revision": group_revision,
        "status": status,
        "confirmation_state": confirmation_state,
        "window_end_clamped": False,
        "versions": {"topology_version_id": "topo-1", "mapping_version_id": "map-1"},
        "latest_group": {
            "group_id": group_id, "revision": group_revision, "status": status,
            "opened_at": "2026-12-30T13:36:20Z", "closed_at": "2026-12-30T13:38:40Z",
            "sub_events": [], "grouping_reasons": [], "reader_deltas": [],
        },
        "confirmed_basis": bases[-1] if bases else None,
        "revisions": [{"revision": r, "status": "confirmed"} for r in revisions],
        "records": records,
        "event_evidence": [],
        "ha_events": [],
        "members": [],
    }


def _debug_visible(detail: dict) -> dict:
    gid = detail["group_id"]
    return run_esm(_debug_program(_debug_api_for(detail), gid), shim=_shim())


# --------------------------------------------------------------------------- #
# 1 + 2. Debug Attribution + per-record unknown counting/wording
# --------------------------------------------------------------------------- #


def test_debug_attribution_no_mapped_candidate_with_numeric_delta_is_not_no_numeric_estimate() -> None:
    _require_node()
    rec = _delta_only_unknown_delta()
    res = rec["result"]
    res["status"] = "confirmed"
    res["candidates"] = [
        {"candidate_id": "cand::unknown::l1", "subject_kind": "unknown_scope",
         "subject_id": "refoss_sub_panel_l1"},
    ]
    res["matches"] = {}
    res["confirmed_basis"] = {
        "reason": "no_mapped_candidate", "step_w": 42.5, "finalized": True,
        "readers": [{"reader_id": "refoss_sub_panel_l1", "delta_w": 42.5,
                     "sigma_w": 2.0, "finalized": True}],
        "candidate_devices": [],
    }
    detail = _debug_detail("grp-1a68", group_revision=1, revisions=[1], records=[rec],
                           bases=[res["confirmed_basis"]])
    visible = _debug_visible(detail)["visible"]
    attribution = visible[:visible.index("Stored revisions")]
    assert "no numeric estimate published" not in attribution, attribution
    assert "no watts were invented." not in attribution, attribution
    assert "1 unknown-scope delta published (no point estimate)" in attribution, attribution
    # Per-record block (same helper) uses the same wording.
    block = _record_block_text(detail)
    assert "1 unknown-scope delta published (no point estimate)" in block, block[:900]
    assert "unknown-scope estimate published" not in block, block[:900]


def test_debug_record_block_delta_only_point_only_mixed_and_placeholders() -> None:
    _require_node()
    # Failing-first for 2: delta-only wording.
    detail = _record_detail(unknowns=[
        {"scope_reader_id": "a", "delta_w": 10.0, "point_w": None,
         "sigma_w": 1.0, "profile_id": "unknown_scope"},
        {"scope_reader_id": "b", "delta_w": 20.0, "point_w": None,
         "sigma_w": 1.0, "profile_id": "unknown_scope"},
    ])
    block = _record_block_text(detail)
    assert "2 unknown-scope deltas published (no point estimate)" in block, block[:900]
    assert "unknown-scope estimates published" not in block, block[:900]

    # Point-only numeric keeps estimate wording.
    detail = _record_detail(unknowns=[
        {"scope_reader_id": "a", "delta_w": None, "point_w": 5.0,
         "sigma_w": None, "profile_id": "unknown_scope"},
    ])
    block = _record_block_text(detail)
    assert "1 unknown-scope estimate published" in block, block[:900]
    assert "delta published" not in block, block[:900]
    assert "no point estimate" not in block, block[:900]

    # Mixed point + delta numeric keeps estimate wording.
    detail = _record_detail(unknowns=[
        {"scope_reader_id": "a", "delta_w": 10.0, "point_w": None,
         "sigma_w": 1.0, "profile_id": "unknown_scope"},
        {"scope_reader_id": "b", "delta_w": None, "point_w": 5.0,
         "sigma_w": None, "profile_id": "unknown_scope"},
    ])
    block = _record_block_text(detail)
    assert "2 unknown-scope estimates published" in block, block[:900]
    assert "no point estimate" not in block, block[:900]

    # Numeric + null placeholder rows state both counts.
    detail = _record_detail(unknowns=[
        {"scope_reader_id": "a", "delta_w": 10.0, "point_w": None, "sigma_w": 1.0},
        {"scope_reader_id": "b", "delta_w": 20.0, "point_w": None, "sigma_w": 1.0},
        {"scope_reader_id": "c", "delta_w": None, "point_w": 5.0, "sigma_w": None},
        {"scope_reader_id": "d", "delta_w": None, "point_w": None, "sigma_w": None},
    ])
    block = _record_block_text(detail)
    assert "3 unknown-scope estimates published, 1 placeholder only" in block, block[:900]

    # All-null rows are placeholders only.
    detail = _record_detail(unknowns=[
        {"scope_reader_id": "a", "delta_w": None, "point_w": None, "sigma_w": None},
        {"scope_reader_id": "b", "delta_w": None, "point_w": None, "sigma_w": None},
    ])
    block = _record_block_text(detail)
    assert "2 unknown-scope placeholders only (no numeric estimate published)" in block, block[:900]
    assert "unknown-scope delta" not in block, block[:900]
    assert "unknown-scope estimate" not in block, block[:900]

    # Mixed delta-only numeric + placeholder still states both, delta wording.
    detail = _record_detail(unknowns=[
        {"scope_reader_id": "a", "delta_w": 10.0, "point_w": None, "sigma_w": 1.0},
        {"scope_reader_id": "b", "delta_w": None, "point_w": None, "sigma_w": None},
    ])
    block = _record_block_text(detail)
    assert "1 unknown-scope delta published (no point estimate), 1 placeholder only" in block, block[:900]

    # Empty unknowns: no unknown clause.
    detail = _record_detail(unknowns=[], candidates=[
        {"candidate_id": "cand::device::x", "subject_kind": "device", "subject_id": "dev_x"},
    ], matches={"cand::device::x": "ambiguous"})
    block = _record_block_text(detail)
    assert "unknown-scope" not in block, block[:900]


def test_debug_attribution_ambiguous_with_numeric_and_placeholders_states_counts() -> None:
    _require_node()
    rec = _delta_only_unknown_delta()
    res = rec["result"]
    res["status"] = "confirmed"
    res["event_group_revision"] = 5
    res["device_estimates"] = [
        {"subject_id": "dev_a", "point_w": None, "status": "unknown"},
        {"subject_id": "dev_b", "point_w": None, "status": "unknown"},
        {"subject_id": "dev_c", "point_w": None, "status": "unknown"},
    ]
    res["unknown_estimates"] = [
        {"scope_reader_id": "a", "delta_w": None, "point_w": None, "sigma_w": None},
        {"scope_reader_id": "b", "delta_w": 178.6, "point_w": None, "sigma_w": 1.0},
        {"scope_reader_id": "c", "delta_w": -3.68, "point_w": None, "sigma_w": 1.0},
    ]
    res["candidates"] = [
        {"candidate_id": "cand::device::a", "subject_kind": "device", "subject_id": "dev_a",
         "match": "ambiguous"},
        {"candidate_id": "cand::device::b", "subject_kind": "device", "subject_id": "dev_b",
         "match": "ambiguous"},
    ]
    res["confirmed_basis"] = {
        "reason": "ambiguous_candidate", "step_w": 172.3, "finalized": True,
        "readers": [{"reader_id": "refoss_sub_panel_l1", "delta_w": 172.3,
                     "sigma_w": 1.0, "finalized": True}],
        "candidate_devices": res["candidates"],
    }
    detail = _debug_detail("grp-17d8", group_revision=5, revisions=[1, 2, 3, 4, 5],
                           records=[rec], bases=[res["confirmed_basis"]])
    visible = _debug_visible(detail)["visible"]
    attribution = visible[:visible.index("Stored revisions")]
    assert "no numeric estimate published" not in attribution, attribution
    assert "no watts were invented." not in attribution, attribution
    assert "2 unknown-scope deltas published (no point estimate), 1 placeholder only" in attribution, attribution


def test_debug_attribution_all_null_unknowns_are_placeholders_only() -> None:
    _require_node()
    rec = _delta_only_unknown_delta()
    res = rec["result"]
    res["status"] = "confirmed"
    res["unknown_estimates"] = [
        {"scope_reader_id": "a", "delta_w": None, "point_w": None, "sigma_w": None},
    ]
    res["confirmed_basis"] = {
        "reason": "no_mapped_candidate", "step_w": 12.0, "finalized": True,
        "readers": [{"reader_id": "refoss_sub_panel_l1", "delta_w": 12.0,
                     "sigma_w": 1.0, "finalized": True}],
        "candidate_devices": [],
    }
    detail = _debug_detail("grp-null", group_revision=1, revisions=[1], records=[rec],
                           bases=[res["confirmed_basis"]])
    visible = _debug_visible(detail)["visible"]
    attribution = visible[:visible.index("Stored revisions")]
    assert "1 unknown-scope placeholder only (no numeric estimate published)" in attribution, attribution
    assert "unknown-scope delta" not in attribution, attribution


# --------------------------------------------------------------------------- #
# 3. Debug revision header / Stored revisions / foot consistency
# --------------------------------------------------------------------------- #


def _revision_records(*, record_rev: int, egr: int, status: str = "confirmed",
                      reason: str = "window_closed") -> dict:
    rec = _delta_only_unknown_delta()
    rec["interpretation_revision"] = record_rev
    rec["reason"] = reason
    rec["result"]["status"] = status
    rec["result"]["event_group_revision"] = egr
    rec["result"]["unknown_estimates"] = []
    rec["result"]["candidates"] = []
    rec["result"]["matches"] = {}
    rec.pop("confirmed_basis", None)
    return rec


def test_debug_group_revision_header_and_foot_disclose_newest_record_not_in_stored_revisions() -> None:
    """grp-1a68 shape: live/header 1 and table [1], newest record rev 2 computed
    for group rev 1.  The record says Revision 2 but the table has only 1."""
    _require_node()
    detail = _debug_detail(
        "grp-1a68", group_revision=1, revisions=[1],
        records=[_revision_records(record_rev=2, egr=1)],
        status="confirmed",
    )
    visible = _debug_visible(detail)["visible"]
    assert "Latest group revision" in visible, visible[:2500]
    assert "Latest revision" not in visible, visible[:2500]
    assert "Revision 2" in visible, visible[:2500]
    # No claim that the stored record is the live group revision.
    assert "Revisions are immutable; the latest stored record is for the live group revision." not in visible, visible[:2500]
    drift = visible[visible.index("Latest group revision"):]
    assert "newest interpretation record" in drift.lower(), drift[:1200]
    assert "not in the stored revisions" in drift.lower() or "not represented" in drift.lower() or "not listed" in drift.lower(), drift[:1400]
    assert "2" in drift, drift[:1200]
    # Never invent a Stored revisions row for revision 2.
    tail = visible[visible.index("Stored revisions"):]
    end = tail.find("Interpretation records")
    stored = tail[:end] if end >= 0 else tail
    assert "Revision 2" not in stored, stored[:900]
    assert stored.count("Revision Status") == 1, stored[:900]


def test_debug_group_revision_header_consistent_with_newest_record_keeps_live_foot() -> None:
    """Existing matching case (interp=5, egr=3, live=3, table 1..5) stays clean."""
    _require_node()
    detail = _debug_detail(
        "grp-match", group_revision=3, revisions=[1, 2, 3, 4, 5],
        records=[_revision_records(record_rev=5, egr=3, status="confirmed")],
        status="confirmed",
    )
    visible = _debug_visible(detail)["visible"]
    assert "Revisions are immutable; the latest stored record is for the live group revision." in visible, visible[:2500]
    assert "computed for group revision" not in visible, visible[:2500]
    assert "Latest group revision" in visible, visible[:2500]


def test_debug_newest_record_ahead_when_header_and_table_match_newest_is_clean() -> None:
    """grp-e37d shape: header/table 8 but newest record revision 9 computed for
    group revision 8.  The rendered record says Revision 9 while the table's
    newest row is 8 -> disclosure; no live foot."""
    _require_node()
    detail = _debug_detail(
        "grp-e37d", group_revision=8, revisions=[1, 2, 3, 4, 5, 6, 7, 8],
        records=[_revision_records(record_rev=9, egr=8)],
        status="confirmed",
    )
    visible = _debug_visible(detail)["visible"]
    assert "Revisions are immutable; the latest stored record is for the live group revision." not in visible, visible[:2500]
    assert "newest interpretation record" in visible.lower(), visible[:2000]
    assert "9" in visible, visible[:2000]


def test_debug_live_grp_d780_shape_has_no_unqualified_live_foot() -> None:
    """grp-d780 shape: header/table 11, newest record revision 10 computed for
    group revision 11.  Header 11 is not the rendered record's revision."""
    _require_node()
    detail = _debug_detail(
        "grp-d780", group_revision=11, revisions=list(range(1, 12)),
        records=[_revision_records(record_rev=10, egr=11)],
        status="confirmed",
    )
    visible = _debug_visible(detail)["visible"]
    assert "Latest group revision" in visible, visible[:2500]
    assert "Revisions are immutable; the latest stored record is for the live group revision." not in visible, visible[:2500]
    assert "newest interpretation record" in visible.lower(), visible[:2000]
    assert "Revision 10" in visible, visible[:2500]


# --------------------------------------------------------------------------- #
# 4. matrix-drill estimated cell with null freshness: single dash
# --------------------------------------------------------------------------- #


def test_estimated_cell_with_null_freshness_shows_single_dash_no_double_em_dash() -> None:
    _require_node()
    cell = _drill_cell(
        row_id="dev_auto_media_room_basement_theater_pot_lights",
        reader_id="refoss_main_panel_lights_ct1",
        power_w=9.8995,
        status="estimated",
        freshness=None,
        mapping_version="map-366",
    )
    cell["identifiability"] = "identifiable"
    cell["mapping"]["observability"] = "direct"
    cell["mapping"]["mapping_status"] = "confirmed"
    cell["visual"] = "confirmed_inferred"
    cell["power"]["bounds"] = {"lower_w": 9.8995, "upper_w": 9.8995, "basis": "posterior"}
    payload = _payload(cell)
    payload["cells"] = [cell]
    snap = _snapshot({cell["reader_id"]: 59.155})
    text = _drill(cell, payload, _context(cell, snap))
    assert "no freshness published for this cell" in text, text[:2500]
    assert "— —" not in text, text[:2500]
    assert "—  —" not in text, text[:2500]


# --------------------------------------------------------------------------- #
# 5. Devices: hide confidence/freshness on unknown pages; newest record only
# --------------------------------------------------------------------------- #


def _unknown_row_with_confidence(device_id: str, name: str, reader: str) -> dict:
    row = _row(device_id, name, "")
    row["unavailable_reason"] = None
    row["source_reader_ids"] = [reader]
    row["confidence"] = {
        "measurement_quality": 0.98,
        "event_association": None,
        "model_fit": None,
        "topology_consistency": None,
        "identifiability": 0.5,
        "sample_coverage": None,
        "freshness": 0.2183618157587112,
    }
    return row


def test_unknown_device_page_hides_freshness_and_confidence_dimension_rows() -> None:
    _require_node()
    dev = _unknown_row_with_confidence(
        "dev_auto_master_ensuite_bathroom_master_ensuite_bathroom_vanity_lights",
        "Master Ensuite Bathroom Vanity Lights",
        "refoss_main_panel_lights_ct1",
    )
    api = _detail_api(
        dev["subject_id"], "Master Ensuite Bathroom Vanity Lights",
        "refoss_main_panel_lights_ct1", "confirmed", [], row=dev,
    )
    out = _render_device(api, dev["subject_id"])
    text = out["text"]
    assert "Freshness" not in text, text[:3000]
    assert "22%" not in text, text[:3000]
    assert "Measurement quality" not in text, text[:3000]
    assert "98%" not in text, text[:3000]
    assert "Identifiability score" not in text, text[:3000]
    assert "NaN" not in text and "undefined" not in text, text[:3000]


def test_measured_device_page_keeps_confidence_dimension_rows() -> None:
    _require_node()
    out = run_esm(
        "import { deviceSourceCard } from './view-devices.js';\n"
        "const model = { has_estimate: true, status: 'measured', identifiability: 'identifiable', point_w: 0.3, bounds: { lower_w: 0, upper_w: 0, basis: 'posterior' }, group_id: null, provisional: false };\n"
        "const result = { v3: true, source: 'direct_measured', method: 'direct_reading', status: 'measured', identifiability: 'identifiable', confidence: { measurement_quality: 1.0, identifiability: 0.0, freshness: 0.99 } };\n"
        "const card = deviceSourceCard(result, model);\n"
        "console.log(JSON.stringify({ text: card.textContent }));\n",
        shim=EVENT_DOM_SHIM,
    )
    text = out["text"]
    assert "Measurement quality" in text, text
    assert "Freshness" in text, text
    assert "Identifiability score" in text, text


def test_newest_without_reason_never_resurrects_older_scene_or_negative_reason() -> None:
    _require_node()
    dev = _unknown_row_with_confidence(
        "dev_auto_media_room_basement_theater_pot_lights",
        "Basement Theater Pot Lights",
        "refoss_main_panel_lights_ct1",
    )
    older_scene = {
        "record_id": "rec-old-scene",
        "event_group_id": "grp-old",
        "interpretation_revision": 8,
        "reason": "window_closed",
        "created_at": "2026-12-30T05:15:00Z",
        "status": "provisional",
        "record_status": "provisional",
        "point_w": None,
        "estimate_status": "unknown",
        "identifiability": "insufficient_evidence",
        "unavailable_reason": "multi_light_scene",
        "is_scene_estimate": True,
        "estimate": {"subject_kind": "device", "subject_id": dev["subject_id"],
                     "point_w": None, "status": "unknown",
                     "identifiability": "insufficient_evidence", "method": "none",
                     "unavailable_reason": "multi_light_scene", "is_scene_estimate": True},
    }
    newer_plain = {
        "record_id": "rec-new-plain",
        "event_group_id": "grp-new",
        "interpretation_revision": 9,
        "reason": "window_closed",
        "created_at": "2026-12-31T04:40:03Z",
        "status": "provisional",
        "record_status": "provisional",
        "point_w": None,
        "estimate_status": "unknown",
        "identifiability": "insufficient_evidence",
        "unavailable_reason": None,
        "estimate": {"subject_kind": "device", "subject_id": dev["subject_id"],
                     "point_w": None, "status": "unknown",
                     "identifiability": "insufficient_evidence", "method": "none",
                     "unavailable_reason": None},
    }
    api = _detail_api(
        dev["subject_id"], "Basement Theater Pot Lights", "refoss_main_panel_lights_ct1",
        "confirmed", [older_scene, newer_plain], row=dev,
    )
    visible = _render_device(api, dev["subject_id"])["visible"]
    assert "several loads changed together in one scene" not in visible, visible[:2500]
    assert "the step stays shared" not in visible, visible[:2500]


def test_newest_with_concrete_reason_still_beats_row_reason() -> None:
    """dev.44/dev.45 invariant: concrete newest reason still wins."""
    _require_node()
    from tests.unit.test_panel_dev43_devices import _shared_record
    dev = _row("dev_x", "Shared Load", "not_yet_estimated")
    old_generic = {
        "record_id": "rec-old", "interpretation_revision": 3,
        "reason": "window_closed", "created_at": "2026-12-29T10:00:00Z",
        "status": "provisional", "record_status": "provisional",
        "point_w": None, "estimate_status": "unknown",
        "identifiability": "insufficient_evidence",
        "unavailable_reason": "not_yet_estimated",
        "estimate": {"point_w": None, "status": "unknown",
                     "unavailable_reason": "not_yet_estimated"},
    }
    newest = _shared_record("dev_x")
    api = _detail_api("dev_x", "Shared Load", "refoss_main_panel_l1", "provisional",
                      [old_generic, newest], row=dev)
    visible = _render_device(api, "dev_x")["visible"]
    assert "Shared CT mapping unconfirmed" in visible, visible[:1800]


# --------------------------------------------------------------------------- #
# 6. Overview says the no-numeric-unknown sentence once
# --------------------------------------------------------------------------- #


def test_overview_unknown_null_phrase_once_and_legend_row_wording(tmp_path=None) -> None:
    _require_node()
    import json
    from pathlib import Path
    root = Path(__file__).resolve().parents[2]
    fixture_dir = root / "tests" / "fixtures" / "v3_live_dev30_2026-12-27"
    dev = {}
    for name in ("health", "status", "snapshot", "devices", "matrix", "endpoints", "residuals", "quality", "diagnostics"):
        dev[name] = json.loads((fixture_dir / f"{name}.json").read_text(encoding="utf-8"))
    api = {
        "/health": dev["health"], "/status": dev["status"], "/snapshot": dev["snapshot"],
        "/devices": dev["devices"], "/matrix": dev["matrix"], "/endpoints": dev["endpoints"],
        "/residuals": dev["residuals"], "/quality": dev["quality"],
        "/diagnostics": dev["diagnostics"],
    }
    out = run_esm(
        _OVERVIEW_FETCH + _OVERVIEW_WALK
        + "import { renderOverview } from './view-overview.js';\n"
        + "import { state } from './core.js';\n"
        + f"globalThis.__api = {lit(api)};\n"
        + "state.matrix.showRawIds = false;\n"
        + "const root = document.createElement('div');\n"
        + "document.body.append(root);\n"
        + "await renderOverview(root, new AbortController().signal);\n"
        + "const text = root.textContent;\n"
        + "const recon = __card(root, 'Reconciliation');\n"
        + "const hero = __card(root, 'Where the watts went');\n"
        + "console.log(JSON.stringify({ text, recon: recon ? recon.textContent : '', hero: hero ? hero.textContent : '' }));\n",
        shim=EVENT_DOM_SHIM,
    )
    text = out["text"]
    assert "Unknown loads" in text and "not yet known" in text, text[:6000]
    assert text.count("no numeric unknown load is published right now") == 1, text[:8000]
    assert "not attributed to any device" in text, text[:6000]
    assert "not yet known" in out["recon"], out["recon"]
    assert "not yet known — no numeric unknown load is published right now" not in out["recon"], out["recon"]
    assert "no numeric unknown load is published right now" not in out["recon"], out["recon"]
    if out["hero"]:
        assert "not attributed to any device" in out["hero"], out["hero"]
        assert "no numeric unknown load is published right now" not in out["hero"], out["hero"]


# --------------------------------------------------------------------------- #
# 8a. Overview residual decomposition discloses rows beyond the latest 25
# --------------------------------------------------------------------------- #


def test_overview_decomposition_discloses_rows_beyond_latest_25() -> None:
    _require_node()
    import json
    from pathlib import Path

    from tests.unit.test_panel_dev31_fixes_g1 import _render_overview as _render_g1
    root = Path(__file__).resolve().parents[2]
    fixture_dir = root / "tests" / "fixtures" / "v3_live_dev30_2026-12-27"
    dev = {name: json.loads((fixture_dir / f"{name}.json").read_text(encoding="utf-8"))
           for name in ("health", "status", "snapshot", "devices", "matrix", "endpoints",
                        "residuals", "quality", "diagnostics")}
    components = [
        {"reader_id": f"r{i}", "at": f"2026-12-31T04:47:{i % 60:02d}Z", "residual_w": 10.0 + i,
         "baseline_w": 1.0, "dynamic_w": 2.0, "noise_sigma_w": 1.0,
         "basis": "unknown", "basis_kind": "signed_residual"}
        for i in range(30)
    ]
    payload = {"window_hours": 24.0, "count": 500, "basis_kind": "signed_residual",
               "aggregation": "newest_rows_in_window", "components": components}
    api = {
        "/health": dev["health"], "/status": dev["status"], "/snapshot": dev["snapshot"],
        "/devices": dev["devices"], "/matrix": dev["matrix"], "/endpoints": dev["endpoints"],
        "/residuals": payload, "/quality": dev["quality"], "/diagnostics": dev["diagnostics"],
    }
    out = _render_g1(api)
    decomp = out["decomp"]
    assert decomp is not None
    assert decomp["summary"] == "Show 17 more of the latest 25 rows — top 8 shown above", decomp["summary"]
    assert decomp["bodyRows"] == 17, decomp
    # The 5 rows beyond the newest 25 are disclosed, never silently omitted.
    text = decomp["visibleText"]
    assert "latest 25" in text, text[:2000]
    assert "475 more rows" in text, text[:4000]
    assert "not listed here" in text, text[:4000]
    assert "500 rows" in text, text[:2000]


# --------------------------------------------------------------------------- #
# 7. Device page Residual decomposition scoped to source reader
# --------------------------------------------------------------------------- #


def _residual_payload() -> dict:
    return {
        "points": [
            {"reader_id": "refoss_lights_ct_1", "at": "2026-12-31T04:47:27Z",
             "residual_w": 8.0, "baseline_w": 6.0, "dynamic_w": 2.0,
             "noise_sigma_w": 1.0, "topology_version_id": "topo-1",
             "basis": "unknown"},
            {"reader_id": "refoss_lights_ct_1", "at": "2026-12-31T04:47:37Z",
             "residual_w": 12.0, "baseline_w": 10.0, "dynamic_w": 2.0,
             "noise_sigma_w": 1.0, "topology_version_id": "topo-1",
             "basis": "unknown"},
        ],
        "points_total": 33346,
        "limit": 25,
        "basis_kind": "signed_residual",
        "unknown_prior": {"scope_reader_id": "refoss_lights_ct_1", "mu_w": 0.0,
                          "sigma_w": 1.0, "lambda_u": 1.0, "step_rate_per_h": 1.0},
        "diagnostics": [],
    }


def _console_device_program(device_id: str) -> str:
    from tests.unit.test_panel_dev43_devices import _FETCH as FETCH
    from tests.unit.test_panel_dev43_devices import _WALK as WALK
    return (
        FETCH
        + WALK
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


def test_device_page_renders_residual_decomposition_scoped_to_source_reader() -> None:
    _require_node()
    from tests.unit.test_panel_dev43_devices import _SHIM
    dev = _row("dev_res", "Residual Load", "")
    dev["unavailable_reason"] = None
    dev["point_w"] = 6.89
    dev["status"] = "estimated"
    dev["source_reader_ids"] = ["refoss_lights_ct_1"]
    api = _detail_api("dev_res", "Residual Load", "refoss_lights_ct_1", "confirmed", [], row=dev)
    api["/residuals"] = _residual_payload()
    program = _console_device_program("dev_res").replace("Object.assign(__api, API);", f"Object.assign(__api, {lit(api)});")
    out = run_esm(program, shim=_SHIM)
    assert any(req.startswith("/residuals?reader_id=") for req in out["requests"]), out["requests"]
    # dev.60 item 1: the device page asks for the bounded newest-25 points.
    assert "/residuals?reader_id=refoss_lights_ct_1&limit=25" in out["requests"], out["requests"]
    assert "Residual decomposition" in out["text"], out["text"][:3000]
    # The real reader-points shape renders residual/baseline/dynamic/noise and
    # discloses the cut with the true total (never silently the latest 25).
    for value in ("12.0 W", "10.0 W", "8.00 W", "6.00 W", "1.00 W"):
        assert value in out["text"], (value, out["text"][:3000])
    assert "Showing latest 2 of 33,346" in out["text"], out["text"][:3000]
    assert "33,344 older points in this reader's series are not listed here — only the latest 2 are shown." in out["text"], out["text"][:3000]
    # The global 500-row component payload is never rendered for a reader query:
    # 33996 is the global count, not this reader's total.
    assert "33,996" not in out["text"], out["text"][:3000]
    assert out["consoleErrors"] == [], out["consoleErrors"]


def test_device_page_reader_query_with_only_global_components_is_omitted() -> None:
    _require_node()
    from tests.unit.test_panel_dev43_devices import _SHIM
    dev = _row("dev_global", "Global Residual Load", "")
    dev["unavailable_reason"] = None
    dev["source_reader_ids"] = ["refoss_lights_ct_1"]
    api = _detail_api("dev_global", "Global Residual Load", "refoss_lights_ct_1", "confirmed", [], row=dev)
    # The old static fixture served the global components payload for every
    # reader query; the device page must not render other readers' components.
    api["/residuals"] = {
        "window_hours": 24.0, "count": 500, "basis_kind": "signed_residual",
        "components": [{
            "reader_id": "refoss_lights_ct_1", "at": "2026-12-31T04:47:37Z",
            "residual_w": 12.0, "baseline_w": 10.0, "dynamic_w": 2.0,
            "noise_sigma_w": 1.0, "basis": "unknown", "basis_kind": "signed_residual",
        }],
    }
    program = _console_device_program("dev_global").replace("Object.assign(__api, API);", f"Object.assign(__api, {lit(api)});")
    out = run_esm(program, shim=_SHIM)
    assert "Residual decomposition" not in out["text"], out["text"][:3000]
    assert out["consoleErrors"] == [], out["consoleErrors"]


def test_device_page_without_source_reader_omits_residual_card_and_errors() -> None:
    _require_node()
    from tests.unit.test_panel_dev43_devices import _SHIM
    dev = _row("dev_noreader", "No Reader Load", "")
    dev["unavailable_reason"] = None
    dev["source_reader_ids"] = []
    api = _detail_api("dev_noreader", "No Reader Load", "", "confirmed", [], row=dev)
    api["/residuals"] = _residual_payload()
    program = _console_device_program("dev_noreader").replace("Object.assign(__api, API);", f"Object.assign(__api, {lit(api)});")
    out = run_esm(program, shim=_SHIM)
    assert not any(req.startswith("/residuals") for req in out["requests"]), out["requests"]
    assert "Residual decomposition" not in out["text"], out["text"][:3000]
    assert out["consoleErrors"] == [], out["consoleErrors"]


def test_device_page_failed_or_empty_residual_fetch_omits_card_quietly() -> None:
    _require_node()
    from tests.unit.test_panel_dev43_devices import _SHIM
    dev = _row("dev_fail", "Failed Residual Load", "")
    dev["unavailable_reason"] = None
    dev["source_reader_ids"] = ["refoss_lights_ct_1"]
    api = _detail_api("dev_fail", "Failed Residual Load", "refoss_lights_ct_1", "confirmed", [], row=dev)
    # /residuals absent -> 404; must be caught quietly.
    program = _console_device_program("dev_fail").replace("Object.assign(__api, API);", f"Object.assign(__api, {lit(api)});")
    out = run_esm(program, shim=_SHIM)
    assert any(req.startswith("/residuals?reader_id=") for req in out["requests"]), out["requests"]
    assert "Residual decomposition" not in out["text"], out["text"][:3000]
    assert out["consoleErrors"] == [], out["consoleErrors"]

    # Empty points -> omitted too.
    api2 = dict(api)
    api2["/residuals"] = {"points": [], "points_total": 0, "limit": 25}
    program2 = _console_device_program("dev_fail").replace("Object.assign(__api, API);", f"Object.assign(__api, {lit(api2)});")
    out2 = run_esm(program2, shim=_SHIM)
    assert "Residual decomposition" not in out2["text"], out2["text"][:3000]
    assert out2["consoleErrors"] == [], out2["consoleErrors"]
