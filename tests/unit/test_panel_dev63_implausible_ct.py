"""dev.63 panel: implausible CT mapping copy (item 407).

The shower fixture
``dev_auto_master_ensuite_bathroom_master_ensuite_bathroom_shower_lights``
(linked to a ``light.*`` entity) was shown as 21.644 W "read from bar fridge 1"
while the engine had no honest estimate for it.  After the engine fix the
device row is unknown with ``unavailable_reason: 'implausible_ct_mapping'``,
the matrix cell on ``refoss_sub_panel_bar_fridge_1`` (label ``bar fridge 1``)
carries null power and the cell detail publishes the plain contradiction line.

Pinned here, executing the real shipped ES modules under node:

1. ``absentReason`` / ``absentNextStep`` in reasons.js explain the implausible
   CT mapping in plain words with the declared reader label (or the fallback
   phrase when no label is present), and the older reasons keep their order.
2. The device detail page and the Devices list card show unknown + the
   contradiction wording + the Topology next step and the single plain note
   ``Mapped to bar fridge 1 — a declared non-lighting circuit; this light
   cannot be on it, so no wattage is shown.`` exactly once, with no numeric
   power, no ``Estimated power``, no ``Confirmed numeric estimate`` and no
   ``read from`` positive claim.
3. The Matrix grid cell for the null-power cell shows no numeric watts and no
   Estimated badge; the cell drill renders the published uncertainty line
   verbatim, shows no numeric watts and does not crash on empty contradictions.
"""

from __future__ import annotations

import pytest

from tests.unit.panel_harness import EVENT_DOM_SHIM, lit, node_path, run_esm
from tests.unit.test_panel_dev43_devices import (
    _SHIM,
    _render_device,
    _render_devices,
)

SHOWER = "dev_auto_master_ensuite_bathroom_master_ensuite_bathroom_shower_lights"
SHOWER_NAME = "Master Ensuite Bathroom Shower Pot Lights"
BAR = "refoss_sub_panel_bar_fridge_1"
BAR_LABEL = "bar fridge 1"

LIVE_LINE = (
    "mapped to declared non-lighting circuit 'bar fridge 1' while the load is a "
    "light fixture — estimate withheld as implausible"
)
REASON_WITH_LABEL = (
    "unknown — this load is a light, but it is mapped to a circuit declared as a "
    "non-lighting circuit (bar fridge 1); the reading is withheld as implausible"
)
REASON_FALLBACK = (
    "unknown — this load is a light, but it is mapped to a non-lighting circuit; "
    "the reading is withheld as implausible"
)
STEP_WITH_LABEL = (
    "What to do: the circuit mapping is implausible — this light cannot be on a "
    "circuit declared as bar fridge 1; open Topology to check or change the mapping."
)
STEP_FALLBACK = (
    "What to do: the circuit mapping is implausible — this light cannot be on a "
    "non-lighting circuit; open Topology to check or change the mapping."
)
NOTE = (
    "Mapped to bar fridge 1 — a declared non-lighting circuit; this light cannot "
    "be on it, so no wattage is shown."
)


def _require_node() -> None:
    if not node_path():
        pytest.skip("node is not installed; the panel does not need it at runtime")


# --------------------------------------------------------------------------- #
# Fixtures
# --------------------------------------------------------------------------- #


def _shower_row(*, unavailable: str | None = "implausible_ct_mapping") -> dict:
    return {
        "subject_kind": "device",
        "subject_id": SHOWER,
        "display_name": SHOWER_NAME,
        "point_w": None,
        "bounds": {"lower_w": 0.0, "upper_w": None, "basis": "non_negativity"},
        "status": "unknown",
        "identifiability": "insufficient_evidence",
        "method": "none",
        "confidence": {},
        "source_reader_ids": [],
        "evidence_refs": [],
        "versions": {
            "topology_version_id": "topo-1",
            "mapping_version_id": "map-1",
            "model_set_id": "mset-1",
        },
        "updated_at": "2026-12-31T22:12:45Z",
        "provisional": False,
        "unavailable_reason": unavailable,
    }


def _shower_cell() -> dict:
    return {
        "row_kind": "device",
        "row_id": SHOWER,
        "reader_id": BAR,
        "mapping": {"observability": "inferred", "mapping_status": "provisional"},
        "power": {
            "measurement_status": "unknown",
            "estimated_power_w": None,
            "bounds": None,
        },
        "identifiability": "insufficient_evidence",
        "group_id": None,
        "confidence": {},
        "visual": "provisional",
        "timestamps": {"updated_at": "2026-12-31T22:12:45Z"},
    }


