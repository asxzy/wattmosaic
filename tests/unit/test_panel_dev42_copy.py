"""dev.42 panel copy honesty round 2 (item 238).

Failing-first tests for the dev.41 functional-confirm findings:

1. A multi-light scene record (``negative_estimate`` with
   ``is_scene_estimate: true``) reads as a scene everywhere on the device
   page: hero reason, next-step, "Why this number" and Estimate card.  A plain
   non-scene stored negative keeps its stored-negative wording.
2. A device whose newest record names a concrete reason (identified OFF,
   mapping blocker, scene) never also prints the generic
   "Not yet estimated — this load is placed on the active topology…" line.
3. ``/devices`` cards name the mapping blocker instead of "wait for learning"
   when the matrix shows a provisional shared mapping; a learned model with
   an unconfirmed mapping says "mapping not confirmed yet"; a learned model
   with a confirmed mapping no longer says "wait for learning" either; a
   placed load with no matrix cell uses the mapped-no-cell step.
4. Topology version history uses neutral labels ("Automatic" /
   "Automated update") unless a change event or real creator/summary exists.
5. The records-table Reason prefers a concrete ``shared_ct_mapping_unconfirmed``
   reason over the generic lifecycle "Window Closed".

Everything executes the real shipped ES modules under node.
"""

from __future__ import annotations

import pytest

from tests.unit.panel_harness import EVENT_DOM_SHIM, lit, node_path, run_esm

STRIP = "dev_auto_upstairs_hallway_upstairs_hallway_strip_light"
TOILET = "dev_auto_basement_bathroom_basement_bathroom_toilet_pot_lights"
THEATER = "dev_auto_media_room_basement_theater_pot_lights"
BURNER = "dev_auto_boiler_burner_flame"
HUMID = "dev_auto_main_floor_humidifier_running"
DOCK = "dev_auto_basement_laundry_basement_dock_mop_drying"

SCENE_WHY = (
    "Several lights or devices changed together in one scene — "
    "the measured step cannot be assigned to this one load alone."
)
SCENE_HERO = "unknown (several loads changed together in one scene — the step stays shared)"
SCENE_STEP = (
    "What to do: no action needed — several loads changed at once in one scene, "
    "so the step stays shared until they switch separately."
)
SHARED_REASON = "not yet an estimate (shared circuit mapping is not confirmed yet)"
SHARED_STEP = (
    "What to do: this load shares a circuit with other loads and its mapping is "
    "not confirmed yet"
)
SHARED_RECORD = (
    "Shared CT mapping unconfirmed — this load shares a circuit with other loads "
    "and its mapping is not confirmed yet."
)
GENERIC_NOT_YET = (
    "Not yet estimated — this load is placed on the active topology, "
    "but the engine has not published a power estimate for it yet."
)


def _require_node() -> None:
    if not node_path():
        pytest.skip("node is not installed; the panel does not need it at runtime")


_FETCH = r"""
const __requests = [];
const __api = {};
globalThis.fetch = async (url, init) => {
  const path = String(url).replace(/^.*\/api\/v1/, '');
  __requests.push(path);
  const key = path.split('?')[0];
  if (key in __api && __api[key] !== null) {
    return { ok: true, status: 200, text: async () => JSON.stringify(__api[key]) };
  }
  return { ok: false, status: 404, text: async () => '{"error":"not_found","detail":"Not Found","retryable":false}' };
};
if (!document.querySelector) document.querySelector = () => null;
if (!document.querySelectorAll) document.querySelectorAll = () => [];
Node.prototype.scrollIntoView = function () {};
Node.prototype.focus = function () {};
Node.prototype.querySelectorAll = function () { return []; };
"""

_SHIM = EVENT_DOM_SHIM + r"""
if (!('hidden' in Node.prototype)) {
  Object.defineProperty(Node.prototype, 'hidden', {
    get() { return this._hidden === true; },
    set(v) { this._hidden = Boolean(v); },
    configurable: true,
  });
}
if (!Node.prototype.removeAttribute) Node.prototype.removeAttribute = function () {};
document.activeElement = null;
"""

