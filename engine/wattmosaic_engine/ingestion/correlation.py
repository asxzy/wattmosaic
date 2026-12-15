"""Which switch owns which CT row?  (ADR-0024)

The problem this solves
-----------------------
A fixture behind a lighting circuit has no CT of its own.  It has a ``light``
entity whose on/off state and brightness are known, and the circuit has a CT
whose watts move when that light changes.  Attributing the watts to the fixture
requires knowing *which* row the fixture is on -- and nothing in the Home
Assistant registry records circuit membership.

Asking the user is always available and always preferred.  This module is the
alternative for the case where the user would rather not enumerate a hundred
dimmers: watch the history and let repeated, unambiguous co-movement decide.

What "clear evidence" means here -- and why every clause is strict
------------------------------------------------------------------
The standing rule is that a guess must never become an attribution.  So a
candidate is only produced when *all* of the following hold:

1. **The switch actually moved.**  A row whose watts wander while the entity sat
   still proves nothing about that entity.  Only transitions count as samples.
2. **The row actually moved.**  A flicker inside measurement noise is not a
   response; the step must exceed the row's own noise floor by a wide margin.
3. **The direction agrees.**  Turning on must raise the row and turning off must
   lower it.  A row that *falls* when the light comes on is a different load
   switching off nearby, not this fixture.
4. **It repeats.**  One coincidence is a coincidence.  At least
   :data:`MIN_CORROBORATIONS` independent on/off pairs must agree, so a single
   coincidence -- the postman opening the gate while the fridge cycles -- never
   creates a device.
5. **It is discriminating.**  A switch that always coincides with *every* row
   (a scene, a whole-house toggle, a row that follows occupancy) cannot single
   out a circuit.  When two or more rows respond equally, the evidence does not
   pick one and no candidate is emitted.
6. **Both directions agree.**  A load that draws 74 W when it turns on and 22 W
   when it turns off was measured against two different backgrounds; the OFF
   edge simply happened to coincide with other loads dropping.  Requiring
   ``min(on, off) / max(on, off)`` to clear
   :data:`MIN_ON_OFF_SYMMETRY` rejects that mixture.
7. **This row is the one that moved.**  Ten lights fired by one scene move
   several circuits at the same instant, and each of them then "correlates" with
   each light.  Dividing the winning row's step by the typical step on the
   *other* rows at the same instant separates that case -- where every circuit
   moves comparably and the ratio collapses to ≈1 -- from a fixture alone on its
   circuit, which scores in the hundreds.  :data:`MIN_SPECIFICITY_Z` is the
   measured midpoint of that gap.

When any clause fails the answer is "not established", which is reported as
``unknown`` rather than as the nearest guess.

This module is deliberately pure: it takes observations and returns candidates.
It never talks to Home Assistant, never reads a name, and never writes.
"""

from __future__ import annotations

import math
from bisect import bisect_left, bisect_right
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from wattmosaic_engine.contracts import MeasurementEndpoint

#: A row must move by at least this multiple of its own quiet-period noise to
#: count as having responded to a switch.
MIN_RESPONSE_SIGMAS = 6.0
#: ...and by at least this absolute amount, so a rock-steady row cannot turn a
#: 0.1 W flicker into a "response" just because its noise floor is tiny.
MIN_RESPONSE_W = 1.0
#: Independent on/off **pairs** that must agree before a candidate is emitted.
#: A pair is one physical toggle: its rising and falling edge are the same event,
#: so counting them separately would let a single cycle look like two
#: corroborations and defeat the whole guard.
MIN_CORROBORATIONS = 3
#: Fraction of *all* observed transitions of this entity that must agree with the
#: winning row.  Below this the switch is inconsistent and no candidate is made.
MIN_AGREEMENT = 0.8
#: How closely the ON step and the OFF step of one fixture must agree, as
#: ``min(on, off) / max(on, off)``.
#:
#: Measured by replaying **11 days of production recorder data** (409 candidate
#: entities, 32 branch rows, 19 191 transitions) through this function with the
#: gate disabled, so the population is every would-be candidate rather than the
#: survivors: the 9 candidates the other gates accept and this one also accepts
#: score **0.875 to 0.998** (vanity 0.948, upstairs pot 0.990, media pot 0.910),
#: while the 6 this gate withholds score **0.174 to 0.670** (stairs 0.174,
#: living room 0.324, HRV sockets 0.517/0.523, shower 0.588, office 0.670).
#: A fixture whose ON and OFF steps disagree by more than 30 % is measuring two
#: different events, not one load: typically the OFF edge coincides with other
#: loads dropping.  0.70 sits inside that measured gap (0.670 < 0.70 < 0.875)
#: and, being a *withholding* gate, errs toward silence.
#:
#: The cost of that conservatism is visible in the same replay: `office_main`
#: is a genuine fixture whose OFF edges are contaminated, and at 0.670 it is
#: withheld by a margin of 0.03.  That is the intended trade -- a wrong wattage
#: is worse than no wattage -- but it is a real recall loss, not a clean cut,
#: and the gate should not be described as if no true fixture ever falls below
#: it.
#:
#: The feasibility study's plateau estimator (median of a 20-120 s window either
#: side of the edge) reports higher values for the same pairs -- office 0.845,
#: vanity 0.989 -- because it averages out the very drop-off this gate is meant
#: to detect.  This module deliberately uses the immediate step, so its numbers
#: run lower and its refusals are more conservative than the study's.
MIN_ON_OFF_SYMMETRY = 0.70
#: How many times larger the winning row's step must be than the typical step of
#: every *other* row at the same transition, i.e. how specific the response is.
#:
#: Measured on the same 11-day replay: the candidates that pass every other gate
#: score **70 to 987** (upstairs pot 70, toilet pot 81, upper-office pot 175,
#: vanity 559, hallway pot 987) while a scene confound -- several rows moving
#: together -- collapses toward 1, because the target is no larger than its
#: neighbours.  20 is below the weakest measured survivor and roughly two orders
#: of magnitude above 1, so it separates "this row was the one that moved" from
#: "the whole scene moved" with headroom for a noisier house.
#:
#: This gate is *not* what withholds the scene lights: on real data they still
#: score in the hundreds, because the scene's rows are summed by the same CT and
#: the target step remains large.  They are caught by ambiguity and symmetry
#: instead.  The gate earns its place on cases where a *different* circuit moves
#: comparably at the same instant -- a shared neutral, or a second fixture on
#: another row switched by the same scene button.
MIN_SPECIFICITY_Z = 20.0
#: Floor for the specificity denominator, in watts.  The recorder prints to
#: 0.001 W, so anything below a microwatt is indistinguishable from "nothing
#: else moved".  Using a floor keeps ``z`` finite instead of dividing by zero
#: when a house has no other circuit with a reading at that instant.
_MIN_SPECIFICITY_DENOM_W = 1e-6
#: A row that responds to at least this share of an entity's transitions, when
#: another row responds too, is not discriminating.  Both are withheld.
AMBIGUITY_SHARE = 0.5
#: Two fixtures on one row that toggle within this many seconds of each other
#: are one physical event (a scene, a Zigbee group, a three-way switch), not two
#: independent loads.  Both are withheld: each would otherwise be credited the
#: *whole* step the other caused, which is the double-counting failure this
#: module exists to prevent.
#:
#: 5 s is chosen from the installation: fixtures driven by one scene switch
#: report within 2 s of each other (median 0.55 s), while fixtures that merely
#: share a circuit are separated by minutes.  A gap that wide cannot be bridged
#: by scheduling jitter, so the bound is not tuned to one household's latency.
CO_TOGGLE_S = 5.0
#: Share of two entities' transitions that must coincide before they are treated
#: as one event.  Below this they are independent fixtures that happen to share a
#: row, which is exactly the case this must keep working.
CO_TOGGLE_SHARE = 0.8
#: Samples older than this are ignored: circuit wiring changes and bulbs get
#: replaced, so a very old correlation is not evidence about today.
MAX_AGE_S = 60 * 60 * 24 * 14
#: Minimum separation between two transitions of one entity to be independent.
#: A HAP/Zigbee retry re-delivers the same state change within a couple of
#: seconds, and a flicker is one physical event split by report jitter, so
#: transitions closer together than this are **one measurement**.  Both the gate
#: path and the ranking path collapse them through
#: :func:`_independent_transitions`, which is the only definition of "one event"
#: in this module (design §8a R-2).
MIN_PAIR_GAP_S = 2.0

#: Ceiling on how far a row's reading may sit from a transition when the row's
#: own reporting cadence is slower than the default tolerance
#: (:func:`observations_from_history`).  A fixed window is a cliff at the
#: sensor's polling rate: at the default 30 s, a row that publishes every 60 s
#: -- a battery, a solar inverter, a cloud-polled meter -- can never have a
#: reading inside the window on both sides of a transition, so the simplest
#: one-device/one-CT install silently produces no observations at all.  The
#: tolerance therefore tracks the row's own cadence, capped here: past ten
#: minutes a reading is not evidence about *this* transition whatever the
#: channel's cadence claims.
MAX_PAIR_WINDOW_S = 600.0

#: Grid, in seconds, that a change-only row is hold-resampled onto before its
#: jitter is estimated (:func:`_hold_resampled_diffs`).  A recorder row publishes
#: only when its value changes, so its raw differences are load steps rather than
#: jitter; repeating the held value across a regular grid restores the flat
#: stretches the median needs.  60 s matches
#: :data:`~wattmosaic_engine.electrical.topology_history.LINK_GRID_S`, which
#: already solves this for the topology path.
HOLD_GRID_S = 60.0

#: Upper bound on the number of grid points the resampling may create, so a week
#: of history cannot allocate an unbounded list.
HOLD_GRID_MAX_POINTS = 2000

#: How many of its own sample intervals a row may sit from a transition and still
#: supply the **baseline** on the near side of it
#: (:func:`observations_from_history`).  The baseline is the last value in force,
#: so a change-only channel's reading stays valid across any silence -- but the
#: readings cannot distinguish "held steady and published nothing" from "was
#: offline for two hours", and the second must not have its stale value paired
#: with a fresh step as if a transition had been measured.  Scaling by the row's
#: own cadence separates the two: a channel that normally reports every 15 s and
#: then says nothing for 2 h is down, while a channel whose median gap *is* tens
#: of minutes is simply quiet.  The multiple is generous because a single missing
#: publication is normal, and :data:`MAX_PRIOR_GAP_S` bounds the result so a
#: very sparse row cannot license an arbitrarily old baseline.
PRIOR_GAP_MULTIPLE = 4.0

#: Ceiling on that near-side tolerance, in seconds.  Past an hour a branch
#: reading is not a baseline for a switch event, whatever the channel's cadence
#: claims; one hour already covers a change-only channel whose whole observed
#: history is a single on/off cycle.
MAX_PRIOR_GAP_S = 3600.0

#: How far from a transition, in seconds, a reading may still be pooled into the
#: plateau on that side of it (:func:`observations_from_history`).  The entity's
#: own state is constant between transitions, so its contribution is constant
#: and every nearby sample re-measures the same plateau; using only the nearest
#: one discards that.  The bound stops pooling from reaching across a *different*
#: device's change -- a confound two minutes away is not evidence about this
#: edge -- while allowing a handful of samples at a normal 15 s cadence.
POOL_WINDOW_S = 120.0

#: Most samples pooled per side of a transition.  Cost bound: a 15 s row across a
#: two-minute pool is nine samples, and past a few dozen the median has already
#: stopped moving.
POOL_MAX_SAMPLES = 16

#: Two readers whose measured steps agree to within this fraction of the step
#: are not telling the evidence apart -- but only up to the absolute cap below.
#: A parent reader and the child reader inside it see the same load, so they step
#: by the same watts; so do two monitors on one wire, which the reference install
#: measured disagreeing by 5.7-9.0 % (median, ``electrical/nesting_math.py``
#: :data:`DUPLICATE_REL_DIFF_MAX`).  The share is bounded by
#: :func:`tie_tolerance_w` because a *percentage* of a large step grows without
#: bound: at 2 kW a 20 % rule accepts a 400 W disagreement as "the same
#: movement", which is a real difference in load, not sensor error.
TIE_REL_TOL = 0.20
#: Absolute floor for the same comparison, in watts: at 1-2 W the relative
#: tolerance is below a CT's own resolution, and two rows that both moved 1.4 W
#: have not been shown to carry different loads.
TIE_TOL_W = 2.0
#: Absolute ceiling, in watts, on the tie/containment tolerance.  A CT and the
#: sub-meter on the same circuit disagree by a small *absolute* value, so above
#: a modest load the tolerance stops growing with the step.  The cap is a floor
#: for a bounded linear band: at a large step the tolerance is at least this
#: wide, and at most :data:`TIE_ABS_CAP_W` plus :data:`TIE_ABS_RATE` of the step.
TIE_ABS_CAP_W = 50.0
#: Small linear growth of the bounded tolerance band with the step, so a very
#: large step is not held to a fixed 50 W when its CT's own error is a little
#: wider.  1 % of the step keeps the tolerance in absolute watts: 70 W at 7 kW,
#: never 20 % (1400 W) of it.
TIE_ABS_RATE = 0.01


def tie_tolerance_w(level: float) -> float:
    """The absolute tolerance, in watts, for comparing two rows at ``level``.

    Agreeing rows are permitted to differ by a small amount: a CT and a
    sub-meter on the same circuit disagree by a few percent and a few watts, not
    a share of the load.  The formula is the one definition used by the tie test,
    the containment test and the level-ordering test::

        max(TIE_TOL_W,
            min(TIE_REL_TOL * level,
                max(TIE_ABS_CAP_W, TIE_ABS_RATE * level)))

    Below :data:`TIE_ABS_CAP_W` the relative share is bounded by the absolute
    cap, so a 2 kW step tolerates 50 W rather than 400 W; above it the band
    grows only at :data:`TIE_ABS_RATE`.  The :data:`TIE_TOL_W` floor keeps a
    couple of watts of CT resolution from separating rows that did not move.
    """
    magnitude = abs(float(level))
    bounded = max(TIE_ABS_CAP_W, TIE_ABS_RATE * magnitude)
    return max(TIE_TOL_W, min(TIE_REL_TOL * magnitude, bounded))


