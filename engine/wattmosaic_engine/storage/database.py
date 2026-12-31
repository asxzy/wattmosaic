"""SQLite persistence layer (WAL, versioned migrations, bounded retention).

**Shape after X05.**  This module keeps only what is genuinely global to the one
connection:

* the connection, its PRAGMAs and the ``RLock`` that guards it;
* the reader seam (:meth:`Database._reader`), which lends out a pooled
  ``query_only`` connection for bulk scans so they never block ``/health``;
* the migration + pre-migration backup lifecycle (:meth:`Database.__init__`,
  :meth:`Database.reset`);
* the latest-results cache generation counter, which every writer bumps;
* thin **delegating** methods with the old names, so no caller changes.

The SQL itself lives in ``storage/repositories/<aggregate>.py``, one module per
aggregate.  Later storage tasks (S13-S19) own one whole module each and add their
repository as ``db.repos.<name>`` without editing this file -- see
``storage/repositories/__init__.py``.

**Thread-safety.**  A single writer ``Database`` instance is created per process.
Its connection is guarded by ``threading.RLock``; every accessor takes the lock,
so concurrent use from a worker thread (``asyncio.to_thread``) cannot corrupt it.
Bulk reads that would otherwise hold that lock for hundreds of milliseconds borrow
a ``query_only`` read connection instead -- WAL lets readers and the writer proceed
independently, so a long scan never blocks ``/health``.

**Pre-migration backup (DEC-02).**  Before applying any migration numbered 13 or
higher, the database file is checkpointed and copied to
``<db>.pre-v<NNN>.<UTC timestamp>.bak``.  The newest three backups are kept.
That is the whole rollback procedure for HB §16.8: there are no down-migrations,
so a rollback is "reinstall the previous version and restore the file".
"""

from __future__ import annotations

import contextlib
import json
import logging
import queue
import shutil
import sqlite3
import threading
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from ..contracts import utcnow
from .migrations import LATEST_VERSION, apply_migrations, current_version, pending_migrations
from .repositories import Repositories, backup_pattern, iso

_LOGGER = logging.getLogger(__name__)

#: First schema version whose migration is destructive enough to require a
#: pre-migration backup (DEC-02).  Versions 1-11 shipped without one and their
#: upgrades are additive on every released shape; 13 is the first canonical-model
#: rebuild.
BACKUP_FROM_VERSION = 13

#: How many pre-migration backups to keep per database file.
BACKUP_KEEP = 3

#: Warm read-only connections kept for :meth:`Database._reader`.
#:
#: The seam exists so a bulk scan never holds the writer's lock; it does *not*
#: need a brand-new connection per call.  Opening one is cheap (~0.1 ms) but the
#: **first read** on a cold connection re-parses the schema and faults pages in,
#: which measured 3.8 ms at 88 MB and 3.0 ms at 1.1 GB -- 350-470x the 6 us the
#: same read costs on a warm connection.  With ~17 reader calls per second on a
#: reference install that single difference was most of the steady-state CPU.
#:
#: More than one is kept because a probe and a long scan legitimately overlap;
#: past the pool size a call still gets its own short-lived connection, so the
#: isolation guarantee is unchanged under contention.
READER_POOL_SIZE = 4


