"""Phone height bounds for the Devices and Data quality primary views (dev.16 P1).

At 390x844 the Devices tab rendered every one of its device cards in a single
column (12,336 px tall on the live dev.15 payload, 34 cards on the captured
fixture) and Data quality rendered all 41 channel rows (~6,800 px).  The fix
keeps every card/row in the DOM for find-in-page and the existing count
assertions, but on a phone shows a bounded first batch with a 44 px
"Show N more" button that reveals the rest.  Search/sort/filters still operate
over the full list, the desktop grid keeps every card/row visible, and a search
with no match still renders the empty state.

These tests drive the real panel in Chromium via Playwright; they skip when
Playwright/Chromium is unavailable.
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
FIXTURE_DIR = REPO_ROOT / "tests" / "fixtures" / "v3_live_2026-12-25"

_BROWSER_GLOBS = (
    "Library/Caches/ms-playwright/chromium-*/chrome-mac-*/"
    "Google Chrome for Testing.app/Contents/MacOS/Google Chrome for Testing",
    "Library/Caches/ms-playwright/chromium_headless_shell-*/"
    "chrome-headless-shell-*/chrome-headless-shell",
    ".cache/ms-playwright/chromium-*/chrome-linux/chrome",
)


def _pw():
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
    playwright_dir = str(Path(probe.stdout.strip()).parents[1])
    home = Path.home()
    exe = None
    for pattern in _BROWSER_GLOBS:
        matches = sorted(home.glob(pattern))
        if matches:
            exe = str(matches[-1])
            break
    if not exe:
        return None
    return node, playwright_dir, exe


_PW = _pw()


def _api() -> dict:
    names = (
        "health", "status", "snapshot", "devices", "matrix", "endpoints",
        "residuals", "quality", "diagnostics",
    )
    api = {f"/{name}": json.loads((FIXTURE_DIR / f"{name}.json").read_text(encoding="utf-8"))
           for name in names}
    # The panel requests these two under /topology/..., not /topology_*.
    api["/topology/tree"] = json.loads(
        (FIXTURE_DIR / "topology_tree.json").read_text(encoding="utf-8"))
    api["/topology/v3"] = json.loads(
        (FIXTURE_DIR / "topology_v3.json").read_text(encoding="utf-8"))
    return api


def _bundle(api: dict) -> dict:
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
    return {"html": html, "api": api, "modules": modules}


_DEVICES_SCRIPT = r"""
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
  const wide = [];
  await page.route('**/api/v1/**', route => {
    const pathname = new URL(route.request().url()).pathname;
    const key = pathname.slice(pathname.lastIndexOf('/api/v1') + '/api/v1'.length);
    if (!(key in api) || api[key] === null) {
      return route.fulfill({ status: 404, contentType: 'application/json',
        body: JSON.stringify({ error: 'not_found', detail: 'Not Found', retryable: false }) });
    }
    // The 2026-12-25 capture predates typed topology: /topology/v3 answered
    // 400, exactly as the live engine did (test_panel_topology12).
    const status = key === '/topology/v3' && api[key] && api[key].error ? 400 : 200;
    return route.fulfill({ status, contentType: 'application/json', body: JSON.stringify(api[key]) });
  });
  for (const [name, source] of Object.entries(modules)) {
    await page.route('http://panel.test' + ingress + 'ui/' + name, route =>
      route.fulfill({ status: 200, contentType: 'text/javascript', body: source }));
  }
  await page.route('http://panel.test' + ingress, route =>
    route.fulfill({ status: 200, contentType: 'text/html', body: html }));
  await page.goto('http://panel.test' + ingress + '#/devices', { waitUntil: 'domcontentloaded' });
  await page.waitForTimeout(900);

  const snap = () => page.evaluate(() => {
    const doc = document.documentElement;
    const visible = (el) => {
      if (!el.checkVisibility || !el.checkVisibility()) return false;
      const r = el.getBoundingClientRect();
      return r.width > 0 && r.height > 0;
    };
    const cards = [...document.querySelectorAll('#view .device-card')];
    const visibleCards = cards.filter(visible);
    const more = document.querySelector('#view .device-more-btn');
    const input = document.querySelector('#view input[type="search"]');
    const sortButtons = [...document.querySelectorAll('#view .segmented button')];
    const overflow = [];
    for (const el of document.querySelectorAll('#view *')) {
      const r = el.getBoundingClientRect();
      if (r.width > 0 && r.right > window.innerWidth + 1) overflow.push(el.className || el.tagName);
    }
    const first = visibleCards[0];
    return {
      height: doc.scrollHeight,
      docOverflow: doc.scrollWidth > window.innerWidth,
      bodyOverflow: document.body.scrollWidth > window.innerWidth,
      totalCards: cards.length,
      visibleCards: visibleCards.length,
      hiddenCardNames: cards.filter((c) => !visible(c)).map((c) => (c.querySelector('.dc-name') || {}).textContent || ''),
      more: more ? {
        text: (more.textContent || '').trim(),
        visible: visible(more),
        h: Math.round(more.getBoundingClientRect().height),
        w: Math.round(more.getBoundingClientRect().width),
        expanded: more.getAttribute('aria-expanded'),
      } : null,
      inputVisible: input ? visible(input) : false,
      sortVisible: sortButtons.length ? sortButtons.every(visible) : false,
      firstCardText: first ? first.textContent : '',
      emptyText: (document.querySelector('#device-grid .empty-state') || document.querySelector('#device-grid') || {}).textContent || '',
      overflow: overflow.slice(0, 5),
    };
  });

  const before = await snap();
  let expanded = null;
  let searched = null;
  let empty = null;
  if (before.more && before.more.visible) {
    await page.click('#view .device-more-btn');
    await page.waitForTimeout(150);
    expanded = await snap();
  }
  const targetName = (before.hiddenCardNames || [])[0] || '';
  if (targetName) {
    const query = targetName.split(/\s+\(/)[0].trim() || targetName;
    await page.fill('#view input[type="search"]', query);
    await page.waitForTimeout(150);
    searched = { query, ...(await snap()) };
    await page.fill('#view input[type="search"]', 'zzzz-no-such-device-zzzz');
    await page.waitForTimeout(150);
    empty = await snap();
  }
  console.log('__RESULT__' + JSON.stringify({
    before, expanded, searched, empty, pageErrors,
  }));
  await browser.close();
})().catch(e => { console.error('SCRIPT_FAIL', e); process.exit(2); });
"""


_QUALITY_SCRIPT = r"""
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
    // The 2026-12-25 capture predates typed topology: /topology/v3 answered
    // 400, exactly as the live engine did (test_panel_topology12).
    const status = key === '/topology/v3' && api[key] && api[key].error ? 400 : 200;
    return route.fulfill({ status, contentType: 'application/json', body: JSON.stringify(api[key]) });
  });
  for (const [name, source] of Object.entries(modules)) {
    await page.route('http://panel.test' + ingress + 'ui/' + name, route =>
      route.fulfill({ status: 200, contentType: 'text/javascript', body: source }));
  }
  await page.route('http://panel.test' + ingress, route =>
    route.fulfill({ status: 200, contentType: 'text/html', body: html }));
  await page.goto('http://panel.test' + ingress + '#/quality', { waitUntil: 'domcontentloaded' });
  await page.waitForTimeout(900);

  const snap = () => page.evaluate(() => {
    const doc = document.documentElement;
    const visible = (el) => {
      if (!el.checkVisibility || !el.checkVisibility()) return false;
      const r = el.getBoundingClientRect();
      return r.width > 0 && r.height > 0;
    };
    const rows = [...document.querySelectorAll('#view .qchannel')];
    const visibleRows = rows.filter(visible);
    const more = document.querySelector('#view .quality-more-btn');
    const details = [...document.querySelectorAll('#view details')].map((d) => ({
      cls: d.className, open: d.open,
    }));
    const filters = [...document.querySelectorAll('#view .segmented button')].map((b) => ({
      text: (b.textContent || '').trim(), visible: visible(b),
    }));
    const overflow = [];
    for (const el of document.querySelectorAll('#view *')) {
      const r = el.getBoundingClientRect();
      if (r.width > 0 && r.right > window.innerWidth + 1) overflow.push(el.className || el.tagName);
    }
    const first = visibleRows[0];
    return {
      height: doc.scrollHeight,
      docOverflow: doc.scrollWidth > window.innerWidth,
      bodyOverflow: document.body.scrollWidth > window.innerWidth,
      totalRows: rows.length,
      visibleRows: visibleRows.length,
      firstRowH: first ? Math.round(first.getBoundingClientRect().height) : null,
      names: rows.map((r) => (r.querySelector('.qc-name') || {}).textContent || ''),
      raws: rows.map((r) => (r.querySelector('.qc-raw') || {}).textContent || ''),
      more: more ? {
        text: (more.textContent || '').trim(),
        visible: visible(more),
        h: Math.round(more.getBoundingClientRect().height),
        w: Math.round(more.getBoundingClientRect().width),
        expanded: more.getAttribute('aria-expanded'),
      } : null,
      details,
      filters,
      issueRows: document.querySelectorAll('#view .issue').length,
      chipDetails: document.querySelectorAll('#view details.issue-more').length,
      overflow: overflow.slice(0, 5),
    };
  });

  const before = await snap();
  let expanded = null;
  let filtered = null;
  if (before.more && before.more.visible) {
    await page.click('#view .quality-more-btn');
    await page.waitForTimeout(150);
    expanded = await snap();
  }
  const good = page.locator('#view .card-head .segmented button', { hasText: 'Good' });
  if (await good.count()) {
    await good.first().click();
    await page.waitForTimeout(250);
    filtered = await snap();
  }
  console.log('__RESULT__' + JSON.stringify({
    before, expanded, filtered, pageErrors,
  }));
  await browser.close();
})().catch(e => { console.error('SCRIPT_FAIL', e); process.exit(2); });
"""


def _run_page(script: str, api: dict, *, width: int, height: int = 844) -> dict:
    node, playwright_dir, exe = _PW
    with tempfile.TemporaryDirectory(prefix="wm-height-") as tmp:
        payload_path = Path(tmp) / "bundle.json"
        payload_path.write_text(json.dumps(_bundle(api)), encoding="utf-8")
        completed = subprocess.run(
            [node, "-e", script, exe, str(payload_path), "/api/hassio_ingress/fake-token/", str(width), str(height)],
            capture_output=True, text=True,
            env={"NODE_PATH": playwright_dir, "PATH": "/usr/bin:/bin:/usr/local/bin"},
            timeout=90,
        )
    assert completed.returncode == 0, f"browser script failed: {completed.stderr}"
    return json.loads(completed.stdout.split("__RESULT__", 1)[1].strip().splitlines()[0])


def test_phone_devices_height_is_bounded_and_every_device_stays_reachable() -> None:
    """dev.16 P1: Devices at 390x844 is a bounded batch, not 12,336 px of cards."""
    if _PW is None:
        pytest.skip("Playwright / Chromium not available; browser e2e is optional")
    api = _api()
    result = _run_page(_DEVICES_SCRIPT, api, width=390)
    assert not result["pageErrors"], result["pageErrors"]
    before = result["before"]
    assert before["docOverflow"] is False, before["overflow"]
    assert before["bodyOverflow"] is False, before["overflow"]
    assert before["height"] < 4500, before["height"]
    # Every card stays in the DOM and behind one 44 px reveal button.
    assert before["totalCards"] == 34, before["totalCards"]
    assert 8 <= before["visibleCards"] <= 12, before["visibleCards"]
    assert before["more"], before
    assert before["more"]["visible"] is True, before["more"]
    assert before["more"]["h"] >= 44, before["more"]
    assert before["more"]["text"] == f"Show {before['totalCards'] - before['visibleCards']} more devices", before["more"]
    assert before["more"]["expanded"] == "false", before["more"]
    # The card facts and the search/sort controls stay visible.
    assert "Bounds" in before["firstCardText"] or "Direct measured" in before["firstCardText"], before["firstCardText"][:300]
    assert before["inputVisible"] is True, before
    assert before["sortVisible"] is True, before

    # One tap reveals every card.
    expanded = result["expanded"]
    assert expanded, "the reveal button must expand the device grid"
    assert expanded["visibleCards"] == before["totalCards"], expanded["visibleCards"]
    assert expanded["more"]["expanded"] == "true", expanded["more"]
    # The button is hidden for real once expanded: .btn must not override [hidden].
    assert expanded["more"]["visible"] is False, expanded["more"]

    # Search finds a card that was hidden in the initial batch, and a query
    # with no matches still shows the empty state rather than an empty grid.
    assert result["searched"], result
    assert result["searched"]["query"], result["searched"]
    assert result["searched"]["visibleCards"] >= 1, result["searched"]
    assert result["searched"]["docOverflow"] is False, result["searched"]["overflow"]
    assert "No matching devices" in result["empty"]["emptyText"], result["empty"]["emptyText"]
    assert result["empty"]["totalCards"] == 0, result["empty"]


def test_desktop_devices_keeps_the_full_unbatched_grid() -> None:
    if _PW is None:
        pytest.skip("Playwright / Chromium not available; browser e2e is optional")
    result = _run_page(_DEVICES_SCRIPT, _api(), width=1440, height=900)
    assert not result["pageErrors"], result["pageErrors"]
    before = result["before"]
    assert before["docOverflow"] is False, before["overflow"]
    assert before["totalCards"] == 34, before["totalCards"]
    assert before["visibleCards"] == before["totalCards"], before["visibleCards"]
    assert before["more"] is None or before["more"]["visible"] is False, before["more"]


def test_phone_quality_height_is_bounded_with_channel_rows_reachable() -> None:
    """dev.16 P1: Data quality at 390x844 is a bounded channel list, not 41 rows."""
    if _PW is None:
        pytest.skip("Playwright / Chromium not available; browser e2e is optional")
    result = _run_page(_QUALITY_SCRIPT, _api(), width=390)
    assert not result["pageErrors"], result["pageErrors"]
    before = result["before"]
    assert before["docOverflow"] is False, before["overflow"]
    assert before["bodyOverflow"] is False, before["overflow"]
    assert before["height"] < 4500, before["height"]
    # All 41 rows stay in the DOM; only the first batch is visible on a phone.
    assert before["totalRows"] == 41, before["totalRows"]
    assert 8 <= before["visibleRows"] <= 15, before["visibleRows"]
    assert before["names"] and before["raws"] and all(before["raws"]), before["raws"][:3]
    assert all(not n.startswith(("plug_", "refoss_")) for n in before["names"]), before["names"]
    # Compact rows: ~80 px, or ~107 px when the first row's value+score wrap.
    assert before["firstRowH"] is not None and before["firstRowH"] <= 110, before["firstRowH"]
    assert before["more"], before
    assert before["more"]["visible"] is True, before["more"]
    assert before["more"]["h"] >= 44, before["more"]
    assert before["more"]["text"] == f"Show {before['totalRows'] - before['visibleRows']} more channels", before["more"]
    assert before["more"]["expanded"] == "false", before["more"]
    # Only the issue groups' existing closed disclosures remain: live13 has
    # two groups with >12 affected channels (27 phase_unknown, 13
    # missing_sample) and a 1-channel sensor_unavailable group.
    assert len(before["details"]) == 2, before["details"]
    assert all(d["cls"].startswith("issue-more") for d in before["details"]), before["details"]
    assert all(d["open"] is False for d in before["details"]), before["details"]
    assert before["chipDetails"] == 2 and before["issueRows"] == 3, before
    assert all(f["visible"] for f in before["filters"]), before["filters"]
    # One tap reveals every channel row.
    expanded = result["expanded"]
    assert expanded, "the reveal button must expand the channel list"
    assert expanded["visibleRows"] == before["totalRows"], expanded["visibleRows"]
    assert expanded["more"]["expanded"] == "true", expanded["more"]
    # The button is hidden for real once expanded: .btn must not override [hidden].
    assert expanded["more"]["visible"] is False, expanded["more"]
    # The quality filter still filters the real dataset after batching.
    filtered = result["filtered"]
    assert filtered, result
    assert filtered["totalRows"] == 27, filtered["totalRows"]
    assert filtered["more"]["text"] == f"Show {filtered['totalRows'] - filtered['visibleRows']} more channels", filtered["more"]


def test_desktop_quality_keeps_every_channel_row_visible() -> None:
    if _PW is None:
        pytest.skip("Playwright / Chromium not available; browser e2e is optional")
    result = _run_page(_QUALITY_SCRIPT, _api(), width=1440, height=900)
    assert not result["pageErrors"], result["pageErrors"]
    before = result["before"]
    assert before["docOverflow"] is False, before["overflow"]
    assert before["totalRows"] == 41, before["totalRows"]
    assert before["visibleRows"] == before["totalRows"], before["visibleRows"]
    assert before["more"] is None or before["more"]["visible"] is False, before["more"]


_ALL_VIEWS_SCRIPT = r"""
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
    // The 2026-12-25 capture predates typed topology: /topology/v3 answered
    // 400, exactly as the live engine did (test_panel_topology12).
    const status = key === '/topology/v3' && api[key] && api[key].error ? 400 : 200;
    return route.fulfill({ status, contentType: 'application/json', body: JSON.stringify(api[key]) });
  });
  for (const [name, source] of Object.entries(modules)) {
    await page.route('http://panel.test' + ingress + 'ui/' + name, route =>
      route.fulfill({ status: 200, contentType: 'text/javascript', body: source }));
  }
  await page.route('http://panel.test' + ingress, route =>
    route.fulfill({ status: 200, contentType: 'text/html', body: html }));
  await page.goto('http://panel.test' + ingress + '#/overview', { waitUntil: 'domcontentloaded' });
  await page.waitForTimeout(900);
  const views = {};
  for (const view of ['overview', 'devices', 'topology', 'matrix', 'quality', 'help']) {
    await page.evaluate((v) => { location.hash = '#/' + v; }, view);
    await page.waitForTimeout(700);
    views[view] = await page.evaluate(() => ({
      height: document.documentElement.scrollHeight,
      docOverflow: document.documentElement.scrollWidth > window.innerWidth,
    }));
  }
  console.log('__RESULT__' + JSON.stringify({ views, pageErrors }));
  await browser.close();
})().catch(e => { console.error('SCRIPT_FAIL', e); process.exit(2); });
"""


def test_all_six_primary_views_stay_under_the_phone_height_bound() -> None:
    """dev.16 P1: every primary view is < ~4,500 px at 390x844.

    Before the phone compaction CSS Overview was 5,445 px and Topology
    5,231 px on the live dev.15 payload; Devices and Data quality were over
    12,000 / 6,800 px.  The stat tiles now sit two per row, key/value rows
    stay two-column and Topology edge rows carry their evidence and 44 px
    controls in ~120 px instead of ~190 px.
    """
    if _PW is None:
        pytest.skip("Playwright / Chromium not available; browser e2e is optional")
    result = _run_page(_ALL_VIEWS_SCRIPT, _api(), width=390)
    assert not result["pageErrors"], result["pageErrors"]
    for view, info in result["views"].items():
        assert info["docOverflow"] is False, (view, info)
        assert info["height"] < 4500, (view, info["height"])
