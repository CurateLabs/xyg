"""Modebar exports reach the user in frames that withhold downloads (#1124).

The modebar menu saves through ``<a download>`` on a Blob URL. A sandboxed
iframe without ``allow-downloads`` (chat artifacts, application iframes, the
notebook ``display="html"`` frame before it granted the flag) drops that
download without telling the page. These browser tests pin the contract in
``spec/api/export.md`` §1.1:

- unframed pages keep the plain download, with no extra chrome;
- the cancelable ``xy:export`` event carries the bytes first, and
  ``preventDefault()`` suppresses the default delivery;
- inside ``<iframe sandbox="allow-scripts">`` every format either reaches a
  host handler or produces a visible save dialog, and no download happens;
- the dialog's status line reports only clipboard outcomes the browser
  confirmed.
"""

from __future__ import annotations

import html
import json
import os
from pathlib import Path

import numpy as np
import pytest

import xyg
from conftest import RENDER_CALLS
from xyg.export import find_chromium, notebook_iframe

FORMATS = ("png", "jpeg", "webp", "svg", "csv")
EXTENSIONS = {"png": "png", "jpeg": "jpg", "webp": "webp", "svg": "svg", "csv": "csv"}
MIMES = {
    "png": "image/png",
    "jpeg": "image/jpeg",
    "webp": "image/webp",
    "svg": "image/svg+xml;charset=utf-8",
    "csv": "text/csv;charset=utf-8",
}


def _magic(fmt: str, data: bytes) -> bool:
    if fmt == "png":
        return data.startswith(b"\x89PNG\r\n\x1a\n")
    if fmt == "jpeg":
        return data.startswith(b"\xff\xd8\xff")
    if fmt == "webp":
        return data[:4] == b"RIFF" and data[8:12] == b"WEBP"
    if fmt == "svg":
        return data.startswith(b"<svg") and b"foreignObject" in data
    return data.startswith(b"trace,name,kind,index,x,y")


def _chart(delivery: str | None = None) -> str:
    x = np.arange(40.0)
    chart = xyg.line_chart(
        xyg.line(x, np.sin(x / 5.0), name="signal"),
        xyg.export_config(list(FORMATS), filename="sales", delivery=delivery),
        title="Sales",
    )
    return chart.to_html()


def _inject(document: str, script: str) -> str:
    return document.replace("</head>", f"<script>{script}</script></head>", 1)


# Records every xy:export dispatch; `cancel` turns the recorder into a host
# save handler that takes the bytes and forwards them to the embedding page.
_RECORDER = """
window.__xyExports = [];
document.addEventListener("xy:export", (event) => {
  const d = event.detail;
  const entry = {format: d.format, filename: d.filename, mime: d.mime, size: d.size,
    blobSize: d.blob.size, delivery: d.delivery, cancelable: event.cancelable};
  window.__xyExports.push(entry);
  if (%(cancel)s) {
    event.preventDefault();
    d.blob.arrayBuffer().then((buffer) => {
      const bytes = Array.from(new Uint8Array(buffer));
      (window.parent || window).postMessage({xyHostSave: {...entry, bytes}}, "*");
    });
  }
});
"""

_HOST_PAGE = """<!doctype html><html><head><meta charset="utf-8"><script>
window.__hostSaves = [];
window.addEventListener("message", (event) => {
  if (event.data && event.data.xyHostSave) window.__hostSaves.push(event.data.xyHostSave);
});
</script></head><body style="margin:0">
<iframe id="chart" sandbox="%(sandbox)s" width="720" height="420" style="border:0"
 srcdoc="%(srcdoc)s"></iframe></body></html>"""


@pytest.fixture(scope="module")
def browser():
    chromium = os.environ.get("XYG_TEST_CHROMIUM") or find_chromium()
    if not chromium:
        if os.environ.get("XY_REQUIRE_BROWSER") == "1":
            pytest.fail("sandboxed download tests require a configured Chromium")
        pytest.skip("no Chromium available")
    sync_api = pytest.importorskip("playwright.sync_api")
    with sync_api.sync_playwright() as playwright:
        browser = playwright.chromium.launch(
            executable_path=chromium,
            args=[
                "--no-sandbox",
                "--use-gl=angle",
                "--use-angle=swiftshader",
                "--enable-unsafe-swiftshader",
            ],
        )
        try:
            yield browser
        finally:
            browser.close()


