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
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from wattmosaic_engine.contracts import HAEvent
from wattmosaic_engine.ingestion.normalize import (
    is_own_entity,
    is_own_output_entity_id,
)
from wattmosaic_engine.inference import orchestrator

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
    """Minimal scripted Home Assistant websocket for HASource tests.

    ``responses`` maps an incoming command type to a result (or a callable
    returning one / raising).  It records every frame the engine sends.
    """

    def __init__(
        self,
        *,
        states: list[dict] | None = None,
        entities: list[dict] | None = None,
        handlers: dict | None = None,
    ) -> None:
        import asyncio
        import json

        self._asyncio = asyncio
        self._json = json
        self.states = list(states or [])
        self.entities = list(entities or [])
        self.handlers = dict(handlers or {})
        self.sent: list[dict] = []
        self.incoming: asyncio.Queue[dict] = asyncio.Queue()
        self.command_counts: dict[str, int] = {}
        self.closed = False

    async def send(self, message: str) -> None:
        frame = self._json.loads(message)
        self.sent.append(frame)
        msg_type = frame.get("type")
        if msg_type in ("auth", "subscribe_events"):
            return
        if msg_type == "get_states":
            self.incoming.put_nowait({"id": frame["id"], "type": "result", "success": True, "result": self.states})
            return
        self.command_counts[msg_type] = self.command_counts.get(msg_type, 0) + 1
        handler = self.handlers.get(msg_type)
        try:
            if handler is not None:
                result = handler() if callable(handler) else handler
            elif msg_type == "config/entity_registry/list":
                result = list(self.entities)
            else:
                result = []
        except Exception as exc:  # noqa: BLE001 - scripted failure
            self.incoming.put_nowait(
                {"id": frame["id"], "type": "result", "success": False, "error": {"message": str(exc)}}
            )
            return
        if isinstance(result, self._asyncio.Future):
            # Hold the answer until the test resolves it.
            self.incoming.put_nowait(
                {"id": frame["id"], "type": "result", "success": True, "held": result}
            )
            return
        self.incoming.put_nowait({"id": frame["id"], "type": "result", "success": True, "result": result})

    async def recv(self) -> str:
        frame = await self.incoming.get()
        held = frame.pop("held", None)
        if held is not None:
            frame["result"] = await held
        return self._json.dumps(frame)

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
