"""The Topology tab renders from the contract 3.0 routes.

Regression: the tab fetched the legacy ``GET /topology`` (removed at the 3.0
cutover, 404), treated the 404 as "No topology configured" and rendered nothing
else, so a fresh install with 46 measurement endpoints showed an empty tab.

These tests drive the real ``renderTopology`` under node with a stubbed
``fetch`` that serves only 3.0 payloads, and pin:

* an empty 3.0 topology (endpoints, no edges) renders the endpoints and a
  "Topology is still being learned from events" state (ADR-0043), never
  "No topology configured";
* "No topology configured" appears only when ``/health`` says
  ``details.topology.configured`` is false (no measurement endpoint);
* status is "structural" iff an edge is STRUCTURAL or pinned, else "candidate";
* the hierarchy fallback nests by confirmed CONTAINS edges only;
* rendering never writes and never requests a removed legacy route.
"""

from __future__ import annotations

import pytest

from tests.unit.panel_harness import EVENT_DOM_SHIM, lit, node_path, run_esm

T0 = "2026-01-01T00:00:00+00:00"


def _require_node() -> None:
    if not node_path():
        pytest.skip("node is not installed; the panel does not need it at runtime")


def _endpoint(endpoint_id: str, name: str, *, scope: str = "circuit") -> dict:
    return {
        "endpoint_id": endpoint_id,
        "kind": "ct",
        "entity_id": f"sensor.{endpoint_id}_power",
        "energy_entity_id": None,
        "display_name": name,
        "scope": scope,
        "scope_status": "candidate",
        "scope_subject_id": None,
        "panel_id": None,
        "enabled": True,
        "created_at": T0,
        "revisions": [
            {
                "endpoint_id": endpoint_id,
                "revision": 1,
                "valid_from": T0,
                "phase": "l1",
                "polarity": "normal",
                "multiplier": 1.0,
                "calibration_version": "discovery",
                "measurement_type": "instantaneous",
                "declared_by": "discovery",
            }
        ],
    }


def _edge(edge_id: str, parent: str, child: str, lifecycle: str, *, pinned: bool = False) -> dict:
    return {
        "edge_id": edge_id,
        "relation": "contains",
        "source_endpoint_id": parent,
        "target_endpoint_id": child,
        "lifecycle": lifecycle,
        "declared_by": "inference",
        "beta": 1.0,
        "beta_basis": "unity",
        "evidence": {},
        "valid_from": T0,
        "valid_until": None,
        "pinned": pinned,
    }


ENDPOINTS = [
    _endpoint("ct_feed", "Main feed", scope="panel_feed"),
    _endpoint("ct_sub", "Sub panel"),
    _endpoint("ct_oven", "Oven"),
]

#: The engine's /topology/tree for a topology with no edges: one
#: "Unassigned measurements" group holding every reader.
EMPTY_TREE = {
    "version": 2,
    "status": "confirmed",
    "generated_at": T0,
    "topology_version": "topo-1",
    "stats": {"panels": 0, "circuits": 3, "devices": 0, "unplaced_devices": 0, "unplaced_circuits": 0},
    "roots": [
        {
            "id": "group:Unassigned measurements:1",
            "kind": "group",
            "label": "Unassigned measurements",
            "reader_id": None,
            "children": [
                {"id": f"reader:{e['endpoint_id']}", "kind": "circuit", "label": e["display_name"],
                 "reader_id": e["endpoint_id"], "children": []}
                for e in ENDPOINTS
            ],
        }
    ],
    "flat": {"panels": [], "circuits": [], "devices": []},
    "notes": [],
}


def _health(configured: bool, *, endpoints: int = 3, edges: int = 0) -> dict:
    topology = (
        {"configured": True, "state": "candidate", "structural_edges": 0, "version": "topo-1",
         "endpoints": endpoints, "edges": edges, "devices": 0}
        if configured
        else {"configured": False, "reason": "no measurement endpoints configured"}
    )
    return {"status": "ok", "contract_version": "4.0.0", "details": {"topology": topology}}


def _api(*, edges: list[dict] | None = None, endpoints: list[dict] | None = None,
         configured: bool = True, tree: dict | None = EMPTY_TREE) -> dict:
    edges = edges or []
    api = {
        "/topology/v3": {"version_id": "topo-1", "version": 1, "status": "active",
                         "edges": edges, "primary_display_tree": [],
                         "discovery": {"counts": {"candidate": 0, "provisional": 0, "structural": 0, "conflicted": 0}}},
        "/endpoints": {"endpoints": ENDPOINTS if endpoints is None else endpoints},
        "/status": {"learning": {}},
        "/health": _health(configured, edges=len(edges)),
    }
    if tree is not None:
        api["/topology/tree"] = tree
    return api


_FETCH_STUB = r"""
const __requests = [];
globalThis.__api = {};
globalThis.fetch = async (url, init) => {
  const method = (init && init.method) || 'GET';
  const path = String(url).replace(/^.*\/api\/v1/, '');
  __requests.push([method, path]);
  const key = path.split('?')[0];
  if (method === 'GET' && key in globalThis.__api) {
    const body = JSON.stringify(globalThis.__api[key]);
    return { ok: true, status: 200, text: async () => body };
  }
  return { ok: false, status: 404, text: async () => '{"error":"not_found"}' };
};
Node.prototype.scrollIntoView = function () {};
Node.prototype.focus = function () {};
Node.prototype.querySelectorAll = function () { return []; };
"""


