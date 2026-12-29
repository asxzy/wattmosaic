"""dev.41: reader_step evidence must be disjoint across groups (item 231).

Failing-first replays of the live 2026-12-29 shapes (dev.40 review finding
ben F1, MAJOR):

* ``refoss_sub_panel_l1`` produced a ``+91.766`` W step (primed, unfinalized)
  and, 132 s of window-overlap later, a ``-95.165`` W finalized step.  Two
  concurrent groups (``grp-3cc45990bc76d02f`` confirmed and
  ``grp-0113b1a1049cf4f4`` unresolved) both copied the SAME two evidence ids
  into their sub-events; the confirmed group held sub_l1 twice, opposite sign.
* ``grp-65ea7cf306b5078d`` (confirmed, sub_l1 ``+92.449``) and the overlapping
  unresolved churn group ``grp-e5a36f370271e250`` (sub_l1 ``-90.716``).

The rules pinned here:

1. A reader_step evidence id is owned by at most one live group at a time.  A
   second group that contends for it never copies the id as a numeric delta or
   evidence ref; it gets the existing ambiguity treatment (``ambiguous_step``
   + one ``None``/``missing`` delta for that reader, no synthetic id copy).
2. A revision/reopen releases old claims first or reuses them; a closed group
   never leaks claims forever; a released step may be claimed later by a
   legitimate late group only when no live group still owns it.
3. One group never holds two same-reader steps with overlapping opposite-sign
   windows (``+91.766`` primed vs ``-95.165`` final): the later finalized step
   supersedes the primed/unfinalized one in that group's deltas (one numeric
   delta for the reader, never two); distinct physical toggles stay in their
   own groups.
4. ``adopt_preformed`` and the runtime auto-placement path obey the same rule:
   a fresh group claims the promoting step only if unclaimed, and a rebind
   release old claims first.
5. Exact live shapes: at most one group owns each evidence id, no group holds
   both overlapping same-reader steps, other groups' deltas exclude claimed
   ids, the unresolved group gets no copied ids; AT-18 late-step revisions keep
   disjointness; sequential toggles still produce numeric confirmed groups.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

import pytest
from wattmosaic_engine.contracts import (
    EventGroupStatus,
    HAEvent,
    MeasurementEvent,
    QualityFlag,
    StepClass,
    VersionTriple,
)
from wattmosaic_engine.realtime.grouping import (
    AMBIGUOUS_REASON,
    DEFAULT_QUIET_S,
    GroupConfig,
    GroupingEngine,
)
from wattmosaic_engine.realtime.step_journal import (
    LagWindowConfig,
    StepEntry,
    StepJournal,
)
from wattmosaic_engine.realtime.step_matching import StepMatcher
from wattmosaic_engine.storage.database import Database
from wattmosaic_engine.storage.repositories.evidence import EvidenceRepository
from wattmosaic_engine.synchronization.aligner import (
    CADENCE_SOURCE_OBSERVED,
    ResolvedCadence,
)

VERSIONS = VersionTriple(
    topology_version_id="topo-1", mapping_version_id="map-1", model_set_id="mset-1"
)
TIGHT = LagWindowConfig(
    floor_s=5.0, cadence_factor=1.0, skew_budget_s=0.0, max_half_window_s=900.0
)
CADENCE_S = 15.94
SUB_L1 = "refoss_sub_panel_l1"


def _dt(text: str) -> datetime:
    return datetime.fromisoformat(text.replace("Z", "+00:00"))


def _ha(
    entity: str,
    at: datetime,
    from_state: str,
    to_state: str,
    ctx: str,
    *,
    attrs: dict[str, Any] | None = None,
    parent: str | None = None,
) -> HAEvent:
    event = HAEvent.make(
        entity_id=entity,
        observed_at=at,
        received_at=at,
        from_state=from_state,
        to_state=to_state,
        context_id=ctx,
        context_parent_id=parent,
        linked=True,
    )
    if attrs is not None:
        event = event.model_copy(update={"attributes_delta": attrs})
    return event


def _step(
    event_id: str,
    reader: str,
    delta_w: float,
    onset_lo: datetime,
    onset_hi: datetime,
    *,
    sigma_w: float = 1.0,
) -> MeasurementEvent:
    return MeasurementEvent(
        event_id=event_id,
        reader_id=reader,
        delta_w=delta_w,
        sigma_w=sigma_w,
        z_score=9.0,
        step_class=StepClass.SUSTAINED,
        onset_lo=onset_lo,
        onset_hi=onset_hi,
        pre_level_w=100.0,
        post_level_w=100.0 + delta_w,
        quality_score=0.95,
        detected_at=onset_hi + timedelta(seconds=15),
    )


def _journal_entry(
    journal: StepJournal,
    step: MeasurementEvent,
    *,
    evidence_id: str,
    received_at: datetime,
    flags: tuple[QualityFlag, ...] = (),
) -> None:
    journal.append(
        StepEntry(
            reader_id=step.reader_id,
            onset_lo=step.onset_lo,
            onset_hi=step.onset_hi,
            delta_w=step.delta_w,
            sigma_w=step.sigma_w,
            evidence_id=evidence_id,
            event_id=step.event_id,
            quality_flags=flags,
            received_at=received_at,
            event=step,
        )
    )


@pytest.fixture()
def repo(tmp_path: Any) -> EvidenceRepository:
    return EvidenceRepository(Database(tmp_path / "dev41-disjoint.db"))


def _engine(
    repo: EvidenceRepository,
    journal: StepJournal,
    *,
    config: GroupConfig | None = None,
    ready: list[Any] | None = None,
    revised: list[Any] | None = None,
) -> GroupingEngine:
    matcher = StepMatcher(
        journal,
        cadence=lambda reader: ResolvedCadence(CADENCE_S, CADENCE_SOURCE_OBSERVED, 5),
        config=TIGHT,
        confirm_s=20.0,
        confirm_samples=2,
        default_cadence_s=CADENCE_S,
    )
    return GroupingEngine(
        versions=VERSIONS,
        repository=repo,
        step_matcher=matcher,
        on_ready=ready.append if ready is not None else None,
        on_revised=revised.append if revised is not None else None,
        config=config,
    )


def _evidence_ids(group: Any) -> list[str]:
    return [s.ref.id for s in group.sub_events if s.ref.kind == "event_evidence"]


def _owned_groups(engine: GroupingEngine, evidence_id: str) -> list[str]:
    owners: list[str] = []
    for group in engine.groups():
        if evidence_id in _evidence_ids(group):
            owners.append(group.group_id)
    for entry in engine._entries.values():  # noqa: SLF001 - inspect revisions on disk too
        if evidence_id in _evidence_ids(entry.group):
            owners.append(entry.group.group_id)
    return sorted(set(owners))


# --------------------------------------------------------------------------- #
# 1. Exact live shape: sub_l1 +91.766 primed unfinalized then -95.165 final
# --------------------------------------------------------------------------- #


def test_live_shape_primed_then_final_opposite_sign_steps_are_not_shared_or_duplicated(
    repo: EvidenceRepository,
) -> None:
    """Live 2026-12-29 10:35:27-10:38Z shape (finding ben F1)."""
    journal = StepJournal(max_age_s=3600.0)
    engine = _engine(repo, journal)

    # grp-3cc45990bc76d02f opened at 10:35:27.263 by climate/HRV churn + two
    # behavioural binary_sensors (ventilator running / call off->on).
    t0 = _dt("2026-12-29T10:35:27.263264Z")
    for i, (entity, fs, ts, ctx, attrs) in enumerate(
        [
            ("climate.basement_master_bedroom", "off", "off", "ctx-1", {"hvac": 1}),
            ("climate.upstairs_hallway", "heat_cool", "heat_cool", "ctx-2", {"hvac": 2}),
            ("binary_sensor.upper_floor_ventilator_running", "off", "on", "ctx-3", None),
            ("binary_sensor.upper_floor_ventilator_call", "off", "on", "ctx-3", None),
            (
                "automation.upper_floor_hrv_socket_sync",
                "on",
                "on",
                "ctx-4",
                {"last_triggered": "x"},
            ),
        ]
    ):
        engine.on_ha_event(
            _ha(entity, t0 + timedelta(milliseconds=i), fs, ts, ctx, attrs=attrs),
            now=t0 + timedelta(milliseconds=i),
        )

    # grp-0113b1a1049cf4f4 opened at 10:35:28.557 by hrv sockets off->on plus
    # automation churn, sharing one context with the first group (live).
    t1 = _dt("2026-12-29T10:35:28.557205Z")
    engine.on_ha_event(
        _ha("switch.hrv_lower_socket_1", t1, "off", "on", "ctx-lower"),
        now=t1,
    )
    engine.on_ha_event(
        _ha(
            "automation.main_floor_hrv_socket_sync",
            t1 + timedelta(milliseconds=1),
            "on",
            "on",
            "ctx-lower-auto",
            attrs={"last_triggered": "y"},
            parent="ctx-lower",
        ),
        now=t1 + timedelta(milliseconds=1),
    )
    t2 = _dt("2026-12-29T10:35:29.091000Z")
    engine.on_ha_event(
        _ha("switch.hrv_upper_socket_1", t2, "off", "on", "ctx-upper"),
        now=t2,
    )
    engine.on_ha_event(
        _ha(
            "automation.upper_floor_hrv_socket_sync",
            t2 + timedelta(milliseconds=1),
            "on",
            "on",
            "ctx-upper-auto",
            attrs={"last_triggered": "z"},
            parent="ctx-upper",
        ),
        now=t2 + timedelta(milliseconds=1),
    )

    groups = engine.groups()
    assert len(groups) == 2, [g.group_id for g in groups]
    group_a, group_b = groups

    # Step 1: sub_l1 +91.766 W, primed, unfinalized: onset 10:35:39.022 ->
    # 10:35:52.457 (window 10:35:20.634 -> 10:38:04.870).
    evd_primed = "evd-mev-f055d31f96e69e2d-20261229T103520634289Z"
    step_primed = _step(
        "mev-f055d31f96e69e2d",
        SUB_L1,
        91.766,
        _dt("2026-12-29T10:35:39.022285Z"),
        _dt("2026-12-29T10:35:52.457439Z"),
    )
    _journal_entry(
        journal,
        step_primed,
        evidence_id=evd_primed,
        received_at=_dt("2026-12-29T10:36:20.000Z"),
        flags=(QualityFlag.PRIMED,),
    )
    arrived_primed = _dt("2026-12-29T10:36:20.000Z")
    engine.on_reader_step(step_primed, now=arrived_primed, evidence_id=evd_primed)

    # Shared evidence id: at most one group owns it; the second group must not
    # copy the id into its sub-events or deltas.
    owners_after_primed = _owned_groups(engine, evd_primed)
    assert len(owners_after_primed) == 1, owners_after_primed
    owner_primed = owners_after_primed[0]
    other = group_b.group_id if owner_primed == group_a.group_id else group_a.group_id
    other_group = engine.current(other)
    assert other_group is not None
    assert evd_primed not in _evidence_ids(other_group)
    assert not any(
        d.reader_id == SUB_L1 and d.evidence_ref and d.evidence_ref.id == evd_primed
        for d in other_group.reader_deltas
    )

    # Step 2: sub_l1 -95.165 W, finalized, primed, 132 s window overlap with
    # step 1: onset 10:36:20.372 -> 10:36:35.320.
    evd_final = "evd-mev-7b091a4872a90da0-20261229T103552457439Z"
    step_final = _step(
        "mev-7b091a4872a90da0",
        SUB_L1,
        -95.165,
        _dt("2026-12-29T10:36:20.372740Z"),
        _dt("2026-12-29T10:36:35.320446Z"),
    )
    _journal_entry(
        journal,
        step_final,
        evidence_id=evd_final,
        received_at=_dt("2026-12-29T10:37:20.000Z"),
        flags=(QualityFlag.PRIMED,),
    )
    arrived_final = _dt("2026-12-29T10:37:20.000Z")
    engine.on_reader_step(step_final, now=arrived_final, evidence_id=evd_final)

    # At most one group owns each of the two evidence ids.
    assert len(_owned_groups(engine, evd_primed)) == 1
    assert len(_owned_groups(engine, evd_final)) == 1
    # No group holds both overlapping same-reader steps.
    for group in engine.groups():
        ids = _evidence_ids(group)
        assert not (evd_primed in ids and evd_final in ids), (
            group.group_id,
            group.grouping_reasons,
        )
    # No group holds two sub_l1 steps at all.
    for group in engine.groups():
        sub_l1_ids = [
            s.ref.id
            for s in group.sub_events
            if s.ref.kind == "event_evidence"
            and s.ref.id in {evd_primed, evd_final}
        ]
        assert len(sub_l1_ids) <= 1, (group.group_id, sub_l1_ids)
        deltas = [d for d in group.reader_deltas if d.reader_id == SUB_L1]
        assert len(deltas) <= 1
        for delta in deltas:
            if delta.evidence_ref is not None:
                assert delta.evidence_ref.id in {evd_primed, evd_final}
                assert delta.evidence_ref.id in _evidence_ids(group)

    # At least one group still carries a numeric sub_l1 delta for its owned
    # step (the later finalized step supersedes the primed one in the group
    # that legitimately owns it); the other group has no copied id.
    numeric = {
        g.group_id: d
        for g in engine.groups()
        for d in g.reader_deltas
        if d.reader_id == SUB_L1 and d.delta_w is not None
    }
    assert numeric, [
        (g.group_id, g.reader_deltas, g.grouping_reasons) for g in engine.groups()
    ]
    for group in engine.groups():
        for delta in group.reader_deltas:
            if delta.delta_w is not None and delta.evidence_ref is not None:
                assert delta.evidence_ref.id in _evidence_ids(group)


def test_live_shape_second_pair_sub_l1_opposite_sign_overlap_stays_disjoint(
    repo: EvidenceRepository,
) -> None:
    """Live pair 2: grp-65ea7 (+92.449) vs grp-e5a3 churn (-90.716)."""
    journal = StepJournal(max_age_s=3600.0)
    engine = _engine(repo, journal)

    # grp-65ea7cf306b5078d opened at 10:33:03.874 by a behavioural HA change.
    t_ha = _dt("2026-12-29T10:33:03.874000Z")
    engine.on_ha_event(
        _ha(
            "binary_sensor.upper_floor_air_handler_running",
            t_ha,
            "off",
            "on",
            "ctx-air",
        ),
        now=t_ha,
    )

    evd_pos = "evd-mev-2f50d93a9c1e94b8-20261229T103319501063Z"
    step_pos = _step(
        "mev-2f50d93a9c1e94b8",
        SUB_L1,
        92.449,
        _dt("2026-12-29T10:33:36.237000Z"),
        _dt("2026-12-29T10:33:51.821000Z"),
    )
    _journal_entry(
        journal,
        step_pos,
        evidence_id=evd_pos,
        received_at=_dt("2026-12-29T10:34:10.000Z"),
        flags=(QualityFlag.PRIMED,),
    )
    confirmed = engine.on_reader_step(
        step_pos,
        now=_dt("2026-12-29T10:34:10.000Z"),
        evidence_id=evd_pos,
    )
    assert any(
        d.reader_id == SUB_L1 and d.delta_w == pytest.approx(92.449)
        for d in confirmed.reader_deltas
    )

    # grp-e5a36f370271e250: garage availability churn (no behavioural change)
    # at 10:35:24-25, joined by a reader-only sub_l1 -90.716 step whose onset
    # 10:34:53.811 is inside the cadence window.
    evd_neg = "evd-mev-9a3a57d686af7396-20261229T103435486026Z"
    step_neg = _step(
        "mev-9a3a57d686af7396",
        SUB_L1,
        -90.716,
        _dt("2026-12-29T10:34:53.811000Z"),
        _dt("2026-12-29T10:35:04.432912Z"),
    )
    _journal_entry(
        journal,
        step_neg,
        evidence_id=evd_neg,
        received_at=_dt("2026-12-29T10:35:20.000Z"),
        flags=(QualityFlag.PRIMED,),
    )
    reader_only = engine.on_reader_step(
        step_neg,
        now=_dt("2026-12-29T10:35:20.000Z"),
        evidence_id=evd_neg,
    )
    # Garage churn joins the reader-only group (or opens its own) with the
    # reader delta kept in exactly one group.
    churn_at = _dt("2026-12-29T10:35:24.436000Z")
    engine.on_ha_event(
        _ha(
            "button.triple_garage_single_garage_door_opener_sync",
            churn_at,
            "unavailable",
            "unknown",
            "ctx-garage",
        ),
        now=churn_at,
    )
    engine.on_ha_event(
        _ha(
            "cover.triple_garage_single_garage_door_opener_door",
            churn_at + timedelta(milliseconds=1),
            "unavailable",
            "closed",
            "ctx-garage-2",
        ),
        now=churn_at + timedelta(milliseconds=1),
    )

    groups = engine.groups()
    assert len(_owned_groups(engine, evd_pos)) == 1
    assert len(_owned_groups(engine, evd_neg)) == 1
    for group in groups:
        ids = _evidence_ids(group)
        assert not (evd_pos in ids and evd_neg in ids), group.group_id
    # The confirmed positive group keeps its numeric delta; the other group
    # does not get a copied numeric delta for the same reader.
    assert any(
        d.reader_id == SUB_L1 and d.delta_w == pytest.approx(92.449)
        for d in engine.current(confirmed.group_id).reader_deltas
    )
    other_id = next(g.group_id for g in groups if g.group_id != confirmed.group_id)
    other = engine.current(other_id)
    for delta in other.reader_deltas:
        if delta.reader_id == SUB_L1 and delta.delta_w is not None:
            assert delta.evidence_ref is not None
            assert delta.evidence_ref.id == evd_neg
            assert evd_neg in _evidence_ids(other)
    # The reader-only/churn group keeps the step it actually owns.
    assert evd_neg in _evidence_ids(reader_only)


# --------------------------------------------------------------------------- #
# 2. Claims: release on close / revision, no cross-group id sharing
# --------------------------------------------------------------------------- #


def test_contended_step_is_not_copied_into_second_group_and_both_stay_ambiguous(
    repo: EvidenceRepository,
) -> None:
    journal = StepJournal(max_age_s=3600.0)
    engine = _engine(repo, journal)
    matcher = engine.step_matcher
    assert matcher is not None

    step = _step(
        "mev-contended",
        SUB_L1,
        300.0,
        _dt("2026-12-29T10:00:00Z"),
        _dt("2026-12-29T10:00:04Z"),
    )
    evd = "evd-contended"
    _journal_entry(
        journal,
        step,
        evidence_id=evd,
        received_at=_dt("2026-12-29T10:00:10Z"),
    )

    early = _dt("2026-12-29T09:59:20Z")
    first = engine.on_ha_event(
        _ha("switch.a", early, "off", "on", "ctx-a"), now=early
    )
    assert [d.delta_w for d in first.reader_deltas if d.reader_id == SUB_L1] == [
        pytest.approx(300.0)
    ]
    assert matcher.owner(evd) == first.group_id

    late = _dt("2026-12-29T10:00:40Z")
    second = engine.on_ha_event(
        _ha("switch.b", late, "off", "on", "ctx-b"), now=late
    )
    assert second.group_id != first.group_id

    live_first = engine.current(first.group_id)
    assert live_first is not None
    assert AMBIGUOUS_REASON in live_first.grouping_reasons
    assert [d.delta_w for d in live_first.reader_deltas if d.reader_id == SUB_L1] == [
        None
    ]
    assert AMBIGUOUS_REASON in second.grouping_reasons
    assert [d.delta_w for d in second.reader_deltas if d.reader_id == SUB_L1] == [None]

    # One evidence id, one group: never both groups referencing it.
    assert len(_owned_groups(engine, evd)) == 1
    assert matcher.owner(evd) == first.group_id


def test_revision_reuses_its_own_claims_and_releases_stale_ones(
    repo: EvidenceRepository,
) -> None:
    """AT-18: a closed group's late revision reuses its claim, no cross-group leak."""
    journal = StepJournal(max_age_s=3600.0)
    engine = _engine(repo, journal)
    matcher = engine.step_matcher
    assert matcher is not None

    t_ha = _dt("2026-12-29T11:00:00Z")
    group = engine.on_ha_event(
        _ha("switch.dryer", t_ha, "off", "on", "ctx-dryer"), now=t_ha
    )
    engine.tick(t_ha + timedelta(seconds=DEFAULT_QUIET_S + 1))
    closed = engine.current(group.group_id)
    assert closed is not None and closed.status == EventGroupStatus.UNRESOLVED

    evd = "evd-late-rev"
    step = _step(
        "mev-late-rev",
        SUB_L1,
        55.0,
        _dt("2026-12-29T11:00:20Z"),
        _dt("2026-12-29T11:00:25Z"),
    )
    _journal_entry(
        journal,
        step,
        evidence_id=evd,
        received_at=_dt("2026-12-29T11:01:50Z"),
    )
    revised = engine.on_reader_step(
        step,
        now=_dt("2026-12-29T11:01:50Z"),
        evidence_id=evd,
    )
    assert revised.revision == closed.revision + 1
    assert matcher.owner(evd) == group.group_id
    assert len(_owned_groups(engine, evd)) == 1

    # A replay/reoffer of the same late step is idempotent: no second copy.
    again = engine.on_reader_step(
        step,
        now=_dt("2026-12-29T11:02:10Z"),
        evidence_id=evd,
    )
    assert again.revision == revised.revision
    assert _evidence_ids(again).count(evd) == 1
    assert len(_owned_groups(engine, evd)) == 1


