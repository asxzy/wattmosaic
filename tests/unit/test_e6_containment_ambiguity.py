"""R-6: a containment measured from watts alone is a hypothesis, not a hierarchy.

Task D replaced the size comparison in ``specificity`` with a *measured*
containment relation: a row that stepped strictly more than another on every
shared transition is treated as its container and penalised.  The problem Task D
was given -- a parent that carries a child plus a sibling outranking the child --
is fixed, and that fix is still pinned in ``test_e6_containment_ranking.py``.

But ``correlate()`` has only watts and timestamps, and two **independent branch
circuits switched by one scene** produce exactly the same evidence as a
parent/child pair: the larger row "contains" the smaller on every transition.
Because a container is penalised, the term then always prefers the *smaller* row,
so a 60 W fixture on its own circuit loses to a 20 W scene-mate::

    0743fe2 (before Task D)  ct_own   0.783  60 W  -> placed ct_own   60 W   correct
    96b2766 (after Task D)   ct_other 0.939  20 W  -> placed ct_other 20 W   regression

Task E's RED contract (``test_e6_sibling_scene_attribution.py``) is the defect.
This file pins the fix: an uncorroborated two-row containment is *expressed* as
an ambiguity (``SwitchMatch.containment_open`` / ``contained_by``) so the planner
refuses and names both rows, exactly as the existing ``tied_with`` marker does
for two rows that move by the same watts (design §8a R-6, DEC-19, HB §18).

What separates a hierarchy from a scene in this evidence is *shape*.  A hierarchy
sums loads along a chain of three or more readers; a scene is two circuits moving
together.  So a chain is corroborated and decides, and a bare pair is open and
refuses.  Every test below fails before the fix.

No database, no Home Assistant, no clock.  Values are exact and noise-free except
where a test deliberately sets a noise floor.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from wattmosaic_engine.disaggregation.auto_placement import (
    ROLE_BRANCH,
    plan_placements,
    reader_roles,
)
from wattmosaic_engine.ingestion.correlation import (
    SwitchMatch,
    correlate,
)

ENTITY = "light.fixture"
OWN = "ct_own"
OTHER = "ct_other"
MAIN = "ct_main"
SUB = "ct_sub"
T0 = datetime(2026, 12, 1, 12, 0, 0, tzinfo=UTC)
NOW = datetime(2026, 12, 2, 12, 0, 0, tzinfo=UTC)
CYCLE = timedelta(minutes=20)
HALF = timedelta(minutes=10)


def _cycles(
    steps: dict[str, float],
    *,
    base: dict[str, float] | None = None,
    count: int = 2,
) -> list:
    """``count`` on/off cycles in which every named row moves by its own step.

    A row named only in ``base`` is measured on every transition and holds flat,
    which keeps it a quiet neighbour rather than a hypothesis.  A row named in
    neither is absent, exactly as a change-only channel is.
    """
    from wattmosaic_engine.ingestion.correlation import EntityObservation

    floor = base or {ct_id: 100.0 for ct_id in steps}
    observations: list[EntityObservation] = []
    for index in range(count):
        start = T0 + index * CYCLE
        before = dict(floor)
        after = {ct_id: floor[ct_id] + step for ct_id, step in steps.items()}
        for ct_id, watts in floor.items():
            after.setdefault(ct_id, watts)
        observations.append(
            EntityObservation(
                entity_id=ENTITY, at=start, was_on=True, before_w=before, after_w=after
            )
        )
        observations.append(
            EntityObservation(
                entity_id=ENTITY,
                at=start + HALF,
                was_on=False,
                before_w=after,
                after_w=before,
            )
        )
    return observations


def _branch(*ct_ids: str) -> dict[str, str]:
    return reader_roles(
        [{"endpoint_id": ct_id, "kind": "ct", "scope": "branch"} for ct_id in ct_ids]
    )


def _by_ct(matches: tuple[SwitchMatch, ...]) -> dict[str, SwitchMatch]:
    return {match.ct_id: match for match in matches}


# --------------------------------------------------------------------------- #
# The sibling scene: two independent circuits on one switch
# --------------------------------------------------------------------------- #


def test_a_sibling_scene_is_an_open_containment_not_a_confident_smaller_row() -> None:
    """A 60 W fixture and a 20 W scene-mate are not a hierarchy, and must not rank as one.

    The evidence is a bare pair: both rows answer every transition and the larger
    steps by exactly 3x the smaller.  That is the same shape a parent/child pair
    produces, so the relation is measured -- and both rows must be reported as
    *open*, because the history cannot say which shape this is.
    """
    report = correlate(
        _cycles({OWN: 60.0, OTHER: 20.0}, base={OWN: 500.0, OTHER: 100.0}),
        now=NOW,
        row_noise_w={OWN: 1.0, OTHER: 1.0},
    )
    matches = _by_ct(report.matches)

    assert set(matches) == {OWN, OTHER}, f"got {sorted(matches)}"
    # The relation itself is still measured, and carried in both directions.
    assert matches[OWN].contained_readers == (OTHER,)
    assert matches[OTHER].contained_by == (OWN,)
    # ...but it is not corroborated as a hierarchy, so neither row identifies the
    # load on its own.  This is the fix: before R-6 the smaller row was confident.
    assert matches[OWN].containment_open is True
    assert matches[OTHER].containment_open is True
    assert matches[OWN].identifiable is False
    assert matches[OTHER].identifiable is False


def test_the_sibling_scene_is_never_placed_on_the_scene_mates_circuit() -> None:
    """The regression, end to end: 20 W must never be the fixture's wattage.

    Either the plan places ~60 W on ``ct_own``, or it places nothing and refuses
    with a truthful reason.  Placing 20 W on ``ct_other`` -- what 96b2766 did --
    fails.
    """
    report = correlate(
        _cycles({OWN: 60.0, OTHER: 20.0}, base={OWN: 500.0, OTHER: 100.0}),
        now=NOW,
        row_noise_w={OWN: 1.0, OTHER: 1.0},
    )

    plan = plan_placements(report=report, readers=_branch(OWN, OTHER))

    if plan.accepted:
        placement = plan.accepted[0]
        assert placement.on_w == pytest.approx(60.0, rel=0.25), (
            f"placed {placement.on_w:.0f} W on {placement.reader_id!r} for a 60 W "
            f"fixture; matches: "
            f"{[(m.ct_id, round(m.confidence, 3), round(m.typical_w)) for m in report.matches]}"
        )
    else:
        assert ENTITY in plan.refused, "refused without a reason"


def test_the_refusal_names_both_rows_and_says_why() -> None:
    """A refusal is a first-class outcome only when it carries a truthful reason.

    The panel has to be able to tell the user *which* rows are confused and *what
    about them* is unknown, or "nothing was placed" is indistinguishable from a
    bug.
    """
    report = correlate(
        _cycles({OWN: 60.0, OTHER: 20.0}, base={OWN: 500.0, OTHER: 100.0}),
        now=NOW,
        row_noise_w={OWN: 1.0, OTHER: 1.0},
    )

    plan = plan_placements(report=report, readers=_branch(OWN, OTHER))

    assert plan.accepted == (), (
        f"a two-row containment was resolved onto "
        f"{[(p.reader_id, p.on_w) for p in plan.accepted]!r}"
    )
    reason = plan.refused[ENTITY]
    assert OWN in reason and OTHER in reason, reason
    assert "cannot tell which" in reason, reason
    # Two different facts, both reported: this run declined to write, and the
    # evidence does not identify a row.
    assert plan.unresolved[ENTITY] == reason


def test_the_open_relation_reaches_the_panel_payload() -> None:
    """The panel is a consumer too: the ambiguity is data, not a log line."""
    from wattmosaic_engine.core.discovery_api import _ranked_payload

    report = correlate(
        _cycles({OWN: 60.0, OTHER: 20.0}, base={OWN: 500.0, OTHER: 100.0}),
        now=NOW,
        row_noise_w={OWN: 1.0, OTHER: 1.0},
    )
    plan = plan_placements(report=report, readers=_branch(OWN, OTHER))

    entry = _ranked_payload(plan)[0]
    assert entry["placed"] is False
    assert entry["identifiable"] is False
    assert entry["containment_open"] is True
    assert {entry["ct_id"], *entry["contained_by"], *entry["contained_readers"]} == {
        OWN,
        OTHER,
    }
    assert "cannot tell which" in entry["reason"]


# --------------------------------------------------------------------------- #
# A genuine hierarchy is still resolved: the chain is the corroboration
# --------------------------------------------------------------------------- #


def test_a_three_row_chain_is_corroborated_and_places_the_carrying_branch() -> None:
    """main > subpanel > own circuit: a chain is a hierarchy, so the branch places.

    Three readers in a consistent strict order is what summing loads produces and
    what a two-circuit scene cannot, so the relation is corroborated and the
    smallest carrying branch is the placement (Task D's genuine win, kept).
    """
    report = correlate(
        _cycles(
            {MAIN: 80.0, SUB: 60.0, OWN: 20.0},
            base={MAIN: 2000.0, SUB: 500.0, OWN: 100.0},
        ),
        now=NOW,
        row_noise_w={MAIN: 1.0, SUB: 1.0, OWN: 1.0},
    )
    matches = _by_ct(report.matches)

    assert matches[OWN].containment_open is False
    assert matches[SUB].containment_open is False
    assert matches[MAIN].containment_open is False
    assert matches[OWN].identifiable is True

    plan = plan_placements(
        report=report,
        readers={"ct_main": "main", "ct_sub": ROLE_BRANCH, OWN: ROLE_BRANCH},
    )

    assert [placement.reader_id for placement in plan.accepted] == [OWN], (
        f"placed {[(p.reader_id, p.on_w) for p in plan.accepted]!r}; "
        f"refused={dict(plan.refused)!r}"
    )
    assert plan.accepted[0].on_w == pytest.approx(20.0, rel=0.25)


def test_a_declared_main_row_corroborates_a_bare_pair() -> None:
    """Roles are the one real topology the planner holds, and they settle a pair.

    A ``main``/``panel_feed`` row contains every branch by declaration, so a
    branch that sits under it is genuinely nested even when only two rows were
    observed.  The branch places at its own step; the main row is refused by role
    as always, so its total is never credited.
    """
    report = correlate(
        _cycles({MAIN: 80.0, OWN: 20.0}, base={MAIN: 2000.0, OWN: 100.0}),
        now=NOW,
        row_noise_w={MAIN: 1.0, OWN: 1.0},
    )
    matches = _by_ct(report.matches)

    # Still an uncorroborated pair as *evidence* -- the relation is measured, and
    # nothing about it was declared to correlate().
    assert matches[OWN].containment_open is True

    plan = plan_placements(
        report=report, readers={"ct_main": "main", OWN: ROLE_BRANCH}
    )

    assert [placement.reader_id for placement in plan.accepted] == [OWN], (
        f"placed {[(p.reader_id, p.on_w) for p in plan.accepted]!r}; "
        f"refused={dict(plan.refused)!r}"
    )
    assert plan.accepted[0].on_w == pytest.approx(20.0, rel=0.25)


# --------------------------------------------------------------------------- #
# The common installs are untouched
# --------------------------------------------------------------------------- #


def test_one_row_with_one_load_is_not_made_ambiguous() -> None:
    """One CT, one device: no relation to be open, so nothing is refused."""
    report = correlate(
        _cycles({OWN: 60.0}, base={OWN: 100.0}), now=NOW, row_noise_w={OWN: 1.0}
    )
    match = report.matches[0]

    assert match.contained_readers == ()
    assert match.contained_by == ()
    assert match.containment_open is False
    assert match.identifiable is True

    plan = plan_placements(report=report, readers=_branch(OWN))

    assert [placement.reader_id for placement in plan.accepted] == [OWN]
    assert plan.accepted[0].on_w == pytest.approx(60.0)


def test_a_hand_built_match_claims_no_open_relation() -> None:
    """Defaulted, not required: a match built by hand never invents an ambiguity."""
    built = SwitchMatch(
        entity_id=ENTITY,
        ct_id=OWN,
        confidence=0.9,
        response_rate=1.0,
        agreement=1.0,
        typical_w=60.0,
        strength=1.0,
        specificity=1.0,
        symmetry=1.0,
        corroboration=0.9,
    )

    assert built.contained_by == ()
    assert built.containment_open is False
    assert built.identifiable is True


def test_a_pair_that_moved_identically_is_still_a_tie_not_an_open_containment() -> None:
    """R-3 and R-6 are different markers for different measurements.

    Equal steps are a tie; different steps are an open containment.  R-6 adds the
    second, it does not replace the first, and neither claims the other.
    """
    report = correlate(
        _cycles({OWN: 20.0, OTHER: 20.0}, base={OWN: 500.0, OTHER: 100.0}),
        now=NOW,
        row_noise_w={OWN: 1.0, OTHER: 1.0},
    )
    match = _by_ct(report.matches)[OWN]

    assert match.tied_with == (OTHER,)
    assert match.containment_open is False
    assert match.identifiable is False


def test_an_open_containment_reports_no_identifiability_in_the_contract() -> None:
    """Absent is ``None``, never a fabricated number (HB §18, DEC-19).

    The contract's ``identifiability`` is the component for "which reader is this
    on".  An open pair does not answer that, so it must stay ``None`` rather than
    carrying the smaller row's high ``specificity``.
    """
    from wattmosaic_engine.disaggregation.auto_placement import confidence_vector_for_match

    report = correlate(
        _cycles({OWN: 60.0, OTHER: 20.0}, base={OWN: 500.0, OTHER: 100.0}),
        now=NOW,
        row_noise_w={OWN: 1.0, OTHER: 1.0},
    )

    for match in report.matches:
        assert match.identifiable is False
        assert confidence_vector_for_match(match).identifiability is None
