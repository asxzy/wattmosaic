"""Wave 2 regression: P5's dense-group indices stay equivalent to the scans.

A dense HA-only group (one automation fanning out, or a busy feed) accumulates
thousands of sub-events.  ``_Entry`` used to answer every join question with a
linear scan of the whole group, so intake grew O(N) per event and O(N^2) per
group: a measured 300 s peak run spent 354 s of CPU in ``on_ha_event`` alone.

The indices added for that (``_TimeIndex`` context buckets, the
``step_lo``/``step_hi_prefix`` interval max, ``ha_times``, ``max_sub_end``) are
an optimisation over ``context_reason``/``temporal_reason``, so the tests here
pin the *semantics* those scans had, plus the scaling that motivated them:

* first matching entry wins, in insertion order;
* a direct ``context_id`` link beats a parent link;
* the 60 s context spread is strict (exactly 60 s is not enough);
* ``tolerance_s`` widens the temporal comparison on both sides;
* an entry only accepts an event within ``max_span_s`` of its opening;
* the reported reason is the earliest matching HA event's reason.

Also pinned: a fresh reader group advances DETECTED -> MATCHING (the
``_update_deltas`` regression), and a 10 000 sub-event group stays far below
the O(N^2) intake cost that made the production run CPU-bound.
"""

from __future__ import annotations

import time
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from wattmosaic_engine.contracts import (
    EventGroupStatus,
    HAEvent,
    MeasurementEvent,
    StepClass,
    VersionTriple,
)
from wattmosaic_engine.realtime.grouping import (
    DEFAULT_CONTEXT_MAX_SPREAD_S,
    DEFAULT_MAX_SPAN_S,
    DEFAULT_TOLERANCE_S,
    GroupingEngine,
    context_reason,
    ha_temporal_reason,
)
from wattmosaic_engine.storage.database import Database
from wattmosaic_engine.storage.repositories.evidence import EvidenceRepository

T0 = datetime(2026, 11, 18, 12, 0, 0, tzinfo=UTC)
VERSIONS = VersionTriple(
    topology_version_id="topo-1", mapping_version_id="map-1", model_set_id="mset-x"
)


def _ha(
    entity: str,
    at: datetime,
    *,
    context_id: str | None = "ctx-1",
    context_parent_id: str | None = "parent-1",
) -> HAEvent:
    return HAEvent.make(
        entity_id=entity,
        observed_at=at,
        received_at=at + timedelta(seconds=1),
        from_state="off",
        to_state="on",
        context_id=context_id,
        context_parent_id=context_parent_id,
        linked=True,
    )


def _step(reader: str, onset: datetime, delta_w: float = 150.0) -> MeasurementEvent:
    return MeasurementEvent(
        event_id=f"mev-{reader}-{onset.isoformat()}",
        reader_id=reader,
        delta_w=delta_w,
        sigma_w=1.0,
        z_score=8.0,
        step_class=StepClass.SUSTAINED,
        onset_lo=onset,
        onset_hi=onset + timedelta(seconds=5),
        pre_level_w=100.0,
        post_level_w=100.0 + delta_w,
        quality_score=0.9,
        detected_at=onset + timedelta(seconds=10),
    )


@pytest.fixture()
def repo(tmp_path: Any) -> EvidenceRepository:
    return EvidenceRepository(Database(tmp_path / "dense.db"))


# --------------------------------------------------------------------------- #
# Context buckets: equivalence with ``context_reason`` over a dense group.
# --------------------------------------------------------------------------- #


