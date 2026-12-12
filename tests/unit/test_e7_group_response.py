"""Several devices that fire together on one CT are one group in the response.

This is the engine-level end of ``tests/unit/test_e7_group_on_one_ct.py``: the
planner proves the group, and this file pins what ``discover_placements`` then
says about it.  Two things are easy to get wrong in a way that looks fine:

* the group total is the **measured step** the CT actually moved by, not a sum of
  per-member guesses -- the sum is the double count the group replaces;
* a grouped fixture is absent from ``accepted``, carries ``typical_w: null`` in
  ``ranked`` and does not reappear as a tier-B group member, so no second
  payload field contradicts the group's one number.

The recorder is a fake throughout: these tests never touch the network.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from wattmosaic_engine.config.settings import EngineConfig
from wattmosaic_engine.contracts import (
    EndpointKind,
    EndpointScope,
    MeasurementEndpoint,
    ScopeStatus,
)
from wattmosaic_engine.ingestion.ha_source import ConnectionState
from wattmosaic_engine.main import EngineCore
from wattmosaic_engine.storage.database import Database

BASELINE_W = 8.35
SCENE_W = 100.0
SOLO_W = 25.0
T0 = datetime(2026, 1, 1, tzinfo=UTC)


def _sample(at: datetime, value: Any) -> dict[str, Any]:
    return {"s": str(value), "lu": at.timestamp()}


def _fill(rows: list[dict[str, Any]], start: datetime, end: datetime, watts: float) -> None:
    moment = start + timedelta(seconds=20)
    while moment < end - timedelta(seconds=5):
        rows.append(_sample(moment, round(watts, 3)))
        moment += timedelta(seconds=30)


def _scene_history(*, extra_solo: bool = False) -> dict[str, list[dict[str, Any]]]:
    """Two lights on one 100 W scene, and optionally a third fixture of 25 W.

    The scene members report within the same instant, which is what one automation
    (a Zigbee group, a double-gang switch) does in the recorder.
    """
    start = datetime.now(UTC) - timedelta(hours=4)
    ct: list[dict[str, Any]] = [_sample(start, BASELINE_W)]
    first: list[dict[str, Any]] = [_sample(start, "off")]
    second: list[dict[str, Any]] = [_sample(start, "off")]
    third: list[dict[str, Any]] = [_sample(start, "off")]

    moment = start
    for _ in range(3):
        on_at = moment + timedelta(minutes=10)
        off_at = on_at + timedelta(minutes=3)
        _fill(ct, moment, on_at, BASELINE_W)
        first.append(_sample(on_at, "on"))
        second.append(_sample(on_at, "on"))
        _fill(ct, on_at, off_at, BASELINE_W + SCENE_W)
        first.append(_sample(off_at, "off"))
        second.append(_sample(off_at, "off"))
        moment = off_at

    if extra_solo:
        solo_at = moment + timedelta(minutes=10)
        solo_off = solo_at + timedelta(minutes=3)
        _fill(ct, moment, solo_at, BASELINE_W)
        third.append(_sample(solo_at, "on"))
        _fill(ct, solo_at, solo_off, BASELINE_W + SOLO_W)
        third.append(_sample(solo_off, "off"))
        moment = solo_off

    _fill(ct, moment, moment + timedelta(minutes=5), BASELINE_W)
    payload = {
        "sensor.ct1_power": ct,
        "light.island": first,
        "light.porch": second,
    }
    if extra_solo:
        payload["light.sconce"] = third
    return payload


class _Recorder:
    connected = True
    state = ConnectionState.CONNECTED
    last_event_at = None

    def __init__(self, payload: dict[str, list[dict[str, Any]]], names: dict[str, str]) -> None:
        self.payload = payload
        self.names = names

    async def state_snapshot(self) -> list[dict[str, Any]]:
        return [
            {"entity_id": entity_id, "state": "off", "attributes": {"friendly_name": name}}
            for entity_id, name in self.names.items()
        ]

    async def registries(self) -> dict[str, Any]:
        return {"entities": [], "devices": []}

    async def history(
        self,
        entity_ids: Any,
        *,
        start: datetime,
        end: datetime | None = None,
        include_attributes: bool = False,
        timeout_s: float | None = None,
    ) -> dict[str, list[dict[str, Any]]]:
        wanted = set(entity_ids)
        return {key: rows for key, rows in self.payload.items() if key in wanted}


def _endpoints() -> list[MeasurementEndpoint]:
    return [
        MeasurementEndpoint(
            endpoint_id="main",
            kind=EndpointKind.PANEL_MAIN,
            entity_id="sensor.main_power",
            scope=EndpointScope.PANEL_FEED,
            scope_status=ScopeStatus.CONFIRMED,
            enabled=True,
            created_at=T0,
        ),
        MeasurementEndpoint(
            endpoint_id="ct1",
            kind=EndpointKind.CT,
            entity_id="sensor.ct1_power",
            scope=EndpointScope.CIRCUIT,
            scope_status=ScopeStatus.CANDIDATE,
            enabled=True,
            created_at=T0,
        ),
    ]


def _core(
    tmp_path: Path,
    *,
    payload: dict[str, list[dict[str, Any]]],
    names: dict[str, str],
    auto_placement: bool = False,
) -> tuple[EngineCore, Database]:
    db = Database(tmp_path / "wm.db")
    core = EngineCore(
        EngineConfig(
            database_path=str(tmp_path / "wm.db"),
            ha_token="not-used",
            auto_placement=auto_placement,
        ),
        db,
    )
    core.hasource = _Recorder(payload, names)  # type: ignore[assignment]
    for endpoint in _endpoints():
        db.repos.entities.upsert_endpoint(endpoint)
    return core, db


def _scene_core(tmp_path: Path) -> tuple[EngineCore, Database]:
    return _core(
        tmp_path,
        payload=_scene_history(),
        names={"light.island": "Island Lights", "light.porch": "Porch Light"},
    )


def test_a_co_toggling_scene_is_one_response_group_at_the_measured_step(
    tmp_path: Path,
) -> None:
    """(device_1, device_2, ...) at watts X -- and X is the row's own step."""
    core, _ = _scene_core(tmp_path)

    result = asyncio.run(core.discover_placements(lookback_hours=24, apply=False))

    assert result["accepted"] == [], (
        "a scene step was measured once; crediting it to each member is the "
        f"double count; accepted={[(i['entity_id'], i['on_w']) for i in result['accepted']]!r}"
    )
    assert len(result["groups"]) == 1, result["groups"]
    group = result["groups"][0]
    assert group["source"] == "co_toggle"
    assert group["ct_id"] == "ct1"
    assert [member["entity_id"] for member in group["members"]] == [
        "light.island",
        "light.porch",
    ]
    assert all(member["estimated_w"] is None for member in group["members"])
    assert group["total_w"] == pytest.approx(SCENE_W, rel=0.2), (
        "the total must be the measured step on the row, not the sum of two "
        f"per-member guesses (which would be {2 * SCENE_W}); got {group['total_w']!r}"
    )
    # No aggregate fit produced this group, so its statistics are absent.
    assert group["r2"] is None and group["r2_margin"] is None and group["r2_null_p95"] is None


