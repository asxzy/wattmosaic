"""dev.46 panel fixes: numeric-story coherence and honesty.

Failing-first tests for the nine dev.46 findings from the live dev.45b payload:

1. A Devices card with a numeric estimate never says "no device estimate yet";
   a provisional mapping reads "Mapping provisional", never a bare grey
   "Provisional" beside a confirmed number.
2. A confirmed numeric estimate keeps its hero, "Why this number" and history
   note about the confirmed record; a newer placeholder record is separate
   history, never the reason for the number (dev.45 placeholder behaviour is
   preserved).
3. The Estimate source card names the estimate model in plain vN terms and the
   active model; the Model card reads the v3 /models fields; Version history
   renders v3 model rows with the human device name and hidden raw subject id.
4. The learned-model card says when the estimate came from an older model (or
   no model version), never presenting the learned level as the shown value.
5. A stale reader is named on the card, detail hero, estimate card, observed-by
   row and history cell; a stale cell is not called "1 matrix cell" and a stale
   reader never sits beside a bare "Confirmed"/"Direct" badge.
6. A topology version with no creator/summary/change event reads as a
   structural inference update, never "Automatic".
7. An export with no stored inference results but learning observations/model
   versions carries a coverage note in the copy/download toast without changing
   the exported JSON.
8. Debug event groups show a selected row's detail status when it differs from
   the list status, instead of silently picking one.
9. The estimate's version triple is compared with the active matrix triple and
   the active model version is mapped from the v3 /models payload.

Everything executes the real shipped ES modules under node.
"""

from __future__ import annotations

import json

import pytest

from tests.unit.panel_harness import EVENT_DOM_SHIM, lit, node_path, run_esm
from tests.unit.test_panel_copy_fallback import _program as _export_program
from tests.unit.test_panel_debug import _FETCH_STUB, _group, _health
from tests.unit.test_panel_dev43_devices import (
    _FETCH,
    _SHIM,
    _WALK,
    _cell,
    _detail_api,
    _models_payload,
    _render_device,
    _render_devices,
    _row,
    _tree,
)
from tests.unit.test_panel_dev44_fixes import (
    THEATER,
    VANITY,
    _off_record,
    _render_debug,
    _negative_record,
)

SHOWER = "dev_auto_master_ensuite_bathroom_master_ensuite_bathroom_shower_lights"
TOILET = "dev_auto_basement_bathroom_basement_bathroom_toilet_pot_lights"
PLUG = "pd_from_ha_8ccaa2b1f8ee3875fe3a48c3ff222030"
PLUG_READER = "plug_8ccaa2b1f8ee3875fe3a48c3ff222030"
LIGHTS_READER = "refoss_main_panel_lights_ct1"
LIVE_STALE = f"{PLUG_READER}: missing_sample (no sample in window)"


def _require_node() -> None:
    if not node_path():
        pytest.skip("node is not installed; the panel does not need it at runtime")


def _numeric_row(device_id: str, name: str, point_w: float, *, mapping: str = "confirmed",
                 status: str = "estimated", model_version_id: str | None = None,
                 versions: dict | None = None, reader: str = LIGHTS_READER,
                 method: str = "joint_delta", source_reader_ids: list[str] | None = None,
                 provisional: bool = False) -> dict:
    row = _row(device_id, name, None, versions=versions)
    row.update({
        "point_w": point_w,
        "status": status,
        "identifiability": "identifiable",
        "method": method,
        "source_reader_ids": source_reader_ids or [reader],
        "unavailable_reason": None,
        "provisional": provisional,
        "model_version_id": model_version_id,
    })
    return row