_WALK = r"""
const walk = (n, out = []) => {
  if (!n || !(n instanceof Node)) return out;
  out.push(n);
  for (const c of n.children || []) if (c instanceof Node) walk(c, out);
  return out;
};
const hasClass = (n, cls) => String((n && n.className) || '').split(/\s+/).includes(cls);
const visibleText = (root) => {
  const parts = [];
  const rec = (n) => {
    if (!n) return;
    if (n instanceof Node) {
      if (n.hidden === true) return;
      if (hasClass(n, 'raw-id')) return;
      for (const c of n.children || []) {
        if (c instanceof Node) rec(c); else parts.push(String(c));
      }
      if (!n.children.length && n._text) parts.push(String(n._text));
    } else parts.push(String(n));
  };
  rec(root);
  return parts.join(' ').replace(/\s+/g, ' ').trim();
};
"""


def _row(device_id: str, name: str, unavailable: str) -> dict:
    return {
        "subject_kind": "device",
        "subject_id": device_id,
        "display_name": name,
        "point_w": None,
        "bounds": {"lower_w": 0.0, "upper_w": None, "basis": "non_negativity"},
        "status": "unknown",
        "identifiability": "insufficient_evidence",
        "method": "none",
        "confidence": {},
        "source_reader_ids": [],
        "evidence_refs": [],
        "versions": {
            "topology_version_id": "topo-1",
            "mapping_version_id": "map-1",
            "model_set_id": "mset-1",
        },
        "updated_at": "2026-12-29T06:12:29Z",
        "provisional": False,
        "unavailable_reason": unavailable,
    }


def _cell(device_id: str, reader_id: str, mapping: str) -> dict:
    return {
        "row_kind": "device",
        "row_id": device_id,
        "reader_id": reader_id,
        "mapping": {"observability": "unknown", "mapping_status": mapping},
        "power": {"measurement_status": "unknown", "estimated_power_w": None},
        "identifiability": "insufficient_evidence",
        "group_id": None,
    }


def _tree(entries: list[tuple[str, str, str]]) -> dict:
    return {
        "stats": {"panels": 1, "circuits": 4, "devices": len(entries), "unplaced_devices": 0},
        "roots": [
            {
                "id": f"device:{did}@{rid}",
                "kind": "device",
                "label": name,
                "device_id": did,
                "reader_id": rid,
                "children": [],
            }
            for did, name, rid in entries
        ],
    }


def _models_payload(device_id: str, version: int, median_w: float) -> dict:
    return {
        "subject_id": device_id,
        "active": {
            "version_id": f"mdl-{device_id}-{version}",
            "number": version,
            "model_class": "FIXED",
            "basis": "DELTA",
            "status": "active",
            "spec": {"kind": "fixed", "levels": {"active": {"median_w": median_w, "n": 3}}},
            "created_at": "2026-12-29T06:07:14+00:00",
        },
        "versions": [{"number": version, "model_class": "FIXED", "spec": {"kind": "fixed"}}],
    }


def _scene_record() -> dict:
    est = {
        "subject_kind": "device",
        "subject_id": STRIP,
        "display_name": None,
        "point_w": None,
        "bounds": {"lower_w": 0.0, "upper_w": None, "basis": "non_negativity"},
        "status": "unknown",
        "identifiability": "insufficient_evidence",
        "method": "none",
        "unavailable_reason": "negative_estimate",
        "is_scene_estimate": True,
    }
    return {
        "record_id": "rec-scene",
        "event_group_id": "grp-scene",
        "interpretation_revision": 10,
        "reason": "window_closed",
        "created_at": "2026-12-29T06:23:22Z",
        "status": "confirmed",
        "record_status": "confirmed",
        "point_w": None,
        "estimate_status": "unknown",
        "identifiability": "insufficient_evidence",
        "unavailable_reason": "negative_estimate",
        "is_scene_estimate": True,
        "estimate": est,
    }


