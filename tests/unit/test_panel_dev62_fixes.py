"""dev.62 panel fixes: Round 16 findings (Amara + Ben + Chloe + Dev).

Failing-first regressions for two findings:

1. Stale-reader next step outranks the shared-mapping branch: a load whose
   only matrix cell sits on a stale reader says
   ``What to do: check readers in Topology — a stale reader cannot feed an
   estimate.`` on both the device detail page and the Devices grid card, even
   when its ``unavailable_reason`` is ``shared_ct_mapping_unconfirmed`` with a
   provisional mapping.  A non-stale row with the same shared-mapping facts
   keeps the shared-mapping step; a scene or an unplaced stale load keeps its
   own step.
2. Debug records pager disclosure node: a group with ten or fewer records
   renders no empty ``.debug-records-count`` paragraph; a group with more than
   ten records still shows the disclosure text and switches to "Showing all"
   after ``Show 10 more``.

Everything executes the real shipped ES modules under node.
"""

from __future__ import annotations

import pytest

from tests.unit.panel_harness import EVENT_DOM_SHIM, lit, node_path, run_esm
from tests.unit.test_panel_debug import _FETCH_STUB, _large_debug_api
from tests.unit.test_panel_dev43_devices import (
    _SHIM,
    _cell,
    _detail_api,
    _render_device,
    _render_devices,
    _row,
)
from tests.unit.test_panel_dev46_fixes import (
    LIVE_STALE,
    PLUG,
    PLUG_READER,
)

STALE_STEP = "What to do: check readers in Topology — a stale reader cannot feed an estimate."
SHARED_STEP = (
    "What to do: this load shares a circuit with other loads and its mapping is "
    "not confirmed yet"
)
SHARED_FRAGMENT = "shares a circuit with other loads"


def _require_node() -> None:
    if not node_path():
        pytest.skip("node is not installed; the panel does not need it at runtime")


def _shared_stale_row() -> dict:
    row = _row(PLUG, "Plug (8cca…)", "shared_ct_mapping_unconfirmed")
    row["point_w"] = None
    row["status"] = "unknown"
    row["identifiability"] = "insufficient_evidence"
    row["mapping_status"] = "provisional"
    row["source_reader_ids"] = [PLUG_READER]
    return row


def _shared_stale_api(*, stale: bool = True, scene: bool = False) -> dict:
    row = _shared_stale_row()
    if scene:
        row["is_scene_estimate"] = True
    api = _detail_api(PLUG, "Plug (8cca…)", PLUG_READER, "provisional", [], row=row)
    cell = _cell(PLUG, PLUG_READER, "provisional")
    cell["reader_id"] = PLUG_READER
    cell["power"] = {"measurement_status": "unknown", "estimated_power_w": None}
    api["/matrix"]["cells"] = [cell]
    api["/matrix"]["stale_sources"] = [LIVE_STALE] if stale else []
    api[f"/matrix/rows/{PLUG}"] = [cell]
    api["/diagnostics"]["models"]["devices"] = {}
    api["/diagnostics"]["models"]["subjects"] = []
    return api


# --------------------------------------------------------------------------- #
# 1. Stale-reader next step outranks the shared-mapping branch
# --------------------------------------------------------------------------- #


def test_absent_next_step_stale_beats_shared_mapping_blocker() -> None:
    _require_node()
    program = (
        "import { absentNextStep } from './reasons.js';\n"
        "const step = absentNextStep({ unavailable_reason: 'shared_ct_mapping_unconfirmed', "
        "mapping_status: 'provisional', identifiability: 'insufficient_evidence', "
        "stale: true, stale_reason: 'missing_sample (no sample in window)' });\n"
        "console.log(JSON.stringify({ step }));\n"
    )
    out = run_esm(program, shim=_SHIM)
    assert out["step"]["text"] == STALE_STEP, out
    assert out["step"]["href"] == "#/topology", out
    assert out["step"]["linkText"] == "Topology", out
    assert "shares a circuit" not in out["step"]["text"], out


def test_stale_shared_mapping_device_page_points_to_readers_not_shared_mapping() -> None:
    _require_node()
    visible = _render_device(_shared_stale_api(), PLUG)["visible"]
    assert STALE_STEP in visible, visible[:3000]
    # The next step is the stale-reader step, not the shared-mapping one; the
    # engine's own reason label stays visible elsewhere as a secondary hint.
    assert "What to do: this load shares a circuit with other loads" not in visible, visible[:3000]
    assert "Stale reader" in visible, visible[:3000]
    assert "Reader stale — missing_sample" in visible, visible[:3000]


def test_stale_shared_mapping_devices_grid_card_points_to_readers() -> None:
    _require_node()
    card = _render_devices(_shared_stale_api())["cards"][PLUG]
    assert STALE_STEP in card, card
    assert SHARED_FRAGMENT not in card, card
    assert "Stale reader" in card, card
    assert "Reader stale — missing_sample" in card, card


