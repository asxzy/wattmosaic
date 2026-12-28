"""dev.30 F2: surface the learned model on a device detail + detail consistency.

The live dev.29 payload has one learned model (theater pot lights, active v5,
FIXED/DELTA, 5 versions) that is not in ``/devices``.  The detail never asked
``/models/{id}`` and printed "No model versions published.", "reason not
reported" and a generic Help next step.  These tests run the real shipped ES
modules under node against payload shapes captured from that engine.
"""

from __future__ import annotations

import json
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
CYBERTRUCK_ID = "pd_from_ha_f07a791e825eedb0591ab568b3879c51"

VISIBLE_HELPERS = r"""
const walk = (n, out = []) => { out.push(n); for (const c of n.children || []) if (c instanceof Node) walk(c, out); return out; };
const hasClass = (n, cls) => String(n.className || '').split(/\s+/).includes(cls);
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


def _require_node() -> None:
    if not node_path():
        pytest.skip("node is not installed; the panel does not need it at runtime")


def _spec(n_active: int, *, with_delta: bool = True) -> dict:
    spec = {
        "kind": "fixed",
        "levels": {"active": {"median_w": 91.74599986828943, "mad_w": 0.2619998682893936, "n": n_active}},
        "transition_delta": {
            "off": {"median_w": -91.66699866041618, "mad_w": 0.0799986604161802, "n": 4},
            "on": {"median_w": 91.74599986828943, "mad_w": 0.2619998682893936, "n": 5},
        },
    }
    if with_delta:
        spec["transition_delta"]["delta"] = {"median_w": 9.899500000000005, "mad_w": 0.0, "n": 1}
    return spec


def _theater_models() -> dict:
    active = {
        "version_id": THEATER_VERSION_ID,
        "subject_kind": "device",
        "subject_id": THEATER_ID,
        "number": 5,
        "model_class": "FIXED",
        "basis": "DELTA",
        "spec": _spec(5),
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
            "spec": _spec(4 if number == 1 else 5, with_delta=number >= 4),
            "created_at": f"2026-12-27T0{number}:00:00.000000Z",
        }
        for number in range(1, 6)
    ]
    events = [
        {"id": 1, "version_id": f"mdl-{THEATER_ID}-{number}", "event": "superseded",
         "reason": "superseded", "at": "2026-12-27T18:00:00Z"}
        for number in range(1, 5)
    ] + [{"id": 9, "version_id": THEATER_VERSION_ID, "event": "activated",
          "reason": "promoted", "at": "2026-12-27T17:51:16Z"}]
    return {
        "subject_id": THEATER_ID,
        "model_set_id": THEATER_MSET,
        "active": active,
        "versions": versions,
        "events": events,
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
                    "confidence": None,
                    "created_at": "2026-12-27T17:51:16.643630+00:00",
                }
            },
        }
    }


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


def _cybertruck_matrix() -> dict:
    return {
        "rows": [{"kind": "device", "row_id": CYBERTRUCK_ID, "label": "Cybertruck", "children": []}],
        "columns": [{"kind": "reader", "reader_id": "plug_f07a", "label": "Cybertruck"}],
        "cells": [{
            "row_kind": "device",
            "row_id": CYBERTRUCK_ID,
            "reader_id": "plug_f07a",
            "mapping": {"observability": "direct", "relation_type": "direct_endpoint", "mapping_status": "confirmed"},
            "power": {
                "measurement_status": "unknown",
                "estimated_power_w": None,
                "bounds": {"lower_w": None, "upper_w": None, "basis": "reader_ceiling"},
            },
            "identifiability": "insufficient_evidence",
            "group_id": None,
        }],
    }


def _render_device(device_id: str, api: dict) -> dict:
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
        + "import { renderDevice } from './view-devices.js';\n"
        + VISIBLE_HELPERS
        + f"state.deviceId = {lit(device_id)};\n"
        + "const root = document.createElement('div');\n"
        + "document.body.append(root);\n"
        + "await renderDevice(root, new AbortController().signal);\n"
        + "console.log(JSON.stringify({\n"
        + "  text: root.textContent,\n"
        + "  visible: visibleText(root),\n"
        + "  rawVisible: walk(root).filter((n) => hasClass(n, 'raw-id') && !hiddenOf(n)).length,\n"
        + "  rawSpans: walk(root).filter((n) => hasClass(n, 'raw-id')).length,\n"
        + "  titles: walk(root).map((n) => (n.attrs && n.attrs.title) || '').join(' | '),\n"
        + "  requests: __requests.slice(),\n"
        + "}));\n"
    ).replace("API", lit(api))
    return run_esm(program, shim=EVENT_DOM_SHIM)


def _theater_api(*, models: dict | None = None, diagnostics: dict | None = None) -> dict:
    return {
        "/devices": [],
        "/matrix": _theater_matrix(),
        "/endpoints": [],
        "/diagnostics": diagnostics if diagnostics is not None else {"models": {"devices": {}}},
        f"/devices/{THEATER_ID}/records": [],
        f"/matrix/rows/{THEATER_ID}": _theater_matrix()["cells"],
        f"/models/{THEATER_ID}": _theater_models() if models is None else models,
    }


# --------------------------------------------------------------------------- #
# 1. fetchDevice asks /models/{id} when the model signal is unavailable (or
#    lists the subject), and skips it when a loaded signal does not list it
#    (dev.31 G2; the full gate matrix lives in test_panel_dev31_fixes_g2.py).
# --------------------------------------------------------------------------- #


def test_fetch_device_falls_back_to_asking_models_when_no_signal_is_given() -> None:
    _require_node()
    program = r"""
