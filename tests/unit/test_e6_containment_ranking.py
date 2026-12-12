"""R-5: a containing row is never rewarded for being larger.

``tests/unit/test_e6_containment_attribution.py`` is the RED contract for the
defect; this file pins the fix from the other side, with the three guards the
task names:

* the **containment case** -- a parent row whose step strictly contains the
  child's wins nothing from being bigger, and the planner places the child's
  watts rather than the parent's total;
* the **anti-flattening guard** -- a row that merely happens to be small does
  not beat a row the evidence supports, so the fix cannot be "the smallest row
  always wins";
* a **main row that ranks first is refused**, never placed, and its total is
  never credited to the fixture.

The relation is measured, never declared: ``correlate()`` sees watts and
timestamps only, so containment is read from rows that answered exactly the
same transitions, one of them stepping by strictly more every time.  That is
the strict form of the ``tied_with`` marker landed in R-3 (the equal case).

Every value is exact and noise-free except where a test deliberately sets a
noise floor.  No database, no Home Assistant, no clock.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from wattmosaic_engine.disaggregation.auto_placement import (
    AUTO_PLACE_FLOOR,
    plan_placements,
    reader_roles,
)
from wattmosaic_engine.ingestion.correlation import (
    EntityObservation,
    SwitchMatch,
    correlate,
)

ENTITY = "light.fixture"
PARENT = "ct_parent"
CHILD = "ct_child"
MAIN = "ct_main"
TRICKLE = "ct_trickle"
FIXTURE_W = 15.0
SIBLING_W = 30.0
T0 = datetime(2026, 12, 1, 12, 0, 0, tzinfo=UTC)
NOW = datetime(2026, 12, 2, 12, 0, 0, tzinfo=UTC)
CYCLE = timedelta(minutes=20)
HALF = timedelta(minutes=10)


def cycles(
    steps: dict[str, float],
    *,
    base: dict[str, float] | None = None,
    count: int = 2,
    entity_id: str = ENTITY,
) -> list[EntityObservation]:
    """``count`` on/off cycles in which every named row moves by its own step.

    A row named in ``steps`` is measured on every transition.  A row named only
    in ``base`` is measured on every transition and holds flat, which makes it a
    quiet neighbour rather than a hypothesis.  Nothing is interpolated: a row the
    caller did not name is absent from the observations, exactly as a change-only
    channel is.
    """
    floor = base or {ct_id: 100.0 for ct_id in steps}
    observations: list[EntityObservation] = []
    for index in range(count):
        start = T0 + index * CYCLE
        before = dict(floor)
        after = {ct_id: floor[ct_id] + step for ct_id, step in steps.items()}
        # Rows the fixture does not move are measured flat so they answer every
        # transition without ever being a hypothesis.
        for ct_id, watts in floor.items():
            after.setdefault(ct_id, watts)
        observations.append(
            EntityObservation(
                entity_id=entity_id, at=start, was_on=True, before_w=before, after_w=after
            )
        )
        observations.append(
            EntityObservation(
                entity_id=entity_id, at=start + HALF, was_on=False, before_w=after, after_w=before
            )
        )
    return observations


def only(observations: list[EntityObservation], ct_id: str) -> list[EntityObservation]:
    """Drop a row from one transition, so it answered fewer transitions than its peer."""
    first_change = observations[0]
    before = {ct: value for ct, value in first_change.before_w.items() if ct != ct_id}
    after = {ct: value for ct, value in first_change.after_w.items() if ct != ct_id}
    return [
        EntityObservation(
            entity_id=first_change.entity_id,
            at=first_change.at,
            was_on=first_change.was_on,
            before_w=before,
            after_w=after,
        ),
        *observations[1:],
    ]


def by_ct(matches: tuple[SwitchMatch, ...]) -> dict[str, SwitchMatch]:
    return {match.ct_id: match for match in matches}


def roles(**role_by_ct: str) -> dict[str, str]:
    return reader_roles(
        [
            {"endpoint_id": ct_id, "kind": "ct", "scope": scope}
            for ct_id, scope in role_by_ct.items()
        ]
    )


# --------------------------------------------------------------------------- #
# The containment case
# --------------------------------------------------------------------------- #


def test_the_child_that_carries_the_load_outranks_the_row_that_contains_it() -> None:
    """The parent moved more only because it also carries a sibling; the child is the load."""
    steps = {PARENT: FIXTURE_W + SIBLING_W, CHILD: FIXTURE_W}
    report = correlate(
        cycles(steps, base={PARENT: 500.0, CHILD: 100.0}),
        now=NOW,
        row_noise_w={PARENT: 1.0, CHILD: 1.0},
    )
    matches = by_ct(report.matches)

    assert set(matches) == {PARENT, CHILD}, f"got {sorted(matches)}"
    child, parent = matches[CHILD], matches[PARENT]
    assert child.confidence > parent.confidence, (
        f"the containing row ({parent.confidence:.3f}, {parent.typical_w:.0f} W) "
        f"outranks the child ({child.confidence:.3f}, {child.typical_w:.0f} W) "
        "that carries the fixture"
    )
    assert child.typical_w == pytest.approx(FIXTURE_W)
    # The relation is named on the row that has something beneath it, and only
    # there: the child contains nothing, so nothing is claimed about it.
    assert parent.contained_readers == (CHILD,)
    assert parent.is_container is True
    assert child.contained_readers == ()
    assert child.is_container is False


def test_the_planner_places_the_childs_watts_not_the_containers_total() -> None:
    """End to end: the placement is the fixture's own step, never the parent's sum.

    R-6: without a declared ``main``/``panel_feed`` anchor, a bare two-row
    containment is ambiguous between a hierarchy and a scene, so the planner
    refuses and names both rows.  The guard this test owns is that the parent's
    total is never written as the fixture's wattage.
    """
    steps = {PARENT: FIXTURE_W + SIBLING_W, CHILD: FIXTURE_W}
    report = correlate(
        cycles(steps, base={PARENT: 500.0, CHILD: 100.0}),
        now=NOW,
        row_noise_w={PARENT: 1.0, CHILD: 1.0},
    )

    plan = plan_placements(report=report, readers=roles(**{PARENT: "branch", CHILD: "branch"}))

    if plan.accepted:
        # A future change that can separate the two cases may place the child.
        assert [placement.reader_id for placement in plan.accepted] == [CHILD], (
            f"accepted {[(p.reader_id, p.on_w) for p in plan.accepted]!r}"
        )
        assert plan.accepted[0].on_w == pytest.approx(FIXTURE_W, rel=0.05)
    else:
        assert ENTITY in plan.refused, "refused without a reason"
        assert PARENT in plan.refused[ENTITY] and CHILD in plan.refused[ENTITY]
    assert all(placement.on_w != pytest.approx(FIXTURE_W + SIBLING_W) for placement in plan.accepted)


def test_the_container_is_penalised_in_proportion_to_what_it_contains() -> None:
    """The penalty is the contained share, so it is a number and not a flag.

    A parent that carries four times the child's load has three quarters of its
    step unexplained, and that shows up in ``specificity`` rather than in a
    boolean.  The child's own step is fully its own, so it scores 1.0.
    """
    steps = {PARENT: 60.0, CHILD: 15.0}
    report = correlate(
        cycles(steps, base={PARENT: 500.0, CHILD: 100.0}),
        now=NOW,
        row_noise_w={PARENT: 1.0, CHILD: 1.0},
    )
    matches = by_ct(report.matches)

    assert matches[CHILD].specificity == pytest.approx(1.0)
    # 1 - 15/60: the child explains 15 W of the parent's 60 W step.
    assert matches[PARENT].specificity == pytest.approx(0.75)
    assert matches[PARENT].confidence < matches[CHILD].confidence


# --------------------------------------------------------------------------- #
# The anti-flattening guard: small is not automatically right
# --------------------------------------------------------------------------- #


def test_a_small_row_does_not_beat_a_row_the_evidence_supports() -> None:
    """Two rows, one real load and one trickle: the tiny rival must not win.

    The trickle answers every transition and is *contained* by the real row, so
    it scores full specificity.  What keeps it from winning is that its own step
    is barely above the row's noise -- ``strength`` is the axis that carries
    "this row really moved", and it must not be overruled by the containment
    term.  A fix that simply preferred the smallest row would fail here.
    """
    steps = {PARENT: 60.0, TRICKLE: 3.0}
    report = correlate(
        cycles(steps, base={PARENT: 500.0, TRICKLE: 100.0}),
        now=NOW,
        row_noise_w={PARENT: 1.0, TRICKLE: 2.0},
    )
    matches = by_ct(report.matches)

    assert matches[TRICKLE].specificity == pytest.approx(1.0)
    assert matches[PARENT].confidence > matches[TRICKLE].confidence, (
        f"a {matches[TRICKLE].typical_w:.0f} W trickle "
        f"({matches[TRICKLE].confidence:.3f}) outranks a "
        f"{matches[PARENT].typical_w:.0f} W step ({matches[PARENT].confidence:.3f})"
    )
    assert report.matches[0].ct_id == PARENT
    assert report.matches[0].typical_w == pytest.approx(60.0)


def test_a_contained_row_whose_step_is_inside_the_noise_does_not_win() -> None:
    """A 15 W flicker on an 8 W-noise row is not evidence of a 15 W load.

    The container is a 120 W step, so it is preferred on strength even though
    the small row is the specific one.  Containment lowers the container's
    ``specificity``; it does not delete the container's measurement.
    """
    steps = {PARENT: 120.0, CHILD: 15.0}
    report = correlate(
        cycles(steps, base={PARENT: 500.0, CHILD: 100.0}),
        now=NOW,
        row_noise_w={PARENT: 5.0, CHILD: 8.0},
    )
    matches = by_ct(report.matches)

    assert matches[PARENT].specificity < 1.0 - 15.0 / 120.0 + 0.05, (
        "the contained step explains *at most* itself, never more"
    )
    assert matches[PARENT].confidence > matches[CHILD].confidence
    assert report.matches[0].ct_id == PARENT


def test_a_row_that_answered_fewer_transitions_is_not_a_contained_row() -> None:
    """Coverage is not containment: a row seen less often is weaker evidence, not a child.

    The relation must hold on the whole measured history, so a reader absent from
    one transition cannot be claimed as something this row contains.  Without
    that rule a change-only channel would silently turn every complete row into
    a "container" and discount it (design §8a R-5, sharing :data:`TIE_SHARE`
    with the tie).
    """
    observations = only(
        cycles({PARENT: 60.0, CHILD: 25.0}, base={PARENT: 500.0, CHILD: 100.0}), CHILD
    )
    # The child's jitter is the larger one, so the *ordering* here is driven by
    # strength and the difference is real: an equal-score fixture would let the
    # alphabetical tiebreak decide and prove nothing.
    report = correlate(observations, now=NOW, row_noise_w={PARENT: 1.0, CHILD: 8.0})
    matches = by_ct(report.matches)

    assert matches[PARENT].contained_readers == (), (
        "a row that answered one transition fewer was claimed as contained: the "
        "relation must hold on the whole measured history, not a subset"
    )
    assert matches[CHILD].contained_readers == ()
    assert matches[PARENT].specificity == pytest.approx(1.0)
    assert matches[PARENT].identifiable is True
    assert matches[PARENT].confidence > matches[CHILD].confidence
    assert report.matches[0].ct_id == PARENT, (
        f"the larger measured step lost to {report.matches[0].ct_id!r}"
    )


# --------------------------------------------------------------------------- #
# A main row is measured as an ancestor and is still never placed on
# --------------------------------------------------------------------------- #


def test_a_main_row_that_ranks_first_is_refused_and_never_credited() -> None:
    """A whole-house row contains every branch, so it can win -- and must be refused.

    The branch's 6 W step is close to its own 5 W jitter, so the main row's
    60 W is the stronger hypothesis.  That is exactly the case the auto-place
    floor cannot help with: the refusal has to come from the reader's role, and
    the main row's total must never become the fixture's wattage.
    """
    steps = {MAIN: 60.0, CHILD: 6.0}
    report = correlate(
        cycles(steps, base={MAIN: 2000.0, CHILD: 100.0}),
        now=NOW,
        row_noise_w={MAIN: 2.0, CHILD: 5.0},
    )
    matches = by_ct(report.matches)

    assert report.matches[0].ct_id == MAIN, (
        f"this fixture is meant to rank the main row first, got "
        f"{[(m.ct_id, round(m.confidence, 3)) for m in report.matches]}"
    )
    assert matches[MAIN].confidence >= AUTO_PLACE_FLOOR
    assert matches[MAIN].contained_readers == (CHILD,)

    plan = plan_placements(
        report=report, readers=roles(**{MAIN: "panel_feed", CHILD: "branch"})
    )

    assert plan.accepted == (), (
        f"a fixture was placed on {[p.reader_id for p in plan.accepted]!r} while the "
        "main row ranked first"
    )
    assert "whole installation" in plan.refused[ENTITY]
    assert plan.ranked[ENTITY].ct_id == MAIN
    # Nothing anywhere claims the main row's 60 W as this fixture's load.
    assert all(placement.on_w != pytest.approx(60.0) for placement in plan.accepted)


def test_a_sibling_within_tolerance_is_refused_rather_than_guessed() -> None:
    """The genuinely ambiguous case: the steps are indistinguishable, so refuse.

    A 2 W sibling inside a 15 W fixture moves the parent to 17 W.  That is within
    measurement tolerance of the child's 15 W, so the history does not say which
    row the fixture is on: containment has nothing to measure, the pair is a
    tie, and the honest answer is a refusal that names both rows (HB §18).
    Placing either row would be a guess, and placing the parent's 17 W would
    credit the sibling to this fixture.
    """
    report = correlate(
        cycles({PARENT: FIXTURE_W + 2.0, CHILD: FIXTURE_W}, base={PARENT: 500.0, CHILD: 100.0}),
        now=NOW,
        row_noise_w={PARENT: 1.0, CHILD: 1.0},
    )
    matches = by_ct(report.matches)

    # Not a containment: no measurable difference to attribute.
    assert matches[PARENT].contained_readers == ()
    assert matches[PARENT].tied_with == (CHILD,)
    assert matches[CHILD].tied_with == (PARENT,)
    assert matches[CHILD].identifiable is False

    plan = plan_placements(report=report, readers=roles(**{PARENT: "branch", CHILD: "branch"}))

    assert plan.accepted == (), (
        f"a within-tolerance pair was guessed onto "
        f"{[(p.reader_id, p.on_w) for p in plan.accepted]!r}"
    )
    assert ENTITY in plan.unresolved
    assert "cannot tell which" in plan.refused[ENTITY]


def test_a_single_row_claims_no_containment() -> None:
    """One reader, one load: nothing is contained, so nothing is marked (HB §18)."""
    report = correlate(
        cycles({CHILD: FIXTURE_W}, base={CHILD: 100.0}),
        now=NOW,
        row_noise_w={CHILD: 1.0},
    )
    match = report.matches[0]

    assert match.contained_readers == ()
    assert match.is_container is False
    assert match.specificity == pytest.approx(1.0)
    assert match.confidence >= AUTO_PLACE_FLOOR


def test_a_hand_built_match_claims_no_containment() -> None:
    """Defaulted, not required: a match built by hand never invents a relation."""
    built = SwitchMatch(
        entity_id=ENTITY,
        ct_id=PARENT,
        confidence=0.9,
        response_rate=1.0,
        agreement=1.0,
        typical_w=45.0,
        strength=1.0,
        specificity=0.7,
        symmetry=1.0,
        corroboration=0.9,
    )

    assert built.contained_readers == ()
    assert built.is_container is False


def test_the_containment_marker_reaches_the_panel_payload() -> None:
    """The panel is a consumer too: the relation is in the payload, not a log line.

    The parent ranks first here (its step is the better-attested one), so the
    payload's single entry for the entity *is* the container.  It says so, and
    names the row it contains, instead of leaving the panel to re-derive the
    relation from raw watts.
    """
    from wattmosaic_engine.core.discovery_api import _ranked_payload

    report = correlate(
        cycles({MAIN: 60.0, CHILD: 6.0}, base={MAIN: 2000.0, CHILD: 100.0}),
        now=NOW,
        row_noise_w={MAIN: 2.0, CHILD: 5.0},
    )
    plan = plan_placements(report=report, readers=roles(**{MAIN: "panel_feed", CHILD: "branch"}))

    entry = _ranked_payload(plan)[0]
    assert entry["ct_id"] == MAIN
    assert entry["placed"] is False
    assert entry["is_container"] is True
    assert entry["contained_readers"] == [CHILD]
    assert "whole installation" in entry["reason"]