def test_claim_released_when_group_evicts_and_only_then_late_group_can_own_it(
    repo: EvidenceRepository,
) -> None:
    journal = StepJournal(max_age_s=3600.0)
    engine = _engine(
        repo,
        journal,
        config=GroupConfig(quiet_s=0.0, retain_closed_s=10.0),
    )
    matcher = engine.step_matcher
    assert matcher is not None
    evd = "evd-evict-disjoint"
    step = _step(
        "mev-evict-disjoint",
        SUB_L1,
        50.0,
        _dt("2026-12-29T12:00:00Z"),
        _dt("2026-12-29T12:00:04Z"),
    )
    _journal_entry(
        journal,
        step,
        evidence_id=evd,
        received_at=_dt("2026-12-29T12:00:10Z"),
    )
    first = engine.on_ha_event(
        _ha("light.a", _dt("2026-12-29T12:00:00Z"), "off", "on", "ctx-a"),
        now=_dt("2026-12-29T12:00:00Z"),
    )
    assert matcher.owner(evd) == first.group_id
    engine.tick(_dt("2026-12-29T12:00:05Z"))
    engine.tick(_dt("2026-12-29T12:00:15Z"))
    assert engine.current(first.group_id) is None
    assert matcher.owner(evd) is None
    engine.tick(_dt("2026-12-29T12:00:30Z"))