def _open(browser, path: Path):
    context = browser.new_context(accept_downloads=True, viewport={"width": 900, "height": 600})
    page = context.new_page()
    errors: list[str] = []
    console: list[str] = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.on("console", lambda message: console.append(message.text))
    downloads: list = []
    page.on("download", lambda download: downloads.append(download))
    page.goto(path.as_uri())
    return context, page, errors, console, downloads


def _chart_frame(page, framed: bool):
    trigger = "[data-xy-modebar-export-trigger]"
    if not framed:
        page.wait_for_selector(trigger, state="attached")
        return page
    for _ in range(300):
        for frame in page.frames:
            if frame != page.main_frame and frame.locator(trigger).count():
                return frame
        page.wait_for_timeout(50)
    raise AssertionError("no framed chart mounted its modebar")


def _click_export(target, fmt: str) -> None:
    target.locator('canvas[data-xy-slot="canvas"]').first.hover()
    target.locator("[data-xy-modebar-export-trigger]").click(force=True)
    target.locator(f'[data-xy-modebar-export-item="{fmt}"]').click(force=True)


def _framed_page(tmp_path: Path, document: str, *, sandbox: str) -> Path:
    path = tmp_path / "host.html"
    path.write_text(
        _HOST_PAGE % {"sandbox": sandbox, "srcdoc": html.escape(document, quote=True)},
        encoding="utf-8",
    )
    return path


def test_unframed_default_download_keeps_working(browser, tmp_path: Path) -> None:
    path = tmp_path / "chart.html"
    path.write_text(_inject(_chart(), _RECORDER % {"cancel": "false"}), encoding="utf-8")
    context, page, errors, _console, _downloads = _open(browser, path)
    try:
        target = _chart_frame(page, framed=False)
        for fmt in FORMATS:
            with page.expect_download() as info:
                _click_export(target, fmt)
            download = info.value
            assert download.suggested_filename == f"sales.{EXTENSIONS[fmt]}"
            assert download.failure() is None
            data = Path(download.path()).read_bytes()
            assert _magic(fmt, data), fmt
            event = page.evaluate("() => window.__xyExports.at(-1)")
            assert event == {
                "format": fmt,
                "filename": f"sales.{EXTENSIONS[fmt]}",
                "mime": MIMES[fmt],
                "size": len(data),
                "blobSize": len(data),
                "delivery": "auto",
                "cancelable": True,
            }
            # A top-level page can download; it gets no fallback chrome.
            assert page.locator("[data-xy-export-offer],[data-xy-export-dialog]").count() == 0
        assert errors == []
    finally:
        context.close()


def test_canceled_export_event_suppresses_the_default_download(browser, tmp_path: Path) -> None:
    path = tmp_path / "chart.html"
    path.write_text(_inject(_chart(), _RECORDER % {"cancel": "true"}), encoding="utf-8")
    context, page, errors, _console, downloads = _open(browser, path)
    try:
        target = _chart_frame(page, framed=False)
        for fmt in ("png", "csv"):
            _click_export(target, fmt)
            page.wait_for_function(
                f"() => window.__xyExports.length && "
                f"window.__xyExports.at(-1).format === {json.dumps(fmt)}"
            )
        page.wait_for_timeout(500)
        assert downloads == []
        assert page.locator("[data-xy-export-offer],[data-xy-export-dialog]").count() == 0
        assert errors == []
    finally:
        context.close()


def test_sandboxed_iframe_routes_every_format_to_a_host_handler(browser, tmp_path: Path) -> None:
    document = _inject(_chart(), _RECORDER % {"cancel": "true"})
    path = _framed_page(tmp_path, document, sandbox="allow-scripts")
    context, page, errors, _console, downloads = _open(browser, path)
    try:
        frame = _chart_frame(page, framed=True)
        for count, fmt in enumerate(FORMATS, start=1):
            _click_export(frame, fmt)
            page.wait_for_function(f"() => window.__hostSaves.length >= {count}")
            saved = page.evaluate("() => window.__hostSaves.at(-1)")
            assert saved["format"] == fmt
            assert saved["filename"] == f"sales.{EXTENSIONS[fmt]}"
            assert saved["mime"] == MIMES[fmt]
            assert _magic(fmt, bytes(saved["bytes"])), fmt
            assert frame.locator("[data-xy-export-offer],[data-xy-export-dialog]").count() == 0
        assert downloads == []
        assert errors == []
    finally:
        context.close()


