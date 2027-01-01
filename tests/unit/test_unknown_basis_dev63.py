"""Item 205 (dev.63): additive unknown-row disclosure (own reader delta + basis).

Live ``grp-5a4ae864ee14e801`` rev 9 had numeric unknown rows that disagreed with
the same-revision reader delta (L1 1629.60 vs 1658.96, sub_l1 1303.22 vs
1338.52, sub_l2 1629.69 vs 1650.32): the solver's ΔU ridge split, not a second
measurement.  ``UnknownEstimate`` gains two additive-optional disclosure fields:

* ``own_reader_delta_w`` — the scope's own numeric reader delta for the group
  and revision, or ``None`` when it has none (never a fabricated 0.0);
* ``basis`` — ``"own_step"`` when the published ``delta_w`` matches that own
  delta (within 1e-6 W), ``"solver_split"`` when a numeric own delta exists and
  the published solver split differs, and ``None`` when there is no own delta or
  no published delta (unresolved / placeholder rows).

``delta_w``, ``unknown_w``, ``unknown_share`` and the learning gate keep their
existing numbers, persistence round-trips through the stored JSON, and
``result_id`` ignores the two disclosure fields so existing result ids stay
stable and replay stays deterministic.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from types import SimpleNamespace

import numpy as np
import pytest
from wattmosaic_engine.contracts import (
    EventGroupStatus,
    EventInferenceRecord,
    EvidenceRef,
    LearningObservation,
    ModelBasis,
    UnknownEstimate,
)
from wattmosaic_engine.inference.orchestrator import (
    _unknown_estimates,
    infer_group,
)
from wattmosaic_engine.learning.sample_filter import (
    GateInputs,
    GateRejection,
    evaluate_gate,
)
from wattmosaic_engine.runtime.interfaces import UnknownPrior
from wattmosaic_engine.storage.database import Database

from tests.support.fakes import (
    FakeModelSet,
    FakeResidual,
    InMemoryHistory,
    InMemoryMatchStore,
)
from tests.unit.test_unknown_split_dev37 import (
    _TREE,
    T0,
    VT,
    _group,
    _operator,
    _reader_delta,
)


def _infer(
    group,
    operator,
    *,
    lambda_u: float = 0.25,
    at: datetime = T0,
):
    residual = FakeResidual(
        UnknownPrior(
            scope_reader_id="x",
            mu_w=0.0,
            sigma_w=200.0,
            lambda_u=lambda_u,
        )
    )
    return infer_group(
        group,
        operator,
        FakeModelSet.fixed({}),
        residual,
        InMemoryHistory(),
        InMemoryMatchStore(),
        VT,
        lambda: at,
    )


def _by_scope(result) -> dict[str, UnknownEstimate]:
    return {u.scope_reader_id: u for u in result.unknown_estimates}


# --------------------------------------------------------------------------- #
# (a) own delta present and solver split differs -> solver_split
# --------------------------------------------------------------------------- #


def test_solver_split_discloses_own_reader_delta_and_keeps_published_delta() -> None:
    operator = _operator(_TREE, ("refoss_main_panel_l1",))
    group = _group(
        [_reader_delta("refoss_main_panel_l1", 105.188, 19.093717185605847)],
        "grp-d59d-dev63",
    )
    result = _infer(group, operator, lambda_u=0.25)
    unknown = _by_scope(result)["refoss_main_panel_l1"]

    # The published solver split is unchanged, and it genuinely differs from
    # the reader's own measured step by the ridge/constraint split.
    assert unknown.delta_w == pytest.approx(104.94886785, abs=0.1)
    assert unknown.delta_w != pytest.approx(105.188, abs=0.1)
    assert unknown.own_reader_delta_w == pytest.approx(105.188, abs=1e-12)
    assert unknown.own_reader_delta_w != unknown.delta_w
    assert unknown.basis == "solver_split"


def test_multi_reader_live_shape_rows_disclose_their_own_measured_step() -> None:
    readers = (
        "refoss_sub_panel_bar_fridge_1",
        "refoss_sub_panel_upper_floor_hrv",
        "refoss_main_panel_l1",
        "refoss_sub_panel_l2",
        "refoss_sub_panel_boiler",
    )
    deltas = [
        _reader_delta("refoss_sub_panel_bar_fridge_1", -21.756, 1.0),
        _reader_delta("refoss_sub_panel_upper_floor_hrv", -141.56, 1.0),
        _reader_delta("refoss_main_panel_l1", -167.906, 19.093717185605847),
        _reader_delta("refoss_sub_panel_l2", -159.8325, 13.608715905471435),
        _reader_delta("refoss_sub_panel_boiler", -10.181, 1.0),
    ]
    operator = _operator(_TREE, readers)
    group = _group(deltas, "grp-2bfce-dev63")
    result = _infer(group, operator, lambda_u=0.25)
    by_scope = _by_scope(result)
    own = {rd.reader_id: rd.delta_w for rd in deltas}
    assert set(by_scope) == set(readers)
    for reader in readers:
        row = by_scope[reader]
        assert row.delta_w == pytest.approx(
            {
                "refoss_sub_panel_bar_fridge_1": -21.755779,
                "refoss_sub_panel_upper_floor_hrv": -141.559030,
                "refoss_main_panel_l1": -8.030122,
                "refoss_sub_panel_l2": 13.638079,
                "refoss_sub_panel_boiler": -10.180851,
            }[reader],
            abs=0.05,
        )
        assert row.own_reader_delta_w == pytest.approx(own[reader], abs=1e-12)
        # Every one of these splits differs from its own reader step.
        assert row.basis == "solver_split", reader


# --------------------------------------------------------------------------- #
# (b) own delta matches the published unknown -> own_step
# --------------------------------------------------------------------------- #


def test_matching_own_reader_delta_is_basis_own_step() -> None:
    operator = _operator(_TREE, ("refoss_main_panel_l1",))
    group = _group(
        [_reader_delta("refoss_main_panel_l1", 105.188, 19.093717185605847)],
        "grp-own-step-dev63",
    )
    result = _infer(group, operator, lambda_u=0.0)
    unknown = _by_scope(result)["refoss_main_panel_l1"]
    assert unknown.delta_w == pytest.approx(105.188, abs=1e-9)
    assert unknown.own_reader_delta_w == pytest.approx(105.188, abs=1e-12)
    assert unknown.basis == "own_step"


def test_basis_uses_one_microwatt_match_tolerance() -> None:
    operator = _operator({"r1": {}}, ("r1",))
    inside = _unknown_estimates(
        operator,
        (),
        ["r1"],
        np.array([100.0]),
        {"r1"},
        own_deltas={"r1": 100.0 + 5e-7},
    )[0]
    assert inside.own_reader_delta_w == pytest.approx(100.0 + 5e-7, abs=1e-12)
    assert inside.basis == "own_step"

    outside = _unknown_estimates(
        operator,
        (),
        ["r1"],
        np.array([100.0]),
        {"r1"},
        own_deltas={"r1": 100.0 + 2e-6},
    )[0]
    assert outside.basis == "solver_split"


# --------------------------------------------------------------------------- #
# (c) no own reader delta -> both fields None
# --------------------------------------------------------------------------- #


def test_scope_without_own_numeric_reader_delta_has_no_disclosure() -> None:
    tree = {
        "refoss_main_panel_l1": {
            "refoss_main_panel_ensuite_in_floor_heating": {},
            "refoss_sub_panel_l2": {"refoss_sub_panel_bar_fridge_1": {}},
        }
    }
    operator = _operator(tree, ("refoss_main_panel_l1",))
    group = _group(
        [
            _reader_delta("refoss_main_panel_l1", 80.0, 5.0),
            _reader_delta("refoss_main_panel_ensuite_in_floor_heating", None, None),
        ],
        "grp-missing-dev63",
    )
    result = _infer(group, operator, lambda_u=0.25)
    by_scope = _by_scope(result)
    child = by_scope["refoss_main_panel_ensuite_in_floor_heating"]
    assert child.delta_w is None
    assert child.own_reader_delta_w is None
    assert child.basis is None
    # The stepped parent still discloses its own measured step.
    parent = by_scope["refoss_main_panel_l1"]
    assert parent.own_reader_delta_w == pytest.approx(80.0, abs=1e-12)
    assert parent.delta_w is not None
    assert parent.basis in {"own_step", "solver_split"}


# --------------------------------------------------------------------------- #
# (d) delta_w None (provisional/unresolved) -> basis None, own may be numeric
# --------------------------------------------------------------------------- #


def test_placeholder_unknown_row_has_no_basis_but_keeps_own_reader_delta() -> None:
    operator = _operator(_TREE, ("refoss_main_panel_l1",))
    group = _group(
        [_reader_delta("refoss_main_panel_l1", 105.188, 19.093717185605847)],
        "grp-unresolved-dev63",
    ).model_copy(update={"status": EventGroupStatus.PROVISIONAL})
    result = _infer(group, operator, lambda_u=0.25)
    unknown = _by_scope(result)["refoss_main_panel_l1"]
    assert unknown.delta_w is None
    assert unknown.own_reader_delta_w == pytest.approx(105.188, abs=1e-12)
    assert unknown.basis is None


# --------------------------------------------------------------------------- #
# (e) legacy persisted JSON without the fields loads and dumps None
# --------------------------------------------------------------------------- #


def test_legacy_unknown_estimate_json_loads_with_new_fields_none() -> None:
    legacy = UnknownEstimate.model_validate(
        {
            "scope_reader_id": "r1",
            "delta_w": 42.5,
            "point_w": None,
            "sigma_w": 2.0,
            "profile_id": "unknown_scope",
            "event_group_id": None,
            "versions": None,
        }
    )
    assert legacy.own_reader_delta_w is None
    assert legacy.basis is None
    dumped = legacy.model_dump(mode="json")
    assert dumped["own_reader_delta_w"] is None
    assert dumped["basis"] is None
    assert dumped["delta_w"] == 42.5


def test_legacy_result_json_without_disclosure_fields_loads_and_dumps_none() -> None:
    result_payload = {
        "result_id": "",
        "event_group_id": "grp-legacy",
        "event_group_revision": 1,
        "status": "confirmed",
        "device_estimates": [],
        "group_estimates": [],
        "unknown_estimates": [
            {
                "scope_reader_id": "r1",
                "delta_w": 42.5,
                "point_w": None,
                "sigma_w": 2.0,
                "profile_id": "unknown_scope",
            }
        ],
        "candidates": [],
        "matches": {},
        "residual_w_by_reader": {"r1": 0.0},
        "versions": {
            "topology_version_id": "topo-1",
            "mapping_version_id": "map-1",
            "model_set_id": "mset-1",
        },
        "computed_at": T0.isoformat(),
    }
    from wattmosaic_engine.contracts import JointInferenceResult

    result = JointInferenceResult.model_validate(result_payload)
    unknown = result.unknown_estimates[0]
    assert unknown.delta_w == 42.5
    assert unknown.own_reader_delta_w is None
    assert unknown.basis is None
    dumped = result.model_dump(mode="json")
    assert dumped["unknown_estimates"][0]["own_reader_delta_w"] is None
    assert dumped["unknown_estimates"][0]["basis"] is None


# --------------------------------------------------------------------------- #
# (f) unknown_share / learning gate numbers are unchanged
# --------------------------------------------------------------------------- #


def test_unknown_share_and_learning_gate_numbers_unchanged() -> None:
    readers = (
        "refoss_sub_panel_bar_fridge_1",
        "refoss_sub_panel_upper_floor_hrv",
        "refoss_main_panel_l1",
        "refoss_sub_panel_l2",
        "refoss_sub_panel_boiler",
    )
    deltas = [
        _reader_delta("refoss_sub_panel_bar_fridge_1", -21.756, 1.0),
        _reader_delta("refoss_sub_panel_upper_floor_hrv", -141.56, 1.0),
        _reader_delta("refoss_main_panel_l1", -167.906, 19.093717185605847),
        _reader_delta("refoss_sub_panel_l2", -159.8325, 13.608715905471435),
        _reader_delta("refoss_sub_panel_boiler", -10.181, 1.0),
    ]
    operator = _operator(_TREE, readers)
    group = _group(deltas, "grp-shares-dev63")
    result = _infer(group, operator, lambda_u=0.25)

    observations = [
        SimpleNamespace(subject_id=f"dev{index}", endpoint_id=reader)
        for index, reader in enumerate(readers)
    ]
    from wattmosaic_engine.core.runtime import RuntimeMixin

    shares = RuntimeMixin._unknown_share_for_subject(  # noqa: SLF001
        None, result, group, operator, observations
    )
    assert shares == pytest.approx(
        {
            "dev0": 0.06224927370355307,
            "dev1": 0.30163963877588823,
            "dev2": 0.30163963877588823,
            "dev3": 0.30163963877588823,
            "dev4": 0.030128036800729903,
        },
        abs=1e-9,
    )

    def observation(subject: str) -> LearningObservation:
        return LearningObservation(
            observation_id=f"obs-{subject}",
            subject_kind="device",
            subject_id=subject,
            endpoint_id="refoss_main_panel_l1",
            event_group_ref=EvidenceRef(kind="event_group", id="grp-shares-dev63"),
            transition="on",
            attributes={},
            delta_w=50.0,
            status="confirmed",
            rejection_reason=None,
            identifiability="identifiable",
            basis=ModelBasis.DELTA,
            created_at=T0,
        )

    def gate_inputs(share: float) -> GateInputs:
        return GateInputs(
            group_status=EventGroupStatus.CONFIRMED,
            measurement_quality_ok=True,
            unknown_share=share,
            edges_confirmed=True,
            relationship_suspected=False,
            independent_event=True,
            model_consistent=True,
        )

    low = evaluate_gate(
        observation("dev0"), gate_inputs(shares["dev0"]), clock=lambda: T0
    )
    high = evaluate_gate(
        observation("dev1"), gate_inputs(shares["dev1"]), clock=lambda: T0
    )
    assert low.accepted is True
    assert low.rejection_reason is None
    assert high.accepted is False
    assert high.rejection_reason is GateRejection.UNKNOWN_ALTERNATIVE_SHARE


# --------------------------------------------------------------------------- #
# (g) persistence round-trip
# --------------------------------------------------------------------------- #


def test_disclosure_fields_round_trip_through_stored_record(tmp_path) -> None:
    operator = _operator(_TREE, ("refoss_main_panel_l1",))
    group = _group(
        [_reader_delta("refoss_main_panel_l1", 105.188, 19.093717185605847)],
        "grp-persist-dev63",
    )
    result = _infer(group, operator, lambda_u=0.25)
    record = EventInferenceRecord(
        record_id="rec-persist-dev63",
        event_group_id=group.group_id,
        interpretation_revision=1,
        previous_record_id=None,
        result=result,
        reason="initial",
        created_at=T0,
    )
    db = Database(tmp_path / "dev63.db")
    try:
        repo = db.repos.evidence
        repo.put_record(record)
        stored = repo.records_for_group(group.group_id)
        assert len(stored) == 1
        restored = stored[0]
        assert restored.result.result_id == result.result_id
        assert restored.result.unknown_estimates == result.unknown_estimates
        restored_unknown = restored.result.unknown_estimates[0]
        assert restored_unknown.own_reader_delta_w == pytest.approx(105.188, abs=1e-12)
        assert restored_unknown.basis == "solver_split"
        assert restored_unknown.delta_w == pytest.approx(result.unknown_estimates[0].delta_w)
    finally:
        db.close()


# --------------------------------------------------------------------------- #
# (h) result_id deterministic on replay and unchanged by disclosure fields
# --------------------------------------------------------------------------- #


def test_result_id_is_deterministic_on_replay_and_ignores_disclosure_fields() -> None:
    operator = _operator(_TREE, ("refoss_main_panel_l1",))
    group = _group(
        [_reader_delta("refoss_main_panel_l1", 105.188, 19.093717185605847)],
        "grp-replay-dev63",
    )
    first = _infer(group, operator, lambda_u=0.25, at=T0)
    replay = _infer(group, operator, lambda_u=0.25, at=T0 + timedelta(minutes=7))
    assert first.unknown_estimates[0].own_reader_delta_w is not None
    assert first.unknown_estimates[0].basis == "solver_split"
    assert first.result_id == replay.result_id
    # The disclosure fields are excluded from the content hash: the same payload
    # without them (the pre-dev.63 shape) derives the identical id.
    legacy_unknown = first.unknown_estimates[0].model_copy(
        update={"own_reader_delta_w": None, "basis": None}
    )
    legacy_payload = first.model_dump(mode="python")
    legacy_payload.pop("result_id")
    legacy_payload["unknown_estimates"] = [legacy_unknown]
    from wattmosaic_engine.contracts import JointInferenceResult

    legacy = JointInferenceResult.model_validate(legacy_payload)
    assert legacy.result_id == first.result_id
    # A genuine content difference still changes the id.
    changed_payload = first.model_dump(mode="python")
    changed_payload.pop("result_id")
    changed_payload["unknown_estimates"] = [
        first.unknown_estimates[0].model_copy(update={"delta_w": 90.0})
    ]
    changed_result = JointInferenceResult.model_validate(changed_payload)
    assert changed_result.result_id != first.result_id
