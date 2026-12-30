"""P1-8: an in-panel Help entry and plain "what to do" copy.

Every view must offer a real Help link (no external origin, no dead ``#``), the
Help view must explain the jargon in plain words with the next step, and every
unknown / unavailable state (device cards, device detail, Quality groups) must
carry a plain next step while keeping the engine's technical term as a
secondary hint.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from tests.unit.panel_harness import EVENT_DOM_SHIM, lit, node_path, run_esm

REPO_ROOT = Path(__file__).resolve().parents[2]
UI_DIR = REPO_ROOT / "addon" / "ui"
FIXTURE_DIR = REPO_ROOT / "tests" / "fixtures" / "v3_live_2026-12-25"

_EXTRA_SHIM = r"""
if (!('hidden' in Node.prototype)) {
  Object.defineProperty(Node.prototype, 'hidden', {
    get() { return this._hidden === true; },
    set(v) { this._hidden = Boolean(v); },
    configurable: true,
  });
}
Node.prototype.scrollIntoView = function () {};
Node.prototype.focus = function () {};
Node.prototype.querySelectorAll = function () { return []; };
"""

_SHIM = EVENT_DOM_SHIM + _EXTRA_SHIM

_FETCH = r"""
const __requests = [];
globalThis.__api = globalThis.__api || {};
globalThis.fetch = async (url, init) => {
  const method = (init && init.method) || 'GET';
  const path = String(url).replace(/^.*\/api\/v1/, '');
  __requests.push([method, path]);
  const key = path.split('?')[0];
  if (method === 'GET' && key in globalThis.__api) {
    return { ok: true, status: 200, text: async () => JSON.stringify(globalThis.__api[key]) };
  }
  return { ok: false, status: 404, text: async () => '{"error":"not_found","detail":"Not Found","retryable":false}' };
};
"""


def _load(name: str):
    return json.loads((FIXTURE_DIR / f"{name}.json").read_text(encoding="utf-8"))


def _require_node() -> None:
    if not node_path():
        pytest.skip("node is not installed; the panel does not need it at runtime")


def _run(program: str) -> dict:
    _require_node()
    return run_esm(program, shim=_SHIM)


# --------------------------------------------------------------------------- #
# Shell entry
# --------------------------------------------------------------------------- #


def test_shell_has_a_working_help_entry_in_nav_and_footer_without_external_urls() -> None:
    shell = (UI_DIR / "index.html").read_text(encoding="utf-8")
    nav = re.search(r"<nav\b[^>]*>(.*?)</nav>", shell, re.DOTALL)
    assert nav is not None, "shell has no <nav> block"
    nav_links = re.findall(r"<a\b[^>]*>", nav.group(1))
    help_link = [
        link for link in nav_links
        if re.search(r"""href\s*=\s*["']#/help["']""", link)
        and re.search(r"""data-nav\s*=\s*["']help["']""", link)
    ]
    assert len(help_link) == 1, f"expected one Help nav link, got {help_link}"
    footer = re.search(r"<footer\b[^>]*>(.*?)</footer>", shell, re.DOTALL)
    assert footer is not None
    assert re.search(r"""href\s*=\s*["']#/help["']""", footer.group(1)), "footer lost its Help link"
    # Help must be a real route, not a dead "#" or an external origin.
    for link in nav_links + re.findall(r"<a\b[^>]*>", footer.group(1)):
        href = re.search(r"""href\s*=\s*["']([^"']*)["']""", link)
        if href and "help" in link.lower():
            assert href.group(1) == "#/help", link
    stripped = shell.replace("http://www.w3.org/2000/svg", "")
    assert "http://" not in stripped and "https://" not in stripped, "the shell must stay self-contained"