def _numeric_record(device_id: str, point_w: float, *, created_at: str,
                    status: str = "confirmed", estimate_status: str = "estimated",
                    model_version_id: str | None = None, versions: dict | None = None,
                    reader: str = LIGHTS_READER, method: str = "joint_delta",
                    record_id: str = "rec-num") -> dict:
    est = {
        "subject_kind": "device",
        "subject_id": device_id,
        "display_name": None,
        "point_w": point_w,
        "bounds": {"lower_w": point_w, "upper_w": point_w, "basis": "posterior"},
        "status": estimate_status,
        "identifiability": "identifiable",
        "method": method,
        "group_id": None,
        "level": "active",
        "confidence": {"measurement_quality": 0.98, "identifiability": 1.0},
        "source_reader_ids": [reader],
        "evidence_refs": [],
        "versions": versions,
        "model_version_id": model_version_id,
        "provisional": False,
        "unavailable_reason": None,
        "updated_at": created_at,
    }
    return {
        "record_id": record_id,
        "event_group_id": f"grp-{record_id}",
        "interpretation_revision": 12,
        "reason": "window_closed",
        "created_at": created_at,
        "status": status,
        "record_status": status,
        "point_w": point_w,
        "estimate_status": estimate_status,
        "identifiability": "identifiable",
        "method": method,
        "bounds": est["bounds"],
        "confidence": est["confidence"],
        "unavailable_reason": None,
        "provisional": False,
        "versions": versions,
        "model_version_id": model_version_id,
        "updated_at": created_at,
        "estimate": est,
    }


def _cell_with(device_id: str, reader: str, *, mapping: str = "confirmed",
               observability: str = "direct", power: dict | None = None) -> dict:
    cell = _cell(device_id, reader, mapping)
    cell["mapping"] = {"observability": observability, "mapping_status": mapping}
    cell["power"] = power or {"measurement_status": "unknown", "estimated_power_w": None}
    return cell


def _detail_with_cell(api: dict, device_id: str, cell: dict) -> dict:
    api[f"/matrix/rows/{device_id}"] = [cell]
    for row in api["/matrix"].get("cells", []):
        if row.get("row_id") == device_id:
            row.clear()
            row.update(cell)
    return api


# --------------------------------------------------------------------------- #
# 1. Devices card: learned hint beside a numeric estimate; mapping wording
# --------------------------------------------------------------------------- #


def test_devices_card_learned_hint_with_numeric_estimate_never_says_no_estimate_yet() -> None:
    _require_node()
    row = _numeric_row(VANITY, "Master Ensuite Bathroom Vanity Lights", 80.93)
    api = _detail_api(VANITY, "Master Ensuite Bathroom Vanity Lights", LIGHTS_READER,
                      "confirmed", [], row=row)
    api["/diagnostics"]["models"]["devices"][VANITY] = {"version": 7, "sample_count": 5}
    card = _render_devices(api)["cards"][VANITY]
    assert "Learned model v7 (5 learned readings) — estimate from a confirmed stored record" in card, card
    assert "no device estimate yet" not in card.lower(), card
    assert "80.9 W" in card, card
    assert "Confirmed" in card, card
    assert "Mapping provisional" not in card, card


def test_devices_card_provisional_mapping_with_numeric_estimate_is_qualified() -> None:
    _require_node()
    row = _numeric_row(TOILET, "Master Ensuite Bathroom Toilet Pot Lights", 6.89)
    api = _detail_api(TOILET, "Master Ensuite Bathroom Toilet Pot Lights", LIGHTS_READER,
                      "provisional", [], row=row)
    api["/diagnostics"]["models"]["devices"][TOILET] = {"version": 6, "sample_count": 3}
    card = _render_devices(api)["cards"][TOILET]
    assert "Mapping provisional" in card, card
    assert "Learned model v6 (3 learned readings) — estimate from a confirmed stored record; mapping provisional" in card, card
    # Never a bare grey "Provisional" tag beside the numeric estimate.
    assert " Provisional" not in card or "Mapping provisional" in card, card
    assert "Provisional 6.9 W" not in card, card


def test_devices_card_without_numeric_estimate_keeps_no_device_estimate_yet() -> None:
    _require_node()
    row = _row(THEATER, "Basement Theater Pot Lights", "not_yet_estimated")
    api = _detail_api(THEATER, "Basement Theater Pot Lights", LIGHTS_READER,
                      "confirmed", [], row=row)
    api["/diagnostics"]["models"]["devices"][THEATER] = {"version": 6, "sample_count": 5}
    card = _render_devices(api)["cards"][THEATER]
    assert "Learned model v6 (5 learned readings) — no device estimate yet; mapping confirmed" in card, card


# --------------------------------------------------------------------------- #
# 2/3/4/9. Confirmed numeric detail story (vanity-like)
# --------------------------------------------------------------------------- #