class Database:
    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self._lock = threading.RLock()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        # Record whether there was a real database to preserve *before* opening
        # the connection (which creates an empty file).  The backup decision must
        # not confuse "sqlite just made this file" with "the operator has data".
        # A zero-byte or brand-new file, or a file whose ``user_version`` is 0,
        # has nothing worth rolling back to.
        self._preexisting_file = self.path.exists() and self.path.stat().st_size > 0
        # ``check_same_thread=False`` lets a reader thread use this connection.
        # That is safe *only* because every accessor below executes inside
        # ``self._lock``: SQLite serialises a single connection internally,
        # but ``sqlite3`` itself refuses cross-thread use by default.  The lock
        # (an ``RLock``) is what actually provides the mutual exclusion, and it
        # is acquired on the loop thread and the reader thread alike.
        self._conn = sqlite3.connect(
            str(self.path), timeout=30.0, isolation_level=None, check_same_thread=False
        )
        self._conn.row_factory = sqlite3.Row
        self._configure()
        # Latest-results cache (see ``latest_inference_results``).  ``None`` means
        # "no valid cached snapshot"; the generation counter lets a reader that
        # raced a write detect that its result is stale and avoid caching it.
        self._latest_results_cache: list[dict[str, Any]] | None = None
        self._cache_generation: int = -1  # never equal to a real generation
        self._write_generation: int = 0
        # Read-layer evidence cache (dev.45): newest confirmed numeric stored
        # estimate and newest record reason per subject, computed once per
        # generation so /devices and /snapshot do not rescan evidence per read.
        self._estimate_read_cache: dict[str, Any] | None = None
        self._estimate_read_generation: tuple[int, int] | None = None
        # Matrix read cache (dev.46): decoded cell history / built MatrixService
        # keyed on this generation and reset_generation.  Bumped by the only
        # cell writers (MappingRepository.upsert_cells / remove_cells) and by
        # reset(); direct SQL writers in tests bypass it, so tests that mutate
        # the tables directly construct fresh facades/services as before.
        self._matrix_cell_generation: int = 0
        self._matrix_service_cache: dict[str, Any] | None = None
        self._matrix_history_cache: dict[tuple[Any, ...], list[Any]] | None = None
        # Shared current-view cache (A2): grid and drills keyed on snapshot id
        # + active versions + cell/reset generations.
        self._matrix_view_cache: dict[str, Any] | None = None
        #: Bounded (1-2 entries) captured current views keyed on snapshot id,
        #: so drills can replay the exact snapshot the grid published (dev.58).
        self._matrix_view_entries: list[dict[str, Any]] = []
        # Pooled read-only connections for ``_reader`` (see READER_POOL_SIZE).
        # ``_reader_lock`` guards the bookkeeping only -- never a query, so a
        # long scan never blocks a probe.
        self._readers: queue.LifoQueue[sqlite3.Connection] = queue.LifoQueue()
        self._reader_owned: set[sqlite3.Connection] = set()
        # Connections retired while lent out; closed by their own thread on
        # return, never underneath it (that segfaults sqlite3).
        self._reader_stale: set[sqlite3.Connection] = set()
        self._reader_lock = threading.Lock()
        self._reader_pending = 0
        # Bumped by ``_drain_readers``; a reader opened across a drain is
        # discarded rather than pooled against the old (possibly unlinked) file.
        self._reader_generation = 0
        # Bumped by ``reset()`` only.  Repositories live in ``Repositories._cache``
        # and survive a reset (it re-opens the file under this same object), so a
        # memo they keep of rows -- entity links, endpoint revisions, evidence
        # columns -- must notice that the rows it cached no longer exist.
        self._reset_generation = 0
        # DEC-02: back the file up before a migration that rebuilds tables.  The
        # check runs on the *pre-migration* version, so a database that is
        # already current is never backed up on every start.
        self.backup_path: Path | None = self._backup_before_migration()
        self.schema_version = apply_migrations(self._conn)
        self.repos = Repositories(self)

    def _configure(self) -> None:
        cur = self._conn.cursor()
        cur.execute("PRAGMA journal_mode=WAL")
        cur.execute("PRAGMA synchronous=NORMAL")
        cur.execute("PRAGMA foreign_keys=ON")
        cur.execute("PRAGMA busy_timeout=10000")
        cur.execute("PRAGMA wal_autocheckpoint=1000")

    @contextlib.contextmanager
    def _reader(self) -> Iterator[sqlite3.Connection]:
        """A read-only connection for bulk reads, reused across calls.

        The shared ``self._conn`` is guarded by ``self._lock``, so any query that
        runs on it blocks every other accessor for its whole duration -- including
        ``ping()`` on the ``/health`` path.  A 12–24 h ``ct_samples`` scan takes
        hundreds of milliseconds, which turned a 5 ms health probe into a
        multi-second one.

        The database is in WAL mode, where readers and the single writer do not
        block each other, so a second connection can read while the writer
        connection keeps persisting.  ``PRAGMA query_only=ON`` makes "this
        connection never writes" enforced rather than merely intended.

        **Why the connections are pooled.**  Opening one is cheap (~0.1 ms), but
        the *first read on a cold connection* re-parses the schema and faults
        pages in: 3.8 ms at 88 MB and 3.0 ms at 1.1 GB, against 6 us for the same
        read on a warm connection.  This seam is called ~17 times a second on a
        reference install (once per sample for the S13 revision, once per reader
        per quality tick, once per health/status/snapshot poll), so paying the
        cold-read price every time was most of the engine's steady-state CPU.
        See :data:`READER_POOL_SIZE`.

        Isolation is preserved, not traded away: each caller still gets a
        connection to itself, WAL still keeps readers off the writer, and past
        the pool size a call gets its own short-lived connection exactly as
        before.  A connection is never handed back mid-transaction.

        Falls back to the shared connection when there is no file to open
        (e.g. a ``:memory:`` database), where a second connection would not see
        the same data.
        """
        if not self.path.exists():
            with self._lock:
                yield self._conn
            return
        conn = self._acquire_reader()
        try:
            yield conn
        finally:
            self._release_reader(conn)

    # -- pooled read connections ------------------------------------------ #
    def _open_reader(self) -> sqlite3.Connection:
        conn = sqlite3.connect(
            str(self.path), timeout=30.0, isolation_level=None, check_same_thread=False
        )
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA query_only=ON")
        conn.execute("PRAGMA busy_timeout=10000")
        return conn

    def _acquire_reader(self) -> sqlite3.Connection:
        """A warm read-only connection, or a fresh one when the pool is busy.

        ``_reader_owned`` is the identity set of connections this pool created
        and still owns (idle *and* lent out).  It answers "may I reuse this on
        release?" and is what makes a double release harmless: an unowned
        connection is closed, never enqueued, so one connection can never sit in
        the queue twice.

        A connection opened concurrently with ``_drain_readers`` is discarded:
        the generation is captured before the open and re-checked after it, so a
        reader that raced a ``reset()`` can never be pooled on the *old* inode.
        """
        while True:
            try:
                return self._readers.get_nowait()
            except queue.Empty:
                pass
            with self._reader_lock:
                generation = self._reader_generation
                if len(self._reader_owned) + self._reader_pending < READER_POOL_SIZE:
                    # Reserve the slot *before* opening so two threads racing
                    # here cannot both decide they are under the cap.
                    self._reader_pending += 1
                    pooled = True
                else:
                    pooled = False
            if not pooled:
                # Saturated: honour the original contract rather than queueing a
                # probe behind a long scan.
                return self._open_reader()
            try:
                conn = self._open_reader()
            except BaseException:
                with self._reader_lock:
                    self._reader_pending -= 1
                raise
            with self._reader_lock:
                self._reader_pending -= 1
                retired = generation != self._reader_generation
                if not retired:
                    self._reader_owned.add(conn)
            if retired:
                # ``reset()`` replaced the file while this connection was being
                # opened; it may point at the deleted inode.  Drop and retry.
                with contextlib.suppress(Exception):
                    conn.close()
                continue
            return conn

    def _release_reader(self, conn: sqlite3.Connection) -> None:
        """Return a pooled connection, or close one this pool does not own.

        A connection that still reports an open transaction is rolled back
        first: handing a half-open read snapshot to the next caller would let it
        observe the same stale view twice.
        """
        with self._reader_lock:
            stale = conn in self._reader_stale
            pooled = conn in self._reader_owned
            if stale:
                self._reader_stale.discard(conn)
        # Retired by ``close()``/``reset()``: it is closed *here*, by the thread
        # that was using it.  Closing a connection another thread is still
        # executing on is undefined behaviour in ``sqlite3`` and crashed the
        # interpreter, so a lent-out connection is never torn away.
        if stale or not pooled:
            with contextlib.suppress(Exception):
                conn.close()
            return
        try:
            if conn.in_transaction:
                conn.rollback()
        except Exception:  # noqa: BLE001 - a broken connection is dropped below
            self._discard_reader(conn)
            return
        try:
            self._readers.put_nowait(conn)
        except queue.Full:  # pragma: no cover - bounded by construction
            self._discard_reader(conn)

    def _discard_reader(self, conn: sqlite3.Connection) -> None:
        with self._reader_lock:
            self._reader_owned.discard(conn)
            self._reader_stale.discard(conn)
        with contextlib.suppress(Exception):
            conn.close()

    def _drain_readers(self) -> None:
        """Retire every pooled connection (``close()``, ``reset()``).

        ``reset()`` deletes and re-creates the database file under this object.
        A pooled connection keeps its handle on the *old* inode, so it would go
        on answering from a database that no longer exists -- it must be
        dropped, not just unlocked (that property is asserted by
        ``test_reset_drops_pooled_readers``).

        Idle connections are closed now.  Connections **lent out** to another
        thread are only marked stale and closed when that caller returns them:
        closing a connection while a background job is executing on it
        segfaults the interpreter, and ``close()`` legitimately runs while
        background jobs are still in flight.
        """
        idle: list[sqlite3.Connection] = []
        while True:
            try:
                idle.append(self._readers.get_nowait())
            except queue.Empty:
                break
        with self._reader_lock:
            for conn in idle:
                self._reader_owned.discard(conn)
            # Whatever is still owned at this point is lent out somewhere.
            self._reader_stale |= self._reader_owned
            self._reader_owned.clear()
            self._reader_pending = 0
            # Bumped under the same lock a concurrent ``_acquire_reader`` reads
            # it under, so a connection opened across this drain is discarded
            # instead of being pooled on the file that is about to be unlinked.
            self._reader_generation += 1
        for conn in idle:
            with contextlib.suppress(Exception):
                conn.close()

    # -- lifecycle -------------------------------------------------------- #
    def close(self) -> None:
        self._drain_readers()
        with self._lock:
            self._conn.close()

    def ping(self) -> None:
        """Cheap liveness probe for health endpoints.

        Deliberately does **not** run ``PRAGMA integrity_check``.  That pragma
        reads the entire database file — seconds on a few hundred MB and far
        longer on slow storage — so it must never sit on a probe path that runs
        every few seconds.  It raises if the connection is unusable.
        """
        with self._lock:
            self._conn.execute("SELECT 1").fetchone()

    def integrity_check(self) -> dict[str, Any]:
        """Full database verification. Expensive: call at startup/diagnostics only.

        ``PRAGMA integrity_check`` already performs every check ``quick_check``
        does, so this is a whole-file scan.  Never call it from a health probe.
        """
        with self._lock:
            row = self._conn.execute("PRAGMA integrity_check").fetchone()
            quick = self._conn.execute("PRAGMA quick_check").fetchone()
        return {
            "integrity": row[0] if row else "unknown",
            "quick_check": quick[0] if quick else "unknown",
            "schema_version": self.schema_version,
            "latest_schema_version": LATEST_VERSION,
            "path": str(self.path),
            "size_bytes": self.path.stat().st_size if self.path.exists() else 0,
        }

    def checkpoint(self) -> None:
        with self._lock:
            self._conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")

    # -- pre-migration backup (DEC-02) ------------------------------------ #
    def _is_memory(self) -> bool:
        return str(self.path) == ":memory:"

    def _backup_before_migration(self) -> Path | None:
        """Copy the file aside when a migration numbered 13+ is pending.

        Returns the backup path, or ``None`` when nothing was copied (a fresh,
        empty or unversioned database, an in-memory database, or no pending
        migration at or above :data:`BACKUP_FROM_VERSION`).

        The steps mirror :meth:`reset` steps 1-2, for the same reason: a WAL-mode
        file is only self-contained after a checkpoint, and the copy has to exist
        *before* the first destructive statement runs.  If the copy fails the
        exception propagates -- starting up against an unbacked-up destructive
        migration is worse than not starting up.
        """
        if self._is_memory():
            return None
        # A backup is only a rollback point for data that already existed.  A
        # fresh install (no file before this constructor), a zero-byte file, or
        # a database still at ``user_version`` 0 has nothing to roll back to.
        # Skip in all three cases instead of copying an empty/unversioned file.
        if not self._preexisting_file:
            return None
        if current_version(self._conn) < 1:
            return None
        pending = [
            m
            for m in pending_migrations(self._conn)
            if m.version >= BACKUP_FROM_VERSION and m.requires_backup
        ]
        if not pending:
            return None
        target = max(m.version for m in pending)
        self.checkpoint()
        stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
        backup = Path(f"{self.path}.pre-v{target:03d}.{stamp}.bak")
        suffix = 0
        while backup.exists():
            suffix += 1
            backup = Path(f"{self.path}.pre-v{target:03d}.{stamp}.{suffix}.bak")
        shutil.copy2(self.path, backup)
        # Carry over any remaining sidecars so the backup is self-contained even
        # if a writer re-created them between the checkpoint and the copy.
        for sidecar in ("-wal", "-shm"):
            side = Path(f"{self.path}{sidecar}")
            if side.exists():
                shutil.copy2(side, Path(f"{backup}{sidecar}"))
        _LOGGER.info(
            "pre-migration backup of %s (schema %s -> %s) written to %s",
            self.path,
            current_version(self._conn),
            target,
            backup,
        )
        self._rotate_backups()
        return backup

    def _rotate_backups(self) -> list[Path]:
        """Keep the newest :data:`BACKUP_KEEP` pre-migration backups, delete the rest.

        Ordered by modification time and then name: two backups taken in the same
        second are told apart by their ``.N`` disambiguating suffix, which does
        *not* sort in creation order (``…Z.1.bak`` sorts before ``…Z.bak``).
        """
        backups = sorted(
            self.path.parent.glob(backup_pattern(self.path)),
            key=lambda p: (p.stat().st_mtime_ns if p.exists() else 0, p.name),
        )
        removed: list[Path] = []
        for old in backups[:-BACKUP_KEEP] if len(backups) > BACKUP_KEEP else []:
            for candidate in (old, Path(f"{old}-wal"), Path(f"{old}-shm")):
                candidate.unlink(missing_ok=True)
            removed.append(old)
        return removed

    def reset(self) -> dict[str, Any]:
        """Wipe **all** app data and re-initialise a brand-new migrated schema.

        This is the backend half of the destructive "Reset DB" feature.  It is
        deliberately a *file-level* reset rather than a sequence of
        ``DELETE FROM`` statements: dropping/emptying tables one by one can miss
        WAL sidecars, ``sqlite_sequence`` counters and FTS/auxiliary artifacts,
        leaving a half-wiped database.  Replacing the file guarantees the result
        is byte-for-byte a fresh install.

        Safety order matters:

        1. :meth:`checkpoint` folds the WAL into the main file, so the backup is
           a single self-contained copy even in WAL mode.
        2. A timestamped ``<db>.reset-backup.<UTC>`` copy (including any WAL/SHM
           sidecars that remain) is created **before** anything is removed.  The
           reset is a no-op if this fails.
        3. Under the lock, the connection is closed, every DB file/sidecar is
           removed, a new connection is opened **in place on this object** and
           all migrations are re-applied.  Rebinding ``self._conn`` (rather than
           constructing a new ``Database``) is essential: every engine component
           holds a reference to this *same* object, so they all transparently
           see the fresh database afterwards.

        The method is idempotent-safe: resetting an already-fresh database just
        makes another backup and re-migrates it again.  An in-memory database
        (``:memory:``) has no file to back up, so it is rejected explicitly
        rather than silently doing something unsafe.

        Returns a confirmation dict containing the backup path, the new schema
        version and the latest schema version.  Raises ``RuntimeError`` for an
        unsupported (in-memory) database.
        """
        if self._is_memory():
            raise RuntimeError("reset is not supported for an in-memory database")

        # 1. Checkpoint so the main file is complete and the sidecars can be
        #    ignored/removed safely after the backup.
        self.checkpoint()

        # 2. Timestamped safety backup, created before any destructive step.
        stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S.%fZ")
        backup = Path(f"{self.path}.reset-backup.{stamp}")
        # Avoid a (very unlikely) same-microsecond collision.
        suffix = 0
        while backup.exists():
            suffix += 1
            backup = Path(f"{self.path}.reset-backup.{stamp}.{suffix}")
        shutil.copy2(self.path, backup)
        # Carry over any remaining sidecars so the backup is self-contained even
        # if a writer re-created them between the checkpoint and the copy.
        for sidecar in ("-wal", "-shm"):
            side = Path(f"{self.path}{sidecar}")
            if side.exists():
                shutil.copy2(side, Path(f"{backup}{sidecar}"))

        # 3. Close, remove every DB file, reopen in place, re-migrate.  All under
        #    the lock so no other accessor can observe a half-reset connection.
        with self._lock:
            # Pooled readers hold the *old* file open; drop them before it is
            # unlinked so no later read answers from a deleted database.
            self._drain_readers()
            self._conn.close()
            for target in (self.path, Path(f"{self.path}-wal"), Path(f"{self.path}-shm")):
                target.unlink(missing_ok=True)
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self._conn = sqlite3.connect(
                str(self.path), timeout=30.0, isolation_level=None, check_same_thread=False
            )
            self._conn.row_factory = sqlite3.Row
            self._configure()
            self.schema_version = apply_migrations(self._conn)
            # A reset replaces the whole database under this object: caches
            # built from the old file would serve rows that no longer exist.
            self._reset_generation += 1
            self._matrix_cell_generation += 1
            self._matrix_service_cache = None
            self._matrix_history_cache = None
            self._matrix_view_cache = None
            self._matrix_view_entries = []
            self.invalidate_latest_results()

        return {
            "reset": True,
            "backup_path": str(backup),
            "schema_version": self.schema_version,
            "latest_schema_version": LATEST_VERSION,
        }

    # -- latest-results cache invalidation -------------------------------- #
    def invalidate_latest_results(self) -> None:
        """Drop the cached newest-per-device map and bump the write generation.

        Called by every writer that can change what ``latest_inference_results``
        returns (an inference insert, a prune, a reset).  Kept on ``Database``
        because the cache itself lives here: the read in
        ``repositories/inference.py`` consults these fields directly, and a
        repository created after a reset must see the same object.
        """
        self._write_generation += 1
        self._latest_results_cache = None
        self._estimate_read_cache = None
        self._estimate_read_generation = None

    # -- engine state ----------------------------------------------------- #
    def set_state(self, key: str, value: Any) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT INTO engine_state(key, value, updated_at) VALUES(?,?,?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
                (key, json.dumps(value, default=str), iso(utcnow())),
            )

    def get_state(self, key: str, default: Any = None) -> Any:
        with self._lock:
            row = self._conn.execute("SELECT value FROM engine_state WHERE key=?", (key,)).fetchone()
        return json.loads(row["value"]) if row else default

    # -- events ----------------------------------------------------------- #
    def log_quality_event(
        self, code: str, message: str, severity: str = "warning", channel_id: str | None = None,
        details: dict[str, Any] | None = None,
    ) -> None:
        self.repos.events.log_quality_event(code, message, severity, channel_id, details)

    def log_system_event(
        self, level: str, category: str, message: str, details: dict[str, Any] | None = None
    ) -> None:
        self.repos.events.log_system_event(level, category, message, details)

    # -- inference -------------------------------------------------------- #
    def inference_history(
        self, device_id: str, since: datetime, limit: int = 5000
    ) -> list[dict[str, Any]]:
        return self.repos.inference.inference_history(device_id, since, limit)

    # -- versioned inference records (contract 1.6.0, migration 9) --------- #
    def inference_records_for_device(
        self, device_id: str, since: datetime | None = None, limit: int = 5000
    ) -> list[dict[str, Any]]:
        return self.repos.records.inference_records_for_device(device_id, since, limit)

    # -- measurement factors (contract 1.6.0) ----------------------------- #
    def factors_for_ct(self, ct_id: str) -> list[dict[str, Any]]:
        return self.repos.factors.factors_for_ct(ct_id)

    # -- residual (per-reader series, migration 19) ----------------------- #
    def residual_history(
        self, since: datetime | None = None, limit: int = 5000
    ) -> list[dict[str, Any]]:
        return self.repos.residual.residual_history(since, limit)

    # -- aggregation / retention ----------------------------------------- #
    def upsert_power_aggregate(
        self, device_id: str, bucket_start: datetime, bucket_s: int, mean_w: float, min_w: float,
        max_w: float, count: int,
    ) -> None:
        self.repos.aggregates.upsert_power_aggregate(
            device_id, bucket_start, bucket_s, mean_w, min_w, max_w, count
        )

    def upsert_energy_aggregate(
        self, device_id: str, bucket_start: datetime, bucket_s: int, energy_kwh: float
    ) -> None:
        self.repos.aggregates.upsert_energy_aggregate(device_id, bucket_start, bucket_s, energy_kwh)

    def energy_total(self, device_id: str, bucket_s: int | None = None) -> float:
        """Sum persisted energy for exactly one bucket size.

        ``energy_aggregates`` stores the *same* physical energy once per
        resolution (default 300 s and 3600 s), so summing every row would count
        the same kWh once per bucket size.  ``bucket_s=None`` therefore picks
        the smallest persisted size (the most detailed series) and sums only
        that one.
        """
        return self.repos.aggregates.energy_total(device_id, bucket_s)

    def prune(
        self, raw_days: int = 30, aggregate_days: int = 730, *, capture_days: int | None = None
    ) -> dict[str, int]:
        """Delete rows past their horizon; never delete long-term state.

        Which tables are pruned, by which timestamp column and on which horizon,
        is read from :func:`wattmosaic_engine.storage.tiers.prunable_tables`
        rather than restated here, so the registry is the one declaration the
        retention policy reads (`REQ-STORAGE-001`).  The registry's horizon is
        authoritative for a table: a table classified in one tier but shipped on
        another keeps the shipped horizon (``device_events``, see the registry).

        Every table in the registry that the pass does not delete is **reported
        with a count of ``0`` and left untouched**, so "deleted nothing" is
        visible rather than merely absent.

        ``capture_days`` is forwarded to the :data:`~wattmosaic_engine.storage.tiers.CAPTURE_HORIZON`
        tier.  ``None`` keeps the legacy raw cutoff; any ``int`` (incl. 0) skips
        those tables so the background purge owns them (ADR-0042).  Existing
        positional callers and defaults are unchanged.
        """
        return self.repos.aggregates.prune(raw_days, aggregate_days, capture_days=capture_days)

    def export_device_data(self, device_id: str) -> dict[str, Any]:
        return self.repos.aggregates.export_device_data(device_id)

    def stats(self) -> dict[str, Any]:
        return self.repos.aggregates.stats()


__all__ = [
    "BACKUP_FROM_VERSION",
    "BACKUP_KEEP",
    "Database",
    "LATEST_VERSION",
    "apply_migrations",
    "current_version",
    "iso",
]
