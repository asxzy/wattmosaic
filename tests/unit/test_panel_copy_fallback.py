"""P1-11: clipboard failures fall back to a visible selectable textarea.

Every copy action in the panel (device export, diagnostics bundle, debug group
id) must catch a missing or rejecting ``navigator.clipboard.writeText`` and
offer the text in a visible textarea with a plain toast ("Copy failed — select
and copy below") — never an unhandled rejection and never the misleading
"Export failed" when the fetch itself succeeded.
"""

from __future__ import annotations

import json

import pytest

from tests.unit.panel_harness import EVENT_DOM_SHIM, lit, node_path, run_esm


def _require_node() -> None:
    if not node_path():
        pytest.skip("node is not installed; the panel does not need it at runtime")


_EXPORT_PAYLOAD = {"device_id": "dev_x", "device": {"name": "Soffit East"}}


def _program(body: str, api: dict | None = None, *, clipboard: str = "reject") -> str:
    """Build an ESM driver with fetch, toasts host, clipboard mode and DOM probes."""
    api_js = lit(api or {"/export/dev_x": _EXPORT_PAYLOAD})
    if clipboard == "reject":
        clip = (
            "Object.defineProperty(globalThis, 'navigator', { configurable: true, value: {\n"
            "  clipboard: { writeText: async () => { throw new Error('clipboard denied'); } },\n"
            "} });\n"
        )
    elif clipboard == "missing":
        clip = (
            "Object.defineProperty(globalThis, 'navigator', { configurable: true, value: {} });\n"
        )
    else:
        clip = (
            "const copied = [];\n"
            "Object.defineProperty(globalThis, 'navigator', { configurable: true, value: {\n"
            "  clipboard: { writeText: async (text) => { copied.push(String(text)); } },\n"
            "} });\n"
        )
    return (
        "const __requests = [];\n"
        f"globalThis.__api = {api_js};\n"
        "globalThis.fetch = async (url, init) => {\n"
        "  const method = (init && init.method) || 'GET';\n"
        "  const path = String(url).replace(/^.*\\/api\\/v1/, '');\n"
        "  __requests.push([method, path]);\n"
        "  const key = path.split('?')[0];\n"
        "  if (method === 'GET' && key in globalThis.__api) {\n"
        "    const code = (globalThis.__http_status || {})[key] || 200;\n"
        "    return { ok: code < 400, status: code, text: async () => JSON.stringify(globalThis.__api[key]) };\n"
        "  }\n"
        "  return { ok: false, status: 404, text: async () => '{\"error\":\"not_found\"}' };\n"
        "};\n"
        "const unhandled = [];\n"
        "process.on('unhandledRejection', (e) => { unhandled.push(String((e && e.message) || e)); });\n"
        + clip
        + "const __origCreate = document.createElement;\n"
        + "document.createElement = (tag) => { const n = __origCreate(tag); if (!n.style) n.style = {}; return n; };\n"
        # toasts host (the real index.html has this element)
        + "const toasts = document.createElement('div'); toasts.id = 'toasts'; document.body.append(toasts);\n"
        + body
        + "await new Promise((r) => setTimeout(r, 30));\n"
        + "const walk = (n, out = []) => { out.push(n); for (const c of n.children || []) if (c instanceof Node) walk(c, out); return out; };\n"
        + "const nodes = walk(document.body);\n"
        + "const hasClass = (n, cls) => String(n.className || '').split(/\\s+/).includes(cls);\n"
        + "const fallback = nodes.find((n) => hasClass(n, 'copy-fallback')) || null;\n"
        + "const ta = fallback ? walk(fallback).find((n) => n.tagName === 'textarea') : null;\n"
        + "console.log(JSON.stringify({\n"
        + "  unhandled, requests: __requests,\n"
        + "  fallback: fallback ? { text: fallback.textContent, id: fallback.id } : null,\n"
        + "  textareaValue: ta ? ta.value : null,\n"
        + "  textareaText: ta ? ta.textContent : null,\n"
        + "  toastText: (nodes.find((n) => n.id === 'toasts') || {}).textContent || '',\n"
        + "  copied: typeof copied === 'undefined' ? [] : copied,\n"
        + "  clicks: typeof clicks === 'undefined' ? [] : clicks,\n"
        + "}));\n"
        + "process.exit(0);\n"
    )


def test_copy_export_clipboard_rejection_falls_back_to_selectable_textarea() -> None:
    """P1-11: a rejecting clipboard shows the export JSON in a textarea and a
    plain toast; the fetch succeeded so it is not reported as an export failure."""
    _require_node()
    program = _program(
        "import { copyExport } from './view-devices.js';\n"
        "await copyExport('dev_x');\n",
        clipboard="reject",
    )
    out = run_esm(program, shim=EVENT_DOM_SHIM)
    assert out["unhandled"] == [], out["unhandled"]
    assert out["fallback"] is not None, out
    ta = out["textareaValue"] or out["textareaText"] or ""
    parsed = json.loads(ta)
    assert parsed == _EXPORT_PAYLOAD, parsed
    assert "Copy failed — select and copy below" in out["toastText"], out["toastText"]
    assert "Export failed" not in out["toastText"], out["toastText"]
    assert out["requests"] == [["GET", "/export/dev_x"]], out["requests"]


