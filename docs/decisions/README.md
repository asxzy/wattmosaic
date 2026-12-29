# Architecture Decision Records

Format: ID · date · status · context · decision · consequences.

---

## ADR-0001 — Engine owns all inference

**Status:** Accepted · 2026-11-05

**Context.** Two implementations of the math (one in HA, one in the engine) would
diverge and both would be untrustworthy.

**Decision.** The HA integration is a thin REST client. All inference, learning
and persistence live in the engine.

**Consequences.** Integration is restart-cheap and stateless beyond entity
restoration. The engine must be reachable for entities to be available, which is
acceptable and explicit.

---

## ADR-0002 — Read-only HA access via WebSocket

**Status:** Accepted · 2026-11-05

**Context.** REST `/api/states` polls lose cadence information and cannot observe
transitions between polls.

**Decision.** Subscribe to `state_changed` over WebSocket; use read-only
registry commands. No service-call path exists in the codebase.

**Consequences.** True transition timestamps are captured. Requires robust
reconnect logic. Production safety is structural, not policy-based.

---

## ADR-0003 — `last_updated` is not a measurement timestamp

**Status:** Accepted · 2026-11-05 · **Evidence:** `data/ct_update_profile.json`

**Context.** Median observed CT state-update interval is **15.7 s**, not the
assumed ~2 s. Some channels exceed 30 s. Home Assistant exposes no hardware
sample timestamp for a polling power integration.

**Decision.** Every measurement carries `state_timestamp`, `received_at` and an
optional `physical_timestamp`. Staleness is computed from `state_timestamp`.
Repeated identical values are flagged `repeated=True` and are not counted as new
evidence for learning.

**Consequences.** Event windows are derived from observed cadence
(configurable), never a hardcoded 2 s. Learning samples from stale channels are
rejected with `stale_measurement`.

---

## ADR-0004 — SQLite with WAL and versioned migrations

**Status:** Accepted · 2026-11-05

**Context.** HA OS App containers have modest resources; a separate database
server would be disproportionate.

**Decision.** SQLite in WAL mode, `PRAGMA user_version` migration tracking,
atomic per-migration transactions, bounded retention.

**Consequences.** Single-writer model; all writes serialized through one
`Database` instance. Crash recovery via WAL replay. Future migration to
PostgreSQL is possible behind the repository boundary.

---

## ADR-0005 — Interpretable solvers, no deep learning

**Status:** Accepted · 2026-11-05

**Context.** False attribution is worse than admitting ignorance.

**Decision.** Start with robust baselines, constrained NNLS, residual analysis,
identifiability checks. Use probabilistic/deep methods only with demonstrated,
measured improvement.

**Consequences.** Every estimate can be explained. Ambiguity is an explicit
output. Accuracy may be lower than a black box but is honest.

---

## ADR-0006 — Unknown residual is preserved, never distributed

**Status:** Accepted · 2026-11-05

**Context.** Forcing device estimates to sum to mains creates plausible but
fabricated values.

**Decision.** `Reconciliation.unknown_residual_w` is a first-class output.
Devices with insufficient evidence get `source=unknown` and no invented power.

**Consequences.** Users see honest accounting. Acceptance tests assert the
residual is preserved.

---

## ADR-0007 — Confidence is an engineering score

**Status:** Accepted · 2026-11-05

**Context.** A number in [0,1] invites interpretation as probability.

**Decision.** Confidence combines measurement quality, supporting CT count,
model validation, event isolation, topology certainty and residual magnitude.
`confidence_is_calibrated` is always `false` until a calibration study exists.

**Consequences.** UI labels it "confidence score", not "probability".

---

## ADR-0008 — Topology is candidate until confirmed

**Status:** Accepted · 2026-11-05

**Context.** Name-token matching produced plausible but unverified CT↔device
links (e.g. "Bar Fridge 1/2").

**Decision.** Auto-derived topology is `topology_status=candidate`. Inference may
run with reduced confidence but the user must confirm relationships. Confirmed
topology bumps a version.

**Consequences.** No silent commitment of wrong electrical assumptions.

---

## ADR-0009 — Separate main-panel measurement groups

**Status:** Accepted · 2026-11-05

**Context.** A typical multi-panel install exposes two energy-monitor units
plus a separate feed CT pair. Their nesting is not documented anywhere
accessible read-only.

**Decision.** Model them as separate measurement groups. Do **not** sum all six
main channels. Provide configurable containment for when the user confirms.

**Consequences.** Prevents double counting the most consequential quantity in the
system. Documented as an open ambiguity.

---

## ADR-0010 — Double-pole loads are one logical device

**Status:** Accepted · 2026-11-05, amended 2026-11-09

**Context.** Several loads appear as channels named `*_ct1` / `*_ct2`, one leg
per phase. Naming alone does not prove they are a pair.

**Decision.** A paired CT set is one `DeviceTopology` with `double_pole=true` and
`phase=BOTH`. Its power is the sum of both legs, modelled once.

**Amendment — a pair belongs to one device, and only the engine may assume it.**
`paired_ct_id` is free text: the discovery heuristic pairs any two channels whose
ids end `_ct1`/`_ct2`, and a user can pair anything. Summing a declared pair
unconditionally meant that two *independent* circuits, each already its own
device, each reported the other's power as well. That happened on a real install
and was visible in the integration's own energy entities: two separate lighting
devices both reached 5.0904 kWh over the same window.

A partner is therefore the other leg only when it exists, is enabled, and names
the **same `device_id`** (`TopologyGraph.double_pole_leg`). `attribution_ct_ids`,
`most_specific_branch_group` and `resolve_direct` all consult it, and
`validate_assignments` rejects the pairing at entry with `pair_crosses_devices`.
The alternative — dropping pairing altogether — would halve a genuine 240 V
load, so the rule is ownership, not the absence of a declaration.

**Consequences.** Prevents treating a 240 V appliance as two appliances and
prevents double counting. A cross-device declaration is now an error the user
sees, rather than silent duplicate attribution.

---

## ADR-0011 — Three orthogonal device axes

**Status:** Accepted · 2026-11-06

**Context.** Devices were previously described by a single implicit dimension
(how they were measured). That is not enough to decide what can honestly be
claimed. A non-smart garage opener on a dedicated CT is *fully measured* but has
no control signal; a smart dimmable lamp visible only through the home total is
*controllable but barely measured*; a thermostat emits a control signal that
frequently does not correspond to its own burner. Collapsing these into one
enum forces a false choice and loses the information needed to attribute power.

**Decision.** Every device is described by three independent axes:

1. **HA connectivity** — `connected` (HA has an entity and may be able to start
   it) / `not_connected` (non-smart; only the CT sees it) / `unknown`.
2. **Energy monitoring** — `dedicated` (a CT measures it and nothing else) /
   `shared` (a sub-meter carries it plus others) / `home_total_only` (no
   sub-meter, only the home energy monitor) / `unmonitored` / `unknown`.
3. **Power behaviour** — `fixed` (constant watts while running or idle:
   always-on lamp, garage opener operating) / `variable` (power follows a control
   value: dimmable light, variable-speed fan) / `complex` (multi-state controller
   where the emitted signal may not prove load, e.g. thermostat fan/ventilation/
   humidifier).

Monitoring is derived from **co-occupancy of attribution CT rows**, not from
`CTType`: a device that owns a branch CT alone is dedicated in fact even when
that CT is nominally a "branch" channel. Only when another topology device
shares the rows is a device `shared`.

Configuration is **projected into topology metadata** rather than stored in a
parallel channel, so ingestion, inference and learning cannot disagree. The
projection bumps the topology version. `state_entity_ids` is evidence-owned and
is never rewritten: user declarations live in `config_load_entity_ids`.

**Consequences.**

* Removing a configuration restores the device metadata exactly.
* A user-declared `shared` overrides the CT graph. The row then becomes an
  **upper bound**, not this device's measurement: level-2 inference is blocked
  for it, the solver receives a slack column for the row, and a value may only
  come from a configured prior (Tier 1).
* A `shared` row whose siblings are all modelled stays solvable — the slack is
  only added when siblings are unmodelled, otherwise a legitimate multi-device
  separation would be thrown away.
* All axes default to `unknown`, so a partially filled configuration is honest
  rather than silently defaulted.

---

## ADR-0012 — Mode entities are context, never load evidence

**Status:** Accepted · 2026-11-06 · **Evidence:** 7-day recorder history

**Context.** Treating any entity attached to a device as proof of runtime
fabricates load. Typical observations from a real install:

| Entity kind | Observation | What it actually is |
| --- | --- | --- |
| `climate.*` thermostat | setpoint mode (`heat_cool`) in the overwhelming majority of rows | mode, not runtime |
| `water_heater.*` tank | `comfort` in ~96 % of rows | controller mode |
| `water_heater.*` on a spa/pool | `Cooling` 106 / `Heating` 60 / `Idle` 24 | real multi-state controller, but `Cooling` ≈ 22 W while `Heating` ≈ 4.5 kW |
| `binary_sensor.*_zone_heating` | tracks its CT | actual runtime |

The global `ON_STATES` set also wrongly contains `cooling`, which would turn a
22 W standby state into a 4.5 kW heater.

**Decision.**

1. A **mode** entity never contributes load and never proves runtime. It only
   selects which profile/stage applies.
2. Runtime must come from a **declared load entity** (`state_entity_ids` or
   `controller.load_entity_ids`) or from the CT. If neither exists, the device
   falls through to Tier 1/0 rather than inventing watts.
3. A controller label mapped with `role=load` **and** `confirmed=true` *may*
   supply a watt value — an explicit opt-in, because it is an assertion rather
   than a measurement.
4. Domain rules are conservative: `climate`, `water_heater`, `select`,
   `input_select`, `scene`, `script`, `automation`, `button`, `event` and
   `update` are mode-only; `binary_sensor` (with `running`/`heat`/`cool`/
   `occupancy`/`power`-style device classes), `light`, `switch`, `fan`,
   `humidifier`, `media_player`, `vacuum`, `valve`, `cover` and
   `input_boolean` are runtime.
5. A `climate`/`water_heater` entity declared as a state entity is not rejected.
   It is **deterministically reclassified** to mode with a
   `mode_entity_reclassified:<entity>` reason. This is the natural user mistake;
   an error would help less than a transparent correction.

**Consequences.** A state value in `device_states` is only evidence when the
topology declares a load entity for that device (`has_declared_load_signal`).
Without it, Tier 4 (`verified`) is unreachable — verified by hand before pinning.

---

## ADR-0013 — Confidence tiers grade evidence; the score measures trust

**Status:** Accepted · 2026-11-06

**Context.** ADR-0007's numeric score ranks two devices well but is a poor label:
`0.62` does not tell a user whether the number came from a dedicated CT or from
an unvalidated model.

**Decision.** Report an **ordered evidence grade** alongside the score:

| Tier | Meaning | Typical score |
| --- | --- | --- |
| `tier_0_unknown` | no evidence supports a device-level value | 0.00–0.25 |
| `tier_1_modelled` | a configured prior or a model only | 0.20–0.65 |
| `tier_2_inferred` | separated from CT rows, uncorroborated | 0.45–0.85 |
| `tier_3_measured` | a CT measured it, or a corroborated share | 0.30–0.97 |
| `tier_4_verified` | measured **and** independently corroborated, fresh | 0.60–1.00 |

Tier 4 requires: a declared load signal or a model agreeing within tolerance,
**and** a fresh sample, **and** no contradiction between the CT and the declared
state.

The tier and the score are **independent outputs**. The score is never rewritten
to fit the tier: clamping it into a per-tier band erased the difference between a
fresh and a repeated sample within one tier, which is a real distinction. When
the two diverge (a stale dedicated CT keeps its evidence grade while its score
collapses) a `tier_score_divergence:<score>_outside_typical_<low>_<high>` reason
is attached instead of hiding it.

Neither value is calibrated. `confidence_is_calibrated` remains `false`, and
`GET /api/v1/confidence_tiers` reports `calibrated: false` per tier.

**Consequences.**

* The tier answers *how the value was obtained*; the score answers *how much to
  trust the number right now*.
* Tiers are persisted on `inference_results` (migration 5), so history keeps its
  evidence grade rather than silently degrading to `tier_0_unknown`.
* Reports stay stratified by tier, device type and monitoring level; a single
  aggregate accuracy figure is still forbidden (the underlying truth set does
  not exist).

---

## ADR-0014 — A power entity is measurable, not state-bearing

**Status:** Accepted · 2026-11-06 · **Evidence:** live `device_events` table

**Context.** An entity↔device link serves two different purposes, and conflating
them is destructive. A learning sample needs to know **which CTs measure** a
device, and that includes the CT's own power entity (`sensor.water_heater_power`). But
the device's *runtime* state (`on`, `off`, `Heating`) is a separate question,
answered by a `switch`/`binary_sensor`/`light`.

The engine kept one link map and wrote any linked entity's value into
`device_states[device_id]`. Numeric watt readings do not reach that path —
`HASource` consumes them as measurements and returns early — but availability
changes do. A CT bridge blip (`unavailable`, `unknown`, `restored`) replaced the
real state, and the next genuine reading of the runtime entity looked like a
transition *back*. One blip therefore manufactured two phantom transitions. The
live `device_events` table holds 16 such rows across 16 CT power entities.

A second conflation made per-device configuration inert: user-declared runtime
entities were correctly projected to `config_load_entity_ids` (ADR-0011), but the
link map only read the evidence-owned `state_entity_ids`, so a configured switch
was never observed at all.

**Decision.**

1. Links carry **both** kinds of entity, because measurement needs both.
2. Only **runtime state entities** — `state_entity_ids` ∪
   `config_load_entity_ids` ∪ `link_state_entity_ids` (ADR-0028) — may be written
   into `device_states`.
3. A CT power entity's event is still persisted (it is a real observation) but is
   counted under `power_events_not_state` and never becomes device state.
4. `state_key` follows the same rule: an entity that is not a runtime source is
   passed through under its raw entity id, never mapped onto a device key.

**Consequences.** Runtime state survives CT churn, so state-transition inference
and learning see real transitions. The held-out count is visible in `/status` and
Prometheus, so the distinction is auditable rather than silent. A device with no
runtime entity honestly has no state — it is never given one by a power reading.

---

## ADR-0015 — A silent channel is stale, not zero

**Status:** Accepted · 2026-11-07 · **Evidence:** live `ct_samples`, `state_changed`
cadence

**Context.** Most power integrations are **push-on-change**: they publish a new
state only when the value changes. A circuit that is genuinely idle therefore
stops publishing, and its last state sits unchanged at exactly `0.0 W`. In a
real installation 8 of 38 CT channels behaved this way, with
`min == max == 0.0` over 47 samples while changing channels accumulated ~2 570
samples at a 15.7 s cadence. Home Assistant's `last_updated`, `last_changed` and
`last_reported` were all equally stale, so the silence is upstream and real —
not an engine or bridge fault. Two of the eight recovered later, when the
circuit drew power, which proves the sensor was alive the whole time.

After the buffer retention (240 s) elapses, `SampleAligner` prunes the channel
entirely and the window reports `missing`. Six devices that depend on those
channels consequently report `quality_status=missing`, and the integration marks
their power entities `unavailable`.

The tempting fix is a periodic `get_states` resync, which would re-observe the
held `0.0` and restore a value. That fix is wrong for a reason worth recording:
the value is not new. Re-observing it does not make it a measurement.

**Decision.**

1. **A channel that has not published is `stale`/`missing`, never `0 W`.** The
   engine does not manufacture a reading from silence, and it does not publish a
   held value as a current measurement.
2. **Age is measured from `state_timestamp`, never from arrival** (ADR-0003). A
   resync would therefore produce `age_seconds ≈ 7 200`, `quality=stale`, and
   `is_usable() == False` — so a resync changes nothing user-visible and is not
   implemented.
3. **A stale or missing channel does not zero the device.** The device reports
   `quality_status=missing` with `power_w=0.0` flagged
   `power_w_is_placeholder: True`; the real power stays in
   `Reconciliation.unknown_residual_w` (ADR-0006).
4. **A fresh `0.0` is still a measurement.** Push-on-change is not the only
   behaviour: a sensor that polls on a timer reports `0.0` with a current
   `last_updated`. Freshness is decided by the timestamp, never by the
   value.

**Consequences.** An idle circuit shows `unavailable` rather than a confident
`0 W`. That is honest but visually noisy, so the cause is documented
(`docs/troubleshooting.md` §3) and the channel is named in the quality report
(`missing_sample (no sample in window)`). A device whose circuit genuinely
switches between off and a fixed load can be configured instead of relying on
the CT. The engine keeps no "held value" concept: there is one rule, and it is
the timestamp rule.

---

## ADR-0016 — Health is judged by the process that holds the credential

**Status:** Accepted · 2026-11-07

**Context.** The App ships a Docker `HEALTHCHECK` and a Supervisor watchdog. The
engine API is token-protected, and the token reaches the container as an App
option that `run.sh` maps to `WM_API_TOKEN` *inside PID 1*.

A Docker health probe is a separate `exec` built from the container
configuration, not from PID 1's runtime environment. In 0.1.0 the probe called
`/api/v1/health` directly and read `WM_API_TOKEN` from its own environment,
which is always empty. Every probe was therefore unauthenticated, the gateway
returned 401, and Docker never reported the container healthy. The Supervisor
waited 120 s, logged `Timeout while waiting for app … to start`, and its
watchdog restarted the app on every `UNHEALTHY` event — indefinitely.

**Decision.**

1. **The probe asks the gateway, not the engine.** `healthcheck.py` calls the
   gateway's unauthenticated `/healthz`, which already performs the real check
   (engine `/api/v1/health` with `ok|degraded`, database integrity, HA
   connection state) using the token the gateway holds.
2. **Secrets are not duplicated into the container environment.** The
   alternative fix — declaring `WM_API_TOKEN` in `config.yaml`'s `environment:`
   — would copy the secret in plaintext and put it in `docker inspect`. It is
   rejected.
3. **The probe must reach a terminal state inside the startup window.** The
   Supervisor waits 120 s. `start_period + retries x (interval + timeout)` must
   stay below it; 0.1.0's 90 + 3 x 30 = 180 s could never report in time.

**Consequences.** One credential holder per concern: the engine holds the HA
token, the gateway holds the API token, and the probe holds nothing. A probe can
no longer pass by being more privileged than the process it is checking. The
timing bound is asserted by a test, so a future tweak that reintroduces a
too-slow probe fails CI rather than a user's install.

---

## ADR-0017 — An empty API token narrows the audience; it does not disable the API

**Status:** Accepted · 2026-11-07

**Context.** `api_token` is optional. 0.1.0 logged
"the engine API is unauthenticated (acceptable only inside the Supervisor
network)" but the gateway did the opposite: with no token configured it returned
401 to *every* peer that was not the Supervisor ingress proxy. The integration,
which runs in Home Assistant Core, could not reach the engine at all on a
default install — and the health probe could not either (ADR-0016).

**Decision.**

1. **No token means "no credential to check", not "deny everything".** The
   gateway serves peers that can only be inside the App's own Docker network:
   loopback and the Supervisor network (`172.30.32.0/23`). Everything else is
   refused.
2. **A published host port still fails closed.** Those networks do not include
   a host-published mapping, so exposing the port without setting `api_token`
   does not open the API.
3. **The log line must describe what the code does.** It now names the actual
   audience instead of claiming the API is unauthenticated everywhere.

**Consequences.** The default install works without a token, which is the
documented behaviour, and the security posture is unchanged for anyone who
exposes the engine. `api_token` remains the mechanism for trusting clients
outside the Supervisor network.

---

## ADR-0018 — Liveness probes must not do verification work

