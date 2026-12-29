"""dev.44 panel fixes: scene-first hero/detail, Debug evidence refs, copy nits.

Failing-first tests for the findings from the dev.44 live payload:

1. A strip device page whose ``/devices`` row carries ``negative_estimate``
   with no flat scene flag, while its newest stored record is a scene step
   (``is_scene_estimate: true``), reads as a scene on the hero, the Estimate
   card, Why this number, the next step and the records table — never as
   "Stored negative reading" / "a saved negative reading is not a real power
   level".  A plain non-scene stored negative keeps the dev.38 wording, and a
   scene sibling that also carries ``shared_ct_mapping_unconfirmed`` stays
   scene-first.
2. The Debug device-estimate and group-estimate tables render evidence refs
   as DOM nodes, never ``[object HTMLSpanElement]``; Raw IDs on shows the ids.
3. Theater/vanity hero and next-step derive from the same record/scene facts
   so they cannot tell different stories for the same device.

Everything executes the real shipped ES modules under node.
"""

from __future__ import annotations

import pytest

from tests.unit.panel_harness import lit, node_path, run_esm
from tests.unit.test_panel_debug import _FETCH_STUB, _group, _health, _record
from tests.unit.test_panel_dev43_devices import (
    _FETCH,
    _SHIM,
    _WALK,
    _cell,
    _detail_api,
    _history,
    _rec,
    _render_device,
    _row,
    _shared_record,
    SCENE_HERO,
    SCENE_STEP,
    SCENE_WHY,
    SHARED_REASON,
    SHARED_STEP,
    STRIP,
)

THEATER = "dev_auto_media_room_basement_theater_pot_lights"
VANITY = "dev_auto_master_ensuite_bathroom_master_ensuite_bathroom_vanity_lights"
STORED_NEGATIVE_HERO = "unknown (the stored reading was a negative power, not a real load level)"
STORED_NEGATIVE_DETAIL = "Stored negative reading — a saved reading before negative power was refused for this load."
SAVED_NEGATIVE_STEP = "a saved negative reading is not a real power level"


def _require_node() -> None:
    if not node_path():
        pytest.skip("node is not installed; the panel does not need it at runtime")


def _negative_record(device_id: str, *, scene: bool = False,
                     created_at: str = "2026-12-29T06:23:22Z") -> dict:
    est = {
        "subject_kind": "device",
        "subject_id": device_id,
        "display_name": None,
        "point_w": None,
        "bounds": {"lower_w": 0.0, "upper_w": None, "basis": "non_negativity"},
        "status": "unknown",
        "identifiability": "insufficient_evidence",
        "method": "none",
        "unavailable_reason": "negative_estimate",
    }
    if scene:
        est["is_scene_estimate"] = True
    row = {
        "record_id": "rec-neg",
        "event_group_id": "grp-neg",
        "interpretation_revision": 10,
        "reason": "window_closed",
        "created_at": created_at,
        "status": "confirmed",
        "record_status": "confirmed",
        "point_w": None,
        "estimate_status": "unknown",
        "identifiability": "insufficient_evidence",
        "unavailable_reason": "negative_estimate",
        "estimate": est,
    }
    if scene:
        row["is_scene_estimate"] = True
    return row


def _off_record(device_id: str, *, decrease: float = 0.1161324005456913,
                created_at: str = "2026-12-29T18:00:25Z") -> dict:
    est = {
        "subject_kind": "device",
        "subject_id": device_id,
        "display_name": None,
        "point_w": None,
        "bounds": {"lower_w": 0.0, "upper_w": None, "basis": "non_negativity"},
        "status": "unknown",
        "identifiability": "insufficient_evidence",
        "method": "none",
        "unavailable_reason": "off_transition_identified",
        "transition": "off",
        "transition_identifiable": True,
        "decrease_w": decrease,
    }
    return {
        "record_id": "rec-off",
        "event_group_id": "grp-off",
        "interpretation_revision": 10,
        "reason": "window_closed",
        "created_at": created_at,
        "status": "provisional",
        "record_status": "provisional",
        "point_w": None,
        "estimate_status": "unknown",
        "identifiability": "insufficient_evidence",
        "unavailable_reason": "off_transition_identified",
        "transition": "off",
        "transition_identifiable": True,
        "decrease_w": decrease,
        "estimate": est,
    }


# --------------------------------------------------------------------------- #
# 1. Strip scene: hero / Estimate detail / next-step / records all scene
# --------------------------------------------------------------------------- #


