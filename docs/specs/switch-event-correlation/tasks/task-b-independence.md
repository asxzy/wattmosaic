# Task B (rev 2) — Independence (R-2) and containment (R-3) in the ranking

You are working in the WattMosaic repo at `/Users/asxzy/src/wattmosaic` on the
`main` branch, starting from commit `4b45598`. Read
`/Users/asxzy/src/wattmosaic/CLAUDE.md` first — its invariants are correctness,
not style.

## What has already landed (do not redo, do not fight)

Task A has landed the kernel's statistical shape in
`engine/wattmosaic_engine/ingestion/correlation.py`:

- R-1: the per-sample `2.5 * sigma` floor is gone. Response is now aggregate —
  `_aggregate_strength(steps, sigma)` pools expected-direction steps as
  `z = mean_step * sqrt(n) / sigma`, mapped through
  `1 - exp(-(z / STRENGTH_SIGMAS)^2)`. `typical_w` is the uncensored median.
- S-1: `response_rate` divides by `measured_transitions`, a new defaulted field
  on `SwitchMatch`.
- S-3: `_row_sigma` maps absent/negative sigma to `UNKNOWN_ROW_SIGMA_W = 25.0`.
- S-4/S-5: non-finite sigma raises; non-finite readings are missing readings;
  naive timestamps are skipped into `skipped["naive_timestamp"]`.

So `_rank_matches` has already been restructured. **Your job is the two
remaining defects**, which are still live at `4b45598` — I verified both just
now:

```
one genuine cycle                                 0.834   (corroboration 0.632)
one ON report x4 in 3 s                           0.963   (corroboration 0.918)
on/off/on within 2 s (flicker)                    0.900   (corroboration 0.777)

nested parent+child, identical movement:
  [('ct_main', 0.4172), ('ct_sub', 0.4172)]        <- tie broken by string order
```

## R-2 — a retry burst or a flicker outranks one genuine physical event (blocker)

The gate path collapses transitions within `MIN_PAIR_GAP_S` and counts **pairs**
via `_count_pairs`; the ranking path does neither and counts **edges**. One
physical event reported twice outranks one physical cycle. A HAP/Zigbee retry
burst is normal, so this is a live path, not a synthetic one. One cycle also
contributes `corroboration = 0.632`, crediting it as *two* independent
corroborations when it is one measurement.

**Fix:** reuse the existing `MIN_PAIR_GAP_S` filter and `_count_pairs` helper on
the ranking path. Do not reimplement them — share them, so the gate path and the
ranking path cannot drift apart. Both already exist in this module.

## R-3 — the ranking cannot express "these rows moved together" (blocker)

With a parent and child CT (`ct_main` ⊃ `ct_sub`) and one load on the child, both
rank **identically at 0.4172** and `matches[0]` is the alphabetically first —
`ct_main`. A consumer taking the top match places the load on the parent row,
which is the nested-CT double count the repo forbids. The gate path answered
`ambiguous_rows`; the ranking answers with a confident-looking tie it silently
breaks on a string comparison.

**Note:** Task C has landed and `plan_placements` now consumes `matches` top-1,
so this is no longer theoretical — a real nested install will currently place a
load on the parent row.

**Fix direction:** a tie is itself evidence of non-identifiability. Either emit
the tie explicitly (equal confidence plus an explicit non-identifiable marker
the consumer must honour) or add a containment term so a row that is a strict
superset of another never outranks it. Design doc §3b needs the same mechanism;
do not solve it twice.

**The repository's invariants decide this, not taste:**
- Nested CTs are never double counted (CLAUDE.md invariants).
- A non-identifiable member gets `None`, justified bounds and a group — never a
  number; model priors are never bounds (DEC-19, HB §18).
- One event never promotes an edge past CANDIDATE (DEC-10). Containment is a
  ranking tiebreak, not a promotion.

Do **not** simply subtract a penalty that makes `ct_sub` always win: a parent and
child that move identically genuinely cannot be told apart from one event alone.
Express that honestly, and make the consumer's obligation explicit.

## Constraints — non-negotiable

1. **`correlate()`'s signature stays.** `SwitchMatch` keeps its existing fields;
   you may add fields **with defaults** (e.g. a containment/tie marker) but may
   not remove or rename any.
2. **Do not touch the aggregate-strength formula, `_row_sigma`, `response_rate`,
   or `typical_w`.** Task A owns those and its tests pin them. You are adding
   independence filtering and a containment tiebreak around them.
3. **`plan_placements` / `auto_placement.py` / `discovery_api.py` are Task C's
   and are already landed.** If R-3 requires a consumer change (e.g. the planner
   must refuse to place when the top match is a non-identifiable tie), make the
   *minimal* change needed and say exactly what and why. Prefer expressing the
   tie in `SwitchMatch` so the consumer's rule is obvious.
4. `tests/unit/test_e6_ranking_kernel.py` and
   `tests/unit/test_switch_correlation_confidence.py` must stay green. In
   particular `test_multiple_matches_ranked_by_confidence` asserts a *strict*
   ordering between genuinely unequal cases — keep it strict, so your containment
   term does not flatten everything into ties.
5. No scenario knowledge (`test_z3a_no_scenario_names.py`).
6. Python 3.11 compatible; dataclass defaults must be hashable.
7. `ruff check engine tests` must stay clean.

## What to deliver

Put your tests in a **new** file `tests/unit/test_e6_ranking_independence.py` so
they do not collide with the existing contract files. Write them first, observe
them fail, then fix. Each must pin one measured behaviour:

- one genuine cycle vs the same ON edge reported 4x in 3 s: the burst must not
  outrank the cycle.
- on/off/on within 2 s (flicker) vs two real cycles: the flicker must not win.
- `corroboration` counts physical pairs: one cycle < three cycles.
- nested parent+child identical movement: the tie is *expressed*, not broken by
  string order. Assert whatever honest form you chose, and assert that a
  consumer cannot silently take `ct_main` as a confident answer.
- two genuinely unequal readers still order strictly (the anti-flattening guard).

## Definition of done

- Your new test file passes, and every test in it failed before your fix.
- `tests/unit/test_e6_ranking_kernel.py`,
  `tests/unit/test_switch_correlation_confidence.py`,
  `tests/unit/test_e6_single_ct_single_device.py`, and
  `tests/unit/test_e6_placement_floor.py` all pass.
- Full `tests/unit` shows no new failures. (`tests/simulation/test_real_topology.py::test_absent_estimates_are_none_not_zero`
  is pre-existing red and not yours.)
- `ruff check engine tests` clean.

## Report back

For R-2 and R-3 separately: the measured before/after, the helper or field you
added, and the tests that pin it. For R-3, state exactly which honest
representation you chose, why, and what a consumer must do with a tie — including
whether you had to touch the planner, and if so, the minimal diff.

Commit in Conventional Commits, e.g.
`fix(correlation): collapse retry bursts and express nested-row ties`.
