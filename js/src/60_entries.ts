export { attachFilterDashboard } from "./49_filter_dashboard";
import { renderGraphHost } from "./66_graph_host";
import { renderGeoHost } from "./65_geo_host";
export { XygGeoHostView } from "./65_geo_host";
export type { XygGeoHostComm } from "./65_geo_host";
import { bytesToSpan, decodeFrame, payloadBuffers, payloadCoherent, PROTOCOL } from "./00_header";
import { ChartView } from "./50_chartview";
import { MARK_KINDS, markOf } from "./55_marks";
import { createXygWasmWorker, XygWasmError, XygWasmWorker, type XygInlineWasmWorkerOptions } from "./47_wasm";
export { encodeWasmDashboardPlan, decodeWasmDashboardPlan, planWasmDashboardResources, applyWasmDashboardResourceBudget, watchWasmDashboardResourceBudget } from "./49_wasm_dashboard";
export type { XygWasmDashboardResource, XygWasmDashboardAdmissionController } from "./49_wasm_dashboard";
import {
  attachWasmTicks,
  decodeWasmTickBatch,
  encodeWasmTickBatch,
  resolveWasmTicks,
  XygWasmTicksHandle,
} from "./49_wasm_ticks";
export type {
  XygWasmTickAxisRequest,
  XygWasmTickAxisResult,
  XygWasmTickBatchRequest,
  XygWasmTickBatchResult,
  XygWasmTickFamily,
  XygWasmTickProvenance,
  XygWasmTicksDiagnostics,
  XygWasmTicksOptions,
} from "./49_wasm_ticks";
import { hydrateWasmPainter, renderWasmScene } from "./48_wasm_scene";
import {
  compilePrepareWasmScene,
  compileWasmScene,
  encodeWasmColumns,
  renderWasmColumns,
} from "./49_wasm_columns";
import { frameWasmChart, renderWasmChart } from "./49_wasm_chart";
import {
  aggregateWasmBin2d,
  decodeWasmAggregateOutput,
  encodeWasmAggregate,
} from "./49_wasm_aggregate";
import { attachInlineStandaloneWasmDensity, attachStandaloneWasmDensity, attachWasmDensity, provisionKernelWasmDensity, XygWasmDensityHandle } from "./49_wasm_density";
import { XygWasmTemporalController } from "./49_wasm_temporal";
import { XygWasmTemporalGraph, decodeWasmTemporalGraphFrame, encodeWasmTemporalGraphCreate, encodeWasmTemporalGraphFrame } from "./49_wasm_temporal_graph";
import { decodeWasmGraphCheckpoint, encodeWasmCose, layoutWasmCose } from "./49_wasm_graph";
import {
  XygGraphForgeComposition,
  composeWasmGraphForge,
  decodeWasmGraphForgeDocument,
  encodeWasmGraphForgeRequest,
  graphforgeTableElement,
  renderWasmGraphForge,
} from "./49_wasm_graphforge";
import {
  compilePrepareWasmSemanticGraph,
  compileWasmSemanticGraph,
  encodeWasmSemanticGraph,
  renderWasmSemanticGraph,
} from "./49_wasm_semantic_graph";
import { decodeWasmCompoundTransition, encodeWasmCompoundTransition, transitionWasmCompound } from "./49_wasm_compound";
// Prototype-augmentation modules: imported for their side effect of attaching
// methods to ChartView.prototype. Every entry point must load them before the
// first ChartView is constructed.
import "./51_annotations";
import "./52_tooltip";
import "./53_interaction";
import "./54_kernel";
import "./56_animation";
import "./57_viewstate";
// Optional graph enhancement (CSR neighborhood dim on node hover). Geometry
// for graph charts is ordinary segments + scatter via MARK_KINDS; omitting
// this import still paints every mark including graph wire traces.
import "./58_graph";

// ---------------------------------------------------------------------------
// Entry points
// ---------------------------------------------------------------------------

type InlineWasmArtifact = XygInlineWasmWorkerOptions["inline"];

function attachHostWasmTicks(view: ChartView & { _dispatchChartEvent?: Function }, spec: { wasm_ticks?: unknown }) {
  attachViewWasmTicks(view, spec, null);
}