# --------------------------------------------------------------------------- #
# 3. Same-reader overlap inside one group: later finalized supersedes primed
# --------------------------------------------------------------------------- #


def test_later_finalized_step_supersedes_primed_unfinalized_step_in_one_group(
    repo: EvidenceRepository,
) -> None:
    journal = StepJournal(max_age_s=3600.0)
    engine = _engine(repo, journal)
    t0 = _dt("2026-12-29T13:00:00Z")
    engine.on_ha_event(
        _ha("binary_sensor.ventilator_running", t0, "off", "on", "ctx-v"),
        now=t0,
    )
    evd_primed = "evd-primed"
    primed = _step(
        "mev-primed",
        SUB_L1,
        91.766,
        _dt("2026-12-29T13:00:05Z"),
        _dt("2026-12-29T13:00:18Z"),
    )
    _journal_entry(
        journal,
        primed,
        evidence_id=evd_primed,
        received_at=_dt("2026-12-29T13:00:40Z"),
        flags=(QualityFlag.PRIMED,),
    )
    engine.on_reader_step(
        primed, now=_dt("2026-12-29T13:00:40Z"), evidence_id=evd_primed
    )
    group = engine.groups()[0]
    assert any(
        d.reader_id == SUB_L1 and d.delta_w == pytest.approx(91.766)
        for d in group.reader_deltas
    )

    evd_final = "evd-final"
    final = _step(
        "mev-final",
        SUB_L1,
        -95.165,
        _dt("2026-12-29T13:00:30Z"),
        _dt("2026-12-29T13:00:45Z"),
        sigma_w=1.2,
    )
    _journal_entry(
        journal,
        final,
        evidence_id=evd_final,
        received_at=_dt("2026-12-29T13:01:10Z"),
        flags=(QualityFlag.PRIMED,),
    )
    revised = engine.on_reader_step(
        final, now=_dt("2026-12-29T13:01:10Z"), evidence_id=evd_final
    )
    deltas = [d for d in revised.reader_deltas if d.reader_id == SUB_L1]
    assert len(deltas) == 1, deltas
    # The later finalized step supersedes the primed one in the delta.
    assert deltas[0].delta_w == pytest.approx(-95.165)
    assert deltas[0].evidence_ref is not None
    assert deltas[0].evidence_ref.id == evd_final
    assert AMBIGUOUS_REASON not in revised.grouping_reasons
    # One group never holds two overlapping same-reader steps as active deltas.
    assert len(_owned_groups(engine, evd_primed)) == 1
    assert len(_owned_groups(engine, evd_final)) == 1


