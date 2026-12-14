# Static export

How a figure becomes bytes. One unified entry point across five image formats,
a deterministic engine choice, and a browser-free default path. The renderers
consume the same decimated wire payload the browser client consumes
(`build_payload`), so export is **screen-bounded**: source point count does not
enter the output size. Styling fidelity and the documented static-render
approximations live in [`styling.md`](styling.md); this document is the API and
routing contract.

## 1. Public surface

| Entry point | Location | Notes |
|---|---|---|
| `Figure.to_image(format="png", ...)` | `python/xyg/_figure.py:1310` | bytes |
| `Figure.write_image(path, format=None, ...)` | `python/xyg/_figure.py:1346` | atomic write, extension-inferred |
| `xyg.export.to_image(fig, ...)` | `python/xyg/export.py:1006` | the implementation both methods delegate to |
| `xyg.export.write_image(fig, path, ...)` | `python/xyg/export.py:1069` | |
| `xyg.write_images(figs, paths, ...)` | `python/xyg/export.py:533` | batch, §8 |
| `xyg.export_config(...)` | `python/xyg/components.py:3474` | declarative defaults, no I/O |
| `xyg.export.declare_frame_downloads(html)` | `python/xyg/export.py` | marks a `to_html()` document as framed with `allow-downloads` (§1.1) |
| `xyg.Engine` | `python/xyg/export.py:27` | §3 |

`to_image` / `write_image` are **methods**, not package-level functions:
`xyg.__init__` re-exports only `Engine`, `export_config`, and `write_images`
from the export module. Reach the free functions as `xyg.export.to_image(fig,
...)`.

`Chart` mirrors both methods (`components.py:3014`, `components.py:3054`) and
adds one behavior the `Figure` methods do not have: omitted
`width`/`height`/`scale`/`background`/`quality` fall back to the chart's
`export_config` via `_export_defaults` (`components.py:2981`). `FacetChart`
(`components.py:3740`, `components.py:3767`) and `FacetGrid` (`facets.py:328`,
`facets.py:379`) mirror the same format matrix but expose no `width`/`height`
and no `export_config` defaulting — grid geometry is fixed by its panels.

Legacy per-format surfaces remain: `to_html` (interactive standalone document;
`wasm_ticks=True` writes packaged Worker/WASM sidecars next to a destination
path and attaches hosted Rust ticks via those explicit URLs),
`Figure.to_png` (`engine=Engine.default` by default), `_svg.to_svg` (carries
`id_prefix=` for composing several exports into one document). `to_png` routes
through `_png_engine`, which has no `auto` case — it maps any `Engine` that is
not `Engine.default` to the browser, so `Engine.auto` there means Chromium, not
"choose". Use `to_image` when you want the `auto` policy.

`ExportConfig` is pure description. Beyond seeding the Python defaults above it
governs the client modebar's download menu (formats and order, filename
basename); `pdf` and `html` are accepted in `formats=` but are Python-side only
and are skipped in the browser menu (`js/src/53_interaction.ts:1321-1335`, where
`EXPORT_ITEMS` enumerates only png/jpeg/webp/svg/csv and the build loop drops any
configured name with no entry). With no `export` spec the menu falls back to
`["png", "svg", "csv"]`; an explicit empty list hides the download items.
When neither an export filename nor a usable chart title supplies a basename,
browser downloads use `xyg-chart` (for example, `xyg-chart.svg`).
`delivery=` (§1.1) chooses how the browser hands the bytes over; it has no
effect on Python export.

### 1.1 Browser modebar delivery

The modebar exporters (`53_interaction.ts` `_exportRaster`, `_exportSvg`,
`_exportCsv`) build a `Blob` in the page and pass it to one exit,
`_deliverExport(format, blob, filename)`:

