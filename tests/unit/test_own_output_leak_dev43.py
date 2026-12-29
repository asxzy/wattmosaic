"""dev.43: WattMosaic's own output entities must never leak as HA evidence.

Live group ``grp-95d60fd2355d70c2`` held only WattMosaic's own output HA events
plus two reader steps.  Two gaps let them in:

1. The pattern-only own-entity fallback covered the prefixed names
   (``sensor.dev_auto_*`` ...) but not the slug-named per-load diagnostics
   whose entity id Home Assistant derives from the friendly name
   (``sensor.upper_floor_air_handler_running_estimate_status``,
   ``binary_sensor.upper_floor_air_handler_running_running``).  The safe
   suffixes below are WattMosaic-only (0 non-WattMosaic registry entities);
   ``_power``/``_energy``/bare ``_running`` are NOT safe and rely on registry
   ``platform``.
2. ``HASource._entity_meta`` was loaded only in ``_prime``, so an entity
   created after engine start had no registry metadata and its first events
   leaked: the mid-run registry refresh fixes that.
"""

from __future__ import annotations

import ast
from datetime import UTC, datetime
from pathlib import Path

import pytest
from wattmosaic_engine.contracts import HAEvent
from wattmosaic_engine.inference import orchestrator
from wattmosaic_engine.ingestion.normalize import (
    is_own_entity,
    is_own_output_entity_id,
)

T0 = datetime(2026, 12, 29, 15, 3, 0, tzinfo=UTC)


# --------------------------------------------------------------------------- #
# Shared predicate: normalize
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "entity",
    [
        "sensor.upper_floor_air_handler_running_estimate_status",
        "sensor.upper_floor_air_handler_running_identifiability",
        "binary_sensor.upper_floor_air_handler_running_running",
        "sensor.plug_sample_count_2",
        "sensor.soffit_south_operating_stage_2",
        "sensor.upper_floor_air_handler_running_measurement_source",
        "sensor.upper_floor_air_handler_running_evidence_tier",
        "sensor.upper_floor_air_handler_running_model_validity",
        "sensor.upper_floor_air_handler_running_data_quality",
        "sensor.plug_confidence",
        "sensor.plug_last_inference",
        "sensor.plug_source",
        "sensor.plug_tier",
    ],
)
def test_slug_named_own_entities_are_own_without_platform(entity: str) -> None:
    assert is_own_output_entity_id(entity) is True
    assert is_own_entity(entity) is True
    assert is_own_entity(entity, None) is True


@pytest.mark.parametrize(
    "entity",
    [
        "binary_sensor.file_editor_running",
        "binary_sensor.mosquitto_broker_running",
        "sensor.kettle_plug_power",
        "sensor.iphone_active_energy",
        "sensor.plug_power_2",
        "binary_sensor.plug_running_2",
        "light.lamp",
        "switch.other_load",
        "binary_sensor.boiler_burner_flame",
    ],
)
def test_real_entities_are_not_own_by_pattern_alone(entity: str) -> None:
    assert is_own_output_entity_id(entity) is False
    assert is_own_entity(entity) is False


@pytest.mark.parametrize(
    "entity",
    ["sensor.upper_floor_air_handler_running_power", "binary_sensor.plug_running_2"],
)
def test_registry_platform_still_marks_slug_entities_own(entity: str) -> None:
    assert is_own_output_entity_id(entity) is False
    assert is_own_entity(entity, "wattmosaic") is True


@pytest.mark.parametrize(
    "entity",
    [
        "sensor.dev_auto_lamp_data_quality",
        "binary_sensor.dev_auto_lamp_running",
        "sensor.pd_from_ha_plug_confidence",
        "sensor.wattmosaic_engine_total_incoming_power",
        "binary_sensor.wattmosaic_engine_active_learning",
    ],
)
def test_existing_prefixed_own_entities_still_match(entity: str) -> None:
    assert is_own_output_entity_id(entity) is True
    assert is_own_entity(entity) is True


def test_orchestrator_reuses_the_shared_predicate() -> None:
    """The orchestrator must not keep a second, drifting prefix list."""
    src = Path(orchestrator.__file__).read_text(encoding="utf-8")
    tree = ast.parse(src)
    names = {
        alias.asname or alias.name
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom) and node.module == "wattmosaic_engine.ingestion.normalize"
        for alias in node.names
    }
    assert "is_own_output_entity_id" in names
    assert orchestrator._is_own_ha_entity("sensor.plug_confidence") is True
    assert orchestrator._is_own_ha_entity("binary_sensor.file_editor_running") is False


