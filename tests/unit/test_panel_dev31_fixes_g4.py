"""dev.31 panel fix G4 — plain words in banner/Diagnostics, Help glossary +
search, Excessive noise remedy, 390 px learned-models table, raw-id titles.

Failing-first tests for specs/iteration-1/fix-panel-dev31-copy.md.  They run
the real shipped ES modules under node through ``panel_harness``.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from tests.unit.panel_harness import EVENT_DOM_SHIM, lit, node_path, run_esm

REPO_ROOT = Path(__file__).resolve().parents[2]
UI_DIR = REPO_ROOT / "addon" / "ui"

THEATER = "dev_auto_media_room_basement_theater_pot_lights"
VANITY = "dev_auto_master_ensuite_bathroom_master_ensuite_bathroom_vanity_lights"
DOCK = "dev_auto_basement_laundry_basement_dock_mop_drying"
STRIP = "dev_auto_master_ensuite_bathroom_master_ensuite_bathroom_strip_lights"
VENT = "dev_auto_upper_floor_ventilator_call"

RAW_ID_PATTERN = r"refoss_|plug_[0-9a-f]|pd_from_ha_|dev_auto_|mdl-|mset-|topo-\d|map-\d|hae-"


def _require_node() -> None:
    if not node_path():
        import pytest

        pytest.skip("node is not installed; the panel does not need it at runtime")


def _persisted(**overrides: Any) -> dict[str, Any]:
    p = {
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
    p.update(overrides)
    return p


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


def _learning(**overrides: Any) -> dict[str, Any]:
    learning = {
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
    learning.update(overrides)
    return learning


def _health(learning: dict[str, Any] | None = None, **overrides: Any) -> dict[str, Any]:
    h = {
        "status": "ok",
        "ha_connected": True,
        "engine_version": "0.3.0-dev.30",
        "contract_version": "4.4.0",
        "uptime_seconds": 3600,
        "inference_last_run_at": "2026-12-27T18:00:00Z",
        "details": {
            "topology": {"configured": True, "devices": 38, "status": "structural", "version": "topo-1322"},
            "learning_status": learning or _learning(),
            "raw_capture": {"days": 0, "enabled": False},
            "samples_ingested": 100,
        },
    }
    h.update(overrides)
    return h


def _status(learning: dict[str, Any] | None = None, **overrides: Any) -> dict[str, Any]:
    s = {
        "status": "ok",
        "ha_connected": True,
        "learning": learning or _learning(),
        "inference": {"backend_status": {"learning_status": learning or _learning()}},
    }
    s.update(overrides)
    return s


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
        ],
    }


def _diagnostics() -> dict[str, Any]:
    return {
        "generated_at": "2026-12-27T18:00:00Z",
        "ok": True,
        "contract_version": "4.4.0",
        "last_successful_processing_at": "2026-12-27T17:59:00Z",
        "engine_health": {"status": "ok", "learning_active": True, "engine_version": "0.3.0-dev.30"},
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
                    "confidence": 0.92,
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


_FETCH = r"""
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

