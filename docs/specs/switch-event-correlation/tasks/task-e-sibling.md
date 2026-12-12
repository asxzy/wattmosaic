# Task E — Containment inferred from watts alone must not invert a sibling scene

You are working in the WattMosaic repo at `/Users/asxzy/src/wattmosaic` on the
`main` branch, starting from commit `21414f4`. Read
`/Users/asxzy/src/wattmosaic/CLAUDE.md` first — its invariants are correctness,
not style.

## Where the work stands

Four tasks have landed and are verified:

- A (`4b45598`): aggregate strength replaces the per-sample floor.
- C (`8d1c4e2`): `plan_placements` consumes `report.matches`, floor 0.75.
- B (`0743fe2`): retry bursts collapse; `SwitchMatch.tied_with` expresses a tie.
- D (`96b2766`): `specificity` became a *measured containment* term
  (`_contained_readers`, `_containment_specificity`) instead of a size ratio, so
  a parent that carries a child plus a sibling no longer outranks the child.

Task D fixed the case it was given. **It also introduced a regression**, which is
this task.

## The regression

`correlate()` has only watts and timestamps — no topology. Task D's containment
relation is inferred purely from watts: "this row stepped strictly more than that
one on every shared transition". That is correct for a genuine hierarchy
(main > subpanel > branch), but **two independent branch circuits switched by one
scene are indistinguishable from a parent/child pair.** The bigger row "contains"
the smaller, and because a container is penalised, the term now *always prefers
the smaller row*.

Measured before and after Task D, for a fixture that is a 60 W device on its own
circuit `ct_own`, plus an unrelated 20 W load on `ct_other`, both switched by the
same scene:

```
0743fe2 (before D)   ct_own   0.783  60 W  -> placed ct_own   60 W   correct
96b2766 (after D)    ct_other 0.939  20 W  -> placed ct_other 20 W   regression
```

The ranking now confidently places **20 W on a 60 W fixture**. That is the same
class of wrong number as the original defect, only inverted: before, the
container was credited the sibling's watts; now the sibling is credited the
fixture's circuit.

`tests/unit/test_e6_sibling_scene_attribution.py` is the RED contract (already
committed, one test failing). Do not edit it.

## What to do

Keep Task D's genuine win (a true hierarchy must still place on the smallest
branch that carries the fixture — the second test in the RED file asserts that
and already passes) while removing the sibling-scene inversion.

The crux: **from watts alone you cannot tell "parent/child" from "two independent
circuits on one scene".** So any rule that confidently picks one of them is
guessing. The repository's answer for indistinguishable evidence is already
established in this codebase — copy it, do not invent a third mechanism:

- `SwitchMatch.tied_with` / `identifiable` (Task B) is how an indistinguishable
  pair is *expressed*; `plan_placements` refuses a tied match and names both
  rows, and `confidence_vector_for_match` reports `identifiability=None` (DEC-19,
  HB §18). A refusal with a truthful reason is a first-class outcome here.
- The gate path answered `ambiguous_rows` for the same situation.

So the likely shape (you own the design): when a containment relation cannot be
*corroborated* as a real hierarchy, do not let it decide a winner — mark the
pair and refuse. Consider what distinguishes a genuine hierarchy from a scene in
the evidence you actually have:

- A hierarchy usually has **more than two** rows in a chain, and the ratios are
  consistent with summing loads.
- A scene has rows that move together with **no** containment-consistent
  ordering, or the "container" is not uniformly larger by a stable margin.
- A `main`/`panel_feed` row is identified by **role**, which the planner already
  knows — that is real topology, and it may be the only trustworthy anchor.

Do not over-fit to these examples. The requirement is: **do not confidently
attribute one circuit's watts to a fixture on another.**

Whatever you choose, it must satisfy:

1. **The sibling scene is not confidently mis-placed.** A 60 W fixture with a
   20 W scene-mate must either place ~60 W on `ct_own`, or place nothing and
   refuse with a truthful reason. Placing 20 W fails.
2. **The true hierarchy still places the smallest carrying branch** (the second
   RED test, currently green — keep it green).
3. **The one-CT one-device case keeps working** (`test_e6_single_ct_single_device.py`).
4. **A main row is still never placed on** (role-based refusal).
5. **Every existing E6 file keeps passing**: `test_e6_ranking_kernel.py`,
   `test_e6_ranking_independence.py`, `test_e6_ranking_input_hygiene.py`,
   `test_e6_containment_attribution.py`, `test_e6_containment_ranking.py`,
   `test_e6_placement_floor.py`, `test_switch_correlation_confidence.py`.
6. **No new false confidence.** If a change makes some case refuse that used to
   place, that is acceptable *only* when the evidence genuinely cannot separate
   the rows — say which cases and why in the report. If a change makes the
   common single-CT install refuse, that is a failure.
7. Absent is `None`, never 0 (HB §18). Do not fabricate a number.

## Constraints

1. `correlate()`'s signature stays. `SwitchMatch` keeps its fields; defaulted
   additions are fine, removals/renames are not.
2. No scenario knowledge (`test_z3a_no_scenario_names.py`). Derive from declared
   values, never from an entity id or a load size.
3. Python 3.11 compatible; dataclass defaults must be hashable.
4. `ruff check engine tests` clean. Note: `import pytest` followed by a blank line
   then a first-party import trips `I001` in this repo — keep imports contiguous.
5. Put new tests in a **new** file `tests/unit/test_e6_containment_ambiguity.py`.
   The RED contract file is yours to satisfy, not to edit.
6. Update `docs/specs/switch-event-correlation/design.md` §8a: add the measured
   regression and what you changed, in the same style as R-1…R-5. Task D called
   this R-5; number yours R-6.

## Definition of done

- `tests/unit/test_e6_sibling_scene_attribution.py` passes in full.
- Every file listed in requirement 5 passes.
- Full `tests/unit` shows no new failures. (`tests/simulation/test_real_topology.py::test_absent_estimates_are_none_not_zero`
  is pre-existing red and not yours.)
- `ruff check engine tests` clean.
- New tests in your own file that fail before the fix and pin: the sibling scene
  not being mis-placed, the hierarchy still placing correctly, and the honest
  refusal carrying a truthful reason.

## Report back

- The exact change and the measured before/after for the sibling scene, as
  numbers (confidence, typical_w, placed reader).
- How you now distinguish (or decline to distinguish) a hierarchy from a scene.
- **Every case that now refuses instead of placing** — the full list, with why
  the evidence cannot separate it. This is the main risk of this change and I
  need it stated explicitly, not summarised.
- Confirmation the one-CT one-device case still places.

Commit in Conventional Commits, e.g.
`fix(correlation): refuse an unsupported containment instead of preferring the smaller row`.
