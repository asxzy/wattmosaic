Task G: several devices on one CT — a co-toggling group is one group at the
measured total.

## The case

> "A group of devices on one CT should also have very clean data and be detected
> in the same fashion like one CT one device. Except the output should be
> (device_1, device_2, …) with watts X."

Two kinds of "several devices on one row", and they must not be treated alike.

**Separable.** The devices switch at unrelated instants. The CT shows one step
at a time and each step is one device's wattage. Each places individually at its
**own** measured watts. **This already works** and is guarded here (see the
passing guards): measured today, `a` at 60 W then `b` at 40 W places
`[('light.a', 60.0), ('light.b', 40.0)]`.

**A group.** The devices fire *together* — one scene, one double-gang switch, one
Zigbee group, one motion rule. The row moves **once, by their sum**. Nothing in
the history can split that sum, so the honest answer is one group
`(device_1, device_2, …)` at the measured total `X`, with every member's own
wattage absent (`None`).

## The defect (measured now, at `a489cf0`)

The second kind is silently double counted. `correlate()` scores every scene
member against the same row; each sees the whole scene step; `plan_placements`
places each one at that whole step:

```
a + b fire together, one 100 W step on the row
    PLACED: [('light.a', 100.0), ('light.b', 100.0)]
    credited total 200.0 W   vs   100.0 W actually measured

a + b + c fire together, one 125 W step
    PLACED: [('light.a', 125.0), ('light.b', 125.0), ('light.c', 125.0)]
    credited total 375.0 W   vs   125.0 W actually measured
```

This is the nested/double-count invariant broken (CLAUDE.md: "Nested CTs are
never double counted"; HB §18; DEC-10; DEC-19). Six lights on a scene would claim
six times the row.

**Root cause.** The guard already exists and is correct:
`correlation._withhold_co_toggling` drops members that fire within
`CO_TOGGLE_S = 5.0` s of each other when at least `CO_TOGGLE_SHARE = 0.8` of one
side's transitions coincide (it is applied to `report.candidates`, the gate
path). But since Task C, `plan_placements` reads `report.matches` — the **ranked
path** — and the ranked path never got that analysis. The guard is tested, it
works, and the only consumer that writes devices bypasses it.

So the gate path refuses a scene and the ranked path places it N times. Neither
is the answer the user asked for: one group with the members and the total.

## What must change

Do **not** reach for `group_fit.fit_shared_rows`. That is the tier-B aggregate
fit: it is designed for long-window production data, needs ≥20 transitions and an
R² margin over a rotated null, and returns `()` on the clean short windows this
case is about (verified: two lights on one 100 W scene return no groups). This
case is decided from the transition instants correlation already holds, exactly
as `_withhold_co_toggling` does, and it must work on **one clean event**, in the
same fashion as the single-device case. Reuse the guard's *notion* and its
constants; do not reuse its refusal.

1. **Group the co-toggling members.** The discriminator is timing, as
   `_withhold_co_toggling` already documents: two loads that genuinely share a
   circuit switch at unrelated instants, while one scene fires every member
   within a couple of seconds. Group fixtures on the same row when at least
   `CO_TOGGLE_SHARE` of one side's transitions coincide with the other's within
   `CO_TOGGLE_S`. Use transitive closure (a three-light scene must be one group,
   not a pair plus a singleton) — `group_fit._co_toggle_groups` is the existing
   union-find implementation; call it, or hoist it, rather than writing a second
   one.

2. **Compute the group total from the measurement, never by summing guesses.**
   `total_w` is the measured step on that row at those shared transitions — the
   same aggregate the matches already measured (`typical_w` of the scene's
   shared transitions). It is **not** `sum(member.typical_w)`; that sum is the
   double count restated.

3. **Report one group, and do not place its members individually.** A member of
   a multi-device group has no measured wattage, so its `estimated_w` is `None`
   (absent is `None`, never 0 — HB §18). A singleton is not a group: it is the
   ordinary single placement.

