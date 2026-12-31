"""dev.31 panel fix G2 — Devices list + device detail.

Covers: model gate on /models/{id}, Plug measured empty history, phone
device-detail tables, look-alike names / power sort / learned-model hint,
raw-id device URL, plain footnote, no duplicate learned sentence and raw ids
out of title/aria-label with Raw IDs off.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from tests.unit.panel_harness import DOM_SHIM, EVENT_DOM_SHIM, lit, node_path, run_esm

REPO_ROOT = Path(__file__).resolve().parents[2]
UI_DIR = REPO_ROOT / "addon" / "ui"
DEV15_DIR = REPO_ROOT / "tests" / "fixtures" / "v3_live_dev15_2026-12-25"

THEATER_ID = "dev_auto_media_room_basement_theater_pot_lights"
THEATER_NAME = "Basement Theater Pot Lights"
THEATER_READER = "refoss_main_panel_lights_ct1"
THEATER_VERSION_ID = f"mdl-{THEATER_ID}-5"
THEATER_MSET = "mset-8bd7f0514944"
PLUG_ID = "pd_from_ha_2b1a8126a74b6d8e4baab1d4ac93c8bf"
PLUG_PLUG_ID = "plug_2b1a8126a74b6d8e4baab1d4ac93c8bf"
CYBERTRUCK_ID = "pd_from_ha_f07a791e825eedb0591ab568b3879c51"
BEAST_ID = "pd_from_ha_95991fc7989093c54989dd47fa48f549"
SOFFIT_EAST_ID = "dev_auto_exterior_soffit_east"
FOOTNOTE = "Status and bounds come from the engine’s latest reading for this load."


def _require_node() -> None:
    if not node_path():
        pytest.skip("node is not installed; the panel does not need it at runtime")


_WALK = r"""
const walk = (n, out = []) => { if (!n) return out; out.push(n); for (const c of n.children || []) if (c instanceof Node) walk(c, out); return out; };
const hasClass = (n, cls) => String((n && n.className) || '').split(/\s+/).includes(cls);
const hiddenOf = (n) => Boolean(n && (n.hidden === true || (n.attrs && n.attrs.hidden !== undefined)));
const visibleText = (root) => {
  const parts = [];
  const rec = (n) => {
    if (!n || hiddenOf(n)) return;
    if (n instanceof Node) {
      if (n.children && n.children.length) { for (const c of n.children) rec(c); }
      else if (n._text) parts.push(String(n._text));
    } else { parts.push(String(n)); }
  };
  rec(root);
  return parts.join(' ');
};
"""

_EXTRA_SHIM = r"""
if (!('hidden' in Node.prototype)) {
  Object.defineProperty(Node.prototype, 'hidden', {
    get() { return this._hidden === true; },
    set(v) { this._hidden = Boolean(v); },
    configurable: true,
  });
}
if (typeof Node.prototype.focus !== 'function') {
  Node.prototype.focus = function focus() { this._focused = true; };
}
"""

_SHIM = EVENT_DOM_SHIM + _EXTRA_SHIM

_ATTRS = r"""
const attrList = (root) => walk(root)
  .filter((n) => n.attrs && (n.attrs.title !== undefined || n.attrs['aria-label'] !== undefined))
  .map((n) => ({
    cls: String(n.className || ''),
    raw: hasClass(n, 'raw-id'),
    title: n.attrs.title === undefined ? null : String(n.attrs.title),
    aria: n.attrs['aria-label'] === undefined ? null : String(n.attrs['aria-label']),
  }));
