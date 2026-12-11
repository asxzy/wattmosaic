"""The ranked consumer: one auto-place floor, one code path, truthful refusals.

``plan_placements`` reads :attr:`CorrelationReport.matches` -- the ranked list --
and never ``report.candidates`` (the gate path).  Ranking scores every pairing,
so the *write* needs a threshold: without one every weak hypothesis would become
a device.  These tests pin that threshold (design doc OPEN-1), the fact that it
is configurable rather than a module switch, and that a refused fixture names
the reason the ranking actually gives.

Every test here failed before the ranked consumer existed: on the gate path the
one-cycle fixture below has ``MIN_CORROBORATIONS = 3`` unmet, so ``candidates``
was empty and the plan was empty for the wrong reason.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from wattmosaic_engine.disaggregation.auto_placement import (
    AUTO_PLACE_FLOOR,
    Placement,
    PlacementPlan,
    confidence_vector_for_match,
    plan_placements,
    reader_roles,
)
from wattmosaic_engine.ingestion.correlation import (
    CorrelationReport,
    EntityObservation,
    SwitchMatch,
    correlate,
)

T0 = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
ENTITY = "light.study"
CT_ID = "ct_study"


def _match(
    *,
    entity_id: str = ENTITY,
    ct_id: str = CT_ID,
    confidence: float = 0.8,
    typical_w: float = 40.0,
) -> SwitchMatch:
    return SwitchMatch(
        entity_id=entity_id,
        ct_id=ct_id,
        confidence=confidence,
        response_rate=0.9,
        agreement=0.9,
        typical_w=typical_w,
        strength=0.8,
        specificity=0.9,
        symmetry=0.9,
        corroboration=0.6,
    )


def _roles(role: str = "branch") -> dict[str, str]:
    return reader_roles([{"endpoint_id": CT_ID, "kind": "ct", "scope": role}])


def _plan(report: CorrelationReport, **kwargs: object) -> PlacementPlan:
    return plan_placements(report=report, readers=_roles(), **kwargs)  # type: ignore[arg-type]


# --------------------------------------------------------------------------- #
# The floor
# --------------------------------------------------------------------------- #


def test_a_hypothesis_below_the_floor_is_ranked_but_not_placed() -> None:
    """A weak match is reported with its rank and left alone (OPEN-1).

    The difference between "the engine found nothing" and "the engine found
    something it does not trust yet" is the whole point of ranking: the second
    one is actionable, the first is not.
    """
    report = CorrelationReport(matches=(_match(confidence=0.62),))

    plan = _plan(report)

    assert plan.accepted == ()
    assert plan.ranked[ENTITY].confidence == pytest.approx(0.62)
    assert ENTITY in plan.unresolved
    reason = plan.refused[ENTITY]
    assert "0.62" in reason, reason
    assert "floor" in reason, reason


def test_a_hypothesis_at_the_floor_is_placed() -> None:
    """The floor is inclusive: exactly at the threshold is enough evidence."""
    report = CorrelationReport(matches=(_match(confidence=AUTO_PLACE_FLOOR),))

    plan = _plan(report)

    assert [p.entity_id for p in plan.accepted] == [ENTITY]


def test_the_default_floor_is_the_documented_value() -> None:
    """Default 0.75, and it lives on the function rather than in a global.

    ``AUTO_PLACE_FLOOR`` is the parameter's default value, not a module-level
    switch the caller has to mutate, so two callers cannot fight over it.
    """
    assert pytest.approx(0.75) == AUTO_PLACE_FLOOR
    # A 0.62 match is below the default and above nothing.
    assert not _plan(CorrelationReport(matches=(_match(confidence=0.62),))).accepted
    # And with the default, a 0.80 match is accepted.
    assert _plan(CorrelationReport(matches=(_match(confidence=0.80),))).accepted


def test_the_floor_is_configurable_per_call() -> None:
    """A caller with a reason to accept weaker evidence says so itself."""
    report = CorrelationReport(matches=(_match(confidence=0.55),))

    strict = plan_placements(report=report, readers=_roles())
    tolerant = plan_placements(report=report, readers=_roles(), min_confidence=0.5)

    assert strict.accepted == ()
    assert [p.entity_id for p in tolerant.accepted] == [ENTITY]
    # Raising it the other way refuses evidence the default would accept.
    relaxed = CorrelationReport(matches=(_match(confidence=0.8),))
    assert plan_placements(
        report=relaxed, readers=_roles(), min_confidence=0.95
    ).accepted == ()


def test_the_floor_is_not_a_fallback_to_the_gate_path() -> None:
    """One code path, and it reads ``matches`` (HB §16: no compatibility shim).

    A report carrying gate-path ``candidates`` and no ranked matches must place
    *nothing*.  Falling back would create two drifting sources of truth, and the
    gate path's own answer for the same evidence was the bug being fixed.
    """
    from wattmosaic_engine.ingestion.correlation import CtCandidate

    gate_only = CorrelationReport(
        candidates=(
            CtCandidate(
                entity_id=ENTITY,
                ct_id=CT_ID,
                corroborations=3,
                agreement=1.0,
                typical_on_w=40.0,
                typical_off_w=40.0,
            ),
        )
    )

    assert _plan(gate_only).accepted == ()
    assert _plan(gate_only).ranked == {}


# --------------------------------------------------------------------------- #
# The refusals name the ranking's true reason
# --------------------------------------------------------------------------- #


def test_a_main_row_is_refused_by_name_even_above_the_floor() -> None:
    report = CorrelationReport(matches=(_match(confidence=0.99),))

    plan = plan_placements(report=report, readers=_roles("panel_feed"))

    assert plan.accepted == ()
    assert "whole installation" in plan.refused[ENTITY]
    # It cleared the floor, so this is a *refusal*, not an unresolved entity:
    # "no hypothesis cleared the floor" would be false here.
    assert ENTITY not in plan.unresolved


def test_an_owned_row_is_refused_by_name() -> None:
    report = CorrelationReport(matches=(_match(confidence=0.99),))

    plan = plan_placements(
        report=report, readers=_roles(), owned_readers={CT_ID: "dev_lights"}
    )

    assert plan.accepted == ()
    assert "already owned" in plan.refused[ENTITY]


def test_a_user_linked_entity_is_refused_by_name() -> None:
    """User knowledge always wins, and the refusal says so in plain words."""
    report = CorrelationReport(matches=(_match(confidence=0.99),))

    plan = plan_placements(
        report=report, readers=_roles(), user_entities={ENTITY}
    )

    assert plan.accepted == ()
    assert "already configured by the user" in plan.refused[ENTITY]


def test_a_non_positive_step_is_refused_rather_than_placed_at_zero() -> None:
    """Absent is ``None``, never 0: no measured step means no attribution."""
    report = CorrelationReport(matches=(_match(confidence=0.99, typical_w=0.0),))

    plan = _plan(report)

    assert plan.accepted == ()
    assert "not positive" in plan.refused[ENTITY]


# --------------------------------------------------------------------------- #
# The placement keeps the ranked hypothesis, and the components stay named
# --------------------------------------------------------------------------- #


def test_the_best_hypothesis_is_the_one_placed() -> None:
    """``matches`` is sorted best-first; place its head, not its tail."""
    best = _match(ct_id="ct_good", confidence=0.9)
    worse = _match(ct_id="ct_other", confidence=0.8)
    readers = reader_roles(
        [
            {"endpoint_id": "ct_good", "kind": "ct", "scope": "branch"},
            {"endpoint_id": "ct_other", "kind": "ct", "scope": "branch"},
        ]
    )

    plan = plan_placements(
        report=CorrelationReport(matches=(best, worse)), readers=readers
    )

    assert [p.reader_id for p in plan.accepted] == ["ct_good"]
    assert plan.accepted[0].match is best


def test_the_components_map_onto_the_contract_vector_without_a_scalar() -> None:
    """Design §4.3's mapping, and no blended scalar is added to a contract."""
    match = _match()
    vector = confidence_vector_for_match(match)

    assert vector.event_association == pytest.approx(match.response_rate)
    assert vector.measurement_quality == pytest.approx(match.strength)
    assert vector.identifiability == pytest.approx(match.specificity)
    assert vector.sample_coverage == pytest.approx(match.corroboration)
    assert vector.topology_consistency == pytest.approx(match.agreement)
    # Never assessed by the ranking: absent, not a fabricated number (HB §18).
    assert vector.model_fit is None
    assert vector.freshness is None
    # The contract forbids a blended scalar (ADR-0007, DEC-24).
    assert "confidence" not in type(vector).model_fields


