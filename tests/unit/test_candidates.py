"""Tests for I1 candidate generation and topology-aware filtering.

Run with::

    .venv/bin/python -m pytest -q -p no:cacheprovider tests/unit/test_candidates.py

The tests build against the K08 runtime fakes where they fit and against small,
explicit test doubles for capabilities the fakes don't expose (mapping-edge
lifecycle, reader-to-reader path edges).  Production code never imports fakes.
"""

from __future__ import annotations

import random
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime, timedelta
from types import MappingProxyType, SimpleNamespace
from typing import Any

from wattmosaic_engine.contracts import (
    CandidateSource,
    DeltaPrior,
    EdgeLifecycleV3,
    EventGroup,
    EventGroupStatus,
    EvidenceRef,
    HAEvent,
    RelationType,
    SubEvent,
    SubEventKind,
    TopologyEdgeState,
    TopologyEdgeV3,
    UnknownLoadProfileV3,
    VersionTriple,
)
from wattmosaic_engine.inference import (
    MAX_CANDIDATES,
    CandidateSet,
    generate_candidates,
)
from wattmosaic_engine.inference.topology_filter import (
    PROVISIONAL_FLAG,
    evaluate_topology,
)
from wattmosaic_engine.runtime.interfaces import MappingView, ObservationOperator

from tests.support.fakes import (
    HB17_TREE,
    FakeMapping,
    FakeModelSet,
    FakeTopology,
    fake_operator,
)

NOW = datetime(2026, 2, 1, 12, 0, tzinfo=UTC)
VERSIONS = VersionTriple(
    topology_version_id="topo-1", mapping_version_id="map-1", model_set_id="mset-1"
)


# --------------------------------------------------------------------------- #
# Helpers — small, explicit test doubles.
# --------------------------------------------------------------------------- #


def _ref(kind: str, identifier: str) -> EvidenceRef:
    return EvidenceRef(kind=kind, id=identifier)  # type: ignore[arg-type]


def _group(
    *,
    readers: Sequence[str] = ("Circuit A",),
    sub_events: Sequence[SubEvent] = (),
    group_id: str = "eg-1",
    opened_at: datetime = NOW,
) -> EventGroup:
    deltas = []
    for i, reader in enumerate(readers):
        from wattmosaic_engine.contracts import ReaderDelta

        deltas.append(
            ReaderDelta(
                reader_id=reader,
                delta_w=120.0 + i,
                sigma_w=3.0,
                completeness="complete",
                evidence_ref=_ref("event_evidence", f"evd-{reader}"),
            )
        )
    return EventGroup(
        group_id=group_id,
        revision=1,
        status=EventGroupStatus.DETECTED,
        opened_at=opened_at,
        sub_events=list(sub_events),
        reader_deltas=deltas,
        versions=VERSIONS,
    )


def _operator(
    readers: Sequence[str] = ("Main", "Subpanel", "Circuit A", "Circuit B", "Circuit C"),
    subjects: Sequence[tuple[str, str]] = (),
    topology: FakeTopology | None = None,
    mapping: MappingView | None = None,
) -> ObservationOperator:
    topo = topology or FakeTopology.from_tree(HB17_TREE)
    mp = mapping or FakeMapping.from_pairs({s: "Circuit A" for s in subjects})
    return fake_operator(topo, mp, readers, subjects, at=NOW)


def _profile(profile_id: str, scope: str) -> UnknownLoadProfileV3:
    return UnknownLoadProfileV3(
        profile_id=profile_id,
        scope_endpoint_id=scope,
        lifecycle="candidate",
        signature={"delta_w_median": 120.0},
        event_count=6,
        independent_event_count=5,
        first_seen=NOW - timedelta(days=2),
        last_seen=NOW,
    )


class LifecycleMapping(FakeMapping):
    """FakeMapping that also reports a subject's mapping-edge lifecycle."""

    def __init__(self, pairs: dict[tuple[str, str], str], lifecycle: EdgeLifecycleV3) -> None:
        super().__init__(MappingProxyType(pairs))
        self._lifecycle = lifecycle

    def edge_lifecycle(self, subject: tuple[str, str]) -> EdgeLifecycleV3 | None:
        return self._lifecycle if subject in self.pairs else None


class PathTopology(FakeTopology):
    """FakeTopology that can report edge lists on a reader-to-reader path."""

    def __init__(self, spec: dict[str, Any], path_edges: dict[tuple[str, str], list[TopologyEdgeV3]]):
        super().__init__(FakeTopology.from_tree(spec).edges_all)
        self._path_edges = path_edges

    def path_edges(self, source: str, target: str) -> Sequence[TopologyEdgeV3]:
        return self._path_edges.get((source, target), [])


