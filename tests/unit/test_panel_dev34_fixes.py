"""dev.34 panel polish J1–J5.

Every test executes the real shipped ES modules under node through
``tests.unit.panel_harness`` (and Chromium via Playwright where noted):

* J1 — one shared accounted-percent rule for the Overview "Accounted for"
  tile (first paint + 8 s live poll), the Still-learning notice, and legacy
  payloads unchanged.
* J2 — 390 px topbar height budget with Advanced open (all 9 links visible,
  >= 44 px tall, no horizontal overflow, closed unchanged).
* J3 — Diagnostics head-actions Refresh button repaints with keepScroll.
* J4 — Debug reader-kind member rows show the plain reader name, never a raw
  evidence id while Raw IDs is off.
* J5 — device-detail estimate footnote plain wording.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from tests.unit.panel_harness import EVENT_DOM_SHIM, lit, node_path, run_esm

REPO_ROOT = Path(__file__).resolve().parents[2]
UI_DIR = REPO_ROOT / "addon" / "ui"
DEV30_DIR = REPO_ROOT / "tests" / "fixtures" / "v3_live_dev30_2026-12-27"

RAW_ID_RE = r"refoss_|plug_?[0-9a-f]{6,}|pd_from_ha_|dev_auto_|mdl-|mset-|topo-\d|map-\d|hae-|evd-|vec_\d"

LIVE_DEV33_RECON = {
    "main_w": 8247.393,
    "identified_w": 0.2,
    "group_w": 0.0,
    "unknown_w": None,
    "residual_w": 8237.755000000001,
    "export_w": None,
    "meter_spread_w": None,
}

LEGACY_RECON = {
    "main_power_w": 1500.0,
    "accounted_fraction": 0.6,
    "unknown_residual_w": 600.0,
    "direct_measured_w": 400.0,
    "inferred_w": 300.0,
    "model_estimated_w": 150.0,
    "configured_prior_w": 50.0,
    "reconciliation_error_w": 5.0,
}


def _require_node() -> None:
    if not node_path():
        pytest.skip("node is not installed; the panel does not need it at runtime")


def _load(name: str):
    return json.loads((DEV30_DIR / f"{name}.json").read_text(encoding="utf-8"))


_WALK = r"""
const walk = (n, out = []) => {
  if (!n || !(n instanceof Node)) return out;
  out.push(n);
  for (const c of n.children || []) if (c instanceof Node) walk(c, out);
  return out;
};
const hasClass = (n, cls) => String((n && n.className) || '').split(/\s+/).includes(cls);
const hiddenOf = (n) => Boolean(n && (n.hidden === true || (n.attrs && n.attrs.hidden !== undefined)));
const visibleText = (root) => {
  const parts = [];
  const rec = (n) => {
    if (!n) return;
    if (n instanceof Node) {
      if (hiddenOf(n)) return;
      for (const c of n.children || []) {
        if (c instanceof Node) rec(c); else parts.push(String(c));
      }
      if (n._text && !(n.children || []).length) parts.push(String(n._text));
    } else { parts.push(String(n)); }
  };
  rec(root);
  return parts.join(' ').replace(/\s+/g, ' ').trim();
};
const statsOf = (root) => walk(root).filter((n) => hasClass(n, 'stat')).map((c) => {
  const kids = c.children || [];
  const label = (kids.find((n) => hasClass(n, 'stat-label')) || {}).textContent || '';
  const val = kids.find((n) => hasClass(n, 'stat-value')) || { children: [] };
  const units = (val.children || []).filter((n) => hasClass(n, 'unit')).map((n) => n.textContent);
  const value = (val._text || '') + (val.children || []).filter((n) => typeof n === 'string' || !hasClass(n, 'unit'))
    .map((n) => (typeof n === 'string' ? n : n.textContent)).join('');
  const hint = (kids.find((n) => hasClass(n, 'stat-hint')) || {}).textContent || '';
  return { label, value, units, hint };
});
"""

_TILE_SHIM = EVENT_DOM_SHIM + r"""
if (!('hidden' in Node.prototype)) {
  Object.defineProperty(Node.prototype, 'hidden', {
    get() { return this._hidden === true; },
    set(v) { this._hidden = Boolean(v); },
    configurable: true,
  });
}
Node.prototype.removeAttribute = function () {};
Node.prototype.setAttribute = function (k, v) { this.attrs[k] = String(v); if (k === 'id') this.id = String(v); };
const _origGet = document.getElementById.bind(document);
document.getElementById = (id) => _origGet(id) || null;
if (!document.querySelector) document.querySelector = () => null;
if (!document.querySelectorAll) document.querySelectorAll = () => [];
const __matches = (n, part) => {
  if (!(n instanceof Node)) return false;
  const cls = part.startsWith('.') ? part.slice(1) : null;
  if (cls && !cls.includes('.')) return hasClass(n, cls);
  if (cls) return cls.split('.').every((c) => hasClass(n, c));
  return String(n.tagName || '').toLowerCase() === String(part).toLowerCase();
};
const __findAll = (node, parts, out) => {
  for (const c of node.children || []) {
    if (!(c instanceof Node)) continue;
    if (__matches(c, parts[0])) {
      if (parts.length === 1) out.push(c);
      else __findAll(c, parts.slice(1), out);
    } else {
      __findAll(c, parts, out);
    }
  }
  return out;
};
Node.prototype.querySelector = function (sel) {
  return __findAll(this, String(sel).trim().split(/\s+/), [])[0] || null;
};
Node.prototype.querySelectorAll = function (sel) {
  return __findAll(this, String(sel).trim().split(/\s+/), []);
};
"""

_OK_HEALTH = {
    "status": "ok",
    "engine_version": "0.3.0-dev.33",
    "details": {"topology": {"status": "structural"}},
}


# --------------------------------------------------------------------------- #
# J1 — shared accounted-percent rule across first paint, poll and notice
# --------------------------------------------------------------------------- #


def _accounted_poll(recon: dict, snapshot: dict | None = None, health: dict | None = None) -> dict:
    """Render overviewStats, then run updateOverviewLive twice (same live data)."""
    _require_node()
    h = health if health is not None else _OK_HEALTH
    snap = snapshot if snapshot is not None else {
        "reconciliation": recon,
        "system_quality": {"overall_score": 0.96},
    }
    program = (
        _WALK
        + "import { overviewStats } from './view-overview.js';\n"
        + "import { state, updateOverviewLive } from './core.js';\n"
        + f"const health = {lit(h)};\n"
        + f"const snap = {lit(snap)};\n"
        + f"const recon = {lit(recon)};\n"
        + "const statsNode = overviewStats(health, null, recon, snap);\n"
        + "const before = statsOf(statsNode);\n"
        + "const root = document.createElement('div'); root.id = 'view'; document.body.append(root);\n"
        + "root.append(statsNode);\n"
        + "state.view = 'overview';\n"
        + "updateOverviewLive(health, null, snap, []);\n"
        + "const after = statsOf(root);\n"
        + "updateOverviewLive(health, null, snap, []);\n"
        + "const again = statsOf(root);\n"
        + "console.log(JSON.stringify({ before, after, again }));\n"
    )
    return run_esm(program, shim=_TILE_SHIM)


def _accounted_notice(recon: dict) -> str | None:
    """Still-learning notice text for a live-shaped snapshot (one device load)."""
    _require_node()
    health = {
        "status": "ok",
        "ha_connected": True,
        "engine_version": "0.3.0-dev.33",
        "details": {
            "topology": {"configured": True, "devices": 38, "status": "structural"},
            "learning_status": {"active": True, "persisted": {"total": 0}},
        },
    }
    status = {"learning": {"active": True}, "inference": {}}
    snapshot = {
        "reconciliation": recon,
        "system_quality": {"overall_score": 0.96},
        "device_estimates": [
            {"subject_kind": "device", "subject_id": "dev_auto_load_a",
             "status": "unknown", "identifiability": "insufficient_evidence",
             "point_w": None, "method": "none"},
        ],
    }
    program = (
        "import { overviewFirstRunState } from './view-overview.js';\n"
        + f"const node = overviewFirstRunState({lit(health)}, {lit(status)}, "
        + f"{lit(recon)}, {lit(snapshot)});\n"
        + "console.log(JSON.stringify({ text: node ? node.textContent : null }));\n"
    )
    out = run_esm(program, shim=EVENT_DOM_SHIM)
    return out["text"]


def test_j1_live_poll_keeps_under_one_percent_on_tile() -> None:
    out = _accounted_poll(LIVE_DEV33_RECON)
    for phase in ("before", "after", "again"):
        tile = out[phase][1]
        assert tile["label"] == "Accounted for", (phase, tile)
        assert tile["value"] == "<1%", (phase, tile)
        # The tile has no unit, and the poll must not duplicate or blank it.
        assert tile["units"] == [], (phase, tile)
        assert tile["hint"] == "Under 0.5% of main power is attributed to a device yet", (phase, tile)


def test_j1_live_poll_notice_says_under_one_percent() -> None:
    text = _accounted_notice(LIVE_DEV33_RECON) or ""
    assert "Still learning" in text, text
    assert "Accounted for says <1%" in text, text
    assert "Accounted for says 0%" not in text, text
    assert "only 0.20 W of 8,247 W" in text, text


@pytest.mark.parametrize(
    "recon, value, hint",
    [
        ({**LIVE_DEV33_RECON, "identified_w": 0.0}, "0%", "Attributed to a device"),
        ({**LIVE_DEV33_RECON, "identified_w": 0.0049 * 8247.393, "group_w": 0.0}, "<1%",
         "Under 0.5% of main power is attributed to a device yet"),
        ({**LIVE_DEV33_RECON, "identified_w": 0.005 * 8247.393, "group_w": 0.0}, "1%",
         "Attributed to a device"),
        ({**LIVE_DEV33_RECON, "identified_w": 4123.6965, "group_w": 0.0}, "50%",
         "Attributed to a device"),
        ({**LIVE_DEV33_RECON, "identified_w": None, "group_w": None}, "—",
         "Attributed to a device"),
    ],
)
def test_j1_accounted_boundaries_and_poll_agree(recon, value, hint) -> None:
    out = _accounted_poll(recon)
    for phase in ("before", "after", "again"):
        tile = out[phase][1]
        assert tile["value"] == value, (phase, tile)
        assert tile["units"] == [], (phase, tile)
        assert tile["hint"] == hint, (phase, tile)


def test_j1_direct_boundaries_for_shared_accounted_rule() -> None:
    _require_node()
    cases = [
        [None, "—"],
        [0, "0%"],
        [0.0049, "<1%"],
        [0.005, "1%"],
        [0.5, "50%"],
        [0.0024, "<1%"],
    ]
    program = (
        "import { accountedText, percent } from './core.js';\n"
        f"const cases = {lit(cases)};\n"
        "const out = cases.map(([v]) => [v, accountedText(v, false), accountedText(v, true)]);\n"
        "console.log(JSON.stringify({ out, p005: percent(0.005, 0), p05: percent(0.5, 0) }));\n"
    )
    out = run_esm(program, shim=EVENT_DOM_SHIM)
    rows = {r[0]: r for r in out["out"]}
    assert rows[None][1] == "—" and rows[None][2] == "—", rows
    assert rows[0][1] == "0%" and rows[0][2] == "0%", rows
    assert rows[0.0049][1] == "<1%", rows
    assert rows[0.005][1] == "1%" and rows[0.005][2] == "1%", rows
    assert rows[0.5][1] == "50%" and rows[0.5][2] == "50%", rows
    assert rows[0.0024][1] == "<1%", rows
    # Legacy keeps the old rounding rule: a tiny legacy fraction stays 0%.
    assert rows[0.0049][2] == "0%", rows
    assert out["p005"] == "1%" and out["p05"] == "50%", out


def test_j1_legacy_shape_unchanged_through_poll() -> None:
    out = _accounted_poll(LEGACY_RECON, snapshot={"reconciliation": LEGACY_RECON})
    for phase in ("before", "after", "again"):
        tile = out[phase][1]
        assert tile["value"] == "60%", (phase, tile)
        assert tile["hint"] == "Attributed to a device", (phase, tile)
    # Legacy tiny fraction unchanged (old rounding -> 0%, not "<1%").
    tiny = {**LEGACY_RECON, "accounted_fraction": 0.004}
    out2 = _accounted_poll(tiny, snapshot={"reconciliation": tiny})
    for phase in ("before", "after", "again"):
        assert out2[phase][1]["value"] == "0%", (phase, out2[phase][1])
        assert out2[phase][1]["hint"] == "Attributed to a device", (phase, out2[phase][1])


def test_j1_ha_down_poll_keeps_under_one_percent() -> None:
    down = {
        "status": "degraded",
        "ha_connected": False,
        "engine_version": "0.3.0-dev.33",
        "details": {"ha_connected": False, "ha_state": "disconnected", "topology": {"status": "structural"}},
    }
    out = _accounted_poll(LIVE_DEV33_RECON, health=down)
    for phase in ("before", "after", "again"):
        tile = out[phase][1]
        assert tile["value"] == "<1%", (phase, tile)
        assert tile["hint"] == "Under 0.5% of main power is attributed to a device yet", (phase, tile)


# --------------------------------------------------------------------------- #
# J2 — 390 px topbar height budget with Advanced open
# --------------------------------------------------------------------------- #

_BROWSER_GLOBS = (
    "Library/Caches/ms-playwright/chromium-*/chrome-mac-*/"
    "Google Chrome for Testing.app/Contents/MacOS/Google Chrome for Testing",
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
)


def _pw() -> tuple[str, str, str] | None:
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
    exe = None
    for pattern in _BROWSER_GLOBS:
        p = Path(pattern)
        if p.exists():
            exe = str(p)
            break
        matches = sorted(Path.home().glob(pattern))
        if matches:
            exe = str(matches[-1])
            break
    if not exe:
        return None
    return node, playwright_dir, exe


_PW = _pw()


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


def _fixture_api() -> dict:
    names = ("health", "status", "snapshot", "devices", "matrix", "endpoints",
             "residuals", "quality", "diagnostics")
    api = {f"/{name}": _load(name) for name in names}
    api["/topology/tree"] = _load("topology_tree")
    api["/topology/v3"] = _load("topology_v3")
    api["/events"] = []
    api["/runtime-metrics"] = {}
    api["/samples"] = {"samples": [], "count": 0}
    return api


_TOPBAR_SCRIPT = r"""
const { chromium } = require('playwright');
const fs = require('fs');
const [exe, payloadPath, ingress] = process.argv.slice(1);
const bundle = JSON.parse(fs.readFileSync(payloadPath, 'utf8'));
const { html, api, modules } = bundle;
(async () => {
  const browser = await chromium.launch({ executablePath: exe, headless: true, args: ['--no-sandbox'] });
  const page = await browser.newPage({ viewport: { width: 390, height: 844 } });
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
  const snap = () => page.evaluate(() => {
    const bar = document.querySelector('.topbar');
    const br = bar.getBoundingClientRect();
    const links = [...bar.querySelectorAll('.nav a, .nav details.nav-advanced > summary')]
      .filter((el) => {
        if (!el.checkVisibility) return true;
        return el.checkVisibility({ visibilityProperty: true });
      })
      .map((el) => {
        const r = el.getBoundingClientRect();
        return {
          text: (el.textContent || '').trim(),
          h: Math.round(r.height), w: Math.round(r.width),
          top: Math.round(r.top), bottom: Math.round(r.bottom),
          left: Math.round(r.left), right: Math.round(r.right),
          inside: r.top >= br.top - 0.5 && r.bottom <= br.bottom + 0.5 && r.left >= br.left - 0.5 && r.right <= br.right + 0.5,
          visible: r.width > 0 && r.height > 0,
        };
      });
    return {
      topbar: Math.round(br.height),
      scrollW: document.documentElement.scrollWidth,
      innerW: window.innerWidth,
      links,
    };
  });
  await page.goto('http://panel.test' + ingress + '#/overview', { waitUntil: 'domcontentloaded' });
  await page.waitForTimeout(900);
  const closed = await snap();
  const out = { closed, routes: {}, pageErrors };
  for (const route of ['diagnostics', 'debug']) {
    await page.goto('http://panel.test' + ingress + '#/' + route, { waitUntil: 'domcontentloaded' });
    await page.waitForTimeout(900);
    out.routes[route] = await snap();
  }
  console.log('__RESULT__' + JSON.stringify(out));
  await browser.close();
})().catch(e => { console.error('SCRIPT_FAIL', e); process.exit(2); });
"""


def _measure_topbar() -> dict:
    import tempfile

    node, playwright_dir, exe = _PW  # type: ignore[misc]
    env = dict(**__import__("os").environ)
    env["NODE_PATH"] = playwright_dir
    with tempfile.TemporaryDirectory(prefix="wm-dev34-") as tmp:
        payload = Path(tmp) / "bundle.json"
        payload.write_text(json.dumps(_bundle(_fixture_api())), encoding="utf-8")
        proc = subprocess.run(
            [node, "-e", _TOPBAR_SCRIPT, exe, str(payload), "/api/hassio_ingress/fake-token/"],
            capture_output=True, text=True, timeout=120, env=env,
        )
        assert proc.returncode == 0, proc.stderr[-1000:]
        line = [row for row in proc.stdout.splitlines() if row.startswith("__RESULT__")][-1]
        return json.loads(line[len("__RESULT__"):])


def test_j2_css_keeps_phone_topbar_links_at_44px_without_sideways_scroll() -> None:
    css = (UI_DIR / "app.css").read_text(encoding="utf-8")
    phone_blocks = re.findall(r"@media\s*\(max-width:\s*480px\)\s*\{(.*?)\n\}", css, re.DOTALL)
    assert phone_blocks
    block = "\n".join(phone_blocks)
    for sel in (r"\.nav a", r"\.nav-advanced\s*>\s*summary"):
        m = re.search(sel + r"\s*\{([^}]*)\}", block)
        assert m is not None, (sel, block[:1200])
        mh = re.search(r"min-height:\s*(\d+)px", m.group(1))
        assert mh and int(mh.group(1)) >= 44, m.group(1)
    nav = re.search(r"\.nav\s*\{([^}]*)\}", block)
    assert nav is not None and "overflow-x: visible" in nav.group(1), nav and nav.group(1)


def test_j2_phone_topbar_open_advanced_height_budget() -> None:
    if not _PW:
        pytest.skip("Playwright/Chromium is unavailable; the panel does not need it at runtime")
    out = _measure_topbar()
    assert out["pageErrors"] == [], out["pageErrors"]
    closed = out["closed"]
    # Closed topbar stays at its 133 px two-row height (8 links + Advanced summary).
    assert closed["topbar"] == 133, closed
    assert closed["scrollW"] <= closed["innerW"], closed
    closed_links = [link for link in closed["links"] if link["visible"]]
    assert len(closed_links) == 8, closed_links  # 7 primary tabs + Advanced summary
    for link in closed_links:
        assert link["h"] >= 44, link
        assert link["inside"], link
    for route in ("diagnostics", "debug"):
        snap = out["routes"][route]
        assert snap["scrollW"] <= snap["innerW"], (route, snap)
        links = [link for link in snap["links"] if link["visible"]]
        names = [link["text"] for link in links]
        for expected in ("Overview", "Devices", "Events", "Topology", "Matrix", "Data quality",
                         "Help", "Advanced", "Diagnostics", "Debug"):
            assert any(t == expected or t.startswith(expected) for t in names), (route, names)
        assert len(links) == 10, (route, links)
        for link in links:
            assert link["inside"], (route, link)
            assert link["h"] >= 44 and link["w"] >= 44, (route, link)
        # Open-Advanced topbar must stay within the phone height budget (<= ~160 px).
        assert snap["topbar"] <= 160, (route, snap["topbar"])


# --------------------------------------------------------------------------- #
# J3 — Diagnostics head-actions has an in-page Refresh (keepScroll)
# --------------------------------------------------------------------------- #


_DIAG_FETCH = r"""
const __requests = [];
globalThis.__api = {};
globalThis.fetch = async (url, init) => {
  const method = (init && init.method) || 'GET';
  const path = String(url).replace(/^.*\/api\/v1/, '');
  __requests.push([method, path]);
  const key = path.split('?')[0];
  if (method === 'GET' && key in globalThis.__api && globalThis.__api[key] !== null) {
    return { ok: true, status: 200, text: async () => JSON.stringify(globalThis.__api[key]) };
  }
  return { ok: false, status: 404, text: async () => '{"error":"not_found"}' };
};
"""


_DIAG_SHIM = EVENT_DOM_SHIM + r"""
if (!('hidden' in Node.prototype)) {
  Object.defineProperty(Node.prototype, 'hidden', {
    get() { return this._hidden === true; },
    set(v) { this._hidden = Boolean(v); },
    configurable: true,
  });
}
Node.prototype.removeAttribute = function () {};
if (!document.querySelector) document.querySelector = () => null;
if (!document.querySelectorAll) document.querySelectorAll = () => [];
if (!Node.prototype.querySelector) Node.prototype.querySelector = function () { return null; };
if (!Node.prototype.querySelectorAll) Node.prototype.querySelectorAll = function () { return []; };
"""


def _diagnostics_header() -> dict:
    _require_node()
    api = _fixture_api()
    api.update({
        "/diagnostics": _load("diagnostics"),
        "/status": _load("status"),
        "/health": _load("health"),
        "/snapshot": _load("snapshot"),
        "/matrix": _load("matrix"),
    })
    program = (
        _WALK
        + _DIAG_FETCH
        + "import { renderDiagnostics } from './view-diagnostics.js';\n"
        + "import { state } from './core.js';\n"
        + f"globalThis.__api = {lit(api)};\n"
        + "const root = document.createElement('div');\n"
        + "document.body.append(root);\n"
        + "await renderDiagnostics(root, new AbortController().signal);\n"
        + "const buttons = walk(root).filter((n) => String(n.tagName || '').toLowerCase() === 'button');\n"
        + "console.log(JSON.stringify({ buttons: buttons.map((b) => (b.textContent || '').trim()), stateView: state.view }));\n"
    )
    return run_esm(program, shim=_DIAG_SHIM)


def test_j3_diagnostics_renders_refresh_button() -> None:
    out = _diagnostics_header()
    assert "Refresh" in out["buttons"], out["buttons"]
    assert "Download JSON" in out["buttons"], out["buttons"]
    assert "Copy" in out["buttons"], out["buttons"]


def test_j3_diagnostics_refresh_calls_render_with_keep_scroll() -> None:
    _require_node()
    src = (UI_DIR / "view-diagnostics.js").read_text(encoding="utf-8")
    idx = src.index("'Refresh'")
    window = src[max(0, idx - 400): idx]
    assert "keepScroll: true" in window, window
    assert not re.search(r"onclick:\s*\(\)\s*=>\s*render\(\)", window), window
    # Behaviour: clicking the real button repaints through render({keepScroll:true})
    # and restores the pre-click scroll offset.
    api = _fixture_api()
    api.update({"/diagnostics": _load("diagnostics")})
    program = (
        _WALK
        + _DIAG_FETCH
        + "import { renderDiagnostics } from './view-diagnostics.js';\n"
        + "import { state } from './core.js';\n"
        + "import { slots } from './slots.js';\n"
        + f"globalThis.__api = {lit(api)};\n"
        + "const root = document.createElement('div'); root.id = 'view'; document.body.append(root);\n"
        + "slots.renderDiagnostics = renderDiagnostics;\n"
        + "// A stub applyRoute-free view: render() dispatches through slots.\n"
        + "state.view = 'diagnostics';\n"
        + "await renderDiagnostics(root, new AbortController().signal);\n"
        + "const btn = walk(root).find((n) => String(n.tagName || '').toLowerCase() === 'button' && (n.textContent || '').trim() === 'Refresh');\n"
        + "if (!btn) throw new Error('no Refresh button');\n"
        + "globalThis.scrollY = 900;\n"
        + "btn.fire('click', { target: btn });\n"
        + "await new Promise((r) => setTimeout(r, 30));\n"
        + "console.log(JSON.stringify({ calls: globalThis.__scrollCalls, y: globalThis.scrollY, stateView: state.view }));\n"
    )
    out = run_esm(
        program,
        shim=_DIAG_SHIM
        + r"""