def _render(api: dict) -> dict:
    _require_node()
    program = (
        "import { renderTopology } from './view-topology.js';\n"
        "import { slots } from './slots.js';\n"
        "import { topologyLearningBanner, topologyDiscoverSlot, discoverWindowSelect } from './view-discover.js';\n"
        "Object.assign(slots, { topologyLearningBanner, topologyDiscoverSlot, discoverWindowSelect,\n"
        "  runDiscovery: () => {}, reviewTopologyEdges: () => {} });\n"
        f"globalThis.__api = {lit(api)};\n"
        "const root = document.createElement('div');\n"
        "document.body.append(root);\n"
        "const ctl = new AbortController();\n"
        "await renderTopology(root, ctl.signal);\n"
        "const layout = (document.getElementById('topology-hierarchy') || {dataset: {}}).dataset.layout || null;\n"
        "console.log(JSON.stringify({ text: root.textContent, requests: __requests, layout }));\n"
    )
    return run_esm(program, shim=EVENT_DOM_SHIM + _FETCH_STUB)


REMOVED_ROUTES = ("/topology/nesting", "/topology/confirm", "/mapping", "/confidence_tiers", "/isolation")


def _assert_only_3_0_reads(requests: list[list[str]]) -> None:
    assert all(method == "GET" for method, _ in requests), f"render wrote: {requests}"
    paths = [path.split("?")[0] for _, path in requests]
    assert "/topology" not in paths, "the legacy GET /topology was requested"
    for removed in REMOVED_ROUTES:
        assert not any(p.startswith(removed) for p in paths), (removed, paths)


def test_empty_3_0_topology_renders_endpoints_and_still_learning_state() -> None:
    result = _render(_api())
    text = result["text"]
    assert "No topology configured" not in text
    assert "Topology is still being learned from events" in text
    # The endpoints are on screen: in the hierarchy and the endpoints card.
    for name in ("Main feed", "Sub panel", "Oven"):
        assert name in text
    assert "Measurement endpoints" in text
    assert "3 total" in text
    assert "Candidate" in text  # status with no confirmed or pinned edge
    assert "No typed edges published by the topology service yet." in text
    assert result["layout"] == "tree"
    _assert_only_3_0_reads(result["requests"])
    assert {p for _, p in result["requests"]} >= {"/topology/v3", "/endpoints", "/topology/tree", "/health"}


def test_no_topology_configured_only_when_engine_has_no_endpoints() -> None:
    result = _render(_api(endpoints=[], configured=False))
    assert "No topology configured" in result["text"]
    assert "Topology is still being learned from events" not in result["text"]
    _assert_only_3_0_reads(result["requests"])


def test_health_configured_wins_over_an_empty_endpoint_list() -> None:
    """``configured`` comes from /health; endpoints failing to load is not 'unconfigured'."""
    api = _api()
    del api["/endpoints"]
    result = _render(api)
    assert "No topology configured" not in result["text"]
    assert "Endpoints unavailable" in result["text"]


def test_status_is_structural_when_an_edge_is_structural_or_pinned() -> None:
    _require_node()
    program = (
        "import { topologyStatusFromEdges } from './view-topology.js';\n"
        f"const structural = {lit([_edge('a', 'ct_feed', 'ct_sub', 'structural')])};\n"
        f"const pinned = {lit([_edge('b', 'ct_feed', 'ct_sub', 'candidate', pinned=True)])};\n"
        f"const soft = {lit([_edge('c', 'ct_feed', 'ct_sub', 'provisional'), _edge('d', 'ct_sub', 'ct_oven', 'candidate')])};\n"
        f"const rejected = {lit([dict(_edge('e', 'ct_feed', 'ct_sub', 'rejected'), valid_until=T0)])};\n"
        "console.log(JSON.stringify({\n"
        "  structural: topologyStatusFromEdges(structural),\n"
        "  pinned: topologyStatusFromEdges(pinned),\n"
        "  soft: topologyStatusFromEdges(soft),\n"
        "  rejected: topologyStatusFromEdges(rejected),\n"
        "  none: topologyStatusFromEdges([]),\n"
        "}));\n"
    )
    out = run_esm(program, shim=EVENT_DOM_SHIM)
    assert out == {
        "structural": "structural",
        "pinned": "structural",
        "soft": "candidate",
        "rejected": "candidate",
        "none": "candidate",
    }


