"""Turn correlation evidence into v3 device placements (ADR-0024, contract 3.0).

:mod:`wattmosaic_engine.ingestion.correlation` answers *which CT row a switch is
on* as a confidence-ranked list of hypotheses.  This module is the only place
that turns that answer into something the engine acts on, and it is deliberately
a separate step for three reasons:

1. **Acceptance is not a side effect.**  Correlation is pure and tests can read
   its verdict without a database.  Placement is a write, so it stays behind an
   explicit call the facade makes only when the user opted in.
2. **Conflicts must be reportable, not silently dropped.**  A reader already
   owned by a single-subject declaration cannot hold a second device (the
   circuit would be counted twice).  Returning the reason lets the UI tell the
   user exactly which endpoint to change instead of pretending nothing happened.
3. **User knowledge always wins.**  An entity a person already linked is never
   rewritten by a guess, however good the correlation looked.

Ranking instead of gating means one more decision lives here: a hypothesis has to
clear the **auto-place floor** (:data:`AUTO_PLACE_FLOOR`) before it may become a
device, or every weak pairing would.  A hypothesis below it is still reported
with its rank, so the UI can say "best match 0.62, below your floor" rather than
"nothing".

What an applied placement writes
--------------------------------
Only v3 rows, each marked as an inference so nothing downstream mistakes it for
a person's assertion:

* a :class:`~wattmosaic_engine.contracts.PhysicalDevice` with a stable id derived
  from the entity id (:func:`auto_device_id`);
* a ``load_state`` :class:`~wattmosaic_engine.contracts.HaEntityLink` from the
  fixture's entity to that device, ``declared_by="discovery"``;
* a CANDIDATE / INFERRED :class:`~wattmosaic_engine.contracts.MappingEdge` from
  the device to the reader it was observed on, ``declared_by="auto_placement"``
  (:func:`mapping_edges_for_plan`).
"""

from __future__ import annotations

import re
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime

from wattmosaic_engine.contracts import (
    ConfidenceVectorV3,
    EdgeEvidence,
    HaEntityLink,
    HaEntityRole,
    MappingEdge,
    Observability,
    PhysicalDevice,
    TopologyEdgeState,
)
from wattmosaic_engine.ingestion.correlation import (
    CONTAINMENT_RIVAL_FLOOR,
    CorrelationReport,
    EntityObservation,
    SwitchMatch,
    _dimming_curve,
)

#: Prefix for a device this module creates, so a reader can tell a correlated
#: fixture from a declared device without consulting any other store.
AUTO_DEVICE_PREFIX = "dev_auto_"

#: The auto-place floor (design doc OPEN-1).  Ranking scores every hypothesis,
#: so the *write* needs one threshold or every weak hypothesis becomes a device.
#: A hypothesis at or above this confidence may be placed; a weaker one is
#: reported with its rank and left alone.  It is the default of
#: :func:`plan_placements`' ``min_confidence`` parameter, never a module-level
#: switch: a caller that has a reason to accept weaker evidence says so itself.
#:
#: The value is imported rather than repeated: "this evidence would be worth
#: placing on its own" is the same judgement the measurement layer needs when it
#: decides whether a contained row is a rival hypothesis or noise inside its
#: container (design §8a R-6, :data:`...ingestion.correlation.CONTAINMENT_RIVAL_FLOOR`),
#: and two declarations of one number drift.
AUTO_PLACE_FLOOR = CONTAINMENT_RIVAL_FLOOR

#: Reader roles (see :func:`reader_roles`).  Only a ``branch`` reader may hold
#: a placed fixture; a ``main`` reader sees the whole installation.
ROLE_MAIN = "main"
ROLE_BRANCH = "branch"
ROLE_OTHER = "other"

_SLUG_RE = re.compile(r"[^a-z0-9]+")