def test_copy_export_without_clipboard_api_falls_back() -> None:
    """P1-11: a browser with no navigator.clipboard gets the same fallback."""
    _require_node()
    program = _program(
        "import { copyExport } from './view-devices.js';\n"
        "await copyExport('dev_x');\n",
        clipboard="missing",
    )
    out = run_esm(program, shim=EVENT_DOM_SHIM)
    assert out["unhandled"] == [], out["unhandled"]
    assert out["fallback"] is not None, out
    assert json.loads(out["textareaValue"] or out["textareaText"]) == _EXPORT_PAYLOAD
    assert "Copy failed — select and copy below" in out["toastText"], out["toastText"]


def test_copy_export_success_uses_clipboard_and_shows_no_fallback() -> None:
    """P1-11: when the clipboard works the export goes there, no textarea."""
    _require_node()
    program = _program(
        "import { copyExport } from './view-devices.js';\n"
        "await copyExport('dev_x');\n",
        clipboard="ok",
    )
    out = run_esm(program, shim=EVENT_DOM_SHIM)
    assert out["unhandled"] == [], out["unhandled"]
    assert out["fallback"] is None, out
    assert out["copied"] and json.loads(out["copied"][0]) == _EXPORT_PAYLOAD, out["copied"]
    assert "Export copied" in out["toastText"], out["toastText"]


def test_copy_diagnostics_rejection_falls_back_and_does_not_throw() -> None:
    """P1-11: the diagnostics Copy action shows the redacted bundle in the
    fallback textarea instead of only a toast."""
    _require_node()
    report = {"engine_health": {"status": "ok"}, "note": "redacted"}
    program = _program(
        "import { copyDiagnostics } from './view-diagnostics.js';\n"
        f"await copyDiagnostics({lit(report)});\n",
        api={"/export/dev_x": _EXPORT_PAYLOAD},
        clipboard="reject",
    )
    out = run_esm(program, shim=EVENT_DOM_SHIM)
    assert out["unhandled"] == [], out["unhandled"]
    assert out["fallback"] is not None, out
    assert json.loads(out["textareaValue"] or out["textareaText"]) == report
    assert "Copy failed — select and copy below" in out["toastText"], out["toastText"]


def test_download_export_offers_json_file_download() -> None:
    """P1-11: a JSON file download (Blob + anchor download) is offered as the
    reliable alternative to the clipboard."""
    _require_node()
    body = (
        "const clicks = [];\n"
        "const blobs = [];\n"
        "const origCreate = document.createElement;\n"
        "document.createElement = (tag) => {\n"
        "  const n = origCreate(tag);\n"
        "  if (tag === 'a') n.click = () => { clicks.push({ download: n.download || n.attrs.download || null, href: n.href || n.attrs.href || null }); };\n"
        "  return n;\n"
        "};\n"
        "if (globalThis.URL) {\n"
        "  URL.createObjectURL = (blob) => { blobs.push(blob); return 'blob:wm-test'; };\n"
        "  URL.revokeObjectURL = () => {};\n"
        "} else {\n"
        "  globalThis.URL = { createObjectURL: (blob) => { blobs.push(blob); return 'blob:wm-test'; }, revokeObjectURL: () => {} };\n"
        "}\n"
        "import { downloadExport } from './view-devices.js';\n"
        "await downloadExport('dev_x');\n"
        "let blobText = null;\n"
        "if (blobs.length && blobs[0] && typeof blobs[0].text === 'function') blobText = await blobs[0].text();\n"
        "globalThis.__blobText = blobText;\n"
    )
    # Expose blob text through JSON instead of a global.
    body = body.replace(
        "globalThis.__blobText = blobText;\n",
        "globalThis.__blobText = blobText;\n",
    )
    program = _program(body, clipboard="reject").replace(
        "  clicks: typeof clicks === 'undefined' ? [] : clicks,\n",
        "  clicks: typeof clicks === 'undefined' ? [] : clicks,\n"
        "  blobText: typeof __blobText === 'undefined' ? null : __blobText,\n",
    )
    out = run_esm(program, shim=EVENT_DOM_SHIM)
    assert out["unhandled"] == [], out["unhandled"]
    assert out["clicks"], out
    assert out["clicks"][0]["download"] == "dev_x.json", out["clicks"]
    assert out["clicks"][0]["href"] == "blob:wm-test", out["clicks"]
    assert out["blobText"] is not None and json.loads(out["blobText"]) == _EXPORT_PAYLOAD, out["blobText"]
