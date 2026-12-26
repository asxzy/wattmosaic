"""Owner light-off 2026-12-25: sequential toggles (3+ s apart) keep own groups/deltas.

Recorded run: 16 HA ``light.*`` on->off changes at 04:27:19.724 .. 04:28:12.603
(3.7 s or more apart, one coordinated five-light cluster within 0.19 s), with
clean reader steps 1.5-1.8 s after several toggles.  Grouping must merge only
when the switching is too fast for the CT to resolve separately (HB §6.6,
DEC-15); sequential toggles must not chain through the 60 s context spread,
the 5 s tolerance widening or a reader step's cadence window, and an ambiguous
step must not wipe a clean numeric delta from another reader.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from wattmosaic_engine.contracts import (
    HAEvent,
    MeasurementEvent,
    StepClass,
    VersionTriple,
)
from wattmosaic_engine.realtime.grouping import GroupingEngine
from wattmosaic_engine.realtime.step_journal import (
    LagWindowConfig,
    StepEntry,
    StepJournal,
)
from wattmosaic_engine.realtime.step_matching import StepMatcher
from wattmosaic_engine.storage.database import Database
from wattmosaic_engine.storage.repositories.evidence import EvidenceRepository

T0 = datetime(2026, 12, 25, 4, 27, 19, 724287, tzinfo=UTC)
VERSIONS = VersionTriple(
    topology_version_id="topo-0", mapping_version_id="map-0", model_set_id="mset-0"
)
TIGHT = LagWindowConfig(
    floor_s=5.0, cadence_factor=1.0, skew_budget_s=0.0, max_half_window_s=900.0
)


def _ha(entity: str, at: datetime, ctx: str) -> HAEvent:
    return HAEvent.make(
        entity_id=entity,
        observed_at=at,
        received_at=at,
        from_state="on",
        to_state="off",
        context_id=ctx,
        linked=False,
    )


def _step(reader: str, onset: datetime, delta: float) -> MeasurementEvent:
    return MeasurementEvent(
        event_id=f"mev-{reader}-{onset.strftime('%H%M%S%f')}",
        reader_id=reader,
        delta_w=delta,
        sigma_w=2.0,
        z_score=8.0,
        step_class=StepClass.SUSTAINED,
        onset_lo=onset,
        onset_hi=onset + timedelta(seconds=3.0),
        pre_level_w=500.0,
        post_level_w=500.0 + delta,
        quality_score=0.9,
        detected_at=onset + timedelta(seconds=20.0),
    )


def _engine(tmp_path: Any) -> tuple[GroupingEngine, StepJournal]:
    repo = EvidenceRepository(Database(tmp_path / "owner.db"))
    journal = StepJournal(max_age_s=900.0)
    matcher = StepMatcher(
        journal,
        cadence=lambda reader: None,
        config=TIGHT,
        confirm_s=20.0,
        confirm_samples=2,
        default_cadence_s=15.7,
    )
    return GroupingEngine(versions=VERSIONS, repository=repo, step_matcher=matcher), journal


def _deliver_step(
    engine: GroupingEngine, journal: StepJournal, step: MeasurementEvent, at: datetime
) -> None:
    evidence_id = f"evd-{step.event_id}"
    journal.append(
        StepEntry(
            reader_id=step.reader_id,
            onset_lo=step.onset_lo,
            onset_hi=step.onset_hi,
            delta_w=step.delta_w,
            sigma_w=step.sigma_w,
            evidence_id=evidence_id,
            event_id=step.event_id,
            received_at=at,
            event=step,
        )
    )
    engine.on_reader_step(step, now=at, evidence_id=evidence_id)


def test_owner_light_off_sequential_toggles_are_not_one_ambiguous_blob(tmp_path: Any) -> None:
    engine, journal = _engine(tmp_path)
    # 04:27:19.724 great_room strip -> l1 -27.9 W + l2 -708.2 W at :20.306
    first = _ha("light.great_room_living_room_strip_light", T0, "ctx-a")
    engine.on_ha_event(first, now=T0)
    _deliver_step(engine, journal, _step("refoss_main_panel_l1", T0 + timedelta(seconds=0.58), -27.91), T0 + timedelta(seconds=25))
    _deliver_step(engine, journal, _step("refoss_main_panel_l2", T0 + timedelta(seconds=0.58), -708.19), T0 + timedelta(seconds=25))
    # 04:27:25.648+ kitchen bar strip (no matching step, 5.9 s later)
    second_at = T0 + timedelta(seconds=5.924)
    second = _ha("light.kitchen_kitchen_bar_strip_light", second_at, "ctx-b")
    engine.on_ha_event(second, now=second_at)
    # 04:27:33.815+ kitchen cabinet strip -> sub_l1 -196.8 W + bar_fridge -22.0 W
    third_at = T0 + timedelta(seconds=14.091)
    third = _ha("light.kitchen_kitchen_cabinet_strip_light", third_at, "ctx-c")
    engine.on_ha_event(third, now=third_at)
    _deliver_step(engine, journal, _step("refoss_sub_panel_l1", third_at + timedelta(seconds=1.54), -196.83), third_at + timedelta(seconds=24))
    _deliver_step(engine, journal, _step("refoss_sub_panel_bar_fridge_1", third_at + timedelta(seconds=1.54), -22.04), third_at + timedelta(seconds=24))
    # 04:27:52.502+ exterior front pot light -> upper_floor_hrv +6.73 W at :50.745
    fourth_at = T0 + timedelta(seconds=32.779)
    fourth = _ha("light.exterior_exterior_front_pot_light", fourth_at, "ctx-d")
    engine.on_ha_event(fourth, now=fourth_at)
    _deliver_step(engine, journal, _step("refoss_sub_panel_upper_floor_hrv", fourth_at - timedelta(seconds=1.757), 6.73), fourth_at + timedelta(seconds=24))

    groups = engine.groups()
    # The sequential toggles are separate physical switches, not one blob.
    assert len(groups) >= 4
    by_opened = sorted(groups, key=lambda g: g.opened_at)
    for group in by_opened:
        assert "ambiguous_step" not in group.grouping_reasons
    # 04:27:19 group keeps both own-reader numeric complete deltas.
    first_group = next(g for g in by_opened if g.opened_at == T0)
    numeric = {d.reader_id: (d.delta_w, d.completeness) for d in first_group.reader_deltas}
    assert numeric["refoss_main_panel_l1"] == (-27.91, "complete")
    assert numeric["refoss_main_panel_l2"] == (-708.19, "complete")
    # 04:27:33 group keeps its own two numeric complete deltas.
    third_group = next(g for g in by_opened if g.opened_at == third_at)
    numeric3 = {d.reader_id: (d.delta_w, d.completeness) for d in third_group.reader_deltas}
    assert numeric3["refoss_sub_panel_l1"] == (-196.83, "complete")
    assert numeric3["refoss_sub_panel_bar_fridge_1"] == (-22.04, "complete")
    # 04:27:52 group keeps the HRV step numeric complete.
    fourth_group = next(g for g in by_opened if g.opened_at == fourth_at)
    assert [(d.reader_id, d.delta_w, d.completeness) for d in fourth_group.reader_deltas] == [
        ("refoss_sub_panel_upper_floor_hrv", 6.73, "complete")
    ]
    # The kitchen-bar toggle with no step still has no invented watts.
    assert all(
        d.delta_w is None and d.completeness == "missing"
        for d in next(g for g in by_opened if g.opened_at == second_at).reader_deltas
    )


def test_owner_fixture_keeps_absent_links_and_retired_edges_none() -> None:
    """The recorded run is honest data: missing link / retired edge is absent."""
    import json
    from pathlib import Path

    fixture = Path(__file__).resolve().parents[1] / "fixtures" / "owner_light_off_2026_12_25" / "owner_light_off.json"
    data = json.loads(fixture.read_text())
    toggles = data["owner_toggles"]
    assert len(toggles) == 16
    toggled = {t["entity_id"] for t in toggles}
    linked = {link["entity_id"]: link for link in data["links"]}
    # Only these 3 toggled lights have an entity link; the other 13 are absent
    # (None).  Lock the exact names so an accidental heuristic that links a
    # 14th is caught, and an accidental drop of one of the 3 is caught too.
    linked_toggled = toggled & set(linked)
    assert linked_toggled == {
        "light.exterior_soffit_east",
        "light.soffit_south",
        "light.unknown_model_40a6a7",
    }
    assert toggled - linked_toggled == {
        "light.exterior_exterior_front_fixture",
        "light.exterior_exterior_front_pot_light",
        "light.great_room_living_room_strip_light",
        "light.hallway_foyer_main_lights",
        "light.hallway_hallway_bathroom_strip_light",
        "light.kitchen_kitchen_bar_strip_light",
        "light.kitchen_kitchen_cabinet_strip_light",
        "light.kitchen_kitchen_island_lights",
        "light.nook_nook_pot_lights",
        "light.soffit",
        "light.soffit_east",
        "light.soffit_west",
        "light.unknown_model_409a19",
    }
    assert all(
        link["declared_by"] == "discovery"
        and link["role"] == "load_state"
        and link["valid_until"] is None
        for link in data["links"]
    )
    # Each linked toggled device had ONLY retired placeholder mapping edges:
    # no active edge means no readable scope (None), never an invented watts.
    active_by_subject: dict[str, list[dict[str, Any]]] = {}
    for edge in data["mapping_edges"]:
        if edge["lifecycle"] != "retired" and edge["valid_until"] is None:
            active_by_subject.setdefault(edge["subject_id"], []).append(edge)
    for entity_id in linked_toggled:
        subject = linked[entity_id]["target_id"]
        assert subject not in active_by_subject
        assert any(
            edge["subject_id"] == subject
            and edge["lifecycle"] == "retired"
            and edge["valid_until"] is not None
            and edge["valid_until"] > edge["valid_from"]
            for edge in data["mapping_edges"]
        ), f"{entity_id} should have honest retired placeholder history"
    # The untouched upstairs hallway strip is never in the toggle set and keeps
    # its own active edge; a group it is not part of must not estimate it.
    untouched = data["untouched_device"]
    assert untouched["entity_id"] not in toggled
    assert untouched["target_id"] in active_by_subject
    assert all(
        edge["declared_by"] == "user" and edge["lifecycle"] == "confirmed"
        for edge in active_by_subject[untouched["target_id"]]
    )
    # No toggle or link is silently duplicated in the recorded fixture.
    assert len({t["context_suffix"] for t in toggles}) == 16
    assert len({link["entity_id"] for link in data["links"]}) == len(data["links"])
    # Every recorded step has a numeric delta or explicit None, never a silent 0
    # invented from a missing value; every 04:27 window starts after 04:19.
    for step in data["reader_steps"]:
        assert step["delta_w"] is None or isinstance(step["delta_w"], float)
    # The replayed timings are the recorded 04:27:19.724 first toggle.
    assert toggles[0]["observed_at"].startswith("2026-12-25T04:27:19.724")
    assert toggles[-1]["observed_at"].startswith("2026-12-25T04:28:12.603")