1. **`xy:export` event.** A cancelable `CustomEvent` on the chart root
   (`bubbles`, `composed`) with detail `{format, filename, mime, blob, size,
   delivery}`. `format` is what was produced (`png`, `jpeg`, `webp`, `svg`,
   `csv`; a browser without the requested raster encoder yields `png`, and the
   filename extension follows). `mime` is `blob.type`. A listener that calls
   `preventDefault()` owns delivery and nothing else happens. This is how a
   host or wrapper page with its own save API (a chat artifact's save
   capability, a `postMessage` bridge to a parent page, a VS Code webview
   message) receives the bytes. The event fires after raster encoding, so a
   save API that needs user activation usually still runs within Chromium's
   transient activation window of the click (about 5 s). A very large raster
   encode can outlast that window, and the host's API may then refuse. A
   chart destroyed before its encode resolves dispatches nothing and adds no
   DOM.
2. **Delivery** (`export_config(delivery=...)`, default `"auto"`):
   - `"download"`: `<a download>` on a Blob URL only (the pre-#1124 path).
   - `"auto"`: the same download. When the chart runs inside a frame whose
     download policy is unknown, it also shows a `role="status"` notice
     (`[data-xy-export-offer]`, "No download? This viewer may block
     downloads." with **Save options** and dismiss buttons). The notice
     removes itself after 12 s. The timer pauses while the pointer is over
     the notice or focus is inside it, and restarts when both leave. Escape
     closes it. When it closes with focus inside, focus moves to the export
     trigger, not `<body>`.
   - A frame's download policy is unknown unless the frame's builder vouches
     for it. A host that creates the iframe with `allow-downloads` adds
     `<meta name="xyg-frame-downloads" content="allowed">` to the document,
     with `xyg.export.declare_frame_downloads(html)`. The helper is reached
     through the module and not re-exported from `xyg`, like `to_image`. It
     searches only the head (the text before `</head>` or `<body>`),
     case-insensitively. It inserts the meta after the charset `<meta>`,
     else after the `<head ...>` start tag, else after the doctype, so the
     doctype stays first and the page never enters quirks mode. A document
     with none of the three (already doctype-less) gets the meta prepended.
     If the head already has any `name="xyg-frame-downloads"` meta, whatever
     its `content`, the document is returned unchanged, so the author's
     declaration wins and a second call changes nothing. The client accepts
     only `content="allowed"`.
     The client honors that only when the frame's parent is the top-level
     page (`window.parent === window.top`), because a frame cannot vouch for
     its ancestors. The notebook `display="html"` iframe (`notebook_iframe`)
     and the Streamlit example embed declare it. A notebook output nested
     in another frame (VS Code webviews, Colab) keeps the notice.
   - `"dialog"`: no download attempt; the save dialog opens directly. Use it
     for hosts known to block downloads.
3. **Save dialog** (`[data-xy-export-dialog]`, `role="dialog"`, non-modal,
   inside the chart root). Image formats (PNG/JPEG/WebP/SVG) show the export
   as an `<img>` with a `data:` URL, which the user can right-click or
   long-press to save. A `blob:` URL would be blocked by the standalone CSP's
   `img-src data:`. Images over 32 MiB (`EXPORT_PREVIEW_MAX_BYTES`) get no
   preview; the status line says the image is too large and suggests a lower
   export scale. A failed `FileReader` or an `<img>` that will not decode
   writes a visible "preview could not be created" status and removes the
   image. SVG and CSV get a Copy button, and PNG gets one where
   `ClipboardItem` exists; JPEG and WebP get none. CSV also shows a
   read-only text area. The instruction line names only what is on screen:
   "right-click or long-press the image" while a preview shows, and "copy
   it below" only when a Copy button exists. An image with neither points
   at the menu formats the dialog can copy (SVG, CSV, and PNG where
   `ClipboardItem` exists, other than the current format), "or export from
   the host application" (Python, Node or the embedding app), or only at the
   host application when the menu has none.
   Copy tries
   `navigator.clipboard` and, for text, falls back to `execCommand("copy")`
   on the selected text area, because a sandboxed frame's permissions policy
   usually blocks the async Clipboard API. The status line says "Copied" only
   when one of those calls confirmed the write. If the export text cannot
   be read, the status is `text-failed` ("nothing was copied"), not a
   clipboard failure. Otherwise it says the viewer blocked clipboard access
   and reveals and selects the text for a manual copy. Escape or the close
   button dismisses it and returns focus to the export trigger, or to the
   plot canvas (which is focusable) if the trigger cannot take focus. Under
   `@media (pointer:coarse)`, notice and dialog buttons are at least 44 px
   square. Neither element is serialized into SVG/PNG
   exports, and `destroy()` removes both.

**Why "auto" offers rather than detects.** A page cannot read its frame's
sandbox flags, and Chromium neither throws nor fires an event when it drops a
sandboxed download (it does not even log to the page console). An opaque
origin is no signal either: `file:` pages are opaque and can download, while a
frame with `allow-same-origin` can still lack `allow-downloads`. So the client
never claims a download happened or failed. It tries the download, and in the
one context where blocking is plausible (a frame nobody vouched for) it
offers the fallback next to it. Top-level pages, where downloads work, get no
extra chrome. A host that builds the frame declares `xyg-frame-downloads`, and
an author who knows the viewer sets `delivery` or cancels `xy:export`.

**What the browser CSV contains.** The rows embedded in the page, not
canonical data. Columns are `trace,name,kind,index,x,y,x0,x1,y0,y1,value`.
x/y traces export the shipped, possibly decimated or LOD-tiered rows. Bars
and rect marks export edges (`x0..y1`). Heatmaps export one row per cell
(center plus `value`). Density traces export **no rows**, neither the grid
nor the retained sample. Values are decoded from the offset-f32 wire buffers
(§29), so they carry f32 precision. Python `to_image()`/`write_image()` and
the live hosts' callbacks work from canonical f64 data instead.

Python export runs on the composed chart object. Application HTML consumers
render its snapshot; they do not create an additional framework export API.

## 2. Formats and backends

`IMAGE_FORMATS = ("png", "jpeg", "webp", "svg", "pdf")`, with `jpg` aliased to
`jpeg`. HTML is deliberately not an image format: `to_image("html")` raises,
while `write_image("chart.html")` routes to `to_html`, rejecting every
raster-only option that was passed non-default.

| Format | Native backend | Chromium backend |
|---|---|---|
| PNG | Supported public literal Cartesian scatter/line/ordinary-rect/disconnected-segment/triangle-mesh/Band exports use the Rust Scene raster display list: all 19 constant built-in scatter symbols either without authored stroke or with an authored constant CSS stroke and optional finite non-negative scalar width (default 1px), or interned per-item fill/stroke/width/opacity (ABI 196), constant-style polylines (including literal steps), `bar`/`column`/`histogram`, literal `segments`/error-bar/stem endpoint pairs with bounded built-in stem markers, ordinary area/error-band Bands, finite solid ribbons, and at most 1,024 total fill-only unjoined triangle faces (constant or interned per-face fill/stroke/width, ABI 195). Their bounded primary annotation family is unoffset plain text, Rust-positioned labelled rules/bands/markers, unlabeled straight arrows, ordinary callouts, and bounded wrapped text/callouts; every other supported native chart uses `_raster.to_png` → Rust rasterizer (`crates/xyg-engine/src/raster.rs`), encoded by the fused Rust path or `_png.encode` → `xyg_encode_png`. `FacetGrid` applies that same Scene raster route independently to each supported, no-background-override panel and composes the RGBA frames into one canvas; `_raster._export_payload` remains the compatibility backend for every other panel. | `Page.captureScreenshot` |
| JPEG | Supported public subset uses the same Scene raster RGBA as PNG before `_native.encode_jpeg` (Rust baseline JFIF, 4:4:4); compatibility and export-background overrides use `_raster.to_rgba`. `FacetGrid` composes those panel frames. | `Page.captureScreenshot` |
| WebP | Supported public subset uses the same Scene raster RGBA as PNG before `_native.encode_webp` (Rust VP8L, **lossless only**); compatibility and export-background overrides use `_raster.to_rgba`. `FacetGrid` composes those panel frames. | `Page.captureScreenshot` (lossy) |
| SVG | Supported public literal Cartesian scatter/line/ordinary-rect/disconnected-segment/triangle-mesh/Band exports use Rust Scene SVG, including the bounded mesh, area/error-band, solid-ribbon, and annotation families listed for PNG. `FacetGrid` applies that same route independently to each supported, no-background-override panel and namespaces the closed Scene clip-id vocabulary before nested composition. `_svg.to_svg` remains the compatibility backend for every other panel. | none — SVG is native-only |
| PDF | Supported public literal Cartesian scatter/line/ordinary-rect/disconnected-segment/triangle-mesh/Band exports consume Rust Scene SVG through `_pdf.svg_to_pdf`, including the bounded mesh, area/error-band, solid-ribbon, and annotation families; this includes independently supported `FacetGrid` panels. The compatibility path is `_svg.to_svg` → `_pdf.svg_to_pdf`. | `Page.printToPDF` |

`_png.encode` auto-selects an indexed-palette PNG (color type 3 + `tRNS`) when
the image has ≤256 distinct RGBA colors. `optimize=True` selects this
size-oriented path through `xyg_encode_png`; `optimize=False` (default) takes
the fused Rust encode.

The raster exporters build their payload through the private
`Figure._build_raster_payload`, which sets `point_overlay=False`: a density
trace ships its grid without the retained real-point sample
(`DENSITY_SAMPLE_TARGET`). This is not a rendering choice — `_raster._emit_grid`
draws density traces from the grid alone and never reads `density["sample"]`, so
the overlay was an O(N) sampling pass and two gathers whose result no pixel
consumed. Raster output is byte-identical with and without it. The omission is
recorded as `density["overlay_omitted"] = "static_raster"` so a raster payload
still explains itself (§28); the `rows_exceed_u32` reason takes precedence when
both apply. The public
`build_payload`/`build_payload_split` still ship the overlay: the browser client
(`js/src/50_chartview.ts`) and the SVG renderer's payload path both go through
them, and the client *does* draw it (T9).

The Rust PDF converter (called by the bounded `_pdf.py` ABI wrapper and native
Scene/StaticDocument exports) accepts the closed generated SVG vocabulary and raises
`ValueError("unsupported SVG feature: ...")` on anything else, so generator
drift fails loudly rather than rendering wrong. Text stays text (base-14
Helvetica family, WinAnsiEncoding, `?` for out-of-range characters); density and
heatmap layers embed as bounded rasters.
Text-level `font-style="italic"` or `"oblique"` selects Helvetica-Oblique,
or Helvetica-BoldOblique together with bold weight. Normal/default styles
retain the existing regular/bold font and byte output. Arbitrary font families,
oblique angles, and CSS font resolution are not enabled by this static subset.

`quality` (1–100, default 90) applies to JPEG and to **Chromium** WebP.
Requesting `quality` for native WebP is an error, not a silent no-op — the
native encoder is lossless by policy (`_validated_quality`).

## 3. Engine selection

```
Engine.auto      # default for to_image/write_image/write_images
Engine.default   # native (browser-free)
Engine.chromium  # installed Chrome/Chromium/Edge/chrome-headless-shell
```

`_resolve_image_engine` (`export.py:800`) resolves to `"native"` or `"browser"`:

- `auto` → **native for every format**. Every format is natively supported, so
  the browser-free path is always the fast path. Size, point count, and trace
  count do not enter this decision.
- `auto` + `custom_css is not None` → **browser**. Utility-class CSS needs a
  real cascade; the native renderers have no CSS engine.
- `native` + `custom_css` → `ValueError`.
- `browser` + `svg` → `ValueError` (a screenshot cannot produce vector SVG).
- Deprecated string values `"native"`, `"chromium"`, `"browser"` still resolve,
  with a `DeprecationWarning` (`_png_engine`).

Browser discovery (`find_browser`) searches `XYG_BROWSER`, the legacy
`XYG_CHROMIUM`, `PATH` over nine known executable names, then platform install
locations. An explicit non-`"auto"` value is treated as a path or executable
name and is never silently replaced with a different browser. With no browser
found, browser-resolved export raises `RuntimeError` naming `XYG_BROWSER` — it
does **not** fall back to native, because the caller asked for browser fidelity
(or passed `custom_css`, which native cannot honor).

## 4. Determinism

Native export is deterministic: `to_image(fig, fmt) == to_image(fig, fmt)` for
all five formats (`tests/test_image_export.py:80`). No wall-clock stamps enter
any output — `_svg.py`'s `datetime` use is time-axis tick math on data values in
UTC, and `_pdf.py` writes no timestamps or generated ids, with stable object
numbering and a byte-accurate xref table.

Browser export is deterministic only to the extent the browser is. `gl="software"`
(the default) pins SwiftShader so rasterization does not depend on the host GPU;
`gl="hardware"` trades that for speed on large direct-mode payloads.

## 5. Dimensions and scale

`_export_dimensions` resolves `width`/`height` from the explicit arguments, else
the figure's own integer size, else `800×500` — a fluid `"100%"` figure has no
concrete size, and a raster needs one. Values must be positive integer pixel
counts.

`scale` is the device-pixel ratio for raster output (default `2.0`, sourced
from `xyg_default_png_export_scale()` — ABI 370 — so Python and Node share one
policy): native rasters multiply canvas pixels, Chromium sets
`deviceScaleFactor`. It is ignored by SVG and PDF, which are
resolution-independent — `render_pdf` pins `deviceScaleFactor: 1.0` and maps
the CSS pixel box at 96 px/in ↔ 72 pt/in.

## 6. Background, and the theme-parity gap

`_validated_background` is the shared policy. `None`/`"auto"` keeps each
renderer's default backdrop — opaque white for raster and browser output,
transparent for SVG and PDF. A CSS color (validated against a conservative
`<color>` shape that cannot escape the declaration it is interpolated into)
paints one backdrop consistently across formats. `"transparent"` is valid
wherever alpha exists and is **rejected for JPEG**, which has no alpha channel,
rather than silently flattened.

An explicit background replaces the *entire* painted backdrop — canvas underlay,
`theme(background=)` figure patch, and the `--chart-bg` plot fill — so the
requested color is what shows regardless of chart theme
(`_svg.apply_export_background`, mirrored for browser capture by
`_background_css`, which needs `!important` to beat the root's inline theme
style).

**Open gap: screen/export theme parity.** Kernel-side export resolves color
tokens statically from `spec["dom"]["style"]` — the tokens the chart declared in
Python (`_svg._resolve_static_css_vars`). The live client instead reads
*computed* CSS off the chart root (`readTheme`, `js/src/20_theme.ts:51`) and
re-reads it on scheme change or a class mutation via `refreshTheme()`
(`js/src/50_chartview.ts:476-482`); `data-theme` and inline-style changes are
observed as well. That refresh is **local to the browser**: no
theme snapshot ever travels back. The eight client→kernel request types are
enumerated exhaustively in [wire-protocol.md](../design/wire-protocol.md) §2, and
their fields are view geometry, screen dimensions, trace/vertex indices,
sequence counters, and a `source` label. None of them carries style.

The consequence is concrete. When a theme comes from the host page (an app
stylesheet, a `.dark` class on an ancestor, a `prefers-color-scheme` flip) the
kernel does not know about it, and `fig.to_image(...)` exports the Python-declared
theme, not what the user is looking at. Themes declared through `xyg.theme(...)`
or the chart's own `style` do export faithfully, and the *client-side* modebar
download does match the screen — it snapshots the computed `--chart-*` tokens
(`styling.md` § Standalone HTML). Do not read the client-side match as
end-to-end parity: the two download paths can disagree on the same chart.

Closing this requires a theme snapshot on the comm channel and a bump of the
message contract; nothing in the current protocol carries it.

## 7. The `--no-sandbox` auto-fallback

Chromium launches sandboxed by default. Both browser paths silently downgrade on
failure:

- `html_to_png` (`export.py:509-526`): if the sandboxed run produces no
  screenshot, it rebuilds the argv with `--no-sandbox` inserted and re-runs
  before raising. The final error reports both attempts.
- `_browser_session` (`export.py:926-931`): retries
  `ChromiumSession(..., sandbox=False)` on `ChromiumError`.

So `--no-sandbox` can appear without the caller requesting it, on input that
`html_to_png` accepts as arbitrary HTML. This is a known, accepted residual risk
taken to keep CI and container rasterization working where the sandbox cannot
initialize — see [XY-SEC-2026-03 and its 2026-07-20 status
note](../process/security-audit-2026-07-06.md#status-as-of-2026-07-20-xy-sec-2026-03). The
pending follow-up is to make the fallback opt-in, or at minimum warn, so a
sandbox loss is observable. `sandbox=False` remains the explicit escape hatch
for trusted HTML.

## 8. Batch export

`write_images(figs, paths, ...)` exports many figures — mixed formats included —
through one amortized pipeline. It invokes the same native Scene-routing helper
as `to_image`/`write_image`: a supported file in a batch therefore consumes the
same one Rust Scene SVG or raster display list as its single-file equivalent;
batching changes only browser-session lifetime and atomic file I/O, never
canonical export policy. Per-file format comes from the path extension,
or from `formats=` (one string for all, or one per path). `figures=`/`files=`
are keyword aliases for the positional pair, and composed charts (anything with
a `.figure()`) are accepted directly, with their `export_config` defaults
filling that chart's omitted options.

Two properties are the point of the API:

- **Plan-then-write.** The whole plan — engine resolution, quality, background,
  per-chart defaults — is resolved before any I/O, so a bad argument fails the
  batch up front instead of after a partial export.
- **One browser.** Every browser-resolved file in the batch shares a single
  persistent `ChromiumSession` over CDP (`_chromium.py`) instead of paying
  browser startup per figure. The session is opened lazily on the first
  browser-resolved file and closed in a `finally`. Native files never launch a
  browser at all.

Writes are atomic per file (same-directory temp file, fsync, `os.replace`), so a
reader never observes a partial image. Failure mid-batch is not transactional:
files already written stay on disk. The return value is the list of written
byte strings, in input order.
## 9. What styling survives which export path

XYG has five styling mechanisms (`spec/api/styling.md` § The five ways to style)
and three rendering families. They do not intersect uniformly, and until this
section existed the gaps were discoverable only by exporting and looking. An
undocumented asymmetry reads as a bug; a documented one is a contract.

The families are **browser** (standalone HTML, the notebook iframe, the widget,
application HTML embedding, and Chromium capture, which screenshots the same document),
**native raster** (`_raster.render_raster` → PNG/JPEG/WebP), and **native
vector** (`_svg.to_svg`, and `_pdf.svg_to_pdf` on top of it).

| Mechanism | Browser | Native raster | Native vector | Enforcement |
| --- | --- | --- | --- | --- |
| `style={...}` on a mark | yes | yes | yes | validated CSS subset, `styles.compile_mark_style` |
| `style={...}` on an axis | yes | yes | yes | validated vocabulary, `styles.compile_axis_style` |
| `style={...}` on the chart (token bag) | yes | yes | yes | `spec["dom"]["style"]`, read at `_svg.py:767,1481` and `_raster.py:662` |
| `styles={slot: {...}}` (per-slot inline) | yes, all 48 slots | text subset, 9 slots | text subset, 9 slots | `_svg.STATIC_STYLED_SLOTS`; the rest is live-only chrome |
| `class_names={slot: "..."}` | yes, all 48 slots | **dropped** | **dropped** | silent — the SVG writer emits no `class` at all |
| `custom_css="..."` | yes (HTML + Chromium capture) | **raises** | **raises** | `_resolve_image_engine`, `export.py:812` |
| `xyg.legend(style=...)` | yes | 6 keys | 6 keys | merged with the slot and the theme token before the writers see it |
| `xyg.colorbar(style=...)` | yes | **dropped** | **dropped** | no native channel; use `styles={"colorbar_title"/"colorbar_tick": ...}` |

### Why two of those rows are silent, and why that is the right default

`custom_css` raises because it is an author stylesheet: there is no honest
partial application of it, and the caller can switch to `Engine.chromium` in one
edit. The message says so. SVG rejects it for *every* engine, because a browser
screenshot cannot produce vector output — that row is a hard "never", not a
default.

`class_names` is dropped rather than raising, because raising would break every
native export of a chart that carries Tailwind classes for its live view, which
is the normal way to use both surfaces together. A class name is also the one
surface a file genuinely cannot honor: it selects a rule out of a stylesheet,
and an exported file has no stylesheet to select from.

Literal mark `fill="linear-gradient(...)"` with resolvable CSS colors is Scene
XYGR (ABI 146). Unresolved `var()` / theme CSS stops are the bounded fail-closed
contract `XYG_SCENE_UNSUPPORTED_GRADIENT` (#289): native Scene cannot resolve
browser tokens, so those figures do not take the Scene consumers. Compatibility
writers may substitute the mark color; live browser and Chromium capture still
resolve `var()`. Per-item two-ended ribbon `color2_ch` stays #290.

### Which per-slot styles reach a file, and why only those

A slot reaches the native writers when it names chrome a static file actually
contains. `_svg.STATIC_STYLED_SLOTS` is that list: `title`, `axis_title`,
`tick_label`, `legend`, `legend_title`, `legend_label`, `colorbar`,
`colorbar_title`, and `colorbar_tick`. The remaining slots are live-only chrome
— `tooltip*`, `modebar*`, `crosshair_*`, `selection`, `badge*` — or containers
with no painted text of their own; there is nothing in a PNG for them to style.

Within a supported slot the writers read a property subset, not a cascade:
`font-size`, `font-weight`, `font-style`, `font-family`, `letter-spacing`,
`opacity`, and the text paint (`fill`, or `color`). The native raster's atlas is
a single baked face, so it honors size and paint and leaves the typeface
properties to the vector writers — the one documented divergence, and
`tests/test_export_style_survival.py` pins it. A declaration outside the subset
stays browser-only.

Where two surfaces name the same chrome, the narrower selector wins: an axis's
own `label_color` beats `styles={"axis_title": ...}`, which beats the
chart-wide default.

### The legend's three spellings

`styles={"legend": ...}`, `xyg.legend(style=...)`, and the `--chart-legend-bg`
theme token all target the legend frame. They are merged into one declaration
block — token, then slot, then component, narrowest last — before either native
writer sees it (`_svg.legend_options_with_slot`), so spellings that agree in the
browser agree in a PNG. An explicit `background` paints **opaque**, matching the
browser's `background:var(--chart-legend-bg, …)`; `--xy-legend-frame-alpha`
remains the separate knob for the default grey frame.


Retained geographic export is specified in [geo-frozen-export.md](../design/geo-frozen-export.md)
and [geo-snapshot-protocol.md](../design/geo-snapshot-protocol.md). Native frozen
frames support SVG/PNG/PDF/JPEG/WebP and static offline HTML with visible network
attribution and a bound XYGXv2 provenance companion. `GeoChart.to_image` requires
an explicit retained frame, so export cannot silently switch to a newer query.
The result is an owned artifact, requiring explicit close/dispose after borrowed
buffers are dropped. Direct-browser WASM can freeze/read the same snapshot;
no-raster WASM rejects native image rendering with stable Unsupported.

Frozen geographic SVG/HTML explicitly default the SVG root font to
`DejaVu Sans,sans-serif`, matching the native atlas face rather than an implicit
browser serif. Explicit group/text font styles override the presentation
attribute. System font availability and antialiasing can vary; native raster
retains the baked face, and the existing PDF font policy is unchanged.

## Temporal graph acquisition checkpoint

`TemporalGraph.freeze` in Python and Node captures independent immutable native
provenance and optional retained publication planes. Native snapshots export
SVG/PNG/HTML/Scene/XYPB through the shared retained-paint canonical Scene path.
V1 requires an explicit `focus_rgba` / `focusRgba` override; v2 defaults to its
captured color. `from_artifact` / `fromArtifact` validates the whole artifact and
recovers exact full XYFG. HTML embeds Scene/XYPB and the shipped ChartView client
for sidecar-free offline paint. Public browser `session.freeze` captures the
actual Worker publication and computed CSS focus; browser export supports
Scene/XYPB/SVG/HTML. WASM PNG explicitly returns an unavailable resource error;
full #45 acceptance remains open. See the normative
[retained export contract](../design/temporal-graph-frozen.md).
