# XYG

A high-performance charting engine. The authoritative design is
`spec/design-dossier.md` — **read the relevant § before changing behavior**;
code comments cite dossier sections (e.g. §16 = deep-zoom re-centering).

The entire `spec/` directory is the source of truth for intended behavior,
architecture, compatibility, benchmarks, release readiness, and contributor
contracts. Keep it current with every relevant code, configuration, build, and
release change. A change is incomplete while its affected specification is
missing, stale, or inconsistent with the implementation; resolve discrepancies
instead of treating the implementation alone as authoritative.

## Product North Star

XYG is being built to outperform every competing charting library and become
the best overall charting system for Python. That goal spans every chart type
and every data scale, from a handful of values to billions of rows, across the
two dimensions users should not have to trade off: performance and
customization.

Treat every competitor lead as a concrete product gap. Work that affects a
user-visible capability should:

- compare XYG with the relevant leaders, including Matplotlib, Seaborn, Plotly,
  Bokeh, Altair, Datashader, HoloViews/hvPlot, and emerging alternatives;
- add or extend reproducible evidence across small, medium, large, and massive
  data, covering startup, build and render time, interaction, memory, payload
  and export size, and multi-chart applications where applicable;
- update the capability matrix and visual examples when the improvement is
  about chart breadth or customization rather than timing; and
- commit the environment, raw results, output contracts, and reproduction
  commands needed to inspect the win and catch regressions.

The goal is not to win one large-scatter benchmark. XYG should become the
library users choose for ordinary charts, massive data, every chart family,
notebooks, applications, static output, performance, and complete design
control.

## Layout

- `crates/xyg-engine/` — safe Rust algorithms and deterministic product policy
  (column/LOD/geometry/graph/raster). **Minimal external crates**; `png` lives
  beside rasterization. `crates/xyg-core/` is the C ABI cdylib (`libxyg_core`).
  One cdylib per platform serves every CPython version. Caveat: crates.io is
  unreachable from the dev sandbox, so a required crate must be vendored
  (`cargo vendor`) or the sandbox loses the ability to build/test the core;
  prefer feature-gated optional deps. On any signature change, bump
  `ABI_VERSION` in `crates/xyg-core/src/lib.rs` and run
  `python3 scripts/gen_abi_manifest.py --write`; never edit generated Python,
  Node, C-header, or JSON ABI declarations by hand.
- `python/xyg/` — package. `_native.py` (ctypes) binds the required
  Rust core; there is no NumPy fallback — `kernels.py` raises a clear
  ImportError if the native core can't load. `components.py`
  is the declarative composition API (`scatter_chart`/`line_chart` + marks/
  axes) — the **only public chart-building surface**; keep it dependency-free
  (no web-framework import). `_figure.py` is the internal scene/engine object
  (`Figure`) that composed charts compile to via `Chart.figure()`; it is not
  exported from `xyg` (only `Selection` is public from it).
  `marks.py` is the declarative mark core: the single implementation of every
  chart kind, bound onto the internal `Figure` (one body, one signature, one
  set of defaults — parity is identity, not convention).
  `channels.py` resolves scatter color/size encodings. `channel.py` (singular)
  is the transport-agnostic message dispatcher (widget comm and application-host routes) — it must never import the widget stack.
- `python/xyg/pyplot/` — the matplotlib shim, fully contained
  (one-way dependency onto the public composition API; guardrails in
  `tests/pyplot/test_boundaries.py`). Corpus-defined compatibility:
  `tests/pyplot/corpus/` + `spec/matplotlib/compat.md`.
- `examples/streamlit/` and `examples/vanilla-ts/` — repository-only application
  consumers. Streamlit embeds HTML snapshots and has no Python callback bridge;
  Node/vanilla TypeScript exercises the shared live browser boundary. Framework
  support and coverage: `spec/design/application-consumers.md`. No Reflex adapter
  namespace, dependency extra, or compatibility shim ships.

- `packages/xy-node/` — Node host bindings (`@curatelabs/xyg-node`; koffi → same Rust C ABI). Covers
  server-side Node and VS Code extensions (VS Code is a consumer of these
  bindings, not a separate stack). Thin TypedArray loaders only; no
  browser-only APIs. `toHtml()` inlines the host-neutral paint client, not
  `python/xyg/static`. See `spec/design/host-parity.md` §0.
