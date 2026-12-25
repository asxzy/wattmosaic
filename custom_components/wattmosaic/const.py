"""Constants for the WattMosaic Home Assistant integration.

This module is deliberately free of Home Assistant imports so that the pure
logic helpers (``util.py``, ``api_client.py``, ``flow_logic.py``,
``service_logic.py``) can be unit-tested on a machine where
``homeassistant`` is not installed.
"""

from __future__ import annotations

DOMAIN = "wattmosaic"
NAME = "WattMosaic"
#: Device-registry name for the integration's engine (hub) device.
#:
#: Deliberately distinct from the App's own device ("WattMosaic Engine", the
#: Supervisor App/Add-on).  When both devices carried the same name Home
#: Assistant disambiguated the colliding entity ids with a ``_2`` suffix
#: (``sensor.wattmosaic_engine_total_incoming_power_2`` for all 14 globals).
#: Kept here so ``hub_device.py`` and both platforms agree on the one name.
HUB_DEVICE_NAME = f"{NAME} Integration"
MANUFACTURER = "WattMosaic"
VERSION = "0.3.0-dev.15"

#: Platforms forwarded by ``async_setup_entry`` (strings, so no HA import).
PLATFORMS: list[str] = ["sensor", "binary_sensor"]

#: Engine HTTP API base path.  The engine owns the schema; the integration is a
#: read-mostly client and never computes inference (master spec §7.2, D3).
API_BASE_PATH = "/api/v1"

#: Contract version mirrored from ``engine/wattmosaic_engine/contracts.py``.
#: This is a consumer-side expectation, not a competing schema definition.
#:
#: It must move with the engine: ``EngineClient._check_contract`` only tolerates
#: a *major*-version difference by refusing the connection, so a stale minor
#: here does not fail loudly -- it silently hides the fields a newer contract
#: added.  ``tests/unit/test_contracts.py`` pins the engine side; this file is
#: checked against it by ``tests/integration/test_ha_integration.py``.
CONTRACT_VERSION = "4.3.0"

HEADER_API_TOKEN = "X-API-Token"
HEADER_CONTRACT_VERSION = "X-WattMosaic-Contract-Version"

# --------------------------------------------------------------------------- #
# Config / options keys
# --------------------------------------------------------------------------- #

CONF_BASE_URL = "base_url"
CONF_API_TOKEN = "api_token"
CONF_SCAN_INTERVAL = "scan_interval"
CONF_STALE_AFTER = "stale_after"
CONF_UNAVAILABLE_AFTER = "unavailable_after"
CONF_CT_ASSIGNMENTS = "ct_assignments"
CONF_TOPOLOGY_STRUCTURAL_EDGES = "topology_structural_edges"
#: Legacy reconciliation key, mapped to a structural-edge count (ADR-0043).
CONF_TOPOLOGY_CONFIRMED = "topology_confirmed"
CONF_TOPOLOGY_VERSION = "topology_version"
#: Options-flow checkbox that branches into the per-device configuration step.
CONF_CONFIGURE_DEVICE = "configure_device"
#: Per-device opt-out of the energy entity: ``{device_id: bool}``.
#: Absent or true means "create it" (the behaviour before the option existed).
CONF_ENERGY_ENTITIES = "energy_entities"
#: Per-device link to an existing Home Assistant device:
#: ``{engine_device_id: ha_device_id}``.
#:
#: This is what makes WattMosaic *augment* an appliance that is already in Home
#: Assistant instead of showing its measurements under a parallel synthetic
#: device.  It is a Home Assistant placement decision, so it lives in the config
#: entry and never travels to the engine.
CONF_DEVICE_LINKS = "device_links"
#: Opt-in: let WattMosaic create devices for fixtures whose circuit membership it
#: learned from observed co-movement (ADR-0024).  Stored as an option so the
#: decision is the user's, survives restarts, and can be revoked.
CONF_AUTO_PLACEMENT = "auto_placement"
#: H2/H1: v3 endpoint-choice plan derived from legacy ``ct_assignments``.  The
#: config-entry migration writes it once; setup replays it as user edges/scopes
#: so stored declarations become user edges on the next replay (DEC-13).
CONF_V3_ENDPOINT_SETUP = "v3_endpoint_setup"

# --------------------------------------------------------------------------- #
# Defaults
# --------------------------------------------------------------------------- #

DEFAULT_SCAN_INTERVAL = 30
DEFAULT_STALE_AFTER = 120
DEFAULT_UNAVAILABLE_AFTER = 120
DEFAULT_REQUEST_TIMEOUT = 10
DEFAULT_MAX_RETRIES = 2
DEFAULT_BACKOFF_BASE = 0.5

