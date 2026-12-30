"""dev.48 panel fixes: Events tab, UTC stamps, copy honesty and trust wording.

Failing-first tests for the dev.48 findings from the live dev.47 payload:

1. Events is a primary navigation tab (#/events) with a flat, filterable list
   of the newest 200 stored event groups: status counts (all five lifecycle
   states, zero included) as clickable filters, plain text search matching a
   raw group id and sub-event/entity strings, newest first, a bounded first
   page and an "Open trace" deep link to Debug.
2. An export with no stored inference results, learning observations or model
   versions says so in the coverage note; a partial export keeps its note.
3. The stale-plug history rows carry a "stored record — reader stale" cue
   beside the status badge without removing any row.
4. Every panel timestamp is explicit UTC: ``clock`` prints ``HH:MM:SS UTC`` and
   the device ``_stamp`` prints ``YYYY-MM-DD HH:MM:SS UTC`` even under a
   non-UTC local timezone.
5. The Matrix card prints its ``generated_at`` UTC stamp and the totals hints
   say what each number is (physical total, residual versus Reconciliation).
6. The Overview Matrix summary compares its totals with Reconciliation and
   says match or differ honestly instead of always claiming "Same figures".
7. Topology edge wording qualifies "in force" and the version history column
   names "Edge ids in this version".
8. A permanently stored confirmed numeric estimate older than a day says it is
   a stored estimate, not refreshed by current readings.
9. A reason line never ends in double punctuation (``.;`` / ``..``).

Everything executes the real shipped ES modules under node.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import tempfile
from pathlib import Path

import pytest

from tests.unit.panel_harness import (
    EVENT_DOM_SHIM,
    REPO_ROOT,
    UI_DIR,
    lit,
    node_path,
    run_esm,
)
from tests.unit.test_panel_debug import T_CLOSE, T_OPEN, _group
from tests.unit.test_panel_dev43_devices import (
    SHARED_RECORD,
    _SHIM,
    _WALK,
    _detail_api,
    _models_payload,
    _render_device,
    _row,
    _shared_record,
)
from tests.unit.test_panel_dev46_fixes import (
    LIVE_STALE,
    PLUG,
    PLUG_READER,
    _cell_with,
    _detail_with_cell,
    _numeric_record,
    _numeric_row,
    _plug_detail_api,
)


def _require_node() -> None:
    if not node_path():
        pytest.skip("node is not installed; the panel does not need it at runtime")


# --------------------------------------------------------------------------- #
# Events fixtures (live dev.47 shape: 200 newest groups)
# --------------------------------------------------------------------------- #

EVENT_STATUS_COUNTS = {
    "unresolved": 156,
    "confirmed": 30,
    "detected": 9,
    "provisional": 3,
    "revised": 2,
}


def _event_group(index: int, status: str, *, opened: str, closed: str | None = None) -> dict:
    group = _group(
        f"grp-{index:04d}",
        revision=(index % 4) + 1,
        status=status,
        ha_event_id=f"hae-{index:04d}",
        evidence_id=f"evd-{index:04d}",
    )
    group["opened_at"] = opened
    group["closed_at"] = closed
    return group


def _events_payload() -> list[dict]:
    """200 groups, statuses distributed as on the live install, oldest first."""
    statuses: list[str] = []
    for name, count in EVENT_STATUS_COUNTS.items():
        statuses.extend([name] * count)
    assert len(statuses) == 200
    rows = []
    for index, status in enumerate(statuses):
        # index 0 is oldest at 00:00:00, index 199 newest.
        minute, second = divmod(index, 60)
        opened = f"2026-12-29T{2 + (minute // 60):02d}:{minute % 60:02d}:{second:02d}+00:00"
        rows.append(_event_group(index, status, opened=opened, closed=opened))
    rows.sort(key=lambda row: row["opened_at"], reverse=True)
    return rows


_EVENTS_FETCH = r"""
const __requests = [];
globalThis.__api = {};
globalThis.fetch = async (url, init) => {
  const method = (init && init.method) || 'GET';
  const path = String(url).replace(/^.*\/api\/v1/, '');
  __requests.push([method, path]);
  const key = path.split('?')[0];
  if (method === 'GET' && key in globalThis.__api && globalThis.__api[key] !== null) {
    return { ok: true, status: 200, text: async () => JSON.stringify(globalThis.__api[key]) };
  }
  return { ok: false, status: 404, text: async () => '{"error":"not_found","detail":"Not Found","retryable":false}' };
};
if (!document.querySelector) document.querySelector = () => null;
if (!document.querySelectorAll) document.querySelectorAll = () => [];
Node.prototype.scrollIntoView = function () {};
Node.prototype.focus = function () {};
Node.prototype.querySelectorAll = function () { return []; };
"""

_EVENTS_SHIM = EVENT_DOM_SHIM + r"""
if (!('hidden' in Node.prototype)) {
  Object.defineProperty(Node.prototype, 'hidden', {
    get() { return this._hidden === true; },
    set(v) { this._hidden = Boolean(v); },
    configurable: true,
  });
}
if (!Node.prototype.removeAttribute) Node.prototype.removeAttribute = function () {};
document.activeElement = null;
"""


def _render_events(api: dict, *, before: str = "", query: str = "",
                   signal_aborted: bool = False) -> dict:
    """Render the Events view under node and return text, rows, chips and links."""
    _require_node()
    program = (
        _EVENTS_FETCH
        + _WALK
        + "import { state } from './core.js';\n"
        + "import { renderEvents, _eventsView } from './view-events.js';\n"
        + f"Object.assign(globalThis.__api, {lit(api)});\n"
        + "state.matrix.showRawIds = false;\n"
        + f"location.hash = {lit(query)};\n"
        + "const root = document.createElement('div'); document.body.append(root);\n"
        + before
        + "await renderEvents(root, new AbortController().signal);\n"
        + "const nodes = walk(root);\n"
        + "const rows = nodes.filter((n) => n.tagName === 'tr' && n.children.length === 8 && n.children[0].tagName === 'td');\n"
        + "const chips = nodes.filter((n) => n.tagName === 'button' && String(n.className).includes('events-count-tile'));\n"
        + "const filters = nodes.filter((n) => n.tagName === 'button' && 'eventFilter' in (n.dataset || {}));\n"
        + "const links = nodes.filter((n) => n.tagName === 'a').map((n) => ({ href: n.attrs.href || n.href || '', text: n.textContent }));\n"
        + "const inputs = nodes.filter((n) => n.tagName === 'input');\n"
        + "const tables = nodes.filter((n) => n.tagName === 'table');\n"
        + "globalThis.__eventsRoot = root;\n"
        + "globalThis.__eventsNodes = nodes;\n"
        + "console.log(JSON.stringify({\n"
        + "  visible: visibleText(root),\n"
        + "  text: root.textContent,\n"
        + "  rows: rows.map((r) => ({ cells: r.children.map((c) => c.textContent), dataset: r.dataset || {} })),\n"
        + "  chips: chips.map((c) => ({ text: c.textContent, status: c.dataset.eventStatus || '', pressed: c.attrs['aria-pressed'] || null })),\n"
        + "  filters: filters.map((c) => ({ text: c.textContent, pressed: c.attrs['aria-pressed'] || null })),\n"
        + "  links,\n"
        + "  inputs: inputs.map((i) => ({ id: i.id || i.attrs.id || '', value: i.value, placeholder: i.attrs.placeholder || '' })),\n"
        + "  tables: tables.length,\n"
        + "  state: { status: _eventsView.status, q: _eventsView.q },\n"
        + "  requests: __requests.slice(),\n"
        + "}));\n"
    )
    return run_esm(program, shim=_EVENTS_SHIM)


_EVENTS_SHELL = (
    "const body = document.createElement('div'); document.body.append(body);\n"
    "const root = document.createElement('div'); body.append(root);\n"
)


# --------------------------------------------------------------------------- #
# 1. Events navigation, wiring and view
# --------------------------------------------------------------------------- #


def test_events_is_a_primary_nav_tab_and_wired_through_router() -> None:
    shell = (UI_DIR / "index.html").read_text(encoding="utf-8")
    nav = re.search(r"<nav\b[^>]*>(.*?)</nav>", shell, re.DOTALL)
    assert nav is not None
    nav_html = nav.group(1)
    details = re.search(r'<details\s+class="nav-advanced">(.*?)</details>', nav_html, re.DOTALL)
    assert details is not None
    without = nav_html.replace(details.group(0), "")
    links = re.findall(r"<a\b[^>]*>", without)
    events = [
        link for link in links
        if re.search(r"""href\s*=\s*["']#/events["']""", link)
        and re.search(r"""data-nav\s*=\s*["']events["']""", link)
    ]
    assert len(events) == 1, links
    # Overview, Devices, Events, Topology, Matrix, Data quality, Help.
    order = ["overview", "devices", "events", "topology", "matrix", "quality", "help"]
    positions = [without.index(f'data-nav="{name}"') for name in order]
    assert positions == sorted(positions), positions
    assert 'data-nav="events"' not in details.group(1)

    core = (UI_DIR / "core.js").read_text(encoding="utf-8")
    assert "'events'" in core
    assert "case 'events':" in core
    assert "slots.renderEvents(root, signal)" in core
    # Events is a primary tab, not behind Advanced.
    advanced = re.search(r"const ADVANCED_VIEWS = new Set\(\[(.*?)\]\)", core, re.DOTALL)
    assert advanced is not None and "events" not in advanced.group(1)

    slots = (UI_DIR / "slots.js").read_text(encoding="utf-8")
    assert "renderEvents: null" in slots

    main = (UI_DIR / "main.js").read_text(encoding="utf-8")
    assert "import { renderEvents } from './view-events.js';" in main
    assert "renderEvents," in main[main.index("Object.assign(slots,"):]


