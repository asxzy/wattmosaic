"""Item 206 (dev.38): one reader contributes at most one delta per group.

A group's ``reader_deltas`` must never hold two entries for the same
``reader_id``.  Re-delivering the same step keeps one entry; two distinct
unresolved steps of one reader collapse to one justified absence
(``delta_w=None`` / ``completeness="missing"``, HB §18), never two numeric
deltas and never the nearest pick.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from wattmosaic_engine.contracts import (
    HAEvent,
    MeasurementEvent,
    StepClass,
    VersionTriple,
)
from wattmosaic_engine.realtime.grouping import GroupingEngine, form_groups
from wattmosaic_engine.storage.database import Database
from wattmosaic_engine.storage.repositories.evidence import EvidenceRepository

T0 = datetime(2026, 12, 29, 3, 7, 0, tzinfo=UTC)
VERSIONS = VersionTriple(
    topology_version_id="topo-1", mapping_version_id="map-1", model_set_id="mset-1"
)


def _ha(entity: str, at: datetime) -> HAEvent:
    return HAEvent.make(
        entity_id=entity,
        observed_at=at,
        received_at=at,
        from_state="off",
        to_state="on",
        linked=True,
    )


def _step(
    reader: str,
    at: datetime,
    delta_w: float = 50.0,
    *,
    suffix: str = "a",
    sigma_w: float = 2.0,
) -> MeasurementEvent:
    return MeasurementEvent(
        event_id=f"mev-{reader}-{at.strftime('%H%M%S%f')}-{suffix}",
        reader_id=reader,
        delta_w=delta_w,
        sigma_w=sigma_w,
        z_score=9.0,
        step_class=StepClass.SUSTAINED,
        onset_lo=at,
        onset_hi=at + timedelta(seconds=5),
        pre_level_w=100.0,
        post_level_w=100.0 + delta_w,
        quality_score=0.9,
        detected_at=at + timedelta(seconds=20),
    )


@pytest.fixture()
def repo(tmp_path: Any) -> EvidenceRepository:
    return EvidenceRepository(Database(tmp_path / "dev38-dedupe.db"))


def test_form_groups_two_steps_one_reader_yield_one_null_delta() -> None:
    group = form_groups(
        reader_steps=[_step("l1", T0, 10.0), _step("l1", T0 + timedelta(seconds=3), 20.0)],
        versions=VERSIONS,
    )[0]
    deltas = [d for d in group.reader_deltas if d.reader_id == "l1"]
    assert len(deltas) == 1
    assert deltas[0].delta_w is None
    assert deltas[0].completeness == "missing"
    assert "ambiguous_step" in group.grouping_reasons


def test_engine_without_matcher_never_duplicates_a_reader_delta(
    repo: EvidenceRepository,
) -> None:
    engine = GroupingEngine(versions=VERSIONS, repository=repo)
    engine.on_ha_event(_ha("light.kitchen", T0), now=T0)
    engine.on_reader_step(_step("lights_ct2", T0 + timedelta(seconds=2), 5.969), now=T0)
    engine.on_reader_step(
        _step("lights_ct2", T0 + timedelta(seconds=3), -3.417, suffix="b"), now=T0
    )
    groups = engine.groups()
    assert len(groups) == 1
    deltas = [d for d in groups[0].reader_deltas if d.reader_id == "lights_ct2"]
    assert len(deltas) == 1
    assert deltas[0].delta_w is None
    assert deltas[0].completeness == "missing"


def test_idempotent_redelivery_of_same_step_keeps_one_delta(
    repo: EvidenceRepository,
) -> None:
    engine = GroupingEngine(versions=VERSIONS, repository=repo)
    event = _step("hrv", T0, -96.110)
    engine.on_reader_step(event, now=T0)
    engine.on_reader_step(event, now=T0)
    group = engine.groups()[0]
    deltas = [d for d in group.reader_deltas if d.reader_id == "hrv"]
    assert len(deltas) == 1
    assert deltas[0].delta_w == pytest.approx(-96.110)
    assert deltas[0].completeness == "complete"


def test_mixed_multi_reader_group_keeps_each_reader_once_and_numeric(
    repo: EvidenceRepository,
) -> None:
    engine = GroupingEngine(versions=VERSIONS, repository=repo)
    engine.on_ha_event(_ha("switch.mop", T0), now=T0)
    engine.on_reader_step(_step("l1", T0 + timedelta(seconds=1), 78.878), now=T0)
    engine.on_reader_step(_step("main_floor_furnace", T0 + timedelta(seconds=2), -349.478), now=T0)
    engine.on_reader_step(_step("upper_floor_furnace", T0 + timedelta(seconds=3), -72.157), now=T0)
    group = engine.groups()[0]
    ids = [d.reader_id for d in group.reader_deltas]
    assert len(ids) == len(set(ids)) == 3
    assert {d.reader_id: d.delta_w for d in group.reader_deltas} == {
        "l1": pytest.approx(78.878),
        "main_floor_furnace": pytest.approx(-349.478),
        "upper_floor_furnace": pytest.approx(-72.157),
    }
