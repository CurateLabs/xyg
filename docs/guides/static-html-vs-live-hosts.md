---
title: Static HTML vs Live Hosts
description: Which XYG features work in a self-contained HTML file and which need a running Python, notebook, or application host.
---

# Static HTML vs Live Hosts

XYG charts run in two kinds of places:

- **Static page.** `chart.to_html()` writes one self-contained file holding the
  render client, the chart spec, and the data. It needs no server, no Python,
  and no network: open it from disk, attach it to an email, publish it as a
  chat artifact, or drop it on any static host. Everything it does happens in
  the browser.
- **Live host.** A notebook widget or an application host (the Python
  message route or the Node host) keeps a connection to the process that owns
  the full data. Streamlit embeds are static pages. The browser
  can ask that process for exact values, new aggregates, and new rows, and
  Python code can react to what the user does.

Pick the static page when you want to share or publish a chart. Pick a live
host when the browser must reach the full source data or call your code.

## Feature Matrix

**Works** means the feature behaves the same as in a live host.
**Partial** means it works on the data embedded in the file, which may be a
decimated or sampled subset. **No** means the feature needs a live host.

| Feature | Static page | What a live host adds |
| --- | --- | --- |
| Pan, zoom, reset, back/forward view history | Works | Python view-state callbacks and `set_view()` |
| Zoom detail on long, decimated lines | Partial: only the rows shipped at export | Re-decimates the visible window from the full data |
| Axis ticks and tick labels | Works, and follows pan and zoom | The notebook widget needs `chart.widget(wasm_ticks=...)` for ticks ([#1123](https://github.com/CurateLabs/xyg/issues/1123)) |
| Hover tooltip | Partial: values decoded from the embedded data (f32), no hover on density traces | Exact f64 values from the source row |
| Click events | Works as DOM `xy:click` events | Python `on_click` with the exact row |
| Legend toggles | Works; on density traces, hiding a category filters only the sampled overlay | Re-bins the density grid without the hidden rows |
| Box and lasso selection | Partial: selects embedded rows, fires `xy:select`; not on density traces | `on_select` with canonical row indices from the full data |
| `Selection` objects in Python | No | Yes |
| Linked axes and facet `link_select` across same-origin pages | Works | Application cross-filtering through callbacks |
| Density charts (millions of points) | Partial: full-data overview grid plus a fixed sample; zooming re-bins only the sample (marked in the chart) | Re-aggregates all rows and drills down to exact points |
| Streaming `append()` | No: the file is a snapshot | Live incremental updates |
| Chunked larger-than-memory views | No | Yes |
| Animation | Works | Python animation callbacks |
| Keyboard navigation and screen-reader readout | Works | Exact values in the readout |
| Modebar PNG/JPEG/WebP/SVG/CSV download | Works where the page may download. In a frame, a save dialog is also offered for viewers that block downloads. CSV holds only the embedded rows (no density rows) | Python `to_image()` exports from the full data |
| Graph, geographic, and temporal charts | Frozen snapshots work offline | Live layout, geographic level of detail, and time scrubbing |
| Python callbacks (`on_hover`, `on_click`, `on_brush`, `on_select`, `on_view_change`) | No | Yes |

## Size of a Static Page

The file carries the render client (about 0.85 MB), a 2.5 MB WebAssembly
module that computes axis ticks and re-bins density samples, and the data as
base64, which adds a third to the binary size. Density pages embed a bounded
sample rather than every row. As a guide, a 500-point line chart is about
3.4 MB, a 200,000-point scatter about 5.5 MB, and a 2-million-point density
chart about 3.8 MB. XYG warns when the raw embedded data passes 64 MiB.

## Viewing Static Pages in Chat and Other Sandboxed Viewers

A static page runs under its own offline security policy, which also suits
sandboxed viewers such as Claude artifacts: it loads nothing from the network
and uses only inline scripts, WebGL2, WebAssembly, and Blob workers. These
limits apply:

- Axis ticks and density zoom refinement compile WebAssembly. A viewer whose
  policy omits `wasm-unsafe-eval` shows the chart without tick labels, keeps
  the density overview, and reports `xy:wasm_ticks_error` and
  `xy:wasm_density_no_refinement`.
- Some viewers block downloads without telling the page. Inside a frame that
  may block them, the chart still starts the download and also shows a
  **Save options** notice.
  It opens a dialog where you can right-click or long-press the image to save
  it, or copy SVG/CSV to the clipboard. `export_config(delivery="dialog")`
  skips the download and opens the dialog directly. A page that has its own
  save function can listen for the cancelable `xy:export` event, which
  carries the file as a `Blob`. See
  [Display and Export](/docs/xy/guides/display-and-export/).

Interactive charts inside Claude Desktop and ChatGPT Desktop through a local
MCP server are tracked in
[#1125](https://github.com/CurateLabs/xyg/issues/1125).

## Related

- [Display and Export](/docs/xy/guides/display-and-export/)
- [Serving, CSP, and Offline Use](/docs/xy/guides/serving-csp-and-offline-use/)
- [Real-Time and Streaming Data](/docs/xy/guides/real-time-and-streaming-data/)
- [Limitations and Alpha Status](/docs/xy/api-reference/limitations-and-alpha-status/)