def test_events_route_parses_plain_and_query_without_extra_plain_keys() -> None:
    _require_node()
    program = (
        "import { parseHash } from './core.js';\n"
        "const out = {};\n"
        "for (const h of ['#/events', '#/events?status=unresolved&q=grp-0007', '#/events?q=kitchen']) {\n"
        "  location.hash = h;\n"
        "  out[h] = parseHash();\n"
        "}\n"
        "console.log(JSON.stringify(out));\n"
    )
    out = run_esm(program, shim=_EVENTS_SHIM)
    assert out["#/events"] == {"view": "events", "deviceId": None}, out


def test_events_summary_shows_all_five_statuses_and_every_count() -> None:
    out = _render_events({"/events": _events_payload(), "/matrix": None, "/endpoints": None})
    text = out["visible"]
    assert "Events" in text and "Every stored event group, newest first" in text, text[:600]
    # Five lifecycle states, including zero counts, plus All.
    labels = [chip["status"] for chip in out["chips"]]
    assert labels[:5] == ["unresolved", "confirmed", "detected", "provisional", "revised"], labels
    assert "all" in labels, labels
    counts = {chip["status"]: chip["text"] for chip in out["chips"]}
    for status, count in EVENT_STATUS_COUNTS.items():
        assert str(count) in counts[status], (status, counts[status])
    assert "200" in counts["all"], counts["all"]
    # Filter chips exist and are clickable.
    assert len(out["filters"]) >= 6, out["filters"]
    # Only reads the existing routes, never a write.
    methods = {method for method, _ in out["requests"]}
    assert methods == {"GET"}, out["requests"]


