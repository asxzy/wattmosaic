# task-07 — Tests and documentation cleanup

**Wave:** 5 (interleaved with Waves 2–4; docs in Wave 6) · **Depends on:** task-03, task-04, task-05, task-06 · **Owner:** build agent

## Objective
Remove tests/docs for the deleted configuration surface and add coverage for the minimal flow, parent inference, minimal topology merge, match predicate and trimmed entity set.

## Context
Tests are source-text or pure-helper style (HA not installed). Several whole test modules exclusively cover the removed per-device config branch. Product docs describe the old four-step wizard and energy toggle.

## Scope
In scope: test deletions/rewrites/additions; product doc updates. Out of scope: engine tests, the spec set itself (source of truth).

## Files owned
- `tests/unit/test_config_flow_logic.py` (full rewrite)
- `tests/integration/test_device_link.py` (delete)
- `tests/integration/test_ha_integration.py` (targeted rewrites)
- `tests/unit/test_migrations.py`, `tests/integration/test_integration_static.py`, `tests/integration/test_topology_push.py`, `tests/integration/test_learning_status.py`, `tests/integration/test_confirm_topology_e2e.py`, `tests/integration/test_hub_device_link.py`
- Product docs: `docs/integration.md`, `docs/configuration.md`, `docs/user_guide.md`, `docs/installation.md`, `docs/troubleshooting.md`, `docs/electrical_model.md`

## Steps
1. Rewrite `tests/unit/test_config_flow_logic.py` for the reduced helpers (task-01/02): metadata preservation, parent inference, two-field assignment, topology field preservation + cycle validation.
2. Delete `tests/integration/test_device_link.py` entirely.
3. In `tests/integration/test_ha_integration.py`:
   - Rewrite/remove `TestEnergyEntityChoice`, `TestStoredEnergyChoice`, `TestEnergyWiring`, `TestMergeEnergyChoice`, `TestSettingsValidation`, `TestAutoPlacementOptIn`, `TestPlacementRequestParameters`, `TestOptionsFlowRegistration`, `TestRetiredAssignmentVocabulary`.
   - Update `test_config_steps_have_strings` and `test_config_flow_error_keys_are_translated`.
   - Rewrite `TestChannelNormalisation` (metadata preservation), `TestAssignmentValidation` (parent/cycle only), `TestTopologyUpdate` (field preservation), `TestEntityDefinitions` (3 per-device sensor keys + 1 binary).
4. Add source-shape tests: surviving step ids only; five config keys only; no synthetic device identifier; four per-device entities; match predicate outcomes.
5. Update `tests/integration/test_integration_static.py` step expectations; `test_learning_status.py` (no energy key); `test_migrations.py` (no new migration expected; legacy extras tolerated); `test_topology_push.py` (reduced assignments); `test_confirm_topology_e2e.py` (silent finish); `test_hub_device_link.py` (hub still wired).
6. Docs: remove sections describing the four-step wizard, polling settings, per-device editor, Confirm screen, device→CT mapping form and per-device energy toggle; describe connection + CT-only setup, automatic confirmation, App-matched device entities and always-on energy. Keep engine-total energy wording (`docs/integration.md:276-301`).

## Tests
- Full suite: `python -m pytest -q`.
- Optional full gate: `python tools/dev/verify.py` (its spec-status gate covers only `docs/specs/load-disaggregation`, not this folder).

## Acceptance criteria
- No test or product doc references removed step ids (`settings`, `channels`, `confirm`, `device_config`, `device_config_details`) or the energy toggle as a user option.
- New tests pin: five-key entry, two-field CT form, inferred parent, no synthetic device, 4-entity matched set, unmatched → none.
- `python -m pytest -q` green; `python tools/dev/verify.py` green.
