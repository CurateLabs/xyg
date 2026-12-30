# Native build tools and CI

Cargo (`Cargo.toml` / `Cargo.lock`) owns the Rust build. Python tests use
pytest in the uv environment; Node bindings use npm and the same release
`libxyg_core`. The render client builds through `node js/build.mjs`; the
packaging contract remains dossier §33. Bazel is no longer a supported build
entry point or CI dependency.

## Where the checks run

Tests run on the contributor's machine, before the push. CI runs only static
checks. This keeps paid runner time near zero.

| Where | What runs |
| --- | --- |
| `make check-static` | ruff at the pinned version, the Python 3.11 floor, ABI parity, generated ABI and WASM declarations, source ownership, the Node package inventory, the release workflow and runner policy, and stale names. It needs `uv` and nothing built. It takes about a minute. |
| CI (`.github/workflows/ci.yml`) | One job, `Release surfaces`, which runs `make check-static`. It runs on pull requests and on merge groups. Branch protection requires this name. |
| Pre-push hook (`scripts/pre-push.sh`) | `make check-static`, then every lane whose paths changed since `origin/main`. |
| `publish.yaml` | The release build for every platform, with its own smoke tests. |
| Manual workflows | `codspeed.yml`, `density-100m.yml`, `ceiling-benchmark.yml`, `benchmark-refresh.yml`, `docs.yml`, `binder.yml`. Nothing is scheduled. |

The trade-off is plain. **Nothing on CI repeats the tests.** A green
`Release surfaces` check says only that the static checks passed.
`git push --no-verify` ships untested code, and so does merging a branch in the
GitHub UI whose combined tree nobody tested. The merge queue checks the combined
tree with the static checks only. Reviewers should ask for the gate's final lines
when a change looks risky.

## Local gate

```bash
make hooks                  # once per clone: pre-commit and pre-push hooks
make pre-push               # run the gate on HEAD now
make pre-push ARGS=--all    # run every lane
```

`make hooks` installs the commit hook through pre-commit and copies
`scripts/pre-push-hook.sh` as the push hook. pre-commit does not run the push
hook, because it checks only the first ref of a push. Contributors who already
ran `pre-commit install` must run `make hooks` once.

The gate tests the files on disk, so it refuses a dirty tree and a commit that
is not `HEAD`. It prints the name, result, and time of each lane. A failed lane
does not stop the others, and any failure blocks the push. A missing tool is a
failure. Reports go to a temporary directory, which a failed run keeps and names.
A tree that passed is recorded in the clone's `pre-push-passed` file, so a later
push of the same tree is immediate. Do not commit or switch branches during a run:
the gate notices at the end and fails. A tag on a commit of `origin/main` is not
tested; any other tag is treated like a branch.

Fast gate regressions use temporary Git repositories and stubbed product lanes,
while retaining the real dispatcher, failure aggregation and push-hook logic:
`uv run pytest --noconftest -q -o addopts= tests/test_pre_push_gate.py`.
They cover representative changed paths, cache reuse, failed lanes, working-file
and HEAD changes during checks, and multiple pushed refs. Run these when editing
the gate; they do not replace its product suites.

The native core, the browser client with its WASM assets, and the Python
environment are each built once per run. If one of them fails the run stops,
because the lanes would test stale files.

| Lane | Runs when these change |
| --- | --- |
| static checks | always |
| GraphForge contract corpus | the compatibility declaration |
| Rust | crates, vendored crates, Cargo files, `graphforge-compositions.md` |
| Node host and parity | Rust, client, Node packages, Python sources, `test_temporal_graph_frozen.py` |
| WASM and geographic conformance | Rust, client, Node packages |
| Pyodide wheel | Rust, Python package and build files |
| Python tests | always; the full suite for product or `conftest.py` changes, otherwise the related tests |
| benchmark oracles | with the full Python suite, or a `test_codspeed_*` change |
| Python 3.11 | Python package and build files |
| pyplot against Matplotlib | Rust, Python, `tests/pyplot`, `spec/matplotlib` |
| browser smokes, Jupyter and VS Code graph notebooks, benchmark harness | any product change |
| consumer apps | any product change, the Streamlit tests |
| browser conformance | client, `python/xyg/config.py` |
| authored Scenes | Rust, Python, Node packages |
| wheel, install without Rust | any product change, README, LICENSE |
| source distribution | packaging files, vendored crates, top-level Markdown, or a product file added, moved or removed |
| documentation | `docs/`, client, Python, Rust, build files |

