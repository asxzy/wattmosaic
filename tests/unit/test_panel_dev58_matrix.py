"""dev.58 panel: frozen-view drill requests and dated measured residual note.

Failing-first regressions for the Round 13 panel findings:

* ``renderMatrix`` threads ``payload.snapshot_id`` as ``?snapshot_id=<encoded>``
  onto cell, reader and row drill requests so a drill re-renders the exact
  ``/matrix`` view the user is looking at.  Old payloads without a snapshot id
  (and ``at=`` history views) keep requesting the unqualified URLs.
* ``negativeResidualNote`` dates the measured-contribution branch from its
  newest contribution's ``updated_at``/``created_at`` like the estimated branch,
  and stays quiet when ``residual_w`` is ``0.00`` (not null).
"""

from __future__ import annotations

from urllib.parse import quote

import pytest

from tests.unit.panel_harness import lit, node_path, run_esm
from tests.unit.test_panel_dev43_matrix import (
    _SHIM,
    _base_api,
    _reader_detail,
    _row_detail,
    _view_program,
)

SNAP_ID = "snap-25df8f6f413dd2db /+x"


def _require_node() -> None:
    if not node_path():
        pytest.skip("node is not installed; the panel tests require it")


def _note(expr: str) -> str | None:
    program = (
        "import { negativeResidualNote } from './matrix-model.js';\n"
        f"const note = negativeResidualNote({expr});\n"
        "console.log(JSON.stringify({ note }));\n"
    )
    return run_esm(program, shim=_SHIM)["note"]


def test_measured_contribution_note_is_dated() -> None:
    _require_node()
    assert _note(
        lit({
            "measured_w": 0.0,
            "known_contrib_w": 0.1,
            "residual_w": None,
            "known_contributions": [{
                "row_kind": "device",
                "row_id": "pd_from_ha_2b1a",
                "estimated_power_w": 0.1,
                "measurement_status": "measured",
                "updated_at": "2026-12-31T04:45:59.415612Z",
            }],
            "known_contributions_estimated": False,
        })
    ) == (
        "Measured contribution 0.10 W (from 2026-12-31) exceeds the measured "
        "reading 0.00 W by 0.10 W — residual not reported"
    )


def test_estimated_measured_mixed_and_absent_date_notes() -> None:
    _require_node()
    estimated = _note(
        lit({
            "measured_w": 4.297,
            "known_contrib_w": 116.6715,
            "residual_w": None,
            "known_contributions": [{
                "row_kind": "device",
                "row_id": "dev_humid",
                "estimated_power_w": 116.6715,
                "measurement_status": "estimated",
                "updated_at": "2026-12-28T22:03:06Z",
            }],
            "known_contributions_estimated": True,
        })
    )
    assert estimated == (
        "Estimated contribution 117 W (from 2026-12-28) exceeds the measured "
        "reading 4.30 W by 112 W — residual not reported"
    )

    mixed = _note(
        lit({
            "measured_w": 0.0,
            "known_contrib_w": 0.6,
            "residual_w": None,
            "known_contributions": [
                {
                    "estimated_power_w": 0.1,
                    "measurement_status": "measured",
                    "created_at": "2026-12-31T04:45:59Z",
                },
                {
                    "estimated_power_w": 0.5,
                    "measurement_status": "estimated",
                    "updated_at": "2026-12-30T10:00:00Z",
                },
            ],
        })
    )
    assert mixed == (
        "Measured contribution 0.60 W (from 2026-12-31) exceeds the measured "
        "reading 0.00 W by 0.60 W — residual not reported"
    )

    undated = _note(
        lit({
            "measured_w": 0.0,
            "known_contrib_w": 0.1,
            "residual_w": None,
            "known_contributions": [{
                "estimated_power_w": 0.1,
                "measurement_status": "measured",
            }],
        })
    )
    assert undated == (
        "Known contributions exceed the measured reading by 0.10 W — residual not reported"
    )

    # residual_w == 0.0 (present, not null) never produces a note.
    assert _note(
        lit({
            "measured_w": 0.0,
            "known_contrib_w": 0.1,
            "residual_w": 0.0,
            "known_contributions": [{
                "estimated_power_w": 0.1,
                "measurement_status": "measured",
                "updated_at": "2026-12-31T04:45:59Z",
            }],
        })
    ) is None


def test_drills_append_encoded_snapshot_id_from_current_payload() -> None:
    _require_node()
    payload = _base_api()["/matrix"]
    payload["snapshot_id"] = SNAP_ID
    api = _base_api(payload)
    api["/matrix/readers/ct_main"] = _reader_detail()
    api["/matrix/rows/pd_tv"] = _row_detail()
    out = _run(_view_program(
        api,
        "const click = (cls, needle) => {\n"
        "  const n = walk(root).find((x) => hasClass(x, cls) && String(x.attrs['aria-label'] || '').includes(needle));\n"
        "  n._listeners.click[0]({ target: n });\n"
        "};\n"
        "click('matrix-hdr-clickable', 'Main CT');\n"
        "const cellBtn = walk(root).find((n) => hasClass(n, 'matrix-cell-btn'));\n"
        "if (cellBtn) cellBtn._listeners.click[0]({ target: cellBtn });\n"
        "click('matrix-row-clickable', 'Television');\n"
        "await new Promise((r) => setTimeout(r, 120));\n"
        "console.log(JSON.stringify({ requests: __requests.map((r) => r[1]) }));\n",
    ))
    expected = "?snapshot_id=" + quote(SNAP_ID, safe="")
    requests = out["requests"]
    assert any(
        r.startswith("/matrix/readers/ct_main") and expected in r for r in requests
    ), requests
    assert any(
        r.startswith("/matrix/rows/pd_tv") and expected in r for r in requests
    ), requests
    assert any(
        r.startswith("/matrix/cells/") and expected in r for r in requests
    ), requests


def test_old_payload_without_snapshot_id_requests_plain_drill_urls() -> None:
    _require_node()
    api = _base_api()
    api["/matrix/readers/ct_main"] = _reader_detail()
    out = _run(_view_program(
        api,
        "const n = walk(root).find((x) => hasClass(x, 'matrix-hdr-clickable') && String(x.attrs['aria-label'] || '').includes('Main CT'));\n"
        "n._listeners.click[0]({ target: n });\n"
        "await new Promise((r) => setTimeout(r, 120));\n"
        "console.log(JSON.stringify({ requests: __requests.map((r) => r[1]) }));\n",
    ))
    assert "/matrix/readers/ct_main" in out["requests"], out["requests"]
    assert all("snapshot_id" not in r for r in out["requests"]), out["requests"]


def _run(program: str):
    return run_esm(program, shim=_SHIM)
