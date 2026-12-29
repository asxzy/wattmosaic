"""``/topology/tree`` stats are derived from the tree the panel is actually sent.

``EngineCore.panel_tree`` replaces the legacy builder's roots with the E6
placement tree, but left ``stats`` untouched: on the 2026-12-21 live recon the
tree had 3 roots (2 circuits + an "Unplaced measurements" group holding 28
readers, max depth 4, 3 declared panels) while ``stats`` still said
``panels: 0, unplaced_circuits: 0, max_depth: 3``.  The panel prints those
numbers verbatim, so they must describe the rendered tree.

The helper is pure and counts what is drawn:

* ``panels`` -- distinct non-null ``panel_id`` of the readers in the tree.
* ``circuits`` / ``channels`` -- distinct reader ids drawn in the tree (a
  ``both_legs`` child is drawn once since dev.41 F2; the distinct-set count
  also defends against a legacy payload that repeated it).  Hardware
  disabled endpoints still have a reader node and stay in the count, just as
  the legacy builder counted every endpoint in ``graph.endpoints``.
* ``devices`` -- distinct device ids anywhere in the tree (including the
  "Unplaced devices" group; never dropped and never double counted).
* ``unplaced_devices`` -- devices under ``group:Unplaced devices:1`` (mapped
  to a reader the topology does not know).
* ``unplaced_circuits`` -- distinct circuit readers under
  ``group:Unplaced measurements:1``; a root that carries children is drawn at
  the top level and is not unplaced.
* ``max_depth`` -- deepest ``depth_hint`` drawn.
* ``feed_circuits`` -- readers whose declared scope is ``panel_feed``.
* ``duplicate_feeds`` -- active SAME_CONDUCTOR pairs whose both members are
  ``panel_feed`` readers in the tree (two monitors on one board feed).  A
  duplicate load is not a duplicate feed.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

from wattmosaic_engine.mapping.display_tree import placement_tree_stats


def _endpoint(
    endpoint_id: str,
    *,
    scope: str = "circuit",
    panel_id: str | None = None,
) -> Any:
    return SimpleNamespace(endpoint_id=endpoint_id, scope=scope, panel_id=panel_id)


def _circuit(reader: str, depth: int, children: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    return {
        "id": f"reader:{reader}",
        "kind": "circuit",
        "reader_id": reader,
        "depth_hint": depth,
        "children": children or [],
    }


def _device(device_id: str, reader: str, depth: int) -> dict[str, Any]:
    return {
        "id": f"device:{device_id}@{reader}",
        "kind": "device",
        "device_id": device_id,
        "reader_id": reader,
        "depth_hint": depth,
        "children": [],
    }


def _group(ident: str, label: str, depth: int, children: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "id": ident,
        "kind": "group",
        "label": label,
        "depth_hint": depth,
        "children": children,
    }


def test_counts_describe_the_drawn_tree_not_the_legacy_projection() -> None:
    roots = [
        _circuit("feed", 1, [_circuit("sub", 2, [_device("dev_oven", "sub", 3)])]),
        _group(
            "group:Unplaced measurements:1",
            "Unplaced measurements",
            1,
            [_circuit("lonely", 2)],
        ),
        _group(
            "group:Unplaced devices:1",
            "Unplaced devices",
            1,
            [_device("dev_ghost", "gone_reader", 2)],
        ),
    ]
    endpoints = [
        _endpoint("feed", scope="panel_feed", panel_id="panel_a"),
        _endpoint("sub", panel_id="panel_a"),
        _endpoint("lonely"),
    ]

    stats = placement_tree_stats(roots, endpoints=endpoints)

    assert stats["panels"] == 1
    assert stats["circuits"] == 3
    assert stats["channels"] == 3
    assert stats["feed_circuits"] == 1
    assert stats["devices"] == 2
    assert stats["unplaced_devices"] == 1
    assert stats["unplaced_circuits"] == 1
    assert stats["max_depth"] == 3


def test_a_legacy_both_legs_child_repeated_in_a_payload_is_counted_once() -> None:
    # Dev.41 F2: the engine now draws a both_legs child once under its primary
    # leg.  The stats helper still dedupes reader ids, so a legacy payload that
    # drew it under both parents is counted as one measurement.
    roots = [
        _circuit("meter_l1", 1, [dict(_circuit("dryer", 2), id="reader:dryer@meter_l1")]),
        _circuit("meter_l2", 1, [dict(_circuit("dryer", 2), id="reader:dryer@meter_l2")]),
    ]
    endpoints = [_endpoint("meter_l1", scope="panel_feed"), _endpoint("meter_l2", scope="panel_feed")]

    stats = placement_tree_stats(roots, endpoints=endpoints)

    assert stats["circuits"] == 3, "the duplicated dryer reader is one measurement"
    assert stats["channels"] == 3
    assert stats["feed_circuits"] == 2
    assert stats["max_depth"] == 2


def test_a_root_with_children_is_not_unplaced() -> None:
    roots = [_circuit("feed", 1, [_circuit("sub", 2)])]
    endpoints = [_endpoint("feed", scope="panel_feed"), _endpoint("sub")]

    stats = placement_tree_stats(roots, endpoints=endpoints)

    assert stats["unplaced_circuits"] == 0
    assert stats["unplaced_devices"] == 0


def test_panel_id_absent_is_not_a_panel_and_never_zero_filled() -> None:
    roots = [_circuit("a", 1), _circuit("b", 1)]
    endpoints = [_endpoint("a", panel_id=None), _endpoint("b", panel_id="panel_b")]

    stats = placement_tree_stats(roots, endpoints=endpoints)

    assert stats["panels"] == 1


def test_feed_scope_absent_metadata_counts_no_feed() -> None:
    roots = [_circuit("unknown_reader", 1)]

    stats = placement_tree_stats(roots, endpoints=[])

    assert stats["feed_circuits"] == 0
    assert stats["panels"] == 0
    assert stats["channels"] == 1


def test_duplicate_feeds_count_a_same_conductor_pair_of_drawn_feeds() -> None:
    roots = [_circuit("feed_a", 1), _circuit("feed_b", 1)]
    endpoints = [
        _endpoint("feed_a", scope="panel_feed", panel_id="panel_a"),
        _endpoint("feed_b", scope="panel_feed", panel_id="panel_b"),
    ]

    stats = placement_tree_stats(
        roots,
        endpoints=endpoints,
        same_conductor=(("feed_a", "feed_b"),),
    )

    assert stats["duplicate_feeds"] == 1
    # A pair where only one member is drawn (disabled sensor) is not a visible
    # duplicate feed in the rendered tree.
    assert (
        placement_tree_stats(
            roots[:1],
            endpoints=endpoints[:1],
            same_conductor=(("feed_a", "feed_b"),),
        )["duplicate_feeds"]
        == 0
    )


def test_a_duplicate_load_is_not_a_duplicate_feed() -> None:
    roots = [_circuit("feed_a", 1), _circuit("load_alias", 1)]
    endpoints = [
        _endpoint("feed_a", scope="panel_feed", panel_id="panel_a"),
        _endpoint("load_alias", panel_id="panel_a"),
    ]

    stats = placement_tree_stats(
        roots,
        endpoints=endpoints,
        same_conductor=(("feed_a", "load_alias"),),
    )

    assert stats["duplicate_feeds"] == 0


def test_empty_tree_reports_zeroes_and_no_depth() -> None:
    assert placement_tree_stats([], endpoints=[]) == {
        "panels": 0,
        "circuits": 0,
        "devices": 0,
        "unplaced_devices": 0,
        "unplaced_circuits": 0,
        "max_depth": 0,
        "duplicate_feeds": 0,
        "channels": 0,
        "feed_circuits": 0,
    }


def test_stats_carry_every_key_the_panel_reads() -> None:
    stats = placement_tree_stats([], endpoints=[])
    assert set(stats) == {
        "panels",
        "circuits",
        "devices",
        "unplaced_devices",
        "unplaced_circuits",
        "max_depth",
        "duplicate_feeds",
        "channels",
        "feed_circuits",
    }