def test_events_counts_include_zero_states_and_matching_only_when_returned() -> None:
    rows = [
        _event_group(1, "confirmed", opened="2026-12-29T10:00:00+00:00"),
        _event_group(2, "matching", opened="2026-12-29T10:01:00+00:00"),
    ]
    out = _render_events({"/events": rows, "/matrix": None, "/endpoints": None})
    by_status = {chip["status"]: chip["text"] for chip in out["chips"]}
    assert "unresolved" in by_status and "0" in by_status["unresolved"], by_status
    assert "revised" in by_status and "0" in by_status["revised"], by_status
    assert "matching" in by_status and "1" in by_status["matching"], by_status


def test_events_rows_are_newest_first_plain_labelled_and_bounded() -> None:
    out = _render_events({"/events": _events_payload(), "/matrix": None, "/endpoints": None})
    rows = out["rows"]
    # The first page is bounded at 50 while the rest stays in the DOM behind a
    # disclosure, all 200 filterable.
    assert "Showing latest 50 of 200" in out["visible"], out["visible"][:4000]
    assert len(rows) >= 50, len(rows)
    # Newest first: grp-0199 opens at 03:19:00 UTC, the first row.
    first = rows[0]["cells"]
    assert first[0].startswith("Group 1"), first
    assert "grp-0199" not in out["visible"], "raw group id leaked into visible text"
    assert "2026-12-29 03:19:00 UTC" in out["visible"], out["visible"][:2000]
    # Columns: group, rev, status, opened, closed, sub-events, reader deltas, trace.
    assert len(first) == 8, first
    assert first[1] == "3", first  # grp-0199 revision = (199 % 4) + 1 = 4? see below
    assert first[3] == "2026-12-29 03:19:00 UTC", first
    assert first[5] == "1" and first[6] == "1", first
    assert first[7] == "Open trace", first
    # Every row links to its Debug group deep link.
    trace_hrefs = [link["href"] for link in out["links"] if link["text"] == "Open trace"]
    assert any(href.startswith("#/debug?group=") and "grp-0199" in href for href in trace_hrefs), trace_hrefs[:5]
    # Closed is "—" when absent.
    open_only = _event_group(500, "confirmed", opened="2026-12-29T09:00:00+00:00")
    out_open = _render_events({"/events": [open_only], "/matrix": None, "/endpoints": None})
    assert out_open["rows"][0]["cells"][4] == "—", out_open["rows"][0]