#: Share of transitions on which two readers' steps must agree before they are
#: reported as indistinguishable.  One contaminated transition should not break
#: a genuine containment tie, but a load that sits outside the child and moves
#: at most transitions is a real difference.
#:
#: The same share bounds the *containment* relation (design §8a R-5): one row
#: contains another only when the two answered essentially the same transitions,
#: because a row that answered a subset is weaker evidence rather than an
#: ancestor.  Sharing the constant is deliberate -- "the same set of transitions"
#: has one definition in this module, whether the steps are equal (a tie) or
#: strictly ordered (containment).
TIE_SHARE = 0.8

#: How credible a *contained* row's own step must be before it makes its
#: container ambiguous, measured with :func:`_aggregate_strength` (design §8a
#: R-6).
#:
#: Two readers whose steps are strictly ordered on every shared transition are
#: either a genuine hierarchy or two independent circuits switched by one scene.
#: What separates the two is not the size of the difference but whether the
#: smaller step is a *load at all*: a 15 W step on a 10 W-sigma row is noise
#: inside its container, not a second hypothesis, while a 20 W step the evidence
#: stands behind is a rival the reader has to choose between.
#:
#: The bar is the planner's own auto-place floor: "this row's step, on its own,
#: would be worth placing".  It is declared here rather than imported because
#: ``correlation`` must not depend on ``disaggregation`` (which imports this
#: module); ``test_e6_containment_ambiguity.py`` pins the two to the same value
#: so they cannot drift.
CONTAINMENT_RIVAL_FLOOR = 0.75

#: Lower bound on the per-reader sigma used by the confidence-ranked path, in
#: watts.  Load-bearing: ``row_noise_w`` is legitimately ``0.0`` (a noise-free or
#: quantised channel) and every score in :func:`_rank_matches` divides by sigma,
#: so the raw noise value must never be used as a divisor.
#:
#: This is a **numerical divisor guard only**.  It is not a significance
#: threshold: a load is judged against the pooled evidence for its own step, never
#: against an absolute multiple of this floor (design §8a R-1).
SIGMA_FLOOR_W = 0.5

#: How closely a measured running peak must match an edge step before the two
#: are read as stages of one fixture, as a fraction of the larger.  A staged
#: load's edges legitimately differ by an order of magnitude, so this is a
#: *match* test ("is this edge one of the stages the peak measured?"), not a
#: similarity threshold.  10 % absorbs the row's noise and the usual drift
#: between a stage's steady draw and the instant it is sampled, while staying
#: far below the gap between two real stages (300 W vs 3000 W is 90 %).
STAGE_AGREEMENT_TOLERANCE = 0.1

#: The symmetry value a match reports when a direction was never measured.
#: Neutral on purpose: an unmeasured edge is not a disagreement, and the score's
#: ``(0.6 + 0.4 * symmetry)`` term must not fall for an absence (design §8a S-1).
_NEUTRAL_SYMMETRY = 0.75

#: The sigma, in watts, that stands in for a reader whose jitter was never
#: estimated.  :func:`estimate_row_noise` returns ``None`` when a row has fewer
#: than three successive differences in the window -- the *common* case for a
#: change-only channel, and for any short history -- and treating that absence as
#: the :data:`SIGMA_FLOOR_W` divisor would read "we did not measure the noise" as
#: "this channel is almost noiseless".  A jittery row would then earn *more*
#: credit than the same row with a measured sigma (design §8a S-3).
#:
#: Absent is not zero (HB §18), so the stand-in must be conservative: it is a
#: bound on plausible branch-row jitter, not a measurement, and it is never
#: reported as one -- it only sets the divisor a *hypothesis* has to clear.  25 W
#: is above the noisiest row measured on the reference install (main-row jitter
#: 5-15 W) and below a plausible lighting load, so an unestimated channel has to
#: show more than ordinary sensor jitter before it earns confidence.
UNKNOWN_ROW_SIGMA_W = 25.0

#: Scale of the pooled step in sigmas at which the evidence term of the ranking
#: reaches ``1 - 1/e`` of its range, i.e. ``1 - exp(-(z / STRENGTH_SIGMAS) ** 2)``
#: for ``z = mean_step * sqrt(n) / sigma``.  A pooled 3 sigma step therefore
#: scores 0.63, 5 sigma 0.94 and 10 sigma ~1.  It is a shape parameter, not a
#: gate: nothing is accepted or rejected by it (design §8a R-1).
STRENGTH_SIGMAS = 3.0

#: Domains whose *state* proves runtime for a fixture.  A mode entity is never
#: evidence (ADR-0012).
#:
#: ``binary_sensor`` is admitted here for the runtime signs only -- a furnace
#: burner, a pump, a compressor -- and :func:`~wattmosaic_engine.entity_evidence.
#: is_power_indicating` is the filter that keeps presence sensors
#: (``motion``/``occupancy``/``opening``) out of discovery.  A home has more
#: motion sensors than lights, and every one of them co-moves with *something*.
CANDIDATE_DOMAINS = frozenset(
    {"light", "switch", "fan", "input_boolean", "binary_sensor"}
)
#: States that mean "off" and "on".  Anything else (``unavailable``,
#: ``unknown``, ``restored``) is not a transition and is skipped, because an
#: offline sensor says nothing about the load (ADR-0015).
OFF_STATES = frozenset({"off", "0", "closed"})
ON_STATES = frozenset({"on", "open"})


@dataclass(slots=True, frozen=True)
class EntityObservation:
    """One state change of a candidate entity, with the row values around it."""

    entity_id: str
    at: datetime
    was_on: bool
    #: Row watts immediately before the change, by ct_id.
    before_w: Mapping[str, float]
    #: Row watts immediately after the change, by ct_id.
    after_w: Mapping[str, float]
    #: Dimmer output as a fraction of full scale *after* the change, when the
    #: entity reports one.  ``None`` means "not reported" -- never a guess, and
    #: never treated as full brightness.  A light that is merely ``on`` with no
    #: brightness attribute is not the same evidence as one at 40 %.
    level: float | None = None
    #: Output level *before* the change.  Needed to read a turn-off as "the
    #: fixture was drawing its watts at this level", which is the only way an
    #: off transition contributes a dimming point.
    previous_level: float | None = None
    #: Largest draw measured on any row while the entity was **on**, in watts,
    #: by ct_id.  This is the peak operating stage of a device that changes its
    #: own draw while its HA state stays put -- a hot tub's heater, a furnace's
    #: burner, a compressor.  ``None`` means the interval between this transition
    #: and the next was never measured, which is absence, not zero (HB §18).
    #:
    #: It is deliberately *not* the step across the edge: an edge samples
    #: whichever stage the device happened to be in at that second, so a heater
    #: that was idling when the switch closed reads as the idle draw.  The peak
    #: of the whole ON interval is the draw such a device actually sustains.
    on_interval_peak_w: Mapping[str, float] | None = None


def _is_dimmable(curve: Sequence[tuple[float, float]]) -> bool:
    """True only when the measured curve describes a *shape*, not one level.

    Two or more measured ``(level, watts)`` points means the fixture was seen at
    more than one output, so the curve can say what it draws at each of them.  A
    single point is one measurement of one level, which is not a dimming shape,
    and a plain on/off switch reports no level at all and therefore no point.
    """
    return len(curve) >= 2


def _dimmable_full_output(
    curve: Sequence[tuple[float, float]],
) -> float | None:
    """The draw at *full* output when ``curve`` measured a shape, else ``None``.

    This is the one definition of "a dimmable match", shared by the gate path
    (:attr:`CtCandidate`) and the ranked path (:attr:`SwitchMatch`) so the two
    cannot drift: at least two measured ``(level, watts)`` points means the
    fixture was seen at more than one output, and the largest measured draw is
    the one at full output.  One point is one level, not a shape -- reporting
    full output from it would invent a wattage nobody observed.

    A dimmer's curve already describes every other level, so collapsing it to a
    median would report a value the fixture never actually held and make
    ``on_w`` wrong at 100 %.
    """
    if not _is_dimmable(curve):
        return None
    return max(watts for _, watts in curve)


@dataclass(slots=True, frozen=True)
class CtCandidate:
    """A switch the history says sits on one CT row."""

    entity_id: str
    ct_id: str
    #: Independent on/off pairs that agreed.
    corroborations: int
    #: Share of this entity's usable transitions that the row explained.
    agreement: float
    #: Median absolute step seen on the row when this entity turned on.
    typical_on_w: float
    #: Median absolute step seen when it turned off.
    typical_off_w: float
    #: ``min(on, off) / max(on, off)``: how closely the two directions agree.
    #: ``1.0`` is a load that draws the same either way; near ``0`` one of the
    #: two edges measured something else.  Defaults to ``0.0`` -- "not measured"
    #: -- so a hand-built candidate never claims a symmetry it never measured.
    symmetry: float = 0.0
    #: How many times larger the winning row's step was than the typical step of
    #: every other row at the same instant.  ``~1`` means several circuits moved
    #: together (a scene); a large value means this row was the one that moved.
    specificity_z: float = 0.0
    #: Why the candidate was accepted -- shown to the user, never inferred from.
    evidence: tuple[str, ...] = field(default_factory=tuple)
    #: Measured ``(level_fraction, watts)`` points, ascending, when the entity is
    #: a dimmer and the history contained brightness.  Empty means "no dimming
    #: evidence", which is not the same as "not a dimmer".
    dimming_curve: tuple[tuple[float, float], ...] = field(default_factory=tuple)
    #: Largest draw measured on this row while the entity was **on**, above the
    #: row's pre-ON baseline, in watts.  ``None`` means no ON interval was
    #: measured.  The peak operating stage of a device that varies its own draw
    #: while its state stands still (design §2.5).
    running_peak_w: float | None = None

    @property
    def typical_w(self) -> float:
        """Best single estimate of what this fixture draws.

        Three cases, in the same order and with the same sources as
        :attr:`SwitchMatch.typical_w`, so the gate path and the ranked path
        cannot drift:

        1. **A dimmer** reports the draw at *full* output: the curve already
           describes every other level, so collapsing it to a median would
           report a value the fixture never actually held and make ``on_w``
           wrong at 100 %.
        2. **A staged load** reports its running peak.  Its two edges sample
           whichever stage each one happened to catch -- a tub's idle draw
           rising and its heater falling -- so ``min(on, off)`` would name its
           standby draw as its headline.
        3. **A single-stage switch** reports the *smaller* of the two
           directions: turning off is the cleaner measurement (no inrush, no
           warm-up), so when they disagree the lower value is the more
           conservative claim about the load.
        """
        full_output = _dimmable_full_output(self.dimming_curve)
        if full_output is not None:
            return full_output
        if self.running_peak_w is not None and self.running_peak_w > 0.0:
            return float(self.running_peak_w)
        values = [v for v in (self.typical_on_w, self.typical_off_w) if v > 0.0]
        return min(values) if values else 0.0

    @property
    def is_dimmable(self) -> bool:
        """True only when measured output varied with a measured level."""
        return _is_dimmable(self.dimming_curve)


