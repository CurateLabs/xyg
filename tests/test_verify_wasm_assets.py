"""Packaged WASM assets: a missing or stale artifact must fail early and name itself (#1005)."""

from __future__ import annotations

import base64
import gzip
import hashlib
import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from scripts import verify_wasm_assets as gate

REPO = Path(__file__).resolve().parents[1]
SCRIPT = REPO / "scripts" / "verify_wasm_assets.py"
WASM = gate.WASM_MAGIC + b"fixture-module-bytes"
CLASSIC_WORKER = "(()=>{/* classic worker */})();"
# js/package-wasm.mjs embeds gzip(module) as base64 (#1131).
GZIP_BASE64 = base64.b64encode(gzip.compress(WASM, mtime=0)).decode()


def _make_root(tmp_path: Path) -> Path:
    """A synthetic checkout holding only what the verifier reads, plus valid assets."""
    root = tmp_path / "checkout"
    (root / "spec" / "wasm").mkdir(parents=True)
    shutil.copy2(REPO / "spec" / "wasm" / "abi.json", root / "spec" / "wasm" / "abi.json")
    abi = json.loads((root / "spec" / "wasm" / "abi.json").read_text(encoding="utf-8"))
    digest = hashlib.sha256(WASM).hexdigest()
    meta = {
        "schema_version": 1,
        "artifact": "xyg-wasm.wasm",
        "sha256": digest,
        "bytes": len(WASM),
        "abi_version": abi["abi_version"],
        "scene_version": abi["scene_version"],
        "painter_version": abi["painter_version"],
    }
    inline = (
        f'globalThis.__xygInlineWasm={{sha256:"{digest}",bytes:{len(WASM)},encoding:"gzip",'
        f'base64:"{GZIP_BASE64}",classicWorkerSource:{json.dumps(CLASSIC_WORKER)}}};\n'
    )
    for location in gate.LOCATIONS:
        directory = root / location
        directory.mkdir(parents=True)
        (directory / "xyg-wasm.wasm").write_bytes(WASM)
        (directory / "xyg-wasm-inline.js").write_text(inline, encoding="utf-8")
        (directory / "xyg-wasm.manifest.json").write_text(json.dumps(meta), encoding="utf-8")
        (directory / "wasm-worker.js").write_text("worker", encoding="utf-8")
    (root / "packages/xy-client/dist/wasm-inline-worker.js").write_text(
        CLASSIC_WORKER, encoding="utf-8"
    )
    return root


def _replace_inline(root: Path, location: str, old: str, new: str) -> None:
    inline = root / location / "xyg-wasm-inline.js"
    text = inline.read_text(encoding="utf-8")
    assert old in text
    inline.write_text(text.replace(old, new), encoding="utf-8")


def _cli(root: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-I", str(SCRIPT), "--root", str(root)],
        capture_output=True,
        text=True,
        check=False,
    )


def test_complete_assets_are_accepted(tmp_path: Path) -> None:
    root = _make_root(tmp_path)
    assert gate.verify(root) == []
    assert _cli(root).returncode == 0


def test_clean_checkout_fails_early_with_one_actionable_diagnostic(tmp_path: Path) -> None:
    """The #1005 state: generated assets are absent (not committed, §33)."""
    root = tmp_path / "clean"
    (root / "spec" / "wasm").mkdir(parents=True)
    shutil.copy2(REPO / "spec" / "wasm" / "abi.json", root / "spec" / "wasm" / "abi.json")

    result = _cli(root)

    assert result.returncode == 1
    assert result.stdout == ""
    for location in gate.LOCATIONS:
        assert f"{location}: missing xyg-wasm.wasm" in result.stderr
    assert "node js/build.mjs && npm run build:wasm" in result.stderr
    assert "wasm-assets" in result.stderr
    assert "Traceback" not in result.stderr


@pytest.mark.parametrize("location", gate.LOCATIONS)
@pytest.mark.parametrize("name", [*gate.PACKAGED, *gate.CLIENT])
def test_every_withheld_asset_is_named(tmp_path: Path, location: str, name: str) -> None:
    root = _make_root(tmp_path)
    (root / location / name).unlink()

    errors = gate.verify(root)

    assert len(errors) == 1
    assert errors[0].startswith(f"{location}: missing ") and name in errors[0]
    assert _cli(root).returncode == 1


