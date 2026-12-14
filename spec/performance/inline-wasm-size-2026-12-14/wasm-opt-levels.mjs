// #1131 lever probe: run pinned Binaryen at the given level(s) on a raw
// xyg_wasm.wasm and print raw / gzip / deflate-raw sizes as one JSON line.
// Usage: ROOT=$PWD node wasm-opt-levels.mjs <raw.wasm> -O3|-Oz|-Os
// Writes the optimized module next to the input (<input>.<flags>.opt).
import {execFileSync} from "node:child_process";
import {readFileSync, writeFileSync} from "node:fs";
import {gzipSync, deflateRawSync, constants} from "node:zlib";
const root = process.env.ROOT;
const [input, ...flags] = process.argv.slice(2);
const out = input + "." + flags.join("_").replace(/[^A-Za-z0-9_]/g, "") + ".opt";
execFileSync(process.execPath, [root + "/node_modules/binaryen/bin/wasm-opt", input, ...flags, "--all-features", "--reorder-functions-by-name", "--strip-debug", "-o", out]);
const b = readFileSync(out);
console.log(JSON.stringify({input: input.split("/").pop(), flags: flags.join(" "), raw: b.length, gzip6: gzipSync(b).length, gzip9: gzipSync(b, {level: 9}).length, deflateRaw9: deflateRawSync(b, {level: 9}).length, base64_gzip9: Math.ceil(gzipSync(b,{level:9}).length/3)*4}));
