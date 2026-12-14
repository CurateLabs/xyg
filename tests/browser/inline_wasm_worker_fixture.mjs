// Classic-worker contract fixture: usable from a self-contained file: export
// under worker-src blob:, without fetch(), importScripts(), or module URLs.
// `versions` is spec/wasm/abi.json's { abi_version, scene_version }.
export async function verifyInlineWasmWorker(inline, versions) {
  if (!inline?.base64 || inline?.encoding !== "gzip" || !inline?.classicWorkerSource) throw new Error("inline WASM artifact missing");
  if (/\bfetch\s*\(|importScripts\s*\(|import\.meta|type:\s*["']module/.test(inline.classicWorkerSource)) {
    throw new Error("inline WASM classic worker is not offline-safe");
  }
  const url = URL.createObjectURL(new Blob([inline.classicWorkerSource], { type: "application/javascript" }));
  const worker = new Worker(url);
  try {
    const reply = await new Promise((resolve) => {
      worker.onmessage = (event) => resolve(event.data);
      const { base64, encoding, bytes, sha256 } = inline;
      worker.postMessage({ type: "init", requestId: 1, base64, encoding, bytes, sha256, maxArenaBytes: 1 << 20,
        expectedAbiVersion: versions.abi_version, expectedSceneVersion: versions.scene_version });
    });
    if (!reply?.ok) throw new Error("inline WASM compile failed");
  } finally { worker.terminate(); URL.revokeObjectURL(url); }
}