def test_strip_scene_newest_record_makes_hero_estimate_next_step_and_records_scene() -> None:
    _require_node()
    row = _row(STRIP, "Upstairs Hallway Strip Lights", "negative_estimate")
    api = _detail_api(
        STRIP, "Upstairs Hallway Strip Lights", "refoss_main_panel_l2", "confirmed",
        [_negative_record(STRIP, scene=True)], row=row,
    )
    visible = _render_device(api, STRIP)["visible"]
    assert SCENE_HERO in visible, visible[:1600]
    assert SCENE_WHY in visible, visible[:2200]
    assert visible.count(SCENE_WHY) >= 2, visible[:2400]  # hero detail / Estimate / records
    assert SCENE_STEP in visible, visible[:1600]
    assert "Stored negative reading" not in visible, visible[:2200]
    assert "stored reading was a negative power" not in visible, visible[:2200]
    assert SAVED_NEGATIVE_STEP not in visible, visible[:2200]


def test_plain_non_scene_stored_negative_keeps_dev38_wording() -> None:
    _require_node()
    row = _row(STRIP, "Upstairs Hallway Strip Lights", "negative_estimate")
    api = _detail_api(
        STRIP, "Upstairs Hallway Strip Lights", "refoss_main_panel_l2", "confirmed",
        [_negative_record(STRIP, scene=False)], row=row,
    )
    visible = _render_device(api, STRIP)["visible"]
    assert STORED_NEGATIVE_HERO in visible, visible[:1600]
    assert STORED_NEGATIVE_DETAIL in visible, visible[:1800]
    assert SAVED_NEGATIVE_STEP in visible, visible[:1800]
    assert SCENE_HERO not in visible, visible[:2200]
    assert SCENE_STEP not in visible, visible[:2200]


def test_scene_sibling_shared_ct_mapping_stays_scene_first_on_every_surface() -> None:
    _require_node()
    row = _row(STRIP, "Upstairs Hallway Strip Lights", "shared_ct_mapping_unconfirmed")
    api = _detail_api(
        STRIP, "Upstairs Hallway Strip Lights", "refoss_main_panel_l2", "provisional",
        [_shared_record(STRIP, scene=True)], row=row,
    )
    visible = _render_device(api, STRIP)["visible"]
    assert SCENE_HERO in visible, visible[:1600]
    assert SCENE_WHY in visible, visible[:2200]
    assert SCENE_STEP in visible, visible[:1600]
    assert SHARED_REASON not in visible, visible[:2200]
    assert SHARED_STEP not in visible, visible[:2200]


# --------------------------------------------------------------------------- #
# 2. Theater/vanity hero and next-step share one story
# --------------------------------------------------------------------------- #


def test_theater_list_scene_with_newest_off_record_hero_and_next_step_agree() -> None:
    _require_node()
    row = _row(THEATER, "Basement Theater Pot Lights", "multi_light_scene")
    api = _detail_api(
        THEATER, "Basement Theater Pot Lights", "refoss_main_panel_lights_ct1", "confirmed",
        [_off_record(THEATER)], row=row,
    )
    visible = _render_device(api, THEATER)["visible"]
    assert SCENE_HERO in visible, visible[:1600]
    assert SCENE_STEP in visible, visible[:1600]
    assert "identified OFF — the load switched off" not in visible, visible[:2200]


def test_theater_newest_scene_record_beside_off_record_is_scene_everywhere() -> None:
    _require_node()
    row = _row(THEATER, "Basement Theater Pot Lights", "multi_light_scene")
    records = [
        _off_record(THEATER, created_at="2026-12-29T18:00:25Z"),
        _negative_record(THEATER, scene=True, created_at="2026-12-29T18:05:00Z"),
    ]
    api = _detail_api(
        THEATER, "Basement Theater Pot Lights", "refoss_main_panel_lights_ct1", "confirmed",
        records, row=row,
    )
    visible = _render_device(api, THEATER)["visible"]
    assert SCENE_HERO in visible, visible[:1600]
    assert SCENE_WHY in visible, visible[:2200]
    assert SCENE_STEP in visible, visible[:1600]
    assert "identified OFF — the load switched off" not in visible, visible[:2200]


def test_theater_detail_negative_transition_with_scene_newest_stays_scene() -> None:
    _require_node()
    row = _row(THEATER, "Basement Theater Pot Lights", "negative_transition_published_as_unknown")
    records = [
        _negative_record(THEATER, scene=True, created_at="2026-12-29T18:05:00Z"),
        _off_record(THEATER, created_at="2026-12-29T18:00:25Z"),
    ]
    api = _detail_api(
        THEATER, "Basement Theater Pot Lights", "refoss_main_panel_lights_ct1", "confirmed",
        records, row=row,
    )
    visible = _render_device(api, THEATER)["visible"]
    assert SCENE_HERO in visible, visible[:1600]
    assert SCENE_WHY in visible, visible[:2200]
    assert SCENE_STEP in visible, visible[:1600]
    assert "Switched off — this change shows how much power dropped" not in visible, visible[:2200]
    assert "Stored negative reading" not in visible, visible[:2200]