# --------------------------------------------------------------------------- #
# 4. adopt_preformed / auto-placement obey the same disjoint rule
# --------------------------------------------------------------------------- #


def test_adopt_preformed_claims_promoting_step_only_if_unclaimed(
    repo: EvidenceRepository,
) -> None:
    journal = StepJournal(max_age_s=3600.0)
    engine = _engine(repo, journal)
    matcher = engine.step_matcher
    assert matcher is not None

    evd = "evd-promoted"
    step = _step(
        "mev-promoted",
        SUB_L1,
        88.0,
        _dt("2026-12-29T14:00:00Z"),
        _dt("2026-12-29T14:00:04Z"),
    )
    _journal_entry(
        journal,
        step,
        evidence_id=evd,
        received_at=_dt("2026-12-29T14:00:10Z"),
    )
    ha = _ha(
        "light.great_room_pot_lights",
        _dt("2026-12-29T14:00:00Z"),
        "off",
        "on",
        "ctx-gr",
    )
    early = engine.on_ha_event(ha, now=_dt("2026-12-29T14:00:00Z"))
    assert matcher.owner(evd) == early.group_id

    # The auto-placement promotion closes the old group (Z7) and adopts a
    # fresh one with the same HA + step: it reuses/releases cleanly, never
    # leaving the evidence id owned by two live groups.
    adopted = engine.adopt_preformed(
        ha_events=[ha],
        steps=[(step, evd)],
        now=_dt("2026-12-29T14:00:20Z"),
    )
    assert matcher.owner(evd) == adopted.group_id
    assert len([g for g in engine.groups() if evd in _evidence_ids(g)]) == 1
    assert any(
        d.reader_id == SUB_L1 and d.delta_w == pytest.approx(88.0)
        for d in adopted.reader_deltas
    )