def test_non_stale_shared_mapping_keeps_shared_mapping_step() -> None:
    _require_node()
    api = _shared_stale_api(stale=False)
    visible = _render_device(api, PLUG)["visible"]
    assert SHARED_STEP in visible, visible[:3000]
    assert STALE_STEP not in visible, visible[:3000]
    card = _render_devices(api)["cards"][PLUG]
    assert SHARED_STEP in card, card
    assert STALE_STEP not in card, card


def test_scene_and_unplaced_steps_still_beat_stale() -> None:
    _require_node()
    program = (
        "import { absentNextStep } from './reasons.js';\n"
        "const scene = absentNextStep({ unavailable_reason: 'shared_ct_mapping_unconfirmed', "
        "is_scene_estimate: true, stale: true, stale_reason: 'missing_sample' });\n"
        "const unplaced = absentNextStep({ unavailable_reason: 'unplaced_no_mapping_edge', "
        "stale: true, stale_reason: 'missing_sample' });\n"
        "console.log(JSON.stringify({ scene, unplaced }));\n"
    )
    out = run_esm(program, shim=_SHIM)
    assert "several loads changed at once in one scene" in out["scene"]["text"], out
    assert out["scene"]["href"] == "#/help", out
    assert "not placed on the active topology yet" in out["unplaced"]["text"], out
    assert out["unplaced"]["href"] == "#/topology", out


# --------------------------------------------------------------------------- #
# 2. Debug records pager: no empty count node for <= 10 records
# --------------------------------------------------------------------------- #


_DOM_PROBE = (
    "import { renderDebug } from './view-debug.js';\n"
    "globalThis.__api = API;\n"
    "const root = document.createElement('div');\n"
    "document.body.append(root);\n"
    "const ctl = new AbortController();\n"
    "await renderDebug(root, ctl.signal);\n"
    "const walk = (n, pred, out = []) => {\n"
    "  if (n instanceof Node && pred(n)) out.push(n);\n"
    "  for (const c of n.children || []) walk(c, pred, out);\n"
    "  return out;\n"
    "};\n"
    "const byClass = (cls) => walk(root, (n) => String(n.className || '').split(/\\s+/).includes(cls));\n"
    "const pager = walk(root, (n) => n.dataset && n.dataset.debugPage === 'records')[0] || null;\n"
    "const countNodes = () => walk(root, (n) => String(n.className || '').split(/\\s+/).includes('debug-records-count'));\n"
    "const visibleCount = () => countNodes().filter((n) => n.hidden !== true && String(n.textContent || '').trim() !== '').length;\n"
    "const before = {\n"
    "  countNodes: countNodes().length,\n"
    "  visibleCount: visibleCount(),\n"
    "  countTexts: countNodes().map((n) => String(n.textContent || '')),\n"
    "  recordText: pager ? pager.textContent : '',\n"
    "};\n"
    "const btn = pager ? walk(pager, (n) => n.tagName === 'button' && /^Show \\d+ more$/.test(n.textContent))[0] : null;\n"
    "if (btn) btn.fire('click');\n"
    "const after = {\n"
    "  countNodes: countNodes().length,\n"
    "  visibleCount: visibleCount(),\n"
    "  countTexts: countNodes().map((n) => String(n.textContent || '')),\n"
    "  recordText: pager ? pager.textContent : '',\n"
    "};\n"
    "console.log(JSON.stringify({ before, after }));\n"
)


def _probe_debug(api: dict) -> dict:
    return run_esm(_DOM_PROBE.replace("API", lit(api)), shim=EVENT_DOM_SHIM + _FETCH_STUB)


def test_debug_records_count_node_absent_for_ten_or_fewer_records() -> None:
    _require_node()
    result = _probe_debug(_large_debug_api(records=4))
    assert result["before"]["countNodes"] == 0, result["before"]
    assert result["before"]["visibleCount"] == 0, result["before"]
    # Exactly ten records is still <= DEBUG_PAGE_SIZE: no count node either.
    exact = _probe_debug(_large_debug_api(records=10))
    assert exact["before"]["countNodes"] == 0, exact["before"]
    # Other pagers keep their DOM untouched (no count node there either).
    assert "Showing the oldest" not in result["before"]["recordText"]


def test_debug_records_count_node_present_for_more_than_ten_records() -> None:
    _require_node()
    result = _probe_debug(_large_debug_api(records=12))
    assert result["before"]["visibleCount"] == 1, result["before"]
    assert any(
        "Showing the oldest 10 of 12 interpretation records" in text
        and "2 newer revisions are behind Show 10 more." in text
        for text in result["before"]["countTexts"]
    ), result["before"]["countTexts"]
    assert result["after"]["visibleCount"] == 1, result["after"]
    assert any(
        "Showing all 12 interpretation records." in text
        for text in result["after"]["countTexts"]
    ), result["after"]["countTexts"]
