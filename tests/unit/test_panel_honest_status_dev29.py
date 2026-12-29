"""dev.29 fix D: panel honest learning card when rejections dominate but a model is active.

A live dev.28 engine had 21 confirmed, trainable observations and an active
model, with 486 of 507 persisted observations rejected (mostly
not_independent).  The engine's honest state is ``learning`` (not ``blocked``);
the panel must not show a ``Blocked`` badge or claim no model can be trained.
"""

from __future__ import annotations

from typing import Any

from tests.unit.panel_harness import DOM_SHIM, EVENT_DOM_SHIM, lit, node_path, run_esm


def _require_node() -> None:
    if not node_path():
        import pytest

        pytest.skip("node is not installed; the panel does not need it at runtime")


def _persisted() -> dict[str, Any]:
    return {
        "available": True,
        "reason": None,
        "total": 507,
        "confirmed": 21,
        "trainable_confirmed": 21,
        "rejected": 486,
        "provisional": 0,
        "group_only": 0,
        "rejection_reasons": {"not_independent": 486},
        "dominant_rejection_reason": "not_independent",
        "dominant_rejection_count": 486,
        "newest_observation_at": "2026-12-27T08:00:00+00:00",
    }


SUMMARY = (
    "Learning is running; 486 of 507 persisted observations were rejected, "
    "mostly not_independent (another load changed at the same time); "
    "21 confirmed, 21 trainable."
)


def _learning() -> dict[str, Any]:
    return {
        "enabled": True,
        "active": True,
        "effective_state": "learning",
        "blocked_by": None,
        "mostly_rejected": True,
        "active_model_count": 1,
        "samples_seen": 2,
        "samples_accepted": 1,
        "samples_rejected": 1,
        "acceptance_rate": 0.5,
        "rejection_reasons": {"model_inconsistent": 1},
        "dominant_rejection_reason": "model_inconsistent",
        "dominant_rejection_count": 1,
        "counters_scope": "since_start",
        "persisted": _persisted(),
        "promotion_readiness": {
            "available": True,
            "reason": None,
            "required_events": 5,
            "subjects": [],
            "awaiting_count": 0,
            "ready_count": 0,
            "blocked_count": 0,
        },
        "newest_observation_at": "2026-12-27T08:00:00+00:00",
        "summary": SUMMARY,
        "remedy": None,
        "topology_note": None,
    }


def _snapshot() -> dict[str, Any]:
    return {
        "observed_at": "2026-12-27T08:00:00Z",
        "reconciliation": {
            "main_w": 500.0,
            "identified_w": 0.0,
            "group_w": 0.0,
            "unknown_w": 500.0,
            "residual_w": 0.0,
        },
        "device_estimates": [
            {"subject_id": "a", "point_w": None, "status": "unknown", "identifiability": "insufficient_evidence"},
            {"subject_id": "b", "point_w": 0.3, "status": "measured", "identifiability": "identifiable"},
        ],
    }


def _health() -> dict[str, Any]:
    return {
        "status": "ok",
        "ha_connected": True,
        "learning_active": True,
        "contract_version": "4.4.0",
        "engine_version": "0.3.0-dev.29",
        "details": {
            "topology": {"configured": True, "devices": 38, "status": "structural", "version": "topo-10"},
            "learning_status": _learning(),
        },
    }


def _status() -> dict[str, Any]:
    return {
        "status": "ok",
        "ha_connected": True,
        "learning": _learning(),
        "inference": {"backend_status": {"learning_status": _learning()}},
    }


def test_banner_does_not_call_learning_blocked_or_still_learning() -> None:
    _require_node()
    program = (
        "import { statusBanner } from './reasons.js';\n"
        f"const model = statusBanner({lit(_health())}, {lit(_status())}, {lit(_snapshot())}, null, null);\n"
        "console.log(JSON.stringify(model));\n"
    )
    model = run_esm(program, shim=EVENT_DOM_SHIM)
    assert model["headline"] != "Still learning.", model
    assert "blocked" not in str(model).lower(), model
    assert model["headline"] == "Running.", model


def test_overview_system_card_shows_active_not_blocked() -> None:
    _require_node()
    program = (
        "import { systemCard } from './view-overview.js';\n"
        f"const card = systemCard({lit(_health())}, {lit(_status())}, {lit(_snapshot())});\n"
        "const walk = (n, out = []) => { out.push(n); for (const c of n.children || []) if (c instanceof Node) walk(c, out); return out; };\n"
        "const rows = walk(card).filter((n) => n.tagName === 'tr' || n.className === 'kv-row' || n.className === 'kv');\n"
        "console.log(JSON.stringify({ text: card.textContent, rows: rows.map((r) => r.textContent) }));\n"
    )
    out = run_esm(program, shim=DOM_SHIM)
    text = out["text"]
    assert "Blocked" not in text, text
    assert "Active" in text, text


def test_diagnostics_engine_card_shows_active_and_never_blocked() -> None:
    _require_node()
    health = _health()
    status = _status()
    report = {
        "generated_at": "2026-12-27T08:00:00Z",
        "ok": True,
        "engine_health": {"status": "ok", "learning_active": True},
        "home_assistant": {"connected": True, "state": "connected"},
        "models": {"available": True, "count": 1, "model_set_id": "mset-x", "devices": {}},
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
        "console.log(JSON.stringify({ engine: engine ? engine.textContent : null, banner: walk(root).map((n) => n.textContent).join(' ') }));\n"
    )
    out = run_esm(program, shim=EVENT_DOM_SHIM)
    engine = out["engine"] or ""
    assert "Blocked" not in engine, engine
    assert "Active" in engine, engine
    assert "Blocked" not in out["banner"], out["banner"]


def test_overview_first_run_keeps_device_coverage_copy_without_blocked_claim() -> None:
    _require_node()
    program = (
        "import { overviewFirstRunState } from './view-overview.js';\n"
        f"const node = overviewFirstRunState({lit(_health())}, {lit(_status())}, {lit(_snapshot()['reconciliation'])}, {lit(_snapshot())});\n"
        "console.log(JSON.stringify({ present: Boolean(node), text: node ? node.textContent : null }));\n"
    )
    out = run_esm(program, shim=EVENT_DOM_SHIM)
    text = out["text"] or ""
    assert out["present"] is True
    assert "Still learning" in text
    # dev.30: the persisted observation sentence lives on the banner once; the
    # first-run notice only adds what the banner lacks.
    assert "Learning has" not in text, text
    assert "Accounted for says" in text, text
    assert "blocked" not in text.lower(), text
    assert "no model can be trained" not in text.lower(), text
