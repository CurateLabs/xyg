#!/usr/bin/env bash
# The quality gate. Every test that can run on a contributor's machine runs
# here, before the push; CI runs only `make check-static`.
#
#   scripts/pre-push.sh [--all] [commit]    (default commit: HEAD)
#
# The paths changed since origin/main select the lanes; --all runs every lane.
# A tree that passed is recorded, so pushing it again runs nothing.
# `make hooks` installs it. spec/design/build-ci.md lists the tools it needs.
set -euo pipefail
cd "$(dirname "$0")/.."
root="$PWD"

# Git exports these to hooks; tests that create their own repositories must not
# inherit them. The scripts and tests read target/ and .venv in this checkout.
unset GIT_DIR GIT_WORK_TREE GIT_INDEX_FILE GIT_PREFIX
unset CARGO_TARGET_DIR VIRTUAL_ENV UV_PROJECT_ENVIRONMENT PYTHONPATH

# Every environment made here uses this Python unless its lane names another:
# the VS Code evidence accepts only a 3.11 or 3.12 server.
export UV_PYTHON=3.12

all=false
if [[ "${1:-}" == --all ]]; then
  all=true
  shift
fi
commit="$(git rev-parse --verify "${1:-HEAD}^{commit}")"
tree="$(git rev-parse "$commit^{tree}")"
passed="$(git rev-parse --path-format=absolute --git-common-dir)/pre-push-passed"

if [[ "$all" == false ]] && grep -qsx "$tree" "$passed"; then
  echo "pre-push: this tree already passed."
  exit 0
fi

# The lanes test the files on disk, so those must be the files being pushed.
if [[ "$tree" != "$(git rev-parse 'HEAD^{tree}')" ]]; then
  echo "pre-push: check out $commit first; it is not the current HEAD and has not passed." >&2
  exit 1
fi
if [[ -n "$(git status --porcelain)" ]]; then
  echo "pre-push: commit or stash local changes first, so the tested tree is the pushed tree." >&2
  git status --short >&2
  exit 1
fi

base="$(git merge-base origin/main "$commit")" || {
  echo "pre-push: no merge base with origin/main; run 'git fetch origin main' first." >&2
  exit 1
}
# Unquoted, so that a non-ASCII name still matches its directory.
files="$(git -c core.quotePath=false diff --name-only --no-renames "$base" "$commit")"
moved="$(git -c core.quotePath=false diff --name-only --no-renames --diff-filter=AD "$base" "$commit")"
# Arguments are alternative patterns for a changed path.
changed() {
  local IFS='|'
  [[ "$all" == true ]] || grep -Eq "$*" <<<"$files"
}

