"""dev.71 item 469: the Topology view labels legacy/unpinned live diagnostics.

Live dev.70 showed ``/topology/v3`` carrying ``live_diagnostics: true`` on the
legacy unpinned version ``topo-1891`` while ``/topology/tree`` carried no such
field and the panel showed no cue, so a user could not tell that placements and
edge evidence were being recomputed from current evidence rather than pinned to
the displayed version.

These tests drive the real ``renderTopology`` under node with stubbed fetch.
"""

from __future__ import annotations

import copy

import pytest

from tests.unit.panel_harness import node_path
from tests.unit.test_panel_topology_v3 import EMPTY_TREE, _api, _render


def _require_node() -> None:
    if not node_path():
        pytest.skip("node is not installed; the panel does not need it at runtime")


def _api_with(*, tree_live=None, v3_live=None) -> dict:
    api = _api()
    tree = copy.deepcopy(EMPTY_TREE)
    if tree_live is not None:
        tree["live_diagnostics"] = tree_live
    api["/topology/tree"] = tree
    if v3_live is not None:
        api["/topology/v3"]["live_diagnostics"] = v3_live
    return api


def test_live_diagnostics_true_renders_the_unpinned_note() -> None:
    _require_node()
    out = _render(_api_with(tree_live=True, v3_live=True))
    text = out["text"]
    assert "Live diagnostics" in text
    assert "not pinned to this version" in text
    assert "recomputed from current evidence" in text


def test_live_diagnostics_from_tree_alone_renders_the_note() -> None:
    """The tree payload is the hierarchy source; its flag alone must surface."""
    _require_node()
    out = _render(_api_with(tree_live=True))
    assert "Live diagnostics" in out["text"]
    assert "not pinned to this version" in out["text"]


def test_live_diagnostics_false_renders_no_note() -> None:
    _require_node()
    out = _render(_api_with(tree_live=False, v3_live=False))
    assert "Live diagnostics" not in out["text"]
    assert "not pinned to this version" not in out["text"]


def test_older_payload_without_live_diagnostics_renders_no_note_or_crash() -> None:
    _require_node()
    out = _render(_api_with())
    assert "No topology configured" not in out["text"]
    assert "Live diagnostics" not in out["text"]
    assert "not pinned to this version" not in out["text"]
