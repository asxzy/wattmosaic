"""A restart must resume P3 from persisted reader state, not from raw capture.

Live defect (2026-12-22, App 0.3.0-dev.9).  The default App options set
``raw_capture_days: 0`` on purpose (ADR-0042: the HA recorder is the production
history), so ``ct_samples`` is empty.  ``_warm_start_readers`` seeds P2 from
``ct_samples`` only, so after a restart it seeded nothing and P3 sat in the
``sigma_warmup_samples`` (64) gate for ~19 minutes at HA's ~18 s CT cadence --
no step was detectable for half an hour, and the 14:00:28Z basement-light toggle
fell inside that blind window.

P2 already owns a checksummed ``reader_state_v1`` snapshot
(:meth:`ReaderStateStore.snapshot_state` / :meth:`ReaderStateStore.restore_state`)
and ``SamplesRepository.put_reader_state`` / ``get_reader_state`` to store it in
``engine_state``; the runtime called neither.  These tests pin the runtime
contract:

1. the state is persisted periodically (off the fast path and off the loop) and
   on clean shutdown, after the last samples are ingested;
2. a restart restores it, primes P3, and detects a real step immediately;
3. stale / corrupt / wrong-version / unknown-reader / disabled-reader state is
   ignored safely, without raising and without priming that reader;
4. restoration is per reader;
5. the ``ct_samples`` warm start still works and nothing is double counted;
6. a flat restart opens no SUSPECT, and a real step keeps its magnitude;
7. the blob stays bounded (a few KB per reader, independent of history).

Synthetic ids only; no live install data.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from wattmosaic_engine.config.settings import EngineConfig
from wattmosaic_engine.contracts import MeasurementBasis, MeasurementType, ReaderMeasurement
from wattmosaic_engine.ingestion.ha_source import ConnectionState
from wattmosaic_engine.main import EngineCore
from wattmosaic_engine.realtime.detection import DetectorState
from wattmosaic_engine.storage.database import Database

T0 = datetime(2026, 12, 22, 13, 20, 0, tzinfo=UTC)
CADENCE_S = 18.0
READER = "refoss_main_panel_lights_ct1"
OTHER = "refoss_main_panel_meter_l1"
ENTITY = "sensor.refoss_lights_ct1_power"

#: A realistic addon restart: the engine is down for a while, so the restored
#: level is minutes old (still inside the restore window).
RESTART_GAP_S = 20.0 * 60.0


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


def _reading(
    at: datetime,
    watts: float | None,
    seq: int,
    *,
    reader: str = READER,
) -> ReaderMeasurement:
    return ReaderMeasurement(
        reader_id=reader,
        observed_at=at,
        received_at=at,
        active_power_w=watts,
        sequence=seq,
        phase="unknown",
        measurement_type=MeasurementType.INSTANTANEOUS,
        calibration_version="discovery",
        measurement_basis=MeasurementBasis.CT_MEASURED.value,
    )


def _seed_endpoint(db: Database, reader: str = READER, entity: str = ENTITY) -> None:
    db.repos.entities.upsert_endpoint(
        {
            "endpoint_id": reader,
            "kind": "ct",
            "entity_id": entity,
            "scope": "circuit",
            "scope_status": "candidate",
            "enabled": True,
            "created_at": T0 - timedelta(days=1),
        }
    )


def _core(db: Database, now: list[datetime], **overrides: Any) -> EngineCore:
    config = EngineConfig(
        database_path=str(db.path),
        ha_token="x",
        # The production default (ADR-0042): no raw CT capture.
        raw_capture_days=0,
    )
    for key, value in overrides.items():
        setattr(config, key, value)
    core = EngineCore(config, db, clock=lambda: now[0])
    core.hasource = _Source()  # type: ignore[assignment]
    return core


def _shutdown(core: EngineCore) -> None:
    background = getattr(core, "background_executor", None)
    if background is not None:
        background.shutdown(wait=True)
    inference = getattr(core, "inference_executor", None)
    if inference is not None:
        inference.shutdown(wait=True)


def _quiet_history(start: datetime, n: int, *, level: float = 300.0) -> list[ReaderMeasurement]:
    """18 s cadence, sub-watt noise around ``level`` (a flat CT)."""
    return [
        _reading(start + timedelta(seconds=CADENCE_S * i), level + (0.4 if i % 2 else -0.4), i)
        for i in range(n)
    ]


async def _feed(
    core: EngineCore, readings: list[ReaderMeasurement], events: list[Any] | None = None
) -> list[Any]:
    events = [] if events is None else events
    core.change_detector.emit = events.append
    for reading in readings:
        await core.on_reading(reading)
    return events


def _ct_rows(db: Database) -> int:
    with db._lock:  # noqa: SLF001 - the test asserts what the default writes
        return int(db._conn.execute("SELECT COUNT(*) FROM ct_samples").fetchone()[0])  # noqa: SLF001


def _detector_count(core: EngineCore, reader: str = READER) -> int:
    state = core.change_detector._states.get(reader)  # noqa: SLF001
    return 0 if state is None else state.observation_count


# --------------------------------------------------------------------------- #
# 1 + 2 + 6 — the defect: a default-config restart resumes detection
# --------------------------------------------------------------------------- #


async def test_default_config_restart_detects_a_step_from_persisted_state(
    tmp_path: Path,
) -> None:
    """With ``raw_capture_days=0`` the restart still primes P3 from P2 state."""
    db = Database(tmp_path / "restart.db")
    now = [T0]
    try:
        _seed_endpoint(db)
        core = _core(db, now)
        await core.start(start_loops=False)
        history = _quiet_history(T0, 80)
        await _feed(core, history)
        # ADR-0042: the default writes no raw samples, so the ct_samples warm
        # start can seed nothing.  Only the persisted reader state survives.
        assert _ct_rows(db) == 0
        assert db.repos.samples.get_reader_state() is None, "nothing persisted yet"

        restart_at = history[-1].observed_at + timedelta(seconds=RESTART_GAP_S)
        now[0] = restart_at
        await core.stop()  # clean shutdown persists the state
    finally:
        _shutdown(core)

    blob = db.repos.samples.get_reader_state()
    assert blob is not None, "stop() must persist the reader state"
    assert _ct_rows(db) == 0

    core2 = _core(db, now)
    try:
        await core2.start(start_loops=False)
        # P2 restored the level and σ, and P3 trusts that history instead of
        # waiting 64 samples for its warm-up gate.
        assert core2.reader_state.baseline(READER) is not None
        assert core2.reader_state.sigma(READER) is not None
        assert _detector_count(core2) >= core2.change_detector.config.sigma_warmup_samples

        events: list[Any] = []
        live = [
            _reading(restart_at + timedelta(seconds=CADENCE_S * i), 300.0, 500 + i) for i in range(2)
        ]
        live += [
            _reading(restart_at + timedelta(seconds=2 * CADENCE_S + CADENCE_S * i), 1150.0, 600 + i)
            for i in range(5)
        ]
        await _feed(core2, live, events)
        deltas = [event.delta_w for event in events if event.delta_w is not None]
        # Right sign and magnitude: an ON step of ~850 W.
        assert any(delta > 0 and abs(delta - 850.0) < 60.0 for delta in deltas), deltas
    finally:
        await core2.stop()
        _shutdown(core2)
        db.close()


async def test_restart_on_a_flat_level_opens_no_suspect(tmp_path: Path) -> None:
    """A restored baseline/σ pair never fabricates a step at the first sample."""
    db = Database(tmp_path / "flat.db")
    now = [T0]
    try:
        _seed_endpoint(db)
        core = _core(db, now)
        await core.start(start_loops=False)
        history = _quiet_history(T0, 80)
        await _feed(core, history)
        restart_at = history[-1].observed_at + timedelta(seconds=RESTART_GAP_S)
        now[0] = restart_at
        await core.stop()
    finally:
        _shutdown(core)

    core2 = _core(db, now)
    try:
        await core2.start(start_loops=False)
        # The restore did happen (otherwise this test would pass for the wrong
        # reason: a reader with no history also opens no SUSPECT).
        assert _detector_count(core2) >= core2.change_detector.config.sigma_warmup_samples
        events: list[Any] = []
        live = [
            _reading(restart_at + timedelta(seconds=CADENCE_S * i), 300.0 + (0.3 if i % 3 else -0.3),
                     700 + i)
            for i in range(10)
        ]
        await _feed(core2, live, events)
        assert events == []
        assert core2.change_detector.state(READER) is DetectorState.STABLE
    finally:
        await core2.stop()
        _shutdown(core2)
        db.close()


# --------------------------------------------------------------------------- #
# 2 — persistence cadence: periodic, off-loop, and never on the fast path
# --------------------------------------------------------------------------- #


async def test_fast_path_never_writes_the_snapshot(tmp_path: Path) -> None:
    db = Database(tmp_path / "fast.db")
    now = [T0]
    try:
        _seed_endpoint(db)
        core = _core(db, now)
        await core.start(start_loops=False)
        writes: list[bytes] = []
        original = db.repos.samples.put_reader_state

        def spy(blob: bytes) -> None:
            writes.append(blob)
            original(blob)

        db.repos.samples.put_reader_state = spy  # type: ignore[method-assign]
        await _feed(core, _quiet_history(T0, 10))
        assert writes == [], "the O(1) fast path must not write the snapshot"
        assert db.repos.samples.get_reader_state() is None
    finally:
        await core.stop()
        _shutdown(core)
        db.close()


def test_maintenance_tick_persists_on_the_background_executor(tmp_path: Path) -> None:
    """The periodic write is a background job, gated by P2's 10-minute deadline."""
    db = Database(tmp_path / "tick.db")
    now = [T0]
    try:
        _seed_endpoint(db)
        core = _core(db, now)
        asyncio.run(_wire(core))
        asyncio.run(_feed(core, _quiet_history(T0, 20)))

        submitted: list[str] = []

        def submit(fn: Any, *args: Any, **kwargs: Any) -> Any:
            name = getattr(fn, "__name__", "")
            submitted.append(name)
            # Run it here, as the single background worker would.
            return fn(*args, **kwargs)

        core.submit_background = submit  # type: ignore[method-assign]
        core._stop_event = asyncio.Event()  # noqa: SLF001
        core._stop_event.set()  # noqa: SLF001
        core._stopping = False  # noqa: SLF001

        asyncio.run(core._maintenance_loop())  # noqa: SLF001

        assert "_persist_reader_state" in submitted, submitted
        first = db.repos.samples.get_reader_state()
        assert first is not None

        # A second tick inside the 10-minute deadline must not rewrite.
        now[0] = now[0] + timedelta(seconds=60)
        core._stopping = False  # noqa: SLF001
        asyncio.run(core._maintenance_loop())  # noqa: SLF001
        assert db.repos.samples.get_reader_state() == first
    finally:
        asyncio.run(core.stop())
        _shutdown(core)
        db.close()


