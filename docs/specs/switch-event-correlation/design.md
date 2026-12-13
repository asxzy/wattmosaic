# Switch-event correlation: confidence ranking, not gate filtering

Status: **partially implemented (rev 4)** — the ranked path landed *additively*:
`correlate()` now returns `report.matches` (`SwitchMatch`, sorted by descending
`confidence`) alongside the unchanged gate output (`candidates`, `unresolved`).
The gates still drive placement, and §9 step 0 (R-1/R-2/R-3/R-5 from §8a) is
landed: a tie is expressed, and a row that *contains* another is never rewarded
for being larger.
Owner: unassigned. Applies on top of contract 3.0 (`CONTRACT_VERSION = "3.0.0"`).
Supersedes rev 1 and rev 2.

> **The change in one line.** Stop asking "does this pair pass every gate?" and
> start answering "how confident is this pair, and what else competes with it?"
> Every observation produces a ranked hypothesis; nothing is discarded for being
> thin. A single clean toggle can place a 9 W bulb; a scene that moves six CTs
> produces six low-confidence hypotheses instead of zero.

---

## 1. The complaint, and the measurement behind it

> "The current logic is too strict and fails to match 90%+ of the correlations
> that are actually very straight forward and detectable in one single action.
> … Relax ALL rules that filter out a match. Instead, build a formula to show
> the confidence of a match. Each device can have multiple matches at the same
> time but ranked by confidence."

Measured on a quiet house with exactly one responding CT, clean transitions in
the correct direction, and reader jitter of 2 W. Every row below is an
*unambiguous* correlation:

| Fixture | Watts | Current verdict | Why |
|---|---:|---|---|
| LED bulb | 9 | REJECT `too_few_corroborations` | fewer than 3 on/off pairs |
| LED downlight | 15 | REJECT `not_specific` | `specificity_z` = 7.5 < 20 |
| lamp | 25 | REJECT `not_specific` | `specificity_z` = 12.5 < 20 |
| ceiling light | 35 | REJECT `not_specific` | `specificity_z` = 17.5 < 20 |
| ceiling fan | 60 | accept | 30 ≥ 20 |
| fridge | 90 | accept | 45 ≥ 20 |
| TV | 110 | accept | 55 ≥ 20 |
| microwave | 800 | accept | 400 ≥ 20 |
| kettle | 1800 | accept | 900 ≥ 20 |

**5 of 9 accepted (56%).** On a 1 W reader, 7 of 9 (78%). The user's "fails 90%+"
is the right shape: the losses are concentrated exactly where real homes live —
lighting circuits.

### 1.1 The specificity gate is a misnamed size filter

```python
# correlation.py:496-503
target = _median(target_steps)
denominator = max(_median(other_steps), row_noise_w or 0.0, _MIN_SPECIFICITY_DENOM_W)  # 1e-6
return target / denominator
# correlation.py:124
MIN_SPECIFICITY_Z = 20.0
```

In a quiet house `other_steps` is empty, so the denominator collapses to the
reader's **own noise** and the gate becomes:

> a fixture must move more than `20 × max(σ_reader, 1e-6)`.

That is not "is this row the one that moved?" — that is "is this load bigger
than 20σ?". At 2 W jitter it rejects everything under 40 W; at 5 W it rejects
everything under 100 W. The gate's docstring describes a *comparison against
other rows*, but with no other rows moving it silently becomes an absolute
threshold. **This single line explains the user's complaint.**

### 1.2 The other gates are cliffs, not evidence

| Gate | Constant | Behaviour |
|---|---|---|
| `MIN_CORROBORATIONS` | 3 pairs | 2 clean cycles score **zero**; 3 score everything. A step function. |
| `MIN_AGREEMENT` | 0.8 | 79 % discarded, 81 % fully trusted. |
| `MIN_ON_OFF_SYMMETRY` | 0.70 | A load whose OFF edge met another load dropping is deleted, not down-weighted. |
| `AMBIGUITY_SHARE` | 0.5 | A group of lights is withheld from **both** rows rather than ranked. |

Every one is a binary cut through continuous evidence. The information needed to
rank is computed and then thrown away.

---

## 2. What replaces it

### 2.1 One score per (entity, reader), always emitted

Nothing is filtered. For every entity that had a transition, and every reader
that had a reading on both sides, emit a hypothesis with a confidence in
`[0, 1]`:

```python
# engine/wattmosaic_engine/ingestion/correlation.py  (replaces correlate())

@dataclass(slots=True, frozen=True)
class SwitchMatch:
    entity_id: str
    ct_id: str
    confidence: float            # [0, 1]; ranking only, never a probability
    # -- the components, so a UI can explain a rank without recomputing it --
    response_rate: float         # share of transitions explained, right direction
    agreement: float             # of those that responded, share in the right direction
    typical_w: float             # robust median step; a dimmer's draw at full output; a staged load's running peak
    strength: float              # typical_w expressed as a saturating function of sigma
    specificity: float           # this row vs the other rows that moved
    symmetry: float              # |on| vs |off| agreement; neutral when unmeasured
    corroboration: float         # saturating count of independent pairs
    group_id: str | None         # the co-toggle group this entity belongs to
    evidence: tuple[str, ...]    # human-readable, for the panel
```

The confidence is a **product of saturating factors**. Product, not sum, so a
zero on any axis collapses the score (a row that never responded must not rank);
saturating, so no single axis can dominate and there is no cliff anywhere.

```
response_rate   = pairs_with_response / pairs
agreement       = right_direction / (right_direction + wrong_direction)
strength        = 1 − exp(−typical_w / (4σ))                  # 0.63 at 4σ, 0.98 at 16σ
specificity     = 1 − contained_w / typical_w                    # 1 unless it contains another row (§8a R-5)
symmetry        = min(|on|,|off|) / max(|on|,|off|)            # 0.5 default when unmeasured
corroboration   = 1 − exp(−pairs / 2)                          # 0.39 at 1 pair, 0.95 at 6

confidence = √response_rate · √strength · (0.5 + 0.5·agreement)
           · (0.5 + 0.5·specificity) · (0.6 + 0.4·symmetry) · (0.55 + 0.45·corroboration)
```

The half-offsets keep a single weak axis from zeroing a row that is strong
everywhere else — that is the "relax all rules" requirement expressed as
arithmetic instead of a filter list. The exponents on `response_rate` and
`strength` make a barely-responding row rank below a clean one without deleting
it.

**All constants are gone from the decision path.** `MIN_CORROBORATIONS`,
`MIN_AGREEMENT`, `MIN_ON_OFF_SYMMETRY`, `MIN_SPECIFICITY_Z`, `AMBIGUITY_SHARE`
and the co-toggle *withholding* guard stop being accept/reject switches. They
survive only as the scale of a saturating curve, and their values become
calibration inputs to be fitted, not correctness rules.

