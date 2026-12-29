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
        "contract_version": "4.4.0",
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
        "contract_version": "4.4.0",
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
    assert "508 readings stored" in banner, banner
    assert "mostly because another load changed at the same time" in banner, banner
    assert "not_independent" not in banner, banner
    assert all(method == "GET" for method, _ in out["requests"]), out["requests"]
    assert "/snapshot" in [p for _, p in out["requests"]]


def test_diagnostics_banner_omits_count_when_snapshot_is_absent() -> None:
    out = _render_diag(_diagnostics_api(**{"/snapshot": None}))
    banner = out["banner"] or ""
    assert "0 of 38" not in banner, banner
    assert "of 38" not in banner, banner
    assert "508 readings stored" in banner, banner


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
    assert "508 readings stored" in out["absent"]["detail"], out["absent"]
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


# --------------------------------------------------------------------------- #
# Fix 2 — promotion readiness leads with the active model by plain name
# --------------------------------------------------------------------------- #


def _readiness_sentence(learning: dict[str, Any], options: dict[str, Any] | None = None) -> str | None:
    _require_node()
    program = (
        "import { promotionReadinessSentence } from './view-diagnostics.js';\n"
        f"const learning = {lit(learning)};\n"
        f"const options = {lit(options)};\n"
        "console.log(JSON.stringify({ sentence: promotionReadinessSentence(learning, options) }));\n"
    )
    return run_esm(program, shim=EVENT_DOM_SHIM)["sentence"]


def test_promotion_readiness_leads_with_active_model_and_lists_all_awaiting() -> None:
    out = _render_diag(_diagnostics_api())
    engine = out["engine"] or ""
    assert "No model version yet" not in engine, engine
    assert "1 model active: Basement Theater Pot Lights (v5)." in engine, engine
    assert "4 loads are still learning — each needs 5 confirmed on/off changes (separate from other loads changing at the same time) before it gets a model:" in engine, engine
    for name, score in (
        ("Master Ensuite Bathroom Vanity Lights", "3/5"),
        ("Basement Dock Mop drying", "2/5"),
        ("Master Ensuite Bathroom Strip Lights", "1/5"),
        ("Upper Floor Ventilator Call", "1/5"),
    ):
        assert f"{name} {score}" in engine, (name, engine)
    for raw in (THEATER, VANITY, DOCK, STRIP, VENT):
        assert raw not in engine, (raw, engine)
    # The banner already carries the persisted observation sentence; the
    # card does not repeat it.
    assert out["text"].count("Learning has") == 1, out["text"]


def test_promotion_readiness_without_active_model_keeps_honest_no_model_prefix() -> None:
    learning = _learning()
    learning["active_model_count"] = 0
    for subject in learning["promotion_readiness"]["subjects"]:
        subject["has_active_model"] = False
        if subject["subject_id"] == THEATER:
            subject["reason"] = "insufficient_independent_events:9<5"
    sentence = _readiness_sentence(learning)
    assert sentence is not None
    assert sentence.startswith("No model version yet:"), sentence


def test_models_table_uses_plain_device_name_link_and_hides_raw_id() -> None:
    out = _render_diag(_diagnostics_api())
    links = out["links"]
    assert links, out["models"]
    link = links[0]
    assert link["text"].startswith("Basement Theater Pot Lights"), link
    assert link["href"] == f"#/device/{THEATER}", link
    assert link["title"] == "Basement Theater Pot Lights", link
    assert links[0]["text"] == "Basement Theater Pot Lights", link
    raws = [s for s in out["rawSpans"] if THEATER in s["text"]]
    assert raws, out["rawSpans"]
    assert all(s["hidden"] and s["title"] == "" for s in raws), raws


# --------------------------------------------------------------------------- #
# Fix 3 — shared plain-words rejection helper + Help glossary
# --------------------------------------------------------------------------- #


