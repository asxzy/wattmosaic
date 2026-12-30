# User Guide (contract 4.2)

This guide is about getting WattMosaic running, and about interpreting what it
tells you — and, just as importantly, what it refuses to tell you. The
algorithm rationale is in the
[technical handbook](../docs/specs/realtime-topology-disaggregation/handbook.md)
and the [design spec](../docs/specs/realtime-topology-disaggregation/design.md).

- **Part 1 — Install and first run** (§0): from a fresh install to your first device value.
- **Part 2 — Reading the output** (§1 onward): what each status, bound and explanation means.

## 0. Install and first run

### 0.1 What has to be running

| Piece | What it does | Where it runs |
| --- | --- | --- |
| **Engine** | Talks to Home Assistant, measures, solves, learns. Owns the database. | A container (HA OS App or Docker) |
| **Integration** | Displays engine results as HA entities. Sends your commands. | Inside Home Assistant |

The integration is deliberately thin: it computes nothing. If the engine is not
running, the integration loads but its entities go `unavailable`. That is by
design, not a bug. Engine and integration speak **contract 4.5.0** and must be
upgraded together (a different major version is refused).

```text
Home Assistant  ──read-only WebSocket──►  Engine  ◄──HTTP──  Integration
      ▲                                        │
      └──────── sensors / group sensors ◄──────┘
```

### 0.2 Install the engine first

