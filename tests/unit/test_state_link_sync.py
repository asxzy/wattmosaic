"""State-link sync regression tests (DEC-08, pure Python, no Home Assistant).

The integration resolves ``CONF_DEVICE_LINKS`` from the HA entity registry and
posts the resulting explicit entity ids as ``POST /entity-links`` bodies with a
valid ``HaEntityRole`` value (``load_state``).  These tests cover the pure
pieces: the body builder's default role, the signature/throttle rule, and the
changed-only sync loop against a recording client.  Coordinator/__init__ wiring
is checked statically because those modules import Home Assistant, which is not
installed in the test environment.
"""

from __future__ import annotations

import ast
import asyncio
import importlib
import importlib.util
import sys
import types
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

PACKAGE_DIR = Path(__file__).resolve().parents[2] / "custom_components" / "wattmosaic"
PACKAGE_NAME = "wm_state_link_sync_under_test"


def _load_package() -> types.ModuleType:
    if PACKAGE_NAME in sys.modules:
        return sys.modules[PACKAGE_NAME]
    spec = importlib.util.spec_from_file_location(
        PACKAGE_NAME,
        PACKAGE_DIR / "__init__.py",
        submodule_search_locations=[str(PACKAGE_DIR)],
    )
    assert spec is not None
    module = importlib.util.module_from_spec(spec)
    # Deliberately do NOT exec the spec: that would import homeassistant.
    module.__path__ = [str(PACKAGE_DIR)]  # type: ignore[attr-defined]
    sys.modules[PACKAGE_NAME] = module
    return module


_load_package()

sl = importlib.import_module(f"{PACKAGE_NAME}.state_links")
flow = importlib.import_module(f"{PACKAGE_NAME}.flow_logic")
api = importlib.import_module(f"{PACKAGE_NAME}.api_client")
const = importlib.import_module(f"{PACKAGE_NAME}.const")


class _RecordingEngineClient:
    """Fake engine client recording every ``post_entity_link`` body."""

    def __init__(
        self,
        *,
        fail: Exception | None = None,
        fail_after: int | None = None,
    ) -> None:
        self.calls: list[dict[str, Any]] = []
        self._fail = fail
        self._fail_after = fail_after

    async def post_entity_link(self, body: dict[str, Any]) -> dict[str, Any]:
        if self._fail is not None and (
            self._fail_after is None or len(self.calls) >= self._fail_after
        ):
            raise self._fail
        self.calls.append(dict(body))
        return {"ok": True}


def _resolution(
    state_entities: dict[str, tuple[str, ...]],
) -> Any:
    return sl.LinkResolution(state_entities=state_entities)


def _run_sync(
    client: Any,
    resolution: Any,
    *,
    last_signature: str | None = None,
    force: bool = False,
) -> Any:
    return asyncio.run(
        sl.async_sync_state_links(
            client, resolution, last_signature=last_signature, force=force
        )
    )


# --------------------------------------------------------------------------- #
# Default role and body shape
# --------------------------------------------------------------------------- #


def test_default_role_is_valid_load_state() -> None:
    assert sl.DEFAULT_STATE_LINK_ROLE == "load_state"
    assert sl.DEFAULT_STATE_LINK_ROLE in sl.HA_ENTITY_ROLES
    assert "state" not in sl.HA_ENTITY_ROLES
    resolution = _resolution({"dev_kettle": ("switch.kettle",)})
    body = sl.build_ha_entity_link_bodies(resolution)[0]
    assert body["role"] == "load_state"


def test_role_is_overridable_with_another_valid_role() -> None:
    resolution = _resolution({"dev_kettle": ("switch.kettle",)})
    body = sl.build_ha_entity_link_bodies(resolution, role="mode_only")[0]
    assert body["role"] == "mode_only"


def test_invalid_role_is_refused() -> None:
    resolution = _resolution({"dev_kettle": ("switch.kettle",)})
    try:
        sl.build_ha_entity_link_bodies(resolution, role="state")
    except ValueError:
        pass
    else:  # pragma: no cover - must raise
        raise AssertionError("invalid role must be refused")


# --------------------------------------------------------------------------- #
# Throttle rule
# --------------------------------------------------------------------------- #


def test_sync_due_when_never_synced() -> None:
    now = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
    assert sl.state_link_sync_due(None, now) is True