def test_router_parses_help_route_and_wires_the_view() -> None:
    program = (
        "document.querySelector = () => null;\n"
        "document.querySelectorAll = () => [];\n"
        "import { parseHash } from './core.js';\n"
        "const out = {};\n"
        "for (const hash of ['#/help', '#/help?topic=quality', '#/nope']) {\n"
        "  globalThis.location.hash = hash;\n"
        "  out[hash] = parseHash();\n"
        "}\n"
        "console.log(JSON.stringify(out));\n"
    )
    routes = _run(program)
    assert routes["#/help"] == {"view": "help", "deviceId": None}, routes["#/help"]
    assert routes["#/help?topic=quality"]["view"] == "help", routes["#/help?topic=quality"]
    assert routes["#/nope"] == {"view": "overview", "deviceId": None}, routes["#/nope"]

    core = (UI_DIR / "core.js").read_text(encoding="utf-8")
    assert "'help'" in core
    assert "slots.renderHelp(root, signal)" in core
    slots = (UI_DIR / "slots.js").read_text(encoding="utf-8")
    assert "renderHelp: null" in slots
    main = (UI_DIR / "main.js").read_text(encoding="utf-8")
    assert "import { renderHelp } from './view-help.js';" in main
    assert "renderHelp," in main[main.index("Object.assign(slots,"):]
    assert (UI_DIR / "view-help.js").is_file()


# --------------------------------------------------------------------------- #
# Help view content
# --------------------------------------------------------------------------- #


def test_help_view_explains_jargon_with_plain_words_and_working_links() -> None:
    program = (
        "import { renderHelp } from './view-help.js';\n"
        "const root = document.createElement('div');\n"
        "await renderHelp(root, new AbortController().signal);\n"
        "const walk = (n, out = []) => { out.push(n); for (const c of n.children || []) if (c instanceof Node) walk(c, out); return out; };\n"
        "const nodes = walk(root);\n"
        "const links = nodes.filter((n) => n.tagName === 'a').map((n) => ({ text: n.textContent, href: n.attrs.href }));\n"
        "const headings = nodes.filter((n) => ['h1', 'h2', 'h3'].includes(n.tagName)).map((n) => n.textContent);\n"
        "console.log(JSON.stringify({ text: root.textContent, links, headings }));\n"
    )
    out = _run(program)
    text = out["text"]
    lower = text.lower()
    assert "Help" in out["headings"], out["headings"]
    # Plain explanations keep the technical term as a secondary label.
    assert "identifiability" in lower and "told apart" in lower, text[:1500]
    assert "Estimate" in text and "Older technical notes call this the v3 estimate format." in text
    assert "bounds" in lower and ("lowest" in lower or "range" in lower)
    assert "matrix cell" in lower and ("one load" in lower and "one reader" in lower), text[:1500]
    assert "phase could not be determined" in lower and ("electrical leg" in lower or "phase" in lower), text[:1500]
    assert "what to do" in lower
    assert "wait for learning" in lower
    assert "check readers in topology" in lower
    # dev.15: the old "Confirm placements in Devices" step led to a page with
    # no place/confirm control; Help now says so and points at Topology.
    assert "confirm placements in devices" not in lower
    assert "no place or confirm control" in lower
    # Real in-panel links, never dead '#' or an external URL.
    hrefs = [link["href"] for link in out["links"] if link["href"] is not None]
    assert "#/topology" in hrefs and "#/quality" in hrefs
    assert "#/matrix" in hrefs and "#/overview" in hrefs
    assert all(href != "#" and href.startswith("#/") for href in hrefs), hrefs
    assert not re.search(r"https?://", text)


# --------------------------------------------------------------------------- #
# Unknown/unavailable states carry a plain next step
# --------------------------------------------------------------------------- #


