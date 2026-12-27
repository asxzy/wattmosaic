"""dev.30 panel trust fixes F1 (six fixes), executed against the real ES modules.

Fixtures are minimal payloads modelled on the dev.29 live install (never the
live household data itself):
* Diagnostics banner uses the shared snapshot count (1 of 38 on every tab) and
  omits the count when no snapshot is available instead of fabricating 0;
* promotion readiness never says "No model version yet" beside an active model,
  lists every awaiting subject by plain name, and does not repeat the persisted
  observation sentence already on the banner;
* rejection codes are rendered as plain words in one shared helper and appear
  in the Help glossary;
* Overview's first-run notice stops repeating the banner's persisted sentence
  and headline count;
* the Learned models table links by plain device name, keeps raw ids behind the
  Raw IDs toggle/title, and is readable at 390 px with 44 px tap targets;
* ``#/discover`` redirects to Topology (no "Home overview" heading).
"""

from __future__ import annotations

from typing import Any

from tests.unit.panel_harness import EVENT_DOM_SHIM, lit, node_path, run_esm


def _require_node() -> None:
    if not node_path():
        import pytest

        pytest.skip("node is not installed; the panel does not need it at runtime")


THEATER = "dev_auto_media_room_basement_theater_pot_lights"
VANITY = "dev_auto_master_ensuite_bathroom_master_ensuite_bathroom_vanity_lights"
DOCK = "dev_auto_basement_laundry_basement_dock_mop_drying"
STRIP = "dev_auto_master_ensuite_bathroom_master_ensuite_bathroom_strip_lights"
VENT = "dev_auto_upper_floor_ventilator_call"


def _persisted() -> dict[str, Any]:
    return {
        "available": True,
        "reason": None,
        "total": 508,
        "confirmed": 21,
        "trainable_confirmed": 21,
        "rejected": 487,
        "provisional": 0,
        "group_only": 0,
        "rejection_reasons": {"not_independent": 485, "model_inconsistent": 2},
        "dominant_rejection_reason": "not_independent",
        "dominant_rejection_count": 485,
        "newest_observation_at": "2026-12-27T18:00:00+00:00",
    }


def _readiness() -> dict[str, Any]:
    def subject(sid: str, independent: int, *, active: bool = False) -> dict[str, Any]:
        return {
            "subject_kind": "device",
            "subject_id": sid,
            "confirmed_observations": independent,
            "independent_events": independent,
            "required_events": 5,
            "remaining_events": max(0, 5 - independent),
            "ready": False,
            "has_active_model": active,
            "blocked_by_validation": False,
            "reason": "active_model" if active else f"insufficient_independent_events:{independent}<5",
        }

    return {
        "available": True,
        "reason": None,
        "required_events": 5,
        "subjects": [
            subject(THEATER, 9, active=True),
            subject(VANITY, 3),
            subject(DOCK, 2),
            subject(STRIP, 1),
            subject(VENT, 1),
        ],
        "awaiting_count": 4,
        "ready_count": 0,
        "blocked_count": 0,
    }


def _learning() -> dict[str, Any]:
    return {
        "enabled": True,
        "active": True,
        "effective_state": "learning",
        "samples_seen": 0,
        "samples_accepted": 0,
        "samples_rejected": 0,
        "acceptance_rate": None,
        "rejection_reasons": {},
        "dominant_rejection_reason": None,
        "dominant_rejection_count": 0,
        "blocked_by": None,
        "mostly_rejected": True,
        "active_model_count": 1,
        "persisted": _persisted(),
        "promotion_readiness": _readiness(),
        "summary": "Learning is running; 487 of 508 persisted observations were rejected.",
        "newest_observation_at": "2026-12-27T18:00:00+00:00",
    }


def _health() -> dict[str, Any]:
    return {
        "status": "ok",
        "ha_connected": True,
        "engine_version": "0.3.0-dev.29",
        "contract_version": "4.3.0",
        "uptime_seconds": 3600,
        "inference_last_run_at": "2026-12-27T18:00:00Z",
        "details": {
            "topology": {"configured": True, "devices": 38, "status": "structural", "version": "topo-1322"},
            "learning_status": _learning(),
            "raw_capture": {"days": 0, "enabled": False},
            "samples_ingested": 100,
        },
    }


def _status() -> dict[str, Any]:
    return {
        "status": "ok",
        "ha_connected": True,
        "learning": _learning(),
        "inference": {"backend_status": {"learning_status": _learning()}},
    }


