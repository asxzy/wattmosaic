"""Item 205 (dev.63): Debug unknown-row solver-split disclosure.

Live ``grp-5a4ae864ee14e801`` rev 9 published numeric unknown rows whose
``delta_w`` differed from the same-revision reader delta (L1 1629.60 W solver
split vs 1658.96 W own reader step).  Where the engine discloses both numbers
on a row (``own_reader_delta_w`` numeric, ``delta_w`` numeric and differing, or
``basis == "solver_split"``), the Debug Unknown estimates table shows the
reader's measured step beside the solver unknown delta and says in plain words
that the unknown figure is the part of that step not explained by modelled
loads, not a second measurement.

No extra wording is added for a matching ``own_step`` row, a row with no own
reader delta, or a legacy record without the additive fields: those render
exactly as before.

Everything executes the shipped ES modules under node.
"""

from __future__ import annotations

import pytest

from tests.unit.panel_harness import node_path
from tests.unit.test_panel_dev55_freshness_debug import (
    _record_block_text,
    _record_detail,
)
from tests.unit.test_panel_dev58_honesty import _debug_visible


def _require_node() -> None:
    if not node_path():
        pytest.skip("node is not installed; the panel does not need it at runtime")


L1_SOLVER = 1629.60
L1_OWN = 1658.96
DISCLOSURE_PHRASES = (
    "Reader measured step",
    "solver unknown delta",
    "not explained by modelled loads",
    "solver split",
    "not a second measurement",
)


def _unknown_row(**overrides) -> dict:
    row = {
        "scope_reader_id": "refoss_sub_panel_l1",
        "delta_w": L1_SOLVER,
        "point_w": None,
        "sigma_w": 2.0,
        "profile_id": "unknown_scope",
    }
    row.update(overrides)
    return row


def _baseline_block() -> str:
    detail = _record_detail(unknowns=[_unknown_row()])
    return _record_block_text(detail)


# --------------------------------------------------------------------------- #
# 1. Differing solver split row shows measured step beside solver unknown
# --------------------------------------------------------------------------- #


def test_debug_unknown_row_with_solver_split_shows_both_numbers_and_explanation() -> None:
    _require_node()
    baseline = _baseline_block()
    detail = _record_detail(
        unknowns=[
            _unknown_row(
                own_reader_delta_w=L1_OWN,
                basis="solver_split",
            )
        ]
    )
    block = _record_block_text(detail)

    # Both numbers are on the page: the solver's published unknown delta stays
    # unchanged and the reader's own measured step is disclosed beside it.
    assert "1,630 W" in block, block[:1200]
    assert "1,659 W" in block, block[:1200]
    for phrase in DISCLOSURE_PHRASES:
        assert phrase in block, (phrase, block[:1600])
    assert "Reader measured step 1,659 W" in block, block[:1600]
    assert "solver unknown delta 1,630 W" in block, block[:1600]

    # The disclosure lives in the record's Unknown estimates table, after the
    # table heading and after the published delta row.
    unknown_at = block.index("Unknown estimates")
    assert unknown_at < block.index("Reader measured step 1,659 W")
    assert block != baseline


def test_debug_disclosure_triggers_on_differing_numeric_values_without_basis() -> None:
    _require_node()
    detail = _record_detail(
        unknowns=[_unknown_row(own_reader_delta_w=L1_OWN)]
    )
    block = _record_block_text(detail)
    for phrase in DISCLOSURE_PHRASES:
        assert phrase in block, (phrase, block[:1600])


def test_debug_attribution_summary_keeps_existing_counts() -> None:
    _require_node()
    detail = _record_detail(
        unknowns=[_unknown_row(own_reader_delta_w=L1_OWN, basis="solver_split")]
    )
    visible = _debug_visible(detail)["visible"]
    attribution = visible[: visible.index("Device estimates")]
    assert "1 unknown-scope delta published (no point estimate)" in attribution, attribution
    # The per-row solver-split explanation belongs in the record table, not in
    # the top-level attribution claim.
    assert "not a second measurement" not in attribution, attribution


# --------------------------------------------------------------------------- #
# 2. Matching own_step row adds no wording
# --------------------------------------------------------------------------- #


def test_debug_unknown_row_matching_own_step_renders_as_today() -> None:
    _require_node()
    baseline = _baseline_block()
    detail = _record_detail(
        unknowns=[
            _unknown_row(
                delta_w=105.188,
                own_reader_delta_w=105.188,
                basis="own_step",
            )
        ]
    )
    block = _record_block_text(detail)
    expected = _record_block_text(
        _record_detail(unknowns=[_unknown_row(delta_w=105.188)])
    )
    for phrase in DISCLOSURE_PHRASES:
        assert phrase not in block, (phrase, block[:1600])
    assert "Reader measured step" not in block
    assert "not a second measurement" not in block
    # Same table rendering as a legacy row with the same delta.
    baseline_same_delta = expected
    assert block == baseline_same_delta
    assert baseline != baseline_same_delta  # different delta values, same shape


# --------------------------------------------------------------------------- #
# 3. No own reader delta renders as today
# --------------------------------------------------------------------------- #


def test_debug_unknown_row_without_own_delta_renders_as_today() -> None:
    _require_node()
    # Absent field, explicit null, and non-finite values all mean "no own delta".
    baseline = _baseline_block()
    for overrides in (
        {"own_reader_delta_w": None, "basis": None},
        {"own_reader_delta_w": None},
        {"basis": None},
    ):
        detail = _record_detail(unknowns=[_unknown_row(**overrides)])
        block = _record_block_text(detail)
        for phrase in DISCLOSURE_PHRASES:
            assert phrase not in block, (phrase, block[:1600])
        assert block == baseline


# --------------------------------------------------------------------------- #
# 4. Legacy record without the additive fields renders exactly as today
# --------------------------------------------------------------------------- #


def test_debug_legacy_record_without_disclosure_fields_renders_exactly_as_today() -> None:
    _require_node()
    baseline = _baseline_block()
    legacy = _record_detail(unknowns=[_unknown_row()])
    # Explicitly strip all additive keys to model a record stored before dev.63.
    for row in legacy["records"][0]["result"]["unknown_estimates"]:
        row.pop("own_reader_delta_w", None)
        row.pop("basis", None)
    block = _record_block_text(legacy)
    for phrase in DISCLOSURE_PHRASES:
        assert phrase not in block, (phrase, block[:1600])
    assert block == baseline


def test_debug_placeholder_row_with_own_delta_but_no_published_delta_adds_no_wording() -> None:
    _require_node()
    detail = _record_detail(
        unknowns=[
            _unknown_row(
                delta_w=None,
                own_reader_delta_w=L1_OWN,
                basis=None,
            )
        ]
    )
    block = _record_block_text(detail)
    for phrase in DISCLOSURE_PHRASES:
        assert phrase not in block, (phrase, block[:1600])
    assert "1,659 W" not in block, block[:1200]
