# Static page vs live host capability contract

Status: current-state inventory (2026-12-14). Public companion:
`docs/guides/static-html-vs-live-hosts.md`. Open gaps: #1123 (offline ticks; static pages and the default widget fixed,
module size follow-up open), #1124 (downloads in sandboxed hosts), #1125 (local MCP server for desktop chat
apps).

## 1. Definitions

- **Static page**: the self-contained document from `to_html()`
  (`python/xyg/export.py`) and `FacetGrid.to_html()`
  (`python/xyg/_facets_grid.py`). It embeds the standalone client, the spec,
  base64 payload chunks, and the generated inline Rust/WASM classic worker
  (`xyg-wasm-inline.js`). The worker resolves axis ticks and re-bins the
  retained density sample. `to_html()` omits it only when hosted `wasm_ticks`
  are named and no trace is density; `FacetGrid.to_html()` always embeds it
  and has no `wasm_ticks` parameter. It mounts with `renderStandalone(el, spec, buf)` and no
  comm (`js/src/60_entries.ts`). Its CSP (`_STANDALONE_CSP`) allows inline
  script/style, `wasm-unsafe-eval`, `worker-src blob:`, `data:` images/fonts,
  and `connect-src 'none'`.
- **Live host**: any mount with a comm to the process owning canonical data:
  the anywidget notebook widget, application hosts routed through
  `python/xyg/channel.py` `handle_message`, and Node hosts
  (`packages/xy-node`). Message kinds: `view`, `density_view`, `legend_toggle`,
  `pick`, `click`, `view_change`, `select`, `select_polygon`, `select_clear`,
  `animation_start`, `animation_end`, plus the widget's chunked-frame
  generation (`chunked_frame` field) and append tail uploads.
- **Hosted static page**: a static page whose `wasm_ticks` names same-origin
  Worker/WASM URLs (`to_html(path, wasm_ticks=True)` sidecars or a URL
  mapping). It needs a static file server but no Python process.

In the client, the static/live split is `if (this.comm)`: without a comm, every
request that would go to the host is answered from the embedded CPU columns
or skipped.

## 2. Capability matrix