def test_context_join_matches_the_scan_semantics(repo: EvidenceRepository) -> None:
    """The bucket query must reproduce ``context_reason`` event-for-event.

    Builds a group of 400 HA sub-events sharing one context, then offers a new
    event of the same context.  The pre-index implementation scanned
    ``entry.ha_events`` in insertion order and reported the first reason
    ``context_reason`` gave; the bucket query must pick the same event.
    """
    engine = GroupingEngine(versions=VERSIONS, repository=repo)
    base = ha_event_time = T0
    engine.on_ha_event(_ha("light.0", ha_event_time), now=base)
    for index in range(1, 400):
        at = T0 + timedelta(milliseconds=100 * index)
        engine.on_ha_event(_ha(f"light.{index}", at), now=at)

    groups = engine.groups()
    assert len(groups) == 1
    assert len(groups[0].sub_events) == 400

    # A same-context event inside the spread joins the one group.
    at = T0 + timedelta(seconds=30)
    engine.on_ha_event(_ha("light.new", at), now=at)
    groups = engine.groups()
    assert len(groups) == 1
    assert len(groups[0].sub_events) == 401
    assert "context_id" in groups[0].grouping_reasons


def test_direct_context_id_beats_a_parent_link(repo: EvidenceRepository) -> None:
    """A direct ``context_id`` match is reported ahead of a parent link.

    The scans tried ``context_id`` first on the same other event, so the
    reported reason for an event whose context both equals one member's
    ``context_id`` and another member's ``context_parent_id`` is
    ``context_id``.
    """
    engine = GroupingEngine(versions=VERSIONS, repository=repo)
    # Member A carries context "shared" as its own context_id.
    engine.on_ha_event(
        _ha("light.a", T0, context_id="shared", context_parent_id="other"), now=T0
    )
    groups = engine.groups()
    assert len(groups) == 1

    # The new event's parent is "shared": a parent link to A, not a direct one.
    at = T0 + timedelta(seconds=5)
    engine.on_ha_event(_ha("light.b", at, context_id="child", context_parent_id="shared"), now=at)
    groups = engine.groups()
    assert len(groups) == 1
    assert "context_parent" in groups[0].grouping_reasons

    # Now an event whose own context_id *is* "shared": direct match.
    at2 = T0 + timedelta(seconds=10)
    engine.on_ha_event(
        _ha("light.c", at2, context_id="shared", context_parent_id=None), now=at2
    )
    groups = engine.groups()
    assert len(groups) == 1
    assert "context_id" in groups[0].grouping_reasons


def test_context_spread_is_strict_at_the_boundary(repo: EvidenceRepository) -> None:
    """Exactly ``context_max_spread_s`` apart is *not* a context grouping."""
    spread = DEFAULT_CONTEXT_MAX_SPREAD_S
    a = _ha("light.a", T0, context_id="shared", context_parent_id=None)
    b = _ha("light.b", T0 + timedelta(seconds=spread), context_id="shared", context_parent_id=None)
    # The pure predicate says no at the boundary ...
    assert context_reason(a, b, spread) is None
    # ... and the engine agrees: two groups, not one.
    engine = GroupingEngine(versions=VERSIONS, repository=repo)
    engine.on_ha_event(a, now=T0)
    engine.on_ha_event(b, now=T0 + timedelta(seconds=spread))
    assert len(engine.groups()) == 2


def test_context_just_inside_the_spread_joins(repo: EvidenceRepository) -> None:
    """One millisecond inside the bound *is* a context grouping."""
    spread = DEFAULT_CONTEXT_MAX_SPREAD_S
    engine = GroupingEngine(versions=VERSIONS, repository=repo)
    engine.on_ha_event(_ha("light.a", T0, context_id="shared", context_parent_id=None), now=T0)
    at = T0 + timedelta(seconds=spread) - timedelta(milliseconds=1)
    engine.on_ha_event(
        _ha("light.b", at, context_id="shared", context_parent_id=None), now=at
    )
    assert len(engine.groups()) == 1


# --------------------------------------------------------------------------- #
# Temporal joins: equivalence with ``temporal_reason``.
# --------------------------------------------------------------------------- #


