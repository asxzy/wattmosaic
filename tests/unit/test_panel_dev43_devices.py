"""dev.43 panel: device page honesty (item 242 confirm round).

Failing-first tests for three findings from the dev.42 live payload:

1. A scene sibling (every member row of a scene result now carries
   ``is_scene_estimate: true`` flat, even siblings whose newest record is
   ``shared_ct_mapping_unconfirmed``) reads as a scene on the Devices card,
   the device detail hero/estimate/why, the next step and the history row.
   A plain non-scene shared-mapping row keeps the dev.42 mapping wording.
2. The learned model line names the spread and the sample count of the active
   level and the learned OFF step when the model payload publishes ``mad_w``
   and ``transition_delta``; the blocker half stays intact and a legacy
   payload without those fields keeps the original wording.
3. History rows computed under an older topology/mapping version than the
   device's current versions get an "Older versions" cue with readable
   versions in the title; matching rows and rows without versions do not.

Everything executes the real shipped ES modules under node.
"""

from __future__ import annotations

import pytest

from tests.unit.panel_harness import EVENT_DOM_SHIM, lit, node_path, run_esm

STRIP = "dev_auto_upstairs_hallway_upstairs_hallway_strip_light"
TOILET = "dev_auto_basement_bathroom_basement_bathroom_toilet_pot_lights"
BURNER = "dev_auto_boiler_burner_flame"
DOCK = "dev_auto_basement_laundry_basement_dock_mop_drying"

