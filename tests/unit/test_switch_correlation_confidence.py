"""RED tests for confidence-ranked switch-to-CT correlation.

These pin the replacement of the current gate-based correlation in
``wattmosaic_engine.ingestion.correlation`` with a confidence-ranked one.  Today
``correlate`` only emits a ``CtCandidate`` once every withholding gate passes, so
a single clean toggle on a one-CT installation is rejected with
``too_few_corroborations`` (``MIN_CORROBORATIONS = 3`` independent on/off pairs)
and the user sees nothing at all.

The new contract is that ``report.matches`` always ranks the plausible
switch-to-CT pairings as ``SwitchMatch`` objects ordered by descending
``confidence`` in ``[0, 1]``.  Thin evidence yields a low confidence instead of
silence, more agreeing events raise it, and a switch that moves no CT never
earns a high-confidence match.

Observations are built directly as ``EntityObservation`` objects: no database, no
Home Assistant, no history parsing and no clock.  Every value is exact and
noise-free.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import UTC, datetime, timedelta

from wattmosaic_engine.ingestion.correlation import EntityObservation, SwitchMatch, correlate

ENTITY = "light.fixture_a"
T0 = datetime(2026, 12, 1, 12, 0, 0, tzinfo=UTC)
NOW = datetime(2026, 12, 2, 12, 0, 0, tzinfo=UTC)
LIGHT_W = 60.0
FIVE_CTS: tuple[str, ...] = ("ct_a", "ct_b", "ct_c", "ct_d", "ct_e")
RESPONDING = "ct_c"
#: Gap between consecutive transitions: far wider than any pairing/co-toggle window.
STEP = timedelta(minutes=10)


def base_levels(ct_ids: Sequence[str]) -> dict[str, float]:
    """Distinct, exact background watts per CT (with the light off)."""
    return {ct_id: 100.0 + 37.0 * index for index, ct_id in enumerate(ct_ids)}


def observation(
    entity_id: str,
    at: datetime,
    was_on: bool,
    responding_ct: str | None,
    base_w: Mapping[str, float],
    delta_w: float,
    ct_ids: Sequence[str],
    noise: float = 0.0,
) -> EntityObservation:
    """One transition with correct before/after rows.

    ``was_on`` is True for an OFF->ON transition.  The light's watts are present
    on ``responding_ct`` whenever the light is on: AFTER an ON transition and
    BEFORE an OFF transition.  ``responding_ct=None`` models a device that moves
    no CT.  ``noise`` is a fixed additive offset (0.0 here: the noise-free case).
    """
    light_on_before = not was_on
    light_on_after = was_on
    before: dict[str, float] = {}
    after: dict[str, float] = {}
    for ct_id in ct_ids:
        load = delta_w if ct_id == responding_ct else 0.0
        before[ct_id] = base_w[ct_id] + (load if light_on_before else 0.0) + noise
        after[ct_id] = base_w[ct_id] + (load if light_on_after else 0.0) + noise
    return EntityObservation(entity_id=entity_id, at=at, was_on=was_on, before_w=before, after_w=after)


def toggles(
    n_pairs: int,
    ct_ids: Sequence[str],
    responding_ct: str | None = RESPONDING,
    *,
    entity_id: str = ENTITY,
    delta_w: float = LIGHT_W,
) -> list[EntityObservation]:
    """``n_pairs`` full on/off cycles, ON first, evenly spaced from ``T0``."""
    base = base_levels(ct_ids)
    result: list[EntityObservation] = []
    for index in range(2 * n_pairs):
        was_on = index % 2 == 0
        result.append(observation(entity_id, T0 + index * STEP, was_on, responding_ct, base, delta_w, ct_ids))
    return result


def assert_valid(match: SwitchMatch) -> None:
    """Every component of a match is a finite score in the documented range."""
    for name in (
        "confidence",
        "response_rate",
        "agreement",
        "strength",
        "specificity",
        "symmetry",
        "corroboration",
    ):
        value = getattr(match, name)
        assert 0.0 <= value <= 1.0, f"{name}={value!r} outside [0, 1]"
    assert match.typical_w >= 0.0


def assert_sorted(matches: Sequence[SwitchMatch]) -> None:
    confidences = [m.confidence for m in matches]
    assert confidences == sorted(confidences, reverse=True)


def matches_for(observations: Sequence[EntityObservation], **kwargs: object) -> tuple[SwitchMatch, ...]:
    report = correlate(observations, now=NOW, **kwargs)  # type: ignore[arg-type]
    matches = report.matches
    assert isinstance(matches, tuple)
    assert_sorted(matches)
    for match in matches:
        assert isinstance(match, SwitchMatch)
        assert_valid(match)
    return matches


def test_helper_builds_rising_on_and_falling_off_transitions() -> None:
    """Guard the fixture: ON rises on the responding CT, OFF falls by the same watts, others are flat."""
    base = base_levels(FIVE_CTS)
    on = observation(ENTITY, T0, True, RESPONDING, base, LIGHT_W, FIVE_CTS)
    off = observation(ENTITY, T0 + STEP, False, RESPONDING, base, LIGHT_W, FIVE_CTS)

    assert on.after_w[RESPONDING] - on.before_w[RESPONDING] == LIGHT_W
    assert off.before_w[RESPONDING] == base[RESPONDING] + LIGHT_W
    assert off.after_w[RESPONDING] == base[RESPONDING]
    assert off.after_w[RESPONDING] - off.before_w[RESPONDING] == -LIGHT_W
    for ct_id in FIVE_CTS:
        if ct_id != RESPONDING:
            assert on.before_w[ct_id] == on.after_w[ct_id]
            assert off.before_w[ct_id] == off.after_w[ct_id]


def test_single_ct_single_on_transition_matches() -> None:
    """One CT, one ON transition: one match on that CT with 0 < confidence <= 1.

    Today this is rejected as ``too_few_corroborations``.
    """
    ct_ids = ("ct_only",)
    base = base_levels(ct_ids)
    obs = [observation(ENTITY, T0, True, "ct_only", base, LIGHT_W, ct_ids)]

    matches = matches_for(obs)

    assert len(matches) == 1
    assert matches[0].entity_id == ENTITY
    assert matches[0].ct_id == "ct_only"
    assert 0.0 < matches[0].confidence <= 1.0


def test_single_ct_single_off_transition_matches() -> None:
    """One CT, one OFF transition (the CT falls): matches that CT with confidence > 0."""
    ct_ids = ("ct_only",)
    base = base_levels(ct_ids)
    obs = [observation(ENTITY, T0, False, "ct_only", base, LIGHT_W, ct_ids)]
    assert obs[0].before_w["ct_only"] - obs[0].after_w["ct_only"] == LIGHT_W

    matches = matches_for(obs)

    assert matches, "a clean OFF step must produce a match"
    assert matches[0].entity_id == ENTITY
    assert matches[0].ct_id == "ct_only"
    assert 0.0 < matches[0].confidence <= 1.0


def test_multi_ct_on_transition_picks_responding_ct() -> None:
    """Five CTs, one ON transition, only one CT responds: it ranks first, strictly above any other CT."""
    base = base_levels(FIVE_CTS)
    obs = [observation(ENTITY, T0, True, RESPONDING, base, LIGHT_W, FIVE_CTS)]

    matches = matches_for(obs)

    assert matches
    assert matches[0].ct_id == RESPONDING
    top = matches[0].confidence
    assert top > 0.0
    for match in matches[1:]:
        assert match.ct_id != RESPONDING
        assert match.confidence < top


def test_repeated_toggles_still_match() -> None:
    """Three full on/off cycles on five CTs: the responding CT ranks first."""
    matches = matches_for(toggles(3, FIVE_CTS))

    assert matches
    assert matches[0].entity_id == ENTITY
    assert matches[0].ct_id == RESPONDING
    assert matches[0].confidence > 0.0
    for match in matches[1:]:
        assert match.confidence < matches[0].confidence


def test_confidence_grows_with_events() -> None:
    """Confidence on the responding CT is non-decreasing over 1, 2, 4 pairs and strictly higher at 4 than at 1."""
    confidences: list[float] = []
    for n_pairs in (1, 2, 4):
        matches = matches_for(toggles(n_pairs, FIVE_CTS))
        assert matches, f"no match with {n_pairs} pair(s)"
        assert matches[0].ct_id == RESPONDING
        confidence = matches[0].confidence
        assert 0.0 <= confidence <= 1.0
        confidences.append(confidence)

    one, two, four = confidences
    assert one <= two <= four, confidences
    assert four > one, confidences


def test_zero_noise_does_not_raise() -> None:
    """``row_noise_w`` of exactly 0.0 on every CT must not divide by zero; the responding CT still matches."""
    noise = dict.fromkeys(FIVE_CTS, 0.0)

    matches = matches_for(toggles(2, FIVE_CTS), row_noise_w=noise)

    assert matches
    assert matches[0].ct_id == RESPONDING
    assert 0.0 < matches[0].confidence <= 1.0


def test_multiple_matches_ranked_by_confidence() -> None:
    """A light on its own circuit (+60 W) that also moves a shared path (+15 W).

    Both CTs genuinely respond, so both are matches; the direct circuit must
    outrank the weaker shared path.  This is the "multiple matches, ranked by
    confidence" contract: an implementation that only ever emits one match, or
    that returns insertion order, fails here.
    """
    base = base_levels(FIVE_CTS)
    direct, shared = RESPONDING, "ct_a"

    def rows(a_w: float, b_w: float) -> dict[str, float]:
        levels = dict(base)
        levels[shared] = base[shared] + a_w
        levels[direct] = base[direct] + b_w
        return levels

    obs = [
        EntityObservation(
            entity_id=ENTITY,
            at=T0,
            was_on=True,
            before_w=rows(0.0, 0.0),
            after_w=rows(15.0, LIGHT_W),
        ),
        EntityObservation(
            entity_id=ENTITY,
            at=T0 + STEP,
            was_on=False,
            before_w=rows(15.0, LIGHT_W),
            after_w=rows(0.0, 0.0),
        ),
    ]

    matches = matches_for(obs)

    by_ct = {m.ct_id: m for m in matches}
    assert direct in by_ct, f"the direct circuit must be a match, got {sorted(by_ct)}"
    assert shared in by_ct, f"the responding shared path must also be a match, got {sorted(by_ct)}"
    assert by_ct[direct].confidence > by_ct[shared].confidence
    assert matches[0].ct_id == direct


def test_no_response_yields_no_high_confidence_match() -> None:
    """A device whose toggles move no CT: no matches, or only matches with confidence < 0.5."""
    obs = toggles(3, FIVE_CTS, responding_ct=None)
    for item in obs:
        assert dict(item.before_w) == dict(item.after_w)

    matches = matches_for(obs)

    for match in matches:
        assert match.confidence < 0.5, match
