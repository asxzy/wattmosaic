"""The declared wiring handed to placement: ``child -> parent`` from CONTAINS edges.

``plan_placements`` takes ``child_of`` from the caller, and the caller is the
discovery facade, which already holds the topology ledger.  These tests pin the
translation, because it is the only place a *proposal* could be mistaken for a
declaration:

* only CONTAINS edges are wiring -- a SAME_CONDUCTOR alias or a PAIRED_LEG is a
  different statement about two rows and orders neither;
* only a real lifecycle counts.  ``candidate``/``provisional`` are proposals, and
  letting one prune a tie would resolve R-3's ambiguity with something nobody
  declared;
* the legacy ``confirmed`` spelling still reads as a real lifecycle, exactly as
  the rest of the module already treats it (contract 4.0 renamed the value);
* a malformed edge (self edge, empty endpoint) orders nothing and is dropped, so
  the planner's ancestor walk never has to defend against a cycle.

And one end-to-end case: with the declared edge present in the ledger, a device
that moves two clamp rows identically is placed on the child at its own watts.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

from wattmosaic_engine.config.settings import EngineConfig
from wattmosaic_engine.contracts import (
    EdgeEvidence,
    EndpointKind,
    EndpointScope,
    MeasurementEndpoint,
    RelationType,
    ScopeStatus,
    TopologyEdgeState,
    TopologyEdgeV3,
)
from wattmosaic_engine.core.discovery_api import declared_child_of
from wattmosaic_engine.main import EngineCore
from wattmosaic_engine.storage.database import Database

T0 = datetime(2026, 1, 1, tzinfo=UTC)
PARENT = "ct_parent"
CHILD = "ct_child"


def _edge(
    parent: str,
    child: str,
    *,
    lifecycle: TopologyEdgeState = TopologyEdgeState.STRUCTURAL,
    relation: RelationType = RelationType.CONTAINS,
    edge_id: str | None = None,
) -> TopologyEdgeV3:
    return TopologyEdgeV3(
        edge_id=edge_id or f"te::{parent}->{child}",
        relation=relation,
        source_endpoint_id=parent,
        target_endpoint_id=child,
        lifecycle=lifecycle,
        declared_by="user",
        evidence=EdgeEvidence(support=1, independent_causes=1),
        valid_from=T0,
        pinned=True,
    )


@dataclass(frozen=True)
class _StubEdge:
    """A view-less edge, for shapes the contract itself refuses to build."""

    source_endpoint_id: str
    target_endpoint_id: str
    relation: str = "contains"
    lifecycle: str = "structural"


def _stub(
    parent: str,
    child: str,
    *,
    lifecycle: str = "structural",
    relation: str = "contains",
) -> _StubEdge:
    return _StubEdge(
        source_endpoint_id=parent,
        target_endpoint_id=child,
        relation=relation,
        lifecycle=lifecycle,
    )


def test_a_structural_contains_edge_is_declared_wiring() -> None:
    wiring = declared_child_of([_edge(PARENT, CHILD)])

    assert wiring == {CHILD: PARENT}


def test_a_confirmed_contains_edge_is_declared_wiring() -> None:
    """Contract 4.0 renamed confirmed -> structural; a legacy payload says confirmed.

    ``TopologyEdgeState`` no longer has that value, so a ledger restored from an
    older version presents it as plain text -- which is exactly what the reader
    has to accept.
    """
    wiring = declared_child_of([_stub(PARENT, CHILD, lifecycle="confirmed")])

    assert wiring == {CHILD: PARENT}


def test_a_proposed_edge_is_not_declared_wiring() -> None:
    """A candidate edge is a proposal; pruning a tie with it would be a guess."""
    for lifecycle in (TopologyEdgeState.CANDIDATE, TopologyEdgeState.PROVISIONAL):
        assert declared_child_of([_edge(PARENT, CHILD, lifecycle=lifecycle)]) == {}


def test_a_retired_or_rejected_edge_is_not_declared_wiring() -> None:
    for lifecycle in (TopologyEdgeState.RETIRED, TopologyEdgeState.REJECTED):
        assert declared_child_of([_stub(PARENT, CHILD, lifecycle=str(lifecycle.value))]) == {}


def test_another_relation_is_not_declared_wiring() -> None:
    """Only CONTAINS orders two rows; an alias or a leg pairing does not."""
    for relation in (RelationType.SAME_CONDUCTOR, RelationType.PAIRED_LEG):
        assert declared_child_of([_edge(PARENT, CHILD, relation=relation)]) == {}


def test_a_self_edge_is_dropped() -> None:
    """The contract refuses one, so this only guards a hand-built view."""
    assert declared_child_of([_stub(PARENT, PARENT)]) == {}


def test_a_chain_is_carried_whole() -> None:
    """root > parent > child arrives as two links; the planner walks it."""
    wiring = declared_child_of(
        [
            _edge("root", PARENT),
            _edge(PARENT, CHILD),
        ]
    )

    assert wiring == {PARENT: "root", CHILD: PARENT}


# ---------------------------------------------------------------------------
# End-to-end: the ledger's edge actually reaches the plan.
# ---------------------------------------------------------------------------


def _endpoint(endpoint_id: str, entity_id: str) -> MeasurementEndpoint:
    return MeasurementEndpoint(
        endpoint_id=endpoint_id,
        kind=EndpointKind.CT,
        entity_id=entity_id,
        scope=EndpointScope.CIRCUIT,
        scope_status=ScopeStatus.CANDIDATE,
        enabled=True,
        created_at=T0,
    )


def _sample(at: datetime, value: object) -> dict[str, object]:
    return {"s": str(value), "lu": at.timestamp()}


def _two_clamp_history() -> dict[str, list[dict[str, object]]]:
    """Parent 2000 W, child 300 W; a 60 W fixture toggles on the child.

    Because the child is inside the parent, every toggle moves **both** rows by
    exactly 60 W -- the nested install the user described.
    """
    start = datetime.now(UTC) - timedelta(hours=4)
    parent: list[dict[str, object]] = [_sample(start, 2000.0)]
    child: list[dict[str, object]] = [_sample(start, 300.0)]
    fixture: list[dict[str, object]] = [_sample(start, "off")]
    moment = start
    for _ in range(4):
        on_at = moment + timedelta(minutes=10)
        off_at = on_at + timedelta(minutes=3)
        for row, watts in ((parent, 2000.0), (child, 300.0)):
            tick = moment + timedelta(seconds=20)
            while tick < on_at:
                row.append(_sample(tick, watts))
                tick += timedelta(seconds=30)
        fixture.append(_sample(on_at, "on"))
        for row, watts in ((parent, 2060.0), (child, 360.0)):
            tick = on_at
            while tick < off_at:
                row.append(_sample(tick, watts))
                tick += timedelta(seconds=30)
        fixture.append(_sample(off_at, "off"))
        moment = off_at
    return {
        "sensor.parent_power": parent,
        "sensor.child_power": child,
        "light.fixture": fixture,
    }


class _TwoClampSource:
    connected = True
    last_event_at = None

    def __init__(self) -> None:
        from wattmosaic_engine.ingestion.ha_source import ConnectionState

        self.state = ConnectionState.CONNECTED
        self.payload = _two_clamp_history()

    async def state_snapshot(self) -> list[dict[str, object]]:
        return [
            {"entity_id": "light.fixture", "state": "off", "attributes": {"friendly_name": "Fixture"}},
        ]

    async def registries(self) -> dict[str, object]:
        return {"entities": [], "devices": []}

    async def history(
        self,
        entity_ids: object,
        *,
        start: datetime,
        end: datetime | None = None,
        include_attributes: bool = False,
        timeout_s: float | None = None,
    ) -> dict[str, list[dict[str, object]]]:
        wanted = set(entity_ids)  # type: ignore[arg-type]
        return {key: rows for key, rows in self.payload.items() if key in wanted}


def _core_with_two_clamps(tmp_path: Path) -> tuple[EngineCore, Database]:
    db = Database(tmp_path / "wm.db")
    config = EngineConfig(
        database_path=str(tmp_path / "wm.db"),
        ha_token="not-used",
        auto_placement=False,
    )
    core = EngineCore(config, db)
    core.hasource = _TwoClampSource()  # type: ignore[assignment]
    db.repos.entities.upsert_endpoint(_endpoint(PARENT, "sensor.parent_power"))
    db.repos.entities.upsert_endpoint(_endpoint(CHILD, "sensor.child_power"))
    return core, db


def _install_wiring(core: EngineCore, edges: list[TopologyEdgeV3]) -> None:
    """Put ``edges`` in the live ledger without promoting a version."""
    from wattmosaic_engine.electrical.topology_inference import TopologyInferenceView

    live = getattr(core, "topology_inference", None)
    view = TopologyInferenceView(
        edges=tuple(edges),
        clock=getattr(live, "clock", None),
    )
    core.topology_inference = view


def test_a_declared_edge_places_the_device_on_the_child(tmp_path: Path) -> None:
    """Both rows move 60 W; the declared CONTAINS edge says the child is the row."""
    core, _ = _core_with_two_clamps(tmp_path)
    _install_wiring(core, [_edge(PARENT, CHILD)])

    result = asyncio.run(core.discover_placements(lookback_hours=4, apply=False))

    accepted = result["accepted"]
    assert [entry["ct_id"] for entry in accepted] == [CHILD], (
        f"accepted={accepted!r} refused={result['refused']!r}"
    )
    assert accepted[0]["on_w"] == 60.0


def test_without_a_declared_edge_the_same_install_still_refuses(tmp_path: Path) -> None:
    """The guard: no ledger wiring means the pair is still genuinely ambiguous."""
    core, _ = _core_with_two_clamps(tmp_path)

    result = asyncio.run(core.discover_placements(lookback_hours=4, apply=False))

    assert result["accepted"] == [], result["accepted"]
    assert "moved identically" in result["refused"]["light.fixture"]


def test_a_proposed_edge_in_the_ledger_does_not_resolve_the_pair(tmp_path: Path) -> None:
    """A candidate edge is a proposal: it must not prune the tie.  Measured.

    This is the end-to-end form of the guard above: the wiring only *is* wiring
    when the lifecycle says so, so a ledger full of proposals still refuses.
    """
    core, _ = _core_with_two_clamps(tmp_path)
    _install_wiring(core, [_edge(PARENT, CHILD, lifecycle=TopologyEdgeState.CANDIDATE)])

    result = asyncio.run(core.discover_placements(lookback_hours=4, apply=False))

    assert result["accepted"] == [], result["accepted"]
    assert "moved identically" in result["refused"]["light.fixture"]