def test_absent_next_step_helper_maps_engine_facts_to_plain_steps() -> None:
    _require_node()
    cases = {
        "group": {"identifiability": "non_identifiable", "group_id": "grp_1"},
        "insufficient": {"identifiability": "insufficient_evidence"},
        "stale": {"stale": True},
        "conflicted": {"mapping_status": "conflicted"},
        "nocell": {"cell_count": 0},
        "silent": {},
    }
    program = (
        "import { absentNextStep } from './reasons.js';\n"
        f"const cases = {lit(cases)};\n"
        "const out = {};\n"
        "for (const [key, ctx] of Object.entries(cases)) out[key] = absentNextStep(ctx);\n"
        "out.nullish = absentNextStep(null);\n"
        "console.log(JSON.stringify(out));\n"
    )
    out = _run(program)
    # dev.15: every branch that used to say "confirm placements in Devices"
    # (no such control exists) now says so plainly and links to Topology.
    for key in ("group", "conflicted", "nocell"):
        text = out[key]["text"].lower()
        assert "confirm placements in devices" not in text, out[key]
        assert "no control" in text, out[key]
        assert out[key]["href"] == "#/topology", out[key]
    assert "shares a circuit" in out["group"]["text"].lower(), out["group"]
    assert "conflicted" in out["conflicted"]["text"].lower(), out["conflicted"]
    assert "no reader has been matched" in out["nocell"]["text"].lower(), out["nocell"]
    assert "wait for learning" in out["insufficient"]["text"].lower(), out["insufficient"]
    assert "check readers in topology" in out["stale"]["text"].lower(), out["stale"]
    # Silence never crashes or invents a cause; it points to the Help view.
    for key in ("silent", "nullish"):
        assert out[key]["text"] and out[key]["href"] == "#/help", (key, out[key])
    for key, value in out.items():
        assert value["href"].startswith("#/"), (key, value)


def test_unknown_device_card_carries_a_plain_what_to_do_step() -> None:
    devices = _load("devices")
    matrix = _load("matrix")
    endpoints = _load("endpoints")
    api = {"/devices": devices, "/matrix": matrix, "/endpoints": endpoints}
    program = (
        _FETCH
        + "import { deviceEntries } from './labels.js';\n"
        + "import { deviceCard } from './view-devices.js';\n"
        + f"globalThis.__api = {lit(api)};\n"
        + "const entries = deviceEntries(globalThis.__api['/devices'], globalThis.__api['/matrix'], globalThis.__api['/endpoints']);\n"
        + "const walk = (n, out = []) => { out.push(n); for (const c of n.children || []) if (c instanceof Node) walk(c, out); return out; };\n"
        + "const pick = (id) => entries.find((e) => e.id === id);\n"
        + "const cardText = (id) => deviceCard(pick(id)) || null;\n"
        + "const cardOf = (id) => { const node = deviceCard(pick(id)); const nodes = walk(node); return { text: node.textContent, next: nodes.filter((n) => String(n.className || '').split(' ').includes('next-step')).map((n) => n.textContent), links: nodes.filter((n) => n.tagName === 'a').length, href: node.attrs.href }; };\n"
        + "const out = {\n"
        + "  east: cardOf('dev_auto_exterior_soffit_east'),\n"
        + "  nocell: cardOf('dev_auto_basement_bathroom_basement_bathroom_toilet_pot_lights'),\n"
        + "  plug: cardOf('pd_from_ha_2b1a8126a74b6d8e4baab1d4ac93c8bf'),\n"
        + "};\n"
        + "console.log(JSON.stringify(out));\n"
    )
    out = _run(program)
    east = out["east"]
    assert east["next"], east
    assert any("what to do" in step.lower() for step in east["next"]), east["next"]
    assert any("wait for learning" in step.lower() or "learning" in step.lower() for step in east["next"]), east["next"]
    # The technical term stays visible as a secondary hint on the card.
    assert "Insufficient Evidence" in east["text"], east["text"]
    assert "dev_auto_exterior_soffit_east" not in east["text"]
    assert east["links"] == 1, "a card is one anchor; the next step must not nest a link"

    nocell = out["nocell"]
    assert nocell["next"], nocell
    assert any("no control" in step.lower() and "topology" in step.lower() for step in nocell["next"]), nocell["next"]
    assert "No matrix cell for this load yet" in nocell["text"], nocell["text"]

    plug = out["plug"]
    assert any("0.3" in plug["text"] for _ in [0]) or "Measured" in plug["text"], plug
    assert plug["next"] == [], "a measured load with a value needs no unknown-state next step"