/** `attachHostWasmTicks` plus the notebook widget's kernel-served artifact. */
function attachViewWasmTicks(
  view: ChartView & { _dispatchChartEvent?: Function },
  spec: { wasm_ticks?: unknown },
  widgetInline: WidgetInlineSource | null,
) {
  const assets = spec?.wasm_ticks as
    | { workerUrl?: unknown; worker_url?: unknown; wasm?: unknown }
    | null
    | undefined;
  const observer = (globalThis as { __xygStandaloneObserver?: (event: object) => void }).__xygStandaloneObserver;
  const fail = (code: string, message: string, diagnostics: unknown = null) => {
    view._recordTickFailure?.(code, message);
    view._dispatchChartEvent?.("wasm_ticks_error", { code, message, diagnostics });
    if (typeof observer === "function") observer({ phase: "ticks_error", code, message });
  };
  if (assets == null) {
    // #1123: a self-contained document carries the checked inline Rust/WASM
    // artifact. Resolve ticks through its classic Blob worker instead of
    // failing closed; ticks stay Rust-owned and never fall back to TypeScript.
    const inline = (globalThis as { __xygInlineWasm?: InlineWasmArtifact }).__xygInlineWasm;
    if (inline && !view.comm) {
      attachInlineTicks(view, inline, fail, observer);
      return;
    }
    if (widgetInline) {
      // The comm-backed notebook widget has no embedded artifact; its kernel
      // serves the same checked module once per page over the binary comm.
      // Until it arrives the axes stay failed-closed (no TypeScript ticks).
      let done = false;
      let timer: ReturnType<typeof setTimeout> | undefined;
      let unsubscribe = () => {};
      const finish = () => { done = true; clearTimeout(timer); unsubscribe(); unsubscribe = () => {}; };
      try {
        unsubscribe = widgetInline.subscribe((artifact) => {
          finish();
          if (!view._destroyed) attachInlineTicks(view, artifact, fail, observer);
        }, (cause) => {
          finish();
          if (view._destroyed) return;
          fail(cause instanceof XygWasmError ? cause.code : "XYG_WASM_UNAVAILABLE",
            cause instanceof Error ? cause.message : "inline tick artifact is unavailable");
        });
      } catch (cause) {
        finish();
        fail(cause instanceof XygWasmError ? cause.code : "XYG_WASM_UNAVAILABLE",
          cause instanceof Error ? cause.message : "inline tick artifact request failed");
        return;
      }
      // anywidget's model.send drops messages silently without a live comm, a
      // kernel can die before replying, and a busy kernel (Run All, a long
      // cell) answers late. After the wait, report one recoverable
      // XYG_WASM_ARTIFACT_PENDING and keep re-asking through this view's own
      // model on the model's backoff; a later reply still attaches ticks.
      let reported = false;
      const arm = (delay: number) => {
        timer = setTimeout(() => {
          if (done || view._destroyed) return;
          if (!reported) {
            reported = true;
            // The recorded failure names the same code as the event.
            view._tickFailure = null;
            fail("XYG_WASM_ARTIFACT_PENDING",
              "the kernel has not yet served the inline Rust/WASM tick artifact (busy or not running); ticks attach when it does",
              { recoverable: true, waitedMs: delay });
          }
          arm(widgetInline.retry());
        }, delay);
      };
      if (!done) arm(WIDGET_INLINE_WAIT_MS);
      // Drop the timer and this view's waiter when the view goes away.
      const destroy = view.destroy.bind(view);
      view.destroy = () => { finish(); destroy(); };
      return;
    }
    view._publishTickFailure?.();
    return;
  }
  const workerUrl = assets.workerUrl ?? assets.worker_url;
  const wasm = assets.wasm;
  if (typeof workerUrl !== "string" || !workerUrl || typeof wasm !== "string" || !wasm) {
    fail("XYG_WASM_UNAVAILABLE", "wasm_ticks requires explicit workerUrl and wasm");
    return;
  }
  const blocked = /^(blob:|data:|javascript:)/i;
  if (blocked.test(workerUrl) || blocked.test(wasm) || workerUrl.startsWith("//") || wasm.startsWith("//")) {
    fail("XYG_WASM_UNAVAILABLE", "wasm_ticks URLs must be explicit same-origin paths, not blob/data/CDN");
    return;
  }
  provisionTicks(view, () => createXygWasmWorker({ workerUrl, wasm }), fail, observer);
}

function attachInlineTicks(
  view: ChartView,
  inline: InlineWasmArtifact,
  fail: (code: string, message: string, diagnostics?: unknown) => void,
  observer: ((event: object) => void) | undefined,
) {
  // One worker serves every chart in the document (a facet grid mounts one
  // view per panel) or every view of one widget model. Each attachment holds
  // a counted share; the last release, or a failure, retires it.
  let share: InlineTickShare;
  try {
    share = acquireInlineTickWorker(inline);
  } catch (cause) {
    const code = cause instanceof XygWasmError ? cause.code : "XYG_WASM_UNAVAILABLE";
    fail(code, cause instanceof Error ? cause.message : "inline tick worker could not start");
    return;
  }
  // A worker that traps after start-up reports a terminal code; later
  // mounts must start a fresh worker rather than borrow a dead one.
  view.root?.addEventListener("xy:wasm_ticks_error", (event: Event) => {
    if (event.target !== view.root) return;
    const code = (event as CustomEvent).detail?.code;
    if (code === "XYG_WASM_TRAP" || code === "XYG_WASM_NOT_READY" || code === "XYG_WASM_DISPOSED") {
      retireInlineTickWorker(share.entry);
    }
  });
  provisionTicks(view, () => share.entry.worker, fail, observer, "borrow", share.release);
}