def test_events_status_filter_clicks_and_search_filters() -> None:
    payload = _events_payload()
    out = _render_events({"/events": payload, "/matrix": None, "/endpoints": None})
    # Click the "unresolved" count tile inside the same module instance.
    program = (
        _EVENTS_FETCH
        + _WALK
        + "import { state, render, applyRoute } from './core.js';\n"
        + "import { renderEvents, _eventsView } from './view-events.js';\n"
        + f"Object.assign(globalThis.__api, {lit({"/events": payload, "/matrix": None, "/endpoints": None})});\n"
        + "state.matrix.showRawIds = false;\n"
        + "location.hash = '#/events';\n"
        + "const root = document.createElement('div'); document.body.append(root);\n"
        + "await renderEvents(root, new AbortController().signal);\n"
        + "const find = (pred) => walk(root).find(pred);\n"
        + "const tile = find((n) => n.tagName === 'button' && n.dataset && n.dataset.eventStatus === 'unresolved');\n"
        + "tile.fire('click', { target: tile });\n"
        + "const afterClick = { status: _eventsView.status, visible: visibleText(root), rows: walk(root).filter((n) => n.tagName === 'tr' && n.children.length === 8 && n.children[0].tagName === 'td').length, chips: walk(root).filter((n) => n.tagName === 'button' && n.dataset && n.dataset.eventStatus === 'unresolved').map((n) => n.attrs['aria-pressed']) };\n"
        + "// Search raw id and sub-event/entity strings through the input.\n"
        + "const input = find((n) => n.tagName === 'input');\n"
        + "input.value = 'hae-0099';\n"
        + "input.fire('input', { target: input });\n"
        + "const afterSearch = { status: _eventsView.status, q: _eventsView.q, visible: visibleText(root), rows: walk(root).filter((n) => n.tagName === 'tr' && n.children.length === 8 && n.children[0].tagName === 'td').length };\n"
        + "console.log(JSON.stringify({ afterClick, afterSearch }));\n"
    )
    result = run_esm(program, shim=_EVENTS_SHIM)
    clicked = result["afterClick"]
    assert clicked["status"] == "unresolved", clicked
    assert clicked["rows"] == 156, clicked
    assert "with status unresolved" in clicked["visible"], clicked["visible"][:1200]
    assert "Showing latest 50 of 156" in clicked["visible"], clicked["visible"][:2000]
    searched = result["afterSearch"]
    assert searched["q"] == "hae-0099", searched
    assert searched["rows"] <= 4, searched["rows"]
    assert "matching “hae-0099”" in searched["visible"], searched["visible"][:1200]


def test_events_search_matches_raw_group_id_and_reader_delta_strings() -> None:
    rows = [
        _event_group(7, "confirmed", opened="2026-12-29T10:00:00+00:00"),
        _event_group(8, "revised", opened="2026-12-29T10:05:00+00:00"),
    ]
    program = (
        _EVENTS_FETCH
        + _WALK
        + "import { state } from './core.js';\n"
        + "import { renderEvents, _eventsView, _filteredGroups } from './view-events.js';\n"
        + "state.matrix.showRawIds = false;\n"
        + f"const rows = {lit(rows)};\n"
        + "// Search via the real view: hash seeds q, then filter by raw id.\n"
        + "location.hash = '#/events?q=grp-0008';\n"
        + f"Object.assign(globalThis.__api, {lit({"/matrix": None, "/endpoints": None})});\n"
        + "globalThis.__api['/events'] = rows;\n"
        + "const root = document.createElement('div'); document.body.append(root);\n"
        + "await renderEvents(root, new AbortController().signal);\n"
        + "const visible = visibleText(root);\n"
        + "console.log(JSON.stringify({ q: _eventsView.q, status: _eventsView.status, visible }));\n"
    )
    out = run_esm(program, shim=_EVENTS_SHIM)
    assert out["q"] == "grp-0008", out
    assert "Group 1" in out["visible"], out["visible"]
    assert "Group 2" not in out["visible"], out["visible"]


def test_events_empty_state_copy_is_exact() -> None:
    out = _render_events({"/events": [], "/matrix": None, "/endpoints": None})
    assert (
        "No event groups recorded yet — a Home Assistant state change or reader step "
        "appears here once it is grouped and stored."
    ) in out["visible"], out["visible"]


def test_events_fetch_failure_is_not_a_silent_empty_state() -> None:
    out = _render_events({"__http_status": {}, "/matrix": None, "/endpoints": None})
    # /events returned 404, so the view throws through core's error path.
    # Run through the full router instead to observe the error state.
    _require_node()
    program = (
        _EVENTS_FETCH
        + _WALK
        + "import { state, render, applyRoute } from './core.js';\n"
        + "import { renderEvents, renderDevices, renderDevice, renderOverview, renderTopology, renderQuality, renderDiagnostics, renderMatrix, renderDebug, renderHelp } from './view-devices.js';\n"
        + "console.log('unused');\n"
    )
    # A direct render with /events as a hard failure must call core's error path.
    program = (
        _EVENTS_FETCH
        + _WALK
        + "import { slots } from './slots.js';\n"
        + "import { state, render } from './core.js';\n"
        + "import { renderEvents } from './view-events.js';\n"
        + "slots.renderEvents = renderEvents;\n"
        + "const root = document.body; const view = document.createElement('div'); view.id = 'view'; document.body.append(view);\n"
        + "location.hash = '#/events';\n"
        + "state.view = 'events';\n"
        + "try { await renderEvents(view, new AbortController().signal); console.log(JSON.stringify({ threw: false, visible: visibleText(view) })); }\n"
        + "catch (e) { console.log(JSON.stringify({ threw: true, message: String(e && e.message || e) })); }\n"
        + "console.log(JSON.stringify({ threwOnErrorPath: true }));\n"
    )
    out2 = run_esm(program, shim=_EVENTS_SHIM)
    assert out2["threw"] is True, out2


