"""E6 §4: inferred SAME_CONDUCTOR from an affine copy, not co-sampled.

A co-sampled pair of readers that passes the fit is a balanced 240 V pair, not
a duplicate.  The fitted slope and offset are exposed as diagnostics.
"""

from __future__ import annotations

import numpy as np
from wattmosaic_engine.contracts import RelationType, TopologyEdgeState
from wattmosaic_engine.electrical.topology_inference import (
    co_sampled,
    detect_inferred_duplicates,
    inferred_duplicate_details,
)


def _days(n: int = 1500) -> list[float]:
    """n 2-minute buckets of a lively synthetic load."""
    rng = np.random.default_rng(3)
    return (300 + 100 * np.sin(np.arange(n) / 30.0) + rng.normal(0, 2, n)).tolist()


def test_co_sampled_timestamp_check() -> None:
    stamps = [float(i * 60) for i in range(100)]
    assert co_sampled(stamps, [t + 1 for t in stamps]) is True
    assert co_sampled(stamps, [t + 7 for t in stamps]) is False


def test_affine_copy_becomes_inferred_same_conductor() -> None:
    a = _days()
    # An affine copy: slope 0.95, offset +100 W (VEC-style), not co-sampled.
    b = [0.95 * x + 100 for x in a]
    series = {"main": a, "copy": b}
    edges = detect_inferred_duplicates(series)
    assert len(edges) == 1
    edge = edges[0]
    assert edge.relation == RelationType.SAME_CONDUCTOR
    assert edge.declared_by == "inference"
    assert edge.lifecycle == TopologyEdgeState.CANDIDATE
    detail = inferred_duplicate_details(series)[("copy", "main")]
    assert 0.9 <= detail["slope"] <= 1.1
    assert abs(detail["offset"]) <= 150
    assert detail["correlation"] >= 0.985


def test_co_sampled_pair_is_not_a_duplicate() -> None:
    a = _days()
    b = [0.98 * x + 20 for x in a]
    stamps_a = [float(i * 120) for i in range(len(a))]
    stamps_b = [t + 1 for t in stamps_a]
    edges = detect_inferred_duplicates(
        {"main": a, "leg": b},
        timestamps={"main": stamps_a, "leg": stamps_b},
    )
    assert edges == []


def test_each_reader_is_others_best_match() -> None:
    """A third reader that matches one copy better breaks the mutual pair."""
    a = _days()
    # Give each copy its own independent noise.  If both were exact affine
    # transforms of `main` their correlations would all be 1.0 in exact
    # arithmetic, so which pair looked like the "best match" would depend on
    # floating-point rounding.  With noise the ordering is real: `closer`
    # tracks `main` more tightly than `copy` does.
    copy_rng = np.random.default_rng(11)
    closer_rng = np.random.default_rng(13)
    copy = [0.97 * x + 10 + float(copy_rng.normal(0, 12.0)) for x in a]
    closer = [0.995 * x + 2 + float(closer_rng.normal(0, 1.0)) for x in a]
    edges = detect_inferred_duplicates(
        {"main": a, "copy": copy, "closer": closer},
    )
    pair_ids = {frozenset((e.source_endpoint_id, e.target_endpoint_id)) for e in edges}
    # `main` is not `copy`'s best match (`closer` is), so the main/copy pair is
    # rejected; only mutual best matches become inferred duplicates.
    assert frozenset(("main", "copy")) not in pair_ids
    assert frozenset(("main", "closer")) in pair_ids


def test_unequal_length_series_do_not_raise_key_error() -> None:
    """Direct callers may pass a shorter row: it is padded as absent, not raised."""
    from wattmosaic_engine.electrical.topology_inference import _aligned_series

    aligned = _aligned_series(
        {"main": np.arange(6, dtype=float), "copy": np.arange(4, dtype=float) * 0.95 + 100}
    )
    assert set(aligned) == {"main", "copy"}
    assert len(aligned["main"]) == len(aligned["copy"]) == 6
    assert np.isnan(aligned["copy"][4]) and np.isnan(aligned["copy"][5])
    assert detect_inferred_duplicates({"main": np.arange(6.0), "copy": np.arange(4.0)}) == []


