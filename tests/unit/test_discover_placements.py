"""The ``discover_placements`` orchestration, end to end inside the engine.

``correlation`` decides *which CT row a switch is on* and ``auto_placement``
decides *whether that may become a device*; both have thorough unit tests.  What
had none was the step that joins them to the recorder and the configuration
store -- ``EngineCore.discover_placements``.  That gap mattered: while reviewing
this feature a hand-written replay returned ``accepted: []`` and looked exactly
like a regression, when the real fault was a malformed fixture.  The tests below
exercise the real method against a real ``Database``, so the wiring is pinned by
something that cannot be mis-typed into agreement.

Two fixture traps this file deliberately documents, because both silently defeat
correlation while looking like data:

* **A reading stamped at the transition is the new value.**  ``correlation``
  uses a strict ``<`` for the "before" sample.  A fixture that polls on the same
  cadence as it toggles therefore emits a sample *exactly* on each transition
  carrying the *old* value, and every step measures as zero.
* **The row must move *at* the transition, not before it.**  A helper that fills
  the "off" interval with "on" watts makes the row elevated throughout, so the
  transition shows no delta at all.

Both produce ``unresolved: no_row_responded`` and nothing else, which is why the
helpers below are written to keep readings strictly inside each interval.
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
    ServiceCommand,
    utcnow,
)
from wattmosaic_engine.devices.service import DeviceService
from wattmosaic_engine.disaggregation.auto_placement import auto_device_id
from wattmosaic_engine.ingestion.ha_source import (
    HISTORY_BOUNDARY_NUDGE,
    history_window_slices,
    merge_history_slices,
)
from wattmosaic_engine.main import EngineCore
from wattmosaic_engine.storage.database import Database

BASELINE_W = 8.35
FIXTURE_W = 19.57
SECOND_W = 13.39

#: Total cycles recorded.  Three independent on/off pairs is the default
#: corroboration minimum, so this is the smallest history that can be accepted.
CYCLES = 3


# --------------------------------------------------------------------------- #
# A recorded history that looks like continuous polling
# --------------------------------------------------------------------------- #


def _sample(at: datetime, value: Any, attributes: dict[str, Any] | None = None) -> dict:
    row: dict[str, Any] = {"s": str(value), "lu": at.timestamp()}
    if attributes is not None:
        row["a"] = attributes
    return row


def _fill(
    rows: list[dict],
    start: datetime,
    end: datetime,
    watts: float,
    *,
    jitter: bool = True,
) -> None:
    """Poll one row every 30 s, strictly *inside* ``(start, end)``.

    Staying off the endpoints is the whole point: a sample on a transition
    instant would be read as the post-transition value and the step would
    disappear.
    """
    moment = start + timedelta(seconds=20)
    index = 0
    while moment < end - timedelta(seconds=5):
        value = watts + ((0.004 if index % 2 else -0.004) if jitter else 0.0)
        rows.append(_sample(moment, round(value, 3)))
        moment += timedelta(seconds=30)
        index += 1


def _history(
    start: datetime,
    *,
    levels: tuple[float, ...] = (),
) -> dict[str, list[dict]]:
    """One CT row with two fixtures, and optional per-cycle dimmer levels.

    ``levels`` is a per-cycle brightness fraction for the *first* fixture; an
    empty tuple means the fixture reported no level at all (a plain switch).
    """
    ct: list[dict] = []
    first: list[dict] = []
    second: list[dict] = []
    ct.append(_sample(start, BASELINE_W))
    first.append(_sample(start, "off"))
    second.append(_sample(start, "off"))

    moment = start
    for cycle in range(CYCLES):
        on_first = moment + timedelta(minutes=10)
        off_first = on_first + timedelta(minutes=3)
        _fill(ct, moment, on_first, BASELINE_W)
        fraction = levels[cycle] if levels else None
        attrs = {"brightness": int(round(fraction * 255))} if fraction else None
        first.append(_sample(on_first, "on", attrs))
        _fill(ct, on_first, off_first, BASELINE_W + FIXTURE_W * (fraction or 1.0))
        first.append(_sample(off_first, "off", attrs))

        on_second = off_first + timedelta(minutes=6)
        off_second = on_second + timedelta(minutes=3)
        _fill(ct, off_first, on_second, BASELINE_W)
        second.append(_sample(on_second, "on"))
        _fill(ct, on_second, off_second, BASELINE_W + SECOND_W)
        second.append(_sample(off_second, "off"))
        moment = off_second

    # A trailing baseline so the final falling edge has a reading after it.
    _fill(ct, moment, moment + timedelta(minutes=5), BASELINE_W)

    for rows in (ct, first, second):
        rows.sort(key=lambda item: item["lu"])
    return {
        "sensor.ct1_power": ct,
        "light.first": first,
        "light.second": second,
    }


class _FakeSource:
    """Stands in for the HA WebSocket source; serves states, registries, history.

    ``history`` mirrors ``HASource.history`` including its time slicing (it uses
    the production ``history_window_slices`` / ``merge_history_slices`` helpers),
    so a discovery test sees the same number of recorder queries and the same
    seam behaviour as production.  A fake that returned the whole window in one
    payload would hide the very defect this mirrors.
    """

    connected = True

    def __init__(
        self,
        payload: dict[str, list[dict]],
        *,
        leaky: bool = False,
        states: list[dict[str, Any]] | None = None,
        registries: dict[str, Any] | None = None,
        fail_history: bool = False,
        fail_slice_at: int | None = None,
    ) -> None:
        self.payload = payload
        self.leaky = leaky
        self.fail_history = fail_history
        #: 1-based index of the slice that fails (e.g. 2 = the middle of three).
        self.fail_slice_at = fail_slice_at
        #: Set to make ``history`` fail the way a timeout or a dropped socket does.
        #: ``history`` returns ``{}`` for a failure by design, so the only way a
        #: caller can tell "the recorder is empty" from "the query did not finish"
        #: is this attribute -- mirroring ``HASource.last_history_error``.
        self.last_history_error: str | None = None
        #: One entry per ``history()`` call, as discovery makes it.
        self.calls: list[dict[str, Any]] = []
        #: One entry per recorder query actually issued (i.e. per time slice).
        self.slice_calls: list[dict[str, Any]] = []
        # Candidate population now comes from the *state snapshot* (contract §2),
        # not from the topology.  Default to the two fixtures the topology used
        # to declare so the historical assertions still describe the same run.
        self._states = (
            states
            if states is not None
            else [
                {"entity_id": "light.first", "state": "off", "attributes": {}},
                {"entity_id": "light.second", "state": "off", "attributes": {}},
            ]
        )
        self._registries = registries or {"entities": [], "devices": []}

    async def state_snapshot(self) -> list[dict[str, Any]]:
        return list(self._states)

    async def registries(self) -> dict[str, Any]:
        return dict(self._registries)

    async def history(
        self,
        entity_ids: Any,
        *,
        start: datetime,
        end: datetime | None = None,
        include_attributes: bool = False,
        timeout_s: float | None = None,
    ) -> dict[str, list[dict]]:
        end = end or utcnow()
        slices = history_window_slices(start, end)
        self.calls.append(
            {
                "entity_ids": list(entity_ids),
                "include_attributes": include_attributes,
                "timeout_s": timeout_s,
                "window_slices": len(slices),
            }
        )
        if self.fail_history:
            self.last_history_error = "TimeoutError: history query exceeded 30.0s"
            return {}
        self.last_history_error = None
        parts: list[dict[str, list[dict]]] = []
        for index, (slice_start, slice_end) in enumerate(slices, start=1):
            # Half-open slice bounds, exactly like HASource: the recorder's own
            # SQL is strict on both sides, hence the one-microsecond nudge.
            query_start = (
                slice_start if index == 1 else slice_start - HISTORY_BOUNDARY_NUDGE
            )
            self.slice_calls.append(
                {
                    "start": query_start,
                    "end": slice_end,
                    "include_attributes": include_attributes,
                }
            )
            if self.fail_slice_at == index:
                self.last_history_error = (
                    f"slice {index} of {len(slices)} "
                    f"[{slice_start.isoformat()}, {slice_end.isoformat()}) "
                    "failed: TimeoutError: recorder query exceeded its slice budget"
                )
                return {}
            if self.leaky:
                # A source that ignores the request and returns everything it has.
                # ``discover_placements`` must still reason only about the entities
                # the state snapshot offered as candidates.
                parts.append(dict(self.payload))
                continue
            wanted = set(entity_ids)
            part: dict[str, list[dict]] = {}
            for key, rows in self.payload.items():
                if key not in wanted:
                    continue
                kept = [
                    row
                    for row in rows
                    if query_start.timestamp() < float(row["lu"]) < slice_end.timestamp()
                ]
                if index == 1:
                    # Only the first slice asks for the start-time state; later
                    # slices would replay a stale value behind the previous
                    # slice's rows and invent a transition at the seam.
                    prior = [
                        row for row in rows if float(row["lu"]) <= query_start.timestamp()
                    ]
                    if prior and kept:
                        kept = [
                            {"s": prior[-1]["s"], "lu": query_start.timestamp()},
                            *kept,
                        ]
                if kept:
                    part[key] = kept
            parts.append(part)
        if len(parts) == 1:
            return parts[0]
        return merge_history_slices(parts)  # type: ignore[return-value]


# --------------------------------------------------------------------------- #
# Measurement endpoints and core
# --------------------------------------------------------------------------- #

T0 = datetime(2026, 1, 1, tzinfo=UTC)


def _endpoint(
    endpoint_id: str,
    entity_id: str,
    *,
    kind: EndpointKind = EndpointKind.CT,
    display_name: str | None = None,
) -> MeasurementEndpoint:
    main = kind == EndpointKind.PANEL_MAIN
    return MeasurementEndpoint(
        endpoint_id=endpoint_id,
        kind=kind,
        entity_id=entity_id,
        display_name=display_name,
        scope=EndpointScope.PANEL_FEED if main else EndpointScope.CIRCUIT,
        scope_status=ScopeStatus.CONFIRMED if main else ScopeStatus.CANDIDATE,
        enabled=True,
        created_at=T0,
    )


def _endpoints() -> list[MeasurementEndpoint]:
    """A panel main and one branch lighting circuit.

    No HA entity is linked to any device: contract §2 makes a declared entity
    ineligible for auto placement, and these tests are about the fixtures the
    *state snapshot* offers as candidates, not about re-placing an entity a
    person already linked.
    """
    return [
        _endpoint("main", "sensor.main_power", kind=EndpointKind.PANEL_MAIN),
        _endpoint("ct1", "sensor.ct1_power"),
    ]


def _core(
    tmp_path: Path,
    *,
    payload: dict[str, list[dict]] | None = None,
    auto_placement: bool = False,
    endpoints: list[MeasurementEndpoint] | None = None,
    leaky: bool = False,
    states: list[dict[str, Any]] | None = None,
    fail_history: bool = False,
    fail_slice_at: int | None = None,
) -> tuple[EngineCore, Database, _FakeSource]:
    db = Database(tmp_path / "wm.db")
    config = EngineConfig(
        database_path=str(tmp_path / "wm.db"),
        ha_token="not-used",
        auto_placement=auto_placement,
    )
    core = EngineCore(config, db)
    source = _FakeSource(
        payload if payload is not None else _history(_start()),
        leaky=leaky,
        states=states,
        fail_history=fail_history,
        fail_slice_at=fail_slice_at,
    )
    core.hasource = source  # type: ignore[assignment]
    service = DeviceService(db)
    for endpoint in endpoints if endpoints is not None else _endpoints():
        service.upsert_endpoint(endpoint)
    return core, db, source


def _auto_devices(db: Database) -> dict[str, dict[str, Any]]:
    return {
        row["device_id"]: row
        for row in db.repos.entities.devices()
        if row["device_id"].startswith("dev_auto_")
    }


def _discovered_links(db: Database) -> list[dict[str, Any]]:
    return [row for row in db.repos.entities.links() if row["declared_by"] == "discovery"]


def _start() -> datetime:
    # Comfortably inside the default lookback; the age horizon is measured from
    # the request time, which is ``utcnow()``.
    return datetime.now(UTC) - timedelta(hours=4)


# --------------------------------------------------------------------------- #
# The happy path
# --------------------------------------------------------------------------- #


def test_analysis_alone_writes_nothing(tmp_path: Path) -> None:
    """An explicit ``apply=False`` is a decision, not "unset".

    The stored opt-in is on, so only the request can keep this read-only --
    exactly the case where a caller asks "just tell me what you would do".
    """
    core, db, _ = _core(tmp_path, auto_placement=True)

    result = asyncio.run(core.discover_placements(lookback_hours=24, apply=False))

    assert result["applied"] is False
    assert db.repos.entities.devices() == []
    assert db.repos.entities.links() == []
    assert {item["entity_id"] for item in result["accepted"]} == {
        "light.first",
        "light.second",
    }
    # The frozen §3.3 shape always reports the version it analysed against; what
    # must *not* change is that nothing was written.
    assert result["topology_version"] == core._matrix_versions()["topology_version_id"]
    assert all(item["applied"] is False for item in result["accepted"])


def test_apply_none_is_read_only_even_when_the_opt_in_is_on(tmp_path: Path) -> None:
    """``apply`` defaults to false: only an explicit ``True`` may write.

    The stored opt-in is a *permission*, not an instruction (contract §3.1).  A
    caller that omits ``apply`` asked for an analysis, and an analysis writes
    nothing -- otherwise a status poll would silently create devices.
    """
    core, db, _ = _core(tmp_path, auto_placement=True)

    result = asyncio.run(core.discover_placements(lookback_hours=24, apply=None))

    assert result["applied"] is False
    assert db.repos.entities.devices() == []
    assert "apply" in result["detail"].lower()


def test_a_disabled_opt_in_is_reported_rather_than_silent(tmp_path: Path) -> None:
    """The plan is returned with a reason, so the UI can offer the switch."""
    core, db, _ = _core(tmp_path, auto_placement=False)

    result = asyncio.run(core.discover_placements(lookback_hours=24, apply=None))

    assert result["accepted"], "the analysis itself must still run"
    assert result["applied"] is False
    assert "disabled" in result["detail"]
    assert db.repos.entities.devices() == []


def test_an_explicit_apply_writes_the_devices(tmp_path: Path) -> None:
    """Writing needs the request's consent *and* the stored opt-in (contract §3.1).

    An applied placement writes v3 rows only: one Physical Device per fixture and
    a discovered ``load_state`` link from the fixture's entity to it.
    """
    core, db, _ = _core(tmp_path, auto_placement=True)

    result = asyncio.run(core.discover_placements(lookback_hours=24, apply=True))

    assert result["applied"] is True
    assert set(_auto_devices(db)) == {
        auto_device_id("light.first"),
        auto_device_id("light.second"),
    }
    links = {(row["entity_id"], row["target_id"], row["role"]) for row in _discovered_links(db)}
    assert links == {
        ("light.first", auto_device_id("light.first"), "load_state"),
        ("light.second", auto_device_id("light.second"), "load_state"),
    }
    # The measured steps, not one shared average: the fixtures differ.  The
    # small tolerance is the poll jitter the fixture adds, which a real meter
    # also has.
    steps = sorted(item["on_w"] for item in result["accepted"])
    assert steps == pytest.approx([SECOND_W, FIXTURE_W], abs=0.05)


def test_a_light_on_a_declared_non_lighting_row_is_not_applied(tmp_path: Path) -> None:
    """Class contradictions stay ranked and refused, and write nothing.

    The declared endpoint label is the circuit class the install actually
    declared.  A light fixture matched to a row declared as a kitchen plug is a
    contradiction, so discovery reports it as ranked + refused (the panel shows
    why) but never turns it into a device or mapping edge.
    """
    endpoints = [
        _endpoint("main", "sensor.main_power", kind=EndpointKind.PANEL_MAIN),
        _endpoint("ct1", "sensor.ct1_power", display_name="kitchen plug"),
    ]
    core, db, _ = _core(tmp_path, endpoints=endpoints, auto_placement=True)

    result = asyncio.run(core.discover_placements(lookback_hours=24, apply=True))

    assert result["accepted"] == []
    assert result["applied"] is False
    assert db.repos.entities.devices() == []
    assert db.repos.entities.links() == []
    for entity_id in ("light.first", "light.second"):
        reason = result["refused"][entity_id]
        assert "kitchen plug" in reason, reason
        assert "not a lighting circuit" in reason, reason
        assert entity_id not in result["unresolved"]
        (ranked,) = [row for row in result["ranked"] if row["entity_id"] == entity_id]
        assert ranked["placed"] is False
        assert ranked["reason"] == reason


def test_a_light_on_a_declared_lighting_row_still_applies(tmp_path: Path) -> None:
    """The legitimate live shape: a "lights" row still receives its lights."""
    endpoints = [
        _endpoint("main", "sensor.main_power", kind=EndpointKind.PANEL_MAIN),
        _endpoint("ct1", "sensor.ct1_power", display_name="lights"),
    ]
    core, db, _ = _core(tmp_path, endpoints=endpoints, auto_placement=True)

    result = asyncio.run(core.discover_placements(lookback_hours=24, apply=True))

    assert result["applied"] is True
    assert {item["entity_id"] for item in result["accepted"]} == {
        "light.first",
        "light.second",
    }
    assert set(_auto_devices(db)) == {
        auto_device_id("light.first"),
        auto_device_id("light.second"),
    }


def test_a_switch_on_a_declared_non_lighting_row_still_applies(tmp_path: Path) -> None:
    """The class guard is only for light fixtures; a switch may control a plug."""
    start = _start()
    ct: list[dict] = [_sample(start, BASELINE_W)]
    switch: list[dict] = [_sample(start, "off")]
    moment = start
    for _ in range(CYCLES):
        on_at = moment + timedelta(minutes=10)
        off_at = on_at + timedelta(minutes=3)
        _fill(ct, moment, on_at, BASELINE_W)
        switch.append(_sample(on_at, "on"))
        _fill(ct, on_at, off_at, BASELINE_W + FIXTURE_W)
        switch.append(_sample(off_at, "off"))
        moment = off_at
    _fill(ct, moment, moment + timedelta(minutes=5), BASELINE_W)
    ct.sort(key=lambda item: item["lu"])
    switch.sort(key=lambda item: item["lu"])
    payload = {"sensor.ct1_power": ct, "switch.plug_controller": switch}
    states = [{"entity_id": "switch.plug_controller", "state": "off", "attributes": {}}]
    endpoints = [
        _endpoint("main", "sensor.main_power", kind=EndpointKind.PANEL_MAIN),
        _endpoint("ct1", "sensor.ct1_power", display_name="kitchen plug"),
    ]
    core, db, _ = _core(
        tmp_path,
        payload=payload,
        states=states,
        endpoints=endpoints,
        auto_placement=True,
    )

    result = asyncio.run(core.discover_placements(lookback_hours=24, apply=True))

    assert [item["entity_id"] for item in result["accepted"]] == [
        "switch.plug_controller"
    ]
    assert result["applied"] is True
    assert set(_auto_devices(db)) == {auto_device_id("switch.plug_controller")}


def test_a_second_run_does_not_duplicate_or_withdraw(tmp_path: Path) -> None:
    core, db, _ = _core(tmp_path, auto_placement=True)
    asyncio.run(core.discover_placements(lookback_hours=24, apply=True))
    before = _auto_devices(db)

    asyncio.run(core.discover_placements(lookback_hours=24, apply=True))
    after = _auto_devices(db)

    assert set(after) == set(before)
    assert len(after) == len(before) == 2


# --------------------------------------------------------------------------- #
# Dimmer watts per level
# --------------------------------------------------------------------------- #


def test_a_dimmer_is_reported_dimmable_from_its_recorded_levels(tmp_path: Path) -> None:
    """Brightness in history must become a per-level curve, not one number.

    The row moves by ``19.57 W × level``, so each cycle is a genuine point and
    the placement carries a dimming curve.
    """
    levels = (0.4, 0.7, 1.0)
    core, _, _ = _core(tmp_path, payload=_history(_start(), levels=levels))

    result = asyncio.run(core.discover_placements(lookback_hours=24, apply=False))

    by_entity = {item["entity_id"]: item for item in result["accepted"]}
    assert by_entity["light.first"]["dimmable"] is True
    assert by_entity["light.second"]["dimmable"] is False


def test_a_switch_without_levels_gets_no_curve(tmp_path: Path) -> None:
    """No reported level is "no dimming evidence", never "full brightness"."""
    core, _, _ = _core(tmp_path)

    result = asyncio.run(core.discover_placements(lookback_hours=24, apply=False))

    assert result["accepted"]
    assert all(item["dimmable"] is False for item in result["accepted"])


# --------------------------------------------------------------------------- #
# Refusals that must reach the caller
# --------------------------------------------------------------------------- #


def test_a_main_row_is_never_a_placement_target(tmp_path: Path) -> None:
    """A feed measures the whole installation; crediting one switch is wrong."""
    endpoints = [_endpoint("ct1", "sensor.ct1_power", kind=EndpointKind.PANEL_MAIN)]
    core, db, _ = _core(tmp_path, endpoints=endpoints, auto_placement=True)

    result = asyncio.run(core.discover_placements(lookback_hours=24, apply=True))

    assert result["accepted"] == []
    assert db.repos.entities.devices() == []


def test_a_row_owned_by_a_dedicated_measurement_is_refused_with_the_remedy(
    tmp_path: Path,
) -> None:
    """The whole row already belongs to one device; a second would double it.

    The message must name the conversion, because the user's only action is to
    turn that channel into a shared circuit.
    """
    core, db, _ = _core(tmp_path, auto_placement=True)
    # The user confirms ct1 as a dedicated (single-subject) measurement.
    DeviceService(db).set_scope("ct1", "confirm", "dev_lights")

    result = asyncio.run(core.discover_placements(lookback_hours=24, apply=True))

    assert result["accepted"] == []
    assert result["refused"], "the refusal reason was not reported"
    assert all(
        "already owned by device" in reason.lower()
        for reason in result["refused"].values()
    )
    assert _auto_devices(db) == {}


def test_no_history_is_reported_not_treated_as_a_clean_result(tmp_path: Path) -> None:
    """An empty recorder answer must not look like "nothing correlated"."""
    core, _, _ = _core(tmp_path, payload={})

    result = asyncio.run(core.discover_placements(lookback_hours=24, apply=None))

    assert result["accepted"] == []
    assert result["skipped"].get("reason") == "no recorded history"


def test_a_failed_history_query_is_not_reported_as_an_empty_recorder(
    tmp_path: Path,
) -> None:
    """A timeout is a fact about the query, not about the recorder.

    ``HASource.history`` returns ``{}`` for *any* failure -- by design, because a
    caller must never read failure as "no change".  The consequence was that a
    timeout and a genuinely empty recorder were indistinguishable, and the engine
    reported "no recorded history" for a query that had simply not finished.  That
    is not hypothetical: 7 days of history across 485 entities takes longer than
    the 30 s default on the reference install, so asking for a week produced a
    confident, wrong statement that the recorder held nothing.

    The distinction is a separate reason *and* the underlying cause, so a user can
    tell "your recorder is empty" from "this window is too big to answer in time".
    """
    core, _, source = _core(tmp_path, fail_history=True)

    result = asyncio.run(core.discover_placements(lookback_hours=24, apply=None))

    assert result["accepted"] == []
    assert result["skipped"].get("reason") == "history query did not complete"
    assert result["skipped"].get("reason") != "no recorded history"
    assert "TimeoutError" in (result["skipped"].get("detail") or "")


def test_the_history_timeout_grows_with_the_requested_window(tmp_path: Path) -> None:
    """A week of history must be given more time than a day.

    The query cost grows with both the window and the entity count, so a fixed
    timeout cannot serve both: one tight enough to notice a dead socket on a 24 h
    request is far too tight for 7 days (measured 7 s at 24 h against 17 s at
    72 h on the reference install, with the 7-day whole-house request exceeding
    30 s).  The budget is therefore a function of ``lookback_hours``, and this pins
    that it actually reaches the source.
    """
    core, _, source = _core(tmp_path)

    asyncio.run(core.discover_placements(lookback_hours=24, apply=None))
    short = source.calls[-1]["timeout_s"]
    asyncio.run(core.discover_placements(lookback_hours=168, apply=None))
    long = source.calls[-1]["timeout_s"]

    assert short is not None and long is not None
    assert long > short, "a 7-day query must be given a larger budget than a 24 h one"
    # The base keeps a short window from waiting as long as a week: 24 h asks for
    # far less than the linear term for 168 h alone would suggest.
    assert short < long / 3, "the budget must be dominated by the window, not a constant"


def test_a_failed_slice_of_a_long_window_is_never_reported_as_a_smaller_answer(
    tmp_path: Path,
) -> None:
    """Slice 2 of 6 failing must not silently truncate a week to a day.

    ``HASource.history`` returns ``{}`` when *any* slice fails, precisely so this
    layer cannot reason about a period it believes is complete.  The failure has
    to reach the user as "history query did not complete" with the failing slice
    named -- never as a successful, shorter history.  That is the whole point of
    the previous fix: a wrong "no recorded history" is worse than an honest error.
    """
    core, _, source = _core(tmp_path, fail_slice_at=2)

    result = asyncio.run(core.discover_placements(lookback_hours=72, apply=None))

    assert result["accepted"] == []
    assert result["skipped"].get("reason") == "history query did not complete"
    detail = result["skipped"].get("detail") or ""
    assert "slice 2 of 6" in detail, "the failed slice must be named, not just the error"
    assert "TimeoutError" in detail
    # The call stops at the failed slice; the first slice's rows are discarded.
    assert len(source.slice_calls) == 2
    assert result["stats"]["observations"] == 0


def test_a_short_window_is_not_sliced_and_a_week_is(tmp_path: Path) -> None:
    """The threshold is a cost decision as well as a safety one.

    24 h measured 39.7 MB -- one safe frame, ~4 s.  Splitting it would double the
    round trips for nothing.  168 h measured 282.5 MB and dropped the connection,
    so it must be cut into bounded slices.
    """
    core, _, source = _core(tmp_path)

    asyncio.run(core.discover_placements(lookback_hours=24, apply=None))
    assert len(source.slice_calls) == 1, "a 24 h window must stay one request"
    assert source.calls[-1]["window_slices"] == 1

    source.slice_calls.clear()
    asyncio.run(core.discover_placements(lookback_hours=168, apply=None))
    assert len(source.slice_calls) > 1, "a 7-day window must be sliced"
    assert source.calls[-1]["window_slices"] >= 14


def test_a_ct_row_that_reported_unavailable_never_reaches_the_group_fit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A real recorder row says ``unavailable`` when a bridge restarts.

    On the reference install a Refoss CT published ``unavailable`` inside the
    7-day window.  ``parse_history_payload`` drops it (a non-numeric state is not
    a wattage), which is why correlation was unaffected, but the group fit's row
    parser raises ``ValueError`` on it.  That only became reachable once 168 h
    started returning at all -- the old code dropped the connection first -- so
    discovery must not hand a wattage fit a row that has no wattage.

    Asserted on the *input* the fit receives, not on a crash: a small fixture can
    fail to reach the resampling step for unrelated reasons, and a test that only
    passes because the fit bailed out early would prove nothing.
    """
    from wattmosaic_engine.disaggregation import group_fit

    seen: list[list[dict]] = []
    real_fit = group_fit.fit_shared_rows

    def spy(**kwargs: Any):
        seen.extend(kwargs["row_readings"].values())
        return real_fit(**kwargs)

    monkeypatch.setattr(group_fit, "fit_shared_rows", spy)

    payload = _history(_start())
    ct = payload["sensor.ct1_power"]
    middle = len(ct) // 2
    # A genuine outage row, not a fabricated value: the bridge said nothing.
    ct.insert(middle, {"s": "unavailable", "lu": ct[middle]["lu"] - 15})
    core, _, _ = _core(tmp_path, payload=payload)

    result = asyncio.run(core.discover_placements(lookback_hours=24, apply=False))

    assert seen, "the group fit was never called"
    assert all(
        str(row.get("s")).strip().lower() not in ("unavailable", "unknown")
        for rows in seen
        for row in rows
    ), "a non-numeric CT row reached the wattage fit"
    assert result.get("error") is None
    assert result["skipped"].get("reason") is None


