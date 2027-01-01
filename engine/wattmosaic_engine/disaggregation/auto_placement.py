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
from typing import Any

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
    CO_TOGGLE_S,
    CONTAINMENT_RIVAL_FLOOR,
    MIN_RESPONSE_W,
    CorrelationReport,
    EntityObservation,
    SwitchMatch,
    _dimming_curve,
    _finite_float,
    _median,
    _step,
    tie_tolerance_w,
)

from .group_fit import _co_toggle_groups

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

#: A ``light.*`` fixture declared on a non-lighting circuit is a class
#: contradiction.  The rule and its constants live in
#: :mod:`wattmosaic_engine.electrical.ct_class` so the planner, the runtime
#: adoption guard, the read layer and the repair pass share one predicate; the
#: names stay importable from here for callers and tests that already do.
from ..electrical.ct_class import (  # noqa: E402 - grouped with the constant block
    LIGHT_FIXTURE_DOMAIN as LIGHT_FIXTURE_DOMAIN,
)
from ..electrical.ct_class import (  # noqa: E402
    LIGHTING_READER_MARKERS as LIGHTING_READER_MARKERS,
)
from ..electrical.ct_class import (  # noqa: E402
    class_contradiction as _class_contradiction,
)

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
class PlacementGroupMember:
    """One fixture inside a group whose total was measured and whose part was not.

    ``estimated_w`` is **always** ``None``: the row moved once, by the group's
    sum, so no member's own draw was ever measured.  Absent is ``None``, never
    ``0`` (HB §18).
    """

    entity_id: str
    #: Always None: the row measured the sum, never the part (HB §18).
    estimated_w: float | None = None


@dataclass(slots=True, frozen=True)
class PlacementGroup:
    """Several fixtures that fire together on one row, as one measured load.

    A scene, a double-gang switch, a Zigbee group and a motion rule all move the
    row **once, by the members' sum**.  Nothing in the history can split that
    sum, so the honest answer is one group at the measured total, with every
    member's own wattage absent (HB §18, DEC-10, DEC-19).  Placing the members
    individually would credit the same step once per member -- the nested-CT
    double count (CLAUDE.md invariants).

    A group is evidence, never a device: no :class:`Placement` is written for a
    member, exactly as tier B's advisory groups never become devices.
    """

    reader_id: str
    #: The measured step on ``reader_id`` at the members' shared transitions.
    #: Never the sum of the members' own guesses -- that sum *is* the double
    #: count this class exists to prevent.
    total_w: float
    #: Every member, sorted by entity id so the output is reproducible.
    members: tuple[PlacementGroupMember, ...]
    #: Human-readable justification.  Shown, never parsed.
    evidence: tuple[str, ...] = field(default_factory=tuple)
    #: The shared step this total was derived from, when the group is a
    #: **residual**: a scene in which one or more members were also measured
    #: switching on their own.  Those members are placed individually at their own
    #: measured watts, so only the rest of the scene's step belongs to the group:
    #: ``total_w == residual_of_w - sum(placed members' own measured watts)``.
    #: ``None`` for the ordinary group, whose ``total_w`` *is* the measured step.
    #:
    #: Additive and never a second number: it records the measurement the residual
    #: was taken from, so a caller can explain the subtraction instead of
    #: presenting 60 W as if the row had ever moved by 60 W on its own.
    residual_of_w: float | None = None

    @property
    def member_entity_ids(self) -> tuple[str, ...]:
        """Member ids, sorted and stable, for the ``(device_1, device_2, ...)`` output."""
        return tuple(sorted(member.entity_id for member in self.members))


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
    #: Fixtures that fire together on one row, reported as one measured group.
    #: Additive: an empty tuple is the ordinary case, and a group is evidence
    #: only -- its members are never placed (see :class:`PlacementGroup`).
    groups: tuple[PlacementGroup, ...] = field(default_factory=tuple)

    def device_ids(self) -> tuple[str, ...]:
        return tuple(p.device_id for p in self.accepted)

    def group_for_entity(self, entity_id: str) -> PlacementGroup | None:
        """The group ``entity_id`` belongs to, or ``None`` when it is not grouped."""
        for group in self.groups:
            if entity_id in group.member_entity_ids:
                return group
        return None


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


def _declared_ancestors(ct_id: str, child_of: Mapping[str, str]) -> tuple[str, ...]:
    """``ct_id``'s declared ancestors, nearest first, for the ``child_of`` wiring.

    ``child_of`` maps a child reader to its declared parent, so a chain
    ``root > parent > child`` is ``{child: parent, parent: root}``.  Walking it
    gives the rows that contain ``ct_id`` by declaration -- the same transitive
    order :meth:`~wattmosaic_engine.electrical.topology_graph.TopologyGraph.ancestors`
    reads from the CONTAINS edges, kept here as a plain mapping so the planner
    needs no graph.  A cycle stops the walk rather than looping: a malformed
    declaration is not evidence about anything.
    """
    chain: list[str] = []
    seen = {ct_id}
    current = child_of.get(ct_id)
    while current is not None and current not in seen:
        chain.append(current)
        seen.add(current)
        current = child_of.get(current)
    return tuple(chain)


def _level_outer(
    observations: Sequence[EntityObservation],
    first: str,
    second: str,
) -> str | None:
    """Which of two rows reads **higher at every shared reading**, or ``None``.

    A row's *level* is its total power, not the step it took: a sub-panel clamp
    reads the whole sub-panel and the circuit clamp inside it reads a part, so at
    every instant the outer row is the larger of the two -- before a toggle,
    during it and after.  That is measured, and it is the one fact an equal-delta
    tie cannot supply: two rows that step by the same watts still sit at
    different levels, and the higher one is the container.

    Both edges of every observation are read, because a row is measured twice per
    transition and the level must hold across both.  Only readings **both** rows
    report are compared; a missing or non-finite value is not evidence.

    Strictness is deliberate.  A difference within :func:`tie_tolerance_w` of
    the larger level -- a bounded *absolute* number of watts, the same tolerance
    that decides whether two *steps* are telling the evidence apart -- is not an
    ordering, and one such reading anywhere makes the whole pair unordered.
    Equal levels (two identical branches) and levels that overlap across
    observations therefore return ``None``: the level rule never guesses a
    direction from noise.
    """
    first_higher = 0
    second_higher = 0
    for observation in observations:
        for levels in (observation.before_w, observation.after_w):
            left = _finite_float(levels.get(first)) if first in levels else None
            right = _finite_float(levels.get(second)) if second in levels else None
            if left is None or right is None:
                continue
            tolerance = tie_tolerance_w(max(abs(left), abs(right)))
            if left - right > tolerance:
                first_higher += 1
            elif right - left > tolerance:
                second_higher += 1
            else:
                return None
    if first_higher and not second_higher:
        return first
    if second_higher and not first_higher:
        return second
    return None