# --------------------------------------------------------------------------- #
# Orchestrator: behavioural gate rejects slug-named own entities
# --------------------------------------------------------------------------- #


def _ha(entity: str, *, from_state: str, to_state: str) -> HAEvent:
    return HAEvent.make(
        entity_id=entity,
        observed_at=T0,
        received_at=T0,
        from_state=from_state,
        to_state=to_state,
        linked=False,
    )


def test_orchestrator_behavioural_gate_rejects_slug_own_running() -> None:
    event = _ha(
        "binary_sensor.upper_floor_air_handler_running_running",
        from_state="on",
        to_state="off",
    )
    assert orchestrator._is_behavioural_ha_change(event) is False


def test_orchestrator_behavioural_gate_keeps_real_binary_sensor() -> None:
    event = _ha("binary_sensor.boiler_burner_flame", from_state="off", to_state="on")
    assert orchestrator._is_behavioural_ha_change(event) is True


def test_orchestrator_behavioural_gate_ignores_numbered_running_duplicate() -> None:
    # Own numbered duplicate: still own by the safe running suffix.
    own = _ha(
        "binary_sensor.soffit_south_running_running_2",
        from_state="on",
        to_state="off",
    )
    assert orchestrator._is_behavioural_ha_change(own) is False
    # ``_running_2`` without the double suffix is NOT pattern-safe; it must not
    # be dropped by pattern alone (registry platform decides at ingestion).
    assert orchestrator._is_own_ha_entity("binary_sensor.plug_running_2") is False


# --------------------------------------------------------------------------- #
# HA source mid-run registry staleness
# --------------------------------------------------------------------------- #


class _RegistryWebSocket:
    """Scripted Home Assistant websocket for HASource tests.

    ``handlers`` maps a read-only command type to a value, a callable, or an
    awaitable result (for a delayed answer).  Every frame the engine sends is
    recorded in ``sent`` and counted per type in ``command_counts``.
    """

    def __init__(self, *, states: list[dict] | None = None, handlers: dict | None = None) -> None:
        import asyncio
        import json

        self._json = json
        self.states = list(states or [])
        self.handlers = dict(handlers or {})
        self.sent: list[dict] = []
        self.incoming: asyncio.Queue[dict] = asyncio.Queue()
        self.command_counts: dict[str, int] = {}
        self.closed = False

    async def send(self, message: str) -> None:
        import asyncio
        import inspect

        frame = self._json.loads(message)
        self.sent.append(frame)
        msg_type = frame.get("type")
        req_id = frame.get("id")
        if msg_type in ("auth", "subscribe_events"):
            return
        self.command_counts[msg_type] = self.command_counts.get(msg_type, 0) + 1
        if msg_type == "get_states":
            self.incoming.put_nowait(
                {"id": req_id, "type": "result", "success": True, "result": self.states}
            )
            return
        handler = self.handlers.get(msg_type)
        if handler is None:
            self.incoming.put_nowait(
                {"id": req_id, "type": "result", "success": True, "result": []}
            )
            return
        try:
            result = handler() if callable(handler) else handler
            if inspect.isawaitable(result):
                # Delayed answer: resolve when the awaitable completes so the
                # reader loop stays free to resolve other requests meanwhile.
                asyncio.create_task(self._deliver(req_id, result))
                return
        except Exception as exc:  # noqa: BLE001 - scripted failure
            self.incoming.put_nowait(
                {
                    "id": req_id,
                    "type": "result",
                    "success": False,
                    "error": {"message": str(exc)},
                }
            )
            return
        self.incoming.put_nowait(
            {"id": req_id, "type": "result", "success": True, "result": result}
        )

    async def _deliver(self, req_id: int, awaitable: object) -> None:
        try:
            result = await awaitable  # type: ignore[misc]
        except Exception as exc:  # noqa: BLE001 - scripted failure
            self.incoming.put_nowait(
                {
                    "id": req_id,
                    "type": "result",
                    "success": False,
                    "error": {"message": str(exc)},
                }
            )
            return
        self.incoming.put_nowait(
            {"id": req_id, "type": "result", "success": True, "result": result}
        )

    async def recv(self) -> str:
        return self._json.dumps(await self.incoming.get())

    async def close(self) -> None:
        self.closed = True

    def push_event(self, data: dict, *, fired_at: str | None = None) -> None:
        self.incoming.put_nowait(
            {
                "type": "event",
                "event": {
                    "event_type": "state_changed",
                    "time_fired": fired_at or T0.isoformat(),
                    "data": data,
                },
            }
        )