class PathMapping(LifecycleMapping):
    def __init__(
        self,
        pairs: dict[tuple[str, str], str],
        lifecycle: EdgeLifecycleV3,
        topology: PathTopology,
    ) -> None:
        super().__init__(pairs, lifecycle)
        self.topology = topology

    def path_edges(self, source: str, target: str) -> Sequence[TopologyEdgeV3]:
        return self.topology.path_edges(source, target)


def _edge(source: str, target: str, relation: RelationType, lifecycle: TopologyEdgeState) -> TopologyEdgeV3:
    from wattmosaic_engine.contracts import EdgeEvidence

    return TopologyEdgeV3(
        edge_id=f"e::{source}->{target}::{relation.value}::{lifecycle.value}",
        relation=relation,
        source_endpoint_id=source,
        target_endpoint_id=target,
        lifecycle=lifecycle,
        declared_by="inference",
        evidence=EdgeEvidence(),
        valid_from=NOW - timedelta(days=1),
        pinned=False,
    )


# --------------------------------------------------------------------------- #
# AT-10 — property test (seeded random groups).
# --------------------------------------------------------------------------- #


def test_at10_every_candidate_set_has_an_unknown_for_each_affected_scope() -> None:
    rng = random.Random(20261118)
    reader_pool = ["Main", "Subpanel", "Circuit A", "Circuit B", "Circuit C"]
    models = FakeModelSet.fixed({})

    for _ in range(150):
        affected = tuple(sorted(rng.sample(reader_pool, rng.randint(1, 4))))
        group = _group(readers=affected)
        mapping = FakeMapping.from_pairs({("device", "dev-x"): affected[0]})
        operator = _operator(subjects=[("device", "dev-x")], mapping=mapping)
        result = generate_candidates(group, operator, models, mapping)
        scopes = {c.subject_id for c in result.unknown_candidates}
        assert scopes == set(affected)
        assert all(c.subject_kind == "unknown_scope" for c in result.unknown_candidates)
        assert all(
            CandidateSource.UNKNOWN_SCOPE in c.sources for c in result.unknown_candidates
        )
        # Every candidate set (not just the unknown list) contains them.
        assert scopes.issubset({c.subject_id for c in result.candidates})


# --------------------------------------------------------------------------- #
# HB §17.7 fridge step with no HA event.
# --------------------------------------------------------------------------- #


def test_fridge_step_without_ha_yields_profile_and_unknown_scope() -> None:
    group = _group(readers=("Circuit B",))
    mapping = FakeMapping.from_pairs({})
    operator = _operator(subjects=[], mapping=mapping)
    fridge = _profile("ulp-fridge", "Circuit B")
    result = generate_candidates(
        group,
        operator,
        FakeModelSet.fixed({}),
        mapping,
        unknown_profiles={"Circuit B": [fridge]},
    )

    profile_cands = [
        c for c in result.candidates if CandidateSource.UNKNOWN_PROFILE in c.sources
    ]
    assert len(profile_cands) == 1
    assert profile_cands[0].subject_id == "ulp-fridge"
    unknown_cands = [c for c in result.candidates if c.subject_kind == "unknown_scope"]
    assert [c.subject_id for c in unknown_cands] == ["Circuit B"]
    assert {c.subject_id for c in result.candidates} == {"ulp-fridge", "Circuit B"}


# --------------------------------------------------------------------------- #
# Topology filtering: provisional kept/flagged, confirmed rejected with reason.
# --------------------------------------------------------------------------- #


def test_provisional_incompatible_candidate_is_kept_and_flagged() -> None:
    subject = ("device", "dev-light")
    topo = PathTopology(
        HB17_TREE,
        {("Circuit A", "Circuit B"): [_edge("Circuit B", "Circuit A", RelationType.SHARED_LOAD, TopologyEdgeState.PROVISIONAL)]},
    )
    mapping = PathMapping({subject: "Circuit A"}, EdgeLifecycleV3.CONFIRMED, topo)
    operator = fake_operator(
        topo, mapping, ["Main", "Subpanel", "Circuit A", "Circuit B"], [subject], at=NOW
    )
    verdict = evaluate_topology(subject, ("Circuit B",), operator, mapping)
    assert verdict.action == "soft_keep"
    assert not verdict.filtered
    assert verdict.soft_flag

    group = _group(readers=("Circuit B",))
    result = generate_candidates(group, operator, FakeModelSet.fixed({}), mapping)
    light = next(c for c in result.candidates if c.subject_id == "dev-light")
    assert PROVISIONAL_FLAG in light.evidence_terms
    assert not light.filtered


