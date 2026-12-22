"""HA-only groups still get an honest interpretation record (HB §18).

The live install's light toggle formed Event Groups with ``reader_deltas=[]``
that closed UNRESOLVED and never reached inference: no
``event_inference_records`` row, no snapshot claim, nothing to review.  These
regressions pin the corrected contract:

* an HA-only group (linked or unlinked) is delivered once at formation and
  once at close, coalesced per group so a dense burst cannot flood the queue;
* inference persists a record with empty estimate lists — absent stays
  ``None``/empty, never a fabricated 0 W — and does not overwrite the prior
  snapshot reconciliation;
* the record chain follows the group lifecycle (``initial`` detected, then
  ``window_closed`` unresolved) and unchanged content/lifecycle is not
  re-interpreted;
* no learning observation is submitted for an empty HA-only result.
"""

from __future__ import annotations

import asyncio
from datetime import timedelta
from types import SimpleNamespace
from typing import Any

from wattmosaic_engine.contracts import EventGroupStatus, JointInferenceResult

from tests.unit.test_v1b_runtime_regressions import (
    T0,
    _ha,
    _hb17_core,
    _link,
    _step,
)


class _RecordingWorker:
    def __init__(self) -> None:
        self.submitted: list[Any] = []
        self.scheduled = 0
        self.is_enabled = True

    def submit_observations(self, observations: Any) -> int:
        self.submitted.append(list(observations))
        return 1

    def schedule(self) -> bool:
        self.scheduled += 1
        return True


def _drain(core: Any) -> list[Any]:
    published: list[Any] = []
    while True:
        group = core.groups_ready.get_nowait()
        if group is None:
            break
        bundle = core._build_input_bundle(group)
        if bundle is None:
            continue
        result = core._run_infer_group(bundle)
        core._publish_group_result(bundle["group"], result, bundle)
        published.append(result)
    return published


def _ha_only(core: Any, entity: str) -> tuple[Any, list[Any]]:
    asyncio.run(core.on_ha_event(_ha(entity, T0)))
    group = core.grouping_engine.groups()[0]
    published = _drain(core)
    return group, published


def test_unlinked_ha_only_group_records_empty_estimates_without_claims() -> None:
    core, _now = _hb17_core({"lamp": "ct_a"})
    worker = _RecordingWorker()
    core.learning_worker = worker  # type: ignore[assignment]
    core.learning_active = True
    snapshot_calls: list[Any] = []
    sentinel = object()
    core.snapshot_assembler = SimpleNamespace(  # type: ignore[assignment]
        current=sentinel,
        on_result=lambda *a, **k: snapshot_calls.append(a),
    )

    group, published = _ha_only(core, "light.unlinked")
    assert group.status == EventGroupStatus.DETECTED
    assert len(published) == 1
    result = published[0]
    assert result.device_estimates == []
    assert result.group_estimates == []
    assert result.unknown_estimates == []
    assert result.status == EventGroupStatus.DETECTED
    assert snapshot_calls == []
    assert core.snapshot_assembler.current is sentinel

    records = core.db.repos.evidence.records_for_group(group.group_id)
    assert [(r.interpretation_revision, r.reason, r.result.status) for r in records] == [
        (1, "initial", "detected")
    ]
    assert records[0].result.device_estimates == []
    assert worker.submitted == [] and worker.scheduled == 0


def test_linked_ha_only_group_does_not_fabricate_a_device_estimate() -> None:
    core, _now = _hb17_core({"lamp": "ct_a"})
    _link(core, "light.lamp", "lamp")
    group, published = _ha_only(core, "light.lamp")
    assert len(published) == 1
    result = published[0]
    # The operator has no subject columns or affected readers for an HA-only
    # group: absent is empty/None, never a 0 W estimate for the linked lamp.
    assert result.device_estimates == []
    assert result.group_estimates == []
    assert result.unknown_estimates == []
    records = core.db.repos.evidence.records_for_group(group.group_id)
    assert len(records) == 1 and records[0].result.device_estimates == []
    # The linked HA event is still durable evidence for provenance.
    assert core.ha_event_record(core.grouping_engine.ha_events(group.group_id)[0].event_id) is not None


def test_dense_ha_only_burst_keeps_one_ready_slot_and_one_record() -> None:
    core, _now = _hb17_core({"lamp": "ct_a"})
    for i in range(50):
        at = T0 + timedelta(milliseconds=10 * i)
        asyncio.run(core.on_ha_event(_ha("light.unlinked", at)))
    # Coalesced per group: the burst never floods the ready queue.
    assert len(core.groups_ready) == 1
    group = core.grouping_engine.groups()[0]
    assert len(group.sub_events) == 50
    _drain(core)
    records = core.db.repos.evidence.records_for_group(group.group_id)
    assert len(records) == 1


