"""dev.68 item 449: the placed closet row is demoted in the grid and present on /snapshot.

Live dev.67 shape: a placed load
(``dev_auto_master_bedroom_closet_master_bedroom_closet_main_lights``) has a
confirmed/direct stored matrix cell with no numeric point, a FRESH reader
(``refoss_main_panel_lights_ct1``), a newest stored record carrying the
concrete ``multi_light_scene`` blocker, and is ABSENT from the published
snapshot's ``device_estimates`` (22 rows for 23 placed loads).  Because
``_matrix_demoted_subjects`` was derived only from ``/snapshot`` rows, the
closet cell stayed ``confirmed`` / ``direct`` beside an em-dash estimate, and
``/snapshot`` silently dropped the placed row while ``/devices`` listed it.

Failing-first pins:

* **Grid and drills honest:** the closet cell in the current ``/matrix`` view is
  neutralised exactly like other demoted cells (mapping unknown/unknown/null/
  null, visual unknown, power unknown/null, insufficient evidence, empty
  confidence); the pinned ``?snapshot_id=<grid id>`` cell drill equals the grid
  cell; ``mapping_history`` and ``at=`` stay raw; a stale-reader cell is still
  neutralised by the stale path; the measured plug stays measured; a
  non-demoted provisional cell is untouched; an unplaced row is not demoted by
  its absence; the demotion set is derived from placed subjects whose newest
  stored record is concrete, not only from snapshot rows.
* **``/snapshot`` includes the placed concrete-blocked row:** the read view
  surfaces the closet as an UNKNOWN placeholder with ``multi_light_scene``,
  the display name and the same shape ``/devices`` serves, matching ``/devices``
  row-for-row for that subject, while the persisted snapshot and stored cells
  stay untouched (and a snapshot with no such rows still returns the original
  object).
"""

from __future__ import annotations

import json
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from wattmosaic_engine.contracts import (
    CellVisual,
    EstimateStatus,
    IdentifiabilityStatus,
    MappingStatus,
    Observability,
    PhysicalDevice,
)

from tests.integration.test_matrix_api import _seed, _set_active_map
from tests.unit.test_dev66_pinned_drills_and_snapshot_read_view import (
    CT1,
    CT2,
    CT3,
    HUMIDIFIER,
    HUMIDIFIER_READER,
    MASTER_BEDROOM,
    PLUG_READER,
    PLUG_ROW,
    SCENE,
    STAIRS,
    STRIP,
    THEATER,
    TOILET,
    UPPER_OFFICE,
    VANITY,
    _live_snapshot,
    _seed_live_records,
    _stored_cells,
)
from tests.unit.test_estimate_visibility_dev45 import T0, _core, _edge, _put, _unknown
from tests.unit.test_matrix_numeric_dev46 import ACTIVE, _cell

CLOSET = "dev_auto_master_bedroom_closet_master_bedroom_closet_main_lights"
CLOSET_NAME = "Master Bedroom Closet Light"
UNPLACED = "dev_auto_unplaced_closet_sibling"


def _closet_cell() -> Any:
    """Live dev.67 stored cell: confirmed/direct, mapping present, no point."""
    return _cell(
        CLOSET,
        CT1,
        power_w=None,
        mapping_status=MappingStatus.CONFIRMED,
        observability=Observability.DIRECT,
        visual=CellVisual.UNKNOWN,
        status=EstimateStatus.UNKNOWN,
        ident=IdentifiabilityStatus.INSUFFICIENT_EVIDENCE,
        versions=ACTIVE,
    )


