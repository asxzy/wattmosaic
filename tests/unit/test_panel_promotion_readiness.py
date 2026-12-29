"""Panel copy for promotion readiness never calls a validation-blocked subject awaiting.

The engine distinguishes three non-active states per subject: ``awaiting`` (fewer
than the required independent confirmed events), ``blocked_by_validation``
(reached the event bar but the fitted candidate failed the validation gate, with
its real ``per_class_criterion_failed:...`` reason), and ``ready`` (passed but
not yet promoted).  The Diagnostics panel must mirror that: a blocked subject is
reported with its validation reason and never described as "awaiting the
promotion gate".
"""

from __future__ import annotations

from typing import Any

from tests.unit.panel_harness import EVENT_DOM_SHIM, lit, node_path, run_esm

SUBJECT = "dev_auto_media_room_basement_theater_pot_lights"
REASON = "per_class_criterion_failed:fixed_relative_mae:0.857>0.15"
PERSISTED = {
    "available": True,
    "reason": None,
    "total": 7,
    "confirmed": 7,
    "trainable_confirmed": 6,
    "rejected": 0,
    "provisional": 0,
    "group_only": 1,
    "rejection_reasons": {},
    "dominant_rejection_reason": None,
    "dominant_rejection_count": 0,
    "newest_observation_at": "2026-12-23T03:47:12+00:00",
}


def _require_node() -> None:
    if not node_path():
        import pytest

        pytest.skip("node is not installed; the panel does not need it at runtime")


def _subject(**overrides: Any) -> dict[str, Any]:
    entry = {
        "subject_kind": "device",
        "subject_id": SUBJECT,
        "confirmed_observations": 7,
        "independent_events": 5,
        "required_events": 5,
        "remaining_events": 0,
        "ready": False,
        "has_active_model": False,
        "blocked_by_validation": True,
        "reason": REASON,
    }
    entry.update(overrides)
    return entry


def _learning_readiness(
    subjects: list[dict[str, Any]],
    *,
    awaiting_count: int,
    ready_count: int,
    blocked_count: int,
    summary: str = "Learning is running; 7 persisted observations: 7 confirmed, 0 rejected.",
) -> dict[str, Any]:
    return {
        "enabled": True,
        "active": True,
        "effective_state": "learning",
        "samples_seen": 0,
        "summary": summary,
        "persisted": PERSISTED,
        "promotion_readiness": {
            "available": True,
            "reason": None,
            "required_events": 5,
            "subjects": subjects,
            "awaiting_count": awaiting_count,
            "ready_count": ready_count,
            "blocked_count": blocked_count,
        },
    }


def _sentence(learning: dict[str, Any]) -> str | None:
    _require_node()
    program = (
        "import { promotionReadinessSentence } from './view-diagnostics.js';\n"
        f"console.log(JSON.stringify({{ sentence: promotionReadinessSentence({lit(learning)}) }}));\n"
    )
    return run_esm(program, shim=EVENT_DOM_SHIM)["sentence"]


def test_blocked_subject_reports_validation_reason_not_awaiting() -> None:
    learning = _learning_readiness(
        [_subject()], awaiting_count=0, ready_count=0, blocked_count=1
    )
    sentence = _sentence(learning)
    assert sentence is not None
    assert "Media Room Basement Theater Pot Lights" in sentence and REASON in sentence, sentence
    assert SUBJECT not in sentence, sentence
    assert "failed validation" in sentence, sentence
    assert "awaiting" not in sentence.lower(), sentence
    assert "highest readiness" not in sentence.lower(), sentence


def test_awaiting_subject_keeps_the_promotion_gate_wording() -> None:
    entry = {
        "subject_kind": "device",
        "subject_id": SUBJECT,
        "confirmed_observations": 2,
        "independent_events": 1,
        "required_events": 5,
        "remaining_events": 4,
        "ready": False,
        "has_active_model": False,
        "blocked_by_validation": False,
        "reason": "insufficient_independent_events:1<5",
    }
    learning = _learning_readiness(
        [entry], awaiting_count=1, ready_count=0, blocked_count=0
    )
    sentence = _sentence(learning)
    assert sentence is not None
    assert "1 load is still learning — each needs 5 confirmed on/off changes" in sentence, sentence
    assert "Media Room Basement Theater Pot Lights 1/5" in sentence, sentence
    assert SUBJECT not in sentence, sentence
    assert "failed validation" not in sentence, sentence


