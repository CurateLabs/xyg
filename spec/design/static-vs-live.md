# Static page vs live host capability contract

Status: current-state inventory (2026-12-14). Public companion:
`docs/guides/static-html-vs-live-hosts.md`. Open gaps: #1123 (offline ticks),
#1124 (downloads in sandboxed hosts), #1125 (local MCP server for desktop chat
apps).

## 1. Definitions

- **Static page**: the self-contained document from `to_html()`
  (`python/xyg/export.py`) and `FacetGrid.to_html()`
  (`python/xyg/_facets_grid.py`). It embeds the standalone client, the spec,
  base64 payload chunks and, for density traces only, the optional inline
  Rust/WASM worker. It mounts with `renderStandalone(el, spec, buf)` and no
  comm (`js/src/60_entries.ts`). Its CSP (`_STANDALONE_CSP`) allows inline
  script/style, `wasm-unsafe-eval`, `worker-src blob:`, `data:` images/fonts,
  and `connect-src 'none'`.
- **Live host**: any mount with a comm to the process owning canonical data:
  the anywidget notebook widget, application hosts routed through
  `python/xyg/channel.py` `handle_message`, and Node hosts
  (`packages/xy-node`). Message kinds: `view`, `density_view`, `legend_toggle`,
  `pick`, `click`, `view_change`, `select`, `select_polygon`, `select_clear`,
  plus `chunked_frame` and append for the widget.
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
| Axis ticks/labels | **none** by default (fail closed, `data-xy-tick-state="failed-closed"`, one `xy:wasm_ticks_error`); full with hosted `wasm_ticks` | full with served `wasm_ticks` | `50_chartview.ts` `_axisTicks`; `60_entries.ts` `attachHostWasmTicks`; api/browser-wasm.md "Dynamic viewport ticks"; #1123 |
| Hover readout | f32-decoded embedded values; no density hover | `pick` gives exact f64 (`exact: true`), `on_hover` | `52_tooltip.ts`; api/interaction.md §7 |
| Click | DOM `xy:click` | `on_click` with exact row | `53_interaction.ts`; `channel.py` `click` |
| Legend toggle | trace + category rows; density category hides sample overlay only | masked density re-bin | api/interaction.md legend section |
| Box/lasso selection | embedded CPU columns, `xy:select`; none on density | canonical indices, `on_select(Selection)` | `53_interaction.ts`; `channel.py` `select*` |
| `link_group` axes, `link_select` | within one document via `BroadcastChannel` | + Python cross-filtering | `50_chartview.ts` `_initLinkedCharts` |
| Density drill-down | home grid over all rows + `DENSITY_SAMPLE_TARGET` (8,192) sample; inline WASM re-bins the sample only, badged; missing inline artifact keeps the overview | `density_view` re-aggregates all rows, drills to exact points | `export.py`; `config.py`; `49_wasm_density.ts`; api/browser-wasm.md inline density |
| Chunked native viewport | absent | `chunked_frame` | chunked-native-viewport.md |
| `append()` streaming | absent (snapshot) | incremental tails | `60_entries.ts`; append smoke |
| Animation | full | + animation callbacks | animation.md §4, §6 |
| Keyboard traversal, aria-live readout | full | exact readout values | api/interaction.md §8 |
| Modebar PNG/JPEG/WebP/SVG/CSV | `<a download>` on a blob URL; CSV = embedded rows, density skipped; inert where the frame withholds downloads | Python `to_image()` from canonical data | `53_interaction.ts`; api/export.md §1; #1124 |
| Graph/geo/temporal | frozen offline exports | live sessions, layout, geo LOD, scrubbing | temporal-graph-frozen.md; geo-frozen-export.md |
| Python callbacks | absent | required | api/interaction.md §3 |

## 3. Size

The standalone client is ~0.85 MB minified. Data travels as base64 (+33%).
Measured on 2026-12-14 (Linux x86_64, release core, current `main`): 500-point
line 855 KB; 200k-point scatter 2,933 KB; 2M-point density 2,261 KB (bounded
sample). `EMBED_WARN_BYTES` (64 MiB) triggers a `RuntimeWarning`; the dossier
§29 aggregate-only embed is not built.

## 4. Sandboxed viewers

On 2026-12-14 all three exports above painted through WebGL2, with no console
errors or CSP violations, inside `<iframe sandbox="allow-scripts">` served with
a Claude-artifact-like CSP (`default-src 'none'; script-src 'unsafe-inline'`,
`worker-src blob:`, `connect-src 'none'`). The document's own meta CSP only
narrows the host's. Known limits there: no tick labels (#1123), and modebar
downloads are inert because such frames withhold download permission (#1124).
Hosted `wasm_ticks` cannot help: chat viewers serve no sibling files.

## 5. Invariants

- A static page never fetches: no CDN, no sibling file unless `wasm_ticks`
  names one explicitly.
- A static page never claims live fidelity. Sampled or decimated results are
  badged or documented here, never silent (§28).
- Any change to a row of §2 updates this file and the public guide in the
  same change.