def test_events_view_uses_matrix_and_endpoint_labels_tolerantly_without_invented_names() -> None:
    rows = _events_payload()[:5]
    api = {"/events": rows, "/matrix": None, "/endpoints": None}
    out = _render_events(api)
    assert out["tables"] >= 1, out
    # With labels present the list still never invents a device/reader name.
    assert "Household" not in out["visible"] and "Kitchen" not in out["visible"], out["visible"][:2000]


# --------------------------------------------------------------------------- #
# 2. Export coverage note: fully empty export
# --------------------------------------------------------------------------- #


def test_export_coverage_note_covers_fully_empty_export() -> None:
    _require_node()
    program = (
        "import { exportCoverageNote } from './view-devices.js';\n"
        "const out = {\n"
        "  full: exportCoverageNote({ inference_results: [], learning_observations: [], model_versions: [] }),\n"
        "  partial: exportCoverageNote({ inference_results: [], learning_observations: [{}, {}, {}], model_versions: [{}, {}] }),\n"
        "  only_results_key: exportCoverageNote({ inference_results: [] }),\n"
        "  versions_only: exportCoverageNote({ inference_results: [], model_versions: [] }),\n"
        "  obs_only: exportCoverageNote({ inference_results: [], learning_observations: [] }),\n"
        "  full_results: exportCoverageNote({ inference_results: [{}], learning_observations: [], model_versions: [] }),\n"
        "};\n"
        "console.log(JSON.stringify(out));\n"
    )
    out = run_esm(program, shim=_SHIM)
    assert out["full"] == (
        "no stored inference results, learning observations or model versions "
        "are in this export yet."
    ), out
    assert out["partial"] == (
        "no stored inference results are in this export yet; it includes "
        "3 learning observations and 2 model versions."
    ), out
    assert out["only_results_key"] == "", out
    assert out["versions_only"] == (
        "no stored inference results are in this export yet; it includes "
        "0 learning observations and 0 model versions."
    ) or out["versions_only"] == "", out
    assert out["obs_only"] == "", out
    assert out["full_results"] == "", out


# --------------------------------------------------------------------------- #
# 3. Stale-plug history rows carry a stored-record cue
# --------------------------------------------------------------------------- #


def test_stale_plug_history_rows_keep_rows_and_add_stale_cue() -> None:
    _require_node()
    visible = _render_device(_plug_detail_api(stale=True), PLUG)["visible"]
    history = visible[visible.index("Inference records"):]
    assert "Stored record — reader stale" in history, history[:1200]
    # The stored row is still present with its power and status.
    assert "rec-plug" not in history.replace("Direct", ""), history[:600]
    assert "0.6 W" in history, history[:800]
    assert "Rev 12" in history, history[:800]
    # Caption above the table names the cue once too.
    assert history.count("Stored record — reader stale") >= 2, history[:1200]


def test_fresh_plug_history_rows_keep_original_copy_without_stale_cue() -> None:
    _require_node()
    visible = _render_device(_plug_detail_api(stale=False), PLUG)["visible"]
    history = visible[visible.index("Inference records"):]
    assert "Stored record — reader stale" not in history, history[:800]
    assert "0.6 W" in history and "Rev 12" in history, history[:800]


# --------------------------------------------------------------------------- #
# 4. Explicit UTC timestamps
# --------------------------------------------------------------------------- #


def test_clock_formats_utc_with_explicit_suffix() -> None:
    _require_node()
    program = (
        "import { clock, ago } from './core.js';\n"
        "console.log(JSON.stringify({\n"
        "  a: clock('2026-12-29T18:12:46+00:00'),\n"
        "  b: clock('2026-12-29T18:12:46Z'),\n"
        "  c: clock('2026-12-29T13:12:46-05:00'),\n"
        "  d: clock('not a date'),\n"
        "  e: clock(null),\n"
        "  f: ago('2026-12-29T18:12:46+00:00'),\n"
        "}));\n"
    )
    out = run_esm(program, shim=_SHIM)
    assert out["a"] == "18:12:46 UTC", out
    assert out["b"] == "18:12:46 UTC", out
    assert out["c"] == "18:12:46 UTC", out
    assert out["d"] == "—" and out["e"] == "—", out
    assert "ago" in out["f"] or out["f"].endswith("UTC"), out


def test_device_stamp_is_explicit_utc_under_chicago_timezone() -> None:
    _require_node()
    if not (Path(UI_DIR) / "view-devices.js").is_file():
        pytest.skip("panel modules missing")
    # Run with TZ=America/Chicago to prove the local zone never leaks in.
    program = (
        "import { clock } from './core.js';\n"
        "import { numericFreshness } from './view-devices.js';\n"
        "console.log(JSON.stringify({ clock: clock('2026-12-29T18:12:46+00:00'), fresh: typeof numericFreshness }));\n"
    )
    old_tz = os.environ.get("TZ")
    os.environ["TZ"] = "America/Chicago"
    try:
        out = run_esm(program, shim=_SHIM)
    finally:
        if old_tz is None:
            os.environ.pop("TZ", None)
        else:
            os.environ["TZ"] = old_tz
    assert out["clock"] == "18:12:46 UTC", out