// #1123 notebook widget delivery. anywidget imports this ESM once per widget
// model, so module state is per model; the artifact cache lives on the page
// global instead, keyed by the kernel's artifact digest (module + worker
// source), so one kernel reply serves every widget model of the same XYG build
// on the page. Requests carry a per-page nonce so the kernel serves the module
// once per page and answers that page's other requests with a throttled reply.
type WidgetInlineWaiter = { ok: (artifact: InlineWasmArtifact) => void; no: (cause: unknown) => void };
type WidgetInlineModel = {
  views: number;            // live waiting views of this model
  sentAt: number;           // performance.now() of this model's last request
  delay: number;            // this model's current retry interval
  resend: ReturnType<typeof setTimeout> | undefined; // at most one throttled re-send
  off: () => void;          // removes this model's reply listener
};
type WidgetInlineEntry = {
  nonce: string;
  settled: boolean;
  artifact: InlineWasmArtifact | null;
  waiters: Set<WidgetInlineWaiter>;
  lastSent: number;         // any model's last request, for sharing at mount
  models: Map<object, WidgetInlineModel>;
};
type WidgetInlineSource = {
  subscribe: (ok: WidgetInlineWaiter["ok"], no: WidgetInlineWaiter["no"]) => () => void;
  /** Re-ask through this model if its backoff allows; returns the next wait. */
  retry: () => number;
};
const WIDGET_INLINE_CACHE = Symbol.for("xyg.widget.inline-wasm.v5");
// A view waits this long before reporting a recoverable pending error; each
// model then re-asks on its own backoff, doubling to the maximum.
const WIDGET_INLINE_WAIT_MS = 15_000;
const WIDGET_INLINE_MAX_WAIT_MS = 120_000;
// Timer slack for the per-model request gate.
const WIDGET_INLINE_SLACK_MS = 1_000;

function releaseWidgetInlineModel(entry: WidgetInlineEntry, model: object) {
  const state = entry.models.get(model);
  if (!state) return;
  clearTimeout(state.resend);
  state.off();
  entry.models.delete(model);
}

function settleWidgetInline(entry: WidgetInlineEntry, artifact: InlineWasmArtifact | null, cause?: unknown) {
  entry.settled = true;
  entry.artifact = artifact;
  for (const model of [...entry.models.keys()]) releaseWidgetInlineModel(entry, model);
  const waiters = [...entry.waiters];
  entry.waiters.clear();
  for (const waiter of waiters) artifact ? waiter.ok(artifact) : waiter.no(cause);
}

/** Clamp a kernel `retry_after` (seconds, untrusted) to a re-send delay in ms. */
function widgetInlineRetryAfter(value: unknown): number {
  const seconds = typeof value === "number" && Number.isFinite(value) ? value : 1;
  return Math.min(Math.max(seconds * 1000, 250), WIDGET_INLINE_WAIT_MS);
}