#: Placement discovery is the one command whose cost grows with the window it
#: analyses, and it stays silent until it is done.  These mirror the engine's
#: own budget (``max(60, 5.0 s/h) + 1200``; see
#: ``engine/wattmosaic_engine/api/timeouts.py``) so the client does not cut a
#: request short that the engine and gateway are still willing to finish.  They
#: are duplicated rather than imported because the custom component must not
#: depend on the engine package.
SLOW_COMMANDS = frozenset({"discover_placements"})
DISCOVERY_HISTORY_BASE_S = 60.0
DISCOVERY_HISTORY_PER_HOUR_S = 5.0
DISCOVERY_FIT_OVERHEAD_S = 1200.0
DISCOVERY_MAX_LOOKBACK_H = 2160.0
#: What the engine assumes when a caller omits ``lookback_hours``.
DISCOVERY_DEFAULT_LOOKBACK_H = 24.0

MIN_SCAN_INTERVAL = 5
MAX_SCAN_INTERVAL = 3600
MIN_STALE_AFTER = 10
MAX_STALE_AFTER = 86400
MIN_UNAVAILABLE_AFTER = 10
MAX_UNAVAILABLE_AFTER = 86400

# --------------------------------------------------------------------------- #
# Enumerations mirrored from the contract (kept as plain strings)
# --------------------------------------------------------------------------- #

CT_ROLES: tuple[str, ...] = ("main", "branch", "unknown")
CT_ROLE_MAIN = "main"
CT_ROLE_BRANCH = "branch"
CT_ROLE_UNKNOWN = "unknown"

PHASES: tuple[str, ...] = ("l1", "l2", "both", "unknown")
PHASE_UNKNOWN = "unknown"

POLARITIES: tuple[str, ...] = ("normal", "inverted")
POLARITY_NORMAL = "normal"

SOURCES: tuple[str, ...] = ("direct_measured", "inferred", "model_estimated", "unknown")

#: Per-device taxonomy axes from the contract (ADR-0011).  Mirrored as plain
#: string tuples so ``flow_logic`` stays importable without Home Assistant.
DEVICE_TYPES: tuple[str, ...] = (
    "light",
    "light_group",
    "fan",
    "pump",
    "hvac_heat",
    "hvac_cool",
    "hvac_combined",
    "water_heater",
    "appliance",
    "refrigeration",
    "ev_charger",
    "electronics",
    "socket",
    "motor",
    "humidifier",
    "dehumidifier",
    "sauna",
    "hot_tub",
    "other",
    "unknown",
)

CONNECTIVITY_LEVELS: tuple[str, ...] = ("connected", "not_connected", "unknown")

MONITORING_LEVELS: tuple[str, ...] = (
    "shared",
    "home_total_only",
    "unmonitored",
    "unknown",
)

POWER_BEHAVIORS: tuple[str, ...] = ("fixed", "variable", "complex", "unknown")

LIGHT_TYPES: tuple[str, ...] = (
    "led",
    "incandescent",
    "halogen",
    "cfl",
    "fluorescent",
    "smart_bulb",
    "unknown",
)

QUALITY_STATES: tuple[str, ...] = ("good", "degraded", "stale", "bad", "missing")

#: Ordered evidence grades from the engine (ADR-0013).  A *grade*, not a
#: probability: it answers "what kind of evidence produced this number?".
#: ``confidence`` remains an independent, finer-grained engineering score.
CONFIDENCE_TIERS: tuple[str, ...] = (
    "tier_0_unknown",
    "tier_1_modelled",
    "tier_2_inferred",
    "tier_3_measured",
    "tier_4_verified",
)

MODEL_STATES: tuple[str, ...] = (
    "valid",
    "frozen",
    "invalid",
    "not_required",
    "unknown",
)

#: Quality states that must never be published as a *current* measurement.
UNPUBLISHABLE_QUALITY: frozenset[str] = frozenset({"stale", "missing", "bad"})

#: A device is shown as "running" above this threshold (watts).
RUNNING_POWER_THRESHOLD_W = 1.0

# --------------------------------------------------------------------------- #
# Entity keys (used by sensor/binary_sensor and translations)
# --------------------------------------------------------------------------- #

DEVICE_SENSOR_KEYS: tuple[str, ...] = (
    "power",
    "energy",
    "source",
    "confidence",
    "confidence_tier",
    "sample_count",
    "model_validity",
    "operating_stage",
    "last_inference",
    "data_quality",
    "estimate_status",
    "identifiability",
)