def _prune_declared_ancestors(
    placeable: Sequence[str],
    hypotheses: Sequence[SwitchMatch],
    child_of: Mapping[str, str],
    observations: Sequence[EntityObservation] = (),
) -> tuple[list[str], tuple[str, ...]]:
    """Drop the declared ancestors the **measured levels** place above a tied row.

    A tie is a set of rows that moved identically, and a declared parent/child
    edge says which of them is the specific one: the child sits *inside* the
    parent, so the parent's identical step is containment, not a second load
    (design §8a R-3).  Removing the declared ancestors leaves the child, which
    places at its own measured step -- never the ancestor's, which contains other
    circuits (the nested-CT double count, CLAUDE.md invariants).

    **Declaration says nested; the level says which way round.**  The two facts
    are independent and neither is sufficient:

    * without the declaration, two branch circuits switched by one scene also
      differ in level, so a level test alone would call siblings a hierarchy --
      that is the R-6 guard, and an undeclared pair therefore still refuses;
    * without the level, an equal-delta tie cannot tell a correct declaration
      (``{child: parent}``) from an inverted one (``{parent: child}``), because
      both order the pair and the deltas are identical.  That is why the previous
      version of this function anchored on "the row the evidence ranked first":
      it was safe against an inverted declaration, but the ranking breaks an
      equal-confidence tie on ``ct_id``, which has no relation to depth, so the
      same physical install placed or refused depending on how its endpoints were
      named.  :func:`_level_outer` removes that dependence.

    So, for every declared pair among the tied rows:

    * **levels agree with the declaration** (the declared ancestor reads higher
      at every shared reading): the pair is nested, the ancestor is pruned and
      the deeper row places at its own ``typical_w``;
    * **levels contradict it** (the declared ancestor is the *lower* row): the
      declaration is not evidence.  Nothing is pruned and the pair keeps the R-3
      refusal -- crediting either row would be a guess, and crediting the outer
      one is the double count this module exists to prevent;
    * **levels do not order the pair** (equal, overlapping, or within noise):
      the previous behaviour is kept -- prune only from the row the ranking
      chose -- so no new case is placed on a guess.

    The ancestor walk stays transitive: ``root > parent > child`` prunes every
    row the levels put above the deepest one, and only that row's own step is
    credited.

    Two unrelated rows that move together stay two survivors, so the R-3 refusal
    stands exactly as the guarantee requires.  No declaration means no pruning at
    all, however far apart the levels are.

    Returns the surviving rows and the ancestors that were removed, so the
    placement can say which row corroborated rather than carried.
    """
    if len(placeable) < 2 or not child_of:
        return list(placeable), ()
    survivors = set(placeable)
    anchor = next((item.ct_id for item in hypotheses if item.ct_id in survivors), None)
    if anchor is None:
        return list(placeable), ()
    prune: set[str] = set()
    contradicted = False
    for child in sorted(survivors):
        for ancestor in _declared_ancestors(child, child_of):
            if ancestor not in survivors:
                continue
            higher = _level_outer(observations, child, ancestor)
            if higher is None:
                # No measured ordering: keep the previous rule and prune only
                # from the row the ranking chose, so nothing new is placed on a
                # guess.
                if ancestor in _declared_ancestors(anchor, child_of):
                    prune.add(ancestor)
            elif higher == ancestor:
                # Declaration and level agree: the pair is nested, and the
                # ancestor's identical step is containment.
                prune.add(ancestor)
            else:
                # The declared ancestor reads *lower* than its declared child.
                # The wiring contradicts the measurement, so neither row is
                # identified and the R-3 refusal is the answer.
                contradicted = True
    if contradicted or not prune:
        return list(placeable), ()
    return (
        [ct_id for ct_id in placeable if ct_id not in prune],
        tuple(ct_id for ct_id in placeable if ct_id in prune),
    )


def _anchored_by_role(
    match: SwitchMatch,
    *,
    readers: Mapping[str, str],
    child_of: Mapping[str, str] | None = None,
) -> bool:
    """True when declared topology explains an uncorroborated containment pair.

    A relation measured from watts alone is ambiguous between a hierarchy and a
    scene (design §8a R-6).  Declared topology is the one piece of real structure
    the planner holds, and it settles the pair in three ways (the first two are
    reader roles, the third is a declared CONTAINS edge):

    * **this row is the whole installation.**  A ``main``/``panel_feed`` row
      contains every branch by declaration, so its step being larger carries no
      information about *which* branch the fixture is on.  Returning ``True``
      here lets the ordinary role gate refuse it with its own truthful reason
      ("measures the whole installation") instead of the generic ambiguity one;
    * **the row that contains this one is the whole installation.**  Then this
      row is a branch inside a declared aggregate and the relation really is a
      hierarchy: the main row sums loads the branch does not carry, and placing
      the fixture on the branch at its own step is correct;
    * **the declared wiring orders the pair.**  Two ordinary ``ct``/``branch``
      rows carry no role that separates them, so only an edge can: when a
      declared ``child_of`` chain makes one row the other's ancestor, the pair is
      a hierarchy and the deeper row is the circuit the fixture is on.  This is
      the third anchor, and it is one-way -- the declaration must order the pair
      *in the direction the containment was measured*, never resolve a pair the
      wiring leaves unordered.  A ``contained_by`` row that is not a declared
      ancestor is not anchored, so the pair still refuses.

    A pair of branch rows that no declaration orders is *not* anchored: two
    branch circuits switched by one scene look exactly like a parent and child,
    and no declared value separates them (design §8a R-3, R-6).
    """
    if readers.get(match.ct_id) == ROLE_MAIN:
        return True
    if any(readers.get(ct_id) == ROLE_MAIN for ct_id in match.contained_by):
        return True
    # Only a declared edge can order two branch rows.  ``contained_by`` is the
    # measured direction (those rows stepped by *more* on the same transitions),
    # so requiring **each of them** to be a declared ancestor is exactly "the
    # declaration orders the pair the way the watts did".  Every one, not any
    # one: a row that stepped more and was *not* declared leaves that pair
    # unordered, so the relation is still ambiguous and must still refuse.  And
    # the check runs one way only -- a top-ranked *container* whose contained row
    # is its declared child is not anchored, because placing on the container is
    # the nested-CT double count.
    containers = match.contained_by
    if not containers:
        return False
    ancestors = set(_declared_ancestors(match.ct_id, child_of or {}))
    return all(ct_id in ancestors for ct_id in containers)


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