def test_sandboxed_iframe_without_handler_shows_a_visible_save_fallback(
    browser, tmp_path: Path
) -> None:
    path = _framed_page(tmp_path, _chart(), sandbox="allow-scripts")
    context, page, errors, _console, downloads = _open(browser, path)
    try:
        frame = _chart_frame(page, framed=True)
        outcomes: dict[str, str | None] = {}
        for fmt in FORMATS:
            _click_export(frame, fmt)
            offer = frame.locator(f'[data-xy-export-offer="{fmt}"]')
            offer.wait_for(state="visible")
            # The notice never claims an outcome it cannot observe.
            assert "may block downloads" in offer.inner_text()
            offer.locator("[data-xy-export-offer-open]").click()
            dialog = frame.locator(f'[data-xy-export-dialog="{fmt}"]')
            dialog.wait_for(state="visible")
            assert dialog.get_attribute("role") == "dialog"
            ext = EXTENSIONS[fmt]
            assert f"Save sales.{ext}" in dialog.inner_text()
            if fmt != "csv":
                preview = dialog.locator("[data-xy-export-preview]")
                frame.wait_for_function(
                    "() => { const img = document.querySelector('[data-xy-export-preview]');"
                    " return img && img.complete && img.naturalWidth > 0; }"
                )
                src = preview.get_attribute("src") or ""
                assert src.startswith("data:image/"), src[:40]
            if fmt in ("csv", "svg"):
                frame.wait_for_function(
                    "() => (document.querySelector('[data-xy-export-text]') || {}).value"
                )
                text = dialog.locator("[data-xy-export-text]").input_value()
                assert _magic(fmt, text.encode()), fmt
                dialog.locator(f'[data-xy-export-copy="{fmt}"]').click()
                status = dialog.locator("[data-xy-export-status]")
                frame.wait_for_function(
                    "() => /copied|copy-failed/.test("
                    "document.querySelector('[data-xy-export-status]').dataset.xyExportStatus)"
                )
                outcome = status.get_attribute("data-xy-export-status")
                outcomes[fmt] = outcome
                if outcome == "copied":
                    assert f"Copied {fmt.upper()}" in status.inner_text()
                    context.grant_permissions(["clipboard-read", "clipboard-write"])
                    assert page.evaluate("() => navigator.clipboard.readText()") == text
                else:
                    assert "copy it manually" in status.inner_text()
            dialog.locator("[data-xy-export-close]").click()
            assert frame.locator("[data-xy-export-dialog]").count() == 0
        # Chromium dropped every anchor download in the sandbox.
        assert downloads == []
        assert set(outcomes) == {"svg", "csv"}
        assert errors == []
    finally:
        context.close()


def test_blocked_clipboard_is_reported_as_a_failure(browser, tmp_path: Path) -> None:
    blocker = (
        "Object.defineProperty(navigator, 'clipboard', {value: {"
        " writeText: () => Promise.reject(new Error('blocked')),"
        " write: () => Promise.reject(new Error('blocked'))}});"
        " document.execCommand = () => false;"
    )
    path = _framed_page(tmp_path, _inject(_chart("dialog"), blocker), sandbox="allow-scripts")
    context, page, errors, _console, downloads = _open(browser, path)
    try:
        frame = _chart_frame(page, framed=True)
        for fmt in ("svg", "csv", "png"):
            _click_export(frame, fmt)
            dialog = frame.locator(f'[data-xy-export-dialog="{fmt}"]')
            dialog.wait_for(state="visible")
            if fmt == "svg":
                frame.wait_for_function(
                    "() => (document.querySelector('[data-xy-export-text]') || {}).value"
                )
            dialog.locator(f'[data-xy-export-copy="{fmt}"]').click()
            status = dialog.locator('[data-xy-export-status="copy-failed"]')
            status.wait_for(state="attached")
            assert "Copied" not in status.inner_text()
            assert "blocked clipboard access" in status.inner_text()
            if fmt != "png":
                # The text is revealed and selected for a manual copy.
                text = dialog.locator("[data-xy-export-text]")
                assert text.is_visible()
                assert _magic(fmt, text.input_value().encode())
            dialog.locator("[data-xy-export-close]").click()
        assert downloads == []
        assert errors == []
    finally:
        context.close()


