"""dev.54 F3: reader totals carry the additive known-contribution detail.

Round 11 panel F4 reads ``known_contributions`` (with each entry's
``updated_at``) and ``known_contributions_estimated`` on ``reader_totals`` to
say *Estimated contribution 117 W (from 2026-12-28) exceeds the measured
reading 4.30 W by 112 W — residual not reported* instead of the generic
sentence.  The reader drill detail already carried a 4-key contribution list;
the grid totals did not carry either field at all.

Contract 4.5.0 additive (no version bump): ``ReaderColumnSummary`` gains
``known_contributions`` (default ``[]``) and ``known_contributions_estimated``
(default ``None``: unknown / no contributions, ``True`` when every contribution
is estimated, ``False`` when any is measured).  Entries are
``{row_kind, row_id, estimated_power_w, measurement_status, updated_at}`` for
every device/component cell with a point (measured and estimated); residual and
unknown-profile cells are not known contributions.
"""

from __future__ import annotations

from datetime import UTC, datetime

from wattmosaic_engine import contracts
from wattmosaic_engine.contracts import (
    EstimateStatus,
    ReaderColumnSummary,
)
from wattmosaic_engine.mapping.projection import reader_totals_from_cells
from wattmosaic_engine.mapping.service import MatrixService

from tests.unit.test_humidifier_cell_consistency_dev52 import (
    HUMIDIFIER,
    HUMIDIFIER_READER,
    _live_snapshot,
    _service,
    _stored_cells,
)
from tests.unit.test_matrix_numeric_dev46 import (
    ACTIVE,
    NOW,
    _cell,
    _snapshot,
    _Source,
)

HUMIDIFIER_W = 116.67149999999992
STAMPED = datetime(2026, 12, 28, 22, 3, 6, tzinfo=UTC)
ENTRY_KEYS = {
    "row_kind",
    "row_id",
    "estimated_power_w",
    "measurement_status",
    "updated_at",
}


def test_contract_4_5_0_reader_column_summary_has_additive_fields() -> None:
    assert contracts.CONTRACT_VERSION == "4.5.0"
    summary = ReaderColumnSummary()
    assert summary.known_contributions == []
    assert summary.known_contributions_estimated is None
    # Old payloads without the additive fields still validate to the defaults.
    old = ReaderColumnSummary.model_validate(
        {
            "measured_w": 4.3,
            "known_contrib_w": 116.7,
            "residual_w": None,
            "unknown_w": None,
        }
    )
    assert old.known_contributions == []
    assert old.known_contributions_estimated is None
    populated = ReaderColumnSummary(
        known_contributions=[
            {
                "row_kind": "device",
                "row_id": "dev_h",
                "estimated_power_w": 116.6715,
                "measurement_status": "estimated",
                "updated_at": "2026-12-28T22:03:06Z",
            }
        ],
        known_contributions_estimated=True,
    )
    dumped = populated.model_dump(mode="json")
    assert dumped["known_contributions"][0]["updated_at"] == "2026-12-28T22:03:06Z"
    assert dumped["known_contributions_estimated"] is True


def test_payload_reader_totals_carry_estimated_contribution_with_stamp() -> None:
    snapshot = _live_snapshot()
    # The live shape: stale humidifier estimate stamped 2026-12-28T22:03:06Z.
    for estimate in snapshot.device_estimates:
        if estimate.subject_id == HUMIDIFIER:
            estimate.updated_at = STAMPED
    payload = _service().payload(snapshot=snapshot)
    totals = payload.reader_totals[HUMIDIFIER_READER]
    assert totals.known_contributions_estimated is True
    assert len(totals.known_contributions) == 1
    entry = totals.known_contributions[0]
    assert set(entry) == ENTRY_KEYS
    assert entry["row_kind"] == "device"
    assert entry["row_id"] == HUMIDIFIER
    assert entry["estimated_power_w"] == HUMIDIFIER_W
    assert entry["measurement_status"] == "estimated"
    assert entry["updated_at"] == "2026-12-28T22:03:06Z"

    # Serialized JSON matches what the panel consumes.
    dumped = payload.model_dump(mode="json")
    serialized = dumped["reader_totals"][HUMIDIFIER_READER]
    assert serialized["known_contributions"] == totals.known_contributions
    assert serialized["known_contributions_estimated"] is True
    stamp = serialized["known_contributions"][0]["updated_at"]
    assert datetime.fromisoformat(str(stamp).replace("Z", "+00:00")).date().isoformat() == (
        "2026-12-28"
    )