### 2.2 Measured result of the replacement

Same observations as §1, ranked instead of filtered:

| Fixture | Current | Ranked confidence | Correct rank? |
|---|---|---:|---|
| LED bulb, 1 cycle | REJECT | 0.82 | ✅ ct_b |
| LED bulb, 1 cycle, 2 W | REJECT | 0.80 | ✅ ct_b |
| 35 W light, 2 cycles | REJECT | 0.92 | ✅ ct_b |
| 35 W light, 3 cycles, 2 W | REJECT | 0.88 | ✅ ct_b |
| 120 W, 3 cycles | accept | 0.96 | ✅ ct_c |
| 120 W, 1 cycle | REJECT | 0.82 | ✅ ct_c |
| 2 kW kettle, 1 cycle | REJECT | 0.83 | ✅ ct_d |
| 35 W, 5 cycles (control) | REJECT | 0.90 | ✅ ct_b, next 0.07 |

Every previously-rejected case ranks its true CT first, with a clear margin over
the runner-up. The prototype is ~60 lines of pure arithmetic and has no gate in it.

### 2.3 Multiple matches per device, ranked

The request's "each device can have multiple matches at the same time" is the
natural output: the top-K hypotheses for an entity, each with its components.
A light on a lighting circuit that also moves the subpanel gets two hypotheses:

```
light.kitchen
  ├─ 0.94  ct_lighting      (response 1.0, specificity 0.97, agree 1.0)
  └─ 0.41  ct_subpanel      (response 1.0, specificity 0.12, agree 1.0)
```

The subpanel is not *wrong* — it really does move. It is just far less specific.
Today the `AMBIGUITY_SHARE` gate would delete **both**; ranking keeps both and
lets the matrix show the branch as CONFIRMED and the subpanel as a weaker,
expected-observability ancestor.

### 2.4 Landed: the ranked path carries the dimming curve

The gate path's `CtCandidate` has carried a measured `dimming_curve` and applied
a full-output rule for it, but `SwitchMatch` did not, so `_rank_matches` could
only report `_median(evidence.expected)` — the median across whichever levels the
history happened to sample. For a dimmer that is a number the fixture never held:

| history | full-output draw | `typical_w` before | after |
|---|---:|---:|---:|
| 25 % / 50 % / 100 % → 15 / 30 / 60 W | 60 W | 30 W | **60 W** |
| 40 % / 100 % → 24 / 60 W | 60 W | 42 W | **60 W** |
| 40 % only → 24 W | not observed | 24 W | **24 W** (no curve) |
| plain on/off → 60 W | 60 W | 60 W | **60 W** (no curve) |

`SwitchMatch` now carries `dimming_curve: tuple[tuple[float, float], ...] = ()`,
populated in `_rank_matches` with the same `_dimming_curve(independent, ct_id)`
the gate path uses, and a **dimmable match reports its full-output draw** as
`typical_w`: with two or more measured points the largest measured draw is the
one at full output. The rule lives in one module-level helper,
`_dimmable_full_output`, which both `CtCandidate.typical_w` and `SwitchMatch`
use, so the two paths cannot drift.

Three things are deliberate:

* **The score does not move.** `confidence`, `strength`, `specificity`,
  `corroboration`, `tied_with` and `containment_open` are computed exactly as
  before; `typical_w` is a reported wattage, not a ranking input. All four rows
  above have identical confidence before and after (0.977596 / 0.939099 /
  0.939099 / 0.834454).
* **One level is not a dimmer.** A fixture sampled at a single level has no
  shape, so it gets no curve and its `on_w` is its measured draw at that level —
  never a guess at a full-on figure nobody observed. `len(curve) >= 2` is the
  whole condition, the same test `CtCandidate.is_dimmable` uses.
* **`on_w` follows for free.** `plan_placements` already writes
  `on_w=float(best.typical_w)`; no second pathway was added for the headline
  number.

Known limitation, not hidden: the rule reports the **largest measured point**,
which is the draw at full output only when the history actually drove the
fixture to full. A dimmer sampled at 40 % and 60 % only (24 W and 36 W) reports
36 W — the largest level observed, not its true full-output draw. That is the
honest reading of the evidence available: nothing measured a higher output, and
the reported curve is normalised to the largest sampled point, so the pair stays
self-consistent. A non-linear dimmer (50 % → 20 W, 100 % → 60 W) reports 60 W
correctly, because the largest point *is* full output whenever it was sampled.

---

### 2.5 Landed: a dynamic-watts load reports its running peak

A dimmer's draw follows a *reported* level (§2.4). A hot tub, a furnace and a
fridge do something harder: they change their own draw while their Home Assistant
state never moves. A tub sits at 300 W and pulls 3000 W when the heater runs, and
its `switch` says `on` for the whole session.

The ranked path samples an **edge** — the row delta across the instant the entity
transitioned. For a staged load that edge is one *stage*, chosen by whatever the
device happened to be doing at that second:

| history | before | after |
|---|---:|---:|
| one 150-min session, heater alternating 300 / 3000 W, ON edge in an idle block | 1650 W, **refused** (conf 0.534) | **3000 W**, conf 0.834 |
| two 60-min sessions | 300 W | **3000 W**, conf 0.939 |
| four 30-min sessions | 1650 W, **refused** (conf 0.635) | **3000 W**, conf 0.992 |
| single-stage pump, 60 W | 60 W | **60 W** (unchanged) |
| tub that only ever drew 300 W | 300 W | **300 W** (no invented peak) |

`EntityObservation.on_interval_peak_w` now carries, per row, the largest draw
measured **while the entity was on** — the interval from the ON transition to the
one that closes it. `SwitchMatch.running_peak_w` is the largest such peak above
the row's pre-ON baseline, and `typical_w` reports it when it exists. The baseline
is subtracted because a row also carries its neighbours: with it, a single-stage
switch's peak equals its measured step *exactly*, which is why row 4 does not
move at all.

Three parts are deliberate:

* **`on_w` is reported, never ranked.** The score is still the same published
  product of its components, with nothing added for this rule.
* **One component does move, and only for a staged fixture.** `symmetry` asks
  whether the ON and OFF edges measured the same watts, because for a
  single-stage load a disagreement means one edge met a confound. A staged load
  breaks that premise honestly: the tub steps by 300 W rising and 3000 W falling.
  `_stage_consistent_symmetry` resolves it — when the running peak matches
  *either* edge (within `STAGE_AGREEMENT_TOLERANCE = 10 %`), both edges are
  stages of the one fixture and the term is `1.0`. When the peak matches
  *neither*, the edges are measuring something else and the plain ratio stands
  unchanged, so this did not become a blanket excuse for a disagreement. A 10 %
  match tolerance sits far below the gap between two real stages (300 W vs
  3000 W is 90 %).