def test_a_hand_built_placement_keeps_its_old_shape() -> None:
    """A placement with no hypothesis is still constructible (tests use it)."""
    placement = Placement(
        device_id="dev_auto_x", entity_id="light.x", reader_id=CT_ID, on_w=10.0
    )
    assert placement.match is None
    assert placement.confidence is None


# --------------------------------------------------------------------------- #
# Through the real kernel: the shape the acceptance case exercises
# --------------------------------------------------------------------------- #


def _one_cycle(
    entity_id: str, *, watts: float, noise_w: float, answered: tuple[bool, ...] = (True,)
) -> CorrelationReport:
    base = 100.0
    observations: list[EntityObservation] = []
    for index, hit in enumerate(answered):
        at = T0 + timedelta(minutes=20 * index)
        step = watts if hit else 0.0
        observations.append(
            EntityObservation(
                entity_id=entity_id,
                at=at,
                was_on=True,
                before_w={CT_ID: base},
                after_w={CT_ID: base + step},
            )
        )
        observations.append(
            EntityObservation(
                entity_id=entity_id,
                at=at + timedelta(minutes=3),
                was_on=False,
                before_w={CT_ID: base + step},
                after_w={CT_ID: base},
            )
        )
    return correlate(
        observations, now=T0 + timedelta(hours=3), row_noise_w={CT_ID: noise_w}
    )