async def _wire(core: EngineCore) -> None:
    core._wire_v3_services()  # noqa: SLF001 - the production start path
    core._apply_disabled_sensors()  # noqa: SLF001


# --------------------------------------------------------------------------- #
# 3 + 4 — stale / corrupt / wrong-version / unknown / disabled state
# --------------------------------------------------------------------------- #


def _persisted_blob(tmp_path: Path, *, readers: tuple[str, ...] = (READER,)) -> bytes:
    """A real snapshot of quiet readers, built through the production store.

    Built directly on :class:`ReaderStateStore` with the runtime's own policy
    arguments, so the fixture works both inside and outside a running loop.
    """
    from wattmosaic_engine.realtime.reader_state import ReaderStateStore

    store = ReaderStateStore(
        stale_after_s=120.0,
        missing_after_s=600.0,
        clock=lambda: T0,
    )
    for reader in readers:
        for reading in _quiet_history(T0, 80):
            store.add(
                _reading(
                    reading.observed_at,
                    reading.active_power_w,
                    reading.sequence,
                    reader=reader,
                )
            )
    return store.snapshot_state()


def test_missing_blob_keeps_current_behaviour(tmp_path: Path) -> None:
    db = Database(tmp_path / "none.db")
    now = [T0]
    try:
        _seed_endpoint(db)
        core = _core(db, now)
        asyncio.run(_wire(core))
        assert core._restore_reader_state() == ()  # noqa: SLF001
        assert core.reader_state.readers() == ()
        assert _detector_count(core) == 0
    finally:
        db.close()