def _vanity_models() -> dict:
    return {
        "subject_id": VANITY,
        "active": {
            "version_id": f"mdl-{VANITY}-7",
            "number": 7,
            "model_class": "FIXED",
            "basis": "DELTA",
            "status": "active",
            "spec": {
                "kind": "fixed",
                "levels": {"active": {"median_w": 80.9315, "mad_w": 4.89, "n": 5}},
                "transition_delta": {
                    "on": {"median_w": 80.9315, "mad_w": 4.89, "n": 5},
                    "off": {"median_w": -72.131, "mad_w": 0.01, "n": 7},
                },
            },
            "created_at": "2026-12-29T18:34:31.957705+00:00",
        },
        "versions": [{"version_id": f"mdl-{VANITY}-7", "number": 7,
                      "model_class": "FIXED", "spec": {"kind": "fixed"}}],
    }


def _vanity_api(*, model_version_id: str | None = "mdl-vanity-5",
                models: dict | None = None) -> dict:
    old_triple = {"topology_version_id": "topo-1878", "mapping_version_id": "map-364",
                  "model_set_id": "mset-438ef61d22b8"}
    active_triple = {"topology_version_id": "topo-1880", "mapping_version_id": "map-366",
                     "model_set_id": "mset-bb7f02d2bfbe"}
    row = _numeric_row(VANITY, "Master Ensuite Bathroom Vanity Lights", 80.9315,
                       model_version_id=model_version_id, versions=old_triple)
    records = [
        _numeric_record(VANITY, 80.9315, created_at="2026-12-29T18:12:46.486233+00:00",
                        model_version_id=model_version_id, versions=old_triple,
                        record_id="rec-2c063c5b2f9f"),
        _off_record(VANITY, decrease=72.131,
                    created_at="2026-12-29T18:34:27.427387+00:00"),
    ]
    api = _detail_api(VANITY, "Master Ensuite Bathroom Vanity Lights", LIGHTS_READER,
                      "confirmed", records, row=row,
                      models=models if models is not None else _vanity_models())
    cell = _cell_with(VANITY, LIGHTS_READER, mapping="confirmed", observability="direct")
    _detail_with_cell(api, VANITY, cell)
    api["/matrix"]["versions"] = active_triple
    api["/matrix"]["stale_sources"] = []
    api["/diagnostics"]["models"]["devices"][VANITY] = {"version": 7, "sample_count": 5}
    return api


def test_vanity_numeric_story_keeps_confirmed_number_and_separates_newest_placeholder() -> None:
    _require_node()
    visible = _render_device(_vanity_api(), VANITY)["visible"]
    # The confirmed number explains itself.
    assert "Estimated power 80.9 W" in visible, visible[:1600]
    assert "Confirmed numeric estimate — from the confirmed stored record at " in visible, visible[:1600]
    assert "No honest device-level value" not in visible, visible[:1600]
    assert "Confirmed numeric estimate from the stored record at " in visible, visible[:2400]
    # The newer placeholder is separate history, never the reason for the number.
    assert "The newest stored record (" in visible and "is a placeholder — identified OFF" in visible, visible[:1800]
    assert "the estimate above is the newest confirmed numeric record at " in visible, visible[:1800]
    assert "Newest event (separate from this estimate): identified OFF — the load switched off" in visible, visible[:3000]
    # Why-this-number is about the numeric estimate first, then the separate event.
    why = visible[visible.index("Why this number"):]
    assert why.index("Confirmed numeric estimate from the stored record") < why.index("Newest event (separate from this estimate)"), why[:600]


def test_vanity_source_and_model_cards_name_versions_in_plain_terms() -> None:
    _require_node()
    visible = _render_device(_vanity_api(), VANITY)["visible"]
    assert "Estimate from model v5 (active model v7)" in visible, visible[-1800:]
    assert "Estimate computed under topology v1878 / mapping v364 (older topology/mapping than the active versions)" in visible, visible[-1800:]
    assert "No model version recorded for this estimate" not in visible.split("Model Type")[0], visible[-1800:]
    # v3 /models fields, not a row of dashes.
    model_card = visible[visible.index("Model Type"):]
    assert "Type FIXED · DELTA" in model_card, model_card[:500]
    assert "Version v7" in model_card, model_card[:500]
    assert "Status Active" in model_card, model_card[:500]
    assert "Samples 5" in model_card, model_card[:500]
    assert "Learned " in model_card, model_card[:500]
    assert "The current estimate came from model v5; the active learned model is v7." in model_card, model_card[:800]
    # Estimate card also separates the estimate model from the active model.
    assert "This estimate came from model v5; the active learned model is v7." in visible, visible[-1500:]


