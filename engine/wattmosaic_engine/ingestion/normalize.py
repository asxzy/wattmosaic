"""Unit and timestamp normalization helpers for Home Assistant states.

The rules are deliberately small and explicit:

* Power is normalised to **watts**; kW is multiplied by 1000.
* Energy is normalised to **kWh**; Wh is divided by 1000.
* Only ``W``, ``kW``, ``kWh`` and ``Wh`` are accepted by the ``Measurement``
  contract.  Anything else is rejected rather than guessed.
* Sign is preserved.  A negative reading (export / reverse flow) is never
  clamped.
"""

from __future__ import annotations

import fnmatch
import math
import re
from collections.abc import Iterable
from datetime import UTC, datetime

POWER_UNITS = ("W", "kW")
ENERGY_UNITS = ("kWh", "Wh")

#: ``device_class`` values that indicate a power/energy reading.
POWER_DEVICE_CLASSES = ("power",)
ENERGY_DEVICE_CLASSES = ("energy",)

_UNIT_ALIASES = {
    "w": "W",
    "watt": "W",
    "watts": "W",
    "kw": "kW",
    "kilowatt": "kW",
    "kilowatts": "kW",
    "kwh": "kWh",
    "wh": "Wh",
    "watt_hour": "Wh",
    "watt-hours": "Wh",
}


def canonical_unit(unit: str | None) -> str | None:
    """Return the contract spelling of ``unit`` or ``None`` if unsupported."""
    if not unit or not isinstance(unit, str):
        return None
    return _UNIT_ALIASES.get(unit.strip().lower())


def normalize_unit(value: float, unit: str | None) -> tuple[float, str]:
    """Convert ``value`` into the engine base unit.

    Returns ``(normalized_value, base_unit)`` where ``base_unit`` is ``"W"`` for
    power and ``"kWh"`` for energy.  Raises ``ValueError`` for unsupported or
    ambiguous units rather than silently treating them as watts.
    """
    canon = canonical_unit(unit)
    if canon is None:
        raise ValueError(f"unsupported unit: {unit!r}")
    if canon == "kW":
        return float(value) * 1000.0, "W"
    if canon == "W":
        return float(value), "W"
    if canon == "Wh":
        return float(value) / 1000.0, "kWh"
    return float(value), "kWh"


def is_finite_number(value: float) -> bool:
    return isinstance(value, (int, float)) and math.isfinite(value)


def parse_float(raw: object) -> float | None:
    """Parse a state string into a finite float.

    Home Assistant states are strings; some integrations emit ``"unavailable"``,
    ``"unknown"``, empty strings, or numbers with units.  Only a plain finite
    number is accepted.
    """
    if raw is None or isinstance(raw, bool):
        return None
    if isinstance(raw, (int, float)):
        return float(raw) if math.isfinite(float(raw)) else None
    if not isinstance(raw, str):
        return None
    text = raw.strip().replace(",", "")
    if not text:
        return None
    try:
        value = float(text)
    except (TypeError, ValueError):
        return None
    return value if math.isfinite(value) else None


def parse_state_timestamp(raw: object) -> datetime | None:
    """Parse an ISO-8601 HA timestamp into an aware UTC datetime."""
    if raw is None:
        return None
    if isinstance(raw, datetime):
        return raw.replace(tzinfo=UTC) if raw.tzinfo is None else raw.astimezone(UTC)
    if not isinstance(raw, str) or not raw.strip():
        return None
    text = raw.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


#: Integration domain that owns WattMosaic's own estimate entities.
OWN_DOMAIN = "wattmosaic"