def test_confirmed_incompatible_candidate_is_rejected_with_a_reason() -> None:
    subject = ("device", "dev-light")
    topo = PathTopology(
        HB17_TREE,
        {("Circuit A", "Circuit B"): [_edge("Circuit B", "Circuit A", RelationType.SHARED_LOAD, TopologyEdgeState.STRUCTURAL)]},
    )
    mapping = PathMapping({subject: "Circuit A"}, EdgeLifecycleV3.CONFIRMED, topo)
    operator = fake_operator(
        topo, mapping, ["Main", "Subpanel", "Circuit A", "Circuit B"], [subject], at=NOW
    )
    verdict = evaluate_topology(subject, ("Circuit B",), operator, mapping)
    assert verdict.action == "reject"
    assert verdict.filtered
    assert verdict.reason and "confirmed" in verdict.reason.lower()

    group = _group(readers=("Circuit B",))
    result = generate_candidates(group, operator, FakeModelSet.fixed({}), mapping)
    assert all(c.subject_id != "dev-light" for c in result.candidates)
    rejected = [c for c in result.rejected if c.subject_id == "dev-light"]
    assert len(rejected) == 1
    assert rejected[0].filtered and rejected[0].filter_reason


def test_unknown_scope_never_rejected_even_with_confirmed_barrier() -> None:
    topo = PathTopology(HB17_TREE, {})
    mapping = PathMapping({}, EdgeLifecycleV3.CONFIRMED, topo)
    operator = fake_operator(
        topo, mapping, ["Main", "Subpanel", "Circuit A", "Circuit B"], [], at=NOW
    )
    verdict = evaluate_topology(("unknown_scope", "Circuit A"), ("Circuit B",), operator, mapping)
    assert verdict.action == "keep"


# --------------------------------------------------------------------------- #
# Source 8 — delayed HVAC compressor.
# --------------------------------------------------------------------------- #


def test_delayed_hvac_compressor_from_90s_earlier_group_is_a_candidate() -> None:
    subject = ("device", "hvac-compressor")
    mapping = FakeMapping.from_pairs({subject: "Circuit A"})
    operator = _operator(subjects=[subject], mapping=mapping)
    group = _group(readers=("Circuit A",), opened_at=NOW)
    opened_earlier = NOW - timedelta(seconds=90)
    result = generate_candidates(
        group,
        operator,
        FakeModelSet.fixed({}),
        mapping,
        pending_delayed=[(subject, opened_earlier)],
    )
    cand = next(c for c in result.candidates if c.subject_id == "hvac-compressor")
    assert CandidateSource.DELAYED_RESPONSE in cand.sources


def test_stale_pending_delayed_response_is_not_a_candidate() -> None:
    subject = ("device", "hvac-compressor")
    mapping = FakeMapping.from_pairs({subject: "Circuit A"})
    operator = _operator(subjects=[subject], mapping=mapping)
    group = _group(readers=("Circuit A",), opened_at=NOW)
    result = generate_candidates(
        group,
        operator,
        FakeModelSet.fixed({}),
        mapping,
        pending_delayed={subject: NOW - timedelta(hours=2)},
    )
    cand = next(c for c in result.candidates if c.subject_id == "hvac-compressor")
    assert CandidateSource.DELAYED_RESPONSE not in cand.sources


# --------------------------------------------------------------------------- #
# Sources 4 / 7 / 9 and merging.
# --------------------------------------------------------------------------- #


def test_sources_merge_per_subject_and_are_ranked_by_source_count() -> None:
    rich = ("device", "rich-device")
    poor = ("device", "poor-device")
    mapping = FakeMapping.from_pairs({rich: "Circuit A", poor: "Circuit A"})
    operator = _operator(subjects=[rich, poor], mapping=mapping)

    ha = SubEvent(
        sub_event_id="se-1",
        kind=SubEventKind.HA_STATE,
        ref=_ref("ha_event", "device:rich-device"),
        observed_at=NOW,
        timestamp_uncertainty_s=0.0,
    )
    group = _group(readers=("Circuit A",), sub_events=[ha])
    result = generate_candidates(group, operator, FakeModelSet.fixed({}), mapping)
    rich_cand = next(c for c in result.candidates if c.subject_id == "rich-device")
    assert set(rich_cand.sources) == {
        CandidateSource.HA_STATE,
        CandidateSource.PRIOR_MAPPING,
        CandidateSource.TOPOLOGY_VISIBLE,
    }
    assert rich_cand.evidence_terms["source_count"] == 3.0
    poor_cand = next(c for c in result.candidates if c.subject_id == "poor-device")
    assert set(poor_cand.sources) == {
        CandidateSource.PRIOR_MAPPING,
        CandidateSource.TOPOLOGY_VISIBLE,
    }
    non_unknown = [c for c in result.candidates if c.subject_kind != "unknown_scope"]
    assert non_unknown[0].subject_id == "rich-device"


