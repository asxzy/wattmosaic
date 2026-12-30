"""Tests for the Home Assistant ingress panel served by ``addon/gateway.py``.

The panel used to be a single inline HTML string that showed a liveness table.
It is now three static files served under a strict Content-Security-Policy, so
the interesting behaviours are:

* only a Supervisor-ingress peer may see the panel; a direct API client gets a
  JSON descriptor and no assets at all;
* the asset handler serves exactly the allowlisted files, with the right content
  types and the same no-store/CSP headers as the shell;
* an unknown or traversing path returns a structured error instead of a file.

``_peer_trusted`` requires both the Supervisor IP **and** the identity header
that only the ingress proxy adds, so the tests rewrite ``TRUSTED_IPS`` to
``127.0.0.1`` (the test client's peer address) rather than spoofing an IP.

The Discover-card copy is checked as source shape across the shipped ES
modules (``_shipped_js()`` concatenates them); behaviour tests import the real
modules under node via ``panel_harness``.  These source-shape guards pin
user-visible wording, the same approach ``tools/dev/check_panel.py`` uses.
"""

from __future__ import annotations

import importlib.util
import re
import sys
from pathlib import Path

import pytest
from aiohttp.test_utils import TestClient, TestServer

REPO_ROOT = Path(__file__).resolve().parents[2]
GATEWAY_PATH = REPO_ROOT / "addon" / "gateway.py"
INGRESS_USER = {"X-Remote-User-Id": "test-user"}


