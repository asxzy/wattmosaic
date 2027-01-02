"""dev.71 item 470: the device page pins its records read to the grid's snapshot.

Live dev.70: the Devices grid was pinned to ``snap-6334...`` (plug 0.1 W at
04:22:28Z) while the device page fetched ``/devices/{id}/records`` unpinned and
showed a newer 0.0 W row at 04:22:34Z.  The device page must thread the known
``/matrix.snapshot_id`` (when present and ``at`` is absent) onto
``/devices/{id}/records?snapshot_id=<encoded>`` as well as ``/matrix/rows/{id}``;
old payloads and historical ``at=`` views keep the plain URL, and the Devices
list scene-record fetch stays unpinned (it reads the live grid).
"""

from __future__ import annotations

import pytest

from tests.unit.panel_harness import node_path
from tests.unit.test_panel_dev43_devices import (
    _detail_api,
    _render_device,
    _row,
)

PLUG = "pd_from_ha_2b1a8126a74b6d8e4baab1d4ac93c8bf"


def _require_node() -> None:
    if not node_path():
        pytest.skip("node is not installed; the panel does not need it at runtime")


def _api(matrix_extra: dict) -> dict:
    dev = _row(PLUG, "Measured Plug", "")
    dev["unavailable_reason"] = None
    dev["point_w"] = 0.1
    dev["status"] = "measured"
    api = _detail_api(PLUG, "Measured Plug", "r1", "confirmed", [], row=dev)
    api["/matrix"].update(matrix_extra)
    return api


def _record_requests(requests: list[str]) -> list[str]:
    return [r for r in requests if r.startswith(f"/devices/{PLUG}/records")]


def test_device_page_pins_records_to_known_snapshot() -> None:
    _require_node()
    out = _render_device(_api({"snapshot_id": "snap-abc /+x"}), PLUG)
    assert _record_requests(out["requests"]) == [
        f"/devices/{PLUG}/records?snapshot_id=snap-abc%20%2F%2Bx"
    ], out["requests"]
    assert f"/matrix/rows/{PLUG}?snapshot_id=snap-abc%20%2F%2Bx" in out["requests"]


def test_device_page_keeps_plain_records_without_snapshot_or_with_at_history() -> None:
    _require_node()
    out = _render_device(_api({}), PLUG)
    assert _record_requests(out["requests"]) == [f"/devices/{PLUG}/records"], out["requests"]

    out2 = _render_device(
        _api({"snapshot_id": "snap-abc", "at": "2026-12-31T00:00:00Z"}), PLUG
    )
    assert _record_requests(out2["requests"]) == [f"/devices/{PLUG}/records"], out2["requests"]
