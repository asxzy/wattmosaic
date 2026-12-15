# task-04 — Remove options flow and update translations

**Wave:** 2 · **Depends on:** task-03 · **Owner:** build agent

## Objective
Delete the options flow (all its steps edit removed configuration) and update translation keys to the minimal step set.

## Context
Options flow (`config_flow.py:922-1370`) edits polling, CT roles, the per-device editor, energy toggle, device links and auto-placement — all removed. Decision D5 removes it entirely; `reconfigure` remains the connection-edit path.

## Scope
In scope: options-flow class/factory, options constants, strings/translations. Out of scope: config flow setup steps (task-03), coordinator (task-05).

## Files owned
- `custom_components/wattmosaic/config_flow.py` (options class + `async_get_options_flow`)
- `custom_components/wattmosaic/const.py` (options-only constants if now unused)
- `custom_components/wattmosaic/flow_logic.py` (only dead auto-placement helpers: `auto_placement_enabled`, `placement_request_parameters`, and their `CONF_AUTO_PLACEMENT` import)
- `custom_components/wattmosaic/__init__.py` (only `_placement_parameters` and the `apply` injection at `:354-370,421-424`)
- `custom_components/wattmosaic/strings.json`, `custom_components/wattmosaic/translations/*.json`

Note: task-01 also edits `flow_logic.py`, but only the CT/assignment helpers — no overlap with task-04's auto-placement helper deletions. Merge task-01 before task-04 (Wave 1 → Wave 2).

## Steps
1. Delete `WattMosaicOptionsFlow` and the `async_get_options_flow` staticmethod (or leave a stub only if HA requires it for `reconfigure` — verify; `reconfigure` belongs to `ConfigFlow`, not options).
2. Remove options-only helpers/schemas (`_options_schema`, `_device_config_schema`, `_device_options` if unused, energy/link helpers) from `config_flow.py` and imports in `flow_logic.py` that become dead. Also delete the now-dead App-gating code per decision D6: `CONF_AUTO_PLACEMENT`, `auto_placement_enabled`, `placement_request_parameters` (`flow_logic.py`) and `_placement_parameters` (`__init__.py:354-370`), and remove the `apply` injection from the `discover_placements` service path (`__init__.py:421-424`). The App owns placement; HA does not gate it.
3. `strings.json` + all `translations/*.json`:
   - remove `config.step.settings`, `config.step.channels`, `config.step.confirm`;
   - remove all `options.step.*` (init, device_config, device_config_details, channels, confirm) and the `options` section if empty;
   - add `config.step.cts` with `title`, `description`, `data.parent_ct_id` and `data.enabled` labels;
   - drop `{channel_count}` placeholder from `hassio_confirm` (new step never renders it);
   - remove error keys no longer produced (`invalid_mapping`, `device_required`, `engine_rejected`) if unreferenced; keep engine error keys, `invalid_url`, `invalid_token`, `already_configured`.
4. Keep `config.step.user`, `hassio_confirm`, `reconfigure` intact.

## Tests
- `tests/integration/test_ha_integration.py`: `test_config_steps_have_strings` updated to `{user, hassio_confirm, cts, reconfigure}`; `TestOptionsFlowRegistration` rewritten to assert options flow is gone (or `supports_options` false); `test_config_flow_error_keys_are_translated` updated.
- `tests/integration/test_integration_static.py`: step/key expectations updated.

## Acceptance criteria
- No `options.step.*` keys in any strings/translations file.
- Only user/hassio_confirm/cts/reconfigure config steps exist.
- Every error key produced by the flow has a translation.
- Tests green.