#: Contract-3.0 enum option lists (HB §8.4/§8.5).  Kept as plain string tuples
#: so the pure modules stay importable without ``homeassistant``.  Every option
#: is listed: HA logs an invalid-state error when an entity publishes a value
#: outside its declared options.
ESTIMATE_STATUSES: tuple[str, ...] = ("measured", "estimated", "allocated", "unknown")
IDENTIFIABILITY_STATUSES: tuple[str, ...] = (
    "identifiable",
    "partially_identifiable",
    "group_identifiable",
    "non_identifiable",
    "insufficient_evidence",
)

#: A group that stops being published stays visible but unavailable for this
#: long, so a transient gap cannot delete its entity/statistics (H1 step 4).
GROUP_RETAIN_AFTER_DISAPPEAR_S: int = 7 * 24 * 3600

DEVICE_BINARY_KEYS: tuple[str, ...] = ("running",)

GLOBAL_SENSOR_KEYS: tuple[str, ...] = (
    "total_power",
    "l1_power",
    "l2_power",
    "direct_measured_power",
    "inferred_power",
    "model_estimated_power",
    "unknown_power",
    "reconciliation_error",
    "accounted_fraction",
    "quality_score",
    "engine_status",
    "last_update",
)

GLOBAL_BINARY_KEYS: tuple[str, ...] = ("engine_reachable", "learning_active")

# The confirm-topology button was removed at the 3.0 cutover: topology changes
# now go through the engine's per-edge v3 routes, not a single parameterless
# confirm action.

# --------------------------------------------------------------------------- #
# Services
# --------------------------------------------------------------------------- #

SERVICE_START_LEARNING = "start_learning"
SERVICE_PAUSE_LEARNING = "pause_learning"
SERVICE_RESUME_LEARNING = "resume_learning"
SERVICE_ACCEPT_SAMPLE = "accept_sample"
SERVICE_REJECT_SAMPLE = "reject_sample"
SERVICE_REBUILD_MODEL = "rebuild_model"
SERVICE_FREEZE_MODEL = "freeze_model"
SERVICE_UNFREEZE_MODEL = "unfreeze_model"
SERVICE_RESET_DEVICE_MODEL = "reset_device_model"
SERVICE_REBUILD_TOPOLOGY = "rebuild_topology"
SERVICE_RUN_DIAGNOSTICS = "run_diagnostics"
SERVICE_EXPORT_DEVICE_DATA = "export_device_data"
#: Learn which fixtures sit on which CT row from recorded history and, if the
#: user consents, create the devices (ADR-0024).  Analysis is read-only; only
#: ``apply: true`` writes, and that is what the confirmation gate protects.
SERVICE_DISCOVER_PLACEMENTS = "discover_placements"

SERVICES: tuple[str, ...] = (
    SERVICE_START_LEARNING,
    SERVICE_PAUSE_LEARNING,
    SERVICE_RESUME_LEARNING,
    SERVICE_ACCEPT_SAMPLE,
    SERVICE_REJECT_SAMPLE,
    SERVICE_REBUILD_MODEL,
    SERVICE_FREEZE_MODEL,
    SERVICE_UNFREEZE_MODEL,
    SERVICE_RESET_DEVICE_MODEL,
    SERVICE_REBUILD_TOPOLOGY,
    SERVICE_RUN_DIAGNOSTICS,
    SERVICE_EXPORT_DEVICE_DATA,
    SERVICE_DISCOVER_PLACEMENTS,
)

#: Destructive commands require an explicit ``confirm: true`` service field.
DESTRUCTIVE_SERVICES: frozenset[str] = frozenset(
    {
        SERVICE_RESET_DEVICE_MODEL,
        SERVICE_REBUILD_TOPOLOGY,
        SERVICE_REJECT_SAMPLE,
    }
)

#: Services that return a response payload to the caller.
RESPONSE_SERVICES: frozenset[str] = frozenset(
    {
        SERVICE_RUN_DIAGNOSTICS,
        SERVICE_EXPORT_DEVICE_DATA,
        SERVICE_DISCOVER_PLACEMENTS,
    }
)

#: Services that are read-only *unless* a parameter asks them to write.
#:
#: ``discover_placements`` analyses history without changing anything; passing
#: ``apply: true`` creates devices.  Gating the whole service would block the
#: harmless analysis, and gating nothing would let a write through unconfirmed,
#: so the confirmation is required exactly when the write is requested.
APPLY_CONFIRMATION_SERVICES: frozenset[str] = frozenset({SERVICE_DISCOVER_PLACEMENTS})

# --------------------------------------------------------------------------- #
# Diagnostics / redaction
# --------------------------------------------------------------------------- #

REDACTED = "**REDACTED**"
TOKEN_CONFIGURED_LABEL = "configured"
TOKEN_PLACEHOLDERS: tuple[str, ...] = (    "replace-with-a-random-local-token",
    "changeme",
    "change-me",
)
