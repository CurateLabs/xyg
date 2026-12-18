# Contributing

XYG is still alpha, so the contribution bar is mostly about not losing
the hard-won production invariants while the chart surface grows.

## Before You Start

- Work from latest `main`.
- Keep finance/domain-specific experiments on feature branches until the core
  chart surface is ready to absorb them.
- Avoid changing renderer, LOD, Rust kernels, public API, and example assets in
  the same patch unless the behavior genuinely spans those layers.
- For generated example assets, update the source generator first, then refresh
  the asset. Do not patch only the generated HTML unless you are applying an
  emergency local fix and immediately back-porting it to the generator.

## Merging pull requests

`main` is protected by a GitHub merge queue. Once review is complete and the
**PR check** is green, add the PR to the queue with **Merge when ready**. Branch
protection requires no status check, so a red PR check does not block the queue:
do not enqueue one. The queue starts no CI of its own. Its policy is recorded in
`.github/merge-queue-ruleset.json`; run `make check-ci` after workflow changes.

## Competitive Evidence

XYG's product north star is to outperform every competing charting library
across performance, chart breadth, customization, and data scale. Feature work
should move that comparison forward and leave evidence behind:

- benchmark the affected workload against the relevant best-in-class
  alternatives at representative small and large data sizes;
- preserve the benchmark environment, raw report, and reproduction command;
- update the generated capability matrix, compatibility corpus, or matched
  visual examples for breadth and customization work; and
- add regression coverage for the user-visible result that created the win.

See `spec/benchmarks/results.md` for the competitive evidence program and
tracked benchmark categories.

## Local Checks

Install the dev environment and build the required native core:

```bash
make setup
```

`make setup` requires a Rust toolchain because it runs `cargo build --release`
after installing the editable Python package. This leaves the checkout ready
to import `xyg.kernels` and run the fast gate.

Run the fast local gate:

```bash
make check
```

After any `extern "C"` signature or `ABI_VERSION` change, run
`make abi-generate`, review the typed JSON/C/Python/Node diff, and run
`make abi-check`. Generated ABI files must never be edited directly.

Before a production-facing PR, run:

```bash
make check-full
```

`make check-full` expects Node 18+ for the JavaScript bundle check and a Rust
toolchain with `cargo`, `rustc`, and clippy for native-core checks. If clippy is
missing, run `rustup component add clippy`. If you are only touching docs or
pure Python shell code, `make check` is the fast non-JS/non-Rust gate.

When canonical API prose or examples change, run the focused docs gate:

```bash
make check-docs
```

When packaging, workflows, or source-distribution/wheel contents change, run:

```bash
make check-sdist
make check-wheel
```

When you edit `.github/workflows/ci.yml`, `.github/workflows/publish.yaml`, or
release/benchmark artifact wiring, run:

```bash
make check-ci
```

Set `WHEEL_EXPECT=--expect-native` for native release wheels, or
`WHEEL_EXPECT=--expect-pure` for an intentional no-native artifact (which
imports but errors clearly the moment compute is needed).

When CI, a release job, or a local build has already produced artifacts, verify
those exact files with:

```bash
make check-artifacts SDIST=/path/to/xyg.tar.gz WHEEL=/path/to/xyg.whl
```

When you generate a benchmark JSON artifact locally, validate it before copying
numbers into docs or posts:

```bash
make check-benchmark-report BENCHMARK_JSON=benchmark.json BENCHMARK_KIND=scatter-vs
```

`BENCHMARK_KIND` accepts `auto`, `scatter-vs`, `core-2d`,
`pyplot-vs-matplotlib`, `scatter-native`, `heatmap-native`, `kernel-native`,
`interaction-browser`, `dashboard-browser`, `workflow-native`,
`line-decimation`, `install-footprint`, and `transport-loopback`; the
authoritative list is `KNOWN_KINDS` in `scripts/verify_benchmark_report.py`. The
verifier prints a compact report summary with the detected kind, row count,
statuses, categories, backend, and git commit so CI logs remain self-describing.

When you edit benchmark harness code, benchmark environment metadata,
regression comparison scripts, or report-schema validation, run:

```bash
make check-benchmark-harness
```

When you edit `spec/api/api-examples.md` or the application example dashboard
registry/assets, run:

```bash
make check-examples
```

When you touch `python/xyg/pyplot/` or the matplotlib compatibility corpus, run:

```bash
make check-pyplot
```

When you change shim rendering performance, run `make check-pyplot-speed`, which
enforces the per-family 10x static-PNG target via
`benchmarks/bench_pyplot_vs_matplotlib.py` and requires Matplotlib from the
pinned benchmark environment.

