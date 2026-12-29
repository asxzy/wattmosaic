"""P1-12: Topology counts, readability and the 390 px height budget.

Live dev.13 reports ``unplaced_devices: 0`` and ``unplaced_circuits: 15`` under
a Devices tile of 23.  The old hint printed only the 15 as "15 unplaced
measurements", which read as if 15 more devices were missing.  The summary
states the split in the payload's own terms ("0 devices / 15 measurements
unplaced"), says once how the three numbers relate (34 devices in Home
Assistant vs 23 placed on circuits vs 45 measurement endpoints), and the page
no longer opens every nested circuit by default on a phone.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tests.unit.panel_harness import EVENT_DOM_SHIM, lit, node_path, run_esm

REPO_ROOT = Path(__file__).resolve().parents[2]
LIVE13 = REPO_ROOT / "tests" / "fixtures" / "v3_live_2026-12-25"
LIVE24 = REPO_ROOT / "tests" / "fixtures" / "v3_live_2026-12-24"


def _load(folder: Path, name: str) -> dict:
    return json.loads((folder / f"{name}.json").read_text(encoding="utf-8"))


def _require_node() -> None:
    if not node_path():
        pytest.skip("node is not installed; the panel does not need it at runtime")


def _summary_text(folder: Path) -> str:
    _require_node()
    program = (
        "import { topologySummary, topologyModel } from './view-topology.js';\n"
        f"const model = topologyModel({{ v3: {lit(_load(folder, 'topology_v3'))}, "
        f"endpoints: {lit(_load(folder, 'endpoints'))}, tree: {lit(_load(folder, 'topology_tree'))}, "
        f"health: {lit(_load(folder, 'health'))} }});\n"
        f"const out = topologySummary(model, {lit(_load(folder, 'topology_tree'))});\n"
        "console.log(JSON.stringify({ text: out.textContent }));\n"
    )
    return run_esm(program, shim=EVENT_DOM_SHIM)["text"]


def test_topology_summary_states_unplaced_split_in_payload_terms_live13() -> None:
    """live13: 0 unplaced devices / 15 unplaced measurements is not '15 unplaced measurements'."""
    text = _summary_text(LIVE13)
    assert "15 measurement circuits unplaced" in text, text
    assert "0 devices" not in text, text
    assert "15 unplaced measurements" not in text and "15 unplaced measurement circuits" in text, text
    assert "0 unplaced devices" not in text, text
    # Counts themselves stay the engine's numbers.
    assert "23" in text and "45" in text


def test_topology_summary_states_unplaced_split_in_payload_terms_live24() -> None:
    """live24: 2 unplaced devices / 10 unplaced measurements uses the same split wording."""
    text = _summary_text(LIVE24)
    assert "2 devices / 10 measurement circuits unplaced" in text, text
    assert "12 unplaced" not in text, text
    assert "10 unplaced measurements" not in text, text
    assert "2 unplaced devices" not in text, text


@pytest.mark.parametrize("folder, placed", [(LIVE13, 23), (LIVE24, 21)], ids=["live13", "live24"])
def test_topology_summary_explains_ha_devices_vs_placed_circuits_vs_endpoints(folder: Path, placed: int) -> None:
    """One line explains 34 HA devices vs the placed count vs 45 endpoints.

    Dev.41: placed on circuits is ``devices - unplaced_devices`` (live24:
    23 - 2 = 21), never the tree's devices count including unplaced rows.
    """
    text = _summary_text(folder)
    assert "34 devices in Home Assistant" in text, text
    assert f"{placed} placed on circuits" in text, text
    assert "45 measurement endpoints" in text, text


def test_topology_hierarchy_default_does_not_open_every_nested_branch() -> None:
    """A phone's first paint shows the first panel and its direct circuits only."""
    _require_node()
    live13 = {name: _load(LIVE13, name) for name in (
        "health", "status", "topology_tree", "topology_v3", "endpoints",
        "topology_versions", "matrix",
    )}
    api = {
        "/topology/v3": live13["topology_v3"],
        "/topology/versions": live13["topology_versions"],
        "/endpoints": live13["endpoints"],
        "/topology/tree": live13["topology_tree"],
        "/status": live13["status"],
        "/health": live13["health"],
    }
    program = (
        "const __requests = [];\n"
        "globalThis.__api = globalThis.__api || {};\n"
        "globalThis.__http_status = { '/topology/v3': 400 };\n"
        "globalThis.fetch = async (url) => {\n"
        "  const key = String(url).replace(/^.*\\/api\\/v1/, '').split('?')[0];\n"
        "  __requests.push(key);\n"
        "  if (key in globalThis.__api) {\n"
        "    const code = globalThis.__http_status[key] || 200;\n"
        "    return { ok: code < 400, status: code, text: async () => JSON.stringify(globalThis.__api[key]) };\n"
        "  }\n"
        "  return { ok: false, status: 404, text: async () => '{}' };\n"
        "};\n"
        "Node.prototype.scrollIntoView = function () {};\n"
        "Node.prototype.focus = function () {};\n"
        "Node.prototype.querySelectorAll = function () { return []; };\n"
        "import { renderTopology } from './view-topology.js';\n"
        "import { slots } from './slots.js';\n"
        "import { topologyLearningBanner, topologyDiscoverSlot, discoverWindowSelect } from './view-discover.js';\n"
        "Object.assign(slots, { topologyLearningBanner, topologyDiscoverSlot, discoverWindowSelect, runDiscovery: () => {}, reviewTopologyEdges: () => {} });\n"
        f"globalThis.__api = {lit(api)};\n"
        "const root = document.createElement('div');\n"
        "document.body.append(root);\n"
        "await renderTopology(root, new AbortController().signal);\n"
        "const walk = (n, out = []) => { out.push(n); for (const c of n.children || []) if (c instanceof Node) walk(c, out); return out; };\n"
        "const hasClass = (n, cls) => String(n.className || '').split(/\\s+/).includes(cls);\n"
        "const rows = walk(root).filter((n) => hasClass(n, 'hier-row'));\n"
        "const status = walk(root).filter((n) => hasClass(n, 'hier-status')).map((n) => n.textContent)[0] || '';\n"
        "const expanded = walk(root).filter((n) => hasClass(n, 'hier-toggle') && n.getAttribute('aria-expanded') === 'true').length;\n"
        "console.log(JSON.stringify({\n"
        "  rowCount: rows.length,\n"
        "  kinds: rows.map((r) => r.dataset.kind),\n"
        "  expanded,\n"
        "  status,\n"
        "  text: root.textContent,\n"
        "}));\n"
    )
    out = run_esm(program, shim=EVENT_DOM_SHIM)
    # Before: the first panel opened to depth 2 (24 rows, including devices).
    assert out["rowCount"] <= 12, out
    assert out["kinds"].count("device") == 0, out["kinds"]
    assert out["expanded"] >= 1, out
    # Direct child circuits of the first panel are visible without expanding.
    assert "Refoss main panel lights CT1" in out["text"]
    assert "rows shown." in out["status"], out["status"]


