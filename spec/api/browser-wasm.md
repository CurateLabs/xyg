# Direct-browser WASM API

`createXygWasmWorker` owns one bounded Rust/WASM engine instance. Low-level
compile methods return an `XygWasmTask`: await `task.result`, or call
`task.cancel()` to reject it with `XygWasmError.code === "XYG_WASM_CANCELLED"`.
Sequences are monotonic; newer work supersedes older work and stale work cannot
publish painter bytes.

`renderWasmChart` returns an `XygWasmChartHandle`. `update(chart)` starts a
checkpointed `XYTS` compile, `cancel()` cancels the active update without
disposing a borrowed Worker, and `dispose()` cancels work and releases painter
resources. A handle created with `workerOwnership: "own"` also disposes its
Worker. Caller arrays remain attached unless `dataOwnership: "transfer"` is
selected explicitly.

```js
const worker = createXygWasmWorker({ workerUrl, wasm, maxArenaBytes });
const chart = await renderWasmChart({ el, worker, chart: initialChart });
const update = chart.update(nextChart);
chart.cancel();
await update; // rejects with XYG_WASM_CANCELLED
await chart.dispose();
await worker.dispose(); // required for the default borrowed ownership
```

## Experimental retained graph session

`attachWasmGraphSession({ el, worker, instanceId, document, load?, camera })`
attaches one initially Owned, unlinked Rust graph session to an available,
drained **packaged** Worker. This is the bounded experimental #36 S5b
keyboard/GPU/companion vertical, not an accepted stable API or #108 freeze.
`document` is the complete XYGF byte document, including its header; reuse
`composeWasmGraphForge(...).result.bytes`. `instanceId` is an exact nonzero u64
`bigint`. `camera` is required in session order
`[scale_x, scale_y, offset_x, offset_y, viewport_width, viewport_height, dpr]`;
scales accept either sign except zero. Rust validates finite camera values and
positive viewport/DPR. Optional `load` forwards existing session-local `x`/`y`,
`collapsed`, `pinned`, `budgets`, `seed`, `progressive`, `cose` and `coseBounds`
inputs; hierarchy comes from the XYGF document. No browser autorange runs.

```js
import { attachWasmGraphSession } from "@curatelabs/xyg";

// worker and composed come from createXygWasmWorker and composeWasmGraphForge.
const graph = attachWasmGraphSession({
  el,
  worker,
  instanceId: 1n,
  document: composed.result.bytes,
  camera: [1, -1, 20, 300, 640, 360, devicePixelRatio],
});
await graph.ready;
const snapshot = graph.snapshot();
await graph.refreshRender([1, -1, 20, 300, 800, 450, devicePixelRatio]);
await graph.dispose(); // drains accepted commands, then CLOSEs the session
await worker.dispose(); // caller-owned Worker: dispose only after graph above
```

The handle exposes only `ready: Promise<snapshot>`,
`refreshRender(camera?): Promise<snapshot>`, `snapshot(): snapshot | null` and
`dispose(): Promise<void>`. The Worker is borrowed and survives attachment
cleanup; a second simultaneous attachment or competing Worker lane is refused.
Calls while one UI action is outstanding refuse with `XYG_WASM_GRAPH_BUSY`.
Snapshot is null before first installation and after disposal. It includes the accepted camera/revision, exact selection/provenance,
changed refs, focus/action facts, Rust `clearAction.applicable`, authoritative outcome count, disclosure facts,
Rust summary and paged companion. u64 indices/rows/path/order use `bigint`;
absent and explicitly empty result IDs remain distinct. Selection projections
need not equal `outcome.selected`, the global Rust count.

Tab enters the application surface. Arrows step Rust focus (Right/Down +1,
Left/Up −1); Enter replaces selection with focus, Ctrl/Meta+Enter toggles,
and Escape clears. Tab/Shift+Tab leave normally. Busy/unaccepted keys remain
unsuppressed. Escape frames and locally admits Clear synchronously, then cancels
the browser default before keydown returns when the latest accepted Rust
`clearAction.applicable` fact is true. Empty/focus-only Escape propagates. Busy,
stale, terminal or disposed state cannot consume an old fact. This fact is
applicability, not a reservation: a later Rust refusal reports an error and
preserves state although the browser default has already been cancelled. Missing
or malformed applicability facts retain the picture but block input until refresh;
older same-ABI modules without the fact fail closed. A visible static focus ring
and polite Rust-summary live region accompany a following table. Previous/Next
page 50 Rust companion rows; each Select button uses its aligned Rust ref.
Labels and summary are rendered as text.