def test_stale_blob_is_ignored_and_the_reader_warms_up_normally(tmp_path: Path) -> None:
    """A level from an outage long enough to look like a step is not restored."""
    blob = _persisted_blob(tmp_path)
    db = Database(tmp_path / "stale.db")
    # Three hours: the same horizon the ct_samples warm start refuses.
    now = [T0 + timedelta(hours=3)]
    try:
        _seed_endpoint(db)
        db.repos.samples.put_reader_state(blob)
        core = _core(db, now)
        asyncio.run(_wire(core))

        assert core._restore_reader_state() == ()  # noqa: SLF001
        assert core.reader_state.readers() == ()
        assert _detector_count(core) == 0

        # Warming up normally means the σ gate still blocks a step in the first
        # samples (the pre-fix behaviour, and the honest one for a stale level).
        events: list[Any] = []
        live = [_reading(now[0] + timedelta(seconds=CADENCE_S * i), 300.0, 900 + i) for i in range(2)]
        live += [
            _reading(now[0] + timedelta(seconds=2 * CADENCE_S + CADENCE_S * i), 1150.0, 950 + i)
            for i in range(5)
        ]
        asyncio.run(_feed(core, live, events))
        assert events == []
    finally:
        db.close()


def test_corrupt_blob_is_ignored_without_raising(tmp_path: Path) -> None:
    db = Database(tmp_path / "corrupt.db")
    now = [T0]
    try:
        _seed_endpoint(db)
        db.repos.samples.put_reader_state(b"not-a-reader-state-blob")
        core = _core(db, now)
        asyncio.run(_wire(core))
        assert core._restore_reader_state() == ()  # noqa: SLF001
        assert core.reader_state.readers() == ()
        assert _detector_count(core) == 0
    finally:
        db.close()