def test_the_credited_total_across_the_response_never_exceeds_the_step(
    tmp_path: Path,
) -> None:
    """One number per row: placements plus groups cannot claim more than was measured."""
    core, _ = _scene_core(tmp_path)

    result = asyncio.run(core.discover_placements(lookback_hours=24, apply=False))

    credited = sum(item["on_w"] for item in result["accepted"]) + sum(
        group["total_w"] for group in result["groups"]
    )
    assert credited <= SCENE_W + 1e-6, (
        f"credited {credited!r} W against a single {SCENE_W} W step; "
        f"accepted={result['accepted']!r} groups={result['groups']!r}"
    )


def test_no_ranked_row_claims_the_whole_shared_step(tmp_path: Path) -> None:
    """``ranked`` is evidence about the fixture, not a second wattage claim."""
    core, _ = _scene_core(tmp_path)

    result = asyncio.run(core.discover_placements(lookback_hours=24, apply=False))

    ranked = {entry["entity_id"]: entry for entry in result["ranked"]}
    assert set(ranked) == {"light.island", "light.porch"}
    for entity_id, entry in ranked.items():
        assert entry["placed"] is False, entry
        assert entry["typical_w"] is None, (
            "the row moved by the group's sum, so this fixture's own step was "
            f"never measured; {entity_id} claims {entry['typical_w']!r}"
        )
        assert entry["grouped_with"] == ["light.island", "light.porch"], entry
        assert entry["reason"], f"{entity_id} is absent from accepted with no reason"


def test_a_grouped_member_is_never_written_as_a_device(tmp_path: Path) -> None:
    """A group is evidence only: it never becomes a device, even when applied."""
    core, db = _core(
        tmp_path,
        payload=_scene_history(),
        names={"light.island": "Island Lights", "light.porch": "Porch Light"},
        auto_placement=True,
    )

    result = asyncio.run(core.discover_placements(lookback_hours=24, apply=True))

    assert result["groups"] and result["groups"][0]["total_w"] > 0.0
    assert result["accepted"] == []
    assert db.repos.entities.devices() == []
    assert [row for row in db.repos.entities.links() if row["declared_by"] == "discovery"] == []


def test_a_scene_plus_a_separable_fixture_reports_the_group_and_the_placement(
    tmp_path: Path,
) -> None:
    """The mixed row: the group total is the scene's step, not the row's range."""
    core, _ = _core(
        tmp_path,
        payload=_scene_history(extra_solo=True),
        names={
            "light.island": "Island Lights",
            "light.porch": "Porch Light",
            "light.sconce": "Sconce",
        },
    )

    result = asyncio.run(core.discover_placements(lookback_hours=24, apply=False))

    placed = {item["entity_id"]: item["on_w"] for item in result["accepted"]}
    assert "light.sconce" in placed, (placed, result["refused"])
    assert SOLO_W * 0.8 <= placed["light.sconce"] <= SOLO_W * 1.2, placed
    assert "light.island" not in placed and "light.porch" not in placed, placed
    (group,) = result["groups"]
    assert {member["entity_id"] for member in group["members"]} == {
        "light.island",
        "light.porch",
    }
    assert SCENE_W * 0.8 <= group["total_w"] <= SCENE_W * 1.2, (
        "the group total is the scene's own step; the row's whole range would "
        f"also include the separable fixture; got {group['total_w']!r}"
    )