def _closet_core(tmp_path: Path):
    """Live-shaped core: 10 placed subjects (incl. closet), S1 without closet."""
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
        CLOSET: CLOSET_NAME,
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
        _edge(CLOSET, CT1),
    ]
    core, db = _core(tmp_path, subjects=subjects, edges=edges, snapshot_estimates=[])
    core.snapshot_assembler.restore(None)
    # An unplaced linked device (device row + closed HA link, no mapping edge)
    # must never be demoted by absence from the snapshot or by having no record.
    db.repos.entities.upsert_device(
        PhysicalDevice(
            device_id=UNPLACED,
            name="Unplaced Closet Sibling",
            origin="ha_device",
            created_at=T0,
        )
    )
    db.repos.entities.add_entity_link(
        {
            "entity_id": "light.unplaced_closet_sibling",
            "target_kind": "device",
            "target_id": UNPLACED,
            "role": "load_state",
            "valid_from": T0 - timedelta(days=1),
            "declared_by": "user",
        }
    )
    return core, db


def _seed_closet_fixture(core: Any, db: Any) -> None:
    _set_active_map(db, version_id="map-1")
    cells = [*_stored_cells(), _closet_cell()]
    _seed(db, cells)
    assert db.repos.inference.put_snapshot(_live_snapshot()) is True
    _seed_live_records(db)
    # Closet newest stored record: concrete multi_light_scene blocker.
    _put(
        db,
        99,
        [_unknown(CLOSET, reason=SCENE)],
        group_id="grp-dev68-closet",
        created_at=T0 + timedelta(hours=6),
    )


def test_closet_grid_cell_is_neutralised_and_pinned_drill_equals_grid(
    tmp_path: Path,
) -> None:
    core, db = _closet_core(tmp_path)
    try:
        _seed_closet_fixture(core, db)
        grid = core.matrix_payload()
        by_key = {(c.row_id, c.reader_id): c for c in grid.cells}
        assert grid.snapshot_id is not None
        assert (CLOSET, CT1) in by_key
        cell = by_key[(CLOSET, CT1)]
        assert cell.mapping.mapping_status == MappingStatus.UNKNOWN
        assert cell.mapping.observability == Observability.UNKNOWN
        assert cell.mapping.relation_type is None
        assert cell.mapping.mapping_confidence is None
        assert cell.visual == CellVisual.UNKNOWN
        assert cell.power.measurement_status == EstimateStatus.UNKNOWN
        assert cell.power.estimated_power_w is None
        assert cell.identifiability == IdentifiabilityStatus.INSUFFICIENT_EVIDENCE
        assert cell.confidence.model_dump() == {
            k: None for k in cell.confidence.model_dump()
        }
        detail = core.matrix_cell_detail(
            CLOSET, CT1, snapshot_id=str(grid.snapshot_id)
        ).cell
        assert detail == cell
        row = core.matrix_row_detail(CLOSET, snapshot_id=str(grid.snapshot_id))
        row_cell = next(
            c for c in row.cells if c.row_id == CLOSET and c.reader_id == CT1
        )
        assert row_cell == cell
    finally:
        db.close()


def test_closet_is_in_matrix_demoted_subjects_from_placed_concrete_record(
    tmp_path: Path,
) -> None:
    core, db = _closet_core(tmp_path)
    try:
        _seed_closet_fixture(core, db)
        demoted = core._matrix_demoted_subjects()  # noqa: SLF001
        assert ("device", CLOSET) in demoted
        for subject in (TOILET, VANITY, THEATER, STRIP, HUMIDIFIER):
            assert ("device", subject) in demoted, subject
        assert ("device", PLUG_ROW) not in demoted
        assert ("device", STAIRS) not in demoted
        assert ("device", UNPLACED) not in demoted
        # Even without any snapshot rows, the placed concrete record demotes.
        empty = SimpleNamespace(device_estimates=())
        assert ("device", CLOSET) in core._matrix_demoted_subjects(empty)  # noqa: SLF001
    finally:
        db.close()


