"""RED: one parent CT and one child CT — the child's delta is the device's watts.

The user's case: "One parent and one child. Parent current ALWAYS larger than
child. When one device status changes, child CT changes for delta, which is
assigned to the watts for the device, and parent watts also changed for delta."

That is the ordinary two-clamp install: a feed/sub-panel clamp (parent) and the
circuit clamp beneath it (child).  Because the child is *inside* the parent, a
device on the child moves **both** rows by the same delta.  Two facts together
identify the device's wattage:

* the **child** is the specific row -- the fixture is on it, so the delta is the
  device's draw, and it belongs on the child, never on the parent (placing it on
  the parent is the nested-CT double count: the parent's total already contains
  the child);
* the parent moving by the **same** delta is *corroboration*, not a second load.

What the code does today, measured at `75dca85` (via `plan_placements`):
It refuses.  Both rows step by exactly 60 W, so `correlate()` marks them tied --
correctly, since the kernel sees only watts and timestamps and has no topology.
With two **branch** rows tied there is nothing to prune, so the planner falls
back to the R-3 refusal::

    ct_child   conf=0.834 w=60.0  tied=('ct_parent',)
    ct_parent  conf=0.834 w=60.0  tied=('ct_child',)
    -> REFUSED  "CT rows 'ct_child' and 'ct_parent' moved identically ... declare
                 the wiring by hand"

The user is asked to declare by hand the one thing the **declared topology
already says**: the child is beneath the parent.  That is the same shape of
defect Task F fixed for a `main` row -- a row that cannot hold the fixture is not
a rival -- except here the anchor is the parent/child edge, not the `main` role.

The discriminating fact
-----------------------
The user names it explicitly: **"parent current ALWAYS larger than child"**.  A
`sensor`/`panel_main` role does not capture this (both clamps can be ordinary
`ct` rows), but a declared CONTAINS edge does, and the topology graph already
holds it (`TopologyGraph.parent()`, `.children()`, `.ancestors()`).

A declared parent/child pair is *not* the ambiguity R-3 protects against.  R-3
exists because two rows that moved identically might each carry the load and the
history cannot say which.  Here the topology *does* say which: the child is
inside the parent, so the child is the specific row and the parent's identical
step is explained by containment.  What must stay refused is the case with **no**
declared relation -- two unrelated branch rows that happen to move together --
because there the pair really is ambiguous.

What this contract pins
-----------------------
1. Parent + child, equal delta -> the device places on the **child** at that
   delta, and the parent is never credited.
2. The parent is **not** credited in addition: one device, one wattage, one row.
3. Unequal deltas (parent carries a sibling too) -> still the **child**, at the
   child's own delta, because the child is what the fixture is on.
4. **No declared relation** -> the pair is still ambiguous and still refuses.
   This is the R-3 guarantee and must survive the change.
5. Declared child with a parent that did **not** move (the device is simply on
   the child, nothing else running) -> places on the child, no tie involved.
6. A three-reader chain (root > parent > child) places on the deepest row,
   because that is the one the fixture sits on.

The direction comes from the **level**
-------------------------------------
An equal-delta tie measures no *delta* direction: both rows step by the same
watts.  But the user's invariant is about the row *level* -- **"parent current
ALWAYS larger than child"** -- and that is measured in every observation's
``before_w``/``after_w``.  The parent reads 2000 W and the child 300 W at every
instant, at rest and during the toggle.  So the declaration says *these two are
nested* and the level says *which one is outer*; neither alone is enough:

* without the declaration, two independent circuits also differ in level, so
  level alone would call a sibling scene a hierarchy (the R-6 guard);
* without the level, an equal-delta tie cannot tell a correct declaration from
  an inverted one, and the answer depends on which id sorts first -- the defect
  this file now pins.

An inverted declaration (the larger row declared as the child) contradicts the
levels and stays refused.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from wattmosaic_engine.disaggregation.auto_placement import (
    plan_placements,
    reader_roles,
)
from wattmosaic_engine.ingestion.correlation import EntityObservation, correlate

ENTITY = "light.fixture"
PARENT = "ct_parent"
CHILD = "ct_child"
GRAND = "ct_grand"
SIBLING_ROW = "ct_sibling"
T0 = datetime(2026, 12, 1, 12, 0, 0, tzinfo=UTC)
NOW = datetime(2026, 12, 2, 12, 0, 0, tzinfo=UTC)
CYCLE = timedelta(minutes=20)
HALF = timedelta(minutes=10)

#: Baseline levels.  The user's invariant: the parent's *current* is always
#: larger than the child's, because the child is nested inside it.  These are
#: absolute row levels, not deltas -- a CT reads total power on its circuit.
PARENT_BASE_W = 2000.0
CHILD_BASE_W = 300.0


def cycles(
    steps: dict[str, float],
    *,
    base: dict[str, float],
    count: int = 2,
) -> list[EntityObservation]:
    """``count`` on/off cycles; named rows move by their step, others hold flat.

    The row *levels* stay exactly as ``base`` declares them, so the parent is
    larger than the child at every instant, which is the user's invariant.
    """
    out: list[EntityObservation] = []
    for index in range(count):
        start = T0 + index * CYCLE
        off = start + HALF
        before = {ct_id: level for ct_id, level in base.items()}
        after = {
            ct_id: level + steps.get(ct_id, 0.0) for ct_id, level in base.items()
        }
        out.append(
            EntityObservation(
                entity_id=ENTITY, at=start, was_on=True, before_w=before, after_w=after
            )
        )
        out.append(
            EntityObservation(
                entity_id=ENTITY, at=off, was_on=False, before_w=after, after_w=before
            )
        )
    return out


def _two_clamps(*, parent_extra: float = 0.0, child_extra: float = 0.0) -> dict[str, float]:
    """Row levels for the parent/child install, always parent > child."""
    return {PARENT: PARENT_BASE_W + parent_extra, CHILD: CHILD_BASE_W + child_extra}


def _branch_spec(*ct_ids: str) -> list[dict[str, object]]:
    return [{"endpoint_id": ct_id, "kind": "ct", "scope": "branch"} for ct_id in ct_ids]


def _place(report, *, readers=None, child_of=None, observations=(), **kwargs):
    """Call ``plan_placements``, passing the declared topology when it accepts one.

    ``child_of`` is the declared parent/child wiring (``child -> parent``).
    ``observations`` is the same transition set ``report`` was built from: it is
    where the row *levels* live (``before_w``/``after_w``), and the level is what
    says which of a tied pair is the outer row.

    Several tests here are *guards* that must already hold (an undeclared pair
    still refuses; a device alone on a child still places) -- they should fail for
    a behavioural reason if they fail, not because the new keyword is missing.  So
    the keywords are offered when the planner accepts them and omitted otherwise,
    and the guard tests are meaningful both before and after the change.
    """
    resolved = (
        reader_roles(_branch_spec(PARENT, CHILD, GRAND, SIBLING_ROW))
        if readers is None
        else readers
    )
    try:
        return plan_placements(
            report=report,
            readers=resolved,
            child_of=child_of or {},
            observations=observations,
            **kwargs,
        )
    except TypeError as error:
        if "child_of" not in str(error):
            raise
        return plan_placements(report=report, readers=resolved, **kwargs)


def _placed_pairs(plan) -> list[tuple[str, float]]:
    return [(p.entity_id, round(p.on_w, 1)) for p in plan.accepted]


# --------------------------------------------------------------------------
# 1-2: the device belongs on the child, at the delta, and the parent is not
#      credited as well.
# --------------------------------------------------------------------------


def test_a_device_on_a_declared_child_places_on_the_child_not_the_parent() -> None:
    """Parent and child both move 60 W: the fixture is on the child.

    Both rows step by the same 60 W, so the kernel reports a tie -- correct, it
    has no topology.  The declared CONTAINS edge resolves it: the child is inside
    the parent, so the child is the specific row and the parent's identical step
    is containment, not a second device.  Placing on the parent would be the
    nested-CT double count.
    """
    observations = cycles({PARENT: 60.0, CHILD: 60.0}, base=_two_clamps())
    report = correlate(
        observations,
        now=NOW,
        row_noise_w={PARENT: 1.0, CHILD: 1.0},
    )

    plan = _place(report, child_of={CHILD: PARENT}, observations=observations)

    placed = _placed_pairs(plan)
    assert placed == [(ENTITY, 60.0)], (
        "a fixture on a declared child CT must place on that child at the measured "
        f"delta; got placed={placed!r} refused={dict(plan.refused)!r} "
        f"matches={[(m.ct_id, round(m.typical_w, 1)) for m in report.matches]!r}"
    )
    assert plan.accepted[0].reader_id == CHILD, (
        f"the device belongs on the child row, not {plan.accepted[0].reader_id!r}"
    )


def test_the_parents_watts_are_never_credited_as_a_second_device() -> None:
    """One device, one delta: the parent's identical step is not a second load.

    The parent really did move by 60 W -- that is the corroboration the user
    describes.  Crediting it as well would report 120 W of load from a 60 W
    device, which is the double count this repository forbids.
    """
    observations = cycles({PARENT: 60.0, CHILD: 60.0}, base=_two_clamps())
    report = correlate(
        observations,
        now=NOW,
        row_noise_w={PARENT: 1.0, CHILD: 1.0},
    )

    plan = _place(report, child_of={CHILD: PARENT}, observations=observations)

    credited = sum(p.on_w for p in plan.accepted)
    assert credited == 60.0, (
        f"the child measured 60 W and the parent's identical step corroborates it; "
        f"crediting {credited!r} W double counts the nested row. "
        f"placed={_placed_pairs(plan)!r}"
    )
    assert all(p.reader_id != PARENT for p in plan.accepted), (
        f"the parent row must not hold the device; placed={_placed_pairs(plan)!r}"
    )


# --------------------------------------------------------------------------
# 3: a parent that carries a sibling too (unequal deltas) still resolves to the
#    child, at the child's own delta.
# --------------------------------------------------------------------------


def test_a_parent_carrying_a_sibling_still_places_on_the_child_at_its_own_delta() -> None:
    """Parent steps 100 W (60 for us + 40 sibling), child steps 60 W.

    The deltas differ, so this is a measured containment rather than a tie, and
    with no anchor it would be refused as ambiguous (a hierarchy or a scene).
    The declared parent/child edge settles it, and the answer is the child's own
    60 W -- not the parent's 100 W, which contains the sibling's load.
    """
    observations = cycles({PARENT: 100.0, CHILD: 60.0}, base=_two_clamps())
    report = correlate(
        observations,
        now=NOW,
        row_noise_w={PARENT: 1.0, CHILD: 1.0},
    )

    plan = _place(report, child_of={CHILD: PARENT}, observations=observations)

    placed = _placed_pairs(plan)
    assert placed == [(ENTITY, 60.0)], (
        f"the child carries the fixture, so its own 60 W is the answer; got "
        f"{placed!r} refused={dict(plan.refused)!r}"
    )


# --------------------------------------------------------------------------
# 4: THE GUARD.  Without a declared relation the pair is still ambiguous.
# --------------------------------------------------------------------------


def test_two_unrelated_rows_that_move_together_still_refuse() -> None:
    """No declared parent/child: two tied branch rows are still undecidable.

    This is R-3's guarantee and it is the whole reason the change must be driven
    by declared topology rather than by "pick the smaller row".  Two independent
    circuits switched by one scene look exactly like a parent and child from
    watts alone, and guessing would put the load on the wrong circuit.
    """
    observations = cycles(
        {PARENT: 60.0, CHILD: 60.0}, base={PARENT: 300.0, CHILD: 200.0}
    )
    report = correlate(
        observations,
        now=NOW,
        row_noise_w={PARENT: 1.0, CHILD: 1.0},
    )

    plan = _place(report, child_of={}, observations=observations)

    assert plan.accepted == (), (
        f"with no declared relation this pair is genuinely ambiguous and must not "
        f"be placed; got {_placed_pairs(plan)!r}"
    )
    reason = plan.refused.get(ENTITY, "")
    assert "moved identically" in reason, (
        f"the R-3 refusal must stay verbatim for an undeclared pair; got {reason!r}"
    )


def test_declaring_the_wrong_row_as_parent_does_not_let_the_wrong_row_place() -> None:
    """A declaration that names the child as the parent must not invert the answer.

    The fixture is on ``ct_child``.  If a caller declares ``ct_child`` to be the
    *parent* of ``ct_parent``, the fixture still sits on ``ct_child``, so it
    still places there at 60 W -- the declaration must not make the planner
    credit the outer row.
    """
    observations = cycles({PARENT: 60.0, CHILD: 60.0}, base=_two_clamps())
    report = correlate(
        observations,
        now=NOW,
        row_noise_w={PARENT: 1.0, CHILD: 1.0},
    )

    plan = _place(report, child_of={PARENT: CHILD}, observations=observations)

    placed = [p.reader_id for p in plan.accepted]
    assert placed in ([], [CHILD]), (
        f"declaring the outer row as an ancestor must never move the device onto "
        f"the parent; placed={_placed_pairs(plan)!r}"
    )


# --------------------------------------------------------------------------
# 5-6: the ordinary shapes must keep working.
# --------------------------------------------------------------------------


def test_a_device_alone_on_a_child_is_placed_with_no_tie_involved() -> None:
    """Only the child moves: the parent holds flat.  Nothing ambiguous here.

    This is the simplest nested install, and it must keep working.  It also
    proves the fix does not make the planner *depend* on a tie being present.
    """
    observations = cycles({PARENT: 0.0, CHILD: 60.0}, base=_two_clamps())
    report = correlate(
        observations,
        now=NOW,
        row_noise_w={PARENT: 1.0, CHILD: 1.0},
    )

    plan = _place(report, child_of={CHILD: PARENT}, observations=observations)

    placed = _placed_pairs(plan)
    assert placed == [(ENTITY, 60.0)], (
        f"a device alone on the child places at its delta; got {placed!r} "
        f"refused={dict(plan.refused)!r}"
    )


def test_a_three_reader_chain_places_on_the_deepest_row() -> None:
    """root > parent > child, all moving by the same delta: the child is the row.

    Every ancestor corroborates the step and none of them carries the fixture
    more specifically than the deepest row.  Placing anywhere above the child
    would credit a row that contains other circuits.
    """
    observations = cycles(
        {GRAND: 60.0, PARENT: 60.0, CHILD: 60.0},
        base={GRAND: 5000.0, PARENT: PARENT_BASE_W, CHILD: CHILD_BASE_W},
    )
    report = correlate(
        observations,
        now=NOW,
        row_noise_w={GRAND: 1.0, PARENT: 1.0, CHILD: 1.0},
    )

    plan = _place(
        report, child_of={CHILD: PARENT, PARENT: GRAND}, observations=observations
    )

    placed = _placed_pairs(plan)
    assert placed == [(ENTITY, 60.0)], (
        f"the deepest declared row is the one the fixture is on; got {placed!r} "
        f"refused={dict(plan.refused)!r} "
        f"matches={[(m.ct_id, m.tied_with) for m in report.matches]!r}"
    )
    assert plan.accepted[0].reader_id == CHILD, plan.accepted[0].reader_id


# --------------------------------------------------------------------------
# 7-8: what the prune must *not* do, measured rather than assumed.
# --------------------------------------------------------------------------


def test_one_undeclared_rival_keeps_an_open_pair_ambiguous() -> None:
    """The containment anchor needs **every** larger row declared, not just one.

    Here the child is ordered under ``ct_parent`` but a second row stepped by
    even more and nothing declares it.  That second pair is still a hierarchy
    *or* a scene, and no declaration settles it, so the refusal stands.  Without
    this, one declared edge would quietly resolve every rival the report named --
    the class of over-reach that turns one declaration into a licence to guess.
    """
    stranger = "ct_stranger"
    observations = cycles(
        {PARENT: 100.0, CHILD: 60.0, stranger: 95.0},
        base={PARENT: PARENT_BASE_W, CHILD: CHILD_BASE_W, stranger: 4000.0},
    )
    report = correlate(
        observations,
        now=NOW,
        row_noise_w={PARENT: 1.0, CHILD: 1.0, stranger: 1.0},
    )
    by_ct = {match.ct_id: match for match in report.matches}
    assert by_ct[CHILD].containment_open, (
        "this fixture requires the child to be in an open containment; got "
        f"{[(m.ct_id, m.containment_open) for m in report.matches]!r}"
    )

    plan = _place(
        report,
        readers=reader_roles(_branch_spec(PARENT, CHILD, stranger)),
        child_of={CHILD: PARENT},
        observations=observations,
    )

    assert plan.accepted == (), (
        f"an undeclared larger row keeps the pair ambiguous; got {_placed_pairs(plan)!r}"
    )
    assert "stepped by different amounts" in plan.refused.get(ENTITY, ""), (
        f"the R-6 refusal must stand for the undeclared pair; got "
        f"{plan.refused.get(ENTITY)!r}"
    )


def test_the_level_settles_the_tie_whatever_order_the_ids_sort_in() -> None:
    """The **level** decides which tied row is the parent, not the id order.

    ``correlate`` breaks an equal-confidence tie on ``ct_id``, and an endpoint id
    has no relation to depth, so whether the outer row sorts first is arbitrary.
    A fix that anchors on "the row the ranking chose" therefore works for
    ``ct_panel``/``ct_branch1`` and refuses ``ct_main``/``ct_sub`` -- the *same*
    physical install, decided by spelling.  That is the defect this test pins.

    The direction is not missing.  The user's invariant is explicit: **"parent
    current ALWAYS larger than child"**.  That is a fact about the row *level*,
    and every :class:`EntityObservation` carries the levels either side of the
    transition in ``before_w``/``after_w``.  The parent reads 2000 W and the
    child 300 W at every instant; both step by the same 60 W.  The declaration
    says *these two are nested*, and the level says *which one is outer*.

    So the four spellings below are one install and must give one answer: the
    child, at 60 W -- and in particular the two where the outer row sorts first
    must not refuse.
    """
    for outer, inner in (
        ("ct_main", "ct_sub"),  # outer sorts first: refused before the level rule
        ("ct_sub", "ct_main"),  # inner sorts first: worked before the level rule
        ("ct_a_outer", "ct_c_inner"),  # outer sorts first
        ("ct_alpha", "ct_zulu"),  # extreme: outer first
    ):
        observations = cycles(
            {outer: 60.0, inner: 60.0},
            base={outer: PARENT_BASE_W, inner: CHILD_BASE_W},
        )
        report = correlate(
            observations,
            now=NOW,
            row_noise_w={outer: 1.0, inner: 1.0},
        )

        plan = _place(
            report,
            readers=reader_roles(_branch_spec(outer, inner)),
            child_of={inner: outer},
            observations=observations,
        )

        placed = _placed_pairs(plan)
        assert placed == [(ENTITY, 60.0)], (
            f"parent={outer!r} child={inner!r}: the levels say which row is outer, "
            f"so this must place 60 W on the child whichever id sorts first; got "
            f"{placed!r} refused={dict(plan.refused)!r}"
        )
        assert plan.accepted[0].reader_id == inner, (
            f"parent={outer!r} child={inner!r}: placed on "
            f"{plan.accepted[0].reader_id!r}, which is the outer row"
        )


def test_an_inverted_declaration_is_refused_by_the_level() -> None:
    """A declaration that contradicts the levels is not evidence, so it refuses.

    The physical parent reads 2000 W and the child 300 W.  Declaring the *smaller*
    row as the parent is the opposite of what the levels say, and levels are the
    one thing that can tell a correct declaration from an inverted one.  The
    honest answer is the R-3 refusal: the wiring contradicts the measurement, so
    neither row is identified.  Crediting either would be a guess -- and crediting
    the outer clamp is the nested-CT double count this repository forbids.

    This is the guard that keeps the level rule from becoming "trust whatever the
    caller declared".  The previous version of this file accepted the refusal here
    only by *also* refusing the correct ordering; the level rule must refuse the
    inverted one while placing the correct one.
    """
    # ``ct_parent`` reads 2000 W, ``ct_child`` reads 300 W.
    observations = cycles({PARENT: 60.0, CHILD: 60.0}, base=_two_clamps())
    report = correlate(
        observations,
        now=NOW,
        row_noise_w={PARENT: 1.0, CHILD: 1.0},
    )

    # Inverted: the outer (and larger) row declared as the child of the smaller.
    plan = _place(report, child_of={PARENT: CHILD}, observations=observations)

    assert plan.accepted == (), (
        "a declaration that contradicts the measured levels must not place "
        f"anything; got {_placed_pairs(plan)!r}"
    )
    assert "moved identically" in plan.refused.get(ENTITY, ""), (
        f"an inverted declaration keeps the R-3 refusal; got "
        f"{plan.refused.get(ENTITY)!r}"
    )

