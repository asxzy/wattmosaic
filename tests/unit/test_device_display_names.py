"""Readable HA device names for every engine device (P1-1 / UI review).

Live defect: 17 of 19 WattMosaic devices in Home Assistant were named with the
raw engine id (``pd_from_ha_2b1a8126a74b6d8e4baab1d4ac93c8bf``,
``dev_auto_9c1f00aa``).  The engine serves a human label in ``GET /matrix``
(``kind="device"`` rows) for every device, while ``GET /devices`` only carried
the single device that had a power estimate.  The integration must:

* prefer the engine's explicit label (``display_name``), then the matrix label,
  and only then fall back to :func:`readable_device_name` -- never the raw id;
* degrade to the previous metadata when ``/matrix`` fails (optional metadata);
* never mutate the caller's metadata dictionary.

``coordinator.py``/``sensor.py``/``binary_sensor.py`` import Home Assistant, so
the pure helpers are tested directly and the wiring is checked statically.
"""

from __future__ import annotations

import ast
import importlib
import importlib.util
import sys
import types
from pathlib import Path
from typing import Any

PACKAGE_DIR = Path(__file__).resolve().parents[2] / "custom_components" / "wattmosaic"
PACKAGE_NAME = "wm_display_names_under_test"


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
    module.__path__ = [str(PACKAGE_DIR)]  # type: ignore[attr-defined]
    sys.modules[PACKAGE_NAME] = module
    return module


_load_package()
flow = importlib.import_module(f"{PACKAGE_NAME}.flow_logic")


def _matrix(rows: list[Any]) -> dict[str, Any]:
    return {"mapping_version_id": "map-31", "rows": rows}


class TestMatrixDeviceLabels:
    def test_reads_device_row_labels_by_row_id(self) -> None:
        payload = _matrix(
            [
                {
                    "node_id": "row::device::dev_auto_9c1f00aa",
                    "kind": "device",
                    "label": "Boiler Burner flame",
                    "row_id": "dev_auto_9c1f00aa",
                    "children": [],
                },
                {
                    "node_id": "row::reader_residual::ct_a",
                    "kind": "reader_residual",
                    "label": "Reader residual",
                    "row_id": "reader_residual::ct_a",
                    "children": [],
                },
                {
                    "node_id": "row::summary::total",
                    "kind": "summary",
                    "label": "Total",
                    "row_id": "summary::total",
                    "children": [],
                },
            ]
        )
        assert flow.matrix_device_labels(payload) == {
            "dev_auto_9c1f00aa": "Boiler Burner flame"
        }

    def test_duplicate_labels_are_all_kept(self) -> None:
        """Two devices really can share a label; each id keeps it."""
        payload = _matrix(
            [
                {"kind": "device", "row_id": "a", "label": "Soffit South"},
                {"kind": "device", "row_id": "b", "label": "Soffit South"},
                {"kind": "device", "row_id": "c", "label": "Plug"},
                {"kind": "device", "row_id": "d", "label": "Plug"},
            ]
        )
        assert flow.matrix_device_labels(payload) == {
            "a": "Soffit South",
            "b": "Soffit South",
            "c": "Plug",
            "d": "Plug",
        }

    def test_duplicate_row_id_keeps_the_first_label(self) -> None:
        payload = _matrix(
            [
                {"kind": "device", "row_id": "a", "label": "First"},
                {"kind": "device", "row_id": "a", "label": "Second"},
            ]
        )
        assert flow.matrix_device_labels(payload) == {"a": "First"}

    def test_missing_blank_and_non_string_labels_are_ignored(self) -> None:
        payload = _matrix(
            [
                {"kind": "device", "row_id": "a"},
                {"kind": "device", "row_id": "b", "label": "   "},
                {"kind": "device", "row_id": "c", "label": 42},
                {"kind": "device", "row_id": "d", "label": None},
                {"kind": "device", "label": "No id"},
                {"kind": "device", "row_id": "", "label": "Empty id"},
                "not a mapping",
                None,
            ]
        )
        assert flow.matrix_device_labels(payload) == {}

    def test_malformed_payloads_never_raise(self) -> None:
        for garbage in (None, [], "rows", 42, {}, {"rows": None}, {"rows": "x"}, {"rows": [1, 2]}):
            assert flow.matrix_device_labels(garbage) == {}

    def test_tolerates_missing_kind_by_ignoring(self) -> None:
        assert flow.matrix_device_labels(_matrix([{"row_id": "a", "label": "A"}])) == {}