"""


def _spec() -> dict:
    return {
        "kind": "fixed",
        "levels": {"active": {"median_w": 91.746, "mad_w": 0.26, "n": 5}},
        "transition_delta": {
            "off": {"median_w": -91.667, "mad_w": 0.08, "n": 4},
            "on": {"median_w": 91.746, "mad_w": 0.26, "n": 5},
            "delta": {"median_w": 9.8995, "mad_w": 0.0, "n": 1},
        },
    }


def _theater_models() -> dict:
    active = {
        "version_id": THEATER_VERSION_ID,
        "subject_kind": "device",
        "subject_id": THEATER_ID,
        "number": 5,
        "model_class": "FIXED",
        "basis": "DELTA",
        "spec": _spec(),
        "created_at": "2026-12-27T17:51:16.643630Z",
    }
    versions = [
        {
            "version_id": f"mdl-{THEATER_ID}-{number}",
            "subject_kind": "device",
            "subject_id": THEATER_ID,
            "number": number,
            "model_class": "FIXED",
            "basis": "DELTA",
            "spec": _spec(),
            "created_at": f"2026-12-27T0{number}:00:00.000000Z",
        }
        for number in range(1, 6)
    ]
    return {
        "subject_id": THEATER_ID,
        "model_set_id": THEATER_MSET,
        "active": active,
        "versions": versions,
        "events": [],
    }


def _theater_diagnostics() -> dict:
    return {
        "models": {
            "available": True,
            "count": 1,
            "version_count": 1,
            "model_set_id": THEATER_MSET,
            "subjects": [THEATER_ID],
            "devices": {
                THEATER_ID: {
                    "version_id": THEATER_VERSION_ID,
                    "version": 5,
                    "model_type": "fixed",
                    "model_class": "fixed",
                    "basis": "DELTA",
                    "status": "active",
                    "sample_count": 5,
                    "created_at": "2026-12-27T17:51:16.643630+00:00",
                }
            },
        }
    }


def _empty_signals() -> tuple[dict, dict]:
    return (
        {"models": {"available": True, "count": 0, "subjects": [], "devices": {}}},
        {"learning": {"promotion_readiness": {"available": True, "subjects": []}}},
    )


def _theater_matrix() -> dict:
    return {
        "rows": [{"kind": "device", "row_id": THEATER_ID, "label": THEATER_NAME, "children": []}],
        "columns": [{"kind": "reader", "reader_id": THEATER_READER, "label": "Refoss main panel lights CT1"}],
        "cells": [{
            "row_kind": "device",
            "row_id": THEATER_ID,
            "reader_id": THEATER_READER,
            "mapping": {"observability": "direct", "relation_type": "direct_endpoint", "mapping_status": "confirmed"},
            "power": {
                "measurement_status": "unknown",
                "estimated_power_w": None,
                "bounds": {"lower_w": 0.0, "upper_w": None, "basis": "non_negativity"},
            },
            "identifiability": "identifiable",
            "group_id": None,
        }],
    }


def _plug_matrix() -> dict:
    return {
        "rows": [
            {"kind": "device", "row_id": PLUG_ID, "label": "Plug", "children": []},
            {"kind": "device", "row_id": PLUG_PLUG_ID, "label": f"{PLUG_PLUG_ID} residual", "children": []},
        ],
        "columns": [{"kind": "reader", "reader_id": PLUG_PLUG_ID, "label": "Plug"}],
        "cells": [{
            "row_kind": "device",
            "row_id": PLUG_ID,
            "reader_id": PLUG_PLUG_ID,
            "mapping": {"observability": "direct", "relation_type": "direct_endpoint", "mapping_status": "confirmed"},
            "power": {
                "measurement_status": "measured",
                "estimated_power_w": 0.0,
                "bounds": {"lower_w": 0.0, "upper_w": 0.0, "basis": "posterior"},
            },
            "identifiability": "identifiable",
            "group_id": None,
        }],
    }


def _plug_device() -> dict:
    return {
        "subject_kind": "device",
        "subject_id": PLUG_ID,
        "display_name": "Plug",
        "point_w": 0.0,
        "bounds": {"lower_w": 0.0, "upper_w": 0.0, "basis": "posterior"},
        "status": "measured",
        "identifiability": "identifiable",
        "method": "direct_reading",
        "source_reader_ids": [PLUG_PLUG_ID],
        "updated_at": "2026-12-27T23:05:58.606994Z",
    }


def _render_device(device_id: str, api: dict, *, show_raw: bool = False, extra_js: str = "") -> dict:
    _require_node()
    program = (
        "const __requests = [];\n"
        + "globalThis.__api = API;\n"
        + "const notFound = { error: 'not_found', detail: 'Not Found', retryable: false };\n"
        + "globalThis.fetch = async (url) => {\n"
        + "  const path = String(url).replace(/^.*\\/api\\/v1/, '');\n"
        + "  __requests.push(path);\n"
        + "  const key = path.split('?')[0];\n"
        + "  if (key in globalThis.__api) {\n"
        + "    const v = globalThis.__api[key];\n"
        + "    if (v === null) return { ok: false, status: 404, text: async () => JSON.stringify(notFound) };\n"
        + "    if (v && v.__status) return { ok: false, status: v.__status, text: async () => JSON.stringify({ error: 'boom' }) };\n"
        + "    if (v && v.__reject) return { ok: false, status: 503, text: async () => JSON.stringify({ error: 'down' }) };\n"
        + "    return { ok: true, status: 200, text: async () => JSON.stringify(v) };\n"
        + "  }\n"
        + "  return { ok: false, status: 404, text: async () => JSON.stringify(notFound) };\n"
        + "};\n"
        + "import { state } from './core.js';\n"
        + "import { renderDevice } from './view-devices.js';\n"
        + _WALK
        + _ATTRS
        + f"state.deviceId = {lit(device_id)};\n"
        + f"state.matrix.showRawIds = {lit(show_raw)};\n"
        + "const root = document.createElement('div');\n"
        + "document.body.append(root);\n"
        + "await renderDevice(root, new AbortController().signal);\n"
        + "const tables = walk(root).filter((n) => n.tagName === 'table');\n"
        + "const tds = walk(root).filter((n) => n.tagName === 'td');\n"
        + "console.log(JSON.stringify({\n"
        + "  text: root.textContent,\n"
        + "  visible: visibleText(root),\n"
        + "  h1: (walk(root).find((n) => n.tagName === 'h1') || {}).textContent || '',\n"
        + "  requests: __requests.slice(),\n"
        + "  attrs: attrList(root),\n"
        + "  rawSpans: walk(root).filter((n) => hasClass(n, 'raw-id')).map((n) => ({ text: n.textContent, hidden: hiddenOf(n), title: (n.attrs && n.attrs.title) || '' })),\n"
        + "  tables: tables.map((t) => ({ cls: String(t.className || ''), labels: walk(t).filter((n) => n.tagName === 'th').map((n) => n.textContent),\n"
        + "    cells: walk(t).filter((n) => n.tagName === 'td').map((n) => ({ label: (n.attrs && n.attrs['data-label']) || '', text: n.textContent })) })),\n"
        + "  links: walk(root).filter((n) => n.tagName === 'a').map((n) => ({ href: (n.attrs && n.attrs.href) || n.href || '', text: n.textContent })),\n"
        + "}));\n"
        + extra_js
    ).replace("API", lit(api))
    return run_esm(program, shim=_SHIM)


def _render_devices(api: dict) -> dict:
    _require_node()
    program = (
        "const __requests = [];\n"
        + "globalThis.__api = API;\n"
        + "const notFound = { error: 'not_found', detail: 'Not Found', retryable: false };\n"
        + "globalThis.fetch = async (url) => {\n"
        + "  const path = String(url).replace(/^.*\\/api\\/v1/, '');\n"
        + "  __requests.push(path);\n"
        + "  const key = path.split('?')[0];\n"
        + "  if (key in globalThis.__api) {\n"
        + "    const v = globalThis.__api[key];\n"
        + "    if (v === null) return { ok: false, status: 404, text: async () => JSON.stringify(notFound) };\n"
        + "    if (v && v.__status) return { ok: false, status: v.__status, text: async () => JSON.stringify({ error: 'boom' }) };\n"
        + "    return { ok: true, status: 200, text: async () => JSON.stringify(v) };\n"
        + "  }\n"
        + "  return { ok: false, status: 404, text: async () => JSON.stringify(notFound) };\n"
        + "};\n"
        + "import { state } from './core.js';\n"
        + "import { renderDevices } from './view-devices.js';\n"
        + _WALK
        + _ATTRS
        + "state.matrix.showRawIds = false; state.devicesFilter = ''; state.devicesSort = 'power';\n"
        + "const root = document.createElement('div');\n"
        + "document.body.append(root);\n"
        + "await renderDevices(root, new AbortController().signal);\n"
        + "const cards = walk(root).filter((n) => hasClass(n, 'device-card'));\n"
        + "console.log(JSON.stringify({\n"
        + "  visible: visibleText(root),\n"
        + "  text: root.textContent,\n"
        + "  requests: __requests.slice(),\n"
        + "  attrs: attrList(root),\n"
        + "  cards: cards.map((c) => ({ text: c.textContent, cls: String(c.className || ''), href: (c.attrs && c.attrs.href) || c.href || '' })),\n"
        + "}));\n"
    ).replace("API", lit(api))
    return run_esm(program, shim=_SHIM)


def _devices_api(matrix: dict, endpoints: dict | None = None, diagnostics=None, status=None, **extra) -> dict:
    diag, stat = _empty_signals()
    api = {
        "/devices": [],
        "/matrix": matrix,
        "/endpoints": endpoints if endpoints is not None else {"endpoints": []},
        "/health": {"status": "ok", "ha_connected": True},
        "/status": stat if status is None else status,
        "/snapshot": {},
        "/diagnostics": diag if diagnostics is None else diagnostics,
    }
    api.update(extra)
    return api


# --------------------------------------------------------------------------- #
# Fix 1 — /models/{id} gated on diagnostics / status signals
# --------------------------------------------------------------------------- #


def test_fetch_device_gates_models_on_diagnostics_and_status() -> None:
    _require_node()
    program = r"""
