"""RED: a tie against a row that can never be placed is not an ambiguity.

The commonest Home Assistant install is two CTs: a ``main``/``panel_feed`` clamp
on the feed and one ``branch`` clamp on the circuit the fixture is on.  When the
fixture toggles, both rows genuinely move by the same watts, because the branch
is *inside* the feed -- so ``correlate()`` marks them tied, which is correct
evidence: one event cannot say which of the two rows carries the load.

But that is not a decision the planner needs the user for.  A ``main`` row
measures the whole installation and can **never** hold a fixture (the role gate at
``plan_placements`` step 3 refuses it by name, and its total is never credited).
So after removing the rows that cannot be placed, exactly one hypothesis remains,
and it is not ambiguous at all.

Measured at 9fd57ae, main 60 W + branch 60 W, one device on the branch::

    ct_b1     role=branch  tied=('ct_main',)
    ct_main   role=main    tied=('ct_b1',)
    -> REFUSED  "CT rows 'ct_b1' and 'ct_main' moved identically ... declare the
                 wiring by hand"

The user is asked to declare by hand the one thing the roles already declare.

This is not the R-3 guarantee.  R-3 forbids placing one of several rows that
*moved identically*: with two branch rows tied, the evidence genuinely does not
say which carries the load, and refusing is right (that case stays refused here).
The difference is that a tie is a set of *candidate rows*, and a row the planner
is forbidden to use was never a candidate.

The containment path already gets this right: ``_anchored_by_role`` prunes a
declared ``main`` row and places the branch (measured: main 80 W / branch 60 W
places ``ct_b1`` at 60 W today).  The tie path does no such pruning.  The fix is
to apply the same pruning to the tie, not a new mechanism.

What must not change:
* two tied **branch** rows still refuse -- the evidence really cannot decide;
* the ``main`` row's total is never credited to the fixture;
* ``correlate()`` still reports the tie.  This is a consumer decision, and the
  kernel reads no roles, so ``SwitchMatch.tied_with`` stays exactly as measured.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from wattmosaic_engine.disaggregation.auto_placement import (
    plan_placements,
    reader_roles,
)
from wattmosaic_engine.ingestion.correlation import EntityObservation, correlate

ENTITY = "light.fixture"
MAIN = "ct_main"
BRANCH = "ct_branch"
QUIET = "ct_quiet"
WAIT_W = 60.0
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
    """``count`` on/off cycles; named rows move by their step, others hold flat."""
    observations: list[EntityObservation] = []
    for index in range(count):
        start = T0 + index * CYCLE
        before = dict(base)
        after = {ct_id: base[ct_id] + step for ct_id, step in steps.items()}
        for ct_id, watts in base.items():
            after.setdefault(ct_id, watts)
        observations.append(
            EntityObservation(entity_id=ENTITY, at=start, was_on=True, before_w=before, after_w=after)
        )
        observations.append(
            EntityObservation(
                entity_id=ENTITY, at=start + HALF, was_on=False, before_w=after, after_w=before
            )
        )
    return observations


def feed_and_branch(*, extra_quiet: bool = False) -> dict[str, str]:
    spec = [
        {"endpoint_id": MAIN, "kind": "panel_main", "scope": "panel_feed"},
        {"endpoint_id": BRANCH, "kind": "ct", "scope": "branch"},
    ]
    if extra_quiet:
        spec.append({"endpoint_id": QUIET, "kind": "ct", "scope": "branch"})
    return reader_roles(spec)


def test_a_tie_against_a_main_row_places_the_branch() -> None:
    """Two CTs, one device: the feed and the branch move together.

    The ``main`` row can never hold a fixture, so it is not a rival.  One
    placeable hypothesis remains and the evidence identifies it.
    """
    report = correlate(
        cycles({MAIN: WAIT_W, BRANCH: WAIT_W}, base={MAIN: 2000.0, BRANCH: 300.0}),
        now=NOW,
        row_noise_w={MAIN: 1.0, BRANCH: 1.0},
    )
    # The evidence really is a tie, and the kernel still says so: this test is
    # about the consumer's use of it, not about re-measuring it.
    by_ct = {match.ct_id: match for match in report.matches}
    assert by_ct[BRANCH].tied_with == (MAIN,), by_ct[BRANCH].tied_with

    plan = plan_placements(report=report, readers=feed_and_branch())

    assert [placement.reader_id for placement in plan.accepted] == [BRANCH], (
        f"placed {[(p.reader_id, p.on_w) for p in plan.accepted]!r}; "
        f"refused={dict(plan.refused)!r}"
    )
    assert plan.accepted[0].on_w == pytest.approx(WAIT_W)
    assert ENTITY not in plan.unresolved, (
        "the evidence identifies the branch once the unplaceable row is removed"
    )


def test_the_main_rows_total_is_never_credited_in_the_tie() -> None:
    """Pruning a row must not adopt its wattage.

    The feed and the branch step by the same watts here, so this guards the
    shape rather than the number: whatever is placed must be the branch's own
    measurement, never the feed's aggregate.
    """
    report = correlate(
        cycles({MAIN: WAIT_W, BRANCH: WAIT_W}, base={MAIN: 2000.0, BRANCH: 300.0}),
        now=NOW,
        row_noise_w={MAIN: 1.0, BRANCH: 1.0},
    )

    plan = plan_placements(report=report, readers=feed_and_branch())

    assert plan.accepted, f"nothing placed; refused={dict(plan.refused)!r}"
    placement = plan.accepted[0]
    assert placement.reader_id != MAIN
    assert placement.on_w == pytest.approx(WAIT_W)


def test_a_tie_against_a_main_row_still_places_with_a_quiet_third_row() -> None:
    """A quiet neighbour must not turn the pruned tie back into an ambiguity."""
    report = correlate(
        cycles(
            {MAIN: WAIT_W, BRANCH: WAIT_W},
            base={MAIN: 2000.0, BRANCH: 300.0, QUIET: 100.0},
        ),
        now=NOW,
        row_noise_w={MAIN: 1.0, BRANCH: 1.0, QUIET: 1.0},
    )

    plan = plan_placements(report=report, readers=feed_and_branch(extra_quiet=True))

    assert [placement.reader_id for placement in plan.accepted] == [BRANCH], (
        f"placed {[(p.reader_id, p.on_w) for p in plan.accepted]!r}; "
        f"refused={dict(plan.refused)!r}"
    )


def test_two_tied_branch_rows_still_refuse() -> None:
    """The R-3 guarantee, unchanged: two placeable rows that moved identically.

    Both rows are real branch circuits and either could carry the fixture, so the
    event genuinely does not identify one.  Pruning must not become "any tie
    resolves to the first row".
    """
    other = "ct_branch2"
    report = correlate(
        cycles({BRANCH: WAIT_W, other: WAIT_W}, base={BRANCH: 300.0, other: 200.0}),
        now=NOW,
        row_noise_w={BRANCH: 1.0, other: 1.0},
    )
    plan = plan_placements(
        report=report,
        readers=reader_roles(
            [
                {"endpoint_id": BRANCH, "kind": "ct", "scope": "branch"},
                {"endpoint_id": other, "kind": "ct", "scope": "branch"},
            ]
        ),
    )

    assert plan.accepted == (), (
        f"a tie between two placeable rows was guessed onto "
        f"{[(p.reader_id, p.on_w) for p in plan.accepted]!r}"
    )
    assert ENTITY in plan.unresolved
    assert "moved identically" in plan.refused[ENTITY]


def test_a_containment_pair_anchored_by_main_still_places() -> None:
    """Guard the path that already works: unequal steps, feed contains branch.

    ``_anchored_by_role`` prunes the declared main row from an open containment
    and the branch places at its own step.  The tie fix must not disturb it.
    """
    report = correlate(
        cycles({MAIN: 80.0, BRANCH: WAIT_W}, base={MAIN: 2000.0, BRANCH: 300.0}),
        now=NOW,
        row_noise_w={MAIN: 1.0, BRANCH: 1.0},
    )

    plan = plan_placements(report=report, readers=feed_and_branch())

    assert [placement.reader_id for placement in plan.accepted] == [BRANCH], (
        f"placed {[(p.reader_id, p.on_w) for p in plan.accepted]!r}; "
        f"refused={dict(plan.refused)!r}"
    )
    assert plan.accepted[0].on_w == pytest.approx(WAIT_W, rel=0.05)


def test_a_role_free_tie_is_unchanged() -> None:
    """With no declared roles the planner cannot prune, so the tie still refuses.

    This is the guard against the fix quietly assuming roles exist: the pruning
    is driven by ``readers``, and a caller who declares nothing gets the old,
    honest refusal rather than a guess.
    """
    report = correlate(
        cycles({MAIN: WAIT_W, BRANCH: WAIT_W}, base={MAIN: 2000.0, BRANCH: 300.0}),
        now=NOW,
        row_noise_w={MAIN: 1.0, BRANCH: 1.0},
    )

    plan = plan_placements(report=report, readers={})

    assert plan.accepted == (), (
        f"placed {[(p.reader_id, p.on_w) for p in plan.accepted]!r} with no roles"
    )