def test_mixed_measured_and_estimated_contributions_set_flag_false() -> None:
    reader = "refoss_main_panel_lights_ct1"
    measured = _cell(
        "dev_measured_plug",
        reader,
        power_w=0.1,
        status=EstimateStatus.MEASURED,
        versions=ACTIVE,
    )
    estimated = _cell(
        "dev_estimated_lights",
        reader,
        power_w=80.0,
        status=EstimateStatus.ESTIMATED,
        versions=ACTIVE,
    )
    measured = measured.model_copy(
        update={
            "timestamps": measured.timestamps.model_copy(
                update={"updated_at": STAMPED}
            )
        }
    )
    snapshot = _snapshot(
        [],
        readings={reader: 4.297},
        computed_at=NOW,
    )
    service = MatrixService(_Source([measured, estimated]), versions=ACTIVE, clock=lambda: NOW)
    payload = service.payload(snapshot=snapshot)
    totals = payload.reader_totals[reader]
    assert totals.known_contributions_estimated is False
    by_row = {entry["row_id"]: entry for entry in totals.known_contributions}
    assert set(by_row) == {"dev_measured_plug", "dev_estimated_lights"}
    assert by_row["dev_measured_plug"]["measurement_status"] == "measured"
    assert by_row["dev_measured_plug"]["estimated_power_w"] == 0.1
    assert by_row["dev_measured_plug"]["updated_at"] == "2026-12-28T22:03:06Z"
    assert by_row["dev_estimated_lights"]["measurement_status"] == "estimated"
    assert by_row["dev_estimated_lights"]["estimated_power_w"] == 80.0
    for entry in totals.known_contributions:
        assert set(entry) == ENTRY_KEYS


def test_cells_only_totals_path_also_populates_contributions() -> None:
    reader = "refoss_main_panel_lights_ct1"
    estimated = _cell(
        "dev_lights",
        reader,
        power_w=80.0,
        status=EstimateStatus.ESTIMATED,
        versions=ACTIVE,
    )
    service = MatrixService(_Source([estimated]), versions=ACTIVE, clock=lambda: NOW)
    payload = service.payload()  # no snapshot: reader_totals_from_cells path
    totals = payload.reader_totals[reader]
    assert totals.known_contrib_w == 80.0
    assert totals.known_contributions_estimated is True
    assert len(totals.known_contributions) == 1
    entry = totals.known_contributions[0]
    assert set(entry) == ENTRY_KEYS
    assert entry["row_id"] == "dev_lights"
    assert entry["estimated_power_w"] == 80.0
    assert entry["measurement_status"] == "estimated"
    assert datetime.fromisoformat(str(entry["updated_at"]).replace("Z", "+00:00")) == NOW


def test_empty_reader_and_non_contribution_cells_leave_contributions_empty() -> None:
    reader = "reader_empty"
    residual = _cell(
        "dev_residual",
        reader,
        power_w=5.0,
        row_kind="reader_residual",
        status=EstimateStatus.MEASURED,
        versions=ACTIVE,
    )
    unknown = _cell(
        "unknown_profile_1",
        reader,
        power_w=7.0,
        row_kind="unknown_profile",
        status=EstimateStatus.ESTIMATED,
        versions=ACTIVE,
    )
    totals = reader_totals_from_cells([residual, unknown], None)
    summary = totals[reader]
    assert summary.known_contributions == []
    assert summary.known_contributions_estimated is None

    snapshot = _snapshot(
        [],
        readings={HUMIDIFIER_READER: 4.297, reader: 5.0},
        computed_at=NOW,
    )
    payload = MatrixService(
        _Source(_stored_cells()), versions=ACTIVE, clock=lambda: NOW
    ).payload(snapshot=snapshot)
    empty = payload.reader_totals[reader]
    assert empty.known_contributions == []
    assert empty.known_contributions_estimated is None


def test_reader_detail_contribution_entries_keep_their_five_key_shape() -> None:
    # dev.55: the reader detail now carries the same 5-key entry (including
    # ``updated_at``) as the grid totals.
    snapshot = _live_snapshot()
    reader = _service().reader_detail(HUMIDIFIER_READER, snapshot=snapshot)
    assert reader.known_contributions == [
        {
            "row_kind": "device",
            "row_id": HUMIDIFIER,
            "estimated_power_w": HUMIDIFIER_W,
            "measurement_status": "estimated",
            "updated_at": NOW.strftime("%Y-%m-%dT%H:%M:%SZ"),
        }
    ]
    # Totals and detail agree on the known contribution watts.
    assert reader.known_contrib_w == HUMIDIFIER_W


def test_residual_is_computed_with_contributions_and_matches_grid() -> None:
    snapshot = _live_snapshot()
    service = _service()
    payload = service.payload(snapshot=snapshot)
    totals = payload.reader_totals[HUMIDIFIER_READER]
    assert totals.measured_w == 4.282
    assert totals.known_contrib_w == HUMIDIFIER_W
    assert totals.residual_w is None  # measured < known: honest null
    assert totals.known_contributions_estimated is True
    assert totals.known_contributions[0]["row_id"] == HUMIDIFIER
