Correction to my decision. The contradiction you found is real, and it is mine: item 1 ("refuse a lock-step bare pair") and item 4 ("`test_genuinely_unequal_readers_still_order_strictly` must keep placing the parent") cannot both hold as written, because that test's fixture IS a lock-step bare pair. You were right to stop.

I have now proven the resolution, and it does **not** require touching that test.

## The forbidden test passes unchanged at baseline

I ran its own fixture against `bcc1ddc` (pre-Task-E engine) using the test's own helpers:

```
ct_parent  conf=0.7933  strength=0.9997
ct_child   conf=0.5234  strength=0.3935
parent.identifiable = True ; child.identifiable = True
placed: [('ct_parent', 60)]
```

Every assertion in the original test holds, including `identifiable is True` for both rows and the 60 W parent placement. So Task E's edit to that file was **unnecessary**, not forced. Restore it to its original content (`git show bcc1ddc:tests/unit/test_e6_ranking_independence.py`). Do not amend it.

## Why it is not the same case as Task D/E

The fixture differs in a way I failed to use: the child's 15 W sits on a 10 sigma row, so `strength` collapses to 0.3935. **A contained row whose own step is not established as a load is not a rival at all** — it is noise inside the container. The container then legitimately wins, and there is nothing to be ambiguous about.

The 45/15 and 60/20 fixtures put the contained row at `strength` 1.000: that row *is* a credible load on its own, so two defensible answers exist.

Measured (2 cycles, `_aggregate_strength`):

| fixture | contained row | strength |
|---|---|---|
| D 45/15 @1sigma | child 15 W | 1.0000 |
| E 60/20 @1sigma | other 20 W | 1.0000 |
| rank 45/15 @1sigma | child 15 W | 1.0000 |
| 60 W vs 3 W trickle @2sigma | trickle 3 W | 0.6321 |
| **independence 60/15 @10sigma** | **child 15 W** | **0.3935** |

So the discriminator is **credibility of the contained row**, not row count and not name.

## The rule I want

An uncorroborated containment is *open* only when **both** hold:

1. it is a bare pair — no chain of three or more rows corroborates it (your existing `_has_chain` condition); and
2. the contained row's own step is credible as a load — `credibility[inner]` at or above `AUTO_PLACE_FLOOR` (0.75). That bar is the repo's existing "credible enough to place" threshold, reused as a *measurement* threshold: "this row's step, on its own, would be worth placing." Use the constant, do not introduce a second magic number, and do not tune it to a fixture.

A contained row below that bar is noise inside its container, so containment is not open, and the container places its own measured step. That is what makes the forbidden test pass **unmodified**.

Note on ordering: `containment_open` needs `credibility`, which in `_rank_matches` is currently computed *after* the containment block. Reorder so credibility exists before the relation is judged — it only reads `measured_rows`, so it can move up.

## What the planner must still do

Keep the refusal for an open pair, naming both rows, and keep `_anchored_by_role`: a declared `main`/`panel_feed` row settles the relation in both directions. A `main` row is refused by the existing role gate; a branch inside a declared main row is placed at its own step.

## Verify and report, with numbers

Predicted outcomes of the rule above (I measured each against the current tree):

| case | expected |
|---|---|
| single-CT one device | place |
| `main` + `branch` (2 rows) | place branch 40 W |
| `main` > `sub` > `own` chain | place `ct_own` 20 W |
| 60 W vs quiet neighbour | place 60 W |
| 60 W vs 3 W trickle | place 60 W |
| 120 W / 15 W @8 sigma (child strength 0.790) | scoring unchanged, `matches[0]` = parent |
| D 45/15 lock-step | refuse, both rows named |
| E 60/20 lock-step scene | refuse, both rows named |
| independence 60/15 @10 sigma | **place `ct_parent` 60 W**, both `identifiable is True` |

Run these and give me the actual numbers. Report the full list of cases that refuse instead of placing, and the margin from the 0.75 bar to the nearest fixture on each side (the trickle at 0.6321 below, the child at 0.7904 above) so I can see how close the bar is to either neighbour.

## Constraints

- The only test files you may modify are the two that already accept a refusal: `test_e6_containment_attribution.py::test_a_bigger_containing_parent_is_not_credited_with_the_siblings_watts` and `test_e6_containment_ranking.py::test_the_planner_places_the_childs_watts_not_the_containers_total`. Both stay "place the child's watts **or** refuse naming both rows, never the parent's total".
- `test_e6_ranking_independence.py` must be restored to its pre-Task-E content and pass unchanged.
- `test_e6_sibling_scene_attribution.py` may not be edited.
- Your own `test_e6_containment_ambiguity.py` may be revised to match this narrower rule; delete any test that asserts a row-count-only ambiguity.
- Full `tests/unit` must pass except the pre-existing `tests/simulation` failure, and `ruff check engine tests` must be clean.

If the measured numbers contradict this, stop and say so rather than widening the rule.