def test_topology_model_joins_endpoints_and_contains_edges() -> None:
    _require_node()
    edges = [
        _edge("e-sub", "ct_feed", "ct_sub", "structural"),
        _edge("e-oven", "ct_sub", "ct_oven", "provisional"),
    ]
    program = (
        "import { topologyModel, legacyRoots } from './view-topology.js';\n"
        f"const m = topologyModel({{ v3: {{ version_id: 'topo-2', version: 2, edges: {lit(edges)} }},\n"
        f"  endpoints: {{ endpoints: {lit(ENDPOINTS)} }}, tree: null, health: {lit(_health(True, edges=2))} }});\n"
        "const roots = legacyRoots(m);\n"
        "const shape = (n) => ({ id: n.ct_id, kids: n.children.map(shape) });\n"
        "console.log(JSON.stringify({ m, roots: roots.map(shape) }));\n"
    )
    out = run_esm(program, shim=EVENT_DOM_SHIM)
    model = out["m"]
    assert model["configured"] is True
    assert model["status"] == "structural"
    assert model["version"] == 2 and model["version_id"] == "topo-2"
    assert model["structural_edge_count"] == 1 and model["edge_count"] == 2
    channels = {c["ct_id"]: c for c in model["channels"]}
    assert channels["ct_feed"]["ct_type"] == "main"
    assert channels["ct_sub"]["ct_type"] == "branch"
    assert channels["ct_sub"]["parent_ct_id"] == "ct_feed"
    # PROVISIONAL is a soft suggestion: it never places ct_oven under ct_sub.
    assert channels["ct_oven"]["parent_ct_id"] is None
    assert channels["ct_feed"]["phase"] == "l1"
    assert out["roots"] == [
        {"id": "ct_feed", "kids": [{"id": "ct_sub", "kids": []}]},
        {"id": "ct_oven", "kids": []},
    ]


def _discovery(candidate: int = 0, provisional: int = 0, top_pairs: list | None = None) -> dict:
    return {
        "counts": {
            "candidate": candidate,
            "provisional": provisional,
            "structural": 0,
            "conflicted": 0,
        },
        "top_pairs": top_pairs or [],
        "thresholds": {
            "MIN_SUPPORT_PROVISIONAL": 3,
            "MIN_INDEPENDENT_CAUSES": 2,
            "MIN_SUPPORT_STRUCTURAL": 8,
        },
    }


def test_edges_card_renders_suggestions_with_in_version_flag() -> None:
    """Suggestions (in_version false) appear as rows with Accept/Pin/Reject."""
    suggestion = _edge("s1", "ct_feed", "ct_sub", "provisional")
    suggestion["in_version"] = False
    version_edge = _edge("v1", "ct_feed", "ct_oven", "structural")
    version_edge["in_version"] = True
    api = _api(edges=[version_edge, suggestion])
    api["/topology/v3"]["discovery"] = _discovery(provisional=1)
    result = _render(api)
    text = result["text"]
    assert "Topology edges" in text
    # P1-7: endpoint display names lead; raw ids stay only in the drill href.
    assert "Main feed → Sub panel" in text
    assert "Main feed → Oven" in text
    assert "Pin" in text and "Reject" in text  # the provisional suggestion
    _assert_only_3_0_reads(result["requests"])


def test_discovery_summary_shown_when_no_provisional_edges() -> None:
    """A candidate-only topology still shows that discovery is working."""
    top_pairs = [
        {
            "edge_id": "inf-1",
            "source_endpoint_id": "ct_feed",
            "target_endpoint_id": "ct_sub",
            "lifecycle": "candidate",
            "support": 2,
            "conflict": 0,
            "independent_causes": 1,
            "needed": {
                "provisional": {"support": 1, "independent_causes": 1},
                "confirmed": {"support": 6, "independent_causes": 1},
            },
        }
    ]
    api = _api(edges=[])  # no PROVISIONAL+ edges
    api["/topology/v3"]["discovery"] = _discovery(candidate=3, top_pairs=top_pairs)
    result = _render(api)
    text = result["text"]
    assert "Discovery:" in text
    assert "candidate pairs observed" in text
    assert "ct_feed→ct_sub" in text
    assert "support 2/3" in text
    assert "1/2 independent causes" in text


def test_discovery_summary_hidden_when_provisional_exists() -> None:
    suggestion = _edge("s1", "ct_feed", "ct_sub", "provisional")
    suggestion["in_version"] = False
    api = _api(edges=[suggestion])
    api["/topology/v3"]["discovery"] = _discovery(candidate=3, provisional=1)
    result = _render(api)
    assert "Discovery:" not in result["text"]