class TestMergeDeviceMetadata:
    def test_engine_display_name_wins_over_matrix_label(self) -> None:
        devices = {
            "pd_from_ha_2b1a": {"device_id": "pd_from_ha_2b1a", "name": "Plug", "has_power": True}
        }
        merged = flow.merge_device_metadata(devices, {"pd_from_ha_2b1a": "Kitchen Plug"})
        assert merged["pd_from_ha_2b1a"]["name"] == "Plug"
        assert devices["pd_from_ha_2b1a"]["name"] == "Plug"  # input not mutated

    def test_matrix_label_adds_devices_missing_from_devices_endpoint(self) -> None:
        """Only /devices' one device existed; matrix names the other 33."""
        devices = {
            "pd_from_ha_2b1a": {"device_id": "pd_from_ha_2b1a", "name": "Plug", "has_power": True}
        }
        merged = flow.merge_device_metadata(
            devices,
            {
                "dev_auto_9c1f00aa": "Boiler Burner flame",
                "pd_from_ha_f07a": "Master Ensuite Bathroom Toilet Pot Lights",
            },
        )
        assert merged["dev_auto_9c1f00aa"] == {
            "device_id": "dev_auto_9c1f00aa",
            "name": "Boiler Burner flame",
            "has_power": False,
        }
        assert merged["pd_from_ha_f07a"]["name"] == "Master Ensuite Bathroom Toilet Pot Lights"
        assert merged["pd_from_ha_2b1a"]["name"] == "Plug"

    def test_matrix_label_fills_a_raw_id_fallback_name(self) -> None:
        # /devices knew the id but supplied no label: normalise_device_list
        # substituted the readable fallback, which the matrix label replaces.
        devices = {
            "dev_auto_9c1f00aa": {
                "device_id": "dev_auto_9c1f00aa",
                "name": "Load 9c1f",
                "has_power": True,
            }
        }
        merged = flow.merge_device_metadata(devices, {"dev_auto_9c1f00aa": "Boiler Burner flame"})
        assert merged["dev_auto_9c1f00aa"]["name"] == "Boiler Burner flame"
        assert merged["dev_auto_9c1f00aa"]["has_power"] is True

    def test_existing_metadata_survives_an_empty_matrix(self) -> None:
        devices = {"d1": {"device_id": "d1", "name": "Pump", "has_power": True}}
        assert flow.merge_device_metadata(devices, {}) == devices

    def test_blank_or_non_string_matrix_labels_are_ignored(self) -> None:
        devices = {"d1": {"device_id": "d1", "name": "Pump", "has_power": True}}
        merged = flow.merge_device_metadata(devices, {"d1": "  ", "d2": None, "": "X"})
        assert merged == devices


class TestLegacyDeviceFallback:
    def test_legacy_dict_without_name_never_exposes_the_raw_id(self) -> None:
        devices = flow.normalise_device_list(
            [{"device_id": "pd_from_ha_2b1a8126a74b6d8e4baab1d4ac93c8bf"}]
        )
        assert devices[0]["name"] == "Load 2b1a"
        assert "pd_from_ha_" not in devices[0]["name"]

    def test_legacy_dict_with_explicit_name_keeps_it(self) -> None:
        devices = flow.normalise_device_list([{"device_id": "d1", "name": "Pump"}])
        assert devices[0]["name"] == "Pump"

    def test_plain_string_entries_keep_their_existing_contract(self) -> None:
        # Pinned elsewhere: configuration discovery treats a bare id as its own
        # name.  The HA entity fallback (below) humanises that value.
        assert flow.normalise_device_list(["a"])[0]["name"] == "a"