def _non_lighting_refusal(
    entity_id: str,
    reader_id: str,
    reader_labels: Mapping[str, str | None],
) -> str | None:
    """Reason a light fixture cannot be placed on a declared non-lighting row.

    Only the fixture's HA domain is consulted (``light.*``), and only the
    **declared** reader metadata: the endpoint's display label (with the
    endpoint id) must include a lighting marker (``light``, ``lamp``,
    ``lighting``).  When the label is absent or blank the row is not classified
    at all -- the guard never guesses a circuit class from an id alone, so an
    install without declared labels keeps its previous behaviour.  Every other
    fixture domain (switches, binary sensors, ...) is left alone: a switch may
    legitimately control a lamp, and a plug row is already refused as a role.

    Returned as prose because the panel renders refusals verbatim, and as a
    refusal rather than ``unresolved`` because the ranking did identify the row.

    The classification itself lives in
    :func:`wattmosaic_engine.electrical.ct_class.class_contradiction` (dev.63
    item 406) so every caller agrees; only the planner's prose stays here.
    """
    label = _class_contradiction(entity_id, reader_id, reader_labels)
    if label is None:
        return None
    return (
        f"CT row {reader_id!r} is declared {label!r}, which is not a lighting "
        "circuit; a light fixture cannot be placed there automatically"
    )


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


def _solo_transitions(
    entity_id: str,
    *,
    members: Sequence[str],
    instants: Mapping[str, Sequence[datetime]],
) -> list[datetime]:
    """This entity's transitions that **no** co-member made at the same time.

    ``_shared_transitions`` answers "which instants did the group fire together",
    and its complement is the other half of the same measurement: at these
    instants this fixture switched and none of its scene-mates did, so whatever
    the row moved by was this fixture's own draw.

    Only the component's own members are compared against.  A fixture outside the
    group switching nearby would make an otherwise solo instant look shared, and
    the point of a solo instant is that it isolates *this* member.

    A transition is *not* evidence on its own -- the row still has to have moved
    (see :func:`_solo_step_w`).  Timing says "this instant could be solo"; the
    measurement decides whether it is.
    """
    shared = set(_shared_transitions(entity_id, members=members, instants=instants))
    return [at for at in instants.get(entity_id, ()) if at not in shared]


def _solo_step_w(
    entity_id: str,
    *,
    reader_id: str,
    members: Sequence[str],
    instants: Mapping[str, Sequence[datetime]],
    observations: Sequence[EntityObservation],
) -> float | None:
    """The watts this fixture drew when it switched **on its own**, or ``None``.

    This is the individual device's own measurement, and it is the number the
    user asked to be reported: a scene member that was also operated
    independently has a step nothing else explains, and discarding it because the
    same fixture also fires with a group would throw away real evidence.

    Only solo instants count, and only steps in the transition's own direction --
    the same rule :func:`_group_total_w` and
    :func:`~wattmosaic_engine.ingestion.correlation._measured_steps` apply.  A
    step the wrong way is a confounded instant (something else moved the row), and
    a missing or zero step is not a measurement at all: absent, never zero
    (HB §18, DEC-19).  The pool is the median, so one odd instant cannot move it.

    ``None`` means "this fixture's own draw was never measured", which is the
    ordinary scene member -- not "it draws nothing".
    """
    solo = set(
        _solo_transitions(entity_id, members=members, instants=instants)
    )
    if not solo:
        return None
    steps: list[float] = []
    for observation in observations:
        if observation.entity_id != entity_id or observation.at not in solo:
            continue
        delta = _step(observation.before_w, observation.after_w, reader_id)
        if delta is None:
            continue
        if delta * (1.0 if observation.was_on else -1.0) <= 0.0:
            continue
        steps.append(abs(delta))
    if not steps:
        return None
    watts = _median(steps)
    return watts if watts > 0.0 else None


@dataclass(slots=True)
class _GroupingDecisions:
    """What grouping decided about fixtures that end up *outside* its groups.

    The function returns a 2-tuple by contract (the groups, and the members whose
    shared step was never measured), and a direct caller reads exactly that.  Two
    by-products still have to reach :func:`plan_placements` without widening it:

    * ``solo_w`` -- members measured switching on their own, as
      ``entity_id -> (reader_id, watts)``.  They are placed at their own watts,
      never grouped, and the group keeps only the residual.
    * ``refused`` -- remainders that may not become a group at all because the
      residual is not positive.  That is *not* "the shared step was never
      measured", so it needs its own sentence rather than the unmeasured one.

    A plain out-parameter object keeps both facts explicit instead of smuggling
    them through a module global or a wider return shape.
    """

    solo_w: dict[str, tuple[str, float]] = field(default_factory=dict)
    refused: dict[str, str] = field(default_factory=dict)