def test_snapshot_surfaces_placed_concrete_closet_row_and_devices_parity(
    tmp_path: Path,
) -> None:
    core, db = _closet_core(tmp_path)
    try:
        _seed_closet_fixture(core, db)
        snap = core.snapshot_v3()
        by_id = {e.subject_id: e for e in snap.device_estimates}
        assert CLOSET in by_id
        closet = by_id[CLOSET]
        assert closet.point_w is None
        assert closet.status == EstimateStatus.UNKNOWN
        assert closet.unavailable_reason == SCENE
        assert closet.display_name == CLOSET_NAME
        assert closet.identifiability == IdentifiabilityStatus.INSUFFICIENT_EVIDENCE
        assert closet.bounds.lower_w == 0.0 and closet.bounds.upper_w is None
        assert closet.source_reader_ids == []
        assert closet.evidence_refs == []
        assert all(v is None for v in closet.confidence.model_dump().values())
        # /devices matches the snapshot row for the closet and still lists the
        # unplaced linked device honestly (never added to /snapshot).
        devices = {e.subject_id: e for e in core.devices_v3()}
        assert devices[CLOSET] == closet
        assert devices[UNPLACED].unavailable_reason == "unplaced_no_mapping_edge"
        assert UNPLACED not in by_id
        # Counts: 7 demoted numerics + closet = 8 unknown, 1 measured plug.
        statuses = [
            str(getattr(e.status, "value", e.status)) for e in snap.device_estimates
        ]
        assert statuses.count("unknown") == 8
        assert statuses.count("measured") == 1
        # Reconciliation closes with only the measured plug (0.0 W) identified.
        rec = snap.reconciliation
        assert rec.identified_w == pytest.approx(0.0)
        assert rec.unknown_w is None
        assert rec.balance_error_w is None
        assert rec.residual_w == pytest.approx(
            rec.main_w - rec.identified_w - (rec.group_w or 0.0)
        )
        # Persisted snapshot and stored rows are never mutated.
        stored = core._v3_snapshot()  # noqa: SLF001
        assert stored is not None
        assert CLOSET not in {e.subject_id for e in stored.device_estimates}
        raw_rows = db.repos.mapping.bulk_cells({"row_id": CLOSET, "reader_id": CT1})
        assert raw_rows
        blob = json.dumps(raw_rows[0])
        assert '"mapping_status": "confirmed"' in blob or '"mapping_status":"confirmed"' in blob
    finally:
        db.close()


def test_closet_demotion_keeps_plug_provisional_history_and_at_raw(
    tmp_path: Path,
) -> None:
    core, db = _closet_core(tmp_path)
    try:
        _set_active_map(db, version_id="map-1")
        cells = [*_stored_cells(), _closet_cell()]
        cells.append(
            _cell(
                STAIRS,
                CT1,
                power_w=None,
                mapping_status=MappingStatus.PROVISIONAL,
                observability=Observability.UNKNOWN,
                visual=CellVisual.PROVISIONAL,
                status=EstimateStatus.UNKNOWN,
                ident=IdentifiabilityStatus.INSUFFICIENT_EVIDENCE,
                versions=ACTIVE,
            )
        )
        _seed(db, cells)
        assert db.repos.inference.put_snapshot(_live_snapshot()) is True
        _seed_live_records(db)
        _put(
            db,
            99,
            [_unknown(CLOSET, reason=SCENE)],
            group_id="grp-dev68-closet",
            created_at=T0 + timedelta(hours=6),
        )
        grid = core.matrix_payload()
        by_key = {(c.row_id, c.reader_id): c for c in grid.cells}
        # Demoted rows from the snapshot path are still neutralised.
        for subject, reader_id in (
            (TOILET, CT1),
            (VANITY, CT1),
            (THEATER, CT1),
            (STRIP, CT2),
        ):
            c = by_key[(subject, reader_id)]
            assert c.mapping.mapping_status == MappingStatus.UNKNOWN, subject
            assert c.visual == CellVisual.UNKNOWN, subject
        # Measured plug keeps confirmed/direct/measured 0.0.
        plug = by_key[(PLUG_ROW, PLUG_READER)]
        assert plug.mapping.mapping_status == MappingStatus.CONFIRMED
        assert plug.mapping.observability == Observability.DIRECT
        assert plug.power.measurement_status == EstimateStatus.MEASURED
        assert plug.power.estimated_power_w == pytest.approx(0.0)
        # Non-demoted provisional cell stays provisional.
        provisional = by_key[(STAIRS, CT1)]
        assert provisional.mapping.mapping_status == MappingStatus.PROVISIONAL
        assert provisional.visual == CellVisual.PROVISIONAL
        # mapping_history in cell detail stays raw for the demoted closet cell.
        detail = core.matrix_cell_detail(
            CLOSET, CT1, snapshot_id=str(grid.snapshot_id)
        )
        assert detail.mapping_history
        assert [e.mapping.mapping_status for e in detail.mapping_history] == [
            MappingStatus.CONFIRMED
        ]
        # Historical at= stays raw stored evidence.
        historical = core.matrix_payload({"at": T0.isoformat()})
        hist = {(c.row_id, c.reader_id): c for c in historical.cells}
        assert hist[(CLOSET, CT1)].mapping.mapping_status == MappingStatus.CONFIRMED
        assert hist[(TOILET, CT1)].mapping.mapping_status == MappingStatus.CONFIRMED
        assert hist[(TOILET, CT1)].power.estimated_power_w == pytest.approx(9.743)
    finally:
        db.close()