def test_a_clean_cycle_places_on_the_only_row_through_the_real_kernel() -> None:
    """The smallest possible install: the kernel's rank is enough to place."""
    report = _one_cycle(ENTITY, watts=60.0, noise_w=0.5)

    plan = _plan(report)

    assert [p.entity_id for p in plan.accepted] == [ENTITY]
    assert plan.accepted[0].on_w == pytest.approx(60.0)
    # The gate path's complaint is gone: it no longer describes this fixture.
    assert ENTITY not in plan.unresolved


def test_a_thin_cycle_is_ranked_and_left_alone() -> None:
    """A row that answered one of two cycles is ranked, but below the floor.

    Ranking does not *hide* thin evidence: the pairing is in ``matches`` with a
    confidence and a reason it is low.  The floor is what keeps it from becoming
    a device.  (Asserted qualitatively -- the kernel's absolute calibration is
    Task A's, so this pins the *behaviour*, not the constant.)
    """
    report = _one_cycle(ENTITY, watts=60.0, noise_w=2.0, answered=(True, False))

    assert report.matches, "the kernel must still rank the pairing"
    best = report.matches[0]
    assert best.confidence < AUTO_PLACE_FLOOR, (
        "a row that answered half the transitions must not clear the floor: "
        f"confidence={best.confidence:.3f}"
    )

    plan = _plan(report)

    assert plan.accepted == ()
    assert plan.ranked[ENTITY].confidence == pytest.approx(best.confidence)
    assert ENTITY in plan.unresolved
    assert "floor" in plan.refused[ENTITY]


# --------------------------------------------------------------------------- #
# Through ``discover_placements``: the payload the panel actually receives
# --------------------------------------------------------------------------- #


def _one_cycle_source(
    *, watts_per_cycle: tuple[float, ...] = (19.57,) 
) -> dict[str, list[dict]]:
    """One CT row and one switch.

    ``watts_per_cycle`` gives the step each cycle moves the row by; a cycle of
    ``0.0`` is a switch transition the row did not answer.  One cycle is
    deliberately below the gate path's ``MIN_CORROBORATIONS``: this is the
    simplest install, and it is exactly the case the gate path refused.
    """
    from tests.unit.test_discover_placements import (
        BASELINE_W,
        _fill,
        _sample,
        _start,
    )

    start = _start()
    ct: list[dict] = [_sample(start, BASELINE_W)]
    fixture: list[dict] = [_sample(start, "off")]
    moment = start
    for watts in watts_per_cycle:
        on_at = moment + timedelta(minutes=10)
        off_at = on_at + timedelta(minutes=3)
        _fill(ct, moment, on_at, BASELINE_W)
        fixture.append(_sample(on_at, "on"))
        _fill(ct, on_at, off_at, BASELINE_W + watts)
        fixture.append(_sample(off_at, "off"))
        moment = off_at
    _fill(ct, moment, moment + timedelta(minutes=5), BASELINE_W)
    return {
        "sensor.ct1_power": sorted(ct, key=lambda row: row["lu"]),
        "light.first": sorted(fixture, key=lambda row: row["lu"]),
    }


def _states(*entity_ids: str) -> list[dict]:
    return [{"entity_id": entity_id, "state": "off", "attributes": {}} for entity_id in entity_ids]