**Home Assistant OS App** — see [`installation.md` §A](installation.md#a-home-assistant-os-app).

**Standalone Docker** — this is the easier option if the engine lives on a
different machine than HA:

```bash
git clone https://github.com/asxzy/wattmosaic.git
cd wattmosaic
cp .env.example .env
$EDITOR .env      # set HA_HOST, HA_TOKEN, WM_API_TOKEN
docker compose up -d --build
```

Confirm the engine can see Home Assistant:

```bash
curl -s -H "X-API-Token: $WM_API_TOKEN" http://<engine-host>:8787/api/v1/health
```

You want `"status": "ok"` and `"ha_connected": true`. **Do not continue until
you have both.** The token only needs read access; WattMosaic contains no
service-call path and cannot actuate devices.

### 0.3 Install the integration from the Marketplace

Since Home Assistant **2026.11**, HACS has been replaced by the built-in
**Marketplace**:

1. **Settings → Marketplace → Add from link** → `https://github.com/asxzy/wattmosaic`
2. Choose type **Integration**, then **Add** and **Install**.
3. Restart Home Assistant when prompted.

<details>
<summary>On Home Assistant versions before 2026.11 (HACS)</summary>

Add `https://github.com/asxzy/wattmosaic` as a custom repository of type
*Integration* in HACS, then install **WattMosaic** and restart. HACS requires the
repository to be public.

</details>

### 0.4 Point the integration at the engine

1. **Settings → Devices & services → Add integration** → **WattMosaic**.
2. Enter the **engine URL** the *HA host* can reach (not `localhost` unless the
   engine runs on the same machine).
3. Enter the **API token** if you set `WM_API_TOKEN`.
4. Choose a poll interval; the defaults are fine to start.

A failed connection almost always means wrong host/port, engine not running, or a
token mismatch.

### 0.5 Your first five minutes

The engine is event-driven: it needs to observe real state changes before it has
anything honest to say. Expect this progression — **it is normal, not a fault**:

| When | What you will see | Why |
| --- | --- | --- |
| Immediately | Global entities populate; per-device power mostly `unknown` | No measurements/events yet |
| Minutes | `MEASURED` values appear for confirmed single-subject endpoints | A smart plug / appliance monitor reads its subject directly |
| Hours | `ESTIMATED` values appear for identifiable devices | Joint inference needs isolated state events |
| Days | Group estimates and model-backed estimates appear | Learning and matching need repetitions |
| Ongoing | Some devices stay `unknown` forever | Nothing can attribute them — see §5 |

- **Whole-home total** should match your incoming mains. If not, fix endpoint
  roles/phases before looking at any device value.
- **A device power sensor reading `unknown`** means the engine has no
  identifiable value — not that the device is off. See §2.
- **Per-device `unavailable`** has two causes. (a) **No estimate yet** — the
  topology is declared but inference has not produced an estimate for that
  device (most common right after install while the engine is still learning;
  the engine is healthy). The engine offers at most one estimate per device once
  available, so a healthy engine with no estimate shows `unavailable`, not an
  error. (b) **Engine unreachable or stale data** — the last successful poll is
  older than the unavailable threshold (`unavailable_after`, default 120 s, the
  same as `stale_after`; the integration requires `unavailable_after ≥
  stale_after`). Check `GET /api/v1/health` to tell them apart: with
  `"status": "ok"` and fresh snapshots you are in case (a) and just need to
  wait for events or add a scope; with an unreachable engine you are in (b).
  Each unavailable entity exposes a short `unavailable_reason` capability
  attribute (for example `not learned yet`, `engine unreachable`,
  `snapshot stale (no recent poll)` or `reason not reported`), so a dashboard
  card does not have to guess. Home Assistant drops `extra_state_attributes`
  for an unavailable entity but keeps capability attributes, so the reason is
  published there; whole-home and group entities carry their own reason too.
  On setup the integration re-adds registered entities that are absent from
  the current engine snapshot so they publish the capability even if the
  engine is not currently reporting that device or group; an entity that has
  never been registered still has no reason until it is first added.

Open **Open Web UI** on the WattMosaic App (App ingress) to see the same values
with the evidence behind each one: status, identifiability, bounds, version ids
and the reasons a device was placed where it was. The panel's primary tabs are
**Overview**, **Devices**, **Events**, **Topology**, **Matrix** and
**Data quality**; **Diagnostics** and **Debug** are grouped under a collapsed
**Advanced** disclosure in the navigation bar, which opens on click or when you
follow a deep link to one of those views. **Events** lists every stored event
group newest first, with clickable status counts (unresolved, confirmed,
detected, provisional, revised), a text search over group ids and sub-events,
and an *Open trace* link into Debug; Matrix is also reachable from the
Overview's Matrix summary card. All panel timestamps are explicit UTC
(`HH:MM:SS UTC` or `YYYY-MM-DD HH:MM:SS UTC`), so they compare directly with the
engine logs and with another operator's screen. The integration itself creates
no Home Assistant sidebar panel.
The gateway injects `X-API-Token` for ingress peers, so the browser never sends
the token. Measurements are read-only toward
Home Assistant; explicit panel actions (Discover apply, edge Pin/Reject,
drag-to-reparent, endpoint scope confirm/reject, Reset database) write to the
engine's topology, mapping or database (ADR-0043), and the integration declares
same-device monitor companion entities (voltage, current, power factor) for a
reader, which the engine reads without touching the HA registries (ADR-0028,
ADR-0044). The panel never switches or actuates a device.

### 0.6 The two things to configure first: endpoints and topology

The engine cannot guess which endpoint measures what.

1. Accept the HA power entities that are genuine measurement endpoints. Only
   accepted endpoints are ingested.
2. For a smart plug or appliance monitor that physically measures **one** device,
   confirm its `SINGLE_SUBJECT` scope. Only then can it produce `MEASURED`.
3. Review the typed topology edges: a single event never promotes an edge past
   `candidate`, and `provisional` edges are soft. Pin the ones you are certain
   about; reject the ones that are wrong.

### 0.7 If something looks wrong

| Symptom | First thing to check |
| --- | --- |
| All entities `unavailable` | Engine reachable from HA? `GET /api/v1/health` from the HA host |
| Total power is wrong | Endpoint roles/phases — mains must be incoming feeds, not branches |
| Everything is `unknown` | No accepted endpoints, no events, or no confirmed scope/edges |
| A device is always `unknown` | Probably genuinely unattributable — read §5 |
| Integration will not install | Repository must be public; check the Marketplace error text |

Full troubleshooting: [`troubleshooting.md`](troubleshooting.md).

### 0.8 Uninstalling

Removing the integration deletes its entities and config entry only. The engine
and its database are separate — see [`installation.md` §Uninstall](installation.md#uninstall).
Your learned history lives in the engine database, not in HA.

## 1. The core idea

Your home has one honest total: the incoming mains. It also has many unknowns:
which appliance contributed which watts. WattMosaic narrows that gap using
everything measurable, and is explicit about what remains unexplained.

The governing rule:

> **A plausible wrong number is worse than an honest gap.**

## 2. Reading a device's power value

Each device estimate carries several independent signals, exposed as separate
entities or attributes. The power sensor's state follows one rule: it shows the
point value only when the estimate is `MEASURED`, or `ESTIMATED` and
`IDENTIFIABLE`.

HA device names come from the engine's `display_name` for each estimate (the
physical device's name, e.g. `Plug` or `Master Ensuite Bathroom Toilet Pot
Lights`), then from the device's label in the engine matrix (`GET /api/v1/matrix`,
which names every engine device), and only when neither exists from a readable
fallback derived from the id (`Plug 2b1a` / `Load 2b1a`) — never the raw engine
id. Entity ids and unique ids are not affected by a display-name change:
existing entities keep `{entry_id}_{device_id}_{key}` and their entity ids.
Two consequences for an existing installation: (a) on setup the integration
replaces a generated registry `name` (a raw engine id or the readable fallback)
with the engine label when one is now available, and replaces its own old
shipped hub name **WattMosaic Engine** with **WattMosaic Integration**; a
human or user-chosen name (`name_by_user`) is never overwritten and the App
device is never touched; (b) entity ids that were allocated from an older slug
(such as `sensor.load_hall_power` for a device now named `Hallway Bathroom Pot
Light`) stay as they are: renaming an `entity_id` changes the long-term
statistics key and breaks dashboards, so rename it yourself only if you accept
that.

Per-device entities (one synthetic "Inferred load" device per engine device; the
measurement entities move to your real HA device when a link resolves):

| Entity | Key | Shows |
| --- | --- | --- |
| Power | `power` | watts or `unknown` — the estimate when publication is licensed |
| Energy | `energy` | engine-owned cumulative kWh (`total_increasing`, restored on restart) |
| Measurement source | `source` | `direct_measured` / `inferred` / `model_estimated` / `configured_prior` / `unknown` |
| Confidence | `confidence` | engineering score in `%` — **not** a calibrated probability |
| Evidence tier | `confidence_tier` | `tier_0_unknown` … `tier_4_verified` (an evidence grade, not a probability) |
| Sample count | `sample_count` | number of samples behind the current estimate |
| Model validity | `model_validity` | `valid` / `frozen` / `invalid` / `not_required` / `unknown` |
| Operating stage | `operating_stage` | the appliance's operating stage, when known |
| Last inference | `last_inference` | timestamp of the last inference cycle for this device |
| Data quality | `data_quality` | `good` / `degraded` / `stale` / `bad` / `missing` |
| Estimate status | `estimate_status` | `MEASURED` / `ESTIMATED` / `ALLOCATED` / `UNKNOWN` (HB §8.5) |
| Identifiability | `identifiability` | `identifiable` / `partially_identifiable` / `group_identifiable` / `non_identifiable` / `insufficient_evidence` (HB §8.4) |
| Running | `running` (binary sensor) | whether the device is running, when declared |

Bounds do not have their own sensors: justified bounds (`lower_w`, `upper_w`,
`bounds_basis`), the `group_id`, the provisional flag and the three version ids
(`topology_version_id`, `mapping_version_id`, `model_version_id`) travel as
attributes on the device's **Power** sensor. The group sensor additionally
carries `bounds_basis` (the `bounds.basis` field of the engine estimate). The
seven-component confidence vector is carried on the estimate as attributes (each
`[0,1]` or `None`).

The provenance and diagnostic sensors (measurement source, confidence, evidence
tier, sample count, model validity, operating stage, last inference, data
quality, estimate status and identifiability) are registered under Home
Assistant's **diagnostic** entity category, so auto-generated dashboards stay
focused on power, energy and running. They remain ordinary entities with the
same ids and can still be placed on any dashboard. New entities get the
category when first registered; on setup the integration fills it in for
existing entries that still have no category (including devices that have no
estimate yet and are therefore never re-added). A category you chose yourself
is left alone, and only the category is written — entity ids and unique ids
never change.

### Estimate status — *what kind of value is it*

| Status | Meaning | Trust |
| --- | --- | --- |
| `MEASURED` | A confirmed single-subject endpoint read exactly one device or component. | Direct reading; one source reader. |
| `ESTIMATED` | Solved from endpoint measurements, state events and a validated model. | Depends on identifiability and isolation. |
| `ALLOCATED` | A share of an identified group sum, with a stated allocation rule. | A group result, never invented per-member watts when inseparable. |
| `UNKNOWN` | Insufficient evidence. | No device value is invented; bounds and a reason are given. |

### Identifiability — *did the measurements actually separate this device?*

Identifiability is independent of status. A subject that shares a measurement
row with another, with no distinguishing evidence, is `non_identifiable`:
its power sensor reads `unknown` and only justified bounds are published. A
non-separable set is reported as a **group** (`group_identifiable`), and its
identified sum gets its own group sensor. Model priors are never used as bounds
and never turn an unidentifiable subject into a number.

A clean **OFF** transition is the exception that proves the sign rule. Event
inference solves a signed *change* (`ΔP < 0`), which stays in the event record,
history and learning evidence, but a negative delta only says the load dropped;
it does not identify the power it still draws afterwards. The published
estimate is therefore `UNKNOWN` with `point_w = None`,
`identifiability = insufficient_evidence`, the non-negativity bound
(`lower_w = 0`, no upper bound), an empty confidence vector and
`unavailable_reason = negative_transition_published_as_unknown` — never a
negative watt value and never a fabricated `0 W`/OFF level. A generator whose
model predicts negative power keeps its signed value. The next positive
transition or steady reading replaces the unknown with an estimated level.

A stored historical record from before negative power was refused for consumer
loads can also be negative. Those rows are never rewritten; when
`/devices/{id}/records` or `/events/{id}` returns them, a negative device point
is shown as unknown (`point_w = None`, the non-negativity bound, empty
confidence) with `unavailable_reason = negative_estimate`, never as a negative
watt. Signed reader residuals stay signed.

### Confidence — *how well supported*

A seven-component vector (measurement quality, event association, model fit,
topology consistency, identifiability, sample coverage, freshness), each in
`[0,1]` or `None`. There is no single blended score. Do **not** read a component
of `0.8` as "80% chance this is exactly right" — it is an engineering signal, not
a calibrated probability. See [`docs/confidence_model.md`](confidence_model.md).

## 3. Whole-home entities

| Entity | Key | What it means |
| --- | --- | --- |
| Total incoming power | `total_power` | Sum of the incoming feed endpoints. Never the sum of branches. |
| L1 power | `l1_power` | Phase 1 incoming power, sign preserved. |
| L2 power | `l2_power` | Phase 2 incoming power, sign preserved. |
| Directly measured power | `direct_measured_power` | Sum of single-subject endpoint readings. |
| Inferred power | `inferred_power` | Sum of jointly inferred device estimates. |
| Model power | `model_estimated_power` | Sum of model-estimated device values. |
| Unknown / unattributed power | `unknown_power` | Measured total minus everything attributed. **This is a feature.** |
| Power reconciliation error | `reconciliation_error` | Signed balance mismatch (null when a term is absent). |
| Accounted fraction | `accounted_fraction` | Percentage of mains attributed to estimates/groups. |
| Data quality score | `quality_score` | Aggregate endpoint health (`%`). |
| Engine status | `engine_status` | `ok` / `degraded` / `error` / `offline`. |
| Last snapshot | `last_update` | Timestamp of the last successful snapshot poll. |

Binary sensors: `engine_reachable` (connectivity) and `learning_active`
(active learning). Residual per reader is not a sensor; read it from the
snapshot's `residual_estimates` or `/api/v1/residuals`.

Whole-home entities live on the integration's hub device, **WattMosaic
Integration**. It is deliberately named differently from the App/Add-on device
(**WattMosaic Engine**): keeping one name for both made Home Assistant suffix
colliding entity ids with `_2`. On an existing installation those `_2` ids are
left as they are (renaming them would break dashboards and statistics); new
installs get unsuffixed ids. If a whole-home sensor is `unavailable`, its
`unavailable_reason` attribute says why (`engine unreachable`, `no snapshot
yet`, `snapshot stale (no recent poll)`, `reconciliation not reported`,
`reconciliation data is stale` / `missing` / `bad`).

If "unknown" is large, that is the system being honest, not broken. Check for a
genuinely unmonitored load or a topology error.

## 4. Endpoints and topology

An endpoint is a CT, smart plug or appliance monitor that produces samples. It
has a declared scope, phase, polarity and a time-scoped configuration revision.

- **Scope**: a plug or appliance monitor whose scope is exactly one device or
  component can be set to `SINGLE_SUBJECT` and, once confirmed, yields
  `MEASURED`. A circuit CT never gets this scope automatically. A circuit feeding
  one appliance is still an ordinary branch row.
- **Phase / polarity / paired legs**: set `l1`, `l2`, `both` for a 240 V circuit;
  mark an inverted CT as `inverted`; pair the two legs of a double-pole load so
  it is modelled once.
- **Nesting**: typed parent/child edges are inferred from containment evidence
  and versioned. Physically trace the panel; never infer nesting from names.
  A single event never promotes an edge past `candidate`.
- **Independent versions**: moving a plug never touches a power model.

## 5. Describing your devices

WattMosaic asks you to describe each device on three independent axes. None is
guessed from a name.

### Axis 1 — Is it connected to Home Assistant?

`connected` (HA has an entity), `not_connected` (non-smart; only its endpoint sees
it), or `unknown`. A non-smart device on a circuit of its own is still solvable;
it simply has no control signal to corroborate it.

### Axis 2 — How closely is it monitored?

`shared` (a sub-meter carries this device plus others), `home_total_only`
(no sub-meter; only the incoming monitor sees it), `unmonitored`, or `unknown`
(derived from the endpoint graph). There is no private-measurement level.
Declaring `shared` makes the row an upper bound, so a 40 W lamp on a 300 W
circuit is reported as 40 W (a configured prior), not 300 W.

### Axis 3 — How does power relate to its control?

`fixed`, `variable`, `complex` (a multi-state controller whose signal may not
prove load), or `unknown`. For `complex`, the mode entity is context only:
runtime must come from a declared load entity or the endpoint. A mode such as
`heat_cool` never unlocks a watt value.

### What counts as "running"

Only an entity describing **runtime** can tell WattMosaic a device is on. A power
sensor is a measurement, never a state entity — a bridge blip would otherwise
manufacture two false transitions. A confirmed controller label mapped to `load`
is the one assertion that may supply watts on its own.

## 6. Mapping and the matrix

WattMosaic proposes device↔endpoint mappings from measured evidence, never from
name similarity. The **mapping matrix** (`/api/v1/matrix` and the panel's Matrix
view) is a device-by-reader grid with drill-down: each cell carries structured
mapping and contribution evidence. A proposal stays a candidate until confirmed;
a wrong confirmation is worse than none, so leave uncertain ones unconfirmed.

Only a confirmed mapping produces a CONFIRMED cell or an individual watt value.
Lights on a shared lighting circuit stay `None` with an honest
`shared_ct_mapping_unconfirmed` reason until you confirm which light that circuit
serves; a confirmed light resolves its watts and confidence. Retired or rejected
mappings do not appear in the matrix, and confirming or retiring a mapping
refreshes the affected cells automatically.

## 7. Learning

Learning happens automatically from normal operation. A good learning sample
has a device state change, a matching endpoint delta, no other device changing
at the same time, and fresh measurements. Samples that fail these tests are
recorded with a reason (`concurrent_events`, `stale_measurement`,
`ambiguous_topology`, `insufficient_magnitude`, and so on).

Legacy models fitted on whole-circuit power are retired to read-only; new models
are retrained from device-attributed **delta** evidence, and a model is promoted
only when it beats the active one on held-out data. A device may stay
`model_status: pending` for a long time — that is correct if its usage is always
concurrent with other loads.

## 8. Groups

Where several devices toggle together, their individual watts are not
identifiable. They are reported as one **device group** with an identified sum
and justified bounds; members keep `None`. Each group gets its own power sensor
on a synthetic "WattMosaic group" device. Two true numbers beat six invented
ones.

## 9. Understanding the residual

```text
residual_w = main_w − identified_w − group_w − unknown_w
```

`unknown_w` is the sum of the newest inference result's constrained
unknown-scope estimates; it is `null` when there are none or when any scope is
unconstrained, and it is never filled with a fabricated `0.0`. A residual on
its own is not split into unknown loads. When `unknown_w` is `null`, the
residual still closes against mains as
`residual_w = main_w − identified_w − group_w`, so the unmodelled gap stays
visible in the residual. When `unknown_w` is numeric, `snapshot
.unknown_estimates` carries the same scopes/values plus the source event group
and versions, so the figure is reproducible from the payload; a `null`
`unknown_w` has no provenance entries. The residual itself is never divided
among devices, and a large residual usually means a load has no endpoint and
no model (expected), or topology is wrong. A per-reader residual is the
arithmetic `measured − known_contrib − unknown`: when that would be negative,
the reader residual is reported as absent (`null`), never as a negative load
and never as a fabricated 0 W (HB §18). A measured `0 W` is still published as
`0`. Use `GET /api/v1/snapshot`, `/residuals` and the per-estimate evidence to
see what supported each value.

## 10. Using the services

| Service | Effect | Confirmation |
| --- | --- | --- |
| `start_learning` / `pause_learning` / `resume_learning` | Control learning; inference continues. | No |
| `accept_sample` / `reject_sample` | Curate a learning sample. | Reject requires `confirm: true` |
| `rebuild_model` / `reset_device_model` | Retrain or discard a model. | Reset requires `confirm: true` |
| `freeze_model` / `unfreeze_model` | Protect a model from promotion. | No |
| `run_diagnostics` | Produce a health report. | No |
| `export_device_data` | Export results, samples, model versions. | No |

`reset_device_model` is destructive to learned state; export first if you care
about the history.

## 11. Common questions

**Why is a device's power `unknown` when it is clearly on?**
Either it has no confirmed single-subject endpoint, or its evidence is
confounded / non-identifiable. Check `estimate_status`, `identifiability` and the
bounds in `/api/v1/devices/{id}`.

**Why did a device's power become `unknown` right after it switched off?**
Switching off is a negative change (`ΔP < 0`); it shows how much power dropped,
not the level the load draws afterwards. The signed change stays in the record
and learning evidence, while the published estimate is `UNKNOWN` with
`unavailable_reason = negative_transition_published_as_unknown` until the next
reading or steady estimate. It is not published as a negative value or as 0 W.

**Why does an older history entry say unknown instead of a number?**
Before dev.37 the engine could store a negative consumer estimate (a load whose
reading dropped below zero). The stored row is kept as evidence, but the read
views show it as unknown with `unavailable_reason = negative_estimate` and the
non-negativity bound. No action is needed; the next reading or steady estimate
replaces it.

**Why did my HA history get gaps where it used to show 0 W?**
Unknown now publishes as `unknown` rather than a fabricated 0 W (DEC-25). HA
records a gap; past history is not rewritten. Energy integration never integrates
a null.

**Can I trust the numbers for billing?**
No. Use a confirmed measurement endpoint's energy for accounting. Estimated
values are estimates with stated limitations.

**Why does the total not match the sum of devices?**
It should not: the difference is the residual and the unknown load, by design.
