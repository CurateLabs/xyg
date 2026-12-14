"""The MCP Apps view: one cached HTML template plus per-call chart payloads.

The template (``ui://xyg/chart``) carries the standalone client and the inline
Rust/WASM worker once per host session. Each chart tool result names its chart
with a small ``structuredContent`` record and, when it fits the inline budget,
carries the §29 payload (spec metadata + base64 typed buffers, no JSON
numbers for data) under ``_meta["xyg/view"]``. Larger payloads stay in an
in-process store and the view pulls them in base64 slices through the
app-only ``xyg_view_chunk`` tool. spec/design/mcp-server.md §3–§4.
"""

from __future__ import annotations

import base64
import json
import threading
import uuid
from collections import OrderedDict
from dataclasses import dataclass
from functools import cache
from typing import Any

from .. import export

VIEW_URI = "ui://xyg/chart"
VIEW_META_KEY = "xyg/view"
CHUNK_TOOL = "xyg_view_chunk"
PAYLOAD_VERSION = 2
# Room left in a chunk-tool result for its JSON framing and text line.
CHUNK_OVERHEAD = 1_024
# MCP Apps protocol version the view announces in ui/initialize
# (ext-apps LATEST_PROTOCOL_VERSION at the time of writing).
APPS_PROTOCOL_VERSION = "2026-01-26"


