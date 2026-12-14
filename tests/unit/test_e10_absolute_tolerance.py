"""The tie/containment tolerance is a small **absolute** number of watts.

A CT and a sub-meter on the same circuit disagree by a few percent, and the
user's report is the contract: the disagreement is a small absolute value, not a
share of the step.  At 9c80d80 the tolerance was ``max(TIE_TOL_W, TIE_REL_TOL *
larger)`` with ``TIE_REL_TOL = 0.20``, so it grew without bound with the step:

* two rows stepping 2000 W and 1850 W on the same transitions were reported as a
  tie (tolerance 400 W) although they differ by 150 W on every transition;
* two rows stepping 7000 W and 5800 W were a tie too (tolerance 1400 W against a
  1200 W difference);
* ``_level_outer`` could not order levels 2000 W and 1850 W at all (tolerance
  400 W), so a declared parent/child pair whose parent reads 150 W higher at
  every reading was left unordered.

The same defect makes the *containment* relation too forgiving: a row that
stepped 150 W more than another on every transition is not its container.

What must not change is the other end of the scale.  Two rows that both moved a
couple of dozen watts have not been shown to carry different loads -- a CT's own
resolution and the sub-meter disagreement live there -- so genuinely agreeing
small steps must still tie, and equal levels must still be unordered.

No database, no Home Assistant, no clock.  Values are exact.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from wattmosaic_engine.disaggregation.auto_placement import (
    _level_outer,
    plan_placements,
    reader_roles,
)
from wattmosaic_engine.ingestion.correlation import (
    EntityObservation,
    correlate,
    tie_tolerance_w,
)

ENTITY = "light.fixture"
PARENT = "ct_parent"
CHILD = "ct_child"
T0 = datetime(2026, 12, 1, 12, 0, 0, tzinfo=UTC)
NOW = datetime(2026, 12, 2, 12, 0, 0, tzinfo=UTC)
CYCLE = timedelta(minutes=20)
HALF = timedelta(minutes=10)


def cycles(
    steps: dict[str, float],
    *,
    base: dict[str, float],
    count: int = 2,
) -> list[EntityObservation]:
    """``count`` on/off cycles; each named row moves by its step on both edges."""
    observations: list[EntityObservation] = []
    for index in range(count):
        start = T0 + index * CYCLE
        before = dict(base)
        after = {ct_id: watts + steps.get(ct_id, 0.0) for ct_id, watts in base.items()}
        observations.append(
            EntityObservation(entity_id=ENTITY, at=start, was_on=True, before_w=before, after_w=after)
        )
        observations.append(
            EntityObservation(
                entity_id=ENTITY, at=start + HALF, was_on=False, before_w=after, after_w=before
            )
        )
    return observations


def _by_ct(report: object) -> dict[str, object]:
    return {match.ct_id: match for match in report.matches}  # type: ignore[attr-defined]


# --------------------------------------------------------------------------- #
# The tolerance helper itself: relative for a real load, bounded in watts.
# --------------------------------------------------------------------------- #


def test_the_tolerance_is_bounded_in_absolute_watts() -> None:
    """A 20 % share of a 2 kW step is 400 W; the tolerance must be far smaller."""
    assert tie_tolerance_w(2000.0) <= 50.0
    assert tie_tolerance_w(7000.0) <= 70.0
    assert tie_tolerance_w(10_000.0) <= 100.0
    # Monotone: a bigger step never earns a smaller tolerance than a smaller one.
    assert tie_tolerance_w(2000.0) >= tie_tolerance_w(60.0)
    # The floor still covers a CT's own resolution at a couple of watts.
    assert tie_tolerance_w(0.0) >= 2.0
    assert tie_tolerance_w(3.0) >= 2.0


# --------------------------------------------------------------------------- #
# correlate(): a 150 W / 1200 W difference is not "the same movement".
# --------------------------------------------------------------------------- #


def test_a_2000_w_and_1850_w_step_are_not_a_tie() -> None:
    """150 W apart on every transition: the tolerance must not swallow it.

    The old rule gave 0.20 x 2000 = 400 W of slack, so these two rows were
    reported as indistinguishable and the fixture could not be placed at all.
    """
    report = correlate(
        cycles({PARENT: 2000.0, CHILD: 1850.0}, base={PARENT: 5000.0, CHILD: 3000.0}),
        now=NOW,
        row_noise_w={PARENT: 1.0, CHILD: 1.0},
    )
    matches = _by_ct(report)

    assert set(matches) == {PARENT, CHILD}, f"got {sorted(matches)}"
    for ct_id, match in matches.items():
        assert match.tied_with == (), (
            f"{ct_id} was tied with {match.tied_with!r}; the rows are 150 W apart "
            "on every transition"
        )
    # The rows are separated instead: the parent stepped more on every transition,
    # so the containment relation is measured (and, as two credible rows in
    # lock-step, remains open -- that is R-6, not this test).
    assert matches[CHILD].contained_by == (PARENT,)
    assert matches[PARENT].contained_readers == (CHILD,)


def test_a_7000_w_and_5800_w_step_are_not_a_tie() -> None:
    """The old tolerance was 1400 W here, above the 1200 W measured difference."""
    report = correlate(
        cycles({PARENT: 7000.0, CHILD: 5800.0}, base={PARENT: 12_000.0, CHILD: 9000.0}),
        now=NOW,
        row_noise_w={PARENT: 1.0, CHILD: 1.0},
    )
    matches = _by_ct(report)

    assert set(matches) == {PARENT, CHILD}, f"got {sorted(matches)}"
    for ct_id, match in matches.items():
        assert match.tied_with == (), (
            f"{ct_id} was tied with {match.tied_with!r}; the rows are 1200 W apart"
        )


# --------------------------------------------------------------------------- #
# The guard: genuinely agreeing small steps must still tie.
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(("first_w", "second_w"), [(60.0, 65.0), (60.0, 56.0)])
def test_small_agreeing_steps_still_tie(first_w: float, second_w: float) -> None:
    """5 W of disagreement on a 60 W step is sensor error, not a second load."""
    report = correlate(
        cycles({PARENT: first_w, CHILD: second_w}, base={PARENT: 5000.0, CHILD: 3000.0}),
        now=NOW,
        row_noise_w={PARENT: 1.0, CHILD: 1.0},
    )
    matches = _by_ct(report)

    assert set(matches) == {PARENT, CHILD}, f"got {sorted(matches)}"
    for ct_id, match in matches.items():
        peer = CHILD if ct_id == PARENT else PARENT
        assert match.tied_with == (peer,), (
            f"{ct_id} tied with {match.tied_with!r}; a {abs(first_w - second_w):.0f} W "
            "difference at 60 W is measurement disagreement"
        )
        assert match.identifiable is False


# --------------------------------------------------------------------------- #
# _level_outer(): the measured level orders a declared pair.
# --------------------------------------------------------------------------- #


def test_level_outer_orders_2000_against_1850() -> None:
    """150 W higher at every reading is an ordering, not noise.

    The old tolerance was 0.20 x 2000 = 400 W, so the pair was unordered and a
    declared parent/child pair at these levels could not be resolved by level.
    """
    observations = cycles({PARENT: 60.0, CHILD: 60.0}, base={PARENT: 2000.0, CHILD: 1850.0})

    # The answer names the row that reads *higher*, whichever order it is asked.
    assert _level_outer(observations, PARENT, CHILD) == PARENT
    assert _level_outer(observations, CHILD, PARENT) == PARENT


def test_level_outer_orders_2000_against_300() -> None:
    observations = cycles({PARENT: 60.0, CHILD: 60.0}, base={PARENT: 2000.0, CHILD: 300.0})

    assert _level_outer(observations, PARENT, CHILD) == PARENT


def test_level_outer_leaves_equal_levels_unordered() -> None:
    """Two identical branches must never be given a direction from noise."""
    observations = cycles({PARENT: 60.0, CHILD: 60.0}, base={PARENT: 2000.0, CHILD: 2000.0})

    assert _level_outer(observations, PARENT, CHILD) is None


# --------------------------------------------------------------------------- #
# End to end: the declared pair places on the child at the child's watts.
# --------------------------------------------------------------------------- #


def test_a_declared_pair_at_2000_and_1850_places_on_the_child() -> None:
    """Both rows step the same 60 W; the levels say which one is outer.

    Before the fix the level test could not separate 2000 W from 1850 W, so the
    declared pair fell back to the ranking's arbitrary choice and the planner
    could not use the declaration to resolve the tie.
    """
    observations = cycles({PARENT: 60.0, CHILD: 60.0}, base={PARENT: 2000.0, CHILD: 1850.0})
    report = correlate(observations, now=NOW, row_noise_w={PARENT: 1.0, CHILD: 1.0})
    readers = reader_roles(
        [
            {"endpoint_id": PARENT, "kind": "ct", "scope": "branch"},
            {"endpoint_id": CHILD, "kind": "ct", "scope": "branch"},
        ]
    )

    plan = plan_placements(
        report=report,
        readers=readers,
        observations=observations,
        child_of={CHILD: PARENT},
    )

    assert [placement.reader_id for placement in plan.accepted] == [CHILD], (
        f"placed {[(p.reader_id, p.on_w) for p in plan.accepted]!r}; "
        f"refused={dict(plan.refused)!r}"
    )
    assert plan.accepted[0].on_w == pytest.approx(60.0)
