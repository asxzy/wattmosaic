"""dev.44 items 254/256/257 (E1/E4): shared-reader OFF guard + concrete reason.

Live dev.43 payload ``grp-a2863878a479759e`` stored one noisy shared-CT step
(``-0.116 W`` on ``refoss_main_panel_lights_ct1``) as two simultaneous
``off_transition_identified`` rows for two lights (learned 80.9 W and 91.7 W)
with only ``observation`` evidence refs and no HA toggle.  The dev.40 scene
rule only looked at ``ha_event`` refs, so each per-subject estimate passed the
per-row check on its own.

These failing-first tests pin the read-layer rules:

* a stored result whose estimates include two or more distinct ``subject_id``
  negative measured decreases on the same (shared) reader is a scene/shared
  step, even with no ``ha_event`` refs: every member reads ``negative_estimate``
  (never ``off_transition_identified``) on records, event trace and the
  ``/devices`` placeholder;
* a measured identified OFF decrease must be plausible for a load switch-off:
  ``abs(decrease_w)`` must be >= 1.0 W (absolute floor), >= 10% of the subject's
  learned/known ON level when one exists, and >= 3x the step sigma when one is
  known;
* ``snapshot.CONCRETE_RECORD_REASONS`` includes
  ``negative_transition_published_as_unknown`` so ``/devices`` and
  ``/devices/{id}`` can carry the newest record's reason.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from wattmosaic_engine.contracts import (
    EventGroupStatus,
    EvidenceRef,
    FixedSpec,
    LevelStat,
    ModelBasis,
    ModelClass,
    PowerLevelV3,
    PowerModelEvent,
    PowerModelVersion,
)
from wattmosaic_engine.negative_records import (
    NEGATIVE_ESTIMATE_REASON,
    OFF_TRANSITION_MIN_DECREASE_W,
    OFF_TRANSITION_MIN_LEVEL_FRACTION,
    OFF_TRANSITION_MIN_SIGMA_MULTIPLE,
    OFF_TRANSITION_REASON,
    is_scene_estimates,
    reinterpret_estimate_dict,
)

from tests.unit.test_devices_concrete_reason_dev43 import (
    PLACED_TOILET,
    _assert_placeholder_shape,
    _inventory_core,
    _rows_by_id,
)
from tests.unit.test_off_transition_identified_dev39 import (
    H0,
    HA_OFF,
    IDENTIFIED,
    NEGATIVE,
    READER,
    THEATER,
    TOILET,
    VANITY,
    _core,
    _estimate,
    _group,
    _record,
)
from tests.unit.test_scene_off_transition_dev40 import _unknown_member

SHARED_STEP = "grp-a2863878a479759e"
PUBLISHED_UNKNOWN = "negative_transition_published_as_unknown"


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #


def _observation_only_negative(
    subject_id: str,
    *,
    point_w: float,
    reader: str = READER,
) -> Any:
    """A stored negative joint-delta estimate with only observation refs."""
    return _estimate(
        subject_id,
        point_w=point_w,
        readers=[reader],
        refs=[EvidenceRef(kind="observation", id=reader)],
    )


def _negative_dict(
    subject_id: str = TOILET,
    *,
    point_w: float = -9.9945,
    reader: str = READER,
) -> dict[str, Any]:
    return _observation_only_negative(
        subject_id, point_w=point_w, reader=reader
    ).model_dump(mode="json")


def _activate_fixed_model(db: Any, subject_id: str, level_w: float) -> None:
    version = PowerModelVersion(
        version_id=f"mdl-{subject_id}-1",
        subject_kind="device",
        subject_id=subject_id,
        number=1,
        model_class=ModelClass.FIXED,
        basis=ModelBasis.DELTA,
        spec=FixedSpec(
            levels={
                PowerLevelV3.ACTIVE: LevelStat(median_w=level_w, mad_w=1.0, n=10)
            }
        ),
        evidence_refs=[],
        trainer_version="dev44-test",
        created_at=H0,
    )
    db.repos.models.append_version(version)
    db.repos.models.append_event(
        PowerModelEvent(
            version_id=version.version_id,
            event="activated",
            reason="dev44 test",
            at=H0,
        )
    )


def _assert_negative_not_off(row: dict[str, Any], *, scene: bool = False) -> None:
    assert row["unavailable_reason"] == NEGATIVE
    assert row["point_w"] is None
    assert row["estimate_status"] == "unknown"
    assert row["identifiability"] == "insufficient_evidence"
    assert row["method"] == "none"
    assert "transition" not in row
    assert "transition_identifiable" not in row
    assert "decrease_w" not in row
    estimate = row["estimate"]
    assert estimate["unavailable_reason"] == NEGATIVE
    assert "transition" not in estimate
    assert "decrease_w" not in estimate
    assert "transition_identifiable" not in estimate
    assert "transition_delta_w" not in estimate
    assert row.get("is_scene_estimate") is scene


# --------------------------------------------------------------------------- #
# 1. Shared reader two-subject step without HA refs is a scene
# --------------------------------------------------------------------------- #


def test_shared_reader_two_negative_subjects_without_ha_refs_is_scene() -> None:
    values = [
        _negative_dict(VANITY, point_w=-0.11613240054570893),
        _negative_dict(THEATER, point_w=-0.11613240054570893),
    ]
    assert is_scene_estimates(values) is True
    for value in values:
        out = reinterpret_estimate_dict(value, scene=True)
        assert out["unavailable_reason"] == NEGATIVE_ESTIMATE_REASON
        assert out["is_scene_estimate"] is True
        for key in ("transition", "transition_identifiable", "decrease_w"):
            assert key not in out


def test_single_negative_subject_alone_stays_identified_off() -> None:
    value = _negative_dict(TOILET, point_w=-9.9945)
    assert is_scene_estimates([value]) is False
    out = reinterpret_estimate_dict(value, scene=False)
    assert out["unavailable_reason"] == OFF_TRANSITION_REASON
    assert out["transition"] == "off"
    assert out["transition_identifiable"] is True
    assert out["decrease_w"] == pytest.approx(9.9945)


def test_two_negative_subjects_on_different_readers_are_not_a_scene() -> None:
    values = [
        _negative_dict(TOILET, point_w=-9.9945, reader="ct_a"),
        _negative_dict(THEATER, point_w=-9.9945, reader="ct_b"),
    ]
    assert is_scene_estimates(values) is False


def test_scene_via_two_distinct_ha_event_refs_unchanged() -> None:
    first = _estimate(
        TOILET,
        point_w=-9.9945,
        refs=[
            EvidenceRef(kind="observation", id=READER),
            EvidenceRef(kind="ha_event", id=HA_OFF),
        ],
    )
    second = _estimate(
        THEATER,
        point_w=-9.9945,
        refs=[
            EvidenceRef(kind="observation", id=READER),
            EvidenceRef(kind="ha_event", id="hae-other-0002"),
        ],
    )
    values = [first.model_dump(mode="json"), second.model_dump(mode="json")]
    assert is_scene_estimates(values) is True
    for value in values:
        assert reinterpret_estimate_dict(value, scene=True)["unavailable_reason"] == NEGATIVE


# --------------------------------------------------------------------------- #
# 2. Shared-reader record end-to-end (grp-a286 shape)
# --------------------------------------------------------------------------- #


def test_shared_reader_two_subject_record_reads_negative_estimate_everywhere(
    tmp_path: Path,
) -> None:
    core, db = _core(tmp_path)
    try:
        repo = db.repos.evidence
        repo.put_group_revision(_group(SHARED_STEP, 4, EventGroupStatus.CONFIRMED))
        vanity = _observation_only_negative(VANITY, point_w=-0.11613240054570893)
        theater = _observation_only_negative(THEATER, point_w=-0.11613240054570893)
        record = _record(4, group_id=SHARED_STEP, estimates=[vanity, theater])
        repo.put_record(record)

        for subject in (VANITY, THEATER):
            (row,) = core.inference_records(subject)
            _assert_negative_not_off(row, scene=True)
            direct = repo.device_records_from_v3(subject)[0]
            assert direct["unavailable_reason"] == NEGATIVE
            assert direct["is_scene_estimate"] is True

        payload = core.v3_event(SHARED_STEP)
        assert payload is not None
        shown = payload["records"][-1]["result"]["device_estimates"]
        by_subject = {entry["subject_id"]: entry for entry in shown}
        for subject in (VANITY, THEATER):
            assert by_subject[subject]["unavailable_reason"] == NEGATIVE
            assert "transition" not in by_subject[subject]

        # Stored bytes stay signed and immutable.
        stored = repo.records_for_group(SHARED_STEP)[0]
        assert stored.result.device_estimates[0].point_w == pytest.approx(
            -0.11613240054570893
        )
        raw = json.dumps(stored.result.model_dump(mode="json"))
        assert "0.11613240054570893" in raw
    finally:
        db.close()


def test_shared_reader_record_with_learned_levels_refuses_noise_floor(
    tmp_path: Path,
) -> None:
    core, db = _core(tmp_path)
    try:
        _activate_fixed_model(db, VANITY, 80.9)
        _activate_fixed_model(db, THEATER, 91.7)
        repo = db.repos.evidence
        repo.put_group_revision(_group(SHARED_STEP, 4, EventGroupStatus.CONFIRMED))
        repo.put_record(
            _record(
                4,
                group_id=SHARED_STEP,
                estimates=[
                    _observation_only_negative(VANITY, point_w=-0.11613240054570893),
                    _observation_only_negative(THEATER, point_w=-0.11613240054570893),
                ],
            )
        )
        for subject in (VANITY, THEATER):
            (row,) = core.inference_records(subject)
            assert row["unavailable_reason"] == NEGATIVE
            assert "transition" not in row
    finally:
        db.close()


# --------------------------------------------------------------------------- #
# 3. Noise floor on a single-subject OFF
# --------------------------------------------------------------------------- #


def test_noise_floor_accepts_toilet_off_against_learned_level() -> None:
    out = reinterpret_estimate_dict(
        _negative_dict(TOILET, point_w=-9.994500000000016),
        scene=False,
        known_level_w=9.7,
    )
    assert out["unavailable_reason"] == OFF_TRANSITION_REASON
    assert out["decrease_w"] == pytest.approx(9.994500000000016)


def test_noise_floor_refuses_0116w_against_learned_80_9_and_91_7() -> None:
    for level in (80.9, 91.7):
        out = reinterpret_estimate_dict(
            _negative_dict(VANITY, point_w=-0.11613240054570893),
            scene=False,
            known_level_w=level,
        )
        assert out["unavailable_reason"] == NEGATIVE_ESTIMATE_REASON
        assert "transition" not in out
        assert "decrease_w" not in out


def test_noise_floor_refuses_0116w_without_learned_model() -> None:
    out = reinterpret_estimate_dict(
        _negative_dict(VANITY, point_w=-0.11613240054570893),
        scene=False,
        known_level_w=None,
    )
    assert out["unavailable_reason"] == NEGATIVE_ESTIMATE_REASON
    assert "transition" not in out


def test_noise_floor_accepts_small_genuine_5w_off_against_learned_6w() -> None:
    out = reinterpret_estimate_dict(
        _negative_dict(TOILET, point_w=-5.0),
        scene=False,
        known_level_w=6.0,
    )
    assert out["unavailable_reason"] == OFF_TRANSITION_REASON
    assert out["transition"] == "off"
    assert out["decrease_w"] == pytest.approx(5.0)


def test_noise_floor_boundary_exact_ten_percent_ratio_is_allowed() -> None:
    allowed = reinterpret_estimate_dict(
        _negative_dict(TOILET, point_w=-8.0),
        scene=False,
        known_level_w=80.0,
    )
    assert allowed["unavailable_reason"] == OFF_TRANSITION_REASON
    refused = reinterpret_estimate_dict(
        _negative_dict(TOILET, point_w=-7.99),
        scene=False,
        known_level_w=80.0,
    )
    assert refused["unavailable_reason"] == NEGATIVE_ESTIMATE_REASON


def test_noise_floor_absolute_floor_boundary() -> None:
    at_floor = reinterpret_estimate_dict(
        _negative_dict(TOILET, point_w=-OFF_TRANSITION_MIN_DECREASE_W),
        scene=False,
    )
    assert at_floor["unavailable_reason"] == OFF_TRANSITION_REASON
    below = reinterpret_estimate_dict(
        _negative_dict(TOILET, point_w=-(OFF_TRANSITION_MIN_DECREASE_W - 0.01)),
        scene=False,
    )
    assert below["unavailable_reason"] == NEGATIVE_ESTIMATE_REASON


def test_noise_floor_sigma_boundary_and_invalid_sigma() -> None:
    refused = reinterpret_estimate_dict(
        _negative_dict(TOILET, point_w=-2.9),
        scene=False,
        step_sigma_w=1.0,
    )
    assert refused["unavailable_reason"] == NEGATIVE_ESTIMATE_REASON
    at_boundary = reinterpret_estimate_dict(
        _negative_dict(TOILET, point_w=-3.0),
        scene=False,
        step_sigma_w=1.0,
    )
    assert at_boundary["unavailable_reason"] == OFF_TRANSITION_REASON
    assert OFF_TRANSITION_MIN_SIGMA_MULTIPLE == 3.0
    for sigma in (None, 0.0, -1.0):
        out = reinterpret_estimate_dict(
            _negative_dict(TOILET, point_w=-2.5),
            scene=False,
            step_sigma_w=sigma,
        )
        assert out["unavailable_reason"] == OFF_TRANSITION_REASON, sigma


def test_noise_floor_constants_documented() -> None:
    assert OFF_TRANSITION_MIN_DECREASE_W == 1.0
    assert OFF_TRANSITION_MIN_LEVEL_FRACTION == 0.10
    assert OFF_TRANSITION_MIN_SIGMA_MULTIPLE == 3.0


def test_noise_floor_learned_level_from_record_read_path(tmp_path: Path) -> None:
    core, db = _core(tmp_path)
    try:
        _activate_fixed_model(db, VANITY, 80.9)
        _activate_fixed_model(db, TOILET, 9.7)
        repo = db.repos.evidence
        repo.put_group_revision(_group("grp-noise-vanity", 1, EventGroupStatus.CONFIRMED))
        repo.put_record(
            _record(
                1,
                group_id="grp-noise-vanity",
                estimates=[_observation_only_negative(VANITY, point_w=-0.11613240054570893)],
            )
        )
        repo.put_group_revision(_group("grp-noise-toilet", 1, EventGroupStatus.CONFIRMED))
        repo.put_record(
            _record(
                1,
                group_id="grp-noise-toilet",
                estimates=[_observation_only_negative(TOILET, point_w=-6.899)],
            )
        )
        (vanity,) = core.inference_records(VANITY)
        assert vanity["unavailable_reason"] == NEGATIVE
        assert "transition" not in vanity
        (toilet,) = core.inference_records(TOILET)
        assert toilet["unavailable_reason"] == IDENTIFIED
        assert toilet["transition"] == "off"
        assert toilet["decrease_w"] == pytest.approx(6.899)
        # Event trace agrees with the device records read.
        vanity_event = core.v3_event("grp-noise-vanity")
        assert vanity_event is not None
        shown = vanity_event["records"][-1]["result"]["device_estimates"][0]
        assert shown["unavailable_reason"] == NEGATIVE
        assert "transition" not in shown
    finally:
        db.close()


# --------------------------------------------------------------------------- #
# 4. Positive + negative on one reader: positive untouched
# --------------------------------------------------------------------------- #


def test_one_positive_and_one_negative_on_shared_reader_positive_unaffected() -> None:
    positive = _estimate(TOILET, point_w=8.25, readers=[READER]).model_dump(mode="json")
    negative = _negative_dict(THEATER, point_w=-9.9945)
    values = [positive, negative]
    assert is_scene_estimates(values) is False
    out_positive = reinterpret_estimate_dict(positive, scene=False)
    assert out_positive is positive
    assert out_positive["point_w"] == pytest.approx(8.25)
    assert "transition" not in out_positive
    out_negative = reinterpret_estimate_dict(negative, scene=False)
    assert out_negative["unavailable_reason"] == OFF_TRANSITION_REASON


# --------------------------------------------------------------------------- #
# 5. E4: concrete reason set + /devices list/detail agreement
# --------------------------------------------------------------------------- #


def test_concrete_record_reasons_includes_negative_transition_published_as_unknown() -> None:
    from wattmosaic_engine.core.snapshot import SnapshotMixin

    assert PUBLISHED_UNKNOWN in SnapshotMixin.CONCRETE_RECORD_REASONS
    assert "not_yet_estimated" not in SnapshotMixin.CONCRETE_RECORD_REASONS


def test_placeholder_reuses_negative_transition_published_as_unknown(
    tmp_path: Path,
) -> None:
    core, db = _inventory_core(tmp_path)
    try:
        repo = db.repos.evidence
        repo.put_group_revision(_group("grp-pub-unknown", 2, EventGroupStatus.CONFIRMED))
        repo.put_record(
            _record(
                2,
                group_id="grp-pub-unknown",
                estimates=[_unknown_member(PLACED_TOILET, reason=PUBLISHED_UNKNOWN)],
            )
        )
        row = _rows_by_id(core)[PLACED_TOILET]
        _assert_placeholder_shape(row, reason=PUBLISHED_UNKNOWN)
        detail = core.device_v3(PLACED_TOILET)
        assert detail == row
        assert detail.unavailable_reason == PUBLISHED_UNKNOWN
        # A subject with no record keeps the generic fallback.
        _assert_placeholder_shape(_rows_by_id(core)[TOILET], reason=SHARED_FALLBACK)
    finally:
        db.close()


SHARED_FALLBACK = "not_yet_estimated"


def test_placeholder_for_shared_step_record_is_negative_estimate_for_both(
    tmp_path: Path,
) -> None:
    core, db = _inventory_core(tmp_path, place=(TOILET, VANITY, THEATER))
    try:
        repo = db.repos.evidence
        repo.put_group_revision(_group(SHARED_STEP, 4, EventGroupStatus.CONFIRMED))
        repo.put_record(
            _record(
                4,
                group_id=SHARED_STEP,
                estimates=[
                    _observation_only_negative(VANITY, point_w=-0.11613240054570893),
                    _observation_only_negative(THEATER, point_w=-0.11613240054570893),
                ],
            )
        )
        rows = _rows_by_id(core)
        for subject in (VANITY, THEATER):
            _assert_placeholder_shape(rows[subject], reason=NEGATIVE)
            assert core.device_v3(subject) == rows[subject]
        # Newest off-transition-looking record whose read-layer view is
        # negative_estimate is not shown as identified OFF on the list either.
        assert rows[VANITY].unavailable_reason != IDENTIFIED
        assert rows[THEATER].unavailable_reason != IDENTIFIED
    finally:
        db.close()
