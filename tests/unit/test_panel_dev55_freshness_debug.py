"""dev.55 panel + read-view residuals: freshness consistency and Debug copy.

1. A no-estimate cell drill shows the cell's own timestamp + not-fresh cue and
   marks the Freshness component with an "Older version" cue when the cell was
   computed on older versions than the matrix header; stored freshness is
   decayed in the engine read layer so old cells never print live percentages.
2. The device hero never calls a measured direct reading a "confirmed stored
   record"; estimated records keep that pinned sentence.
3. The Debug primed-only note is count-aware for Home Assistant events.
4. Debug counts only numeric unknown entries as published estimates; all-null
   rows are placeholders only.
5. An estimated cell with null freshness shows a Freshness row (0%/absent) on
   its cell drill; shared unknown cells keep no Freshness row.  Stale-reader
   copy is aligned to "This last stored value is not a fresh reading."
"""

from __future__ import annotations

import pytest

from tests.unit.panel_harness import EVENT_DOM_SHIM, lit, node_path, run_esm
from tests.unit.test_panel_dev43_devices import (
    _cell,
    _detail_api,
    _render_device,
)
from tests.unit.test_panel_dev46_fixes import (
    PLUG,
    PLUG_READER,
    _numeric_record,
    _numeric_row,
)
from tests.unit.test_panel_dev53_honesty import _debug_api_for, _debug_program, _shim
from tests.unit.test_panel_dev55_chloe import _cell as _drill_cell
from tests.unit.test_panel_dev55_chloe import _context, _drill, _payload, _snapshot


def _require_node() -> None:
    if not node_path():
        pytest.skip("node is not installed; the panel does not need it at runtime")


# --------------------------------------------------------------------------- #
# 1. No-estimate cell drill: timestamp, not-fresh caveat, Older version cue
# --------------------------------------------------------------------------- #


OLD_CELL_UPDATED = "2026-12-25T01:01:00Z"
OLD_CELL_FRESH = 0.9986


def test_no_estimate_old_cell_drill_shows_timestamps_and_older_version_cue() -> None:
    _require_node()
    cell = _drill_cell(
        row_id="dev_auto_office_office_main_lights",
        reader_id="refoss_main_panel_l2",
        updated_at=OLD_CELL_UPDATED,
        freshness=OLD_CELL_FRESH,
        mapping_version="map-19",
    )
    payload = _payload(cell)
    # The engine read layer now decays old cells; the fixture still carries a
    # raw stored freshness to prove the panel never prints it as live.
    cell["confidence"]["freshness"] = 1e-231
    payload["cells"] = [cell]
    snap = _snapshot({cell["reader_id"]: 59.155})
    text = _drill(cell, payload, _context(cell, snap))
    assert "2026-12-25" in text, text[:2000]
    assert "Freshness" in text, text[:2000]
    assert "not fresh" in text.lower(), text[:2000]
    assert "Older version" in text, text[:2000]
    assert "Older version" in text[text.index("Cell timestamps & freshness"):], text[:2500]


def test_no_estimate_old_cell_drill_compact_stored_freshness_is_never_live_percent() -> None:
    _require_node()
    # Even a raw old cell value (0.9986) carries the older-version cue and the
    # decayed not-fresh caveat beside the timestamp.
    cell = _drill_cell(
        updated_at=OLD_CELL_UPDATED, freshness=0.9986, mapping_version="map-19"
    )
    payload = _payload(cell)
    snap = _snapshot({cell["reader_id"]: 59.155})
    text = _drill(cell, payload, _context(cell, snap))
    assert "2026-12-25" in text, text[:2000]
    freshness_block = text[text.index("Cell timestamps & freshness"):]
    assert "Older version" in freshness_block, freshness_block[:600]
    assert "Freshness" in freshness_block, freshness_block[:600]


def test_active_no_estimate_cell_has_no_older_version_cue() -> None:
    _require_node()
    cell = _drill_cell(
        updated_at="2026-12-30T18:09:00Z",
        freshness=0.3,
        mapping_version="map-366",
    )
    cell["provenance"]["topology_version_id"] = "topo-1883"
    payload = _payload(cell)
    payload["versions"] = {"topology_version_id": "topo-1883",
                           "mapping_version_id": "map-366",
                           "model_set_id": "mset-bb7f02d2bfbe"}
    payload["cells"] = [cell]
    snap = _snapshot({cell["reader_id"]: 59.155})
    text = _drill(cell, payload, _context(cell, snap))
    assert "Freshness30%" in text, text[:2000]
    assert "not fresh" in text.lower(), text[:2000]
    assert "Older version" not in text, text[:2000]


