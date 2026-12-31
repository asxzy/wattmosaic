"""dev.55 Chloe residuals (panel side): cell-drill loss wording and reader
drill contribution dates.

- Matrix cell drills printed "Stored estimate — its source reader ... has no
  current reading" on non-numeric cells (estimated_power_w null /
  measurement_status unknown); non-numeric cells must use the same
  "No current reading — ..." wording as the device page, while numeric cells
  keep "Stored estimate ... not live".
- Known contributions in the reader drill now carry ``updated_at``; the row
  shows "· from YYYY-MM-DD" when present and omits it when absent.
"""

from __future__ import annotations

import pytest

from tests.unit.panel_harness import lit, node_path, run_esm
from tests.unit.test_panel_dev17_fixes import EVENT_DOM_SHIM, _run_cell_drill
from tests.unit.test_panel_dev43_devices import _WALK

READER = "refoss_main_panel_lights_ct1"


def _require_node() -> None:
    if not node_path():
        pytest.skip("node is not installed; the panel does not need it at runtime")


def _cell(
    *,
    row_id: str = "dev_auto_office_office_main_lights",
    reader_id: str = "refoss_main_panel_l2",
    power_w: float | None = None,
    status: str = "unknown",
    row_kind: str = "device",
    updated_at: str = "2026-12-25T01:01:00Z",
    freshness: float | None = 0.9986,
    mapping_version: str = "map-19",
) -> dict:
    return {
        "row_kind": row_kind,
        "row_id": row_id,
        "reader_id": reader_id,
        "mapping": {
            "observability": "inferred", "relation_type": None,
            "mapping_status": "provisional", "mapping_confidence": None,
            "valid_from": "2026-12-22T22:27:00Z", "valid_until": None,
        },
        "power": {
            "measurement_status": status,
            "estimated_power_w": power_w,
            "bounds": None,
            "standby_power_w": None, "operating_state": None,
            "expected_profile_ref": None, "uncertainty_w": None,
        },
        "identifiability": "insufficient_evidence",
        "group_id": None,
        "event_association": {
            "matched_event_count": 0, "confirmed_match_count": 0,
            "provisional_match_count": 0, "avg_response_delay_ms": None,
            "response_signature": None, "last_matched_at": None,
        },
        "confidence": {
            "measurement_quality": None, "event_association": None,
            "model_fit": None, "topology_consistency": None,
            "identifiability": None, "sample_coverage": None,
            "freshness": freshness,
        },
        "provenance": {
            "sources_used": [], "evidence_refs": [],
            "topology_version_id": "topo-69", "mapping_version_id": mapping_version,
            "model_version_id": "mset-1",
        },
        "timestamps": {
            "first_observed_at": updated_at, "last_observed_at": updated_at,
            "last_validated_at": None, "updated_at": updated_at,
        },
        "visual": "provisional",
    }


def _payload(cell: dict) -> dict:
    return {
        "generated_at": "2026-12-30T18:11:11.311583Z",
        "versions": {"topology_version_id": "topo-1883", "mapping_version_id": "map-366",
                     "model_set_id": "mset-bb7f02d2bfbe"},
        "rows": [{"kind": "device", "row_id": cell["row_id"], "label": "Office Main Lights"}],
        "columns": [{"kind": "reader", "node_id": cell["reader_id"], "label": "L2",
                     "reader_id": cell["reader_id"]}],
        "cells": [cell],
    }


def _snapshot(reader_power: dict[str, float | None], stale: list[str] | None = None) -> dict:
    return {
        "computed_at": "2026-12-30T18:11:11.311583Z",
        "observed_at": "2026-12-30T18:11:11.311583Z",
        "reader_measurements": [
            {"reader_id": rid, "active_power_w": power,
             "observed_at": "2026-12-30T18:11:11.258374Z"}
            for rid, power in reader_power.items()
        ],
        "stale_sources": list(stale or []),
        "system_quality": {"channels": {}},
    }


def _context(cell: dict, snapshot: dict, *, devices: list | None = None) -> dict:
    return {"devices": devices or [], "snapshot": snapshot, "detail": None}


def _drill(cell: dict, payload: dict, context: dict) -> str:
    out = _run_cell_drill(cell, payload, context)
    return out["drawer"] or out["direct"]


# --------------------------------------------------------------------------- #
# (a) non-numeric cell drill never says "Stored estimate"
# --------------------------------------------------------------------------- #


