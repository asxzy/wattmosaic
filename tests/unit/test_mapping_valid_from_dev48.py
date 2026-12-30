"""dev.48 Engine B: a cell's ``mapping.valid_from`` does not churn on updates.

``materialise_cells`` stamps every recomputed cell with ``valid_from=at``, so
every contribution update made a long-standing mapping look brand new (live
dev.47: 9 cells had ``mapping.valid_from`` after the dev.46 install while the
mapping version was unchanged).  An update whose mapping block is unchanged
keeps the previous ``mapping.valid_from`` / ``valid_until``; a changed mapping
block or a new cell takes the new ``at``.  ``timestamps.updated_at`` still
moves with every write.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from wattmosaic_engine.contracts import (
    CellEvents,
    CellMapping,
    CellPower,
    CellProvenance,
    CellTimestamps,
    CellVisual,
    ConfidenceVectorV3,
    EdgeLifecycleV3,
    EstimateStatus,
    IdentifiabilityStatus,
    MappingCell,
    MappingStatus,
    Observability,
)
from wattmosaic_engine.mapping import MatrixStore, MatrixUpdater

from tests.unit.test_mapping_projection_lifecycle import (
    T0,
    _edge,
    _estimate,
    _operator,
    _result,
)

T1 = T0 + timedelta(hours=1)
T2 = T0 + timedelta(hours=2)
KEY = ("device", "lamp-a", "lights_ct1")


def _apply_at(updater: MatrixUpdater, edges, at: datetime, point: float = 45.0) -> None:
    result = _result([_estimate("lamp-a", point)]).model_copy(
        update={"computed_at": at}
    )
    updater.apply(result, _operator(edges))


def _raw_cell(
    valid_from: datetime,
    *,
    point: float = 10.0,
    status: MappingStatus = MappingStatus.CONFIRMED,
    observability: Observability = Observability.DIRECT,
    valid_until: datetime | None = None,
) -> MappingCell:
    return MappingCell(
        row_kind="device",
        row_id="dev_a",
        reader_id="r1",
        mapping=CellMapping(
            observability=observability,
            relation_type=None,
            mapping_status=status,
            valid_from=valid_from,
            valid_until=valid_until,
        ),
        power=CellPower(
            measurement_status=EstimateStatus.ESTIMATED, estimated_power_w=point
        ),
        identifiability=IdentifiabilityStatus.IDENTIFIABLE,
        event_association=CellEvents(),
        confidence=ConfidenceVectorV3(),
        provenance=CellProvenance(
            topology_version_id="topo-1",
            mapping_version_id="map-1",
            model_version_id="mset-1",
        ),
        timestamps=CellTimestamps(
            first_observed_at=valid_from,
            last_observed_at=valid_from,
            updated_at=valid_from,
        ),
        visual=CellVisual.CONFIRMED_INFERRED,
    )


def test_unchanged_mapping_keeps_valid_from_across_reapply() -> None:
    store = MatrixStore()
    updater = MatrixUpdater(store)
    edges = [_edge("lamp-a", "lights_ct1", EdgeLifecycleV3.CONFIRMED)]
    _apply_at(updater, edges, T0)
    first = store.cell(KEY)
    assert first.mapping.valid_from == T0
    assert first.mapping.mapping_status == MappingStatus.CONFIRMED

    _apply_at(updater, edges, T1, point=60.0)
    second = store.cell(KEY)
    assert second.mapping.valid_from == T0
    assert second.power.estimated_power_w == 60.0

    _apply_at(updater, edges, T2, point=70.0)
    third = store.cell(KEY)
    assert third.mapping.valid_from == T0
    assert third.power.estimated_power_w == 70.0
    history = store.history(KEY)
    assert [c.mapping.valid_from for c in history] == [T0, T0, T0]
    assert [c.timestamps.updated_at for c in history] == [T0, T1, T2]


def test_changed_mapping_status_advances_valid_from() -> None:
    store = MatrixStore()
    updater = MatrixUpdater(store)
    candidate = [_edge("lamp-a", "lights_ct1", EdgeLifecycleV3.CANDIDATE)]
    confirmed = [_edge("lamp-a", "lights_ct1", EdgeLifecycleV3.CONFIRMED)]
    _apply_at(updater, candidate, T0)
    assert store.cell(KEY).mapping.valid_from == T0
    assert store.cell(KEY).mapping.mapping_status != MappingStatus.CONFIRMED

    _apply_at(updater, confirmed, T1)
    after = store.cell(KEY)
    assert after.mapping.mapping_status == MappingStatus.CONFIRMED
    assert after.mapping.valid_from == T1

    # The next unchanged update keeps the new mapping block's start.
    _apply_at(updater, confirmed, T2, point=50.0)
    assert store.cell(KEY).mapping.valid_from == T1


def test_new_cell_gets_the_result_time_as_valid_from() -> None:
    store = MatrixStore()
    updater = MatrixUpdater(store)
    edges = [_edge("lamp-a", "lights_ct1", EdgeLifecycleV3.CONFIRMED)]
    _apply_at(updater, edges, T1)
    assert store.cell(KEY).mapping.valid_from == T1
    assert store.history(KEY)[-1].timestamps.updated_at == T1


def test_retired_lifecycle_behaviour_is_unchanged() -> None:
    store = MatrixStore()
    updater = MatrixUpdater(store)
    confirmed = [_edge("lamp-a", "lights_ct1", EdgeLifecycleV3.CONFIRMED)]
    retired = [_edge("lamp-a", "lights_ct1", EdgeLifecycleV3.RETIRED)]
    _apply_at(updater, confirmed, T0)
    assert store.cell(KEY).mapping.mapping_status == MappingStatus.CONFIRMED
    _apply_at(updater, retired, T1)
    assert KEY not in store._cells
    # The history still carries the live row and the retirement write.
    assert len(store.history(KEY)) >= 1


def test_store_apply_cells_preserves_valid_from_for_unchanged_mapping() -> None:
    store = MatrixStore(clock=lambda: T0)
    cell_key = ("device", "dev_a", "r1")
    store.apply_cells([_raw_cell(T0, valid_until=None)], at=T0)
    assert store.cell(cell_key).mapping.valid_from == T0

    store.apply_cells([_raw_cell(T2, point=25.0)], at=T2)
    current = store.cell(cell_key)
    assert current.mapping.valid_from == T0
    assert current.power.estimated_power_w == 25.0
    # timestamps.updated_at is the real cell update time, never the window.
    assert store.history(cell_key)[-1].timestamps.updated_at == T2
    assert store.history(cell_key)[-1].mapping.valid_from == T0

    # A changed mapping block takes the incoming valid_from.
    store.apply_cells(
        [
            _raw_cell(
                T2 + timedelta(minutes=1),
                point=25.0,
                status=MappingStatus.PROVISIONAL,
                observability=Observability.INFERRED,
            )
        ],
        at=T2 + timedelta(minutes=1),
    )
    changed = store.cell(cell_key)
    assert changed.mapping.mapping_status == MappingStatus.PROVISIONAL
    assert changed.mapping.valid_from == T2 + timedelta(minutes=1)
