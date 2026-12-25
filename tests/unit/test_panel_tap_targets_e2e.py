"""Phone tap-target audit (dev.16 P1): every interactive control is >=44x44 at 390x844.

Runs the real panel (index.html, app.css, matrix.css and every ES module) in
Chromium via Playwright against the captured 2026-12-24 v3 fixtures and walks
all six primary views: Overview, Devices, Topology, Matrix, Data quality and
Help.

Selector rule (documented so the exclusion is explicit, not a silent skip):

* measure every visible ``a[href]``, ``button``, ``summary``, ``select``,
  ``input:not([type=hidden])``, ``[role="button"]``, clickable table header
  (``th[tabindex]``), clickable matrix row header (``th.matrix-row-clickable``),
  draggable hierarchy row (``.hier-row[draggable="true"]``) and matrix cell
  button (``.matrix-cell-btn``) inside the topbar, the status/error banner,
  ``#view``, the footer and the skip link;
* EXCLUDE an inline text link that sits inside running prose (``p``, ``li``,
  ``dd``) with no adjacent control (no sibling/child ``button``, ``input``,
  ``select``, ``summary`` or ``.btn``) and no explicit control class
  (``.btn``, ``.status-banner-link``, ``.v3-provenance``, ``.help-link``).
  Those are sentence links, not standalone controls;
* after the six-view pass, expand the Topology hierarchy and measure every
  ``.hier-link`` device link, which is a control in its own right.

Playwright and Chromium are development-only; the test skips when missing.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
UI_DIR = REPO_ROOT / "addon" / "ui"
LIVE = REPO_ROOT / "tests" / "fixtures" / "v3_live_2026-12-24"

_BROWSER_GLOBS = (
    "Library/Caches/ms-playwright/chromium-*/chrome-mac-*/"
    "Google Chrome for Testing.app/Contents/MacOS/Google Chrome for Testing",
    "Library/Caches/ms-playwright/chromium_headless_shell-*/"
    "chrome-headless-shell-*/chrome-headless-shell",
    ".cache/ms-playwright/chromium-*/chrome-linux/chrome",
)


def _pw():
    import shutil

    node = shutil.which("node")
    if not node:
        return None
    probe = subprocess.run(
        [node, "-e", "console.log(require.resolve('playwright'))"],
        capture_output=True, text=True,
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

_SCRIPT = r"""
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
  await page.goto('http://panel.test' + ingress + '#/overview', { waitUntil: 'domcontentloaded' });
  await page.waitForTimeout(900);

  const views = ['overview', 'devices', 'topology', 'matrix', 'quality', 'help'];
  const out = { views: {}, rawProseExcluded: [], expandedTopology: null, chrome: null, pageErrors };
  for (const view of views) {
    await page.evaluate((v) => { location.hash = '#/' + v; }, view);
    await page.waitForTimeout(700);
    out.views[view] = await page.evaluate(() => {
      const isProseInlineLink = (el) => {
        if (el.tagName !== 'A') return false;
        const cls = String(el.className || '');
        if (/\b(btn|status-banner-link|v3-provenance|help-link)\b/.test(cls)) return false;
        const block = el.closest('p, li, dd');
        if (!block) return false;
        const hasAdjacentControl = Boolean(block.querySelector('button, input, select, summary, .btn, [role="button"]'));
        return !hasAdjacentControl;
      };
      const visible = (el) => el.checkVisibility({ visibilityProperty: true })
        && (el.getClientRects().length > 0);
      const inScope = (el) => Boolean(el.closest('.topbar, #banner, #view, .status-banner, .footer, .skip-link'));
      const selector = [
        'a[href]', 'button', 'summary', 'select', 'input:not([type="hidden"])',
        '[role="button"]', 'th[tabindex]', 'th.matrix-row-clickable',
        '.hier-row[draggable="true"]', '.matrix-cell-btn',
      ].join(',');
      const offenders = [];
      let measured = 0;
      for (const el of document.querySelectorAll(selector)) {
        if (!inScope(el) || !visible(el)) continue;
        if (isProseInlineLink(el)) continue;
        const r = el.getBoundingClientRect();
        if (r.width === 0 || r.height === 0) continue;
        measured += 1;
        if (r.width < 44 - 0.5 || r.height < 44 - 0.5) {
          offenders.push({
            tag: el.tagName,
            cls: String(el.className || '').slice(0, 48),
            text: (el.textContent || '').trim().replace(/\s+/g, ' ').slice(0, 32),
            w: Math.round(r.width * 10) / 10,
            h: Math.round(r.height * 10) / 10,
          });
        }
      }
      return { measured, offenders };
    });
  }
  out.chrome = await page.evaluate(() => {
    const rect = (el) => {
      if (!el) return null;
      const r = el.getBoundingClientRect();
      return { w: Math.round(r.width * 10) / 10, h: Math.round(r.height * 10) / 10 };
    };
    return {
      helpLinks: [...document.querySelectorAll('#view .help-link')].map(rect),
      footerHelp: rect(document.querySelector('.footer a')),
      skipLink: rect(document.querySelector('.skip-link')),
    };
  });
  // Expanded Topology: 21 device hierarchy links were 21 px tall after Expand all.
  await page.evaluate(() => { location.hash = '#/topology'; });
  await page.waitForTimeout(700);
  const expandAll = page.locator('#view button:has-text("Expand all")');
  await expandAll.first().click();
  await page.waitForTimeout(300);
  out.expandedTopology = await page.evaluate(() => {
    const visible = (el) => el.checkVisibility({ visibilityProperty: true })
      && (el.getClientRects().length > 0);
    const links = [...document.querySelectorAll('#view .hier-link')].filter(visible);
    const offenders = [];
    let minH = null;
    for (const el of links) {
      const r = el.getBoundingClientRect();
      const h = Math.round(r.height * 10) / 10;
      minH = minH === null ? h : Math.min(minH, h);
      if (r.width < 44 - 0.5 || r.height < 44 - 0.5) {
        offenders.push({
          cls: String(el.className || '').slice(0, 48),
          text: (el.textContent || '').trim().replace(/\s+/g, ' ').slice(0, 32),
          w: Math.round(r.width * 10) / 10,
          h,
        });
      }
    }
    return { count: links.length, minH, offenders };
  });
  console.log('__RESULT__' + JSON.stringify(out));
  await browser.close();
})().catch(e => { console.error('SCRIPT_FAIL', e); process.exit(2); });
"""


def _api() -> dict:
    mapping = {
        "topology_tree": "/topology/tree",
        "topology_v3": "/topology/v3",
        "versions_404": "/topology/versions",
        "mapping_404": "/mapping",
    }
    names = ("health", "status", "snapshot", "devices", "matrix", "endpoints",
             "residuals", "quality", "diagnostics", "groups",
             "topology_tree", "topology_v3", "versions_404", "mapping_404")
    out = {}
    for n in names:
        path = LIVE / f"{n}.json"
        if path.exists():
            out[mapping.get(n, f"/{n}")] = json.loads(path.read_text(encoding="utf-8"))
    return out


def _audit(width: int = 390, height: int = 844) -> dict:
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

    with tempfile.TemporaryDirectory(prefix="wm-tap-") as tmp:
        payload_path = Path(tmp) / "bundle.json"
        payload_path.write_text(
            json.dumps({"html": html, "api": _api(), "modules": modules}),
            encoding="utf-8",
        )
        completed = subprocess.run(
            [node, "-e", _SCRIPT, exe, str(payload_path), ingress, str(width), str(height)],
            capture_output=True, text=True,
            env={"NODE_PATH": playwright_dir, "PATH": "/usr/bin:/bin:/usr/local/bin"},
            timeout=90,
        )
    assert completed.returncode == 0, f"browser script failed: {completed.stderr}"
    return json.loads(completed.stdout.split("__RESULT__", 1)[1].strip().splitlines()[0])


def test_phone_tap_targets_are_at_least_44px_across_primary_views() -> None:
    """dev.16 P1: nav, Advanced, Why? links, banner links, Refresh, tree
    expanders, quality tabs and matrix headers/cells are all 44x44 on a phone."""
    if _PW is None:
        pytest.skip("Playwright / Chromium not available; browser e2e is optional")
    out = _audit()
    assert not out["pageErrors"], out["pageErrors"]
    assert set(out["views"]) == {"overview", "devices", "topology", "matrix", "quality", "help"}
    for view, report in out["views"].items():
        assert report["measured"] >= 8, (view, report)
        assert not report["offenders"], (view, report["offenders"][:12])
    # Footer Help and the skip link are 44x44, every Help link is 44 wide/tall.
    assert out["chrome"]["footerHelp"] and out["chrome"]["footerHelp"]["w"] >= 44 - 0.5 and out["chrome"]["footerHelp"]["h"] >= 44 - 0.5, out["chrome"]
    assert out["chrome"]["skipLink"] and out["chrome"]["skipLink"]["w"] >= 44 - 0.5 and out["chrome"]["skipLink"]["h"] >= 44 - 0.5, out["chrome"]
    assert out["chrome"]["helpLinks"], out["chrome"]
    assert all(r["w"] >= 44 - 0.5 and r["h"] >= 44 - 0.5 for r in out["chrome"]["helpLinks"]), out["chrome"]
    # After Expand all, the device hierarchy links are 44 px tall, none short.
    expanded = out["expandedTopology"]
    assert expanded and expanded["count"] > 0, expanded
    assert not expanded["offenders"], expanded["offenders"][:12]