def test_vanity_version_history_renders_v3_model_rows_with_human_device_name() -> None:
    _require_node()
    out = _render_device(_vanity_api(), VANITY)
    visible = out["visible"]
    history = visible[visible.index("Version history"):visible.index("Estimate Source")]
    assert "Device Type Version Status Confidence Created Active" in history, history
    assert "Master Ensuite Bathroom Vanity Lights FIXED v7 Active" in history, history
    assert "dev_auto_master_ensuite_bathroom_master_ensuite_bathroom_vanity_lights" not in visible, visible[-2500:]
    # Raw subject id stays in the DOM hidden behind Raw IDs.
    assert "dev_auto_master_ensuite_bathroom_master_ensuite_bathroom_vanity_lights" in out["text"], out["text"][-2500:]


def test_learned_model_card_says_when_estimate_came_from_an_older_model() -> None:
    _require_node()
    visible = _render_device(_vanity_api(), VANITY)["visible"]
    learned = visible[visible.index("Learned model"):visible.index("Observed by readers")]
    assert "The current estimate came from model v5; the active learned model is v7" in learned, learned
    assert "The learned level above is not the value shown as the estimate." in learned, learned


def test_no_model_version_recorded_for_estimate_is_said_plainly() -> None:
    _require_node()
    # Theater-like: numeric estimate with no model version, active mind v7.
    old_triple = {"topology_version_id": "topo-1268", "mapping_version_id": "map-267",
                  "model_set_id": "mset-114e6a351a81"}
    active_triple = {"topology_version_id": "topo-1880", "mapping_version_id": "map-366",
                     "model_set_id": "mset-bb7f02d2bfbe"}
    row = _numeric_row(THEATER, "Basement Theater Pot Lights", 9.9,
                       model_version_id=None, versions=old_triple)
    rec = _numeric_record(THEATER, 9.9, created_at="2026-12-27T11:51:11+00:00",
                          versions=old_triple, record_id="rec-theater")
    scene = _negative_record(THEATER, scene=True, created_at="2026-12-29T12:30:05+00:00")
    api = _detail_api(THEATER, "Basement Theater Pot Lights", LIGHTS_READER,
                      "confirmed", [rec, scene], row=row,
                      models=_models_payload(THEATER, 7))
    _detail_with_cell(api, THEATER, _cell_with(THEATER, LIGHTS_READER))
    api["/matrix"]["versions"] = active_triple
    api["/diagnostics"]["models"]["devices"][THEATER] = {"version": 7, "sample_count": 5}
    visible = _render_device(api, THEATER)["visible"]
    assert "No model version recorded for this estimate" in visible, visible[-1800:]
    assert "This estimate came from model" not in visible, visible[-1800:]
    assert "The current estimate has no model version recorded; the active learned model is v7" in visible, visible[-1800:]
    assert "Several lights or devices changed together in one scene" in visible, visible[:2000]


def test_shower_without_learned_model_says_no_model_version_recorded() -> None:
    _require_node()
    old_triple = {"topology_version_id": "topo-1878", "mapping_version_id": "map-364",
                  "model_set_id": "mset-1"}
    row = _numeric_row(SHOWER, "Master Ensuite Bathroom Shower Pot Lights", 21.6,
                       model_version_id=None, versions=old_triple)
    rec = _numeric_record(SHOWER, 21.6, created_at="2026-12-29T11:53:11+00:00",
                          versions=old_triple, record_id="rec-shower")
    api = _detail_api(SHOWER, "Master Ensuite Bathroom Shower Pot Lights", LIGHTS_READER,
                      "provisional", [rec], row=row, models=None)
    api["/diagnostics"]["models"]["devices"].pop(SHOWER, None)
    _detail_with_cell(api, SHOWER, _cell_with(SHOWER, LIGHTS_READER, mapping="provisional",
                                              observability="unknown"))
    visible = _render_device(api, SHOWER)["visible"]
    assert "No model version recorded for this estimate" in visible, visible[-1800:]
    assert "No model version published yet" in visible, visible[-1800:]


