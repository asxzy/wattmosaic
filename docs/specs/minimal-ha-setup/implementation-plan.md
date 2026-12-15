# Implementation plan — Minimal HA setup

## Start here

Workspace: `/Users/asxzy/src/wattmosaic`

```bash
# 1. Confirm tree state and baseline
git status --short && git branch --show-current
python -m pytest -q                     # baseline must be green

# 2. Read the spec
cat docs/specs/minimal-ha-setup/README.md
```

Create a feature branch. Execute **Wave 1** first: the shared interface changes (config keys, reduced assignment shape, minimal topology merge) must land before the flow and entity rewrites that depend on them. Tests are interleaved per wave (§Testing).

Verification after each wave:

```bash
python -m pytest -q
```

A wave is not done until it passes. The HA integration is excluded from ruff (`pyproject.toml:44-47`), so lint gates do not cover these files; rely on the test suite plus a HA import smoke check where possible.

---

## Dependency DAG

```
W1a task-01 (const + flow_logic helpers)
   │
   └──► W1b task-02 (flow_logic: build_topology_update)   [same file, sequential]
            │
            ├──► W2 Config flow rewrite (steps, probe, finish, options removal, strings)
            │        │
            │        └──► W3 Coordinator & energy wiring (drop energy_entities/links reads)
            │
            └──► W4 Entity/device rewrite (match predicate, 4 entities, no synthetic device)
                     │
                     └──► W5 Tests (delete obsolete, add new) — interleaved with W2..W4
                              │
                              └──► W6 Docs & final verification
```