def chunk_chars_for(budget: int) -> int:
    """Largest chunk that keeps one chunk-tool result within ``budget``.

    A multiple of 4, so each slice of one unpadded-interior base64 string
    decodes on its own to an exact byte count (``xyDecodeB64`` in export.py).
    """
    return max(1_024, (budget - CHUNK_OVERHEAD) // 4 * 4)


@dataclass(frozen=True)
class ViewPayload:
    chart_id: str
    spec: dict[str, Any]
    spec_json: str
    data_b64: str
    byte_length: int
    chunk_chars: int

    def _slices(self, text: str) -> int:
        return -(-len(text) // self.chunk_chars)

    @property
    def spec_chunk_count(self) -> int:
        return max(1, self._slices(self.spec_json))

    @property
    def data_chunk_count(self) -> int:
        return self._slices(self.data_b64)

    @property
    def chunk_count(self) -> int:
        """Pieces served by the chunk tool: spec JSON slices, then data slices."""
        return self.spec_chunk_count + self.data_chunk_count

    def piece(self, index: int) -> tuple[str, str]:
        """``("spec" | "data", text)`` for chunk ``index``."""
        n = self.chunk_chars
        if index < self.spec_chunk_count:
            return "spec", self.spec_json[index * n : (index + 1) * n]
        i = index - self.spec_chunk_count
        return "data", self.data_b64[i * n : (i + 1) * n]

    @property
    def inline_chars(self) -> int:
        """Characters the inline `_meta` record adds to a tool result."""
        return len(self.spec_json) + len(self.data_b64) + 200

    def inline_record(self) -> dict[str, Any]:
        n = self.chunk_chars
        return {
            "version": PAYLOAD_VERSION,
            "chartId": self.chart_id,
            "spec": self.spec,
            "byteLength": self.byte_length,
            "chunks": [self.data_b64[i * n : (i + 1) * n] for i in range(self.data_chunk_count)],
        }

    def handle_record(self) -> dict[str, Any]:
        """What the view needs to fetch the payload through the chunk tool."""
        return {
            "version": PAYLOAD_VERSION,
            "chartId": self.chart_id,
            "byteLength": self.byte_length,
            "chunkCount": self.chunk_count,
            "chunkTool": CHUNK_TOOL,
        }


def encode_view(chart: Any, *, chunk_chars: int) -> ViewPayload:
    """Compile a composed chart to its standalone spec + typed-buffer blob."""
    spec, blob = chart.figure().build_payload()
    spec_json = json.dumps(spec, separators=(",", ":"), allow_nan=False)
    return ViewPayload(
        chart_id=uuid.uuid4().hex,
        spec=json.loads(spec_json),
        spec_json=spec_json,
        data_b64=base64.b64encode(bytes(blob)).decode("ascii"),
        byte_length=len(blob),
        chunk_chars=chunk_chars,
    )


class ViewStore:
    """Bounded LRU of recent view payloads for chunked delivery."""

    def __init__(self, max_charts: int, max_bytes: int) -> None:
        self._items: OrderedDict[str, ViewPayload] = OrderedDict()
        self._max_charts = max_charts
        self._max_bytes = max_bytes
        self._lock = threading.Lock()

    @staticmethod
    def _size(payload: ViewPayload) -> int:
        return len(payload.data_b64) + len(payload.spec_json)

    def fits(self, payload: ViewPayload) -> bool:
        return self._size(payload) <= self._max_bytes

    def put(self, payload: ViewPayload) -> None:
        """Retain ``payload``, evicting the oldest; refuses one over the byte cap."""
        if not self.fits(payload):
            raise ValueError("view payload exceeds the retention cap")
        with self._lock:
            self._items[payload.chart_id] = payload
            self._items.move_to_end(payload.chart_id)
            total = sum(self._size(p) for p in self._items.values())
            while len(self._items) > self._max_charts or total > self._max_bytes:
                _, dropped = self._items.popitem(last=False)
                total -= self._size(dropped)

    def get(self, chart_id: str) -> ViewPayload | None:
        with self._lock:
            payload = self._items.get(chart_id)
            if payload is not None:
                self._items.move_to_end(chart_id)
            return payload


# The view half of the MCP Apps postMessage protocol (ext-apps spec
# 2026-01-26): ui/initialize -> ui/notifications/initialized, then render from
# ui/notifications/tool-result. Plain ES2020 so it needs no build step; it is
# inlined after the client bundle, which defines `xy`.
_BRIDGE_JS = r"""
(function () {
  "use strict";
  var root = document.getElementById("chart");
  var status = document.getElementById("xyg-status");
  var parentWindow = window.parent;
  var nextId = 1;
  var pending = new Map();
  var view = null;
  var rendered = null;
  function say(text) { status.textContent = text; status.hidden = !text; reportSize(); }
  function post(message) { if (parentWindow && parentWindow !== window) parentWindow.postMessage(message, "*"); }
  function request(method, params) {
    var id = nextId++;
    post({ jsonrpc: "2.0", id: id, method: method, params: params });
    return new Promise(function (resolve, reject) { pending.set(id, { resolve: resolve, reject: reject }); });
  }
  function notify(method, params) {
    post(params === undefined ? { jsonrpc: "2.0", method: method } : { jsonrpc: "2.0", method: method, params: params });
  }
  var lastSize = "";
  var initialized = false;
  function reportSize() {
    // Nothing but ui/initialize goes to the host before the handshake ends.
    if (!initialized) return;
    var height = Math.ceil(document.documentElement.getBoundingClientRect().height);
    var width = Math.ceil(window.innerWidth);
    var key = width + "x" + height;
    if (key === lastSize) return;
    lastSize = key;
    notify("ui/notifications/size-changed", { width: width, height: height });
  }
  function payloadOf(result) {
    if (!result || typeof result !== "object") return null;
    var meta = result._meta && result._meta[__XYG_META_KEY__];
    if (meta && typeof meta === "object") return meta;
    var structured = result.structuredContent;
    if (structured && structured.xyg && typeof structured.xyg === "object") return structured.xyg;
    return null;
  }
  async function fetchChunks(record) {
    // tools/call is a host request: never before the ui/initialize handshake.
    await ready;
    var chunks = [];
    var specText = "";
    for (var index = 0; index < record.chunkCount; index++) {
      say("Loading chart data " + (index + 1) + "/" + record.chunkCount + "…");
      var result = await request("tools/call", { name: record.chunkTool, arguments: { chart_id: record.chartId, index: index } });
      if (result && result.isError) throw new Error(textOf(result) || "chunk request failed");
      var piece = result && result.structuredContent;
      if (!piece || piece.chartId !== record.chartId || piece.index !== index) throw new Error("unexpected chunk response");
      if (piece.part === "spec") specText += piece.text;
      else if (piece.part === "data") chunks.push(piece.text);
      else throw new Error("unexpected chunk part");
    }
    return { spec: JSON.parse(specText), chunks: chunks };
  }
  function textOf(result) {
    var content = (result && result.content) || [];
    for (var i = 0; i < content.length; i++) if (content[i] && content[i].type === "text") return content[i].text;
    return "";
  }
  async function render(result) {
    var record = payloadOf(result);
    if (!record) {
      say(result && result.isError ? (textOf(result) || "The chart tool reported an error.") : "No XYG chart in this result.");
      return;
    }
    if (record.version !== __XYG_VERSION__) { say("Unsupported XYG view payload version."); return; }
    if (rendered === record.chartId) return;
    rendered = record.chartId;
    try {
      var spec = record.spec;
      var chunks = record.chunks;
      if (!spec || !Array.isArray(chunks)) {
        var fetched = await fetchChunks(record);
        spec = fetched.spec;
        chunks = fetched.chunks;
      }
      var buffer = xyDecodeB64(chunks, record.byteLength);
      if (view && typeof view.destroy === "function") view.destroy();
      root.textContent = "";
      say("");
      view = xy.renderStandalone(root, spec, buffer);
      document.body.setAttribute("data-xyg-mcp-state", "rendered");
      requestAnimationFrame(reportSize);
    } catch (error) {
      rendered = null;
      document.body.setAttribute("data-xyg-mcp-state", "error");
      say("Could not show the chart: " + ((error && error.message) || error));
    }
  }
  window.addEventListener("message", function (event) {
    if (event.source !== parentWindow) return;
    var message = event.data;
    if (!message || message.jsonrpc !== "2.0") return;
    if (message.method === undefined && message.id !== undefined) {
      var waiter = pending.get(message.id);
      if (!waiter) return;
      pending.delete(message.id);
      if (message.error) waiter.reject(new Error(message.error.message || "host error"));
      else waiter.resolve(message.result);
      return;
    }
    if (message.method === "ui/notifications/tool-result") { render(message.params); return; }
    if (message.method === "ui/notifications/tool-cancelled") { say("The chart request was cancelled."); return; }
    if (message.id === undefined) return;
    if (message.method === "ui/resource-teardown") {
      if (view && typeof view.destroy === "function") view.destroy();
      view = null;
      post({ jsonrpc: "2.0", id: message.id, result: {} });
    } else if (message.method === "ping") {
      post({ jsonrpc: "2.0", id: message.id, result: {} });
    } else {
      post({ jsonrpc: "2.0", id: message.id, error: { code: -32601, message: "Method not found" } });
    }
  });
  if (typeof ResizeObserver === "function") new ResizeObserver(reportSize).observe(document.documentElement);
  // ChatGPT's window.openai globals mirror the MCP Apps tool result; use them
  // when present so a host that hydrates globals before the bridge still renders.
  function fromOpenAiGlobals() {
    var globals = window.openai;
    if (!globals) return;
    if (globals.toolResponseMetadata || globals.toolOutput) {
      render({ _meta: globals.toolResponseMetadata || undefined, structuredContent: globals.toolOutput || undefined });
    }
  }
  window.addEventListener("openai:set_globals", fromOpenAiGlobals);
  say("Waiting for the chart…");
  var ready = request("ui/initialize", {
    protocolVersion: __XYG_PROTOCOL__,
    appInfo: { name: "xyg", version: __XYG_APP_VERSION__ },
    appCapabilities: {},
  }).then(function () {
    notify("ui/notifications/initialized");
    initialized = true;
    reportSize();
  });
  ready.catch(function (error) {
    say("Host refused the view: " + ((error && error.message) || error));
  });
  fromOpenAiGlobals();
})();
"""


def _app_version() -> str:
    try:
        from importlib.metadata import version  # noqa: PLC0415

        return version("xyg")
    except Exception:  # noqa: BLE001  # metadata is cosmetic here
        return "0"


@cache
def template_html() -> str:
    """The ``ui://xyg/chart`` document: client + inline Rust/WASM worker + bridge.

    Uses the same offline CSP, client bundle, inline worker, and base64 decoder
    as ``to_html()``; only the payload arrives later, per tool call.
    """
    bridge = (
        _BRIDGE_JS.replace("__XYG_META_KEY__", json.dumps(VIEW_META_KEY))
        .replace("__XYG_VERSION__", str(PAYLOAD_VERSION))
        .replace("__XYG_PROTOCOL__", json.dumps(APPS_PROTOCOL_VERSION))
        .replace("__XYG_APP_VERSION__", json.dumps(_app_version()))
    )
    return "".join(
        [
            f"""<!doctype html>
<html>
<head><meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="{export._STANDALONE_CSP}">
<meta name="color-scheme" content="light">
<title>XYG chart</title>
<style>
html,body{{margin:0;width:100%;font-family:system-ui,sans-serif;background:#fff;}}
#chart{{width:100%;}}
#xyg-status{{padding:12px 16px;color:#555;font-size:13px;}}
</style>
</head>
<body>
<div id="xyg-status"></div>
<div id="chart"></div>
<script>""",
            export._inline_wasm_script(),
            export._javascript_for_inline_script(export._bundled_js("standalone")),
            "</script>\n<script>\n",
            export._DECODE_B64_JS,
            export._javascript_for_inline_script(bridge),
            "</script>\n</body>\n</html>\n",
        ]
    )