const calls = [];
const send = (status, body) => ({ ok: status >= 200 && status < 300, status, text: async () => JSON.stringify(body) });
let modelReply = send(200, { active: { number: 5 }, versions: [] });
let abort = false;
globalThis.fetch = async (url) => {
  const path = String(url).replace(/^.*\/api\/v1/, '');
  calls.push(path);
  if (abort) { const e = new Error('aborted'); e.name = 'AbortError'; throw e; }
  if (path === '/devices') return send(200, [{ subject_id: 'pd_x', display_name: 'Plug', status: 'measured', point_w: 0.3 }]);
  if (path === '/models/pd_x') return modelReply;
  return send(404, { error: 'not_found' });
};
import { fetchDevice } from './core.js';
const signal = new AbortController().signal;
const first = await fetchDevice('pd_x', signal);
const firstCalls = calls.slice(); calls.length = 0;
modelReply = send(404, { error: 'not_found', detail: 'Not Found', retryable: false });
const absent = await fetchDevice('pd_x', signal);
modelReply = send(500, { error: 'boom' });
const failed = await fetchDevice('pd_x', signal);
abort = true;
let abortName = null;
try { await fetchDevice('pd_x', signal); } catch (e) { abortName = e.name; }
console.log(JSON.stringify({ first, firstCalls, absent, failed, abortName }));
"""
    out = run_esm(program, shim=DOM_SHIM)
    assert out["firstCalls"] == ["/devices", "/models/pd_x"]
    assert out["first"]["models"]["active"]["number"] == 5
    assert out["absent"]["models"] is None
    assert out["absent"]["modelsError"]["status"] == 404
    assert out["failed"]["models"] is None
    assert out["failed"]["modelsError"]["status"] == 500
    assert out["abortName"] == "AbortError"

    # dev.31 G2: a loaded signal (diagnostics/status) that does not list the
    # subject makes zero /models requests and reports the honest absent model.
    gated = r"""
const calls = [];
const send = (status, body) => ({ ok: status >= 200 && status < 300, status, text: async () => JSON.stringify(body) });
globalThis.fetch = async (url) => {
  const path = String(url).replace(/^.*\/api\/v1/, '');
  calls.push(path);
  if (path === '/devices') return send(200, [{ subject_id: 'pd_x', display_name: 'Plug', status: 'measured', point_w: 0.0 }]);
  if (path === '/models/pd_x') return send(200, { active: { number: 5 }, versions: [] });
  return send(404, { error: 'not_found' });
};
import { fetchDevice } from './core.js';
const signal = new AbortController().signal;
const listed = await fetchDevice('pd_x', signal, { diagnostics: { models: { devices: { pd_x: { version: 5 } } } }, status: null });
const listedCalls = calls.slice(); calls.length = 0;
const unlisted = await fetchDevice('pd_x', signal, { diagnostics: { models: { available: true, devices: {}, subjects: [] } }, status: null });
const unlistedCalls = calls.slice(); calls.length = 0;
const bothDown = await fetchDevice('pd_x', signal, { diagnostics: null, status: null });
console.log(JSON.stringify({ listed, listedCalls, unlisted, unlistedCalls, bothDown, bothCalls: calls.slice() }));
"""
    g = run_esm(gated, shim=DOM_SHIM)
    assert g["listedCalls"] == ["/devices", "/models/pd_x"], g
    assert g["listed"]["models"]["active"]["number"] == 5
    assert g["unlistedCalls"] == ["/devices"], g
    assert g["unlisted"]["models"] is None
    assert g["unlisted"]["modelsError"] == {"status": 404, "source": "not-listed"}, g
    assert g["bothCalls"] == ["/devices", "/models/pd_x"], g


def test_devices_list_never_asks_models() -> None:
    _require_node()
    program = r"""