def _snapshot() -> dict[str, Any]:
    return {
        "observed_at": "2026-12-27T18:00:00Z",
        "reconciliation": {
            "main_w": 2339.172,
            "identified_w": 0.0,
            "group_w": 0.0,
            "unknown_w": None,
            "residual_w": 2329.385,
        },
        "system_quality": {"overall_score": 0.9507},
        "device_estimates": [
            {
                "subject_kind": "device",
                "subject_id": "pd_from_ha_2b1a8126a74b6d8e4baab1d4ac93c8bf",
                "point_w": 0.0,
                "status": "measured",
                "identifiability": "identifiable",
            },
            {
                "subject_kind": "device",
                "subject_id": "pd_from_ha_unknown_cybertruck",
                "point_w": None,
                "status": "unknown",
                "identifiability": "insufficient_evidence",
            },
        ],
    }


def _diagnostics() -> dict[str, Any]:
    return {
        "generated_at": "2026-12-27T18:00:00Z",
        "ok": True,
        "contract_version": "4.3.0",
        "last_successful_processing_at": "2026-12-27T17:59:00Z",
        "engine_health": {"status": "ok", "learning_active": True, "engine_version": "0.3.0-dev.29"},
        "home_assistant": {"connected": True, "state": "connected"},
        "database": {"available": True, "healthy": True, "schema_current": True},
        "channels": {},
        "aligner": {},
        "errors": {},
        "configuration": {},
        "runtime": {},
        "models": {
            "available": True,
            "count": 1,
            "version_count": 1,
            "model_set_id": "mset-8bd7f0514944",
            "subjects": [THEATER],
            "devices": {
                THEATER: {
                    "version_id": f"mdl-{THEATER}-5",
                    "version": 5,
                    "model_type": "fixed",
                    "model_class": "fixed",
                    "basis": "DELTA",
                    "status": "active",
                    "sample_count": 5,
                    "confidence": None,
                    "created_at": "2026-12-27T17:51:16+00:00",
                }
            },
            "promotion_readiness": None,
            "no_models_reason": None,
        },
    }


def _matrix() -> dict[str, Any]:
    def row(row_id: str, label: str) -> dict[str, Any]:
        return {"row_id": row_id, "kind": "device", "label": label, "children": []}

    return {
        "rows": [
            row(THEATER, "Basement Theater Pot Lights"),
            row(VANITY, "Master Ensuite Bathroom Vanity Lights"),
            row(DOCK, "Basement Dock Mop drying"),
            row(STRIP, "Master Ensuite Bathroom Strip Lights"),
            row(VENT, "Upper Floor Ventilator Call"),
        ],
        "columns": [],
    }


_FETCH_AND_WALK = r"""
const __requests = [];
globalThis.__api = API;
globalThis.fetch = async (url, init) => {
  __requests.push([(init && init.method) || 'GET', String(url).replace(/^.*\/api\/v1/, '')]);
  const path = String(url).replace(/^.*\/api\/v1/, '').split('?')[0];
  if (path in __api && __api[path] !== null && __api[path] !== undefined) {
    return { ok: true, status: 200, text: async () => JSON.stringify(__api[path]) };
  }
  return { ok: false, status: 404, text: async () => '{"error":"not_found"}' };
};
document.querySelector = () => null;
document.querySelectorAll = () => [];
Node.prototype.scrollIntoView = function () {};
Node.prototype.focus = function () {};
Node.prototype.querySelectorAll = function () { return []; };
"""


def _diagnostics_api(**overrides: Any) -> dict[str, Any]:
    api = {
        "/diagnostics": _diagnostics(),
        "/status": _status(),
        "/health": _health(),
        "/snapshot": _snapshot(),
        "/matrix": _matrix(),
    }
    api.update(overrides)
    return api