function widgetInlineSource(model: any): WidgetInlineSource | null {
  const digest = model?.get?.("_inline_wasm");
  if (typeof digest !== "string" || !/^[0-9a-f]{64}$/.test(digest)) return null;
  const owner = globalThis as { [WIDGET_INLINE_CACHE]?: Map<string, WidgetInlineEntry> };
  const cache = () => owner[WIDGET_INLINE_CACHE] ??= new Map();
  const entryFor = () => {
    let entry = cache().get(digest);
    if (!entry) {
      const nonce = Array.from(crypto.getRandomValues(new Uint32Array(4)), (v) => v.toString(16).padStart(8, "0")).join("");
      entry = { nonce, settled: false, artifact: null, waiters: new Set(), lastSent: -Infinity, models: new Map() };
      cache().set(digest, entry);
    }
    return entry;
  };
  // One reply listener per model per entry; any model's reply settles the
  // entry and releases every model's listener and pending re-send.
  const stateFor = (entry: WidgetInlineEntry): WidgetInlineModel => {
    let state = entry.models.get(model);
    if (state) return state;
    const onReply = (content: any, buffers: any[]) => {
      if (content?.type !== "xyg_inline_wasm" || entry.settled) return;
      if (content.sha256 !== digest && content.sha256 !== null) return;
      if (content.throttled === true) {
        // The kernel already served this page (or another request is being
        // answered): ask again after retry_after. One pending re-send per model.
        const current = entry.models.get(model);
        if (!current) return;
        clearTimeout(current.resend);
        current.resend = setTimeout(() => {
          current.resend = undefined;
          if (!entry.settled && entry.models.get(model) === current) {
            try { send(entry, current); } catch { /* the view's wait reports it */ }
          }
        }, widgetInlineRetryAfter(content.retry_after));
        return;
      }
      // #1131: one binary buffer holding the gzip-compressed module, with the
      // uncompressed `bytes` and `module_sha256` the worker verifies after
      // inflating (`sha256` stays the artifact digest this widget names).
      const raw = buffers?.[0];
      const module = raw instanceof DataView
        ? new Uint8Array(raw.buffer.slice(raw.byteOffset, raw.byteOffset + raw.byteLength))
        : raw instanceof ArrayBuffer ? new Uint8Array(raw.slice(0)) : null;
      if (content.sha256 !== digest || !module?.byteLength || content.encoding !== "gzip"
          || !Number.isInteger(content.bytes) || content.bytes <= 0
          || typeof content.module_sha256 !== "string" || !/^[0-9a-f]{64}$/.test(content.module_sha256)
          || typeof content.worker !== "string" || !content.worker) {
        if (cache().get(digest) === entry) cache().delete(digest);
        settleWidgetInline(entry, null, new XygWasmError("XYG_WASM_UNAVAILABLE",
          "the kernel did not serve the inline Rust/WASM tick artifact this widget names"));
        return;
      }
      settleWidgetInline(entry, { module, encoding: "gzip", bytes: content.bytes,
        sha256: content.module_sha256, classicWorkerSource: content.worker });
    };
    model.on("msg:custom", onReply);
    state = { views: 0, sentAt: -Infinity, delay: WIDGET_INLINE_WAIT_MS, resend: undefined,
      off: () => model.off?.("msg:custom", onReply) };
    entry.models.set(model, state);
    return state;
  };
  const send = (entry: WidgetInlineEntry, state: WidgetInlineModel) => {
    try {
      model.send({ type: "xyg_inline_wasm_request", sha256: digest, page: entry.nonce }, {}, []);
    } catch (cause) {
      throw new XygWasmError("XYG_WASM_UNAVAILABLE",
        cause instanceof Error ? cause.message : "no kernel comm to request the inline tick artifact");
    }
    state.sentAt = entry.lastSent = performance.now();
  };
  return {
    subscribe: (ok, no) => {
      const entry = entryFor();
      if (entry.settled && entry.artifact) {
        const artifact = entry.artifact;
        queueMicrotask(() => ok(artifact));
        return () => {};
      }
      const waiter = { ok, no };
      const state = stateFor(entry);
      entry.waiters.add(waiter);
      state.views++;
      let active = true;
      const unsubscribe = () => {
        if (!active) return;
        active = false;
        entry.waiters.delete(waiter);
        // The last view of this model is gone: stop listening and re-sending.
        if (--state.views <= 0 && entry.models.get(model) === state) releaseWidgetInlineModel(entry, model);
      };
      // Share a recent request from any model; this view re-asks through its
      // own model after its wait if that request goes unanswered.
      if (performance.now() - entry.lastSent >= WIDGET_INLINE_WAIT_MS - WIDGET_INLINE_SLACK_MS) {
        try { send(entry, state); } catch (cause) { unsubscribe(); throw cause; }
      }
      return unsubscribe;
    },
    retry: () => {
      const entry = cache().get(digest);
      const state = entry && !entry.settled ? entry.models.get(model) : undefined;
      if (!entry || !state) return WIDGET_INLINE_MAX_WAIT_MS;
      if (performance.now() - state.sentAt >= state.delay - WIDGET_INLINE_SLACK_MS) {
        try { send(entry, state); } catch { /* the view already reported the wait */ }
        state.delay = Math.min(state.delay * 2, WIDGET_INLINE_MAX_WAIT_MS);
      }
      return state.delay;
    },
  };
}

type InlineTickEntry = { worker: XygWasmWorker; users: number; retired: boolean; source: InlineWasmArtifact };
type InlineTickShare = { entry: InlineTickEntry; release: () => void };
let sharedInlineTick: InlineTickEntry | null = null;

function acquireInlineTickWorker(inline: InlineWasmArtifact): InlineTickShare {
  if (!sharedInlineTick || sharedInlineTick.source !== inline) {
    const entry: InlineTickEntry = { worker: createXygWasmWorker({ inline }), users: 0, retired: false, source: inline };
    sharedInlineTick = entry;
    entry.worker.ready.catch(() => retireInlineTickWorker(entry));
  }
  const entry = sharedInlineTick;
  entry.users++;
  let released = false;
  return {
    entry,
    release: () => {
      if (released) return;
      released = true;
      if (--entry.users <= 0) {
        if (sharedInlineTick === entry) sharedInlineTick = null;
        void entry.worker.dispose();
      }
    },
  };
}

/** Stop lending a failed worker. It is disposed now; holders release later. */
function retireInlineTickWorker(entry: InlineTickEntry) {
  if (entry.retired) return;
  entry.retired = true;
  if (sharedInlineTick === entry) sharedInlineTick = null;
  void entry.worker.dispose();
}

