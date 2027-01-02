"""dev.73 item 480: cell drill reason footer uses the published total.

The engine caps the published ``contradictions`` list at 200 entries and
reports the full count in ``contradictions_total``; there is no
``uncertainty_reasons_total`` field (the reasons list is never truncated).
The panel's cell drill footer counted only the capped list length, so the
strip cell printed "… and 199 more (4 uncertainty reasons and 200
contradictions published in total)" while the detail JSON said 377.  The
entries are plain ``confirmed → unknown at <time>`` mapping-history
transitions and the footer now names them so.

These failing-first pins execute the real shipped ES modules under node.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from tests.unit.panel_harness import EVENT_DOM_SHIM, lit, node_path, run_esm

REPO_ROOT = Path(__file__).resolve().parents[2]

REASON_LIMIT = 5

REASONS_4 = [
    "mapping status is unknown",
    "identifiability is insufficient_evidence",
    "no point estimate (absent, not zero)",
    "no justified bounds",
]

REASONS_7 = REASONS_4 + [
    "mapping status is provisional",
    "no recent confirming observation",
    "reader residual is uninformed",
]


def _require_node() -> None:
    if not node_path():
        pytest.skip("node is not installed; the panel does not need it at runtime")


_HIDDEN_PATCH = r"""
if (!('hidden' in Node.prototype)) {
  Object.defineProperty(Node.prototype, 'hidden', {
    get() { return this._hidden === true; },
    set(v) { this._hidden = Boolean(v); },
    configurable: true,
  });
}
"""

_WALK = r"""
const walk = (n, out = []) => { if (!n || !(n instanceof Node)) return out; out.push(n); for (const c of n.children || []) if (c instanceof Node) walk(c, out); return out; };
const hasClass = (n, cls) => String((n && n.className) || '').split(/\s+/).includes(cls);
const hiddenOf = (n) => Boolean(n && (n.hidden === true || (n.attrs && n.attrs.hidden !== undefined)));
const visibleText = (root) => {
  const parts = [];
  const rec = (n) => {
    if (!(n instanceof Node)) return;
    if (hiddenOf(n)) return;
    if (n._text) parts.push(String(n._text));
    for (const c of n.children || []) { if (c instanceof Node) rec(c); else parts.push(String(c)); }
  };
  rec(root);
  return parts.join(' ').replace(/\s+/g, ' ').trim();
};
"""


def _contradiction(i: int) -> dict:
    day = 2 + (i // 1440)
    minute = i % 1440
    return {
        "at": f"2027-01-{day:02d}T{minute // 60:02d}:{minute % 60:02d}:07.123456+00:00",
        "from": "confirmed",
        "to": "unknown",
    }


def _cell(*, estimated: bool = False) -> dict:
    return {
        "row_kind": "device",
        "row_id": "dev_auto_upstairs_hallway_upstairs_hallway_strip_light",
        "reader_id": "refoss_main_panel_lights_ct2",
        "mapping": {"observability": "inferred", "relation_type": "shared_leg",
                    "mapping_status": "provisional"},
        "power": {
            "measurement_status": "estimated" if estimated else "unknown",
            "estimated_power_w": 4.2 if estimated else None,
        },
        "identifiability": "identifiable" if estimated else "insufficient_evidence",
        "group_id": None,
        "event_association": {"matched_event_count": 0, "confirmed_match_count": 0,
                              "provisional_match_count": 0},
        "confidence": {},
        "provenance": {},
    }


def _detail(
    contradictions: list[dict],
    reasons: list[str],
    *,
    total: object = "__absent__",
    reasons_total: object = "__absent__",
) -> dict:
    cell = _cell()
    detail: dict = {
        "cell": cell,
        "mapping_history": [cell],
        "event_groups": [],
        "evidence_refs": [],
        "confidence_components": {},
        "uncertainty_reasons": reasons,
        "contradictions": contradictions,
    }
    if total != "__absent__":
        detail["contradictions_total"] = total
    if reasons_total != "__absent__":
        detail["uncertainty_reasons_total"] = reasons_total
    return detail


def _rendered(contradictions, reasons, *, total="__absent__", reasons_total="__absent__",
              estimated=True, raw_total_expr: str | None = None) -> dict:
    """Render the real matrixCellDrill and return visible text / rows / footer."""
    _require_node()
    cell = _cell(estimated=estimated)
    detail = _detail(contradictions, reasons, total=total, reasons_total=reasons_total)
    payload = {"columns": [], "rows": [], "cells": [cell], "versions": {},
               "reader_totals": {}, "physical_total": {}, "stale_sources": []}
    if raw_total_expr is not None:
        # Replace the serialised total with a raw JS expression (NaN, Infinity…).
        detail.pop("contradictions_total", None)
        detail_js = (f"(() => {{ const d = {lit(detail)}; "
                     f"d.contradictions_total = {raw_total_expr}; return d; }})()")
    else:
        detail_js = lit(detail)
    program = (
        _WALK
        + "import { state } from './core.js';\n"
        + "import { matrixCellDrill } from './matrix-drill.js';\n"
        + f"const cell = {lit(cell)};\n"
        + f"const payload = {lit(payload)};\n"
        + f"const detail = {detail_js};\n"
        + "state.matrix.showRawIds = false;\n"
        + "const node = matrixCellDrill(cell, payload, { devices: [], snapshot: null, detail, payload, cell });\n"
        + "const lists = walk(node).filter((n) => n.tagName === 'ul' && hasClass(n, 'matrix-reasons'));\n"
        + "const items = lists.flatMap((ul) => walk(ul).filter((n) => n.tagName === 'li').map((n) => n.textContent));\n"
        + "const footers = walk(node).filter((n) => hasClass(n, 'matrix-reasons-more')).map((n) => n.textContent);\n"
        + "console.log(JSON.stringify({ text: node.textContent, visible: visibleText(node), "
        + "items, footers, html: node.textContent }));\n"
    )
    return run_esm(program, shim=EVENT_DOM_SHIM + _HIDDEN_PATCH)


# --------------------------------------------------------------------------- #
# 1. Truncated detail: footer reports the published total (377), not list len.
# --------------------------------------------------------------------------- #


def test_truncated_strip_cell_footer_reports_377_mapping_history_transitions() -> None:
    out = _rendered([_contradiction(i) for i in range(200)], REASONS_4,
                    total=377, reasons_total=4)
    footer = out["footers"][0]
    assert "377 mapping-history transitions" in footer, footer
    assert "4 uncertainty reasons" in footer, footer
    assert "200 contradictions published" not in out["visible"], out["visible"][-600:]
    assert "200 mapping-history transitions" not in out["visible"], out["visible"][-600:]
    # Shown list and hidden count stay at REASON_LIMIT / 199.
    assert len(out["items"]) == REASON_LIMIT, out["items"]
    assert "… and 199 more" in footer, footer
    assert (
        "… and 199 more (4 uncertainty reasons and 377 mapping-history "
        "transitions published in total)."
    ) in footer, footer


def test_truncated_detail_also_holds_on_no_device_estimate_branch() -> None:
    out = _rendered([_contradiction(i) for i in range(200)], REASONS_4,
                    total=377, reasons_total=4, estimated=False)
    footer = out["footers"][0]
    assert "4 uncertainty reasons and 377 mapping-history transitions published in total" in footer, footer
    assert len(out["items"]) == REASON_LIMIT, out["items"]
    assert "200 contradictions" not in out["visible"], out["visible"][-600:]


# --------------------------------------------------------------------------- #
# 2. Untruncated legacy detail without contradictions_total: list-length fallback.
# --------------------------------------------------------------------------- #


def test_untruncated_detail_without_total_keeps_list_length_fallback() -> None:
    out = _rendered([_contradiction(i) for i in range(6)], REASONS_4, total="__absent__")
    footer = out["footers"][0]
    assert (
        "… and 5 more (4 uncertainty reasons and 6 mapping-history "
        "transitions published in total)."
    ) in footer, footer
    assert len(out["items"]) == REASON_LIMIT, out["items"]
    assert "contradictions published" not in out["visible"], out["visible"][-600:]


# --------------------------------------------------------------------------- #
# 3. contradictions_total: 0 with empty list: no crash, no footer when nothing hidden.
# --------------------------------------------------------------------------- #


def test_zero_total_empty_list_no_footer_when_nothing_hidden() -> None:
    out = _rendered([], REASONS_4, total=0, reasons_total=4)
    assert out["footers"] == [], out["footers"]
    assert len(out["items"]) == 4, out["items"]
    assert "mapping-history transitions published" not in out["visible"], out["visible"][-400:]


def test_zero_total_keeps_zero_contradictions_wording_when_footer_shown() -> None:
    out = _rendered([], REASONS_7, total=0, reasons_total=7)
    footer = out["footers"][0]
    assert (
        "… and 2 more (7 uncertainty reasons and 0 contradictions published in total)."
    ) in footer, footer
    assert "mapping-history transition" not in footer, footer


# --------------------------------------------------------------------------- #
# 4. Reason/contradiction counts both report their own totals.
# --------------------------------------------------------------------------- #


def test_four_reasons_and_200_of_377_footer() -> None:
    out = _rendered([_contradiction(i) for i in range(200)], REASONS_4, total=377)
    footer = out["footers"][0]
    assert "4 uncertainty reasons and 377 mapping-history transitions" in footer, footer


def test_seven_reasons_and_6_of_206_footer() -> None:
    out = _rendered([_contradiction(i) for i in range(6)], REASONS_7, total=206)
    footer = out["footers"][0]
    assert (
        "… and 8 more (7 uncertainty reasons and 206 mapping-history "
        "transitions published in total)."
    ) in footer, footer


# --------------------------------------------------------------------------- #
# 5. Boundary: total equal to list length vs larger; invalid totals fall back.
# --------------------------------------------------------------------------- #


def test_total_equal_to_list_length_matches_larger_total_wording() -> None:
    out = _rendered([_contradiction(i) for i in range(6)], REASONS_4, total=6)
    footer = out["footers"][0]
    assert "… and 5 more" in footer, footer
    assert "(4 uncertainty reasons and 6 mapping-history transitions published in total)" in footer, footer


@pytest.mark.parametrize(
    "raw_expr",
    ["null", "-1", "3.5", "\"377\"", "NaN", "Infinity", "undefined"],
)
def test_invalid_contradictions_total_falls_back_to_list_length(raw_expr: str) -> None:
    out = _rendered([_contradiction(i) for i in range(6)], REASONS_4,
                    raw_total_expr=raw_expr)
    footer = out["footers"][0]
    assert "(4 uncertainty reasons and 6 mapping-history transitions published in total)" in footer, footer
    assert "NaN" not in out["text"], out["text"][-600:]
    assert "undefined" not in out["text"], out["text"][-600:]


def test_null_total_field_falls_back_to_list_length() -> None:
    out = _rendered([_contradiction(i) for i in range(6)], REASONS_4, total=None)
    footer = out["footers"][0]
    assert "(4 uncertainty reasons and 6 mapping-history transitions published in total)" in footer, footer


# --------------------------------------------------------------------------- #
# 6. Singular / plural wording.
# --------------------------------------------------------------------------- #


def test_singular_one_mapping_history_transition() -> None:
    out = _rendered([_contradiction(0)], REASONS_4 + ["fifth reason"], total=1)
    footer = out["footers"][0]
    assert (
        "… and 1 more (5 uncertainty reasons and 1 mapping-history transition "
        "published in total)."
    ) in footer, footer
    assert "1 mapping-history transitions" not in out["visible"], out["visible"][-400:]


def test_plural_377_mapping_history_transitions() -> None:
    out = _rendered([_contradiction(i) for i in range(200)], REASONS_4, total=377)
    footer = out["footers"][0]
    assert "377 mapping-history transitions" in footer, footer


# --------------------------------------------------------------------------- #
# 7. Full drill render is clean: no NaN/undefined and one numbered list.
# --------------------------------------------------------------------------- #


def test_full_truncated_drill_render_has_no_nan_or_undefined() -> None:
    out = _rendered([_contradiction(i) for i in range(200)], REASONS_4,
                    total=377, reasons_total=4)
    text = out["text"]
    assert "Reasons for uncertainty / contradictions" in text, text[-800:]
    assert "377 mapping-history transitions" in text, text[-600:]
    assert "NaN" not in text, text[-800:]
    assert "undefined" not in text, text[-800:]
    # The numbered/list rows are the plain mapping-history transitions.
    assert out["items"][0].startswith("mapping status is unknown"), out["items"][0]
    assert "confirmed → unknown at " in out["items"][4], out["items"][4]


# --------------------------------------------------------------------------- #
# 8. Real dev.72 cell-detail payload (optional: only when the ignored raw file
#    is present on this machine).
# --------------------------------------------------------------------------- #


def test_real_dev72_strip_cell_detail_renders_377() -> None:
    raw_dir = Path(os.environ.get(
        "WM_UI_LIVE_DEV72_DIR",
        str(REPO_ROOT / "data" / "raw" / "ui-live-dev72-2027-01-02"),
    ))
    path = (raw_dir / "api" / "detail" /
            "matrix_cell__dev_auto_upstairs_hallway_upstairs_hallway_strip_light__refoss_main_panel_lights_ct2.json")
    if not path.exists():
        pytest.skip(f"dev.72 live detail fixture not present at {path}")
    import json

    detail = json.loads(path.read_text(encoding="utf-8"))
    assert detail.get("contradictions_total") == 377, detail.get("contradictions_total")
    out = _rendered(detail["contradictions"], detail["uncertainty_reasons"],
                    total=377, reasons_total=detail.get("mapping_history_total"))
    footer = out["footers"][0]
    assert "4 uncertainty reasons and 377 mapping-history transitions published in total" in footer, footer
    assert "NaN" not in out["text"] and "undefined" not in out["text"], out["text"][-800:]
