"""Read-only Home Assistant WebSocket ingestion.

Design constraints (must remain true):

* **No service calls.**  The only commands issued are ``get_states``,
  ``config/*_registry/list`` and ``subscribe_events``.  There is deliberately no
  code path that can actuate a device.
* ``last_updated`` is a state-update timestamp, not proof of a physical
  measurement.  Every emitted canonical ``ReaderMeasurement`` carries a separate
  ``observed_at`` and ``received_at``, and its ``quality_flags`` preserve the
  provenance of a repeated or primed state instead of treating it as fresh data.
* A malformed payload is logged and skipped; it can never break the event loop.
* Reconnection uses jittered exponential backoff from 1 s to 60 s, forever.

Reference implementation for the HA 2026.11 protocol:
``tools/audit/ha_client.py`` / ``tools/audit/collect_samples.py``.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import inspect
import json
import logging
import math
import random
import ssl
import time
from collections.abc import Callable, Iterable, Mapping
from datetime import UTC, datetime, timedelta
from enum import Enum
from typing import Any, Protocol

try:  # websockets is a declared dependency, but ingestion must import safely.
    from websockets.exceptions import ConnectionClosed as _ConnectionClosed
except Exception:  # pragma: no cover - only if websockets is absent

    class _ConnectionClosed(Exception):  # type: ignore[no-redef]
        """Fallback so the module imports without websockets installed."""


from ..contracts import (
    HAEvent,
    QualityFlag,
    ReaderMeasurement,
    utcnow,
)
from .correlation import level_from_attributes
from .normalize import (
    canonical_unit,
    entity_allowed,
    is_own_entity,
    parse_float,
    parse_state_timestamp,
)

log = logging.getLogger("wattmosaic.ingestion.ha")

BACKOFF_BASE_S = 1.0
BACKOFF_MAX_S = 60.0
BACKOFF_JITTER = 0.20
DEFAULT_STALE_AFTER_S = 120.0
MAX_FRAME_BYTES = 64 * 1024 * 1024

#: Longest window asked of the recorder in one ``history_during_period`` call
#: when attributes are requested.
#:
#: The cap is *bytes per frame*, and the recorder answers one request with one
#: frame, so the only way to stay under :data:`MAX_FRAME_BYTES` is to bound the
#: bytes a single request can produce.  Measured on the reference install (485
#: candidate entities plus the CT rows, ``include_attributes=True``) the payload
#: of a whole-candidate-set query was:
#:
#: ===========  =================
#: window       response
#: ===========  =================
#: 24 h          39.7 MB
#: 36 h          59.8 MB
#: 48 h          79.6 MB  -> dropped
#: 72 h         119.2 MB  -> dropped
#: 168 h        282.5 MB  -> dropped
#: ===========  =================
#:
#: So size grows linearly with the window at roughly 1.7 MB/h, and 48 h alone was
#: 1.24x over the 64 MiB cap.  Entity count is *not* a usable knob: the same 485
#: entities split into batches of 64 still produced a 266.8 MB frame, because a
#: handful of dense power rows dominate, and batches of 128/256 silently returned
#: 0 entities.  12 h was therefore chosen as the slice: on the same data a
#: 12 h slice peaked at **20.1 MB**, i.e. 3.2x headroom under the 64 MiB cap,
#: against 1.5x for the 24 h slice that already reached 41.5 MB.  A 16 h slice
#: would leave only ~2.4x; 12 h keeps a busy week (fixtures cycling far more
#: than the day measured here) well inside the limit while still collapsing a
#: 24 h request into two calls.
#:
#: This must never be confused with a target *size*: it is a time bound whose
#: measured consequence happens to stay small.  Raising :data:`MAX_FRAME_BYTES`
#: instead was rejected -- the cap is a real protection against a recorder that
#: streams thousands of rows, and a bigger cap only moves the cliff.
HISTORY_SLICE_HOURS = 12.0

#: Windows up to this long stay a single request.
#:
#: A short window is already far from the cap (24 h measured 39.7 MB, still one
#: frame) and the unsliced route costs ~4 s; splitting it would double the round
#: trips for no safety gain.  24 h is the largest window measured to fit *and*
#: the default lookback, so it is the natural threshold: at 24 h a single
#: request is provably safe today, and anything longer is sliced.
#:
#: Consequence worth stating: the largest frame the engine can ever ask for is
#: then the 24 h single request at 39.7 MB (1.6x headroom), because every longer
#: window is cut into 12 h slices whose measured peak is 20.1 MB.  That 1.6x is
#: the *pre-existing* default route, measured working on production; the slicing
#: exists so that no window can grow past it.  Lowering the threshold would buy
#: more headroom on the common case at the cost of a second round trip, which is
#: not worth it while the 24 h answer demonstrably fits.
HISTORY_SLICE_THRESHOLD_HOURS = 24.0

#: How far a slice's *left* edge is nudged earlier than its logical start.
#:
#: The recorder's SQL is ``last_updated_ts > start`` and ``last_updated_ts < end``
#: (see ``_significant_states_stmt`` in HA's ``recorder/history``), so a row
#: stamped exactly on a slice boundary belongs to neither neighbour: strict
#: ``< end`` excludes it from the slice before, strict ``> start`` from the slice
#: after.  A dropped transition at a seam is the same class of defect as a
#: duplicated one -- the correlation code counts transitions -- so each interior
#: slice asks from one microsecond before its logical start.  That makes the
#: logical ranges genuinely half-open ``[start, end)`` at the recorder's own
#: timestamp resolution (microseconds), with the instant owned by the later
#: slice.  One microsecond is smaller than any timestamp HA can store, so this
#: cannot pull in a row the previous slice already owns.
HISTORY_BOUNDARY_NUDGE = timedelta(microseconds=1)

#: Smallest and largest timeout for one recorder slice.
#:
#: Dividing the whole-window budget evenly across the slice count gave each
#: 12 h slice of a 168 h query 420 / 14 = 30 s, and the live recorder crossed
#: 30 s on a different slice every attempt (slices 2, 4, 6, 9 and 13) -- any one
#: slow slice discarded the whole window.  A slice now gets up to
#: :data:`HISTORY_SLICE_MAX_TIMEOUT_S` (60 s) while the caller's budget remains
#: a wall-clock deadline for the entire call: a 168 h query is still capped at
#: its 420 s total, and slices that finish fast leave more time for the rest.
#: The floor only prevents a short timeout from becoming sub-second per slice.
HISTORY_SLICE_MIN_TIMEOUT_S = 15.0
HISTORY_SLICE_MAX_TIMEOUT_S = 60.0

#: How many times one failed slice is retried before the call fails.
#:
#: Failures are transient: a recorder query crossing the slice timeout, or the
#: socket being replaced mid-window.  One retry recovers that case without
#: turning a persistently broken recorder into an unbounded loop; the retry
#: counts against the same wall-clock deadline as the first attempt.
HISTORY_SLICE_RETRIES = 1
HISTORY_SLICE_RETRY_BACKOFF_S = 1.0
#: Frames at least this large are JSON-decoded on a worker thread instead of the
#: event loop (ADR-0033).  A 12 h recorder slice with attributes is ~20 MB and
#: decoding it inline stalled the loop long enough for ``GET /health`` to miss
#: the gateway's 4 s budget during a 168 h Discover.  State-change frames are a
#: few hundred bytes, so the hop to a thread is only paid for the bulk answers.
LARGE_FRAME_BYTES = 64 * 1024
#: ``merge_history_slices`` releases the GIL (``time.sleep(0)``) after this many
#: rows so the event loop is scheduled while a week of history is merged.
MERGE_YIELD_EVERY_ROWS = 20_000

READ_ONLY_COMMANDS = frozenset(
    {
        "get_states",
        "config/entity_registry/list",
        "config/device_registry/list",
        "config/area_registry/list",
        "config/floor_registry/list",
        "subscribe_events",
        "render_template",
        # Read-only recorder queries.  The first build of the CT/switch
        # correlation (ADR-0024) needs past transitions, not just the current
        # snapshot: a correlation cannot be established from one instant, and
        # waiting days for live transitions would leave the feature unusable on
        # a fresh installation.  Neither command writes anything.
        "history/history_during_period",
        "logbook/get_events",
    }
)


class ConnectionState(str, Enum):
    STOPPED = "stopped"
    DISCONNECTED = "disconnected"
    CONNECTING = "connecting"
    AUTHENTICATING = "authenticating"
    CONNECTED = "connected"
    RECONNECTING = "reconnecting"


class WebSocketLike(Protocol):
    async def send(self, message: str) -> None: ...
    async def recv(self) -> str: ...
    async def close(self) -> None: ...


#: Legacy sample callback alias (the v3 path uses ``on_reading``).
SampleHandler = Callable[[Any], Any]
ReadingHandler = Callable[["ReaderMeasurement"], Any]
HAEventHandler = Callable[["HAEvent"], Any]
#: Legacy callback alias, retained for callers that still pass ``on_event``.
EventHandler = Callable[[Any], Any]


def compute_backoff(
    attempt: int,
    *,
    base_s: float = BACKOFF_BASE_S,
    max_s: float = BACKOFF_MAX_S,
    jitter: float = BACKOFF_JITTER,
    rng: random.Random | None = None,
) -> float:
    """Jittered exponential backoff: ``base * 2**attempt`` capped at ``max_s``.

    ``attempt`` is zero-based (first reconnect after a failure waits ~1 s).
    Jitter is multiplicative and the result is capped so callers always see a
    bounded delay.  Deterministic when an ``rng`` is supplied.
    """
    attempt = max(0, int(attempt))
    generator = rng or random.Random()
    base = max(0.0, float(base_s))
    cap = max(0.0, float(max_s))
    if base <= 0 or cap <= 0:
        return 0.0
    # Clamp the exponent before shifting so huge attempt counts cannot overflow.
    # Once base * 2**attempt >= cap the result is capped anyway.
    try:
        max_exponent = math.log2(cap / base)
    except (ValueError, ZeroDivisionError):
        return cap
    exponent = min(attempt, max(0.0, math.ceil(max_exponent)) + 1.0)
    raw = min(cap, base * (2.0**exponent))
    factor = 1.0 + generator.uniform(-abs(jitter), abs(jitter))
    return max(0.05, min(cap, raw * factor))


#: HA domains whose state changes are behavioural evidence: a control
#: interface or state machine (HB §1 "HA Entity": ``light``, ``climate``,
#: ``switch``, ``cover``; HB §6.6 "automation execution"; HB §7.1 sources 1-2).
#: Everything else -- above all numeric ``sensor.*`` telemetry (a plug's
#: current, power factor, apparent power), ``image``/``camera`` refreshes,
#: ``weather``, ``sun``, ``update`` -- is a measurement or noise, not an event.
#: Emitting those as HA events made ~96 % of the live HA stream unlinked
#: telemetry: every reader step overlapped some telemetry "event" and the
#: groups P5 built were HA noise, not device changes.  An entity with an
#: ``ha_entity_links`` link with a behavioural role is an event source, whatever
#: its domain (a measurement-only link declares a reading, not an event).
#: Override with ``WM_HA_EVENT_DOMAINS`` (comma-separated; replaces this set).
DEFAULT_HA_EVENT_DOMAINS: frozenset[str] = frozenset(
    {
        "alarm_control_panel",
        "automation",
        "binary_sensor",
        "button",
        "climate",
        "cover",
        "fan",
        "humidifier",
        "input_boolean",
        "input_button",
        "input_number",
        "input_select",
        "lawn_mower",
        "light",
        "lock",
        "media_player",
        "number",
        "remote",
        "scene",
        "script",
        "select",
        "siren",
        "switch",
        "vacuum",
        "valve",
        "water_heater",
    }
)


def is_event_domain(
    entity_id: str,
    attributes: Mapping[str, Any] | None,
    domains: frozenset[str] = DEFAULT_HA_EVENT_DOMAINS,
) -> bool:
    """True when ``entity_id``'s state changes are HA events by domain alone.

    A ``sensor`` whose ``device_class`` is ``enum`` is a state machine (an
    appliance's operating state), so it counts too; a numeric sensor never
    does.  Linked entities are admitted by the caller regardless.
    """
    domain = entity_id.split(".", 1)[0] if "." in entity_id else entity_id
    if domain in domains:
        return True
    return domain == "sensor" and isinstance(attributes, Mapping) and attributes.get("device_class") == "enum"


#: Seconds an entity's "has an ha_entity_links link" answer is reused, and the
#: bound on cached entities.  A link declared later is seen within the TTL.
LINK_CACHE_TTL_S = 30.0
LINK_CACHE_MAX = 10_000


#: Link roles that declare a measurement (a reading), not a behavioural change.
MEASUREMENT_LINK_ROLES = frozenset({"power_measurement", "energy_counter"})

#: Mid-run registry refresh (dev.43).  An entity created after ``_prime`` has
#: no entry in ``_entity_meta``, so the pattern-only own-output check cannot
#: tell an own entity (``sensor.<slug>_power`` from the integration) from a real
#: one.  The first live event for such an entity is deferred while a coalesced
#: background refresh reloads the registries (never inline from the reader
#: loop: ``_request`` is resolved BY that loop, so awaiting it there deadlocks).
#: One refresh in flight at a time, and no more often than this interval.
REGISTRY_REFRESH_MIN_INTERVAL_S = 2.0
#: Cap on events held for an unknown entity while a refresh is in flight.
MAX_DEFERRED_UNKNOWN_EVENTS = 1000
#: Cap on entity ids remembered as already refreshed (bounded like link cache).
REGISTRY_REFRESH_ATTEMPTED_MAX = 10_000


def _link_field(link: Any, name: str) -> Any:
    return link.get(name) if isinstance(link, Mapping) else getattr(link, name, None)


def _ct_id_for(entity_id: str) -> str:
    """Stable CT id derived from the entity id (entity ids are unique).

    Kept for the energy path, whose behaviour is intentionally unchanged; a
    power entity must never reach it (dev.50: the fallback fabricated a reader
    id for every power entity that was not a known endpoint).
    """
    if "." in entity_id:
        return entity_id.split(".", 1)[1]
    return entity_id


def _as_aware(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def history_window_slices(
    start: datetime,
    end: datetime,
    *,
    slice_hours: float = HISTORY_SLICE_HOURS,
    threshold_hours: float = HISTORY_SLICE_THRESHOLD_HOURS,
) -> list[tuple[datetime, datetime]]:
    """Split ``[start, end)`` into recorder-safe windows.

    Returns ``[(start, end)]`` unchanged when the window is at most
    ``threshold_hours``: a single request is cheaper (the reference install's
    unsliced route costs ~4 s) and, up to 24 h, measured *safe* (39.7 MB against
    a 64 MiB frame cap).  Splitting a window that fits would double the round
    trips for no protection.

    Longer windows are cut into consecutive ``slice_hours`` pieces.  The pieces
    are returned as half-open ``[start, end)`` ranges; the caller turns that into
    the recorder's strict-SQL bounds.  There is no overlap and no gap, so the
    union is exactly the requested window.
    """
    if end <= start:
        # Reversed or empty: pass it through.  Home Assistant answers an empty
        # range with an empty result, and inventing slices for it would only
        # multiply a request that cannot return anything.
        return [(start, end)]
    if end - start <= timedelta(hours=threshold_hours):
        return [(start, end)]
    width = timedelta(hours=slice_hours)
    slices: list[tuple[datetime, datetime]] = []
    cursor = start
    while cursor < end:
        stop = min(cursor + width, end)
        slices.append((cursor, stop))
        cursor = stop
    return slices


def _history_row_stamp(row: Mapping[str, Any]) -> float | None:
    """Epoch seconds of a compressed recorder row, or ``None`` if unparseable."""
    raw = row.get("lu", row.get("last_updated"))
    if isinstance(raw, bool) or raw is None:
        return None
    if isinstance(raw, (int, float)):
        return float(raw)
    parsed = parse_state_timestamp(raw)
    return parsed.timestamp() if parsed is not None else None


def merge_history_slices(parts: Iterable[Mapping[str, Any]]) -> dict[str, list[Any]]:
    """Concatenate per-slice recorder payloads into one payload.

    ``parts`` must be in chronological order.  Each entity's rows are appended in
    that order and each recorder answer is already sorted, so the merged list is
    ascending in time just like a single unsliced answer.

    **Seam-exact.**  A recorder row can appear in two adjacent slices: the
    recorder answers ``last_updated_ts > start`` and ``< end``, and a row at an
    instant returned by one slice can be returned again at the start of the next
    one (the recorder can synthesise a "state at the start of the window" row from
    the last state before it).  Emitting such a row twice would turn one
    transition into two -- a phantom on/off event -- and the correlation and
    group-fit code counts transitions, so a duplicated seam row would corrupt the
    evidence that placement is decided on.

    A row from a later slice is therefore admitted only when it is **strictly
    newer** than the youngest row already merged for that entity.  With the
    half-open bounds the recorder's own SQL produces, that filter should never
    drop a real row (a real row exactly on the seam belongs to the later slice
    only); it is defence in depth against a recorder that returns an overlapping
    row anyway.  Rows *inside* one slice are never filtered, so two distinct
    observations at the same instant are both kept.
    """
    merged: dict[str, list[Any]] = {}
    #: Youngest row admitted so far per entity (``None`` when unparseable).
    #: Only a slice boundary consults it, so a same-instant pair that genuinely
    #: lives inside one answer is preserved.
    youngest: dict[str, float | None] = {}
    #: Rows visited since the GIL was last released; see MERGE_YIELD_EVERY_ROWS.
    budget = MERGE_YIELD_EVERY_ROWS

    for index, payload in enumerate(parts):
        for entity_id, rows in (payload or {}).items():
            if not isinstance(entity_id, str):
                continue
            bucket = merged.setdefault(entity_id, [])
            # Fixed for the whole slice: everything at or before the last row of
            # the previous slice is that slice's answer (including the start-time
            # state the recorder synthesises for this window), not new history.
            # Rows *inside* this slice are all admitted, so two real observations
            # at the same instant are not collapsed into one.
            boundary = youngest.get(entity_id) if index else None
            latest: float | None = None
            for row in rows if isinstance(rows, (list, tuple)) else ():
                budget -= 1
                if budget <= 0:
                    # Runs on a worker thread (``history``); let the event loop in.
                    time.sleep(0)
                    budget = MERGE_YIELD_EVERY_ROWS
                if not isinstance(row, Mapping):
                    continue
                stamp = _history_row_stamp(row)
                if boundary is not None and stamp is not None and stamp <= boundary:
                    continue
                bucket.append(row)
                if stamp is not None:
                    latest = stamp
            if latest is not None:
                youngest[entity_id] = latest
            elif index:
                youngest.setdefault(entity_id, None)
    return merged


class HASource:
    """Home Assistant state ingestion over a single read-only WebSocket."""

    def __init__(
        self,
        base_url: str,
        token: str,
        *,
        verify_ssl: bool = True,
        stale_after_s: float = DEFAULT_STALE_AFTER_S,
        allow_entities: Iterable[str] | None = None,
        deny_entities: Iterable[str] | None = None,
        include_energy: bool = True,
        emit_measurement_events: bool = False,
        request_timeout_s: float = 30.0,
        connect_factory: Callable[..., Any] | None = None,
        socket_path: str | None = None,
        backoff_base_s: float = BACKOFF_BASE_S,
        backoff_max_s: float = BACKOFF_MAX_S,
        backoff_jitter: float = BACKOFF_JITTER,
        rng: random.Random | None = None,
        stop_timeout_s: float = 10.0,
        revision_lookup: Any | None = None,
        link_lookup: Any | None = None,
        clock: Callable[[], datetime] | None = None,
        reader_max_w: float | None = None,
        candidate_ring: Any | None = None,
        ha_event_domains: Iterable[str] | None = None,
    ) -> None:
        socket_path = (socket_path or "").strip() or None
        if not token and not socket_path:
            raise ValueError(
                "HASource requires a long-lived access token (or a Supervisor Unix socket)"
            )
        self.base_url = base_url.rstrip("/")
        self._token = token
        #: Supervisor Unix socket (item 73).  When set, the Core WebSocket is
        #: dialled at ``/core/websocket`` over that socket (the Supervisor
        #: authenticates the mount, so an empty token is normal).
        self._socket_path = socket_path
        self.verify_ssl = verify_ssl
        self.stale_after_s = float(stale_after_s)
        self.allow_entities = tuple(allow_entities or ())
        self.deny_entities = tuple(deny_entities or ())
        self.include_energy = include_energy
        self.emit_measurement_events = emit_measurement_events
        #: Domains whose state changes become HA events (P1 -> P5); linked
        #: entities are admitted whatever their domain.
        self.ha_event_domains: frozenset[str] = (
            DEFAULT_HA_EVENT_DOMAINS
            if ha_event_domains is None
            else frozenset(str(d).strip() for d in ha_event_domains if str(d).strip())
        )
        self.request_timeout_s = float(request_timeout_s)
        #: Why the most recent :meth:`history` call returned nothing, or ``None``
        #: when it returned a payload.  ``history`` deliberately returns an empty
        #: mapping on failure (a caller must never read failure as "no change"),
        #: but "the recorder is empty" and "the query timed out" are different
        #: facts and only this attribute distinguishes them.  Read it only after an
        #: empty result.
        self.last_history_error: str | None = None
        #: Pause before retrying a failed history slice.  Overridable so the
        #: retry path is testable without a real sleep.
        self.history_retry_backoff_s = HISTORY_SLICE_RETRY_BACKOFF_S
        self._connect_factory = connect_factory
        self._backoff_base_s = backoff_base_s
        self._backoff_max_s = backoff_max_s
        self._backoff_jitter = backoff_jitter
        self._rng = rng or random.Random()
        self._stop_timeout_s = stop_timeout_s

        # P1 canonical-ingestion seam.  The revision/link lookups are supplied
        # by the composition layer (S13 repositories or in-memory fakes in
        # tests).  ``clock`` is injected so replay is deterministic; without it
        # the source uses the contract clock, as before.
        self._clock = clock or utcnow
        self._revision_lookup = revision_lookup
        self._link_lookup = link_lookup
        self._link_cache: dict[str, tuple[datetime, tuple[str, ...]]] = {}
        self._link_cache_owner: Any | None = link_lookup
        # Bounded in-memory ring for recent events of unlinked entities
        # (DEC-17, amended): it serves grouping and candidate generation; the
        # runtime persists every emitted HA event eagerly in ha_events_v3.
        self.candidate_ring = candidate_ring
        #: entity_id -> endpoint_id of an enabled measurement endpoint, or None.
        #: Supplied by the composition layer (``bind_ingestion``); discovery names
        #: endpoints independently of the entity id, so the id must be looked up.
        self._reader_resolver: Callable[[str], str | None] | None = None
        self._normalizer = None
        # ADR-0044: companion V/I/PF entities declared on an endpoint revision,
        # routed to their owning reader (never readers themselves).  The store
        # is injected by the composition layer; absent means no companions.
        self._companion_reader: dict[str, str] = {}
        self._companion_declarations: dict[str, Mapping[str, str | None]] = {}
        self.companion_store: Any | None = None
        if revision_lookup is not None:
            # Local import breaks the ingestion → realtime → ingestion.normalize
            # package cycle at import time; ingestion.normalize itself is leaf.
            from ..realtime.normalize import ReadingNormalizer

            normalizer_kwargs: dict[str, Any] = {}
            if reader_max_w is not None:
                normalizer_kwargs["reader_max_w"] = float(reader_max_w)
            self._normalizer = ReadingNormalizer(revision_lookup, **normalizer_kwargs)

        self._state = ConnectionState.STOPPED
        self._ws: WebSocketLike | None = None
        self._task: asyncio.Task[None] | None = None
        self._reader_task: asyncio.Task[None] | None = None
        self._stopping = False
        self._connected_event = asyncio.Event()
        self._background: set[asyncio.Task[Any]] = set()

        self._next_request_id = 1
        self._pending: dict[int, asyncio.Future[Any]] = {}

        self._on_sample: SampleHandler | None = None
        self._on_event: EventHandler | None = None
        self._on_reading: ReadingHandler | None = None
        self._on_ha_event: HAEventHandler | None = None

        self._last_event_at: datetime | None = None
        self._last_error: str | None = None
        self._connected_since: datetime | None = None
        self._reconnect_attempt = 0

        self._sequence = 0
        self._last_numeric: dict[str, float] = {}
        self._unavailable: set[str] = set()
        #: dev.51: enabled measurement entities the source has positively
        #: classified (present / unavailable / unknown / missing).  Unlisted
        #: entities are unknown to the classifier until a state is seen.
        self._entity_state_kind: dict[str, str] = {}

        self._states_cache: list[dict[str, Any]] = []
        self._registries_cache: dict[str, Any] = {}
        self._entity_meta: dict[str, dict[str, Any]] = {}
        #: Mid-run registry refresh state (dev.43).  See
        #: ``REGISTRY_REFRESH_MIN_INTERVAL_S``: the task is single-flight, the
        #: deferred events are replayed after it settles, and neither is ever
        #: awaited from ``_reader_loop``.
        self._registry_refresh_task: asyncio.Task[None] | None = None
        self._registry_refresh_last_at: float | None = None
        self._registry_refresh_min_interval_s = REGISTRY_REFRESH_MIN_INTERVAL_S
        self._registry_refresh_attempted: set[str] = set()
        self._deferred_unknown_events: list[
            tuple[str, dict[str, Any], dict[str, Any] | None, Any]
        ] = []

        self.stats: dict[str, int] = {
            "frames_received": 0,
            "events_received": 0,
            "samples_emitted": 0,
            "events_emitted": 0,
            "repeated_samples": 0,
            "own_entities_skipped": 0,
            "malformed_skipped": 0,
            "reconnects": 0,
            "callbacks_failed": 0,
        }

    # -- construction helpers -------------------------------------------- #
    def _is_own_output(self, entity_id: str) -> bool:
        """True when ``entity_id`` is one of WattMosaic's own entities.

        The registry ``platform`` is authoritative and is available for every
        entity after ``_prime``.  Before the registries load (the very first
        frames of a connection) only the id prefix is known, which is enough
        for the engine's own global sensors.
        """
        meta = self._entity_meta.get(entity_id) or {}
        return is_own_entity(entity_id, meta.get("platform"))

    def bind_ingestion(
        self,
        *,
        revision_lookup: Any,
        link_lookup: Any | None = None,
        candidate_ring: Any | None = None,
        reader_resolver: Callable[[str], str | None] | None = None,
        reader_max_w: float | None = None,
    ) -> None:
        """Attach the P1 ingestion seam after construction (production wiring).

        ``from_config`` builds the source before the database-backed services
        exist, so the engine binds them here once they do.  Without this the
        normalizer was never created in production and every reading was dropped.
        """
        from ..realtime.normalize import ReadingNormalizer

        self._revision_lookup = revision_lookup
        self._link_lookup = link_lookup
        self.candidate_ring = candidate_ring
        self._reader_resolver = reader_resolver
        kwargs: dict[str, Any] = {}
        if reader_max_w is not None:
            kwargs["reader_max_w"] = float(reader_max_w)
        self._normalizer = ReadingNormalizer(revision_lookup, **kwargs)

    def reader_for(self, entity_id: str) -> str | None:
        """The endpoint id an entity feeds, if it is a known measurement endpoint."""
        resolver = self._reader_resolver
        if resolver is None:
            return None
        try:
            return resolver(entity_id)
        except Exception:  # noqa: BLE001 - a lookup failure must not drop the stream
            log.debug("reader lookup failed for %s", entity_id, exc_info=True)
            return None

    def set_companion_declarations(self, declarations: Mapping[str, Mapping[str, str | None]]) -> None:
        """Bind the declared companion entities of each reader (ADR-0044).

        ``declarations`` maps ``reader_id`` to its optional voltage/current/PF
        entity ids, as declared on the endpoint config revision.  Only the
        entity-id → reader inversion is kept here; the values themselves live in
        the injected :class:`~.companions.CompanionStore`.  Calling this again
        (e.g. after a config revision) replaces the routing table atomically.
        """
        from .companions import entity_to_reader

        self._companion_declarations = {str(r): dict(e) for r, e in declarations.items()}
        self._companion_reader = entity_to_reader(self._companion_declarations)
        if self._companion_reader:
            self.stats["companion_entities_declared"] = len(self._companion_reader)

    def companion_reader_for(self, entity_id: str) -> str | None:
        """The owning reader of a declared companion entity, if any."""
        return self._companion_reader.get(entity_id)

    @staticmethod
    def companion_quantity(entity_id: str, declarations: Mapping[str, Mapping[str, str | None]]) -> str | None:
        """Which companion quantity ``entity_id`` is for any declaration."""
        for entities in declarations.values():
            for field, candidate in entities.items():
                if candidate == entity_id:
                    return field
        return None

    def _companion_quantity_of(self, entity_id: str) -> str | None:
        """Config field name of a companion entity, from the declaration table.

        The declared field is authoritative because it is what the integration
        resolved from the HA registry; the engine never reads the registry.
        """
        return self.companion_quantity(entity_id, self._companion_declarations)

    @classmethod
    def from_config(cls, config: Any) -> HASource:
        return cls(
            config.ha_url,
            config.ha_token,
            verify_ssl=config.ha_verify_ssl,
            socket_path=getattr(config, "ha_ws_socket", "") or None,
            stale_after_s=config.stale_after_s,
            ha_event_domains=getattr(config, "ha_event_domains", None),
            # WM_DISABLED_SENSORS globs; the runtime adds the matched
            # endpoints' entity ids after it reconciles the stored endpoints.
            deny_entities=getattr(config, "disabled_sensors", None),
        )

    # -- properties ------------------------------------------------------- #
    @property
    def connected(self) -> bool:
        return self._state is ConnectionState.CONNECTED

    @property
    def state(self) -> ConnectionState:
        return self._state

    @property
    def last_event_at(self) -> datetime | None:
        return self._last_event_at

    @property
    def last_error(self) -> str | None:
        return self._last_error

    @property
    def connected_since(self) -> datetime | None:
        return self._connected_since

    @property
    def reconnect_attempt(self) -> int:
        return self._reconnect_attempt

    @property
    def unavailable_entities(self) -> frozenset[str]:
        return frozenset(self._unavailable)

    @property
    def unknown_entities(self) -> frozenset[str]:
        return frozenset(
            entity for entity, kind in self._entity_state_kind.items() if kind == "unknown"
        )

    def entity_state_kind(self, entity_id: str) -> str | None:
        """Classify one entity: present / unavailable / unknown / missing.

        ``None`` means the source has no evidence yet (not primed / never saw
        the entity), so callers do not call an endpoint absent prematurely.
        A removed entity (``new_state is None``) is ``missing``.  Once a state
        snapshot exists, an entity absent from it (and not seen as a removed
        event) is ``missing``.
        """
        kind = self._entity_state_kind.get(entity_id)
        if kind is not None:
            return kind
        if self._states_cache:
            known = any(
                isinstance(row, Mapping) and row.get("entity_id") == entity_id
                for row in self._states_cache
            )
            if not known:
                return "missing"
        return None

    # -- lifecycle -------------------------------------------------------- #
    async def start(
        self,
        on_sample: SampleHandler | None = None,
        on_event: EventHandler | None = None,
        on_reading: ReadingHandler | None = None,
        on_ha_event: HAEventHandler | None = None,
    ) -> None:
        """Start the background ingestion task.

        Returns once the first connection attempt has been *scheduled*; use
        :meth:`wait_connected` (bounded) if the caller needs the first snapshot.
        """
        if self._task and not self._task.done():
            return
        if on_sample is not None:
            self._on_sample = on_sample
        if on_event is not None:
            self._on_event = on_event
        if on_reading is not None:
            self._on_reading = on_reading
        if on_ha_event is not None:
            self._on_ha_event = on_ha_event
        self._stopping = False
        self._state = ConnectionState.CONNECTING
        self._task = asyncio.create_task(self._run(), name="wattmosaic-ha-source")

    async def run_supervised(self) -> None:
        """Await the connection loop; used by the process supervisor."""
        await self.start()
        task = self._task
        if task is not None:
            await task

    async def wait_connected(self, timeout: float = 30.0) -> bool:
        """Wait until the first successful subscription, bounded by ``timeout``."""
        try:
            await asyncio.wait_for(self._connected_event.wait(), timeout)
            return True
        except TimeoutError:
            return False

    async def stop(self) -> None:
        """Stop ingestion and close the socket.  Safe to call repeatedly.

        Shutdown is intentionally silent: an intentional close must never log an
        ERROR or leave an unretrieved reader exception behind.
        """
        self._stopping = True
        self._state = ConnectionState.STOPPED
        task, self._task = self._task, None
        reader, self._reader_task = self._reader_task, None
        refresh, self._registry_refresh_task = self._registry_refresh_task, None
        self._deferred_unknown_events.clear()
        self._registry_refresh_attempted.clear()
        if refresh is not None:
            await self._cancel_task(refresh)
        for fut in list(self._pending.values()):
            if not fut.done():
                fut.set_exception(ConnectionError("ingestion stopped"))
        self._pending.clear()
        ws, self._ws = self._ws, None
        if ws is not None:
            with contextlib.suppress(Exception):
                await asyncio.wait_for(ws.close(), self._stop_timeout_s)
        if reader is not None:
            await self._cancel_task(reader)
        if task is not None:
            task.cancel()
            try:
                await asyncio.wait_for(task, self._stop_timeout_s)
            except (TimeoutError, asyncio.CancelledError):
                pass
            except Exception:  # noqa: BLE001 - shutdown must not raise
                pass
        await self._close_background()

    async def _cancel_task(self, task: asyncio.Task[Any] | None) -> None:
        """Cancel a task and always retrieve its exception (no asyncio noise)."""
        if task is None:
            return
        if not task.done():
            task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
        except Exception:  # noqa: BLE001 - intentional shutdown
            pass

    # -- read-only queries ------------------------------------------------ #
    async def state_snapshot(self) -> list[dict[str, Any]]:
        """Return raw HA states (cached when the socket is down)."""
        if not self.connected:
            return list(self._states_cache)
        try:
            result = await self._request("get_states")
        except Exception as exc:  # noqa: BLE001
            log.warning("get_states failed: %s", exc)
            return list(self._states_cache)
        if isinstance(result, list):
            self._states_cache = result
            return list(result)
        return list(self._states_cache)

    async def history(
        self,
        entity_ids: Iterable[str],
        *,
        start: datetime,
        end: datetime | None = None,
        include_attributes: bool = False,
        timeout_s: float | None = None,
    ) -> dict[str, Any]:
        """Recorder history for these entities, as HA returns it.

        Read-only, and the only way to see a transition that happened before the
        engine was running.  Returns an empty mapping when the recorder is not
        available or the query fails: the caller treats that as "no history",
        never as "no change", so a missing recorder cannot manufacture evidence.

        ``timeout_s`` overrides the connection's default request timeout.  A
        history query is the one command whose cost grows with *both* the window
        and the entity count, and it is the only caller that asks for days of
        data across every candidate.  On the reference install the whole-house
        query took 7 s at 24 h, 9 s at 48 h and 17 s at 72 h, so a 7-day request
        (485 entities) exceeded the 30 s default and raised
        ``asyncio.TimeoutError``.  That used to be swallowed by the ``except``
        below, and the caller then reported "no recorded history" -- a statement
        about the *recorder*, which was healthy, rather than about the query,
        which had not finished.  The caller passes a longer budget because it
        knows the window it asked for; validating the answer is still its job.

        ``include_attributes`` asks the recorder for attribute payloads.  Dimmer
        output lives in attributes, so learning a level→watts curve requires it;
        a plain switch correlation does not, and omitting them keeps the response
        small.  Note that many integrations store only ``device_id`` and
        ``friendly_name`` per row regardless, so an empty attribute payload is a
        normal answer and never an error.

        **Long windows are sliced.**  The recorder answers one request with one
        websocket frame, and :meth:`_connect` caps a frame at
        :data:`MAX_FRAME_BYTES` (64 MiB).  Above that the websockets library drops
        the connection, which is why every window longer than ~40 h used to fail
        with ``ConnectionError: websocket closed by peer``.  Measured on the
        reference install with ``include_attributes=True``: 24 h = 39.7 MB (one
        frame, safe), 48 h = 79.6 MB and 168 h = 282.5 MB (both over the cap and
        dropped).  Windows longer than :data:`HISTORY_SLICE_THRESHOLD_HOURS`
        (24 h, the largest measured to fit) are therefore split into slices of at
        most :data:`HISTORY_SLICE_HOURS` (12 h, whose measured peak frame was
        20.1 MB -- 3.2x headroom under the cap) and merged back into one mapping.

        The slices are half-open ``[start, end)`` at the recorder's microsecond
        resolution, and merging is seam-exact: a row the recorder returns at a
        slice boundary is kept exactly once.  A duplicated transition is a
        phantom on/off event, and the correlation/group code counts transitions,
        so merging must not invent one at every seam.

        Each slice gets up to :data:`HISTORY_SLICE_MAX_TIMEOUT_S` (60 s)
        instead of an even share of the budget (30 s at 168 h), because live
        failures crossed 30 s on different slices; the caller's ``timeout_s``
        is a wall-clock deadline over the whole call, and a failed slice is
        retried once (``HISTORY_SLICE_RETRIES``) within that same deadline.

        A failure in *any* slice fails the whole call (empty mapping plus
        :attr:`last_history_error` naming the slice, attempt count and elapsed
        time): returning the slices that did succeed would silently truncate
        the window while looking complete.
        """
        # The error describes the *most recent* call only.  Clear it before the
        # early returns too: a call made while disconnected (or with no entities)
        # never reached the recorder, so it must not keep reporting an older
        # slice failure as if it were this call's result (live dev.11).
        self.last_history_error = None
        wanted = [str(entity_id) for entity_id in entity_ids if entity_id]
        if not wanted or not self.connected:
            return {}
        end_time = _as_aware(end) or utcnow()
        start_time = _as_aware(start) or end_time
        slices = history_window_slices(start_time, end_time)
        base_timeout = self.request_timeout_s if timeout_s is None else float(timeout_s)
        # Every slice may use up to the 60 s cap; the caller's window budget is
        # enforced as a wall-clock deadline over all slices and retries, so a
        # slow slice can take longer than an even split without ever exceeding
        # the budget the discovery caller (and proxy) granted the window.
        deadline = time.monotonic() + max(base_timeout, 0.0)
        slice_target_timeout = min(
            HISTORY_SLICE_MAX_TIMEOUT_S,
            max(HISTORY_SLICE_MIN_TIMEOUT_S, base_timeout),
        )

        parts: list[Any] = []
        for index, (slice_start, slice_end) in enumerate(slices, start=1):
            # The recorder's SQL is strict on both sides (``last_updated_ts >
            # start`` and ``< end``), so nudging the left edge back by a
            # microsecond is what makes the logical ranges meet with no gap and
            # no overlap -- see :data:`HISTORY_BOUNDARY_NUDGE`.  Exact-boundary
            # rows therefore belong to the later slice only.
            #
            # ``include_start_time_state`` is asked for on the *first* slice only.
            # It makes the recorder synthesise a row stamped at the query start
            # carrying the last state before it, which is how the unsliced call
            # knows what was on when the window opened.  For a later slice that
            # row would be stale: its value predates the previous slice's rows, so
            # a fixture that toggled exactly on the boundary would be replayed as
            # on -> off -> on and invent two transitions.  The previous slice
            # already supplies that context, so later slices ask for changes only.
            query_start = (
                slice_start if index == 1 else slice_start - HISTORY_BOUNDARY_NUDGE
            )
            slice_started = time.monotonic()
            failure: BaseException | None = None
            attempts = 0
            result: Any = {}
            for attempt in range(1, HISTORY_SLICE_RETRIES + 2):
                remaining = deadline - time.monotonic()
                if remaining <= 0.0:
                    if failure is None:
                        failure = TimeoutError(
                            f"history window budget of {base_timeout:.1f} s exhausted"
                        )
                    break
                attempts = attempt
                try:
                    result = await self._request(
                        "history/history_during_period",
                        start_time=query_start.isoformat(),
                        end_time=slice_end.isoformat(),
                        entity_ids=wanted,
                        include_start_time_state=index == 1,
                        minimal_response=not include_attributes,
                        no_attributes=not include_attributes,
                        significant_changes_only=False,
                        _timeout_s=min(slice_target_timeout, remaining),
                    )
                    failure = None
                    break
                except asyncio.CancelledError:
                    raise
                except Exception as exc:  # noqa: BLE001 - recorder may not be enabled
                    failure = exc
                    if attempt <= HISTORY_SLICE_RETRIES and self.history_retry_backoff_s > 0:
                        delay = min(
                            self.history_retry_backoff_s * attempt,
                            max(0.0, deadline - time.monotonic()),
                        )
                        if delay > 0.0:
                            await asyncio.sleep(delay)
            if failure is not None:
                # Recorded *and* swallowed: the empty mapping below is the
                # caller's contract (failure is never evidence), but the reason is
                # kept so a caller can tell a timeout from a genuinely empty
                # recorder instead of reporting "no recorded history" for a query
                # that never finished.  Naming the slice, attempt count and
                # elapsed time is deliberate: "slice 3 of 7 failed after 2
                # attempts in 120.4 s" is a fact a user can act on, while a bare
                # timeout says nothing about how much of the window was answered.
                # An unsliced window says "the whole window" instead of "slice 1 of
                # 1", because that is the request the user's window actually made.
                where = (
                    "the whole window"
                    if len(slices) == 1
                    else f"slice {index} of {len(slices)}"
                )
                elapsed = time.monotonic() - slice_started
                self.last_history_error = (
                    f"{where} [{slice_start.isoformat()}, {slice_end.isoformat()}) "
                    f"failed after {attempts} attempt"
                    f"{'s' if attempts != 1 else ''} in {elapsed:.2f} s: "
                    f"{type(failure).__name__}: {failure}"
                )
                log.debug("history query failed: %s", self.last_history_error)
                # Partial slices are *not* a partial answer: drop everything so
                # the caller cannot reason about a truncated window as if it were
                # the whole one.
                return {}
            parts.append(result if isinstance(result, dict) else {})

        if len(parts) == 1:
            return parts[0]
        # ~1 M rows at 168 h: pure-Python work that must not run on the event
        # loop (ADR-0033).  The merge is a pure function of ``parts``, so the
        # result is identical on a worker thread.
        return await asyncio.to_thread(merge_history_slices, parts)

    async def registries(self) -> dict[str, Any]:
        """Return entity/device/area/floor registries (cached)."""
        if not self.connected:
            return dict(self._registries_cache)
        try:
            await self._load_registries()
        except Exception as exc:  # noqa: BLE001
            log.warning("registry refresh failed: %s", exc)
        return dict(self._registries_cache)

    # -- connection loop -------------------------------------------------- #
    async def _run(self) -> None:
        attempt = 0
        while not self._stopping:
            self._state = ConnectionState.CONNECTING if attempt == 0 else ConnectionState.RECONNECTING
            try:
                await self._connect_once()
                # ``_connect_once`` only returns when the socket closes.
                if self._stopping:
                    break
                raise ConnectionError("websocket closed by peer")
            except asyncio.CancelledError:
                raise
            except _ConnectionClosed as exc:
                # A close while stopping is expected and must stay silent.
                if self._stopping:
                    break
                self._last_error = f"{type(exc).__name__}: {exc}"
                log.info("Home Assistant closed the connection: %s", exc)
            except Exception as exc:  # noqa: BLE001 - never kill the loop
                if self._stopping:
                    break
                self._last_error = f"{type(exc).__name__}: {exc}"
                log.warning("HA connection error: %s", self._last_error)
            finally:
                self._teardown_connection()
            if self._stopping:
                break
            delay = compute_backoff(
                attempt,
                base_s=self._backoff_base_s,
                max_s=self._backoff_max_s,
                jitter=self._backoff_jitter,
                rng=self._rng,
            )
            attempt += 1
            self.stats["reconnects"] += 1
            self._reconnect_attempt = attempt
            self._state = ConnectionState.RECONNECTING
            log.info("reconnecting to HA in %.2fs (attempt %d)", delay, attempt)
            try:
                await asyncio.sleep(delay)
            except asyncio.CancelledError:
                raise

    def _teardown_connection(self) -> None:
        self._state = ConnectionState.DISCONNECTED
        self._connected_since = None
        self._connected_event.clear()
        refresh, self._registry_refresh_task = self._registry_refresh_task, None
        if refresh is not None and not refresh.done():
            refresh.cancel()
        self._deferred_unknown_events.clear()
        self._registry_refresh_attempted.clear()
        self._registry_refresh_last_at = None
        for fut in list(self._pending.values()):
            if not fut.done():
                fut.set_exception(ConnectionError("connection lost"))
        self._pending.clear()
        ws, self._ws = self._ws, None
        if ws is not None:
            task = asyncio.create_task(self._safe_close(ws))
            # Track the task so it is always awaited/retrieved; otherwise asyncio
            # reports "Task exception was never retrieved" on shutdown.
            self._background.add(task)
            task.add_done_callback(self._background.discard)

    async def _close_background(self) -> None:
        for task in list(self._background):
            await self._cancel_task(task)
        self._background.clear()

    @staticmethod
    async def _safe_close(ws: WebSocketLike) -> None:
        with contextlib.suppress(Exception):
            await ws.close()

    def _ws_url(self) -> str:
        if self._socket_path:
            # The Supervisor's Unix socket routes /core/* to Home Assistant
            # Core; the URI path is what the socket's HTTP server sees.
            return "ws://localhost/core/websocket"
        url = self.base_url
        if url.startswith("https://"):
            url = "wss://" + url[len("https://") :]
        elif url.startswith("http://"):
            url = "ws://" + url[len("http://") :]
        return f"{url}/api/websocket"

    def _ssl_context(self) -> ssl.SSLContext | None:
        if not self.base_url.startswith("https://"):
            return None
        ctx = ssl.create_default_context()
        if not self.verify_ssl:
            ctx.check_hostname = False
            ctx.verify_mode = ssl.CERT_NONE
        return ctx

    def _connect(self) -> Any:
        if self._connect_factory is not None:
            return self._connect_factory(self._ws_url())
        import websockets

        kwargs: dict[str, Any] = {
            "max_size": MAX_FRAME_BYTES,
            "ping_interval": 20,
            "ping_timeout": 20,
            "close_timeout": 10,
            "open_timeout": 15,
        }
        if self._socket_path:
            return websockets.unix_connect(
                path=self._socket_path, uri=self._ws_url(), **kwargs
            )
        ctx = self._ssl_context()
        if ctx is not None:
            kwargs["ssl"] = ctx
        return websockets.connect(self._ws_url(), **kwargs)

    async def _connect_once(self) -> None:
        self._state = ConnectionState.CONNECTING
        async with self._connect() as ws:
            self._ws = ws
            self._state = ConnectionState.AUTHENTICATING
            await self._authenticate(ws)
            self._state = ConnectionState.CONNECTED
            self._connected_since = utcnow()
            self._reconnect_attempt = 0
            self._last_error = None
            log.info("connected to Home Assistant at %s", self.base_url)
            self._reader_task = asyncio.create_task(self._reader_loop(ws))
            try:
                await self._prime()
                await self._request("subscribe_events", event_type="state_changed")
                if self._stopping:
                    return
                self._connected_event.set()
                # Keep this coroutine alive until the reader dies or we stop.
                while not self._stopping:
                    if self._reader_task.done():
                        exc = (
                            None
                            if self._reader_task.cancelled()
                            else self._reader_task.exception()
                        )
                        if exc is not None:
                            raise exc
                        return
                    await asyncio.sleep(0.25)
            finally:
                reader, self._reader_task = self._reader_task, None
                await self._cancel_task(reader)

    async def _authenticate(self, ws: WebSocketLike) -> None:
        hello = await self._recv_json(ws)
        msg_type = hello.get("type")
        if msg_type == "auth_required":
            await ws.send(json.dumps({"type": "auth", "access_token": self._token}))
            auth = await self._recv_json(ws)
            if auth.get("type") != "auth_ok":
                raise PermissionError("Home Assistant authentication failed")
        elif msg_type == "auth_ok":  # trusted-network / already authenticated
            return
        elif msg_type == "auth_invalid":
            raise PermissionError("Home Assistant rejected the access token")
        else:
            raise ConnectionError(f"unexpected websocket handshake: {msg_type!r}")

    async def _recv_json(self, ws: WebSocketLike) -> dict[str, Any]:
        raw = await ws.recv()
        self.stats["frames_received"] += 1
        try:
            # Large frames (recorder history) are decoded off the event loop
            # (ADR-0033).  The reader awaits each frame before reading the next,
            # so frame order -- and therefore dispatch order -- is unchanged.
            if raw is not None and len(raw) >= LARGE_FRAME_BYTES:
                msg = await asyncio.to_thread(json.loads, raw)
            else:
                msg = json.loads(raw)
        except (TypeError, ValueError) as exc:
            raise ConnectionError("invalid JSON frame from Home Assistant") from exc
        if not isinstance(msg, dict):
            raise ConnectionError("non-object websocket frame")
        return msg

    async def _prime(self) -> None:
        """Load registries and emit the initial state snapshot."""
        await self._load_registries()
        states = await self._request("get_states")
        if isinstance(states, list):
            self._states_cache = states
            for raw_state in states:
                if isinstance(raw_state, Mapping) and raw_state.get("entity_id"):
                    self._entity_state_kind.setdefault(
                        str(raw_state["entity_id"]), "present"
                    )
            for raw_state in states:
                try:
                    await self._handle_state(raw_state, initial=True)
                except Exception as exc:  # noqa: BLE001 - one bad state never hurts
                    self.stats["malformed_skipped"] += 1
                    log.warning("skipping malformed initial state: %s", exc)

    async def _load_registries(self) -> bool:
        """Reload the HA registries.  Returns True when entities were fetched."""
        out: dict[str, Any] = {}
        for name, command in (
            ("entities", "config/entity_registry/list"),
            ("devices", "config/device_registry/list"),
            ("areas", "config/area_registry/list"),
            ("floors", "config/floor_registry/list"),
        ):
            try:
                result = await self._request(command)
                out[name] = result if result is not None else []
            except Exception as exc:  # noqa: BLE001 - registry is optional
                out[name] = {"error": type(exc).__name__}
                log.debug("registry %s unavailable: %s", name, exc)
        self._registries_cache = out
        entities = out.get("entities")
        if isinstance(entities, list):
            self._entity_meta = self._build_entity_meta(out)
            return True
        # A failed entity-registry fetch must not wipe the metadata we already
        # have (a mid-run refresh failure is retried later; the previously
        # known platforms stay authoritative meanwhile).
        return False

    async def _refresh_registries(self) -> bool:
        """Mid-run registry reload (dev.43).

        Returns True when the entity registry was fetched.  Never raises: a
        failed refresh is swallowed and the next unknown entity retries.
        """
        try:
            ok = await self._load_registries()
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - registry refresh is best effort
            log.debug("mid-run registry refresh failed: %s", exc)
            return False
        self._registry_refresh_last_at = time.monotonic()
        return ok

    def _remember_registry_refresh_attempt(self, entity_ids: Iterable[str]) -> None:
        for entity_id in entity_ids:
            if len(self._registry_refresh_attempted) >= REGISTRY_REFRESH_ATTEMPTED_MAX:
                self._registry_refresh_attempted.clear()
            self._registry_refresh_attempted.add(entity_id)

    def _defer_unknown_event(
        self,
        entity_id: str,
        new_state: dict[str, Any],
        old_state: dict[str, Any] | None,
        fired_at: Any,
    ) -> bool:
        """Hold an unknown entity's event while the registries refresh.

        Returns False when the deferral queue is full (the caller then processes
        the event immediately rather than growing without bound).
        """
        if len(self._deferred_unknown_events) >= MAX_DEFERRED_UNKNOWN_EVENTS:
            return False
        self._deferred_unknown_events.append((entity_id, new_state, old_state, fired_at))
        self._ensure_registry_refresh()
        return True

    def _ensure_registry_refresh(self) -> None:
        task = self._registry_refresh_task
        if task is not None and not task.done():
            return
        task = asyncio.create_task(
            self._run_registry_refresh(), name="wattmosaic-ha-registry-refresh"
        )
        self._registry_refresh_task = task
        self._background.add(task)
        task.add_done_callback(self._background.discard)

    async def _run_registry_refresh(self) -> None:
        """Coalesced background registry refresh + replay of deferred events.

        Runs as its own task so the reader loop keeps resolving ``_request``
        futures (awaiting ``_request`` inline from the reader loop deadlocks).
        """
        try:
            while self._deferred_unknown_events:
                if self._stopping or self._ws is None:
                    break
                last = self._registry_refresh_last_at
                if last is not None:
                    wait = self._registry_refresh_min_interval_s - (time.monotonic() - last)
                    if wait > 0:
                        await asyncio.sleep(wait)
                if self._stopping or self._ws is None:
                    break
                cycle_ids = {item[0] for item in self._deferred_unknown_events}
                ok = await self._refresh_registries()
                if ok:
                    self._remember_registry_refresh_attempt(cycle_ids)
                deferred, self._deferred_unknown_events = self._deferred_unknown_events, []
                for entity_id, new_state, old_state, fired_at in deferred:
                    try:
                        await self._process_state(
                            entity_id,
                            new_state,
                            old_state,
                            fired_at,
                            refresh_checked=True,
                        )
                    except asyncio.CancelledError:
                        raise
                    except Exception as exc:  # noqa: BLE001 - one bad event never hurts
                        self.stats["malformed_skipped"] += 1
                        log.warning("skipping malformed deferred HA event: %s", exc)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - refresh must never kill ingestion
            log.debug("mid-run registry refresh task failed: %s", exc)
        finally:
            if self._registry_refresh_task is asyncio.current_task():
                self._registry_refresh_task = None
            if self._stopping or self._ws is None:
                # Orphaned deferrals would never be replayed after a teardown.
                self._deferred_unknown_events.clear()

    @staticmethod
    def _build_entity_meta(registries: dict[str, Any]) -> dict[str, dict[str, Any]]:
        devices = {
            d.get("id"): d
            for d in registries.get("devices", [])
            if isinstance(d, dict) and d.get("id")
        }
        meta: dict[str, dict[str, Any]] = {}
        for entry in registries.get("entities", []):
            if not isinstance(entry, dict) or not entry.get("entity_id"):
                continue
            device = devices.get(entry.get("device_id"), {})
            meta[entry["entity_id"]] = {
                "device_id": entry.get("device_id"),
                "device_name": device.get("name_by_user") or device.get("name"),
                "name": entry.get("name") or entry.get("original_name"),
                "entity_category": entry.get("entity_category"),
                "disabled_by": entry.get("disabled_by"),
                "platform": entry.get("platform"),
            }
        return meta

    # -- request/response ------------------------------------------------- #
    async def _request(
        self, msg_type: str, *, _timeout_s: float | None = None, **kwargs: Any
    ) -> Any:
        if msg_type not in READ_ONLY_COMMANDS:
            # Defensive: the engine is read-only by construction.
            raise PermissionError(f"command {msg_type!r} is not permitted (read-only engine)")
        ws = self._ws
        if ws is None:
            raise ConnectionError("not connected")
        req_id = self._next_request_id
        self._next_request_id += 1
        loop = asyncio.get_running_loop()
        fut: asyncio.Future[Any] = loop.create_future()
        self._pending[req_id] = fut
        # ``_timeout_s`` is a transport concern, not part of the HA command; it is
        # consumed here so it can never reach ``payload``.
        payload = {"id": req_id, "type": msg_type, **kwargs}
        await ws.send(json.dumps(payload))
        try:
            timeout = self.request_timeout_s if _timeout_s is None else float(_timeout_s)
            return await asyncio.wait_for(fut, timeout)
        finally:
            self._pending.pop(req_id, None)

    async def _reader_loop(self, ws: WebSocketLike) -> None:
        while True:
            try:
                msg = await self._recv_json(ws)
            except _ConnectionClosed as exc:
                # A close during shutdown is expected; do not surface it as an
                # error.  A close while running is reported by ``_run``.
                if not self._stopping:
                    log.info("Home Assistant websocket closed: %s", exc)
                return
            except asyncio.CancelledError:
                raise
            self.stats["frames_received"] += 1
            try:
                await self._dispatch(msg)
            except Exception as exc:  # noqa: BLE001 - malformed payload isolation
                self.stats["malformed_skipped"] += 1
                log.warning("skipping malformed HA frame: %s", exc)

    async def _dispatch(self, msg: dict[str, Any]) -> None:
        msg_type = msg.get("type")
        if msg_type == "result":
            req_id = msg.get("id")
            fut = self._pending.get(req_id) if isinstance(req_id, int) else None
            if fut is None or fut.done():
                return
            if msg.get("success"):
                fut.set_result(msg.get("result"))
            else:
                fut.set_exception(ConnectionError(f"HA command failed: {msg.get('error')}"))
            return
        if msg_type != "event":
            return
        event = msg.get("event")
        if not isinstance(event, dict):
            return
        self._last_event_at = parse_state_timestamp(event.get("time_fired")) or utcnow()
        if event.get("event_type") != "state_changed":
            return
        self.stats["events_received"] += 1
        data = event.get("data")
        if not isinstance(data, dict):
            self.stats["malformed_skipped"] += 1
            return
        await self._handle_event_data(data, event.get("time_fired"))

    async def _handle_event_data(self, data: dict[str, Any], fired_at: Any) -> None:
        entity_id = data.get("entity_id")
        if not isinstance(entity_id, str) or not entity_id:
            self.stats["malformed_skipped"] += 1
            return
        new_state = data.get("new_state")
        old_state = data.get("old_state")
        if new_state is None:
            # Entity removed; surface availability loss as an event.
            self._unavailable.add(entity_id)
            self._entity_state_kind[entity_id] = "missing"
            return
        if not isinstance(new_state, dict):
            self.stats["malformed_skipped"] += 1
            return
        await self._process_state(entity_id, new_state, old_state, fired_at)

    async def _handle_state(self, raw_state: dict[str, Any], *, initial: bool = False) -> None:
        entity_id = raw_state.get("entity_id")
        if not isinstance(entity_id, str) or not entity_id:
            raise ValueError("state without entity_id")
        await self._process_state(entity_id, raw_state, None, raw_state.get("last_updated"), initial=initial)

    async def _process_state(
        self,
        entity_id: str,
        new_state: dict[str, Any],
        old_state: dict[str, Any] | None,
        fired_at: Any,
        *,
        initial: bool = False,
        refresh_checked: bool = False,
    ) -> None:
        if not entity_allowed(entity_id, allow=self.allow_entities, deny=self.deny_entities):
            return
        if self._is_own_output(entity_id):
            # Never ingest WattMosaic's own estimates as if they were physical
            # measurements: that feeds predictions back into the model and
            # makes the output look like independent evidence.
            self.stats["own_entities_skipped"] += 1
            return
        if (
            not initial
            and not refresh_checked
            and self._ws is not None
            and not self._stopping
            and entity_id not in self._entity_meta
            and entity_id not in self._registry_refresh_attempted
            and self._defer_unknown_event(entity_id, new_state, old_state, fired_at)
        ):
            # Mid-run staleness (dev.43): an entity created after ``_prime``
            # has no registry platform yet, so pattern-only own detection
            # cannot rule out ``sensor.<slug>_power`` from the integration.
            # Hold this event until a coalesced background refresh answers;
            # never call ``_request`` inline here (the reader loop resolves
            # request futures, so awaiting one from here would deadlock).
            return
        attributes = new_state.get("attributes")
        if not isinstance(attributes, dict):
            attributes = {}

        # P1: capture the device-free HA event with top-level context.  The
        # context object is dropped by the legacy path (ha_source.py:1042,1185
        # in the pre-P1 tree); it lives at the top level of the HA state object,
        # not in attributes.  Set ``linked`` from ha_entity_links at observed_at.
        observed_at = (
            parse_state_timestamp(new_state.get("last_updated"))
            or parse_state_timestamp(new_state.get("last_changed"))
            or parse_state_timestamp(fired_at)
            or self._clock()
        )
        # A measurement endpoint's state change is a reading (physics), not an HA
        # context event: emitting it as an HA event as well turned every power
        # sample into an unlinked HA sub-event and flooded P5 with groups.
        reader_id = self.reader_for(entity_id)
        if reader_id is None:
            if not self._is_ha_event_source(entity_id, attributes, observed_at):
                self.stats["ha_events_filtered"] = self.stats.get("ha_events_filtered", 0) + 1
            elif initial:
                # ``_prime`` replays every current state on each connect or
                # reconnect.  Those rows describe where HA already is (their
                # ``last_updated`` can be days old), not a change that just
                # happened, so they are state for reader seeding -- never HA
                # event evidence.  Live state_changed frames (``initial=False``)
                # still emit even when HA carries an old ``last_updated``
                # through a reconnect race.
                self.stats["ha_events_primed"] = self.stats.get("ha_events_primed", 0) + 1
            else:
                await self._emit_ha_event(entity_id, old_state, new_state, observed_at)

        raw_value = new_state.get("state")
        value_text = raw_value.strip().lower() if isinstance(raw_value, str) else ""
        if value_text in ("unavailable", "unknown", "none", ""):
            self._unavailable.add(entity_id)
            if value_text == "unknown":
                self._entity_state_kind[entity_id] = "unknown"
            else:
                self._entity_state_kind[entity_id] = "unavailable"
            return
        self._unavailable.discard(entity_id)
        self._entity_state_kind[entity_id] = "present"

        unit = canonical_unit(attributes.get("unit_of_measurement"))
        device_class = attributes.get("device_class")
        numeric = parse_float(raw_value)

        # ADR-0044: a declared companion entity (V/I/PF) is routed to its owning
        # reader's companion store.  It is never a reader and never emits a power
        # reading or an HA event; state changes here are O(1) bookkeeping only.
        companion_reader = self.companion_reader_for(entity_id)
        if companion_reader is not None:
            if self.companion_store is not None and numeric is not None:
                quantity = self._companion_quantity_of(entity_id)
                try:
                    self.companion_store.observe(
                        companion_reader,
                        voltage_v=numeric if quantity == "voltage_entity_id" else None,
                        current_a=numeric if quantity == "current_entity_id" else None,
                        power_factor=numeric if quantity == "power_factor_entity_id" else None,
                        observed_at=observed_at,
                    )
                except Exception:  # noqa: BLE001 - companion bookkeeping never breaks ingestion
                    log.debug("companion observation failed", exc_info=True)
            return

        is_power = unit in ("W", "kW") or device_class == "power"
        is_energy = unit in ("kWh", "Wh") or device_class == "energy"
        if numeric is not None and (is_power or (is_energy and self.include_energy)):
            # Z2: only the canonical P1 ReaderMeasurement is emitted.  The
            # removed 5 s solver's per-device event stream no longer exists.
            # dev.50: a power entity that is not a known measurement endpoint
            # (e.g. after an HA rename left a stale stored entity_id) must not
            # emit a canonical reading under a fabricated reader id.
            if is_power and reader_id is None:
                self.stats["unowned_power_skipped"] = (
                    self.stats.get("unowned_power_skipped", 0) + 1
                )
                return
            await self._emit_reading(
                entity_id, raw_value, unit, new_state, fired_at, initial=initial,
                reader_id=reader_id, allow_derived_reader=is_energy and not is_power,
            )
            return

    async def _emit_reading(
        self,
        entity_id: str,
        raw_value: Any,
        unit: str | None,
        new_state: dict[str, Any],
        fired_at: Any,
        *,
        initial: bool,
        reader_id: str | None = None,
        allow_derived_reader: bool = False,
    ) -> ReaderMeasurement | None:
        """Normalize one raw value into a canonical ReaderMeasurement (P1).

        A power sample is emitted only for an entity that resolves to a known
        measurement endpoint (dev.50).  Without one, an invented reader id can
        only produce a quarantined NO_REVISION reading or masquerade as a real
        reader; the HA-event path is the evidence for non-endpoints.  Energy
        entities keep the legacy derivation (``allow_derived_reader``) so their
        behaviour is unchanged.
        """
        normalizer = self._normalizer
        if normalizer is None:
            return None
        reader_id = reader_id or self.reader_for(entity_id)
        if reader_id is None:
            if not allow_derived_reader:
                return None
            reader_id = _ct_id_for(entity_id)
        observed_at = (
            parse_state_timestamp(new_state.get("last_updated"))
            or parse_state_timestamp(new_state.get("last_changed"))
            or parse_state_timestamp(fired_at)
            or self._clock()
        )
        received_at = self._clock()
        flags: list[QualityFlag] = []
        if initial:
            # Reconnect `_prime` replays get PRIMED and are delivered as seeds.
            flags.append(QualityFlag.PRIMED)

        self._sequence += 1
        result = normalizer.normalize(
            reader_id,
            raw_value=raw_value,
            unit=unit,
            observed_at=observed_at,
            received_at=received_at,
            sequence=self._sequence,
            flags=flags,
        )
        # Quarantined values are counted by the normalizer and never delivered.
        if result.deliverable:
            # ADR-0044: fill companion fields from the latest declared values
            # no more than 30 s older than the power sample; otherwise None.
            if self.companion_store is not None:
                v, i, pf = self.companion_store.values_at(reader_id, observed_at)
                reading = result.measurement
                if v is not None:
                    reading.voltage_rms_v = v
                if i is not None:
                    reading.current_rms_a = i
                if pf is not None:
                    reading.power_factor = pf
            self.stats["canonical_samples_emitted"] = (
                self.stats.get("canonical_samples_emitted", 0) + 1
            )
            await self._call(self._on_reading, result.measurement, "reading")
            return result.measurement
        return None

    def _is_ha_event_source(
        self, entity_id: str, attributes: Mapping[str, Any], at: datetime
    ) -> bool:
        """Whether this entity's state change is an HA event (not telemetry).

        The domain check is O(1) and runs first.  Outside the event domains an
        entity is an event source when it has an ``ha_entity_links`` link with
        a behavioural role; a link whose only roles are measurements
        (``power_measurement``/``energy_counter``, e.g. a smart plug's power
        sensor) declares a *reading*, not a device change, and its updates
        every few seconds must not become HA sub-events.
        """
        if is_event_domain(entity_id, attributes, self.ha_event_domains):
            return True
        try:
            roles = self._link_roles(entity_id, at)
        except Exception:  # noqa: BLE001 - a link lookup failure means "unlinked"
            log.debug("entity link lookup failed for %s", entity_id, exc_info=True)
            return False
        return any(role not in MEASUREMENT_LINK_ROLES for role in roles)

    def _is_linked(self, entity_id: str, at: datetime) -> bool:
        """True when the entity has any HA entity link valid at ``at``."""
        return bool(self._link_roles(entity_id, at))

    def _link_roles(self, entity_id: str, at: datetime) -> tuple[str, ...]:
        """Roles of the entity's links valid at ``at`` (cached, see below)."""
        lookup = self._link_lookup
        if lookup is None:
            return ()
        # Cached for ``LINK_CACHE_TTL_S``: the lookup is a database read, and
        # running it inline for every HA state change (hundreds per minute on
        # a real install) stalled the asyncio loop that also serves /health.
        if lookup is not self._link_cache_owner:
            # A different link source (rebinding, a test swap): nothing cached
            # from the old one applies.
            self._link_cache.clear()
            self._link_cache_owner = lookup
        now = self._clock()
        cached = self._link_cache.get(entity_id)
        if cached is not None and abs((now - cached[0]).total_seconds()) < LINK_CACHE_TTL_S:
            return cached[1]
        roles = tuple(
            str(getattr(_link_field(link, "role"), "value", _link_field(link, "role")) or "unknown")
            for link in lookup.links_for_entity(entity_id, at) or ()
        )
        if len(self._link_cache) >= LINK_CACHE_MAX:
            self._link_cache.clear()
        self._link_cache[entity_id] = (now, roles)
        return roles

    async def _emit_ha_event(
        self,
        entity_id: str,
        old_state: dict[str, Any] | None,
        new_state: dict[str, Any],
        observed_at: datetime,
    ) -> None:
        """Build and deliver a device-free HAEvent with top-level context (P1)."""
        context = new_state.get("context")
        if not isinstance(context, dict):
            context = {}
        old_attributes = old_state.get("attributes") if isinstance(old_state, dict) else None
        new_attributes = new_state.get("attributes") if isinstance(new_state, dict) else None
        before = dict(old_attributes) if isinstance(old_attributes, dict) else {}
        after = dict(new_attributes) if isinstance(new_attributes, dict) else {}
        attributes_delta = {
            key: value for key, value in after.items() if before.get(key) != value
        }
        event = HAEvent.make(
            entity_id=entity_id,
            observed_at=observed_at,
            received_at=self._clock(),
            from_state=(
                str(old_state.get("state"))
                if isinstance(old_state, dict) and old_state.get("state") is not None
                else None
            ),
            to_state=(
                str(new_state.get("state"))
                if new_state.get("state") is not None
                else None
            ),
            attributes_delta=attributes_delta,
            context_id=context.get("id"),
            context_parent_id=context.get("parent_id"),
            context_user_id=context.get("user_id"),
            linked=self._is_linked(entity_id, observed_at),
        )
        self.stats["ha_events_emitted"] = self.stats.get("ha_events_emitted", 0) + 1
        if not event.linked and self.candidate_ring is not None:
            self.candidate_ring.add(event, now=self._clock())
        await self._call(self._on_ha_event, event, "ha_event")

    @staticmethod
    def _level_changed(
        old_state: dict[str, Any] | None, new_state: dict[str, Any] | None
    ) -> bool:
        """True when only the reported output level moved.

        Compared as parsed fractions, not raw attribute numbers, so a change of
        representation (``brightness: 255`` → ``brightness_pct: 100``) is not two
        events about the same 100 %.  Either side missing a level yields ``False``:
        "was not reported" is not a change to a known value.
        """
        if not isinstance(old_state, dict) or not isinstance(new_state, dict):
            return False
        before = level_from_attributes(old_state.get("attributes"))
        after = level_from_attributes(new_state.get("attributes"))
        return before is not None and after is not None and before != after

    async def _call(self, callback: Callable[[Any], Any] | None, payload: Any, kind: str) -> None:
        if callback is None:
            return
        try:
            result = callback(payload)
            if inspect.isawaitable(result):
                await result
        except Exception:  # noqa: BLE001 - consumer errors must not kill ingestion
            self.stats["callbacks_failed"] += 1
            log.exception("ingestion %s callback failed", kind)


async def smoke_test(seconds: float = 30.0) -> dict[str, Any]:
    """Manual, passive smoke test against the configured real HA.

    Read-only: subscribes to state changes and counts normalized samples.  It
    never issues a service call and never writes to the database.
    """

    from ..config.settings import EngineConfig

    config = EngineConfig.from_env()
    problems = [p for p in config.validate() if "token" not in p]
    if problems:
        raise SystemExit("configuration invalid: " + "; ".join(problems))

    source = HASource.from_config(config)
    await source.start()
    connected = await source.wait_connected(timeout=20.0)
    await asyncio.sleep(max(1.0, seconds))
    result = {
        "connected": connected,
        "ha_url": config.ha_url,
        "last_event_at": source.last_event_at.isoformat() if source.last_event_at else None,
        "stats": dict(source.stats),
    }
    await source.stop()
    return result


def _main() -> None:
    parser = argparse.ArgumentParser(description="Passive WattMosaic HA ingestion smoke test (read-only)")
    parser.add_argument("--seconds", type=float, default=30.0)
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO)
    print(json.dumps(asyncio.run(smoke_test(args.seconds)), indent=2, default=str))


if __name__ == "__main__":  # pragma: no cover - manual tool
    _main()


__all__ = [
    "BACKOFF_BASE_S",
    "BACKOFF_MAX_S",
    "ConnectionState",
    "HASource",
    "READ_ONLY_COMMANDS",
    "compute_backoff",
    "smoke_test",
]
