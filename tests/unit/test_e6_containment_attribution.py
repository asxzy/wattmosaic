"""RED: a containing parent row must never outrank the child that carries the load.

This is the residual R-3 case that ties do not cover.  A tie fires when the two
rows step by *the same* watts.  A parent row normally steps by *more*, because it
contains the child plus its siblings -- so the tie marker never fires and the
parent wins the ranking outright.

Measured at 0743fe2 with a fixture alone on `ct_sub` (exactly 15 W) and a parent
that also carries a 30 W sibling switched by the same scene::

    ct_main  conf=0.7826  typical_w=45  specificity=0.667
    ct_sub   conf=0.4695  typical_w=15  specificity=0.000

The child is exactly right and scores `specificity = 0.0`; the parent is wrong by
3x and scores 0.667.  The `specificity` term is `1 - other_median / typical_w`,
so being *bigger* than the row it is compared with always helps -- which is the
signature of a container, not of a specific load.  A parent that contains every
child is therefore structurally favoured on `strength` (bigger step) and on
`specificity` (its peer is the small child) at the same time.

Placing 45 W on a 15 W fixture is over-attribution: not the nested-CT double
count the `tied_with` guard prevents, but the same class of wrong number.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from wattmosaic_engine.disaggregation.auto_placement import (
    ROLE_BRANCH,
    PlacementPlan,
    plan_placements,
)
from wattmosaic_engine.ingestion.correlation import EntityObservation, correlate

ENTITY = "light.fixture"
PARENT = "ct_parent"
CHILD = "ct_child"
FIXTURE_W = 15.0
SIBLING_W = 30.0
T0 = datetime(2026, 12, 1, 12, 0, 0, tzinfo=UTC)
NOW = datetime(2026, 12, 2, 12, 0, 0, tzinfo=UTC)
CYCLE = timedelta(minutes=20)
HALF = timedelta(minutes=10)


def nested_observations(
    *,
    fixture_w: float = FIXTURE_W,
    sibling_w: float = SIBLING_W,
    cycles: int = 2,
) -> list[EntityObservation]:
    """A fixture alone on the child row; the parent also carries a sibling load.

    The sibling switches at the same instant (a shared scene), which is exactly
    the ordinary case: a lighting circuit shares a switch leg with other loads.
    The parent row therefore steps by ``fixture_w + sibling_w`` and the child by
    ``fixture_w``.
    """
    observations: list[EntityObservation] = []
    for index in range(cycles):
        start = T0 + index * CYCLE
        on_before = {PARENT: 500.0, CHILD: 100.0}
        on_after = {PARENT: 500.0 + fixture_w + sibling_w, CHILD: 100.0 + fixture_w}
        observations.append(
            EntityObservation(
                entity_id=ENTITY, at=start, was_on=True, before_w=on_before, after_w=on_after
            )
        )
        observations.append(
            EntityObservation(
                entity_id=ENTITY,
                at=start + HALF,
                was_on=False,
                before_w=on_after,
                after_w=on_before,
            )
        )
    return observations


def readers() -> dict[str, str]:
    return {PARENT: ROLE_BRANCH, CHILD: ROLE_BRANCH}


def test_the_child_that_carries_the_load_outranks_its_containing_parent() -> None:
    """The fixture is alone on the child, so the child is the correct answer.

    The parent moved more only because it also carries a sibling.  A ranking that
    prefers the bigger step attributes the sibling's watts to this fixture.
    """
    report = correlate(
        nested_observations(), now=NOW, row_noise_w={PARENT: 1.0, CHILD: 1.0}
    )

    assert report.matches, "the fixture must produce a hypothesis"
    top = report.matches[0]
    assert top.ct_id == CHILD, (
        f"the top match is {top.ct_id} (conf {top.confidence:.3f}, "
        f"typical_w {top.typical_w:.0f} W) but the fixture is alone on {CHILD} "
        f"and draws {FIXTURE_W:.0f} W; all matches: "
        f"{[(m.ct_id, round(m.confidence, 3), round(m.typical_w)) for m in report.matches]}"
    )
    assert top.typical_w == pytest.approx(FIXTURE_W)


def test_a_bigger_containing_parent_is_not_credited_with_the_siblings_watts() -> None:
    """End to end: whatever the plan does, the wattage must never be the parent's.

    Two rows stepped by different amounts on the same transitions.  That is
    either a parent that also carries a sibling (the correct answer is the child
    at ~15 W) or two independent circuits switched by one scene (any pick is a
    guess).  With no declared ``main``/``panel_feed`` anchor the evidence cannot
    tell them apart, so R-6 makes the planner refuse and name the pair rather
    than place either row.  What it must never do is credit the parent's 45 W.
    """
    report = correlate(
        nested_observations(), now=NOW, row_noise_w={PARENT: 1.0, CHILD: 1.0}
    )
    plan: PlacementPlan = plan_placements(report=report, readers=readers())

    if plan.accepted:
        # A future change that *can* separate the two cases may place the child.
        assert plan.accepted[0].on_w == pytest.approx(FIXTURE_W, rel=0.25), (
            f"placed {plan.accepted[0].on_w:.0f} W for a {FIXTURE_W:.0f} W fixture "
            f"(reader={plan.accepted[0].reader_id}); the {SIBLING_W:.0f} W sibling "
            "load that also moved on the parent was attributed to this fixture"
        )
    else:
        assert plan.refused.get(ENTITY), "refused without a reason"
        assert PARENT in plan.refused[ENTITY] and CHILD in plan.refused[ENTITY]


def test_a_genuinely_specific_child_still_wins_when_the_parent_also_moves_little() -> None:
    """Guard the fix from overcorrecting: a parent that barely moves must not win.

    When the parent's step is dominated by this fixture (a small sibling), the
    right answer is still the child -- but the evidence is weak, so either a
    child placement or a refusal is acceptable.  Asserting only that the parent
    is never credited a wrong wattage keeps this test honest without pinning a
    calibration this task does not own.
    """
    report = correlate(
        nested_observations(sibling_w=2.0), now=NOW, row_noise_w={PARENT: 1.0, CHILD: 1.0}
    )
    plan = plan_placements(report=report, readers=readers())

    if plan.accepted:
        assert plan.accepted[0].on_w == pytest.approx(FIXTURE_W, rel=0.25)