def _rewrite_manifest(root: Path, location: str, **changes: object) -> None:
    path = root / location / "xyg-wasm.manifest.json"
    meta = json.loads(path.read_text(encoding="utf-8"))
    meta.update(changes)
    path.write_text(json.dumps(meta), encoding="utf-8")


def _corrupt_inline_base64(root: Path) -> None:
    """Damage only the embedded payload in both copies, so the copies still agree."""
    for location in gate.LOCATIONS:
        inline = root / location / "xyg-wasm-inline.js"
        inline.write_text(
            inline.read_text(encoding="utf-8").replace(GZIP_BASE64, "AA=="),
            encoding="utf-8",
        )


@pytest.mark.parametrize("location", gate.LOCATIONS)
def test_stale_or_tampered_assets_are_rejected(tmp_path: Path, location: str) -> None:
    mutations = {
        "bytes differ from manifest": lambda r: (r / location / "xyg-wasm.wasm").write_bytes(
            gate.WASM_MAGIC + b"older-build"
        ),
        "stale ABI": lambda r: _rewrite_manifest(r, location, abi_version=1),
        "stale scene": lambda r: _rewrite_manifest(r, location, scene_version=1),
        "stale painter": lambda r: _rewrite_manifest(r, location, painter_version=1),
        "inline copy is another module": lambda r: (r / location / "xyg-wasm-inline.js").write_text(
            f'globalThis.__xygInlineWasm={{sha256:"{"0" * 64}",bytes:1,encoding:"gzip",base64:"AA==",'
            f"classicWorkerSource:{json.dumps(CLASSIC_WORKER)}}};\n",
            encoding="utf-8",
        ),
        "inline base64 differs while its declared hash is intact": _corrupt_inline_base64,
        "inline payload is the uncompressed module": lambda r: _replace_inline(
            r, location, GZIP_BASE64, base64.b64encode(WASM).decode()
        ),
        "inline declared length differs": lambda r: _replace_inline(
            r, location, f"bytes:{len(WASM)},", f"bytes:{len(WASM) + 1},"
        ),
        "not a wasm module": lambda r: (r / location / "xyg-wasm.wasm").write_bytes(b"<html>"),
    }
    for label, mutate in mutations.items():
        root = _make_root(tmp_path / label.replace(" ", "-"))
        mutate(root)
        assert gate.verify(root), label
        assert _cli(root).returncode == 1, label


def test_stale_classic_worker_and_diverged_copies_are_rejected(tmp_path: Path) -> None:
    root = _make_root(tmp_path / "worker")
    (root / "packages/xy-client/dist/wasm-inline-worker.js").write_text("changed", encoding="utf-8")
    assert any("stale classic worker" in error for error in gate.verify(root))

    root = _make_root(tmp_path / "diverged")
    (root / "python/xyg/static/xyg-wasm-inline.js").write_text(
        (root / "python/xyg/static/xyg-wasm-inline.js").read_text(encoding="utf-8") + "\n",
        encoding="utf-8",
    )
    assert any("differs between the two packaged locations" in e for e in gate.verify(root))


# ---------------------------------------------------------------------------
# Clean-checkout reconstruction of every consumer (#1005): what is actually on disk when
# each job reaches its verification step must satisfy the verifier. Comparing step names
# to an inventory is not enough: wasm-worker.js is built, not downloaded.
# ---------------------------------------------------------------------------

CLIENT_BUILD_OUTPUTS = {
    "packages/xy-client/dist/index.js",
    "packages/xy-client/dist/standalone.js",
    "packages/xy-client/dist/wasm-worker.js",
    "packages/xy-client/dist/wasm-inline-worker.js",
    "python/xyg/static/index.js",
    "python/xyg/static/standalone.js",
    "python/xyg/static/wasm-worker.js",
}
PACKAGE_OUTPUTS = {f"{location}/{name}" for location in gate.LOCATIONS for name in gate.PACKAGED}
MONITORED = {
    f"{location}/{name}" for location in gate.LOCATIONS for name in (*gate.PACKAGED, *gate.CLIENT)
} | CLIENT_BUILD_OUTPUTS
WORKFLOWS = (
    ("ci.yml", "wasm_assets", "Fetch packaged WASM assets from the wasm_assets producer"),
    ("publish.yaml", "wasm-assets", "Fetch packaged WASM assets from the wasm-assets producer"),
)