const calls = [];
globalThis.__api = API;
globalThis.fetch = async (url) => {
  const path = String(url).replace(/^.*\/api\/v1/, '');
  calls.push(path);
  const key = path.split('?')[0];
  if (key in globalThis.__api) return { ok: true, status: 200, text: async () => JSON.stringify(globalThis.__api[key]) };
  return { ok: false, status: 404, text: async () => '{"error":"not_found"}' };
};
import { renderDevices } from './view-devices.js';
const root = document.createElement('div');
document.body.append(root);
await renderDevices(root, new AbortController().signal);
console.log(JSON.stringify({ calls }));
"""
    program = program.replace("API", lit({
        "/devices": [],
        "/matrix": _theater_matrix(),
        "/endpoints": [],
        "/health": {},
        "/status": {},
        "/snapshot": {},
    }))
    out = run_esm(program, shim=EVENT_DOM_SHIM)
    assert not any(p.startswith("/models/") for p in out["calls"]), out["calls"]


# --------------------------------------------------------------------------- #
# 2. Theater detail shows the learned model and no filler
# --------------------------------------------------------------------------- #


def test_theater_detail_fetches_and_shows_the_active_learned_model() -> None:
    # The theater is listed by diagnostics (the gate signal); unlisted loads
    # make zero /models requests (dev.31 G2).
    out = _render_device(THEATER_ID, _theater_api(diagnostics=_theater_diagnostics()))
    assert f"/models/{THEATER_ID}" in out["requests"], out["requests"]
    text = out["visible"]
    assert THEATER_NAME in text
    assert "Learned model" in text
    assert "No model versions published" not in text
    assert "No learned model published" not in text
    # Active model facts in plain words.
    assert "Active" in text
    assert "Fixed level" in text
    assert "On/off changes" in text
    assert "5" in text
    assert "91.7 W" in text, text
    assert "9.90 W" in text, text
    assert "Turning on" in text and "Turning off" in text, text
    # The 5 published versions are listed (v5 active, the rest superseded).
    assert text.count("Superseded") >= 4, text
    assert "Version" in text
    # Raw engine ids stay hidden behind the Raw IDs switch / tooltips.
    assert THEATER_VERSION_ID not in text, text
    assert THEATER_MSET not in text, text
    assert THEATER_ID not in text, text
    assert out["rawVisible"] == 0, out["rawSpans"]
    assert out["rawSpans"] >= 2
    assert THEATER_VERSION_ID not in out["titles"]
    assert "v5" in out["titles"]
    # No filler reason or jargon footnote; concrete next step.
    assert "reason not reported" not in text
    assert "reason not reported" not in out["text"]
    assert "v3 estimate format" not in text
    assert "open Help for the plain-language guide" not in text
    assert "What to do: wait for learning" in text, text
    assert "No estimate yet for this device" in text
    # The learned-model note coexists with the existing cell-evidence sentence.
    assert "1 such pairing covers this load with per-reader estimates" in text
    assert "Bounds 0.00 W – upper bound unknown" in text, text


def test_theater_detail_with_models_404_does_not_claim_a_model_and_never_says_request_failed() -> None:
    # Explicit 404 for /models/{id}.
    api = _theater_api()
    api[f"/models/{THEATER_ID}"] = None
    out = _render_device(THEATER_ID, api)
    text = out["visible"]
    assert "No learned model published yet" in text, text
    assert "request failed" not in text.lower()
    assert "No model versions published." not in text
    assert "Learned model" not in text


def test_theater_detail_with_models_500_says_it_could_not_load_rather_than_no_model() -> None:
    # Listed by the status signal so the gate asks /models, while diagnostics
    # carries no summary; the route's 500 is then reported as a load failure,
    # not "no model" (dev.31 G2).
    api = _theater_api()
    api["/status"] = {"learning": {"promotion_readiness": {"subjects": [
        {"subject_id": THEATER_ID, "has_active_model": True},
    ]}}}
    api[f"/models/{THEATER_ID}"] = {"__status": 500}
    out = _render_device(THEATER_ID, api)
    text = out["visible"]
    assert "could not be loaded" in text.lower(), text
    assert "No learned model published" not in text


def test_theater_detail_falls_back_to_diagnostics_when_models_route_is_absent() -> None:
    api = _theater_api(diagnostics=_theater_diagnostics())
    api[f"/models/{THEATER_ID}"] = None
    out = _render_device(THEATER_ID, api)
    text = out["visible"]
    assert "A learned model is active for this load (v5)" in text, text
    assert "No learned model published" not in text
    assert "Learned model" in text


# --------------------------------------------------------------------------- #
# 3. Absent reason + next step use the concrete facts
# --------------------------------------------------------------------------- #


def test_absent_reason_and_next_step_use_concrete_matrix_facts() -> None:
    _require_node()
    program = (
        "import { absentReason, absentNextStep } from './reasons.js';\n"
        "const ctx = { identifiability: 'identifiable', cell_status: 'unknown', cell_count: 1, mapping_status: 'confirmed' };\n"
        "console.log(JSON.stringify({ reason: absentReason('card', ctx), step: absentNextStep(ctx), silent: absentNextStep({}) }));\n"
    )
    out = run_esm(program, shim=DOM_SHIM)
    assert out["reason"] != "reason not reported"
    assert "no device-level estimate" in out["reason"].lower() or "shares" in out["reason"].lower(), out["reason"]
    step = out["step"]
    assert "wait for learning" in step["text"].lower(), step
    assert "open Help" not in step["text"], step
    assert step["href"] == "#/quality", step
    # A silent payload still falls back to Help.
    assert out["silent"]["href"] == "#/help", out["silent"]


# --------------------------------------------------------------------------- #
# 4. Bounds helper shared by card and detail
# --------------------------------------------------------------------------- #


def test_shared_bounds_text_covers_all_four_shapes() -> None:
    _require_node()
    program = (
        "import { boundsText } from './labels.js';\n"
        "console.log(JSON.stringify({\n"
        "  none: boundsText({ lower_w: null, upper_w: null }),\n"
        "  lowOnly: boundsText({ lower_w: 0.0, upper_w: null }),\n"
        "  highOnly: boundsText({ lower_w: null, upper_w: 1.5 }),\n"
        "  both: boundsText({ lower_w: 0.0, upper_w: 100.0 }),\n"
        "  missing: boundsText(null),\n"
        "}));\n"
    )
    out = run_esm(program, shim=DOM_SHIM)
    assert out == {
        "none": "—",
        "lowOnly": "0.00 W – upper bound unknown",
        "highOnly": "lower bound unknown – 1.50 W",
        "both": "0.00 W – 100 W",
        "missing": "—",
    }


def test_cybertruck_card_and_detail_agree_on_null_bounds() -> None:
    _require_node()
    matrix = _cybertruck_matrix()
    card_program = (
        "globalThis.__api = API;\n"
        "globalThis.fetch = async (url) => {\n"
        "  const path = String(url).replace(/^.*\\/api\\/v1/, '');\n"
        "  if (path in globalThis.__api) return { ok: true, status: 200, text: async () => JSON.stringify(globalThis.__api[path]) };\n"
        "  return { ok: false, status: 404, text: async () => '{\"error\":\"not_found\"}' };\n"
        "};\n"
        "import { deviceEntries } from './labels.js';\n"
        "import { deviceCard } from './view-devices.js';\n"
        "const entries = deviceEntries(globalThis.__api['/devices'], globalThis.__api['/matrix'], globalThis.__api['/endpoints']);\n"
        "const e = entries.find((x) => x.id === ID);\n"
        "console.log(JSON.stringify({ text: deviceCard(e).textContent }));\n"
    ).replace("API", lit({"/devices": [], "/matrix": matrix, "/endpoints": []})).replace("ID", lit(CYBERTRUCK_ID))
    card_text = run_esm(card_program, shim=EVENT_DOM_SHIM)["text"]
    # dev.32 H4: a reader-ceiling bound with nulls is plain copy, not a bare
    # em dash that looks like missing data.
    assert "Not yet bounded — only the reader’s own ceiling limits it" in card_text, card_text
    assert "Bounds —" not in card_text, card_text

    detail = _render_device(CYBERTRUCK_ID, {
        "/devices": [],
        "/matrix": matrix,
        "/endpoints": [],
        "/diagnostics": {"models": {"devices": {}}},
        f"/devices/{CYBERTRUCK_ID}/records": [],
        f"/matrix/rows/{CYBERTRUCK_ID}": matrix["cells"],
        f"/models/{CYBERTRUCK_ID}": None,
    })
    assert "BoundsNot yet bounded — only the reader’s own ceiling limits it" in detail["text"], detail["text"]
    assert "Bounds—" not in detail["text"], detail["text"]
    assert "Bounds0.00 W" not in detail["text"]


# --------------------------------------------------------------------------- #
# 5. Plug detail history wording and plain footnote
# --------------------------------------------------------------------------- #


def test_plug_detail_history_copy_and_plain_footnote() -> None:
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
        f"/models/{PLUG_ID}": None,
    }
    out = _render_device(PLUG_ID, api)
    text = out["visible"]
    assert "Inference results appear here once the engine has run a few cycles" not in text
    # dev.31 G2: a directly measured load says so in one plain line.
    assert "Measured directly" in text and "read from a plug" in text, text
    assert "No estimate history stored yet" not in text
    assert "v3 estimate format" not in text
    assert "status and bounds come from the engine’s latest reading for this load" in text.lower(), text
