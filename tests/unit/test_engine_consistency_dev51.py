"""dev.51 engine consistency regressions (failing-first).

Four defects surfaced in the dev.49 live capture:

1. ``reconciliation.unknown_w`` published ``0.0`` for an empty unknown set
   while the read view could not show which unknown-scope estimates produced a
   numeric total.  Decision B: publish ``unknown_w`` as the sum of the latest
   inference result's *constrained* unknown-scope estimates; ``null`` when any
   estimate is unconstrained or there are none (HB §18: never fabricate 0.0).
   A numeric total carries bounded provenance in ``InferenceSnapshot
   .unknown_estimates`` (same scopes/values plus source group/versions); a
   ``null`` total carries no provenance entry.  The balance stays honest
   (``main = identified + group + unknown + residual``) and matches the
   orchestrator/assembler semantics (HB §17 step 7: fridge unknown ≈ 150 W).
2. ``reconciliation_from_estimates`` silently ignored unconstrained entries
   instead of returning ``None`` and did not apply the non-negative clamp.
3. Placeholder rows on ``/devices`` and ``/devices/{id}`` re-read
   ``_v3_snapshot()`` per helper, so a snapshot publish mid-request stamped
   placeholders with a different instant than the captured snapshot.  One
   snapshot is captured per read and every placeholder uses its ``computed_at``.
4. ``/matrix`` and its reader drill stamped ``generated_at`` from the request
   clock (and re-read live state) instead of the frozen snapshot instant.
   Both now render one captured snapshot with ``generated_at =
   snapshot.computed_at`` (clock fallback only when the snapshot has no stamp).
"""

from __future__ import annotations

from datetime import timedelta
from types import SimpleNamespace
from typing import Any

import pytest
from wattmosaic_engine.contracts import (
    EventGroupStatus,
    JointInferenceResult,
    UnknownEstimate,
    VersionTriple,
)
from wattmosaic_engine.core.snapshot import AssembleInputs, SnapshotAssembler
from wattmosaic_engine.inference.estimates import reconciliation_from_estimates

from tests.unit.test_devices_inventory_dev41 import (
    COMPONENT,
    GALLERY,
    MAPPED,
    PLACED_BLANK,
    PLACED_STRIP,
    PLACED_TOILET,
    T0,
    _core,
)
from tests.unit.test_matrix_numeric_dev46 import (
    NOW,
    _cell,
    _estimate,
    _Facade,
    _snapshot,
)

VT = VersionTriple(
    topology_version_id="topo-dev51",
    mapping_version_id="map-dev51",
    model_set_id="mset-dev51",
)


# --------------------------------------------------------------------------- #
# 1. Unknown power: numeric only from constrained estimates + provenance.
# --------------------------------------------------------------------------- #


def _assembled(
    unknowns: list[UnknownEstimate], *, group_id: str = "grp-dev51-unknown"
) -> Any:
    result = JointInferenceResult(
        event_group_id=group_id,
        event_group_revision=2,
        status=EventGroupStatus.CONFIRMED,
        device_estimates=[],
        group_estimates=[],
        unknown_estimates=unknowns,
        candidates=[],
        matches={},
        residual_w_by_reader={"Main": None},
        versions=VT,
        computed_at=T0,
    )
    assembler = SnapshotAssembler(
        SimpleNamespace(put_snapshot=lambda _s: True), lambda: T0
    )
    return assembler.on_result(
        result,
        inputs=AssembleInputs(result=result, root_reader_ids=("Main",)),
    )


def test_assembler_empty_unknown_set_publishes_null_not_zero() -> None:
    snapshot = _assembled([])
    assert snapshot.reconciliation.unknown_w is None
    assert not snapshot.unknown_estimates


def test_assembler_unknown_provenance_sums_to_numeric_unknown_w() -> None:
    unknowns = [
        UnknownEstimate(scope_reader_id="refoss_main_panel_l1", delta_w=131.20182040876443),
        UnknownEstimate(scope_reader_id="refoss_main_panel_l2", delta_w=44.4799201583387),
    ]
    snapshot = _assembled(unknowns)
    unknown_w = snapshot.reconciliation.unknown_w
    assert unknown_w == pytest.approx(
        131.20182040876443 + 44.4799201583387
    )
    provenance = snapshot.unknown_estimates
    assert provenance is not None
    assert [u.scope_reader_id for u in provenance] == [
        "refoss_main_panel_l1",
        "refoss_main_panel_l2",
    ]
    assert [u.delta_w for u in provenance] == pytest.approx(
        [131.20182040876443, 44.4799201583387]
    )
    assert sum(float(u.delta_w) for u in provenance if u.delta_w is not None) == pytest.approx(
        unknown_w
    )
    # Bounded provenance: the newest group's scopes only, with source context.
    assert all(u.event_group_id == "grp-dev51-unknown" for u in provenance)
    assert all(u.versions == VT for u in provenance)


def test_assembler_unconstrained_unknown_has_no_provenance_entry() -> None:
    snapshot = _assembled(
        [
            UnknownEstimate(scope_reader_id="Main", delta_w=10.0),
            UnknownEstimate(scope_reader_id="Circuit A", delta_w=None),
        ]
    )
    assert snapshot.reconciliation.unknown_w is None
    assert snapshot.unknown_estimates is None


def test_assembler_negative_unknown_has_no_provenance_entry() -> None:
    snapshot = _assembled([UnknownEstimate(scope_reader_id="Main", delta_w=-3.0)])
    assert snapshot.reconciliation.unknown_w is None
    assert snapshot.unknown_estimates is None


