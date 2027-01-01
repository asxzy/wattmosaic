"""dev.15 user-simulation fixes (Dana / Marcus / Priya, 2026-12-25).

Each test here reproduces one of the trust / copy / number defects observed on
the real dev.15 live payload under ``tests/fixtures/v3_live_dev15_2026-12-25/``
and pins the honest panel output after the fix.  All tests execute the real
shipped ES modules under node through ``tests/unit/panel_harness.py``.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tests.unit.panel_harness import DOM_SHIM, EVENT_DOM_SHIM, lit, node_path, run_esm

REPO_ROOT = Path(__file__).resolve().parents[2]
UI_DIR = REPO_ROOT / "addon" / "ui"
DEV15_DIR = REPO_ROOT / "tests" / "fixtures" / "v3_live_dev15_2026-12-25"


def _load(name: str) -> dict:
    return json.loads((DEV15_DIR / f"{name}.json").read_text(encoding="utf-8"))


def _require_node() -> None:
    if not node_path():
        pytest.skip("node is not installed; the panel does not need it at runtime")


@pytest.fixture(scope="module")
def dev15() -> dict[str, dict]:
    names = (
        "health", "status", "snapshot", "devices", "matrix", "endpoints",
        "residuals", "quality", "diagnostics", "topology_tree", "topology_v3",
    )
    return {name: _load(name) for name in names}


_STAT_CARDS_JS = r"""
const __walk = (n, out = []) => {
  if (!n) return out;
  out.push(n);
  for (const c of (n.children || [])) if (c instanceof Node) __walk(c, out);
  return out;
};
const __statCards = (node) => __walk(node)
  .filter((n) => n.tagName === 'div' && String(n.className || '').split(' ').includes('card') && String(n.className || '').split(' ').includes('stat'))
  .map((c) => {
    const kids = c.children || [];
    const label = (kids.find((n) => n.className === 'stat-label') || {}).textContent || '';
    const val = kids.find((n) => n.className === 'stat-value') || { children: [] };
    const units = (val.children || []).filter((n) => n.className === 'unit').map((n) => n.textContent);
    const hint = (kids.find((n) => n.className === 'stat-hint') || {}).textContent || '';
    const value = (val.children || []).filter((n) => n.className !== 'unit' && typeof n === 'string').join('')
      || (val.children || []).filter((n) => n.className !== 'unit' && n.textContent !== undefined).map((n) => n.textContent).join('');
    return { label, value, units, text: val.textContent, hint };
  });