def test_wrong_version_blob_is_rejected_cleanly(tmp_path: Path) -> None:
    """An older-format blob (version 1) is refused, and the reader warms up."""
    blob = bytearray(_persisted_blob(tmp_path))
    blob[4] = 1  # header: magic(4) + version(1) + flags(1) + crc(4) + payload
    db = Database(tmp_path / "version.db")
    now = [T0]
    try:
        _seed_endpoint(db)
        db.repos.samples.put_reader_state(bytes(blob))
        core = _core(db, now)
        asyncio.run(_wire(core))
        assert core._restore_reader_state() == ()  # noqa: SLF001
        assert core.reader_state.readers() == ()
        assert _detector_count(core) == 0
        # The upgrade path is a warm-up, not a crash: a step in the first
        # samples is not claimed while σ is untrusted.
        events: list[Any] = []
        live = [_reading(now[0] + timedelta(seconds=CADENCE_S * i), 300.0, 900 + i) for i in range(2)]
        live += [
            _reading(now[0] + timedelta(seconds=2 * CADENCE_S + CADENCE_S * i), 1150.0, 950 + i)
            for i in range(5)
        ]
        asyncio.run(_feed(core, live, events))
        assert events == []
    finally:
        db.close()


def test_reader_removed_from_the_endpoints_is_not_primed(tmp_path: Path) -> None:
    blob = _persisted_blob(tmp_path, readers=(READER, OTHER))
    db = Database(tmp_path / "removed.db")
    now = [T0]
    try:
        # Only OTHER is still a configured endpoint.
        _seed_endpoint(db, OTHER, f"sensor.{OTHER}_power")
        db.repos.samples.put_reader_state(blob)
        core = _core(db, now)
        asyncio.run(_wire(core))

        restored = core._restore_reader_state()  # noqa: SLF001
        assert restored == (OTHER,)
        assert core.reader_state.readers() == (OTHER,)
        assert _detector_count(core, READER) == 0
        assert _detector_count(core, OTHER) >= core.change_detector.config.sigma_warmup_samples
    finally:
        db.close()


