"""User-facing docs must state the current contract version, not a stale one.

``CONTRACT_VERSION`` lives in ``engine/wattmosaic_engine/contracts/foundation.py``.
The shipped guides (README, user guide, configuration, troubleshooting,
installation, add-on README, API reference and interface contracts) have drifted
to older versions before: the panel and the integration spoke 4.1.0 while the
docs still described contract 3.0.0 (or even a 1.x sample log).

The second gate is deliberate about history: naming the contract 3.0 cutover as
past ("removed at contract 3.0", "contract 3.0 was the cutover") is allowed;
presenting 3.0 as the current contract is not.

The remaining checks pin the accuracy fixes from the UI review §C: the panel is
opened from the App's **Open Web UI** (no integration-created sidebar panel),
writes are explicit user actions (ADR-0043, no topology confirmation), and the
entity tables name the entities the integration actually defines.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
FOUNDATION = ROOT / "engine" / "wattmosaic_engine" / "contracts" / "foundation.py"

#: Every shipped guide that must name the current contract version.
VERSIONED_DOCS = (
    "README.md",
    "addon/README.md",
    "docs/user_guide.md",
    "docs/interface_contracts.md",
    "docs/api.md",
    "docs/configuration.md",
    "docs/troubleshooting.md",
    "docs/installation.md",
)

#: Words that mark a 3.0 mention as historical context rather than current.
HISTORICAL_CUES = (
    "cutover",
    "removed",
    "was ",
    "were ",
    "historical",
    "history",
    "legacy",
    "since ",
    "replaced",
    "previously",
    "former",
)

#: Exact stale sentences that used to ship.  Each one presented an old contract
#: or an old panel as the current state.
STALE_ASSERTIONS = (
    "Contract 3.0 is",
    "Contract 3.0 replaces",
    "contract 3.0 replaced",
    "contract 3.0.0`",
    "speaks contract `3.0.0`",
    "# User Guide (contract 3.0)",
    "# Troubleshooting (contract 3.0)",
    "contract_version=1.4.0",
    "X-WattMosaic-Contract-Version: 3.0.0",
    "X-WattMosaic-Contract-Version: 1.1.0",
    "**3.0.0** and no 2.x form",
    "| Contract version | 1.1.0 |",
    "| Engine version | 0.1.3 |",
)

#: Per-device keys actually defined in ``entity_defs.py`` (DEVICE_SENSORS and
#: DEVICE_BINARY_SENSORS).  The user guide table must name every one.
DEVICE_ENTITY_KEYS = (
    "power",
    "energy",
    "source",
    "confidence",
    "confidence_tier",
    "sample_count",
    "model_validity",
    "operating_stage",
    "last_inference",
    "data_quality",
    "estimate_status",
    "identifiability",
    "running",
)

#: Whole-home keys actually defined in ``entity_defs.py`` (GLOBAL_SENSORS and
#: GLOBAL_BINARY_SENSORS).
GLOBAL_ENTITY_KEYS = (
    "total_power",
    "l1_power",
    "l2_power",
    "direct_measured_power",
    "inferred_power",
    "model_estimated_power",
    "unknown_power",
    "reconciliation_error",
    "accounted_fraction",
    "quality_score",
    "engine_status",
    "last_update",
    "engine_reachable",
    "learning_active",
)


def _version() -> str:
    text = FOUNDATION.read_text(encoding="utf-8")
    match = re.search(r'^CONTRACT_VERSION\s*=\s*"([^"]+)"', text, re.MULTILINE)
    assert match is not None, "CONTRACT_VERSION not found in foundation.py"
    return match.group(1)


def _doc(relative: str) -> str:
    return (ROOT / relative).read_text(encoding="utf-8")


@pytest.mark.parametrize("relative", VERSIONED_DOCS)
def test_doc_states_the_current_contract_version(relative: str) -> None:
    text = _doc(relative)
    assert _version() in text, f"{relative} does not mention contract {_version()}"


@pytest.mark.parametrize("relative", VERSIONED_DOCS)
def test_no_doc_presents_contract_3_0_as_current(relative: str) -> None:
    text = _doc(relative)
    for stale in STALE_ASSERTIONS:
        assert stale not in text, f"{relative} still asserts {stale!r}"
    for lineno, line in enumerate(text.splitlines(), start=1):
        lower = line.lower()
        if any(cue in lower for cue in HISTORICAL_CUES):
            continue
        # Only lines that speak about the contract/version are in scope; an
        # unrelated ``0.3.0-dev.7`` engine version is not a contract claim.
        if "contract" not in lower and "contract_version" not in lower:
            continue
        # Match 3.0 as a contract version, not the tail of another version such
        # as 0.3.0 or 13.0.4.
        if re.search(r"(?<![\d.])3\.0(?:\.0)?(?!\d)", line):
            pytest.fail(
                f"{relative}:{lineno} presents 3.0 as current: {line.strip()!r}"
            )


def test_the_gate_is_not_vacuous() -> None:
    """The current version is a 4.x and the historical cues are real."""
    assert _version().startswith("4.")
    sample = "Removed at contract 3.0: /mapping."
    assert any(cue in sample.lower() for cue in HISTORICAL_CUES)
    current = "The API speaks contract 3.0.0."
    assert not any(cue in current.lower() for cue in HISTORICAL_CUES)


def test_user_guide_opens_the_panel_from_the_app_not_a_sidebar_panel() -> None:
    guide = _doc("docs/user_guide.md")
    assert "Open Web UI" in guide
    assert "Open the **WattMosaic** sidebar panel" not in guide
    assert "no Home Assistant sidebar panel" in guide
    # The gateway proxy and the two unavailable causes are explained.
    assert "X-API-Token" in guide
    assert "unavailable_reason" in guide
    assert "No estimate yet" in guide
    assert "unreachable" in guide.lower()


def test_docs_do_not_claim_a_topology_confirmation_step() -> None:
    """ADR-0043 removed topology confirmation; writes are explicit actions."""
    for relative in ("docs/installation.md", "addon/README.md", "docs/user_guide.md"):
        text = _doc(relative)
        assert "Confirm topology" not in text, relative
        assert "confirming the topology" not in text, relative
        assert "Confirm topology** records" not in text, relative
    installation = _doc("docs/installation.md")
    addon = _doc("addon/README.md")
    for text in (installation, addon):
        assert "ADR-0043" in text
        assert "read-only" in text
        assert "Reset database" in text
    # The seven panel views are named in installation.
    for view in (
        "Overview",
        "Devices",
        "Topology",
        "Data quality",
        "Diagnostics",
        "Matrix",
        "Debug",
    ):
        assert view in installation, view


def test_user_guide_lists_the_real_device_and_whole_home_entities() -> None:
    guide = _doc("docs/user_guide.md")
    for key in (*DEVICE_ENTITY_KEYS, *GLOBAL_ENTITY_KEYS):
        assert f"`{key}`" in guide, f"user guide omits entity key {key}"
    # Bounds/group/versions are attributes, not sensors of their own.
    assert "`lower_w`" in guide and "`upper_w`" in guide and "`group_id`" in guide
    assert "bounds_basis" in guide
    # The old residual name is gone from the entity/whole-home section.
    assert "unknown_residual" not in guide
    # Provenance sensors are diagnostic entities in Home Assistant.
    assert "diagnostic" in guide.lower()


def test_addon_readme_does_not_advertise_a_sidebar_entry() -> None:
    addon = _doc("addon/README.md")
    assert 'sidebar entry "WattMosaic"' not in addon
    assert "Open Web UI" in addon