def test_known_device_group_adds_group_and_member_candidates() -> None:
    mapping = FakeMapping.from_pairs({("device", "lamp-1"): "Circuit A"})
    operator = _operator(subjects=[], mapping=mapping)
    group = _group(readers=("Circuit A",))
    result = generate_candidates(
        group,
        operator,
        FakeModelSet.fixed({}),
        mapping,
        groups={"grp-living": ["device:lamp-1", "device:lamp-2"]},
    )
    assert any(c.subject_kind == "group" and c.subject_id == "grp-living" for c in result.candidates)
    assert any(
        c.subject_id == "lamp-1" and CandidateSource.DEVICE_GROUP in c.sources
        for c in result.candidates
    )
    assert any(c.subject_id == "lamp-2" for c in result.candidates)


# --------------------------------------------------------------------------- #
# Truncation.
# --------------------------------------------------------------------------- #


def test_truncation_is_recorded_and_never_drops_unknown() -> None:
    subjects = [("device", f"dev-{i:03d}") for i in range(MAX_CANDIDATES + 10)]
    mapping = FakeMapping.from_pairs({s: "Circuit A" for s in subjects})
    operator = _operator(subjects=subjects, mapping=mapping)
    group = _group(readers=("Circuit A", "Circuit B"))
    result = generate_candidates(group, operator, FakeModelSet.fixed({}), mapping)

    assert result.truncated == 10
    assert len([c for c in result.candidates if c.subject_kind != "unknown_scope"]) == MAX_CANDIDATES
    assert {c.subject_id for c in result.unknown_candidates} == {"Circuit A", "Circuit B"}
    for unknown in result.unknown_candidates:
        assert unknown in result.candidates
    assert isinstance(result, CandidateSet)


def test_source_count_fits_within_cap_without_truncation() -> None:
    subjects = [("device", f"dev-{i:03d}") for i in range(MAX_CANDIDATES)]
    mapping = FakeMapping.from_pairs({s: "Circuit A" for s in subjects})
    operator = _operator(subjects=subjects, mapping=mapping)
    result = generate_candidates(
        _group(readers=("Circuit A",)), operator, FakeModelSet.fixed({}), mapping
    )
    assert result.truncated == 0


# --------------------------------------------------------------------------- #
# Source 3 resolves the prior once per sub-event, not once per (sub, reader).
# --------------------------------------------------------------------------- #


class _CountingModelSet(FakeModelSet):
    """A FakeModelSet that records how often the registry is asked for a prior."""

    def __init__(self, priors: dict[str, Any]) -> None:
        super().__init__(MappingProxyType(dict(priors)), MappingProxyType({}), "mset-fake")
        self.calls: list[tuple[str, str]] = []

    def transition_prior(
        self, subject_id: str, transition: str, attrs: Mapping[str, Any]
    ) -> Any:
        self.calls.append((subject_id, transition))
        return super().transition_prior(subject_id, transition, attrs)


def _device_sub(sub_id: str, device_id: str) -> SubEvent:
    """A sub-event whose ref resolves to ``("device", device_id)``."""
    ref = EvidenceRef(kind="ha_event", id=device_id)  # type: ignore[arg-type]
    return SubEvent(
        sub_event_id=sub_id,
        kind=SubEventKind.HA_STATE,
        ref=ref,
        observed_at=NOW,
        timestamp_uncertainty_s=0.0,
    )