Hard constraints:
- **Within W1, task-01 → task-02 are sequential** (both own `flow_logic.py`; task-02 depends on task-01's reduced assignment shape). The two can be merged as a single build unit.
- **W1 before W2/W4.** The reduced assignment shape and minimal merge are contracts the flow and coordinator rely on.
- **W2 before W3.** Removing the energy/link config writes must precede removing their coordinator readers, or the transition has dangling inputs.
- **W4 depends on W3's match predicate source** (coordinator must expose device configurations/metadata).
- Reconcile with `retire-dedicated-ct-concept`: whichever spec lands second must not reintroduce the role dropdown or `dedicated_device` handling removed here.

---

## Wave 1 — Interfaces and config keys

| Task | Objective | Files owned |
| --- | --- | --- |
| task-01 | Stop writing removed config keys; reduce `ct_assignments` to `{parent_ct_id, enabled}`; preserve `metadata` in `normalise_channels`; reduce `assignment_defaults`/`normalise_assignment`/`validate_assignments`; add unambiguous-parent inference helper | `custom_components/wattmosaic/const.py`, `flow_logic.py` |
| task-02 | Rewrite `build_topology_update` to merge only `parent_ct_id`+`enabled` into the engine topology, validate cycles/containers, no field resets | `flow_logic.py` |

Exit criteria: `normalise_channels` keeps `metadata`; a nesting proposal yields a parent default; `build_topology_update` leaves all non-parent channel fields byte-identical to the input topology; cycle detected → validation error.

---

## Wave 2 — Config flow rewrite

| Task | Objective | Files owned |
| --- | --- | --- |
| task-03 | Replace setup `settings`+`channels`+`confirm` with a single `cts` step (parent dropdown + enabled), probe/infer defaults, silent finish (PUT + confirm, 5-key entry); keep `user`, `hassio`, `hassio_confirm`, `reconfigure` | `custom_components/wattmosaic/config_flow.py` |
| task-04 | Remove the entire options flow (`async_get_options_flow`, `WattMosaicOptionsFlow`) and its constants; update `strings.json` + `translations/*.json` step keys (remove settings/channels/confirm/options; add `cts` + `data.parent_ct_id` label; drop `{channel_count}` from hassio_confirm) | `config_flow.py`, `strings.json`, `translations/*.json`, `const.py` |

Exit criteria: only `user`/`hassio_confirm`/`cts`/`reconfigure` step ids remain; no `settings`/`confirm`/`device_config*` steps or strings; finish writes exactly the five keys; zero-CT setup completes.

---

## Wave 3 — Coordinator & energy wiring

| Task | Objective | Files owned |
| --- | --- | --- |
| task-05 | Remove `CONF_ENERGY_ENTITIES`, `CONF_DEVICE_LINKS` reads; expose device configurations/metadata needed by the match predicate; keep threshold defaults; keep topology replay using the reduced assignment shape | `custom_components/wattmosaic/coordinator.py`, `entity_values.py` |

Exit criteria: with a fresh 5-key entry the coordinator uses `DEFAULT_*` thresholds, energy defaults to enabled (toggle reader gone), replay still PUTs/confirms topology from the reduced assignments, and device configuration payloads are available for matching.

---

## Wave 4 — Entity/device rewrite

| Task | Objective | Files owned |
| --- | --- | --- |
| task-06 | Implement match predicate; create only power/energy/running/source on matched real HA devices; remove synthetic per-device device creation; drop the 7 trimmed per-device sensors and energy gating; attach to real device via existing binding path | `custom_components/wattmosaic/sensor.py`, `binary_sensor.py`, `entity_defs.py`, `button.py` (confirm button availability no longer gated by ct_assignments if entry always has it — verify) |

Exit criteria: no `(DOMAIN, f"{entry_id}_{device_id}")` / model `Inferred load` device on setup; a matched device gets exactly 4 per-device entities on its real device; an unmatched device gets none; global/hub entities unchanged; energy sensor always present for matched devices.

---

## Wave 5 — Tests (interleaved)

| Task | Objective | Files owned |
| --- | --- | --- |
| task-07 | Delete obsolete tests; rewrite step-set/config-key assertions; add CT-step, parent-inference, minimal-merge, match-predicate, 4-entity/no-synthetic-device tests | `tests/unit/test_config_flow_logic.py`, `tests/integration/test_ha_integration.py`, `tests/integration/test_device_link.py` (delete), `tests/unit/test_migrations.py`, `tests/integration/test_integration_static.py`, `tests/integration/test_topology_push.py`, `tests/integration/test_learning_status.py`, `tests/integration/test_config_steps_have_strings` (in test_ha_integration.py) |

Exit criteria (details in task-07): `python -m pytest -q` green; no test references removed step ids/keys; new tests pin the 5-key entry, 2-field CT form, no-synthetic-device rule and match predicate.

Deletion list:
- `tests/unit/test_config_flow_logic.py` — replace content with pure-logic tests for the new reduced helpers (keep filename, rewrite fully).
- `tests/integration/test_device_link.py` — delete file (every class tests the removed per-device branch / `monitored_by_ct_ids` form path).

Heavy rewrites in `tests/integration/test_ha_integration.py`: `TestEnergyEntityChoice`, `TestStoredEnergyChoice`, `TestEnergyWiring`, `TestMergeEnergyChoice`, `TestSettingsValidation`, `test_config_steps_have_strings`, `TestOptionsFlowRegistration`, `TestRetiredAssignmentVocabulary`, `TestAutoPlacementOptIn`, `TestPlacementRequestParameters`. Keep: `test_ha_energy_availability.py`, `test_entity_id_stability.py`, `TestEntityDefinitions` (trim to 4 per-device keys), `TestChannelNormalisation`/`TestAssignmentValidation`/`TestTopologyUpdate` (rewrite for reduced shape + metadata preservation).

---

## Wave 6 — Docs & final verification

| Task | Objective | Files owned |
| --- | --- | --- |
| (part of task-07) | Update product docs that describe the removed wizard: `docs/integration.md` §2, `docs/configuration.md`, `docs/user_guide.md`, `docs/installation.md`, `docs/troubleshooting.md`, `docs/electrical_model.md`; keep spec set as source of truth | those docs |

Exit criteria: no product doc instructs users to visit `settings`/`device_config`/confirmation or mention the per-device energy toggle; `python -m pytest -q` green; `python tools/dev/verify.py` green (note: `tools/dev/verify.py` status gate applies only to `docs/specs/load-disaggregation`, not this folder).

---

## Testing strategy

- **Style:** `homeassistant` is not installed, so flow/entity tests are source-text or pure-helper style (`tests/integration/test_integration_static.py:1-18`). No live flow harness.
- **Test first within each wave:** add the assertion for the new contract, then change code until green.
- **Coverage:**
  - Pure logic: reduced `normalise_assignment`, parent inference from proposals, `build_topology_update` field preservation + cycle validation.
  - Source shape: surviving step ids and translation keys; absence of removed steps/keys; no synthetic device identifier; only 4 per-device entity definitions emitted.
  - Config-entry shape: exactly five keys on fresh setup.
  - Match predicate: mocked `coordinator.data.results` + entity registry → matched/unmatched outcomes.
  - Energy: energy entity exists for matched device, 3-state pass-through unchanged.
- Full suite: `python -m pytest -q`.

## Critical path & risk

Critical path: W1 → W2 → W3 → W4 → W6, with W5 interleaved.

Risk areas:
1. **Field-reset regression in `build_topology_update`** (W1) — highest risk; a naive merge wipes discovery-derived CT data. Test with a topology whose fields differ from defaults.
2. **Match predicate correctness** (W4) — resolving state entities to real HA devices must not match synthetic devices or mis-place entities.
3. **`normalise_channels` metadata fix** (W1) — required for inference to work; without it the parent default is always empty (existing live bug).
4. **Spec overlap** — apply alongside `retire-dedicated-ct-concept` without conflict.
5. **No options flow** (D5) — verify no in-repo consumer; external automations may break (accepted).
