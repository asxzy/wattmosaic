"""Item 189 (dev.37): a directly-measured plug keeps agreeing across read paths.

A declared single-subject smart plug with a fresh 0.0 W reading used to
disagree between ``/devices`` (snapshot), ``/matrix`` and the Overview:

* the steady report left its null-space share at 1.0, so the MEASURED estimate
  published confidence identifiability 0.0 ("Identifiability score 0%");
* after a later topology/mapping/model-set promotion the matrix neutralised the
  cell (provenance skew) while the snapshot carried the old estimate and its
  old versions forward unchanged.

The chosen rule is to keep the plug estimate live: a fresh direct reading is
re-published under the active triple after real topology/mapping/model-set
changes.  Stale inferred cells still neutralise (item 161), an unchanged steady
pass is still deduplicated, and a true no-op discovery/self-heal cycle still
does no background work.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from wattmosaic_engine.config.settings import EngineConfig
from wattmosaic_engine.contracts import (
    EndpointKind,
    EndpointScope,
    EstimateStatus,
    IdentifiabilityStatus,
    InferenceMethod,
    MeasurementEndpoint,
    ModelBasis,
    ModelClass,
    PowerLevelV3,
    PowerModelVersion,
    ScopeStatus,
    VersionTriple,
)
from wattmosaic_engine.contracts.power_models import FixedSpec, LevelStat
from wattmosaic_engine.devices.service import DeviceService
from wattmosaic_engine.main import EngineCore
from wattmosaic_engine.storage.database import Database

from tests.support.hb17_seed import start_hb17_harness

T0 = datetime(2026, 1, 1, tzinfo=UTC)
TV = "tv"
PLUG = "plug-device"
PLUG_READER = "ct_plug"
ROOT = "ct_main"


def _plug_endpoint() -> MeasurementEndpoint:
    return MeasurementEndpoint(
        endpoint_id=PLUG_READER,
        kind=EndpointKind.SMART_PLUG,
        entity_id="sensor.plug_power",
        scope=EndpointScope.SINGLE_SUBJECT,
        scope_status=ScopeStatus.CONFIRMED,
        scope_subject_id=TV,
        enabled=True,
        created_at=T0,
    )


def _harness(*, plug_value: float = 0.0) -> tuple[Any, list[dict[str, Any]]]:
    observation = [
        {
            "timestamp": (T0 + timedelta(seconds=10)).isoformat(),
            "t_s": 10.0,
            "ha_messages": [],
            "reader_samples": {
                ROOT: {
                    "reader_id": ROOT,
                    "value_w": 500.0,
                    "state_timestamp": (T0 + timedelta(seconds=5)).isoformat(),
                    "received_at": (T0 + timedelta(seconds=5)).isoformat(),
                },
                PLUG_READER: {
                    "reader_id": PLUG_READER,
                    "value_w": plug_value,
                    "state_timestamp": (T0 + timedelta(seconds=5)).isoformat(),
                    "received_at": (T0 + timedelta(seconds=5)).isoformat(),
                },
            },
        }
    ]
    def configure(core: Any) -> None:
        DeviceService(core.db).upsert_endpoint(_plug_endpoint())
        # The seeded HB17 service carries its explicit fixture model-set id;
        # bind it to the runtime's real registry so a model activation (the
        # live path) advances the active triple here too.
        registry = core.model_registry_v3
        if registry is not None:
            core.version_service.bind_model_set(
                lambda: str(registry.model_set_id), registry.model_set_id_at
            )

    harness = start_hb17_harness(
        {"house": None, "observation": observation},
        devices={TV: PLUG_READER},
        parents={PLUG_READER: ROOT},
        configure=configure,
        run=False,
    )
    return harness, observation


# --------------------------------------------------------------------------- #
# 1. The MEASURED estimate's confidence identifiability is 1.0, not 0.0.
# --------------------------------------------------------------------------- #


def test_steady_report_declared_direct_subject_has_no_null_space_share() -> None:
    from wattmosaic_engine.electrical.operator import build_observation_operator
    from wattmosaic_engine.inference.orchestrator import _steady_report
    from tests.support.fakes import FakeMapping, FakeTopology

    class _Est:
        def identities(self) -> dict[Any, float]:
            return {}

        def groups(self) -> dict[str, tuple[str, ...]]:
            return {}

    topology = FakeTopology.from_tree({"ct_main": {"ct_plug": {}}})
    mapping = FakeMapping.from_pairs({("device", TV): "ct_plug"})
    operator = build_observation_operator(
        topology, mapping, None, ("ct_plug", "ct_main"), (("device", TV),), T0
    )
    report = _steady_report(
        operator, None, _Est(), declared_single_subject={("ct_plug", TV)}
    )
    assert report.null_space_share[TV] == pytest.approx(0.0)
    assert report.subjects[TV] == IdentifiabilityStatus.IDENTIFIABLE


def test_steady_measured_zero_reports_identifiability_confidence_one() -> None:
    from wattmosaic_engine.inference.orchestrator import infer_steady
    from wattmosaic_engine.residual.reader_residual import UnknownPriorModel
    from wattmosaic_engine.runtime.interfaces import HeldReading
    from tests.support.fakes import (
        FakeMapping,
        FakeModelSet,
        FakeTopology,
        fake_operator,
    )

    topology = FakeTopology.from_tree({"ct_main": {"ct_plug": {}}})
    mapping = FakeMapping.from_pairs({("device", TV): "ct_plug"})
    op = fake_operator(topology, mapping, ("ct_plug", "ct_main"), (("device", TV),), at=T0)
    triple = VersionTriple(
        topology_version_id="topo-1", mapping_version_id="map-1", model_set_id="mset-1"
    )

    class _Empty:
        def identities(self):
            return {}

        def groups(self):
            return {}

        def group_sums(self):
            return {}

    result = infer_steady(
        {"ct_plug": HeldReading(value=0.0, held_since=T0, last_confirmed_at=T0, state="held")},
        op,
        FakeModelSet(),
        UnknownPriorModel(),
        _Empty(),
        triple,
        lambda: T0,
        declared_single_subject={("ct_plug", TV)},
    )
    estimate = next(e for e in result.device_estimates if e.subject_id == TV)
    assert estimate.status == EstimateStatus.MEASURED
    assert estimate.method == InferenceMethod.DIRECT_READING
    assert estimate.point_w == pytest.approx(0.0)
    assert estimate.identifiability == IdentifiabilityStatus.IDENTIFIABLE
    assert estimate.confidence.identifiability == pytest.approx(1.0)


# --------------------------------------------------------------------------- #
# 2. The runtime read paths agree before and after real promotions.
# --------------------------------------------------------------------------- #


def _promote_topology(core: EngineCore) -> str:
    from wattmosaic_engine.contracts import (
        EdgeEvidence,
        RelationType,
        TopologyEdgeState,
        TopologyEdgeV3,
    )

    svc = core.version_service
    triple = svc.current()
    view = svc.topology_view(triple.topology_version_id)
    edges = list(view.edges())
    edges.append(
        TopologyEdgeV3(
            edge_id="te::declared::ct_main::ct_spare",
            relation=RelationType.CONTAINS,
            source_endpoint_id=ROOT,
            target_endpoint_id="ct_spare",
            lifecycle=TopologyEdgeState.STRUCTURAL,
            declared_by="user",
            beta=1.0,
            beta_basis="unity",
            evidence=EdgeEvidence(support=8, independent_causes=2),
            valid_from=T0,
            pinned=True,
        )
    )
    vid = svc.propose_topology(edges, None)
    svc.promote_topology(vid, "item 189 topology refresh")
    return vid


def _plug_cell(core: EngineCore) -> Any:
    return next(
        c
        for c in core.matrix_payload().cells
        if c.row_id == TV and c.reader_id == PLUG_READER
    )


def test_seed_direct_plug_reports_identifiable_zero_before_promotion() -> None:
    harness, observation = _harness(plug_value=0.0)
    core = harness.core
    try:
        harness.run(observation)
        core._steady_solve(harness.now)
        core.drain_background()

        snapshot = core.snapshot_v3()
        active = core.version_service.current()
        device = next(e for e in snapshot.device_estimates if e.subject_id == TV)
        assert snapshot.versions == active
        assert device.versions == active
        assert device.status == EstimateStatus.MEASURED
        assert device.point_w == pytest.approx(0.0)
        assert device.identifiability == IdentifiabilityStatus.IDENTIFIABLE
        assert device.confidence.identifiability == pytest.approx(1.0)
        # /devices and /devices/{id} read the same snapshot estimates.
        listed = next(d for d in core.devices_v3() if d.subject_id == TV)
        assert listed.point_w == pytest.approx(0.0)
        assert listed.status == EstimateStatus.MEASURED
        assert listed.confidence.identifiability == pytest.approx(1.0)
        assert core.device_v3(TV).versions == active

        cell = _plug_cell(core)
        assert cell.power.measurement_status == EstimateStatus.MEASURED
        assert cell.power.estimated_power_w == pytest.approx(0.0)
        assert cell.identifiability == IdentifiabilityStatus.IDENTIFIABLE
        assert cell.confidence.identifiability == pytest.approx(1.0)
        assert cell.provenance.topology_version_id == active.topology_version_id
        assert cell.provenance.mapping_version_id == active.mapping_version_id
        assert cell.provenance.model_version_id == active.model_set_id
    finally:
        harness.close()


def test_fresh_direct_plug_is_republished_under_the_active_triple() -> None:
    harness, observation = _harness(plug_value=0.0)
    core = harness.core
    try:
        harness.run(observation)
        core._steady_solve(harness.now)
        core.drain_background()
        before = core.version_service.current()

        new_topo = _promote_topology(core)
        assert new_topo != before.topology_version_id
        core.drain_background()
        active = core.version_service.current()
        assert active.topology_version_id == new_topo

        snapshot = core.snapshot_v3()
        assert snapshot.versions == active
        device = next(e for e in snapshot.device_estimates if e.subject_id == TV)
        assert device.versions == active
        assert device.status == EstimateStatus.MEASURED
        assert device.point_w == pytest.approx(0.0)
        assert device.identifiability == IdentifiabilityStatus.IDENTIFIABLE
        assert device.confidence.identifiability == pytest.approx(1.0)
        assert core.device_v3(TV).versions == active

        cell = _plug_cell(core)
        assert cell.power.measurement_status == EstimateStatus.MEASURED
        assert cell.power.estimated_power_w == pytest.approx(0.0)
        assert cell.identifiability == IdentifiabilityStatus.IDENTIFIABLE
        assert cell.confidence.identifiability == pytest.approx(1.0)
        assert cell.provenance.topology_version_id == new_topo
        assert cell.provenance.mapping_version_id == active.mapping_version_id

        detail = core.matrix_cell_detail(TV, PLUG_READER)
        assert detail.cell.power.measurement_status == EstimateStatus.MEASURED
        assert detail.cell.power.estimated_power_w == pytest.approx(0.0)
        assert detail.cell.provenance.topology_version_id == new_topo
        assert detail.uncertainty_reasons == []
        assert detail.confidence_components.identifiability == pytest.approx(1.0)

        payload = core.matrix_payload()
        plug_reader = payload.reader_totals.get(PLUG_READER)
        assert plug_reader is not None
        assert plug_reader.measured_w == pytest.approx(0.0)
        assert snapshot.reconciliation.identified_w == pytest.approx(0.0)
        assert payload.physical_total.measured_w == pytest.approx(0.0)
    finally:
        harness.close()


def test_model_set_change_republishes_direct_plug_under_new_model_set() -> None:
    harness, observation = _harness(plug_value=0.0)
    core = harness.core
    try:
        harness.run(observation)
        core._steady_solve(harness.now)
        core.drain_background()
        before = core.version_service.current().model_set_id

        registry = core.model_registry_v3
        version = registry.propose(
            PowerModelVersion(
                version_id="mdl-tv-1",
                subject_kind="device",
                subject_id=TV,
                number=1,
                model_class=ModelClass.FIXED,
                basis=ModelBasis.DELTA,
                spec=FixedSpec(levels={PowerLevelV3.ACTIVE: LevelStat(median_w=120.0, n=5)}),
                evidence_refs=[],
                trainer_version="test",
                created_at=T0,
            )
        )
        registry.activate(version.version_id)
        core.drain_background()
        active = core.version_service.current()
        assert active.model_set_id != before

        snapshot = core.snapshot_v3()
        device = next(e for e in snapshot.device_estimates if e.subject_id == TV)
        assert snapshot.versions == active
        assert device.versions == active
        assert device.status == EstimateStatus.MEASURED
        assert device.point_w == pytest.approx(0.0)
        assert device.confidence.identifiability == pytest.approx(1.0)

        cell = _plug_cell(core)
        assert cell.provenance.model_version_id == active.model_set_id
        assert cell.power.measurement_status == EstimateStatus.MEASURED
        assert cell.power.estimated_power_w == pytest.approx(0.0)
        assert cell.confidence.identifiability == pytest.approx(1.0)
    finally:
        harness.close()


def test_unchanged_steady_pass_remains_deduplicated() -> None:
    harness, observation = _harness(plug_value=0.0)
    core = harness.core
    try:
        harness.run(observation)
        now = harness.now
        core._steady_solve(now)
        core.drain_background()
        calls = core.infer_steady_calls
        core._steady_solve(now)
        assert core.infer_steady_calls == calls
    finally:
        harness.close()


def test_noop_discovery_apply_does_not_submit_a_refresh_job(tmp_path: Any) -> None:
    """A true no-op discovery apply must not fire promotion hooks or jobs."""
    from tests.unit.test_discovery_apply_idempotent import _core as discovery_core

    core, db, _source = discovery_core(tmp_path)
    try:
        asyncio.run(core.discover_placements(lookback_hours=24, apply=True))
        core.drain_background()
        before = core.background_executor.submitted
        asyncio.run(core.discover_placements(lookback_hours=24, apply=True))
        assert core.background_executor.submitted == before
    finally:
        if core.background_executor is not None:
            core.background_executor.shutdown(wait=False)
        db.close()