def _co_toggle_instants(
    observations: Sequence[EntityObservation],
) -> dict[str, list[datetime]]:
    """``entity_id -> every instant it changed state``, ascending.

    :func:`~wattmosaic_engine.ingestion.correlation.observations_from_history`
    emits one observation per state *change*, so every observation's ``at`` is a
    transition instant.  This is the same discriminator
    :func:`~wattmosaic_engine.ingestion.correlation._withhold_co_toggling` uses;
    it is read here, not re-derived from watts.
    """
    out: dict[str, list[datetime]] = {}
    for observation in sorted(observations, key=lambda item: (item.entity_id, item.at)):
        out.setdefault(observation.entity_id, []).append(observation.at)
    return out


def _shared_transitions(
    entity_id: str,
    *,
    members: Sequence[str],
    instants: Mapping[str, Sequence[datetime]],
) -> list[datetime]:
    """This entity's transitions that land within ``CO_TOGGLE_S`` of a co-member's.

    A scene fires every member together, so the row's step at those instants is
    the *group's* step.  A member's solo transitions are deliberately excluded:
    they measured that fixture alone, and folding them into the group total would
    mix one fixture's watts into the scene's sum.

    Only the group's own members are compared against, never every fixture in the
    recording: a fixture outside the component that happened to fire near one
    transition would otherwise fold a stranger's watts into the total.
    """
    others = [
        at for other in members if other != entity_id for at in instants.get(other, ())
    ]
    return [
        at
        for at in instants.get(entity_id, ())
        if any(abs((at - other).total_seconds()) <= CO_TOGGLE_S for other in others)
    ]


def _instant_array(instants: Sequence[datetime]) -> Any:
    """One entity's transition instants as the float array tier B expects."""
    import numpy as np

    return np.array([at.timestamp() for at in instants], dtype=float)


def _group_total_w(
    members: Sequence[str],
    *,
    reader_id: str,
    instants: Mapping[str, Sequence[datetime]],
    observations: Sequence[EntityObservation],
) -> float | None:
    """The measured step on ``reader_id`` at the group's shared transitions.

    This is the one number a group may report, and it comes from the row itself:
    the median absolute step of the measured transitions the members made
    **together**.  It is never ``sum(member.typical_w)`` -- that sum is the
    double count restated (CLAUDE.md invariants, HB §18).

    Only steps in the transition's own direction are pooled, exactly as
    :func:`~wattmosaic_engine.ingestion.correlation._measured_steps` does for one
    fixture's score: a step the wrong way is a confounded instant (something else
    moved the row), and folding it into the total would report a mixture as the
    scene's draw.
    """
    shared = {
        entity_id: set(
            _shared_transitions(entity_id, members=members, instants=instants)
        )
        for entity_id in members
    }
    steps: list[float] = []
    for observation in observations:
        if observation.entity_id not in shared:
            continue
        if observation.at not in shared[observation.entity_id]:
            continue
        delta = _step(observation.before_w, observation.after_w, reader_id)
        if delta is None:
            continue
        if delta * (1.0 if observation.was_on else -1.0) <= 0.0:
            continue
        steps.append(abs(delta))
    if not steps:
        return None
    total = _median(steps)
    return total if total > 0.0 else None


def _placement_row(
    hypotheses: Sequence[SwitchMatch],
    *,
    readers: Mapping[str, str],
    child_of: Mapping[str, str] | None = None,
    observations: Sequence[EntityObservation] = (),
) -> SwitchMatch | None:
    """The hypothesis whose row :func:`plan_placements` would place on, if any.

    Grouping has to resolve the row the planner resolves, or the commonest install
    would never group anything: with a ``main`` clamp and the ``branch`` inside
    it, a scene on that branch moves both rows identically, so every member's
    best hypothesis is a **tie** -- and ``hypotheses[0]`` is often the main row,
    which can never hold a fixture.  The planner prunes the rows it may not write
    (``_placeable``) and the declared ancestors of the row it keeps, and places on
    the one that remains; a group that did not do the same would report the scene
    nowhere at all, which is the double count replaced by silence.

    ``None`` means the evidence does not identify one placeable row for this
    fixture (an unresolvable tie, an open containment, no placeable row), and a
    group must not assert a location the evidence refuses.
    """
    best = hypotheses[0]
    if best.tied_with:
        if best.containment_open:
            return None
        candidates = _tie_closure(best, hypotheses)
        placeable = [ct_id for ct_id in candidates if _placeable(ct_id, readers=readers)]
        placeable, _ancestors = _prune_declared_ancestors(
            placeable, hypotheses, child_of or {}, observations
        )
        if len(placeable) != 1:
            return None
        return next((item for item in hypotheses if item.ct_id == placeable[0]), None)
    if best.containment_open:
        return best if _anchored_by_role(best, readers=readers, child_of=child_of) else None
    return best if best.identifiable else None


