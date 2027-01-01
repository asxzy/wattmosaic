"""dev.43: ``/devices`` placeholder rows carry the newest concrete record reason.

The dev.41 inventory lists every placed load without a published estimate as
an honest placeholder (``point_w: null``, non-negativity bounds, unknown,
insufficient evidence, method none, ``unavailable_reason:
not_yet_estimated``).  Live dev.42 payloads show that many of those loads do
have stored interpretation records naming a concrete blocker
(``off_transition_identified``, ``shared_ct_mapping_unconfirmed``,
``negative_estimate``, ``multi_light_scene``) that the placeholder row hid.

These failing-first tests pin the read-layer rule: a placeholder consults the
device's newest stored record (never the published snapshot) and reuses that
concrete reason when it has one, keeping every other placeholder field as
before.  Both ``GET /devices`` and ``GET /devices/{id}`` agree because the
reason is chosen while the placeholder is built.  A newest record without a
reason, no records at all, or a missing/failing evidence repository keeps the
existing ``not_yet_estimated`` string.

They also pin the scene sibling flat flag: every member row of a
multi-behavioural scene result read through ``device_records_from_v3`` /
``/devices/{id}/records`` carries flat ``is_scene_estimate: true`` (the strip
negative row and its ``shared_ct_mapping_unconfirmed`` siblings), while
single-behaviour rows (identified OFF, positive, non-scene negative) keep
their previous shape and the nested ``estimate`` dict stays untouched for
siblings.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from wattmosaic_engine.config.settings import EngineConfig
from wattmosaic_engine.contracts import (
    EndpointConfigRevision,
    EventGroupStatus,
    IdentifiabilityStatus,
    InferenceMethod,
    LoadComponent,
    MeasurementEndpoint,
    PhysicalDevice,
)
from wattmosaic_engine.main import EngineCore
from wattmosaic_engine.storage.database import Database

from tests.unit.test_devices_inventory_dev41 import (
    COMPONENT,
    COMPONENT_DEVICE,
    LIGHTS,
    MAIN,
    MAPPED,
    PLACED_BLANK,
    PLACED_TOILET,
    _mapped_estimate,
    _mapping_edge,
    _snapshot,
)
from tests.unit.test_off_transition_identified_dev39 import (
    GROUP as TOILET_GROUP,
)
from tests.unit.test_off_transition_identified_dev39 import (
    HA_OFF,
    IDENTIFIED,
    NEGATIVE,
    TOILET,
    _estimate,
    _put_ha_event,
    _record,
)
from tests.unit.test_off_transition_identified_dev39 import (
    READER as TOILET_READER,
)
from tests.unit.test_off_transition_identified_dev39 import (
    _group as toilet_group,
)
from tests.unit.test_scene_off_transition_dev40 import (
    OTHER_SCENE_MEMBERS,
    SCENE_GROUP,
    STRIP,
    _group,
    _put_scene_ha_events,
    _scene_estimates,
    _scene_record,
    _unknown_member,
)

T0 = datetime(2026, 12, 29, 6, 12, 29, tzinfo=UTC)
SHARED = "shared_ct_mapping_unconfirmed"
SCENE_MULTI_REASON = "multi_light_scene"
EXTRA_DEVICES = (TOILET, STRIP, *OTHER_SCENE_MEMBERS)


def _inventory_core(
    tmp_path: Path, *, place: tuple[str, ...] = EXTRA_DEVICES
) -> tuple[EngineCore, Database]:
    """EngineCore with MAPPED published and every ``place`` subject mapped."""
    path = tmp_path / "concrete.db"
    db = Database(path)
    core = EngineCore(
        EngineConfig(database_path=str(path), ha_token="x", learning_enabled=False),
        db,
        clock=lambda: T0,
    )
    core._wire_v3_services()  # noqa: SLF001 - production start path
    entities = db.repos.entities
    for endpoint_id, scope in ((MAIN, "panel_feed"), (LIGHTS, "circuit")):
        entities.upsert_endpoint(
            MeasurementEndpoint(
                endpoint_id=endpoint_id,
                kind="ct",
                entity_id=f"sensor.{endpoint_id}_power",
                display_name=endpoint_id,
                scope=scope,
                scope_status="candidate",
                enabled=True,
                created_at=T0,
            ).model_dump(mode="json")
        )
        entities.append_endpoint_revision(
            EndpointConfigRevision(
                endpoint_id=endpoint_id,
                revision=1,
                valid_from=T0,
                phase="unknown",
                polarity="normal",
                multiplier=1.0,
                calibration_version="discovery",
                measurement_type="instantaneous",
                declared_by="discovery",
            )
        )
    subjects = (MAPPED, PLACED_TOILET, PLACED_BLANK, *place)
    for subject in subjects:
        entities.upsert_device(
            PhysicalDevice(
                device_id=subject,
                name=subject,
                origin="ha_device",
                created_at=T0,
            )
        )
    entities.upsert_device(
        PhysicalDevice(
            device_id=COMPONENT_DEVICE, name="HVAC Unit", origin="user", created_at=T0
        )
    )
    entities.upsert_component(
        LoadComponent(component_id=COMPONENT, device_id=COMPONENT_DEVICE, name="HVAC Fan")
    )
    versions = core._v3_topology_service().versions  # noqa: SLF001
    from wattmosaic_engine.contracts import EdgeLifecycleV3

    edges = [
        _mapping_edge("m-mapped", "device", MAPPED, EdgeLifecycleV3.CONFIRMED),
        _mapping_edge("m-fan", "component", COMPONENT, EdgeLifecycleV3.CONFIRMED),
        *(
            _mapping_edge(
                f"m-{subject}", "device", subject, EdgeLifecycleV3.CONFIRMED
            )
            for subject in (PLACED_TOILET, PLACED_BLANK, *place)
        ),
    ]
    mvid = versions.propose_mapping(edges, None)
    versions.promote_mapping(mvid, "seed")
    core.snapshot_assembler.restore(_snapshot([_mapped_estimate()]))
    return core, db


def _rows_by_id(core: Any) -> dict[str, Any]:
    return {row.subject_id: row for row in core.devices_v3()}


def _assert_placeholder_shape(row: Any, *, reason: str) -> None:
    assert row.point_w is None
    assert row.bounds.lower_w == 0.0 and row.bounds.upper_w is None
    assert row.bounds.basis == "non_negativity"
    assert row.status == "unknown"
    assert row.identifiability == "insufficient_evidence"
    assert row.method == "none"
    assert all(value is None for value in row.confidence.model_dump().values())
    assert row.source_reader_ids == []
    assert row.evidence_refs == []
    assert row.unavailable_reason == reason


# --------------------------------------------------------------------------- #
# A. Concrete newest-record reason on /devices and /devices/{id}
# --------------------------------------------------------------------------- #


def test_placeholder_reuses_shared_ct_mapping_unconfirmed_from_newest_record(
    tmp_path: Path,
) -> None:
    core, db = _inventory_core(tmp_path)
    try:
        repo = db.repos.evidence
        repo.put_group_revision(_group("grp-shared", 2, EventGroupStatus.CONFIRMED))
        repo.put_record(
            _record(
                2,
                group_id="grp-shared",
                estimates=[_unknown_member(PLACED_TOILET, reason=SHARED)],
            )
        )
        rows = _rows_by_id(core)
        _assert_placeholder_shape(rows[PLACED_TOILET], reason=SHARED)
        assert core.device_v3(PLACED_TOILET) == rows[PLACED_TOILET]
        # A subject with no record keeps the generic reason.
        _assert_placeholder_shape(rows[PLACED_BLANK], reason="not_yet_estimated")
        _assert_placeholder_shape(rows[COMPONENT], reason="not_yet_estimated")
    finally:
        db.close()


def test_placeholder_reuses_off_transition_identified_from_newest_record(
    tmp_path: Path,
) -> None:
    core, db = _inventory_core(tmp_path)
    try:
        _put_ha_event(db, HA_OFF)
        repo = db.repos.evidence
        repo.put_group_revision(toilet_group(TOILET_GROUP, 5))
        repo.put_record(
            _record(
                5,
                estimates=[_estimate(TOILET, point_w=-9.9945, readers=[TOILET_READER])],
            )
        )
        row = _rows_by_id(core)[TOILET]
        _assert_placeholder_shape(row, reason=IDENTIFIED)
        assert core.device_v3(TOILET) == row
        # The stored transition facts stay on the record read, never fabricated
        # onto the placeholder estimate row.
        (record,) = db.repos.evidence.device_records_from_v3(TOILET)
        assert record["unavailable_reason"] == IDENTIFIED
        assert record["transition"] == "off"
        assert "transition" not in row.model_dump()
    finally:
        db.close()


def test_placeholder_reuses_negative_estimate_for_scene_strip(tmp_path: Path) -> None:
    """Dev.65 Rule C: strip keeps ``negative_estimate``; scene siblings read scene.

    The stored scene siblings carry ``shared_ct_mapping_unconfirmed`` with the
    flat scene flag, which the read layer normalises to ``multi_light_scene``.
    """
    core, db = _inventory_core(tmp_path)
    try:
        _put_scene_ha_events(db)
        repo = db.repos.evidence
        repo.put_group_revision(_group(SCENE_GROUP, 8, EventGroupStatus.CONFIRMED))
        repo.put_record(_scene_record(_scene_estimates()))

        rows = _rows_by_id(core)
        _assert_placeholder_shape(rows[STRIP], reason=NEGATIVE)
        assert core.device_v3(STRIP) == rows[STRIP]
        # The scene siblings read the scene blocker (dev.65 Rule C).
        for sibling in OTHER_SCENE_MEMBERS:
            _assert_placeholder_shape(rows[sibling], reason=SCENE_MULTI_REASON)
        # The published mapped row is untouched by stored records.
        assert rows[MAPPED].point_w == 50.0
        assert rows[MAPPED].unavailable_reason is None
    finally:
        db.close()


def test_placeholder_reuses_multi_light_scene_when_newest_record_has_it(
    tmp_path: Path,
) -> None:
    core, db = _inventory_core(tmp_path)
    try:
        repo = db.repos.evidence
        repo.put_group_revision(_group("grp-multi", 2, EventGroupStatus.CONFIRMED))
        repo.put_record(
            _record(
                2,
                group_id="grp-multi",
                estimates=[_unknown_member(STRIP, reason=SCENE_MULTI_REASON)],
            )
        )
        row = _rows_by_id(core)[STRIP]
        _assert_placeholder_shape(row, reason=SCENE_MULTI_REASON)
    finally:
        db.close()


def test_newest_record_without_reason_keeps_not_yet_estimated(tmp_path: Path) -> None:
    core, db = _inventory_core(tmp_path)
    try:
        repo = db.repos.evidence
        repo.put_group_revision(_group("grp-noreason", 2, EventGroupStatus.CONFIRMED))
        repo.put_record(
            _record(
                2,
                group_id="grp-noreason",
                estimates=[_unknown_member(PLACED_TOILET, reason=None)],
            )
        )
        row = _rows_by_id(core)[PLACED_TOILET]
        _assert_placeholder_shape(row, reason="not_yet_estimated")
        # No records at all also stays generic.
        _assert_placeholder_shape(
            _rows_by_id(core)[PLACED_BLANK], reason="not_yet_estimated"
        )
        _assert_placeholder_shape(
            _rows_by_id(core)[COMPONENT], reason="not_yet_estimated"
        )
    finally:
        db.close()


def test_newest_record_wins_over_an_older_concrete_reason(tmp_path: Path) -> None:
    core, db = _inventory_core(tmp_path)
    try:
        repo = db.repos.evidence
        repo.put_group_revision(_group("grp-old", 1, EventGroupStatus.CONFIRMED))
        repo.put_record(
            _record(
                1,
                group_id="grp-old",
                estimates=[_unknown_member(PLACED_TOILET, reason=SHARED)],
            )
        )
        repo.put_record(
            _record(
                2,
                group_id="grp-old",
                previous="rec-grp-old-1",
                estimates=[_unknown_member(PLACED_TOILET, reason=None)],
            )
        )
        row = _rows_by_id(core)[PLACED_TOILET]
        _assert_placeholder_shape(row, reason="not_yet_estimated")
    finally:
        db.close()


def test_missing_or_failing_evidence_repo_degrades_to_not_yet_estimated(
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

        monkeypatch.setattr(
            db.repos.evidence,
            "device_records_from_v3",
            lambda *_a, **_k: [{"unavailable_reason": 123}],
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


def test_concrete_reason_keeps_inventory_ordering_unique_and_http_agreement(
    tmp_path: Path,
) -> None:
    import asyncio

    import aiohttp
    from wattmosaic_engine.api.server import APIServer

    core, db = _inventory_core(tmp_path)
    try:
        _put_scene_ha_events(db)
        repo = db.repos.evidence
        repo.put_group_revision(_group(SCENE_GROUP, 8, EventGroupStatus.CONFIRMED))
        repo.put_record(_scene_record(_scene_estimates()))

        devices = core.devices_v3()
        ids = [d.subject_id for d in devices]
        assert len(ids) == len(set(ids)), ids
        assert devices[0].subject_id == MAPPED
        by_id = {d.subject_id: d for d in devices}
        _assert_placeholder_shape(by_id[STRIP], reason=NEGATIVE)
        for sibling in OTHER_SCENE_MEMBERS:
            _assert_placeholder_shape(by_id[sibling], reason=SCENE_MULTI_REASON)
        # Dev.68 item 449: the persisted snapshot stays untouched, while the
        # /snapshot read view now surfaces every placed concrete-blocked row
        # (parity with /devices) beside the published mapped row.
        assert core.snapshot_assembler.current is not None
        assert [e.subject_id for e in core.snapshot_assembler.current.device_estimates] == [
            MAPPED
        ]
        snap = {e.subject_id: e for e in core.snapshot_v3().device_estimates}
        assert MAPPED in snap
        for sibling in OTHER_SCENE_MEMBERS:
            assert snap[sibling].unavailable_reason == SCENE_MULTI_REASON
        assert snap[STRIP].unavailable_reason == NEGATIVE
        # The generic placeholder subject has no concrete record and stays off.
        assert PLACED_BLANK not in snap
        assert COMPONENT not in snap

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
                    assert listed_by_id[STRIP]["unavailable_reason"] == NEGATIVE
                    assert (
                        listed_by_id[TOILET]["unavailable_reason"]
                        == SCENE_MULTI_REASON
                    )
                    for row in listed:
                        async with session.get(
                            f"{base}/devices/{row['subject_id']}"
                        ) as resp:
                            assert resp.status == 200, row["subject_id"]
                            body = await resp.json()
                            assert body == row
            finally:
                await server.stop()

        asyncio.run(scenario())
    finally:
        db.close()


# --------------------------------------------------------------------------- #
# B. Scene sibling flat flag on device records
# --------------------------------------------------------------------------- #


def test_scene_member_entries_all_carry_flat_is_scene_estimate(
    tmp_path: Path,
) -> None:
    core, db = _inventory_core(tmp_path)
    try:
        _put_scene_ha_events(db)
        repo = db.repos.evidence
        repo.put_group_revision(_group(SCENE_GROUP, 8, EventGroupStatus.CONFIRMED))
        repo.put_record(_scene_record(_scene_estimates()))

        all_members = (STRIP, *OTHER_SCENE_MEMBERS)
        for member in all_members:
            (entry,) = repo.device_records_from_v3(member)
            assert entry["is_scene_estimate"] is True, member
            assert entry["event_group_id"] == SCENE_GROUP
            if member == STRIP:
                assert entry["unavailable_reason"] == NEGATIVE
                # The nested estimate keeps the stored-honest interpretation.
                assert entry["estimate"]["unavailable_reason"] == NEGATIVE
                assert entry["estimate"]["is_scene_estimate"] is True
            else:
                assert entry["unavailable_reason"] == SHARED
                # Sibling estimate dict is not rewritten with a scene flag.
                assert "is_scene_estimate" not in entry["estimate"]
            # /devices/{id}/records agrees with the repository read.
            (via_core,) = core.inference_records(member)
            assert via_core["is_scene_estimate"] is True, member
    finally:
        db.close()


def test_single_behaviour_rows_keep_no_flat_scene_flag(tmp_path: Path) -> None:
    core, db = _inventory_core(tmp_path)
    try:
        _put_ha_event(db, HA_OFF)
        repo = db.repos.evidence
        repo.put_group_revision(toilet_group(TOILET_GROUP, 5))
        repo.put_record(
            _record(
                5,
                estimates=[_estimate(TOILET, point_w=-9.9945, readers=[TOILET_READER])],
            )
        )
        (off_entry,) = repo.device_records_from_v3(TOILET)
        assert off_entry["unavailable_reason"] == IDENTIFIED
        assert "is_scene_estimate" not in off_entry
        assert "is_scene_estimate" not in off_entry["estimate"]
    finally:
        db.close()


def test_single_non_scene_negative_keeps_flat_false(tmp_path: Path) -> None:
    """A stored negative row that is not a scene and not identified OFF."""
    core, db = _inventory_core(tmp_path)
    try:
        repo = db.repos.evidence
        # Stored negative point without an identified joint-delta claim: the
        # read layer renders it as the plain ``negative_estimate`` view.
        negative = _estimate(
            TOILET,
            point_w=-9.5,
            readers=[TOILET_READER],
            refs=[],
            identifiability=IdentifiabilityStatus.INSUFFICIENT_EVIDENCE,
            method=InferenceMethod.NONE,
        )
        repo.put_group_revision(_group("grp-non-scene", 3, EventGroupStatus.CONFIRMED))
        repo.put_record(
            _record(3, group_id="grp-non-scene", estimates=[negative])
        )
        (entry,) = repo.device_records_from_v3(TOILET)
        assert entry["unavailable_reason"] == NEGATIVE
        assert entry["is_scene_estimate"] is False
        assert entry["estimate"]["is_scene_estimate"] is False
        # The placeholder row reuses the concrete stored reason.
        row = _rows_by_id(core)[TOILET]
        _assert_placeholder_shape(row, reason=NEGATIVE)
    finally:
        db.close()


def test_positive_single_record_keeps_no_flat_scene_flag(tmp_path: Path) -> None:
    core, db = _inventory_core(tmp_path)
    try:
        repo = db.repos.evidence
        positive = _estimate(TOILET, point_w=42.0, readers=[TOILET_READER])
        repo.put_group_revision(_group("grp-pos", 3, EventGroupStatus.CONFIRMED))
        repo.put_record(_record(3, group_id="grp-pos", estimates=[positive]))
        (entry,) = repo.device_records_from_v3(TOILET)
        assert entry["point_w"] == pytest.approx(42.0)
        assert "is_scene_estimate" not in entry
        assert "is_scene_estimate" not in entry["estimate"]
        # Dev.44 E2: a confirmed positive numeric record is real evidence and
        # must now surface as a numeric estimate instead of hiding behind
        # ``not_yet_estimated``.  The flat scene flag still stays absent.
        row = _rows_by_id(core)[TOILET]
        assert row.point_w == pytest.approx(42.0)
        assert row.status == "estimated"
        assert row.identifiability == "identifiable"
        assert row.unavailable_reason is None
    finally:
        db.close()