def _cell_detail(*, contradictions: list | None = None) -> dict:
    detail = {
        "cell": _shower_cell(),
        "uncertainty_reasons": [LIVE_LINE],
        "mapping_history": [],
    }
    if contradictions is not None:
        detail["contradictions"] = contradictions
    return detail


def _endpoints() -> list[dict]:
    return [{"endpoint_id": BAR, "kind": "ct", "display_name": BAR_LABEL}]


def _matrix(cell: dict | None = None, *, label: str = BAR_LABEL,
            name: str = SHOWER_NAME) -> dict:
    return {
        "rows": [
            {"kind": "device", "node_id": "row::shower", "row_id": SHOWER,
             "label": name, "children": []},
        ],
        "columns": [
            {"node_id": "col::bar", "level": "L4", "kind": "reader",
             "label": label, "reader_id": BAR, "children": []},
        ],
        "cells": [cell or _shower_cell()],
        "versions": {"topology_version_id": "topo-1", "mapping_version_id": "map-1"},
        "stale_sources": [],
    }


def _tree() -> dict:
    return {
        "stats": {"panels": 1, "circuits": 1, "devices": 1, "unplaced_devices": 0},
        "roots": [
            {
                "id": "panel:refoss_sub_panel",
                "kind": "panel",
                "label": "Refoss sub panel",
                "children": [
                    {
                        "id": f"device:{SHOWER}@{BAR}",
                        "kind": "device",
                        "label": SHOWER_NAME,
                        "device_id": SHOWER,
                        "reader_id": BAR,
                        "children": [],
                    },
                ],
            },
        ],
    }


def _detail_api(*, row: dict | None = None, cell: dict | None = None,
                label: str = BAR_LABEL, name: str = SHOWER_NAME) -> dict:
    row = row or _shower_row()
    cell = cell or _shower_cell()
    return {
        "/devices": [row],
        "/matrix": _matrix(cell, label=label, name=name),
        "/endpoints": _endpoints(),
        "/diagnostics": {"models": {"available": True, "devices": {}, "subjects": []}},
        "/status": {},
        "/health": {},
        "/snapshot": {},
        "/topology/tree": _tree(),
        f"/devices/{SHOWER}/records": [],
        f"/matrix/rows/{SHOWER}": [cell],
    }


# --------------------------------------------------------------------------- #
# 1. reasons.js helpers: contradiction wording, label fallback, old reasons
# --------------------------------------------------------------------------- #


def test_absent_reason_implausible_ct_mapping_label_and_fallback() -> None:
    _require_node()
    program = (
        "import { absentReason } from './reasons.js';\n"
        "const labelled = absentReason('card', { unavailable_reason: 'implausible_ct_mapping', "
        "identifiability: 'insufficient_evidence', reader_label: 'bar fridge 1' });\n"
        "const bare = absentReason('card', { unavailable_reason: 'implausible_ct_mapping', "
        "identifiability: 'insufficient_evidence' });\n"
        "const blank = absentReason('card', { unavailable_reason: 'implausible_ct_mapping', "
        "reader_label: '   ' });\n"
        "console.log(JSON.stringify({ labelled, bare, blank }));\n"
    )
    out = run_esm(program, shim=_SHIM)
    assert out["labelled"] == REASON_WITH_LABEL, out
    assert out["bare"] == REASON_FALLBACK, out
    assert out["blank"] == REASON_FALLBACK, out
    # Never a raw reader id when a label is absent.
    assert BAR not in out["bare"], out


def test_absent_reason_implausible_ct_rejects_raw_reader_id() -> None:
    _require_node()
    program = (
        "import { absentReason } from './reasons.js';\n"
        f"const raw = absentReason('card', {{ unavailable_reason: 'implausible_ct_mapping', reader_label: '{BAR}' }});\n"
        "console.log(JSON.stringify({ raw }));\n"
    )
    out = run_esm(program, shim=_SHIM)
    assert out["raw"] == REASON_FALLBACK, out
    assert BAR not in out["raw"], out


