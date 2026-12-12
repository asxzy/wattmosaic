"""R-6: lock-step containment of two credible rows is a hypothesis, not an answer.

Task D replaced the size comparison in ``specificity`` with a *measured*
containment relation: a row that stepped strictly more than another on every
shared transition is treated as its container and penalised.  That fix is right
and its own file (``test_e6_containment_ranking.py``) is untouched by R-6.

The problem is what "contained" cannot tell you.  ``correlate()`` has only watts
and timestamps, so a genuine parent/child pair and **two independent branch
circuits switched by one scene** produce the same relation: the larger row
stepped by more every time.  Because a container is penalised, the ranking then
always prefers the smaller row, so a 60 W fixture on its own circuit loses to a
20 W scene-mate::

    0743fe2 (before Task D)  ct_own   0.783  60 W  -> placed ct_own   60 W   correct
    96b2766 (after Task D)   ct_other 0.939  20 W  -> placed ct_other 20 W   regression

The two worlds are *usually* distinguishable, and the difference is in the
history rather than in one number:

* a genuine parent cannot move without the child -- the child's watts are inside
  the parent's step -- so containment holds on **every** shared transition, and a
  single transition where the contained row held still is a counter-example that
  ``_strictly_greater`` already excludes;
* the contained row has to be a *rival* at all.  A 15 W step on a 10 W-sigma
  channel is noise inside its container, not a second hypothesis, so it must not
  make the pair undecidable.

What survives both filters is total lock-step containment of two credible rows,
and there the evidence genuinely cannot decide.  This file pins that: the pair is
marked ``containment_open``, ``identifiable`` is ``False``, ``plan_placements``
refuses and names both rows, and ``confidence_vector_for_match`` reports
``identifiability=None``.  A chain of three or more rows, or a declared
``main``/``panel_feed`` anchor, still resolves -- so Task D's genuine win (the
smallest carrying branch is placed) survives (design §8a R-6, DEC-19, HB §18).

No database, no Home Assistant, no clock.  Values are exact except where a test
deliberately sets a noise floor.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from wattmosaic_engine.disaggregation.auto_placement import (
    AUTO_PLACE_FLOOR,
    ROLE_BRANCH,
    confidence_vector_for_match,
    plan_placements,
    reader_roles,
)
from wattmosaic_engine.ingestion.correlation import (
    CONTAINMENT_RIVAL_FLOOR,
    EntityObservation,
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
    per_cycle: list[dict[str, float]],
    *,
    base: dict[str, float],
    count: int = 2,
) -> list[EntityObservation]:
    """``count`` on/off cycles, each moving the rows named in its own entry.

    A row named in ``base`` but not in a cycle's entry is measured and holds
    flat.  That is what a transition where its load did *not* move looks like,
    which is how a distinguishing transition is expressed: the contained row
    answered the transition and did not step.
    """
    observations: list[EntityObservation] = []
    for index in range(count):
        start = T0 + index * CYCLE
        step = per_cycle[index % len(per_cycle)]
        before = dict(base)
        after = {ct_id: base[ct_id] + step.get(ct_id, 0.0) for ct_id in base}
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


def _sibling_scene(count: int = 2) -> list[EntityObservation]:
    return _cycles([{OWN: 60.0, OTHER: 20.0}], base={OWN: 500.0, OTHER: 100.0}, count=count)


# --------------------------------------------------------------------------- #
# The genuinely ambiguous case: lock-step containment of two credible rows
# --------------------------------------------------------------------------- #


def test_lockstep_containment_of_two_credible_rows_is_open() -> None:
    """A 60 W row that always strictly contains a 20 W row has not identified itself.

    Both rows answered every transition and the larger stepped by exactly 3x the
    smaller, every time.  That is a parent carrying a sibling *or* two circuits on
    one scene, and one measurement cannot say which, so neither row may be
    presented as the identifiable answer.
    """
    report = correlate(
        _sibling_scene(), now=NOW, row_noise_w={OWN: 1.0, OTHER: 1.0}
    )
    matches = _by_ct(report.matches)

    assert set(matches) == {OWN, OTHER}, f"got {sorted(matches)}"
    # The relation is still measured, and still discounts the container's score.
    assert matches[OWN].contained_readers == (OTHER,)
    assert matches[OWN].specificity < 1.0
    # ...but it cannot say which row carries the load, so both ends are open.
    assert matches[OWN].containment_open is True
    assert matches[OTHER].containment_open is True
    assert matches[OWN].identifiable is False
    assert matches[OTHER].identifiable is False


def test_lockstep_containment_is_never_placed_on_the_scene_mates_circuit() -> None:
    """The regression, end to end: 20 W must never become this fixture's wattage.

    Either the plan places ~60 W on ``ct_own``, or it places nothing and refuses
    with a truthful reason.  Placing 20 W on ``ct_other`` -- what 96b2766 did --
    fails.
    """
    report = correlate(
        _sibling_scene(), now=NOW, row_noise_w={OWN: 1.0, OTHER: 1.0}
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


def test_the_refusal_names_both_rows_and_says_what_was_measured() -> None:
    """A refusal is a first-class outcome only when its reason is true.

    These rows did *not* move identically -- one stepped strictly more every time
    -- and the sentence has to say so, or the user cannot tell what to declare.
    """
    report = correlate(
        _sibling_scene(), now=NOW, row_noise_w={OWN: 1.0, OTHER: 1.0}
    )

    plan = plan_placements(report=report, readers=_branch(OWN, OTHER))

    assert plan.accepted == (), (
        "a lock-step pair was resolved onto "
        f"{[(p.reader_id, p.on_w) for p in plan.accepted]!r}"
    )
    reason = plan.refused[ENTITY]
    assert OWN in reason and OTHER in reason, reason
    assert "cannot tell which" in reason, reason
    # The stated evidence is the measured one: different amounts, not identical
    # steps -- those are a different marker (R-3).
    assert "different amounts" in reason, reason
    assert "moved identically" not in reason, reason
    # Two facts, both reported: this run declined to write, and the evidence
    # does not identify a row.
    assert plan.unresolved[ENTITY] == reason


def test_an_open_containment_reports_no_identifiability_in_the_contract() -> None:
    """Absent is ``None``, never a fabricated number (HB §18, DEC-19).

    ``identifiability`` is the component for "which reader is this on".  An open
    pair does not answer that, so it must not carry the smaller row's high
    ``specificity``.
    """
    report = correlate(
        _sibling_scene(), now=NOW, row_noise_w={OWN: 1.0, OTHER: 1.0}
    )

    for match in report.matches:
        assert match.identifiable is False
        assert confidence_vector_for_match(match).identifiability is None


def test_the_ambiguity_reaches_the_panel_payload() -> None:
    """The panel is a consumer too: the ambiguity is data, not a log line."""
    from wattmosaic_engine.core.discovery_api import _ranked_payload

    report = correlate(
        _sibling_scene(), now=NOW, row_noise_w={OWN: 1.0, OTHER: 1.0}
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
# What still resolves: a distinguishing transition, a chain, a role
# --------------------------------------------------------------------------- #


def test_a_distinguishing_transition_resolves_the_scene_to_the_owning_row() -> None:
    """Two loads on one switch are independent, so one can move without the other.

    The 20 W load is absent on the second cycle: the row answered the transition
    and held still.  That single counter-example is exactly what a parent cannot
    do, so containment is not total and the 60 W row is the answer.
    """
    report = correlate(
        _cycles(
            [{OWN: 60.0, OTHER: 20.0}, {OWN: 60.0}],
            base={OWN: 500.0, OTHER: 100.0},
        ),
        now=NOW,
        row_noise_w={OWN: 1.0, OTHER: 1.0},
    )
    matches = _by_ct(report.matches)

    assert matches[OWN].containment_open is False, (
        "a scene with a distinguishing transition must not be reported as ambiguous"
    )
    assert matches[OWN].identifiable is True

    plan = plan_placements(report=report, readers=_branch(OWN, OTHER))

    assert [placement.reader_id for placement in plan.accepted] == [OWN], (
        f"placed {[(p.reader_id, p.on_w) for p in plan.accepted]!r}; "
        f"refused={dict(plan.refused)!r}"
    )
    assert plan.accepted[0].on_w == pytest.approx(60.0)


def test_a_three_row_chain_places_the_smallest_carrying_branch() -> None:
    """main > subpanel > own circuit: summing loads produces a chain, a scene cannot.

    Three rows in a consistent strict order is the shape a hierarchy makes, so the
    ambiguity does not apply and Task D's win stands: the smallest carrying branch
    is placed, and larger rows are not credited with its watts.
    """
    report = correlate(
        _cycles(
            [{MAIN: 80.0, SUB: 60.0, OWN: 20.0}],
            base={MAIN: 2000.0, SUB: 500.0, OWN: 100.0},
        ),
        now=NOW,
        row_noise_w={MAIN: 1.0, SUB: 1.0, OWN: 1.0},
    )
    matches = _by_ct(report.matches)

    assert matches[OWN].containment_open is False
    assert matches[SUB].containment_open is False
    assert matches[MAIN].containment_open is False

    plan = plan_placements(
        report=report,
        readers={MAIN: "main", SUB: ROLE_BRANCH, OWN: ROLE_BRANCH},
    )

    assert [placement.reader_id for placement in plan.accepted] == [OWN], (
        f"placed {[(p.reader_id, p.on_w) for p in plan.accepted]!r}; "
        f"refused={dict(plan.refused)!r}"
    )
    assert plan.accepted[0].on_w == pytest.approx(20.0, rel=0.25)


def test_a_declared_main_row_resolves_a_bare_pair() -> None:
    """Roles are real topology, so they settle what watts cannot.

    A ``main``/``panel_feed`` row is never a row a fixture sits on, so removing it
    from an open pair leaves the branch -- and the branch is placed at its own
    step.  The main row's total is never credited.
    """
    report = correlate(
        _cycles([{MAIN: 80.0, OWN: 20.0}], base={MAIN: 2000.0, OWN: 100.0}),
        now=NOW,
        row_noise_w={MAIN: 1.0, OWN: 1.0},
    )
    # Still an uncorroborated pair as *evidence*: nothing about it was declared
    # to correlate(), which is what keeps the kernel free of role knowledge.
    assert _by_ct(report.matches)[OWN].containment_open is True

    plan = plan_placements(report=report, readers={MAIN: "main", OWN: ROLE_BRANCH})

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
        _cycles([{OWN: 60.0}], base={OWN: 100.0}, count=2),
        now=NOW,
        row_noise_w={OWN: 1.0},
    )
    match = report.matches[0]

    assert match.contained_readers == ()
    assert match.contained_by == ()
    assert match.containment_open is False
    assert match.identifiable is True

    plan = plan_placements(report=report, readers=_branch(OWN))

    assert [placement.reader_id for placement in plan.accepted] == [OWN]
    assert plan.accepted[0].on_w == pytest.approx(60.0)


def test_a_contained_row_that_is_only_noise_does_not_create_an_ambiguity() -> None:
    """A faint step inside the container's own noise is not a rival hypothesis.

    The contained row moves 3 W on a 2 W-sigma channel, so its pooled strength is
    below the planner's own auto-place floor: it is not a load the evidence stands
    behind, and it must not turn an ordinary container into an unplaceable pair.
    """
    report = correlate(
        _cycles([{OWN: 60.0, OTHER: 3.0}], base={OWN: 500.0, OTHER: 100.0}),
        now=NOW,
        row_noise_w={OWN: 1.0, OTHER: 2.0},
    )
    matches = _by_ct(report.matches)

    assert matches[OTHER].strength < CONTAINMENT_RIVAL_FLOOR, matches[OTHER].strength
    assert matches[OWN].contained_readers == (OTHER,)
    assert matches[OWN].containment_open is False
    assert matches[OWN].identifiable is True

    plan = plan_placements(report=report, readers=_branch(OWN, OTHER))

    assert [placement.reader_id for placement in plan.accepted] == [OWN]
    assert plan.accepted[0].on_w == pytest.approx(60.0)


def test_a_hand_built_match_claims_no_ambiguity_it_never_measured() -> None:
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
    assert confidence_vector_for_match(built).identifiability == pytest.approx(1.0)


def test_the_rival_bar_is_the_auto_place_floor_and_not_a_second_number() -> None:
    """One threshold, declared once: "worth placing on its own".

    ``correlation`` must not import ``disaggregation`` (the dependency runs the
    other way), so the constant is declared in both modules; this pins them to the
    same value so they cannot drift into two different judgements.
    """
    assert CONTAINMENT_RIVAL_FLOOR == AUTO_PLACE_FLOOR