def test_no_candidate_state_entities_short_circuits_with_a_reason(tmp_path: Path) -> None:
    """An empty snapshot is "nothing to analyse", and must say so.

    Candidate population comes from the state snapshot (contract §2), not from
    the topology, so the absence of *devices* is no longer the trigger: the
    trigger is that Home Assistant offered no entity whose domain could be a
    fixture.
    """
    core, _, _ = _core(tmp_path, states=[])

    result = asyncio.run(core.discover_placements(lookback_hours=24, apply=None))

    assert result["accepted"] == []
    assert result["skipped"]["reason"] == "no branch CT rows or no candidate state entities"


# --------------------------------------------------------------------------- #
# The service surface
# --------------------------------------------------------------------------- #


def test_the_command_rejects_a_non_numeric_lookback(tmp_path: Path) -> None:
    core, _, _ = _core(tmp_path)

    from wattmosaic_engine.api.facade import InvalidRequest

    with pytest.raises(InvalidRequest):
        asyncio.run(
            core.command(
                ServiceCommand(
                    command="discover_placements",
                    parameters={"lookback_hours": "yesterday"},
                )
            )
        )


def test_the_command_rejects_an_out_of_range_lookback(tmp_path: Path) -> None:
    core, _, _ = _core(tmp_path)

    from wattmosaic_engine.api.facade import InvalidRequest

    for hours in (0.0, -1, 10_000):
        with pytest.raises(InvalidRequest):
            asyncio.run(
                core.command(
                    ServiceCommand(
                        command="discover_placements",
                        parameters={"lookback_hours": hours},
                    )
                )
            )