4. **Leave the separable case alone.** Fixtures whose transitions do not
   co-incide must still place individually at their own watts. If grouping ever
   fires there, stop and report it — that is the case the user's *first*
   contract pins.

5. **A mixed row works.** A scene plus a separately-switching fixture yields the
   group **and** the placement, and the group total is the scene's own step, not
   the row's whole range.

## The shape to add

`PlacementPlan` gains, additively (every existing key and field stays):

```python
groups: tuple[PlacementGroup, ...] = ()

def group_for_entity(self, entity_id: str) -> PlacementGroup | None: ...
```

with

```python
@dataclass(slots=True, frozen=True)
class PlacementGroupMember:
    entity_id: str
    #: Always None: the row measured the sum, never the part (HB §18).
    estimated_w: float | None = None

@dataclass(slots=True, frozen=True)
class PlacementGroup:
    reader_id: str
    total_w: float
    members: tuple[PlacementGroupMember, ...]
    evidence: tuple[str, ...] = ()

    @property
    def member_entity_ids(self) -> tuple[str, ...]: ...  # sorted, stable
```

Members are ordered **sorted by entity id** so the output is reproducible and the
panel renders `(device_1, device_2, …)` the same way every run.

`discovery_api` must carry the groups through to the response additively (a
`groups` key on the placement response, and the grouped entities must not also
appear as placed devices or as ranked rows claiming the whole step). Keep every
frozen response key. Do not add a blended scalar anywhere (ADR-0007, DEC-24).

## The RED contract (committed at `a489cf0`, do not weaken)

`tests/unit/test_e7_group_on_one_ct.py` — 7 fail, 3 pass.

Failing, must pass after the fix:

- `test_a_co_toggling_pair_is_one_group_at_the_measured_total`
- `test_no_member_of_a_co_toggling_group_is_placed_as_an_individual`
- `test_the_credited_total_never_exceeds_the_measured_step`
- `test_a_group_member_has_no_individual_wattage`
- `test_a_scene_plus_a_separable_fixture_is_both_group_and_placement`
- `test_a_group_names_every_member_even_though_none_is_identifiable`
- `test_the_group_carries_its_evidence_so_the_panel_can_explain_it`

Passing guards, must keep passing:

- `test_separately_switching_devices_still_place_individually` — **the most
  important guard**: no group for separate toggles, both place at own watts.
- `test_one_device_alone_on_one_ct_is_not_a_group`
- `test_an_entity_in_no_group_has_no_group`

You may append tests. Do not edit the existing ones, and do not weaken any
existing test anywhere in the suite.

## Constraints

- Every fixture that is grouped must be **removed from `accepted`**. A group
  member placed individually is the double count.
- `correlate()` still reports the members' matches; grouping is a consumer
  decision, exactly as the tie and containment refusals are. Do not change
  `SwitchMatch`, `tied_with`, `identifiable` or the scoring.
- Python 3.11 compatible.
- Full `tests/unit` must stay green (2624 passed, 4 skipped today) plus your
  passes; integration/e2e/acceptance (851 passed) must stay green;
  `ruff check engine tests` clean; `check_panel`/`check_secrets`/`check_release`/
  `check_hacs` clean; `data/schemas` unchanged unless you change a contract
  (prefer not to — these are runtime dataclasses, like `SwitchMatch`).
- Add a short note to `docs/specs/switch-event-correlation/design.md` §3 (or §8a)
  recording that the ranked path now carries the co-toggle grouping, that the
  group total is the measured step, and that members are `None`.

## Report

Give before/after with numbers:

1. two devices, one 100 W scene — placed/grouped, and the credited total.
2. three devices, one 125 W scene — same.
3. sequential 60 W + 40 W — must still place **both individually**, no group.
4. scene (100 W) + separable fixture (25 W) — group total and the solo figure.
5. one device alone, 60 W — still a single placement, no group.
6. full `tests/unit` total, the other suites, and `ruff`.

If the grouping turns out to also fire on the sequential case, stop and report it
rather than adding an exception that hides it.
