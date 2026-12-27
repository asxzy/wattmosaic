"""dev.29 fix D: /status top-level learning carries the since-start counters.

The engine health and /status panels used to need to dig into
``inference.backend_status.learning_status`` for the since-start counters;
the top-level ``learning`` block only carried persisted state.  The top-level
block is now complete and consistent with the nested block.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

from wattmosaic_engine.backend import WattMosaicBackend
from wattmosaic_engine.config.settings import EngineConfig
from wattmosaic_engine.learning.reporting import LearningAccounting
from wattmosaic_engine.main import EngineCore
from wattmosaic_engine.storage.database import Database

T0 = datetime(2026, 12, 27, 8, 0, 0, tzinfo=UTC)


def _core(tmp_path: Path) -> tuple[EngineCore, Database]:
    db = Database(tmp_path / "status-learning.db")
    config = EngineConfig(database_path=str(tmp_path / "status-learning.db"), ha_token="not-used")
    core = EngineCore(config, db, clock=lambda: T0)
    backend = WattMosaicBackend(database=db, learning_enabled=True)
    backend.attach_learning_worker(SimpleNamespace(status=lambda: {"dirty_subjects": [], "active_models": 1}))
    accounting = LearningAccounting()
    for _ in range(3):
        accounting.record(False, "not_independent")
    accounting.record(True)
    backend.learning_accounting = accounting
    backend.learning_active = True
    core.inference_backend = backend
    return core, db


def test_status_top_level_learning_includes_since_start_counters(tmp_path: Path) -> None:
    core, db = _core(tmp_path)
    try:
        status = core.status()
        top = status["learning"]
        nested = status["inference"]["backend_status"]["learning_status"]
        assert top["counters_scope"] == "since_start"
        assert top["samples_seen"] == 4
        assert top["samples_accepted"] == 1
        assert top["samples_rejected"] == 3
        assert top["acceptance_rate"] == 0.25
        assert top["rejection_reasons"] == {"not_independent": 3}
        assert top["dominant_rejection_reason"] == "not_independent"
        assert top["dominant_rejection_count"] == 3
        assert top["blocked_by"] == nested["blocked_by"]
        assert top["mostly_rejected"] == nested["mostly_rejected"]
        assert top["active_model_count"] == 1
        assert top["effective_state"] == nested["effective_state"]
        for key in ("samples_seen", "samples_accepted", "samples_rejected",
                    "acceptance_rate", "rejection_reasons", "dominant_rejection_reason",
                    "dominant_rejection_count", "summary", "effective_state",
                    "persisted", "promotion_readiness"):
            assert top[key] == nested[key], key
    finally:
        db.close()


def test_status_top_level_learning_blocked_only_without_trainable_or_model(tmp_path: Path) -> None:
    core, db = _core(tmp_path)
    try:
        # 4 since-start samples, 1 accepted -> not a blocked tally.
        status = core.status()
        assert status["learning"]["effective_state"] == "learning"
        assert status["learning"]["mostly_rejected"] is False
        core.inference_backend.learning_status = lambda: {
            "enabled": True,
            "active": True,
            "effective_state": "blocked",
            "summary": "blocked",
            "counters_scope": "since_start",
            "samples_seen": 50,
            "samples_accepted": 0,
            "samples_rejected": 50,
            "acceptance_rate": 0.0,
            "rejection_reasons": {"not_independent": 50},
            "dominant_rejection_reason": "not_independent",
            "dominant_rejection_count": 50,
            "blocked_by": "observed_rejections",
            "mostly_rejected": True,
            "active_model_count": 0,
        }
        blocked = core.status()["learning"]
        assert blocked["effective_state"] == "blocked"
        assert blocked["blocked_by"] == "observed_rejections"
        assert blocked["samples_seen"] == 50
    finally:
        db.close()