def test_hierarchy_renders_placement_bands_and_chips() -> None:
    """E6 §1: the panel draws one placed child per parent, styles the link by
    band and shows the low-confidence / leg-unidentified chips.
    """
    _require_node()
    tree = {
        "version": 2,
        "status": "confirmed",
        "generated_at": T0,
        "topology_version": "topo-1",
        "stats": {"devices": 0},
        "roots": [
            {
                "id": "reader:ct_feed", "kind": "circuit", "label": "Main feed",
                "reader_id": "ct_feed", "band": "high", "structural": True,
                "children": [
                    {"id": "reader:ct_sub", "kind": "circuit", "label": "Sub panel",
                     "reader_id": "ct_sub", "band": "medium", "structural": False,
                     "chips": [], "children": []},
                    {"id": "reader:ct_oven", "kind": "circuit", "label": "Oven",
                     "reader_id": "ct_oven", "band": "low", "structural": False,
                     "chips": [{"text": "low confidence", "tone": "warn"}], "children": []},
                ],
            },
            {
                "id": "group:Unplaced measurements:1", "kind": "group",
                "label": "Unplaced measurements", "children": [],
            },
        ],
        "placements": {
            "ct_feed": {"parent": None, "band": "unplaced"},
            "ct_sub": {"parent": "ct_feed", "band": "medium"},
            "ct_oven": {"parent": "ct_feed", "band": "low", "reason": "low_confidence"},
        },
        "flat": {"panels": [], "circuits": [], "devices": []},
        "notes": [],
    }
    program = (
        "import { placementBand, nodeChips } from './view-topology.js';\n"
        f"const tree = {lit(tree)};\n"
        "const rows = [];\n"
        "const walk = (nodes) => nodes.forEach((n) => { rows.push([n.label, placementBand(n), (nodeChips(n) || []).length]); walk(n.children || []); });\n"
        "walk(tree.roots);\n"
        "console.log(JSON.stringify({ rows }));\n"
    )
    out = run_esm(program, shim=EVENT_DOM_SHIM)
    rows = out["rows"]
    assert rows[0][1] == "high"
    assert rows[1][1] == "medium"
    assert ["Oven", "low", 1] in rows
    result = _render(_api(tree=tree))
    text = result["text"]
    assert "low confidence" in text
    assert "Main feed" in text and "Sub panel" in text and "Oven" in text
    _assert_only_3_0_reads(result["requests"])


def test_hierarchy_shows_devices_and_move_controls() -> None:
    """ADR-0046: device rows appear under circuits; circuits are draggable."""
    _require_node()
    tree = {
        "version": 2,
        "generated_at": T0,
        "stats": {"devices": 2},
        "roots": [
            {
                "id": "reader:ct_feed", "kind": "circuit", "label": "Main feed",
                "reader_id": "ct_feed", "children": [
                    {
                        "id": "reader:ct_oven", "kind": "circuit", "label": "Oven",
                        "reader_id": "ct_oven", "children": [
                            {"id": "device:dev_oven@ct_oven", "kind": "device",
                             "label": "Oven fixture", "device_id": "dev_oven",
                             "reader_id": "ct_oven", "children": []},
                            {"id": "device:dev_lamp@ct_oven", "kind": "device",
                             "label": "Lamp", "device_id": "dev_lamp",
                             "reader_id": "ct_oven", "children": []},
                        ],
                    },
                ],
            },
        ],
        "flat": {"panels": [], "circuits": [], "devices": []},
        "notes": [],
    }
    program = (
        "import { renderTopology } from './view-topology.js';\n"
        "import { slots } from './slots.js';\n"
        "import { topologyLearningBanner, topologyDiscoverSlot, discoverWindowSelect } from './view-discover.js';\n"
        "Object.assign(slots, { topologyLearningBanner, topologyDiscoverSlot, discoverWindowSelect,\n"
        "  runDiscovery: () => {}, reviewTopologyEdges: () => {} });\n"
        f"globalThis.__api = {lit(_api(tree=tree))};\n"
        "const root = document.createElement('div');\n"
        "document.body.append(root);\n"
        "const ctl = new AbortController();\n"
        "await renderTopology(root, ctl.signal);\n"
        "const rows = [];\n"
        "const walk = (n) => { for (const c of n.children || []) { if (String(c.className || '').includes('hier-row')) { rows.push({ kind: c.dataset.kind, draggable: c.attrs.draggable || null, reader: c.attrs['data-reader-id'] || null, text: c.textContent }); } walk(c); } };\n"
        "walk(root);\n"
        "const moves = [];\n"
        "const walk2 = (n) => { for (const c of n.children || []) { if (c.className && String(c.className).includes('hier-move')) moves.push(c.getAttribute('aria-label')); walk2(c); } };\n"
        "walk2(root);\n"
        "const text = root.textContent;\n"
        "console.log(JSON.stringify({ text, rows, moves, requests: __requests, dropzone: text.includes('Drop here to make it a top-level circuit'), dragHint: text.includes('Drag a circuit onto another circuit (or the top-level zone) to correct its parent') }));\n"
    )
    result = run_esm(program, shim=EVENT_DOM_SHIM + _FETCH_STUB)
    text = result["text"]
    # P1-12: the first panel opens only to its direct circuits (depth 1); the
    # nested Oven circuit and its devices are behind one tap on the Oven row's
    # toggle.  Expand Oven, then the devices appear and are not draggable.
    assert "Oven fixture" not in text and "Lamp" not in text
    assert "Main feed" in text and "Oven" in text
    assert "2 devices" in text
    expand_program = program.replace(
        "const rows = [];",
        "const oven = [...root.children].length >= 0 ? (() => { const find = (n) => { for (const c of n.children || []) { if (String(c.className || '').includes('hier-toggle') && String(c.attrs['aria-label'] || '').includes('Oven')) return c; const hit = find(c); if (hit) return hit; } return null; }; return find(root); })() : null;\n"
        "if (oven) oven.fire('click', { target: oven, currentTarget: oven });\n"
        "const rows = [];",
    )
    expanded = run_esm(expand_program, shim=EVENT_DOM_SHIM + _FETCH_STUB)
    text = expanded["text"]
    assert "Oven fixture" in text and "Lamp" in text
    assert "2 devices" in text
    rows = expanded["rows"]
    circuits = [r for r in rows if r["kind"] == "circuit"]
    devices = [r for r in rows if r["kind"] == "device"]
    assert circuits and devices
    assert all(r["draggable"] == "true" for r in circuits)
    # dev.32 H3: raw data-reader-id is emitted only with Raw IDs on.
    assert all(r["reader"] is None for r in circuits)
    assert all(r["draggable"] is None for r in devices)
    # Drag-and-drop is the only way to move a circuit: no Move… button.
    assert expanded["moves"] == []
    assert "Move…" not in text
    assert expanded["dropzone"] is True
    assert result["dragHint"] is True
    # The engine tree carries no CT role: no "Unknown" badge on every row.
    assert all("Unknown" not in r["text"] for r in circuits)
    _assert_only_3_0_reads(result["requests"])