def _state(entity_id: str, state: str, **attributes) -> dict:
    return {
        "entity_id": entity_id,
        "state": state,
        "last_updated": T0.isoformat(),
        "last_changed": T0.isoformat(),
        "attributes": dict(attributes),
    }


def _event_data(entity_id: str, new_state: dict, old_state: dict | None = None) -> dict:
    return {
        "entity_id": entity_id,
        "old_state": old_state or _state(entity_id, "off"),
        "new_state": new_state,
    }


# --------------------------------------------------------------------------- #
# HASource mid-run registry staleness
# --------------------------------------------------------------------------- #


def _make_source(ws: _RegistryWebSocket):
    import asyncio

    from wattmosaic_engine.ingestion.ha_source import ConnectionState, HASource

    events: list[HAEvent] = []
    readings: list[object] = []
    source = HASource(
        "http://ha.local:8123",
        "token",
        clock=lambda: T0,
        request_timeout_s=0.5,
    )
    source._on_ha_event = events.append  # type: ignore[assignment]
    source._on_reading = readings.append  # type: ignore[assignment]
    source._ws = ws  # type: ignore[assignment]
    source._state = ConnectionState.CONNECTED
    reader = asyncio.create_task(source._reader_loop(ws))  # type: ignore[arg-type]
    source._reader_task = reader
    return source, events, readings, reader


async def _shutdown_source(source, reader) -> None:
    await source.stop()
    if not reader.done():
        reader.cancel()
    import contextlib

    with contextlib.suppress(BaseException):
        await reader


async def _wait_until(predicate, timeout: float = 2.0) -> None:
    import asyncio
    import time

    deadline = time.monotonic() + timeout
    while not predicate():
        if time.monotonic() > deadline:
            raise AssertionError("condition not reached in time")
        await asyncio.sleep(0.01)


async def test_midrun_own_slug_power_entity_is_skipped_after_refresh() -> None:
    """An own entity created after ``_prime`` must not leak its first event.

    The registry initial prime knows nothing about ``sensor.new_load_power``;
    the first event arrives, triggers one background refresh whose answer adds
    the entity with ``platform: wattmosaic``.  The deferred event is then
    skipped, and the reader loop keeps resolving other requests meanwhile.
    """
    import asyncio

    release_refresh = asyncio.Event()
    refresh_calls = {"n": 0}

    async def _delayed_entities():
        refresh_calls["n"] += 1
        await release_refresh.wait()
        return [
            {
                "entity_id": "sensor.new_load_power",
                "platform": "wattmosaic",
                "device_id": None,
                "name": "New load power",
                "original_name": None,
                "entity_category": None,
                "disabled_by": None,
            }
        ]

    ws = _RegistryWebSocket(
        states=[],
        handlers={"config/entity_registry/list": lambda: []},
    )
    source, events, readings, reader = _make_source(ws)
    try:
        await source._prime()
        ws.handlers["config/entity_registry/list"] = _delayed_entities
        # The unknown entity's event arrives.  The refresh is now in flight and
        # blocked on release_refresh.
        ws.push_event(
            _event_data(
                "sensor.new_load_power",
                _state("sensor.new_load_power", "100", unit_of_measurement="W"),
            )
        )
        await _wait_until(lambda: refresh_calls["n"] == 1)

        # While the refresh awaits, the reader loop still resolves pending
        # requests: an inline _request from the reader loop would deadlock.
        pending = asyncio.create_task(source._request("get_states"))
        states = await asyncio.wait_for(pending, timeout=1.0)
        assert states == []

        release_refresh.set()
        await _wait_until(lambda: source.stats["own_entities_skipped"] == 1)
        assert events == []
        assert readings == []
        await _wait_until(lambda: source._registry_refresh_task is None or source._registry_refresh_task.done())
    finally:
        release_refresh.set()
        await _shutdown_source(source, reader)


async def test_midrun_real_entity_is_processed_normally() -> None:
    ws = _RegistryWebSocket(states=[])

    async def _entities():
        return [
            {
                "entity_id": "light.new_lamp",
                "platform": "matter",
                "device_id": None,
                "name": "New lamp",
                "original_name": None,
                "entity_category": None,
                "disabled_by": None,
            }
        ]

    ws.handlers["config/entity_registry/list"] = lambda: []
    source, events, readings, reader = _make_source(ws)
    try:
        await source._prime()
        ws.handlers["config/entity_registry/list"] = _entities
        ws.push_event(
            _event_data(
                "light.new_lamp",
                _state("light.new_lamp", "on"),
                _state("light.new_lamp", "off"),
            )
        )
        await _wait_until(lambda: len(events) == 1)
        assert events[0].entity_id == "light.new_lamp"
        assert events[0].to_state == "on"
        assert source.stats["own_entities_skipped"] == 0
    finally:
        await _shutdown_source(source, reader)


