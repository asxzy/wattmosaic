"""R-2 independence and R-3 containment in the confidence-ranking kernel.

Two defects from ``docs/specs/switch-event-correlation/design.md`` §8a, both
about *what one event is* and *what a tie means*:

**R-2 -- a retry burst is one measurement, not four.**  A HAP/Zigbee retry
re-sends the same state change, and a flicker is one physical event split by
report jitter.  The gate path collapses transitions within
:data:`~wattmosaic_engine.ingestion.correlation.MIN_PAIR_GAP_S` and counts
physical *pairs*; the ranking path counted raw edges, so one event reported
four times outranked one genuine cycle (0.963 vs 0.834) and a single cycle was
credited ``corroboration = 0.632`` as if it were two independent
corroborations.  The ranking now shares the gate path's filter and its
``_count_pairs`` helper, so the two cannot drift apart again.

**R-3 -- a tie is not an answer.**  With a parent and a child reader
(``ct_parent`` contains ``ct_child``) and one load on the child, both rank
identically; the old sort broke that tie on a string comparison and a consumer
taking ``matches[0]`` placed the load on the parent row -- the nested-CT double
count the repository forbids.  A tie is expressed here
(:attr:`~wattmosaic_engine.ingestion.correlation.SwitchMatch.tied_with`) rather
than broken, and the consumer's obligation is explicit: a non-identifiable
match is never a placement.

Every value is exact and noise-free except where a test deliberately sets a
noise floor.  No database, no Home Assistant, no clock.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta

import pytest
from wattmosaic_engine.disaggregation.auto_placement import (
    confidence_vector_for_match,
    plan_placements,
    reader_roles,
)
from wattmosaic_engine.ingestion.correlation import (
    MIN_PAIR_GAP_S,
    EntityObservation,
    SwitchMatch,
    correlate,
)

ENTITY = "light.fixture"
CT = "ct_a"
T0 = datetime(2026, 12, 1, 12, 0, 0, tzinfo=UTC)
NOW = datetime(2026, 12, 2, 12, 0, 0, tzinfo=UTC)
STEP = timedelta(minutes=10)


# --------------------------------------------------------------------------- #
# Fixtures: exact before/after rows, no noise unless a test asks for one.
# --------------------------------------------------------------------------- #


def _edge(
    at: datetime,
    was_on: bool,
    before: dict[str, float],
    after: dict[str, float],
) -> EntityObservation:
    return EntityObservation(
        entity_id=ENTITY, at=at, was_on=was_on, before_w=before, after_w=after
    )


def _rise(at: datetime, ct: str, base_w: float, step_w: float) -> EntityObservation:
    """One ON transition on one reader."""
    return _edge(at, True, {ct: base_w}, {ct: base_w + step_w})


def _fall(at: datetime, ct: str, base_w: float, step_w: float) -> EntityObservation:
    """One OFF transition on one reader."""
    return _edge(at, False, {ct: base_w + step_w}, {ct: base_w})


def _cycle(
    index: int, *, ct: str = CT, base_w: float = 100.0, step_w: float = 35.0
) -> list[EntityObservation]:
    """One full ON+OFF cycle, far wider than any pairing window."""
    at = T0 + 2 * index * STEP
    return [_rise(at, ct, base_w, step_w), _fall(at + STEP / 2, ct, base_w, step_w)]


def _retry_burst(
    ct: str = CT, *, base_w: float = 100.0, step_w: float = 35.0
) -> list[EntityObservation]:
    """One physical ON, delivered four times in three seconds, then the OFF.

    This is the measured shape: every retry re-publishes the *same* rising step
    (the recorder row is re-read around the re-sent state change), so the raw
    edge count is four while the physical event is one.
    """
    return [
        *(
            _rise(T0 + timedelta(seconds=offset), ct, base_w, step_w)
            for offset in range(4)
        ),
        _fall(T0 + STEP, ct, base_w, step_w),
    ]


def _matches(
    observations: Sequence[EntityObservation], noise: dict[str, float] | None = None
) -> tuple[SwitchMatch, ...]:
    return correlate(observations, now=NOW, row_noise_w=noise or {}).matches


def _top(matches: tuple[SwitchMatch, ...], ct: str = CT) -> SwitchMatch:
    for match in matches:
        if match.ct_id == ct:
            return match
    raise AssertionError(f"no match on {ct!r}; got {[m.ct_id for m in matches]!r}")


def _corroboration_pairs(match: SwitchMatch) -> float:
    """The physical pair count behind ``corroboration``.

    ``corroboration = 1 - exp(-pairs)``, so ``-ln(1 - corroboration)`` recovers
    the count.  Asserting on it pins *what is counted* -- independent physical
    toggles -- without pinning the saturation shape, which is calibration.
    """
    return -math.log1p(-match.corroboration)


# --------------------------------------------------------------------------- #
# R-2  Independence: one physical event is one measurement.
# --------------------------------------------------------------------------- #


def test_a_retry_burst_does_not_outrank_the_cycle_it_reports() -> None:
    """Four reports of one ON edge are that one edge, never four corroborations.

    Measured before the fix: burst 0.963 against genuine cycle 0.834.  A retry
    burst is normal on a HAP/Zigbee install, so this is a live path.
    """
    genuine = _cycle(0)
    burst = _retry_burst()

    # Guard the fixture: one physical event, well inside the pairing window.
    offsets = [
        (later.at - earlier.at).total_seconds()
        for earlier, later in zip(burst, burst[1:], strict=False)
    ]
    assert min(offsets) < MIN_PAIR_GAP_S, offsets

    real = _top(_matches(genuine, {CT: 2.0}))
    noisy = _top(_matches(burst, {CT: 2.0}))

    assert noisy.confidence <= real.confidence + 1e-9, (
        f"a retry burst ({noisy.confidence:.3f}) outranks the one cycle it reports "
        f"({real.confidence:.3f})"
    )
    # Stronger and more useful: the burst *is* the same evidence, so it scores
    # exactly the same.  Nothing was gained by reporting the event three times.
    assert noisy.confidence == pytest.approx(real.confidence), (
        f"burst {noisy.confidence:.4f} vs cycle {real.confidence:.4f}: the retries "
        "were counted as extra independent measurements"
    )
    assert noisy.measured_transitions == real.measured_transitions, (
        "the denominator behind response_rate must count independent transitions, "
        f"got {noisy.measured_transitions} for the burst"
    )


def test_a_flicker_is_one_event_and_never_beats_a_real_cycle() -> None:
    """on/off/on within two seconds is one event split by jitter, not two cycles.

    Measured before the fix: the flicker scored 0.900 with
    ``corroboration = 0.777``, i.e. more independent corroboration than one
    genuine cycle (0.632) from a single physical event.
    """
    flicker = [
        _rise(T0, CT, 100.0, 35.0),
        _fall(T0 + timedelta(seconds=1), CT, 100.0, 35.0),
        _rise(T0 + timedelta(seconds=2), CT, 100.0, 35.0),
    ]
    one = _cycle(0)
    two = [*_cycle(0), *_cycle(1)]

    jittery = _top(_matches(flicker, {CT: 2.0}))
    single = _top(_matches(one, {CT: 2.0}))
    solid = _top(_matches(two, {CT: 2.0}))

    assert jittery.confidence <= single.confidence, (
        f"a 2 s flicker ({jittery.confidence:.3f}) outranks one real cycle "
        f"({single.confidence:.3f})"
    )
    assert jittery.confidence < solid.confidence, (
        f"a 2 s flicker ({jittery.confidence:.3f}) outranks two real cycles "
        f"({solid.confidence:.3f})"
    )
    assert _corroboration_pairs(jittery) == pytest.approx(
        _corroboration_pairs(single)
    ), (
        "the flicker was credited more independent corroboration than the one "
        f"event it is: {jittery.corroboration:.3f} vs {single.corroboration:.3f}"
    )


def test_corroboration_counts_physical_pairs() -> None:
    """One cycle is one corroboration; three cycles are three, not six.

    The count is the number of independent physical toggles, so one event
    re-reported nine times still counts once.
    """
    single = _top(_matches(_cycle(0), {CT: 2.0}))
    triple = _top(_matches([item for index in range(3) for item in _cycle(index)], {CT: 2.0}))
    repeated = _top(_matches(_retry_burst(), {CT: 2.0}))

    assert _corroboration_pairs(single) == pytest.approx(1.0)
    assert _corroboration_pairs(triple) == pytest.approx(3.0)
    assert single.corroboration < triple.corroboration
    assert _corroboration_pairs(repeated) == pytest.approx(1.0), (
        "one cycle reported four times counted as "
        f"{_corroboration_pairs(repeated):.2f} corroborations"
    )


# --------------------------------------------------------------------------- #
# R-3  Containment: a tie is expressed, never broken by string order.
# --------------------------------------------------------------------------- #

#: A realistic branch: the parent carries everything, the child is one loop under
#: it, and two neighbours sit still.  The quiet rows matter -- without them
#: ``specificity`` collapses and the pair would sit *below* the auto-place floor,
#: so a refusal would prove nothing about identifiability.
BASE_W = {
    "ct_parent": 1000.0,
    "ct_child": 600.0,
    "ct_quiet_a": 120.0,
    "ct_quiet_b": 90.0,
}
NOISE = dict.fromkeys(BASE_W, 1.0)


def _nested_cycles(count: int, *, child_w: float = 35.0) -> list[EntityObservation]:
    """``count`` cycles of one load that sits inside the child reader only.

    The parent sees the child's load because it contains it, so both rows move
    by exactly the same watts.  That equality *is* the containment signature:
    no single event can say which of the two rows the load is on.
    """
    observations: list[EntityObservation] = []
    for index in range(count):
        at = T0 + 2 * index * STEP
        before = dict(BASE_W)
        after = dict(BASE_W)
        after["ct_parent"] += child_w
        after["ct_child"] += child_w
        observations.append(_edge(at, True, before, after))
        observations.append(_edge(at + STEP / 2, False, after, before))
    return observations


def _branch_roles(*ct_ids: str) -> dict[str, str]:
    return reader_roles(
        [{"endpoint_id": ct_id, "kind": "ct", "scope": "circuit"} for ct_id in ct_ids]
    )


def test_nested_rows_tie_and_the_tie_is_expressed() -> None:
    """A parent and a child that move together are one hypothesis, not two answers.

    Measured before the fix: both scored 0.8345 and the sort broke the tie on
    ``ct_id``, so ``matches[0]`` was ``ct_parent`` -- the nested-CT double
    count.  The tie must be stated, and the consumer must be unable to take the
    top match as a placement.
    """
    report = correlate(_nested_cycles(2), now=NOW, row_noise_w=NOISE)
    by_ct = {match.ct_id: match for match in report.matches}
    parent = by_ct["ct_parent"]
    child = by_ct["ct_child"]

    assert parent.confidence == pytest.approx(child.confidence)
    assert parent.tied_with == ("ct_child",), parent.tied_with
    assert child.tied_with == ("ct_parent",), child.tied_with
    assert parent.identifiable is False
    assert child.identifiable is False
    # The head of the list is *not* a confident answer: whatever the alphabetical
    # order happens to be, the winner is flagged as non-identifiable.
    assert report.matches[0].tied_with, (
        "the top match presents a tie as an answer: "
        f"{report.matches[0].ct_id!r} with no tie marker"
    )
    # ``identifiability`` is the one component a tie may not claim, and it is
    # the one the contract uses for "which reader is this on".  ``None`` is
    # absent, never a fabricated 1.0 (HB §18, DEC-19).
    assert confidence_vector_for_match(parent).identifiability is None
    # The tie is above the auto-place floor with quiet neighbours, so a refusal
    # below can only come from the tie itself.
    assert parent.confidence > 0.75

    plan = plan_placements(
        report=report, readers=_branch_roles("ct_parent", "ct_child", "ct_quiet_a")
    )

    assert plan.accepted == (), (
        "a nested, non-identifiable pair was placed on "
        f"{[p.reader_id for p in plan.accepted]!r}"
    )
    reason = plan.refused[ENTITY]
    assert "moved identically" in reason, reason
    assert "cannot tell which" in reason, reason
    assert "ct_parent" in reason and "ct_child" in reason, reason
    assert ENTITY in plan.unresolved, "the refusal must also be unresolved, not silent"


def test_nested_rows_tie_even_when_their_noise_differs() -> None:
    """The tie cannot rest on equal scores: real rows have different jitter.

    A parent row jitters more than a branch row, so the same physical step makes
    the parent's *statistical* score lower.  That is measurement quality, not
    location: the evidence still does not say which row the load is on, and the
    marker has to be independent of the sort order.
    """
    report = correlate(
        _nested_cycles(2),
        now=NOW,
        row_noise_w={
            "ct_parent": 8.0,
            "ct_child": 0.5,
            "ct_quiet_a": 1.0,
            "ct_quiet_b": 1.0,
        },
    )
    by_ct = {match.ct_id: match for match in report.matches}
    parent = by_ct["ct_parent"]
    child = by_ct["ct_child"]

    assert parent.confidence != pytest.approx(child.confidence), (
        "this fixture is meant to have unequal statistical scores"
    )
    assert parent.tied_with == ("ct_child",), (
        f"parent {parent.ct_id!r} contradicts the child but is not marked tied"
    )
    assert child.tied_with == ("ct_parent",)

    plan = plan_placements(
        report=report, readers=_branch_roles("ct_parent", "ct_child", "ct_quiet_a")
    )
    assert plan.accepted == ()


def test_genuinely_unequal_readers_still_order_strictly() -> None:
    """The anti-flattening guard: different steps are a different answer.

    A parent row that moves 60 W while the child inside it moves 15 W is not a
    containment tie -- the extra 45 W is a load that is *not* on the child, so
    the parent ranks strictly higher.  R-6 does not flatten that ordering: the
    two scores stay different.  What R-6 adds is that *which* row the load is on
    is not settled by a two-row containment, because two independent circuits on
    one scene look the same, so the planner refuses rather than placing the
    parent's 60 W -- the old behaviour this test used to pin.

    The ordering half of the guard is unchanged and still asserted here.
    """
    off = dict(BASE_W)
    on = {**BASE_W, "ct_parent": BASE_W["ct_parent"] + 60.0, "ct_child": BASE_W["ct_child"] + 15.0}
    report = correlate(
        [_edge(T0, True, off, on), _edge(T0 + STEP / 2, False, on, off)],
        now=NOW,
        row_noise_w={**NOISE, "ct_parent": 10.0, "ct_child": 10.0},
    )
    by_ct = {match.ct_id: match for match in report.matches}
    parent = by_ct["ct_parent"]
    child = by_ct["ct_child"]

    assert parent.tied_with == (), parent.tied_with
    assert child.tied_with == (), child.tied_with
    assert parent.confidence > child.confidence + 1e-6, (
        f"a 60 W parent step ({parent.confidence:.3f}) and a 15 W child step "
        f"({child.confidence:.3f}) were flattened into a tie"
    )
    assert report.matches[0].ct_id == "ct_parent"
    # Different steps are measured, not declared: the pair is an open containment,
    # not a tie, and neither row identifies the load on its own (design §8a R-6).
    assert parent.containment_open is True
    assert child.containment_open is True
    assert parent.identifiable is False
    assert child.identifiable is False

    plan = plan_placements(
        report=report, readers=_branch_roles("ct_parent", "ct_child", "ct_quiet_a")
    )
    assert plan.accepted == (), (
        "a two-row containment was resolved onto "
        f"{[p.reader_id for p in plan.accepted]!r} although the evidence cannot say "
        "whether it is a hierarchy or a scene"
    )
    assert "cannot tell which" in plan.refused[ENTITY], plan.refused[ENTITY]


def test_a_match_with_no_rival_is_identifiable_by_default() -> None:
    """A hand-built or single-reader match claims no tie it never measured."""
    single = _top(_matches(_cycle(0), {CT: 2.0}))

    assert single.tied_with == ()
    assert single.identifiable is True
    built = SwitchMatch(
        entity_id=ENTITY,
        ct_id=CT,
        confidence=0.9,
        response_rate=1.0,
        agreement=1.0,
        typical_w=35.0,
        strength=1.0,
        specificity=1.0,
        symmetry=1.0,
        corroboration=0.6,
    )
    assert built.tied_with == ()
    assert built.identifiable is True


def test_the_ranked_payload_carries_the_tie_for_the_panel() -> None:
    """The panel is a consumer too: the tie is in the payload, not in a log line.

    A panel that renders ``ranked[0]`` as "best match 0.94 on ct_parent" would
    be the same silent bad answer in a different place, so the payload names the
    rival rows and says the match is not identifiable.
    """
    from wattmosaic_engine.core.discovery_api import _ranked_payload

    report = correlate(_nested_cycles(2), now=NOW, row_noise_w=NOISE)
    plan = plan_placements(
        report=report, readers=_branch_roles("ct_parent", "ct_child")
    )

    entry = _ranked_payload(plan)[0]
    assert entry["identifiable"] is False
    assert entry["tied_with"], entry
    assert {entry["ct_id"], *entry["tied_with"]} == {"ct_parent", "ct_child"}
    assert entry["placed"] is False
    assert "moved identically" in entry["reason"]