def test_rejection_reason_mapping_is_plain_and_shared() -> None:
    _require_node()
    program = (
        "import { rejectionReasonLabel, persistedObservationSummary } from './reasons.js';\n"
        "const codes = ['not_independent', 'model_inconsistent', 'no_model', 'insufficient_delta', "
        "'ambiguous', 'provisional', 'duplicate', 'stale', 'some_new_engine_code'];\n"
        "const labels = Object.fromEntries(codes.map((c) => [c, rejectionReasonLabel(c)]));\n"
        "const summary = persistedObservationSummary({ available: true, total: 508, confirmed: 21, "
        "rejected: 487, dominant_rejection_reason: 'model_inconsistent' });\n"
        "console.log(JSON.stringify({ labels, summary }));\n"
    )
    out = run_esm(program, shim=EVENT_DOM_SHIM)
    labels = out["labels"]
    assert labels["not_independent"] == "another load changed at the same time"
    assert labels["model_inconsistent"] == "the change did not match the learned model"
    assert labels["no_model"] == "no learned model yet"
    for code, text in labels.items():
        assert text and "_" not in text, (code, text)
        if "_" in code:
            assert code not in text, (code, text)
    assert "model_inconsistent" not in out["summary"]
    assert "the change did not match the learned model" in out["summary"]


def test_help_glossary_explains_rejection_codes_in_plain_words() -> None:
    _require_node()
    program = (
        "import { renderHelp } from './view-help.js';\n"
        "const root = document.createElement('div');\n"
        "await renderHelp(root, new AbortController().signal);\n"
        "const walk = (n, out = []) => { out.push(n); for (const c of n.children || []) if (c instanceof Node) walk(c, out); return out; };\n"
        "const withoutDetails = (n) => {\n"
        "  if (n.tagName === 'details') return '';\n"
        "  return String(n._text || '') + (n.children || []).filter((c) => c instanceof Node).map(withoutDetails).join(' ');\n"
        "};\n"
        "const details = walk(root).filter((n) => n.tagName === 'details');\n"
        "console.log(JSON.stringify({ text: root.textContent, primary: withoutDetails(root), "
        "detailsOpen: details.filter((d) => d.attrs && d.attrs.open !== undefined).length }));\n"
    )
    out = run_esm(program, shim=EVENT_DOM_SHIM)
    lower = out["primary"].lower()
    assert "another load changed at the same time" in lower, out["primary"]
    assert "did not match the learned model" in lower, out["primary"]
    assert "not_independent" in out["text"] and "model_inconsistent" in out["text"]
    assert "not_independent" not in out["primary"]
    assert "model_inconsistent" not in out["primary"]
    assert out["detailsOpen"] == 0


# --------------------------------------------------------------------------- #
# Fix 4 — Overview first-run notice does not repeat the banner's sentence/count
# --------------------------------------------------------------------------- #


def _overview_api() -> dict[str, Any]:
    health = _health()
    status = _status()
    # A realistic live /devices list with the measured plug only.
    devices = [
        {
            "device_id": "pd_from_ha_2b1a8126a74b6d8e4baab1d4ac93c8bf",
            "name": "Plug",
            "status": "measured",
        }
    ]
    return {
        "/health": health,
        "/status": status,
        "/snapshot": _snapshot(),
        "/devices": devices,
        "/residuals": {"readers": []},
        "/matrix": _matrix(),
        "/endpoints": None,
        "/quality": None,
        "/diagnostics": None,
    }


_OVERVIEW_PROGRAM = r"""
import { renderOverview } from './view-overview.js';
const root = document.createElement('div');
document.body.append(root);
await renderOverview(root, new AbortController().signal);
const walk = (n, out = []) => { out.push(n); for (const c of n.children || []) if (c instanceof Node) walk(c, out); return out; };
const has = (n, cls) => String((n && n.className) || '').split(/\s+/).includes(cls);
const nodes = walk(root);
const banners = nodes.filter((n) => has(n, 'status-banner'));
const notices = nodes.filter((n) => has(n, 'notice'));
console.log(JSON.stringify({
  bannerCount: banners.length,
  banners: banners.map((b) => ({ text: b.textContent, merged: b.dataset ? b.dataset.merged : null })),
  notices: notices.map((n) => n.textContent),
  text: root.textContent,
}));
"""