def _verify_ci_workflow():
    from scripts import verify_ci_workflow

    return verify_ci_workflow


def _upload_paths(producer_block: str) -> set[str]:
    vcw = _verify_ci_workflow()
    (upload,) = [
        block
        for block in vcw._step_sequence_blocks(producer_block)
        if "actions/upload-artifact@" in block
    ]
    after = upload.split("path: |", 1)[1]
    return {line.strip() for line in after.splitlines() if line.strip()}


def _files_present_at_verify(jobs: dict[str, str], consumer: str, producer: str) -> set[str]:
    """Replay a consumer's steps up to its verifier on a clean checkout."""
    vcw = _verify_ci_workflow()
    present: set[str] = set()
    uploaded = _upload_paths(jobs[producer])
    for block in vcw._step_sequence_blocks(jobs[consumer]):
        if vcw.WASM_VERIFY_STEP in block.splitlines()[0]:
            return present
        run = "\n".join(vcw._step_run_lines(block))
        if "node js/build.mjs" in run:
            present |= CLIENT_BUILD_OUTPUTS
        if "npm run build:wasm" in run or "package-wasm.mjs" in run:
            present |= PACKAGE_OUTPUTS
        if "actions/download-artifact@" in block and "name: wasm-assets" in block:
            present |= uploaded
    raise AssertionError(f"{consumer} never reaches its verification step")


def _reconstruct(tmp_path: Path, present: set[str]) -> list[str]:
    root = _make_root(tmp_path)
    for relative in MONITORED - present:
        (root / relative).unlink(missing_ok=True)
    return gate.verify(root)


def _consumers() -> list[tuple[str, str, str, str]]:
    vcw = _verify_ci_workflow()
    return [
        (workflow, job, producer, step)
        for workflow, producer, step in WORKFLOWS
        for job in (
            vcw.WASM_CONSUMER_JOBS if workflow == "ci.yml" else vcw.RELEASE_WASM_CONSUMER_JOBS
        )
    ]


@pytest.mark.parametrize(("workflow", "job", "producer", "step"), _consumers())
def test_every_consumer_reaches_its_verifier_with_a_complete_asset_pair(
    tmp_path: Path, workflow: str, job: str, producer: str, step: str
) -> None:
    del step
    vcw = _verify_ci_workflow()
    jobs = vcw._job_blocks((REPO / ".github" / "workflows" / workflow).read_text(encoding="utf-8"))

    present = _files_present_at_verify(jobs, job, producer)

    assert _reconstruct(tmp_path, present) == [], (workflow, job, sorted(MONITORED - present))


@pytest.mark.parametrize(("workflow", "job", "producer", "step"), _consumers())
def test_reconstruction_catches_a_consumer_that_verifies_before_building_the_client(
    tmp_path: Path, workflow: str, job: str, producer: str, step: str
) -> None:
    """The reviewer's finding: download + verify with no client build is red every time."""
    del step
    vcw = _verify_ci_workflow()
    text = (REPO / ".github" / "workflows" / workflow).read_text(encoding="utf-8")
    jobs = vcw._job_blocks(text)
    present = _files_present_at_verify(jobs, job, producer)

    without_build = present - CLIENT_BUILD_OUTPUTS

    errors = _reconstruct(tmp_path, without_build)
    assert any("wasm-worker.js" in error for error in errors), errors


def test_workflow_contract_rejects_verifying_before_the_client_build(tmp_path: Path) -> None:
    vcw = _verify_ci_workflow()
    text = (REPO / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    build = "      - name: Build render client\n        run: node js/build.mjs\n"
    for job in ("sdist", "wheels"):
        jobs = vcw._job_blocks(text)
        assert build in jobs[job]
        broken = text.replace(jobs[job], jobs[job].replace(build, "", 1), 1)
        path = tmp_path / f"{job}.yml"
        path.write_text(broken, encoding="utf-8")

        errors = vcw.validate_ci_workflow(path)

        assert any(
            f"WASM consumer {job!r} must run node js/build.mjs before verifying" in e
            for e in errors
        ), job