#: Id prefixes of WattMosaic's own output entities.  Used as a fallback when the
#: entity registry (and its authoritative ``platform`` field) is unavailable.
#:
#: The integration names its entities after their device: the engine hub is
#: ``WattMosaic Integration`` (historically ``WattMosaic Engine``), giving
#: ``sensor.wattmosaic_*`` / ``binary_sensor.wattmosaic_*``; each inferred load
#: is named ``Load <id>`` (``readable_device_name``), giving
#: ``sensor.dev_auto_*`` / ``sensor.pd_from_ha_*`` sensors and the matching
#: ``binary_sensor.*_running`` diagnostics.  A real HA device whose entity id
#: happens to start with one of these prefixes can still be a measurement source
#: (e.g. a smart plug's power sensor); callers that have a link table must check
#: it before treating such an entity as own output.
OWN_ENTITY_PREFIXES = (
    "sensor.wattmosaic_",
    "binary_sensor.wattmosaic_",
    "sensor.dev_auto_",
    "binary_sensor.dev_auto_",
    "sensor.pd_from_ha_",
    "binary_sensor.pd_from_ha_",
)

#: Slug-named per-load diagnostics: Home Assistant derives their entity id from
#: the friendly name, so they carry no ``dev_auto_`` prefix (e.g.
#: ``sensor.upper_floor_air_handler_running_estimate_status``).  These suffixes
#: are WattMosaic-only: a live registry audit (dev.43, 2026-12-29) found zero
#: non-WattMosaic entities for any of them.  An optional ``_<N>`` numbered
#: duplicate suffix is allowed (``sensor.plug_sample_count_2``).
#:
#: Deliberately NOT matched by pattern alone: ``_power``, ``_energy`` and a bare
#: ``_running`` (real devices and service monitors use them; e.g.
#: ``sensor.tesla_power``, ``binary_sensor.mosquitto_broker_running``).  Those
#: are identified only through the registry ``platform`` field.
OWN_ENTITY_SAFE_SUFFIXES = (
    "_estimate_status",
    "_identifiability",
    "_measurement_source",
    "_evidence_tier",
    "_model_validity",
    "_data_quality",
    "_confidence",
    "_operating_stage",
    "_last_inference",
    "_sample_count",
    "_source",
    "_tier",
)

OWN_ENTITY_SAFE_SUFFIX_RE = re.compile(
    r"^(?:sensor|binary_sensor)\.[a-z0-9_]+(?:"
    + "|".join(re.escape(suffix) for suffix in OWN_ENTITY_SAFE_SUFFIXES)
    + r")(?:_\d+)?$"
)

#: The one behavioural-domain safe suffix: WattMosaic's own ``_running``
#: binary sensor (``binary_sensor.<slug>_running_running``).  A plain
#: ``binary_sensor.<slug>_running`` is NOT safe (service monitors use it), and
#: neither is a numbered ``binary_sensor.<slug>_running_2`` (indistinguishable
#: from a real monitor's duplicate).
OWN_ENTITY_SAFE_RUNNING_RE = re.compile(
    r"^binary_sensor\.[a-z0-9_]+_running_running(?:_\d+)?$"
)


def is_own_output_entity_id(entity_id: str) -> bool:
    """True when ``entity_id``'s shape alone identifies WattMosaic output.

    This is the pattern-only half of :func:`is_own_entity`: the prefixes the
    integration gives its own devices plus the slug-named safe suffixes that no
    other integration uses.  It never matches ``_power``/``_energy``/plain
    ``_running``; those need the registry ``platform``.  Shared by ingestion and
    the inference orchestrator so the two lists cannot drift.
    """
    name = str(entity_id or "").strip().lower()
    if not name:
        return False
    if name.startswith("wattmosaic."):
        return True
    if any(name.startswith(prefix) for prefix in OWN_ENTITY_PREFIXES):
        return True
    return bool(
        OWN_ENTITY_SAFE_SUFFIX_RE.match(name) or OWN_ENTITY_SAFE_RUNNING_RE.match(name)
    )


def is_own_entity(entity_id: str, platform: str | None = None) -> bool:
    """Return True when ``entity_id`` is WattMosaic's own output.

    The engine must never ingest its own estimates.  Doing so feeds predictions
    back in as if they were physical measurements, and it makes topology
    discovery offer the estimates as candidate CT channels — a circuit that
    measures its own answer.

    The entity registry's ``platform`` field is authoritative: Home Assistant
    sets it to the integration that created the entity.  The id prefix and the
    slug-named safe suffixes are a fallback for the case where the registry (or
    its ``platform``) could not be loaded, covering the integration's own global
    and per-load entity naming.
    """
    if platform is not None and str(platform).strip().lower() == OWN_DOMAIN:
        return True
    return is_own_output_entity_id(entity_id)


