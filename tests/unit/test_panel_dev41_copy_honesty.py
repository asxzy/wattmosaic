"""dev.41 copy-honesty findings: panel wording matches engine truth.

Findings covered (amara F1/F2/F5, chloe F4/F5, dev F2/F5):

1. A load whose real blocker is an unconfirmed shared-circuit mapping is
   described as a mapping blocker, never "wait for learning"; a learned model
   says a confirmed mapping is what is missing.
2. Learning counts distinguish the all-time stored readings from the current
   run's ``samples_seen`` (0 new this run so far).
3. A multi-light scene negative row is labelled as a scene step, not a single
   stored negative reading; the engine exposes the additive flat flag.
4. A load placed on a circuit with no matrix cell (mapped-but-not-yet-cell) is
   not called "not placed"/"no reader matched".
5. Topology header counts report placed devices (38 - 18 = 20), never the
   placed-plus-unplaced total.
6. Topology requests /topology/versions even when /topology/v3 succeeds; the
   version history shows active first, newest next, older behind a closed
   disclosure, and fallback By/Summary words instead of dash rows.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tests.unit.panel_harness import EVENT_DOM_SHIM, lit, node_path, run_esm

REPO_ROOT = Path(__file__).resolve().parents[2]
UI_DIR = REPO_ROOT / "addon" / "ui"
DEV15_DIR = REPO_ROOT / "tests" / "fixtures" / "v3_live_dev15_2026-12-25"
DEV30_DIR = REPO_ROOT / "tests" / "fixtures" / "v3_live_dev30_2026-12-27"
LIVE41_DIR = Path("/Users/asxzy/src/wattmosaic/data/raw/ui-live-dev41-2026-12-29/api")
TOILET = "dev_auto_basement_bathroom_basement_bathroom_toilet_pot_lights"
STRIP = "dev_auto_upstairs_hallway_upstairs_hallway_strip_light"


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


# --------------------------------------------------------------------------- #
# 1. Mapping blocker is not a learning blocker
# --------------------------------------------------------------------------- #


def test_shared_mapping_blocker_reason_and_next_step_never_say_wait_for_learning() -> None:
    _require_node()
    program = (
        "import { absentReason, absentNextStep } from './reasons.js';\n"
        "const a = absentReason('card', { unavailable_reason: 'shared_ct_mapping_unconfirmed' });\n"
        "const b = absentNextStep({ unavailable_reason: 'shared_ct_mapping_unconfirmed' });\n"
        "const c = absentNextStep({ identifiability: 'insufficient_evidence', mapping_status: 'provisional' });\n"
        "const d = absentNextStep({ identifiability: 'identifiable', cell_count: 1, mapping_status: 'confirmed' });\n"
        "console.log(JSON.stringify({ a, b, c, d }));\n"
    )
    out = run_esm(program, shim=_SHIM)
    assert out["a"] == "not yet an estimate (shared circuit mapping is not confirmed yet)", out
    for step in (out["b"], out["c"]):
        assert "shares a circuit with other loads and its mapping is not confirmed yet" in step["text"], step
        assert "no control to place or confirm it" in step["text"], step
        assert "wait for learning" not in step["text"].lower(), step
        assert step["href"] == "#/topology", step
    # The ordinary identifiable + cell load still waits for learning.
    assert "wait for learning" in out["d"]["text"].lower(), out


def _toilet_detail_api() -> dict:
    """Minimal live dev.41 toilet payload: learned model v4, provisional cell."""
    tree = {
        "stats": {"panels": 4, "circuits": 45, "devices": 38, "unplaced_devices": 18},
        "roots": [{
            "id": f"device:{TOILET}@refoss_main_panel_lights_ct1",
            "kind": "device",
            "label": "Master Ensuite Bathroom Toilet Pot Lights",
            "device_id": TOILET,
            "reader_id": "refoss_main_panel_lights_ct1",
            "children": [],
        }],
    }
    cell = {
        "row_kind": "device",
        "row_id": TOILET,
        "reader_id": "refoss_main_panel_lights_ct1",
        "mapping": {"observability": "unknown", "mapping_status": "provisional"},
        "power": {"measurement_status": "unknown", "estimated_power_w": None},
        "identifiability": "insufficient_evidence",
        "group_id": None,
    }
    records = [
        {   # newest: concrete mapping blocker
            "record_id": "rec-newest",
            "event_group_id": "grp-a",
            "interpretation_revision": 3,
            "reason": "initial",
            "created_at": "2026-12-29T06:32:30.763507+00:00",
            "status": "provisional",
            "record_status": "provisional",
            "point_w": None,
            "estimate_status": "unknown",
            "identifiability": "insufficient_evidence",
            "unavailable_reason": "shared_ct_mapping_unconfirmed",
            "estimate": {"unavailable_reason": "shared_ct_mapping_unconfirmed", "point_w": None},
        },
        {   # older placeholder never wins
            "record_id": "rec-older",
            "event_group_id": "grp-b",
            "interpretation_revision": 1,
            "reason": "initial",
            "created_at": "2026-12-27T23:53:38+00:00",
            "status": "provisional",
            "point_w": None,
            "estimate_status": "unknown",
            "identifiability": "insufficient_evidence",
            "unavailable_reason": "not_yet_estimated",
        },
    ]
    models = {
        "subject_id": TOILET,
        "active": {
            "version_id": "mdl-toilet-4",
            "number": 4,
            "model_class": "FIXED",
            "basis": "DELTA",
            "status": "active",
            "spec": {"kind": "fixed", "levels": {"active": {"median_w": 9.807, "n": 2}}},
            "created_at": "2026-12-29T06:07:14+00:00",
        },
        "versions": [{"number": 4, "model_class": "FIXED", "spec": {"kind": "fixed"}}],
    }
    return {
        "/devices": [{
            "subject_kind": "device",
            "subject_id": TOILET,
            "display_name": "Master Ensuite Bathroom Toilet Pot Lights",
            "point_w": None,
            "status": "unknown",
            "identifiability": "insufficient_evidence",
            "unavailable_reason": "not_yet_estimated",
            "bounds": {"lower_w": 0.0, "upper_w": None, "basis": "non_negativity"},
        }],
        "/matrix": {
            "rows": [{"kind": "device", "row_id": TOILET, "label": "Master Ensuite Bathroom Toilet Pot Lights", "children": []}],
            "columns": [],
            "cells": [cell],
        },
        "/endpoints": [],
        "/diagnostics": {"models": {"available": True, "devices": {TOILET: {"version": 4}}, "subjects": [TOILET]}},
        "/status": {},
        "/health": {},
        "/topology/tree": tree,
        f"/devices/{TOILET}/records": records,
        f"/matrix/rows/{TOILET}": [cell],
        f"/models/{TOILET}": models,
    }


def test_toilet_detail_names_the_mapping_blocker_not_more_training() -> None:
    _require_node()
    api = _toilet_detail_api()
    program = (
        _FETCH
        + _WALK
        + "import { state } from './core.js';\n"
        + "import { renderDevice } from './view-devices.js';\n"
        + f"Object.assign(__api, {lit(api)});\n"
        + f"state.deviceId = {lit(TOILET)};\n"
        + "state.matrix.showRawIds = false;\n"
        + "const root = document.createElement('div'); document.body.append(root);\n"
        + "await renderDevice(root, new AbortController().signal);\n"
        + "console.log(JSON.stringify({ visible: visibleText(root), requests: __requests.slice() }));\n"
    )
    out = run_esm(program, shim=_SHIM)
    visible = out["visible"]
    # The generic not_yet_estimated placeholder is overridden by the newest record.
    assert "shared circuit mapping is not confirmed yet" in visible, visible[:1200]
    assert "no estimate yet (not yet estimated" not in visible.lower(), visible[:1200]
    assert "Model v4 learned (about 9.81 W when on) — what is missing is a confirmed mapping for the shared circuit, not more training." in visible, visible[:1600]
    assert "shares a circuit with other loads and its mapping is not confirmed yet" in visible, visible[:1600]
    assert "wait for learning" not in visible.lower(), visible[:1600]


# --------------------------------------------------------------------------- #
# 2. All-time stored readings vs current-run samples
# --------------------------------------------------------------------------- #


def _persisted(total: int = 526, confirmed: int = 34, rejected: int = 492) -> dict:
    return {
        "available": True,
        "total": total,
        "confirmed": confirmed,
        "rejected": rejected,
        "provisional": 0,
        "dominant_rejection_reason": "not_independent",
        "dominant_rejection_count": rejected,
    }


def test_persisted_summary_distinguishes_all_time_from_current_run() -> None:
    _require_node()
    program = (
        "import { persistedObservationSummary, _currentRunSamples } from './reasons.js';\n"
        f"const p = {lit(_persisted())};\n"
        "console.log(JSON.stringify({\n"
        "  zero: persistedObservationSummary(p, 0),\n"
        "  four: persistedObservationSummary(p, 4),\n"
        "  absent: persistedObservationSummary(p),\n"
        "  cur: [_currentRunSamples({ samples_seen: 0 }), _currentRunSamples({}), _currentRunSamples(null, { samples_seen: 3 })],\n"
        "}));\n"
    )
    out = run_esm(program, shim=_SHIM)
    assert out["zero"] == (
        "Learning has 526 readings stored all-time (34 confirmed, 492 rejected, "
        "mostly because another load changed at the same time); 0 new this run so far."
    ), out
    assert out["four"].endswith("4 new this run so far."), out
    assert out["absent"].endswith("changed at the same time)."), out
    assert "new this run" not in out["absent"], out
    assert out["cur"] == [0, None, 3], out


def test_diagnostics_engine_card_reports_all_time_and_zero_new_this_run() -> None:
    _require_node()
    persisted = _persisted()
    learning = {
        "enabled": True,
        "active": True,
        "effective_state": "learning",
        "samples_seen": 0,
        "persisted": persisted,
    }
    health = {
        "status": "ok",
        "ha_connected": True,
        "engine_version": "0.3.0-dev.41",
        "details": {"learning_status": learning},
    }
    status = {"learning": learning}
    api = {
        "/diagnostics": {
            "ok": True,
            "generated_at": "2026-12-29T10:39:00Z",
            "contract_version": "4.4.0",
            "engine_health": {"status": "ok", "learning_active": True},
            "home_assistant": {"connected": True},
            "database": {"available": True, "healthy": True},
            "models": {"available": True, "count": 0, "subjects": [], "devices": {}},
            "channels": {},
            "aligner": {},
            "errors": {},
            "configuration": {},
            "runtime": {},
        },
        "/status": status,
        "/health": health,
        "/snapshot": {"observed_at": "2026-12-29T10:39:00Z", "device_estimates": []},
        "/matrix": {"rows": [], "cells": []},
    }
    program = (
        _FETCH
        + _WALK
        + "import { renderDiagnostics } from './view-diagnostics.js';\n"
        + f"Object.assign(__api, {lit(api)});\n"
        + "const root = document.createElement('div'); document.body.append(root);\n"
        + "await renderDiagnostics(root, new AbortController().signal);\n"
        + "const engine = walk(root).find((c) => c.tagName === 'section' && hasClass(c, 'card')\n"
        + "  && walk(c).some((k) => k.tagName === 'h2' && k.textContent === 'Engine'));\n"
        + "const banner = walk(root).find((n) => hasClass(n, 'status-banner'));\n"
        + "console.log(JSON.stringify({ engine: engine ? engine.textContent : null, banner: banner ? banner.textContent : null }));\n"
    )
    out = run_esm(program, shim=_SHIM)
    sentence = (
        "Learning has 526 readings stored all-time (34 confirmed, 492 rejected, "
        "mostly because another load changed at the same time); 0 new this run so far."
    )
    assert sentence in out["engine"], out["engine"]
    assert sentence in out["banner"], out["banner"]
    assert "no sample has been offered" not in out["banner"].lower(), out["banner"]


# --------------------------------------------------------------------------- #
# 3. Scene negative row wording + additive engine flag
# --------------------------------------------------------------------------- #


def _scene_row(flat: bool = True, flag: bool = True) -> dict:
    row = {
        "record_id": "rec-scene",
        "event_group_id": "grp-scene",
        "interpretation_revision": 10,
        "reason": "initial",
        "created_at": "2026-12-29T06:30:00Z",
        "status": "provisional",
        "record_status": "provisional",
        "point_w": None,
        "estimate_status": "unknown",
        "identifiability": "insufficient_evidence",
        "unavailable_reason": "negative_estimate",
        "estimate": {"unavailable_reason": "negative_estimate", "point_w": None},
    }
    if flag:
        if flat:
            row["is_scene_estimate"] = True
        else:
            row["estimate"]["is_scene_estimate"] = True
    return row


def test_scene_negative_row_is_named_as_a_scene_not_a_single_reading() -> None:
    _require_node()
    cases = {
        "flat": _scene_row(flat=True),
        "nested": _scene_row(flat=False),
        "plain": _scene_row(flag=False),
    }
    program = (
        _WALK
        + "import { v3HistoryCard } from './view-devices.js';\n"
        + f"const cases = {lit(cases)};\n"
        + "const reasonOf = (row) => {\n"
        + "  const node = v3HistoryCard({ records: [row], observed_by: [], models: [] }, null);\n"
        + "  const rows = walk(node).filter((n) => n.tagName === 'tr' && (n.children || []).some((c) => c.tagName === 'td'));\n"
        + "  return rows[0].children.map((c) => c.textContent)[1];\n"
        + "};\n"
        + "console.log(JSON.stringify({ flat: reasonOf(cases.flat), nested: reasonOf(cases.nested), plain: reasonOf(cases.plain) }));\n"
    )
    out = run_esm(program, shim=_SHIM)
    scene = "Several lights or devices changed together in one scene — the measured step cannot be assigned to this one load alone."
    assert out["flat"] == scene, out
    assert out["nested"] == scene, out
    assert out["plain"] == "Negative stored reading — shown as unknown", out


def test_engine_sets_is_scene_estimate_only_on_negative_rows() -> None:
    from wattmosaic_engine.negative_records import reinterpret_estimate_dict

    negative = {"subject_id": STRIP, "point_w": -170.4, "status": "estimated",
                "identifiability": "identifiable", "method": "joint_delta"}
    plain = reinterpret_estimate_dict(negative, scene=False)
    assert plain["unavailable_reason"] == "negative_estimate"
    assert plain["is_scene_estimate"] is False
    scene = reinterpret_estimate_dict(negative, scene=True)
    assert scene["unavailable_reason"] == "negative_estimate"
    assert scene["is_scene_estimate"] is True
    positive = {"subject_id": STRIP, "point_w": 12.0, "status": "estimated"}
    assert reinterpret_estimate_dict(positive, scene=True) is positive
    assert "is_scene_estimate" not in positive


def test_engine_flat_device_record_flag_is_scene_only_for_negative_rows(tmp_path: Path) -> None:
    from wattmosaic_engine.contracts import EventGroupStatus

    from tests.unit.test_off_transition_identified_dev39 import (
        GROUP as TOILET_GROUP,
    )
    from tests.unit.test_off_transition_identified_dev39 import (
        HA_OFF,
        _put_ha_event,
        _record,
        _toilet_estimate,
    )
    from tests.unit.test_off_transition_identified_dev39 import (
        _group as toilet_group,
    )
    from tests.unit.test_scene_off_transition_dev40 import (
        STRIP,
        _core,
        _group,
        _put_scene_ha_events,
        _scene_estimates,
        _scene_record,
    )

    core, db = _core(tmp_path)
    try:
        _put_scene_ha_events(db)
        repo = db.repos.evidence
        repo.put_group_revision(_group("grp-scene-check", 3, EventGroupStatus.CONFIRMED))
        repo.put_record(_scene_record(_scene_estimates(), revision=3, group_id="grp-scene-check"))
        (row,) = core.inference_records(STRIP)
        assert row["unavailable_reason"] == "negative_estimate"
        assert row["is_scene_estimate"] is True
        assert row["estimate"]["is_scene_estimate"] is True

        # A positive single-load row carries no scene flag, and an identified
        # single-light OFF keeps its transition fields without one.
        _put_ha_event(db, HA_OFF)
        repo.put_group_revision(toilet_group(TOILET_GROUP, 5))
        repo.put_record(_record(5, estimates=[_toilet_estimate()]))
        toilet_rows = core.inference_records(
            "dev_auto_basement_bathroom_basement_bathroom_toilet_pot_lights"
        )
        off_row = next(r for r in toilet_rows if r["unavailable_reason"] == "off_transition_identified")
        assert off_row["unavailable_reason"] == "off_transition_identified"
        assert "is_scene_estimate" not in off_row
        assert "is_scene_estimate" not in off_row["estimate"]
    finally:
        db.close()


# --------------------------------------------------------------------------- #
# 4. Mapped-but-no-cell copy
# --------------------------------------------------------------------------- #


def test_device_entries_marks_mapped_when_placed_set_is_supplied() -> None:
    _require_node()
    matrix = {
        "rows": [
            {"kind": "device", "row_id": "dev_placed_cell", "label": "Placed Cell", "children": []},
            {"kind": "device", "row_id": "dev_placed_nocell", "label": "Placed No Cell", "children": []},
            {"kind": "device", "row_id": "dev_unplaced_nocell", "label": "Unplaced No Cell", "children": []},
        ],
        "columns": [],
        "cells": [{
            "row_kind": "device",
            "row_id": "dev_placed_cell",
            "reader_id": "r1",
            "mapping": {"mapping_status": "confirmed", "observability": "direct"},
            "power": {"measurement_status": "estimated", "estimated_power_w": 5.0},
            "identifiability": "identifiable",
            "group_id": None,
        }],
    }
    program = (
        _WALK
        + "import { deviceEntries } from './labels.js';\n"
        + f"const matrix = {lit(matrix)};\n"
        + "const placed = new Set(['dev_placed_cell', 'dev_placed_nocell']);\n"
        + "const withSet = Object.fromEntries(deviceEntries([], matrix, [], placed).map((e) => [e.id, e.mapped]));\n"
        + "const noSet = Object.fromEntries(deviceEntries([], matrix, []).map((e) => [e.id, e.mapped]));\n"
        + "console.log(JSON.stringify({ withSet, noSet }));\n"
    )
    out = run_esm(program, shim=_SHIM)
    assert out["withSet"] == {
        "dev_placed_cell": True,
        "dev_placed_nocell": True,
        "dev_unplaced_nocell": False,
    }, out
    assert out["noSet"] == {
        "dev_placed_cell": False,
        "dev_placed_nocell": False,
        "dev_unplaced_nocell": False,
    }, out


def test_mapped_no_cell_card_and_detail_say_assigned_to_a_circuit() -> None:
    _require_node()
    program = (
        _WALK
        + "import { deviceCard } from './view-devices.js';\n"
        + "import { absentReason, absentNextStep } from './reasons.js';\n"
        + "const mapped = { adapted: true, id: 'h', name: 'Humidifier', has_estimate: false, has_power: false, "
        + "point_w: null, source: 'unknown', identifiability: 'insufficient_evidence', status: 'unknown', "
        + "cell_count: 0, mapped: true, unavailable_reason: 'not_yet_estimated', bounds: null, "
        + "source_reader_ids: [], reader_labels: [], updated_at: null };\n"
        + "const unmapped = { ...mapped, id: 'u', name: 'Unmapped', mapped: false, unavailable_reason: null };\n"
        + "const cardM = deviceCard(mapped);\n"
        + "const cardU = deviceCard(unmapped);\n"
        + "const reasonM = absentReason('card', {});\n"
        + "const stepM = absentNextStep({ cell_count: 0, mapped: true });\n"
        + "const stepU = absentNextStep({ cell_count: 0, mapped: false });\n"
        + "console.log(JSON.stringify({ cardM: cardM.textContent, cardU: cardU.textContent, reasonM, stepM, stepU }));\n"
    )
    out = run_esm(program, shim=_SHIM)
    assert "Assigned to a circuit — no matrix cell yet" in out["cardM"], out["cardM"]
    assert "Not placed on a circuit yet" not in out["cardM"], out["cardM"]
    assert out["stepM"]["text"] == (
        "What to do: this load is assigned to its circuit but has no matrix cell (estimate) yet "
        "— open Topology to see its circuit and reader."
    ), out["stepM"]
    assert "no reader has been matched" not in out["stepM"]["text"].lower(), out["stepM"]
    assert out["stepM"]["href"] == "#/topology", out["stepM"]
    assert "Not placed on a circuit yet" in out["cardU"], out["cardU"]
    assert "no reader has been matched to this load yet" in out["stepU"]["text"].lower(), out["stepU"]


# --------------------------------------------------------------------------- #
# 5. Topology placed count is placed devices, not placed + unplaced
# --------------------------------------------------------------------------- #


def test_topology_summary_placed_count_never_uses_total_devices() -> None:
    _require_node()
    tree = {"stats": {"panels": 4, "circuits": 45, "devices": 38, "unplaced_devices": 18,
                      "unplaced_circuits": 21}}
    tree_explicit = {"stats": {**tree["stats"], "placed_devices": 21}}
    program = (
        "import { topologySummary, topologyModel } from './view-topology.js';\n"
        f"const tree = {lit(tree)};\n"
        f"const explicit = {lit(tree_explicit)};\n"
        "const health = { details: { topology: { configured: true, devices: 38 } } };\n"
        "const model = topologyModel({ v3: null, endpoints: [], tree, health });\n"
        "const derived = topologySummary(model, tree).textContent;\n"
        "const explicitText = topologySummary(model, explicit).textContent;\n"
        "const bare = topologyModel({ v3: null, endpoints: [], tree, health: null });\n"
        "const noHa = topologySummary(bare, tree).textContent;\n"
        "console.log(JSON.stringify({ derived, explicitText, noHa }));\n"
    )
    out = run_esm(program, shim=_SHIM)
    assert "20 placed on circuits" in out["derived"], out["derived"]
    assert "38 placed on circuits" not in out["derived"], out["derived"]
    assert "18 of the 38 Home Assistant devices are not placed on a circuit" in out["derived"], out["derived"]
    assert "21 placed on circuits" in out["explicitText"], out["explicitText"]
    assert "38 placed on circuits" not in out["explicitText"], out["explicitText"]
    assert "20 placed on circuits" in out["noHa"], out["noHa"]
    assert "38 placed on circuits" not in out["noHa"], out["noHa"]


# --------------------------------------------------------------------------- #
# 6. Topology version history: requested, active first, bounded, fallback copy
# --------------------------------------------------------------------------- #


def test_topology_version_history_card_is_ordered_bounded_and_plain() -> None:
    _require_node()
    versions = [
        {"version_id": f"topo-{n}", "number": n, "status": "superseded",
         "edge_ids_json": "[]", "change_event_id": None,
         "created_at": f"2026-12-27T23:{n % 60:02d}:00+00:00"}
        for n in range(1, 10)
    ]
    versions.append({"version_id": "topo-10", "number": 10, "status": "active",
                     "edge_ids_json": "[1,2,3]", "change_event_id": "evt-1",
                     "created_at": "2026-12-27T23:30:00+00:00"})
    program = (
        _WALK
        + "import { state } from './core.js';\n"
        + "import { versionHistoryCard } from './view-devices.js';\n"
        + f"const versions = {lit(versions)};\n"
        + "state.matrix.showRawIds = false;\n"
        + "const card = versionHistoryCard(null, null, versions);\n"
        + "const nodes = walk(card);\n"
        + "const details = nodes.filter((n) => n.tagName === 'details');\n"
        + "const inDetails = new Set();\n"
        + "const mark = (n) => { for (const c of n.children || []) { inDetails.add(c); mark(c); } };\n"
        + "details.forEach(mark);\n"
        + "const rows = nodes.filter((n) => n.tagName === 'tr' && !inDetails.has(n)\n"
        + "  && (n.children || []).some((c) => c.tagName === 'td'));\n"
        + "const detailsRows = nodes.filter((n) => inDetails.has(n) && n.tagName === 'tr'\n"
        + "  && (n.children || []).some((c) => c.tagName === 'td'));\n"
        + "console.log(JSON.stringify({\n"
        + "  order: rows.map((r) => r.children[1].textContent),\n"
        + "  firstStatus: rows[0].children[2].textContent,\n"
        + "  by: rows.map((r) => r.children[5].textContent),\n"
        + "  summary: rows.map((r) => r.children[6].textContent),\n"
        + "  details: details.map((d) => ({ open: Boolean(d.attrs && d.attrs.open), summary: (d.children[0] || {}).textContent })),\n"
        + "  detailsCount: detailsRows.length,\n"
        + "  visible: visibleText(card),\n"
        + "  text: card.textContent,\n"
        + "}));\n"
    )
    out = run_esm(program, shim=_SHIM)
    assert out["order"] == ["10", "3", "2", "1"] or out["order"][0] == "10", out
    assert out["order"][0] == "10" and len(out["order"]) == 6, out["order"]
    assert "10" in out["firstStatus"] or "Active" in out["firstStatus"], out["firstStatus"]
    # The newest six rows are v10, v9, v8, v7, v6, v5; older v4..v1 are hidden.
    assert out["order"] == ["10", "9", "8", "7", "6", "5"], out["order"]
    assert out["details"] == [{"open": False, "summary": "Show 4 older versions"}], out["details"]
    assert out["detailsCount"] == 4, out["detailsCount"]
    assert out["by"][0] == "Change event recorded", out["by"]
    # Dev.42: neutral fallback labels when the payload carries no creator or
    # summary; never assume "evidence changed".  Dev.46 finding 6: rows without
    # a change event read as a structural inference update, never "Automatic".
    assert all(by == "Structural inference update" for by in out["by"][1:]), out["by"]
    assert out["summary"][0] == "Change event recorded", out["summary"]
    assert out["summary"][1] == "No configuration change recorded", out["summary"]
    assert "topo-10" not in out["visible"], out["visible"]
    assert "topo-10" in out["text"], "raw version id stays in the DOM behind Raw IDs"


def _render_topology(api: dict) -> dict:
    program = (
        _WALK
        + _FETCH
        + "import { state } from './core.js';\n"
        + "import { renderTopology } from './view-topology.js';\n"
        + f"Object.assign(__api, {lit(api)});\n"
        + "const _slots = (await import('./slots.js')).slots;\n"
        + "const _disc = await import('./view-discover.js');\n"
        + "_slots.discoverWindowSelect = _disc.discoverWindowSelect; _slots.topologyDiscoverSlot = _disc.topologyDiscoverSlot; _slots.topologyLearningBanner = _disc.topologyLearningBanner; _slots.runDiscovery = _disc.runDiscovery;\n"
        + "state.view = 'topology'; state.matrix.showRawIds = false;\n"
        + "const root = document.createElement('div'); document.body.append(root);\n"
        + "await renderTopology(root, new AbortController().signal);\n"
        + "console.log(JSON.stringify({ requests: __requests.slice(), visible: visibleText(root) }));\n"
    )
    return run_esm(program, shim=_SHIM)


def test_topology_requests_versions_even_when_v3_succeeds_and_shows_history() -> None:
    _require_node()
    live = {
        name: json.loads((DEV30_DIR / f"{name}.json").read_text(encoding="utf-8"))
        for name in ("health", "status", "snapshot", "devices", "matrix", "endpoints",
                     "residuals", "diagnostics", "topology_tree", "topology_v3",
                     "topology_versions")
    }
    api = {
        "/health": live["health"],
        "/status": live["status"],
        "/snapshot": live["snapshot"],
        "/devices": live["devices"],
        "/matrix": live["matrix"],
        "/endpoints": live["endpoints"],
        "/diagnostics": live["diagnostics"],
        "/topology/tree": live["topology_tree"],
        "/topology/v3": live["topology_v3"],
        "/topology/versions": live["topology_versions"],
    }
    out = _render_topology(api)
    assert "/topology/versions" in out["requests"], out["requests"]
    assert "/topology/v3" in out["requests"], out["requests"]
    visible = out["visible"]
    assert "v1386" in visible, visible[:1200]
    assert "Show 1380 older versions" in visible, visible[:1200]
    assert "20 placed on circuits" in visible, visible[:1200]
    assert "· 38 placed on circuits" not in visible, visible[:1200]
    assert "38 devices in Home Assistant · 38 placed on circuits" not in visible, visible[:1200]


def test_topology_versions_history_renders_rows_for_live_dev15_without_versions_payload() -> None:
    """Older engine without /topology/versions keeps its single-row fallback."""
    _require_node()
    names = ("health", "status", "snapshot", "devices", "matrix", "endpoints",
             "diagnostics", "topology_tree", "topology_v3")
    live = {name: json.loads((DEV15_DIR / f"{name}.json").read_text(encoding="utf-8")) for name in names}
    api = {
        "/health": live["health"],
        "/status": live["status"],
        "/snapshot": live["snapshot"],
        "/devices": live["devices"],
        "/matrix": live["matrix"],
        "/endpoints": live["endpoints"],
        "/diagnostics": live["diagnostics"],
        "/topology/tree": live["topology_tree"],
        "/topology/v3": live["topology_v3"],
    }
    out = _render_topology(api)
    assert "/topology/versions" in out["requests"], out["requests"]
    assert "Topology versions" in out["visible"], out["visible"][:1200]