def test_mixed_awaiting_and_blocked_names_both_without_contradiction() -> None:
    awaiting = _subject(
        subject_id="dev_awaiting",
        confirmed_observations=2,
        independent_events=1,
        remaining_events=4,
        blocked_by_validation=False,
        reason="insufficient_independent_events:1<5",
    )
    learning = _learning_readiness(
        [_subject(), awaiting], awaiting_count=1, ready_count=0, blocked_count=1
    )
    sentence = _sentence(learning)
    assert sentence is not None
    assert "1 load is still learning — each needs 5 confirmed on/off changes" in sentence, sentence
    assert "Awaiting 1/5" in sentence, sentence
    assert "dev_awaiting" not in sentence, sentence
    assert "1 load reached 5 confirmed on/off changes but failed validation" in sentence, sentence
    assert f"Media Room Basement Theater Pot Lights 5/5 (failed validation: {REASON})" in sentence, sentence
    assert SUBJECT not in sentence, sentence


def test_ready_subject_is_reported_as_pending_promotion_not_awaiting() -> None:
    entry = _subject(ready=True, blocked_by_validation=False, reason="ready")
    learning = _learning_readiness(
        [entry], awaiting_count=0, ready_count=1, blocked_count=0
    )
    sentence = _sentence(learning)
    assert sentence is not None
    assert "1 load reached 5 confirmed on/off changes and is waiting to be promoted" in sentence, sentence
    assert "awaiting" not in sentence.lower(), sentence


def test_unavailable_readiness_produces_no_sentence() -> None:
    learning = {
        "enabled": True,
        "active": True,
        "promotion_readiness": {"available": False, "reason": "unavailable"},
    }
    assert _sentence(learning) is None


def test_diagnostics_engine_cell_and_models_card_show_blocked_reason() -> None:
    _require_node()
    learning = _learning_readiness(
        [_subject()], awaiting_count=0, ready_count=0, blocked_count=1
    )
    health = {
        "status": "ok",
        "ha_connected": True,
        "contract_version": "4.4.0",
        "details": {"learning_status": learning},
    }
    status = {"status": "ok", "ha_connected": True, "learning": learning}
    report = {
        "generated_at": "2026-12-26T08:00:00Z",
        "ok": True,
        "engine_health": {"status": "ok", "learning_active": True},
        "home_assistant": {"connected": True, "state": "connected"},
        "models": {
            "available": True,
            "count": 0,
            "model_set_id": "mset-e3b0c44298fc",
            "devices": {},
            "promotion_readiness": learning["promotion_readiness"],
            "no_models_reason": (
                f"No model version yet: 1 subject reached 5 independent confirmed "
                f"events but failed validation ({SUBJECT}: {REASON})."
            ),
        },
    }
    api = {"/diagnostics": report, "/status": status, "/health": health}
    program = (
        "const __api = " + lit(api) + ";\n"
        "globalThis.fetch = async (url) => {\n"
        "  const path = String(url).replace(/^.*\\/api\\/v1/, '').split('?')[0];\n"
        "  if (path in __api) return { ok: true, status: 200, text: async () => JSON.stringify(__api[path]) };\n"
        "  return { ok: false, status: 404, text: async () => '{\"error\":\"not_found\"}' };\n"
        "};\n"
        "Node.prototype.scrollIntoView = function () {};\n"
        "Node.prototype.focus = function () {};\n"
        "Node.prototype.querySelectorAll = function () { return []; };\n"
        "import { renderDiagnostics } from './view-diagnostics.js';\n"
        "const root = document.createElement('div');\n"
        "document.body.append(root);\n"
        "await renderDiagnostics(root, new AbortController().signal);\n"
        "const walk = (n, out = []) => { out.push(n); for (const c of n.children || []) if (c instanceof Node) walk(c, out); return out; };\n"
        "const cards = walk(root).filter((n) => n.tagName === 'section' && String(n.className || '').includes('card'));\n"
        "const titleOf = (c) => { const h = walk(c).find((k) => k.tagName === 'h2'); return h ? h.textContent : null; };\n"
        "const engine = cards.find((c) => titleOf(c) === 'Engine');\n"
        "const models = cards.find((c) => titleOf(c) === 'Learned models');\n"
        "console.log(JSON.stringify({ engine: engine ? engine.textContent : null, models: models ? models.textContent : null }));\n"
    )
    out = run_esm(program, shim=EVENT_DOM_SHIM)
    engine = out["engine"] or ""
    models = out["models"] or ""
    assert REASON in engine, engine
    assert "failed validation" in engine, engine
    assert "promotion gate" not in engine, engine
    assert REASON in models, models
    assert f"Media Room Basement Theater Pot Lights 5/5 (failed validation: {REASON})" in models, models
    assert "promotion gate" not in models, models
