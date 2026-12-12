Task I: a declared parent/child CT pair places the device on the child.

## The case

> "One parent and one child. Parent current ALWAYS larger than child. When one
> device status changes, child CT changes for delta, which is assigned to the
> watts for the device, and parent watts also changed for delta."

The ordinary two-clamp install: a feed or sub-panel clamp (parent) and the circuit
clamp beneath it (child). Because the child is *inside* the parent, a device on
the child moves **both** rows by the same delta. Two facts identify the device:

- the **child** is the specific row — the fixture is on it, so its delta is the
  device's draw, and it belongs on the child. Placing it on the parent is the
  nested-CT double count: the parent's total already contains the child;
- the parent moving by the **same** delta is *corroboration*, not a second load.

## The defect (measured at `810ebe2`)

`plan_placements` **refuses**:

```
parent 2000 W, child 300 W, device toggles 60 W -> both rows step 60 W
    ct_child   conf=0.834 w=60.0  tied=('ct_parent',)
    ct_parent  conf=0.834 w=60.0  tied=('ct_child',)
    -> REFUSED  "CT rows 'ct_child' and 'ct_parent' moved identically ...
                 declare the wiring by hand"
```

`correlate()` marks them tied, which is **correct**: it sees only watts and
timestamps and has no topology. With two **branch** rows tied there is nothing to
prune, so the R-3 refusal fires and the user is asked to declare by hand the one
thing the declared topology already says.

This is the same shape of defect Task F fixed for a `main` row — a row that
cannot hold the fixture is not a rival — except the anchor is a declared
**parent/child edge**, not the `main` role.

Unequal deltas fail differently but still fail: a parent that also carries a
40 W sibling steps 100 W while the child steps 60 W, which is a *measured
containment*. With no anchor it is refused as ambiguous (hierarchy or scene):

```
    ct_child   w=60.0   containment_open=True
    ct_parent  w=100.0  contained_readers=('ct_child',) containment_open=True
    -> REFUSED "stepped by different amounts ... declare the wiring by hand"
```

## Why a declared edge resolves it

The discriminator is what the user names: **the parent is always larger because
the child sits inside it.** That is exactly what a CONTAINS edge declares, and
the topology graph already holds it (`TopologyGraph.parent()`, `.children()`,
`.ancestors()`, built by `TopologyGraph.from_edges`).

A declared parent/child pair is **not** the ambiguity R-3 protects. R-3 exists
because two rows that moved identically might each carry the load and the history
cannot say which. Here the topology *does* say which: the child is inside the
parent, so the child is the specific row and the parent's identical step is
containment. What must stay refused is the case with **no** declared relation —
two unrelated branch rows that happen to move together — because there the pair
really is ambiguous.

**A `main` role is not the same thing and must not be reused as one.** The
existing `_anchored_by_role` works because a `main` row can never hold a fixture.
Both clamps here are ordinary `ct`/`branch` rows, so no role distinguishes them;
only the edge does.

## What to change

1. **Thread the declared wiring into the planner.** Add a keyword-only parameter
   to `plan_placements`, defaulted empty so every existing caller is unaffected:

   ```python
   child_of: Mapping[str, str] | None = None,   # child ct_id -> parent ct_id
   ```

   The existing `_placeable` / `_anchored_by_role` role pruning is unchanged; this
   is a second, independent anchor.

2. **Prune the tie by declared ancestry, exactly as `main` rows are pruned.** In
   the `best.tied_with` branch, a tied row that is a **declared ancestor** of
   another tied row is not a rival: the deeper row is the circuit the fixture is
   on, and the ancestor's identical step is containment. After pruning unplaceable
   rows *and* declared ancestors, if exactly one row survives, place on it at
   **its own** delta. Two or more survivors keep the R-3 message verbatim.

3. **Anchoring does not extend past a single chain.** Follow declared ancestors
   transitively (`root > parent > child`), and place on the deepest surviving row.

