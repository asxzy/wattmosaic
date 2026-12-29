"""Item 213 (dev.39): a clean single-light OFF toggle reads as identified OFF.

A stored negative device point is a signed event delta (an OFF transition
decreases power), never a power *level*.  Item 204 reinterpreted every stored
negative point as an unknown ``negative_estimate``; that kept the level honest
but hid a real, identified OFF transition (the live toilet pot lights toggle
``grp-ace019660b4c69e7``: ``-9.9945 W``, ``joint_delta``, ``identifiable``,
observation + HA event evidence).

These failing-first tests pin the additive read-time view:

* a measured signed OFF step (negative ``point_w``, ``estimated``,
  ``identifiable``, ``joint_delta``, backed by an observation evidence ref
  matching its source reader, and no contradicting HA direction) reads back
  with ``point_w = None`` and non-negativity bounds (the level is unknown,
  never negative, never fabricated 0) plus additive transition fields:
  ``transition = "off"``, ``transition_identifiable = true``,
  ``decrease_w`` (positive magnitude), ``transition_delta_w`` and
  ``transition_confidence`` from the stored record, and
  ``unavailable_reason = "off_transition_identified"``;
* ``GET /devices/{id}/records`` and ``GET /events/{id}`` agree;
* ON / positive estimates stay unchanged and numeric;
* historical negative rows follow the same rule (identified when the evidence
  supports a measured decrease, otherwise the old ``negative_estimate``
  unknown);
* unverifiable negatives (no observation ref matching a source reader,
  non-``joint_delta``/non-identifiable rows, sign conflicts with a resolved ON
  HA direction) stay the honest ``negative_estimate`` unknown;
* raw ``result_json`` bytes and ``records_for_group`` stay signed.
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
    VersionTriple,
)
from wattmosaic_engine.main import EngineCore
from wattmosaic_engine.storage.database import Database

H0 = datetime(2026, 1, 1, 12, 0, 0, tzinfo=UTC)
VT = VersionTriple(
    topology_version_id="topo-1864",
    mapping_version_id="map-361",
    model_set_id="mset-1c413b5770f0",
)
TOILET = "dev_auto_basement_bathroom_basement_bathroom_toilet_pot_lights"
VANITY = "dev_auto_master_ensuite_bathroom_master_ensuite_bathroom_vanity_lights"
THEATER = "dev_auto_media_room_basement_theater_pot_lights"
READER = "refoss_main_panel_lights_ct1"
HA_OFF = "hae-8e72a145f05548a5"
HA_VANITY_OFF = "hae-4fcdef8538e6f42c"
HA_ON = "hae-0000000000000001"
GROUP = "grp-ace019660b4c69e7"
CONFIDENCE = ConfidenceVectorV3(
    measurement_quality=0.98,
    topology_consistency=0.3,
    identifiability=1.0,
    freshness=0.9765786068554665,
)
IDENTIFIED = "off_transition_identified"
NEGATIVE = "negative_estimate"


def _core(tmp_path: Path) -> tuple[EngineCore, Database]:
    db = Database(tmp_path / "offid.db")
    config = EngineConfig(
        database_path=str(tmp_path / "offid.db"),
        ha_token="not-used",
    )
    return EngineCore(config, db, clock=lambda: H0), db


def _put_ha_event(
    db: Database,
    event_id: str,
    *,
    from_state: str = "on",
    to_state: str = "off",
    entity_id: str = "light.basement_bathroom_basement_bathroom_toilet_pot_lights",
) -> None:
    with db._lock:  # noqa: SLF001 - test seeds the immutable HA event table
        db._conn.execute(  # noqa: SLF001
            "INSERT OR REPLACE INTO ha_events_v3(event_id, entity_id, observed_at, "
            "received_at, from_state, to_state, attributes_delta_json, linked) "
            "VALUES(?,?,?,?,?,?,?,?)",
            (
                event_id,
                entity_id,
                H0.isoformat(),
                H0.isoformat(),
                from_state,
                to_state,
                "{}",
                1,
            ),
        )


def _estimate(
    subject_id: str = TOILET,
    *,
    point_w: float | None = 9.8,
    status: EstimateStatus = EstimateStatus.ESTIMATED,
    identifiability: IdentifiabilityStatus = IdentifiabilityStatus.IDENTIFIABLE,
    method: InferenceMethod = InferenceMethod.JOINT_DELTA,
    confidence: ConfidenceVectorV3 | None = None,
    readers: list[str] | None = None,
    refs: list[EvidenceRef] | None = None,
    group_id: str | None = None,
    bounds: Bounds | None = None,
) -> DeviceEstimate:
    if bounds is None:
        if point_w is not None and point_w < 0:
            bounds = Bounds._point(point_w, "posterior")
        else:
            bounds = Bounds(lower_w=0.0, upper_w=100.0, basis="non_negativity")
    estimate = DeviceEstimate(
        subject_kind="device",
        subject_id=subject_id,
        point_w=point_w,
        bounds=Bounds(lower_w=0.0, upper_w=100.0, basis="non_negativity"),
        status=EstimateStatus.ESTIMATED,
        identifiability=IdentifiabilityStatus.IDENTIFIABLE,
        group_id=group_id,
        method=method,
        confidence=confidence or CONFIDENCE,
        source_reader_ids=readers if readers is not None else [READER],
        evidence_refs=(
            refs
            if refs is not None
            else [
                EvidenceRef(kind="observation", id=READER),
                EvidenceRef(kind="ha_event", id=HA_OFF),
            ]
        ),
        versions=VT,
        updated_at=H0,
    )
    # A zero-width persisted point interval must be built through the private
    # trusted path (as the dev.38 fixture does); a stored negative point can
    # carry a status/identifiability the current validator refuses with a
    # point, so those are installed after construction too (as legacy stored
    # rows are read).
    update: dict[str, Any] = {}
    if point_w is not None and point_w < 0:
        update["bounds"] = Bounds._point(point_w, "posterior")
    if status is not EstimateStatus.ESTIMATED:
        update["status"] = status
    if identifiability is not IdentifiabilityStatus.IDENTIFIABLE:
        update["identifiability"] = identifiability
    if update:
        estimate = estimate.model_copy(update=update)
    return estimate


def _toilet_estimate() -> DeviceEstimate:
    """The exact stored estimate shape of the live toilet OFF toggle."""
    return _estimate(
        TOILET,
        point_w=-9.994500000000016,
        confidence=ConfidenceVectorV3(
            measurement_quality=0.98,
            topology_consistency=0.3,
            identifiability=1.0,
            freshness=0.9765786068554665,
        ),
        refs=[
            EvidenceRef(kind="observation", id=READER),
            EvidenceRef(kind="ha_event", id=HA_OFF),
        ],
    )


def _record(
    revision: int,
    *,
    group_id: str = GROUP,
    previous: str | None = None,
    estimates: list[DeviceEstimate] | None = None,
    status: EventGroupStatus = EventGroupStatus.CONFIRMED,
    reason: str = "window_closed",
    created_at: datetime | None = None,
) -> EventInferenceRecord:
    at = created_at or (H0 + timedelta(minutes=revision))
    if revision != 1 and previous is None:
        previous = f"rec-{group_id}-{revision - 1}"
    fields = dict(
        event_group_id=group_id,
        event_group_revision=revision,
        status=status,
        device_estimates=estimates if estimates is not None else [_toilet_estimate()],
        group_estimates=[],
        unknown_estimates=[],
        candidates=[],
        matches={},
        residual_w_by_reader={"ct_a": 0.0},
        versions=VT,
        computed_at=at,
    )
    try:
        result = JointInferenceResult(**fields)
    except ValueError:
        # A legacy stored row can carry a negative point with an
        # identifiability the current validator refuses; build it directly
        # (as an old stored row read back).
        result = JointInferenceResult.model_construct(**fields)
        result.__dict__["result_id"] = "res-legacy"
    return EventInferenceRecord(
        record_id=f"rec-{group_id}-{revision}",
        event_group_id=group_id,
        interpretation_revision=revision,
        previous_record_id=previous,
        result=result,
        reason=reason,
        created_at=at,
    )


def _group(
    group_id: str = GROUP,
    revision: int = 3,
    status: EventGroupStatus = EventGroupStatus.CONFIRMED,
    *,
    sub_events: list[Any] | None = None,
) -> EventGroup:
    return EventGroup(
        group_id=group_id,
        revision=revision,
        status=status,
        opened_at=H0,
        closed_at=H0 + timedelta(seconds=30),
        sub_events=sub_events or [],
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


def _assert_identified_off(row: dict[str, Any], expected_w: float = 9.994500000000016) -> None:
    """The honest level + additive transition view of an identified OFF."""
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
    # The level has no confidence vector; the stored transition confidence is
    # preserved separately, never discarded.
    assert row["confidence"] == {}
    assert row["confidence_json"] == "{}"
    assert all(number >= 0.0 for number in _numbers(row["bounds"]))
    assert row["unavailable_reason"] == IDENTIFIED
    assert row["transition"] == "off"
    assert row["transition_identifiable"] is True
    assert row["decrease_w"] == pytest.approx(expected_w)
    assert row["transition_method"] == "joint_delta"
    assert row["transition_confidence"]["measurement_quality"] == pytest.approx(0.98)
    assert row["transition_confidence"]["identifiability"] == pytest.approx(1.0)
    assert row["transition_confidence"]["freshness"] == pytest.approx(0.9765786068554665)
    # The alias estimate/device_estimates agree and carry the signed delta
    # (an event delta, not a level) plus the positive magnitude.
    estimate = row["estimate"]
    assert row["device_estimates"] == [estimate]
    assert estimate["point_w"] is None
    assert estimate["unavailable_reason"] == IDENTIFIED
    assert estimate["transition"] == "off"
    assert estimate["transition_identifiable"] is True
    assert estimate["decrease_w"] == pytest.approx(expected_w)
    assert estimate["transition_delta_w"] == pytest.approx(-expected_w)
    assert estimate["transition_method"] == "joint_delta"
    assert estimate["transition_confidence"]["measurement_quality"] == pytest.approx(0.98)
    # No negative power level leaks; the only negative number on the flat row
    # is none (the signed transition delta lives inside the estimate alias).
    flat = {
        key: value
        for key, value in row.items()
        if key not in ("bounds", "estimate", "device_estimates")
    }
    assert all(number >= 0.0 for number in _numbers(flat)), flat
    assert "-9.9945" not in json.dumps(flat)
    json.dumps(row)


# --------------------------------------------------------------------------- #
# Live toilet OFF record on both read surfaces
# --------------------------------------------------------------------------- #


def test_toilet_off_record_reads_as_identified_off_on_device_records(tmp_path: Path) -> None:
    core, db = _core(tmp_path)
    try:
        _put_ha_event(db, HA_OFF)
        repo = db.repos.evidence
        record = _record(5, estimates=[_toilet_estimate()])
        repo.put_record(record)
        before = _raw_records(db)
        assert "-9.994500000000016" in before[0]["result_json"]

        (row,) = core.inference_records(TOILET)
        assert row["record_id"] == record.record_id
        assert row["event_group_id"] == GROUP
        assert row["interpretation_revision"] == 5
        assert row["reason"] == "window_closed"
        assert row["status"] == "confirmed"
        assert row["record_status"] == "confirmed"
        assert row["result_status"] == "confirmed"
        assert row["event_group_revision"] == 5
        _assert_identified_off(row)

        # Direct repository read agrees, and stored bytes stay signed/immutable.
        direct = repo.device_records_from_v3(TOILET)
        assert direct[0]["unavailable_reason"] == IDENTIFIED
        assert direct[0]["decrease_w"] == pytest.approx(9.994500000000016)
        assert _raw_records(db) == before
        stored = repo.records_for_group(GROUP)
        assert stored[0].result.device_estimates[0].point_w == pytest.approx(
            -9.994500000000016
        )
        assert stored[0].result.device_estimates[0].unavailable_reason is None
    finally:
        db.close()


def test_toilet_off_record_reads_as_identified_off_via_v3_event(tmp_path: Path) -> None:
    core, db = _core(tmp_path)
    try:
        _put_ha_event(db, HA_OFF)
        repo = db.repos.evidence
        repo.put_group_revision(_group(GROUP, 5))
        record = _record(5, estimates=[_toilet_estimate()])
        repo.put_record(record)
        before = _raw_records(db)

        (row,) = core.inference_records(TOILET)
        payload = core.v3_event(GROUP)
        assert payload is not None
        assert len(payload["records"]) == 1
        shown = payload["records"][0]
        assert shown["record_id"] == record.record_id
        estimate = shown["result"]["device_estimates"][0]
        assert estimate["subject_id"] == TOILET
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
        assert estimate["unavailable_reason"] == IDENTIFIED
        assert estimate["transition"] == "off"
        assert estimate["transition_identifiable"] is True
        assert estimate["decrease_w"] == pytest.approx(9.994500000000016)
        assert estimate["transition_delta_w"] == pytest.approx(-9.994500000000016)
        assert estimate["transition_confidence"] == row["transition_confidence"]
        # The signed residual and stored bytes stay untouched.
        assert shown["result"]["residual_w_by_reader"] == {"ct_a": 0.0}
        assert _raw_records(db) == before
        assert repo.records_for_group(GROUP)[0].result.device_estimates[0].point_w == (
            pytest.approx(-9.994500000000016)
        )
    finally:
        db.close()


# --------------------------------------------------------------------------- #
# ON / positive unchanged; historical rows; unknown and sign conflicts
# --------------------------------------------------------------------------- #


def test_on_toggle_positive_estimate_unchanged_on_both_surfaces(tmp_path: Path) -> None:
    core, db = _core(tmp_path)
    try:
        _put_ha_event(db, HA_ON, from_state="off", to_state="on")
        repo = db.repos.evidence
        repo.put_group_revision(_group("grp-on"))
        positive = _estimate(
            TOILET,
            point_w=9.807,
            refs=[
                EvidenceRef(kind="observation", id=READER),
                EvidenceRef(kind="ha_event", id=HA_ON),
            ],
        )
        record = _record(1, group_id="grp-on", estimates=[positive])
        repo.put_record(record)

        (row,) = core.inference_records(TOILET)
        assert row["point_w"] == pytest.approx(9.807)
        assert row["power_w"] == pytest.approx(9.807)
        assert row["estimate_status"] == "estimated"
        assert row["identifiability"] == "identifiable"
        assert row["method"] == "joint_delta"
        assert row["unavailable_reason"] is None
        assert row["confidence"]["identifiability"] == pytest.approx(1.0)
        assert "transition" not in row
        assert "transition_identifiable" not in row
        assert "decrease_w" not in row
        assert row["estimate"] == positive.model_dump(mode="json")

        payload = core.v3_event("grp-on")
        assert payload is not None
        shown = payload["records"][0]["result"]["device_estimates"][0]
        assert shown == positive.model_dump(mode="json")
        assert shown["point_w"] == pytest.approx(9.807)
    finally:
        db.close()


def test_historical_vanity_negative_rows_follow_the_same_honest_rule(
    tmp_path: Path,
) -> None:
    core, db = _core(tmp_path)
    try:
        _put_ha_event(db, HA_VANITY_OFF, entity_id="light.master_ensuite_vanity_lights")
        repo = db.repos.evidence
        measured = _estimate(
            VANITY,
            point_w=-72.104,
            refs=[
                EvidenceRef(kind="observation", id=READER),
                EvidenceRef(kind="ha_event", id=HA_VANITY_OFF),
            ],
        )
        unverifiable = _estimate(
            THEATER,
            point_w=-72.104,
            refs=[EvidenceRef(kind="event_evidence", id="evd-1")],
        )
        repo.put_record(
            _record(1, group_id="grp-measured", estimates=[measured])
        )
        repo.put_record(
            _record(1, group_id="grp-unverifiable", estimates=[unverifiable])
        )

        (vanity,) = core.inference_records(VANITY)
        _assert_identified_off(vanity, 72.104)
        assert vanity["status"] == "confirmed"

        (theater,) = core.inference_records(THEATER)
        assert theater["point_w"] is None
        assert theater["unavailable_reason"] == NEGATIVE
        assert theater["confidence"] == {}
        assert "transition" not in theater
        assert "decrease_w" not in theater
        assert "transition_identifiable" not in theater
    finally:
        db.close()


@pytest.mark.parametrize(
    "kwargs",
    [
        # No observation ref matching a source reader (the dev.38 fixture).
        {"refs": [EvidenceRef(kind="event_evidence", id="evd-1")]},
        # Observation ref exists but the source reader list is missing.
        {"readers": []},
        # Observation ref names a different reader than the source readers.
        {"refs": [EvidenceRef(kind="observation", id="some_other_reader")]},
        # Not an identified joint delta.
        {"method": InferenceMethod.MODEL_PRIOR},
        {"status": EstimateStatus.UNKNOWN},
    ],
)
def test_unverifiable_negative_rows_stay_negative_estimate_unknown(
    tmp_path: Path, kwargs: dict[str, Any]
) -> None:
    core, db = _core(tmp_path)
    try:
        _put_ha_event(db, HA_OFF)
        repo = db.repos.evidence
        repo.put_group_revision(_group("grp-neg"))
        estimate = _estimate(THEATER, point_w=-72.104, **kwargs)
        repo.put_record(_record(1, group_id="grp-neg", estimates=[estimate]))

        (row,) = core.inference_records(THEATER)
        assert row["point_w"] is None
        assert row["estimate_status"] == "unknown"
        assert row["bounds"] == {
            "lower_w": 0.0,
            "upper_w": None,
            "basis": "non_negativity",
        }
        assert row["confidence"] == {}
        assert row["unavailable_reason"] == NEGATIVE
        assert "transition" not in row
        assert "transition_identifiable" not in row
        assert "decrease_w" not in row
        assert "-72.104" not in json.dumps(
            {k: v for k, v in row.items() if k not in ("bounds", "estimate", "device_estimates")}
        )
        payload = core.v3_event("grp-neg")
        assert payload is not None
        estimate_out = payload["records"][0]["result"]["device_estimates"][0]
        assert estimate_out["unavailable_reason"] == NEGATIVE
        assert "transition" not in estimate_out
    finally:
        db.close()


def test_negative_point_with_resolved_on_transition_is_a_sign_conflict(
    tmp_path: Path,
) -> None:
    """A stake in the wrong direction: the HA event says ON, the delta is negative."""
    core, db = _core(tmp_path)
    try:
        _put_ha_event(db, HA_ON, from_state="off", to_state="on")
        repo = db.repos.evidence
        repo.put_group_revision(_group("grp-conflict"))
        conflict = _estimate(
            THEATER,
            point_w=-9.5,
            refs=[
                EvidenceRef(kind="observation", id=READER),
                EvidenceRef(kind="ha_event", id=HA_ON),
            ],
        )
        repo.put_record(_record(1, group_id="grp-conflict", estimates=[conflict]))

        (row,) = core.inference_records(THEATER)
        assert row["point_w"] is None
        assert row["unavailable_reason"] == NEGATIVE
        assert row["confidence"] == {}
        assert "transition" not in row
        assert "transition_identifiable" not in row
        assert "decrease_w" not in row

        payload = core.v3_event("grp-conflict")
        assert payload is not None
        estimate = payload["records"][0]["result"]["device_estimates"][0]
        assert estimate["unavailable_reason"] == NEGATIVE
        assert "transition" not in estimate
    finally:
        db.close()


def test_positive_point_with_off_transition_claim_is_not_rewritten(
    tmp_path: Path,
) -> None:
    """An ON/positive estimate stays positive numeric even beside an off event."""
    core, db = _core(tmp_path)
    try:
        _put_ha_event(db, HA_OFF)
        repo = db.repos.evidence
        repo.put_group_revision(_group("grp-pos-off"))
        positive = _estimate(
            TOILET,
            point_w=8.25,
            refs=[
                EvidenceRef(kind="observation", id=READER),
                EvidenceRef(kind="ha_event", id=HA_OFF),
            ],
        )
        repo.put_record(_record(1, group_id="grp-pos-off", estimates=[positive]))
        (row,) = core.inference_records(TOILET)
        assert row["point_w"] == pytest.approx(8.25)
        assert row["unavailable_reason"] is None
        assert "transition" not in row
        assert row["estimate"] == positive.model_dump(mode="json")
    finally:
        db.close()