def _load_gateway(monkeypatch: pytest.MonkeyPatch):
    """Import addon/gateway.py with a controlled environment.

    The module reads configuration at import time and builds routes from module
    globals, so each test gets a fresh copy.
    """
    monkeypatch.delenv("WM_GATEWAY_TRUSTED_INGRESS_IPS", raising=False)
    monkeypatch.delenv("WM_GATEWAY_UNAUTHENTICATED_NETWORKS", raising=False)
    spec = importlib.util.spec_from_file_location("wm_gateway_panel", GATEWAY_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    # The test client connects from loopback; trust that peer so the panel path
    # is exercised exactly as the Supervisor proxy would exercise it.
    module.TRUSTED_IPS = {"127.0.0.1"}
    return module


async def _client(gateway):
    """Start the real application without its upstream session startup hook."""
    slash = gateway.create_app()
    client = TestClient(TestServer(slash))
    await client.start_server()
    return client


@pytest.fixture
async def trusted(monkeypatch: pytest.MonkeyPatch):
    gateway = _load_gateway(monkeypatch)
    client = await _client(gateway)
    try:
        yield client
    finally:
        await client.close()


@pytest.fixture
async def untrusted(monkeypatch: pytest.MonkeyPatch):
    gateway = _load_gateway(monkeypatch)
    gateway.TRUSTED_IPS = {"192.0.2.5"}
    client = await _client(gateway)
    try:
        yield client
    finally:
        await client.close()


# --------------------------------------------------------------------------- #
# The shell
# --------------------------------------------------------------------------- #


async def test_panel_shell_is_served_to_ingress_peer(trusted: TestClient) -> None:
    response = await trusted.get("/", headers=INGRESS_USER)
    assert response.status == 200
    assert response.content_type == "text/html"
    body = await response.text()
    assert "<title>WattMosaic</title>" in body
    # The shell is a container, not a hardcoded liveness table.
    assert 'id="view"' in body
    # Every asset it names is same-origin and relative, so the same shell works
    # under /api/hassio_ingress/<token>/.
    assert 'src="ui/main.js"' in body
    assert 'href="ui/app.css"' in body
    assert 'href="ui/matrix.css"' in body


async def test_panel_nav_includes_matrix_link(trusted: TestClient) -> None:
    # The shell used to rely on app.js to inject the Matrix entry at boot, so a
    # static read of index.html could not see it and a clipped/absent tab went
    # unnoticed.  The nav is the contract the router reads, so pin the static
    # link here: it must be present with the right href/data-nav from the first
    # byte of HTML, before any JS runs.
    response = await trusted.get("/", headers=INGRESS_USER)
    assert response.status == 200
    body = await response.text()
    nav = re.search(r"<nav\b[^>]*>(.*?)</nav>", body, re.DOTALL)
    assert nav is not None, "shell has no <nav> block"
    links = re.findall(r"<a\b[^>]*>", nav.group(1))
    matrix = [
        link
        for link in links
        if re.search(r'href\s*=\s*["\']#/matrix["\']', link)
        and re.search(r'data-nav\s*=\s*["\']matrix["\']', link)
    ]
    assert len(matrix) == 1, f"expected exactly one static Matrix nav link, got {matrix}"
    # It must sit alongside the other links, not replace one, and be outside
    # the Advanced disclosure so it is visible on first paint.
    for name in ("overview", "devices", "events", "topology", "quality", "diagnostics", "debug"):
        assert any(f'data-nav="{name}"' in link for link in links), (
            f"nav lost its {name} link"
        )
    details = re.search(r'<details\s+class="nav-advanced">.*?</details>', nav.group(1), re.DOTALL)
    assert details is not None
    assert 'data-nav="matrix"' not in details.group(0)


async def test_panel_nav_keeps_matrix_primary_and_diagnostics_debug_in_advanced(
    trusted: TestClient,
) -> None:
    """dev.16 P1-5: Matrix is a primary tab; only Diagnostics/Debug sit in Advanced.

    The simulator could not discover Matrix behind "Advanced", so Matrix is now
    a direct primary link in the listed order Overview, Devices, Topology,
    Matrix, Data quality, Help.  Advanced keeps Diagnostics and Debug and still
    starts closed (it opens on click and when a deep link lands on one of its
    views).  All links remain inside <nav>.
    """
    response = await trusted.get("/", headers=INGRESS_USER)
    assert response.status == 200
    body = await response.text()
    nav = re.search(r"<nav\b[^>]*>(.*?)</nav>", body, re.DOTALL)
    assert nav is not None, "shell has no <nav> block"
    nav_html = nav.group(1)
    assert not re.search(
        r'<details\s+class="nav-advanced"[^>]*\bopen\b', nav_html
    ), "the Advanced disclosure must start closed"
    details = re.search(
        r'<details\s+class="nav-advanced">(.*?)</details>',
        nav_html,
        re.DOTALL,
    )
    assert details is not None, "nav has no closed <details class=\"nav-advanced\">"
    without_advanced = nav_html.replace(details.group(0), "")
    # Primary tabs are direct links in the listed order; Matrix is one of them.
    primary = (
        "overview", "devices", "events", "topology", "matrix", "quality", "help",
    )
    positions = [without_advanced.index(f'data-nav="{name}"') for name in primary]
    assert positions == sorted(positions), "primary tabs must keep their order"
    for name in primary:
        assert without_advanced.count(f'data-nav="{name}"') == 1, (
            f"{name} must be exactly one direct primary tab"
        )
    # Advanced keeps only Diagnostics and Debug, in order, never duplicated.
    advanced = details.group(1)
    for name in ("diagnostics", "debug"):
        assert advanced.count(f'data-nav="{name}"') == 1, f"{name} not in Advanced"
        assert f'data-nav="{name}"' not in without_advanced
    assert 'data-nav="matrix"' not in advanced
    assert advanced.index('data-nav="diagnostics"') < advanced.index('data-nav="debug"')
    assert "<summary>Advanced</summary>" in advanced
    # The matrix link is static markup; main.js no longer injects a nav entry.
    main_js = (REPO_ROOT / "addon" / "ui" / "main.js").read_text(encoding="utf-8")
    assert "addMatrixNav" not in main_js
    # The group label is styled in the one stylesheet (no inline style).
    css = (REPO_ROOT / "addon" / "ui" / "app.css").read_text(encoding="utf-8")
    assert ".nav-advanced" in css and ".nav-advanced-links" in css


async def test_nav_advanced_starts_closed_with_links_hidden_until_opened(
    trusted: TestClient,
) -> None:
    """Retest of dev.10 defect A: the disclosure must actually hide its links.

    The shell ships a closed <details class="nav-advanced">; the stylesheet
    keeps .nav-advanced-links out of the flow unless [open] is set.  A styled
    summary must never defeat the native <details> state.
    """
    response = await trusted.get("/", headers=INGRESS_USER)
    assert response.status == 200
    body = await response.text()
    assert '<details class="nav-advanced">' in body
    assert '<details class="nav-advanced" open>' not in body
    css = (REPO_ROOT / "addon" / "ui" / "app.css").read_text(encoding="utf-8")
    base = re.search(r"^\.nav-advanced-links\s*\{([^}]*)\}", css, re.MULTILINE)
    assert base is not None, "missing base .nav-advanced-links rule"
    assert "display: none" in base.group(1), base.group(1)
    opened = re.search(
        r"^\.nav-advanced\[open\]\s+\.nav-advanced-links\s*\{([^}]*)\}", css, re.MULTILINE
    )
    assert opened is not None, "missing .nav-advanced[open] .nav-advanced-links rule"
    assert "display: inline-flex" in opened.group(1), opened.group(1)


def test_router_opens_advanced_disclosure_only_for_advanced_views() -> None:
    """Deep links to Diagnostics/Debug open Advanced; Matrix and primary tabs close it."""
    core = (REPO_ROOT / "addon" / "ui" / "core.js").read_text(encoding="utf-8")
    assert "function syncAdvancedNav(" in core
    assert "'diagnostics', 'debug'" in core
    assert "'matrix'" not in core.split("const ADVANCED_VIEWS", 1)[1].split(";", 1)[0]
    assert "syncAdvancedNav(state.view);" in core


async def test_panel_shell_carries_the_strict_csp(trusted: TestClient) -> None:
    response = await trusted.get("/", headers=INGRESS_USER)
    csp = response.headers["Content-Security-Policy"]
    # No inline script may run; the panel's own file is the only source.
    assert "script-src 'self'" in csp
    assert "default-src 'none'" in csp
    assert "frame-ancestors 'self'" in csp
    # The ingress URL contains a per-install token; a cached old release must
    # never survive an upgrade.
    assert response.headers["Cache-Control"] == "no-store"
    assert response.headers["X-Content-Type-Options"] == "nosniff"


async def test_panel_shell_is_json_for_a_direct_peer(untrusted: TestClient) -> None:
    response = await untrusted.get("/", headers=INGRESS_USER)
    assert response.status == 200
    assert response.content_type == "application/json"
    payload = await response.json()
    assert payload["service"] == "wattmosaic-engine"
    assert payload["api"] == "/api/v1"


async def test_panel_shell_requires_the_ingress_identity_header(trusted: TestClient) -> None:
    """Trusting the IP alone would let any sibling container read the panel."""
    response = await trusted.get("/")
    assert response.content_type == "application/json"
    assert 'id="view"' not in await response.text()


# --------------------------------------------------------------------------- #
# Assets
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("path", "content_type", "needle"),
    [
        ("/ui/app.css", "text/css", "--accent:"),
        ("/ui/main.js", "text/javascript", "import {"),
        ("/ui/core.js", "text/javascript", "async function render("),
        ("/ui/mark.svg", "image/svg+xml", "<svg"),
    ],
)
async def test_panel_assets_are_served_with_type(
    trusted: TestClient, path: str, content_type: str, needle: str
) -> None:
    response = await trusted.get(path, headers=INGRESS_USER)
    assert response.status == 200
    assert response.content_type == content_type
    assert response.headers["Content-Security-Policy"].startswith("default-src 'none'")
    assert response.headers["Cache-Control"] == "no-store"
    assert needle in await response.text()


async def test_panel_asset_is_denied_to_a_direct_peer(untrusted: TestClient) -> None:
    response = await untrusted.get("/ui/main.js", headers=INGRESS_USER)
    assert response.status == 401
    payload = await response.json()
    assert payload["error"] == "unauthorized"


async def test_unknown_panel_asset_is_a_structured_404(trusted: TestClient) -> None:
    response = await trusted.get("/ui/secrets.txt", headers=INGRESS_USER)
    assert response.status == 404
    payload = await response.json()
    assert payload["error"] == "not_found"


async def test_asset_pattern_rejects_subdirectories_and_unknown_extensions(trusted: TestClient) -> None:
    """Only one flat segment with a shipped extension is served.

    The ES-module switch replaced the fixed allowlist with a vetted name
    pattern.  It must not open up nested paths (``ui/sub/x.js``) or arbitrary
    extensions (``ui/secrets.txt`` / ``ui/notes.md``).
    """
    for path in ("/ui/sub/x.js", "/ui/notes.md", "/ui/main.js.map", "/ui/.env"):
        response = await trusted.get(path, headers=INGRESS_USER)
        assert response.status == 404, path
        assert (await response.json())["error"] == "not_found"