@dataclass(slots=True, frozen=True)
class SwitchMatch:
    """One plausible switch-to-reader pairing, scored rather than gated.

    Every component is in ``[0, 1]`` except ``typical_w`` (watts, ``>= 0``).
    ``confidence`` is a ranking score, not a probability: thin evidence yields a
    low value instead of silence, and repeated agreeing transitions raise it.
    """

    entity_id: str
    ct_id: str
    confidence: float
    #: Share of the transitions on which this reader **had a reading** that it
    #: answered in the expected direction.  The denominator is the transitions
    #: where the reader was measured, not every transition of the entity: a
    #: change-only channel is absent from the observations it never saw, and
    #: charging it for that would score reporting cadence as evidence
    #: (design §8a S-1).  Thin evidence is carried by ``corroboration`` instead.
    response_rate: float
    #: ``right / (right + wrong)``: responses in the expected direction.
    agreement: float
    #: The load as measured, in watts -- the number a consumer reports as this
    #: fixture's draw.  For an ordinary switch that is the median
    #: expected-direction step, uncensored by any per-sample threshold, so a 25 W
    #: load on a 10 W row is reported as 25 W rather than as the 34 W a
    #: noise-floor survivor set averages (design §8a R-1).  For a **dimmable**
    #: match (``len(dimming_curve) >= 2``) it is the draw at *full* output, the
    #: same rule :attr:`CtCandidate.typical_w` applies: the curve already
    #: describes every other level, so reporting the median of the sampled levels
    #: would name a value the fixture never held and under-count every
    #: full-output hour.  It is a *reported* wattage, never a ranking input.
    typical_w: float
    #: How far the *pooled* step stands above the reader's noise:
    #: ``1 - exp(-(z / STRENGTH_SIGMAS) ** 2)`` for ``z = mean_step * sqrt(n) /
    #: sigma``.  Aggregate, so repeating a small step on a noisy row raises the
    #: score instead of merely confirming a per-sample pass/fail.
    strength: float
    #: How much of this row's step nothing beneath it explains: ``1`` for a row
    #: that contains no other reader, lower when it strictly contains one (the
    #: extra watts belong to a load the contained row does not carry).  Not the
    #: size of the step: being larger than a peer is evidence of an ancestor, not
    #: of a specific load (design §8a R-5).
    specificity: float
    #: ON vs OFF step agreement; ``0.75`` (neutral) when only one direction was seen.
    symmetry: float
    #: Saturating count of responding transitions.
    corroboration: float
    #: Transitions on which this reader had a finite reading before and after,
    #: i.e. the denominator behind ``response_rate``.  ``0`` only for a
    #: hand-built match, which is why it defaults rather than being required.
    measured_transitions: int = 0
    #: Readers this one cannot be told apart from, on this entity's transitions.
    #: Empty means "no rival moved the same way", which is the ordinary case.
    #:
    #: A non-empty tuple is the honest answer for a parent reader and the child
    #: reader inside it: with one load on the child, both rows move by exactly
    #: the same watts, and one event cannot say which of the two the load is on.
    #: It is a *tie*, not a penalty: the scores may differ (a main row jitters
    #: more, so it scores lower on ``strength``), and that difference is
    #: measurement quality, not location.  A consumer must read
    #: :attr:`identifiable` before placing this match; place nothing when it is
    #: ``False`` (design §8a R-3, DEC-10, DEC-19).
    #:
    #: ``identifiability`` is the one component a tie may not claim, and it is
    #: the one the contract uses for "which reader is this on".  ``None`` is
    #: absent, never a fabricated 1.0 (HB §18, DEC-19).
    tied_with: tuple[str, ...] = ()
    #: Readers whose steps this one *strictly contains* on the same transitions:
    #: on every transition both answered, this row moved by more.  The empty
    #: tuple is the ordinary case -- "no reader beneath this one was observed".
    #:
    #: It is a *containment relation*, not a penalty flag: the extra watts belong
    #: to whatever the contained row does not carry, so this row is an ancestor
    #: of a real circuit rather than the circuit itself (design §8a R-5).  The
    #: score already reflects it -- ``specificity`` is discounted by the share of
    #: this row's step that the largest contained rival explains -- and the
    #: marker is carried so a consumer can say *why* a row ranked where it did
    #: instead of re-deriving the relation from the raw watts.
    #:
    #: **Measured is not established.**  Watts alone cannot tell a parent circuit
    #: from two independent circuits switched by one scene: the larger row
    #: "contains" the smaller on every shared transition in both cases (design §8a
    #: R-6).  So this tuple records what the history *measured*, and
    #: :attr:`containment_open` records whether the relation is an uncorroborated
    #: pair of credible rows.  A consumer must not place on either member of an
    #: open relation; ``plan_placements`` refuses it naming both rows.
    contained_readers: tuple[str, ...] = ()
    #: Readers that strictly contain this one -- the same measured relation seen
    #: from the other end.  Empty is the ordinary case.
    #:
    #: It exists because the *direction* matters to the consumer: the top-ranked
    #: row is normally the smaller, more specific one, and the fact that exposes
    #: its ambiguity is that something else stepped by more on every transition.
    #: ``contained_readers`` alone would say that about no row in the pair.  Like
    #: its mirror it is a measurement, not a verdict; read
    #: :attr:`containment_open` (design §8a R-6).
    contained_by: tuple[str, ...] = ()
    #: Measured ``(level_fraction, watts)`` points, ascending, when the entity is
    #: a dimmer and the history contained brightness.  Empty means "no dimming
    #: evidence", which is not the same as "not a dimmer": a plain on/off switch
    #: reports no level at all, so it has no curve and its ``typical_w`` stays the
    #: measured step.
    #:
    #: The curve is what makes ``typical_w`` a *reported* wattage rather than a
    #: ranking input: with two or more points the fixture was seen at more than
    #: one output, so its full-output draw is measured and is what a consumer
    #: should report.  Nothing in the score reads this field, which is why adding
    #: it cannot move a ranking (design §8a R-1).
    dimming_curve: tuple[tuple[float, float], ...] = ()
    #: Largest draw measured on this row while the fixture was **on**, in watts,
    #: or ``None`` when no ON interval was measured.  This is the operating peak
    #: of a device that varies its own draw while its state stands still -- a
    #: hot tub's heater, a furnace's burner, a compressor (design §2.5).
    #:
    #: Used to report such a device at what it draws while working, never at the
    #: stage an edge happened to catch.  A single-stage switch has a peak equal
    #: to its one level, so nothing moves for it.  Nothing in the score reads
    #: this field.
    running_peak_w: float | None = None
    #: True when at least one of this row's containment relations is
    #: **uncorroborated**: watts alone cannot tell a real hierarchy from two
    #: independent circuits switched by one scene (design §8a R-6).
    #:
    #: Two filters decide it, and both have to hold for the relation to be open.
    #: First, no **chain** corroborates it: three or more readers in a consistent
    #: strict order is the shape a hierarchy produces by summing loads, and a
    #: two-circuit scene cannot.  Second, the contained row has to be a **rival**:
    #: a step the evidence does not stand behind is noise inside its container, not
    #: a second hypothesis.  A bare pair of *credible* rows is therefore open, and
    #: both ends are non-identifiable: the larger may be the parent of the smaller,
    #: or the two may be unrelated loads on one switch, and the history does not
    #: say which.  Marking it is the honest answer; picking either row is a guess
    #: (HB §18, DEC-19).
    containment_open: bool = False

    @property
    def identifiable(self) -> bool:
        """True when the history separates this reader from its rivals.

        This is the consumer's gate, and it is deliberately a property rather
        than another score: identifiability is not a matter of degree here.  Two
        different measurements make it ``False``, for two different reasons, and
        both are "the load could be on one of these rows and the evidence does
        not say which":

        * a **tie** (:attr:`tied_with`) -- the rows moved by the same watts, so
          one event cannot say which carries the load (design §8a R-3);
        * an **open containment** (:attr:`containment_open`) -- the rows moved by
          *different* watts, and from watts alone that is either a real
          hierarchy or two independent circuits switched by one scene (design §8a
          R-6).

        Writing any single row from either set is the double count or the wrong
        circuit this repository forbids (CLAUDE.md invariants, HB §18).
        """
        return not self.tied_with and not self.containment_open

    @property
    def is_container(self) -> bool:
        """True when this row's step strictly contains another row's throughout.

        That is the measured signature of an ancestor: on the same transitions,
        this row moved by more than a reader beneath it, every time.

        It is a *measurement*, not a verdict.  The same signature is what two
        independent circuits on one scene produce, so ``is_container`` alone must
        not decide an attribution: read :attr:`containment_open` and
        :attr:`identifiable` before placing (design §8a R-5, R-6).
        """
        return bool(self.contained_readers)

    def __post_init__(self) -> None:
        """Report the draw a consumer should use as this fixture's wattage.

        Two rules, in this order, and both only ever *replace* ``typical_w``:

        1. **A dimmable fixture** reports the draw at *full* output.  When a
           curve of two or more measured points was attached, the fixture was
           seen at more than one output and the largest point *is* the draw at
           full output (:func:`_dimmable_full_output`, the same rule
           :attr:`CtCandidate.typical_w` applies, so the two paths cannot drift).
        2. **A staged fixture** reports its running peak.  When the ON interval
           was measured, the largest draw seen while the entity was on is what
           the device sustains; the median across edges samples whichever stage
           each edge happened to catch (design §2.5).

        A dimmer takes precedence: its curve *is* its level mapping, and the
        peak of a partially dimmed session is not a full-output claim.

        ``confidence`` and every component behind it stay exactly as measured,
        because the wattage is reported, not ranked.
        """
        full_output = _dimmable_full_output(self.dimming_curve)
        if full_output is not None:
            object.__setattr__(self, "typical_w", full_output)
            return
        if self.running_peak_w is not None and self.running_peak_w > 0.0:
            object.__setattr__(self, "typical_w", float(self.running_peak_w))


@dataclass(slots=True, frozen=True)
class CorrelationReport:
    """What the history established, and what it deliberately did not."""

    candidates: tuple[CtCandidate, ...] = field(default_factory=tuple)
    #: Entity ids that moved but could not be placed, with the reason.
    unresolved: Mapping[str, str] = field(default_factory=dict)
    #: Observations discarded before analysis, by reason.
    skipped: Mapping[str, int] = field(default_factory=dict)
    #: Confidence-ranked pairings, sorted by descending ``confidence``.  Unlike
    #: ``candidates`` these are not gated: a weak pairing is reported weakly.
    matches: tuple[SwitchMatch, ...] = field(default_factory=tuple)

    def by_ct(self) -> dict[str, list[CtCandidate]]:
        out: dict[str, list[CtCandidate]] = {}
        for candidate in self.candidates:
            out.setdefault(candidate.ct_id, []).append(candidate)
        return out


@dataclass(slots=True, frozen=True)
class ReaderDeclaration:
    """What one reader declares about itself, and nothing else.

    These are **declared constants**, not measurements: they come from a v3
    :class:`~wattmosaic_engine.contracts.MeasurementEndpoint` (and its config
    revision) and are never derived from a sample
    (``03-measurement-and-electrical-domain.md`` §10.2).  Publishing
    them together is the point -- a consumer that knows a reader's resolution
    and reliability can interpret its watts, and one that does not must not
    pretend to.

    A ``None`` field means the reader never declared that property.  It is
    reported as absent rather than filled with a default, because a default
    would be a claim nobody made: ``reliability`` is the one field with a
    contract default (``1.0``), and it is carried through verbatim.
    """

    ct_id: str
    #: Declared resolution in watts, or ``None`` when the reader declares none.
    resolution_w: float | None
    #: Declared reliability in ``(0, 1]``, or ``None`` when the reader declares
    #: none.  The contract default is ``1.0``; the value is carried verbatim and
    #: never clamped here, because clamping is a decision a consumer makes with
    #: the declaration in hand, not something to bake into the publication.
    reliability: float | None
    #: Declared expected sample interval in seconds, or ``None``.
    expected_interval_s: float | None
    #: Declared phase, carried so a consumer can group legs without re-reading
    #: the topology.  ``UNKNOWN`` is a real declaration, not an absence.
    phase: str
    #: Declared polarity; ``INVERTED`` means the reader's raw sign is reversed.
    polarity: str
    #: Whether the reader is currently enabled.  A disabled reader publishes no
    #: declaration at all (see :func:`publish_reader_declarations`), so this is
    #: always ``True`` for a returned object; it is carried so the record is
    #: self-describing and so a caller that pre-filters channels itself still
    #: sees the flag it filtered on.
    enabled: bool = True

    @property
    def is_declared(self) -> bool:
        """True when every one of the three declaration fields is present."""
        return (
            self.resolution_w is not None
            and self.reliability is not None
            and self.expected_interval_s is not None
        )

    def as_dict(self) -> dict[str, Any]:
        """JSON-ready form, with ``None`` preserved as ``None``.

        ``None`` is deliberately *not* dropped: an API consumer must be able to
        distinguish "this reader declares no resolution" from "this field was
        omitted by an older producer".
        """
        return {
            "ct_id": self.ct_id,
            "resolution_w": self.resolution_w,
            "reliability": self.reliability,
            "expected_interval_s": self.expected_interval_s,
            "phase": self.phase,
            "polarity": self.polarity,
            "enabled": self.enabled,
        }


def publish_reader_declarations(endpoints: Iterable[MeasurementEndpoint]) -> list[ReaderDeclaration]:
    """One :class:`ReaderDeclaration` per **enabled** v3 endpoint.

    Pure and read-only: it walks the canonical measurement endpoints (S13) and
    returns a value object per enabled endpoint, in the order supplied.  Order
    is deterministic because callers pass the repository's stable order; no
    sorting is imposed, so a consumer sees the configuration exactly as it was
    written.

    A disabled endpoint yields no declaration at all: a disabled reader is not
    part of the measurement system, so publishing it would present a reader the
    engine will not read.  Declared fields come from the endpoint's latest
    config revision; a missing field stays ``None`` (a *report* never invents
    one).
    """
    out: list[ReaderDeclaration] = []
    for endpoint in endpoints:
        if not endpoint.enabled:
            continue
        out.append(_declaration_from_endpoint(endpoint))
    return out


def _declaration_from_endpoint(endpoint: MeasurementEndpoint) -> ReaderDeclaration:
    """Project one v3 ``MeasurementEndpoint`` onto the declaration surface."""
    revision = endpoint.latest_revision
    return ReaderDeclaration(
        ct_id=endpoint.endpoint_id,
        resolution_w=getattr(revision, "resolution_w", None),
        # A v3 revision has no reliability field; absence stays None rather
        # than being invented (HB §18).
        reliability=None,
        expected_interval_s=getattr(revision, "expected_interval_s", None),
        phase=getattr(revision, "phase", "unknown") or "unknown",
        polarity=getattr(revision, "polarity", "normal") or "normal",
        enabled=bool(endpoint.enabled),
    )


def _as_utc(value: datetime | None) -> datetime | None:
    """A zoned datetime in UTC, or ``None`` when the value cannot be aged.

    ``None`` in means ``None`` out (an absent clock).  A **naive** datetime is
    rejected rather than assumed to be local time: ageing a transition against a
    zoned clock is a subtraction, and guessing the offset would silently shift
    evidence by hours (design §8a S-5).  An aware datetime is normalised to UTC
    so two spellings of the same instant are the same instant.
    """
    if value is None:
        return None
    if value.tzinfo is None or value.tzinfo.utcoffset(value) is None:
        return None
    return value.astimezone(UTC)


def _state_is_on(state: object) -> bool | None:
    text = str(state or "").strip().lower()
    if text in ON_STATES:
        return True
    if text in OFF_STATES:
        return False
    return None


def _dimming_curve(
    observations: Sequence[EntityObservation], ct_id: str
) -> tuple[tuple[float, float], ...]:
    """Measured ``(level, watts)`` points for one fixture on one row.

    Only the **off** transition contributes.  One cycle therefore yields exactly
    one point, which avoids counting the rising and falling edge of the same
    physical measurement as two corroborating samples.  Turning off is also the
    cleaner edge: no inrush and no warm-up, so the row delta is the fixture's
    steady draw at the level it had reached.

    A point is only produced when the level was genuinely reported.  A light
    that says ``on`` with no brightness attribute contributes nothing: assuming
    full output would invent a point from an absence of evidence and then
    misreport every partially dimmed hour.

    Points are merged by level (median of repeats), ascending.
    """
    by_level: dict[float, list[float]] = {}
    for observation in observations:
        if observation.was_on:
            # Rising edge: same cycle as the falling edge below.
            continue
        level = observation.previous_level
        if level is None or level <= 0.0:
            continue
        step = _step(observation.before_w, observation.after_w, ct_id)
        if step is None:
            continue
        by_level.setdefault(round(float(level), 4), []).append(abs(float(step)))
    return tuple(
        (level, _median(values)) for level, values in sorted(by_level.items())
    )


