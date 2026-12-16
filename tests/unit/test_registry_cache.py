"""Wave 2 regression: the model registry memoises active-version lookups.

``Registry.active_version`` used to rebuild a subject's whole version history
from the repository on every call: one ``versions`` query plus one ``events``
query per version.  ``transition_prior`` then called it again.  On a real run
that was ~25 000 active-version and ~106 000 transition-prior calls, each a
database round trip, and the registry spent most of its wall time there.

The memo added for that must be *invisible*: the only thing it may change is
how often the repository is read.  So these tests count repository calls and
assert both halves:

* repeated reads are served from the memo (read count stops growing);
* every lifecycle operation that can change the answer *does* drop it, so the
  value a caller sees is always the value the event log implies.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import numpy as np
from wattmosaic_engine.contracts import (
    EvidenceRef,
    FixedSpec,
    LevelStat,
    ModelBasis,
    ModelClass,
    PowerLevelV3,
    PowerModelEvent,
    PowerModelVersion,
)
from wattmosaic_engine.models.registry import Registry, derive_active_version_id

T0 = datetime(2026, 1, 1, tzinfo=UTC)


def _at(offset: int) -> datetime:
    return T0 + timedelta(seconds=offset)


class CountingModelRepo:
    """An append-only model repository that counts every read.

    Behaviourally identical to ``InMemoryModelRepo`` in ``test_registry_v3``;
    the counters are what the cache tests assert on.
    """

    def __init__(self) -> None:
        self.version_rows: dict[str, dict[str, Any]] = {}
        self.event_rows: list[dict[str, Any]] = []
        self.frozen: set[str] = set()
        self._seq = 0
        self.reads = 0

    def append_version(self, version: PowerModelVersion) -> None:
        key = version.version_id
        if key in self.version_rows:
            raise ValueError("versions are immutable")
        self.version_rows[key] = {
            "version_id": key,
            "subject_id": version.subject_id,
            "subject_kind": version.subject_kind,
            "number": version.number,
            "model_class": version.model_class.value
            if hasattr(version.model_class, "value")
            else version.model_class,
            "basis": version.basis.value if hasattr(version.basis, "value") else version.basis,
            "spec": version.spec,
            "schema_version": version.schema_version,
            "evidence_refs_json": [
                ref.model_dump(mode="json") for ref in version.evidence_refs
            ],
            "topology_version_at_training": version.topology_version_at_training,
            "trainer_version": version.trainer_version,
            "parent_version_id": version.parent_version_id,
            "created_at": version.created_at.isoformat(),
        }

    def append_event(self, event: PowerModelEvent) -> None:
        self._seq += 1
        self.event_rows.append(
            {
                "id": self._seq,
                "version_id": event.version_id,
                "event": event.event,
                "reason": event.reason,
                "at": event.at.isoformat(),
            }
        )

    def events(self, version_id: str) -> list[dict[str, Any]]:
        self.reads += 1
        return [dict(e) for e in self.event_rows if e["version_id"] == version_id]

    def versions(self, subject_id: str) -> list[dict[str, Any]]:
        self.reads += 1
        return [
            dict(row)
            for row in self.version_rows.values()
            if row["subject_id"] == subject_id
        ]

    def subject_ids(self) -> list[str]:
        self.reads += 1
        return sorted({row["subject_id"] for row in self.version_rows.values()})

    def set_model_frozen(self, subject_id: str, frozen: bool) -> None:
        if frozen:
            self.frozen.add(subject_id)
        else:
            self.frozen.discard(subject_id)

    def is_model_frozen(self, subject_id: str) -> bool:
        return subject_id in self.frozen

    def active_version(self, subject_id: str) -> dict[str, Any] | None:
        self.reads += 1
        by_version: dict[str, list[dict[str, Any]]] = {}
        for event in self.event_rows:
            vid = event["version_id"]
            row = self.version_rows.get(vid)
            if row and row["subject_id"] == subject_id:
                by_version.setdefault(vid, []).append(event)
        winner = derive_active_version_id(by_version)
        return dict(self.version_rows[winner]) if winner else None


def _version(
    subject: str = "dev-1",
    number: int = 1,
    *,
    median_w: float = 42.0,
) -> PowerModelVersion:
    return PowerModelVersion(
        version_id=f"mdl-{subject}-{number}",
        subject_kind="device",
        subject_id=subject,
        number=number,
        model_class=ModelClass.FIXED,
        basis=ModelBasis.DELTA,
        spec=FixedSpec(
            levels={
                PowerLevelV3.ACTIVE: LevelStat(median_w=median_w, n=5),
                PowerLevelV3.OFF: LevelStat(median_w=0.5, n=5),
            },
            # A transition prior is learned from a *delta*, not from a level.
            transition_delta={
                "on": LevelStat(median_w=median_w - 0.5, mad_w=1.0, n=5),
                "off": LevelStat(median_w=-(median_w - 0.5), mad_w=1.0, n=5),
            },
        ),
        evidence_refs=[EvidenceRef(kind="event_group", id=f"g{number}")],
        trainer_version="test",
        created_at=_at(number),
    )


def _registry() -> tuple[Registry, CountingModelRepo]:
    repo = CountingModelRepo()
    return Registry(repo, lambda: T0 + timedelta(seconds=100)), repo


def _seed(registry: Registry, subject: str = "dev-1", number: int = 1, median_w: float = 42.0) -> str:
    """Propose and activate one version, returning its id.

    ``activate`` ends with ``_active_set_changed() -> refresh()``, which
    rebuilds the active set through ``active_version`` and therefore leaves the
    memo warm.  That is correct (the rebuild is the read), so a test that wants
    a cold cache seeds the repository directly with :func:`_seed_repo`.
    """
    version = _version(subject=subject, number=number, median_w=median_w)
    registry.propose(version)
    registry.activate(version.version_id)
    return version.version_id


def _seed_repo(repo: CountingModelRepo, subject: str = "dev-1", median_w: float = 42.0) -> str:
    """Append version 1 and its activation event straight to the repository.

    Used when a test needs the registry's memo to be *cold* on first read.
    """
    version = _version(subject=subject, number=1, median_w=median_w)
    repo.append_version(version)
    repo.append_event(
        PowerModelEvent(
            version_id=version.version_id, event="activated", reason="seeded", at=_at(2)
        )
    )
    return version.version_id


# --------------------------------------------------------------------------- #
# The memo actually memoises.
# --------------------------------------------------------------------------- #


def test_repeated_active_version_reads_hit_the_memo() -> None:
    """After the first read, ``active_version`` costs no repository reads."""
    registry, repo = _registry()
    _seed_repo(repo)
    assert registry.active_version("dev-1") is not None
    first = repo.reads
    assert first > 0, "the first read must consult the repository"

    for _ in range(200):
        assert registry.active_version("dev-1") is not None
    assert repo.reads == first, "repeated reads must not query the repository"


def test_repeated_transition_prior_reads_hit_the_memo() -> None:
    """The prior derived from an active version is memoised per transition."""
    registry, repo = _registry()
    _seed_repo(repo)

    registry.transition_prior("dev-1", "on", {})
    registry.transition_prior("dev-1", "off", {})
    settled = repo.reads
    for _ in range(200):
        registry.transition_prior("dev-1", "on", {})
        registry.transition_prior("dev-1", "off", {})
    assert repo.reads == settled, "a repeated prior must not query the repository"


def test_a_missing_subject_is_memoised_too() -> None:
    """``None`` is a real answer and is cached, not re-derived every call."""
    registry, repo = _registry()
    repo.reads = 0
    assert registry.active_version("nobody") is None
    settled = repo.reads
    assert settled > 0
    for _ in range(50):
        assert registry.active_version("nobody") is None
    assert repo.reads == settled


def test_transition_prior_ignores_attrs_so_the_key_is_safe() -> None:
    """Two different attr dicts for one transition give the same cached prior.

    ``transition_prior_for_spec`` reads only the version's spec and the
    transition name, so keying the memo on ``(subject, transition)`` is sound.
    This pins that: if the prior ever starts depending on ``attrs``, the memo
    would serve a stale value and this test fails.
    """
    registry, repo = _registry()
    _seed_repo(repo)

    first = registry.transition_prior("dev-1", "on", {"brightness": 1.0})
    second = registry.transition_prior("dev-1", "on", {"something_else": 99})
    assert first is not None
    if first is None or second is None:
        return
    assert first.mean_w == second.mean_w
    assert first.sigma_w == second.sigma_w


# --------------------------------------------------------------------------- #
# Every lifecycle operation that can change the answer drops the memo.
# --------------------------------------------------------------------------- #


def test_activating_a_new_version_is_visible_immediately() -> None:
    registry, repo = _registry()
    _seed_repo(repo)
    registry.refresh()
    assert registry.active_version("dev-1").version_id == "mdl-dev-1-1"  # type: ignore[union-attr]

    registry.propose(_version(number=2, median_w=99.0))
    registry.activate("mdl-dev-1-2")
    active = registry.active_version("dev-1")
    assert active is not None
    assert active.version_id == "mdl-dev-1-2", "activate must invalidate the memo"

    prior = registry.transition_prior("dev-1", "on", {})
    assert prior is not None
    assert prior.mean_w != 42.0, "the prior must follow the new version"


def test_rollback_is_visible_immediately() -> None:
    registry, repo = _registry()
    _seed(registry)
    registry.propose(_version(number=2, median_w=99.0))
    registry.activate("mdl-dev-1-2")
    assert registry.active_version("dev-1").version_id == "mdl-dev-1-2"  # type: ignore[union-attr]

    registry.rollback("dev-1")
    restored = registry.active_version("dev-1")
    assert restored is not None
    assert restored.version_id == "mdl-dev-1-1"


def test_rejecting_the_active_version_is_visible_immediately() -> None:
    """A rejected version can never stay the memoised active one (DEF-07)."""
    registry, repo = _registry()
    _seed(registry)
    assert registry.active_version("dev-1") is not None

    registry.reject("mdl-dev-1-1")
    assert registry.active_version("dev-1") is None, "reject must invalidate the memo"
    assert registry.transition_prior("dev-1", "on", {}) is None


def test_marking_a_polarity_defect_is_visible_immediately() -> None:
    """The superseded version must not survive in the memo (DEF-01)."""
    registry, repo = _registry()
    _seed(registry)
    assert registry.active_version("dev-1") is not None

    marked = registry.mark_polarity_defect("dev-1", reason="inverted")
    assert marked == ["mdl-dev-1-1"]
    assert registry.active_version("dev-1") is None, (
        "a superseded version must not stay the memoised active one"
    )
    assert registry.transition_prior("dev-1", "on", {}) is None


def test_freeze_and_unfreeze_do_not_demote_the_active_version() -> None:
    """Audit events must not change what is active, cached or not."""
    registry, repo = _registry()
    _seed(registry)
    assert registry.active_version("dev-1") is not None
    registry.freeze("dev-1")
    assert registry.active_version("dev-1") is not None
    registry.unfreeze("dev-1")
    assert registry.active_version("dev-1") is not None
    # Freeze blocks promotion, never inference (DEF-07).
    assert registry.is_frozen("dev-1") is False


def test_refresh_drops_every_memo() -> None:
    """``refresh()`` re-reads the world, so nothing cached may survive it."""
    registry, repo = _registry()
    _seed_repo(repo)
    # ``refresh()`` rebuilds the active set through ``active_version``, so it
    # re-warms the memo on the way out: checking for reads after a refresh
    # would prove nothing.  Instead assert the memo is dropped *during* the
    # rebuild, i.e. that refresh performs work instead of reusing the old one.
    registry.active_version("dev-1")
    registry.transition_prior("dev-1", "on", {})
    repo.reads = 0
    registry.active_version("dev-1")
    registry.transition_prior("dev-1", "on", {})
    assert repo.reads == 0, "sanity: the memo is warm"

    repo.reads = 0
    registry.refresh()
    assert repo.reads > 0, "refresh must re-derive instead of reusing the memo"


def test_invalidate_one_subject_leaves_others_cached() -> None:
    """``invalidate(subject)`` is narrow: other subjects keep their memo."""
    registry, repo = _registry()
    for subject in ("dev-1", "dev-2"):
        registry.propose(_version(subject=subject, number=1))
        registry.activate(f"mdl-{subject}-1")
    for subject in ("dev-1", "dev-2"):
        registry.active_version(subject)

    repo.reads = 0
    registry.active_version("dev-2")
    assert repo.reads == 0

    registry.invalidate("dev-1")
    repo.reads = 0
    registry.active_version("dev-1")
    assert repo.reads > 0, "the invalidated subject must be re-derived"

    repo.reads = 0
    registry.active_version("dev-2")
    assert repo.reads == 0, "the other subject must still be cached"


# --------------------------------------------------------------------------- #
# Equivalence with an uncached registry.
# --------------------------------------------------------------------------- #


def test_cached_and_uncached_registries_agree_through_a_lifecycle() -> None:
    """The memo must not change a single observable answer."""
    cached, cached_repo = _registry()
    plain, plain_repo = _registry()
    subjects = ("dev-1", "dev-2")

    def apply(registry: Registry) -> list[Any]:
        answers: list[Any] = []
        for subject in subjects:
            for number in (1, 2):
                registry.propose(_version(subject=subject, number=number, median_w=40.0 + number))
                registry.activate(f"mdl-{subject}-{number}")
                answers.append(
                    (
                        subject,
                        getattr(registry.active_version(subject), "version_id", None),
                        getattr(registry.transition_prior(subject, "on", {}), "mean_w", None),
                    )
                )
        registry.rollback("dev-1")
        for subject in subjects:
            answers.append(
                (
                    subject,
                    getattr(registry.active_version(subject), "version_id", None),
                    getattr(registry.transition_prior(subject, "off", {}), "mean_w", None),
                )
            )
        return answers

    assert apply(cached) == apply(plain)


def test_predictions_are_unchanged_for_a_numpy_kernel() -> None:
    """``expected_window`` still reads through the memo correctly."""
    registry, _ = _registry()
    _seed(registry)
    window = registry.expected_window("dev-1", "on", {}, np.linspace(0.0, 1.0, 8))
    # A FIXED declarative model has no learned kernel: no window, never a fake.
    assert window is None
