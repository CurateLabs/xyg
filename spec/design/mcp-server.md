# Local MCP server for desktop chat apps (`xyg mcp`)

Status: first increment (2026-12-14), issue #1125. Public guide:
`docs/integrations/desktop-chat-apps.md`. Companion contract:
[static-vs-live.md](static-vs-live.md) (the view is a static page; §4 there
covers sandboxed frames).

## 0. Scope

`xyg mcp` is a stdio [Model Context Protocol](https://modelcontextprotocol.io)
server shipped inside the Python package behind the optional `mcp` extra. A
desktop chat app launches it as a local subprocess. Its tools read a data file
on the user's machine (or a small inline table), compile it with the Rust core,
and return:

1. an **MCP Apps** UI (`ui://xyg/chart`) that renders the interactive chart
   inline in the conversation;
2. a preview image (native `to_png()`, no browser) for hosts that show only
   text and images;
3. the path of a saved standalone `to_html()` file holding the full chart.

XYG hosts nothing, and files are read and compiled on the user's machine. The
tool result is not private to the machine: its summary text (file name, row
count, column names, saved path), chart payload, and preview image go to the
chat app, which may send them to its model provider. The folder policy in §5
limits which files a prompt can reach. Out of scope for this increment: the streamable HTTP
transport, a `.mcpb` bundle, widget state, app-registered tools, and the spike
screenshots (the human runs §9).

## 1. Protocol contract implemented

Sources, read 2026-12-14:

- MCP Apps extension specification, version `2026-01-26`:
  [ext-apps `specification/2026-01-26/apps.mdx`](https://github.com/modelcontextprotocol/ext-apps/blob/main/specification/2026-01-26/apps.mdx)
  and [SEP-1865](https://modelcontextprotocol.io/seps/1865-mcp-apps-interactive-user-interfaces-for-mcp).
- ext-apps reference types and View SDK:
  [`src/spec.types.ts`](https://github.com/modelcontextprotocol/ext-apps/blob/main/src/spec.types.ts)
  (`LATEST_PROTOCOL_VERSION = "2026-01-26"`, `McpUiInitializeRequest`,
  `McpUiResourceCsp`, `McpUiToolMeta`) and
  [`src/app.ts`](https://github.com/modelcontextprotocol/ext-apps/blob/main/src/app.ts)
  (handshake and `size-changed` behavior).
- Official Python SDK `mcp` 2.3.0, `mcp.server.apps`
  ([docs](https://py.sdk.modelcontextprotocol.io/advanced/apps/)):
  `Apps`, `APP_MIME_TYPE`, `EXTENSION_ID`, `client_supports_apps`.
- Claude: [Get started with MCP Apps](https://claude.com/docs/connectors/building/mcp-apps/getting-started)
  and [Troubleshoot MCP Apps](https://claude.com/docs/connectors/building/mcp-apps/troubleshooting).
- ChatGPT: [MCP Apps in ChatGPT](https://developers.openai.com/apps-sdk/mcp-apps-in-chatgpt),
  [Apps SDK reference](https://developers.openai.com/apps-sdk/reference), and
  the [Apps SDK changelog](https://developers.openai.com/apps-sdk/changelog)
  ("MCP Apps compatibility", February 2026).

| Element | Value XYG uses | Source |
| --- | --- | --- |
| Extension id | `io.modelcontextprotocol/ui`, advertised by the server under `capabilities.extensions` | ext-apps spec; SDK `EXTENSION_ID` |
| Client support check | client advertised the extension with `mimeTypes` containing `text/html;profile=mcp-app` (`client_supports_apps`) | ext-apps spec "Capability negotiation" |
| UI resource | `ui://xyg/chart`, `mimeType: "text/html;profile=mcp-app"`, `text` = one HTML5 document; listed in `resources/list` | ext-apps spec "Resource" |
| Resource `_meta.ui` | `{"prefersBorder": true}`; no `csp` (the view makes no network request), no `domain` (unavailable to local stdio servers in Claude) | ext-apps `McpUiResourceMeta`; Claude troubleshooting "ui.domain" |
| Tool linkage | `_meta.ui.resourceUri = "ui://xyg/chart"` on `chart_file` and `chart_spec`; no deprecated flat `_meta["ui/resourceUri"]` key and no `openai/outputTemplate` alias (both on one tool broke ChatGPT hydration; OpenAI recommends the standard key) | ext-apps `McpUiToolMeta`; OpenAI "MCP Apps in ChatGPT" |
| App-only tool | `xyg_view_chunk` with `_meta.ui = {"visibility": ["app"]}` and no `resourceUri` (it renders nothing) | ext-apps `McpUiToolMeta.visibility` |
| View handshake | View sends `ui/initialize` `{protocolVersion: "2026-01-26", appInfo: {name: "xyg", version}, appCapabilities: {}}`, then `ui/notifications/initialized`; sends nothing else before the response | ext-apps spec "Lifecycle"; `app.ts` |
| Data delivery | host → view `ui/notifications/tool-result` whose `params` is the `CallToolResult`; the view reads `params._meta["xyg/view"]`, else `params.structuredContent.xyg` | ext-apps spec ("`_meta` … not intended for model context") |
| Chunk fetch | view → host `tools/call` `{name: "xyg_view_chunk", arguments: {chart_id, index}}` | ext-apps spec "View → Host requests" |
| Sizing | view → host `ui/notifications/size-changed` `{width, height}` after render and on resize | ext-apps spec; `app.ts` `setupSizeChangedNotifications` |
| Other host messages | answers `ping` and `ui/resource-teardown` with `{}` (teardown destroys the chart), shows `ui/notifications/tool-cancelled`, returns JSON-RPC `-32601` for unknown requests | ext-apps spec |
| ChatGPT globals | if `window.openai.toolResponseMetadata` / `toolOutput` exist (or `openai:set_globals` fires), render from them as from `_meta` / `structuredContent` | OpenAI reference (compatibility aliases) |

The server uses the SDK's `Apps` extension, so `resources/read` returns the
template with the MIME type above and tools carry the `_meta.ui` block the SDK
stamps. The stdio test uses the handshake-era `initialize` exchange
(`mode="legacy"`); in-process tests use the SDK's direct dispatch.

## 2. Verified vs. assumed

Verified on Linux (2026-12-14):

- The stdio server starts from `python -m xyg._cli mcp` and from the built
  wheel through `uvx --from "xyg[mcp] @ file://…whl" xyg mcp`, completes the
  legacy `initialize` handshake, lists tools, calls `chart_file`, and serves
  `ui://xyg/chart` (`tests/test_mcp_stdio.py`).
- A mock host implementing the host half of the ext-apps postMessage protocol
  renders the template in `<iframe sandbox="allow-scripts" srcdoc>` from a real
  server result, inline and through chunked `tools/call` delivery
  (`tests/test_mcp_view_browser.py`). With a host CSP that allows
  `'wasm-unsafe-eval'` and `worker-src blob:` the axes show Rust/WASM ticks
  (`data-xy-tick-state="rust-wasm"`).
- Under the ext-apps **default host CSP** (`script-src 'self' 'unsafe-inline'`,
  no `wasm-unsafe-eval`, no `worker-src`) the chart still paints through
  WebGL2, and the axes fail closed (`failed-closed`, `xy:wasm_ticks_error`).

Not verified (no desktop app runs on this VM):

- Whether Claude Desktop and ChatGPT Desktop render the UI from a **local**
  stdio server. Claude documents local `npx … --stdio` example servers in
  `claude_desktop_config.json` rendering inline; one public report
  ([ext-apps#671](https://github.com/modelcontextprotocol/ext-apps/issues/671))
  describes Claude Desktop on Windows (server behind an `mcp-remote` proxy)
  fetching a UI resource without rendering it. For ChatGPT, OpenAI's MCP Apps docs cover remote HTTPS servers; Codex
  Desktop servers are configured in `~/.codex/config.toml`; the issue cites
  openai/codex#38162 (tools from local servers missing in Chat sessions).
- **The hosts' iframe CSP.** The ext-apps spec's default omits
  `'wasm-unsafe-eval'` and any `worker-src`, and `McpUiResourceCsp` can only
  add origins, not `'wasm-unsafe-eval'`. If a host applies that default, XYG
  charts paint without axis tick labels and density charts keep their
  overview. This is the most likely gap; §9 asks for it explicitly.
- Whether each host forwards the tool result `_meta` to the view (the spec's
  `CallToolResult` params imply it; OpenAI documents only `structuredContent`).
  The view falls back to the `structuredContent.xyg` handle plus chunk fetch.
- Whether `tools/call` from the view reaches a local stdio server's app-only
  tool in each host (needed only for payloads over the inline budget).
- Whether Claude's ~150,000-character threshold (below) counts `_meta`, and
  whether hosts cap `resources/read` size (the template is ~3.4 MB).

## 3. Payload strategy: cached template + per-call payload

| Option | Per call | Problem |
| --- | --- | --- |
| Full `to_html()` document per call (per-call `ui://` URI) | 3.41–3.76 MB of HTML | Tool `_meta.ui.resourceUri` is declared once per tool, so per-call URIs fall outside the contract; every call resends the 0.87 MB client and 2.5 MB inline WASM. |
| **Template once + payload per call (chosen)** | 4–110 KB inline | Needs a small postMessage bridge in the view. |

The template is the standalone document without data: the same offline CSP
(`_STANDALONE_CSP`), the standalone client (~0.87 MB), the inline Rust/WASM
worker (~2.54 MB), `xyDecodeB64`, and the bridge. It is 3,414,833 characters,
read once per host session (ext-apps lets hosts prefetch and cache UI
resources).

Each chart result carries the §29 payload from `Figure.build_payload()`: spec
metadata JSON (offsets, ranges, styles) plus one base64 string of the typed
buffers. Chart data never travels as JSON numbers. Slices are
`inline_budget − 1,024` characters rounded down to a multiple of 4 (118,976 by
default), so each base64 slice decodes independently into the shared buffer
exactly as `to_html()` chunks do, and every chunk-tool result also fits the
budget.

**Inline budget.** Claude writes a tool result larger than ~150,000 characters
to its code sandbox instead of passing it inline, and the app never hydrates
(Claude troubleshooting). `--inline-budget` defaults to 120,000 characters for
the whole result. Allocation:

- client advertised MCP Apps: view payload first, then the preview image if it
  still fits;
- otherwise: preview image first, then the view payload if it fits.

A view payload over budget stays in an in-process LRU (16 charts, 512 MB of
spec JSON plus base64; a single payload over 512 MB is refused with a "use
kind=density" error) and the result carries only a handle `{version, chartId,
byteLength, chunkCount, chunkTool}`. The view fetches pieces through
`xyg_view_chunk`: first the spec JSON in slices, then the base64 data, each
within the budget. It sends `tools/call` only after its `ui/initialize`
handshake has completed, including when ChatGPT globals hydrate earlier.
A preview image over budget is replaced by a native JPEG (quality 75) when that
fits, else omitted, and the text says so. The saved HTML always holds the full
chart.

Measured with `mcp` 2.3.0, release core, default themes, seed 7, Linux x86_64
(command in §8):

| Data | Result chars | Payload bytes | View delivery | Preview | Saved HTML |
| --- | --- | --- | --- | --- | --- |
| 500-point line | 42,143 | 4,000 | inline | PNG | 3,414,911 B |
| 10,000-point scatter | 108,825 | 80,000 | inline | omitted (budget) | 3,516,313 B |
| 1,000,000-point density | 92,031 | 264,320 | 4 pieces (1 spec, 3 data) | PNG | 3,762,740 B |

## 4. View behavior

The bridge (`python/xyg/mcp/_view.py`, plain ES2020 inlined after the client)
renders a result by decoding the payload and calling
`xy.renderStandalone(el, spec, buffer)`, exactly the static page path, so every
row of the static column in [static-vs-live.md §2](static-vs-live.md) applies:
pan/zoom, hover with f32-decoded values, legend toggles, box/lasso selection,
keyboard traversal, and, where the host CSP allows WebAssembly, Rust/WASM ticks
and inline density re-binning of the retained sample. There is no comm, so
`view` re-decimation, exact f64 picks, and Python callbacks are absent. Modebar
downloads depend on the host frame (#1124). The chart is `width="100%"`,
height 420 px by default (`chart_spec.height`, 200–1200). A repeated result
for the same `chartId` is ignored; a new one replaces the chart.

## 5. Packaging, configuration, and safety

- Extra: `xyg[mcp]` = `mcp>=2.3,<3`, the only `Provides-Extra` the artifact
  metadata policy allows (`scripts/artifact_metadata.py`); the dev group also
  carries it so CI runs the tests. Only `xyg/mcp/_server.py` imports the SDK
  at load (`tests/test_dependencies.py`); `import xyg` loads neither `mcp` nor
  `xyg.mcp` (`tests/test_mcp_optional.py`). Without the extra, `xyg mcp`
  exits 2 with `pip install "xyg[mcp]"` on stderr.
- Console script: `xyg = "xyg._cli:main"` (the first `[project.scripts]` entry;
  recorded as `installedCli` in the release inventory). `xyg.mcp` is not
  exported from `xyg`; its contract is this protocol, not a Python API.
- Options (no environment variables): `--root DIR` is **required**
  (repeatable) and must be absolute (`~` is expanded); there is no implicit
  home-directory or filesystem-root default, and a filesystem root (`/`, a
  drive) or a network/device path is refused. `--allow-hidden` (off),
  `--output-dir DIR` (default `~/.cache/xyg/mcp`), `--keep-html N` (default
  50), `--max-file-mb` (default 256), `--inline-budget` (default 120,000;
  4,096–64 MiB). stdout is the MCP stream; diagnostics go to stderr.
- Path policy (`_data.resolve_data_path`, `open_data_file`): before any file
  system call, the text is refused if it is a Windows network or device path
  (leading `\\` or `//`, UNC, `\\?\` and `\\.\` forms), a POSIX path starting
  with `//` (implementation-defined; refused with "use a single leading
  '/'"), or on Windows
  a drive-relative (`C:data.csv`) or root-relative (`\data.csv`) path, because
  resolving a UNC path on Windows contacts the host. Relative paths join the
  first root, and a lexical check on the normalized absolute text must place
  the path inside a root (as given or as resolved) before it is resolved. The
  path is then resolved without requiring it to exist (existing symlinks
  followed) and containment re-checked against the resolved roots, choosing
  the most specific (longest) root, so the server reveals nothing about paths
  outside the roots and a symlinked folder or file cannot lead out of them. A name
  below the root that starts with `.` (a hidden file or folder, such as
  `.ssh` or `.env.csv`) is refused unless `--allow-hidden`; a root may itself
  sit under a hidden folder. Then the suffix must be `.csv`, `.tsv`,
  `.parquet`, `.pq`, `.arrow`, `.feather`, or `.ipc`, the final component must
  be a regular file (`lstat`), and the size at most `--max-file-mb`. The file
  is opened once with `O_NOFOLLOW` and its `st_dev`/`st_ino`/size compared with
  the checked values; a swap between check and open is refused. (A rename of
  an intermediate directory between resolution and open is not detected.)
  Errors name the rule and never echo file contents: CSV and Arrow parser
  failures report only the line number and exception type, and a
  missing-column error lists at most 30 header names.
- Reading: only referenced columns are kept, streamed row by row. CSV/TSV use
  the standard library (UTF-8, header row). Each column is held as packed
  float64 (8 bytes per row) while every cell parses (`""`, `NA`, `NaN`,
  `null`, `None`, `-` are missing; infinities become NaN); at the first
  non-numeric cell it becomes Python strings (earlier numbers keep their value,
  formatted `%.15g`), and finally ISO datetimes or an object array of strings.
  Memory is therefore about 8 bytes per row per numeric column and roughly the
  cell text plus ~50 bytes per row per text column, bounded by
  `--max-file-mb` and 50,000,000 rows. Text columns never use fixed-width
  NumPy strings, which would size every cell to the longest. Parquet needs
  `pyarrow` (optional) and reads only the referenced columns after checking
  the row count; Arrow IPC files read the schema first, then only referenced
  columns (file format via the Feather reader, stream format batch by batch).
  `chart_spec` inline columns are capped at 20,000 values in total and reject
  booleans and numbers beyond float range; model-written JSON numbers are the
  protocol's only route for such data, so larger data goes by path. Memory
  exhaustion while building returns a clean error.
- Tool annotations: the chart tools write the saved HTML file, so they are
  `readOnlyHint: false`, `destructiveHint: false`, `idempotentHint: false`,
  `openWorldHint: false`; the chunk tool is read-only. Saved files go to
  `<output-dir>/charts/`. When the server creates that folder it writes a
  `.xyg-mcp-charts` marker; whenever the marker is present the server sets the
  folder to mode `0o700` on each save without following a symlink (`mkdir` modes are masked by the umask).
  A newly created output folder is requested with mode `0o700`, but an
  existing `--output-dir` keeps its permissions, so a custom `--output-dir`
  should itself be private. Saved files are named
  `xyg-<stem>-<kinds>-<id8>.html` with an ASCII-only stem (about 3.4 MB or more
  each). After each save the server deletes the oldest regular files of exactly
  that name pattern beyond `--keep-html`, and only inside a `charts/` folder
  that carries the marker; it never follows symlinks and never touches other
  files, including files of that shape elsewhere in `--output-dir`. A
  `charts/` folder that existed without the marker is never pruned and keeps
  its permissions; the tool result then says old charts are not deleted.

## 6. Tools

`chart_file` (UI-bound):

| Argument | Type | Notes |
| --- | --- | --- |
| `path` | string, required | data file, §5 policy |
| `kind` | `scatter` \| `line` \| `area` \| `bar` \| `histogram` \| `density`, required | |
| `x` | string, required | column; histogram values |
| `y` | string | required except histogram |
| `color` | string | column name if the file has it, else a CSS color (`#hex`, name, `rgb()/hsl()`); scatter maps numeric columns to a colormap and strings to categories; line/area split into at most 24 series, with missing values (NaN, NaT, empty) as one `(missing)` series |
| `title`, `x_label`, `y_label` | string ≤ 200 chars | axis labels default to the column names |
| `bins` | integer 1–1000 | histogram only |

`chart_spec` (UI-bound): `data` is exactly `{"path": …}` or
`{"columns": {name: [number|string|null, …]}}`; `marks` is 1–8 objects with
fields `type`, `x`, `y`, `color`, `name`, `bins` (same rules; unknown fields
are rejected); optional `title`, `x_label`, `y_label`, `height`. One kind maps
to its chart constructor (`scatter_chart`, `line_chart`, …); mixed kinds use
`xyg.chart`. Both tools go through `_charts.build_chart`, which uses only the
public composition API.

`xyg_view_chunk` (app-only): `chart_id` (≤ 64 chars), `index` (≥ 0). Returns
`structuredContent {chartId, index, count, part: "spec" | "data", text}`;
spec slices come first. An unknown or evicted id is an error ("run the chart
tool again").

Chart tool results: `content` = text summary (rows, columns, saved path, notes)
and optionally one image; `structuredContent` = `{chart_id, rows, kinds,
html_path, payload_bytes, inline_payload, xyg: <handle>}`; `_meta["xyg/view"]`
= the inline payload `{version: 2, chartId, spec, byteLength, chunks}` or the
handle. Errors are `isError: true` results with one actionable sentence.

## 7. Invariants

- No JSON numbers for chart data on the wire (§29): typed buffers travel as
  base64; JSON carries only spec metadata, as in `to_html()`.
- Canonical data stays CPU-side f64 in the server process; the view's buffers
  are the same rebuildable offset-f32 encoding as the static page (§27, §4/§16).
- Nothing is decimated silently (§28): the payload is `build_payload()`'s,
  whose tier decisions are already specified; an omitted preview image is
  stated in the result text.
- The view never fetches: `connect-src 'none'`, no `ui.csp` domains.

## 8. Tests and reproduction

```bash
uv sync --group dev   # includes mcp
uv run pytest tests/test_mcp_server.py tests/test_mcp_stdio.py tests/test_mcp_optional.py -q
XYG_CHROMIUM=/path/to/chrome uv run pytest tests/test_mcp_view_browser.py -q
uv run pytest tests/test_dependencies.py tests/test_verify_wheel.py -q
```

The MCP tests `importorskip("mcp.server.apps")`; the browser tests also need
Chromium and the packaged inline WASM (`npm run build:wasm`).
`tests/test_mcp_optional.py` runs with or without the extra. The §3 table
comes from charting CSVs of seeded `numpy.random.default_rng(7)` data through
an in-process `mcp.Client` and reporting `len(json.dumps(result))`.

## 9. Manual spike checklist (human, macOS or Windows)

Prerequisites: `uv` installed; a build containing #1125 (until it is released,
`uv run --directory /path/to/xyg --extra mcp xyg mcp` in place of
`uvx --from "xyg[mcp]" xyg mcp`); a folder `~/xyg-spike` with `points.csv`
(columns `x,y,group`, 500 rows) and `big.csv` (`x,y`, 1,000,000 rows).

Claude Desktop:

1. Settings → Developer → Edit Config; add the `xyg` entry from the public
   guide with `"--root", "<home>/xyg-spike"`; restart.
2. Help → Troubleshooting → Enable Developer Mode (for DevTools).
3. Ask: "Use chart_file to plot x vs y from points.csv as a scatter colored by
   group." Allow the tool and the app display.
4. Screenshot: the inline chart with axis tick labels; then pan/zoom and hover.
5. DevTools (Ctrl+Shift+I / Cmd+Option+I) → inner iframe → Console: record
   CSP violations, `xy:wasm_ticks_error`, and the `data-xy-tick-state` value
   on the chart root; copy the frame's effective CSP (Network/Elements).
6. Ask for a density chart of `big.csv`; screenshot. This exercises chunked
   delivery (`tools/call` from the view); note whether it renders.
7. Record whether the PNG preview also appears and whether the saved HTML path
   opens in a browser.

ChatGPT Desktop (unverified path):

1. Add the `[mcp_servers.xyg]` entry from the public guide to
   `~/.codex/config.toml`; restart ChatGPT Desktop.
2. Check whether the `xyg` tools appear in an ordinary chat and in a Codex
   session (openai/codex#38162).
3. Repeat Claude steps 3–7 wherever the tools appear; screenshot the result,
   or the text/image fallback if no UI renders.

Commit screenshots and a short report under
`spec/performance/mcp-desktop-spike-<date>/` and update §2.

## 10. Future work

- Streamable HTTP mode for self-hosting or tunnelling (ChatGPT web), with
  documentation; not operated by XYG.
- `.mcpb` bundle for one-click Claude Desktop install.
- If hosts keep the default CSP: a tick-only path that needs no WebAssembly
  (for example Rust-resolved initial ticks in the payload) so axes are labelled
  without `wasm-unsafe-eval`.
- A smaller tick-only WASM module (static-vs-live.md §3) to shrink the template.
