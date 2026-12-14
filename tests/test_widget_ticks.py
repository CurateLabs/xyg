"""The default comm-backed notebook widget paints Rust-owned axis ticks (#1123).

``FigureWidget`` without ``wasm_ticks`` names the kernel's checked inline
Rust/WASM artifact by digest. The browser asks for it once per page over the
widget comm, the kernel answers with the gzip-compressed module as one binary
buffer (#1131), and
the same classic Worker as a self-contained export resolves ticks that follow
pan/zoom. Hosted ``widget(wasm_ticks=...)`` keeps its module Worker route.
"""

from __future__ import annotations

import asyncio
import base64
import gzip
import hashlib
import json
import time
from pathlib import Path

import numpy as np
import pytest

import xyg
from xyg import export
from xyg.export import find_chromium

pytest.importorskip("anywidget")

import xyg.widget as widget_module  # noqa: E402
from xyg.widget import FigureWidget, _inline_wasm_artifact  # noqa: E402

_STATIC = Path(export.__file__).parent / "static"
requires_inline_wasm = pytest.mark.skipif(
    not (_STATIC / "xyg-wasm-inline.js").is_file(),
    reason="xyg-wasm-inline.js not packaged (run npm run build:wasm)",
)


@pytest.fixture(autouse=True)
def _fresh_reserve_window():
    """Each test starts with no page served inside the kernel's window."""
    widget_module._inline_wasm_served.clear()
    yield
    widget_module._inline_wasm_served.clear()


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
    digest, worker = artifact.digest, artifact.worker
    module = gzip.decompress(artifact.gzip)
    # The page cache key covers the module digest and the worker source, so
    # builds that share a module but not a worker never share an entry.
    module_digest = hashlib.sha256(module).hexdigest()
    assert module_digest == artifact.module_sha256
    assert len(module) == artifact.module_bytes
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
def test_widget_serves_module_once_per_page_across_widgets() -> None:
    artifact = _inline_wasm_artifact()
    assert artifact is not None
    digest, module = artifact.digest, artifact.gzip
    first, second = _line_widget(), _line_widget()
    page = "a" * 32

    def ask(widget, **extra):
        sent = _capture(widget)
        widget._on_custom_msg(
            widget, {"type": "xyg_inline_wasm_request", "sha256": digest, **extra}, []
        )
        assert len(sent) == 1
        return sent[0]

    try:
        msg, buffers = ask(first, page=page)
        assert msg == {
            "type": "xyg_inline_wasm",
            "sha256": digest,
            "encoding": "gzip",
            "bytes": artifact.module_bytes,
            "module_sha256": artifact.module_sha256,
            "worker": artifact.worker,
        }
        # #1131: one buffer, the gzip bytes (~0.79 MB rather than ~1.9 MB).
        assert len(buffers) == 1 and bytes(buffers[0]) == module
        assert len(module) < artifact.module_bytes * 0.5
        # Another widget of the same page inside the window gets a module-less
        # throttled control reply: a busy kernel answering N queued requests
        # from one page sends the module once.
        msg, buffers = ask(second, page=page)
        assert buffers == [] and msg["throttled"] is True and msg["sha256"] == digest
        assert 0.001 <= msg["retry_after"] <= 10
        # A reload or another tab names a new page and is served at once.
        msg, buffers = ask(second, page="b" * 32)
        assert bytes(buffers[0]) == module
        # Requests without a usable page nonce share one kernel-wide key.
        assert len(ask(first, page="not-hex")[1]) == 1
        assert ask(second)[0]["throttled"] is True
        # Once the window passes, the page is served again.
        widget_module._inline_wasm_served[page] -= 60.0
        assert bytes(ask(second, page=page)[1][0]) == module
        # At most 8 distinct pages are served per window, kernel-wide.
        widget_module._inline_wasm_served.clear()
        for index in range(8):
            assert len(ask(first, page=f"{index:032x}")[1]) == 1
        # Age the oldest serve so the capped reply must name its remaining window.
        widget_module._inline_wasm_served[f"{0:032x}"] -= 4.0
        oldest = min(widget_module._inline_wasm_served.values())
        capped, buffers = ask(first, page="c" * 32)
        assert buffers == [] and capped["throttled"] is True
        remaining = widget_module._INLINE_WASM_RESERVE_SECONDS - (time.monotonic() - oldest)
        assert 0 < capped["retry_after"] <= 6.0 + 0.001
        assert abs(capped["retry_after"] - remaining) < 0.5
        assert "c" * 32 not in widget_module._inline_wasm_served
        # A failed module send is not recorded, so the page stays retryable.
        widget_module._inline_wasm_served.clear()

        def broken(msg, buffers=None):
            raise RuntimeError("comm closed")

        first.send = broken  # type: ignore[method-assign]
        with pytest.raises(RuntimeError):
            first._on_custom_msg(
                first, {"type": "xyg_inline_wasm_request", "sha256": digest, "page": page}, []
            )
        assert widget_module._inline_wasm_served == {}
        assert bytes(ask(first, page=page)[1][0]) == module
        # A digest this kernel cannot serve gets an explicit empty reply.
        assert ask(first, sha256="0" * 64) == ({"type": "xyg_inline_wasm", "sha256": None}, [])
    finally:
        first.close()
        second.close()