# --------------------------------------------------------------------------- #
# 5. Stale reader: parsing, card, detail and suppressed stale badges
# --------------------------------------------------------------------------- #


def test_parse_stale_sources_reads_plain_and_double_prefixed_entries() -> None:
    _require_node()
    program = (
        "import { parseStaleSources, staleForReaders, deviceCellFacts } from './labels.js';\n"
        f"const plain = parseStaleSources([{lit(LIVE_STALE)}]);\n"
        f"const doubled = parseStaleSources([{lit(PLUG_READER + ': ' + LIVE_STALE)}]);\n"
        "const obj = parseStaleSources([{ reader_id: 'r1', code: 'missing_sample', detail: 'no sample in window' }]);\n"
        "const stale = parseStaleSources(['r1: missing_sample (no sample in window)']);\n"
        "const cell = { row_kind: 'device', row_id: 'd', reader_id: 'r1',\n"
        "  mapping: { mapping_status: 'confirmed', observability: 'direct' },\n"
        "  power: { measurement_status: 'unknown', estimated_power_w: null } };\n"
        "const fresh = deviceCellFacts([cell]);\n"
        "const facts = deviceCellFacts([cell], stale);\n"
        "console.log(JSON.stringify({\n"
        f"  plain: plain.get({lit(PLUG_READER)}),\n"
        f"  doubled: doubled.get({lit(PLUG_READER)}),\n"
        "  obj: obj.get('r1'),\n"
        "  hit: staleForReaders(stale, ['other', 'r1']),\n"
        "  miss: staleForReaders(stale, ['other']),\n"
        "  fresh: { stale: fresh.stale, cell_numeric: fresh.cell_numeric },\n"
        "  staleFacts: { stale: facts.stale, cell_numeric: facts.cell_numeric, reason: facts.stale_reason, readers: facts.stale_readers },\n"
        "}));\n"
    )
    out = run_esm(program, shim=EVENT_DOM_SHIM)
    for key in ("plain", "doubled"):
        assert out[key]["reader_id"] == PLUG_READER, out[key]
        assert out[key]["code"] == "missing_sample", out[key]
        assert out[key]["reason"] == "missing_sample (no sample in window)", out[key]
    assert out["obj"]["reason"] == "missing_sample (no sample in window)", out["obj"]
    assert out["hit"]["reason"] == "missing_sample (no sample in window)", out["hit"]
    assert out["miss"] is None, out
    assert out["fresh"] == {"stale": False, "cell_numeric": False}, out
    assert out["staleFacts"] == {
        "stale": True,
        "cell_numeric": False,
        "reason": "missing_sample (no sample in window)",
        "readers": ["r1"],
    }, out["staleFacts"]


def _plug_list_api(*, stale: bool = True, cell_power: dict | None = None) -> dict:
    row = _numeric_row(PLUG, "Plug (8cca…)", 0.6, mapping="confirmed", status="measured",
                       reader=PLUG_READER, method="direct_reading",
                       source_reader_ids=[PLUG_READER])
    row["has_power"] = True
    cell = _cell_with(PLUG, PLUG_READER, mapping="confirmed", observability="direct",
                      power=cell_power or {"measurement_status": "unknown", "estimated_power_w": None})
    api = {
        "/devices": [row],
        "/matrix": {
            "rows": [{"kind": "device", "row_id": PLUG, "label": "Plug (8cca…)", "children": []}],
            "columns": [{"kind": "reader", "reader_id": PLUG_READER, "label": "Plug (8cca…)"}],
            "cells": [cell],
            "stale_sources": [LIVE_STALE] if stale else [],
        },
        "/endpoints": [],
        "/diagnostics": {"models": {"available": True, "devices": {}, "subjects": []}},
        "/status": {},
        "/health": {},
        "/snapshot": {},
        "/topology/tree": _tree([(PLUG, "Plug (8cca…)", PLUG_READER)]),
    }
    return api