def test_stale_reader_plug_still_neutralised_by_stale_path_not_demotion(
    tmp_path: Path,
) -> None:
    core, db = _closet_core(tmp_path)
    try:
        _set_active_map(db, version_id="map-1")
        _seed(db, [*_stored_cells(), _closet_cell()])
        stale = _live_snapshot().model_copy(
            update={"stale_sources": [f"{PLUG_READER}: stale_sample"]}
        )
        assert db.repos.inference.put_snapshot(stale) is True
        _seed_live_records(db)
        _put(
            db,
            99,
            [_unknown(CLOSET, reason=SCENE)],
            group_id="grp-dev68-closet",
            created_at=T0 + timedelta(hours=6),
        )
        demoted = core._matrix_demoted_subjects()  # noqa: SLF001
        assert ("device", PLUG_ROW) not in demoted
        assert ("device", CLOSET) in demoted
        grid = core.matrix_payload()
        by_key = {(c.row_id, c.reader_id): c for c in grid.cells}
        plug = by_key[(PLUG_ROW, PLUG_READER)]
        assert plug.power.measurement_status == EstimateStatus.UNKNOWN
        assert plug.power.estimated_power_w is None
        closet = by_key[(CLOSET, CT1)]
        assert closet.mapping.mapping_status == MappingStatus.UNKNOWN
        snap = {e.subject_id: e for e in core.snapshot_v3().device_estimates}
        assert snap[PLUG_ROW].unavailable_reason == "stale_reader_measurement"
    finally:
        db.close()