@dataclass(slots=True, frozen=True)
class Placement:
    """One accepted correlation, ready to be written."""

    device_id: str
    entity_id: str
    reader_id: str
    #: The measured on-step of the fixture, in watts (always positive).
    on_w: float
    #: Measured ``(level, fraction_of_full_on)`` points for a dimmer, or ``None``.
    dimming_curve: tuple[tuple[float, float], ...] | None = None
    #: Human-readable justification.  Shown, never parsed.
    evidence: tuple[str, ...] = field(default_factory=tuple)
    #: Display name the state snapshot reported for this fixture.  ``None`` means
    #: no name was supplied -- the device then keeps its id as its name.
    name: str | None = None
    #: The ranked hypothesis this placement came from.  Kept so a caller can
    #: report the components without re-deriving them.  ``None`` only for a
    #: hand-built placement (a fixture written by a test, not by evidence).
    match: SwitchMatch | None = None

    @property
    def confidence(self) -> ConfidenceVectorV3 | None:
        """The ranked components as a :class:`ConfidenceVectorV3`, or ``None``.

        There is deliberately no scalar here: the single ranking number stays a
        sort key inside the discovery layer (ADR-0007, DEC-24 forbid a blended
        scalar in a contract).
        """
        return None if self.match is None else confidence_vector_for_match(self.match)


@dataclass(slots=True, frozen=True)
class PlacementPlan:
    """What auto placement would do, and why it declines the rest."""

    accepted: tuple[Placement, ...] = field(default_factory=tuple)
    #: ``entity_id -> reason`` for candidates that were refused.
    refused: Mapping[str, str] = field(default_factory=dict)
    #: ``entity_id -> best ranked hypothesis`` for every entity the ranking
    #: scored, placed or not.  This is what lets a caller say "best match
    #: 0.62, below your auto-place floor" instead of "nothing" (design §4.1).
    ranked: Mapping[str, SwitchMatch] = field(default_factory=dict)
    #: ``entity_id -> reason`` for an entity that is *still* unresolved: the
    #: ranking scored it but no hypothesis cleared the auto-place floor.  An
    #: entity that was placed is never listed here, and one whose best match
    #: cleared the floor but was refused for a double-count guard is reported
    #: in :attr:`refused` instead -- those are two different facts.
    unresolved: Mapping[str, str] = field(default_factory=dict)

    def device_ids(self) -> tuple[str, ...]:
        return tuple(p.device_id for p in self.accepted)


def auto_device_id(entity_id: str) -> str:
    """Stable device id for a fixture, derived only from its entity id.

    Stable is the point: the same switch must map to the same device across
    restarts, or every re-run would create a second device for the same lamp.
    """
    stem = str(entity_id).strip()
    domain, _, object_id = stem.partition(".")
    basis = object_id if domain and object_id else stem
    slug = _SLUG_RE.sub("_", basis.lower()).strip("_")
    return f"{AUTO_DEVICE_PREFIX}{slug or 'fixture'}"


def reader_roles(endpoints: Collection[object]) -> dict[str, str]:
    """``endpoint_id -> role`` for v3 measurement endpoints.

    A panel-main endpoint or a ``panel_feed`` scope is ``main``; any other CT is
    a ``branch`` (a circuit row a fixture may sit on); everything else (plugs,
    appliance monitors, virtual readers) is ``other``.
    """

    def _text(value: object) -> str:
        return str(getattr(value, "value", value) or "")

    out: dict[str, str] = {}
    for endpoint in endpoints:
        get = endpoint.get if isinstance(endpoint, Mapping) else (
            lambda key, _e=endpoint: getattr(_e, key, None)
        )
        endpoint_id = get("endpoint_id")
        if not endpoint_id:
            continue
        kind = _text(get("kind"))
        scope = _text(get("scope"))
        if kind == "panel_main" or scope == "panel_feed":
            out[str(endpoint_id)] = ROLE_MAIN
        elif kind == "ct":
            out[str(endpoint_id)] = ROLE_BRANCH
        else:
            out[str(endpoint_id)] = ROLE_OTHER
    return out