def test_devices_card_stale_reader_names_reason_suppresses_confirmed_and_cell_count() -> None:
    _require_node()
    card = _render_devices(_plug_list_api())["cards"][PLUG]
    assert "Stale reader" in card, card
    assert "Confirmed" not in card, card
    assert "Provisional" not in card, card
    assert "Reader stale — missing_sample (no sample in window); the last stored value is not fresh" in card, card
    assert "Matrix cell present — no reading yet" in card, card
    assert "1 matrix cell" not in card, card
    assert "reader stale (missing_sample (no sample in window))" in card, card
    assert "0.6 W" in card, card


def test_devices_card_fresh_reader_with_numeric_cell_keeps_confirmed_and_cell_count() -> None:
    _require_node()
    api = _plug_list_api(stale=False, cell_power={
        "measurement_status": "measured", "estimated_power_w": 0.6,
        "bounds": {"lower_w": 0.6, "upper_w": 0.6, "basis": "posterior"},
    })
    card = _render_devices(api)["cards"][PLUG]
    assert "Stale reader" not in card, card
    assert "Confirmed" in card, card
    assert "1 matrix cell" in card, card
    assert "Matrix cell present — no reading yet" not in card, card


def _plug_detail_api(*, stale: bool = True,
                     old_triple: dict | None = None) -> dict:
    old = old_triple or {"topology_version_id": "topo-1797", "mapping_version_id": "map-361",
                         "model_set_id": "mset-611a98e76462"}
    row = _numeric_row(PLUG, "Plug (8cca…)", 0.6, mapping="confirmed", status="measured",
                       reader=PLUG_READER, method="direct_reading",
                       source_reader_ids=[PLUG_READER], versions=old)
    rec = _numeric_record(PLUG, 0.6, created_at="2026-12-28T19:37:18+00:00",
                          estimate_status="measured", reader=PLUG_READER,
                          method="direct_reading", versions=old, record_id="rec-plug")
    api = _detail_api(PLUG, "Plug (8cca…)", PLUG_READER, "confirmed", [rec], row=row,
                      versions=old)
    cell = _cell_with(PLUG, PLUG_READER, mapping="confirmed", observability="direct",
                      power={"measurement_status": "unknown", "estimated_power_w": None})
    _detail_with_cell(api, PLUG, cell)
    api["/matrix"]["versions"] = {"topology_version_id": "topo-1880",
                                  "mapping_version_id": "map-366",
                                  "model_set_id": "mset-bb7f02d2bfbe"}
    api["/matrix"]["stale_sources"] = [LIVE_STALE] if stale else []
    api["/diagnostics"]["models"]["devices"] = {}
    api["/diagnostics"]["models"]["subjects"] = []
    return api


def test_plug_detail_stale_reader_is_named_and_stale_badges_suppress_confirmed_direct() -> None:
    _require_node()
    out = _render_device(_plug_detail_api(), PLUG)
    visible = out["visible"]
    assert "Reader stale — missing_sample (no sample in window). This last stored value is not a fresh reading." in visible, visible[:1200]
    assert "Stale reader" in visible, visible[:2600]
    assert "Stale reader — missing_sample (no sample in window); its last stored value is not fresh." in visible, visible[1500:2600]
    assert "Confirmed Direct" not in visible, visible[1500:2600]
    assert "Mapping cells Reader Status How observed" in visible, visible[1500:2600]
    cells = visible[visible.index("Mapping cells"):]
    assert "stale reader" in cells, cells[:500]
    assert "confirmed direct" not in cells, cells[:500]
    assert "No model version recorded for this estimate" in visible, visible[-1800:]


def test_plug_detail_fresh_reader_keeps_confirmed_direct_badges() -> None:
    _require_node()
    visible = _render_device(_plug_detail_api(stale=False), PLUG)["visible"]
    assert "Reader stale" not in visible, visible[:1200]
    assert "Stale reader" not in visible, visible[:2600]
    assert "Confirmed" in visible and "Direct" in visible, visible[1500:2600]
    cells = visible[visible.index("Mapping cells"):]
    assert "confirmed" in cells and "direct" in cells, cells[:500]


# --------------------------------------------------------------------------- #
# 6. Topology actor fallback (dedicated pins; existing copy tests updated too)
# --------------------------------------------------------------------------- #


