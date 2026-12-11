# Task B — Independence (R-2) and containment (R-3) in the ranking

You are working in the WattMosaic repo at `/Users/asxzy/src/wattmosaic` on the
`main` branch. Read `/Users/asxzy/src/wattmosaic/CLAUDE.md` first — its
invariants are correctness, not style.

## Context

A confidence-ranked switch-to-CT path exists in
`engine/wattmosaic_engine/ingestion/correlation.py` (`_rank_matches`). Commit
`404a937` added RED tests. Task A is fixing the kernel's statistical shape
(R-1/S-1/S-3) in that same function, **concurrently with you**.

**To avoid collisions, branch from `main` and coordinate through file shape, not
through edits:** Task A may restructure the scoring loop. You must therefore keep
your changes *separable*: put each fix in its own small helper function and call
it from one place, so the merge is mechanical. Do not reformat `_rank_matches`
wholesale.

## The two defects you own

### R-2 — a retry burst or a flicker outranks one genuine physical event (blocker)

The gate path collapses transitions within `MIN_PAIR_GAP_S` and counts **pairs**;
the ranking path does neither, and counts **edges**. Measured on the landed code:

| input | confidence |
|---|---:|
| one genuine on+off cycle | 0.834 |
| one ON report delivered 4x in 3 s (row step repeated) | **0.963** |
| on/off/on within 2 s (flicker) | **0.900** |

One physical event reported twice outranks one physical cycle. A HAP/Zigbee retry
burst is normal, so this is a live path. One cycle also contributes
`corroboration = 0.632`, i.e. it is credited as *two* independent corroborations
when it is one physical measurement.

Verified on the **real** path too (`observations_from_history` collapses repeated
identical states, but a burst whose reports each carry a changed row reading
survives as `before == after` noise, and the pairing still yields a
non-independent sample).

**Fix direction:** reuse the existing `MIN_PAIR_GAP_S` independence filter and
`_count_pairs` helper on the ranking path. Do not reimplement them — share them,
so the gate path and the ranking path cannot drift apart.

### R-3 — the ranking cannot express "these rows moved together" (blocker)

With a parent and a child CT (`ct_main` ⊃ `ct_sub`) and one load on the child,
both rank **identically at 0.4172**, and `matches[0]` is the alphabetically
first — `ct_main`. A consumer taking the top match therefore places the load on
the parent row, which is the nested-CT double count the repo forbids. The gate
path answered `ambiguous_rows`; the ranking answers with a confident-looking tie
it silently breaks on a string comparison.

Reproduce it:

```python
nested = [
    O(entity_id=E, at=T0, was_on=True,
      before_w={"ct_main": 500.0, "ct_sub": 100.0},
      after_w={"ct_main": 560.0, "ct_sub": 160.0}),
    O(entity_id=E, at=T0+timedelta(minutes=10), was_on=False,
      before_w={"ct_main": 560.0, "ct_sub": 160.0},
      after_w={"ct_main": 500.0, "ct_sub": 100.0}),
]
# -> [('ct_main', 0.4172), ('ct_sub', 0.4172)]
```

**Fix direction:** a tie is itself evidence of non-identifiability. Either emit
the tie explicitly (equal confidence, bounded downstream) or add a containment
term so a row that is a strict superset of another never outranks it. The design
doc (§3b) needs the same mechanism, so do not solve it twice.

**Important — the repository's own invariants decide this, not taste:**

- Nested CTs are never double counted (CLAUDE.md, "Invariants that are
  correctness").
- A non-identifiable member gets `None`, justified bounds and a group — never a
  number, and **model priors are never bounds** (DEC-19, HB §18).
- One event never promotes an edge past CANDIDATE (DEC-10). Containment is a
  ranking tiebreak, not a promotion.

So: do **not** simply subtract a penalty that makes `ct_sub` win in all cases.
A parent and child that move identically genuinely cannot be told apart from
this event alone. Express that.

## Constraints — non-negotiable

1. **`correlate()`'s signature stays**; `SwitchMatch` keeps its existing fields.
   You may add fields **with defaults** (e.g. a containment/tie marker) but may
   not remove or rename any.
2. **Do not touch `plan_placements`, `auto_placement.py`, or `discovery_api.py`.**
   Task C rewires those.
3. **Do not touch the `MIN_RESPONSE_*` scoring formula, the per-sample floor, or
   `response_rate`.** Task A owns those in the same function; overlapping edits
   will conflict.
4. `tests/unit/test_e6_ranking_kernel.py` (Task A's territory) and
   `tests/unit/test_switch_correlation_confidence.py` must stay green. If your
   change breaks `test_multiple_matches_ranked_by_confidence`, that test is
   asserting a *strict* ordering between unequal cases; keep it strict.
5. No scenario knowledge (`test_z3a_no_scenario_names.py`).
6. Python 3.11 compatible.

## What to deliver

Add your tests to a **new** file `tests/unit/test_e6_ranking_independence.py` so
you do not collide with Task A. Write them first, observe them fail, then fix.
Each must pin one measured behaviour:

- one genuine cycle vs the same ON edge reported 4x in 3 s: the burst must not
  outrank the cycle.
- on/off/on within 2 s (flicker) vs two real cycles: the flicker must not win.
- `corroboration` counts physical pairs, so one cycle < three cycles.
- nested parent+child identical movement: the tie is *expressed*, not broken by
  string order — assert whatever honest form you chose (equal confidence with an
  explicit non-identifiable marker, or a documented containment ordering), and
  assert that a consumer cannot silently take `ct_main` as a confident answer.
- two genuinely unequal readers still order strictly (guard against the
  containment term flattening everything).

## Definition of done

- Your new test file passes; every test in it failed before your fix.
- `tests/unit/test_switch_correlation_confidence.py` passes in full.
- `tests/unit/test_e6_ranking_kernel.py`: your changes must not introduce new
  failures there. Note its state before and after in your report.
- `.venv/bin/ruff check engine tests` clean.
- Full `tests/unit` shows no new failures beyond what was red before you started.

## Report back

For R-2 and R-3 separately: the measured before/after, the helper you added, and
the tests. For R-3, state explicitly which honest representation you chose and
why, and what a consumer must do with a tie. If Task A's concurrent edit makes
your change non-separable, say so rather than reworking their code.

Commit in Conventional Commits, e.g.
`fix(correlation): collapse retry bursts and express nested-row ties`.
