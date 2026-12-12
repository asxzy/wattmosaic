"""RED: containment measured from watts alone must not invert a sibling scene.

Task D replaced the size comparison in ``specificity`` with a *measured*
containment relation: a row that stepped strictly more than another on every
shared transition is treated as its container, and is penalised.  That is right
for a real hierarchy (main > subpanel > branch): the smallest row that carries
the fixture is the most specific.

But ``correlate()`` has only watts and timestamps -- no topology.  Two
**independent branch circuits** switched by one scene look identical to a
parent/child pair: the bigger row "contains" the smaller on every transition.
The new term then always prefers the *smaller* row.

Measured, before and after Task D (commit 096b276), for a fixture that is a 60 W
device on its own circuit and a 20 W unrelated device on a second circuit, both
switched by the same scene::

    0743fe2  ct_own   0.783   60 W   placed ct_own  60 W     <- correct
    96b2766  ct_other 0.939   20 W   placed ct_other 20 W    <- regression

The ranking now confidently places 20 W on a 60 W fixture.  That is the same
class of wrong number as the original defect, only inverted: before, the
container was credited the sibling's watts; now the sibling is credited the
fixture's own circuit.

The honest answer for an indistinguishable pair is to *express* the ambiguity
(the existing ``tied_with`` / ``contained_readers`` marker) so the planner
refuses and the user declares the wiring -- not to pick the smaller row.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from wattmosaic_engine.disaggregation.auto_placement import ROLE_BRANCH, plan_placements
from wattmosaic_engine.ingestion.correlation import EntityObservation, correlate

ENTITY = "light.fixture"
OWN = "ct_own"
OTHER = "ct_other"
OWN_W = 60.0
OTHER_W = 20.0
T0 = datetime(2026, 12, 1, 12, 0, 0, tzinfo=UTC)
NOW = datetime(2026, 12, 2, 12, 0, 0, tzinfo=UTC)
CYCLE = timedelta(minutes=20)
HALF = timedelta(minutes=10)


def sibling_scene(
    *, own_w: float = OWN_W, other_w: float = OTHER_W, cycles: int = 2
) -> list[EntityObservation]:
    """Two independent circuits, both switched by one scene.

    ``ct_own`` carries the fixture (``own_w``); ``ct_other`` carries an unrelated
    load of ``other_w``.  Neither is nested under the other -- they are two branch
    circuits -- but from watts alone the larger looks like it contains the smaller.
    """
    observations: list[EntityObservation] = []
    for index in range(cycles):
        start = T0 + index * CYCLE
        off = {OWN: 500.0, OTHER: 100.0}
        on = {OWN: 500.0 + own_w, OTHER: 100.0 + other_w}
        observations.append(
            EntityObservation(entity_id=ENTITY, at=start, was_on=True, before_w=off, after_w=on)
        )
        observations.append(
            EntityObservation(
                entity_id=ENTITY, at=start + HALF, was_on=False, before_w=on, after_w=off
            )
        )
    return observations


def readers() -> dict[str, str]:
    return {OWN: ROLE_BRANCH, OTHER: ROLE_BRANCH}


def test_a_sibling_scene_does_not_hand_the_placement_to_the_smaller_row() -> None:
    """A 60 W fixture on its own circuit must not be attributed to a 20 W scene-mate.

    The two rows are independent circuits.  Containment cannot be inferred from
    watts alone, so the ranking must not prefer the smaller row: either it keeps
    the larger, more-specific-by-evidence row, or it reports the pair as
    indistinguishable and places nothing.  What it must never do is place 20 W.
    """
    report = correlate(
        sibling_scene(), now=NOW, row_noise_w={OWN: 1.0, OTHER: 1.0}
    )
    plan = plan_placements(report=report, readers=readers())

    if plan.accepted:
        placement = plan.accepted[0]
        assert placement.on_w == pytest.approx(OWN_W, rel=0.25), (
            f"placed {placement.on_w:.0f} W on {placement.reader_id!r} for a "
            f"{OWN_W:.0f} W fixture; the {OTHER_W:.0f} W scene-mate's circuit was "
            f"preferred. matches: "
            f"{[(m.ct_id, round(m.confidence, 3), round(m.typical_w)) for m in report.matches]}"
        )
    else:
        # Declining is the honest answer for a pair the evidence cannot separate.
        assert plan.refused.get(ENTITY), "refused without a reason"


def test_a_true_hierarchy_still_prefers_the_smallest_containing_branch() -> None:
    """Guard the fix from breaking the case Task D got right.

    main > subpanel > own circuit: the smallest row that carries the fixture is
    the correct PLACEMENT because the larger rows genuinely aggregate it.  Here
    the main row is refused by role regardless, so the branch must win.
    """
    observations: list[EntityObservation] = []
    for index in range(2):
        start = T0 + index * CYCLE
        off = {"ct_main": 2000.0, "ct_sub": 500.0, OWN: 100.0}
        on = {"ct_main": 2080.0, "ct_sub": 560.0, OWN: 120.0}
        observations.append(
            EntityObservation(entity_id=ENTITY, at=start, was_on=True, before_w=off, after_w=on)
        )
        observations.append(
            EntityObservation(
                entity_id=ENTITY, at=start + HALF, was_on=False, before_w=on, after_w=off
            )
        )
    report = correlate(
        observations, now=NOW, row_noise_w={"ct_main": 1.0, "ct_sub": 1.0, OWN: 1.0}
    )
    plan = plan_placements(
        report=report,
        readers={"ct_main": "main", "ct_sub": ROLE_BRANCH, OWN: ROLE_BRANCH},
    )

    assert plan.accepted, f"nothing placed; refused={dict(plan.refused)!r}"
    placement = plan.accepted[0]
    assert placement.reader_id == OWN, (
        f"placed on {placement.reader_id!r}; the fixture is on {OWN!r} and the "
        "larger rows are aggregating ancestors"
    )
    assert placement.on_w == pytest.approx(20.0, rel=0.25)