def _running_peak(
    observations: Sequence[EntityObservation], ct_id: str
) -> float | None:
    """Largest draw measured while the fixture was on, above its OFF baseline.

    A device that changes its own draw while its Home Assistant state stands
    still -- a hot tub heater, a furnace burner, a compressor -- is measured
    across its whole ON interval rather than across the single edge that
    happened to open it.  An edge samples whichever stage the device was in at
    that second, which for such a load is often the *idle* stage; the peak of
    the interval is what it actually sustains while running.

    The peak is a *contribution*, not a row total: the row also carries whatever
    else is on the circuit, so the value just before the ON transition is
    subtracted.  That baseline is the same one the edge step already uses, so a
    plain single-stage switch's peak equals its measured step exactly and
    nothing moves for it.

    ``None`` when no ON interval had both a measured peak and a measured
    baseline -- an interval nobody measured is absence, not a zero draw
    (HB §18).

    **A neighbour that switches on and stays on during the session is not
    separable here.**  The baseline is one instant, so a load that joins the
    circuit after the fixture turned on is included in the peak (measured: a
    1500 W neighbour joining a 3000 W session reports 4500 W).  Nothing in a
    single row says how much of that is the fixture, and subtracting an
    unmeasured share would be a guess.  The pair then trips the stage-agreement
    test instead -- the peak matches neither edge -- so the match keeps its
    plain symmetry and falls below the auto-place floor rather than being placed
    at a mixed number.  The refusal is the honest outcome; a second CT is the
    fix, not a constant.
    """
    peaks: list[float] = []
    for observation in observations:
        if not observation.was_on or observation.on_interval_peak_w is None:
            continue
        peak = observation.on_interval_peak_w.get(ct_id)
        baseline = observation.before_w.get(ct_id)
        if peak is None or baseline is None:
            continue
        peak_w = _finite_float(peak)
        baseline_w = _finite_float(baseline)
        if peak_w is None or baseline_w is None:
            continue
        contribution = peak_w - baseline_w
        if contribution > 0.0:
            peaks.append(contribution)
    return max(peaks) if peaks else None


def _independent_transitions(
    entity_observations: Sequence[EntityObservation],
) -> list[EntityObservation]:
    """Keep one transition per physical event.

    A HAP/Zigbee retry re-sends the same state change within a couple of seconds,
    and a flicker is one event split by report jitter.  A transition that lands
    within :data:`MIN_PAIR_GAP_S` of the one *before* it belongs to the same
    burst, so it is dropped.  Chaining on the immediately preceding transition --
    rather than on the last kept one -- is what makes a four-report burst
    spanning three seconds one event instead of two.

    This is the one definition of "one event" in this module: the gate path and
    the ranking path both call it, so they cannot drift apart.  Counting edges
    instead let a retry burst outrank the single cycle it reports (design §8a
    R-2).  The input must already be time-ordered within the entity, which
    :func:`correlate` guarantees by sorting on ``(entity_id, at)``.
    """
    independent: list[EntityObservation] = []
    previous: EntityObservation | None = None
    for observation in entity_observations:
        close = (
            previous is not None
            and (observation.at - previous.at).total_seconds() < MIN_PAIR_GAP_S
        )
        # ``previous`` always advances, so a chain of close reports stays one
        # event even when the chain spans more than ``MIN_PAIR_GAP_S`` in total.
        previous = observation
        if not close:
            independent.append(observation)
    return independent


def _tied_readers(
    answered: Mapping[str, Mapping[int, float]],
) -> dict[str, tuple[str, ...]]:
    """``ct_id -> the readers this one cannot be told apart from``.

    Two readers are indistinguishable when the history has no evidence that
    separates them: they answered the *same* transitions and moved by the *same*
    watts on them.  That is exactly the signature of a parent reader and the
    child reader inside it -- the parent equals the child plus everything else on
    the circuit, so when nothing else moves the two rows move identically and one
    event cannot say which one the load is on.

    Ties are read from the *evidence*, not from the score.  A parent row usually
    jitters more than a branch row, so the same physical step scores it lower on
    ``strength``; that difference is measurement quality, not location, and it
    must not turn an unidentifiable pair into a confident answer for whichever
    row happened to jitter less.

    The comparison is deliberately permissive in one direction only: it never
    invents a separation that the watts do not show (a difference beyond
    :func:`tie_tolerance_w` is a real difference -- the parent carried load the
    child did not), and it requires the two readers to have answered essentially
    the same set of transitions (:data:`TIE_SHARE`), so a child that answered a
    subset of the parent's transitions is *weaker* evidence, not a tie.
    """
    readers = sorted(answered)
    peers: dict[str, list[str]] = {ct_id: [] for ct_id in readers}
    for index, first in enumerate(readers):
        for second in readers[index + 1 :]:
            if not _same_movement(answered[first], answered[second]):
                continue
            peers[first].append(second)
            peers[second].append(first)
    return {ct_id: tuple(items) for ct_id, items in peers.items()}


def _same_movement(left: Mapping[int, float], right: Mapping[int, float]) -> bool:
    """True when two readers' measured steps agree, transition by transition.

    Agreement is ``|a - b| <= tie_tolerance_w(max(a, b))``: relative for a real
    load, absolute for a couple of watts where the relative share is below a CT's
    own resolution, and bounded in absolute watts for a large step.  The share of
    agreeing transitions is measured against the *larger* of the two answered
    sets, so answering a subset of the other's transitions counts against a tie
    rather than for it.
    """
    if not left or not right:
        return False
    shared = set(left) & set(right)
    if not shared:
        return False
    agreeing = 0
    for index in shared:
        first, second = abs(left[index]), abs(right[index])
        larger = max(first, second)
        if larger - min(first, second) <= tie_tolerance_w(larger):
            agreeing += 1
    return agreeing / max(len(left), len(right)) >= TIE_SHARE


def _shared_transition_share(left: Mapping[int, float], right: Mapping[int, float]) -> float:
    """Share of the two readers' answered transitions that both of them answered.

    Measured against the *larger* set, so a reader that saw only part of the
    history is weaker evidence rather than a candidate ancestor.  :data:`TIE_SHARE`
    is the bar: "the same transitions" has one definition in this module, and a
    tie (equal steps) and containment (strictly ordered steps) both rest on it.
    """
    if not left or not right:
        return 0.0
    shared = set(left) & set(right)
    if not shared:
        return 0.0
    return len(shared) / max(len(left), len(right))


def _strictly_greater(left: Mapping[int, float], right: Mapping[int, float]) -> bool:
    """True when ``left`` moved by more than ``right`` on **every** shared transition.

    "More" has to clear the same tolerance a tie respects (:func:`tie_tolerance_w`):
    a difference of a couple of watts, or inside the bounded absolute band, is
    measurement disagreement rather than a load that one row carries and the other
    does not.  A row that is only *sometimes* larger is an independent load
    sharing an edge, not a container, and is left to the strength term
    (design §8a R-5).  The tolerance is read from ``abs(left)`` -- the candidate
    container's own step -- so the argument order is significant.
    """
    shared = set(left) & set(right)
    if not shared:
        return False
    for index in shared:
        larger, smaller = abs(left[index]), abs(right[index])
        if larger - smaller <= tie_tolerance_w(larger):
            return False
    return True


def _contained_readers(
    answered: Mapping[str, Mapping[int, float]],
) -> dict[str, tuple[str, ...]]:
    """``ct_id -> the readers whose steps it strictly contains``.

    This is the *containment* relation: a parent CT carrying a child CT plus a
    sibling steps by more than the child on every transition, while both
    answered the same events.  The extra watts are a load the child does not
    carry, so the parent is an ancestor of a real circuit rather than the
    circuit itself (design §8a R-5, the strict form of the R-3 tie).

    Nothing here reads topology -- ``correlate`` has only watts and timestamps --
    so the relation is *measured*, never declared.  It is deliberately one-way:
    only the larger row contains the smaller, never the reverse, which is what
    keeps the relation from flattening genuinely unequal readers.
    """
    readers = sorted(answered)
    out: dict[str, tuple[str, ...]] = {}
    for outer in readers:
        beneath = [
            inner
            for inner in readers
            if inner != outer
            and _shared_transition_share(answered[outer], answered[inner]) >= TIE_SHARE
            and _strictly_greater(answered[outer], answered[inner])
        ]
        out[outer] = tuple(beneath)
    return out


def _transposes_to(
    contained: Mapping[str, Sequence[str]],
) -> dict[str, tuple[str, ...]]:
    """Invert the containment relation: ``ct_id -> the readers that contain it``.

    The relation is directed, so a consumer looking at the *top-ranked* row (the
    smaller, more specific one) cannot see from ``contained_readers`` alone that
    something else stepped by more on every transition.  This mirror gives each
    row the rivals that contain it, and the two tuples are always consistent by
    construction (design §8a R-6).
    """
    out: dict[str, list[str]] = {outer: [] for outer in contained}
    for outer, inners in contained.items():
        for inner in inners:
            out.setdefault(inner, []).append(outer)
    return {ct_id: tuple(sorted(items)) for ct_id, items in out.items()}


def _has_chain(contained: Mapping[str, Sequence[str]]) -> bool:
    """True when the relation contains a directed path of length two.

    A path ``A > B > C`` means three readers stepped in a consistent, strictly
    ordered chain: the shape a real hierarchy (``main`` > subpanel > branch)
    produces by summing loads, and the shape a scene cannot produce, because a
    scene is circuits moving *together* rather than nested.  A bare pair is a
    path of length one -- a parent/child pair and two scene-mates are
    indistinguishable at that length (design §8a R-6).
    """
    return any(contained.get(inner) for inners in contained.values() for inner in inners)


def _containment_open(
    contained: Mapping[str, Sequence[str]],
    answered: Mapping[str, Mapping[int, float]],
    credibility: Mapping[str, float],
) -> dict[str, bool]:
    """``ct_id -> whether its containment relations are uncorroborated``.

    Watts and timestamps cannot tell a real hierarchy from two independent
    branch circuits switched by one scene: in both, the larger row steps by more
    than the smaller on every shared transition.  Task D's ``specificity`` reads
    that as "a container" and so always prefers the smaller row of a pair --
    right for a hierarchy, wrong for a scene (design §8a R-6).

    Two filters narrow the relation to the cases the evidence genuinely cannot
    decide, and nothing here reads roles, entity ids or sizes:

    * **a chain corroborates.**  ``main`` > subpanel > branch is three or more
      readers in a consistent strict order -- the shape summing loads produces,
      which a two-circuit scene cannot.  A relation inside a component with such
      a path is a real hierarchy and stays identified;
    * **the contained row has to be a rival.**  A step that the evidence does not
      stand behind (``credibility`` below :data:`CONTAINMENT_RIVAL_FLOOR`) is
      noise inside the container, not a second hypothesis: nothing is ambiguous
      about a container that also happens to jitter.  Only a contained step that
      would be worth placing on its own makes the pair undecidable.

    What survives both is total lock-step containment of two credible rows, and
    both ends are then *open*: the larger may be a parent or a scene-mate, and
    the smaller may be a child or a scene-mate.  Marking it is the honest answer;
    picking either row is a guess (HB §18, DEC-19).
    """
    contains = _transposes_to(contained)
    # Connected components of the undirected relation.  A chain anywhere in a
    # component corroborates every relation in it: the readers are demonstrably
    # nested, not merely co-moving.
    parent: dict[str, str] = {ct_id: ct_id for ct_id in answered}

    def _find(node: str) -> str:
        root = node
        while parent[root] != root:
            root = parent[root]
        while parent[node] != root:
            parent[node], node = root, parent[node]
        return root

    def _union(left: str, right: str) -> None:
        root_left, root_right = _find(left), _find(right)
        if root_left != root_right:
            parent[root_right] = root_left

    for outer, inners in contained.items():
        for inner in inners:
            _union(outer, inner)
    members: dict[str, list[str]] = {}
    for ct_id in answered:
        members.setdefault(_find(ct_id), []).append(ct_id)
    corroborated: dict[str, bool] = {}
    for root, group in members.items():
        chain = _has_chain(
            {
                outer: [inner for inner in contained.get(outer, ()) if _find(inner) == root]
                for outer in group
            }
        )
        for ct_id in group:
            corroborated[ct_id] = chain
    out: dict[str, bool] = {}
    for ct_id in answered:
        open_relation = False
        # An outgoing edge (this row contains a rival) is open when the row it
        # contains is itself credible and no chain corroborates the relation.
        for inner in contained.get(ct_id, ()):
            if not corroborated[ct_id] and (
                credibility.get(inner, 0.0) >= CONTAINMENT_RIVAL_FLOOR
            ):
                open_relation = True
                break
        # The same test from the other end: something contains this row, that row
        # is credible, and no chain corroborates the relation.
        if (
            not open_relation
            and contains.get(ct_id)
            and not corroborated[ct_id]
            and credibility.get(ct_id, 0.0) >= CONTAINMENT_RIVAL_FLOOR
        ):
            open_relation = True
        out[ct_id] = open_relation
    return out


def _containment_specificity(
    typical_w: float,
    contained: Sequence[str],
    answered: Mapping[str, Mapping[int, float]],
    credibility: Mapping[str, float],
) -> float:
    """How much of this row's step a row beneath it does **not** explain.

    ``specificity`` answers "is this row the circuit the fixture is on, or the
    container around it?".  The only evidence that separates the two from watts
    alone is that a container moved by more than the row beneath it: the extra
    watts belong to something the smaller row does not carry.

    The score is therefore the *unexplained* share of this row's own step,
    ``1 - explained / own``.  ``explained`` is the contained row's step weighted
    by :func:`_aggregate_strength` -- how sure the pooled evidence is that the
    contained step is a real load rather than jitter.  A contained step that sits
    inside its own noise explains only the fraction of itself the evidence
    supports, so a coincidence between an unrelated flicker and this row's step
    does not turn this row into a "container" (design §8a R-5).

    A row that contains nothing is fully specific (``1.0``) -- and, crucially, a
    row that is itself *contained* by a bigger one is **not** penalised for the
    bigger row's extra watts, because those are not this row's.  That asymmetry is
    the fix: the old ``1 - other_median / typical`` penalised the smaller row by
    the larger one's step, so exactly-right child rows scored ``0.0`` and their
    containers scored high (design §8a R-5).

    ``contained`` is the reader's :func:`_contained_readers` entry, so only a
    rival the row *strictly* contains can lower the term.  When several are
    contained, the largest credible one sets the floor on what is already
    explained.
    """
    if typical_w <= 0.0:
        return 0.0
    if not contained:
        return 1.0
    explained = max(
        _median(list(answered[inner].values())) * credibility.get(inner, 0.0)
        for inner in contained
    )
    return max(0.0, 1.0 - explained / typical_w)