def _playwright_and_browser():
    import shutil
    import subprocess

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
    for pattern in (
        "Library/Caches/ms-playwright/chromium-*/chrome-mac-*/"
        "Google Chrome for Testing.app/Contents/MacOS/Google Chrome for Testing",
        "Library/Caches/ms-playwright/chromium_headless_shell-*/"
        "chrome-headless-shell-*/chrome-headless-shell",
        ".cache/ms-playwright/chromium-*/chrome-linux/chrome",
    ):
        matches = sorted(home.glob(pattern))
        if matches:
            return node, playwright_dir, str(matches[-1])
    return None


def test_topology_live13_is_compact_at_390_and_summary_tap_targets_are_44px() -> None:
    """P1-12: live dev.13 Topology was 5,351 px at 390; target < ~3,500 px.

    Also asserts the endpoint/edge disclosures are >= 44 px tall, the row count
    is visible (not clipped to a 1 px box) and no text in the view is cut off.
    """
    pw = _playwright_and_browser()
    if pw is None:
        pytest.skip("Playwright / Chromium not available; browser e2e is optional")
    node, playwright_dir, exe = pw
    import json as _json
    import subprocess
    import tempfile

    ui_dir = REPO_ROOT / "addon" / "ui"
    live = {name: _load(LIVE13, name) for name in (
        "health", "status", "snapshot", "devices", "matrix", "endpoints",
        "residuals", "diagnostics", "quality", "topology_tree", "topology_v3",
        "topology_versions",
    )}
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
        "/topology/versions": live["topology_versions"],
    }
    index_html = (ui_dir / "index.html").read_text(encoding="utf-8")
    css = (ui_dir / "app.css").read_text(encoding="utf-8")
    matrix_css = (ui_dir / "matrix.css").read_text(encoding="utf-8")
    ingress = "/api/hassio_ingress/fake-token/"
    html = (
        index_html.replace('<link rel="stylesheet" href="ui/app.css">', f"<style>{css}</style>")
        .replace('<link rel="stylesheet" href="ui/matrix.css">', f"<style>{matrix_css}</style>")
        .replace('<script type="module" src="ui/main.js"></script>',
                 f'<script type="module" src="{ingress}ui/main.js"></script>')
    )
    modules = {p.name: p.read_text(encoding="utf-8") for p in ui_dir.glob("*.js")}
    script = r"""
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
    if (!(key in api)) {
      return route.fulfill({ status: 404, contentType: 'application/json',
        body: JSON.stringify({ error: 'not_found', detail: 'Not Found', retryable: false }) });
    }
    const status = key === '/topology/v3' ? 400 : 200;
    return route.fulfill({ status, contentType: 'application/json', body: JSON.stringify(api[key]) });
  });
  for (const [name, source] of Object.entries(modules)) {
    await page.route('http://panel.test' + ingress + 'ui/' + name, route =>
      route.fulfill({ status: 200, contentType: 'text/javascript', body: source }));
  }
  await page.route('http://panel.test' + ingress, route =>
    route.fulfill({ status: 200, contentType: 'text/html', body: html }));
  await page.goto('http://panel.test' + ingress + '#/topology', { waitUntil: 'domcontentloaded' });
  await page.waitForTimeout(900);
  const out = await page.evaluate(() => {
    const doc = document.documentElement;
    const details = [...document.querySelectorAll('#view details')].map((d) => ({
      cls: d.className, open: d.open,
      summary: (d.querySelector('summary') || {}).textContent || '',
      summaryH: Math.round((d.querySelector('summary') || {getBoundingClientRect: () => ({height: 0})}).getBoundingClientRect().height),
      visibleChildren: [...d.children].filter((c) => c.tagName !== 'summary' && c.checkVisibility()).length,
    }));
    const hs = document.querySelector('#topology-hierarchy .hier-status');
    const hsBox = hs ? hs.getBoundingClientRect() : { width: 0, height: 0 };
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
    return {
      height: doc.scrollHeight,
      docOverflow: doc.scrollWidth > window.innerWidth,
      details,
      hierStatus: hs ? { text: hs.textContent, w: Math.round(hsBox.width), h: Math.round(hsBox.height) } : null,
      hierRows: document.querySelectorAll('#topology-hierarchy .hier-row').length,
      visibleChannels: [...document.querySelectorAll('#topology-channels .channel-row')].filter((e) => e.checkVisibility()).length,
      body: document.querySelector('#view').textContent,
      clipped,
      counts: (document.querySelector('#view .topo-counts-note') || {}).textContent || '',
    };
  });
  console.log('__RESULT__' + JSON.stringify({ out, pageErrors }));
  await browser.close();
})().catch(e => { console.error('SCRIPT_FAIL', e); process.exit(2); });
"""
    with tempfile.TemporaryDirectory(prefix="wm-topo12-") as tmp:
        payload_path = Path(tmp) / "bundle.json"
        payload_path.write_text(
            _json.dumps({"html": html, "api": api, "modules": modules}),
            encoding="utf-8",
        )
        completed = subprocess.run(
            [node, "-e", script, exe, str(payload_path), ingress, "390", "844"],
            capture_output=True, text=True,
            env={"NODE_PATH": playwright_dir, "PATH": "/usr/bin:/bin:/usr/local/bin"},
            timeout=60,
        )
    assert completed.returncode == 0, completed.stderr
    result = _json.loads(completed.stdout.split("__RESULT__", 1)[1].strip().splitlines()[0])
    out = result["out"]
    assert result["pageErrors"] == [], result["pageErrors"]
    assert out["docOverflow"] is False, out
    # Target from the spec: live dev.13 at 390 drops from 5,351 px to < ~3,500.
    assert out["height"] < 3550, out["height"]
    assert out["hierRows"] <= 12, out["hierRows"]
    assert out["visibleChannels"] == 5, out["visibleChannels"]
    by_cls = {d["cls"]: d for d in out["details"]}
    assert by_cls["topo-more-channels"]["open"] is False
    assert by_cls["topo-more-channels"]["summaryH"] >= 44, by_cls["topo-more-channels"]
    assert by_cls["error-detail"]["summaryH"] >= 44, by_cls["error-detail"]
    assert out["hierStatus"]["text"].endswith("rows shown."), out["hierStatus"]
    assert out["hierStatus"]["w"] > 20 and out["hierStatus"]["h"] > 8, out["hierStatus"]
    assert out["clipped"] == [], out["clipped"]
    assert "15 measurement circuits unplaced" in out["body"]
    assert "15 unplaced measurements" not in out["body"]
    assert "34 devices in Home Assistant" in out["counts"]
    assert "23 placed on circuits" in out["counts"]
    assert "45 measurement endpoints" in out["counts"]