_WALK = r"""
const walk = (n, out = []) => { out.push(n); for (const c of n.children || []) if (c instanceof Node) walk(c, out); return out; };
const has = (n, cls) => String((n && n.className) || '').split(/\s+/).includes(cls);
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


def _render_diag(api: dict[str, Any], *, raw_ids: bool = False) -> dict[str, Any]:
    _require_node()
    program = (
        _FETCH.replace("API", lit(api))
        + "import { renderDiagnostics } from './view-diagnostics.js';\n"
        + "import { state } from './core.js';\n"
        + f"state.matrix.showRawIds = {lit(raw_ids)};\n"
        + "const root = document.createElement('div');\n"
        + "document.body.append(root);\n"
        + "await renderDiagnostics(root, new AbortController().signal);\n"
        + _WALK
        + "const nodes = walk(root);\n"
        + "const cards = nodes.filter((n) => n.tagName === 'section' && has(n, 'card'));\n"
        + "const titleOf = (c) => { const h = walk(c).find((k) => k.tagName === 'h2'); return h ? h.textContent : null; };\n"
        + "const engine = cards.find((c) => titleOf(c) === 'Engine');\n"
        + "const models = cards.find((c) => titleOf(c) === 'Learned models');\n"
        + "const banner = nodes.find((n) => has(n, 'status-banner'));\n"
        + "const titles = nodes.filter((n) => n.tagName !== 'details' && n.tagName !== 'pre').map((n) => ({ tag: n.tagName, cls: String(n.className || ''), title: (n.attrs && n.attrs.title) || '', aria: (n.attrs && n.attrs['aria-label']) || '' }));\n"
        + "const links = models ? walk(models).filter((n) => n.tagName === 'a').map((n) => ({ text: n.textContent, href: n.attrs.href, title: n.attrs.title || '' })) : [];\n"
        + "const rawSpans = models ? walk(models).filter((n) => has(n, 'raw-id')).map((n) => ({ text: n.textContent, hidden: Boolean(n.hidden === true || (n.attrs && n.attrs.hidden !== undefined)), title: n.attrs.title || '' })) : [];\n"
        + "const cells = models ? walk(models).filter((n) => n.tagName === 'td').map((n) => ({ label: (n.attrs && n.attrs['data-label']) || '', text: n.textContent, cls: String(n.className || '') })) : [];\n"
        + "console.log(JSON.stringify({\n"
        + "  banner: banner ? banner.textContent : null,\n"
        + "  engine: engine ? engine.textContent : null,\n"
        + "  models: models ? models.textContent : null,\n"
        + "  text: root.textContent, titles, links, rawSpans, cells,\n"
        + "}));\n"
    )
    return run_esm(program, shim=EVENT_DOM_SHIM)


def _readiness_sentence(learning: dict[str, Any], options: dict[str, Any] | None = None) -> str | None:
    _require_node()
    program = (
        "import { promotionReadinessSentence } from './view-diagnostics.js';\n"
        f"const learning = {lit(learning)};\n"
        f"const options = {lit(options)};\n"
        "console.log(JSON.stringify({ sentence: promotionReadinessSentence(learning, options) }));\n"
    )
    return run_esm(program, shim=EVENT_DOM_SHIM)["sentence"]


# --------------------------------------------------------------------------- #
# 1. Banner plain words
# --------------------------------------------------------------------------- #


def test_banner_says_readings_stored_and_keeps_rejection_reasons_plain() -> None:
    _require_node()
    program = (
        "import { statusBanner, persistedObservationSummary } from './reasons.js';\n"
        f"const health = {lit(_health())};\n"
        f"const status = {lit(_status())};\n"
        f"const snapshot = {lit(_snapshot())};\n"
        "const banner = statusBanner(health, status, snapshot, null, null);\n"
        "const one = persistedObservationSummary({ available: true, total: 1, confirmed: 1, rejected: 0 });\n"
        "const oneRejected = persistedObservationSummary({ available: true, total: 1, confirmed: 0, rejected: 1, dominant_rejection_reason: 'model_inconsistent' });\n"
        "console.log(JSON.stringify({ banner, one, oneRejected }));\n"
    )
    out = run_esm(program, shim=EVENT_DOM_SHIM)
    detail = out["banner"]["detail"]
    assert out["banner"]["headline"] == "Still learning."
    assert "1 of 38 devices estimated so far" in detail, detail
    assert "Learning has 508 readings stored all-time (21 confirmed, 487 rejected, mostly because another load changed at the same time); 0 new this run so far." in detail, detail
    assert "persisted observation" not in detail, detail
    assert "not_independent" not in detail, detail
    assert out["one"] == "Learning has 1 reading stored all-time (1 confirmed).", out["one"]
    assert out["oneRejected"] == (
        "Learning has 1 reading stored all-time (1 rejected, mostly because the change did not match the learned model)."
    ), out["oneRejected"]


def test_banner_unavailable_persisted_copy_is_plain() -> None:
    _require_node()
    unavailable = _persisted(
        available=False, reason="unavailable", total=None, confirmed=None, rejected=None,
        provisional=None, dominant_rejection_reason=None, dominant_rejection_count=None,
    )
    program = (
        "import { statusBanner } from './reasons.js';\n"
        f"const health = {lit(_health(_learning(persisted=unavailable)))};\n"
        f"const status = {lit(_status(_learning(persisted=unavailable)))};\n"
        f"const snapshot = {lit(_snapshot())};\n"
        "console.log(JSON.stringify(statusBanner(health, status, snapshot, null, null)));\n"
    )
    model = run_esm(program, shim=EVENT_DOM_SHIM)
    assert "persisted observation" not in model["detail"], model
    assert "unavailable" in model["detail"].lower(), model
    assert "Stored readings are unavailable" in model["detail"], model


# --------------------------------------------------------------------------- #
# 2. Diagnostics learning card plain words
# --------------------------------------------------------------------------- #


def test_diagnostics_engine_card_uses_loads_and_confirmed_on_off_changes() -> None:
    out = _render_diag(_diagnostics_api())
    engine = out["engine"] or ""
    assert "1 model active: Basement Theater Pot Lights (v5)." in engine, engine
    expected = (
        "4 loads are still learning — each needs 5 confirmed on/off changes "
        "(separate from other loads changing at the same time) before it gets a model:"
    )
    assert expected in engine, engine
    for name, score in (
        ("Master Ensuite Bathroom Vanity Lights", "3/5"),
        ("Basement Dock Mop drying", "2/5"),
        ("Master Ensuite Bathroom Strip Lights", "1/5"),
        ("Upper Floor Ventilator Call", "1/5"),
    ):
        assert f"{name} {score}" in engine, (name, engine)
    for banned in ("subjects", "subject", "promotion gate", "independent confirmed events per subject"):
        assert banned not in engine, (banned, engine)
    for raw in (THEATER, VANITY, DOCK, STRIP, VENT, "dev_auto_"):
        assert raw not in engine, (raw, engine)
    banner = out["banner"] or ""
    assert "508 readings stored" in banner, banner
    assert "persisted observations" not in banner, banner


def test_readiness_sentence_pluralises_one_load_and_handles_zero_and_missing() -> None:
    one = _learning(
        promotion_readiness={
            "available": True, "required_events": 5,
            "subjects": [{
                "subject_kind": "device", "subject_id": VANITY,
                "confirmed_observations": 1, "independent_events": 1,
                "required_events": 5, "remaining_events": 4,
                "ready": False, "has_active_model": False,
                "blocked_by_validation": False, "reason": "insufficient_independent_events:1<5",
            }],
            "awaiting_count": 1, "ready_count": 0, "blocked_count": 0,
        },
        active_model_count=0,
    )
    sentence = _readiness_sentence(one)
    assert sentence is not None
    assert "1 load is still learning — each needs 5 confirmed on/off changes" in sentence, sentence
    assert "subject" not in sentence and "promotion gate" not in sentence, sentence

    zero = _learning(promotion_readiness={
        "available": True, "required_events": 5,
        "subjects": [{
            "subject_kind": "device", "subject_id": THEATER,
            "confirmed_observations": 11, "independent_events": 9,
            "required_events": 5, "remaining_events": 0,
            "ready": False, "has_active_model": True,
            "blocked_by_validation": False, "reason": "active_model",
        }],
        "awaiting_count": 0, "ready_count": 0, "blocked_count": 0,
    })
    models = {"count": 1, "devices": {THEATER: {"version": 5, "status": "active"}}}
    sentence = _readiness_sentence(zero, {"models": models})
    assert sentence == "1 model active: Media Room Basement Theater Pot Lights (v5).", sentence
    assert "still learning" not in sentence, sentence

    missing = _learning(promotion_readiness=None)
    sentence = _readiness_sentence(missing, {"models": models})
    assert sentence == "1 model active: Media Room Basement Theater Pot Lights (v5).", sentence

    unavailable = _learning(promotion_readiness={"available": False, "reason": "unavailable"})
    assert _readiness_sentence(unavailable, {"models": models}) == "1 model active: Media Room Basement Theater Pot Lights (v5)."


def test_blocked_and_ready_loads_use_plain_words() -> None:
    def subject(sid: str, *, blocked: bool = False, ready: bool = False) -> dict[str, Any]:
        return {
            "subject_kind": "device", "subject_id": sid,
            "confirmed_observations": 5, "independent_events": 5,
            "required_events": 5, "remaining_events": 0,
            "ready": ready, "has_active_model": False,
            "blocked_by_validation": blocked,
            "reason": "per_class_criterion_failed:fixed_relative_mae:0.4>0.15" if blocked else ("ready" if ready else "x"),
        }

    blocked = _learning(
        active_model_count=0,
        promotion_readiness={
            "available": True, "required_events": 5,
            "subjects": [subject(DOCK, blocked=True)],
            "awaiting_count": 0, "ready_count": 0, "blocked_count": 1,
        },
    )
    sentence = _readiness_sentence(blocked)
    assert sentence is not None
    assert "1 load reached 5 confirmed on/off changes but failed validation" in sentence, sentence
    assert "subject" not in sentence and "independent confirmed events" not in sentence, sentence

    ready = _learning(
        active_model_count=0,
        promotion_readiness={
            "available": True, "required_events": 5,
            "subjects": [subject(STRIP, ready=True)],
            "awaiting_count": 0, "ready_count": 1, "blocked_count": 0,
        },
    )
    sentence = _readiness_sentence(ready)
    assert sentence is not None
    assert "1 load reached 5 confirmed on/off changes and is waiting to be promoted" in sentence, sentence
    assert "subject" not in sentence and "independent confirmed events" not in sentence, sentence


# --------------------------------------------------------------------------- #
# 3. Diagnostics learning table: data labels + 390 CSS + 5 samples
# --------------------------------------------------------------------------- #


def test_models_table_has_data_labels_and_readable_samples() -> None:
    out = _render_diag(_diagnostics_api())
    cells = out["cells"]
    labels = [c["label"] for c in cells]
    assert labels == ["Device", "Type", "Version", "Status", "Samples", "Confidence"], labels
    samples = next(c for c in cells if c["label"] == "Samples")
    assert samples["text"] == "5 samples", samples
    confidence = next(c for c in cells if c["label"] == "Confidence")
    assert "92%" in confidence["text"], confidence
    status = next(c for c in cells if c["label"] == "Status")
    assert "Active" in status["text"], status


def test_dev31_g4_css_stacks_models_table_on_a_phone_and_keeps_44px_link() -> None:
    css = (UI_DIR / "app.css").read_text(encoding="utf-8")
    assert "dev31-g4" in css, "missing the marked dev31-g4 CSS block"
    block = css[css.index("dev31-g4"):]
    assert "@media (max-width: 480px)" in block, block[:400]
    assert ".models-table" in block
    assert "display: block" in block or "display:block" in block
    assert "attr(data-label)" in block
    assert "min-width: 0" in block or "min-width:0" in block, "the 560px table min-width must be overridden"
    assert "min-height: 44px" in block or "min-height:44px" in block
    assert ".help-search" in block and "min-height: 44px" in block
    # Desktop keeps the normal table layout: the stacking rules live only in
    # the max-width: 480px media query.
    media = block[block.index("@media (max-width: 480px)"):]
    before_media = block[:block.index("@media (max-width: 480px)")]
    assert ".models-table" not in before_media, before_media
    assert "display: block" in media


# --------------------------------------------------------------------------- #
# 4. Raw engine ids never appear in Diagnostics title / aria-label when off
# --------------------------------------------------------------------------- #


def test_diagnostics_titles_hide_raw_ids_until_raw_ids_switch_is_on() -> None:
    off = _render_diag(_diagnostics_api(), raw_ids=False)
    pattern = re.compile(RAW_ID_PATTERN)
    bad = [t for t in off["titles"] if pattern.search(t["title"]) or pattern.search(t["aria"])]
    assert bad == [], bad
    link = off["links"][0]
    assert link["text"] == "Basement Theater Pot Lights", link
    assert link["title"] == "Basement Theater Pot Lights", link
    assert all(s["hidden"] for s in off["rawSpans"]), off["rawSpans"]
    assert all(s["title"] == "" for s in off["rawSpans"]), off["rawSpans"]

    on = _render_diag(_diagnostics_api(), raw_ids=True)
    link_on = on["links"][0]
    assert link_on["title"] == THEATER, link_on
    spans_on = [s for s in on["rawSpans"] if THEATER in s["text"]]
    assert spans_on and all(not s["hidden"] for s in spans_on), spans_on
    assert all(s["title"] == THEATER for s in spans_on), spans_on


# --------------------------------------------------------------------------- #
# 5. Help glossary + search + Estimate rename + raw tokens behind details
# --------------------------------------------------------------------------- #


def _render_help() -> dict[str, Any]:
    _require_node()
    program = (
        "import { renderHelp } from './view-help.js';\n"
        "const root = document.createElement('div');\n"
        "document.body.append(root);\n"
        "await renderHelp(root, new AbortController().signal);\n"
        + _WALK
        + "const withoutDetails = (n) => {\n"
        + "  if (n.tagName === 'details') return '';\n"
        + "  return String(n._text || '') + (n.children || []).filter((c) => c instanceof Node).map(withoutDetails).join(' ');\n"
        + "};\n"
        + "const terms = walk(root).filter((n) => n.tagName === 'dt').map((n) => n.textContent);\n"
        + "const primary = withoutDetails(root);\n"
        + "const titles = walk(root).map((n) => ({ title: (n.attrs && n.attrs.title) || '', aria: (n.attrs && n.attrs['aria-label']) || '' }));\n"
        + "const input = walk(root).find((n) => n.tagName === 'input');\n"
        + "const search = (q) => {\n"
        + "  input.value = q;\n"
        + "  input.fire('input', { target: input });\n"
        + "  return {\n"
        + "    terms: walk(root).filter((n) => n.tagName === 'dt').map((n) => n.textContent),\n"
        + "    empty: walk(root).some((n) => has(n, 'help-search-empty')),\n"
        + "  };\n"
        + "};\n"
        + "const results = input ? { noise: search('noise'), promotion: search('promotion'), same: search('Same wire'), estimate: search('estimate'), none: search('zzzz-no-match') } : null;\n"
        + "console.log(JSON.stringify({ text: root.textContent, primary, terms, titles, results, hasInput: Boolean(input), placeholder: input ? (input.attrs.placeholder || '') : '' }));\n"
    )
    return run_esm(program, shim=EVENT_DOM_SHIM)


def test_help_has_one_plain_entry_for_every_term_the_panel_points_to() -> None:
    out = _render_help()
    lower_terms = [t.lower() for t in out["terms"]]
    assert len(lower_terms) == len(set(lower_terms)), f"duplicate Help entries: {out['terms']}"
    for term in (
        "estimate",
        "excessive noise",
        "same wire",
        "feeds",
        "paired leg",
        "shared reading",
        "nested reader",
        "active model",
        "still learning",
        "confirmed reading",
        "unknown residual",
        "rejected: another load changed at the same time",
        "rejected: did not match the learned model",
    ):
        if term == "unknown residual":
            assert any("unknown residual" in t for t in lower_terms), (term, out["terms"])
        else:
            assert term in lower_terms, (term, out["terms"])
    assert "estimate (v3)" not in lower_terms, out["terms"]
    primary = out["primary"]
    assert (
        "The engine’s latest published power estimate for a load: status, bounds, identifiability and confidence. "
        "Older technical notes call this the v3 estimate format."
    ) in primary, primary
    # Unknown residual now says Measured residual and explains unknown_w honestly.
    assert "Measured residual" in primary and "not yet attributed to any device" in primary, primary
    assert "not split into unknown loads" not in primary, primary
    assert "publishes unknown_w when its unknown-load scopes are constrained" in primary, primary
    # New plain entries.
    assert "loose CT clamp" in primary and "electrical noise" in primary, primary
    assert "same wire" in primary.lower() and "same conductor" in primary.lower(), primary
    assert "parent circuit that supplies a child circuit" in primary.lower(), primary
    assert "split-phase" in primary.lower(), primary
    assert "more than one load on one reader" in primary.lower(), primary
    assert "sub-panel feed meter" in primary.lower() and "root meter" in primary.lower(), primary
    assert "confirmed on/off changes" in primary.lower(), primary
    # No engine detail is open by default; raw tokens only inside closed details.
    assert "topo-N" not in primary, primary
    pattern = re.compile(RAW_ID_PATTERN)
    assert [t for t in out["titles"] if pattern.search(t["title"]) or pattern.search(t["aria"])] == []


def test_help_search_filters_entries_and_handles_no_match() -> None:
    out = _render_help()
    assert out["hasInput"] is True
    assert "search" in out["placeholder"].lower(), out["placeholder"]
    results = out["results"]
    assert results is not None, "Help view has no search input"
    assert "Excessive noise" in results["noise"]["terms"], results["noise"]
    assert all("noise" in t.lower() for t in results["noise"]["terms"]), results["noise"]
    assert "Still learning" in results["promotion"]["terms"], results["promotion"]
    assert "Same wire" in results["same"]["terms"], results["same"]
    assert "Estimate" in results["estimate"]["terms"], results["estimate"]
    assert results["none"]["terms"] == [] and results["none"]["empty"] is True, results["none"]


# --------------------------------------------------------------------------- #
# 6. Quality: Excessive noise remedy + honest generic fallback
# --------------------------------------------------------------------------- #


_QUALITY = {
    "timestamp": "2026-12-27T18:00:00Z",
    "overall_score": 0.9645,
    "channels": {
        "refoss_main_panel_l2": {
            "status": "degraded", "value_w": 502.8, "score": 0.83, "noise_mad_w": 112.06,
            "issues": [
                "refoss_main_panel_l2: excessive_noise (noise=112.06W threshold=100.56W)",
                "refoss_main_panel_l2: phase_unknown (topology phase unconfirmed)",
            ],
        },
        "refoss_sub_panel_l1": {
            "status": "degraded", "value_w": 316.65, "score": 0.83, "noise_mad_w": 103.53,
            "issues": ["refoss_sub_panel_l1: excessive_noise (noise=103.53W threshold=63.33W)"],
        },
        "refoss_sub_panel_main_floor_plug": {
            "status": "degraded", "value_w": 183.5, "score": 0.83, "noise_mad_w": 93.94,
            "issues": ["refoss_sub_panel_main_floor_plug: excessive_noise (noise=93.94W threshold=36.70W)"],
        },
    },
    "issues": [
        "refoss_main_panel_l2: excessive_noise (noise=112.06W threshold=100.56W)",
        "refoss_main_panel_l2: phase_unknown (topology phase unconfirmed)",
        "refoss_sub_panel_l1: excessive_noise (noise=103.53W threshold=63.33W)",
        "refoss_sub_panel_main_floor_plug: excessive_noise (noise=93.94W threshold=36.70W)",
    ],
}


def test_quality_excessive_noise_has_plain_label_concrete_remedy_and_links() -> None:
    _require_node()
    program = (
        _WALK
        + "import { qualityIssuesCard, humaniseIssue } from './view-quality.js';\n"
        + f"const report = {lit(_QUALITY)};\n"
        + "const card = qualityIssuesCard(report.issues, false);\n"
        + "const rows = walk(card).filter((n) => has(n, 'issue'));\n"
        + "const noise = rows.find((r) => r.textContent.includes('Excessive noise'));\n"
        + "console.log(JSON.stringify({\n"
        + "  label: humaniseIssue(report.issues[0]),\n"
        + "  text: noise ? noise.textContent : null,\n"
        + "  links: noise ? walk(noise).filter((n) => n.tagName === 'a').map((a) => ({ href: a.attrs.href, text: a.textContent })) : [],\n"
        + "  allText: card.textContent,\n"
        + "}));\n"
    )
    out = run_esm(program, shim=EVENT_DOM_SHIM)
    assert out["label"] == "Excessive noise", out["label"]
    text = out["text"] or ""
    assert "Excessive noise · 3 channels" in text, text
    lower = text.lower()
    assert "jump around" in lower, text
    assert "loose ct clamp" in lower and "electrical noise" in lower, text
    assert "still reads its power" in lower and "confidence is lower" in lower, text
    assert "plain-language guide" not in lower, text
    hrefs = [link["href"] for link in out["links"]]
    assert "#/topology" in hrefs, out["links"]
    # dev.32 H1: the excessive-noise Help link targets its glossary entry.
    assert "#/help?topic=excessive_noise" in hrefs, out["links"]
    assert "excessive_noise" not in out["allText"], out["allText"]


def test_quality_generic_fallback_never_points_at_a_missing_help_entry() -> None:
    _require_node()
    program = (
        _WALK
        + "import { qualityIssuesCard } from './view-quality.js';\n"
        + "const card = qualityIssuesCard(['plug_z: some_new_code (detail)'], false);\n"
        + "const row = walk(card).find((n) => has(n, 'issue'));\n"
        + "console.log(JSON.stringify({\n"
        + "  row: row ? row.textContent : null,\n"
        + "  links: row ? walk(row).filter((n) => n.tagName === 'a').map((a) => a.attrs.href) : [],\n"
        + "}));\n"
    )
    out = run_esm(program, shim=EVENT_DOM_SHIM)
    row = out["row"] or ""
    lower = row.lower()
    assert "some_new_code" not in row, row
    assert "no automatic fix" in lower, row
    assert "note this channel when reading confidence" in lower, row
    assert "#/help" not in out["links"], out["links"]
    assert "plain-language guide" not in lower, row


# --------------------------------------------------------------------------- #
# 7. HA-down regression guard: no view claims learning is progressing
# --------------------------------------------------------------------------- #


def test_ha_down_diagnostics_quality_and_help_do_not_claim_learning_progresses() -> None:
    _require_node()
    health = _health(ha_connected=False, status="degraded")
    health["details"]["ha_state"] = "disconnected"
    # /status may be stale and still say ha_connected: true (live dev.15/App).
    api = _diagnostics_api(**{"/health": health})
    diag = _render_diag(api)
    engine = diag["engine"] or ""
    assert "Paused" in engine, engine
    assert "Active" not in engine, engine
    assert "model active" not in engine.lower(), engine
    assert "still learning" not in engine.lower(), engine
    banner = diag["banner"] or ""
    assert "Home Assistant is not connected." in banner, banner
    assert "persisted observations" not in banner, banner

    program = (
        _FETCH.replace("API", lit({
            "/quality": _QUALITY,
            "/matrix": _matrix(),
            "/endpoints": {},
            "/health": health,
            "/snapshot": _snapshot(),
        }))
        + "import { renderQuality } from './view-quality.js';\n"
        + "const root = document.createElement('div');\n"
        + "document.body.append(root);\n"
        + "await renderQuality(root, new AbortController().signal);\n"
        + "console.log(JSON.stringify({ text: root.textContent }));\n"
    )
    quality = run_esm(program, shim=EVENT_DOM_SHIM)["text"]
    assert "Home Assistant is not connected." in quality, quality
    assert "based on the last reading before Home Assistant disconnected" in quality, quality
    assert "Learning is running" not in quality, quality

    help_out = _render_help()
    assert "Learning is running" not in help_out["text"], help_out["text"]
    assert "learning is progressing" not in help_out["text"].lower()
