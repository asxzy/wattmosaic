"""Learning worker ownership, pause/resume gating and truthful status.

The runtime owns *one* :class:`~wattmosaic_engine.learning.worker.LearningWorker`
and attaches it to the loaded backend; the backend never builds or starts a
second one.  Pausing learning closes the worker's scheduling gate and flips the
backend/core switch, so ``/health``, ``/status`` and the backend self-description
all report the same truth.  These tests drive a real :class:`EngineCore` over a
real database, plus the HTTP routes and repository seams that carry the state.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import aiohttp
from wattmosaic_engine.api.server import API_PREFIX, APIServer
from wattmosaic_engine.backend import WattMosaicBackend
from wattmosaic_engine.config.settings import EngineConfig
from wattmosaic_engine.contracts import (
    EvidenceRef,
    FixedSpec,
    IdentifiabilityStatus,
    LearningObservation,
    LevelStat,
    MeasurementEndpoint,
    ModelBasis,
    ModelClass,
    PowerLevelV3,
    PowerModelEvent,
    PowerModelVersion,
    ServiceCommand,
)
from wattmosaic_engine.ingestion.ha_source import ConnectionState
from wattmosaic_engine.learning.worker import InlineExecutor, LearningWorker
from wattmosaic_engine.main import EngineCore
from wattmosaic_engine.storage.database import Database

T0 = datetime(2026, 1, 1, tzinfo=UTC)
TOKEN = "test-token"
HEADERS = {"X-API-Token": TOKEN}


class _Source:
    """Minimal HA source stand-in: connected, no states, no socket."""

    connected = True
    state = ConnectionState.CONNECTED
    last_event_at = None
    unavailable_entities = frozenset()

    async def state_snapshot(self) -> list[dict[str, Any]]:
        return []

    async def registries(self) -> dict[str, Any]:
        return {"entities": [], "devices": []}

    async def start(self, **_kwargs: Any) -> None:
        return None

    async def stop(self) -> None:
        return None

    async def wait_connected(self, timeout: float = 30.0) -> bool:
        return True


def _seed_endpoint(db: Database) -> None:
    endpoint = MeasurementEndpoint(
        endpoint_id="ct_kettle",
        kind="ct",
        entity_id="sensor.kettle_power",
        display_name="Kettle circuit",
        scope="circuit",
        scope_status="candidate",
        enabled=True,
        created_at=T0,
    )
    row = endpoint.model_dump(mode="json")
    row["metadata"] = {}
    db.repos.entities.upsert_endpoint(row)


def _observation(
    index: int,
    *,
    subject: str = "dev-a",
    status: str = "confirmed",
    at: datetime = T0,
    delta_w: float = 60.0,
) -> LearningObservation:
    return LearningObservation(
        observation_id=f"obs-{subject}-{index:04d}",
        subject_kind="device",
        subject_id=subject,
        endpoint_id="ct_kettle",
        event_group_ref=EvidenceRef(kind="event_group", id=f"grp-{index}"),
        transition="active",
        attributes={"note": "x"},
        delta_w=delta_w,
        level_w=None,
        status=status,  # type: ignore[arg-type]
        identifiability=IdentifiabilityStatus.IDENTIFIABLE,
        basis=ModelBasis.DELTA,
        created_at=at,
    )


def _version(subject: str, number: int = 1, at: datetime = T0) -> PowerModelVersion:
    return PowerModelVersion(
        version_id=f"mdl-{subject}-{number}",
        subject_kind="device",
        subject_id=subject,
        number=number,
        model_class=ModelClass.FIXED,
        basis=ModelBasis.DELTA,
        spec=FixedSpec(levels={PowerLevelV3.ACTIVE: LevelStat(median_w=42.0, n=5)}),
        trainer_version="test",
        created_at=at,
    )


def _shutdown(core: EngineCore) -> None:
    worker = getattr(core, "learning_worker", None)
    if worker is not None:
        worker.pause_and_drain()
    background = getattr(core, "background_executor", None)
    if background is not None:
        background.shutdown(wait=True)
    inference = getattr(core, "inference_executor", None)
    if inference is not None:
        inference.shutdown(wait=True)


async def _start(core: EngineCore, *, start_loops: bool = False) -> None:
    core.hasource = _Source()  # type: ignore[assignment]
    await core.start(start_loops=start_loops)


def _engine(
    tmp_path: Path, *, learning_enabled: bool = True, clock: Any = None
) -> tuple[EngineCore, Database]:
    db = Database(tmp_path / "wiring.db")
    _seed_endpoint(db)
    config = EngineConfig(
        database_path=str(tmp_path / "wiring.db"),
        ha_token="not-used",
        learning_enabled=learning_enabled,
    )
    return EngineCore(config, db, clock=clock or (lambda: T0)), db


async def _with_server(
    facade: Any, fn: Any
) -> Any:
    server = APIServer(facade, host="127.0.0.1", port=0, api_token=TOKEN)
    await server.start()
    try:
        async with aiohttp.ClientSession() as session:
            return await fn(session, f"http://127.0.0.1:{server.port}{API_PREFIX}")
    finally:
        await server.stop()


# --------------------------------------------------------------------------- #
# Ownership: one runtime-owned worker, attached to the backend
# --------------------------------------------------------------------------- #


async def test_start_wires_and_attaches_exactly_one_worker(tmp_path: Path) -> None:
    core, db = _engine(tmp_path)
    try:
        assert core.learning_worker is None
        assert core.inference_backend is None

        await _start(core)

        worker = core.learning_worker
        backend = core.inference_backend
        assert isinstance(worker, LearningWorker)
        assert isinstance(backend, WattMosaicBackend)
        assert backend.learning_worker is worker, "the backend must see the runtime's worker"
        assert backend.learning is None, "the retired in-backend pipeline stays None"
        assert backend.learning_available is True
        assert backend.learning_active is True
        assert worker.is_enabled and not worker.is_paused
        # Status reports the worker truthfully rather than a legacy flag.
        status = backend.status()
        assert status["learning"] is True
        assert status["learning_active"] is True
        assert status["learning_effective_state"] == "learning"
        assert status["energy_aggregation"] is True
        assert status["learning_status"]["worker"]["dirty_subjects"] == []
    finally:
        await core.stop()
        _shutdown(core)
        db.close()


async def test_learning_disabled_at_startup_pauses_the_worker(tmp_path: Path) -> None:
    core, db = _engine(tmp_path, learning_enabled=False)
    try:
        await _start(core)
        worker = core.learning_worker
        assert worker is not None and worker.is_paused
        assert core.learning_active is False
        assert core.inference_backend.learning_active is False
        assert core.health().learning_active is False
        details = core.health().details["learning_status"]
        assert details["enabled"] is True
        assert details["active"] is False
        assert details["effective_state"] == "off"
        assert core.status()["learning"]["active"] is False
    finally:
        await core.stop()
        _shutdown(core)
        db.close()


async def test_rewiring_does_not_build_a_second_worker(tmp_path: Path) -> None:
    core, db = _engine(tmp_path)
    try:
        await _start(core)
        first = core.learning_worker
        core._wire_v3_services()  # noqa: SLF001 - idempotent rewire
        core._attach_learning_worker()  # noqa: SLF001
        assert core.learning_worker is first
        assert core.inference_backend.learning_worker is first
    finally:
        await core.stop()
        _shutdown(core)
        db.close()


# --------------------------------------------------------------------------- #
# Worker scheduling gate
# --------------------------------------------------------------------------- #


def test_pause_blocks_scheduling_and_keeps_work_queued() -> None:
    observations = [_observation(i) for i in range(4)]
    source = SimpleNamespace(
        observation_by_id={o.observation_id: o for o in observations}.get,
        dirty_subjects=lambda: [],
    )
    worker = LearningWorker(source, executor=InlineExecutor(), clock=lambda: T0)
    worker.pause()
    assert worker.is_paused and not worker.is_enabled

    assert worker.submit_observations(observations) == 1
    assert worker.dirty_subjects == (("device", "dev-a"),)
    assert worker.schedule() is False, "a paused worker must not schedule"
    assert worker.jobs_run == 0

    # resume opens the gate and schedules one drain; a second resume does not
    # schedule a second cycle.
    assert worker.resume() is True
    assert worker.jobs_run == 1
    assert worker.dirty_subjects == ()
    assert worker.resume() is False


def test_pause_mid_cycle_stops_at_subject_boundary() -> None:
    observations = [_observation(i, subject=s) for i, s in enumerate(("dev-a", "dev-b"))]
    source = SimpleNamespace(
        observation_by_id={o.observation_id: o for o in observations}.get,
        dirty_subjects=lambda: [("device", "dev-a"), ("device", "dev-b")],
    )
    worker = LearningWorker(source, executor=InlineExecutor(), clock=lambda: T0)
    worker.start()
    assert worker.dirty_subjects == (("device", "dev-a"), ("device", "dev-b"))

    real_drain = worker.drain

    def drain_then_pause() -> Any:
        # Pause after the first subject has been processed.
        original_train = worker._train_subject  # noqa: SLF001

        def train_once(subject_id: str, entry: Any) -> Any:
            stats = original_train(subject_id, entry)
            worker.pause()
            return stats

        worker._train_subject = train_once  # type: ignore[method-assign]  # noqa: SLF001
        try:
            return real_drain()
        finally:
            worker._train_subject = original_train  # type: ignore[method-assign]  # noqa: SLF001

    report = drain_then_pause()
    assert len(report.trained) == 1
    assert worker.jobs_run == 1
    # The remaining subject stays queued, never dropped.
    assert worker.dirty_subjects == (("device", "dev-b"),)


def test_status_exposes_counters_and_paused_state() -> None:
    observation = _observation(0)
    source = SimpleNamespace(
        observation_by_id={observation.observation_id: observation}.get,
        dirty_subjects=lambda: [],
    )
    worker = LearningWorker(source, executor=InlineExecutor(), clock=lambda: T0)
    initial = worker.status()
    assert initial["dirty_subjects"] == []
    assert initial["jobs_run"] == 0
    assert initial["observations_consumed"] == 0
    assert initial["running"] is False
    assert initial["paused"] is False
    assert initial["enabled"] is True
    assert initial["last_cycle_at"] is None
    assert initial["model_set_id"] is None

    worker.submit_observations([observation])
    assert worker.status()["dirty_subjects"] == ["device:dev-a"]
    worker.pause()
    assert worker.status()["paused"] is True
    assert worker.status()["enabled"] is False


# --------------------------------------------------------------------------- #
# ServiceCommand wiring
# --------------------------------------------------------------------------- #


async def test_pause_and_resume_commands_flip_switch_and_gate(tmp_path: Path) -> None:
    core, db = _engine(tmp_path)
    try:
        try:
            await _start(core)
            worker = core.learning_worker
            assert worker is not None

            paused = await core.command(ServiceCommand(command="pause_learning"))
            assert paused.ok is True
            assert paused.detail == "learning paused"
            assert worker.is_paused
            assert core.learning_active is False
            assert core.inference_backend.learning_active is False
            assert core.health().learning_active is False
            assert core.health().details["learning_status"]["effective_state"] == "off"
            # Queued evidence is kept while paused, not dropped.
            observation = _observation(0)
            core.learning_worker.submit_observations([observation])
            assert worker.status()["dirty_subjects"] == ["device:dev-a"]

            resumed = await core.command(ServiceCommand(command="resume_learning"))
            assert resumed.ok is True
            assert resumed.detail == "learning active"
            assert worker.is_enabled
            assert core.learning_active is True
            assert core.inference_backend.learning_active is True
            assert core.health().learning_active is True
        finally:
            await core.stop()
    finally:
        _shutdown(core)
        db.close()


async def test_learning_commands_without_a_worker_report_unavailable() -> None:
    from wattmosaic_engine.api.facade import StubFacade

    core = EngineCore(
        EngineConfig(database_path=":memory:", ha_token="not-used"),
        StubFacade(),  # type: ignore[arg-type]
    )
    result = await core.command(ServiceCommand(command="start_learning"))
    assert result.ok is False
    assert "unavailable" in (result.detail or "")
    # A paused request with no pipeline is also unavailable, not a false "ok".
    paused = await core.command(ServiceCommand(command="pause_learning"))
    assert paused.ok is False


async def test_set_learning_active_falls_back_when_backend_has_no_setter(tmp_path: Path) -> None:
    db = Database(tmp_path / "fallback.db")

    class _Backend:
        """Backend without ``set_learning_active``; the worker must still gate."""

        learning_active = True
        learning_worker: Any = None

    class _Worker:
        def __init__(self) -> None:
            self.resumed = 0
            self.paused = 0

        def resume(self) -> None:
            self.resumed += 1

        def pause(self) -> None:
            self.paused += 1

        def status(self) -> dict[str, Any]:
            return {"paused": False}

    config = EngineConfig(database_path=str(tmp_path / "fallback.db"), ha_token="not-used")
    core = EngineCore(config, db, clock=lambda: T0)
    backend = _Backend()
    worker = _Worker()
    core.inference_backend = backend
    core.learning_worker = worker  # type: ignore[assignment]

    try:
        result = await core.command(ServiceCommand(command="pause_learning"))
        assert result.ok is True
        assert backend.learning_active is False
        assert core.learning_active is False
        assert worker.paused == 1 and worker.resumed == 0

        result = await core.command(ServiceCommand(command="start_learning"))
        assert result.ok is True
        assert backend.learning_active is True
        assert core.learning_active is True
        assert worker.resumed == 1
    finally:
        db.close()


# --------------------------------------------------------------------------- #
# HTTP carriers: /health and /status
# --------------------------------------------------------------------------- #


async def test_health_and_status_report_the_worker(tmp_path: Path) -> None:
    core, db = _engine(tmp_path)
    try:
        await _start(core)

        async def fn(session: aiohttp.ClientSession, base: str) -> tuple[Any, Any, Any]:
            async with session.get(f"{base}/health", headers=HEADERS) as resp:
                assert resp.status == 200
                health = await resp.json()
            async with session.get(f"{base}/status", headers=HEADERS) as resp:
                assert resp.status == 200
                status = await resp.json()
            assert (await core.command(ServiceCommand(command="pause_learning"))).ok is True
            async with session.get(f"{base}/health", headers=HEADERS) as resp:
                after_health = await resp.json()
            return health, status, after_health

        health, status, after_health = await _with_server(core, fn)
        assert health["learning_active"] is True
        payload = health["details"]["learning_status"]
        assert payload["enabled"] is True and payload["active"] is True
        assert payload["effective_state"] == "learning"
        assert payload["worker"]["paused"] is False
        assert status["learning"]["enabled"] is True
        assert status["learning"]["active"] is True
        assert status["learning"]["effective_state"] == "learning"
        backend_status = status["inference"]["backend_status"]
        assert backend_status["backend"] == "WattMosaicBackend"
        assert backend_status["learning"] is True
        assert backend_status["learning_active"] is True

        assert after_health["learning_active"] is False
        after_payload = after_health["details"]["learning_status"]
        assert after_payload["active"] is False
        assert after_payload["effective_state"] == "off"
        assert after_payload["worker"]["paused"] is True
    finally:
        await core.stop()
        _shutdown(core)
        db.close()


async def test_health_without_a_backend_reports_learning_off(tmp_path: Path) -> None:
    core, db = _engine(tmp_path)
    try:
        health = core.health()
        payload = health.details["learning_status"]
        assert health.learning_active is False
        assert payload["enabled"] is False
        assert payload["active"] is False
        assert payload["effective_state"] == "off"
        assert "No inference backend" in payload["summary"]
        status = core.status()
        assert status["learning"]["enabled"] is False
        assert status["learning"]["active"] is False
        assert status["inference"]["backend_status"] is None
    finally:
        _shutdown(core)
        db.close()


async def test_start_does_not_schedule_a_drain_on_resume(tmp_path: Path) -> None:
    """Startup sync sets the switch directly; only an explicit resume schedules."""
    core, db = _engine(tmp_path)
    try:
        await _start(core)
        worker = core.learning_worker
        assert worker is not None
        worker.submit_observations([_observation(0)])
        # Startup sync must not have drained the dirty set.
        assert worker.jobs_run == 0
        assert worker.dirty_subjects == (("device", "dev-a"),)
    finally:
        await core.stop()
        _shutdown(core)
        db.close()


# --------------------------------------------------------------------------- #
# Shutdown
# --------------------------------------------------------------------------- #


async def test_stop_pauses_and_drains_worker_and_never_wires(tmp_path: Path) -> None:
    core, db = _engine(tmp_path)
    try:
        await _start(core)
        worker = core.learning_worker
        assert worker is not None
        await core.stop()
        assert worker.is_paused
        assert worker.is_running is False
        assert worker.dirty_subjects == ()
    finally:
        _shutdown(core)
        db.close()

    # An engine that never started has no services and stop() must not create any.
    idle, idle_db = _engine(tmp_path / "idle")
    try:
        await idle.stop()
        assert idle.learning_worker is None
        assert idle.version_service is None
    finally:
        idle_db.close()


# --------------------------------------------------------------------------- #
# Repository seams used by the worker
# --------------------------------------------------------------------------- #


def test_observation_by_id_decodes_json_columns(tmp_path: Path) -> None:
    db = Database(tmp_path / "obs.db")
    try:
        repo = db.repos.learning
        observation = _observation(0)
        assert repo.put_observation(observation) is True
        assert repo.put_observation(observation) is False
        row = repo.observation_by_id(observation.observation_id)
        assert row is not None
        assert row["event_group_ref"] == {"kind": "event_group", "id": "grp-0"}
        assert row["attributes"] == {"note": "x"}
        # Raw storage columns remain on the row; the contract coerces them away.
        assert "event_group_ref_json" in row and "attributes_json" in row
        assert repo.observation_by_id("obs-missing") is None

        # The worker maps a confirmed observation id through the repository.
        worker = LearningWorker(repo, executor=InlineExecutor(), clock=lambda: T0)
        assert worker.submit([observation.observation_id]) == 1
        assert worker.dirty_subjects == (("device", "dev-a"),)
        assert worker.status()["dirty_subjects"] == ["device:dev-a"]
        assert worker.submit(["obs-missing"]) == 0
    finally:
        db.close()


def test_worker_restart_derives_dirty_subjects_from_repository(tmp_path: Path) -> None:
    db = Database(tmp_path / "restart.db")
    try:
        repo = db.repos.learning
        repo.put_observation(_observation(0, subject="dev-a", at=T0))
        repo.put_observation(_observation(1, subject="dev-b", at=T0, status="provisional"))
        version = _version("dev-a", 1, at=T0)
        db.repos.models.append_version(version)

        first = LearningWorker(repo, executor=InlineExecutor(), clock=lambda: T0)
        first.start()
        # No active version for dev-a and a provisional obs for dev-b: only dev-a.
        assert first.dirty_subjects == (("device", "dev-a"),)
        first.drain()
        assert first.jobs_run == 1
        assert first.observations_consumed == 1
        assert first.dirty_subjects == ()

        # Activating a version older than the observation keeps it dirty; a
        # newer observation after the active version becomes dirty again.
        db.repos.models.append_event(
            PowerModelEvent(
                version_id=version.version_id,
                event="activated",
                reason="test",
                at=T0 + timedelta(seconds=1),
            )
        )
        assert repo.dirty_subjects() == []

        repo.put_observation(_observation(2, subject="dev-a", at=T0 + timedelta(seconds=5)))
        second = LearningWorker(repo, executor=InlineExecutor(), clock=lambda: T0)
        second.start()
        assert second.dirty_subjects == (("device", "dev-a"),)
    finally:
        db.close()


def test_worker_status_model_set_id_after_activation(tmp_path: Path) -> None:
    db = Database(tmp_path / "modelset.db")
    try:
        from wattmosaic_engine.models.registry import DatabaseModelRepository, Registry

        registry = Registry(DatabaseModelRepository(db), clock=lambda: T0)
        registry.refresh()
        version = _version("dev-a", 1, at=T0)
        registry.propose(version, reason="declared")
        registry.activate(version.version_id, reason="test")
        repo = db.repos.learning
        worker = LearningWorker(repo, registry=registry, executor=InlineExecutor(), clock=lambda: T0)
        status = worker.status()
        assert status["model_set_id"] is not None
        assert status["model_set_id"] == registry.model_set_id
    finally:
        db.close()


# --------------------------------------------------------------------------- #
# Publish gate: confirmed + active + enabled only
# --------------------------------------------------------------------------- #


class _RecordingWorker:
    def __init__(self, *, enabled: bool) -> None:
        self.is_enabled = enabled
        self.submitted: list[Any] = []
        self.scheduled = 0

    def submit_observations(self, observations: Any) -> int:
        self.submitted.append(list(observations))
        return 1

    def schedule(self) -> bool:
        self.scheduled += 1
        return True


def _minimal_result(status: str) -> Any:
    return SimpleNamespace(
        result_id="res-1",
        group_id="grp-1",
        computed_at=T0,
        status=status,
        versions=None,
        event_group_id=None,
        device_estimates=[],
        group_estimates=[],
        reader_deltas=[],
    )


async def test_publish_submits_learning_only_when_confirmed_and_active(tmp_path: Path) -> None:
    core, db = _engine(tmp_path)
    try:
        core._publishable = lambda result: result  # type: ignore[method-assign]  # noqa: SLF001
        core._persist_group_evidence = lambda *a, **k: None  # type: ignore[method-assign]  # noqa: SLF001
        core._remember_inferred = lambda *a, **k: None  # type: ignore[method-assign]  # noqa: SLF001
        core.matrix_updater = None
        core.snapshot_assembler = None
        worker = _RecordingWorker(enabled=True)
        core.learning_worker = worker  # type: ignore[assignment]
        core.learning_active = True

        # A confirmed result with learning active schedules one drain.
        core._publish_group_result(  # noqa: SLF001
            SimpleNamespace(group_id="grp-1"), _minimal_result("confirmed"), {"operator": None}
        )
        assert worker.scheduled == 1
        assert worker.submitted == [[]]

        # A provisional result never feeds learning.
        core._publish_group_result(  # noqa: SLF001
            SimpleNamespace(group_id="grp-2"), _minimal_result("provisional"), {"operator": None}
        )
        assert worker.scheduled == 1

        # Paused learning queues nothing at all.
        core.learning_active = False
        core._publish_group_result(  # noqa: SLF001
            SimpleNamespace(group_id="grp-3"), _minimal_result("confirmed"), {"operator": None}
        )
        assert worker.scheduled == 1
        assert len(worker.submitted) == 1

        # A worker whose gate was closed independently is not scheduled either.
        core.learning_active = True
        worker.is_enabled = False
        core._publish_group_result(  # noqa: SLF001
            SimpleNamespace(group_id="grp-4"), _minimal_result("confirmed"), {"operator": None}
        )
        assert worker.scheduled == 1
    finally:
        db.close()


def test_backend_status_without_a_worker_reports_learning_off() -> None:
    backend = WattMosaicBackend(learning_enabled=True)
    status = backend.status()
    assert status["learning"] is False
    assert status["learning_active"] is False
    assert status["learning_effective_state"] == "off"
    assert status["learning_status"]["enabled"] is False

    backend.set_learning_active(True)
    assert backend.learning_active is True
    assert backend.learning_available is False
    assert backend.status()["learning"] is False


def test_backend_close_flushes_energy() -> None:
    class _Aggregator:
        def __init__(self) -> None:
            self.flushed = 0

        def flush(self, now: Any = None) -> list[Any]:
            self.flushed += 1
            return []

    backend = WattMosaicBackend()
    aggregator = _Aggregator()
    backend.aggregator = aggregator
    backend.close()
    assert aggregator.flushed == 1
