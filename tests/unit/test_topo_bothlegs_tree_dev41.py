"""dev.41 F2: a leg-unidentified ``both_legs`` child is drawn once.

Live dev.41 had one 240 V smart plug placed ``both_legs`` under two candidate
legs (``refoss_main_panel_l2`` and its nested child ``refoss_sub_panel_l1``).
The placement tree drew the reader and its mapped device under both parents with
distinct ``@parent`` ids, so the panel showed the same plug twice while
``stats.devices`` counted it once.  The tree now draws it once under one
deterministic primary parent (the candidate leg that is not itself nested under
another candidate leg, else sorted first) and carries a human-readable chip that
names both candidate legs.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest
from wattmosaic_engine.contracts import (
    EdgeEvidence,
    RelationType,
    TopologyEdgeState,
    TopologyEdgeV3,
)
from wattmosaic_engine.core.snapshot import SnapshotMixin
from wattmosaic_engine.electrical.topology_graph import TopologyGraph
from wattmosaic_engine.electrical.topology_placement import Placement
from wattmosaic_engine.mapping.display_tree import placement_tree_stats

from tests.unit.panel_harness import EVENT_DOM_SHIM, lit, node_path, run_esm

_placement_roots = SnapshotMixin._placement_roots

T0 = __import__("datetime").datetime(2026, 12, 29, tzinfo=__import__("datetime").UTC)

L1 = "refoss_main_panel_l1"
L2 = "refoss_main_panel_l2"
SUB_L1 = "refoss_sub_panel_l1"
PLUG = "plug_8ccaa2b1f8ee3875fe3a48c3ff222030"
DEVICE = "pd_from_ha_8ccaa2b1f8ee3875fe3a48c3ff222030"
CHIP = (
    "240 V, leg not identifiable — either Refoss main panel L2 "
    "or Refoss sub panel L1"
)


def _graph() -> Any:
    return SimpleNamespace(
        endpoints=[
            SimpleNamespace(endpoint_id=L1, display_name="l1", scope="panel_feed",
                             panel_id="refoss_main_panel"),
            SimpleNamespace(endpoint_id=L2, display_name="l2", scope="panel_feed",
                             panel_id="refoss_main_panel"),
            SimpleNamespace(endpoint_id=SUB_L1, display_name="l1", scope="panel_feed",
                             panel_id="refoss_sub_panel"),
            SimpleNamespace(endpoint_id=PLUG, display_name="Plug", scope="single_subject",
                             panel_id=None),
        ]
    )


def _live_report() -> Any:
    return SimpleNamespace(
        by_child={
            L1: Placement(child=L1),
            # Item 222 live shape: L2 carries a low-confidence parent, ignored.
            L2: Placement(child=L2, parent="refoss_main_panel_kitchen_plug_ct2",
                          band="low", score=0.0, reason="low_confidence"),
            SUB_L1: Placement(child=SUB_L1, parent=L2, band="high", score=0.5527),
            PLUG: Placement(
                child=PLUG,
                parent=None,
                band="medium",
                score=0.0,
                reason="leg_unidentified",
                both_legs=(L2, SUB_L1),
            ),
        }
    )


def _walk(nodes: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for node in nodes:
        out.append(node)
        out.extend(_walk(node.get("children") or []))
    return out


def _find(nodes: list[dict[str, Any]], predicate: Any) -> list[dict[str, Any]]:
    return [node for node in _walk(nodes) if predicate(node)]


def _live_roots() -> list[dict[str, Any]]:
    devices = {
        PLUG: [
            {
                "device_id": DEVICE,
                "label": "Spicy kitchen plug",
                "lifecycle": "confirmed",
            }
        ]
    }
    return _placement_roots(None, _graph(), _live_report(), [], devices)


def test_live_shaped_both_legs_reader_and_device_are_drawn_once() -> None:
    roots = _live_roots()

    plug_nodes = _find(
        roots, lambda n: n.get("kind") == "circuit" and n.get("reader_id") == PLUG
    )
    assert len(plug_nodes) == 1, "the plug circuit row appears exactly once"
    plug = plug_nodes[0]
    assert plug["id"] == f"reader:{PLUG}", "no per-parent id suffix"
    assert plug["placement_reason"] == "leg_unidentified"
    assert plug["band"] == "medium"
    assert plug["structural"] is False

    device_nodes = _find(roots, lambda n: n.get("device_id") == DEVICE)
    assert len(device_nodes) == 1, "the mapped device appears exactly once"
    assert device_nodes[0]["reader_id"] == PLUG

    # Unique node ids: the old duplicate carried distinct @parent keys and two
    # identical device nodes under the two copies.
    ids = [node["id"] for node in _walk(roots)]
    assert len(ids) == len(set(ids))

    # Primary parent is the candidate leg not nested under another candidate:
    # SUB_L1 is high-band under L2, so the plug sits under L2 once.
    l2 = next(n for n in roots if n.get("reader_id") == L2)
    assert any(
        child.get("kind") == "circuit" and child.get("reader_id") == PLUG
        for child in l2["children"]
    )
    sub = _find(roots, lambda n: n.get("kind") == "circuit" and n.get("reader_id") == SUB_L1)
    assert len(sub) == 1
    assert not any(
        child.get("kind") == "circuit" and child.get("reader_id") == PLUG
        for child in sub[0]["children"]
    )

    # Item 222: L2's low-confidence parent never nests it, so L2 is a root.
    assert l2["placement_reason"] == "low_confidence"


def test_both_legs_chip_names_candidate_legs_without_raw_ids() -> None:
    plug = _find(
        _live_roots(),
        lambda n: n.get("kind") == "circuit" and n.get("reader_id") == PLUG,
    )[0]
    chips = plug["chips"]
    assert type(chips) is list and len(chips) == 1
    text = chips[0]["text"]
    assert text == CHIP
    assert "Refoss main panel L2" in text and "Refoss sub panel L1" in text
    for raw in ("refoss_", "plug_"):
        assert raw not in text


def test_both_legs_reader_is_not_in_unplaced_measurements() -> None:
    roots = _live_roots()
    unplaced = next(
        n for n in roots if n.get("id") == "group:Unplaced measurements:1"
    )
    readers = [child.get("reader_id") for child in _walk([unplaced])]
    assert PLUG not in readers
    assert L2 not in readers
    assert L1 in readers

    endpoints = _graph().endpoints
    stats = placement_tree_stats(roots, endpoints=endpoints)
    circuit_nodes = _find(roots, lambda n: n.get("kind") == "circuit")
    device_nodes = _find(roots, lambda n: n.get("kind") == "device")
    assert stats["circuits"] == len({n["reader_id"] for n in circuit_nodes})
    assert stats["devices"] == len({n["device_id"] for n in device_nodes}) == 1
    assert stats["unplaced_circuits"] == 1
    assert stats["unplaced_devices"] == 0


def test_tie_between_two_unnested_legs_uses_sorted_primary_and_human_chip() -> None:
    """Both candidates unnested: deterministic sorted first, chip names both."""
    graph = SimpleNamespace(
        endpoints=[
            SimpleNamespace(endpoint_id="meter_a_l1", display_name="l1"),
            SimpleNamespace(endpoint_id="meter_a_l2", display_name="l2"),
            SimpleNamespace(endpoint_id="dryer", display_name="dryer"),
        ]
    )
    report = SimpleNamespace(
        by_child={
            "meter_a_l1": Placement(child="meter_a_l1"),
            "meter_a_l2": Placement(child="meter_a_l2"),
            "dryer": Placement(
                child="dryer",
                parent=None,
                band="medium",
                score=0.0,
                reason="leg_unidentified",
                both_legs=("meter_a_l2", "meter_a_l1"),
            ),
        }
    )
    roots = _placement_roots(None, graph, report, [], {})
    dryer_nodes = _find(
        roots, lambda n: n.get("kind") == "circuit" and n.get("reader_id") == "dryer"
    )
    assert len(dryer_nodes) == 1
    parent = next(
        n for n in roots if n.get("kind") == "circuit" and n.get("reader_id") == "meter_a_l1"
    )
    assert any(
        child.get("kind") == "circuit" and child.get("reader_id") == "dryer"
        for child in parent["children"]
    )
    text = dryer_nodes[0]["chips"][0]["text"]
    assert text == (
        "240 V, leg not identifiable — either Meter A L1 or Meter A L2"
    )


def _edge(parent: str, child: str, lifecycle: TopologyEdgeState) -> TopologyEdgeV3:
    return TopologyEdgeV3(
        edge_id=f"dev41::{lifecycle.value}::{parent}->{child}",
        relation=RelationType.CONTAINS,
        source_endpoint_id=parent,
        target_endpoint_id=child,
        lifecycle=lifecycle,
        declared_by="inference",
        evidence=EdgeEvidence(support=5),
        valid_from=T0,
        pinned=False,
    )


def _v3_reader_counts(nodes: list[dict[str, Any]]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for node in nodes:
        rid = node.get("reader_id")
        if rid is not None:
            counts[str(rid)] = counts.get(str(rid), 0) + 1
        for child in node.get("children") or []:
            for key, value in _v3_reader_counts([child]).items():
                counts[key] = counts.get(key, 0) + value
    return counts


def test_v3_primary_display_tree_never_duplicates_a_two_parent_reader() -> None:
    """``primary_display_tree`` is STRUCTURAL-only, so the both_legs provisional
    links leave the plug once (under Unassigned), never under both parents."""
    endpoints = [
        SimpleNamespace(endpoint_id=L2, display_name="l2"),
        SimpleNamespace(endpoint_id=SUB_L1, display_name="l1"),
        SimpleNamespace(endpoint_id=PLUG, display_name="Plug"),
    ]
    graph = TopologyGraph.from_edges(
        (
            _edge(L2, SUB_L1, TopologyEdgeState.STRUCTURAL),
            _edge(L2, PLUG, TopologyEdgeState.PROVISIONAL),
            _edge(SUB_L1, PLUG, TopologyEdgeState.PROVISIONAL),
        ),
        endpoints,
        T0,
    )

    def to_dict(node: Any) -> dict[str, Any]:
        return {
            "label": node.label,
            "reader_id": node.reader_id,
            "children": [to_dict(c) for c in node.children],
        }

    roots = [to_dict(node) for node in graph.primary_display_tree()]
    counts = _v3_reader_counts(roots)
    assert counts[PLUG] == 1
    assert counts[SUB_L1] == 1
    unassigned = next(r for r in roots if r["label"] == "Unassigned measurements")
    assert [c["reader_id"] for c in unassigned["children"]] == [PLUG]


# --------------------------------------------------------------------------- #
# Panel: one visible row, human leg chip, no raw ids, unique keys.
# --------------------------------------------------------------------------- #

_PANEL_FETCH = r"""
const __requests = [];
globalThis.__api = {};
globalThis.fetch = async (url, init) => {
  const method = (init && init.method) || 'GET';
  const path = String(url).replace(/^.*\/api\/v1/, '');
  __requests.push([method, path]);
  const key = path.split('?')[0];
  if (method === 'GET' && key in globalThis.__api) {
    return { ok: true, status: 200, text: async () => JSON.stringify(globalThis.__api[key]) };
  }
  return { ok: false, status: 404, text: async () => '{"error":"not_found"}' };
};
Node.prototype.scrollIntoView = function () {};
Node.prototype.focus = function () {};
"""


def _panel_api(roots: list[dict[str, Any]], stats: dict[str, int]) -> dict[str, Any]:
    tree = {
        "version": 2,
        "status": "confirmed",
        "generated_at": "2026-12-29T10:39:24Z",
        "topology_version": "topo-1876",
        "stats": stats,
        "roots": roots,
        "flat": {"panels": [], "circuits": [], "devices": []},
        "notes": [],
    }
    return {
        "/topology/tree": tree,
        "/topology/v3": {
            "version_id": "topo-1876",
            "version": 1876,
            "status": "active",
            "edges": [],
            "primary_display_tree": [],
            "discovery": {
                "counts": {"candidate": 0, "provisional": 0, "structural": 0,
                           "conflicted": 0}
            },
        },
        "/endpoints": {
            "endpoints": [
                {
                    "endpoint_id": L1, "kind": "ct", "entity_id": "sensor.l1",
                    "display_name": "l1", "scope": "panel_feed",
                    "scope_status": "candidate", "panel_id": "p1", "enabled": True,
                    "created_at": "2026-12-22T11:57:39Z", "revisions": [],
                },
                {
                    "endpoint_id": L2, "kind": "ct", "entity_id": "sensor.l2",
                    "display_name": "l2", "scope": "panel_feed",
                    "scope_status": "candidate", "panel_id": "p1", "enabled": True,
                    "created_at": "2026-12-22T11:57:39Z", "revisions": [],
                },
                {
                    "endpoint_id": SUB_L1, "kind": "ct", "entity_id": "sensor.sub",
                    "display_name": "l1", "scope": "panel_feed",
                    "scope_status": "candidate", "panel_id": "p2", "enabled": True,
                    "created_at": "2026-12-22T11:57:39Z", "revisions": [],
                },
                {
                    "endpoint_id": PLUG, "kind": "smart_plug",
                    "entity_id": "sensor.plug", "display_name": "Spicy kitchen plug",
                    "scope": "single_subject", "scope_status": "confirmed",
                    "panel_id": None, "enabled": True,
                    "created_at": "2026-12-22T11:57:39Z", "revisions": [],
                },
            ]
        },
        "/status": {"learning": {}},
        "/health": {
            "status": "ok",
            "details": {
                "topology": {
                    "configured": True, "state": "candidate",
                    "structural_edges": 0, "version": "topo-1876",
                    "endpoints": 4, "edges": 0, "devices": 1,
                }
            },
        },
    }


def test_panel_renders_both_legs_chip_once_without_raw_ids() -> None:
    if not node_path():
        pytest.skip("node is not installed; the panel does not need it at runtime")
    roots = _live_roots()
    stats = placement_tree_stats(roots, endpoints=_graph().endpoints)
    api = _panel_api(roots, stats)
    program = (
        "const __errors = [];\n"
        "console.error = (...a) => __errors.push(a.map(String).join(' '));\n"
        "Node.prototype.querySelectorAll = function (sel) {\n"
        "  const cls = String(sel || '').replace(/^\\./, '');\n"
        "  const out = [];\n"
        "  const rec = (n) => { for (const c of (n.children || [])) { if (c instanceof Node) { if (String(c.className || '').split(/\\s+/).includes(cls)) out.push(c); rec(c); } } };\n"
        "  rec(this);\n"
        "  return out;\n"
        "};\n"
        "Node.prototype.focus = function () {};\n"
        "import { renderTopology } from './view-topology.js';\n"
        "import { slots } from './slots.js';\n"
        "import { state } from './core.js';\n"
        "import { topologyLearningBanner, topologyDiscoverSlot, discoverWindowSelect } from './view-discover.js';\n"
        "Object.assign(slots, { topologyLearningBanner, topologyDiscoverSlot, discoverWindowSelect,\n"
        "  runDiscovery: () => {}, reviewTopologyEdges: () => {} });\n"
        f"globalThis.__api = {lit(api)};\n"
        "const root = document.createElement('div');\n"
        "document.body.append(root);\n"
        "await renderTopology(root, new AbortController().signal);\n"
        "const walk = (n, out = []) => { if (n instanceof Node) out.push(n); for (const c of n.children || []) walk(c, out); return out; };\n"
        "const hasClass = (n, cls) => String(n.className || '').split(/\\s+/).includes(cls);\n"
        "const hiddenOf = (n) => Boolean(n && (n.hidden === true || (n.attrs && n.attrs.hidden !== undefined)));\n"
        "const visibleText = (node) => {\n"
        "  const parts = [];\n"
        "  const rec = (n) => {\n"
        "    if (!n) return;\n"
        "    if (n instanceof Node) {\n"
        "      if (hiddenOf(n)) return;\n"
        "      for (const c of n.children || []) { if (c instanceof Node) rec(c); else parts.push(String(c)); }\n"
        "      if (n._text && !(n.children || []).length) parts.push(String(n._text));\n"
        "    } else parts.push(String(n));\n"
        "  };\n"
        "  rec(node);\n"
        "  return parts.join(' ').replace(/\\s+/g, ' ').trim();\n"
        "};\n"
        "const find = (rootNode, pred) => walk(rootNode).find(pred);\n"
        "state.tree.open = new Set(); state.tree.closed = new Set();\n"
        "state.matrix.showRawIds = false;\n"
        "const plugToggle = find(root, (n) => hasClass(n, 'hier-toggle') && String(n.attrs['aria-label'] || '').includes('Spicy kitchen plug'));\n"
        "if (plugToggle) plugToggle.fire('click', { target: plugToggle, currentTarget: plugToggle });\n"
        "const rows = walk(root).filter((n) => hasClass(n, 'hier-row'));\n"
        "const visible = visibleText(root);\n"
        "const toggles = walk(root).filter((n) => hasClass(n, 'hier-toggle')).map((n) => n.dataset.key);\n"
        "console.log(JSON.stringify({\n"
        "  rows: rows.map((r) => ({ kind: r.dataset.kind, visible: visibleText(r) })),\n"
        "  visible,\n"
        "  toggles,\n"
        "  errors: __errors,\n"
        "}));\n"
    )
    out = run_esm(program, shim=EVENT_DOM_SHIM + _PANEL_FETCH)
    circuit_rows = [r for r in out["rows"] if r["kind"] == "circuit"]
    device_rows = [r for r in out["rows"] if r["kind"] == "device"]
    plug_rows = [r for r in circuit_rows if "Spicy kitchen plug" in r["visible"]]
    assert len(plug_rows) == 1, plug_rows
    device_for_plug = [r for r in device_rows if "Spicy kitchen plug" in r["visible"]]
    assert len(device_for_plug) == 1, device_for_plug
    assert CHIP in plug_rows[0]["visible"]
    visible = out["visible"]
    assert CHIP in visible
    # Raw ids stay hidden at the default Raw IDs off.
    for raw in (L2, SUB_L1, PLUG, DEVICE):
        assert raw not in visible, raw
    # No keys collide and no console errors.
    assert len(out["toggles"]) == len(set(out["toggles"]))
    assert out["errors"] == []
