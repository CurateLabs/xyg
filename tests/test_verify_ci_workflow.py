from __future__ import annotations

import importlib.util
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

# Actions are pinned to full commit SHAs (`@<40-hex> # vX`) per the org policy,
# so fixtures strip a step by its action *path*, not a version tag — a SHA bump
# must not silently turn these negative tests into no-ops.
_UPLOAD_ARTIFACT_USES = re.compile(r" *- uses: actions/upload-artifact@\S+.*\n")
_NODE24_ACTION_PINS = {
    "actions/cache": "55cc8345863c7cc4c66a329aec7e433d2d1c52a9",
    "actions/checkout": "3d3c42e5aac5ba805825da76410c181273ba90b1",
    "actions/download-artifact": "3e5f45b2cfb9172054b4087a40e8e0b5a5461e7c",
    "actions/setup-node": "820762786026740c76f36085b0efc47a31fe5020",
    "actions/setup-python": "5fda3b95a4ea91299a34e894583c3862153e4b97",
    "actions/upload-artifact": "043fb46d1a93c77aae656e7c1c64a875d1fc6a0a",
    "astral-sh/setup-uv": "11f9893b081a58869d3b5fccaea48c9e9e46f990",
}


def _load_verify_module():
    path = Path(__file__).resolve().parents[1] / "scripts" / "verify_ci_workflow.py"
    spec = importlib.util.spec_from_file_location("verify_ci_workflow", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


verify_ci_workflow = _load_verify_module()

# The exact source line carrying the PyPI upload gate in publish.yaml. Fixtures
# mutate this line, so it must stay a verbatim copy of the workflow's own
# spelling (the fork opt-in variable plus the manual dry-run switch, #13).
RELEASE_PUBLISH_GATE_LINE = (
    "        if: vars.XYG_ALLOW_NPM_PUBLISH == 'true' && vars.XYG_ALLOW_PYPI_PUBLISH == 'true' && "
    "startsWith(github.ref, 'refs/tags/xyg-v') && "
    "(github.event_name != 'workflow_dispatch' || github.event.inputs.dry_run != 'true')\n"
)


def test_url_like_scalar_values_are_not_mapping_keys() -> None:
    scalars = (
        "run-name:\n  ENV:https://example.com\n",
        "run-name:\n  !!str https://example.com\n",
        "run-name:\n  &label https://example.com\n",
    )

    for text in scalars:
        assert verify_ci_workflow._yaml_mapping_keys(text) == [(0, "run-name", False)]


def test_release_workflow_rejects_normalized_top_level_overrides(tmp_path: Path) -> None:
    workflow = Path(".github/workflows/publish.yaml").read_text(encoding="utf-8")
    for key, value in (("jobs", "  bypass: {}"), ("on", "  workflow_dispatch:")):
        path = tmp_path / f"{key}.yml"
        path.write_text(workflow + f'\n"{key}":\n{value}\n', encoding="utf-8")

        errors = verify_ci_workflow.validate_release_workflow(path)

        assert any(f"top-level '{key}' key" in error for error in errors)


def test_workflows_use_consistent_node24_action_pins() -> None:
    workflow_text = "\n".join(
        path.read_text(encoding="utf-8")
        for path in sorted(Path(".github/workflows").glob("*.y*ml"))
    )

    for action, sha in _NODE24_ACTION_PINS.items():
        uses_lines = [line for line in workflow_text.splitlines() if f"uses: {action}@" in line]
        assert uses_lines, f"expected at least one {action} use"
        assert all(f"uses: {action}@{sha}" in line for line in uses_lines), uses_lines


def test_setup_uv_cache_is_only_enabled_intentionally() -> None:
    for path in sorted(Path(".github/workflows").glob("*.y*ml")):
        lines = path.read_text(encoding="utf-8").splitlines()
        for index, line in enumerate(lines):
            if "uses: astral-sh/setup-uv@" not in line:
                continue
            step_indent = len(line) - len(line.lstrip())
            boundary_indent = step_indent - 2 if line.lstrip().startswith("uses:") else step_indent
            block: list[str] = []
            for following in lines[index + 1 :]:
                indent = len(following) - len(following.lstrip())
                if following.strip() and indent <= boundary_indent:
                    break
                block.append(following)
            setting = "\n".join(block)
            assert "enable-cache:" in setting, f"{path}:{index + 1} relies on auto cache mode"


def test_workflow_policy_rejects_github_hosted_runner_and_playwright_apt(
    tmp_path: Path,
) -> None:
    workflows = tmp_path / "workflows"
    workflows.mkdir()
    (workflows / "bad.yml").write_text(
        "jobs:\n"
        "  browser:\n"
        "    runs-on: ubuntu-latest\n"
        "    steps:\n"
        "      - run: npx playwright install --with-deps chromium\n",
        encoding="utf-8",
    )

    errors = verify_ci_workflow.validate_workflow_hosting_policy(workflows)

    assert any("ubuntu-latest" in error for error in errors)
    assert any("must not use --with-deps" in error for error in errors)


def test_workflow_policy_accepts_groundbox_and_matrix_runners(tmp_path: Path) -> None:
    workflows = tmp_path / "workflows"
    workflows.mkdir()
    (workflows / "good.yml").write_text(
        "jobs:\n"
        "  browser:\n"
        "    runs-on: groundbox-4vcpu-ubuntu-2404\n"
        "    steps:\n"
        "      - run: npx playwright install chromium\n"
        "  wheels:\n"
        "    strategy:\n"
        "      matrix:\n"
        "        os:\n"
        "          - groundbox-4vcpu-ubuntu-2404\n"
        "    runs-on: ${{ matrix.os }}\n",
        encoding="utf-8",
    )

    assert verify_ci_workflow.validate_workflow_hosting_policy(workflows) == []


def test_workflow_policy_rejects_quoted_matrix_alias_and_continued_with_deps(
    tmp_path: Path,
) -> None:
    workflows = tmp_path / "workflows"
    workflows.mkdir()
    (workflows / "bypasses.yml").write_text(
        "jobs:\n"
        "  wheels:\n"
        "    strategy:\n"
        "      matrix:\n"
        '        os: ["groundbox-4vcpu-ubuntu-2404", "ubuntu-latest"]\n'
        "    runs-on: ${{ matrix.os }}\n"
        "    steps:\n"
        "      - run: |\n"
        "          npx playwright install \\\n"
        "            --with-deps chromium\n",
        encoding="utf-8",
    )

    errors = verify_ci_workflow.validate_workflow_hosting_policy(workflows)

    assert any("GitHub-hosted runner alias" in error for error in errors)
    assert any("must not use --with-deps" in error for error in errors)


def test_workflow_policy_rejects_arbitrary_matrix_runner(tmp_path: Path) -> None:
    workflows = tmp_path / "workflows"
    workflows.mkdir()
    (workflows / "matrix.yml").write_text(
        "jobs:\n"
        "  wheels:\n"
        "    strategy:\n"
        "      matrix:\n"
        '        os: ["groundbox-4vcpu-ubuntu-2404", "arbitrary-runner"]\n'
        "    runs-on: ${{ matrix.os }}\n",
        encoding="utf-8",
    )

    errors = verify_ci_workflow.validate_workflow_hosting_policy(workflows)

    assert any("matrix.os must be a static list" in error for error in errors)


def test_workflow_policy_rejects_unapproved_runner_label(tmp_path: Path) -> None:
    workflows = tmp_path / "workflows"
    workflows.mkdir()
    (workflows / "invented.yml").write_text(
        "jobs:\n  test:\n    runs-on: blacksmith-arbitrary-runner\n    steps: []\n",
        encoding="utf-8",
    )

    errors = verify_ci_workflow.validate_workflow_hosting_policy(workflows)

    assert any("approved groundbox runner" in error for error in errors)


@pytest.mark.parametrize(
    "runner",
    [
        "ubuntu-24.04",
        "ubuntu-24.04-arm",
        "windows-2025",
        "macos-15",
        "groundbox",
        "groundbox-auto-test",
        "groundbox-16vcpu-ubuntu-2404",
        "groundbox-macos",
        "blacksmith-4vcpu-ubuntu-2404",
        "blacksmith-12vcpu-macos-15",
    ],
)
def test_workflow_policy_rejects_hosted_auto_sized_and_retired_runners(
    tmp_path: Path, runner: str
) -> None:
    workflows = tmp_path / "workflows"
    workflows.mkdir()
    (workflows / "ci.yml").write_text(
        f"jobs:\n  test:\n    runs-on: {runner}\n    steps: []\n",
        encoding="utf-8",
    )

    errors = verify_ci_workflow.validate_workflow_hosting_policy(workflows)

    assert any("approved groundbox runner" in error for error in errors), runner


def test_workflow_policy_allows_only_oidc_npm_publish_on_github_host(tmp_path: Path) -> None:
    workflows = tmp_path / "workflows"
    workflows.mkdir()
    (workflows / "publish.yaml").write_text(
        "jobs:\n"
        "  publish-npm:\n"
        "    runs-on: ubuntu-latest\n"
        "    environment: npm\n"
        "    permissions:\n"
        "      id-token: write\n"
        "    steps: []\n",
        encoding="utf-8",
    )
    assert verify_ci_workflow.validate_workflow_hosting_policy(workflows) == []

    (workflows / "publish.yaml").write_text(
        "jobs:\n"
        "  publish-npm:\n"
        "    runs-on: ubuntu-latest\n"
        "    environment: npm\n"
        "    permissions:\n"
        "      id-token: write\n"
        "    steps: []\n"
        "  unrelated:\n"
        "    runs-on: ubuntu-latest\n"
        "    steps: []\n",
        encoding="utf-8",
    )
    errors = verify_ci_workflow.validate_workflow_hosting_policy(workflows)
    assert any("approved groundbox runner" in error for error in errors)

    (workflows / "publish.yaml").write_text(
        "jobs:\n"
        "  publish-npm:\n"
        "    runs-on: ubuntu-latest\n"
        "    permissions:\n"
        "      contents: read\n"
        "    steps: []\n",
        encoding="utf-8",
    )
    errors = verify_ci_workflow.validate_workflow_hosting_policy(workflows)
    assert any("approved groundbox runner" in error for error in errors)

    invalid_fields = [
        "    # environment: npm\n    permissions:\n      id-token: write\n",
        "    environment: npm\n    permissions:\n      # id-token: write\n      contents: read\n",
        "    permissions:\n      id-token: write\n",
        "    environment: npm\n    permissions:\n      contents: read\n",
    ]
    for fields in invalid_fields:
        (workflows / "publish.yaml").write_text(
            "jobs:\n  publish-npm:\n    runs-on: ubuntu-latest\n" + fields + "    steps: []\n",
            encoding="utf-8",
        )
        errors = verify_ci_workflow.validate_workflow_hosting_policy(workflows)
        assert any("approved groundbox runner" in error for error in errors), fields


def test_workflow_policy_allows_codspeed_host_only_in_codspeed_workflow(
    tmp_path: Path,
) -> None:
    workflows = tmp_path / "workflows"
    workflows.mkdir()
    content = "jobs:\n  benchmarks:\n    runs-on: codspeed-macro\n    steps: []\n"
    (workflows / "codspeed.yml").write_text(content, encoding="utf-8")

    assert verify_ci_workflow.validate_workflow_hosting_policy(workflows) == []

    (workflows / "ci.yml").write_text(content, encoding="utf-8")
    errors = verify_ci_workflow.validate_workflow_hosting_policy(workflows)
    assert any(
        "ci.yml" in error and "dedicated CodSpeed hosted runner" in error for error in errors
    )


def test_workflow_policy_rejects_quoted_runs_on_third_party_runner(tmp_path: Path) -> None:
    workflows = tmp_path / "workflows"
    workflows.mkdir()
    (workflows / "quoted.yml").write_text(
        'jobs:\n  test:\n    "runs-on": arbitrary-third-party-runner\n    steps: []\n',
        encoding="utf-8",
    )

    errors = verify_ci_workflow.validate_workflow_hosting_policy(workflows)

    assert any("arbitrary-third-party-runner" in error for error in errors)


def test_workflow_policy_rejects_quoted_job_and_runner_keys(tmp_path: Path) -> None:
    workflows = tmp_path / "workflows"
    workflows.mkdir()
    (workflows / "quoted.yml").write_text(
        'jobs:\n  "test":\n    "runs-on": arbitrary-third-party-runner\n    steps: []\n',
        encoding="utf-8",
    )

    errors = verify_ci_workflow.validate_workflow_hosting_policy(workflows)

    assert any("arbitrary-third-party-runner" in error for error in errors)


def test_workflow_policy_rejects_quoted_dynamic_matrix_runner(tmp_path: Path) -> None:
    workflows = tmp_path / "workflows"
    workflows.mkdir()
    (workflows / "quoted.yml").write_text(
        "jobs:\n"
        "  test:\n"
        '    "runs-on": ${{ matrix.os }}\n'
        "    strategy:\n"
        "      matrix:\n"
        "        os: ${{ fromJSON(vars.RUNNERS) }}\n"
        "    steps: []\n",
        encoding="utf-8",
    )

    errors = verify_ci_workflow.validate_workflow_hosting_policy(workflows)

    assert any("matrix.os must be a static list" in error for error in errors)


def test_workflow_policy_restricts_codspeed_runner_to_benchmark_job(tmp_path: Path) -> None:
    workflows = tmp_path / "workflows"
    workflows.mkdir()
    (workflows / "codspeed.yml").write_text(
        "jobs:\n"
        "  benchmarks:\n"
        "    runs-on: codspeed-macro\n"
        "    steps: []\n"
        "  unrelated:\n"
        "    runs-on: codspeed-macro\n"
        "    steps: []\n",
        encoding="utf-8",
    )

    errors = verify_ci_workflow.validate_workflow_hosting_policy(workflows)

    assert any("job unrelated" in error and "codspeed-macro" in error for error in errors)


def test_workflow_policy_rejects_noncanonical_job_structures(tmp_path: Path) -> None:
    workflows = tmp_path / "workflows"
    workflows.mkdir()
    cases = [
        '"jobs":\n  test:\n    runs-on: arbitrary-third-party-runner\n    steps: []\n',
        "jobs:\n  test: { runs-on: arbitrary-third-party-runner, steps: [] }\n",
        "jobs: { test: { runs-on: arbitrary-third-party-runner, steps: [] } }\n",
    ]
    for index, content in enumerate(cases):
        path = workflows / f"encoded-{index}.yml"
        path.write_text(content, encoding="utf-8")
        errors = verify_ci_workflow.validate_workflow_hosting_policy(workflows)
        assert errors
        path.unlink()


def test_workflow_policy_rejects_quoted_dynamic_axis_with_include_decoy(
    tmp_path: Path,
) -> None:
    workflows = tmp_path / "workflows"
    workflows.mkdir()
    (workflows / "dynamic.yml").write_text(
        "jobs:\n"
        "  test:\n"
        "    runs-on: ${{ matrix.os }}\n"
        "    strategy:\n"
        "      matrix:\n"
        '        "os": ${{ fromJSON(vars.RUNNERS) }}\n'
        "        include:\n"
        "          - os: groundbox-4vcpu-ubuntu-2404\n"
        "    steps: []\n",
        encoding="utf-8",
    )

    errors = verify_ci_workflow.validate_workflow_hosting_policy(workflows)

    assert any("matrix.os must be a static list" in error for error in errors)


def test_workflow_policy_rejects_explicit_and_tagged_job_keys(tmp_path: Path) -> None:
    workflows = tmp_path / "workflows"
    workflows.mkdir()
    cases = [
        "jobs:\n  ? evil\n  :\n    runs-on: arbitrary-third-party-runner\n    steps: []\n"
        "  good:\n    runs-on: groundbox-4vcpu-ubuntu-2404\n    steps: []\n",
        "jobs:\n  !!str evil:\n    runs-on: arbitrary-third-party-runner\n    steps: []\n"
        "  good:\n    runs-on: groundbox-4vcpu-ubuntu-2404\n    steps: []\n",
    ]
    for index, content in enumerate(cases):
        path = workflows / f"unsafe-{index}.yml"
        path.write_text(content, encoding="utf-8")
        errors = verify_ci_workflow.validate_workflow_hosting_policy(workflows)
        assert errors
        path.unlink()


def test_workflow_policy_rejects_flow_include_runner_override(tmp_path: Path) -> None:
    workflows = tmp_path / "workflows"
    workflows.mkdir()
    (workflows / "flow-include.yml").write_text(
        "jobs:\n"
        "  wheels:\n"
        "    runs-on: ${{ matrix.os }}\n"
        "    strategy:\n"
        "      matrix:\n"
        "        os: [groundbox-4vcpu-ubuntu-2404]\n"
        "        include: [{ os: arbitrary-third-party-runner }]\n"
        "    steps: []\n",
        encoding="utf-8",
    )

    errors = verify_ci_workflow.validate_workflow_hosting_policy(workflows)

    assert any("matrix.os must be a static list" in error for error in errors)


def test_workflow_policy_rejects_quoted_include_runner_override(tmp_path: Path) -> None:
    workflows = tmp_path / "workflows"
    workflows.mkdir()
    (workflows / "quoted-include.yml").write_text(
        "jobs:\n"
        "  wheels:\n"
        "    runs-on: ${{ matrix.os }}\n"
        "    strategy:\n"
        "      matrix:\n"
        "        include:\n"
        '          - "os": arbitrary-third-party-runner\n'
        "    steps: []\n",
        encoding="utf-8",
    )

    errors = verify_ci_workflow.validate_workflow_hosting_policy(workflows)

    assert any("arbitrary-third-party-runner" in error for error in errors)


def test_workflow_policy_preserves_hash_in_quoted_matrix_runner(tmp_path: Path) -> None:
    workflows = tmp_path / "workflows"
    workflows.mkdir()
    cases = [
        '        os:\n          - "groundbox-4vcpu-ubuntu-2404#arbitrary-third-party-runner"\n',
        '        include:\n          - "os": "groundbox-4vcpu-ubuntu-2404#arbitrary-third-party-runner"\n',
    ]
    for index, matrix in enumerate(cases):
        path = workflows / f"quoted-hash-{index}.yml"
        path.write_text(
            "jobs:\n"
            "  wheels:\n"
            "    runs-on: ${{ matrix.os }}\n"
            "    strategy:\n"
            "      matrix:\n"
            f"{matrix}"
            "    steps: []\n",
            encoding="utf-8",
        )
        errors = verify_ci_workflow.validate_workflow_hosting_policy(workflows)
        assert any("matrix.os must be a static list" in error for error in errors)
        path.unlink()


def test_workflow_policy_rejects_multiline_matrix_runner_scalar(tmp_path: Path) -> None:
    workflows = tmp_path / "workflows"
    workflows.mkdir()
    (workflows / "multiline.yml").write_text(
        "jobs:\n"
        "  wheels:\n"
        "    runs-on: ${{ matrix.os }}\n"
        "    strategy:\n"
        "      matrix:\n"
        "        os:\n"
        "          - groundbox-4vcpu-ubuntu-2404\n"
        "            arbitrary-third-party-runner\n"
        "    steps: []\n",
        encoding="utf-8",
    )

    errors = verify_ci_workflow.validate_workflow_hosting_policy(workflows)

    assert any("matrix.os must be a static list" in error for error in errors)


def test_workflow_policy_rejects_quoted_flow_include_runner(tmp_path: Path) -> None:
    workflows = tmp_path / "workflows"
    workflows.mkdir()
    (workflows / "quoted-flow.yml").write_text(
        "jobs:\n"
        "  wheels:\n"
        "    runs-on: ${{ matrix.os }}\n"
        "    strategy:\n"
        "      matrix:\n"
        "        include:\n"
        '          - { os: "groundbox-4vcpu-ubuntu-2404}arbitrary-third-party-runner" }\n'
        "    steps: []\n",
        encoding="utf-8",
    )

    errors = verify_ci_workflow.validate_workflow_hosting_policy(workflows)

    assert any("matrix.os must be a static list" in error for error in errors)


def test_workflow_policy_rejects_inline_matrix_axis(tmp_path: Path) -> None:
    workflows = tmp_path / "workflows"
    workflows.mkdir()
    (workflows / "inline-axis.yml").write_text(
        "jobs:\n"
        "  wheels:\n"
        "    runs-on: ${{ matrix.os }}\n"
        "    strategy:\n"
        "      matrix:\n"
        '        os: ["groundbox-4vcpu-ubuntu-2404,groundbox-4vcpu-ubuntu-2404"]\n'
        "    steps: []\n",
        encoding="utf-8",
    )

    errors = verify_ci_workflow.validate_workflow_hosting_policy(workflows)

    assert any("matrix.os must be a static list" in error for error in errors)


def test_workflow_policy_rejects_nested_quoted_runner_scalars(tmp_path: Path) -> None:
    workflows = tmp_path / "workflows"
    workflows.mkdir()
    cases = [
        "        os:\n          - '\"groundbox-4vcpu-ubuntu-2404\"'\n",
        "        include:\n          - os: '\"groundbox-4vcpu-ubuntu-2404\"'\n",
    ]
    for index, matrix in enumerate(cases):
        path = workflows / f"nested-quote-{index}.yml"
        path.write_text(
            "jobs:\n"
            "  wheels:\n"
            "    runs-on: ${{ matrix.os }}\n"
            "    strategy:\n"
            "      matrix:\n"
            f"{matrix}"
            "    steps: []\n",
            encoding="utf-8",
        )
        errors = verify_ci_workflow.validate_workflow_hosting_policy(workflows)
        assert any("matrix.os must be a static list" in error for error in errors)
        path.unlink()


def test_workflow_policy_rejects_dynamic_matrix_with_unrelated_os_decoy(
    tmp_path: Path,
) -> None:
    workflows = tmp_path / "workflows"
    workflows.mkdir()
    (workflows / "dynamic.yml").write_text(
        "jobs:\n"
        "  test:\n"
        "    strategy:\n"
        "      matrix:\n"
        "        os: ${{ fromJSON(vars.RUNNERS) }}\n"
        "    runs-on: ${{ matrix.os }}\n"
        "    steps:\n"
        "      - run: true\n"
        "        env: { os: groundbox-4vcpu-ubuntu-2404 }\n",
        encoding="utf-8",
    )

    errors = verify_ci_workflow.validate_workflow_hosting_policy(workflows)

    assert any("matrix.os must be a static list" in error for error in errors)


def test_workflow_policy_rejects_dynamic_axis_even_with_approved_include(
    tmp_path: Path,
) -> None:
    workflows = tmp_path / "workflows"
    workflows.mkdir()
    (workflows / "mixed.yml").write_text(
        "jobs:\n"
        "  test:\n"
        "    strategy:\n"
        "      matrix:\n"
        "        os: ${{ fromJSON(vars.RUNNERS) }}\n"
        "        include:\n"
        "          - os: groundbox-4vcpu-ubuntu-2404\n"
        "            feature: x\n"
        "    runs-on: ${{ matrix.os }}\n",
        encoding="utf-8",
    )

    errors = verify_ci_workflow.validate_workflow_hosting_policy(workflows)

    assert any("matrix.os must be a static list" in error for error in errors)


def test_release_workflow_accepts_current_gates() -> None:
    assert verify_ci_workflow.validate_release_workflow() == []


def test_release_workflow_rejects_duplicate_plain_python_smoke(tmp_path: Path) -> None:
    workflow = Path(".github/workflows/publish.yaml").read_text(encoding="utf-8")
    marker = "      - name: Prove plain Python wheel needs no optional host framework\n"
    start = workflow.index(marker)
    end = workflow.index("      - uses: actions/upload-artifact@", start)
    step = workflow[start:end]
    path = tmp_path / "publish.yaml"
    path.write_text(workflow[:end] + step + workflow[end:], encoding="utf-8")

    errors = verify_ci_workflow.validate_release_workflow(path)

    assert any("exactly one active named plain-Python" in error for error in errors)


def test_release_workflow_rejects_unconditioned_plain_python_smoke(tmp_path: Path) -> None:
    workflow = Path(".github/workflows/publish.yaml").read_text(encoding="utf-8")
    marker = "      - name: Prove plain Python wheel needs no optional host framework\n"
    start = workflow.index(marker)
    condition = "        if: matrix.native\n"
    condition_start = workflow.index(condition, start)
    path = tmp_path / "publish.yaml"
    path.write_text(
        workflow[:condition_start] + workflow[condition_start + len(condition) :],
        encoding="utf-8",
    )

    errors = verify_ci_workflow.validate_release_workflow(path)

    assert any("exact if: matrix.native" in error for error in errors)


def test_release_workflow_rejects_plain_python_command_hidden_in_heredoc(tmp_path: Path) -> None:
    workflow = Path(".github/workflows/publish.yaml").read_text(encoding="utf-8")
    command = '          cp scripts/plain_python_smoke.py "$RUNNER_TEMP/plain-python-smoke.py"\n'
    hidden = (
        "          python - <<'PY'\n"
        '          cp scripts/plain_python_smoke.py "$RUNNER_TEMP/plain-python-smoke.py"\n'
        "          PY\n"
    )
    path = tmp_path / "publish.yaml"
    path.write_text(workflow.replace(command, hidden, 1), encoding="utf-8")

    errors = verify_ci_workflow.validate_release_workflow(path)

    assert any("exact isolated installed-wheel commands" in error for error in errors)


def test_release_workflow_rejects_inherited_upstream_tag_trigger(tmp_path: Path) -> None:
    workflow = Path(".github/workflows/publish.yaml").read_text(encoding="utf-8")
    path = tmp_path / "publish.yaml"
    path.write_text(workflow.replace('["xyg-v*"]', '["v*"]', 1), encoding="utf-8")

    errors = verify_ci_workflow.validate_release_workflow(path)

    assert any("xyg-v*" in error for error in errors)


def test_release_workflow_rejects_branch_dispatch_real_publish(tmp_path: Path) -> None:
    workflow = Path(".github/workflows/publish.yaml").read_text(encoding="utf-8")
    path = tmp_path / "publish.yaml"
    path.write_text(
        workflow.replace(
            "            refs/tags/xyg-v*) ;;\n",
            "            refs/heads/*) ;;\n",
            1,
        ),
        encoding="utf-8",
    )

    errors = verify_ci_workflow.validate_release_workflow(path)

    assert any("real-publish tag guard" in error for error in errors)


def test_release_workflow_requires_changelog_gate_on_real_dispatch(tmp_path: Path) -> None:
    workflow = Path(".github/workflows/publish.yaml").read_text(encoding="utf-8")
    path = tmp_path / "publish.yaml"
    gate = "        if: github.event_name == 'push' || github.event.inputs.dry_run != 'true'\n"
    # Mutate the second occurrence, which belongs to check_release_version.
    first, separator, rest = workflow.partition(gate)
    assert separator and gate in rest
    path.write_text(
        first + separator + rest.replace(gate, "        if: github.event_name == 'push'\n", 1),
        encoding="utf-8",
    )

    errors = verify_ci_workflow.validate_release_workflow(path)

    assert any("real-publish changelog gate" in error for error in errors)


def test_release_workflow_requires_post_publish_github_release(tmp_path: Path) -> None:
    workflow = Path(".github/workflows/publish.yaml").read_text(encoding="utf-8")
    path = tmp_path / "publish.yaml"
    path.write_text(
        workflow.replace("          gh release create ", "          echo ", 1),
        encoding="utf-8",
    )

    errors = verify_ci_workflow.validate_release_workflow(path)

    assert any("GitHub Release" in error and "gh release create" in error for error in errors)


def test_release_workflow_requires_browser_package_gate(tmp_path: Path) -> None:
    workflow = Path(".github/workflows/publish.yaml").read_text(encoding="utf-8")
    path = tmp_path / "publish.yaml"
    path.write_text(
        workflow.replace("          npm run build:wasm\n", "", 1),
        encoding="utf-8",
    )

    errors = verify_ci_workflow.validate_release_workflow(path)

    assert any("single packaging command" in error for error in errors)


def test_github_release_flattens_downloaded_wheel_for_attachment(tmp_path: Path) -> None:
    workflow = Path(".github/workflows/publish.yaml").read_text(encoding="utf-8")
    prefix, separator, release_block = workflow.partition("  github-release:\n")
    assert separator and "          merge-multiple: true\n" in release_block
    release_block = release_block.replace("          merge-multiple: true\n", "", 1)
    path = tmp_path / "publish.yaml"
    path.write_text(prefix + separator + release_block, encoding="utf-8")

    errors = verify_ci_workflow.validate_release_workflow(path)

    assert any("GitHub Release" in error and "merge-multiple" in error for error in errors)


def test_github_release_cannot_run_for_dry_or_untagged_build(tmp_path: Path) -> None:
    workflow = Path(".github/workflows/publish.yaml").read_text(encoding="utf-8")
    path = tmp_path / "publish.yaml"
    job_gate = f"    if: {verify_ci_workflow.GITHUB_RELEASE_GATE}\n"
    release_header = (
        "  github-release:\n    name: Create GitHub Release\n    needs: [publish, publish-npm]\n"
    )
    target = release_header + job_gate
    assert target in workflow
    path.write_text(
        workflow.replace(target, release_header + "    if: always()\n", 1),
        encoding="utf-8",
    )

    errors = verify_ci_workflow.validate_release_workflow(path)

    assert any("GitHub Release job must use" in error for error in errors)


def test_release_workflow_rejects_missing_native_wheel_verifier(tmp_path: Path) -> None:
    workflow = Path(".github/workflows/publish.yaml").read_text(encoding="utf-8")
    path = tmp_path / "publish.yaml"
    path.write_text(
        workflow.replace(
            '          uv run --no-project python scripts/verify_wheel.py "$whl" '
            "--expect-native --require-wasm\n",
            "",
        ),
        encoding="utf-8",
    )

    errors = verify_ci_workflow.validate_release_workflow(path)

    assert any("release wheels job" in error and "verify_wheel" in error for error in errors)


def test_release_workflow_requires_node_clean_install_matrix(tmp_path: Path) -> None:
    workflow = Path(".github/workflows/publish.yaml").read_text(encoding="utf-8")
    path = tmp_path / "publish.yaml"
    path.write_text(
        workflow.replace("  node-clean-install:\n", "  removed-node-clean-install:\n", 1),
        encoding="utf-8",
    )

    errors = verify_ci_workflow.validate_release_workflow(path)

    assert any("node-clean-install" in error for error in errors)


def test_release_workflow_rejects_nonblocking_native_wheel_matrix(tmp_path: Path) -> None:
    workflow = Path(".github/workflows/publish.yaml").read_text(encoding="utf-8")
    path = tmp_path / "publish.yaml"
    path.write_text(
        workflow.replace(
            "    runs-on: ${{ matrix.os }}\n",
            "    runs-on: ${{ matrix.os }}\n    continue-on-error: true\n",
            1,
        ),
        encoding="utf-8",
    )

    errors = verify_ci_workflow.validate_release_workflow(path)

    assert any("wheels job must block publishing" in error for error in errors)


def test_release_workflow_rejects_unpinned_pyodide_runtime_contract(
    tmp_path: Path,
) -> None:
    workflow = Path(".github/workflows/publish.yaml").read_text(encoding="utf-8")
    path = tmp_path / "publish.yaml"
    path.write_text(
        workflow.replace('            RUSTFLAGS="-C panic=abort"\n', "")
        .replace("          CIBW_BUILD: cp314-pyodide_wasm32\n", "")
        .replace('          CIBW_PYODIDE_VERSION: "314.0.0"\n', "")
        .replace(
            "          CIBW_BEFORE_BUILD_PYODIDE: >-\n"
            "            cargo build --release --target wasm32-unknown-emscripten\n",
            "",
        )
        .replace(
            "        uses: pypa/cibuildwheel@294735312765b09d24a2fbec22660ce817587d55 # v4.1.0\n",
            "",
        )
        .replace("          npm i --no-save pyodide@314.0.0\n", ""),
        encoding="utf-8",
    )

    errors = verify_ci_workflow.validate_release_workflow(path)

    assert any(
        "release wasm job" in error
        and "panic=abort" in error
        and "cibuildwheel" in error
        and "pyodide@314.0.0" in error
        for error in errors
    )


def test_release_workflow_rejects_nonblocking_pyodide_probe(tmp_path: Path) -> None:
    workflow = Path(".github/workflows/publish.yaml").read_text(encoding="utf-8")
    path = tmp_path / "publish.yaml"
    path.write_text(
        workflow.replace(
            "    runs-on: groundbox-4vcpu-ubuntu-2404\n",
            "    runs-on: groundbox-4vcpu-ubuntu-2404\n    continue-on-error: true\n",
            1,
        ),
        encoding="utf-8",
    )

    errors = verify_ci_workflow.validate_release_workflow(path)

    assert any("wasm job must block publishing" in error for error in errors)


def test_release_workflow_rejects_broad_wasm_permissions(tmp_path: Path) -> None:
    workflow = Path(".github/workflows/publish.yaml").read_text(encoding="utf-8")
    path = tmp_path / "publish.yaml"
    path.write_text(
        workflow.replace(
            "    permissions:\n      contents: read\n    steps:\n",
            "    steps:\n",
            1,
        ),
        encoding="utf-8",
    )

    errors = verify_ci_workflow.validate_release_workflow(path)

    assert any("release wasm job" in error and "contents: read" in error for error in errors)


def test_release_workflow_rejects_pyemscripten_artifact_outside_pypi_batch(
    tmp_path: Path,
) -> None:
    workflow = Path(".github/workflows/publish.yaml").read_text(encoding="utf-8")
    path = tmp_path / "publish.yaml"
    path.write_text(
        workflow.replace(
            "          name: dist-pyemscripten\n", "          name: pyemscripten-wheel\n"
        ),
        encoding="utf-8",
    )

    errors = verify_ci_workflow.validate_release_workflow(path)

    assert any("release wasm job" in error and "dist-pyemscripten" in error for error in errors)


def test_release_workflow_rejects_missing_sdist_rust_smoke(tmp_path: Path) -> None:
    workflow = Path(".github/workflows/publish.yaml").read_text(encoding="utf-8")
    path = tmp_path / "publish.yaml"
    moved = workflow.replace(
        "      - name: Build sdist\n",
        '      - name: Build sdist\n        env:\n          XYG_REQUIRE_CARGO: "1"\n',
        1,
    ).replace(
        "      - name: Build and load native core from sdist\n"
        "        shell: bash\n"
        "        env:\n"
        '          XYG_REQUIRE_CARGO: "1"\n',
        "      - name: Build and load native core from sdist\n        shell: bash\n",
    )
    path.write_text(moved, encoding="utf-8")

    errors = verify_ci_workflow.validate_release_workflow(path)

    assert any(
        "Build and load native core from sdist" in error and "XYG_REQUIRE_CARGO" in error
        for error in errors
    )


def test_release_workflow_rejects_missing_coreless_sdist_xyg_import(
    tmp_path: Path,
) -> None:
    workflow = Path(".github/workflows/publish.yaml").read_text(encoding="utf-8")
    prefix, smoke = workflow.split("      - name: Verify coreless sdist imports xyg\n", 1)
    path = tmp_path / "publish.yaml"
    path.write_text(
        prefix
        + "      - name: Verify coreless sdist imports xyg\n"
        + smoke.replace("          import xyg\n", "          import removed_xyg\n", 1),
        encoding="utf-8",
    )

    errors = verify_ci_workflow.validate_release_workflow(path)

    assert any(
        "Verify coreless sdist imports xyg" in error and "import xyg" in error for error in errors
    )


def test_release_workflow_rejects_missing_trusted_publishing(tmp_path: Path) -> None:
    workflow = Path(".github/workflows/publish.yaml").read_text(encoding="utf-8")
    path = tmp_path / "publish.yaml"
    path.write_text(
        workflow.replace("      id-token: write", "      id-token-removed: write"),
        encoding="utf-8",
    )

    errors = verify_ci_workflow.validate_release_workflow(path)

    assert any("release publish job" in error and "id-token" in error for error in errors)


def test_release_workflow_rejects_pypi_token_publish(tmp_path: Path) -> None:
    workflow = Path(".github/workflows/publish.yaml").read_text(encoding="utf-8")
    path = tmp_path / "publish.yaml"
    path.write_text(
        workflow.replace(
            "      id-token: write",
            "      id-token: write\n      api-token: ${{ secrets.PYPI_API_TOKEN }}",
        ),
        encoding="utf-8",
    )

    errors = verify_ci_workflow.validate_release_workflow(path)

    assert any("trusted publishing" in error and "token" in error for error in errors)


def test_release_workflow_rejects_missing_dry_run_input(tmp_path: Path) -> None:
    workflow = Path(".github/workflows/publish.yaml").read_text(encoding="utf-8")
    path = tmp_path / "publish.yaml"
    path.write_text(workflow.replace("      dry_run:\n", "      dry_ran:\n"), encoding="utf-8")

    errors = verify_ci_workflow.validate_release_workflow(path)

    assert any("dry-run input" in error for error in errors)


def test_release_dry_run_rejects_inline_or_unsafe_duplicate_trigger(tmp_path: Path) -> None:
    workflow = Path(".github/workflows/publish.yaml").read_text(encoding="utf-8")
    marker = "\n# Limit build jobs to repository reads."
    assert marker in workflow
    duplicates = (
        '  "\\u0077orkflow_dispatch": {}\n',
        "  !!str workflow_dispatch: {}\n",
    )
    for index, duplicate in enumerate(duplicates):
        path = tmp_path / f"release-duplicate-trigger-{index}.yml"
        path.write_text(workflow.replace(marker, f"\n{duplicate}{marker}", 1), encoding="utf-8")

        errors = verify_ci_workflow.validate_release_workflow(path)

        assert any("dry-run input" in error for error in errors)


def test_release_workflow_rejects_false_dry_run_default_hidden_by_comment(
    tmp_path: Path,
) -> None:
    workflow = Path(".github/workflows/publish.yaml").read_text(encoding="utf-8")
    path = tmp_path / "publish.yaml"
    path.write_text(
        workflow.replace("        default: true\n", "        default: false # default: true\n", 1),
        encoding="utf-8",
    )

    errors = verify_ci_workflow.validate_release_workflow(path)

    assert any("dry-run input" in error for error in errors)


def test_release_workflow_rejects_ungated_pypi_publish_step(tmp_path: Path) -> None:
    """A sibling step's `if:` (the dry-run summary) must not mask a missing
    gate on the actual PyPI upload step — regression for a bug where the
    checker's own regex matched across step boundaries under re.DOTALL."""
    workflow = Path(".github/workflows/publish.yaml").read_text(encoding="utf-8")
    path = tmp_path / "publish.yaml"
    path.write_text(
        workflow.replace(RELEASE_PUBLISH_GATE_LINE, ""),
        encoding="utf-8",
    )

    errors = verify_ci_workflow.validate_release_workflow(path)

    assert any("is not gated by the dry-run predicate" in error for error in errors)


def test_release_workflow_rejects_duplicate_pypi_publish_condition(tmp_path: Path) -> None:
    workflow = Path(".github/workflows/publish.yaml").read_text(encoding="utf-8")
    gate = RELEASE_PUBLISH_GATE_LINE
    path = tmp_path / "publish.yaml"
    path.write_text(workflow.replace(gate, gate + '        "if": always()\n', 1), encoding="utf-8")

    errors = verify_ci_workflow.validate_release_workflow(path)

    assert any("is not gated by the dry-run predicate" in error for error in errors)


def test_release_job_scalar_cannot_decoy_the_publish_step(tmp_path: Path) -> None:
    workflow = Path(".github/workflows/publish.yaml").read_text(encoding="utf-8")
    gate = RELEASE_PUBLISH_GATE_LINE
    decoy = "\n    name: |2\n      - uses: pypa/gh-action-pypi-publish@decoy\n" + gate
    path = tmp_path / "publish.yaml"
    path.write_text(workflow.replace(gate, "", 1) + decoy, encoding="utf-8")

    errors = verify_ci_workflow.validate_release_workflow(path)

    assert any("is not gated by the dry-run predicate" in error for error in errors)


def test_release_workflow_rejects_missing_fork_repository_guard(tmp_path: Path) -> None:
    """The publish job's own `if:` is what keeps any other repository slug —
    including forks/mirrors of this fork — away from the PyPI upload (#13)."""
    workflow = Path(".github/workflows/publish.yaml").read_text(encoding="utf-8")
    guard = "    if: github.repository == 'CurateLabs/xyg'\n"
    assert guard in workflow
    path = tmp_path / "publish.yaml"
    path.write_text(workflow.replace(guard, ""), encoding="utf-8")

    errors = verify_ci_workflow.validate_release_workflow(path)

    assert any("fork repository guard" in error for error in errors)


def test_release_workflow_rejects_missing_fork_publish_guard_step(tmp_path: Path) -> None:
    """The guard step is the configuration-independent stop: it must fail any
    real publish attempt while still refusing upstream's `xy` name (#13)."""
    workflow = Path(".github/workflows/publish.yaml").read_text(encoding="utf-8")
    step = "      - name: Fork publish guard (refuse upstream's PyPI package name)\n"
    assert step in workflow
    path = tmp_path / "publish.yaml"
    path.write_text(
        workflow.replace(step, "      - name: Renamed away from the guarded step\n"),
        encoding="utf-8",
    )

    errors = verify_ci_workflow.validate_release_workflow(path)

    assert any("release publish job" in error and "Fork publish guard" in error for error in errors)


def test_release_workflow_rejects_missing_publish_opt_in_variable(tmp_path: Path) -> None:
    """Dropping the XYG_ALLOW_PYPI_PUBLISH opt-in from the upload condition
    reverts to publish-on-tag, which this fork must never do (#13)."""
    workflow = Path(".github/workflows/publish.yaml").read_text(encoding="utf-8")
    opt_in = "vars.XYG_ALLOW_PYPI_PUBLISH == 'true' && "
    assert opt_in in workflow
    path = tmp_path / "publish.yaml"
    path.write_text(workflow.replace(opt_in, ""), encoding="utf-8")

    errors = verify_ci_workflow.validate_release_workflow(path)

    assert any("is not gated by the dry-run predicate" in error for error in errors)


def test_release_publish_job_keeps_checkout_read_permission(tmp_path: Path) -> None:
    workflow = Path(".github/workflows/publish.yaml").read_text(encoding="utf-8")
    prefix, separator, publish_and_after = workflow.partition("  publish:\n")
    assert separator and "      contents: read\n" in publish_and_after
    publish_and_after = publish_and_after.replace("      contents: read\n", "", 1)
    path = tmp_path / "publish.yaml"
    path.write_text(prefix + separator + publish_and_after, encoding="utf-8")

    errors = verify_ci_workflow.validate_release_workflow(path)

    assert any("publish job" in error and "contents: read" in error for error in errors)


def test_release_workflow_rejects_non_retryable_pypi_publish(tmp_path: Path) -> None:
    workflow = Path(".github/workflows/publish.yaml").read_text(encoding="utf-8")
    path = tmp_path / "publish.yaml"
    path.write_text(workflow.replace("          skip-existing: true\n", ""), encoding="utf-8")

    errors = verify_ci_workflow.validate_release_workflow(path)

    assert any("release publish job" in error and "skip-existing" in error for error in errors)


def test_release_workflow_rejects_shallow_checkout(tmp_path: Path) -> None:
    """A depth-1 checkout fetches no tags, and the version is derived from them.

    That failure is silent — the build succeeds at the 0.0.0 fallback and
    publishes it — so the checker has to catch it instead of the release.
    """
    workflow = Path(".github/workflows/publish.yaml").read_text(encoding="utf-8")
    path = tmp_path / "publish.yaml"
    path.write_text(workflow.replace("          fetch-depth: 0\n", ""), encoding="utf-8")

    errors = verify_ci_workflow.validate_release_workflow(path)

    assert any("fetch-depth: 0" in error and "0.0.0" in error for error in errors)


def test_release_workflow_rejects_fetch_depth_hidden_in_scalar_input(tmp_path: Path) -> None:
    workflow = Path(".github/workflows/publish.yaml").read_text(encoding="utf-8")
    path = tmp_path / "publish.yaml"
    path.write_text(
        workflow.replace(
            "          fetch-depth: 0",
            "          decoy: |\n            fetch-depth: 0",
        ),
        encoding="utf-8",
    )

    errors = verify_ci_workflow.validate_release_workflow(path)

    assert any("fetch-depth: 0" in error for error in errors)


def test_release_workflow_rejects_always_conditioned_pypi_publish(tmp_path: Path) -> None:
    # `if: always()` is *a* condition but gates nothing: a mere has-an-if
    # check would accept it and let a manual dispatch publish unconditionally.
    workflow = Path(".github/workflows/publish.yaml").read_text(encoding="utf-8")
    path = tmp_path / "publish.yaml"
    gate = RELEASE_PUBLISH_GATE_LINE
    assert gate in workflow
    path.write_text(workflow.replace(gate, "        if: always()\n"), encoding="utf-8")

    errors = verify_ci_workflow.validate_release_workflow(path)

    assert any("is not gated by the dry-run predicate" in error for error in errors)


# Merge-queue ruleset and its live readback.


def _ruleset() -> dict:
    import json

    return json.loads(Path(".github/merge-queue-ruleset.json").read_text(encoding="utf-8"))


def _write_ruleset(path: Path, ruleset: dict) -> Path:
    import json

    path.write_text(json.dumps(ruleset), encoding="utf-8")
    return path


def test_merge_queue_ruleset_accepts_the_checked_in_contract() -> None:
    assert verify_ci_workflow.validate_merge_queue_ruleset() == []


def test_merge_queue_ruleset_rejects_drift_and_duplicate_required_statuses(tmp_path: Path) -> None:
    def mutate(fn) -> list[str]:
        ruleset = _ruleset()
        fn(ruleset)
        return verify_ci_workflow.validate_merge_queue_ruleset(
            _write_ruleset(tmp_path / "r.json", ruleset)
        )

    assert mutate(lambda r: r.update(enforcement="evaluate"))
    assert mutate(lambda r: r.update(target="tag"))
    assert mutate(lambda r: r["conditions"]["ref_name"].update(include=["refs/heads/*"]))
    assert mutate(lambda r: r["conditions"]["ref_name"].update(exclude=["refs/heads/main"]))
    assert mutate(lambda r: r["rules"][0]["parameters"].update(merge_method="MERGE"))
    assert mutate(lambda r: r["rules"][0]["parameters"].update(max_entries_to_build=5))
    assert mutate(lambda r: r["rules"].clear())
    assert mutate(lambda r: r["rules"].append(r["rules"][0]))
    assert mutate(lambda r: r["rules"].append({"type": "deletion"}))
    duplicate = {
        "type": "required_status_checks",
        "parameters": {
            "required_status_checks": [{"context": "Release surfaces"}, {"context": "Test"}]
        },
    }
    assert mutate(lambda r: r["rules"].append(duplicate))
    single = {
        "type": "required_status_checks",
        "parameters": {"required_status_checks": [{"context": "Release surfaces"}]},
    }
    assert mutate(lambda r: r["rules"].append(single)) == []
    assert verify_ci_workflow.validate_merge_queue_ruleset(tmp_path / "missing.json")


def test_live_readback_compares_ruleset_and_branch_protection() -> None:
    local = _ruleset()
    protection = {"required_status_checks": {"contexts": ["Release surfaces"]}}

    def fetcher(live: dict, protected: dict):
        def fetch(path: str):
            if path == "rulesets":
                return [{"id": 7, "name": local["name"]}]
            if path == "rulesets/7":
                return live
            assert path == "branches/main/protection"
            return protected

        return fetch

    assert verify_ci_workflow.validate_live_readback(fetcher(local, protection)) == []
    drifted = {**local, "enforcement": "disabled"}
    assert any(
        "enforcement" in e
        for e in verify_ci_workflow.validate_live_readback(fetcher(drifted, protection))
    )
    extra = {"required_status_checks": {"contexts": ["Release surfaces", "Test"]}}
    assert any(
        "branch protection" in e
        for e in verify_ci_workflow.validate_live_readback(fetcher(local, extra))
    )
    assert verify_ci_workflow.validate_live_readback(lambda path: [] if path == "rulesets" else {})


# The release workflow's packaged-WASM contract.

_RELEASE_WASM_CONSUMERS = ("wheels", "wasm", "browser-package", "sdist")
_RELEASE_FETCH = (
    "      - name: Fetch packaged WASM assets from the wasm-assets producer\n"
    "        uses: actions/download-artifact@3e5f45b2cfb9172054b4087a40e8e0b5a5461e7c # v8.0.1\n"
    "        with:\n"
    "          name: wasm-assets\n"
    "          path: .\n"
)
_RELEASE_VERIFY = (
    "      - name: Verify packaged WASM assets (missing or stale fails here)\n"
    "        run: python scripts/verify_wasm_assets.py\n"
)
# The macOS/Windows wheel matrix has no system ``python`` guarantee; it runs the
# verifier through the uv-provisioned interpreter instead.
_RELEASE_VERIFY_UV = _RELEASE_VERIFY.replace("run: python ", "run: uv run --no-project python ")


def _release_verify_step(job: str) -> str:
    return _RELEASE_VERIFY_UV if job == "wheels" else _RELEASE_VERIFY


def _release_errors(tmp_path: Path, workflow: str) -> list[str]:
    path = tmp_path / "publish.yaml"
    path.write_text(workflow, encoding="utf-8")
    return verify_ci_workflow.validate_release_workflow(path)


def _release_job_span(workflow: str, job: str) -> tuple[int, int]:
    start = workflow.index(f"\n  {job}:\n") + 1
    following = re.search(r"\n  [a-z-]+:\n", workflow[start:])
    return start, start + following.start() + 1 if following else len(workflow)


def _mutate_release_job(workflow: str, job: str, old: str, new: str) -> str:
    start, end = _release_job_span(workflow, job)
    block = workflow[start:end]
    assert old in block, f"{old!r} not in release job {job}"
    return workflow[:start] + block.replace(old, new, 1) + workflow[end:]


@pytest.mark.parametrize("job", _RELEASE_WASM_CONSUMERS)
def test_release_workflow_requires_wasm_consumers_to_need_the_producer(
    tmp_path: Path, job: str
) -> None:
    workflow = Path(".github/workflows/publish.yaml").read_text(encoding="utf-8")
    errors = _release_errors(
        tmp_path, _mutate_release_job(workflow, job, "    needs: wasm-assets\n", "")
    )
    assert any(f"WASM consumer {job!r} must list wasm-assets in needs" in e for e in errors)


@pytest.mark.parametrize("job", _RELEASE_WASM_CONSUMERS)
@pytest.mark.parametrize("step", [_RELEASE_FETCH, "verify"])
def test_release_workflow_requires_wasm_consumers_to_download_and_verify(
    tmp_path: Path, job: str, step: str
) -> None:
    workflow = Path(".github/workflows/publish.yaml").read_text(encoding="utf-8")
    if step == "verify":
        step = _release_verify_step(job)
    errors = _release_errors(tmp_path, _mutate_release_job(workflow, job, step, ""))
    assert any(f"WASM consumer {job!r} must download then verify" in e for e in errors)


@pytest.mark.parametrize("job", ["wheels", "sdist", "browser-package", "wasm"])
def test_release_workflow_requires_client_build_before_wasm_verification(
    tmp_path: Path, job: str
) -> None:
    workflow = Path(".github/workflows/publish.yaml").read_text(encoding="utf-8")
    start, end = _release_job_span(workflow, job)
    block = workflow[start:end]
    build = re.search(
        r"      - name: Build (?:render|browser) client\n        run: .*?(?=\n      - )",
        block,
        re.S,
    )
    assert build is not None
    mutated = workflow[:start] + block.replace(build.group(0) + "\n", "", 1) + workflow[end:]
    errors = _release_errors(tmp_path, mutated)
    assert any(f"{job!r} must run node js/build.mjs before verifying" in e for e in errors)


@pytest.mark.parametrize(
    ("job", "old", "message"),
    [
        (
            "wheels",
            '          XYG_REQUIRE_WASM: "1"\n',
            "wheels job must build with XYG_REQUIRE_WASM",
        ),
        (
            "sdist",
            '          XYG_REQUIRE_WASM: "1"\n',
            "sdist job must build with XYG_REQUIRE_WASM",
        ),
        (
            "wheels",
            " --expect-native --require-wasm",
            "wheels job must build with XYG_REQUIRE_WASM",
        ),
        ("sdist", " --require-wasm", "sdist job must build with XYG_REQUIRE_WASM"),
        ("wasm", " --expect-native --require-wasm", "wasm job must verify --require-wasm"),
    ],
)
def test_release_workflow_requires_distributions_to_enforce_wasm(
    tmp_path: Path, job: str, old: str, message: str
) -> None:
    workflow = Path(".github/workflows/publish.yaml").read_text(encoding="utf-8")
    new = " --expect-native" if "expect-native" in old else ""
    errors = _release_errors(tmp_path, _mutate_release_job(workflow, job, old, new))
    assert any(message in e for e in errors), errors


def test_release_workflow_rejects_second_producer_and_weakened_producer(tmp_path: Path) -> None:
    workflow = Path(".github/workflows/publish.yaml").read_text(encoding="utf-8")
    second = _mutate_release_job(
        workflow,
        "browser-package",
        "      - name: Build browser client\n        run: |\n          npm ci\n",
        "      - name: Build browser client\n        run: |\n          npm ci\n          npm run build:wasm\n",
    )
    assert any("must consume wasm-assets" in e for e in _release_errors(tmp_path, second))
    weak = _mutate_release_job(workflow, "wasm-assets", "          if-no-files-found: error\n", "")
    assert any("if-no-files-found" in e for e in _release_errors(tmp_path, weak))
    missing = workflow.replace("  wasm-assets:\n", "  wasm-assets-renamed:\n", 1)
    assert any("wasm-assets" in e for e in _release_errors(tmp_path, missing))


# Pipefail, Pyodide environment, and the single-producer guard.


def test_pipefail_rule_accepts_explicit_pipefail_and_ignores_non_pipes() -> None:
    pipe_lines = verify_ci_workflow._pipe_lines
    assert pipe_lines(["python bench.py | tee out.md"]) == ["python bench.py | tee out.md"]
    assert pipe_lines(["a || b", "grep -Eq '(^| )png v' f", 'echo "a | b"']) == []
    assert pipe_lines(["python - <<'PY'", "x = a | b", "PY", "echo done"]) == []
    assert pipe_lines(["cat f # a | b"]) == []


def test_release_workflow_rejects_a_piped_step_without_pipefail(tmp_path: Path) -> None:
    text = Path(".github/workflows/publish.yaml").read_text(encoding="utf-8")
    bad = "      - name: Unsafe pipe\n        run: python bench.py | tee report.md\n"
    good = (
        "      - name: Safe pipe\n        shell: bash\n        run: python bench.py | tee report.md\n"
        "      - name: Explicit pipefail\n        run: |\n"
        "          set -o pipefail\n          python bench.py | tee report.md\n"
    )
    first_steps = text.index("    steps:\n") + len("    steps:\n")
    path = tmp_path / "publish.yaml"
    path.write_text(text[:first_steps] + bad + text[first_steps:], encoding="utf-8")
    errors = verify_ci_workflow.validate_release_workflow(path)
    assert any("release job" in e and "Unsafe pipe" in e and "pipefail" in e for e in errors), (
        errors
    )
    path.write_text(text[:first_steps] + good + text[first_steps:], encoding="utf-8")
    assert not any(
        "Safe pipe" in e or "Explicit pipefail" in e
        for e in verify_ci_workflow.validate_release_workflow(path)
    )


def test_release_workflow_requires_wasm_enforcement_inside_cibuildwheel(tmp_path: Path) -> None:
    workflow = Path(".github/workflows/publish.yaml").read_text(encoding="utf-8")
    line = "            XYG_REQUIRE_WASM=1\n"
    assert line in workflow
    errors = _release_errors(tmp_path, workflow.replace(line, "", 1))
    assert any("XYG_REQUIRE_WASM=1" in e for e in errors), errors


@pytest.mark.parametrize(
    "command",
    [
        "cargo build --release --target wasm32-unknown-unknown -p xyg-wasm",
        "cargo build --target=wasm32-unknown-unknown --package xyg-wasm --release",
        "cargo build -pxyg-wasm --target wasm32-unknown-unknown",
        "npm  run   build:wasm",
        "node ./js/package-wasm.mjs target/x.wasm",
    ],
)
def test_single_producer_guard_tolerates_reordered_flags(command: str) -> None:
    assert verify_ci_workflow._runs_wasm_producer(command) is not None


@pytest.mark.parametrize(
    "command",
    [
        "cargo build -p xyg-wasm --bin geo_scene_conformance",
        "cargo build --release -p xyg-core",
        "cargo build --release --target wasm32-unknown-emscripten",
        "cargo build --target wasm32-unknown-unknown",
        "cargo test -p xyg-wasm",
        "npm run build",
        "echo 'npm run build:wasm' # not a command",
    ],
)
def test_single_producer_guard_ignores_non_producers(command: str) -> None:
    assert verify_ci_workflow._runs_wasm_producer(command) is None


def test_checker_ok_line_lists_every_validated_workflow(capsys: pytest.CaptureFixture[str]) -> None:
    assert verify_ci_workflow.main([]) == 0
    out = capsys.readouterr().out
    for name in (
        "publish.yaml",
        "merge-queue-ruleset.json",
    ):
        assert name in out


def _pipefail_errors(tmp_path: Path, step_yaml: str, *, header: str = "") -> list[str]:
    text = (
        "name: T\non: push\n"
        + header
        + "jobs:\n  j:\n    runs-on: groundbox-4vcpu-ubuntu-2404\n    steps:\n"
        + step_yaml
    )
    errors: list[str] = []
    verify_ci_workflow._require_pipefail_for_piped_steps(errors, text, "T")
    return errors


@pytest.mark.parametrize(
    "step",
    [
        # folded scalar: line structure is rewritten, so a pipe cannot be analyzed
        "      - name: Folded\n        run: >-\n          python bench.py | tee out.md\n",
        # unnamed step whose first key is run (indent 6)
        "      - run: python bench.py | tee out.md\n",
        "      - run: |\n          python bench.py | tee out.md\n",
        # pipe inside a command substitution inside double quotes is still a pipe
        '      - name: Subst\n        run: |\n          x="$(python bench.py | tail -1)"\n',
        # a `<<` that is arithmetic is not a heredoc, so the pipe after it still counts
        "      - name: Shift\n        run: |\n          n=$((1 << 3))\n          bench | tee out\n",
        # here-string is not a heredoc terminator either
        "      - name: Herestring\n        run: |\n          cat <<<word\n          bench | tee out\n",
        # only bash implies pipefail
        "      - name: Sh\n        shell: sh\n        run: bench | tee out\n",
        "      - name: Pwsh\n        shell: pwsh\n        run: bench | tee out\n",
        "      - name: Custom\n        shell: bash -e {0}\n        run: bench | tee out\n",
        # a mention in an echo is not a statement
        '      - name: Echo\n        run: |\n          echo "set -o pipefail"\n          bench | tee out\n',
        # turning it off again
        "      - name: Off\n        shell: bash\n        run: |\n          set +o pipefail\n          bench | tee out\n",
        "      - name: Off2\n        run: |\n          set -o pipefail\n          set +o pipefail\n          bench | tee out\n",
        # enabling after the pipe is too late
        "      - name: Late\n        run: |\n          bench | tee out\n          set -o pipefail\n",
    ],
)
def test_pipefail_rule_rejects_each_false_negative(tmp_path: Path, step: str) -> None:
    errors = _pipefail_errors(tmp_path, step)
    assert any("pipefail" in e for e in errors), (step, errors)


@pytest.mark.parametrize(
    "step",
    [
        "      - name: Bash\n        shell: bash\n        run: bench | tee out\n",
        "      - run: |\n          set -euo pipefail\n          bench | tee out\n",
        "      - name: Stmt\n        run: |\n          set -o pipefail\n          bench | tee out\n",
        "      - name: Continued\n        shell: bash\n        run: |\n          bench \\\n            | tee out\n",
        "      - name: Quoted\n        run: |\n          echo 'a | b'\n          grep -Eq '(^| )x' f\n          a || b\n",
        "      - name: Heredoc\n        run: |\n          python - <<'PY'\n          x = a | b\n          PY\n",
        "      - name: Folded no pipe\n        run: >-\n          echo one\n          two\n",
        "      - name: Comment\n        run: |\n          echo hi # a | b\n",
    ],
)
def test_pipefail_rule_accepts_safe_or_pipe_free_steps(tmp_path: Path, step: str) -> None:
    assert _pipefail_errors(tmp_path, step) == []


def test_pipefail_rule_honors_job_and_workflow_default_shell(tmp_path: Path) -> None:
    step = "      - name: P\n        run: bench | tee out\n"
    workflow_default = "defaults:\n  run:\n    shell: bash\n"
    assert _pipefail_errors(tmp_path, step, header=workflow_default) == []
    wrong_default = "defaults:\n  run:\n    shell: sh\n"
    assert _pipefail_errors(tmp_path, step, header=wrong_default)
    job_default = (
        "name: T\non: push\njobs:\n  j:\n    runs-on: x\n    defaults:\n      run:\n"
        "        shell: bash\n    steps:\n" + step
    )
    errors: list[str] = []
    verify_ci_workflow._require_pipefail_for_piped_steps(errors, job_default, "T")
    assert errors == []


def test_pipe_scanner_unit_cases() -> None:
    pipes = verify_ci_workflow._pipe_lines
    assert pipes(["n=$((1 << 3))", "a | b"]) == ["a | b"]
    assert pipes(['x="$(a | b)"']) == ['x="$(a | b)"']
    assert pipes(["x=$(a | b)"]) == ["x=$(a | b)"]
    assert pipes(["echo 'a | b' \"c | d\""]) == []
    assert pipes(["cat <<EOF", "a | b", "EOF", "c | d"]) == ["c | d"]


@pytest.mark.parametrize(
    "command",
    [
        "cargo build -p xyg-wasm \\\n    --release \\\n    --target wasm32-unknown-unknown",
        "cargo build --manifest-path crates/xyg-wasm/Cargo.toml --target wasm32-unknown-unknown",
        "cargo build --manifest-path=crates/xyg-wasm/Cargo.toml --release --target=wasm32-unknown-unknown",
        "npm run-script build:wasm",
        "pnpm run build:wasm",
        "yarn build:wasm",
    ],
)
def test_single_producer_guard_catches_continuations_manifest_paths_and_managers(
    command: str,
) -> None:
    body = "\n".join(f"          {line}" for line in command.splitlines())
    job = f"  j:\n    steps:\n      - name: Hidden\n        run: |\n{body}\n"
    lines = verify_ci_workflow._active_run_lines(job)
    assert any(verify_ci_workflow._runs_wasm_producer(line) for line in lines), command


def test_single_producer_guard_sees_folded_and_continued_commands() -> None:
    step = (
        "      - name: Hidden\n        run: >-\n          cargo build -p xyg-wasm\n"
        "          --target wasm32-unknown-unknown\n"
    )
    job = "  j:\n    steps:\n" + step
    lines = verify_ci_workflow._active_run_lines(job)
    assert [verify_ci_workflow._runs_wasm_producer(line) for line in lines] == [
        "cargo build -p xyg-wasm --target wasm32-unknown-unknown"
    ]


# Heredoc detection in code only, whole-value default shell, quoted run scalars.


@pytest.mark.parametrize(
    "opener",
    [
        'echo "use <<EOF"',
        "python -c 'print(1<<n)'",
        "n=$((x << shift))",
        "((x << shift))",
        "cat <<<word",
        "echo hi # <<EOF",
    ],
)
def test_heredoc_is_opened_only_by_plain_shell_code(tmp_path: Path, opener: str) -> None:
    """A quoted/arithmetic/commented `<<` must not swallow the pipe that follows."""
    assert verify_ci_workflow._heredoc_delimiter(opener) is None
    step = f"      - name: H\n        run: |\n          {opener}\n          bench | tee out\n"
    assert any("pipefail" in e for e in _pipefail_errors(tmp_path, step))


@pytest.mark.parametrize(
    ("command", "delimiter"),
    [
        ("cat <<EOF", "EOF"),
        ("python - <<'PY'", "PY"),
        ('python - <<"PY"', "PY"),
        ("cat <<-EOF", "EOF"),
        ("cat > f <<EOF && echo x", "EOF"),
    ],
)
def test_real_heredocs_still_open_one(command: str, delimiter: str) -> None:
    assert verify_ci_workflow._heredoc_delimiter(command) == delimiter


def test_step_ending_inside_a_heredoc_fails_closed(tmp_path: Path) -> None:
    unterminated = "      - name: H\n        run: |\n          cat <<EOF\n          a | b\n"
    errors = _pipefail_errors(tmp_path, unterminated)
    assert any("ends inside a heredoc" in e and "'EOF'" in e for e in errors), errors
    terminated = (
        "      - name: H\n        run: |\n          cat <<EOF\n          a | b\n          EOF\n"
    )
    assert _pipefail_errors(tmp_path, terminated) == []


@pytest.mark.parametrize("value", ["bash -e {0}", "sh", "pwsh", "bash {0}"])
def test_default_shell_must_be_exactly_bash(tmp_path: Path, value: str) -> None:
    step = "      - name: P\n        run: bench | tee out\n"
    assert _pipefail_errors(tmp_path, step, header=f"defaults:\n  run:\n    shell: {value}\n")
    job_default = (
        "name: T\non: push\njobs:\n  j:\n    runs-on: x\n    defaults:\n      run:\n"
        f"        shell: {value}\n    steps:\n" + step
    )
    errors: list[str] = []
    verify_ci_workflow._require_pipefail_for_piped_steps(errors, job_default, "T")
    assert errors


def test_default_shell_value_comment_is_ignored(tmp_path: Path) -> None:
    step = "      - name: P\n        run: bench | tee out\n"
    header = "defaults:\n  run:\n    shell: bash # pipefail\n"
    assert _pipefail_errors(tmp_path, step, header=header) == []


@pytest.mark.parametrize("quote", ["'", '"'])
def test_quoted_one_line_run_scalar_with_a_pipe_fails_closed(tmp_path: Path, quote: str) -> None:
    step = f"      - name: Q\n        run: {quote}bench | tee out{quote}\n"
    errors = _pipefail_errors(tmp_path, step)
    assert any("folded or quoted" in e for e in errors), errors
    assert (
        _pipefail_errors(tmp_path, f"      - name: Q\n        run: {quote}echo hi{quote}\n") == []
    )
    # Quoted scalars with a pipe stay acceptable when the shell is explicitly bash? No:
    # the YAML scalar is rewritten before the shell sees it, so it still fails closed.
    shelled = f"      - name: Q\n        shell: bash\n        run: {quote}bench | tee out{quote}\n"
    assert any("folded or quoted" in e for e in _pipefail_errors(tmp_path, shelled))


@pytest.mark.parametrize(
    "removed", ["--prerelease", "--latest=false", 'parse_tag(os.environ["GITHUB_REF_NAME"]).stage']
)
def test_release_prerelease_cannot_be_presented_as_latest_stable(
    tmp_path: Path, removed: str
) -> None:
    workflow = Path(".github/workflows/publish.yaml").read_text(encoding="utf-8")
    assert removed in workflow
    path = tmp_path / "publish.yaml"
    path.write_text(workflow.replace(removed, "removed", 1), encoding="utf-8")
    errors = verify_ci_workflow.validate_release_workflow(path)
    assert any("GitHub Release" in error for error in errors)


def test_release_pypi_requires_npm_readiness_opt_in(tmp_path: Path) -> None:
    workflow = Path(".github/workflows/publish.yaml").read_text(encoding="utf-8")
    path = tmp_path / "publish.yaml"
    path.write_text(
        workflow.replace(
            RELEASE_PUBLISH_GATE_LINE,
            RELEASE_PUBLISH_GATE_LINE.replace("vars.XYG_ALLOW_NPM_PUBLISH == 'true' && ", ""),
        ),
        encoding="utf-8",
    )
    errors = verify_ci_workflow.validate_release_workflow(path)
    assert any("is not gated by the dry-run predicate" in error for error in errors)


@pytest.mark.parametrize(
    "removed",
    ["name: browser-package", "python3 scripts/publish_node_packages.py node-dist --check"],
)
def test_release_npm_must_include_browser_cohort(tmp_path: Path, removed: str) -> None:
    workflow = Path(".github/workflows/publish.yaml").read_text(encoding="utf-8")
    prefix, publish = workflow.split("  publish-npm:\n", 1)
    path = tmp_path / "publish.yaml"
    path.write_text(
        prefix + "  publish-npm:\n" + publish.replace(removed, "removed", 1), encoding="utf-8"
    )
    errors = verify_ci_workflow.validate_release_workflow(path)
    assert any("npm trusted-publishing set" in error for error in errors)


@pytest.mark.parametrize(
    ("tag", "prerelease"),
    [
        ("xyg-v0.6.0", False),
        ("xyg-v0.6.0-alpha.1", True),
        ("xyg-v0.6.0-beta.2", True),
        ("xyg-v0.6.0-rc.3", True),
        ("xyg-v0.6.0rc3", True),
        ("xyg-v0.6.0a1", True),
        ("xyg-v0.6.0-rc.03", None),
    ],
)
def test_github_release_executes_canonical_prerelease_classification(
    tmp_path: Path, tag: str, prerelease: bool | None
) -> None:
    workflow = Path(".github/workflows/publish.yaml").read_text(encoding="utf-8")
    job = verify_ci_workflow._job_blocks(workflow)["github-release"]
    step = verify_ci_workflow._named_step_blocks(job)["Create release and attach browser artifacts"]
    command = "\n".join(verify_ci_workflow._step_run_lines(step))
    captured = tmp_path / "gh-args.json"
    fake_gh = tmp_path / "gh"
    fake_gh.write_text(
        f"#!{sys.executable}\nimport json, os, sys\nfrom pathlib import Path\nPath(os.environ['CAPTURED_GH_ARGS']).write_text(json.dumps(sys.argv[1:]))\n",
        encoding="utf-8",
    )
    fake_gh.chmod(0o755)
    result = subprocess.run(
        ["bash", "-e", "-o", "pipefail", "-c", command],
        check=False,
        capture_output=True,
        text=True,
        env={
            **os.environ,
            "PATH": str(tmp_path) + os.pathsep + os.environ["PATH"],
            "GITHUB_REF_NAME": tag,
            "GITHUB_REPOSITORY": "CurateLabs/xyg",
            "CAPTURED_GH_ARGS": str(captured),
        },
    )
    if prerelease is None:
        assert result.returncode != 0
        assert not captured.exists()
        return
    assert result.returncode == 0, result.stderr
    args = json.loads(captured.read_text())
    assert args[:3] == ["release", "create", tag]
    assert ("--prerelease" in args) is prerelease
    assert ("--latest=false" in args) is prerelease


@pytest.mark.parametrize(
    "removed", ["name: browser-package", '--tag "$GITHUB_REF_NAME"', "--check"]
)
def test_release_pypi_preflight_requires_browser_and_tag_validation(
    tmp_path: Path, removed: str
) -> None:
    workflow = Path(".github/workflows/publish.yaml").read_text(encoding="utf-8")
    prefix, publish = workflow.split("  publish:\n", 1)
    path = tmp_path / "publish.yaml"
    path.write_text(
        prefix + "  publish:\n" + publish.replace(removed, "removed", 1), encoding="utf-8"
    )
    errors = verify_ci_workflow.validate_release_workflow(path)
    assert any(
        "seven-package npm cohort" in error
        or "Verify complete npm cohort" in error
        or "name: browser-package" in error
        for error in errors
    )