async def test_known_non_own_entity_does_not_refresh_per_event() -> None:
    ws = _RegistryWebSocket(states=[])
    ws.handlers["config/entity_registry/list"] = lambda: [
        {
            "entity_id": "light.hall",
            "platform": "hue",
            "device_id": None,
            "name": "Hall",
            "original_name": None,
            "entity_category": None,
            "disabled_by": None,
        }
    ]
    source, events, readings, reader = _make_source(ws)
    try:
        await source._prime()
        assert ws.command_counts.get("config/entity_registry/list", 0) == 1
        for index in range(5):
            ws.push_event(
                _event_data(
                    "light.hall",
                    _state("light.hall", "on" if index % 2 == 0 else "off"),
                    _state("light.hall", "off" if index % 2 == 0 else "on"),
                )
            )
        await _wait_until(lambda: len(events) == 5)
        assert ws.command_counts.get("config/entity_registry/list", 0) == 1
        assert source.stats["own_entities_skipped"] == 0
    finally:
        await _shutdown_source(source, reader)


async def test_refresh_failure_is_swallowed_and_processing_continues() -> None:
    import asyncio

    calls = {"n": 0}

    async def _failing_entities():
        calls["n"] += 1
        if calls["n"] <= 1:
            # Prime never calls this handler more than once; every later call
            # hangs past the short request timeout, exercising the timeout too.
            await asyncio.sleep(5)
            return []
        return []

    ws = _RegistryWebSocket(states=[])
    # Prime needs a working registry; swap the handler only after prime.
    ws.handlers["config/entity_registry/list"] = lambda: []
    source, events, readings, reader = _make_source(ws)
    try:
        source.request_timeout_s = 0.05
        await source._prime()
        ws.handlers["config/entity_registry/list"] = _failing_entities
        ws.push_event(
            _event_data(
                "switch.new_thing",
                _state("switch.new_thing", "on"),
                _state("switch.new_thing", "off"),
            )
        )
        # Refresh times out, is swallowed, and the deferred event is still
        # processed (it is not lost, and not re-deferred forever).
        await _wait_until(lambda: len(events) == 1, timeout=3.0)
        assert events[0].entity_id == "switch.new_thing"
        assert calls["n"] == 1
        assert source._registry_refresh_task is None or source._registry_refresh_task.done()

        # The next unknown entity retries the refresh.
        ws.push_event(
            _event_data(
                "switch.another_thing",
                _state("switch.another_thing", "on"),
                _state("switch.another_thing", "off"),
            )
        )
        await _wait_until(lambda: len(events) == 2, timeout=3.0)
        assert calls["n"] == 2
    finally:
        await _shutdown_source(source, reader)


async def test_refresh_task_is_cancelled_cleanly_on_stop() -> None:
    import asyncio

    release = asyncio.Event()

    async def _hung_entities():
        await release.wait()
        return []

    ws = _RegistryWebSocket(states=[])
    ws.handlers["config/entity_registry/list"] = lambda: []
    source, events, readings, reader = _make_source(ws)
    try:
        await source._prime()
        ws.handlers["config/entity_registry/list"] = _hung_entities
        ws.push_event(
            _event_data(
                "switch.hung",
                _state("switch.hung", "on"),
                _state("switch.hung", "off"),
            )
        )
        await _wait_until(lambda: source._registry_refresh_task is not None)
        task = source._registry_refresh_task
        await source.stop()
        assert task is not None and task.done()
        assert source._registry_refresh_task is None
        assert source._deferred_unknown_events == []
    finally:
        release.set()
        if not reader.done():
            reader.cancel()


async def test_initial_prime_unknown_entity_does_not_trigger_refresh() -> None:
    """The ``get_states`` prime path must not block on a registry refresh."""
    ws = _RegistryWebSocket(states=[])
    ws.handlers["config/entity_registry/list"] = lambda: []
    source, events, readings, reader = _make_source(ws)
    try:
        await source._prime()
        ws.command_counts["config/entity_registry/list"] = 0
        await source._handle_state(_state("sensor.unknown_slug_power", "5"), initial=True)
        assert source._registry_refresh_task is None
        assert ws.command_counts["config/entity_registry/list"] == 0
        assert source.stats.get("own_entities_skipped", 0) == 0
    finally:
        await _shutdown_source(source, reader)