def test_dialog_delivery_skips_the_download_and_opens_the_dialog(browser, tmp_path: Path) -> None:
    path = tmp_path / "chart.html"
    path.write_text(_inject(_chart("dialog"), _RECORDER % {"cancel": "false"}), encoding="utf-8")
    context, page, errors, _console, downloads = _open(browser, path)
    try:
        target = _chart_frame(page, framed=False)
        _click_export(target, "png")
        page.locator('[data-xy-export-dialog="png"]').wait_for(state="visible")
        assert page.evaluate("() => window.__xyExports.at(-1).delivery") == "dialog"
        page.keyboard.press("Escape")
        assert page.locator("[data-xy-export-dialog]").count() == 0
        page.wait_for_timeout(300)
        assert downloads == []
        assert errors == []
    finally:
        context.close()


def test_download_delivery_adds_no_fallback_chrome_when_framed(browser, tmp_path: Path) -> None:
    document = _chart("download")
    path = _framed_page(tmp_path, document, sandbox="allow-scripts allow-downloads")
    context, page, errors, _console, _downloads = _open(browser, path)
    try:
        frame = _chart_frame(page, framed=True)
        with page.expect_download() as info:
            _click_export(frame, "csv")
        assert info.value.suggested_filename == "sales.csv"
        assert frame.locator("[data-xy-export-offer],[data-xy-export-dialog]").count() == 0
        assert errors == []
    finally:
        context.close()


def test_chart_exports_omit_the_fallback_chrome(browser, tmp_path: Path) -> None:
    document = _chart()
    call = next(call for call in RENDER_CALLS if call in document)
    document = document.replace(call, "window.__xygView = " + call, 1)
    path = _framed_page(tmp_path, document, sandbox="allow-scripts")
    context, page, errors, _console, _downloads = _open(browser, path)
    try:
        frame = _chart_frame(page, framed=True)
        _click_export(frame, "csv")
        frame.locator("[data-xy-export-offer]").wait_for(state="visible")
        frame.locator("[data-xy-export-offer-open]").click()
        frame.locator("[data-xy-export-dialog]").wait_for(state="visible")
        svg = frame.evaluate("() => window.__xygView._exportSvgMarkup()")
        assert "foreignObject" in svg
        # The chrome stylesheet names the selectors; no element may carry them.
        assert 'data-xy-export-dialog="' not in svg
        assert 'data-xy-export-offer="' not in svg
        assert errors == []
    finally:
        context.close()


def _capture_view(document: str) -> str:
    call = next(call for call in RENDER_CALLS if call in document)
    return document.replace(call, "window.__xygView = " + call, 1)


def test_notebook_frame_declares_downloads_and_shows_no_notice(browser, tmp_path: Path) -> None:
    # The real display="html" wrapper: allow-downloads plus the declaration.
    frame_html = notebook_iframe(_chart(), width=720, height=420)
    assert 'sandbox="allow-scripts allow-downloads"' in frame_html
    assert "xyg-frame-downloads" in frame_html
    path = tmp_path / "notebook.html"
    path.write_text(f"<!doctype html><html><body>{frame_html}</body></html>", encoding="utf-8")
    context, page, errors, _console, _downloads = _open(browser, path)
    try:
        frame = _chart_frame(page, framed=True)
        for fmt in ("png", "csv"):
            with page.expect_download() as info:
                _click_export(frame, fmt)
            assert info.value.suggested_filename == f"sales.{EXTENSIONS[fmt]}"
            assert info.value.failure() is None
            page.wait_for_timeout(200)
            assert frame.locator("[data-xy-export-offer],[data-xy-export-dialog]").count() == 0
        assert errors == []
    finally:
        context.close()