def test_learned_profile_prior_is_resolved_once_per_sub_event() -> None:
    """The prior depends only on the sub-event, so the reader loop must not re-ask.

    It used to be resolved inside ``for reader in affected``, making the cost
    O(readers x sub-events) model-registry reads -- each a database round trip
    in production -- for a value that cannot change between readers.
    """
    devices = [("device", f"dev-{i:02d}") for i in range(6)]
    mapping = FakeMapping.from_pairs({s: "Circuit A" for s in devices})
    operator = _operator(subjects=devices, mapping=mapping)
    subs = [_device_sub(f"se-{i}", f"dev-{i:02d}") for i in range(6)]
    priors = {
        f"dev-{i:02d}": DeltaPrior(
            mean_w=120.0, sigma_w=3.0, sign="pos", model_version_id="mv-1"
        )
        for i in range(6)
    }

    def run(readers: Sequence[str]) -> tuple[list[tuple[str, str]], set[str]]:
        models = _CountingModelSet(dict(priors))
        group = _group(readers=readers, sub_events=subs)
        result = generate_candidates(group, operator, models, mapping)
        found = {
            c.subject_id
            for c in result.candidates
            if CandidateSource.LEARNED_PROFILE in c.sources
        }
        return models.calls, found

    # The prior cannot depend on the reader, so the number of registry reads
    # must not grow with the number of affected readers.
    one_calls, one_found = run(("Circuit A",))
    many_calls, many_found = run(("Circuit A", "Circuit B", "Circuit C", "Main"))

    assert len(one_calls) == len(many_calls), (
        f"registry reads grew with readers: {len(one_calls)} -> {len(many_calls)}"
    )
    assert {subject for subject, _ in many_calls} == {d[1] for d in devices}
    # The behaviour is unchanged: the subjects are still found either way.
    assert one_found == many_found == {d[1] for d in devices}


def test_learned_profile_fit_is_evaluated_against_every_affected_reader() -> None:
    """Reordering must not weaken the ±3σ fit test to a single reader.

    A subject is a learned-profile candidate when the prior fits *any* affected
    reader's delta, so a prior far from one reader but close to another still
    contributes exactly one candidate with exactly one source entry.
    """
    devices = [("device", "dev-far"), ("device", "dev-near")]
    # Two readers with very different deltas (see ``_group``: 120 and 121 W).
    mapping = FakeMapping.from_pairs({s: "Circuit A" for s in devices})
    operator = _operator(subjects=devices, mapping=mapping)
    group = _group(
        readers=("Circuit A", "Circuit B"),
        sub_events=[_device_sub("se-1", "dev-far"), _device_sub("se-2", "dev-near")],
    )
    models = FakeModelSet.fixed(
        {
            # Fits neither reader (|120 - 5000| >> 3 sigma).
            "dev-far": DeltaPrior(mean_w=5000.0, sigma_w=1.0, sign="pos", model_version_id="mv-1"),
            # Fits the second reader (121 W within 3 sigma).
            "dev-near": DeltaPrior(mean_w=121.0, sigma_w=1.0, sign="pos", model_version_id="mv-1"),
        }
    )

    result = generate_candidates(group, operator, models, mapping)

    learned = {
        c.subject_id: [s for s in c.sources if s == CandidateSource.LEARNED_PROFILE]
        for c in result.candidates
        if CandidateSource.LEARNED_PROFILE in c.sources
    }
    assert learned == {"dev-near": [CandidateSource.LEARNED_PROFILE]}


# --------------------------------------------------------------------------- #
# Item 23 / item 3 — HA state changes supply transition and attrs.
# --------------------------------------------------------------------------- #


class _RecordingModelSet(FakeModelSet):
    """A FakeModelSet that records the transition context it was asked for."""

    def __init__(self, priors: dict[str, Any], resolver: Any = None) -> None:
        super().__init__(MappingProxyType(dict(priors)), MappingProxyType({}), "mset-fake")
        self.calls: list[tuple[str, str, dict[str, Any]]] = []
        self._resolver = resolver

    def transition_prior(
        self, subject_id: str, transition: str, attrs: Mapping[str, Any]
    ) -> Any:
        self.calls.append((subject_id, transition, dict(attrs)))
        if self._resolver is not None:
            return self._resolver(subject_id, transition, attrs)
        return super().transition_prior(subject_id, transition, attrs)


def _ha_sub(sub_id: str, event: HAEvent, *, kind: SubEventKind = SubEventKind.HA_STATE) -> SubEvent:
    return SubEvent(
        sub_event_id=sub_id,
        kind=kind,
        ref=EvidenceRef(kind="ha_event", id=event.event_id),  # type: ignore[arg-type]
        observed_at=event.observed_at,
        timestamp_uncertainty_s=0.0,
    )