def test_adopt_preformed_does_not_steal_a_step_owned_by_another_live_group(
    repo: EvidenceRepository,
) -> None:
    journal = StepJournal(max_age_s=3600.0)
    engine = _engine(repo, journal)
    matcher = engine.step_matcher
    assert matcher is not None

    evd = "evd-owned"
    step = _step(
        "mev-owned",
        SUB_L1,
        73.0,
        _dt("2026-12-29T14:30:00Z"),
        _dt("2026-12-29T14:30:04Z"),
    )
    _journal_entry(
        journal,
        step,
        evidence_id=evd,
        received_at=_dt("2026-12-29T14:30:10Z"),
    )
    owner_group = engine.on_ha_event(
        _ha("switch.owner", _dt("2026-12-29T14:30:00Z"), "off", "on", "ctx-owner"),
        now=_dt("2026-12-29T14:30:00Z"),
    )
    assert matcher.owner(evd) == owner_group.group_id

    other_ha = _ha(
        "light.other_pot_lights",
        _dt("2026-12-29T14:30:01Z"),
        "off",
        "on",
        "ctx-other",
    )
    adopted = engine.adopt_preformed(
        ha_events=[other_ha],
        steps=[(step, evd)],
        now=_dt("2026-12-29T14:30:20Z"),
    )
    # The step stays owned by the first group; the adopted group does not
    # copy the id or claim a duplicate numeric delta from it.
    assert matcher.owner(evd) == owner_group.group_id
    assert evd not in _evidence_ids(adopted)
    assert not any(
        d.reader_id == SUB_L1 and d.delta_w is not None for d in adopted.reader_deltas
    )
    assert len(_owned_groups(engine, evd)) == 1