def test_sync_throttled_within_the_hour() -> None:
    now = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
    assert sl.state_link_sync_due(now - timedelta(minutes=59), now) is False
    assert sl.state_link_sync_due(now - timedelta(seconds=1), now) is False


def test_sync_due_after_the_hour() -> None:
    now = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
    assert sl.state_link_sync_due(now - timedelta(hours=1), now) is True
    assert sl.state_link_sync_due(now - timedelta(hours=2), now) is True


def test_force_bypasses_the_throttle() -> None:
    now = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
    assert sl.state_link_sync_due(now, now, force=True) is True


def test_clock_going_backwards_is_not_due() -> None:
    now = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
    future_last = now + timedelta(minutes=5)
    assert sl.state_link_sync_due(future_last, now) is False


# --------------------------------------------------------------------------- #
# Changed-only sync loop
# --------------------------------------------------------------------------- #


def test_first_sync_posts_every_resolved_link_with_valid_role() -> None:
    client = _RecordingEngineClient()
    resolution = _resolution(
        {"dev_kettle": ("switch.kettle", "binary_sensor.kettle_on"), "dev_tub": ("switch.tub",)}
    )
    outcome = _run_sync(client, resolution)
    assert outcome.error is None
    assert outcome.posted == 3
    assert len(client.calls) == 3
    assert all(call["role"] == "load_state" for call in client.calls)
    assert all(call["declared_by"] == "user" for call in client.calls)
    assert all(call["target_kind"] == "device" for call in client.calls)
    assert {call["target_id"] for call in client.calls} == {"dev_kettle", "dev_tub"}
    assert outcome.signature == sl.state_link_signature(resolution)


def test_unchanged_resolution_sends_nothing() -> None:
    client = _RecordingEngineClient()
    resolution = _resolution({"dev_kettle": ("switch.kettle",)})
    first = _run_sync(client, resolution)
    assert first.posted == 1
    second = _run_sync(client, resolution, last_signature=first.signature)
    assert second.posted == 0
    assert second.unchanged is True
    assert len(client.calls) == 1


def test_signature_is_order_independent() -> None:
    a = _resolution({"b": ("switch.b", "switch.a"), "a": ("switch.c",)})
    b = _resolution({"a": ("switch.c",), "b": ("switch.a", "switch.b")})
    assert sl.state_link_signature(a) == sl.state_link_signature(b)


def test_changed_resolution_posts_the_new_links() -> None:
    client = _RecordingEngineClient()
    first = _run_sync(client, _resolution({"dev_kettle": ("switch.kettle",)}))
    assert first.posted == 1
    changed = _resolution(
        {"dev_kettle": ("switch.kettle",), "dev_tub": ("switch.tub",)}
    )
    second = _run_sync(client, changed, last_signature=first.signature)
    assert second.error is None
    assert second.posted == 2
    assert second.signature == sl.state_link_signature(changed)
    assert [call["target_id"] for call in client.calls[1:]] == ["dev_kettle", "dev_tub"]


def test_force_reposts_even_when_signature_matches() -> None:
    client = _RecordingEngineClient()
    resolution = _resolution({"dev_kettle": ("switch.kettle",)})
    first = _run_sync(client, resolution)
    forced = _run_sync(client, resolution, last_signature=first.signature, force=True)
    assert forced.posted == 1
    assert len(client.calls) == 2


def test_empty_resolution_writes_nothing() -> None:
    client = _RecordingEngineClient()
    outcome = _run_sync(client, sl.LinkResolution())
    assert outcome.posted == 0
    assert client.calls == []
    # An unresolved device (only a named problem) is never fabricated into a link.
    unresolved = sl.LinkResolution(
        devices_without_state_entity=(
            {"device_id": "dev_kettle", "reason": "no_state_entities"},
        ),
        links_declared=1,
    )
    outcome = _run_sync(client, unresolved)
    assert outcome.posted == 0
    assert client.calls == []


def test_failed_post_is_swallowed_and_signature_is_not_advanced() -> None:
    client = _RecordingEngineClient(fail=api.EngineProtocolError("HTTP 404", path="/entity-links"))
    resolution = _resolution({"dev_kettle": ("switch.kettle",)})
    outcome = _run_sync(client, resolution)
    assert outcome.error is not None
    assert outcome.posted == 0
    assert outcome.signature is None  # caller keeps its previous signature to retry
    assert client.calls == []