function provisionTicks(
  view: ChartView,
  createWorker: () => XygWasmWorker,
  fail: (code: string, message: string, diagnostics?: unknown) => void,
  observer: ((event: object) => void) | undefined,
  workerOwnership: "own" | "borrow" = "own",
  release: () => void = () => {},
) {
  try {
    const worker = createWorker();
    let installed = false;
    void attachWasmTicks(view, { worker, workerOwnership }).then((handle) => {
      // Release this attachment's borrowed share when the handle is disposed
      // (ChartView.destroy -> handle.destroy -> dispose). Kept local to this
      // module so the public attachWasmTicks surface is unchanged.
      const dispose = handle.dispose.bind(handle);
      (handle as { dispose: () => Promise<void> }).dispose = async () => {
        try { await dispose(); } finally { release(); }
      };
      installed = true;
      if (view._destroyed) { void handle.dispose(); return; }
      (globalThis as { __xygWasmTicks?: unknown }).__xygWasmTicks = handle;
      if (typeof observer === "function") observer({ phase: "ticks_ready", diagnostics: handle.diagnostics() });
    }).catch((cause) => {
      // A failure after installation (an observer throwing) must not release
      // a share the live handle still uses; its dispose releases it.
      if (!installed) release();
      const code = cause instanceof XygWasmError ? cause.code : "XYG_WASM_UNAVAILABLE";
      const message = cause instanceof Error ? cause.message : "wasm tick provisioning failed";
      if (typeof observer === "function") observer({ phase: "ticks_error", code, message });
    });
  } catch (cause) {
    release();
    const code = cause instanceof XygWasmError ? cause.code : "XYG_WASM_UNAVAILABLE";
    const message = cause instanceof Error ? cause.message : "wasm tick provisioning failed";
    fail(code, message, cause instanceof XygWasmError ? cause.diagnostics ?? null : null);
  }
}

export function render({ model, el }) {
  const spec = model._xygChunkedPacket?.spec || model.get("spec");
  const widgetInline = widgetInlineSource(model);
  const attachTicks = (view, viewSpec) => attachViewWasmTicks(view, viewSpec, widgetInline);
  if (spec?.graph_host === true) return renderGraphHost({model,el,attachTicks});
  if (spec?.geo_host === true) return renderGeoHost({model,el});
  const buffer = payloadBuffers(spec, model._xygChunkedPacket?.buffers || model.get("buffers"));
  if (spec.chunked && model._xygChunkedActiveView) {
    const old = model._xygChunkedActiveView;
    model._xygChunkedSavedState = {state: old.root.xy.state(), past: old._historyPast, future: old._historyFuture};
  }
  const epochKey = Symbol.for("xyg.chunked.mount.epoch");
  const epochOwner: any = el.ownerDocument.defaultView || globalThis;
  const epoch = BigInt(spec.chunked?.mount_epoch || "0") > (epochOwner[epochKey] || 0n)
    ? BigInt(spec.chunked.mount_epoch) : (epochOwner[epochKey] || 0n);
  const chunkedEpoch = String(epochOwner[epochKey] = epoch + 1n);
  const chunkedMount = spec.chunked ? Array.from(crypto.getRandomValues(new Uint32Array(4))).join("-") : null;
  let chunkedIntent = 0n;
  let chunkedFrame = spec.chunked?.frame;
  const comm = {
    send: (msg, buffers = []) => {
      if (chunkedMount) {
        msg = {...msg, mount: chunkedMount, chunked_frame: chunkedFrame};
        if (msg.type === "view_change") msg.chunked_intent = String(++chunkedIntent);
      }
      model.send(msg, {}, buffers);
    },
    // Read the live spec: appends re-sync it, and the transport flag must
    // survive them (it is re-applied kernel-side on every append).
    wantsViewChange: () => model.get("spec")?.interaction?._transport_view_change === true,
    onMessage: (cb) => {
      const handler = (content, buffers) => cb(content, buffers);
      model.on("msg:custom", handler);
      return () => model.off?.("msg:custom", handler);
    },
  };
  const view = new ChartView(el, spec, buffer, comm);
  if (chunkedMount) {
    model._xygChunkedActiveView = view;
    model.send({type: "chunked_mount", mount: chunkedMount, mount_epoch: chunkedEpoch, chunked_frame: chunkedFrame}, {}, []);
    const saved = model._xygChunkedSavedState || (spec.chunked.state ? {state: spec.chunked.state, past: [], future: []} : null);
    if (saved) {
      view.root.xy.applyState(saved.state, {animate: false, history: false});
      view._historyPast = saved.past; view._historyFuture = saved.future;
    }
    const onChunkedFrame = (msg, buffers) => {
      if (msg?.type === "chunked_error" && msg.mount === chunkedMount && msg.intent === String(chunkedIntent)) {
        view._dispatchChartEvent("chunked_error", {error: msg.error, view: view.root.xy.state()});
        return;
      }
      if (msg?.type !== "chunked_frame" || msg.mount !== chunkedMount) return;
      const reject = () => model.send({type: "chunked_rejected", mount: chunkedMount,
        intent: msg.intent, frame: msg.spec?.chunked?.frame}, {}, []);
      if (model._xygChunkedActiveView !== view || msg.intent !== String(chunkedIntent)) { reject(); return; }
      if (view._applyChunkedFrame(msg, buffers)) {
        chunkedFrame = msg.spec.chunked.frame;
        model._xygChunkedPacket = {spec: view.spec, buffers};
        model.send({type: "chunked_painted", mount: chunkedMount,
          intent: msg.intent, frame: chunkedFrame}, {}, []);
        // Expose the frame only after the comm's pick/selection token advanced
        // and its genuine paint acknowledgement was queued first.
        view._dispatchChartEvent("chunked_frame", {frame: chunkedFrame, view: view._eventView("refine"), memory: view._chunkedMemoryReport()});
        if (view._stateSelection && !view._stateSelection.rows) {
          view.root.xy.applyState({selection: view._stateSelection}, {animate: false, history: false});
        }
      } else reject();
    };
    model.on("msg:custom", onChunkedFrame);
    view._chunkedCleanup = () => {
      model.off?.("msg:custom", onChunkedFrame);
      if (model._xygChunkedActiveView === view) {
        model._xygChunkedSavedState = {state: view.root.xy.state(), past: view._historyPast, future: view._historyFuture};
        model._xygChunkedActiveView = null;
      }
      model.send({type: "chunked_unmount", mount: chunkedMount}, {}, []);
    };
  }
  attachTicks(view, spec);
  // Streaming append rides the spec+buffers trait update itself (§29): one
  // comm message per tick that doubles as notebook-reopen state. A fresh
  // render above already painted the streamed state, so only a *subsequent*
  // advance of `spec.append.seq` applies as an incremental append.
  //
  // Hosts are not guaranteed to set the two traits atomically: one change
  // event may fire between the spec write and the buffers write (in either
  // order). Both events funnel here, a torn pair (a column that no longer
  // fits its buffer) defers without consuming the seq, and applied state is
  // keyed on (seq, buffers identity) — so if a same-length torn pair slips
  // past the fit check, the buffers' own change event re-applies and repairs.
  const applied = { seq: spec.append?.seq ?? null, buffers: model.get("buffers") };
  const onAppendState = () => {
    const nextSpec = model.get("spec");
    const tag = nextSpec?.append;
    if (!tag) return;
    const nextBuffers = model.get("buffers");
    if (tag.seq === applied.seq && nextBuffers === applied.buffers) return;
    if (!payloadCoherent(nextSpec, nextBuffers)) return; // torn: wait for the pair
    applied.seq = tag.seq;
    applied.buffers = nextBuffers;
    view._applyAppend({ type: "append", affected: tag.affected, spec: nextSpec }, nextBuffers);
  };
  model.on("change:spec", onAppendState);
  model.on("change:buffers", onAppendState);
  return () => {
    model.off?.("change:spec", onAppendState);
    model.off?.("change:buffers", onAppendState);
    view._chunkedCleanup?.();
    view.destroy();
  };
}

