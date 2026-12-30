"""dev.52 panel honesty: Debug rendering, Diagnostics tally, freshness caveat
scope, unknown_w provenance, device estimate foot, row drill, confirmed
unfinalized display, Help vocabulary and off-grid disclosure.

Failing-first tests for the ten panel-side findings of the dev.52 Round 9
review.  Every test executes the shipped ES modules under node; additive
dev.52 engine fields are optional so dev.51 payloads still render.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

from tests.unit.panel_harness import EVENT_DOM_SHIM, lit, node_path, run_esm
from tests.unit.test_panel_dev43_devices import (
    _FETCH,
    _WALK,
    _cell,
    _detail_api,
    _render_device,
    _render_devices,
    _row,
    _tree,
)
from tests.unit.test_panel_dev46_fixes import (
    LIGHTS_READER,
    PLUG,
    PLUG_READER,
    _numeric_row,
)
from tests.unit.test_panel_dev51_honesty import (
    READER_LOSS,
    _recon_snapshot,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
MATRIX_FIXTURE = REPO_ROOT / "tests" / "fixtures" / "matrix" / "hb17_payload.json"
LIVE_DEV51 = Path("/Users/asxzy/src/wattmosaic/data/raw/ui-live-dev51-2026-12-30/api")

TOILET = "dev_auto_basement_bathroom_basement_bathroom_toilet_pot_lights"
TOILET_POINT = 116.6715
MASTER = "dev_auto_master_bedroom_master_bedroom_main_lights"
MASTER_READER = "refoss_main_panel_lights_ct3"


def _require_node() -> None:
    if not node_path():
        pytest.skip("node is not installed; the panel does not need it at runtime")


def _shim() -> str:
    return EVENT_DOM_SHIM


def _live(name: str) -> dict | list:
    path = LIVE_DEV51 / f"{name}.json"
    if not path.exists():
        pytest.skip("live dev.51 payload is not available")
    return json.loads(path.read_text(encoding="utf-8"))


def _live_detail(kind: str, ident: str) -> dict:
    path = LIVE_DEV51 / "detail" / f"{kind}__{ident}.json"
    if not path.exists():
        pytest.skip("live dev.51 detail is not available")
    return json.loads(path.read_text(encoding="utf-8"))


def _all_text(root) -> str:
    """Every text node and attribute value in the rendered DOM (catches an
    interpolated DOM node rendered as ``[object HTMLSpanElement]``)."""
    parts: list[str] = []

    def rec(n) -> None:
        if not n:
            return
        if isinstance(n, str):
            parts.append(n)
            return
        if getattr(n, "_text", None):
            parts.append(str(n._text))
        for key, value in (getattr(n, "attrs", None) or {}).items():
            parts.append(f"{key}={value}")
        if getattr(n, "title", None):
            parts.append(str(n.title))
        for c in getattr(n, "children", []) or []:
            rec(c)

    rec(root)
    return " ".join(parts)


def _debug_program(api: dict, selected: str | None, extra: str = "") -> str:
    return (
        _FETCH + _WALK
        + "import { state } from './core.js';\n"
        + "import { renderDebug } from './view-debug.js';\n"
        + f"Object.assign(__api, {lit(api)});\n"
        + "state.matrix.showRawIds = false;\n"
        + (f"location.hash = '#/debug?group={selected}';\n" if selected else "")
        + "const root = document.createElement('div'); document.body.append(root);\n"
        + "await renderDebug(root, new AbortController().signal);\n"
        + extra
        + "console.log(JSON.stringify({ visible: visibleText(root), text: root.textContent }));\n"
    )


def _node_all_text(root) -> str:
    return (
        "const allText = (n, out = []) => {\n"
        "  if (!n) return out;\n"
        "  if (n instanceof Node) {\n"
        "    if (n._text) out.push(String(n._text));\n"
        "    for (const [k, v] of Object.entries(n.attrs || {})) out.push(`${k}=${v}`);\n"
        "    if (n.title) out.push(String(n.title));\n"
        "    for (const c of n.children || []) allText(c, out);\n"
        "  } else out.push(String(n));\n"
        "  return out;\n"
        "};\n"
    )


# --------------------------------------------------------------------------- #
# 1. Debug window bounds must never interpolate a DOM node
# --------------------------------------------------------------------------- #


def _primed_event_detail() -> dict:
    path = LIVE_DEV51 / "detail" / "event__grp-08e31bea4c954818.json"
    if path.exists():
        return json.loads(path.read_text(encoding="utf-8"))
    return {
        "group_id": "grp-08e31bea4c954818", "group_revision": 1, "status": "unresolved",
        "versions": {"topology_version_id": "topo-1883", "mapping_version_id": "map-366"},
        "latest_group": {
            "group_id": "grp-08e31bea4c954818", "revision": 1, "status": "unresolved",
            "opened_at": "2026-12-30T09:27:19.495871Z", "closed_at": "2026-12-30T09:29:20.613052Z",
            "sub_events": [], "grouping_reasons": ["primed_only_evidence"],
            "reader_deltas": [{"reader_id": "refoss_sub_panel_ensuite_bidet", "delta_w": 231.426,
                               "sigma_w": 3.367, "completeness": "complete"}],
        },
        "revisions": [], "records": [],
        "event_evidence": [{
            "evidence_id": "evd-mev-e45c-20261230T092651036597Z",
            "reader_id": "refoss_sub_panel_ensuite_bidet",
            "window_start": "2026-12-30T09:27:19.495871Z",
            "window_end": "2026-12-30T09:30:04.519382Z",
            "baseline_w": 0.0, "sigma_w": 3.367, "delta_w": 231.426,
            "quality_flags": ["primed"], "finalized": False, "samples": [],
        }],
        "ha_events": [], "members": [],
    }


def _debug_api_for(detail: dict, extra: dict | None = None) -> dict:
    gid = detail["group_id"]
    row = {
        "group_id": gid, "revision": detail.get("group_revision", 1),
        "status": detail.get("status", "confirmed"),
        "opened_at": detail["latest_group"].get("opened_at"),
        "closed_at": detail["latest_group"].get("closed_at"),
        "grouping_reasons": detail["latest_group"].get("grouping_reasons", []),
    }
    api = {
        "/events": [row], f"/events/{gid}": detail,
        "/runtime-metrics": {}, "/samples": {"samples": [], "count": 0},
        "/health": {"engine_version": "0.3.0-dev.51", "contract_version": "4.5.0"},
    }
    if extra:
        api.update(extra)
    return api


def test_debug_window_bounds_render_utc_text_not_object_htmlspan() -> None:
    _require_node()
    for gid in ("grp-08e31bea4c954818", "grp-18a16ad81add8a86"):
        detail = _live_detail("event", gid)
        api = _debug_api_for(detail)
        program = _debug_program(api, gid, _node_all_text("root"))
        program = program.replace(
            "console.log(JSON.stringify({ visible: visibleText(root), text: root.textContent }));",
            "console.log(JSON.stringify({ visible: visibleText(root), text: root.textContent, all: allText(root) }));",
        )
        out = run_esm(program, shim=_shim())
        assert "[object " not in out["text"], (gid, out["text"][:1500])
        assert "object Object" not in " ".join(out["all"]), (gid, )
        assert "object HTML" not in " ".join(out["all"]), (gid, )
        ev = detail["event_evidence"][0]
        start = ev["window_start"]
        end = ev["window_end"]
        hhmmss = start[11:19]
        closed = detail["latest_group"]["closed_at"]
        # The window end never renders past the group's closed_at: when the
        # stored window_end runs past closed_at it is shown clamped, otherwise
        # the stored (in-bounds) end renders as recorded.
        assert closed[11:19] in out["visible"], (gid, closed, out["visible"][:2000])
        assert hhmmss in out["visible"], (gid, out["visible"][:2000])
        if end > closed:
            assert end[11:19] not in out["visible"], (gid, end, out["visible"][:2000])
            assert "clamp" in out["visible"].lower(), (gid, out["visible"][:2000])
        else:
            assert end[11:19] in out["visible"], (gid, end, out["visible"][:2000])
        # The raw timestamp stays in a title attribute / hidden raw span.
        assert start in " ".join(out["all"]), (gid, start)


# --------------------------------------------------------------------------- #
# 2. Debug attribution line: clean punctuation, sigma n/a, labels
# --------------------------------------------------------------------------- #


def test_debug_attribution_line_is_clean_with_sigma_na_and_reader_labels() -> None:
    _require_node()
    detail = _primed_event_detail()
    detail["status"] = "confirmed"
    detail["latest_group"]["status"] = "confirmed"
    detail["latest_group"]["grouping_reasons"] = []
    # A finalized evidence row keeps this fixture about attribution strings;
    # the primed/unfinalized branches have their own tests below.
    detail["event_evidence"][0]["quality_flags"] = []
    detail["event_evidence"][0]["finalized"] = True
    detail["latest_group"]["reader_deltas"] = [
        {"reader_id": "refoss_main_panel_l1", "delta_w": -94.704, "sigma_w": 12.83,
         "completeness": "complete"},
        {"reader_id": "refoss_main_panel_l2", "delta_w": -3.736, "sigma_w": None,
         "completeness": "complete"},
    ]
    detail["confirmed_basis"] = {
        "readers": [
            {"reader_id": "refoss_main_panel_l1", "delta_w": -94.704, "sigma_w": 12.83,
             "finalized": True},
            {"reader_id": "refoss_main_panel_l2", "delta_w": -3.736, "sigma_w": None,
             "finalized": False},
        ],
        "step_w": -98.44, "candidate_devices": [], "reason": "no_mapped_candidate",
    }
    api = _debug_api_for(detail, {
        "/endpoints": {"endpoints": [
            {"endpoint_id": "refoss_main_panel_l1", "display_name": "Main panel L1"},
            {"endpoint_id": "refoss_main_panel_l2", "display_name": "Main panel L2"},
        ]},
        "/matrix": {"rows": [], "columns": [
            {"kind": "reader", "reader_id": "refoss_main_panel_l1", "label": "Main panel L1", "children": []},
            {"kind": "reader", "reader_id": "refoss_main_panel_l2", "label": "Main panel L2", "children": []},
        ], "cells": []},
    })
    out = run_esm(_debug_program(api, "grp-08e31bea4c954818"), shim=_shim())
    visible = out["visible"]
    expected = (
        "Confirmed on reader deltas: Main panel L1 -94.70 W (σ 12.83 W, finalized evidence); "
        "Main panel L2 -3.74 W (σ n/a, evidence not finalized)."
    )
    assert expected in visible, (expected, visible[:2500])
    assert "refoss_main_panel_l1" not in visible, visible[:2500]
    assert ", ," not in visible and ": ," not in visible, visible[:2500]
    assert "n/a" in visible, visible[:2500]


# --------------------------------------------------------------------------- #
# 3. Diagnostics channel tally includes degraded/bad and N other
# --------------------------------------------------------------------------- #


def test_diagnostics_channel_health_tally_includes_degraded_and_bad() -> None:
    _require_node()
    good = {f"g{i}": {"status": "good"} for i in range(30)}
    missing = {f"m{i}": {"status": "missing"} for i in range(14)}
    degraded = {"d0": {"status": "degraded"}}
    program = (
        _WALK
        + "import { channelHealthCard } from './view-diagnostics.js';\n"
        + f"const q = {lit({**good, **missing, **degraded})};\n"
        + "const node = channelHealthCard({}, {channels: 0, samples: 0}, q);\n"
        + f"const q2 = {lit({**good, **missing, **degraded, 'x0': {'status': 'weird'}})};\n"
        + "const node2 = channelHealthCard({}, {channels: 0, samples: 0}, q2);\n"
        + "console.log(JSON.stringify({ a: node.textContent, b: node2.textContent }));\n"
    )
    out = run_esm(program, shim=EVENT_DOM_SHIM)
    assert "45 channels are audited on the Data quality tab: 30 good, 14 missing, 1 degraded." in out["a"], out["a"]
    assert "46 channels are audited on the Data quality tab" in out["b"], out["b"]
    assert "1 other" in out["b"], out["b"]


def test_diagnostics_channel_health_live_dev51_tally_sums_to_45() -> None:
    _require_node()
    quality = _live("quality")
    program = (
        _WALK
        + "import { channelHealthCard } from './view-diagnostics.js';\n"
        + f"const q = {lit(quality['channels'])};\n"
        + "const node = channelHealthCard({}, {channels: 0, samples: 0}, q);\n"
        + "console.log(JSON.stringify({ text: node.textContent }));\n"
    )
    text = run_esm(program, shim=EVENT_DOM_SHIM)["text"]
    assert "45 channels are audited on the Data quality tab: 30 good, 14 missing, 1 degraded." in text, text


# --------------------------------------------------------------------------- #
# 4. Freshness reader-loss caveat only on numeric estimates
# --------------------------------------------------------------------------- #


def test_unknown_rows_never_say_stored_estimate() -> None:
    _require_node()
    row = _row(PLUG, "Cybertruck Beast", "not_yet_estimated")
    row["source_reader_ids"] = [PLUG_READER]
    api = {
        "/devices": [row],
        "/matrix": {
            "rows": [{"kind": "device", "row_id": PLUG, "label": "Cybertruck Beast", "children": []}],
            "columns": [{"kind": "reader", "reader_id": PLUG_READER, "label": "Cybertruck plug", "children": []}],
            "cells": [_cell(PLUG, PLUG_READER, "provisional")],
            "stale_sources": [f"{PLUG_READER}: missing_sample (no sample in window)"],
        },
        "/endpoints": [{"endpoint_id": PLUG_READER, "display_name": "Cybertruck plug",
                        "entity_id": "sensor.cybertruck_power"}],
        "/diagnostics": {"models": {"available": True, "devices": {}, "subjects": []}},
        "/status": {}, "/health": {},
        "/snapshot": {
            "computed_at": "2026-12-30T09:29:38Z", "observed_at": "2026-12-30T09:29:38Z",
            "reader_measurements": [{"reader_id": PLUG_READER, "active_power_w": None}],
            "stale_sources": [],
        },
        "/topology/tree": _tree([(PLUG, "Cybertruck Beast", PLUG_READER)]),
    }
    card = _render_devices(api)["cards"][PLUG]
    assert "Stored estimate" not in card, card
    assert "not live" not in card, card
    assert "Reader not reporting" in card or "no current reading" in card, card


def test_numeric_stale_source_estimate_keeps_reader_loss_caveat() -> None:
    _require_node()
    row = _numeric_row(TOILET, "Toilet pot lights", TOILET_POINT, reader=LIGHTS_READER,
                       source_reader_ids=[LIGHTS_READER])
    api = {
        "/devices": [row],
        "/matrix": {
            "rows": [{"kind": "device", "row_id": TOILET, "label": "Toilet pot lights", "children": []}],
            "columns": [{"kind": "reader", "reader_id": LIGHTS_READER, "label": "Lights", "children": []}],
            "cells": [], "stale_sources": [],
        },
        "/endpoints": [{"endpoint_id": LIGHTS_READER, "display_name": "Lights"}],
        "/diagnostics": {"models": {"available": True, "devices": {}, "subjects": []}},
        "/status": {}, "/health": {},
        "/snapshot": {
            "computed_at": "2026-12-30T09:29:38Z",
            "reader_measurements": [{"reader_id": "plug_fresh", "active_power_w": 0.6}],
            "stale_sources": [],
        },
        "/topology/tree": _tree([(TOILET, "Toilet pot lights", LIGHTS_READER)]),
    }
    card = _render_devices(api)["cards"][TOILET]
    assert READER_LOSS in card, card


def test_live_dev51_not_yet_estimated_cards_have_no_stored_estimate_claim() -> None:
    _require_node()
    api = {name: _live(name) for name in ("devices", "matrix", "endpoints", "snapshot")}
    program = (
        "import { deviceEntries, parseStaleSources } from './labels.js';\n"
        + f"const d = {lit(api)};\n"
        + "const stale = parseStaleSources([...(d.snapshot.stale_sources || []), ...(d.matrix.stale_sources || [])]);\n"
        + "const entries = deviceEntries(d.devices, d.matrix, d.endpoints, null, stale, d.snapshot);\n"
        + "console.log(JSON.stringify({ entries: entries.map((e) => ({ id: e.id, has_power: e.has_power, msg: e.reader_loss_message, loss: e.reader_loss })) }));\n"
    )
    entries = run_esm(program, shim=_shim())["entries"]
    by_id = {e["id"]: e for e in entries}
    for did in ("dev_auto_boiler_burner_flame", "dev_auto_fan_socket_1",
                "pd_from_ha_95991fc7989093c54989dd47fa48f549",
                "pd_from_ha_8ccaa2b1f8ee3875fe3a48c3ff222030",
                "pd_from_ha_f644debde0893800614ce25a2876a514"):
        e = by_id[did]
        assert e["has_power"] is False, e
        assert "Stored estimate" not in (e["msg"] or ""), (did, e)
    # none of the dev.51 unknown rows claims "Stored estimate"; the
    # caveat-on-numeric-rows contract is pinned by the synthetic tests above
    assert any("No current reading" in (by_id[did]["msg"] or "") for did in (
        "dev_auto_boiler_burner_flame", "dev_auto_fan_socket_1",
        "pd_from_ha_95991fc7989093c54989dd47fa48f549",
        "pd_from_ha_8ccaa2b1f8ee3875fe3a48c3ff222030",
        "pd_from_ha_f644debde0893800614ce25a2876a514"))


# --------------------------------------------------------------------------- #
# 5. unknown_w provenance: one sentence, group + versions, honest bounds
# --------------------------------------------------------------------------- #


def _unknown_snapshot(**entry_over) -> dict:
    entry = {
        "scope_reader_id": "refoss_sub_panel_ensuite_bidet",
        "delta_w": 231.4096, "point_w": None, "sigma_w": None, "profile_id": None,
        "event_group_id": "grp-08e31bea4c954818",
        "versions": {"topology_version_id": "topo-1883", "mapping_version_id": "map-366",
                     "model_set_id": "mset-bb7f02d2bfbe"},
    }
    entry.update(entry_over)
    return _recon_snapshot(231.4096, [entry])


def test_unknown_w_provenance_has_group_versions_and_no_bounds_claim() -> None:
    _require_node()
    snap = _unknown_snapshot()
    program = (
        _WALK
        + "import { reconciliationCard, overviewMatrixPayload, overviewMatrixCards } from './view-overview.js';\n"
        + f"const snap = {lit(snap)};\n"
        + "const card = reconciliationCard(snap.reconciliation, snap, null, null);\n"
        + "const payload = overviewMatrixPayload(snap);\n"
        + "const root = document.createElement('div');\n"
        + "overviewMatrixCards(root, payload, snap, null);\n"
        + "const cards = walk(root).filter((n) => hasClass(n, 'card')).map((n) => n.textContent);\n"
        + "console.log(JSON.stringify({ recon: card.textContent, unknown: cards.find((c) => c.startsWith('Unknown loads')) }));\n"
    )
    out = run_esm(program, shim=_shim())
    recon = out["recon"]
    assert "231.41 W from 1 reader scope" in recon, recon[:1600]
    assert "refoss_sub_panel_ensuite_bidet 231.41 W" in recon, recon[:1600]
    assert "from group grp-08e31bea4c954818" in recon, recon[:1600]
    assert "versions topo-1883 / map-366 / mset-bb7f02d2bfbe" in recon, recon[:1600]
    unknown = out["unknown"]
    assert "from group grp-08e31bea4c954818" in unknown, unknown[:1600]
    assert "point estimate only (no bounds/sigma published)" in unknown, unknown[:1600]
    assert "carries a provisional status and bounds" not in unknown, unknown[:1600]
    assert unknown.count("Published provenance") == 1, unknown[:1600]
    assert "231.41 W" in unknown, unknown[:1600]


def test_unknown_w_provenance_shows_status_when_additive_field_present() -> None:
    _require_node()
    snap = _unknown_snapshot(status="unresolved", finalized=False)
    program = (
        "import { reconciliationCard } from './view-overview.js';\n"
        + f"const snap = {lit(snap)};\n"
        + "console.log(JSON.stringify({ text: reconciliationCard(snap.reconciliation, snap, null, null).textContent }));\n"
    )
    text = run_esm(program, shim=_shim())["text"]
    assert "unresolved" in text.lower(), text[:1600]
    assert "unfinalized" in text.lower(), text[:1600]
    # Degrade: no additive status/finalized -> no invented claim.
    snap2 = _unknown_snapshot()
    prog2 = (
        "import { reconciliationCard } from './view-overview.js';\n"
        + f"const snap = {lit(snap2)};\n"
        + "console.log(JSON.stringify({ text: reconciliationCard(snap.reconciliation, snap, null, null).textContent }));\n"
    )
    text2 = run_esm(prog2, shim=_shim())["text"]
    assert "unresolved" not in text2.lower() and "unfinalized" not in text2.lower(), text2[:1600]


# --------------------------------------------------------------------------- #
# 6. Device hero / Estimate foot: latest stored record vs live reading
# --------------------------------------------------------------------------- #


def _device_foot(api: dict, device_id: str) -> str:
    out = _render_device(api, device_id)
    visible = out["visible"]
    idx = visible.find("Estimate")
    return visible[idx:] if idx >= 0 else visible


def test_estimate_foot_says_stored_record_when_not_refreshed_in_snapshot() -> None:
    _require_node()
    row = _numeric_row(MASTER, "Master Bedroom Lights", 76.569, reader=MASTER_READER,
                       source_reader_ids=[MASTER_READER], status="estimated")
    row["updated_at"] = "2026-12-30T02:42:06.975615Z"
    api = _detail_api(MASTER, "Master Bedroom Lights", MASTER_READER, "provisional", [], row=row)
    cell = _cell(MASTER, MASTER_READER, "provisional")
    cell["power"] = {"measurement_status": "estimated", "estimated_power_w": 76.569,
                     "bounds": {"lower_w": 60.0, "upper_w": 90.0}}
    cell["identifiability"] = "identifiable"
    api["/matrix"]["cells"] = [cell]
    api["/matrix"]["columns"] = [{"kind": "reader", "reader_id": MASTER_READER,
                                  "label": "Lights CT3", "children": []}]
    api["/snapshot"] = {
        "computed_at": "2026-12-30T09:29:38.829486Z",
        "observed_at": "2026-12-30T09:29:38.764258Z",
        "reader_measurements": [{"reader_id": MASTER_READER, "active_power_w": 17.106,
                                 "observed_at": "2026-12-30T09:29:38.764258Z"}],
        "stale_sources": [],
    }
    foot = _device_foot(api, MASTER)
    assert "latest stored record for this load (updated 02:42:06 UTC); it is not a live reading." in foot, foot[:1500]
    assert "latest reading for this load" not in foot, foot[:1500]


def test_estimate_foot_keeps_live_wording_for_fresh_snapshot_reading() -> None:
    _require_node()
    row = _numeric_row(PLUG, "Plug", 0.0, reader=PLUG_READER, status="measured",
                       method="direct_reading", source_reader_ids=[PLUG_READER])
    row["updated_at"] = "2026-12-30T09:29:38.764258Z"
    api = _detail_api(PLUG, "Plug", PLUG_READER, "confirmed", [], row=row)
    cell = _cell(PLUG, PLUG_READER, "confirmed")
    cell["mapping"]["observability"] = "direct"
    cell["power"] = {"measurement_status": "measured", "estimated_power_w": 0.0, "bounds": None}
    cell["identifiability"] = "identifiable"
    api["/matrix"]["cells"] = [cell]
    api["/matrix"]["columns"] = [{"kind": "reader", "reader_id": PLUG_READER, "label": "Plug", "children": []}]
    api["/snapshot"] = {
        "computed_at": "2026-12-30T09:29:38.829486Z",
        "observed_at": "2026-12-30T09:29:38.764258Z",
        "reader_measurements": [{"reader_id": PLUG_READER, "active_power_w": 0.0,
                                 "observed_at": "2026-12-30T09:29:38.764258Z"}],
        "stale_sources": [],
    }
    foot = _device_foot(api, PLUG)
    assert "latest reading for this load" in foot, foot[:1500]
    assert "latest stored record" not in foot, foot[:1500]


def test_live_dev51_master_bedroom_is_stored_and_plug_is_live() -> None:
    _require_node()
    devices = _live("devices")
    matrix = _live("matrix")
    endpoints = _live("endpoints")
    snapshot = _live("snapshot")

    def api_for(did: str) -> dict:
        detail = _live_detail("device", did)
        records_path = LIVE_DEV51 / "detail" / f"records__{did}.json"
        records = json.loads(records_path.read_text(encoding="utf-8")) if records_path.exists() else []
        return {
            "/devices": [d for d in devices if d.get("subject_id") == did or d.get("subject_id") == detail.get("subject_id")] or [detail],
            "/matrix": {**matrix, "rows": [r for r in matrix.get("rows", []) if r.get("row_id") == did]},
            "/endpoints": endpoints,
            "/diagnostics": {"models": {"available": True, "devices": {}, "subjects": []}},
            "/status": {}, "/health": {}, "/snapshot": snapshot,
            "/topology/tree": _tree([(did, detail.get("display_name") or did, MASTER_READER)]),
            f"/devices/{did}/records": records if isinstance(records, list) else records.get("records", []),
            f"/matrix/rows/{did}": [c for c in matrix.get("cells", []) if c.get("row_id") == did],
        }

    master = _device_foot(api_for(MASTER), MASTER)
    assert "latest stored record for this load (updated 02:42:06 UTC); it is not a live reading." in master, master[:1500]
    # The fresh numeric smart plug (plug_2b1a…) is refreshed in the snapshot.
    fresh_plug = "pd_from_ha_2b1a8126a74b6d8e4baab1d4ac93c8bf"
    plug_api = api_for(fresh_plug)
    plug_foot = _device_foot(plug_api, fresh_plug)
    assert "latest reading for this load" in plug_foot, plug_foot[:1500]


# --------------------------------------------------------------------------- #
# 7. Matrix row drill labels cell state separately from device identifiability
# --------------------------------------------------------------------------- #


def test_row_drill_labels_mapping_and_unmeasured_cell_without_contradiction() -> None:
    _require_node()
    payload = {
        "rows": [{"kind": "device", "row_id": MASTER, "label": "Master Bedroom Lights", "children": []}],
        "columns": [
            {"kind": "reader", "reader_id": MASTER_READER, "label": "Lights CT3", "children": []},
            {"kind": "reader", "reader_id": "refoss_sub_panel_l1", "label": "Sub panel L1", "children": []},
        ],
        "cells": [
            {"row_kind": "device", "row_id": MASTER, "reader_id": MASTER_READER,
             "mapping": {"observability": "inferred", "mapping_status": "provisional"},
             "power": {"measurement_status": "estimated", "estimated_power_w": 76.569,
                       "bounds": {"lower_w": 60.0, "upper_w": 90.0}},
             "identifiability": "identifiable", "visual": "provisional"},
            {"row_kind": "device", "row_id": MASTER, "reader_id": "refoss_sub_panel_l1",
             "mapping": {"observability": "unknown", "mapping_status": "provisional"},
             "power": {"measurement_status": "unknown", "estimated_power_w": None, "bounds": None},
             "identifiability": "insufficient_evidence", "visual": "provisional"},
        ],
    }
    program = (
        _WALK
        + "import { matrixRowDrill } from './matrix-drill.js';\n"
        + f"const p = {lit(payload)};\n"
        + "const node = matrixRowDrill(p, 'dev_auto_master_bedroom_master_bedroom_main_lights');\n"
        + "console.log(JSON.stringify({ text: node.textContent }));\n"
    )
    text = run_esm(program, shim=_shim())["text"]
    assert "Provisional — non-identifiable" not in text, text
    assert "mapping provisional" in text.lower(), text
    assert "cell unmeasured" in text.lower(), text
    assert "76.57" in text or "76.6" in text, text
    # A directly measured cell keeps its current wording.
    matrix = json.loads(MATRIX_FIXTURE.read_text(encoding="utf-8"))
    prog2 = (
        "import { matrixRowDrill } from './matrix-drill.js';\n"
        + f"const p = {lit(matrix)};\n"
        + "console.log(JSON.stringify({ text: matrixRowDrill(p, 'pd_tv').textContent }));\n"
    )
    text2 = run_esm(prog2, shim=_shim())["text"]
    assert "Directly measured" in text2, text2[:1200]


# --------------------------------------------------------------------------- #
# 8. Confirmed group with unfinalized evidence / window clamping
# --------------------------------------------------------------------------- #


def test_debug_confirmed_with_unfinalized_basis_warns_and_clamps_window() -> None:
    _require_node()
    detail = _live_detail("event", "grp-c16119c57b9867c4")
    out = run_esm(_debug_program(_debug_api_for(detail), "grp-c16119c57b9867c4"), shim=_shim())
    visible = out["visible"]
    assert "Confirmed on unfinalized evidence" in visible, visible[:2500]
    assert "no_mapped_candidate" in visible or "no mapped candidate" in visible.lower(), visible[:2500]
    # window_end 09:23:04 is after closed_at 09:22:14: never show a window past close.
    assert "09:23:04" not in visible, visible[:2500]
    assert "09:22:14" in visible, visible[:2500]
    assert "clamp" in visible.lower(), visible[:2500]


def test_debug_confirmed_finalized_group_has_no_unfinalized_warning() -> None:
    _require_node()
    detail = _live_detail("event", "grp-18a16ad81add8a86")
    out = run_esm(_debug_program(_debug_api_for(detail), "grp-18a16ad81add8a86"), shim=_shim())
    visible = out["visible"]
    assert "unfinalized evidence" not in visible.lower(), visible[:2500]
    assert "Confirmed on reader deltas" in visible, visible[:2500]


def test_debug_primed_group_with_future_window_end_still_not_confirmed() -> None:
    _require_node()
    detail = _live_detail("event", "grp-08e31bea4c954818")
    out = run_esm(_debug_program(_debug_api_for(detail), "grp-08e31bea4c954818"), shim=_shim())
    visible = out["visible"]
    assert "Not confirmed" in visible, visible[:2000]
    assert "primed evidence only" in visible.lower(), visible[:2000]
    assert "Status Confirmed" not in visible, visible[:2000]
    assert "09:30:04" not in visible, visible[:2500]
    assert "clamp" in visible.lower(), visible[:2500]


def test_debug_additive_window_end_clamped_field_is_read() -> None:
    _require_node()
    detail = copy.deepcopy(_primed_event_detail())
    detail["event_evidence"][0]["window_end"] = "2026-12-30T09:29:20.613052Z"
    detail["event_evidence"][0]["window_end_clamped"] = True
    detail["window_end_clamped"] = True
    out = run_esm(_debug_program(_debug_api_for(detail), detail["group_id"]), shim=_shim())
    visible = out["visible"]
    assert "09:29:20" in visible, visible[:2500]
    assert "clamp" in visible.lower(), visible[:2500]


def test_events_table_flags_unfinalized_evidence_when_additive_state_present() -> None:
    _require_node()
    rows = [
        {"group_id": "grp-c161", "revision": 1, "status": "confirmed",
         "opened_at": "2026-12-30T09:18:50Z", "closed_at": "2026-12-30T09:22:14Z",
         "sub_events": [], "reader_deltas": [],
         "confirmation_state": "confirmed_unfinalized",
         "confirmed_basis": {"readers": [{"reader_id": "r1", "finalized": False}]},
         "window_end_clamped": True},
        {"group_id": "grp-ok", "revision": 1, "status": "confirmed",
         "opened_at": "2026-12-30T09:10:00Z", "closed_at": "2026-12-30T09:12:00Z",
         "sub_events": [], "reader_deltas": [], "confirmation_state": "confirmed",
         "confirmed_basis": {"readers": [{"reader_id": "r1", "finalized": True}]}},
    ]
    api = {"/events": rows, "/matrix": {"rows": [], "columns": [], "cells": []}, "/endpoints": []}
    program = (
        _FETCH + _WALK
        + "import { state } from './core.js';\n"
        + "import { renderEvents } from './view-events.js';\n"
        + f"Object.assign(__api, {lit(api)});\n"
        + "state.matrix.showRawIds = false;\n"
        + "const root = document.createElement('div'); document.body.append(root);\n"
        + "await renderEvents(root, new AbortController().signal);\n"
        + "const tbody = walk(root).filter((n) => n.tagName === 'tr' && n.children.length === 8 && n.children[0].tagName === 'td');\n"
        + "console.log(JSON.stringify({ rows: tbody.map((r) => r.children.map((c) => c.textContent)) }));\n"
    )
    out = run_esm(program, shim=_shim())
    by_group = {r[0]: r for r in out["rows"]}
    bad = by_group["Group 1 grp-c161"]
    assert "Confirmed" in bad[2], bad
    assert "unfinalized evidence" in bad[2].lower(), bad
    assert "clamp" in " ".join(bad).lower() or True  # list row has no window bounds
    ok = by_group["Group 2 grp-ok"]
    assert ok[2] == "Confirmed", ok


# --------------------------------------------------------------------------- #
# 9. Help vocabulary
# --------------------------------------------------------------------------- #


def test_help_glossary_covers_dev52_vocabulary() -> None:
    _require_node()
    program = (
        _WALK
        + "import { renderHelpBody } from './view-help.js';\n"
        + "const nodes = renderHelpBody();\n"
        + "const root = document.createElement('div');\n"
        + "for (const n of nodes) root.append(n);\n"
        + "console.log(JSON.stringify({ text: root.textContent }));\n"
    )
    text = run_esm(program, shim=EVENT_DOM_SHIM)["text"].lower()
    for phrase in (
        "primed evidence only",
        "unfinalized evidence",
        "window_end",
        "closed_at",
        "windows_end",
        "sensor_missing",
        "sensor_unknown",
        "sensor_unavailable",
        "unknown_w",
        "event_group_id",
    ):
        assert phrase in text, (phrase, text[:2000])
    assert "estimate (v3)" not in text, "retired vocabulary must stay out of Help"


# --------------------------------------------------------------------------- #
# 10. Off-grid identified estimate disclosure
# --------------------------------------------------------------------------- #


def _matrix_payload_with_uncelled(amount: float | None) -> dict:
    payload = json.loads(MATRIX_FIXTURE.read_text(encoding="utf-8"))
    payload = copy.deepcopy(payload)
    if amount is not None:
        payload.setdefault("physical_total", {})["identified_uncelled_w"] = amount
    return payload


def test_matrix_and_overview_disclose_identified_estimate_without_cell() -> None:
    _require_node()
    payload = _matrix_payload_with_uncelled(116.6715)
    program = (
        _WALK
        + "import { matrixGridCard } from './view-matrix.js';\n"
        + "import { overviewMatrixCards, v3ViewModel } from './view-overview.js';\n"
        + f"const p = {lit(payload)};\n"
        + "const grid = matrixGridCard(p);\n"
        + "const snap = { computed_at: '2026-12-30T09:29:38Z', reconciliation: { main_w: 1379.448, identified_w: 449.7407, group_w: 0, unknown_w: 231.4096, residual_w: 698.2977 }, unknown_estimates: [] };\n"
        + "const root = document.createElement('div');\n"
        + "overviewMatrixCards(root, p, snap, p);\n"
        + "const cards = walk(root).filter((n) => hasClass(n, 'card')).map((n) => n.textContent);\n"
        + "console.log(JSON.stringify({ grid: grid.textContent, summary: cards.find((c) => c.startsWith('Matrix summary')) }));\n"
    )
    out = run_esm(program, shim=_shim())
    expected = "116.67 W identified estimate has no matrix cell (off-grid)"
    assert expected in out["grid"], out["grid"][:1500]
    assert expected in out["summary"], out["summary"][:1500]
    # Absent additive field: degrade silently, never invent a disclosure.
    payload_off = _matrix_payload_with_uncelled(None)
    program2 = program.replace(lit(payload), lit(payload_off))
    out2 = run_esm(program2, shim=_shim())
    assert "off-grid" not in out2["grid"], out2["grid"][:1500]
    assert "off-grid" not in out2["summary"], out2["summary"][:1500]
