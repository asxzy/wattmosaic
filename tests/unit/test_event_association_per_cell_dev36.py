"""Item 169 (dev.36): event association is per (row, reader) cell.

Counts on a matrix cell name only the independent event groups in which that
cell's subject was a member on that reader.  A shared reader with several
devices must not stamp every device with the same counts, and a reader-only /
unknown-member event must not increment any device cell.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from wattmosaic_engine.contracts import (
    Bounds,
    CandidateHypothesis,
    CandidateSource,
    CellDetail,
    ConfidenceVectorV3,
    DeviceEstimate,
    EstimateStatus,
    EventGroupStatus,
    IdentifiabilityStatus,
    InferenceMethod,
    JointInferenceResult,
    VersionTriple,
)
from wattmosaic_engine.core.mapping_api import MappingApiMixin
from wattmosaic_engine.mapping import MatrixStore, MatrixUpdater, materialise_cells
from wattmosaic_engine.mapping.service import MatrixService, SqliteCellSource
from wattmosaic_engine.storage.database import Database

from tests.support.fakes import FakeMapping, FakeTopology, fake_operator

T0 = datetime(2026, 1, 1, tzinfo=UTC)
VT = VersionTriple(
    topology_version_id="topo-1", mapping_version_id="map-1", model_set_id="mset-1"
)


def _clock(start: datetime | None = None) -> Any:
    current = start or T0

    def read() -> datetime:
        nonlocal current
        now = current
        current = current + timedelta(seconds=1)
        return now

    return read


def _estimate(
    subject_id: str,
    reader: str | None,
    *,
    point_w: float | None = 45.0,
) -> DeviceEstimate:
    return DeviceEstimate(
        subject_kind="device",
        subject_id=subject_id,
        point_w=point_w,
        bounds=Bounds(lower_w=None if point_w is None else 0.0, upper_w=None),
        status=EstimateStatus.ESTIMATED if point_w is not None else EstimateStatus.UNKNOWN,
        identifiability=(
            IdentifiabilityStatus.IDENTIFIABLE
            if point_w is not None
            else IdentifiabilityStatus.INSUFFICIENT_EVIDENCE
        ),
        method=InferenceMethod.JOINT_DELTA if point_w is not None else InferenceMethod.NONE,
        confidence=ConfidenceVectorV3(),
        source_reader_ids=[reader] if reader else [],
        evidence_refs=[],
        versions=VT,
        updated_at=T0,
    )


def _candidate(subject_id: str, *sources: CandidateSource) -> CandidateHypothesis:
    return CandidateHypothesis(
        candidate_id=f"cand-{subject_id}",
        subject_kind="device",
        subject_id=subject_id,
        sources=list(sources),
        evidence_terms={},
    )


def _result(
    estimates: list[DeviceEstimate],
    *,
    candidates: list[CandidateHypothesis] | None = None,
    event_group_id: str | None = None,
    at: datetime = T0,
) -> JointInferenceResult:
    return JointInferenceResult(
        result_id="res-test",
        event_group_id=event_group_id,
        event_group_revision=1,
        status=EventGroupStatus.CONFIRMED,
        device_estimates=estimates,
        group_estimates=[],
        unknown_estimates=[],
        candidates=candidates or [],
        matches={},
        residual_w_by_reader={},
        versions=VT,
        computed_at=at,
    )


def _shared_operator(reader: str, *subjects: str) -> Any:
    mapping = FakeMapping.from_pairs(
        {("device", subject): reader for subject in subjects}
    )
    topology = FakeTopology.from_tree({reader: {}})
    return fake_operator(topology, mapping, [reader], [("device", s) for s in subjects])


def test_event_naming_one_device_does_not_stamp_sibling_on_shared_reader() -> None:
    store = MatrixStore(clock=_clock())
    updater = MatrixUpdater(store, clock=_clock())
    operator = _shared_operator("lights_ct1", "toilet", "theater")

    updater.apply(
        _result(
            [_estimate("toilet", "lights_ct1")],
            candidates=[_candidate("toilet", CandidateSource.HA_STATE)],
            event_group_id="evt-toilet",
        ),
        operator,
    )

    toilet = store.cell(("device", "toilet", "lights_ct1")).event_association
    theater = store.cell(("device", "theater", "lights_ct1")).event_association
    assert toilet.matched_event_count == 1
    assert toilet.confirmed_match_count == 1
    assert toilet.independent_event_count == 1
    assert toilet.matched_event_ids == ("evt-toilet",)
    assert toilet.last_matched_at is not None
    assert theater.matched_event_count == 0
    assert theater.confirmed_match_count == 0
    assert theater.last_matched_at is None


def test_second_device_event_counts_only_that_cell_and_keeps_ids_separate() -> None:
    store = MatrixStore(clock=_clock())
    updater = MatrixUpdater(store, clock=_clock())
    operator = _shared_operator("lights_ct1", "toilet", "theater")
    t1 = T0
    t2 = T0 + timedelta(hours=1)

    updater.apply(
        _result(
            [_estimate("toilet", "lights_ct1")],
            candidates=[_candidate("toilet", CandidateSource.HA_STATE)],
            event_group_id="evt-toilet",
            at=t1,
        ),
        operator,
    )
    updater.apply(
        _result(
            [_estimate("theater", "lights_ct1")],
            candidates=[_candidate("theater", CandidateSource.HA_STATE)],
            event_group_id="evt-theater",
            at=t2,
        ),
        operator,
    )

    toilet = store.cell(("device", "toilet", "lights_ct1")).event_association
    theater = store.cell(("device", "theater", "lights_ct1")).event_association
    assert toilet.matched_event_count == 1
    assert toilet.matched_event_ids == ("evt-toilet",)
    assert toilet.last_matched_at == t1
    assert theater.matched_event_count == 1
    assert theater.matched_event_ids == ("evt-theater",)
    assert theater.last_matched_at == t2


def test_reader_only_unknown_member_event_increments_no_device_cell() -> None:
    store = MatrixStore(clock=_clock())
    updater = MatrixUpdater(store, clock=_clock())
    operator = _shared_operator("lights_ct1", "toilet", "theater")
    t1 = T0
    updater.apply(
        _result(
            [_estimate("toilet", "lights_ct1")],
            candidates=[_candidate("toilet", CandidateSource.HA_STATE)],
            event_group_id="evt-toilet",
            at=t1,
        ),
        operator,
    )

    # Live-shape reader-only/unconfirmed group: an UNKNOWN estimate with no
    # source reader and only visibility candidates.
    live_shape = _result(
        [_estimate("theater", None, point_w=None)],
        candidates=[
            _candidate(
                "theater",
                CandidateSource.PRIOR_MAPPING,
                CandidateSource.TOPOLOGY_VISIBLE,
            )
        ],
        event_group_id="evt-reader-only",
        at=T0 + timedelta(hours=2),
    )
    updater.apply(live_shape, operator)

    toilet = store.cell(("device", "toilet", "lights_ct1")).event_association
    theater = store.cell(("device", "theater", "lights_ct1")).event_association
    assert toilet.matched_event_count == 1
    assert toilet.matched_event_ids == ("evt-toilet",)
    assert toilet.last_matched_at == t1
    assert theater.matched_event_count == 0
    assert theater.confirmed_match_count == 0
    assert theater.matched_event_ids == ()
    assert theater.last_matched_at is None


def test_live_shape_five_cells_one_reader_only_named_device_counts() -> None:
    names = ["toilet", "closet", "ensuite", "theater", "stairs"]
    operator = _shared_operator("lights_ct1", *names)
    store = MatrixStore(clock=_clock())
    updater = MatrixUpdater(store, clock=_clock())
    # Seed all five cells with an event-free observation (counts stay zero).
    seed_at = T0 - timedelta(days=1)
    updater.apply(
        _result([_estimate(name, "lights_ct1") for name in names], at=seed_at),
        operator,
    )
    last_at = seed_at
    for index in range(4):
        last_at = T0 + timedelta(minutes=index)
        updater.apply(
            _result(
                [_estimate("toilet", "lights_ct1")],
                candidates=[_candidate("toilet", CandidateSource.HA_STATE)],
                event_group_id=f"evt-{index}",
                at=last_at,
            ),
            operator,
        )

    toilet = store.cell(("device", "toilet", "lights_ct1")).event_association
    assert toilet.matched_event_count == 4
    assert toilet.confirmed_match_count == 4
    assert toilet.independent_event_count == 4
    assert set(toilet.matched_event_ids) == {f"evt-{i}" for i in range(4)}
    assert toilet.last_matched_at == last_at
    for name in names[1:]:
        events = store.cell(("device", name, "lights_ct1")).event_association
        assert events.matched_event_count == 0
        assert events.confirmed_match_count == 0
        assert events.independent_event_count == 0
        assert events.matched_event_ids == ()
        assert events.last_matched_at is None


def test_projection_history_counts_are_per_reader_not_subject_wide() -> None:
    operator = _shared_operator("lights_ct1", "toilet", "theater")
    mapping = FakeMapping.from_pairs(
        {("device", "toilet"): "lights_ct1", ("device", "theater"): "lights_ct1"}
    )
    history = {
        "rows": [
            {
                "group_id": "evt-toilet",
                "subject_ids": ("toilet",),
                "reader_ids": ("lights_ct1",),
                "status": "confirmed",
                "at": T0,
            },
            {
                "group_id": "evt-theater",
                "subject_ids": ("theater",),
                "reader_ids": ("lights_ct1",),
                "status": "confirmed",
                "at": T0 + timedelta(minutes=5),
            },
        ]
    }
    result = _result(
        [_estimate("toilet", "lights_ct1"), _estimate("theater", "lights_ct1")]
    )
    cells, _, _ = materialise_cells(operator, result, mapping, {}, history)
    by_subject = {c.row_id: c for c in cells}
    toilet = by_subject["toilet"].event_association
    theater = by_subject["theater"].event_association
    assert toilet.matched_event_count == 1
    assert toilet.confirmed_match_count == 1
    assert toilet.last_matched_at == T0
    assert theater.matched_event_count == 1
    assert theater.confirmed_match_count == 1
    assert theater.last_matched_at == T0 + timedelta(minutes=5)


def test_detail_endpoint_event_association_matches_payload(tmp_path: Any) -> None:
    db = Database(tmp_path / "per_cell.db")
    with db._lock:  # noqa: SLF001 - seed active mapping version for the payload
        db._conn.execute(  # noqa: SLF001
            "INSERT OR IGNORE INTO mapping_versions(version_id, number, status, "
            "mapping_edge_ids_json, created_at, digest) VALUES (?, ?, 'active', '[]', ?, ?)",
            ("map-1", 1, T0.isoformat(), "digest"),
        )
    store = MatrixStore(repo=db.repos.mapping, clock=_clock())
    updater = MatrixUpdater(store, clock=_clock())
    operator = _shared_operator("lights_ct1", "toilet", "theater")
    updater.apply(
        _result(
            [_estimate("toilet", "lights_ct1")],
            candidates=[_candidate("toilet", CandidateSource.HA_STATE)],
            event_group_id="evt-toilet",
        ),
        operator,
    )

    class _Facade(MappingApiMixin):
        def __init__(self, database: Database) -> None:
            self.db = database
            self._clock = _clock()

    facade = _Facade(db)
    payload = facade.matrix_payload()
    payload_cell = next(
        c for c in payload.cells
        if c.row_id == "toilet" and c.reader_id == "lights_ct1"
    )
    detail = facade.matrix_cell_detail("toilet", "lights_ct1", row_kind="device")
    assert isinstance(detail, CellDetail)
    assert detail.cell.event_association == payload_cell.event_association
    assert detail.event_groups
    assert {g.get("event_group_id") for g in detail.event_groups} == {"evt-toilet"}

    # A sibling cell served through the same SQLite read path stays zero.
    theater_payload = next(
        (c for c in payload.cells if c.row_id == "theater" and c.reader_id == "lights_ct1"),
        None,
    )
    if theater_payload is not None:
        assert theater_payload.event_association.matched_event_count == 0
        assert theater_payload.event_association.last_matched_at is None
    theater_detail = facade.matrix_cell_detail("theater", "lights_ct1", row_kind="device")
    assert theater_detail.cell.event_association.matched_event_count == 0
    assert theater_detail.cell.event_association.last_matched_at is None
    assert theater_detail.event_groups == []
    # Also exercise MatrixService directly over the SQLite source.
    service = MatrixService(SqliteCellSource(db), mapping_version_id="map-1")
    assert service.cell_detail("toilet", "lights_ct1", row_kind="device").event_groups