def test_one_fixture_on_one_row_is_a_placement_and_no_group(tmp_path: Path) -> None:
    """A group of one is not a group; the single-device contract is untouched."""
    payload = _scene_history()
    # The second scene member never fires, so the row carries one fixture alone.
    payload["light.porch"] = [_sample(datetime.now(UTC) - timedelta(hours=4), "off")]
    core, _ = _core(
        tmp_path,
        payload=payload,
        names={"light.island": "Island Lights", "light.porch": "Porch Light"},
    )

    result = asyncio.run(core.discover_placements(lookback_hours=24, apply=False))

    assert result["groups"] == [], result["groups"]
    assert [item["entity_id"] for item in result["accepted"]] == ["light.island"]


def test_separately_switching_fixtures_are_never_grouped(tmp_path: Path) -> None:
    """The user's first case, and the guard the grouping must never swallow."""
    start = datetime.now(UTC) - timedelta(hours=4)
    ct: list[dict[str, Any]] = [_sample(start, BASELINE_W)]
    first: list[dict[str, Any]] = [_sample(start, "off")]
    second: list[dict[str, Any]] = [_sample(start, "off")]
    moment = start
    for _ in range(3):
        first_on = moment + timedelta(minutes=10)
        first_off = first_on + timedelta(minutes=3)
        _fill(ct, moment, first_on, BASELINE_W)
        first.append(_sample(first_on, "on"))
        _fill(ct, first_on, first_off, BASELINE_W + 60.0)
        first.append(_sample(first_off, "off"))

        second_on = first_off + timedelta(minutes=10)
        second_off = second_on + timedelta(minutes=3)
        _fill(ct, first_off, second_on, BASELINE_W)
        second.append(_sample(second_on, "on"))
        _fill(ct, second_on, second_off, BASELINE_W + 40.0)
        second.append(_sample(second_off, "off"))
        moment = second_off
    _fill(ct, moment, moment + timedelta(minutes=5), BASELINE_W)

    core, _ = _core(
        tmp_path,
        payload={"sensor.ct1_power": ct, "light.first": first, "light.second": second},
        names={"light.first": "First", "light.second": "Second"},
    )

    result = asyncio.run(core.discover_placements(lookback_hours=24, apply=False))

    assert result["groups"] == [], (
        "fixtures that switch separately are individually measurable, so a group "
        f"would discard real evidence; groups={result['groups']!r}"
    )
    placed = {item["entity_id"]: item["on_w"] for item in result["accepted"]}
    assert set(placed) == {"light.first", "light.second"}, (placed, result["refused"])
    assert 60.0 * 0.8 <= placed["light.first"] <= 60.0 * 1.2, placed
    assert 40.0 * 0.8 <= placed["light.second"] <= 40.0 * 1.2, placed


def test_a_grouped_fixture_is_not_also_a_tier_b_group_member(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One fixture, one wattage story: the measured group wins over the fit.

    Tier B's aggregate fit is the weaker claim (a long-window coefficient against
    the ranked path's single measured step), so it must yield -- exactly as it
    yields to a placed fixture.  Otherwise the response carries one fixture in two
    groups with two different totals.
    """

    class _FittedMember:
        def __init__(self, entity_id: str) -> None:
            self.entity_id = entity_id
            self.estimated_w = None

    class _FittedGroup:
        ct_id = "ct1"
        total_w = 363.8
        r2 = 0.79
        r2_null_p95 = 0.14
        r2_margin = 0.65
        individually_identifiable = False
        evidence = ("stub evidence",)

        def __init__(self, members: tuple[str, ...]) -> None:
            self.members = tuple(_FittedMember(member) for member in members)

    import sys
    import types

    from wattmosaic_engine.disaggregation.group_fit import _co_toggle_groups

    # Only ``fit_shared_rows`` is fake.  The real union-find is carried through so
    # the stub cannot accidentally disable the grouping this test contrasts
    # against; that is the whole point of the pairing.
    monkeypatch.setitem(
        sys.modules,
        "wattmosaic_engine.disaggregation.group_fit",
        types.SimpleNamespace(
            fit_shared_rows=lambda **_: (_FittedGroup(("light.island", "light.porch")),),
            _co_toggle_groups=_co_toggle_groups,
        ),
    )
    core, _ = _scene_core(tmp_path)

    result = asyncio.run(core.discover_placements(lookback_hours=24, apply=False))

    assert len(result["groups"]) == 1, result["groups"]
    group = result["groups"][0]
    assert group["source"] == "co_toggle"
    members = [member["entity_id"] for entry in result["groups"] for member in entry["members"]]
    assert sorted(members) == ["light.island", "light.porch"], members
    assert group["total_w"] == pytest.approx(SCENE_W, rel=0.2)