def test_top_level_drop_zone_is_hidden_until_a_drag_starts() -> None:
    """Regression: the zone sits beside the .hier body, so the old
    ``.hier .hier-dropzone`` rules never matched and it was always shown."""
    from pathlib import Path

    css = (Path(__file__).resolve().parents[2] / "addon" / "ui" / "app.css").read_text(encoding="utf-8")
    rule = css.split(".hier-dropzone {", 1)[1].split("}", 1)[0]
    assert "display: none" in rule
    assert ".hier-dropzone.is-visible { display: block; }" in css
    assert ".hier .hier-dropzone" not in css, "must not be scoped under .hier"
    js = (Path(__file__).resolve().parents[2] / "addon" / "ui" / "view-topology.js").read_text(encoding="utf-8")
    assert "classList?.add?.('is-visible')" in js


def test_move_helpers_exclude_self_descendants_and_parent() -> None:
    """ADR-0046: pure move-target helpers use the full tree, not filtered rows."""
    _require_node()
    nodes = [
        {"id": "reader:ct_feed", "kind": "circuit", "label": "Feed", "reader_id": "ct_feed",
         "children": [
             {"id": "reader:ct_sub", "kind": "circuit", "label": "Sub", "reader_id": "ct_sub",
              "children": [
                  {"id": "reader:ct_oven", "kind": "circuit", "label": "Oven", "reader_id": "ct_oven",
                   "children": [
                       {"id": "device:dev_oven", "kind": "device", "label": "Oven fixture",
                        "reader_id": "ct_oven", "device_id": "dev_oven", "children": []},
                   ]},
              ]},
         ]},
        {"id": "reader:ct_lights", "kind": "circuit", "label": "Lights", "reader_id": "ct_lights",
         "children": []},
        # A both_legs duplicate of ct_oven under another parent.
        {"id": "group:B:1", "kind": "group", "label": "B", "children": [
            {"id": "reader:ct_oven", "kind": "circuit", "label": "Oven", "reader_id": "ct_oven",
             "children": []},
        ]},
    ]
    program = (
        "import { descendantReaders, validMoveTargets, canDropOn } from './view-topology.js';\n"
        f"const nodes = {lit(nodes)};\n"
        "const out = {\n"
        "  descendants: [...descendantReaders(nodes, 'ct_feed')].sort(),\n"
        "  targets: validMoveTargets(nodes, 'ct_oven').map((t) => t.reader_id).sort(),\n"
        "  labels: validMoveTargets(nodes, 'ct_oven').map((t) => t.label).sort(),\n"
        "  nullOk: canDropOn(nodes, 'ct_oven', null),\n"
        "  selfOk: canDropOn(nodes, 'ct_oven', 'ct_oven'),\n"
        "  parentOk: canDropOn(nodes, 'ct_oven', 'ct_sub'),\n"
        "  descendantOk: canDropOn(nodes, 'ct_feed', 'ct_sub'),\n"
        "  deviceOk: canDropOn(nodes, 'ct_oven', 'dev_oven'),\n"
        "};\n"
        "console.log(JSON.stringify(out));\n"
    )
    out = run_esm(program, shim=EVENT_DOM_SHIM)
    assert out["descendants"] == ["ct_oven", "ct_sub"]
    # Self, its parent (ct_sub, including the both_legs copy), and descendants
    # are excluded; devices never appear.
    assert out["targets"] == ["ct_feed", "ct_lights"]
    assert out["labels"] == ["Feed", "Lights"]
    assert out["nullOk"] is True
    assert out["selfOk"] is False
    assert out["parentOk"] is False
    assert out["descendantOk"] is False
    assert out["deviceOk"] is False