def test_missing_evidence_or_empty_snapshot_rows_degrades_without_crash(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    core, db = _closet_core(tmp_path)
    try:
        _seed_closet_fixture(core, db)
        evidence = db.repos.evidence
        original = evidence.device_records_from_v3
        original_bulk = getattr(evidence, "subject_entries_newest_first", None)

        def _boom(*_args: Any, **_kwargs: Any) -> Any:
            raise RuntimeError("corrupt evidence read")

        evidence.device_records_from_v3 = _boom  # type: ignore[method-assign]
        if original_bulk is not None:
            evidence.subject_entries_newest_first = _boom  # type: ignore[attr-defined]
        try:
            demoted = core._matrix_demoted_subjects()  # noqa: SLF001
            assert isinstance(demoted, frozenset)
            # Evidence is unreadable -> empty demotion set, no crash; the
            # snapshot read view also degrades to its raw rows (no closet).
            assert demoted == frozenset()
            # The read views degrade without crashing and invent no row.
            snap = {e.subject_id: e for e in core.snapshot_v3().device_estimates}
            assert CLOSET not in snap
            detail = core.matrix_cell_detail(CLOSET, CT1)
            assert detail.cell.row_id == CLOSET
            reader = core.matrix_reader_detail(CT1)
            assert reader.reader_id == CT1
        finally:
            evidence.device_records_from_v3 = original  # type: ignore[method-assign]
            if original_bulk is not None:
                evidence.subject_entries_newest_first = original_bulk  # type: ignore[attr-defined]

        # Evidence repository removed entirely -> no crash.
        monkeypatch.setattr(db.repos, "evidence", None, raising=False)
        assert core._matrix_demoted_subjects() == frozenset()  # noqa: SLF001
        assert core.snapshot_v3() is not None
        assert core.matrix_cell_detail(CLOSET, CT1).cell.row_id == CLOSET
    finally:
        db.close()


def test_empty_snapshot_device_estimates_with_placed_concrete_subject(
    tmp_path: Path,
) -> None:
    core, db = _closet_core(tmp_path)
    try:
        _set_active_map(db, version_id="map-1")
        _seed(db, [_closet_cell()])
        empty_snap = _live_snapshot().model_copy(update={"device_estimates": []})
        assert db.repos.inference.put_snapshot(empty_snap) is True
        _put(
            db,
            99,
            [_unknown(CLOSET, reason=SCENE)],
            group_id="grp-dev68-closet",
            created_at=T0 + timedelta(hours=6),
        )
        snap = core.snapshot_v3()
        by_id = {e.subject_id: e for e in snap.device_estimates}
        assert CLOSET in by_id
        assert by_id[CLOSET].unavailable_reason == SCENE
        assert by_id[CLOSET].display_name == CLOSET_NAME
        payload = core.matrix_payload()
        cell = next(
            c for c in payload.cells if c.row_id == CLOSET and c.reader_id == CT1
        )
        assert cell.mapping.mapping_status == MappingStatus.UNKNOWN
    finally:
        db.close()


def test_no_missing_concrete_rows_keeps_snapshot_identity(tmp_path: Path) -> None:
    from wattmosaic_engine.contracts import ReconciliationV3

    core, db = _closet_core(tmp_path)
    try:
        # Published snapshot carrying every placed row with no concrete records:
        # the read view returns the original object unchanged.
        names = {
            TOILET: "Master Ensuite Bathroom Toilet Pot Lights",
            VANITY: "Master Ensuite Bathroom Vanity Lights",
            THEATER: "Basement Theater Pot Lights",
            MASTER_BEDROOM: "Master Bedroom Lights",
            UPPER_OFFICE: "Upper Office Pot Lights",
            STRIP: "Upstairs Hallway Strip Lights",
            HUMIDIFIER: "Main Floor Humidifier Running",
            STAIRS: "Stairs Lower Pot Lights",
            PLUG_ROW: "Plug",
            CLOSET: CLOSET_NAME,
        }
        base = _live_snapshot()
        rows = [
            row.model_copy(update={"display_name": names.get(row.subject_id)})
            for row in base.device_estimates
        ]
        rows.append(
            _unknown(STAIRS, reason=None).model_copy(
                update={"display_name": names[STAIRS]}
            )
        )
        rows.append(
            _unknown(CLOSET, reason=None).model_copy(
                update={"display_name": names[CLOSET]}
            )
        )
        assert {e.subject_id for e in rows} == set(names)
        main_w = 100.0
        identified = float(
            sum(
                e.point_w
                for e in rows
                if e.point_w is not None
                and e.status in (EstimateStatus.ESTIMATED, EstimateStatus.MEASURED)
            )
        )
        snapshot = base.model_copy(
            update={
                "device_estimates": rows,
                "reconciliation": ReconciliationV3(
                    main_w=main_w,
                    identified_w=identified,
                    group_w=0.0,
                    residual_w=main_w - identified,
                ),
            }
        )
        core.snapshot_assembler.restore(snapshot)
        view = core.snapshot_v3()
        assert view is snapshot
    finally:
        db.close()