globalThis.__scrollCalls = []; globalThis.scrollY = 0;
globalThis.window = globalThis;
globalThis.window.scrollTo = (x, y) => { globalThis.__scrollCalls.push([x, y]); globalThis.scrollY = y; };
globalThis.document.hidden = false;
""",
    )
    assert out["stateView"] == "diagnostics", out
    # render() with keepScroll recorded the 900 offset and restored it after the poll-free repaint.
    assert out["calls"] == [[0, 900]], out
    assert out["y"] == 900, out


# --------------------------------------------------------------------------- #
# J4 — Debug reader-kind member rows name the reader, never a raw id while
#      Raw IDs is off
# --------------------------------------------------------------------------- #

_DEBUG_FETCH = r"""
globalThis.__api = {};
globalThis.fetch = async (url, init) => {
  const method = (init && init.method) || 'GET';
  const path = String(url).replace(/^.*\/api\/v1/, '');
  const key = path.split('?')[0];
  if (method === 'GET' && key in globalThis.__api && globalThis.__api[key] !== null) {
    return { ok: true, status: 200, text: async () => JSON.stringify(globalThis.__api[key]) };
  }
  return { ok: false, status: 404, text: async () => '{"error":"not_found"}' };
};
"""

_MEMBERS_WALK = r"""
const walk = (n, out = []) => {
  if (!(n instanceof Node)) return out;
  out.push(n);
  for (const c of n.children || []) if (c instanceof Node) walk(c, out);
  return out;
};
const hasClass = (n, cls) => String((n && n.className) || '').split(/\s+/).includes(cls);
const isHidden = (n) => {
  for (let p = n; p instanceof Node; p = p._parent) {
    if (p.hidden === true || (p.attrs && p.attrs.hidden !== undefined)) return true;
  }
  return false;
};
const fullTextOf = (n) => String(n.textContent || '');
const visibleTextOf = (root) => {
  const parts = [];
  const rec = (n) => {
    if (!(n instanceof Node)) return;
    if (isHidden(n)) return;
    if (n._text) parts.push(String(n._text));
    for (const c of n.children || []) {
      if (c instanceof Node) rec(c); else parts.push(String(c));
    }
  };
  rec(root);
  return parts.join(' ').replace(/\s+/g, ' ').trim();
};
const rawTokens = (s) => (String(s || '').match(/refoss_|plug_?[0-9a-f]{6,}|pd_from_ha_|dev_auto_|mdl-|mset-|topo-\d|map-\d|hae-|evd-|vec_\d/g) || []);
const hiddenRawText = (root) => walk(root)
  .filter((n) => hasClass(n, 'raw-id') && isHidden(n))
  .map((n) => fullTextOf(n)).join('|');