def test_move_circuit_posts_to_the_parent_route() -> None:
    """ADR-0046: moveCircuit sends {parent: id} or {parent: null}."""
    _require_node()
    program = (
        "import { moveCircuit } from './view-topology.js';\n"
        "const calls = [];\n"
        "const fakePost = async (path, body) => { calls.push([path, body]); return {}; };\n"
        "await moveCircuit('ct_oven', 'ct_sub', fakePost);\n"
        "await moveCircuit('ct_oven', null, fakePost);\n"
        "console.log(JSON.stringify({ calls }));\n"
    )
    out = run_esm(program, shim=EVENT_DOM_SHIM)
    assert out["calls"] == [
        ["/topology/circuits/ct_oven/parent", {"parent": "ct_sub"}],
        ["/topology/circuits/ct_oven/parent", {"parent": None}],
    ]


def test_edges_card_offers_pin_and_reject_only_on_click() -> None:
    """ADR-0043: every actionable edge offers Pin and Reject, only on a click."""
    edges = [
        _edge("e-sub", "ct_feed", "ct_sub", "candidate"),
        _edge("e-oven", "ct_sub", "ct_oven", "provisional"),
        _edge("e-done", "ct_feed", "ct_oven", "structural", pinned=True),
    ]
    result = _render(_api(edges=edges))
    text = result["text"]
    assert "Topology edges" in text
    assert "Pin" in text and "Reject" in text
    assert "Pinned" in text
    assert "Main feed → Sub panel" in text
    assert "Review topology edges" in text  # head action: navigation, not a write
    _assert_only_3_0_reads(result["requests"])


# --------------------------------------------------------------------------- #
# P1-5: conflicted edges collapsed, empty cards hidden, honest footer
# --------------------------------------------------------------------------- #


def _conflicted(i: int) -> dict:
    return _edge(
        f"te-inf::ct_panel::ct_load_{i:03d}",
        "ct_feed",
        f"ct_load_{i:03d}",
        "conflicted",
    )


_TOPOLOGY_SCRIPT = r"""
const { chromium } = require('playwright');
const fs = require('fs');
const [exe, payloadPath, ingress, width, height] = process.argv.slice(1);
const bundle = JSON.parse(fs.readFileSync(payloadPath, 'utf8'));
const html = bundle.html;
const api = bundle.api;
const modules = bundle.modules;
(async () => {
  const browser = await chromium.launch({ executablePath: exe, headless: true, args: ['--no-sandbox'] });
  const page = await browser.newPage({ viewport: { width: Number(width), height: Number(height) } });
  const pageErrors = [];
  page.on('pageerror', e => pageErrors.push(e.message));
  await page.route('**/api/v1/**', route => {
    const pathname = new URL(route.request().url()).pathname;
    const key = pathname.slice(pathname.lastIndexOf('/api/v1') + '/api/v1'.length);
    if (!(key in api)) return route.fulfill({ status: 404, contentType: 'application/json', body: '{}' });
    return route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(api[key]) });
  });
  for (const [name, source] of Object.entries(modules)) {
    await page.route('http://panel.test' + ingress + 'ui/' + name, route =>
      route.fulfill({ status: 200, contentType: 'text/javascript', body: source }));
  }
  await page.route('http://panel.test' + ingress, route =>
    route.fulfill({ status: 200, contentType: 'text/html', body: html }));
  await page.goto('http://panel.test' + ingress, { waitUntil: 'domcontentloaded' });
  await page.waitForTimeout(200);
  await page.evaluate(() => { location.hash = '#/topology'; });
  await page.waitForTimeout(700);
  const details = page.locator('details.v3-conflicts');
  const summary = details.locator('summary');
  const summaryText = await summary.innerText().catch(() => '');
  const openAttr = await details.getAttribute('open');
  const visibleRows = await page.locator('#topology-edges .topo-v3-edge').evaluateAll(
    (els) => els.filter((e) => e.checkVisibility()).map((e) => e.dataset.lifecycle)
  );
  const totalRows = await page.locator('#topology-edges .topo-v3-edge').count();
  const navBox = await page.locator('nav.nav').boundingBox();
  const result = {
    summaryText,
    openAttr,
    visibleLifecycles: [...new Set(visibleRows)].sort(),
    visibleCount: visibleRows.length,
    totalRows,
    detailsCount: await details.count(),
    docHeight: await page.evaluate(() => Math.max(document.documentElement.scrollHeight, document.body.scrollHeight)),
    scrollWidth: await page.evaluate(() => document.documentElement.scrollWidth),
    viewportWidth: Number(width),
    navBox,
    hasVersionHistory: (await page.locator('.card h2', { hasText: 'Version history' }).count()) > 0,
    pageErrors,
  };
  console.log('__RESULT__' + JSON.stringify(result));
  await browser.close();
})().catch(e => { console.error('SCRIPT_FAIL', e); process.exit(2); });
"""


def _playwright_topology():
    from tests.unit import test_panel_matrix_e2e as matrix_e2e

    return matrix_e2e._PW