def test_vanity_off_record_hero_and_next_step_agree_on_identified_off() -> None:
    _require_node()
    row = _row(VANITY, "Master Ensuite Bathroom Vanity Lights", "not_yet_estimated")
    api = _detail_api(
        VANITY, "Master Ensuite Bathroom Vanity Lights", "refoss_main_panel_lights_ct1",
        "confirmed", [_off_record(VANITY, decrease=72.1)], row=row,
    )
    visible = _render_device(api, VANITY)["visible"]
    assert "identified OFF — the load switched off" in visible, visible[:1800]
    assert "the remaining power level is unknown" in visible, visible[:1800]
    assert "What to do: no action needed — the switch-off is identified" in visible, visible[:1600]
    assert SCENE_STEP not in visible, visible[:1600]


# --------------------------------------------------------------------------- #
# 3. Debug evidence refs render as nodes, never [object HTMLSpanElement]
# --------------------------------------------------------------------------- #


def _debug_api() -> dict:
    group = _group("grp-a", revision=2)
    record = _record(2, reason="window_closed")
    for estimate in record["result"]["device_estimates"]:
        estimate["evidence_refs"] = [
            {"kind": "event_evidence", "id": "evd-1"},
            {"kind": "ha_event", "id": "ha-1"},
        ]
    for estimate in record["result"]["group_estimates"]:
        estimate["evidence_refs"] = [
            {"kind": "event_evidence", "id": "evd-1"},
            {"kind": "ha_event", "id": "ha-1"},
        ]
    return {
        "/events": [group],
        "/events/grp-a": {
            "group_id": "grp-a",
            "group_revision": 2,
            "status": "confirmed",
            "versions": _group("grp-a")["versions"],
            "latest_group": group,
            "revisions": [group],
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


def _render_debug(api: dict, *, raw: bool) -> dict:
    program = (
        _FETCH_STUB
        + f"globalThis.__api = {lit(api)};\n"
        + "import { state } from './core.js';\n"
        + "import { renderDebug } from './view-debug.js';\n"
        + f"state.matrix.showRawIds = {'true' if raw else 'false'};\n"
        + "const root = document.createElement('div');\n"
        + "document.body.append(root);\n"
        + "await renderDebug(root, new AbortController().signal);\n"
        + "const walk = (n, out = []) => { if (n instanceof Node) out.push(n); for (const c of n.children || []) walk(c, out); return out; };\n"
        + "const tables = walk(root).filter((n) => n.tagName === 'table');\n"
        + "const rows = tables.flatMap((t) => walk(t).filter((n) => n.tagName === 'tr' && (n.children || []).some((c) => c.tagName === 'td')));\n"
        + "const cells = rows.flatMap((tr) => tr.children.map((c) => c.textContent));\n"
        + "console.log(JSON.stringify({ text: root.textContent, cells }));\n"
    )
    return run_esm(program, shim=_SHIM)


def test_debug_evidence_refs_render_as_nodes_not_object_strings() -> None:
    _require_node()
    raw_off = _render_debug(_debug_api(), raw=False)
    assert "[object HTMLSpanElement]" not in raw_off["text"], raw_off["text"][:2000]
    assert all("[object " not in cell for cell in raw_off["cells"]), raw_off["cells"][:20]
    raw_on = _render_debug(_debug_api(), raw=True)
    assert "[object HTMLSpanElement]" not in raw_on["text"], raw_on["text"][:2000]
    assert "event_evidence:evd-1" in raw_on["text"], raw_on["text"][:3000]
    assert "ha_event:ha-1" in raw_on["text"], raw_on["text"][:3000]
    # Both the device and group estimate rows carry the refs.
    ref_cells = [c for c in raw_on["cells"] if "event_evidence:evd-1" in c]
    assert len(ref_cells) >= 2, ref_cells


# --------------------------------------------------------------------------- #
# 4. Older versions cue is version-conditional (already; pinned here)
# --------------------------------------------------------------------------- #


def test_newest_scene_record_gets_older_versions_cue_only_on_version_mismatch() -> None:
    _require_node()
    current = {"topology_version_id": "topo-1878", "mapping_version_id": "map-364", "model_set_id": "mset-1"}
    same = _negative_record(STRIP, scene=True)
    same["versions"] = dict(current)
    old = _negative_record(STRIP, scene=True)
    old["record_id"] = "rec-old"
    old["created_at"] = "2026-12-29T05:00:00Z"
    old["versions"] = {"topology_version_id": "topo-1865", "mapping_version_id": "map-361", "model_set_id": "mset-1"}
    out_same = _history([same], current)
    assert out_same["text"].count("Older versions") == 0, out_same["text"]
    out_old = _history([same, old], current)
    assert out_old["text"].count("Older versions") == 1, out_old["text"]