def test_linked_ha_change_is_ordered_and_merges_attrs_without_inventing_on() -> None:
    lamp = ("device", "lamp")
    mapping = FakeMapping.from_pairs({lamp: "Circuit A"})
    operator = _operator(subjects=[lamp], mapping=mapping)
    first = HAEvent.make(
        entity_id="light.lamp",
        observed_at=NOW - timedelta(seconds=1),
        received_at=NOW - timedelta(seconds=1),
        from_state="off",
        to_state="on",
        attributes_delta={"brightness": 100, "mode": "a"},
        linked=True,
    )
    second = HAEvent.make(
        entity_id="light.lamp",
        observed_at=NOW,
        received_at=NOW,
        from_state="on",
        to_state="off",
        attributes_delta={"brightness": 0},
        linked=True,
    )
    ha_subjects = {first.event_id: (lamp,), second.event_id: (lamp,)}
    ha_events = {first.event_id: first, second.event_id: second}
    # Deliberately reverse arrival order: chronological ordering decides the
    # first transition and the merged attribute delta.
    group = _group(sub_events=[_ha_sub("se-2", second), _ha_sub("se-1", first)])
    models = _RecordingModelSet(
        {"lamp": DeltaPrior(mean_w=120.0, sigma_w=3.0, sign="pos", model_version_id="mv")}
    )

    result = generate_candidates(
        group, operator, models, mapping, ha_subjects=ha_subjects, ha_events=ha_events
    )
    cand = next(c for c in result.candidates if c.subject_id == "lamp")
    assert cand.transition == "on"
    assert CandidateSource.HA_STATE in cand.sources
    assert models.calls
    # Every prior lookup for the first transition sees merged chronological attrs.
    on_calls = [attrs for sid, transition, attrs in models.calls if sid == "lamp" and transition == "on"]
    assert on_calls and all(attrs == {"brightness": 0, "mode": "a"} for attrs in on_calls)


def test_attribute_only_ha_event_never_invents_a_transition_or_prior() -> None:
    lamp = ("device", "lamp")
    mapping = FakeMapping.from_pairs({lamp: "Circuit A"})
    operator = _operator(subjects=[lamp], mapping=mapping)
    event = HAEvent.make(
        entity_id="light.lamp",
        observed_at=NOW,
        received_at=NOW,
        from_state="on",
        to_state="on",
        attributes_delta={"brightness": 100},
        linked=True,
    )
    group = _group(sub_events=[_ha_sub("se-1", event)])
    models = _RecordingModelSet(
        {"lamp": DeltaPrior(mean_w=120.0, sigma_w=3.0, sign="pos", model_version_id="mv")}
    )

    result = generate_candidates(
        group,
        operator,
        models,
        mapping,
        ha_subjects={event.event_id: (lamp,)},
        ha_events={event.event_id: event},
    )
    cand = next(c for c in result.candidates if c.subject_id == "lamp")
    assert cand.transition is None
    assert models.calls == [], "a transition was invented for an attribute-only HA event"


def test_missing_transition_does_not_block_a_later_genuine_change_for_the_prior() -> None:
    lamp = ("device", "lamp")
    mapping = FakeMapping.from_pairs({lamp: "Circuit A"})
    operator = _operator(subjects=[lamp], mapping=mapping)
    attr_only = HAEvent.make(
        entity_id="light.lamp",
        observed_at=NOW - timedelta(seconds=1),
        received_at=NOW - timedelta(seconds=1),
        from_state="on",
        to_state="on",
        attributes_delta={"brightness": 100},
        linked=True,
    )
    changed = HAEvent.make(
        entity_id="light.lamp",
        observed_at=NOW,
        received_at=NOW,
        from_state="off",
        to_state="on",
        attributes_delta={"brightness": 255},
        linked=True,
    )
    prior = DeltaPrior(mean_w=120.0, sigma_w=3.0, sign="pos", model_version_id="mv")

    def resolve(subject_id: str, transition: str, attrs: Mapping[str, Any]) -> Any:
        if subject_id == "lamp" and transition == "on" and attrs.get("brightness") == 255:
            return prior
        return None

    models = _RecordingModelSet({}, resolver=resolve)
    group = _group(sub_events=[_ha_sub("se-1", attr_only), _ha_sub("se-2", changed)])
    ha_subjects = {attr_only.event_id: (lamp,), changed.event_id: (lamp,)}
    ha_events = {attr_only.event_id: attr_only, changed.event_id: changed}

    result = generate_candidates(
        group, operator, models, mapping, ha_subjects=ha_subjects, ha_events=ha_events
    )
    cand = next(c for c in result.candidates if c.subject_id == "lamp")
    assert cand.transition == "on"
    assert CandidateSource.LEARNED_PROFILE in cand.sources
    # The attribute-only event is never queried as if it were an "on" change.
    assert all(
        attrs.get("brightness") == 255 for sid, _transition, attrs in models.calls if sid == "lamp"
    )