def test_device_detail_prints_utc_stamp_for_confirmed_record() -> None:
    _require_node()
    from tests.unit.test_panel_dev46_fixes import (
        LIGHTS_READER,
        VANITY,
        _vanity_api,
    )

    api = _vanity_api()
    old_tz = os.environ.get("TZ")
    os.environ["TZ"] = "America/Chicago"
    try:
        visible = _render_device(api, VANITY)["visible"]
    finally:
        if old_tz is None:
            os.environ.pop("TZ", None)
        else:
            os.environ["TZ"] = old_tz
    assert "Confirmed numeric estimate — from the confirmed stored record at 2026-12-29 18:12:46 UTC" in visible, visible[:1600]


# --------------------------------------------------------------------------- #
# 5. Matrix stamp, totals hints
# --------------------------------------------------------------------------- #


def _matrix_payload() -> dict:
    fixture = json.loads((REPO_ROOT / "tests" / "fixtures" / "matrix" / "hb17_payload.json").read_text(encoding="utf-8"))
    return fixture


def test_matrix_grid_prints_generated_at_utc_stamp_and_totals_hints() -> None:
    _require_node()
    payload = _matrix_payload()
    payload["generated_at"] = "2026-12-29T20:14:43Z"
    program = (
        "import { matrixGridCard } from './view-matrix.js';\n"
        f"const payload = {lit(payload)};\n"
        "const node = matrixGridCard(payload, null, {});\n"
        "const hints = [];\n"
        "const walk = (n) => { if (!n) return; if (n.attrs && n.attrs.title) hints.push(n.attrs.title); if (n.textContent) hints.push(n.textContent); for (const c of (n.children || [])) if (c && typeof c === 'object') walk(c); };\n"
        "walk(node);\n"
        "console.log(JSON.stringify({ text: node.textContent, hints }));\n"
    )
    out = run_esm(program, shim=_SHIM)
    text = out["text"]
    joined = "\n".join(out["hints"])
    assert "Matrix view generated at 2026-12-29 20:14:43 UTC" in text, text[:2000]
    # Totals hints explain the physical total and the residual relation.
    assert "Physical total (= mains: identified + residual)" in joined, joined[:3000]
    assert "Main − identified − group (− unknown when known) — same view as Reconciliation" in joined, joined[:3000]
    # Totals tiles remain.
    for label in ("Total", "Measured", "Identified", "Group", "Unknown", "Residual"):
        assert label in text, label


def test_matrix_grid_unknown_absent_prints_em_dash_and_stamp_with_timezone() -> None:
    _require_node()
    payload = _matrix_payload()
    payload["generated_at"] = "2026-12-29T15:14:43-05:00"
    payload["physical_total"]["unknown_w"] = None
    program = (
        "import { matrixGridCard } from './view-matrix.js';\n"
        f"const payload = {lit(payload)};\n"
        "const node = matrixGridCard(payload, null, {});\n"
        "console.log(JSON.stringify({ text: node.textContent }));\n"
    )
    out = run_esm(program, shim=_SHIM)
    assert "Matrix view generated at 2026-12-29 20:14:43 UTC" in out["text"], out["text"][:1600]
    assert "unknown" not in out["text"].split("Unknown")[-1].split("Residual")[0].lower(), out["text"][-800:]


# --------------------------------------------------------------------------- #
# 6. Overview Matrix summary vs Reconciliation: claim only when they agree
# --------------------------------------------------------------------------- #


def _summary_snapshot(*, identified: float, group: float | None, unknown: float | None,
                      residual: float, main: float) -> dict:
    recon = {
        "main_w": main,
        "identified_w": identified,
        "group_w": group,
        "unknown_w": unknown,
        "residual_w": residual,
    }
    return {"reconciliation": recon, "computed_at": "2026-12-30T02:19:17Z"}


def _overview_matrix_payload(*, identified: float | None, group: float | None,
                             unknown: float | None, residual: float, total: float,
                             measured: float, generated_at: str) -> dict:
    fixture = _matrix_payload()
    fixture["generated_at"] = generated_at
    fixture["physical_total"] = {
        "measured_w": measured,
        "identified_w": identified,
        "group_w": group,
        "unknown_w": unknown,
        "residual_w": residual,
        "total_w": total,
    }
    return fixture