def _count_pairs(
    agreed_rows: Sequence[tuple[bool, set[str]]], ct_id: str
) -> int:
    """Independent on/off **pairs** in which this row agreed.

    One toggle is one corroboration, not two.  Counting the rising and falling
    edge separately would let a single switch cycle satisfy the corroboration
    minimum on its own, which is exactly the single-coincidence failure the
    threshold exists to prevent.  A pair counts when at least one of its two
    transitions was explained by this row.

    The pairing is positional within an entity (transitions alternate on, off,
    on, off), so a cycle whose second half was lost still contributes its first.
    """
    pairs = 0
    index = 0
    while index < len(agreed_rows):
        was_on, agreed = agreed_rows[index]
        partner: set[str] = set()
        if index + 1 < len(agreed_rows) and agreed_rows[index + 1][0] != was_on:
            partner = agreed_rows[index + 1][1]
            index += 2
        else:
            index += 1
        if ct_id in agreed or ct_id in partner:
            pairs += 1
    return pairs


def _median(values: Sequence[float]) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    mid = len(ordered) // 2
    if len(ordered) % 2:
        return ordered[mid]
    return (ordered[mid - 1] + ordered[mid]) / 2.0


def _on_off_symmetry(typical_on_w: float, typical_off_w: float) -> float:
    """How closely one fixture's ON and OFF steps agree, in ``[0, 1]``.

    ``1.0`` means the row rose and fell by the same amount, which is what a real
    load does.  A value near zero means the two edges measured different things
    -- almost always that the OFF edge coincided with other loads dropping, so
    the number attributed to this fixture would be a mixture.

    Zero or negative input yields ``0.0`` rather than a divide-by-zero or a
    negative ratio: neither direction was measured, so nothing is claimed.  The
    caller treats that as a failed gate, which is the conservative reading.

    ``None`` for either direction means it was not measured, which is a
    different statement from "it disagreed": the caller then keeps its neutral
    value instead of penalising the fixture for an absence.

    A **staged** load is the one case where disagreement is expected rather than
    suspicious.  A hot tub that idles when switched on and is heating when
    switched off steps by its idle draw on the way up and its heater on the way
    down, so its two edges legitimately differ by an order of magnitude.  When
    the measured running peak agrees with whichever edge it matches, the
    fixture's OFF edge measured *a* stage and the disagreement is the stage
    schedule, not a confound (:func:`_stage_consistent_symmetry`).
    """
    if typical_on_w is None or typical_off_w is None:
        return _NEUTRAL_SYMMETRY
    if typical_on_w <= 0.0 or typical_off_w <= 0.0:
        return 0.0
    smaller = min(typical_on_w, typical_off_w)
    larger = max(typical_on_w, typical_off_w)
    if larger <= 0.0:
        return 0.0
    return smaller / larger


def _stage_consistent_symmetry(
    on_w: float | None,
    off_w: float | None,
    running_peak_w: float | None,
    *,
    tolerance: float = STAGE_AGREEMENT_TOLERANCE,
) -> float:
    """Symmetry for a fixture whose ON and OFF edges are different stages.

    The plain test (:func:`_on_off_symmetry`) asks whether the two edges measured
    the same wattage, because for a single-stage load a disagreement means one
    edge met a confound.  A **staged** load breaks that premise honestly: a tub
    that idles when switched on steps by its idle draw rising and its heater
    falling.

    The evidence that separates the two cases is the running peak.  When the peak
    agrees with *either* edge, both edges are stages of the one fixture and the
    fixture is as symmetric as it is possible to be -- so the term is ``1.0``,
    which is what a single-stage load with matching edges also scores.  When the
    peak agrees with neither, the edges are measuring something else and the
    plain ratio stands unchanged.

    ``running_peak_w is None`` means no ON interval was ever measured, so there
    is no stage evidence and the plain test decides.
    """
    if on_w is None or off_w is None:
        return _NEUTRAL_SYMMETRY
    plain = _on_off_symmetry(on_w, off_w)
    if running_peak_w is None or running_peak_w <= 0.0:
        return plain
    for edge in (on_w, off_w):
        if edge > 0.0 and abs(edge - running_peak_w) <= tolerance * max(
            edge, running_peak_w
        ):
            return 1.0
    return plain


def _specificity_z(
    target_steps: Sequence[float],
    other_steps: Sequence[float],
    *,
    row_noise_w: float | None = None,
) -> float:
    """How many times larger the winning row's step is than any other row's.

    This is the guard against a response that is not *this* circuit: when several
    rows move together, every one of them looks correlated with every fixture.
    Dividing the target step by the typical step of the other rows collapses that
    case toward 1 -- the target is no bigger than its neighbours -- while a
    fixture genuinely alone on its circuit scores in the hundreds.

    On production data a *scene* often still scores high, because the scene's
    loads are summed by one CT and the target step stays large; those are
    withheld by the ambiguity and symmetry gates instead.  What this gate catches
    is the case those gates cannot see: a *different* circuit moving comparably
    at the same instant (a shared neutral, or a second fixture on another row
    switched by the same button), where the ratio really does fall to ≈1.

    ``row_noise_w`` is the winning row's own quiet jitter and is used as the
    denominator floor.  It matters when no other row has a reading at the
    transition (a house with one CT, or channels that publish only on change):
    dividing by zero would either raise or report infinity, and neither is a
    measurement.  The tiny absolute floor after it does the same for a row whose
    noise was never estimated.
    """
    if not target_steps:
        return 0.0
    target = _median(target_steps)
    denominator = max(
        _median(other_steps),
        0.0 if row_noise_w is None else float(max(row_noise_w, 0.0)),
        _MIN_SPECIFICITY_DENOM_W,
    )
    return target / denominator


def _finite_float(value: object) -> float | None:
    """``value`` as a finite float, or ``None`` when it is not a measurement.

    A recorder row can carry ``nan``/``inf`` after a bridge restart.  Every
    comparison involving ``nan`` is false, so letting one through *passes* a
    direction test it never answered and poisons whatever median it lands in.
    ``bool`` is rejected explicitly: ``True`` is a state, not 0.0/1.0 W (design
    §8a S-4).
    """
    if isinstance(value, bool):
        return None
    try:
        number = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _step(before: Mapping[str, float], after: Mapping[str, float], ct_id: str) -> float | None:
    """The change on one row, or ``None`` when either side is missing.

    A missing reading is not a zero step: an unavailable row says nothing, and
    treating it as "no change" would let a candidate be rejected for a gap it
    did not cause.

    A **non-finite** reading (``nan``, ``inf``) is a missing reading for exactly
    the same reason.  A bridge that restarts can publish one, and letting it
    through is not harmless: every comparison against ``nan`` is false, so a
    ``nan`` step would *pass* a direction test it never answered and then poison
    the median it was folded into (design §8a S-4).
    """
    if ct_id not in before or ct_id not in after:
        return None
    prior = _finite_float(before[ct_id])
    later = _finite_float(after[ct_id])
    if prior is None or later is None:
        return None
    delta = later - prior
    return delta if math.isfinite(delta) else None


def estimate_row_noise(
    row_readings: Mapping[str, Sequence[tuple[datetime, float]]],
) -> dict[str, float | None]:
    """Robust per-row jitter, in watts.

    Measured from the median absolute *successive difference* of the raw series.
    A load step is a single large difference among many small ones, so the median
    ignores it; a median absolute deviation of the values themselves would not,
    because a lamp that is on half the time makes the "typical" value sit between
    the on and off levels and inflates the estimate to the size of the load.

    A row with fewer than three successive differences has *insufficient data*
    to estimate noise on the raw series.  Rather than reporting ``None`` at once,
    a **change-only** row needs the same treatment applied differently.  HA's
    recorder writes a row only when a value changes, so a quiet CT yields two or
    three rows whose every difference *is* a real load step.  On the raw series
    that leaves too few differences to estimate anything -- and the two there are
    60 W, the load itself, not jitter.  Returning ``None`` there is not wrong in
    principle, but it drops the *simplest installation there is* onto the
    conservative unknown-jitter path (:data:`UNKNOWN_ROW_SIGMA_W`) and a clean
    60 W toggle then misses the auto-place floor.  So when the raw series has too
    few differences, the row is hold-resampled onto a fixed grid first: a
    change-only channel repeats its value across the grid, so the flat stretches
    are the majority of differences and the median recovers the jitter.  This is
    the same method :func:`~wattmosaic_engine.electrical.topology_history.
    _grid_sigmas` already uses for exactly this reason, reimplemented in pure
    Python so ingestion keeps its no-numpy dependency.

    A row with too few rows *even after* hold-resampling still reports ``None``
    (unknown), never ``0.0`` -- which would falsely claim a noiseless channel
    (HB §18 / AT-17).
    """
    out: dict[str, float | None] = {}
    for ct_id, readings in row_readings.items():
        ordered = sorted(readings, key=lambda item: item[0])
        # A bridge restart publishes ``nan``/``inf`` (observed on the reference
        # install).  A non-finite value is not a measurement, so it is dropped
        # rather than folded into a median that would propagate it into every
        # downstream score (design §8a S-4).  Dropping one sample can only make
        # the estimate *less* certain, and a row left with too few differences
        # reports ``None`` below.
        stamps: list[datetime] = []
        values: list[float] = []
        for stamp, raw in ordered:
            value = _finite_float(raw)
            if value is None:
                continue
            stamps.append(stamp)
            values.append(value)
        diffs = [abs(b - a) for a, b in zip(values, values[1:], strict=False)]
        if len(diffs) >= 3:
            out[ct_id] = _noise_from_diffs(diffs)
            continue
        held = _hold_resampled_diffs(stamps, values)
        out[ct_id] = _noise_from_diffs(held) if len(held) >= 3 else None
    return out


def _noise_from_diffs(diffs: Sequence[float]) -> float:
    """Normal-consistent sigma of one *sample* from absolute successive differences.

    ``1.4826 * median(|diff|)`` is the scale of the median absolute deviation of
    the values, not of their differences: the difference of two independent
    samples of variance ``sigma^2`` has variance ``2 * sigma^2``, hence the
    ``sqrt(2)``.  Without it the estimate is 41 % high (measured: a 2 W channel
    reads 2.8 W), which charges every load against a noise floor larger than the
    one observed and pushes a small but clean step under the auto-place floor.
    :func:`~wattmosaic_engine.electrical.topology_history._grid_sigmas` divides
    by ``sqrt(2)`` for the same reason; the two must agree, because they describe
    the same quantity for the same reader.
    """
    return 1.4826 * _median(diffs) / math.sqrt(2.0)


