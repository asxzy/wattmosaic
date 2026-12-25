"""Pure configuration-flow logic (no Home Assistant imports).

Everything the UI wizard needs to *decide* lives here so it can be tested on a
machine without ``homeassistant``.  The flow classes in ``config_flow.py`` are
only presentation + HTTP orchestration around these helpers.
"""

from __future__ import annotations

import re
from collections.abc import Collection, Iterable, Mapping, Sequence
from typing import Any
from urllib.parse import quote

from .const import (
    CONF_AUTO_PLACEMENT,
    CONNECTIVITY_LEVELS,
    CT_ROLE_MAIN,
    CT_ROLE_UNKNOWN,
    CT_ROLES,
    DEFAULT_SCAN_INTERVAL,
    DEFAULT_STALE_AFTER,
    DEFAULT_UNAVAILABLE_AFTER,
    DEVICE_TYPES,
    LIGHT_TYPES,
    MAX_SCAN_INTERVAL,
    MAX_STALE_AFTER,
    MAX_UNAVAILABLE_AFTER,
    MIN_SCAN_INTERVAL,
    MIN_STALE_AFTER,
    MIN_UNAVAILABLE_AFTER,
    MONITORING_LEVELS,
    PHASE_UNKNOWN,
    PHASES,
    POLARITIES,
    POLARITY_NORMAL,
    POWER_BEHAVIORS,
)
from .state_links import DEFAULT_STATE_LINK_ROLE, HA_ENTITY_ROLES, LinkResolution
from .util import as_bool, as_float, as_int, normalise_base_url, sanitize_text

#: Form field for the per-device energy-entity opt-in.  Integration-side only:
#: it is stored in the config entry, never sent to the engine.
ENERGY_ENTITY_FIELD = "create_energy_sensor"

#: Form field that links an engine device to an existing Home Assistant device.
#: Integration-side only: the engine has no concept of an HA device id, and
#: sending one would make a display decision look like electrical knowledge.
DEVICE_LINK_FIELD = "ha_device_id"

#: Default for ``CTChannel.measurement_multiplier``.  The monitor usually applies
#: its "circuit multiplier" itself and already publishes the full load, so
#: the engine must not scale again unless the user says so per circuit.
DEFAULT_MULTIPLIER = 1.0

#: A multiplier is a small integer factor in practice (the vendor app offers
#: 2 or 3).  The bound is deliberately generous but finite: it rejects a typo
#: such as 20 for 2.0 while still allowing a fractional correction.
MIN_MULTIPLIER = 0.01
MAX_MULTIPLIER = 100.0


def _as_multiplier(value: Any) -> float:
    """Coerce a stored multiplier to a float, defaulting to 1.0 when unusable.

    An out-of-range *number* is deliberately preserved rather than clamped.
    Clamping here would silently turn a typed ``200`` into ``1.0`` -- the circuit
    would then be reported at one hundredth of its load with no error shown.
    Range is a *validation* rule (:func:`validate_assignments`), so the value has
    to survive normalisation for that check to be able to see it.
    """
    number = as_float(value)
    if number is None:
        return DEFAULT_MULTIPLIER
    return float(number)

# --------------------------------------------------------------------------- #
# Connection step
# --------------------------------------------------------------------------- #


def validate_connection(base_url: Any, api_token: Any = None) -> dict[str, str]:
    """Validate the connection step.  Returns ``{field: error_key}``.

    The token is never echoed or included in an error message.
    """
    errors: dict[str, str] = {}
    if normalise_base_url(base_url) is None:
        errors["base_url"] = "invalid_url"
    if api_token is not None and not isinstance(api_token, str):
        errors["api_token"] = "invalid_token"
    return errors


def connection_defaults(data: Mapping[str, Any] | None) -> dict[str, Any]:
    data = data or {}
    return {
        "base_url": data.get("base_url", ""),
        # Never pre-fill an existing token: show a flag instead.
        "api_token": "",
        "token_configured": bool(data.get("api_token")),
    }


#: Announced port assumed when the App does not state one.  Matches the gateway
#: port in ``addon/config.yaml`` and ``run.sh``.
DEFAULT_ENGINE_PORT = 8787

#: One DNS label: no leading/trailing hyphen, at most 63 characters.
_LABEL = r"[A-Za-z0-9_](?:[A-Za-z0-9_-]{0,61}[A-Za-z0-9_])?"
#: A bare host name (optionally fully qualified) — no scheme, path, userinfo,
#: port or whitespace.  Discovery data is untrusted, so it is matched, not
#: repaired.
_HOSTNAME_RE = re.compile(rf"^{_LABEL}(?:\.{_LABEL})*\.?$")
#: A bracketed IPv6 literal, which is the only host form containing ``:``.
_IPV6_RE = re.compile(r"^\[[0-9A-Fa-f:.]+\]$")
#: Names that point Home Assistant at itself rather than at an App container.
_LOOPBACK_NAMES = frozenset(
    {"localhost", "localhost.localdomain", "ip6-localhost", "ip6-loopback"}
)
_LOOPBACK_ADDRESSES = frozenset({"127.0.0.1", "0.0.0.0", "::1", "[::1]"})


def _is_bare_host(value: str) -> bool:
    """True if ``value`` is a host name only, with no URL syntax around it."""
    if not value or any(ch.isspace() for ch in value):
        return False
    if _IPV6_RE.match(value):
        return True
    return bool(_HOSTNAME_RE.match(value))


def discovered_base_url(config: Mapping[str, Any] | None) -> str | None:
    """The engine URL implied by a Supervisor discovery message.

    The App announces ``{"host": ..., "port": ...}``.  Home Assistant's own
    service-discovery examples put the port in the config as a string, so both
    a string and a number are accepted.  A message without a host is useless and
    returns ``None``.

    The host must be a bare host name: anything carrying a scheme, a path, a
    query, userinfo or its own port is rejected rather than reinterpreted.
    This message comes from another container, so ``user@evil.example`` must not
    become ``http://evil.example`` and ``host/path`` must not fold the port into
    a path.

    The result is normalised through the same ``normalise_base_url`` the manual
    step uses, so a discovered entry and a hand-typed entry for the same engine
    compare equal — which is what makes the unique id (and therefore the
    "already configured" check) consistent across both paths.

    No scheme is honoured from the message: discovery is only ever produced on
    the Supervisor's private network, where plain HTTP is the only option.  A
    message can therefore not downgrade or redirect an existing HTTPS setup.
    """
    if not isinstance(config, Mapping):
        return None
    host = config.get("host")
    if not isinstance(host, str):
        return None
    host = host.strip()
    if not _is_bare_host(host):
        return None
    if host.lower() in _LOOPBACK_NAMES or host.lower() in _LOOPBACK_ADDRESSES:
        # ``localhost`` would point Home Assistant at itself.
        return None
    port = config.get("port", DEFAULT_ENGINE_PORT)
    if isinstance(port, bool) or not isinstance(port, (int, str)):
        port = DEFAULT_ENGINE_PORT
    port_text = str(port).strip()
    if not port_text.isdigit() or not (1 <= int(port_text) <= 65535):
        port_text = str(DEFAULT_ENGINE_PORT)
    return normalise_base_url(f"http://{host}:{port_text}")


# --------------------------------------------------------------------------- #
# Settings step
# --------------------------------------------------------------------------- #


def validate_settings(
    scan_interval: Any,
    stale_after: Any,
    unavailable_after: Any,
) -> dict[str, str]:
    """Validate polling/threshold options.  Returns ``{field: error_key}``."""
    errors: dict[str, str] = {}

    def _check(name: str, value: Any, low: int, high: int, default: int) -> int | None:
        if value in (None, ""):
            return default
        number = as_int(value)
        if number is None:
            errors[name] = "invalid_number"
            return None
        if number < low or number > high:
            errors[name] = "out_of_range"
            return None
        return number

    interval = _check(
        "scan_interval", scan_interval, MIN_SCAN_INTERVAL, MAX_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL
    )
    stale = _check("stale_after", stale_after, MIN_STALE_AFTER, MAX_STALE_AFTER, DEFAULT_STALE_AFTER)
    unavailable = _check(
        "unavailable_after",
        unavailable_after,
        MIN_UNAVAILABLE_AFTER,
        MAX_UNAVAILABLE_AFTER,
        DEFAULT_UNAVAILABLE_AFTER,
    )

    if interval is not None and stale is not None and stale < interval:
        # A stale threshold below the poll interval would flap every cycle.
        errors["stale_after"] = "stale_below_interval"
    if unavailable is not None and stale is not None and unavailable < stale:
        errors["unavailable_after"] = "unavailable_below_stale"
    return errors


def settings_defaults(config: Mapping[str, Any] | None) -> dict[str, Any]:
    config = config or {}
    return {
        "scan_interval": as_int(config.get("scan_interval")) or DEFAULT_SCAN_INTERVAL,
        "stale_after": as_int(config.get("stale_after")) or DEFAULT_STALE_AFTER,
        "unavailable_after": as_int(config.get("unavailable_after"))
        or DEFAULT_UNAVAILABLE_AFTER,
    }


def normalise_settings(data: Mapping[str, Any]) -> dict[str, int]:
    """Return validated settings (assumes :func:`validate_settings` passed)."""
    defaults = settings_defaults(data)
    return {
        "scan_interval": as_int(data.get("scan_interval")) or defaults["scan_interval"],
        "stale_after": as_int(data.get("stale_after")) or defaults["stale_after"],
        "unavailable_after": as_int(data.get("unavailable_after"))
        or defaults["unavailable_after"],
    }


def auto_placement_enabled(config: Mapping[str, Any] | None) -> bool:
    """Whether the user has opted in to WattMosaic creating devices by itself.

    Off unless explicitly enabled, and only ``True`` counts.  A missing key, a
    string, or any other value is *not* consent: this flag authorises a write to
    the configuration store, so the default has to fail closed.
    """
    config = config or {}
    return as_bool(config.get(CONF_AUTO_PLACEMENT), default=False)


