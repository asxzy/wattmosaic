"""Real-browser tests for the user-facing Matrix tab (U1).

The panel is served as flat native ES modules.  These tests serve the real
modules under a fake HA-ingress path prefix and intercept the engine API, so a
relative ``import './core.js'`` must resolve through the prefix and every API
call (including ``GET /api/v1/matrix``) must stay relative to the document base.

Between roughly 761px and 860px of viewport width the Matrix nav link used to
be clipped with no visible affordance, so a click at its apparent position
landed on the element behind it.  This test drives a real Chromium via
Playwright at that exact viewport, clicks the tab without auto-scrolling it into
view, and asserts that the Matrix view renders from the K05 fixture.

Playwright and a downloaded Chromium are development-only tools; the panel
itself needs neither at runtime.  The test skips when they are unavailable so a
plain unit-test run stays green.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
UI_DIR = REPO_ROOT / "addon" / "ui"
FIXTURE = REPO_ROOT / "tests" / "fixtures" / "matrix" / "hb17_payload.json"

# Playwright's chromium.executablePath() points at the revision the installed
# playwright expects, which is frequently not present on developer machines.
# Fall back to any downloaded Chromium in the standard ms-playwright cache.
_BROWSER_GLOBS = (
    "Library/Caches/ms-playwright/chromium-*/chrome-mac-*/"
    "Google Chrome for Testing.app/Contents/MacOS/Google Chrome for Testing",
    "Library/Caches/ms-playwright/chromium_headless_shell-*/"
    "chrome-headless-shell-*/chrome-headless-shell",
    ".cache/ms-playwright/chromium-*/chrome-linux/chrome",
)


def _playwright_and_browser():
    """Return (node, playwright_dir, executable_path) or None if unavailable."""
    node = shutil.which("node")
    if not node:
        return None
    probe = subprocess.run(
        [node, "-e", "console.log(require.resolve('playwright'))"],
        capture_output=True,
        text=True,
    )
    if probe.returncode != 0:
        return None
    resolved = probe.stdout.strip()
    playwright_dir = str(Path(resolved).parents[1])  # .../node_modules
    home = Path.home()
    exe: str | None = None
    for pattern in _BROWSER_GLOBS:
        matches = sorted(home.glob(pattern))
        if matches:
            exe = str(matches[-1])
            break
    if not exe:
        return None
    return node, playwright_dir, exe


_PW = _playwright_and_browser()

_MATRIX = json.loads(FIXTURE.read_text(encoding="utf-8"))

# Mock API payloads so rendering is deterministic and needs no live engine.
# Crucially, /matrix is served relative to the ingress prefix (core.js resolves
# it as <base>api/v1/matrix) and /status carries a mapping_version_id for the
# cheap poll.  NO /mapping fallback is provided: the view must never use it.
_API = {
    "/health": {"status": "ok", "details": {"topology": {}}},
    "/status": {
        "inference": {"backend": "WattMosaicBackend"},
        "topology_version": 3,
        "mapping_version_id": _MATRIX["mapping_version_id"],
    },
    "/snapshot": {"results": []},
    "/devices": [],
    "/matrix": _MATRIX,
}

_SCRIPT = r"""
const { chromium } = require('playwright');
const fs = require('fs');
const [exe, payloadPath, ingress] = process.argv.slice(1);
const bundle = JSON.parse(fs.readFileSync(payloadPath, 'utf8'));
const html = bundle.html;
const api = bundle.api;
const modules = bundle.modules;
(async () => {
  const browser = await chromium.launch({ executablePath: exe, headless: true, args: ['--no-sandbox'] });
  const page = await browser.newPage({ viewport: { width: 780, height: 800 } });
  const pageErrors = [];
  page.on('pageerror', e => pageErrors.push(e.message));
  await page.route('**/api/v1/**', route => {
    const pathname = new URL(route.request().url()).pathname;
    // core.js resolves every path against the ingress base, so the API path
    // is the suffix after the LAST '/api/v1'.
    const key = pathname.slice(pathname.lastIndexOf('/api/v1') + '/api/v1'.length);
    if (!(key in api)) return route.fulfill({ status: 404, contentType: 'application/json', body: '{}' });
    return route.fulfill({ status: 200, contentType: 'application/json',
                           body: JSON.stringify(api[key]) });
  });
  // Serve the real ES modules through the ingress prefix with a JS MIME type.
  for (const [name, source] of Object.entries(modules)) {
    await page.route('http://panel.test' + ingress + 'ui/' + name, route =>
      route.fulfill({ status: 200, contentType: 'text/javascript', body: source }));
  }
  await page.route('http://panel.test' + ingress, route =>
    route.fulfill({ status: 200, contentType: 'text/html', body: html }));
  await page.goto('http://panel.test' + ingress, { waitUntil: 'domcontentloaded' });
  await page.waitForTimeout(400);

  // Matrix is a primary tab (dev.16 P1-5): it must be visible without opening
  // the Advanced disclosure, and clicking its real on-screen position works.
  const advanced = page.locator('nav.nav details.nav-advanced');
  const link = page.locator('nav.nav [data-nav="matrix"]');
  const closedBox = await link.boundingBox();
  const closedVisible = await link.isVisible();
  const closedOpen = await advanced.getAttribute('open');
  const box = await link.boundingBox();
  const hit = await page.evaluate(({x, y}) => {
    const e = document.elementFromPoint(x, y);
    return e ? (e.getAttribute('data-nav') || e.tagName) : null;
  }, { x: box.x + box.width / 2, y: box.y + box.height / 2 });
  await page.mouse.click(box.x + box.width / 2, box.y + box.height / 2);
  await page.waitForTimeout(500);

  const viewText = await page.locator('#view').innerText();
  const result = {
    closedBox: closedBox ? { width: closedBox.width, height: closedBox.height } : null,
    closedVisible,
    closedOpen,
    hash: await page.evaluate(() => location.hash),
    hit,
    viewHead: viewText.split('\n')[0],
    hasGrid: (await page.locator('table.matrix-grid').count()) > 0,
    headerRows: await page.locator('table.matrix-grid thead tr').count(),
    hasLegend: viewText.includes('Directly measured') && viewText.includes('Group-only'),
    hasUnavailable: viewText.includes('Matrix API unavailable'),
    hasLegacyTitle: viewText.includes('internal process'),
    ariaCurrent: await link.getAttribute('aria-current'),
    pageErrors,
  };
  console.log('__RESULT__' + JSON.stringify(result));
  await browser.close();
})().catch(e => { console.error('SCRIPT_FAIL', e); process.exit(2); });
"""


def _run_script(script: str, api: dict) -> dict:
    """Run one Playwright driver script against a mocked engine API."""
    node, playwright_dir, exe = _PW
    index_html = (UI_DIR / "index.html").read_text(encoding="utf-8")
    css = (UI_DIR / "app.css").read_text(encoding="utf-8")
    matrix_css = (UI_DIR / "matrix.css").read_text(encoding="utf-8")
    ingress = "/api/hassio_ingress/fake-token/"
    html = (
        index_html.replace('<link rel="stylesheet" href="ui/app.css">', f"<style>{css}</style>")
        .replace('<link rel="stylesheet" href="ui/matrix.css">', f"<style>{matrix_css}</style>")
        .replace('<script type="module" src="ui/main.js"></script>',
                 f'<script type="module" src="{ingress}ui/main.js"></script>')
    )
    modules = {p.name: p.read_text(encoding="utf-8") for p in UI_DIR.glob("*.js")}
    with tempfile.TemporaryDirectory(prefix="wm-matrix-") as tmp:
        payload_path = Path(tmp) / "bundle.json"
        payload_path.write_text(
            json.dumps({"html": html, "api": api, "modules": modules}),
            encoding="utf-8",
        )
        completed = subprocess.run(
            [node, "-e", script, exe, str(payload_path), ingress],
            capture_output=True,
            text=True,
            env={"NODE_PATH": playwright_dir, "PATH": "/usr/bin:/bin:/usr/local/bin"},
            timeout=60,
        )
    assert completed.returncode == 0, f"browser script failed: {completed.stderr}"
    marker = "__RESULT__"
    assert marker in completed.stdout, f"no result from browser: {completed.stdout}"
    return json.loads(completed.stdout.split(marker, 1)[1].strip().splitlines()[0])


def _run(api: dict) -> dict:
    return _run_script(_SCRIPT, api)


def test_matrix_tab_click_renders_v3_grid() -> None:
    """Clicking the clipped Matrix tab must render the v3, user-facing grid."""
    if _PW is None:
        pytest.skip("Playwright / Chromium not available; browser e2e is optional")
    result = _run(_API)
    assert result["closedOpen"] is None, result
    assert result["closedVisible"] is True, "the Matrix primary tab must be visible on load"
    assert result["closedBox"] and result["closedBox"]["width"] > 0, result
    assert result["hit"] == "matrix", f"click landed on {result['hit']!r}, not the Matrix link"
    assert result["hash"] == "#/matrix", f"hash after click was {result['hash']!r}"
    assert result["viewHead"] == "Matrix", (result, result["pageErrors"])
    assert result["hasGrid"], "the v3 grid must render from GET /matrix"
    assert result["headerRows"] == 5, "L0–L4 header rows (AT-12)"
    assert result["hasLegend"], "all eight categories have distinct text"
    assert not result["hasUnavailable"], result
    assert not result["hasLegacyTitle"], "the matrix must not be framed as a debug page"
    assert result["ariaCurrent"] == "page", result["ariaCurrent"]
    assert not result["pageErrors"], result["pageErrors"]


def test_matrix_404_renders_unavailable_state() -> None:
    """A missing /matrix renders an explicit unavailable state, never /mapping."""
    if _PW is None:
        pytest.skip("Playwright / Chromium not available; browser e2e is optional")
    api = dict(_API)
    api.pop("/matrix")
    result = _run(api)
    assert result["hash"] == "#/matrix"
    assert result["hasUnavailable"], result
    assert not result["hasGrid"], "no grid without a v3 payload"
    assert not result["pageErrors"], result["pageErrors"]


_DRILL_SCRIPT = r"""
const { chromium } = require('playwright');
const fs = require('fs');
const [exe, payloadPath, ingress] = process.argv.slice(1);
const bundle = JSON.parse(fs.readFileSync(payloadPath, 'utf8'));
const html = bundle.html;
const api = bundle.api;
const modules = bundle.modules;
(async () => {
  const browser = await chromium.launch({ executablePath: exe, headless: true, args: ['--no-sandbox'] });
  const page = await browser.newPage({ viewport: { width: 780, height: 800 } });
  const pageErrors = [];
  page.on('pageerror', e => pageErrors.push(e.message));
  await page.route('**/api/v1/**', route => {
    const pathname = new URL(route.request().url()).pathname;
    const key = pathname.slice(pathname.lastIndexOf('/api/v1') + '/api/v1'.length);
    if (!(key in api)) return route.fulfill({ status: 404, contentType: 'application/json', body: '{}' });
    return route.fulfill({ status: 200, contentType: 'application/json',
                           body: JSON.stringify(api[key]) });
  });
  for (const [name, source] of Object.entries(modules)) {
    await page.route('http://panel.test' + ingress + 'ui/' + name, route =>
      route.fulfill({ status: 200, contentType: 'text/javascript', body: source }));
  }
  await page.route('http://panel.test' + ingress, route =>
    route.fulfill({ status: 200, contentType: 'text/html', body: html }));
  await page.goto('http://panel.test' + ingress, { waitUntil: 'domcontentloaded' });
  await page.waitForTimeout(200);
  await page.evaluate(() => { location.hash = '#/matrix'; });
  await page.waitForTimeout(600);

  const host = page.locator('#matrix-drill-host');
  const snapshot = async () => {
    if (await host.count() === 0) return { present: false };
    const visible = await host.isVisible();
    const cardCount = await host.locator('.card').count();
    const close = host.locator('.card button', { hasText: /^Close$/ });
    const closeCount = await close.count();
    const text = await host.innerText().catch(() => '');
    const title = host.locator('.matrix-drill-title').first();
    const titleTransform = await title.count()
      ? await title.evaluate((el) => getComputedStyle(el).textTransform)
      : null;
    const drillTh = host.locator('table.data th').first();
    const drillThTransform = await drillTh.count()
      ? await drillTh.evaluate((el) => getComputedStyle(el).textTransform)
      : null;
    return {
      present: true,
      hidden: await host.getAttribute('hidden') !== null,
      visible,
      cardCount,
      closeCount,
      text,
      titleTransform,
      drillThTransform,
      rawHidden: await host.locator('.matrix-drill-title-raw[hidden], .matrix-drill-raw[hidden]').count(),
    };
  };
  const closeDrill = async () => {
    await host.locator('.card button', { hasText: /^Close$/ }).first().click();
    await page.waitForTimeout(150);
  };

  const results = {};

  // 1. A matrix cell button opens its cell drill.
  const cell = page.locator('.matrix-cell-btn').first();
  const cellCount = await cell.count();
  await cell.click();
  await page.waitForTimeout(150);
  results.cell = await snapshot();
  results.cellCount = cellCount;
  if (results.cell.closeCount) await closeDrill();
  results.cellClosed = await snapshot();

  // 2. A reader leaf column header opens the reader drill for that reader.
  const readerTh = page.locator('table.matrix-grid thead th[data-kind="reader"]').first();
  results.readerCount = await readerTh.count();
  results.readerId = await readerTh.getAttribute('data-reader');
  await readerTh.click();
  await page.waitForTimeout(150);
  results.reader = await snapshot();
  if (results.reader.closeCount) await closeDrill();
  results.readerClosed = await snapshot();

  // 3. A non-room row identity cell opens the row drill.
  const rowTh = page.locator('table.matrix-grid tbody th.matrix-grid-identity[data-row-id]:not([data-row-kind="room"])').first();
  results.rowCount = await rowTh.count();
  results.rowId = await rowTh.getAttribute('data-row-id');
  await rowTh.click();
  await page.waitForTimeout(150);
  results.row = await snapshot();
  if (results.row.closeCount) await closeDrill();
  results.rowClosed = await snapshot();

  // 4. The toolbar buttons still mount the full reader/row tables.
  await page.locator('.matrix-drill-actions button', { hasText: 'Reader detail' }).click();
  await page.waitForTimeout(150);
  results.toolbarReader = await snapshot();
  await closeDrill();
  await page.locator('.matrix-drill-actions button', { hasText: 'Row detail' }).click();
  await page.waitForTimeout(150);
  results.toolbarRow = await snapshot();
  await closeDrill();
  results.toolbarClosed = await snapshot();

  results.pageErrors = pageErrors;
  console.log('__RESULT__' + JSON.stringify(results));
  await browser.close();
})().catch(e => { console.error('SCRIPT_FAIL', e); process.exit(2); });
"""


def test_matrix_drill_mounts_for_cell_reader_row_and_toolbar() -> None:
    """Clicking a cell, a reader header, a row or the toolbar mounts the drill."""
    if _PW is None:
        pytest.skip("Playwright / Chromium not available; browser e2e is optional")
    result = _run_script(_DRILL_SCRIPT, _API)
    assert not result["pageErrors"], result["pageErrors"]
    assert result["cellCount"] >= 1, "fixture should publish at least one cell button"

    # Cell drill.
    cell = result["cell"]
    assert cell["present"] and not cell["hidden"] and cell["visible"], cell
    assert cell["cardCount"] == 1 and cell["closeCount"] == 1, cell
    assert "Mapping status" in cell["text"] and "confidence" in cell["text"].lower(), cell
    assert result["cellClosed"]["hidden"] is True

    # Cell drill title: human label in its own case (never forced uppercase),
    # raw ids only as a quiet secondary line.
    assert cell["titleTransform"] == "none", cell

    # Reader drill from the leaf header.
    reader = result["reader"]
    assert reader["present"] and not reader["hidden"] and reader["visible"], reader
    assert reader["closeCount"] == 1, reader
    assert "Reader drill-down" in reader["text"], reader
    # dev.18: raw ids are hidden by default; the human column label leads and
    # the raw id stays in the DOM (title/main hidden span) until Raw IDs is on.
    assert "Reader · " in reader["text"], reader
    assert result["readerId"] and result["readerId"].lower() not in reader["text"].lower(), reader
    assert reader["rawHidden"] >= 1, reader
    assert reader["titleTransform"] == "none", reader
    assert reader["drillThTransform"] == "none", reader
    assert result["readerClosed"]["hidden"] is True

    # Row drill from the row identity cell.
    row = result["row"]
    assert row["present"] and not row["hidden"] and row["visible"], row
    assert row["closeCount"] == 1, row
    assert "Row drill-down" in row["text"], row
    assert result["rowId"].lower() not in row["text"].lower(), row
    assert row["rawHidden"] >= 1, row
    assert row["titleTransform"] == "none", row
    assert "(" + result["rowId"].lower() + ")" not in row["text"].lower(), row
    assert result["rowClosed"]["hidden"] is True

    # Toolbar buttons open the full lists and Close hides the host again.
    assert "Reader drill-down" in result["toolbarReader"]["text"]
    assert "Reader detail" not in result["toolbarReader"]["text"]
    assert "Row drill-down" in result["toolbarRow"]["text"]
    assert result["toolbarClosed"]["hidden"] is True


_NAV_SCRIPT = r"""
const { chromium } = require('playwright');
const fs = require('fs');
const [exe, payloadPath, ingress, width, height] = process.argv.slice(1);
const bundle = JSON.parse(fs.readFileSync(payloadPath, 'utf8'));
const html = bundle.html;
const api = bundle.api;
const modules = bundle.modules;
(async () => {
  const browser = await chromium.launch({ executablePath: exe, headless: true, args: ['--no-sandbox'] });
  const page = await browser.newPage({ viewport: { width: Number(width), height: Number(height) } });
  const pageErrors = [];
  page.on('pageerror', e => pageErrors.push(e.message));
  await page.route('**/api/v1/**', route => {
    const pathname = new URL(route.request().url()).pathname;
    const key = pathname.slice(pathname.lastIndexOf('/api/v1') + '/api/v1'.length);
    if (!(key in api)) return route.fulfill({ status: 404, contentType: 'application/json', body: '{}' });
    return route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(api[key]) });
  });
  for (const [name, source] of Object.entries(modules)) {
    await page.route('http://panel.test' + ingress + 'ui/' + name, route =>
      route.fulfill({ status: 200, contentType: 'text/javascript', body: source }));
  }
  await page.route('http://panel.test' + ingress, route =>
    route.fulfill({ status: 200, contentType: 'text/html', body: html }));
  await page.goto('http://panel.test' + ingress, { waitUntil: 'domcontentloaded' });
  await page.waitForTimeout(300);

  const details = page.locator('nav.nav details.nav-advanced');
  const summary = details.locator('summary');
  const links = page.locator('nav.nav .nav-advanced-links a');
  const state = async () => ({
    open: await details.getAttribute('open') !== null,
    visibleLinks: await links.evaluateAll((els) => els.filter((e) => e.checkVisibility()).map((e) => e.dataset.nav)),
    summaryVisible: await summary.isVisible(),
    docOverflow: await page.evaluate(() => document.documentElement.scrollWidth > window.innerWidth),
    navHeight: (await page.locator('nav.nav').boundingBox()).height,
  });
  const out = { initial: await state() };
  await summary.click();
  await page.waitForTimeout(120);
  out.opened = await state();
  await summary.click();
  await page.waitForTimeout(120);
  out.closedAgain = await state();
  // Matrix is primary: a deep link to it renders a visible primary link and
  // leaves Advanced closed.  Diagnostics opens Advanced; going back to Matrix
  // or another primary tab closes it again.
  await page.evaluate(() => { location.hash = '#/matrix'; });
  await page.waitForTimeout(500);
  const matrixLink = page.locator('nav.nav [data-nav="matrix"]');
  out.deepMatrix = {
    ...(await state()),
    matrixVisible: await matrixLink.isVisible(),
    matrixCurrent: await matrixLink.getAttribute('aria-current'),
  };
  await page.evaluate(() => { location.hash = '#/diagnostics'; });
  await page.waitForTimeout(400);
  out.deepDiagnostics = await state();
  await page.evaluate(() => { location.hash = '#/devices'; });
  await page.waitForTimeout(400);
  out.backPrimary = await state();
  out.pageErrors = pageErrors;
  console.log('__RESULT__' + JSON.stringify(out));
  await browser.close();
})().catch(e => { console.error('SCRIPT_FAIL', e); process.exit(2); });
"""


def _run_nav_script(api: dict, *, width: int, height: int) -> dict:
    node, playwright_dir, exe = _PW
    index_html = (UI_DIR / "index.html").read_text(encoding="utf-8")
    css = (UI_DIR / "app.css").read_text(encoding="utf-8")
    matrix_css = (UI_DIR / "matrix.css").read_text(encoding="utf-8")
    ingress = "/api/hassio_ingress/fake-token/"
    html = (
        index_html.replace('<link rel="stylesheet" href="ui/app.css">', f"<style>{css}</style>")
        .replace('<link rel="stylesheet" href="ui/matrix.css">', f"<style>{matrix_css}</style>")
        .replace('<script type="module" src="ui/main.js"></script>',
                 f'<script type="module" src="{ingress}ui/main.js"></script>')
    )
    modules = {p.name: p.read_text(encoding="utf-8") for p in UI_DIR.glob("*.js")}
    with tempfile.TemporaryDirectory(prefix="wm-nav-") as tmp:
        payload_path = Path(tmp) / "bundle.json"
        payload_path.write_text(
            json.dumps({"html": html, "api": api, "modules": modules}),
            encoding="utf-8",
        )
        completed = subprocess.run(
            [node, "-e", _NAV_SCRIPT, exe, str(payload_path), ingress,
             str(width), str(height)],
            capture_output=True,
            text=True,
            env={"NODE_PATH": playwright_dir, "PATH": "/usr/bin:/bin:/usr/local/bin"},
            timeout=60,
        )
    assert completed.returncode == 0, f"browser script failed: {completed.stderr}"
    return json.loads(completed.stdout.split("__RESULT__", 1)[1].strip().splitlines()[0])


def test_advanced_nav_disclosure_collapses_opens_and_survives_deep_links() -> None:
    """Defect A: Advanced summary toggles the links at desktop and phone widths."""
    if _PW is None:
        pytest.skip("Playwright / Chromium not available; browser e2e is optional")
    for width, height in ((1440, 900), (390, 844)):
        result = _run_nav_script(_API, width=width, height=height)
        assert not result["pageErrors"], (width, result["pageErrors"])
        assert result["initial"]["open"] is False, (width, result["initial"])
        assert result["initial"]["summaryVisible"] is True, (width, result["initial"])
        assert result["initial"]["visibleLinks"] == [], (width, result["initial"])
        assert result["initial"]["docOverflow"] is False, (width, result["initial"])
        assert result["opened"]["open"] is True, (width, result["opened"])
        assert result["opened"]["visibleLinks"] == ["diagnostics", "debug"], (
            width, result["opened"])
        assert result["closedAgain"]["open"] is False, (width, result["closedAgain"])
        assert result["closedAgain"]["visibleLinks"] == [], (width, result["closedAgain"])
        assert result["deepMatrix"]["open"] is False, (width, result["deepMatrix"])
        assert result["deepMatrix"]["matrixVisible"] is True, (width, result["deepMatrix"])
        assert result["deepMatrix"]["matrixCurrent"] == "page", (width, result["deepMatrix"])
        assert result["deepDiagnostics"]["open"] is True, (width, result["deepDiagnostics"])
        assert result["deepDiagnostics"]["visibleLinks"] == ["diagnostics", "debug"], (
            width, result["deepDiagnostics"])
        assert result["backPrimary"]["open"] is False, (width, result["backPrimary"])
        assert result["backPrimary"]["visibleLinks"] == [], (width, result["backPrimary"])


_POLL_SCRIPT = r"""
const { chromium } = require('playwright');
const fs = require('fs');
const [exe, payloadPath, ingress] = process.argv.slice(1);
const bundle = JSON.parse(fs.readFileSync(payloadPath, 'utf8'));
const html = bundle.html;
const api = bundle.api;
const modules = bundle.modules;
(async () => {
  const browser = await chromium.launch({ executablePath: exe, headless: true, args: ['--no-sandbox'] });
  const page = await browser.newPage({ viewport: { width: 780, height: 800 } });
  const pageErrors = [];
  page.on('pageerror', e => pageErrors.push(e.message));
  let matrixFetches = 0;
  let currentVersion = api['/status'].mapping_version_id;
  await page.addInitScript(() => { window.__WM_MATRIX_POLL_MS = 120; });
  await page.route('**/api/v1/**', route => {
    const pathname = new URL(route.request().url()).pathname;
    const key = pathname.slice(pathname.lastIndexOf('/api/v1') + '/api/v1'.length);
    if (key === '/matrix') matrixFetches += 1;
    const payload = key === '/status'
      ? { ...api[key], mapping_version_id: currentVersion }
      : api[key];
    if (payload === undefined) return route.fulfill({ status: 404, body: '{}' });
    return route.fulfill({ status: 200, contentType: 'application/json',
                           body: JSON.stringify(payload) });
  });
  for (const [name, source] of Object.entries(modules)) {
    await page.route('http://panel.test' + ingress + 'ui/' + name, route =>
      route.fulfill({ status: 200, contentType: 'text/javascript', body: source }));
  }
  await page.route('http://panel.test' + ingress, route =>
    route.fulfill({ status: 200, contentType: 'text/html', body: html }));
  // Start directly on the Matrix route: the Overview renders first on the
  // default route and fetches /matrix once for its summary card, which is not
  // a Matrix-view refetch.
  await page.goto('http://panel.test' + ingress + '#/matrix', { waitUntil: 'domcontentloaded' });
  await page.waitForTimeout(600);
  const unchanged = matrixFetches;
  // Simulate a mapping-version bump; the next poll must refetch exactly once.
  currentVersion = 'map-8';
  await page.waitForTimeout(600);
  const changed = matrixFetches;
  console.log('__RESULT__' + JSON.stringify({ unchanged, changed, pageErrors }));
  await browser.close();
})().catch(e => { console.error('SCRIPT_FAIL', e); process.exit(2); });
"""


def test_matrix_polls_status_and_refetches_only_on_version_change() -> None:
    """Polling /status must not refetch /matrix until the version changes."""
    if _PW is None:
        pytest.skip("Playwright / Chromium not available; browser e2e is optional")
    node, playwright_dir, exe = _PW
    index_html = (UI_DIR / "index.html").read_text(encoding="utf-8")
    css = (UI_DIR / "app.css").read_text(encoding="utf-8")
    matrix_css = (UI_DIR / "matrix.css").read_text(encoding="utf-8")
    ingress = "/api/hassio_ingress/fake-token/"
    html = (
        index_html.replace('<link rel="stylesheet" href="ui/app.css">', f"<style>{css}</style>")
        .replace('<link rel="stylesheet" href="ui/matrix.css">', f"<style>{matrix_css}</style>")
        .replace('<script type="module" src="ui/main.js"></script>',
                 f'<script type="module" src="{ingress}ui/main.js"></script>')
    )
    modules = {p.name: p.read_text(encoding="utf-8") for p in UI_DIR.glob("*.js")}
    with tempfile.TemporaryDirectory(prefix="wm-poll-") as tmp:
        payload_path = Path(tmp) / "bundle.json"
        payload_path.write_text(
            json.dumps({"html": html, "api": _API, "modules": modules}),
            encoding="utf-8",
        )
        completed = subprocess.run(
            [node, "-e", _POLL_SCRIPT, exe, str(payload_path), ingress],
            capture_output=True,
            text=True,
            env={"NODE_PATH": playwright_dir, "PATH": "/usr/bin:/bin:/usr/local/bin"},
            timeout=60,
        )
    assert completed.returncode == 0, f"browser script failed: {completed.stderr}"
    result = json.loads(completed.stdout.split("__RESULT__", 1)[1].strip().splitlines()[0])
    assert result["unchanged"] == 1, f"unchanged version refetched: {result}"
    assert result["changed"] == 2, f"version change did not refetch exactly once: {result}"
    assert not result["pageErrors"], result["pageErrors"]


# --------------------------------------------------------------------------- #
# C/D + F + G — bounded layout on the real dev.10 v3 payloads (320px and up)
# --------------------------------------------------------------------------- #

_LIVE_1224 = REPO_ROOT / "tests" / "fixtures" / "v3_live_2026-12-24"


def _live_1224() -> dict:
    names = ("health", "status", "snapshot", "devices", "matrix", "endpoints",
             "residuals", "quality", "diagnostics", "topology_tree", "topology_v3")
    data = {n: json.loads((_LIVE_1224 / f"{n}.json").read_text(encoding="utf-8")) for n in names}
    # The live engine serves /matrix/rows/{id} for each load row; build those
    # row details from the captured matrix cells so the detail fetches the
    # same shapes it did on the live install.
    for row_id in ("dev_auto_exterior_soffit_east",
                   "dev_auto_basement_bathroom_basement_bathroom_toilet_pot_lights"):
        cells = [c for c in data["matrix"]["cells"] if c.get("row_id") == row_id]
        data[f"/matrix/rows/{row_id}"] = {
            "row_id": row_id, "kind": "device", "operating_state": None,
            "observed_readers": sorted({c["reader_id"] for c in cells}),
            "mapping_history": [], "cells": cells,
        }
    return data


_LAYOUT_SCRIPT = r"""
const { chromium } = require('playwright');
const fs = require('fs');
const [exe, payloadPath, ingress, hash, width, height] = process.argv.slice(1);
const bundle = JSON.parse(fs.readFileSync(payloadPath, 'utf8'));
const html = bundle.html;
const api = bundle.api;
const modules = bundle.modules;
(async () => {
  const browser = await chromium.launch({ executablePath: exe, headless: true, args: ['--no-sandbox'] });
  const page = await browser.newPage({ viewport: { width: Number(width), height: Number(height) } });
  const pageErrors = [];
  page.on('pageerror', e => pageErrors.push(e.message));
  const consoleErrors = [];
  page.on('console', m => { if (m.type() === 'error') consoleErrors.push(m.text()); });
  await page.route('**/api/v1/**', route => {
    const pathname = new URL(route.request().url()).pathname;
    const key = pathname.slice(pathname.lastIndexOf('/api/v1') + '/api/v1'.length);
    if (!(key in api) || api[key] === null) {
      return route.fulfill({ status: 404, contentType: 'application/json',
        body: JSON.stringify({ error: 'not_found', detail: 'Not Found', retryable: false }) });
    }
    return route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(api[key]) });
  });
  for (const [name, source] of Object.entries(modules)) {
    await page.route('http://panel.test' + ingress + 'ui/' + name, route =>
      route.fulfill({ status: 200, contentType: 'text/javascript', body: source }));
  }
  await page.route('http://panel.test' + ingress, route =>
    route.fulfill({ status: 200, contentType: 'text/html', body: html }));
  await page.goto('http://panel.test' + ingress + hash, { waitUntil: 'domcontentloaded' });
  await page.waitForTimeout(900);
  const overflow = await page.evaluate(() => {
    const doc = document.documentElement;
    const view = document.getElementById('view');
    const wide = [];
    for (const el of document.querySelectorAll('#view *')) {
      const r = el.getBoundingClientRect();
      if (r.width > 0 && r.right > window.innerWidth + 1) {
        // A table inside a .table-wrap may be wider than the pane by design;
        // the wrapper must clip/scroll it.
        const wrap = el.closest('.table-wrap');
        if (!wrap) {
          wide.push({ cls: el.className || el.tagName, right: Math.round(r.right), sw: el.scrollWidth });
        }
      }
    }
    const wraps = [...document.querySelectorAll('.table-wrap')].map((w) => ({
      cls: w.className,
      clientW: w.clientWidth,
      scrollW: w.scrollWidth,
      right: Math.round(w.getBoundingClientRect().right),
      overflowX: getComputedStyle(w).overflowX,
    }));
    return {
      docOverflow: doc.scrollWidth > window.innerWidth,
      bodyOverflow: document.body.scrollWidth > window.innerWidth,
      viewScrollW: view ? view.scrollWidth : null,
      viewClientW: view ? view.clientWidth : null,
      wide,
      wraps,
      height: doc.scrollHeight,
      h1: (document.querySelector('#view h1') || {}).textContent || null,
    };
  });
  const text = await page.locator('#view').innerText();
  console.log('__RESULT__' + JSON.stringify({
    ...overflow,
    text: text.slice(0, 4000),
    pageErrors,
    consoleErrors,
  }));
  await browser.close();
})().catch(e => { console.error('SCRIPT_FAIL', e); process.exit(2); });
"""


def _run_layout(api: dict, hash_url: str, *, width: int, height: int = 844) -> dict:
    node, playwright_dir, exe = _PW
    index_html = (UI_DIR / "index.html").read_text(encoding="utf-8")
    css = (UI_DIR / "app.css").read_text(encoding="utf-8")
    matrix_css = (UI_DIR / "matrix.css").read_text(encoding="utf-8")
    ingress = "/api/hassio_ingress/fake-token/"
    html = (
        index_html.replace('<link rel="stylesheet" href="ui/app.css">', f"<style>{css}</style>")
        .replace('<link rel="stylesheet" href="ui/matrix.css">', f"<style>{matrix_css}</style>")
        .replace('<script type="module" src="ui/main.js"></script>',
                 f'<script type="module" src="{ingress}ui/main.js"></script>')
    )
    modules = {p.name: p.read_text(encoding="utf-8") for p in UI_DIR.glob("*.js")}
    import tempfile

    with tempfile.TemporaryDirectory(prefix="wm-layout-") as tmp:
        payload_path = Path(tmp) / "bundle.json"
        payload_path.write_text(
            json.dumps({"html": html, "api": api, "modules": modules}),
            encoding="utf-8",
        )
        completed = subprocess.run(
            [node, "-e", _LAYOUT_SCRIPT, exe, str(payload_path),
             ingress, hash_url, str(width), str(height)],
            capture_output=True,
            text=True,
            env={"NODE_PATH": playwright_dir, "PATH": "/usr/bin:/bin:/usr/local/bin"},
            timeout=60,
        )
    assert completed.returncode == 0, f"browser script failed: {completed.stderr}"
    return json.loads(completed.stdout.split("__RESULT__", 1)[1].strip().splitlines()[0])


def test_device_detail_is_bounded_at_320px_and_scrolls_tables_internally() -> None:
    """Defect C/D: the sidebar table (594 px) overflowed a 320 px viewport.

    The detail's table wrappers stay inside the viewport and scroll inside
    themselves; no element pushes the document wider than the screen.
    """
    if _PW is None:
        pytest.skip("Playwright / Chromium not available; browser e2e is optional")
    live = _live_1224()
    api = {
        "/health": live["health"],
        "/status": live["status"],
        "/snapshot": live["snapshot"],
        "/devices": live["devices"],
        "/matrix": live["matrix"],
        "/endpoints": live["endpoints"],
        "/residuals": live["residuals"],
        "/diagnostics": live["diagnostics"],
        "/quality": live["quality"],
        "/matrix/rows/dev_auto_exterior_soffit_east": live["/matrix/rows/dev_auto_exterior_soffit_east"],
        "/matrix/rows/dev_auto_basement_bathroom_basement_bathroom_toilet_pot_lights":
            live["/matrix/rows/dev_auto_basement_bathroom_basement_bathroom_toilet_pot_lights"],
    }
    sof = _run_layout(api, "#/device/dev_auto_exterior_soffit_east", width=320)
    assert not sof["pageErrors"], sof["pageErrors"]
    assert sof["h1"] == "Soffit East", sof["h1"]
    assert "dev_auto_exterior_soffit_east" not in sof["text"]
    assert sof["docOverflow"] is False, sof["wide"][:5]
    assert sof["bodyOverflow"] is False, sof["wide"][:5]
    assert sof["wide"] == [], sof["wide"][:5]
    assert sof["wraps"], "the observed-by-readers / history tables must render"
    assert all(w["right"] <= 321 for w in sof["wraps"]), sof["wraps"]
    assert all(w["overflowX"] in ("auto", "scroll") for w in sof["wraps"]), sof["wraps"]
    assert "upper bound unknown" in sof["text"]
    assert "not yet an estimate (insufficient evidence)" in sof["text"]

    none = _run_layout(api, "#/device/dev_auto_basement_bathroom_basement_bathroom_toilet_pot_lights", width=320)
    assert not none["pageErrors"], none["pageErrors"]
    assert none["docOverflow"] is False, none["wide"][:5]
    assert none["wide"] == [], none["wide"][:5]
    assert "No matrix cell for this load yet" in none["text"]
    assert "reason not reported" not in none["text"]
    assert "dev_auto_basement_bathroom_basement_bathroom_toilet_pot_lights" not in none["text"]
    assert none["h1"] == "Master Ensuite Bathroom Toilet Pot Lights", none["h1"]



_OVERVIEW_PAGE_SCRIPT = r"""
const { chromium } = require('playwright');
const fs = require('fs');
const [exe, payloadPath, ingress, width, height] = process.argv.slice(1);
const bundle = JSON.parse(fs.readFileSync(payloadPath, 'utf8'));
const html = bundle.html;
const api = bundle.api;
const modules = bundle.modules;
(async () => {
  const browser = await chromium.launch({ executablePath: exe, headless: true, args: ['--no-sandbox'] });
  const page = await browser.newPage({ viewport: { width: Number(width), height: Number(height) } });
  const pageErrors = [];
  page.on('pageerror', e => pageErrors.push(e.message));
  await page.route('**/api/v1/**', route => {
    const pathname = new URL(route.request().url()).pathname;
    const key = pathname.slice(pathname.lastIndexOf('/api/v1') + '/api/v1'.length);
    if (!(key in api) || api[key] === null) {
      return route.fulfill({ status: 404, contentType: 'application/json',
        body: JSON.stringify({ error: 'not_found', detail: 'Not Found', retryable: false }) });
    }
    return route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(api[key]) });
  });
  for (const [name, source] of Object.entries(modules)) {
    await page.route('http://panel.test' + ingress + 'ui/' + name, route =>
      route.fulfill({ status: 200, contentType: 'text/javascript', body: source }));
  }
  await page.route('http://panel.test' + ingress, route =>
    route.fulfill({ status: 200, contentType: 'text/html', body: html }));
  await page.goto('http://panel.test' + ingress + '#/overview', { waitUntil: 'domcontentloaded' });
  await page.waitForTimeout(900);
  const snap = () => page.evaluate(() => {
    const card = [...document.querySelectorAll('#view section.card')]
      .find((c) => (c.querySelector('.card-head h2') || {}).textContent === 'Residual by reader');
    const rows = card ? [...card.querySelectorAll('.v3-number-row')] : [];
    // A closed <details> keeps its content in the DOM (scrollHeight) but clips
    // it from layout: a row counts as shown only when its box intersects the
    // card's visible clip rect.
    const details = card ? card.querySelector('details.more-rows') : null;
    const clip = details ? details.getBoundingClientRect() : null;
    const shown = (r) => {
      const b = r.getBoundingClientRect();
      if (b.height <= 0) return false;
      if (!clip || !details.contains(r)) return true;
      const limit = details.open ? clip.bottom : Math.min(clip.bottom, clip.top + clip.height);
      return b.top < limit && b.bottom > clip.top;
    };
    const visible = rows.filter(shown).length;
    const openRows = details && details.open
      ? [...details.querySelectorAll('.v3-number-row')].filter(shown).length : 0;
    const stats = [...document.querySelectorAll('#view .card.stat')].map((c) => {
      const label = (c.querySelector('.stat-label') || {}).textContent || '';
      const val = c.querySelector('.stat-value');
      const units = val ? [...val.querySelectorAll('.unit')].map((u) => u.textContent) : [];
      return { label, value: val ? val.textContent : '', units };
    });
    const decomp = [...document.querySelectorAll('#view section.card')]
      .find((c) => (c.querySelector('.card-head h2') || {}).textContent === 'Residual decomposition');
    return {
      cardRows: rows.length,
      visibleRows: visible,
      openRows,
      summary: details && details.querySelector('summary') ? details.querySelector('summary').textContent : '',
      stats,
      decompText: decomp ? decomp.textContent.slice(0, 1500) : '',
      residualCardHeight: card ? Math.round(card.getBoundingClientRect().height) : null,
      docOverflow: document.documentElement.scrollWidth > window.innerWidth,
      height: document.documentElement.scrollHeight,
    };
  });
  const before = await snap();
  if (before.cardRows) {
    await page.evaluate(() => {
      const d = document.querySelector('#view section.card details.more-rows');
      if (d) d.open = true;
    });
    await page.waitForTimeout(50);
  }
  const after = await snap();
  const unknown = before.stats.find((s) => s.label === 'Unknown residual') || null;
  console.log('__RESULT__' + JSON.stringify({
    pageErrors,
    cardRows: before.cardRows,
    visibleRows: before.visibleRows,
    openRows: before.openRows,
    summary: before.summary,
    unknownStat: unknown ? { value: unknown.value, units: unknown.units } : null,
    decompText: before.decompText,
    docOverflow: before.docOverflow,
    height: before.height,
    residualCardHeight: before.residualCardHeight,
    afterOpen: { rows: after.cardRows, visibleRows: after.visibleRows },
  }));
  await browser.close();
})().catch(e => { console.error('SCRIPT_FAIL', e); process.exit(2); });
"""


def _run_overview_page(api: dict, *, width: int, height: int = 844) -> dict:
    import tempfile
    node, playwright_dir, exe = _PW
    index_html = (UI_DIR / "index.html").read_text(encoding="utf-8")
    css = (UI_DIR / "app.css").read_text(encoding="utf-8")
    matrix_css = (UI_DIR / "matrix.css").read_text(encoding="utf-8")
    ingress = "/api/hassio_ingress/fake-token/"
    html = (
        index_html.replace('<link rel="stylesheet" href="ui/app.css">', f"<style>{css}</style>")
        .replace('<link rel="stylesheet" href="ui/matrix.css">', f"<style>{matrix_css}</style>")
        .replace('<script type="module" src="ui/main.js"></script>',
                 f'<script type="module" src="{ingress}ui/main.js"></script>')
    )
    modules = {p.name: p.read_text(encoding="utf-8") for p in UI_DIR.glob("*.js")}
    with tempfile.TemporaryDirectory(prefix="wm-overview-") as tmp:
        payload_path = Path(tmp) / "bundle.json"
        payload_path.write_text(
            json.dumps({"html": html, "api": api, "modules": modules}),
            encoding="utf-8",
        )
        completed = subprocess.run(
            [node, "-e", _OVERVIEW_PAGE_SCRIPT, exe, str(payload_path),
             ingress, str(width), str(height)],
            capture_output=True,
            text=True,
            env={"NODE_PATH": playwright_dir, "PATH": "/usr/bin:/bin:/usr/local/bin"},
            timeout=60,
        )
    assert completed.returncode == 0, f"browser script failed: {completed.stderr}"
    return json.loads(completed.stdout.split("__RESULT__", 1)[1].strip().splitlines()[0])


def test_overview_reader_residuals_are_bounded_until_opened(live: dict[str, dict] | None = None) -> None:
    """Defect E: the 43-row "Residual by reader" list drove a 6.7k–12k px page.

    Only readers with a published residual render (30 on the live payload), six
    inline, the remaining 24 behind a closed native disclosure; opening it shows
    them.  On mobile the Overview stays inside the viewport width.
    """
    if _PW is None:
        pytest.skip("Playwright / Chromium not available; browser e2e is optional")
    live = _live_1224()
    api = {
        "/health": live["health"],
        "/status": live["status"],
        "/snapshot": live["snapshot"],
        "/devices": live["devices"],
        "/matrix": live["matrix"],
        "/endpoints": live["endpoints"],
        "/residuals": live["residuals"],
        "/diagnostics": live["diagnostics"],
        "/quality": live["quality"],
    }
    result = _run_overview_page(api, width=390)
    assert not result["pageErrors"], result["pageErrors"]
    assert result["docOverflow"] is False, result["wide"][:5]
    assert result["cardRows"] == 30, result["cardRows"]
    assert result["visibleRows"] == 6, result["visibleRows"]
    assert result["openRows"] == 0, result["openRows"]
    assert result["summary"].startswith("Show all 30"), result["summary"]
    assert result["unknownStat"] == {"value": "—", "units": []}, result["unknownStat"]
    # Opening the disclosure reveals the remaining rows.
    assert result["afterOpen"]["rows"] == 30, result["afterOpen"]
    assert result["afterOpen"]["visibleRows"] == 30, result["afterOpen"]
    # The reader-residual card itself stays short (6 rows + a summary row),
    # no longer the ~30-row list that drove the page height.
    assert result["residualCardHeight"] < 900, result["residualCardHeight"]
    assert result["height"] < 10000, result["height"]

    # The desktop height stays bounded too and the decomposition names readers.
    desktop = _run_overview_page(api, width=1440)
    assert not desktop["pageErrors"], desktop["pageErrors"]
    assert desktop["docOverflow"] is False
    assert desktop["cardRows"] == 30
    assert desktop["residualCardHeight"] < 900, desktop["residualCardHeight"]
    assert "Refoss main panel kitchen plug CT1" in desktop["decompText"], desktop["decompText"][:400]


_F_MATRIX_SCRIPT = r"""
const { chromium } = require('playwright');
const fs = require('fs');
const [exe, payloadPath, ingress, width, height] = process.argv.slice(1);
const bundle = JSON.parse(fs.readFileSync(payloadPath, 'utf8'));
const { html, api, modules } = bundle;
(async () => {
  const browser = await chromium.launch({ executablePath: exe, headless: true, args: ['--no-sandbox'] });
  const page = await browser.newPage({ viewport: { width: Number(width), height: Number(height) } });
  const pageErrors = [];
  page.on('pageerror', e => pageErrors.push(e.message));
  await page.route('**/api/v1/**', route => {
    const pathname = new URL(route.request().url()).pathname;
    const key = pathname.slice(pathname.lastIndexOf('/api/v1') + '/api/v1'.length);
    if (!(key in api) || api[key] === null) {
      return route.fulfill({ status: 404, contentType: 'application/json',
        body: JSON.stringify({ error: 'not_found', detail: 'Not Found', retryable: false }) });
    }
    return route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(api[key]) });
  });
  for (const [name, source] of Object.entries(modules)) {
    await page.route('http://panel.test' + ingress + 'ui/' + name, route =>
      route.fulfill({ status: 200, contentType: 'text/javascript', body: source }));
  }
  await page.route('http://panel.test' + ingress, route =>
    route.fulfill({ status: 200, contentType: 'text/html', body: html }));
  await page.goto('http://panel.test' + ingress + '#/matrix', { waitUntil: 'domcontentloaded' });
  await page.waitForTimeout(900);
  const layout = await page.evaluate(() => {
    const wrap = document.querySelector('.matrix-grid-wrap');
    const table = document.querySelector('table.matrix-grid');
    const l1 = [...document.querySelectorAll('table.matrix-grid thead th')]
      .find((th) => th.dataset && th.dataset.kind === 'reader' && th.dataset.reader === 'refoss_main_panel_l1');
    const ident = document.querySelector('table.matrix-grid tbody th.matrix-grid-identity');
    const identStyle = ident ? getComputedStyle(ident) : null;
    const l1Style = l1 ? getComputedStyle(l1) : null;
    const label = l1 ? l1.querySelector('.matrix-hdr-label') : null;
    const raw = l1 ? l1.querySelector('.matrix-hdr-raw') : null;
    const skew = document.querySelector('.matrix-provenance-skew');
    const leaves = [...document.querySelectorAll('table.matrix-grid thead th')]
      .filter((th) => th.dataset && th.dataset.kind === 'reader');
    const cellSkews = [...document.querySelectorAll('.matrix-cell-skew')];
    const bodyRows = [...document.querySelectorAll('table.matrix-grid tbody tr')]
      .filter((tr) => !tr.hidden);
    const rowHeights = bodyRows.slice(0, 20).map((tr) => Math.round(tr.getBoundingClientRect().height));
    const nowHead = document.querySelector('table.matrix-grid thead th.matrix-grid-now-head');
    const nowCell = document.querySelector('table.matrix-grid tbody td.matrix-grid-now');
    const rawVisible = raw ? Boolean(raw.checkVisibility ? raw.checkVisibility() : raw.getClientRects().length) : null;
    const skewBadge = skew ? skew.querySelector('.badge') : null;
    const skewDetails = skew ? skew.querySelector('details') : null;
    const lede = document.querySelector('#view .page-head .lede');
    const foot = document.querySelector('#view .card-foot');
    return {
      wrap: wrap ? {
        clientW: wrap.clientWidth, scrollW: wrap.scrollWidth,
        overflowX: getComputedStyle(wrap).overflowX, overflowY: getComputedStyle(wrap).overflowY,
        maxH: getComputedStyle(wrap).maxHeight, wrapH: Math.round(wrap.getBoundingClientRect().height),
        right: Math.round(wrap.getBoundingClientRect().right),
      } : null,
      tableW: table ? table.scrollWidth : null,
      tableLayout: table ? getComputedStyle(table).tableLayout : null,
      leafCount: leaves.length,
      maxLeafW: leaves.length ? Math.max(...leaves.map((th) => th.getBoundingClientRect().width)) : null,
      firstReaderVisible: (() => {
        const first = leaves[0];
        if (!first || !wrap || !ident) return null;
        const fr = first.getBoundingClientRect();
        const ir = ident.getBoundingClientRect();
        const wr = wrap.getBoundingClientRect();
        return Math.max(0, Math.round(Math.min(fr.right, wr.right) - Math.max(fr.left, wr.left, ir.right)));
      })(),
      l1Label: label ? label.textContent : null,
      l1Raw: raw ? raw.textContent : null,
      l1RawDisplay: raw ? getComputedStyle(raw).display : null,
      l1RawVisible: rawVisible,
      labelWhiteSpace: label ? getComputedStyle(label).whiteSpace : null,
      labelOverflow: label ? getComputedStyle(label).textOverflow : null,
      l1Transform: l1Style ? l1Style.textTransform : null,
      identSticky: identStyle ? identStyle.position : null,
      identLeft: identStyle ? identStyle.left : null,
      identWidth: ident ? Math.round(ident.getBoundingClientRect().width) : null,
      nowVisible: Boolean(nowHead && nowHead.checkVisibility({ visibilityProperty: true }))
        || Boolean(nowCell && nowCell.checkVisibility({ visibilityProperty: true })),
      nowWidth: nowCell ? Math.round(nowCell.getBoundingClientRect().width) : null,
      rowHeights,
      skewText: skew ? skew.textContent : null,
      skewVisibleText: skew ? skew.innerText : null,
      skewBadgeText: skewBadge ? skewBadge.innerText : null,
      skewDetailsOpen: skewDetails ? skewDetails.open === true : null,
      ledeText: lede ? lede.textContent : null,
      footText: foot ? foot.textContent : null,
      cellSkews: cellSkews.length,
      docOverflow: document.documentElement.scrollWidth > window.innerWidth,
      height: document.documentElement.scrollHeight,
    };
  });
  // Scroll the grid horizontally and check the identity column stays put.
  await page.evaluate(() => { const w = document.querySelector('.matrix-grid-wrap'); if (w) w.scrollLeft = 600; });
  await page.waitForTimeout(80);
  const afterScroll = await page.evaluate(() => {
    const ident = document.querySelector('table.matrix-grid tbody th.matrix-grid-identity');
    const wrap = document.querySelector('.matrix-grid-wrap');
    // Probe while the header row is inside the viewport (elementFromPoint
    // returns null outside it), then scroll the pane horizontally.
    if (wrap && wrap.scrollIntoView) wrap.scrollIntoView({ block: 'center' });
    if (wrap) wrap.scrollLeft = 600;
    // A probe point on the first reader header column that is actually
    // visible to the right of the pinned identity column: it must hit that
    // reader header, never the sticky "Now" column overlapping it.
    let probe = null;
    if (wrap && ident) {
      const ir = ident.getBoundingClientRect();
      const wr = wrap.getBoundingClientRect();
      const readerTh = [...document.querySelectorAll('table.matrix-grid thead th')]
        .find((th) => {
          if (!th.dataset || th.dataset.kind !== 'reader') return false;
          const r = th.getBoundingClientRect();
          return r.right > ir.right + 6 && r.left < wr.right - 6;
        });
      if (readerTh) {
        const rr = readerTh.getBoundingClientRect();
        const x = Math.max(rr.left, ir.right) + 12;
        const y = rr.top + rr.height / 2;
        const hit = document.elementFromPoint(x, y);
        const hitTh = hit && hit.closest ? hit.closest('thead th') : null;
        probe = {
          x: Math.round(x), y: Math.round(y),
          expected: readerTh.dataset.reader || null,
          hitTag: hit ? hit.tagName : null,
          hitClass: hit ? String(hit.className || '') : null,
          hitReader: hitTh && hitTh.dataset ? hitTh.dataset.reader || null : null,
          hitNow: Boolean(hit && hit.closest && hit.closest('th.matrix-grid-now-head')),
        };
      }
    }
    return {
      identLeft: ident ? Math.round(ident.getBoundingClientRect().left) : null,
      wrapLeft: wrap ? Math.round(wrap.getBoundingClientRect().left) : null,
      scrollLeft: wrap ? wrap.scrollLeft : null,
      probe,
    };
  });
  // Open the first cell's drill: human title, named unknown bound, skew note.
  await page.evaluate(() => {
    const w = document.querySelector('.matrix-grid-wrap');
    if (w) w.scrollLeft = 0;
    const btn = document.querySelector('.matrix-cell-btn');
    if (btn) btn.click();
  });
  await page.waitForTimeout(300);
  const drill = await page.evaluate(() => {
    const host = document.getElementById('matrix-drill-host');
    const main = host.querySelector('.matrix-drill-title-main');
    const raw = host.querySelector('.matrix-drill-title-raw');
    const title = host.querySelector('.matrix-drill-title');
    const topbar = document.querySelector('.topbar').getBoundingClientRect();
    const mainRect = main ? main.getBoundingClientRect() : null;
    const drillTh = host.querySelector('table.data th');
    return {
      title: main ? main.textContent : null,
      raw: raw ? raw.textContent : null,
      text: host.innerText.slice(0, 1600),
      titleTop: mainRect ? Math.round(mainRect.top) : null,
      topbarBottom: Math.round(topbar.bottom),
      viewportH: window.innerHeight,
      titleTransform: title ? getComputedStyle(title).textTransform : null,
      drillThTransform: drillTh ? getComputedStyle(drillTh).textTransform : null,
    };
  });
  console.log('__RESULT__' + JSON.stringify({ layout, afterScroll, drill, pageErrors }));
  await browser.close();
})().catch(e => { console.error('SCRIPT_FAIL', e); process.exit(2); });
"""


def _run_matrix_layout(api: dict, *, width: int, height: int = 844) -> dict:
    import tempfile
    node, playwright_dir, exe = _PW
    index_html = (UI_DIR / "index.html").read_text(encoding="utf-8")
    css = (UI_DIR / "app.css").read_text(encoding="utf-8")
    matrix_css = (UI_DIR / "matrix.css").read_text(encoding="utf-8")
    ingress = "/api/hassio_ingress/fake-token/"
    html = (
        index_html.replace('<link rel="stylesheet" href="ui/app.css">', f"<style>{css}</style>")
        .replace('<link rel="stylesheet" href="ui/matrix.css">', f"<style>{matrix_css}</style>")
        .replace('<script type="module" src="ui/main.js"></script>',
                 f'<script type="module" src="{ingress}ui/main.js"></script>')
    )
    modules = {p.name: p.read_text(encoding="utf-8") for p in UI_DIR.glob("*.js")}
    with tempfile.TemporaryDirectory(prefix="wm-fmatrix-") as tmp:
        payload_path = Path(tmp) / "bundle.json"
        payload_path.write_text(
            json.dumps({"html": html, "api": api, "modules": modules}),
            encoding="utf-8",
        )
        completed = subprocess.run(
            [node, "-e", _F_MATRIX_SCRIPT, exe, str(payload_path),
             ingress, str(width), str(height)],
            capture_output=True, text=True,
            env={"NODE_PATH": playwright_dir, "PATH": "/usr/bin:/bin:/usr/local/bin"},
            timeout=60,
        )
    assert completed.returncode == 0, f"browser script failed: {completed.stderr}"
    return json.loads(completed.stdout.split("__RESULT__", 1)[1].strip().splitlines()[0])


def test_matrix_grid_is_bounded_pinned_humanised_and_explains_skew() -> None:
    """Defect F: an unconstrained 17,119 px grid stretched the page at both widths.

    The grid now scrolls inside a capped wrapper with a pinned identity column,
    fixed reader column widths (no uppercase header, human label + raw id),
    a provenance-skew badge and per-cell skew marker, and the cell drill names
    the unknown upper bound instead of `0.00 W – —`.
    """
    if _PW is None:
        pytest.skip("Playwright / Chromium not available; browser e2e is optional")
    live = _live_1224()
    api = {
        "/health": live["health"],
        "/status": live["status"],
        "/snapshot": live["snapshot"],
        "/devices": live["devices"],
        "/matrix": live["matrix"],
        "/endpoints": live["endpoints"],
        "/residuals": live["residuals"],
        "/diagnostics": live["diagnostics"],
        "/quality": live["quality"],
    }
    for width in (320, 1440):
        result = _run_matrix_layout(api, width=width)
        assert not result["pageErrors"], (width, result["pageErrors"])
        layout = result["layout"]
        assert layout["docOverflow"] is False, (width, layout)
        wrap = layout["wrap"]
        assert wrap["overflowX"] in ("auto", "scroll"), (width, wrap)
        assert wrap["overflowY"] in ("auto", "scroll"), (width, wrap)
        assert wrap["maxH"] not in ("none", ""), (width, wrap)
        assert wrap["right"] <= width + 1, (width, wrap)
        # The table stays wider than its wrapper and scrolls internally, but
        # its width is bounded by the fixed column widths rather than 17k px.
        assert wrap["scrollW"] > wrap["clientW"], (width, wrap)
        assert layout["tableW"] < 8000, (width, layout["tableW"])
        assert layout["tableLayout"] == "fixed", (width, layout["tableLayout"])
        assert layout["leafCount"] == 41, (width, layout["leafCount"])
        assert layout["maxLeafW"] <= 140, (width, layout["maxLeafW"])
        # Headers keep readable case, human label primary and raw id secondary.
        assert layout["l1Label"] == "Refoss main panel L1", (width, layout)
        assert layout["l1Raw"] == "refoss_main_panel_l1", (width, layout)
        assert layout["l1Transform"] == "none", (width, layout["l1Transform"])
        # The identity column is pinned and stays in place after scrolling.
        assert layout["identSticky"] == "sticky", (width, layout)
        assert layout["identLeft"] in ("0px", "0"), (width, layout)
        assert result["afterScroll"]["scrollLeft"] > 0, (width, result["afterScroll"])
        assert abs(result["afterScroll"]["identLeft"] - result["afterScroll"]["wrapLeft"]) <= 2, (
            width, result["afterScroll"])
        # Version skew is flagged once at the top and on each rendered cell.
        assert layout["skewText"] and "23 of 23 cells from older versions" in layout["skewText"], (
            width, layout["skewText"])
        assert "topo-225" in layout["skewText"] and "map-31" in layout["skewText"]
        assert layout["cellSkews"] == 21, (width, layout["cellSkews"])
        # The page is no longer the 17k-wide horizontal overflow.
        assert layout["height"] < 4000, (width, layout["height"])
        # P11: "Raw IDs: off" means raw ids are not rendered visibly under
        # every reader header; the span stays in the DOM for AT-12/auditing.
        assert layout["l1Raw"] == "refoss_main_panel_l1", (width, layout)
        assert layout["l1RawVisible"] is False, (width, layout)
        assert layout["l1RawDisplay"] == "none", (width, layout)
        # The header label stays on one readable line and is clipped with an
        # ellipsis rather than wrapping five lines tall.
        assert layout["labelWhiteSpace"] == "nowrap", (width, layout)
        assert layout["labelOverflow"] == "ellipsis", (width, layout)
        # Desktop rows are compact (48-64 px), not the 198-255 px text walls.
        if width >= 1000:
            assert layout["rowHeights"], layout
            assert max(layout["rowHeights"]) <= 72, (width, layout["rowHeights"])
            assert min(layout["rowHeights"]) >= 44, (width, layout["rowHeights"])
        # Skew is a short visible summary; the version-id dump is closed.
        assert layout["skewVisibleText"] and "23 of 23 cells from older versions" in layout["skewVisibleText"], (
            width, layout["skewVisibleText"])
        assert "topo-173" not in layout["skewVisibleText"], (width, layout["skewVisibleText"])
        assert layout["skewDetailsOpen"] is False, (width, layout)
        assert "topo-225" in layout["skewText"] and "map-31" in layout["skewText"]
        assert "topo-173" in layout["skewText"] and "map-29" in layout["skewText"]
        # The lede/foot only promise clicks that actually exist: a cell, a
        # reader column header, or a row name — never arbitrary parent headers.
        assert "column header" in (layout["ledeText"] or "").lower(), (width, layout["ledeText"])
        assert "row name" in (layout["ledeText"] or "").lower(), (width, layout["ledeText"])
        assert "column header" in (layout["footText"] or "").lower(), (width, layout["footText"])
        # Cell drill: human title + raw secondary, readable bounds, skew note.
        drill = result["drill"]
        assert "Cell · " in (drill["title"] or ""), (width, drill["title"])
        assert "dev_auto_" not in (drill["title"] or ""), (width, drill["title"])
        assert "upper bound unknown" in drill["text"], (width, drill["text"][:400])
        assert "0.00 W – —" not in drill["text"], (width, drill["text"][:400])
        assert "older versions" in drill["text"], (width, drill["text"][:600])
        # The drill opens BELOW the sticky topbar, never behind it.
        assert drill["titleTop"] is not None and drill["titleTop"] >= drill["topbarBottom"], (
            width, drill)
        assert drill["titleTop"] < drill["viewportH"], (width, drill)
        assert drill["titleTransform"] == "none", (width, drill)


def test_matrix_mobile_shows_first_reader_column_and_now_header_never_intercepts() -> None:
    """P1-9/P11: at 390 the first reader column shows at least 100 px beside a
    narrower pinned identity/Now pair (bounded scroll pane, no page overflow),
    and the "Now" column never sticks over a data column to swallow clicks at
    either width."""
    if _PW is None:
        pytest.skip("Playwright / Chromium not available; browser e2e is optional")
    live = _live_1224()
    api = {
        "/health": live["health"],
        "/status": live["status"],
        "/snapshot": live["snapshot"],
        "/devices": live["devices"],
        "/matrix": live["matrix"],
        "/endpoints": live["endpoints"],
        "/residuals": live["residuals"],
        "/diagnostics": live["diagnostics"],
        "/quality": live["quality"],
    }
    for width in (390, 1440):
        result = _run_matrix_layout(api, width=width)
        assert not result["pageErrors"], (width, result["pageErrors"])
        layout = result["layout"]
        assert layout["docOverflow"] is False, (width, layout)
        assert layout["wrap"]["right"] <= width + 1, (width, layout["wrap"])
        assert layout["wrap"]["scrollW"] > layout["wrap"]["clientW"], (width, layout["wrap"])
        assert layout["identSticky"] == "sticky", (width, layout)
        assert layout["firstReaderVisible"] is not None and layout["firstReaderVisible"] >= 100, (
            width, layout["firstReaderVisible"], layout)
        if width <= 480:
            # At 390 the pinned row name shrinks to ~96 px and the phone drops
            # the "Now" column entirely so the first reader column is readable.
            assert layout["identWidth"] <= 100, (width, layout["identWidth"])
            assert layout["nowVisible"] is False, (width, layout)
            assert layout["nowWidth"] == 0, (width, layout["nowWidth"])
            # The first reader column is readable in full beside the pinned name.
            assert layout["firstReaderVisible"] >= 112, (width, layout["firstReaderVisible"])
        # The Now column is not a sticky overlay: the probe on the first visible
        # reader header hits a reader header, never the Now header/cell.
        probe = result["afterScroll"]["probe"]
        assert probe is not None, (width, result["afterScroll"])
        assert probe["hitNow"] is False, (width, probe)
        assert probe["hitReader"] == probe["expected"] and probe["hitReader"], (width, probe)
    # At 390 the grid is narrower than the desktop 6,065 px layout.
    mobile = _run_matrix_layout(api, width=390)
    assert mobile["layout"]["tableW"] < 5500, mobile["layout"]["tableW"]


_RAW_TOGGLE_SCRIPT = r"""
const { chromium } = require('playwright');
const fs = require('fs');
const [exe, payloadPath, ingress, width, height] = process.argv.slice(1);
const bundle = JSON.parse(fs.readFileSync(payloadPath, 'utf8'));
const { html, api, modules } = bundle;
(async () => {
  const browser = await chromium.launch({ executablePath: exe, headless: true, args: ['--no-sandbox'] });
  const page = await browser.newPage({ viewport: { width: Number(width), height: Number(height) } });
  const pageErrors = [];
  page.on('pageerror', e => pageErrors.push(e.message));
  await page.route('**/api/v1/**', route => {
    const pathname = new URL(route.request().url()).pathname;
    const key = pathname.slice(pathname.lastIndexOf('/api/v1') + '/api/v1'.length);
    if (!(key in api) || api[key] === null) {
      return route.fulfill({ status: 404, contentType: 'application/json',
        body: JSON.stringify({ error: 'not_found', detail: 'Not Found', retryable: false }) });
    }
    return route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(api[key]) });
  });
  for (const [name, source] of Object.entries(modules)) {
    await page.route('http://panel.test' + ingress + 'ui/' + name, route =>
      route.fulfill({ status: 200, contentType: 'text/javascript', body: source }));
  }
  await page.route('http://panel.test' + ingress, route =>
    route.fulfill({ status: 200, contentType: 'text/html', body: html }));
  await page.goto('http://panel.test' + ingress + '#/matrix', { waitUntil: 'domcontentloaded' });
  await page.waitForTimeout(900);
  const rawState = async () => page.evaluate(() => {
    const raw = [...document.querySelectorAll('table.matrix-grid thead th[data-kind="reader"] .matrix-hdr-raw')];
    const btns = [...document.querySelectorAll('#view .head-actions button')].map((b) => ({
      text: b.textContent, disabled: b.disabled, pressed: b.getAttribute('aria-pressed'),
    }));
    return {
      rawCount: raw.length,
      rawVisible: raw.filter((n) => n.checkVisibility()).length,
      btnTexts: btns.map((b) => b.text),
      rawButtonDisabled: (btns.find((b) => /Raw IDs/.test(b.text)) || {}).disabled,
    };
  });
  const initial = await rawState();
  await page.evaluate(() => window.WattMosaicUI.matrixDebug.enable(true));
  await page.waitForTimeout(500);
  const debugOnly = await rawState();
  await page.evaluate(() => window.WattMosaicUI.matrixDebug.rawIds(true));
  await page.waitForTimeout(500);
  const on = await rawState();
  await page.evaluate(() => window.WattMosaicUI.matrixDebug.rawIds(false));
  await page.waitForTimeout(500);
  const off = await rawState();
  console.log('__RESULT__' + JSON.stringify({ initial, debugOnly, on, off, pageErrors }));
  await browser.close();
})().catch(e => { console.error('SCRIPT_FAIL', e); process.exit(2); });
"""


def test_matrix_raw_ids_are_hidden_by_default_and_shown_only_when_enabled() -> None:
    """P11: "Raw IDs: off" must not print raw ids under every reader header."""
    if _PW is None:
        pytest.skip("Playwright / Chromium not available; browser e2e is optional")
    live = _live_1224()
    api = {
        "/health": live["health"],
        "/status": live["status"],
        "/snapshot": live["snapshot"],
        "/devices": live["devices"],
        "/matrix": live["matrix"],
        "/endpoints": live["endpoints"],
        "/residuals": live["residuals"],
        "/diagnostics": live["diagnostics"],
        "/quality": live["quality"],
    }
    import tempfile
    node, playwright_dir, exe = _PW
    index_html = (UI_DIR / "index.html").read_text(encoding="utf-8")
    css = (UI_DIR / "app.css").read_text(encoding="utf-8")
    matrix_css = (UI_DIR / "matrix.css").read_text(encoding="utf-8")
    ingress = "/api/hassio_ingress/fake-token/"
    html = (
        index_html.replace('<link rel="stylesheet" href="ui/app.css">', f"<style>{css}</style>")
        .replace('<link rel="stylesheet" href="ui/matrix.css">', f"<style>{matrix_css}</style>")
        .replace('<script type="module" src="ui/main.js"></script>',
                 f'<script type="module" src="{ingress}ui/main.js"></script>')
    )
    modules = {p.name: p.read_text(encoding="utf-8") for p in UI_DIR.glob("*.js")}
    with tempfile.TemporaryDirectory(prefix="wm-raw-") as tmp:
        payload_path = Path(tmp) / "bundle.json"
        payload_path.write_text(
            json.dumps({"html": html, "api": api, "modules": modules}),
            encoding="utf-8",
        )
        completed = subprocess.run(
            [node, "-e", _RAW_TOGGLE_SCRIPT, exe, str(payload_path), ingress, "1440", "900"],
            capture_output=True, text=True,
            env={"NODE_PATH": playwright_dir, "PATH": "/usr/bin:/bin:/usr/local/bin"},
            timeout=60,
        )
    assert completed.returncode == 0, f"browser script failed: {completed.stderr}"
    result = json.loads(completed.stdout.split("__RESULT__", 1)[1].strip().splitlines()[0])
    assert not result["pageErrors"], result["pageErrors"]
    # Default: Raw IDs off and independently toggleable (P0 dev.16: no longer
    # disabled until Diagnostic is on); none visible until enabled.
    assert result["initial"]["rawCount"] == 41, result["initial"]
    assert result["initial"]["rawVisible"] == 0, result["initial"]
    assert result["initial"]["rawButtonDisabled"] is False, result["initial"]
    # Diagnostic on alone still leaves raw ids off.
    assert result["debugOnly"]["rawVisible"] == 0, result["debugOnly"]
    assert result["debugOnly"]["rawButtonDisabled"] is False, result["debugOnly"]
    # Raw IDs on: every leaf's raw id is visible again.
    assert result["on"]["rawVisible"] == 41, result["on"]
    # Toggling back off hides them again.
    assert result["off"]["rawVisible"] == 0, result["off"]


_G_TOPO_SCRIPT = r"""
const { chromium } = require('playwright');
const fs = require('fs');
const [exe, payloadPath, ingress, width, height] = process.argv.slice(1);
const bundle = JSON.parse(fs.readFileSync(payloadPath, 'utf8'));
const { html, api, modules } = bundle;
(async () => {
  const browser = await chromium.launch({ executablePath: exe, headless: true, args: ['--no-sandbox'] });
  const page = await browser.newPage({ viewport: { width: Number(width), height: Number(height) } });
  const pageErrors = [];
  page.on('pageerror', e => pageErrors.push(e.message));
  await page.route('**/api/v1/**', route => {
    const pathname = new URL(route.request().url()).pathname;
    const key = pathname.slice(pathname.lastIndexOf('/api/v1') + '/api/v1'.length);
    if (!(key in api) || api[key] === null) {
      return route.fulfill({ status: 404, contentType: 'application/json',
        body: JSON.stringify({ error: 'not_found', detail: 'Not Found', retryable: false }) });
    }
    return route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(api[key]) });
  });
  for (const [name, source] of Object.entries(modules)) {
    await page.route('http://panel.test' + ingress + 'ui/' + name, route =>
      route.fulfill({ status: 200, contentType: 'text/javascript', body: source }));
  }
  await page.route('http://panel.test' + ingress, route =>
    route.fulfill({ status: 200, contentType: 'text/html', body: html }));
  await page.goto('http://panel.test' + ingress + '#/topology', { waitUntil: 'domcontentloaded' });
  await page.waitForTimeout(900);
  const snap = () => page.evaluate(() => {
    const doc = document.documentElement;
    const card = (sel) => document.querySelector(sel);
    const visibleRows = (sel) => [...document.querySelectorAll(sel)].filter((e) => e.checkVisibility()).length;
    const details = [...document.querySelectorAll('#view details')].map((d) => ({
      cls: d.className,
      open: d.open,
      summary: (d.querySelector('summary') || {}).textContent || '',
      summaryH: Math.round(((d.querySelector('summary') || {getBoundingClientRect: () => ({height: 0})}).getBoundingClientRect()).height),
      visibleChildren: [...d.children].filter((c) => c.tagName !== 'summary' && c.checkVisibility()).length,
    }));
    const hs = document.querySelector('#topology-hierarchy .hier-status');
    const hsBox = hs ? hs.getBoundingClientRect() : {width: 0, height: 0};
    const hsStyle = hs ? getComputedStyle(hs) : null;
    const clipped = [];
    for (const el of document.querySelectorAll('#view *')) {
      if (el.childElementCount || !el.textContent.trim()) continue;
      if (el.closest('.table-wrap, pre')) continue;
      const cs = getComputedStyle(el);
      const br = el.getBoundingClientRect();
      if (br.width === 0 || br.height === 0) continue;
      const overflowX = el.scrollWidth > el.clientWidth + 1 && cs.overflowX !== 'visible';
      const overflowY = el.scrollHeight > el.clientHeight + 1 && cs.overflowY !== 'visible';
      const offRight = br.right > window.innerWidth + 0.5 && cs.position !== 'fixed';
      const rectClip = cs.clip && cs.clip !== 'auto' && cs.clip !== 'rect(0px, 0px, 0px, 0px)';
      if (overflowX || overflowY || offRight || rectClip) clipped.push({ cls: el.className, text: el.textContent.trim().slice(0, 40) });
    }
    const chanNames = [...document.querySelectorAll('#topology-channels .channel-row .ch-name')]
      .slice(0, 6).map((n) => n.textContent);
    const roots = [...document.querySelectorAll('#topology-hierarchy .hier-row[data-kind="circuit"] .hier-label')]
      .slice(0, 4).map((n) => n.textContent);
    const linkTexts = [...document.querySelectorAll('#topology-edges a.v3-provenance')]
      .slice(0, 5).map((a) => a.textContent);
    const uniqueLinks = new Set([...document.querySelectorAll('#topology-edges a.v3-provenance')]
      .map((a) => a.textContent)).size;
    const statHints = [...document.querySelectorAll('#view .stat-card .stat-hint, #view .stat .stat-hint')]
      .map((n) => n.textContent);
    const countsNote = (document.querySelector('#view .topo-counts-note') || {}).textContent || '';
    return {
      docHeight: doc.scrollHeight,
      docOverflow: doc.scrollWidth > window.innerWidth,
      bodyOverflow: document.body.scrollWidth > window.innerWidth,
      details,
      hierStatus: hs ? {
        text: hs.textContent, w: Math.round(hsBox.width), h: Math.round(hsBox.height),
        clip: hsStyle.clip, position: hsStyle.position,
      } : null,
      clipped,
      chanNames,
      roots,
      linkTexts,
      uniqueLinks,
      statHints,
      countsNote,
      visibleChannels: visibleRows('#topology-channels .channel-row'),
      visibleEdges: visibleRows('#topology-edges .topo-v3-edge'),
      channelsCardH: Math.round((card('#topology-channels') || {getBoundingClientRect: () => ({height: 0})}).getBoundingClientRect().height),
      edgesCardH: Math.round((card('#topology-edges') || {getBoundingClientRect: () => ({height: 0})}).getBoundingClientRect().height),
      height: doc.scrollHeight,
    };
  });
  const before = await snap();
  // Open the bounded endpoint disclosure and confirm all 45 rows appear.
  await page.evaluate(() => {
    const d = document.querySelector('details.topo-more-channels');
    if (d) d.open = true;
  });
  await page.waitForTimeout(80);
  const channelsOpened = await page.evaluate(() => ({
    rows: [...document.querySelectorAll('#topology-channels .channel-row')].filter((e) => e.checkVisibility()).length,
  }));
  await page.evaluate(() => {
    const d = document.querySelector('details.topo-more-channels');
    if (d) d.open = false;
    const e = document.querySelector('details.topo-more-edges');
    if (e) e.open = true;
  });
  await page.waitForTimeout(80);
  const edgesOpened = await page.evaluate(() => ({
    rows: [...document.querySelectorAll('#topology-edges > .topo-v3-edge')].filter((e) => e.checkVisibility()).length,
    inside: [...document.querySelectorAll('details.topo-more-edges .topo-v3-edge')].filter((e) => e.checkVisibility()).length,
  }));
  console.log('__RESULT__' + JSON.stringify({ before, channelsOpened, edgesOpened, pageErrors }));
  await browser.close();
})().catch(e => { console.error('SCRIPT_FAIL', e); process.exit(2); });
"""


def _run_topo_page(api: dict, *, width: int) -> dict:
    import tempfile
    node, playwright_dir, exe = _PW
    index_html = (UI_DIR / "index.html").read_text(encoding="utf-8")
    css = (UI_DIR / "app.css").read_text(encoding="utf-8")
    matrix_css = (UI_DIR / "matrix.css").read_text(encoding="utf-8")
    ingress = "/api/hassio_ingress/fake-token/"
    html = (
        index_html.replace('<link rel="stylesheet" href="ui/app.css">', f"<style>{css}</style>")
        .replace('<link rel="stylesheet" href="ui/matrix.css">', f"<style>{matrix_css}</style>")
        .replace('<script type="module" src="ui/main.js"></script>',
                 f'<script type="module" src="{ingress}ui/main.js"></script>')
    )
    modules = {p.name: p.read_text(encoding="utf-8") for p in UI_DIR.glob("*.js")}
    with tempfile.TemporaryDirectory(prefix="wm-gtopo-") as tmp:
        payload_path = Path(tmp) / "bundle.json"
        payload_path.write_text(
            json.dumps({"html": html, "api": api, "modules": modules}),
            encoding="utf-8",
        )
        completed = subprocess.run(
            [node, "-e", _G_TOPO_SCRIPT, exe, str(payload_path), ingress, str(width), "844"],
            capture_output=True, text=True,
            env={"NODE_PATH": playwright_dir, "PATH": "/usr/bin:/bin:/usr/local/bin"},
            timeout=60,
        )
    assert completed.returncode == 0, f"browser script failed: {completed.stderr}"
    return json.loads(completed.stdout.split("__RESULT__", 1)[1].strip().splitlines()[0])


def test_topology_is_bounded_humanised_and_links_name_their_reader() -> None:
    """Defect G: the Topology tab was 9,684 px desktop / 17,550 px mobile, roots
    read `l2 / refoss_main_panel_l2`, endpoint rows led with `l1`, the Devices
    tile summed devices + measurements into "12 unplaced", and every edge link
    said only "Matrix columns"."""
    if _PW is None:
        pytest.skip("Playwright / Chromium not available; browser e2e is optional")
    live = _live_1224()
    api = {
        "/health": live["health"],
        "/status": live["status"],
        "/snapshot": live["snapshot"],
        "/devices": live["devices"],
        "/matrix": live["matrix"],
        "/endpoints": live["endpoints"],
        "/residuals": live["residuals"],
        "/diagnostics": live["diagnostics"],
        "/quality": live["quality"],
        "/topology/tree": live["topology_tree"],
        "/topology/v3": live["topology_v3"],
    }
    # P1-12: the first panel opens to its direct circuits, five direct endpoint
    # rows stay visible and the rest sit behind closed 44 px disclosures.  The
    # live dev.13 390 px ceiling (< ~3,500 px) is asserted against the live13
    # payload in ``test_panel_topology12.py``; this older fixture is taller at
    # 320 px because its channel names are longer, so only the relative bound
    # is checked here.
    for width, max_height, max_edges, max_channels in (
        (320, 7500, 2600, 2000),
        (1440, 3500, 1600, 1200),
    ):
        result = _run_topo_page(api, width=width)
        assert not result["pageErrors"], (width, result["pageErrors"])
        before = result["before"]
        assert before["docOverflow"] is False, (width, before)
        assert before["bodyOverflow"] is False, (width, before)
        assert before["height"] < max_height, (width, before["height"])
        # Roots read as human panel labels; endpoint rows lead with a human name.
        assert "Refoss main panel L2" in before["roots"], (width, before["roots"])
        assert all(n and n not in ("l1", "l2") for n in before["chanNames"]), (
            width, before["chanNames"])
        # P1-12: the Devices tile states the split in the payload's own terms.
        hints = " | ".join(before["statHints"])
        assert "2 devices / 10 measurement circuits unplaced" in hints, (width, hints)
        assert "10 unplaced measurements" not in hints, (width, hints)
        assert "12 unplaced" not in hints, (width, hints)
        # P1-12: the three counts are related in one line.
        assert before["countsNote"] and "34 devices in Home Assistant" in before["countsNote"], (
            width, before["countsNote"])
        assert "23 placed on circuits" in before["countsNote"] and "45 measurement endpoints" in before["countsNote"], (
            width, before["countsNote"])
        # Bounded lists: only the first rows show; the rest sit behind closed
        # disclosures that are keyboard/playwright-openable.
        assert before["visibleChannels"] == 5, (width, before["visibleChannels"])
        by_cls = {d["cls"]: d for d in before["details"]}
        assert by_cls["topo-more-channels"]["open"] is False, (width, by_cls)
        assert by_cls["topo-more-edges"]["open"] is False, (width, by_cls)
        assert by_cls["v3-conflicts"]["open"] is False, (width, by_cls)
        assert "45 total" in by_cls["topo-more-channels"]["summary"], (width, by_cls)
        # P1-12: the disclosures are real tap targets, the row count is visible
        # (not clipped to a 1 px box) and no text is cut off.
        assert by_cls["topo-more-channels"]["summaryH"] >= 44, (width, by_cls["topo-more-channels"])
        assert by_cls["topo-more-edges"]["summaryH"] >= 44, (width, by_cls["topo-more-edges"])
        assert by_cls["v3-conflicts"]["summaryH"] >= 44, (width, by_cls["v3-conflicts"])
        assert before["hierStatus"]["text"].endswith("rows shown."), (width, before["hierStatus"])
        assert before["hierStatus"]["w"] > 20 and before["hierStatus"]["h"] > 8, (width, before["hierStatus"])
        assert before["clipped"] == [], (width, before["clipped"])
        assert before["edgesCardH"] < max_edges, (width, before["edgesCardH"])
        assert before["channelsCardH"] < max_channels, (width, before["channelsCardH"])
        # Every edge link text names the edge; it is not the same 16 chars 72×.
        assert before["uniqueLinks"] > 10, (width, before["uniqueLinks"])
        assert all(t.startswith("Matrix columns · ") for t in before["linkTexts"]), (
            width, before["linkTexts"])
        # Opening the endpoint disclosure reveals all 45 rows; opening the edge
        # disclosure reveals the remaining actionable edges.
        assert result["channelsOpened"]["rows"] == 45, (width, result["channelsOpened"])
        assert result["edgesOpened"]["inside"] > 0, (width, result["edgesOpened"])


_QUALITY_PAGE_SCRIPT = r"""
const { chromium } = require('playwright');
const fs = require('fs');
const [exe, payloadPath, ingress, width, height] = process.argv.slice(1);
const bundle = JSON.parse(fs.readFileSync(payloadPath, 'utf8'));
const { html, api, modules } = bundle;
(async () => {
  const browser = await chromium.launch({ executablePath: exe, headless: true, args: ['--no-sandbox'] });
  const page = await browser.newPage({ viewport: { width: Number(width), height: Number(height) } });
  const pageErrors = [];
  page.on('pageerror', e => pageErrors.push(e.message));
  const consoleErrors = [];
  page.on('console', m => { if (m.type() === 'error') consoleErrors.push(m.text()); });
  await page.route('**/api/v1/**', route => {
    const pathname = new URL(route.request().url()).pathname;
    const key = pathname.slice(pathname.lastIndexOf('/api/v1') + '/api/v1'.length);
    if (!(key in api) || api[key] === null) {
      return route.fulfill({ status: 404, contentType: 'application/json',
        body: JSON.stringify({ error: 'not_found', detail: 'Not Found', retryable: false }) });
    }
    return route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(api[key]) });
  });
  for (const [name, source] of Object.entries(modules)) {
    await page.route('http://panel.test' + ingress + 'ui/' + name, route =>
      route.fulfill({ status: 200, contentType: 'text/javascript', body: source }));
  }
  await page.route('http://panel.test' + ingress, route =>
    route.fulfill({ status: 200, contentType: 'text/html', body: html }));
  await page.goto('http://panel.test' + ingress + '#/quality', { waitUntil: 'domcontentloaded' });
  await page.waitForTimeout(800);
  const snap = () => page.evaluate(() => {
    const doc = document.documentElement;
    const issues = [...document.querySelectorAll('#view .issue')];
    const labels = issues.map((n) => (n.querySelector('.issue-label') || {}).textContent || '');
    const details = [...document.querySelectorAll('#view details')].map((d) => ({
      cls: d.className, open: d.open,
      summary: (d.querySelector('summary') || {}).textContent || '',
      visibleChips: [...d.querySelectorAll('.issue-channel')].filter((c) => c.checkVisibility()).length,
    }));
    const rows = [...document.querySelectorAll('#view .qchannel')];
    const names = rows.map((r) => (r.querySelector('.qc-name') || {}).textContent || '');
    const raws = rows.map((r) => (r.querySelector('.qc-raw') || {}).textContent || '');
    const wide = [];
    for (const el of document.querySelectorAll('#view *')) {
      const r = el.getBoundingClientRect();
      if (r.width > 0 && r.right > window.innerWidth + 1) wide.push(el.className || el.tagName);
    }
    return {
      height: doc.scrollHeight,
      docOverflow: doc.scrollWidth > window.innerWidth,
      bodyOverflow: document.body.scrollWidth > window.innerWidth,
      issueRows: issues.length,
      labels,
      details,
      channelRows: rows.length,
      names,
      raws,
      rawIdPrimary: names.filter((n) => /^(plug_|refoss_)/.test(n)).length,
      visibleChips: [...document.querySelectorAll('#view .issue-channel')].filter((c) => c.checkVisibility()).length,
      issueText: issues.map((n) => n.innerText).join(' | '),
      foot: ((card) => card ? ((card.querySelector('.card-foot') || {}).textContent || '') : '')([...document.querySelectorAll('#view .card')].find((c) => ((c.querySelector('h2') || {}).textContent || '') === 'Issues')),
      wide: wide.slice(0, 5),
    };
  });
  const before = await snap();
  await page.evaluate(() => {
    const d = document.querySelector('details.issue-more');
    if (d) d.open = true;
  });
  await page.waitForTimeout(80);
  const opened = await page.evaluate(() => ({
    visibleChips: [...document.querySelectorAll('#view .issue-channel')].filter((c) => c.checkVisibility()).length,
    detailsOpen: [...document.querySelectorAll('details.issue-more')].map((d) => d.open),
  }));
  console.log('__RESULT__' + JSON.stringify({ before, opened, pageErrors, consoleErrors }));
  await browser.close();
})().catch(e => { console.error('SCRIPT_FAIL', e); process.exit(2); });
"""


def _run_quality_page(api: dict, *, width: int) -> dict:
    import tempfile
    node, playwright_dir, exe = _PW
    index_html = (UI_DIR / "index.html").read_text(encoding="utf-8")
    css = (UI_DIR / "app.css").read_text(encoding="utf-8")
    matrix_css = (UI_DIR / "matrix.css").read_text(encoding="utf-8")
    ingress = "/api/hassio_ingress/fake-token/"
    html = (
        index_html.replace('<link rel="stylesheet" href="ui/app.css">', f"<style>{css}</style>")
        .replace('<link rel="stylesheet" href="ui/matrix.css">', f"<style>{matrix_css}</style>")
        .replace('<script type="module" src="ui/main.js"></script>',
                 f'<script type="module" src="{ingress}ui/main.js"></script>')
    )
    modules = {p.name: p.read_text(encoding="utf-8") for p in UI_DIR.glob("*.js")}
    with tempfile.TemporaryDirectory(prefix="wm-gqual-") as tmp:
        payload_path = Path(tmp) / "bundle.json"
        payload_path.write_text(
            json.dumps({"html": html, "api": api, "modules": modules}),
            encoding="utf-8",
        )
        completed = subprocess.run(
            [node, "-e", _QUALITY_PAGE_SCRIPT, exe, str(payload_path), ingress, str(width), "844"],
            capture_output=True, text=True,
            env={"NODE_PATH": playwright_dir, "PATH": "/usr/bin:/bin:/usr/local/bin"},
            timeout=60,
        )
    assert completed.returncode == 0, f"browser script failed: {completed.stderr}"
    return json.loads(completed.stdout.split("__RESULT__", 1)[1].strip().splitlines()[0])


def test_quality_groups_issues_and_shows_human_channel_names_without_overflow() -> None:
    """Defect H: 40 identical “No sample in the window” rows and 39 raw channel
    ids in the Data quality tab."""
    if _PW is None:
        pytest.skip("Playwright / Chromium not available; browser e2e is optional")
    live = _live_1224()
    api = {
        "/health": live["health"],
        "/status": live["status"],
        "/snapshot": live["snapshot"],
        "/devices": live["devices"],
        "/matrix": live["matrix"],
        "/endpoints": live["endpoints"],
        "/residuals": live["residuals"],
        "/diagnostics": live["diagnostics"],
        "/quality": live["quality"],
        "/topology/tree": live["topology_tree"],
        "/topology/v3": live["topology_v3"],
    }
    for width in (320, 390, 1440):
        result = _run_quality_page(api, width=width)
        assert not result["pageErrors"], (width, result["pageErrors"])
        before = result["before"]
        assert before["docOverflow"] is False, (width, before["wide"])
        assert before["bodyOverflow"] is False, (width, before["wide"])
        # 40 engine issue strings collapse to two grouped rows.
        assert before["issueRows"] == 2, (width, before["labels"])
        assert any(t.startswith("No sample in the window") for t in before["labels"]), before["labels"]
        assert sum(1 for t in before["labels"] if "No sample in the window" in t) == 1, before["labels"]
        assert any(t.startswith("No channels available") for t in before["labels"]), before["labels"]
        assert "missing_sample" not in before["issueText"], before["issueText"]
        # Long channel tail is bounded behind a closed disclosure; 12 inline.
        assert len(before["details"]) == 1, (width, before["details"])
        assert before["details"][0]["cls"].startswith("issue-more"), before["details"]
        assert before["details"][0]["open"] is False, before["details"]
        assert before["details"][0]["summary"] == "Show 27 more channels", before["details"]
        assert before["visibleChips"] == 12, (width, before["visibleChips"])
        # Channel rows lead with human names; raw ids stay as quiet sublines.
        assert before["channelRows"] == 39, before["channelRows"]
        assert before["rawIdPrimary"] == 0, before["names"]
        assert "Refoss main panel L1" in before["names"], before["names"]
        assert all(raw for raw in before["raws"]), before["raws"][:3]
        # Caption describes grouping instead of promising engine deduplication.
        assert "deduplicated by the engine" not in before["foot"], before["foot"]
        assert "grouped into 2 types" in before["foot"], before["foot"]
        # Opening the disclosure reveals all 39 affected channel names.
        assert result["opened"]["detailsOpen"] == [True], (width, result["opened"])
        assert result["opened"]["visibleChips"] == 39, (width, result["opened"])
        # The browser console only logs the favicon/asset probe noise Playwright
        # cannot route on the fake origin; pageErrors already caught real faults.
        assert [e for e in result["consoleErrors"] if 'favicon' not in e.lower() and 'ERR_NAME_NOT_RESOLVED' not in e] == [], (width, result["consoleErrors"])