@requires_inline_wasm
def test_widget_parses_the_real_packaged_artifact() -> None:
    """Format drift between js/package-wasm.mjs and widget.py must fail loudly."""
    source = (_STATIC / "xyg-wasm-inline.js").read_text(encoding="utf-8")
    body = source.split("\n", 1)[1]
    assert widget_module._INLINE_WASM_ARTIFACT.match(body), "inline artifact header changed"
    artifact = _inline_wasm_artifact()
    assert artifact is not None, "packaged inline artifact failed widget verification"
    wasm = (_STATIC / "xyg-wasm.wasm").read_bytes()
    assert gzip.decompress(artifact.gzip) == wasm
    assert artifact.module_bytes == len(wasm)
    assert artifact.module_sha256 == hashlib.sha256(wasm).hexdigest()


def _header(digest: str, length: int, payload: str, worker: str = '"w"') -> str:
    return (
        f'globalThis.__xygInlineWasm={{sha256:"{digest}",bytes:{length},encoding:"gzip",'
        f"base64:{payload},classicWorkerSource:{worker}}};\n"
    )


_FAKE_MODULE = b"\0asm\x01\0\0\0fixture"
_FAKE_GZIP = '"' + base64.b64encode(gzip.compress(_FAKE_MODULE, mtime=0)).decode() + '"'
_FAKE_SHA = hashlib.sha256(_FAKE_MODULE).hexdigest()


