# Task C — Consume the ranked matches so one CT + one device places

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

## The bug you are fixing

A confidence-ranked correlation path exists (`report.matches`, built by
`_rank_matches` in `engine/wattmosaic_engine/ingestion/correlation.py`) and
commit `404a937` added the tests that prove it. **Nothing consumes it.**

`plan_placements` (`engine/wattmosaic_engine/disaggregation/auto_placement.py`,
around line 190) iterates `report.candidates` — the old *gate* path. So on a
one-CT, one-device install the gate rejects the single clean toggle with
`too_few_corroborations` (`MIN_CORROBORATIONS = 3`), `candidates` is empty, the
plan is empty, and the user sees nothing. The entire ranking path is dead code.

Reproduce, on the committed test:

```
.venv/bin/pytest tests/unit/test_e6_single_ct_single_device.py -q
```

It fails with
`unresolved={'light.kitchen_pendant': 'too_few_corroborations'}`
`matches=[('ct_kitchen', 0.834)]` — the evidence is *there*, ranked, and
discarded one function later.

## What to change

### 1. `plan_placements` reads the ranked list

Consume `report.matches` (already sorted by descending confidence) instead of
`report.candidates`. Keep the existing refusals exactly, because each one is a
real double-count guard:

- reader must exist and be a **branch** reader (a `main` reader sees the whole
  installation);
- reader must not be **owned** by a confirmed single-subject declaration;
- entity must not be **already linked by a user** (user knowledge always wins);
- measured watts must be **positive**.

The design doc's OPEN-1 proposes one configurable **auto-place floor** (default
0.75), so ranking everything does not turn every weak hypothesis into a device.
Implement it with that default and make it a parameter, not a new global.

Design doc §4.3: map the ranked components onto `ConfidenceVectorV3`
(`response_rate`→`event_association`, `strength`→`measurement_quality`,
`specificity`→`identifiability`, `corroboration`→`sample_coverage`,
`agreement`→`topology_consistency`). **Do not add a scalar confidence field to
any contract** — ADR-0007/DEC-24 forbid a blended scalar there. The single
number stays a sort key in this layer and in `SwitchMatch`.

### 2. `discovery_api.py` stops reading `report.candidates`

Two places (`~line 890` and the `accepted` dict building around it) read
`report.candidates` to fill `on_w`, `off_w`, `symmetry`, `agreement`,
`corroborations`, `specificity_z`. Source those from the ranked match and the
placement instead. Keep every frozen response key present — `test_discover_placements.py`
asserts the response shape and `tests/unit/test_placement_discovery.py`
asserts the route payload. Where a ranked field genuinely does not exist
(e.g. `specificity_z` and `corroborations` are gate-path vocabulary), report
the ranked equivalent and keep the key name so the panel does not break — or
report `None` with a note. Do not invent a number.

### 3. `report.candidates` stays for now — do not delete it

The design doc OPEN-5 asks whether `candidates` should go. It **must** go
eventually (CLAUDE.md: *"no compatibility layers"*, HB §16), but **not in this
task**: you are forbidden from editing `correlation.py`, and `candidates` is
produced there. Task D retires the gate path once the kernel work lands.

So in this task: leave `CtCandidate`, `_withhold_co_toggling`, and the gates
untouched, and make `plan_placements` read `matches`. `candidates` becomes a
producer with no production consumer. Do not leave it *half*-wired — that is,
do not let `plan_placements` fall back to `candidates` when `matches` is empty,
which would create exactly the two drifting sources of truth HB §16 warns about.
There must be one code path, and it reads `matches`.

Add a short comment at the `candidates` declaration in `correlation.py`? **No —
you may not edit that file.** Note it in your report instead, so Task D picks it
up.

`unresolved` must stay truthful: with ranking, an entity is "unresolved" only
when **no** hypothesis clears the display floor — the report should still carry
the ranked list, so the panel can say "best match 0.62, below your floor"
instead of "nothing".

## Existing tests you must honour, not delete

- `tests/unit/test_placement_discovery.py` — the `withheld` vocabulary
  (`co_toggles_with_another_fixture_on_...`, `identified_by_aggregate_fit_on_...`)
  and the group/placement interaction. If a reason changes, update the
  assertion to the new *truthful* reason and say so; never delete the test.
- Design doc OPEN-4 records that `test_placement_discovery.py:686` and `:777`
  pin `withheld["light.porch"] == "co_toggles_with_another_fixture_on_ct1"`.
  Under a ranked model that fixture becomes a group member rather than a
  refusal — rewrite the assertion to assert the group and its ranked members,
  do not delete it.
- `tests/unit/test_auto_placement_mapping_edges.py` — placement edges stay
  `CANDIDATE` + `INFERRED`, `declared_by="auto_placement"`, one event never
  promotes past CANDIDATE (DEC-10).
- `tests/unit/test_auto_placement_option.py` — the write still needs both
  `apply=true` **and** the stored `auto_placement` opt-in.

## Constraints — non-negotiable

1. **Do not edit `correlation.py`.** Two other workers are changing
   `_rank_matches` concurrently. If you need a kernel change, report it; do not
   make it. In particular do not "fix" the kernel to make your test pass.
2. `tests/unit/test_e6_single_ct_single_device.py` is the acceptance test. Make
   it pass. Do not edit it.
3. Nothing under `engine/` may read Home Assistant's registry (ADR-0028) or
   actuate anything. The engine stays read-only toward HA.
4. Absent is `None`, never 0 (HB §18). A non-identifiable member gets `None`,
   justified bounds and a group, never a fabricated number.
5. Nested CTs are never double counted; export power stays negative.
6. Python 3.11 compatible; dataclass defaults must be hashable.
7. No scenario knowledge (`tests/unit/test_z3a_no_scenario_names.py`).

## Definition of done

- `tests/unit/test_e6_single_ct_single_device.py` passes: one CT, one device,
  one clean toggle → the device is placed on that CT with a sane `on_w`.
- `tests/unit/test_placement_discovery.py`, `test_discover_placements.py`,
  `test_auto_placement_mapping_edges.py`, `test_auto_placement_option.py` pass,
  with any rewritten assertion justified in the report rather than deleted.
- `tests/unit/test_switch_correlation_confidence.py` still passes.
- Full `tests/unit` shows no new failures beyond what was already red before you
  started (there is a pre-existing red in `tests/simulation`; not yours).
- `.venv/bin/ruff check engine tests` clean.
- Add tests for: the auto-place floor (a weak hypothesis is ranked but not
  placed), the floor being configurable, and a ranked-but-refused entity naming
  its true reason.
- Every new test failed before its fix. Never weaken an existing assertion.

## Report back

- The exact new `plan_placements` decision order, and the floor's default.
- Which existing assertions you rewrote and the truthful reason for each.
- The single-placement measurement (entity, reader, `on_w`) from the acceptance
  test, as a number.
- Anything you found that needs `correlation.py` changed, for Task D.

Commit in Conventional Commits, e.g.
`feat(placement): place devices from confidence-ranked matches`.
