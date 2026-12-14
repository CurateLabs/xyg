"""The ``ui://xyg/chart`` view renders inside a sandboxed MCP Apps frame (#1125).

A mock host page plays the host half of the MCP Apps postMessage protocol
(ext-apps 2026-01-26): it answers ``ui/initialize``, waits for
``ui/notifications/initialized``, then sends ``tool-input`` and
``tool-result`` carrying a real server result. The view runs in
``<iframe sandbox="allow-scripts" srcdoc>`` (an opaque origin, like a desktop
host's inner frame). The host's CSP is injected into the view document:
the spec's default host policy (no ``wasm-unsafe-eval``, no workers) and the
same policy widened for WebAssembly and Blob workers.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import numpy as np
import pytest

pytest.importorskip("mcp.server.apps")

from mcp import Client  # noqa: E402
from mcp.client import advertise  # noqa: E402
from mcp.server.apps import APP_MIME_TYPE, EXTENSION_ID  # noqa: E402

from conftest import run_browser_probe  # noqa: E402
from xyg import export  # noqa: E402
from xyg.export import find_chromium  # noqa: E402
from xyg.mcp import ServerConfig, create_server  # noqa: E402
from xyg.mcp._view import CHUNK_TOOL, VIEW_META_KEY, VIEW_URI  # noqa: E402

_INLINE = Path(export.__file__).parent / "static" / "xyg-wasm-inline.js"
requires_inline_wasm = pytest.mark.skipif(
    not _INLINE.is_file(), reason="xyg-wasm-inline.js not packaged (run npm run build:wasm)"
)

# ext-apps spec "default host CSP" when a resource declares no ui.csp.
SPEC_DEFAULT_CSP = (
    "default-src 'none'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data:; media-src 'self' data:; connect-src 'none'"
)
WASM_HOST_CSP = (
    "default-src 'none'; script-src 'self' 'unsafe-inline' 'wasm-unsafe-eval'; "
    "style-src 'self' 'unsafe-inline'; img-src 'self' data:; media-src 'self' data:; "
    "connect-src 'none'; worker-src blob:"
)

# Installed before the client: records the standalone tick outcome.
_OBSERVER = """<script>
window.__xygTickEvents = [];
window.__xygStandaloneObserver = (event) => {
  if (event && (event.phase === "ticks_ready" || event.phase === "ticks_error")) {
    window.__xygTickEvents.push(event.phase);
  }
};
</script>"""

# Waits for the view to render and the tick resolver to settle (a pending
# resolver reads "failed-closed" until its first result is admitted).
_INNER_PROBE = """<script>
(async () => {
  const deadline = Date.now() + 7000;
  let mcp = null;
  while (Date.now() < deadline) {
    mcp = document.body.getAttribute("data-xyg-mcp-state");
    if (mcp === "error" || (mcp === "rendered" && window.__xygTickEvents.length)) break;
    await new Promise((resolve) => setTimeout(resolve, 50));
  }
  const state = document.querySelector("[data-xy-tick-state]")?.dataset.xyTickState ?? null;
  parent.postMessage({ xygProbe: {
    mcp, state, ticks: window.__xygTickEvents,
    canvas: !!document.querySelector("canvas"),
    status: document.getElementById("xyg-status").textContent,
  } }, "*");
})();
</script>
"""

_HOST = """<!doctype html><html><head><meta charset="utf-8"></head><body>
<script>
const template = __TEMPLATE__;
const toolResult = __RESULT__;
const chunks = __CHUNKS__;
const methods = [];
const sizes = [];
const frame = document.createElement("iframe");
frame.setAttribute("sandbox", "allow-scripts");
frame.style.width = "720px";
frame.style.height = "560px";
const send = (message) => frame.contentWindow.postMessage(message, "*");
window.addEventListener("message", (event) => {
  if (event.source !== frame.contentWindow) return;
  const message = event.data;
  if (message && message.xygProbe) {
    document.body.setAttribute("data-xyg-mcp-host", JSON.stringify({
      ...message.xygProbe, methods, sized: sizes.some((s) => s.height > 0),
    }));
    return;
  }
  if (!message || message.jsonrpc !== "2.0") return;
  methods.push(message.method || "response");
  const reply = (result) => send({ jsonrpc: "2.0", id: message.id, result });
  if (message.method === "ui/initialize") {
    // __INIT_DELAY__ ms: a slow host, so any early host request would show.
    setTimeout(() => reply({
      protocolVersion: "2026-01-26",
      hostInfo: { name: "xyg-mock-host", version: "0" },
      hostCapabilities: { serverTools: {} },
      hostContext: { theme: "light", displayMode: "inline" },
    }), __INIT_DELAY__);
  } else if (message.method === "ui/notifications/initialized") {
    send({ jsonrpc: "2.0", method: "ui/notifications/tool-input", params: { arguments: {} } });
    send({ jsonrpc: "2.0", method: "ui/notifications/tool-result", params: toolResult });
  } else if (message.method === "tools/call") {
    const args = message.params.arguments;
    reply(chunks[args.chart_id + ":" + args.index]);
  } else if (message.method === "ui/notifications/size-changed") {
    sizes.push(message.params);
  }
});
frame.srcdoc = template;
document.body.appendChild(frame);
</script></body></html>
"""


def _server_outputs(tmp_path: Path, *, inline_budget: int, points: int) -> tuple[str, dict, dict]:
    root = tmp_path / "data"
    root.mkdir(exist_ok=True)
    rng = np.random.default_rng(11)
    values = rng.normal(size=(points, 2))
    (root / "pts.csv").write_text(
        "x,y\n" + "".join(f"{a:.6f},{b:.6f}\n" for a, b in values), encoding="utf-8"
    )
    config = ServerConfig.from_options(
        roots=[root], output_dir=tmp_path / "out", inline_budget=inline_budget
    )

    async def go() -> tuple[str, Any, dict]:
        async with Client(
            create_server(config),
            extensions=[advertise(EXTENSION_ID, {"mimeTypes": [APP_MIME_TYPE]})],
        ) as client:
            template = (await client.read_resource(VIEW_URI)).contents[0].text
            result = await client.call_tool(
                "chart_file",
                {"path": "pts.csv", "kind": "scatter", "x": "x", "y": "y", "title": "MCP"},
            )
            record = result.meta[VIEW_META_KEY]
            chunks = {}
            for index in range(record.get("chunkCount", 0)):
                piece = await client.call_tool(
                    CHUNK_TOOL, {"chart_id": record["chartId"], "index": index}
                )
                chunks[f"{record['chartId']}:{index}"] = piece.model_dump(
                    by_alias=True, mode="json", exclude_none=True
                )
            return template, result, chunks

    template, result, chunks = asyncio.run(go())
    return template, result.model_dump(by_alias=True, mode="json", exclude_none=True), chunks


def _host_page(
    template: str,
    result: dict,
    chunks: dict,
    host_csp: str,
    *,
    openai_globals: bool = False,
    init_delay_ms: int = 0,
) -> str:
    csp_meta = f'<meta http-equiv="Content-Security-Policy" content="{host_csp}">'
    head = csp_meta + _OBSERVER
    if openai_globals:
        # ChatGPT-style globals hydrated before the bridge handshake completes.
        output = export._json_for_inline_script(result.get("structuredContent"))
        head += f"<script>window.openai = {{ toolOutput: {output} }};</script>"
    view = template.replace("<head>", "<head>" + head, 1).replace(
        "</body>", _INNER_PROBE + "</body>", 1
    )
    return (
        _HOST.replace("__INIT_DELAY__", str(int(init_delay_ms)))
        .replace("__TEMPLATE__", export._json_for_inline_script(view))
        .replace("__RESULT__", export._json_for_inline_script(result))
        .replace("__CHUNKS__", export._json_for_inline_script(chunks))
    )


def _probe(tmp_path: Path, page: str, name: str) -> dict:
    chromium = find_chromium()
    if chromium is None:
        pytest.skip("Chromium unavailable")
    return run_browser_probe(
        chromium, page, tmp_path / name, "data-xyg-mcp-host", label=f"MCP view {name}", hosted=True
    )


@requires_inline_wasm
def test_inline_payload_renders_with_rust_ticks_in_sandboxed_frame(tmp_path: Path) -> None:
    template, result, chunks = _server_outputs(tmp_path, inline_budget=120_000, points=500)
    assert "chunks" in result["_meta"][VIEW_META_KEY] and not chunks
    out = _probe(tmp_path, _host_page(template, result, chunks, WASM_HOST_CSP), "inline.html")
    assert out["mcp"] == "rendered", out
    assert out["state"] == "rust-wasm" and out["ticks"] == ["ticks_ready"], out
    assert out["canvas"] and out["sized"]
    assert out["methods"][:2] == ["ui/initialize", "ui/notifications/initialized"]
    assert "tools/call" not in out["methods"]


@requires_inline_wasm
def test_chunked_payload_streams_through_host_tool_calls(tmp_path: Path) -> None:
    template, result, chunks = _server_outputs(tmp_path, inline_budget=8_000, points=5_000)
    assert "chunks" not in result["_meta"][VIEW_META_KEY] and chunks
    out = _probe(tmp_path, _host_page(template, result, chunks, WASM_HOST_CSP), "chunked.html")
    assert out["mcp"] == "rendered", out
    assert out["state"] == "rust-wasm", out
    assert out["methods"].count("tools/call") == len(chunks)
    assert out["methods"].index("tools/call") > out["methods"].index("ui/notifications/initialized")


@requires_inline_wasm
def test_openai_globals_wait_for_the_handshake_before_fetching(tmp_path: Path) -> None:
    # The view sees a chunk handle in window.openai.toolOutput at load, while
    # the host answers ui/initialize late: no tools/call may precede it.
    template, result, chunks = _server_outputs(tmp_path, inline_budget=8_000, points=5_000)
    page = _host_page(
        template, result, chunks, WASM_HOST_CSP, openai_globals=True, init_delay_ms=600
    )
    out = _probe(tmp_path, page, "openai_globals.html")
    assert out["mcp"] == "rendered", out
    methods = out["methods"]
    assert methods[:2] == ["ui/initialize", "ui/notifications/initialized"], methods
    assert methods.count("tools/call") == len(chunks)


def test_default_host_csp_paints_the_chart_and_fails_ticks_closed(tmp_path: Path) -> None:
    # The ext-apps default policy has no 'wasm-unsafe-eval' and no worker-src:
    # the chart still paints; axis ticks fail closed (static-vs-live.md §4).
    template, result, chunks = _server_outputs(tmp_path, inline_budget=120_000, points=500)
    out = _probe(
        tmp_path, _host_page(template, result, chunks, SPEC_DEFAULT_CSP), "default_csp.html"
    )
    assert out["mcp"] == "rendered", out
    assert out["canvas"]
    assert out["state"] == "failed-closed" and out["ticks"] == ["ticks_error"], out