@pytest.mark.parametrize(
    "artifact",
    [
        _header("0" * 64, 4, '"AAA=x"'),
        _header("0" * 64, 4, '"AAAA"', '"\\x"'),
        # Valid base64 that is not gzip.
        _header(_FAKE_SHA, len(_FAKE_MODULE), '"AAAA"'),
        # Correct gzip and digest, wrong declared length.
        _header(_FAKE_SHA, len(_FAKE_MODULE) + 1, _FAKE_GZIP),
        # Correct gzip and length, wrong digest.
        _header("0" * 64, len(_FAKE_MODULE), _FAKE_GZIP),
        # The pre-#1131 header (uncompressed base64, no bytes/encoding).
        f'globalThis.__xygInlineWasm={{sha256:"{_FAKE_SHA}",'
        f'base64:"{base64.b64encode(_FAKE_MODULE).decode()}",classicWorkerSource:"w"}};\n',
        "not an artifact",
    ],
    ids=[
        "bad-base64",
        "bad-json",
        "not-gzip",
        "length-mismatch",
        "digest-mismatch",
        "old-format",
        "unrecognized",
    ],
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
    digest = _inline_wasm_artifact().digest  # type: ignore[union-attr]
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


# Harness for wait/retry journeys: each mount is one widget model with its own
# copy of the client ESM. A "live" model routes sends to its Python widget
# (through an optional `intercept`); a "dead" one drops them, as anywidget does
# without a live comm.
_MOUNT_MODEL = """async ([index, spec, bufs, digest, live]) => {
  const {render} = await import(`https://xyg.test/client.js?model=${index}-${Math.random()}`);
  const decode = (b) => new DataView(Uint8Array.from(atob(b), c => c.charCodeAt(0)).buffer);
  const listeners = new Set();
  window.deliver ??= {}; window.sent ??= {}; window.tickErrors ??= {}; window.roots ??= {};
  window.cleanups ??= {}; window.listenerCount ??= {};
  window.sent[index] = []; window.tickErrors[index] = [];
  window.deliver[index] = (msg, bs) => { for (const cb of [...listeners]) cb(msg, bs.map(decode)); };
  window.listenerCount[index] = () => listeners.size;
  const el = document.createElement("div");
  el.style.cssText = "width:520px;height:340px";
  document.body.appendChild(el);
  el.addEventListener("xy:wasm_ticks_error", (e) => window.tickErrors[index].push(e.detail));
  window.roots[index] = el;
  window.cleanups[index] = render({el, model: {
    get: (k) => k === "spec" ? spec : k === "buffers" ? bufs.map(decode) : k === "_inline_wasm" ? digest : undefined,
    on: (k, cb) => { if (k === "msg:custom") listeners.add(cb); },
    off: (k, cb) => listeners.delete(cb),
    send: (msg) => { window.sent[index].push(msg.type); if (live) window.hostSend(index, msg); },
  }});
}"""

_STATE = "(i) => window.roots[i].querySelector('[data-xy-tick-state]')?.dataset.xyTickState"


class _Session:
    def __init__(self, page) -> None:
        self.page = page
        self.widgets: dict[int, FigureWidget] = {}
        self.served: list[dict] = []
        self.tasks: list[asyncio.Task] = []
        self.intercept = None

    async def mount(self, index: int, widget: FigureWidget, *, live: bool) -> None:
        self.widgets[index] = widget

        def send(msg, buffers=None, index=index):
            if msg.get("type") == "xyg_inline_wasm":
                self.served.append({**msg, "buffers": len(buffers or []), "to": index})
            encoded = [base64.b64encode(bytes(b)).decode() for b in buffers or []]
            self.tasks.append(
                asyncio.create_task(
                    self.page.evaluate(
                        "([i, msg, bufs]) => window.deliver[i](msg, bufs)", [index, msg, encoded]
                    )
                )
            )

        widget.send = send  # type: ignore[method-assign]
        buffers = [base64.b64encode(bytes(b)).decode() for b in widget.buffers]
        await self.page.evaluate(
            _MOUNT_MODEL, [index, widget.spec, buffers, widget._inline_wasm, live]
        )

    def forward(self, index: int, msg) -> None:
        self.widgets[index]._on_custom_msg(self.widgets[index], msg, [])

    def kinds(self) -> list[tuple[str, int]]:
        return [
            ("throttled" if msg.get("throttled") else "module", msg["buffers"])
            for msg in self.served
        ]


async def _browser_session(playwright_api, chromium, journey):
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
            page = await browser.new_page(viewport={"width": 1100, "height": 1400})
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
            session = _Session(page)

            def host_send(index, msg):
                if session.intercept is None or not session.intercept(index, msg):
                    session.forward(index, msg)

            await page.expose_function("hostSend", host_send)
            await page.goto("https://xyg.test/")
            await journey(session)
            await asyncio.gather(*session.tasks)
            assert not errors, errors
        finally:
            await browser.close()


def _journey(journey, *widgets: FigureWidget) -> None:
    chromium = find_chromium()
    if chromium is None:
        pytest.skip("Chromium not available")
    playwright_api = pytest.importorskip("playwright.async_api")
    try:
        asyncio.run(_browser_session(playwright_api, chromium, journey))
    finally:
        for widget in widgets:
            widget.close()


async def _deliver_artifact(session: _Session, index: int) -> None:
    artifact = _inline_wasm_artifact()
    assert artifact is not None
    await session.page.evaluate(
        "([i, msg, bufs]) => window.deliver[i](msg, bufs)",
        [
            index,
            {
                "type": "xyg_inline_wasm",
                "sha256": artifact.digest,
                "encoding": "gzip",
                "bytes": artifact.module_bytes,
                "module_sha256": artifact.module_sha256,
                "worker": artifact.worker,
            },
            [base64.b64encode(artifact.gzip).decode()],
        ],
    )


@requires_inline_wasm
def test_widget_without_live_kernel_reports_recoverable_wait_then_recovers() -> None:
    """anywidget drops sends without a live comm; the view must not wait silently."""
    widget = _line_widget()

    async def journey(session):
        page = session.page
        await session.mount(0, widget, live=False)
        await page.wait_for_function("window.tickErrors[0].length > 0", timeout=25_000)
        details, sent, state = await page.evaluate(
            "[window.tickErrors[0], window.sent[0], (" + _STATE + ")(0)]"
        )
        assert [d["code"] for d in details] == ["XYG_WASM_ARTIFACT_PENDING"]
        assert details[0]["diagnostics"]["recoverable"] is True
        # The first request plus one retry through the view's own model.
        assert sent == ["xyg_inline_wasm_request", "xyg_inline_wasm_request"]
        assert state == "failed-closed"
        # A kernel that comes back and answers still attaches Rust ticks.
        await _deliver_artifact(session, 0)
        await page.wait_for_function("(" + _STATE + ")(0) === 'rust-wasm'", timeout=20_000)

    _journey(journey, widget)


@requires_inline_wasm
def test_dead_model_request_cannot_suppress_live_model_retry() -> None:
    """A dead model's request is shared at first, but the live model re-asks itself."""
    dead, live = _line_widget(), _line_widget()

    async def journey(session):
        await session.mount(0, dead, live=False)
        await session.mount(1, live, live=True)
        # The live model shares the dead model's fresh request, then re-asks
        # through its own comm after its wait; both views attach.
        await session.page.wait_for_function(
            "[0, 1].every((i) => (" + _STATE + ")(i) === 'rust-wasm')", timeout=40_000
        )
        sent = await session.page.evaluate("window.sent")
        # The dead model may retry through itself (its wait ends first); that
        # never suppresses the live model, which sends exactly once and is served.
        assert sent["0"] in (["xyg_inline_wasm_request"], ["xyg_inline_wasm_request"] * 2)
        assert sent["1"] == ["xyg_inline_wasm_request"]
        assert session.kinds() == [("module", 1)]

    _journey(journey, dead, live)


@requires_inline_wasm
def test_busy_kernel_serves_module_once_to_many_live_models() -> None:
    """N queued requests from one page cost one module transfer, not N."""
    widgets = [_line_widget() for _ in range(4)]
    held: list[tuple[int, dict]] = []

    async def journey(session):
        page = session.page
        session.intercept = lambda index, msg: held.append((index, msg)) is None
        # Every model asks: the first at mount, the rest after their wait,
        # while the "busy" kernel has answered nothing.
        for index, widget in enumerate(widgets):
            await session.mount(index, widget, live=True)
        await page.wait_for_function(
            "[0, 1, 2, 3].every((i) => window.sent[i].length >= 1)", timeout=25_000
        )
        session.intercept = None
        # The kernel catches up and answers every queued request in order.
        for index, msg in held:
            session.forward(index, msg)
        await page.wait_for_function(
            "[0, 1, 2, 3].every((i) => (" + _STATE + ")(i) === 'rust-wasm')", timeout=20_000
        )
        kinds = session.kinds()
        assert kinds[0] == ("module", 1)
        assert kinds.count(("module", 1)) == 1
        assert len(kinds) == len(held) >= 4

    _journey(journey, *widgets)


@requires_inline_wasm
def test_throttled_page_asks_again_after_retry_after() -> None:
    """A page the kernel served moments ago is told when to ask again, then served."""
    widget = _line_widget()

    def intercept(index, msg):
        # Deterministic window: this page was served 9.5 s ago.
        if msg.get("type") == "xyg_inline_wasm_request" and not widget_module._inline_wasm_served:
            widget_module._inline_wasm_served[msg["page"]] = time.monotonic() - 9.5
        return False

    async def journey(session):
        session.intercept = intercept
        await session.mount(0, widget, live=True)
        await session.page.wait_for_function("(" + _STATE + ")(0) === 'rust-wasm'", timeout=10_000)
        assert await session.page.evaluate("window.tickErrors[0]") == []
        assert session.kinds() == [("throttled", 0), ("module", 1)]
        assert 0.001 <= session.served[0]["retry_after"] <= 0.6

    _journey(journey, widget)


@requires_inline_wasm
def test_reload_is_served_again_without_waiting() -> None:
    """A reloaded page names a new page nonce, so the kernel serves it at once."""
    widget = _line_widget()

    async def journey(session):
        page = session.page
        await session.mount(0, widget, live=True)
        await page.wait_for_function("(" + _STATE + ")(0) === 'rust-wasm'", timeout=20_000)
        await page.goto("https://xyg.test/")
        await session.mount(0, widget, live=True)
        await page.wait_for_function("(" + _STATE + ")(0) === 'rust-wasm'", timeout=10_000)
        assert await page.evaluate("window.tickErrors[0]") == []
        assert session.kinds() == [("module", 1), ("module", 1)]

    _journey(journey, widget)


@requires_inline_wasm
def test_destroying_a_waiting_view_drops_its_timer_and_listener() -> None:
    widget = _line_widget()

    async def journey(session):
        page = session.page
        await session.mount(0, widget, live=False)
        assert await page.evaluate("window.listenerCount[0]()") >= 1
        await page.evaluate("window.cleanups[0]()")
        # The model's last view is gone: its reply listener is removed ...
        assert await page.evaluate("window.listenerCount[0]()") == 0
        # ... and no wait timer fires: no pending error, no retry.
        await page.wait_for_timeout(16_500)
        assert await page.evaluate("[window.sent[0].length, window.tickErrors[0]]") == [1, []]
        # A late reply has nobody to attach to.
        await _deliver_artifact(session, 0)
        await page.wait_for_timeout(500)
        assert await page.evaluate("(" + _STATE + ")(0) ?? null") != "rust-wasm"

    _journey(journey, widget)


@requires_inline_wasm
def test_garbled_retry_after_is_clamped_and_resends_are_not_stacked() -> None:
    digest = _inline_wasm_artifact().digest  # type: ignore[union-attr]
    widget = _line_widget()

    async def journey(session):
        page = session.page
        await session.mount(0, widget, live=False)

        async def throttle(*values):
            for value in values:
                await page.evaluate(
                    "([msg]) => window.deliver[0](msg, [])",
                    [
                        {
                            "type": "xyg_inline_wasm",
                            "sha256": digest,
                            "throttled": True,
                            "retry_after": value,
                        }
                    ],
                )

        async def requests():
            return await page.evaluate("window.sent[0].length")

        async def reaches(count):
            # Positive checks poll up to a bound instead of a fixed sleep.
            await page.wait_for_function(f"window.sent[0].length >= {count}", timeout=3_000)
            assert await requests() == count

        # Everything below finishes well inside the view's own 15 s wait, so
        # every extra request comes from a throttled re-send.
        assert await requests() == 1
        # Negative: clamped to 250 ms. Three replies leave one pending re-send.
        await throttle(-5, -5, -5)
        await reaches(2)
        await page.wait_for_timeout(600)
        assert await requests() == 2
        # Non-numeric (a string, or JSON null for NaN): the 1 s default.
        await throttle("x")
        await page.wait_for_timeout(300)
        assert await requests() == 2
        await reaches(3)
        await throttle(None)
        await page.wait_for_timeout(300)
        assert await requests() == 3
        await reaches(4)
        # Huge: clamped to the 15 s wait, and replaced by a later short one.
        await throttle(1e9)
        await page.wait_for_timeout(3_000)
        assert await requests() == 4
        await throttle(-5)
        await reaches(5)
        assert await page.evaluate("window.tickErrors[0]") == []

    _journey(journey, widget)