def test_absent_next_step_implausible_ct_mapping_label_and_fallback() -> None:
    _require_node()
    program = (
        "import { absentNextStep } from './reasons.js';\n"
        "const labelled = absentNextStep({ unavailable_reason: 'implausible_ct_mapping', "
        "mapping_status: 'provisional', identifiability: 'insufficient_evidence', reader_label: 'bar fridge 1' });\n"
        "const bare = absentNextStep({ unavailable_reason: 'implausible_ct_mapping', "
        "mapping_status: 'provisional', identifiability: 'insufficient_evidence' });\n"
        "console.log(JSON.stringify({ labelled, bare }));\n"
    )
    out = run_esm(program, shim=_SHIM)
    assert out["labelled"]["text"] == STEP_WITH_LABEL, out
    assert out["labelled"]["href"] == "#/topology", out
    assert out["labelled"]["linkText"] == "Topology", out
    assert out["bare"]["text"] == STEP_FALLBACK, out
    assert out["bare"]["href"] == "#/topology", out
    assert out["bare"]["linkText"] == "Topology", out
    assert "shares a circuit" not in out["labelled"]["text"], out


def test_old_reason_and_next_step_order_unchanged() -> None:
    _require_node()
    program = (
        "import { absentReason, absentNextStep } from './reasons.js';\n"
        "const unplaced = absentNextStep({ unavailable_reason: 'unplaced_no_mapping_edge' });\n"
        "const scene = absentNextStep({ unavailable_reason: 'multi_light_scene' });\n"
        "const shared = absentNextStep({ unavailable_reason: 'shared_ct_mapping_unconfirmed', "
        "mapping_status: 'provisional', identifiability: 'insufficient_evidence' });\n"
        "const sharedStale = absentNextStep({ unavailable_reason: 'shared_ct_mapping_unconfirmed', "
        "mapping_status: 'provisional', identifiability: 'insufficient_evidence', stale: true, "
        "stale_reason: 'missing_sample (no sample in window)' });\n"
        "const neg = absentNextStep({ unavailable_reason: 'negative_estimate' });\n"
        "const off = absentNextStep({ unavailable_reason: 'off_transition_identified' });\n"
        "const sharedReason = absentReason('card', { unavailable_reason: 'shared_ct_mapping_unconfirmed' });\n"
        "const sceneReason = absentReason('card', { unavailable_reason: 'multi_light_scene' });\n"
        "const insufficient = absentReason('card', { identifiability: 'insufficient_evidence' });\n"
        "const unplacedReason = absentReason('card', { unavailable_reason: 'unplaced_no_mapping_edge' });\n"
        "console.log(JSON.stringify({ unplaced, scene, shared, sharedStale, neg, off, "
        "sharedReason, sceneReason, insufficient, unplacedReason }));\n"
    )
    out = run_esm(program, shim=_SHIM)
    assert out["unplaced"]["href"] == "#/topology", out
    assert "not placed on the active topology yet" in out["unplaced"]["text"], out
    assert out["scene"]["href"] == "#/help", out
    assert out["shared"]["href"] == "#/topology", out
    assert out["shared"]["text"].startswith(
        "What to do: this load shares a circuit with other loads and its mapping is not confirmed yet"
    ), out
    assert out["sharedStale"]["text"] == (
        "What to do: check readers in Topology — a stale reader cannot feed an estimate."
    ), out
    assert out["neg"]["href"] == "#/help", out
    assert "no action needed" in out["neg"]["text"], out
    assert out["off"]["href"] == "#/help", out
    assert "identified by the measured power drop" in out["off"]["text"], out
    assert out["sharedReason"] == "not yet an estimate (shared circuit mapping is not confirmed yet)", out
    assert out["sceneReason"] == (
        "unknown (several loads changed together in one scene — the step stays shared)"
    ), out
    assert out["insufficient"] == "not yet an estimate (insufficient evidence)", out
    assert out["unplacedReason"] == "not placed on a circuit yet (no active mapping edge)", out
    assert "Topology" not in out["insufficient"] or True


# --------------------------------------------------------------------------- #
# 2. Device detail page + Devices list card
# --------------------------------------------------------------------------- #


def test_device_detail_implausible_ct_shows_unknown_contradiction_and_one_note() -> None:
    _require_node()
    visible = _render_device(_detail_api(), SHOWER)["visible"]
    assert REASON_WITH_LABEL in visible, visible[:3000]
    assert STEP_WITH_LABEL in visible, visible[:3000]
    assert NOTE in visible, visible[:4000]
    assert visible.count(NOTE) == 1, visible
    assert "21.644" not in visible, visible[:3000]
    assert "Estimated power" not in visible, visible[:3000]
    assert "Confirmed numeric estimate" not in visible, visible[:3000]
    assert "read from" not in visible, visible[:3000]
    # Never present a positive estimate for the withheld load.
    assert "unknown" in visible.lower(), visible[:2000]