def _hold_resampled_diffs(
    stamps: Sequence[datetime], values: Sequence[float]
) -> list[float]:
    """Successive differences of ``values`` held onto a regular grid.

    A change-only channel publishes only when its reading changes, so its raw
    differences are all load steps.  Holding the last known value across a fixed
    grid turns the silence into repeated samples: the flat stretches dominate, and
    the median absolute difference is the channel's jitter again rather than the
    size of its loads.

    The grid is a fixed :data:`HOLD_GRID_S`, capped at
    :data:`HOLD_GRID_MAX_POINTS` so a week of history cannot allocate an
    unbounded list.  It must be fixed rather than the row's own median gap: that
    gap is the *signal* cadence (here 20 minutes), which would leave two or three
    grid points and therefore too few differences to estimate anything -- the
    very case this exists to rescue.
    """
    if len(values) < 2:
        return []
    span = (stamps[-1] - stamps[0]).total_seconds()
    if span <= 0.0:
        return []
    step = max(HOLD_GRID_S, span / HOLD_GRID_MAX_POINTS)
    count = int(span // step) + 1
    if count < 4:
        return []
    held: list[float] = []
    cursor = 0
    # ``+ 1`` so the final held value is included: a grid that stops just short
    # of the last stamp would drop the final flat stretch.
    for index in range(count + 1):
        instant = stamps[0] + timedelta(seconds=index * step)
        while cursor + 1 < len(stamps) and stamps[cursor + 1] <= instant:
            cursor += 1
        held.append(values[cursor])
    return [abs(b - a) for a, b in zip(held, held[1:], strict=False)]


def correlate(
    observations: Iterable[EntityObservation],
    *,
    now: datetime | None = None,
    row_noise_w: Mapping[str, float | None] | None = None,
    candidate_domains: Iterable[str] = CANDIDATE_DOMAINS,
    max_age_s: float = MAX_AGE_S,
    min_corroborations: int = MIN_CORROBORATIONS,
    min_agreement: float = MIN_AGREEMENT,
    min_response_w: float = MIN_RESPONSE_W,
    min_response_sigmas: float = MIN_RESPONSE_SIGMAS,
    min_on_off_symmetry: float = MIN_ON_OFF_SYMMETRY,
    min_specificity_z: float = MIN_SPECIFICITY_Z,
) -> CorrelationReport:
    """Return the CT rows the history places each switch on.

    Pure: no I/O, no registry, no names.  Everything is decided from co-movement.

    ``row_noise_w`` is the per-row jitter (see :func:`estimate_row_noise`).  It is
    supplied rather than derived from the observations because the observations
    are *selected* around transitions and therefore not a fair sample of the
    row's quiet behaviour.

    ``min_on_off_symmetry`` and ``min_specificity_z`` are the two gates measured
    from production history (see their module constants): the first requires the
    ON and OFF steps of a fixture to agree, the second requires its row to have
    moved far more than any other row at the same instant.  Defaults are the
    measured values; passing ``0.0`` disables a gate, which is useful for
    diagnosing *why* a candidate was withheld but is not a production setting.

    Input hygiene (design §8a S-4/S-5).  The engine's own path is clean, so these
    are guarantees for every other caller, and none of them is silent:

    * an observation stamped with a **naive** ``at`` is skipped and counted in
      ``skipped["naive_timestamp"]``, because it cannot be aged against ``now``
      and a ``TypeError`` is a crash rather than a skip.  A naive ``now`` is the
      opposite case -- it is a clock reading, not evidence -- and is read as UTC;
    * a non-finite ``row_noise_w`` entry raises :class:`ValueError` (see
      :func:`_row_sigma`); a NaN sigma makes every comparison false and would
      silently score the row ``0.0`` while ``inf`` would delete it;
    * a negative ``row_noise_w`` entry is read as **unknown** rather than clipped
      to the divisor floor: noise is a magnitude, and a negative value is a
      caller bug that must not be interpreted as a quiet channel;
    * ``row_noise_w=None`` (no mapping at all) and an explicit ``None`` value
      both mean *unknown*, never "noiseless" (HB §18);
    * a non-finite CT reading is a missing reading, not a step (see
      :func:`_step`).
    """
    domains = {str(d).lower() for d in candidate_domains}
    kept: list[EntityObservation] = []
    skipped: dict[str, int] = {
        "too_old": 0,
        "external_state": 0,
        "missing_rows": 0,
        "naive_timestamp": 0,
    }

    reference = now
    if reference is not None and (
        reference.tzinfo is None or reference.tzinfo.utcoffset(reference) is None
    ):
        # ``now`` is a clock reading supplied by the caller, not evidence: an
        # unzoned one means UTC (the engine's own clock is always aware).
        reference = reference.replace(tzinfo=UTC)
    horizon = max_age_s
    for observation in observations:
        at = _as_utc(observation.at)
        if at is None:
            # Unzoned against a zoned clock: refuse rather than guess which
            # offset the caller meant.
            skipped["naive_timestamp"] += 1
            continue
        if reference is not None and (reference - at).total_seconds() > horizon:
            skipped["too_old"] += 1
            continue
        entity_domain = observation.entity_id.split(".", 1)[0].lower()
        if entity_domain not in domains:
            skipped["external_state"] += 1
            continue
        if not observation.before_w or not observation.after_w:
            skipped["missing_rows"] += 1
            continue
        kept.append(observation)

    if not kept:
        return CorrelationReport(skipped=skipped)

    kept.sort(key=lambda obs: (obs.entity_id, obs.at))
    noise = dict(row_noise_w or {})
    # Validate up front, not per reader: a non-finite sigma is a caller bug and
    # must fail the call, not one quietly-broken match (design §8a S-4).
    for value in noise.values():
        if value is not None:
            _row_sigma(value)

    by_entity: dict[str, list[EntityObservation]] = {}
    for observation in kept:
        by_entity.setdefault(observation.entity_id, []).append(observation)

    candidates: list[CtCandidate] = []
    unresolved: dict[str, str] = {}

    for entity_id, entity_observations in sorted(by_entity.items()):
        # Independent pairs only: two transitions within MIN_PAIR_GAP_S are one
        # event split in two by a burst of state reports.  The ranking path
        # shares this helper, so "one event" means the same thing in both.
        independent = _independent_transitions(entity_observations)

        if not independent:
            unresolved[entity_id] = "no_independent_transitions"
            continue

        # Per-row: which transitions it explained, split by direction.  Also
        # remembers, per transition, whether that transition agreed, so the
        # *pairs* below can be counted without re-deriving the decision.
        on_steps: dict[str, list[float]] = {}
        off_steps: dict[str, list[float]] = {}
        explained: dict[str, int] = {}
        agreed_rows: list[tuple[bool, set[str]]] = []
        #: Absolute step of every measured row at each transition, agreeing or
        #: not.  Kept so the specificity gate can compare the winning row against
        #: what the *other* circuits did at the very same instants.  A row that
        #: moved but did not pass the response threshold still counts as
        #: movement: it is the confound the gate is looking for.
        steps_at: list[dict[str, float]] = []
        for observation in independent:
            row_ids = set(observation.before_w) & set(observation.after_w)
            agreed: set[str] = set()
            measured: dict[str, float] = {}
            for ct_id in row_ids:
                delta = _step(observation.before_w, observation.after_w, ct_id)
                if delta is None:
                    continue
                measured[ct_id] = abs(delta)
                # An unestimated sigma contributes nothing to this gate: it is
                # unknown (``None``), not zero noise, but the absolute
                # ``min_response_w`` floor still applies, so the gate falls back
                # to "did the row move by at least that much".  Fabricating a
                # sigma here would silently withhold every candidate on a
                # change-only row; the *aggregate* significance test, which is
                # where an unknown sigma must be treated conservatively, lives in
                # :func:`_rank_matches`.
                sigma = noise.get(ct_id)
                threshold = max(min_response_w, min_response_sigmas * (sigma or 0.0))
                # Turning on must raise the row; turning off must lower it.
                expected_sign = 1.0 if observation.was_on else -1.0
                if delta * expected_sign < threshold:
                    continue
                explained[ct_id] = explained.get(ct_id, 0) + 1
                agreed.add(ct_id)
                target = on_steps if observation.was_on else off_steps
                target.setdefault(ct_id, []).append(abs(delta))
            agreed_rows.append((observation.was_on, agreed))
            steps_at.append(measured)

        if not explained:
            unresolved[entity_id] = "no_row_responded"
            continue

        best = max(explained.values())
        winners = [ct for ct, count in explained.items() if count == best]

        if len(winners) > 1:
            # Two rows moved by the same amount, the same number of times.  There
            # is no basis to prefer one, so state that rather than picking.
            unresolved[entity_id] = "ambiguous_rows"
            continue

        ct_id = winners[0]
        share = best / len(independent)
        corroborations = _count_pairs(agreed_rows, ct_id)
        if corroborations < min_corroborations:
            unresolved[entity_id] = "too_few_corroborations"
            continue
        if share < min_agreement:
            unresolved[entity_id] = "inconsistent_with_row"
            continue
        # Discriminating: if another row also responded on most transitions the
        # switch cannot single this circuit out.
        competing = [
            ct for ct, count in explained.items() if ct != ct_id and count / len(independent) >= AMBIGUITY_SHARE
        ]
        if competing:
            unresolved[entity_id] = "not_discriminating"
            continue

        typical_on_w = _median(on_steps.get(ct_id, []))
        typical_off_w = _median(off_steps.get(ct_id, []))
        # A fixture whose two directions disagree is measuring a confound, not a
        # load: its OFF edge coincided with other loads dropping.  The gate needs
        # *both* directions to have been observed, because an unmeasured
        # direction is not a disagreement -- a 48 h window can legitimately hold
        # only rising edges -- and this gate withholds on evidence, never on its
        # absence.  ``symmetry`` stays 0.0 in that case, which the candidate
        # reports as "not measured".
        symmetric_directions = typical_on_w > 0.0 and typical_off_w > 0.0
        running_peak = _running_peak(independent, ct_id)
        # Same rule as the ranked path: a staged load's two edges legitimately
        # measure different stages, and the running peak is the evidence that
        # says so.  Sharing the helper is what stops the gate refusing a fixture
        # the ranked path places (design §2.5).  An unmeasured direction still
        # reports ``0.0`` -- "not measured" -- which the gate already reads as a
        # reason not to compare, never as a disagreement.
        symmetry = (
            _stage_consistent_symmetry(typical_on_w, typical_off_w, running_peak)
            if symmetric_directions
            else 0.0
        )
        if symmetric_directions and symmetry < min_on_off_symmetry:
            unresolved[entity_id] = "asymmetric_response"
            continue

        # Specificity: at the transitions this row explained, how big was this
        # row's step compared with what every *other* row did at the same
        # instant?  A scene moves several rows by comparable amounts and scores
        # near 1; a fixture alone on its circuit scores in the hundreds.
        target_steps: list[float] = []
        other_steps: list[float] = []
        for index in range(len(independent)):
            if ct_id not in agreed_rows[index][1]:
                continue
            measured = steps_at[index]
            if ct_id in measured:
                target_steps.append(measured[ct_id])
            other_steps.extend(value for other, value in measured.items() if other != ct_id)
        # An unestimated noise is None (unknown), not zero: the specificity floor
        # then falls back to its tiny absolute floor rather than a fabricated 0 W.
        specificity_z = _specificity_z(
            target_steps, other_steps, row_noise_w=noise.get(ct_id)
        )
        if specificity_z < min_specificity_z:
            unresolved[entity_id] = "not_specific"
            continue

        candidates.append(
            CtCandidate(
                entity_id=entity_id,
                ct_id=ct_id,
                corroborations=corroborations,
                agreement=share,
                typical_on_w=typical_on_w,
                typical_off_w=typical_off_w,
                symmetry=symmetry,
                specificity_z=specificity_z,
                evidence=(
                    f"{best} of {len(independent)} independent transitions agreed",
                    f"row moved in the expected direction {share:.0%} of the time",
                    f"no other row responded on {AMBIGUITY_SHARE:.0%} or more",
                    f"on/off symmetry {symmetry:.2f}",
                    f"row moved {specificity_z:.0f}x more than any other circuit",
                ),
                dimming_curve=_dimming_curve(independent, ct_id),
                running_peak_w=running_peak,
            )
        )

    return CorrelationReport(
        candidates=_withhold_co_toggling(candidates, by_entity, unresolved),
        unresolved=unresolved,
        skipped=skipped,
        matches=_rank_matches(by_entity, noise),
    )


def _row_sigma(noise_w: float | None) -> float:
    """The divisor a reader's steps are judged against, in watts.

    Three cases, in order of how much they claim:

    * a finite, non-negative estimate is a measurement and is used as given,
      floored at :data:`SIGMA_FLOOR_W` so a zero value can never be a divisor;
    * a *negative* estimate is not a measurement at all -- noise is a magnitude --
      so it is read as unknown, not clipped to the floor;
    * an absent estimate (or an explicit ``None`` from
      :func:`estimate_row_noise`) is unknown, and unknown is
      :data:`UNKNOWN_ROW_SIGMA_W` (conservative), never the floor (design §8a
      S-3, HB §18).

    A non-finite estimate is a caller bug and raises :class:`ValueError` rather
    than being absorbed by a ``max()``: ``max(nan, 0.5)`` is ``nan``, which makes
    every comparison false and silently zeroes the row (design §8a S-4).
    """
    if noise_w is None:
        return UNKNOWN_ROW_SIGMA_W
    try:
        sigma = float(noise_w)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"row noise must be a number or None, got {noise_w!r}") from exc
    if not math.isfinite(sigma):
        raise ValueError(f"row noise must be finite, got {noise_w!r}")
    if sigma < 0.0:
        return UNKNOWN_ROW_SIGMA_W
    return max(sigma, SIGMA_FLOOR_W)


def _aggregate_strength(steps: Sequence[float], sigma_w: float) -> float:
    """How sure the pooled step is that this reader responded, in ``[0, 1]``.

    This is the replacement for a per-sample floor.  A single sample has to clear
    an arbitrary multiple of sigma, which measures the *sensor*: a 25 W load on a
    10 W row sits exactly at 2.5 sigma, so it either vanishes or survives only
    where noise pushed it up -- and the surviving set is censored, so the wattage
    is biased high (design §8a R-1).

    Here the evidence is the *aggregate*: the standard error of the mean step is
    ``sigma / sqrt(n)``, so the pooled z-score is ``mean_step * sqrt(n) / sigma``
    and it grows with every agreeing transition.  Repeating one small event
    therefore raises confidence instead of merely re-confirming it.

    The mapping is ``1 - exp(-(z / STRENGTH_SIGMAS) ** 2)``: 0 at no step, 0.63
    at :data:`STRENGTH_SIGMAS`, ~1 for a step many sigmas above the noise.  It is
    saturating, so a huge load cannot make a weak axis irrelevant, and a step of
    zero is exactly zero evidence rather than a rejection.
    """
    if not steps:
        return 0.0
    mean_step = sum(steps) / len(steps)
    error = sigma_w / math.sqrt(len(steps))
    if error <= 0.0:
        # Only reachable with a non-finite sigma, which ``_row_sigma`` rejects.
        return 1.0 if mean_step > 0.0 else 0.0
    z = mean_step / error
    if z <= 0.0:
        return 0.0
    return 1.0 - math.exp(-((z / STRENGTH_SIGMAS) ** 2))


def _measured_steps(
    entity_observations: Sequence[EntityObservation],
    ct_id: str,
) -> tuple[list[float], int, int]:
    """Split one reader's observed steps into ``(expected, contrary, measured)``.

    ``expected`` holds the steps signed into the switch's direction, i.e. a
    positive value means the row moved the way the switch's own transition
    requires (up on ON, down on OFF).  ``contrary`` counts the transitions with a
    finite step in the *wrong* direction, which is real evidence and belongs in
    the agreement term.  ``measured`` is the number of transitions where the
    reader had a finite reading on both sides -- the honest denominator for
    ``response_rate`` (design §8a S-1).

    No threshold is applied to a single sample: a step is either in the expected
    direction or it is not, and how *big* it is becomes a pooled quantity in
    :func:`_aggregate_strength`.
    """
    expected: list[float] = []
    contrary = 0
    measured = 0
    for observation in entity_observations:
        delta = _step(observation.before_w, observation.after_w, ct_id)
        if delta is None:
            continue
        measured += 1
        signed = delta * (1.0 if observation.was_on else -1.0)
        if signed > 0.0:
            expected.append(signed)
        elif signed < 0.0:
            contrary += 1
    return expected, contrary, measured