"""


# --------------------------------------------------------------------------- #
# 1. Overview "UNKNOWN RESIDUAL 102 W W" — unit printed twice
# --------------------------------------------------------------------------- #


def test_overview_unknown_residual_prints_the_watt_unit_once(dev15: dict) -> None:
    """dev.15: the Unknown residual stat rendered ``102 W`` plus the unit ``W``.

    ``_unknownText`` returned ``watts(value)`` (already ending in `` W``) while
    ``overviewStats`` passed ``unit: 'W'`` to ``statCard``, so the card read
    "102 W W".  The stat value is the number only; the unit sits in its span.
    An absent unknown model keeps the em dash and no unit.
    """
    _require_node()
    program = (
        _STAT_CARDS_JS
        + "import { overviewStats } from './view-overview.js';\n"
        + f"const health = {lit(dev15['health'])};\n"
        + f"const status = {lit(dev15['status'])};\n"
        + f"const snapshot = {lit(dev15['snapshot'])};\n"
        + "const cards = __statCards(overviewStats(health, status, snapshot.reconciliation, snapshot));\n"
        + "const absent = __statCards(overviewStats(health, status, { ...snapshot.reconciliation, unknown_w: null }, snapshot));\n"
        + "console.log(JSON.stringify({ cards, absent }));\n"
    )
    out = run_esm(program, shim=DOM_SHIM)
    # dev.32 H2: a published unknown_w is the "Unknown loads" tile (same label
    # as Reconciliation) and its hint names the measured residual plainly.
    unknown = next(c for c in out["cards"] if c["label"] == "Unknown loads")
    assert unknown["units"] == ["W"], unknown
    assert unknown["value"] == "102", unknown
    assert "W" not in unknown["value"], unknown
    assert "102 W W" not in unknown["text"], unknown
    assert "102 W" not in unknown["hint"], unknown
    assert "Measured residual 4,016 W (98.1% of mains)" in unknown["hint"], unknown
    # Absent unknown model (None, never 0): dev.31 G1 leads with the measured
    # residual (its published number with the W unit) and no unknown-load claim.
    # dev.53 P6: the hint no longer claims a "no unknown-load model" cause the
    # engine does not publish; it says no numeric unknown load is published.
    absent = next(c for c in out["absent"] if c["label"] == "Measured residual")
    assert absent["value"] == "4,016", absent
    assert absent["units"] == ["W"], absent
    assert "no numeric unknown load is published right now" in absent["hint"], absent
    assert "Unknown residual" not in [c["label"] for c in out["absent"]]


def test_overview_legacy_unknown_residual_also_prints_one_unit() -> None:
    """A legacy reconciliation payload with unknown_residual_w must not double W."""
    _require_node()
    legacy = {
        "main_power_w": 1500.0,
        "accounted_fraction": 0.6,
        "unknown_residual_w": 600.0,
        "direct_measured_w": 400.0,
        "inferred_w": 300.0,
        "model_estimated_w": 150.0,
        "configured_prior_w": 50.0,
        "reconciliation_error_w": 5.0,
    }
    health = {"status": "ok", "contract_version": "3.9.0", "details": {"topology": {"status": "active"}}}
    program = (
        _STAT_CARDS_JS
        + "import { overviewStats } from './view-overview.js';\n"
        + f"const legacy = {lit(legacy)};\n"
        + f"const health = {lit(health)};\n"
        + "const cards = __statCards(overviewStats(health, null, legacy));\n"
        + "console.log(JSON.stringify({ cards }));\n"
    )
    out = run_esm(program, shim=DOM_SHIM)
    unknown = next(c for c in out["cards"] if c["label"] == "Unknown residual")
    assert unknown["units"] == ["W"], unknown
    assert unknown["value"] == "600", unknown


# --------------------------------------------------------------------------- #
# 2. Overview still-learning contradictions
# --------------------------------------------------------------------------- #


def test_overview_counts_use_one_topology_universe(dev15: dict) -> None:
    """dev.15: banner said "0 of 2 loads", first-run notice "1 of 38 devices".

    Both now count the topology's device universe (38), so the two notices
    agree with each other and with the Topology summary.
    """
    _require_node()
    program = (
        "import { statusBanner } from './reasons.js';\n"
        "import { overviewFirstRunState } from './view-overview.js';\n"
        f"const health = {lit(dev15['health'])};\n"
        f"const status = {lit(dev15['status'])};\n"
        f"const snapshot = {lit(dev15['snapshot'])};\n"
        "const banner = statusBanner(health, status, snapshot, null, null);\n"
        "const first = overviewFirstRunState(health, status, snapshot.reconciliation, snapshot);\n"
        "console.log(JSON.stringify({ banner, first: first ? first.textContent : null }));\n"
    )
    out = run_esm(program, shim=DOM_SHIM)
    assert out["banner"]["detail"] == "1 of 38 devices estimated so far; learning has not accepted a sample yet.", out["banner"]
    first = out["first"] or ""
    assert "Still learning" in first, first
    # dev.30: the banner owns the estimate count; the notice adds only
    # accounted-for %, quality and the what-to-do line.
    assert "measured yet" not in first, first
    assert "Accounted for says 0%" in first, first
    assert "0 of 2 loads" not in out["banner"]["detail"], out["banner"]


def test_overview_first_run_notice_is_suppressed_when_ha_is_down(dev15: dict) -> None:
    """dev.15 HA-down: "Nothing to do — results appear here…" contradicted the banner."""
    _require_node()
    down = {**dev15["health"], "status": "degraded", "ha_connected": False,
            "details": {**dev15["health"]["details"], "ha_state": "disconnected"}}
    program = (
        "import { statusBanner } from './reasons.js';\n"
        "import { overviewFirstRunState } from './view-overview.js';\n"
        f"const down = {lit(down)};\n"
        f"const status = {lit(dev15['status'])};\n"
        f"const snapshot = {lit(dev15['snapshot'])};\n"
        "const banner = statusBanner(down, status, snapshot, null, null);\n"
        "const first = overviewFirstRunState(down, status, snapshot.reconciliation, snapshot);\n"
        "console.log(JSON.stringify({ banner, first: first ? first.textContent : null }));\n"
    )
    out = run_esm(program, shim=DOM_SHIM)
    assert out["banner"]["tone"] == "warn", out["banner"]
    assert "not connected" in out["banner"]["headline"], out["banner"]
    assert out["first"] is None, out["first"]


# --------------------------------------------------------------------------- #
# 3. Reconciliation arithmetic + Unknown loads card agreement
# --------------------------------------------------------------------------- #


_FETCH_STUB = r"""
globalThis.__api = globalThis.__api || {};
globalThis.fetch = async (url, init) => {
  const method = (init && init.method) || 'GET';
  const path = String(url).replace(/^.*\/api\/v1/, '');
  const key = path.split('?')[0];
  if (method === 'GET' && key in globalThis.__api) {
    const value = globalThis.__api[key];
    if (value === null) return { ok: false, status: 404, text: async () => '{"error":"not_found"}' };
    return { ok: true, status: 200, text: async () => JSON.stringify(value) };
  }
  return { ok: false, status: 404, text: async () => '{"error":"not_found"}' };
};
Node.prototype.scrollIntoView = function () {};
Node.prototype.focus = function () {};
Node.prototype.querySelectorAll = function () { return []; };
"""

_WALK_JS = r"""
const __walk = (n, pred, out = []) => {
  if (!n) return out;
  if (pred(n)) out.push(n);
  for (const c of (n.children || [])) if (c instanceof Node) __walk(c, pred, out);
  return out;
};
const __hasClass = (n, cls) => String((n && n.className) || '').split(/\s+/).includes(cls);
const __card = (root, title) => {
  const cards = __walk(root, (n) => n.tagName === 'section' && __hasClass(n, 'card'));
  for (const c of cards) {
    const h = __walk(c, (n) => n.tagName === 'h2')[0];
    if (h && h.textContent === title) return c;
  }
  return null;
};
"""


def _overview_api(dev15: dict, **overrides) -> dict:
    api = {
        "/health": dev15["health"],
        "/status": dev15["status"],
        "/snapshot": dev15["snapshot"],
        "/devices": dev15["devices"],
        "/matrix": dev15["matrix"],
        "/endpoints": dev15["endpoints"],
        "/residuals": dev15["residuals"],
        "/quality": dev15["quality"],
        "/diagnostics": dev15["diagnostics"],
    }
    api.update(overrides)
    return api


def test_reconciliation_explains_components_need_not_sum_to_main(dev15: dict) -> None:
    """dev.15: 0 + 0 + 102 + 4,016 = 4,118 W sat under a 4,095 W Main.

    The engine publishes the terms independently (unknown loads is not
    subtracted from the measured residual).  The card must say so in plain
    words, keep the published numbers verbatim and never invent a balancing
    term.
    """
    _require_node()
    program = (
        "import { reconciliationCard } from './view-overview.js';\n"
        f"const snapshot = {lit(dev15['snapshot'])};\n"
        "const card = reconciliationCard(snapshot.reconciliation, snapshot);\n"
        "console.log(JSON.stringify({ text: card.textContent }));\n"
    )
    out = run_esm(program, shim=DOM_SHIM)
    text = out["text"]
    # dev.30 F3: the figure covers every root CT (both panels), not L1 + L2.
    assert "Measured mains (all root CTs)" in text and "4,095 W" in text, text
    assert "Main (L1 + L2)" not in text, text
    assert "Unknown loads" in text and "102 W" in text, text
    assert "Measured residual" in text and "4,016 W" in text, text
    assert "Published parts total 4,118 W against Main 4,095 W (23.5 W more)" in text, text
    assert "not subtracted from Measured residual" in text, text
    assert "so the parts need not add up to Main" in text, text
    # No balancing term is invented: the table keeps the five published rows.
    assert "Unaccounted" not in text and "Balancing" not in text


def test_unknown_loads_card_agrees_with_unknown_w(dev15: dict) -> None:
    """dev.15: Reconciliation said Unknown loads 102 W while the card said none.

    The matrix carries no unknown-profile rows yet ``reconciliation.unknown_w``
    is 102.197 W.  The card must report that figure and explain that the
    per-reader detail is absent, never claim nothing was published.
    """
    _require_node()
    program = (
        _FETCH_STUB
        + _WALK_JS
        + "import { renderOverview } from './view-overview.js';\n"
        "import { slots } from './slots.js';\n"
        "import { residualDecompositionCard } from './view-devices.js';\n"
        "slots.residualDecompositionCard = residualDecompositionCard;\n"
        f"globalThis.__api = {lit(_overview_api(dev15))};\n"
        "const root = document.createElement('div');\n"
        "document.body.append(root);\n"
        "await renderOverview(root, new AbortController().signal);\n"
        "const unknown = __card(root, 'Unknown loads');\n"
        "console.log(JSON.stringify({ unknown: unknown ? unknown.textContent : null }));\n"
    )
    out = run_esm(program, shim=EVENT_DOM_SHIM)
    text = out["unknown"] or ""
    assert "102 W" in text, text
    assert "No unknown loads published" not in text, text
    assert "unknown load" in text.lower(), text
    assert "102" not in text or "W" in text


def test_unknown_loads_card_keeps_its_empty_state_without_an_unknown_model(dev15: dict) -> None:
    """An older payload with unknown_w null keeps the honest empty state."""
    _require_node()
    snap = {**dev15["snapshot"], "reconciliation": {**dev15["snapshot"]["reconciliation"], "unknown_w": None}}
    program = (
        _FETCH_STUB
        + _WALK_JS
        + "import { renderOverview } from './view-overview.js';\n"
        f"globalThis.__api = {lit(_overview_api(dev15, **{'/snapshot': snap, '/residuals': None}))};\n"
        "const root = document.createElement('div');\n"
        "document.body.append(root);\n"
        "await renderOverview(root, new AbortController().signal);\n"
        "const unknown = __card(root, 'Unknown loads');\n"
        "console.log(JSON.stringify({ unknown: unknown ? unknown.textContent : null }));\n"
    )
    out = run_esm(program, shim=EVENT_DOM_SHIM)
    text = out["unknown"] or ""
    assert "No unknown loads published for this cycle." in text, text
    assert "reports" not in text.split("No unknown loads published")[0], text


# --------------------------------------------------------------------------- #
# 5. Circular "confirm placements in Devices" next step (Dana T6)
# --------------------------------------------------------------------------- #


def test_absent_next_step_never_sends_the_owner_to_a_control_devices_lacks() -> None:
    """dev.15: "confirm placements in Devices" pointed at a page with no control.

    Devices has only search, sort and Refresh; placement review lives in
    Topology's Discover preview.  Every branch stays honest about the missing
    control and links a real in-panel route.
    """
    _require_node()
    cases = {
        "group": {"identifiability": "non_identifiable", "group_id": "grp_1"},
        "conflicted": {"mapping_status": "conflicted"},
        "nocell": {"cell_count": 0},
    }
    program = (
        "import { absentNextStep } from './reasons.js';\n"
        f"const cases = {lit(cases)};\n"
        "const out = {};\n"
        "for (const [key, ctx] of Object.entries(cases)) out[key] = absentNextStep(ctx);\n"
        "console.log(JSON.stringify(out));\n"
    )
    out = run_esm(program, shim=DOM_SHIM)
    for key, step in out.items():
        text = step["text"].lower()
        assert "confirm placements in devices" not in text, (key, step)
        assert "no control" in text, (key, step)
        assert step["href"] == "#/topology", (key, step)
        assert step["linkText"] == "Topology", (key, step)


def test_help_does_not_repeat_the_confirm_placements_dead_end() -> None:
    """dev.15: Help repeated "Confirm placements in Devices" without a control."""
    _require_node()
    program = (
        "import { renderHelp } from './view-help.js';\n"
        "const root = document.createElement('div');\n"
        "await renderHelp(root, new AbortController().signal);\n"
        "const walk = (n, out = []) => { out.push(n); for (const c of n.children || []) if (c instanceof Node) walk(c, out); return out; };\n"
        "const links = walk(root).filter((n) => n.tagName === 'a').map((n) => n.attrs.href);\n"
        "console.log(JSON.stringify({ text: root.textContent, links }));\n"
    )
    out = run_esm(program, shim=EVENT_DOM_SHIM)
    lower = out["text"].lower()
    assert "confirm placements in devices" not in lower, out["text"][:1500]
    assert "no place or confirm control on devices" in lower, out["text"][:1500]
    assert "#/topology" in out["links"], out["links"]


def test_dev15_devices_page_next_steps_never_mention_the_dead_end(dev15: dict) -> None:
    """Every "What to do" line on the real dev.15 Devices page is actionable."""
    _require_node()
    program = (
        _FETCH_STUB
        + "import { renderDevices } from './view-devices.js';\n"
        f"globalThis.__api = {lit(_overview_api(dev15))};\n"
        "const root = document.createElement('div');\n"
        "document.body.append(root);\n"
        "await renderDevices(root, new AbortController().signal);\n"
        "const walk = (n, out = []) => { out.push(n); for (const c of n.children || []) if (c instanceof Node) walk(c, out); return out; };\n"
        "const steps = walk(root).filter((n) => String(n.className || '').split(' ').includes('next-step')).map((n) => n.textContent);\n"
        "console.log(JSON.stringify({ steps }));\n"
    )
    out = run_esm(program, shim=EVENT_DOM_SHIM)
    steps = out["steps"]
    assert steps, "expected unknown load cards to carry a next step"
    for step in steps:
        assert "confirm placements in devices" not in step.lower(), step
        assert "matrix cell has no matched reader" not in step.lower(), step


# --------------------------------------------------------------------------- #
# 6. Device cards / detail: no estimate must not read as Identifiable/Confirmed
# --------------------------------------------------------------------------- #


def test_no_estimate_cards_do_not_grade_identifiable_or_show_zero_bounds(dev15: dict) -> None:
    """dev.15: Strip Lights read "Unknown / No value / Identifiable / Confirmed / 0.00 W – 0.00 W"."""
    _require_node()
    program = (
        _FETCH_STUB
        + "import { deviceEntries } from './labels.js';\n"
        + "import { deviceCard } from './view-devices.js';\n"
        + f"const api = {lit({'/devices': dev15['devices'], '/matrix': dev15['matrix'], '/endpoints': dev15['endpoints']})};\n"
        + "globalThis.__api = api;\n"
        + "const entries = deviceEntries(api['/devices'], api['/matrix'], api['/endpoints']);\n"
        + "const walk = (n, out = []) => { out.push(n); for (const c of n.children || []) if (c instanceof Node) walk(c, out); return out; };\n"
        + "const of = (id) => { const e = entries.find((x) => x.id === id); const card = deviceCard(e); return { name: e.name, text: card.textContent, hasPower: e.has_power }; };\n"
        + "const out = {\n"
        + "  strip: of('dev_auto_master_ensuite_bathroom_master_ensuite_bathroom_strip_lights'),\n"
        + "  east: of('dev_auto_exterior_soffit_east'),\n"
        + "  plug: of('pd_from_ha_2b1a8126a74b6d8e4baab1d4ac93c8bf'),\n"
        + "};\n"
        + "console.log(JSON.stringify(out));\n"
    )
    out = run_esm(program, shim=EVENT_DOM_SHIM)
    strip = out["strip"]["text"]
    assert out["strip"]["hasPower"] is False, out
    assert "Identifiable" not in strip, strip
    assert "Confirmed" not in strip, strip
    assert "0.00 W – 0.00 W" not in strip, strip
    assert "No value" not in strip, strip
    assert "Not yet estimated" in strip, strip
    # Insufficient evidence for Soffit East still names the evidence state and
    # its open upper bound, but is never graded Identifiable/Confirmed.
    east = out["east"]["text"]
    assert "Insufficient Evidence" in east, east
    assert "Identifiable" not in east, east
    assert "Confirmed" not in east, east
    assert "0.00 W – upper bound unknown" in east, east
    # The measured plug keeps its real 0.0 W value and measured grade.
    plug = out["plug"]["text"]
    assert "0.0W" not in plug, plug
    assert "0.0 W" in plug, plug
    assert "Direct measured" in plug and "Measured" in plug, plug
    assert "Bounds 0.00 W – 0.00 W" in plug, plug


def test_duplicate_names_carry_readable_distinct_suffixes(dev15: dict) -> None:
    """dev.15/dev.32: Soffit South twins must be plain and distinct, never hex/tail fragments."""
    _require_node()
    program = (
        "import { deviceEntries } from './labels.js';\n"
        + f"const devices = {lit(dev15['devices'])};\n"
        + f"const matrix = {lit(dev15['matrix'])};\n"
        + f"const endpoints = {lit(dev15['endpoints'])};\n"
        + "const entries = deviceEntries(devices, matrix, endpoints);\n"
        + "const south = entries.filter((e) => e.name.startsWith('Soffit South (')).map((e) => e.name);\n"
        + "console.log(JSON.stringify({ south }));\n"
    )
    out = run_esm(program, shim=DOM_SHIM)
    south = out["south"]
    assert len(south) == 2 and len(set(south)) == 2, south
    assert all(n.startswith("Soffit South (") and n.endswith(")") for n in south), south
    assert sorted(south) == ["Soffit South (auto-added load)", "Soffit South (named load)"], south
    for n in south:
        assert "…" not in n and "40a6a7" not in n and "south…" not in n, south


def test_device_detail_no_estimate_frames_cell_evidence_not_device_identifiability(dev15: dict) -> None:
    """Strip Lights detail: matrix cells say identifiable, but no device estimate exists."""
    _require_node()
    api = {
        "/devices": dev15["devices"],
        "/matrix": dev15["matrix"],
        "/endpoints": dev15["endpoints"],
        "/health": dev15["health"],
        "/status": dev15["status"],
        "/devices/dev_auto_master_ensuite_bathroom_master_ensuite_bathroom_strip_lights/records": [],
    }
    program = (
        _FETCH_STUB
        + "import { state } from './core.js';\n"
        + "import { renderDevice } from './view-devices.js';\n"
        + f"globalThis.__api = {lit(api)};\n"
        + "state.deviceId = 'dev_auto_master_ensuite_bathroom_master_ensuite_bathroom_strip_lights';\n"
        + "const root = document.createElement('div');\n"
        + "document.body.append(root);\n"
        + "await renderDevice(root, new AbortController().signal);\n"
        + "console.log(JSON.stringify({ text: root.textContent }));\n"
    )
    text = run_esm(program, shim=EVENT_DOM_SHIM)["text"]
    assert "No estimate yet for this device" in text, text[:1200]
    assert "Identifiable" not in text, text[:2000]
    assert "0.00 W – 0.00 W" not in text, text[:2000]
    assert "matrix cell" in text.lower(), text[:2000]
    assert "no device-level estimate" in text.lower() or "no device estimate" in text.lower(), text[:2000]


def test_device_detail_plug_hero_prints_one_space_before_watts(dev15: dict) -> None:
    """dev.15: Plug detail rendered "0.0W" with no gap between number and unit."""
    _require_node()
    plug = "pd_from_ha_2b1a8126a74b6d8e4baab1d4ac93c8bf"
    api = {
        "/devices": dev15["devices"],
        "/matrix": dev15["matrix"],
        "/endpoints": dev15["endpoints"],
        "/health": dev15["health"],
        "/status": dev15["status"],
        f"/devices/{plug}/records": [],
        f"/matrix/rows/{plug}": [],
    }
    program = (
        _FETCH_STUB
        + "import { state } from './core.js';\n"
        + "import { renderDevice } from './view-devices.js';\n"
        + f"globalThis.__api = {lit(api)};\n"
        + f"state.deviceId = {lit(plug)};\n"
        + "const root = document.createElement('div');\n"
        + "document.body.append(root);\n"
        + "await renderDevice(root, new AbortController().signal);\n"
        + "console.log(JSON.stringify({ text: root.textContent }));\n"
    )
    text = run_esm(program, shim=EVENT_DOM_SHIM)["text"]
    assert "0.0W" not in text, text[:1200]
    assert "0.0 W" in text, text[:1200]


# --------------------------------------------------------------------------- #
# 7. Quality copy/numbers: readable resolution, score vs issues, raw ids,
#    and raw channel value vs engine estimate explained
# --------------------------------------------------------------------------- #


def test_quality_low_resolution_reads_readably_without_float_noise(dev15: dict) -> None:
    """dev.15: main floor bidet showed "<0.001000000000000112 W".

    The resolution formatting pin uses a tiny strictly-positive reading: dev.69
    item 461 makes an exact measured 0.0 W render "0.00 W", while a positive
    sub-resolution value keeps the ``<... W`` form whose threshold is the
    cleanly rounded resolution."""
    _require_node()
    program = (
        "import { qualityChannelRow } from './view-quality.js';\n"
        "const row = (ch) => qualityChannelRow('refoss_sub_panel_main_floor_bidet', ch);\n"
        "const valueOf = (r) => {\n"
        "  const walk = (n, out = []) => { out.push(n); for (const c of n.children || []) if (c instanceof Node) walk(c, out); return out; };\n"
        "  return walk(r).filter((n) => String(n.className || '').split(/\\s+/).includes('stat-hint')).map((n) => n.textContent).join('|');\n"
        "};\n"
        "const out = {\n"
        "  bidet: valueOf(row({ status: 'good', value_w: 0.0001, resolution_w: 0.001000000000000112, score: 0.98 })),\n"
        "  milli: valueOf(row({ status: 'good', value_w: 0.0001, resolution_w: 0.0009999999999976694, score: 0.98 })),\n"
        "  three: valueOf(row({ status: 'good', value_w: 0.0001, resolution_w: 0.0029999999999290594, score: 0.98 })),\n"
        "  coarse: valueOf(row({ status: 'good', value_w: 0.0001, resolution_w: 0.1, score: 0.98 })),\n"
        "};\n"
        "console.log(JSON.stringify(out));\n"
    )
    out = run_esm(program, shim=EVENT_DOM_SHIM)
    assert out["bidet"] == "<0.001 W", out
    assert out["milli"] == "<0.001 W", out
    assert out["three"] == "<0.003 W", out
    assert out["coarse"] == "<0.01 W", out
    for value in out.values():
        assert "000000" not in value and "99999" not in value, value


def test_quality_score_explains_itself_against_open_issues(dev15: dict) -> None:
    """dev.15: 98% overall channel health sat above 41 open issues unexplained."""
    _require_node()
    program = (
        "import { qualityScoreCard } from './view-quality.js';\n"
        f"const report = {lit(dev15['quality'])};\n"
        "const card = qualityScoreCard(report);\n"
        "console.log(JSON.stringify({ text: card.textContent }));\n"
    )
    text = run_esm(program, shim=EVENT_DOM_SHIM)["text"]
    assert "41 channels audited (31 measured this cycle)" in text, text
    assert "score 98%" in text, text
    assert "41 open issues" in text, text
    assert "Overall channel health" in text, text
    assert "Audits every configured reader" not in text, text
    assert "channels with a sample or a reported issue" in text, text
    # The score is the mean of the channels that reported a value; the 10
    # missing channels are open issues but not part of the average.
    assert "mean of the 31 channels that reported a value" in text, text
    assert "10 channels with no value" in text, text
    assert "not part of the score" in text, text
    # Overview stat is still named as a different snapshot.
    assert "Overview stat is the latest snapshot" in text, text


def test_quality_raw_channel_ids_stay_behind_show_codes_and_row_note(dev15: dict) -> None:
    """dev.15: raw ids sat under all 41 rows; Quality value vs estimate unclear."""
    _require_node()
    from tests.unit.panel_harness import EVENT_DOM_SHIM as shim

    program = (
        "import { state } from './core.js';\n"
        "import { qualityChannelRow } from './view-quality.js';\n"
        "const ch = { status: 'good', value_w: 0.1, value_kwh: null, score: 0.98, issues: [] };\n"
        "const walk = (n, out = []) => { out.push(n); for (const c of n.children || []) if (c instanceof Node) walk(c, out); return out; };\n"
        "state.qualityShowCodes = false;\n"
        "const off = qualityChannelRow('plug_2b1a8126a74b6d8e4baab1d4ac93c8bf', ch, null);\n"
        "const offRaw = walk(off).find((n) => String(n.className || '').split(/\\s+/).includes('qc-raw'));\n"
        "state.qualityShowCodes = true;\n"
        "const on = qualityChannelRow('plug_2b1a8126a74b6d8e4baab1d4ac93c8bf', ch, null);\n"
        "const onRaw = walk(on).find((n) => String(n.className || '').split(/\\s+/).includes('qc-raw'));\n"
        "console.log(JSON.stringify({\n"
        "  offText: off.textContent,\n"
        "  offHidden: Boolean(offRaw && (offRaw.hidden === true || offRaw.attrs.hidden !== undefined)),\n"
        "  offAttr: offRaw ? offRaw.attrs.hidden : null,\n"
        "  onHidden: Boolean(onRaw && (onRaw.hidden === true || onRaw.attrs.hidden !== undefined)),\n"
        "}));\n"
    )
    out = run_esm(program, shim=shim)
    assert out["offHidden"] is True, out
    assert out["onHidden"] is False, out
    # The raw id remains in the DOM as the secondary text behind Show codes.
    assert "plug_2b1a8126a74b6d8e4baab1d4ac93c8bf" in out["offText"], out


def test_quality_page_explains_raw_audited_reader_values_vs_device_estimate(dev15: dict) -> None:
    _require_node()
    program = (
        _FETCH_STUB
        + "import { renderQuality } from './view-quality.js';\n"
        + "import { slots } from './slots.js';\n"
        + f"globalThis.__api = {lit({'/quality': dev15['quality'], '/matrix': dev15['matrix'], '/endpoints': dev15['endpoints']})};\n"
        + "const root = document.createElement('div');\n"
        + "document.body.append(root);\n"
        + "await renderQuality(root, new AbortController().signal);\n"
        + "console.log(JSON.stringify({ text: root.textContent }));\n"
    )
    text = run_esm(program, shim=EVENT_DOM_SHIM)["text"]
    assert "raw reader readings" in text.lower(), text[:1200]
    assert "engine’s published device estimate" in text.lower(), text[:1200]
    assert "not disagreeing" in text.lower(), text[:1200]
    assert "0.10 W" in text, text[:1500]


# --------------------------------------------------------------------------- #
# 8. Matrix Raw IDs toggle works independently of Diagnostic
# --------------------------------------------------------------------------- #


def test_matrix_raw_ids_toggle_is_enabled_without_diagnostic_and_hides_raw_spans(dev15: dict) -> None:
    _require_node()
    program = (
        "import { state } from './core.js';\n"
        "import { matrixGridCard } from './view-matrix.js';\n"
        f"const payload = {lit(dev15['matrix'])};\n"
        "const card = matrixGridCard(payload, null, {}, null);\n"
        "const walk = (n, out = []) => { out.push(n); for (const c of n.children || []) if (c instanceof Node) walk(c, out); return out; };\n"
        "const leaf = walk(card).find((n) => n.tagName === 'th' && n.dataset && n.dataset.kind === 'reader' && n.children.some((c) => String(c.className || '').split(/\\s+/).includes('matrix-hdr-raw') && c.textContent === 'refoss_main_panel_l1'));\n"
        "const rawSpan = leaf ? walk(leaf).find((n) => String(n.className || '').split(/\\s+/).includes('matrix-hdr-raw')) : null;\n"
        "const hiddenOf = (n) => Boolean(n && (n.hidden === true || n.attrs.hidden !== undefined));\n"
        "const off = { hasSpan: Boolean(rawSpan), hidden: hiddenOf(rawSpan), text: rawSpan ? rawSpan.textContent : null, debug: state.matrix.debug, show: state.matrix.showRawIds };\n"
        "state.matrix.showRawIds = true;\n"
        "const cardOn = matrixGridCard(payload, null, {}, null);\n"
        "const leafOn = walk(cardOn).find((n) => n.tagName === 'th' && n.dataset && n.dataset.kind === 'reader' && n.children.some((c) => String(c.className || '').split(/\\s+/).includes('matrix-hdr-raw') && c.textContent === 'refoss_main_panel_l1'));\n"
        "const rawOn = leafOn ? walk(leafOn).find((n) => String(n.className || '').split(/\\s+/).includes('matrix-hdr-raw')) : null;\n"
        "console.log(JSON.stringify({ off, on: { hidden: hiddenOf(rawOn), text: rawOn ? rawOn.textContent : null } }));\n"
    )
    out = run_esm(program, shim=EVENT_DOM_SHIM)
    assert out["off"]["debug"] is False and out["off"]["show"] is False, out
    assert out["off"]["hasSpan"] is True and out["off"]["text"] == "refoss_main_panel_l1", out
    assert out["off"]["hidden"] is True, out
    assert out["on"]["hidden"] is False, out

    render_prog = (
        _FETCH_STUB
        + "import { state } from './core.js';\n"
        + "import { renderMatrix } from './view-matrix.js';\n"
        + f"globalThis.__api = {lit({'/matrix': dev15['matrix'], '/devices': dev15['devices'], '/snapshot': None, '/status': dev15['status'], '/endpoints': dev15['endpoints']})};\n"
        + "document.querySelector = () => null;\n"
        + "document.getElementById = () => null;\n"
        + "const root = document.createElement('div');\n"
        + "document.body.append(root);\n"
        + "await renderMatrix(root, new AbortController().signal);\n"
        + "const walk = (n, out = []) => { out.push(n); for (const c of n.children || []) if (c instanceof Node) walk(c, out); return out; };\n"
        + "const btn = walk(root).find((n) => n.tagName === 'button' && n.textContent === 'Raw IDs: off');\n"
        + "console.log(JSON.stringify({ found: Boolean(btn), disabled: btn ? btn.disabled : null, pressed: btn ? btn.attrs['aria-pressed'] : null, title: btn ? btn.attrs.title : null }));\n"
    )
    rendered = run_esm(render_prog, shim=EVENT_DOM_SHIM)
    assert rendered["found"] is True, rendered
    assert rendered["disabled"] is False, rendered
    assert rendered["pressed"] == "false", rendered
    assert "Diagnostic" not in (rendered["title"] or ""), rendered


def test_matrix_cell_readout_shows_raw_ids_when_toggled_without_diagnostic() -> None:
    _require_node()
    program = (
        "import { state } from './core.js';\n"
        "import { matrixCellsCard } from './matrix-cell.js';\n"
        "const mapping = { cells: [{ device_id: 'light.kitchen', reader_id: 'ct_kitchen', status: 'confirmed', observability: 'direct', estimated_contribution_w: 45 }] };\n"
        "const ctx = { deviceLabel: { 'light.kitchen': 'Kitchen' }, readerPath: { ct_kitchen: { circuit: 'Kitchen CT' } }, labels: null };\n"
        "state.matrix.debug = false;\n"
        "state.matrix.showRawIds = false;\n"
        "const off = matrixCellsCard(mapping, ctx).textContent;\n"
        "state.matrix.showRawIds = true;\n"
        "const on = matrixCellsCard(mapping, ctx).textContent;\n"
        "console.log(JSON.stringify({ off, on }));\n"
    )
    out = run_esm(program, shim=DOM_SHIM)
    assert "Kitchen" in out["off"], out
    assert "light.kitchen" in out["on"], out
    assert "ct_kitchen" in out["on"], out


# --------------------------------------------------------------------------- #
# 9. Topology counts explain the three universes in the payload's own terms
# --------------------------------------------------------------------------- #


def test_topology_summary_explains_ha_devices_topology_placement_and_unplaced_measurements(dev15: dict) -> None:
    """dev.15: Topology said 20 devices, 0/15 unplaced, 38 HA devices without relating them."""
    _require_node()
    program = (
        "import { topologySummary, topologyModel } from './view-topology.js';\n"
        f"const model = topologyModel({{ v3: {lit(dev15['topology_v3'])}, endpoints: {lit(dev15['endpoints'])}, "
        f"tree: {lit(dev15['topology_tree'])}, health: {lit(dev15['health'])} }});\n"
        f"const out = topologySummary(model, {lit(dev15['topology_tree'])});\n"
        "console.log(JSON.stringify({ text: out.textContent }));\n"
    )
    text = run_esm(program, shim=EVENT_DOM_SHIM)["text"]
    assert "38 devices in Home Assistant" in text, text
    assert "20 placed on circuits" in text, text
    assert "45 measurement endpoints" in text, text
    assert "18 of the 38 Home Assistant devices are not placed on a circuit in this topology yet" in text, text
    # dev.31 G3: never "0 devices unplaced"; show the placed/known split.
    assert "20 / 38 placed on circuits" in text, text
    assert "15 measurement circuits unplaced" in text, text
    assert "0 devices" not in text, text
    assert "Tree stats count 15 unplaced measurement circuits — circuits, not devices" in text, text
    # Devices page uses the same "Not placed on a circuit" wording.
    assert "not placed on a circuit" in text.lower(), text


def test_topology_summary_omits_the_difference_when_ha_count_is_absent() -> None:
    _require_node()
    tree = {"stats": {"panels": 1, "circuits": 5, "devices": 3, "unplaced_devices": 0, "unplaced_circuits": 0}}
    program = (
        "import { topologySummary, topologyModel } from './view-topology.js';\n"
        f"const tree = {lit(tree)};\n"
        "const model = topologyModel({ v3: null, endpoints: [], tree, health: null });\n"
        "const out = topologySummary(model, tree);\n"
        "console.log(JSON.stringify({ text: out.textContent }));\n"
    )
    text = run_esm(program, shim=EVENT_DOM_SHIM)["text"]
    assert "Home Assistant" not in text, text
    assert "measurement circuits" not in text, text


# --------------------------------------------------------------------------- #
# 10. Help glossary covers the terms users hit; raw enums only in details
# --------------------------------------------------------------------------- #


def test_help_glossary_adds_plain_terms_and_moves_raw_enums_behind_disclosure() -> None:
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
        "console.log(JSON.stringify({\n"
        "  text: root.textContent,\n"
        "  primary: withoutDetails(root),\n"
        "  detailsCount: details.length,\n"
        "  detailsOpen: details.filter((d) => d.attrs && d.attrs.open !== undefined).length,\n"
        "}));\n"
    )
    out = run_esm(program, shim=EVENT_DOM_SHIM)
    text = out["text"]
    lower = text.lower()
    for term in (
        "ct (current transformer) or reader",
        "provisional",
        "stale reader",
        "shared lighting ct",
        "group",
        "measured and estimated",
        "unknown residual",
        "mapping and placement",
        "confirm placement",
        "topology version",
    ):
        assert term in lower, (term, text[:4000])
    # Raw engine enum tokens stay available, but only inside a closed
    # disclosure, never in the page's primary text.
    for raw in ("group_identifiable", "non_identifiable", "insufficient_evidence", "phase_unknown"):
        assert raw in text, raw
        assert raw not in out["primary"], raw
    assert out["detailsCount"] >= 1, out
    assert out["detailsOpen"] == 0, out


# --------------------------------------------------------------------------- #
# 11. Diagnostics Engine card uses live /health + /status, not the cached bundle
# --------------------------------------------------------------------------- #


def test_diagnostics_engine_card_reads_live_health_when_ha_is_down(dev15: dict) -> None:
    """dev.15: Engine card said "Status OK · Learning Active" beside an HA-down banner."""
    _require_node()
    down_health = {
        **dev15["health"], "status": "degraded", "ha_connected": False,
        "details": {**dev15["health"].get("details", {}), "ha_state": "disconnected"},
        "inference_last_run_at": None, "uptime_seconds": 42,
    }
    down_status = {**dev15["status"], "status": "degraded", "ha_connected": False}
    report = {
        **dev15["diagnostics"],
        "engine_health": {"status": "ok", "engine_version": "0.3.0-dev.13",
                          "learning_active": True, "uptime_seconds": 9999},
        "home_assistant": {**dev15["diagnostics"].get("home_assistant", {}),
                           "connected": True, "state": "connected"},
    }
    api = {"/diagnostics": report, "/status": down_status, "/health": down_health}
    program = (
        _FETCH_STUB
        + "import { renderDiagnostics } from './view-diagnostics.js';\n"
        + f"globalThis.__api = {lit(api)};\n"
        + "const root = document.createElement('div');\n"
        + "document.body.append(root);\n"
        + "await renderDiagnostics(root, new AbortController().signal);\n"
        + "const walk = (n, out = []) => { out.push(n); for (const c of n.children || []) if (c instanceof Node) walk(c, out); return out; };\n"
        + "const cards = walk(root).filter((n) => n.tagName === 'section' && String(n.className || '').includes('card'));\n"
        + "const byTitle = (t) => cards.find((c) => walk(c).some((k) => k.tagName === 'h2' && k.textContent === t));\n"
        + "const bodyText = (c) => c ? c.textContent : null;\n"
        + "console.log(JSON.stringify({\n"
        + "  engine: bodyText(byTitle('Engine')),\n"
        + "  ha: bodyText(byTitle('Home Assistant and storage')),\n"
        + "}));\n"
    )
    out = run_esm(program, shim=EVENT_DOM_SHIM)
    engine = out["engine"]
    assert engine and "Degraded" in engine, engine
    assert "StatusOK" not in engine.replace(" ", ""), engine
    assert "LearningActive" not in engine.replace(" ", ""), engine
    assert "LearningPaused" in engine.replace(" ", "") or "no sample has been offered yet" in engine.lower(), engine
    assert "dev.15" in engine or "0.3.0-dev.15" in engine, engine
    assert "dev.13" not in engine, engine
    assert "42 s" in engine or "42s" in engine or "0 min" in engine or "Uptime" in engine, engine
    assert "Report generated" in engine and "Yes" in engine, engine
    assert "Report OK" not in engine, engine
    # HA card is disconnected while the cached bundle claimed connected.
    ha = out["ha"]
    assert "Disconnected" in ha and "HA connectedConnected" not in ha.replace(" ", ""), ha


def test_diagnostics_engine_card_stays_ok_on_a_healthy_live_engine(dev15: dict) -> None:
    _require_node()
    report = {**dev15["diagnostics"],
              "engine_health": {**dev15["diagnostics"].get("engine_health", {}), "status": "ok",
                                "learning_active": True, "engine_version": "0.3.0-dev.15"}}
    api = {"/diagnostics": report, "/status": dev15["status"], "/health": dev15["health"]}
    program = (
        _FETCH_STUB
        + "import { renderDiagnostics } from './view-diagnostics.js';\n"
        + f"globalThis.__api = {lit(api)};\n"
        + "const root = document.createElement('div');\n"
        + "document.body.append(root);\n"
        + "await renderDiagnostics(root, new AbortController().signal);\n"
        + "console.log(JSON.stringify({ text: root.textContent }));\n"
    )
    text = run_esm(program, shim=EVENT_DOM_SHIM)["text"]
    assert "StatusOK" in text.replace(" ", "") or "OK" in text, text[:1500]
    assert "0.3.0-dev.15" in text, text[:1500]
    assert "Degraded" not in text, text[:1500]


# --------------------------------------------------------------------------- #
# 12. Reset database danger zone is collapsed in a closed native disclosure
# --------------------------------------------------------------------------- #


def test_reset_database_card_is_collapsed_behind_a_closed_warning_disclosure() -> None:
    _require_node()
    program = (
        "import { resetDatabaseCard } from './view-diagnostics.js';\n"
        "const card = resetDatabaseCard();\n"
        "const walk = (n, out = []) => { out.push(n); for (const c of n.children || []) if (c instanceof Node) walk(c, out); return out; };\n"
        "const nodes = walk(card);\n"
        "const details = nodes.filter((n) => n.tagName === 'details');\n"
        "const summary = nodes.find((n) => n.tagName === 'summary');\n"
        "const button = nodes.find((n) => n.id === 'reset-db-button' || (n.tagName === 'button' && n.textContent === 'Reset database'));\n"
        "console.log(JSON.stringify({\n"
        "  detailsCount: details.length,\n"
        "  open: details.map((d) => d.attrs && d.attrs.open !== undefined),\n"
        "  summary: summary ? summary.textContent : null,\n"
        "  hasButton: Boolean(button),\n"
        "  detailsContainsButton: Boolean(button && details.some((d) => walk(d).includes(button))),\n"
        "}));\n"
    )
    out = run_esm(program, shim=EVENT_DOM_SHIM)
    assert out["detailsCount"] == 1, out
    assert out["open"] == [False], out
    assert out["hasButton"] is True, out
    assert out["detailsContainsButton"] is True, out
    summary = (out["summary"] or "").lower()
    assert "reset database" in summary and ("danger" in summary or "erase" in summary or "warning" in summary), out


# --------------------------------------------------------------------------- #
# 13. Overview Engine card: plain first-run wording, raw backend in details
# --------------------------------------------------------------------------- #


def test_overview_engine_card_avoids_backend_jargon_on_first_run(dev15: dict) -> None:
    """dev.15: "Inference backend WattMosaicBackend · Inference cycles 0 · Last inference —"."""
    _require_node()
    program = (
        "import { systemCard } from './view-overview.js';\n"
        f"const health = {lit(dev15['health'])};\n"
        f"const status = {lit(dev15['status'])};\n"
        f"const snapshot = {lit(dev15['snapshot'])};\n"
        "const card = systemCard(health, status, snapshot);\n"
        "const walk = (n, out = []) => { out.push(n); for (const c of n.children || []) if (c instanceof Node) walk(c, out); return out; };\n"
        "const details = walk(card).filter((n) => n.tagName === 'details');\n"
        "const primary = (n) => n.tagName === 'details' ? '' : String(n._text || '') + (n.children || []).filter((c) => c instanceof Node).map(primary).join(' ');\n"
        "console.log(JSON.stringify({\n"
        "  text: card.textContent,\n"
        "  primary: primary(card),\n"
        "  details: details.map((d) => d.textContent),\n"
        "  detailsOpen: details.filter((d) => d.attrs && d.attrs.open !== undefined).length,\n"
        "}));\n"
    )
    out = run_esm(program, shim=EVENT_DOM_SHIM)
    primary = out["primary"]
    assert "WattMosaicBackend" not in primary, primary
    assert "Inference backend" not in primary, primary
    assert "Inference cycles" not in primary, primary
    assert "No inference cycle yet" in primary, primary
    assert "topo-352" in primary, primary
    assert "Structural" in primary or "structural" in primary, primary
    assert out["details"], out
    assert out["detailsOpen"] == 0, out
    raw = " ".join(out["details"])
    assert "WattMosaicBackend" in raw, raw
