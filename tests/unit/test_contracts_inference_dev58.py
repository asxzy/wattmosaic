"""dev.58: result_id must be a content hash over the full record payload.

Chloe dev.55 F8: 80 result_ids were reused across 160 records whose payloads
differed (status/unknowns/groups/candidates/matches/residuals). The id must
change when any content field changes, while staying deterministic and
order-independent, and must NOT depend on computed_at (replay determinism).
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from wattmosaic_engine.contracts.foundation import (
    Bounds,
    ConfidenceVectorV3,
    EstimateStatus,
    EvidenceRef,
    IdentifiabilityStatus,
    InferenceMethod,
    VersionTriple,
)
from wattmosaic_engine.contracts.inference import (
    CandidateHypothesis,
    CandidateSource,
    DeviceEstimate,
    DeviceGroupEstimate,
    JointInferenceResult,
    MatchState,
    UnknownEstimate,
)
from wattmosaic_engine.contracts.measurement import EventGroupStatus

T0 = datetime(2026, 1, 1, tzinfo=UTC)
T1 = T0 + timedelta(seconds=5)
VERSIONS = VersionTriple(
    topology_version_id="topo-1",
    mapping_version_id="map-1",
    model_set_id="mset-0123456789ab",
)
EVIDENCE = [EvidenceRef(kind="event_group", id="grp-1")]


def _device_estimate(
    subject_id: str = "dev-1",
    *,
    point_w: float | None = 100.0,
    status: EstimateStatus = EstimateStatus.ESTIMATED,
    identifiability: IdentifiabilityStatus = IdentifiabilityStatus.IDENTIFIABLE,
) -> DeviceEstimate:
    return DeviceEstimate(
        subject_kind="device",
        subject_id=subject_id,
        point_w=point_w,
        bounds=Bounds(lower_w=90.0, upper_w=110.0, basis="posterior"),
        status=status,
        identifiability=identifiability,
        method=InferenceMethod.JOINT_DELTA,
        confidence=ConfidenceVectorV3(measurement_quality=0.9, event_association=0.8),
        group_id=None,
        allocation_rule=None,
        source_reader_ids=["r1"],
        evidence_refs=list(EVIDENCE),
        versions=VERSIONS,
        updated_at=T0,
    )


def _group_estimate(group_id: str = "g1", *, point_w: float | None = 100.0) -> DeviceGroupEstimate:
    return DeviceGroupEstimate(
        group_id=group_id,
        member_ids=["dev-1", "dev-2"],
        point_w=point_w,
        bounds=Bounds(lower_w=80.0, upper_w=120.0, basis="group_sum"),
        identifiability=IdentifiabilityStatus.GROUP_IDENTIFIABLE,
        source_reader_ids=["r1"],
        evidence_refs=list(EVIDENCE),
        versions=VERSIONS,
        updated_at=T0,
    )


def _unknown(
    scope: str = "r1",
    *,
    delta_w: float | None = 50.0,
    point_w: float | None = None,
    profile_id: str | None = None,
) -> UnknownEstimate:
    return UnknownEstimate(
        scope_reader_id=scope,
        delta_w=delta_w,
        point_w=point_w,
        sigma_w=10.0,
        profile_id=profile_id,
    )


def _candidate(candidate_id: str = "cand-1", *, filtered: bool = False) -> CandidateHypothesis:
    return CandidateHypothesis(
        candidate_id=candidate_id,
        subject_kind="device",
        subject_id="dev-1",
        sources=[CandidateSource.HA_STATE],
        transition="off->on",
        evidence_terms={"delta_match": 0.9, "prior": 0.5},
        filtered=filtered,
        filter_reason=None,
    )


def _result(**overrides: object) -> JointInferenceResult:
    data: dict[str, object] = {
        "result_id": "",
        "event_group_id": "grp-1",
        "event_group_revision": 2,
        "status": EventGroupStatus.PROVISIONAL,
        "device_estimates": [_device_estimate()],
        "group_estimates": [],
        "unknown_estimates": [],
        "candidates": [],
        "matches": {},
        "residual_w_by_reader": {"r1": 0.0},
        "versions": VERSIONS,
        "computed_at": T0,
    }
    data.update(overrides)
    return JointInferenceResult(**data)  # type: ignore[arg-type]


def test_result_id_changes_when_status_differs_dev58() -> None:
    provisional = _result(status=EventGroupStatus.PROVISIONAL)
    unresolved = _result(status=EventGroupStatus.UNRESOLVED)
    confirmed = _result(status=EventGroupStatus.CONFIRMED)
    assert provisional.result_id != unresolved.result_id
    assert provisional.result_id != confirmed.result_id
    assert unresolved.result_id != confirmed.result_id
    assert provisional.result_id.startswith("res-")


def test_result_id_changes_when_unknown_estimates_differ_dev58() -> None:
    no_unknowns = _result(unknown_estimates=[])
    with_placeholder = _result(unknown_estimates=[_unknown(delta_w=None, point_w=None, profile_id=None)])
    with_value = _result(unknown_estimates=[_unknown(delta_w=50.0, point_w=50.0, profile_id="p1")])
    assert no_unknowns.result_id != with_placeholder.result_id
    assert no_unknowns.result_id != with_value.result_id
    assert with_placeholder.result_id != with_value.result_id


def test_result_id_changes_when_group_estimates_differ_dev58() -> None:
    none_groups = _result(group_estimates=[])
    one_group = _result(group_estimates=[_group_estimate("g1")])
    other_group = _result(group_estimates=[_group_estimate("g2")])
    assert none_groups.result_id != one_group.result_id
    assert one_group.result_id != other_group.result_id


def test_result_id_changes_when_candidates_differ_dev58() -> None:
    none_cand = _result(candidates=[])
    one_cand = _result(candidates=[_candidate("cand-1")])
    filtered = _result(candidates=[_candidate("cand-1", filtered=True)])
    assert none_cand.result_id != one_cand.result_id
    assert one_cand.result_id != filtered.result_id


def test_result_id_changes_when_matches_differ_dev58() -> None:
    no_matches = _result(matches={})
    proposed = _result(matches={"dev-1": MatchState.PROPOSED})
    confirmed = _result(matches={"dev-1": MatchState.CONFIRMED})
    assert no_matches.result_id != proposed.result_id
    assert proposed.result_id != confirmed.result_id


def test_result_id_changes_when_residuals_differ_dev58() -> None:
    zero = _result(residual_w_by_reader={"r1": 0.0})
    none_val = _result(residual_w_by_reader={"r1": None})
    other_val = _result(residual_w_by_reader={"r1": 5.0})
    other_key = _result(residual_w_by_reader={"r2": 0.0})
    missing = _result(residual_w_by_reader={})
    assert zero.result_id != none_val.result_id
    assert zero.result_id != other_val.result_id
    assert zero.result_id != other_key.result_id
    assert zero.result_id != missing.result_id


def test_result_id_is_order_independent_for_full_payload_dev58() -> None:
    a = _result(
        device_estimates=[_device_estimate("dev-1", point_w=1.0), _device_estimate("dev-2", point_w=2.0)],
        group_estimates=[_group_estimate("g1"), _group_estimate("g2", point_w=90.0)],
        unknown_estimates=[_unknown("r1", delta_w=10.0), _unknown("r2", delta_w=20.0)],
        candidates=[_candidate("c1"), _candidate("c2")],
        matches={"dev-2": MatchState.PROPOSED, "dev-1": MatchState.CONFIRMED},
        residual_w_by_reader={"r2": 1.0, "r1": 0.0},
    )
    b = _result(
        device_estimates=[_device_estimate("dev-2", point_w=2.0), _device_estimate("dev-1", point_w=1.0)],
        group_estimates=[_group_estimate("g2", point_w=90.0), _group_estimate("g1")],
        unknown_estimates=[_unknown("r2", delta_w=20.0), _unknown("r1", delta_w=10.0)],
        candidates=[_candidate("c2"), _candidate("c1")],
        matches={"dev-1": MatchState.CONFIRMED, "dev-2": MatchState.PROPOSED},
        residual_w_by_reader={"r1": 0.0, "r2": 1.0},
    )
    assert a.result_id == b.result_id


def test_result_id_ignores_computed_at_for_replay_determinism_dev58() -> None:
    a = _result(computed_at=T0)
    b = _result(computed_at=T1)
    assert a.result_id == b.result_id


def test_result_id_same_payload_same_id_dev58() -> None:
    assert _result().result_id == _result().result_id


def test_dev55_reused_id_pair_distinct_payloads_dev58() -> None:
    # Mirrors dev.55 F8: same group/rev/versions/estimates shape, but one record
    # is provisional with no unknowns and the other unresolved with a placeholder.
    provisional = _result(
        event_group_id="grp-4903039d450af68e",
        event_group_revision=7,
        status=EventGroupStatus.PROVISIONAL,
        device_estimates=[_device_estimate("dev-x", point_w=42.0)],
        unknown_estimates=[],
        residual_w_by_reader={"ct_main": 0.0},
    )
    unresolved = _result(
        event_group_id="grp-4903039d450af68e",
        event_group_revision=7,
        status=EventGroupStatus.UNRESOLVED,
        device_estimates=[_device_estimate("dev-x", point_w=42.0)],
        unknown_estimates=[_unknown("ct_main", delta_w=None, point_w=None)],
        residual_w_by_reader={"ct_main": 0.0},
    )
    assert provisional.result_id != unresolved.result_id


def test_result_id_distinguishes_dev55_reused_pairs_dev58() -> None:
    """Exact dev.55 F8 reused-id examples now derive distinct content hashes."""
    # res-cd672ff8c97cf504: rev 2 provisional vs rev 3 unresolved.
    a = _result(
        event_group_id="grp-cd672ff8c97cf504",
        event_group_revision=2,
        status=EventGroupStatus.PROVISIONAL,
        device_estimates=[_device_estimate("dev-1", point_w=100.0)],
        unknown_estimates=[],
    )
    b = _result(
        event_group_id="grp-cd672ff8c97cf504",
        event_group_revision=3,
        status=EventGroupStatus.UNRESOLVED,
        device_estimates=[_device_estimate("dev-1", point_w=100.0)],
        unknown_estimates=[_unknown("r1", delta_w=None, point_w=None)],
    )
    assert a.result_id != b.result_id

    # grp-4903039d450af68e rev 7 provisional and rev 8 confirmed.
    c = _result(
        event_group_id="grp-4903039d450af68e",
        event_group_revision=7,
        status=EventGroupStatus.PROVISIONAL,
        device_estimates=[_device_estimate("dev-x", point_w=42.0)],
    )
    d = _result(
        event_group_id="grp-4903039d450af68e",
        event_group_revision=8,
        status=EventGroupStatus.CONFIRMED,
        device_estimates=[_device_estimate("dev-x", point_w=42.0)],
    )
    assert c.result_id != d.result_id
    # Even holding revision constant, status alone separates them.
    assert c.result_id != _result(
        event_group_id="grp-4903039d450af68e",
        event_group_revision=7,
        status=EventGroupStatus.CONFIRMED,
        device_estimates=[_device_estimate("dev-x", point_w=42.0)],
    ).result_id
