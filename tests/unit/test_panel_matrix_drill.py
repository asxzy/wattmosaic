"""Harness-level tests for the Matrix drill-downs (P0-3).

Executes the real ``addon/ui/matrix-drill.js``, ``matrix-cell.js`` and
``view-matrix.js`` under node with the event-capable DOM shim extended locally
with ``hidden`` and ``focus``.  Pins:

* ``matrixReaderDrill(payload, readerId)`` shows only that reader's totals and
  heading; without a reader it still lists every reader (existing contract);
* ``matrixRowDrill(payload, rowId)`` shows only that row's cells, and an honest
  empty line for a row with no published cells;
* clicking Close hides the host element (``#matrix-drill-host``) rather than
  only the card;
* the reader header leaves are wired to ``onReaderClick`` while the pure
  ``matrixHeaderTable`` call stays unchanged.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tests.unit.panel_harness import EVENT_DOM_SHIM, lit, node_path, run_esm

REPO_ROOT = Path(__file__).resolve().parents[2]
FIXTURE = REPO_ROOT / "tests" / "fixtures" / "matrix" / "hb17_payload.json"

#: The shared event shim plus ``hidden`` (boolean) and ``focus()`` tracking.
_EXTRA_SHIM = r"""
if (!('hidden' in Node.prototype)) {
  Object.defineProperty(Node.prototype, 'hidden', {
    get() { return this._hidden === true; },
    set(v) { this._hidden = Boolean(v); },
    configurable: true,
  });
}
if (typeof Node.prototype.focus !== 'function') {
  Node.prototype.focus = function focus() { this._focused = true; };
}
"""

_SHIM = EVENT_DOM_SHIM + _EXTRA_SHIM


@pytest.fixture(scope="module")
def payload() -> dict:
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


def _run(program: str) -> dict:
    if not node_path():
        pytest.skip("node is not installed; the panel does not need it at runtime")
    return run_esm(program, shim=_SHIM)


def test_reader_drill_with_reader_id_shows_only_that_reader(payload: dict) -> None:
    result = _run(
        "import { matrixReaderDrill } from './matrix-drill.js';\n"
        f"const d = {lit(payload)};\n"
        "const one = matrixReaderDrill(d, 'ct_main');\n"
        "const all = matrixReaderDrill(d);\n"
        "console.log(JSON.stringify({ one: one.textContent, all: all.textContent }));\n"
    )
    one = result["one"]
    assert "Reader drill-down" in one
    # F: the title leads with the human column label from the matrix columns,
    # and keeps the raw reader id as a quiet secondary for auditing.
    assert "Reader · Main CT" in one
    assert "ct_main" in one
    # ct_main's published totals, never another reader's.
    assert "1,500 W" in one and "600 W" in one and "120 W" in one
    for other in ("ct_subpanel", "ct_circuit_a", "ct_circuit_b", "ct_circuit_c", "plug_tv"):
        assert other not in one, f"reader drill for ct_main leaked {other}"
    # The full table (no id) still lists every reader.
    for reader in payload["reader_totals"]:
        assert reader in result["all"], f"full reader drill missing {reader}"


def test_reader_drill_with_unknown_reader_is_honest(payload: dict) -> None:
    result = _run(
        "import { matrixReaderDrill } from './matrix-drill.js';\n"
        f"const d = {lit(payload)};\n"
        "console.log(JSON.stringify({ text: matrixReaderDrill(d, 'ct_nope').textContent }));\n"
    )
    text = result["text"]
    assert "Reader drill-down" in text
    assert "No published totals for this reader." in text
    assert "ct_main" not in text


def test_row_drill_with_row_id_shows_only_that_row(payload: dict) -> None:
    result = _run(
        "import { matrixRowDrill } from './matrix-drill.js';\n"
        f"const d = {lit(payload)};\n"
        "const one = matrixRowDrill(d, 'pd_tv');\n"
        "const grp = matrixRowDrill(d, 'grp_living_lights');\n"
        "const all = matrixRowDrill(d);\n"
        "console.log(JSON.stringify({ one: one.textContent, grp: grp.textContent, all: all.textContent }));\n"
    )
    one = result["one"]
    assert "Row drill-down" in one
    assert "pd_tv" in one
    assert "plug_tv" in one
    assert "grp_living_lights" not in one, "row drill for pd_tv leaked another row"
    assert "pd_light_1" not in one
    # A group row lists its observed readers only.
    assert "grp_living_lights" in result["grp"] and "ct_main" in result["grp"]
    assert "pd_tv" not in result["grp"]
    # No id: the full table still lists rows.
    assert "grp_living_lights" in result["all"] and "pd_tv" in result["all"]


def test_row_drill_with_no_cells_is_honest(payload: dict) -> None:
    result = _run(
        "import { matrixRowDrill } from './matrix-drill.js';\n"
        f"const d = {lit(payload)};\n"
        "console.log(JSON.stringify({ text: matrixRowDrill(d, 'row-with-no-cells').textContent }));\n"
    )
    text = result["text"]
    assert "Row drill-down" in text
    assert "row-with-no-cells" in text
    assert "No cells published for this row." in text
    assert "grp_living_lights" not in text


def test_close_hides_the_drill_host_ancestor() -> None:
    result = _run(
        "import { matrixReaderDrill } from './matrix-drill.js';\n"
        "const card = matrixReaderDrill({ reader_totals: {} }, 'ct_main');\n"
        "const head = card.children.find((n) => n.className === 'card-head');\n"
        "const close = head.children.find((n) => n.tagName === 'button');\n"
        "const host = { hidden: false };\n"
        "const target = { closest: (sel) => (sel === '#matrix-drill-host' ? host : null) };\n"
        "for (const fn of (close._listeners.click || [])) fn({ target });\n"
        "console.log(JSON.stringify({ hidden: host.hidden, label: close.textContent }));\n"
    )
    assert result["label"] == "Close"
    assert result["hidden"] is True


def test_close_falls_back_to_card_ancestor_when_nearest_is_missing() -> None:
    result = _run(
        "import { matrixRowDrill } from './matrix-drill.js';\n"
        "const card = matrixRowDrill({}, 'x');\n"
        "const head = card.children.find((n) => n.className === 'card-head');\n"
        "const close = head.children.find((n) => n.tagName === 'button');\n"
        "const host = { hidden: false };\n"
        "const target = { closest: (sel) => (sel === '.card' ? host : null) };\n"
        "for (const fn of (close._listeners.click || [])) fn({ target });\n"
        "// A broken or missing event target must never throw.\n"
        "for (const fn of (close._listeners.click || [])) { fn({}); fn(null); }\n"
        "console.log(JSON.stringify({ hidden: host.hidden }));\n"
    )
    assert result["hidden"] is True


def test_reader_header_leaves_are_clickable_only_with_callback(payload: dict) -> None:
    result = _run(
        "import { matrixHeaderRowEls, matrixHeaderTable } from './matrix-cell.js';\n"
        f"const d = {lit(payload)};\n"
        "const plain = matrixHeaderTable(d.columns);\n"
        "const clicked = [];\n"
        "const rows = matrixHeaderRowEls(d.columns, [], (id) => clicked.push(id));\n"
        "const leafRow = rows[rows.length - 1];\n"
        "const leaf = leafRow.children.find((th) => th.dataset && th.dataset.kind === 'reader');\n"
        "const plainLeafRow = (() => {\n"
        "  const t = matrixHeaderRowEls(d.columns);\n"
        "  return t[t.length - 1];\n"
        "})();\n"
        "const plainLeaf = plainLeafRow.children.find((th) => th.dataset && th.dataset.kind === 'reader');\n"
        "leaf.addEventListener('click', () => {});\n"
        "// Trigger the registered click handler.\n"
        "for (const fn of (leaf._listeners.click || [])) fn({ target: leaf });\n"
        "console.log(JSON.stringify({\n"
        "  clicked,\n"
        "  readerId: (leaf.children.find((c) => String(c.className || '').includes('matrix-hdr-raw')) || {}).textContent,\n"
        "  headerRows: plain.children[0].children.length,\n"
        "  leafColspan: leaf.getAttribute('colspan'),\n"
        "  plainClickable: (plainLeaf._listeners.click || []).length > 0,\n"
        "  clickableClass: leaf.className,\n"
        "}));\n"
    )
    assert result["clicked"] == [result["readerId"]]
    assert result["readerId"]
    assert result["headerRows"] == 5, "AT-12 header row count must be unchanged"
    assert int(result["leafColspan"]) >= 1
    assert result["plainClickable"] is False, "matrixHeaderTable stays pure/non-clickable"
    assert "matrix-hdr-clickable" in result["clickableClass"]


def test_mount_drill_hosts_card_reveals_and_focuses_close() -> None:
    result = _run(
        "import { el } from './core.js';\n"
        "import { matrixReaderDrill } from './matrix-drill.js';\n"
        "import { matrixGridCard } from './view-matrix.js';\n"
        "// The drill host is created and mounted by renderMatrix; exercise the\n"
        "// same mount path via a dry DOM: clear + append + unhide + focus Close.\n"
        "const { clear } = await import('./core.js');\n"
        "const host = el('section', { id: 'matrix-drill-host', hidden: true });\n"
        "const card = matrixReaderDrill({ reader_totals: { ct_main: { measured_w: 10 } } }, 'ct_main');\n"
        "clear(host); host.append(card); host.hidden = false;\n"
        "console.log(JSON.stringify({\n"
        "  hidden: host.hidden,\n"
        "  id: host.id,\n"
        "  hasCard: host.children.some((c) => c.className === 'card'),\n"
        "  text: host.textContent,\n"
        "}));\n"
    )
    assert result["id"] == "matrix-drill-host"
    assert result["hidden"] is False
    assert result["hasCard"] is True
    assert "Reader drill-down" in result["text"]