const visibleAttrHits = (root) => {
  const hits = [];
  for (const n of walk(root)) {
    if (isHidden(n)) continue;
    for (const k of ['title', 'aria-label']) {
      const v = n.attrs ? n.attrs[k] : undefined;
      if (v && rawTokens(v).length) hits.push([k, v]);
    }
    for (const [k, v] of Object.entries(n.dataset || {})) {
      if (rawTokens(v).length) hits.push(['data-' + k, v]);
    }
  }
  return hits;
};
const findSectionHeading = (root, headingText) => {
  for (const n of walk(root)) {
    if (String(n.tagName || '').toLowerCase() === 'h3' && fullTextOf(n).trim() === headingText) {
      let p = n._parent;
      while (p && !hasClass(p, 'card')) p = p._parent;
      return p || null;
    }
  }
  return null;
};
"""


def _debug_reader_member_api() -> dict:
    evd_one = "evd-mev-133844ac7cf17251-20261228T080520228354Z"
    evd_two = "evd-mev-2222222222222222-20261228T080521000000Z"
    group_id = "grp-j4"
    detail = {
        "group_id": group_id,
        "group_revision": 1,
        "status": "confirmed",
        "versions": {"topology_version_id": "topo-1",
                     "mapping_version_id": "map-1", "model_set_id": "mset-1"},
        "latest_group": {
            "group_id": group_id, "revision": 1, "status": "confirmed",
            "opened_at": "2026-01-01T12:00:00+00:00",
            "closed_at": "2026-01-01T12:00:30+00:00",
            "grouping_reasons": ["temporal_overlap"],
            "sub_events": [], "reader_deltas": [],
        },
        "revisions": [],
        "records": [],
        "event_evidence": [],
        "ha_events": [],
        "members": [
            {
                "subject_kind": "reader",
                "subject_id": evd_one,
                "reader_id": "refoss_main_panel_l1",
                "delta_w": 150.0,
                "sigma_w": 5.0,
                "member_id": "m-reader-l1",
            },
            {
                "subject_kind": "reader_residual",
                "subject_id": evd_two,
                "reader_id": "refoss_sub_panel_main_floor_bidet",
                "delta_w": -3.0,
                "sigma_w": 0.5,
                "member_id": "m-reader-residual",
            },
            {
                "subject_kind": "device",
                "subject_id": "pd_from_ha_95991fc7989093c54989dd47fa48f549",
                "reader_id": "refoss_main_panel_l1",
                "delta_w": 45.0,
                "sigma_w": 1.5,
                "member_id": "m-device",
            },
        ],
    }
    return {
        "/events": [{"group_id": group_id, "revision": 1, "status": "confirmed",
                     "opened_at": "2026-01-01T12:00:00+00:00",
                     "closed_at": "2026-01-01T12:00:30+00:00",
                     "sub_events": [], "reader_deltas": []}],
        f"/events/{group_id}": detail,
        "/runtime-metrics": {},
        "/health": {"status": "ok", "engine_version": "0.3.0-dev.33"},
        "/samples": {"samples": [], "count": 0},
        "/matrix": _load("matrix"),
        "/endpoints": _load("endpoints"),
        "/snapshot": _load("snapshot"),
    }


def _render_debug_reader_members(show_raw: bool = False) -> dict:
    _require_node()
    api = _debug_reader_member_api()
    program = (
        _MEMBERS_WALK
        + "import { renderDebug } from './view-debug.js';\n"
        + "import { state } from './core.js';\n"
        + f"globalThis.__api = {lit(api)};\n"
        + f"state.matrix.showRawIds = {'true' if show_raw else 'false'};\n"
        + "const root = document.createElement('div');\n"
        + "document.body.append(root);\n"
        + "await renderDebug(root, new AbortController().signal);\n"
        + "const card = findSectionHeading(root, 'Recorded group members');\n"
        + "const rows = card ? walk(card).filter((n) => String(n.tagName || '').toLowerCase() === 'tr') : [];\n"
        + "const rowTexts = rows.map((tr) => visibleTextOf(tr));\n"
        + "console.log(JSON.stringify({\n"
        + "  cardFound: Boolean(card),\n"
        + "  visible: card ? visibleTextOf(card) : '',\n"
        + "  rowTexts,\n"
        + "  hiddenRaw: card ? hiddenRawText(card) : '',\n"
        + "  attrHits: visibleAttrHits(root),\n"
        + "  visibleHits: rawTokens(card ? visibleTextOf(card) : ''),\n"
        + "}));\n"
    )
    return run_esm(program, shim=EVENT_DOM_SHIM + _DEBUG_FETCH)


def test_j4_debug_reader_members_show_plain_reader_names_with_raw_off() -> None:
    out = _render_debug_reader_members(show_raw=False)
    assert out["cardFound"], out
    visible = out["visible"]
    # Each reader-kind row now names its reader in the Subject column instead
    # of repeating the generic "Reader evidence" placeholder.
    assert "Reader evidence" not in visible, visible
    assert "Refoss main panel L1" in visible, visible
    assert "main floor bidet" in visible, visible
    assert "CyberTruck Beast" in visible, visible
    # No raw engine id leaks into visible text or visible attributes.
    assert "evd-" not in visible, visible
    assert out["visibleHits"] == [], (out["visibleHits"], visible)
    assert out["attrHits"] == [], out["attrHits"]
    # The stored subject ids remain in hidden .raw-id spans for Raw IDs on.
    assert "evd-mev-133844ac7cf17251-20261228T080520228354Z" in out["hiddenRaw"], out["hiddenRaw"]
    assert "evd-mev-2222222222222222-20261228T080521000000Z" in out["hiddenRaw"], out["hiddenRaw"]


def test_j4_debug_reader_members_show_raw_subject_ids_with_raw_on() -> None:
    out = _render_debug_reader_members(show_raw=True)
    assert out["cardFound"], out
    visible = out["visible"]
    assert "evd-mev-133844ac7cf17251-20261228T080520228354Z" in visible, visible
    assert "evd-mev-2222222222222222-20261228T080521000000Z" in visible, visible
    assert "pd_from_ha_95991fc7989093c54989dd47fa48f549" in visible, visible


def test_j4_debug_reader_member_without_reader_name_keeps_plain_fallback() -> None:
    """An unmapped reader_id still never shows a raw id while Raw IDs is off."""
    _require_node()
    api = _debug_reader_member_api()
    detail = dict(api["/events/grp-j4"])
    detail["members"] = [
        {
            "subject_kind": "reader",
            "subject_id": "evd-mev-9999999999999999-20261228T080523000000Z",
            "reader_id": "refoss_unlabelled_ct",
            "delta_w": 1.0,
            "sigma_w": 0.1,
            "member_id": "m-unlabelled",
        },
    ]
    api["/events/grp-j4"] = detail
    program = (
        _MEMBERS_WALK
        + "import { renderDebug } from './view-debug.js';\n"
        + "import { state } from './core.js';\n"
        + f"globalThis.__api = {lit(api)};\n"
        + "state.matrix.showRawIds = false;\n"
        + "const root = document.createElement('div');\n"
        + "document.body.append(root);\n"
        + "await renderDebug(root, new AbortController().signal);\n"
        + "const card = findSectionHeading(root, 'Recorded group members');\n"
        + "console.log(JSON.stringify({\n"
        + "  cardFound: Boolean(card),\n"
        + "  visible: card ? visibleTextOf(card) : '',\n"
        + "  hiddenRaw: card ? hiddenRawText(card) : '',\n"
        + "  visibleHits: rawTokens(card ? visibleTextOf(card) : ''),\n"
        + "}));\n"
    )
    out = run_esm(program, shim=EVENT_DOM_SHIM + _DEBUG_FETCH)
    assert out["cardFound"], out
    assert out["visibleHits"] == [], (out["visibleHits"], out["visible"])
    assert "Reader evidence" in out["visible"], out["visible"]
    assert "evd-mev-9999999999999999-20261228T080523000000Z" in out["hiddenRaw"], out["hiddenRaw"]


# --------------------------------------------------------------------------- #
# J5 — device-detail estimate footnote plain wording (keeps Help link)
# --------------------------------------------------------------------------- #

J5_FOOTNOTE = "Status and bounds come from the engine’s latest reading for this load."


def _j5_card_text() -> str:
    _require_node()
    model = {
        "status": "unknown",
        "identifiability": "insufficient_evidence",
        "point_w": None,
        "bounds": {"lower_w": 0.0, "upper_w": None, "basis": "non_negativity"},
        "group_id": None,
        "provisional": False,
        "has_estimate": False,
    }
    program = (
        _WALK
        + "import { v3DeviceEstimateCard } from './view-devices.js';\n"
        + f"const node = v3DeviceEstimateCard({lit(model)});\n"
        + "console.log(JSON.stringify({ full: node.textContent, visible: visibleText(node) }));\n"
    )
    out = run_esm(program, shim=_TILE_SHIM)
    return out["full"]


def test_j5_estimate_footnote_is_plain_and_keeps_explanation_above() -> None:
    text = _j5_card_text()
    assert J5_FOOTNOTE in text, text
    lower = text.lower()
    # The old jargon sentence is gone.
    assert "status, identifiability and bounds" not in lower, text
    assert "latest estimate for this load" not in lower, text
    # The in-card explanation of identifiability and bounds stays.
    assert "Identifiability means whether the engine can tell this load’s power apart" in text, text
    assert "Bounds are the lowest and highest watts it can honestly give." in text, text


def test_j5_device_detail_no_estimate_keeps_help_link_and_what_to_do() -> None:
    _require_node()
    api = {
        "/devices": [],
        "/matrix": {
            "rows": [{"kind": "device", "row_id": "dev_auto_exterior_soffit_east",
                      "label": "Soffit East", "children": []}],
            "columns": [],
            "cells": [],
        },
        "/endpoints": {"endpoints": []},
        "/diagnostics": {"models": {"devices": {}}},
        "/snapshot": {},
        "/status": {"learning": {"active": True}},
        "/health": {"status": "ok"},
        "/devices/dev_auto_exterior_soffit_east/records": [],
        "/matrix/rows/dev_auto_exterior_soffit_east": [],
        "/models/dev_auto_exterior_soffit_east": None,
    }
    program = (
        _MEMBERS_WALK
        + _DEBUG_FETCH
        + "import { renderDevice } from './view-devices.js';\n"
        + "import { state } from './core.js';\n"
        + f"globalThis.__api = {lit(api)};\n"
        + "state.deviceId = 'dev_auto_exterior_soffit_east';\n"
        + "const root = document.createElement('div');\n"
        + "document.body.append(root);\n"
        + "await renderDevice(root, new AbortController().signal);\n"
        + "const links = walk(root).filter((n) => String(n.tagName || '').toLowerCase() === 'a')\n"
        + "  .map((n) => ({ text: fullTextOf(n), href: n.attrs ? n.attrs.href : undefined }));\n"
        + "console.log(JSON.stringify({ text: visibleTextOf(root), links }));\n"
    )
    out = run_esm(program, shim=EVENT_DOM_SHIM)
    text = out["text"]
    assert "No estimate yet for this device" in text, text
    assert "What to do" in text, text
    # dev.54 F10: a page with no estimate must not claim a "latest reading
    # for this load"; the plain footnote now says no estimate was published.
    assert "No estimate yet — the engine has not published a numeric estimate for this load." in text, text
    assert "latest reading for this load" not in text.lower(), text
    assert "latest estimate for this load" not in text.lower(), text
    help_links = [link for link in out["links"] if link["href"] == "#/help"]
    assert help_links, out["links"]
