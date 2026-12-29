"""Item 219 (dev.39) panel side: Included meters excludes nested placed readers.

The engine's shared root definition drops a reader the active placement tree
draws under another reader (``parent`` or ``both_legs``) from ``main_w``.
The Overview reconciliation card used to list every L1 panel's direct reader
from the Matrix column tree, so the live layout showed Refoss sub panel L1
under Included meters even though mains excluded it.  With the topology tree
passed in, the card must drop placed children (and disabled sensors) and name
the nested reader in the nested-readers note; with no placement data the old
matrix-column fallback is unchanged.

Every test executes the real shipped ES module under node.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

from tests.unit.panel_harness import EVENT_DOM_SHIM, lit, node_path, run_esm

REPO_ROOT = Path(__file__).resolve().parents[2]
DEV30_DIR = REPO_ROOT / "tests" / "fixtures" / "v3_live_dev30_2026-12-27"


def _load(name: str) -> dict:
    return json.loads((DEV30_DIR / f"{name}.json").read_text(encoding="utf-8"))


def _require_node() -> None:
    if not node_path():
        pytest.skip("node is not installed; the panel does not need it at runtime")


_WALK = r"""
const __walk = (n, out = []) => {
  if (!n) return out;
  out.push(n);
  for (const c of n.children || []) if (c instanceof Node) __walk(c, out);
  return out;
};
const __hasClass = (n, cls) => String((n && n.className) || '').split(/\s+/).includes(cls);
const __hidden = (n) => Boolean(n && (n.attrs && n.attrs.hidden !== undefined || n.hidden === true));
const __visibleText = (n) => {
  if (!n) return '';
  if (__hidden(n)) return '';
  let out = n._text || '';
  for (const c of n.children || []) {
    if (typeof c === 'string') out += ' ' + c;
    else if (c instanceof Node) out += ' ' + __visibleText(c);
  }
  return out.replace(/\s+/g, ' ').trim();
};
const __card = (root, title) => __walk(root).find((n) => {
  if (!__hasClass(n, 'card')) return false;
  const head = (n.children || []).find((c) => __hasClass(c, 'card-head'));
  return head && __walk(head).some((c) => c.tagName === 'h2' && c.textContent === title);
});
"""

_FETCH = r"""
globalThis.__api = globalThis.__api || {};
globalThis.fetch = async (url) => {
  const path = String(url).replace(/^.*\/api\/v1/, '');
  const key = path.split('?')[0];
  if (key in globalThis.__api && globalThis.__api[key] !== null) {
    const value = globalThis.__api[key];
    return { ok: true, status: 200, text: async () => JSON.stringify(value) };
  }
  return { ok: false, status: 404, text: async () => '{"error":"not_found"}' };
};
"""


def _synthetic_matrix() -> dict:
    """Three top-level L1 panels each with one direct reader (lived shape)."""

    def panel(label: str, reader_id: str, value: float) -> dict:
        return {
            "kind": "panel",
            "level": "L1",
            "label": label,
            "children": [
                {"kind": "reader", "level": "L4", "label": label, "reader_id": reader_id, "children": []}
            ],
        }

    return {
        "columns": [
            {
                "kind": "domain",
                "level": "L0",
                "label": "Electrical measurement domain",
                "children": [
                    panel("Refoss main panel L1", "refoss_main_panel_l1", 7051.948),
                    panel("Refoss main panel L2", "refoss_main_panel_l2", 6556.979),
                    panel("Refoss sub panel L1", "refoss_sub_panel_l1", 268.595),
                ],
            }
        ],
        "reader_totals": {
            "refoss_main_panel_l1": {"measured_w": 7051.948},
            "refoss_main_panel_l2": {"measured_w": 6556.979},
            "refoss_sub_panel_l1": {"measured_w": 268.595},
        },
    }


def _recon() -> dict:
    return {
        "main_w": 13608.927,
        "identified_w": 0.1,
        "group_w": 0.0,
        "unknown_w": 4.929969187692576,
        "residual_w": 13428.903,
        "export_w": None,
        "meter_spread_w": None,
    }


def _tree(placements: dict | None) -> dict:
    return {"placements": placements or {}, "disabled_sensors": []}


def _card_text(matrix: dict, tree: dict | None, recon: dict | None = None) -> str:
    program = (
        _WALK
        + "import { reconciliationCard } from './view-overview.js';\n"
        + "const card = reconciliationCard("
        + lit(recon or _recon())
        + ", null, "
        + lit(matrix)
        + ", "
        + lit(tree)
        + ");\n"
        + "console.log(JSON.stringify({ text: __visibleText(card) }));\n"
    )
    return run_esm(program, shim=EVENT_DOM_SHIM)["text"]


def test_placed_child_reader_is_excluded_from_included_meters_and_named_nested() -> None:
    _require_node()
    tree = _tree(
        {
            "refoss_main_panel_l1": {"parent": None, "both_legs": []},
            "refoss_main_panel_l2": {"parent": None, "both_legs": []},
            "refoss_sub_panel_l1": {
                "parent": "refoss_main_panel_l2",
                "both_legs": [],
            },
        }
    )
    text = _card_text(_synthetic_matrix(), tree)
    assert "Measured mains (all root CTs)" in text
    assert "13,609 W" in text
    assert "Included meters" in text
    assert "Refoss main panel L1 7,052 W" in text, text
    assert "Refoss main panel L2 6,557 W" in text, text
    # The nested reader is measured, listed as nested, and never in mains.
    included = text.split("Included meters", 1)[1].split("Identified", 1)[0]
    assert "Refoss sub panel L1" not in included, included
    assert (
        "Nested readers (e.g. Refoss sub panel L1, 269 W) sit inside a listed root meter"
    ) in text, text


def test_low_confidence_placement_keeps_the_reader_in_included_meters() -> None:
    """Item 222: a low band placement must not nest or name a root as nested."""
    _require_node()
    tree = _tree(
        {
            "refoss_main_panel_l1": {"parent": None, "band": "unplaced", "both_legs": []},
            "refoss_main_panel_l2": {
                "parent": "refoss_main_panel_kitchen_plug_ct2",
                "band": "low",
                "score": 0.0,
                "reason": "low_confidence",
                "both_legs": [],
            },
            "refoss_sub_panel_l1": {"parent": None, "band": "unplaced", "both_legs": []},
        }
    )
    text = _card_text(_synthetic_matrix(), tree)
    included = text.split("Included meters", 1)[1].split("Identified", 1)[0]
    assert "Refoss main panel L1 7,052 W" in included, included
    assert "Refoss main panel L2 6,557 W" in included, included
    assert "Nested readers" not in text, text


def test_high_band_placement_still_nests_the_reader() -> None:
    """Item 222: confident high-band placement keeps item 219 nesting behaviour."""
    _require_node()
    tree = _tree(
        {
            "refoss_main_panel_l1": {"parent": None, "band": "unplaced", "both_legs": []},
            "refoss_main_panel_l2": {"parent": None, "band": "unplaced", "both_legs": []},
            "refoss_sub_panel_l1": {
                "parent": "refoss_main_panel_l2",
                "band": "high",
                "score": 0.5,
                "reason": "structural",
                "both_legs": [],
            },
        }
    )
    text = _card_text(_synthetic_matrix(), tree)
    included = text.split("Included meters", 1)[1].split("Identified", 1)[0]
    assert "Refoss main panel L1 7,052 W" in included, included
    assert "Refoss main panel L2 6,557 W" in included, included
    assert "Refoss sub panel L1" not in included, included
    assert "Nested readers (e.g. Refoss sub panel L1, 269 W)" in text, text


def test_no_placements_keeps_the_old_included_meters_behaviour() -> None:
    _require_node()
    matrix = _synthetic_matrix()
    legacy = _card_text(matrix, None)
    empty = _card_text(matrix, _tree({}))
    for text in (legacy, empty):
        assert "Included meters" in text
        assert "Refoss main panel L1 7,052 W" in text, text
        assert "Refoss main panel L2 6,557 W" in text, text
        assert "Refoss sub panel L1 269 W" in text, text
        assert "Nested readers" not in text, text


def test_both_legs_and_disabled_readers_are_excluded_from_included_meters() -> None:
    _require_node()
    both = _tree(
        {
            "refoss_sub_panel_l1": {
                "parent": None,
                "both_legs": ["refoss_main_panel_l1", "refoss_main_panel_l2"],
            }
        }
    )
    text = _card_text(_synthetic_matrix(), both)
    included = text.split("Included meters", 1)[1].split("Identified", 1)[0]
    assert "Refoss sub panel L1" not in included, included
    assert "Nested readers (e.g. Refoss sub panel L1, 269 W)" in text, text

    disabled = _tree({"refoss_sub_panel_l1": {"parent": None, "both_legs": []}})
    disabled["disabled_sensors"] = ["refoss_sub_panel_l1"]
    text = _card_text(_synthetic_matrix(), disabled)
    included = text.split("Included meters", 1)[1].split("Identified", 1)[0]
    assert "Refoss sub panel L1" not in included, included
    # Disabled sensors are not advertised as nested measured readers either.
    assert "Nested readers" not in text, text


def test_placed_child_of_non_root_is_dropped_only_when_it_was_a_listed_root() -> None:
    _require_node()
    # An unplaced non-root reader is never added to Included meters; the
    # placement helper is one-way like the engine's shared root definition.
    tree = _tree(
        {
            "some_unlisted_child": {"parent": "refoss_main_panel_l1", "both_legs": []},
        }
    )
    text = _card_text(_synthetic_matrix(), tree)
    included = text.split("Included meters", 1)[1].split("Identified", 1)[0]
    assert "Refoss main panel L1 7,052 W" in included, included
    assert "Refoss main panel L2 6,557 W" in included, included
    assert "Refoss sub panel L1 269 W" in included, included
    # Unknown/unmeasured placement record adds no nested row.
    assert "some_unlisted_child" not in text, text


def _api(tree: dict | None, snapshot: dict) -> dict:
    dev30 = {
        name: _load(name)
        for name in (
            "health", "status", "snapshot", "devices", "matrix", "endpoints",
            "residuals", "quality", "diagnostics", "topology_tree",
        )
    }
    api = {
        "/health": dev30["health"],
        "/status": dev30["status"],
        "/snapshot": snapshot,
        "/devices": dev30["devices"],
        "/matrix": dev30["matrix"],
        "/endpoints": dev30["endpoints"],
        "/residuals": dev30["residuals"],
        "/quality": dev30["quality"],
        "/diagnostics": dev30["diagnostics"],
    }
    if tree is not None:
        api["/topology/tree"] = tree
    return api


def _render_overview(tree: dict | None) -> str:
    snapshot = copy.deepcopy(_load("snapshot"))
    snapshot["reconciliation"] = {
        **snapshot["reconciliation"],
        "main_w": 2205.475,
        "residual_w": 2195.588,
    }
    api = _api(tree, snapshot)
    program = (
        _FETCH
        + _WALK
        + "import { renderOverview } from './view-overview.js';\n"
        + f"globalThis.__api = {lit(api)};\n"
        + "const root = document.createElement('div');\n"
        + "document.body.append(root);\n"
        + "await renderOverview(root, new AbortController().signal);\n"
        + "const recon = __card(root, 'Reconciliation');\n"
        + "console.log(JSON.stringify({ text: __visibleText(recon) }));\n"
    )
    return run_esm(program, shim=EVENT_DOM_SHIM)["text"]


def test_overview_render_uses_topology_tree_placements_for_included_meters() -> None:
    _require_node()
    with_tree = _render_overview(_load("topology_tree"))
    included = with_tree.split("Included meters", 1)[1].split("Identified", 1)[0]
    assert "2,205 W" in with_tree, with_tree[:1200]
    assert "Refoss main panel L1 1,703 W" in included, included
    assert "Refoss main panel L2 503 W" in included, included
    assert "Refoss sub panel L1" not in included, included
    assert "Nested readers (e.g. Refoss sub panel L2, 1,005 W)" in with_tree, with_tree[:1500]

    # No `/topology/tree` route (older engine): the old direct L1 reader list
    # still includes Refoss sub panel L1, matching the old snapshot payload.
    without_tree = _render_overview(None)
    old_included = without_tree.split("Included meters", 1)[1].split("Identified", 1)[0]
    assert "Refoss sub panel L1 317 W" in old_included, old_included