def _run_topology_browser(api: dict, *, width: int = 390, height: int = 844) -> dict:
    import json
    import subprocess

    from tests.unit.panel_harness import UI_DIR

    pw = _playwright_topology()
    node, playwright_dir, exe = pw
    index_html = (UI_DIR / "index.html").read_text(encoding="utf-8")
    css = (UI_DIR / "app.css").read_text(encoding="utf-8")
    matrix_css = (UI_DIR / "matrix.css").read_text(encoding="utf-8")
    ingress = "/api/hassio_ingress/fake-token/"
    html = (
        index_html.replace('<link rel="stylesheet" href="ui/app.css">', f"<style>{css}</style>")
        .replace('<link rel="stylesheet" href="ui/matrix.css">', f"<style>{matrix_css}</style>")
        .replace('<script type="module" src="ui/main.js"></script>',
                 f'<script type="module" src="{ingress}ui/main.js"></script>')
    )
    modules = {p.name: p.read_text(encoding="utf-8") for p in UI_DIR.glob("*.js")}
    import tempfile
    from pathlib import Path

    with tempfile.TemporaryDirectory(prefix="wm-topo-v3-") as tmp:
        payload_path = Path(tmp) / "bundle.json"
        payload_path.write_text(
            json.dumps({"html": html, "api": api, "modules": modules}),
            encoding="utf-8",
        )
        completed = subprocess.run(
            [node, "-e", _TOPOLOGY_SCRIPT, exe, str(payload_path), ingress,
             str(width), str(height)],
            capture_output=True,
            text=True,
            env={"NODE_PATH": playwright_dir, "PATH": "/usr/bin:/bin:/usr/local/bin"},
            timeout=60,
        )
    assert completed.returncode == 0, f"browser script failed: {completed.stderr}"
    result = json.loads(completed.stdout.split("__RESULT__", 1)[1].strip().splitlines()[0])
    return result


def _dom_render(api: dict) -> dict:
    """Render the topology view and return the DOM nodes the checks inspect."""
    _require_node()
    program = (
        "import { renderTopology } from './view-topology.js';\n"
        "import { slots } from './slots.js';\n"
        "import { topologyLearningBanner, topologyDiscoverSlot, discoverWindowSelect } from './view-discover.js';\n"
        "Object.assign(slots, { topologyLearningBanner, topologyDiscoverSlot, discoverWindowSelect,\n"
        "  runDiscovery: () => {}, reviewTopologyEdges: () => {} });\n"
        f"globalThis.__api = {lit(api)};\n"
        "const root = document.createElement('div');\n"
        "document.body.append(root);\n"
        "const ctl = new AbortController();\n"
        "await renderTopology(root, ctl.signal);\n"
        "const walk = (n, pred, out = []) => { if (n instanceof Node && pred(n)) out.push(n); for (const c of n.children || []) walk(c, pred, out); return out; };\n"
        "const details = walk(root, (n) => n.tagName === 'details');\n"
        "const edgesCard = walk(root, (n) => n.id === 'topology-edges')[0] || null;\n"
        "const hasClass = (n, cls) => String(n.className || '').split(/\\s+/).includes(cls);\n"
        "const allEdges = edgesCard ? walk(edgesCard, (n) => hasClass(n, 'topo-v3-edge')) : [];\n"
        "const conflictDetails = details.filter((d) => hasClass(d, 'v3-conflicts'));\n"
        "const insideConflicts = conflictDetails.flatMap((d) => walk(d, (n) => hasClass(n, 'topo-v3-edge')));\n"
        "const directEdges = allEdges.filter((edge) => !conflictDetails.some((d) => walk(d, (n) => n === edge).length > 0));\n"
        "const headings = walk(root, (n) => n.tagName === 'h2').map((n) => n.textContent);\n"
        "console.log(JSON.stringify({\n"
        "  text: root.textContent,\n"
        "  headings,\n"
        "  edgeCount: directEdges.length,\n"
        "  insideConflicts: insideConflicts.length,\n"
        "  conflictOpen: conflictDetails.map((d) => d.getAttribute('open')),\n"
        "  conflictSummaries: conflictDetails.map((d) => (d.children.find((c) => c.tagName === 'summary') || {textContent: ''}).textContent),\n"
        "  conflictBadgeTones: conflictDetails.flatMap((d) => walk(d, (n) => String(n.className || '').split(/\\s+/).includes('badge')).map((n) => n.dataset.tone)),\n"
        "  footerText: (() => { const h = walk(root, (n) => n.id === 'topology-hierarchy')[0]; if (!h) return ''; const f = walk(h, (n) => String(n.className || '').split(/\\s+/).includes('card-foot'))[0]; return f ? f.textContent : ''; })(),\n"
        "}));\n"
    )
    return run_esm(program, shim=EVENT_DOM_SHIM + _FETCH_STUB)


def test_conflicted_edges_collapse_under_a_neutral_show_summary() -> None:
    edges = [
        _edge("e-sub", "ct_feed", "ct_sub", "structural"),
        _edge("e-oven", "ct_sub", "ct_oven", "provisional"),
    ] + [_conflicted(i) for i in range(3)]
    out = _dom_render(_api(edges=edges))
    # The two actionable edges are rendered directly in the card.
    assert out["edgeCount"] == 2, out["edgeCount"]
    # Conflicted edges live inside one closed details block.
    assert out["insideConflicts"] == 3
    assert out["conflictSummaries"] == ["Show 3 conflicts"], out["conflictSummaries"]
    assert out["conflictOpen"] == [] or out["conflictOpen"] == [None], out["conflictOpen"]
    # Neutral styling: conflicted rows use the mute tone, never warn/bad.
    assert set(out["conflictBadgeTones"]) <= {"mute", "info"}, out["conflictBadgeTones"]
    text = out["text"]
    # P1-7: endpoint display names lead; raw ids stay only in the drill href.
    assert "Main feed → Sub panel" in text and "Sub panel → Oven" in text


