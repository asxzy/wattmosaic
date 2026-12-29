"""Item 74: the panel never says "no sample offered" when observations exist.

The Home banner and Overview first-run notice must state the persisted truth
from the additive ``learning_status.persisted`` block (rejected-only or mixed,
even when the since-start ``samples_seen`` is 0).  Empty DB and fixtures without
the persisted block keep the existing fallback copy.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from tests.unit.panel_harness import EVENT_DOM_SHIM, lit, node_path, run_esm

REPO_ROOT = Path(__file__).resolve().parents[2]
UI_DIR = REPO_ROOT / "addon" / "ui"


def _require_node() -> None:
    if not node_path():
        import pytest

        pytest.skip("node is not installed; the panel does not need it at runtime")


def _persisted(
    *,
    total: int,
    confirmed: int = 0,
    rejected: int = 300,
    provisional: int = 0,
    dominant: str | None = "not_independent",
    dominant_count: int | None = None,
    newest: str | None = "2026-12-26T07:46:27+00:00",
) -> dict[str, Any]:
    return {
        "available": True,
        "reason": None,
        "total": total,
        "confirmed": confirmed,
        "trainable_confirmed": confirmed,
        "rejected": rejected,
        "provisional": provisional,
        "group_only": 0,
        "rejection_reasons": {dominant: rejected} if dominant and rejected else {},
        "dominant_rejection_reason": dominant if rejected else None,
        "dominant_rejection_count": (dominant_count if dominant_count is not None else rejected)
        if (dominant and rejected)
        else 0,
        "newest_observation_at": newest,
    }


def _snapshot_with_one_estimate() -> dict[str, Any]:
    return {
        "observed_at": "2026-12-26T08:00:00Z",
        "reconciliation": {"main_w": 500.0, "identified_w": 0.0, "group_w": 0.0, "unknown_w": 500.0, "residual_w": 0.0},
        "device_estimates": [
            {"subject_id": "a", "point_w": None, "status": "unknown", "identifiability": "insufficient_evidence"},
            {"subject_id": "b", "point_w": 0.3, "status": "measured", "identifiability": "identifiable"},
        ],
    }


def _banner(health, status, snapshot, quality, diagnostics) -> dict:
    _require_node()
    program = (
        "import { statusBanner } from './reasons.js';\n"
        f"const m = statusBanner({lit(health)}, {lit(status)}, {lit(snapshot)}, {lit(quality)}, {lit(diagnostics)});\n"
        "console.log(JSON.stringify(m));\n"
    )
    return run_esm(program, shim=EVENT_DOM_SHIM)


def _first_run(health, status, recon, snapshot) -> dict | None:
    _require_node()
    program = (
        "import { overviewFirstRunState } from './view-overview.js';\n"
        f"const node = overviewFirstRunState({lit(health)}, {lit(status)}, {lit(recon)}, {lit(snapshot)});\n"
        "console.log(JSON.stringify({ present: Boolean(node), text: node ? node.textContent : null }));\n"
    )
    out = run_esm(program, shim=EVENT_DOM_SHIM)
    return out["text"] if out["present"] else None


def _health(persisted: dict[str, Any] | None, *, samples_seen: Any = 0, active: bool = True, effective: str = "learning", **extra) -> dict:
    learning: dict[str, Any] = {
        "enabled": True,
        "active": active,
        "effective_state": effective,
    }
    if samples_seen is not None:
        learning["samples_seen"] = samples_seen
    if persisted is not None:
        learning["persisted"] = persisted
    learning.update(extra)
    return {
        "status": "ok",
        "ha_connected": True,
        "details": {"topology": {"configured": True, "devices": 38}, "learning_status": learning},
    }


def test_banner_rejected_only_persisted_never_claims_no_sample_offered() -> None:
    health = _health(_persisted(total=483, rejected=483), effective="blocked", blocked_by="observed_rejections")
    model = _banner(health, None, _snapshot_with_one_estimate(), None, None)
    assert model["headline"] == "Still learning."
    assert model["detail"] == (
        "1 of 38 devices estimated so far. Learning has 483 readings stored all-time "
        "(483 rejected, mostly because another load changed at the same time); 0 new this run so far."
    ), model
    assert "has not accepted a sample yet" not in model["detail"]
    assert "no sample has been offered" not in model["detail"]


def test_banner_mixed_persisted_reports_accepted_and_rejected() -> None:
    health = _health(_persisted(total=488, confirmed=5, rejected=483))
    model = _banner(health, None, _snapshot_with_one_estimate(), None, None)
    assert model["headline"] == "Still learning."
    assert model["detail"] == (
        "1 of 38 devices estimated so far. Learning has 488 readings stored all-time "
        "(5 confirmed, 483 rejected, mostly because another load changed at the same time); 0 new this run so far."
    ), model
    assert "has not accepted a sample yet" not in model["detail"]


def test_banner_samples_seen_absent_but_persisted_present_uses_persisted_truth() -> None:
    health = _health(_persisted(total=483, rejected=483), samples_seen=None, effective="blocked")
    health["details"]["samples_ingested"] = 0
    model = _banner(health, None, _snapshot_with_one_estimate(), None, None)
    assert model["headline"] == "Still learning."
    assert "483 readings stored" in model["detail"], model
    assert "has not accepted a sample yet" not in model["detail"]


def test_banner_persisted_zero_keeps_empty_db_fallback_copy() -> None:
    health = _health(_persisted(total=0, rejected=0, dominant=None, newest=None))
    model = _banner(health, None, _snapshot_with_one_estimate(), None, None)
    assert model["headline"] == "Still learning."
    assert model["detail"] == (
        "1 of 38 devices estimated so far; learning has not accepted a sample yet."
    ), model


def test_banner_absent_persisted_block_keeps_fallback() -> None:
    health = _health(None)
    model = _banner(health, None, _snapshot_with_one_estimate(), None, None)
    assert model["detail"] == (
        "1 of 38 devices estimated so far; learning has not accepted a sample yet."
    ), model


def test_banner_persisted_unavailable_is_not_treated_as_zero() -> None:
    unavailable = {
        "available": False,
        "reason": "learning_observations unavailable",
        "total": None,
        "confirmed": None,
        "rejected": None,
        "provisional": None,
        "dominant_rejection_reason": None,
        "dominant_rejection_count": None,
        "newest_observation_at": None,
    }
    health = _health(unavailable)
    model = _banner(health, None, _snapshot_with_one_estimate(), None, None)
    # An unavailable persisted block must not fabricate "0" or the no-sample claim.
    assert model["detail"] != (
        "1 of 38 devices estimated so far; learning has not accepted a sample yet."
    ), model
    assert "0 persisted" not in model["detail"]
    assert "unavailable" in model["detail"].lower() or "not available" in model["detail"].lower(), model


def test_first_run_notice_leaves_persisted_sentence_to_the_banner() -> None:
    # dev.30: the banner already carries the persisted-observation sentence and
    # the headline count, so the first-run notice only adds what it lacks.
    health = _health(_persisted(total=483, rejected=483), effective="blocked")
    status = {"learning": {"active": True}, "inference": {}}
    snapshot = _snapshot_with_one_estimate()
    recon = snapshot["reconciliation"]
    text = _first_run(health, status, recon, snapshot)
    assert text is not None
    assert "Still learning" in text
    assert "Learning has" not in text
    assert "measured yet" not in text
    assert "Accounted for says 0%" in text
    assert "has not accepted a sample yet" not in text


def test_first_run_notice_mixed_persisted_and_accounted_at_least_half_is_suppressed() -> None:
    health = _health(_persisted(total=488, confirmed=5, rejected=483))
    status = {"learning": {"active": True}, "inference": {}}
    snapshot = _snapshot_with_one_estimate()
    # Accounted for >= 50%: the first-run notice is suppressed even with rejects.
    recon = {"main_w": 100.0, "identified_w": 60.0, "group_w": 0.0, "unknown_w": 40.0}
    assert _first_run(health, status, recon, snapshot) is None


def test_first_run_notice_suppressed_when_ha_disconnected() -> None:
    health = _health(_persisted(total=483, rejected=483))
    health["ha_connected"] = False
    health["details"]["ha_state"] = "disconnected"
    status = {"learning": {"active": True}, "inference": {}}
    snapshot = _snapshot_with_one_estimate()
    assert _first_run(health, status, snapshot["reconciliation"], snapshot) is None


def test_banner_ha_disconnected_wins_over_persisted() -> None:
    health = _health(_persisted(total=483, rejected=483))
    health["ha_connected"] = False
    health["details"]["ha_state"] = "disconnected"
    model = _banner(health, None, _snapshot_with_one_estimate(), None, None)
    assert model["tone"] == "warn"
    assert model["headline"] == "Home Assistant is not connected."
    assert "readings stored" not in model["detail"]


def test_models_available_true_empty_registry_does_not_warn() -> None:
    _require_node()
    diagnostics = {
        "models": {
            "available": True,
            "count": 0,
            "model_set_id": "mset-e3b0c44298fc",
            "devices": {},
        }
    }
    health = _health(_persisted(total=488, confirmed=5, rejected=483))
    model = _banner(health, None, _snapshot_with_one_estimate(), None, diagnostics)
    assert model["headline"] == "Still learning."
    assert "without learned load models" not in model["headline"]

    # Healthy fresh engine with an empty wired registry: no warning banner.
    healthy = {
        "status": "ok",
        "ha_connected": True,
        "details": {
            "topology": {"configured": True, "devices": 2},
            "samples_ingested": 10,
            "learning_status": {"samples_seen": 40, "persisted": _persisted(total=488, confirmed=5, rejected=483)},
        },
    }
    snapshot = {
        "observed_at": "2026-12-26T08:00:00Z",
        "device_estimates": [
            {"subject_id": "a", "point_w": 10.0, "status": "measured", "identifiability": "identifiable"},
        ],
    }
    ok = _banner(healthy, None, snapshot, None, diagnostics)
    assert ok["headline"] == "Running.", ok
    assert "without learned load models" not in ok["headline"]
    assert "no model registry wired" not in str(ok)


def test_models_unavailable_false_still_warns_and_never_leaks_raw_reason() -> None:
    diagnostics = {"models": {"available": False, "reason": "no model registry wired"}}
    healthy = {
        "status": "ok",
        "ha_connected": True,
        "details": {
            "topology": {"configured": True, "devices": 2},
            "samples_ingested": 10,
            "learning_status": {"samples_seen": 40},
        },
    }
    snapshot = {
        "observed_at": "2026-12-26T08:00:00Z",
        "device_estimates": [
            {"subject_id": "a", "point_w": 10.0, "status": "measured", "identifiability": "identifiable"},
        ],
    }
    model = _banner(healthy, None, snapshot, None, diagnostics)
    assert model["tone"] == "warn"
    assert model["headline"] == "The inference backend is running without learned load models."
    assert "no model registry wired" not in str(model)


def test_models_diagnostics_reason_absent_does_not_warn() -> None:
    healthy = {
        "status": "ok",
        "ha_connected": True,
        "details": {
            "topology": {"configured": True, "devices": 2},
            "samples_ingested": 10,
            "learning_status": {"samples_seen": 40},
        },
    }
    snapshot = {
        "observed_at": "2026-12-26T08:00:00Z",
        "device_estimates": [
            {"subject_id": "a", "point_w": 10.0, "status": "measured", "identifiability": "identifiable"},
        ],
    }
    model = _banner(healthy, None, snapshot, None, {"models": {"count": 0}})
    assert model["headline"] == "Running.", model
