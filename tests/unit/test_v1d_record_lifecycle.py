"""Focused regressions for the record chain's lifecycle revisions.

An event group moves MATCHING → PROVISIONAL → CONFIRMED (HB §12.3) and its
:class:`~wattmosaic_engine.contracts.EventInferenceRecord` chain has to follow:
the window-closure interpretation is a new revision with ``window_closed`` as
its reason and the CONFIRMED status (HB §12.2 "final event status"), linked to
the revision before it.  The same *content* re-solved under the same lifecycle
is still one record (a steady heartbeat is not a new interpretation).
"""

from __future__ import annotations

from datetime import timedelta

from wattmosaic_engine.contracts import EventGroupStatus

from tests.unit.test_v1b_runtime_regressions import T0, _ha, _hb17_core, _link, _step


def _drain(core):  # noqa: ANN001, ANN202 - test helper
    """Publish every ready group; return the results in delivery order."""
    published = []
    while (group := core.groups_ready.get_nowait()) is not None:
        bundle = core._build_input_bundle(group)  # noqa: SLF001 - the audited path
        if bundle is None:
            continue
        result = core._run_infer_group(bundle)  # noqa: SLF001
        core._publish_group_result(bundle["group"], result, bundle)  # noqa: SLF001
        published.append(result)
    return published


def _confirmed_light_group():  # noqa: ANN202 - test helper
    core, now = _hb17_core({"lamp": "ct_a"})
    _link(core, "light.lamp", "lamp")
    core.grouping_engine.on_ha_event(_ha("light.lamp", T0), now=T0)
    core.grouping_engine.on_reader_step(_step("ct_a", T0 - timedelta(seconds=10)), now=T0)
    # P5 delivers the open group to the event loop as soon as it exists, so the
    # provisional interpretation is published before the window closes.
    _drain(core)
    now[0] = T0 + timedelta(minutes=5)
    core.tick_groups(now[0])
    published = _drain(core)
    assert published, "the group was never delivered to the event loop"
    return core, published


def test_confirmed_group_appends_a_window_closed_record() -> None:
    core, published = _confirmed_light_group()
    group_id = published[-1].event_group_id
    assert published[-1].status == EventGroupStatus.CONFIRMED

    records = core.db.repos.evidence.records_for_group(group_id)
    assert [record.reason for record in records] == ["initial", "window_closed"]
    assert [str(record.result.status) for record in records] == [
        "matching",
        "confirmed",
    ]
    assert records[1].interpretation_revision == 2
    assert records[1].previous_record_id == records[0].record_id
    # The in-memory head carries the lifecycle status as well (the stored row
    # derives it from ``result.status``, the only place it is persisted).
    head = core.record_store.latest(group_id)
    assert head is not None and head.status == head.result.status


def test_record_head_follows_the_group_lifecycle() -> None:
    core, published = _confirmed_light_group()
    group_id = published[-1].event_group_id
    head = core.record_store.latest(group_id)
    assert head is not None
    assert head.status == head.result.status == EventGroupStatus.CONFIRMED
    assert head.reason == "window_closed"
    assert core.db.repos.evidence.record_head(group_id) == (
        head.record_id,
        head.interpretation_revision,
    )


def test_unchanged_content_and_lifecycle_is_not_reinterpreted() -> None:
    core, published = _confirmed_light_group()
    group_id = published[-1].event_group_id
    before = core.db.repos.evidence.records_for_group(group_id)
    # The same CONFIRMED content delivered again (a duplicate ready slot) must
    # not append a third interpretation.
    assert core._build_input_bundle(core.grouping_engine.current(group_id)) is None
    assert core.db.repos.evidence.records_for_group(group_id) == before


def test_adopted_stored_chain_is_readable_and_continuable() -> None:
    """A restart adopts the real stored chain, not an empty placeholder.

    ``_adopt_record_head`` is invoked after a process restart when the
    in-memory record store is empty but the database already holds the group's
    interpretation chain.  The adopted head must still answer the record read
    API (``latest``/``history``, route responses) with its stored status,
    reason and result, and the next append must continue at ``head + 1``.
    """
    core, published = _confirmed_light_group()
    group_id = published[-1].event_group_id
    stored = core.db.repos.evidence.records_for_group(group_id)
    stored_before = [record.model_dump(mode="json") for record in stored]
    # Stored rows are the persistent contract (no ``status`` field); the
    # versioned wrapper adds it from ``result.status`` and must carry the same
    # payload.
    expected = [
        {**record, "status": record["result"]["status"]} for record in stored_before
    ]

    # Simulate a fresh process: the store starts empty, then adopts the head.
    core.record_store.records.clear()
    core.record_store.heads.clear()
    core._adopt_record_head(group_id)

    head = core.record_store.latest(group_id)
    assert head is not None
    assert head.status == EventGroupStatus.CONFIRMED
    assert head.reason == "window_closed"
    assert head.result is not None
    assert head.result.device_estimates, "adopted head lost the stored result"
    history = core.record_store.history(group_id)
    assert [record.interpretation_revision for record in history] == [1, 2]
    assert [record.record_id for record in history] == [record.record_id for record in stored]
    assert history[1].previous_record_id == history[0].record_id
    assert [record.model_dump(mode="json") for record in history] == expected

    # Continuing the chain from the adopted head appends revision 3 linked to 2.
    continued = core.record_store.append_result(group_id, published[-1], "replay", at=head.created_at)
    assert continued.interpretation_revision == 3
    assert continued.previous_record_id == head.record_id