**Status:** Accepted · 2026-11-07

**Context.** ADR-0016 made the container probe ask the gateway's `/healthz`,
which proxies `/api/v1/health`. That endpoint called
`Database.integrity_check()`, which issues `PRAGMA integrity_check` — a scan of
the *entire* database file. On a 392 MB database it measured 1.2 s warm and
6.8 s cold, executed synchronously on the asyncio event loop.

The two defects composed: while the probe could never authenticate (0.1.0) the
expensive path was dead code; the moment 0.1.1 fixed authentication, the probe
began running a whole-file scan every 5 s. Measured in the real 0.1.1 container
against a real database, `/healthz` took **1.1–2.3 s per call**. That blocks
ingestion and inference for the same duration, and the 8 s probe timeout leaves
little margin on slow App storage — a timeout reports `unhealthy`, which the
Supervisor watchdog answers by restarting the app.

**Decision.**

1. **Separate liveness from verification.** `Database.ping()` is `SELECT 1`;
   that is what `health()` calls. `Database.integrity_check()` remains the full
   scan and is never called from a probe path.
2. **Verify once, report always.** `EngineCore.verify_integrity()` runs at
   startup, logs the verdict, and caches it. `health()` reports the cached
   verdict, so a corrupt file still surfaces as `error` instead of looking
   healthy because nothing re-scans it.
3. **Expensive work is opt-in.** Diagnostics may still run the full scan on
   demand; nothing scheduled may.

**Consequences.** Health cost dropped from ~1200 ms to 0.006 ms per call in
process (26 ms over HTTP, dominated by the gateway hop). A probe failure now
means the process is genuinely unwell, not that it happened to be scanning its
database. The rule generalises: anything the Supervisor polls on a timer must be
O(1), because a slow probe is indistinguishable from a dead app.

---

## ADR-0019 — A fresh install must bootstrap a candidate topology, and health must say so

**Status:** Accepted · 2026-11-07

**Context.** The engine shipped `discover_candidate_topology` and
`docs/installation.md` promised that "WattMosaic discovers CT channels and
proposes device mappings". Nothing called the function: its only importer was
its own unit test. On an installation with an empty database the engine started,
connected to Home Assistant, ingested every sample, and returned
`{"skipped": "no topology configured"}` from every inference cycle. That return
value was never logged and `/health` reported `ok`.

The user-visible result was exactly what a bug report described: the integration
existed and the CT-level entities existed, but no per-device power or energy was
ever published. Every probe was green because nothing the engine *reported* was
false — the engine simply had nothing to attribute power to and said nothing
about it.

Wiring discovery up as written would not have helped. Its classifier treated any
channel whose id contained `"main"` as an incoming service feed, which on a real
36-channel installation classified 21 channels as mains, and it emitted
`devices: []`, which the API's own validation rejects ("topology must contain at
least one device").

**Decision.**

1. **Startup bootstraps a candidate, once.** `EngineCore.bootstrap_topology()`
   runs after ingestion starts, only when the database holds no topology, and
   only ever writes a **candidate**. It never overwrites an existing topology,
   never confirms one, and never invents device state links.
2. **Wait for the first state snapshot.** `HASource.start()` only *schedules* the
   connection and returns, so an immediate read sees an empty cache. Startup
   therefore waits up to `TOPOLOGY_BOOTSTRAP_WAIT_S` (30 s) for the first
   subscription.  An empty state list is reported as **deferred**, not as
   "no monitor": the two conditions have different remedies.
3. **Retry while nothing is configured.** If Home Assistant is slow, restarting,
   or down at startup, the inference cycle retries discovery at most once per
   `TOPOLOGY_RETRY_INTERVAL_S` (60 s).  Without this the engine would sit inert
   until the next process restart — the same silent no-op, just narrower.
4. **Discovery is structural.** The anchor is a hardware device exposing several
   power entities (a multi-channel monitor), never a brand name and never a bare
   smart plug. Roles come from position inside that monitor: the shortest paired
   `ct1`/`ct2` stem is the panel feed. A stem with exactly two legs is one
   240 V device; three or more legs are separate circuits sharing a name
   (defect #28); monitor aggregate entities (`_total_power`, `_sum`) are never
   circuits. Every non-main channel is owned by a device, so no measured circuit
   is left unattributable.
5. **A missing topology is not `ok`.** `/health` reports
   `details.topology = {configured, status, version, channels, devices}` and
   returns `degraded` when `configured` is false, with the reason attached.  The
   silent skip in `run_inference_once` logs a warning once per process instead
   of returning a value nobody reads.

**Consequences.** A fresh install is useful immediately after it connects: the
candidate topology is enough to publish per-device power and energy, and the
integration creates those entities dynamically as results appear. The user still
confirms roles, phases, pairings and state links; a candidate is never presented
as fact. Health now distinguishes "running and working", "running with nothing to
do", and "broken", which is the distinction the original report could not make.

Discovery remains heuristic and is labelled as such. It cannot know that a
circuit is a *named* appliance, cannot resolve a device with no state entity, and
cannot split two appliances behind one branch CT — that is a topology the user
must author, and `run_inference_once` preserves the residual rather than guessing.

---

## ADR-0020 — Energy publishes the engine's total; it does not pin it

**Context.** The integration published `InferenceResult.energy_kwh` through
`util.monotonic_energy()`, which returned the previous value whenever the engine
reported anything lower. The stated reason was that Home Assistant "would add the
whole total again" on a decrease. That reason is wrong.

Home Assistant's statistics compiler (`components/sensor/recorder.py`,
`_compile_statistics`, `TOTAL_INCREASING` branch) calls `reset_detected()`, which
treats a drop below 90 % of the previous value as a meter reset, then continues
the sum from the new value. It does **not** re-add the old total. Publishing the
raw total after a database reset therefore adds only the post-reset energy.

Pinning was worse than the problem it claimed to solve. Because the engine's new
total can never climb back to a value that was pinned during a reset, the sensor
stops advancing permanently. A measured series (12.6 → 0.0 → 0.1 → 0.2 → 0.5 kWh)
publishes `12.6` at every step: the meter is frozen for the life of the entity,
and all future energy is silently lost.

**Decision.**

1. **The engine owns the total; the integration publishes it verbatim** when the
   reading is publishable, including a decrease. A reset becomes visible in Home
   Assistant and statistics resume.
2. **Publishability gates the value.** A stale, missing or bad-quality reading is
   not forwarded; the previous total is republished unchanged. Without this gate
   one degraded sample could hand a bogus total to the statistics engine.
3. **`util.published_energy()` is the only rule.** It is pure and tested for
   increasing, equal, reset, rollback, degraded and missing readings.

**Consequences.** A genuine reset no longer freezes the meter. The trade-off is
stated rather than hidden: a *transient* dip that recovers is counted by Home
Assistant as a reset plus new energy, so it is double-counted. This is Home
Assistant's `total_increasing` contract and is exactly what powercalc does; the
quality gate is the mitigation. A future revision could smooth dips, but only
with evidence about which dips are trustworthy — and none is available today.

**Also decided here.** Energy entities are opt-out per device (`create_energy_sensor`,
default on, matching powercalc) and bind to the user's real Home Assistant device
when a declared state entity resolves to one. Power, source and diagnostic
entities stay on the synthetic device so inference provenance never masquerades
as hardware telemetry. Entities owned by this integration are never binding
targets: that would make an inferred load the host of its own sensor.

---

## ADR-0021 — Entity identity must not depend on where the entity is displayed

**Status:** Accepted · 2026-11-08

**Context.** v0.1.4 attached the energy sensor to the user's real Home Assistant
device by setting `entity.device_entry` in `__init__`, before Home Assistant had
registered the entity. That is what powercalc does for its *power* sensors, and
it is the only way to influence placement at creation time.

It has a consequence powercalc does not have to care about. Home Assistant
derives a `has_entity_name` entity's `entity_id` from **the device the entity is
created on**: `entity_platform._async_get_entity_device()` resolves the device
before `entity_registry._async_generate_entity_id()` runs, and
`_async_get_full_entity_name()` prefixes the device name. So the same engine
device produced two different IDs depending on whether its declarations happened
to resolve:

* bindable → `sensor.<real device>_estimated_energy`
* not bindable → `sensor.<engine device>_estimated_energy`

A device that became bindable *after* its first start therefore changed its
entity ID. The recorder migrates long-term statistics only on an explicit rename
(`components/recorder/entity_registry.py`, `_async_entity_id_changed` →
`async_update_statistics_metadata`), never when an ID is re-derived while the
registry entry is created. Statistics are keyed by `statistic_id == entity_id`,
so every existing energy statistic for that device was silently orphaned and the
meter restarted from zero under a new name.

**Decision.**

1. **Create every entity on the WattMosaic-owned device.** `_attr_device_info`
   is always the synthetic "Inferred load" device, so the derived ID depends only
   on engine device names, which are stable.
2. **Move the energy entity afterwards**, in `async_added_to_hass`, via
   `entity_registry.async_update_entity(entity_id, device_id=…)`. Changing
   `device_id` updates placement only; the entity ID and its statistics are
   untouched.
3. **`entity_values.binding_update()` returns `{"device_id": …}` and nothing
   ever carries a rename.** It returns `None` when the entity is already where it
   belongs, so a reload does not rewrite the registry or fire registry events.
4. **Adopt an already-bound device on reload.** `_adopt_registered_device()`
   looks up an existing registry entry by unique id and, only when one exists,
   sets `device_entry` so the entity starts on the right device instead of
   flapping through the synthetic one on every restart. A brand-new entity has no
   entry and is therefore never placed by the binding result.

**Consequences.** One entity ID and one statistics series per engine device, for
the life of the installation, regardless of whether, or when, a real device is
declared. The energy sensor still appears on the plug/thermostat/charger page
that describes it. Placement can change between restarts without any recorder
migration, which is correct: the recorder has nothing to migrate.

The trade-off is one extra registry write on the first start of a newly
bindable device. That write is idempotent and observable in the registry log;
silently orphaning statistics is not.

**Verification.** `tests/integration/test_entity_id_stability.py` transcribes the
relevant HA 2026.11.0 functions (`_async_derive_object_ids`,
`_async_get_entity_device`, `_async_get_full_entity_name`,
`_async_generate_entity_id`, `async_get_available_entity_id`, `slugify`) and
models the registry plus statistics keys. It reproduces the orphan
(`sensor.water_heater_estimated_energy` vs `sensor.water_heater_thermostat_estimated_energy`,
0.47 kWh left behind) and proves the shipped ordering keeps one ID and one
series.

A transcription alone could drift from the code it is meant to describe, so
`TestTheModelMatchesTheShippedSource` reads `sensor.py` and asserts the premise
holds: `__init__` sets `_attr_device_info` and never assigns `device_entry`;
`_bind_real_device` is called from `async_added_to_hass` and not from
`__init__`; and `_adopt_registered_device` looks the registry entry up before it
ever assigns `device_entry`. The model is then driven with the actual choice.

All of this is negatively verified. Reinstating the `__init__`-time binding fails
`test_init_creates_on_the_synthetic_device_only` and
`test_binding_happens_after_registration_not_in_init`; removing the
`_bind_real_device()` call from `async_added_to_hass` fails
`test_the_move_is_inside_async_added_to_hass`; unguarding adoption fails
`test_adoption_is_guarded_by_an_existing_registry_entry`; and adding a rename to
`binding_update()` fails the rename and idempotency tests.

---

## ADR-0022 — An App install announces itself to Home Assistant

**Status:** Accepted · 2026-11-08

**Context.** A user who installs the App has to type a container hostname into
the integration's connection step. That hostname is not fixed: the Supervisor
registers each App on its private network under the slug with `_` replaced by
`-` (`supervisor/apps/model.py`, `hostname = slug.replace("_", "-")`), and a
locally installed App is additionally prefixed with a repository hash —
`f48de52e-wattmosaic-engine` in the observed installation. Nothing in the App's
own UI tells the user that string, and getting it wrong is the point where setup
stalls.

Home Assistant has a purpose-built mechanism for this. An App lists the
integration domains it can feed under `discovery:` in `config.yaml`
(`supervisor/apps/model.py`, `App.discovery`), then POSTs
`{"service": <domain>, "config": {...}}` to the Supervisor
(`supervisor/api/discovery.py`, `SCHEMA_DISCOVERY`). The Supervisor rejects a
service the app did not declare (403). Home Assistant receives the message via
`hassio_discovery.py` and starts a config flow with
`async_step_hassio(discovery_info: HassioServiceInfo)`. `POST /discovery` is in
the Supervisor's `api_bypass` pattern, so no `hassio_api: true` is needed — only
`homeassistant_api`, which the App already has.

**Decision.**

1. **The App publishes discovery from `addon/discovery.py`**, on start, after the
   gateway's `/healthz` answers. Failure is never fatal: with no
   `SUPERVISOR_TOKEN` (plain Docker, CI, laptop) it logs and exits 0, and a
   Supervisor refusal is retried a bounded number of times and then abandoned.
2. **Announce a host and a port only.** No token, no household data. The message
   is stored by the Supervisor and readable within the installation.
3. **Resolve the host in a defined order:** `WM_DISCOVERY_HOST`, then
   `GET /addons/self/info` `hostname` (authoritative, already includes a local
   install's hash prefix), then `socket.gethostname()`, then the slug rule.
   Each candidate must be a bare host name and must not be loopback; a candidate
   that fails is skipped and the next one is tried, so a bad override degrades
   to the Supervisor's record instead of announcing a message no one can use.
4. **Pin the scheme to `http`.** Discovery only ever comes from the Supervisor's
   private network, where plain HTTP is the only transport. Honouring an
   announced `scheme` would let a message redirect an installation.
5. **Both sides apply the same host rule.** The integration rejects an announced
   host that carries URL syntax (`user@evil.example`, `host/path`,
   `http://host`, `host:9000`, `host?q`) rather than repairing it — repairing is
   how `user@evil.example` becomes `http://evil.example` and how `host/path`
   folds the port into a path. It also rejects loopback. A parametrised test
   asserts that the publisher and `discovered_base_url` agree host by host.
6. **The integration probes before creating anything.** `async_step_hassio`
   normalises the announced URL through the same `normalise_base_url` the manual
   step uses, sets the unique id from it, and calls `_probe_engine`. A stale
   announcement (app removed, engine down) therefore yields the ordinary
   `cannot_connect` error, never a broken entry, and a discovered and a
   hand-typed entry for the same engine cannot be duplicated.
7. **A malformed announcement hands over to the manual step.** It does not abort
   the flow, because the user still has a working path.
8. **Discovery is not the only path.** The manual step remains, both produce the
   same entry, and the strings explain what to do when the card does not appear.

**Consequences.** A fresh App install offers a one-screen confirmation with the
URL filled in. The App image must be published for this to reach an installation
(the Supervisor pulls `image:<version>` from `addon/config.yaml`), so the live
App discovers only after `0.1.5` exists in the registry.

**Verification.** `tests/unit/test_discovery_publisher.py` covers the message
shape, the host-resolution order, loopback rejection, skipping a candidate the
integration would reject, the slug fallback, publish success/403/unreachable,
the bearer header, `main()`'s non-fatal paths, `--dry-run`, and — host by host —
that the publisher and `discovered_base_url` accept and reject the same values.
`TestDiscoveredBaseUrl` covers string/numeric/absent/invalid ports, rejection of
URL syntax in the host field, equality with the manual normalisation, and that
an announced scheme cannot downgrade the URL.
`test_app_manifest_declares_the_discovery_domain` fails when `discovery:` is
removed from `config.yaml`; `test_config_flow_has_the_hassio_discovery_step`
fails when the step is renamed; the publisher's `SUPERVISOR_TOKEN` test fails
when it raises instead of skipping outside the Supervisor; and the shared-host
tests fail if either side's rule changes without the other.

---

## ADR-0023 — Attach measurements to the existing device, and let a declared switch settle a shared row

**Status:** Accepted · 2026-11-08 · Supersedes the "energy only" part of ADR-0020/0021
· **The "single ON claimant owns the row" rule and its verification list are superseded by ADR-0026**

**Context.** Two ordinary installations showed that a measurement is not useful
unless it lands where the appliance already is.

*One CT, one appliance.* A 240 V hot tub has two hot legs and a monitor that
reports the circuit twice (two CTs, or one circuit multiplier). Once the user
declares "these CTs measure that device", the device's page should show its
watts and kWh. Before this change only the kWh entity moved, so the hot tub page
showed an energy meter with no power reading, and the W reading sat on a
synthetic "Inferred load" device next to it.

*Many appliances, one circuit.* A bank of smart dimmers shares one lighting
circuit. Each dimmer is a device in Home Assistant with a `light` entity whose
on/off state and brightness are known. The CT measures the circuit, not the
lamp. Two lamps on at once are genuinely not separable by linear algebra, but a
lamp that is *positively off* is drawing nothing: the single lamp that is on owns
the row.

powercalc, the reference model, resolves an existing `DeviceEntry` and sets
`entity.device_entry` (or patches the registry after registration); it never
creates a device. Precedence is `sensor_config[CONF_DEVICE]` →
`config_entry.data[CONF_DEVICE]` → `source_entity.device_entry`. Its "measured"
strategy is a passthrough of an already-measured sensor; it has no strategy that
uses a measured power sensor as ground truth for a virtual sensor.

**Decision.**

1. **Power and energy both attach to the real device.** `BINDABLE_KEYS` is
   exactly `{power, energy}`. Every other entity — `source`, `confidence`,
   `confidence_tier`, `sample_count`, `model_validity`, `operating_stage`,
   `last_inference`, `data_quality` — stays on the synthetic inferred-load
   device. Provenance is a statement about the inference, not about the
   hardware; showing a model's self-assessment on the appliance page would
   present it as telemetry from the appliance.
2. **An explicit link wins, entity-derived resolution is the fallback.** The
   link is `{engine_device_id: ha_device_id}` in the config entry
   (`CONF_DEVICE_LINKS`). It never travels to the engine: the engine has no
   concept of a Home Assistant device id, and sending one would make a display
   decision look like electrical knowledge. An installation that never opens the
   new step is unchanged, because the entity-derived path stays.
3. **The link is validated on every start.** A stored id can name a device that
   was deleted or replaced, or one this integration owns. An unusable link falls
   back to entity resolution, and clearing a link moves the entity back onto its
   WattMosaic device — binding is the only thing that writes `device_id`, so
   "no target" must mean "return", not "leave it where it last was".
4. **Declaration is projected into attribution.** `DeviceConfiguration.
   monitored_by_ct_ids` previously wrote only `metadata[monitored_by_ct_ids]`,
   which the matrix graph never reads. It now mirrors the CTs onto
   `DeviceTopology.dedicated_ct_ids` (a `dedicated_device` role) or
   `branch_ct_ids` (a branch or unclassified role), records exactly what it added
   under `PROJECTED_CTS_KEY`, and retracts only that on removal. A CT assigned
   through the channel wizard is untouched. Disabled and unknown channels are
   never mirrored.
5. **The declaration must be reachable from the product.** A channel carries one
   `device_id`, so a bank of lamps on one circuit could not be described by the
   channel wizard at all: the second assignment overwrote the first, and a branch
   channel's `device_id` is inert even for that one device (attribution reads
   `DeviceTopology.branch_ct_ids`, which only `monitored_by_ct_ids` writes).
   The per-device form therefore offers the engine's CT channels as a multi-select
   and sends `monitored_by_ct_ids`. A CT id is validated as an engine token, not
   an entity id: the engine drops an unknown id silently, so a pasted
   `sensor.foo` would save cleanly and change nothing. Because the picker is
   pre-filled with the stored declaration, resubmitting it unchanged sends
   nothing (so opening a device to edit an unrelated field does not create a
   configuration row), while *changing* it does — including clearing it, which is
   the only way to undo a wrong declaration.
