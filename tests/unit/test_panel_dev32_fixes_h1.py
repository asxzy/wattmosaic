"""dev.32 H1 panel fixes — scroll reset on route change, Help topical links
land on the entry, and the 390 px topbar nav wraps so every tab is visible.

Executes the real shipped ES modules under node through
``tests.unit.panel_harness`` (no network, no browser):

* ``applyRoute`` resets the scroll to the top on every route change (the
  first boot included), except a topical Help link; ``render()``/the poll
  tick never call it, and a Refresh with ``keepScroll`` restores the offset
  after the skeleton has painted.
* ``parseHash`` keeps ``topic``/``q`` for ``#/help?…`` and still parses the
  Matrix filter/drill routes; plain ``#/help`` is unchanged.
* ``view-quality.js`` points "Help: Excessive noise" at
  ``#/help?topic=excessive_noise``; ``view-help.js`` maps that topic to the
  "Excessive noise" glossary entry, marks it and scrolls it into view; an
  absent or unknown topic opens Help at the top with no errors.
* app.css: at <=480 px the nav wraps (no single scrolling row), links keep a
  44 px tap target, desktop >760 is untouched.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from tests.unit.panel_harness import EVENT_DOM_SHIM, node_path, run_esm

REPO_ROOT = Path(__file__).resolve().parents[2]
UI_DIR = REPO_ROOT / "addon" / "ui"


def _require_node() -> None:
    if not node_path():
        pytest.skip("node is not installed; the panel does not need it at runtime")


# --------------------------------------------------------------------------- #
# 1. Router: scroll reset on route change, parseHash keeps help topic
# --------------------------------------------------------------------------- #


_ROUTER_SHIM = EVENT_DOM_SHIM + r"""
globalThis.__scrollCalls = [];
globalThis.scrollY = 0;
globalThis.window = globalThis;
globalThis.window.scrollTo = (x, y) => { globalThis.__scrollCalls.push([x, y]); globalThis.scrollY = y; };
globalThis.window.innerHeight = 800;
if (!globalThis.document) globalThis.document = {};
document.querySelector = () => null;
document.querySelectorAll = () => [];
document.getElementById = ((orig) => (id) => orig(id) || null)(document.getElementById);
if (!Node.prototype.removeAttribute) Node.prototype.removeAttribute = function () {};
Node.prototype.querySelector = function () { return null; };
Node.prototype.querySelectorAll = function () { return []; };
const _root = document.createElement('div');
_root.id = 'view';
document.body.append(_root);
"""


def test_apply_route_resets_scroll_to_top_on_every_route_change() -> None:
    _require_node()
    program = (
        "import { applyRoute, parseHash, state } from './core.js';\n"
        + "import { slots } from './slots.js';\n"
        + "slots.renderOverview = async () => {};\n"
        + "slots.renderHelp = async () => {};\n"
        + "slots.renderDevices = async () => {};\n"
        + "const out = {};\n"
        + "const go = async (hash) => {\n"
        + "  globalThis.location.hash = hash;\n"
        + "  globalThis.scrollY = 2200; globalThis.__scrollCalls = [];\n"
        + "  applyRoute();\n"
        + "  await new Promise((r) => setTimeout(r, 20));\n"
        + "  return { calls: globalThis.__scrollCalls.slice(), y: globalThis.scrollY, view: state.view };\n"
        + "};\n"
        + "out.overview = await go('#/overview');\n"
        + "out.devices = await go('#/devices');\n"
        + "out.helpPlain = await go('#/help');\n"
        + "out.helpTopic = await go('#/help?topic=excessive_noise');\n"
        + "out.helpUnknown = await go('#/help?topic=no_such_term');\n"
        + "out.overviewAgain = await go('#/overview');\n"
        + "out.unknown = await go('#/nope');\n"
        + "globalThis.location.hash = '#/help';\n"
        + "out.parsed = {};\n"
        + "out.parsed.plainHelp = parseHash();\n"
        + "globalThis.location.hash = '#/help?topic=excessive_noise';\n"
        + "out.parsed.topicHelp = parseHash();\n"
        + "globalThis.location.hash = '#/help?q=noise';\n"
        + "out.parsed.qHelp = parseHash();\n"
        + "globalThis.location.hash = '#/help?topic=';\n"
        + "out.parsed.emptyTopic = parseHash();\n"
        + "globalThis.location.hash = '#/help';\n"
        + "out.parsed.plainAgain = parseHash();\n"
        + "console.log(JSON.stringify(out));\n"
    )
    out = run_esm(program, shim=_ROUTER_SHIM)
    for key in ("overview", "devices", "overviewAgain", "unknown"):
        assert out[key]["calls"] == [[0, 0]], (key, out[key])
        assert out[key]["y"] == 0, (key, out[key])
    assert out["helpPlain"]["calls"] == [[0, 0]], out["helpPlain"]
    # A topical Help link is the one exception: the Help view does the scroll.
    # (The Help view itself opens at the top for an unknown topic; see the
    # view-help tests below.)
    assert out["helpTopic"]["calls"] == [], out["helpTopic"]
    assert out["helpUnknown"]["calls"] == [], out["helpUnknown"]
    assert out["parsed"]["plainHelp"] == {"view": "help", "deviceId": None}, out["parsed"]
    assert out["parsed"]["plainAgain"] == {"view": "help", "deviceId": None}, out["parsed"]
    assert out["parsed"]["topicHelp"] == {
        "view": "help", "deviceId": None, "topic": "excessive_noise",
    }, out["parsed"]
    assert out["parsed"]["qHelp"] == {
        "view": "help", "deviceId": None, "topic": "noise",
    }, out["parsed"]
    # An empty topic is the same as plain #/help.
    assert out["parsed"]["emptyTopic"] == {"view": "help", "deviceId": None}, out["parsed"]


def test_parse_hash_still_parses_matrix_filter_and_drill_alongside_help() -> None:
    _require_node()
    program = (
        "import { parseHash } from './core.js';\n"
        + "const set = (h) => { globalThis.location.hash = h; return parseHash(); };\n"
        + "console.log(JSON.stringify({\n"
        + "  filter: set('#/matrix?filter=Plug'),\n"
        + "  reader: set('#/matrix/readers/refoss_main_panel_l1'),\n"
        + "  row: set('#/matrix/rows/dev_auto_soffit_south'),\n"
        + "  cell: set('#/matrix/cells/dev_auto_soffit_south/refoss_main_panel_l2'),\n"
        + "  helpTopic: set('#/help?topic=excessive_noise'),\n"
        + "  helpPlain: set('#/help'),\n"
        + "}));\n"
    )
    out = run_esm(program, shim=_ROUTER_SHIM)
    assert out["filter"]["view"] == "matrix" and out["filter"]["filter"] == "Plug", out["filter"]
    assert out["filter"].get("topic") is None, out["filter"]
    assert out["reader"]["drill"] == {
        "kind": "reader", "readerId": "refoss_main_panel_l1",
    }, out["reader"]
    assert out["row"]["drill"] == {"kind": "row", "rowId": "dev_auto_soffit_south"}, out["row"]
    assert out["cell"]["drill"] == {
        "kind": "cell", "rowId": "dev_auto_soffit_south", "readerId": "refoss_main_panel_l2",
    }, out["cell"]
    assert out["helpTopic"] == {
        "view": "help", "deviceId": None, "topic": "excessive_noise",
    }, out["helpTopic"]
    assert out["helpPlain"] == {"view": "help", "deviceId": None}, out["helpPlain"]


def test_scroll_reset_lives_in_apply_route_not_in_render_poll_or_refresh() -> None:
    core = (UI_DIR / "core.js").read_text(encoding="utf-8")
    apply_route = core[core.index("function applyRoute()"): core.index("/* -----", core.index("function applyRoute()"))]
    assert "resetScrollTop()" in apply_route, apply_route
    # The reset helper itself is defined and calls window.scrollTo(0, 0).
    reset = core[core.index("function resetScrollTop()"): core.index("function resetScrollTop()") + 400]
    assert "window.scrollTo(0, 0)" in reset, reset
    # Never inside render()/updateOverviewLive()/pollTick().
    render_body = core[core.index("async function render("): core.index("/* -----", core.index("async function render("))]
    assert "resetScrollTop" not in render_body, render_body[:400]
    assert "scrollTo(0, 0)" not in render_body, render_body[:400]
    live = core[core.index("function updateOverviewLive("): core.index("function startPolling(")]
    assert "scrollTo" not in live and "resetScrollTop" not in live, live[:400]
    poll = core[core.index("async function pollTick("): core.index("function updateOverviewLive(")]
    assert "scrollTo" not in poll and "resetScrollTop" not in poll, poll[:400]
    # render({keepScroll:true}) remembers and restores around the skeleton.
    assert "opts.keepScroll" in render_body and "rememberScroll()" in render_body, render_body[:600]
    assert "restoreScroll()" in render_body, render_body[-500:]
    main = (UI_DIR / "main.js").read_text(encoding="utf-8")
    refresh = main[main.index("getElementById('refresh')"): main.index("getElementById('banner-retry')")]
    assert "render({ keepScroll: true })" in refresh, refresh
    assert "scrollRestoration" in main and "'manual'" in main, main[:1200]


def test_render_with_keep_scroll_restores_offset_after_a_refresh() -> None:
    _require_node()
    program = (
        "import { render, state } from './core.js';\n"
        + "import { slots } from './slots.js';\n"
        + "const seen = [];\n"
        + "slots.renderOverview = async (root) => { seen.push(globalThis.scrollY); root.append(document.createElement('p')); };\n"
        + "state.view = 'overview';\n"
        + "// The skeleton replaces the view and the browser clamps scrollY to 0;\n"
        + "// a refresh restores the offset, a plain repaint does not.\n"
        + "const clear = document.getElementById('view');\n"
        + "globalThis.scrollY = 1400; globalThis.__scrollCalls = [];\n"
        + "const origClearRoot = clear.children.splice.bind(clear.children);\n"
        + "await render({ keepScroll: true });\n"
        + "const kept = { seen, calls: globalThis.__scrollCalls.slice(), y: globalThis.scrollY };\n"
        + "globalThis.scrollY = 0; globalThis.__scrollCalls = [];\n"
        + "await render();\n"
        + "const plain = { calls: globalThis.__scrollCalls.slice(), y: globalThis.scrollY };\n"
        + "console.log(JSON.stringify({ kept, plain }));\n"
    )
    out = run_esm(program, shim=_ROUTER_SHIM)
    assert out["kept"]["calls"] == [[0, 1400]], out["kept"]
    assert out["kept"]["y"] == 1400, out["kept"]
    # A plain repaint is not a refresh: it does not restore the old offset.
    assert out["plain"]["calls"] == [], out["plain"]
    assert out["plain"]["y"] == 0, out["plain"]


# --------------------------------------------------------------------------- #
# 2. Quality -> Help topical link and Help landing
# --------------------------------------------------------------------------- #


def test_quality_excessive_noise_help_link_targets_the_help_topic() -> None:
    src = (UI_DIR / "view-quality.js").read_text(encoding="utf-8")
    assert "helpHref: '#/help?topic=excessive_noise'" in src, src[:4000]
    assert "helpHref: '#/help'," not in src, "the excessive-noise link must not be bare #/help"
    # Other Help links in Quality stay plain #/help.
    assert "href: '#/help'" in src, "plain Help links elsewhere must keep working"


_TOPIC_SHIM = _ROUTER_SHIM + r"""
if (!('classList' in Node.prototype)) {
  Object.defineProperty(Node.prototype, 'classList', {
    get() {
      const node = this;
      return {
        add(c) { const cur = String(node.className || '').split(/\s+/).filter(Boolean); if (!cur.includes(c)) cur.push(c); node.className = cur.join(' '); },
        contains(c) { return String(node.className || '').split(/\s+/).includes(c); },
      };
    },
    configurable: true,
  });
}
Node.prototype.querySelector = function (sel) {
    const cls = sel.startsWith('.') ? sel.slice(1) : null;
    const walk = (n) => {
      for (const c of n.children || []) {
        if (!(c instanceof Node)) continue;
        if (cls && String(c.className || '').split(/\s+/).includes(cls)) return c;
        if (!cls && c.tagName.toLowerCase() === sel.toLowerCase()) return c;
        const hit = walk(c);
        if (hit) return hit;
      }
      return null;
    };
    return walk(this);
  };