* **One rule, both paths.** The gate (`report.candidates`) and the ranked path
  (`report.matches`) share `_stage_consistent_symmetry` and `_running_peak`, the
  way they already share `_dimmable_full_output` (§2.4). Without that they
  disagreed on the *same* history: the ranked path placed the tub at 3000 W
  while the gate refused it as `asymmetric_response`, so the fixture was
  simultaneously placeable and unplaceable. Measured on four 30-minute sessions,
  before the share and after it:

  | | gate | ranked |
  |---|---|---|
  | before | refused `asymmetric_response` | 3000 W, conf 0.992 |
  | after | 3000 W, symmetry 1.0 | 3000 W, conf 0.992 |
* **A furnace is now discoverable.** `binary_sensor` joins `CANDIDATE_DOMAINS`,
  filtered by `entity_evidence.is_power_indicating`: `heat`, `cool`, `heating`,
  `cooling`, `running`, `power` and `plug` are runtime signs, while `motion`,
  `occupancy` and `opening` are presence evidence and stay refused. A home has
  more motion sensors than lights, and every one of them co-moves with
  *something*.

**One honest limitation, measured rather than hidden.** A neighbour that switches
on *during* a session is not separable from a single row: its watts are inside
the measured peak, and nothing says how much is the fixture's. Measured, a 1500 W
neighbour joining a 3000 W session reports 4500 W — and then fails the
stage-agreement test, because 4500 W matches neither edge, so the pair keeps its
plain symmetry and falls below the auto-place floor. The refusal is the honest
outcome. A second CT is the fix, not a constant.

---

## 3. Groups are a first-class prior

> "If a group of devices is present in the history already, we should take it
> into consideration as well by limiting the CT and devices shown in the same
> group during the disaggregation."

`disaggregation/group_fit.py` already computes exactly this:
`_co_toggle_shares` (`:449`) and `_co_toggle_groups` (`:504`) union fixtures that
fire within `CO_TOGGLE_S = 5 s`, by transitive closure, from the same
transition instants we already have. It is currently used only to build a
regressor for the aggregate fit; the correlation path does not see it.

The change is to **share one grouping** between the two consumers:

1. Compute `_co_toggle_groups(instants)` once per analysis run (it is already
   computed — hoist it so correlation can read it).
2. Tag every `SwitchMatch` with its `group_id`.
3. Two rules that follow, both of which the user asked for explicitly:

   **3a — a group is one candidate, not N competitors.** When several members of
   one group respond to the same rows, they are one physical event (a scene).
   Their evidence is *pooled* into a group hypothesis rather than each being
   scored against the others and withheld by `AMBIGUITY_SHARE`. The group's
   confidence uses the pooled transition count; member split is left `None`,
   which is already the contract's honest answer for a non-identifiable group
   (HB §18, DEC-19).

   **3b — group membership bounds the reader set.** During disaggregation, a
   group's members are only allowed to claim CTs that the group as a whole
   responds to. A fixture in a scene cannot be assigned to a circuit the scene
   never touched. This is the user's "limit the CT and devices shown in the
   same group", expressed as a restriction on the ranking, not a filter on the
   output.

   R-3's `SwitchMatch.tied_with` is the per-row form of the same fact and is
   already landed: rows that moved identically on the same transitions are
   marked as a set, and the planner refuses to place any of them. §3b pooling
   builds on that marker rather than adding a second notion of "these moved
   together".

Because the grouping is derived from coincidence of transition instants (not
from watts and not from a threshold on load size), it is exactly the "the group
can be disaggregated later separately" case: a scene of six recessed lights is
one regressor now, and splitting it later is a refinement of one group
hypothesis rather than a re-discovery.

### 3.1 Landed: the ranked path carries the co-toggle group

The ranked path (`plan_placements`, which reads `report.matches`) now performs
the grouping itself, and it is the only consumer that writes devices, so the
answer a user sees for a scene is a **group**, not N placements:

* **Membership is timing only**, through the existing
  `group_fit._co_toggle_groups` union-find and the same constants the gate
  path's `_withhold_co_toggling` guard uses: `CO_TOGGLE_S = 5 s` and
  `CO_TOGGLE_SHARE = 0.8`. Transitive closure is deliberate -- a three-light
  scene is one component, not a pair plus a singleton.
* **The total is the measured step.** `PlacementGroup.total_w` is the median
  absolute step on that row at the members' *shared* transitions. It is never
  `sum(member.typical_w)`: that sum is the double count restated.
* **A member's wattage is `None`.** The row moved once, by the sum, so no
  member's own draw was measured. Absent, never `0` (HB §18, DEC-19).
* **A grouped member is never placed**, and appending is the only change:
  `PlacementPlan.groups` is additive, `correlate()` still reports every member's
  match, and `SwitchMatch` is untouched. The refusal is reported in `refused`
  with the group's own total, so nothing is dropped silently.
* **A singleton is not a group.** One fixture alone is the ordinary single
  placement; fixtures that switch at unrelated instants stay separate and place
  individually at their own measured watts.
* **Grouping uses the row the planner would write.** A scene on a branch also
  moves the panel feed, so every member's best hypothesis is a *tie* and
  `hypotheses[0]` is often the `main` row, which can never hold a fixture.
  Grouping prunes the unplaceable rows exactly as the tie path does and groups on
  the surviving branch. Skipping that step would give the commonest install
  (feed clamp + branch clamp) no answer at all -- neither group nor placement,
  which is the double count replaced by silence. Membership is also gated by the
  same requirements placement has (identifiable, above the floor, not owned, not
  already wired by a person), so a group never asserts a location the evidence
  refuses.

`discovery_api` carries the groups through as the `source: "co_toggle"` entries
in the response's existing `groups` list, with `r2`/`r2_null_p95`/`r2_margin`
`null` because no aggregate fit produced them, and with each grouped entity's
`ranked[].typical_w` `null` so no ranked row claims the whole step. Tier B
(`fit_shared_rows`) yields to any fixture the ranked path already grouped: the
measured total is the stronger claim, and one fixture must not appear in two
groups with two different numbers.

---

## 4. How the ranking reaches the matrix

The confidence is **not** written into the matrix as a number. The matrix is
already the ranked, sparse, per-cell view; what changes is how a cell's status
and its evidence are chosen.