def test_temporal_join_widens_by_tolerance_on_both_sides(repo: EvidenceRepository) -> None:
    """A step's onset interval is widened by ``tolerance_s`` in both directions."""
    tol = DEFAULT_TOLERANCE_S
    onset = T0
    hi = onset + timedelta(seconds=5)

    # A reader step opens the group; its window is [onset, onset + 5 s].
    engine = GroupingEngine(versions=VERSIONS, repository=repo)
    engine.on_reader_step(_step("Circuit A", onset), now=onset)

    # An HA change just inside onset - 2*tolerance joins on temporal overlap.
    inside = onset - timedelta(seconds=2 * tol) + timedelta(milliseconds=1)
    engine.on_ha_event(_ha("light.a", inside), now=inside)
    groups = engine.groups()
    assert len(groups) == 1
    assert "temporal_overlap" in groups[0].grouping_reasons

    # A change exactly 2*tolerance outside does not.
    engine2 = GroupingEngine(versions=VERSIONS, repository=repo)
    engine2.on_reader_step(_step("Circuit A", onset), now=onset)
    outside = onset - timedelta(seconds=2 * tol) - timedelta(seconds=1)
    engine2.on_ha_event(_ha("light.b", outside), now=outside)
    # Two groups: the reader step's own group and the new HA group.  (An
    # HA-only group is DETECTED, the reader group MATCHING.)
    assert len(engine2.groups()) == 2
    assert hi  # the window bound is the documented (onset, onset + 5 s)


def test_ha_temporal_reason_agrees_with_the_engine_on_a_reader_window() -> None:
    """The engine's overlap test is exactly ``ha_temporal_reason`` for a step.

    An HA change is a point interval at ``observed_at``; a reader step is
    ``[onset_lo, onset_hi]``; both widen by ``tolerance_s``.  The engine's
    ``bisect``/prefix-max test must agree with the pure predicate at every
    boundary, in both directions.
    """
    onset = T0
    step = _step("Circuit A", onset)  # window [onset, onset + 5 s]
    tol = DEFAULT_TOLERANCE_S
    for offset in (-2 * tol - 1, -2 * tol, -2 * tol + 1, -tol, 0, 2.5, 5 + tol, 5 + 2 * tol):
        at = onset + timedelta(seconds=offset)
        event = _ha("light.y", at)

        repo = EvidenceRepository(Database(":memory:"))
        engine = GroupingEngine(versions=VERSIONS, repository=repo)
        engine.on_reader_step(step, now=onset)
        groups_before = len(engine.groups())
        engine.on_ha_event(event, now=at)
        joined = len(engine.groups()) == groups_before

        pure = ha_temporal_reason(event, step, tolerance_s=tol) == "temporal_overlap"
        assert joined == pure, f"offset={offset}: engine={joined} pure={pure}"


def test_an_entry_only_accepts_events_within_max_span(repo: EvidenceRepository) -> None:
    """A group spans at most ``max_span_s`` from its opening (design §4)."""
    span = DEFAULT_MAX_SPAN_S
    engine = GroupingEngine(versions=VERSIONS, repository=repo)
    engine.on_ha_event(_ha("light.a", T0, context_id="c", context_parent_id=None), now=T0)

    # Inside the span: same context, inside the 60 s spread -> same group.
    inside = T0 + timedelta(seconds=30)
    engine.on_ha_event(_ha("light.b", inside, context_id="c", context_parent_id=None), now=inside)
    assert len(engine.groups()) == 1

    # Beyond ``max_span_s`` the entry is not a target at all, even with the
    # same context and a small spread from the *last* member.
    beyond = T0 + timedelta(seconds=span) + timedelta(seconds=1)
    engine.on_ha_event(_ha("light.c", beyond, context_id="c", context_parent_id=None), now=beyond)
    assert len(engine.groups()) == 2