def relative_dimming_curve(
    curve: tuple[tuple[float, float], ...],
) -> tuple[tuple[float, float], ...] | None:
    """Express measured watts as a ``fraction_of_full_on`` curve.

    The largest measured point becomes "full on" and every other point is
    expressed relative to it.  Returns ``None`` when the curve cannot describe a
    ratio -- a single point, a non-positive maximum, or levels outside
    ``(0, 1]``.  A malformed curve is dropped rather than repaired, because a
    repaired curve would report a shape that was never measured.
    """
    points = [
        (float(level), float(watts))
        for level, watts in curve
        if 0.0 < float(level) <= 1.0 and float(watts) > 0.0
    ]
    if len(points) < 2:
        return None
    top = max(watts for _, watts in points)
    if top <= 0.0:
        return None
    return tuple(sorted((level, min(watts / top, 1.0)) for level, watts in points))


def confidence_vector_for_match(match: SwitchMatch) -> ConfidenceVectorV3:
    """Map one ranked hypothesis onto the seven-component contract vector.

    Design doc §4.3 names the mapping; it is one-way and lossless for the five
    components the ranking measures.  ``model_fit`` and ``freshness`` stay
    ``None`` because the ranking never assesses them -- absent is ``None``,
    never a fabricated number (HB §18).

    ``identifiability`` is ``None`` when the match is a tie
    (:attr:`SwitchMatch.tied_with`) or an uncorroborated containment
    (:attr:`SwitchMatch.containment_open`).  The history then names several rows
    the load could be on and does not identify one of them, so reporting
    ``specificity`` here -- which stays high precisely because the tied rows'
    steps cancel out of its median -- would be a confidence nobody measured
    (design §8a R-3, R-6, DEC-19).
    """
    return ConfidenceVectorV3(
        measurement_quality=_unit(match.strength),
        event_association=_unit(match.response_rate),
        topology_consistency=_unit(match.agreement),
        identifiability=None if not match.identifiable else _unit(match.specificity),
        sample_coverage=_unit(match.corroboration),
    )


def _unit(value: float) -> float | None:
    """Clamp one ranked component into the contract's ``[0, 1]`` or drop it."""
    number = float(value)
    if number != number:  # NaN
        return None
    return min(1.0, max(0.0, number))


def _anchored_by_role(
    match: SwitchMatch,
    *,
    readers: Mapping[str, str],
) -> bool:
    """True when declared reader roles explain an uncorroborated containment pair.

    A relation measured from watts alone is ambiguous between a hierarchy and a
    scene (design §8a R-6).  Roles are the one piece of real topology the
    planner holds, and they settle it in two ways:

    * **this row is the whole installation.**  A ``main``/``panel_feed`` row
      contains every branch by declaration, so its step being larger carries no
      information about *which* branch the fixture is on.  Returning ``True``
      here lets the ordinary role gate refuse it with its own truthful reason
      ("measures the whole installation") instead of the generic ambiguity one;
    * **the row that contains this one is the whole installation.**  Then this
      row is a branch inside a declared aggregate and the relation really is a
      hierarchy: the main row sums loads the branch does not carry, and placing
      the fixture on the branch at its own step is correct.

    A pair of branch rows is *not* anchored: two branch circuits switched by one
    scene look exactly like a parent and child, and no declared value separates
    them.
    """
    if readers.get(match.ct_id) == ROLE_MAIN:
        return True
    return any(readers.get(ct_id) == ROLE_MAIN for ct_id in match.contained_by)


def _placeable(ct_id: str, *, readers: Mapping[str, str]) -> bool:
    """True when the planner may ever write a fixture on ``ct_id``.

    This is the role gate of :func:`plan_placements` steps 3-4 in one predicate:
    the row has to be declared (a row absent from ``readers`` cannot be checked,
    so it is never assumed placeable) and it has to be a ``branch`` circuit.  A
    ``main``/``panel_feed`` row measures the whole installation and a plug or
    appliance monitor is not a circuit, so neither can hold a fixture -- and
    neither can be credited one (the nested-CT double count, design §8a R-3).

    It exists so "a row that cannot be placed is not a rival" is one rule rather
    than a special case per refusal: the tie path prunes with it before calling
    a tie ambiguous, and the role gate below refuses with the same predicate's
    words.
    """
    return readers.get(ct_id) == ROLE_BRANCH