SCENE_HERO = "unknown (several loads changed together in one scene — the step stays shared)"
SCENE_WHY = (
    "Several lights or devices changed together in one scene — "
    "the measured step cannot be assigned to this one load alone."
)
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
EXTENDED_LINE = (
    "Model v6 learned (about 9.70 W when on ± 0.22 W MAD, 3 readings); "
    "learned OFF step about 9.75 W (7 changes) — what is missing is a confirmed "
    "mapping for the shared circuit, not more training."
)
LEGACY_LINE = (
    "Model v6 learned (about 9.70 W when on) — what is missing is a confirmed "
    "mapping for the shared circuit, not more training."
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


def _row(device_id: str, name: str, unavailable: str, *, scene: bool = False,
         versions: dict | None = None) -> dict:
    row = {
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
        "versions": versions or {
            "topology_version_id": "topo-1",
            "mapping_version_id": "map-1",
            "model_set_id": "mset-1",
        },
        "updated_at": "2026-12-29T06:12:29Z",
        "provisional": False,
        "unavailable_reason": unavailable,
    }
    if scene:
        row["is_scene_estimate"] = True
    return row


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


def _models_payload(device_id: str, version: int, *, extended: bool = True) -> dict:
    spec: dict = {"kind": "fixed", "levels": {"active": {"median_w": 9.699, "n": 3}}}
    if extended:
        spec["levels"]["active"]["mad_w"] = 0.216
        spec["transition_delta"] = {
            "off": {"median_w": -9.745, "mad_w": 0.2495, "n": 7},
            "on": {"median_w": 9.699, "mad_w": 0.216, "n": 3},
        }
    return {
        "subject_id": device_id,
        "active": {
            "version_id": f"mdl-{device_id}-{version}",
            "number": version,
            "model_class": "FIXED",
            "basis": "DELTA",
            "status": "active",
            "spec": spec,
            "created_at": "2026-12-29T06:07:14+00:00",
        },
        "versions": [{"number": version, "model_class": "FIXED", "spec": {"kind": "fixed"}}],
    }


def _shared_record(device_id: str, *, scene: bool = False) -> dict:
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
    row = {
        "record_id": "rec-shared",
        "event_group_id": "grp-shared",
        "interpretation_revision": 4,
        "reason": "window_closed",
        "created_at": "2026-12-29T12:56:07Z",
        "status": "confirmed",
        "record_status": "confirmed",
        "point_w": None,
        "estimate_status": "unknown",
        "identifiability": "insufficient_evidence",
        "unavailable_reason": "shared_ct_mapping_unconfirmed",
        "estimate": est,
    }
    if scene:
        row["is_scene_estimate"] = True
        est["is_scene_estimate"] = True
    return row


def _detail_api(device_id: str, name: str, reader: str, mapping: str, records: list[dict],
                *, row: dict | None = None, versions: dict | None = None,
                models: dict | None = None) -> dict:
    row = row or _row(device_id, name, "not_yet_estimated", versions=versions)
    cell = _cell(device_id, reader, mapping)
    api: dict = {
        "/devices": [row],
        "/matrix": {
            "rows": [{"kind": "device", "row_id": device_id, "label": name, "children": []}],
            "columns": [{"kind": "reader", "reader_id": reader, "label": reader}],
            "cells": [cell],
        },
        "/endpoints": [],
        "/diagnostics": {"models": {"available": True, "devices": {
            device_id: {"version": 6, "sample_count": 3},
        }, "subjects": [device_id]}},
        "/status": {},
        "/health": {},
        "/snapshot": {},
        "/topology/tree": _tree([(device_id, name, reader)]),
        f"/devices/{device_id}/records": records,
        f"/matrix/rows/{device_id}": [cell],
    }
    if models is not None:
        api[f"/models/{device_id}"] = models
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
# 1. Scene sibling: reason + next-step on cards and detail, mapping stays plain
# --------------------------------------------------------------------------- #


def test_reason_helpers_scene_sibling_beats_shared_mapping() -> None:
    _require_node()
    program = (
        "import { absentReason, absentNextStep } from './reasons.js';\n"
        "const sibling = { unavailable_reason: 'shared_ct_mapping_unconfirmed', is_scene_estimate: true };\n"
        "const sceneReason = { unavailable_reason: 'multi_light_scene' };\n"
        "const plain = { unavailable_reason: 'shared_ct_mapping_unconfirmed' };\n"
        "console.log(JSON.stringify({\n"
        "  sibReason: absentReason('card', sibling),\n"
        "  sibStep: absentNextStep(sibling),\n"
        "  sceneReason: absentReason('card', sceneReason),\n"
        "  sceneStep: absentNextStep(sceneReason),\n"
        "  plainReason: absentReason('card', plain),\n"
        "  plainStep: absentNextStep(plain),\n"
        "}));\n"
    )
    out = run_esm(program, shim=_SHIM)
    assert out["sibReason"] == SCENE_HERO, out
    assert out["sibStep"]["text"] == SCENE_STEP, out
    assert out["sibStep"]["href"] == "#/help", out
    assert out["sceneReason"] == SCENE_HERO, out
    assert out["sceneStep"]["text"] == SCENE_STEP, out
    assert out["plainReason"] == SHARED_REASON, out
    assert out["plainStep"]["text"].startswith(SHARED_STEP), out
    assert out["plainStep"]["href"] == "#/topology", out


def _cards_api() -> dict:
    devices = [
        _row(DOCK, "Basement Dock Mop drying", "shared_ct_mapping_unconfirmed"),
        _row(STRIP, "Upstairs Hallway Strip Lights", "shared_ct_mapping_unconfirmed", scene=True),
    ]
    cells = [
        _cell(DOCK, "refoss_main_panel_l1", "provisional"),
        _cell(STRIP, "refoss_main_panel_l2", "provisional"),
    ]
    rows = [{"kind": "device", "row_id": d["subject_id"], "label": d["display_name"], "children": []}
            for d in devices]
    return {
        "/devices": devices,
        "/matrix": {"rows": rows, "columns": [], "cells": cells},
        "/endpoints": [],
        "/diagnostics": {"models": {"available": True, "devices": {}, "subjects": []}},
        "/status": {},
        "/health": {},
        "/snapshot": {},
        "/topology/tree": _tree([
            (DOCK, "Basement Dock Mop drying", "refoss_main_panel_l1"),
            (STRIP, "Upstairs Hallway Strip Lights", "refoss_main_panel_l2"),
        ]),
    }


def test_devices_cards_scene_sibling_reads_as_scene_and_plain_mapping_stays_plain() -> None:
    _require_node()
    cards = _render_devices(_cards_api())["cards"]

    sibling = cards[STRIP]
    assert SCENE_HERO in sibling, sibling
    assert SCENE_STEP in sibling, sibling
    assert SHARED_STEP not in sibling, sibling
    assert "not yet an estimate (shared circuit mapping" not in sibling, sibling
    assert "wait for learning" not in sibling.lower(), sibling

    dock = cards[DOCK]
    assert SHARED_REASON in dock, dock
    assert SHARED_STEP in dock, dock
    assert SCENE_HERO not in dock, dock
    assert SCENE_STEP not in dock, dock


def test_detail_scene_sibling_from_newest_record_shows_scene_everywhere() -> None:
    _require_node()
    api = _detail_api(STRIP, "Upstairs Hallway Strip Lights", "refoss_main_panel_l2",
                      "provisional", [_shared_record(STRIP, scene=True)])
    out = _render_device(api, STRIP)
    visible = out["visible"]
    assert SCENE_HERO in visible, visible[:1600]
    assert SCENE_STEP in visible, visible[:1600]
    assert SCENE_WHY in visible, visible[:2200]
    assert GENERIC_NOT_YET not in visible, visible[:2200]
    assert SHARED_STEP not in visible, visible[:2200]
    assert "not yet an estimate (shared circuit mapping" not in visible, visible[:2200]
    # The history row kept the scene wording over the mapping label.
    assert SHARED_RECORD not in visible, visible[:2200]


def test_detail_scene_sibling_from_flat_devices_row_shows_scene_everywhere() -> None:
    _require_node()
    row = _row(STRIP, "Upstairs Hallway Strip Lights", "shared_ct_mapping_unconfirmed", scene=True)
    api = _detail_api(STRIP, "Upstairs Hallway Strip Lights", "refoss_main_panel_l2",
                      "provisional", [_shared_record(STRIP, scene=True)], row=row)
    out = _render_device(api, STRIP)
    visible = out["visible"]
    assert SCENE_HERO in visible, visible[:1600]
    assert SCENE_STEP in visible, visible[:1600]
    assert GENERIC_NOT_YET not in visible, visible[:2200]
    assert SHARED_STEP not in visible, visible[:2200]
    assert "not yet an estimate (shared circuit mapping" not in visible, visible[:2200]


def test_detail_plain_shared_mapping_keeps_dev42_mapping_wording() -> None:
    _require_node()
    api = _detail_api(BURNER, "Boiler Burner flame", "refoss_main_panel_kitchen_plug_ct2",
                      "provisional", [_shared_record(BURNER)])
    out = _render_device(api, BURNER)
    visible = out["visible"]
    assert SHARED_REASON in visible, visible[:1600]
    assert SHARED_STEP in visible, visible[:1800]
    assert SHARED_RECORD in visible, visible[:2200]
    assert SCENE_HERO not in visible, visible[:2200]
    assert GENERIC_NOT_YET not in visible, visible[:2200]


def test_v3_device_model_carries_scene_flag_and_versions() -> None:
    _require_node()
    program = (
        "import { v3DeviceModel } from './view-devices.js';\n"
        "const versions = { topology_version_id: 'topo-1878', mapping_version_id: 'map-363', model_set_id: 'mset-1' };\n"
        "const row = { device_id: 'd1', name: 'D1', versions, unavailable_reason: 'shared_ct_mapping_unconfirmed', is_scene_estimate: true, estimate: { subject_id: 'd1', unavailable_reason: 'shared_ct_mapping_unconfirmed', is_scene_estimate: true } };\n"
        "const recScene = [{ record_id: 'r1', created_at: '2026-12-29T12:00:00Z', unavailable_reason: 'shared_ct_mapping_unconfirmed', is_scene_estimate: true, estimate: { unavailable_reason: 'shared_ct_mapping_unconfirmed', is_scene_estimate: true } }];\n"
        "const mRow = v3DeviceModel(row, [], [], null, null);\n"
        "const mRec = v3DeviceModel({ device_id: 'd2', estimate: { subject_id: 'd2', unavailable_reason: 'not_yet_estimated' } }, [], recScene, null, null);\n"
        "const plain = v3DeviceModel({ device_id: 'd3', estimate: { subject_id: 'd3', unavailable_reason: 'shared_ct_mapping_unconfirmed' } }, [], [], null, null);\n"
        "console.log(JSON.stringify({ row: { scene: mRow.is_scene_estimate, versions: mRow.versions }, rec: { scene: mRec.is_scene_estimate }, plain: { scene: plain.is_scene_estimate, versions: plain.versions } }));\n"
    )
    out = run_esm(program, shim=_SHIM)
    assert out["row"]["scene"] is True, out
    assert out["row"]["versions"]["topology_version_id"] == "topo-1878", out
    assert out["row"]["versions"]["mapping_version_id"] == "map-363", out
    assert out["rec"]["scene"] is True, out
    assert out["plain"]["scene"] is False, out
    assert out["plain"]["versions"] is None, out


# --------------------------------------------------------------------------- #
# 2. Learned model range / sample context
# --------------------------------------------------------------------------- #


def test_learned_model_extended_payload_names_spread_samples_and_off_step() -> None:
    _require_node()
    api = _detail_api(TOILET, "Master Ensuite Bathroom Toilet Pot Lights",
                      "refoss_main_panel_lights_ct1", "provisional",
                      [_shared_record(TOILET)],
                      models=_models_payload(TOILET, 6, extended=True))
    out = _render_device(api, TOILET)
    visible = out["visible"]
    assert EXTENDED_LINE in visible, visible[:2000]
    assert "what is missing is a confirmed mapping for the shared circuit, not more training." in visible
    assert "About 9.70 W ± 0.22 W MAD" in visible, visible[:2600]
    # No duplicate contradictory "when on" range line in the learned card.
    assert visible.count("± 0.22 W MAD") == 2, visible[:2600]
    assert "wait for learning" not in visible.lower(), visible[:1600]


def test_learned_model_legacy_payload_keeps_pinned_wording() -> None:
    _require_node()
    api = _detail_api(TOILET, "Master Ensuite Bathroom Toilet Pot Lights",
                      "refoss_main_panel_lights_ct1", "provisional",
                      [_shared_record(TOILET)],
                      models=_models_payload(TOILET, 6, extended=False))
    out = _render_device(api, TOILET)
    visible = out["visible"]
    assert LEGACY_LINE in visible, visible[:2000]
    assert "MAD" not in visible, visible[:2000]
    assert "learned OFF step" not in visible, visible[:2000]
    assert "About 9.70 W" in visible, visible[:2600]


# --------------------------------------------------------------------------- #
# 3. Old-version record row cue
# --------------------------------------------------------------------------- #


def _history(records: list[dict], versions: dict | None, *, show_raw: bool = False) -> dict:
    program = (
        _FETCH
        + _WALK
        + "import { state } from './core.js';\n"
        + "import { v3HistoryCard } from './view-devices.js';\n"
        + f"const records = {lit(records)};\n"
        + f"const model = {{ records, observed_by: [], models: [], versions: {lit(versions)} }};\n"
        + f"state.matrix.showRawIds = {'true' if show_raw else 'false'};\n"
        + "const node = v3HistoryCard(model, null);\n"
        + "const tables = walk(node).filter((n) => n.tagName === 'table');\n"
        + "const rows = walk(node).filter((n) => n.tagName === 'tr' && (n.children || []).some((c) => c.tagName === 'td'));\n"
        + "const badges = walk(node).filter((n) => hasClass(n, 'badge')).map((n) => ({ text: n.textContent, title: (n.attrs && n.attrs.title) || '' }));\n"
        + "console.log(JSON.stringify({\n"
        + "  headings: walk(tables[0]).filter((n) => n.tagName === 'th').map((n) => n.textContent),\n"
        + "  rows: rows.map((tr) => tr.children.map((c) => c.textContent)),\n"
        + "  badges,\n"
        + "  text: node.textContent,\n"
        + "}));\n"
    )
    return run_esm(program, shim=_SHIM)


CURRENT = {"topology_version_id": "topo-1878", "mapping_version_id": "map-363", "model_set_id": "mset-e9"}


def _rec(record_id: str, created_at: str, *, versions: dict | None = None,
         unavailable: str | None = None, point_w: float | None = None) -> dict:
    row: dict = {
        "record_id": record_id,
        "event_group_id": f"grp-{record_id}",
        "interpretation_revision": 1,
        "reason": "window_closed",
        "created_at": created_at,
        "status": "confirmed",
        "record_status": "confirmed",
        "point_w": point_w,
        "estimate_status": "estimated" if point_w is not None else "unknown",
        "unavailable_reason": unavailable,
    }
    if versions is not None:
        row["versions"] = versions
    return row


def test_history_old_version_row_gets_cue_and_current_and_versionless_rows_do_not() -> None:
    _require_node()
    records = [
        _rec("rec-old", "2026-12-29T01:50:04Z", versions={
            "topology_version_id": "topo-1800", "mapping_version_id": "map-361"},
            point_w=414.0),
        _rec("rec-cur", "2026-12-29T12:00:00Z", versions={
            "topology_version_id": "topo-1878", "mapping_version_id": "map-363"},
            point_w=415.0),
        _rec("rec-nov", "2026-12-29T12:30:00Z", point_w=416.0),
    ]
    out = _history(records, CURRENT)
    assert out["headings"] == [
        "Record", "Reason", "Record status", "Estimate status", "Power",
        "Revision", "When", "Event group",
    ], out["headings"]
    rows = out["rows"]
    assert len(rows) == 3, rows
    old = next(r for r in rows if "Rev 1" in r[5] and r[4] == "414 W")
    cur = next(r for r in rows if r[4] == "415 W")
    nov = next(r for r in rows if r[4] == "416 W")
    assert "Older versions" in old[1], old
    assert "Older versions" not in cur[1], cur
    assert "Older versions" not in nov[1], nov
    assert out["text"].count("Older versions") == 1, out["text"]
    cue = [b for b in out["badges"] if b["text"] == "Older versions"]
    assert len(cue) == 1, out["badges"]
    assert cue[0]["title"] == (
        "Older versions: record Topology v1800 / Mapping v361 vs current "
        "Topology v1878 / Mapping v363"
    ), cue[0]
    # Raw ids stay out of visible text.
    assert "topo-1800" not in out["text"] and "map-361" not in out["text"], out["text"]


def test_history_old_version_cue_title_carries_raw_ids_when_raw_on_and_partial_mismatch() -> None:
    _require_node()
    records = [
        _rec("rec-map-old", "2026-12-29T11:00:00Z", versions={
            "topology_version_id": "topo-1878", "mapping_version_id": "map-361"},
            point_w=100.0),
        _rec("rec-topo-old", "2026-12-29T12:00:00Z", versions={
            "topology_version_id": "topo-1800", "mapping_version_id": "map-363"},
            point_w=200.0),
    ]
    out = _history(records, CURRENT, show_raw=True)
    cue = [b for b in out["badges"] if b["text"] == "Older versions"]
    assert len(cue) == 2, out["badges"]
    titles = " | ".join(b["title"] for b in cue)
    assert "rec-map-old" not in titles
    assert "map-361" in titles and "map-363" in titles, titles
    assert "topo-1800" in titles and "topo-1878" in titles, titles