def test_topology_actor_fallback_is_structural_not_automatic() -> None:
    _require_node()
    versions = [
        {"version_id": "topo-1", "number": 1, "status": "superseded", "edge_ids_json": "[]",
         "change_event_id": None, "created_at": "2026-12-27T23:01:00+00:00"},
        {"version_id": "topo-2", "number": 2, "status": "active", "edge_ids_json": "[1]",
         "change_event_id": "evt-2", "created_at": "2026-12-27T23:02:00+00:00"},
    ]
    program = (
        _WALK
        + "import { state } from './core.js';\n"
        + "import { versionHistoryCard } from './view-devices.js';\n"
        + f"const versions = {lit(versions)};\n"
        + "state.matrix.showRawIds = false;\n"
        + "const card = versionHistoryCard(null, null, versions);\n"
        + "const rows = walk(card).filter((n) => n.tagName === 'tr' && (n.children || []).some((c) => c.tagName === 'td'));\n"
        + "console.log(JSON.stringify({ rows: rows.map((r) => r.children.map((c) => c.textContent)), text: card.textContent }));\n"
    )
    out = run_esm(program, shim=_SHIM)
    rows = {r[1]: r for r in out["rows"]}
    assert rows["1"][5] == "Structural inference update", rows["1"]
    assert rows["1"][6] == "No configuration change recorded", rows["1"]
    assert rows["2"][5] == "Change event recorded" and rows["2"][6] == "Change event recorded", rows["2"]
    assert "Automatic" not in out["text"] and "Automated update" not in out["text"], out["text"]


# --------------------------------------------------------------------------- #
# 7. Export coverage note without changing the exported JSON
# --------------------------------------------------------------------------- #


_EXPORT_COVERAGE = {
    "device_id": "dev_x",
    "inference_results": [],
    "learning_observations": [{"id": "o1"}, {"id": "o2"}, {"id": "o3"}],
    "model_versions": [{"version_id": "m1"}, {"version_id": "m2"}],
}
_EXPORT_FULL = {"device_id": "dev_x", "inference_results": [{"id": "r1"}],
                "learning_observations": [], "model_versions": []}
_COVERAGE_NOTE = ("no stored inference results are in this export yet; it includes "
                  "3 learning observations and 2 model versions.")


def test_export_coverage_note_only_when_results_empty_with_learning_history() -> None:
    _require_node()
    program = (
        "import { exportCoverageNote } from './view-devices.js';\n"
        f"const out = {{\n"
        f"  coverage: exportCoverageNote({lit(_EXPORT_COVERAGE)}),\n"
        f"  full: exportCoverageNote({lit(_EXPORT_FULL)}),\n"
        "  empty: exportCoverageNote({ inference_results: [] }),\n"
        "  fallback: exportCoverageNote({ device_id: 'dev_x' }),\n"
        "  nil: exportCoverageNote(null),\n"
        "};\n"
        "console.log(JSON.stringify(out));\n"
    )
    out = run_esm(program, shim=_SHIM)
    assert out["coverage"] == _COVERAGE_NOTE, out
    assert out["full"] == "" and out["empty"] == "" and out["fallback"] == "" and out["nil"] == "", out


def test_copy_export_adds_coverage_note_to_toast_and_keeps_json_bytes() -> None:
    _require_node()
    program = _export_program(
        "import { copyExport } from './view-devices.js';\n"
        "await copyExport('dev_x');\n",
        api={"/export/dev_x": _EXPORT_COVERAGE},
        clipboard="ok",
    )
    out = run_esm(program, shim=EVENT_DOM_SHIM)
    assert out["unhandled"] == [], out["unhandled"]
    assert out["copied"] and json.loads(out["copied"][0]) == _EXPORT_COVERAGE, out["copied"]
    assert out["toastText"].startswith("Export copied"), out["toastText"]
    assert _COVERAGE_NOTE in out["toastText"], out["toastText"]
    assert out["requests"] == [["GET", "/export/dev_x"]], out["requests"]


def test_copy_export_without_coverage_gap_keeps_original_toast() -> None:
    _require_node()
    program = _export_program(
        "import { copyExport } from './view-devices.js';\n"
        "await copyExport('dev_x');\n",
        api={"/export/dev_x": _EXPORT_FULL},
        clipboard="ok",
    )
    out = run_esm(program, shim=EVENT_DOM_SHIM)
    assert out["unhandled"] == [], out["unhandled"]
    assert json.loads(out["copied"][0]) == _EXPORT_FULL, out["copied"]
    assert "no stored inference results" not in out["toastText"], out["toastText"]