def _role_phrase(ct_ids: Sequence[str], *, readers: Mapping[str, str]) -> str:
    """Human-readable reason a set of rows cannot be placed, for the evidence.

    Shown, never parsed.  A row the planner is barred from writing is barred for
    one of three reasons and they read very differently to a person ("measures the
    whole installation" is the two-CT install; "no longer exists" is a stale
    report), so the phrase names the role from ``readers`` rather than saying
    "not placeable".
    """
    parts: list[str] = []
    for ct_id in ct_ids:
        role = readers.get(ct_id)
        if role is None:
            parts.append(f"{ct_id!r} (no longer exists)")
        elif role == ROLE_MAIN:
            parts.append(f"{ct_id!r} (the declared whole-installation row)")
        else:
            parts.append(f"{ct_id!r} (not a load row)")
    return ", ".join(parts)


def _tie_closure(
    best: SwitchMatch,
    hypotheses: Sequence[SwitchMatch],
) -> tuple[str, ...]:
    """Every row that moved identically with ``best``, following the relation.

    The tie is measured pairwise, and pairwise agreement is not transitive: with
    real jitter two rows can each agree with a third while disagreeing with each
    other by more than the tolerance.  Pruning has to see the whole group, or a
    chain could be split by removing one row and leave two rows that still cannot
    be told apart looking like a single answer (design §8a R-3).
    """
    ties: dict[str, tuple[str, ...]] = {item.ct_id: item.tied_with for item in hypotheses}
    seen = [best.ct_id]
    pending = [best.ct_id]
    while pending:
        for rival in ties.get(pending.pop(), ()):
            if rival not in seen:
                seen.append(rival)
                pending.append(rival)
    return tuple(seen)


def _ranked_matches_for_entity(
    report: CorrelationReport,
) -> dict[str, tuple[SwitchMatch, ...]]:
    """``entity_id -> its hypotheses`` in the report's own descending order.

    ``CorrelationReport.matches`` is already sorted by confidence; grouping
    preserves that order per entity, so the first hypothesis for an entity is
    its best one.
    """
    grouped: dict[str, list[SwitchMatch]] = {}
    for match in report.matches:
        grouped.setdefault(match.entity_id, []).append(match)
    return {entity_id: tuple(items) for entity_id, items in grouped.items()}