- `js/src/*.ts` — the **browser client** as TypeScript ES modules (one module
  per former concat part; `60_entries.ts` is the entry and the only public
  export surface). WebGL2 paint/pick/gestures only — draws §29 buffers from
  any host; does not reimplement layout/LOD/encode on the product path and
  must not import `koffi` / `node:fs`. `node js/build.mjs` typechecks
  (`js/tsconfig.json`), lints the shaders, and has vite bundle + minify into
  the host-neutral `@curatelabs/xyg` artifact
  (`packages/xy-client/dist/index.js` ESM + `standalone.js` IIFE `window.xy`),
  then **copies** those files into `python/xyg/static/` so notebooks /
  `to_html()` / application embeds stay Node-free. Bundles are a **generated artifact,
  git-ignored, not committed** (§33): `hatch_build.py` builds them and
  force-includes them into the wheel/sdist at packaging time (exactly as it
  does the Rust core), so published Python distributions carry the copy
  prebuilt. From a source checkout run `npm ci && node js/build.mjs` once so
  the widget, HTML export, Node `toHtml`, and tests have the bundles on disk.
  npm publish of `@curatelabs/xyg` waits on #13. npm devDependencies
  (vite/typescript/playwright, pinned in `package-lock.json`) are
  build/test-time only — the shipped client stays runtime-dependency-free.
- `tests/`, `scripts/bench.py` (§12 harness), `scripts/smoke_render.py`
  (headless Chromium pixel probe).

## Commands

```bash
cargo test --workspace && cargo build --release   # core (`libxyg_core`)
npm ci                                # once per checkout: vite + tsc toolchain
npm ci --prefix packages/xy-node      # koffi Node host (root npm ci does not install it)
node js/build.mjs                     # typecheck + regenerate minified static/ after JS edits
python3 scripts/abi_smoke.py          # C-ABI seam, stdlib only (no PyPI needed)
python3 scripts/render_smoke_nonumpy.py  # WebGL2 render path in headless Chromium
python3 scripts/append_stream_smoke.py   # streaming-append tail uploads + coalesced refines
uv sync --group dev
uv run pytest                         # native core required (no fallback)
uv run python scripts/consumer_apps_smoke.py --chromium /usr/bin/google-chrome-stable
uv run ruff check . && uv run ruff format . && uv run ty check
uv run python scripts/bench.py        # §12 benchmark harness
python3 scripts/bench_scatter_native.py --render   # XYG scatter, no deps
uv run python scripts/bench_vs.py     # three-way vs plotly/matplotlib (needs both)
```

Tests run locally, before the push. CI runs only `make check-static`, so nothing on
CI repeats them. Install the hooks once with `make hooks`; `git push` then runs
`scripts/pre-push.sh`, which picks its lanes from the changed paths. Run `make
pre-push` (or `make pre-push ARGS=--all`) ahead of the push: a Rust or Python change
can take more than an hour, and a tree that passed is recorded. Never use `git push
--no-verify` to get past a failure. A new check belongs in a lane of that script;
see `spec/design/build-ci.md`.

Before every commit or push, run the repository hooks and Ruff checks across the
full worktree. Do not commit if any of these commands fails:

```bash
uv run --with pre-commit pre-commit run --all-files
uv run ruff check .
uv run ruff format --check .
```

## Independent review

Before opening or merging a pull request, require a completed external review
of the final diff by a reviewer other than the implementing agent. Prefer
Greptile or CodeRabbitAI when available and able to review the requested scope;
otherwise use another independent reviewer or a reviewer sub-agent. CodeRabbit
is not mandatory. This repository policy overrides shared skill instructions
that require CodeRabbit specifically.

Record the reviewer, reviewed commit or diff, findings, and disposition in the
pull request or readiness evidence. Resolve blocking findings before proceeding.
An authorization, review request, skipped review, or self-review does not satisfy
the requirement. Re-review material changes made after the reviewed diff.

## GitHub merge queue

`main` requires the GitHub merge queue. The repository-level ruleset is
versioned at `.github/merge-queue-ruleset.json`; its queue settings must stay
compatible with the required `Release surfaces` status check in branch
protection. The CI workflow handles both `pull_request` and `merge_group`
events, and merge-group checks are not canceled by concurrency control. It runs
static checks only: a green check does not show that the tests passed.

Contributors should use **Merge when ready** / add the pull request to the
queue after review and required checks pass. Do not merge directly or bypass
the queue for routine changes. If changing CI, preserve the `merge_group`
trigger and the job name `Release surfaces`; nothing checks them for you.

`abi_smoke`, `render_smoke_nonumpy`, and `append_stream_smoke` need neither
numpy nor PyPI — they verify the Python↔Rust ABI and the render client
directly. The pre-push gate runs them.

Never credit Claude in git history: no Claude author or committer identity,
no `Co-Authored-By: Claude` trailers, no AI attribution in commit messages,
PRs, or code. Set `git config user.name/user.email` to the human author
(e.g. from `git log origin/main`) before committing.