def _plain_negative_record() -> dict:
    return {
        "record_id": "rec-neg",
        "event_group_id": "grp-neg",
        "interpretation_revision": 2,
        "reason": "initial",
        "created_at": "2026-12-28T05:39:12Z",
        "status": "provisional",
        "record_status": "provisional",
        "point_w": None,
        "estimate_status": "unknown",
        "unavailable_reason": "negative_estimate",
        "estimate": {"unavailable_reason": "negative_estimate", "point_w": None},
    }


def _off_record(device_id: str, decrease: float) -> dict:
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
        "interpretation_revision": 7,
        "reason": "window_closed",
        "created_at": "2026-12-29T12:23:30Z",
        "status": "confirmed",
        "record_status": "confirmed",
        "point_w": None,
        "estimate_status": "unknown",
        "unavailable_reason": "off_transition_identified",
        "transition": "off",
        "transition_identifiable": True,
        "decrease_w": decrease,
        "estimate": est,
    }


def _shared_record(device_id: str) -> dict:
    est = {
        "subject_kind": "device",
        "subject_id": device_id,
        "display_name": None,
        "point_w": None,
        "bounds": {"lower_w": 0.0, "upper_w": None, "basis": "non_negativity"},
        "status": "unknown",
        "identifiability": "insufficient_evidence",
        "method": "none",
        "unavailable_reason": "shared_ct_mapping_unconfirmed",
    }
    return {
        "record_id": "rec-shared",
        "event_group_id": "grp-shared",
        "interpretation_revision": 4,
        "reason": "window_closed",
        "created_at": "2026-12-29T12:56:07Z",
        "status": "confirmed",
        "record_status": "confirmed",
        "point_w": None,
        "estimate_status": "unknown",
        "unavailable_reason": "shared_ct_mapping_unconfirmed",
        "estimate": est,
    }


def _detail_api(device_id: str, name: str, reader: str, mapping: str, records: list[dict],
                *, model_version: int | None = None, median_w: float = 91.7) -> dict:
    row = _row(device_id, name, "not_yet_estimated")
    cell = _cell(device_id, reader, mapping)
    diag_devices = {}
    if model_version is not None:
        diag_devices[device_id] = {"version": model_version, "sample_count": 5}
    api: dict = {
        "/devices": [row],
        "/matrix": {
            "rows": [{"kind": "device", "row_id": device_id, "label": name, "children": []}],
            "columns": [{"kind": "reader", "reader_id": reader, "label": reader}],
            "cells": [cell],
        },
        "/endpoints": [],
        "/diagnostics": {"models": {"available": True, "devices": diag_devices, "subjects": list(diag_devices)}},
        "/status": {},
        "/health": {},
        "/snapshot": {},
        "/topology/tree": _tree([(device_id, name, reader)]),
        f"/devices/{device_id}/records": records,
        f"/matrix/rows/{device_id}": [cell],
    }
    if model_version is not None:
        api[f"/models/{device_id}"] = _models_payload(device_id, model_version, median_w)
    return api


def _render_device(api: dict, device_id: str) -> dict:
    program = (
        _FETCH
        + _WALK
        + "import { state } from './core.js';\n"
        + "import { renderDevice } from './view-devices.js';\n"
        + f"Object.assign(__api, {lit(api)});\n"
        + "state.matrix.showRawIds = false;\n"
        + f"state.deviceId = {lit(device_id)};\n"
        + "const root = document.createElement('div'); document.body.append(root);\n"
        + "await renderDevice(root, new AbortController().signal);\n"
        + "console.log(JSON.stringify({ visible: visibleText(root), text: root.textContent, requests: __requests.slice() }));\n"
    )
    return run_esm(program, shim=_SHIM)


def _render_devices(api: dict) -> dict:
    program = (
        _FETCH
        + _WALK
        + "import { state } from './core.js';\n"
        + "import { renderDevices } from './view-devices.js';\n"
        + f"Object.assign(__api, {lit(api)});\n"
        + "state.matrix.showRawIds = false; state.devicesFilter = ''; state.devicesSort = 'name';\n"
        + "const root = document.createElement('div'); document.body.append(root);\n"
        + "await renderDevices(root, new AbortController().signal);\n"
        + "const cards = walk(root).filter((n) => hasClass(n, 'device-card'));\n"
        + "const byId = {};\n"
        + "for (const c of cards) {\n"
        + "  const href = String((c.attrs && c.attrs.href) || '');\n"
        + "  byId[decodeURIComponent(href.split('#/device/')[1] || '')] = c.textContent;\n"
        + "}\n"
        + "console.log(JSON.stringify({ cards: byId }));\n"
    )
    return run_esm(program, shim=_SHIM)


