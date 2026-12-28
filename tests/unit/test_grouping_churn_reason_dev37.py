"""dev.37 (items 183, 184): persist the churn close reason and read legacy rows honestly.

* A churn-only HA group with a numeric reader delta closes UNRESOLVED with
  ``no_behavioural_state_change`` recorded in the stored row, on tick(), on a
  version-promotion rebind(), and on the immediate ``on_reader_step`` close.
  Reloading the database and reading the Debug events API both show the
  persisted reason.
* Every one of those close paths also delivers the closed group to inference,
  so the newest record is ``window_closed`` / ``unresolved`` matching the
  group's revision (never lagging at ``provisional``).
* Legacy stored CONFIRMED churn-only rows are presented at read time as
  ``unresolved`` with the reason appended, without rewriting the stored row;
  reader-only and behavioural CONFIRMED groups stay confirmed, and a missing
  HA row cannot prove churn so its group keeps its stored status.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from wattmosaic_engine.config.settings import EngineConfig
from wattmosaic_engine.contracts import (
    EventGroup,
    EventGroupStatus,
    EvidenceRef,
    HAEvent,
    MeasurementEvent,
    ReaderDelta,
    StepClass,
    SubEvent,
    SubEventKind,
    VersionTriple,
)
from wattmosaic_engine.main import EngineCore
from wattmosaic_engine.realtime.grouping import (
    NO_BEHAVIOURAL_CHANGE_REASON,
    GroupConfig,
    GroupingEngine,
    build_ha_sub_event,
)
from wattmosaic_engine.storage.database import Database

from tests.support.hb17_seed import hb17_seed
from tools.simulator import build_hb17

T0 = datetime(2026, 12, 28, 16, 51, 34, tzinfo=UTC)
H0 = datetime(2026, 12, 28, 19, 24, 0, tzinfo=UTC)
VT = VersionTriple(
    topology_version_id="topo-legacy",
    mapping_version_id="map-legacy",
    model_set_id="mset-legacy",
)


def _step(
    reader: str,
    at: datetime,
    delta_w: float = 80.19,
    *,
    span_s: float = 20.0,
) -> MeasurementEvent:
    return MeasurementEvent(
        event_id=f"mev-{reader}-{at.strftime('%H%M%S%f')}",
        reader_id=reader,
        delta_w=delta_w,
        sigma_w=1.0,
        z_score=8.0,
        step_class=StepClass.SUSTAINED,
        onset_lo=at,
        onset_hi=at + timedelta(seconds=span_s),
        pre_level_w=100.0,
        post_level_w=100.0 + delta_w,
        quality_score=0.9,
        detected_at=at + timedelta(seconds=40),
    )


def _churn_event(
    entity: str,
    at: datetime,
    *,
    from_state: str = "unavailable",
    to_state: str = "unavailable",
    attrs: dict[str, Any] | None = None,
) -> HAEvent:
    return HAEvent.make(
        entity_id=entity,
        observed_at=at,
        received_at=at,
        from_state=from_state,
        to_state=to_state,
        attributes_delta=attrs or {},
        linked=False,
    )


def _behavioural_event(entity: str, at: datetime) -> HAEvent:
    return HAEvent.make(
        entity_id=entity,
        observed_at=at,
        received_at=at,
        from_state="off",
        to_state="on",
        linked=False,
    )


def _drain(core: Any) -> list[Any]:
    published = []
    while True:
        group = core.groups_ready.get_nowait()
        if group is None:
            break
        bundle = core._build_input_bundle(group)  # noqa: SLF001 - the audited path
        if bundle is None:
            continue
        result = core._run_infer_group(bundle)  # noqa: SLF001
        core._publish_group_result(bundle["group"], result, bundle)  # noqa: SLF001
        published.append(result)
    return published


def _runtime_core(
    path: Path,
    devices: dict[str, str] | None = None,
    *,
    group_config: GroupConfig | None = None,
) -> tuple[EngineCore, list[datetime]]:
    observation = build_hb17(17, minutes=2).observation_view()
    now = [T0]
    db = Database(path)
    core = EngineCore(
        EngineConfig(database_path=str(path), ha_token="x"), db, clock=lambda: now[0]
    )
    core._wire_v3_services()  # noqa: SLF001 - test wiring mirrors _hb17_core
    core.rebind_version_service(hb17_seed(observation, devices=devices)(core))
    triple = core.version_service.current()
    core.grouping_engine = GroupingEngine(
        versions=triple,
        repository=db.repos.evidence,
        topology=core.version_service.topology_view(triple.topology_version_id),
        ring=core.candidate_ring,
        persist_ha_event=core._persist_ha_event,  # noqa: SLF001
        on_ready=core.on_group_ready,
        on_revised=core.on_group_ready,
        on_ha_group=core.on_ha_group,
        config=group_config or GroupConfig(),
    )
    return core, now


def _read_core(path: Path) -> EngineCore:
    """A fresh read-side core on a closed database (proves on-disk state)."""
    return EngineCore(
        EngineConfig(database_path=str(path), ha_token="x"),
        Database(path),
        clock=lambda: T0,
    )


def _shutdown(core: EngineCore) -> None:
    background = getattr(core, "background_executor", None)
    if background is not None:
        background.shutdown(wait=True)
    inference = getattr(core, "inference_executor", None)
    if inference is not None:
        inference.shutdown(wait=True)
    core.db.close()


def _newest_record(core: EngineCore, group_id: str) -> Any:
    records = core.db.repos.evidence.records_for_group(group_id)
    assert records, "the closed group must have an interpretation record"
    return records[-1]


def _assert_events_read_persist_reason(core: EngineCore, group_id: str, revision: int) -> None:
    summary = next(row for row in core.v3_events() if row["group_id"] == group_id)
    assert summary["status"] == "unresolved"
    assert NO_BEHAVIOURAL_CHANGE_REASON in summary["grouping_reasons"]
    detail = core.v3_event(group_id)
    assert detail is not None
    assert detail["status"] == "unresolved"
    assert detail["group_revision"] == revision
    assert NO_BEHAVIOURAL_CHANGE_REASON in detail["latest_group"]["grouping_reasons"]


# --------------------------------------------------------------------------- #
# Fresh churn-only closes: tick(), rebind(), immediate on_reader_step.
# --------------------------------------------------------------------------- #


def test_tick_churn_close_persists_reason_across_reload_and_events_reads(
    tmp_path: Path,
) -> None:
    path = tmp_path / "tick.db"
    core, now = _runtime_core(path, {"lamp": "ct_a"})
    try:
        event = _churn_event(
            "climate.main_garage",
            T0,
            from_state="heat",
            to_state="heat",
            attrs={"current_temperature": 15.0},
        )
        asyncio.run(core.on_ha_event(event))
        core.grouping_engine.on_reader_step(
            _step("ct_a", T0 - timedelta(seconds=10), 45.0),
            now=T0,
            evidence_id="evd-churn-tick",
        )
        group = core.grouping_engine.groups()[0]
        _drain(core)  # publish the open revision first
        assert group.status in (EventGroupStatus.MATCHING, EventGroupStatus.PROVISIONAL)

        now[0] = T0 + timedelta(minutes=5)
        changed = core.tick_groups(now[0])
        closed = [g for g in changed if g.group_id == group.group_id]
        assert len(closed) == 1
        assert closed[0].status == EventGroupStatus.UNRESOLVED
        assert NO_BEHAVIOURAL_CHANGE_REASON in closed[0].grouping_reasons

        published = _drain(core)
        assert len(published) == 1
        assert published[0].status == EventGroupStatus.UNRESOLVED

        stored = core.db.repos.evidence.latest_group(group.group_id)
        assert stored is not None
        assert stored.status == EventGroupStatus.UNRESOLVED
        assert NO_BEHAVIOURAL_CHANGE_REASON in stored.grouping_reasons

        newest = _newest_record(core, group.group_id)
        assert newest.reason == "window_closed"
        assert newest.result.status == EventGroupStatus.UNRESOLVED
        assert newest.result.event_group_revision == stored.revision

        _assert_events_read_persist_reason(core, group.group_id, stored.revision)
    finally:
        _shutdown(core)

    db = Database(path)
    try:
        reloaded = db.repos.evidence.latest_group(group.group_id)
        assert reloaded is not None
        assert reloaded.status == EventGroupStatus.UNRESOLVED
        assert NO_BEHAVIOURAL_CHANGE_REASON in reloaded.grouping_reasons
    finally:
        db.close()

    fresh = _read_core(path)
    try:
        _assert_events_read_persist_reason(fresh, group.group_id, stored.revision)
    finally:
        fresh.db.close()


def test_rebind_churn_close_persists_reason_and_delivers_unresolved_record(
    tmp_path: Path,
) -> None:
    path = tmp_path / "rebind.db"
    core, now = _runtime_core(path, {"lamp": "ct_a"})
    try:
        asyncio.run(
            core.on_ha_event(
                _churn_event(
                    "automation.main_floor_hrv_socket_sync",
                    T0,
                    from_state="on",
                    to_state="on",
                    attrs={"last_triggered": "x"},
                )
            )
        )
        core.grouping_engine.on_reader_step(
            _step("ct_a", T0 - timedelta(seconds=10), 45.0),
            now=T0,
            evidence_id="evd-churn-rebind",
        )
        group = core.grouping_engine.groups()[0]
        _drain(core)  # publish the open revision first

        old_versions = core.grouping_engine.versions
        new_versions = old_versions.model_copy(update={"model_set_id": "mset-next"})
        topology = core.version_service.topology_view(old_versions.topology_version_id)
        closed = core.grouping_engine.rebind(
            new_versions, topology, now=T0 + timedelta(seconds=30)
        )
        assert [g.group_id for g in closed] == [group.group_id]
        assert closed[0].status == EventGroupStatus.UNRESOLVED
        assert NO_BEHAVIOURAL_CHANGE_REASON in closed[0].grouping_reasons
        # The close callback delivered the closed revision to the ready queue.
        assert len(core.groups_ready) == 1

        published = _drain(core)
        assert len(published) == 1
        assert published[0].status == EventGroupStatus.UNRESOLVED

        stored = core.db.repos.evidence.latest_group(group.group_id)
        assert stored is not None
        assert stored.status == EventGroupStatus.UNRESOLVED
        assert NO_BEHAVIOURAL_CHANGE_REASON in stored.grouping_reasons
        newest = _newest_record(core, group.group_id)
        assert newest.reason == "window_closed"
        assert newest.result.status == EventGroupStatus.UNRESOLVED
        assert newest.result.event_group_revision == stored.revision

        _assert_events_read_persist_reason(core, group.group_id, stored.revision)

        # No duplicate close delivery on the next tick.
        now[0] = T0 + timedelta(minutes=5)
        assert core.tick_groups(now[0]) == []
        assert len(core.groups_ready) == 0
    finally:
        _shutdown(core)

    db = Database(path)
    try:
        reloaded = db.repos.evidence.latest_group(group.group_id)
        assert reloaded is not None
        assert reloaded.status == EventGroupStatus.UNRESOLVED
        assert NO_BEHAVIOURAL_CHANGE_REASON in reloaded.grouping_reasons
    finally:
        db.close()


def test_on_reader_step_immediate_churn_close_persists_reason_and_delivers_record(
    tmp_path: Path,
) -> None:
    path = tmp_path / "immediate.db"
    core, now = _runtime_core(
        path, {"lamp": "ct_a"}, group_config=GroupConfig(quiet_s=0.0)
    )
    try:
        ha_at = T0 - timedelta(seconds=20)
        asyncio.run(
            core.on_ha_event(
                _churn_event(
                    "button.upper_deck_hot_tub_my_spa_reconnect",
                    ha_at,
                    from_state="unavailable",
                    to_state="unavailable",
                )
            )
        )
        first = core.grouping_engine.groups()[0]
        assert first.status == EventGroupStatus.DETECTED
        _drain(core)  # detected formation record

        end_at = T0 + timedelta(seconds=30)
        now[0] = end_at
        closed = core.grouping_engine.on_reader_step(
            _step("ct_a", ha_at, 45.0),
            now=end_at,
            evidence_id="evd-churn-immediate",
        )
        assert closed.status == EventGroupStatus.UNRESOLVED
        assert closed.revision > first.revision
        assert NO_BEHAVIOURAL_CHANGE_REASON in closed.grouping_reasons
        assert len(core.groups_ready) == 1

        published = _drain(core)
        assert len(published) == 1
        assert published[0].status == EventGroupStatus.UNRESOLVED

        stored = core.db.repos.evidence.latest_group(first.group_id)
        assert stored is not None
        assert stored.status == EventGroupStatus.UNRESOLVED
        assert stored.revision == closed.revision
        assert NO_BEHAVIOURAL_CHANGE_REASON in stored.grouping_reasons
        records = core.db.repos.evidence.records_for_group(first.group_id)
        assert [
            (r.interpretation_revision, r.reason, r.result.status) for r in records
        ] == [
            (1, "initial", "detected"),
            (2, "window_closed", "unresolved"),
        ]
        assert records[-1].result.event_group_revision == stored.revision

        _assert_events_read_persist_reason(core, first.group_id, stored.revision)
    finally:
        _shutdown(core)

    db = Database(path)
    try:
        reloaded = db.repos.evidence.latest_group(first.group_id)
        assert reloaded is not None
        assert reloaded.status == EventGroupStatus.UNRESOLVED
        assert NO_BEHAVIOURAL_CHANGE_REASON in reloaded.grouping_reasons
    finally:
        db.close()


# --------------------------------------------------------------------------- #
# Legacy stored CONFIRMED churn-only rows: read-time reinterpretation only.
# --------------------------------------------------------------------------- #


def _reader_sub(evidence_id: str, at: datetime) -> SubEvent:
    return SubEvent(
        sub_event_id=f"sub-evd-{evidence_id}",
        kind=SubEventKind.READER_STEP,
        ref=EvidenceRef(kind="event_evidence", id=evidence_id),
        observed_at=at,
        timestamp_uncertainty_s=1.0,
    )


def _delta(reader: str = "ct_a", delta_w: float = 80.19) -> ReaderDelta:
    return ReaderDelta(
        reader_id=reader,
        delta_w=delta_w,
        sigma_w=1.0,
        completeness="complete",
        evidence_ref=EvidenceRef(kind="event_evidence", id="evd-legacy"),
    )


def _group(
    group_id: str,
    *,
    revision: int = 1,
    status: EventGroupStatus = EventGroupStatus.CONFIRMED,
    opened_at: datetime,
    ha_events: list[HAEvent] | None = None,
    missing_ha_ids: list[str] | None = None,
    reader_only: bool = False,
    include_reader_step: bool = False,
    delta_w: float | None = 80.19,
) -> EventGroup:
    subs = [build_ha_sub_event(event) for event in (ha_events or [])]
    for index, ha_id in enumerate(missing_ha_ids or []):
        subs.append(
            SubEvent(
                sub_event_id=f"sub-missing-{group_id}-{index}",
                kind=SubEventKind.HA_STATE,
                ref=EvidenceRef(kind="ha_event", id=ha_id),
                observed_at=opened_at,
                timestamp_uncertainty_s=0.0,
            )
        )
    if reader_only or include_reader_step:
        subs.append(_reader_sub(f"evd-{group_id}", opened_at))
    closed = status not in (
        EventGroupStatus.DETECTED,
        EventGroupStatus.MATCHING,
        EventGroupStatus.PROVISIONAL,
    )
    return EventGroup(
        group_id=group_id,
        revision=revision,
        status=status,
        opened_at=opened_at,
        closed_at=opened_at + timedelta(seconds=30) if closed else None,
        sub_events=subs,
        reader_deltas=[_delta(delta_w=delta_w)] if delta_w is not None else [],
        grouping_reasons=["temporal_overlap"],
        versions=VT,
    )


def _raw_rows(db: Database, group_id: str) -> list[dict[str, Any]]:
    with db._lock:  # noqa: SLF001 - test reads the stored bytes verbatim
        rows = db._conn.execute(  # noqa: SLF001
            "SELECT * FROM event_groups WHERE group_id=? ORDER BY revision",
            (group_id,),
        ).fetchall()
    return [dict(row) for row in rows]


def test_legacy_confirmed_churn_only_row_is_presented_unresolved_at_read_time(
    tmp_path: Path,
) -> None:
    path = tmp_path / "legacy.db"
    core = _read_core(path)
    try:
        repo = core.db.repos.evidence
        churn_events = [
            _churn_event(
                "climate.basement_master_bedroom_basement_bedrooms",
                H0,
                from_state="off",
                to_state="off",
                attrs={"current_temperature": 19.5},
            ),
            _churn_event(
                "automation.main_floor_hrv_socket_sync",
                H0 + timedelta(seconds=1),
                from_state="on",
                to_state="on",
                attrs={"last_triggered": "x"},
            ),
            _churn_event(
                "button.triple_garage_door_0",
                H0 + timedelta(seconds=2),
                from_state="unknown",
                to_state="unavailable",
            ),
        ]
        behavioural = _behavioural_event("light.lamp", H0 + timedelta(minutes=12))
        mixed_churn = _churn_event(
            "climate.main_garage",
            H0 + timedelta(minutes=14),
            from_state="heat",
            to_state="heat",
            attrs={"current_temperature": 15.0},
        )
        mixed_behavioural = _behavioural_event(
            "light.kitchen", H0 + timedelta(minutes=14, seconds=1)
        )
        core._persist_ha_events(  # noqa: SLF001 - the runtime's eager HA sink
            [*churn_events, behavioural, mixed_churn, mixed_behavioural]
        )

        # Legacy churn-only confirmed group with two stored revisions: rev 1
        # MATCHING, rev 2 CONFIRMED.
        repo.put_group_revision(
            _group(
                "grp-legacy-churn",
                revision=1,
                status=EventGroupStatus.MATCHING,
                opened_at=H0 + timedelta(minutes=10),
                ha_events=churn_events,
                include_reader_step=True,
            )
        )
        repo.put_group_revision(
            _group(
                "grp-legacy-churn",
                revision=2,
                status=EventGroupStatus.CONFIRMED,
                opened_at=H0 + timedelta(minutes=10),
                ha_events=churn_events,
                include_reader_step=True,
            )
        )
        repo.put_group_revision(
            _group(
                "grp-legacy-reader",
                opened_at=H0 + timedelta(minutes=11),
                reader_only=True,
            )
        )
        repo.put_group_revision(
            _group(
                "grp-legacy-behavioural",
                opened_at=H0 + timedelta(minutes=12),
                ha_events=[behavioural],
            )
        )
        repo.put_group_revision(
            _group(
                "grp-legacy-missing",
                opened_at=H0 + timedelta(minutes=13),
                missing_ha_ids=["hae-never-stored"],
            )
        )
        repo.put_group_revision(
            _group(
                "grp-legacy-mixed",
                opened_at=H0 + timedelta(minutes=14),
                ha_events=[mixed_churn, mixed_behavioural],
            )
        )

        group_ids = (
            "grp-legacy-churn",
            "grp-legacy-reader",
            "grp-legacy-behavioural",
            "grp-legacy-missing",
            "grp-legacy-mixed",
        )
        before = {group_id: _raw_rows(core.db, group_id) for group_id in group_ids}

        summary = {row["group_id"]: row for row in core.v3_events()}
        assert summary["grp-legacy-churn"]["status"] == "unresolved"
        assert NO_BEHAVIOURAL_CHANGE_REASON in summary["grp-legacy-churn"]["grouping_reasons"]
        assert "temporal_overlap" in summary["grp-legacy-churn"]["grouping_reasons"]
        for group_id in (
            "grp-legacy-reader",
            "grp-legacy-behavioural",
            "grp-legacy-missing",
            "grp-legacy-mixed",
        ):
            assert summary[group_id]["status"] == "confirmed"
            assert NO_BEHAVIOURAL_CHANGE_REASON not in summary[group_id]["grouping_reasons"]

        confirmed_ids = {
            row["group_id"] for row in core.v3_events(status="confirmed")
        }
        unresolved_ids = {
            row["group_id"]
            for row in core.v3_events(status=EventGroupStatus.UNRESOLVED)
        }
        assert confirmed_ids == {
            "grp-legacy-reader",
            "grp-legacy-behavioural",
            "grp-legacy-missing",
            "grp-legacy-mixed",
        }
        assert unresolved_ids == {"grp-legacy-churn"}

        detail = core.v3_event("grp-legacy-churn")
        assert detail is not None
        assert detail["status"] == "unresolved"
        assert detail["group_revision"] == 2
        latest = detail["latest_group"]
        assert latest["status"] == "unresolved"
        assert latest["grouping_reasons"] == sorted(
            ["temporal_overlap", NO_BEHAVIOURAL_CHANGE_REASON]
        )
        assert latest["revision"] == 2
        assert latest["closed_at"] is not None
        assert len(latest["sub_events"]) == len(churn_events) + 1  # + reader step
        assert latest["reader_deltas"][0]["delta_w"] == 80.19
        revisions = detail["revisions"]
        assert [row["revision"] for row in revisions] == [1, 2]
        assert revisions[0]["status"] == "matching"
        assert NO_BEHAVIOURAL_CHANGE_REASON not in revisions[0]["grouping_reasons"]
        assert revisions[1]["status"] == "unresolved"
        assert NO_BEHAVIOURAL_CHANGE_REASON in revisions[1]["grouping_reasons"]
        assert revisions[1]["sub_events"] == latest["sub_events"]
        assert len(detail["ha_events"]) == len(churn_events)
        assert detail["records"] == []  # no fabricated interpretation record

        assert core.v3_event("grp-legacy-reader")["status"] == "confirmed"  # type: ignore[index]
        assert core.v3_event("grp-legacy-behavioural")["status"] == "confirmed"  # type: ignore[index]
        assert core.v3_event("grp-legacy-missing")["status"] == "confirmed"  # type: ignore[index]
        assert core.v3_event("grp-legacy-mixed")["status"] == "confirmed"  # type: ignore[index]

        # Read-time presentation never rewrites or deletes the stored rows.
        after = {group_id: _raw_rows(core.db, group_id) for group_id in group_ids}
        assert after == before
        stored = repo.latest_group("grp-legacy-churn")
        assert stored is not None
        assert stored.status == EventGroupStatus.CONFIRMED
        assert stored.grouping_reasons == ["temporal_overlap"]
        assert repo.latest_group("grp-legacy-churn") == stored
    finally:
        core.db.close()

    db = Database(path)
    try:
        reloaded = db.repos.evidence.latest_group("grp-legacy-churn")
        assert reloaded is not None
        assert reloaded.status == EventGroupStatus.CONFIRMED
        assert reloaded.grouping_reasons == ["temporal_overlap"]
    finally:
        db.close()
