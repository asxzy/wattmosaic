# Minimal HA setup — connection + CTs only

**Status:** Draft · 2026-11-17 · Awaiting user approval
**Workspace:** `/Users/asxzy/src/wattmosaic`

## What this is

The Home Assistant integration setup is currently a four-step wizard (connection → polling thresholds → one nine-field dialog per CT → confirmation), plus an options flow with a large per-device configuration form and a per-device energy-sensor toggle. The user's complaint: **we only need to add the CT (optionally with parent/child); everything else should be automatic.**

This spec replaces that with a minimal setup:

1. **Connection** — engine URL + token, or one-click Supervisor/App discovery.
2. **CTs** — the CTs the user provides/keeps, each with an optional parent. No role, phase, polarity, pairing, alias, multiplier or per-CT device dropdown. Missing parents are inferred from the engine's nesting proposals.
3. **Done** — the topology is written and confirmed silently; no confirmation checkbox.

At runtime the integration stops creating a synthetic "Inferred load" device per engine device and stops offering per-device configuration. It creates a **trimmed set of four entities** (power, energy, running, source) **only for devices matched by the App**, attached to the real Home Assistant device the App linked via its state entity. Unmatched devices get no per-device entities. The kWh sensor is always created for a matched device — the engine already publishes the lifetime total, HA just publishes it.

## Why

- The current wizard asks 9 questions × N CTs plus a ~17-field per-device form — far more than a user should need to start monitoring.
- The integration creates 1 hub + 1 synthetic device per engine device with ~11 entities each (a live install showed ~276 of 322 sensors offline), even for devices the App never matched.
- Parent/child wiring is the one piece of CT information the engine cannot derive on its own (`contracts.py:1544-1548`), so it is the only CT detail worth asking about.

## Non-goals

- Changing the engine's discovery, inference, learning or the App UI. The App owns device discovery/matching; the engine owns inference and energy.
- Engine-side per-device configuration (`set_device_configuration`, `DeviceConfiguration`) — that command and the engine API remain; only the **HA per-device form** is removed.
- Migrating existing config entries. Users remove and re-add the integration. Legacy keys are tolerated but no longer written.

## App-side prerequisite (out of scope, but required)

Device matching is owned entirely by the App: the add-on runs `discover_placements` on its own. The HA integration does **not** trigger or gate it. For matched devices to appear, the App's own `auto_placement` option must be enabled (`addon/config.yaml`); that is an App setting, not part of this HA setup. The removed HA `auto_placement` checkbox was the old HA-side gate and is deliberately dropped.

## Relationship to other specs

`docs/specs/retire-dedicated-ct-concept/` retires the `dedicated_device` CT role in the engine and touches the same HA options-flow role dropdown. That workstream is independent but shares `config_flow.py`, `flow_logic.py`, `const.py` and the strings files. The build agent must apply both without reintroducing `dedicated_device` in the simplified flow (the role dropdown is removed entirely here).

## How to start

Read in this order, then execute `implementation-plan.md`:

1. `design.md` — functional behaviour and acceptance criteria
2. `architecture.md` — components, data flow, what is deleted
3. `interfaces.md` — config-entry shape, CT step contract, match predicate, entity set
4. `decisions.md` — ADRs, including the CT-source and inference tensions
5. `implementation-plan.md` — DAG, waves, file ownership, testing
6. `tasks/task-01.md` … `task-07.md` — one file per task

## Acceptance at a glance

- Setup is 2 user-facing steps after discovery: connection + CTs. No `settings`, `confirm`, `device_config` or `device_config_details` steps remain.
- A fresh setup writes only these config keys: `base_url`, `api_token`, `ct_assignments` (with parent + enabled only), `topology_confirmed`, `topology_version`.
- No synthetic "Inferred load" devices are created. Per-device entities exist only for App-matched, resolvable devices, and only four: `power`, `energy`, `running`, `source`.
- An unmatched device produces zero per-device entities; a matched device always gets an `energy` sensor with no toggle.
- `python -m pytest -q` passes after deleting obsolete tests and adding the new flow/match/entity tests.