def test_no_estimate_cell_with_absent_freshness_and_timestamp_has_no_freshness_rows() -> None:
    _require_node()
    cell = _drill_cell(updated_at="2026-12-30T18:09:00Z", freshness=None, mapping_version="map-366")
    payload = _payload(cell)
    cell["timestamps"] = {
        "first_observed_at": None, "last_observed_at": None,
        "last_validated_at": None, "updated_at": None,
    }
    payload["cells"] = [cell]
    snap = _snapshot({cell["reader_id"]: 59.155})
    text = _drill(cell, payload, _context(cell, snap))
    assert "Cell timestamps & freshness" not in text, text[:2000]
    assert "Freshness" not in text, text[:2000]


# --------------------------------------------------------------------------- #
# 5. Estimated cell with null freshness shows a Freshness row; unknown cells
#    keep none (dev.17 / dev.13 share that unknown shape)
# --------------------------------------------------------------------------- #


def test_estimated_cell_with_null_freshness_shows_freshness_row() -> None:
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
    assert "Freshness" in text, text[:2000]
    block = text[text.index("Cell timestamps & freshness"):]
    assert "Freshness" in block, block[:500]
    assert "no freshness published for this cell" in block, block[:500]


def test_shared_unknown_cell_keeps_no_freshness_row() -> None:
    _require_node()
    cell = _drill_cell(
        row_id="pd_shared_unknown",
        power_w=None,
        status="unknown",
        freshness=None,
        mapping_version="map-366",
    )
    payload = _payload(cell)
    payload["cells"] = [cell]
    snap = _snapshot({cell["reader_id"]: 59.155})
    text = _drill(cell, payload, _context(cell, snap))
    assert "Freshness" not in text, text[:2000]


def test_estimated_cell_with_numeric_freshness_keeps_non_older_rows() -> None:
    _require_node()
    cell = _drill_cell(
        row_id="dev_auto_media_room_basement_theater_pot_lights",
        reader_id="refoss_main_panel_lights_ct1",
        power_w=9.8995,
        status="estimated",
        freshness=0.9,
        mapping_version="map-366",
    )
    cell["identifiability"] = "identifiable"
    cell["mapping"]["observability"] = "direct"
    cell["mapping"]["mapping_status"] = "confirmed"
    cell["power"]["bounds"] = {"lower_w": 9.8995, "upper_w": 9.8995, "basis": "posterior"}
    payload = _payload(cell)
    payload["cells"] = [cell]
    snap = _snapshot({cell["reader_id"]: 59.155})
    text = _drill(cell, payload, _context(cell, snap))
    assert "Freshness90%" in text, text[:2000]
    assert "no freshness published" not in text, text[:2000]


# --------------------------------------------------------------------------- #
# 2. Measured direct reading hero copy vs confirmed estimate copy
# --------------------------------------------------------------------------- #


def _measured_plug_api() -> dict:
    row = _numeric_row(PLUG, "Plug (2b1a…)", 0.1, mapping="confirmed", status="measured",
                       reader=PLUG_READER, method="direct_reading",
                       source_reader_ids=[PLUG_READER])
    rec = _numeric_record(PLUG, 0.1, created_at="2026-12-30T18:07:02+00:00",
                          estimate_status="measured", reader=PLUG_READER,
                          method="direct_reading", record_id="rec-plug")
    api = _detail_api(PLUG, "Plug (2b1a…)", PLUG_READER, "confirmed", [rec], row=row)
    cell = _cell(PLUG, PLUG_READER, "confirmed")
    cell["mapping"]["observability"] = "direct"
    cell["power"] = {"measurement_status": "measured", "estimated_power_w": 0.1, "bounds": None}
    cell["identifiability"] = "identifiable"
    api["/matrix"]["cells"] = [cell]
    api["/matrix"]["columns"] = [{"kind": "reader", "reader_id": PLUG_READER,
                                  "label": "Plug (2b1a…)", "children": []}]
    api["/matrix"]["stale_sources"] = []
    api["/snapshot"] = _snapshot({PLUG_READER: 0.1})
    api["/endpoints"] = [{"endpoint_id": PLUG_READER, "display_name": "Plug (2b1a…)",
                          "entity_id": "sensor.plug_2b1a_power", "enabled": True}]
    return api


