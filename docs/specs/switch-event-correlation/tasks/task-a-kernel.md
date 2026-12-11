# Task A — Fix the ranking kernel's statistical shape (R-1, S-1, S-3)

You are working in the WattMosaic repo at `/Users/asxzy/src/wattmosaic` on the
`main` branch. Read `/Users/asxzy/src/wattmosaic/CLAUDE.md` first — its
invariants are correctness, not style.

## The complaint that started this

From the user, verbatim:

> Case for "One CT paired to One device" is the simplest case and must be
> correctly detected by one single event. If this simplest case failed, we are
> not going to anywhere with this project. Keep iteration until the simplest
> scenario is perfectly fixed. Add enough unit test and use TDD to ensure this
> case works as expected.

Measured on the real path today, one CT + one switch + one clean on/off cycle
fails with `unresolved: too_few_corroborations`. A confidence-ranked path exists
(`_rank_matches` in `engine/wattmosaic_engine/ingestion/correlation.py`) but it is
**not consumed yet** — that wiring is Task C, not yours. Your job is to make the
ranking kernel itself correct, because the consumer cannot be built on a
denominator that measures the sensor.

## What is already committed

Commit `404a937` added RED tests. Two files:

- `tests/unit/test_e6_ranking_kernel.py` — §8a defects, kernel level.
- `tests/unit/test_e6_single_ct_single_device.py` — end-to-end placement.

Run them:

```
.venv/bin/pytest tests/unit/test_e6_ranking_kernel.py -q
```

Six fail today. **Do not edit these test files to make them pass.** They are the
contract. If you believe one is genuinely wrong, stop and report why instead.

## The three defects you own

### R-1 — the per-sample floor measures the sensor, not the load (blocker)

`_rank_matches` skips any sample with `abs(v) <= 2.5 * sigma`. Consequences,
measured on the landed code:

| load | row sigma | floor | today |
|---:|---:|---:|---|
| 25 W | 10 W | 25 W | **no match** |
| 20 W | 10 W | 25 W | **no match** |
| 9 W | 4 W | 10 W | **no match** |

Worse, the survivors are a *censored* sample — only noise-pushed-upward values
clear the floor — so `typical_w` is biased high: 25 W on a 10 W row reports
34 W (+36 %), 30 W reports 38.6 W (+29 %), 40 W reports 43.8 W (+10 %).

**Fix direction (from the design doc, §8a R-1):** do not threshold per sample.
Test the *aggregate* — the median or mean step against `sigma / sqrt(n)` across
all transitions — so more evidence raises confidence instead of merely confirming
it. Keep `SIGMA_FLOOR_W = 0.5` as a numerical divisor guard only, never as a
significance threshold.

### S-1 — `response_rate` denominators ignore sampling (substantive)

`response_rate = right / n_transitions`, where `n_transitions` counts every
transition of the entity. A change-only CT (many channels publish only on
change) is present in some observations and absent from others; the row is
charged for the transitions it never saw. Measured: identical physical evidence
scores 0.939 when measured on every transition and 0.531 when measured on half —
a 2.4x penalty for reporting cadence alone.

**Fix:** divide by the transitions where the row was *measured*, and let
`corroboration` carry the sample-size penalty. Keep the guarantee that thin
evidence scores low without punishing a quiet channel.

### S-3 — unknown noise is treated as *very quiet* (minor, but safety-critical)

`estimate_row_noise` returns `None` when a row has too little history. In the
ranking that becomes `sigma = SIGMA_FLOOR_W`, so an unestimated noisy row gets
*more* credit for random jitter. Measured: a 20 W-jitter row that never responds
scores 0.210 when noise is unknown, and produces no match when noise is correctly
estimated at 12 W. `None` is the *common* case (fewer than three successive
differences in the window), so the naive reading manufactures placements from
jitter.

**Fix:** unknown must be conservative — a large sigma, never the floor. Do not
invent a number and present it as a measurement; document the choice in the
constant's docstring (HB §18: absent is `None`, never 0).

## Also handle, cheaply

**S-4 — garbage in is silently accepted.** Negative `row_noise_w` (currently
`max(-5.0, 0.5)` → 0.5), `NaN`/`inf` CT readings, and `row_noise_w=None` are all
defensible but undocumented. Document what happens; reject non-finite noise
explicitly rather than letting `max()` quietly absorb it.

**S-5 — a naive `datetime` raises.** `correlate()` with an offset-naive `at`
crashes with `TypeError: can't subtract offset-naive and offset-aware
datetimes` instead of skipping the observation. The engine's own path is always
aware, so this is only reachable from a hand-built observation — but a crash is
not a skip. One guard.

## Constraints — non-negotiable

1. **`correlate()`'s signature stays.** `observations, *, now, row_noise_w, ... -> CorrelationReport`.
   Existing callers must compile unchanged.
2. **Do not touch `plan_placements`, `auto_placement.py`, or `discovery_api.py`.**
   Task C rewires the consumer. Two workers editing them would collide.
3. **Do not touch `_rank_matches`'s output type.** `SwitchMatch` keeps its fields.
   You may add fields with defaults if you need them (e.g. a measured-transition
   count); do not remove or rename any.
4. **Confidence stays a sort key in `[0, 1]`, never a probability.** ADR-0007
   forbids a blended scalar in the *contracts*. `SwitchMatch` is a runtime
   dataclass, which is why a scalar is allowed here at all.
5. **`confidence` must be non-decreasing in evidence and strictly higher for
   more agreeing independent events.** Already pinned by
   `test_confidence_grows_with_events` in `test_switch_correlation_confidence.py`
   — keep it green.
6. **No scenario knowledge.** `tests/unit/test_z3a_no_scenario_names.py` bans
   HB §17 names under `engine/wattmosaic_engine`. Derive behaviour from declared
   values, never from an entity id or a load size.
7. Python 3.11 compatible. Dataclass defaults must be hashable.

## Definition of done

- `test_e6_ranking_kernel.py` passes **in full** (all six current failures).
- `test_switch_correlation_confidence.py` still passes in full (9 tests).
- `test_e6_single_ct_single_device.py` may still fail — that is Task C's job.
  Report its state honestly; do not work around it.
- Full `tests/unit` suite shows no new failures beyond the ones already red
  before you started.
- `.venv/bin/ruff check engine tests` clean.
- You added tests for S-4 and S-5 (they have no RED test yet — write them,
  observe them fail, then fix).
- A regression test exists for every behaviour you fixed, and each one fails
  before the fix. Never weaken an existing assertion.

## Report back

For each defect: what you changed, the before/after measured numbers, and the
test that pins it. If you could not fix one without violating a constraint,
say which constraint and why — that is more useful than a workaround.

Commit in Conventional Commits with a scope, e.g.
`fix(correlation): score the aggregate step, not a per-sample floor`.