When you touch standalone HTML export, path writes, user-facing text surfaces,
tooltips, legends, or the browser client DOM code, run:

```bash
make check-security
```

When you change validation, public errors, builder rollback behavior, chart
composition caching, or LOD/drill mutation boundaries, run:

```bash
make check-errors
```

When you add, remove, rename, or re-type a public export, run:

```bash
make check-api
```

When you change `xyg.__init__`, lazy imports, dependency boundaries,
widget/export boundaries, or backend import setup, run:

```bash
make check-import
```

For browser render smoke checks, pass a local Chrome/Chromium executable:

```bash
make check-browser CHROMIUM=/path/to/chrome
```

This runs seven split browser checks, which CI runs as separate steps:

| Check | CI step name |
| --- | --- |
| `render_smoke_nonumpy` | `Headless render smoke (stdlib + Chromium)` |
| `append_stream_smoke` | `Streaming append smoke (stdlib + Chromium)` |
| `smoke_render` | `Real-Figure render smoke (numpy + Chromium)` |
| `app_lifecycle_smoke` | `Browser lifecycle smoke (Chromium)` |
| `visual_regression_smoke` | `Browser visual regression smoke (Chromium)` |
| `step_tier_smoke` | `Step tier-update smoke (Chromium)` |
| `interaction_stress_smoke` | `Browser interaction stress smoke (Chromium)` |

The stdlib payload gate runs `scripts/render_smoke_nonumpy.py`. It hand-builds a
payload from stdlib `array` and `struct` in exactly the wire shape
`build_payload` emits, drives the standalone JS bundle in Chromium, and reads
back a lit-pixel count via `gl.readPixels`. A stdlib-only DevTools Protocol
session stops the browser as soon as the page publishes its result instead of
waiting for a WebGL page to become idle. It needs neither numpy nor PyPI, so it
covers the render client in a locked-down environment.

The real-Figure gate runs `scripts/smoke_render.py`. It builds a standalone page
the same way `Chart.to_html` does from an actual Figure (line decimation plus
scatter), then counts non-transparent pixels via `gl.readPixels`. This is the
end-to-end Figure-to-browser path that the hand-built stdlib smoke cannot reach.

The step tier gate runs `scripts/step_tier_smoke.py`. Step geometry is expanded
client-side after LOD, so both upload paths — the initial build and the
`tier_update` refinement that replaces vertex buffers on zoom — must run the
same expansion. It renders a decimated `step` chart, feeds the view a synthetic
`tier_update` exactly as the kernel would ship it, and asserts the re-uploaded
vertex stream still contains the step risers.

The lifecycle gate runs `scripts/app_lifecycle_smoke.py`: it boots the
`examples/fastapi` app under uvicorn and drives Chromium at each gallery chart
route plus `/drilldown`, injecting a probe over CDP before the chart client
loads. Each chart must stay nonblank through the `initial`, `narrow-resize`,
`wide-resize`, `visibility-change`, `context-restore`, and `restore` phases and
keep its runtime DOM slots. The `context-restore` phase forces
`WEBGL_lose_context` loss/restoration and requires the rebuilt chart to remain
nonblank. A final pass loads the index page and confirms its embedded iframes
paint. A blank, destroyed, shortened lifecycle, failed context restore, or
missing DOM slot is a failing browser gate.

The visual gate runs `scripts/visual_regression_smoke.py`. It boots the same
app and screenshots every gallery chart route plus `/drilldown`, checking
global nonblank/color/unique-color invariants, rejecting collapsed plot
occupancy, and running tick-label overlap probes. This catches charts that
render pixels in the wrong place or collapse to nothing while avoiding a fragile
pixel-perfect golden file.

The interaction gate runs `scripts/interaction_stress_smoke.py`, a smoke-sized
interaction benchmark that validates p95 budgets and visual invariants for
wheel zoom, pan, hover, crosshair, box zoom, and brush select. The smoke
includes both a direct scatter and a density-tier scatter, plus line, histogram,
bar, and heatmap rows. It fails on blank interaction frames, tick-label
overlaps, tooltip flicker, eligible tooltips that do not stay visible for every
repeated hover sample, missing crosshair chrome, missing view changes, box zoom
that does not narrow/restore the viewport, brush selection that does not
select/clear eligible marks, undersized lit-pixel readbacks, and oversized frame
color jumps.