/** Standalone (static HTML export — no kernel). Retains typed CPU views of
 * shipped channels so hover can read approximate values without a kernel (§37). */
export function renderStandalone(el, spec, arrayBuffer) {
  const buffer = bytesToSpan(arrayBuffer);
  const view = new ChartView(el, spec, buffer, null);
  const column = (idx) => view._columnView(buffer, spec.columns[idx]);
  for (const g of view.gpuTraces) {
    if (markOf(g.trace.kind).retainCpu && g.tier !== "density") {
      // Ribbon build retains its six specialized geometry columns directly in
      // `_cpuRibbon`; it has no generic trace.x/trace.y wire fields. Trying to
      // load those nonexistent fields aborts standalone hydration after the
      // first paint and leaves hover without a usable ChartView.
      if (g._cpuRibbon) continue;
      if (!Number.isInteger(g.trace.x) || !Number.isInteger(g.trace.y)) continue;
      g._cpu = {
        x: column(g.trace.x),
        y: column(g.trace.y),
        xMeta: g.xMeta,
        yMeta: g.yMeta,
      };
      if (g.trace.color && Number.isInteger(g.trace.color.buf)) {
        g._cpu.color = column(g.trace.color.buf);
      }
      if (g.trace.size && Number.isInteger(g.trace.size.buf)) {
        g._cpu.size = column(g.trace.size.buf);
      }
    }
  }
  // `to_html()` embeds the checked bytes plus a classic IIFE only for density
  // documents. This establishes the Rust-owned path without a module URL or
  // network fetch. An unavailable/invalid artifact deliberately leaves the
  // existing Rust-authored overview in place; it never starts a JavaScript
  // aggregation fallback.
  const inline = (globalThis as any).__xygInlineWasm;
  const observer = (globalThis as any).__xygStandaloneObserver;
  // This opaque capability exists only when CDP has installed the evidence
  // observer. Normal self-contained exports do not expose failure controls.
  const evidenceCapability = typeof observer === "function"
    ? `xyg-evidence-${crypto.getRandomValues(new Uint32Array(6)).join("-")}` : undefined;
  let densityHandle: XygWasmDensityHandle | null = null;
  const attachInline = async () => {
    if (!inline) return null;
    const handle = await attachInlineStandaloneWasmDensity(view, { inline, delay: 0, evidenceCapability });
    densityHandle = handle;
    return handle;
  };
  const densityTraces = view.gpuTraces.filter((g: any) => g.tier === "density");
  const retainedDensity = densityTraces.some((g: any) => g.sampleOverlay?._cpu);
  if (densityTraces.length && !inline) {
    view._reportDensityNoRefinement?.("XYG_WASM_UNAVAILABLE", "self-contained Rust/WASM density artifact is unavailable");
  } else if (densityTraces.length && !retainedDensity) {
    view._reportDensityNoRefinement?.("XYG_WASM_SOURCE_UNAVAILABLE", "density refinement requires a retained typed source");
  } else if (inline && retainedDensity) {
    void attachInline().then((handle) => {
      if (!handle) return;
      // The exported document has no kernel viewport message to trigger the
      // first refinement. Start the initial Rust-owned grid explicitly.
      handle.schedule(view.view, { delay: 0, force: true });
      if (typeof observer === "function") observer({ phase: "density_ready", diagnostics: handle.diagnostics() });
    }).catch((cause) => {
      const code = cause instanceof XygWasmError ? cause.code : "XYG_WASM_UNAVAILABLE";
      const message = cause instanceof Error ? cause.message : "inline WASM density provisioning failed";
      view._reportDensityNoRefinement?.(code, message);
      if (typeof observer === "function") observer({ phase: "density_no_refinement", code, message });
    });
  }
  // Test/host observability only: no runtime policy is selected from this
  // hook. It lets strict-CSP file evidence distinguish successful attachment
  // from a later density worker failure.
  attachHostWasmTicks(view, spec);
  if (typeof observer === "function") observer({ phase: "attached", inline: !!inline, view });
  if (typeof observer === "function") (globalThis as any).__xygStandaloneDensityControl = {
    home: () => {
      const revision = densityHandle?.schedule(view.view0, { delay: 0, force: true });
      observer({ phase: "home", revision: revision || null }); return revision;
    },
    zoom: () => {
      const revision = densityHandle?.schedule({ ...view.view, x0: view.view.x0 + 1, x1: view.view.x1 - 1 }, { delay: 0, force: true });
      observer({ phase: "zoom", revision: revision || null });
      if (revision) observer({ phase: "revision", revision }); return revision;
    },
    supersede: () => {
      const oldRevision = densityHandle?.schedule(
        { ...view.view, x0: view.view.x0 + 0.5, x1: view.view.x1 - 0.5 },
        { delay: 0, force: true },
      );
      const revision = densityHandle?.schedule(
        { ...view.view, x0: view.view.x0 + 1, x1: view.view.x1 - 1 },
        { delay: 0, force: true },
      );
      observer({ phase: "superseded", oldRevision: oldRevision || null, revision: revision || null });
      return { oldRevision, revision };
    },
    diagnostics: () => densityHandle?.diagnostics() || null,
    payload: () => {
      const density = densityTraces[0]?.density;
      const bytes = (density?.grid?.byteLength || 0) + (density?.rgba?.byteLength || 0);
      return { bytes, xRange: density?.xRange || null, yRange: density?.yRange || null };
    },
    cancel: () => {
      densityHandle?.schedule({ ...view.view, x0: view.view.x0 + 1, x1: view.view.x1 - 1 }, { delay: 100 });
      densityHandle?.cancel(); observer({ phase: "cancelled" });
    },
    malformed: async () => {
      try { await densityHandle?.evidenceLifecycle("malformed"); }
      catch (cause) { observer({ phase: "malformed", code: cause instanceof XygWasmError ? cause.code : "XYG_WASM_WORKER_ERROR" }); return; }
      throw new Error("malformed lifecycle evidence unexpectedly succeeded");
    },
    resource: async () => {
      try { await densityHandle?.evidenceLifecycle("resource"); }
      catch (cause) { observer({ phase: "resource", code: cause instanceof XygWasmError ? cause.code : "XYG_WASM_WORKER_ERROR" }); return; }
      throw new Error("resource lifecycle evidence unexpectedly succeeded");
    },
    trap: async () => {
      try { await densityHandle?.evidenceLifecycle("trap"); }
      catch (cause) {
        observer({ phase: "trap", code: cause instanceof XygWasmError ? cause.code : "XYG_WASM_WORKER_ERROR" });
        await densityHandle?.dispose(); densityHandle = null;
        const recovered = await attachInline();
        recovered?.schedule(view.view, { delay: 0, force: true });
        observer({ phase: "recovered", diagnostics: recovered?.diagnostics() || null }); return;
      }
      throw new Error("trap lifecycle evidence unexpectedly succeeded");
    },
    dispose: async () => { await densityHandle?.dispose(); densityHandle = null; observer({ phase: "disposed" }); },
  };
  return view;
}

