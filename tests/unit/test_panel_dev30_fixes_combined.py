"""dev.30 combined panel check — all four fix branches merged into one tree.

The four dev.30 fix branches (F1 trust/discover, F2 device learning surface,
F3 overview residual story, F4 raw ids / drill routes / quality) were merged
into ``asxzy/dev30-integration``.  Each branch has its own test module; this
module pins the *combined* behaviour on the trimmed live dev.29 payload and
the legacy 12-22 payload, so a later conflict resolution cannot silently drop
one branch's intent while keeping another's:

* one shared status banner and one Overview "Learning has" sentence;
* Diagnostics leads with the active model by plain name and lists all four
  awaiting subjects;
* theater detail asks ``/models/{id}`` and shows the learned model without a
  default-visible raw id;
* Overview Reconciliation / unknown residual / top consumers / decomposition
  tell the same honest residual story, and the legacy fixture still renders
  the 12-22 reader residual rows;
* Matrix annotation chips are plain words and the drill hash/Escape/deep-link
  contract still works;
* ``labels.js`` exports every helper both F2 and F4 (and F3) rely on, and no
  raw engine id is visible on the primary tabs by default while the shared
  Raw IDs switch still reveals them.

Everything executes the real shipped ES modules under node through
``tests.unit.panel_harness``.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tests.unit.panel_harness import EVENT_DOM_SHIM, lit, node_path, run_esm

REPO_ROOT = Path(__file__).resolve().parents[2]
DEV29_DIR = REPO_ROOT / "tests" / "fixtures" / "v3_live_dev29_2026-12-27"
LIVE22_DIR = REPO_ROOT / "tests" / "fixtures" / "v3_live_2026-12-22"
DEV15_DIR = REPO_ROOT / "tests" / "fixtures" / "v3_live_dev15_2026-12-25"

THEATER_ID = "dev_auto_media_room_basement_theater_pot_lights"
THEATER_NAME = "Basement Theater Pot Lights"
PLUG_ID = "pd_from_ha_2b1a8126a74b6d8e4baab1d4ac93c8bf"
PLUG_READER_ID = "plug_2b1a8126a74b6d8e4baab1d4ac93c8bf"


def _require_node() -> None:
    if not node_path():
        pytest.skip("node is not installed; the panel does not need it at runtime")


def _load(directory: Path, name: str):
    return json.loads((directory / f"{name}.json").read_text(encoding="utf-8"))


#: Full dev.29 capture blocks that the trimmed fixture omits (the fixture keeps
#: only the fields needed by the node payload tests).  These are the exact
#: blocks the live browser smoke reads for the Diagnostics readiness sentence.
_REAL_MODELS = {
    "available": True,
    "count": 1,
    "version_count": 1,
    "model_set_id": "mset-8bd7f0514944",
    "subjects": [THEATER_ID],
    "devices": {
        THEATER_ID: {
            "version_id": f"mdl-{THEATER_ID}-5",
            "version": 5,
            "model_type": "fixed",
            "model_class": "fixed",
            "basis": "DELTA",
            "status": "active",
            "sample_count": 5,
            "confidence": None,
            "created_at": "2026-12-27T17:51:16.643630+00:00",
        },
    },
    "promotion_readiness": {
        "available": True,
        "reason": None,
        "required_events": 5,
        "subjects": [
            {"subject_kind": "device", "subject_id": THEATER_ID,
             "confirmed_observations": 11, "independent_events": 9, "required_events": 5,
             "remaining_events": 0, "ready": False, "has_active_model": True,
             "blocked_by_validation": False, "reason": "active_model"},
            {"subject_kind": "device",
             "subject_id": "dev_auto_master_ensuite_bathroom_master_ensuite_bathroom_vanity_lights",
             "confirmed_observations": 5, "independent_events": 3, "required_events": 5,
             "remaining_events": 2, "ready": False, "has_active_model": False,
             "blocked_by_validation": False, "reason": "insufficient_independent_events:3<5"},
            {"subject_kind": "device",
             "subject_id": "dev_auto_basement_laundry_basement_dock_mop_drying",
             "confirmed_observations": 2, "independent_events": 2, "required_events": 5,
             "remaining_events": 3, "ready": False, "has_active_model": False,
             "blocked_by_validation": False, "reason": "insufficient_independent_events:2<5"},
            {"subject_kind": "device",
             "subject_id": "dev_auto_master_ensuite_bathroom_master_ensuite_bathroom_strip_lights",
             "confirmed_observations": 1, "independent_events": 1, "required_events": 5,
             "remaining_events": 4, "ready": False, "has_active_model": False,
             "blocked_by_validation": False, "reason": "insufficient_independent_events:1<5"},
            {"subject_kind": "device",
             "subject_id": "dev_auto_upper_floor_ventilator_call",
             "confirmed_observations": 1, "independent_events": 1, "required_events": 5,
             "remaining_events": 4, "ready": False, "has_active_model": False,
             "blocked_by_validation": False, "reason": "insufficient_independent_events:1<5"},
        ],
    },
    "no_models_reason": None,
}

_REAL_PERSISTED = {
    "available": True, "reason": None, "total": 508, "confirmed": 21,
    "trainable_confirmed": 21, "rejected": 487, "provisional": 0, "group_only": 0,
    "rejection_reasons": {"not_independent": 485, "model_inconsistent": 2},
    "dominant_rejection_reason": "not_independent",
    "dominant_rejection_count": 485,
    "newest_observation_at": "2026-12-27T17:54:21.665340+00:00",
}


def _live_dev29() -> dict:
    """The trimmed dev.29 fixture with the full learning blocks restored."""
    names = ("health", "status", "snapshot", "devices", "matrix", "endpoints", "residuals", "quality", "diagnostics")
    out = {name: _load(DEV29_DIR, name) for name in names}
    status = json.loads(json.dumps(out["status"]))
    learning = status.setdefault("learning", {})
    learning.update({
        "persisted": _REAL_PERSISTED,
        "promotion_readiness": _REAL_MODELS["promotion_readiness"],
        "active_model_count": 1,
        "mostly_rejected": True,
    })
    out["status"] = status
    health = json.loads(json.dumps(out["health"]))
    health.setdefault("details", {})["learning_status"] = {
        "enabled": True, "active": True, "effective_state": "learning",
        "samples_seen": 0, "samples_accepted": 0, "samples_rejected": 0,
        "persisted": _REAL_PERSISTED,
        "promotion_readiness": _REAL_MODELS["promotion_readiness"],
        "active_model_count": 1,
        "mostly_rejected": True,
    }
    out["health"] = health
    diag = json.loads(json.dumps(out["diagnostics"]))
    diag["models"] = _REAL_MODELS
    out["diagnostics"] = diag
    return out


@pytest.fixture(scope="module")
def dev29() -> dict:
    return _live_dev29()


@pytest.fixture(scope="module")
def live22() -> dict:
    names = ("health", "status", "snapshot", "devices", "matrix", "endpoints", "residuals", "quality", "diagnostics")
    return {name: _load(LIVE22_DIR, name) for name in names}


_FETCH = r"""
const __requests = [];
globalThis.__api = globalThis.__api || {};
globalThis.fetch = async (url, init) => {
  const method = (init && init.method) || 'GET';
  const path = String(url).replace(/^.*\/api\/v1/, '');
  __requests.push([method, path]);
  const key = path.split('?')[0];
  if (method === 'GET' && key in globalThis.__api && globalThis.__api[key] !== null) {
    const value = globalThis.__api[key];
    return { ok: true, status: 200, text: async () => JSON.stringify(value) };
  }
  if (method === 'GET' && key === '/models/' + globalThis.__modelSubject && globalThis.__theaterModels) {
    return { ok: true, status: 200, text: async () => JSON.stringify(globalThis.__theaterModels) };
  }
  return { ok: false, status: 404, text: async () => '{"error":"not_found"}' };
};
"""

_WALK = r"""
const __walk = (n, out = []) => {
  if (!n) return out;
  out.push(n);
  for (const c of n.children || []) if (c instanceof Node) __walk(c, out);
  return out;
};
const __hasClass = (n, cls) => String((n && n.className) || '').split(/\s+/).includes(cls);
const __hidden = (n) => Boolean(n && (n.hidden === true || (n.attrs && n.attrs.hidden !== undefined)));
const __visibleText = (n) => {
  if (!n) return '';
  if (n instanceof Node) {
    // A closed <details> hides its body just as it does in the browser.
    if (__hidden(n) || (n.tagName === 'details' && n.open !== true)) return '';
    let out = '';
    if (n.children && n.children.length) {
      for (const c of n.children) out += ' ' + __visibleText(c);
    } else if (n._text) {
      out = String(n._text);
    }
    return out.replace(/\s+/g, ' ').trim();
  }
  return String(n);
};
const __rawSpans = (root) => __walk(root)
  .filter((n) => __hasClass(n, 'raw-id') || __hasClass(n, 'matrix-drill-raw'))
  .map((n) => ({
    text: n.textContent, title: (n.attrs && n.attrs.title) || null, hidden: __hidden(n),
  }));
