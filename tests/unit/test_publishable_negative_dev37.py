"""Item 181 (dev.37): a negative consumer transition is published honestly.

Event inference solves signed deltas: an OFF transition is a legitimate
``ΔP < 0`` and the signed result must stay in the event record, learning
observations and history.  The matrix and snapshot publish *power*, though,
and a negative power is impossible for an ordinary consuming load (HB §8.1
sign rules, HB §18).  ``RuntimeMixin._publishable`` previously replaced the
point with ``None`` but left ``identifiability=identifiable``, a 100%
identifiability confidence score and no ``unavailable_reason`` — so the panel
showed a self-contradictory UNKNOWN/Identifiable estimate.

These failing-first tests pin the publication fix:

* a negative consumer point becomes UNKNOWN with ``point_w=None``, method
  ``none``, non-negativity bounds, ``identifiability=insufficient_evidence``,
  a stable documented reason and an emptied confidence vector;
* the original signed result (and the persisted record + learning
  observations) is untouched and keeps the signed delta;
* a generator model (negative mean power), positive/zero points, steady
  results and already-unknown estimates are unchanged;
* the clean single-device OFF runtime path (previous +9.915 W ON step, noisy
  -9.777 W OFF step, σ = 1 W) never publishes a negative point and leaves
  other estimates, groups, residuals and reconciliation alone;
* an ambiguous multi-subject OFF path stays UNKNOWN with a clear
  ``multi_light_scene`` reason (dev.39 item 212) and no negative point.

The contract validator is deliberately not tightened: existing pinned tests
and helpers construct UNKNOWN estimates with the contract default
``identifiability=identifiable``.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest
from wattmosaic_engine.contracts import (
    Bounds,
    ConfidenceVectorV3,
    DeltaPrior,
    DeviceEstimate,
    DeviceGroupEstimate,
    EstimateStatus,
    EventGroupStatus,
    EvidenceRef,
    HAEvent,
    IdentifiabilityStatus,
    InferenceMethod,
    JointInferenceResult,
    UnknownEstimate,
    VersionTriple,
)
from wattmosaic_engine.core import runtime as runtime_module

from tests.support.fakes import FakeModelSet
from tests.unit.test_learning_observations_dev36 import (
    _candidate_core,
    _event,
    _publish,
)
from tests.unit.test_placement_learning_live_path import (
    _drain,
    _learning_core,
    _shutdown,
)
from tests.unit.test_v1b_runtime_regressions import T0, _link, _step

EXPECTED_REASON = "negative_transition_published_as_unknown"
VT = VersionTriple(
    topology_version_id="topo-1",
    mapping_version_id="map-1",
    model_set_id="mset-1",
)
RICH_CONFIDENCE = ConfidenceVectorV3(
    measurement_quality=0.98,
    event_association=0.8,
    topology_consistency=0.3,
    identifiability=1.0,
    freshness=0.93,
)


def _kind(value: Any) -> str:
    return str(getattr(value, "value", value))


def _estimate(
    subject_id: str,
    point_w: float | None,
    *,
    status: EstimateStatus = EstimateStatus.ESTIMATED,
    identifiability: IdentifiabilityStatus = IdentifiabilityStatus.IDENTIFIABLE,
    method: InferenceMethod = InferenceMethod.JOINT_DELTA,
    bounds: Bounds | None = None,
    confidence: ConfidenceVectorV3 | None = None,
    unavailable_reason: str | None = None,
    reader: str | None = "ct_a",
) -> DeviceEstimate:
    if bounds is None:
        bounds = (
            Bounds(lower_w=0.0, upper_w=None, basis="non_negativity")
            if point_w is None
            else Bounds(lower_w=min(0.0, point_w) - 1.0, upper_w=max(0.0, point_w) + 1.0, basis="posterior")
        )
    return DeviceEstimate(
        subject_kind="device",
        subject_id=subject_id,
        point_w=point_w,
        bounds=bounds,
        status=status,
        identifiability=identifiability,
        method=method,
        confidence=confidence or ConfidenceVectorV3(),
        source_reader_ids=[reader] if reader else [],
        evidence_refs=[EvidenceRef(kind="event_group", id="grp-off")],
        versions=VT,
        updated_at=T0,
        model_version_id=None,
        unavailable_reason=unavailable_reason,
    )


def _group(group_id: str = "grp-1", point_w: float = 12.0) -> DeviceGroupEstimate:
    return DeviceGroupEstimate(
        group_id=group_id,
        member_ids=["lamp", "fan"],
        point_w=point_w,
        bounds=Bounds(lower_w=10.0, upper_w=15.0, basis="group_sum"),
        identifiability=IdentifiabilityStatus.GROUP_IDENTIFIABLE,
        source_reader_ids=["ct_a", "ct_b"],
        evidence_refs=[EvidenceRef(kind="event_group", id="grp-off")],
        versions=VT,
        updated_at=T0,
    )


def _result(
    estimates: list[DeviceEstimate],
    *,
    event_group_id: str | None = "grp-off",
    groups: list[DeviceGroupEstimate] | None = None,
    unknowns: list[UnknownEstimate] | None = None,
) -> JointInferenceResult:
    return JointInferenceResult(
        event_group_id=event_group_id,
        event_group_revision=1 if event_group_id is not None else None,
        status=EventGroupStatus.CONFIRMED,
        device_estimates=estimates,
        group_estimates=list(groups or []),
        unknown_estimates=list(unknowns or []),
        candidates=[],
        matches={},
        residual_w_by_reader={"ct_a": None},
        versions=VT,
        computed_at=T0,
    )


def _stub(*, model_set: Any = None) -> Any:
    stub = runtime_module.RuntimeMixin.__new__(runtime_module.RuntimeMixin)
    stub.model_registry_v3 = model_set
    return stub


def _assert_converted_unknown(estimate: DeviceEstimate) -> None:
    assert estimate.point_w is None
    assert _kind(estimate.status) == "unknown"
    assert _kind(estimate.method) == "none"
    assert _kind(estimate.identifiability) == "insufficient_evidence"
    assert estimate.identifiability != IdentifiabilityStatus.IDENTIFIABLE
    assert estimate.level is None
    assert estimate.unavailable_reason == EXPECTED_REASON
    assert estimate.unavailable_reason
    assert estimate.bounds.lower_w == 0.0
    assert estimate.bounds.upper_w is None
    assert _kind(estimate.bounds.basis) == "non_negativity"
    assert all(
        getattr(estimate.confidence, field) is None
        for field in ConfidenceVectorV3.model_fields
    )


def _assert_signed_off(estimate: Any, expected: float = -9.777) -> None:
    assert float(estimate.point_w) == pytest.approx(expected, abs=1e-6)
    assert _kind(estimate.status) == "estimated"
    assert _kind(estimate.identifiability) == "identifiable"
    assert _kind(estimate.method) == "joint_delta"
    assert estimate.unavailable_reason is None
    assert float(estimate.bounds.lower_w) == pytest.approx(expected, abs=1e-6)
    assert float(estimate.bounds.upper_w) == pytest.approx(expected, abs=1e-6)
    assert _kind(estimate.bounds.basis) == "posterior"


def _toggle(
    core: Any,
    now: list[Any],
    *,
    at: Any,
    entity: str = "light.lamp",
    from_state: str,
    to_state: str,
    delta_w: float,
) -> list[tuple[JointInferenceResult, dict[str, Any]]]:
    """Drive one HA toggle plus a σ=1 W reader step to a CONFIRMED publish."""
    now[0] = at
    event = HAEvent.make(
        entity_id=entity,
        observed_at=at,
        received_at=at,
        from_state=from_state,
        to_state=to_state,
        attributes_delta={},
        linked=True,
    )
    core.grouping_engine.on_ha_event(event, now=at)
    core.grouping_engine.on_reader_step(
        _step("ct_a", at - timedelta(seconds=10), delta_w), now=at
    )
    # P5 delivers the provisional view immediately; publish it too so the
    # negative transition exercises the publication layer twice.
    _drain(core)
    now[0] = at + timedelta(minutes=5)
    core.tick_groups(now[0])
    published = _drain(core)
    assert published, "the toggled light produced no confirmed publish"
    assert published[-1][0].status == EventGroupStatus.CONFIRMED
    return published


def _assert_no_negative_published_point(snapshot: Any, cells: list[Any]) -> None:
    for estimate in snapshot.device_estimates:
        assert estimate.point_w is None or float(estimate.point_w) >= 0.0
    for group in snapshot.group_estimates:
        assert group.point_w is None or float(group.point_w) >= 0.0
    for cell in cells:
        assert cell.power.estimated_power_w is None or float(cell.power.estimated_power_w) >= 0.0


# --------------------------------------------------------------------------- #
# Direct publication seam
# --------------------------------------------------------------------------- #


def test_publishable_negative_consumer_point_is_unknown_with_reason_and_no_confidence() -> None:
    assert getattr(runtime_module, "NEGATIVE_TRANSITION_REASON", None) == EXPECTED_REASON
    original_bounds = Bounds(lower_w=-10.0, upper_w=-5.0, basis="posterior")
    original = _estimate(
        "lamp",
        -9.777,
        bounds=original_bounds,
        confidence=RICH_CONFIDENCE,
    )
    group = _group()
    unknown = UnknownEstimate(scope_reader_id="ct_b", delta_w=None, point_w=None)
    result = _result([original], groups=[group], unknowns=[unknown])
    result_id = result.result_id

    published = _stub()._publishable(result)

    assert published is not result
    assert published.result_id == result_id
    assert published.status == result.status
    assert published.event_group_id == result.event_group_id
    assert published.group_estimates == [group]
    assert published.unknown_estimates == [unknown]
    (converted,) = published.device_estimates
    _assert_converted_unknown(converted)
    # Provenance stays attributable to the same reader/evidence.
    assert converted.source_reader_ids == ["ct_a"]
    assert converted.evidence_refs == original.evidence_refs

    # The signed result, record and learner input are never rewritten.
    assert result.device_estimates == [original]
    signed = result.device_estimates[0]
    assert signed.point_w == pytest.approx(-9.777)
    assert _kind(signed.status) == "estimated"
    assert _kind(signed.identifiability) == "identifiable"
    assert _kind(signed.method) == "joint_delta"
    assert signed.bounds == original_bounds
    assert signed.confidence == RICH_CONFIDENCE


def test_publishable_negative_generator_point_keeps_signed_power() -> None:
    stub = _stub(
        model_set=FakeModelSet.fixed(
            {
                "solar": DeltaPrior(
                    mean_w=-25.0,
                    sigma_w=1.0,
                    sign="neg",
                    model_version_id="mdl-solar",
                )
            }
        )
    )
    solar = _estimate(
        "solar",
        -25.0,
        bounds=Bounds(lower_w=-30.0, upper_w=-20.0, basis="posterior"),
        confidence=RICH_CONFIDENCE,
    )
    result = _result([solar])

    assert stub._may_generate("solar", T0) is True
    published = stub._publishable(result)

    assert published is result
    (kept,) = published.device_estimates
    assert kept.point_w == pytest.approx(-25.0)
    assert _kind(kept.status) == "estimated"
    assert _kind(kept.identifiability) == "identifiable"
    assert _kind(kept.method) == "joint_delta"
    assert kept.unavailable_reason is None
    assert kept.confidence == RICH_CONFIDENCE
    assert result.device_estimates == [solar]


def test_publishable_positive_and_zero_points_are_unchanged() -> None:
    positive = _estimate(
        "lamp",
        9.915,
        bounds=Bounds(lower_w=0.0, upper_w=20.0, basis="posterior"),
        confidence=RICH_CONFIDENCE,
    )
    zero = _estimate(
        "idle_plug",
        0.0,
        bounds=Bounds(lower_w=0.0, upper_w=1.0, basis="posterior"),
        confidence=RICH_CONFIDENCE,
    )
    result = _result([positive, zero])

    published = _stub()._publishable(result)

    assert published is result
    assert published.device_estimates == [positive, zero]
    for estimate in published.device_estimates:
        assert _kind(estimate.status) == "estimated"
        assert _kind(estimate.identifiability) == "identifiable"
        assert estimate.unavailable_reason is None
        assert estimate.confidence == RICH_CONFIDENCE


def test_publishable_steady_result_is_unchanged_even_when_negative() -> None:
    steady = _estimate(
        "solar_or_mis-solved",
        -9.777,
        bounds=Bounds(lower_w=-10.0, upper_w=-5.0, basis="posterior"),
        confidence=RICH_CONFIDENCE,
    )
    result = _result([steady], event_group_id=None)
    assert result.event_group_id is None

    published = _stub()._publishable(result)

    assert published is result
    assert published.device_estimates == [steady]
    assert published.device_estimates[0].point_w == pytest.approx(-9.777)
    assert _kind(published.device_estimates[0].status) == "estimated"
    assert _kind(published.device_estimates[0].identifiability) == "identifiable"


def test_publishable_already_unknown_estimate_keeps_its_own_reason() -> None:
    existing = _estimate(
        "shared_lamp",
        None,
        status=EstimateStatus.UNKNOWN,
        identifiability=IdentifiabilityStatus.INSUFFICIENT_EVIDENCE,
        method=InferenceMethod.NONE,
        confidence=ConfidenceVectorV3(identifiability=1.0),
        unavailable_reason="shared_ct_mapping_unconfirmed",
    )
    result = _result([existing])

    published = _stub()._publishable(result)

    assert published is result
    assert published.device_estimates == [existing]
    assert published.device_estimates[0].unavailable_reason == "shared_ct_mapping_unconfirmed"
    assert published.device_estimates[0].confidence.identifiability == 1.0


# --------------------------------------------------------------------------- #
# Clean single-device runtime path (previous +9.915 W, noisy OFF -9.777 W)
# --------------------------------------------------------------------------- #


def test_clean_single_device_off_publishes_unknown_reason_and_keeps_signed_records() -> None:
    core, now, _worker = _learning_core({"lamp": "ct_a"})
    try:
        _link(core, "light.lamp", "lamp")
        on_at = T0
        on_published = _toggle(
            core,
            now,
            at=on_at,
            from_state="off",
            to_state="on",
            delta_w=9.915,
        )
        on_raw = on_published[-1][0]
        on_estimate = next(e for e in on_raw.device_estimates if e.subject_id == "lamp")
        assert float(on_estimate.point_w) == pytest.approx(9.915, abs=1e-6)
        assert _kind(on_estimate.status) == "estimated"
        assert _kind(on_estimate.identifiability) == "identifiable"
        assert _kind(on_estimate.method) == "joint_delta"
        assert on_estimate.unavailable_reason is None
        assert on_estimate.confidence.identifiability == pytest.approx(1.0)

        snap_on = core.snapshot_v3()
        on_snapshot = next(e for e in snap_on.device_estimates if e.subject_id == "lamp")
        assert float(on_snapshot.point_w) == pytest.approx(9.915, abs=1e-6)
        assert _kind(on_snapshot.status) == "estimated"
        assert _kind(on_snapshot.identifiability) == "identifiable"
        assert _kind(on_snapshot.method) == "joint_delta"
        assert on_snapshot.unavailable_reason is None
        assert snap_on.reconciliation.identified_w == pytest.approx(9.915, abs=1e-6)

        off_at = T0 + timedelta(minutes=10)
        off_published = _toggle(
            core,
            now,
            at=off_at,
            from_state="on",
            to_state="off",
            delta_w=-9.777,
        )
        off_raw = off_published[-1][0]
        group_id = off_raw.event_group_id
        assert group_id and group_id != on_raw.event_group_id
        raw_off_estimate = next(e for e in off_raw.device_estimates if e.subject_id == "lamp")
        _assert_signed_off(raw_off_estimate)

        # The ON snapshot captured before the OFF publish keeps its own value.
        assert snap_on.device_estimates[0].point_w == pytest.approx(9.915, abs=1e-6)

        snap_off = core.snapshot_v3()
        lamp = next(e for e in snap_off.device_estimates if e.subject_id == "lamp")
        _assert_converted_unknown(lamp)
        assert lamp.source_reader_ids == ["ct_a"]
        assert lamp.level is None

        # The persisted record chain and the in-memory raw result keep -9.777.
        _assert_signed_off(off_raw.device_estimates[0])
        records = core.db.repos.evidence.records_for_group(group_id)
        assert [rec.interpretation_revision for rec in records] == [1, 2]
        for record in records:
            stored = next(
                e for e in record.result.device_estimates if e.subject_id == "lamp"
            )
            _assert_signed_off(stored)

        # Learning observes the signed OFF delta and never sees the UNKNOWN
        # published view.
        rows = core.db.repos.learning.observations("lamp")
        assert len(rows) == 2
        by_transition = {row["transition"]: row for row in rows}
        assert set(by_transition) == {"on", "off"}
        on_row = by_transition["on"]
        off_row = by_transition["off"]
        assert on_row["delta_w"] == pytest.approx(9.915, abs=1e-6)
        assert on_row["level_w"] is None
        assert on_row["status"] == "confirmed"
        assert on_row["rejection_reason"] is None
        assert on_row["identifiability"] == "identifiable"
        assert on_row["basis"] == "DELTA"
        assert off_row["delta_w"] == pytest.approx(-9.777, abs=1e-6)
        assert off_row["level_w"] is None
        assert off_row["status"] == "confirmed"
        assert off_row["rejection_reason"] is None
        assert off_row["identifiability"] == "identifiable"
        assert off_row["basis"] == "DELTA"

        # Matrix cell mirrors the honest published estimate (no 100% score).
        payload = core.matrix_payload()
        cell = next(
            c for c in payload.cells if c.row_id == "lamp" and c.reader_id == "ct_a"
        )
        assert _kind(cell.power.measurement_status) == "unknown"
        assert cell.power.estimated_power_w is None
        assert _kind(cell.identifiability) == "insufficient_evidence"
        # Dev.44 E3: a point-less UNKNOWN device cell in the current-view
        # matrix shows no point-only bounds (not even honest non-negativity
        # bounds); the stored evidence record keeps its signed posterior
        # bounds (asserted above via _assert_signed_off), and the historical
        # at= view keeps the raw stored cell.
        assert cell.power.bounds is None
        # The store decorates event_association from matched event count; no
        # estimate-derived confidence component survives (identifiability was
        # 1.0 before the fix).
        assert cell.confidence.identifiability is None
        assert all(
            getattr(cell.confidence, field) is None
            for field in ConfidenceVectorV3.model_fields
            if field != "event_association"
        )
        stored_records = core.db.repos.evidence.records_for_group(group_id)
        stored_off = next(
            e
            for e in stored_records[-1].result.device_estimates
            if e.subject_id == "lamp"
        )
        assert stored_off.bounds.lower_w == pytest.approx(-9.777, abs=1e-6)
        assert stored_off.bounds.upper_w == pytest.approx(-9.777, abs=1e-6)
        assert _kind(stored_off.bounds.basis) == "posterior"

        # Residual arithmetic, groups and other estimates are never corrupted.
        assert snap_off.group_estimates == []
        assert snap_off.reconciliation.main_w is None
        assert snap_off.reconciliation.identified_w == pytest.approx(0.0, abs=1e-9)
        assert snap_off.reconciliation.group_w == pytest.approx(0.0, abs=1e-9)
        assert snap_off.reconciliation.residual_w is None
        assert snap_off.residual_estimates
        for point in snap_off.residual_estimates:
            assert point.residual_w is None
            assert _kind(point.basis) == "unknown"
        for estimate in snap_off.device_estimates:
            assert estimate.point_w is None or float(estimate.point_w) >= 0.0
        _assert_no_negative_published_point(snap_off, list(payload.cells))
    finally:
        _shutdown(core)


# --------------------------------------------------------------------------- #
# Candidate-mapped clean OFF path
# --------------------------------------------------------------------------- #


def test_candidate_mapped_clean_off_publishes_unknown_reason_and_signed_observation() -> None:
    core, now, _worker = _candidate_core()
    try:
        _link(core, "light.lamp", "lamp")
        published = _publish(
            core,
            now,
            [_event("light.lamp", from_state="on", to_state="off", linked=True)],
            delta_w=-9.777,
        )
        raw = published[-1][0]
        assert raw.status == EventGroupStatus.CONFIRMED
        raw_estimate = next(e for e in raw.device_estimates if e.subject_id == "lamp")
        _assert_signed_off(raw_estimate)

        snap = core.snapshot_v3()
        lamp = next(e for e in snap.device_estimates if e.subject_id == "lamp")
        _assert_converted_unknown(lamp)
        assert lamp.source_reader_ids == ["ct_a"]

        records = core.db.repos.evidence.records_for_group(raw.event_group_id)
        assert len(records) == 2
        for record in records:
            stored = next(
                e for e in record.result.device_estimates if e.subject_id == "lamp"
            )
            _assert_signed_off(stored)

        rows = core.db.repos.learning.observations("lamp")
        assert len(rows) == 1
        row = rows[0]
        assert row["transition"] == "off"
        assert row["delta_w"] == pytest.approx(-9.777, abs=1e-6)
        assert row["level_w"] is None
        assert row["status"] == "confirmed"
        assert row["rejection_reason"] is None
        assert row["identifiability"] == "identifiable"
        assert row["basis"] == "DELTA"

        payload = core.matrix_payload()
        cell = next(
            c for c in payload.cells if c.row_id == "lamp" and c.reader_id == "ct_a"
        )
        assert _kind(cell.power.measurement_status) == "unknown"
        assert cell.power.estimated_power_w is None
        assert _kind(cell.identifiability) == "insufficient_evidence"
        # Dev.44 E3: the current-view cell has no point-only bounds on a
        # point-less UNKNOWN device cell; the stored evidence record keeps its
        # signed posterior bounds (asserted above via _assert_signed_off).
        assert cell.power.bounds is None
        # The store decorates event_association from matched event count; no
        # estimate-derived confidence component survives (identifiability was
        # 1.0 before the fix).
        assert cell.confidence.identifiability is None
        assert all(
            getattr(cell.confidence, field) is None
            for field in ConfidenceVectorV3.model_fields
            if field != "event_association"
        )
        stored_off = next(
            e
            for e in records[-1].result.device_estimates
            if e.subject_id == "lamp"
        )
        assert stored_off.bounds.lower_w == pytest.approx(-9.777, abs=1e-6)
        assert stored_off.bounds.upper_w == pytest.approx(-9.777, abs=1e-6)
        assert _kind(stored_off.bounds.basis) == "posterior"
        assert snap.group_estimates == []
        assert snap.reconciliation.residual_w is None
        for point in snap.residual_estimates:
            assert point.residual_w is None
        _assert_no_negative_published_point(snap, list(payload.cells))
    finally:
        _shutdown(core)


# --------------------------------------------------------------------------- #
# Ambiguous multi-subject path stays honestly UNKNOWN
# --------------------------------------------------------------------------- #


def test_ambiguous_multi_subject_off_stays_unknown_without_negative_point() -> None:
    core, now, _worker = _learning_core({"lamp_a": "ct_a", "lamp_b": "ct_a"})
    try:
        _link(core, "light.lamp_a", "lamp_a")
        _link(core, "light.lamp_b", "lamp_b")
        for at, from_state, to_state, delta_w in (
            (T0, "off", "on", 20.0),
            (T0 + timedelta(minutes=10), "on", "off", -20.0),
        ):
            now[0] = at
            for entity in ("light.lamp_a", "light.lamp_b"):
                core.grouping_engine.on_ha_event(
                    HAEvent.make(
                        entity_id=entity,
                        observed_at=at,
                        received_at=at,
                        from_state=from_state,
                        to_state=to_state,
                        attributes_delta={},
                        linked=True,
                    ),
                    now=at,
                )
            core.grouping_engine.on_reader_step(
                _step("ct_a", at - timedelta(seconds=10), delta_w), now=at
            )
            _drain(core)
            now[0] = at + timedelta(minutes=5)
            core.tick_groups(now[0])
            published = _drain(core)
            assert published and published[-1][0].status == EventGroupStatus.CONFIRMED
            raw = published[-1][0]
            for estimate in raw.device_estimates:
                assert estimate.point_w is None
                assert _kind(estimate.status) == "unknown"
                assert _kind(estimate.identifiability) == "insufficient_evidence"
                assert _kind(estimate.method) == "none"
                # dev.39 item 212: two lights toggled together on one shared CT
                # is a multi-light scene and carries a clear reason, never a
                # silent UNKNOWN.
                assert estimate.unavailable_reason == "multi_light_scene"
                assert estimate.bounds.lower_w == 0.0
                assert estimate.bounds.upper_w is None
                assert _kind(estimate.bounds.basis) == "non_negativity"
            assert raw.group_estimates == []

        snap = core.snapshot_v3()
        by_subject = {e.subject_id: e for e in snap.device_estimates}
        assert set(by_subject) == {"lamp_a", "lamp_b"}
        for estimate in by_subject.values():
            assert estimate.point_w is None
            assert _kind(estimate.status) == "unknown"
            assert _kind(estimate.identifiability) == "insufficient_evidence"
            assert _kind(estimate.method) == "none"
            assert estimate.unavailable_reason == "multi_light_scene"
            assert estimate.bounds.lower_w == 0.0
            assert estimate.bounds.upper_w is None
            assert _kind(estimate.bounds.basis) == "non_negativity"
        assert snap.group_estimates == []
        assert snap.reconciliation.main_w is None
        assert snap.reconciliation.identified_w == pytest.approx(0.0, abs=1e-9)
        assert snap.reconciliation.group_w == pytest.approx(0.0, abs=1e-9)
        assert snap.reconciliation.residual_w is None
        payload = core.matrix_payload()
        for point in snap.residual_estimates:
            assert point.residual_w is None
        _assert_no_negative_published_point(snap, list(payload.cells))
    finally:
        _shutdown(core)


# --------------------------------------------------------------------------- #
# Panel wording for the new reason
# --------------------------------------------------------------------------- #


def test_panel_renders_plain_wording_for_negative_transition_reason() -> None:
    from tests.unit.panel_harness import EVENT_DOM_SHIM, node_path, run_esm

    if not node_path():
        pytest.skip("node is not installed; the panel does not need it at runtime")
    program = (
        "import { deviceEvidenceCard } from './view-devices.js';\n"
        "const card = deviceEvidenceCard({ v3: true, status: 'unknown', "
        f"unavailable_reason: '{EXPECTED_REASON}', method: 'none' }}, "
        "{ identifiability: 'insufficient_evidence', bounds: { lower_w: 0.0, "
        "upper_w: null, basis: 'non_negativity' } });\n"
        "console.log(JSON.stringify({ text: card.textContent }));\n"
    )
    out = run_esm(program, shim=EVENT_DOM_SHIM)
    text = out["text"]
    assert EXPECTED_REASON not in text
    assert "Switched off" in text, text
    assert "change" in text.lower() and "current power" in text.lower(), text
    assert "Bounds come from non-negativity" in text, text


def test_panel_card_hero_and_help_explain_switched_off_without_waiting_for_learning() -> None:
    from tests.unit.panel_harness import EVENT_DOM_SHIM, lit, node_path, run_esm

    if not node_path():
        pytest.skip("node is not installed; the panel does not need it at runtime")
    estimate = {
        "subject_kind": "device",
        "subject_id": "lamp",
        "display_name": "Hallway light",
        "point_w": None,
        "bounds": {"lower_w": 0.0, "upper_w": None, "basis": "non_negativity"},
        "status": "unknown",
        "identifiability": "insufficient_evidence",
        "group_id": None,
        "method": "none",
        "confidence": {
            "measurement_quality": None,
            "event_association": None,
            "model_fit": None,
            "topology_consistency": None,
            "identifiability": None,
            "sample_coverage": None,
            "freshness": None,
        },
        "source_reader_ids": ["ct_a"],
        "versions": {"topology_version_id": "topo-1", "mapping_version_id": "map-1", "model_set_id": "mset-1"},
        "model_version_id": None,
        "updated_at": "2026-12-28T00:00:00Z",
        "provisional": False,
        "unavailable_reason": EXPECTED_REASON,
    }
    program = (
        "import { deviceCard, deviceHero, v3DeviceModel } from './view-devices.js';\n"
        "import { absentNextStep, absentReason } from './reasons.js';\n"
        "import { renderHelp } from './view-help.js';\n"
        f"const estimate = {lit(estimate)};\n"
        "const card = deviceCard(estimate);\n"
        "const hero = deviceHero({ device_id: 'lamp', name: 'Hallway light', estimate }, { power_w: null, source: 'inferred', identifiability: 'insufficient_evidence', status: 'unknown', unavailable_reason: estimate.unavailable_reason, power_w_is_placeholder: true, confidence_tier: null });\n"
        "const model = v3DeviceModel({ device_id: 'lamp', estimate }, [], [], null, []);\n"
        "const reason = absentReason('card', { unavailable_reason: estimate.unavailable_reason, identifiability: 'insufficient_evidence' });\n"
        "const step = absentNextStep({ identifiability: 'insufficient_evidence', unavailable_reason: estimate.unavailable_reason });\n"
        "const help = document.createElement('div');\n"
        "await renderHelp(help, new AbortController().signal);\n"
        "console.log(JSON.stringify({ card: card.textContent, hero: hero.textContent, model: model.unavailable_reason, reason, step, help: help.textContent }));\n"
    )
    out = run_esm(program, shim=EVENT_DOM_SHIM)
    for surface in ("card", "hero"):
        text = out[surface]
        assert EXPECTED_REASON not in text, text
        assert "switched off" in text.lower(), text
        assert "wait for learning" not in text.lower(), text
    assert out["model"] == EXPECTED_REASON
    assert EXPECTED_REASON not in out["reason"]
    assert "switched off" in out["reason"].lower()
    assert "no action needed" in out["step"]["text"].lower()
    assert "wait for learning" not in out["step"]["text"].lower()
    assert out["step"]["href"] == "#/help"
    assert "just switched off" in out["help"], out["help"][:2000]
    assert "not shown as 0 W" in out["help"]
