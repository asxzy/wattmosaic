"""dev.61 panel fixes: Round 15 findings (Chloe + Ben).

Failing-first regressions for three findings:

1. Stale-reader next-step precedence: a stale reader plug pages says
   ``What to do: check readers in Topology — a stale reader cannot feed an
   estimate.`` on both the device detail page and the Devices grid card, and
   that stale branch wins over a learned model (``no action needed``).  A fresh
   reader with no model keeps ``wait for learning``; a fresh reader with a
   learned model keeps ``no action needed — ... learned model exists``.
2. Debug records pager disclosure: a group with more than ten interpretation
   records says how many of the total are shown and that the newer revisions
   sit behind ``Show 10 more``; after expanding it says all are shown.  A
   group with ten or fewer records carries no truncation note.
3. Events coverage note placement: the single ``events-coverage-note``
   paragraph renders after the events table (and after the older-groups
   disclosure when present), and stays the last element of the Event groups
   card body when a filter leaves no rows — still rendered once.

Everything executes the real shipped ES modules under node.
"""

from __future__ import annotations

import pytest

from tests.unit.panel_harness import lit, node_path, run_esm
from tests.unit.test_panel_debug import _large_debug_api, _render_dom
from tests.unit.test_panel_dev43_devices import (
    _SHIM,
    _WALK,
    _cell,
    _detail_api,
    _models_payload,
    _render_device,
    _render_devices,
    _row,
)
from tests.unit.test_panel_dev46_fixes import (
    LIVE_STALE,
    PLUG,
    PLUG_READER,
)
from tests.unit.test_panel_events_dev48 import (
    _EVENTS_FETCH,
    _EVENTS_SHIM,
    _events_payload,
)

STALE_STEP = "What to do: check readers in Topology — a stale reader cannot feed an estimate."
LEARNED_STEP = "no action needed — the circuit mapping is confirmed and a learned model exists for this load"


def _require_node() -> None:
    if not node_path():
        pytest.skip("node is not installed; the panel does not need it at runtime")


def _stale_plug_row() -> dict:
    row = _row(PLUG, "Plug (8cca…)", "stale_reader_measurement")
    row["point_w"] = None
    row["status"] = "unknown"
    row["identifiability"] = "insufficient_evidence"
    row["source_reader_ids"] = [PLUG_READER]
    return row


def _stale_plug_api(*, stale: bool = True, models: dict | None = None) -> dict:
    row = _stale_plug_row()
    api = _detail_api(PLUG, "Plug (8cca…)", PLUG_READER, "confirmed", [], row=row,
                      models=models)
    cell = _cell(PLUG, PLUG_READER, "confirmed")
    cell["reader_id"] = PLUG_READER
    cell["power"] = {"measurement_status": "unknown", "estimated_power_w": None}
    api["/matrix"]["cells"] = [cell]
    api["/matrix"]["stale_sources"] = [LIVE_STALE] if stale else []
    api[f"/matrix/rows/{PLUG}"] = [cell]
    # No learned model unless the caller supplies one.
    api["/diagnostics"]["models"]["devices"] = {}
    api["/diagnostics"]["models"]["subjects"] = []
    if models is not None:
        api["/diagnostics"]["models"]["devices"] = {PLUG: {"version": 7, "sample_count": 5}}
        api["/diagnostics"]["models"]["subjects"] = [PLUG]
    return api


# --------------------------------------------------------------------------- #
# 1. Stale-reader next-step precedence
# --------------------------------------------------------------------------- #


def test_stale_plug_detail_page_points_to_topology_not_learning() -> None:
    _require_node()
    visible = _render_device(_stale_plug_api(), PLUG)["visible"]
    assert STALE_STEP in visible, visible[:2500]
    assert "wait for learning" not in visible, visible[:2500]
    assert "Stale reader" in visible, visible[:2500]
    assert "Reader stale — missing_sample" in visible, visible[:2500]


