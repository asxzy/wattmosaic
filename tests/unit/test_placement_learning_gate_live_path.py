"""L4 learning gate wired into the confirmed publish path (design §9, AT-07).

The ordered gate (``learning.sample_filter.evaluate_gate``) and the group-only
builder (``learning.observations.build_group_observations``) existed and were
unit-tested, but the runtime's confirmed-group publish path bypassed them: it
handed every device observation straight to S18/worker, persisted no rejected or
provisional rows with a reason, never produced group-only evidence, and the
backend's ``LearningMixin.learning_status`` reported zero counters because no
``LearningAccounting`` was wired.

These tests drive a real ``EngineCore`` over a real database with a real
``LearningWorker`` and pin the intake behaviour end to end.
"""

from __future__ import annotations

import pytest
from wattmosaic_engine.contracts import (
    Bounds,
    DataQualityReport,
    DeviceGroupEstimate,
    EventGroupStatus,
    IdentifiabilityStatus,
    JointInferenceResult,
)
from wattmosaic_engine.learning.observations import build_group_observations

from tests.unit.test_placement_learning_live_path import (
    _confirmed_toggle,
    _learning_core,
    _shutdown,
)
from tests.unit.test_v1b_runtime_regressions import T0


def test_degraded_reader_quality_rejects_the_observation_with_a_reason() -> None:
    """Design §9 step 1: degraded quality (< 0.80) is not learned from."""
    core, now, worker = _learning_core({"lamp": "ct_a"})
    try:
        core.latest_quality = DataQualityReport(
            timestamp=T0, overall_score=0.6, channels={"ct_a": {"score": 0.6}}
        )
        _confirmed_toggle(
            core,
            now,
            entity="light.lamp",
            from_state="off",
            to_state="on",
            delta_w=45.0,
        )

        rows = core.db.repos.learning.observations("lamp")
        assert len(rows) == 1
        row = rows[0]
        assert row["status"] == "rejected"
        assert row["rejection_reason"] == "measurement_quality"
        assert row["attributes"]["gate_note"] == "gate_rejected:measurement_quality"

        # The worker never trains on a rejected observation.
        assert worker.dirty_subjects == ()
        assert worker.jobs_run == 0

        # Accounting exposes the rejection per reason through learning status.
        worker.pause()  # avoid an empty scheduled drain flipping state
        from wattmosaic_engine.backend import WattMosaicBackend

        backend = WattMosaicBackend(learning_enabled=True)
        backend.attach_learning_worker(worker)
        backend.learning_accounting = core.learning_accounting
        status = backend.learning_status()
        assert status["samples_seen"] == 1
        assert status["samples_accepted"] == 0
        assert status["rejection_reasons"] == {"measurement_quality": 1}
        assert status["effective_state"] == "blocked"
        assert status["blocked_by"] == "observed_rejections"
    finally:
        _shutdown(core)


def test_suspected_change_relationship_holds_the_observation_provisional() -> None:
    """Design §9 step 5: a SUSPECTED_CHANGE relationship is provisional."""
    core, now, worker = _learning_core({"lamp": "ct_a"})
    try:
        versions = core.version_service.current()
        mapping_edges = core.db.repos.mapping.mapping_edges(
            versions.mapping_version_id
        )
        edge = next(
            row
            for row in mapping_edges
            if row["subject_id"] == "lamp" and row["endpoint_id"] == "ct_a"
        )
        core.version_service.mark_suspected("evt-lamp", [], [edge["mapping_edge_id"]])

        _confirmed_toggle(
            core,
            now,
            entity="light.lamp",
            from_state="off",
            to_state="on",
            delta_w=45.0,
        )

        rows = core.db.repos.learning.observations("lamp")
        assert len(rows) == 1
        row = rows[0]
        assert row["status"] == "provisional"
        assert row["rejection_reason"] == "relationship_suspected_change"
        assert row["attributes"]["gate_note"] == (
            "gate_rejected:relationship_suspected_change"
        )
        assert worker.dirty_subjects == ()
        assert worker.jobs_run == 0
    finally:
        _shutdown(core)


def test_unknown_alternative_share_reaches_the_gate() -> None:
    """Design §9 step 4: a high unknown-alternative share rejects the sample."""
    core, now, worker = _learning_core({"lamp": "ct_a"})
    try:
        published = _confirmed_toggle(
            core,
            now,
            entity="light.lamp",
            from_state="off",
            to_state="on",
            delta_w=45.0,
        )
        result, bundle = published[-1]
        group = bundle["group"]
        # Rebuild the bundle with a high unknown share for the reader's scope.
        operator = bundle["operator"]
        observations = core._learning_observations(result, group, bundle)  # noqa: SLF001
        share_inputs = core._unknown_share_for_subject(  # noqa: SLF001
            result, group, operator, observations
        )
        assert share_inputs["lamp"] is not None
        assert share_inputs["lamp"] < 0.2

        forced = result.model_copy(
            update={
                "unknown_estimates": [
                    est.model_copy(update={"delta_w": 40.0})
                    for est in result.unknown_estimates
                ]
            }
        )
        # A fresh event group id would collide on observation ids; clear the row
        # by using a different group id on the forced result and the group.
        new_group = group.model_copy(
            update={
                "group_id": "grp-forced-unknown",
                "revision": 1,
                "status": EventGroupStatus.CONFIRMED,
            }
        )
        forced = forced.model_copy(
            update={
                "event_group_id": "grp-forced-unknown",
                "versions": result.versions,
            }
        )
        core._record_learning_observations(  # noqa: SLF001
            core._learning_observations(forced, new_group, bundle),  # noqa: SLF001
            group=new_group,
            result=forced,
            bundle=bundle,
        )
        rows = core.db.repos.learning.observations("lamp")
        assert len(rows) == 2
        rejected = [r for r in rows if r["status"] == "rejected"]
        assert len(rejected) == 1
        assert rejected[0]["rejection_reason"] == "unknown_alternative_share"
        assert operator is not None
    finally:
        _shutdown(core)