_DIAG_PROGRAM = (
    "import { renderDiagnostics } from './view-diagnostics.js';\n"
    "const root = document.createElement('div');\n"
    "document.body.append(root);\n"
    "await renderDiagnostics(root, new AbortController().signal);\n"
    "const walk = (n, out = []) => { out.push(n); for (const c of n.children || []) if (c instanceof Node) walk(c, out); return out; };\n"
    "const has = (n, cls) => String((n && n.className) || '').split(/\\s+/).includes(cls);\n"
    "const nodes = walk(root);\n"
    "const banner = nodes.find((n) => has(n, 'status-banner'));\n"
    "const cards = nodes.filter((n) => n.tagName === 'section' && has(n, 'card'));\n"
    "const titleOf = (c) => { const h = walk(c).find((k) => k.tagName === 'h2'); return h ? h.textContent : null; };\n"
    "const byTitle = (t) => cards.find((c) => titleOf(c) === t);\n"
    "const engine = byTitle('Engine');\n"
    "const models = byTitle('Learned models');\n"
    "const links = models ? walk(models).filter((n) => n.tagName === 'a').map((n) => ({ text: n.textContent, href: n.attrs.href, title: n.attrs.title || '' })) : [];\n"
    "const rawSpans = models ? walk(models).filter((n) => has(n, 'raw-id')).map((n) => ({ text: n.textContent, hidden: Boolean(n.hidden === true || (n.attrs && n.attrs.hidden !== undefined)), title: n.attrs.title || '' })) : [];\n"
    "console.log(JSON.stringify({\n"
    "  banner: banner ? banner.textContent : null,\n"
    "  engine: engine ? engine.textContent : null,\n"
    "  models: models ? models.textContent : null,\n"
    "  links, rawSpans,\n"
    "  text: root.textContent,\n"
    "  requests: __requests,\n"
    "}));\n"
)


def _render_diag(api: dict[str, Any]) -> dict[str, Any]:
    _require_node()
    program = _FETCH_AND_WALK.replace("API", lit(api)) + _DIAG_PROGRAM
    return run_esm(program, shim=EVENT_DOM_SHIM)


# --------------------------------------------------------------------------- #
# Fix 1 — Diagnostics banner shares the snapshot count; absent snapshot omits
# --------------------------------------------------------------------------- #


def test_diagnostics_banner_uses_shared_snapshot_count_and_plain_rejection_words() -> None:
    out = _render_diag(_diagnostics_api())
    banner = out["banner"] or ""
    assert "1 of 38 devices estimated so far" in banner, banner
    assert "0 of 38" not in banner, banner
    assert "508 persisted observations" in banner, banner
    assert "mostly because another load changed at the same time" in banner, banner
    assert "not_independent" not in banner, banner
    assert all(method == "GET" for method, _ in out["requests"]), out["requests"]
    assert "/snapshot" in [p for _, p in out["requests"]]


def test_diagnostics_banner_omits_count_when_snapshot_is_absent() -> None:
    out = _render_diag(_diagnostics_api(**{"/snapshot": None}))
    banner = out["banner"] or ""
    assert "0 of 38" not in banner, banner
    assert "of 38" not in banner, banner
    assert "508 persisted observations" in banner, banner


def test_status_banner_with_persisted_truth_omits_count_without_snapshot() -> None:
    _require_node()
    program = (
        "import { statusBanner } from './reasons.js';\n"
        f"const health = {lit(_health())};\n"
        f"const status = {lit(_status())};\n"
        f"const snapshot = {lit(_snapshot())};\n"
        "const absent = statusBanner(health, status, null, null, null);\n"
        "const present = statusBanner(health, status, snapshot, null, null);\n"
        "console.log(JSON.stringify({ absent, present }));\n"
    )
    out = run_esm(program, shim=EVENT_DOM_SHIM)
    assert "of 38" not in out["absent"]["detail"], out["absent"]
    assert "508 persisted observations" in out["absent"]["detail"], out["absent"]
    assert out["present"]["detail"].startswith("1 of 38 devices estimated so far."), out["present"]


def test_debug_banner_uses_snapshot_count_like_every_other_tab() -> None:
    _require_node()
    api = {
        "/events": [],
        "/runtime-metrics": {},
        "/health": _health(),
        "/snapshot": _snapshot(),
        "/samples": {"samples": [], "count": 0, "raw_capture": {"days": 0, "enabled": False}},
    }
    program = (
        _FETCH_AND_WALK.replace("API", lit(api))
        + "import { renderDebug } from './view-debug.js';\n"
        + "const root = document.createElement('div');\n"
        + "document.body.append(root);\n"
        + "await renderDebug(root, new AbortController().signal);\n"
        + "const walk = (n, out = []) => { out.push(n); for (const c of n.children || []) if (c instanceof Node) walk(c, out); return out; };\n"
        + "const banner = walk(root).find((n) => String((n && n.className) || '').split(/\\s+/).includes('status-banner'));\n"
        + "console.log(JSON.stringify({ banner: banner ? banner.textContent : null, requests: __requests }));\n"
    )
    out = run_esm(program, shim=EVENT_DOM_SHIM)
    banner = out["banner"] or ""
    assert "1 of 38 devices estimated so far" in banner, banner
    assert "0 of 38" not in banner, banner
    assert all(method == "GET" for method, _ in out["requests"]), out["requests"]
