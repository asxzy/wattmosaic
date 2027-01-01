"""dev.62: a placeheld scene member reuses ``multi_light_scene`` from the flat flag.

Live dev.61 payload: ``dev_auto_master_bedroom_closet_master_bedroom_closet_main_lights``
(a placed load with no concrete stored reason, newest stored record carrying
flat ``is_scene_estimate: true`` and ``unavailable_reason: null``) was shown as
``not_yet_estimated`` on the Devices card while its device page derived the
scene branch from ``is_scene_estimate``.  The read layer now maps that newest
flat scene flag to ``multi_light_scene`` on the placeholder row, both on
``/devices`` (``devices_v3``) and ``/devices/{id}`` (``device_v3``) and the
HTTP routes, without touching the published snapshot or the contract.

Pinned boundaries: a non-scene concrete stored reason (e.g.
``shared_ct_mapping_unconfirmed``) wins over the flat scene flag; a
multi-light scene member carrying ``shared_ct_mapping_unconfirmed`` reads
``multi_light_scene`` (dev.65 Rule C); a scene ``negative_estimate`` keeps
``negative_estimate``; a non-scene newest record with no reason stays
``not_yet_estimated``; newest-record ordering applies; a missing/failing repo
or malformed entry degrades to ``not_yet_estimated``.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from wattmosaic_engine.contracts import (
    EventGroupStatus,
    EvidenceRef,
)

from tests.unit.test_devices_concrete_reason_dev43 import (
    COMPONENT,
    MAPPED,
    PLACED_BLANK,
    PLACED_TOILET,
    SCENE_MULTI_REASON,
    SHARED,
    _assert_placeholder_shape,
    _inventory_core,
    _rows_by_id,
)
from tests.unit.test_off_transition_identified_dev39 import _group, _record
from tests.unit.test_scene_off_transition_dev40 import (
    OTHER_SCENE_MEMBERS,
    SCENE_GROUP,
    STRIP,
    _put_scene_ha_events,
    _scene_estimates,
    _scene_record,
    _unknown_member,
)

T0 = datetime(2026, 12, 29, 6, 12, 29, tzinfo=UTC)
HA_REFS = (
    EvidenceRef(kind="ha_event", id="hae-dev62-scene-a"),
    EvidenceRef(kind="ha_event", id="hae-dev62-scene-b"),
)


def _scene_unknown_members(
    members: tuple[str, ...], *, reason: str | None
) -> list[Any]:
    """All-unknown scene members: two distinct subjects cite HA events."""
    out = []
    for index, member in enumerate(members):
        refs = [HA_REFS[index % len(HA_REFS)]] if index < 2 else []
        out.append(_unknown_member(member, reason=reason, refs=refs))
    return out


def _put_scene_unknown_record(
    db: Any,
    members: tuple[str, ...] = (PLACED_TOILET, STRIP),
    *,
    reason: str | None = None,
    group_id: str = "grp-dev62-scene",
    revision: int = 2,
    created_at: datetime | None = None,
) -> None:
    repo = db.repos.evidence
    repo.put_group_revision(_group(group_id, revision, EventGroupStatus.CONFIRMED))
    repo.put_record(
        _record(
            revision,
            group_id=group_id,
            estimates=_scene_unknown_members(members, reason=reason),
            created_at=created_at,
        )
    )


def _put_non_scene_null_record(
    db: Any,
    subject: str = PLACED_TOILET,
    *,
    group_id: str = "grp-dev62-plain",
    revision: int = 2,
    created_at: datetime | None = None,
) -> None:
    repo = db.repos.evidence
    repo.put_group_revision(_group(group_id, revision, EventGroupStatus.CONFIRMED))
    repo.put_record(
        _record(
            revision,
            group_id=group_id,
            estimates=[_unknown_member(subject, reason=None)],
            created_at=created_at,
        )
    )


def test_scene_placeholder_member_reuses_multi_light_scene(tmp_path: Path) -> None:
    core, db = _inventory_core(tmp_path)
    try:
        _put_scene_unknown_record(db)
        # The stored entry really is a flat-flagged scene member with no reason.
        (entry,) = db.repos.evidence.device_records_from_v3(PLACED_TOILET)
        assert entry["is_scene_estimate"] is True
        assert entry["unavailable_reason"] is None

        rows = _rows_by_id(core)
        _assert_placeholder_shape(rows[PLACED_TOILET], reason=SCENE_MULTI_REASON)
        assert core.device_v3(PLACED_TOILET) == rows[PLACED_TOILET]
        # Non-scene placeholder and mapped row are unchanged.
        _assert_placeholder_shape(rows[PLACED_BLANK], reason="not_yet_estimated")
        _assert_placeholder_shape(rows[COMPONENT], reason="not_yet_estimated")
        assert rows[MAPPED].point_w == 50.0
        assert rows[MAPPED].unavailable_reason is None
        # Dev.68 item 449: the persisted snapshot stays untouched, while the
        # /snapshot read view now surfaces the placed scene-blocked member
        # (parity with /devices) beside the published mapped row.
        assert core.snapshot_assembler.current is not None
        assert [e.subject_id for e in core.snapshot_assembler.current.device_estimates] == [
            MAPPED
        ]
        snap = {e.subject_id: e for e in core.snapshot_v3().device_estimates}
        assert MAPPED in snap
        assert PLACED_TOILET in snap
        assert snap[PLACED_TOILET].point_w is None
        assert snap[PLACED_TOILET].unavailable_reason == SCENE_MULTI_REASON
        # Placed subjects with no concrete record stay off /snapshot.
        assert PLACED_BLANK not in snap
        assert COMPONENT not in snap
    finally:
        db.close()


def test_scene_placeholder_reaches_http_devices_and_device(tmp_path: Path) -> None:
    import asyncio

    import aiohttp
    from wattmosaic_engine.api.server import APIServer

    core, db = _inventory_core(tmp_path)
    try:
        _put_scene_unknown_record(db)

        async def scenario() -> None:
            server = APIServer(core, host="127.0.0.1", port=0, api_token="")
            await server.start()
            try:
                async with aiohttp.ClientSession() as session:
                    base = f"http://127.0.0.1:{server.port}/api/v1"
                    async with session.get(f"{base}/devices") as resp:
                        assert resp.status == 200
                        listed = await resp.json()
                    listed_by_id = {row["subject_id"]: row for row in listed}
                    assert listed_by_id[PLACED_TOILET]["unavailable_reason"] == (
                        SCENE_MULTI_REASON
                    )
                    assert listed_by_id[PLACED_BLANK]["unavailable_reason"] == (
                        "not_yet_estimated"
                    )
                    async with session.get(
                        f"{base}/devices/{PLACED_TOILET}"
                    ) as resp:
                        assert resp.status == 200
                        detail = await resp.json()
                    assert detail == listed_by_id[PLACED_TOILET]
                    assert detail["unavailable_reason"] == SCENE_MULTI_REASON
                    assert detail["point_w"] is None
            finally:
                await server.stop()

        asyncio.run(scenario())
    finally:
        db.close()


def test_scene_placeholder_member_with_stored_reason_keeps_it(
    tmp_path: Path,
) -> None:
    """Dev.65 Rule C: a scene member's stored shared reason normalises to scene.

    The stored entry still carries ``shared_ct_mapping_unconfirmed``; the
    read layer maps newest scene + shared-CT reason to ``multi_light_scene``.
    """
    core, db = _inventory_core(tmp_path)
    try:
        # All-unknown scene members carrying the concrete shared-CT reason.
        _put_scene_unknown_record(db, reason=SHARED)
        (entry,) = db.repos.evidence.device_records_from_v3(PLACED_TOILET)
        assert entry["is_scene_estimate"] is True
        assert entry["unavailable_reason"] == SHARED
        rows = _rows_by_id(core)
        _assert_placeholder_shape(rows[PLACED_TOILET], reason=SCENE_MULTI_REASON)
    finally:
        db.close()


def test_live_scene_shape_members_keep_shared_reason(tmp_path: Path) -> None:
    """Dev.65 Rule C: live scene siblings read ``multi_light_scene``.

    Every sibling of the live scene record carries stored
    ``shared_ct_mapping_unconfirmed`` plus the flat scene flag; the read layer
    normalises that to ``multi_light_scene`` while the strip negative row keeps
    ``negative_estimate`` elsewhere.
    """
    core, db = _inventory_core(tmp_path)
    try:
        _put_scene_ha_events(db)
        repo = db.repos.evidence
        repo.put_group_revision(_group(SCENE_GROUP, 8, EventGroupStatus.CONFIRMED))
        repo.put_record(_scene_record(_scene_estimates()))
        rows = _rows_by_id(core)
        for sibling in OTHER_SCENE_MEMBERS:
            _assert_placeholder_shape(rows[sibling], reason=SCENE_MULTI_REASON)
    finally:
        db.close()


def test_newest_non_scene_record_without_reason_stays_not_yet_estimated(
    tmp_path: Path,
) -> None:
    core, db = _inventory_core(tmp_path)
    try:
        _put_non_scene_null_record(db)
        (entry,) = db.repos.evidence.device_records_from_v3(PLACED_TOILET)
        assert "is_scene_estimate" not in entry
        assert entry["unavailable_reason"] is None
        rows = _rows_by_id(core)
        _assert_placeholder_shape(rows[PLACED_TOILET], reason="not_yet_estimated")
    finally:
        db.close()


def test_newest_scene_record_wins_over_older_non_scene_record(
    tmp_path: Path,
) -> None:
    core, db = _inventory_core(tmp_path)
    try:
        _put_non_scene_null_record(
            db,
            group_id="grp-dev62-older-plain",
            revision=1,
            created_at=T0 + timedelta(minutes=1),
        )
        _put_scene_unknown_record(
            db,
            group_id="grp-dev62-newer-scene",
            revision=1,
            created_at=T0 + timedelta(minutes=2),
        )
        rows = _rows_by_id(core)
        _assert_placeholder_shape(rows[PLACED_TOILET], reason=SCENE_MULTI_REASON)
    finally:
        db.close()


def test_older_scene_record_under_newer_non_scene_null_reason_stays_not_yet_estimated(
    tmp_path: Path,
) -> None:
    core, db = _inventory_core(tmp_path)
    try:
        _put_scene_unknown_record(
            db,
            group_id="grp-dev62-older-scene",
            revision=1,
            created_at=T0 + timedelta(minutes=1),
        )
        _put_non_scene_null_record(
            db,
            group_id="grp-dev62-newer-plain",
            revision=1,
            created_at=T0 + timedelta(minutes=2),
        )
        rows = _rows_by_id(core)
        _assert_placeholder_shape(rows[PLACED_TOILET], reason="not_yet_estimated")
    finally:
        db.close()


def test_missing_failing_or_malformed_evidence_degrades(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    core, db = _inventory_core(tmp_path)
    try:
        def _boom(*_args: Any, **_kwargs: Any) -> Any:
            raise RuntimeError("corrupt evidence read")

        monkeypatch.setattr(db.repos.evidence, "device_records_from_v3", _boom)
        _assert_placeholder_shape(
            _rows_by_id(core)[PLACED_TOILET], reason="not_yet_estimated"
        )

        for entries in (
            [{"unavailable_reason": 123}],
            [{"unavailable_reason": None, "is_scene_estimate": "yes"}],
            ["not-a-mapping"],
            [None],
        ):
            monkeypatch.setattr(
                db.repos.evidence,
                "device_records_from_v3",
                lambda *_a, _entries=entries, **_k: list(_entries),
            )
            _assert_placeholder_shape(
                _rows_by_id(core)[PLACED_TOILET], reason="not_yet_estimated"
            )

        monkeypatch.setattr(db.repos.evidence, "device_records_from_v3", None)
        _assert_placeholder_shape(
            _rows_by_id(core)[PLACED_TOILET], reason="not_yet_estimated"
        )
    finally:
        db.close()
