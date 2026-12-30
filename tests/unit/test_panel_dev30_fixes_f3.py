"""dev.30 panel fix F3 — Overview reconciliation / residual / top consumers and plain SAME_CONDUCTOR.

The fixtures under ``tests/fixtures/v3_live_dev29_2026-12-27/`` are trimmed
copies of the live dev.29 payload (captured 2026-12-27).  The Overview showed
``Main (L1 + L2) 2,339 W`` beside reader rows that do not add up to it, a
contradictory ``UNKNOWN RESIDUAL — not yet known — no numeric unknown load published``
card beside ``Measured residual 2,329 W``, a lone 0.00 W Plug under Top
consumers, an apparently empty Residual decomposition card, and the raw
``SAME_CONDUCTOR`` enum in Matrix column chips.  Every test executes the real
shipped ES modules under node.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tests.unit.panel_harness import EVENT_DOM_SHIM, lit, node_path, run_esm

REPO_ROOT = Path(__file__).resolve().parents[2]
FIXTURE_DIR = REPO_ROOT / "tests" / "fixtures" / "v3_live_dev29_2026-12-27"


def _load(name: str):
    return json.loads((FIXTURE_DIR / f"{name}.json").read_text(encoding="utf-8"))


def _require_node() -> None:
    if not node_path():
        pytest.skip("node is not installed; the panel does not need it at runtime")


@pytest.fixture(scope="module")
def dev29() -> dict:
    names = ("health", "status", "snapshot", "devices", "matrix", "endpoints", "residuals", "quality", "diagnostics")
    return {name: _load(name) for name in names}


_FETCH = r"""
const __requests = [];
globalThis.__api = globalThis.__api || {};
globalThis.fetch = async (url) => {
  const path = String(url).replace(/^.*\/api\/v1/, '');
  __requests.push(path);
  const key = path.split('?')[0];
  if (key in globalThis.__api && globalThis.__api[key] !== null) {
    const value = globalThis.__api[key];
    return { ok: true, status: 200, text: async () => JSON.stringify(value) };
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
const __hidden = (n) => Boolean(n && (n.attrs && n.attrs.hidden !== undefined || n.hidden === true));
const __visibleText = (n, skip = false) => {
  if (!n) return '';
  if (skip || __hidden(n) || __hasClass(n, 'raw-id')) return '';
  let out = (n._text || '') + (n.children || []).filter((c) => typeof c === 'string').join(' ');
  for (const c of n.children || []) if (c instanceof Node) out += ' ' + __visibleText(c, false);
  return out.replace(/\s+/g, ' ').trim();
};
const __card = (root, title) => __walk(root).find((n) => {
  if (!__hasClass(n, 'card')) return false;
  const head = (n.children || []).find((c) => __hasClass(c, 'card-head'));
  return head && __walk(head).some((c) => c.tagName === 'h2' && c.textContent === title);
});
"""


def _api(dev29: dict, **overrides) -> dict:
    api = {
        "/health": dev29["health"],
        "/status": dev29["status"],
        "/snapshot": dev29["snapshot"],
        "/devices": dev29["devices"],
        "/matrix": dev29["matrix"],
        "/endpoints": dev29["endpoints"],
        "/residuals": dev29["residuals"],
        "/quality": dev29["quality"],
        "/diagnostics": dev29["diagnostics"],
    }
    api.update(overrides)
    return api


def _render_overview(api: dict) -> dict:
    program = (
        _FETCH
        + _WALK
        + "import { renderOverview } from './view-overview.js';\n"
        + f"globalThis.__api = {lit(api)};\n"
        + "const root = document.createElement('div');\n"
        + "document.body.append(root);\n"
        + "await renderOverview(root, new AbortController().signal);\n"
        + "const out = { text: root.textContent };\n"
        + "for (const title of ['Reconciliation', 'Residual decomposition', 'Top consumers', 'Matrix summary']) {\n"
        + "  const c = __card(root, title);\n"
        + "  out[title] = c ? { text: c.textContent, visible: __visibleText(c), details: __walk(c).filter((n) => n.tagName === 'details').map((d) => ({ open: d.open === true || (d.attrs && d.attrs.open !== undefined) })), rows: __walk(c).filter((n) => n.tagName === 'tr').length, raw: __walk(c).filter((n) => __hasClass(n, 'raw-id')).map((n) => ({ text: n.textContent, hidden: __hidden(n) })), hrefs: __walk(c).map((n) => n.attrs && n.attrs.href).filter(Boolean), names: __walk(c).filter((n) => __hasClass(n, 'nm')).map((n) => n.textContent) } : null;\n"
        + "}\n"
        + "out.stats = __walk(root).filter((n) => __hasClass(n, 'stat')).map((c) => {\n"
        + "  const kids = c.children || [];\n"
        + "  const label = (kids.find((n) => __hasClass(n, 'stat-label')) || {}).textContent || '';\n"
        + "  const val = kids.find((n) => __hasClass(n, 'stat-value')) || { children: [] };\n"
        + "  const units = (val.children || []).filter((n) => __hasClass(n, 'unit')).map((n) => n.textContent);\n"
        + "  const value = (val.children || []).filter((n) => typeof n === 'string' || !__hasClass(n, 'unit')).map((n) => typeof n === 'string' ? n : n.textContent).join('');\n"
        + "  const hint = (kids.find((n) => __hasClass(n, 'stat-hint')) || {}).textContent || '';\n"
        + "  return { label, value, units, hint };\n"
        + "});\n"
        + "console.log(JSON.stringify(out));\n"
    )
    return run_esm(program, shim=EVENT_DOM_SHIM)


# --------------------------------------------------------------------------- #
# 1. Reconciliation label and included root meters
# --------------------------------------------------------------------------- #


def test_reconciliation_calls_the_headline_measured_mains_and_lists_root_meters(dev29: dict) -> None:
    _require_node()
    out = _render_overview(_api(dev29))
    recon = out["Reconciliation"]
    visible = recon["visible"]
    assert recon["text"]
    assert "Main (L1 + L2)" not in recon["text"]
    assert "Measured mains (all root CTs)" in visible
    assert "2,339 W" in visible
    # The root meters come from the payload (reader_totals + column labels),
    # plain names first, no raw ids on the face.
    assert "Included meters" in visible
    assert "Refoss main panel L1" in visible and "946 W" in visible
    assert "Refoss main panel L2" in visible and "354 W" in visible
    assert "Refoss sub panel L1" in visible and "215 W" in visible
    assert "Refoss sub panel L2" in visible and "824 W" in visible
    assert "not expected to add up" in visible
    assert "refoss_" not in visible


def test_reconciliation_states_the_explanation_without_a_matrix_or_matrix_totals() -> None:
    _require_node()
    program = (
        _WALK
        + "import { reconciliationCard } from './view-overview.js';\n"
        + "const v3 = { main_w: 2339.172, identified_w: 0.0, group_w: 0.0, unknown_w: null, residual_w: 2329.385, export_w: null, meter_spread_w: null };\n"
        + "const card = reconciliationCard(v3, { reconciliation: v3 });\n"
        + "const legacy = { main_power_w: 1500.0, accounted_fraction: 0.6, unknown_residual_w: 600.0, direct_measured_w: 400.0, inferred_w: 300.0, model_estimated_w: 150.0, configured_prior_w: 50.0, reconciliation_error_w: 5.0 };\n"
        + "const old = reconciliationCard(legacy, {});\n"
        + "console.log(JSON.stringify({ text: card.textContent, visible: __visibleText(card), old: old.textContent }));\n"
    )
    out = run_esm(program, shim=EVENT_DOM_SHIM)
    assert "Measured mains (all root CTs)" in out["visible"]
    assert "not expected to add up" in out["visible"]
    assert "Included meters" not in out["visible"]
    assert "Main (L1 + L2)" not in out["text"]
    # Legacy payloads keep their rows under the plain label.
    assert "Measured mains (all root CTs)" in out["old"]
    assert "1,500 W" in out["old"]
    assert "Direct measured" in out["old"]


# --------------------------------------------------------------------------- #
# 2. Unknown residual vs measured residual honesty
# --------------------------------------------------------------------------- #


def test_unknown_residual_stat_leads_with_measured_residual_and_stays_absent(dev29: dict) -> None:
    _require_node()
    out = _render_overview(_api(dev29))
    stats = {s["label"]: s for s in out["stats"]}
    # dev.31 G1: no published unknown model -> the tile is the Measured
    # residual (its real value, W unit, one plain sentence), not Unknown.
    assert list(stats) == ["Main power", "Accounted for", "Measured residual", "Engine", "Snapshot quality"]
    unknown = stats["Measured residual"]
    assert unknown["value"] == "2,329", unknown
    assert unknown["units"] == ["W"], unknown
    hint = unknown["hint"]
    # dev.53 P6: no "no unknown-load model" cause; no numeric unknown load is published.
    assert hint == "Not yet attributed to any device; no numeric unknown load is published right now, so it is not split into unknown loads (99.6% of mains).", hint
    # Reconciliation keeps both fields honest in one place, no invented unknown_w.
    recon = out["Reconciliation"]["visible"]
    assert "Measured residual 2,329 W" in recon
    assert "99.6%" in recon
    assert "not yet attributed to any device" in recon
    assert "not split into unknown loads" in recon
    assert "Unknown loads" in recon
    assert "not yet known — no numeric unknown load is published right now" in recon
    matrix = out["Matrix summary"]["visible"]
    assert "Unknown loads" in matrix
    assert "not yet known — no numeric unknown load is published right now" in matrix


def test_unknown_residual_with_a_value_keeps_its_single_watt_unit_and_never_redistributes() -> None:
    _require_node()
    program = (
        _WALK
        + "import { overviewStats, reconciliationCard } from './view-overview.js';\n"
        + "const health = { status: 'ok', engine_version: '0.3.0', details: { topology: { status: 'structural' } } };\n"
        + "const snap = { reconciliation: { main_w: 4094.727, identified_w: 0.0, group_w: 0.0, unknown_w: 102.197, residual_w: 4016.038 }, system_quality: { overall_score: 0.96 } };\n"
        + "const stats = __walk(overviewStats(health, null, snap.reconciliation, snap)).filter((n) => __hasClass(n, 'stat')).map((c) => {\n"
        + "  const kids = c.children || [];\n"
        + "  const label = (kids.find((n) => __hasClass(n, 'stat-label')) || {}).textContent || '';\n"
        + "  const val = kids.find((n) => __hasClass(n, 'stat-value')) || { children: [] };\n"
        + "  const units = (val.children || []).filter((n) => __hasClass(n, 'unit')).map((n) => n.textContent);\n"
        + "  const value = (val.children || []).filter((n) => typeof n === 'string' || !__hasClass(n, 'unit')).map((n) => typeof n === 'string' ? n : n.textContent).join('');\n"
        + "  const hint = (kids.find((n) => __hasClass(n, 'stat-hint')) || {}).textContent || '';\n"
        + "  return { label, value, units, hint };\n"
        + "});\n"
        + "const zero = { ...snap, reconciliation: { ...snap.reconciliation, residual_w: 0.0 } };\n"
        + "const zeroCard = reconciliationCard(zero.reconciliation, zero);\n"
        + "console.log(JSON.stringify({ stats, zero: zeroCard.textContent }));\n"
    )
    out = run_esm(program, shim=EVENT_DOM_SHIM)
    # dev.32 H2: a published unknown_w is the "Unknown loads" tile, and its
    # hint names the measured residual (4,016 W, 98.1% of mains) so the 102 W
    # estimate is never read as the whole unexplained gap.
    unknown = next(s for s in out["stats"] if s["label"] == "Unknown loads")
    assert unknown["value"] == "102", unknown
    assert unknown["units"] == ["W"], unknown
    assert "Measured residual" in unknown["hint"], unknown
    assert "4,016" in unknown["hint"] and "98.1%" in unknown["hint"], unknown
    assert unknown["hint"] != "Never redistributed", unknown
    assert "W W" not in (unknown["value"] + "".join(unknown["units"])), unknown
    # A published unknown_w is not described as absent; a zero residual is not
    # called unattributed residual watts.
    zero = out["zero"]
    assert "not split into unknown loads" not in zero
    assert "Measured residual" in zero and "0.00 W" in zero


# --------------------------------------------------------------------------- #
# 3. Top consumers: residual readers when no device has a real value
# --------------------------------------------------------------------------- #


def _top(devices, snapshot, matrix, maps=None) -> dict:
    program = (
        _WALK
        + "import { overviewDevices } from './view-overview.js';\n"
        + f"const devices = {lit(devices)};\n"
        + f"const snapshot = {lit(snapshot)};\n"
        + f"const matrix = {lit(matrix)};\n"
        + "const card = overviewDevices(devices, snapshot, matrix);\n"
        + "console.log(JSON.stringify({ text: card.textContent, visible: __visibleText(card), hrefs: __walk(card).map((n) => n.attrs && n.attrs.href).filter(Boolean), names: __walk(card).filter((n) => __hasClass(n, 'nm')).map((n) => n.textContent), raw: __walk(card).filter((n) => __hasClass(n, 'raw-id')).map((n) => ({ text: n.textContent, hidden: __hidden(n) })) }));\n"
    )
    return run_esm(program, shim=EVENT_DOM_SHIM)


def test_top_consumers_show_reader_residuals_instead_of_a_lone_zero_watt_plug(dev29: dict) -> None:
    _require_node()
    out = _top(dev29["devices"], dev29["snapshot"], dev29["matrix"])
    visible = out["visible"]
    assert "Not yet attributed — reader residual" in visible
    assert "Plug (2b1a" not in visible
    assert "No device values yet" not in out["text"]
    names = out["names"]
    assert names[0] == "Refoss main panel L1", names
    assert names[1] == "Refoss sub panel L2", names
    assert names[2] == "Refoss main panel L2", names
    assert names[3] == "upper floor hrv", names
    # Each row shows that reader's own published residual (no client summing).
    assert "946 W" in visible and "824 W" in visible and "344 W" in visible and "292 W" in visible
    assert "#/matrix/readers/refoss_main_panel_l1" in out["hrefs"]
    assert "#/matrix/readers/refoss_sub_panel_l2" in out["hrefs"]
    assert out["raw"], "raw reader ids stay secondary in the DOM"
    assert all(r["hidden"] for r in out["raw"]), out["raw"][:3]
    assert "All devices (2)" in out["text"]
    assert "refoss_" not in visible


def test_top_consumers_keep_measured_devices_with_a_real_value(dev29: dict) -> None:
    _require_node()
    devices = [{
        "device_id": "pd_kettle",
        "name": "Kettle",
        "latest_result": {"power_w": 1200.0, "status": "measured", "identifiable": True, "supporting_ct_channels": ["r1"]},
    }, {
        "device_id": "pd_plug",
        "name": "Plug",
        "latest_result": {"power_w": 0.0, "status": "measured", "identifiable": True, "supporting_ct_channels": ["r2"]},
    }]
    snap = {**dev29["snapshot"], "reconciliation": {**dev29["snapshot"]["reconciliation"], "residual_w": 0.0}}
    out = _top(devices, snap, dev29["matrix"])
    assert out["names"][0] == "Kettle", out["names"]
    assert "1,200 W" in out["visible"]
    assert "Not yet attributed — reader residual" not in out["visible"]
    assert "#/device/pd_kettle" in out["hrefs"]
    # Zero residual: the measured 0 W plug is honest as a top consumer.
    zero_matrix = {**dev29["matrix"], "reader_totals": {}}
    out2 = _top([devices[1]], snap, zero_matrix)
    assert out2["names"] == ["Plug"], out2["names"]
    assert "0.00 W" in out2["visible"]


# --------------------------------------------------------------------------- #
# 4. Residual decomposition renders visible rows (never an empty count block)
# --------------------------------------------------------------------------- #


def test_overview_residual_decomposition_shows_largest_rows_with_closed_full_table(dev29: dict) -> None:
    _require_node()
    out = _render_overview(_api(dev29))
    decomp = out["Residual decomposition"]
    assert decomp is not None
    # dev.31 G1 + dev.33 I4: the largest 8 rows paint in the card body and
    # the remaining 17 of the latest 25 sit in one CLOSED disclosure (never
    # repeating the top rows): 9 + 18 = 27 rows.
    assert decomp["rows"] == 27, decomp["rows"]
    assert decomp["details"] and all(not d["open"] for d in decomp["details"]), decomp["details"]
    visible = decomp["visible"]
    assert "Refoss main panel L1" in visible
    assert "946 W" in visible
    assert "Basis: unknown — no residual model yet" in visible
    assert "Show 17 more of the latest 25 rows — top 8 shown above" in visible
    assert len(decomp["raw"]) >= 25
    assert all(r["hidden"] for r in decomp["raw"])
    assert "refoss_main_panel_l1" not in visible
    # Raw ids are only in the hidden span and the title; the plain face shows
    # the human labels ("Plug (2b1a…)", "Refoss main panel L1").
    assert "plug_2b1a8126" not in visible
    assert "Plug" in visible


def test_overview_omits_decomposition_when_rows_are_unusable(dev29: dict) -> None:
    _require_node()
    out = _render_overview(_api(dev29, **{"/residuals": {"window_hours": 24.0, "count": 12, "components": []}}))
    assert out["Residual decomposition"] is None
    assert "Showing latest" not in out["text"]


# --------------------------------------------------------------------------- #
# 5. SAME_CONDUCTOR (and other annotation kinds) in plain words
# --------------------------------------------------------------------------- #


def test_annotation_label_helper_maps_engine_kinds_to_plain_words() -> None:
    _require_node()
    program = (
        "import { annotationLabel } from './labels.js';\n"
        "console.log(JSON.stringify({ same: annotationLabel('SAME_CONDUCTOR'), lower: annotationLabel('same_conductor'), other: annotationLabel('PAIRED_LEG'), empty: annotationLabel(''), descriptive: annotationLabel('SAME_CONDUCTOR', 'Shares a wire with the EV charger') }));\n"
    )
    out = run_esm(program)
    assert out["same"] == "Same wire", out
    assert out["lower"] == "Same wire", out
    assert "SAME_CONDUCTOR" not in json.dumps(out)
    assert out["other"] == "Paired leg", out
    assert out["empty"] == "Shared reading", out
    assert out["descriptive"] == "Shares a wire with the EV charger", out


def test_matrix_header_annotation_chips_never_show_the_raw_enum(dev29: dict) -> None:
    _require_node()
    program = (
        _WALK
        + "import { matrixHeaderTable } from './matrix-cell.js';\n"
        + f"const columns = {lit(dev29['matrix']['columns'])};\n"
        + "const table = matrixHeaderTable(columns);\n"
        + "const chips = __walk(table).filter((n) => __hasClass(n, 'matrix-anno'));\n"
        + "console.log(JSON.stringify({ count: chips.length, text: table.textContent, visible: __visibleText(table), chips: chips.map((c) => ({ text: c.textContent, title: (c.attrs && c.attrs.title) || '', kind: (c.dataset && c.dataset.kind) || '' })) }));\n"
    )
    out = run_esm(program, shim=EVENT_DOM_SHIM)
    assert out["count"] >= 4, out["count"]
    assert "SAME_CONDUCTOR" not in out["text"], out["text"][:400]
    assert all("SAME_CONDUCTOR" not in c["text"] and "SAME_CONDUCTOR" not in c["title"] for c in out["chips"]), out["chips"]
    assert all(c["text"] == "Same wire" for c in out["chips"]), out["chips"]
    assert all(c["title"] == "Same wire" for c in out["chips"]), out["chips"]
    assert all(c["kind"] == "SAME_CONDUCTOR" for c in out["chips"]), out["chips"]