def test_stale_plug_devices_grid_card_points_to_topology_not_learning() -> None:
    _require_node()
    card = _render_devices(_stale_plug_api())["cards"][PLUG]
    assert STALE_STEP in card, card
    assert "wait for learning" not in card, card
    assert "Stale reader" in card, card
    assert "Reader stale — missing_sample" in card, card


def test_stale_branch_wins_over_learned_model() -> None:
    _require_node()
    program = (
        "import { absentNextStep } from './reasons.js';\n"
        "const step = absentNextStep({ stale: true, has_model: true, "
        "mapping_status: 'confirmed', identifiability: 'insufficient_evidence' });\n"
        "console.log(JSON.stringify({ step }));\n"
    )
    out = run_esm(program, shim=_SHIM)
    assert out["step"]["text"] == STALE_STEP, out
    assert out["step"]["href"] == "#/topology", out
    # The stale branch also wins on the device page when a learned model exists.
    visible = _render_device(_stale_plug_api(models=_models_payload(PLUG, 7)), PLUG)["visible"]
    assert STALE_STEP in visible, visible[:2500]
    assert LEARNED_STEP not in visible, visible[:2500]


def test_fresh_reader_keeps_wait_for_learning_or_learned_no_action() -> None:
    _require_node()
    fresh = _render_device(_stale_plug_api(stale=False), PLUG)["visible"]
    assert "wait for learning" in fresh, fresh[:2500]
    assert STALE_STEP not in fresh, fresh[:2500]
    # Fresh reader + learned model keeps the dev.60 no-action step.
    row = _row("dev_theater", "Basement Theater Pot Lights", "")
    row["unavailable_reason"] = None
    row["point_w"] = None
    row["status"] = "unknown"
    row["identifiability"] = "insufficient_evidence"
    row["source_reader_ids"] = []
    api = _detail_api("dev_theater", "Basement Theater Pot Lights", "r1", "confirmed", [],
                      row=row, models=_models_payload("dev_theater", 5))
    card = _render_devices(api)["cards"]["dev_theater"]
    detail = _render_device(api, "dev_theater")["visible"]
    assert LEARNED_STEP in card, card
    assert LEARNED_STEP in detail, detail[:2500]
    assert "wait for learning" not in detail, detail[:2500]


# --------------------------------------------------------------------------- #
# 2. Debug records pager disclosure
# --------------------------------------------------------------------------- #


def test_debug_records_pager_discloses_truncation_and_updates_on_expand() -> None:
    _require_node()
    result = _render_dom(_large_debug_api(records=12))
    before = result["before"]["recordText"]
    assert "Showing the oldest 10 of 12 interpretation records" in before, before[:1000]
    assert "2 newer revisions are behind Show 10 more" in before, before[:1000]
    after = result["after"]["recordText"]
    assert "Showing all 12 interpretation records" in after, after[:1000]
    assert "behind Show 10 more" not in after, after[:1000]
    # Expanding shows the previously hidden newest revisions.
    assert "Revision 11" in after and "Revision 12" in after, after[:1500]


def test_debug_records_pager_has_no_truncation_note_when_ten_or_fewer() -> None:
    _require_node()
    result = _render_dom(_large_debug_api(records=4))
    text = result["before"]["recordText"]
    assert "Showing the oldest" not in text, text[:1000]
    assert "newer revisions are behind" not in text, text[:1000]
    assert "behind Show 10 more" not in text, text[:1000]


# --------------------------------------------------------------------------- #
# 3. Events coverage note renders under the table
# --------------------------------------------------------------------------- #