class TestWiring:
    def test_coordinator_refreshes_matrix_best_effort(self) -> None:
        source = (PACKAGE_DIR / "coordinator.py").read_text(encoding="utf-8")
        tree = ast.parse(source)
        method = next(
            node for node in ast.walk(tree)
            if isinstance(node, ast.AsyncFunctionDef)
            and node.name == "_async_refresh_device_meta"
        )
        body = ast.unparse(method)
        assert "self.client.devices()" in body
        assert "self.client.matrix()" in body
        assert "matrix_device_labels" in body
        assert "merge_device_metadata" in body
        # Both metadata reads are guarded: a failure degrades, never raises.
        guarded = [
            node for node in method.body if isinstance(node, ast.Try)
        ]
        assert len(guarded) >= 2, "device and matrix reads must be best-effort"

    def test_coordinator_calls_the_refresh_periodically(self) -> None:
        source = (PACKAGE_DIR / "coordinator.py").read_text(encoding="utf-8")
        assert "await self._async_refresh_device_meta()" in source
        assert "self._poll_count == 1 or self._poll_count % 20 == 0" in source

    def test_data_device_name_falls_back_to_a_readable_name(self) -> None:
        source = (PACKAGE_DIR / "coordinator.py").read_text(encoding="utf-8")
        tree = ast.parse(source)
        cls = next(
            node for node in tree.body
            if isinstance(node, ast.ClassDef) and node.name == "WattMosaicData"
        )
        method = next(
            node for node in cls.body
            if isinstance(node, ast.FunctionDef) and node.name == "device_name"
        )
        body = ast.unparse(method)
        assert "readable_device_name(device_id)" in body
        assert "return str(name) if name else device_id" not in body

    def test_both_platforms_humanise_the_device_name_fallback(self) -> None:
        sensor = (PACKAGE_DIR / "sensor.py").read_text(encoding="utf-8")
        binary = (PACKAGE_DIR / "binary_sensor.py").read_text(encoding="utf-8")
        assert "coordinator.device_names.get(device_id) or readable_device_name(device_id)" in sensor
        assert "coordinator.device_names.get(device_id) or readable_device_name(device_id)" in binary
        assert "coordinator.device_names.get(device_id) or device_id" not in binary


class TestPlannedDeviceNameUpdate:
    """Existing human device labels win; only generated names are replaced."""

    def helper(self):
        return flow.planned_device_name_update

    def test_empty_or_missing_desired_name_never_renames(self) -> None:
        planned = self.helper()
        for desired in (None, "", "   "):
            assert planned(
                "Load 9c1f",
                desired,
                device_id="dev_auto_9c1f00aa",
            ) is None

    def test_user_label_is_never_overwritten(self) -> None:
        planned = self.helper()
        assert planned(
            "Load 9c1f",
            "Boiler Burner flame",
            device_id="dev_auto_9c1f00aa",
            name_by_user="My Boiler",
        ) is None

    def test_human_registry_label_is_preserved(self) -> None:
        planned = self.helper()
        for current in ("Plug", "Basement Dock Mop drying", "Upper Floor Ventilator Call"):
            assert planned(
                current,
                "Something from the engine",
                device_id="pd_from_ha_2b1a8126a74b6d8e4baab1d4ac93c8bf",
            ) is None

    def test_raw_id_and_readable_fallback_are_replaced(self) -> None:
        planned = self.helper()
        device_id = "dev_auto_9c1f00aa"
        assert planned(device_id, "Boiler Burner flame", device_id=device_id) == (
            "Boiler Burner flame"
        )
        assert planned(
            flow.readable_device_name(device_id),
            "Boiler Burner flame",
            device_id=device_id,
        ) == "Boiler Burner flame"
        assert planned(
            "pd_from_ha_2b1a8126a74b6d8e4baab1d4ac93c8bf",
            "Plug",
            device_id="pd_from_ha_2b1a8126a74b6d8e4baab1d4ac93c8bf",
        ) == "Plug"

    def test_plan_is_idempotent_and_allows_hub_default_replacement_only(self) -> None:
        planned = self.helper()
        assert planned(
            "Blocked",
            "Boiler Burner flame",
            device_id="dev_auto_9c1f00aa",
            name_by_user=None,
        ) is None
        # The hub's old shipped default is explicitly replaceable; the same
        # call after the rename is a no-op.
        assert planned(
            "WattMosaic Engine",
            "WattMosaic Integration",
            replaceable={"WattMosaic Engine"},
        ) == "WattMosaic Integration"
        assert planned(
            "WattMosaic Integration",
            "WattMosaic Integration",
            replaceable={"WattMosaic Engine"},
        ) is None

    def test_coordinator_device_names_never_falls_back_to_raw_id(self) -> None:
        source = (PACKAGE_DIR / "coordinator.py").read_text(encoding="utf-8")
        tree = ast.parse(source)
        cls = next(
            node for node in tree.body
            if isinstance(node, ast.ClassDef) and node.name == "WattMosaicCoordinator"
        )
        prop = next(
            node for node in cls.body
            if isinstance(node, ast.FunctionDef) and node.name == "device_names"
        )
        body = ast.unparse(prop)
        assert "readable_device_name(device_id)" in body
        assert "or device_id)" not in body

    def test_setup_applies_load_device_names_before_platforms_forward(self) -> None:
        source = (PACKAGE_DIR / "__init__.py").read_text(encoding="utf-8")
        apply_at = source.index("async_apply_registry_device_names(")
        forward_at = source.index("async_forward_entry_setups(")
        assert apply_at < forward_at
