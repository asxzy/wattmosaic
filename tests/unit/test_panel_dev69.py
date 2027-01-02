"""dev.69 item 461: Quality page zero watts render as ``0.00 W``.

Failing-first pins for the live dev.68 finding: the measured smart plug
``plug_2b1a8126a74b6d8e4baab1d4ac93c8bf`` reports ``value_w: 0.0`` at
``resolution_w: 0.1`` on ``/quality``, and the Quality page rendered
``<0.01 W`` because every value below 0.005 W was labelled "below
resolution".  An exact zero (``0``, ``0.0``, ``-0.0``) is a real measured
reading and must render at the panel's standard 0.01 W precision as
``0.00 W``; only a strictly positive value below resolution keeps the
``<... W`` form; absent (``null``/``undefined``) stays ``—``.

Everything executes the real shipped ES modules under node.
"""

from __future__ import annotations

import pytest

from tests.unit.panel_harness import EVENT_DOM_SHIM, lit, node_path, run_esm
from tests.unit.test_panel_dev43_devices import _FETCH, _SHIM, _WALK

PLUG = "plug_2b1a8126a74b6d8e4baab1d4ac93c8bf"
STALE_PLUG = "plug_8ccaa2b1f8ee3875fe3a48c3ff222030"


def _require_node() -> None:
    if not node_path():
        pytest.skip("node is not installed; the panel does not need it at runtime")


def _quality_payload() -> dict:
    """dev.68-shaped /quality payload with the measured and stale plugs."""
    return {
        "timestamp": "2027-01-01T22:15:01.733062+00:00",
        "overall_score": 0.61,
        "channels": {
            PLUG: {
                "domain": "power",
                "unit": "W",
                "score": 0.98,
                "status": "good",
                "existing_quality": "good",
                "value_w": 0.0,
                "value_kwh": None,
                "reliability_factor": 0.98,
                "age_seconds": 1.57,
                "repeated": False,
                "sample_count": 41,
                "resolution_w": 0.1,
                "fresh": True,
                "issues": [f"{PLUG}: phase_unknown (topology phase unconfirmed)"],
            },
            STALE_PLUG: {
                "domain": "power",
                "unit": "W",
                "score": 0.0,
                "status": "missing",
                "existing_quality": "missing",
                "value_w": None,
                "value_kwh": None,
                "reliability_factor": 0.0,
                "age_seconds": 193548.9,
                "repeated": False,
                "sample_count": 0,
                "resolution_w": None,
                "fresh": False,
                "issues": [f"{STALE_PLUG}: missing_sample (no sample in window)"],
            },
        },
        "issues": [
            f"{PLUG}: phase_unknown (topology phase unconfirmed)",
            f"{STALE_PLUG}: missing_sample (no sample in window)",
        ],
        "endpoints_enabled": 2,
        "endpoints_with_sample": 1,
        "endpoints_stale": 0,
        "endpoints_missing": 1,
    }


def _value_of_row_program(value_expr: str, resolution_expr: str = "0.1") -> str:
    return (
        "import { qualityChannelRow } from './view-quality.js';\n"
        "const row = qualityChannelRow('plug_x', { status: 'good', "
        f"value_w: {value_expr}, resolution_w: {resolution_expr}, "
        "value_kwh: null, score: 0.98, issues: [] });\n"
        "const walk = (n, out = []) => { out.push(n); "
        "for (const c of n.children || []) if (c instanceof Node) walk(c, out); return out; };\n"
        "const value = walk(row)"
        ".filter((n) => String(n.className || '').split(/\\s+/).includes('stat-hint'))"
        ".map((n) => n.textContent).join('|');\n"
        "console.log(JSON.stringify({ value }));\n"
    )


@pytest.mark.parametrize("expr", ["0", "0.0", "-0.0"])
def test_exact_zero_quality_value_renders_zero_not_below_resolution(expr: str) -> None:
    _require_node()
    out = run_esm(_value_of_row_program(expr), shim=EVENT_DOM_SHIM)
    assert out["value"] == "0.00 W", (expr, out)


def test_quality_value_classification_positive_tiny_resolution_and_absent() -> None:
    _require_node()
    program = (
        "import { qualityChannelRow } from './view-quality.js';\n"
        "const labels = () => [];\n"
        "const row = (ch) => qualityChannelRow('plug_x', ch, labels);\n"
        "const valueOf = (r) => {\n"
        "  const walk = (n, out = []) => { out.push(n); "
        "for (const c of n.children || []) if (c instanceof Node) walk(c, out); return out; };\n"
        "  return walk(r)"
        ".filter((n) => String(n.className || '').split(/\\s+/).includes('stat-hint'))"
        ".map((n) => n.textContent).join('|');\n"
        "};\n"
        "const out = {\n"
        "  zero: valueOf(row({ status: 'good', value_w: 0.0, resolution_w: 0.1 })),\n"
        "  tiny: valueOf(row({ status: 'good', value_w: 0.004, resolution_w: 0.1 })),\n"
        "  tiny_milli: valueOf(row({ status: 'good', value_w: 0.0004, resolution_w: 0.001 })),\n"
        "  small: valueOf(row({ status: 'good', value_w: 0.3, resolution_w: 0.1 })),\n"
        "  absent: valueOf(row({ status: 'missing', value_w: null, resolution_w: null })),\n"
        "  undefined_value: valueOf(row({ status: 'missing' })),\n"
        "};\n"
        "console.log(JSON.stringify(out));\n"
    )
    out = run_esm(program, shim=EVENT_DOM_SHIM)
    assert out["zero"] == "0.00 W", out
    assert out["tiny"] == "<0.01 W", out
    assert out["tiny_milli"] == "<0.001 W", out
    assert out["small"] == "0.30 W", out
    assert out["absent"] == "—", out
    assert out["undefined_value"] == "—", out


def test_quality_page_measured_plug_zero_watts_reads_0_00_w_not_below_resolution() -> None:
    _require_node()
    quality = _quality_payload()
    program = (
        _FETCH
        + _WALK
        + "import { renderQuality } from './view-quality.js';\n"
        + f"Object.assign(__api, {lit({'/quality': quality})});\n"
        + "const root = document.createElement('div'); document.body.append(root);\n"
        + "await renderQuality(root, new AbortController().signal);\n"
        + "const rows = walk(root).filter((n) => hasClass(n, 'qchannel'));\n"
        + "const valueOf = (row) => walk(row)"
        + ".filter((n) => hasClass(n, 'stat-hint'))"
        + ".map((n) => n.textContent).join('|');\n"
        + f"const plug = rows.find((n) => n.textContent.includes({lit(PLUG)}));\n"
        + f"const stale = rows.find((n) => n.textContent.includes({lit(STALE_PLUG)}));\n"
        + "console.log(JSON.stringify({ \n"
        + "  plug: plug ? valueOf(plug) : null,\n"
        + "  stale: stale ? valueOf(stale) : null,\n"
        + "  text: root.textContent,\n"
        + "}));\n"
    )
    out = run_esm(program, shim=_SHIM)
    assert out["plug"] == "0.00 W", out
    assert out["stale"] == "—", out
    assert "<0.01 W" not in out["text"], out["text"][:1200]
    assert "0.00 W" in out["text"], out["text"][:1200]