async def test_asset_allowlist_cannot_walk_out_of_the_ui_directory(trusted: TestClient) -> None:
    """A crafted asset name must never return a file outside ``addon/ui``.

    ``aiohttp`` normalises ``..`` before routing, so some of these land on the
    proxy instead of the asset handler.  Whatever the route, the response must
    not be the source of ``gateway.py`` and must not be a 200 file read.
    """
    for path in ("/ui/..%2Fgateway.py", "/ui/%2e%2e/gateway.py", "/ui/gateway.py"):
        response = await trusted.get(path, headers=INGRESS_USER)
        assert response.status != 200, path
        body = await response.text()
        assert "def create_app" not in body, path
        if response.content_type == "application/json":
            # Either the asset handler rejects it (not_found) or the normalised
            # path falls through to the proxy, which cannot read files at all.
            assert (await response.json())["error"] in (
                "not_found",
                "unauthorized",
                "bad_gateway",
            )


async def test_missing_ui_directory_fails_loudly(trusted: TestClient) -> None:
    """A packaged image without the UI must explain itself, not 500."""
    gateway = sys.modules["wm_gateway_panel"]
    original = gateway.UI_INDEX
    gateway.UI_INDEX = Path("/nonexistent/index.html")
    try:
        response = await trusted.get("/", headers=INGRESS_USER)
    finally:
        gateway.UI_INDEX = original
    assert response.status == 503
    payload = await response.json()
    assert payload["error"] == "panel_unavailable"


# --------------------------------------------------------------------------- #
# The static checker itself
# --------------------------------------------------------------------------- #


def _panel_fixture(tmp_path: Path) -> Path:
    """Copy the shipped panel into a temp root the checker can mutate."""
    import shutil

    source = REPO_ROOT / "addon" / "ui"
    target = tmp_path / "ui"
    shutil.copytree(source, target)
    return target


