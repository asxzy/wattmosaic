"""P3: the fold's factor registry covers every CT, not one group's readers.

The runtime keeps a single :class:`FactorRegistry` and used to build it from the
readers of the group being folded, caching it under the factor table's row
count.  The first fold therefore froze the registry's contents: a factor row for
any other reader stayed invisible for the life of the process, because the row
count had not changed since the registry was built, and a later fold of a
different reader set got a registry missing its own rows (so a x2 child's steps
were compared unscaled).
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from wattmosaic_engine.config.settings import EngineConfig
from wattmosaic_engine.contracts import MeasurementFactor
from wattmosaic_engine.main import EngineCore
from wattmosaic_engine.storage.database import Database

T0 = datetime(2026, 1, 1, tzinfo=UTC)


def _core(tmp_path: object) -> EngineCore:
    path = str(tmp_path / "factors_fold.db")  # type: ignore[attr-defined]
    db = Database(path)
    core = EngineCore(
        EngineConfig(database_path=path, ha_token="x", api_token="x", learning_enabled=False),
        db,
        clock=lambda: T0,
    )
    core._wire_v3_services()  # noqa: SLF001 - production composition seam
    return core


def _monitor_factor(ct_id: str, multiplier: float = 2.0) -> MeasurementFactor:
    return MeasurementFactor(
        ct_id=ct_id,
        multiplier=multiplier,
        effective_from=T0,
        applied_by="monitor",
    )


def test_a_factor_for_a_reader_outside_the_first_group_is_still_seen(tmp_path: object) -> None:
    """Regression: the first fold's reader set used to freeze the registry.

    A group that folds ``other`` first must not hide ``child``'s factor from
    every later lookup: the registry is process-wide, so it has to hold every
    CT's intervals.
    """
    core = _core(tmp_path)
    try:
        core.db.repos.factors.insert_measurement_factor(_monitor_factor("child"))
        first = core._factor_registry_for_fold(["other"])  # noqa: SLF001
        assert first is not None
        second = core._factor_registry_for_fold(["child"])  # noqa: SLF001
        assert second is not None
        resolution = second.resolve("child", T0 + timedelta(minutes=1))
        assert resolution.applied_by == "monitor"
        assert resolution.factor is not None
        assert float(resolution.factor.multiplier) == 2.0
    finally:
        if core.background_executor is not None:
            core.background_executor.shutdown(wait=False)
        core.db.close()


def test_a_pulse_lookup_sees_a_factor_loaded_by_an_earlier_group(tmp_path: object) -> None:
    """The pulse path asks for one child only; that must not narrow the cache."""
    core = _core(tmp_path)
    try:
        core.db.repos.factors.insert_measurement_factor(_monitor_factor("pulse_child"))
        core._factor_registry_for_fold(["some_other_reader"])  # noqa: SLF001
        registry = core._factor_registry_for_fold(["pulse_child"])  # noqa: SLF001
        assert registry is not None
        assert registry.has_history("pulse_child") is True
    finally:
        if core.background_executor is not None:
            core.background_executor.shutdown(wait=False)
        core.db.close()


def test_the_registry_is_rebuilt_when_the_table_changes_without_a_new_count(
    tmp_path: object,
) -> None:
    """The cache key is the table's signature, not only its row count.

    A restore or reset can leave the same number of rows with different content;
    a count-only key kept the stale registry and silently ignored the new factor.
    """
    core = _core(tmp_path)
    try:
        core.db.repos.factors.insert_measurement_factor(_monitor_factor("old_ct"))
        stale = core._factor_registry_for_fold(["old_ct"])  # noqa: SLF001
        assert stale is not None
        assert stale.has_history("old_ct") is True

        # Same row count, different row: replace the table content in place.
        with core.db._lock:  # noqa: SLF001 - test-only direct write
            core.db._conn.execute("DELETE FROM ct_measurement_factors")  # noqa: SLF001
            core.db._conn.execute(  # noqa: SLF001
                "INSERT INTO ct_measurement_factors(ct_id, multiplier, effective_from, "
                "effective_to, applied_by, declared_by, note) VALUES(?,?,?,?,?,?,?)",
                ("new_ct", 2.0, T0.isoformat(), None, "monitor", "inferred", None),
            )

        fresh = core._factor_registry_for_fold(["new_ct"])  # noqa: SLF001
        assert fresh is not None
        assert fresh.has_history("new_ct") is True
        assert fresh.has_history("old_ct") is False
    finally:
        if core.background_executor is not None:
            core.background_executor.shutdown(wait=False)
        core.db.close()


def test_all_factors_returns_every_ct_ordered(tmp_path: object) -> None:
    db = Database(str(tmp_path / "all_factors.db"))  # type: ignore[attr-defined]
    try:
        db.repos.factors.insert_measurement_factor(_monitor_factor("b_ct", 2.0))
        db.repos.factors.insert_measurement_factor(
            MeasurementFactor(
                ct_id="a_ct",
                multiplier=2.0,
                effective_from=T0,
                effective_to=T0 + timedelta(days=1),
                applied_by="monitor",
            )
        )
        db.repos.factors.insert_measurement_factor(
            MeasurementFactor(
                ct_id="a_ct",
                multiplier=1.0,
                effective_from=T0 + timedelta(days=1),
                applied_by="monitor",
            )
        )
        rows = db.repos.factors.all_factors()
        assert [(row["ct_id"], row["multiplier"]) for row in rows] == [
            ("a_ct", 2.0),
            ("a_ct", 1.0),
            ("b_ct", 2.0),
        ]
        assert db.repos.factors.signature() == (3, max(int(row["id"]) for row in rows))
    finally:
        db.close()
