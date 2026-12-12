You are right, and the fault is mine. I wrote requirement 1 and requirement 5 knowing they described different physical worlds (a sibling scene vs a nested pair) without checking that `correlate()` sees the same numbers for both. I reproduced your finding independently:

```
Task D (45/15)  row0 (0.9390991225, 1.0, 1.0, 1.0, 1.0, 1.0, 0.8646647168, 4)
                row1 (0.7825826021, 1.0, 1.0, 1.0, 0.6666666667, 1.0, 0.8646647168, 4)
Task E (60/20)  row0 (0.9390991225, 1.0, 1.0, 1.0, 1.0, 1.0, 0.8646647168, 4)
                row1 (0.7825826021, 1.0, 1.0, 1.0, 0.6666666667, 1.0, 0.8646647168, 4)
```

Identical. Stopping was the correct call.

## Correction to my thinking, which narrows the task

While working out the decision I found something that changes it: **the two worlds are usually distinguishable, just not in the fixture I wrote.** A real scene and a real nesting differ in one usable way:

- In a genuine parent/child pair, **the parent cannot move without the child** — the child's watts are inside the parent's step.
- In a scene, the two loads are independent, so **either can switch without the other.**

So a row whose steps *always* strictly contain the rival's, on *every* shared transition, is a real containment **or** a perfectly lock-stepped scene. Lock-step on every single transition is the ambiguous case, not the general case.

I measured it. Same 60 W / 20 W pair, two histories:

```
LOCKSTEP both always move          other 0.834  w=20   placed ('other', 20)   AMBIGUOUS
SCENE with one transition where    own   0.939  w=60   placed ('own', 60)     RESOLVED
      the 20 W load is absent
```

So the third case (a scene with any distinguishing transition) already works correctly today and your change must not break it.

## What I am authorising

**Scope the refusal to the genuinely ambiguous case: lock-step containment where every shared transition is strictly contained and there is no distinguishing transition anywhere in the history.** That is the case where the evidence truly cannot decide, and it is exactly your Task E fixture minus its third row.

Concretely:

1. **Implement:** when containment is total (no counter-example transition anywhere) *and* there are exactly two such rows, mark the pair as indistinguishable rather than awarding either row the placement. Prefer expressing it through the existing `tied_with`/`identifiable` mechanism so `plan_placements` refuses and names both rows, and `confidence_vector_for_match` reports `identifiability=None`. Do **not** invent a second marker.
2. **Keep working, and prove it with numbers:** the distinguishing-transition scene (`placed ('own', 60)` above); the 3-row hierarchy placing on the smallest branch; `main`+`branch` placing on the branch (role resolves it); and the one-CT one-device case.
3. **You may amend exactly one existing assertion**, and only if it is genuinely incompatible:
   `test_e6_containment_attribution.py::test_a_bigger_containing_parent_is_not_credited_with_the_siblings_watts`. Its own docstring already says *"either the planner places the fixture on the child at ~15 W, or it declines and reports the ambiguity"* — make it honour that sentence: assert **either** a ~15 W child placement **or** nothing placed with `plan.refused[ENTITY]` naming both rows. Never the parent's total.
4. **Do not touch** `test_e6_ranking_independence.py::test_genuinely_unequal_readers_still_order_strictly`. I checked it: its child step is 15 W on a 10 σ row, so `strength` separates the pair (parent 0.9997 / child 0.3935) and it is **not** a containment tie. It asserts the parent is placed, and that is correct — a row whose step is barely above noise is not a rival. If your rule makes it fail, the rule is too broad: fix the rule, not the test.
5. **Do not touch** `test_e6_containment_ranking.py::test_the_planner_places_the_childs_watts_not_the_containers_total` unless you must. Its fixture is 45/15 in perfect lock-step, so it will fall into the ambiguous set — if it does, tell me and I will decide whether to amend it, rather than amending it yourself.
6. The red file `test_e6_sibling_scene_attribution.py` may not be edited.

## Why I am not choosing "refuse every 2-row containment"

Because it would refuse the ordinary install. A single CT plus its own device is a two-row case, and the whole point of this work is that it must place. A blanket rule would satisfy my badly-written requirement 1 by breaking the user's actual complaint. The refusal has to be earned by the evidence, not by the row count.

## Report back

- The rule you implemented, in one sentence.
- The full list of cases that now refuse, each with the reason. This is the risk I care about most.
- The four "keep working" measurements above, with numbers.
- Whether `test_the_planner_places_the_childs_watts_not_the_containers_total` became incompatible, and how.

If any part of this is still contradictory, stop and say so again — that was the right call the first time.
