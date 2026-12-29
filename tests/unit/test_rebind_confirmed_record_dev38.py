"""dev.38 (item 202): a group closed CONFIRMED by a version rebind gets its
confirmed/``window_closed`` interpretation record (and reaches learning).

Live evidence (2026-12-29 03:46Z, 0.3.0-dev.37): topology/mapping promotions
fire ``GroupingEngine.rebind``, which closes every open group stamped with the
superseded triple.  An UNRESOLVED close was delivered to inference (dev.37),
but a CONFIRMED close was not delivered at all: ``rebind`` called neither
``on_ready`` nor ``on_revised`` and ``_refresh_grouping_versions`` discarded
the returned ``closed`` list.  21 of 47 confirmed groups therefore kept a
provisional/initial newest record and never reached the L6 learning gate.

The runtime path chosen is the one ``tick_groups`` already uses: deliver the
returned CONFIRMED closes through ``on_group_ready``; UNRESOLVED closes keep
their single delivery through P5's ``on_ha_group``.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from wattmosaic_engine.contracts import EventGroupStatus, HAEvent, VersionTriple
from wattmosaic_engine.realtime.grouping import (
    NO_BEHAVIOURAL_CHANGE_REASON,
    GroupingEngine,
)
from wattmosaic_engine.storage.database import Database
from wattmosaic_engine.storage.repositories.evidence import EvidenceRepository

from tests.unit.test_placement_learning_live_path import _learning_core, _shutdown
from tests.unit.test_v1b_runtime_regressions import T0, _link, _step

OLD = VersionTriple(
    topology_version_id="topo-rebind",
    mapping_version_id="map-old",
    model_set_id="mset-rebind",
)
NEW = OLD.model_copy(update={"mapping_version_id": "map-new"})
G = datetime(2026, 12, 29, 3, 30, 0, tzinfo=UTC)


def _ha(
    entity: str,
    at: datetime,
    *,
    from_state: str,
    to_state: str,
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


def _churn(entity: str, at: datetime) -> HAEvent:
    return _ha(
        entity,
        at,
        from_state="heat",
        to_state="heat",
        attrs={"current_temperature": 15.0},
    )


def _behavioural(entity: str, at: datetime) -> HAEvent:
    return _ha(entity, at, from_state="off", to_state="on")


def _drain(core: Any) -> list[tuple[Any, dict[str, Any]]]:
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
        published.append((result, bundle))
    return published


def _promote_mapping(core: Any) -> str:
    """A real mapping promotion (same edges, new version): triggers rebind."""
    svc = core.version_service
    triple = svc.current()
    edges = list(svc.mapping_view(triple.mapping_version_id).edges())
    version_id = svc.propose_mapping(edges, None)
    svc.promote_mapping(version_id, "dev38 item 202 rebind test")
    return version_id


def _repo(tmp_path: Path, name: str = "rebind.db") -> EvidenceRepository:
    return EvidenceRepository(Database(tmp_path / name))


# --------------------------------------------------------------------------- #
# Pure GroupingEngine.rebind: close statuses and callbacks.
# --------------------------------------------------------------------------- #


def test_rebind_mixed_closes_one_unresolved_delivery_and_confirmed_in_returned_list(
    tmp_path: Path,
) -> None:
    repo = _repo(tmp_path, "mixed.db")
    ready: list[Any] = []
    revised: list[Any] = []
    ha_groups: list[Any] = []
    engine = GroupingEngine(
        versions=OLD,
        repository=repo,
        on_ready=ready.append,
        on_revised=revised.append,
        on_ha_group=ha_groups.append,
    )
    # Group 1: behavioural HA change + reader delta -> confirms on rebind.
    engine.on_ha_event(_behavioural("light.lamp", G), now=G)
    confirmed_open = engine.on_reader_step(
        _step("ct_a", G - timedelta(seconds=10), 45.0), now=G
    )
    assert confirmed_open.status == EventGroupStatus.MATCHING
    # Group 2: churn-only HA change + reader delta -> stays UNRESOLVED.
    churn_at = G + timedelta(seconds=500)
    engine.on_ha_event(_churn("climate.main_garage", churn_at), now=churn_at)
    churn_open = engine.on_reader_step(
        _step("ct_a", churn_at - timedelta(seconds=10), 20.0), now=churn_at
    )
    assert churn_open.group_id != confirmed_open.group_id
    assert churn_open.status == EventGroupStatus.MATCHING
    # Group 3: reader-only step group -> confirms on rebind.
    reader_at = G + timedelta(seconds=2000)
    reader_open = engine.on_reader_step(
        _step("ct_b", reader_at, 12.0), now=reader_at
    )
    assert reader_open.group_id not in (
        confirmed_open.group_id,
        churn_open.group_id,
    )

    ready_before = len(ready)
    revised_before = len(revised)
    # ``on_ha_group`` also fires at formation; only the rebind deliveries are
    # under test here.
    ha_groups.clear()
    promoted_at = G + timedelta(seconds=2500)
    closed = engine.rebind(NEW, None, now=promoted_at)

    by_id = {group.group_id: group for group in closed}
    assert set(by_id) == {
        confirmed_open.group_id,
        churn_open.group_id,
        reader_open.group_id,
    }
    assert by_id[confirmed_open.group_id].status == EventGroupStatus.CONFIRMED
    assert by_id[reader_open.group_id].status == EventGroupStatus.CONFIRMED
    unresolved = by_id[churn_open.group_id]
    assert unresolved.status == EventGroupStatus.UNRESOLVED
    assert NO_BEHAVIOURAL_CHANGE_REASON in unresolved.grouping_reasons
    for group in closed:
        assert group.closed_at == promoted_at
        assert group.versions == OLD
        stored = repo.latest_group(group.group_id)
        assert stored is not None
        assert stored.status == group.status
        assert stored.closed_at == promoted_at
        assert stored.revision == group.revision

    # The pure engine does not deliver a CONFIRMED close itself (the runtime
    # delivers it via on_group_ready, exactly like tick()).  The UNRESOLVED
    # close is delivered exactly once through on_ha_group.
    assert len(ready) == ready_before
    assert len(revised) == revised_before
    assert [group.group_id for group in ha_groups] == [churn_open.group_id]
    assert ha_groups[0].status == EventGroupStatus.UNRESOLVED


def test_rebind_reader_evidence_without_behavioural_change_stays_unresolved(
    tmp_path: Path,
) -> None:
    repo = _repo(tmp_path, "churn.db")
    ha_groups: list[Any] = []
    engine = GroupingEngine(
        versions=OLD, repository=repo, on_ha_group=ha_groups.append
    )
    engine.on_ha_event(_churn("climate.main_garage", G), now=G)
    opened = engine.on_reader_step(
        _step("ct_a", G - timedelta(seconds=10), 20.0), now=G
    )
    # ``on_ha_group`` fired at formation; count only the rebind close.
    ha_groups.clear()
    closed = engine.rebind(NEW, None, now=G + timedelta(seconds=30))
    assert [group.group_id for group in closed] == [opened.group_id]
    assert closed[0].status == EventGroupStatus.UNRESOLVED
    assert NO_BEHAVIOURAL_CHANGE_REASON in closed[0].grouping_reasons
    assert [group.group_id for group in ha_groups] == [opened.group_id]
    assert ha_groups[0].status == EventGroupStatus.UNRESOLVED


def test_rebind_same_triple_closes_nothing_and_delivers_nothing(
    tmp_path: Path,
) -> None:
    repo = _repo(tmp_path, "same.db")
    ready: list[Any] = []
    ha_groups: list[Any] = []
    engine = GroupingEngine(
        versions=OLD,
        repository=repo,
        on_ready=ready.append,
        on_ha_group=ha_groups.append,
    )
    engine.on_ha_event(_behavioural("light.lamp", G), now=G)
    opened = engine.on_reader_step(
        _step("ct_a", G - timedelta(seconds=10), 45.0), now=G
    )
    ready_before = len(ready)
    ha_groups.clear()  # drop the formation delivery; rebind must add none
    closed = engine.rebind(OLD, None, now=G + timedelta(seconds=30))
    assert closed == []
    assert len(ready) == ready_before
    assert ha_groups == []
    current = engine.current(opened.group_id)
    assert current is not None
    assert current.status == EventGroupStatus.MATCHING
    assert current.closed_at is None


def test_rebind_skips_an_already_terminal_group(tmp_path: Path) -> None:
    repo = _repo(tmp_path, "terminal.db")
    ha_groups: list[Any] = []
    engine = GroupingEngine(
        versions=OLD, repository=repo, on_ha_group=ha_groups.append
    )
    opened = engine.on_reader_step(
        _step("ct_a", G - timedelta(seconds=10), 45.0), now=G
    )
    closed_by_tick = engine.tick(G + timedelta(minutes=5))
    assert [group.group_id for group in closed_by_tick] == [opened.group_id]
    assert closed_by_tick[0].status == EventGroupStatus.CONFIRMED
    tick_closed_at = closed_by_tick[0].closed_at

    closed = engine.rebind(NEW, None, now=G + timedelta(minutes=6))
    assert closed == []
    assert ha_groups == []
    current = engine.current(opened.group_id)
    assert current is not None
    assert current.status == EventGroupStatus.CONFIRMED
    assert current.closed_at == tick_closed_at


# --------------------------------------------------------------------------- #
# Runtime path: _refresh_grouping_versions delivers CONFIRMED closes.
# --------------------------------------------------------------------------- #


def test_promotion_rebind_confirmed_close_stores_confirmed_window_closed_record_and_learns(
    tmp_path: Path,
) -> None:
    core, now, _worker = _learning_core({"lamp": "ct_a"})
    try:
        _link(core, "light.lamp", "lamp")
        event = HAEvent.make(
            entity_id="light.lamp",
            observed_at=T0,
            received_at=T0,
            from_state="off",
            to_state="on",
            attributes_delta={"brightness": 255},
            linked=True,
        )
        core.grouping_engine.on_ha_event(event, now=T0)
        core.grouping_engine.on_reader_step(
            _step("ct_a", T0 - timedelta(seconds=10), 45.0), now=T0
        )
        group = core.grouping_engine.groups()[0]
        assert group.status in (
            EventGroupStatus.MATCHING,
            EventGroupStatus.PROVISIONAL,
        )
        first = _drain(core)
        assert len(first) == 1
        assert first[0][0].status in (
            EventGroupStatus.MATCHING,
            EventGroupStatus.PROVISIONAL,
        )
        initial = core.db.repos.evidence.records_for_group(group.group_id)
        assert [record.reason for record in initial] == ["initial"]

        promoted_at = T0 + timedelta(seconds=30)
        now[0] = promoted_at
        _promote_mapping(core)

        closed = core.grouping_engine.current(group.group_id)
        assert closed is not None
        assert closed.status == EventGroupStatus.CONFIRMED
        assert closed.closed_at == promoted_at
        assert closed.revision == group.revision
        assert closed.versions == group.versions  # its own (old) triple
        # Exactly one delivery: the runtime's CONFIRMED re-delivery.
        assert len(core.groups_ready) == 1

        published = _drain(core)
        assert len(published) == 1
        result, bundle = published[0]
        assert result.status == EventGroupStatus.CONFIRMED
        assert result.event_group_revision == closed.revision
        assert bundle["group"].closed_at == promoted_at
        assert bundle["group"].versions == group.versions

        stored = core.db.repos.evidence.latest_group(group.group_id)
        assert stored is not None
        assert stored.status == EventGroupStatus.CONFIRMED
        assert stored.closed_at == promoted_at
        assert stored.revision == closed.revision
        records = core.db.repos.evidence.records_for_group(group.group_id)
        newest = records[-1]
        assert newest.reason == "window_closed"
        assert newest.result.status == EventGroupStatus.CONFIRMED
        assert newest.result.event_group_revision == stored.revision
        assert len(records) == len(initial) + 1

        # Learning side effect: the CONFIRMED result passes through the
        # _publish_group_result_unlocked learning block and persists a gated
        # observation for the behavioural toggle (not skipped as churn).
        rows = core.db.repos.learning.observations("lamp")
        assert len(rows) == 1, f"confirmed rebind close produced no learning row: {rows}"
        row = rows[0]
        assert row["rejection_reason"] != "not_independent"
        assert row["event_group_ref"]["id"] == group.group_id
        assert str(row["attributes"].get("gate_note", "")).startswith("gate")
        assert core.learning_accounting.seen >= 1

        # Draining twice must not re-infer the same closed group.
        assert _drain(core) == []
        assert len(core.db.repos.evidence.records_for_group(group.group_id)) == len(records)

        # A later promotion rebinds no terminal group again.
        now[0] = promoted_at + timedelta(seconds=30)
        _promote_mapping(core)
        assert len(core.groups_ready) == 0
        assert _drain(core) == []
        assert len(core.db.repos.evidence.records_for_group(group.group_id)) == len(records)
    finally:
        _shutdown(core)


def test_promotion_rebind_mixed_groups_deliver_each_close_once_with_closed_records(
    tmp_path: Path,
) -> None:
    core, now, _worker = _learning_core({"lamp": "ct_a"})
    try:
        _link(core, "light.lamp", "lamp")
        on_event = HAEvent.make(
            entity_id="light.lamp",
            observed_at=T0,
            received_at=T0,
            from_state="off",
            to_state="on",
            linked=True,
        )
        core.grouping_engine.on_ha_event(on_event, now=T0)
        core.grouping_engine.on_reader_step(
            _step("ct_a", T0 - timedelta(seconds=10), 45.0), now=T0
        )
        confirmed_id = core.grouping_engine.groups()[0].group_id

        churn_at = T0 + timedelta(seconds=500)
        core.grouping_engine.on_ha_event(_churn("climate.main_garage", churn_at), now=churn_at)
        core.grouping_engine.on_reader_step(
            _step("ct_a", churn_at - timedelta(seconds=10), 20.0), now=churn_at
        )
        groups = {group.group_id: group for group in core.grouping_engine.groups()}
        assert len(groups) == 2
        churn_id = next(key for key in groups if key != confirmed_id)

        opened = _drain(core)
        assert len(opened) == 2
        assert {result.event_group_id for result, _ in opened} == {
            confirmed_id,
            churn_id,
        }

        promoted_at = T0 + timedelta(seconds=600)
        now[0] = promoted_at
        _promote_mapping(core)

        confirmed = core.grouping_engine.current(confirmed_id)
        churn = core.grouping_engine.current(churn_id)
        assert confirmed is not None and churn is not None
        assert confirmed.status == EventGroupStatus.CONFIRMED
        assert churn.status == EventGroupStatus.UNRESOLVED
        assert NO_BEHAVIOURAL_CHANGE_REASON in churn.grouping_reasons
        # One delivery per closed group: CONFIRMED via on_group_ready in the
        # runtime, UNRESOLVED via rebind's single on_ha_group call.
        assert len(core.groups_ready) == 2

        published = _drain(core)
        assert len(published) == 2
        by_id = {result.event_group_id: result for result, _ in published}
        assert by_id[confirmed_id].status == EventGroupStatus.CONFIRMED
        assert by_id[churn_id].status == EventGroupStatus.UNRESOLVED

        for group_id, expected_status in (
            (confirmed_id, EventGroupStatus.CONFIRMED),
            (churn_id, EventGroupStatus.UNRESOLVED),
        ):
            stored = core.db.repos.evidence.latest_group(group_id)
            assert stored is not None
            assert stored.status == expected_status
            assert stored.closed_at == promoted_at
            records = core.db.repos.evidence.records_for_group(group_id)
            assert [record.reason for record in records] == [
                "initial",
                "window_closed",
            ]
            assert records[-1].result.status == expected_status
            assert records[-1].result.event_group_revision == stored.revision

        # The churn-only group must not create a learning observation.
        assert core.db.repos.learning.observations("lamp") != []
        assert len(core.db.repos.learning.observations("lamp")) == 1

        # Draining twice delivers nothing new for either group.
        assert _drain(core) == []
        assert len(core.groups_ready) == 0
        for group_id in (confirmed_id, churn_id):
            records = core.db.repos.evidence.records_for_group(group_id)
            assert len(records) == 2
    finally:
        _shutdown(core)
