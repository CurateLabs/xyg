/// <reference lib="webworker" />
import {executeFrozenGraph} from "./wasm_frozen_graph";

// The self-contained HTML runtime cannot load a module Worker from file:. This
// deliberately small classic-worker entry has the same aggregate protocol as
// wasm_worker.ts, but accepts only the inline gzip WASM module (embedded as base64, or the
// gzip bytes a notebook widget received over its comm). Vite emits it as
// an IIFE and package-wasm embeds that source alongside the checked bytes.
import {
  bindXygWasmExports,
  readXygWasmError,
  XYG_WASM_AGGREGATE_CHECKPOINT_POINTS,
  XYG_WASM_AGGREGATE_REQUEST_COPY_FACTOR,
  XYG_WASM_STATUS,
  XYG_WASM_DEFAULT_PALETTE_ROWS,
  XYG_WASM_DEFAULT_PALETTE_VERSION,
  type XygWasmExports,
} from "./wasm_abi_generated";

const scope = self as unknown as DedicatedWorkerGlobalScope;
let exports: XygWasmExports | null = null;
let handle = 0;
let maxArenaBytes = 0;
let sequenceWatermark = 0;
let lifecycle: "idle" | "initializing" | "initialized" | "failed" | "disposed" = "idle";
let evidenceCapability: string | null = null;
const queued = new Map<number, number>();
let active: { requestId: number; sequence: number; timer: number } | null = null;