| Ranked output | Matrix effect |
|---|---|
| top-1 for an entity | CANDIDATE `MappingEdge` on that reader (`auto_placement.py:277`, unchanged) |
| top-K, K > 1 | one cell per `(device, reader)`, each with its own `mapping_status` |
| `confidence` components | `ConfidenceVectorV3` — the *existing* seven-component vector (`contracts/foundation.py:337`), mapped: `response_rate`→`event_association`, `strength`→`measurement_quality`, `specificity`→`identifiability`, `corroboration`→`sample_coverage`, `agreement`→`topology_consistency` |
| rank position | ordering in the cell's provenance and the panel's ranked list; **never** a stored scalar "confidence" field (ADR-0007 forbids a blended scalar) |
| group hypothesis | a `GROUP_IDENTIFIABLE` cell with `power.estimated_power_w = None` (DEC-19) and the members as a group |

Deliberate point: **no new scalar confidence field is added to any contract.**
`ConfidenceVectorV3` explicitly has "no blended scalar" (ADR-0007, DEC-24), and
adding one would be the wrong fix. The single number exists only as a **sort
key** inside the discovery/reporting layer and in `SwitchMatch`, which is a
runtime dataclass, not a contract. The matrix keeps showing the components,
which is what lets a user see *why* one circuit outranks another.

### 4.1 What happens to `unresolved`

`CorrelationReport.unresolved` currently carries a rejection reason per entity.
With ranking, "unresolved" becomes "no hypothesis cleared a *display*
threshold", and the report gains the full ranked list even when nothing is
auto-placed. The panel can then say:

```
light.kitchen — best match ct_lighting, confidence 0.94 (below your auto-place
floor of 0.95).  This is a good candidate; place it manually?
```

instead of the current `unresolved: not_specific`, which tells the user nothing.

---

## 5. What this does to the previous design (rev 2)

Rev 2's live observer (`realtime/switch_response.py`) and the agreement fold
(`electrical/switch_consistency.py`) both survive — they are the *source* of
observations and the *accumulator*. What changes is the scoring stage between
them:

```
rev 2:  observation ──> 10 gates  ──> one candidate or nothing
rev 3:  observation ──> confidence ──> ranked hypotheses ──> matrix cells
```

