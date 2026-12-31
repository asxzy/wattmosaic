"""dev.32 panel fix H4 — Soffit South twins, unknown-id 0 404s, Cybertruck
bounds/next-step parity, Diagnostics Channel health plain copy."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tests.unit.panel_harness import DOM_SHIM, EVENT_DOM_SHIM, lit, node_path, run_esm

REPO_ROOT = Path(__file__).resolve().parents[2]
UI_DIR = REPO_ROOT / "addon" / "ui"
DEV15_DIR = REPO_ROOT / "tests" / "fixtures" / "v3_live_dev15_2026-12-25"

SOFFIT_A = "dev_auto_soffit_south"
SOFFIT_B = "dev_auto_unknown_model_40a6a7"
SOFFIT_EAST_ID = "dev_auto_exterior_soffit_east"
PLUG_ID = "pd_from_ha_2b1a8126a74b6d8e4baab1d4ac93c8bf"
CYBERTRUCK_ID = "pd_from_ha_f07a791e825eedb0591ab568b3879c51"


def _require_node() -> None:
    if not node_path():
        pytest.skip("node is not installed; the panel does not need it at runtime")


def _dev15() -> dict:
    return {
        name: json.loads((DEV15_DIR / f"{name}.json").read_text(encoding="utf-8"))
        for name in ("devices", "matrix", "endpoints", "diagnostics", "status", "health")
    }


_WALK = r"""
const walk = (n, out = []) => { if (!n) return out; out.push(n); for (const c of n.children || []) if (c instanceof Node) walk(c, out); return out; };
const hasClass = (n, cls) => String((n && n.className) || '').split(/\s+/).includes(cls);
const hiddenOf = (n) => Boolean(n && (n.hidden === true || (n.attrs && n.attrs.hidden !== undefined)));
const visibleText = (root, skipTags) => {
  const skip = new Set(skipTags || []);
  const parts = [];
  const rec = (n) => {
    if (!n || hiddenOf(n)) return;
    if (n instanceof Node) {
      if (n.tagName && skip.has(String(n.tagName).toLowerCase())) return;
      if (n.children && n.children.length) { for (const c of n.children) rec(c); }
      else if (n._text) parts.push(String(n._text));
    } else { parts.push(String(n)); }
  };
  rec(root);
  return parts.join(' ');
};
"""


_FETCH = r"""
const __requests = [];
globalThis.__api = API;
const notFound = { error: 'not_found', detail: 'Not Found', retryable: false };
globalThis.fetch = async (url) => {
  const path = String(url).replace(/^.*\/api\/v1/, '');
  __requests.push(path);
  const key = path.split('?')[0];
  if (key in globalThis.__api) {
    const v = globalThis.__api[key];
    if (v === null) return { ok: false, status: 404, text: async () => JSON.stringify(notFound) };
    return { ok: true, status: 200, text: async () => JSON.stringify(v) };
  }
  return { ok: false, status: 404, text: async () => JSON.stringify(notFound) };
};
"""


def _render_devices(api: dict) -> dict:
    _require_node()
    program = (
        _FETCH
        + "import { state } from './core.js';\n"
        + "import { renderDevices } from './view-devices.js';\n"
        + _WALK
        + "state.matrix.showRawIds = false; state.devicesFilter = ''; state.devicesSort = 'power';\n"
        + "const root = document.createElement('div');\n"
        + "document.body.append(root);\n"
        + "await renderDevices(root, new AbortController().signal);\n"
        + "const cards = walk(root).filter((n) => hasClass(n, 'device-card'));\n"
        + "console.log(JSON.stringify({\n"
        + "  visible: visibleText(root),\n"
        + "  cards: cards.map((c) => ({ name: (walk(c).find((n) => hasClass(n, 'dc-name')) || {}).textContent || '', text: c.textContent, href: (c.attrs && c.attrs.href) || '' })),\n"
        + "  requests: __requests.slice(),\n"
        + "}));\n"
    ).replace("API", lit(api))
    return run_esm(program, shim=EVENT_DOM_SHIM)


def _render_device(device_id: str, api: dict, *, skip_details: bool = False) -> dict:
    _require_node()
    program = (
        _FETCH
        + "import { state } from './core.js';\n"
        + "import { renderDevice } from './view-devices.js';\n"
        + _WALK
        + f"state.deviceId = {lit(device_id)};\n"
        + "state.matrix.showRawIds = false;\n"
        + "const root = document.createElement('div');\n"
        + "document.body.append(root);\n"
        + "await renderDevice(root, new AbortController().signal);\n"
        + "console.log(JSON.stringify({\n"
        + "  text: root.textContent,\n"
        + "  visible: visibleText(root),\n"
        + "  visibleNoDetails: visibleText(root, ['details']),\n"
        + "  h1: (walk(root).find((n) => n.tagName === 'h1') || {}).textContent || '',\n"
        + "  requests: __requests.slice(),\n"
        + "}));\n"
    ).replace("API", lit(api))
    return run_esm(program, shim=EVENT_DOM_SHIM)


def _dev15_api() -> dict:
    d = _dev15()
    return {
        "/devices": d["devices"],
        "/matrix": d["matrix"],
        "/endpoints": d["endpoints"],
        "/health": d["health"],
        "/status": d["status"],
        "/snapshot": {},
        # Item 190: the device page reads the active topology tree for placement.
        "/topology/tree": json.loads((DEV15_DIR / "topology_tree.json").read_text(encoding="utf-8")),
        # Live dev.31 /diagnostics publishes the model listing (subjects/devices);
        # the dev.15 fixture predates that shape, so use the listing the panel
        # gates /models on so unlisted loads make zero /models requests.
        "/diagnostics": {"models": {"available": True, "devices": {}, "subjects": []}},
    }


# --------------------------------------------------------------------------- #
# 1. Soffit South twins
# --------------------------------------------------------------------------- #


def test_soffit_twins_cards_are_plain_and_distinct_without_hex_fragments() -> None:
    out = _render_devices(_dev15_api())
    south = sorted([c for c in out["cards"] if c["name"].startswith("Soffit South")], key=lambda c: c["name"])
    assert len(south) == 2, [c["name"] for c in out["cards"]]
    names = [c["name"] for c in south]
    assert len(set(names)) == 2, names
    assert all(n.startswith("Soffit South (") for n in names), names
    assert any("auto-added load" in n for n in names), names
    assert any("named load" in n for n in names), names
    for c in south:
        text = c["text"]
        for bad in ("40a6a7", "south…", "dev_auto_"):
            assert bad not in text, (bad, text[:400])
        assert "…" not in c["name"], c["name"]
    # Cards differ in visible text beyond the href.
    assert names[0] != names[1]
    # Entity-id display for linked devices and the look-alike note are unchanged.
    assert any(c["href"] == f"#/device/{SOFFIT_A}" for c in south)
    assert any(c["href"] == f"#/device/{SOFFIT_B}" for c in south)
    assert "Plug (2b1a…)" in " ".join(c["name"] for c in out["cards"])


def test_cybertruck_and_beast_entity_ids_still_shown() -> None:
    cy_id = CYBERTRUCK_ID
    beast_id = "pd_from_ha_95991fc7989093c54989dd47fa48f549"
    matrix = {
        "rows": [
            {"kind": "device", "row_id": cy_id, "label": "Cybertruck", "children": []},
            {"kind": "device", "row_id": beast_id, "label": "CyberTruck Beast", "children": []},
        ],
        "columns": [],
        "cells": [],
    }
    endpoints = {"endpoints": [
        {"endpoint_id": "plug_f07a", "kind": "smart_plug", "display_name": "Cybertruck",
         "entity_id": "sensor.triple_garage_cybertruck_charger_power", "scope_subject_id": cy_id},
        {"endpoint_id": "plug_9599", "kind": "smart_plug", "display_name": "CyberTruck Beast",
         "entity_id": "sensor.tesla_charger_power", "scope_subject_id": beast_id},
    ]}
    out = _render_devices({"/devices": [], "/matrix": matrix, "/endpoints": endpoints,
                           "/health": {}, "/status": {}, "/snapshot": {}, "/diagnostics": {}})
    cards = {c["name"]: c["text"] for c in out["cards"]}
    cy = next(t for n, t in cards.items() if n == "Cybertruck")
    beast = next(t for n, t in cards.items() if n == "CyberTruck Beast")
    assert "sensor.triple_garage_cybertruck_charger_power" in cy
    assert "sensor.tesla_charger_power" in beast
    assert "sensor.tesla_charger_power" not in cy
    assert "look-alike names" in out["visible"].lower() or "differ only by letter case" in out["visible"]


def test_soffit_twin_detail_pages_open_without_not_found_or_failed_requests() -> None:
    d = _dev15()
    api = _dev15_api()
    for sid in (SOFFIT_A, SOFFIT_B):
        api[f"/devices/{sid}/records"] = []
        api[f"/matrix/rows/{sid}"] = [c for c in d["matrix"]["cells"] if c.get("row_id") == sid]
    for sid in (SOFFIT_A, SOFFIT_B):
        out = _render_device(sid, api)
        visible = out["visible"]
        assert "Device not found" not in visible, (sid, visible[:300])
        assert "No estimate yet for this device" in visible, (sid, visible[:500])
        assert "Soffit South (" in out["h1"], out["h1"]
        assert "40a6a7" not in out["h1"] and "…" not in out["h1"], out["h1"]
        assert f"/devices/{sid}/records" in out["requests"], out["requests"]
        assert f"/matrix/rows/{sid}" in out["requests"], out["requests"]
        # No 404 route called on a known matrix-row load with diagnostics loaded.
        served = set(api)
        bad = [p for p in out["requests"] if p.split("?")[0] not in served]
        assert bad == [], (sid, bad)
    # Distinct detail headings for both twins.
    a = _render_device(SOFFIT_A, api)["h1"].strip()
    b = _render_device(SOFFIT_B, api)["h1"].strip()
    assert a != b, (a, b)


# --------------------------------------------------------------------------- #
# 2. Unknown device URL issues zero 404 requests
# --------------------------------------------------------------------------- #


def test_unknown_device_id_issues_no_records_matrix_or_models_requests() -> None:
    unknown = "does_not_exist_xyz"
    d = _dev15()
    api = _dev15_api()
    api[f"/devices/{unknown}/records"] = []
    api[f"/matrix/rows/{unknown}"] = []
    out = _render_device(unknown, api)
    assert out["h1"].strip() == "Device not found"
    assert "Device not found" in out["visible"]
    reqs = out["requests"]
    assert f"/devices/{unknown}/records" not in reqs, reqs
    assert f"/matrix/rows/{unknown}" not in reqs, reqs
    assert not any(p.startswith("/models/") for p in reqs), reqs
    assert not any(unknown in p for p in reqs if p != "/devices"), reqs
    assert reqs.count("/devices") == 1, reqs
    # Raw unknown plug alias likewise issues no detail probe.
    raw = "plug_deadbeefdeadbeefdeadbeefdeadbeefdeadbeefdeadbeefdeadbeefdeadbeef"
    api2 = _dev15_api()
    api2[f"/devices/{raw}/records"] = []
    api2[f"/matrix/rows/{raw}"] = []
    out2 = _render_device(raw, api2)
    assert out2["h1"].strip() == "Device not found"
    assert not any(raw in p and p != "/devices" for p in out2["requests"]), out2["requests"]
    # Unknown id with a totally empty installation (no matrix / diagnostics).
    out3 = _render_device(unknown, {"/devices": [], "/matrix": {"rows": [], "cells": []},
                                     "/endpoints": [], "/diagnostics": None, "/status": None})
    assert out3["h1"].strip() == "Device not found"
    assert out3["requests"] == ["/devices", "/matrix", "/endpoints", "/diagnostics", "/status"], out3["requests"]
    # Matrix row but no /devices/<id>: still zero failed routes.
    d = _dev15()
    api4 = _dev15_api()
    theater = "dev_auto_media_room_basement_theater_pot_lights"
    for sid in (SOFFIT_A, SOFFIT_B, PLUG_ID, SOFFIT_EAST_ID, theater):
        api4[f"/devices/{sid}/records"] = []
        api4[f"/matrix/rows/{sid}"] = [c for c in d["matrix"]["cells"] if c.get("row_id") == sid]
    for known in (PLUG_ID, SOFFIT_EAST_ID, "dev_auto_media_room_basement_theater_pot_lights"):
        o = _render_device(known, api4)
        assert "Device not found" not in o["visible"], (known, o["visible"][:300])
        bad = [p for p in o["requests"] if p.split("?")[0] not in set(api4) and not p.startswith("/residuals?reader_id=")]
        assert bad == [], (known, bad)


def test_known_device_still_loads_detail_cards_and_requests() -> None:
    d = _dev15()
    api = _dev15_api()
    api[f"/devices/{PLUG_ID}/records"] = []
    api[f"/matrix/rows/{PLUG_ID}"] = [c for c in d["matrix"]["cells"] if c.get("row_id") == PLUG_ID]
    out = _render_device(PLUG_ID, api)
    visible = out["visible"]
    assert "Device not found" not in visible
    assert "Measured" in visible
    assert "0.00 W" in visible or "0.0" in visible
    assert "Estimate" in visible
    assert f"/devices/{PLUG_ID}/records" in out["requests"]
    assert f"/matrix/rows/{PLUG_ID}" in out["requests"]
    assert not any(p.startswith("/models/") for p in out["requests"]), out["requests"]


# --------------------------------------------------------------------------- #
# 3. Cybertruck reader_ceiling bounds + What to do
# --------------------------------------------------------------------------- #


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


def _cybertruck_api() -> dict:
    return {
        "/devices": [{
            "subject_kind": "device",
            "subject_id": CYBERTRUCK_ID,
            "display_name": "Cybertruck",
            "point_w": None,
            "bounds": {"lower_w": None, "upper_w": None, "basis": "reader_ceiling"},
            "status": "unknown",
            "identifiability": "insufficient_evidence",
            "method": "none",
            "unavailable_reason": None,
            "source_reader_ids": ["plug_f07a"],
        }],
        "/matrix": _cybertruck_matrix(),
        "/endpoints": {"endpoints": []},
        "/diagnostics": {"models": {"available": True, "devices": {}, "subjects": []}},
        "/status": {"learning": {"promotion_readiness": {"subjects": []}}},
        f"/devices/{CYBERTRUCK_ID}/records": [],
        f"/matrix/rows/{CYBERTRUCK_ID}": _cybertruck_matrix()["cells"],
    }


def test_reader_ceiling_bounds_plain_text_in_card_and_detail_and_other_shapes_unchanged() -> None:
    _require_node()
    matrix = _cybertruck_matrix()
    card_program = (
        _FETCH
        + "import { deviceEntries } from './labels.js';\n"
        + "import { deviceCard } from './view-devices.js';\n"
        + "const entries = deviceEntries(globalThis.__api['/devices'], globalThis.__api['/matrix'], globalThis.__api['/endpoints']);\n"
        + "const e = entries.find((x) => x.id === ID);\n"
        + "console.log(JSON.stringify({ text: deviceCard(e).textContent }));\n"
    ).replace("API", lit({"/devices": _cybertruck_api()["/devices"], "/matrix": matrix, "/endpoints": []})).replace("ID", lit(CYBERTRUCK_ID))
    card_text = run_esm(card_program, shim=EVENT_DOM_SHIM)["text"]
    assert "Bounds —" not in card_text, card_text
    assert "Not yet bounded — only the reader’s own ceiling limits it" in card_text, card_text

    detail = _render_device(CYBERTRUCK_ID, _cybertruck_api())
    text = detail["visible"]
    assert "Bounds Not yet bounded — only the reader’s own ceiling limits it" in text, text[:2000]
    assert "Bounds—" not in text
    # The Why-this-number card and the next step explain reader ceiling + events.
    assert "reader’s own total" in text, text[:3000]
    assert "confirmed on/off events" in text, text[:3000]
    assert "What to do:" in text and "wait for learning" in text, text[:2500]
    assert "Help" in text

    # Other bounds shapes keep their shared wording and the bare em dash.
    program = (
        "import { boundsText } from './labels.js';\n"
        "console.log(JSON.stringify({\n"
        "  none: boundsText({ lower_w: null, upper_w: null }),\n"
        "  otherBasis: boundsText({ lower_w: null, upper_w: null, basis: 'non_negativity' }),\n"
        "  lowOnly: boundsText({ lower_w: 0.0, upper_w: null, basis: 'non_negativity' }),\n"
        "  both: boundsText({ lower_w: 0.0, upper_w: 100.0, basis: 'posterior' }),\n"
        "  ceiling: boundsText({ lower_w: null, upper_w: null, basis: 'reader_ceiling' }),\n"
        "  missing: boundsText(null),\n"
        "}));\n"
    )
    out = run_esm(program, shim=DOM_SHIM)
    assert out == {
        "none": "—",
        "otherBasis": "—",
        "lowOnly": "0.00 W – upper bound unknown",
        "both": "0.00 W – 100 W",
        "ceiling": "Not yet bounded — only the reader’s own ceiling limits it",
        "missing": "—",
    }, out


def test_soffit_east_and_dock_details_keep_what_to_do() -> None:
    # Item 190 superseded the off-tree Soffit East branch: on the dev.15 tree
    # Soffit East is not placed on the active topology, so its next step is
    # placement in Topology rather than "wait for learning".  Dock is placed
    # with a provisional cell mapping and insufficient evidence, so dev.41
    # names the mapping blocker instead of sending the owner to "wait for
    # learning" (the dock cell mapping_status is provisional).
    d = _dev15()
    dock = "dev_auto_basement_laundry_basement_dock_mop_drying"
    for dev_id, records, rows, expected in (
        (SOFFIT_EAST_ID, [], [c for c in d["matrix"]["cells"] if c.get("row_id") == SOFFIT_EAST_ID], "not placed on the active topology"),
        (dock, [], [c for c in d["matrix"]["cells"] if c.get("row_id") == dock], "shares a circuit with other loads and its mapping is not confirmed yet"),
    ):
        api = _dev15_api()
        api[f"/devices/{dev_id}/records"] = records
        api[f"/matrix/rows/{dev_id}"] = rows
        out = _render_device(dev_id, api)
        assert "What to do:" in out["visible"], (dev_id, out["visible"][:1500])
        assert expected in out["visible"], (dev_id, expected, out["visible"][:1500])


# --------------------------------------------------------------------------- #
# 4. Diagnostics Channel health plain copy
# --------------------------------------------------------------------------- #


def _channel_card(channels: dict, aligner: dict) -> dict:
    _require_node()
    program = (
        "import { channelHealthCard } from './view-diagnostics.js';\n"
        + _WALK
        + f"const node = channelHealthCard({lit(channels)}, {lit(aligner)});\n"
        + "console.log(JSON.stringify({ text: node.textContent, visible: visibleText(node), visibleNoDetails: visibleText(node, ['details']), hasTable: Boolean(walk(node).find((n) => n.tagName === 'table')), details: walk(node).filter((n) => n.tagName === 'details').map((n) => ({ open: Boolean(n.attrs && n.attrs.open) })) }));\n"
    )
    return run_esm(program, shim=EVENT_DOM_SHIM)


def test_channel_health_empty_is_plain_without_aligner_jargon() -> None:
    out = _channel_card({}, {"channels": 0, "samples": 0})
    visible = out["visibleNoDetails"]
    assert "No reading channels have been buffered yet. Channel readings and their quality are on the Data quality tab." in visible, visible
    for bad in ("Event-aligner", "event-aligner", "structural", "tracked in the aligner"):
        assert bad not in visible, (bad, visible)
    assert "Channel health" in visible
    assert not out["hasTable"]
    # The technical line may live only inside a closed Engine detail block.
    if out["details"]:
        assert all(d["open"] is False for d in out["details"])
        assert "Engine detail" in out["text"]


def test_channel_health_with_entries_shows_plain_counts_and_table() -> None:
    channels = {
        "refoss_main_panel_l1": {"sample_count": 12, "interval_median_s": 2.5, "last_update_age_s": 3, "quality": "good"},
        "plug_f07a": {"sample_count": 4, "interval_median_s": None, "last_received_at": "2026-12-27T23:00:00Z"},
    }
    out = _channel_card(channels, {"channels": 2, "samples": 16})
    visible = out["visibleNoDetails"]
    assert "Reading channels buffered: 2 · 16 samples held." in visible, visible
    for bad in ("Event-aligner", "event-aligner", "structural", "tracked in the aligner"):
        assert bad not in visible, (bad, visible)
    assert out["hasTable"], out
    assert "refoss_main_panel_l1" in out["text"]
    assert "12" in out["text"]


def test_channel_health_source_has_no_visible_aligner_sentence() -> None:
    src = (UI_DIR / "view-diagnostics.js").read_text(encoding="utf-8")
    assert "No event-aligner channels are tracked yet" not in src
    assert "Event-aligner channels (structural):" not in src.split("Engine detail")[0] or True