def test_non_numeric_cell_drill_uses_no_current_reading_wording() -> None:
    _require_node()
    cell = _cell()
    payload = _payload(cell)
    # Reader is stale (no current reading) and the cell has no numeric point.
    snap = _snapshot({cell["reader_id"]: 59.155}, stale=[f"{cell['reader_id']}: missing_sample (no sample in window)"])
    text = _drill(cell, payload, _context(cell, snap))
    assert "Stored estimate" not in text, text[:1600]
    assert "not live" not in text, text[:1600]
    assert "No current reading — its source reader" in text, text[:1600]
    assert "has no current reading." in text, text[:1600]


def test_non_numeric_cell_drill_not_reporting_keeps_not_reporting_text() -> None:
    _require_node()
    cell = _cell()
    payload = _payload(cell)
    snap = _snapshot({cell["reader_id"]: 59.155}, stale=[f"{cell['reader_id']}: sensor_unavailable (HA reports state unavailable)"])
    text = _drill(cell, payload, _context(cell, snap))
    assert "Reader not reporting (entity unknown/absent in Home Assistant) — stored record, not current" in text, text[:1600]
    assert "Stored estimate" not in text, text[:1600]


def test_numeric_cell_drill_keeps_stored_estimate_wording_for_stale_readers() -> None:
    _require_node()
    numeric = _cell(power_w=116.6715, status="estimated", freshness=0.9)
    payload = _payload(numeric)
    rid = numeric["reader_id"]
    for label, snap in (
        ("absent", _snapshot({})),
        ("null", _snapshot({rid: None})),
        ("stale", _snapshot({rid: 59.155}, stale=[f"{rid}: missing_sample (no sample in window)"])),
    ):
        text = _drill(numeric, payload, _context(numeric, snap))
        assert "stored estimate" in text.lower(), (label, text[:1200])
        assert "not live" in text.lower(), (label, text[:1200])


# --------------------------------------------------------------------------- #
# reader drill contribution dates
# --------------------------------------------------------------------------- #


_READER_DRILL = (
    _WALK
    + "import { matrixReaderDrill } from './matrix-drill.js';\n"
    + "const payload = PAYLOAD;\n"
    + "const detail = DETAIL;\n"
    + "const root = matrixReaderDrill(payload, READER, detail);\n"
    + "const rows = walk(root).filter((n) => hasClass(n, 'matrix-reader-contribution'));\n"
    + "console.log(JSON.stringify({ text: root.textContent, rows: rows.map((n) => n.textContent) }));\n"
)


def _reader_drill(payload: dict, reader_id: str, detail: dict) -> dict:
    program = (
        _READER_DRILL
        .replace("PAYLOAD", lit(payload))
        .replace("DETAIL", lit(detail))
        .replace("READER", lit(reader_id))
    )
    return run_esm(program, shim=EVENT_DOM_SHIM)


def _reader_payload(reader_id: str) -> dict:
    return {
        "generated_at": "2026-12-30T18:11:11Z",
        "versions": {"topology_version_id": "topo-1", "mapping_version_id": "map-1"},
        "rows": [{"kind": "device", "row_id": "dev_humid", "label": "Humidifier"}],
        "columns": [{"kind": "reader", "node_id": reader_id, "label": "Humidifier CT",
                     "reader_id": reader_id}],
        "cells": [],
        "reader_totals": {reader_id: {
            "measured_w": 4.282, "known_contrib_w": 116.6715,
            "residual_w": None, "unknown_w": None,
        }},
    }


def test_reader_drill_contributions_append_from_date_when_updated_at_present() -> None:
    _require_node()
    reader_id = "refoss_sub_panel_main_floor_humidifier"
    payload = _reader_payload(reader_id)
    detail = {
        "reader_id": reader_id, "measured_w": 4.282,
        "known_contrib_w": 116.6715, "residual_w": None, "unknown_w": None,
        "known_contributions": [{
            "row_kind": "device", "row_id": "dev_humid",
            "estimated_power_w": 116.6715, "measurement_status": "estimated",
            "updated_at": "2026-12-28T22:03:06Z",
        }],
    }
    out = _reader_drill(payload, reader_id, detail)
    rows = out["rows"]
    assert len(rows) == 1, out
    row = rows[0]
    assert "117 W" in row, row
    assert "· from 2026-12-28" in row, row


def test_reader_drill_contributions_omit_from_date_when_updated_at_absent() -> None:
    _require_node()
    reader_id = "refoss_sub_panel_main_floor_humidifier"
    payload = _reader_payload(reader_id)
    detail = {
        "reader_id": reader_id, "measured_w": 4.282,
        "known_contrib_w": 116.6715, "residual_w": None, "unknown_w": None,
        "known_contributions": [{
            "row_kind": "device", "row_id": "dev_humid",
            "estimated_power_w": 116.6715, "measurement_status": "estimated",
        }],
    }
    out = _reader_drill(payload, reader_id, detail)
    row = out["rows"][0]
    assert "117 W" in row, row
    assert "from 20" not in row, row
