"""dev.36 panel minors — honest diagnostics copy, device history, Debug ids.

Failing-first tests for review items 164 and 166:

* learning status names a stalled observation record and its scope, instead
  of implying only four loads are learning;
* channel health does not contradict the Data quality audit;
* device history never claims the engine has run no cycles when the payload
  only carries an update timestamp on an unconfirmed shared circuit;
* Debug shows the latest group revision even when it has no stored
  interpretation yet, and keeps record/result/sub-event ids visible always.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from tests.unit.panel_harness import EVENT_DOM_SHIM, lit, node_path, run_esm

REPO_ROOT = Path(__file__).resolve().parents[2]
UI_DIR = REPO_ROOT / "addon" / "ui"
DEV30_DIR = REPO_ROOT / "tests" / "fixtures" / "v3_live_dev30_2026-12-27"
DEV15_DIR = REPO_ROOT / "tests" / "fixtures" / "v3_live_dev15_2026-12-25"

THEATER = "dev_auto_media_room_basement_theater_pot_lights"
VANITY = "dev_auto_master_ensuite_bathroom_master_ensuite_bathroom_vanity_lights"
DOCK = "dev_auto_basement_laundry_basement_dock_mop_drying"
STRIP = "dev_auto_master_ensuite_bathroom_master_ensuite_bathroom_strip_lights"
VENT = "dev_auto_upper_floor_ventilator_call"
HUMIDIFIER = "dev_auto_main_floor_humidifier_running"

RAW_RE = re.compile(
    r"refoss_|plug_[0-9a-f]|pd_from_ha_|dev_auto_|mdl-|mset-|topo-\d|map-\d|hae-"
)
BANNED = ("subjects", "subject", "promotion gate", "independent confirmed events per subject")


def _require_node() -> None:
    if not node_path():
        import pytest

        pytest.skip("node is not installed; the panel does not need it at runtime")


def _readiness() -> dict[str, Any]:
    return {
        "available": True,
        "required_events": 5,
        "awaiting_count": 4,
        "blocked_count": 0,
        "ready_count": 0,
        "subjects": [
            {"subject_id": THEATER, "subject_kind": "device", "independent_events": 5,
             "required_events": 5, "has_active_model": True, "ready": False},
            {"subject_id": VANITY, "subject_kind": "device", "independent_events": 4,
             "required_events": 5},
            {"subject_id": DOCK, "subject_kind": "device", "independent_events": 2,
             "required_events": 5},
            {"subject_id": STRIP, "subject_kind": "device", "independent_events": 1,
             "required_events": 5},
            {"subject_id": VENT, "subject_kind": "device", "independent_events": 1,
             "required_events": 5},
        ],
    }


def _persisted() -> dict[str, Any]:
    return {
        "available": True,
        "total": 510,
        "confirmed": 22,
        "trainable_confirmed": 22,
        "rejected": 488,
        "provisional": 0,
        "group_only": 0,
        "rejection_reasons": {"not_independent": 485},
        "dominant_rejection_reason": "not_independent",
        "dominant_rejection_count": 485,
        "newest_observation_at": "2026-12-28T05:39:12.411238+00:00",
    }


def _learning(**overrides: Any) -> dict[str, Any]:
    base = {
        "active": True,
        "active_model_count": 1,
        "samples_seen": 510,
        "persisted": _persisted(),
        "promotion_readiness": _readiness(),
        "summary": "Learning is running; 488 of 510 persisted observations were rejected.",
        "newest_observation_at": "2026-12-28T05:39:12.411238+00:00",
    }
    base.update(overrides)
    return base


def _diagnostics(quality: dict[str, Any] | None = None) -> dict[str, Any]:
    d: dict[str, Any] = {
        "generated_at": "2026-12-28T16:57:34.510263Z",
        "ok": True,
        "contract_version": "4.4.0",
        "last_successful_processing_at": "2026-12-28T16:57:24Z",
        "engine_health": {"status": "ok", "learning_active": True, "engine_version": "0.3.0-dev.35"},
        "home_assistant": {"connected": True, "state": "connected"},
        "database": {"available": True, "healthy": True, "schema_current": True},
        "channels": {},
        "aligner": {"channels": 0, "samples": 0},
        "errors": {},
        "configuration": {},
        "runtime": {},
        "models": {
            "available": True,
            "count": 1,
            "version_count": 1,
            "model_set_id": "mset-8bd7f0514944",
            "subjects": [THEATER],
            "devices": {
                THEATER: {
                    "version_id": f"mdl-{THEATER}-5",
                    "version": 5,
                    "status": "active",
                }
            },
            "promotion_readiness": None,
            "no_models_reason": None,
        },
    }
    if quality is not None:
        d["inference_quality"] = {"available": True, "report": quality}
    return d


def _quality_channels() -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for i in range(29):
        out[f"plug_{i:08x}"] = {"status": "good"}
    for i in range(11):
        out[f"plug_{0x1000 + i:08x}"] = {"status": "missing"}
    out["plug_stale0001"] = {"status": "stale"}
    return out


def _matrix() -> dict[str, Any]:
    def row(row_id: str, label: str) -> dict[str, Any]:
        return {"row_id": row_id, "kind": "device", "label": label, "children": []}

    return {
        "rows": [
            row(THEATER, "Basement Theater Pot Lights"),
            row(VANITY, "Master Ensuite Bathroom Vanity Lights"),
            row(DOCK, "Basement Dock Mop drying"),
            row(STRIP, "Master Ensuite Bathroom Strip Lights"),
            row(VENT, "Upper Floor Ventilator Call"),
        ],
        "columns": [],
    }


_FETCH = r"""
const __requests = [];
globalThis.__api = API;
globalThis.fetch = async (url, init) => {
  __requests.push([(init && init.method) || 'GET', String(url).replace(/^.*\/api\/v1/, '')]);
  const path = String(url).replace(/^.*\/api\/v1/, '').split('?')[0];
  if (path in __api && __api[path] !== null && __api[path] !== undefined) {
    return { ok: true, status: 200, text: async () => JSON.stringify(__api[path]) };
  }
  return { ok: false, status: 404, text: async () => '{"error":"not_found"}' };
};
document.querySelector = () => null;
document.querySelectorAll = () => [];
if (!document.getElementById) document.getElementById = () => null;
Node.prototype.scrollIntoView = function () {};
Node.prototype.focus = function () {};
Node.prototype.querySelectorAll = function () { return []; };
"""

_WALK = r"""
const walk = (n, out = []) => { out.push(n); for (const c of n.children || []) if (c instanceof Node) walk(c, out); return out; };
const has = (n, cls) => String((n && n.className) || '').split(/\s+/).includes(cls);
"""


# --------------------------------------------------------------------------- #
# 1. Diagnostics learning copy: stalled observation caveat + scope
# --------------------------------------------------------------------------- #


def test_diagnostics_learning_names_stalled_observation_and_scope() -> None:
    _require_node()
    program = (
        "import { state } from './core.js';\n"
        "import { renderDiagnostics } from './view-diagnostics.js';\n"
        + _FETCH.replace("API", lit({
            "/diagnostics": _diagnostics({"channels": _quality_channels(), "timestamp": "2026-12-28T16:57:32Z", "overall_score": 0.95}),
            "/status": {"status": "ok", "ha_connected": True, "learning": _learning()},
            "/health": {"status": "ok", "ha_connected": True, "inference_last_run_at": "2026-12-28T16:57:24.158252Z",
                        "details": {"learning_status": _learning()}},
            "/snapshot": {"observed_at": "2026-12-28T16:57:24Z", "reconciliation": {"main_w": 2107.773, "residual_w": 2107.773}},
            "/matrix": _matrix(),
        }))
        + "state.matrix.showRawIds = false;\n"
        + "const root = document.createElement('div'); document.body.append(root);\n"
        + "await renderDiagnostics(root, new AbortController().signal);\n"
        + _WALK
        + "const cards = walk(root).filter((n) => n.tagName === 'section' && n.textContent.includes('Engine'));\n"
        + "const engine = cards.find((c) => c.textContent.startsWith('Engine'));\n"
        + "console.log(JSON.stringify({ text: root.textContent, engine: engine ? engine.textContent : '' }));\n"
    )
    out = run_esm(program, shim=EVENT_DOM_SHIM)
    text = out["text"]
    # Existing counts/names are preserved.
    assert "1 model active: Basement Theater Pot Lights (v5)." in text, text[:2500]
    assert "4 loads are still learning" in text, text[:2500]
    assert "Master Ensuite Bathroom Vanity Lights 4/5" in text
    # New stalled caveat names the newest stored reading and the gap.
    assert "05:39 UTC" in text, text[:2500]
    assert "11 h" in text, text[:2500]
    assert "Only loads with confirmed readings are listed here." in text, text[:2500]
    # No raw ids or engine jargon in the Engine card.
    engine = out["engine"]
    assert not RAW_RE.search(engine), RAW_RE.search(engine).group(0)
    for word in BANNED:
        assert word not in engine, word


def test_fresh_learning_and_direct_call_keep_exact_sentence() -> None:
    _require_node()
    program = (
        "import { promotionReadinessSentence } from './view-diagnostics.js';\n"
        f"const learning = {lit(_learning())};\n"
        "const noOpts = promotionReadinessSentence(learning);\n"
        "const fresh = promotionReadinessSentence(learning, { inference_last_run_at: '2026-12-28T05:45:00Z' });\n"
        "console.log(JSON.stringify({ noOpts, fresh }));\n"
    )
    out = run_esm(program, shim=EVENT_DOM_SHIM)
    # Without an inference timestamp (direct callers, fixtures without
    # /health) the sentence stays exactly the existing plain copy.
    assert "05:39 UTC" not in out["noOpts"]
    assert "Only loads with confirmed readings" not in out["noOpts"]
    assert "1 model active: Media Room Basement Theater Pot Lights." in out["noOpts"], out["noOpts"]
    assert "4 loads are still learning — each needs 5 confirmed on/off changes " in out["noOpts"]
    assert "Master Ensuite Bathroom Master Ensuite Bathroom Vanity Lights 4/5, " in out["noOpts"], out["noOpts"]
    # A fresh inference run (within 6 h of the newest observation) adds no caveat.
    assert "05:39 UTC" not in out["fresh"]
    assert "Only loads with confirmed readings" not in out["fresh"]
    assert out["fresh"] == out["noOpts"]


# --------------------------------------------------------------------------- #
# 2. Channel health agrees with the Data quality audit
# --------------------------------------------------------------------------- #


def test_channel_health_names_audited_channels_when_buffer_empty() -> None:
    _require_node()
    program = (
        _WALK
        + "import { channelHealthCard } from './view-diagnostics.js';\n"
        + f"const node = channelHealthCard({{}}, {{channels: 0, samples: 0}}, {lit(_quality_channels())});\n"
        + "const details = walk(node).filter((n) => n.tagName === 'details');\n"
        + "console.log(JSON.stringify({ visible: node.textContent, open: details.map((d) => Boolean(d.open || (d.attrs && d.attrs.open !== undefined))) }));\n"
    )
    out = run_esm(program, shim=EVENT_DOM_SHIM)
    text = out["visible"]
    assert "The event aligner holds no reading channels right now." in text, text
    assert "41 channels are audited on the Data quality tab: 29 good, 11 missing, 1 stale." in text, text
    for bad in ("Event-aligner", "event-aligner", "tracked in the aligner", "structural"):
        assert bad not in text, (bad, text)
    assert not RAW_RE.search(text), text
    assert all(o is False for o in out["open"])


def test_channel_health_two_arg_call_is_unchanged() -> None:
    _require_node()
    program = (
        "import { channelHealthCard } from './view-diagnostics.js';\n"
        + "const node = channelHealthCard({}, {channels: 0, samples: 0});\n"
        + "console.log(JSON.stringify({ text: node.textContent }));\n"
    )
    out = run_esm(program, shim=EVENT_DOM_SHIM)
    assert out["text"].strip() == (
        "Channel healthNo reading channels have been buffered yet. "
        "Channel readings and their quality are on the Data quality tab."
    ), out["text"]


# --------------------------------------------------------------------------- #
# 3. Device history on an unconfirmed shared circuit
# --------------------------------------------------------------------------- #


_DEV_FETCH = r"""
const __requests = [];
globalThis.__api = API;
globalThis.fetch = async (url) => {
  const path = String(url).replace(/^.*\/api\/v1/, '');
  __requests.push(path);
  const key = path.split('?')[0];
  if (key in globalThis.__api && globalThis.__api[key] !== null) {
    return { ok: true, status: 200, text: async () => JSON.stringify(globalThis.__api[key]) };
  }
  return { ok: false, status: 404, text: async () => '{"error":"not_found"}' };
};
document.querySelector = () => null;
document.querySelectorAll = () => [];
if (!document.getElementById) document.getElementById = () => null;
Node.prototype.scrollIntoView = function () {};
Node.prototype.focus = function () {};
Node.prototype.querySelectorAll = function () { return []; };
"""

_DEV_WALK = _WALK + r"""
const isHidden = (n) => {
  for (let p = n; p instanceof Node; p = p._parent) {
    if (p.hidden === true || (p.attrs && p.attrs.hidden !== undefined)) return true;
  }
  return false;
};
const visibleText = (root) => {
  const parts = [];
  const rec = (n) => {
    if (!(n instanceof Node)) return;
    if (isHidden(n)) return;
    if (n._text) parts.push(String(n._text));
    for (const c of n.children || []) {
      if (c instanceof Node) rec(c); else parts.push(String(c));
    }
  };
  rec(root);
  return parts.join(' ').replace(/\s+/g, ' ').trim();
};
"""


def test_unconfirmed_shared_circuit_history_does_not_claim_engine_never_ran() -> None:
    _require_node()
    device = {
        "subject_kind": "device",
        "subject_id": HUMIDIFIER,
        "display_name": "Main Floor Humidifier Running",
        "status": "unknown",
        "identifiability": "insufficient_evidence",
        "point_w": None,
        "updated_at": "2026-12-28T16:57:20Z",
        "unavailable_reason": "shared_ct_mapping_unconfirmed",
    }
    matrix = {
        "rows": [{"kind": "device", "row_id": HUMIDIFIER, "label": "Main Floor Humidifier Running", "children": []}],
        "columns": [],
        "cells": [],
    }
    api = {
        "/devices": [device],
        "/matrix": matrix,
        "/endpoints": {"endpoints": []},
        "/snapshot": {},
        "/diagnostics": {"models": {"available": True, "devices": {}, "subjects": []}},
        "/status": {"learning": {"promotion_readiness": {"subjects": []}}},
        "/health": {},
        "/topology/tree": {"roots": []},
        f"/devices/{HUMIDIFIER}/records": [],
        f"/matrix/rows/{HUMIDIFIER}": [],
    }
    program = (
        _DEV_WALK
        + _DEV_FETCH.replace("API", lit(api))
        + "import { state } from './core.js';\n"
        + "import { renderDevice } from './view-devices.js';\n"
        + f"state.deviceId = {lit(HUMIDIFIER)};\n"
        + "state.matrix.showRawIds = false;\n"
        + "const root = document.createElement('div'); document.body.append(root);\n"
        + "await renderDevice(root, new AbortController().signal);\n"
        + "console.log(JSON.stringify({ visible: visibleText(root), requests: __requests.slice() }));\n"
    )
    out = run_esm(program, shim=_DEV_SHIM)
    text = out["visible"]
    assert "No estimate history stored yet" in text, text[:1800]
    assert "no estimate cycles have been recorded for this load yet" not in text, text[:1800]
    assert "no estimate history is stored for this load yet" in text, text[:1800]
    assert "shared circuit mapping" in text, text[:1800]
    # No extra fetches (e.g. /export/{id}) were added.
    assert [p for p in out["requests"] if p not in set(api)] == [], out["requests"]


def test_measured_plug_and_plain_soffit_history_copy_preserved() -> None:
    _require_node()
    program = (
        _WALK
        + "import { deviceHistoryCard } from './view-devices.js';\n"
        + "const plug = deviceHistoryCard({ latest_result: { status: 'measured', source: 'direct_measured' } });\n"
        + "const other = deviceHistoryCard({ estimate: { status: 'unknown', unavailable_reason: 'shared_ct_mapping_unconfirmed' }, updated_at: '2026-12-28T00:00:00Z' });\n"
        + "console.log(JSON.stringify({ plug: plug.textContent, other: other.textContent }));\n"
    )
    out = run_esm(program, shim=EVENT_DOM_SHIM)
    assert "Measured directly — this load is read from a plug, so the engine keeps no estimate history for it." in out["plug"]
    assert "No estimate history stored yet" in out["other"]
    assert "no estimate cycles have been recorded for this load yet" not in out["other"]


_DEV_SHIM = EVENT_DOM_SHIM + r"""
if (!('hidden' in Node.prototype)) {
  Object.defineProperty(Node.prototype, 'hidden', {
    get() { return this._hidden === true; },
    set(v) { this._hidden = Boolean(v); },
    configurable: true,
  });
}
"""


# --------------------------------------------------------------------------- #
# 4. Debug revision drift + always-visible audit ids
# --------------------------------------------------------------------------- #


def _event_detail(group_id: str = "grp-drift") -> dict[str, Any]:
    def rec(rev: int, status: str, egr: int) -> dict[str, Any]:
        return {
            "record_id": f"rec-{rev}",
            "event_group_id": group_id,
            "interpretation_revision": rev,
            "previous_record_id": f"rec-{rev - 1}" if rev > 1 else None,
            "reason": "initial",
            "created_at": f"2026-12-28T16:0{rev}:00Z",
            "result": {
                "result_id": f"res-{rev}",
                "event_group_id": group_id,
                "event_group_revision": egr,
                "status": status,
                "computed_at": f"2026-12-28T16:0{rev}:01Z",
                "versions": {"topology_version_id": "topo-1", "mapping_version_id": "map-1",
                             "model_set_id": "mset-1"},
                "device_estimates": [], "group_estimates": [], "unknown_estimates": [],
                "residual_w_by_reader": {},
            },
        }

    return {
        "group_id": group_id,
        "group_revision": 5,
        "status": "unresolved",
        "versions": {"topology_version_id": "topo-1", "mapping_version_id": "map-1",
                     "model_set_id": "mset-1"},
        "latest_group": {
            "group_id": group_id, "revision": 5, "status": "unresolved",
            "opened_at": "2026-12-28T16:00:00Z", "closed_at": None,
            "grouping_reasons": ["temporal_overlap"],
            "sub_events": [
                {"sub_event_id": "sub-ha-hae-cf9596d0c46c8bf5", "kind": "ha_state",
                 "ref": {"kind": "ha_event", "id": "hae-cf9596d0c46c8bf5"},
                 "observed_at": "2026-12-28T16:00:00Z", "timestamp_uncertainty_s": 0.1},
            ],
            "reader_deltas": [],
        },
        "revisions": [
            {"group_id": group_id, "revision": i, "status": st,
             "opened_at": "2026-12-28T16:00:00Z", "closed_at": "2026-12-28T16:00:05Z",
             "sub_events": [], "reader_deltas": [], "grouping_reasons": []}
            for i, st in ((1, "detected"), (2, "detected"), (3, "provisional"),
                          (4, "provisional"), (5, "unresolved"))
        ],
        "records": [
            rec(1, "detected", 1),
            rec(2, "provisional", 3),
            rec(3, "provisional", 4),
            rec(4, "provisional", 5),
        ],
        "event_evidence": [], "ha_events": [], "members": [],
    }


def _render_debug(detail: dict[str, Any], *, show_raw: bool = False) -> dict[str, Any]:
    _require_node()
    group_id = detail["group_id"]
    api = {
        "/events": [{"group_id": group_id, "revision": detail["group_revision"],
                     "status": detail["status"], "opened_at": "2026-12-28T16:00:00Z",
                     "closed_at": None, "sub_events": [], "reader_deltas": []}],
        f"/events/{group_id}": detail,
        "/runtime-metrics": {},
        "/health": {"status": "ok", "engine_version": "0.3.0-dev.35"},
        "/samples": {"samples": [], "count": 0},
        "/matrix": {"rows": [], "columns": [], "cells": []},
        "/endpoints": {"endpoints": []},
        "/snapshot": {},
    }
    program = (
        _DEV_WALK
        + _DEV_FETCH.replace("API", lit(api))
        + "import { state } from './core.js';\n"
        + "import { renderDebug } from './view-debug.js';\n"
        + f"state.matrix.showRawIds = {'true' if show_raw else 'false'};\n"
        + "state.matrix.debug = false;\n"
        + "const root = document.createElement('div'); document.body.append(root);\n"
        + "await renderDebug(root, new AbortController().signal);\n"
        + "const attrs = walk(root).flatMap((n) => Object.entries(n.attrs || {}).filter(([k]) => k === 'title' || k === 'aria-label' || k.startsWith('data-')).map(([k, v]) => [k, String(v)]));\n"
        + "console.log(JSON.stringify({ visible: visibleText(root), all: root.textContent, attrs }));\n"
    )
    return run_esm(program, shim=_DEV_SHIM)


def test_debug_shows_uninterpreted_live_revision_and_drift_foot() -> None:
    _require_node()
    detail = _event_detail()
    # Newest interpretation is rev 4 (provisional), computed for group
    # revision 4, but live group revision is 5 (dev.49: the computed-for
    # event_group_revision is what is compared with the live revision).
    for rec in detail["records"]:
        if rec["interpretation_revision"] == 4:
            rec["result"]["event_group_revision"] = 4
    detail["records"] = list(reversed(detail["records"]))
    out = _render_debug(detail)
    text = out["visible"]
    assert (
        "No interpretation stored for group revision 5 yet "
        "(latest stored record: revision 4, computed for group revision 4, Provisional)."
    ) in text, text[:2500]
    assert "a stored record can lag the live group revision" in text, text[:3500]
    assert "Revisions are immutable; the latest stored revision is the live group state." not in text
    # Audit ids stay visible with Raw IDs off.
    for raw in ("rec-1", "rec-4", "res-4", "sub-ha-hae-cf9596d0c46c8bf5"):
        assert raw in text, (raw, text[:2500])
    for k, v in out["attrs"]:
        assert not RAW_RE.search(v), (k, v)
    # Group/topo/map/mset remain plain tucked behind Raw IDs.
    assert not re.search(r"topo-|map-|mset-", text), text[:1500]


def test_debug_matching_revision_keeps_plain_foot() -> None:
    _require_node()
    detail = _event_detail()
    detail["group_revision"] = 4
    detail["status"] = "provisional"
    detail["latest_group"]["revision"] = 4
    detail["latest_group"]["status"] = "provisional"
    # The newest stored record (rev 4) was computed for group revision 4.
    detail["records"][-1]["result"]["event_group_revision"] = 4
    out = _render_debug(detail)
    text = out["visible"]
    assert "No interpretation stored" not in text
    assert "Revisions are immutable; the latest stored record is for the live group revision." in text


def test_debug_record_revision_ahead_of_group_is_called_out() -> None:
    _require_node()
    detail = _event_detail()
    detail["group_revision"] = 1
    detail["status"] = "detected"
    detail["latest_group"]["revision"] = 1
    detail["latest_group"]["status"] = "detected"
    detail["records"] = [_event_detail()["records"][-1]]  # rev 4, egr 5
    out = _render_debug(detail)
    text = out["visible"]
    # dev.43: a stored revision ahead of the live group is normal timing (the
    # group projection lags stored interpretation), not an anomaly; the copy is
    # neutral and no longer says "ahead".
    assert "The newest stored record was computed for group revision 5 (Provisional) — the current live group revision is 1." in text, text[:2500]
    assert "ahead of the live group revision" not in text, text[:2500]
    assert "a stored record can lag the live group revision" in text