def test_download_export_adds_coverage_note_to_toast_and_keeps_json_bytes() -> None:
    _require_node()
    body = (
        "const clicks = [];\n"
        "const blobs = [];\n"
        "const origCreate = document.createElement;\n"
        "document.createElement = (tag) => {\n"
        "  const n = origCreate(tag);\n"
        "  if (tag === 'a') n.click = () => { clicks.push({ download: n.download || n.attrs.download || null, href: n.href || n.attrs.href || null }); };\n"
        "  return n;\n"
        "};\n"
        "if (globalThis.URL) {\n"
        "  URL.createObjectURL = (blob) => { blobs.push(blob); return 'blob:wm-test'; };\n"
        "  URL.revokeObjectURL = () => {};\n"
        "} else {\n"
        "  globalThis.URL = { createObjectURL: (blob) => { blobs.push(blob); return 'blob:wm-test'; }, revokeObjectURL: () => {} };\n"
        "}\n"
        "import { downloadExport } from './view-devices.js';\n"
        "await downloadExport('dev_x');\n"
        "let blobText = null;\n"
        "if (blobs.length && blobs[0] && typeof blobs[0].text === 'function') blobText = await blobs[0].text();\n"
        "globalThis.__blobText = blobText;\n"
    )
    program = _export_program(body, api={"/export/dev_x": _EXPORT_COVERAGE},
                              clipboard="reject").replace(
        "  clicks: typeof clicks === 'undefined' ? [] : clicks,\n",
        "  clicks: typeof clicks === 'undefined' ? [] : clicks,\n"
        "  blobText: typeof __blobText === 'undefined' ? null : __blobText,\n",
    )
    out = run_esm(program, shim=EVENT_DOM_SHIM)
    assert out["unhandled"] == [], out["unhandled"]
    assert out["clicks"] and out["clicks"][0]["download"] == "dev_x.json", out
    assert out["blobText"] is not None and json.loads(out["blobText"]) == _EXPORT_COVERAGE, out["blobText"]
    assert "Export downloaded" in out["toastText"], out["toastText"]
    assert _COVERAGE_NOTE in out["toastText"], out["toastText"]
    assert out["requests"] == [["GET", "/export/dev_x"]], out["requests"]


# --------------------------------------------------------------------------- #
# 8. Debug event groups: list status vs detail status disagreement
# --------------------------------------------------------------------------- #


def _debug_disagreement_api(*, list_status: str, detail_status: str) -> dict:
    listed = _group("grp-a", revision=2, status=list_status)
    detail_group = _group("grp-a", revision=2, status=detail_status)
    detail = {
        "group_id": "grp-a",
        "group_revision": 2,
        "status": detail_status,
        "versions": listed["versions"],
        "latest_group": detail_group,
        "revisions": [detail_group],
        "records": [],
        "event_evidence": [],
        "ha_events": [],
        "members": [],
    }
    return {
        "/events": [listed],
        "/events/grp-a": detail,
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
        "/matrix": {},
        "/endpoints": [],
        "/snapshot": {},
    }


def test_debug_event_groups_shows_both_statuses_when_detail_differs_from_list() -> None:
    _require_node()
    out = _render_debug(_debug_disagreement_api(list_status="provisional",
                                                detail_status="confirmed"), raw=False)
    assert "detail status (confirmed) differs from the list status (provisional)" in out["text"], out["text"][:2000]
    status_cells = [c for c in out["cells"] if "differs from the list status" in c]
    assert status_cells, out["cells"][:30]
    assert "Provisional" in status_cells[0] and "Confirmed" in status_cells[0], status_cells[0]
    assert "→" in status_cells[0], status_cells[0]


def test_debug_event_groups_keeps_single_status_badge_when_list_and_detail_agree() -> None:
    _require_node()
    out = _render_debug(_debug_disagreement_api(list_status="confirmed",
                                                detail_status="confirmed"), raw=False)
    assert "differs from the list status" not in out["text"], out["text"][:2000]
    assert not any("→" in c for c in out["cells"] if "Confirmed" in c), out["cells"][:30]