def _co_toggle_placement_groups(
    *,
    by_entity: Mapping[str, tuple[SwitchMatch, ...]],
    readers: Mapping[str, str],
    owned: Mapping[str, str],
    known_entities: Collection[str],
    min_confidence: float,
    observations: Sequence[EntityObservation],
    child_of: Mapping[str, str] | None = None,
    decisions: _GroupingDecisions | None = None,
) -> tuple[tuple[PlacementGroup, ...], dict[str, tuple[str, ...]]]:
    """Fixtures on one row that fire together, as one measured group.

    This is the consumer-side counterpart of
    :func:`~wattmosaic_engine.ingestion.correlation._withhold_co_toggling`.  That
    guard drops co-toggling fixtures from the *gate* path because one row step
    paid twice is the double count this repository forbids; the ranked path reads
    the same transition instants and answers with the shape the user asked for --
    ``(device_1, device_2, ...)`` at the measured total ``X``.

    Group membership is decided by **timing only**, through
    :func:`~wattmosaic_engine.disaggregation.group_fit._co_toggle_groups` (the
    existing union-find, so a three-light scene is one component rather than a
    pair plus a singleton) and the shared ``CO_TOGGLE_S`` / ``CO_TOGGLE_SHARE``
    constants.  Two fixtures that merely share a circuit switch at unrelated
    instants and stay separate, which is the separable case.

    Only fixtures the planner could itself place can join a group: the row has
    to survive the same gates (identifiable, above the floor, a declared branch
    row, not owned, not already linked by a person), and the row it survives on
    is the row the planner would write (:func:`_placement_row`).  A group naming a
    fixture the history refuses to place would assert a location the evidence
    does not support -- and a group is never emitted on a ``main``/``panel_feed``
    row, exactly as tier B forbids one (contract §4).  A singleton is not a group
    -- it is the ordinary single placement.

    Returns the groups and, separately, the co-toggling fixtures for which no
    measured total could be recovered.  Those are not groups (there is no number
    to report) but they must not be placed individually either, so the caller
    refuses them rather than dropping the fact (HB §18).

    **Individual evidence outranks the group.**  Timing alone builds the
    component, but a member with transitions nobody shared and a finite positive
    step on those is a *measured individual device*: its own watts are reported
    and it leaves the group (:func:`_solo_step_w`).  What remains of the scene is
    then a **residual** group at ``shared total - sum(placed members' own watts)``,
    because the row's one step has already been partly accounted for.  That keeps
    both halves of the contract: the individual device is the ending goal, and the
    watts attributed to a row still never exceed the step it moved by.  A residual
    that is not positive is refused with the missing measurement named
    (:func:`_residual_group_reason`), never guessed.

    When ``decisions`` is supplied, the solo members and the non-positive
    remainders are recorded on it for :func:`plan_placements`, which places the
    former and refuses the latter.  The returned 2-tuple keeps its shape, so a
    caller that only wants the groups is unaffected.
    """
    if len(by_entity) < 2 or not observations:
        return (), {}

    # The union-find lives in the tier-B module.  It is imported at module level
    # on purpose: tier B is a hard dependency here (``numpy``/``scipy`` are in
    # ``[project].dependencies``), and a guarded fallback would be *worse* than no
    # grouping -- with it, every member of a scene would be placed at the whole
    # step, which is precisely the double count this function exists to prevent.
    # No group is the honest answer when grouping cannot run; a silent N-fold
    # credit is not.
    instants = _co_toggle_instants(observations)
    by_row: dict[str, list[str]] = {}
    for entity_id, hypotheses in by_entity.items():
        if entity_id in known_entities:
            # A fixture the user already wired is left exactly as it is; a group
            # is a proposal about *this* run, and it must not swallow one.
            continue
        match = _placement_row(
            hypotheses, readers=readers, child_of=child_of, observations=observations
        )
        if match is None:
            continue
        reader_id = match.ct_id
        if not _placeable(reader_id, readers=readers) or reader_id in owned:
            continue
        if match.confidence < min_confidence or match.typical_w <= 0.0:
            continue
        if not instants.get(entity_id):
            continue
        by_row.setdefault(reader_id, []).append(entity_id)

    groups: list[PlacementGroup] = []
    withheld_without_total: dict[str, list[str]] = {}
    for reader_id in sorted(by_row):
        entity_ids = sorted(by_row[reader_id])
        if len(entity_ids) < 2:
            continue
        withheld_without_total.setdefault(reader_id, [])
        components = _co_toggle_groups(
            {
                entity_id: _instant_array(instants[entity_id])
                for entity_id in entity_ids
            }
        )
        # A row whose union-find produced only singletons has **no group**: those
        # fixtures are the separable case, and their ranked match is already the
        # individual answer.  The one exception is a fixture that still shares an
        # occasional instant with a co-row fixture (below the union share) and was
        # also measured on its own: its own solo steps, not the pooled median that
        # mixes the shared scene step in, are its wattage.  That lift is only taken
        # when the row has no group at all, because subtracting it from a group's
        # total that does not contain it would break the row's watt budget.
        has_group = any(len(component) >= 2 for component in components)
        for component in components:
            members = sorted(component)
            if len(members) < 2:
                entity_id = members[0]
                if has_group:
                    continue
                if not _shared_transitions(
                    entity_id, members=entity_ids, instants=instants
                ):
                    continue
                watts = _solo_step_w(
                    entity_id,
                    reader_id=reader_id,
                    members=entity_ids,
                    instants=instants,
                    observations=observations,
                )
                if watts is not None and decisions is not None:
                    decisions.solo_w[entity_id] = (reader_id, watts)
                continue
            # Individual evidence outranks the group.  A member that moved the
            # row on its own has its own measured wattage; it is placed at that
            # number and leaves the group, so the same fixture is never in two
            # answers (and never refused for a group it is not part of).
            solo_w = {
                entity_id: (reader_id, watts)
                for entity_id in members
                if (
                    watts := _solo_step_w(
                        entity_id,
                        reader_id=reader_id,
                        members=entity_ids,
                        instants=instants,
                        observations=observations,
                    )
                )
                is not None
            }
            remaining = [entity_id for entity_id in members if entity_id not in solo_w]
            if decisions is not None:
                decisions.solo_w.update(solo_w)
            if not remaining:
                # Every member was measured on its own: there is no intermediate
                # result left to report, only placed devices.
                continue
            shared_total = _group_total_w(
                members,
                reader_id=reader_id,
                instants=instants,
                observations=observations,
            )
            if shared_total is None:
                # The members fire together but no shared instant produced a
                # usable measured step (a gap, or a confounded edge every time).
                # Placing them anyway would credit the whole step to each one,
                # which is the double count.  They are therefore refused with a
                # reason that says the measurement is missing -- absent, not
                # guessed (HB §18, DEC-19).
                withheld_without_total[reader_id].extend(remaining)
                continue
            if solo_w:
                # The shared step has already bought the placed members' own
                # watts; only the residual can belong to the rest.  A residual
                # that is not positive is not a "0 W group": it means the
                # individual measurements account for the whole step and no
                # group number can be reported (HB §18, DEC-19).
                residual_w = shared_total - sum(w for _r, w in solo_w.values())
                if residual_w <= 0.0:
                    reason = _residual_group_reason(
                        reader_id,
                        members,
                        solo_w=solo_w,
                        shared_total_w=shared_total,
                    )
                    if decisions is not None:
                        for entity_id in remaining:
                            decisions.refused[entity_id] = reason
                    continue
                placed_notes = ", ".join(
                    f"{entity_id!r} measured {solo_w[entity_id][1]:.1f} W alone"
                    for entity_id in sorted(solo_w)
                )
                groups.append(
                    PlacementGroup(
                        reader_id=reader_id,
                        total_w=residual_w,
                        members=tuple(
                            PlacementGroupMember(entity_id=e) for e in remaining
                        ),
                        evidence=(
                            f"{len(members)} fixtures co-toggle within {CO_TOGGLE_S:g} s and "
                            "share one switch, so the row moved once by their total",
                            f"measured together at {shared_total:.1f} W on {reader_id!r}",
                            f"individual evidence outranks the group: {placed_notes}; "
                            f"the group keeps only the remaining {residual_w:.1f} W residual "
                            f"of that {shared_total:.1f} W shared step",
                            "the split between the remaining members is not identifiable, "
                            "so no individual wattage is reported for them (absent, not zero)",
                        ),
                        residual_of_w=shared_total,
                    )
                )
                continue
            groups.append(
                PlacementGroup(
                    reader_id=reader_id,
                    total_w=shared_total,
                    members=tuple(PlacementGroupMember(entity_id=e) for e in remaining),
                    evidence=(
                        f"{len(remaining)} fixtures co-toggle within {CO_TOGGLE_S:g} s and "
                        "share one switch, so the row moved once by their total",
                        f"measured together at {shared_total:.1f} W on {reader_id!r}; "
                        "the row never measured a member on its own",
                        "the split between the members is not identifiable, so no "
                        "individual wattage is reported (absent, not zero)",
                    ),
                )
            )
    groups.sort(key=lambda group: (group.reader_id, group.member_entity_ids))
    return tuple(groups), {
        reader_id: tuple(sorted(members))
        for reader_id, members in withheld_without_total.items()
        if members
    }


