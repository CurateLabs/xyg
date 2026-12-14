# Static page vs live host capability contract

Status: current-state inventory (2026-12-14). Public companion:
`docs/guides/static-html-vs-live-hosts.md`. Open gaps: #1123 (offline ticks; static pages fixed, default widget open),
#1125 (local MCP server for desktop chat apps). #1124 (downloads in sandboxed
hosts) is addressed by the `xy:export` event and save dialog (§2, §4).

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
| Axis ticks/labels | full: Rust/WASM ticks through the embedded inline worker, following pan/zoom (#1123); fail closed (`data-xy-tick-state="failed-closed"`, one `xy:wasm_ticks_error`) only when the artifact is missing or the host CSP lacks `wasm-unsafe-eval` | **none** by default in the comm-backed widget; full with served `widget(wasm_ticks=...)` (`widget.py`) | `50_chartview.ts` `_axisTicks`; `60_entries.ts` `attachHostWasmTicks`; `wasm_inline_worker.ts` tick lane; api/browser-wasm.md "Dynamic viewport ticks"; `tests/test_offline_ticks.py` |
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
| Modebar PNG/JPEG/WebP/SVG/CSV | cancelable `xy:export` (host save hook), then `<a download>` on a Blob URL; charts in frames nobody vouched for (no `xyg-frame-downloads` meta from a direct child of the top page) also offer an in-chart save dialog (image to save by hand, clipboard copy), `export_config(delivery=)` selects download/dialog; CSV = embedded f32-decoded rows, no density rows | Python `to_image()` from canonical data | `53_interaction.ts` `_deliverExport`; api/export.md §1.1; `tests/test_sandboxed_downloads.py`; #1124 |
| Graph/geo/temporal | frozen offline exports | live sessions, layout, geo LOD, scrubbing | temporal-graph-frozen.md; geo-frozen-export.md |
| Python callbacks | absent | required | api/interaction.md §3 |

## 3. Size

The standalone client is ~0.85 MB minified, and the inline worker
`xyg-wasm-inline.js` adds ~2.5 MB (base64 of the optimized module plus the
classic worker). Data travels as base64 (+33%). Measured on 2026-12-14 (Linux
x86_64, release core and WASM, default themes, seed 7) after #1123: 500-point
line 3,414,168 B; 200k-point scatter 5,542,268 B; 2M-point density 3,760,477 B.
Before #1123 only density documents carried the worker (line 876,025 B,
scatter 3,004,125 B). The notebook `display="html"` output grows the same way:
the 500-point line's `srcdoc` iframe is 3,449,777 B, against 911,411 B with
hosted `wasm_ticks`, and a saved `.ipynb` carries that per chart output. Shrinking the module, or a tick-only module, is the
follow-up that recovers this cost.
Reproduce with `uv run python` on the script in §6. `EMBED_WARN_BYTES` (64 MiB) triggers a `RuntimeWarning`; the dossier
§29 aggregate-only embed is not built.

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
frames allow `wasm-unsafe-eval` is unverified. The document's own meta CSP only
narrows the host's. A frame without `allow-downloads` drops the modebar's
download silently, and the page cannot detect this (api/export.md §1.1). So in
any frame the chart also offers its save dialog: a `data:` image to save by
hand, and clipboard copy through `execCommand` where the permissions policy
blocks the async Clipboard API. Hosts with a save API cancel `xy:export` and
take the Blob. `tests/test_sandboxed_downloads.py` covers all five formats in
`<iframe sandbox="allow-scripts">`, through a host handler and through the
dialog. The notebook `display="html"` iframe grants `allow-downloads` and
`clipboard-write` and declares the grant with
`<meta name="xyg-frame-downloads" content="allowed">`, as does the Streamlit
example (whose component iframe grants `allow-downloads`; checked by
`scripts/consumer_apps_smoke.mjs`). Those frames show no notice when they are
direct children of the top page. Whether Claude's or ChatGPT's frames permit `execCommand`
copy or context-menu image saving is unverified.

## 5. Invariants

- A static page never fetches: no CDN, no sibling file unless `wasm_ticks`
  names one explicitly.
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
print("line_500", size(xyg.line_chart(xyg.line(x, np.cumsum(rng.normal(size=500)))), "a.html"))
n = 200_000
print("scatter_200k", size(xyg.scatter_chart(xyg.scatter(rng.normal(size=n), rng.normal(size=n))), "b.html"))
n = 2_000_000
print("density_2m", size(xyg.scatter_chart(xyg.scatter(rng.normal(size=n), rng.normal(size=n), density=True)), "c.html"))
```
