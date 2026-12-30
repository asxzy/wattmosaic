"""dev.41 item 229 panel: Devices counts and copy reconcile with the full API list.

The API now lists all 38 loads (1 measured + 19 placed but not yet estimated +
18 known-unplaced).  The Devices summary says ``38 loads · 20 placed · 18
unplaced`` and the "Not yet estimated" hint splits 19 placed loads awaiting an
estimate from 18 not placed loads, so no numbers contradict.  Placed loads
without an estimate never read "not placed" / "no circuit mapping edge", the
zero-cell placed rows no longer say "Not placed on a circuit yet", unplaced
rows keep their honest copy, raw ids stay hidden by default and an unknown id
keeps the exact five base requests.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

import pytest

from tests.unit.panel_harness import EVENT_DOM_SHIM, lit, node_path, run_esm

REPO_ROOT = Path(__file__).resolve().parents[2]
DEV15_DIR = REPO_ROOT / "tests" / "fixtures" / "v3_live_dev15_2026-12-25"
PLUG = "pd_from_ha_2b1a8126a74b6d8e4baab1d4ac93c8bf"
DOCK = "dev_auto_basement_laundry_basement_dock_mop_drying"
TOILET = "dev_auto_basement_bathroom_basement_bathroom_toilet_pot_lights"
HUMIDIFIER = "dev_auto_main_floor_humidifier_running"  # placed, zero matrix cells
UNPLACED = "dev_auto_exterior_soffit_east"
UNKNOWN = "does_not_exist_xyz"


def _require_node() -> None:
    if not node_path():
        pytest.skip("node is not installed; the panel does not need it at runtime")


def _load(name: str) -> dict:
    return json.loads((DEV15_DIR / f"{name}.json").read_text(encoding="utf-8"))


def _walk(nodes: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    stack = list(nodes or [])
    while stack:
        node = stack.pop()
        out.append(node)
        stack.extend(node.get("children") or [])
    return out


def _estimate(subject_id: str, label: str, unavailable_reason: str) -> dict[str, Any]:
    return {
        "subject_kind": "device",
        "subject_id": subject_id,
        "display_name": label,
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
        "unavailable_reason": unavailable_reason,
    }


def _fixture() -> dict[str, Any]:
    matrix = copy.deepcopy(_load("matrix"))
    tree = copy.deepcopy(_load("topology_tree"))
    endpoints = _load("endpoints")
    diagnostics = {"models": {"available": True, "devices": {}, "subjects": []}}
    status = _load("status")
    health = _load("health")
    snapshot = _load("snapshot")

    placed_nodes = [
        n for n in _walk(tree["roots"]) if n.get("kind") == "device" and n.get("reader_id") != "unplaced"
    ]
    placed = {str(n["device_id"]) for n in placed_nodes}
    assert len(placed) == 20
    labels: dict[str, str] = {}
    row_ids: list[str] = []
    for node in _walk(matrix["rows"]):
        if node.get("kind") == "device":
            rid = str(node["row_id"])
            row_ids.append(rid)
            labels[rid] = str(node.get("label") or rid)
    assert len(row_ids) == 38
    unplaced_ids = [rid for rid in row_ids if rid not in placed]
    assert len(unplaced_ids) == 18

    # Mirror the live dev.40/dev.41 API: the tree lists the 18 unplaced loads
    # under "Unplaced devices", and /devices lists one row per known load:
    # 1 measured + 19 placed-not-yet-estimated + 18 unplaced.
    unplaced_group = {
        "id": "group:Unplaced devices:1",
        "kind": "group",
        "label": "Unplaced devices",
        "depth_hint": 1,
        "children": [
            {
                "id": f"device:{rid}@unplaced",
                "kind": "device",
                "label": labels[rid],
                "device_id": rid,
                "depth_hint": 2,
                "reader_id": "unplaced",
                "children": [],
            }
            for rid in sorted(unplaced_ids)
        ],
    }
    tree["roots"].append(unplaced_group)
    tree["stats"]["unplaced_devices"] = 18
    tree["stats"]["devices"] = 20

    measured = next(d for d in _load("devices") if d["subject_id"] == PLUG)
    devices = [measured]
    for rid in row_ids:
        if rid == PLUG:
            continue
        reason = "not_yet_estimated" if rid in placed else "unplaced_no_mapping_edge"
        devices.append(_estimate(rid, labels[rid], reason))
    assert len(devices) == 38

    def within(rid: str) -> list[dict[str, Any]]:
        return [c for c in matrix["cells"] if c.get("row_id") == rid]

    assert len(within(TOILET)) > 0
    assert len(within(HUMIDIFIER)) == 0
    assert len(within(UNPLACED)) > 0

    api: dict[str, Any] = {
        "/devices": devices,
        "/matrix": matrix,
        "/endpoints": endpoints,
        "/diagnostics": diagnostics,
        "/status": status,
        "/health": health,
        "/snapshot": snapshot,
        "/topology/tree": tree,
        f"/devices/{PLUG}/records": [],
        f"/devices/{DOCK}/records": [],
        f"/devices/{TOILET}/records": [],
        f"/devices/{HUMIDIFIER}/records": [],
        f"/devices/{UNPLACED}/records": [],
        f"/matrix/rows/{PLUG}": within(PLUG),
        f"/matrix/rows/{DOCK}": within(DOCK),
        f"/matrix/rows/{TOILET}": within(TOILET),
        f"/matrix/rows/{HUMIDIFIER}": within(HUMIDIFIER),
        f"/matrix/rows/{UNPLACED}": within(UNPLACED),
    }
    return api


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


def test_devices_summary_and_cards_reconcile_with_full_api_list() -> None:
    _require_node()
    api = _fixture()
    program = (
        _FETCH
        + _WALK
        + "import { state } from './core.js';\n"
        + "import { renderDevices } from './view-devices.js';\n"
        + f"Object.assign(__api, {lit(api)});\n"
        + "state.matrix.showRawIds = false; state.devicesFilter = ''; state.devicesSort = 'power';\n"
        + "const root = document.createElement('div'); document.body.append(root);\n"
        + "await renderDevices(root, new AbortController().signal);\n"
        + "const cards = walk(root).filter((n) => hasClass(n, 'device-card'));\n"
        + "const stats = walk(root).filter((n) => hasClass(n, 'stat')).map((c) => ({\n"
        + "  label: (walk(c).find((n) => hasClass(n, 'stat-label')) || {}).textContent || '',\n"
        + "  value: (walk(c).find((n) => hasClass(n, 'stat-value')) || {}).textContent || '',\n"
        + "  hint: (walk(c).find((n) => hasClass(n, 'stat-hint')) || {}).textContent || '',\n"
        + "}));\n"
        + "const byHref = {};\n"
        + "for (const c of cards) byHref[String((c.attrs && c.attrs.href) || '').split('#/device/')[1] || ''] = {\n"
        + "  text: c.textContent,\n"
        + "  offTree: hasClass(c, 'device-card-off-tree'),\n"
        + "};\n"
        + "const visible = visibleText(root);\n"
        + "const rawIds = walk(root).filter((n) => hasClass(n, 'raw-id'));\n"
        + "console.log(JSON.stringify({\n"
        + "  cardCount: cards.length,\n"
        + "  stats,\n"
        + "  visible,\n"
        + "  rawIdCount: rawIds.length,\n"
        + "  rawIdsAllHidden: rawIds.every((n) => n.hidden === true),\n"
        + "  cards: byHref,\n"
        + "}));\n"
    )
    out = run_esm(program, shim=_SHIM)
    stats = {s["label"]: s for s in out["stats"]}

    # All 38 rows are listed and the summary numbers reconcile with the API.
    assert out["cardCount"] == 38, out["cardCount"]
    devices = stats["Devices"]
    assert devices["value"] == "38", devices
    assert devices["hint"] == "38 loads · 20 placed · 18 unplaced", devices
    assert "20 of 38" not in out["visible"], out["visible"][:800]
    assert stats["Direct measured"]["value"] == "1", stats["Direct measured"]
    pending = stats["Not yet estimated"]
    assert pending["value"] == "37", pending
    assert "A learned model can exist before a device has a number." in pending["hint"], pending
    assert "19 placed loads await an estimate" in pending["hint"], pending
    assert "18 are not placed yet" in pending["hint"], pending
    # raw ids stay hidden by default (absent or hidden).
    assert out["rawIdsAllHidden"] is True, out["rawIdCount"]
    for raw in (PLUG, TOILET, DOCK, HUMIDIFIER, UNPLACED):
        assert raw not in out["visible"], raw

    # Placed loads without an estimate are never called "not placed".
    for rid in (TOILET, DOCK, HUMIDIFIER):
        card = out["cards"][rid]
        assert card["offTree"] is False, (rid, card["text"])
        text = card["text"]
        assert "Not yet estimated" in text, text
        assert "placed on the active topology" in text, text
        assert "has not published a power estimate" in text, text
        assert "Not placed on the active topology yet" not in text, text
        assert "Not placed on a circuit yet" not in text, text
        assert "not placed on a circuit yet" not in text.lower(), text
        assert "no active mapping edge" not in text, text
        assert "no circuit mapping edge" not in text, text
        assert "What to do:" in text, text
        assert "confirm placements in devices" not in text.lower(), text
        assert "matrix cell has no matched reader" not in text.lower(), text
    # A placed row with zero matrix cells does not claim it is not placed.
    # Dev.41 item 4: a placed load with no cell yet is assigned to a circuit.
    humid = out["cards"][HUMIDIFIER]["text"]
    assert "Assigned to a circuit — no matrix cell yet" in humid, humid
    assert "Not placed" not in humid, humid

    # Known-unplaced rows keep their honest off-tree copy.
    unplaced = out["cards"][UNPLACED]
    assert unplaced["offTree"] is True, unplaced
    assert "Not placed on the active topology yet" in unplaced["text"], unplaced["text"]
    assert "no circuit mapping edge" in unplaced["text"], unplaced["text"]


def _render_detail(api: dict[str, Any], device_id: str) -> dict[str, Any]:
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
        + "console.log(JSON.stringify({\n"
        + "  h1: (walk(root).find((n) => n.tagName === 'h1') || {}).textContent || '',\n"
        + "  visible: visibleText(root),\n"
        + "  requests: __requests.slice(),\n"
        + "}));\n"
    )
    return run_esm(program, shim=_SHIM)


def test_placed_not_yet_estimated_detail_is_honest_and_not_off_tree() -> None:
    _require_node()
    api = _fixture()
    for rid in (TOILET, DOCK, HUMIDIFIER):
        out = _render_detail(api, rid)
        visible = out["visible"]
        assert out["h1"] != "Device not found", (rid, out["h1"])
        assert "Device not found" not in visible, visible[:600]
        assert "Placement: this load is in the active topology." in visible, visible[:1200]
        assert "placed on the active topology" in visible, visible[:1600]
        assert "has not published a power estimate" in visible, visible[:1600]
        assert "not placed on the active topology" not in visible, visible[:1600]
        assert "not placed on a circuit" not in visible.lower(), visible[:1600]
        assert "no active mapping edge" not in visible, visible[:1600]
        assert "no circuit mapping edge" not in visible, visible[:1600]
        assert "What to do:" in visible, visible[:1600]
        assert "confirm placements in devices" not in visible.lower(), visible[:1600]
        assert rid not in visible, visible[:1600]
        assert f"/devices/{rid}/records" in out["requests"], out["requests"]
        assert f"/matrix/rows/{rid}" in out["requests"], out["requests"]
        assert "/topology/tree" in out["requests"], out["requests"]
        # The placed load is not treated as known-unplaced (no recent-events probe).
        assert f"/devices/{rid}/recent-events" not in out["requests"], out["requests"]


def test_unplaced_detail_keeps_its_known_unplaced_copy() -> None:
    _require_node()
    api = _fixture()
    out = _render_detail(api, UNPLACED)
    visible = out["visible"]
    assert out["h1"] != "Device not found", out["h1"]
    assert "No estimate yet for this device" in visible, visible[:1200]
    assert "not placed on the active topology yet" in visible, visible[:1600]
    assert f"/devices/{UNPLACED}/recent-events" in out["requests"], out["requests"]


def test_unknown_id_keeps_exact_five_base_requests() -> None:
    _require_node()
    api = _fixture()
    out = _render_detail(api, UNKNOWN)
    assert out["h1"] == "Device not found", out
    assert out["requests"] == [
        "/devices",
        "/matrix",
        "/endpoints",
        "/diagnostics",
        "/status",
    ], out["requests"]


def test_overview_all_devices_count_stays_placement_aware_with_full_api_list() -> None:
    _require_node()
    api = _fixture()
    program = (
        _WALK
        + "import { overviewDevices } from './view-overview.js';\n"
        + "import { placedDeviceIds } from './labels.js';\n"
        + f"const devices = {lit(api['/devices'])};\n"
        + f"const matrix = {lit(api['/matrix'])};\n"
        + f"const tree = {lit(api['/topology/tree'])};\n"
        + "const snapshot = {};\n"
        + "const placed = placedDeviceIds(tree);\n"
        + "const withTree = overviewDevices(devices, snapshot, matrix, null, placed);\n"
        + "const noTree = overviewDevices(devices, snapshot, matrix);\n"
        + "console.log(JSON.stringify({ withTree: withTree.textContent, noTree: noTree.textContent, placed: placed.size }));\n"
    )
    out = run_esm(program, shim=_SHIM)
    assert out["placed"] == 20, out
    assert "All devices (38)" in out["withTree"], out["withTree"][:800]
    assert "20 placed · 18 unplaced" in out["withTree"], out["withTree"][:800]
    assert "All devices (38)" in out["noTree"], out["noTree"][:800]