def test_overview_first_run_does_not_repeat_banner_sentence_or_count() -> None:
    _require_node()
    out = run_esm(
        _FETCH_AND_WALK.replace("API", lit(_overview_api())) + _OVERVIEW_PROGRAM,
        shim=EVENT_DOM_SHIM,
    )
    text = out["text"]
    assert out["bannerCount"] == 1, out["banners"]
    assert out["banners"][0]["merged"] == "true", out["banners"]
    assert text.count("Learning has") == 1, text
    assert text.count("508 readings stored") == 1, text
    assert text.count("devices measured yet") == 0, text
    assert "Accounted for says 0%" in out["banners"][0]["text"], out["banners"][0]
    assert "Snapshot quality 95%" in out["banners"][0]["text"], out["banners"][0]
    assert "Nothing to do" in out["banners"][0]["text"], out["banners"][0]


def test_overview_first_run_state_keeps_only_what_banner_lacks() -> None:
    _require_node()
    program = (
        "import { overviewFirstRunState } from './view-overview.js';\n"
        f"const node = overviewFirstRunState({lit(_health())}, {lit(_status())}, "
        f"{lit(_snapshot()['reconciliation'])}, {lit(_snapshot())});\n"
        "console.log(JSON.stringify({ present: Boolean(node), text: node ? node.textContent : null }));\n"
    )
    out = run_esm(program, shim=EVENT_DOM_SHIM)
    text = out["text"] or ""
    assert out["present"] is True
    assert "Still learning" in text
    assert "Accounted for says 0%" in text
    assert "Snapshot quality 95%" in text
    assert "Nothing to do" in text
    assert "Learning has" not in text, text
    assert "measured yet" not in text, text


def test_overview_first_run_state_still_silent_when_ha_is_down() -> None:
    _require_node()
    health = _health()
    health["ha_connected"] = False
    health["details"]["ha_state"] = "disconnected"
    program = (
        "import { overviewFirstRunState } from './view-overview.js';\n"
        f"const node = overviewFirstRunState({lit(health)}, {lit(_status())}, "
        f"{lit(_snapshot()['reconciliation'])}, {lit(_snapshot())});\n"
        "console.log(JSON.stringify({ present: Boolean(node) }));\n"
    )
    assert run_esm(program, shim=EVENT_DOM_SHIM)["present"] is False


# --------------------------------------------------------------------------- #
# Fix 6 — #/discover redirects to Topology, never Overview heading
# --------------------------------------------------------------------------- #


def test_discover_hash_redirects_to_topology() -> None:
    _require_node()
    program = (
        "document.querySelector = () => null;\n"
        "document.querySelectorAll = () => [];\n"
        "import { parseHash } from './core.js';\n"
        "const out = {};\n"
        "for (const hash of ['#/discover', '#/topology', '#/nope']) {\n"
        "  globalThis.location.hash = hash;\n"
        "  out[hash] = parseHash();\n"
        "}\n"
        "console.log(JSON.stringify(out));\n"
    )
    out = run_esm(program, shim=EVENT_DOM_SHIM)
    assert out["#/discover"] == {"view": "topology", "deviceId": None}, out
    assert out["#/topology"] == {"view": "topology", "deviceId": None}, out
    assert out["#/nope"] == {"view": "overview", "deviceId": None}, out


# --------------------------------------------------------------------------- #
# Fix 5 — Diagnostics readability at 390 px + 44 px tap targets
# --------------------------------------------------------------------------- #


def test_diagnostics_model_link_and_table_css_support_phone_readability() -> None:
    from pathlib import Path

    css = (Path(__file__).resolve().parents[2] / "addon" / "ui" / "app.css").read_text(encoding="utf-8")
    assert "model-device-link" in css
    # The model link is a control, so it must be at least 44 px tall and wide.
    idx = css.index("model-device-link")
    snippet = css[idx - 120 : idx + 400]
    assert "min-height" in snippet or "min-height: 44px" in css, snippet
    assert ".models-table" in css


# --------------------------------------------------------------------------- #
# Fix 5 — browser check at 390: Diagnostics has no page overflow and no tap
# target under 44 px (Learned models plain-name link included)
# --------------------------------------------------------------------------- #