def test_declaration_only_vouches_for_a_direct_child_of_the_top_page(
    browser, tmp_path: Path
) -> None:
    # A notebook output nested in another frame (VS Code, Colab) cannot vouch
    # for its ancestors, so the notice stays.
    inner = notebook_iframe(_chart(), width=720, height=420)
    middle = f"<!doctype html><html><body>{inner}</body></html>"
    path = tmp_path / "nested.html"
    path.write_text(
        "<!doctype html><html><body><iframe width=760 height=460 "
        f'srcdoc="{html.escape(middle, quote=True)}"></iframe></body></html>',
        encoding="utf-8",
    )
    context, page, errors, _console, _downloads = _open(browser, path)
    try:
        frame = _chart_frame(page, framed=True)
        _click_export(frame, "csv")
        frame.locator('[data-xy-export-offer="csv"]').wait_for(state="visible")
        assert errors == []
    finally:
        context.close()


def test_notice_pauses_for_pointer_and_focus_and_closes_on_escape(browser, tmp_path: Path) -> None:
    path = _framed_page(tmp_path, _capture_view(_chart()), sandbox="allow-scripts")
    context, page, errors, _console, _downloads = _open(browser, path)
    try:
        frame = _chart_frame(page, framed=True)
        _click_export(frame, "csv")
        offer = frame.locator('[data-xy-export-offer="csv"]')
        offer.wait_for(state="visible")
        timer = "() => window.__xygView._exportOfferTimer !== null"
        assert frame.evaluate(timer)
        offer.hover()
        assert not frame.evaluate(timer), "hovering the notice must pause its timer"
        frame.locator('canvas[data-xy-slot="canvas"]').first.hover()
        assert frame.evaluate(timer), "leaving the notice must restart its timer"
        offer.locator("[data-xy-export-offer-open]").focus()
        assert not frame.evaluate(timer), "keyboard focus must pause the timer"
        page.keyboard.press("Escape")
        assert offer.count() == 0
        # Focus returns to the export trigger, not <body>.
        assert frame.evaluate(
            "() => document.activeElement.hasAttribute('data-xy-modebar-export-trigger')"
        )
        assert errors == []
    finally:
        context.close()


def test_preview_failures_are_reported_in_the_dialog(browser, tmp_path: Path) -> None:
    path = _framed_page(tmp_path, _capture_view(_chart()), sandbox="allow-scripts")
    context, page, errors, _console, _downloads = _open(browser, path)
    try:
        frame = _chart_frame(page, framed=True)
        frame.evaluate(
            "() => window.__xygView._openExportDialog('png',"
            " new Blob(['not a png'], {type: 'image/png'}), 'broken.png')"
        )
        frame.locator('[data-xy-export-status="preview-failed"]').wait_for(state="visible")
        frame.evaluate(
            "() => window.__xygView._openExportDialog('png',"
            " new Blob([new Uint8Array(33 * 1024 * 1024)], {type: 'image/png'}), 'huge.png')"
        )
        status = frame.locator('[data-xy-export-status="preview-too-large"]')
        status.wait_for(state="visible")
        assert "too large to preview" in status.inner_text()
        assert frame.locator("[data-xy-export-preview]").count() == 0
        assert errors == []
    finally:
        context.close()


def test_export_resolving_after_destroy_adds_nothing(browser, tmp_path: Path) -> None:
    path = _framed_page(
        tmp_path,
        _capture_view(_inject(_chart(), _RECORDER % {"cancel": "false"})),
        sandbox="allow-scripts",
    )
    context, page, errors, _console, downloads = _open(browser, path)
    try:
        frame = _chart_frame(page, framed=True)
        result = frame.evaluate(
            """async () => {
              const view = window.__xygView;
              const root = view.root;
              const pending = view._exportRaster("png");
              view.destroy();
              await pending;
              return {
                chrome: root.querySelectorAll("[data-xy-export-offer],[data-xy-export-dialog]").length,
                timer: view._exportOfferTimer || null,
                events: window.__xyExports.length,
                direct: view._deliverExport("csv", new Blob(["x"]), "late.csv"),
              };
            }"""
        )
        assert result == {"chrome": 0, "timer": None, "events": 0, "direct": "destroyed"}
        page.wait_for_timeout(300)
        assert downloads == []
        assert errors == []
    finally:
        context.close()


