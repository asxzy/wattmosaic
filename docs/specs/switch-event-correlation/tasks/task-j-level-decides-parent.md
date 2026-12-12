Task J: the LEVEL decides which tied row is the parent, not the id order.

## The defect (measured at `4e569e0`)

Task I made a declared parent/child pair place on the child — but only when the
child's endpoint id happens to sort *before* the parent's. The same physical
install, renamed, refuses. Measured via `plan_placements` (parent 2000 W, child
300 W, both stepping 60 W, declared `child_of={inner: outer}`):

```
parent=ct_main     child=ct_sub      ranked_first=ct_main     -> REFUSED
parent=ct_sub      child=ct_main     ranked_first=ct_main     -> 60 W on ct_main
parent=ct_a_outer  child=ct_c_inner  ranked_first=ct_a_outer  -> REFUSED
parent=ct_alpha    child=ct_zulu     ranked_first=ct_alpha    -> REFUSED
```

One of four spellings works. The user's case (`ct_main`/`ct_sub` is the obvious
naming) refuses.

**Cause.** `_prune_declared_ancestors` anchors on "the row the evidence ranked
first" — `next(item.ct_id for item in hypotheses if item.ct_id in survivors)`.
`correlate()` breaks an equal-confidence tie on `ct_id`, and an endpoint id has
no relation to depth. When the outer row sorts first, nothing is beneath it to
prune, so the pair falls through to the R-3 refusal.

**Why Task I thought that was forced.** Its docstring and its appended test both
assert "an equal-delta tie measures no direction, so a correct declaration and an
inverted one are indistinguishable". That premise is **wrong**, and the user
states the missing fact in the case itself:

> "Parent current ALWAYS larger than child."

That is a statement about the row **level**, not the delta. The parent reads
2000 W and the child 300 W at every instant — before the toggle, during it, and
after. Every `EntityObservation` already carries those levels in `before_w` /
`after_w`, and `plan_placements` already receives `observations`.

## What the two facts each buy

Neither is sufficient alone, and that is the key constraint:

- **The declaration** says *these two rows are nested* (a parent/child edge, not
  two independent circuits). Without it, two branch circuits switched by one
  scene also differ in level, so level alone would call a sibling scene a
  hierarchy — that is the R-6 guard, and it must keep refusing.
- **The level** says *which of the nested pair is outer*. Without it, an
  equal-delta tie cannot distinguish a correct declaration from an inverted one,
  which is exactly the defect above.

So: a declared pair whose levels order it one way is a hierarchy and places on
the deeper row; a declared pair whose levels contradict the declaration is not
evidence and refuses.

## What to change

1. **Give `_prune_declared_ancestors` the levels.** It needs the observation
   levels per reader, not just `hypotheses`. Add a parameter carrying "the
   measured level (or a robust representative) of each candidate row", or pass
   `observations` and compute it inside with a helper. Only the tie path and the
   containment-anchor path need it.

2. **Decide the direction from the level, then prune.** For the tied rows, order
   them by measured level: the row that reads **higher at every shared
   observation** is the candidate outer row. A declared ancestor must be that
   outer row — i.e. prune only when the declaration and the level agree. Concretely:

   - if the levels are unambiguously ordered (one row higher on **every**
     observation both rows report, at both edges — use the same kind of
     tolerance discipline the rest of the module uses; a difference within noise
     is *not* an ordering) **and** the declared ancestor is the higher row:
     prune it, place on the deeper row at its own `typical_w`;
   - if the declaration contradicts the levels (the declared ancestor is the
     *lower* row): do **not** prune. The pair keeps the R-3 refusal;
   - if the levels do not order the two rows at all (equal levels, or overlapping
     across observations): keep today's behaviour, i.e. prune only from the row
     the ranking chose, so no new case is placed on a guess.

3. **Keep the existing guarantees exactly.**
   - No declaration → R-3 refusal verbatim ("moved identically"). Level alone
     must never nest a pair.
   - Inverted declaration → refusal (now justified by the levels contradicting
     it, not by "the ranking chose the outer row").
   - Every declared ancestor of the pairing must still be pruned transitively
     (`root > parent > child` → deepest row). The level rule decides *which row
     is deepest*; it does not replace the transitive walk.
   - Only the surviving row's own `typical_w` is ever credited.

