"""Item 191: /diagnostics carries the same top-level ``learning`` block as /status."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

from wattmosaic_engine.config.settings import EngineConfig
from wattmosaic_engine.diagnostics.report import collect_diagnostics
from wattmosaic_engine.main import EngineCore
from wattmosaic_engine.storage.database import Database

T0 = datetime(2026, 1, 1, tzinfo=UTC)


def _core(tmp_path: Path) -> tuple[EngineCore, Database, EngineConfig]:
    db = Database(tmp_path / "diagnostics-learning.db")
    config = EngineConfig(
        database_path=str(tmp_path / "diagnostics-learning.db"),
        ha_token="not-used",
    )
    return EngineCore(config, db, clock=lambda: T0), db, config


def test_diagnostics_learning_block_matches_status(tmp_path: Path) -> None:
    core, db, config = _core(tmp_path)
    try:
        status_learning = core.status()["learning"]
        report = core.diagnostics()
        assert "learning" in report
        assert report["learning"] == status_learning
        assert isinstance(report["learning"], dict)
        assert report["learning"]["enabled"] is False
        assert report["learning"]["effective_state"] == "off"
        # The HTTP boundary must serialise it unchanged.
        assert json.loads(json.dumps(report))["learning"] == status_learning

        collected = collect_diagnostics(config=config, database=db, core=core, now=T0)
        assert collected["learning"] == status_learning
    finally:
        db.close()