def _detail_api(device_id: str, extra: dict | None = None) -> dict:
    api = {
        "/devices": _load("devices"),
        "/matrix": _load("matrix"),
        "/endpoints": _load("endpoints"),
        "/health": _load("health"),
        "/status": _load("status"),
        f"/matrix/rows/{device_id}": next(
            (r for r in _load("matrix")["rows"] if r.get("row_id") == device_id), []
        ),
        f"/devices/{device_id}/records": [],
    }
    if extra:
        api.update(extra)
    return api


def test_device_detail_unknown_state_explains_terms_and_gives_next_step() -> None:
    api = _detail_api("dev_auto_exterior_soffit_east")
    program = (
        _FETCH
        + "import { state } from './core.js';\n"
        + "import { renderDevice } from './view-devices.js';\n"
        + f"globalThis.__api = {lit(api)};\n"
        + "state.deviceId = 'dev_auto_exterior_soffit_east';\n"
        + "const root = document.createElement('div');\n"
        + "document.body.append(root);\n"
        + "await renderDevice(root, new AbortController().signal);\n"
        + "const walk = (n, out = []) => { out.push(n); for (const c of n.children || []) if (c instanceof Node) walk(c, out); return out; };\n"
        + "const nodes = walk(root);\n"
        + "const links = nodes.filter((n) => n.tagName === 'a').map((n) => ({ text: n.textContent, href: n.attrs.href }));\n"
        + "const headings = nodes.filter((n) => ['h1', 'h2', 'h3'].includes(n.tagName)).map((n) => n.textContent);\n"
        + "console.log(JSON.stringify({ text: root.textContent, links, headings }));\n"
    )
    out = _run(program)
    text = out["text"]
    lower = text.lower()
    assert "No estimate yet for this device" in text
    assert "What to do" in text, text[:1200]
    assert "wait for learning" in lower, text[:1600]
    # Jargon is explained in place, never left bare.
    assert "Identifiability" in text
    assert "told apart" in lower or "separate this load" in lower or "can be told apart" in lower, text[:2000]
    assert "Bounds" in text
    assert "lowest" in lower or "highest" in lower or "range" in lower, text[:2000]
    assert "matrix cell" in lower, "the absent-cell sentence must explain what a matrix cell is"
    assert "one load" in lower and "one reader" in lower, text[:2000]
    # The jargon heading "Estimate (v3)" is replaced; dev.31 G2 drops "v3" /
    # "estimate format" from the detail footnote too (Help keeps the jargon).
    assert "Estimate (v3)" not in out["headings"], out["headings"]
    assert any("v3" in str(h).lower() for h in out["headings"]) is False, out["headings"]
    assert "estimate format" not in lower
    # dev.34 J5 + dev.54 F10: plain footnote wording; on a page with no
    # estimate it says no estimate was published, not "latest reading".
    assert "no estimate yet — the engine has not published a numeric estimate for this load." in lower, text[:1200]
    assert "status and bounds come from the engine’s latest reading for this load" not in lower, text[:1200]
    assert "latest estimate for this load" not in lower, text[:1200]
    # A working in-panel Help link sits on the detail page.
    help_links = [link for link in out["links"] if link["href"] == "#/help"]
    assert help_links, out["links"]


def test_device_detail_unconfirmed_mapping_next_step_mentions_confirming_placements() -> None:
    dev = {
        "subject_kind": "device",
        "subject_id": "pd_shared_unknown",
        "display_name": "Shared lamp",
        "point_w": None,
        "bounds": {"lower_w": None, "upper_w": None, "basis": "unavailable"},
        "status": "unknown",
        "identifiability": "non_identifiable",
        "group_id": "grp_shared",
        "method": "none",
        "confidence": {"identifiability": 1.0},
        "source_reader_ids": [],
        "versions": {"topology_version_id": "topo-315", "mapping_version_id": "map-78", "model_set_id": "mset-x"},
        "model_version_id": None,
        "updated_at": "2026-12-25T01:19:27.381985Z",
        "provisional": False,
        "unavailable_reason": "shared_ct_mapping_unconfirmed",
    }
    api = {
        "/devices": [dev],
        "/matrix": _load("matrix"),
        "/endpoints": _load("endpoints"),
        "/health": _load("health"),
        "/status": _load("status"),
        "/matrix/rows/pd_shared_unknown": [],
        "/devices/pd_shared_unknown/records": [],
    }
    program = (
        _FETCH
        + "import { state } from './core.js';\n"
        + "import { renderDevice } from './view-devices.js';\n"
        + f"globalThis.__api = {lit(api)};\n"
        + "state.deviceId = 'pd_shared_unknown';\n"
        + "const root = document.createElement('div');\n"
        + "document.body.append(root);\n"
        + "await renderDevice(root, new AbortController().signal);\n"
        + "console.log(JSON.stringify({ text: root.textContent }));\n"
    )
    text = _run(program)["text"]
    lower = text.lower()
    assert "what to do" in lower, text[:1600]
    assert "no control" in lower and "place" in lower, text[:2000]
    assert "shared CT mapping" in text or "shared CT mapping is not confirmed" in lower.lower() or "shares a circuit" in lower
    assert "Shared CT mapping unconfirmed" in text, "the plain reason must stay visible"
    assert "shared_ct_mapping_unconfirmed" not in text