def test_group_only_evidence_is_persisted_but_never_dirties_the_worker() -> None:
    """AT-07 learning side: a non-separable group feeds the group only."""
    core, now, worker = _learning_core({"lamp": "ct_a"})
    try:
        published = _confirmed_toggle(
            core,
            now,
            entity="light.lamp",
            from_state="off",
            to_state="on",
            delta_w=45.0,
        )
        result, bundle = published[-1]
        versions = result.versions
        group_id = "group-l1-l2"
        group_estimate = DeviceGroupEstimate(
            group_id=group_id,
            member_ids=["lamp", "other"],
            point_w=250.0,
            bounds=Bounds(basis="group_sum"),
            identifiability=IdentifiabilityStatus.GROUP_IDENTIFIABLE,
            source_reader_ids=["ct_a"],
            evidence_refs=[],
            versions=versions,
            updated_at=T0,
        )
        grouped = JointInferenceResult(
            event_group_id="grp-group-only",
            event_group_revision=1,
            status=EventGroupStatus.CONFIRMED,
            device_estimates=[],
            group_estimates=[group_estimate],
            unknown_estimates=[],
            candidates=[],
            matches={},
            residual_w_by_reader={},
            versions=versions,
            computed_at=T0,
        )
        group = bundle["group"].model_copy(
            update={
                "group_id": "grp-group-only",
                "status": EventGroupStatus.CONFIRMED,
            }
        )
        # The sparse group-only rows come from the pure builder.
        assert [o.subject_id for o in build_group_observations(grouped, versions, clock=lambda: T0)] == [
            group_id
        ]

        bundle_noop = {
            **bundle,
            "group": group,
        }
        core._publish_group_result(group, grouped, bundle_noop)  # noqa: SLF001

        rows = core.db.repos.learning.observations(group_id)
        assert len(rows) == 1
        row = rows[0]
        assert row["status"] == "confirmed"
        assert row["attributes"]["group_only"] is True
        assert row["attributes"]["member_ids"] == ["lamp", "other"]
        assert row["delta_w"] == pytest.approx(250.0)

        # A group id is never a trainable device subject.
        assert ("device", group_id) not in worker.dirty_subjects
        assert ("device", group_id) not in core.db.repos.learning.dirty_subjects()
        # Restart derivation excludes it too.
        worker.start()
        assert ("device", group_id) not in worker.dirty_subjects
    finally:
        _shutdown(core)


def test_learning_status_reports_runtime_accounting_counters() -> None:
    """``LearningMixin.learning_status`` surfaces the runtime's real counters."""
    core, now, worker = _learning_core({"lamp": "ct_a"})
    try:
        _confirmed_toggle(
            core,
            now,
            entity="light.lamp",
            from_state="off",
            to_state="on",
            delta_w=45.0,
        )
        worker.flush(timeout=5.0)
        from wattmosaic_engine.backend import WattMosaicBackend

        backend = WattMosaicBackend(learning_enabled=True)
        core.inference_backend = backend
        core._attach_learning_worker()  # noqa: SLF001 - attach worker + accounting
        status = core.inference_backend.learning_status()
        assert status["samples_seen"] == 1
        assert status["samples_accepted"] == 1
        assert status["samples_rejected"] == 0
        assert status["effective_state"] == "learning"
        assert "worker" in status
    finally:
        _shutdown(core)


def test_rejected_observation_is_idempotent_and_stays_out_of_training() -> None:
    core, now, worker = _learning_core({"lamp": "ct_a"})
    try:
        core.latest_quality = DataQualityReport(
            timestamp=T0, overall_score=0.1, channels={"ct_a": {"score": 0.1}}
        )
        published = _confirmed_toggle(
            core,
            now,
            entity="light.lamp",
            from_state="off",
            to_state="on",
            delta_w=45.0,
        )
        result, bundle = published[-1]
        core._publish_group_result(bundle["group"], result, bundle)  # noqa: SLF001

        rows = core.db.repos.learning.observations("lamp")
        assert len(rows) == 1
        assert rows[0]["status"] == "rejected"
        # A replay does not double-count the same immutable evidence.
        assert core.learning_accounting.seen == 1
    finally:
        _shutdown(core)
