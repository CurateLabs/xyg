"""The default comm-backed notebook widget paints Rust-owned axis ticks (#1123).

``FigureWidget`` without ``wasm_ticks`` names the kernel's checked inline
Rust/WASM artifact by digest. The browser asks for it once per page over the
widget comm, the kernel answers with the raw module as one binary buffer, and
the same classic Worker as a self-contained export resolves ticks that follow
pan/zoom. Hosted ``widget(wasm_ticks=...)`` keeps its module Worker route.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
from pathlib import Path

import numpy as np
import pytest

import xyg
from xyg import export
from xyg.export import find_chromium

pytest.importorskip("anywidget")

from xyg.widget import FigureWidget, _inline_wasm_artifact  # noqa: E402

_STATIC = Path(export.__file__).parent / "static"
requires_inline_wasm = pytest.mark.skipif(
    not (_STATIC / "xyg-wasm-inline.js").is_file(),
    reason="xyg-wasm-inline.js not packaged (run npm run build:wasm)",
)


def _line_widget(**kwargs) -> FigureWidget:
    x = np.arange(200.0)
    chart = xyg.line_chart(xyg.line(x, np.sin(x / 20.0) * 50.0), width=520, height=340)
    return FigureWidget(chart.figure(), **kwargs)


def _capture(widget: FigureWidget) -> list[tuple[dict, list]]:
    sent: list[tuple[dict, list]] = []
    widget.send = lambda msg, buffers=None: sent.append((msg, list(buffers or [])))  # type: ignore[method-assign]
    return sent


@requires_inline_wasm
def test_default_widget_names_inline_artifact_by_digest_only() -> None:
    artifact = _inline_wasm_artifact()
    assert artifact is not None
    digest, module, worker = artifact
    # The page cache key covers the module digest and the worker source, so
    # builds that share a module but not a worker never share an entry.
    module_digest = hashlib.sha256(module).hexdigest()
    assert (
        digest
        == hashlib.sha256(
            b"xyg-inline-wasm\0" + module_digest.encode() + b"\0" + worker.encode()
        ).hexdigest()
    )
    assert module[:4] == b"\0asm" and worker
    widget = _line_widget()
    try:
        assert widget._inline_wasm == digest
        # The module never rides synced widget state (saved notebooks stay small).
        assert "wasm_ticks" not in widget.spec
        assert len(json.dumps(widget.spec)) < 100_000
    finally:
        widget.close()


@requires_inline_wasm
def test_widget_serves_module_as_one_binary_buffer() -> None:
    digest, module, worker = _inline_wasm_artifact()  # type: ignore[misc]
    widget = _line_widget()
    try:
        sent = _capture(widget)
        widget._on_custom_msg(widget, {"type": "xyg_inline_wasm_request", "sha256": digest}, [])
        assert len(sent) == 1
        msg, buffers = sent[0]
        assert msg == {"type": "xyg_inline_wasm", "sha256": digest, "worker": worker}
        assert len(buffers) == 1 and bytes(buffers[0]) == module
        # A repeat request inside the re-serve window is dropped: a looping
        # client cannot make the kernel resend the module.
        sent.clear()
        widget._on_custom_msg(widget, {"type": "xyg_inline_wasm_request", "sha256": digest}, [])
        assert sent == []
        widget._inline_wasm_served_at -= 60.0
        widget._on_custom_msg(widget, {"type": "xyg_inline_wasm_request", "sha256": digest}, [])
        assert len(sent) == 1 and bytes(sent[0][1][0]) == module
        # A digest this kernel cannot serve gets an explicit empty reply.
        sent.clear()
        widget._on_custom_msg(widget, {"type": "xyg_inline_wasm_request", "sha256": "0" * 64}, [])
        assert sent == [({"type": "xyg_inline_wasm", "sha256": None}, [])]
    finally:
        widget.close()


@pytest.mark.parametrize(
    "artifact",
    [
        'globalThis.__xygInlineWasm={sha256:"%s",base64:"AAA=x",classicWorkerSource:"w"};\n'
        % ("0" * 64),
        'globalThis.__xygInlineWasm={sha256:"%s",base64:"AAAA",classicWorkerSource:"\\x"};\n'
        % ("0" * 64),
        'globalThis.__xygInlineWasm={sha256:"%s",base64:"AAAA",classicWorkerSource:"w"};\n'
        % ("0" * 64),
        "not an artifact",
    ],
    ids=["bad-base64", "bad-json", "digest-mismatch", "unrecognized"],
)
def test_corrupt_inline_artifact_leaves_widget_failing_closed(monkeypatch, artifact) -> None:
    import xyg.export as export_module

    monkeypatch.setattr(export_module, "_bundled_js", lambda which="standalone": artifact)
    _inline_wasm_artifact.cache_clear()
    try:
        assert _inline_wasm_artifact() is None
        widget = _line_widget()
        try:
            assert widget._inline_wasm == ""
            sent = _capture(widget)
            widget._on_custom_msg(
                widget, {"type": "xyg_inline_wasm_request", "sha256": "0" * 64}, []
            )
            assert sent == [({"type": "xyg_inline_wasm", "sha256": None}, [])]
        finally:
            widget.close()
    finally:
        _inline_wasm_artifact.cache_clear()


def test_hosted_widget_ticks_do_not_name_inline_artifact() -> None:
    widget = _line_widget(
        wasm_ticks={"worker_url": "/x/wasm-worker.js", "wasm": "/x/xyg-wasm.wasm"}
    )
    try:
        assert widget._inline_wasm == ""
        assert widget.spec["wasm_ticks"] == {
            "workerUrl": "/x/wasm-worker.js",
            "wasm": "/x/xyg-wasm.wasm",
        }
    finally:
        widget.close()


# Two widget models on one page, each importing its own copy of the client ESM
# (anywidget loads `_esm` once per model). The fake anywidget model routes
# `model.send` to the Python widget and Python `widget.send` back to the page.
_MOUNT = """async ([index, spec, bufs, digest]) => {
  const {render} = await import(`https://xyg.test/client.js?model=${index}`);
  const decode = (b) => new DataView(Uint8Array.from(atob(b), c => c.charCodeAt(0)).buffer);
  const listeners = new Set();
  window.deliver ??= [];
  window.deliver[index] = (msg, buffers) => { for (const cb of [...listeners]) cb(msg, buffers.map(decode)); };
  const el = document.createElement("div");
  el.style.cssText = "width:520px;height:340px";
  document.body.appendChild(el);
  window.roots ??= [];
  window.roots[index] = el;
  render({el, model: {
    get: (k) => k === "spec" ? spec : k === "buffers" ? bufs.map(decode) : k === "_inline_wasm" ? digest : undefined,
    on: (k, cb) => { if (k === "msg:custom") listeners.add(cb); },
    off: (k, cb) => listeners.delete(cb),
    send: (msg) => window.hostSend(index, msg),
  }});
}"""

_LABELS = """(index) => {
  const root = window.roots[index].querySelector("[data-xy-tick-state]");
  return {
    state: root?.dataset.xyTickState ?? null,
    labels: [...window.roots[index].querySelectorAll('[data-xy-label-kind="tick"]')]
      .map((node) => node.textContent.trim()).filter(Boolean),
  };
}"""


@requires_inline_wasm
def test_default_widget_paints_rust_ticks_that_follow_zoom(tmp_path) -> None:
    chromium = find_chromium()
    if chromium is None:
        pytest.skip("Chromium not available")
    playwright_api = pytest.importorskip("playwright.async_api")
    digest, module, _worker = _inline_wasm_artifact()  # type: ignore[misc]
    widgets = [_line_widget(), _line_widget()]
    for widget in widgets:
        assert widget._inline_wasm == digest
    requests: list[dict] = []
    replies: list[int] = []

    async def run() -> None:
        async with playwright_api.async_playwright() as playwright:
            browser = await playwright.chromium.launch(
                executable_path=chromium,
                args=[
                    "--no-sandbox",
                    "--use-gl=angle",
                    "--use-angle=swiftshader",
                    "--enable-unsafe-swiftshader",
                ],
            )
            try:
                page = await browser.new_page(viewport={"width": 1100, "height": 800})
                errors: list[str] = []
                page.on("pageerror", lambda error: errors.append(str(error)))
                external: list[str] = []

                async def serve(route):
                    url = route.request.url
                    if url.startswith("https://xyg.test/client.js"):
                        await route.fulfill(
                            body=(_STATIC / "index.js").read_text(encoding="utf-8"),
                            content_type="text/javascript",
                        )
                    elif url == "https://xyg.test/":
                        await route.fulfill(
                            body="<!doctype html><html><body></body></html>",
                            content_type="text/html",
                        )
                    else:
                        external.append(url)
                        await route.abort()

                await page.route("**/*", serve)
                await page.goto("https://xyg.test/")
                tasks: list[asyncio.Task] = []
                for index, widget in enumerate(widgets):

                    def send(msg, buffers=None, index=index):
                        if msg.get("type") == "xyg_inline_wasm":
                            replies.append(len(buffers or []))
                        encoded = [base64.b64encode(bytes(b)).decode() for b in buffers or []]
                        tasks.append(
                            asyncio.create_task(
                                page.evaluate(
                                    "([i, msg, bufs]) => window.deliver[i](msg, bufs)",
                                    [index, msg, encoded],
                                )
                            )
                        )

                    widget.send = send  # type: ignore[method-assign]

                def host_send(index, msg):
                    if isinstance(msg, dict) and msg.get("type") == "xyg_inline_wasm_request":
                        requests.append(msg)
                    widgets[index]._on_custom_msg(widgets[index], msg, [])

                await page.expose_function("hostSend", host_send)
                for index, widget in enumerate(widgets):
                    buffers = [base64.b64encode(bytes(b)).decode() for b in widget.buffers]
                    await page.evaluate(_MOUNT, [index, widget.spec, buffers, digest])
                await page.wait_for_function(
                    "() => window.roots?.length === 2 && window.roots.every((el) =>"
                    " el.querySelector('[data-xy-tick-state]')?.dataset.xyTickState === 'rust-wasm')",
                    timeout=20_000,
                )
                home = [await page.evaluate(_LABELS, index) for index in range(2)]
                for result in home:
                    assert result["state"] == "rust-wasm"
                    assert len(result["labels"]) >= 4, result
                # Zoom the first chart; Rust re-resolves its ticks for the new window.
                await page.evaluate(
                    "() => window.roots[0].querySelector('[data-xy-tick-state]').xy.applyState("
                    "{ranges: {x: [90, 100]}}, {animate: false})"
                )
                await page.wait_for_function(
                    "([before]) => { const now = [...window.roots[0].querySelectorAll("
                    "'[data-xy-label-kind=\"tick\"]')].map((n) => n.textContent.trim()).filter(Boolean);"
                    " return now.length >= 2 && JSON.stringify(now) !== before; }",
                    arg=[json.dumps(home[0]["labels"], separators=(",", ":"))],
                    timeout=20_000,
                )
                zoomed = await page.evaluate(_LABELS, 0)
                ranges = await page.evaluate(
                    "() => window.roots[0].querySelector('[data-xy-tick-state]').xy.state().ranges"
                )
                assert ranges["x"] == [90, 100], ranges
                assert zoomed["state"] == "rust-wasm"
                await page.screenshot(path=str(tmp_path / "widget-ticks.png"))
                await asyncio.gather(*tasks)
                assert not errors, errors
                assert not external, external
                assert zoomed["labels"] != home[0]["labels"]
            finally:
                await browser.close()

    try:
        asyncio.run(run())
    finally:
        for widget in widgets:
            widget.close()
    # One request per page, answered with one raw binary buffer, serves both
    # widget models (each imported its own copy of the client module).
    assert [msg["sha256"] for msg in requests] == [digest]
    assert replies == [1]


@requires_inline_wasm
def test_widget_without_live_kernel_reports_tick_error_then_recovers() -> None:
    """anywidget drops sends without a live comm; the view must not wait silently."""
    chromium = find_chromium()
    if chromium is None:
        pytest.skip("Chromium not available")
    playwright_api = pytest.importorskip("playwright.async_api")
    digest, module, worker = _inline_wasm_artifact()  # type: ignore[misc]
    widget = _line_widget()

    async def run() -> None:
        async with playwright_api.async_playwright() as playwright:
            browser = await playwright.chromium.launch(
                executable_path=chromium,
                args=[
                    "--no-sandbox",
                    "--use-gl=angle",
                    "--use-angle=swiftshader",
                    "--enable-unsafe-swiftshader",
                ],
            )
            try:
                page = await browser.new_page(viewport={"width": 800, "height": 500})
                errors: list[str] = []
                page.on("pageerror", lambda error: errors.append(str(error)))

                async def serve(route):
                    if route.request.url.startswith("https://xyg.test/client.js"):
                        await route.fulfill(
                            body=(_STATIC / "index.js").read_text(encoding="utf-8"),
                            content_type="text/javascript",
                        )
                    elif route.request.url == "https://xyg.test/":
                        await route.fulfill(
                            body="<!doctype html><body></body>", content_type="text/html"
                        )
                    else:
                        await route.abort()

                await page.route("**/*", serve)
                await page.goto("https://xyg.test/")
                buffers = [base64.b64encode(bytes(b)).decode() for b in widget.buffers]
                await page.evaluate(
                    """async ([spec, bufs, digest]) => {
                      const {render} = await import("https://xyg.test/client.js");
                      const decode = (b) => new DataView(Uint8Array.from(atob(b), c => c.charCodeAt(0)).buffer);
                      const listeners = new Set();
                      window.sent = []; window.tickErrors = [];
                      window.deliver = (msg, bufs) => { for (const cb of [...listeners]) cb(msg, bufs.map(decode)); };
                      const el = document.createElement("div");
                      el.style.cssText = "width:520px;height:340px";
                      document.body.appendChild(el);
                      el.addEventListener("xy:wasm_ticks_error", (e) => window.tickErrors.push(e.detail.code));
                      window.root = el;
                      render({el, model: {
                        get: (k) => k === "spec" ? spec : k === "buffers" ? bufs.map(decode) : k === "_inline_wasm" ? digest : undefined,
                        on: (k, cb) => { if (k === "msg:custom") listeners.add(cb); },
                        off: (k, cb) => listeners.delete(cb),
                        // No live comm: like ipywidgets, the send is silently dropped.
                        send: (msg) => { window.sent.push(msg.type); },
                      }});
                    }""",
                    [widget.spec, buffers, digest],
                )
                await page.wait_for_function("window.tickErrors.length > 0", timeout=25_000)
                state = await page.evaluate(
                    "[window.tickErrors, window.sent, "
                    "window.root.querySelector('[data-xy-tick-state]').dataset.xyTickState]"
                )
                assert state[0] == ["XYG_WASM_UNAVAILABLE"]
                # The first request plus one retry through the view's own model.
                assert state[1] == ["xyg_inline_wasm_request", "xyg_inline_wasm_request"]
                assert state[2] == "failed-closed"
                # A kernel that comes back and answers still attaches Rust ticks.
                await page.evaluate(
                    "([msg, bufs]) => window.deliver(msg, bufs)",
                    [
                        {"type": "xyg_inline_wasm", "sha256": digest, "worker": worker},
                        [base64.b64encode(module).decode()],
                    ],
                )
                await page.wait_for_function(
                    "window.root.querySelector('[data-xy-tick-state]').dataset.xyTickState"
                    " === 'rust-wasm'",
                    timeout=20_000,
                )
                assert not errors, errors
            finally:
                await browser.close()

    try:
        asyncio.run(run())
    finally:
        widget.close()