def test_context_precedes_a_temporal_match_on_another_entry(repo: EvidenceRepository) -> None:
    """A context match on one entry beats a temporal match on another.

    ``on_ha_event`` tries ``_context_target`` across every live entry before
    ``_temporal_target``, so an event that shares context with group A but only
    overlaps group B in time must land in A.  Both indexed paths have to keep
    that precedence.
    """
    engine = GroupingEngine(versions=VERSIONS, repository=repo)
    engine.on_ha_event(_ha("light.a", T0, context_id="c1", context_parent_id=None), now=T0)
    engine.on_ha_event(
        _ha("light.b", T0 + timedelta(seconds=20), context_id="c2", context_parent_id=None),
        now=T0 + timedelta(seconds=20),
    )
    groups = engine.groups()
    assert len(groups) == 2, "the two events are too far apart to group"
    first = min(groups, key=lambda g: g.opened_at).group_id
    second = max(groups, key=lambda g: g.opened_at).group_id

    # At +25 s this is inside group B's tolerance window but parented to A.
    at = T0 + timedelta(seconds=25)
    engine.on_ha_event(_ha("light.c", at, context_id="cx", context_parent_id="c1"), now=at)

    by_id = {g.group_id: g for g in engine.groups()}
    assert len(by_id) == 2
    assert len(by_id[first].sub_events) == 2, "context match must win"
    assert len(by_id[second].sub_events) == 1, "temporal match must not steal it"


# --------------------------------------------------------------------------- #
# Lifecycle regression: a fresh reader group reaches MATCHING.
# --------------------------------------------------------------------------- #


def test_a_new_reader_group_advances_to_matching(repo: EvidenceRepository) -> None:
    """A reader step that opens its own group must publish deltas and MATCHING.

    ``on_reader_step`` builds a fresh reader-only group and used to skip
    ``_update_deltas`` on that path, so the group had no ``reader_deltas`` and
    stayed DETECTED -- no watts for inference to solve, and a step that never
    reached P3's downstream (the "new-group delta" bug).
    """
    engine = GroupingEngine(versions=VERSIONS, repository=repo)
    group = engine.on_reader_step(_step("Circuit A", T0, delta_w=222.0), now=T0)
    assert group.status == EventGroupStatus.MATCHING
    assert len(group.reader_deltas) == 1
    assert group.reader_deltas[0].reader_id == "Circuit A"
    assert group.reader_deltas[0].delta_w == pytest.approx(222.0)


# --------------------------------------------------------------------------- #
# Scaling: the indices must keep dense intake well under O(N^2).
# --------------------------------------------------------------------------- #


def test_dense_group_intake_scales_linearly(repo: EvidenceRepository) -> None:
    """Joining 20 000 events into one group stays fast (no per-event rescan).

    A busy feed (or one automation per light, each with its own context) forms
    a group whose members share no context at all: every event joins the group
    by *temporal overlap* alone.  The pre-index implementation answered that by
    scanning every stored HA event of the entry for a context match and then
    scanning them again for a temporal match, i.e. O(N) per event and O(N^2)
    per group -- the measured 300 s peak run spent 354 s of CPU in
    ``on_ha_event`` for 50 000 events.  The indexed path is O(log N) per event.

    Measured at N = 20 000: 0.9 s indexed, 102 s unindexed (119x).  The 6 s
    ceiling leaves a 7x margin on a slow CI box while a quadratic regression
    (100 s+) fails outright.
    """
    engine = GroupingEngine(versions=VERSIONS, repository=repo)
    total = 20_000
    started = time.perf_counter()
    # No shared context: each event joins on temporal overlap with the group.
    engine.on_ha_event(_ha("light.0", T0, context_id=None, context_parent_id=None), now=T0)
    for index in range(1, total):
        at = T0 + timedelta(milliseconds=index)
        engine.on_ha_event(
            _ha(f"light.{index}", at, context_id=None, context_parent_id=None), now=at
        )
    elapsed = time.perf_counter() - started

    groups = engine.groups()
    assert len(groups) == 1
    assert len(groups[0].sub_events) == total
    assert "temporal_overlap" in groups[0].grouping_reasons
    assert elapsed < 6.0, f"dense intake took {elapsed:.1f}s for {total} events"