def test_dialog_note_promises_only_what_the_dialog_offers(browser, tmp_path: Path) -> None:
    path = _framed_page(tmp_path, _capture_view(_chart()), sandbox="allow-scripts")
    context, page, errors, _console, _downloads = _open(browser, path)
    try:
        frame = _chart_frame(page, framed=True)
        note = frame.locator("[data-xy-export-dialog-note]")

        def open_dialog(fmt: str, blob: str, name: str) -> None:
            frame.evaluate(
                f"() => window.__xygView._openExportDialog({json.dumps(fmt)}, {blob},"
                f" {json.dumps(name)})"
            )
            frame.locator(f'[data-xy-export-dialog="{fmt}"]').wait_for(state="visible")

        # Raster formats with no Copy button never promise one.
        for fmt in ("jpeg", "webp"):
            _click_export(frame, fmt)
            frame.locator("[data-xy-export-offer-open]").click()
            frame.locator(f'[data-xy-export-dialog="{fmt}"]').wait_for(state="visible")
            assert frame.locator("[data-xy-export-copy]").count() == 0
            assert "right-click or long-press the image" in note.inner_text()
            assert "copy" not in note.inner_text().lower()
            page.keyboard.press("Escape")
        # PNG gets a Copy button where ClipboardItem exists, and says so.
        _click_export(frame, "png")
        frame.locator("[data-xy-export-offer-open]").click()
        frame.locator('[data-xy-export-dialog="png"]').wait_for(state="visible")
        has_copy = frame.locator('[data-xy-export-copy="png"]').count() == 1
        assert ("copy it below" in note.inner_text()) == has_copy
        page.keyboard.press("Escape")
        # A skipped preview never points at an image that is not there.
        huge = "new Blob([new Uint8Array(33 * 1024 * 1024)], {type: 'image/jpeg'})"
        open_dialog("jpeg", huge, "huge.jpg")
        assert frame.locator("[data-xy-export-preview]").count() == 0
        assert "right-click" not in note.inner_text()
        # It points at menu formats the dialog can copy, never at the host.
        text = note.inner_text()
        assert "from the menu, or export from the host application" in text
        assert "SVG or CSV" in text
        assert "JPEG" not in text
        assert "viewer" not in text
        # A failed preview removes the image and rewrites the note.
        open_dialog("svg", "new Blob(['<svg'], {type: 'image/svg+xml'})", "broken.svg")
        frame.locator('[data-xy-export-status="preview-failed"]').wait_for(state="visible")
        assert frame.locator("[data-xy-export-preview]").count() == 0
        assert "right-click" not in note.inner_text()
        assert "copy it below" in note.inner_text()
        assert errors == []
    finally:
        context.close()


def test_unreadable_export_text_is_not_blamed_on_the_clipboard(browser, tmp_path: Path) -> None:
    path = _framed_page(tmp_path, _capture_view(_chart()), sandbox="allow-scripts")
    context, page, errors, _console, _downloads = _open(browser, path)
    try:
        frame = _chart_frame(page, framed=True)
        frame.evaluate(
            """() => {
              const blob = new Blob(["trace,name"], {type: "text/csv"});
              blob.text = () => Promise.reject(new Error("unreadable"));
              window.__xygView._openExportDialog("csv", blob, "broken.csv");
            }"""
        )
        dialog = frame.locator('[data-xy-export-dialog="csv"]')
        dialog.wait_for(state="visible")
        status = dialog.locator("[data-xy-export-status]")
        frame.locator('[data-xy-export-status="text-failed"]').wait_for(state="attached")
        dialog.locator('[data-xy-export-copy="csv"]').click()
        frame.wait_for_function(
            "() => document.querySelector('[data-xy-export-status]').dataset.xyExportStatus"
            " === 'text-failed' && /nothing was copied/.test("
            "document.querySelector('[data-xy-export-status]').textContent)"
        )
        assert "clipboard" not in status.inner_text()
        assert errors == []
    finally:
        context.close()
