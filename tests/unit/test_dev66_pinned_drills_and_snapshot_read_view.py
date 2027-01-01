"""dev.66: pinned-snapshot matrix drills and the /snapshot read view.

Failing-first pins for three findings from the dev.66 review:

* **E1 -- pinned-snapshot drills bypass read-layer demotion.**  A reader /
  row / cell drill carrying ``?snapshot_id=<old>`` replayed the persisted
  snapshot without the read-layer chain ``snapshot_v3`` applies, so a stored
  numeric row older than the subject's newest concrete interpretation record
  (toilet 9.743, vanity 80.932, theater 9.8995, master_bedroom 78.731,
  upper_office 39.035, strip 0.0, humidifier 116.6715 on their readers) still
  showed watts and was counted in reader totals while the current view
  neutralised it.  Pinned drills must demote exactly like the live view, keep
  a measured plug's zero/0.1 W, never mutate the stored snapshot, keep
  ``at=`` historical views raw, and degrade to the old behaviour when the
  read-layer helpers or the evidence repository are absent.
* **E1d -- row_detail mapping_history leaks demoted/off-tree watts.**  The
  row drill's ``mapping_history`` came straight from raw stored cells, so a
  demoted or off-tree row still advertised its old numeric point.  Only
  demoted / off-tree rows neutralise the history point (mapping status and
  timestamp stay); measured plugs and ``cell_detail.mapping_history`` stay
  raw.
* **E2/E3 -- /snapshot placeholder reason and display_name parity.**  The
  published snapshot row for the stairs scene kept
  ``shared_ct_mapping_unconfirmed`` while ``/devices`` said
  ``multi_light_scene``; 13 of 22 ``/snapshot`` rows had ``display_name:
  null`` while ``/devices`` named them all.  Every non-numeric placeholder
  row must carry the same normalised reason as ``/devices`` (scene + shared
  -> ``multi_light_scene``; scene + ``negative_estimate`` stays; plain shared
  stays ``shared_ct_mapping_unconfirmed``; ``implausible_ct_mapping`` stays)
  and every row must carry the ``_device_display_names`` label.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from wattmosaic_engine.contracts import (
    Bounds,
    ConfidenceVectorV3,
    DeviceEstimate,
    EstimateStatus,
    EventGroupStatus,
    IdentifiabilityStatus,
    InferenceMethod,
    InferenceSnapshot,
)

from tests.integration.test_matrix_api import _seed, _set_active_map
from tests.unit.test_engine_grid_drill_dev58 import (
    ACTIVE,
    LIGHTS_READER,
    PLUG_READER,
    S1_COMPUTED,
    S1_ID,
    S2_ID,
    TOILET_ROW,
    _cell,
    _MappingFacade,
    _snapshot_pair,
    _toilet_stored_cell,
)
from tests.unit.test_estimate_visibility_dev44 import (
    _measured_plug_estimate,
)
from tests.unit.test_estimate_visibility_dev45 import (
    SHARED_REASON,
    T0,
    _confirmed_estimate,
    _core,
    _edge,
    _put,
    _unknown,
)
from tests.unit.test_matrix_numeric_dev46 import _cell as _dev46_cell

TOILET = "dev_auto_basement_bathroom_basement_bathroom_toilet_pot_lights"
VANITY = "dev_auto_master_ensuite_bathroom_master_ensuite_bathroom_vanity_lights"
THEATER = "dev_auto_media_room_basement_theater_pot_lights"
MASTER_BEDROOM = "dev_auto_master_bedroom_master_bedroom_main_lights"
UPPER_OFFICE = "dev_auto_upper_office_upper_office_pot_lights"
STRIP = "dev_auto_upstairs_hallway_upstairs_hallway_strip_light"
HUMIDIFIER = "dev_auto_main_floor_humidifier_running"
STAIRS = "dev_auto_stairs_stairs_lower_pot_lights"
PLUG_ROW = "pd_from_ha_2b1a8126a74b6d8e4baab1d4ac93c8bf"

HUMIDIFIER_READER = "refoss_sub_panel_main_floor_humidifier"
CT1 = "refoss_main_panel_lights_ct1"
CT2 = "refoss_main_panel_lights_ct2"
CT3 = "refoss_main_panel_lights_ct3"

SCENE = "multi_light_scene"
NEGATIVE = "negative_estimate"
IMPLAUSIBLE = "implausible_ct_mapping"


# --------------------------------------------------------------------------- #
# Helpers: live-shaped four-reader fixture with a persisted S1 snapshot.
# --------------------------------------------------------------------------- #


def _numeric_estimate(
    subject_id: str,
    point_w: float,
    reader_id: str,
    *,
    updated_at: datetime = T0,
) -> DeviceEstimate:
    estimate = _confirmed_estimate(subject_id, point_w)
    return estimate.model_copy(
        update={
            "source_reader_ids": [reader_id],
            "updated_at": updated_at,
        }
    )


def _numeric_cell(
    subject_id: str,
    reader_id: str,
    point_w: float,
    *,
    status: EstimateStatus = EstimateStatus.ESTIMATED,
    versions: Any = ACTIVE,
) -> Any:
    if status is EstimateStatus.MEASURED:
        return _cell(
            subject_id,
            reader_id,
            power_w=point_w,
            status=EstimateStatus.MEASURED,
            versions=versions,
        )
    return _dev46_cell(
        subject_id,
        reader_id,
        power_w=point_w,
        versions=versions,
    )


def _live_core(tmp_path: Path):
    """EngineCore with live-shaped placed subjects and active map-1 seeded."""
    subjects = {
        TOILET: "Master Ensuite Bathroom Toilet Pot Lights",
        VANITY: "Master Ensuite Bathroom Vanity Lights",
        THEATER: "Basement Theater Pot Lights",
        MASTER_BEDROOM: "Master Bedroom Lights",
        UPPER_OFFICE: "Upper Office Pot Lights",
        STRIP: "Upstairs Hallway Strip Lights",
        HUMIDIFIER: "Main Floor Humidifier Running",
        STAIRS: "Stairs Lower Pot Lights",
        PLUG_ROW: "Plug",
    }
    edges = [
        _edge(TOILET, CT1),
        _edge(VANITY, CT1),
        _edge(THEATER, CT1),
        _edge(MASTER_BEDROOM, CT3),
        _edge(UPPER_OFFICE, CT3),
        _edge(STRIP, CT2),
        _edge(HUMIDIFIER, HUMIDIFIER_READER),
        _edge(STAIRS, CT1),
        _edge(PLUG_ROW, PLUG_READER),
    ]
    core, db = _core(tmp_path, subjects=subjects, edges=edges, snapshot_estimates=[])
    # The persisted snapshot is the single source of truth for this pin.
    core.snapshot_assembler.restore(None)
    return core, db


def _stored_cells() -> list[Any]:
    """Live dev.65 shape: stored numeric cells for every demoted subject."""
    return [
        _dev46_cell(TOILET, CT1, power_w=9.743),
        _dev46_cell(VANITY, CT1, power_w=80.932),
        _dev46_cell(THEATER, CT1, power_w=9.8995),
        _dev46_cell(MASTER_BEDROOM, CT3, power_w=78.731),
        _dev46_cell(UPPER_OFFICE, CT3, power_w=39.035),
        _dev46_cell(STRIP, CT2, power_w=0.0),
        _dev46_cell(HUMIDIFIER, HUMIDIFIER_READER, power_w=116.6715),
        _numeric_cell(PLUG_ROW, PLUG_READER, 0.0, status=EstimateStatus.MEASURED),
    ]


def _seed_live_records(db: Any) -> None:
    """Newest concrete blocker newer than the persisted S1 numeric row."""
    newer = T0 + timedelta(hours=5)
    _put(
        db,
        1,
        [_unknown(TOILET, reason=SCENE)],
        group_id="grp-dev66-toilet",
        created_at=newer,
    )
    _put(
        db,
        2,
        [_unknown(VANITY, reason=NEGATIVE)],
        group_id="grp-dev66-vanity",
        created_at=newer,
    )
    _put(
        db,
        3,
        [_unknown(THEATER, reason=NEGATIVE)],
        group_id="grp-dev66-theater",
        created_at=newer,
    )
    _put(
        db,
        4,
        [_unknown(MASTER_BEDROOM, reason=SHARED_REASON)],
        group_id="grp-dev66-master-bedroom",
        created_at=newer,
    )
    _put(
        db,
        5,
        [_unknown(UPPER_OFFICE, reason=SHARED_REASON)],
        group_id="grp-dev66-upper-office",
        created_at=newer,
    )
    _put(
        db,
        6,
        [_unknown(STRIP, reason=SCENE)],
        group_id="grp-dev66-strip",
        created_at=newer,
    )
    _put(
        db,
        7,
        [_unknown(HUMIDIFIER, reason=SHARED_REASON)],
        group_id="grp-dev66-humidifier",
        created_at=newer,
    )


def _live_snapshot():
    """Persisted dev.65-shaped snapshot S1: numeric estimated rows."""
    estimates = [
        _numeric_estimate(TOILET, 9.743, CT1),
        _numeric_estimate(VANITY, 80.932, CT1),
        _numeric_estimate(THEATER, 9.8995, CT1),
        _numeric_estimate(MASTER_BEDROOM, 78.731, CT3),
        _numeric_estimate(UPPER_OFFICE, 39.035, CT3),
        _numeric_estimate(STRIP, 0.0, CT2),
        _numeric_estimate(HUMIDIFIER, 116.6715, HUMIDIFIER_READER),
        _measured_plug_estimate().model_copy(
            update={
                "subject_id": PLUG_ROW,
                "source_reader_ids": [PLUG_READER],
                "updated_at": T0,
            }
        ),
    ]
    from wattmosaic_engine.contracts import (
        DataQualityReport,
        ReaderMeasurement,
        ReconciliationV3,
        VersionTriple,
    )

    return InferenceSnapshot(
        snapshot_id=S1_ID,
        observed_at=T0,
        computed_at=T0,
        versions=VersionTriple(
            topology_version_id=ACTIVE.topology_version_id,
            mapping_version_id=ACTIVE.mapping_version_id,
            model_set_id=ACTIVE.model_set_id,
        ),
        reader_measurements=[
            ReaderMeasurement(
                reader_id=reader_id,
                observed_at=T0,
                received_at=T0,
                active_power_w=watts,
                phase="unknown",
                measurement_type="instantaneous",
                calibration_version="cal-1",
                measurement_basis="net",
                sequence=1,
            )
            for reader_id, watts in (
                (CT1, 58.348),
                (CT3, 16.778),
                (CT2, 9.271),
                (HUMIDIFIER_READER, 4.123),
                (PLUG_READER, 0.1),
            )
        ],
        device_estimates=list(estimates),
        group_estimates=[],
        residual_estimates=[],
        reconciliation=ReconciliationV3(
            main_w=100.0, identified_w=45.0, group_w=0.0, residual_w=55.0
        ),
        system_quality=DataQualityReport(timestamp=T0, overall_score=0.9, channels={}, issues=[]),
        stale_sources=[],
        unresolved_events=[],
    )


def _dev66_facade(tmp_path: Path) -> tuple[Any, Any]:
    """Persisted-snapshot facade with no evidence records (raw pinned view)."""
    facade = _RawPinnedFacade(tmp_path / "dev66.db", clock=lambda: S1_COMPUTED)
    db = facade.db
    _set_active_map(db, version_id="map-1")
    _seed(db, _stored_cells())
    assert db.repos.inference.put_snapshot(_live_snapshot()) is True
    return facade, db


class _RawPinnedFacade(_MappingFacade):
    """Pinned-view facade without the read-layer helpers (tests fallback)."""

    def __init__(self, path: Path, *, clock: Any = None) -> None:
        from wattmosaic_engine.storage.database import Database

        self.db = Database(path)
        self.source = None  # type: ignore[assignment]
        self.versions = ACTIVE
        self._clock = clock or (lambda: S1_COMPUTED)
        self._clock_fn = self._clock
        self._snapshot: Any = None
        self._history: dict[str, Any] = {}
        self._stored_by_id: dict[str, Any] = {}
        self._raw_service: Any = None

    def _matrix_service(self, *, columns: Any = None, rows: Any = None) -> Any:
        if self._raw_service is not None and getattr(self, "_raw_service_frozen", False):
            return self._raw_service
        from wattmosaic_engine.mapping.service import (
            MatrixService,
            SqliteCellSource,
        )

        implausible = self._matrix_implausible_ct(self._matrix_versions())
        service = MatrixService(
            SqliteCellSource(self.db),
            mapping_version_id="map-1",
            versions=self._matrix_versions(),
            clock=self._clock,
            implausible_ct=implausible,
        )
        return service

    def _matrix_versions(self) -> dict[str, Any]:
        return {
            "topology_version_id": ACTIVE.topology_version_id,
            "mapping_version_id": ACTIVE.mapping_version_id,
            "model_set_id": ACTIVE.model_set_id,
        }

    def _v3_snapshot(self) -> Any:
        return self._snapshot

    def _snapshot_by_id(self, snapshot_id: str) -> Any:
        return self._stored_by_id.get(snapshot_id)


class _LivePinnedFacade(_MappingFacade):
    """Pinned-view facade whose helpers behave like the real read layer."""

    def __init__(self, path: Path, *, clock: Any = None) -> None:
        from wattmosaic_engine.storage.database import Database

        self.db = Database(path)
        self.source = None  # type: ignore[assignment]
        self.versions = ACTIVE
        self._clock = clock or (lambda: S1_COMPUTED)
        self._clock_fn = self._clock
        self._snapshot: Any = None
        self._history: dict[str, Any] = {}
        self._stored_by_id: dict[str, Any] = {}
        self._raw_snapshot: Any = None
        self._demoted_override: frozenset[tuple[str, str]] = frozenset()

    def _matrix_service(self, *, columns: Any = None, rows: Any = None) -> Any:
        from wattmosaic_engine.mapping.service import MatrixService, SqliteCellSource

        return MatrixService(
            SqliteCellSource(self.db),
            mapping_version_id="map-1",
            versions=self._matrix_versions(),
            clock=self._clock,
            implausible_ct=self._matrix_implausible_ct(self._matrix_versions()),
            demoted_subjects=self._demoted_override,
        )



# --------------------------------------------------------------------------- #
# E1: pinned-snapshot drills demote exactly like the live read view.
# --------------------------------------------------------------------------- #


def test_pinned_snapshot_drills_demote_concrete_blockers_like_live(
    tmp_path: Path,
) -> None:
    core, db = _live_core(tmp_path)
    try:
        _set_active_map(db, version_id="map-1")
        _seed(db, _stored_cells())
        assert db.repos.inference.put_snapshot(_live_snapshot()) is True
        _seed_live_records(db)

        # The current view (live read layer) is demoted.
        current = core.snapshot_v3()
        by_id = {e.subject_id: e for e in current.device_estimates}
        for subject, reason in (
            (TOILET, SCENE),
            (VANITY, NEGATIVE),
            (THEATER, NEGATIVE),
            (MASTER_BEDROOM, SHARED_REASON),
            (UPPER_OFFICE, SHARED_REASON),
            (STRIP, SCENE),
            (HUMIDIFIER, SHARED_REASON),
        ):
            assert by_id[subject].point_w is None, subject
            assert by_id[subject].status == EstimateStatus.UNKNOWN, subject
            assert by_id[subject].unavailable_reason == reason, subject
        assert by_id[PLUG_ROW].point_w == pytest.approx(0.0)
        assert by_id[PLUG_ROW].status == EstimateStatus.MEASURED

        # Pinned S1 reader drills must demote too, never keep the stale watts.
        for reader_id, names, measured in (
            (CT1, (TOILET, VANITY, THEATER), 58.348),
            (CT3, (MASTER_BEDROOM, UPPER_OFFICE), 16.778),
            (CT2, (STRIP,), 9.271),
            (HUMIDIFIER_READER, (HUMIDIFIER,), 4.123),
        ):
            reader = core.matrix_reader_detail(reader_id, snapshot_id=S1_ID)
            assert reader.generated_at == T0, reader_id
            assert reader.measured_w == pytest.approx(measured), reader_id
            assert reader.known_contrib_w in (None, 0.0), reader_id
            assert reader.known_contributions == [], reader_id
            assert reader.residual_w == pytest.approx(measured), reader_id
            assert reader.unknown_w is None, reader_id
            for name in names:
                assert all(
                    c["row_id"] != name for c in reader.known_contributions
                ), (reader_id, name)

        # Row and cell drills for each demoted subject are honest UNKNOWN.
        for subject, reader_id in (
            (TOILET, CT1),
            (VANITY, CT1),
            (THEATER, CT1),
            (MASTER_BEDROOM, CT3),
            (UPPER_OFFICE, CT3),
            (STRIP, CT2),
            (HUMIDIFIER, HUMIDIFIER_READER),
        ):
            row = core.matrix_row_detail(subject, snapshot_id=S1_ID)
            cell = core.matrix_cell_detail(subject, reader_id, snapshot_id=S1_ID).cell
            for rendered in (*row.cells, cell):
                if rendered.row_kind != "device":
                    continue
                assert rendered.power.estimated_power_w is None, subject
                assert rendered.power.measurement_status == EstimateStatus.UNKNOWN, subject
                assert rendered.identifiability == IdentifiabilityStatus.INSUFFICIENT_EVIDENCE, subject

        # The measured plug stays measured with its own zero/0.1 W.
        plug_reader = core.matrix_reader_detail(PLUG_READER, snapshot_id=S1_ID)
        assert plug_reader.known_contrib_w == pytest.approx(0.0)
        assert plug_reader.measured_w == pytest.approx(0.1)
        assert plug_reader.residual_w == pytest.approx(0.1)
        assert len(plug_reader.known_contributions) == 1
        plug_cell = core.matrix_cell_detail(
            PLUG_ROW, PLUG_READER, snapshot_id=S1_ID, row_kind="device"
        ).cell
        assert plug_cell.power.estimated_power_w == pytest.approx(0.0)
        assert plug_cell.power.measurement_status == EstimateStatus.MEASURED

        # Persisted snapshot row and stored cells are never mutated.
        stored = db.repos.inference.snapshot_by_id(S1_ID)
        assert stored is not None
        persisted = {e["subject_id"]: e for e in stored["payload"]["device_estimates"]}
        assert persisted[TOILET]["point_w"] == pytest.approx(9.743)
        assert persisted[TOILET]["status"] == "estimated"
        assert persisted[PLUG_ROW]["point_w"] == pytest.approx(0.0)
        raw_rows = db.repos.mapping.bulk_cells({"row_id": TOILET, "reader_id": CT1})
        assert raw_rows
        for row in raw_rows:
            payload = json.loads(row["cell_json"]) if "cell_json" in row else row
            power = payload.get("power") or {}
            if "estimated_power_w" in power:
                assert power["estimated_power_w"] == pytest.approx(9.743)
    finally:
        db.close()


def test_at_historical_view_stays_raw_and_ignores_demotion(tmp_path: Path) -> None:
    core, db = _live_core(tmp_path)
    try:
        _set_active_map(db, version_id="map-1")
        _seed(db, _stored_cells())
        assert db.repos.inference.put_snapshot(_live_snapshot()) is True
        _seed_live_records(db)

        historical = core.matrix_payload({"at": T0.isoformat()})
        cells = {(c.row_id, c.reader_id): c for c in historical.cells}
        assert cells[(TOILET, CT1)].power.estimated_power_w == pytest.approx(9.743)
        assert cells[(VANITY, CT1)].power.estimated_power_w == pytest.approx(80.932)
        assert cells[(STRIP, CT2)].power.estimated_power_w == pytest.approx(0.0)
        assert cells[(PLUG_ROW, PLUG_READER)].power.estimated_power_w == pytest.approx(0.0)
        # The at= view is cell-only: no snapshot folded, raw stored totals.
        assert historical.reader_totals[CT1].known_contrib_w == pytest.approx(
            9.743 + 80.932 + 9.8995
        )
        assert historical.snapshot_id is None
    finally:
        db.close()


def test_generic_newer_record_does_not_demote_pinned_snapshot(tmp_path: Path) -> None:
    core, db = _live_core(tmp_path)
    try:
        _set_active_map(db, version_id="map-1")
        _seed(db, _stored_cells())
        assert db.repos.inference.put_snapshot(_live_snapshot()) is True
        # A newer GENERIC row (no concrete reason, not a scene) must not demote.
        _put(
            db,
            1,
            [_unknown(TOILET, reason=None)],
            group_id="grp-dev66-generic",
            status=EventGroupStatus.PROVISIONAL,
            created_at=T0 + timedelta(hours=5),
        )
        reader = core.matrix_reader_detail(CT1, snapshot_id=S1_ID)
        assert reader.known_contrib_w == pytest.approx(9.743 + 80.932 + 9.8995)
        row = core.matrix_row_detail(TOILET, snapshot_id=S1_ID)
        assert next(c for c in row.cells if c.row_kind == "device").power.estimated_power_w == pytest.approx(
            9.743
        )
        # Current view agrees: the numeric stays live too.
        snap = {e.subject_id: e for e in core.snapshot_v3().device_estimates}
        assert snap[TOILET].point_w == pytest.approx(9.743)
    finally:
        db.close()


def test_missing_read_layer_helpers_or_failing_evidence_falls_back_safely(
    tmp_path: Path,
) -> None:
    s1, s2 = _snapshot_pair()
    plug_cell = _cell(
        PLUG_ROW,
        PLUG_READER,
        power_w=0.1,
        status=EstimateStatus.MEASURED,
        versions=ACTIVE,
    )
    # Dev.58 test double: no _demote_numeric_over_newest_concrete /
    # _estimate_read_state -> old raw behaviour, no crash.
    facade = _MappingFacade([_toilet_stored_cell(), plug_cell])
    facade._snapshot = s1
    facade._stored_by_id = {S1_ID: s1, S2_ID: s2}
    assert facade.matrix_payload().snapshot_id == S1_ID
    facade._snapshot = s2
    assert facade.matrix_payload().snapshot_id == S2_ID
    reader = facade.matrix_reader_detail(LIGHTS_READER, snapshot_id=S1_ID)
    assert reader.known_contrib_w == pytest.approx(6.887500000000003)
    assert facade.matrix_row_detail(TOILET_ROW, snapshot_id=S1_ID).generated_at == (
        s1.computed_at
    )

    # Real core whose evidence repository raises: pinned drill degrades to the
    # raw persisted snapshot without crashing.
    core, db = _live_core(tmp_path / "failing")
    try:
        _set_active_map(db, version_id="map-1")
        _seed(db, _stored_cells())
        assert db.repos.inference.put_snapshot(_live_snapshot()) is True

        def _boom(*_args: Any, **_kwargs: Any) -> Any:
            raise RuntimeError("corrupt evidence read")

        # Replace both the bulk helper and the per-subject reader.
        evidence = db.repos.evidence
        original_records = evidence.device_records_from_v3
        original_bulk = getattr(evidence, "subject_entries_newest_first", None)
        evidence.device_records_from_v3 = _boom  # type: ignore[method-assign]
        if original_bulk is not None:
            evidence.subject_entries_newest_first = _boom  # type: ignore[attr-defined]
        try:
            reader = core.matrix_reader_detail(CT1, snapshot_id=S1_ID)
            assert reader.known_contrib_w == pytest.approx(9.743 + 80.932 + 9.8995)
        finally:
            evidence.device_records_from_v3 = original_records  # type: ignore[method-assign]
            if original_bulk is not None:
                evidence.subject_entries_newest_first = original_bulk  # type: ignore[attr-defined]
    finally:
        db.close()


def test_pinned_view_with_demoted_snapshot_remains_stable_and_isolated(
    tmp_path: Path,
) -> None:
    """S1 and S2 pinned independently; bogus/absent id falls back to current."""
    s1, s2 = _snapshot_pair()
    plug_cell = _cell(
        PLUG_ROW,
        PLUG_READER,
        power_w=0.1,
        status=EstimateStatus.MEASURED,
        versions=ACTIVE,
    )
    facade = _MappingFacade([_toilet_stored_cell(), plug_cell])
    facade._snapshot = s1
    facade._stored_by_id = {S1_ID: s1, S2_ID: s2}

    grid = facade.matrix_payload()
    assert grid.snapshot_id == S1_ID
    s1_reader = facade.matrix_reader_detail(LIGHTS_READER, snapshot_id=S1_ID)
    assert s1_reader.known_contrib_w == pytest.approx(6.887500000000003)

    # Publish S2 and pin each independently.
    facade._snapshot = s2
    current = facade.matrix_payload()
    assert current.snapshot_id == S2_ID
    s1_again = facade.matrix_reader_detail(LIGHTS_READER, snapshot_id=S1_ID)
    assert s1_again.known_contrib_w == pytest.approx(s1_reader.known_contrib_w)
    assert s1_again.generated_at == s1.computed_at
    s2_reader = facade.matrix_reader_detail(LIGHTS_READER, snapshot_id=S2_ID)
    assert s2_reader.generated_at == s2.computed_at

    # Bogus and absent ids fall back to the current view, never 500.
    bogus = facade.matrix_reader_detail(LIGHTS_READER, snapshot_id="snap-bogus")
    absent = facade.matrix_reader_detail(LIGHTS_READER, snapshot_id="")
    assert bogus.generated_at == current.generated_at
    assert absent.generated_at == current.generated_at
    assert facade.matrix_row_detail(TOILET_ROW, snapshot_id="snap-bogus").generated_at == (
        current.generated_at
    )
    assert facade.matrix_cell_detail(
        TOILET_ROW, LIGHTS_READER, snapshot_id="snap-bogus"
    ).cell.power.estimated_power_w == pytest.approx(6.887500000000003)


# --------------------------------------------------------------------------- #
# E1d: row_detail mapping_history neutralised for demoted/off-tree rows only.
# --------------------------------------------------------------------------- #


def test_row_detail_history_neutralises_demoted_and_offtree_rows_only(
    tmp_path: Path,
) -> None:
    core, db = _live_core(tmp_path)
    try:
        _set_active_map(db, version_id="map-1")
        _seed(db, _stored_cells())
        assert db.repos.inference.put_snapshot(_live_snapshot()) is True
        _seed_live_records(db)

        # Demoted row: history point neutralised, mapping status/time kept.
        demoted = core.matrix_row_detail(TOILET, snapshot_id=S1_ID)
        assert demoted.mapping_history
        for entry in demoted.mapping_history:
            assert entry["estimated_power_w"] is None
            assert entry["mapping_status"] == "confirmed"
            assert entry["updated_at"]

        # Measured plug row: history point stays as stored.
        plug = core.matrix_row_detail(PLUG_ROW, snapshot_id=S1_ID)
        assert plug.mapping_history
        assert all(
            entry["estimated_power_w"] == pytest.approx(0.0)
            for entry in plug.mapping_history
        )

        # cell_detail history stays raw for the demoted row.
        cell = core.matrix_cell_detail(TOILET, CT1, snapshot_id=S1_ID)
        assert [entry.power.estimated_power_w for entry in cell.mapping_history] == [
            pytest.approx(9.743)
        ]
    finally:
        db.close()


def test_row_detail_history_neutralises_off_tree_row_only() -> None:
    from tests.unit.test_matrix_numeric_dev46 import _Source

    placed = "dev_placed"
    off = "dev_off"
    cells = [
        _dev46_cell(placed, LIGHTS_READER, power_w=12.0),
        _dev46_cell(off, LIGHTS_READER, power_w=60.0),
    ]
    service = __import__(
        "wattmosaic_engine.mapping.service", fromlist=["MatrixService"]
    ).MatrixService(
        _Source(cells),
        versions=ACTIVE,
        placed_device_ids=frozenset({placed}),
        clock=lambda: S1_COMPUTED,
    )
    off_row = service.row_detail(off, snapshot=None)
    assert off_row.mapping_history
    assert all(
        entry["estimated_power_w"] is None for entry in off_row.mapping_history
    )
    placed_row = service.row_detail(placed, snapshot=None)
    assert [entry["estimated_power_w"] for entry in placed_row.mapping_history] == [
        pytest.approx(12.0)
    ]


# --------------------------------------------------------------------------- #
# E2/E3: /snapshot placeholder reason parity + display_name parity.
# --------------------------------------------------------------------------- #


def _snapshot_placeholder(
    subject_id: str, reason: str | None, *, display_name: str | None = None
) -> DeviceEstimate:
    from wattmosaic_engine.contracts import VersionTriple

    return DeviceEstimate(
        subject_kind="device",
        subject_id=subject_id,
        display_name=display_name,
        point_w=None,
        bounds=Bounds(lower_w=0.0, upper_w=None, basis="non_negativity"),
        status=EstimateStatus.UNKNOWN,
        identifiability=IdentifiabilityStatus.INSUFFICIENT_EVIDENCE,
        method=InferenceMethod.NONE,
        confidence=ConfidenceVectorV3(),
        source_reader_ids=[],
        evidence_refs=[],
        versions=VersionTriple(
            topology_version_id=ACTIVE.topology_version_id,
            mapping_version_id=ACTIVE.mapping_version_id,
            model_set_id=ACTIVE.model_set_id,
        ),
        updated_at=T0,
        unavailable_reason=reason,
    )


def _put_scene_record(
    db: Any,
    subject_id: str,
    *,
    reason: str | None,
    group_id: str,
    revision: int = 1,
    created_at: datetime | None = None,
) -> None:
    """Persist a multi-light scene record whose reported row is ``subject_id``.

    The newest entry for ``subject_id`` is the scene member; the strip sibling
    carries the scene's single negative reading so the stored result is a
    genuine multi-behavioural scene (two distinct HA-event members or two
    subjects on one shared reader).
    """
    from tests.unit.test_devices_scene_placeholder_dev62 import (
        _scene_unknown_members,
    )
    from tests.unit.test_off_transition_identified_dev39 import _group, _record

    repo = db.repos.evidence
    repo.put_group_revision(_group(group_id, revision, EventGroupStatus.CONFIRMED))
    record = _record(
        revision,
        group_id=group_id,
        estimates=_scene_unknown_members((subject_id, STRIP), reason=reason),
        created_at=created_at,
    )
    repo.put_record(record)


def _put_plain_record(
    db: Any,
    subject_id: str,
    *,
    reason: str | None,
    group_id: str,
    revision: int = 1,
    created_at: datetime | None = None,
) -> None:
    from tests.unit.test_off_transition_identified_dev39 import _group, _record
    from tests.unit.test_scene_off_transition_dev40 import _unknown_member

    repo = db.repos.evidence
    repo.put_group_revision(_group(group_id, revision, EventGroupStatus.CONFIRMED))
    repo.put_record(
        _record(
            revision,
            group_id=group_id,
            estimates=[_unknown_member(subject_id, reason=reason)],
            created_at=created_at,
        )
    )


def test_snapshot_rows_normalise_placeholder_reasons_like_devices_and_name_all(
    tmp_path: Path,
) -> None:
    core, db = _core(
        tmp_path,
        subjects={
            STAIRS: "Stairs Lower Pot Lights",
            TOILET: "Master Ensuite Bathroom Toilet Pot Lights",
            VANITY: "Master Ensuite Bathroom Vanity Lights",
            MASTER_BEDROOM: "Master Bedroom Lights",
            UPPER_OFFICE: "Upper Office Pot Lights",
        },
        snapshot_estimates=[
            _snapshot_placeholder(STAIRS, SHARED_REASON),
            _snapshot_placeholder(TOILET, SHARED_REASON),
            _snapshot_placeholder(VANITY, "negative_transition_published_as_unknown"),
            _snapshot_placeholder(MASTER_BEDROOM, SHARED_REASON),
            _snapshot_placeholder(UPPER_OFFICE, None, display_name="Upper Office Pot Lights"),
        ],
    )
    try:
        newer = T0 + timedelta(hours=1)
        # Scene + shared -> multi_light_scene (stairs, toilet).
        _put_scene_record(
            db, STAIRS, reason=SHARED_REASON, group_id="grp-dev66-stairs", created_at=newer
        )
        _put_scene_record(
            db, TOILET, reason=SHARED_REASON, group_id="grp-dev66-toilet-scene", created_at=newer
        )
        # Scene + negative_estimate keeps negative_estimate (vanity).
        _put_scene_record(
            db, VANITY, reason=NEGATIVE, group_id="grp-dev66-vanity-scene", created_at=newer
        )
        # Plain shared (non-scene) stays shared_ct_mapping_unconfirmed.
        _put_plain_record(
            db, MASTER_BEDROOM, reason=SHARED_REASON, group_id="grp-dev66-master", created_at=newer
        )

        snap = core.snapshot_v3()
        by_id = {e.subject_id: e for e in snap.device_estimates}
        assert by_id[STAIRS].unavailable_reason == SCENE
        assert by_id[TOILET].unavailable_reason == SCENE
        assert by_id[VANITY].unavailable_reason == NEGATIVE
        assert by_id[MASTER_BEDROOM].unavailable_reason == SHARED_REASON
        # Display name parity: every snapshot row carries the device label.
        assert by_id[STAIRS].display_name == "Stairs Lower Pot Lights"
        assert by_id[UPPER_OFFICE].display_name == "Upper Office Pot Lights"
        for row in snap.device_estimates:
            assert row.display_name, row.subject_id
        # /devices agrees with the snapshot reasons and names.
        listed = {row.subject_id: row for row in core.devices_v3()}
        for subject in (STAIRS, TOILET, VANITY, MASTER_BEDROOM):
            assert listed[subject].unavailable_reason == by_id[subject].unavailable_reason
            assert listed[subject].display_name == by_id[subject].display_name
    finally:
        db.close()


def test_snapshot_display_names_fill_unnamed_rows_and_keep_absent_table_safe(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    core, db = _core(
        tmp_path,
        subjects={TOILET: "Master Ensuite Bathroom Toilet Pot Lights"},
        snapshot_estimates=[_snapshot_placeholder(TOILET, NEGATIVE)],
    )
    try:
        snap = core.snapshot_v3()
        row = next(e for e in snap.device_estimates if e.subject_id == TOILET)
        assert row.display_name == "Master Ensuite Bathroom Toilet Pot Lights"
        # Published snapshot object was never mutated.
        assert core._v3_snapshot().device_estimates[0].display_name is None

        # Absent entity table degrades to no names, never a crash.
        original = db.repos.entities

        class _NoDevices:
            def __getattr__(self, name: str) -> Any:
                raise AssertionError(f"unexpected attribute {name}")

        monkeypatch.setattr(db.repos, "entities", _NoDevices(), raising=False)
        try:
            snap2 = core.snapshot_v3()
            row2 = next(e for e in snap2.device_estimates if e.subject_id == TOILET)
            assert row2.display_name is None
        finally:
            monkeypatch.setattr(db.repos, "entities", original, raising=False)
    finally:
        db.close()


def test_snapshot_reconciliation_after_demotion_closes_with_remaining_plug(
    tmp_path: Path,
) -> None:
    core, db = _live_core(tmp_path)
    try:
        _set_active_map(db, version_id="map-1")
        _seed(db, _stored_cells())
        assert db.repos.inference.put_snapshot(_live_snapshot()) is True
        _seed_live_records(db)

        snap = core.snapshot_v3()
        rec = snap.reconciliation
        # Only the remaining measured plug (0.0 W) contributes to identified_w.
        assert rec.identified_w == pytest.approx(0.0)
        assert rec.unknown_w is None
        assert rec.balance_error_w is None
        assert rec.residual_w == pytest.approx(
            rec.main_w - rec.identified_w - (rec.group_w or 0.0)
        )
        # The pinned view's physical total still reflects the demoted rows.
        pinned = core.matrix_reader_detail(CT1, snapshot_id=S1_ID)
        assert pinned.known_contrib_w in (None, 0.0)
    finally:
        db.close()