def _pw():
    import shutil
    import subprocess
    from pathlib import Path

    node = shutil.which("node")
    if not node:
        return None
    probe = subprocess.run(
        [node, "-e", "console.log(require.resolve('playwright'))"],
        capture_output=True, text=True,
    )
    if probe.returncode != 0:
        return None
    playwright_dir = str(Path(probe.stdout.strip()).parents[1])
    home = Path.home()
    exe = None
    for pattern in (
        "Library/Caches/ms-playwright/chromium-*/chrome-mac-*/"
        "Google Chrome for Testing.app/Contents/MacOS/Google Chrome for Testing",
        "Library/Caches/ms-playwright/chromium_headless_shell-*/"
        "chrome-headless-shell-*/chrome-headless-shell",
        ".cache/ms-playwright/chromium-*/chrome-linux/chrome",
    ):
        matches = sorted(home.glob(pattern))
        if matches:
            exe = str(matches[-1])
            break
    if not exe:
        # Fall back to a locally installed Chrome/Chromium when Playwright's
        # own browser cache is absent.
        for candidate in (
            "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
            "/Applications/Chromium.app/Contents/MacOS/Chromium",
        ):
            if Path(candidate).is_file():
                exe = candidate
                break
    if not exe:
        return None
    return node, playwright_dir, exe


_PW = _pw()

_DIAG_E2E_SCRIPT = r"""
const { chromium } = require('playwright');
const fs = require('fs');
const [exe, payloadPath, ingress, width, height] = process.argv.slice(1);
const bundle = JSON.parse(fs.readFileSync(payloadPath, 'utf8'));
const { html, api, modules } = bundle;
(async () => {
  const browser = await chromium.launch({ executablePath: exe, headless: true, args: ['--no-sandbox'] });
  const page = await browser.newPage({ viewport: { width: Number(width), height: Number(height) } });
  const pageErrors = [];
  page.on('pageerror', e => pageErrors.push(e.message));
  await page.route('**/api/v1/**', route => {
    const pathname = new URL(route.request().url()).pathname;
    const key = pathname.slice(pathname.lastIndexOf('/api/v1') + '/api/v1'.length);
    if (!(key in api) || api[key] === null) {
      return route.fulfill({ status: 404, contentType: 'application/json',
        body: JSON.stringify({ error: 'not_found', detail: 'Not Found', retryable: false }) });
    }
    return route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(api[key]) });
  });
  for (const [name, source] of Object.entries(modules)) {
    await page.route('http://panel.test' + ingress + 'ui/' + name, route =>
      route.fulfill({ status: 200, contentType: 'text/javascript', body: source }));
  }
  await page.route('http://panel.test' + ingress, route =>
    route.fulfill({ status: 200, contentType: 'text/html', body: html }));
  await page.goto('http://panel.test' + ingress + '#/diagnostics', { waitUntil: 'domcontentloaded' });
  await page.waitForTimeout(900);
  const out = { pageErrors, diagnostics: null, discover: null };
  out.diagnostics = await page.evaluate(() => {
    const isProseInlineLink = (el) => {
      if (el.tagName !== 'A') return false;
      const cls = String(el.className || '');
      if (/\b(btn|status-banner-link|v3-provenance|help-link|model-device-link)\b/.test(cls)) return false;
      const block = el.closest('p, li, dd');
      if (!block) return false;
      const hasAdjacentControl = Boolean(block.querySelector('button, input, select, summary, .btn, [role="button"]'));
      return !hasAdjacentControl;
    };
    const visible = (el) => el.checkVisibility({ visibilityProperty: true })
      && (el.getClientRects().length > 0);
    const inScope = (el) => Boolean(el.closest('.topbar, #banner, #view, .status-banner, .footer, .skip-link'));
    const selector = [
      'a[href]', 'button', 'summary', 'select', 'input:not([type="hidden"])',
      '[role="button"]', 'th[tabindex]',
    ].join(',');
    const offenders = [];
    let measured = 0;
    for (const el of document.querySelectorAll(selector)) {
      if (!inScope(el) || !visible(el)) continue;
      if (isProseInlineLink(el)) continue;
      const r = el.getBoundingClientRect();
      if (r.width === 0 || r.height === 0) continue;
      measured += 1;
      if (r.width < 44 - 0.5 || r.height < 44 - 0.5) {
        offenders.push({
          tag: el.tagName,
          cls: String(el.className || '').slice(0, 48),
          text: (el.textContent || '').trim().replace(/\s+/g, ' ').slice(0, 32),
          w: Math.round(r.width * 10) / 10,
          h: Math.round(r.height * 10) / 10,
        });
      }
    }
    const wrap = document.querySelector('#view .models-table')?.closest('.table-wrap');
    const modelLink = document.querySelector('#view .model-device-link');
    const lr = modelLink ? modelLink.getBoundingClientRect() : null;
    return {
      measured,
      offenders,
      scrollWidth: document.documentElement.scrollWidth,
      innerWidth: window.innerWidth,
      pageHeight: document.documentElement.scrollHeight,
      modelLinkText: modelLink ? modelLink.textContent : null,
      modelLink: lr ? { w: Math.round(lr.width * 10) / 10, h: Math.round(lr.height * 10) / 10 } : null,
      tableWraps: wrap ? { scrollWidth: wrap.scrollWidth, clientWidth: wrap.clientWidth } : null,
      banner: document.querySelector('#view .status-banner')?.textContent || null,
    };
  });
  await page.evaluate(() => { location.hash = '#/discover'; });
  await page.waitForTimeout(700);
  out.discover = await page.evaluate(() => ({
    h1: document.querySelector('#view h1')?.textContent || null,
    text: (document.querySelector('#view')?.textContent || '').slice(0, 160),
  }));
  console.log('__RESULT__' + JSON.stringify(out));
  await browser.close();
})().catch(e => { console.error('SCRIPT_FAIL', e); process.exit(2); });
"""