A product change is a change under `crates/`, `vendor/`, `js/`, `packages/` or
`python/`, or to the build files.

**A change to a support file runs every lane.** Lanes share the files in `scripts/`,
`examples/`, `tests/` and `benchmarks/` and the specs that tests read, and a list of
which lane reads which file would go stale. Markdown, `test_*.py`, `conftest.py` and
the scripts of `make check-static` are exceptions.

The related tests are the changed test files, every test file that names a changed
file or a script that uses one, the tests that find files by pattern, and the
evidence-binding test. Naming is a heuristic: use `--all` when in doubt.

**Cost.** A Rust or Python change runs almost every lane. On the former 4-vCPU CI
runner those steps took about 80 minutes one after another. `--all` took 73
minutes on an idle 4-core machine, 16 of them in the full pytest suite and 13 in
the Python 3.11 run. On a busy machine it takes far longer. Run
`make pre-push` while you do something else, then push the recorded tree. Tests
with time limits can fail on an overloaded machine; rerun them on an idle one.

**Tools.** Every run that reaches a lane needs `uv`, `rustup` with `cargo`, Node
22 or newer with `npm`, and network access for pinned packages. The gate installs
the rest itself: the wasm32 Rust targets, Playwright browsers, Python 3.11 and
3.12, and Emscripten through cibuildwheel. It rebuilds `.venv` on
Python 3.12. Two lanes need system packages that only an administrator can install:

- browser conformance and VS Code graph notebooks need `xvfb-run` on Linux;
- browser conformance needs WebKit's libraries: `npx playwright install-deps webkit`.

**What only `publish.yaml` covers.** The gate builds the wheel for the local
platform. The release workflow builds the others. It imports the Windows x64 and
macOS arm64 wheels. It checks only the contents of the Linux arm64 and armv7, musl,
Windows x86 and arm64, and macOS x86_64 wheels, so nothing imports those.
Run it by hand with `dry_run` after a packaging change. The VS Code lane uses a
pinned Linux x86_64 build. On other machines the gate prints it as `NOT RUN`.

**What is not a gate.** Timing is not checked before a push. The cross-library
benchmark, the methodology suites and CodSpeed measure performance and run by
hand. That includes the fresh-install and time-to-first-render runs, which used to
follow each merge. The gate runs the other harnesses at a small size, verifies their
reports (it only runs `bench_native.py`), and compares payload sizes with `benchmarks/baseline.json`.

## Decision and evidence