def test_prior_mapping_without_ha_change_has_no_transition_or_prior_fit() -> None:
    lamp = ("device", "lamp")
    mapping = FakeMapping.from_pairs({lamp: "Circuit A"})
    operator = _operator(subjects=[lamp], mapping=mapping)
    models = _RecordingModelSet(
        {"lamp": DeltaPrior(mean_w=120.0, sigma_w=3.0, sign="pos", model_version_id="mv")}
    )
    group = _group(sub_events=[])

    result = generate_candidates(group, operator, models, mapping)
    cand = next(c for c in result.candidates if c.subject_id == "lamp")
    assert cand.transition is None
    assert cand.evidence_terms["prior_fit"] == 0.0
    assert models.calls == [], "prior fit invented an 'on' transition without an HA change"


def test_ring_and_tag_sources_resolve_subjects_through_ha_subjects() -> None:
    ring_subject = ("device", "ringdev")
    mapping = FakeMapping.from_pairs({ring_subject: "Circuit A"})
    operator = _operator(subjects=[ring_subject], mapping=mapping)
    event = HAEvent.make(
        entity_id="light.ringdev",
        observed_at=NOW,
        received_at=NOW,
        from_state="off",
        to_state="on",
        attributes_delta={"brightness": 255},
        linked=True,
    )
    ring_sub = _ha_sub("se-ring", event)
    group = _group(sub_events=[])
    result = generate_candidates(
        group,
        operator,
        FakeModelSet.fixed({}),
        mapping,
        ring=[ring_sub],
        ha_subjects={event.event_id: (ring_subject,)},
        ha_events={event.event_id: event},
    )
    cand = next(c for c in result.candidates if c.subject_id == "ringdev")
    assert CandidateSource.HA_STATE in cand.sources
    assert cand.transition == "on"
    assert all(c.subject_id != event.event_id for c in result.candidates)

    plug_subject = ("device", "plugdev")
    plug_mapping = FakeMapping.from_pairs({plug_subject: "Circuit A"})
    plug_operator = _operator(subjects=[plug_subject], mapping=plug_mapping)
    plug_sub = ring_sub.model_copy(
        update={
            "ref": SimpleNamespace(
                kind="ha_event",
                id=event.event_id,
                source=SimpleNamespace(kind="plug_socket"),
            )
        }
    )
    plug_group = _group(sub_events=[plug_sub])
    plug_result = generate_candidates(
        plug_group,
        plug_operator,
        FakeModelSet.fixed({}),
        plug_mapping,
        ha_subjects={event.event_id: (plug_subject,)},
        ha_events={event.event_id: event},
    )
    plug_cand = next(c for c in plug_result.candidates if c.subject_id == "plugdev")
    assert CandidateSource.PLUG in plug_cand.sources
    assert all(c.subject_id != event.event_id for c in plug_result.candidates)

    delay_subject = ("device", "delaydev")
    delay_mapping = FakeMapping.from_pairs({delay_subject: "Circuit A"})
    delay_operator = _operator(subjects=[delay_subject], mapping=delay_mapping)
    delay_sub = ring_sub.model_copy(
        update={
            "ref": SimpleNamespace(
                kind="ha_event",
                id=event.event_id,
                source=SimpleNamespace(kind="delayed_response"),
            )
        }
    )
    delay_group = _group(sub_events=[delay_sub])
    delay_result = generate_candidates(
        delay_group,
        delay_operator,
        FakeModelSet.fixed({}),
        delay_mapping,
        ha_subjects={event.event_id: (delay_subject,)},
        ha_events={event.event_id: event},
    )
    delay_cand = next(c for c in delay_result.candidates if c.subject_id == "delaydev")
    assert CandidateSource.DELAYED_RESPONSE in delay_cand.sources
    assert all(c.subject_id != event.event_id for c in delay_result.candidates)


def test_missing_ha_event_with_ha_events_supplied_never_invents_a_transition() -> None:
    """An HA sub-event whose event lookup misses is absent, not an "on" step."""
    lamp = ("device", "lamp")
    mapping = FakeMapping.from_pairs({lamp: "Circuit A"})
    operator = _operator(subjects=[lamp], mapping=mapping)
    sub = SubEvent(
        sub_event_id="se-missing",
        kind=SubEventKind.HA_STATE,
        ref=EvidenceRef(kind="ha_event", id="hae-missing"),  # type: ignore[arg-type]
        observed_at=NOW,
        timestamp_uncertainty_s=0.0,
    )
    group = _group(sub_events=[sub])
    models = _RecordingModelSet(
        {"lamp": DeltaPrior(mean_w=120.0, sigma_w=3.0, sign="pos", model_version_id="mv")}
    )

    result = generate_candidates(
        group,
        operator,
        models,
        mapping,
        ha_subjects={"hae-missing": (lamp,)},
        ha_events={},
    )
    cand = next(c for c in result.candidates if c.subject_id == "lamp")
    assert cand.transition is None
    assert cand.evidence_terms["prior_fit"] == 0.0
    assert models.calls == [], "a missing event was treated as an 'on' transition"