4. **Anchor the open-containment refusal too.** An uncorroborated containment pair
   that the declared wiring explains (one row is the other's ancestor) is a
   hierarchy, not a scene. `_anchored_by_role` gains the same check: a
   containment relation between two rows that a declared edge orders is anchored.
   **Only in that direction** — the declaration must never resolve a pair that the
   wiring leaves unordered.

5. **Never credit an ancestor.** The placed wattage is the surviving row's own
   `typical_w`. This is already how the tie prune works after Task F; do not add a
   second arithmetic path.

6. **`discovery_api` passes the edges it already has.** It holds a topology view
   (`self.topology_inference`) with CONTAINS edges. Build `child_of` from the
   confirmed/structural CONTAINS edges and pass it to `plan_placements`. Read the
   lifecycle values the rest of that module already treats as real; do not invent
   a second notion of "confirmed".

## THE GUARD — do not weaken

Without a declared relation, two tied branch rows must **still refuse** with the
R-3 message verbatim. That test is the whole reason the change must be driven by
declared topology rather than by "pick the smaller row":

```
test_two_unrelated_rows_that_move_together_still_refuse   # passes today, must keep passing
```

Two independent circuits switched by one scene look exactly like a parent and
child from watts alone. Guessing would put the load on the wrong circuit.

## The RED contract (committed at `810ebe2`, do not weaken)

`tests/unit/test_e9_parent_child_ct.py` — 4 fail, 3 pass.

Failing, must pass after the fix (each passes `child_of=` to `plan_placements`):

- `test_a_device_on_a_declared_child_places_on_the_child_not_the_parent` — equal
  60 W deltas → places `(light.fixture, 60.0)` on `ct_child`.
- `test_the_parents_watts_are_never_credited_as_a_second_device` — total credited
  is 60 W, never 120 W, and no placement names the parent.
- `test_a_parent_carrying_a_sibling_still_places_on_the_child_at_its_own_delta` —
  parent 100 W / child 60 W → 60 W on the child.
- `test_a_three_reader_chain_places_on_the_deepest_row` — grand > parent > child,
  all 60 W → 60 W on `ct_child`.

Passing guards, must keep passing:

- `test_two_unrelated_rows_that_move_together_still_refuse` — **the most important
  guard.** No declaration → R-3 refusal, `"moved identically"` verbatim.
- `test_declaring_the_wrong_row_as_parent_does_not_let_the_wrong_row_place` — an
  inverted declaration never moves the device onto the outer row.
- `test_a_device_alone_on_a_child_is_placed_with_no_tie_involved` — parent flat,
  child moves 60 W → places 60 W. Proves the fix does not require a tie.

The test helper offers `child_of=` only when `plan_placements` accepts it, so the
guards are meaningful before and after the change. Do not remove that; do not
edit the existing tests except to append.

## Constraints

- **Additive only.** `plan_placements` gains one keyword-only parameter; every
  existing call site keeps working with the default. Do not change `correlate()`,
  `SwitchMatch`, `tied_with`, `containment_open` or any score. The kernel stays
  topology-blind — that is why the tie is correct evidence.
- The full `tests/unit` suite must stay green (2676 passed, 4 skipped today) plus
  your passes; `tests/integration`, `tests/end_to_end`, `tests/acceptance`
  (851 passed) green; `ruff check engine tests` clean;
  `check_panel`/`check_secrets`/`check_release`/`check_hacs` clean;
  `data/schemas` unchanged (prefer no contract change — `child_of` is a runtime
  parameter).
- Python 3.11 compatible.
- No scenario knowledge: no entity names, no device classes, no `"subpanel"`
  strings in engine code. The rule reads declared edges and measured deltas only.
- Cite design §8a R-3/R-6 and the role gate in the commit body, and add a short
  note to `docs/specs/switch-event-correlation/design.md` §8a explaining that a
  declared parent/child edge prunes a tie and anchors a containment pair, while
  an undeclared pair keeps the refusal.

## Report

Give before/after with numbers:

1. parent 2000 W / child 300 W, equal 60 W deltas, declared → placed or refused,
   on which row, at what watts, and the total credited.
2. same but **undeclared** → must still refuse with the R-3 message.
3. parent 100 W / child 60 W (parent also carries a sibling), declared → row and
   watts.
4. grand > parent > child, all 60 W, declared → row and watts.
5. parent flat, child 60 W, declared → row and watts.
6. confirm `correlate()` is untouched: give `tied_with` for the equal-delta case
   before and after.
7. full `tests/unit` total, the other suites, and `ruff`.

If pruning by ancestry turns out to place a case that should refuse, stop and say
so rather than widening it.