GraphForge removed Bazel on 2026-09-30:
[ADR 0048](https://github.com/CurateLabs/graphforge/blob/be257e565/docs/adr/0048-cargo-is-the-ci-build-authority.md),
[removal PR #1661](https://github.com/CurateLabs/graphforge/pull/1661).
Its primary reason was duplicate build ownership: 46 build files plus locks,
drift/parity tooling, and another release version; 22% of Rust-touching
commits also edited Bazel descriptions. Corrected measurements compared only
three successful Rust-changing pairs (Cargo nextest median 1028 s, Bazel
1075 s). They did **not** establish a general speedup. Bazel did save roughly
16 minutes on about half of Rust merge groups by replaying tested trees.

XYG's retired layer was even narrower: it wrapped Cargo/pytest/npm in the
real checkout with local, no-sandbox, no-remote actions; the cdylib build also
disabled remote caching. It supplied no hermetic Rust dependency graph or
remotely cached Rust compile benefit. Main CI and packaging already used
native tools. Removing it eliminates the launcher binary, pinned Bazel
version, module/lock, duplicate workflow, runfiles discovery, copied library,
and wrapper-only validators. This is a build-maintenance decision; no XYG
runtime or CI latency speedup is claimed. XYG keeps `cargo test --workspace`;
GraphForge's nextest adoption does not establish a need for it here.

## Graph coverage

Given a checkout with the release native core, generated client and WASM assets,
and locked Python and Node dependencies, every check from the retired graph suite
must execute and propagate failure.

| Retired target | Native replacement in `scripts/pre-push.sh` |
| --- | --- |
| `xyg_core` | `cargo build --release` (shared build) |
| `rust_test` | `cargo test --workspace` |
| `abi_smoke` | stdlib-only `scripts/abi_smoke.py` |
| `python_graph_test` | Full pytest suite, including graph and sankey |
| `node_graph_test` | `npm test --prefix packages/xy-node` |
| `perf_parity_test` | Graph benchmark at 1000 nodes and kernel benchmark at 100000 points with `--no-baseline` |
| `scale_all_charts_test` | Python and Node chart-scale `--profile smoke`, plus both tier-3 pyramid smokes |
| `graph_mvp_tests` | All of the above; `make check-graph` runs just these |

The gate exports `XYG_NATIVE_LIB` with the release library it just built, named
for the platform, so Python, Node, and their child processes load that one file.
The packaging lanes unset it: an installed wheel must find its own core. Node
graph goldens read the generated ABI constant by default; `XYG_EXPECTED_ABI`
remains an optional test override. Node development loading keeps its explicit-path
contract and does not search the checkout. The chunked native viewport tests run
first and require a browser (`XY_REQUIRE_BROWSER=1`).

`make check-bench-oracles` runs every benchmark body once without timing (divan
`--test` for the Rust benches and `pytest benchmarks/test_codspeed_*.py` without
`--codspeed`), so a stale benchmark oracle fails before the push; see
[methodology.md](../benchmarks/methodology.md#8-codspeed-simulation-modules). The PyEmscripten wheel
build in `publish.yaml` sets `XYG_REQUIRE_WASM=1` inside `CIBW_ENVIRONMENT_PYODIDE` so the build hook
fails early. The single-producer guard for `publish.yaml` parses the cargo/npm/node arguments, so
reordered or abbreviated flags cannot hide a second producer.

The pyplot lane runs `tests/test_named_colorbar_comparison.py` alongside the full
pyplot suite. Its dev dependencies provide Pillow, and its pinned Matplotlib
3.11.0 exercises both shared-renderer corruption witnesses. The minimal
Python 3.11 environment skips that module through `pytest.importorskip` when
Pillow or Matplotlib is absent.

The desktop notebook PNG-report controls likewise skip in that minimal
environment when Pillow is absent. The desktop cohort and installer controls
remain dependency-light and execute there. A missing Pillow oracle never skips
the actual desktop journey or its standalone report verifier: those commands
fail until their development dependencies are installed.

`scripts/verify_ci_workflow.py` is a conservative static guard, not a shell parser: it
fails closed where it cannot analyze a step (folded or quoted `run` scalars with a pipe, a
heredoc left open) and accepts a few false positives rather than miss a gate. It covers
`publish.yaml`, the runner labels of every workflow, and the merge-queue ruleset.

Scale evidence retains its existing limits: smoke timings are advisory;
render-graph and pyramid budgets are enforced. 100M/1B LOD decision evidence
is not proof of allocating or rendering that many rows. The benchmark
implementations and thresholds are unchanged.

## Packaged WASM assets (#1005, dossier §33)

The earlier package-qualified filtering/temporal-catalog source used native ABI403 and WASM37.
Its wasm32-only Cargo configuration used `opt-level=2` with LLVM inlining
threshold 50; native release optimization remains O3. The single module keeps
the complete parent export union, optimizer passes and unchanged 1927168 raw /
786432 Node22 gzip6 byte limits. O3/50 exceeded both limits for this combined
source; O3/40 also failed gzip. Their bytes and failures remain in
[the integration evidence](../performance/filter-catalog-abi-union-2026-11-07/README.md).
Same-source ABBA diagnostics retain complete admitted-output equality and
slower cases. This compiler choice establishes package admission and the
recorded bounded functional paths, not a latency or competitor win. Historical
O3 receipts describe their historical sources and are not rewritten.

The initial combined frozen-export source declares native ABI405 (551 symbols)
and WASM38 (68 function exports). That source checkpoint was not a package pass.
Sharing only the four geographic source/snapshot header-writer bodies on wasm32
reduces the complete module to 1,936,761 raw /805,269 Node22 gzip6 bytes, still
9,593 /18,837 bytes above the unchanged limits. Native compilation, compiler
settings and shipping optimizer passes are unchanged; diagnostic extra passes
are not adopted. Matching native-host paint qualification does not certify this
unqualified WASM module. See the [follow-up evidence](../performance/indexed-temporal-hosts-header-sharing-2026-11-07/README.md).

The combined producer now keeps wasm32 at O2, uses LLVM inlining threshold 0,
and retains function names only until pinned Binaryen132 runs `-O3
--all-features --reorder-functions-by-name --strip-debug`. Native O3 and its
stripping remain unchanged. Names are absent from the final module; all 68
function exports, ABI38 and the single-module caps are preserved. The fitting
candidate measures 1,897,244 raw /784,226 Node22 gzip6 bytes. The
[combined layout evidence](../performance/combined-wasm-layout-2026-11-07/README.md)
records normal production, complete-output comparisons, slower runtime samples,
and qualification boundaries. This is a size/runtime tradeoff, not a latency or
competitor win. Historical profiles and failed artifacts remain immutable.

The full source foundation also validates the six-family temporal catalog
through the packaged Worker and existing ChartView painter. It compares
requests and complete Scenes with the native hashes in
`tests/fixtures/temporal/catalog-six-families.json`, checks actual source-color
pixels and exact u64 identity metadata, and disposes each view. The ordinary
Node catalog tests independently bind that fixture to the native compiler.
This bounded proof adds no job or timing gate and does not qualify temporal
controller interaction, accessibility, dense LOD or massive-scale behavior.

The assets are generated and never committed, so every consumer must obtain them
from one producer.

| Step | Contract |
| --- | --- |
| Producer | `node js/build.mjs && npm run build:wasm`, preceded by the resolved browser feature-graph check and the packaging contract tests, and followed by `scripts/verify_wasm_assets.py`. The local gate runs it once, as the shared client build. In `publish.yaml` it is the job `wasm-assets`, which uploads `wasm-assets` (`if-no-files-found: error`). |
| Consumers | The local lanes read the assets in the checkout. In `publish.yaml`, `wheels`, `wasm` (PyEmscripten), `sdist`, and `browser-package` list `wasm-assets` in `needs`, run `node js/build.mjs` (`wasm-worker.js` is built, not part of the artifact), download `wasm-assets`, and verify before use. No consumer runs `npm run build:wasm`, `js/package-wasm.mjs`, or the wasm32 `cargo build` itself. `XYG_REQUIRE_WASM=1` plus `--require-wasm` apply to the wheels and sdist, `--require-wasm` to the Pyodide wheel. |
| Verifier | `scripts/verify_wasm_assets.py` (stdlib only; "stale" means manifest-, ABI- or client-build-inconsistent, not proof of freshness against the Rust source) checks presence in both locations, WebAssembly magic, `sha256`/`bytes` against `xyg-wasm.manifest.json`, ABI/Scene/painter versions against `spec/wasm/abi.json`, inline module hash, inline classic-worker freshness, and dist/static equality. One diagnostic names the files and the producer command. |
| Artifacts | `XYG_REQUIRE_WASM=1` makes `hatch_build.py` fail without verified assets; the wheel and sdist builds run `verify_wheel.py` / `verify_sdist.py --require-wasm`. |

The resolved normal dependency graph is retained with `cargo tree --edges normal
--prefix none --format '{p}|{f}' --color never`. `scripts/check_wasm_features.py` requires the
local engine's exact `frozen-raster` feature and pinned vendored PNG, rejects
full native `raster`/`default` features, unexpected engine features and `xyg-core`,
and fails on missing or malformed evidence. Explicit `--color never` keeps
evidence parseable when the runner sets `CARGO_TERM_COLOR=always`. PNG's own compression dependencies
are expected; their presence does not enable the engine's native format policy.
The local and publication producers run this same check. The earlier blanket PNG
absence check predates shared frozen PNG and incorrectly refused the implemented
shipping contract. Package size/export/import/ABI validation remains unchanged.
The bounded feature negatives run in `make check-ci`.

The workflows `ceiling-benchmark.yml`, `density-100m.yml`, and `docs.yml` do not
exercise the WASM tick path (only `bench_interaction.py`, `bench_dashboard.py`, and the
workflow benchmarks use `wasm_ticks`), so they are not consumers. `codspeed.yml` carries its own
copy of the same three commands.

Evidence: `tests/test_verify_wasm_assets.py` (clean checkout, each withheld asset,
stale hash/ABI/inline/worker, diverged copies), `js/test/package-wasm-manifest.test.mjs`
(deterministic regeneration, early failure with producer hint, no half-published set),
`tests/test_hatch_build.py`, `tests/test_verify_wheel.py`, `tests/test_verify_sdist.py`,
and the workflow-contract tests in `tests/test_verify_ci_workflow.py` (every consumer needs
the producer, builds the client, downloads, verifies; no second producer; weakened producer
rejected; all in `publish.yaml`). `tests/test_verify_wasm_assets.py` also replays every
consumer's steps up to its verifier on a clean checkout plus exactly the uploaded paths and
runs the real checker, so a consumer that verifies before its prerequisites exist fails the test.

## Local reproduction

```bash
uv sync --locked --group dev --group codspeed
cargo test --workspace
cargo build --release
npm ci
npm ci --prefix packages/xy-node
node js/build.mjs
npm run build:wasm
python3 scripts/verify_wasm_assets.py
make check-graph
make check-ci
make check-bench-oracles
node scripts/browser_client_smoke.mjs
```

`make pre-push` runs all of this and more. The commands above are for working on
one part at a time. `make check-bench-oracles` needs the `codspeed` dependency
group (hence `--group codspeed` above) for the `benchmark` fixture.

`make check-graph` runs the ABI smoke, scoped Python graph/sankey tests, full
Node host suite, and all six benchmark commands above. It uses the project
Python (`PYTHON=.venv/bin/python` by default) and exports the platform-specific
release library path as `XYG_NATIVE_LIB` unless already set. Node loading remains
restricted to exact-platform packages or that explicit override. Missing inputs or a
failed check must fail the target, rather than silently skip a host.

The browser client retains its independent WebGL/browser smoke coverage.
The JS/WASM builds are prerequisites because the complete Node suite checks
native/WASM equivalence and HTML exports as well as graph kernels.

## Runners and revisit triggers

CI uses `groundbox-2vcpu-ubuntu-2404`. The release build uses the larger fixed-size
Groundbox runners, Rust 1.96.0 from `rust-toolchain.toml`, Node 22, and the locked
uv environment. Runner exceptions and release gates are in
[production-readiness.md](../process/production-readiness.md).

Reconsider a second build system only if an actual hermetic publication
requirement or a same-runner measured cache benefit justifies its maintenance
cost. Preserve a complete coverage map in any future migration, including
feature-gated and cross-host tests.

### Bounded public graph notebook journey

The "Jupyter graph notebooks" lane installs pinned JupyterLab/IPykernel test
tooling (no package runtime dependency), drives
`tests/notebook_graph_progressive.ipynb` through real anywidget binary comms with
Chromium, and validates the JSON report with
`scripts/verify_graph_notebook_report.py`. Two widgets, unfinished native
progress with trusted input, kernel callbacks, screenshots, Python row selection
and disposal are required. Focused tests reject missing proof and terminal-only
input. The lane repeats the journey in a pinned Notebook 7 environment. Local
reproduction is in the
[R2 receipt](../performance/graph-widget-progressive-r2-2026-11-06/README.md).

The lane then runs `scripts/graph_notebook_regions_smoke.mjs` in JupyterLab and in
Notebook 7, each at DPR1 and DPR2. The shared harness verifies actual application
configuration, routes and loaded static assets before any chart assertion. It
checks UUIDs, induced edges, masks, complete RGBA, native-capacity refusal,
history, pan/wheel, isolation and disposal. The region reports, input notebooks,
PNGs and pixel JSON files stay under `target/`, which git ignores. Jupyter private
credentials live in runtime subdirectories there; do not share those.

The full source-dist `node scripts/wasm_foundation_smoke.mjs` command includes the
bounded retained temporal presentation branch of
`graph_session_controller_wasm_smoke.mjs` (`XYG_GRAPH_TEMPORAL_ONLY=1` internally).
It uses actual shipped Worker/WASM, native mouse input and the shared history
fixture. It does not change package or runtime budgets. Staged-package and density-only foundation
runs keep their stated scope. Complete fixture retained native/WASM byte parity
runs in the existing `graph-session-wire.test.mjs` command.
The same retained branch verifies actual dashboard GPU eviction, refusal retaining
the accepted temporal camera/revision/pixels, and recovery of camera and Rust
membership after readmission. Its document-wide budget is applied after the
other temporal fixtures so those fixtures retain their original environment.

The full source-checkout `node scripts/wasm_foundation_smoke.mjs` command also
executes the bounded public browser graph scheduling regression via
`graph_session_controller_wasm_smoke.mjs` in `XYG_GRAPH_SCHEDULING_ONLY` mode.
It uses two real 1k attachments, explicit 384 MiB arenas, unheld replies, pixel
progress, trusted pointer/host-camera input, isolation and cleanup, plus default
1k and explicit-ceiling 10k refusal observations. Failures propagate through the
WASM and geographic conformance lane; there is no timing gate. Staged-package and focused density-only runs keep their existing
scope. `XYG_GRAPH_SCHEDULING_REPORT` optionally records this sub-run's raw report
and canvas captures. The focused command uses `XYG_GRAPH_SESSION_REPORT`.

The scheduling branch also runs a separate two-1k trusted keyboard case
(7201/7202, explicit 384 MiB each), preserving both preceding cases. The same
foundation Node unit invocation runs `graph-progressive-keyboard.test.mjs`:
captured-receipt controls reject no-op actions, wrong identity, untrusted input,
terminal-only evidence, missing progress, intervening resets and peer leakage.
The live case requires Tab navigation, unfinished focus/Replace and later native
progress, then completed Toggle/Replace/Clear/empty Escape, native emphasis and
actual host-colored focus pixels. No watchdog, default scheduling or load policy
is relaxed. See the [qualified receipt](../performance/graph-keyboard-1k-2026-11-07/README.md).

The same foundation scheduling entry now qualifies neutral retained1k graphs
with the unchanged16MiB Worker default, actual init-message assertions, trusted
pointer/camera and reviewed real-Tab keyboard identity/emphasis oracles. It also
runs1k held-continuation coalescing, stale/lifetime and disposal controls. The
explicit384MiB public10k path remains a separate bounded proof. Source populations
and exact native visible membership are distinct assertions in complete reply
replay; no offscreen GPU-count requirement is imposed.


Graph replay capture waits for each public attachment's `whenIdle()` after its
completed layout publication. Layout completion alone does not prove that every
recorded transport command has received a reply. Both the default scheduling
entry and public10k harness run a shared real-Worker negative control: one render
request is recorded but withheld before posting; the old collector rejects that
in-flight state, while capture readiness stays pending until the real reply.
No commands are filtered away, and missing/corrupt replies still fail. This
stronger boundary does not uniquely explain historical missing-reply failures;
those failed runs remain preserved without pass or reliability credit.
The full source-dist WASM foundation also executes
`temporal_graph_frozen_smoke.mjs`: actual Worker session/controller capture,
computed CSS focus, six glyphs and a focused compound frame, source scrub and
disposal, native/WASM Scene/XYPB/SVG/HTML byte oracles, exact artifact recovery,
independent retained head/phase/layer/position vectors and native/offline
ChartView pixels. There is no conditional fallback. The ordinary discovered
pytest frozen suite and explicit Node test list also cover the boundary.
The historical pre-shared-PNG run asserted refusal and supplied no PNG acceptance.
The current shared-raster continuation requires actual module and strict-CSP
offline Worker PNG output, exact prior-native PNG parity, recovery and disposal.

The gate names its already-built native core in `XYG_NATIVE_LIB` for the frozen
cross-host oracle. The discovered pytest journey passes its actually loaded ctypes
library path to Node, so both hosts exercise the same candidate even when the
parent shell has no native override.

The full source `wasm_foundation_smoke.mjs` also invokes
`temporal_graph_aggregate_smoke.mjs`: six actual temporal publications with
independent CSR/UUID and rendered-artifact oracles. It follows the existing
seven-shape frozen regression.

### Bounded desktop graph notebook gate (2026-11-10)

The "VS Code graph notebooks" lane extends the isolated Notebook 7 server
environment with pinned NbClassic/widget assets and verifies and installs the
named Linux desktop app and VSIX artifacts into new private directories. It uses
Xvfb and the actual desktop Jupyter notebook, then runs the strict
application/graph/sidecar verifier. `make check-ci` includes the desktop receipt
and bypass regressions. The fixture's private runtime/profile files and
credentials must not be shared; its receipt enumerates the allowed source,
version, report, capture and log artifacts explicitly. The test-only named cohort,
observed bootstrap-network scope and remaining #1015 acceptance are defined in the
desktop section of `graph-session-python-transport.md`.

### Desktop geometric graph regions (2026-11-10)

The same lane invokes `graph_vscode_notebook_smoke.py --regions`, followed by the
strict `verify_vscode_graph_regions_report.py`.

The shared Lab/Notebook7/desktop region oracle covers UUIDs, induced edges,
GPU masks, raw RGBA/refusal/history, trusted gestures and release. Desktop
adapters preserve isolated direct WebGL and measured iframe input coordinates.
Pan is a public toggle: the shared journey reads the canvas's exposed drag-mode
attribute and activates Pan only when needed, then requires it to be active
before sending the trusted drag. An already active tool must not be toggled off.
The verifier additionally binds fresh repeated-cell orders, actual application,
installed payloads, kernel, screenshot/pixel and process sidecars. `make check-ci`
includes its adversarial artifact controls; required browser execution cannot
be replaced by optional PNG unit-test admission.

The bounded source-checkout proof does not qualify broader notebook
versions/platforms, massive-scale performance, exports or accessibility.