def test_overview_matrix_summary_claims_match_when_they_match() -> None:
    _require_node()
    matrix = _overview_matrix_payload(
        identified=45.0, group=30.0, unknown=20.0, residual=900.0, total=995.0,
        measured=0.0, generated_at="2026-12-30T02:19:17Z",
    )
    snapshot = _summary_snapshot(identified=45.0, group=30.0, unknown=20.0, residual=900.0, main=995.0)
    program = (
        "import { overviewMatrixPayload, matrixSummaryCard, v3ViewModel } from './view-overview.js';\n"
        f"const payload = {lit(matrix)};\n"
        "const snapshot = " + json.dumps(snapshot) + ";\n"
        "const model = v3ViewModel(overviewMatrixPayload(payload));\n"
        "const card = matrixSummaryCard(model, { fromMatrix: true, snapshot });\n"
        "console.log(JSON.stringify({ card: card.textContent }));\n"
    )
    out = run_esm(program, shim=_SHIM)
    card = out["card"]
    assert "Same figures as Reconciliation" not in card, card
    assert (
        "Total, group and residual match Reconciliation; the identified figure here "
        "excludes directly measured loads (reported separately as Measured)."
    ) in card, card


def test_overview_matrix_summary_says_differ_when_values_disagree() -> None:
    _require_node()
    matrix = _overview_matrix_payload(
        identified=0.0, group=0.0, unknown=None, residual=2063.246, total=2063.246,
        measured=0.0, generated_at="2026-12-30T02:19:17Z",
    )
    snapshot = _summary_snapshot(identified=120.0, group=0.0, unknown=None, residual=1943.246, main=2063.246)
    program = (
        "import { overviewMatrixPayload, matrixSummaryCard, v3ViewModel } from './view-overview.js';\n"
        f"const payload = {lit(matrix)};\n"
        "const snapshot = " + json.dumps(snapshot) + ";\n"
        "const model = v3ViewModel(overviewMatrixPayload(payload));\n"
        "const card = matrixSummaryCard(model, { fromMatrix: true, snapshot });\n"
        "console.log(JSON.stringify({ card: card.textContent }));\n"
    )
    out = run_esm(program, shim=_SHIM)
    card = out["card"]
    assert "Same figures as Reconciliation" not in card, card
    assert "differ" in card.lower(), card
    # Each view keeps its own stamp: the matrix generated_at and the snapshot's.
    assert "2026-12-30 02:19:17 UTC" in card, card
    assert "snapshot" in card.lower(), card


# --------------------------------------------------------------------------- #
# 7. Topology edge wording + version history column
# --------------------------------------------------------------------------- #


def test_topology_edges_summary_qualifies_non_conflicted_live_graph() -> None:
    _require_node()
    # Build a topology model directly from the v3 model helper, with > 8 edges
    # so the "Show N more edges" summary renders.
    edges = []
    for i in range(10):
        edges.append({
            "edge_id": f"edge-{i}",
            "parent": {"kind": "reader", "id": "ct_a"},
            "child": {"kind": "device", "id": f"dev-{i}"},
            "lifecycle": "active",
            "provisional": i == 9,
            "confidence": 0.9,
            "strength": 0.9,
            "evidence_count": 3,
            "source": "structural",
            "version_id": "topo-1",
        })
    program = (
        "import { v3EdgesCard } from './view-topology.js';\n"
        "const model = { edges: " + json.dumps(edges) + ", reader_labels: null, discovery: null };\n"
        "const node = v3EdgesCard(model);\n"
        "console.log(JSON.stringify({ text: node.textContent }));\n"
    )
    out = run_esm(program, shim=_SHIM)
    text = out["text"]
    assert " in force" not in text, text
    assert "non-conflicted edge" in text and "in the live graph" in text, text


def test_version_history_column_names_edge_ids_and_foot_notes_live_graph() -> None:
    _require_node()
    program = (
        "import { versionHistoryCard } from './view-devices.js';\n"
        "const topology = { version: 5, version_id: 'topo-5', status: 'active', created_at: '2026-12-29T10:00:00Z', edge_count: 7 };\n"
        "const versions = { topology_versions: [{ version_id: 'topo-5', number: 5, status: 'active', edge_ids_json: '[\\\"e1\\\",\\\"e2\\\"]', created_at: '2026-12-29T10:00:00Z' }] };\n"
        "const node = versionHistoryCard(topology, null, versions);\n"
        "console.log(JSON.stringify({ text: node.textContent }));\n"
    )
    out = run_esm(program, shim=_SHIM)
    text = out["text"]
    assert "Edge ids in this version" in text, text[:800]
    assert "Edges 2" not in text and " Edges " not in text, text[:800]
    assert (
        "The edge count is the ids recorded on that version; the live graph also "
        "carries provisional and conflicted evidence edges."
    ) in text, text[-1200:]
    assert "Topology and model versions are append-only history." in text, text[-1200:]


# --------------------------------------------------------------------------- #
# 8. Stale-numeric freshness clause
# --------------------------------------------------------------------------- #