def plan_placements(
    *,
    report: CorrelationReport,
    readers: Mapping[str, str],
    user_entities: Collection[str] = (),
    owned_readers: Mapping[str, str] | None = None,
    labels: Mapping[str, str] | None = None,
    min_confidence: float = AUTO_PLACE_FLOOR,
    observations: Sequence[EntityObservation] = (),
) -> PlacementPlan:
    """Decide which ranked hypotheses may become devices.

    The input is :attr:`CorrelationReport.matches` -- the confidence-ranked list,
    already sorted by descending confidence -- and never ``report.candidates``.
    There is exactly **one** code path: a caller that passes a report with no
    ranked hypotheses gets an empty plan, not a fallback to the gate path.  Two
    sources of truth would drift (HB §16).

    For each entity, its best hypothesis (the first, because the list is sorted)
    is placed only when **all** of these hold, in this order:

    0. **the hypothesis is identifiable** -- ``match.identifiable``.  Two
       measurements make a match non-identifiable, and neither is a question of
       degree, so lowering the floor can never make either placeable:

       * a **tie** (``tied_with``) -- several readers moved *identically*, so one
         event cannot say which of them carries the load: a parent reader and the
         child reader inside it both see the same step, and writing either one is
         the nested-CT double count the repository forbids (CLAUDE.md invariants,
         design §8a R-3, DEC-10, DEC-19);
       * an **open containment** (``containment_open``) -- readers stepped by
         *different* amounts, which from watts alone is either a real hierarchy
         or two independent circuits switched by one scene.  Only a declared
         ``main``/``panel_feed`` anchor settles it (design §8a R-6);

       A tie is a set of *candidate rows*, though, and step 3 bars some rows
       outright.  So before the tie is called ambiguous, the rows the planner
       could never write (:func:`_placeable`: undeclared, ``main``/``panel_feed``,
       or ``other``) are pruned from it.  One placeable row left means the tie was
       never a choice between usable hypotheses -- the ordinary two-CT install,
       where a ``main`` clamp and the ``branch`` inside it move together -- and
       the branch places at its own measured watts.  Two or more placeable rows
       keep the refusal verbatim: that is R-3's guarantee.  So does a tie no
       declared role explains -- nothing can be pruned there, so the ordinary
       refusal stands rather than a guess.  ``correlate`` still reports the tie
       either way; it reads no roles (DEC-19);

    1. **the auto-place floor** -- ``confidence >= min_confidence``.  A weaker
       hypothesis is ranked and reported, never written (OPEN-1);
    2. **the reader still exists** in ``readers``;
    3. **the reader is a branch row** -- a ``main`` row sees the whole
       installation, and a plug or appliance monitor is not a circuit a fixture
       can be placed on;
    4. **the reader is not owned** by a single-subject declaration
       (``owned_readers``: reader id -> the subject it measures);
    5. **the entity is not already linked by a person** (``user_entities``);
    6. **the measured watts are positive** -- a transition that moved no measured
       power is not evidence of a load.

    Every entity the ranking scored appears in :attr:`PlacementPlan.ranked` with
    its best hypothesis, placed or refused, so a caller can show the ranked
    candidate even when nothing was written.

    ``min_confidence`` is the single configurable auto-place floor; its default
    is :data:`AUTO_PLACE_FLOOR`.  ``observations`` is the same transition set
    ``report`` was built from, and is used only to recover the measured dimming
    curve for a placed fixture.  Omitting it costs a dimmer its curve, never its
    placement.
    """
    owned = dict(owned_readers or {})
    known_entities = set(user_entities)
    label_for = labels or {}
    by_entity = _ranked_matches_for_entity(report)
    accepted: list[Placement] = []
    refused: dict[str, str] = {}
    ranked: dict[str, SwitchMatch] = {}
    unresolved: dict[str, str] = {}

    for entity_id, hypotheses in by_entity.items():
        best = hypotheses[0]
        ranked[entity_id] = best
        reader_id = best.ct_id
        tied_note: str | None = None

        if best.tied_with:
            # Not a weaker answer -- an *undecided* one.  Several readers moved
            # identically on the same transitions (a parent row contains the child
            # row it is compared with), so the history does not say which one the
            # load is on.  Placing any of them is the nested-CT double count this
            # module exists to prevent, and the user can declare the wiring by
            # hand.  Reported as both refused (this run declined to write it) and
            # unresolved (the evidence does not identify a row).
            #
            # But a tie is a set of *candidate rows*, and a row the planner is
            # forbidden to write was never a candidate: the commonest install is
            # one ``main``/``panel_feed`` clamp plus one ``branch`` clamp, and the
            # branch inside the feed moves by exactly the feed's watts, so the two
            # tie on every fixture on that branch.  The ``main`` row can never hold
            # a fixture (step 3 refuses it by name and its total is never
            # credited), so pruning it leaves one hypothesis and no ambiguity --
            # the same pruning ``_anchored_by_role`` already applies to an open
            # containment pair (design §8a R-3).
            #
            # The pruning is driven by ``readers`` and nothing else, and the two
            # cases with nothing to prune are both left exactly as they were: with
            # no roles declared nothing is placeable and the ordinary role refusal
            # below stands (no guess); with two placeable rows the R-3 refusal is
            # reproduced verbatim.  That is the guarantee this must not weaken.
            candidates = _tie_closure(best, hypotheses)
            placeable = [ct_id for ct_id in candidates if _placeable(ct_id, readers=readers)]
            # A tie no *declared* role explains is not pruned at all: this is the
            # one case where the old refusal is the whole answer, and it must not
            # be replaced by a role message about a row nobody described.
            declared = any(ct_id in readers for ct_id in candidates)
            if len(placeable) > 1 or not declared:
                # R-3 unchanged: two or more rows that could carry the load moved
                # identically, so the history genuinely does not identify one.
                rivals = ", ".join(repr(ct_id) for ct_id in candidates[1:])
                reason = (
                    f"CT rows {reader_id!r} and {rivals} moved identically on the same "
                    "transitions, so this evidence cannot tell which of them carries "
                    "the load; declare the wiring by hand"
                )
                unresolved[entity_id] = reason
                refused[entity_id] = reason
                continue
            # The top match is broken alphabetically, so the row that survives the
            # prune is often *not* ``hypotheses[0]``: a ``main`` row can sort ahead
            # of the very branch that is the answer.  Place on the surviving row's
            # own match, at its own step -- never the pruned row's number, which is
            # the whole-installation aggregate this gate exists to keep out.
            survivor = next((item for item in hypotheses if item.ct_id in placeable), None)
            if len(placeable) == 1 and survivor is not None:
                best = survivor
                ranked[entity_id] = best
                reader_id = best.ct_id
                unplaceable = [ct_id for ct_id in candidates if ct_id not in placeable]
                tied_note = (
                    "the tied rival "
                    f"{_role_phrase(unplaceable, readers=readers)} moved identically on "
                    "the same transitions, but a row that cannot be placed is not a rival"
                )
            # Otherwise nothing in the tie can be placed at all, and the flow falls
            # through to the ordinary role gate, which refuses with the truthful
            # reason for this row ("measures the whole installation" / "is not a
            # load row") instead of an ambiguity between rows that are all barred.

        if best.containment_open and not _anchored_by_role(best, readers=readers):
            # Two rows stepped by *different* watts on the same transitions.  That
            # is either a real hierarchy (a parent that carries the child plus a
            # sibling) or two independent circuits switched by one scene, and from
            # watts alone -- which is all ``correlate`` sees -- the two are
            # indistinguishable (design §8a R-6).  Indistinguishable evidence is
            # refused with both rows named rather than resolved by a confident
            # pick, because the *smaller* row is the more specific one and would
            # otherwise be credited with a scene-mate's circuit.
            rivals = ", ".join(repr(ct_id) for ct_id in best.contained_by) or ", ".join(
                repr(ct_id) for ct_id in best.contained_readers
            )
            reason = (
                f"CT rows {reader_id!r} and {rivals} stepped by different amounts "
                "on the same transitions, which is either a parent circuit that "
                "carries this one or two independent circuits switched together; "
                "the evidence cannot tell which, so declare the wiring by hand"
            )
            unresolved[entity_id] = reason
            refused[entity_id] = reason
            continue

        if best.confidence < min_confidence:
            reason = (
                f"best match {best.confidence:.2f} on CT row {reader_id!r} is below "
                f"the auto-place floor of {min_confidence:.2f}; place it by hand "
                "if you trust it"
            )
            # Two facts, deliberately in two places: the fixture was *ranked*
            # and nothing cleared the floor (``unresolved``), and this run
            # *declined* to write it (``refused``, which is what the panel
            # renders for a fixture that was considered and left alone).
            unresolved[entity_id] = reason
            refused[entity_id] = reason
            continue
        role = readers.get(reader_id)
        if role is None:
            refused[entity_id] = f"CT row {reader_id!r} no longer exists"
            continue
        if role == ROLE_MAIN:
            refused[entity_id] = (
                f"CT row {reader_id!r} measures the whole installation; "
                "a fixture cannot be placed on a main row"
            )
            continue
        if role != ROLE_BRANCH:
            refused[entity_id] = f"CT row {reader_id!r} is not a load row"
            continue
        owner = owned.get(reader_id)
        if owner is not None:
            refused[entity_id] = (
                f"CT row {reader_id!r} is already owned by device {owner!r}; "
                "convert that endpoint to a shared circuit first"
            )
            continue
        if entity_id in known_entities:
            refused[entity_id] = "already configured by the user; left unchanged"
            continue
        if best.typical_w <= 0.0:
            refused[entity_id] = (
                "the measured step was not positive, so no load can be attributed"
            )
            continue
        accepted.append(
            Placement(
                device_id=auto_device_id(entity_id),
                entity_id=entity_id,
                reader_id=reader_id,
                on_w=float(best.typical_w),
                dimming_curve=_curve_for_entity(observations, entity_id, reader_id),
                evidence=(
                    f"best of {len(hypotheses)} ranked hypothesis"
                    f"{'' if len(hypotheses) == 1 else 'es'} at confidence "
                    f"{best.confidence:.2f}",
                    f"the row moved in the expected direction "
                    f"{best.agreement:.0%} of the times it was measured",
                    f"{best.response_rate:.0%} of its transitions moved this row",
                    f"measured {best.typical_w:.2f} W",
                    *((tied_note,) if tied_note else ()),
                ),
                name=label_for.get(entity_id) or None,
                match=best,
            )
        )

    return PlacementPlan(
        accepted=tuple(accepted),
        refused=refused,
        ranked=ranked,
        unresolved=unresolved,
    )


