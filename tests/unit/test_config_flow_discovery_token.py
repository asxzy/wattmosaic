"""Discovery (``hassio`` -> ``hassio_confirm``) with a token-protected engine.

The WattMosaic Engine App generates an ``api_token`` and rejects requests
without ``X-API-Token``.  Discovery announces only the engine host/port
(ADR-0022), so the first probe has no token and fails with ``invalid_auth``.
The confirmation step must therefore accept an optional password token and
re-probe with it, while an unprotected engine still confirms in one click.

``homeassistant`` and ``voluptuous`` are not test dependencies of this
repository, so this module installs minimal stand-ins in ``sys.modules`` and
loads ``config_flow.py`` through a synthetic package (the same technique the
other integration tests use to avoid running ``__init__.py``).  ``_probe_engine``
is replaced by a scripted fake so the flow logic is exercised end to end
without network access.
"""

from __future__ import annotations

import asyncio
import importlib
import importlib.util
import json
import sys
import types
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

PACKAGE_DIR = Path(__file__).resolve().parents[2] / "custom_components" / "wattmosaic"
PACKAGE_NAME = "wm_config_flow_discovery_under_test"

TOKEN = "redaction-test-discovery-token"
WRONG_TOKEN = "redaction-test-wrong-token"


# --------------------------------------------------------------------------- #
# Minimal stand-ins for homeassistant / voluptuous
# --------------------------------------------------------------------------- #


_MISSING = object()


class _FieldMarker:
    def __init__(
        self, key: str, default: Any = _MISSING, *, required: bool
    ) -> None:
        self.key = key
        self.default = default
        self.required = required

    def __hash__(self) -> int:
        return hash((self.key, self.required))

    def __eq__(self, other: object) -> bool:
        return (
            isinstance(other, _FieldMarker)
            and self.key == other.key
            and self.required == other.required
        )


class _Schema:
    def __init__(self, fields: dict[Any, Any]) -> None:
        self.fields = fields


@dataclass
class _HassioServiceInfo:
    name: str
    config: dict[str, Any]