Node.prototype.querySelectorAll = function (sel) {
    const cls = sel.startsWith('.') ? sel.slice(1) : null;
    const out = [];
    const walk = (n) => {
      for (const c of n.children || []) {
        if (!(c instanceof Node)) continue;
        if (cls && String(c.className || '').split(/\s+/).includes(cls)) out.push(c);
        walk(c);
      }
    };
    walk(this);
    return out;
  };
"""


def test_help_view_lands_on_excessive_noise_entry_for_the_quality_topic() -> None:
    _require_node()
    program = (
        "import { renderHelp, helpTopicTerm } from './view-help.js';\n"
        + "const walk = (n, out = []) => { out.push(n); for (const c of n.children || []) if (c instanceof Node) walk(c, out); return out; };\n"
        + "const root = document.createElement('div');\n"
        + "document.body.append(root);\n"
        + "// The entry is far down the page: give every term a synthetic rect abovethe viewport except Excessive noise.\n"
        + "globalThis.location.hash = '#/help?topic=excessive_noise';\n"
        + "globalThis.__scrollCalls = []; globalThis.scrollY = 0;\n"
        + "const origCreate = document.createElement;\n"
        + "document.createElement = (tag) => {\n"
        + "  const n = origCreate(tag);\n"
        + "  if (tag === 'div') {\n"
        + "    const clsAdd = n.className;\n"
        + "    n.getBoundingClientRect = function () {\n"
        + "      if (String(n.className || clsAdd).includes('help-term')) {\n"
        + "        const dt = (n.children || []).find((c) => c.tagName === 'dt');\n"
        + "        if (dt && String(dt.textContent).trim() === 'Excessive noise') return { top: 3222, bottom: 3380, height: 158 };\n"
        + "        return { top: 1200, bottom: 1300, height: 100 };\n"
        + "      }\n"
        + "      return { top: 0, bottom: 0, height: 0 };\n"
        + "    };\n"
        + "  }\n"
        + "  return n;\n"
        + "};\n"
        + "await renderHelp(root, new AbortController().signal);\n"
        + "const terms = walk(root).filter((n) => String(n.className || '').split(/\\s+/).includes('help-term'));\n"
        + "const noise = terms.find((t) => (t.children.find((c) => c.tagName === 'dt') || {}).textContent === 'Excessive noise');\n"
        + "console.log(JSON.stringify({\n"
        + "  count: terms.length,\n"
        + "  hasNoise: Boolean(noise),\n"
        + "  highlighted: noise ? String(noise.className).includes('help-term-target') : false,\n"
        + "  dataTarget: noise ? noise.getAttribute('data-help-target') : null,\n"
        + "  calls: globalThis.__scrollCalls.slice(),\n"
        + "  term: helpTopicTerm('excessive_noise'),\n"
        + "  termDash: helpTopicTerm('excessive-noise'),\n"
        + "  termTitle: helpTopicTerm('Excessive noise'),\n"
        + "  unknown: helpTopicTerm('nope_not_here'),\n"
        + "  blank: helpTopicTerm(''),\n"
        + "}));\n"
    )
    out = run_esm(program, shim=_TOPIC_SHIM)
    assert out["count"] > 20, out["count"]
    assert out["hasNoise"] is True, out
    assert out["highlighted"] is True, out
    assert out["dataTarget"] == "1", out
    assert out["term"] == "Excessive noise", out
    assert out["termDash"] == "Excessive noise", out
    assert out["termTitle"] == "Excessive noise", out
    assert out["unknown"] is None, out
    assert out["blank"] is None, out
    # It scrolled (a non-zero target) so the entry is in the viewport.
    assert out["calls"] and out["calls"][-1][1] > 1000, out["calls"]


def test_help_view_plain_and_unknown_topic_open_at_top_without_highlight() -> None:
    _require_node()
    program = (
        "import { renderHelp } from './view-help.js';\n"
        + "const walk = (n, out = []) => { out.push(n); for (const c of n.children || []) if (c instanceof Node) walk(c, out); return out; };\n"
        + "const run = async (hash) => {\n"
        + "  globalThis.location.hash = hash;\n"
        + "  globalThis.__scrollCalls = []; globalThis.scrollY = 0;\n"
        + "  const root = document.createElement('div');\n"
        + "  document.body.append(root);\n"
        + "  await renderHelp(root, new AbortController().signal);\n"
        + "  return {\n"
        + "    calls: globalThis.__scrollCalls.slice(),\n"
        + "    highlighted: walk(root).filter((n) => String(n.className || '').includes('help-term-target')).length,\n"
        + "    h1: (walk(root).find((n) => n.tagName === 'h1') || {}).textContent,\n"
        + "  };\n"
        + "};\n"
        + "console.log(JSON.stringify({\n"
        + "  plain: await run('#/help'),\n"
        + "  unknown: await run('#/help?topic=no_such_term_xyz'),\n"
        + "  noHash: await run(''),\n"
        + "}));\n"
    )
    out = run_esm(program, shim=_TOPIC_SHIM)
    for key in ("plain", "unknown", "noHash"):
        assert out[key]["calls"] == [], (key, out[key])
        assert out[key]["highlighted"] == 0, (key, out[key])
        assert out[key]["h1"] == "Help", (key, out[key])


def test_quality_help_href_matches_what_parse_hash_consumes() -> None:
    """The href in view-quality.js feeds parseHash -> topic -> helpTopicTerm."""
    _require_node()
    quality = (UI_DIR / "view-quality.js").read_text(encoding="utf-8")
    m = re.search(r"helpHref:\s*'(#/help\?topic=([a-z0-9_]+))'", quality)
    assert m, "view-quality.js has no topical helpHref"
    href, code = m.group(1), m.group(2)
    program = (
        "import { parseHash } from './core.js';\n"
        + "import { helpTopicTerm } from './view-help.js';\n"
        + f"globalThis.location.hash = {href!r};\n"
        + "const route = parseHash();\n"
        + "console.log(JSON.stringify({ route, title: helpTopicTerm(route.topic) }));\n"
    )
    out = run_esm(program, shim=_TOPIC_SHIM)
    assert out["route"]["view"] == "help", out
    assert out["route"]["topic"] == code, out
    assert out["title"] == "Excessive noise", out


# --------------------------------------------------------------------------- #
# 3. app.css: 390 nav wraps, every link keeps 44 px, desktop untouched
# --------------------------------------------------------------------------- #


def test_phone_nav_wraps_instead_of_scrolling_sideways() -> None:
    css = (UI_DIR / "app.css").read_text(encoding="utf-8")
    phone_blocks = re.findall(r"@media\s*\(max-width:\s*480px\)\s*\{(.*?)\n\}", css, re.DOTALL)
    assert phone_blocks
    block = "\n".join(phone_blocks)
    nav = re.search(r"\.nav\s*\{([^}]*)\}", block)
    assert nav is not None, block
    body = nav.group(1)
    assert "flex-wrap: wrap" in body, body
    assert "nowrap" not in body, body
    assert "overflow-x: auto" not in body, body
    assert "overflow-x: visible" in body, body
    link = re.search(r"\.nav a\s*\{([^}]*)\}", block)
    assert link is not None, block
    m = re.search(r"min-height:\s*(\d+)px", link.group(1))
    assert m and int(m.group(1)) >= 44, link.group(1)
    # The Advanced disclosure wraps as one unit (not a nowrap flex item that
    # overflows the row).
    adv = re.search(r"\.nav-advanced\s*\{([^}]*)\}", block)
    assert adv is not None and "nowrap" not in adv.group(1), adv and adv.group(1)
    summary = re.search(r"\.nav-advanced\s*>\s*summary\s*\{([^}]*)\}", block)
    assert summary is not None, block
    mh = re.search(r"min-height:\s*(\d+)px", summary.group(1))
    assert mh and int(mh.group(1)) >= 44, summary.group(1)


def test_phone_nav_has_no_single_row_scroll_override_anywhere() -> None:
    css = (UI_DIR / "app.css").read_text(encoding="utf-8")
    # No `.nav { … nowrap … }` or scrollable nav remains in any media block.
    for block in re.findall(r"@media[^{]*\{(?:[^{}]*\{[^}]*\})*[^}]*\}", css):
        for nav in re.findall(r"\.nav\s*\{([^}]*)\}", block):
            assert "nowrap" not in nav, block[:300]
            assert "overflow-x: auto" not in nav, block[:300]


def test_desktop_nav_rule_is_unchanged() -> None:
    css = (UI_DIR / "app.css").read_text(encoding="utf-8")
    # Desktop base .nav keeps its flex row with the horizontal scroll rule
    # (>760 px untouched) and the 481–760 wrap block is still there.
    base = re.search(r"^\.nav\s*\{([^}]*)\}", css, re.MULTILINE)
    assert base is not None, "desktop .nav rule missing"
    assert "display: flex" in base.group(1), base.group(1)
    assert "overflow-x: auto" in base.group(1), base.group(1)
    mid = re.search(r"@media\s*\(max-width:\s*760px\)\s*\{(.*?)\n  \.hero-total", css, re.DOTALL)
    assert mid is not None, "481-760 nav block missing"
    assert ".nav { order: 3; width: 100%; flex-wrap: wrap; overflow-x: visible;" in mid.group(1), mid.group(1)[:1500]
    phone_start = css.index("@media (max-width: 480px)")
    assert phone_start > css.index("@media (max-width: 760px)"), "phone block must follow the 760 block"
    # The Help target highlight class exists for the landed entry.
    assert ".help-term.help-term-target" in css, "missing Help target highlight rule"