def test_one_clean_cycle_places_through_the_whole_discovery_route(tmp_path: object) -> None:
    """The user's complaint, end to end through ``discover_placements``.

    One CT, one switch, one clean on/off cycle: the payload reports a placement
    with a sane measured wattage.  Before the ranked consumer this returned
    ``accepted: []`` with ``unresolved: too_few_corroborations``.
    """
    import asyncio
    from pathlib import Path

    from tests.unit.test_discover_placements import _core

    core, db, _ = _core(
        Path(str(tmp_path)), payload=_one_cycle_source(), states=_states("light.first")
    )

    result = asyncio.run(core.discover_placements(lookback_hours=24, apply=False))

    assert [item["entity_id"] for item in result["accepted"]] == ["light.first"]
    placement = result["accepted"][0]
    assert placement["ct_id"] == "ct1"
    assert placement["on_w"] == pytest.approx(19.57, abs=0.1)
    # The gate path's complaint must not describe a fixture that was placed.
    assert "light.first" not in result["unresolved"]
    assert "too_few_corroborations" not in result["notes"]
    assert result["applied"] is False
    assert db.repos.entities.devices() == [], "analysis alone writes nothing"


def test_the_payload_keeps_every_frozen_key_and_reports_the_rank(tmp_path: object) -> None:
    """The response shape is frozen; the rank is additive and truthful.

    ``corroborations`` and ``specificity_z`` are gate-path vocabulary with no
    ranked equivalent, so they are ``None`` rather than a differently-meaning
    number under the same name (HB §18).  ``off_w`` is also ``None``: the ranked
    match measures one median step, not a separate off measurement.
    """
    import asyncio
    from pathlib import Path

    from tests.unit.test_discover_placements import _core

    core, _, _ = _core(
        Path(str(tmp_path)), payload=_one_cycle_source(), states=_states("light.first")
    )

    result = asyncio.run(core.discover_placements(lookback_hours=24, apply=False))

    assert {
        "ok",
        "applied",
        "lookback_hours",
        "topology_version",
        "stats",
        "accepted",
        "refused",
        "groups",
        "withheld",
        "skipped",
        "notes",
    } <= set(result)
    placement = result["accepted"][0]
    assert set(placement) >= {
        "device_id",
        "entity_id",
        "name",
        "ct_id",
        "ct_label",
        "panel_name",
        "on_w",
        "off_w",
        "symmetry",
        "agreement",
        "corroborations",
        "specificity_z",
        "dimmable",
        "evidence",
        "applied",
    }
    assert placement["off_w"] is None
    assert placement["corroborations"] is None
    assert placement["specificity_z"] is None
    assert placement["confidence"] == pytest.approx(0.834, abs=0.01)
    components = placement["confidence_components"]
    assert components["model_fit"] is None, "the ranking never assesses model fit"
    assert components["event_association"] == pytest.approx(1.0)

    ranked = {entry["entity_id"]: entry for entry in result["ranked"]}
    assert ranked["light.first"]["placed"] is True
    assert ranked["light.first"]["confidence"] == pytest.approx(
        placement["confidence"]
    )


def test_a_weak_candidate_is_ranked_in_the_payload_but_not_placed(
    tmp_path: object,
) -> None:
    """An unresolved entity still carries its rank, so the panel can explain.

    "Best match 0.48 on ct1, below the auto-place floor of 0.75" is actionable;
    "nothing" is not, and before the ranked consumer this fixture produced no
    ``accepted`` row *and* no rank at all.  One answered cycle out of three
    ranks (the row answered) but does not clear the floor.
    """
    import asyncio
    from pathlib import Path

    from tests.unit.test_discover_placements import _core

    core, db, _ = _core(
        Path(str(tmp_path)),
        payload=_one_cycle_source(watts_per_cycle=(19.57, 0.0, 0.0)),
        states=_states("light.first"),
    )

    result = asyncio.run(core.discover_placements(lookback_hours=24, apply=False))

    assert result["accepted"] == []
    assert db.repos.entities.devices() == []
    entry = result["ranked"][0]
    assert entry["entity_id"] == "light.first"
    assert entry["placed"] is False
    assert entry["confidence"] < AUTO_PLACE_FLOOR
    # The reason is the floor, stated as a number, not a bare code.
    assert "below the auto-place floor" in result["unresolved"]["light.first"]
    assert f"{entry['confidence']:.2f}" in result["unresolved"]["light.first"]
    assert result["refused"]["light.first"] == result["unresolved"]["light.first"]