def _rank_matches(
    by_entity: Mapping[str, Sequence[EntityObservation]],
    noise: Mapping[str, float | None],
) -> tuple[SwitchMatch, ...]:
    """Score every (entity, reader) pairing that responded at least once.

    This is the ranking path: no accept/reject gates, only a product of soft
    factors.  Each factor carries a half-offset so one weak axis lowers a row
    that is strong elsewhere instead of zeroing it.

    The response test is *aggregate*, never per sample: the median step says what
    the load draws, and the pooled z-score of the mean step says how sure the
    history is (design §8a R-1).  ``response_rate`` divides by the transitions
    the reader was actually measured on, so a change-only channel is not charged
    for the readings it never took (S-1); ``corroboration`` carries the
    sample-size penalty.  An unestimated sigma is conservative, not the divisor
    floor (S-3).

    Independence comes from :func:`_independent_transitions` -- the *same*
    helper the gate path uses, so a retry burst is one event in both -- and
    ``corroboration`` counts physical on/off **pairs** via :func:`_count_pairs`,
    exactly as the gate path does (design §8a R-2).

    Readers that moved identically on the same transitions are reported as a tie
    (:attr:`SwitchMatch.tied_with`) rather than separated by the sort key.  The
    evidence, not the score, decides that: a nested parent row scores lower than
    its child only because it jitters more (design §8a R-3).

    Readers that moved *differently* but on the same transitions are a
    containment relation, and it is measured before anything is scored
    (:func:`_contained_readers`).  ``specificity`` then credits only the part of
    a row's step that no smaller row beneath it explains, so a container is
    never rewarded for being larger and the smaller row is never punished for
    its parent's extra watts (design §8a R-5).
    """
    matches: list[SwitchMatch] = []
    for entity_id, entity_observations in by_entity.items():
        if not entity_observations:
            continue
        # One transition per physical event: a retry burst and a flicker are one
        # measurement, not four and not three.  Shared with the gate path.
        independent = _independent_transitions(entity_observations)
        if not independent:
            continue
        readers = sorted(
            {
                ct_id
                for observation in independent
                for ct_id in set(observation.before_w) & set(observation.after_w)
            }
        )
        #: ``ct_id -> {transition index: absolute step}`` for the steps that moved
        #: in the switch's own direction.  Two rows carrying the same load show
        #: the same matrix, which is what the tie marker is read from; a row that
        #: moved *more* on those same entries is what containment is read from.
        answered: dict[str, dict[int, float]] = {}
        #: Per-reader evidence, gathered before any score exists: the containment
        #: relation is a property of the readers as a set, so no score can be
        #: computed while it is still being discovered.
        measured_rows: dict[str, _ReaderEvidence] = {}
        for ct_id in readers:
            expected, contrary, measured = _measured_steps(independent, ct_id)
            if measured == 0 or not expected:
                # Never measured, or never once in the expected direction: there
                # is no hypothesis to rank.  A zero-step reader lands here too,
                # which keeps a device that draws nothing silent.
                continue
            steps: dict[int, float] = {}
            on_side: list[float] = []
            off_side: list[float] = []
            for index, observation in enumerate(independent):
                delta = _step(observation.before_w, observation.after_w, ct_id)
                if delta is None:
                    continue
                if delta * (1.0 if observation.was_on else -1.0) <= 0.0:
                    continue
                (on_side if observation.was_on else off_side).append(abs(delta))
                steps[index] = abs(delta)
            answered[ct_id] = steps
            measured_rows[ct_id] = _ReaderEvidence(
                expected=expected,
                contrary=contrary,
                measured=measured,
                sigma=_row_sigma(noise.get(ct_id)),
                on_side=on_side,
                off_side=off_side,
            )
        contained = _contained_readers(answered)
        ties = _tied_readers(answered) if len(answered) > 1 else {}
        #: ``ct_id -> how sure the pooled evidence is that its step is a load``.
        #: Read before the relation is judged, because *whether* a containment is
        #: ambiguous depends on it: a contained step the evidence does not stand
        #: behind is noise inside its container, not a rival (design §8a R-6, the
        #: independence case).  It also discounts what a contained row can
        #: *explain* of its container's step: a step inside its own noise explains
        #: little, so an unrelated flicker cannot make a row look like an ancestor.
        credibility = {
            ct_id: _aggregate_strength(item.expected, item.sigma)
            for ct_id, item in measured_rows.items()
        }
        #: ``ct_id -> whether its containment relation is an uncorroborated pair``.
        #: Measured once for the whole set, like the relation itself: whether the
        #: evidence supports a hierarchy is a property of the readers, not of one
        #: row's score (design §8a R-6).
        containment_open = _containment_open(contained, answered, credibility)
        contains = _transposes_to(contained)

        entity_matches: list[SwitchMatch] = []
        for ct_id, evidence in measured_rows.items():
            right = len(evidence.expected)
            response_rate = right / evidence.measured
            agreement = right / (right + evidence.contrary)
            typical_w = _median(evidence.expected)
            strength = _aggregate_strength(evidence.expected, evidence.sigma)
            specificity = _containment_specificity(
                typical_w, contained[ct_id], answered, credibility
            )
            #: ``None`` when that direction was never measured: absence, not a
            #: zero step, and not "the two disagreed" either (HB §18).
            on_w = abs(_median(evidence.on_side)) if evidence.on_side else None
            off_w = abs(_median(evidence.off_side)) if evidence.off_side else None
            running_peak = _running_peak(independent, ct_id)
            symmetry = _stage_consistent_symmetry(on_w, off_w, running_peak)
            # An unmeasured direction is *absence*, not a disagreement (HB §18;
            # the comment on ``_NEUTRAL_SYMMETRY`` says exactly that).  It is
            # reported as the neutral value, but it must not cost the score:
            # with the ``0.6 + 0.4 * symmetry`` term applied to the neutral 0.75,
            # one clean ON edge could never exceed 0.751 -- one thousandth above
            # the auto-place floor.  The simplest install then turned on a hair
            # under the floor and was refused, and any dispersion at all (a 9 W
            # bulb on a 2 W reader) pushed conclusive evidence under it.  Absence
            # of an OFF edge is not evidence against the step that was measured.
            symmetry_measured = on_w is not None and off_w is not None
            # Physical pairs, not edges: one cycle is one corroboration (R-2).
            # The scale is one *pair*, so a single independent toggle is already
            # substantial evidence and three cycles saturate -- what matters is
            # that a burst of reports adds nothing.
            agreed_rows = [
                (observation.was_on, {ct_id} if index in answered[ct_id] else set())
                for index, observation in enumerate(independent)
            ]
            pairs = _count_pairs(agreed_rows, ct_id)
            corroboration = 1.0 - math.exp(-pairs)
            confidence = (
                math.sqrt(response_rate)
                * math.sqrt(strength)
                * (0.5 + 0.5 * agreement)
                * (0.5 + 0.5 * specificity)
                * (0.6 + 0.4 * (symmetry if symmetry_measured else 1.0))
                * (0.55 + 0.45 * corroboration)
            )
            entity_matches.append(
                SwitchMatch(
                    entity_id=entity_id,
                    ct_id=ct_id,
                    confidence=min(1.0, max(0.0, confidence)),
                    response_rate=response_rate,
                    agreement=agreement,
                    typical_w=typical_w,
                    strength=strength,
                    specificity=specificity,
                    symmetry=symmetry,
                    corroboration=corroboration,
                    measured_transitions=evidence.measured,
                    tied_with=ties.get(ct_id, ()),
                    contained_readers=contained[ct_id],
                    contained_by=contains.get(ct_id, ()),
                    containment_open=containment_open.get(ct_id, False),
                    dimming_curve=_dimming_curve(independent, ct_id),
                    running_peak_w=_running_peak(independent, ct_id),
                )
            )
        matches.extend(entity_matches)
    matches.sort(key=lambda m: (-m.confidence, m.entity_id, m.ct_id))
    return tuple(matches)


@dataclass(slots=True, frozen=True)
class _ReaderEvidence:
    """One reader's measured response to one entity, before it is scored.

    Gathered in a first pass so the containment relation between readers can be
    measured as a property of the *set* rather than inferred while each row is
    scored in isolation (design §8a R-5).
    """

    #: Steps in the switch's own direction, signed positive, one per transition.
    expected: list[float]
    #: Transitions with a finite step in the *wrong* direction.
    contrary: int
    #: Transitions with a finite reading on both sides -- the honest denominator.
    measured: int
    #: The divisor this reader's steps are judged against, in watts.
    sigma: float
    #: Steps on the ON and OFF transitions separately, for the symmetry term.
    on_side: list[float]
    off_side: list[float]


def _withhold_co_toggling(
    candidates: list[CtCandidate],
    by_entity: Mapping[str, list[EntityObservation]],
    unresolved: dict[str, str],
) -> tuple[CtCandidate, ...]:
    """Drop fixtures on one row that toggle together, because one step paid twice.

    The per-entity guards above ask whether *this entity* singles out a row.  They
    never ask the converse: whether *another entity* claims the same row from the
    same physical event.  Two fixtures on one circuit driven by one scene (a
    double-gang switch, a Zigbee group, two lights on one motion rule) each see
    the row rise by the sum of both, so each independently "explains" the whole
    step and each is credited the whole step.  Summed, the row is counted twice
    and the error is not visible in any single candidate.

    The discriminator is timing, not wattage: two loads that genuinely share a
    circuit switch at unrelated instants, while one scene fires every member
    within a couple of seconds.  So two candidates on the same row are withheld
    only when at least :data:`CO_TOGGLE_SHARE` of one's transitions coincide with
    one of the other's within :data:`CO_TOGGLE_S`.

    Withholding both is deliberate.  Picking one would be a guess about which
    fixture the step belongs to, and this module does not guess.  The pair stays
    reportable as ``unresolved`` so the user can declare the wiring by hand.
    """
    if len(candidates) < 2:
        return tuple(candidates)

    def instants(entity_id: str) -> list[datetime]:
        out: list[datetime] = []
        previous: bool | None = None
        for observation in sorted(by_entity.get(entity_id) or [], key=lambda o: o.at):
            is_on = observation.was_on
            if previous is not None and is_on != previous:
                out.append(observation.at)
            previous = is_on
        return out

    by_row: dict[str, list[CtCandidate]] = {}
    for candidate in candidates:
        by_row.setdefault(candidate.ct_id, []).append(candidate)

    withheld: set[str] = set()
    for ct_id, group in by_row.items():
        if len(group) < 2:
            continue
        times = {c.entity_id: instants(c.entity_id) for c in group}
        for index, first in enumerate(group):
            for second in group[index + 1 :]:
                a = times.get(first.entity_id) or []
                b = times.get(second.entity_id) or []
                if not a or not b:
                    continue
                # Each entity's own share of transitions that have a partner in
                # the other list, then the larger of the two.  Dividing a count
                # taken from one list by the length of the other would be
                # meaningless, and a scene that fires only a subset must still
                # trip the guard when that subset is all of the quieter side.
                def matched(source: list[datetime], target: list[datetime]) -> float:
                    if not source:
                        return 0.0
                    hits = sum(
                        1
                        for at in source
                        if any(
                            abs((at - other).total_seconds()) <= CO_TOGGLE_S
                            for other in target
                        )
                    )
                    return hits / len(source)

                share = max(matched(a, b), matched(b, a))
                if share < CO_TOGGLE_SHARE:
                    continue
                for entity_id in (first.entity_id, second.entity_id):
                    withheld.add(entity_id)
                    unresolved[entity_id] = (
                        f"co_toggles_with_another_fixture_on_{ct_id}"
                    )

    if not withheld:
        return tuple(candidates)
    return tuple(c for c in candidates if c.entity_id not in withheld)


def _peak_during(
    readings: Sequence[tuple[datetime, float]],
    stamps: Sequence[datetime],
    start: datetime,
    end: datetime,
) -> float | None:
    """Largest finite row value in ``[start, end)``, or ``None`` if unmeasured.

    Half-open on the right so a reading stamped exactly at the OFF transition --
    the value *after* the device stopped -- does not count, while one stamped at
    the ON transition, which is the stage the device moved into, does.
    ``None`` when no reading lands in the window: an interval nobody measured is
    absence, never a zero draw (HB §18).
    """
    if not readings or end <= start:
        return None
    first = bisect_left(stamps, start)
    last = bisect_left(stamps, end)
    finite = [
        value
        for value in (_finite_float(item[1]) for item in readings[first:last])
        if value is not None
    ]
    if not finite:
        return None
    return max(finite)


def _interval_peaks(
    ordered_rows: Mapping[str, Sequence[tuple[datetime, float]]],
    row_stamps: Mapping[str, Sequence[datetime]],
    start: datetime,
    end: datetime | None,
) -> Mapping[str, float] | None:
    """Per-row largest draw measured while an entity was on, ``None`` if never.

    ``end`` is the instant the session closed.  ``None`` means the history ended
    with the device still on, so the interval was never measured to its end and
    no peak is claimed -- an open end is not a measurement.

    A ``None`` return is the whole-map case: no row had a usable reading inside
    the interval, which is absence rather than a zero draw.
    """
    if end is None:
        return None
    peaks: dict[str, float] = {}
    for ct_id, readings in ordered_rows.items():
        stamps = row_stamps[ct_id]
        peak = _peak_during(readings, stamps, start, end)
        if peak is not None:
            peaks[ct_id] = peak
    return peaks or None