def test_assembler_constrained_zero_unknown_keeps_provenance() -> None:
    snapshot = _assembled([UnknownEstimate(scope_reader_id="Main", delta_w=0.0)])
    assert snapshot.reconciliation.unknown_w == pytest.approx(0.0)
    provenance = snapshot.unknown_estimates
    assert provenance is not None
    assert len(provenance) == 1
    assert provenance[0].scope_reader_id == "Main"
    assert provenance[0].delta_w == pytest.approx(0.0)


def test_reconciliation_from_estimates_matches_the_unknown_rules() -> None:
    mixed = reconciliation_from_estimates(
        devices=[],
        unknowns=[
            UnknownEstimate(scope_reader_id="a", delta_w=10.0),
            UnknownEstimate(scope_reader_id="b", delta_w=None),
        ],
    )
    assert mixed.unknown_w is None

    empty = reconciliation_from_estimates(devices=[], unknowns=[])
    assert empty.unknown_w is None

    constrained_zero = reconciliation_from_estimates(
        devices=[], unknowns=[UnknownEstimate(scope_reader_id="a", delta_w=0.0)]
    )
    assert constrained_zero.unknown_w == pytest.approx(0.0)

    negative = reconciliation_from_estimates(
        devices=[], unknowns=[UnknownEstimate(scope_reader_id="a", delta_w=-3.0)]
    )
    assert negative.unknown_w is None

    tiny = reconciliation_from_estimates(
        devices=[], unknowns=[UnknownEstimate(scope_reader_id="a", delta_w=-1e-13)]
    )
    assert tiny.unknown_w == pytest.approx(0.0)


def test_snapshot_unknown_provenance_round_trips_json() -> None:
    snapshot = _assembled(
        [UnknownEstimate(scope_reader_id="Main", delta_w=150.0)]
    )
    restored = snapshot.model_validate_json(snapshot.model_dump_json())
    assert restored.unknown_estimates == snapshot.unknown_estimates
    assert restored.reconciliation.unknown_w == pytest.approx(150.0)


# --------------------------------------------------------------------------- #
# 2. Placeholder rows use one captured snapshot per /devices read.
# --------------------------------------------------------------------------- #


def test_placeholder_stamps_use_the_single_captured_snapshot(tmp_path) -> None:
    core, db = _core(tmp_path)
    try:
        first = core._v3_snapshot()  # noqa: SLF001
        assert first is not None
        newer = first.model_copy(
            update={
                "snapshot_id": "snap-dev51-newer",
                "computed_at": T0 + timedelta(seconds=30),
            }
        )
        calls = {"n": 0}

        def changing_snapshot() -> Any:
            calls["n"] += 1
            return first if calls["n"] == 1 else newer

        core._v3_snapshot = changing_snapshot  # type: ignore[method-assign]
        rows = {row.subject_id: row for row in core.devices_v3()}
        placeholders = (
            GALLERY,
            PLACED_TOILET,
            PLACED_STRIP,
            PLACED_BLANK,
            COMPONENT,
        )
        for subject_id in placeholders:
            assert rows[subject_id].point_w is None, subject_id
            assert rows[subject_id].updated_at == T0, subject_id
        # The published estimate keeps its own stored stamp.
        assert rows[MAPPED].updated_at == T0

        # Detail and list use the same snapshot instant when the snapshot is
        # stable, even while the clock ticks.
        core._v3_snapshot = lambda: first  # type: ignore[method-assign]
        ticks = iter(range(1, 100))
        core._clock = lambda: T0 + timedelta(seconds=next(ticks))  # noqa: SLF001
        listed = {row.subject_id: row for row in core.devices_v3()}
        detail = core.device_v3(PLACED_TOILET)
        assert detail.updated_at == listed[PLACED_TOILET].updated_at == T0
    finally:
        db.close()


# --------------------------------------------------------------------------- #
# 3. Matrix grid and reader drill carry the snapshot instant and totals.
# --------------------------------------------------------------------------- #


def test_matrix_grid_and_reader_drill_share_snapshot_instant_and_totals() -> None:
    stamp = NOW - timedelta(seconds=45)
    ticks = iter(
        [
            NOW,
            NOW + timedelta(seconds=1),
            NOW + timedelta(seconds=2),
            NOW + timedelta(seconds=3),
        ]
    )
    facade = _Facade(
        [_cell("dev", "refoss_main_panel_l1", power_w=80.0, versions=VT)],
        clock=lambda: next(ticks),
    )
    snapshot = _snapshot(
        [_estimate("dev", 80.0, reader="refoss_main_panel_l1")],
        readings={"refoss_main_panel_l1": 2820.772},
        snapshot_id="snap-dev51-frozen",
    )
    snapshot.computed_at = stamp
    facade._snapshot = snapshot

    grid = facade.matrix_payload()
    # Live state changes under the same captured snapshot must not change the
    # drill or its instant stamp.
    snapshot.reader_measurements = [
        SimpleNamespace(reader_id="refoss_main_panel_l1", active_power_w=3454.303)
    ]
    snapshot.residual_estimates = [
        SimpleNamespace(reader_id="refoss_main_panel_l1", residual_w=3454.303)
    ]
    drill = facade.matrix_reader_detail("refoss_main_panel_l1")

    assert grid.generated_at == stamp
    assert drill.generated_at == stamp
    expected = grid.reader_totals["refoss_main_panel_l1"]
    assert drill.measured_w == pytest.approx(expected.measured_w)
    assert drill.known_contrib_w == pytest.approx(expected.known_contrib_w or 0.0)
    assert drill.residual_w == pytest.approx(expected.residual_w)
    assert drill.unknown_w == expected.unknown_w
    assert grid.reader_totals["refoss_main_panel_l1"].measured_w == pytest.approx(
        2820.772
    )