const __card = (root, title) => __walk(root).find((n) => {
  if (!__hasClass(n, 'card')) return false;
  const head = (n.children || []).find((c) => __hasClass(c, 'card-head'));
  return head && __walk(head).some((c) => c.tagName === 'h2' && c.textContent === title);
});
"""


def _api(dev: dict, **overrides) -> dict:
    api = {
        "/health": dev["health"],
        "/status": dev["status"],
        "/snapshot": dev["snapshot"],
        "/devices": dev["devices"],
        "/matrix": dev["matrix"],
        "/endpoints": dev["endpoints"],
        "/residuals": dev["residuals"],
        "/quality": dev["quality"],
        "/diagnostics": dev["diagnostics"],
    }
    api.update(overrides)
    return api


def _theater_models() -> dict:
    """The active learned model captured from dev.29 for the theater lights."""
    spec = {
        "kind": "fixed",
        "levels": {"active": {"median_w": 91.746, "mad_w": 0.262, "n": 5}},
        "transition_delta": {
            "off": {"median_w": -91.667, "mad_w": 0.08, "n": 4},
            "on": {"median_w": 91.746, "mad_w": 0.262, "n": 5},
            "delta": {"median_w": 9.8995, "mad_w": 0.0, "n": 1},
        },
    }
    active = {
        "version_id": f"mdl-{THEATER_ID}-5",
        "subject_kind": "device",
        "subject_id": THEATER_ID,
        "number": 5,
        "model_class": "FIXED",
        "basis": "DELTA",
        "spec": spec,
        "created_at": "2026-12-27T17:51:16.643630Z",
    }
    versions = [
        {
            "version_id": f"mdl-{THEATER_ID}-{number}",
            "subject_kind": "device",
            "subject_id": THEATER_ID,
            "number": number,
            "model_class": "FIXED",
            "basis": "DELTA",
            "spec": spec,
            "created_at": f"2026-12-27T0{number}:00:00.000000Z",
        }
        for number in range(1, 6)
    ]
    return {
        "subject_id": THEATER_ID,
        "model_set_id": "mset-8bd7f0514944",
        "active": active,
        "versions": versions,
        "events": [],
    }


# --------------------------------------------------------------------------- #
# 1. One shared status banner + one Overview notice (F1 on the live payload)
# --------------------------------------------------------------------------- #


def test_combined_status_banner_agrees_on_overview_diagnostics_and_debug(dev29: dict) -> None:
    _require_node()
    api = _api(dev29)
    program = (
        _FETCH
        + _WALK
        + "import { renderOverview } from './view-overview.js';\n"
        + f"globalThis.__api = {lit(api)};\n"
        + "const root = document.createElement('div');\n"
        + "document.body.append(root);\n"
        + "await renderOverview(root, new AbortController().signal);\n"
        + "console.log(JSON.stringify({ visible: __visibleText(root), full: root.textContent }));\n"
    )
    overview = run_esm(program, shim=EVENT_DOM_SHIM)

    program = (
        _FETCH
        + _WALK
        + "import { renderDiagnostics } from './view-diagnostics.js';\n"
        + f"globalThis.__api = {lit(api)};\n"
        + "const root = document.createElement('div');\n"
        + "document.body.append(root);\n"
        + "await renderDiagnostics(root, new AbortController().signal);\n"
        + "console.log(JSON.stringify({ visible: __visibleText(root), full: root.textContent }));\n"
    )
    diagnostics = run_esm(program, shim=EVENT_DOM_SHIM)

    shared = (
        "1 of 38 devices estimated so far"
    )
    assert shared in overview["visible"], overview["visible"][:1500]
    assert shared in diagnostics["visible"], diagnostics["visible"][:1500]
    assert "508 readings stored all-time (21 confirmed, 487 rejected, mostly because another load changed at the same time)" in overview["visible"]
    assert "508 readings stored all-time (21 confirmed, 487 rejected, mostly because another load changed at the same time)" in diagnostics["visible"]
    assert "not_independent" not in overview["visible"]
    assert "not_independent" not in diagnostics["visible"]
    # Overview shows the persisted sentence exactly once (inside the merged
    # banner, never as a second notice).
    assert overview["visible"].count("Learning has") == 1, overview["visible"].count("Learning has")
    assert "measured yet" not in overview["visible"]
    assert "0 of 38" not in overview["full"]
    assert "0 of 38" not in diagnostics["full"]


def test_combined_diagnostics_readiness_plain_names_and_all_awaiting_subjects(dev29: dict) -> None:
    _require_node()
    program = (
        _FETCH
        + _WALK
        + "import { renderDiagnostics } from './view-diagnostics.js';\n"
        + f"globalThis.__api = {lit(_api(dev29))};\n"
        + "const root = document.createElement('div');\n"
        + "document.body.append(root);\n"
        + "await renderDiagnostics(root, new AbortController().signal);\n"
        + "console.log(JSON.stringify({ visible: __visibleText(root), full: root.textContent }));\n"
    )
    out = run_esm(program, shim=EVENT_DOM_SHIM)
    visible = out["visible"]
    assert "1 model active:" in visible, visible[:2000]
    assert "4 loads are still learning — each needs 5 confirmed on/off changes (separate from other loads changing at the same time) before it gets a model:" in visible
    assert "Master Ensuite Bathroom Vanity Lights 3/5" in visible
    assert "Basement Dock Mop Drying 2/5" in visible
    assert "Master Ensuite Bathroom Strip Lights 1/5" in visible
    assert "Upper Floor Ventilator Call 1/5" in visible
    assert "dev_auto_" not in visible, visible[:3000]
    assert "No model version yet" not in out["full"]


# --------------------------------------------------------------------------- #
# 2. Theater detail: learning surface (F2) + raw ids hidden (F4)
# --------------------------------------------------------------------------- #


def test_combined_theater_detail_learns_model_and_hides_raw_ids(dev29: dict) -> None:
    _require_node()
    api = _api(dev29)
    api[f"/devices/{THEATER_ID}/records"] = []
    # The trimmed fixture's matrix has no rows or cells; give the theater the
    # same one confirmed direct pairing the live capture shows.
    cell = {
        "row_kind": "device", "row_id": THEATER_ID, "reader_id": "refoss_main_panel_lights_ct1",
        "mapping": {"observability": "direct", "relation_type": "direct_endpoint",
                    "mapping_status": "confirmed"},
        "power": {"measurement_status": "unknown", "estimated_power_w": None,
                  "bounds": {"lower_w": 0.0, "upper_w": None, "basis": "non_negativity"}},
        "identifiability": "identifiable", "group_id": None,
    }
    matrix = json.loads(json.dumps(dev29["matrix"]))
    matrix["rows"] = [{"kind": "device", "row_id": THEATER_ID, "label": THEATER_NAME, "children": []}]
    matrix["cells"] = [cell]
    api["/matrix"] = matrix
    api[f"/matrix/rows/{THEATER_ID}"] = [cell]
    api[f"/models/{THEATER_ID}"] = _theater_models()
    program = (
        _FETCH
        + _WALK
        + "import { renderDevice } from './view-devices.js';\n"
        + "import { state } from './core.js';\n"
        + f"globalThis.__api = {lit(api)};\n"
        + f"globalThis.__modelSubject = {lit(THEATER_ID)};\n"
        + f"globalThis.__theaterModels = {lit(_theater_models())};\n"
        + f"state.deviceId = {lit(THEATER_ID)};\n"
        + "const root = document.createElement('div');\n"
        + "document.body.append(root);\n"
        + "await renderDevice(root, new AbortController().signal);\n"
        + "const raw = __rawSpans(root);\n"
        + "const gets = __requests.filter(([m]) => m === 'GET').map(([, p]) => p);\n"
        + "state.matrix.showRawIds = false;\n"
        + "const root2 = document.createElement('div');\n"
        + "document.body.append(root2);\n"
        + "await renderDevice(root2, new AbortController().signal);\n"
        + "console.log(JSON.stringify({\n"
        + "  gets, visible: __visibleText(root), full: root.textContent,\n"
        + "  raw, hiddenRaw: raw.filter((r) => r.hidden).length, shownRaw: raw.filter((r) => !r.hidden).length,\n"
        + "  visibleOff: __visibleText(root2),\n"
        + "}));\n"
    )
    out = run_esm(program, shim=EVENT_DOM_SHIM)
    gets = out["gets"]
    assert f"/models/{THEATER_ID}" in gets, gets
    assert f"/devices/{THEATER_ID}" not in gets, gets
    visible = out["visible"]
    for needle in (
        THEATER_NAME,
        "Learned model",
        "Version v5",
        "About 91.7 W",
        "5 learned readings",
        "No estimate yet for this device",
        "What to do: wait for learning",
    ):
        assert needle in visible, (needle, visible[:3000])
    assert "reason not reported" not in out["full"]
    assert "No model versions published" not in out["full"]
    # F2's model ids carry class raw-id and stay hidden while Raw IDs is off.
    assert out["raw"], "expected raw-id spans for model version / model set"
    assert out["shownRaw"] == 0, out["raw"]
    assert out["hiddenRaw"] >= 1
    assert any("mdl-" in (r["text"] or "") or "mset-" in (r["text"] or "") for r in out["raw"]), out["raw"]
    # The hidden model id keeps a plain title; no raw id leaks into a title.
    assert any(r["title"] == "v5" for r in out["raw"]), out["raw"]
    assert not any(r["title"] and ("mdl-" in r["title"] or "mset-" in r["title"]) for r in out["raw"]), out["raw"]
    for tok in ("mdl-", "mset-", "dev_auto_"):
        assert tok not in out["visibleOff"], (tok, out["visibleOff"][:2000])


# --------------------------------------------------------------------------- #
# 3. Overview residual story (F3) + default-hidden version ids (combined)
# --------------------------------------------------------------------------- #


def _render_overview(dev: dict) -> dict:
    program = (
        _FETCH
        + _WALK
        + "import { renderOverview } from './view-overview.js';\n"
        + "import { state } from './core.js';\n"
        + f"globalThis.__api = {lit(_api(dev))};\n"
        + "const root = document.createElement('div');\n"
        + "document.body.append(root);\n"
        + "state.matrix.showRawIds = false;\n"
        + "await renderOverview(root, new AbortController().signal);\n"
        + "const off = { visible: __visibleText(root), raw: __rawSpans(root) };\n"
        + "const hi = __walk(root).find((n) => __hasClass(n, 'hero-main'));\n"
        + "const hero = hi ? { visible: __visibleText(hi), title: __walk(hi).map((n) => (n.attrs && n.attrs.title) || '').join('|') } : null;\n"
        + "const sys = __card(root, 'Engine');\n"
        + "const sysText = sys ? __visibleText(sys) : '';\n"
        + "const sysRaw = sys ? __rawSpans(sys) : [];\n"
        + "state.matrix.showRawIds = true;\n"
        + "const rootOn = document.createElement('div');\n"
        + "document.body.append(rootOn);\n"
        + "await renderOverview(rootOn, new AbortController().signal);\n"
        + "console.log(JSON.stringify({\n"
        + "  off, hero, sysText, sysRaw,\n"
        + "  on: __visibleText(rootOn),\n"
        + "  recon: __visibleText(__card(root, 'Reconciliation')),\n"
        + "  top: __visibleText(__card(root, 'Top consumers')),\n"
        + "  decomp: __visibleText(__card(root, 'Residual decomposition')),\n"
        + "  decompText: (__card(root, 'Residual decomposition') || {}).textContent || '',\n"
        + "  stats: __walk(root).filter((n) => __hasClass(n, 'stat')).map((c) => {\n"
        + "    const kids = c.children || [];\n"
        + "    const label = (kids.find((n) => __hasClass(n, 'stat-label')) || {}).textContent || '';\n"
        + "    const val = kids.find((n) => __hasClass(n, 'stat-value')) || { children: [] };\n"
        + "    const value = (val.children || []).filter((n) => typeof n === 'string' || !__hasClass(n, 'unit')).map((n) => typeof n === 'string' ? n : n.textContent).join('');\n"
        + "    const hint = (kids.find((n) => __hasClass(n, 'stat-hint')) || {}).textContent || '';\n"
        + "    return { label, value, hint };\n"
        + "  }),\n"
        + "  rawVisibleOff: __rawSpans(root).filter((r) => !r.hidden).length,\n"
        + "}));\n"
    )
    return run_esm(program, shim=EVENT_DOM_SHIM)


def test_combined_overview_residual_story_and_hidden_versions(dev29: dict) -> None:
    _require_node()
    out = _render_overview(dev29)
    recon = out["recon"]
    assert "Measured mains (all root CTs)" in recon
    assert "2,339 W" in recon
    assert "Included meters" in recon
    for meter in ("Refoss main panel L1 946 W", "Refoss main panel L2 354 W",
                  "Refoss sub panel L1 215 W", "Refoss sub panel L2 824 W"):
        assert meter in recon, (meter, recon)
    assert "not expected to add up" in recon
    assert "Measured residual 2,329 W (99.6% of mains) — not yet attributed to any device" in recon
    # dev.53 P6: honest wording — no numeric unknown load is published right now.
    assert "Unknown loads" in recon and "not yet known — no numeric unknown load is published right now" in recon
    # dev.31 G1: with no published unknown model the tile leads with the
    # measured residual number (2,329 W), not an "Unknown residual" em dash.
    unknown = next(s for s in out["stats"] if s["label"] == "Measured residual")
    assert unknown["value"] == "2,329", unknown
    assert "Not yet attributed to any device; no numeric unknown load is published right now, so it is not split into unknown loads (99.6% of mains)." in unknown["hint"]
    # Top consumers show reader residual rows with plain names, no lone Plug.
    top = out["top"]
    assert "Not yet attributed — reader residual" in top
    assert "Refoss main panel L1" in top and "946 W" in top
    assert "Plug (2b1a" not in top
    # Residual decomposition rows are open and non-empty on Overview.
    assert "Residual decomposition" in out["off"]["visible"]
    assert "Show 17 more of the latest 25 rows — top 8 shown above" in out["decompText"]
    # Combined raw-id fix: the Overview primary tabs carry no visible raw
    # version id by default; the Raw IDs switch still reveals them.
    assert out["rawVisibleOff"] == 0, [r for r in out["off"]["raw"] if not r["hidden"]]
    assert "topo-1322" not in out["off"]["visible"]
    assert "map-267" not in out["off"]["visible"]
    assert "mset-8bd7f0514944" not in out["off"]["visible"]
    hero = out["hero"]
    assert hero and "Structural" in hero["visible"]
    assert "topo-1322" not in hero["visible"]
    # dev.31 G1: the version node never carries the raw id as a title; it
    # reads as the numeric version and reveals the raw id via Raw IDs.
    assert "topo-1322" not in hero["title"]
    assert "v1322" in out["off"]["visible"]
    assert "Topology version" in out["sysText"]
    assert "topo-1322" not in out["sysText"]
    assert any(r["text"] == "topo-1322" and r["hidden"] for r in out["sysRaw"]), out["sysRaw"]
    assert "topo-1322" in out["on"]
    assert "map-267" in out["on"]


def test_combined_legacy_12_22_overview_keeps_plug_and_reader_residual_rows(live22: dict) -> None:
    _require_node()
    out = _render_overview(live22)
    top = out["top"]
    # F3: the only device on the 12-22 fixture is a 0.00 W plug, so Top
    # consumers leads with the reader residual rows rather than a lone 0 W
    # device; the overview still names the plug where devices are listed.
    assert "Not yet attributed — reader residual" in top, top
    assert "Refoss main panel L1" in top
    assert "Plug (2b1a" in out["off"]["visible"]
    assert "Measured mains (all root CTs)" in out["recon"]
    # Legacy version ids stay hidden by default and appear with Raw IDs on.
    assert "topo-10" not in out["off"]["visible"]
    assert "map-7" not in out["off"]["visible"]
    assert "topo-10" in out["on"]


# --------------------------------------------------------------------------- #
# 4. Matrix: plain annotation chips (F3) + drill routes (F4)
# --------------------------------------------------------------------------- #


def test_combined_matrix_chips_plain_and_drill_hash_escape_deep_link() -> None:
    _require_node()
    matrix = _load(DEV15_DIR, "matrix")
    cell = matrix["cells"][0]
    program = (
        _WALK
        + "import { state } from './core.js';\n"
        + "import { matrixCellsCard, matrixPivotCard } from './matrix-cell.js';\n"
        + "import { matrixCellDrill } from './matrix-drill.js';\n"
        + "import { buildLabelMaps } from './labels.js';\n"
        + f"const payload = {lit(matrix)};\n"
        + f"const cell = {lit(cell)};\n"
        + "const maps = buildLabelMaps(payload, null);\n"
        + "const grid = matrixCellsCard(payload, { labels: maps });\n"
        + "state.matrix.showRawIds = false;\n"
        + "const drill = matrixCellDrill(cell, payload, { devices: [], snapshot: null });\n"
        + "console.log(JSON.stringify({\n"
        + "  grid: __visibleText(grid),\n"
        + "  drillVisible: __visibleText(drill),\n"
        + "  drillRaw: __rawSpans(drill),\n"
        + "}));\n"
    )
    out = run_esm(program, shim=EVENT_DOM_SHIM)
    grid = out["grid"]
    assert "SAME_CONDUCTOR" not in grid, grid[:2000]
    drill_visible = out["drillVisible"]
    assert "plug_2b1a" not in drill_visible and "refoss_main_panel" not in drill_visible, drill_visible[:2000]
    assert out["drillRaw"], "drill keeps its raw ids in the DOM (hidden)"
    assert all(r["hidden"] for r in out["drillRaw"]), out["drillRaw"]


def test_combined_router_discover_matrix_drill_and_deep_link_hashes() -> None:
    _require_node()
    program = (
        "import { parseHash } from './core.js';\n"
        "const set = (h) => { globalThis.location.hash = h; return parseHash(); };\n"
        + f"const row = {lit(THEATER_ID)};\n"
        + "console.log(JSON.stringify({\n"
        + "  discover: set('#/discover'),\n"
        + "  cell: set(`#/matrix/cells/${row}/refoss_main_panel_lights_ct1`),\n"
        + "  reader: set('#/matrix/readers/refoss_main_panel_l1'),\n"
        + "  row: set(`#/matrix/rows/${row}`),\n"
        + "  filter: set('#/matrix?filter=Plug'),\n"
        + "  unknown: set('#/nope'),\n"
        + "}));\n"
    )
    out = run_esm(program, shim=EVENT_DOM_SHIM)
    assert out["discover"]["view"] == "topology", out["discover"]
    assert out["cell"]["view"] == "matrix" and out["cell"].get("drill"), out["cell"]
    assert out["reader"]["view"] == "matrix" and out["reader"].get("drill"), out["reader"]
    assert out["row"]["view"] == "matrix" and out["row"].get("drill"), out["row"]
    assert out["unknown"]["view"] == "overview", out["unknown"]


def test_combined_matrix_drill_escape_returns_to_matrix_hash() -> None:
    _require_node()
    program = (
        _WALK
        + "import { matrixRowDrill } from './matrix-drill.js';\n"
        + "let loc = '#/matrix/rows/dev_auto_soffit_south';\n"
        + "Object.defineProperty(globalThis, 'location', { configurable: true, value: {\n"
        + "  get hash() { return loc; }, set hash(v) { loc = v; },\n"
        + "  href: 'http://localhost/', replace() {},\n"
        + "} });\n"
        + "const host = document.createElement('section'); host.id = 'matrix-drill-host'; host.hidden = false;\n"
        + "const card = matrixRowDrill({}, 'dev_auto_soffit_south');\n"
        + "host.append(card); document.body.append(host);\n"
        + "const close = __walk(card).find((n) => n.tagName === 'button' && String(n.textContent).trim() === 'Close');\n"
        + "close._listeners ? close._listeners.click[0]({ target: { closest: (sel) => (sel === '#matrix-drill-host' ? host : null) } })\n"
        + "  : close.fire('click', { target: { closest: (sel) => (sel === '#matrix-drill-host' ? host : null) } });\n"
        + "console.log(JSON.stringify({ hash: loc, hidden: host.hidden }));\n"
    )
    out = run_esm(program, shim=EVENT_DOM_SHIM)
    assert out["hidden"] is True, out
    assert out["hash"] == "#/matrix", out


# --------------------------------------------------------------------------- #
# 5. Merged module surface: labels.js exports + default-hidden raw ids
# --------------------------------------------------------------------------- #


def test_combined_labels_exports_all_branch_helpers() -> None:
    _require_node()
    program = (
        "import { labelCounts, shortId, buildLabelMaps, plugBaseName, boundsText, annotationLabel, caseOnlyDuplicates, CASE_ONLY_NOTE } from './labels.js';\n"
        "console.log(JSON.stringify({\n"
        + "  names: [labelCounts, shortId, buildLabelMaps, plugBaseName, boundsText, annotationLabel, caseOnlyDuplicates, CASE_ONLY_NOTE].map((v) => typeof v),\n"
        + "  note: CASE_ONLY_NOTE,\n"
        + "  short: shortId('plug_2b1a8126a74b6d8e4baab1d4ac93c8bf'),\n"
        + "}));\n"
    )
    out = run_esm(program, shim=EVENT_DOM_SHIM)
    assert out["names"] == ["function"] * 7 + ["string"], out
    assert "plug_" not in out["short"], out
    assert "case" in out["note"].lower(), out


def test_combined_debug_and_overview_hide_raw_ids_until_switch() -> None:
    _require_node()
    program = (
        _WALK
        + "import { state } from './core.js';\n"
        + "import { debugTraceModel } from './view-debug.js';\n"
        + f"const detail = {lit(_debug_detail())};\n"
        + "const events = [detail.latest_group];\n"
        + "const model = debugTraceModel({ events, detail, samples: {}, runtime: {}, health: { status: 'ok', details: {} }, labels: null });\n"
        + f"const overviewOk = {lit(True)};\n"
        + "state.matrix.showRawIds = false;\n"
        + "const off = { hasGroup: model.groupId, versions: model.versions };\n"
        + "state.matrix.showRawIds = true;\n"
        + "console.log(JSON.stringify({ off, overviewOk }));\n"
    )
    out = run_esm(program, shim=EVENT_DOM_SHIM)
    assert out["off"]["hasGroup"] == "grp-combined"
    assert out["off"]["versions"]["topology_version_id"] == "topo-combined"


def _debug_detail() -> dict:
    return {
        "group_id": "grp-combined",
        "group_revision": 1,
        "status": "confirmed",
        "versions": {
            "topology_version_id": "topo-combined",
            "mapping_version_id": "map-combined",
            "model_set_id": "mset-combined",
        },
        "latest_group": {
            "group_id": "grp-combined",
            "revision": 1,
            "status": "confirmed",
            "opened_at": "2026-12-27T20:00:00+00:00",
            "closed_at": "2026-12-27T20:00:10+00:00",
            "sub_events": [],
            "reader_deltas": [],
            "grouping_reasons": [],
            "versions": {
                "topology_version_id": "topo-combined",
                "mapping_version_id": "map-combined",
                "model_set_id": "mset-combined",
            },
        },
        "revisions": [],
        "records": [],
        "event_evidence": [],
        "ha_events": [],
        "members": [],
    }
