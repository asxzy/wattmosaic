# task-03 — Rewrite config flow: connection + CT step + silent finish

**Wave:** 2 · **Depends on:** task-01, task-02 · **Owner:** build agent

## Objective
Replace the four-step setup wizard with connection → CT step → silent finish, writing exactly five config keys.

## Context
`config_flow.py` currently has `user`, `hassio`, `hassio_confirm`, `settings`, `channels` (one per CT, 9 fields), `confirm`, `reconfigure`, plus the options flow (task-04 removes options). The shared `_AssignmentWizard` drives `channels`/`confirm` for both flows; after options removal it is only used by setup.

## Scope
In scope: config-flow steps, probe/default wiring, finish. Out of scope: options-flow deletion and strings (task-04), coordinator (task-05), entities (task-06).

## Files owned
- `custom_components/wattmosaic/config_flow.py` (setup flow + shared wizard; do not touch options-flow lines except as needed to keep imports valid until task-04)

## Steps
1. Remove `_AssignmentWizard` usage of the 9-field `channels` form; replace with a `cts` step rendering one dialog per CT with only `parent_ct_id` (dropdown of non-descendant channels, default from `inferred_parent`) and `enabled` (default True). Reuse `assignment_defaults` from task-01.
2. Keep `async_step_user` and `hassio`/`hassio_confirm`. In the probe, keep tolerant `topology()`, `devices()`, `nesting_candidates()` and apply nesting metadata to a topology copy (fix: ensure `normalise_channels` preserves it — task-01). Drop `channel_count` from hassio_confirm placeholders (strings in task-04).
3. Remove the `settings` step entirely. After a successful probe go straight to `cts`; if no CTs, finish immediately with empty declaration.
4. Remove the `confirm` step. Implement `_wizard_finish` to:
   - call `build_topology_update(topology, assignments, confirmed=True, notes=[...])`;
   - `client.put_topology(updated)`;
   - `client.post topology confirm` (existing `confirm_topology(updated.get("version"))`);
   - store exactly `base_url`, `api_token`, `ct_assignments`, `topology_confirmed=True`, `topology_version=<version>` in `entry.data`.
   Handle engine errors via `describe_engine_error` into form errors.
5. Keep `reconfigure` unchanged (URL/token only).
6. Keep `async_get_options_flow` until task-04 removes it (or remove now if task-04 is merged together).

## Tests
- `tests/integration/test_ha_integration.py`: step-set source-shape (`cts` present; `settings`/`channels`/`confirm` absent from setup); finish writes exactly five keys; zero-CT skip; hassio path; parent dropdown excludes descendants.
- `tests/integration/test_topology_push.py`: replay uses the reduced assignment shape (coordinator task-05).
- `tests/integration/test_confirm_topology_e2e.py`: finish path performs PUT then confirm.

## Acceptance criteria
- New setup shows connection then CT forms only (or zero-CT immediate finish).
- CT form exposes only parent + enabled.
- Finish writes exactly five keys and confirms topology silently.
- `python -m pytest -q` green.