def test_partial_failure_stops_and_does_not_advance_signature() -> None:
    client = _RecordingEngineClient(fail=RuntimeError("boom"), fail_after=1)
    resolution = _resolution({"dev_kettle": ("switch.kettle",), "dev_tub": ("switch.tub",)})
    outcome = _run_sync(client, resolution)
    assert outcome.posted == 1
    assert outcome.error is not None
    assert outcome.signature is None
    assert len(client.calls) == 1


# --------------------------------------------------------------------------- #
# API client method
# --------------------------------------------------------------------------- #


class _StubResponse:
    def __init__(self, payload: Any) -> None:
        self.status = 200
        self._payload = payload
        self.headers = {"X-WattMosaic-Contract-Version": const.CONTRACT_VERSION}

    async def text(self) -> str:
        import json

        return json.dumps(self._payload)


class _StubRequestContext:
    def __init__(self, payload: Any) -> None:
        self._payload = payload

    async def __aenter__(self) -> _StubResponse:
        return _StubResponse(self._payload)

    async def __aexit__(self, *exc: Any) -> bool:
        return False


class _StubSession:
    def __init__(self, payload: Any) -> None:
        self.calls: list[dict[str, Any]] = []
        self._payload = payload

    def request(self, method: str, url: str, **kwargs: Any) -> _StubRequestContext:
        self.calls.append({"method": method, "url": url, **kwargs})
        return _StubRequestContext(self._payload)


def test_client_posts_entity_link_body_to_the_v3_route() -> None:
    session = _StubSession({"ok": True})
    client = api.EngineClient(session, "http://engine.local:8787", api_token="tok")
    body = {
        "entity_id": "switch.kettle",
        "target_kind": "device",
        "target_id": "dev_kettle",
        "role": "load_state",
        "declared_by": "user",
    }
    asyncio.run(client.post_entity_link(body))
    call = session.calls[-1]
    assert call["method"] == "POST"
    assert call["url"] == "http://engine.local:8787/api/v1/entity-links"
    assert call["json"] == body


# --------------------------------------------------------------------------- #
# Wiring (static: coordinator/__init__/diagnostics import Home Assistant)
# --------------------------------------------------------------------------- #


def test_coordinator_wires_a_throttled_best_effort_state_link_sync() -> None:
    source = (PACKAGE_DIR / "coordinator.py").read_text()
    tree = ast.parse(source)
    klass = next(
        node
        for node in tree.body
        if isinstance(node, ast.ClassDef) and node.name == "WattMosaicCoordinator"
    )
    method_names = {
        node.name for node in klass.body if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
    }
    assert "sync_state_links" in method_names
    sync = next(
        node
        for node in klass.body
        if isinstance(node, ast.AsyncFunctionDef) and node.name == "sync_state_links"
    )
    body = ast.unparse(sync)
    assert "async_sync_state_links(" in body
    assert "resolve_state_links(" in body
    assert "state_link_sync_due(" in body
    assert "force" in body
    update = next(
        node
        for node in klass.body
        if isinstance(node, ast.AsyncFunctionDef) and node.name == "_async_update_data"
    )
    update_body = ast.unparse(update)
    assert "self.sync_state_links()" in update_body
    # State links keep their own last-sync state, separate from companions.
    assert "_state_link_last_sync" in source
    assert "_state_link_signature" in source
    assert "_companion_last_sync" in source


def test_setup_forces_one_state_link_sync_after_setup() -> None:
    source = (PACKAGE_DIR / "__init__.py").read_text()
    assert "await coordinator.sync_state_links(force=True)" in source
    # Same best-effort placement as the companion sync, after the first refresh.
    assert source.index("async_config_entry_first_refresh") < source.index(
        "coordinator.sync_state_links(force=True)"
    )
    assert source.index("sync_companion_entities(force=True)") < source.index(
        "coordinator.sync_state_links(force=True)"
    )


def test_diagnostics_still_exposes_resolved_state_links() -> None:
    source = (PACKAGE_DIR / "diagnostics.py").read_text()
    assert "resolve_state_links()" in source
    assert 'diagnostics["state_links"]' in source
    assert 'diagnostics["devices_without_state_entity"]' in source
    assert 'diagnostics["state_links_declared"]' in source