// Public API. The ESM bundle (static/index.js, anywidget's `_esm`) re-exports
// these directly; the IIFE bundle (static/standalone.js) exposes the same
// namespace as `window.xy`.
export {
  decodeFrame,
  PROTOCOL,
  ChartView,
  MARK_KINDS,
  markOf,
  createXygWasmWorker,
  XygWasmError,
  XygWasmWorker,
  attachWasmTicks,
  attachHostWasmTicks,
  decodeWasmTickBatch,
  encodeWasmTickBatch,
  resolveWasmTicks,
  XygWasmTicksHandle,
  renderWasmScene,
  hydrateWasmPainter,
  encodeWasmColumns,
  compileWasmScene,
  compilePrepareWasmScene,
  renderWasmColumns,
  frameWasmChart,
  renderWasmChart,
  encodeWasmAggregate,
  decodeWasmAggregateOutput,
  aggregateWasmBin2d,
  attachWasmDensity,
  attachInlineStandaloneWasmDensity,
  attachStandaloneWasmDensity,
  provisionKernelWasmDensity,
  XygWasmDensityHandle,
  XygWasmTemporalController,
  XygWasmTemporalGraph,
  decodeWasmTemporalGraphFrame,
  encodeWasmTemporalGraphCreate,
  encodeWasmTemporalGraphFrame,
  encodeWasmCose,
  decodeWasmGraphCheckpoint,
  layoutWasmCose,
  encodeWasmSemanticGraph,
  compileWasmSemanticGraph,
  compilePrepareWasmSemanticGraph,
  renderWasmSemanticGraph,
  encodeWasmCompoundTransition,
  decodeWasmCompoundTransition,
  transitionWasmCompound,
  XygGraphForgeComposition,
  composeWasmGraphForge,
  decodeWasmGraphForgeDocument,
  encodeWasmGraphForgeRequest,
  graphforgeTableElement,
  renderWasmGraphForge,
};
export type { XygWasmAggregateTaskOptions } from "./47_wasm";
export type {
  XygStandaloneWasmDensityOptions,
  XygWasmDensityInput,
  XygWasmDensityOptions,
  XygWasmDensityDiagnostics,
} from "./49_wasm_density";
export type {
  XygTemporalControllerOptions,
  XygTemporalEvent,
  XygTemporalResult,
  XygTemporalState,
} from "./49_wasm_temporal";
export type { XygWasmCoseOptions, XygWasmGraphCheckpoint, XygWasmGraphRequest } from "./49_wasm_graph";
export type { XygTemporalPlane, XygWasmTemporalGraphBinding, XygWasmTemporalGraphFrame, XygTemporalGraphControllerBinding } from "./49_wasm_temporal_graph";
export type { XygWasmSemanticGraphInput } from "./49_wasm_semantic_graph";
export type { XygCompoundAction, XygWasmCompoundTransitionInput, XygWasmCompoundTransitionResult } from "./49_wasm_compound";
export type { XygGraphForgeInput, XygGraphForgeLayerInput, XygGraphForgeIdentity, XygGraphForgeIntent, XygWasmGraphForgeView } from "./49_wasm_graphforge";
export default { render, decodeFrame };