5. **A declared load signal makes an OFF state a constraint.** The solver already
   pinned an observed-OFF device at its standby draw, but only when a learnt
   model existed, so a switch-only shared circuit stayed permanently
   unidentifiable. A *declared* load entity is evidence in its own right
   (ADR-0012), so the pin fires on that too. An undeclared state key still proves
   nothing.
6. **An OFF device with no stated standby is pinned at zero.** The old cap was
   `max(off_tolerance, 2 × standby)`, which let the solver's least-norm tie-break
   invent a share: two lamps on one row split 190/10 and credited 10 W to a lamp
   the user declared off. With no evidence of any draw the cap is the smallest
   positive float. A stated standby is honoured and still measured rather than
   assumed.
7. **A state pin is never relaxed.** The model-bound relaxation pass widens a
   bound only when the CT rows disagree with a *model*. A state constraint is
   evidence, not a prior, and widening it would reintroduce the fabricated
   attribution the pin exists to remove. The diagnostics report only what was
   actually relaxed.

**Consequences.** A hot tub with a declared CT pair now reports its measured
watts on the hot tub page, and its `source` stays `direct_measured`. A bank of
dimmers on one circuit reports per-lamp watts when exactly one is on and the rest
are positively off; `source` is `inferred` and the tier is 3 ("a declared load
signal corroborates a shared-channel estimate"), never 4. Two lamps on at once,
or a sibling that is `unknown`/`unavailable`, still reports `unknown` and leaves
the row in the residual. The `unknown` state deliberately blocks the rule: an
offline sensor might be drawing.

The shared case is only usable because the declaration now reaches the engine
from the product. Nothing was missing in the engine: it accepted
`monitored_by_ct_ids` and its tests covered the single-ON rule while the
integration never sent the field, so the feature existed with no way to configure
it — the same class of defect as the alias and multiplier columns that were
dropped on every write.

Amended wording: ADR-0020/0021 said only *energy* moves to the real device. That
is superseded. The identity rule from ADR-0021 is unchanged and still load-
bearing: every entity is created on the WattMosaic device and moved afterwards,
so a link change never re-derives an entity ID and never orphans statistics.

**Verification.**

* `tests/unit/test_device_attachment.py` — declared dedicated CT becomes a
  direct measurement (`direct=500.0`); declared branch CT becomes an inference
  row and not a measurement; removal retracts the projection and returns
  `attribution_ct_ids == ()`; a wizard-assigned CT survives a removal; a disabled
  channel is never attributed; a single ON claimant owns the row at 200.0 W with
  `source=inferred`; the OFF device receives under 1e-6 W; a stated 3 W standby
  yields 196/4; two ON, both OFF, one `unavailable` and one missing state each
  report `unknown`; removing the declared signal restores `unknown`; and a stale
  100 W model bound is relaxed for the ON lamp while the OFF lamp's pin is not.
* `tests/integration/test_device_link.py` — `BINDABLE_KEYS`, provenance
  exclusion, explicit-link precedence and validation, unlink returning the
  entity, per-device form helpers, that the CT list reaches the engine command,
  that a CT id is not accepted in entity-id form, that the detail step offers the
  engine's channels and loads them on a direct visit, and that every options
  completion path rebuilds the whole link map (Home Assistant replaces `options`
  wholesale).
* Negative verification: each guard was removed and the corresponding test
  fails. Removing the zero pin fails five tests; removing the declared-load
  signal fails three; skipping the CT mirror fails seven; retracting everything
  instead of only what was projected fails the retraction and wizard-assigned
  cases; accepting disabled channels fails the disabled case; dropping
  `CONF_DEVICE_LINKS` from a finish path fails the persistence case; narrowing
  `BINDABLE_KEYS` fails the bindable-key case; ignoring the explicit link fails
  the precedence case; removing the unlink return fails the return case; dropping
  the CT list from the command fails two; removing CT-id validation fails one;
  and not loading the channels on a direct visit fails one.
* Live environment facts used: 518 devices in the registry, 460 not owned by
  WattMosaic, 81 `light.*` entities, 58 WattMosaic-owned entities excluded from
  the picker. The hot tub is two paired branch CTs (`l1`/`l2`), and the
  projection was exercised against that exact shape (1 200 W from 600 + 600).

---

## ADR-0024 — Circuit membership may be learned from co-movement, but only when it is unambiguous and the user asked

**Status:** Accepted · 2026-11-08 · Extends ADR-0023

**Context.** ADR-0023 let a *declared* switch settle a shared row: the user says
which circuit a lamp is on, and exactly one lamp being positively ON while its
siblings are positively OFF credits the row to that lamp.

That still requires the user to enumerate the fixtures. A real installation has
81 `light.*` entities across three floors, and the bank of dimmers on a single
circuit is a fraction of them. Asking a person to map every one to a CT row
is not a workflow; it is a data-entry job, and the half-finished result is worse
than nothing because an unlinked dimmer is simply invisible.

The tempting shortcut is to let the engine guess from co-movement. That is also
the fastest way to attribute a real household's power to the wrong appliance and
never notice: a correlation that is wrong produces a plausible, self-consistent
number forever. powercalc takes the other road and never creates devices at all.

**Decision.**

1. **Correlation is a pure function with no side effects.**
   `ingestion/correlation.py` maps observations to candidates and writes
   nothing: no registry, no names, no I/O, no database. A test can read a verdict
   without a topology, and the write path cannot accidentally acquire evidence.
2. **Every clause is a refusal, not a score.** A candidate exists only when all
   of these hold, and each failure is reported with its own reason:
   * the switch **actually moved** — a row that wanders while the entity sat
     still proves nothing about that entity;
   * the row moved beyond `max(MIN_RESPONSE_W, MIN_RESPONSE_SIGMAS × row noise)`,
     where the noise is that row's own median absolute difference, so a quiet row
     needs less absolute movement than a busy one;
   * the **direction agrees** — turning on must raise the row;
   * at least `MIN_CORROBORATIONS = 3` independent on/off **pairs** agree;
   * at least `MIN_AGREEMENT = 80%` of the entity's usable transitions are
     explained by that row;
   * **no competing row** responds on `AMBIGUITY_SHARE = 50%` or more of the same
     transitions;
   * observations older than `MAX_AGE_S` (14 days) are ignored (wiring changes,
     bulbs get replaced);
   * only `light`/`switch`/`fan`/`input_boolean` are candidates — a mode-only
     domain proves nothing about load (ADR-0012) — and `unavailable`/`unknown`
     are not transitions (ADR-0015).
3. **A corroboration is one on/off pair, not two edges.** Counting the rising and
   falling edge separately would let a *single* toggle satisfy a minimum of 3 and
   defeat the guard entirely. A pair counts when either of its two transitions
   was explained by the row.
4. **The measured step is the load, and the baseline is never attributed.** A
   transition that raised the row by 19.57 W places a 19.57 W load on it; any
   standing load on the same row stays in the residual (ADR-0006). This is what
   keeps a CT's own unmodelled third load out of the fixture.
5. **A dimmer records watts per level, not one full-on number.** When the
   control entity reported `brightness`, each cycle contributes
   `(level, watts)` — measured only on the **off** edge, so one cycle is one point
   and the two halves of a single toggle cannot corroborate each other. `on` with
   no brightness yields *nothing*, which is "no dimming evidence", never "100%".
   The curve is held in `LightConfiguration.dimming_curve` as a fraction of
   full-on (a fixture description) and converted to watts once, in
   `_measured_curve()`, using the stated full-on value. Without that value the
   curve is dropped rather than reporting fractions as watts.
6. **A created device claims a *prior*, not the row.** The placement carries the
   correlated step as `expected.on_w`, is `MonitoringLevel.SHARED`, and reports
   `configured_prior` / `tier_1_modelled`. It deliberately does not become the
   row's owner, so the whole-row rule cannot over-report several fixtures on one
   circuit. Live dimming interpolates the measured curve; with no reported level
   the flat full-on value is used, and the reason says which.
7. **Creation is opt-in, separate from acceptance, and never overrides a person.**
   `plan_placements` refuses: a `main` row; a row owned by a dedicated
   measurement (the whole row is already one device — creating a second claimant
   double-counts the circuit, and the reported remedy is to convert it to a shared
   circuit, never an automatic demotion); an entity the user configured
   (`is_user_asserted`); and a non-positive step. `configured_by="auto"` means an
   auto placement is never user knowledge and never raises a tier.
   `merge_placements` replaces auto placements wholesale on each run — so a
   fixture that stops correlating is withdrawn — while touching no user row.
   Auto placements are excluded from the "already configured" check, or a second
   run would treat its own output as a user declaration and withdraw the device
   it just created.
8. **The write happens only on explicit consent.** The engine flag
   (`auto_placement`, `WM_AUTO_PLACEMENT`) defaults to **off**; the integration
   stores the user's choice (`CONF_AUTO_PLACEMENT`) and states `apply` on every
   call; `apply: true` additionally requires `confirm: true` at the service
   layer. Analysis without `apply` is always allowed because it changes nothing.
   An explicit `apply` in the request beats the stored option, so a caller asking
   to analyse only never gets writes.
9. **History is enough for a first build; live events carry the rest.** The
   recorder is queried read-only. Home Assistant's recorder stores only
   `device_id`, `zone_id` and `friendly_name` per row for these lights even with
   attributes requested, so a dimmer's level→watts curve cannot be learned from
   history on this installation — it is learned from live `state_changed` events,
   which do carry `brightness`. A brightness-only change is therefore a real
   event: dropping it as "attribute churn" made the level invisible while the row
   moved for no recorded reason.

**Consequences.** A bank of eight dimmers on one circuit can be mapped from a
day of history instead of a manual form, and each lamp's energy entity lands on
its own real device (ADR-0023). Every attribution remains labelled `inferred`;
the tier stays 1 and the provenance is visible. Two fixtures measured on a real
circuit recovered their steps exactly at 100 % agreement, and a dimmer measured
at 40 % → 8.1 W and 100 % → 19.9 W reports 8.10 W at 40 %, 14.00 W at 70 %
(interpolated) and 19.90 W when the level is not reported.

What this does **not** establish: per-device accuracy against household ground
truth, which is unverifiable here and stays unverified. Six lighting rows in
the live installation are declared as dedicated single-device measurements, so
auto-creation refuses them until each is converted to a shared circuit; that
refusal is the ownership guard doing its job, not a defect.

**Verification.**

* `tests/unit/test_correlation.py` — two fixtures measured on a real circuit
  (19.57 W and 13.39 W on a row with an 8.35 W standing load and 0.039 W noise)
  recovered with 3 corroborations and 100 % agreement; a single coincidence, a step inside the
  noise floor, a row moving the wrong way, two equal rows, a lone dominant row, a
  mode-only domain, `unavailable` blips, a transition with no reading on either
  side, an inconsistent switch (4 of 6 transitions, still 3 pairs), a competing
  partial response, stale observations, and a burst inside the dedup gap each
  refuse with their own reason; a dimmer learns `[(0.4, 8.1), (1.0, 19.9)]` from
  off edges only and reports full-on watts as `typical_w`.
* `tests/unit/test_auto_placement.py` — materialisation on the declared row with
  the phase inherited from that row, removal deleting it, two fixtures on one row
  both materialising, an owned row refusing with the conversion message and still
  being credited exactly once at 28.00 W `direct_measured`, conversion to a branch
  unblocking it, a curve scaled from fractions to watts, 40 % → 8 W and
  70 % → 14 W interpolation, no level → full-on with a distinct reason, a
  malformed level degrading to "not reported", and an out-of-range level held at
  the measured endpoint.
* `tests/integration/test_ha_integration.py` — the opt-in fails closed for a
  missing, false, string, numeric and nonsense value and enables only on explicit
  consent; analysis needs no confirmation; `apply: true` without `confirm: true`
  is refused; an explicit request beats the stored option; the service returns
  its response; and it is not in the globally destructive set.
* `tests/unit/test_discover_placements.py` — the orchestration between
  correlation, placement and the recorder, against a real `Database`: analysis
  alone writes nothing; `apply=None` follows the stored option while an explicit
  `apply=False` overrides it; an explicit `apply=True` writes the devices with
  `topology_version` advancing; the created device is materialised and inherits
  the row's phase; a second run neither duplicates nor withdraws; a dimmer
  records a curve from recorded brightness while a switch without levels gets
  none; history is requested with attributes; a main row that *does* track a
  switch is refused at correlation (not merely filtered later); an undeclared
  entity is never requested and never placed, including when the source
  over-returns; no history and no declared entities are reported with a reason
  rather than as a clean empty result; and the command rejects a non-numeric or
  out-of-range lookback.
* Negative verification: each guard was removed and a test failed — response
  threshold, agreement floor, ambiguity guard, pair counting, mode-domain filter,
  age filter, dedup gap, direction check, non-transition filter, stale-reading
  window, main-row refusal, owned-row refusal, user-declaration precedence,
  auto-not-user-asserted, zero-step refusal, withdraw-only-auto, materialisation
  blocker, curve-requires-full-on, opt-in default, apply confirmation, the
  response-service list, the orchestration's own opt-in/`apply` handling, the
  attribute request, the empty-history reason, main-row exclusion from the
  correlation inputs, the declared-entity history request, and the
  over-returning-source re-filter. Three clauses were found *not* load-bearing
  during this and were removed rather than kept as unprovable protection: a
  second curve gate in `_measured_level` (duplicating `configured_power`'s), a
  level clamp there (duplicating `interpolate_curve`'s, which is tested), and a
  second level filter in `discover_placements` (levels are only read for
  entities the filtered state map yielded, so no test could distinguish it).

  Writing those tests also exposed a fixture trap worth recording, because it
  looks exactly like a regression: `observations_from_history` uses a strict
  `<` for the "before" reading, so a synthetic recording that polls on the same
  cadence as it toggles emits a sample *exactly* on each transition carrying the
  old value, and every measured step is zero. A helper that fills the "off"
  interval with "on" watts fails the same way. Both produce
  `unresolved: no_row_responded` and nothing else.
* Live field evidence: 32 CT channels; a lighting row with an 8.35 ±0.02 W
  standing load and fifteen fixtures off; two fixtures measured at +19.57 W and
  +13.39 W on that row. Real history produced 700+ CT rows and row noise
  0.039 / 0.958 / 0.061 W, and recovered the larger fixture at 19.59 W on /
  19.54 W off at `min_corroborations=2`.

---

## ADR-0025 — A single-channel CT is a branch circuit, and a declared wattage bounds what that row may credit

> **Partially superseded by [ADR-0034](#adr-0034--every-ct-is-a-circuit-direct-measurement-is-removed-with-the-role).**
> Discovery's half stands: a single-channel CT is a branch, never a declared
> private measurement. The retained `dedicated_device` *declaration* — and the
> direct measurement it gated — is removed. Read this body as the record of why
> the role existed, not as current behaviour.

**Status:** Accepted · 2026-11-09 · Extends ADR-0023 and ADR-0024 · **Amended by ADR-0026** (the ceiling now also caps a measured step) · **Retention of the declaration superseded by ADR-0034**

**Context.** Discovery classified every single-channel load as
`CTType.DEDICATED_DEVICE`. The only discriminator was "this channel was not part
of a `ct1`/`ct2` leg pair", which is true of every one-CT lighting circuit in
existence. The classification was not evidence; it was an assumption that looked
like knowledge.

It mattered in two ways. It made a discovery heuristic indistinguishable from a
user declaration — the product asserted "a private measurement" where the
engineer had never said so. And it was the sole blocker for auto-placement: a
`dedicated_device` row is refused as "already another device's measurement", so
`plan_placements` accepted 0 of 15 correlated fixtures. Reclassifying the
fallback to `branch` produced 15 accepted, 0 refused.

But reclassifying exposed a real fabrication. With a lighting row as a branch
circuit carrying three configured fixtures that declared 243.6 / 112.3 / 112.7 W,
a row at its observed 1 036 W peak, one fixture ON and its siblings positively
OFF, the solver credited the entire row to the one ON lamp — 4.25× its declared
draw — and labelled it `tier_3_measured`. The same shape appeared on other
circuits at 402 %, 250 % and 217 % of their claimants' declared draw.

This was pre-existing: the same over-attribution happens on a
`dedicated_device` row, except there it is correct by construction. The
reclassification only made it possible for a *branch* row to do it to a
*named* fixture.

**Decision.**

1. **Discovery emits `branch` for a single-channel circuit.** One CT measures
   one conductor, not one appliance. The device is still emitted so the
   topology validates and the circuit is visible, but it owns the row as
   `branch_ct_ids` with `shared_circuit: True` metadata and no channel
   `device_id`. `dedicated_device` comes only from a declaration.

2. **A declared wattage is a non-relaxable upper bound on a shared row.**
   `EffectiveConfig.config_ceiling_w` is applied as the solver upper bound for
   every configured claimant that is not alone on its row and not state-pinned.
   The relaxation pass — which exists so a stale *model* bound can be widened —
   never widens it: a declaration is user evidence, not a revisable prior. A
   solo row is exempt, because there the CT is a direct observation.

3. **A capped value is graded as a declaration.** When the bound binds and the
   row still carries unexplained power, the result is `configured_prior` /
   `tier_1_modelled` with `declared_wattage_bounds_row_attribution`. Reaching
   the ceiling with the row fully explained is a real measurement and stays
   `tier_3_measured`.

**Rejected alternatives.**

* *Add a slack to every branch row.* Measured: three 156 W lamps on a 468 W row
  collapsed to 117 W each and the solver reported an infeasible problem. The row
  is genuinely separable while the reading is within the claimants' sum.
* *Exclude the row whenever it exceeds the claimants' ceilings.* The same
  measurement works, but only when every claimant states a wattage; discovery's
  structural placeholder devices have none, so the rule silently never fires on
  exactly the rows that need it. The upper bound applies per device and does not
  depend on the placeholder's silence.
* *Treat the placeholder as zero.* "No wattage stated" and "declares no load"
  are not the same claim, and the engine cannot distinguish a user's unstated
  lamp from discovery's placeholder.

**Consequences.** The 15 correlated fixtures can be placed. Every attribution on
a shared row is bounded by what the user said the fixture draws, so undeclared
load stays in the residual instead of becoming a plausible-looking permanent
number. Discovery no longer asserts a fact only a person can supply.

**Verification.**

* `tests/unit/test_topology_bootstrap.py` — the three separate lighting
  circuits are no longer fused into one dedicated device and all three classify
  as `branch`; a single-channel circuit is not declared a private measurement.
* `tests/unit/test_device_attachment.py` — a 1 036 W row with a 150 W declared
  claimant is capped; the same row within the declaration is still measured; a
  declared ceiling is never relaxed; a capped value is graded
  `configured_prior`/`tier_1_modelled`; reaching the ceiling with no surplus
  stays `tier_3_measured`.
* Negative verification: disabling the `declared_ceiling_hit` downgrade made the
  grading test fail (`inferred` instead of `configured_prior`).
* Live topology (post-reclassification, 32 `branch` / 6 `main`, 28 devices, 15
  placements): all five shared-row peak cases report `configured_prior` /
  `tier_1_modelled` at the declared step (243.61 / 49.21 / 74.85 / 20.02 /
  139.29 W) instead of absorbing the row.

---

## ADR-0026 — A CT is a circuit; attribute the measured step, not the whole row

> **Referenced by [ADR-0034](#adr-0034--every-ct-is-a-circuit-direct-measurement-is-removed-with-the-role),
> which leaves this decision unchanged.** The shared/solo attribution rules stand
> and become the only attribution path once the private-measurement path is
> removed. The `dedicated_device` role named in the evidence below no longer
> exists; read it as a description of the topology as measured at the time.

**Status:** Accepted · 2026-11-10 · Supersedes ADR-0023's whole-row credit and amends ADR-0025

**Context.** ADR-0023 let a declared switch settle a shared row: exactly one lamp
ON, its siblings *positively OFF*, therefore the ON lamp owns the row. ADR-0025
then bounded that credit with a declared wattage, which fixed the over-attribution
found on rows whose fixtures stated their draw.

Both rules share an assumption that was never checked: **the declared fixtures
are the whole circuit.** When they are, the single-ON rule is sound. When they are
not — which is the normal case, because no one has enumerated every lamp on a
lighting circuit — the leftover belongs to something else, and the rule hands it
to whichever fixture happens to be on.

Two measurements on the instrumented installation settled this.

*The defect is not the role model, it is the credit.* The live topology was
already a circuit model: 32 `branch`, 6 `main`, **0** `dedicated_device`, and
every "device" on a lighting row was a structural placeholder. No CT is declared
private to any appliance. The failure was purely in attribution and presentation.

*Declaring more truth made the answer less safe.* On one lighting row reading
**881.72 W** with a single declared fixture that stated no wattage, the row was
held as an upper bound and the answer was `unknown` — safe. Adding a **second**
declared fixture, one ON and one OFF, neither stating a wattage, caused the engine
to credit **881.72 W to the single ON lamp** with `source=inferred` and
`tier_3_measured`. With stated wattages (150 W / 100 W) the same row was correctly
bounded and the surplus stayed in the residual. So `shared_unmodelled` — the guard
meant to protect the row — was inverted from safety: it fired when the device was
*alone* and went quiet the moment a sibling was declared.

The mechanism was `bool(observed) and not siblings`. Its intent was "a single
claimant on a shared row has nobody to share with, so protect the row"; its effect
was that the protection disappeared exactly when a second claimant made the
whole-row credit look plausible.

**Decision.**

1. **Every CT is a circuit, and the engine attributes a *change*.** No CT is
   treated as dedicated to a device unless the user declares it so. Where a row is
   shared, the evidence that survives is the measured movement: the row changed by
   *N* watts at the instant one device on it changed state, and nothing else on
   the row changed. That movement is the device's draw, measured — it does not
   require the siblings to be OFF, only to be unchanged.

   Stated by the user, verbatim: *"No need to require all siblings to be off. As
   long as all siblings' status is stable, and service can correctly infer the
   watts changes before and after the device's status changes constantly, we say
   the change is the watts of the target device."*

2. **The delta rule fires only under all of these conditions.** Every one is a
   refusal; any failure leaves the device `unknown` and its watts in the residual.
   * the device's row is **shared** (a solo row keeps the whole-row answer, so a
     single fixture under a CT is never made worse);
   * a step was detected on one of the device's **attribution rows** — never on an
     enclosing main, which may have moved for any other circuit;
   * **every sibling on that row held steady** — no sibling has a non-`None`
     transition direction in this window;
   * the device has a **declared load entity** (a state key that is not declared
     proves nothing, ADR-0012);
   * the transition is an **activation**;
   * the step **direction agrees** (a rising row for an activation);
   * the reading is **not stale** and the device does not report **OFF**;
   * the step is **clamped to the row**: a change cannot exceed the value it
     changed;
   * the step is **dropped to zero if it exceeds the device's declared wattage**
     (`step_exceeds_declared_wattage`). A 400 W movement on a row whose fixture
     declares 50 W is not that fixture being measured; the surplus is something
     else on the circuit, so the step is not this device's draw at all.

3. **A deactivation step is evidence, never current power.** On a deactivation the
   step says what the device drew a moment ago. Reporting it as the device's
   present power would be wrong on the device page and would double count against
   a row that has already dropped. The explanation carries
   `shared_circuit_step_measured_on_deactivation` and the magnitude stays in
   `diagnostics["ct_steps"]`; the reported value is whatever the OFF state
   justifies — zero, or a stated standby.

4. **A measured step grades as a measurement.** `source` stays `inferred`,
   because a shared row still did not measure the device privately, but the
   evidence tier is `TIER_3_MEASURED` with reason `shared_circuit_step_measured`.
   The tier grades evidence, not the shape of the CT (ADR-0013).

5. **The un-wattaged-claimant guard is repaired.** `shared_unmodelled` now also
   fires for a declared device on a row shared with another declared fixture when
   it states no wattage. That restores the safe answer for the case that was
   measured above, and it cannot make a solo row worse.

6. **An OFF state is never worth the aggregate model estimate.** Found while
   verifying this change: `_state_power` substituted `estimated_power_w` whenever
   the model had no value for the state, including a positively-OFF state, so an
   OFF device was reported at its full running power. "No model value for this
   state" is now the answer, and a stated standby remains the only non-zero value
   an OFF device can carry.

**Rejected alternatives.**

* *Keep ADR-0023 and require the user to enumerate the whole circuit.* It cannot
  be enforced — the engine cannot distinguish a complete fixture list from a
  partial one, which is exactly what the 881.72 W case exploited. A rule that
  depends on an unverifiable completeness claim is not a guard.
* *Attribute the whole row minus the siblings' declared wattages.* This
  fabricates a number whenever a sibling's wattage is unknown, and it silently
  absorbs undeclared load into the target device — the failure ADR-0006 exists to
  prevent.
* *Require every sibling positively OFF, plus the delta.* Strictly weaker: it
  discards the common case where a second lamp is on and steady, which the
  measurement can still resolve. The user's rule is the more informative one and
  the measured step is what makes it safe.
* *Report the deactivation step as the device's power.* Measured as wrong: it
  reports a device the user just switched off as drawing its previous load, and
  double counts the drop that the row already contains.

**Consequences.** A lighting circuit with several fixtures reports each fixture's
*measured* contribution at its transitions and leaves the standing load in the
residual, instead of reporting one fixture's full row. A device that is the only
declared fixture under its CT is unaffected and still reports the whole row
(verified: a 1 200 W solo row reports `inferred` / `tier_3_measured`). A
concurrent sibling change correctly blocks attribution rather than splitting the
step.

The cost is honest: between transitions a shared row has no per-fixture answer, so
a device that has not changed state recently reads `unknown` rather than a
plausible permanent number. That is the intended trade — an admitted gap, not a
fabricated value.

**Verification.**

* `tests/unit/test_device_attachment.py` — the five ADR-0023 tests that asserted
  whole-row credit from state alone were rewritten against the delta rule:
  * `test_single_on_claimant_owns_the_whole_row` — a 200 W step at the lamp's
    activation, sibling steady, reports 200 W at `tier_3_measured`;
  * `test_state_alone_does_not_credit_the_whole_row` — the 881.72 W shape: two
    fixtures, no wattages, one ON, no step → `unknown` for both;
  * `test_stated_standby_is_allowed_while_off` — standby bounds an OFF device but
    does not license the rest of the row;
  * `test_a_measured_step_attributes_more_than_standby` — the step is what makes
    the row separable;
  * `test_a_state_pin_is_never_relaxed_by_the_model_bound_pass` — a measured step
    beats a stale 100 W model bound and the OFF lamp stays at 0.
  New: `test_a_measured_step_attributes_more_than_standby`,
  `test_a_concurrent_sibling_change_blocks_step_attribution`.
* Negative verification (`verify_delta_rule.py`, 11 cases, all against a real
  `DisaggregationEngine.infer`): wrong-direction step; concurrent sibling change;
  deactivation; no transition; no history; step larger than the row (clamped);
  device reports OFF; no declared load entity; stated wattage exceeded (capped at
  the declaration); and the solo-row control. Two of these caught real defects in
  the first implementation — the declared-wattage cap was missing, and the rule
  fired on a solo row where the whole row is the better answer.
* Live defect reproductions (`repro_more_truth.py`, `repro_multi_on.py`,
  `repro_placeholder_gate.py`, `repro_indistinguishable.py`) re-run after the
  change: the 881.72 W fabrication is gone in every variant, and every fixture on
  the affected rows reports `unknown` with the row in the residual.
* **Live before/after** (`repro_live_before_after.py`), same exported live topology
  and the same live channel readings, run once at `HEAD` and once with this change
  — synthetic topology not involved:

  | Case (live `lights_ct2` = 880.16 W) | `HEAD` | With ADR-0026 |
  | --- | --- | --- |
  | two fixtures declared, no wattages, one ON one OFF, no step | **880.16 W to the ON fixture**, `inferred`/`tier_3_measured`, row *not* held | `0.00 W unknown`, row held, 880.16 W in residual |
  | same, but the row stepped **+180 W** at the ON transition | 880.16 W (the whole row; the step made no difference) | **180.00 W**, `inferred`/`tier_3_measured`, surplus in residual |
  | one fixture declared, no wattage, ON | 0.00 W `unknown` | 0.00 W `unknown` (unchanged) |
  | two fixtures, **150 W stated**, one ON one OFF | 150.00 W `configured_prior` | 150.00 W `configured_prior` (unchanged) |

  The two controls matter as much as the fix: the declared-wattage path and the
  safe single-fixture path are byte-identical before and after this change.
* Full suite (`tests/`) and `ruff check engine tools tests` clean; the repository
  gate suite (`tools/dev/verify.py`) passes **12/12**.


**Non-claims.** This does not claim calibrated confidence, a per-fixture estimate
between transitions, or that the discovery heuristic knows which fixtures are on a
circuit. It removes an attribution that was demonstrated to be fabricated, and
replaces it with one that is only made when a measurement supports it.

The sibling-stability check sees **declared** siblings only. An undeclared fixture
that switches on at the same instant as the target inflates the step and is
attributed to the target — measured on the live row, a step equal to the whole
881 W row is credited to the one ON fixture. That is the same answer the user's
rule prescribes (the row moved, nothing *known* else moved), and it is why the
fixture inventory in §8 still matters: the more of the circuit that is declared,
the more of the step's competitors the guard can see. It is not a reason to
withhold the attribution, because the alternative — ignoring a measured step
because the inventory might be incomplete — restores the `unknown`-for-everything
behaviour that made the product useless without one.

---

## ADR-0027 — The App panel is static files under a strict CSP, gated on ingress

**Status:** Accepted · 2026-11-10

**Context.** The App's ingress page was a single inline string in
`addon/gateway.py`: a five-row liveness table (engine/HA/database/contract/uptime)
with an inline `<script>` that polled `/api/v1/health`. It answered "is the engine
up" and nothing else. Everything the engine actually inferred — device values,
their evidence grade, the topology and the residual — was only visible in the
Home Assistant integration's entities, so a user debugging an attribution had no
place to look.

Growing the string was not an option. An inline page cannot be cached or linted
separately from the gateway module, every asset edit re-owns the Python file, and
the CSP had to stay permissive (`script-src 'unsafe-inline'`) to run it at all —
which is exactly the policy that makes markup injection from an interpolated
device name possible.

The App also has no internet access at runtime, so a CDN or build step would fail
silently in the field and could not be reproduced in CI.

**Decision.**

1. **The panel is four static files** in `addon/ui/` — `index.html`, `app.css`,
   `app.js`, `mark.svg` — shipped in the image and by
   `scripts/package_addon.sh`. No build step, no external origin, no bundler.
2. **The gateway serves them, and only them.** `GET /` reads `ui/index.html`;
   `GET /ui/{asset}` serves a fixed allowlist (`app.css`, `app.js`, `mark.svg`),
   so a crafted path cannot escape the directory. Unknown assets `404`; a
   missing `ui/` directory returns `503` with a message rather than a blank page.
3. **Ingress is the only audience.** Both routes require a trusted ingress peer
   (Supervisor IP *and* `X-Remote-User-Id`); a direct client gets the JSON
   descriptor at `/` and `401` for assets. The panel can therefore not be
   enumerated from a host port the user publishes.
4. **The CSP is `script-src 'self'`.** Inline script is gone. `style-src` keeps
   `'unsafe-inline'` only for the `style` attribute the panel sets on meter
   segments and dial geometry; there is no inline `<style>` block. Everything
   else is `default-src 'none'` plus same-origin fonts and images.
5. **The browser never holds the API token.** The panel calls relative
   `/api/v1/...` URLs resolved from `document.baseURI`, so the same files work at
   `/` and under `/api/hassio_ingress/<token>/`. The gateway injects
   `X-API-Token` for ingress peers, exactly as it does for the integration.
6. **Markup injection is not expressible.** The `el()` helper has no `html` key;
   every engine-provided string becomes a `textContent` node. A device name
   containing `<script>` renders as text.
7. **Unknown is shown as unknown.** A missing `power_w` renders `—`, never
   `0 W`; a missing `db.healthy` shows "Unknown", not "Unhealthy". The panel
   never invents a value to fill a card.
8. **The panel is read-only** apart from `POST /topology/confirm`, which records
   the topology the engine already inferred. There is no device-control path;
   presenting one would contradict ADR-0002 and ADR-0024.
9. **Static checks are part of the deployment gate.** `tools/dev/check_panel.py`
   rejects an external origin, an inline script/style block, an `on*` attribute,
   a missing asset and `eval`/`new Function`/`document.write`. It runs in
   `scripts/validate_addon.sh`, so a broken shell fails before the image builds.

**Consequences.** The panel can be developed and reviewed as ordinary
HTML/CSS/JS, and the gateway module returns to being a proxy. The CSP is strict
enough that an injected `<script>` cannot run even if escaping were bypassed, and
the ingress gate means the assets have the same audience as the proxied API.

The trade-off is that the panel is a second place UI work happens, separate from
the integration's config flow. It is deliberately not a replacement for that: the
integration owns entity creation and configuration; the panel reports what the
engine already decided.

**Verification.**

* `tests/unit/test_panel.py` — the shell is returned for an ingress peer; the CSP
  and `Cache-Control: no-store` are present; a direct peer gets JSON at `/` and
  `401` for assets; an ingress peer without `X-Remote-User-Id` is refused; each
  asset has its expected content type; an unknown asset `404`s; a traversal
  attempt cannot read outside `UI_ASSETS`; a missing `ui/` directory returns
  `503`; and the static checker rejects each unsafe construct it exists to catch.
* `tools/dev/check_panel.py` — negative-verified in `tests/unit/test_panel.py`,
  which copies the shipped panel into a temp root and then adds an external
  stylesheet, an inline `<script>`, an inline `<style>`, an `onload=`, an
  `eval()`/`document.write()`, and deletes `app.js`; each mutation fails the
  check. The unmodified copy passes.
* `scripts/validate_addon.sh --no-build` — stages the panel and asserts all four
  files reach the packaging directory.
* Visual review: 21 screenshots (7 views × 390/900/1440 px) against a stub engine,
  with no console errors and no horizontal overflow.

---

## ADR-0028 — A device link is resolved by the integration, never by the engine

**Status:** Accepted · 2026-11-11

**Context.** `CONF_DEVICE_LINKS` stores `{engine_device_id: ha_device_id}`. It was
written for *placement*: the power/energy entities of an inferred load are shown
on the appliance's own Home Assistant device. Learning evidence was later read
from the same map, and the two were conflated. An HA **device** id is not an
entity id, so nothing could expand it:

* the engine saw `metadata["state_entity_ids"]` empty,
* `entity_links()` linked only the device's CT *power* channels,
* every real transition hit the `power_events_not_state` bridge and returned
  before the transition buffer.

A live install showed the exact signature for days: `samples_seen: 0`,
`samples_accepted: 0`, `samples_rejected: 0`, `dominant_rejection_count: 0`,
`effective_state: blocked`, `dominant_rejection_reason: ambiguous_topology`. A
candidate topology rejects every *offered* sample, so `rejected: 0` proves the
offer stage was empty rather than the filter being selective.

**Decision.**

1. **The integration resolves, the engine reads.** Only Home Assistant's entity
   registry can expand a device id, and `docs/architecture.md` §1 requires the
   engine to run outside Home Assistant. Resolution therefore happens in
   `custom_components/wattmosaic/state_links.py` (pure: the registry is passed in
   as plain rows) and only the resulting **entity ids** cross the boundary. The
   engine still never learns what a device registry is.
2. **A separate metadata key.** Resolved ids are written to
   `metadata["link_state_entity_ids"]`. `state_entity_ids` stays evidence-owned
   (ADR-0011) and `config_load_entity_ids` stays configuration-owned, so
   unlinking restores both exactly. `runtime_state_entities()` is the union of
   the three, and `entity_links()`/`ambiguous_entities()` read that union.
3. **Measurements are never state.** Domains in `STATE_DOMAINS` may be state
   sources; power/energy/current/voltage domains, device classes and units may
   not, and the device's own CT entity ids are excluded on the topology's
   evidence even when the registry row carries no attributes.
4. **Unresolvable is reported, not guessed.** No name matching, no area
   heuristic, no fabricated binding. Each refusal becomes a record in
   `devices_without_state_entity` with a reason code
   (`only_measurement_entities`, `device_not_in_registry`,
   `not_a_state_domain`, `no_state_entities`, `engine_device_not_in_topology`),
   surfaced by diagnostics. A topology with no device is never written to: there
   is nothing to carry the ids and creating one would fabricate topology.
5. **The write is a replay, not a new path.** The resolved ids travel through the
   existing `async_replay_topology` / `plan_topology_push` /
   `build_topology_update` writer, with `state_links_missing` as its own plan
   reason. A link added *after* setup changes no engine revision, so the replay
   also fingerprints the declared links (`TopologyPushState.checked_links`) to
   re-open exactly that check.
6. **The transition rule is untouched.** `previous is not None and previous !=
   new_state` is not modified: once a real state entity is declared, the existing
   rule is what produces the transition. Adding a second state source does not
   loosen it.

**Consequences.** An install that declared a device link now produces learning
samples (rejected as `ambiguous_topology` until the topology is confirmed, which
is the honest state). An install whose link points at a measurement-only device
produces none, and diagnostics says why. The contract, storage schema and
`CONTRACT_VERSION` are unchanged: `metadata` already round-trips, so this is a
producer of an existing field, not a new field.

**Verification.**

* `tests/integration/test_learning_intake.py` — a device id resolves to the
  device's state entities and never to its CT/power/energy entities; the
  resolved ids reach the topology metadata; the real `WattMosaicBackend` reports
  `samples_seen > 0` **and** `samples_rejected > 0` with
  `dominant_rejection_reason == ambiguous_topology` after the documented
  maturity window (~68 s, simulated, no sleep); a power-only change still
  produces no sample; a link-only install is replayed; an in-sync link is not
  rewritten; a link added after setup re-opens the check; an unresolvable link
  is reported rather than written.
* Fail-before proof: with `engine/wattmosaic_engine/device_links.py` at `HEAD`
  the intake tests reproduce the live signature verbatim (`samples_seen: 0`,
  `samples_rejected: 0`, `dominant_rejection_count: 0`).

---

## ADR-0029 — The manual `dedicated_device` declaration is deprecated; the measurement is not

**Status:** Accepted · 2026-11-13 · Deprecates the *declaration* only; extends ADR-0025/ADR-0026

**Context.** The engine's only path to `Source.DIRECT_MEASURED` is a user
declaring a channel `CTType.DEDICATED_DEVICE` (or listing it in
`DeviceTopology.dedicated_ct_ids`). Two findings make *the requirement* the
problem while leaving *the capability* sound.

*The live install depends on it.* The instrumented installation reports
**~1032 W** of `direct_measured` power through `resolve_direct()` →
`dedicated_channel_for()`. Removing the capability would silently reclassify
those watts as `inferred` and drop confidence from **0.97 to 0.88 or lower** —
a measurement downgraded to a guess, with nothing in the UI saying so.

*The declaration is stored three times with no precedence.* The same fact lives
in `CTChannel.device_id` (on a `dedicated_device` row),
`DeviceTopology.dedicated_ct_ids`, and
`DeviceConfiguration.monitored_by_ct_ids`. Three copies cannot disagree and
cannot be validated together: which one is authoritative is decided by whichever
code path reads first, and a partial edit leaves the others stale.

*Discovery no longer produces it.* ADR-0025 moved the single-channel fallback to
`branch`, and ADR-0026's evidence bar stands on measured circuit *changes*, not a
private-row assertion. After ADR-0026 a `dedicated_device` row comes only from a
declaration — that is, from manual user input and nowhere else.

**Decision.**

1. **Deprecate the declaration, never the capability.**
   `CTType.DEDICATED_DEVICE`, `DeviceTopology.dedicated_ct_ids`,
   `Source.DIRECT_MEASURED`, `resolve_direct()` and
   `dedicated_channel_for()` all keep working exactly as they do today. The role
   stays **selectable** in the wizard. This ADR adds notices and documentation;
   it removes no code path, no contract field and no option.
2. **One notice per CT, not one per storage location.** The new
   `engine/wattmosaic_engine/deprecations.py` scans all three locations and
   deduplicates by `ct_id`. That dedup *is* the finding: the user wrote one fact,
   not three. The registry (`DEPRECATED_DECLARATIONS`) carries the code
   `dedicated_declaration` and `since` version `1.7.0`.
3. **The replacement is documented, not applied.** The advised path is to declare
   the CT as `branch` and let circuit inference classify it; a circuit reaching
   `CircuitClass.DEDICATED` at `CONFIRMED` is the evidenced equivalent of the old
   declaration. There is **no auto-conversion** of existing declarations:
   conversion drops the direct path today (a branch CT is deliberately *not* a
   direct measurement — `docs/electrical_model.md` §9.1), so it must stay opt-in
   until the inferred path is wired as its replacement.
4. **Diagnostics only, byte-identical output.** The new setting
   `WM_DEPRECATE_DEDICATED_DECLARATION` (default `true`) gates the notices and
   the `health["deprecations"]` list. `false` silences them; it must not — and
   does not — change a single output value.
5. **Emit once, never per sample.** `warn_once` logs one `WARNING` per `ct_id`
   for the process lifetime (module-level, resettable for tests). It is called
   from topology installation (`set_topology`, `confirm_topology`, startup), never
   from the inference or per-sample loop, so a 5 s inference cycle cannot turn a
   deprecation into log spam.
6. **The payload is additive.** `health["deprecations"]` is
   `[{"code", "ct_id", "device_id", "since", "replacement", "message"}]`, present
   and empty when nothing is declared. `CONTRACT_VERSION` is unchanged — an
   additive diagnostics key is not a contract change, and a pre-change topology
   (no `deprecations` key anywhere) still loads.

**Consequences.** A declaration that used to look supported now announces its own
replacement while continuing to produce the identical measured value. An
operator who does not want the notice sets one flag and loses nothing else. The
direct path stays testable and stays in use, so the ~1032 W reading is preserved
until the inferred equivalent is proven on live data.

**Deprecation window.** Notices begin at **1.7.0**. Removal of the *declaration*
(never the capability) requires a later ADR that demonstrates on live evidence
that a `branch` CT reaching `CircuitClass.DEDICATED` at `CONFIRMED` reproduces
the direct reading. Until then the role remains selectable and works.

**Verification.**

* `tests/unit/test_deprecations.py` — the same declaration written in all three
  storage locations yields exactly **one** entry; a branch declaration yields
  none.
* `test_inference_output_is_identical_with_the_flag_on_and_off` — a topology with
  a dedicated CT is inferred twice and the per-device
  `(power_w, source, confidence, tier)` tuples must be **byte-identical**; the
  dedicated device is still `direct_measured` at 75 W in both runs.
* `test_resolve_direct_still_measures_a_dedicated_ct` — the capability regression
  guard: `resolve_direct` returns the same usable 75 W reading, same `ct_ids`,
  same quality.
* `warn_once` tests — one `WARNING` across repeated collection (250 iterations of
  a per-sample shape emit nothing further), and `reset_warnings` re-arms it.
* Diagnostics tests — the exact six keys, an empty list for a branch-only
  topology, an empty list when the setting is off, and a legacy topology payload
  without the key loading and reporting normally.

**Non-claims.** This does not claim the inferred path is equivalent yet, does not
remove the direct path, and does not migrate anything. It makes the deprecation
visible in the log, in `/api/v1/diagnostics` and in the wizard help text.

---

## ADR-0030 — A configured prior is bounded by the row that carries it

**Status:** Accepted · 2026-11-14 · Extends ADR-0025 and ADR-0026

**Context.** ADR-0025 made a declared wattage a non-relaxable upper bound, so a
fixture could never be credited more than it said it draws. ADR-0026 bounded a
*measured step* by the row's own reading. Both check one claimant at a time.

Neither bound applies at Level 3b, where a device with no usable direct reading,
no model and no identifiable fit falls back to `configured_power`. That path
returns the declared `on_w` whenever the device's own state says it is running,
with no reference to the circuit. The sum of the declarations on one row could
therefore exceed the row without limit.

Two measurements on the reference installation:

* three fixtures declaring 60 + 120 + 240 W reported **420 W** on the
  `soffit_plug` circuit, which reads 58.01 W at the sampled instant;
* two 600 W declarations on the same circuit drove the whole-home residual from
  **+873.48 W** to **−326.52 W**.

The second number is the serious one. `_reconcile` computes
`accounted = direct + inferred + model + prior`, so a prior is subtracted from
the residual exactly like a measurement. A prior that does not fit the row does
not merely mis-report a device — it *reduces the unknown load*, making the
engine look as though it explained power nobody measured. A negative residual is
physically impossible, and the existing explanation for it
(`sample_vintage_skew`) would have been the wrong diagnosis.

**Decision.**

1. **Priors on one row share that row's reading.** Before reconciliation,
   `_bound_configured_priors_by_row` sums the `CONFIGURED_PRIOR` results that
   attribute through the same row set. If the sum exceeds what the row carries,
   each is scaled by `capacity / declared`.
2. **The split is proportional to the declarations, never even.** The relative
   claims are the only evidence available; an even split would credit a 10 W
   fixture double what it stated.
3. **Capacity is the device's own attribution rows, not its enclosing main.** A
   branch row's priors are bounded by that branch. Using the main would allow a
   sub-panel circuit to claim the whole service.
4. **Only priors are touched.** A direct reading is an observation; a fit was
   already constrained by the solver; a model estimate is a separate evidence
   class with its own lifecycle.
5. **A stale row or reverse flow skips the guard.** An out-of-date reading says
   nothing about the circuit now, and a negative reading is not capacity to
   spend. Clipping to either would trade one wrong number for another, so the
   declaration stands and the row is left alone.
6. **The clipped value stays `configured_prior`.** It is still an assertion, and
   the explanation records `declared_prior_bounded_by_row` with the declared
   total, the row capacity and the co-claimants in `provenance`.

**Rejected alternatives.**

* *Average the claimants evenly.* Wrong whenever the declarations differ, which
  is the common case — it contradicts the one piece of evidence present.
* *Drop every prior whose row is over-subscribed.* Discards honest knowledge: a
  row carrying 58 W from fixtures declaring 20 + 20 + 18 W is fully explained and
  should report all three.
* *Clip against the enclosing main instead of the branch.* A sub-panel feed would
  then license its circuits to consume the entire service, reintroducing the
  defect one level up.
* *Treat the surplus as a negative prior.* A prior cannot be negative; the
  surplus is undeclared load, and it belongs in the residual.

**Consequences.** Declarations can no longer manufacture attribution. The
unknown residual remains the honest home for load the engine cannot explain, and
the invariant "accounted never exceeds the measurement that carries it" now holds
per row as well as per home.

**Verification.**

* `tests/unit/test_device_attachment.py` —
  `test_configured_priors_cannot_exceed_the_row_they_share` (420 W of
  declarations on a 58 W row reports 58 W and keeps the residual non-negative),
  `test_an_over_declared_row_is_shared_in_proportion_to_the_declarations` (a 3:1
  declaration ratio splits a 20 W row as 15 + 5),
  `test_a_prior_spends_only_what_the_row_has_left` (two 500 W declarations on a
  200 W branch against a 500 W main report 100 + 100, residual 0),
  `test_a_prior_is_not_clipped_below_zero_by_a_reverse_flow_row`, and
  `test_a_prior_within_the_row_is_still_reported`.
* `tests/unit/test_auto_placement.py::test_modelled_siblings_share_the_row_instead_of_over_reporting`
  — this test previously *pinned* the defect at 19.57 + 19.57 = 39.14 W on a
  27.92 W row; it now asserts 13.96 + 13.96.
* Negative verification: reverting `_bound_configured_priors_by_row` makes
  `test_configured_priors_cannot_exceed_the_row_they_share` fail with 420 W, the
  proportional test report 30 W instead of 15 W, and the remainder test report
  500 W instead of 100 W.
* Live probe against the reference topology: adding declarations of 420 W and
  1200 W to the 58.01 W `soffit_plug` circuit (replaying the real 24 h capture)
  reports 58.01 W in both cases with the residual staying positive; with the
  guard reverted they report 420 W and 1200 W and the 1200 W case drives the
  residual from +873.48 W to −326.52 W.
* **The whole-install 24 h replay is unchanged by this fix**: 65.25 % coverage,
  34.75 % unknown load, 52 negative residuals and 0 nested double counts, both
  with and without the guard. That is expected, not a null result — the
  reference install declares no `expected.on_w` and no `monitored_by_ct_ids`
  (0 occurrences in its diagnostics payload), so no device reaches Level 3b.
  The fix is proven by the injected-declaration probe above and by the unit
  tests, not by the install's aggregate numbers.

**Non-claims.** This does not improve attribution quality — it prevents a
declaration from being subtracted as if it had been measured. It does not bound
`MODEL_ESTIMATED` values, which carry their own validated bounds, and it does
not change what a prior is graded as.

---

## ADR-0031 — A timeout budget follows the work, not the path

**Status:** Accepted · 2026-11-14 · Amends ADR-0029's timeout note

**Context.** ADR-0029's fix gave placement discovery a budget derived from the
window it analyses (`max(60, 2.5 s/h) + 1200`), because a multi-hour window runs
for tens of seconds and the engine writes nothing until it is done. It applied
that budget by adding the discovery path to `DEFAULT_ROUTE_TIMEOUTS`, an **exact
path** table.

Two callers reach the same work:

* the panel posts to `POST /api/v1/discover/placements`; and
* the Home Assistant integration's `discover_placements` service posts the
  identical command to `POST /api/v1/commands`.

Only the first had the work in its path. The second kept the 30 s default, so a
72 h run was cut off by the middleware and answered:

```
504 {"error": "timeout", "detail": "request exceeded the engine timeout", "retryable": true}
```

The ingress gateway had *already* recognised `discover_placements` on
`/commands` and granted it 6600 s; the engine cut it at 30 s anyway. The
integration's own client added a third, shorter bound: a 10 s default for every
command, so the request often never reached the engine at all.

This is the same defect class ADR-0029 fixed, one layer down: the budget was
attached to a *route* when the cost belongs to the *work*.

**Decision.**

1. **A slow command borrows the analysis budget.** The middleware resolves the
   budget from the route table first (unchanged), then, for
   `POST /api/v1/commands`, reads the body and returns the analysis budget when
   `command` is in `SLOW_COMMANDS`.
2. **The body is cached, not consumed.** Reading it to choose a budget would
   otherwise leave the handler with "request body is required"; `_request_body`
   stores the raw bytes under a `web.RequestKey` and `_read_json` reuses them.
3. **A malformed body keeps the default budget.** It is the handler's job to
   report a bad request; the middleware must not turn it into a different error.
4. **Only the named commands are widened.** An ordinary command keeps the 30 s
   default, so a hung `start_learning` cannot pin a request for nearly two hours.
5. **The client mirrors the engine's formula.** The integration derives its
   per-command timeout from the same `max(60, 2.5 s/h) + 1200`, clamping the
   window to the API's 2160 h maximum, so it never cuts short work the engine and
   gateway still allow.
6. **The list is pinned across deployments.** The engine, the gateway and the
   custom component each carry the set (they ship as separate units, so a shared
   import is not available); a test fails when they disagree.

**Rejected alternatives.**

* *Add `/commands` to the path table with the full analysis budget.* Makes every
  command slow-capable, including the ones that answer in milliseconds.
* *Move the integration's service onto `/discover/placements`.* A larger change
  to a public surface, and it would still leave `watch`-style callers of the
  commands route unprotected.
* *Remove the 30 s default.* The defect was never "there is a timeout"; it was
  that the budget did not match the work. Removing it makes a hung engine pin a
  request indefinitely.
* *Peek at the body with `request.json()` and rely on aiohttp caching it.* It
  does not rewind the stream; the handler then sees an empty body. This was
  measured, not assumed.

**Consequences.** A long discovery succeeds from either entry point. Malformed
commands still report `400 bad_request` with the default budget, and fast
commands are still bounded at 30 s.

**Verification.**

* `tests/unit/test_api.py::test_a_slow_discovery_survives_when_called_through_commands`
  — a 0.3 s command against a 0.05 s default and a 0.6 s analysis budget answers
  200 through `/commands`; without the guard it answers 504.
* `test_ordinary_commands_keep_the_default_budget` — a slow `start_learning`
  still times out, so the guard did not widen everything.
* `test_every_layer_agrees_on_which_commands_are_slow` — the engine, the gateway
  and `custom_components/wattmosaic/const.py` name the same set.
* `tests/integration/test_ha_integration.py` — ordinary commands keep the 10 s
  client timeout, `discover_placements` gets `2.5 * 72 + 1200`, an omitted window
  uses 24 h, and an absurd window is clamped to 2160 h.
* Manual end-to-end: a real `APIServer` with a handler that sleeps 35 s answers
  **200** through `/commands`; with the guard removed it answers **504**
  `{"error": "timeout"}`.

**Non-claims.** This does not make the analysis faster, and it does not raise the
30 s default for anything else. It does not change what the engine does with the
window; only how long it is allowed to do it.

---

## ADR-0032 — An expired ingress session is recovered by reloading, once

**Status:** Accepted · 2026-11-14

**Context.** Under Home Assistant ingress the panel is served at
`/api/hassio_ingress/<token>/`. The Supervisor holds that token's session for
**15 minutes**, and `validate_session` renews it on *every* request it proxies —
a sliding window, not a fixed lifetime.

The panel polls every 8 s, but `pollTick` returns immediately while the document
is hidden. A hidden tab, or a page left open overnight, therefore makes no
requests, nothing renews the session, and the first request after the window
answers **401**. `api()` had no branch for it, so the panel rendered the 401 as a
bare error with no way forward: the only cure is a fresh session, and a script
cannot mint one.

**Decision.**

1. **A 401 under ingress reloads the document.** Only the Supervisor can issue a
   session, and it does so when the top-level document is fetched. `location
   .replace(location.href)` keeps the hash, so the user lands back on the view
   they were reading, and does not stack an unusable history entry.
2. **The reload is bounded to one attempt.** A `sessionStorage` mark is set
   before reloading and cleared by the first successful response; if the fresh
   document still answers 401 the mark is consumed and the error is surfaced
   instead of reloading again. A later expiry can still recover.
3. **The gateway's own JSON 401 is excluded.** A wrong `WM_API_TOKEN` also
   answers 401, with `{"error": "unauthorized"}`; reloading cannot fix it, so
   that case keeps its error message. The Supervisor's expired-session response
   is not JSON, which is what distinguishes them.
4. **Every tab resume probes the session.** `visibilitychange` calls
   `pollTick()` on the overview and a `GET /health` on any other view, so an
   expired session is discovered on resume instead of on the next click.

**Rejected alternatives.**

* *Poll while hidden.* Browsers throttle background timers aggressively and the
  panel deliberately pauses; keeping a tab polling forever to hold a session open
  is the wrong trade.
* *Call `/ingress/validate_session` from the panel.* That is a Supervisor
  WebSocket command available to the Home Assistant frontend, not to an add-on's
  iframe; the panel has no such channel.
* *Retry the failed request.* It fails identically until the document is fetched
  again, so a retry only delays the reload.
* *Reload on every 401 regardless of body.* Turns a misconfigured token into a
  reload loop.

**Consequences.** A tab that sat idle past the window recovers with one reload
instead of an error the user cannot act on. A genuinely bad token still reports
itself, and an unrecoverable session fails once rather than flickering.

**Verification.**

* `tests/unit/test_panel.py::test_the_panel_reloads_the_document_when_the_ingress_session_expires`
  — the recovery path, the `location.replace(location.href)` call, the 401 gate,
  and the exclusion of the JSON 401.
* `test_a_resumed_tab_probes_the_session_even_off_the_overview` — the
  `visibilitychange` handler still refuses to act while hidden and probes on
  every visible resume.
* Manual: the four decision branches (expired session, gateway bad token,
  standalone, success) were exercised against the shipped predicate; only the
  expired-session-under-ingress case reloads.

**Non-claims.** This does not extend the Supervisor's 15-minute window, and it
does not keep a session alive while a tab is hidden. It makes the expiry
recoverable rather than silent.

---

## ADR-0033 — A long analysis must not run on the event loop

**Status.** Accepted, implemented in `0.2.1-dev.30`.

**Context.** Device discovery answered `504` on long windows. ADR-0031 had
widened the timeout budget and was live-verified — `POST /api/v1/commands` with
`discover_placements` returned 200 in 30.8 s, past the old 30 s cap — yet 504s
continued. So the budget was not the cause.

Measured against the live install rather than inferred:

| Probe, during a 120 h discovery | Healthy | During discovery |
| --- | --- | --- |
| `GET /api/v1/health` | 0.03 s | 4.01–4.10 s, then 504 `upstream_timeout` |
| `GET /healthz` (Supervisor watchdog) | 0.01 s | **503 at 4.01–4.67 s** |

Both endpoints run on the same loop as the analysis. Profiling the analysis
found the cost: `observations_from_history` paired each state transition with
the reading on either side of it by scanning that row's **entire** history, so
it was `transitions × rows × readings`. At production volume (180 candidate
entities, 32 branch rows) that measured **25 s at 72 h and 139 s at 168 h**, all
synchronous, all inline in the request handler.

**Decision.** Two changes, because they fix different halves:

1. **Index the pairing.** Each row is sorted once and binary-searched
   (`bisect_left` for the last reading before a transition, `bisect_right` for
   the level in force). Cost becomes linear in the readings, output unchanged.
2. **Move the compute off the loop.** `discover_placements` hands its whole
   compute block — parse, pair, correlate, plan placements, fit groups — to
   `asyncio.to_thread`, the precedent already used for `snapshot` and
   `devices`. A fast algorithm still cannot block the loop for a whole window;
   a free loop still cannot make a slow algorithm fast.

The thread is safe because the database connection is already opened with
`check_same_thread=False`.

**Alternatives rejected.**

* *Raise the timeouts again.* The loop was blocked, so no budget on the same
  loop could be honoured — a longer budget only lengthens the outage.
* *Cache the analysis result.* Correctness is not the problem and a cache hides
  the cost behind a warm path that a first run still pays.
* *Chunk the computation into cooperating async steps.* More machinery than the
  work needs; the block is a pure function of the payload.

**Consequences.** Health and the watchdog probe stay responsive during a long
analysis, so the App is no longer restarted mid-discovery and the gateway no
longer reports a busy engine as a timeout. A week-long window is still bounded
by whatever proxy sits in front of Home Assistant — that is a separate,
unavoidable layer (see `docs/troubleshooting.md` §9.2), not this defect.

**Verification.**

* `tests/unit/test_correlation.py::test_pairing_agrees_with_a_slice_scan_reference`
  rebuilds every observation from the definition and requires an exact match, so
  the index cannot be fast-and-wrong.
* `test_pairing_cost_grows_linearly_with_the_window_not_quadratically` and
  `test_a_real_72_hour_window_pairs_in_seconds` pin the cost.
* `test_discovery_analysis_runs_off_the_event_loop` and
  `test_the_pairing_pass_is_what_made_discovery_slow` pin the shape of the fix.
* Live, on `0.2.1-dev.31` during a 120 h discovery: `/health` worst 2.38 s,
  `/healthz` worst 0.34 s, neither ever non-200 (before: 4.10 s and six 503s).
  168 h then completed 200 in 45.6 s internal / 36.2 s external, where it had
  previously been cut off at 90.0 s.

**Non-claims.** This does not make a 168 h window complete within any particular
proxy's timeout, and it does not claim the earlier timeout-budget work
(ADR-0031) was the cause — it was a real but different defect.

---

## ADR-0034 — Every CT is a circuit; direct measurement is removed with the role

**Status:** Accepted · 2026-11-14 · Supersedes ADR-0025's retention of `dedicated_device` as a declaration and
supersedes ADR-0029 (the deprecation of that declaration); leaves ADR-0026 unchanged

> **Numbering note.** The specification that authorised this decision
> (`docs/specs/retire-dedicated-ct-concept/decisions.md`) calls it "ADR-0027",
> because it was written when ADR-0026 was the highest record. Records have landed
> since — ADR-0027 (the App panel), ADR-0028 (device links), ADR-0029 (deprecating
> the declaration), and ADR-0030 through ADR-0033 — and they are cited elsewhere in
> `PROJECT_STATUS.md` and in the shipped docs. Renumbering existing accepted
> records to free the slot would rewrite history and break those citations, so
> this decision takes the next free id. Every reference to "ADR-0027" inside the
> specification set means this record.
>
> **Relationship to ADR-0029.** ADR-0029 deprecated the manual `dedicated_device`
> *declaration* while keeping the capability, and scheduled removal "for a later
> ADR that demonstrates on live evidence" that the inferred equivalent reproduces
> the direct reading. This is that later ADR, and it goes further: the concept
> itself goes. ADR-0029's diagnostics-only machinery (`deprecations.py`,
> `WM_DEPRECATE_DEDICATED_DECLARATION`, `health["deprecations"]`) is removed with
> it, because a notice pointing at a role that no longer exists has nothing left
> to say.

### Context

ADR-0025 reclassified discovery's fallback from `CTType.DEDICATED_DEVICE` to `CTType.BRANCH`, on the grounds that a single-channel CT is a conductor, not an appliance, and discovery has no evidence for privacy. It deliberately retained `dedicated_device` as an *explicit user declaration* — the only legitimate source of the fact.

That retention created a two-class vocabulary: the product said "dedicated" in five UI surfaces, backed by three distinct concepts (a role, a monitoring level, and a set of persisted rows), while discovery never produced one. The user concluded the concept itself is deprecated and instructed full removal, including the capability it gated.

Investigation confirmed what that costs:

- `dedicated_channel_for` (`electrical/topology.py`) was the only resolver feeding `resolve_direct` (`electrical/direct.py`).
- `EffectiveConfig.allows_direct_measurement` (`disaggregation/configuration.py`) gated the Level-1 branch (`disaggregation/engine.py`), which was the sole producer of `Source.DIRECT_MEASURED`.
- A device alone on its row still receives a whole-row wattage through `_is_solo_row` (`disaggregation/engine.py`), but as `Source.INFERRED`, without the 0.55 confidence floor (`quality/confidence.py`).
- The live install *reportedly* stores ~21 `dedicated_device` rows (`PROJECT_STATUS.md`), so the change may affect real devices, not just vocabulary. **This figure is uncorroborated**: successive snapshots record 21/0/22/26 and a 2026-11-10 reset may have destroyed the data. It must be re-counted from the live database before any live apply, and no migration total may assume it.

### Decision

1. **`dedicated_device` is removed as a concept, not renamed.** No replacement boolean or neutral flag is introduced. A single-device channel is expressed structurally: it is a `branch` row with exactly one declaring device, which the solver already detects via `_is_solo_row`.
2. **Level-1 direct measurement is deleted.** `resolve_direct`, `DirectReading`, `dedicated_channel_for`, the `direct_is_ours` gate and the Level-1 branch are removed. Results for former dedicated rows grade through the normal tier rules.
3. **`MonitoringLevel.DEDICATED` is removed.** Monitoring is derived by `derive_monitoring`: a stored non-`UNKNOWN` declaration wins; only `UNKNOWN` falls through to the graph. A stored `"dedicated"` declaration resolves to `UNKNOWN` and then derives from attribution rows, which yields `SHARED` for any device with rows.
4. **`DeviceTopology.dedicated_ct_ids` is removed.** Attribution lives entirely in `branch_ct_ids`.
5. **Historical `source = "direct_measured"` rows stay readable.** The `Source` enum member is retained so existing database rows do not become invalid.
6. **Both data migrations land before the enum narrowing.** Engine schema v9 demotes rows and moves ids; the HA config-entry migration rewrites stored assignments. Neither is optional.

### Consequences

- Former dedicated devices report `inferred` rather than `direct_measured`, at lower tiers and without the direct confidence floor. On the reference install this is reported as ~21 of 28 devices — a figure that is uncorroborated and must be re-counted before any live apply.
- An OFF device on a solo row can report `unexplained_load_on_device_circuit` and become `unknown`. This is the honest answer under ADR-0026's "attribute the measured step".
- The contract breaks (`CONTRACT_VERSION` 1.5.0 → 2.0.0); clients reading `dedicated_ct_ids` must migrate.
- Roughly 23 unit test files, 5 integration files, 4 simulation/e2e files and every generated schema require edits.

### Rejected alternatives

- **Keep the capability, retire only the vocabulary** (replace the role with a neutral `single_device` boolean). Preserves direct measurement, but keeps the concept under another name and re-opens the ADR-0025 debate about whether a structural fact can stand in for a declaration. The user explicitly chose full removal.
- **Labels/UI only.** Leaves the enums, the declaration and the stored rows in place; does not satisfy the instruction.
- **Retain `dedicated_device` as a hidden accepted value.** Keeps the vocabulary in the product and contradicts the acceptance criterion that no shipped string contains it.

### Relationship to prior ADRs

| ADR | Effect |
| --- | --- |
| ADR-0025 (single-channel CT is a branch) | Its discovery half stands. Its retention of `dedicated_device` as a declaration is superseded. |
| ADR-0026 (attribute the step, not the row) | Stands unchanged; the shared/solo attribution rules survive and become the only path. |
| ADR-0011 rule 2 (a shared CT is an upper bound) | Unaffected. |

### Verification

Covered by `docs/specs/retire-dedicated-ct-concept/design.md` AC-1 … AC-11, principally: a pre-change database opens and migrates (AC-2), every device keeps an attribution row (AC-3), a legacy HA entry replays without a 400 (AC-5), no write can reintroduce the role (AC-6), and `tools/dev/verify.py` is green end to end (AC-8).
---

## ADR-0035 — One canonical domain model and a single 3.0 cutover

**Status:** Accepted · 2026-11-18

**Context.** The current engine welds device identity to the measuring CT: discovery mints `dev_<ct>` devices, topology and mapping share one version, and an unexplained reading becomes a fake device. Contract 2.x cannot express Physical Devices, Load Components and Measurement Endpoints as separate entities, so a staged dual-shape API would keep the flawed identity model alive on the live path. Every push to `main` publishes a release, so half-migrated states there would reach dev-channel users; `api_client._check_contract` already refuses a major mismatch.

**Decision.** (DEC-01, 02, 04, 07, 08, 09, 26, 30)

1. **One breaking cutover to contract `3.0.0`.** Engine, HA integration and panel ship in the same release, with no dual-read period. All intermediate work lands on `feat/realtime-v3`, never on `main`.
2. **Rollback is backup-and-restore, not down-migration.** Before any migration of version 13 or higher the DB file is backed up beside itself; rollback means reinstalling the previous add-on version and restoring that backup. There are no down-migrations; legacy tables stay read-only for one release.
3. **Device identity survives verbatim.** Every existing `device_id` (`dev_<ct>`, `dev_auto_*`, user ids) becomes the Physical Device id; new devices use `pd_<ulid>`. Discovery stops minting one device per CT — a CT is a Measurement Endpoint, and what it sees without an explained device is a Reader Residual row, never a fake device. Devices come from HA devices that own load-evidence entities, user declaration, or a promoted Unknown Load Profile.
4. **Load Components are first-class in the contract, storage, matrix rows and models**, and are user-declared only; learning may suggest but never creates one.
5. **One many-to-many `ha_entity_links` table** links an HA entity to a subject with `target_kind ∈ {device, component}`; one entity may link to several subjects. Disambiguation is a joint-inference question, not an ingestion refusal.
6. **Version ids are human-readable and monotonic** — `topo-<n>`, `map-<n>`, `mdl-<subject_id>-<n>`, `snap-<ulid>` — each with an integer `*_number` companion.
7. **Legacy inference history is re-labelled, not silently read as current.** Rows with `provenance.power_w_is_placeholder=true` migrate to `power_w = NULL` and carry `legacy_semantics=placeholder_zero`; old `source=direct_measured` rows are shown as `legacy`, not `MEASURED`.
8. **Retention is tiered and configurable.** Small version tables (mapping cells, topology, mapping, models) are kept forever; `event_evidence` for 400 days; raw high-resolution samples in evidence windows for 30 days.

**Consequences.** The cutover is large but atomic: clients reading 2.x shapes must migrate at the same release, and an operator can only roll back by restoring a DB backup. Preserving device ids keeps HA entities and long-term statistics intact, while the endpoint/device/component split makes plug relocation and shared readers representable. The null migration means historical zero placeholders become gaps rather than false zeros.

---

## ADR-0036 — Single-subject endpoints and MEASURED, amending ADR-0034

**Status:** Accepted · 2026-11-18 · Amends ADR-0034 decision 2; decisions 1, 3 and 4 stand

**Context.** ADR-0034 removed the CT-role concept and the direct-measurement path it gated, on the grounds that a declaration about a *circuit* is not evidence about a device. That reasoning does not apply to a smart plug or appliance energy monitor, which physically measures one load. Distinguishing a property of an *endpoint* from a claim about a circuit lets MEASURED survive without reinstating the retired role. The vocabulary test (`tests/unit/test_docs_vocabulary.py`) forbids reusing the retired names.

**Decision.** (DEC-05, 06)

1. **A Measurement Endpoint whose declared scope is exactly one Physical Device or Load Component produces `MEASURED`** and acts as an anchor in joint inference. The scope is `EndpointScope.SINGLE_SUBJECT`; it starts as a **candidate** and is effective only after the user confirms it. A circuit CT never gets that scope automatically.
2. **The retired CT-role vocabulary stays retired.** The new concept is an endpoint scope and must not reuse the removed role, monitoring level or field names. ADR-0034's decisions 1 (no replacement flag — a single-device channel stays a structural one-device branch row), 3 (the monitoring level is removed) and 4 (the old dedicated-CT-id field is removed) are unchanged; only decision 2 is amended, so a confirmed single-subject endpoint is a legitimate direct-reading path.
3. **Discovery lists every non-CT-monitor HA power entity as a candidate endpoint** with no ingestion. The engine ingests its samples only after the user accepts it in HA setup or the panel.

**Consequences.** Plugs and appliance monitors become first-class measurement sources without claiming anything about circuit CTs. The storage-protection case that motivated candidate-only ingestion is preserved: undeclared power entities are not ingested by default, so they cannot flood ADR storage. Evidence-tier grading for other devices is unaffected.

---

## ADR-0037 — Typed topology edges, edge authority and the minimal-HA fold-in

**Status:** Accepted · 2026-11-18

**Context.** Topology is currently expressed as pointer fields on channels and consumed unconditionally as hard structure. A single event can promote a relationship to fact, a parent-only change is treated as evidence against containment, and an untracked `minimal-ha-setup` draft would write inferred parents as user declarations and silently confirm them. The handbook requires edges to be typed, versioned and promoted only by sustained independent evidence.

**Decision.** (DEC-10, 11, 12, 13)

1. **Edges are the authority.** A user-declared parent creates `CONTAINS` with `declared_by=user, lifecycle=CONFIRMED`; on ≥ N contradicting independent events it moves to `CONFLICTED`, never silently deleted. Inferred edges go `CANDIDATE → PROVISIONAL` (engine) `→ CONFIRMED` after ≥ 8 independent sign-consistent events from ≥ 2 distinct causes. **One event never moves an edge past CANDIDATE.** The user can pin or reject any edge.
2. **The pointer fields are removed from the 3.0 contract** and replaced with typed edges `CONTAINS`, `PAIRED_LEG` and `SAME_CONDUCTOR`. A read-only derived "primary tree" view serves the UI and HA. Only CONFIRMED edges are structural; PROVISIONAL edges are soft alternatives and CANDIDATE/CORRELATED edges are never structural.
3. **A missing child under a nested parent does not drop the parent row.** The child's contribution is an unknown column with the child's last-known level as a soft prior and inflated variance; it is never set to zero.
4. **The `minimal-ha-setup` draft is folded into H2 and rebased onto 3.0.** HA writes only what the user picks — endpoints, optional user-declared parents and plug scope. It never writes an engine-inferred parent as a declaration and performs no silent topology confirmation; engine proposals remain engine-owned PROVISIONAL edges.

**Consequences.** Wrong structure cannot silently become fact, and a single noisy transition cannot confirm an edge. Coverage figures move because parent rows with missing children are now kept and counted. The HA setup flow becomes the single place users declare topology, eliminating two competing write paths.

---

## ADR-0038 — Event-driven three-loop runtime, superseding the 5 s full recompute

**Status:** Accepted · 2026-11-18 · Supersedes the 5 s full recompute

**Context.** The engine currently recomputes an absolute solution every 5 s on the asyncio loop, using a four-buffer, four-clock pipeline and treating an `ON` entity state as load evidence. ADR-0033 showed that long analyses block health probes; the handbook forbids a periodic full solve entirely. Real CT cadence is ~15.7 s, so event windows must be derived from observed cadence rather than a hardcoded 2 s.

**Decision.** (DEC-03, 14, 15, 17, 18, 37)

1. **No periodic full solve.** Inference runs per closed or revised Event Group in the event loop. A steady-state absolute pass runs per reader when its level changes beyond its noise band, plus a 60 s staleness heartbeat that publishes only `stale_sources` and aging.
2. **PROVISIONAL is published at the first post-event sample of the earliest reader** (~0–16 s at the measured cadence). An HA state change with no reader sample yet stays `DETECTED` with no watt value.
3. **Events from unlinked entities are kept in a bounded in-memory ring** for grouping and candidate generation, and persisted only if they join an Event Group that becomes evidence.
4. **Event windows default to 30 s pre and 120 s post**, configured per load class. Pre-window noise comes from long-run per-reader statistics, never from the few samples inside a 30 s pre-window.
5. **The legacy `WM_INFERENCE_INTERVAL_S` option is accepted, ignored with a startup warning for one release, then deleted**, so add-on config validation does not fail on a user-visible option.
6. **One background worker thread runs chunked jobs capped at 2 s of CPU.** `/healthz` p99 < 100 ms under load is a gate; long inference runs off the event loop on an immutable input bundle.

**Consequences.** Idle periods cost no full solve, and a plug transition can publish a provisional value before a steady sample arrives. Nobody may infer from an aborted or stale sample: staleness is published rather than zero-filled. The compatibility warning gives operators one release to remove the obsolete config option.

---

## ADR-0039 — Group estimates, null semantics and estimate status

**Status:** Accepted · 2026-11-18 · Supersedes ADR-0026's greedy measured-step credit and ADR-0030's proportional sharing; the "accounted ≤ measured" invariant of ADR-0030 is kept

**Context.** The current solver publishes 0 W where a value is unknown, then splits a group equally (250 W / 250 W on a 500 W row) using a model as a bound. ADR-0026 credited the measured step greedily to the one changing device, and ADR-0030 shared over-declared priors proportionally; both fabricate a per-device number where the evidence does not separate the loads. The handbook requires an honest null, justified bounds and a group functional estimate.

**Decision.** (DEC-19, 20, 21, 22, 23, 24, 25)

1. **A non-identifiable member gets `point_w = null`, mathematically justified bounds and `NON_IDENTIFIABLE`.** A model learned from isolated events counts as identifiability evidence through the history-stacked experiment matrix; if history separates the devices they are `IDENTIFIABLE` and get values. **Model priors are never bounds and never floors.**
2. **Declared wattage priors sharing a row are not allocated proportionally.** Proportional clipping is removed; declarations are model priors (λ_m), and an explicit user allocation (a later feature) is published as `ALLOCATED` with an `allocation_rule`. The invariant that accounted power never exceeds what the row measured is kept.
3. **The greedy measured-step credit is superseded.** The measured step becomes one hypothesis scored against the unknown-load alternative inside the joint solve, rather than an automatic credit to a single device.
4. **The published snapshot comes from the steady-state absolute solve, constrained by the identities and groups established by event-delta inference.** A disagreement beyond 3σ marks the device `CONFLICTED` in mapping status and surfaces it in `unresolved_events`.
5. **The unknown-load penalty λ_u is learned per reader scope** from the residual engine and starts low so unknown is cheap; it is exposed as `WM_UNKNOWN_PENALTY_SCALE` and monitored by the share of |ΔY| explained by ΔU per reader per day.
6. **Confidence stays an uncalibrated engineering score, labelled "not a probability"**, with inputs scoped to the handbook's seven components. Evidence tiers are retired in favour of `EstimateStatus × IdentifiabilityStatus`.
7. **HA presents a device power state of `unknown` (None)** unless the status is `MEASURED`, or `ESTIMATED` with `IDENTIFIABLE`. Bounds, status, identifiability, group id and versions become attributes; new group power sensors live on a synthetic group device per stable `group_id`. Existing unique ids are unchanged, past 0 W history becomes gaps going forward and is not rewritten, and energy integration never integrates a null.

**Consequences.** Two lights on one row now yield a group estimate and two honest nulls instead of a fabricated 250/250 split; a fixed load can no longer be promoted by a step it did not cause. Attributed percentages will fall where groups were falsely resolved, which V1 re-baselines deliberately. HA shows gaps where 0 W used to be asserted, which is safe for recorder statistics.

---

## ADR-0040 — Matrix rows, endpoints and retention of matrix history

**Status:** Accepted · 2026-11-18

**Context.** The current matrix makes every HA registry device a row, so one appliance can appear twice, and `/mapping` recomputes the whole matrix under the writer lock with no persistence. The handbook wants a stable row set, a real matrix API and a diagnostic-free default view that still keeps history for replay.

**Decision.** (DEC-27, 28, 29)

1. **Rows are drawn from the canonical registry:** Physical Devices and Load Components, plus Device Group, Unknown Load Profile, Reader Residual and derived Summary rows. An HA registry device is **not** a row unless linked to a Physical Device; HA `area_id` is read for display grouping only.
2. **`/mapping` is deleted** and replaced by `/api/v1/matrix` plus drill-down routes. No known external consumer relies on the old endpoint.
3. **A compact cell shows the status glyph and text, the value or interval, and a confidence glyph**; everything else lives in the drill-down. The current debug cards move behind a "Diagnostic" toggle on the matrix page.
4. **Matrix history is retained with the other version tables:** `mapping_cell_versions`, topology, mapping and model versions are kept forever; the evidence behind them follows the 400-day / 30-day retention of ADR-0035.

**Consequences.** The same appliance can no longer appear as two rows, and a per-result cell update replaces the full recompute. Operators lose the always-on debug cards but keep them one toggle away, and replay still has the cell history it needs.

---

## ADR-0041 — Delta-basis models, legacy models and promotion

**Status:** Accepted · 2026-11-18

**Context.** Every current power model is fitted on whole-circuit power and graded with a whole-number R² gate, so a clean fixed load (MAE 0.3 W) can never pass R² ≥ 0.70 and composite/dimmable models reload broken. A 3.0 system must learn from device-attributed deltas, keep legacy models readable without trusting them, and promote on frozen evidence so a single event cannot change an active version.

**Decision.** (DEC-31, 32, 33, 34, 35)

1. **Legacy absolute-basis models are kept read-only, flagged `legacy_absolute`.** They are not served as validated power and are not used as priors, except on a confirmed single-subject endpoint. New models are retrained from delta evidence.
2. **Auto-promotion is allowed.** It uses per-class criteria on a frozen evidence-id set and requires ≥ 5 independent confirmed events. A subject's first version and any class change are flagged "review suggested" but are not blocked.
3. **A user declaration wins for priors.** Learned evidence never overwrites a declared prior; a discrepancy beyond 3σ is surfaced as a mapping-status / diagnostic item rather than silently applied.
4. **Model class is the declared `LoadShape`.** If undeclared, learning starts with `Fixed` and may *propose* a class change shown in the panel; it never applies one silently.
5. **Reconciliation and replay write only into the engine's versioned derived namespace.** HA long-term statistics are not rewritten.

**Consequences.** Fixed loads become promotable under per-class criteria, and a legacy model can no longer masquerade as a validated estimate after reload. Versioned replay is reproducible without touching HA's append-only statistics. Rollback reactivates only the last version whose event log records activation, so a rejected candidate cannot come back.

---

## ADR-0042 — Raw CT capture is a debug option; the HA recorder is production history

**Status:** Accepted · 2026-11-19 · Amends the raw-sample clause of DEC-30 (ADR-0035)

**Context.** The engine persists every canonical CT reading into `ct_samples`, which
accounts for about **0.71 of the 0.81 GB/day** of database growth in the full-scale
benchmark (TODO §1 of the realtime-topology-disaggregation spec). No production path
reads that table: detection, evidence windows and quality use in-memory rings, restart
recovery reloads a reader-state blob, and no API endpoint, panel view or learning path
queries it. Every CT reading also arrives as a Home Assistant `state_changed` event, so
HA's recorder already holds the same stream with a default `purge_keep_days` of 10, and
polarity and multiplier are re-derivable from the versioned topology and mapping. Storing
a second full-rate history on Pi-class hosts is therefore a developer convenience, not a
production requirement.

**Decision.**

1. Full-rate persistence of canonical CT readings is a **debug option**, controlled by
   `raw_capture_days` (`WM_RAW_CAPTURE_DAYS`, App option `raw_capture_days`, range 0–90,
   **default 0**). At 0 the engine does not persist CT readings; at N > 0 it persists them
   and keeps N days.
2. The **Home Assistant recorder is the production raw history**. Replaying from HA
   history is a developer-tooling feature in `tools/`; engine code never reads HA history
   or registries (ADR-0028) and stays read-only toward HA.
3. `ct_samples` gets its own `capture` retention tier. The on-loop `db.prune` and the
   evidence prune no longer delete from it; a batched background job is the only runtime
   path that does, in bounded `BEGIN IMMEDIATE` transactions with a batch and time budget.
4. This **amends DEC-30's raw-sample clause**: canonical CT readings are no longer
   persisted by default. The `event_evidence.samples_json` thinning horizon
   (`WM_EVIDENCE_RAW_RETENTION_DAYS`) is unchanged, as are `ha_events_v3` and the other
   raw-tier tables.

**Consequences.** Three caveats are accepted and documented: (a) users who exclude 1 Hz
power sensors from the recorder or shorten `purge_keep_days` have no HA history and can
set `raw_capture_days`; (b) HA history has no engine `received_at`, so a replay loses
arrival delay and reordering and timing bugs need `raw_capture_days > 0`; (c) after a
detector fix, previously missed events can only be re-detected within the recorder window
(10 days by default). On upgrade, legacy `ct_samples` rows drain in the background. SQLite
reuses freed pages, so the database file stops growing but does not shrink without a
manual `VACUUM` taken with the engine stopped; no automated shrink is performed.

---

## ADR-0043 — Topology is dynamic; there is no topology confirmation

**Status:** Accepted · 2026-11-20 · Supersedes ADR-0008 · Amends ADR-0037

**Context.** An edge used to reach `CONFIRMED` and stay there. Lifetime
`EdgeEvidence` counters never decayed, a persisted structure decision kept a
PROVISIONAL edge CONFIRMED across restarts, and "requires confirmation" was
shown throughout the API, integration and panel. A 300-support edge needed
about 100 conflicts before its ratio moved: a plug relocation left H using a
stale parent indefinitely, while "confirmation" implied a terminal truth the
engine could not actually guarantee.

**Decision.** (HB §4.3, DEC-10)

1. **No terminal topology state.** `TopologyEdgeState.STRUCTURAL` (contract
   4.0.0, renamed from `CONFIRMED` on topology edges) means only that the
   observation operator H uses the edge *right now*. Mapping confirmation is
   a different concept and is unchanged.
2. **Evidence decays by verdict count, never wall clock.** Each decisive
   verdict folds `w = 0.95 * w + (verdict)` for both support and conflict
   weights (`EVIDENCE_WINDOW = 20`). Parent-only verdicts are neutral. The
   lifecycle is a pure function of those weights, the gates and the current
   state: an edge moves up *and down*, a recovered CONFLICTED edge climbs
   back, and a quiet period never erodes a true edge (replay stays
   deterministic without a clock).
3. **No sticky confirmation.** Remembered structure decisions may choose a
   parent or demote a transitive grandparent, but never hold an edge
   STRUCTURAL whose evidence is below PROVISIONAL, and never hold one without
   series. The persisted `t5_structure_decisions` lock is removed.
4. **User authority is explicit.** A declared edge keeps STRUCTURAL as a
   *prior* (unless recent evidence makes it CONFLICTED) and a pin is the only
   way to freeze an edge. A pinned edge still reports its conflict ratio.
5. **Versions follow structural changes.** A version is proposed when an edge
   enters or leaves STRUCTURAL (including STRUCTURAL→CONFLICTED), debounced to
   at most one inferred version per 900 s unless a removal happens. Mapping
   and model versions are independent.
6. **The confirmation vocabulary is removed** from `NestingCandidate`, the
   topology API, the learning gate, the HA integration and the panel.

**Consequences.** A plug move now demotes an edge within a few dozen
conflicting events and the same edge re-promotes once the evidence recovers.
Users see an edge's state, strength and conflict ratio instead of a binary
confirmed/candidate flag. One event still never moves an edge past CANDIDATE,
parent-only changes stay neutral, and REJECTED/pinned overrides stay hard.

---

## ADR-0044 — The engine ingests monitor companion quantities of declared readers

**Status:** Accepted · 2026-11-21

**Context.** A Refoss-style monitor publishes voltage, current and power-factor
entities beside its power sensor, but no factor entity. A monitor-applied ×2 is
therefore invisible to the engine, yet `f = |P| / (V·|I|·|PF|)` snapped recovers
it exactly. Voltage sags decide a reader's mains leg (19/19 correct on full
history); a sustained high current distinguishes a feeder from a branch circuit.
HA's registries are available only inside Home Assistant, and ADR-0028 forbids
the engine from reading them.

**Decision.**

1. The integration resolves, on the monitor's HA device, the entities whose
   `device_class` is `voltage`, `current` or `power_factor` and declares their
   entity ids with the endpoint config revision (a new optional payload field).
   The engine never reads HA's registries; ADR-0028 is unchanged.
2. The engine subscribes to those declared companion entities and keeps a latest
   record and a bounded 30 s-bucket ring per reader. Companion entities are
   **never readers** and never emit a power reading. A power sample's companion
   fields are filled only from a value at most 30 s old; absent stays `None`.
3. An hourly background job derives monitor-applied factors from the aligned
   companion series and appends `MeasurementFactor(applied_by="monitor",
   declared_by="inferred")` intervals when the factor changes. It never
   overwrites a user-declared factor and leaves readers with no qualifying data
   unknown, without a row. The T5 fold already invalidates on factor row count.
4. An aligned-rebuild-only classifier groups voltage references by correlation,
   removes the common mode, clusters references into two legs by residual
   correlation, and reduces per-reader step sags to `L`/`R`/`both`/`unknown`.
   `both` keeps E3's `leg_unidentified`; a definite leg breaks E3 ambiguity in
   favour of the one parent on the same leg; L-vs-R caps a CONTAINS edge at
   CANDIDATE once both readers have enough steps (a veto only). A 5-min mean |I|
   above 12 A tags `not_branch_circuit`, used only as an equal-standing parent
   tie-break.

**Consequences.** Monitor factors, leg indices and branch tags become available
live from declared companions, with no registry reads in the engine and no
per-fold cost: all series analysis runs once per aligned rebuild. Contract
4.1.0 adds the optional endpoint fields; migration v030 adds the columns.
Readers without declared companions behave exactly as before.

---

## ADR-0045 — Placement is display; lifecycle thresholds are calibrated from replay

**Status:** Accepted · 2026-11-21 · Amends DEC-10

**Context.** Ten days of reference replay plus two data studies produced a
topology with no false placements at PROVISIONAL or STRUCTURAL: every error was a
miss. That means the promotion thresholds were too conservative once the
containment, zero-floor, level, mirror and health vetoes were in place. It also
showed that the tree shown to a user should show one best-guess parent per
child even when the crossing is only CANDIDATE or PROVISIONAL, without treating
that guess as electrical fact.

**Decision.**

1. **Placement is not structure.** At every settle the engine computes one
   placement per non-root reader from the scored, vetoed CONTAINS edges:
   `score = max(wlift, 0) * (s + 0.5) / (s + k + 1)`, preferring the deeper
   parent in a soft chain, with bands high / medium / low / unplaced and a
   `both_legs` placement for a leg-unidentified child. It is API/panel display
   and diagnostics only; the observation operator H still uses STRUCTURAL edges.
2. **Calibrated lifecycle thresholds** (amending DEC-10): containment caps at
   ≥10 informative violations per 1000 over ≥120 buckets (drop the former
   ">0 caps" rule); PROVISIONAL needs `support_w ≥ 2, r ≤ 0.34, wlift ≥ 0.10`
   when `n ≥ 8`; STRUCTURAL needs `support_w ≥ 3, r ≤ 0.10, wlift ≥ 0.13`.
   A ≥8-step, high-lift, low-violation pair may substitute for the support floor.
   Hysteresis stays proportional (`KEEP_SUPPORT_STRUCTURAL = 2`,
   `KEEP_CONFLICT_RATIO_STRUCTURAL = 0.15`). One event never passes CANDIDATE:
   two verdicts or at least eight steps are still required.
3. **Current rules.** Raw current (factor-free, polarity-free) on 1-minute means
   adds an informative containment veto, a set-current KCL alongside the power
   KCL, and per-reader rating classes and role hints. A child whose 5-min max
   exceeds its parent's 1.05× + 0.5 A is vetoed. Current analysis runs only at
   aligned rebuilds; absent current is a silent skip.
4. **Inferred SAME_CONDUCTOR.** An affine copy (2-min correlation ≥0.985 over
   ≥24 h, slope 0.9–1.1, offset ≤150 W, mutual best match, not co-sampled) is an
   inferred edge through the normal lifecycle. A declaration always wins; the
   fitted slope and offset are diagnostics. Co-sampled readers are the legs of a
   balanced 240 V pair, not duplicates. The E6a co-sampling check uses sample
   timestamps coinciding within 2 s for ≥90% of samples; E6b will refine it.
5. **Leg guard.** A reader's leg comes only from its own ΔP against the reference
   ΔV (current-driven sag), never from which voltage group its own voltage entity
   belongs to.

**Consequences.** Direct recall rises from 0.57 to 0.74 at STRUCTURAL and 0.87
at PROVISIONAL on the reference install, with no false placements. The panel can
draw a useful hierarchy before any edge is STRUCTURAL, while keeping the source
of each link visible. No contract change: placement and ratings live in API
payload dicts. E6b will add synchronous differencing and pulses.

### E6b amendment — synchronous evidence (2026-11-21)

E6b completes the topology-evidence work with synchronous differencing. The
runtime tracks co-sampling cheaply from sample timestamps (a bounded ring per
reader, refreshed at aligned rebuilds): two readers are co-sampled when at
least 90 % of each one's samples have a counterpart within 2 s. For a
co-sampled parent/child pair the T5 fold measures the parent's change across
exactly the child's sample pair, with no anchored window and no P6 spread veto;
support requires a same-sign match within 10 % + 15 W, conflict requires a flat
parent (±3 σ) with a resolvable child step. Pairs that are not co-sampled keep
the anchored-window verdict unchanged. A bounded per-reader pulse ring turns a
confirmed single-sample pulse into two synchronous verdicts (ON and OFF),
without changing P3's detector. Placement discounts a co-sampled candidate by
its conflict ratio (contrast ranking). The inferred SAME_CONDUCTOR detector is
wired into the live runtime at aligned rebuilds: an inferred edge goes through
the normal lifecycle (declarations win), and an inferred alias that reaches
STRUCTURAL is suppressed like a declared one for T5. All new data lives in API
payload dicts; there is still no contract change.

---

## ADR-0046 — Circuit moves are user declarations applied over placements

**Status:** Accepted · 2026-11-22 · Cites DEC-10, ADR-0043, ADR-0045

**Context.** The panel hierarchy is built from one placement per child at any
confidence (ADR-0045), but a placement is only a display guess: when inference
gets a parent wrong there was no way for a user to correct it from the Topology
tab. The live inference ledger is seeded from the active version only at
startup, so a new user edge does not change `report.by_child` until restart.
Devices were also missing from the placement tree: it rebuilt circuit rows only
and discarded the device nodes `build_display_tree_v3` had attached.

**Decision.**

1. **Atomic move endpoint.** `POST /topology/circuits/{reader_id}/parent` takes
   `{"parent": "<endpoint_id>"}` or `{"parent": null}` (top level). It closes
   in-force user parent edges and rejects in-force inferred parent edges for the
   child, declares one pinned `CONTAINS` edge for a non-null new parent, records
   one `ConfigurationEvent` and promotes one topology version. A cycle is
   refused before any write; an unchanged move is a no-op that returns 200.
   Power models and mapping edges are never touched.
2. **Read-time override.** A pure `apply_user_placements(report, edges)` overlays
   the persisted CONTAINS history on the ledger's `PlacementReport` for both
   `/topology/tree` and `/topology/v3`: an in-force user/pinned edge wins over a
   higher-scoring inferred parent, a rejected current pair falls back to the
   first non-rejected alternative, and no alternative yields an explicit
   `user_root` placement. New `reason` values `"user"` and `"user_root"` are
   API-payload strings; there is no contract change.
3. **Devices follow the mapping.** Each circuit node in the placement tree gets
   the device rows its reader maps to, after its sub-circuits; readers unknown
   to topology get an "Unplaced devices" group. The panel lets the user drag a
   circuit onto another circuit (or a top-level drop zone), behind a
   confirmation. Drag-and-drop is the only move gesture; the earlier "Move…"
   button was dropped as redundant.

**Consequences.** The live ledger is never mutated; user authority wins in
display through the read-time overlay and in H through T1's existing
user pin/reject override rule, and survives later inference runs. The panel
still computes no power (ADR-0001) and reads no HA registry (ADR-0028). A broken
placement-history read degrades to the unmodified tree, never a 500.

---

## ADR-0047 — Every emitted HA event is persisted eagerly; startup prime is state, not evidence

**Status:** Accepted · 2026-12-21 · Amends DEC-17 (ADR-0038)

**Context.** On the live install a light toggle changed HA, and the engine's
`ha_events_v3` and `event_groups` had no matching row for the toggle 25 s
later. Two causes were observed. First, every emitted HA event was 0.98 s
behind or absent (58 of 1 775 events missing at shutdown; the ON event of the
toggle arrived only after the window) because `on_ha_event` waited for a
publish to persist linked events and an HA-only group that closes UNRESOLVED
never publishes; eager persistence of *all* events is now the rule. Second,
`_prime` replays the HA state snapshot on every connect and reconnect, and
the engine emitted those rows as live HA events: 1 334 of 1 373 events in the
live database were observed before the engine started, some days old. An
HA-only group also produced no `event_inference_records` row at all, so a
toggle could not be attributed, reviewed or learned from.

**Decision.** (DEC-17 amended, HB §6.6, §12.3, §18)

1. **Startup prime is state, never an HA event.** `_prime` replays seed reader
   state only (`ha_events_primed`); live `state_changed` frames still emit even
   when HA carries an old `last_updated`.
2. **Every emitted HA event is persisted eagerly** in `ha_events_v3`, linked or
   not, before grouping. The candidate ring stays a bounded in-memory window
   for grouping and candidate generation; the publish path and P5 re-offer
   events as an idempotent batched safety net.
3. **HA-only groups get an interpretation record** through the same inference
   path (`on_ha_group` once at formation and once at close), with no
   fabricated estimates. A result with no device, group or unknown estimates
   updates neither the matrix nor the snapshot, so a known empty set cannot
   claim `unknown_w = 0`. The record exists for provenance; learning remains
   gated to CONFIRMED numeric results.
4. **Group revisions are written promptly with bounded cost.** A grown open
   group's new revision is coalesced (`persist_coalesce_s`, doubling up to
   `persist_max_interval_s`), flushed on a clock tick, on close and at
   shutdown.

**Consequences.** An HA-only toggle is visible in `ha_events_v3`, `event_groups`
and `event_inference_records` within seconds, truthfully statused DETECTED then
UNRESOLVED, with no invented wattage or zeroed residual. Startup no longer
floods the database with historical rows. Eager persistence costs one short
batched transaction per emitted event and removes the publish dependency that
lost evidence before. Existing DEC-17 wording stays in earlier ADR bodies as
the historical record; this ADR amends it.

---

## ADR-0048 — P2 reader state survives a restart; it is the only restart evidence when raw capture is off

**Status:** Accepted · 2026-12-22 · Related ADR-0042 (raw capture off by default), ADR-0033/DEC-37 (long work off the loop), HB §15

**Context.** ADR-0042 made `raw_capture_days: 0` the production default: the
engine no longer keeps a `ct_samples` copy of what HA's recorder already holds.
The restart path still assumed that copy existed. `_warm_start_readers()` seeded
P2 from `samples_repo.recent_readings()` and primed P3 with the number of rows it
found, so with raw capture off it found **zero** rows, primed nothing, and P3 sat
in its `sigma_warmup_samples` (64) gate. At HA's observed ~18 s CT cadence that is
~19 minutes in which no step can be detected, on every restart.

P2 already owned a checksummed snapshot (`ReaderStateStore.snapshot_state()` /
`restore_state()`) and `SamplesRepository.put_reader_state()` /
`get_reader_state()` had a home for it (`engine_state.reader_state_v1`), but the
runtime called neither. On the live install this was not theoretical: a
basement-light toggle at 14:00:28Z landed inside the blind window that followed a
restart.

**Decision.** P2's state is persisted and restored by the runtime (HB §15).

1. **Persist periodically, off the fast path.** The maintenance tick submits
   `_persist_reader_state` to the single background executor (ADR-0033/DEC-37);
   P2's own `should_persist()`/`mark_persisted()` 10-minute deadline gates the
   write, so a 60 s tick costs one attribute read when it is not due. The O(1)
   fast loop (`on_reading`) never writes.
2. **Persist on clean shutdown**, forced past the deadline and after every sample
   is ingested, so a restart resumes from the newest state rather than from up to
   10 minutes before it. It is one bounded write, like the structural memory on
   the line above it.
3. **Restore at start, per reader, after the disabled-sensor reconcile** and
   *before* the `ct_samples` warm start. Only readers that are still configured,
   enabled and not configured off are restored, and only when their newest
   observation is younger than `_RESTORE_WINDOW_S` (1 800 s — the same horizon
   the `ct_samples` warm start uses, for the same reason: a level from a longer
   outage would make the first live sample look like a step). A missing, corrupt,
   truncated or wrong-version blob is ignored and the reader warms up normally —
   never an error at startup.
4. **The σ warm-up count travels with the state.** `samples_seen` counts forward
   observations that advanced the reader's newest observation, never the bounded
   ring length and never a re-offered backfill, so restoring state and then
   re-offering the same `ct_samples` rows does not double count. It is what
   `ChangeDetector.prime()` is given.
5. **The blob stays tiny and bounded.** The ring is capped by age and count and
   no field is proportional to history, so the write is a few KB per reader no
   matter how long the engine has run (a 5 000-sample run adds < 1 KB).
6. **The restoring engine's own policy wins.** The snapshot no longer carries
   `config` (`_SNAPSHOT_VERSION` 2): a blob written by a differently configured
   engine cannot silently change the hold policy, σ floor, τ or ring bounds of
   the engine restoring it. An older blob is rejected cleanly.

**Consequences.** A restart resumes detection in seconds instead of ~19 minutes,
without turning raw capture on and without making `ct_samples` required
(ADR-0042 stands). One short transaction every 10 minutes plus one at shutdown
buys it. A blob older than 30 minutes — an outage long enough that the house may
have changed — is deliberately ignored, so the detector warms up honestly rather
than mis-measuring the first live sample against a stale level. No schema change:
the blob lives in the existing `engine_state` key/value table.

---

---

## ADR-0049 — Discovery apply is idempotent over its own prior auto placements

**Status:** Accepted · 2026-12-24 · Related ADR-0043 (dynamic topology), ADR-0045 (placement is display), HB §4.3 / §14

**Context.** `discover_placements(apply=true)` promoted a new mapping version
referencing only this run's `auto_placement` edges, but the old auto edges were
merely omitted from the new version's id list: their rows stayed in force
(`valid_until IS NULL`) while no active version referenced them. The mapping
edge writer used `INSERT OR REPLACE`, rewriting the canonical row in place so a
re-run could overwrite historical evidence. Discovery links were appended with
a fresh `valid_from` on every run because `add_entity_link` is keyed on
`(entity, target_kind, target_id, valid_from)`, which only deduplicates an exact
timestamp replay. Re-running on a real install therefore accumulated 13 orphan
in-force auto edges, 3 subjects with two in-force edges (one auto candidate
coexisting with the user-confirmed edge, two old/new auto pairs), and 12
duplicate open discovery `load_state` links — all rejected by the structural
validator, and the dual-edge state also means an operator repair is needed
after the fact.

**Decision.**

1. **Prior auto state is retired, never deleted or overwritten.** Auto edges
   that a later run removes or moves are retired via
   `VersionService.retire_auto_placement_mapping_edges` (`lifecycle='retired'`,
   `valid_until` clamped strictly past `valid_from`; no filter on non-auto rows);
   the unchanged apply is a true no-op under ADR-0051, and only a whole-state
   withdrawal retires every in-force auto edge. Discovery `load_state` links are
   reconciled through `EntitiesRepository.close_discovery_load_state_links`
   (clamped `valid_until`, keeping the newest matching link). Rows survive as
   history; active versions and their digests are appended never edited.
2. **A new auto edge is declared, not replaced.** New rows use
   `declare_mapping_edge_row` with a collision-free id: the canonical
   `me::<device>-><reader>` when free, otherwise the next free `-rN` suffix in
   that base's family (`-r2` after the base), matching the repair tool. The new
   version's ids are the kept non-auto ids of the active version plus the fresh
   auto ids, appended with `propose_mapping_ids` and promoted only when the
   state changed.
3. **User declarations win.** A subject that already has an in-force non-auto
   mapping edge is not given an auto edge; a non-auto edge is never retired by
   auto placement. Non-discovery (user/HA) links and discovery
   `power_measurement` links are never closed.
4. **All apply-return paths honour `apply=true` with the opt-in on.** An empty
   plan, no endpoints, no candidate entities/rows or a failed/empty history
   query withdraws the previous run's auto edges/links append-only. `apply=false`,
   omitted `apply`, or the stored opt-in off writes nothing and leaves prior
   auto state alone. If no version service is wired, link/device writes proceed
   and mapping writes are skipped.
5. **Startup heals databases written before this change.** Data-only migration
   `v033` retires orphan and duplicate in-force auto edges and closes older
   duplicate open discovery `load_state` links, leaving every pre-existing row
   count, active version, digest and historical version untouched. It logs the
   counts at INFO and is a no-op on a clean database.

**Consequences.** Applying the same discovery repeatedly converges: at most one
in-force mapping edge per subject, no orphan in-force auto edges, and no
duplicate open discovery links. User mappings, historical versions and
attachment history are preserved, and the validator holds on a dirty live copy
after startup migration. The cost is one extra append-only mapping version per
changing run (already the normal pattern), and an unchanged run is a no-op
(ADR-0051); healed rows are marked `retired` / closed rather than removed,
which the validator accepts as history.

**Verification.**

* `tests/unit/test_discovery_apply_idempotent.py` — repeated apply retires old
  auto edges and reuses discovery links, collision-free `-r2`/`-r3` suffixes
  without overwriting historical rows/digests, user mapping edge wins, stale
  discovery target closed append-only with power/user links untouched, same-clock
  link collision does not lose a new link, empty/early-return apply withdraws
  prior auto state, non-applying/disabled runs write nothing, absent version
  service is tolerated, and the retirement seam clamps at `valid_from + 1µs`.
* `tests/unit/test_migration_v033.py` — dirty live-shaped fixture heals to zero
  validator problems with row counts preserved, clean database is byte-identical,
  rerun is idempotent, missing tables no-op.


---

## ADR-0050 — Derived-table retention is indexed, lazy and lock-bounded per table

**Status:** Accepted · 2026-12-24 · Related DEC-30 (retention), DEC-37 / ADR-0033 (background budget and health latency), HB §12.3 / §15

**Context.** On a live 824 MB schema-32 database the 60 s `_prune_derived` job
wrapped all of `apply_derived_retention` in `with self.db._lock` and spent
21–33 s inside it. `_live_group_keys` read all 54 937 wide `event_groups` rows
(192 MB of blobs) and then rescanned that list for each live group (O(n²),
12.7–14.2 s); `_active_record_ids` scanned `event_inference_records` including
`result_json` (about 5.2 s); candidate timestamp queries walked unindexed
columns (`inference_snapshots.created_at`, `ha_events_v3.observed_at`,
`reader_residual_series.at`). `Database.ping()` takes the same writer lock, so
`GET /api/v1/health` blocked 24–40 s about once per minute, `/snapshot` timed
out at 30 s, and the HA websocket dropped on PONG timeout.

**Decision.**

1. **Schema migration v034 adds five indexes, DDL only.** Partial
   `idx_event_groups_live` on `group_id` with the live-group predicate and
   partial `idx_event_records_previous` on `previous_record_id` where not
   null, plus `idx_inference_snapshots_created(created_at, id)`,
   `idx_ha_events_v3_observed(observed_at, event_id)` and
   `idx_reader_residual_series_at(at, reader_id)`. All are `IF NOT EXISTS`,
   no row is read or rewritten, and the partial predicates are spelled
   verbatim in the retention SQL so SQLite can use them.
2. **The live-group set is one indexed `DISTINCT`.** `_live_group_keys`
   walks the partial index instead of loading every wide row; a legacy table
   without `closed_at` falls back to all group ids as before.
3. **Retention probes lazily before collecting provenance.** Each table first
   asks its indexed age column whether any row is past the horizon; when none
   is, it skips protection reads, snapshot payload decoding and write
   transaction. Only tables with aged rows build their protection set.
4. **Protection is applied in SQL before the chunk bound.** Live groups,
   active revision-chain records, snapshot-cited HA events/readers and the
   live snapshot id are excluded before `LIMIT`, so an old protected prefix
   cannot starve pruning. Finalized `event_groups` seek the two final statuses
   through `idx_event_groups_status(status, opened_at)` and merge the streams
   in age order; caller-side dedup handles one group with several revisions.
5. **The writer lock covers one table's transaction, not the whole pass.**
   `apply_derived_retention(..., lock=...)` acquires the optional lock per
   table, probes and gathers protection under it, then runs that table's
   deletes in its own `BEGIN IMMEDIATE`/`COMMIT`. `_prune_derived` passes
   `self.db._lock` instead of wrapping the call. `Database.ping()` remains a
   cheap `SELECT 1` with no integrity scan.

**Consequences.** A pass with nothing aged out is one indexed probe per table
with no write transaction and no snapshot decode. On an aged copy of the live
database the first pass took 0.3–1.1 s wall (worst single-table lock wait
0.35–0.7 s, dominated by one cold batch statement) and later passes under
0.3 s, against 21–33 s at baseline; `/health` and `/snapshot` stayed at
0.01–0.02 s in a 345-request real-engine run. Provenance semantics are
unchanged: the current snapshot, non-finalized/superseded groups, active
records and snapshot-cited evidence are still never pruned. No contract
change (contract 4.2.0, schema 34).

**Verification.**

* `tests/unit/test_derived_retention_stall.py` — indexed plans with no temp
  sort, partial-index live-group and active-record reads, old protected
  prefixes do not starve candidates, recent-only pass performs no protection
  scans or write transactions, each aged table commits its own transaction,
  and `Database.ping()` stays under 0.25 s behind `_prune_derived` on 2 000
  live groups × 8 revisions.
* `tests/unit/test_migration_v034.py` — v034 adds the five indexes once over
  a schema-32 database, leaves rows and pre-existing indexes intact, and is a
  no-op on a partial schema.
* Real-engine rehearsal on an 824 MB copy of a schema-32 live database:
  startup migrated to 34 in 5.7 s with a pre-migration backup, all five
  indexes were created, every pre-existing row count was preserved, and a
  second `apply_migrations` was a no-op.

---

## Shared-CT attribution honesty (contract 4.3.0, item 30)

Only a CONFIRMED mapping edge yields a CONFIRMED/DIRECT matrix cell or a device
watt value.  Candidate, provisional and conflicted mappings project as
PROVISIONAL with `None` power; retired/rejected mappings are hidden from the
observable pairs and the operator.  Inference publishes candidate-mapped lights
as UNKNOWN with `point_w=None` and `DeviceEstimate.unavailable_reason =
"shared_ct_mapping_unconfirmed"` (additive contract 4.3.0), never an invented
number or a zero unknown split; a confirmed mapping resolves watts and
confidence.  Matrix lifecycle changes refresh affected cells through
`MatrixUpdater`.  This extends HB §8.4/§18 (DEC-19) without changing topology,
mapping or model version independence.

---

## ADR-0051 — An unchanged discovery apply is a true no-op; auto-placement mapping is converged by diff

**Status:** Accepted · 2026-12-26 · Related ADR-0049 (idempotent apply), ADR-0044 (auto placement), HB §4.3 / §14 / §18

**Context.** ADR-0049 stopped orphan edges and duplicate links, but the apply
path still retired *every* in-force `auto_placement` edge and re-declared fresh
`-rN` rows on every `apply=true` run. An unchanged re-run therefore appended a
new mapping version, retired and recreated every auto edge (1 µs placeholder
intervals), logged another `system_events` row, and fired the promotion hooks
(reconciliation and self-heal). On a real install the 2026-12-25 04:27Z
light-off run showed the consequence: only 3 of 16 toggled lights had a link,
and each of those 3 remained bridged only by retired placeholder rows while
open links stayed behind; the other 13 were never linked because no individual
placement cleared the auto-place floor (solo history or grouping/shared-CT
ambiguity), which is an honest refusal and not something to paper over.

**Decision.**

1. **Diff desired vs current active auto state.** `_apply_auto_placement_mapping`
   snapshots the active version's in-force `auto_placement` rows by subject and
   compares them with `mapping_edges_for_plan`. An unchanged subject keeps the
   existing row in place (same id, original `valid_from`, evidence and
   lifecycle): no retire, no re-declare. A removed subject's auto row and a
   moved subject's old-`endpoint_id` auto row are retired append-only through
   `retire_auto_placement_mapping_edges(ids=...)`; only genuinely new or moved
   subjects are declared with a collision-free `-rN` id via
   `declare_mapping_edge_row` at `valid_from = at`. `ids=[]` retires nothing;
   non-auto, unknown or already-closed ids are ignored.
2. **Unchanged apply writes nothing.** When the diff has no retire, no new row,
   and the active version's ids equal the desired ids, apply returns `None`
   without proposing/promoting a mapping version, without writing
   `mapping_version_id`, without a `system_events` row and without firing
   promotion hooks, listeners or background jobs. `applied` stays `True` for
   the accepted plan so the UI still reports the buttons succeeded.
3. **Links are reconciled, not churned.** `_apply_discovery_link` returns
   whether it actually changed anything (inserted or closed a duplicate); a pure
   reuse returns `False`. After applying a non-empty plan, open discovery
   `load_state` links for entities outside the accepted fixture set are closed
   append-only (clamped `valid_until`), while non-discovery links and discovery
   `power_measurement` links are never touched. Every accepted fixture keeps an
   in-force discovery `load_state` link and an active CANDIDATE mapping edge
   that projects as a PROVISIONAL cell with `point_w=None`.
4. **User declarations win.** A subject with an in-force non-auto edge is never
   given an auto edge, a non-auto edge is never retired, and a user-declared
   edge survives later plan changes.
5. **The owner 04:27 fixture is locked to honest absence.** Discovery
   `plan_placements` refuses unplaceable fixtures with explicit reasons and
   never loosens thresholds or invents heuristics to reach a count. The
   recorded 3 linked lights stay the only linked toggled ones; the 13 unlinked
   lights need solo history or upstream grouping/shared-CT fixes
   (item 63/64) before discovery can place them. Tests pin the exact 3 linked
   names, the exact 13 absent ids, zero active edges on linked toggled
   devices, retired placeholder history, and the preserved untouched hallway
   user edge.

**Consequences.** Re-applying an unchanged discovery is free: no new mapping
version, no 1 µs retire/recreate churn, no coalesced events, and no background
work. A changed plan retires only what changed. The live install's remaining
honest gaps (13 unlinked lights, stale placeholder edges healed by v033) are
not hidden by the apply path.

**Verification.**

* `tests/unit/test_discovery_apply_idempotent.py` — repeated apply is a true
  no-op (no new version/edge/event/promotion/background job), selective
  retirement by `ids`, same plan twice at same/later clock, changed CT retires
  only the moved auto row, shrinking plan closes only the dropped discovery
  link (power and user links kept), user edge survives plan changes, collision
  suffixes `-r2`/`-r3` without rewriting history, and active candidate edges
  project PROVISIONAL with `point_w=None`.
* `tests/unit/test_grouping_owner_light_off_2026_12_25.py` — exact 3/13 owner
  fixture honesty.

---

## Negative consumer transitions publish UNKNOWN with a reason (item 181)

`RuntimeMixin._publishable` publishes a negative consumer transition (a clean
OFF step, `ΔP < 0`) as `UNKNOWN` with `point_w = None`, `method = none`,
non-negativity bounds, `identifiability = insufficient_evidence`, an empty
`ConfidenceVectorV3()` and
`unavailable_reason = "negative_transition_published_as_unknown"` instead of
`identifiable` with a 100% identifiability score and no reason.  The signed
delta stays in the event record, learning observation and history; generators
whose model predicts negative power keep their signed value; positive/zero
points, steady results and already-unknown estimates are unchanged.  Additive
use of the existing `DeviceEstimate.unavailable_reason` field (contract 4.3.0),
no schema or validator change (HB §8.1 sign rules, HB §18, DEC-19).

---

## Stored negative device estimates reinterpret as unknown on read (item 204, dev.38)

Rows written to `event_inference_records` before dev.37 can carry a negative
consumer device point (for example `-72.104 W`) marked
`estimated`/`identifiable` with a `posterior` bound of that same negative value.
The dev.37 publication fix (`RuntimeMixin._publishable`, item 181) only stops
*new* negative consumer points from being published; stored rows are immutable
and keep their signed delta for the runtime, learning and history. The read
surfaces that present a stored row as a *power* estimate now reinterpret a
negative device point as an honest unknown without rewriting the row:

* `GET /devices/{id}/records` (`device_records_from_v3`) and `GET /events/{id}`
  (`v3_event`, also used by `/export` records through the same repository view)
  rewrite only a stored negative numeric device `point_w` into
  `point_w = None`, `status = unknown`, `method = none`, `level = None`,
  `allocation_rule = None`, `bounds = {lower_w: 0.0, upper_w: null, basis:
  "non_negativity"}`, `identifiability = insufficient_evidence`, an empty
  confidence vector and `unavailable_reason = "negative_estimate"`. Positive
  and zero points, negative bounds around a positive point, the record
  lifecycle `status`/`record_status`/`result_status`, `event_group_id`,
  revision, group estimates and the signed reader residuals
  (`residual_w_by_reader`, `residual_components`, `reader_residual_series`) are
  left untouched. The flattened record aliases (`power_w`, `estimate`,
  `device_estimates`, `estimate_status`, `confidence_json`) follow the
  reinterpreted estimate, and `previous_power_w` skips the reinterpreted row.
* The raw `result_json` bytes, `records_for_group`, learning observations and
  `/export` (`inference_results` is empty on dev.38 installs; only signed
  `learning_observations` are exported) are unchanged.
* The pure helper lives in `engine/wattmosaic_engine/negative_records.py` and is
  shared by `storage/repositories/evidence.py` and `core/debug_api.py`. Additive
  use of the existing `DeviceEstimate.unavailable_reason` field (contract
  4.3.0); no schema, migration or validator change.
* The reason is distinct from `negative_transition_published_as_unknown`, which
  describes a live clean OFF transition (item 181). A generator's stored
  negative point cannot be told apart at the storage layer (no model registry
  there), so it is reinterpreted too; new generator estimates keep their signed
  value in `_publishable`.
* Panel: `deviceCard`, `deviceHero`, `deviceEvidenceCard`,
  `v3DeviceEstimateCard`, `v3HistoryCard` (plain Reason cell), the debug
  device-estimates table (plain Reason column) and Help explain
  `negative_estimate` in plain words and never print the raw code or a negative
  watt value.

**Verification.** `tests/unit/test_negative_records_reinterpretation_dev38.py`
(read-time reinterpretation on both surfaces, raw row bytes unchanged, aliases
and `previous_power_w`, positive/zero and negative-bounds cases, signed reader
residuals untouched) and `tests/unit/test_panel_dev38_negatives.py` (cards,
history, debug trace and Help wording).