def _residual_group_reason(
    reader_id: str,
    members: Sequence[str],
    *,
    solo_w: Mapping[str, tuple[str, float]],
    shared_total_w: float,
) -> str:
    """Why a co-toggling remainder with no positive residual is not placed.

    Some members were measured on their own and account for the whole shared step
    (or more, if the row was noisy), so there is no wattage left to attribute to
    the rest.  Reporting the shared total again would count the placed members'
    watts twice; reporting 0 W would turn an absent figure into a number (HB §18).
    Refused, naming the measurements that produced the subtraction.
    """
    placed_notes = ", ".join(
        f"{entity_id!r} measured {solo_w[entity_id][1]:.1f} W on its own"
        for entity_id in sorted(solo_w)
        if entity_id in members
    )
    return (
        f"co-toggles with {placed_notes} on CT row {reader_id!r}; those "
        f"individually measured steps account for the whole {shared_total_w:.1f} W "
        "shared step, leaving no positive residual for the remaining members, so "
        "no group total and no member's own wattage can be reported; declare the "
        "wiring by hand"
    )


def _unmeasured_group_reason(reader_id: str, members: Sequence[str], *, entity_id: str) -> str:
    """Why a co-toggling member with no measured group total is not placed.

    The members fire together, so one step paid once exists in principle -- but no
    transition produced a usable measurement of it (a gap on the row, or an edge
    confounded by something else moving).  Crediting the whole step to each member
    is the double count; guessing a total is fabrication.  Refused, with the
    measurement named as missing (HB §18, DEC-19).
    """
    others = ", ".join(repr(other) for other in sorted(members) if other != entity_id)
    return (
        f"co-toggles with {others} on CT row {reader_id!r}, but no shared transition "
        "produced a usable measured step, so neither a group total nor a member's "
        "own wattage can be reported; declare the wiring by hand"
    )