def test_one_ha_entity_linked_to_two_devices_supplies_both_with_the_same_transition() -> None:
    lamp = ("device", "lamp")
    fan = ("device", "fan")
    mapping = FakeMapping.from_pairs({lamp: "Circuit A", fan: "Circuit A"})
    operator = _operator(subjects=[lamp, fan], mapping=mapping)
    event = HAEvent.make(
        entity_id="switch.dual_relay",
        observed_at=NOW,
        received_at=NOW,
        from_state="off",
        to_state="on",
        attributes_delta={"brightness": 255},
        linked=True,
    )
    group = _group(sub_events=[_ha_sub("se-1", event)])
    models = _RecordingModelSet(
        {
            "lamp": DeltaPrior(mean_w=120.0, sigma_w=3.0, sign="pos", model_version_id="mv"),
            "fan": DeltaPrior(mean_w=120.0, sigma_w=3.0, sign="pos", model_version_id="mv"),
        }
    )
    result = generate_candidates(
        group,
        operator,
        models,
        mapping,
        ha_subjects={event.event_id: (lamp, fan)},
        ha_events={event.event_id: event},
    )
    lamp_cand = next(c for c in result.candidates if c.subject_id == "lamp")
    fan_cand = next(c for c in result.candidates if c.subject_id == "fan")
    assert lamp_cand.transition == fan_cand.transition == "on"
    assert CandidateSource.LEARNED_PROFILE in lamp_cand.sources
    assert CandidateSource.LEARNED_PROFILE in fan_cand.sources
    assert {
        sid for sid, transition, attrs in models.calls if transition == "on" and attrs.get("brightness") == 255
    } == {"lamp", "fan"}


def test_component_subject_linked_to_ha_entity_gets_transition_and_attrs() -> None:
    component = ("component", "light_driver")
    mapping = FakeMapping.from_pairs({component: "Circuit A"})
    operator = _operator(subjects=[component], mapping=mapping)
    event = HAEvent.make(
        entity_id="light.driver",
        observed_at=NOW,
        received_at=NOW,
        from_state="off",
        to_state="on",
        attributes_delta={"brightness": 90},
        linked=True,
    )
    group = _group(sub_events=[_ha_sub("se-1", event)])
    models = _RecordingModelSet(
        {
            "light_driver": DeltaPrior(
                mean_w=120.0, sigma_w=3.0, sign="pos", model_version_id="mv"
            )
        }
    )
    result = generate_candidates(
        group,
        operator,
        models,
        mapping,
        ha_subjects={event.event_id: (component,)},
        ha_events={event.event_id: event},
    )
    cand = next(c for c in result.candidates if c.subject_id == "light_driver")
    assert cand.transition == "on"
    assert CandidateSource.LEARNED_PROFILE in cand.sources
    assert any(sid == "light_driver" and attrs == {"brightness": 90} for sid, _t, attrs in models.calls)


def test_pure_caller_with_device_colon_ref_keeps_legacy_transition_lookup() -> None:
    """Without ha_subjects/ha_events, legacy ``device:<id>`` refs still work."""
    lamp = ("device", "lamp")
    mapping = FakeMapping.from_pairs({lamp: "Circuit A"})
    operator = _operator(subjects=[lamp], mapping=mapping)
    base = _device_sub("se-legacy", "lamp")
    sub = base.model_copy(
        update={
            "ref": SimpleNamespace(
                kind="ha_event",
                id="device:lamp",
                to_state="on",
                attributes_delta={"brightness": 42},
            )
        }
    )
    group = _group(sub_events=[sub])
    models = _RecordingModelSet(
        {"lamp": DeltaPrior(mean_w=120.0, sigma_w=3.0, sign="pos", model_version_id="mv")}
    )
    result = generate_candidates(group, operator, models, mapping)
    cand = next(c for c in result.candidates if c.subject_id == "lamp")
    assert cand.transition == "on"
    assert any(sid == "lamp" and attrs == {"brightness": 42} for sid, _t, attrs in models.calls)