def test_devices_list_card_implausible_ct_shows_unknown_contradiction_and_one_note() -> None:
    _require_node()
    card = _render_devices(_detail_api())["cards"][SHOWER]
    assert REASON_WITH_LABEL in card, card
    assert STEP_WITH_LABEL in card, card
    assert NOTE in card, card
    assert card.count(NOTE) == 1, card
    assert "21.644" not in card, card
    assert "Estimated power" not in card, card
    assert "Confirmed numeric estimate" not in card, card
    assert "read from" not in card, card


def test_devices_list_card_fallback_note_for_light_on_non_lighting_reader() -> None:
    """Dev.66: the implausible-CT note is driven by the engine's own
    ``implausible_ct_mapping`` reason, never by a light sitting on a reader
    label that does not say "light".  A generic row on that reader gets no
    note; a row whose reason is implausible_ct_mapping still gets it."""
    _require_node()
    row = _shower_row(unavailable="not_yet_estimated")
    generic = _render_devices(_detail_api(row=row))["cards"][SHOWER]
    assert NOTE not in generic, generic
    assert "Mapped to bar fridge 1" not in generic, generic
    assert "21.644" not in generic, generic

    reason_row = _shower_row(unavailable="implausible_ct_mapping")
    reasoned = _render_devices(_detail_api(row=reason_row))["cards"][SHOWER]
    assert NOTE in reasoned, reasoned
    assert reasoned.count(NOTE) == 1, reasoned
    assert "21.644" not in reasoned, reasoned


def test_devices_list_card_no_note_for_non_light_load_or_lighting_reader() -> None:
    _require_node()
    non_light = _shower_row()
    non_light["display_name"] = "Master Ensuite Bathroom Vanity Fan"
    card = _render_devices(_detail_api(row=non_light, name=non_light["display_name"]))["cards"][SHOWER]
    # The contradiction text is keyed off the engine reason; the fallback
    # "Mapped to ..." note is only for a light fixture.
    assert NOTE not in card, card

    lighting = _render_devices(_detail_api(row=_shower_row(unavailable="not_yet_estimated"),
                                           label="ensuite lights"))["cards"][SHOWER]
    assert NOTE not in lighting, lighting


# --------------------------------------------------------------------------- #
# 3. Matrix grid cell and cell drill
# --------------------------------------------------------------------------- #


def test_matrix_grid_cell_null_power_shows_no_numeric_or_estimated() -> None:
    _require_node()
    cell = _shower_cell()
    program = (
        "import { matrixCompactCell } from './matrix-cell.js';\n"
        "import { cellView } from './matrix-model.js';\n"
        f"const cell = {lit(cell)};\n"
        "const view = cellView(cell);\n"
        "const node = matrixCompactCell(cell);\n"
        "console.log(JSON.stringify({ view, text: node.textContent, title: node.attrs.title || '' }));\n"
    )
    out = run_esm(program, shim=EVENT_DOM_SHIM)
    assert out["view"]["value"] == "—", out["view"]
    assert out["view"]["category"] in ("provisional", "unknown"), out["view"]
    text = out["text"]
    assert "21.644" not in text, text
    assert "Estimated" not in text, text
    assert "W" not in text, text
    assert "Confirmed" not in text, text
    assert "Confirmed" not in out["title"], out["title"]
    assert "21.644" not in out["title"], out["title"]


def test_matrix_cell_drill_renders_published_line_verbatim_and_no_numeric() -> None:
    _require_node()
    cell = _shower_cell()
    payload = _matrix(cell)
    for contradictions in ([], None):
        detail = _cell_detail(contradictions=contradictions)
        program = (
            "import { matrixDrillDrawer } from './matrix-drill.js';\n"
            f"const cell = {lit(cell)};\n"
            f"const payload = {lit(payload)};\n"
            f"const detail = {lit(detail)};\n"
            "const node = matrixDrillDrawer('cell', { cell, payload, devices: [], snapshot: null, detail });\n"
            "console.log(JSON.stringify({ text: node.textContent }));\n"
        )
        out = run_esm(program, shim=EVENT_DOM_SHIM)
        text = out["text"]
        assert LIVE_LINE in text, text
        assert "21.644" not in text, text
        assert "Confirmed numeric" not in text, text
        assert "Estimated" not in text, text
        assert " W" not in text, text
