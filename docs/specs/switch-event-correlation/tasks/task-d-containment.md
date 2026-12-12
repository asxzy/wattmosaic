# Task D — A containing parent row must not outrank the child that carries the load

You are working in the WattMosaic repo at `/Users/asxzy/src/wattmosaic` on the
`main` branch, starting from commit `0743fe2`. Read
`/Users/asxzy/src/wattmosaic/CLAUDE.md` first — its invariants are correctness,
not style.

## Where the work stands

Three tasks have landed:

- A (`4b45598`): aggregate strength instead of a per-sample floor; `response_rate`
  divides by measured transitions; unknown noise is a conservative bound.
- C (`8d1c4e2`): `plan_placements` consumes `report.matches` with
  `AUTO_PLACE_FLOOR = 0.75`; one CT + one device + one toggle places correctly.
- B (`0743fe2`): retry bursts collapse to one event; `SwitchMatch.tied_with`
  expresses a *tie* between rows that stepped by the same watts, and the planner
  refuses a tied match.

R-1, R-2, S-1, S-3 are fixed and verified. **This task is the residual case that
ties do not cover.**

## The defect (new — not in the design doc's §8a, found by probing §8a's own fix)

`tied_with` fires only when two rows step by *the same* watts. A parent row
normally steps by **more**, because it contains the child plus its siblings. So
the tie marker never fires and the parent wins the ranking outright.

Measured at `0743fe2`, with a fixture alone on `ct_child` drawing exactly 15 W
and a 30 W sibling switched by the same scene on `ct_parent`:

```
row         conf   typ_w   strength  specificity  symmetry   corrob
ct_parent  0.783      45      1.000        0.667     1.000    0.865
ct_child   0.470      15      1.000        0.000     1.000    0.865
```

End to end, `plan_placements` **places 45 W on a 15 W fixture**, on the parent
row. That is over-attribution: not the nested double count `tied_with` prevents,
but the same class of wrong number.

### Root cause

`specificity = 1 - other_median / typical_w` (in `_rank_matches`). It rewards
being *bigger than the row it is compared with*, which is the signature of a
**container**, not of a specific load:

- child: `typical=15`, peer (parent) `=45` → `1 - 45/15` clamps to **0.0**
- parent: `typical=45`, peer (child) `=15` → `1 - 15/45` = **0.667**

The child is exactly right and scores zero; the parent is wrong by 3x and scores
0.667. It is the **only** differentiating term — `strength`, `symmetry` and
`corroboration` are identical for both rows. So a row that contains every child
is structurally favoured, and no amount of calibration fixes an inverted
comparison.

## What to do

`tests/unit/test_e6_containment_attribution.py` is the RED contract (already
committed). Two of its three tests fail. Do not edit it.

Make the child win, without breaking any of the following. Note there is no
parent/child topology available inside `correlate()` — it sees only watts and
timestamps — so **do not try to read topology**. The evidence you have is that a
row's step is strictly larger than another row's on the *same* transitions while
both answered them all.

Consider (you own the design, these are directions, not a spec):

- **Make `specificity` non-punishing for a smaller row.** "Others moved less than
  me" is not evidence of specificity; it is evidence of an ancestor. A term that
  can only fall when a peer moved *more* cannot prefer a container. This is the
  minimal, well-motivated fix.
- **Generalise the tie into containment.** When one row's steps strictly contain
  another's on every transition and both answered identically, the smaller row is
  the specific one — that is a containment relation, and §3b already wants this
  notion. `tied_with` covers the equal case; containment covers the superset
  case. Do not duplicate §3b's future work, but do not leave the superset case
  scoring the parent higher than the evidence supports.

Whatever you choose, it must satisfy:

1. **The child that carries the load outranks its containing parent**, and the
   planner places ~`FIXTURE_W`, never the parent's total.
2. **A genuinely unequal pair still orders by evidence.** Two independent readers
   on *different* rows that both move must keep a strict, sensible order — do not
   flatten everything or make the smallest row always win. A whole-house main row
   must not be the preferred placement for every fixture.
3. **`tied_with` keeps working** and its existing tests keep passing.
4. **The one-CT one-device case keeps working** (`test_e6_single_ct_single_device.py`)
   and so does every kernel test.
5. **A main row is still never placed on.** `plan_placements` already refuses
   `ROLE_MAIN`; do not weaken it. If your change makes a main row rank first for
   an ordinary fixture, verify the planner refuses it and say so.
6. Absent is `None`, never 0 (HB §18). Do not fabricate a number where the
   evidence does not identify a row — refusing with a truthful reason is a valid
   outcome for the genuinely ambiguous case.
7. Nested CTs are never double counted.

## Constraints

1. `correlate()`'s signature stays. `SwitchMatch` keeps its fields; you may add
   defaulted fields (e.g. a containment marker) but not remove or rename any.
2. No scenario knowledge (`test_z3a_no_scenario_names.py`).
3. Python 3.11 compatible; dataclass defaults must be hashable.
4. `ruff check engine tests` clean.
5. Put new tests in a **new** file `tests/unit/test_e6_containment_ranking.py`
   (the RED contract file is separate and yours to satisfy, not to edit).
6. Update `docs/specs/switch-event-correlation/design.md` §8a with what you
   measured and what you changed, in the same style as the R-1/R-2/R-3 entries.

## Definition of done

- `tests/unit/test_e6_containment_attribution.py` passes in full (both failing
  tests).
- Every pre-existing E6 file passes: `test_e6_ranking_kernel.py`,
  `test_e6_ranking_independence.py`, `test_e6_ranking_input_hygiene.py`,
  `test_e6_single_ct_single_device.py`, `test_e6_placement_floor.py`,
  `test_switch_correlation_confidence.py`.
- `test_placement_discovery.py`, `test_discover_placements.py`,
  `test_auto_placement_mapping_edges.py` pass.
- Full `tests/unit` shows no new failures. (`tests/simulation/test_real_topology.py::test_absent_estimates_are_none_not_zero`
  is pre-existing red and not yours.)
- New tests in your own file that fail before the fix and pin: the containment
  case, the anti-flattening guard, and a main row still being refused.

## Report back

- The exact term you changed and the before/after for the nested pair, as numbers.
- Why a container can no longer be favoured, in one sentence.
- What you did about the genuinely-ambiguous case (place / refuse / tie).
- Confirmation that a whole-house main row still cannot be placed for an ordinary
  fixture, with the measurement that shows it.

Commit in Conventional Commits, e.g.
`fix(correlation): stop rewarding a container row for being larger`.