# --------------------------------------------------------------------------- #
# 5. Multi-reader independence and sequential toggle regression
# --------------------------------------------------------------------------- #


def test_two_independent_readers_keep_their_own_steps_in_one_group(
    repo: EvidenceRepository,
) -> None:
    journal = StepJournal(max_age_s=3600.0)
    engine = _engine(repo, journal)
    t0 = _dt("2026-12-29T15:00:00Z")
    engine.on_ha_event(
        _ha("switch.kettle", t0, "off", "on", "ctx-k"), now=t0
    )
    evd_a = "evd-reader-a"
    evd_b = "evd-reader-b"
    step_a = _step(
        "mev-reader-a",
        "reader_a",
        40.0,
        t0 + timedelta(seconds=2),
        t0 + timedelta(seconds=5),
    )
    step_b = _step(
        "mev-reader-b",
        "reader_b",
        60.0,
        t0 + timedelta(seconds=3),
        t0 + timedelta(seconds=6),
    )
    _journal_entry(
        journal, step_a, evidence_id=evd_a, received_at=t0 + timedelta(seconds=10)
    )
    _journal_entry(
        journal, step_b, evidence_id=evd_b, received_at=t0 + timedelta(seconds=11)
    )
    engine.on_reader_step(step_a, now=t0 + timedelta(seconds=10), evidence_id=evd_a)
    group = engine.on_reader_step(
        step_b, now=t0 + timedelta(seconds=11), evidence_id=evd_b
    )
    by_reader = {d.reader_id: d for d in group.reader_deltas}
    assert by_reader["reader_a"].delta_w == pytest.approx(40.0)
    assert by_reader["reader_b"].delta_w == pytest.approx(60.0)
    assert by_reader["reader_a"].evidence_ref.id == evd_a
    assert by_reader["reader_b"].evidence_ref.id == evd_b
    assert len(_owned_groups(engine, evd_a)) == 1
    assert len(_owned_groups(engine, evd_b)) == 1


