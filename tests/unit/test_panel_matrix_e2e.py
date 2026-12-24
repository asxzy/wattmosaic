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

import base64
import json
import shutil
import subprocess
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
const [exe, htmlB64, apiB64, modulesB64, ingress] = process.argv.slice(1);
const html = Buffer.from(htmlB64, 'base64').toString('utf8');
const api = JSON.parse(Buffer.from(apiB64, 'base64').toString('utf8'));
const modules = JSON.parse(Buffer.from(modulesB64, 'base64').toString('utf8'));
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

  // Advanced views (Diagnostics/Matrix/Debug) sit behind a closed disclosure;
  // open it first, then click the Matrix tab at its real on-screen position.
  const advanced = page.locator('nav.nav details.nav-advanced');
  const advancedSummary = advanced.locator('summary');
  const closedBox = await page.locator('nav.nav [data-nav="matrix"]').boundingBox();
  const closedVisible = await page.locator('nav.nav [data-nav="matrix"]').isVisible();
  const closedOpen = await advanced.getAttribute('open');
  await advancedSummary.click();
  await page.waitForTimeout(150);
  const link = page.locator('nav.nav [data-nav="matrix"]');
  const box = await link.boundingBox();
  const hit = await page.evaluate(({x, y}) => {
    const e = document.elementFromPoint(x, y);
    return e ? (e.getAttribute('data-nav') || e.tagName) : null;
  }, { x: box.x + box.width / 2, y: box.y + box.height / 2 });
  await page.mouse.click(box.x + box.width / 2, box.y + box.height / 2);
  await page.waitForTimeout(500);

  const viewText = await page.locator('#view').innerText();
  const result = {
    closedBox: closedBox ? true : false,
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
    completed = subprocess.run(
        [node, "-e", script, exe,
         base64.b64encode(html.encode()).decode(),
         base64.b64encode(json.dumps(api).encode()).decode(),
         base64.b64encode(json.dumps(modules).encode()).decode(),
         ingress],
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
    assert result["closedVisible"] is False, result
    assert not result["closedBox"], "a closed Advanced disclosure must not expose the Matrix link box"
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
const [exe, htmlB64, apiB64, modulesB64, ingress] = process.argv.slice(1);
const html = Buffer.from(htmlB64, 'base64').toString('utf8');
const api = JSON.parse(Buffer.from(apiB64, 'base64').toString('utf8'));
const modules = JSON.parse(Buffer.from(modulesB64, 'base64').toString('utf8'));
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
    return {
      present: true,
      hidden: await host.getAttribute('hidden') !== null,
      visible,
      cardCount,
      closeCount,
      text,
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

    # Reader drill from the leaf header.
    reader = result["reader"]
    assert reader["present"] and not reader["hidden"] and reader["visible"], reader
    assert reader["closeCount"] == 1, reader
    assert "Reader drill-down" in reader["text"], reader
    assert result["readerId"] and result["readerId"].lower() in reader["text"].lower(), reader
    assert result["readerClosed"]["hidden"] is True

    # Row drill from the row identity cell.
    row = result["row"]
    assert row["present"] and not row["hidden"] and row["visible"], row
    assert row["closeCount"] == 1, row
    assert "Row drill-down" in row["text"] and result["rowId"].lower() in row["text"].lower(), row
    assert result["rowClosed"]["hidden"] is True

    # Toolbar buttons open the full lists and Close hides the host again.
    assert "Reader drill-down" in result["toolbarReader"]["text"]
    assert "Reader detail" not in result["toolbarReader"]["text"]
    assert "Row drill-down" in result["toolbarRow"]["text"]
    assert result["toolbarClosed"]["hidden"] is True


_NAV_SCRIPT = r"""
const { chromium } = require('playwright');
const [exe, htmlB64, apiB64, modulesB64, ingress, width, height] = process.argv.slice(1);
const html = Buffer.from(htmlB64, 'base64').toString('utf8');
const api = JSON.parse(Buffer.from(apiB64, 'base64').toString('utf8'));
const modules = JSON.parse(Buffer.from(modulesB64, 'base64').toString('utf8'));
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
  // Deep link to an advanced view opens the group; going back to a primary tab closes it.
  await page.evaluate(() => { location.hash = '#/matrix'; });
  await page.waitForTimeout(500);
  out.deepMatrix = await state();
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
    completed = subprocess.run(
        [node, "-e", _NAV_SCRIPT, exe,
         base64.b64encode(html.encode()).decode(),
         base64.b64encode(json.dumps(api).encode()).decode(),
         base64.b64encode(json.dumps(modules).encode()).decode(),
         ingress, str(width), str(height)],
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
        assert result["opened"]["visibleLinks"] == ["diagnostics", "matrix", "debug"], (
            width, result["opened"])
        assert result["closedAgain"]["open"] is False, (width, result["closedAgain"])
        assert result["closedAgain"]["visibleLinks"] == [], (width, result["closedAgain"])
        assert result["deepMatrix"]["open"] is True, (width, result["deepMatrix"])
        assert "matrix" in result["deepMatrix"]["visibleLinks"], (width, result["deepMatrix"])
        assert result["backPrimary"]["open"] is False, (width, result["backPrimary"])
        assert result["backPrimary"]["visibleLinks"] == [], (width, result["backPrimary"])


_POLL_SCRIPT = r"""
const { chromium } = require('playwright');
const [exe, htmlB64, apiB64, modulesB64, ingress] = process.argv.slice(1);
const html = Buffer.from(htmlB64, 'base64').toString('utf8');
const api = JSON.parse(Buffer.from(apiB64, 'base64').toString('utf8'));
const modules = JSON.parse(Buffer.from(modulesB64, 'base64').toString('utf8'));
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
    completed = subprocess.run(
        [node, "-e", _POLL_SCRIPT, exe,
         base64.b64encode(html.encode()).decode(),
         base64.b64encode(json.dumps(_API).encode()).decode(),
         base64.b64encode(json.dumps(modules).encode()).decode(),
         ingress],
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