def _panel_checker():
    spec = importlib.util.spec_from_file_location(
        "wm_check_panel", REPO_ROOT / "tools" / "dev" / "check_panel.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_checker_accepts_the_shipped_panel(tmp_path: Path) -> None:
    checker = _panel_checker()
    assert checker.check(_panel_fixture(tmp_path)) == []


def test_checker_rejects_an_external_origin(tmp_path: Path) -> None:
    checker = _panel_checker()
    root = _panel_fixture(tmp_path)
    shell = root / "index.html"
    shell.write_text(
        shell.read_text().replace(
            '<link rel="stylesheet" href="ui/app.css">',
            '<link rel="stylesheet" href="https://cdn.example/app.css">',
        )
    )
    errors = checker.check(root)
    assert any("external URL" in error or "missing asset" in error for error in errors)


def test_checker_rejects_an_inline_script(tmp_path: Path) -> None:
    checker = _panel_checker()
    root = _panel_fixture(tmp_path)
    shell = root / "index.html"
    shell.write_text(
        shell.read_text().replace("<body>", "<body>\n<script>alert(1)</script>")
    )
    assert any("inline <script>" in error for error in checker.check(root))


def test_checker_rejects_an_inline_style_block(tmp_path: Path) -> None:
    checker = _panel_checker()
    root = _panel_fixture(tmp_path)
    shell = root / "index.html"
    shell.write_text(
        shell.read_text().replace("<body>", "<body>\n<style>body{}</style>")
    )
    assert any("inline <style>" in error for error in checker.check(root))


def test_checker_rejects_an_inline_event_handler(tmp_path: Path) -> None:
    checker = _panel_checker()
    root = _panel_fixture(tmp_path)
    shell = root / "index.html"
    shell.write_text(
        shell.read_text().replace("<body>", '<body onload="boot()">')
    )
    assert any("inline event handler" in error for error in checker.check(root))


def test_checker_rejects_a_missing_asset(tmp_path: Path) -> None:
    checker = _panel_checker()
    root = _panel_fixture(tmp_path)
    (root / "main.js").unlink()
    errors = checker.check(root)
    assert any("missing addon/ui/main.js" in error or "references missing asset ui/main.js" in error for error in errors)


def test_checker_rejects_a_dangling_module_import(tmp_path: Path) -> None:
    """An import naming a module that was never shipped must fail the gate.

    The ES-module panel resolves imports relative to the module URL.  A typo or
    a deleted module would otherwise half-load the panel under ingress with only
    a console error to show for it.
    """
    checker = _panel_checker()
    root = _panel_fixture(tmp_path)
    script = root / "view-matrix.js"
    script.write_text(
        "import { thing } from './does-not-exist.js';\n" + script.read_text()
    )
    errors = checker.check(root)
    assert any("imports missing module" in error for error in errors), errors


def test_checker_rejects_eval_and_document_write(tmp_path: Path) -> None:
    checker = _panel_checker()
    root = _panel_fixture(tmp_path)
    script = root / "core.js"
    script.write_text(script.read_text() + "\neval('1'); document.write('x');\n")
    errors = checker.check(root)
    assert any("eval()" in error for error in errors)
    assert any("document.write()" in error for error in errors)


# --------------------------------------------------------------------------- #
# Discover-card copy: no raw engine code reaches a person
# --------------------------------------------------------------------------- #


def _shipped_js() -> str:
    """All shipped ES modules concatenated, for source-shape guards."""
    ui = REPO_ROOT / "addon" / "ui"
    return "\n".join(p.read_text(encoding="utf-8") for p in sorted(ui.glob("*.js")))


def _withheld_reason_keys() -> set[str]:
    """The keys of the panel's ``WITHHELD_REASONS`` table, parsed statically.

    the panel is shipped as ES modules, so this is the same
    static-parsing approach ``tools/dev/check_panel.py`` already uses for the
    panel.  It is a drift guard, not a rendering test: it fails when the engine
    grows a refusal the panel would show as title-cased enum text.
    """
    script = _shipped_js()
    block = re.search(
        r"const WITHHELD_REASONS = \{(.*?)\n\};", script, re.DOTALL
    )
    assert block is not None, "WITHHELD_REASONS table not found in the shipped modules"
    return set(re.findall(r"^\s{2}([a-z0-9_]+):", block.group(1), re.MULTILINE))


def test_every_named_candidate_refusal_has_a_human_phrasing() -> None:
    """A refused fixture must not surface as ``Already Declared State Entity``.

    ``already_declared_state_entity`` was exactly that on production: it reached
    the Withheld list and was title-cased.  The candidate reasons are exported
    constants, so the test reads them rather than restating them — a new reason
    added to the engine fails here until the panel explains it.
    """
    from wattmosaic_engine.ingestion import candidate_entities

    constants = {
        name: value
        for name, value in vars(candidate_entities).items()
        if name.startswith("REASON_") and isinstance(value, str)
    }
    assert constants, "candidate_entities exports no REASON_ constants"

    keys = _withheld_reason_keys()
    missing = sorted(set(constants.values()) - keys)
    assert not missing, f"no plain-English phrasing for {missing}"


def test_unknown_reason_codes_still_fall_back_to_title_case() -> None:
    """A newer engine's code must stay legible rather than render blank."""
    script = _shipped_js()
    assert "return titleCase(text);" in script
    assert "WITHHELD_REASONS[text] || titleCase(text)" not in script, (
        "the lookup must fall through to titleCase only for unknown codes, "
        "after the prose passthrough"
    )


def test_prefixed_withheld_reasons_are_handled() -> None:
    """The two parameterised reasons are not table keys, so pin their prefixes.

    ``main.py`` emits ``identified_by_aggregate_fit_on_<ct>`` and
    ``co_toggles_with_another_fixture_on_<ct>``.  A table lookup can never match
    them, and ``titleCase`` would render the CT slug inside a sentence.
    """
    engine = (REPO_ROOT / "engine" / "wattmosaic_engine" / "main.py").read_text(
        encoding="utf-8"
    )
    script = _shipped_js()
    for prefix in (
        "identified_by_aggregate_fit_on_",
        "co_toggles_with_another_fixture_on_",
    ):
        assert prefix in engine, f"{prefix} is no longer emitted by the engine"
        assert prefix in script, f"the panel does not phrase {prefix}"


def test_placed_empty_state_does_not_blame_the_evidence_bar_unconditionally() -> None:
    """The Placed slot must choose its message from why nothing is placed.

    On production a second Apply left ``accepted`` empty because every fixture
    was already written (``already_declared_state_entity``), yet the card said no
    fixture met the evidence bar.  The fix keys the message on that reason; this
    pins the branch so the false claim cannot come back silently.
    """
    script = _shipped_js()
    assert "isAlreadyWritten(reason)" in script, "empty state no longer reads the reason"
    assert "'already_declared_state_entity'" in script
    assert "already configured" in script
    # The evidence-bar claim survives only as the conservative fallback for
    # when no reason says "already written", and the old unconditional sentence
    # is gone.
    assert "No fixture reached the evidence bar for a measured placement." in script
    assert "No fixture met the evidence bar for a measured placement." not in script
    # The mixed branch (some already written, some not) must not excuse the
    # remainder with the evidence bar.  On a real 24 h response only 3 of 759
    # withheld+refused rows were previously applied fixtures; the rest were
    # ``mode_entity`` / ``not_a_load_*`` / ``wattmosaic_entity`` refusals that
    # were never load candidates, so they were never measured and cannot have
    # missed a bar.  Pin the branch by the false arm of the
    # ``everythingWritten`` ternary, which only exists for the mixed case.
    mixed = re.search(
        r"everythingWritten\s*\?\s*'(?P<all>[^']*)'\s*:\s*'(?P<mixed>[^']*)'",
        script,
    )
    assert mixed is not None, "the everythingWritten ternary is gone"
    assert "already written as a device" in mixed["mixed"]
    assert "evidence bar" not in mixed["mixed"], (
        "the mixed branch blames the evidence bar for rows that were never measured"
    )


def test_already_written_empty_states_do_not_claim_a_measurement() -> None:
    """Neither branch may say the run *proved* the fixtures it skipped.

    An already-declared entity is refused at the candidate layer, before any
    measurement, so "everything this window proved is already written" was
    vacuously true and implied a re-proof that never happened.  The mechanical
    fact (a duplicate refusal) is what the copy may state.  This is a
    source-shape guard, not a rendering test.
    """
    script = _shipped_js()
    assert "this window proved" not in script, (
        "the empty state claims the window re-proved rows that were refused "
        "before measurement"
    )
    mixed = re.search(
        r"everythingWritten\s*\?\s*'(?P<all>[^']*)'\s*:\s*'(?P<mixed>[^']*)'",
        script,
    )
    assert mixed is not None, "the everythingWritten ternary is gone"
    for arm in (mixed["all"], mixed["mixed"]):
        assert "duplicate" in arm, "the empty state does not state the mechanical refusal"
        assert "proved" not in arm
        assert "measured" not in arm


# --------------------------------------------------------------------------- #
# Discover-card honesty: apply toasts, refusal detail, and the notes footer
# --------------------------------------------------------------------------- #


def test_apply_toast_is_branched_on_the_applied_flag() -> None:
    """A 2xx is not a write, so the toast must read ``applied`` first.

    The engine answers a refusal with ``ok: true`` / ``applied: false`` / a
    ``detail``, and ``post()`` resolves for any 2xx.  Unconditionally toasting
    "Placements applied" therefore claimed a write that never happened.
    Source-shape guard only: it does not execute the button.
    """
    script = _shipped_js()
    handler = re.search(
        r"const result = outcome\.result;(?P<body>.*?)\n      \} catch",
        script,
        re.DOTALL,
    )
    assert handler is not None, "the apply handler no longer inspects the response"
    body = handler.group("body")
    assert "result.applied === true" in body, (
        "the success toast must be conditioned on applied === true"
    )
    # The success text exists, but only inside the applied branch.
    applied_branch = body[body.index("result.applied === true") :]
    assert "'Placements applied'" in applied_branch
    assert "The engine wrote every proven placement" in applied_branch
    # The refusal branch says nothing about a write and relays ``detail``.
    refusal = applied_branch[applied_branch.index("} else {") :]
    assert "Nothing changed" in refusal
    assert "result.detail" in refusal
    for word in ("Placements applied", "wrote", "re-projected"):
        assert word not in refusal, f"the refusal toast claims {word!r}"


def test_detail_notice_is_gated_on_a_hard_precondition() -> None:
    """Only ``ok: false`` may put ``detail`` on the card.

    ``e1448a8`` widened this gate to "is there a detail?", which made every
    ordinary read-only Discover that found a fixture render
    "Nothing written yet -- apply is false; pass apply=true ...".  The user
    pressed Discover; they never attempted a write, so a warning about not
    having written is a false alarm.  A refusal is ``ok: true`` /
    ``applied: false`` and its explanation belongs to the Apply toast (pinned
    by ``test_apply_toast_is_branched_on_the_applied_flag``), which is the only
    place the user can learn which switch to turn on.
    Source-shape guard only: there is no JS test harness for this panel.
    """
    script = _shipped_js()
    assert "if (data.ok === false && data.detail)" in script, (
        "the card notice must fire only for a hard precondition"
    )
    assert "if (data.detail) {" not in script, (
        "the card notice is ungated again, so a read-only refusal warns"
    )
    assert "notice('Nothing written yet'" not in script, (
        "a refusal is rendered on the analysis card instead of the apply toast"
    )
    assert "notice('Discovery reported a problem', String(data.detail), 'bad')" in script


def test_refusal_detail_reaches_the_user_through_the_apply_toast() -> None:
    """Gating the card must not drop the refusal explanation.

    The only way to learn "auto placement is disabled: turn on the
    'auto_placement' App option" is the apply toast, because the engine only
    emits that sentence when a write was attempted.  The toast must relay
    ``detail`` and must not claim anything was written.
    """
    script = _shipped_js()
    handler = re.search(
        r"const result = outcome\.result;(?P<body>.*?)\n      \} catch",
        script,
        re.DOTALL,
    )
    assert handler is not None, "the apply handler no longer inspects the response"
    body = handler.group("body")
    refusal = body[body.index("} else {") :]
    assert "result.detail" in refusal, "the refusal toast does not relay the engine's detail"
    assert "Nothing changed" in refusal
    assert "No placement was made; the topology is unchanged." in refusal
    # The card keeps the prior analysis after a refusal, so the toast is the
    # only surface for the explanation -- it must not be blanked or blank-capable.
    assert "state.discover = { ...state.discover, running: false }" in body, (
        "a refusal must keep the analysis on the card, not blank it"
    )
    for word in ("Placements applied", "wrote", "re-projected"):
        assert word not in refusal, f"the refusal toast claims {word!r}"


def test_hard_precondition_sentence_is_not_repeated_in_the_footer() -> None:
    """``ok: false`` carries its sentence in both ``detail`` and ``notes``.

    The notice renders ``detail``; the footer renders ``notes``.  Without a
    dedupe the card shows "no topology to place devices on" twice, once as an
    error and once as an engine note.
    """
    script = _shipped_js()
    footer = script[script.index("function discoveryFoot(") : script.index("function discoverPlacedRow(")]
    assert "String(note) === String(data.detail)" in footer, (
        "the footer does not drop a note that repeats the detail notice"
    )


def test_all_empty_discovery_does_not_claim_a_measurement_when_it_could_not_run() -> None:
    """An ``ok: false`` run must not be described as a comparison.

    ``POST /api/v1/discover/placements`` answers a hard precondition (no active
    topology) with ``ok: false``, ``detail`` "no topology to place devices on"
    and *every* collection empty.  That is indistinguishable from a run that
    finished and proved nothing by looking at the lists alone, so the card used
    to say the engine "compared every fixture transition ... and found nothing
    it could prove. That is a measurement result".  With no topology the engine
    returns before it reads a transition, so that sentence claims a measurement
    that never happened.  The empty state must branch on ``ok``.

    Source-shape guard only: this panel has no JS test harness, so the branch is
    pinned statically, like the other guards in this module.
    """
    script = _shipped_js()
    start = script.index("if (nothing) {")
    end = script.index("return card(DISCOVER_TITLE, body, {", start)
    block = script[start:end]
    arms = re.search(
        r"if \(data\.ok === false\) \{(?P<hard>.*?)\n    \} else \{(?P<ran>.*?)\n    \}",
        block,
        re.DOTALL,
    )
    assert arms is not None, (
        "the all-empty empty state no longer branches on ok, so a hard "
        "precondition renders the measurement verdict again"
    )
    hard, ran = arms["hard"], arms["ran"]
    assert "'Discovery could not run'" in hard
    for claim in (
        "found nothing it could prove",
        "measurement result",
        "compared",
        "measured",
    ):
        assert claim not in hard, (
            f"the ok:false empty state still claims a measurement ({claim!r})"
        )
    # The reason lives in the notice above; repeating the sentence is the
    # duplicate ``discoveryFoot`` already filters out of the footer.  Compare
    # rendered strings only: the branch's own comments quote the engine detail.
    rendered = "\n".join(
        line for line in block.splitlines() if not line.strip().startswith("//")
    )
    assert "no topology to place devices on" not in rendered
    # A completed run that proved nothing keeps its accurate wording.
    assert "'No shared circuits could be resolved'" in ran
    assert "found nothing it could prove" in ran
    assert "measurement result" in ran


def test_engine_notes_are_phrased_not_joined_raw() -> None:
    """The footer used to join ~25 ``entity: code`` notes verbatim.

    That printed ``too_few_corroborations`` and friends in the most visible
    place on the card.  ``withheldReason`` already has a human phrasing for
    them, so the note formatter must route through it and must not simply
    ``notes.join(' ')``.  Source-shape guard.
    """
    script = _shipped_js()
    assert "`Engine notes: ${notes.join(' ')}`" not in script, (
        "the footer still joins raw reason codes"
    )
    formatter = script[
        script.index("function splitEntityNote(") : script.index(
            "function discoveryFoot("
        )
    ]
    assert "withheldReason(reason)" in formatter, (
        "the note formatter must phrase through withheldReason"
    )
    # Prose notes are passed through, decided by the same bare-code test
    # withheldReason uses -- a sentence must not be title-cased.
    assert "/[^a-z0-9_]/.test(reason)" in formatter
    assert "const parsed = splitEntityNote(note)" in formatter
    # Many notes are grouped by reason with counts instead of dumped.
    assert "NOTE_DETAIL_LIMIT" in formatter
    assert "not placed, by reason" in formatter


# --------------------------------------------------------------------------- #
# Discover-card window selector
#
# The panel is shipped as ES modules, so there is a node module harness
# unit harness to call ``discoverWindow()`` (the same reason every guard in this
# module reads the source).  These are static drift guards: they pin that the
# request body carries a *selected* window, that a long option exists, and that
# the write path reuses the window the reviewed run used.  Rendering, the
# ``<select>`` itself, and the elapsed clock are not executed here.
# --------------------------------------------------------------------------- #


def _discover_window_options() -> list[tuple[int, str]]:
    """The ``(hours, label)`` pairs of the panel's ``DISCOVER_WINDOWS`` table.

    Parsed statically for the same reason as ``_withheld_reason_keys``.  It
    fails loudly if the table is reshaped, because the guards below lean on the
    options actually shipped rather than a restated copy.
    """
    script = _shipped_js()
    block = re.search(
        r"const DISCOVER_WINDOWS = Object\.freeze\(\[(.*?)\n  \]\);",
        script,
        re.DOTALL,
    )
    assert block is not None, "DISCOVER_WINDOWS table not found in the shipped modules"
    return [
        (int(hours), label)
        for hours, label in re.findall(
            r"\{ hours: (\d+), label: '([^']*)'", block.group(1)
        )
    ]


def test_discover_window_options_cover_the_useful_windows() -> None:
    """The card must offer the long windows, not just the 24 h default.

    On production a 24 h window found 0 groups on light CTs, 48 h found 10 and
    168 h found 60.  Without a long option in the selector the shared
    light-circuit disaggregation the engine can do is unreachable from the UI.
    """
    options = _discover_window_options()
    hours = [value for value, _ in options]
    assert hours == [24, 48, 72, 168], f"unexpected windows: {hours}"
    # A 72/168-style option exists, and the week option says so in words.
    assert 168 in hours
    week = dict(options)[168]
    assert "7 days" in week and "168" in week
    # The default is an explicit constant, not a bare literal at the call site,
    # and it is the fast first run.
    script = _shipped_js()
    assert "const DISCOVER_DEFAULT_HOURS = 24;" in script


#: The pure window helper block: the table, the default and the three lookups.
#: It is sliced out of the IIFE because the panel has no module seam, and it is
#: *executed* under node rather than pattern-matched -- this is the one
#: behaviour test in this section, the rest are source-shape guards.
_WINDOW_HELPER_START = "const DISCOVER_WINDOWS"
_WINDOW_HELPER_END = "/* ---------------------------------------------------------------------- *\n * Application state"


def _node_window_helpers():
    """Load ``DISCOVER_WINDOWS`` and its helpers into node and report them.

    Returns ``None`` when node is not installed: the panel itself does not need
    node at runtime, so a missing toolchain skips this test instead of failing
    the suite, exactly as ``scripts/validate_addon.sh`` does for ``node --check``.
    """
    import json
    import shutil
    import subprocess

    node = shutil.which("node")
    if not node:
        return None
    script = _shipped_js()
    start = script.index(_WINDOW_HELPER_START)
    end = script.index(_WINDOW_HELPER_END, start)
    block = script[start:end]
    program = (
        "const num = (v, d = 0) => String(v);\n"
        f"{block}\n"
        "const hours = [24, 48, 72, 168, 12, 2160];\n"
        "console.log(JSON.stringify({\n"
        "  options: DISCOVER_WINDOWS.map((o) => ({ hours: o.hours, label: o.label })),\n"
        "  defaultHours: DISCOVER_DEFAULT_HOURS,\n"
        "  long: hours.map((h) => [h, discoverLongRun(h)]),\n"
        "  labels: hours.map((h) => [h, discoverWindowLabel(h)]),\n"
        "  known: hours.map((h) => [h, Boolean(discoverWindow(h))]),\n"
        "}));\n"
    )
    completed = subprocess.run(
        [node, "-e", program],
        capture_output=True,
        text=True,
        check=True,
    )
    return json.loads(completed.stdout)


def test_window_helper_lookups_and_long_threshold_behaviour() -> None:
    """Execute the pure window helper in node and pin what it returns.

    Unlike the request-flow guards in this section, this is a behaviour test:
    the helper is sliced out of the IIFE (the panel has no module seam) and run
    under node.  It pins the offered windows, the 24 h default, that 72 h and
    168 h are treated as long waits, and that an unlisted window still gets a
    readable label rather than ``undefined``.  Skipped without node, which is
    not needed to serve the panel.
    """
    result = _node_window_helpers()
    if result is None:
        pytest.skip("node is not installed; the panel does not need it at runtime")

    assert [option["hours"] for option in result["options"]] == [24, 48, 72, 168]
    assert result["defaultHours"] == 24
    # The pairs come back as lists, so coerce the hours back to ``int``.
    assert {int(hours): flag for hours, flag in result["long"]} == {
        24: False, 48: False, 72: True, 168: True,
        12: False, 2160: True,
    }
    labels = {int(hours): text for hours, text in result["labels"]}
    assert labels[24] == "24 h"
    assert labels[168] == "7 days (168 h)"
    # An unlisted but valid engine window is still labelled, never "undefined".
    assert labels[12] == "12 h"
    assert labels[2160] == "2160 h"
    known = {int(hours): flag for hours, flag in result["known"]}
    assert known[168] is True
    assert known[12] is False



def test_discover_request_posts_the_selected_window() -> None:
    """The read-only body must carry ``lookback_hours`` from the selector.

    The shipped card posted a literal 24 h.  The engine accepts up to 2160 h and
    its evidence grows strongly with the window, so the request must read the
    selection instead of a hardcoded value.  It must still be read-only:
    ``apply: false`` stays in the same body.
    """
    script = _shipped_js()
    call = re.search(
        r"const outcome = await startDiscoveryJob\(\{(?P<body>.*?)\n    \}, \(payload\)",
        script,
        re.DOTALL,
    )
    assert call is not None, "the read-only discover request moved or was removed"
    body = call.group("body")
    assert "apply: false" in body, "discovery must stay read-only"
    assert "lookback_hours" in body, (
        "the discover body no longer sends a lookback window"
    )
    assert "lookback_hours: hours" in body, (
        "the request must use the selected window, not a literal"
    )
    # The pinned value comes from the selection read before the request.
    assert "const hours = state.discover.window;" in script
    # No literal 24 survives as the request's window.
    assert "lookback_hours: 24" not in script


def test_apply_request_reuses_the_reviewed_window() -> None:
    """An apply must write the window the card's analysis was run with.

    Showing evidence for one window and writing another is the failure this
    pins against: ``runDiscovery`` sets ``ranWindow`` and the apply body reads
    it, so a later selector change cannot move the write off the reviewed
    window.
    """
    script = _shipped_js()
    call = re.search(
        r"const outcome = await startDiscoveryJob\(\{(?=\s*apply: true)(?P<body>.*?)\n        \}\);",
        script,
        re.DOTALL,
    )
    assert call is not None, "the apply request moved or was removed"
    body = call.group("body")
    assert "apply: true" in body
    assert "lookback_hours" in body, "the apply request dropped the window"
    assert "state.discover.ranWindow" in body, (
        "apply must use the window the reviewed analysis ran with"
    )
    # The run pins that window before the read-only request is sent.
    run = script[script.index("async function runDiscovery()") : script.index("function discoverCard(")]
    assert "ranWindow: hours" in run, "runDiscovery does not pin the window it reads"
    # Both call sites must agree: the same pinned field feeds discover, footer
    # and apply, so there is one selected window rather than two opinions.
    assert body.count("lookback_hours") == 1


def test_discovery_polls_status_and_shows_error() -> None:
    """Discovery must start a job, poll its GET status, and surface the real error.

    Replaces the old single blocking POST.  The start helper must call the
    status GET with the job id, must map the answer through
    ``discoveryStatusOutcome``, and ``runDiscovery`` must render the outcome's
    ``error`` text on a failed job (not a generic "Discovery failed").  These are
    source-shape guards: removing the poll or the error rendering breaks them.
    """
    script = _shipped_js()

    # The poll helper GETs the status route with the returned job id and maps
    # every answer through the pure outcome helper.
    helper = script[
        script.index("function startDiscoveryJob(") : script.index(
            "async function runDiscovery()"
        )
    ]
    assert "`${DISCOVER_PATH}/${encodeURIComponent(jobId)}`" in helper, (
        "the poll no longer GETs /discover/placements/{job_id}"
    )
    assert "discoveryStatusOutcome(payload)" in helper, (
        "the poll does not map the status answer through discoveryStatusOutcome"
    )
    assert "setTimeout(() => poll(jobId)" in helper, (
        "the poll is not a bounded setTimeout loop"
    )
    assert "clearTimeout(timer)" in helper, "the poll timer is not cleaned up"
    assert "hasOwnProperty.call(outcome, 'error')" in helper, (
        "a failed outcome is not distinguished from a completed one"
    )
    # The cancel guard: navigation bumps the token and no GET follows a cancel.
    assert "token !== slots.discoveryGeneration" in helper, (
        "the poll has no navigation cancel guard"
    )
    assert "slots.discoveryGeneration += 1" in script[script.index("function applyRoute()") :], (
        "navigation does not signal the discovery poll to cancel"
    )

    # runDiscovery renders the failed job's real error text and the completed
    # result via the existing renderer.
    run = script[
        script.index("async function runDiscovery()") : script.index(
            "function discoverCard("
        )
    ]
    assert "const err = outcome.error;" in run, (
        "runDiscovery does not read the actual error from the job status payload"
    )
    assert "discoverErrorCard(err)" in run, (
        "runDiscovery does not render the failed job's error text"
    )
    assert "discoverCard(data)" in run, (
        "runDiscovery no longer renders a completed result with the existing card"
    )
    assert "notify('Discovery timed out'" in run, (
        "runDiscovery has no bounded-timeout message"
    )


def test_long_window_loading_state_says_the_wait_is_long() -> None:
    """168 h measured 155 s, so a silent card looks dead.

    The loading path must keep its spinner and state the long wait in words,
    without inventing a progress percentage.  The elapsed clock reports real
    time only.
    """
    script = _shipped_js()
    loading = script[
        script.index("function discoverLoadingCard()") : script.index(
            "function discoverErrorCard("
        )
    ]
    assert "spinner" in loading, "the loading state lost its liveness animation"
    assert "discoverLongRun(hours)" in loading, "the long-window branch is gone"
    assert "2.5 minutes" in loading, "the long-window wait is not stated in words"
    assert "topology-discover-elapsed" in loading, "the elapsed clock is gone"
    assert "duration((Date.now() - startedAt) / 1000)" in script, (
        "the elapsed clock does not count real elapsed time"
    )
    # Compare rendered strings and calls only: the comments *say* there is no
    # percentage, so searching the raw block would match its own denial.
    rendered = "\n".join(
        line for line in loading.splitlines() if not line.strip().startswith("//")
    )
    assert not re.search(r"percent\(|progress|width:\s*['\"`]", rendered), (
        "the loading state fabricates a percentage or a progress bar"
    )
    # The selector is disabled for the duration of a run and restored after it.
    assert "windowSelect.disabled = false;" in script


# --------------------------------------------------------------------------- #
# Expired ingress session
#
# The Supervisor holds the ingress session for 15 minutes and renews it on every
# request it proxies.  A tab left hidden or open past that window makes no
# requests, so the session lapses and the next call answers 401 -- which the
# panel used to render as a bare error with no way forward.  the panel has no
# module seam, so these are static guards on the recovery path, the same
# approach as the Discover-card guards above.
# --------------------------------------------------------------------------- #


def test_the_panel_reloads_the_document_when_the_ingress_session_expires() -> None:
    """A 401 under ingress must recover, not strand the user on an error.

    Only the Supervisor can mint a new session, and it does so when the
    top-level document is loaded.  The panel therefore has to reload rather than
    retry: the same request keeps failing until the document is fetched again.
    """
    script = _shipped_js()
    assert "INGRESS" in script, "the panel does not detect the ingress prefix"
    assert "reloadForSession" in script, "the panel has no session-recovery path"
    assert "location.replace(location.href)" in script, (
        "recovery must reload the current document so the Supervisor issues a "
        "fresh ingress session"
    )

    # The reload is wired to the 401 branch specifically, not to every failure.
    assert "response.status === 401 && INGRESS" in script, (
        "the session-expiry reload is not gated on 401 under ingress"
    )
    # ...and not to the gateway's own JSON 401 (a bad WM_API_TOKEN), which a
    # reload cannot fix and would turn into a reload loop.
    assert "!(payload && payload.error)" in script, (
        "the reload does not exclude the gateway's JSON 401 (bad API token)"
    )


def test_a_resumed_tab_probes_the_session_even_off_the_overview() -> None:
    """Coming back to a hidden tab must not wait for a click to find a 401.

    The poll only runs on the overview, so a topology or device page resumed
    after a long hide would otherwise discover the expired session on the next
    interaction.  The resume path touches ``/health`` regardless of view.
    """
    script = _shipped_js()
    match = re.search(
        r"document\.addEventListener\('visibilitychange'.*?\n    \}\);",
        script,
        re.DOTALL,
    )
    assert match is not None, "visibilitychange handler not found"
    handler = match.group(0)
    assert "document.hidden" in handler, "a hidden tab must not issue requests"
    assert "pollTick()" in handler, "the overview must refresh on resume"
    assert "get('/health')" in handler, (
        "a non-overview resume must still probe the session"
    )


def _js_function_body(script: str, signature: str) -> str:
    """Return the brace-matched body of ``signature`` (up to its closing brace).

    the panel is shipped as ES modules, so this is the same
    static source parsing the neighbouring tests use.  Brace matching keeps the
    assertion scoped to one function rather than the whole file — a bare
    ``"fetchOverview" in script`` check would pass even if ``pollTick`` reverted,
    because the helper itself and an explanatory comment still mention it.
    """
    match = re.search(re.escape(signature) + r"\s*\{", script)
    assert match is not None, f"{signature} not found"
    depth = 1
    index = match.end()
    while index < len(script) and depth:
        char = script[index]
        if char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
        index += 1
    return script[match.end() : index - 1]


def _strip_js_comments(body: str) -> str:
    """Drop ``//`` line comments so they cannot satisfy a call assertion."""
    return "\n".join(line.split("//", 1)[0] for line in body.splitlines())


def test_poll_tick_uses_the_lightweight_overview_fetcher() -> None:
    """The 8s poll must call ``fetchOverviewLive()``, never ``fetchOverview()``.

    The two differ in cost: ``fetchOverview`` also fetches ``/residuals`` and
    ``/mapping`` (an N+1 model read before commit b959997), whose results the
    poll discarded.  This guard reads only ``pollTick``'s body, so reverting the
    call — or reintroducing an expensive endpoint in the tick — fails here.
    """
    body = _strip_js_comments(_js_function_body(_shipped_js(), "async function pollTick()"))

    assert "fetchOverviewLive()" in body, (
        "pollTick no longer uses the lightweight fetchOverviewLive()"
    )
    assert "fetchOverview(" not in body, (
        "pollTick reverted to the expensive fetchOverview()"
    )
    assert "'/residuals'" not in body and "'/mapping'" not in body, (
        "pollTick must not fetch the expensive residuals/mapping endpoints"
    )


# --------------------------------------------------------------------------- #
# AC-1 / AC-7: the retired dedicated-CT vocabulary (task-12)
# --------------------------------------------------------------------------- #


def test_checker_rejects_stray_retired_vocabulary(tmp_path: Path) -> None:
    """AC-1: the panel must not print the retired concept.

    ``Dedicated CTs`` was a real row label before ADR-0029.  Reintroducing it
    anywhere outside the one allowlisted alias line must fail the static gate,
    so the vocabulary cannot drift back in during a later edit.
    """
    checker = _panel_checker()
    root = _panel_fixture(tmp_path)
    script = root / "view-devices.js"
    script.write_text(script.read_text().replace("['Branch CTs'", "['Dedicated CTs'"))
    errors = checker.check(root)
    assert any("retired dedicated CT concept" in error for error in errors), errors


def test_checker_rejects_a_deleted_legacy_alias(tmp_path: Path) -> None:
    """AC-7: deleting the alias restores the ``titleCase`` leak.

    Without ``STRINGS.dedicated_device`` a stored legacy role renders
    ``titleCase("dedicated_device")`` = "Dedicated Device" -- a different wrong
    string that no plain grep for the old label would find.  The smoke check
    replays the panel's own ``label`` and must catch it.
    """
    checker = _panel_checker()
    root = _panel_fixture(tmp_path)
    script = root / "core.js"
    script.write_text(
        script.read_text().replace("  dedicated_device: 'Branch CT',\n", "")
    )
    errors = checker.check(root)
    assert any("must read 'Branch CT'" in error for error in errors), errors
    # The vocabulary scan alone does not fire: the word is gone, and only the
    # render replay can see that the *rendering* regressed.
    assert not any("retired dedicated CT concept" in error for error in errors)


def test_checker_rejects_an_alias_that_renders_the_retired_word(tmp_path: Path) -> None:
    """The allowlist is conditional on the alias *rendering* ``Branch CT``."""
    checker = _panel_checker()
    root = _panel_fixture(tmp_path)
    script = root / "core.js"
    script.write_text(
        script.read_text().replace(
            "dedicated_device: 'Branch CT'", "dedicated_device: 'Dedicated Device'"
        )
    )
    errors = checker.check(root)
    assert any("retired dedicated CT concept" in error for error in errors), errors
    assert any("must read 'Branch CT'" in error for error in errors), errors


def test_the_render_replay_is_not_vacuous() -> None:
    """A broken ``titleCase`` port would make every AC-7 assertion pass.

    The replay asserts the fallback it depends on actually works, so an
    unknown value must come out title-cased rather than passed through.
    """
    checker = _panel_checker()
    strings = checker.panel_strings(_shipped_js())
    assert strings, "the STRINGS table could not be parsed"
    assert checker.render_label("dedicated_device", strings) == "Branch CT"
    assert checker.render_label("not_a_real_role", strings) == "Not A Real Role"


def test_the_panel_prints_no_retired_ct_wording() -> None:
    """The rendered surfaces task-12 touched, pinned by their new wording."""
    script = _shipped_js()
    assert "['Monitored by', (topology.branch_ct_ids || []).join(', ')" in script, (
        "the placement card no longer feeds Monitored by from branch_ct_ids"
    )
    assert "'Dedicated CTs'" not in script
    assert "feed · ${counts.branch} branch · ${counts.unknown} unknown" in script, (
        "the Circuits hint still reports a dedicated count"
    )
    assert "const order = { main: 0, branch: 1, unknown: 2 };" in script
    assert "['Monitoring', label(configuration.monitoring)]," not in script, (
        "the declared-configuration Monitoring row is derived state, not a declaration"
    )
    css = (REPO_ROOT / "addon" / "ui" / "app.css").read_text(encoding="utf-8")
    assert 'data-type="dedicated_device"' not in css, "the retired swatch rule is back"