# --------------------------------------------------------------------------- #
# Guards that only bite on a deliberately awkward recording
# --------------------------------------------------------------------------- #


def _only_row_moves(
    start: datetime,
    moving_entity: str,
    *,
    extra_entities: tuple[str, ...] = (),
) -> dict[str, list[dict]]:
    """A recording where one row tracks one switch and everything else is flat.

    ``moving_entity`` is the CT row that answers the switch; ``extra_entities``
    are additional state entities that toggle in step with it, for exercising
    the "declared entities only" filter.
    """
    moving: list[dict] = []
    flat: list[dict] = []
    switch: list[dict] = []
    extras = {name: [] for name in extra_entities}
    moving.append(_sample(start, BASELINE_W))
    flat.append(_sample(start, BASELINE_W))
    switch.append(_sample(start, "off"))
    for name in extras:
        extras[name].append(_sample(start, "off"))

    moment = start
    for _ in range(CYCLES):
        on_at = moment + timedelta(minutes=10)
        off_at = on_at + timedelta(minutes=3)
        _fill(moving, moment, on_at, BASELINE_W)
        _fill(flat, moment, on_at, BASELINE_W)
        switch.append(_sample(on_at, "on"))
        for name in extras:
            extras[name].append(_sample(on_at, "on"))
        _fill(moving, on_at, off_at, BASELINE_W + FIXTURE_W)
        _fill(flat, on_at, off_at, BASELINE_W)
        switch.append(_sample(off_at, "off"))
        for name in extras:
            extras[name].append(_sample(off_at, "off"))
        moment = off_at

    _fill(moving, moment, moment + timedelta(minutes=5), BASELINE_W)
    _fill(flat, moment, moment + timedelta(minutes=5), BASELINE_W)
    payload = {
        moving_entity: sorted(moving, key=lambda item: item["lu"]),
        "sensor.ct1_power": sorted(flat, key=lambda item: item["lu"]),
        "light.first": sorted(switch, key=lambda item: item["lu"]),
    }
    for name, rows in extras.items():
        payload[name] = sorted(rows, key=lambda item: item["lu"])
    return payload