def test_30s_grid_uses_120s_means_and_full_day_overlap() -> None:
    """A 30 s aligned grid is averaged 4 samples per 2-minute bucket."""
    from wattmosaic_engine.electrical.topology_inference import _two_minute_bucket_means
    from wattmosaic_engine.electrical.topology_resolve import AlignedSeries

    n = 4 * 720 + 40  # one day of 2-minute buckets on a 30 s grid, plus margin
    rng = np.random.default_rng(5)
    base = 300.0 + 100.0 * np.sin(np.arange(n) / 60.0) + rng.normal(0, 2, n)
    copy = 0.95 * base + 100.0
    series = AlignedSeries(
        {"main": base, "copy": copy},
        step_s=30.0,
        start_ts=0.0,
    )
    means = _two_minute_bucket_means(series, timestamps=None)
    assert len(means["main"]) == int(np.ceil(n / 4))
    edges = detect_inferred_duplicates(series)
    assert len(edges) == 1
    assert edges[0].source_endpoint_id == "copy"
    assert edges[0].target_endpoint_id == "main"
    details = inferred_duplicate_details(series)
    detail = details[("copy", "main")]
    assert 0.9 <= detail["slope"] <= 1.1
    assert abs(detail["offset"]) <= 150
    assert detail["correlation"] >= 0.985


def test_timestamp_bucketing_counts_a_full_day_of_samples() -> None:
    """Raw 60 s samples with 120 s timestamps give 2-minute means by wall clock."""
    n = 1500
    rng = np.random.default_rng(7)
    base = (300.0 + 100.0 * np.sin(np.arange(n) / 30.0) + rng.normal(0, 2, n)).tolist()
    copy = [0.95 * x + 100.0 for x in base]
    stamps = [float(120 * i) for i in range(n)]
    copy_stamps = [stamp + 37.0 for stamp in stamps]  # different monitor, not co-sampled
    edges = detect_inferred_duplicates(
        {"main": base, "copy": copy},
        timestamps={"main": stamps, "copy": copy_stamps},
    )
    assert len(edges) == 1
    # Only 23 h of buckets on a 2-minute cadence must not qualify.
    short_stamps = [float(120 * i) for i in range(690)]
    short_copy = [stamp + 37.0 for stamp in short_stamps]
    short = detect_inferred_duplicates(
        {"main": base[:690], "copy": copy[:690]},
        timestamps={"main": short_stamps, "copy": short_copy},
    )
    assert short == []


def _observation_records(series: dict[str, list[float]], offsets: dict[str, float]) -> list[dict]:
    """HB §17-shaped observation records: one sample per reader per minute."""
    from datetime import UTC, datetime, timedelta

    start = datetime(2026, 1, 1, tzinfo=UTC)
    length = len(next(iter(series.values())))
    records = []
    for index in range(length):
        stamp = start + timedelta(seconds=60 * index)
        samples = {
            reader: {
                "value_w": float(values[index]),
                "state_timestamp": (stamp + timedelta(seconds=offsets.get(reader, 0.0))).isoformat(),
            }
            for reader, values in series.items()
        }
        records.append({"timestamp": stamp.isoformat(), "reader_samples": samples})
    return records


def _same_conductor_pairs(view: object) -> set[frozenset[str]]:
    return {
        frozenset((edge.source_endpoint_id, edge.target_endpoint_id))
        for edge in view.edges  # type: ignore[attr-defined]
        if str(getattr(edge.relation, "value", edge.relation)) == "same_conductor"
    }


def test_legacy_infer_topology_never_calls_cosampled_legs_a_duplicate() -> None:
    """E6 §4/§6: two legs of one monitor publish together and are not a copy.

    Regression: ``infer_topology`` ran the duplicate detectors on the aligned
    (forward-filled) grid with no timestamps, so a balanced 240 V pair -- an
    exact affine copy of itself -- was reported as SAME_CONDUCTOR.
    """
    from wattmosaic_engine.electrical.topology_inference import infer_topology

    rng = np.random.default_rng(3)
    n = 1440
    base = (300 + 100 * np.sin(np.arange(n) / 30.0) + rng.normal(0, 2, n)).tolist()
    legs = [0.95 * x + 100 for x in base]
    view = infer_topology(
        _observation_records({"meter_l1": base, "meter_l2": legs}, {"meter_l1": 0.0, "meter_l2": 1.0})
    )
    assert _same_conductor_pairs(view) == frozenset()


def test_legacy_infer_topology_keeps_a_non_cosampled_affine_copy() -> None:
    """A second monitor on the same conductor is a real duplicate (E6 §4)."""
    from wattmosaic_engine.electrical.topology_inference import infer_topology

    rng = np.random.default_rng(3)
    n = 1440
    base = (300 + 100 * np.sin(np.arange(n) / 30.0) + rng.normal(0, 2, n)).tolist()
    copy = [0.95 * x + 100 for x in base]
    view = infer_topology(
        _observation_records({"main": base, "copy": copy}, {"main": 0.0, "copy": 37.0})
    )
    assert _same_conductor_pairs(view) == {frozenset(("copy", "main"))}