function snapshot() {
  if (!exports || !handle) throw new Error("XYG WASM worker is not initialized");
  const memoryBytes = exports.memory.buffer.byteLength;
  return {
    abiVersion: exports.xyg_wasm_abi_version() >>> 0,
    sceneVersion: exports.xyg_wasm_scene_version() >>> 0,
    defaultPaletteVersion: exports.xyg_wasm_default_palette_version() >>> 0,
    defaultPaletteRows: exports.xyg_wasm_default_palette_rows() >>> 0,
    defaultPaletteFirstRgba8: exports.xyg_wasm_default_palette_rgba8(0) >>> 0,
    arenaBytes: exports.xyg_wasm_arena_len(handle) >>> 0,
    arenaHighWaterBytes: exports.xyg_wasm_arena_high_water(handle) >>> 0,
    memoryBytes, memoryHighWaterBytes: memoryBytes,
    copyCount: exports.xyg_wasm_copy_count(handle) >>> 0,
    copyBytesLo: exports.xyg_wasm_copy_bytes_lo(handle) >>> 0,
    copyBytesHi: exports.xyg_wasm_copy_bytes_hi(handle) >>> 0,
    records: exports.xyg_wasm_last_scene_records(handle) >>> 0,
    styles: exports.xyg_wasm_last_scene_styles(handle) >>> 0,
  };
}
function reply(requestId: number, value: unknown, transfer: Transferable[] = []) {
  scope.postMessage({ requestId, ok: true, value }, transfer);
}
function code(status: number) {
  const entry = Object.entries(XYG_WASM_STATUS).find(([, value]) => value === status);
  return entry ? `XYG_WASM_${entry[0]}` : "XYG_WASM_UNKNOWN_STATUS";
}
function fail(requestId: number, errorCode: string, message: string, status: number | null = null) {
  let diagnostics = null;
  try { if (exports && handle) diagnostics = snapshot(); } catch { /* preserve root error */ }
  scope.postMessage({ requestId, ok: false, error: { code: errorCode, message, status, diagnostics } });
}
function disposeRust() {
  try { if (exports && handle) exports.xyg_wasm_instance_dispose(handle); } catch { /* best effort */ }
  handle = 0; exports = null;
}
function bytes(base64: unknown): Uint8Array {
  if (typeof base64 !== "string" || !base64.length) throw new TypeError("inline WASM base64 is required");
  const binary = atob(base64);
  const out = new Uint8Array(binary.length);
  for (let index = 0; index < binary.length; index++) out[index] = binary.charCodeAt(index);
  return out;
}
/** Fail-closed init error with a stable code (spec/api/browser-wasm.md). */
class InlineInitError extends Error {
  constructor(readonly code: string, message: string) { super(message); }
}
// #1131: the inline module ships gzip-compressed. Inflate it with the platform
// DecompressionStream (no network, no CSP change), then verify the exact
// uncompressed length and — where SubtleCrypto exists — the SHA-256 that the
// packager, manifest and xyg-wasm.wasm share. gzip's own CRC-32/ISIZE trailer
// is always checked by the stream. There is no uncompressed fallback.
async function inflate(message: any): Promise<ArrayBuffer> {
  if (message.encoding !== "gzip") throw new InlineInitError("XYG_WASM_INIT_FAILED", "inline WASM must be the generated gzip artifact");
  const expectedBytes = Number(message.bytes);
  if (!Number.isInteger(expectedBytes) || expectedBytes <= 0) throw new InlineInitError("XYG_WASM_INIT_FAILED", "inline WASM byte length is missing");
  if (typeof DecompressionStream !== "function") {
    throw new InlineInitError("XYG_WASM_DECOMPRESSION_UNAVAILABLE", "this browser lacks DecompressionStream(\"gzip\"); the inline Rust/WASM module cannot be loaded");
  }
  // A notebook widget posts the gzip bytes it received over its binary comm;
  // a self-contained document posts its embedded base64. Both inflate here.
  const compressed = message.gzip instanceof ArrayBuffer && message.gzip.byteLength > 0
    ? new Uint8Array(message.gzip) : bytes(message.base64);
  const stream = new Blob([compressed as BlobPart]).stream().pipeThrough(new DecompressionStream("gzip"));
  const module = await new Response(stream).arrayBuffer();
  if (module.byteLength !== expectedBytes) throw new InlineInitError("XYG_WASM_INIT_FAILED", "inline WASM length does not match its manifest");
  const subtle = (globalThis as { crypto?: Crypto }).crypto?.subtle;
  if (subtle) {
    const digest = Array.from(new Uint8Array(await subtle.digest("SHA-256", module)), (byte) => byte.toString(16).padStart(2, "0")).join("");
    if (digest !== message.sha256) throw new InlineInitError("XYG_WASM_INIT_FAILED", "inline WASM sha256 does not match its manifest");
  }
  return module;
}
async function initialize(message: any) {
  if (lifecycle !== "idle") return fail(message.requestId, "XYG_WASM_ALREADY_INITIALIZED", "worker cannot be reinitialized");
  lifecycle = "initializing";
  try {
    const module = await WebAssembly.compile(await inflate(message));
    if (WebAssembly.Module.imports(module).length) throw new Error("XYG WASM module must not request ambient imports");
    const bound = bindXygWasmExports(await WebAssembly.instantiate(module, {}));
    const budget = Number(message.maxArenaBytes);
    if (bound.xyg_wasm_abi_version() !== Number(message.expectedAbiVersion)
      || bound.xyg_wasm_scene_version() !== Number(message.expectedSceneVersion)
      || bound.xyg_wasm_default_palette_version() !== XYG_WASM_DEFAULT_PALETTE_VERSION
      || bound.xyg_wasm_default_palette_rows() !== XYG_WASM_DEFAULT_PALETTE_ROWS) throw new Error("XYG WASM, canonical scene, or default palette contract is incompatible");
    if (!Number.isInteger(budget) || budget <= 0 || budget > bound.xyg_wasm_max_arena_bytes()) throw new Error("maxArenaBytes exceeds the Rust adapter bound");
    const created = bound.xyg_wasm_instance_new(budget) >>> 0;
    if (!created) throw new Error("XYG WASM instance budget is exhausted");
    evidenceCapability = typeof message.evidenceCapability === "string" && message.evidenceCapability.length >= 24
      ? message.evidenceCapability : null;
    exports = bound; handle = created; maxArenaBytes = budget; lifecycle = "initialized";
    reply(message.requestId, snapshot());
  } catch (cause) {
    lifecycle = "failed"; disposeRust();
    fail(message.requestId, cause instanceof InlineInitError ? cause.code : "XYG_WASM_INIT_FAILED", cause instanceof Error ? cause.message : "WASM initialization failed");
  }
}
function finish(message: any, status: number) {
  if (!exports || !handle) return;
  active = null; queued.delete(message.requestId);
  if (status !== XYG_WASM_STATUS.OK) return fail(message.requestId, code(status), readXygWasmError(exports, handle), status);
  try {
    const pointer = exports.xyg_wasm_output_ptr(handle) >>> 0;
    const length = exports.xyg_wasm_output_len(handle) >>> 0;
    if (!pointer || !length || pointer + length > exports.memory.buffer.byteLength) throw new Error("Rust aggregate output returned an invalid range");
    const aggregate = new Uint8Array(exports.memory.buffer, pointer, length).slice().buffer;
    exports.xyg_wasm_arena_resize(handle, 0);
    reply(message.requestId, { sequence: Number(message.sequence), ...snapshot(), arenaBytes: 0, aggregate }, [aggregate]);
  } catch (cause) {
    lifecycle = "failed"; disposeRust();
    fail(message.requestId, "XYG_WASM_TRAP", cause instanceof Error ? cause.message : "WASM aggregate checkpoint trapped");
  }
}
function step(message: any) {
  if (!exports || !handle || lifecycle !== "initialized") return;
  try {
    const status = exports.xyg_wasm_aggregate_step(handle, Number(message.sequence), XYG_WASM_AGGREGATE_CHECKPOINT_POINTS);
    if (status === XYG_WASM_STATUS.PENDING) {
      const timer = setTimeout(() => step(message), 0) as unknown as number;
      active = { requestId: message.requestId, sequence: Number(message.sequence), timer }; return;
    }
    finish(message, status);
  } catch (cause) {
    active = null; queued.delete(message.requestId); lifecycle = "failed"; disposeRust();
    fail(message.requestId, "XYG_WASM_TRAP", cause instanceof Error ? cause.message : "WASM aggregate checkpoint trapped");
  }
}
function aggregate(message: any) {
  if (!exports || !handle || lifecycle !== "initialized") return fail(message.requestId, "XYG_WASM_NOT_READY", "worker is not initialized");
  const input = message.request;
  if (!(input instanceof ArrayBuffer) || !input.byteLength || input.byteLength > maxArenaBytes) return fail(message.requestId, "XYG_WASM_INVALID_ARGUMENT", "aggregate request must be a bounded ArrayBuffer", XYG_WASM_STATUS.INVALID_ARGUMENT);
  if (input.byteLength * XYG_WASM_AGGREGATE_REQUEST_COPY_FACTOR > maxArenaBytes) return fail(message.requestId, "XYG_WASM_RESOURCE_LIMIT", "aggregate request copies exceed the instance operation budget", XYG_WASM_STATUS.RESOURCE_LIMIT);
  try {
    const resized = exports.xyg_wasm_arena_resize(handle, input.byteLength);
    if (resized !== XYG_WASM_STATUS.OK) return fail(message.requestId, code(resized), readXygWasmError(exports, handle), resized);
    const pointer = exports.xyg_wasm_arena_ptr(handle) >>> 0;
    if (!pointer || pointer + input.byteLength > exports.memory.buffer.byteLength) throw new Error("Rust staging arena returned an invalid range");
    new Uint8Array(exports.memory.buffer, pointer, input.byteLength).set(new Uint8Array(input));
    const status = exports.xyg_wasm_aggregate_bin2d(handle, Number(message.sequence), 0, input.byteLength);
    if (status === XYG_WASM_STATUS.PENDING) {
      const timer = setTimeout(() => step(message), 0) as unknown as number;
      active = { requestId: message.requestId, sequence: Number(message.sequence), timer }; queued.set(message.requestId, timer); return;
    }
    finish(message, status);
  } catch (cause) { lifecycle = "failed"; disposeRust(); fail(message.requestId, "XYG_WASM_TRAP", cause instanceof Error ? cause.message : "WASM aggregate trapped"); }
}
// Tick-only lane (#1123): the same atomic XYTK -> XYTO resolver as the hosted
// module worker, so a self-contained document paints Rust-owned ticks without
// a sibling asset. The page lends one tick worker to every chart (a facet grid
// mounts each panel's first request in one burst), and each attachment keeps at
// most one request in flight, so admission is bounded per chart rather than by
// the module worker's per-chart count of 8. A tick would wait if an aggregate
// held the staging arena between checkpoints; density uses its own workers.
const MAX_RETAINED_TICK_REQUESTS = 1024;
const tickQueue: any[] = [];
let activeTick: { requestId: number; sequence: number; timer: number } | null = null;
let tickSequenceWatermark = 0;
let retainedTickBytes = 0;
function startNextTick() {
  if (activeTick) return;
  if (lifecycle === "failed" || lifecycle === "disposed") return rejectTicks("XYG_WASM_NOT_READY", "worker is not initialized");
  if (lifecycle !== "initialized") return;
  const message = tickQueue.shift();
  if (!message) return;
  activeTick = { requestId: message.requestId, sequence: Number(message.sequence), timer: setTimeout(() => runTicks(message), 0) as unknown as number };
}
function finishTick(message: any) {
  retainedTickBytes = Math.max(0, retainedTickBytes - message.request.byteLength);
  activeTick = null;
  startNextTick();
}
function rejectTicks(errorCode: string, detail: string) {
  const rejected = activeTick ? [activeTick.requestId] : [];
  if (activeTick) clearTimeout(activeTick.timer);
  for (const pending of tickQueue) rejected.push(pending.requestId);
  activeTick = null; tickQueue.length = 0; retainedTickBytes = 0;
  for (const requestId of rejected) fail(requestId, errorCode, detail);
}
function runTicks(message: any) {
  if (!activeTick || activeTick.requestId !== message.requestId) return;
  if (!exports || !handle || lifecycle !== "initialized") {
    finishTick(message);
    return fail(message.requestId, "XYG_WASM_NOT_READY", "worker is not initialized");
  }
  if (active) { activeTick.timer = setTimeout(() => runTicks(message), 0) as unknown as number; return; }
  try {
    let status = exports.xyg_wasm_arena_resize(handle, message.request.byteLength);
    if (status !== XYG_WASM_STATUS.OK) { fail(message.requestId, code(status), readXygWasmError(exports, handle), status); return finishTick(message); }
    const pointer = exports.xyg_wasm_arena_ptr(handle) >>> 0;
    if (!pointer || pointer + message.request.byteLength > exports.memory.buffer.byteLength) throw new Error("Rust tick staging range is invalid");
    new Uint8Array(exports.memory.buffer, pointer, message.request.byteLength).set(new Uint8Array(message.request));
    status = exports.xyg_wasm_ticks_resolve(handle, 0, message.request.byteLength);
    if (status !== XYG_WASM_STATUS.OK) {
      const detail = readXygWasmError(exports, handle);
      exports.xyg_wasm_arena_resize(handle, 0);
      fail(message.requestId, code(status), detail, status);
      return finishTick(message);
    }
    const outputPointer = exports.xyg_wasm_output_ptr(handle) >>> 0;
    const outputLength = exports.xyg_wasm_output_len(handle) >>> 0;
    if (!outputPointer || !outputLength || outputPointer + outputLength > exports.memory.buffer.byteLength) throw new Error("Rust tick output range is invalid");
    const output = new Uint8Array(exports.memory.buffer, outputPointer, outputLength).slice().buffer;
    exports.xyg_wasm_arena_resize(handle, 0);
    reply(message.requestId, output, [output]);
    finishTick(message);
  } catch (cause) {
    lifecycle = "failed";
    rejectTicks("XYG_WASM_TRAP", cause instanceof Error ? cause.message : "WASM tick operation trapped");
    disposeRust();
  }
}
function queueTicks(message: any) {
  const sequence = Number(message.sequence);
  if (!Number.isInteger(sequence) || sequence <= 0 || sequence > 0xffffffff) return fail(message.requestId, "XYG_WASM_INVALID_ARGUMENT", "tick sequence must be a nonzero u32", XYG_WASM_STATUS.INVALID_ARGUMENT);
  if (lifecycle !== "initialized") return fail(message.requestId, "XYG_WASM_NOT_READY", "worker is not initialized");
  const request = message.request;
  if (!(request instanceof ArrayBuffer) || request.byteLength < 32) return fail(message.requestId, "XYG_WASM_INVALID_ARGUMENT", "tick request is not a bounded ArrayBuffer", XYG_WASM_STATUS.INVALID_ARGUMENT);
  if (request.byteLength > maxArenaBytes) return fail(message.requestId, "XYG_WASM_RESOURCE_LIMIT", "tick request exceeds the worker byte budget", XYG_WASM_STATUS.RESOURCE_LIMIT);
  if (new DataView(request).getUint32(12, true) !== sequence) return fail(message.requestId, "XYG_WASM_INVALID_ARGUMENT", "tick request header sequence does not match its envelope", XYG_WASM_STATUS.INVALID_ARGUMENT);
  if (sequence <= tickSequenceWatermark) return fail(message.requestId, "XYG_WASM_STALE_SEQUENCE", "tick request sequence is stale", XYG_WASM_STATUS.STALE_SEQUENCE);
  if (tickQueue.length + (activeTick ? 1 : 0) >= MAX_RETAINED_TICK_REQUESTS || retainedTickBytes + request.byteLength > maxArenaBytes) {
    return fail(message.requestId, "XYG_WASM_RESOURCE_LIMIT", "pending tick requests exceed the worker queue bound", XYG_WASM_STATUS.RESOURCE_LIMIT);
  }
  tickSequenceWatermark = sequence;
  retainedTickBytes += request.byteLength;
  tickQueue.push(message);
  startNextTick();
}
function cancelTicks(message: any) {
  const sequence = Number(message.sequence);
  if (activeTick?.requestId === message.requestId && activeTick.sequence === sequence) {
    clearTimeout(activeTick.timer);
    retainedTickBytes = 0; activeTick = null;
    for (const pending of tickQueue) retainedTickBytes += pending.request.byteLength;
    return startNextTick();
  }
  const index = tickQueue.findIndex((pending) => pending.requestId === message.requestId && Number(pending.sequence) === sequence);
  if (index >= 0) retainedTickBytes = Math.max(0, retainedTickBytes - tickQueue.splice(index, 1)[0].request.byteLength);
}
function evidenceLifecycle(message: any) {
  if (!evidenceCapability || message.capability !== evidenceCapability) {
    return fail(message.requestId, "XYG_WASM_EVIDENCE_DISABLED", "lifecycle evidence is not enabled");
  }
  if (message.action === "malformed") {
    // Exercise Rust validation while retaining the initialized instance so the
    // following valid viewport proves malformed-input recovery.
    if (!exports || !handle) return fail(message.requestId, "XYG_WASM_NOT_READY", "worker is not initialized");
    // Sequence zero is rejected by Rust before it can advance the resumable
    // operation watermark, so the following normal viewport proves recovery.
    const status = exports.xyg_wasm_aggregate_bin2d(handle, 0, 0, 0);
    return fail(message.requestId, code(status), readXygWasmError(exports, handle), status);
  }
  if (message.action === "resource") {
    // Exercise the same stable resource-limit transport boundary without
    // changing the live instance. A subsequent viewport proves that a refused
    // request neither leaks nor poisons the bounded density lifecycle.
    return fail(message.requestId, "XYG_WASM_RESOURCE_LIMIT", "aggregate request exceeds the instance operation budget", XYG_WASM_STATUS.RESOURCE_LIMIT);
  }
  if (message.action === "trap") {
    // Deliberately take the same WebAssembly-error path as a Rust trap. This
    // capability-gated hook exists solely in the generated evidence worker.
    try { throw new WebAssembly.RuntimeError("evidence-injected Rust/WASM trap"); }
    catch (cause) {
      lifecycle = "failed"; disposeRust();
      return fail(message.requestId, "XYG_WASM_TRAP", cause instanceof Error ? cause.message : "WASM aggregate trapped");
    }
  }
  return fail(message.requestId, "XYG_WASM_INVALID_ARGUMENT", "unknown lifecycle evidence action");
}
scope.onmessage = (event: MessageEvent<any>) => {
  const message = event.data;
  if (message?.type === "init") { void initialize(message); return; }
  if (message?.type === "aggregate.bin2d") {
    const sequence = Number(message.sequence);
    if (!Number.isInteger(sequence) || sequence <= 0 || sequence > 0xffffffff) return fail(message.requestId, "XYG_WASM_INVALID_ARGUMENT", "sequence must be a nonzero u32", XYG_WASM_STATUS.INVALID_ARGUMENT);
    if (sequence <= sequenceWatermark) return fail(message.requestId, "XYG_WASM_STALE_SEQUENCE", "request sequence is stale", XYG_WASM_STATUS.STALE_SEQUENCE);
    sequenceWatermark = sequence; aggregate(message); return;
  }
  if (message?.type === "frozen_graph.command") {
    if (!exports || !handle || lifecycle !== "initialized") return fail(message.requestId, "XYG_WASM_NOT_READY", "worker is not initialized");
    if (active || queued.size) return fail(message.requestId, "XYG_WASM_BUSY", "Frozen export requires a drained Worker");
    try {
      const result = executeFrozenGraph(exports, handle, message.command, maxArenaBytes);
      if (result.status !== XYG_WASM_STATUS.OK) fail(message.requestId, code(result.status), result.detail!, result.status);
      else reply(message.requestId, result.response!, [result.response!]);
    } catch (cause) { lifecycle = "failed"; disposeRust(); fail(message.requestId, "XYG_WASM_TRAP", cause instanceof Error ? cause.message : "WASM frozen graph command trapped"); }
    return;
  }
  if (message?.type === "ticks.resolve") { queueTicks(message); return; }
  if (message?.type === "ticks.cancel") { cancelTicks(message); return; }
  if (message?.type === "evidence.lifecycle") { evidenceLifecycle(message); return; }
  if (message?.type === "diagnostics") { try { reply(message.requestId, snapshot()); } catch (cause) { fail(message.requestId, "XYG_WASM_NOT_READY", cause instanceof Error ? cause.message : "worker is not initialized"); } return; }
  if (message?.type === "cancel") {
    const timer = queued.get(message.requestId); if (timer !== undefined) { clearTimeout(timer); queued.delete(message.requestId); }
    try {
      if (exports && handle) exports.xyg_wasm_cancel(handle, Number(message.sequence));
      if (active?.requestId === message.requestId && exports && handle) { clearTimeout(active.timer); exports.xyg_wasm_aggregate_step(handle, Number(message.sequence), 1); active = null; }
    } catch (cause) { lifecycle = "failed"; disposeRust(); fail(message.requestId, "XYG_WASM_TRAP", cause instanceof Error ? cause.message : "WASM cancellation trapped"); }
    return;
  }
  if (message?.type === "dispose") { lifecycle = "disposed"; for (const timer of queued.values()) clearTimeout(timer); if (active) clearTimeout(active.timer); rejectTicks("XYG_WASM_DISPOSED", "worker was disposed"); queued.clear(); active = null; disposeRust(); reply(message.requestId, null); scope.close(); }
};
