"""Fast checks of the real local gate's dispatch, cache, and ref contracts.

Only product lane bodies are replaced in fixture copies. The gate's lane
executor, path selection, failure aggregation and Git checks run unchanged.
"""

from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
GATE = (ROOT / "scripts/pre-push.sh").read_text()
HOOK = (ROOT / "scripts/pre-push-hook.sh").read_text()


def git(root: Path, *args: str) -> str:
    return subprocess.check_output(["git", *args], cwd=root, text=True).strip()


@pytest.fixture
def repository(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    root.mkdir()
    git(root, "init", "-q")
    git(root, "config", "user.name", "Gate test")
    git(root, "config", "user.email", "gate@example.invalid")
    (root / "scripts").mkdir()
    # Override only expensive product actions, keeping the real Bash executor
    # and selector. The overrides exist solely in this temporary fixture.
    tasks = re.findall(r"^(\w+)\(\) \{", GATE, re.MULTILINE)
    tasks = [
        task
        for task in tasks
        if task not in {"changed", "need", "lane", "finish_failed", "run_lanes"}
    ]
    overrides = """record() {
  echo "$1" >> "$root/.git/lanes"
  if [[ "${TEST_MUTATE:-}" == dirty ]]; then echo edited >> "$root/input.txt"; fi
  if [[ "${TEST_MUTATE:-}" == commit && ! -f "$root/.git/mutated" ]]; then
    touch "$root/.git/mutated"
    echo committed >> "$root/input.txt"
    git add input.txt; git commit -qm changed
  fi
  [[ "${TEST_FAIL_LANE:-}" != "$1" ]]
}
"""
    overrides += "\n".join(f"{task}() {{ record {task}; }}" for task in tasks)
    marker = "# Lanes share the scripts"
    assert GATE.count(marker) == 1
    (root / "scripts/pre-push.sh").write_text(GATE.replace(marker, overrides + "\n" + marker))
    (root / "scripts/pre-push.sh").chmod(0o755)
    (root / "scripts/pre-push-hook.sh").write_text(HOOK)
    (root / "input.txt").write_text("original\n")
    git(root, "add", ".")
    git(root, "commit", "-qm", "base")
    git(root, "update-ref", "refs/remotes/origin/main", "HEAD")
    bins = root / ".git/bin"
    bins.mkdir()
    for tool in ("cargo", "rustup", "npm", "npx", "node", "uv", "uvx", "make"):
        p = bins / tool
        p.write_text(
            '#!/usr/bin/env bash\nif [[ "$1" == -n ]]; then echo scripts/static-check.py; fi\nexit 0\n'
        )
        p.chmod(0o755)
    return root


def commit_path(root: Path, path: str) -> str:
    target = root / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("fixture\n")
    git(root, "add", ".")
    git(root, "commit", "-qm", "change")
    return git(root, "rev-parse", "HEAD")


def run_gate(root: Path, *args: str, **variables: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["bash", "scripts/pre-push.sh", *args],
        cwd=root,
        env=os.environ | {"PATH": str(root / ".git/bin") + ":" + os.environ["PATH"], **variables},
        capture_output=True,
        text=True,
        timeout=15,
    )


def lanes(root: Path) -> set[str]:
    p = root / ".git/lanes"
    return set(p.read_text().splitlines()) if p.exists() else set()


@pytest.mark.parametrize(
    ("path", "included", "excluded"),
    [
        ("crates/xyg-engine/src/fixture.rs", {"rust", "node_host", "wasm_geo", "wheel"}, set()),
        ("js/src/fixture.ts", {"node_host", "wasm_geo", "conformance"}, {"rust", "python_floor"}),
        ("python/xyg/fixture.py", {"python_tests", "python_floor", "pyplot"}, {"rust", "wasm_geo"}),
        ("tests/test_fixture.py", {"python_tests"}, {"rust", "node_host", "wheel"}),
        ("scripts/shared-fixture.py", {"rust", "node_host", "wheel", "sdist"}, set()),
        ("spec/design/graphforge-compositions.md", {"rust"}, {"node_host", "wheel"}),
    ],
)
def test_changed_paths_choose_product_lanes(repository, path, included, excluded):
    commit_path(repository, path)
    result = run_gate(repository)
    assert result.returncode == 0, result.stdout + result.stderr
    selected = lanes(repository)
    assert included <= selected
    assert not excluded & selected


def test_pass_is_cached_but_all_runs_again(repository):
    commit_path(repository, "tests/test_fixture.py")
    assert run_gate(repository).returncode == 0
    (repository / ".git/lanes").unlink()
    cached = run_gate(repository, TEST_FAIL_LANE="core")
    assert cached.returncode == 0 and "already passed" in cached.stdout
    assert not lanes(repository)
    forced = run_gate(repository, "--all", TEST_FAIL_LANE="core")
    assert forced.returncode != 0
    assert "core" in lanes(repository)


def test_failed_lane_never_records_a_pass(repository):
    commit_path(repository, "crates/xyg-engine/src/fixture.rs")
    result = run_gate(repository, TEST_FAIL_LANE="rust")
    assert result.returncode != 0
    assert "Rust FAILED" in result.stderr
    assert not (repository / ".git/pre-push-passed").exists()


@pytest.mark.parametrize("mutation", ["dirty", "commit"])
def test_files_changed_during_gate_cannot_record_a_pass(repository, mutation):
    commit_path(repository, "tests/test_fixture.py")
    result = run_gate(repository, TEST_MUTATE=mutation)
    assert result.returncode != 0
    assert not (repository / ".git/pre-push-passed").exists()


def test_unchecked_non_head_commit_is_refused(repository):
    original = git(repository, "rev-parse", "HEAD")
    commit_path(repository, "tests/test_fixture.py")
    result = run_gate(repository, original)
    assert result.returncode != 0
    assert "check out" in result.stderr
    assert not lanes(repository)


def test_hook_checks_every_ref_and_reuses_successes(repository):
    commit = commit_path(repository, "tests/test_fixture.py")
    zeros = "0" * 40
    refs = f"refs/heads/a {commit} refs/heads/a {zeros}\nrefs/heads/b {commit} refs/heads/b {zeros}\nrefs/heads/deleted {zeros} refs/heads/deleted {commit}\n"
    result = subprocess.run(
        ["bash", "scripts/pre-push-hook.sh"],
        cwd=repository,
        input=refs,
        env=os.environ | {"PATH": str(repository / ".git/bin") + ":" + os.environ["PATH"]},
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "already passed" in result.stdout
    # An unchecked old commit in a second pushed branch must still reject.
    old = git(repository, "rev-parse", "origin/main")
    result = subprocess.run(
        ["bash", "scripts/pre-push-hook.sh"],
        cwd=repository,
        input=refs + f"refs/heads/old {old} refs/heads/old {zeros}\n",
        env=os.environ | {"PATH": str(repository / ".git/bin") + ":" + os.environ["PATH"]},
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert result.returncode != 0