## Invariants (from the dossier — don't regress silently)

- No JSON numbers on the wire. Live paint/data payloads move as raw offset
  f32/u8 buffers (§29). Canonical authoring/compile ingress such as `XYTS` may
  transfer raw f64 source columns to Rust; Rust alone validates and lowers them
  to the offset-f32 painter contract before TypeScript/WebGL consumption.
- Canonical data is CPU-side f64; every GPU/derived buffer is a rebuildable
  cache (§27). NaN never reaches vertex buffers (§19).
- f32 uploads are offset-encoded; tick/hover math stays f64 (§4/§16).
- Every decimation/tier decision is recorded in the spec, never silent (§28).

## Cursor Cloud specific instructions

This section is for Cloud Agents. The startup update script already runs
`uv sync --group dev`, `cargo build --release`, `npm ci`,
`node js/build.mjs`, and `npm ci --prefix packages/xy-node`, so dependencies,
the native core, and the paint bundles are refreshed before you start. Standard
per-service commands live in the `## Commands` section and the `Makefile`; the
notes below are the non-obvious caveats.

- **Toolchain locations.** `uv` is installed under `~/.local/bin` and is already
  on the login `PATH` (its env file is sourced from `~/.bashrc`/`~/.profile`).
  Rust (`1.96.0`, pinned by `rust-toolchain.toml`), Node 22, `npm`, `pnpm`, and
  `google-chrome-stable` are preinstalled in the base image.
- **Native core is mandatory.** `import xyg` is lazy, but `import xyg.kernels`
  (and any chart compile/export) needs `target/release/libxyg_core.so`; there is
  no NumPy fallback (it raises `ImportError`). After editing any Rust under
  `crates/`, rerun `cargo build --release` before exercising Python. Verify with
  `uv run python -c "import xyg.kernels as k; print(k.BACKEND)"` → `native`.
- **Browser bundles are generated, not committed.** `node js/build.mjs`
  regenerates `python/xyg/static/{index,standalone}.js` (git-ignored, §33), which
  `to_html()`/notebooks/application embeds need. Re-run it after editing anything under
  `js/src/`; a stale or missing bundle silently ships old client behavior.
- **Run Python tooling through `uv`** (`uv run pytest`, `uv run ruff …`,
  `uv run ty check`) so it uses the project `.venv`. Running bare `pytest`/`ruff`
  from an arbitrary CWD will miss the environment.
- **The full `uv run pytest` suite is very long (well over an hour, ~2–3 h on
  this VM):** it drives many hundreds of headless `google-chrome-stable` renders
  sequentially (each with an ~8s virtual-time budget), so most of the wall time
  is Chrome, not Python. It is not hung — watch progress via the running
  `--dump-dom file://…` Chrome args (the target `.html`/test name advances). For
  fast iteration, scope to specific paths (e.g. `uv run pytest tests/pyplot -q`)
  and reserve the full run for final validation.
- **Browser smokes need an explicit Chrome path:** the non-numpy render smokes
  (`scripts/render_smoke_nonumpy.py`, `scripts/abi_smoke.py`,
  `scripts/append_stream_smoke.py`) and `make check-browser CHROMIUM=
  /usr/bin/google-chrome-stable` use the system Chrome. Playwright's *browser
  binaries* are not preinstalled — `make check-conformance` additionally needs
  `npx playwright install chromium firefox webkit`.
- **GitHub token is available.** Cloud agents have `GITHUB_TOKEN` / `GH_TOKEN`
  with `repo` scope (`gh auth status` shows the human account). Use `gh` to
  close GitHub issues, comment with evidence, and otherwise mutate repo issues
  when the task requires it. Do not treat `gh` as read-only. Keep pull-request
  create/update on the dedicated PR tools. Close an issue when its acceptance
  criteria are met (Rust owns the named product path and proofs are green);
  thin Python/Node packers are not a reason to leave a completed issue open.
  Do not close an issue that still has remaining Python/JS product-policy
  debt named in its body.
- **GitHub token is available.** Cloud agents have `GITHUB_TOKEN` / `GH_TOKEN`
  with `repo` scope (`gh auth status` shows the human account). Use `gh` to
  close GitHub issues, comment with evidence, and otherwise mutate repo issues
  when the task requires it. Do not treat `gh` as read-only. Keep pull-request
  create/update on the dedicated PR tools. Close an issue when its acceptance
  criteria are met (Rust owns the named product path and proofs are green);
  thin Python/Node packers are not a reason to leave a completed issue open.
  Do not close an issue that still has remaining Python/JS product-policy
  debt named in its body.