def placement_request_parameters(
    config: Mapping[str, Any] | None,
    parameters: Mapping[str, Any] | None,
) -> dict[str, Any]:
    """Add the user's stored auto-placement choice to a request.

    The engine's own flag is an environment variable fixed at launch, so it
    cannot reflect a checkbox the user just ticked.  The integration therefore
    states the decision explicitly on every call.

    An explicit ``apply`` in the request always wins: a caller who asked for
    analysis only must not get writes because a stored option says so.  When it
    is absent the stored option decides, and the engine still refuses to write if
    neither grants permission -- two independent no's are better than one.
    """
    merged = dict(parameters or {})
    if merged.get("apply") is None:
        merged["apply"] = auto_placement_enabled(config)
    return merged


# --------------------------------------------------------------------------- #
# Topology / channel normalisation
# --------------------------------------------------------------------------- #


def normalise_channels(topology: Mapping[str, Any] | None) -> list[dict[str, Any]]:
    """Extract a stable, ordered channel list from a ``Topology`` payload."""
    if not isinstance(topology, Mapping):
        return []
    raw = topology.get("channels")
    if not isinstance(raw, list):
        return []
    channels: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in raw:
        if not isinstance(item, Mapping):
            continue
        ct_id = item.get("ct_id")
        if not isinstance(ct_id, str) or not ct_id.strip() or ct_id in seen:
            continue
        seen.add(ct_id)
        channels.append(
            {
                "ct_id": ct_id,
                "entity_id": str(item.get("entity_id") or ""),
                "name": str(item.get("name") or ct_id),
                "ct_type": str(item.get("ct_type") or CT_ROLE_UNKNOWN),
                "phase": str(item.get("phase") or PHASE_UNKNOWN),
                "polarity": str(item.get("polarity") or POLARITY_NORMAL),
                "device_id": item.get("device_id") if isinstance(item.get("device_id"), str) else None,
                "paired_ct_id": item.get("paired_ct_id")
                if isinstance(item.get("paired_ct_id"), str)
                else None,
                "parent_ct_id": item.get("parent_ct_id")
                if isinstance(item.get("parent_ct_id"), str)
                else None,
                "alias_of_ct_id": item.get("alias_of_ct_id")
                if isinstance(item.get("alias_of_ct_id"), str)
                else None,
                "measurement_multiplier": _as_multiplier(item.get("measurement_multiplier")),
                "enabled": bool(item.get("enabled", True)),
                "topology_status": str(item.get("topology_status") or "candidate"),
            }
        )
    return channels


def is_double_pole_ct(channel: Mapping[str, Any]) -> bool:
    """Heuristic used only to *suggest* pairing, never to commit it."""
    ct_id = str(channel.get("ct_id") or "")
    name = str(channel.get("name") or "")
    return str(channel.get("phase") or "") == "both" or bool(
        re.search(r"(?i)(?:^|[_\s-])ct(?:1|2)(?:$|[_\s-])", ct_id + " " + name)
    )


def _raw_sibling(ct_id: str, present: Collection[str]) -> str | None:
    """The naive 1<->2 counterpart of a channel id, or ``None``.

    Only legs 1 and 2 are ever paired.  A third leg (``ct3``) is a separate
    circuit, not half of a 240 V load -- defect #28 is precisely that mistake
    made in the other direction.  Anything that is not a 1 or a 2 therefore
    has no counterpart at all.
    """
    # Preferred: an explicit ``ctN`` marker anywhere in the id, which covers
    # real HA entity ids such as ``panel_a_circuit_ct1_power``.
    match = re.search(r"(?i)ct([1-9])(?![0-9])", ct_id)
    if match:
        leg = match.group(1)
        if leg not in ("1", "2"):
            return None
        other = "2" if leg == "1" else "1"
        sibling = ct_id[: match.start()] + f"ct{other}" + ct_id[match.end() :]
        return sibling if sibling in present else None

    # Fallback: a trailing integer, e.g. ``channel_1`` <-> ``channel_2``.
    match = re.search(r"(?i)(.*?)(\d+)$", ct_id)
    if not match:
        return None
    prefix, number = match.group(1), match.group(2)
    if number not in ("1", "2"):
        return None
    sibling = f"{prefix}{2 if number == '1' else 1}"
    return sibling if sibling in present else None


def suggested_pair(channel: Mapping[str, Any], channels: Sequence[Mapping[str, Any]]) -> str | None:
    """Suggest the sibling CT of a likely double-pole pair (CT1 <-> CT2).

    A suggestion is only offered when it is *reciprocal*.  ``validate_assignments``
    rejects a one-sided pair, and the wizard renders every channel's default from
    this function, so a non-reciprocal guess would make the confirm step unable
    to accept its own defaults -- a dead end the user cannot escape, because the
    fix would be to know which channel to edit by hand.
    """
    ct_id = str(channel.get("ct_id") or "")
    by_id = {str(c.get("ct_id") or ""): c for c in channels}
    present = set(by_id)

    declared = channel.get("paired_ct_id")
    if declared:
        partner = by_id.get(str(declared))
        if partner is not None and str(partner.get("paired_ct_id") or "") == ct_id:
            return str(declared)
        # A declared pair the other side does not repeat is dropped here; the
        # structural guess below may still find a legitimate partner.

    sibling = _raw_sibling(ct_id, present)
    if sibling is None:
        return None
    return sibling if _raw_sibling(sibling, present) == ct_id else None


def descendant_ids(ct_id: str, channels: Sequence[Mapping[str, Any]]) -> set[str]:
    """All CT ids that sit (transitively) under ``ct_id`` in the given channels.

    Used by the wizard to keep a cycle out of the parent dropdown: a CT's own
    descendant can never be offered as its parent.
    """
    children: dict[str, list[str]] = {}
    for channel in channels:
        cid = str(channel.get("ct_id") or "")
        parent = channel.get("parent_ct_id")
        if cid and isinstance(parent, str) and parent:
            children.setdefault(parent, []).append(cid)
    out: set[str] = set()
    stack = list(children.get(ct_id, ()))
    while stack:
        current = stack.pop()
        if current in out:
            continue
        out.add(current)
        stack.extend(children.get(current, ()))
    return out


def nesting_candidates(channel: Mapping[str, Any]) -> list[str]:
    """Parent CT ids that discovery *proposed* for this channel.

    Discovery writes them to ``metadata.nesting_candidates`` after measuring
    containment and closure between channels.  They are proposals only: a
    candidate never becomes a parent link until the user accepts it in the
    wizard, which keeps an inferred wiring fact out of the published topology.
    """
    meta = channel.get("metadata")
    if not isinstance(meta, Mapping):
        return []
    raw = meta.get("nesting_candidates")
    if not isinstance(raw, list):
        return []
    return [str(item) for item in raw if isinstance(item, str) and item]


def suggested_parent(
    channel: Mapping[str, Any],
    channels: Sequence[Mapping[str, Any]],
) -> str | None:
    """The single credible parent to pre-select, or ``None``.

    A suggestion is only made when discovery found exactly one candidate and that
    candidate is not the channel's own descendant (which would be a cycle).  Two
    competing candidates mean the evidence is ambiguous, and pre-selecting either
    one would present a guess as a measurement -- so the wizard leaves the field
    empty and the user decides.
    """
    ct_id = str(channel.get("ct_id") or "")
    candidates = nesting_candidates(channel)
    if len(candidates) != 1:
        return None
    candidate = candidates[0]
    if candidate == ct_id or candidate in descendant_ids(ct_id, channels):
        return None
    return candidate


def alias_candidates(channel: Mapping[str, Any]) -> list[str]:
    """CT ids that discovery proposed as the *same conductor* as this one.

    Recorded in ``metadata.alias_candidates``.  An alias is not a parent: the
    channel still measures a real wire, but another CT already measures that same
    wire, so summing both would double count.  Kept separate from
    ``nesting_candidates`` so the two questions never get confused.
    """
    meta = channel.get("metadata")
    if not isinstance(meta, Mapping):
        return []
    raw = meta.get("alias_candidates")
    if not isinstance(raw, list):
        return []
    return [str(item) for item in raw if isinstance(item, str) and item]


def suggested_alias(
    channel: Mapping[str, Any],
    channels: Sequence[Mapping[str, Any]],
) -> str | None:
    """The single credible alias to pre-select, or ``None``.

    Same rule as ``suggested_parent``: only an unambiguous, non-self, non-cyclic
    proposal is pre-selected.  A declared pairing or declared parent already
    answers the question, so it suppresses the suggestion rather than competing
    with it.
    """
    ct_id = str(channel.get("ct_id") or "")
    if channel.get("paired_ct_id") or channel.get("parent_ct_id"):
        return None
    candidates = alias_candidates(channel)
    if len(candidates) != 1:
        return None
    candidate = candidates[0]
    if candidate == ct_id or candidate in descendant_ids(ct_id, channels):
        return None
    return candidate


def apply_nesting_candidates(
    topology: Mapping[str, Any] | None,
    payload: Mapping[str, Any] | None,
) -> dict[str, Any]:
    """Attach discovery's *proposed* parents and aliases to a copy of the topology.

    The proposals are stored in each channel's ``metadata`` only.
    ``parent_ct_id`` and ``alias_of_ct_id`` are left untouched, so nothing is
    applied: the wizard can pre-select a single unambiguous candidate and the
    user confirms it.

    Two kinds of proposal are recorded, because they answer different questions:

    ``nesting_candidates``
        "what feeds this CT?"  A panel feed that stays inside a container.
    ``alias_candidates``
        "is this CT the same conductor as another?"  A duplicate feed, which must
        not be summed as a second feed.  This is *not* a nesting: a nested feed
        is still a real, separate measurement below its parent, while an alias is
        the same wire seen twice.
    """
    result = dict(topology or {})
    raw_channels = result.get("channels")
    if not isinstance(raw_channels, list):
        return result
    proposals = (payload or {}).get("candidate_parents")
    aliases = (payload or {}).get("candidate_aliases")
    if not isinstance(proposals, Mapping) and not isinstance(aliases, Mapping):
        return result
    channels: list[dict[str, Any]] = []
    for item in raw_channels:
        if not isinstance(item, Mapping):
            continue
        channel = dict(item)
        ct_id = str(channel.get("ct_id") or "")
        parents = proposals.get(ct_id) if isinstance(proposals, Mapping) else None
        alias = aliases.get(ct_id) if isinstance(aliases, Mapping) else None
        metadata = dict(channel.get("metadata") or {})
        if isinstance(parents, list) and parents:
            metadata["nesting_candidates"] = [str(p) for p in parents]
        if isinstance(alias, str) and alias:
            metadata["alias_candidates"] = [alias]
        if metadata != dict(channel.get("metadata") or {}):
            channel["metadata"] = metadata
        channels.append(channel)
    result["channels"] = channels
    return result