async def test_a_configured_off_sensor_is_never_restored(tmp_path: Path) -> None:
    """Restore runs after ``_apply_disabled_sensors``, exactly like the warm start."""
    blob = _persisted_blob(tmp_path, readers=(READER, OTHER))
    db = Database(tmp_path / "disabled.db")
    now = [T0]
    try:
        _seed_endpoint(db, READER, ENTITY)
        _seed_endpoint(db, OTHER, f"sensor.{OTHER}_power")
        db.repos.samples.put_reader_state(blob)
        core = _core(db, now, disabled_sensors=(READER,))
        await core.start(start_loops=False)
        assert READER in core.disabled_sensors.endpoint_ids
        assert READER not in core.reader_state.readers()
        assert _detector_count(core, READER) == 0
        assert OTHER in core.reader_state.readers()
    finally:
        await core.stop()
        _shutdown(core)
        db.close()


# --------------------------------------------------------------------------- #
# 5 — the ct_samples warm start still works, and nothing is double counted
# --------------------------------------------------------------------------- #


def test_blob_and_ct_samples_do_not_double_count(tmp_path: Path) -> None:
    db = Database(tmp_path / "double.db")
    now = [T0]
    try:
        _seed_endpoint(db)
        core = _core(db, now, raw_capture_days=2)
        asyncio.run(_wire(core))
        history = _quiet_history(T0, 60)
        db.repos.samples.insert_readings(history)
        asyncio.run(_feed(core, history))
        assert core.reader_state.samples_seen(READER) == 60
        db.repos.samples.put_reader_state(core.reader_state.snapshot_state())
    finally:
        db.close()

    db2 = Database(tmp_path / "double.db")
    now[0] = history[-1].observed_at + timedelta(seconds=CADENCE_S)
    try:
        _seed_endpoint(db2)
        core2 = _core(db2, now, raw_capture_days=2)
        asyncio.run(_wire(core2))
        assert core2._restore_reader_state() == (READER,)  # noqa: SLF001
        core2._warm_start_readers()  # noqa: SLF001 - the same 60 rows are re-offered

        # Each observed time appears once (duplicates are recognised), and the
        # detector's count is the number of samples seen, not the sum of two
        # sources.
        window = core2.reader_state.window(
            READER, T0 - timedelta(seconds=1), now[0] + timedelta(seconds=1)
        )
        stamps = [sample.observed_at for sample in window]
        assert len(stamps) == len(set(stamps))
        assert core2.reader_state.samples_seen(READER) == 60
        assert _detector_count(core2) == 60
    finally:
        db2.close()


# --------------------------------------------------------------------------- #
# 7 — the write stays tiny and bounded
# --------------------------------------------------------------------------- #


def test_snapshot_is_a_few_kb_per_reader_and_does_not_grow_with_history(
    tmp_path: Path,
) -> None:
    """The write stays tiny: the ring is bounded, so no field tracks history."""
    from wattmosaic_engine.realtime.reader_state import ReaderStateStore

    store = ReaderStateStore(clock=lambda: T0)
    readers = (READER, OTHER, "panel_feed_l1")

    def feed(reader: str, start: datetime, count: int, seq0: int) -> None:
        for i in range(count):
            store.add(
                _reading(
                    start + timedelta(seconds=CADENCE_S * i),
                    300.0 + (0.4 if i % 2 else -0.4),
                    seq0 + i,
                    reader=reader,
                )
            )

    for reader in readers:
        feed(reader, T0, 120, 0)
    short = store.snapshot_state()

    for reader in readers:
        feed(reader, T0 + timedelta(seconds=120 * CADENCE_S), 5_000, 10_000)
    long = store.snapshot_state()

    # Bounded: the blob may move by a few hundred bytes (wider sequence numbers,
    # a slightly different float representation) but it never grows with the
    # sample count -- 5 000 more samples must not add 5 000 entries.
    assert len(long) - len(short) < 1_024, (len(short), len(long))
    assert len(long) < 8_000 * len(readers), len(long)
