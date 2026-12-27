"""P4: user-declared PAIRED_LEG / SAME_CONDUCTOR edges constrain the T5 fold.

Coincident equal steps on the two legs of a declared pair must not create a
CONTAINS edge between them; a SAME_CONDUCTOR alias with a present canonical
reader gets no CONTAINS edges (its evidence folds under the canonical).  Names
here are arbitrary (no scenario knowledge).
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

from wattmosaic_engine.contracts import (
    EdgeEvidence,
    RelationType,
    TopologyEdgeState,
    TopologyEdgeV3,
)
from wattmosaic_engine.electrical.topology_inference import DeltaObservation, TopologyInferenceView

T0 = datetime(2026, 1, 1, tzinfo=UTC)


def _declared(
    relation: RelationType,
    source: str,
    target: str,
    *,
    declared_by: str = "user",
    lifecycle: TopologyEdgeState = TopologyEdgeState.STRUCTURAL,
) -> TopologyEdgeV3:
    return TopologyEdgeV3(
        edge_id=f"decl::{relation.value}::{source}::{target}",
        relation=relation,
        source_endpoint_id=source,
        target_endpoint_id=target,
        lifecycle=lifecycle,
        declared_by=declared_by,  # type: ignore[arg-type]
        beta=1.0,
        beta_basis="unity",
        evidence=EdgeEvidence(),
        valid_from=T0,
        pinned=False,
    )


def _versions_service(*edges: TopologyEdgeV3) -> SimpleNamespace:
    """A VersionService double carrying one active version with ``edges``."""
    view = SimpleNamespace(edges=lambda: list(edges))
    return SimpleNamespace(
        current=lambda: SimpleNamespace(topology_version_id="tv-1"),
        topology_view=lambda _vid: view,
    )


def _runtime_with(edges: tuple[TopologyEdgeV3, ...], *, fresh: bool) -> SimpleNamespace:
    """A RuntimeMixin instance whose active version carries ``edges``.

    ``fresh`` decides whether the canonical reader reported inside the
    staleness window (``_fresh_canonicals`` reads the reader state).
    """
    from wattmosaic_engine.core.runtime import RuntimeMixin

    now = T0 + timedelta(hours=1)
    reported = (SimpleNamespace(observed_at=now, active_power_w=100.0),) if fresh else ()
    state = SimpleNamespace(
        window=lambda _reader, _since, _until: reported,
        cadence=lambda _reader: SimpleNamespace(seconds=15.0),
    )
    core = SimpleNamespace(
        version_service=_versions_service(*edges),
        reader_state=state,
        _clock=lambda: now,
        _ALIAS_STALE_MIN_S=RuntimeMixin._ALIAS_STALE_MIN_S,
        _ALIAS_STALE_FACTOR=RuntimeMixin._ALIAS_STALE_FACTOR,
    )
    core._parent_sample_interval_uncapped = (  # noqa: E731
        lambda reader: RuntimeMixin._parent_sample_interval_uncapped(core, reader)
    )
    return core


def _conclusions(view: TopologyInferenceView) -> set[tuple[str, str]]:
    return {
        (edge.source_endpoint_id, edge.target_endpoint_id)
        for edge in view.edges
        if str(getattr(edge.relation, "value", edge.relation)) == "contains"
        and edge.lifecycle not in (TopologyEdgeState.REJECTED, TopologyEdgeState.RETIRED)
    }


def test_declared_pair_legs_never_get_contains_between_them() -> None:
    legs = frozenset({"leg_x", "leg_y"})
    edges = (
        _declared(RelationType.PAIRED_LEG, "leg_x", "leg_y"),
        _declared(RelationType.PAIRED_LEG, "leg_y", "leg_x"),
    )
    view = TopologyInferenceView(edges=edges, at=T0)
    for i in range(8):
        view = view.observe_group(
            DeltaObservation(
                group_id=f"g{i}",
                deltas={"leg_x": (150.0, 2.0), "leg_y": (150.0, 2.0)},
                at=T0,
                cause_id=f"cause-{i % 2}",
            ),
            declared_pairs=frozenset({legs}),
        )
    conclusions = _conclusions(view)
    assert ("leg_x", "leg_y") not in conclusions
    assert ("leg_y", "leg_x") not in conclusions


def test_existing_inferred_contains_between_declared_legs_is_rejected() -> None:
    inferred = TopologyEdgeV3(
        edge_id="te-inf::leg_x::leg_y",
        relation=RelationType.CONTAINS,
        source_endpoint_id="leg_x",
        target_endpoint_id="leg_y",
        lifecycle=TopologyEdgeState.STRUCTURAL,
        declared_by="inference",
        beta=1.0,
        beta_basis="unity",
        evidence=EdgeEvidence(support=20, independent_causes=3),
        valid_from=T0,
        pinned=False,
    )
    view = TopologyInferenceView(edges=(inferred,), at=T0)
    view = view.observe_group(
        DeltaObservation(
            group_id="g0",
            deltas={"elsewhere": (50.0, 2.0)},
            at=T0,
            cause_id="c0",
        ),
        declared_pairs=frozenset({frozenset({"leg_x", "leg_y"})}),
    )
    edge = view.edge("leg_x", "leg_y")
    assert edge is not None
    assert edge.lifecycle == TopologyEdgeState.REJECTED


def test_declared_alias_gets_no_contains_while_canonical_is_present() -> None:
    aliases = {"alias_r": "canonical_r"}
    view = TopologyInferenceView(at=T0)
    for i in range(8):
        view = view.observe_group(
            DeltaObservation(
                group_id=f"g{i}",
                deltas={"canonical_r": (150.0, 2.0), "alias_r": (150.0, 2.0)},
                at=T0,
                cause_id=f"cause-{i % 2}",
            ),
            declared_pairs=frozenset({frozenset({"alias_r", "canonical_r"})}),
            alias_canonical=aliases,
        )
    conclusions = _conclusions(view)
    # The alias is suppressed while the canonical reader has a reading.
    assert not any(reader == "alias_r" for pair in conclusions for reader in pair)


def test_runtime_reads_declared_alias_direction_and_ignores_inferred_edges() -> None:
    """A declared SAME_CONDUCTOR edge is stored canonical -> alias.

    ``source_endpoint_id`` is the canonical conductor and
    ``target_endpoint_id`` the alias.  Regression: the first P4 cut picked the
    canonical as the smaller endpoint id, which would suppress a real panel CT
    as a parent whenever the alias id happens to sort first.  Inferred
    SAME_CONDUCTOR/PAIRED_LEG edges carry no installer direction and must not
    constrain the fold.
    """
    from types import SimpleNamespace

    from wattmosaic_engine.contracts import RelationType, TopologyEdgeState
    from wattmosaic_engine.core.runtime import RuntimeMixin

    def edge(relation, source, target, declared_by):
        return SimpleNamespace(
            relation=relation,
            lifecycle=TopologyEdgeState.STRUCTURAL,
            source_endpoint_id=source,
            target_endpoint_id=target,
            declared_by=declared_by,
        )

    edges = [
        edge(RelationType.SAME_CONDUCTOR, "z_canonical", "a_alias", "user"),
        edge(RelationType.SAME_CONDUCTOR, "b_inferred", "c_inferred", "inference"),
        edge(RelationType.PAIRED_LEG, "leg_1", "leg_2", "user"),
    ]
    service = SimpleNamespace(
        current=lambda: SimpleNamespace(topology_version_id="tv-1"),
        topology_view=lambda _vid: SimpleNamespace(edges=lambda: edges),
    )
    core = SimpleNamespace(version_service=service)
    pairs, aliases = RuntimeMixin._declared_topology_constraints(core)  # type: ignore[arg-type]
    assert aliases == {"a_alias": "z_canonical"}
    assert frozenset({"leg_1", "leg_2"}) in pairs
    assert frozenset({"a_alias", "z_canonical"}) in pairs
    assert frozenset({"b_inferred", "c_inferred"}) not in pairs


def _fold_alias_observations(
    pairs: frozenset[frozenset[str]],
    aliases: dict[str, str],
    canonical_fresh: frozenset[str],
) -> TopologyInferenceView:
    """Fold alias-vs-child steps through the P4 suppression path."""
    view = TopologyInferenceView(at=T0)
    for i in range(8):
        view = view.observe_group(
            DeltaObservation(
                group_id=f"g{i}",
                deltas={"alias_r": (150.0, 2.0), "child_r": (150.0, 2.0)},
                at=T0 + timedelta(minutes=i),
                cause_id=f"cause-{i % 2}",
            ),
            observed={"z_canonical": (2.0, 150.0)},
            declared_pairs=pairs,
            alias_canonical=aliases,
            canonical_fresh=canonical_fresh,
        )
    return view


def test_user_declared_canonical_to_alias_suppresses_the_alias_only() -> None:
    """(a) A user declaration is stored canonical -> alias (source = canonical).

    The alias must be the suppressed member while the canonical is fresh; the
    canonical must keep collecting CONTAINS evidence.  The ids sort alias
    first, so picking the canonical by id order would hide the real row.
    """
    from wattmosaic_engine.core.runtime import RuntimeMixin

    edge = _declared(RelationType.SAME_CONDUCTOR, "z_canonical", "a_alias")
    core = _runtime_with((edge,), fresh=True)
    pairs, aliases = RuntimeMixin._declared_topology_constraints(core)  # type: ignore[arg-type]
    assert aliases == {"a_alias": "z_canonical"}
    assert frozenset({"a_alias", "z_canonical"}) in pairs

    fresh = RuntimeMixin._fresh_canonicals(core, aliases)  # type: ignore[arg-type]
    assert fresh == frozenset({"z_canonical"})

    view = _fold_alias_observations(pairs, aliases, fresh)
    readers = {reader for pair in _conclusions(view) for reader in pair}
    assert "a_alias" not in readers
    canonical_edge = view.edge("z_canonical", "child_r")
    assert canonical_edge is not None and canonical_edge.evidence.support >= 1


def test_user_declared_canonical_to_alias_does_not_suppress_the_canonical() -> None:
    """(a, reverse) With the canonical fresh the canonical is never suppressed."""
    from wattmosaic_engine.core.runtime import RuntimeMixin

    edge = _declared(RelationType.SAME_CONDUCTOR, "z_canonical", "a_alias")
    core = _runtime_with((edge,), fresh=True)
    pairs, aliases = RuntimeMixin._declared_topology_constraints(core)  # type: ignore[arg-type]
    fresh = RuntimeMixin._fresh_canonicals(core, aliases)  # type: ignore[arg-type]
    assert fresh == frozenset({"z_canonical"})
    view = _fold_alias_observations(pairs, aliases, fresh)
    # The alias is the suppressed member; the canonical keeps its evidence.
    # The reverse mapping would instead suppress the canonical while the
    # alias stands in for it.
    readers = {reader for pair in _conclusions(view) for reader in pair}
    assert "a_alias" not in readers
    canonical_edge = view.edge("z_canonical", "child_r")
    assert canonical_edge is not None and canonical_edge.evidence.support >= 1
    assert not any(
        "a_alias" in pair and "z_canonical" in pair for pair in _conclusions(view)
    )


def test_migrated_canonical_to_alias_row_suppresses_the_alias() -> None:
    """(b) v014 backfills ``alias_of_ct_id`` as canonical -> alias, declared_by=migration.

    Legacy migration rows are read by the same boundary as user declarations
    (no schema migration needed) and suppress the alias like a user row.
    """
    from wattmosaic_engine.core.runtime import RuntimeMixin

    legacy = _declared(RelationType.SAME_CONDUCTOR, "z_canonical", "a_alias", declared_by="migration")
    core = _runtime_with((legacy,), fresh=True)
    pairs, aliases = RuntimeMixin._declared_topology_constraints(core)  # type: ignore[arg-type]
    assert aliases == {"a_alias": "z_canonical"}
    assert frozenset({"a_alias", "z_canonical"}) in pairs

    view = _fold_alias_observations(pairs, aliases, frozenset({"z_canonical"}))
    assert "a_alias" not in {reader for pair in _conclusions(view) for reader in pair}


def test_legacy_alias_pointer_row_is_normalised_at_read_time() -> None:
    """(b) Legacy ``alias_of_ct_id`` backfills read as canonical -> alias.

    Migration v014 writes ``source=alias_of_ct_id`` (the canonical channel) and
    ``target=ct_id`` (the alias channel) as ``declared_by="migration"``.  The
    read boundary accepts migration rows and normalises them to the same
    ``alias -> canonical`` map as user declarations; no schema migration is
    needed to make an existing row suppress its alias.
    """
    from wattmosaic_engine.core.runtime import RuntimeMixin

    legacy = _declared(RelationType.SAME_CONDUCTOR, "z_canonical", "a_alias", declared_by="migration")
    core = _runtime_with((legacy,), fresh=True)
    pairs, aliases = RuntimeMixin._declared_topology_constraints(core)  # type: ignore[arg-type]
    assert aliases == {"a_alias": "z_canonical"}
    assert frozenset({"a_alias", "z_canonical"}) in pairs
    view = _fold_alias_observations(pairs, aliases, frozenset({"z_canonical"}))
    assert "a_alias" not in {reader for pair in _conclusions(view) for reader in pair}


def test_inferred_canonical_to_alias_behaves_like_a_declared_one_once_structural() -> None:
    """(c) An inferred STRUCTURAL canonical -> alias suppresses the same member."""
    from wattmosaic_engine.core.runtime import RuntimeMixin

    inferred = _declared(
        RelationType.SAME_CONDUCTOR,
        "z_canonical",
        "a_alias",
        declared_by="inference",
    )
    assert inferred.lifecycle == TopologyEdgeState.STRUCTURAL
    view = SimpleNamespace(edges=(inferred,))
    pairs, aliases = RuntimeMixin._inferred_alias_constraints(  # type: ignore[arg-type]
        SimpleNamespace(), view
    )
    assert aliases == {"a_alias": "z_canonical"}
    assert frozenset({"a_alias", "z_canonical"}) in pairs

    # A candidate/provisional inferred edge is not yet a constraint.
    candidate = inferred.model_copy(update={"lifecycle": TopologyEdgeState.CANDIDATE})
    _, pending = RuntimeMixin._inferred_alias_constraints(  # type: ignore[arg-type]
        SimpleNamespace(), SimpleNamespace(edges=(candidate,))
    )
    assert pending == {}

    fresh = frozenset({"z_canonical"})
    view = _fold_alias_observations(pairs, aliases, fresh)
    assert "a_alias" not in {reader for pair in _conclusions(view) for reader in pair}
    declared_view = _fold_alias_observations(pairs, aliases, fresh)
    assert _conclusions(view) == _conclusions(declared_view)


def test_declare_topology_edge_stores_canonical_to_alias(tmp_path) -> None:
    """(d) The write path stores SAME_CONDUCTOR canonical -> alias unchanged."""
    from pathlib import Path

    from wattmosaic_engine.core.topology_api import TopologyService
    from wattmosaic_engine.storage.database import Database
    from wattmosaic_engine.versioning import VersionService

    class _Clock:
        def __call__(self) -> datetime:
            return T0

    db = Database(Path(tmp_path) / "declared_direction.db")
    try:
        clock = _Clock()
        versions = VersionService(
            topology_repo=db.repos.topology_v3,
            mapping_repo=db.repos.mapping,
            clock=clock,
            model_set_id="mset-test",
        )
        service = TopologyService(
            versions=versions,
            topology_repo=db.repos.topology_v3,
            endpoints_repo=db.repos.entities,
            clock=clock,
        )
        result = service.declared_edge(
            relation="same_conductor", source="z_canonical", target="a_alias"
        )
        rows = db.repos.topology_v3.edges()
        row = next(r for r in rows if r["edge_id"] == result["edge_id"])
        assert row["relation"] == RelationType.SAME_CONDUCTOR.value
        assert row["source_endpoint_id"] == "z_canonical"
        assert row["target_endpoint_id"] == "a_alias"
        assert row["declared_by"] == "user"
    finally:
        db.close()
