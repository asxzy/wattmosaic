Task F: a tie against a `main` row must not block the branch.

## The defect

The commonest install is two CTs: a `main`/`panel_feed` clamp on the feed and one `branch` clamp on the fixture's circuit. When the fixture toggles, **both rows move by the same watts**, because the branch is inside the feed. `correlate()` marks them tied, which is correct evidence.

But the planner then refuses and asks the user to declare the wiring by hand — the one thing the declared roles already say:

```
main 60 W + branch 60 W, one device on the branch
    ct_b1     role=branch  tied=('ct_main',)
    ct_main   role=main    tied=('ct_b1',)
    -> REFUSED  "CT rows 'ct_b1' and 'ct_main' moved identically ... declare the wiring by hand"
```

A `main` row measures the whole installation and **can never hold a fixture** — `plan_placements` step 3 refuses it by name and its total is never credited. So it was never a candidate. Remove the rows that cannot be placed and exactly one hypothesis remains.

This is **not** the R-3 guarantee. R-3 forbids placing one of several rows that moved identically *when more than one could carry the load*. Two tied branch rows genuinely cannot be separated, and that case must keep refusing. A row the planner is forbidden to use was never a rival.

The containment path already does the right thing: `_anchored_by_role` prunes a declared `main` row from an open pair and the branch places at its own step (main 80 W / branch 60 W places `ct_b1` at 60 W today). **The tie path performs no such pruning.** Apply the same pruning to the tie. Do not invent a new mechanism.

## RED contract (already committed, do not weaken)

`tests/unit/test_e6_main_row_tie.py`. Three tests fail now and must pass after the fix:

- `test_a_tie_against_a_main_row_places_the_branch`
- `test_the_main_rows_total_is_never_credited_in_the_tie`
- `test_a_tie_against_a_main_row_still_places_with_a_quiet_third_row`

Three guards already pass and must keep passing:

- `test_two_tied_branch_rows_still_refuse` — two placeable rows tied still refuse with "moved identically" and stay in `unresolved`.
- `test_a_containment_pair_anchored_by_main_still_places` — the containment path is unchanged.
- `test_a_role_free_tie_is_unchanged` — with no declared roles nothing can be pruned, so the old refusal stands. **This is the most important guard**: the fix must be driven by `readers`, not by assuming roles exist.

## What to change

In `engine/wattmosaic_engine/disaggregation/auto_placement.py`, before the `best.tied_with` refusal, prune from the candidate set any row the planner could not place anyway. At minimum that is a row whose role is `ROLE_MAIN`; consider the existing refusals the planner already applies (a row absent from `readers`, a non-branch role) so the rule is "a row that cannot be placed is not a rival" rather than a special case for main.

Then:
- if exactly **one** placeable row remains, place it at its own measured watts (`typical_w`) and say in the placement evidence that its tied rival is the declared whole-installation row;
- if **two or more** placeable rows remain, keep the current refusal verbatim (the R-3 message and `unresolved`), so the tie message is unchanged where it is still true;
- if **none** remain, keep the existing role refusal.

Do not change `correlate()`: the kernel reports a measured tie and reads no roles. Do not change `SwitchMatch.tied_with` or `identifiable`. Do not touch `confidence_vector_for_match` semantics.

## Constraints

- Do not edit `tests/unit/test_e6_main_row_tie.py` except to add tests.
- Do not weaken any existing test. The full `tests/unit` suite must stay green (2614 passed, 4 skipped today) plus your new passes, and `ruff check engine tests` must be clean.
- Python 3.11 compatible.
- Cite design §8a R-3 and the role gate in the commit body, and add a short note to `docs/specs/switch-event-correlation/design.md` §8a explaining that a tie is pruned by placeability before it is reported as ambiguous.

## Report

Give me the before/after for these, with numbers:

1. main 60 + branch 60 (one device on the branch) — placed or refused, and at what watts.
2. main 60 + branch 60 + quiet third branch — same.
3. main 80 + branch 60 (containment path) — must still place 60 on the branch.
4. two tied branch rows — must still refuse.
5. no declared roles, main 60 + branch 60 — must still refuse.
6. your full `tests/unit` total and the `ruff` result.

If pruning turns out to make a case place that should refuse, stop and say so rather than widening it.