def test_config_flow_done_step_passes_resolved_entities() -> None:
    source = (PACKAGE_DIR / "config_flow.py").read_text()
    tree = ast.parse(source)
    wizard = next(
        node
        for node in tree.body
        if isinstance(node, ast.ClassDef) and node.name == "_EndpointWizard"
    )
    done = next(
        node
        for node in wizard.body
        if isinstance(node, ast.AsyncFunctionDef) and node.name == "async_step_done"
    )
    body = ast.unparse(done)
    assert "build_endpoint_setup_plan(" in body
    assert "entities_by_endpoint=" in body
    # Resolution reads stored device links only inside the HA boundary module.
    resolution = next(
        node
        for node in wizard.body
        if isinstance(node, ast.FunctionDef) and node.name == "_wizard_resolution"
    )
    resolution_body = ast.unparse(resolution)
    assert "from homeassistant.helpers import entity_registry" in resolution_body
    assert "resolve_links(" in resolution_body


def test_parse_endpoint_entity_selections_is_pure() -> None:
    parsed = flow.parse_endpoint_entity_selections(
        {
            "scope::plug_kettle": "dev_kettle",
            "state_entity::plug_kettle": "switch.kettle, binary_sensor.kettle_on",
            "entities::plug_tub": "switch.tub",
            "entities::empty": "   ",
        }
    )
    assert parsed == {
        "plug_kettle": ["switch.kettle", "binary_sensor.kettle_on"],
        "plug_tub": ["switch.tub"],
    }
    assert flow.parse_endpoint_entity_selections(None) == {}


# --------------------------------------------------------------------------- #
# Failure retry marker
# --------------------------------------------------------------------------- #


def test_last_sync_after_advances_only_on_success() -> None:
    now = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
    previous = now - timedelta(hours=2)
    success = sl.StateLinkSyncOutcome(signature="sig", posted=1)
    assert sl.state_link_last_sync_after(previous, now, success) == now
    unchanged = sl.StateLinkSyncOutcome(signature="sig", unchanged=True)
    assert sl.state_link_last_sync_after(previous, now, unchanged) == now


def test_last_sync_after_keeps_previous_marker_on_error() -> None:
    """Regression: a failed post must retry promptly, not wait out an hour."""
    now = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
    previous = now - timedelta(hours=2)
    failed = sl.StateLinkSyncOutcome(signature=None, error="HTTP 404")
    assert sl.state_link_last_sync_after(previous, now, failed) == previous
    assert sl.state_link_last_sync_after(None, now, failed) is None
    # With no marker, the next call is due immediately.
    assert sl.state_link_sync_due(None, now) is True


def test_coordinator_retries_state_link_sync_after_failure() -> None:
    source = (PACKAGE_DIR / "coordinator.py").read_text()
    tree = ast.parse(source)
    klass = next(
        node
        for node in tree.body
        if isinstance(node, ast.ClassDef) and node.name == "WattMosaicCoordinator"
    )
    sync = next(
        node
        for node in klass.body
        if isinstance(node, ast.AsyncFunctionDef) and node.name == "sync_state_links"
    )
    body = ast.unparse(sync)
    assert "state_link_last_sync_after(" in body
    # The marker is no longer written before the attempt.
    assert "self._state_link_last_sync = now" not in body


# --------------------------------------------------------------------------- #
# Endpoint form exposes explicit per-endpoint entity fields
# --------------------------------------------------------------------------- #


def test_endpoints_step_renders_entity_fields_for_plug_endpoints() -> None:
    source = (PACKAGE_DIR / "config_flow.py").read_text()
    tree = ast.parse(source)
    wizard = next(
        node
        for node in tree.body
        if isinstance(node, ast.ClassDef) and node.name == "_EndpointWizard"
    )
    step = next(
        node
        for node in wizard.body
        if isinstance(node, ast.AsyncFunctionDef) and node.name == "async_step_endpoints"
    )
    body = ast.unparse(step)
    # The plug branch offers an optional entity field wired to the parser.
    assert "entities::" in body
    assert "_endpoint_entities_submitted(user_input)" in body
    # Empty means no link: the field defaults to an empty string, never a guess.
    assert "default=''" in body
