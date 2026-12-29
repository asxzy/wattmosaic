"""Item 204 (dev.38): stored negative device estimates read back as unknown.

Before dev.37 the runtime persisted signed event-inference results, including
negative consumer device points (for example ``-72.104 W``) marked
``estimated``/``identifiable``.  Those stored rows are immutable, so the read
surfaces that present a device's interpretation chain reinterpret a negative
``point_w`` as an honest unknown:

* ``GET /devices/{id}/records`` (``device_records_from_v3``) returns
  ``point_w = None``, ``estimate_status = unknown``, ``method = none``,
  non-negativity bounds, ``identifiability = insufficient_evidence``, an empty
  confidence vector and ``unavailable_reason = negative_estimate``, while the
  record lifecycle status, group and revision stay untouched; the
  ``estimate`` / ``device_estimates`` aliases and legacy aliases agree.
* ``GET /events/{id}`` (``v3_event``) presents the same record with its
  ``result.device_estimates`` reinterpreted.
* The stored ``result_json`` bytes are never rewritten; ``records_for_group``
  keeps the signed stored estimate for the runtime/learning path.
* Positive and zero points, and negative bounds around a positive point, are
  left exactly as stored.
* Signed reader residuals (``reader_residual_series`` and
  ``residual_w_by_reader``) are never clamped, zeroed or re-signed.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from wattmosaic_engine.config.settings import EngineConfig
from wattmosaic_engine.contracts import (
    Bounds,
    ConfidenceVectorV3,
    DeviceEstimate,
    EstimateStatus,
    EventGroup,
    EventGroupStatus,
    EventInferenceRecord,
    EvidenceRef,
    IdentifiabilityStatus,
    InferenceMethod,
    JointInferenceResult,
    MeasurementBasis,
    ReaderResidualPoint,
    VersionTriple,
)
from wattmosaic_engine.main import EngineCore
from wattmosaic_engine.storage.database import Database

H0 = datetime(2026, 1, 1, 12, 0, 0, tzinfo=UTC)
VT = VersionTriple(
    topology_version_id="topo-1", mapping_version_id="map-1", model_set_id="mset-1"
)
THEATER = "dev_auto_media_room_basement_theater_pot_lights"
TOILET = "dev_auto_basement_bathroom_basement_bathroom_toilet_pot_lights"
NEGATIVE_REASON = "negative_estimate"


def _core(tmp_path: Path) -> tuple[EngineCore, Database]:
    db = Database(tmp_path / "negrecords.db")
    config = EngineConfig(
        database_path=str(tmp_path / "negrecords.db"),
        ha_token="not-used",
    )
    return EngineCore(config, db, clock=lambda: H0), db


def _estimate(
    subject_id: str = THEATER,
    *,
    point_w: float | None = 42.0,
    bounds: Bounds | None = None,
    status: EstimateStatus | None = None,
    identifiability: IdentifiabilityStatus | None = None,
    method: InferenceMethod | None = None,
    confidence: ConfidenceVectorV3 | None = None,
    group_id: str | None = None,
    unavailable_reason: str | None = None,
    updated_at: datetime | None = None,
    subject_kind: str = "device",
) -> DeviceEstimate:
    if bounds is None:
        if point_w is not None and point_w >= 0.0:
            bounds = Bounds(lower_w=0.0, upper_w=100.0, basis="non_negativity")
        elif point_w is not None:
            bounds = Bounds._point(point_w, "posterior")
        else:
            bounds = Bounds(lower_w=None, upper_w=100.0, basis="non_negativity")
    if point_w is None and status is None:
        status = EstimateStatus.UNKNOWN
    if point_w is None and method is None:
        method = InferenceMethod.NONE
    if status is None:
        status = EstimateStatus.ESTIMATED
    if identifiability is None:
        identifiability = IdentifiabilityStatus.IDENTIFIABLE
    if method is None:
        method = InferenceMethod.JOINT_DELTA
    if confidence is None:
        confidence = ConfidenceVectorV3(measurement_quality=0.9)
    estimate = DeviceEstimate(
        subject_kind=subject_kind,  # type: ignore[arg-type]
        subject_id=subject_id,
        point_w=point_w,
        bounds=Bounds(lower_w=0.0, upper_w=100.0, basis="non_negativity"),
        status=status,
        identifiability=identifiability,
        group_id=group_id,
        method=method,
        confidence=confidence,
        source_reader_ids=["ct_a"],
        evidence_refs=[EvidenceRef(kind="event_evidence", id="evd-1")],
        versions=VT,
        updated_at=updated_at or H0,
        unavailable_reason=unavailable_reason,
    )
    # A zero-width persisted point interval must be built through the private
    # trusted path; pydantic re-validation of a constructed model rejects it,
    # so install it after construction (as the stored snapshot reader does).
    if bounds is not None:
        estimate = estimate.model_copy(update={"bounds": bounds})
    return estimate


def _negative_estimate(
    subject_id: str = THEATER,
    point_w: float = -72.104,
    *,
    group_id: str | None = None,
) -> DeviceEstimate:
    return _estimate(
        subject_id,
        point_w=point_w,
        bounds=Bounds._point(point_w, "posterior"),
        status=EstimateStatus.ESTIMATED,
        identifiability=IdentifiabilityStatus.IDENTIFIABLE,
        method=InferenceMethod.JOINT_DELTA,
        confidence=ConfidenceVectorV3(
            measurement_quality=0.98,
            topology_consistency=0.3,
            identifiability=1.0,
            freshness=0.93,
        ),
        group_id=group_id,
    )


def _record(
    revision: int,
    *,
    group_id: str = "grp-neg",
    previous: str | None = None,
    estimates: list[DeviceEstimate] | None = None,
    status: EventGroupStatus = EventGroupStatus.PROVISIONAL,
    reason: str = "initial",
    created_at: datetime | None = None,
    residual_w_by_reader: dict[str, float | None] | None = None,
) -> EventInferenceRecord:
    at = created_at or (H0 + timedelta(minutes=revision))
    result = JointInferenceResult(
        event_group_id=group_id,
        event_group_revision=revision,
        status=status,
        device_estimates=estimates if estimates is not None else [_estimate()],
        group_estimates=[],
        unknown_estimates=[],
        candidates=[],
        matches={},
        residual_w_by_reader=(
            residual_w_by_reader if residual_w_by_reader is not None else {"ct_a": 0.0}
        ),
        versions=VT,
        computed_at=at,
    )
    return EventInferenceRecord(
        record_id=f"rec-{group_id}-{revision}",
        event_group_id=group_id,
        interpretation_revision=revision,
        previous_record_id=previous,
        result=result,
        reason=reason,
        created_at=at,
    )


def _group(group_id: str = "grp-neg", revision: int = 1) -> EventGroup:
    return EventGroup(
        group_id=group_id,
        revision=revision,
        status=EventGroupStatus.PROVISIONAL,
        opened_at=H0,
        closed_at=H0 + timedelta(seconds=30),
        sub_events=[],
        reader_deltas=[],
        grouping_reasons=[],
        versions=VT,
    )


def _raw_records(db: Database) -> list[dict[str, Any]]:
    with db._lock:  # noqa: SLF001 - test reads the stored bytes verbatim
        rows = db._conn.execute(  # noqa: SLF001
            "SELECT * FROM event_inference_records ORDER BY created_at, record_id"
        ).fetchall()
    return [dict(row) for row in rows]


def _numbers(value: Any) -> list[float]:
    out: list[float] = []
    if isinstance(value, bool):
        return out
    if isinstance(value, (int, float)):
        out.append(float(value))
    elif isinstance(value, dict):
        for item in value.values():
            out.extend(_numbers(item))
    elif isinstance(value, list):
        for item in value:
            out.extend(_numbers(item))
    return out


def test_stored_negative_point_reinterpreted_unknown_via_device_records(
    tmp_path: Path,
) -> None:
    core, db = _core(tmp_path)
    try:
        repo = db.repos.evidence
        record = _record(
            1,
            group_id="grp-neg",
            estimates=[_negative_estimate(THEATER, -72.104)],
            status=EventGroupStatus.PROVISIONAL,
        )
        repo.put_record(record)
        before = _raw_records(db)
        assert "-72.104" in before[0]["result_json"]

        rows = core.inference_records(THEATER)
        assert len(rows) == 1
        row = rows[0]

        # Record lifecycle fields stay the record's, distinct from the estimate.
        assert row["record_id"] == record.record_id
        assert row["event_group_id"] == "grp-neg"
        assert row["interpretation_revision"] == 1
        assert row["previous_record_id"] is None
        assert row["reason"] == "initial"
        assert row["status"] == "provisional"
        assert row["record_status"] == "provisional"
        assert row["result_status"] == "provisional"
        assert row["event_group_revision"] == 1
        assert row["result_id"] == record.result.result_id

        # The stored negative consumer point is an honest unknown.
        assert row["point_w"] is None
        assert row["power_w"] is None
        assert row["estimate_status"] == "unknown"
        assert row["identifiability"] == "insufficient_evidence"
        assert row["method"] == "none"
        assert row["bounds"] == {
            "lower_w": 0.0,
            "upper_w": None,
            "basis": "non_negativity",
        }
        assert row["confidence"] == {}
        assert row["confidence_json"] == "{}"
        assert row["unavailable_reason"] == NEGATIVE_REASON

        # Estimate aliases agree with the flattened fields and keep provenance.
        estimate = row["estimate"]
        assert row["device_estimates"] == [estimate]
        assert estimate["subject_id"] == THEATER
        assert estimate["point_w"] is None
        assert estimate["status"] == "unknown"
        assert estimate["identifiability"] == "insufficient_evidence"
        assert estimate["method"] == "none"
        assert estimate["bounds"] == row["bounds"]
        assert estimate["confidence"] == {}
        assert estimate["level"] is None
        assert estimate["allocation_rule"] is None
        assert estimate["unavailable_reason"] == NEGATIVE_REASON
        assert estimate["group_id"] is None
        assert estimate["source_reader_ids"] == ["ct_a"]
        assert estimate["evidence_refs"] == [{"kind": "event_evidence", "id": "evd-1"}]
        assert estimate["versions"] == VT.model_dump(mode="json")
        for value in (estimate["updated_at"], row["updated_at"]):
            assert datetime.fromisoformat(value.replace("Z", "+00:00")) == H0

        # No negative watt leaks anywhere on the read entry.
        assert "-72.104" not in json.dumps(row)
        assert all(number >= 0.0 for number in _numbers(
            {key: value for key, value in row.items()
             if key not in ("bounds", "estimate", "device_estimates")}
        ))
        assert all(number >= 0.0 for number in _numbers(row["bounds"]))
        json.dumps(rows)

        # Stored bytes are immutable; the runtime chain still sees the signed row.
        after = _raw_records(db)
        assert after == before
        assert json.loads(after[0]["result_json"])["device_estimates"][0]["point_w"] == (
            pytest.approx(-72.104)
        )
        stored = repo.records_for_group("grp-neg")
        assert len(stored) == 1
        signed = stored[0].result.device_estimates[0]
        assert signed.point_w == pytest.approx(-72.104)
        assert str(getattr(signed.status, "value", signed.status)) == "estimated"
        assert str(getattr(signed.identifiability, "value", signed.identifiability)) == (
            "identifiable"
        )
        assert str(getattr(signed.method, "value", signed.method)) == "joint_delta"
        assert signed.bounds.lower_w == pytest.approx(-72.104)
        assert signed.bounds.upper_w == pytest.approx(-72.104)
        assert signed.unavailable_reason is None
        assert signed.confidence.identifiability == pytest.approx(1.0)
        # A direct repository read is also interpreted; bytes still unchanged.
        direct = repo.device_records_from_v3(THEATER)
        assert direct[0]["point_w"] is None
        assert direct[0]["unavailable_reason"] == NEGATIVE_REASON
        assert _raw_records(db) == before
    finally:
        db.close()


def test_stored_negative_point_reinterpreted_unknown_via_v3_event(tmp_path: Path) -> None:
    core, db = _core(tmp_path)
    try:
        repo = db.repos.evidence
        repo.put_group_revision(_group("grp-neg"))
        record = _record(
            1,
            group_id="grp-neg",
            estimates=[_negative_estimate(THEATER, -72.104)],
            status=EventGroupStatus.PROVISIONAL,
            residual_w_by_reader={"ct_a": -9.777},
        )
        repo.put_record(record)
        before = _raw_records(db)

        payload = core.v3_event("grp-neg")
        assert payload is not None
        assert payload["group_id"] == "grp-neg"
        assert len(payload["records"]) == 1
        shown = payload["records"][0]
        assert shown["record_id"] == record.record_id
        assert shown["event_group_id"] == "grp-neg"
        assert shown["interpretation_revision"] == 1
        assert shown["reason"] == "initial"
        result = shown["result"]
        # Record lifecycle status and signed reader residual stay untouched.
        assert result["status"] == "provisional"
        assert result["residual_w_by_reader"] == {"ct_a": -9.777}
        assert result["group_estimates"] == []
        estimates = result["device_estimates"]
        assert len(estimates) == 1
        estimate = estimates[0]
        assert estimate["subject_id"] == THEATER
        assert estimate["point_w"] is None
        assert estimate["status"] == "unknown"
        assert estimate["method"] == "none"
        assert estimate["identifiability"] == "insufficient_evidence"
        assert estimate["bounds"] == {
            "lower_w": 0.0,
            "upper_w": None,
            "basis": "non_negativity",
        }
        assert estimate["confidence"] == {}
        assert estimate["level"] is None
        assert estimate["allocation_rule"] is None
        assert estimate["unavailable_reason"] == NEGATIVE_REASON
        assert estimate["source_reader_ids"] == ["ct_a"]
        assert estimate["evidence_refs"] == [{"kind": "event_evidence", "id": "evd-1"}]
        assert estimate["versions"] == VT.model_dump(mode="json")
        assert datetime.fromisoformat(
            estimate["updated_at"].replace("Z", "+00:00")
        ) == H0
        assert "-72.104" not in json.dumps(payload)
        assert _raw_records(db) == before
        stored = repo.records_for_group("grp-neg")
        assert stored[0].result.device_estimates[0].point_w == pytest.approx(-72.104)
        assert stored[0].result.residual_w_by_reader == {"ct_a": pytest.approx(-9.777)}
    finally:
        db.close()


def test_positive_and_zero_points_unchanged_both_surfaces(tmp_path: Path) -> None:
    core, db = _core(tmp_path)
    try:
        repo = db.repos.evidence
        repo.put_group_revision(_group("grp-ok"))
        first = _record(
            1,
            group_id="grp-ok",
            estimates=[_estimate(TOILET, point_w=42.0)],
            status=EventGroupStatus.PROVISIONAL,
        )
        second = _record(
            2,
            group_id="grp-ok",
            previous=first.record_id,
            estimates=[_estimate(TOILET, point_w=0.0)],
            status=EventGroupStatus.CONFIRMED,
            reason="window_closed",
        )
        repo.put_record(first)
        repo.put_record(second)
        before = _raw_records(db)

        rows = core.inference_records(TOILET)
        assert [row["record_id"] for row in rows] == [first.record_id, second.record_id]
        positive, zero = rows
        assert positive["point_w"] == 42.0
        assert positive["power_w"] == 42.0
        assert positive["estimate_status"] == "estimated"
        assert positive["identifiability"] == "identifiable"
        assert positive["method"] == "joint_delta"
        assert positive["bounds"] == {
            "lower_w": 0.0,
            "upper_w": 100.0,
            "basis": "non_negativity",
        }
        expected_confidence = ConfidenceVectorV3(measurement_quality=0.9).model_dump(
            mode="json"
        )
        assert positive["confidence"] == expected_confidence
        assert json.loads(positive["confidence_json"]) == expected_confidence
        assert positive["unavailable_reason"] is None
        assert positive["previous_power_w"] is None
        assert zero["point_w"] == 0.0
        assert zero["power_w"] == 0.0
        assert zero["estimate_status"] == "estimated"
        assert zero["identifiability"] == "identifiable"
        assert zero["unavailable_reason"] is None
        assert zero["previous_power_w"] == 42.0
        # The exact stored estimate dict is returned unchanged.
        assert positive["estimate"] == first.result.device_estimates[0].model_dump(
            mode="json"
        )
        assert zero["estimate"] == second.result.device_estimates[0].model_dump(
            mode="json"
        )

        payload = core.v3_event("grp-ok")
        assert payload is not None
        records = payload["records"]
        assert len(records) == 2
        assert records[0]["result"]["device_estimates"][0] == (
            first.result.device_estimates[0].model_dump(mode="json")
        )
        assert records[1]["result"]["device_estimates"][0] == (
            second.result.device_estimates[0].model_dump(mode="json")
        )
        assert _raw_records(db) == before
    finally:
        db.close()


def test_negative_bounds_with_positive_point_left_alone(tmp_path: Path) -> None:
    core, db = _core(tmp_path)
    try:
        repo = db.repos.evidence
        repo.put_group_revision(_group("grp-bounds"))
        estimate = _estimate(
            THEATER,
            point_w=10.0,
            bounds=Bounds(lower_w=-5.0, upper_w=20.0, basis="posterior"),
            status=EstimateStatus.ESTIMATED,
            identifiability=IdentifiabilityStatus.IDENTIFIABLE,
            method=InferenceMethod.JOINT_DELTA,
            confidence=ConfidenceVectorV3(
                measurement_quality=0.98, identifiability=1.0
            ),
        )
        record = _record(1, group_id="grp-bounds", estimates=[estimate])
        repo.put_record(record)
        before = _raw_records(db)

        (row,) = core.inference_records(THEATER)
        assert row["point_w"] == 10.0
        assert row["power_w"] == 10.0
        assert row["estimate_status"] == "estimated"
        assert row["identifiability"] == "identifiable"
        assert row["method"] == "joint_delta"
        assert row["bounds"] == {
            "lower_w": -5.0,
            "upper_w": 20.0,
            "basis": "posterior",
        }
        assert row["confidence"]["measurement_quality"] == 0.98
        assert row["confidence_json"] == json.dumps(row["confidence"])
        assert row["unavailable_reason"] is None
        assert row["estimate"] == estimate.model_dump(mode="json")

        payload = core.v3_event("grp-bounds")
        assert payload is not None
        shown = payload["records"][0]["result"]["device_estimates"][0]
        assert shown == estimate.model_dump(mode="json")
        assert shown["bounds"]["lower_w"] == -5.0
        assert _raw_records(db) == before
    finally:
        db.close()


def test_aliases_and_previous_power_chain_skip_reinterpreted_row(tmp_path: Path) -> None:
    core, db = _core(tmp_path)
    try:
        repo = db.repos.evidence
        repo.put_group_revision(_group("grp-chain"))
        first = _record(
            1,
            group_id="grp-chain",
            estimates=[_estimate(THEATER, point_w=40.0)],
            status=EventGroupStatus.PROVISIONAL,
        )
        second = _record(
            2,
            group_id="grp-chain",
            previous=first.record_id,
            estimates=[
                _negative_estimate(THEATER, -72.104),
                _estimate(TOILET, point_w=12.0),
            ],
            status=EventGroupStatus.CONFIRMED,
            reason="late_data",
        )
        third = _record(
            3,
            group_id="grp-chain",
            previous=second.record_id,
            estimates=[_estimate(THEATER, point_w=35.0)],
            status=EventGroupStatus.REVISED,
            reason="window_closed",
        )
        for record in (first, second, third):
            repo.put_record(record)
        before = _raw_records(db)

        rows = core.inference_records(THEATER)
        assert len(rows) == 3
        one, two, three = rows
        assert one["point_w"] == 40.0
        assert one["power_w"] == 40.0
        assert one["previous_power_w"] is None
        assert one["estimate_status"] == "estimated"
        assert two["point_w"] is None
        assert two["power_w"] is None
        assert two["previous_power_w"] == 40.0
        assert two["estimate_status"] == "unknown"
        assert two["identifiability"] == "insufficient_evidence"
        assert two["method"] == "none"
        assert two["bounds"] == {
            "lower_w": 0.0,
            "upper_w": None,
            "basis": "non_negativity",
        }
        assert two["confidence"] == {}
        assert two["confidence_json"] == "{}"
        assert two["unavailable_reason"] == NEGATIVE_REASON
        assert two["status"] == "confirmed"
        assert two["record_status"] == "confirmed"
        assert two["result_status"] == "confirmed"
        assert two["estimate"]["point_w"] is None
        assert two["estimate"]["status"] == "unknown"
        assert two["estimate"]["unavailable_reason"] == NEGATIVE_REASON
        assert two["device_estimates"] == [two["estimate"]]
        assert three["point_w"] == 35.0
        assert three["power_w"] == 35.0
        assert three["previous_power_w"] is None
        assert three["estimate_status"] == "estimated"
        assert three["unavailable_reason"] is None
        # The other positive member of the record is untouched.
        positive_member = next(
            est for est in second.result.device_estimates if est.subject_id == TOILET
        )
        assert positive_member.point_w == 12.0
        # The TOILET chain only sees its own unchanged estimate.
        (toilet_row,) = core.inference_records(TOILET)
        assert toilet_row["point_w"] == 12.0
        assert toilet_row["unavailable_reason"] is None

        payload = core.v3_event("grp-chain")
        assert payload is not None
        records = payload["records"]
        assert [rec["interpretation_revision"] for rec in records] == [1, 2, 3]
        shown_two = records[1]
        assert shown_two["reason"] == "late_data"
        assert shown_two["result"]["status"] == "confirmed"
        shown_negative = next(
            est
            for est in shown_two["result"]["device_estimates"]
            if est["subject_id"] == THEATER
        )
        assert shown_negative["point_w"] is None
        assert shown_negative["status"] == "unknown"
        assert shown_negative["unavailable_reason"] == NEGATIVE_REASON
        shown_positive = next(
            est
            for est in shown_two["result"]["device_estimates"]
            if est["subject_id"] == TOILET
        )
        assert shown_positive["point_w"] == 12.0
        assert shown_positive["status"] == "estimated"
        assert _raw_records(db) == before
    finally:
        db.close()


def test_negative_reader_residuals_untouched(tmp_path: Path) -> None:
    core, db = _core(tmp_path)
    try:
        repo = db.repos.evidence
        point = ReaderResidualPoint(
            reader_id="ct_a",
            at=H0,
            residual_w=-12.5,
            baseline_w=100.0,
            dynamic_w=112.5,
            noise_sigma_w=1.0,
            topology_version_id="topo-1",
            basis=MeasurementBasis.CT_MEASURED,
        )
        assert db.repos.residual.put_points([point]) == 1
        with db._lock:  # noqa: SLF001 - test reads the stored residual verbatim
            before_residuals = [
                dict(row) for row in db._conn.execute(  # noqa: SLF001
                    "SELECT * FROM reader_residual_series"
                ).fetchall()
            ]

        components = core.residual_components(hours=24.0, limit=10)
        assert components["count"] == 1
        assert components["components"][0]["reader_id"] == "ct_a"
        assert components["components"][0]["residual_w"] == pytest.approx(-12.5)
        assert components["components"][0]["baseline_w"] == pytest.approx(100.0)
        assert components["components"][0]["dynamic_w"] == pytest.approx(112.5)
        note = components["note"].lower()
        assert "signed" in note and "clamped" in note and "zero" in note
        history = db.residual_history()
        assert history[0]["residual_w"] == pytest.approx(-12.5)

        # A record carrying a negative reader residual keeps it through both reads.
        repo.put_group_revision(_group("grp-res"))
        record = _record(
            1,
            group_id="grp-res",
            estimates=[_negative_estimate(THEATER, -5.986)],
            residual_w_by_reader={"ct_a": -12.5},
        )
        repo.put_record(record)
        (row,) = core.inference_records(THEATER)
        assert row["point_w"] is None
        assert row["unavailable_reason"] == NEGATIVE_REASON
        payload = core.v3_event("grp-res")
        assert payload is not None
        assert payload["records"][0]["result"]["residual_w_by_reader"] == {
            "ct_a": -12.5
        }

        after = core.residual_components(hours=24.0, limit=10)
        assert after["components"] == components["components"]
        with db._lock:  # noqa: SLF001 - the stored residual row is unchanged
            after_residuals = [
                dict(row) for row in db._conn.execute(  # noqa: SLF001
                    "SELECT * FROM reader_residual_series"
                ).fetchall()
            ]
        assert after_residuals == before_residuals
    finally:
        db.close()