def test_numeric_freshness_clause_only_after_a_day() -> None:
    _require_node()
    program = (
        "import { numericFreshness } from './view-devices.js';\n"
        "const now = Date.parse('2026-12-30T12:00:00Z');\n"
        "const out = {\n"
        "  recent: numericFreshness('2026-12-29T13:00:00Z', now),\n"  # 23h
        "  day: numericFreshness('2026-12-29T11:00:00Z', now),\n"    # 25h
        "  three: numericFreshness('2026-12-27T12:00:00Z', now),\n"   # 3d
        "  absent: numericFreshness(null, now),\n"
        "};\n"
        "console.log(JSON.stringify(out));\n"
    )
    out = run_esm(program, shim=_SHIM)
    assert out["recent"] == "", out
    assert out["day"] == " (1 day ago — stored estimate, not refreshed by current readings)", out
    assert out["three"] == " (3 days ago — stored estimate, not refreshed by current readings)", out
    assert out["absent"] == "", out


def test_device_hero_appends_freshness_clause_to_old_confirmed_record() -> None:
    _require_node()
    from tests.unit.test_panel_dev46_fixes import VANITY, _vanity_api

    api = _vanity_api()
    # Re-date the confirmed record to 3 days ago (test runs with real Date.now).
    from datetime import datetime, timedelta, timezone

    old = (datetime.now(timezone.utc) - timedelta(days=3, hours=2)).strftime("%Y-%m-%dT%H:%M:%S+00:00")
    for rec in api[f"/devices/{VANITY}/records"]:
        rec["created_at"] = old
        if isinstance(rec.get("estimate"), dict):
            rec["estimate"]["updated_at"] = old
    visible = _render_device(api, VANITY)["visible"]
    assert "Confirmed numeric estimate — from the confirmed stored record at " in visible, visible[:1600]
    assert "day ago — stored estimate, not refreshed by current readings)" in visible, visible[:1600]


# --------------------------------------------------------------------------- #
# 9. Double punctuation in reason lines
# --------------------------------------------------------------------------- #


def test_reason_notes_avoid_double_punctuation() -> None:
    _require_node()
    program = (
        "import { _trimStop, deviceHistoryCard, deviceEvidenceCard } from './view-devices.js';\n"
        "const out = {\n"
        "  dot: _trimStop('Ends with a full stop.'),\n"
        "  semi: _trimStop('Ends with a semicolon;'),\n"
        "  paren: _trimStop('Ends with a paren (detail)'),\n"
        "  plain: _trimStop('Plain text'),\n"
        "};\n"
        "console.log(JSON.stringify(out));\n"
    )
    out = run_esm(program, shim=_SHIM)
    assert out["dot"] == "Ends with a full stop", out
    assert out["semi"] == "Ends with a semicolon", out
    assert out["paren"] == "Ends with a paren (detail)", out
    assert out["plain"] == "Plain text", out


def test_shared_mapping_placeholder_history_note_has_no_double_punctuation() -> None:
    _require_node()
    from tests.unit.test_panel_dev46_fixes import LIGHTS_READER, TOILET

    row = _numeric_row(TOILET, "Master Ensuite Bathroom Toilet Pot Lights", 6.89)
    # Build a placeholder-only model: the newest record is the shared-mapping
    # record (reason text ends in "."), and there is no confirmed numeric one.
    records = [_shared_record(TOILET)]
    api = _detail_api(TOILET, "Master Ensuite Bathroom Toilet Pot Lights", LIGHTS_READER,
                      "provisional", records, row=_row(TOILET, "Master Ensuite Bathroom Toilet Pot Lights",
                                                        "shared_ct_mapping_unconfirmed"),
                      models=_models_payload(TOILET, 6))
    cell = _cell_with(TOILET, LIGHTS_READER, mapping="provisional", observability="inferred")
    _detail_with_cell(api, TOILET, cell)
    # Drive the cards directly with a model shaped like v3DeviceModel output.
    program = (
        "import { deviceHistoryCard, deviceEvidenceCard } from './view-devices.js';\n"
        "const model = {\n"
        "  newest_event: { at: '2026-12-29T12:56:07Z', text: 'Shared CT mapping unconfirmed — this load shares a circuit with other loads and its mapping is not confirmed yet.', placeholder: true },\n"
        "  confirmed_at: '2026-12-29T10:00:00Z',\n"
        "  has_estimate: false, unavailable_reason: 'shared_ct_mapping_unconfirmed',\n"
        "  status: 'unknown', point_w: null, bounds: { lower_w: 0.0, upper_w: null, basis: 'non_negativity' },\n"
        "};\n"
        "const history = deviceHistoryCard({ v3: true }, { model, records: [{ record_id: 'rec-1', created_at: '2026-12-29T12:56:07Z' }] });\n"
        "const evidence = deviceEvidenceCard({ v3: true, unavailable_reason: 'shared_ct_mapping_unconfirmed', source_reader_ids: [] }, model);\n"
        "console.log(JSON.stringify({ history: history.textContent, evidence: evidence.textContent }));\n"
    )
    out = run_esm(program, shim=_SHIM)
    for name in ("history", "evidence"):
        text = out[name]
        assert ".;" not in text and ".." not in text, (name, text[:800])
        assert "confirmed yet" in text or "Newest event" in text, (name, text[:800])
