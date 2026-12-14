// #1131 size profile without twiggy (crates.io is unreachable here): parse a
// pre-Binaryen xyg_wasm.wasm that keeps its `name` section (the wasm32 rustflags
// set strip=none) and attribute code-body bytes to sections, mangled-name
// groups, the largest functions, and coarse categories.
// Usage: node size-profile.mjs target/wasm32-unknown-unknown/release/xyg_wasm.wasm
import {readFileSync} from "node:fs";
const b = readFileSync(process.argv[2]);
let o = 8;
const u = () => { let r = 0, s = 0; for (;;) { const x = b[o++]; r += (x & 0x7f) * 2 ** s; if (!(x & 0x80)) return r; s += 7; } };
let imports = 0; const sections = {}; const bodies = []; const names = new Map(); let data = 0;
while (o < b.length) {
  const id = b[o++]; const size = u(); const end = o + size;
  let label = id;
  if (id === 0) { const start = o; const n = u(); const nm = b.subarray(o, o + n).toString(); o += n; label = "custom:" + nm;
    if (nm === "name") { while (o < end) { const sid = b[o++]; const ss = u(); const se = o + ss; if (sid === 1) { const c = u(); for (let i = 0; i < c; i++) { const idx = u(); const l = u(); names.set(idx, b.subarray(o, o + l).toString()); o += l; } } o = se; } } }
  else if (id === 2) { const c = u(); for (let i = 0; i < c; i++) { o += u(); o += u(); const k = b[o++]; if (k === 0) { u(); imports++; } else throw 1; } }
  else if (id === 10) { const c = u(); for (let i = 0; i < c; i++) { const sz = u(); bodies.push(sz); o += sz; } }
  sections[label] = (sections[label] || 0) + size; o = end;
}
console.log(JSON.stringify(sections));
const rows = bodies.map((sz, i) => [names.get(i + imports) || `f${i}`, sz]);
rows.sort((a, b) => b[1] - a[1]);
const group = {};
for (const [n, sz] of rows) {
  let g = n.replace(/^<|^_<|^\{.*?\}/,"");
  const m = g.match(/^(?:<)?([a-z0-9_]+)::([a-z0-9_]+)/); g = m ? m[1] + "::" + m[2] : g.slice(0, 30);
  group[g] = (group[g] || 0) + sz;
}
console.log("total code", bodies.reduce((a, c) => a + c, 0), "functions", bodies.length);
console.log("TOP GROUPS"); for (const [g, s] of Object.entries(group).sort((a, b) => b[1] - a[1]).slice(0, 45)) console.log(s, g);
console.log("TOP FUNCS"); for (const [n, s] of rows.slice(0, 25)) console.log(s, n.slice(0, 140));
const fmt = rows.filter(([n]) => /core::fmt|alloc::fmt|panicking|core::panic|std::panic/.test(n)).reduce((a, [, s]) => a + s, 0);
console.log("fmt/panic code", fmt);
const cats = {png: /png|fdeflate|crc32|adler|deflate/i, raster: /raster/i, graph: /graphforge|graph_style|10xyg_engine5graph|temporal_graph/, geo: /geo_/, fmt: /fmt/, sort: /slice4sort/, scene: /5scene/, ticks: /tick/i, aggregate: /aggregat|bin2d|density/i, filter: /filter/};
const tot = {}; for (const [n, s] of rows) for (const [k, re] of Object.entries(cats)) if (re.test(n)) tot[k] = (tot[k] || 0) + s;
console.log(JSON.stringify(tot));