| Capability | Static page | Live host | Evidence |
| --- | --- | --- | --- |
| Pan/zoom/reset, view history, `applyState` | full | + `on_view_change`, `set_view` | `57_viewstate.ts`; view-state.md §5 |
| Decimated line zoom detail | shipped rows only | `view` re-decimates the window | `54_kernel.ts`; `channel.py` `view` |
| Axis ticks/labels | full: Rust/WASM ticks through the embedded inline worker, following pan/zoom (#1123); fail closed (`data-xy-tick-state="failed-closed"`, one `xy:wasm_ticks_error`) only when the artifact is missing, the host CSP lacks `wasm-unsafe-eval`, or the browser lacks `DecompressionStream` (`XYG_WASM_DECOMPRESSION_UNAVAILABLE`, #1131) | full: the comm-backed widget receives the same checked gzip-compressed module from its kernel once per page and runs the same inline worker (#1123); fails closed until the reply; a reply delayed past 15 s (a busy kernel, or no live kernel when saved widget state is reopened) reports one recoverable `xy:wasm_ticks_error` (`XYG_WASM_ARTIFACT_PENDING`) and ticks attach when the reply arrives. Served `widget(wasm_ticks=...)` keeps the module Worker route (`widget.py`) | `50_chartview.ts` `_axisTicks`; `60_entries.ts` `attachHostWasmTicks`, `widgetInlineSource`; `wasm_inline_worker.ts` tick lane; api/browser-wasm.md "Dynamic viewport ticks"; `tests/test_offline_ticks.py`; `tests/test_widget_ticks.py`; `scripts/widget_ticks_notebook_smoke.mjs` |
| Hover readout | f32-decoded embedded values; no density hover | `pick` gives exact f64 (`exact: true`), `on_hover` | `52_tooltip.ts`; api/interaction.md §7 |
| Click | DOM `xy:click` | `on_click` with exact row | `53_interaction.ts`; `channel.py` `click` |
| Legend toggle | trace + category rows; density category hides sample overlay only | masked density re-bin | api/interaction.md legend section |
| Box/lasso selection | embedded CPU columns, `xy:select`; none on density | canonical indices, `on_select(Selection)` | `53_interaction.ts`; `channel.py` `select*` |
| `link_group` axes, facet `link_select` | same-origin documents via `BroadcastChannel` (api/interaction.md §4) | + application cross-filtering via callbacks; widget filter-session transport open under #112 | `50_chartview.ts` `_initLinkedCharts` |
| Density drill-down | home grid over all rows + `DENSITY_SAMPLE_TARGET` (8,192) sample; inline WASM re-bins the sample only, badged; missing inline artifact keeps the overview | `density_view` re-aggregates all rows, drills to exact points | `export.py`; `config.py`; `49_wasm_density.ts`; api/browser-wasm.md inline density |
| Chunked native viewport | absent | chunked frames (`chunked_frame` generation field) | chunked-native-viewport.md |
| `append()` streaming | absent (snapshot) | incremental tails | `60_entries.ts`; append smoke |
| Animation | full | + animation callbacks | animation.md §4, §6 |
| Keyboard traversal, aria-live readout | full | exact readout values | api/interaction.md §8 |
| Modebar PNG/JPEG/WebP/SVG/CSV | `<a download>` on a blob URL; CSV = embedded rows, density skipped; inert where the frame withholds downloads | Python `to_image()` from canonical data | `53_interaction.ts`; api/export.md §1; #1124 |
| Graph/geo/temporal | frozen offline exports | live sessions, layout, geo LOD, scrubbing | temporal-graph-frozen.md; geo-frozen-export.md |
| Python callbacks | absent | required | api/interaction.md §3 |

## 3. Size

The standalone client is ~0.85 MB minified, and the inline worker
`xyg-wasm-inline.js` adds ~1.07 MB: the optimized 1,885,379-byte module
gzip-compressed (785,923 B) and base64-encoded, plus the classic worker
(#1131). Data travels as base64 (+33%). Measured on 2026-12-14 (Linux x86_64,
release core and WASM, default themes, seed 7) with the §6 script:

| document | before #1123 | #1123 (uncompressed inline, 2,537,988 B) | #1131 (gzip inline, 1,073,183 B) |
|---|---:|---:|---:|
| 500-point line | 876,025 | 3,414,961 | 1,954,123 |
| 500-point line, notebook `display="html"` srcdoc | — | 3,449,880 | 1,989,294 |
| 200k-point scatter | 3,004,125 | 5,543,061 | 4,082,223 |
| 2M-point density | — | 3,761,270 | 2,300,432 |

Before #1123 only density documents carried the worker. The hosted
`wasm_ticks` notebook output of the same line is 911,411 B; a saved `.ipynb`
carries the srcdoc per chart output. The 500-point line, scatter and density
`to_html()` sizes, worker start-up and tick/density latency before and after
#1131 are in
[the inline-size receipt](../performance/inline-wasm-size-2026-12-14/README.md):
the module bytes are unchanged, a cold inline Worker boots in ~50 ms instead
of ~270 ms, and tick and aggregate latency are unchanged. Smaller-module
levers (rustc `opt-level` s/z, Binaryen `-Oz`, dropping `frozen-raster`) were
measured and rejected there; a separate ticks/density-only module remains the
unmeasured follow-up for shrinking the payload further.

Reproduce with `uv run python` on the script in §6. `EMBED_WARN_BYTES` (64 MiB) triggers a `RuntimeWarning`; the dossier
§29 aggregate-only embed is not built.

The comm-backed widget does not embed the artifact. Its synced state gains one
64-character digest (`_inline_wasm`); the first widget to mount on a page
requests the module, and the kernel replies with the classic worker source
(about 24 KB, a JSON string) plus the gzip-compressed optimized module as one
raw binary frame (785,923 B on 2026-12-14 for the 1,885,379-byte module,
#1131; before #1131 the raw module was sent). Every later widget
of the same XYG build on that page reuses the cached reply. A "page" is one
browser window context (one JavaScript global): a JupyterLab window or a
Notebook 7 browser tab, verified with JupyterLab 4.5.11 and 4.6.5 and Notebook
7.5.8. A host that renders each output in its own iframe has one page per
output and pays one transfer per output; VS Code notebooks use the same
anywidget path but are unverified. Widget comm messages from the kernel are
broadcast to every frontend connected to it, so each module transfer (and
each small throttled reply) reaches all of them. With one connected frontend
the cost is therefore about 0.8 MB per page, not per widget, and nothing is
added to saved notebooks; with F connected frontends every transfer costs
about 0.79 MB × F, so a reload in one of them costs that again. The kernel
serves the module at most once per page (named by a random nonce in each
request) per 10 s, across all widgets, and to at most 8 distinct pages per
10 s kernel-wide, so a busy kernel answering many queued requests from one
page still sends it once; the other requests get a small throttled reply. A
reload or another tab is a new page and costs one more transfer. Each
widget model then compiles the module in its own Worker (anywidget imports the
client once per model), which costs compile time and Worker memory per widget
rather than transfer. Delivery through a shared widget model trait was
rejected: it would store the module in saved widget state.

## 4. Sandboxed viewers

On 2026-12-14, line, 200k scatter, and 2M density exports (density built
before the inline WASM artifact existed) painted their first frame through
WebGL2, with no console errors or CSP violations, inside
`<iframe sandbox="allow-scripts">` served with a Claude-artifact-like CSP
(`default-src 'none'; script-src 'unsafe-inline'`, `worker-src blob:`,
`connect-src 'none'`). That policy omits `wasm-unsafe-eval`, so it does not
prove density refinement or any inline-WASM feature; a host lacking it keeps
the density overview (`xy:wasm_density_no_refinement`). After #1123 the same harness with `'wasm-unsafe-eval'` added
showed Rust/WASM ticks (`data-xy-tick-state="rust-wasm"`) on line, density, and
four-panel facet exports, opened from `file:` and inside the sandboxed iframe;
without it the axes fail closed as before. Whether Claude's and ChatGPT's
frames allow `wasm-unsafe-eval` is unverified. Since #1131 the inline module is
gzip-compressed and inflated with `DecompressionStream`, which needs no CSP
source (no `connect-src`, no fetch); the receipt's file: runs use the
document's own `connect-src 'none'`/`worker-src blob:` policy. The document's own meta CSP only
narrows the host's. Modebar downloads are inert where frames withhold download
permission (#1124).

## 5. Invariants

- A static page never fetches: no CDN, no sibling file unless `wasm_ticks`
  names one explicitly. The notebook widget gets its tick module only from its
  own kernel comm, never from a URL.
- A static page never claims live fidelity. Sampled or decimated results are
  badged or documented here, never silent (§28).
- Any change to a row of §2 updates this file and the public guide in the
  same change.

## 6. Size measurement script

```python
import numpy as np, os, tempfile, xyg
rng = np.random.default_rng(7); out = tempfile.mkdtemp()
def size(chart, name):
    p = os.path.join(out, name); chart.to_html(p); return os.path.getsize(p)
x = np.arange(500.0)
line = xyg.line_chart(xyg.line(x, np.cumsum(rng.normal(size=500))))
print("line_500", size(line, "a.html"))
print("line_500_notebook_srcdoc", len(line._repr_html_().encode()))
n = 200_000
print("scatter_200k", size(xyg.scatter_chart(xyg.scatter(rng.normal(size=n), rng.normal(size=n))), "b.html"))
n = 2_000_000
print("density_2m", size(xyg.scatter_chart(xyg.scatter(rng.normal(size=n), rng.normal(size=n), density=True)), "c.html"))
```