need() {
  local tool missing=()
  for tool in "$@"; do command -v "$tool" >/dev/null || missing+=("$tool"); done
  if ((${#missing[@]})); then
    echo "pre-push: this needs ${missing[*]}; see 'Local gate' in spec/design/build-ci.md" >&2
    return 1
  fi
}

# Python with nothing installed, for the scripts that promise to need nothing.
std() { uv run --isolated --no-project --python 3.12 python "$@"; }
py="$root/.venv/bin/python"

### Shared builds. Each runs once; the lanes read their output.

core() {
  cargo build --release
  # The notebook and density smokes name the Linux file on every platform.
  [[ "$native" == *.so ]] || ln -sf "$(basename "$native")" target/release/libxyg_core.so
}

client() {
  node js/build.mjs
  node --test js/test/package-wasm-contract.test.mjs js/test/package-wasm-manifest.test.mjs
  cargo tree -p xyg-wasm --target wasm32-unknown-unknown --edges normal --prefix none \
    --format '{p}|{f}' --color never >"$work/wasm-tree.txt"
  std scripts/check_wasm_features.py "$work/wasm-tree.txt"
  npm run build:wasm
  std scripts/verify_wasm_assets.py
}

python_env() {
  uv sync --locked --group dev --group codspeed
  # The notebook journeys need Jupyter, and tests that need its Tornado and
  # WebSocket packages skip without it.
  uv pip install --python "$py" jupyterlab==4.6.5 ipykernel==7.4.0
}

### Lanes

core_contracts() {
  local core="$work/graphforge" pin
  pin="$(std -c 'import json; print(json.load(open("tests/fixtures/graphforge/core/0.6.0-rc.7/provenance.json"))["commit"])')"
  [[ "$pin" =~ ^[0-9a-f]{40}$ ]] || return 1
  git clone --quiet --filter=blob:none --no-checkout https://github.com/CurateLabs/graphforge "$core"
  git -C "$core" fetch --quiet origin "$pin"
  std scripts/sync_graphforge_contract_corpus.py --core-repo "$core"
  std scripts/sync_graphforge_contract_corpus.py --core-repo "$core" --output tests/fixtures/graphforge/core/0.6.0-rc.5
  std scripts/sync_graphforge_contract_corpus.py --core-repo "$core" --output tests/fixtures/graphforge/core/0.6.0-rc.7
}

rust() {
  cargo test --workspace
  cargo clippy --workspace --all-targets -- -D warnings
  cargo run -p xyg-wasm --bin xyts_conformance -- --check
}

node_host() {
  local t=packages/xy-node/test bundle
  # With the WASM path set, the overview tests check both hosts and compare them.
  XYG_GEO_OVERVIEW_WASM="$wasm" XYG_GEO_MEMBERS_REPORT="$work/geo-overview-members-hosts.json" \
    npm test --prefix packages/xy-node
  # These are outside the package's own test list.
  cargo build -p xyg-wasm --bin geo_scene_conformance --bin geo_viewport_conformance --bin geo_layers_conformance
  node --test $t/geo-wasm-parity.test.mjs $t/geo-scale-wasm-parity.test.mjs $t/geo-scene-wasm-parity.test.mjs \
    $t/geo-viewport-wasm-parity.test.mjs $t/geo-catalog-wasm-parity.test.mjs \
    $t/geo-selected-publication-hosts.test.mjs $t/geo-overview-member-retirement.test.mjs \
    $t/graph-session-wire.test.mjs js/test/graph-picked-golden-migration.test.mjs \
    js/test/graph-host-transport.test.mjs
  node scripts/gen_geo_hierarchy_node.mjs --check
  node scripts/gen_geo_overview_hosts.mjs --check
  for bundle in packages/xy-client/dist python/xyg/static; do
    node -e "import('./$bundle/index.js').then(m => { if (!m.default.render) throw new Error('no render export'); })"
    node --check "$bundle/standalone.js"
  done
  node scripts/filter_tier_c_conformance.mjs
  std scripts/audit_host_parity_landing.py
}

wasm_geo() {
  local evidence=spec/performance
  XYG_FRAME_LEASE_WASM="$wasm" node scripts/geo_frame_leases_conformance.mjs
  node scripts/geo_overview_membership_engine_conformance.mjs
  XYG_GEO_DOMAIN_MEMBERS_REPORT="$work/geo-overview-domain-members.json" node scripts/geo_overview_domain_members_conformance.mjs
  XYG_GEO_RECOVERY_REPORT="$work/geo-allocation-recovery.json" node scripts/geo_allocation_recovery_conformance.mjs
  XYG_SELECTED_MUTATION_REPORT="$work/geo-selected-mutation-recovery.json" \
    XYG_SELECTED_MUTATION_BASELINE="$root/$evidence/geo-selected-mutation-recovery-2026-10-09/legacy-baseline.json" \
    node scripts/geo_selected_mutation_recovery_conformance.mjs
  XYG_SELECTED_PUBLICATION_REPORT="$work/geo-selected-publication-recovery.json" \
    XYG_SELECTED_PUBLICATION_BASELINE="$root/$evidence/geo-selected-publication-recovery-2026-10-09/legacy-baseline.json" \
    node scripts/geo_selected_publication_recovery_conformance.mjs
  XYG_SNAPSHOT_RECOVERY_REPORT="$work/geo-snapshot-recovery.json" node scripts/geo_snapshot_recovery_conformance.mjs
  node scripts/gen_geo_overview_wire.mjs --check
  node scripts/geo_overview_conformance.mjs
  node scripts/gen_geo_selected_wire.mjs --check
  node scripts/geo_selected_conformance.mjs
  node scripts/geo_hierarchy_conformance.mjs
  node scripts/geo_selected_hierarchy_conformance.mjs
  XYG_SELECTED_HIERARCHY_REPORT="$work/geo-hierarchy-recovery.json" node scripts/geo_hierarchy_recovery_conformance.mjs

  XYG_SELECTED_HTML="$work/selected-snapshot.html" node scripts/geo_selected_snapshot_conformance.mjs
  XYG_OVERVIEW_PAINT_REPORT="$work/geo-overview-painter.json" node scripts/geo_overview_painter_snapshot_conformance.mjs

  node scripts/wasm_foundation_smoke.mjs
  node scripts/geo_wasm_smoke.mjs
  node scripts/geo_catalog_wasm_smoke.mjs
  node scripts/geo_controller_wasm_smoke.mjs
  node scripts/geo_source_parser_smoke.mjs
  node scripts/geo_retained_wasm_smoke.mjs
  XYG_OVERVIEW_CONTROLLER_REPORT="$work/geo-overview-controller.json" node scripts/geo_overview_controller_smoke.mjs
  XYG_OVERVIEW_BINARY_REPORT="$work/geo-overview-binary.json" node scripts/geo_overview_binary_smoke.mjs
  XYG_SELECTED_MUTATION_REPORT="$work/geo-selected-mutation-hosts.json" node scripts/geo_selected_mutation_hosts_smoke.mjs
  XYG_SELECTED_PUBLICATION_REPORT="$work/geo-selected-publication-hosts.json" node scripts/geo_selected_publication_hosts_smoke.mjs
  XYG_MEMBER_RETIREMENT_REPORT="$work/geo-member-retirement.json" node scripts/geo_member_retirement_smoke.mjs
  XYG_HIERARCHY_ADMISSION_REPORT="$work/geo-hierarchy-admission-hosts.json" node scripts/geo_hierarchy_admission_hosts_smoke.mjs
  XYG_HIERARCHY_CAPTURE_REPORT="$work/geo-hierarchy-capture.json" node scripts/geo_hierarchy_capture_smoke.mjs
  XYG_SELECTED19_CAPTURE_REPORT="$work/geo-selected19-capture.json" node scripts/geo_selected19_capture_smoke.mjs
  XYG_GEO_NATIVE_OVERVIEW_REPORT="$work/geo-native-overview-host.json" node tests/browser/geo_native_overview_host_test.mjs

  export XYG_MAPLIBRE_DIST="$root/node_modules/maplibre-gl/dist"
  export XYG_M6_PAINTER_FIXTURE="$work/painter.bin" XYG_PAINTER_FIXTURE="$work/painter.bin"
  cargo test -p xyg-engine triangle_batch_and_image
  node tests/browser/geo_painter_test.mjs
  node tests/browser/external_gl_test.mjs
  node tests/browser/painter_rotated_label_test.mjs
  node tests/browser/painter_tick_strategy_test.mjs

  node scripts/graphforge_wasm_smoke.mjs
}

pyodide() {
  local out="$work/pyodide" wheel
  rustup target add wasm32-unknown-emscripten
  CIBW_BUILD=cp314-pyodide_wasm32 CIBW_PYODIDE_VERSION=314.0.0 \
    CIBW_BEFORE_BUILD_PYODIDE='cargo build --release --target wasm32-unknown-emscripten' \
    CIBW_ENVIRONMENT_PYODIDE='XYG_REQUIRE_CARGO=1 XYG_SKIP_CARGO=1 XYG_CARGO_TARGET=wasm32-unknown-emscripten XYG_WHEEL_PLATFORM=pyemscripten_2026_0_wasm32 RUSTFLAGS="-C panic=abort"' \
    uvx --from cibuildwheel==4.1.0 cibuildwheel --platform pyodide --output-dir "$out"
  wheel="$(echo "$out"/*.whl)"
  # The smoke writes its driver, and resolves the runtime, in the working directory.
  cd "$out"
  npm install --no-save --package-lock=false pyodide@314.0.0
  std "$root/scripts/pyodide_load_smoke.py" "$wheel"
}

# The test files that name a changed file, or name a script that does. A common
# name such as README.md selects many more than it needs; none are left out for it.
related_tests() {
  local seen="$files" frontier="$files" names
  while [[ -n "$frontier" ]]; do
    names="$(sed -E 's#.*/##; s#\.(py|mjs)$##' <<<"$frontier" | sort -u)"
    frontier="$({ git grep -lwIF -e "$names" -- tests 'scripts/*.py' 'benchmarks/*.py' 'examples/*.py' '*.mjs' || true; } |
      sort -u | comm -23 - <(sort -u <<<"$seen"))"
    seen+="$([[ -z "$frontier" ]] || printf '\n%s' "$frontier")"
  done
  {
    # Tests that look files up by pattern never name them.
    git grep -lE 'glob\(|ls-files' -- 'tests/test_*.py'
    echo tests/test_graphforge_contract_corpus.py
    grep -E '^tests/(.*/)?test_[^/]*\.py$' <<<"$seen" || true
  } | sort -u | while read -r name; do [[ ! -f "$name" ]] || echo "$name"; done
}

python_tests() {
  "$py" scripts/check_public_api.py
  "$py" scripts/check_typing.py
  export XYG_TEST_CHROMIUM="$XYG_CHROMIUM" XY_REQUIRE_BROWSER=1
  if [[ "$full_python" == true ]]; then
    local chunked=(tests/test_chunked_live.py tests/test_chunked_lifecycle.py tests/test_chunked_installed.py)
    "$py" -m pytest -q "${chunked[@]}"
    "$py" -m pytest -q "${chunked[@]/#/--ignore=}"
  else
    related_tests >"$work/related-tests.txt"
    echo "pre-push: no product code changed; running $(wc -l <"$work/related-tests.txt") related test files of the full suite"
    "$py" -m pytest -q "@$work/related-tests.txt"
  fi
}

python_floor() {
  local venv="$work/python-floor"
  uv venv "$venv" --python 3.11
  # Pillow and PyArrow are test readers; the package itself does not need them.
  uv pip install -p "$venv/bin/python" -e . "pytest>=8,<9" "pyyaml>=6" "pillow>=10" "pyarrow>=15"
  "$venv/bin/python" scripts/check_public_api.py
  "$venv/bin/python" -m pytest -q
}

pyplot() {
  local venv="$work/pyplot"
  uv venv "$venv"
  uv pip install -p "$venv/bin/python" -e . --group dev
  uv pip install -p "$venv/bin/python" matplotlib==3.11.0
  export MPLBACKEND=Agg
  "$venv/bin/python" -c "import matplotlib; assert matplotlib.__version__ == '3.11.0'"
  "$venv/bin/python" scripts/sync_matplotlib_compat.py --check
  "$venv/bin/python" -m pytest -q -rs tests/pyplot
  "$venv/bin/python" -m pytest -q -rs tests/test_named_colorbar_comparison.py
}

browser_smokes() {
  std scripts/abi_smoke.py
  std scripts/render_smoke_nonumpy.py "$XYG_CHROMIUM"
  std scripts/density_tile_smoke.py "$XYG_CHROMIUM"
  std scripts/polar_parity_smoke.py "$XYG_CHROMIUM"
  std scripts/append_stream_smoke.py "$XYG_CHROMIUM"
  std scripts/png_export_smoke.py
  node scripts/graphforge_webview_smoke.mjs
  node tests/browser/geo_live_host_test.mjs
  node tests/browser/geo_live_pointer_test.mjs
  node tests/browser/geo_mounted_temporal_test.mjs
  XYG_GEO_SELECTED=0 XYG_GEO_AGGREGATE=1 node tests/browser/geo_mounted_temporal_test.mjs
  XYG_GEO_HIERARCHY=1 node tests/browser/geo_mounted_temporal_test.mjs
  "$py" scripts/smoke_render.py "$XYG_CHROMIUM"
  "$py" scripts/polar_phase7_smoke.py "$XYG_CHROMIUM"
  "$py" scripts/app_lifecycle_smoke.py "$XYG_CHROMIUM"
  "$py" scripts/visual_regression_smoke.py "$XYG_CHROMIUM"
  "$py" scripts/step_tier_smoke.py "$XYG_CHROMIUM"
  "$py" scripts/interaction_stress_smoke.py "$XYG_CHROMIUM"
  "$py" benchmarks/bench_dashboard.py --chart-counts 10,20,50,60 --chromium "$XYG_CHROMIUM" --json "$work/dashboard.json"
  "$py" scripts/verify_benchmark_report.py "$work/dashboard.json" --kind dashboard-browser
}

consumer_apps() {
  # It installs a wheel of its own, which must find its own native core.
  unset XYG_NATIVE_LIB
  "$py" scripts/consumer_apps_smoke.py --chromium "$XYG_CHROMIUM"
}

# The classic Notebook environment, shared with VS Code's Jupyter server.
notebook7="notebook7"
notebook7_env() {
  [[ ! -f "$work/$notebook7/ready" ]] || return 0
  uv venv --python "$py" --clear "$work/$notebook7"
  uv pip install --python "$work/$notebook7/bin/python" notebook==7.5.8 jupyterlab==4.5.11 ipykernel==7.4.0 \
    anywidget==0.11.0 numpy==2.4.6 pillow==13.0.0 pytest==9.2.0
  touch "$work/$notebook7/ready"
}

jupyter_notebooks() {
  local frontend dpr args
  notebook7_env
  for frontend in jupyterlab notebook7; do
    args=()
    if [[ "$frontend" == notebook7 ]]; then
      args=(--frontend notebook7)
      export XYG_GRAPH_JUPYTER="$work/$notebook7/bin/jupyter-notebook"
    fi
    XYG_GRAPH_NOTEBOOK_REPORT="$work/graph-$frontend.json" \
      node scripts/graph_notebook_progressive_smoke.mjs ${args[@]+"${args[@]}"}
    "$py" scripts/verify_graph_notebook_report.py "$work/graph-$frontend.json" --require-routed --frontend "$frontend"
    for dpr in 1 2; do
      XYG_GRAPH_REGION_DPR=$dpr XYG_GRAPH_REGION_REPORT="$work/graph-regions-$frontend-dpr$dpr.json" \
        node scripts/graph_notebook_regions_smoke.mjs ${args[@]+"${args[@]}"}
    done
  done
}

vscode_notebooks() {
  need xvfb-run
  local cohort="$work/vscode" server="$work/$notebook7/bin/python" xvfb
  notebook7_env
  uv pip install --python "$server" nbclassic==1.3.3 ipywidgets==8.1.9 widgetsnbextension==4.0.16 jupyterlab_widgets==3.0.17
  "$py" scripts/install_vscode_graph_notebook.py --output "$cohort"
  xvfb=(xvfb-run --auto-servernum "--server-args=-screen 0 1280x900x24" "$py" scripts/graph_vscode_notebook_smoke.py
    --code "$cohort/application/VSCode-linux-x64/code" --extensions "$cohort/extensions" --server-python "$server")
  "${xvfb[@]}" --output "$work/vscode-journey"
  "$py" scripts/verify_vscode_graph_notebook_report.py "$work/vscode-journey"
  "${xvfb[@]}" --regions --output "$work/vscode-regions"
  "$py" scripts/verify_vscode_graph_regions_report.py "$work/vscode-regions"
}

conformance() {
  npx playwright install chromium firefox webkit
  local run=()
  if [[ "$(uname -s)" == Linux ]]; then
    need xvfb-run
    run=(xvfb-run --auto-servernum "--server-args=-screen 0 1280x720x24")
  fi
  MOZ_WEBRENDER=1 XY_CONFORMANCE_HEADFUL=1 ${run[@]+"${run[@]}"} node scripts/browser_conformance.mjs || {
    echo "pre-push: if WebKit is missing system libraries, run 'npx playwright install-deps webkit'" >&2
    return 1
  }
}

authored_scenes() {
  "$py" scripts/generate_authored_scene_benchmark.py --output-dir "$work/scenes-python"
  node packages/xy-node/scripts/generate_authored_scene_benchmark.mjs --output-dir "$work/scenes-node"
  "$py" scripts/verify_authored_scene_artifacts.py "$work/scenes-python" "$work/scenes-node"
}

wheel() {
  unset XYG_NATIVE_LIB
  local dist="$work/wheel" venv="$work/wheel-smoke" whl size
  XYG_REQUIRE_CARGO=1 XYG_REQUIRE_WASM=1 uv build --wheel --out-dir "$dist"
  if [[ "$(uname -s)" == Linux ]]; then
    uvx --with patchelf auditwheel repair "$dist"/*.whl -w "$work/wheel-repaired"
    dist="$work/wheel-repaired"
  fi
  whl="$(echo "$dist"/*.whl)"
  std scripts/verify_wheel.py "$whl" --expect-native --require-wasm
  size="$(wc -c <"$whl")"
  echo "wheel size: $((size)) bytes (limit 15728640)"
  ((size <= 15728640)) || return 1
  uv venv "$venv"
  uv pip install -p "$venv" "$whl" numpy anywidget ty==0.0.57
  "$venv/bin/python" -c "import xyg, xyg.kernels as k; assert k.BACKEND == 'native', k.BACKEND"
  std scripts/verify_wheel.py "$whl" --expect-native --installed-python "$venv/bin/python"
  std scripts/check_typing.py --consumer-only --python-executable "$venv/bin/python" --ty-executable "$venv/bin/ty"
}

# xyg without its native core imports, and says how to get the core.
expect_clear_error() {
  "$1" - <<'PY'
import importlib.metadata as metadata

import xyg

assert xyg.__version__ == metadata.version("xyg")
try:
    import xyg.kernels  # noqa: F401
except ImportError as err:
    assert "native Rust core" in str(err), err
    assert "rustup.rs" in str(err), err
else:
    raise SystemExit("expected ImportError without the native core")
PY
}

# A fresh clone has no native core to find, and this PATH has no cargo.
without_rust() {
  unset XYG_NATIVE_LIB
  local clone="$work/without-rust/src" shadow="$work/without-rust/bin" dist="$work/without-rust/dist" venv="$work/without-rust/venv"
  local path="" dir whl
  mkdir -p "$shadow"
  while IFS= read -r -d : dir; do
    if [[ -x "$dir/cargo" ]]; then
      # The directory may hold other needed tools; link all of it but cargo.
      find "$dir" -mindepth 1 -maxdepth 1 ! -name cargo -exec ln -sf {} "$shadow/" \;
      dir="$shadow"
    fi
    path+="${path:+:}$dir"
  done <<<"$PATH:"
  export PATH="$path"
  if command -v cargo >/dev/null; then return 1; fi
  git -c advice.detachedHead=false clone --quiet --shared "$root" "$clone"
  (cd "$clone" && uv build --wheel --out-dir "$dist")
  whl="$(echo "$dist"/*-py3-none-any.whl)"
  std scripts/verify_wheel.py "$whl" --expect-pure
  uv venv "$venv"
  uv pip install -p "$venv" "$whl" numpy anywidget
  expect_clear_error "$venv/bin/python"
}

sdist() {
  unset XYG_NATIVE_LIB
  local dist="$work/sdist" archive
  XYG_REQUIRE_WASM=1 uv build --sdist --out-dir "$dist"
  archive="$(echo "$dist"/*.tar.gz)"
  std scripts/verify_sdist.py "$archive" --require-wasm
  uv venv "$dist/native"
  XYG_REQUIRE_CARGO=1 uv pip install --no-cache -p "$dist/native" "$archive" numpy anywidget
  "$dist/native/bin/python" - <<'PY'
import importlib.metadata as metadata

import xyg
import xyg.kernels as kernels

assert xyg.__version__ == metadata.version("xyg")
assert kernels.BACKEND == "native", kernels.BACKEND
PY
  uv venv "$dist/coreless"
  XYG_SKIP_CARGO=1 uv pip install --no-cache -p "$dist/coreless" "$archive" numpy anywidget
  expect_clear_error "$dist/coreless/bin/python"
}

documentation() {
  npm ci --prefix docs/app
  npm run check --prefix docs/app
  npm run build --prefix docs/app
  npm run test --prefix docs/app
  "$py" scripts/verify_docs_quickstart.py
  node docs/app/scripts/browser-smoke.mjs
  uvx pre-commit run docs-app-codespell --all-files
}

# Small runs of the benchmark harnesses. They check report contracts and
# payload bytes, never timing.
benchmark_harness() {
  local out="$work/bench" verify=scripts/verify_benchmark_report.py
  mkdir -p "$out"
  # The density worker nests its own directories here, and Chromium aborts when
  # the path of its Unix socket passes 108 bytes.
  export TMPDIR=/tmp
  std scripts/bench_native.py --sizes 1e5,1e6
  "$py" scripts/bench.py --sizes 1e5,1e6
  "$py" benchmarks/bench_dual_host_graph.py --sizes 1000
  "$py" benchmarks/bench_parity_kernels.py --sizes 100000 --no-baseline
  "$py" benchmarks/bench_scale_all_charts.py --profile smoke
  node benchmarks/bench_scale_all_charts_node.mjs --profile smoke
  "$py" benchmarks/bench_tier3_pyramid.py >"$out/tier3-python.json"
  node benchmarks/bench_tier3_pyramid_node.mjs >"$out/tier3-node.json"
  std scripts/verify_tier3_pyramid_report.py "$out/tier3-python.json" --check-local --expect-commit "$commit" --native "$native"
  std scripts/verify_tier3_pyramid_report.py "$out/tier3-node.json" --check-local --expect-commit "$commit" --native "$native"

  "$py" benchmarks/bench_density_e2e.py --points 250000 --chrome "$XYG_CHROMIUM" \
    --timeout 180 --max-rss-gib 4 --max-disk-gib 1 --output "$out/density.json"
  std scripts/verify_density_e2e_report.py "$out/density.json" --sha "$commit"
  "$py" benchmarks/bench_density_e2e.py --workload colored-spill --points 16384 --chunk-points 4096 \
    --chrome "$XYG_CHROMIUM" --timeout 180 --max-rss-gib 4 --max-disk-gib 1 \
    --output "$out/spill.json" --colored-browser-report "$out/spill-browser.json"
  std scripts/verify_density_spill_report.py "$out/spill.json" --artifact-root "$root"
  std scripts/verify_density_spill_browser_report.py "$out/spill-browser.json" \
    --host-report "$out/spill.json" --sha "$commit" --artifact-root "$root"

  "$py" benchmarks/bench_graph_scale.py --profile smoke --chromium "$XYG_CHROMIUM" --out "$out/graph-scale.json"
  "$py" $verify "$out/graph-scale.json" --kind graph-scale --expect-commit "$commit"
  "$py" benchmarks/bench_workflows.py --profile smoke --reps 1 --json "$out/workflows.json"
  "$py" $verify "$out/workflows.json" --kind workflow-native
  "$py" benchmarks/bench_line.py --sizes 1e4,1e5 --json "$out/line.json"
  "$py" $verify "$out/line.json" --kind line-decimation
  "$py" benchmarks/bench_install.py --packages xyg --json "$out/install.json"
  "$py" $verify "$out/install.json" --kind install-footprint

  "$py" benchmarks/bench_scatter_native.py --sizes 1e5,1e6,1e7 --production --json "$out/scatter.json"
  "$py" $verify "$out/scatter.json" --kind scatter-native
  "$py" benchmarks/bench_transport.py --n 1e6 --reps 1 --browser-reps 1 \
    --chromium "$XYG_CHROMIUM" --require-browser --json "$out/transport.json"
  "$py" $verify "$out/transport.json" --kind transport-loopback
  std scripts/check_regressions.py --payload-only --scatter "$out/scatter.json" --transport "$out/transport.json"
}

lane() {
  local name="$1" start=$SECONDS
  shift
  echo "pre-push: $name"
  # A function called in a condition loses `set -e`, so run it in a subshell.
  set +e
  (set -e; "$@")
  local status=$?
  set -e
  if ((status)); then
    failed+=("$name")
    echo "pre-push: $name FAILED ($((SECONDS - start))s)" >&2
  else
    echo "pre-push: $name passed ($((SECONDS - start))s)"
  fi
}

finish_failed() {
  printf 'pre-push: failed: %s\n' "${failed[@]}" >&2
  exit 1
}

# What each lane reads. `product` is everything that ships.
rust='^(crates/|vendor/|\.cargo/|Cargo\.(toml|lock)$|rust-toolchain\.toml$)'
js='^(js/|packages/xy-client/|package(-lock)?\.json$)'
node='^packages/'
python='^(python/|pyproject\.toml$|uv\.lock$|hatch_build\.py$)'
product="$rust|$js|$node|$python"

run_lanes() {
  if changed '^python/xyg/graphforge-compatibility\.json$'; then lane "GraphForge contract corpus" core_contracts; fi
  # A crate test compares this spec's ledger with the code.
  if changed "$rust" '^spec/design/graphforge-compositions\.md$'; then lane "Rust" rust; fi
  # A Node test imports this test file's helpers.
  if changed "$rust" "$js" "$node" '^python/xyg/' '^tests/test_temporal_graph_frozen\.py$'; then
    lane "Node host and parity" node_host
  fi
  if changed "$rust" "$js" "$node"; then lane "WASM and geographic conformance" wasm_geo; fi
  if changed "$rust" "$python"; then lane "Pyodide wheel" pyodide; fi
  lane "Python tests" python_tests
  # Benchmark bodies assert correctness; each runs once, with no timing.
  if [[ "$full_python" == true ]]; then lane "benchmark oracles" make check-bench-oracles PYTHON="$py"; fi
  if changed "$python"; then lane "Python 3.11" python_floor; fi
  if changed "$rust" "$python" '^tests/(pyplot/|test_named_colorbar_comparison\.py$)' '^spec/matplotlib/'; then
    lane "pyplot against Matplotlib" pyplot
  fi
  if changed "$product"; then lane "browser smokes" browser_smokes; fi
  if changed "$product" '^tests/test_streamlit_'; then lane "consumer apps" consumer_apps; fi
  if changed "$product"; then
    lane "Jupyter graph notebooks" jupyter_notebooks
    if [[ "$(uname -sm)" == "Linux x86_64" ]]; then
      lane "VS Code graph notebooks" vscode_notebooks
    else
      skipped+=("VS Code graph notebooks: the pinned VS Code build is for Linux x86_64")
    fi
  fi
  if changed "$js" '^python/xyg/config\.py$'; then lane "browser conformance" conformance; fi
  if changed "$rust" "$node" "$python"; then lane "authored Scenes" authored_scenes; fi
  if changed "$product" '^(LICENSE|README\.md)$'; then
    lane "wheel" wheel
    lane "install without Rust" without_rust
  fi
  # The source distribution compiles the crates twice from scratch, so it runs
  # only when packaging or the set of files changed.
  if changed '^(pyproject\.toml|hatch_build\.py|Cargo\.(toml|lock)|crates/[^/]+/Cargo\.toml|\.gitignore|LICENSE|[A-Z]+\.md)$' \
    '^vendor/' || grep -Eq "$product" <<<"$moved"; then
    lane "source distribution" sdist
  fi
  if changed '^docs/' '^(js|python|crates)/' '^(Cargo\.(toml|lock)|rust-toolchain\.toml|hatch_build\.py|pyproject\.toml|uv\.lock|package-lock\.json)$' \
    '^\.pre-commit-config\.yaml$'; then
    lane "documentation" documentation
  fi
  if changed "$product"; then lane "benchmark harness" benchmark_harness; fi
}

# Lanes share the scripts, examples, fixtures and the specs that tests read, so a
# change to one of those runs every lane. Test files are selected by name, and the
# static lane covers its own scripts.
if [[ "$all" == false ]]; then
  static="$(make -n check-static)"
  while IFS= read -r file; do
    if [[ "$static" != *"$file"* ]]; then
      echo "pre-push: lanes share $file, so every lane runs."
      all=true
      break
    fi
  done < <(grep -E '^(scripts|examples|tests|benchmarks)/|^spec/(abi|wasm)/|^spec/design/.*\.json$|^spec/performance/(graph-picked-|graph-s5b-|temporal-|geo-selected-)' <<<"$files" |
    grep -Ev '\.md$|^(tests|benchmarks)/(.*/)?(test_[^/]*|conftest)\.py$|^scripts/pre-push-hook\.sh$')
fi

full_python=false
if changed "$product" '^tests/(.*/)?conftest\.py$' '^benchmarks/test_codspeed_'; then full_python=true; fi

failed=()
skipped=()
work="$(mktemp -d "${TMPDIR:-/tmp}/xyg-pre-push-XXXXXX")"
# Reports and screenshots are the evidence for a failure, so a failed run keeps them.
trap '[[ $? -ne 0 && -n "$(ls -A "$work")" ]] && echo "pre-push: reports are in $work" >&2 || rm -rf "$work"' EXIT

need uv
lane "static checks" make check-static

if [[ -n "$files" || "$all" == true ]]; then
  need cargo rustup node npm uvx
  case "$(uname -s)" in
    Darwin) native="$root/target/release/libxyg_core.dylib" ;;
    *) native="$root/target/release/libxyg_core.so" ;;
  esac
  wasm="$root/packages/xy-client/dist/xyg-wasm.wasm"
  export XYG_NATIVE_LIB="$native"

  rustup target add wasm32-unknown-unknown
  npm ci
  npm ci --prefix packages/xy-node
  # Later lanes would test a stale or missing artifact, so a failed build ends the run.
  lane "build native core" core
  lane "build client and WASM" client
  lane "install Python environment" python_env
  if ((${#failed[@]})); then finish_failed; fi
  npx playwright install chromium
  XYG_CHROMIUM="$(node -p "require('playwright').chromium.executablePath()")"
  export XYG_CHROMIUM
  run_lanes
fi

if ((${#skipped[@]})); then printf 'pre-push: NOT RUN: %s\n' "${skipped[@]}" >&2; fi
if ((${#failed[@]})); then finish_failed; fi
if [[ "$tree" != "$(git rev-parse 'HEAD^{tree}')" ]]; then
  echo "pre-push: HEAD changed during the run, so the lanes may have tested both trees; run it again." >&2
  exit 1
fi
if [[ -n "$(git status --porcelain)" ]]; then
  echo "pre-push: the checks changed the tree; commit or discard this first:" >&2
  git status --short >&2
  exit 1
fi
echo "$tree" >>"$passed"
echo "pre-push: passed in ${SECONDS}s."