def test_no_conflict_block_when_no_conflicted_edges() -> None:
    out = _dom_render(_api(edges=[_edge("e-sub", "ct_feed", "ct_sub", "structural")]))
    assert out["edgeCount"] == 1
    assert out["insideConflicts"] == 0
    assert out["conflictSummaries"] == []


def test_topology_hides_version_history_and_suspected_changes_when_empty() -> None:
    api = _api(edges=[], tree=EMPTY_TREE)
    api["/topology/v3"] = {
        "version_id": None,
        "version": None,
        "status": None,
        "edges": [],
        "primary_display_tree": [],
        "discovery": {"counts": {"candidate": 0, "provisional": 0, "structural": 0, "conflicted": 0}},
    }
    api["/health"] = _health(True)
    api["/health"]["details"]["topology"].pop("version", None)
    api["/status"] = {"learning": {}, "audit": {"last_pass": {"configuration_changes": []}}}
    out = _dom_render(api)
    assert "Version history" not in out["headings"], out["headings"]
    assert "Suspected configuration changes" not in out["headings"], out["headings"]


def test_topology_shows_version_history_and_suspected_changes_when_they_have_data() -> None:
    api = _api(edges=[])
    api["/status"] = {
        "learning": {},
        "audit": {
            "last_pass": {
                "configuration_changes": [
                    {
                        "kind": "reader_reassign",
                        "status": "suspected",
                        "confidence": 0.5,
                        "evidence_event_ids": ["e1"],
                        "occurred_at": T0,
                        "device_id": "light.hall",
                        "reader_id": "ct_sub",
                    }
                ]
            }
        },
    }
    out = _dom_render(api)
    assert "Version history" in out["headings"], out["headings"]
    assert "Suspected configuration changes" in out["headings"], out["headings"]
    assert "Reader Reassign" in out["text"]
    assert "SUSPECTED" in out["text"]


def test_topology_hierarchy_footer_does_not_misstate_contract_version() -> None:
    out = _dom_render(_api())
    import re as _re

    footer = out["footerText"]
    assert not _re.search(r"contract v\d", footer, _re.I), footer
    assert "Computed by the engine" in footer
    assert "Contract version is shown in the panel footer." in footer
    assert "Each device appears under the circuit it is mapped to." in footer
    assert "Drag a circuit onto another circuit (or the top-level zone) to correct its parent; your choice overrides inference." in footer


def test_topology_mobile_collapses_conflicts_to_a_reasonable_height() -> None:
    """Playwright 390x844: structural view fits in ~6 screens with conflicts collapsed."""
    if _playwright_topology() is None:
        pytest.skip("Playwright / Chromium not available; browser e2e is optional")
    edges = [
        _edge("e-sub", "ct_feed", "ct_sub", "structural"),
        _edge("e-oven", "ct_sub", "ct_oven", "provisional"),
    ] + [_conflicted(i) for i in range(80)]
    tree = {
        "version": 2,
        "status": "confirmed",
        "generated_at": T0,
        "topology_version": "topo-1",
        "stats": {"panels": 1, "circuits": 3, "devices": 2, "unplaced_devices": 0, "unplaced_circuits": 0},
        "roots": [
            {
                "id": "reader:ct_feed", "kind": "circuit", "label": "Main feed",
                "reader_id": "ct_feed", "children": [
                    {
                        "id": "reader:ct_sub", "kind": "circuit", "label": "Sub panel",
                        "reader_id": "ct_sub", "children": [
                            {"id": "device:dev_oven@ct_sub", "kind": "device",
                             "label": "Oven fixture", "device_id": "dev_oven",
                             "reader_id": "ct_sub", "children": []},
                        ],
                    },
                ],
            },
        ],
        "flat": {"panels": [], "circuits": [], "devices": []},
        "notes": [],
    }
    result = _run_topology_browser(_api(edges=edges, tree=tree))
    assert not result["pageErrors"], result["pageErrors"]
    # The conflict block is present, closed, and names the count.
    assert result["detailsCount"] == 1, result
    assert result["openAttr"] is None, result
    assert result["summaryText"] == "Show 80 conflicts", result["summaryText"]
    # Only the structural/provisional rows are visible; the 80 conflicts are not.
    assert result["visibleCount"] == 2, result
    assert result["visibleLifecycles"] == ["provisional", "structural"], result["visibleLifecycles"]
    assert result["totalRows"] == 82, result
    # About six 390x844 screens at most, and no horizontal overflow.
    assert result["docHeight"] < 6 * 844, result["docHeight"]
    assert result["scrollWidth"] <= result["viewportWidth"], (result["scrollWidth"], result["viewportWidth"])