On macOS, pass the executable inside the app bundle, for example
`/Applications/Google Chrome.app/Contents/MacOS/Google Chrome`, not the
`.app` directory.

Use `make list-checks` to see check names, or
`python scripts/verify_local.py --dry-run --full` to print commands without
running them. `--dry-run --full` prints only the quick and full gates; browser
checks are appended only with `--browser`, which requires `--chromium PATH`.
`make list-checks` does show the browser checks before a Chrome path is
configured, marked `[requires chromium]`. To see a browser command rendered with
the `<CHROMIUM>` placeholder, name it explicitly, for example
`python scripts/verify_local.py --dry-run --only app_lifecycle_smoke`.

## Pull Request Checklist

- New, removed, or renamed production Rust/Python/Node/browser files are
  reflected in `spec/design/ownership-audit.{json,md}`; run
  `make check-ownership`. For M2 host-parity landing readiness, also run
  `make check-host-parity` (ownership + advisory source inventory + ABI smoke +
  versioned executable delegation corpus + cross-host differential tests). The
  generated trace artifact records only pointer presence and size metadata and
  must never be expanded to user values. Do not use source call counts as
  semantic ownership evidence or weaken a host boundary merely to classify a
  new algorithm.
- Public errors are actionable and name the bad parameter.
- Failed public builder calls leave the internal `_figure.Figure` traces,
  `ColumnStore`, and category axes unchanged.
- `import xyg` stays lazy and under budget in fresh interpreters; no
  NumPy/native-core import on package import.
- Standalone HTML handles hostile user strings in every text surface touched by
  the patch; run `make check-security` for export/client text-sink changes.
- Benchmarks label mode truthfully: `direct`, `decimated`, `density`, `sampled`,
  or `adaptive`.
- Canonical API examples still match the current public API.
- New public exports appear in `xyg.__all__`, lazy `_EXPORTS`, and tests;
  run `make check-api` after public export or annotation changes.
- Lazy import boundaries still keep package import light; run
  `make check-import` after changing `xyg.__init__`, export helpers,
  widget creation, or backend imports.
- Wheel/sdist contents still include JS bundles, an empty full-package
  `py.typed` marker, valid package metadata, and the right native/pure tagging
  behavior.
- Example-app generated assets match their source generator.

## Adding A Chart Type

Start with the smallest reusable primitive surface:

- Python builder validation and mutation-safety tests.
- Column-store ingest path or aggregate kernel.
- Payload emitter with explicit tier/mode metadata.
- Renderer mark path or reuse of an existing mark primitive.
- Standalone HTML/export tests for weird labels, names, and categories.
- Composition API wrapper if the chart is user-facing.
- Example app card with normal-size data, not only a stress demo.
- Benchmark row only when the comparison methodology is honest.

## M2 close contract

