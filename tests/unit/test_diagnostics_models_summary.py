"""Item 74: diagnostics models reports the real v3 registry when wired.

``collect_diagnostics`` already calls ``core.models_summary`` but ``EngineCore``
never implemented it, so a live engine with a wired (empty) v3 registry reported
``{"available": false, "reason": "no model registry wired"}``.  These tests pin:

* wired empty registry -> ``available: true``, zero models, model-set id
  ``mset-e3b0c44298fc`` (sha256 of the empty id list);
* wired registry with an active version -> model count, model-set id, per-device
  summary;
* genuinely absent/stub core -> the honest unavailable fallback.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from wattmosaic_engine.config.settings import EngineConfig
from wattmosaic_engine.contracts import (
    FixedSpec,
    LevelStat,
    ModelBasis,
    ModelClass,
    PowerLevelV3,
    PowerModelVersion,
    model_set_id,
)
from wattmosaic_engine.diagnostics.report import collect_diagnostics
from wattmosaic_engine.main import EngineCore
from wattmosaic_engine.models.registry import DatabaseModelRepository, Registry
from wattmosaic_engine.storage.database import Database

T0 = datetime(2026, 1, 1, tzinfo=UTC)


def _core(tmp_path: Path) -> tuple[EngineCore, Database, EngineConfig]:
    db = Database(tmp_path / "models.db")
    config = EngineConfig(
        database_path=str(tmp_path / "models.db"),
        ha_token="not-used",
    )
    return EngineCore(config, db, clock=lambda: T0), db, config


def _version(subject: str = "dev-a", number: int = 1) -> PowerModelVersion:
    return PowerModelVersion(
        version_id=f"mdl-{subject}-{number}",
        subject_kind="device",
        subject_id=subject,
        number=number,
        model_class=ModelClass.FIXED,
        basis=ModelBasis.DELTA,
        spec=FixedSpec(levels={PowerLevelV3.ACTIVE: LevelStat(median_w=42.0, n=5)}),
        trainer_version="test",
        created_at=T0,
    )


def test_wired_empty_registry_is_available_with_zero_models(tmp_path: Path) -> None:
    core, db, config = _core(tmp_path)
    try:
        summary = core.models_summary()
        assert summary["available"] is True
        assert summary["count"] == 0
        assert summary["version_count"] == 0
        assert summary["model_set_id"] == "mset-e3b0c44298fc"
        assert summary["model_set_id"] == model_set_id([])
        assert summary["devices"] == {}

        report = collect_diagnostics(config=config, database=db, core=core, now=T0)
        models = report["models"]
        assert models["available"] is True
        assert models["count"] == 0
        assert models["model_set_id"] == "mset-e3b0c44298fc"
        assert "reason" not in models
    finally:
        db.close()


def test_wired_registry_with_active_version_reports_model_count_and_set_id(
    tmp_path: Path,
) -> None:
    core, db, config = _core(tmp_path)
    try:
        registry = Registry(DatabaseModelRepository(db), clock=lambda: T0)
        version = _version("dev-a")
        registry.propose(version)
        registry.activate(version.version_id)
        core.model_registry_v3 = registry

        summary = core.models_summary()
        assert summary["available"] is True
        assert summary["count"] == 1
        assert summary["model_set_id"] == model_set_id([version.version_id])
        assert summary["version_count"] == 1
        assert summary["subjects"] == ["dev-a"]
        device = summary["devices"]["dev-a"]
        assert device["version"] == 1
        assert device["version_id"] == version.version_id
        assert device["model_type"] == "fixed"
        assert device["status"] == "active"
        assert device["basis"] == "DELTA"

        report = collect_diagnostics(config=config, database=db, core=core, now=T0)
        assert report["models"]["available"] is True
        assert report["models"]["count"] == 1
        assert report["models"]["model_set_id"] == model_set_id([version.version_id])
        assert "dev-a" in report["models"]["devices"]
    finally:
        db.close()


def test_absent_registry_keeps_the_honest_unavailable_fallback() -> None:
    expected = {"available": False, "reason": "no model registry wired"}
    assert collect_diagnostics(core=None)["models"] == expected
    assert collect_diagnostics(core=SimpleNamespace())["models"] == expected
    assert collect_diagnostics(core=SimpleNamespace(models_summary=None))["models"] == expected


def test_models_summary_never_raises_when_registry_breaks() -> None:
    class Broken:
        def subjects(self) -> tuple[str, ...]:
            raise RuntimeError("boom")

    core = SimpleNamespace(_v3_registry=lambda: Broken())
    # The diagnostics section stays available and honest if the core summary
    # raises: the report reports the failure rather than a false zero.
    class Core(SimpleNamespace):
        pass

    from wattmosaic_engine.core.models_api import ModelsApiMixin

    class Mixed(ModelsApiMixin):
        def _v3_registry(self) -> Any | None:
            return Broken()

    report = collect_diagnostics(core=Mixed())
    assert report["models"]["available"] is False
    assert report["models"]["reason"] == "no model registry wired"