def test_measured_direct_reading_hero_is_not_called_a_confirmed_stored_record() -> None:
    _require_node()
    visible = _render_device(_measured_plug_api(), PLUG)["visible"]
    assert "Confirmed numeric estimate" not in visible, visible[:1600]
    assert "confirmed stored record" not in visible, visible[:1600]
    assert "Directly measured reading — one reader sees this load alone" in visible, visible[:1600]
    assert "Directly measured — one reader sees this load alone" in visible, visible[:2000]


def test_estimated_record_hero_keeps_confirmed_stored_record_sentence() -> None:
    _require_node()
    from tests.unit.test_panel_dev46_fixes import VANITY, _vanity_api

    visible = _render_device(_vanity_api(), VANITY)["visible"]
    assert (
        "Confirmed numeric estimate — from the confirmed stored record at 2026-12-29 18:12:46 UTC"
        in visible
    ), visible[:1600]
    assert "Directly measured reading" not in visible[:1200], visible[:1200]


def test_v3_device_model_exposes_method() -> None:
    _require_node()
    program = (
        "import { v3DeviceModel } from './view-devices.js';\n"
        + f"const m = v3DeviceModel({lit({'device_id': PLUG, 'estimate': {'subject_id': PLUG, 'status': 'measured', 'method': 'direct_reading', 'point_w': 0.1}} )}, [], [], null, []);\n"
        + "console.log(JSON.stringify({ method: m.method }));\n"
    )
    out = run_esm(program, shim=EVENT_DOM_SHIM)
    assert out["method"] == "direct_reading", out


def test_stale_reader_copy_is_aligned_across_device_cards() -> None:
    _require_node()
    from tests.unit.test_panel_dev46_fixes import PLUG as STALE_PLUG
    from tests.unit.test_panel_dev46_fixes import _plug_detail_api

    out = _render_device(_plug_detail_api(), STALE_PLUG)
    visible = out["visible"]
    assert "This last stored value is not a fresh reading." in visible, visible[:1200]
    assert "The stored value is not a fresh reading." not in visible, visible[:2000]


# --------------------------------------------------------------------------- #
# 3. Debug primed-only note is count-aware for HA events
# --------------------------------------------------------------------------- #


def _primed_detail(*, ha_events: list | None = None) -> dict:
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
            "reader_deltas": [],
        },
        "revisions": [{"revision": 1, "status": "unresolved"}],
        "records": [],
        "event_evidence": [{
            "evidence_id": "evd-1", "reader_id": "refoss_main_panel_l1",
            "window_start": "2026-12-30T13:36:20Z", "window_end": "2026-12-30T13:38:40Z",
            "delta_w": 12.0, "sigma_w": 1.0, "quality_flags": ["primed"],
            "finalized": True,
        }],
        "ha_events": list(ha_events or []),
        "members": [],
    }


def _debug_text(detail: dict) -> str:
    gid = detail["group_id"]
    out = run_esm(_debug_program(_debug_api_for(detail), gid), shim=_shim())
    return out["visible"]


def _ha_event(index: int) -> dict:
    return {
        "ha_event_id": f"hae-{index}",
        "entity_id": f"light.test_{index}",
        "state": "on",
        "changed_at": "2026-12-30T13:36:25Z",
    }


def test_debug_primed_note_says_no_ha_events_only_when_zero() -> None:
    _require_node()
    text = _debug_text(_primed_detail(ha_events=[]))
    note = text[text.index("Primed evidence only"):text.index("Primed evidence only") + 400]
    assert "and it has no Home Assistant events" in note, note


def test_debug_primed_note_with_six_ha_events_never_says_no_ha_events() -> None:
    _require_node()
    text = _debug_text(_primed_detail(ha_events=[_ha_event(i) for i in range(6)]))
    assert "Primed evidence only" in text, text[:2000]
    note = text[text.index("Primed evidence only"):text.index("Primed evidence only") + 400]
    assert "has no Home Assistant events" not in text, note
    assert "despite 6 Home Assistant events" in note, note


def test_debug_primed_note_with_one_ha_event_uses_singular() -> None:
    _require_node()
    text = _debug_text(_primed_detail(ha_events=[_ha_event(1)]))
    note = text[text.index("Primed evidence only"):text.index("Primed evidence only") + 400]
    assert "despite 1 Home Assistant event," in note, note
    assert "has no Home Assistant events" not in text, note