def _group_reason(group: PlacementGroup, *, entity_id: str) -> str:
    """Why one member of a co-toggling group was not placed as an individual.

    A sentence, not a code: the panel renders placement refusals verbatim
    (``withheldReason`` passes prose through), and the reason has to name the
    group's own total so the user can see the measurement the members share.
    The fixture's own id is left out of the "co-toggles with" list -- it is the
    subject of the sentence, not one of its partners.

    A **residual** group also names the shared step it was taken from and that the
    placed members' own measurements were subtracted; calling the residual "the
    total the row moved by" would misstate the measurement.
    """
    others = ", ".join(
        repr(other) for other in group.member_entity_ids if other != entity_id
    )
    if group.residual_of_w is not None:
        if others:
            return (
                f"co-toggles with {others} on CT row {group.reader_id!r}: the row "
                f"moved once by their shared step of {group.residual_of_w:.1f} W, "
                "but the individually measured members are placed at their own "
                f"steps, leaving a residual group of {group.total_w:.1f} W for the "
                "remaining members, so no remaining member's own wattage is "
                "identifiable"
            )
        return (
            f"co-toggles with a group on CT row {group.reader_id!r} whose members "
            f"were measured on their own; the shared step of "
            f"{group.residual_of_w:.1f} W leaves a residual of "
            f"{group.total_w:.1f} W for this fixture, so its own wattage is not "
            "identifiable"
        )
    return (
        f"co-toggles with {others} on CT row {group.reader_id!r}: the row moved "
        f"once by their total of {group.total_w:.1f} W, so no member's own "
        "wattage was measured; the group is reported as one measured load"
    )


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
    reader_labels: Mapping[str, str | None] | None = None,
    min_confidence: float = AUTO_PLACE_FLOOR,
    observations: Sequence[EntityObservation] = (),
    child_of: Mapping[str, str] | None = None,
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
         anchor settles it: a ``main``/``panel_feed`` role, or a declared
         parent/child edge (design §8a R-6);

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

       A **declared parent/child edge** is the second, independent prune, and the
       one that matters for two clamps that are both ordinary ``branch`` rows.
       The declared ancestors of the row the tie would place on are not rivals:
       the child sits inside the parent, so the parent's identical step is
       containment and the child is the circuit the fixture is on (design §8a
       R-3).  *Which* of the pair is outer is the **measured level**: the parent
       reads higher at every shared reading, so a declared ancestor is pruned only
       when the levels agree with the declaration, and a declaration the levels
       contradict prunes nothing and keeps the refusal.  The rank order of the two
       hypotheses plays no part -- an equal-confidence tie is broken on ``ct_id``,
       which has no relation to depth.  The ancestors are followed transitively,
       so ``root > parent > child`` places on the deepest row, and only the
       surviving row's own ``typical_w`` is credited -- never an ancestor's, whose
       total contains loads the child does not carry.  This is driven by
       ``child_of`` and not by "pick the smaller row": **an undeclared pair keeps
       the R-3 refusal**, because two independent circuits switched by one scene
       look exactly like a parent and child from watts alone -- and they differ in
       level too.  See :func:`_prune_declared_ancestors`;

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
       power is not evidence of a load;
    7. **a light fixture is not placed on a declared non-lighting row** --
       when ``reader_labels`` supplies the reader's declared display label
       and it lacks a lighting marker, a ``light.*`` entity is refused
       (:func:`_non_lighting_refusal`).  Absent or blank metadata is never
       classified.  A member placed from its own solo step passes the same
       class gate and must also clear :data:`~wattmosaic_engine.ingestion.
       correlation.MIN_RESPONSE_W`: a ~0.1 W solo flicker is not a load.

    Every entity the ranking scored appears in :attr:`PlacementPlan.ranked` with
    its best hypothesis, placed or refused, so a caller can show the ranked
    candidate even when nothing was written.

    ``min_confidence`` is the single configurable auto-place floor; its default
    is :data:`AUTO_PLACE_FLOOR`.  ``observations`` is the same transition set
    ``report`` was built from, and is used to recover the measured dimming curve
    for a placed fixture and to establish co-toggling groups.  Omitting it costs a
    dimmer its curve and a scene its group, never its placement.

    ``child_of`` is the declared wiring: ``child ct_id -> parent ct_id``, built
    from the CONTAINS edges the topology already holds.  It is a *declaration*,
    not a measurement -- ``correlate`` never sees it -- and it is the second
    anchor next to :func:`_placeable`'s role gate: an ancestor is pruned from a
    tie and admitted as an explanation of an open containment pair.  Omitting it
    changes nothing for an install whose wiring nobody declared, and an
    undeclared pair therefore keeps the R-3 refusal.

    ``reader_labels`` is the declared metadata for the row itself: ``ct_id ->
    endpoint display name`` (``None`` or absent when the endpoint has no
    declared name).  Only ``light.*`` fixtures are class-checked against it, and
    only when a non-blank label exists; see :func:`_non_lighting_refusal`.
    Omitting it preserves the pre-guard behaviour.
    """
    owned = dict(owned_readers or {})
    known_entities = set(user_entities)
    label_for = labels or {}
    reader_label_for = dict(reader_labels or {})
    wiring = dict(child_of or {})
    by_entity = _ranked_matches_for_entity(report)
    accepted: list[Placement] = []
    refused: dict[str, str] = {}
    ranked: dict[str, SwitchMatch] = {}
    unresolved: dict[str, str] = {}

    # Fixtures that fire together on one row are one measured load, decided
    # before anything is placed so a member can never also become a device.
    # Grouping is a *consumer* decision, exactly as the tie and containment
    # refusals are: ``correlate()`` still reports every member's own match
    # (DEC-19).  The members' individual wattages are unknowable, so calling the
    # group a group is the only honest answer -- placing each member at the whole
    # step is the double count (CLAUDE.md invariants, HB §18, DEC-10).
    #
    # The exception is a member that was *also* measured switching on its own: its
    # own step is real individual evidence, and the individual device is the
    # ending goal.  Those come back on ``grouping`` and are placed at their own
    # watts below, while the group keeps only the residual.
    grouping = _GroupingDecisions()
    groups, unmeasured = _co_toggle_placement_groups(
        by_entity=by_entity,
        readers=readers,
        owned=owned,
        known_entities=known_entities,
        min_confidence=min_confidence,
        observations=observations,
        child_of=wiring,
        decisions=grouping,
    )
    grouped_entities = {member.entity_id for group in groups for member in group.members}
    for group in groups:
        for member in group.members:
            # A refusal, not an absence: dropping a fixture from ``accepted``
            # without saying why is the silent drop this module forbids.  It is
            # not ``unresolved`` either -- that means "the ranking found nothing
            # strong enough", and here the evidence is strong; it simply measures
            # the sum rather than the part.
            refused[member.entity_id] = _group_reason(group, entity_id=member.entity_id)
    for reader_id, members in unmeasured.items():
        # Co-toggling fixtures whose shared step was never measured.  There is no
        # group total to report and no member's own wattage was measured either,
        # so they are refused -- placing them would credit the whole step to each
        # one (HB §18, DEC-19).
        for entity_id in members:
            grouped_entities.add(entity_id)
            refused[entity_id] = _unmeasured_group_reason(
                reader_id, members, entity_id=entity_id
            )
    for entity_id, reason in grouping.refused.items():
        # A remainder whose residual is not positive: the members' own measured
        # steps already account for the shared step, so there is nothing left to
        # group and re-reporting the shared total would count them twice.
        grouped_entities.add(entity_id)
        refused[entity_id] = reason

    for entity_id, hypotheses in by_entity.items():
        best = hypotheses[0]
        ranked[entity_id] = best
        reader_id = best.ct_id
        tied_note: str | None = None

        if entity_id in grouping.solo_w:
            # This fixture co-toggles with a group *and* was measured switching on
            # its own.  The solo step is its own wattage -- the individual device
            # is the ending goal -- and grouping already excluded it from every
            # group (the remainder is a residual at most).  Place it on the row
            # the solo step was measured on, at the median solo draw, after the
            # same row gates every placement passes.  ``_placement_row`` resolves a
            # tie with the panel feed exactly as it did for grouping, so this is
            # the same row and the same anchor; only the wattage differs, and it
            # is the one thing that was measured on this fixture alone.
            solo_reader, solo_w = grouping.solo_w[entity_id]
            solo_match = _placement_row(
                hypotheses,
                readers=readers,
                child_of=wiring,
                observations=observations,
            )
            role = readers.get(solo_reader)
            owner = owned.get(solo_reader)
            if (
                solo_match is not None
                and solo_match.ct_id == solo_reader
                and solo_match.confidence >= min_confidence
                and role == ROLE_BRANCH
                and owner is None
                and entity_id not in known_entities
            ):
                class_reason = _non_lighting_refusal(
                    entity_id, solo_reader, reader_label_for
                )
                if class_reason is not None:
                    # The solo step proves co-movement, not circuit class: a
                    # light fixture still cannot sit on a declared non-lighting
                    # row.  Refused, not unresolved -- the ranking found the row.
                    refused[entity_id] = (
                        f"{class_reason}; the measured solo step of {solo_w:.2f} W "
                        "does not make it a lighting circuit"
                    )
                elif solo_w < MIN_RESPONSE_W:
                    # A ~0.1 W flicker is not a load (the same absolute floor the
                    # correlation gate uses).  The solo step proved timing, but
                    # it is too small to attribute a fixture's wattage to.
                    refused[entity_id] = (
                        f"the measured solo step of {solo_w:.2f} W on CT row "
                        f"{solo_reader!r} is below the {MIN_RESPONSE_W:.2f} W "
                        "solo-step floor, so it is not evidence of a load and "
                        "the fixture cannot be placed automatically"
                    )
                else:
                    accepted.append(
                        Placement(
                            device_id=auto_device_id(entity_id),
                            entity_id=entity_id,
                            reader_id=solo_reader,
                            on_w=float(solo_w),
                            dimming_curve=_curve_for_entity(
                                observations, entity_id, solo_reader
                            ),
                            evidence=(
                                f"co-toggles with a scene on CT row {solo_reader!r}, but was "
                                "also measured switching on its own",
                                f"placed at its own measured solo step of {solo_w:.2f} W",
                                "individual evidence outranks the co-toggle group",
                            ),
                            name=label_for.get(entity_id) or None,
                            match=solo_match,
                        )
                    )
            else:
                # The solo wattage was measured, but the ordinary placement gates
                # refuse this row (tied/undeclared/owned/floor).  Never fall
                # through to the pooled match: that number includes the scene's
                # shared step, and the residual group already subtracted this
                # fixture's solo watts from it.
                refused[entity_id] = (
                    f"co-toggles with a scene on CT row {solo_reader!r} while also "
                    f"measured switching on its own at {solo_w:.2f} W, but that row "
                    "cannot be placed automatically; declare the wiring by hand"
                )
            continue

        if entity_id in grouped_entities:
            # One physical event moved the row once, by the members' sum.  The
            # group already reports that step as a group; placing this member
            # here would credit the same watts a second time (CLAUDE.md
            # invariants, HB §18, DEC-10).  The match stays in ``ranked`` -- it
            # is what ranked the fixture -- but it never becomes a device.
            continue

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
            # The pruning is driven by ``readers`` and the declared wiring, and the
            # cases with nothing to prune are left exactly as they were: with no
            # roles declared nothing is placeable and the ordinary role refusal
            # below stands (no guess); with two placeable branch rows and no
            # declared edge between them the R-3 refusal is reproduced verbatim.
            # That is the guarantee this must not weaken.
            #
            # A **declared parent/child edge** is the second prune, and it is the
            # one that resolves two ordinary clamped circuits: the child sits
            # inside the parent, so the parent's identical step is containment and
            # the child is the circuit the fixture is on.  Which of the pair is
            # outer is decided by the *measured level* -- the parent reads higher
            # at every instant -- and never by the ranking's ``ct_id`` tiebreak,
            # which has no relation to depth.  A declaration the levels contradict
            # prunes nothing and keeps the refusal.  See
            # :func:`_prune_declared_ancestors`.
            candidates = _tie_closure(best, hypotheses)
            placeable = [ct_id for ct_id in candidates if _placeable(ct_id, readers=readers)]
            # A tie no *declared* role explains is not pruned at all: this is the
            # one case where the old refusal is the whole answer, and it must not
            # be replaced by a role message about a row nobody described.
            declared = any(ct_id in readers for ct_id in candidates)
            placeable, ancestor_rivals = _prune_declared_ancestors(
                placeable, hypotheses, wiring, observations
            )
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
                unplaceable = [
                    ct_id
                    for ct_id in candidates
                    if ct_id not in placeable and ct_id not in ancestor_rivals
                ]
                notes: list[str] = []
                if unplaceable:
                    notes.append(
                        "the tied rival "
                        f"{_role_phrase(unplaceable, readers=readers)} moved identically "
                        "on the same transitions, but a row that cannot be placed is not "
                        "a rival"
                    )
                if ancestor_rivals:
                    listed = ", ".join(repr(ct_id) for ct_id in ancestor_rivals)
                    notes.append(
                        f"the declared ancestor {listed} moved identically on the same "
                        f"transitions, which is containment: the fixture is on "
                        f"{reader_id!r}, so the ancestor's step corroborates this one and "
                        "is never credited as a second load"
                    )
                tied_note = "; ".join(notes) if notes else None
            # Otherwise nothing in the tie can be placed at all, and the flow falls
            # through to the ordinary role gate, which refuses with the truthful
            # reason for this row ("measures the whole installation" / "is not a
            # load row") instead of an ambiguity between rows that are all barred.

        if best.containment_open and not _anchored_by_role(
            best, readers=readers, child_of=wiring
        ):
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
        class_reason = _non_lighting_refusal(entity_id, reader_id, reader_label_for)
        if class_reason is not None:
            refused[entity_id] = class_reason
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
        groups=groups,
    )


def _curve_for_entity(
    observations: Sequence[EntityObservation],
    entity_id: str,
    reader_id: str,
) -> tuple[tuple[float, float], ...] | None:
    """The relative dimming curve for one placed fixture, or ``None``.

    :class:`SwitchMatch` now carries the measured ``(level, watts)`` curve, but
    the *placement* needs it in ``fraction_of_full_on`` form -- the shape the
    panel and the learned model consume.  So the curve is converted here with
    the kernel's own :func:`relative_dimming_curve` over :func:`_dimming_curve`
    (a measured point per off-transition that reported a level), so the two
    cannot disagree about what a dimmer is.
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
    "PlacementGroup",
    "PlacementGroupMember",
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