const calls = [];
const send = (status, body) => ({ ok: status >= 200 && status < 300, status, text: async () => JSON.stringify(body) });
const notFound = { error: 'not_found', detail: 'Not Found', retryable: false };
globalThis.fetch = async (url) => {
  const path = String(url).replace(/^.*\/api\/v1/, '');
  calls.push(path);
  if (path === '/devices') return send(200, [
    { subject_id: 'pd_listed', display_name: 'Listed', status: 'measured', point_w: 1.0 },
    { subject_id: 'pd_other', display_name: 'Other', status: 'unknown', point_w: null },
  ]);
  if (path === '/models/pd_listed') return send(200, { subject_id: 'pd_listed', active: { number: 3 }, versions: [] });
  if (path === '/models/pd_status') return send(200, { subject_id: 'pd_status', active: { number: 1 }, versions: [] });
  if (path === '/models/pd_false') return send(200, { subject_id: 'pd_false', active: { number: 1 }, versions: [] });
  if (path === '/models/pd_404') return send(404, notFound);
  if (path === '/models/pd_500') return send(500, { error: 'boom' });
  if (path === '/models/pd_x') return send(404, notFound);
  return send(404, notFound);
};
import { fetchDevice } from './core.js';
const signal = new AbortController().signal;
const run = async (id, signals) => {
  calls.length = 0;
  const r = await fetchDevice(id, signal, signals);
  return { id, calls: calls.slice(), models: r.models, modelsError: r.modelsError, deviceFound: Boolean(r.device) };
};
const diagDevices = { models: { available: true, devices: { pd_listed: { version: 3 }, pd_404: {}, pd_500: {} }, subjects: ['pd_listed', 'pd_404', 'pd_500'] } };
const diagSubjects = { models: { available: true, subjects: ['pd_listed'] } };
const status = { learning: { promotion_readiness: { subjects: [
  { subject_id: 'pd_status', has_active_model: true },
  { subject_id: 'pd_false', has_active_model: false },
] } } };
const out = {};
out.listed = await run('pd_listed', { diagnostics: diagDevices, status: null });
out.unlisted = await run('pd_other', { diagnostics: diagDevices, status: null });
out.subjectsListed = await run('pd_listed', { diagnostics: diagSubjects, status: null });
out.subjectsUnlisted = await run('pd_other', { diagnostics: diagSubjects, status: null });
out.statusListed = await run('pd_status', { diagnostics: null, status });
out.statusFalse = await run('pd_false', { diagnostics: null, status });
out.bothListedInStatus = await run('pd_status', { diagnostics: diagSubjects, status });
out.bothNotListed = await run('pd_false', { diagnostics: diagSubjects, status });
out.unavailableFlag = await run('pd_x', { diagnostics: { models: { available: false } }, status: {} });
out.bothFailed = await run('pd_x', { diagnostics: null, status: null });
out.diagFailedStatusLoaded = await run('pd_other', { diagnostics: null, status });
out.statusFailedDiagLoaded = await run('pd_other', { diagnostics: diagDevices, status: null });
out.listed404 = await run('pd_404', { diagnostics: diagDevices, status: null });
out.listed500 = await run('pd_500', { diagnostics: diagDevices, status: null });
out.noSignals = await run('pd_x', undefined);
out.flip1 = await run('pd_other', { diagnostics: { models: { devices: { pd_other: {} } } }, status: null });
out.flip2 = await run('pd_other', { diagnostics: { models: { devices: {} } }, status: null });
console.log(JSON.stringify(out));
"""
    out = run_esm(program, shim=DOM_SHIM)
    assert out["listed"]["calls"] == ["/devices", "/models/pd_listed"], out["listed"]
    assert out["listed"]["models"]["active"]["number"] == 3
    assert out["unlisted"]["calls"] == ["/devices"], out["unlisted"]
    assert out["unlisted"]["models"] is None
    assert out["unlisted"]["modelsError"] == {"status": 404, "source": "not-listed"}
    assert out["subjectsListed"]["calls"] == ["/devices", "/models/pd_listed"]
    assert out["subjectsUnlisted"]["calls"] == ["/devices"]
    assert out["subjectsUnlisted"]["modelsError"] == {"status": 404, "source": "not-listed"}
    assert out["statusListed"]["calls"] == ["/devices", "/models/pd_status"]
    assert out["statusListed"]["models"]["active"]["number"] == 1
    assert out["statusFalse"]["calls"] == ["/devices"]
    assert out["statusFalse"]["modelsError"] == {"status": 404, "source": "not-listed"}
    assert out["bothListedInStatus"]["calls"] == ["/devices", "/models/pd_status"]
    assert out["bothNotListed"]["calls"] == ["/devices"]
    assert out["bothNotListed"]["modelsError"] == {"status": 404, "source": "not-listed"}
    # No loaded signal → fall back to asking /models/{id} (404 is honest absent).
    for key in ("unavailableFlag", "bothFailed", "noSignals"):
        assert out[key]["calls"] == ["/devices", "/models/pd_x"], (key, out[key])
        assert out[key]["modelsError"] == {"status": 404, "code": "not_found"}, (key, out[key])
    # One loaded signal without the id is authoritative.
    assert out["diagFailedStatusLoaded"]["calls"] == ["/devices"]
    assert out["diagFailedStatusLoaded"]["modelsError"] == {"status": 404, "source": "not-listed"}
    assert out["statusFailedDiagLoaded"]["calls"] == ["/devices"]
    # Listed but the route itself fails: real errors are reported, not "not-listed".
    assert out["listed404"]["calls"] == ["/devices", "/models/pd_404"]
    assert out["listed404"]["modelsError"] == {"status": 404, "code": "not_found"}
    assert out["listed500"]["calls"] == ["/devices", "/models/pd_500"]
    assert out["listed500"]["modelsError"] == {"status": 500, "code": "boom"}
    # No memo: a second call with changed signals reflects the new listing.
    assert out["flip1"]["calls"] == ["/devices", "/models/pd_other"]
    assert out["flip2"]["calls"] == ["/devices"]
    assert out["flip2"]["modelsError"] == {"status": 404, "source": "not-listed"}


def test_device_detail_skips_models_for_unlisted_and_refreshes_signals() -> None:
    diag = _theater_diagnostics()
    status = {"learning": {"promotion_readiness": {"subjects": [
        {"subject_id": THEATER_ID, "has_active_model": True},
    ]}}}
    matrix = _plug_matrix()
    matrix["rows"].append({"kind": "device", "row_id": SOFFIT_EAST_ID, "label": "Soffit East", "children": []})
    api = {
        "/devices": [_plug_device()],
        "/matrix": matrix,
        "/endpoints": {"endpoints": []},
        "/diagnostics": diag,
        "/status": status,
        f"/devices/{PLUG_ID}/records": [],
        f"/matrix/rows/{PLUG_ID}": [matrix["cells"][0]],
        f"/matrix/rows/{SOFFIT_EAST_ID}": [],
        f"/devices/{SOFFIT_EAST_ID}/records": [],
        "/models/" + PLUG_ID: None,
        "/models/" + SOFFIT_EAST_ID: None,
    }
    plug = _render_device(PLUG_ID, api)
    assert not any(p.startswith("/models/") for p in plug["requests"]), plug["requests"]
    assert "No model version published yet" in plug["visible"], plug["visible"][:1500]
    assert "request failed" not in plug["visible"].lower()
    assert "could not be loaded" not in plug["visible"].lower()
    east = _render_device(SOFFIT_EAST_ID, api)
    assert not any(p.startswith("/models/") for p in east["requests"]), east["requests"]
    assert "No learned model published yet" in east["visible"], east["visible"][:1500]
    assert "request failed" not in east["visible"].lower()
    assert "could not be loaded" not in east["visible"].lower()
    assert "No estimate yet for this device" in east["visible"]

    # Theater is listed: /models is asked and the Learned model card renders.
    tmatrix = _theater_matrix()
    tapi = {
        "/devices": [],
        "/matrix": tmatrix,
        "/endpoints": {"endpoints": []},
        "/diagnostics": diag,
        "/status": status,
        f"/devices/{THEATER_ID}/records": [],
        f"/matrix/rows/{THEATER_ID}": tmatrix["cells"],
        f"/models/{THEATER_ID}": _theater_models(),
    }
    theater = _render_device(THEATER_ID, tapi)
    assert theater["requests"].count(f"/models/{THEATER_ID}") == 1, theater["requests"]
    assert "Learned model" in theater["visible"]
    assert "Version v5" in theater["visible"]
    assert "About 91.7 W" in theater["visible"]
    assert "5 learned readings" in theater["visible"]

    # Refresh is never stale: a second render with diagnostics no longer
    # listing the theater skips /models and drops the model card.
    tapi["/diagnostics"] = {"models": {"available": True, "devices": {}, "subjects": []}}
    tapi["/status"] = {"learning": {"promotion_readiness": {"subjects": [
        {"subject_id": THEATER_ID, "has_active_model": False},
    ]}}}
    theater2 = _render_device(THEATER_ID, tapi)
    assert not any(p.startswith("/models/") for p in theater2["requests"]), theater2["requests"]
    assert "No learned model published yet" in theater2["visible"]
    assert "Version v5" not in theater2["visible"]
    assert theater2["requests"].count("/diagnostics") >= 1
    assert theater2["requests"].count("/status") >= 1


def test_device_detail_both_signals_down_falls_back_to_models_and_ha_down_loads() -> None:
    matrix = _plug_matrix()
    matrix["rows"] = [r for r in matrix["rows"] if r["row_id"] != PLUG_PLUG_ID]
    base = {
        "/devices": [_plug_device()],
        "/matrix": matrix,
        "/endpoints": {"endpoints": []},
        f"/devices/{PLUG_ID}/records": [],
        f"/matrix/rows/{PLUG_ID}": [matrix["cells"][0]],
        "/models/" + PLUG_ID: None,
    }
    # Both signals unavailable (old engine / failed): fallback asks /models, 404
    # is the honest absent model, never an error banner.
    down = dict(base, **{"/diagnostics": {"__status": 404}, "/status": {"__status": 503}})
    out = _render_device(PLUG_ID, down)
    assert f"/models/{PLUG_ID}" in out["requests"], out["requests"]
    assert "No model version published yet" in out["visible"]
    assert "request failed" not in out["visible"].lower()
    assert "could not be loaded" not in out["visible"].lower()

    # HA-down: diagnostics/status still answer but say ha_connected false;
    # the listed/unlisted gate still holds: unlisted plug makes zero /models.
    ha_down = dict(base)
    ha_down["/health"] = {"status": "degraded", "ha_connected": False}
    ha_down["/status"] = {"ha_connected": False, "learning": {"promotion_readiness": {"subjects": []}}}
    ha_down["/diagnostics"] = _theater_diagnostics()
    out_down = _render_device(PLUG_ID, ha_down)
    assert not any(p.startswith("/models/") for p in out_down["requests"]), out_down["requests"]
    assert "Plug" in out_down["visible"]
    assert "Measured" in out_down["visible"]


# --------------------------------------------------------------------------- #
# Fix 2 — measured Plug history copy
# --------------------------------------------------------------------------- #


def test_plug_measured_empty_history_plain_line_and_non_measured_keeps_empty_state() -> None:
    _require_node()
    devices = json.loads((DEV15_DIR / "devices.json").read_text(encoding="utf-8"))
    matrix = json.loads((DEV15_DIR / "matrix.json").read_text(encoding="utf-8"))
    endpoints = json.loads((DEV15_DIR / "endpoints.json").read_text(encoding="utf-8"))
    diagnostics = json.loads((DEV15_DIR / "diagnostics.json").read_text(encoding="utf-8"))
    api = {
        "/devices": devices,
        "/matrix": matrix,
        "/endpoints": endpoints,
        "/diagnostics": diagnostics,
        f"/devices/{PLUG_ID}/records": [],
        "/matrix/rows/" + PLUG_ID: [c for c in matrix["cells"] if c.get("row_id") == PLUG_ID],
        "/models/" + PLUG_ID: None,
    }
    plug = _render_device(PLUG_ID, api)
    text = plug["visible"]
    assert "Measured directly" in text, text
    assert "plug" in text.lower() and "keeps no estimate history for it" in text, text
    assert "No estimate history stored yet" not in text, text
    assert "Inference results appear here once the engine has run a few cycles" not in text
    assert "Last update" in text  # freshness line unchanged

    # Non-measured load with no stored history keeps the existing empty state.
    ematrix = _theater_matrix()
    ematrix["rows"] = [{"kind": "device", "row_id": SOFFIT_EAST_ID, "label": "Soffit East", "children": []}]
    ematrix["cells"] = []
    eapi = {
        "/devices": [{"subject_kind": "device", "subject_id": SOFFIT_EAST_ID,
                      "display_name": "Soffit East", "point_w": None, "status": "unknown",
                      "identifiability": "insufficient_evidence",
                      "bounds": {"lower_w": 0.0, "upper_w": None, "basis": "non_negativity"},
                      "updated_at": "2026-12-27T23:05:58Z"}],
        "/matrix": ematrix,
        "/endpoints": {"endpoints": []},
        "/diagnostics": {"models": {"available": False, "reason": "no model registry wired"}},
        "/status": {},
        f"/devices/{SOFFIT_EAST_ID}/records": [],
        f"/matrix/rows/{SOFFIT_EAST_ID}": [],
        "/models/" + SOFFIT_EAST_ID: None,
    }
    east = _render_device(SOFFIT_EAST_ID, eapi)
    assert "No estimate history stored yet" in east["visible"], east["visible"][:1500]


# --------------------------------------------------------------------------- #
# Fix 3 — phone device-detail tables (markup + CSS block)
# --------------------------------------------------------------------------- #


def test_device_detail_tables_label_cells_and_stack_at_480() -> None:
    diag = _theater_diagnostics()
    status = {"learning": {"promotion_readiness": {"subjects": []}}}
    api = {
        "/devices": [],
        "/matrix": _theater_matrix(),
        "/endpoints": {"endpoints": []},
        "/diagnostics": diag,
        "/status": status,
        f"/devices/{THEATER_ID}/records": [{"record_id": "rec-1", "reason": "confirmed", "created_at": "2026-12-27T17:00:00Z"}],
        f"/matrix/rows/{THEATER_ID}": _theater_matrix()["cells"],
        f"/models/{THEATER_ID}": _theater_models(),
    }
    out = _render_device(THEATER_ID, api)
    assert out["tables"], out["tables"]
    by_heading = {}
    for table in out["tables"]:
        if "device-stack" not in table["cls"].split():
            continue
        labels = table["labels"]
        assert labels, table
        for cell in table["cells"]:
            assert cell["label"] in labels, (labels, cell)
        for heading in labels:
            by_heading.setdefault(heading, []).append(table)
    # Mapping cells + model versions + inference records are stacked tables.
    for heading in ("Reader", "Status", "How observed", "Samples", "Learned", "Record", "Reason"):
        assert heading in by_heading, (heading, sorted(by_heading))
    samples = [c["text"] for t in by_heading["Samples"] for c in t["cells"] if c["label"] == "Samples"]
    assert "5" in samples, samples

    # Recent history table (not rendered for this no-history load) is labelled too.
    hist_program = (
        "import { deviceHistoryCard } from './view-devices.js';\n"
        + _WALK
        + "const device = { history: [{ timestamp: '2026-12-27T17:00:00Z', power_w: 12.5, source: 'direct_measured', confidence: 0.9, quality_status: 'good', operating_stage: null }] };\n"
        + "const card = deviceHistoryCard(device);\n"
        + "const table = walk(card).find((n) => n.tagName === 'table');\n"
        + "console.log(JSON.stringify({ cls: String(table.className || ''), labels: walk(table).filter((n) => n.tagName === 'th').map((n) => n.textContent), cells: walk(table).filter((n) => n.tagName === 'td').map((n) => ({ label: (n.attrs && n.attrs['data-label']) || '', text: n.textContent })) }));\n"
    )
    hist = run_esm(hist_program, shim=_SHIM)
    assert "device-stack" in hist["cls"].split(), hist
    assert hist["labels"] == ["Time", "Power", "Source", "Confidence", "Quality", "Stage"]
    assert all(c["label"] in hist["labels"] for c in hist["cells"]), hist["cells"]

    css = (UI_DIR / "app.css").read_text(encoding="utf-8")
    block = css[css.rfind("dev31-g2"):] if "dev31-g2" in css else ""
    assert "dev31-g2" in css
    assert "@media (max-width: 480px)" in block, block[:400]
    assert "table.data.device-stack" in block and "min-width: 0" in block
    assert "td::before" in block and "attr(data-label)" in block
    # The base (desktop/1440) table rules are untouched.
    assert "table.data {\n  width: 100%; border-collapse: collapse; font-size: 13.5px;\n}" in css


# --------------------------------------------------------------------------- #
# Fix 4a — look-alike names detector + card text distinguishes
# --------------------------------------------------------------------------- #


def test_look_alike_detector_case_spacing_prefix_unrelated_and_order() -> None:
    _require_node()
    program = r"""