The fold no longer needs `MIN_INDEPENDENT_CAUSES = 2` as a *gate* either; it
becomes a weight in the same saturating scheme. DEC-10 ("one event never
promotes an edge past CANDIDATE") is preserved **not** by a counter that
refuses to move, but by the matrix's existing lifecycle rule: a single
observation produces a CANDIDATE edge, and PROVISIONAL/CONFIRMED require
accumulated support in the edge's own `EdgeEvidence` weights. The invariant is
kept where it already lives, not re-implemented.

---

## 6. Cost

The ranking is strictly cheaper than the gates it replaces:

| Work | Current | Ranked |
|---|---|---|
| Per (entity, reader) scoring | ~10 gate evaluations, several list builds | one pass of ~6 arithmetic factors |
| `_withhold_co_toggling` | O(pairs²) instant matching | **removed** (grouping is computed once, shared) |
| Co-toggle grouping | computed only in `group_fit` | computed once, shared with correlation |

No new per-sample cost. No new database table. `correlate()` keeps its pure
signature (`observations, row_noise_w → report`); the report gains `matches`
(ranked) and keeps `candidates` (the top-1 compatibility view) so existing
callers do not all have to change at once.

---

## 7. Tests

| Test | Asserts |
|---|---|
| `test_single_clean_toggle_ranks_correct_row` | 1 cycle, 9 W bulb → ct ranks first, confidence > 0.5 |
| `test_small_load_not_excluded_by_size` | 9 W, 15 W, 25 W all rank their true CT first |
| `test_quiet_house_specificity_is_not_a_size_filter` | with no other row moving, a 15 W step still scores |
| `test_scene_yields_ranked_hypotheses_not_rejection` | 6 lights on 1 CT → group hypothesis + ranked members, none deleted |
| `test_multiple_matches_ranked` | light on lighting + subpanel → 2 hypotheses, correct order |
| `test_group_bounds_reader_set` | a fixture in a scene cannot be assigned a CT the scene never moved |
| `test_noise_only_produces_no_high_confidence` | σ = 2 W flat house → no hypothesis above 0.3 |
| `test_confidence_components_match_vector` | the components map onto `ConfidenceVectorV3` without a blended scalar |
| `test_correlate_signature_unchanged` | existing callers compile |
| `test_no_scenario_names` | existing gate |

The first two are the regression tests for the user's complaint and **fail
today**.

---

## 8. Open questions

* **OPEN-1** Auto-place floor. Ranking removes gates, but the *write* to the
  matrix still needs a floor or every weak hypothesis becomes a device. Proposal:
  rank everything, auto-place only top-1 above a single configurable floor
  (default 0.75), show the rest ranked. Is one floor acceptable, or should it be
  per-row (a main row needs more evidence than a branch)?
* **OPEN-2** The saturating constants are calibration, not correctness. They
  should be fitted against the recorded reference install rather than chosen.
  There is no real-data reference (`TODO §8` is operator-pending), so the
  defaults above are engineering estimates — say so in the UI rather than
  presenting them as measured.
* **OPEN-3** Group pooling (§3a) hides member splits. Confirm the UI can render
  "3 lights, 45 W total, not individually identifiable" as a first-class result
  rather than a failure.
* **OPEN-4** `_withhold_co_toggling` is removed in favour of §3a pooling. This is
  a **behaviour change that an existing test pins**: 
  `tests/unit/test_placement_discovery.py:686` asserts
  `result["withheld"]["light.porch"] == "co_toggles_with_another_fixture_on_ct1"`,
  and `:777` re-asserts it after one member is placed solo. Under §3a that
  fixture becomes a *member of a group hypothesis* rather than a withheld
  refusal, so both assertions must be rewritten to assert the group and its
  ranked members — not deleted. Confirm the panel can render a pooled group as a
  first-class result, because that is what replaces the "withheld" card.
* **OPEN-5** Does `candidates` (top-1) stay in `CorrelationReport` as a
  compatibility shim, or do all callers move to `matches` in one change? Given
  "no compatibility layers" (HB §16), one change is more in keeping.

---

## 8a. Edge cases found by probing the first implementation

These were found by running the landed `_rank_matches` against hand-built
observations (one device, one or few rows). They are listed with the verdict
because three of them are **repo-invariant violations**, not taste.

### R-1 (blocker) The per-sample floor is a hard gate, so it measures the sensor

`_rank_matches` still skips any sample with `abs(v) <= 2.5 * sigma`. The gates
were supposed to stop rejecting; this one still does:

| true load | row sigma | floor (2.5σ) | result |
|---:|---:|---:|---|
| 25 W | 10 W | 25 W | **no match** |
| 20 W | 10 W | 25 W | **no match** |
| 9 W | 4 W | 10 W | **no match** |

Worse, the surviving samples are a *censored* sample: only the ones the noise
pushed upward clear the floor, so `typical_w` is biased high. At 25 W on a 10 W
row the estimate is +36 %, and the bias vanishes only once the load is several
sigma above the floor:

| true load | `typical_w` | bias |
|---:|---:|---:|
| 25 W | 34.0 W | +36 % |
| 30 W | 38.6 W | +29 % |
| 40 W | 43.8 W | +10 % |
| 60 W | 59.9 W | −0 % |

This matters for the headline case: a modern installation's main row jitters
5–15 W, so most lighting and standby loads are permanently invisible — the same
silence as before, moved from `20 × σ` down to `2.5 × σ`.

**Fix direction:** do not threshold per sample. Test the *mean or median step*
against `sigma / sqrt(n)` across all transitions, which is what makes more
evidence raise confidence instead of merely confirming it. Keep
`SIGMA_FLOOR_W = 0.5` as the numerical divisor guard only.

### R-2 (blocker) A real cycle scores *lower* than the same cycle reported twice

The gate path collapses transitions within `MIN_PAIR_GAP_S`; the ranking path
does not, and it counts **edges** where the gate counts **pairs**:

| input | confidence |
|---|---:|
| one genuine on+off cycle | 0.834 |
| one ON report delivered 4× in 3 s | **0.845** |
| on/off/on within 2 s (flicker) | **0.900** |

One physical event reported twice outranks one physical cycle. A HAP/Zigbee
retry burst is normal, so this is a live path, not a synthetic one. Also, one
cycle contributes `corroboration = 0.632`, i.e. it is credited as *two*
independent corroborations when it is one physical measurement.

**Fix direction:** reuse the same `MIN_PAIR_GAP_S` independence filter on the
ranking path, and count pairs (one rising + one falling edge of the same cycle)
rather than edges — i.e. share the existing helper, do not reimplement it.

**Landed.** `_independent_transitions` is now the one definition of "one event"
in `ingestion/correlation.py`: the gate path and `_rank_matches` both call it,
so a retry burst collapses to one transition in both. Independence is chained on
the immediately *preceding* transition, so four reports spanning three seconds
are one event rather than two. `corroboration` counts physical pairs through the
existing `_count_pairs`, so it saturates at one pair per physical toggle.
Measured after: the retry burst and the flicker score **0.834** and **0.751**
against two real cycles' **0.939**, and `corroboration` now counts toggles —
0.632 for one cycle, 0.865 for two, 0.950 for three — so reporting one event
four times adds nothing.

### R-3 (blocker) The ranking cannot express "these rows moved together"

With a parent and a child CT (`ct_main` ⊃ `ct_sub`) and one load on the child,
both rank **identically at 0.4172**, and `matches[0]` is the alphabetically
first — `ct_main`. A consumer taking the top match therefore places the load on
the parent row, which is the nested-CT double count the repo forbids. The gate
path answers `ambiguous_rows`; the ranking answers with a confident-looking
tie it silently breaks on a string comparison.

`test_multiple_matches_ranked_by_confidence` does not catch this because it
asserts a *strict* ordering between unequal cases; equal cases are unconstrained.

**Fix direction:** a tie is itself evidence of non-identifiability. Either emit
the tie explicitly (equal confidence, `bounded` bounds downstream) or add a
containment term so a row that is a strict superset of another never outranks it.
This is the same mechanism §3b needs, so it should not be solved twice.

**Landed — the tie is expressed, and the evidence decides it.** `SwitchMatch`
gained two additive, defaulted members: `tied_with` (the readers this one cannot
be told apart from) and the `identifiable` property (`not tied_with`). Ties are
read from the *steps*, not from the score: two readers are tied when they
answered essentially the same transitions and, on those transitions, their steps
agree within `max(TIE_TOL_W, TIE_REL_TOL × max(a, b))` (2 W, or 20 % — above the
5.7–9.0 % median disagreement measured for two monitors on one wire). That is
deliberately independent of `confidence`, because a parent row jitters more than
a branch row and therefore scores lower for the same physical step; treating that
as a location difference would pick the quieter row.

The score itself is untouched, so a pair that moved *differently* still orders
strictly: a parent step of 60 W against a child step of 15 W is not a tie,
because the extra 45 W is load the child does not carry.

What a consumer must do: **never place a match with `tied_with` set.** A tied
match names a set of rows, and the honest answer is a group with no per-row
attribution (DEC-19, HB §18). `plan_placements` enforces it before the
auto-place floor — a tie is not a matter of degree, so lowering the floor can
never make it placeable — and refuses in words that name both rows.
`confidence_vector_for_match` reports `identifiability=None` for a tied match
rather than the specificity it measured (which stays high precisely because the
tied rows' steps cancel out of its median); `_ranked_payload` carries
`identifiable` and `tied_with` so the panel can present the set.

**A tie is pruned by placeability before it is reported as ambiguous.** R-3
forbids placing one of several rows that moved identically *when more than one of
them could carry the load*. A row the planner is barred from writing was never a
candidate, so calling it a rival asks the user to declare by hand the one thing
the roles already declare. The commonest install makes this visible: one
`main`/`panel_feed` clamp on the feed and one `branch` clamp on the fixture's
circuit. The branch is *inside* the feed, so both rows move by exactly the same
watts on every toggle and `correlate()` marks them tied — correct evidence, and
unchanged, because the kernel reads no roles. The consumer then prunes from the
tie every row it could never place (undeclared in `readers`, `main`/`panel_feed`,
non-branch) using the same role gate that already refuses such a row by name:

| placeable rows left after the prune | outcome |
|---|---|
| one | it places at **its own** measured step, and the placement evidence names the pruned row as the declared whole-installation row (the feed's total is never credited) |
| two or more | the R-3 refusal verbatim, with `unresolved` set — the evidence really cannot decide |
| none | the existing role refusal ("measures the whole installation" / "not a load row") |

This is the same pruning `_anchored_by_role` already applies to an open
containment pair, not a second mechanism, and it is driven by `readers` rather
than by assuming roles exist: a tie no declared role explains is not pruned at
all, so it keeps the R-3 refusal instead of a guess. Two tied branch rows are
untouched — that is R-3's guarantee, and a row that *can* be placed is always a
rival. Measured before and after in `tests/unit/test_e6_main_row_tie.py`: main
60 W + branch 60 W went from `REFUSED "…moved identically… declare the wiring by
hand"` to `ct_branch` placed at 60 W, while two tied branch rows still refuse.

§3b reuses `tied_with` as its per-row marker: "these rows moved together" is the
same fact there, and the group hypothesis is the pooled form of the same
non-identifiability.

**A declared parent/child edge is the second anchor, and it is the only one that
separates two `branch` rows.** Roles settle a feed/branch pair; two ordinary
`ct`/`branch` clamps have no role that distinguishes them, and that is precisely
the install the user described ("parent current ALWAYS larger than child"): a
sub-panel clamp and the circuit clamp inside it. `plan_placements` therefore takes
`child_of` (`child ct_id -> parent ct_id`, built from the ledger's real CONTAINS
edges -- `structural`/`confirmed`, never a `candidate` proposal). A tied row that
is a **declared ancestor** of another tied row is not a rival: the child sits
inside the parent, so the parent's identical step is containment and the child is
the circuit the fixture is on. The ancestors are followed transitively, so
`root > parent > child` leaves the deepest row, and only its own `typical_w` is
credited -- never an ancestor's, whose total contains circuits the child does not
carry. The same declaration anchors an **open containment** too (R-6): a pair
whose measured direction the wiring orders is a hierarchy, not a scene.

The limits are deliberate, and every one of them is the R-3 guarantee rather
than an oversight:

| case | outcome |
|---|---|
| two tied `branch` rows, **no** declared edge | R-3 refusal verbatim — two unrelated circuits on one scene are indistinguishable from a parent and child |
| two tied `branch` rows, declared edge, levels order the pair **with** the declaration | the child places at its own step |
| two tied `branch` rows, declared edge, levels order the pair **against** the declaration | refusal — the wiring contradicts the measurement, so neither row is identified |
| two tied `branch` rows, declared edge, levels **do not order** the pair (equal or overlapping) | the ranking's row decides the prune, exactly as before the level rule — no new case is placed on a guess |
| open pair, one larger row declared and one not | refusal — the undeclared pair is still unordered |

**The direction is the row *level*, not the delta and not the id order.** An
equal-delta tie measures no delta direction: both rows step by the same watts. It
does not follow that the pair has no direction at all, because the user's
invariant is about the row *level* — "parent current ALWAYS larger than child".
A sub-panel clamp reads the whole sub-panel and the circuit clamp inside it reads
a part, so at every instant (before the toggle, during it, after) the outer row
is the larger of the two. `EntityObservation.before_w`/`after_w` already carry
those levels on both edges of every transition.

The two facts are independent and neither is sufficient:

* **the declaration** says *these two are nested*. Without it, two branch
  circuits switched by one scene also differ in level, so a level test alone
  would call siblings a hierarchy — that is the R-6 guard, and an undeclared pair
  still refuses however far apart its levels are;
* **the level** says *which of the nested pair is outer*. Without it, a correct
  declaration and an inverted one are indistinguishable, because both order the
  pair and the deltas are identical.

`plan_placements` therefore reads the levels for every declared pair among the
tied rows (`_level_outer`): the row that reads **higher at every reading both
rows report** is the outer one, and a difference within
`max(TIE_TOL_W, TIE_REL_TOL × the larger level)` — the same tolerance that
decides whether two *steps* are telling the evidence apart — is not an ordering.
Equal levels, overlapping levels and any ambiguous reading make the pair
unordered, and an unordered pair keeps whatever the ranking said: nothing new is
placed on a guess.

**This replaced Task I's id-order dependence.** Task I anchored the prune on "the
row the evidence ranked first", defended as the only safe rule because "an
equal-delta tie measures no direction". But `correlate()` breaks an
equal-confidence tie on `ct_id`, and an endpoint id has no relation to depth, so
the same physical install placed or refused according to spelling: parent
`ct_sub` / child `ct_main` placed 60 W on `ct_main`, while parent `ct_main` /
child `ct_sub` — the obvious naming — refused. The level removes that dependence:
all four spellings of one install (2000 W parent, 300 W child, both stepping
60 W) now place 60 W on the child.

The prune stays anchored on **declared edges and measured levels only**, never on
the row the declaration prefers in the abstract. That is what keeps an inverted
declaration from moving the device onto the outer row: when the declared ancestor
is the *lower* row the prune does nothing and the pair keeps the R-3 refusal. An
unresolved tie is honest; a placement on the wrong circuit is not.

### S-1 (substantive) `response_rate` denominators ignore sampling

A change-only CT (many channels publish only on change) is present in some
observations, not others. "Responded at every reading it had" is scored as if it
failed the readings it never saw:

| sampling | confidence | `response_rate` |
|---|---:|---:|
| measured on every transition | 0.939 | 1.00 |
| measured on half the transitions, correct every time | 0.531 | 0.50 |

Same physical evidence, 2.4× confidence difference, driven purely by the
reporting cadence. **Fix:** divide by the transitions where the row was
*measured*, and let corroboration carry the sample-size penalty — that keeps
"thin evidence scores low" without punishing "quiet channel".

### S-2 (substantive) `specificity` rarely discriminates

In the cases that matter it is ≈1.00, because "no other row moved" is the normal
state, and the 0.5 offset means its total influence is only 2× (0.5 → 1.0):

| case | `specificity` |
|---|---:|
| fixture alone among 5 quiet rows | 0.94 |
| fixture alone, single CT install | 1.00 |
| fixture alone, main CT only | 1.00 |

It also cannot distinguish "genuinely alone" from "nothing else is metered".
R-5 (§8a) replaced its *size* comparison with a measured containment relation, so
it now discriminates exactly where it can be right — a row that contains another
— while staying at 1.00 in the quiet-house cases above. It is still not a
discriminator for "nothing else is metered", and it should not be described as
one.

### S-3 (minor) Unknown noise is treated as *very quiet*

`estimate_row_noise` returns `None` when a row has too little history. In the
ranking that becomes `sigma = SIGMA_FLOOR_W`, so an unestimated noisy row gets
*more* credit for random jitter. Measured: a 20 W-jitter row that never responds
scores 0.210 when its noise is unknown, versus not appearing at all when its
noise is correctly estimated at 12 W. Unknown must be conservative (large
sigma), never `0.5`.

### S-4 (minor) Garbage in is silently accepted

Negative `row_noise_w` is not rejected (`max(-5.0, 0.5)` → 0.5), `NaN`/`inf` CT
readings are dropped per-row rather than failing the observation, and
`row_noise_w=None` compresses the noise scale to the floor. All are defensible,
none is documented.

### S-5 (minor, data-path) A naive `datetime` raises

`correlate()` with an offset-naive `at` and a `now` raises `TypeError: can't
subtract offset-naive and offset-aware datetimes`. The engine's own path is
always aware, so this is only reachable from a hand-built observation — but it
is a crash rather than a skip, so it is worth one `astimezone`/rejection guard.

### S-6 (confirmed fine) Things that look like bugs and are not

* **Export power.** `-110 → -50` on a light turning on scores 0.654; `-50 → -110`
  produces no match. Direction is correct, which is what the "export stays
  negative" invariant needs.
* **Out-of-order observations.** `correlate` sorts by `(entity_id, at)`, so a
  reversed list gives an identical result.
* **Missing rows.** A row absent on one side is skipped, not read as a zero step
  (`_step` returns `None`); the entity's other rows still contribute.
* **Empty input, no rows, all rows absent, stale observations** all return an
  empty report without raising.
* **Zero-load devices** never match. `right == 0` excludes them, so a 0.5 W
  standby plug is silent rather than confidently wrong.
* **Domain filtering** (`binary_sensor.`, `climate.`, `sensor.`, no-dot ids) is
  applied before ranking and is counted in `skipped`, not silently lost.

### R-4 (open, not a defect) One row claiming every device

One row responding to 4 devices yields 4 matches at essentially equal
confidence (0.652–0.654), ordered by entity id. That is *correct* for a main
row — every device really is downstream of it — but it means a ranked list alone
cannot tell a main row from a dedicated circuit. Resolving that is the group /
containment work (§3b), not a scoring tweak.

### R-5 (blocker) `specificity` rewarded a container for being larger

Found by probing R-3's own fix. The tie marker fires only when two rows step by
*the same* watts. A parent row normally steps by **more**, because it contains
the child plus its siblings, so the tie never fires and the parent wins the
ranking outright. Measured at `0743fe2` with a fixture alone on `ct_child` at
15 W and a 30 W sibling switched on the same scene on `ct_parent`:

| row | conf | `typical_w` | strength | `specificity` | symmetry | corroboration |
|---|---:|---:|---:|---:|---:|---:|
| `ct_parent` | 0.783 | 45 | 1.000 | 0.667 | 1.000 | 0.865 |
| `ct_child` | 0.470 | 15 | 1.000 | **0.000** | 1.000 | 0.865 |

`specificity = 1 − other_median / typical_w` rewards being *bigger than the row
it is compared with*, which is the signature of a container, not of a specific
load:

* child: `typical=15`, peer (parent) `=45` → `1 − 45/15` clamps to **0.0**
* parent: `typical=45`, peer (child) `=15` → `1 − 15/45` = **0.667**

The child is exactly right and scores zero; the parent is wrong by 3× and scores
0.667. `strength`, `symmetry` and `corroboration` are identical for both rows, so
this is the **only** differentiating term — and it is inverted. No calibration
fixes an inverted comparison: `plan_placements` placed **45 W on a 15 W fixture**,
on the parent row. That is over-attribution — not the nested double count R-3
prevents, but the same class of wrong number.

**Fix — specificity scores what the row does *not* contain.** The tie is
generalised into a *containment relation*, measured the only way `correlate()`
can measure it (it sees watts and timestamps, never topology):
:func:`_contained_readers` reports, for each reader, the rivals whose steps it
**strictly** exceeded on every shared transition while both answered essentially
the same events (the existing `TIE_SHARE`). A row that is only sometimes larger
is an independent load sharing an edge, not a container, and is left to
`strength`. The term is then the unexplained share of the row's own step:

```
specificity = 1 − (contained_step × strength(contained)) / typical_w
```

with `1.0` when the row contains nothing. `strength(contained)` weights the
contained row's step by how sure the pooled evidence is that it is a real load, so
an unrelated flicker inside its own noise cannot make a neighbour look like an
ancestor.

The asymmetry is the fix. A row that contains nothing is fully specific; a row
that is itself *contained* is **not** penalised for its parent's extra watts,
because those are not its load. The old term penalised the smaller row by the
larger one's step, which is exactly backwards.

Measured after, same fixture:

| row | conf | `typical_w` | strength | `specificity` | contained |
|---|---:|---:|---:|---:|---|
| `ct_child` | 0.939 | 15 | 1.000 | **1.000** | — |
| `ct_parent` | 0.783 | 45 | 1.000 | 0.667 | `ct_child` |

`plan_placements` now places **15 W on `ct_child`**. The relation is carried on
the match as `SwitchMatch.contained_readers` (defaulted, plus the `is_container`
property), and `_ranked_payload` reports it, so a consumer can say *why* a row
ranked where it did instead of re-deriving it from raw watts.

Three guards, all pinned in `tests/unit/test_e6_containment_ranking.py`:

* **anti-flattening.** A row is only discounted by what a rival's step explains,
  and only that rival is required to answer the same events. The R-3 case of a
  60 W parent against a 15 W child still orders strictly and still places the
  parent (0.793 vs 0.523); a 60 W step against a 3 W trickle still places the
  60 W row (0.924 vs 0.747). The *smaller* row never wins by being small.
* **coverage is not containment.** A row that answered fewer transitions is
  weaker evidence, not a child, so a change-only channel cannot turn every
  complete row into a "container" (`TIE_SHARE`, shared with the tie).
* **a main row is still refused.** A whole-house row contains every branch, so it
  can legitimately rank first (measured: `ct_main` 0.917 vs a 6 W branch's 0.646
  on the same scene). `plan_placements` refuses it by role — "measures the whole
  installation" — and its 60 W total is never credited to the fixture.
* **the genuinely ambiguous case refuses.** A sibling *inside* measurement
  tolerance (15 W fixture on the child, 17 W on the parent) is not a measurable
  containment, so it stays a tie: both rows score 0.939, neither is marked as a
  container, and `plan_placements` refuses with "moved identically … cannot tell
  which of them carries the load". Placing either would be a guess, and placing
  the parent's 17 W would credit the sibling to this fixture (HB §18).

Two values are deliberately *not* changed: `tied_with` (the equal case, still the
consumer's hard gate) and the planner's `ROLE_MAIN` refusal. R-5 adds a relation,
it does not weaken either guarantee.

### R-6 (blocker) A containment measured from watts alone inverts a sibling scene

Found by probing R-5's own fix, from the other end of the same relation. R-5 reads
a row that stepped strictly more than another on every shared transition as its
*container* and penalises it, which is right for a hierarchy but assumes one was
observed. `correlate()` has only watts and timestamps, so two **independent branch
circuits switched by one scene** produce exactly that relation: the larger row
stepped by more every time. Because a container is penalised, `specificity` then
always prefers the smaller row. Measured for a fixture that is a 60 W device on its
own circuit `ct_own` plus an unrelated 20 W load on `ct_other`, both switched by
the same scene:

| commit | row | conf | `typical_w` | placed |
|---|---|---:|---:|---|
| `0743fe2` (before R-5) | `ct_own` | 0.783 | 60 | `ct_own` 60 W — correct |
| `96b2766` (after R-5) | `ct_other` | 0.939 | 20 | `ct_other` 20 W — **regression** |

Both rows answer every transition, `strength` 1.000, `symmetry` 1.000,
`corroboration` 0.865, and the larger steps by exactly 3× the smaller. R-5 credits
the smaller row `specificity` 1.000 and the larger 0.667, so the ranking
confidently places **20 W on a 60 W fixture**. That is R-5's own defect inverted:
before, the container was credited a sibling's watts; now the sibling is credited
the fixture's circuit.

This is not the same case as R-5's, and the difference is measurable rather than
assumed. R-5's 45/15 fixture and R-6's 60/20 fixture are the same *relation*
(one row 3× the other, both answering every transition), so no rule over the
relation alone can separate them; the useful question is which side of the
relation is a real rival.

**Fix — a containment is open only when the contained row is credible.** The
relation itself is unchanged: `_contained_readers`, `specificity` and every score
stay exactly as R-5 left them, and that is pinned by
`test_e6_containment_ranking.py`. What is new is one *corroboration* test, run once
per relation, over two conditions that read no role, entity id or size:

* **a chain corroborates.** `main` > subpanel > branch is three or more readers in
  a consistent strict order — the shape summing loads produces and a two-circuit
  scene cannot. A relation inside a component with such a path is a real hierarchy,
  so R-5's ranking stands and the smallest carrying branch is placed.
* **the contained row must be a rival at all.** A step the evidence does not stand
  behind is noise inside its container, not a second hypothesis. Compared with
  :data:`CONTAINMENT_RIVAL_FLOOR` (0.75, the planner's own auto-place floor — "this
  row's step, on its own, would be worth placing", declared in both modules because
  the dependency runs `disaggregation → correlation` and pinned equal by a test):

  | fixture | contained row | `strength` | above the bar? |
  |---|---|---:|---|
  | R-6 60/20 lock-step @1σ | 20 W | 1.0000 | yes, by 0.250 |
  | R-5 45/15 lock-step @1σ | 15 W | 1.0000 | yes, by 0.250 |
  | 60 W row vs 3 W trickle @2σ | 3 W | 0.6321 | no, by 0.118 |
  | independence 60/15 @10σ | 15 W | 0.3935 | no, by 0.357 |
  | 120/15 child @8σ (nearest neighbour) | 15 W | 0.7904 | yes, by 0.040 |

What survives both filters is **total lock-step containment of two credible rows**,
and only there is the pair ambiguous: `SwitchMatch.containment_open` is set on both
ends, plus `contained_by` as the relation read in the direction a consumer needs
(the top-ranked row is normally the smaller one, and `contained_readers` says
nothing about it). `identifiable` is `False`, and `plan_placements` refuses before
the floor with a sentence that names both rows and reports the *measured* evidence
("stepped by different amounts … either a parent circuit that carries this one or
two independent circuits switched together") rather than R-3's "moved identically",
which would be untrue here. `confidence_vector_for_match` reports
`identifiability=None` (HB §18, DEC-19). A refusal with a truthful reason is the
same first-class outcome R-3 established for a tie and the gate path's
`ambiguous_rows`; R-6 adds no third mechanism. R-3's "moved identically" sentence
is kept for the equal-steps case, because it is *true* there and false here — two
situations, two sentences, one refusal path.

Declared roles settle what watts cannot, and are read only by the planner, never by
the kernel: a `main`/`panel_feed` row is never a row a fixture sits on, so removing
it from an open pair leaves the branch, which is placed at its own step; the main
row itself is refused by the existing role gate and its total is never credited.

Measured after, on the R-6 fixture:

| row | conf | `typical_w` | `specificity` | `containment_open` | `identifiable` | placed |
|---|---:|---:|---:|---|---|---|
| `ct_other` | 0.939 | 20 | 1.000 | True | False | — |
| `ct_own` | 0.783 | 60 | 0.667 | True | False | — |

`plan_placements` refuses and names both rows. The cases that now refuse instead of
placing are exactly those where a contained row carries a credible step and no
chain corroborates the relation:

* R-6's own fixture — a 60 W device on `ct_own` beside a 20 W scene-mate
  (`ct_other` strength 1.000), which placed 20 W before;
* R-5's fixture in `test_e6_containment_attribution.py` and
  `test_e6_containment_ranking.py` — 45 W over 15 W (strength 1.000), which placed
  the child's 15 W before. It is the same relation as R-6's fixture, so treating it
  differently would require reading names or sizes (constraint: no scenario
  knowledge);
* a contained step between the bar and 1.0, e.g. a 15 W child on an 8σ row
  (strength 0.790), which placed the 120 W container before. The margin is 0.040,
  disclosed here as the narrowest in the fixture set.

Everything else is unchanged, measured in `test_e6_containment_ambiguity.py`:
single-CT installs, a scene with one distinguishing transition, a `main` > sub >
branch chain, a `main` + branch pair (resolved by declared role), a 60 W row
against a quiet neighbour, a 60 W row against a 3 W trickle (contained strength
0.632, below the bar), and the independence fixture (60 W parent over a 15 W child
on a 10σ row, contained strength 0.394) all still place, the last on the parent at
60 W with both rows `identifiable`.

---

## 9. Implementation order

0. **Landed — R-1, R-2, R-3 and S-1/S-3/S-4/S-5.** R-1 replaced the per-sample
   floor with an aggregate-significance test; R-2 shares
   `_independent_transitions` / `_count_pairs` with the gate path; R-3 expresses
   an honest tie (`SwitchMatch.tied_with`) instead of breaking it on a string
   comparison, and `plan_placements` refuses to place a tied match. R-3's marker
   is the mechanism §3b reuses, as planned. **R-5** then replaced the
   size-comparison in `specificity` with a measured *containment* relation
   (`SwitchMatch.contained_readers`): a row that strictly contains another on the
   same transitions is an ancestor, not the load, and is discounted by what the
   contained row explains. The tie is the equal case and containment the superset
   case of the same relation, so §3b builds on one notion, not two. **R-6** then
   made a bare lock-step pair *open* when the contained row is itself credible:
   totals are compared with the auto-place floor, a relation inside a chain of
   three or more rows is corroborated and R-5's ranking stands, and an open pair is
   refused by `plan_placements` with both rows named. A contained step the evidence
   does not stand behind is noise inside its container, not a rival, so it creates
   no ambiguity.
1. `correlate()` had already landed (additively) returning ranked `matches` from
   `_rank_matches()` while `candidates` / `unresolved` keep the gate output
   byte-identical.
2. Hoist `_co_toggle_groups` out of `group_fit` into a shared pure helper; tag
   `SwitchMatch.group_id`; implement §3a pooling.
3. Rewire `plan_placements` to consume the ranked list with one auto-place floor.
4. Map components into `ConfidenceVectorV3` in `mapping/projection.py` (tests
   only if the projection already carries them).
5. §3b group-bounded reader restriction, after OPEN-3.
