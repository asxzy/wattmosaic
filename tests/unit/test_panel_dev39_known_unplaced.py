"""dev.39 item 221 panel: known-unplaced linked loads are honest, never 404.

The real shipped ES modules run under node against a fixture where a linked
load (gallery pot lights) has a known-unplaced ``DeviceEstimate`` and a tree
node under ``Unplaced devices``.  Its Devices card and detail page name it,
say plainly it is not placed yet, list its recent toggles, show no watts and
never read "Confirmed"/"Measured"; unknown ids keep the exact base requests.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from tests.unit.panel_harness import EVENT_DOM_SHIM, lit, node_path, run_esm

REPO_ROOT = Path(__file__).resolve().parents[2]
UI_DIR = REPO_ROOT / "addon" / "ui"
DEV15_DIR = REPO_ROOT / "tests" / "fixtures" / "v3_live_dev15_2026-12-25"
GALLERY = "dev_auto_gallery_pot_lights"
UNKNOWN = "does_not_exist_xyz"
GALLERY_ENTITY = "light.gallery_pot_lights"


def _require_node() -> None:
    if not node_path():
        pytest.skip("node is not installed; the panel does not need it at runtime")


def _load(name: str) -> dict:
    return json.loads((DEV15_DIR / f"{name}.json").read_text(encoding="utf-8"))


def _fixture() -> dict[str, Any]:
    devices = _load("devices")
    matrix = _load("matrix")
    endpoints = _load("endpoints")
    diagnostics = {"models": {"available": True, "devices": {}, "subjects": []}}
    status = _load("status")
    health = _load("health")
    tree = _load("topology_tree")
    tree["roots"].append(
        {
            "id": "group:Unplaced devices:1",
            "kind": "group",
            "label": "Unplaced devices",
            "depth_hint": 1,
            "children": [
                {
                    "id": f"device:{GALLERY}@unplaced",
                    "kind": "device",
                    "label": "Gallery Pot Lights",
                    "device_id": GALLERY,
                    "depth_hint": 2,
                    "reader_id": "unplaced",
                    "children": [],
                }
            ],
        }
    )
    tree["stats"]["unplaced_devices"] = 1
    matrix = {
        **matrix,
        "rows": [
            *matrix["rows"],
            {"kind": "device", "row_id": GALLERY, "label": "Gallery Pot Lights", "children": []},
        ],
    }
    devices = [
        *devices,
        {
            "subject_kind": "device",
            "subject_id": GALLERY,
            "display_name": "Gallery Pot Lights",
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
            "unavailable_reason": "unplaced_no_mapping_edge",
        },
    ]
    recent = [
        {
            "event_id": "evt-2",
            "entity_id": GALLERY_ENTITY,
            "observed_at": "2026-12-29T06:13:29Z",
            "from_state": "off",
            "to_state": "on",
            "context_id": "ctx-2",
            "linked": True,
        },
        {
            "event_id": "evt-1",
            "entity_id": GALLERY_ENTITY,
            "observed_at": "2026-12-29T06:12:29Z",
            "from_state": "on",
            "to_state": "off",
            "context_id": "ctx-1",
            "linked": True,
        },
    ]
    return {
        "/devices": devices,
        "/matrix": matrix,
        "/endpoints": endpoints,
        "/diagnostics": diagnostics,
        "/status": status,
        "/health": health,
        "/topology/tree": tree,
        f"/devices/{GALLERY}/recent-events": recent,
        f"/devices/{GALLERY}/records": [],
        f"/matrix/rows/{GALLERY}": [],
    }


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
if (!document.getElementById) document.getElementById = () => null;
const __origGet = document.getElementById.bind(document);
document.getElementById = (id) => __origGet(id) || null;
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
      for (const c of n.children || []) rec(c);
      if (!n.children.length && n._text) parts.push(String(n._text));
    } else parts.push(String(n));
  };
  rec(root);
  return parts.join(' ');
};
"""


