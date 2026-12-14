#!/usr/bin/env node
// Inline Rust/WASM size + latency evidence for #1131.
//
// Usage: node spec/performance/inline-wasm-size-2026-12-14/measure.mjs \
//          --label after --out spec/performance/inline-wasm-size-2026-12-14/after.json
//
// Measures the packaged artifact currently in python/xyg/static (sizes, gzip),
// the 500-point line / scatter / density `to_html()` byte counts, and, in
// headless Chromium over file: under each document's own offline CSP:
//   * page load -> first Rust `ticks_ready` (ms),
//   * cold classic-worker boot (decode [+ decompress] + compile + instantiate),
//     replaying the exact init message the client posted,
//   * `ticks.resolve` round trips (the client's own captured request bytes),
//   * `aggregate.bin2d` round trips for a 200k-point density chart (the
//     client's captured request) and a synthetic 1M-point 512x512 XYAG.
// The probe only observes messages; it never changes product policy.
import { spawnSync } from "node:child_process";
import { mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";
import { gzipSync } from "node:zlib";
import { chromium } from "playwright";

const root = fileURLToPath(new URL("../../..", import.meta.url));
const args = Object.fromEntries(process.argv.slice(2).reduce((pairs, value, index, all) =>
  index % 2 === 0 ? [...pairs, [value.replace(/^--/, ""), all[index + 1]]] : pairs, []));
const label = args.label ?? "current";
const runs = Number(args.runs ?? 7);
const boots = Number(args.boots ?? 5);
const tickRepeats = Number(args.ticks ?? 200);
const aggregateRepeats = Number(args.aggregates ?? 30);
const syntheticRepeats = Number(args.synthetic ?? 10);
const static_ = join(root, "python", "xyg", "static");
const wasm = readFileSync(join(static_, "xyg-wasm.wasm"));
const inline = readFileSync(join(static_, "xyg-wasm-inline.js"));
const directory = mkdtempSync(join(tmpdir(), "xyg-inline-size-"));
const python = process.env.XYG_PYTHON || join(root, ".venv", "bin", "python");
const generated = spawnSync(python, ["-c", `
import json, sys
from pathlib import Path
import numpy as np
import xyg
out = Path(sys.argv[1])
x = np.linspace(0.0, 10.0, 500)
y = np.sin(x)
docs = {
  "line500": xyg.line_chart(xyg.line(x, y), width=480, height=320),
  "scatter500": xyg.scatter_chart(xyg.scatter(x, y), width=480, height=320),
  "density500": xyg.scatter_chart(xyg.scatter(x, y, density=True), width=480, height=320),
}
n = 200_000
dx = np.arange(n, dtype=float) % 997
dy = (np.arange(n, dtype=float) * 37) % 991
docs["density200k"] = xyg.scatter_chart(xyg.scatter(dx, dy, density=True), width=480, height=320)
sizes = {}
for name, chart in docs.items():
    html = chart.to_html()
    (out / f"{name}.html").write_text(html, encoding="utf-8")
    sizes[name] = len(html.encode("utf-8"))
print(json.dumps(sizes))
`, directory], { cwd: root, encoding: "utf8", env: { ...process.env, PYTHONPATH: join(root, "python") } });
if (generated.status !== 0) throw new Error(`to_html generation failed:\n${generated.stdout}\n${generated.stderr}`);
const htmlBytes = JSON.parse(generated.stdout.trim().split("\n").pop());

// Installed before the document runs. Observes Worker traffic only.
const probe = () => {
  const NativeWorker = window.Worker;
  const bench = window.__xygBench = { log: [], init: null, tick: null, aggregate: null, ready: null };
  window.__xygStandaloneObserver = (event) => {
    if (event?.phase === "ticks_ready" && bench.ready == null) bench.ready = performance.now();
    if (event?.phase === "ticks_error") bench.error = event.code;
  };
  window.Worker = class extends NativeWorker {
    constructor(...rest) {
      super(...rest);
      const pending = new Map();
      this.addEventListener("message", (event) => {
        const entry = pending.get(event.data?.requestId);
        if (!entry) return;
        pending.delete(event.data.requestId);
        bench.log.push({ type: entry.type, ms: performance.now() - entry.at, ok: !!event.data.ok });
      });
      const post = this.postMessage.bind(this);
      this.postMessage = (message, transfer) => {
        if (message && typeof message.type === "string") {
          pending.set(message.requestId, { type: message.type, at: performance.now() });
          if (message.type === "init" && !bench.init) bench.init = { ...message };
          if (message.type === "ticks.resolve" && !bench.tick) bench.tick = message.request.slice(0);
          if (message.type === "aggregate.bin2d" && !bench.aggregate) bench.aggregate = { ...message, request: message.request.slice(0) };
        }
        return post(message, transfer);
      };
    }
  };
};

// Runs in the page after the client finished: fresh classic workers from the
// same embedded artifact, booted with the client's own init message.
const replay = async ({ boots, tickRepeats, aggregateRepeats, syntheticRepeats, wantAggregate }) => {
  const bench = window.__xygBench;
  const source = globalThis.__xygInlineWasm.classicWorkerSource;
  const url = URL.createObjectURL(new Blob([source], { type: "application/javascript" }));
  const NativeWorker = Object.getPrototypeOf(window.Worker);
  const call = (worker, message, transfer = []) => new Promise((resolve, reject) => {
    const timer = setTimeout(() => reject(new Error(`timeout ${message.type}`)), 20000);
    const listener = (event) => {
      if (event.data?.requestId !== message.requestId || event.data.progress) return;
      clearTimeout(timer); worker.removeEventListener("message", listener); resolve(event.data);
    };
    worker.addEventListener("message", listener);
    worker.postMessage(message, transfer);
  });
  const bootMs = [];
  let worker = null;
  for (let index = 0; index < boots; index++) {
    worker?.terminate();
    worker = new NativeWorker(url);
    const started = performance.now();
    const reply = await call(worker, { ...bench.init, requestId: 1 });
    if (!reply.ok) throw new Error(`replayed init failed: ${JSON.stringify(reply.error)}`);
    bootMs.push(performance.now() - started);
  }
  const tickMs = [];
  for (let index = 1; index <= tickRepeats; index++) {
    const request = bench.tick.slice(0);
    const sequence = 1000 + index;
    new DataView(request).setUint32(12, sequence, true);
    const started = performance.now();
    const reply = await call(worker, { type: "ticks.resolve", requestId: 10 + index, sequence, request }, [request]);
    if (!reply.ok) throw new Error(`tick replay failed: ${JSON.stringify(reply.error)}`);
    tickMs.push(performance.now() - started);
  }
  const aggregateMs = [];
  if (wantAggregate) {
    for (let index = 1; index <= aggregateRepeats; index++) {
      const request = bench.aggregate.request.slice(0);
      const started = performance.now();
      const reply = await call(worker, { ...bench.aggregate, requestId: 100000 + index, sequence: 1000 + index, request }, [request]);
      if (!reply.ok) throw new Error(`aggregate replay failed: ${JSON.stringify(reply.error)}`);
      aggregateMs.push(performance.now() - started);
    }
  }
  // Compute-bound kernel: a synthetic 1M-point XYAG binned to 512x512 on a
  // fresh worker with a 64 MiB arena (same Rust aggregate path as density).
  worker.terminate();
  worker = new NativeWorker(url);
  const booted = await call(worker, { ...bench.init, requestId: 1, maxArenaBytes: 64 * 1024 * 1024 });
  if (!booted.ok) throw new Error(`synthetic boot failed: ${JSON.stringify(booted.error)}`);
  const points = 1_000_000;
  const synthetic = () => {
    const bytes = new Uint8Array(64 + points * 16), view = new DataView(bytes.buffer);
    bytes.set([88, 89, 65, 71]); view.setUint32(4, 1, true); view.setUint32(8, 64, true);
    view.setUint32(16, points, true); view.setUint32(20, 512, true); view.setUint32(24, 512, true);
    view.setFloat64(32, 0, true); view.setFloat64(40, 4, true); view.setFloat64(48, 0, true); view.setFloat64(56, 4, true);
    const values = new Float64Array(bytes.buffer, 64, points * 2);
    for (let i = 0; i < values.length; i++) values[i] = ((i * 0.6180339887) % 1) * 4;
    return bytes.buffer;
  };
  const syntheticAggregateMs = [];
  for (let index = 1; index <= syntheticRepeats; index++) {
    const request = synthetic();
    const started = performance.now();
    const reply = await call(worker, { type: "aggregate.bin2d", requestId: 200000 + index, sequence: index, request }, [request]);
    if (!reply.ok) throw new Error(`synthetic aggregate failed: ${JSON.stringify(reply.error)}`);
    syntheticAggregateMs.push(performance.now() - started);
  }
  worker.terminate(); URL.revokeObjectURL(url);
  return { bootMs, tickMs, aggregateMs, syntheticAggregateMs, tickRequestBytes: bench.tick.byteLength,
    aggregateRequestBytes: bench.aggregate?.request.byteLength ?? 0 };
};

const median = (values) => { const s = [...values].sort((a, b) => a - b); const m = s.length >> 1; return s.length ? (s.length % 2 ? s[m] : (s[m - 1] + s[m]) / 2) : null; };
const p95 = (values) => { const s = [...values].sort((a, b) => a - b); return s.length ? s[Math.min(s.length - 1, Math.ceil(s.length * 0.95) - 1)] : null; };
const executablePath = process.env.XYG_CHROMIUM || process.env.XYG_TEST_CHROMIUM || undefined;
const browser = await chromium.launch({ headless: true, ...(executablePath ? { executablePath } : {}) });
const timing = {};
try {
  for (const name of ["line500", "density200k"]) {
    const samples = [];
    for (let run = 0; run < runs; run++) {
      const context = await browser.newContext();
      await context.addInitScript(probe);
      const page = await context.newPage();
      const errors = [];
      page.on("pageerror", (error) => errors.push(String(error)));
      await page.goto(pathToFileURL(join(directory, `${name}.html`)).href);
      await page.waitForFunction(() => {
        const bench = window.__xygBench;
        return bench && (bench.error || (bench.ready != null && bench.tick && bench.init));
      }, null, { timeout: 30000 });
      const wantAggregate = name.startsWith("density");
      if (wantAggregate) await page.waitForFunction(() => window.__xygBench.aggregate, null, { timeout: 30000 });
      const first = await page.evaluate(() => ({ ready: window.__xygBench.ready, error: window.__xygBench.error ?? null,
        log: window.__xygBench.log, initKeys: Object.keys(window.__xygBench.init ?? {}).sort() }));
      if (first.error) throw new Error(`${name}: ticks_error ${first.error}`);
      const replayed = await page.evaluate(replay, { boots, tickRepeats, aggregateRepeats, syntheticRepeats: wantAggregate ? syntheticRepeats : 0, wantAggregate });
      samples.push({ ticksReadyMs: first.ready, clientInitMs: first.log.find((entry) => entry.type === "init")?.ms ?? null,
        initKeys: first.initKeys, pageErrors: errors, ...replayed });
      await context.close();
    }
    const flat = (key) => samples.flatMap((sample) => sample[key]);
    timing[name] = {
      runs,
      ticksReadyMs: { median: median(samples.map((s) => s.ticksReadyMs)), samples: samples.map((s) => s.ticksReadyMs) },
      clientInitMs: { median: median(samples.map((s) => s.clientInitMs)), samples: samples.map((s) => s.clientInitMs) },
      workerBootMs: { median: median(flat("bootMs")), p95: p95(flat("bootMs")), samples: flat("bootMs") },
      tickResolveMs: { median: median(flat("tickMs")), p95: p95(flat("tickMs")), count: flat("tickMs").length },
      aggregateBin2dMs: { median: median(flat("aggregateMs")), p95: p95(flat("aggregateMs")), count: flat("aggregateMs").length },
      syntheticAggregate1MMs: { median: median(flat("syntheticAggregateMs")), p95: p95(flat("syntheticAggregateMs")), count: flat("syntheticAggregateMs").length },
      tickRequestBytes: samples[0].tickRequestBytes,
      aggregateRequestBytes: samples[0].aggregateRequestBytes,
      initMessageKeys: samples[0].initKeys,
      pageErrors: samples.flatMap((sample) => sample.pageErrors),
    };
  }
} finally {
  await browser.close();
  rmSync(directory, { recursive: true, force: true });
}
const browserVersion = executablePath ? spawnSync(executablePath, ["--version"], { encoding: "utf8" }).stdout.trim() : "playwright-default";
const result = {
  schema: "xyg-inline-wasm-size-v1",
  label,
  environment: { node: process.version, browser: browserVersion, platform: `${process.platform}-${process.arch}` },
  artifact: {
    wasmBytes: wasm.length,
    wasmGzip9Bytes: gzipSync(wasm, { level: 9 }).length,
    inlineJsBytes: inline.length,
    inlineJsGzip9Bytes: gzipSync(inline, { level: 9 }).length,
  },
  toHtmlBytes: htmlBytes,
  timing,
};
const text = `${JSON.stringify(result, null, 2)}\n`;
if (args.out) writeFileSync(args.out, text);
process.stdout.write(text);
