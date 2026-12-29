"""Item 223 (dev.40): a multi-light scene negative row is not an identified OFF.

Item 213 (dev.39) reinterpreted a stored negative device point as
``unavailable_reason = "off_transition_identified"`` when the stored row
claimed a measured identified joint delta backed by a matching observation
ref.  The live 7-light scene ``grp-0ebd1258be9d4513`` (seven hallway/other
lights toggled off together) has a stored negative strip row
(``-170.40797478379042``, ``estimated`` / ``identifiable`` / ``joint_delta``,
observation refs matching its source readers, and the scene's ha_event refs).
That row satisfies every per-row check, so read-time reinterpretation rendered
the 7-light scene as an identified single-light OFF of 170.4 W on the
hallway strip -- while the six other scene members show
``shared_ct_mapping_unconfirmed``.

These failing-first tests pin the owner rule: only a measured decrease from a
single behavioural toggled subject in the result/group may become
``off_transition_identified``.  A result/group with a multi-behavioural scene
(two or more behavioural HA state changes / subjects) stays the honest
``negative_estimate`` unknown with no transition/decrease fields, and both
``GET /events/{gid}`` and ``GET /devices/{id}/records`` take the same
decision.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from wattmosaic_engine.contracts import (
    Bounds,
    DeviceEstimate,
    EstimateStatus,
    EventGroupStatus,
    EvidenceRef,
    IdentifiabilityStatus,
    InferenceMethod,
)

from tests.unit.test_off_transition_identified_dev39 import (
    CONFIDENCE,
    HA_OFF,
    IDENTIFIED,
    NEGATIVE,
    TOILET,
    VT,
    _core,
    _estimate,
    _group,
    _put_ha_event,
    _record,
    _toilet_estimate,
)
from tests.unit.test_off_transition_identified_dev39 import (
    GROUP as TOILET_GROUP,
)
from tests.unit.test_off_transition_identified_dev39 import (
    READER as TOILET_READER,
)

STRIP = "dev_auto_upstairs_hallway_upstairs_hallway_strip_light"
SCENE_GROUP = "grp-0ebd1258be9d4513"
SCENE_REVISION = 10
L2 = "refoss_main_panel_l2"
CT2 = "refoss_main_panel_lights_ct2"
SCENE_EST = -170.40797478379042

#: The seven lights of the live scene, one HA OFF event each.
SCENE_EVENTS: tuple[tuple[str, str], ...] = (
    ("hae-0d844b5f69c12825", "light.great_room_living_room_strip_light"),
    ("hae-9f23efac9a1e206d", "light.great_room_living_room_pot_lights"),
    ("hae-19f8193ef8bd79c9", "light.kitchen_kitchen_bar_strip_light"),
    ("hae-eaa11ca22f1ba705", "light.upstairs_hallway_upstairs_hallway_strip_light"),
    ("hae-26879493f1b25042", "light.kitchen_kitchen_cabinet_strip_light"),
    ("hae-fe9104337e8457a1", "light.master_ensuite_bathroom_master_ensuite_bathroom_strip_lights"),
    ("hae-fe9104337e8457a2", "light.master_bedroom_master_bedroom_main_lights"),
)

OTHER_SCENE_MEMBERS = (
    "dev_auto_basement_bathroom_basement_bathroom_toilet_pot_lights",
    "dev_auto_master_bedroom_master_bedroom_main_lights",
    "dev_auto_north_west_bedroom_north_west_bedroom_main_lights",
    "dev_auto_stairs_stairs_lower_pot_lights",
    "dev_auto_upper_office_upper_office_pot_lights",
    "dev_auto_great_room_great_room_living_room_strip_light",
)


def _put_scene_ha_events(db: Any) -> None:
    for event_id, entity_id in SCENE_EVENTS:
        _put_ha_event(db, event_id, entity_id=entity_id)


def _scene_strip_estimate(
    *,
    ha_refs: list[str] | None = None,
) -> DeviceEstimate:
    """The stored live 7-light scene strip row (pre-dev.37 signed shape)."""
    refs = [
        EvidenceRef(kind="observation", id=L2),
        EvidenceRef(kind="observation", id=CT2),
    ]
    for event_id in ha_refs if ha_refs is not None else [e for e, _ in SCENE_EVENTS]:
        refs.append(EvidenceRef(kind="ha_event", id=event_id))
    return _estimate(
        STRIP,
        point_w=SCENE_EST,
        confidence=CONFIDENCE,
        readers=[L2, CT2],
        refs=refs,
    )


def _unknown_member(
    subject_id: str,
    *,
    refs: list[EvidenceRef] | None = None,
    reason: str | None = "shared_ct_mapping_unconfirmed",
) -> DeviceEstimate:
    """An honest unknown member (null point, no watts)."""
    return DeviceEstimate.model_construct(
        subject_kind="device",
        subject_id=subject_id,
        display_name=None,
        point_w=None,
        bounds=Bounds(lower_w=0.0, upper_w=None, basis="non_negativity"),
        status=EstimateStatus.UNKNOWN,
        identifiability=IdentifiabilityStatus.INSUFFICIENT_EVIDENCE,
        group_id=None,
        level=None,
        method=InferenceMethod.NONE,
        allocation_rule=None,
        confidence={},
        source_reader_ids=[],
        evidence_refs=list(refs or []),
        versions=VT,
        model_version_id=None,
        updated_at=_estimate().updated_at,
        provisional=False,
        unavailable_reason=reason,
    )


def _scene_member(subject_id: str) -> DeviceEstimate:
    """One of the six scene members: honest unknown shared_ct_mapping."""
    return _unknown_member(subject_id)


def _scene_estimates(
    *,
    strip_ha_refs: list[str] | None = None,
    strip: DeviceEstimate | None = None,
    members: tuple[str, ...] = OTHER_SCENE_MEMBERS,
) -> list[DeviceEstimate]:
    return [
        strip if strip is not None else _scene_strip_estimate(ha_refs=strip_ha_refs),
        *(_scene_member(subject) for subject in members),
    ]


def _scene_record(
    estimates: list[DeviceEstimate],
    *,
    revision: int = SCENE_REVISION,
    group_id: str = SCENE_GROUP,
) -> Any:
    return _record(revision, group_id=group_id, estimates=estimates)


def _assert_negative_unknown(row: dict[str, Any]) -> None:
    assert row["point_w"] is None
    assert row["estimate_status"] == "unknown"
    assert row["identifiability"] == "insufficient_evidence"
    assert row["method"] == "none"
    assert row["bounds"] == {
        "lower_w": 0.0,
        "upper_w": None,
        "basis": "non_negativity",
    }
    assert row["confidence"] == {}
    assert row["unavailable_reason"] == NEGATIVE
    assert "transition" not in row
    assert "transition_identifiable" not in row
    assert "decrease_w" not in row
    estimate = row["estimate"]
    assert estimate["point_w"] is None
    assert estimate["unavailable_reason"] == NEGATIVE
    assert "transition" not in estimate
    assert "transition_identifiable" not in estimate
    assert "decrease_w" not in estimate
    assert "transition_delta_w" not in estimate


# --------------------------------------------------------------------------- #
# 1. Live 7-light scene shape
# --------------------------------------------------------------------------- #


def test_live_seven_light_scene_negative_strip_row_stays_negative_estimate(
    tmp_path: Path,
) -> None:
    core, db = _core(tmp_path)
    try:
        _put_scene_ha_events(db)
        repo = db.repos.evidence
        repo.put_group_revision(_group(SCENE_GROUP, 8, EventGroupStatus.CONFIRMED))
        record = _scene_record(_scene_estimates())
        repo.put_record(record)

        (row,) = core.inference_records(STRIP)
        assert row["record_id"] == record.record_id
        assert row["event_group_id"] == SCENE_GROUP
        _assert_negative_unknown(row)

        payload = core.v3_event(SCENE_GROUP)
        assert payload is not None
        shown = payload["records"][-1]["result"]["device_estimates"]
        strip = next(e for e in shown if e["subject_id"] == STRIP)
        assert strip["point_w"] is None
        assert strip["unavailable_reason"] == NEGATIVE
        assert "transition" not in strip
        assert "transition_identifiable" not in strip
        assert "decrease_w" not in strip
        assert "transition_delta_w" not in strip
        for member in shown:
            if member["subject_id"] == STRIP:
                continue
            assert member["unavailable_reason"] == "shared_ct_mapping_unconfirmed"
        # Stored raw bytes stay signed and immutable.
        stored = repo.records_for_group(SCENE_GROUP)
        assert stored[0].result.device_estimates[0].point_w == pytest.approx(SCENE_EST)
    finally:
        db.close()


# --------------------------------------------------------------------------- #
# 2. Single-light toilet shape still identified OFF
# --------------------------------------------------------------------------- #


def test_single_light_toilet_still_identified_off(tmp_path: Path) -> None:
    core, db = _core(tmp_path)
    try:
        _put_ha_event(db, HA_OFF)
        repo = db.repos.evidence
        repo.put_group_revision(_group(TOILET_GROUP, 5))
        repo.put_record(_record(5, estimates=[_toilet_estimate()]))

        (row,) = core.inference_records(TOILET)
        assert row["unavailable_reason"] == IDENTIFIED
        assert row["transition"] == "off"
        assert row["transition_identifiable"] is True
        assert row["decrease_w"] == pytest.approx(9.994500000000016)

        payload = core.v3_event(TOILET_GROUP)
        assert payload is not None
        estimate = payload["records"][-1]["result"]["device_estimates"][0]
        assert estimate["unavailable_reason"] == IDENTIFIED
        assert estimate["transition"] == "off"
        assert estimate["decrease_w"] == pytest.approx(9.994500000000016)
    finally:
        db.close()


# --------------------------------------------------------------------------- #
# 3. Two behavioural estimates in one result is a scene
# --------------------------------------------------------------------------- #


def test_two_device_estimates_with_ha_event_refs_are_a_scene(tmp_path: Path) -> None:
    core, db = _core(tmp_path)
    try:
        _put_ha_event(db, HA_OFF)
        other_event = "hae-scene-other-0002"
        _put_ha_event(db, other_event, entity_id="light.other_scene_light")
        repo = db.repos.evidence
        repo.put_group_revision(_group("grp-two-refs", 1))
        strip = _scene_strip_estimate(ha_refs=[HA_OFF])
        other = _unknown_member(
            "dev_auto_other_light",
            refs=[EvidenceRef(kind="ha_event", id=other_event)],
            reason=None,
        )
        repo.put_record(
            _record(1, group_id="grp-two-refs", estimates=[strip, other])
        )

        (row,) = core.inference_records(STRIP)
        _assert_negative_unknown(row)
        payload = core.v3_event("grp-two-refs")
        assert payload is not None
        estimate = payload["records"][-1]["result"]["device_estimates"][0]
        assert estimate["unavailable_reason"] == NEGATIVE
        assert "transition" not in estimate
        assert "decrease_w" not in estimate
    finally:
        db.close()


# --------------------------------------------------------------------------- #
# 4. One negative behaviour + non-behavioural unknown members: OFF allowed
# --------------------------------------------------------------------------- #


def test_single_behavioural_negative_with_non_behavioural_members_is_off(
    tmp_path: Path,
) -> None:
    core, db = _core(tmp_path)
    try:
        _put_ha_event(db, HA_OFF)
        repo = db.repos.evidence
        repo.put_group_revision(_group("grp-single-plus-unknown", 1))
        negative = _estimate(
            TOILET,
            point_w=-9.994500000000016,
            confidence=CONFIDENCE,
            refs=[
                EvidenceRef(kind="observation", id=TOILET_READER),
                EvidenceRef(kind="ha_event", id=HA_OFF),
            ],
        )
        unknown = _unknown_member("dev_auto_unrelated_unknown")
        repo.put_record(
            _record(
                1,
                group_id="grp-single-plus-unknown",
                estimates=[negative, unknown],
            )
        )

        (row,) = core.inference_records(TOILET)
        assert row["unavailable_reason"] == IDENTIFIED
        assert row["transition"] == "off"
        assert row["transition_identifiable"] is True
        assert row["decrease_w"] == pytest.approx(9.994500000000016)

        payload = core.v3_event("grp-single-plus-unknown")
        assert payload is not None
        estimate = payload["records"][-1]["result"]["device_estimates"][0]
        assert estimate["unavailable_reason"] == IDENTIFIED
        assert estimate["transition"] == "off"
        assert estimate["decrease_w"] == pytest.approx(9.994500000000016)
    finally:
        db.close()


# --------------------------------------------------------------------------- #
# 5. Both read surfaces agree (scene and toilet)
# --------------------------------------------------------------------------- #


def test_events_and_device_records_agree_for_scene_and_toilet(
    tmp_path: Path,
) -> None:
    core, db = _core(tmp_path)
    try:
        _put_scene_ha_events(db)
        _put_ha_event(db, HA_OFF)
        repo = db.repos.evidence
        repo.put_group_revision(_group(SCENE_GROUP, 8, EventGroupStatus.CONFIRMED))
        repo.put_group_revision(_group(TOILET_GROUP, 5))
        repo.put_record(_scene_record(_scene_estimates()))
        repo.put_record(_record(5, estimates=[_toilet_estimate()]))

        # Scene: /devices/{id}/records (core + direct repo) and /events/{gid}.
        scene_device = core.inference_records(STRIP)[0]
        scene_direct = repo.device_records_from_v3(STRIP)[0]
        scene_event_payload = core.v3_event(SCENE_GROUP)
        assert scene_event_payload is not None
        scene_event = next(
            e
            for e in scene_event_payload["records"][-1]["result"]["device_estimates"]
            if e["subject_id"] == STRIP
        )
        for row in (scene_device, scene_direct):
            _assert_negative_unknown(row)
        assert scene_event["point_w"] is None
        assert scene_event["unavailable_reason"] == scene_device["unavailable_reason"]
        assert scene_event["unavailable_reason"] == NEGATIVE
        assert "transition" not in scene_event
        assert "decrease_w" not in scene_event
        assert "transition_identifiable" not in scene_event

        # Toilet: both surfaces agree on identified OFF.
        toilet_device = core.inference_records(TOILET)[0]
        toilet_direct = repo.device_records_from_v3(TOILET)[0]
        toilet_event_payload = core.v3_event(TOILET_GROUP)
        assert toilet_event_payload is not None
        toilet_event = toilet_event_payload["records"][-1]["result"][
            "device_estimates"
        ][0]
        for row in (toilet_device, toilet_direct):
            assert row["unavailable_reason"] == IDENTIFIED
            assert row["transition"] == "off"
            assert row["transition_identifiable"] is True
            assert row["decrease_w"] == pytest.approx(9.994500000000016)
        assert toilet_event["unavailable_reason"] == IDENTIFIED
        assert toilet_event["transition"] == "off"
        assert toilet_event["transition_identifiable"] is True
        assert toilet_event["decrease_w"] == pytest.approx(9.994500000000016)
        assert "-9.9945" not in json.dumps(
            {
                k: v
                for k, v in toilet_device.items()
                if k not in ("bounds", "estimate", "device_estimates")
            }
        )
    finally:
        db.close()