export { encodeWasmGeoDescriptor, encodeWasmGeoSceneRequest } from "./49_wasm_geo";
export type { XygGeoDescriptor, XygFrozenGeoScene } from "./49_wasm_geo";

export { GEO_VIEWPORT_OPERATIONS, encodeGeoViewportRequest, encodeGeoViewportColumnRequest, decodeGeoViewportResponse } from "./49_wasm_geoviewport";
export type { XygGeoCamera } from "./49_wasm_geoviewport";

export { encodeGeoCatalogRequest, decodeGeoCatalogResponse } from "./61_geo_catalog";
export type { XygGeoCatalogRequest, XygGeoCatalogLayer, XygGeoStylePatch } from "./61_geo_catalog";
export { createMapLibreGeoLayer } from "./59_maplibre_geo";
export type { GeoMapShell, MapLibreGeoLayerOptions } from "./59_maplibre_geo";

export { XygGeographicChart } from "./62_geographic_controller";
export type { GeographicChartOptions } from "./62_geographic_controller";
export type { RetainedGeographicChartOptions, RetainedGeoFrameSummary } from './64_geo_retained_controller';
export type { OverviewGeographicChartOptions, OverviewGeoFrameSummary } from './71_geo_overview_controller';
export { GeoOverviewIndex, GeoOverviewFrame, GeoOverviewQuery, GeoOverviewUncertainAllocation, GeoOverviewUnsupportedDomain } from './71_geo_overview_owner';
export type { GeoOverviewBuildInput } from './71_geo_overview_owner';
export { encodeGeoScaleRequest, encodeGeoScaleStyle, encodeGeoChunkRequest, decodeGeoScaleReply, driveGeoSession, prepareGeoSceneData } from './63_geo_source';
export type { XygGeoScaleBridge, XygGeoScaleQuery, XygGeoQueryBudget, XygGeoTime, XygGeoReadTicket } from './63_geo_source';
export type { XygGeoInteractionEvent } from "./61_geo_catalog";

export type { GeoOverviewFrozenBinary, OverviewBinaryFreezeOptions } from './74_geo_overview_snapshot';

export { attachWasmGraphSession } from "./63_graph_controller";
export type { XygWasmGraphSession, XygWasmGraphSessionOptions, XygWasmGraphSnapshot, XygWasmGraphCamera, XygWasmGraphLoad } from "./63_graph_controller";

export { createWasmFilterSession, filterRequest, decodeFilterReply, FilterTierCError } from "./49_filter_session";
export { encodeTemporalScene, TemporalComposition } from "./75_temporal_scene";
export type { TemporalSceneInput, TemporalCompositionControllerBinding } from "./75_temporal_scene";
export {XygFrozenTemporalGraph} from './67_frozen_graph';