class _ConfigFlow:
    def __init_subclass__(cls, **kwargs: Any) -> None:
        super().__init_subclass__()

    async def async_set_unique_id(self, unique_id: str) -> None:
        self._unique_id = unique_id

    def _abort_if_unique_id_configured(self) -> None:
        self._checked_configured = True

    def async_show_form(
        self,
        *,
        step_id: str,
        data_schema: Any = None,
        errors: dict[str, str] | None = None,
        description_placeholders: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        return {
            "type": "form",
            "step_id": step_id,
            "data_schema": data_schema,
            "errors": dict(errors or {}),
            "description_placeholders": dict(description_placeholders or {}),
        }

    def async_create_entry(self, *, title: str, data: dict[str, Any]) -> dict[str, Any]:
        return {"type": "create_entry", "title": title, "data": dict(data)}


def _build_stubs() -> dict[str, types.ModuleType]:
    modules: dict[str, types.ModuleType] = {}

    def module(name: str, *, package: bool = False) -> types.ModuleType:
        mod = types.ModuleType(name)
        if package:
            mod.__path__ = []  # type: ignore[attr-defined]
        modules[name] = mod
        return mod

    # voluptuous
    vol = module("voluptuous")
    vol.Schema = _Schema  # type: ignore[attr-defined]
    vol.Required = lambda key, default=_MISSING: _FieldMarker(  # type: ignore[attr-defined]
        key, default, required=True
    )
    vol.Optional = lambda key, default=_MISSING: _FieldMarker(  # type: ignore[attr-defined]
        key, default, required=False
    )

    # homeassistant core
    module("homeassistant", package=True)
    config_entries = module("homeassistant.config_entries")
    config_entries.ConfigEntry = type("ConfigEntry", (), {})  # type: ignore[attr-defined]
    config_entries.ConfigFlow = _ConfigFlow  # type: ignore[attr-defined]
    config_entries.ConfigFlowResult = dict  # type: ignore[attr-defined]
    config_entries.OptionsFlow = type("OptionsFlow", (), {})  # type: ignore[attr-defined]
    core = module("homeassistant.core")
    core.callback = lambda fn: fn  # type: ignore[attr-defined]

    module("homeassistant.helpers", package=True)
    aiohttp_client = module("homeassistant.helpers.aiohttp_client")
    aiohttp_client.async_get_clientsession = lambda hass: object()  # type: ignore[attr-defined]

    selector = module("homeassistant.helpers.selector")

    class _SelectorConfig:
        def __init__(self, **kwargs: Any) -> None:
            self.kwargs = kwargs
            for key, value in kwargs.items():
                setattr(self, key, value)

    class _Selector:
        def __init__(self, config: Any = None) -> None:
            self.config = config

    class _TextSelectorConfig(_SelectorConfig):
        pass

    class _TextSelector(_Selector):
        pass

    class _NumberSelectorConfig(_SelectorConfig):
        pass

    class _NumberSelector(_Selector):
        pass

    class _BooleanSelector(_Selector):
        pass

    class _TextSelectorType:
        PASSWORD = "password"
        URL = "url"
        TEXT = "text"

    class _NumberSelectorMode:
        BOX = "box"

    selector.BooleanSelector = _BooleanSelector  # type: ignore[attr-defined]
    selector.NumberSelector = _NumberSelector  # type: ignore[attr-defined]
    selector.NumberSelectorConfig = _NumberSelectorConfig  # type: ignore[attr-defined]
    selector.NumberSelectorMode = _NumberSelectorMode  # type: ignore[attr-defined]
    selector.TextSelector = _TextSelector  # type: ignore[attr-defined]
    selector.TextSelectorConfig = _TextSelectorConfig  # type: ignore[attr-defined]
    selector.TextSelectorType = _TextSelectorType  # type: ignore[attr-defined]

    service_info = module("homeassistant.helpers.service_info", package=True)
    hassio = module("homeassistant.helpers.service_info.hassio")
    hassio.HassioServiceInfo = _HassioServiceInfo  # type: ignore[attr-defined]
    service_info.hassio = hassio  # type: ignore[attr-defined]

    return modules


@pytest.fixture
def config_flow_module(monkeypatch: pytest.MonkeyPatch) -> types.ModuleType:
    for name, mod in _build_stubs().items():
        monkeypatch.setitem(sys.modules, name, mod)

    # Drop any package modules left over from a previous run so config_flow is
    # executed fresh against this test's stubs.
    for name in list(sys.modules):
        if name == PACKAGE_NAME or name.startswith(f"{PACKAGE_NAME}."):
            del sys.modules[name]

    spec = importlib.util.spec_from_file_location(
        PACKAGE_NAME,
        PACKAGE_DIR / "__init__.py",
        submodule_search_locations=[str(PACKAGE_DIR)],
    )
    assert spec is not None
    package = importlib.util.module_from_spec(spec)
    package.__path__ = [str(PACKAGE_DIR)]  # type: ignore[attr-defined]
    sys.modules[PACKAGE_NAME] = package
    module = importlib.import_module(f"{PACKAGE_NAME}.config_flow")
    try:
        yield module
    finally:
        for name in list(sys.modules):
            if name == PACKAGE_NAME or name.startswith(f"{PACKAGE_NAME}."):
                del sys.modules[name]


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #


def _make_flow(module: types.ModuleType) -> Any:
    flow = module.WattMosaicConfigFlow()
    flow.hass = types.SimpleNamespace()
    flow.context = {}
    return flow


def _discovery_info() -> _HassioServiceInfo:
    return _HassioServiceInfo(
        name="WattMosaic Engine",
        config={"host": "48d0ea68-wattmosaic-engine", "port": 8787},
    )


def _schema_fields(schema: Any) -> dict[str, _FieldMarker]:
    fields = getattr(schema, "fields", {})
    return {field.key: field for field in fields if isinstance(field, _FieldMarker)}


class _ScriptedProbe:
    """Records each probe and accepts only ``accepted_token`` (or None)."""

    def __init__(self, accepted_token: str | None) -> None:
        self.accepted_token = accepted_token
        self.calls: list[tuple[str, str | None]] = []

    async def __call__(
        self, hass: Any, base_url: str, api_token: str | None
    ) -> tuple[dict[str, Any], dict[str, str]]:
        self.calls.append((base_url, api_token))
        if api_token == self.accepted_token:
            return {"endpoint_count": 2}, {}
        return {}, {"base": "invalid_auth"}


def _finish_settings(flow: Any, monkeypatch: pytest.MonkeyPatch) -> tuple[dict[str, Any], list[str | None]]:
    """Submit the settings step and return the create-entry result.

    ``_wizard_fetch_v3`` is replaced so the flow does not hit the network; a
    client with no endpoints finishes the entry immediately.  The token seen by
    the wizard client is captured to prove the later steps carry it.
    """
    seen_tokens: list[str | None] = []

    async def fake_fetch(client: Any) -> bool:
        seen_tokens.append(client._api_token)
        flow._endpoints = []
        return False

    monkeypatch.setattr(flow, "_wizard_fetch_v3", fake_fetch)
    result = asyncio.run(
        flow.async_step_settings(
            {"scan_interval": 30, "stale_after": 120, "unavailable_after": 120}
        )
    )
    assert result["type"] == "create_entry"
    return result, seen_tokens


# --------------------------------------------------------------------------- #
# Discovery with a token-protected engine
# --------------------------------------------------------------------------- #


def test_token_protected_engine_can_be_confirmed_with_a_token(
    config_flow_module: types.ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    probe = _ScriptedProbe(accepted_token=TOKEN)
    monkeypatch.setattr(config_flow_module, "_probe_engine", probe)
    flow = _make_flow(config_flow_module)

    first = asyncio.run(flow.async_step_hassio(_discovery_info()))
    assert first["type"] == "form"
    assert first["step_id"] == "hassio_confirm"
    assert first["errors"] == {"base": "invalid_auth"}
    # The initial probe has no token: discovery announces host/port only.
    assert probe.calls == [("http://48d0ea68-wattmosaic-engine:8787", None)]
    # The confirmation form offers an optional password token field.
    fields = _schema_fields(first["data_schema"])
    assert "api_token" in fields
    assert fields["api_token"].required is False
    assert fields["api_token"].default == ""

    second = asyncio.run(
        flow.async_step_hassio_confirm({"api_token": f"  {TOKEN}  "})
    )
    assert second["type"] == "form"
    assert second["step_id"] == "settings"
    assert probe.calls[-1] == ("http://48d0ea68-wattmosaic-engine:8787", TOKEN)
    assert flow._api_token == TOKEN

    entry, seen_tokens = _finish_settings(flow, monkeypatch)
    assert entry["data"]["api_token"] == TOKEN
    assert entry["data"]["base_url"] == "http://48d0ea68-wattmosaic-engine:8787"
    # The later wizard step received the token from the confirm step.
    assert seen_tokens == [TOKEN]


def test_wrong_token_reshows_confirm_without_echoing_it(
    config_flow_module: types.ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    probe = _ScriptedProbe(accepted_token=TOKEN)
    monkeypatch.setattr(config_flow_module, "_probe_engine", probe)
    flow = _make_flow(config_flow_module)

    first = asyncio.run(flow.async_step_hassio(_discovery_info()))
    assert first["errors"] == {"base": "invalid_auth"}

    second = asyncio.run(
        flow.async_step_hassio_confirm({"api_token": WRONG_TOKEN})
    )
    assert second["type"] == "form"
    assert second["step_id"] == "hassio_confirm"
    assert second["errors"] == {"base": "invalid_auth"}
    assert probe.calls[-1][1] == WRONG_TOKEN
    # The rejected token is neither stored nor rendered back to the user.
    assert flow._api_token is None
    fields = _schema_fields(second["data_schema"])
    assert "api_token" in fields
    assert fields["api_token"].default == ""
    serialized = json.dumps(second, default=str)
    assert WRONG_TOKEN not in serialized
    assert TOKEN not in serialized


def test_empty_token_retry_does_not_bypass_a_token_protected_engine(
    config_flow_module: types.ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    probe = _ScriptedProbe(accepted_token=TOKEN)
    monkeypatch.setattr(config_flow_module, "_probe_engine", probe)
    flow = _make_flow(config_flow_module)

    asyncio.run(flow.async_step_hassio(_discovery_info()))
    result = asyncio.run(flow.async_step_hassio_confirm({"api_token": "   "}))
    assert result["type"] == "form"
    assert result["step_id"] == "hassio_confirm"
    assert result["errors"] == {"base": "invalid_auth"}
    assert probe.calls[-1][1] is None


def test_blank_token_keeps_a_stored_token_on_the_flow(
    config_flow_module: types.ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Empty input keeps the stored value if any (same rule as reconfigure)."""

    async def probe_with_transient_error(
        hass: Any, base_url: str, api_token: str | None
    ) -> tuple[dict[str, Any], dict[str, str]]:
        calls.append(api_token)
        if api_token != TOKEN:
            return {}, {"base": "invalid_auth"}
        # First token probe hits a transient outage; the user retries blank.
        if len(calls) == 1:
            return {}, {"base": "cannot_connect"}
        return {"endpoint_count": 1}, {}

    calls: list[str | None] = []
    monkeypatch.setattr(config_flow_module, "_probe_engine", probe_with_transient_error)
    flow = _make_flow(config_flow_module)

    asyncio.run(flow.async_step_hassio(_discovery_info()))
    # A successful token probe stores it on the flow.  Simulate that state by
    # driving a transient failure on a flow that already holds a token.
    flow._api_token = TOKEN
    result = asyncio.run(flow.async_step_hassio_confirm({"api_token": ""}))
    assert result["type"] == "form"
    assert result["step_id"] == "settings"
    assert calls[-1] == TOKEN
    assert flow._api_token == TOKEN


# --------------------------------------------------------------------------- #
# Unprotected engine regression
# --------------------------------------------------------------------------- #


def test_unprotected_engine_confirms_in_one_click_with_no_token(
    config_flow_module: types.ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    probe = _ScriptedProbe(accepted_token=None)
    monkeypatch.setattr(config_flow_module, "_probe_engine", probe)
    flow = _make_flow(config_flow_module)

    first = asyncio.run(flow.async_step_hassio(_discovery_info()))
    assert first["type"] == "form"
    assert first["step_id"] == "hassio_confirm"
    assert first["errors"] == {}
    assert probe.calls == [("http://48d0ea68-wattmosaic-engine:8787", None)]

    # One click: the optional token field is left empty (absent from input).
    second = asyncio.run(flow.async_step_hassio_confirm({}))
    assert second["type"] == "form"
    assert second["step_id"] == "settings"
    assert probe.calls == [("http://48d0ea68-wattmosaic-engine:8787", None)]
    assert flow._api_token is None

    entry, seen_tokens = _finish_settings(flow, monkeypatch)
    assert entry["data"]["api_token"] is None
    assert seen_tokens == [None]


@pytest.mark.parametrize("blank", ["", "   ", None])
def test_blank_token_submission_is_treated_as_no_token(
    config_flow_module: types.ModuleType,
    monkeypatch: pytest.MonkeyPatch,
    blank: Any,
) -> None:
    probe = _ScriptedProbe(accepted_token=None)
    monkeypatch.setattr(config_flow_module, "_probe_engine", probe)
    flow = _make_flow(config_flow_module)

    asyncio.run(flow.async_step_hassio(_discovery_info()))
    second = asyncio.run(flow.async_step_hassio_confirm({"api_token": blank}))
    assert second["step_id"] == "settings"
    assert flow._api_token is None


def test_non_text_token_is_rejected_without_probing(
    config_flow_module: types.ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    probe = _ScriptedProbe(accepted_token=None)
    monkeypatch.setattr(config_flow_module, "_probe_engine", probe)
    flow = _make_flow(config_flow_module)

    asyncio.run(flow.async_step_hassio(_discovery_info()))
    calls_before = list(probe.calls)
    result = asyncio.run(flow.async_step_hassio_confirm({"api_token": 123}))
    assert result["step_id"] == "hassio_confirm"
    assert result["errors"] == {"api_token": "invalid_token"}
    assert probe.calls == calls_before


# --------------------------------------------------------------------------- #
# Translations / static checks
# --------------------------------------------------------------------------- #


def test_discovery_confirm_strings_cover_the_token_field() -> None:
    for name in ("strings.json", "translations/en.json"):
        data = json.loads((PACKAGE_DIR / name).read_text())
        step = data["config"]["step"]["hassio_confirm"]
        # Existing placeholders stay for the confirmation screen.
        for placeholder in ("{url}", "{channel_count}"):
            assert placeholder in step["description"], (name, placeholder)
        assert "api_token" in step["data"], name
        assert "api_token" in step["data_description"], name
        # The description must explain the optional token / empty semantics.
        assert step["data"]["api_token"], name
        assert step["data_description"]["api_token"], name


def test_discovery_never_reads_the_app_options_file() -> None:
    """The integration cannot (and must not) read the App's options.json."""
    for path in sorted(PACKAGE_DIR.rglob("*.py")):
        text = path.read_text()
        assert "options.json" not in text, path.name
