"""dev.49 panel: Debug revision truth (record revision computed-for vs live).

Failing-first tests for finding 1: the revision a stored interpretation record
was computed FOR is ``record.result.event_group_revision`` (falling back to
``interpretation_revision`` only when that field is absent).  Comparing the
record counter with the live group revision printed a false "projection has not
yet caught up" note on 52 of 200 live groups.  Also a status-differs hint
beside the Stored revisions heading when the newest record's written status is
not the group's current status.

Everything executes the real ``addon/ui/view-debug.js`` under node.
"""

from __future__ import annotations

import pytest

from tests.unit.panel_harness import node_path
from tests.unit.test_panel_dev36_fixes import _event_detail, _render_debug


def _require_node() -> None:
    if not node_path():
        pytest.skip("node is not installed; the panel does not need it at runtime")


def _set_newest(detail: dict, *, interp: int, egr: int | None, status: str) -> None:
    """Make ``detail``'s newest-by-interp record a single known record."""
    rec = _event_detail()["records"][-1]
    rec["interpretation_revision"] = interp
    rec["record_id"] = f"rec-{interp}"
    rec["result"]["status"] = status
    if egr is None:
        rec["result"].pop("event_group_revision", None)
    else:
        rec["result"]["event_group_revision"] = egr
    detail["records"] = [rec]


def test_debug_egr_matches_live_with_higher_interp_counter_has_no_drift() -> None:
    _require_node()
    detail = _event_detail()
    detail["group_revision"] = 3
    detail["latest_group"]["revision"] = 3
    detail["status"] = "confirmed"
    detail["latest_group"]["status"] = "confirmed"
    # The live case: record counter rev 5 was computed for group revision 3.
    _set_newest(detail, interp=5, egr=3, status="confirmed")
    text = _render_debug(detail)["visible"]
    assert "Revisions are immutable; the latest stored record is for the live group revision." in text, text[:2500]
    assert "not yet caught up" not in text, text[:2500]
    assert "No interpretation stored" not in text, text[:2500]
    assert "computed for group revision" not in text, text[:2500]
    assert "a stored record can lag" not in text, text[:2500]


def test_debug_egr_below_live_names_live_revision_in_lag_note() -> None:
    _require_node()
    detail = _event_detail()
    detail["group_revision"] = 5
    detail["latest_group"]["revision"] = 5
    detail["status"] = "provisional"
    detail["latest_group"]["status"] = "provisional"
    _set_newest(detail, interp=5, egr=3, status="provisional")
    text = _render_debug(detail)["visible"]
    assert (
        "No interpretation stored for group revision 5 yet "
        "(latest stored record: revision 5, computed for group revision 3, Provisional)."
    ) in text, text[:2500]
    assert "a stored record can lag the live group revision" in text, text[:2500]


def test_debug_egr_above_live_is_truthful_note_and_drift() -> None:
    _require_node()
    detail = _event_detail()
    detail["group_revision"] = 3
    detail["latest_group"]["revision"] = 3
    detail["status"] = "detected"
    detail["latest_group"]["status"] = "detected"
    _set_newest(detail, interp=4, egr=5, status="provisional")
    text = _render_debug(detail)["visible"]
    assert (
        "The newest stored record was computed for group revision 5 (Provisional) — "
        "the current live group revision is 3."
    ) in text, text[:2500]
    assert "a stored record can lag the live group revision" in text, text[:2500]
    assert "the group projection has not yet caught up" not in text, text[:2500]


def test_debug_missing_egr_falls_back_to_interpretation_revision() -> None:
    _require_node()
    detail = _event_detail()
    detail["group_revision"] = 4
    detail["latest_group"]["revision"] = 4
    detail["status"] = "confirmed"
    detail["latest_group"]["status"] = "confirmed"
    _set_newest(detail, interp=4, egr=None, status="confirmed")
    text = _render_debug(detail)["visible"]
    assert "Revisions are immutable; the latest stored record is for the live group revision." in text, text[:2500]
    assert "No interpretation stored" not in text, text[:2500]

    detail2 = _event_detail()
    detail2["group_revision"] = 5
    detail2["latest_group"]["revision"] = 5
    detail2["status"] = "confirmed"
    detail2["latest_group"]["status"] = "confirmed"
    _set_newest(detail2, interp=3, egr=None, status="confirmed")
    text2 = _render_debug(detail2)["visible"]
    assert (
        "No interpretation stored for group revision 5 yet "
        "(latest stored record: revision 3, computed for group revision 3, Confirmed)."
    ) in text2, text2[:2500]


def test_debug_status_differs_hint_shown_only_when_newest_status_differs_from_group() -> None:
    _require_node()
    detail = _event_detail()
    detail["group_revision"] = 3
    detail["latest_group"]["revision"] = 3
    detail["status"] = "confirmed"
    detail["latest_group"]["status"] = "confirmed"
    _set_newest(detail, interp=3, egr=3, status="provisional")
    text = _render_debug(detail)["visible"]
    assert "The newest stored record wrote status Provisional; the group is now Confirmed." in text, text[:2500]

    equal = _event_detail()
    equal["group_revision"] = 3
    equal["latest_group"]["revision"] = 3
    equal["status"] = "confirmed"
    equal["latest_group"]["status"] = "confirmed"
    _set_newest(equal, interp=3, egr=3, status="confirmed")
    text_equal = _render_debug(equal)["visible"]
    assert "The newest stored record wrote status" not in text_equal, text_equal[:2500]