# --------------------------------------------------------------------------- #
# 4. Debug unknown placeholders vs published numeric unknown estimates
# --------------------------------------------------------------------------- #


def _record_detail(*, unknowns: list, candidates: list | None = None,
                   matches: dict | None = None, basis: dict | None = None) -> dict:
    detail = _primed_detail()
    detail["group_id"] = "grp-rec"
    detail["latest_group"]["group_id"] = "grp-rec"
    detail["latest_group"]["grouping_reasons"] = []
    detail["status"] = "confirmed"
    detail["latest_group"]["status"] = "confirmed"
    result = {
        "status": "provisional", "computed_at": "2026-12-30T13:00:00Z",
        "device_estimates": [], "group_estimates": [],
        "unknown_estimates": unknowns,
        "candidates": candidates if candidates is not None else [
            {"candidate_id": "cand::unknown::boiler", "subject_kind": "unknown_scope",
             "subject_id": "refoss_sub_panel_boiler"},
        ],
        "matches": matches if matches is not None else {},
        "residual_w_by_reader": {},
    }
    if basis is not None:
        result["confirmed_basis"] = basis
    detail["records"] = [{
        "record_id": "rec-1", "interpretation_revision": 1, "reason": "initial",
        "created_at": "2026-12-30T13:00:00Z", "result": result,
    }]
    detail["event_evidence"] = []
    return detail


def _record_block_text(detail: dict) -> str:
    visible = _debug_text(detail)
    return visible[visible.index("Device estimates"):]


def test_debug_record_block_all_null_unknowns_are_placeholders_only() -> None:
    _require_node()
    detail = _record_detail(unknowns=[
        {"scope_reader_id": "refoss_sub_panel_boiler", "delta_w": None,
         "point_w": None, "sigma_w": None, "profile_id": "unknown_scope"},
    ])
    block = _record_block_text(detail)
    assert "1 unknown-scope placeholder only (no numeric estimate published)" in block, block[:800]
    assert "unknown-scope estimate" not in block, block[:800]
    assert "published instead" not in block, block[:800]


def test_debug_record_block_numeric_unknown_is_counted_as_published() -> None:
    _require_node()
    detail = _record_detail(unknowns=[
        {"scope_reader_id": "refoss_sub_panel_boiler", "delta_w": 42.5,
         "point_w": None, "sigma_w": 2.0, "profile_id": "unknown_scope"},
    ])
    block = _record_block_text(detail)
    assert "1 unknown-scope delta published (no point estimate)" in block, block[:800]


def test_debug_record_block_mixed_unknowns_count_only_numeric_months() -> None:
    _require_node()
    detail = _record_detail(unknowns=[
        {"scope_reader_id": "a", "delta_w": 10.0, "point_w": None,
         "sigma_w": 1.0, "profile_id": "unknown_scope"},
        {"scope_reader_id": "b", "delta_w": 20.0, "point_w": None,
         "sigma_w": 1.0, "profile_id": "unknown_scope"},
        {"scope_reader_id": "c", "delta_w": None, "point_w": 5.0,
         "sigma_w": None, "profile_id": "unknown_scope"},
        {"scope_reader_id": "d", "delta_w": None, "point_w": None,
         "sigma_w": None, "profile_id": None},
    ])
    block = _record_block_text(detail)
    assert "3 unknown-scope estimates published, 1 placeholder only" in block, block[:800]
    assert "placeholders only" not in block, block[:800]


def test_debug_record_block_empty_unknowns_has_no_unknown_clause() -> None:
    _require_node()
    detail = _record_detail(unknowns=[], candidates=[
        {"candidate_id": "cand::device::x", "subject_kind": "device", "subject_id": "dev_x"},
    ], matches={"cand::device::x": "ambiguous"})
    block = _record_block_text(detail)
    assert "unknown-scope" not in block, block[:800]
    assert "ambiguous" in block.lower(), block[:800]


def test_debug_record_block_basis_reason_all_null_unknowns_are_placeholders() -> None:
    _require_node()
    detail = _record_detail(
        unknowns=[{"scope_reader_id": "a", "delta_w": None, "point_w": None,
                   "sigma_w": None, "profile_id": None}],
        basis={"reason": "no_identifiable_device", "readers": [], "step_w": 12.0},
    )
    block = _record_block_text(detail)
    assert "placeholder only (no numeric estimate published)" in block, block[:800]
    assert "unknown-scope estimate" not in block, block[:800]