def _curve_for_entity(
    observations: Sequence[EntityObservation],
    entity_id: str,
    reader_id: str,
) -> tuple[tuple[float, float], ...] | None:
    """The relative dimming curve for one placed fixture, or ``None``.

    :class:`SwitchMatch` carries no curve: the ranking scores *whether* this row
    answered, and a per-level curve is a property of the transitions, not of the
    score.  So the curve is recovered from the same observations the report was
    built from, using the kernel's own ``_dimming_curve`` (a measured point per
    off-transition that reported a level) so the two cannot disagree about what
    a dimmer is.
    """
    mine = [item for item in observations if item.entity_id == entity_id]
    if not mine:
        return None
    return relative_dimming_curve(_dimming_curve(mine, reader_id))


def devices_for_plan(plan: PlacementPlan, *, created_at: datetime) -> tuple[PhysicalDevice, ...]:
    """The :class:`PhysicalDevice` rows an applied plan implies."""
    return tuple(
        PhysicalDevice(
            device_id=placement.device_id,
            name=placement.name or placement.device_id,
            origin="ha_device",
            created_at=created_at,
        )
        for placement in plan.accepted
    )


def links_for_plan(plan: PlacementPlan, *, valid_from: datetime) -> tuple[HaEntityLink, ...]:
    """One ``load_state`` link per placed fixture, marked as discovered."""
    return tuple(
        HaEntityLink(
            entity_id=placement.entity_id,
            target_kind="device",
            target_id=placement.device_id,
            role=HaEntityRole.LOAD_STATE,
            valid_from=valid_from,
            declared_by="discovery",
        )
        for placement in plan.accepted
    )