A primary single click on the canvas replaces selection; Shift adds, Ctrl/Meta
toggles, and Ctrl/Meta wins when combined with Shift. Alt and nonprimary clicks
pass through. Only live, idle, accepted nonstale publications admit clicks;
busy/stale clicks are discarded without replay. Rust SelectAt owns the exact
pick and aggregate membership. Blank Replace empties selection while preserving
highlights; blank Add/Toggle do nothing. DOM focus may move to the application
surface; Rust logical focus does not change.

Only trusted native clicks targeting the owned canvas are eligible. Finite
`offsetX`/`offsetY` are read during dispatch at the padding edge; subtract canvas
padding (not border), reject outside content, then scale to the accepted CSS
viewport. Native reported coordinates are authoritative at browser precision;
there is no subpixel promise, rectangle inversion, DPR/data-camera transform
or guessed zoom division. The public effective `canvas.currentCSSZoom` must
be finite and **strictly1**, without tolerance. Missing/invalid/nonunit values
refuse commands and preserve the native default; computed canvas zoom is
insufficient. Net-unit nested zoom remains eligible when the reported product
is exactly1.

Inspectable ancestry still follows available `assignedSlot` before
`parentElement`, then `ShadowRoot.host`. Visited rotations/shears/perspective/
reflections/3D matrices, individual transform properties and active motion
paths are conservatively refused, as are non-fill object-fit, canvas scrolling
and degenerate boxes. Default motion properties without a path pass. Closed
slots hide assignments: the walk does **not** certify absence of hidden
transforms. Hidden rotations/motion may be eligible using native local offsets
and the same strict effective-zoom guard. Plain/scaled slots remain usable.
See the [input contract and fresh proof](../design/graph-interaction.md#bounded-explicit-s5b-attachment)
and [native input receipt](../performance/graph-s5b-pointer-native-input-repair-2026-11-04/README.md).
There is no hover/picked-target event/API; `xy:graph-select` still carries the
complete accepted Rust selection snapshot.

Bubbling `xy:graph-render`, `xy:graph-focus` and `xy:graph-select` carry accepted
snapshots. `xy:graph-stale` requires `refreshRender()` before more input;
`xy:graph-error` carries a code/message. Refusals preserve the preceding accepted
picture. Disposal is asynchronous and idempotent, immediately suppresses late
DOM/events, and drains the non-cancellable lane before CLOSE. A lost/ambiguous
Worker reply is terminal rather than proof that mutation was cancelled.

This path does not call the canonicalScene route; `renderWasmGraphForge` keeps
its existing API. There is no raw arbitrary-interaction API, hover/pan,
brush/lasso, disclosure, move/pin/relayout, structural update, temporal binding,
linking, force scheduler, or legacy click alias. Broader S5b/S6/S7 and
#36/M4/#108 acceptance remain open. Exact hover/picked refs still need a later
Rust result projection. See the [design contract](../design/graph-interaction.md#bounded-explicit-s5b-attachment)
and [bounded proof receipt](../performance/graph-s5b-attachment-2026-11-04/README.md).

## Dynamic viewport ticks

The dynamic-tick seam introduced in WASM ABI 23 is carried by current WASM ABI
26, which exposes `encodeWasmTickBatch`, `decodeWasmTickBatch`, and
`resolveWasmTicks` from the public browser entry point. The low-level
`XygWasmWorker.resolveTicks()` task carries one atomic `XYTK` request and `XYTO`
result. Low-level callers supply the full axis batch and explicitly manage the
returned task. Authored values—including an explicitly empty set—and authored
labels retain their provenance in the result.

Tick requests use an independent Worker lane and do not supersede compile,
density, graph, or temporal work. Cancellation rejects only the selected tick
task; disposing the Worker rejects every outstanding task.
Each axis admits at most 200 authored/output ticks, 65,536 source categories,
65,536 UTF-8 bytes of label/category text, and a 256-byte format string.

`attachWasmTicks(view, { worker, workerOwnership })` installs that seam on the
eligible ChartView path: automatic, authored-value, and authored-empty primary
or secondary Cartesian, polar angular/radial, authored minor, and colorbar
slots. Families are linear, log, symlog, category, time, angular radians, and
angular degrees; colorbars admit linear/log. Empty or non-string category
tables are excluded, while Scene-placed axes/colorbars consume their existing
Rust-resolved descriptors instead. It
resolves one atomic batch before mounting, then intercepts both tick positions
and label text for axes that already have an admitted Rust cache matching the
current family, category table, format, and provenance (`covers`). `frame()`
still requests every currently eligible axis, including one that became
eligible after mount; that new slot paints no ticks until its first matching
cache arrives and is never painted as a synthetic empty WASM result. An
admitted authored-empty cache is a real empty Rust result. TypeScript has no
canonical axis ladder or tick-label formatting fallback.

```js
import {
  attachWasmTicks,
  createXygWasmWorker,
} from "@curatelabs/xyg";

const worker = createXygWasmWorker({
  // Explicit same-origin copies of the package's `./wasm-worker` and
  // `./xyg-wasm.wasm` exports.
  workerUrl: "/assets/xyg/wasm-worker.js",
  wasm: "/assets/xyg/xyg-wasm.wasm",
  maxArenaBytes: 1024 * 1024,
});
const ticks = await attachWasmTicks(view, {
  worker,
  workerOwnership: "own",
});
```

The package path requires the ESM client, external module Worker, and WASM
artifact from one `@curatelabs/xyg` version. Release
`ASSET-MANIFEST.json` provides byte lengths, SHA-256 hashes, and protocol/ABI/
Scene/painter versions for pre-deployment verification. The Worker validates
current WASM ABI 27 and the Scene version before the first attachment can mount.
Callers using `workerOwnership: "borrow"` must dispose the Worker separately.
The Python wheel copies `wasm-worker.js` and `xyg-wasm.wasm` into
`xyg/static/` from the same `@curatelabs/xyg` build. Hosted `to_html(path,
wasm_ticks=True)` writes those sidecars next to the document and sets
`spec.wasm_ticks` to the explicit relative URLs `./wasm-worker.js` and
`./xyg-wasm.wasm`. A mapping `wasm_ticks={"worker_url": "...", "wasm": "..."}`
supplies already-served URLs for notebooks, application hosts, or an in-memory
document. `render` / `renderStandalone` then call `attachWasmTicks` with
those exact URLs. Missing or blob/data/CDN values fail closed
(`xy:wasm_ticks_error`) and do not guess a path. Application hosts must serve explicit
same-origin URLs for attach; see [application-consumers.md](../design/application-consumers.md).
Reflex auto-attach support is removed.

Self-contained documents resolve ticks through their embedded artifact
instead (#1123). When `spec.wasm_ticks` is absent, a kernel-less
`renderStandalone` mount whose document carries the generated
`xyg-wasm-inline.js` (`globalThis.__xygInlineWasm`) attaches `attachWasmTicks`
to a Worker started from the same checked classic-Worker artifact used for
inline density (a separate instance from the density Workers). That artifact
gains the `ticks.resolve`/`ticks.cancel` lane with the module worker's
`XYTK`/`XYTO` validation and sequencing; its queue bound is sized for one
in-flight request per chart rather than 8 per Worker. One inline tick Worker is
shared by every chart in the document, so a facet grid compiles the module
once: each attachment borrows a counted share, the last release disposes it,
and a Worker that fails initialization, or reports `XYG_WASM_TRAP`,
`XYG_WASM_NOT_READY`, or `XYG_WASM_DISPOSED` afterwards, is disposed and not
lent again. Charts already attached to a retired Worker keep their last
admitted ticks and report `xy:wasm_ticks_error` on later viewports; only charts
mounted afterwards start a fresh Worker. The share is managed in the
standalone entry point; the public `attachWasmTicks` options are unchanged.
Inline tick requests wait while a density aggregate on the same Worker holds
the staging arena between checkpoints; density currently runs on its own
Workers, so this does not occur. `to_html()` embeds the artifact whenever `wasm_ticks` is not hosted, and
`FacetGrid.to_html()` always embeds it; the notebook `display="html"` srcdoc
iframe inherits this. A document without the artifact (a source checkout with
no wasm32 build) or a host CSP without `wasm-unsafe-eval` keeps failing closed.

The comm-backed notebook widget (`FigureWidget`, including the graph widget)
uses the same artifact without embedding it in widget state (#1123). When
hosted `wasm_ticks` are not given and the kernel's install carries
`xyg-wasm-inline.js` whose decoded bytes match its SHA-256, the widget syncs
only an artifact digest in the private `_inline_wasm` trait (kept off `spec`
so appends and chunked frames cannot drop it). The artifact digest is the
SHA-256 of `"xyg-inline-wasm\0" + module digest + "\0" + classic Worker
source`, so two XYG builds on one page that share a module but not a Worker
never share a cache entry. A malformed or mismatched artifact yields no digest
and the widget fails closed. `render` asks for the artifact with one
`xyg_inline_wasm_request` custom message naming the digest and a random
per-page nonce (`page`, 32 hex digits). The kernel replies `xyg_inline_wasm`
with the digest and classic Worker source as JSON strings, `encoding: "gzip"`,
the uncompressed module's `bytes` and `module_sha256`, and the gzip-compressed
optimized module (#1131, the same bytes the self-contained artifact embeds as
base64) as one raw binary comm buffer: the module and all chart data cross as
raw bytes, never base64 or JSON numbers. The kernel inflates the packaged
artifact once at load, checks its length and SHA-256 against the header and
caches the result; any malformed, older-format or mismatched artifact yields
the `sha256: null` reply. The classic Worker inflates and verifies the
comm-delivered bytes exactly as it does the embedded base64, so there is no
uncompressed module path. The browser caches the reply on the
page global, keyed by artifact digest, so every widget model of that XYG build
on the page shares one transfer.

The nonce names one browser window context (one JavaScript global, where the
page cache lives); a host that renders each output in its own iframe has one
nonce, and one transfer, per output. The kernel serves the module at most once
per page nonce per 10 s, across all widgets, and to at most 8 distinct nonces
per 10 s kernel-wide; requests without a usable nonce share one kernel-wide
key. The page's slot is reserved before the module send and released if the
send raises. Widget comm messages are broadcast to every frontend connected to
the kernel, so each module transfer and each throttled reply reaches all of
them: with F connected frontends a transfer (including one triggered by a
reload) costs about 0.79 MB × F (785,923 B of gzip module on 2026-12-14). Any other request inside that window gets a
module-less control reply `{"throttled": true, "retry_after": s}`
(`retry_after` is a control field, not chart data, and is at least 0.001 s). A
busy kernel answering N queued requests from one page therefore sends the
module once, and a reload or another tab (a new nonce) is served at once. The
client re-asks through the same model after `retry_after`, clamped to 0.25..15
s, with 1 s for a non-numeric value; each model holds at most one pending
re-send, and a newer throttled reply replaces it.

A mount shares any request sent by any model in the last 15 s. Request times
and retry backoff (15 s doubling to 120 s) are tracked per model, so a request
through a dead comm never suppresses another model's own retry, and a model
backs off once however many of its views are waiting. Any model's reply
settles the entry and removes every model's reply listener and pending
re-send; when a model's last waiting view is destroyed, its listener and
re-send are removed too, and destroying a view clears its timer and waiter.
Each widget model starts one inline tick Worker, shared by that model's views,
because anywidget imports the client ESM once per model and Worker instances
cannot cross module instances. Until the reply arrives the axes paint no
ticks. anywidget drops sends silently without a live comm (a notebook whose
saved widget state is reopened without its kernel), a kernel can die before
replying, and a busy kernel (Run All, a long-running cell) answers late. So a
view still waiting after 15 s dispatches one `xy:wasm_ticks_error` with code
`XYG_WASM_ARTIFACT_PENDING` and `diagnostics.recoverable: true` (the view's
recorded tick failure carries the same code), then keeps re-asking on its
model's backoff until the entry settles; a later reply still attaches ticks
and the tick state becomes `rust-wasm`. Hosts should treat that code as a
transient wait, not a terminal failure. A reply naming no digest (the kernel
has no matching artifact) settles the entry as failed: waiting views report
`XYG_WASM_UNAVAILABLE` and stop, and later mounts may ask again.
`widget(wasm_ticks=...)` still selects the hosted module Worker and never
requests the inline artifact.

The inline artifact is
`globalThis.__xygInlineWasm = {sha256, bytes, encoding: "gzip", base64,
classicWorkerSource}` (#1131): `base64` is the gzip-compressed optimized module
and `sha256`/`bytes` describe the uncompressed module, the same digest as
`xyg-wasm.wasm` and `xyg-wasm.manifest.json`. The classic Worker decodes the
base64, inflates it with the platform `DecompressionStream("gzip")` (no fetch,
so `connect-src 'none'` and `worker-src blob:` suffice), checks gzip's
CRC-32/ISIZE, the exact byte length and, where `crypto.subtle` exists, the
SHA-256, then compiles. A browser without `DecompressionStream` (it shipped in
Chrome/Edge 80, Firefox 113 and Safari 16.4) fails initialization closed with
`XYG_WASM_DECOMPRESSION_UNAVAILABLE`; a corrupt payload or digest/length
mismatch fails with `XYG_WASM_INIT_FAILED`. Both surface as
`xy:wasm_ticks_error` / `data-xy-tick-state="failed-closed"` for ticks and as
the existing no-refinement event for inline density. The SHA-256 is skipped
where the Worker is not a secure context: a srcdoc iframe or Blob Worker under
a remote plain-`http://` Jupyter server has no `crypto.subtle`, so only the
gzip CRC-32 and the exact length apply there. The digest detects corruption,
not tampering: whoever can alter the artifact can alter its digest too.
The gzip path is verified in Chromium only; Firefox and WebKit could not be
launched in the qualification environment (missing host libraries), so their
`DecompressionStream` support is from vendor documentation and unverified
here (see the receipt). There is no uncompressed
fallback and no TypeScript tick fallback. Sizes and latency are recorded in
[the inline-size receipt](../performance/inline-wasm-size-2026-12-14/README.md).

Outside that embedded, checked Blob Worker, the shared client never uses eval,
Blob/data Workers, guessed paths, a CDN, implicit asset lookup, synchronous
main-thread WASM, or JavaScript tick generation for any axis.

Each viewport/resize snapshot gets a monotonic axis revision and Worker tick
sequence. New work cancels the old task; only the current sequence, revision,
axis identity, attachment, and ChartView may admit. Until then
the last admitted Rust-produced positions and labels remain painted. Admission
and attach force ChartView's complete resize path after Rust labels arrive;
that remeasures actual host fonts and moves `plot`, mark canvas, chrome, titles,
and interaction geometry together. They must not call `_layout()` alone.
Identical targets deduplicate, and the browser contract asserts stable revisions
after formatted/title, category/time, and authored-label reflow. Sequential re-attach admits on the incoming handle
while the previous attachment is still installed (`ownsAttachment` is
`!active || view._wasmTicks === this`), then activates, owns the slot, and
retires the previous handle. `cancel()` retires the current request without
deleting that cache. `dispose()` cancels work, detaches from ChartView, and
disposes an owned Worker. ChartView `destroy()` invokes the same cleanup.

`diagnostics()` returns `{ sequence, revision, axisIds, cancellations }` for
the latest admitted result and never includes domains, tick values, labels, or
other user data. Initialization, framing, malformed output, Worker failure, and
trap errors dispatch one bubbling `xy:wasm_ticks_error` event per failed
snapshot. Identical snapshots coalesce through `lastErrorKey` and do not
permanently block a later retry of the same viewport. Its detail is
`{ code, message, diagnostics }`, using a stable `XygWasmError` code and Rust
diagnostic counters when available. A failed initial attachment emits the
event and rejects before partial mount. A failure after mounting retains the
last Rust cache for already-covered axes; an uncovered slot paints nothing and
never falls through to TypeScript.

Current native ABI 361 exposes the same engine implementation as
`xyg_tick_resolve_packed(input, input_len, out, out_cap)`. Probe with a null
output/zero capacity, allocate the returned byte count, then write; invalid
input returns `usize::MAX`. The native seam was introduced in ABI 360. Python
`_native.tick_resolve_packed` and Node
`tickResolvePacked` are thin wrappers for exact parity proof and host
integration, not alternate tick algorithms.

Every Worker-reported `XygWasmError` after the Rust instance initializes
carries a read-only `diagnostics` snapshot. Locally rejected argument,
messaging, cancellation, and initialization errors use `null`. The snapshot
exposes Rust's cumulative staging `copyCount`, split-u64
`copyBytesLo` / `copyBytesHi`, arena and linear-memory high-water bytes, and
the last Scene record/style counts without exposing source values. This makes
resource-limit failures inspectable without logging user data. Callers must
null-check `diagnostics`; initialization, messaging, or pre-Worker argument
failures have no authoritative Rust snapshot.

Cancellation, supersession, and disposal clear bounded staging and suppress
late paint. Compile work runs in an isolated same-origin module Worker so
termination can interrupt Rust expansion, Scene encoding, or painter lowering
without disposing the caller's lifecycle Worker. Rust remains authoritative for identities, defaults, domains,
geometry, canonical Scene encoding, and painter lowering; TypeScript only
frames transferable columns and schedules lifecycle checkpoints.

## ChartView density refinement

`attachWasmDensity(view, { worker, input })` attaches the Rust `XYAG` to
`XYAO` aggregate seam to explicitly sourced already-painted Cartesian density
scatters. It is
explicit: standalone and kernel-backed ChartViews retain their existing routes
until an application attaches a handle. Once attached, it intercepts the
normal viewport refinement before a kernel `density_view` fallback is sent. The source
columns are canonical `Float64Array` values owned by the caller; an optional
`Uint8Array` supplies four straight-alpha RGBA8 bytes per point. Rust owns
binning, mean-color aggregation, aggregate bounds, and all resource counters.

### Streaming aggregate ABI foundation

`XYAS` v1 is the count-only successor seam for the product path. Its 64-byte
header declares the full f64 domain, screen grid, and exact expected point
count, but carries no source planes. The Worker then stages at most 32,768
canonical little-endian f64 pairs per `xyg_wasm_aggregate_stream_push` call
(`x[0..n]`, followed by `y[0..n]`). Rust alone validates the declaration and
chunks, accumulates the count grid, and `xyg_wasm_aggregate_stream_finish`
returns the existing `XYAO` v1 output. Each push returns `PENDING`, which is
the required cancellation/supersession checkpoint before another chunk is
staged. A finish before the declared count, an empty/oversized/misaligned
chunk, flags, mean-color data, or domain/grid mismatch fails closed.

ChartView's supported split-payload vertical uses this seam for exactly one
linear Cartesian count-only trace. It retains canonical f64 columns for replay
and transfers only bounded chunks to the Worker; it does not authorize a
JavaScript binner, a full-source `XYAG` request, color planes, or any export
route change. Cancellation, supersession, and disposal are observed between
chunk pushes.

```js
const density = await attachWasmDensity(view, {
  worker,
  input: { traceId: 0, x, y, rgba },
  // Borrowed by default: dispose `worker` separately.
  workerOwnership: "borrow",
});

// ChartView calls this on its normal viewport refinement path.
// An application may request a specific view explicitly as well.
density.schedule({ ranges: { x: [xmin, xmax], y: [ymin, ymax] } });
const metrics = density.diagnostics();
await density.dispose();
```

Each scheduled viewport cancels the preceding aggregate and only a result with
the current viewport sequence may upload a grid. The existing density surface
remains visible during the request; stale, destroyed, or lost-context results
never paint. `dispose()` clears pending work and, with
`workerOwnership: "own"`, disposes the dedicated Worker. `diagnostics()`
returns the current successful sequence plus Rust-owned `copyCount`, split-u64
copy bytes, arena bytes/high-water, and linear-memory bytes/high-water; it
returns `null` before a successful aggregate or after a failure.

Worker-reported failures dispatch a bubbling `xy:wasm_density_error`
`CustomEvent` on the ChartView root. Its detail is `{ code, message,
diagnostics, traceId }`, where `code` is the stable `XygWasmError` code and diagnostics
is either the Rust snapshot or `null`. `traceId` identifies the failed explicit
source. It never includes source values. The
supported contract accepts either `input` for one trace or `inputs` for
distinct trace ids. A single WASM instance deliberately processes those inputs
in order: each remains a separate Rust-owned request and therefore retains its
own axis scale without TypeScript aggregation. A newer viewport cancels the
active request and prevents the remaining old viewport inputs from publishing.
`diagnostics()` identifies the trace that produced its latest snapshot.
For normal Python/Node kernel-backed Cartesian `ChartView` journeys, the split
first-paint payload contains only the screen-bounded density grid and sampled
overlay. Canonical f64 stays at the host and later views retain the host kernel
route. Worker/WASM replay is explicit (`build_payload_split(wasm_source=True)`
or Node `buildPayload({ split: true, wasmSource: true })`), while a true
direct-browser caller already owns the typed source locally. Stale-result,
revision, error, and ChartView-destroy semantics remain the same for that
explicit handle. Kernel-backed journeys without the optional browser source
retain their kernel route.
This automatic source provisioning means provisioning after this explicit
opt-in, never implicit retention by the default first-paint payload.

`cartesian-count-f64-stream-v1` is the explicit replay split-payload contract
for one linear Cartesian count-only density trace. Its x/y f64 buffers remain
in ChartView payload state for future views. Each viewport sends an `XYAS`
header and at most 32,768 raw f64 pairs per transferable chunk; Rust owns every
domain, binning, grid, and LOD decision. The capacity equals the generated ABI
aggregate limit (8,000,000 points), while source/chunk policy above one million
points is deliberately not promised by this first host vertical. Unsupported
inputs carry the stable `XYG_WASM_SOURCE_UNSUPPORTED` no-refinement diagnostic
and stay on the kernel route.

If a Worker success response contains an invalid `XYAO` payload, the event code
is `XYG_WASM_MALFORMED_OUTPUT`. Its diagnostics preserve the Worker accounting
snapshot, `diagnostics()` remains `null`, and the last painted density surface
is retained. This is a failed transport-contract boundary, not an invalid
application request; disposing an owned attachment still releases its Worker.

### Kernel-less retained-sample adapter

`attachStandaloneWasmDensity(view, { workerUrl, wasm, maxArenaBytes, delay })`
is the bounded migration path for a kernel-less `ChartView` with retained-sample
density traces. It creates an owned direct Rust/WASM Worker from the caller's
explicit local assets, decodes the already-shipped sample once, and routes the
normal viewport lifecycle through `XYAG`/`XYAO`. The full-data home grid remains
visible for pans and zoom-outs; only a zoom-in replaces it with the explicitly
badged sample grid. Destroying the ChartView disposes the owned handle and
Worker, while stale and failed results cannot paint.

`to_html()` supplies the same contract automatically when a density document
contains retained sources: it embeds (as it now does for ticks in every
non-hosted document) a checked base64 artifact and a generated
classic-IIFE Worker under its `worker-src blob:`/`file:` CSP. The classic worker
accepts no module URL or fetch path, runs the same bounded aggregate
checkpoints, and returns transferred `XYAO` buffers. Missing/empty sources or
an unavailable/invalid inline artifact retain the already-painted Rust-authored
overview and dispatch exactly one bubbling `xy:wasm_density_no_refinement`
event for the trace set. Its detail is `{ code, message, traceIds }`; it
contains no source values. Stable codes are `XYG_WASM_UNAVAILABLE` and
`XYG_WASM_SOURCE_UNAVAILABLE` (a Worker-reported failure may use its stable
`XygWasmError` code). There is no JavaScript density aggregation fallback.

## Cross-host fixture contract

Regenerate `tests/fixtures/xyts_cross_host.json` with
`cargo run -p xyg-wasm --bin xyts_conformance`; use `-- --check` in validation.
The JSON carries canonical XYTS requests plus exact Scene v24 and painter v13
bytes. Browser tests submit the requests to a real Worker/WASM instance. Native
Python, native Node, and Pyodide validate the resulting Scene through their
Rust consumers, because XYTS itself is browser-only ingress. Consumers must
not copy its default, identity, overflow, or bar-width policy.

The strict-CSP direct-browser smoke also hydrates the checked-in
`tests/fixtures/authored_scene_v20.json` fixture through that same Worker. The
fixture is byte-for-byte output of the public Python `Figure` workload and
carries the supported Cartesian authored-chrome subset together: chart/plot
backgrounds, axes (including independent literal `ticks=False` / `text=False`
visibility), primary legend, literal banded colorbar with Rust-resolved
major/minor ticks, and a fixed-background/border callout. Public static exports
also admit the bounded primary Cartesian annotation family: unoffset plain text,
labelled rules/bands/markers, unlabeled straight arrows, ordinary callouts, and
bounded wrapped text/callouts. This existing smoke is structural/computed-style
evidence for its authored-chrome/callout fixture only; it is not yet a
full-family browser proof. It runs under `default-src 'none'` and same-origin
`script-src`/`worker-src`; it is not evidence for polar, custom-font, CSS/class,
markup, rotation, collision/layout policy, or richer annotation semantics.

For the bounded #116 authored-Scene evidence track, the nightly changed-main
job regenerates 100, 10k, 100k, and 1m point artifacts independently through
the public Python and Node `Figure` APIs. It retains both manifests and
SHA-keyed native/browser reports. Python and Node bytes must match exactly;
Rust SVG, raster commands, and browser painter must each preserve the authored
chrome text; direct-browser hydration must expose the chrome/a11y slots and a
nonblank WebGL readback within one device pixel of resolved-coordinate rounding.
These are reproducible evidence artifacts, not a widening of the supported
public export predicate.

## Frozen geographic point/outline scenes

`encodeWasmGeoSceneRequest(descriptor, camera)` copies typed source planes into
an `XYGP` authoring request. `camera` supplies centerX/centerY, zoom, width/height,
optional crs (defaults to descriptor CRS), bearing/pitch (defaults zero),
worldWrap (defaults false), diameter/strokeWidth (Rust defaults 6/1), and optional
four-byte fillRgba/strokeRgba paints. Rust owns validation, projection, clipping,
style defaults and Scene lowering. Only zero pitch is supported; nonzero pitch
fails with `XYG_GEO_SCENE_UNSUPPORTED`. Polygons produce outlines, including holes.

`worker.geoSceneCompile(request, {sequence})` transfers the request and returns
a cancellable task whose result is canonical `XYGS` bytes. Source typed arrays
remain owned by the caller. Feed those bytes to `worker.prepareScene` and
`hydrateWasmPainter`, or `renderWasmScene`, for the existing paint/pick path.
`view.sceneStableId(traceIndex, rowIndex)` recovers full u64 feature identities
from hydrated marks. Camera/style framing, lifecycle and bounds are specified
in [the WASM design contract](../design/browser-wasm.md#frozen-geographic-scene-ingress-wasm-abi-29-47).


## Geographic camera commands

`encodeGeoViewportRequest(camera, operation, args, optionalXYGD)` frames a
stateless Rust-owned camera command. For typed source planes,
`encodeGeoViewportColumnRequest(camera, descriptor)` writes the camera and XYGD
planes into one transferable buffer. Submit it with
`worker.geoViewportExecute(request)` and read the result using
`decodeGeoViewportResponse(await task.result)`. The request is transferred;
caller camera objects/source buffers remain owned by the caller. Operations are
listed in `GEO_VIEWPORT_OPERATIONS`; `normalize`, `project`, `inverse`, `pan`,
`zoom`, `resize`, `bearing`, `pitch`, `center`, `fit`, and `column` share native
and WASM semantics. Every response includes a normalized camera and exact rebuild
key; column responses also expose source IDs, visible bounds and typed geometry.
Full-u64 identities remain BigUint64Array values. These engine adapters do not
add a public chart-building surface. Exact framing, limits, errors and topology
are in [the camera protocol](../design/geo-viewport-protocol.md).


### Bounded public browser continuation (#35)

The experimental `attachWasmGraphSession` now honors `load.progressive: true`
with bounded off-thread retained CoSE continuation, initial-first painting and
Rust-reported progress. Its render-event/snapshot `relayout` field is nullable
`{steps: bigint, alpha: number, done: boolean}`; authored positions may initially
lack a report. Absent/false retains legacy semantics. See
[the controller contract](../design/graph-interaction.md#bounded-public-browser-continuation-35-release-108-preparation)
for scheduling, limits, failure and disposal. No new method or ABI is added.
This does not close #35/#1015/#36 or waive any #108 publication acceptance.

`XygWasmTemporalGraph.attachController(controller, options)` automatically feeds
Rust controller snapshots into temporal membership and Rust CoSE. Supply an
explicit work `budget`, optional `layout`, and optional `onFrame`/`onError`.
The returned binding has `whenIdle()`, defensive `snapshot()`, and asynchronous
`dispose()`. Use separate Workers for controller and graph. For retained
presentation, pass `temporal: {controller, binding, budget}` directly to
`attachWasmGraphSession`; it uses the same existing retained painter and Rust
layout/picking. Its `snapshot().temporal` is the painted membership, `whenIdle()`
drains admitted UI/time work, and `pinFocused(boolean)` forwards the Rust-issued
focus target. Nonzero `load.pinned` is refused with temporal binding; pin after
ready. Disposal stops the subscription and drains before closing the lane;
see [temporal graph contracts](../design/temporal-graph.md).

## Ordinary linked density (#112 bounded checkpoint)

`createWasmFilterSession(worker, columns, {sourceId, epoch, firstRow,
budgetBytes})` owns a dedicated ordinary Worker. Its thin client exposes the
same binary Rust session methods as Python/Node, including `configureDensity`,
`range`, `paint`, `baseFilter`, `beginEdit`, `cancelEdit`, `commitEdit`, append,
eviction/rebuild and canonical membership pages.

`attachFilterDashboard(session, bindings)` attaches existing composed
`renderStandalone` ChartViews. Every binding explicitly supplies `view`, bigint
`id/sourceId/epoch`, `dimension/cuts/step`, and a passive `grid` containing
`x/y/width/height/xRange/yRange` and optional base/selected RGBA. The current
surface supports one ordinary constant-color Cartesian scatter trace with primary linear axes per view. Rust
owns default colors, counts, masks, predicate hashes, exact fallback and memory
admission. The adapter routes pointer/keyboard input, uploads Rust-resolved
paint through the ordinary renderer, and announces canonical totals. It never
creates a second chart builder or renderer.

The returned controller exposes `range(viewId, lo, hi)`, `clear`, `refresh`,
`baseFilter`, `append`, `evict`, `ready`, `latest`, `error`, and `destroy`.
Destroy detaches the presentation; the caller still owns the session and must
close it. A view's destruction detaches the coordinated presentation. Use the
session protocol for source mutation; external ordinary append invalidates and
hides the binding. Existing WASM tick handles remain ordinary independent
presentation adapters. See the [binary/exactness/lifecycle contract](../design/filter-tier-c.md)
and [composition example](../../examples/vanilla-ts/filter-linked.ts).

Real five-view Chromium pointer/keyboard/count/texture/context tests are in the
existing Release surfaces command. This does not qualify automatic native
widget transport, nonlinear/nonprimary/large-offset paint, active rectangles, Worker
chunk cancellation, real assistive hardware, 100M/≥50 FPS or competitors.
## Frozen temporal graph exports (WASM38)

After an accepted idle temporal publication, `await session.freeze({timezone,
window?, budgetBytes?})` returns an immutable `XygFrozenTemporalGraph`. Dispose
the producer or use a fresh/drained Worker for `.fromBytes(bytes, worker)` and
`frozen.export('scene'|'painter'|'svg'|'html'|'png', {worker, client?, scale?, focusRgba?})`. HTML
requires the shipped standalone client bytes and paints offline through the
same ChartView. `.fromArtifact(bytes, worker, client?)` validates complete output;
HTML recovery requires the expected shipped client. PNG uses the native shared
Rust raster/PNG path in the same bounded module; resource reservations can
reject with `XYG_WASM_RESOURCE_LIMIT` before allocating paint buffers. Exact ingress,
CSS capture, ownership and remaining #45 gaps are in the
[frozen graph contract](../design/temporal-graph-frozen.md).

Imported XYFGv1 has no captured CSS color: pass an explicit `focusRgba` export
override or use `await frozen.captureFocus(rgba, worker)` to return v2 explicit
presentation provenance. This does not mutate the original or its accepted
controller context. It does not label an explicit override as captured CSS.

The instance's unchanged arena ceiling also bounds export reservations. Rich
retained SDF/HTML exports can exceed the default16 MiB Worker; callers may
explicitly create the existing maximum384 MiB Worker. The API never enlarges
an instance automatically, and insufficient reservations reject before output.