4. **The open-containment anchor (`_anchored_by_role`) is unchanged for this
   task.** Its direction is already measured (a row that stepped *more* contains
   the other), so it does not have the equal-delta problem. Do not add a level
   test there unless a test requires it.

5. **Document the rule.** `_prune_declared_ancestors`'s docstring currently
   argues the level cannot help; rewrite that section to state the real rule
   (declaration = nested, level = direction, inverted = refusal). Update the
   design §8a table: replace the row that says "outer row ranked first →
   refusal" with the level rule, and say plainly that this replaced Task I's
   id-order dependence.

## THE RED contract (committed at `4e569e0`, do not weaken)

`tests/unit/test_e9_parent_child_ct.py` — **1 failed, 9 passed**.

Failing, must pass:

- `test_the_level_settles_the_tie_whatever_order_the_ids_sort_in` — four
  spellings of one install, all must place 60 W on the **child**:
  `ct_main`/`ct_sub`, `ct_sub`/`ct_main`, `ct_a_outer`/`ct_c_inner`,
  `ct_alpha`/`ct_zulu`. Two of these refuse today; all four must pass after.

Passing guards, must keep passing:

- `test_two_unrelated_rows_that_move_together_still_refuse` — **the most
  important guard.** No declaration → R-3 refusal, "moved identically" verbatim.
  This is what stops the level rule from becoming "the bigger row is the parent".
- `test_an_inverted_declaration_is_refused_by_the_level` — the larger row
  declared as the child refuses. **This is the new counterpart**: it must refuse
  for the level reason while the correct orientation *places*, which is exactly
  what Task I could not do.
- `test_declaring_the_wrong_row_as_parent_does_not_let_the_wrong_row_place`
  (kept, textual R-3 assertion).
- `test_one_undeclared_rival_keeps_an_open_pair_ambiguous` — one declared edge
  must not resolve every rival; an undeclared larger row keeps the pair
  ambiguous ("stepped by different amounts").
- `test_a_device_on_a_declared_child_places_on_the_child_not_the_parent`,
  `test_the_parents_watts_are_never_credited_as_a_second_device`,
  `test_a_parent_carrying_a_sibling_still_places_on_the_child_at_its_own_delta`,
  `test_a_device_alone_on_a_child_is_placed_with_no_tie_involved`,
  `test_a_three_reader_chain_places_on_the_deepest_row`.

Additionally, `tests/unit/test_e9_declared_wiring.py` (Task I's) must stay green.

## Constraints

- **Additive only.** `correlate()`, `SwitchMatch`, `tied_with`, `containment_open`
  and every score stay untouched. The kernel stays topology- and level-agnostic
  *for scoring*; the level is a planning input, not a ranking input.
- The full `tests/unit` suite must stay green: today **2692 passed, 4 skipped**
  plus your newly-passing test. `tests/integration`, `tests/end_to_end`,
  `tests/acceptance` (851 passed) green; `ruff check engine tests` clean;
  `check_panel`/`check_secrets`/`check_release`/`check_hacs` clean;
  `data/schemas` unchanged.
- Python 3.11.
- No scenario knowledge: no entity names, no device classes, no literal CT names
  in engine code. The rule reads declared edges, measured deltas and measured
  levels only.
- Cite design §8a R-3/R-6, CLAUDE.md's nested-CT invariant ("nested CTs are
  never double counted"), and note that this supersedes Task I's id-order
  dependence.

## Report

Give before/after with numbers:

1. The four spellings: parent, child, which row ranked first, and the placed row
   and watts for each, before and after.
2. Inverted declaration (larger row declared as child): refused, with the reason.
3. No declaration, equal deltas: still refused with "moved identically".
4. Sibling scene (two independent branch rows, one scene, no declaration):
   still refused — confirm the level rule did not nest them.
5. `root > parent > child` chain: places on the deepest row, and say which row
   the level rule identified as deepest.
6. A case where the two rows' levels are **equal** (or overlap): say what happens
   and confirm nothing new was placed on a guess.
7. Full `tests/unit` total, the other suites, and `ruff`.

If any guard stops refusing, stop and say so rather than widening the rule.
