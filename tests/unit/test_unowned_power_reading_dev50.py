"""dev.50: an unowned power entity must not emit a canonical reading.

``HASource._emit_reading`` used to fall back to ``_ct_id_for(entity_id)`` when
``reader_for(entity_id)`` returned None.  After an HA rename the stored endpoint
kept the old entity id, so every live CT channel fell through to a fabricated
reader id (``server_room_boiler_power``) that no endpoint or revision owned.
The reading was either quarantined for NO_REVISION or, worse, matched a
fabricated id.  Only an entity that resolves to a real measurement endpoint may
emit a canonical reading.  HA-event evidence and companion/energy handling are
unchanged.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from wattmosaic_engine.contracts import EndpointConfigRevision, HaEntityLink
from wattmosaic_engine.ingestion.companions import CompanionStore
from wattmosaic_engine.ingestion.ha_source import HASource

T0 = datetime(2026, 12, 30, 12, 0, 0, tzinfo=UTC)
RECEIVED = T0 + timedelta(seconds=1)


class _RevisionLookup:
    def __init__(self, endpoint_id: str = "panel_boiler") -> None:
        self.endpoint_id = endpoint_id

    def endpoint_revision_at(self, endpoint_id: str, at: datetime) -> EndpointConfigRevision | None:
        return EndpointConfigRevision(
            endpoint_id=endpoint_id,
            revision=1,
            valid_from=T0 - timedelta(days=1),
            phase="l1",
            polarity="normal",
            multiplier=1.0,
            calibration_version="cal-1",
            measurement_type="instantaneous",
            expected_interval_s=15.0,
            resolution_w=0.5,
            declared_by="discovery",
        )


class _Links:
    def __init__(self, links: list[HaEntityLink] | None = None) -> None:
        self.links = links or []

    def links_for_entity(self, entity_id: str, at: datetime | str | None = None) -> list[Any]:
        return [link for link in self.links if link.entity_id == entity_id]


def _state(
    entity_id: str,
    state: str,
    *,
    unit: str = "W",
    device_class: str = "power",
    **extra: Any,
) -> dict[str, Any]:
    return {
        "entity_id": entity_id,
        "state": state,
        "last_updated": T0.isoformat(),
        "last_changed": T0.isoformat(),
        "attributes": {
            "unit_of_measurement": unit,
            "device_class": device_class,
            **extra,
        },
    }


def _source(
    *,
    resolver: dict[str, str] | None = None,
    links: list[HaEntityLink] | None = None,
    include_energy: bool = True,
) -> tuple[HASource, list[Any], list[Any]]:
    readings: list[Any] = []
    events: list[Any] = []
    lookup = resolver or {}

    def resolve(entity_id: str) -> str | None:
        return lookup.get(entity_id, )

    source = HASource(
        "http://ha.local:8123",
        "token",
        include_energy=include_energy,
        clock=lambda: RECEIVED,
    )
    source.bind_ingestion(
        revision_lookup=_RevisionLookup(),
        link_lookup=_Links(links),
        reader_resolver=resolve,
    )
    source._on_reading = readings.append  # type: ignore[assignment]
    source._on_ha_event = events.append  # type: ignore[assignment]
    return source, readings, events


async def test_unknown_power_entity_emits_no_reading_and_keeps_stats() -> None:
    source, readings, events = _source(
        resolver={"sensor.renamed_boiler_power": "panel_boiler"},
        links=[
            HaEntityLink(
                entity_id="sensor.old_boiler_power",
                target_kind="device",
                target_id="pd_boiler",
                role="load_state",  # type: ignore[arg-type]
                valid_from=T0 - timedelta(days=1),
                declared_by="user",
            )
        ],
    )
    before = source.stats.get("canonical_samples_emitted", 0)
    # Stale entity id, not mapped to any endpoint.
    await source._handle_state(_state("sensor.old_boiler_power", "12.5"))
    assert readings == []
    assert source.stats.get("canonical_samples_emitted", 0) == before
    assert [e.entity_id for e in events] == ["sensor.old_boiler_power"]

    # The HA-event evidence path is untouched: a second change still emits.
    await source._handle_state(_state("sensor.old_boiler_power", "13.0"))
    assert [e.entity_id for e in events] == [
        "sensor.old_boiler_power",
        "sensor.old_boiler_power",
    ]
    assert readings == []


async def test_unowned_power_entity_is_not_filtered_as_telemetry_when_linked() -> None:
    source, readings, events = _source(
        links=[
            HaEntityLink(
                entity_id="sensor.old_boiler_power",
                target_kind="device",
                target_id="pd_boiler",
                role="load_state",  # type: ignore[arg-type]
                valid_from=T0 - timedelta(days=1),
                declared_by="user",
            )
        ],
    )
    await source._handle_state(_state("sensor.old_boiler_power", "12.5"))
    assert readings == []
    assert [e.entity_id for e in events] == ["sensor.old_boiler_power"]
    # An unlinked numeric power sensor keeps the existing filter behaviour.
    await source._handle_state(_state("sensor.unlinked_power", "3.0"))
    assert readings == []
    assert source.stats.get("ha_events_filtered", 0) == 1


async def test_known_endpoint_entity_emits_reading_with_the_endpoint_id() -> None:
    source, readings, _ = _source(resolver={"sensor.renamed_boiler_power": "panel_boiler"})
    await source._handle_state(_state("sensor.renamed_boiler_power", "12.5"))
    assert [r.reader_id for r in readings] == ["panel_boiler"]
    assert readings[0].active_power_w == 12.5
    assert source.stats["canonical_samples_emitted"] == 1


async def test_unavailable_power_entity_emits_no_reading() -> None:
    source, readings, _ = _source(resolver={"sensor.renamed_boiler_power": "panel_boiler"})
    await source._handle_state(_state("sensor.renamed_boiler_power", "unavailable"))
    assert readings == []
    assert "sensor.renamed_boiler_power" in source._unavailable  # noqa: SLF001


async def test_companion_entity_path_is_untouched() -> None:
    source, readings, events = _source(
        resolver={"sensor.renamed_boiler_power": "panel_boiler"})
    store = CompanionStore()
    source.companion_store = store
    source.set_companion_declarations(
        {"panel_boiler": {"voltage_entity_id": "sensor.panel_voltage"}}
    )
    await source._handle_state(
        _state("sensor.panel_voltage", "230.4", unit="V", device_class="voltage")
    )
    assert readings == []
    assert events == []
    assert store.values_at("panel_boiler", T0)[0] == 230.4


async def test_energy_entity_behaviour_is_unchanged() -> None:
    source, readings, _ = _source(
        resolver={"sensor.panel_energy": "panel_boiler"},
        include_energy=True,
    )
    await source._handle_state(_state("sensor.panel_energy", "1.5", unit="kWh", device_class="energy"))
    assert [r.reader_id for r in readings] == ["panel_boiler"]
    # An unmapped energy entity keeps the legacy reader-id derivation, so its
    # behaviour is unchanged by the power-path fix.
    energy_source, energy_readings, _ = _source()
    await energy_source._handle_state(
        _state("sensor.old_panel_energy", "2.0", unit="kWh", device_class="energy")
    )
    assert len(energy_readings) == 1
    assert energy_readings[0].reader_id == "old_panel_energy"