Milestone 2 closes only when remaining Python emit and Scene pack loops move
into Rust and both hosts call the same kernel. Tracker
[#731](https://github.com/CurateLabs/xyg/issues/731); children
[#732](https://github.com/CurateLabs/xyg/issues/732) (`_payload` emit
gather/ship) and [#733](https://github.com/CurateLabs/xyg/issues/733)
(`_scene_v3` / `scene.js` XYTC/XYTA pack). Canonical contract:
[`m2-close.md`](m2-close.md).

Stay-host TAP extras and leftover cluster titles #287–#313 are inventory, not
an alternate close path. Land **one kernel twin per pull request** versus
`main`. Wait until the exact PR head's PR check is green before
the next push on that ref — CI cancels superseded runs. Do not delete
`_payload.py` or `_scene_v3.py` until Rust owns the path **and** differentials
are green. Do not route pyplot through Scene.

Historical leftover-cluster table:
[`m2-leftover-clusters.md`](m2-leftover-clusters.md).

## Pull-request gates and final review

Every pull request runs one short job, `pr-check.yml`: lint, build, Rust unit
tests, and core Python tests, capped at ten minutes on a free GitHub-hosted
runner. Run the other tests relevant to a change locally. The cost rule and its
trade-offs are in [production-readiness.md](production-readiness.md#fork-ci-posture).

The rest of this section describes the complete suite, `ci.yml`. It is billed and
manual-only; a maintainer starts it on `main` before a release. Its
per-event conditions (pull request, merge group, push) are retained so triggers
can be restored, but only `workflow_dispatch` reaches them today, and a manual
run always executes every job.

The complete suite includes the Rust/Python/JS tests, direct-browser WASM
foundation, and Python 3.11 floor. The aggregate **Release surfaces**
status depends on successful collection of the workflow guards as well as
runtime tests. The floor environment explicitly installs PyYAML alongside
pytest for those test-only guards; it remains a development dependency, not a
runtime package requirement. Node discovery guards preserve the immutable
parent test-list union plus each explicitly qualified successor test, including
the five-view geographic lifecycle suite, with no duplicate paths.
The floor also selects the lockfile-pinned Playwright Chromium for offline
fixtures, matching the main job instead of relying on confined system-browser
wrappers. Cross-host frozen tests locate `uv` through `UV` or `PATH` and use
the already-installed environment without synchronization; no developer home
directory is part of the test contract. Existing browser deadlines remain.

The aggregate **Release surfaces**
status covers every job. For a release-surface change it admits only a
green wheel matrix, sdist, no-Rust wheel, host-parity suite, four-tier Node /
Python authored-Scene differential, and required browser evidence; an
applicable skipped job is a failure. Pull requests execute the classifier from
the trusted base revision against the exact base/head path diff, failing safe to
the complete matrix if that classifier is unavailable. The checked-in classifier treats Rust,
generated ABI declarations, Figure/export/payload/Scene modules, Node bindings,
browser/WASM code, build hooks, package manifests, tests/scripts, and release
workflows as release surfaces. The Matplotlib 3.11 reference compatibility job is a
release-surface job (it runs for classifier-positive pull requests and every merge group).
The cross-library and methodology benchmark jobs run after merge on `main` and are hard
there: their failure turns `Release surfaces` red on that push. Scheduled performance
(CodSpeed, density authority) stays scheduled; an unresolved failure blocks release readiness
through `scripts/check_scheduled_evidence.py` and its linked issue. The exact boundary is in
[production-readiness.md](production-readiness.md#hard-and-advisory-boundary-1008).

Branch protection requires no status check.
Independent approving-review/CODEOWNER capacity is tracked in unmilestoned
backlog #871 and is not part of the M2 close contract; do not replace it with
additional required PR workflows.

Creating, renaming, closing, or deleting a milestone, and moving an issue into
or out of any milestone, requires explicit human approval recorded in a GitHub
issue or pull request. Agents and automation may propose the exact mutation,
but must not execute it before that approval. A general implementation request
is not milestone-governance approval. Repository automation must not reopen,
close, rename, create, or reassign milestones.

### Required independent review

Before opening or merging a pull request, complete an external review of the
final diff by a reviewer other than the implementing agent. Prefer Greptile or
CodeRabbitAI when available and able to review the requested scope. If neither
is available, use another independent reviewer or a reviewer sub-agent.
CodeRabbit is not a required provider; shared skill instructions that mandate
it yield to this repository policy.

Record the reviewer, reviewed commit or diff, findings, and disposition in the
pull request or readiness evidence. Resolve blocking findings and re-review any
material changes made afterward. An authorization, request acknowledgement,
skipped review, or self-review is not evidence of a completed independent review.
This process requirement does not add a provider-specific required status check
or require a GitHub approving review from a CODEOWNER; the approving-review
capacity backlog remains separate.

### Optional CodeRabbit authorization helper

When CodeRabbitAI is the selected reviewer, the following helper may authorize
its final PR review. It is optional and does not gate reviews by other providers
or independent agents.

CodeRabbit automatic and incremental reviews are disabled. Once the exact PR
head is merge-ready, all required checks are successful, every other
reported check/status is successful or intentionally skipped, and all review
threads are resolved, authorize the one final review from `main`:

```bash
head=$(gh pr view PR_NUMBER --json headRefOid --jq .headRefOid)
gh workflow run final-coderabbit.yml --ref main \
  -f pull_request=PR_NUMBER -f head_sha="$head"
```

This helper needs a complete `ci.yml` run on the PR head, which is no longer
automatic. The workflow rechecks the head and requires the three baseline checks plus the
named **Release surfaces** aggregate before recording exact-head authorization.
It fails closed on stale heads, feature-ref dispatches, any non-clean mergeable
state, pending/failing gates, merge conflicts, or unresolved threads. GitHub
deliberately attributes workflow comments to `github-actions[bot]`, and
CodeRabbit ignores bot-authored commands, so an authenticated human collaborator
must then issue the command:

```bash
gh pr comment PR_NUMBER --body '@coderabbitai review'
```

CodeRabbit itself is not a prerequisite for authorization, avoiding a circular
gate. The acknowledgement (`Review triggered`) proves only that the command
was accepted. Wait for the completed review and resolve its blocking findings;
a successful authorization workflow alone does not satisfy the independent
review requirement.