def test_quality_issue_groups_and_page_include_plain_next_steps() -> None:
    program = (
        "import { qualityIssuesCard, renderQuality } from './view-quality.js';\n"
        "const issues = [\n"
        "  'plug_a: phase_unknown (topology phase unconfirmed)',\n"
        "  'plug_b: missing_sample (no sample in window)',\n"
        "  'plug_c: sensor_unavailable (no sample in window)',\n"
        "  'plug_d: stale_sample (age=240s)',\n"
        "];\n"
        "const card = qualityIssuesCard(issues, false);\n"
        "const walk = (n, out = []) => { out.push(n); for (const c of n.children || []) if (c instanceof Node) walk(c, out); return out; };\n"
        "const nexts = walk(card).filter((n) => String(n.className || '').split(' ').includes('next-step')).map((n) => n.textContent);\n"
        "console.log(JSON.stringify({ text: card.textContent, nexts }));\n"
    )
    out = _run(program)
    text = out["text"]
    lower = text.lower()
    assert len(out["nexts"]) >= 4, out["nexts"]
    assert "phase could not be determined" in lower and ("electrical leg" in lower or "phase" in lower), text
    # dev.30: no phase control exists in the panel; the remedy says so plainly
    # instead of pointing at a nonexistent Topology editor.
    assert "no phase control in this panel yet" in lower, text
    assert "electrician" not in lower and "update topology" not in lower, text
    assert "no sample in the window" in lower and ("check the reader" in lower or "topology" in lower), text
    assert "sensor unavailable" in lower and ("powered" in lower or "connected" in lower or "online" in lower), text
    assert "stale sample" in lower and ("topology" in lower or "online" in lower or "fresh reading" in lower), text
    assert "what to do" in lower
    # Raw codes stay behind the Show codes toggle.
    assert "phase_unknown" not in text and "missing_sample" not in text
    assert "sensor_unavailable" not in text and "stale_sample" not in text

    # The whole Quality view explains its lede in plain words with a Help link.
    api = {
        "/quality": _load("quality"),
        "/matrix": _load("matrix"),
        "/endpoints": _load("endpoints"),
    }
    program = (
        _FETCH
        + "import { renderQuality } from './view-quality.js';\n"
        + f"globalThis.__api = {lit(api)};\n"
        + "const root = document.createElement('div');\n"
        + "document.body.append(root);\n"
        + "await renderQuality(root, new AbortController().signal);\n"
        + "const walk = (n, out = []) => { out.push(n); for (const c of n.children || []) if (c instanceof Node) walk(c, out); return out; };\n"
        + "const nodes = walk(root);\n"
        + "const links = nodes.filter((n) => n.tagName === 'a').map((n) => n.attrs.href);\n"
        + "console.log(JSON.stringify({ text: root.textContent, links }));\n"
    )
    quality = _run(program)
    qlower = quality["text"].lower()
    assert "phase could not be determined" in qlower
    assert "what to do" in qlower
    assert "wait for learning" in qlower or "check readers in topology" in qlower or "confirm placements" in qlower
    assert "#/help" in quality["links"], quality["links"]