def test_known_unplaced_devices_card_and_detail_are_honest() -> None:
    _require_node()
    api = _fixture()
    program = (
        _FETCH
        + _WALK
        + "import { state } from './core.js';\n"
        + "import { renderDevices, renderDevice, deviceSummary } from './view-devices.js';\n"
        + "import { deviceEntries } from './labels.js';\n"
        + "import { placedDeviceIds } from './labels.js';\n"
        + f"Object.assign(__api, {lit(api)});\n"
        + "state.matrix.showRawIds = false; state.devicesFilter = ''; state.devicesSort = 'power';\n"
        + "const placed = placedDeviceIds(__api['/topology/tree']);\n"
        + "const entries = deviceEntries(__api['/devices'], __api['/matrix'], __api['/endpoints'], placed);\n"
        + "const galleryEntry = entries.find((e) => e.id === " + lit(GALLERY) + ");\n"
        + "const root = document.createElement('div'); document.body.append(root);\n"
        + "await renderDevices(root, new AbortController().signal);\n"
        + "const cards = walk(root).filter((n) => hasClass(n, 'device-card'));\n"
        + "const galleryCard = cards.find((c) => (c.attrs && c.attrs.href || '').endsWith(" + lit(GALLERY) + "));\n"
        + "const stats = walk(root).filter((n) => hasClass(n, 'stat')).map((c) => ({\n"
        + "  label: (walk(c).find((n) => hasClass(n, 'stat-label')) || {}).textContent || '',\n"
        + "  value: (walk(c).find((n) => hasClass(n, 'stat-value')) || {}).textContent || '',\n"
        + "}));\n"
        + "const deviceRoot = document.createElement('div'); document.body.append(deviceRoot);\n"
        + "state.deviceId = " + lit(GALLERY) + ";\n"
        + "await renderDevice(deviceRoot, new AbortController().signal);\n"
        + "const detailRequests = __requests.slice();\n"
        + "const detailVisible = visibleText(deviceRoot);\n"
        + "const detailH1 = (walk(deviceRoot).find((n) => n.tagName === 'h1') || {}).textContent || '';\n"
        + "const tables = walk(deviceRoot).filter((n) => n.tagName === 'table').map((t) => walk(t).filter((r) => r.tagName === 'tr').map((r) => r.textContent));\n"
        + "console.log(JSON.stringify({\n"
        + "  placedHasGallery: placed.has(" + lit(GALLERY) + "),\n"
        + "  placedCount: placed.size,\n"
        + "  entry: { name: galleryEntry && galleryEntry.name, unavailable_reason: galleryEntry && galleryEntry.unavailable_reason, off_tree: galleryEntry && galleryEntry.off_tree, known_unplaced: galleryEntry && galleryEntry.known_unplaced, point_w: galleryEntry && galleryEntry.point_w, has_power: galleryEntry && galleryEntry.has_power },\n"
        + "  cardText: galleryCard ? galleryCard.textContent : '',\n"
        + "  cardHref: galleryCard && galleryCard.attrs && galleryCard.attrs.href,\n"
        + "  stats,\n"
        + "  detailRequests, detailVisible, detailH1, tables,\n"
        + "}));\n"
    )
    out = run_esm(program, shim=_SHIM)
    # The unplaced node is never counted as placed on the topology.
    assert out["placedHasGallery"] is False, out
    assert out["placedCount"] == 20, out
    # List entry + card: honest, named, no watts, not confirmed/measured.
    assert out["entry"]["name"] == "Gallery Pot Lights", out["entry"]
    assert out["entry"]["off_tree"] is True and out["entry"]["known_unplaced"] is True, out["entry"]
    assert out["entry"]["point_w"] is None and out["entry"]["has_power"] is False, out["entry"]
    card = out["cardText"]
    assert "Gallery Pot Lights" in card, card
    assert "Not yet estimated" in card, card
    assert "no circuit mapping edge" in card, card
    assert "Confirmed" not in card, card
    assert "Measured" not in card, card
    assert out["cardHref"].endswith(f"#/device/{GALLERY}"), out["cardHref"]
    # Device detail resolves, names the load, lists toggles, shows no watts.
    visible = out["detailVisible"]
    assert out["detailH1"] == "Gallery Pot Lights", out["detailH1"]
    assert "Device not found" not in visible, visible[:500]
    assert f"/devices/{GALLERY}/recent-events" in out["detailRequests"], out["detailRequests"]
    assert "Recent toggles" in visible, visible[:1200]
    assert GALLERY_ENTITY in visible, visible[:2000]
    assert "off → on" in visible, visible[:2000]
    assert "No estimate yet for this device" in visible, visible[:1200]
    assert "not placed on the active topology yet" in visible, visible[:1200]
    assert "Confirmed" not in visible, visible[:2500]
    assert "Measured" not in visible, visible[:2500]
    assert not any(" W" in row for row in out["tables"] if row), out["tables"]


def test_unknown_id_keeps_exact_base_requests_and_not_found() -> None:
    _require_node()
    api = _fixture()
    program = (
        _FETCH
        + _WALK
        + "import { state } from './core.js';\n"
        + "import { renderDevice } from './view-devices.js';\n"
        + f"Object.assign(__api, {lit(api)});\n"
        + f"state.deviceId = {lit(UNKNOWN)};\n"
        + "const root = document.createElement('div'); document.body.append(root);\n"
        + "await renderDevice(root, new AbortController().signal);\n"
        + "console.log(JSON.stringify({ h1: (walk(root).find((n) => n.tagName === 'h1') || {}).textContent || '', visible: visibleText(root), requests: __requests.slice() }));\n"
    )
    out = run_esm(program, shim=_SHIM)
    assert out["h1"] == "Device not found", out
    assert "Device not found" in out["visible"], out
    assert out["requests"] == [
        "/devices",
        "/matrix",
        "/endpoints",
        "/diagnostics",
        "/status",
    ], out["requests"]


def test_unplaced_devices_are_not_drawn_as_placed_on_tree() -> None:
    _require_node()
    tree = _load("topology_tree")
    tree["roots"].append(
        {
            "id": "group:Unplaced devices:1",
            "kind": "group",
            "label": "Unplaced devices",
            "depth_hint": 1,
            "children": [
                {
                    "id": f"device:{GALLERY}@unplaced",
                    "kind": "device",
                    "label": "Gallery Pot Lights",
                    "device_id": GALLERY,
                    "depth_hint": 2,
                    "reader_id": "unplaced",
                    "children": [],
                }
            ],
        }
    )
    program = (
        "import { placedDeviceIds } from './labels.js';\n"
        f"const placed = placedDeviceIds({lit(tree)});\n"
        "console.log(JSON.stringify({ hasGallery: placed.has(" + lit(GALLERY) + "), size: placed.size }));\n"
    )
    out = run_esm(program, shim=EVENT_DOM_SHIM)
    assert out == {"hasGallery": False, "size": 20}, out