def test_a_main_row_is_never_correlated_even_when_it_tracks_a_switch(
    tmp_path: Path,
) -> None:
    """A feed answers every switch in the house at once, so it is not evidence.

    Here the *only* row that moves is the main feed.  Mains are withheld from the
    correlation *inputs*, so the fixture is never even offered the whole-house
    row as a hypothesis; the one branch row it could be scored against recorded
    only meter jitter.  Two independent guards are therefore visible: the input
    filter (no hypothesis ever names the main row) and the ranked consumer (the
    jitter-only hypothesis is below the auto-place floor).
    """
    payload = _only_row_moves(_start(), "sensor.main_power")
    core, _, _ = _core(tmp_path, payload=payload)

    result = asyncio.run(core.discover_placements(lookback_hours=24, apply=False))

    assert result["accepted"] == []
    assert result["applied"] is False
    # The load-bearing claim, and the only one that matters here: no hypothesis
    # anywhere names the whole-installation row, so it can never be placed on.
    assert all(entry["ct_id"] != "main" for entry in result["ranked"])
    assert "main" not in result["refused"].get("light.first", "")
    # And the fixture is unresolved rather than silently dropped.  The *wording*
    # is the ranking's, not this test's: whether the branch row's jitter is
    # scored (and falls below the floor) or scores nothing at all depends on the
    # kernel's calibration, which this test does not own.
    assert "light.first" in result["unresolved"]
    assert result["unresolved"]["light.first"]


