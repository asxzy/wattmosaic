"""dev.29 fix D: honest learning state when rejections dominate but learning works.

A live dev.28 engine had 21 confirmed, trainable observations and an active
theater model, yet reported ``effective_state: "blocked"`` because 486 of 507
persisted observations were rejected (mostly ``not_independent``).  ``blocked``
must mean learning truly cannot train (almost all rejected AND no trainable
confirmed observations AND no active model); otherwise the state stays
``learning`` and the summary carries the rejection story honestly.
"""

from __future__ import annotations

from typing import Any

from wattmosaic_engine.learning.reporting import build_learning_status


def _persisted(
    *,
    total: int,
    confirmed: int,
    trainable: int | None = None,
    rejected: int,
    dominant: str | None = "not_independent",
    dominant_count: int | None = None,
) -> dict[str, Any]:
    return {
        "available": True,
        "reason": None,
        "total": total,
        "confirmed": confirmed,
        "trainable_confirmed": confirmed if trainable is None else trainable,
        "rejected": rejected,
        "provisional": 0,
        "group_only": 0,
        "rejection_reasons": ({dominant: rejected} if dominant and rejected else {}),
        "dominant_rejection_reason": dominant if rejected else None,
        "dominant_rejection_count": (
            dominant_count if dominant_count is not None else rejected
        )
        if dominant and rejected
        else 0,
        "newest_observation_at": "2026-12-27T08:00:00+00:00",
    }


def _live_persisted() -> dict[str, Any]:
    return _persisted(total=507, confirmed=21, trainable=21, rejected=486)


def test_mostly_rejected_but_trainable_with_active_model_stays_learning() -> None:
    status = build_learning_status(
        enabled=True,
        active=True,
        samples_seen=2,
        samples_accepted=1,
        samples_rejected=1,
        rejection_reasons={"model_inconsistent": 1},
        persisted=_live_persisted(),
        active_model_count=1,
    )
    assert status["effective_state"] == "learning"
    assert status["blocked_by"] is None
    assert status["mostly_rejected"] is True
    summary = status["summary"]
    assert "507" in summary and "486" in summary, summary
    assert "21 confirmed" in summary, summary
    assert "21 trainable" in summary, summary
    assert "not_independent" in summary, summary
    assert "no model can be trained" not in summary.lower(), summary


def test_mostly_rejected_with_trainable_confirmed_but_no_active_model_stays_learning() -> None:
    status = build_learning_status(
        enabled=True,
        active=True,
        persisted=_live_persisted(),
        active_model_count=0,
    )
    assert status["effective_state"] == "learning"
    assert status["blocked_by"] is None
    assert "21 confirmed" in status["summary"], status["summary"]
    assert "21 trainable" in status["summary"], status["summary"]
    assert "no model can be trained" not in status["summary"].lower()


def test_mostly_rejected_with_zero_trainable_and_no_active_model_is_blocked() -> None:
    status = build_learning_status(
        enabled=True,
        active=True,
        persisted=_persisted(total=500, confirmed=0, rejected=500),
        active_model_count=0,
    )
    assert status["effective_state"] == "blocked"
    assert status["blocked_by"] == "observed_rejections"
    assert "500" in status["summary"] and "rejected" in status["summary"]
    assert "not_independent" in status["summary"]


def test_mostly_rejected_with_active_model_and_zero_trainable_is_not_blocked() -> None:
    status = build_learning_status(
        enabled=True,
        active=True,
        persisted=_persisted(total=500, confirmed=0, rejected=500),
        active_model_count=1,
    )
    assert status["effective_state"] == "learning"
    assert status["blocked_by"] is None
    assert "no model can be trained" not in status["summary"].lower()
    assert "active model" in status["summary"].lower(), status["summary"]


def test_since_start_all_rejected_with_no_persisted_data_is_still_blocked() -> None:
    unavailable = build_learning_status(
        enabled=True,
        active=True,
        samples_seen=50,
        samples_accepted=0,
        samples_rejected=50,
        rejection_reasons={"not_independent": 50},
        persisted={"available": False, "reason": "db unavailable"},
        active_model_count=None,
    )
    assert unavailable["effective_state"] == "blocked"
    assert unavailable["blocked_by"] == "observed_rejections"

    empty = build_learning_status(
        enabled=True,
        active=True,
        samples_seen=50,
        samples_accepted=0,
        samples_rejected=50,
        rejection_reasons={"not_independent": 50},
        persisted=_persisted(total=0, confirmed=0, rejected=0, dominant=None),
        active_model_count=0,
    )
    assert empty["effective_state"] == "blocked"
    assert empty["blocked_by"] == "observed_rejections"


def test_unavailable_persisted_is_never_blocked_by_fabricated_zeros() -> None:
    for unavailable in (
        None,
        {"available": False, "reason": "learning_observations unavailable"},
    ):
        status = build_learning_status(
            enabled=True,
            active=True,
            samples_seen=0,
            samples_accepted=0,
            persisted=unavailable,
            active_model_count=0,
        )
        assert status["effective_state"] == "learning", unavailable
        assert status["blocked_by"] is None
        persisted = status["persisted"]
        assert persisted["available"] is False
        assert persisted["total"] is None
        assert persisted["confirmed"] is None
        assert persisted["rejected"] is None
        assert persisted["trainable_confirmed"] is None


def test_not_independent_explained_briefly_in_summary() -> None:
    status = build_learning_status(
        enabled=True,
        active=True,
        persisted=_live_persisted(),
        active_model_count=1,
    )
    summary = status["summary"].lower()
    assert "not_independent" in summary
    assert "at the same time" in summary or "same event" in summary, status["summary"]
