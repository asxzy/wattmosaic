"""User-facing docs must state the current contract version, not a stale one.

``CONTRACT_VERSION`` lives in ``engine/wattmosaic_engine/contracts/foundation.py``.
The shipped guides (README, user guide, configuration, troubleshooting,
installation, API reference and interface contracts) have drifted to older
versions before: the panel and the integration spoke 4.1.0 while the docs still
described contract 3.0.0 (or even a 1.x sample log).

The second gate is deliberate about history: naming the contract 3.0 cutover as
past ("removed at contract 3.0", "contract 3.0 was the cutover") is allowed;
presenting 3.0 as the current contract is not.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from wattmosaic_engine import contracts

ROOT = Path(__file__).resolve().parents[2]

#: Every shipped guide that must name the current contract version.
VERSIONED_DOCS = (
    "README.md",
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

STALE_ASSERTIONS = (
    "Contract 3.0 is",
    "Contract 3.0 replaces",
    "contract 3.0 replaced",
    "contract 3.0.0`",
    "# User Guide (contract 3.0)",
    "# Troubleshooting (contract 3.0)",
    "contract_version=1.4.0",
)


def _version() -> str:
    return str(contracts.CONTRACT_VERSION)


@pytest.mark.parametrize("relative", VERSIONED_DOCS)
def test_doc_states_the_current_contract_version(relative: str) -> None:
    text = (ROOT / relative).read_text(encoding="utf-8")
    assert _version() in text, f"{relative} does not mention contract {_version()}"


@pytest.mark.parametrize("relative", VERSIONED_DOCS)
def test_no_doc_presents_contract_3_0_as_current(relative: str) -> None:
    text = (ROOT / relative).read_text(encoding="utf-8")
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