def observations_from_history(
    *,
    entity_states: Mapping[str, Sequence[tuple[datetime, str]]],
    row_readings: Mapping[str, Sequence[tuple[datetime, float]]],
    entity_levels: Mapping[str, Sequence[tuple[datetime, float]]] | None = None,
    window_s: float = 30.0,
) -> list[EntityObservation]:
    """Pair entity transitions with the row values around them.

    ``row_readings`` is per ct_id, time-ordered.  For each transition the value
    just before and just after are taken from the nearest reading at or outside
    the transition.  A transition with no reading on one side is dropped: a
    correlation built on an interpolated value would be an inference about a
    measurement that was never made.

    ``entity_levels`` is the optional dimmer output history from
    :func:`parse_history_payload`.  When present, each observation carries the
    level it was at, which is what lets :func:`correlate` learn watts *per
    level* instead of one full-on number.

    ``window_s`` bounds how far away that reading may sit.  A CT that did not
    report for an hour has not measured this transition, and pairing a stale
    value with a fresh one would manufacture a step out of the gap.
    """
    ordered_rows = {
        ct_id: sorted(readings, key=lambda item: item[0])
        for ct_id, readings in row_readings.items()
    }
    ordered_levels = {
        entity_id: sorted(levels, key=lambda item: item[0])
        for entity_id, levels in (entity_levels or {}).items()
    }
    # Index every row on its timestamps so the pair around a transition is a
    # binary search instead of a scan.  The scan made this pass
    # ``transitions x rows x readings``: at production volume (180 entities, 32
    # rows, 72 h) that was 25 s, and 139 s at 168 h -- all of it on the event
    # loop, so the engine could not answer ``/health``.  The gateway's 4 s
    # liveness budget then reported 504 ``upstream_timeout``, and a long
    # discovery was cut off by the proxy in front of it.  Byte-for-byte identical
    # output, different cost: the timestamps are already sorted above, so the
    # index is just a parallel list.
    row_stamps = {
        ct_id: [stamp for stamp, _value in series]
        for ct_id, series in ordered_rows.items()
    }
    #: ``ct_id -> its own reporting cadence``, in seconds: the median gap between
    #: consecutive readings.  ``window_s`` alone is a fixed absolute tolerance,
    #: and a fixed tolerance is a cliff at the sensor's polling rate: at the
    #: default 30 s a row that publishes every 60 s (a battery, a solar inverter,
    #: a cloud-polled meter -- all normal) can never have a reading inside the
    #: window on both sides of a transition, so *every* transition is dropped and
    #: the installation produces no observations at all.  That is the simplest
    #: one-device/one-CT install failing for a reason that has nothing to do with
    #: the evidence.  The honest tolerance is "one of this row's own sample
    #: intervals away", with ``window_s`` as the floor so a fast channel keeps the
    #: tight bound.
    row_cadence: dict[str, float] = {}
    for ct_id, series in ordered_rows.items():
        gaps = [
            (later[0] - earlier[0]).total_seconds()
            for earlier, later in zip(series, series[1:], strict=False)
        ]
        usable = [gap for gap in gaps if gap > 0.0]
        row_cadence[ct_id] = _median(usable) if usable else 0.0
    #: The ceiling on that relative tolerance.  A step is only attributable to a
    #: single switch event if the row measured close to it; past ten minutes the
    #: reading is not evidence about *this* transition, whatever the channel's
    #: cadence says.  This is deliberately generous (20x the default window) so
    #: it only ever rescues a slow channel and never loosens a fast one.
    row_window = {
        ct_id: min(max(float(window_s), 1.5 * cadence), MAX_PAIR_WINDOW_S)
        for ct_id, cadence in row_cadence.items()
    }
    #: ``ct_id -> how far before a transition the baseline may sit``.  The near
    #: side is the *after* value and :data:`MAX_PRIOR_GAP_S` bounds the far side;
    #: this bound is what separates a quiet channel from an offline one on the
    #: baseline side (:data:`PRIOR_GAP_MULTIPLE`).
    row_prior_window = {
        ct_id: max(float(window_s), min(PRIOR_GAP_MULTIPLE * cadence, MAX_PRIOR_GAP_S))
        for ct_id, cadence in row_cadence.items()
    }
    level_stamps = {
        entity_id: [stamp for stamp, _fraction in series]
        for entity_id, series in ordered_levels.items()
    }

    def _level_at_or_before(entity_id: str, at: datetime) -> float | None:
        values = ordered_levels.get(entity_id)
        if not values:
            return None
        # ``bisect_right`` puts the insertion point after every stamp <= ``at``,
        # so the element before it is the last one at or before the transition.
        index = bisect_right(level_stamps[entity_id], at)
        if index == 0:
            return None
        return values[index - 1][1]

    out: list[EntityObservation] = []
    for entity_id, states in entity_states.items():
        ordered = sorted(states, key=lambda item: item[0])
        # One entry per *state change*, carrying the level in force at that
        # instant.  Built first so an ON transition can look ahead to the
        # transition that closes its session: a staged load's peak is a property
        # of the whole ON interval, not of the edge the transition landed on.
        changes: list[tuple[datetime, bool, float | None]] = []
        previous_on: bool | None = None
        for at, raw_state in ordered:
            is_on = _state_is_on(raw_state)
            if is_on is None:
                # ``unavailable`` / ``unknown`` is not a transition and not a
                # session boundary: the device's state is simply unknown, and
                # closing a session on it would end the interval at a moment
                # nobody measured (ADR-0015).
                continue
            level = _level_at_or_before(entity_id, at)
            if previous_on is None:
                # The first reading is a starting point, not a transition.
                previous_on = is_on
                continue
            if is_on == previous_on:
                # A brightness change at the same on/off state is not a
                # transition.  The level in force is re-read per change below,
                # so nothing has to be carried here.
                continue
            changes.append((at, is_on, level))
            previous_on = is_on

        for index, (at, is_on, level) in enumerate(changes):
            before_level = changes[index - 1][2] if index > 0 else None
            before: dict[str, float] = {}
            after: dict[str, float] = {}
            for ct_id, readings in ordered_rows.items():
                stamps = row_stamps[ct_id]
                # ``bisect_left`` is the first stamp >= ``at``.  The element
                # before it is the last stamp < ``at``.  A reading stamped at the
                # transition instant is the *new* value, so treating it as the
                # baseline would invert the step: the row would appear to have
                # fallen when the light came on.
                split = bisect_left(stamps, at)
                if split == 0 or split >= len(stamps):
                    continue
                prior_at = stamps[split - 1]
                next_at = stamps[split]
                # The two sides are *not* symmetric, and treating them alike is
                # what made the simplest install fail.  A recorder row is
                # change-only: it publishes a value and then says nothing more
                # until that value changes.  So the reading before a transition
                # stays the baseline for as long as the value held, which may be
                # many minutes -- 12:00's 120 W is still the true baseline at
                # 12:20 if nothing moved in between.  Bounding the baseline by a
                # *fixed* window therefore discards the only baseline a quiet
                # channel ever produces, and the ON transition of a clean on/off
                # cycle disappears.  It is not unbounded either: the readings
                # alone cannot tell "held steady" from "was offline", so the
                # bound scales with the row's own cadence
                # (:data:`PRIOR_GAP_MULTIPLE`) with a hard ceiling.
                if (at - prior_at).total_seconds() > row_prior_window.get(ct_id, window_s):
                    continue
                # The *after* side answers a different question: the reading must
                # be close enough to the transition that the step it shows is
                # this event, so it keeps the tighter cadence-derived bound.
                if (next_at - at).total_seconds() > row_window.get(ct_id, window_s):
                    continue
                # Pool the readings on the *plateau* each side of the transition
                # instead of trusting one sample per side.  The entity's state is
                # constant between its own transitions, so the level the row sits
                # at is constant too, and every reading there is another
                # measurement of the same plateau.  Using one of them throws the
                # rest away and leaves the step estimate carrying the full
                # per-sample jitter: a clean 9 W step on a 2 W row then reads
                # anywhere from 2 to 16 W, and most draws fall under the
                # auto-place floor even though the plateau measured the same
                # level a dozen times over.  The median is used rather than the
                # mean so a single confounded sample cannot move the plateau, and
                # the pool is bounded by :data:`POOL_WINDOW_S` (a confound
                # further from the edge is not evidence about *this* transition)
                # and by the entity's neighbouring transitions (past one of those
                # the state, and so the level, has changed).  The attribution
                # gate above is untouched: the reading nearest the edge must
                # still be close enough that the step it shows is this event.
                prior_floor = max(
                    at - timedelta(seconds=row_prior_window.get(ct_id, window_s)),
                    at - timedelta(seconds=POOL_WINDOW_S),
                )
                if index > 0:
                    prior_floor = max(prior_floor, changes[index - 1][0])
                after_ceiling = at + timedelta(seconds=POOL_WINDOW_S)
                if index + 1 < len(changes):
                    after_ceiling = min(after_ceiling, changes[index + 1][0])
                prior_start = bisect_left(stamps, prior_floor)
                after_end = bisect_right(stamps, after_ceiling)
                # The pool must not cross a *material change in the row*, only a
                # plateau.  The time bounds above and the entity's own transitions
                # are not enough on a circuit shared by two devices: a 120 s pool
                # either side of switch.a's OFF happily spans the 140 W level
                # switch.b created 30 s later, so the median of the 100 W and
                # 140 W plateaus reports +10 W for a -40 W edge.  Walk outward
                # from the reading nearest the edge and stop at the first reading
                # that is not on the same plateau, using the bounded tie
                # tolerance so sensor jitter still pools.
                seed_after = float(readings[split][1])
                stop = split + 1
                while stop < after_end and abs(
                    float(readings[stop][1]) - seed_after
                ) <= tie_tolerance_w(seed_after):
                    stop += 1
                after_end = stop
                seed_prior = float(readings[split - 1][1])
                stop = split - 1
                while stop > prior_start and abs(
                    float(readings[stop - 1][1]) - seed_prior
                ) <= tie_tolerance_w(seed_prior):
                    stop -= 1
                prior_start = stop
                prior_positions = range(max(prior_start, split - POOL_MAX_SAMPLES), split)
                later_positions = range(split, min(after_end, split + POOL_MAX_SAMPLES))
                prior_values = [
                    value
                    for value in (
                        _finite_float(readings[pos][1]) for pos in prior_positions
                    )
                    if value is not None
                ]
                later_values = [
                    value
                    for value in (
                        _finite_float(readings[pos][1]) for pos in later_positions
                    )
                    if value is not None
                ]
                if not prior_values or not later_values:
                    # Pooling is an optimisation on *how well* a side is measured,
                    # never on *whether* one was.  A change-only row's baseline
                    # can legitimately sit further back than the pool window --
                    # that is the whole point of ``row_prior_window`` -- so fall
                    # back to the single nearest reading inside it rather than
                    # dropping the transition and losing the simplest install
                    # again.  (Same on the near side, where ``row_window`` may
                    # admit exactly one reading.)
                    if not prior_values:
                        prior_values = [float(readings[split - 1][1])]
                    if not later_values:
                        later_values = [float(readings[split][1])]
                before[ct_id] = _median(prior_values)
                after[ct_id] = _median(later_values)
            # A row that did not report around this transition is *absent* from
            # the observation, not a row that failed to move.  Discarding the
            # whole observation because one row was quiet would throw away every
            # other row's valid measurement, and on a real installation many
            # channels publish only on change: one such row would make history
            # correlation impossible.  Only an observation with no measured row
            # at all carries no information.
            if not before or not after:
                continue
            peak = (
                _interval_peaks(
                    ordered_rows,
                    row_stamps,
                    at,
                    changes[index + 1][0] if index + 1 < len(changes) else None,
                )
                if is_on
                else None
            )
            out.append(
                EntityObservation(
                    entity_id=entity_id,
                    at=at,
                    was_on=is_on,
                    before_w=before,
                    after_w=after,
                    level=level,
                    previous_level=before_level,
                    on_interval_peak_w=peak,
                )
            )
    return out


def parse_history_payload(
    payload: Mapping[str, Any],
) -> tuple[
    dict[str, list[tuple[datetime, str]]],
    dict[str, list[tuple[datetime, float]]],
    dict[str, list[tuple[datetime, float]]],
]:
    """Split a ``history/history_during_period`` result into states, watts, levels.

    Returns ``(states, readings, levels)``:

    * ``states`` -- ``entity_id -> [(time, state_text)]`` for every entity;
    * ``readings`` -- ``entity_id -> [(time, watts)]`` for entities whose state
      parses as a number (the caller decides which of those is a CT row);
    * ``levels`` -- ``entity_id -> [(time, fraction)]`` for entities that
      reported a dimmer level in their attributes.

    The recorder returns ``{entity_id: [{"s": state, "a": {...}, "lu": epoch}]}``.
    Anything unparseable is dropped rather than coerced: a fabricated timestamp
    would place a transition next to the wrong readings, which is worse than
    having one fewer sample.

    Level history only exists when the query asked for attributes *and* the
    integration records brightness changes.  An empty list is therefore normal
    and means "no dimming evidence", never "level zero".
    """
    states: dict[str, list[tuple[datetime, str]]] = {}
    readings: dict[str, list[tuple[datetime, float]]] = {}
    levels: dict[str, list[tuple[datetime, float]]] = {}
    for entity_id, rows in (payload or {}).items():
        if not isinstance(entity_id, str) or not isinstance(rows, Iterable):
            continue
        state_rows: list[tuple[datetime, str]] = []
        reading_rows: list[tuple[datetime, float]] = []
        level_rows: list[tuple[datetime, float]] = []
        for row in rows:
            if not isinstance(row, Mapping):
                continue
            raw_stamp = row.get("lu", row.get("last_updated"))
            stamp = _parse_stamp(raw_stamp)
            if stamp is None:
                continue
            raw_state = row.get("s", row.get("state"))
            if raw_state is None:
                continue
            text = str(raw_state).strip()
            state_rows.append((stamp, text))
            level = _level_from_attributes(row.get("a", row.get("attributes")))
            if level is not None:
                level_rows.append((stamp, level))
            try:
                value = float(text)
            except ValueError:
                continue
            reading_rows.append((stamp, value))
        if state_rows:
            states[entity_id] = state_rows
        if reading_rows:
            readings[entity_id] = reading_rows
        if level_rows:
            levels[entity_id] = level_rows
    return states, readings, levels


#: Attribute keys that carry dimmer output, with their full-scale value.  A
#: brightness reported as ``0`` while the light is on is *not* full brightness
#: and not a usable level, so zero is dropped (see :func:`_level_from_attributes`).
_LEVEL_KEYS: tuple[tuple[str, float], ...] = (
    ("brightness", 255.0),
    ("brightness_pct", 100.0),
    ("level", 100.0),
    ("percent", 100.0),
    ("dimmer", 100.0),
)


def _level_from_attributes(attributes: Any) -> float | None:
    """Dimmer output as a fraction of full scale, or ``None`` when not stated."""
    if not isinstance(attributes, Mapping):
        return None
    for key, full_scale in _LEVEL_KEYS:
        raw = attributes.get(key)
        if raw is None:
            continue
        try:
            value = float(raw)
        except (TypeError, ValueError):
            continue
        if value != value:  # NaN
            continue
        if value <= 0.0:
            # ``brightness: 0`` is what many integrations publish while off.
            # Treating it as "measured 0 % output" would add a false curve point.
            continue
        return min(value / full_scale, 1.0)
    return None


#: Public alias: live ingestion reads the *same* level definition as history
#: correlation.  Two parsers would drift and the learned curve would not match
#: the level attribution later applies.
level_from_attributes = _level_from_attributes


def _parse_stamp(value: Any) -> datetime | None:
    """Accept the recorder's epoch seconds or an ISO timestamp."""
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=UTC)
    if isinstance(value, (int, float)):
        try:
            return datetime.fromtimestamp(float(value), tz=UTC)
        except (OverflowError, OSError, ValueError):
            return None
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        try:
            return datetime.fromisoformat(text.replace("Z", "+00:00"))
        except ValueError:
            return None
    return None


__all__ = [
    "AMBIGUITY_SHARE",
    "CANDIDATE_DOMAINS",
    "CO_TOGGLE_S",
    "CO_TOGGLE_SHARE",
    "CorrelationReport",
    "CtCandidate",
    "EntityObservation",
    "MAX_AGE_S",
    "MIN_AGREEMENT",
    "MIN_CORROBORATIONS",
    "MIN_ON_OFF_SYMMETRY",
    "MIN_RESPONSE_SIGMAS",
    "MIN_RESPONSE_W",
    "MIN_SPECIFICITY_Z",
    "ReaderDeclaration",
    "SIGMA_FLOOR_W",
    "SwitchMatch",
    "correlate",
    "estimate_row_noise",
    "level_from_attributes",
    "observations_from_history",
    "parse_history_payload",
    "publish_reader_declarations",
]
