Task H: a dimmable device's status indicates its watts — report the draw at full
output.

## The case

> "Add new test case to simulate a dimmable switch - a device that has a status
> that may indicate the watts of a device."

A dimmer's status **is** a power indication. `brightness: 255` (or
`brightness_pct: 100`) says "this is drawing its full wattage"; `brightness: 102`
says "about 40 %". The engine already parses that status
(`_LEVEL_KEYS`, `_level_from_attributes`), already measures a `(level, watts)`
curve per fixture, and the gate path's `CtCandidate.typical_w` already documents
the rule:

    For a dimmer, the draw at *full* output: the curve already describes every
    other level, so collapsing it to a median would report a value the fixture
    never actually held and make ``on_w`` wrong at 100 %.

That docstring is correct. The **ranked path does not follow it.**

## The defect (measured at `c8185e9`)

```
3 levels 25 % / 50 % / 100 %  ->  15 W / 30 W / 60 W
    match typical_w = 30.0
    PLACED on_w = 30.0        # the median of the sampled levels

2 levels 40 % / 100 %         ->  24 W / 60 W
    match typical_w = 42.0
    PLACED on_w = 42.0        # 42 W is not a level this fixture ever held
```

Both fixtures draw **60 W at full output**. Both report a number in between,
because `SwitchMatch.typical_w` is `_median(evidence.expected)` — the median
across whichever levels the history happened to sample. 42 W is not a value the
fixture ever drew. A model built on 30 W under-counts every full-output hour by
half, which is the direction that matters.

**The curve is already right.** The placement already carries
`((0.25, 0.25), (0.5, 0.5), (1.0, 1.0))` — a perfect linear dimmer. So the shape
is measured and known; only the headline wattage is wrong. That makes this a
narrow fix, not a redesign.

**Root cause.** `SwitchMatch` has no `dimming_curve` field at all (the gate path's
`CtCandidate` does). `_rank_matches` therefore cannot apply the dimmer rule: it
computes one `_median(evidence.expected)` and has nothing else to consult.

## What must change

1. **Give `SwitchMatch` the curve it lacks.** Add `dimming_curve:
   tuple[tuple[float, float], ...] = ()`, populated in `_rank_matches` with the
   same `_dimming_curve(independent, ct_id)` the gate path already uses — the
   helper is already imported in that module. Additive with an empty default, so
   every hand-built `SwitchMatch` in the suite keeps working.

2. **Apply the full-output rule to `typical_w`.** A match with ≥2 curve points
   (i.e. `len(dimming_curve) >= 2`, the same test `CtCandidate.is_dimmable`
   uses) reports `max(watts for _, watts in dimming_curve)`. A match with 0 or 1
   point keeps the current `_median(evidence.expected)`.

   Keep this as a property or a computed value — but the *rule* must match
   `CtCandidate.typical_w` exactly: dimmable → full output, otherwise the
   conservative measured step. Two implementations of one rule drift, so prefer
   sharing the rule (a module-level helper used by both `CtCandidate` and
   `SwitchMatch`) over copying the condition.

3. **Do not change the score.** `confidence`, `strength`, `specificity`,
   `corroboration`, `tied_with`, `containment_open` and the whole ranking are
   untouched. `typical_w` is a *reported wattage*, not a ranking input, and
   changing the score would move every threshold measured so far.

4. **`on_w` follows automatically.** `plan_placements` already writes
   `on_w=float(best.typical_w)`, so the placement headline corrects itself. Do
   not add a second pathway for it.

## Boundary that must not move

A fixture sampled at **one** level only is **not** a dimmer. It gets no curve
and its `on_w` is its measured draw at that level (24 W at 40 %), never a guess
at a full-on figure nobody observed. This is the `len(...) >= 2` condition doing
its job and the RED pins it.

A plain on/off switch reports no level at all, so it has no curve and its `on_w`
stays the measured step. Also pinned.

## The RED contract (committed at `c8185e9`, do not weaken)

`tests/unit/test_e8_dimmable_switch.py` — 2 fail, 3 pass.

Failing, must pass after the fix:

- `test_a_dimmer_places_at_its_full_output_wattage` — 3 levels 15/30/60 W must
  place at 60 W (`30.0` today).
- `test_a_dimmer_sampled_at_two_levels_does_not_report_a_level_it_never_held` —
  24 W / 60 W must place at 60 W, never 42 W.

Passing guards, must keep passing:

- `test_the_placement_carries_the_measured_level_to_watts_curve` — the curve is
  ascending, spans a partial level to exactly 1.0, and the 50 % level maps to
  about 0.5. **This already passes**, which is the point: the shape was never
  broken.
- `test_a_dimmer_held_at_one_level_is_placed_at_that_level_not_guessed` — one
  level → 24 W, no curve. **The most important guard**; it stops a sloppy fix
  from claiming full output from a single sample.
- `test_a_plain_switch_is_unaffected_by_the_dimmer_rule` — plain switch → 60 W,
  no curve.

You may append tests. Do not edit the existing ones, and do not weaken any
existing test anywhere in the suite.

## Constraints

- The full `tests/unit` suite must stay green (2653 passed, 4 skipped today)
  plus your passes; `tests/integration`, `tests/end_to_end` and
  `tests/acceptance` (851 passed) must stay green; `ruff check engine tests`
  clean; `check_panel`/`check_secrets`/`check_release`/`check_hacs` clean;
  `data/schemas` unchanged (these are runtime dataclasses, like `SwitchMatch`;
  do not change a contract).
- Python 3.11 compatible.
- No scenario knowledge: no entity names, no device classes, no "lamp" strings
  in engine code. The rule is derived from the measured curve and nothing else.
- Add a short note to `docs/specs/switch-event-correlation/design.md` recording
  that the ranked path now carries the dimming curve and that a dimmable match
  reports its full-output draw.

## Report

Give before/after with numbers:

1. 3 levels 25/50/100 % → 15/30/60 W — placed `on_w` and the curve.
2. 2 levels 40/100 % → 24/60 W — placed `on_w`.
3. one level 40 % only → 24 W — placed `on_w` and that there is no curve.
4. plain on/off switch 60 W — placed `on_w`, no curve.
5. confirm the ranking did **not** move: give `confidence` for the 3-level
   fixture before and after.
6. full `tests/unit` total, the other suites, and `ruff`.

If a non-linear dimmer (e.g. 50 % → 20 W, 100 % → 60 W) produces a wrong
full-output figure, say so rather than tuning a constant to hide it.