def test_an_entity_outside_the_state_snapshot_is_never_placed(tmp_path: Path) -> None:
    """Evidence about an entity Home Assistant did not report is never collected.

    ``light.rogue`` toggles in step with the moving row in the *recorder* payload,
    so a correlation would happily accept it.  It is absent from the state
    snapshot, which is the population contract §2 defines -- so it was never a
    candidate, and asking the recorder about it would be collecting evidence for
    a device nobody offered.
    """
    payload = _history(_start())
    payload["light.rogue"] = [dict(row) for row in payload["light.first"]]
    payload["light.second"] = [
        {"s": "off", "lu": row["lu"]} for row in payload["sensor.ct1_power"]
    ]
    core, _, source = _core(tmp_path, payload=payload)

    result = asyncio.run(core.discover_placements(lookback_hours=24, apply=False))

    assert [item["entity_id"] for item in result["accepted"]] == ["light.first"]
    # It was not even requested: asking for it would be collecting evidence
    # about an entity the state snapshot never offered.
    requested = {entity for call in source.calls for entity in call["entity_ids"]}
    assert "light.rogue" not in requested


def test_history_is_requested_with_attributes(tmp_path: Path) -> None:
    """Without attributes the recorder returns no brightness and no curve."""
    core, _, source = _core(tmp_path)

    asyncio.run(core.discover_placements(lookback_hours=24, apply=False))

    assert source.calls, "no history was requested at all"
    assert all(call["include_attributes"] is True for call in source.calls)


def test_an_over_returning_source_cannot_widen_the_candidate_set(
    tmp_path: Path,
) -> None:
    """The declared-entity filter must not rely on the source behaving.

    A recorder query names exactly which entities to return, but a source that
    answers with more (a caching bug, a fallback to ``/api/states``, a future
    refactor) must not be able to smuggle an undeclared entity into placement.
    ``light.rogue`` tracks the row perfectly here; only the re-filter keeps it
    out.
    """
    payload = _history(_start())
    payload["light.rogue"] = [dict(row) for row in payload["light.first"]]
    core, _, source = _core(tmp_path, payload=payload, leaky=True)

    result = asyncio.run(core.discover_placements(lookback_hours=24, apply=False))

    accepted = {item["entity_id"] for item in result["accepted"]}
    assert "light.rogue" not in accepted
    assert accepted == {"light.first", "light.second"}