import { lookAlikeDuplicates } from './labels.js';
const mk = (pairs) => ({ devices: new Map(pairs), readers: new Map() });
const out = {};
out.caseOnly = lookAlikeDuplicates(mk([['a', 'Cybertruck'], ['b', 'cybertruck']]));
out.spacing = lookAlikeDuplicates(mk([['a', 'Cyber Truck'], ['b', 'CyberTruck']]));
out.prefix = lookAlikeDuplicates(mk([['a', 'CyberTruck Beast'], ['b', 'Cybertruck']]));
out.prefixReverse = lookAlikeDuplicates(mk([['b', 'Cybertruck'], ['a', 'CyberTruck Beast']]));
out.unrelated = lookAlikeDuplicates(mk([['a', 'Kitchen Lights'], ['b', 'Garage Door']]));
out.sameLabel = lookAlikeDuplicates(mk([['a', 'Plug'], ['b', 'Plug']]));
out.noSubstringWord = lookAlikeDuplicates(mk([['a', 'Hall'], ['b', 'Hallway']]));
out.pro = lookAlikeDuplicates(mk([['a', 'MyLight Pro'], ['b', 'MyLight']]));
out.multi = lookAlikeDuplicates({ devices: new Map([['a', 'Plug'], ['b', 'plug']]), readers: new Map([['r1', 'Plug'], ['r2', 'plug']]) });
console.log(JSON.stringify(out));
"""
    out = run_esm(program, shim=DOM_SHIM)
    assert out["caseOnly"]["devices"] == [{"names": ["Cybertruck", "cybertruck"], "kind": "case"}], out["caseOnly"]
    assert out["spacing"]["devices"] == [{"names": ["Cyber Truck", "CyberTruck"], "kind": "spacing"}], out["spacing"]
    assert out["prefix"]["devices"] == [{"names": ["Cybertruck", "CyberTruck Beast"], "kind": "prefix-word"}], out["prefix"]
    assert out["prefixReverse"] == out["prefix"], out
    assert out["unrelated"]["devices"] == []
    assert out["sameLabel"]["devices"] == []
    assert out["noSubstringWord"]["devices"] == []
    assert out["pro"]["devices"] == [{"names": ["MyLight", "MyLight Pro"], "kind": "prefix-word"}]
    assert len(out["multi"]["devices"]) == 1 and len(out["multi"]["readers"]) == 1, out["multi"]


def test_devices_cards_distinguish_look_alike_names_and_note_pair() -> None:
    matrix = {
        "rows": [
            {"kind": "device", "row_id": CYBERTRUCK_ID, "label": "Cybertruck", "children": []},
            {"kind": "device", "row_id": BEAST_ID, "label": "CyberTruck Beast", "children": []},
        ],
        "columns": [{"kind": "reader", "reader_id": "plug_f07a", "label": "Cybertruck"}],
        "cells": [],
    }
    endpoints = {"endpoints": [
        {"endpoint_id": "plug_f07a", "kind": "smart_plug", "display_name": "Cybertruck",
         "entity_id": "sensor.triple_garage_cybertruck_charger_power", "scope_subject_id": CYBERTRUCK_ID},
        {"endpoint_id": "plug_9599", "kind": "smart_plug", "display_name": "CyberTruck Beast",
         "entity_id": "sensor.tesla_charger_power", "scope_subject_id": BEAST_ID},
    ]}
    out = _render_devices(_devices_api(matrix, endpoints))
    cards = [c["text"] for c in out["cards"]]
    cy = next(t for t in cards if "Cybertruck" in t and "CyberTruck Beast" not in t)
    beast = next(t for t in cards if "CyberTruck Beast" in t)
    assert "sensor.triple_garage_cybertruck_charger_power" in cy, cy
    assert "sensor.tesla_charger_power" in beast, beast
    assert "sensor.tesla_charger_power" not in cy and "sensor.triple_garage" not in beast
    assert "look-alike names" in out["visible"].lower() or "differ only by letter case" in out["visible"], out["visible"]
    assert "CyberTruck Beast" in out["visible"] and "Cybertruck" in out["visible"]

    # True case-only pair still shows the existing case-only note.
    case_matrix = {
        "rows": [
            {"kind": "device", "row_id": "dev_a", "label": "cybertruck", "children": []},
            {"kind": "device", "row_id": "dev_b", "label": "Cybertruck", "children": []},
        ],
        "columns": [],
        "cells": [],
    }
    case_out = _render_devices(_devices_api(case_matrix))
    assert "differ only by letter case" in case_out["visible"], case_out["visible"]


# --------------------------------------------------------------------------- #
# Fix 4b — Sort: Power puts measured (including 0.0 W) before unknown
# --------------------------------------------------------------------------- #


def test_power_sort_measured_including_zero_before_unknown_ties_name_ordered() -> None:
    _require_node()
    entries = [
        {"id": "dev_u2", "name": "Zebra", "has_power": False, "point_w": None, "source": "unknown"},
        {"id": "dev_u1", "name": "Alpha", "has_power": False, "point_w": None, "source": "unknown"},
        {"id": "dev_u3", "name": "Middle", "has_power": False, "point_w": None, "source": "unknown"},
        {"id": "dev_zero", "name": "Zero Plug", "has_power": True, "point_w": 0.0, "source": "direct_measured"},
        {"id": "dev_hi", "name": "Big Load", "has_power": True, "point_w": 100.0, "source": "direct_measured"},
        {"id": "dev_null", "name": "Null Power", "has_power": True, "point_w": None, "source": "unknown"},
    ]
    program = (
        _WALK
        + _EXTRA_SHIM
        + "import { state } from './core.js';\n"
        + "import { paintDeviceGrid } from './view-devices.js';\n"
        + f"const entries = {lit(entries)};\n"
        + "state.devicesSort = 'power'; state.devicesFilter = '';\n"
        + "const paint = () => {\n"
        + "  const c = document.createElement('div');\n"
        + "  paintDeviceGrid(c, entries);\n"
        + "  return walk(c).filter((n) => hasClass(n, 'device-card')).map((n) => (walk(n).find((x) => hasClass(x, 'dc-name')) || {}).textContent);\n"
        + "};\n"
        + "const first = paint(); const second = paint();\n"
        + "state.devicesSort = 'tier';\n"
        + "const tier = paint();\n"
        + "console.log(JSON.stringify({ first, second, tier }));\n"
    )
    out = run_esm(program, shim=_SHIM)
    assert out["first"] == ["Big Load", "Zero Plug", "Alpha", "Middle", "Null Power", "Zebra"], out["first"]
    assert out["second"] == out["first"]
    # Evidence sort keeps name order inside the unknown tier as well.
    unknown_order = [n for n in out["tier"] if n in ("Alpha", "Middle", "Null Power", "Zebra")]
    assert unknown_order == ["Alpha", "Middle", "Null Power", "Zebra"], out["tier"]


# --------------------------------------------------------------------------- #
# Fix 4c — learned-model hint on the theater Devices card
# --------------------------------------------------------------------------- #


def test_theater_devices_card_shows_learned_model_hint_from_diagnostics() -> None:
    matrix = _theater_matrix()
    matrix["rows"].append({"kind": "device", "row_id": SOFFIT_EAST_ID, "label": "Soffit East", "children": []})
    api = _devices_api(matrix, diagnostics=_theater_diagnostics())
    out = _render_devices(api)
    theater = next(c["text"] for c in out["cards"] if "Basement Theater Pot Lights" in c["text"])
    east = next(c["text"] for c in out["cards"] if "Soffit East" in c["text"])
    assert "Learned model v5" in theater, theater
    assert "no device estimate yet" in theater.lower(), theater
    assert "Learned model" not in east, east
    assert "Not yet estimated" in theater
    assert out["requests"].count("/diagnostics") == 1, out["requests"]
    assert not any(p.startswith("/models/") for p in out["requests"]), out["requests"]
    # Keep the summary tile hint text.
    assert "A learned model can exist before a device has a number." in out["visible"]

    # Diagnostics absent / failed: no hint, no error banner.
    absent = _devices_api(matrix, diagnostics={"__status": 500})
    out_absent = _render_devices(absent)
    theater_absent = next(c["text"] for c in out_absent["cards"] if "Basement Theater Pot Lights" in c["text"])
    assert "Learned model" not in theater_absent, theater_absent
    assert "could not" not in out_absent["visible"].lower()
    assert "request failed" not in out_absent["visible"].lower()
    assert not any(p.startswith("/models/") for p in out_absent["requests"])


# --------------------------------------------------------------------------- #
# Fix 5 — raw-id device URL resolution and clean not-found
# --------------------------------------------------------------------------- #


def _plug_api(**overrides) -> dict:
    diag, stat = _empty_signals()
    matrix = _plug_matrix()
    api = {
        "/devices": [_plug_device()],
        "/matrix": matrix,
        "/endpoints": {"endpoints": [{
            "endpoint_id": PLUG_PLUG_ID, "kind": "smart_plug", "display_name": "Plug",
            "entity_id": "sensor.nook_plug_power", "scope_subject_id": PLUG_ID,
        }]},
        "/diagnostics": diag,
        "/status": stat,
        f"/devices/{PLUG_ID}/records": [],
        f"/matrix/rows/{PLUG_ID}": [matrix["cells"][0]],
        f"/devices/{PLUG_PLUG_ID}/records": [],
        f"/matrix/rows/{PLUG_PLUG_ID}": [matrix["cells"][0]],
    }
    api.update(overrides)
    return api


def test_raw_plug_url_resolves_to_pd_from_ha_device() -> None:
    api = _plug_api()
    out = _render_device(PLUG_PLUG_ID, api)
    assert "Device not found" not in out["visible"], out["visible"][:800]
    assert "Plug" in out["visible"], out["visible"][:800]
    assert "Measured" in out["visible"]
    assert f"/devices/{PLUG_ID}/records" in out["requests"], out["requests"]
    assert f"/matrix/rows/{PLUG_ID}" in out["requests"], out["requests"]
    assert not any(p.startswith("/models/") for p in out["requests"]), out["requests"]
    # The residual matrix row under plug_<hex> must not be mistaken for the load.
    assert f"/devices/{PLUG_PLUG_ID}/records" not in out["requests"], out["requests"]
    assert "residual" not in out["visible"].lower()


def test_unknown_raw_device_url_shows_clean_not_found_without_overflow() -> None:
    raw = "plug_deadbeefdeadbeefdeadbeefdeadbeefdeadbeefdeadbeefdeadbeefdeadbeef"
    diag, stat = _empty_signals()
    api = {
        "/devices": [],
        "/matrix": {"rows": [], "columns": [], "cells": []},
        "/endpoints": {"endpoints": []},
        "/diagnostics": diag,
        "/status": stat,
        f"/devices/{raw}/records": [],
        f"/matrix/rows/{raw}": [],
    }
    out = _render_device(raw, api)
    visible = out["visible"]
    assert "Device not found" in visible, visible
    assert raw not in visible and "deadbeef" not in visible, visible
    assert out["h1"].strip() == "Device not found", out["h1"]
    assert "names, not" in visible.lower() or "name" in visible.lower(), visible
    assert any(link["href"] == "#/devices" for link in out["links"]), out["links"]
    # Raw token stays hidden behind the Raw IDs rule, never visible.
    assert any(raw in s["text"] and s["hidden"] for s in out["rawSpans"]), out["rawSpans"]
    shown = _render_device(raw, api, show_raw=True)
    assert raw in shown["visible"]

    arbitrary = "x" * 220
    api2 = {"/devices": [], "/matrix": {"rows": [], "columns": [], "cells": []}, "/endpoints": {"endpoints": []}, "/diagnostics": diag, "/status": stat}
    out2 = _render_device(arbitrary, api2)
    assert "Device not found" in out2["visible"]
    assert arbitrary not in out2["visible"]
    assert out2["h1"].strip() == "Device not found"


def test_normal_pd_from_ha_device_path_is_unchanged() -> None:
    out = _render_device(PLUG_ID, _plug_api())
    assert out["requests"].count("/devices") == 1, out["requests"]
    assert f"/devices/{PLUG_ID}/records" in out["requests"]
    assert f"/matrix/rows/{PLUG_ID}" in out["requests"]
    assert not any(PLUG_PLUG_ID in p for p in out["requests"] if not p.startswith("/residuals?reader_id=")), out["requests"]
    assert "Device not found" not in out["visible"]
    assert "Plug" in out["visible"] and "Measured" in out["visible"]


# --------------------------------------------------------------------------- #
# Fix 6 + 7 — plain footnote, no duplicate sentence
# --------------------------------------------------------------------------- #


def test_device_footnote_is_plain_and_learned_sentence_not_duplicated() -> None:
    diag = _theater_diagnostics()
    status = {"learning": {"promotion_readiness": {"subjects": []}}}
    api = {
        "/devices": [],
        "/matrix": _theater_matrix(),
        "/endpoints": {"endpoints": []},
        "/diagnostics": diag,
        "/status": status,
        f"/devices/{THEATER_ID}/records": [],
        f"/matrix/rows/{THEATER_ID}": _theater_matrix()["cells"],
        f"/models/{THEATER_ID}": _theater_models(),
    }
    out = _render_device(THEATER_ID, api)
    text = out["visible"]
    # dev.54 F10: the theater fixture has no numeric device estimate, so its
    # foot is the no-estimate sentence, not the "latest reading" footnote.
    assert "No estimate yet — the engine has not published a numeric estimate for this load." in text, text
    assert FOOTNOTE not in text, text
    # A device WITH a numeric estimate still gets the plain latest-reading foot.
    plug = _render_device(PLUG_ID, _plug_api())
    assert FOOTNOTE in plug["visible"], plug["visible"]
    assert "estimate format" not in text.lower()
    assert "estimate format v3" not in text
    # Learned sentence present once; the redundant trailing sentence is dropped.
    assert "device-level estimate appears once the engine can tell it apart from other loads on the reader." in text
    assert text.count("It appears here once inference produces one.") == 0, text
    assert "It appears here once inference produces one." not in text

    # A non-learned absent load still gets the single next sentence.
    ematrix = _theater_matrix()
    ematrix["rows"] = [{"kind": "device", "row_id": SOFFIT_EAST_ID, "label": "Soffit East", "children": []}]
    ematrix["cells"] = []
    eapi = {
        "/devices": [],
        "/matrix": ematrix,
        "/endpoints": {"endpoints": []},
        "/diagnostics": {"models": {"available": False}},
        "/status": {},
        f"/devices/{SOFFIT_EAST_ID}/records": [],
        f"/matrix/rows/{SOFFIT_EAST_ID}": [],
        "/models/" + SOFFIT_EAST_ID: None,
    }
    east = _render_device(SOFFIT_EAST_ID, eapi)
    assert east["visible"].count("It appears here once inference produces one.") == 1, east["visible"]
    src = (UI_DIR / "view-devices.js").read_text(encoding="utf-8")
    assert "estimate format v3" not in src


# --------------------------------------------------------------------------- #
# Fix 8 — no raw engine ids in title / aria-label with Raw IDs off
# --------------------------------------------------------------------------- #


_RAW_PATTERN = r"(refoss_|plug_[0-9a-f]|dev_auto_|pd_from_ha_|mdl-|mset-|topo-|map-|hae-)"


def _raw_attr_hits(attrs: list[dict], *, include_raw_spans: bool = False) -> list[dict]:
    hits = []
    for a in attrs:
        if a["raw"] and not include_raw_spans:
            continue
        for key in ("title", "aria"):
            val = a.get(key)
            if val and re.search(_RAW_PATTERN, val):
                hits.append({**a, "attr": key, "value": val})
    return hits


def test_raw_ids_absent_from_title_and_aria_label_when_raw_ids_off() -> None:
    # Theater detail: version raw ids in wrapper titles, reader cells with raw reader ids.
    diag = _theater_diagnostics()
    status = {"learning": {"promotion_readiness": {"subjects": []}}}
    matrix = _theater_matrix()
    matrix["columns"] = [{"kind": "reader", "reader_id": THEATER_READER, "label": "Refoss main panel lights CT1"}]
    tapi = {
        "/devices": [],
        "/matrix": matrix,
        "/endpoints": {"endpoints": []},
        "/diagnostics": diag,
        "/status": status,
        f"/devices/{THEATER_ID}/records": [],
        f"/matrix/rows/{THEATER_ID}": matrix["cells"],
        f"/models/{THEATER_ID}": _theater_models(),
    }
    off = _render_device(THEATER_ID, tapi, show_raw=False)
    hits = _raw_attr_hits(off["attrs"])
    assert hits == [], hits
    # Plain names still used as titles (reader label, version label).
    titles = [a["title"] for a in off["attrs"] if a["title"]]
    assert any("Refoss main panel lights CT1" in t for t in titles), titles
    # Raw-id spans are hidden and carry no raw title while Raw IDs is off;
    # the raw version id is only a title once the switch is on.
    assert off["rawSpans"] and all(s["hidden"] for s in off["rawSpans"]), off["rawSpans"]
    assert not any(THEATER_VERSION_ID in (s["title"] or "") for s in off["rawSpans"]), off["rawSpans"]

    on = _render_device(THEATER_ID, tapi, show_raw=True)
    on_hits = _raw_attr_hits(on["attrs"])
    assert on_hits, "Raw IDs on should reveal raw ids in titles"
    assert any("mdl-" in h["value"] or "refoss_" in h["value"] or "dev_auto_" in h["value"] for h in on_hits), on_hits

    # Plug detail with plug_ reader id in observed-by / mapping cells.
    plug_off = _render_device(PLUG_ID, _plug_api(), show_raw=False)
    assert _raw_attr_hits(plug_off["attrs"]) == [], _raw_attr_hits(plug_off["attrs"])
    plug_on = _render_device(PLUG_ID, _plug_api(), show_raw=True)
    assert _raw_attr_hits(plug_on["attrs"]), "moving Raw IDs on reveals raw reader ids"


def test_devices_list_has_no_raw_ids_in_titles_or_aria_labels_when_off() -> None:
    matrix = _theater_matrix()
    matrix["rows"].append({"kind": "device", "row_id": PLUG_ID, "label": "Plug", "children": []})
    matrix["cells"].append({
        "row_kind": "device", "row_id": PLUG_ID, "reader_id": PLUG_PLUG_ID,
        "mapping": {"observability": "direct", "relation_type": "direct_endpoint", "mapping_status": "confirmed"},
        "power": {"measurement_status": "measured", "estimated_power_w": 0.0,
                  "bounds": {"lower_w": 0.0, "upper_w": 0.0, "basis": "posterior"}},
        "identifiability": "identifiable", "group_id": None,
    })
    endpoints = {"endpoints": [{
        "endpoint_id": PLUG_PLUG_ID, "kind": "smart_plug", "display_name": "Plug",
        "entity_id": "sensor.nook_plug_power", "scope_subject_id": PLUG_ID,
    }]}
    out = _render_devices(_devices_api(matrix, endpoints, diagnostics=_theater_diagnostics()))
    hits = _raw_attr_hits(out["attrs"])
    assert hits == [], hits
    # Card renders the HA entity id as visible text, not as a raw engine id.
    plug_card = next(c["text"] for c in out["cards"] if "sensor.nook_plug_power" in c["text"])
    assert "Plug" in plug_card
    assert all(a["raw"] or not (a["title"] and re.search(_RAW_PATTERN, a["title"])) for a in out["attrs"])