# --------------------------------------------------------------------------- #
# 1. Scene wording everywhere + plain negative unchanged
# --------------------------------------------------------------------------- #


def test_scene_record_reads_as_a_scene_on_every_device_surface() -> None:
    _require_node()
    api = _detail_api(STRIP, "Upstairs Hallway Strip Lights", "refoss_main_panel_l2",
                      "confirmed", [_scene_record()])
    out = _render_device(api, STRIP)
    visible = out["visible"]
    assert SCENE_HERO in visible, visible[:1600]
    assert SCENE_STEP in visible, visible[:1600]
    assert visible.count(SCENE_WHY) >= 2, visible[:2200]  # Why + Estimate card
    assert "Stored negative reading" not in visible, visible[:2200]
    assert "saved negative reading" not in visible, visible[:2200]
    assert "stored reading was a negative power" not in visible, visible[:2200]
    assert GENERIC_NOT_YET not in visible, visible[:2200]


def test_scene_and_plain_negative_reason_helpers_stay_distinct() -> None:
    _require_node()
    program = (
        "import { absentReason, absentNextStep } from './reasons.js';\n"
        "const scene = { unavailable_reason: 'negative_estimate', is_scene_estimate: true };\n"
        "const plain = { unavailable_reason: 'negative_estimate' };\n"
        "const multi = { unavailable_reason: 'multi_light_scene' };\n"
        "console.log(JSON.stringify({\n"
        "  sceneReason: absentReason('card', scene),\n"
        "  sceneStep: absentNextStep(scene),\n"
        "  multiReason: absentReason('card', multi),\n"
        "  plainReason: absentReason('card', plain),\n"
        "  plainStep: absentNextStep(plain),\n"
        "}));\n"
    )
    out = run_esm(program, shim=_SHIM)
    assert out["sceneReason"] == SCENE_HERO, out
    assert out["sceneStep"]["text"] == SCENE_STEP, out
    assert out["multiReason"] == SCENE_HERO, out
    assert out["plainReason"] == "unknown (the stored reading was a negative power, not a real load level)", out
    assert "saved negative reading" in out["plainStep"]["text"], out
    assert out["plainStep"]["href"] == "#/help"


# --------------------------------------------------------------------------- #
# 2. Toilet dual copy and detail single-reason copy
# --------------------------------------------------------------------------- #


def test_toilet_detail_never_prints_generic_not_yet_beside_identified_off() -> None:
    _require_node()
    api = _detail_api(TOILET, "Master Ensuite Bathroom Toilet Pot Lights",
                      "refoss_main_panel_lights_ct1", "provisional",
                      [_off_record(TOILET, 6.899)], model_version=6, median_w=9.7)
    out = _render_device(api, TOILET)
    visible = out["visible"]
    assert GENERIC_NOT_YET not in visible, visible[:2200]
    assert "identified OFF" in visible, visible[:1600]
    assert "6.90 W decrease" in visible, visible[:1600]
    assert "Model v6 learned (about 9.70 W when on) — what is missing is a confirmed mapping for the shared circuit, not more training." in visible, visible[:1800]
    assert SHARED_STEP in visible, visible[:1800]
    assert "wait for learning" not in visible.lower(), visible[:1800]
    # The generic placeholder must not survive in the hero detail line.
    assert "has not published a power estimate for it yet" not in visible.split("Model v6 learned")[0], visible[:1200]