def test_ha_only_unresolved_close_appends_window_closed_once() -> None:
    core, now = _hb17_core({"lamp": "ct_a"})
    group, first = _ha_only(core, "light.unlinked")
    assert first[0].status == EventGroupStatus.DETECTED

    now[0] = T0 + timedelta(minutes=5)
    changed = core.tick_groups(now[0])
    assert [g.status for g in changed] == [EventGroupStatus.UNRESOLVED]
    # P5's on_ha_group is the sole close delivery: one slot, not two.
    assert len(core.groups_ready) == 1
    closed = _drain(core)
    assert len(closed) == 1
    assert closed[0].status == EventGroupStatus.UNRESOLVED
    assert closed[0].device_estimates == []

    records = core.db.repos.evidence.records_for_group(group.group_id)
    assert [(r.interpretation_revision, r.reason, r.result.status) for r in records] == [
        (1, "initial", "detected"),
        (2, "window_closed", "unresolved"),
    ]
    assert records[1].previous_record_id == records[0].record_id

    # A second tick has nothing new to close or publish.
    assert core.tick_groups(now[0] + timedelta(seconds=30)) == []
    assert len(core.groups_ready) == 0
    assert len(core.db.repos.evidence.records_for_group(group.group_id)) == 2


def test_ha_only_record_skips_matrix_and_snapshot_but_keeps_evidence() -> None:
    core, _now = _hb17_core({"lamp": "ct_a"})
    applied: list[Any] = []
    snapshot_calls: list[Any] = []
    core.matrix_updater = SimpleNamespace(apply=lambda *a, **k: applied.append(a))  # type: ignore[assignment]
    sentinel = object()
    core.snapshot_assembler = SimpleNamespace(  # type: ignore[assignment]
        current=sentinel,
        on_result=lambda *a, **k: snapshot_calls.append(a),
    )
    group, published = _ha_only(core, "light.unlinked")
    assert len(published) == 1
    assert applied == [] and snapshot_calls == []
    assert core.snapshot_assembler.current is sentinel
    # Record and HA evidence are still persisted unconditionally.
    assert len(core.db.repos.evidence.records_for_group(group.group_id)) == 1
    assert core.ha_event_record(core.grouping_engine.ha_events(group.group_id)[0].event_id) is not None


def test_empty_ha_only_result_does_not_overwrite_an_existing_snapshot() -> None:
    core, _now = _hb17_core({"lamp": "ct_a"})
    before = core.snapshot_assembler.current
    group, published = _ha_only(core, "light.unlinked")
    assert len(published) == 1
    assert core.snapshot_assembler.current is before


def test_late_reader_step_reopens_an_unresolved_ha_only_group() -> None:
    core, now = _hb17_core({"lamp": "ct_a"})
    _link(core, "light.lamp", "lamp")
    asyncio.run(core.on_ha_event(_ha("light.lamp", T0)))
    group = core.grouping_engine.groups()[0]
    now[0] = T0 + timedelta(minutes=5)
    core.tick_groups(now[0])
    assert core.grouping_engine.current(group.group_id).status == EventGroupStatus.UNRESOLVED  # type: ignore[union-attr]

    at = T0 + timedelta(seconds=5)
    core.grouping_engine.on_reader_step(
        _step("ct_a", at), now=T0 + timedelta(minutes=5, seconds=1), evidence_id="evd-late"
    )
    live = core.grouping_engine.current(group.group_id)
    assert live is not None
    assert live.status == EventGroupStatus.MATCHING
    assert live.closed_at is None
    stored = core.db.repos.evidence.latest_group(group.group_id)
    assert stored is not None
    assert stored.status == EventGroupStatus.MATCHING
    assert stored.revision == 2
    assert [d.reader_id for d in stored.reader_deltas] == ["ct_a"]
    # The unresolved revision 1 remains immutable on disk.
    rev1 = core.db.repos.evidence.group_revision(group.group_id, 1)
    assert rev1 is not None and rev1.status == EventGroupStatus.UNRESOLVED


def test_empty_result_does_not_queue_learning_observations() -> None:
    core, _now = _hb17_core({"lamp": "ct_a"})
    worker = _RecordingWorker()
    core.learning_worker = worker  # type: ignore[assignment]
    core.learning_active = True
    _ha_only(core, "light.unlinked")
    # Even if a result claims CONFIRMED with no estimates, the observation list
    # is empty (HB §18: a fabricated 0 W would poison learning).
    result = JointInferenceResult(
        event_group_id="grp-empty",
        event_group_revision=1,
        status=EventGroupStatus.CONFIRMED,
        device_estimates=[],
        group_estimates=[],
        unknown_estimates=[],
        candidates=[],
        matches={},
        residual_w_by_reader={},
        versions=core.version_service.current(),
        computed_at=T0,
    )
    from wattmosaic_engine.contracts import EventGroup

    empty_group = EventGroup(
        group_id="grp-empty",
        revision=1,
        status=EventGroupStatus.CONFIRMED,
        opened_at=T0,
        versions=core.version_service.current(),
    )
    core._publish_group_result(empty_group, result, {"operator": None})
    assert worker.submitted == [[]]