def test_diagnostics_phone_readability_and_discover_route_in_browser() -> None:
    import json
    import subprocess
    import tempfile
    from pathlib import Path

    if _PW is None:
        import pytest

        pytest.skip("Playwright / Chromium not available; browser e2e is optional")
    node, playwright_dir, exe = _PW
    ui = Path(__file__).resolve().parents[2] / "addon" / "ui"
    index_html = (ui / "index.html").read_text(encoding="utf-8")
    css = (ui / "app.css").read_text(encoding="utf-8")
    matrix_css = (ui / "matrix.css").read_text(encoding="utf-8")
    ingress = "/api/hassio_ingress/fake-token/"
    html = (
        index_html.replace('<link rel="stylesheet" href="ui/app.css">', f"<style>{css}</style>")
        .replace('<link rel="stylesheet" href="ui/matrix.css">', f"<style>{matrix_css}</style>")
        .replace('<script type="module" src="ui/main.js"></script>',
                 f'<script type="module" src="{ingress}ui/main.js"></script>')
    )
    modules = {p.name: p.read_text(encoding="utf-8") for p in ui.glob("*.js")}
    api = _diagnostics_api()
    with tempfile.TemporaryDirectory(prefix="wm-diag-") as tmp:
        payload_path = Path(tmp) / "bundle.json"
        payload_path.write_text(
            json.dumps({"html": html, "api": api, "modules": modules}),
            encoding="utf-8",
        )
        completed = subprocess.run(
            [node, "-e", _DIAG_E2E_SCRIPT, exe, str(payload_path), ingress, "390", "844"],
            capture_output=True, text=True,
            env={"NODE_PATH": playwright_dir, "PATH": "/usr/bin:/bin:/usr/local/bin"},
            timeout=90,
        )
    assert completed.returncode == 0, f"browser script failed: {completed.stderr}"
    out = json.loads(completed.stdout.split("__RESULT__", 1)[1].strip().splitlines()[0])
    assert not out["pageErrors"], out["pageErrors"]
    diag = out["diagnostics"]
    assert diag["measured"] >= 5, diag
    assert not diag["offenders"], diag["offenders"][:12]
    assert diag["scrollWidth"] <= diag["innerWidth"] + 1, diag
    assert diag["modelLinkText"] == "Basement Theater Pot Lights", diag
    assert diag["modelLink"] and diag["modelLink"]["h"] >= 44 - 0.5 and diag["modelLink"]["w"] >= 44 - 0.5, diag
    assert diag["tableWraps"] is not None, diag
    assert "1 of 38 devices estimated so far" in (diag["banner"] or ""), diag["banner"]
    assert "0 of 38" not in (diag["banner"] or ""), diag["banner"]
    assert out["discover"]["h1"] != "Home overview", out["discover"]