#: Domains whose state change describes a load's control/behavioural state.
#: Numeric telemetry (``sensor``), mode selectors and automation bookkeeping
#: (``select``, ``input_select``, ``update``, ``number``, ``automation``) are
#: not load switching; only real behavioural domains can be a load switching
#: (grouping confirmation and the learning independence gate, dev.29 / dev.36).
BEHAVIOURAL_DOMAINS = frozenset(
    {
        "light",
        "switch",
        "fan",
        "climate",
        "cover",
        "lock",
        "media_player",
        "vacuum",
        "humidifier",
        "water_heater",
        "input_boolean",
        "binary_sensor",
    }
)


def is_unavailable_state(value: object) -> bool:
    """True for an absent Home Assistant state (``None``, empty, unavailable)."""
    if value is None:
        return True
    text = str(value).strip().lower()
    return text in {"", "none", "unavailable", "unknown"}


def is_non_behavioural_entity(entity_id: object) -> bool:
    """True when ``entity_id``'s domain cannot describe a load switching."""
    text = str(entity_id or "").strip().lower()
    domain = text.split(".", 1)[0] if "." in text else ""
    return domain not in BEHAVIOURAL_DOMAINS


def is_behavioural_state_change(
    entity_id: str,
    from_state: object,
    to_state: object,
    *,
    allow_own: bool = False,
) -> bool:
    """Whether an HA event is a genuine behavioural load state change.

    A real load switching needs a behavioural domain, a present ``to_state``
    that differs from the previous state, and must not be WattMosaic's own
    output entity.  Attribute-only updates (``from_state == to_state``),
    availability churn (a missing or ``unavailable``/``unknown`` ``to_state``,
    or a transition out of ``unknown``/``unavailable``) and telemetry domains
    are not load switching.  ``from_state=None`` with a real present
    ``to_state`` is an initial state report (the replay/HA stream supplied no
    prior state), which is a state change, not availability churn.  ``allow_own``
    lets a caller with an entity link table accept a real HA device that
    happens to carry an own-output prefix.
    """
    if to_state is None or is_unavailable_state(to_state):
        return False
    if from_state is not None and is_unavailable_state(from_state):
        return False
    if from_state == to_state:
        return False
    if is_non_behavioural_entity(entity_id):
        return False
    return not (not allow_own and is_own_entity(entity_id))


def entity_allowed(
    entity_id: str,
    *,
    allow: Iterable[str] | None = None,
    deny: Iterable[str] | None = None,
) -> bool:
    """Apply allow/deny patterns.

    Patterns are case-insensitive ``fnmatch`` globs matched against the entity
    id.  Deny wins over allow.  An empty allow list means "allow everything".
    """
    name = entity_id.lower()

    def matches(pattern: str) -> bool:
        return fnmatch.fnmatchcase(name, pattern.strip().lower())

    deny_list = [p for p in (deny or ()) if p and p.strip()]
    if any(matches(p) for p in deny_list):
        return False
    allow_list = [p for p in (allow or ()) if p and p.strip()]
    if not allow_list:
        return True
    return any(matches(p) for p in allow_list)


__all__ = [
    "BEHAVIOURAL_DOMAINS",
    "ENERGY_DEVICE_CLASSES",
    "ENERGY_UNITS",
    "OWN_DOMAIN",
    "OWN_ENTITY_PREFIXES",
    "OWN_ENTITY_SAFE_SUFFIXES",
    "OWN_ENTITY_SAFE_SUFFIX_RE",
    "OWN_ENTITY_SAFE_RUNNING_RE",
    "POWER_DEVICE_CLASSES",
    "POWER_UNITS",
    "canonical_unit",
    "entity_allowed",
    "is_behavioural_state_change",
    "is_finite_number",
    "is_non_behavioural_entity",
    "is_own_entity",
    "is_own_output_entity_id",
    "is_unavailable_state",
    "normalize_unit",
    "parse_float",
    "parse_state_timestamp",
]