def assignment_defaults(
    channel: Mapping[str, Any],
    existing: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Form defaults for one CT, never inventing a confirmed mapping."""
    existing = existing or {}
    return {
        "role": str(existing.get("role") or channel.get("ct_type") or CT_ROLE_UNKNOWN),
        "phase": str(existing.get("phase") or channel.get("phase") or PHASE_UNKNOWN),
        "polarity": str(existing.get("polarity") or channel.get("polarity") or POLARITY_NORMAL),
        "paired_ct_id": existing.get("paired_ct_id")
        if existing.get("paired_ct_id") is not None
        else (channel.get("paired_ct_id") or ""),
        "parent_ct_id": existing.get("parent_ct_id")
        if existing.get("parent_ct_id") is not None
        else (channel.get("parent_ct_id") or ""),
        "alias_of_ct_id": existing.get("alias_of_ct_id")
        if existing.get("alias_of_ct_id") is not None
        else (channel.get("alias_of_ct_id") or ""),
        "measurement_multiplier": _as_multiplier(
            existing.get("measurement_multiplier", channel.get("measurement_multiplier"))
        ),
        "device_id": existing.get("device_id")
        if existing.get("device_id") is not None
        else (channel.get("device_id") or ""),
        "enabled": bool(existing.get("enabled", channel.get("enabled", True))),
    }


#: Roles that may contain another CT.  An ``unknown`` role is not a container;
#: ``main`` may nest to any depth (service -> panel -> sub-panel).
CONTAINER_ROLES: tuple[str, ...] = (CT_ROLE_MAIN, "branch")


def normalise_assignment(
    submitted: Mapping[str, Any] | None,
    channel: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Coerce one submitted CT assignment into the stored shape."""
    submitted = submitted or {}
    channel = channel or {}
    role = str(submitted.get("role") or channel.get("ct_type") or CT_ROLE_UNKNOWN).lower()
    phase = str(submitted.get("phase") or channel.get("phase") or PHASE_UNKNOWN).lower()
    polarity = str(submitted.get("polarity") or channel.get("polarity") or POLARITY_NORMAL).lower()
    if role not in CT_ROLES:
        role = CT_ROLE_UNKNOWN
    if phase not in PHASES:
        phase = PHASE_UNKNOWN
    if polarity not in POLARITIES:
        polarity = POLARITY_NORMAL

    def _clean(value: Any) -> str | None:
        if isinstance(value, str) and value.strip():
            return value.strip()
        return None

    return {
        "role": role,
        "phase": phase,
        "polarity": polarity,
        "paired_ct_id": _clean(submitted.get("paired_ct_id")),
        "parent_ct_id": _clean(submitted.get("parent_ct_id")),
        "alias_of_ct_id": _clean(submitted.get("alias_of_ct_id")),
        "measurement_multiplier": _as_multiplier(
            submitted.get("measurement_multiplier", channel.get("measurement_multiplier"))
        ),
        "device_id": _clean(submitted.get("device_id")),
        "enabled": bool(submitted.get("enabled", channel.get("enabled", True))),
    }


def _parent_cycle(ct_id: str, parents: Mapping[str, str | None]) -> bool:
    """Whether following ``parent`` links from ``ct_id`` returns to it."""
    seen = {ct_id}
    current = parents.get(ct_id)
    while current:
        if current in seen:
            return True
        seen.add(current)
        current = parents.get(current)
    return False


def _alias_cycle(ct_id: str, aliases: Mapping[str, str | None]) -> bool:
    """Whether following ``alias_of`` links from ``ct_id`` returns to it."""
    seen = {ct_id}
    current = aliases.get(ct_id)
    while current:
        if current in seen:
            return True
        seen.add(current)
        current = aliases.get(current)
    return False


def _pair_crosses_devices(
    assignments: Mapping[str, Mapping[str, Any]],
) -> list[str]:
    """Error keys for a pair that joins two *different* devices.

    A pair is the two legs of ONE double-pole load: the engine sums a declared
    pair, so pairing two different devices would make each report the other's
    power as well and attribute the same watts twice.

    The rule is role-independent on purpose.  It used to be gated on the retired
    ``dedicated_device`` role, which meant that once the role was expressed as
    ``branch`` no input could ever reach it, and a cross-device pair slipped
    through.  A branch CT may name the device on its circuit just as a former
    dedicated CT did, so the only thing that matters is that both halves carry a
    ``device_id`` and the ids differ.

    ``assignments`` is the submitted mapping; each entry is normalised here so a
    caller may pass the raw payload.  A pair whose other half is missing, or is
    not reciprocal, is left to the structural pairing rules in
    :func:`validate_assignments` so the user sees that error rather than a
    consequence of it.
    """
    normalised = {
        str(ct_id): normalise_assignment(raw) for ct_id, raw in assignments.items()
    }
    errors: list[str] = []
    for ct_id, assignment in normalised.items():
        pair = assignment["paired_ct_id"]
        if not pair:
            continue
        other = normalised.get(str(pair))
        if other is None or other["paired_ct_id"] != ct_id:
            continue
        device = assignment["device_id"]
        other_device = other["device_id"]
        if device and other_device and other_device != device:
            errors.append(f"pair_crosses_devices:{ct_id}:{pair}")
    return errors


def validate_assignments(
    assignments: Mapping[str, Mapping[str, Any]],
    channels: Sequence[Mapping[str, Any]] | None = None,
) -> list[str]:
    """Validate the whole assignment set.  Returns user-facing error keys.

    Rules (documented in ``docs/integration.md``):

    * a CT cannot pair with itself
    * a ``main`` CT needs a concrete phase (l1/l2/both)
    * pairing is reciprocal
    * a pair joins the two legs of one load, so two paired CTs naming different
      devices are rejected
    * ``both`` phase requires a paired CT (double-pole halves)
    * a parent CT must exist, must be a container, and must not form a cycle
    * an ``alias_of_ct_id`` must exist, must not be self, and must not cycle
    * a multiplier must be a positive finite number

    Nesting is *not* an error at any depth: a main CT may sit under another
    main CT (service -> panel -> sub-panel), and the engine counts only the
    outermost feed of each branch.  What is rejected is a structurally
    impossible claim -- a parent that does not exist, a parent that is itself a
    single device's CT, or a loop.
    """
    errors: list[str] = []
    known = {str(c.get("ct_id")) for c in channels} if channels else None
    normalised = {str(ct_id): normalise_assignment(raw) for ct_id, raw in assignments.items()}

    roles = {ct_id: a["role"] for ct_id, a in normalised.items()}
    parents: dict[str, str | None] = {ct_id: a["parent_ct_id"] for ct_id, a in normalised.items()}
    aliases: dict[str, str | None] = {
        ct_id: a["alias_of_ct_id"] for ct_id, a in normalised.items()
    }

    for ct_id, assignment in normalised.items():
        role = assignment["role"]
        phase = assignment["phase"]
        pair = assignment["paired_ct_id"]

        if known is not None and ct_id not in known:
            errors.append(f"unknown_channel:{ct_id}")
            continue
        if role == CT_ROLE_MAIN and phase == PHASE_UNKNOWN:
            errors.append(f"main_needs_phase:{ct_id}")
        if pair and pair == ct_id:
            errors.append(f"self_pair:{ct_id}")
        if pair:
            other = assignments.get(pair)
            if other is None:
                errors.append(f"pair_missing:{ct_id}:{pair}")
            else:
                other_assignment = normalise_assignment(other)
                if other_assignment["paired_ct_id"] != ct_id:
                    errors.append(f"pair_not_reciprocal:{ct_id}:{pair}")
        if phase == "both" and not pair:
            errors.append(f"both_needs_pair:{ct_id}")

        parent = assignment["parent_ct_id"]
        if parent is not None:
            if known is not None and parent not in known:
                errors.append(f"parent_unknown:{ct_id}:{parent}")
            elif parent == ct_id:
                errors.append(f"parent_self:{ct_id}")
            elif not _is_container(parent, roles.get(parent)):
                # Parent is declared in this same submission with a role that
                # cannot contain anything (a single device's CT, or unknown).
                errors.append(f"parent_not_container:{ct_id}:{parent}")
            elif _parent_cycle(ct_id, parents):
                errors.append(f"parent_cycle:{ct_id}")

        alias = assignment["alias_of_ct_id"]
        if alias is not None:
            if known is not None and alias not in known:
                errors.append(f"alias_unknown:{ct_id}:{alias}")
            elif alias == ct_id:
                errors.append(f"alias_self:{ct_id}")
            elif _alias_cycle(ct_id, aliases):
                errors.append(f"alias_cycle:{ct_id}")

        multiplier = assignment["measurement_multiplier"]
        if not isinstance(multiplier, (int, float)) or not (
            MIN_MULTIPLIER <= float(multiplier) <= MAX_MULTIPLIER
        ):
            errors.append(f"multiplier_out_of_range:{ct_id}")

    errors.extend(_pair_crosses_devices(assignments))

    return errors


def _is_container(ct_id: str, role: str | None) -> bool:
    """Whether a CT with ``role`` may be declared as another CT's parent.

    When the parent's role is unknown (``None``) the check is skipped: the
    wizard may not have reached that channel yet, and blocking a *forward*
    reference would make the step order matter in a way the user cannot see.
    """
    if role is None:
        return True
    return role in CONTAINER_ROLES


def resolve_confirmation(
    validation_errors: Sequence[str],
    uncertain: Sequence[str],
    confirm_uncertain: bool,
) -> tuple[bool | None, str | None]:
    """Decide the outcome of the confirm step: ``(confirmed, error_key)``.

    ``confirmed is None`` means the step must be re-shown with ``error_key``.

    Submitting the form *is* an explicit user action, so an unticked box does
    not block the wizard: it stores the assignments and leaves the topology
    ``candidate``, which is what the documentation promises.  Refusing the
    submission instead would leave no way out whenever any channel is an
    assumption (an unknown phase, say) — and the only exit would be a blanket
    confirmation of every uncertain channel, which is precisely the false
    confirmation this project treats as worse than none.

    The box therefore only ever *adds* confirmation; it is never required in
    order to finish.
    """
    if validation_errors:
        return None, "invalid_mapping"
    return (not uncertain) or bool(confirm_uncertain), None


def is_uncertain(assignment: Mapping[str, Any]) -> bool:
    """Whether an assignment needs explicit user confirmation."""
    normalised = normalise_assignment(assignment)
    return normalised["role"] == CT_ROLE_UNKNOWN or normalised["phase"] == PHASE_UNKNOWN


def uncertainty_summary(assignments: Mapping[str, Mapping[str, Any]]) -> list[str]:
    """Human-readable list of assignments that are still assumptions."""
    uncertain: list[str] = []
    for ct_id, raw in sorted(assignments.items()):
        if is_uncertain(raw):
            normalised = normalise_assignment(raw)
            reasons = []
            if normalised["role"] == CT_ROLE_UNKNOWN:
                reasons.append("role unknown")
            if normalised["phase"] == PHASE_UNKNOWN:
                reasons.append("phase unknown")
            uncertain.append(f"{ct_id}: " + ", ".join(reasons))
    return uncertain


def mapping_summary(
    channels: Sequence[Mapping[str, Any]],
    assignments: Mapping[str, Mapping[str, Any]],
    *,
    limit: int = 50,
) -> list[str]:
    """Compact human-readable summary used on the confirmation screen."""
    lines: list[str] = []
    for channel in channels[:limit]:
        ct_id = str(channel.get("ct_id") or "")
        raw = assignments.get(ct_id) or assignment_defaults(channel)
        normalised = normalise_assignment(raw, channel)
        pair = f" pair={normalised['paired_ct_id']}" if normalised["paired_ct_id"] else ""
        parent = f" parent={normalised['parent_ct_id']}" if normalised["parent_ct_id"] else ""
        alias = f" alias_of={normalised['alias_of_ct_id']}" if normalised["alias_of_ct_id"] else ""
        if normalised["measurement_multiplier"] != DEFAULT_MULTIPLIER:
            pair += f" x{normalised['measurement_multiplier']:g}"
        device = f" device={normalised['device_id']}" if normalised["device_id"] else ""
        flag = " (uncertain)" if is_uncertain(normalised) else ""
        lines.append(
            f"{ct_id} [{channel.get('name')}]: role={normalised['role']} "
            f"phase={normalised['phase']} polarity={normalised['polarity']}"
            f"{pair}{parent}{alias}{device}{flag}"
        )
    if len(channels) > limit:
        lines.append(f"... and {len(channels) - limit} more channels")
    return lines


# --------------------------------------------------------------------------- #
# Device candidates
# --------------------------------------------------------------------------- #

#: Tokens that carry no device-identifying information in a CT channel name.
#: These are structural words from the wiring vocabulary, never brand names: a
#: monitor's own name is filtered by ``panel_shared_tokens`` instead, which works for
#: any hardware.
_STOPWORDS = frozenset(
    {
        "power",
        "sensor",
        "energy",
        "the",
        "and",
        "ct",
        "ct1",
        "ct2",
        "ct3",
        "channel",
        "panel",
        "main",
        "sub",
    }
)


def _tokens(text: Any, extra: frozenset[str] = frozenset()) -> set[str]:
    words = re.split(r"[^a-z0-9]+", str(text or "").lower())
    return {
        word
        for word in words
        if len(word) > 1 and word not in _STOPWORDS and word not in extra
    }


def panel_shared_tokens(channels: Sequence[Mapping[str, Any]]) -> frozenset[str]:
    """Tokens that appear in *every* channel name or ct id.

    This is the panel/monitor prefix, whatever the hardware is called.  Without
    it a channel called ``acme_panel_ct3`` would be offered the monitor device
    named ``Acme`` as a candidate: the shared token says nothing about which
    load the circuit serves.  Deriving it from the channels keeps the rule
    brand-agnostic, and it degrades to an empty set for a single channel.
    """
    shared: set[str] | None = None
    for channel in channels:
        tokens = _tokens(channel.get("ct_id")) | _tokens(channel.get("name"))
        shared = tokens if shared is None else (shared & tokens)
    # A single channel shares every token with itself, which says nothing about
    # a panel prefix; subtracting them would leave no candidates at all.
    if shared is None or len(channels) < 2:
        return frozenset()
    return frozenset(shared)


_V3_SUBJECT_KINDS = frozenset({"physical_device", "device", "component"})


def readable_device_name(device_id: str) -> str:
    """A short human label for an engine id that has no display name.

    Never returns the full raw id: a hash-like id becomes ``Plug 2b1a`` /
    ``Load 2b1a`` (the first four alphanumerics after the known prefix), and
    plain snake_case ids become title-cased words.  Used both when normalising
    a v3 ``DeviceEstimate`` without a label and as the HA device-name fallback.
    """
    raw = str(device_id or "").strip()
    if not raw:
        return "Load"
    lower = raw.lower()

    def _short(text: str) -> str:
        return "".join(ch for ch in text.lower() if ch.isalnum())[:4]

    for prefix, label in (
        ("plug_", "Plug"),
        ("pd_from_ha_", "Load"),
        ("pd_", "Load"),
        ("dev_auto_", "Load"),
    ):
        if lower.startswith(prefix):
            short = _short(raw[len(prefix):])
            return f"{label} {short}" if short else label
    if "_" in raw:
        words = [word for word in re.split(r"[_\-\s]+", raw) if word]
        long_hashes = [
            word for word in words
            if len(word) >= 12 and re.fullmatch(r"[0-9a-fA-F]+", word)
        ]
        if long_hashes:
            short = _short(long_hashes[-1])
            return f"Load {short}" if short else "Load"
        if words and all(len(word) <= 16 for word in words):
            return " ".join(word[:1].upper() + word[1:] for word in words)
    short = _short(raw)
    return f"Load {short}" if short else "Load"


def matrix_device_labels(payload: Any) -> dict[str, str]:
    """Human device labels from a ``GET /matrix`` payload, keyed by row id.

    ``GET /matrix`` carries a row per engine device (``kind == "device"``) with
    the label the engine shows in its own matrix.  That label is a better
    fallback than a raw uuid-shaped id (the plural ``/devices`` payload does not
    always include a ``display_name``), and it lets a snapshot device that is
    absent from ``/devices`` still get a human name.

    Only non-empty string labels for device rows are returned; malformed rows,
    other kinds (readers, residuals, summary), and non-mapping payloads are
    ignored rather than raising.  A duplicated row id keeps the first label.
    """
    if not isinstance(payload, Mapping):
        return {}
    rows = payload.get("rows")
    if not isinstance(rows, list):
        return {}
    labels: dict[str, str] = {}
    for row in rows:
        if not isinstance(row, Mapping):
            continue
        if str(row.get("kind") or "").strip().lower() != "device":
            continue
        row_id = row.get("row_id") or row.get("node_id")
        if not isinstance(row_id, str) or not row_id.strip():
            continue
        label = row.get("label")
        if not isinstance(label, str) or not label.strip():
            continue
        key = row_id.strip()
        if key not in labels:
            labels[key] = label.strip()
    return labels


def merge_device_metadata(
    devices: Mapping[str, Mapping[str, Any]],
    matrix_labels: Mapping[str, str],
) -> dict[str, dict[str, Any]]:
    """Combine ``/devices`` metadata with fallback labels from ``/matrix``.

    The engine's ``/devices`` payload is authoritative for a device it names;
    the matrix label fills in a device that has no explicit name (the
    normaliser falls back to the readable id when no label is present) and adds
    a metadata row for a device the matrix knows but ``/devices`` omitted.
    Inputs are not mutated.  Never invents a name: an absent or non-string
    label leaves the existing metadata untouched.
    """
    merged: dict[str, dict[str, Any]] = {
        str(device_id): dict(meta)
        for device_id, meta in devices.items()
        if isinstance(meta, Mapping)
    }
    for device_id, label in matrix_labels.items():
        if not isinstance(device_id, str) or not device_id:
            continue
        if not isinstance(label, str) or not label.strip():
            continue
        meta = merged.get(device_id)
        if meta is None:
            merged[device_id] = {
                "device_id": device_id,
                "name": label.strip(),
                "has_power": False,
            }
            continue
        name = meta.get("name")
        if (
            not isinstance(name, str)
            or not name.strip()
            or name == device_id
            or name == readable_device_name(device_id)
        ):
            meta["name"] = label.strip()
    return merged


def planned_device_name_update(
    current: Any,
    desired: Any,
    *,
    device_id: str | None = None,
    name_by_user: Any = None,
    replaceable: Iterable[str] = (),
) -> str | None:
    """Return the new HA device name when a registry rename is safe, else None.

    A device's registry ``name`` is generated by the integration on first
    registration (the engine label, or a readable fallback such as
    ``Load 9c1f``).  Re-running lookup for the *readable* fallback when the
    engine has no label yet keeps the name human, and a device that WAS
    registered under its raw engine id should stop showing that raw id.

    Human labels -- whether set by the user (``name_by_user``) or supplied by
    the engine -- are never overwritten, because Home Assistant derives a new
    entity id from a device name for newly created entities and an owner may
    have deliberately chosen it.  ``replaceable`` names are the integration's
    own old shipped defaults (e.g. the hub's ``WattMosaic Engine``) which are
    safe to replace on an explicit identifier match.
    """
    if not isinstance(desired, str) or not desired.strip():
        return None
    if not isinstance(current, str) or not current.strip():
        return None
    desired = desired.strip()
    current = current.strip()
    if current == desired:
        return None
    if name_by_user:
        return None
    if current in set(replaceable):
        return desired
    if device_id is not None and (
        current == device_id or current == readable_device_name(device_id)
    ):
        return desired
    return None


def normalise_device_list(payload: Any) -> list[dict[str, Any]]:
    """Normalise ``GET /devices`` into ``[{device_id, name, has_power}]``.

    Accepts both shapes the engine has served:

    * legacy device rows (``device_id`` / ``id``, ``name`` / ``friendly_name``,
      ``has_power`` / ``power_w``);
    * contract-3+ ``DeviceEstimate`` rows (``subject_kind`` / ``subject_id``,
      optional ``display_name`` / ``label``, ``point_w``), where a point value
      present means the device has a power estimate (``0.0`` included).

    When the engine includes a per-device ``configuration`` object it is kept
    verbatim under the same key, because the integration needs it to decide
    whether a device gets an energy entity and which real HA entity may host
    it.  A device without configuration simply has no such key.
    """
    raw: Any = payload
    if isinstance(payload, Mapping):
        raw = payload.get("devices") or payload.get("items") or []
    if not isinstance(raw, list):
        return []

    devices: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in raw:
        if isinstance(item, str):
            device_id, name, has_power = item, item, False
            configuration = None
        elif isinstance(item, Mapping):
            subject_kind = item.get("subject_kind")
            is_v3 = "subject_kind" in item or (
                "subject_id" in item and not (item.get("device_id") or item.get("id"))
            )
            if is_v3:
                if subject_kind is not None and subject_kind not in _V3_SUBJECT_KINDS:
                    continue
                device_id = item.get("subject_id") or item.get("device_id") or item.get("id")
                if not isinstance(device_id, str) or not device_id.strip():
                    continue
                label = next(
                    (
                        value
                        for value in (
                            item.get("display_name"),
                            item.get("label"),
                            item.get("name"),
                            item.get("friendly_name"),
                        )
                        if isinstance(value, str) and value.strip()
                    ),
                    None,
                )
                name = label.strip() if label else readable_device_name(device_id)
                has_power = bool(
                    item.get("has_power") or item.get("point_w") is not None
                )
                configuration = item.get("configuration")
            else:
                device_id = item.get("device_id") or item.get("id")
                if not isinstance(device_id, str) or not device_id.strip():
                    continue
                label = next(
                    (
                        value
                        for value in (item.get("name"), item.get("friendly_name"))
                        if isinstance(value, str) and value.strip()
                    ),
                    None,
                )
                name = label.strip() if label else readable_device_name(device_id)
                has_power = bool(
                    item.get("has_power") or item.get("power_w") is not None
                )
                configuration = item.get("configuration")
        else:
            continue
        if device_id in seen:
            continue
        seen.add(device_id)
        entry: dict[str, Any] = {
            "device_id": device_id,
            "name": str(name),
            "has_power": has_power,
        }
        if isinstance(configuration, Mapping):
            entry["configuration"] = dict(configuration)
        devices.append(entry)
    return devices


def device_candidates(
    devices: Sequence[Mapping[str, Any]],
    channel: Mapping[str, Any],
    *,
    limit: int = 5,
    shared_tokens: frozenset[str] = frozenset(),
) -> list[dict[str, Any]]:
    """Rank devices by token overlap with a channel name.

    Candidates are *suggestions only* and are never written to the topology
    without an explicit user selection (master spec §15.2).  ``shared_tokens``
    is the panel/monitor prefix that every channel carries (``panel_shared_tokens``);
    matching on it would only ever suggest the monitor itself.
    """
    channel_tokens = _tokens(channel.get("name"), shared_tokens) | _tokens(
        channel.get("ct_id"), shared_tokens
    )
    if not channel_tokens:
        return []
    scored: list[tuple[int, bool, str, dict[str, Any]]] = []
    for device in devices:
        device_tokens = _tokens(device.get("name")) | _tokens(device.get("device_id"))
        overlap = channel_tokens & device_tokens
        if not overlap:
            continue
        score = len(overlap)
        scored.append(
            (
                score,
                bool(device.get("has_power")),
                str(device.get("name") or device.get("device_id")),
                {
                    **dict(device),
                    "overlap": sorted(overlap),
                    "confidence": "low" if score < 2 else "medium",
                },
            )
        )
    scored.sort(key=lambda item: (-item[0], not item[1], item[2]))
    return [item[3] for item in scored[:limit]]


def candidate_labels(candidates: Sequence[Mapping[str, Any]]) -> list[tuple[str, str]]:
    """``(device_id, label)`` pairs for a select field; never auto-selected."""
    labels: list[tuple[str, str]] = []
    for candidate in candidates:
        device_id = str(candidate.get("device_id") or "")
        if not device_id:
            continue
        overlap = ",".join(candidate.get("overlap") or [])
        label = f"{candidate.get('name') or device_id} ({device_id})"
        if overlap:
            label += f" — match: {overlap}"
        labels.append((device_id, label))
    return labels


def coercion_error_keys(errors: Sequence[str]) -> dict[str, str]:
    """Map validation keys to flow error keys for display."""
    mapped: dict[str, str] = {}
    for error in errors:
        key = error.split(":", 1)[0]
        mapped[key] = "invalid_mapping"
    return mapped


def assignment_store(
    assignments: Mapping[str, Mapping[str, Any]],
) -> dict[str, dict[str, Any]]:
    """Serialise assignments into a JSON-friendly dict for the config entry."""
    return {str(ct_id): normalise_assignment(raw) for ct_id, raw in assignments.items()}


def count_confirmed(
    assignments: Mapping[str, Mapping[str, Any]],
) -> tuple[int, int]:
    """``(total, uncertain)`` counts for the flow summary."""
    total = len(assignments)
    uncertain = sum(1 for raw in assignments.values() if is_uncertain(raw))
    return total, uncertain


def format_voltage_hint(channel: Mapping[str, Any]) -> str:
    """Small helper used in flow descriptions."""
    voltage = as_float(channel.get("nominal_voltage"))
    if voltage is None:
        return "voltage unknown"
    return f"{voltage:g} V"


# --------------------------------------------------------------------------- #
# Per-device configuration (options flow)
# --------------------------------------------------------------------------- #
#
# ``DeviceConfiguration`` is nested (``expected`` / ``light`` / ``controller``)
# and validates cross-field rules.  The flow therefore keeps the *editing* shape
# flat — one form, one field per input — and converts it here, where the rules
# are testable without Home Assistant.


def parse_entity_list(value: Any) -> list[str]:
    """Parse a comma-separated entity list into a deduplicated list of ids.

    Accepts a string (the form field), an iterable of strings, or ``None``.
    Whitespace around each entry is trimmed, empty entries are dropped, and the
    first occurrence wins so a user can paste a list twice without duplicates.
    """
    if value is None:
        return []
    if isinstance(value, str):
        raw: list[Any] = value.split(",")
    elif isinstance(value, Iterable) and not isinstance(value, (bytes, Mapping)):
        raw = list(value)
    else:
        return []

    entities: list[str] = []
    seen: set[str] = set()
    for item in raw:
        text = str(item).strip()
        if not text or text in seen:
            continue
        seen.add(text)
        entities.append(text)
    return entities


def _clean_choice(value: Any, allowed: Sequence[str]) -> str | None:
    """Coerce one select value; ``None`` when empty, ``unknown`` when invalid."""
    if value is None:
        return None
    text = str(value).strip().lower()
    if not text:
        return None
    return text if text in allowed else "unknown"


def normalise_device_configuration(
    user_input: Mapping[str, Any] | None, *, stored_cts: Sequence[str] | None = None
) -> dict[str, Any]:
    """Convert one flat form submission into ``DeviceConfiguration`` fields.

    Only stated values are emitted: an absent field means "not stated", never a
    zero.  ``0.0`` *is* kept for ``expected_on_w`` because a user may legitimately
    assert that a device draws nothing while running (a standby-only device).
    ``device_id`` is never included — it travels on the command itself.
    """
    data = user_input or {}
    params: dict[str, Any] = {}

    for field, allowed in (
        ("device_type", DEVICE_TYPES),
        ("connectivity", CONNECTIVITY_LEVELS),
        ("monitoring", MONITORING_LEVELS),
        ("behavior", POWER_BEHAVIORS),
    ):
        choice = _clean_choice(data.get(field), allowed)
        # ``unknown`` is the contract default: sending it would not change the
        # engine's behaviour, so it is omitted like an empty field.
        if choice is not None and choice != "unknown":
            params[field] = choice

    state_entities = parse_entity_list(data.get("state_entity_ids"))
    if state_entities:
        params["state_entity_ids"] = state_entities

    mode_entities = parse_entity_list(data.get("mode_entity_ids"))
    if mode_entities:
        params["mode_entity_ids"] = mode_entities

    #: CTs the user asserts observe this device.  Without this the engine can
    #: only attribute a device from a CT the *channel wizard* assigned to it, and
    #: a channel has exactly one ``device_id`` -- so "these several lamps share
    #: this one circuit" could not be expressed at all.  The engine already reads
    #: it (``DeviceConfiguration.monitored_by_ct_ids``); nothing in the product
    #: sent it, which made the shared-circuit case unreachable through the UI.
    #:
    #: The widget is pre-filled with what is stored, so "submitted value equals
    #: the stored value" means the user expressed no opinion and nothing must be
    #: sent -- otherwise merely editing an unrelated field would create a
    #: configuration row for every device someone opened.  A *different* value is
    #: an instruction, and that includes the empty selection: leaving it empty
    #: must clear a wrong declaration.  Swallowing empty would make a mis-declared
    #: circuit impossible to undo, the same dead end the device link had.
    if "monitored_by_ct_ids" in data:
        submitted_cts = parse_entity_list(data.get("monitored_by_ct_ids"))
        if submitted_cts != list(stored_cts or ()):
            params["monitored_by_ct_ids"] = submitted_cts

    expected: dict[str, float] = {}
    for field, key in (("expected_on_w", "on_w"), ("expected_standby_w", "standby_w")):
        watts = as_float(data.get(field))
        if watts is not None and watts >= 0.0:
            expected[key] = watts
    if expected:
        params["expected"] = expected

    light = _normalise_light(data, params.get("device_type", "unknown"))
    if light:
        params["light"] = light

    controller = _normalise_controller(data)
    if controller:
        params["controller"] = controller

    # Integration-side only: the engine has no concept of a Home Assistant
    # energy entity, so this never travels in the command parameters.  It is
    # returned separately by ``energy_entity_choice``.
    return params


def energy_entity_choice(user_input: Mapping[str, Any] | None) -> bool | None:
    """Per-device decision to create the energy entity.

    ``None`` means the form did not express an opinion, which must be treated
    as "leave the stored value alone" rather than "enable" or "disable".
    """
    data = user_input or {}
    if ENERGY_ENTITY_FIELD not in data:
        return None
    return as_bool(data.get(ENERGY_ENTITY_FIELD), default=True)


def stored_energy_choice(
    stored: Any, device_id: str, *, default: bool = True
) -> bool:
    """The form default for the energy opt-in.

    The wizard form always submits its checkbox, so the *default* is what
    decides the outcome when a user edits any other field on the same device.
    Showing an unconditional ``True`` would silently re-enable an entity the
    user deliberately turned off.  The stored choice therefore wins, and
    ``default`` applies only to a device that has never been configured.
    """
    if not isinstance(stored, Mapping):
        return default
    return as_bool(stored.get(device_id), default=default)


# --------------------------------------------------------------------------- #
# Device attachment (link an engine device to an existing HA device)
# --------------------------------------------------------------------------- #


def device_link_choice(user_input: Mapping[str, Any] | None) -> str | None:
    """The HA device the form links, or ``None`` when it stated nothing.

    An empty string is a real instruction: it *unlinks*.  Distinguishing it from
    "field absent" matters because the form always submits the selector, and
    collapsing both to ``None`` would make a device impossible to unlink.
    """
    data = user_input or {}
    if DEVICE_LINK_FIELD not in data:
        return None
    value = data.get(DEVICE_LINK_FIELD)
    if value is None:
        return ""
    return str(value).strip()


def apply_device_link(
    stored_links: Any,
    device_id: str,
    choice: str | None,
) -> dict[str, str]:
    """The full link map with one device's link set, changed or removed.

    Home Assistant replaces an entry's ``options`` wholesale, so every
    completion path must rebuild the *whole* map.  A partial map would silently
    detach every other device the user had linked.

    ``choice is None`` means "no opinion" and leaves the map untouched; ``""``
    removes the link; anything else sets it.
    """
    links: dict[str, str] = {}
    if isinstance(stored_links, Mapping):
        for key, value in stored_links.items():
            text_id = str(key).strip()
            text_device = str(value or "").strip()
            if text_id and text_device:
                links[text_id] = text_device
    if choice is None:
        return links
    if not choice:
        links.pop(str(device_id), None)
    else:
        links[str(device_id)] = choice
    return links


def linked_device_id(stored_links: Any, device_id: str) -> str:
    """The already-stored link for one device, or ``""`` when unlinked."""
    if not isinstance(stored_links, Mapping):
        return ""
    value = stored_links.get(device_id)
    return value.strip() if isinstance(value, str) else ""


def device_link_established(
    engine_device_id: str,
    ha_device_id: str,
) -> bool:
    """Whether a link names a usable Home Assistant device.

    A blank device id is not a link, and an engine device cannot host its own
    measurement: that would make the inferred load the parent of the entity that
    describes it.
    """
    return bool(engine_device_id.strip()) and bool(ha_device_id.strip())


def _normalise_light(data: Mapping[str, Any], device_type: str) -> dict[str, Any]:
    """Light sub-fields, only for the device types the contract allows."""
    if device_type not in ("light", "light_group", "unknown"):
        return {}

    light_type = _clean_choice(data.get("light_type"), LIGHT_TYPES)
    bulb_count = as_int(data.get("bulb_count"))
    watts = as_float(data.get("watts_per_bulb_on"))

    light: dict[str, Any] = {}
    if light_type is not None and light_type != "unknown":
        light["light_type"] = light_type
    if bulb_count is not None:
        light["bulb_count"] = max(1, min(200, int(bulb_count)))
    if watts is not None and watts >= 0.0:
        light["watts_per_bulb_on"] = watts

    # A default fixture (one unknown bulb, no stated watts) is not worth sending.
    meaningful = (
        light.get("light_type") not in (None, "unknown")
        or "watts_per_bulb_on" in light
        or light.get("bulb_count", 1) != 1
    )
    return light if meaningful else {}


def _normalise_controller(data: Mapping[str, Any]) -> dict[str, Any]:
    controller: dict[str, Any] = {}
    mode_entity = data.get("controller_mode_entity_id")
    if isinstance(mode_entity, str) and mode_entity.strip():
        controller["mode_entity_id"] = mode_entity.strip()
    load_entities = parse_entity_list(data.get("controller_load_entity_ids"))
    if load_entities:
        controller["load_entity_ids"] = load_entities
    return controller


def validate_device_configuration(
    user_input: Mapping[str, Any] | None, *, stored_cts: Sequence[str] | None = None
) -> dict[str, str]:
    """Validate one flat form submission.  Returns ``{field: error_key}``.

    Mirrors the cross-field rules in ``DeviceConfiguration`` so the user sees a
    field error instead of an engine rejection.
    """
    data = user_input or {}
    errors: dict[str, str] = {}

    device_type = _clean_choice(data.get("device_type"), DEVICE_TYPES)
    connectivity = _clean_choice(data.get("connectivity"), CONNECTIVITY_LEVELS)
    behavior = _clean_choice(data.get("behavior"), POWER_BEHAVIORS)

    if device_type is None:
        errors["device_type"] = "invalid_choice"
    if connectivity is None:
        errors["connectivity"] = "invalid_choice"
    if behavior is None:
        errors["behavior"] = "invalid_choice"

    state_entities = parse_entity_list(data.get("state_entity_ids"))
    if connectivity == "not_connected" and state_entities:
        errors["state_entity_ids"] = "not_connected_with_state_entities"

    if state_entities and any(not _looks_like_entity_id(e) for e in state_entities):
        errors["state_entity_ids"] = "invalid_entity_id"

    mode_entities = parse_entity_list(data.get("mode_entity_ids"))
    if mode_entities and any(not _looks_like_entity_id(e) for e in mode_entities):
        errors["mode_entity_ids"] = "invalid_entity_id"

    load_entities = parse_entity_list(data.get("controller_load_entity_ids"))
    if load_entities and any(not _looks_like_entity_id(e) for e in load_entities):
        errors["controller_load_entity_ids"] = "invalid_entity_id"

    mode_entity = data.get("controller_mode_entity_id")
    if (
        isinstance(mode_entity, str)
        and mode_entity.strip()
        and not _looks_like_entity_id(mode_entity.strip())
    ):
        errors["controller_mode_entity_id"] = "invalid_entity_id"

    if behavior == "complex" and not (
        (isinstance(mode_entity, str) and mode_entity.strip()) or load_entities
    ):
        errors["behavior"] = "complex_requires_controller"

    for field in ("expected_on_w", "expected_standby_w", "watts_per_bulb_on"):
        raw = data.get(field)
        if raw in (None, ""):
            continue
        number = as_float(raw)
        if number is None or number < 0.0:
            errors[field] = "invalid_number"

    for ct_id in parse_entity_list(data.get("monitored_by_ct_ids")):
        if not _looks_like_ct_id(ct_id):
            errors["monitored_by_ct_ids"] = "invalid_ct_id"
            break

    raw_bulbs = data.get("bulb_count")
    if raw_bulbs not in (None, ""):
        bulbs = as_int(raw_bulbs)
        if bulbs is None or bulbs < 1:
            errors["bulb_count"] = "invalid_number"

    # An all-default form states nothing.  The engine reads an empty parameter
    # mapping as "remove this device's configuration", so a blank submission must
    # be refused rather than silently deleting what the user has not replaced.
    # The energy opt-in is integration-side, so it alone *is* something to save
    # and must not be rejected as empty.  A *changed* CT selection is also
    # something to save, including clearing it: that is how a wrong declaration
    # is undone.
    if (
        not errors
        and not normalise_device_configuration(data, stored_cts=stored_cts)
        and energy_entity_choice(data) is None
    ):
        errors["base"] = "nothing_to_save"

    return errors


def _looks_like_entity_id(value: str) -> bool:
    """``domain.object_id`` — deliberately permissive about the characters."""
    text = str(value).strip()
    if text.count(".") != 1:
        return False
    domain, object_id = text.split(".", 1)
    return bool(domain) and bool(object_id) and " " not in text


def _looks_like_ct_id(value: str) -> bool:
    """A CT id is an engine identifier: one token, no spaces, no domain dot.

    It is *not* an entity id.  Accepting ``sensor.foo`` here would silently
    declare a channel that does not exist, and the engine drops unknown ids --
    the user would see a saved configuration and no change in behaviour.
    """
    text = str(value).strip()
    return bool(text) and " " not in text and "." not in text


# --------------------------------------------------------------------------- #
# HA setup flow v3 — endpoints, user edges, plug scope (H2)
# --------------------------------------------------------------------------- #
#
# Everything in this section is pure: it never imports ``homeassistant``, never
# touches a database and never reads a wall clock.  The only side effects are the
# HTTP calls in :func:`async_commit_endpoint_setup`, which are made through an
# injected client and recorded so tests can assert on the exact request log.
#
# Invariants (DEC-13, H2):
#   * HA writes only what the user picked.  A parent is posted as a
#     ``declared_by=user`` CONTAINS edge only when its ``user_accepted`` flag is
#     true.  Inferred (PROVISIONAL) edges are suggestions: they are never posted
#     unless the user leaves them checked.
#   * There is no blanket topology confirmation.  A user declaration is
#     authoritative (DEC-10), so the engine promotes it when it records the edge.
#   * A plug scope is confirmed only when the user selected a device.
#   * Absent values are ``None``, never 0.0.

#: The two v3 HTTP paths the setup flow writes to.  Mirrored from
#: ``interfaces.md`` §9; deliberately strings so this module stays pure.
TOPOLOGY_EDGES_PATH = "/topology/edges"
ENDPOINT_PATH = "/endpoints/{endpoint_id}"
ENDPOINT_SCOPE_PATH = "/endpoints/{endpoint_id}/scope"
ENTITY_LINKS_PATH = "/entity-links"


def _text(value: Any) -> str:
    """Trim a form value to a non-empty string, or return ``""``."""
    return str(value).strip() if value is not None else ""


def _optional_text(value: Any) -> str | None:
    """Trim a form value to a non-empty string, or return ``None``."""
    text = _text(value)
    return text or None


#: Endpoint kinds the flow understands.  Mirrors ``contracts.entities.EndpointKind``.
_ENDPOINT_KINDS: frozenset[str] = frozenset(
    {"ct", "smart_plug", "appliance_monitor", "panel_main", "virtual"}
)

#: An endpoint that *physically* measures exactly one load.  Only these may be
#: offered the "measures one appliance" question (DEC-05).  A circuit CT is
#: never in this set: a circuit CT can never get SINGLE_SUBJECT automatically.
_SINGLE_SUBJECT_KINDS: frozenset[str] = frozenset({"smart_plug", "appliance_monitor"})


def endpoint_id(endpoint: Mapping[str, Any]) -> str | None:
    """The endpoint's id, or ``None`` when the payload is unusable."""
    if not isinstance(endpoint, Mapping):
        return None
    return _optional_text(endpoint.get("endpoint_id") or endpoint.get("id"))


def endpoint_kind(endpoint: Mapping[str, Any]) -> str:
    """Lower-cased endpoint ``kind``; ``"unknown"`` when absent or unexpected."""
    if not isinstance(endpoint, Mapping):
        return "unknown"
    kind = _text(endpoint.get("kind")).lower()
    return kind if kind in _ENDPOINT_KINDS else "unknown"


def is_single_subject_candidate(endpoint: Mapping[str, Any]) -> bool:
    """Whether a plug endpoint may be offered the single-subject scope question.

    A candidate plug with ``scope == "single_subject"`` and a candidate or
    missing ``scope_status`` is offered.  A circuit CT is never offered, even if
    a discovery payload happens to carry a stray proposal for one (DEC-05/06).
    """
    if endpoint_kind(endpoint) not in _SINGLE_SUBJECT_KINDS:
        return False
    scope = _text(endpoint.get("scope")).lower()
    if scope != "single_subject":
        return False
    status = _text(endpoint.get("scope_status")).lower()
    return status in ("", "candidate")


def single_subject_proposal(endpoint: Mapping[str, Any]) -> str | None:
    """The subject id a discovery candidate proposes for a single-subject plug.

    This is a *proposal*, not a confirmation: it is used only to pre-select the
    device picker.  Nothing is written unless the user selects a device in the
    submitted choices.
    """
    if not is_single_subject_candidate(endpoint):
        return None
    return _optional_text(endpoint.get("scope_subject_id"))


def normalise_endpoints(payload: Any) -> list[dict[str, Any]]:
    """Normalise ``GET /endpoints`` into the shape the wizard renders.

    Accepts a bare list or ``{"endpoints": [...]}``.  Only the fields the flow
    needs are kept, with absent values represented as ``None``/empty rather than
    invented.  Order is preserved; duplicate ids are dropped (first wins).
    """
    raw: Any = payload
    if isinstance(payload, Mapping):
        raw = payload.get("endpoints") or payload.get("items") or []
    if not isinstance(raw, list):
        return []
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in raw:
        eid = endpoint_id(item)
        if eid is None or eid in seen:
            continue
        seen.add(eid)
        out.append(
            {
                "endpoint_id": eid,
                "kind": endpoint_kind(item),
                "scope": _text(item.get("scope")).lower() if isinstance(item, Mapping) else "",
                "scope_status": (
                    _text(item.get("scope_status")).lower() if isinstance(item, Mapping) else ""
                ),
                "scope_subject_id": (
                    single_subject_proposal(item) if isinstance(item, Mapping) else None
                ),
                "display_name": (
                    _optional_text(item.get("display_name") or item.get("name"))
                    if isinstance(item, Mapping)
                    else None
                ),
                "entity_id": (
                    _optional_text(item.get("entity_id")) if isinstance(item, Mapping) else None
                ),
                "enabled": (
                    bool(item.get("enabled", True)) if isinstance(item, Mapping) else True
                ),
            }
        )
    return out


def suggested_parents(endpoints: Sequence[Mapping[str, Any]]) -> dict[str, list[str]]:
    """Engine PROVISIONAL CONTAINS parents, grouped by child endpoint id.

    ``GET /topology`` exposes inferred edges as suggestions (T4).  Only
    PROVISIONAL/CANDIDATE ``CONTAINS`` edges are proposals; confirmed edges are
    already hard structure and are not re-written by the wizard.  The result is
    keyed by the *child* (target) endpoint id, and each parent is an engine
    endpoint id.  No edge is written by this function.
    """
    suggestions: dict[str, list[str]] = {}
    if not isinstance(endpoints, Sequence) or isinstance(endpoints, (str, bytes)):
        return suggestions
    for edge in endpoints:
        if not isinstance(edge, Mapping):
            continue
        relation = _text(edge.get("relation")).upper()
        lifecycle = _text(edge.get("lifecycle")).upper()
        if relation != "CONTAINS" or lifecycle not in ("PROVISIONAL", "CANDIDATE"):
            continue
        child = _optional_text(edge.get("target_endpoint_id") or edge.get("target"))
        parent = _optional_text(edge.get("source_endpoint_id") or edge.get("source"))
        if not child or not parent or child == parent:
            continue
        parents = suggestions.setdefault(child, [])
        if parent not in parents:
            parents.append(parent)
    return suggestions


def unambiguous_parent(endpoint_id_value: str, suggestions: Mapping[str, Sequence[str]]) -> str | None:
    """A single unambiguous engine suggestion, or ``None``.

    Two competing proposals are ambiguous: pre-selecting either would present a
    guess as a measurement, so the wizard leaves the field for the user.
    """
    candidates = suggestions.get(endpoint_id_value, ())
    if len(candidates) == 1:
        return str(candidates[0])
    return None


def endpoint_choice(
    submitted: Mapping[str, Any] | None,
    endpoint: Mapping[str, Any],
    *,
    suggestions: Mapping[str, Sequence[str]] | None = None,
) -> dict[str, Any]:
    """The wizard's decision for one endpoint, with no hidden writes.

    ``parent_chosen`` is the *submitted* parent (empty means none).  When the
    form did not carry a parent field, a single unambiguous engine suggestion is
    offered as ``suggested_parent`` and preselected in the UI — but the caller
    must still submit it explicitly (``parent_accepted``) before it is written.
    ``scope_subject_id`` is set only when the user selected a device.
    """
    data = submitted if isinstance(submitted, Mapping) else {}
    eid = str(endpoint.get("endpoint_id") or "")
    suggestion = (
        unambiguous_parent(eid, suggestions or {}) if is_container_endpoint(endpoint) else None
    )
    parent_submitted = _optional_text(data.get("parent_endpoint_id"))
    parent_accepted = bool(data.get("parent_accepted", False))
    scope_subject = _optional_text(data.get("scope_subject_id"))
    # A plug's subject is written only for a single-subject candidate.  The
    # discovery proposal is carried separately (display-only): it preselects the
    # picker, but a real user submission is still required before it is posted.
    scope_proposal = single_subject_proposal(endpoint)
    if not is_single_subject_candidate(endpoint):
        scope_subject = None
        scope_proposal = None
    return {
        "endpoint_id": eid,
        "kind": str(endpoint.get("kind") or "unknown"),
        # The parent actually recorded from the form, if any.
        "parent_endpoint_id": parent_submitted,
        # A suggested-but-not-accepted parent is NOT a parent to write; it is
        # carried separately so the UI can label it and the user can leave it
        # checked to accept it.
        "parent_accepted": parent_submitted is not None and parent_accepted,
        "suggested_parent": suggestion,
        "suggested_scope_subject": scope_proposal,
        "scope_subject_id": scope_subject,
        "enabled": bool(data.get("enabled", endpoint.get("enabled", True))),
    }


def is_container_endpoint(endpoint: Mapping[str, Any]) -> bool:
    """Whether an endpoint may be declared as a CONTAINS parent.

    Circuit CTs / panel mains may contain children; a single-subject plug may
    not.  A discovery payload may state this explicitly; otherwise it is
    inferred from the endpoint kind.
    """
    if not isinstance(endpoint, Mapping):
        return False
    explicit = endpoint.get("can_contain")
    if isinstance(explicit, bool):
        return explicit
    return endpoint_kind(endpoint) in ("ct", "panel_main")


def endpoint_choices(
    endpoints: Sequence[Mapping[str, Any]],
    submitted: Mapping[str, Any] | None,
    *,
    suggestions: Mapping[str, Sequence[str]] | None = None,
) -> dict[str, dict[str, Any]]:
    """Build the decision map for every endpoint in one form submission.

    ``submitted`` is keyed by endpoint id (``{endpoint_id: {...}}``).  An absent
    key means "no opinion" and keeps only the endpoint's own suggestion, never
    an accepted parent or scope.
    """
    data = submitted if isinstance(submitted, Mapping) else {}
    result: dict[str, dict[str, Any]] = {}
    for endpoint in endpoints:
        eid = str(endpoint.get("endpoint_id") or "")
        if not eid:
            continue
        raw = data.get(eid)
        result[eid] = endpoint_choice(
            raw if isinstance(raw, Mapping) else {}, endpoint, suggestions=suggestions
        )
    return result


def _quote_segment(value: str) -> str:
    """Percent-encode one path segment (endpoint ids may contain dots)."""
    return quote(str(value), safe="")


def build_user_edge_plan(choices: Mapping[str, Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Turn accepted endpoint choices into ``POST /topology/edges`` bodies.

    Only a choice with ``parent_accepted=True`` and a non-empty
    ``parent_endpoint_id`` produces an edge.  Every edge is
    ``relation=CONTAINS``, ``declared_by=user`` — a user declaration is a
    CONFIRMED, authoritative edge (DEC-10), and an inferred parent becomes a
    declaration only when the user accepted it (DEC-13).  No blanket topology
    confirmation is ever part of this plan.
    """
    plan: list[dict[str, Any]] = []
    for child, choice in sorted(choices.items()):
        if not isinstance(choice, Mapping):
            continue
        if not bool(choice.get("parent_accepted", False)):
            continue
        parent = _optional_text(choice.get("parent_endpoint_id"))
        if parent is None or parent == child:
            continue
        plan.append(
            {
                "path": TOPOLOGY_EDGES_PATH,
                "body": {
                    "relation": "CONTAINS",
                    "source": parent,
                    "target": child,
                    "declared_by": "user",
                },
            }
        )
    return plan


def build_scope_plan(choices: Mapping[str, Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Turn plug scope selections into ``POST /endpoints/{id}/scope`` bodies.

    A confirm call is made only when the user actually selected a device
    (``scope_subject_id``).  No selection means no call — never a silent
    auto-confirm of an inferred or discovered subject.
    """
    plan: list[dict[str, Any]] = []
    for endpoint_id_value, choice in sorted(choices.items()):
        if not isinstance(choice, Mapping):
            continue
        subject = _optional_text(choice.get("scope_subject_id"))
        if subject is None:
            continue
        plan.append(
            {
                "path": ENDPOINT_SCOPE_PATH.format(
                    endpoint_id=_quote_segment(endpoint_id_value)
                ),
                "body": {"action": "confirm", "subject_id": subject},
            }
        )
    return plan


def build_entity_link_plan(
    choices: Mapping[str, Mapping[str, Any]],
    *,
    entities_by_endpoint: Mapping[str, Sequence[str]] | None = None,
    role: str = DEFAULT_STATE_LINK_ROLE,
) -> list[dict[str, Any]]:
    """Build the ``ha_entity_links`` write bodies for confirmed device links.

    ``entities_by_endpoint`` maps a plug endpoint id to the HA entity ids its
    confirmed subject exposes as behavioural state evidence.  One entity may
    link to several subjects (DEC-08), so each body is a many-to-many link with
    ``target_kind="device"``.  Only endpoints whose scope was confirmed in this
    submission (a selected device) produce a link, and only for entity ids that
    were actually supplied.  The body shape follows the v3 entity-link contract
    (``entity_id``, ``target_kind``, ``target_id``, ``role``, ``declared_by``).

    ``role`` defaults to ``load_state``: a resolved state entity proves the
    appliance is running, which is behavioural evidence, never a watt reading.
    The engine validates the value against ``HaEntityRole`` and rejects the
    retired ``"state"`` spelling with a 400, so an invalid role is refused here
    before any request is made.  A malformed entity id is skipped rather than
    posted as a fabricated link.
    """
    if role not in HA_ENTITY_ROLES:
        raise ValueError(f"role must be one of {sorted(HA_ENTITY_ROLES)}")
    source = entities_by_endpoint or {}
    plan: list[dict[str, Any]] = []
    for endpoint_id_value, choice in sorted(choices.items()):
        if not isinstance(choice, Mapping):
            continue
        subject = _optional_text(choice.get("scope_subject_id"))
        if subject is None:
            continue
        for entity_id in parse_entity_list(source.get(endpoint_id_value)):
            if not _looks_like_entity_id(entity_id):
                continue
            plan.append(
                {
                    "path": ENTITY_LINKS_PATH,
                    "body": {
                        "entity_id": entity_id,
                        "target_kind": "device",
                        "target_id": subject,
                        "role": role,
                        "declared_by": "user",
                    },
                }
            )
    return plan


#: Form field prefixes that carry explicit per-endpoint state entity ids on
#: the endpoints step (a comma-separated entity list).  Either spelling is
#: accepted so a UI can label the field "state entity".
ENDPOINT_ENTITY_FIELD_PREFIXES: tuple[str, ...] = ("entities::", "state_entity::")


def parse_endpoint_entity_selections(
    user_input: Mapping[str, Any] | None,
) -> dict[str, list[str]]:
    """Explicit per-endpoint state entity selections from the flat form.

    ``entities::<endpoint_id>`` or ``state_entity::<endpoint_id>`` carries a
    comma-separated entity list.  An empty or malformed entry yields nothing:
    an absent selection is never an implicit link (HB §18).  Pure, so the
    parsing is testable without Home Assistant.
    """
    data = user_input if isinstance(user_input, Mapping) else {}
    out: dict[str, list[str]] = {}
    for key, value in data.items():
        text = str(key)
        for prefix in ENDPOINT_ENTITY_FIELD_PREFIXES:
            if text.startswith(prefix):
                eid = text[len(prefix) :]
                parsed = parse_entity_list(value)
                if eid and parsed:
                    out[eid] = parsed
                break
    return out


def resolve_entities_by_endpoint(
    choices: Mapping[str, Mapping[str, Any]],
    *,
    resolution: LinkResolution | None = None,
    supplied: Mapping[str, Sequence[str]] | None = None,
) -> dict[str, list[str]]:
    """Per-endpoint state entity ids for the setup plan's entity links.

    ``build_entity_link_plan`` keys its ``entities_by_endpoint`` lookup by
    *endpoint id*, while a stored ``device_links`` resolution is keyed by
    *engine device id*.  This bridges the two without inventing an id:

    * a confirmed plug endpoint's ``scope_subject_id`` is the engine device id;
      its resolved state entities (if any) are the links for that endpoint;
    * an explicit per-endpoint selection (``supplied``) wins over the stored
      resolution, because it is what the user just submitted;
    * an endpoint with no confirmed subject, no declaration, or a subject that
      resolved to no usable state entity produces **no** entry — never a
      guessed or fabricated link (HB §18).

    Both inputs are plain data, so this stays pure and testable without Home
    Assistant.
    """
    supplied_map = supplied if isinstance(supplied, Mapping) else {}
    out: dict[str, list[str]] = {}
    for endpoint_id_value, choice in sorted(choices.items()):
        if not isinstance(choice, Mapping):
            continue
        subject = _optional_text(choice.get("scope_subject_id"))
        if subject is None:
            continue
        # Submission keys may be strings even when choices came from elsewhere.
        explicit = parse_entity_list(supplied_map.get(str(endpoint_id_value)))
        if explicit:
            entities = [e for e in explicit if _looks_like_entity_id(e)]
        elif resolution is not None:
            entities = [
                e
                for e in resolution.state_entity_ids(subject)
                if _looks_like_entity_id(e)
            ]
        else:
            entities = []
        entities = list(dict.fromkeys(entities))
        if entities:
            out[str(endpoint_id_value)] = entities
    return out


def build_endpoint_setup_plan(
    choices: Mapping[str, Mapping[str, Any]],
    *,
    entities_by_endpoint: Mapping[str, Sequence[str]] | None = None,
    role: str = DEFAULT_STATE_LINK_ROLE,
) -> list[dict[str, Any]]:
    """The complete, ordered v3 write plan for a setup submission.

    Order matters for the request log: user edges first (T4), then scope
    confirmations (D2), then entity links (DEC-08).  No plan item is a blanket
    topology confirmation.
    """
    return [
        *build_user_edge_plan(choices),
        *build_scope_plan(choices),
        *build_entity_link_plan(
            choices, entities_by_endpoint=entities_by_endpoint, role=role
        ),
    ]


async def async_commit_endpoint_setup(
    client: Any,
    plan: Sequence[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    """Execute a write plan through an injected client and return its request log.

    ``client`` must expose ``post(path, body)`` (or ``async_post``).  The returned
    log records every request actually made, so tests can assert that no
    inferred parent or silent confirm was sent.  A failing request is recorded
    with ``ok=False`` and the scrubbed error text; the loop continues so one
    failed edge does not hide the rest of the declaration.
    """
    log: list[dict[str, Any]] = []
    post = getattr(client, "post", None) or getattr(client, "async_post", None)
    if not callable(post):
        raise TypeError("client must expose post(path, body) or async_post(path, body)")
    for item in plan:
        path = str(item.get("path") or "")
        body = item.get("body") if isinstance(item.get("body"), Mapping) else {}
        record: dict[str, Any] = {"path": path, "body": dict(body), "ok": False, "error": None}
        try:
            result = post(path, dict(body))
            if hasattr(result, "__await__"):
                result = await result
            record["result"] = result
            record["ok"] = True
        except Exception as err:  # noqa: BLE001 - report, never raise into the flow
            record["error"] = sanitize_text(err) or "request failed"
        log.append(record)
    return log


def migrate_ct_assignments_to_v3(
    assignments: Mapping[str, Mapping[str, Any]] | None,
) -> tuple[dict[str, dict[str, Any]], list[str]]:
    """Convert stored ``ct_assignments`` into the v3 endpoint-choice shape.

    Step 3 of H2: stored declarations become **user edges** on the next replay.
    The legacy ``parent_ct_id`` is turned into an accepted
    ``parent_endpoint_id`` (a user-declared CONTAINS edge), and a legacy
    ``device_id`` on a single-subject endpoint becomes a confirmed scope.  Any
    key that is not a known legacy declaration is dropped and named in the
    returned ``dropped`` list so the caller can log a notice.

    Legacy CT ids are preserved verbatim as endpoint ids (DEC-04).  This is a
    pure conversion: nothing is posted here.
    """
    known_keys = {
        "role",
        "phase",
        "polarity",
        "paired_ct_id",
        "parent_ct_id",
        "alias_of_ct_id",
        "measurement_multiplier",
        "device_id",
        "enabled",
    }
    choices: dict[str, dict[str, Any]] = {}
    dropped: list[str] = []
    for raw_id, raw in (assignments or {}).items():
        eid = _optional_text(raw_id)
        if eid is None or not isinstance(raw, Mapping):
            continue
        for key in raw:
            if key not in known_keys:
                dropped.append(f"{eid}.{key}")
        parent = _optional_text(raw.get("parent_ct_id"))
        subject = _optional_text(raw.get("device_id"))
        choices[eid] = {
            "endpoint_id": eid,
            "kind": "ct",
            "parent_endpoint_id": parent,
            "parent_accepted": parent is not None,
            "suggested_parent": None,
            "scope_subject_id": subject,
            "enabled": bool(raw.get("enabled", True)),
        }
    return choices, dropped