def test_detail_mapping_blocker_record_never_prints_generic_not_yet_line() -> None:
    _require_node()
    api = _detail_api(BURNER, "Boiler Burner flame", "refoss_main_panel_kitchen_plug_ct2",
                      "provisional", [_shared_record(BURNER)])
    out = _render_device(api, BURNER)
    visible = out["visible"]
    assert GENERIC_NOT_YET not in visible, visible[:2200]
    assert SHARED_REASON in visible, visible[:1600]
    assert SHARED_REASON.replace(SHARED_REASON.split(" — ")[0], "Shared CT mapping unconfirmed") in visible or \
        "Shared CT mapping unconfirmed — this load shares a circuit with other loads and its mapping is not confirmed yet." in visible, visible[:1800]
    assert SHARED_STEP in visible, visible[:1800]
    assert "wait for learning" not in visible.lower(), visible[:1800]


# --------------------------------------------------------------------------- #
# 3. /devices cards: mapping vs learning
# --------------------------------------------------------------------------- #


def _cards_api() -> dict:
    devices = [
        _row(DOCK, "Basement Dock Mop drying", "shared_ct_mapping_unconfirmed"),
        _row(TOILET, "Master Ensuite Bathroom Toilet Pot Lights", "not_yet_estimated"),
        _row(THEATER, "Basement Theater Pot Lights", "not_yet_estimated"),
        _row(BURNER, "Boiler Burner flame", "not_yet_estimated"),
        _row(HUMID, "Main Floor Humidifier Running", "not_yet_estimated"),
    ]
    cells = [
        _cell(DOCK, "refoss_main_panel_l1", "provisional"),
        _cell(TOILET, "refoss_main_panel_lights_ct1", "provisional"),
        _cell(THEATER, "refoss_main_panel_lights_ct1", "confirmed"),
        _cell(BURNER, "refoss_main_panel_kitchen_plug_ct2", "provisional"),
    ]
    rows = [{"kind": "device", "row_id": d["subject_id"], "label": d["display_name"], "children": []}
            for d in devices]
    diag = {
        "models": {
            "available": True,
            "devices": {
                TOILET: {"version": 6, "sample_count": 3},
                THEATER: {"version": 6, "sample_count": 5},
            },
            "subjects": [TOILET, THEATER],
        }
    }
    return {
        "/devices": devices,
        "/matrix": {"rows": rows, "columns": [], "cells": cells},
        "/endpoints": [],
        "/diagnostics": diag,
        "/status": {},
        "/health": {},
        "/snapshot": {},
        "/topology/tree": _tree([
            (DOCK, "Basement Dock Mop drying", "refoss_main_panel_l1"),
            (TOILET, "Master Ensuite Bathroom Toilet Pot Lights", "refoss_main_panel_lights_ct1"),
            (THEATER, "Basement Theater Pot Lights", "refoss_main_panel_lights_ct1"),
            (BURNER, "Boiler Burner flame", "refoss_main_panel_kitchen_plug_ct2"),
            (HUMID, "Main Floor Humidifier Running", "refoss_main_panel_kitchen_plug_ct2"),
        ]),
    }


def test_devices_cards_name_the_mapping_blocker_and_never_say_wait_for_learning() -> None:
    _require_node()
    out = _render_devices(_cards_api())
    cards = out["cards"]

    toilet = cards[TOILET]
    assert "Learned model v6 (3 learned readings) — mapping not confirmed yet" in toilet, toilet
    assert "shared circuit mapping is not confirmed yet" in toilet, toilet
    assert "shares a circuit with other loads and its mapping is not confirmed yet" in toilet, toilet
    assert "wait for learning" not in toilet.lower(), toilet

    theater = cards[THEATER]
    assert "Learned model v6 (5 learned readings)" in theater, theater
    assert "mapping confirmed" in theater, theater
    assert "wait for learning" not in theater.lower(), theater

    burner = cards[BURNER]
    assert "shared circuit mapping is not confirmed yet" in burner, burner
    assert "shares a circuit with other loads and its mapping is not confirmed yet" in burner, burner
    assert "wait for learning" not in burner.lower(), burner
    # Dev.41: a placed load still says it is placed and has no estimate yet.
    assert "placed on the active topology" in burner, burner
    assert "has not published a power estimate" in burner, burner

    humid = cards[HUMID]
    assert "Assigned to a circuit — no matrix cell yet" in humid, humid
    assert "this load is assigned to its circuit but has no matrix cell (estimate) yet" in humid, humid
    assert "wait for learning" not in humid.lower(), humid

    dock = cards[DOCK]
    assert SHARED_REASON in dock, dock
    assert SHARED_STEP in dock, dock
    assert "wait for learning" not in dock.lower(), dock


