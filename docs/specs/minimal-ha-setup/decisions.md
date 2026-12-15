# Decisions — Minimal HA setup

ADR-style log. Supersedes prior HA-flow behaviour where noted; does not supersede the engine retirement spec.

## D1 — Setup = connection + CTs only

**Decision.** Remove `settings`, the rich `channels` form and `confirm` from setup; keep only connection and a CT step.

**Why.** User's explicit direction: "we only need to add the CT. Potentially with parent/child info. All other info and the energy sensor should be handled automatically." Polling thresholds already have defaults; role/phase/polarity/pair/alias/multiplier are discovery-derived by the engine; confirmation can be automatic.

**Consequence.** Nine CT fields reduce to two; write path shrinks to five config keys.

## D2 — No migration; break and re-add

**Decision.** Do not add `async_migrate_entry` logic for the removed keys. Users remove and re-add the integration.

**Why.** User chose "Break and re-add." Avoids a fragile migration of energy/link/settings fields that are being deleted anyway.

**Consequence.** Legacy entries with extra keys are tolerated by the coordinator's default fallbacks, but a fresh re-add must not carry them forward. `entity_migration.py` (entity-id renames) is unrelated and stays.

## D3 — Parent/child: user provides, else inferred from engine proposals

**Decision.** Keep an optional parent selector on each CT. When the user leaves it blank, default it to the engine's unambiguous nesting proposal. Ambiguous/absent proposals leave it unset.

**Why.** User: "User provide CT, optionally parent/child relationship. If not provided, CT relationship should be inferred." The engine never invents wiring (`contracts.py:1544-1548`) but does publish proposals; using unambiguous proposals honours that boundary while removing manual work. This also fixes the live defect where `normalise_channels` dropped `metadata`, making suggestions always empty.

**Tension.** Strictly, writing a proposed parent is a write the engine itself declines to make. Mitigation: proposals are suggestions with evidence, never guesses; ambiguous ones are skipped; the user sees and can override the prefill. Accepted.

## D4 — Devices: attach trimmed set to App-matched real devices; drop the rest

**Decision.** Remove synthetic "Inferred load" devices. Create power/energy/running/source only on real HA devices resolved from a matched device's state entity. Unmatched devices get no per-device entities.

**Why.** User: "Attach to matched devices, trim set" and "Drop entirely" for unmatched. Addresses both halves of the "many devices" pain: no synthetic devices, and no entities for devices the App never matched.

**Consequence.** A device that has inference results but no resolvable state entity is invisible at device level (still represented in global sensors). No fallback synthetic device.

## D5 — Remove the options flow; use `reconfigure` for connection edits

**Decision.** Delete the options flow (all `options.step.*`) since every option it edited is removed (polling, CT roles, device editor, energy toggle, links, auto-placement). Keep `async_step_reconfigure` (URL/token) on the config flow, which is HA's standard mechanism.

**Why.** An options screen with nothing to configure is misleading; the prior options flow is also the source of the dead `configure_device` checkbox and the per-device form. `reconfigure` preserves the ability to fix a URL/token without re-adding.

**Tension.** Removing `async_get_options_flow` changes `supports_options` to false; any external automation calling `options/flow` would break. Accepted — no in-repo consumer; the prior spec's `TestOptionsFlowRegistration` must be rewritten, not preserved. If the maintainer prefers keeping an options entry point, the fallback is a single no-op/redirect-to-reconfigure screen, but that is not this decision.

## D6 — The App owns device matching automatically

**Decision.** The HA integration does not trigger or gate `discover_placements`. The App/add-on runs placement on its own; the removed HA `auto_placement` checkbox and its `apply` plumbing (`__init__.py:354-370`, `flow_logic.py:259-277`) are deleted with the options flow.

**Why.** User: "App owns it automatically." The App has its own `auto_placement` config option (`addon/config.yaml`), so the HA-side gate was redundant. Keeping it would contradict "all other info handled automatically."

**Tension / prerequisite.** Today `auto_placement_enabled` fails closed (absent key ⇒ `apply=false`, `flow_logic.py:248-256`) and the old HA service call injected that flag. With the checkbox gone, matching depends on the **App-side** option being enabled. If it is off, no devices are matched and (per D4) no per-device entities appear. This is an App configuration responsibility, documented in README; the integration cannot enable it.

**Consequence.** Remove `CONF_AUTO_PLACEMENT`, `auto_placement_enabled`, `placement_request_parameters` and `_placement_parameters` as dead code; the `discover_placements` service can still be forwarded for analysis but no longer injects an `apply` decision.

## D7 — Automatic confirmation, keep recovery button

**Decision.** Write `PUT /topology` then `POST /topology/confirm` in the finish step; store `topology_confirmed=True` + version. Keep the confirm-topology button/service.

**Why.** Engine needs `TopologyStatus.CONFIRMED` for authoritative nested totals and learning (`contracts.py:1544-1548`, `main.py:1805-1821`); asking the user to tick a box adds no information. The button remains for engine DB resets.

## D8 — Energy always on, pass-through

**Decision.** No `create_energy_sensor` toggle; always create the kWh sensor for matched devices. Keep engine-total pass-through behaviour.

**Why.** User: "remove per-device energy toggle. integration auto creates kWh sensors for the device that been discovered and matched by the App." Engine already computes lifetime kWh (`integration.py:408-441`).

## D9 — Engine-side device configuration out of scope

**Decision.** Do not remove `set_device_configuration` or `DeviceConfiguration` from the engine; only remove the HA form that sent it.

**Why.** The App/engine may still need per-device configuration internally; user's complaint targets the HA setup complexity, not the engine's model. The engine API contract is unchanged.

## Open questions (deferred, not blocking)

- **Entity removal:** should entities be removed when a device stops matching or on entry unload? Today there is no removal path. Out of scope for this change; revisit separately.
- **`/devices` payload:** `configured_by` is not exposed, so match relies on state-entity resolution. If the App later exposes a first-class "matched" flag, prefer it.
- **Options fallback:** if HA users rely on an options entry point, reconsider D5 with a redirect screen.
