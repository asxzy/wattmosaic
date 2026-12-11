"""RED: the simplest install — one CT, one switchable device — must just work.

This is the floor of the whole product.  If a single clean toggle on a
single-CT installation does not produce a device placement, nothing above it
matters.  The test walks the *real* path a discovery run walks, with no
shortcuts:

    recorder payload -> parse_history_payload -> observations_from_history
    -> estimate_row_noise -> correlate -> plan_placements

Only the transport is synthetic.  Every step after it is the production code.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from wattmosaic_engine.disaggregation.auto_placement import plan_placements, reader_roles
from wattmosaic_engine.ingestion.correlation import (
    correlate,
    estimate_row_noise,
    observations_from_history,
    parse_history_payload,
)

ENTITY = "light.kitchen_pendant"
CT_ROW = "sensor.ct_kitchen"
CT_ID = "ct_kitchen"
BULB_W = 60.0
BASE_W = 120.0
T0 = datetime(2026, 12, 1, 12, 0, 0, tzinfo=UTC)

#: The recorder reports every 15 s for a quiet CT, and the value it reports at a
#: transition instant is already the *new* level (a CT samples, then publishes).
CADENCE = timedelta(seconds=15)


def _stamp(at: datetime) -> str:
    return at.isoformat()


def _ct_payload(start: datetime, minutes: int, on_at: datetime, off_at: datetime) -> list[dict[str, object]]:
    """One CT row: steady, then +60 W while the fixture is on."""
    rows: list[dict[str, object]] = []
    at = start
    while at <= start + timedelta(minutes=minutes):
        watts = BASE_W + (BULB_W if on_at <= at < off_at else 0.0)
        rows.append({"s": f"{watts}", "lu": _stamp(at)})
        at += CADENCE
    return sorted(rows, key=lambda row: str(row["lu"]))


def _light_payload(on_at: datetime, off_at: datetime) -> list[dict[str, object]]:
    return [
        {"s": "off", "lu": _stamp(on_at - timedelta(minutes=10)), "a": {}},
        {"s": "on", "lu": _stamp(on_at), "a": {}},
        {"s": "off", "lu": _stamp(off_at), "a": {}},
    ]


def _discover(on_at: datetime, off_at: datetime):
    payload = {
        ENTITY: _light_payload(on_at, off_at),
        CT_ROW: _ct_payload(T0, 60, on_at, off_at),
    }
    states, readings, levels = parse_history_payload(payload)
    row_readings = {CT_ID: readings[CT_ROW]}
    observations = observations_from_history(
        entity_states={ENTITY: states[ENTITY]},
        row_readings=row_readings,
        entity_levels={ENTITY: levels[ENTITY]} if levels.get(ENTITY) else None,
    )
    noise = estimate_row_noise(row_readings)
    report = correlate(observations, now=off_at + timedelta(minutes=5), row_noise_w=noise)
    plan = plan_placements(
        report=report,
        readers=reader_roles([{"endpoint_id": CT_ID, "kind": "ct", "scope": "branch"}]),
    )
    return observations, report, plan


def test_single_clean_toggle_places_the_device() -> None:
    """One switch, one CT row, one on/off cycle: the device is placed on that row."""
    on_at = T0 + timedelta(minutes=20)
    off_at = on_at + timedelta(minutes=10)

    observations, report, plan = _discover(on_at, off_at)

    assert observations, "the fixture's toggle must pair with the CT row"
    assert plan.accepted, (
        "one clean toggle on the only CT must place the device; "
        f"unresolved={dict(report.unresolved)!r} refused={dict(plan.refused)!r} "
        f"matches={[(m.ct_id, round(m.confidence, 3)) for m in report.matches]!r}"
    )
    placement = plan.accepted[0]
    assert placement.entity_id == ENTITY
    assert placement.reader_id == CT_ID
    assert BULB_W * 0.8 <= placement.on_w <= BULB_W * 1.2, placement.on_w