# --------------------------------------------------------------------------- #
# 4. Topology version history labels
# --------------------------------------------------------------------------- #


def test_topology_history_uses_neutral_fallback_labels() -> None:
    _require_node()
    versions = [
        {"version_id": "topo-1", "number": 1, "status": "superseded",
         "edge_ids_json": "[]", "change_event_id": None,
         "created_at": "2026-12-27T23:01:00+00:00"},
        {"version_id": "topo-2", "number": 2, "status": "superseded",
         "edge_ids_json": "[]", "change_event_id": "evt-1",
         "created_at": "2026-12-27T23:02:00+00:00"},
        {"version_id": "topo-3", "number": 3, "status": "active",
         "edge_ids_json": "[1]", "change_event_id": "evt-2",
         "created_by": "owner", "summary": "Manual edit",
         "created_at": "2026-12-27T23:03:00+00:00"},
    ]
    program = (
        _WALK
        + "import { state } from './core.js';\n"
        + "import { versionHistoryCard } from './view-devices.js';\n"
        + f"const versions = {lit(versions)};\n"
        + "state.matrix.showRawIds = false;\n"
        + "const card = versionHistoryCard(null, null, versions);\n"
        + "const rows = walk(card).filter((n) => n.tagName === 'tr' && !(n.children || []).some((c) => c.tagName === 'details')\n"
        + "  && (n.children || []).some((c) => c.tagName === 'td'));\n"
        + "console.log(JSON.stringify({ rows: rows.map((r) => r.children.map((c) => c.textContent)), text: card.textContent }));\n"
    )
    out = run_esm(program, shim=_SHIM)
    rows = {r[1]: r for r in out["rows"]}
    # Dev.46 finding 6: a null created_by/summary with no change event is a
    # structural inference update, not an "Automatic" human action.
    assert rows["1"][5] == "Structural inference update" and rows["1"][6] == "No configuration change recorded", rows["1"]
    assert rows["2"][5] == "Change event recorded" and rows["2"][6] == "Change event recorded", rows["2"]
    assert rows["3"][5] == "owner" and rows["3"][6] == "Manual edit", rows["3"]
    assert "evidence changed" not in out["text"], out["text"]


# --------------------------------------------------------------------------- #
# 5. Records table Reason prefers the concrete reason
# --------------------------------------------------------------------------- #


def test_records_reason_prefers_concrete_mapping_reason_over_window_closed() -> None:
    _require_node()
    records = [
        _shared_record(DOCK),
        _scene_record(),
        _plain_negative_record(),
        {
            "record_id": "rec-plain",
            "event_group_id": "grp-plain",
            "reason": "window_closed",
            "created_at": "2026-12-29T12:50:00Z",
            "status": "confirmed",
            "record_status": "confirmed",
            "point_w": 0.1,
            "estimate_status": "measured",
            "unavailable_reason": None,
        },
    ]
    program = (
        _WALK
        + "import { state } from './core.js';\n"
        + "import { v3HistoryCard } from './view-devices.js';\n"
        + f"const records = {lit(records)};\n"
        + "state.matrix.showRawIds = false;\n"
        + "const node = v3HistoryCard({ records, observed_by: [], models: [] }, null);\n"
        + "const rows = walk(node).filter((n) => n.tagName === 'tr' && (n.children || []).some((c) => c.tagName === 'td'));\n"
        + "console.log(JSON.stringify({ rows: rows.map((tr) => tr.children.map((c) => c.textContent)) }));\n"
    )
    out = run_esm(program, shim=_SHIM)
    reasons = [row[1] for row in out["rows"]]
    assert SHARED_RECORD in reasons, reasons
    assert "Window Closed" in reasons, reasons  # only the plain row
    assert reasons.count("Window Closed") == 1, reasons
    assert SCENE_WHY in reasons, reasons
    assert "Negative stored reading — shown as unknown" in reasons, reasons
