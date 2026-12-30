"""Dev.51 F2/F3: finalized evidence must surface in ``reader_deltas`` and
``window_end`` must never sit past the group's ``closed_at``.

Failing-first replays of the dev.49 live shapes:

* ``grp-ae0b755f79e991a9``: l1 +263.4485 complete, l2 ``None``/missing while
  the group's own l2 evidence row is ``finalized: true`` with +311.966 and
  sigma 23.4659.
* ``grp-c862b469ed5194c2``: lights_ct2 finalized +0.68 beside an earlier
  unfinalized -0.129; other readers already complete must stay untouched.
* ``grp-dc650635459ab509``: l1 None beside finalized +1149.414, l2 complete
  103.952 untouched.
* ``grp-16f6b05937800c0f`` / ``grp-9601697e29dd9dff`` (unresolved): same rule.
* A group whose reader has no finalized numeric evidence keeps ``None``.
* Duplicate finalized rows for one reader resolve to the latest finalized row.
* A reopened group (latest revision REVISED) keeps the finalized delta.
* ``window_end`` past ``closed_at`` is clamped at close and persisted.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from wattmosaic_engine.config.settings import EngineConfig
from wattmosaic_engine.contracts import (
    EventEvidence,
    EventGroup,
    EventGroupStatus,
    EvidenceRef,
    QualityFlag,
    ReaderDelta,
    SubEvent,
    SubEventKind,
    VersionTriple,
)
from wattmosaic_engine.main import EngineCore
from wattmosaic_engine.realtime.windows import WindowCollector
from wattmosaic_engine.contracts import (
    MeasurementEvent,
    ReaderMeasurement,
    StepClass,
)
from wattmosaic_engine.realtime.reader_state import ReaderStateStore
from wattmosaic_engine.storage.database import Database
from wattmosaic_engine.storage.repositories.evidence import EvidenceRepository

H0 = datetime(2026, 12, 30, 6, 17, 0, tzinfo=UTC)
VT = VersionTriple(
    topology_version_id="topo-1882",
    mapping_version_id="map-366",
    model_set_id="mset-bb7f02d2bfbe",
)
L1 = "refoss_main_panel_l1"
L2 = "refoss_main_panel_l2"


def _core(tmp_path: Path) -> tuple[EngineCore, Database]:
    db = Database(tmp_path / "dev51.db")
    config = EngineConfig(database_path=str(tmp_path / "dev51.db"), ha_token="not-used")
    return EngineCore(config, db, clock=lambda: H0), db


def _complete(reader: str, delta: float, sigma: float, eid: str) -> ReaderDelta:
    return ReaderDelta(
        reader_id=reader,
        delta_w=delta,
        sigma_w=sigma,
        completeness="complete",
        evidence_ref=EvidenceRef(kind="event_evidence", id=eid),
    )


def _missing(reader: str) -> ReaderDelta:
    return ReaderDelta(
        reader_id=reader,
        delta_w=None,
        sigma_w=None,
        completeness="missing",
        evidence_ref=None,
    )


def _evidence(
    eid: str,
    reader: str,
    delta: float,
    *,
    sigma: float = 23.465888026355145,
    finalized: bool = True,
    flags: list[QualityFlag] | None = None,
    at: datetime = H0,
    window_end: datetime | None = None,
) -> EventEvidence:
    return EventEvidence(
        evidence_id=eid,
        reader_id=reader,
        measurement_event_id=f"mev-{eid}",
        window_start=at,
        window_end=window_end or at + timedelta(seconds=190),
        samples=[(at + timedelta(seconds=30), 2000.0 + delta)],
        baseline_w=2000.0,
        sigma_w=sigma,
        delta_w=delta,
        quality_flags=list(flags or []),
        topology_version_id=VT.topology_version_id,
        finalized=finalized,
    )


def _group(
    group_id: str,
    *,
    revision: int = 1,
    status: EventGroupStatus = EventGroupStatus.CONFIRMED,
    deltas: list[ReaderDelta],
    evidence_ids: list[str],
    closed_at: datetime | None = None,
    reasons: list[str] | None = None,
) -> EventGroup:
    subs = [
        SubEvent(
            sub_event_id=f"sub-evd-{eid}",
            kind=SubEventKind.READER_STEP,
            ref=EvidenceRef(kind="event_evidence", id=eid),
            observed_at=H0,
            timestamp_uncertainty_s=15.0,
        )
        for eid in evidence_ids
    ]
    return EventGroup(
        group_id=group_id,
        revision=revision,
        status=status,
        opened_at=H0,
        closed_at=closed_at or (H0 + timedelta(minutes=2)),
        sub_events=subs,
        reader_deltas=deltas,
        grouping_reasons=list(reasons or []),
        versions=VT,
    )


def _by_reader(group: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {d["reader_id"]: d for d in group["reader_deltas"]}


# --------------------------------------------------------------------------- #
# F2: finalized numeric evidence recovers a missing reader delta
# --------------------------------------------------------------------------- #


def test_live_ae0b_shape_finalized_l2_delta_appears_in_latest_group_and_detail(
    tmp_path: Path,
) -> None:
    core, db = _core(tmp_path)
    try:
        repo = db.repos.evidence
        l1_evd = "evd-mev-04e15340c2a0ddb4-20261230T061718620390Z"
        l2_primed_evd = "evd-mev-45ea269b18587b3e-20261230T061636485443Z"
        l2_final_evd = "evd-mev-bffbf5132fbf8f22-20261230T061734404123Z"
        repo.put_evidence(_evidence(l1_evd, L1, 263.44849999999997, sigma=13.859, flags=[QualityFlag.PRIMED]))
        repo.put_evidence(_evidence(l2_primed_evd, L2, -30.185821709541415, finalized=False, flags=[QualityFlag.PRIMED]))
        repo.put_evidence(_evidence(l2_final_evd, L2, 311.9659999999999, flags=[QualityFlag.PRIMED]))
        repo.put_group_revision(
            _group(
                "grp-ae0b755f79e991a9",
                revision=5,
                deltas=[_complete(L1, 263.44849999999997, 13.859, l1_evd), _missing(L2)],
                evidence_ids=[l2_primed_evd, l1_evd, l2_final_evd],
                reasons=["ambiguous_step", "cadence_lag", "temporal_overlap"],
            )
        )

        detail = core.v3_event("grp-ae0b755f79e991a9")
        assert detail is not None
        deltas = _by_reader(detail["latest_group"])
        assert deltas[L1]["delta_w"] == pytest.approx(263.44849999999997)
        assert deltas[L1]["evidence_ref"]["id"] == l1_evd
        assert deltas[L2]["completeness"] == "complete"
        assert deltas[L2]["delta_w"] == pytest.approx(311.9659999999999)
        assert deltas[L2]["sigma_w"] == pytest.approx(23.465888026355145)
        assert deltas[L2]["evidence_ref"] == {"kind": "event_evidence", "id": l2_final_evd}

        listed = next(g for g in core.v3_events() if g["group_id"] == "grp-ae0b755f79e991a9")
        assert _by_reader(listed)[L2]["delta_w"] == pytest.approx(311.9659999999999)
    finally:
        db.close()


def test_live_c862_shape_lights_ct2_finalized_beats_unfinalized_and_keeps_others(
    tmp_path: Path,
) -> None:
    core, db = _core(tmp_path)
    try:
        repo = db.repos.evidence
        lights = "refoss_main_panel_lights_ct2"
        old = "evd-mev-e85e3b99951f99e1-20261230T051221830166Z"
        new = "evd-mev-7a4db7588883107f-20261230T051320269333Z"
        l2 = "evd-mev-a175bcf53a39395e-20261230T051221829223Z"
        repo.put_evidence(_evidence(old, lights, -0.1290000000000191, sigma=1.0, finalized=False, at=H0))
        repo.put_evidence(
            _evidence(new, lights, 0.67999999999995, sigma=1.5, at=H0 + timedelta(seconds=59))
        )
        repo.put_evidence(_evidence(l2, L2, -607.3889999999999, sigma=22.0))
        repo.put_group_revision(
            _group(
                "grp-c862b469ed5194c2",
                revision=7,
                deltas=[
                    _complete(L2, -607.3889999999999, 22.0, l2),
                    _missing(lights),
                ],
                evidence_ids=[l2, old, new],
            )
        )
        detail = core.v3_event("grp-c862b469ed5194c2")
        assert detail is not None
        deltas = _by_reader(detail["latest_group"])
        assert deltas[lights]["delta_w"] == pytest.approx(0.67999999999995)
        assert deltas[lights]["evidence_ref"]["id"] == new
        assert deltas[lights]["completeness"] == "complete"
        assert deltas[L2]["delta_w"] == pytest.approx(-607.3889999999999)
        assert deltas[L2]["evidence_ref"]["id"] == l2
    finally:
        db.close()


def test_missing_delta_stays_none_without_finalized_numeric_evidence(tmp_path: Path) -> None:
    core, db = _core(tmp_path)
    try:
        repo = db.repos.evidence
        unfin = "evd-unfinalized"
        repo.put_evidence(_evidence(unfin, L2, 50.0, finalized=False))
        repo.put_group_revision(
            _group("grp-no-final", deltas=[_missing(L2)], evidence_ids=[unfin])
        )
        detail = core.v3_event("grp-no-final")
        assert detail is not None
        delta = _by_reader(detail["latest_group"])[L2]
        assert delta["delta_w"] is None
        assert delta["completeness"] == "missing"
        assert delta["evidence_ref"] is None

        # No evidence rows at all: also None (never fabricated).
        repo.put_group_revision(
            _group("grp-no-evidence", deltas=[_missing(L2)], evidence_ids=["evd-absent"])
        )
        detail = core.v3_event("grp-no-evidence")
        assert detail is not None
        assert _by_reader(detail["latest_group"])[L2]["delta_w"] is None
    finally:
        db.close()


def test_duplicate_finalized_evidence_picks_latest_finalized_row(tmp_path: Path) -> None:
    core, db = _core(tmp_path)
    try:
        repo = db.repos.evidence
        earlier = "evd-earlier-final"
        later = "evd-later-final"
        repo.put_evidence(
            _evidence(earlier, L2, 100.0, sigma=2.0, at=H0, window_end=H0 + timedelta(seconds=60))
        )
        repo.put_evidence(
            _evidence(
                later,
                L2,
                311.966,
                sigma=23.46,
                at=H0 + timedelta(seconds=30),
                window_end=H0 + timedelta(seconds=90),
            )
        )
        repo.put_group_revision(
            _group(
                "grp-dup",
                status=EventGroupStatus.UNRESOLVED,
                deltas=[_missing(L2)],
                evidence_ids=[earlier, later],
            )
        )
        detail = core.v3_event("grp-dup")
        assert detail is not None
        delta = _by_reader(detail["latest_group"])[L2]
        assert delta["delta_w"] == pytest.approx(311.966)
        assert delta["evidence_ref"]["id"] == later
    finally:
        db.close()


def test_reopened_group_revision_keeps_finalized_delta(tmp_path: Path) -> None:
    core, db = _core(tmp_path)
    try:
        repo = db.repos.evidence
        evd = "evd-reopened"
        repo.put_evidence(_evidence(evd, L2, 227.575, finalized=True))
        repo.put_group_revision(
            _group("grp-reopened", revision=1, deltas=[_missing(L2)], evidence_ids=[evd])
        )
        repo.put_group_revision(
            _group(
                "grp-reopened",
                revision=2,
                status=EventGroupStatus.REVISED,
                deltas=[_missing(L2)],
                evidence_ids=[evd],
                closed_at=None,
                reasons=["late_data"],
            )
        )
        detail = core.v3_event("grp-reopened")
        assert detail is not None
        assert detail["latest_group"]["revision"] == 2
        assert detail["latest_group"]["status"] == "revised"
        delta = _by_reader(detail["latest_group"])[L2]
        assert delta["delta_w"] == pytest.approx(227.575)
        assert delta["completeness"] == "complete"
    finally:
        db.close()


# --------------------------------------------------------------------------- #
# F3: window_end must not exceed closed_at
# --------------------------------------------------------------------------- #


def _measurement(reader: str, at: datetime, power: float, seq: int) -> ReaderMeasurement:
    return ReaderMeasurement(
        reader_id=reader,
        observed_at=at,
        received_at=at,
        active_power_w=power,
        phase="l1",
        measurement_type="instantaneous",
        measurement_window_ms=None,
        calibration_version="cal-1",
        measurement_basis="instantaneous",
        quality_flags=[],
        sequence=seq,
    )


def _step_event(reader: str, at: datetime) -> MeasurementEvent:
    return MeasurementEvent(
        event_id="mev-window-clamp",
        reader_id=reader,
        delta_w=137.076,
        sigma_w=23.465,
        z_score=8.0,
        step_class=StepClass.SUSTAINED,
        onset_lo=at,
        onset_hi=at + timedelta(seconds=15),
        pre_level_w=1893.9,
        post_level_w=2030.9,
        quality_score=0.9,
        detected_at=at + timedelta(seconds=70),
    )


def test_close_clamps_window_end_to_closed_at_and_persists_it(tmp_path: Path) -> None:
    repo = EvidenceRepository(Database(tmp_path / "clamp.db"))
    store = ReaderStateStore()
    state = {"failed": 0}
    metadata: dict[str, dict[str, Any]] = {}
    from wattmosaic_engine.realtime.windows import OP_FINALIZE, OP_SUPERSEDE, OP_KEY

    def sink(batch: Any) -> None:
        try:
            for item in batch:
                if item.op == OP_FINALIZE:
                    repo.finalize_evidence(item.evidence)
                elif item.op == OP_SUPERSEDE:
                    repo.put_evidence(item.evidence, supersedes_evidence_id=item.supersedes)
                else:
                    repo.upsert_evidence(item.evidence)
                metadata[item.evidence.evidence_id] = dict(item.metadata)
        except Exception:
            state["failed"] += 1
            raise

    collector = WindowCollector(store, sink=sink)
    t0 = H0
    store.add(_measurement(L2, t0 - timedelta(seconds=30), 1893.9, 0))
    store.add(_measurement(L2, t0 - timedelta(seconds=1), 1893.9, 1))
    opened_at = t0 + timedelta(seconds=64)  # event detected; window_end = at + 120s
    window = collector.open(_step_event(L2, t0), at=opened_at)
    assert window is not None
    eid = window.evidence.evidence_id
    assert window.evidence.window_end == opened_at + timedelta(seconds=120)
    collector.on_sample(L2, t0 + timedelta(seconds=80), 2030.9)
    closed_at = t0 + timedelta(seconds=105)
    assert closed_at < window.evidence.window_end

    final = collector.close(L2, close_at=closed_at)
    assert final is not None and final.finalized is True
    assert final.window_end == closed_at
    stored = repo.evidence(eid)
    assert stored is not None
    assert stored.finalized is True
    assert stored.window_end == closed_at
    assert state["failed"] == 0
    assert metadata[eid][OP_KEY] == OP_FINALIZE
    # Idempotent: a second finalize does not move a clamped row later.
    again = repo.finalize_evidence(final)
    assert again.window_end == closed_at