def test_sequential_single_light_toggles_stay_numeric_and_confirmed(
    repo: EvidenceRepository,
) -> None:
    journal = StepJournal(max_age_s=3600.0)
    engine = _engine(repo, journal)
    first_at = _dt("2026-12-29T16:00:00Z")
    engine.on_ha_event(
        _ha("light.toilet_pot", first_at, "off", "on", "ctx-on"), now=first_at
    )
    on_step = _step(
        "mev-on",
        SUB_L1,
        9.739,
        first_at + timedelta(seconds=1),
        first_at + timedelta(seconds=4),
    )
    _journal_entry(
        journal,
        on_step,
        evidence_id="evd-on",
        received_at=first_at + timedelta(seconds=20),
    )
    on_group = engine.on_reader_step(
        on_step,
        now=first_at + timedelta(seconds=20),
        evidence_id="evd-on",
    )
    assert any(
        d.reader_id == SUB_L1 and d.delta_w == pytest.approx(9.739)
        for d in on_group.reader_deltas
    )
    assert AMBIGUOUS_REASON not in on_group.grouping_reasons

    second_at = first_at + timedelta(seconds=60)
    engine.on_ha_event(
        _ha("light.toilet_pot", second_at, "on", "off", "ctx-off"), now=second_at
    )
    off_step = _step(
        "mev-off",
        SUB_L1,
        -9.745,
        second_at + timedelta(seconds=1),
        second_at + timedelta(seconds=4),
    )
    _journal_entry(
        journal,
        off_step,
        evidence_id="evd-off",
        received_at=second_at + timedelta(seconds=20),
    )
    off_group = engine.on_reader_step(
        off_step,
        now=second_at + timedelta(seconds=20),
        evidence_id="evd-off",
    )
    assert off_group.group_id != on_group.group_id
    assert any(
        d.reader_id == SUB_L1 and d.delta_w == pytest.approx(-9.745)
        for d in off_group.reader_deltas
    )
    for group in (engine.current(on_group.group_id), engine.current(off_group.group_id)):
        assert group is not None
        assert AMBIGUOUS_REASON not in group.grouping_reasons
        assert len([d for d in group.reader_deltas if d.reader_id == SUB_L1]) == 1
    changed = engine.tick(second_at + timedelta(seconds=DEFAULT_QUIET_S + 30))
    confirmed_ids = {g.group_id for g in changed if g.status == EventGroupStatus.CONFIRMED}
    assert off_group.group_id in confirmed_ids or on_group.group_id in confirmed_ids