_EVENTS_ORDER_PROGRAM = (
    _EVENTS_FETCH
    + _WALK
    + "import { state } from './core.js';\n"
    + "import { renderEvents } from './view-events.js';\n"
    + f"Object.assign(globalThis.__api, {lit({'/events': _events_payload(), '/matrix': None, '/endpoints': None})});\n"
    + "state.matrix.showRawIds = false;\n"
    + "location.hash = globalThis.__hash || '#/events';\n"
    + "const root = document.createElement('div'); root.id = 'view'; document.body.append(root);\n"
    + "await renderEvents(root, new AbortController().signal);\n"
    + "const nodes = walk(root);\n"
    + "const notes = nodes.filter((n) => hasClass(n, 'events-coverage-note'));\n"
    + "const tables = nodes.filter((n) => n.tagName === 'table' && hasClass(n, 'events-table'));\n"
    + "const older = nodes.filter((n) => n.tagName === 'details' && hasClass(n, 'events-older'));\n"
    + "const cardNode = nodes.find((n) => n.tagName === 'section' && hasClass(n, 'card') "
    + "&& (n.children || []).some((c) => c.tagName === 'div' && hasClass(c, 'card-head') "
    + "&& (c.children || []).some((h) => h.tagName === 'h2' && h.textContent === 'Event groups')));\n"
    + "const cardBody = cardNode ? (cardNode.children || []).find((c) => hasClass(c, 'card-body')) : null;\n"
    + "console.log(JSON.stringify({\n"
    + "  visible: visibleText(root),\n"
    + "  noteCount: notes.length,\n"
    + "  noteText: notes.length ? notes[0].textContent : '',\n"
    + "  noteIndex: notes.length ? nodes.indexOf(notes[0]) : -1,\n"
    + "  lastTableIndex: tables.length ? nodes.indexOf(tables[tables.length - 1]) : -1,\n"
    + "  olderIndex: older.length ? nodes.indexOf(older[older.length - 1]) : -1,\n"
    + "  lastBodyChildClass: cardBody && cardBody.children.length "
    + "? String(cardBody.children[cardBody.children.length - 1].className || '') : '',\n"
    + "  requests: __requests.slice(),\n"
    + "}));\n"
)

EVENTS_NOTE_TEXT = (
    "Each row shows the stored list status at the time the list was read; "
    "open the trace to see the newest detail status, which can differ for a "
    "group that closed after the list was taken."
)


def test_events_coverage_note_renders_after_the_table_and_older_groups() -> None:
    _require_node()
    out = run_esm(_EVENTS_ORDER_PROGRAM, shim=_EVENTS_SHIM)
    assert out["noteCount"] == 1, out["noteCount"]
    assert out["noteText"] == EVENTS_NOTE_TEXT, out["noteText"]
    assert out["lastTableIndex"] >= 0, out
    assert out["noteIndex"] > out["lastTableIndex"], out
    assert out["olderIndex"] >= 0, out
    assert out["noteIndex"] > out["olderIndex"], out
    assert out["lastBodyChildClass"].split().count("events-coverage-note") == 1, out
    assert out["visible"].count(EVENTS_NOTE_TEXT) == 1, out["visible"][:2000]
    assert not any("events/" in str(path) for _, path in out["requests"] if "/events/" in str(path)), out["requests"]


def test_events_coverage_note_stays_visible_once_when_filter_matches_no_rows() -> None:
    _require_node()
    program = _EVENTS_ORDER_PROGRAM.replace(
        "location.hash = globalThis.__hash || '#/events';",
        "location.hash = '#/events?q=zzz-no-such-group';",
    )
    out = run_esm(program, shim=_EVENTS_SHIM)
    assert out["noteCount"] == 1, out["noteCount"]
    assert out["noteText"] == EVENTS_NOTE_TEXT, out["noteText"]
    assert out["visible"].count(EVENTS_NOTE_TEXT) == 1, out["visible"][:2000]
    assert "No event groups match this filter" in out["visible"], out["visible"][:2000]
    assert out["lastBodyChildClass"].split().count("events-coverage-note") == 1, out
    assert not any(path.startswith("/events/") for _, path in out["requests"]), out["requests"]