def mapping_edges_for_plan(
    plan: PlacementPlan,
    *,
    valid_from: datetime,
) -> tuple[MappingEdge, ...]:
    """Build the v3 :class:`MappingEdge` rows an applied plan implies.

    Auto placement is an inference, not a user declaration: every edge it
    writes is ``declared_by="auto_placement"`` and starts at CANDIDATE with
    INFERRED observability (HB §4.3 — one event never promotes an edge past
    CANDIDATE).
    """
    edges = [
        MappingEdge(
            mapping_edge_id=f"me::{placement.device_id}->{placement.reader_id}",
            subject_kind="device",
            subject_id=placement.device_id,
            endpoint_id=placement.reader_id,
            observability=Observability.INFERRED,
            lifecycle=TopologyEdgeState.CANDIDATE,
            declared_by="auto_placement",
            evidence=EdgeEvidence(
                support=len(placement.evidence),
                independent_causes=1,
            ),
            valid_from=valid_from,
        )
        for placement in plan.accepted
    ]
    return tuple(sorted(edges, key=lambda edge: edge.mapping_edge_id))


__all__ = [
    "AUTO_DEVICE_PREFIX",
    "AUTO_PLACE_FLOOR",
    "Placement",
    "PlacementPlan",
    "ROLE_BRANCH",
    "ROLE_MAIN",
    "ROLE_OTHER",
    "auto_device_id",
    "confidence_vector_for_match",
    "devices_for_plan",
    "links_for_plan",
    "mapping_edges_for_plan",
    "plan_placements",
    "reader_roles",
    "relative_dimming_curve",
]
