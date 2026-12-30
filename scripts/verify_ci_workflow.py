#!/usr/bin/env python3
"""Verify the release workflow, the runner policy, and the merge-queue ruleset.

`publish.yaml` is the only workflow that ships anything, so it is the only one
whose steps are checked here. The tests themselves run in `scripts/pre-push.sh`.

The workflows are YAML, but this checker intentionally stays stdlib-only so it
can run before the dev environment is installed. It does not try to be a full
YAML parser; it checks stable, high-value invariants that are easy to lose when
editing `.github/workflows/publish.yaml`.
"""

from __future__ import annotations

import argparse
import json
import re
import shlex
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Optional

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_RULESET = ROOT / ".github" / "merge-queue-ruleset.json"
DEFAULT_RELEASE_WORKFLOW = ROOT / ".github" / "workflows" / "publish.yaml"
DEFAULT_WORKFLOWS_DIR = ROOT / ".github" / "workflows"
REQUIRED_RELEASE_JOBS = {
    "wheels",
    "sdist",
    "wasm",
    "wasm-assets",
    "browser-package",
    "node-native-packages",
    "node-facade",
    "release-cohort-linux-x64",
    "publish",
    "publish-npm",
    "github-release",
}
# Pinned, fixed-size groundbox.dev runners. GitHub-hosted aliases, auto-sized
# groundbox labels, and other runner fleets stay rejected.
ALLOWED_RUNNERS = {
    "groundbox-2vcpu-ubuntu-2404",
    "groundbox-4vcpu-ubuntu-2404",
    "groundbox-4vcpu-ubuntu-2404-arm",
    "groundbox-windows-4vcpu",
    "groundbox-macos-6vcpu",
}
CODSPEED_HOSTED_RUNNER = "codspeed-macro"


def _is_structural_npm_trusted_job(block: str, runner: str) -> bool:
    environment, environment_unsafe = _direct_yaml_key_values(block, "environment", indent=4)
    permissions = _unique_mapping_block(block, "permissions", indent=4)
    if permissions is None:
        return False
    id_token, id_token_unsafe = _direct_yaml_key_values(permissions, "id-token", indent=6)
    return (
        runner == "ubuntu-latest"
        and not environment_unsafe
        and environment == ["npm"]
        and not id_token_unsafe
        and id_token == ["write"]
    )


def _job_blocks(text: str) -> dict[str, str]:
    lines = text.splitlines()
    try:
        start = next(i for i, line in enumerate(lines) if line == "jobs:")
    except StopIteration:
        return {}

    blocks: dict[str, list[str]] = {}
    current: Optional[str] = None
    unsafe_index = 0
    for line in lines[start + 1 :]:
        if line.strip() and len(line) == len(line.lstrip(" ")):
            break
        parsed = _direct_yaml_mapping(line)
        if parsed is not None and parsed[0] == 2 and not parsed[3].strip():
            _indent, job_name, unsafe, _value = parsed
            if unsafe or job_name is None:
                unsafe_index += 1
                current = f"__unsafe_job_{unsafe_index}"
            else:
                current = job_name
            blocks[current] = [line]
            continue
        if current is not None:
            blocks[current].append(line)
    return {name: "\n".join(block) for name, block in blocks.items()}


def _matrix_os_values(job_text: str) -> tuple[list[str], bool]:
    """Return static ``strategy.matrix.os`` values and whether an axis is dynamic."""
    lines = job_text.splitlines()
    try:
        start = next(i for i, line in enumerate(lines) if line == "      matrix:")
    except StopIteration:
        return [], False
    matrix_lines: list[str] = []
    for line in lines[start + 1 :]:
        if line.strip() and len(line) - len(line.lstrip()) <= 6:
            break
        matrix_lines.append(_strip_yaml_comment(line))

    values: list[str] = []
    direct_axes = []
    axis_unsafe = False
    include_unsafe = False
    in_include = False
    for index, line in enumerate(matrix_lines):
        parsed = _direct_yaml_mapping(line)
        if parsed is not None and parsed[0] == 8 and parsed[1] == "include":
            in_include = True
            include_unsafe = include_unsafe or parsed[2] or bool(parsed[3].strip())
            continue
        if in_include and line.strip() and len(line) - len(line.lstrip()) <= 8:
            in_include = False
        if in_include:
            flow_item = line.strip()
            if flow_item.startswith("- {"):
                if not flow_item.endswith("}"):
                    include_unsafe = True
                    continue
                os_values: list[str] = []
                for match in re.finditer(
                    rf"(?:^|[,{{])\s*(?P<key>{_YAML_KEY_TOKEN})\s*:\s*"
                    r"(?P<value>[^,}]+)",
                    flow_item.removeprefix("- "),
                ):
                    key, unsafe = _decode_yaml_key(match.group("key"))
                    include_unsafe = include_unsafe or unsafe
                    if key == "os":
                        raw_value = match.group("value").strip()
                        if raw_value.startswith(('"', "'")):
                            include_unsafe = True
                        os_values.append(raw_value.strip("\"'"))
                if len(os_values) != 1 or os_values[0].startswith("${{"):
                    include_unsafe = True
                else:
                    values.extend(os_values)
                continue
            item = _sequence_item_yaml_mapping(line)
            continuation = _direct_yaml_mapping(line)
            include_mapping = item or (
                continuation if continuation is not None and continuation[0] == 12 else None
            )
            if include_mapping is not None:
                _indent, key, unsafe, value = include_mapping
                include_unsafe = include_unsafe or unsafe
                if key == "os":
                    raw_value = value.strip()
                    if not raw_value or raw_value.startswith(("{", "[", "${{", '"', "'")):
                        include_unsafe = True
                    else:
                        values.append(raw_value)
                continue
            if line.strip() and len(line) - len(line.lstrip()) >= 10:
                include_unsafe = True
            continue
        if parsed is not None and parsed[0] == 8 and parsed[1] == "os":
            direct_axes.append(parsed)
            value = parsed[3].strip()
            inline_list = re.fullmatch(r"\[(.*)\]", value)
            if inline_list:
                axis_unsafe = True
                continue
            if not value:
                for value_line in matrix_lines[index + 1 :]:
                    if not value_line.strip():
                        continue
                    if len(value_line) - len(value_line.lstrip()) <= 8:
                        break
                    value_match = re.fullmatch(r"\s{10}-\s+(.+?)\s*", value_line)
                    if value_match:
                        scalar = value_match.group(1).strip()
                        if scalar.startswith(("{", "[", "|", ">", "${{", '"', "'")):
                            axis_unsafe = True
                        else:
                            values.append(scalar)
                        continue
                    axis_unsafe = True
            continue
    dynamic_axis = (
        axis_unsafe
        or include_unsafe
        or len(direct_axes) > 1
        or (
            len(direct_axes) == 1
            and (
                direct_axes[0][2]
                or bool(direct_axes[0][3].strip() and not direct_axes[0][3].strip().startswith("["))
            )
        )
    )
    return values, dynamic_axis


def _missing_needles(block: str, needles: tuple[str, ...]) -> list[str]:
    return [needle for needle in needles if needle not in block]


_YAML_KEY_TOKEN = r"""(?:"(?:\\.|[^"\\])*"|'(?:''|[^'])*'|[A-Za-z_][A-Za-z0-9_-]*)"""
_DIRECT_YAML_KEY = re.compile(rf"^(?P<key>{_YAML_KEY_TOKEN})\s*:(?=\s|$)(?P<value>.*)$")
_NODE_PROPERTY_MAPPING_KEY = re.compile(
    rf"^(?:(?:![^\s]+|&[^\s]+)\s+)+"
    rf"(?:{_YAML_KEY_TOKEN}|\*[^\s:]+|<<)\s*:(?=\s|$)"
)
_ALIAS_OR_MERGE_MAPPING_KEY = re.compile(r"^(?:\*[^\s:]+|<<)\s*:(?=\s|$)")
_YAML_NODE_PROPERTIES_ONLY = re.compile(r"(?:(?:![^\s]+|&[^\s]+)\s*)+")


def _strip_yaml_comment(line: str) -> str:
    """Remove a YAML comment while preserving ``#`` inside quoted scalars."""
    quote: Optional[str] = None
    index = 0
    while index < len(line):
        char = line[index]
        if quote == '"':
            if char == "\\":
                index += 2
                continue
            if char == '"':
                quote = None
        elif quote == "'":
            if char == "'" and index + 1 < len(line) and line[index + 1] == "'":
                index += 2
                continue
            if char == "'":
                quote = None
        elif char in {'"', "'"}:
            quote = char
        elif char == "#" and (index == 0 or line[index - 1].isspace()):
            return line[:index].rstrip()
        index += 1
    return line.rstrip()


def _yaml_code_lines(text: str) -> list[str]:
    """Return comment-free source lines for indentation-scoped checks.

    The protected keys below are checked only at their exact structural
    indentation. More deeply indented scalar content is irrelevant; a rare
    same-indent quoted continuation that resembles a protected structural key
    deliberately fails closed rather than requiring a full YAML parser.
    """
    return [_strip_yaml_comment(line) for line in text.splitlines()]


def _decode_yaml_key(token: str) -> tuple[Optional[str], bool]:
    """Return a simple scalar key and whether its spelling is unsupported.

    JSON decoding covers YAML's common double-quoted escapes, including
    ``\\u`` spellings used to hide ASCII workflow keys. YAML-only escape forms
    (for example ``\\x`` or ``\\U``) fail closed rather than attempting to
    duplicate a complete YAML scalar decoder.
    """
    if token.startswith('"'):
        try:
            decoded = json.loads(token)
        except (json.JSONDecodeError, UnicodeDecodeError):
            return None, True
        return (decoded, False) if isinstance(decoded, str) else (None, True)
    if token.startswith("'"):
        return token[1:-1].replace("''", "'"), False
    return token, False


def _yaml_mapping_keys(text: str) -> list[tuple[Optional[int], Optional[str], bool]]:
    """Lex block mapping keys as ``(indent, value, unsafe_syntax)``."""
    lines = _yaml_code_lines(text)
    keys: list[tuple[Optional[int], Optional[str], bool]] = []
    explicit = re.compile(rf"^\?\s+(?P<key>{_YAML_KEY_TOKEN})(?:\s*:.*)?\s*$")
    for line in lines:
        indent = len(line) - len(line.lstrip(" "))
        body = line[indent:]
        match = _DIRECT_YAML_KEY.match(body)
        if match is not None:
            value, unsafe = _decode_yaml_key(match.group("key"))
            keys.append((indent, value, unsafe))
        elif (match := explicit.match(body)) is not None:
            value, _unsafe = _decode_yaml_key(match.group("key"))
            # Explicit keys are valid YAML but unnecessary in these protected
            # workflow scopes. Treat even a recognized spelling as unsafe so
            # a following value line cannot alter the reviewed structure.
            keys.append((indent, value, True))
        elif body == "?" or body.startswith("? "):
            # Complex/multiline explicit keys are irrelevant to these
            # workflow contracts and hard to normalize without a YAML parser.
            # Treat the explicit key indicator itself as unsafe at this scope.
            keys.append((indent, None, True))
        elif body.startswith('"') and "\\" in body:
            # A double-quoted key can continue onto another source line with a
            # backslash, hiding the decoded key from a line-local lexer.
            keys.append((indent, None, True))
        elif _NODE_PROPERTY_MAPPING_KEY.match(body) or _ALIAS_OR_MERGE_MAPPING_KEY.match(body):
            # YAML node properties, aliases, and merge keys can normalize or
            # import an effective mapping key (for example
            # ``!!str BASH_ENV:``, ``*anchored_key:``, or ``<<: *defaults``).
            # Protected workflow scopes do not need them, so fail closed.
            keys.append((indent, None, True))
    return keys


def _direct_yaml_mapping(
    line: str,
) -> Optional[tuple[int, Optional[str], bool, str]]:
    """Return ``(indent, decoded_key, unsafe, raw_value)`` for a block key."""
    indent = len(line) - len(line.lstrip(" "))
    match = _DIRECT_YAML_KEY.match(line[indent:])
    if match is None:
        return None
    key, unsafe = _decode_yaml_key(match.group("key"))
    return indent, key, unsafe, match.group("value")


def _sequence_item_yaml_mapping(
    line: str,
) -> Optional[tuple[int, Optional[str], bool, str]]:
    """Return the first mapping entry carried by a block sequence item.

    A step written as ``- uses: ...`` has a mapping key two columns deeper
    than the sequence indicator. Decode that key exactly like a regular block
    key so quoted and escape-equivalent spellings cannot disappear from
    structural step checks.
    """
    indent = len(line) - len(line.lstrip(" "))
    item = re.match(r"^-\s+(?P<mapping>.*)$", line[indent:])
    if item is None:
        return None
    match = _DIRECT_YAML_KEY.match(item.group("mapping"))
    if match is None:
        return None
    key, unsafe = _decode_yaml_key(match.group("key"))
    return indent + 2, key, unsafe, match.group("value")


def _step_direct_key_values(step: str, key: str) -> tuple[list[str], bool]:
    """Return direct values for one key in a standard Actions step mapping."""
    values: list[str] = []
    unsafe = False
    for index, line in enumerate(_yaml_code_lines(step)):
        parsed = _sequence_item_yaml_mapping(line) if index == 0 else _direct_yaml_mapping(line)
        if parsed is None or parsed[0] != 8:
            continue
        _indent, candidate, candidate_unsafe, value = parsed
        if candidate_unsafe:
            unsafe = True
        elif candidate == key:
            values.append(value.strip())
    return values, unsafe


def _has_yaml_key(text: str, key: str, *, indent: Optional[int] = None) -> bool:
    """Recognize equivalent YAML mapping-key spellings.

    Unrecognized escape-encoded mapping keys fail closed: allowing one in a
    protected scope would let the YAML parser reveal ``run``, ``ENV``, or a
    suppression key only after this stdlib-only verifier had approved it.
    """
    return any(
        (candidate_indent is not None or indent is None)
        and (indent is None or candidate_indent == indent)
        and (unsafe or candidate == key)
        for candidate_indent, candidate, unsafe in _yaml_mapping_keys(text)
    )


def _direct_yaml_key_count(text: str, key: str, *, indent: int) -> int:
    """Count equivalent direct mapping keys at one block indentation."""
    return sum(
        candidate_indent == indent and (unsafe or candidate == key)
        for candidate_indent, candidate, unsafe in _yaml_mapping_keys(text)
    )


def _direct_yaml_key_values(text: str, key: str, *, indent: int) -> tuple[list[str], bool]:
    """Return normalized direct values and whether that scope is ambiguous."""
    values: list[str] = []
    for line in _yaml_code_lines(text):
        parsed = _direct_yaml_mapping(line)
        if parsed is None:
            continue
        candidate_indent, candidate, unsafe, value = parsed
        if candidate_indent == indent and candidate == key and not unsafe:
            values.append(value.strip())
    unsafe = any(
        candidate_indent == indent and candidate_unsafe
        for candidate_indent, _candidate, candidate_unsafe in _yaml_mapping_keys(text)
    )
    return values, unsafe


def _unique_mapping_block(text: str, key: str, *, indent: int) -> Optional[str]:
    """Return one block-style mapping value, bounded by its indentation."""
    # Count all normalized occurrences before selecting the reviewed block.
    # In particular, an inline duplicate (``"on": {}``) or an unsupported
    # equivalent spelling must not be ignored merely because one ordinary
    # block-style occurrence is also present.
    if _direct_yaml_key_count(text, key, indent=indent) != 1:
        return None
    raw_lines = text.splitlines()
    code_lines = _yaml_code_lines(text)
    starts: list[int] = []
    for index, line in enumerate(code_lines):
        parsed = _direct_yaml_mapping(line)
        if parsed is None or parsed[0] != indent or parsed[1] != key or parsed[2]:
            continue
        value = parsed[3].strip()
        if not value or _YAML_NODE_PROPERTIES_ONLY.fullmatch(value):
            starts.append(index)
    if len(starts) != 1:
        return None
    start = starts[0]
    end = len(raw_lines)
    for index in range(start + 1, len(code_lines)):
        line = code_lines[index]
        if line.strip() and len(line) - len(line.lstrip(" ")) <= indent:
            end = index
            break
    return "\n".join(raw_lines[start + 1 : end])


def _has_safe_release_dry_run_input(text: str) -> bool:
    """Validate the exact nested manual-release dry-run input mapping."""
    block = _unique_mapping_block(text, "on", indent=0)
    if block is None:
        return False
    block = _unique_mapping_block(block, "workflow_dispatch", indent=2)
    if block is None:
        return False
    block = _unique_mapping_block(block, "inputs", indent=4)
    if block is None:
        return False
    block = _unique_mapping_block(block, "dry_run", indent=6)
    if block is None:
        return False
    type_values, type_unsafe = _direct_yaml_key_values(block, "type", indent=8)
    default_values, default_unsafe = _direct_yaml_key_values(block, "default", indent=8)
    return (
        not type_unsafe
        and not default_unsafe
        and type_values == ["boolean"]
        and default_values == ["true"]
    )


def _require_unique_workflow_structure(
    errors: list[str],
    text: str,
    workflow_label: str,
    required_jobs: set[str],
) -> None:
    """Reject duplicate/encoded overrides of protected workflow mappings."""
    top_blocks: dict[str, Optional[str]] = {}
    for key in ("on", "jobs"):
        block = _unique_mapping_block(text, key, indent=0)
        top_blocks[key] = block
        if block is None:
            errors.append(
                f"{workflow_label} workflow must define exactly one unambiguous block-style "
                "top-level "
                f"{key!r} key"
            )

    job_keys: list[tuple[Optional[int], Optional[str], bool]] = []
    if top_blocks["jobs"] is not None:
        job_keys = _yaml_mapping_keys(top_blocks["jobs"] or "")

    unsafe_job_key = any(indent == 2 and unsafe for indent, _key, unsafe in job_keys)
    for job in sorted(required_jobs):
        count = sum(
            indent == 2 and candidate == job and not unsafe
            for indent, candidate, unsafe in job_keys
        )
        if unsafe_job_key or count != 1:
            errors.append(
                f"{workflow_label} workflow must define exactly one unambiguous {job!r} job"
            )


def _steps_block(job_text: str) -> str:
    """Return the unique actual ``steps:`` sequence inside one job."""
    return _unique_mapping_block(job_text, "steps", indent=4) or ""


def _step_sequence_blocks(job_text: str) -> list[str]:
    """Return the actual sequence items under a job's unique ``steps`` key."""
    blocks: list[list[str]] = []
    current: Optional[list[str]] = None
    for line in _steps_block(job_text).splitlines():
        if re.match(r"^      -(?:\s|$)", line):
            current = [line]
            blocks.append(current)
        elif current is not None:
            current.append(line)
    return ["\n".join(block) for block in blocks]


def _named_step_blocks(job_text: str) -> dict[str, str]:
    """Return named blocks from the job's actual ``steps:`` sequence."""
    blocks: dict[str, str] = {}
    for block in _step_sequence_blocks(job_text):
        first = _strip_yaml_comment(block.splitlines()[0])
        match = re.match(r"^      - name:\s*(.+?)\s*$", first)
        if match is not None:
            blocks[match.group(1)] = block
    return blocks


def _require_step_contains(
    errors: list[str], job_text: str, step: str, description: str, *needles: str
) -> None:
    block = _named_step_blocks(job_text).get(step)
    if block is None:
        errors.append(f"missing required CI step {step!r}")
        return
    missing = _missing_needles(block, needles)
    if missing:
        errors.append(f"CI step {step!r} missing {description}: {missing}")


def _step_run_lines(step_block: str) -> list[str]:
    """Return executable lines from one named step's ``run`` value only."""
    lines = step_block.splitlines()
    for index, line in enumerate(lines):
        match = re.fullmatch(r"        run:\s*(.*?)\s*", line)
        if match is None:
            continue
        value = match.group(1)
        # Folded scalars concatenate adjacent source lines before the shell
        # sees them. That makes a visually separate ``# disabled`` line turn
        # the following command into comment text, so this exact-command gate
        # accepts only a one-line value or a literal block.
        if value.startswith(">"):
            return []
        if value not in {"|", "|-", "|+"}:
            return [value] if value and not value.startswith("#") else []

        commands: list[str] = []
        for command in lines[index + 1 :]:
            if command.strip() and len(command) - len(command.lstrip()) <= 8:
                break
            stripped = command.strip()
            if stripped and not stripped.startswith("#"):
                commands.append(stripped)
        return commands
    return []


def _require_step_runs_exactly(
    errors: list[str],
    job_text: str,
    step: str,
    description: str,
    *commands: str,
) -> None:
    """Require the exact active command list in a hard-gate named step."""
    block = _named_step_blocks(job_text).get(step)
    if block is None:
        errors.append(f"missing required step {step!r}")
        return
    # Membership is insufficient: a needle could otherwise be heredoc data,
    # an uninvoked function body, or one folded argument to another command.
    forbidden_step_keys = ("if", "continue-on-error", "working-directory", "shell")
    forbidden_job_keys = (
        "if",
        "needs",
        "continue-on-error",
        "defaults",
        "container",
        "strategy",
    )
    if (
        _direct_yaml_key_count(block, "run", indent=8) != 1
        or _step_run_lines(block) != list(commands)
        or any(_has_yaml_key(block, key, indent=8) for key in forbidden_step_keys)
        or any(_has_yaml_key(job_text, key, indent=4) for key in forbidden_job_keys)
    ):
        errors.append(f"step {step!r} missing {description}: {list(commands)!r}")


def _require_job_contains(
    errors: list[str],
    jobs: dict[str, str],
    job: str,
    workflow_label: str,
    description: str,
    *needles: str,
) -> None:
    block = jobs.get(job)
    if block is None:
        errors.append(f"missing required {workflow_label} job {job!r}")
        return
    missing = _missing_needles(block, needles)
    if missing:
        errors.append(f"{workflow_label} {job} job missing {description}: {missing}")


def _step_block(job_text: str, step_needle: str) -> Optional[str]:
    """The indented block of the step whose `uses:`/`run:` line contains
    `step_needle` — the step's own lines only, so a same-level sibling step
    can't mask a missing key.

    The prefix (the step's own `uses:`/`name:`/`run:` line) is matched with
    `[^\\n]*`, not a dot-all `.*` — under re.DOTALL a greedy `.*` would happily
    span past earlier sibling steps and swallow their `if:` lines too, which
    defeats the whole point of scoping this to one step.
    """
    match = re.search(
        rf"( *)- (?:uses|name|run): [^\n]*{re.escape(step_needle)}[^\n]*\n([\s\S]*?)(?=\n\1- |\Z)",
        _steps_block(job_text),
    )
    return None if match is None else match.group(0)


# The one condition that actually gates a PyPI upload: the explicit
# XYG_ALLOW_PYPI_PUBLISH repository-variable opt-in (which does not exist by
# default on this fork, see issue #13), an XYG-owned tag, AND the manual
# dry-run switch.
# Requiring this exact predicate on the upload step itself — not merely *an*
# `if:` — is the point: `if: always()` or any unrelated condition would
# satisfy a mere presence check while gating nothing.
PYPI_PUBLISH_GATE = (
    "if: vars.XYG_ALLOW_NPM_PUBLISH == 'true' && vars.XYG_ALLOW_PYPI_PUBLISH == 'true' && "
    "startsWith(github.ref, 'refs/tags/xyg-v') && "
    "(github.event_name != 'workflow_dispatch' || github.event.inputs.dry_run != 'true')"
)
REAL_PUBLISH_STEP_GATE = "if: github.event_name == 'push' || github.event.inputs.dry_run != 'true'"
GITHUB_RELEASE_GATE = (
    "vars.XYG_ALLOW_PYPI_PUBLISH == 'true' && "
    "vars.XYG_ALLOW_NPM_PUBLISH == 'true' && "
    "startsWith(github.ref, 'refs/tags/xyg-v') && "
    "(github.event_name != 'workflow_dispatch' || github.event.inputs.dry_run != 'true')"
)

# The fork repository guard on the publish job itself (issue #13): only
# CurateLabs/xyg may reach the OIDC upload. PyPI trusted publishing is bound
# to this slug, workflow filename publish.yaml, and environment `pypi`.
PUBLISH_REPOSITORY_GUARD = "github.repository == 'CurateLabs/xyg'"


def _step_carries_publish_gate(job_text: str, step_needle: str) -> bool:
    block = _step_block(job_text, step_needle)
    if block is None:
        return False
    values, unsafe = _direct_yaml_key_values(block, "if", indent=8)
    expected = PYPI_PUBLISH_GATE.partition(":")[2].strip()
    return not unsafe and values == [expected]


def _require_unshallow_checkouts(errors: list[str], text: str, workflow_label: str) -> None:
    """Every checkout must fetch full history, tags included.

    The distribution version is derived from the latest `xyg-v*` tag
    (uv-dynamic-versioning in pyproject), and `actions/checkout` defaults to a
    depth-1 clone carrying no tags at all. Under that default the version
    resolves to the `0.0.0` fallback *silently* — a build succeeds and ships the
    wrong number rather than failing. So a shallow checkout here is a publishing
    bug, not a performance tweak, and it is invisible until someone reads a
    PyPI page. Cheap to require, expensive to notice late.
    """
    checkout_count = 0
    for job in _job_blocks(text).values():
        for step in _step_sequence_blocks(job):
            uses_values, uses_unsafe = _step_direct_key_values(step, "uses")
            uses_checkout = uses_unsafe or any(
                value.startswith("actions/checkout@") for value in uses_values
            )
            if not uses_checkout:
                continue
            checkout_count += 1
            with_block = _unique_mapping_block(step, "with", indent=8)
            if with_block is not None:
                values, unsafe = _direct_yaml_key_values(with_block, "fetch-depth", indent=10)
            else:
                values, unsafe = [], False
            if not unsafe and values == ["0"]:
                continue
            errors.append(
                f"{workflow_label} workflow has an actions/checkout step without a unique "
                "direct `fetch-depth: 0` input — the distribution version is derived from "
                "git tags, which a shallow checkout does not fetch, so the build would "
                "quietly fall back to 0.0.0"
            )
    if checkout_count == 0:
        errors.append(f"{workflow_label} workflow has no structurally recognized checkout step")


def _workflow_trigger_block(text: str, trigger: str) -> Optional[str]:
    """Return one trigger mapping from the unique top-level ``on`` block."""
    on_block = _unique_mapping_block(text, "on", indent=0)
    if on_block is None:
        return None
    return _unique_mapping_block(on_block, trigger, indent=2)


def _require_trigger_with_direct_option(
    errors: list[str],
    text: str,
    workflow_label: str,
    trigger: str,
    option: str,
    expected: str,
) -> None:
    """Require one direct trigger option inside the unique ``on`` mapping."""
    block = _workflow_trigger_block(text, trigger)
    if block is None:
        errors.append(f"{workflow_label} workflow missing {trigger} trigger")
        return
    values, unsafe = _direct_yaml_key_values(block, option, indent=4)
    if unsafe or values != [expected]:
        errors.append(
            f"{workflow_label} {trigger} trigger must define exactly one direct "
            f"{option}: {expected} option"
        )


WASM_ARTIFACT = "wasm-assets"
WASM_VERIFY_STEP = "Verify packaged WASM assets (missing or stale fails here)"
RELEASE_WASM_PRODUCER = "wasm-assets"
RELEASE_WASM_CONSUMER_JOBS = ("wheels", "wasm", "browser-package", "sdist")
RELEASE_WASM_DOWNLOAD_STEP = "Fetch packaged WASM assets from the wasm-assets producer"


# Anything that compiles or packages xyg-wasm outside the producer is a second,
# unverified producer whose output a consumer could mistake for the real one.
def _runs_wasm_producer(line: str) -> Optional[str]:
    """Name the producer command a shell line runs, whatever the flag order or spelling.

    Parses the arguments instead of matching one exact string, so reordered, abbreviated,
    or package-manager-spelled invocations cannot slip a second, unverified producer past
    the single-producer rule. Callers join backslash-continued lines first.
    """
    try:
        words = shlex.split(line, comments=True)
    except ValueError:
        words = line.split()
    managers = {"npm", "pnpm", "yarn", "bun"}
    if "build:wasm" in words and managers & set(words):
        return "npm run build:wasm"
    if any(word.endswith("package-wasm.mjs") for word in words):
        return "node js/package-wasm.mjs"
    if "cargo" in words and "build" in words:

        def flag_value(*flags: str) -> list[str]:
            values: list[str] = []
            for index, word in enumerate(words):
                if word in flags and index + 1 < len(words):
                    values.append(words[index + 1])
                for flag in flags:
                    if flag.startswith("--") and word.startswith(flag + "="):
                        values.append(word[len(flag) + 1 :])
                if word.startswith("-p") and not word.startswith("--") and "-p" in flags:
                    values.append(word[2:])
            return values

        package = "xyg-wasm" in flag_value("-p", "--package") or any(
            value.replace("\\", "/").rstrip("/").endswith("xyg-wasm/Cargo.toml")
            for value in flag_value("--manifest-path")
        )
        if package and WASM_TARGET in flag_value("--target"):
            return "cargo build -p xyg-wasm --target wasm32-unknown-unknown"
    return None


WASM_TARGET = "wasm32-unknown-unknown"


def _require_wasm_asset_contract(errors: list[str], jobs: dict[str, str]) -> None:
    """One producer, explicit consumers, early verification (#1005, §33)."""
    label = "release"
    producer_name = RELEASE_WASM_PRODUCER
    download_step = RELEASE_WASM_DOWNLOAD_STEP
    producer = jobs.get(producer_name)
    if producer is None:
        errors.append(f"{label} workflow missing the single WASM producer job {producer_name}")
        return
    for needle in (
        "npm run build:wasm",
        "node js/build.mjs",
        "scripts/verify_wasm_assets.py",
        "actions/upload-artifact@",
        f"name: {WASM_ARTIFACT}",
        "if-no-files-found: error",
        "cargo tree -p xyg-wasm --target wasm32-unknown-unknown",
        "packages/xy-client/dist/xyg-wasm.wasm",
        "python/xyg/static/xyg-wasm.manifest.json",
    ):
        if needle not in producer:
            errors.append(f"{label} {producer_name} producer missing {needle!r}")
    _require_step_runs_exactly(
        errors,
        producer,
        "Build raw browser adapter with shared frozen PNG",
        "exact fail-closed wasm32 build and dependency evidence commands",
        "set -euo pipefail",
        "cargo build -p xyg-wasm --release --target wasm32-unknown-unknown",
        "cargo tree -p xyg-wasm --target wasm32-unknown-unknown --edges normal --prefix none --format '{p}|{f}' --color never | tee wasm-tree.txt",
        "python3 scripts/check_wasm_features.py wasm-tree.txt",
    )
    _require_step_runs_exactly(
        errors,
        producer,
        "Build static worker and package WASM artifact",
        "worker build, packaging contract tests, then the single packaging command",
        "npm ci",
        "node js/build.mjs",
        "node --test js/test/package-wasm-contract.test.mjs js/test/package-wasm-manifest.test.mjs",
        "npm run build:wasm",
    )
    for key in ("if", "needs", "continue-on-error"):
        if _has_yaml_key(producer, key, indent=4):
            errors.append(f"{label} {producer_name} producer must not use job-level {key!r}")
    if any(
        _has_yaml_key(block, "continue-on-error", indent=8)
        for block in _step_sequence_blocks(producer)
    ):
        errors.append(f"{label} {producer_name} producer steps must not use continue-on-error")
    for name, block in sorted(jobs.items()):
        if name == producer_name:
            continue
        for command in sorted(
            {c for c in map(_runs_wasm_producer, _active_run_lines(block)) if c is not None}
        ):
            errors.append(f"{label} job {name!r} must consume wasm-assets, not run {command!r}")
    for name in RELEASE_WASM_CONSUMER_JOBS:
        block = jobs.get(name, "")
        values, unsafe = _direct_yaml_key_values(block, "needs", indent=4)
        needed = {item.strip() for item in (values[0] if values else "").strip("[]").split(",")}
        if unsafe or producer_name not in needed:
            errors.append(f"{label} WASM consumer {name!r} must list {producer_name} in needs")
        steps = _named_step_blocks(block)
        order = list(steps)
        download = steps.get(download_step)
        verify = steps.get(WASM_VERIFY_STEP)
        if download is None or verify is None:
            errors.append(
                f"{label} WASM consumer {name!r} must download then verify the packaged WASM assets"
            )
            continue
        if order.index(download_step) > order.index(WASM_VERIFY_STEP):
            errors.append(f"{label} WASM consumer {name!r} must download before it verifies")
        # wasm-worker.js is not in the artifact; only the client build creates it, so the
        # build must run before the verifier (a clean checkout would otherwise fail every
        # time: tests/test_verify_wasm_assets.py reconstructs this per consumer).
        built = any(
            "node js/build.mjs" in line
            for step_name in order[: order.index(WASM_VERIFY_STEP)]
            for line in _step_run_lines(steps[step_name])
        )
        if not built:
            errors.append(
                f"{label} WASM consumer {name!r} must run node js/build.mjs before verifying "
                "(wasm-worker.js is built, not downloaded)"
            )
        for needle in ("actions/download-artifact@", f"name: {WASM_ARTIFACT}"):
            if needle not in download:
                errors.append(f"{label} WASM consumer {name!r} download step missing {needle!r}")
        if "verify_wasm_assets.py" not in verify:
            errors.append(
                f"{label} WASM consumer {name!r} verify step must run verify_wasm_assets.py"
            )
        if any(
            _has_yaml_key(step, key, indent=8)
            for step in (download, verify)
            for key in ("if", "continue-on-error")
        ):
            errors.append(f"{label} WASM consumer {name!r} asset steps must be unconditional")
    # job -> must also build with XYG_REQUIRE_WASM=1 (every artifact must verify with
    # --require-wasm; the Pyodide wheel's build happens inside cibuildwheel).
    for name, needs_env in {"wheels": True, "sdist": True, "wasm": False}.items():
        block = jobs.get(name, "")
        if (needs_env and 'XYG_REQUIRE_WASM: "1"' not in block) or "--require-wasm" not in block:
            errors.append(
                f"{label} {name} job must build with XYG_REQUIRE_WASM and verify --require-wasm"
                if needs_env
                else f"{label} {name} job must verify --require-wasm"
            )


def _active_run_lines(job_text: str) -> list[str]:
    """Every shell command of every ``run:`` step in a job.

    Backslash-continued lines are joined and a folded ``run: >`` scalar becomes one
    command, so the single-producer guard sees what the shell sees.
    """
    lines: list[str] = []
    for step in _step_sequence_blocks(job_text):
        commands, analyzable = _step_run_commands(step)
        lines.extend(commands if analyzable else [" ".join(commands)])
    return lines


AGGREGATE_STATUS_NAME = "Release surfaces"


def validate_merge_queue_ruleset(path: Path = DEFAULT_RULESET) -> list[str]:
    """The checked-in ruleset must keep the lean one-aggregate queue contract."""
    try:
        ruleset = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return [f"cannot read merge-queue ruleset {path}: {exc}"]
    errors: list[str] = []
    if ruleset.get("target") != "branch" or ruleset.get("enforcement") != "active":
        errors.append("merge-queue ruleset must be an active branch ruleset")
    ref_name = (ruleset.get("conditions") or {}).get("ref_name") or {}
    if ref_name.get("include") != ["refs/heads/main"] or ref_name.get("exclude") != []:
        errors.append("merge-queue ruleset must target exactly refs/heads/main")
    rules = ruleset.get("rules") or []
    queues = [rule for rule in rules if rule.get("type") == "merge_queue"]
    if len(queues) != 1:
        errors.append("merge-queue ruleset must define exactly one merge_queue rule")
    elif queues[0].get("parameters") != MERGE_QUEUE_PARAMETERS:
        errors.append(
            f"merge-queue ruleset parameters must be {MERGE_QUEUE_PARAMETERS}, "
            f"found {queues[0].get('parameters')}"
        )
    for rule in rules:
        if rule.get("type") == "merge_queue":
            continue
        # One lean required aggregate, no duplicate required statuses.
        contexts = [
            check.get("context")
            for check in (rule.get("parameters") or {}).get("required_status_checks", [])
        ]
        if rule.get("type") != "required_status_checks" or contexts != [AGGREGATE_STATUS_NAME]:
            errors.append(
                f"merge-queue ruleset may only add the single {AGGREGATE_STATUS_NAME!r} "
                f"required status; found {rule.get('type')} {contexts}"
            )
    return errors


MERGE_QUEUE_PARAMETERS = {
    "check_response_timeout_minutes": 240,
    "grouping_strategy": "ALLGREEN",
    "max_entries_to_build": 1,
    "max_entries_to_merge": 1,
    "merge_method": "SQUASH",
    "min_entries_to_merge": 1,
    "min_entries_to_merge_wait_minutes": 5,
}


def validate_live_readback(
    fetch: Callable[[str], object], ruleset_path: Path = DEFAULT_RULESET
) -> list[str]:
    """Compare live GitHub ruleset and branch protection with the checked-in contract.

    ``fetch`` maps a ``repos/{owner}/{repo}``-relative API path to decoded JSON; it is
    injected so the comparison is testable offline (``--live-readback`` wires ``gh api``).
    """
    errors: list[str] = []
    local = json.loads(ruleset_path.read_text(encoding="utf-8"))
    summaries = fetch("rulesets")
    matches = [
        item
        for item in summaries
        if isinstance(item, dict) and item.get("name") == local.get("name")
    ]
    if len(matches) != 1:
        return [f"live repository must have exactly one ruleset named {local.get('name')!r}"]
    live = fetch(f"rulesets/{matches[0]['id']}")
    if not isinstance(live, dict):
        return ["live ruleset read-back is not an object"]
    for key in ("name", "target", "enforcement", "conditions"):
        if live.get(key) != local.get(key):
            errors.append(f"live ruleset {key} {live.get(key)!r} differs from checked-in file")
    if live.get("rules") != local.get("rules"):
        errors.append("live ruleset rules differ from .github/merge-queue-ruleset.json")
    protection = fetch("branches/main/protection")
    contexts = (
        (protection.get("required_status_checks") or {}).get("contexts")
        if isinstance(protection, dict)
        else None
    )
    if contexts != [AGGREGATE_STATUS_NAME]:
        errors.append(
            f"live branch protection must require only {AGGREGATE_STATUS_NAME!r}, found {contexts}"
        )
    return errors


def _gh_api_fetch(repo: str) -> Callable[[str], object]:
    def fetch(path: str) -> object:
        result = subprocess.run(
            ["gh", "api", f"repos/{repo}/{path}"], capture_output=True, text=True, check=True
        )
        return json.loads(result.stdout)

    return fetch


def _code_outside_literals(command: str) -> str:
    """Shell code with quoted literals and comments removed.

    Single-quoted text is literal; double-quoted text is literal except for ``$(...)``
    command substitutions, whose pipes are real (``x="$(a | b)"`` pipes ``a`` into ``b``).
    """
    out: list[str] = []
    i, n = 0, len(command)
    while i < n:
        char = command[i]
        if char == "\\":
            i += 2
        elif char == "'":
            end = command.find("'", i + 1)
            i = n if end < 0 else end + 1
        elif char == '"':
            i += 1
            while i < n and command[i] != '"':
                if command[i] == "\\":
                    i += 2
                elif command.startswith("$(", i):
                    depth, j = 1, i + 2
                    while j < n and depth:
                        depth += (command[j] == "(") - (command[j] == ")")
                        j += 1
                    out.append(" " + command[i + 2 : j - 1] + " ")
                    i = j
                else:
                    i += 1
            i += 1
        elif char == "#" and (i == 0 or command[i - 1].isspace()):
            break
        else:
            out.append(char)
            i += 1
    return "".join(out)


_HEREDOC = re.compile(r"<<-?\s*(['\"]?)([A-Za-z_]\w*)\1")
_PIPE = re.compile(r"(?<!\|)\|(?!\|)")
_PIPEFAIL_ON = re.compile(r"set\s+(?:-[A-Za-z]+\s+)*-[A-Za-z]*o\s+pipefail\b")
_PIPEFAIL_OFF = re.compile(r"set\s+(?:-[A-Za-z]+\s+)*\+[A-Za-z]*o\s+pipefail\b")


def _heredoc_delimiter(command: str) -> Optional[str]:
    """The terminator of a heredoc this command opens, if any.

    Only a ``<<`` in plain shell code opens one: not inside quotes (``echo "use <<EOF"``,
    ``python -c 'print(1<<n)'``), not a ``<<<`` here-string, and not inside an arithmetic
    context (``$((x << n))``, ``((x << n))``).
    """
    i, n = 0, len(command)
    while i < n:
        char = command[i]
        if char == "\\":
            i += 2
        elif char in "'\"":
            j = i + 1
            while j < n and command[j] != char:
                j += 2 if char == '"' and command[j] == "\\" else 1
            i = j + 1
        elif char == "#" and (i == 0 or command[i - 1].isspace()):
            return None
        elif command.startswith("$((", i) or (
            command.startswith("((", i) and (i == 0 or command[i - 1] in " \t;&|(")
        ):
            depth, j = 0, i + (command[i] == "$")
            while j < n:
                depth += (command[j] == "(") - (command[j] == ")")
                j += 1
                if depth == 0:
                    break
            i = j
        elif command.startswith("<<", i) and not command.startswith("<<<", i):
            if i > 0 and command[i - 1] == "<":
                i += 2
                continue
            match = _HEREDOC.match(command, i)
            if match is not None:
                return match.group(2)
            i += 2
        else:
            i += 1
    return None


def _step_run_commands(step: str) -> tuple[list[str], bool]:
    """Logical shell commands of one step's ``run`` plus whether they could be analyzed.

    Handles the named form (``run`` at indent 8) and the unnamed ``- run:`` form (indent 6),
    literal blocks (``|``, ``|-``, ``|+``, indentation indicators), and joins
    backslash-continued lines. A folded scalar (``>``/``>-``) is returned unanalyzable
    because folding rewrites line structure.
    """
    lines = step.splitlines()
    for index, line in enumerate(lines):
        match = re.fullmatch(r"(?:        |      - )run:\s*(.*?)\s*", line)
        if match is None:
            continue
        value = match.group(1)
        block = re.fullmatch(r"([|>])[+-]?\d*[+-]?", value)
        if block is None:
            # A quoted YAML scalar is parsed (escapes, folding) before the shell sees it,
            # so fail closed rather than guess what the shell receives.
            if value[:1] in ("'", '"'):
                return [value], False
            return ([value] if value and not value.startswith("#") else []), True
        body: list[str] = []
        for following in lines[index + 1 :]:
            if following.strip() and len(following) - len(following.lstrip()) <= 8:
                break
            body.append(following.strip())
        if block.group(1) == ">":
            return body, False
        logical: list[str] = []
        pending = ""
        for command in body:
            if not command or command.startswith("#"):
                continue
            if command.endswith("\\"):
                pending += command[:-1] + " "
                continue
            logical.append(pending + command)
            pending = ""
        if pending:
            logical.append(pending)
        return logical, True
    return [], True


def _pipe_lines(commands: list[str]) -> list[str]:
    """Commands that contain a shell pipe (outside quotes, heredoc bodies, and ``||``)."""
    piped: list[str] = []
    heredoc_end: Optional[str] = None
    for command in commands:
        if heredoc_end is not None:
            if command.strip() == heredoc_end:
                heredoc_end = None
            continue
        if _PIPE.search(_code_outside_literals(command)):
            piped.append(command)
        heredoc_end = _heredoc_delimiter(command)
    return piped


def _default_shell(text: str, job: str) -> Optional[str]:
    """The shell inherited from ``defaults.run.shell`` (job first, then workflow)."""
    for source, indent in ((job, "    "), (text, "")):
        match = re.search(
            rf"^{indent}defaults:\n{indent}  run:\n(?:{indent}    [^\n]*\n)*?{indent}    shell:[ \t]*([^\n]*)",
            source,
            re.M,
        )
        if match is not None:
            # Whole value (comment stripped): `bash -e {0}` is not `bash`.
            return re.sub(r"\s+#.*$", "", match.group(1)).strip().strip("'\"")
    return None


def _require_pipefail_for_piped_steps(errors: list[str], text: str, label: str) -> None:
    """A piped ``run`` step must fail when its first command fails (#1008).

    GitHub's default ``bash -e`` has no ``pipefail``, so ``bench.py | tee report.md`` would
    report tee's success and mask a crashing benchmark. The effective shell must be ``bash``
    (GitHub runs it as ``bash -eo pipefail``) or the step must enable ``set -o pipefail`` as
    a statement before the pipe; ``set +o pipefail`` turns it off again. Folded ``run: >``
    scalars containing a pipe cannot be analyzed and fail closed.
    """
    for job_name, job in _job_blocks(text).items():
        for step in _step_sequence_blocks(job):
            commands, analyzable = _step_run_commands(step)
            name = step.splitlines()[0].strip()
            if not analyzable:
                if any("|" in command for command in commands):
                    errors.append(
                        f"{label} job {job_name!r} step {name!r} pipes inside a folded or quoted "
                        "`run` scalar the pipefail check cannot analyze; use a literal "
                        "`run: |` block"
                    )
                continue
            shell_values, shell_unsafe = _step_direct_key_values(step, "shell")
            shell = (
                None
                if shell_unsafe
                else (shell_values[0] if shell_values else _default_shell(text, job))
            )
            enabled = shell == "bash"
            heredoc_end: Optional[str] = None
            for command in commands:
                if heredoc_end is not None:
                    if command.strip() == heredoc_end:
                        heredoc_end = None
                    continue
                stripped = command.strip()
                if _PIPEFAIL_ON.match(stripped):
                    enabled = True
                elif _PIPEFAIL_OFF.match(stripped):
                    enabled = False
                if _pipe_lines([command]) and not enabled:
                    errors.append(
                        f"{label} job {job_name!r} step {name!r} pipes a command without pipefail; "
                        f"add `shell: bash` or `set -o pipefail` before it ({stripped!r})"
                    )
                    break
                heredoc_end = _heredoc_delimiter(command)
            if heredoc_end is not None:
                errors.append(
                    f"{label} job {job_name!r} step {name!r} ends inside a heredoc "
                    f"(missing terminator {heredoc_end!r}); the pipefail check cannot analyze it"
                )


def validate_release_workflow(path: Path = DEFAULT_RELEASE_WORKFLOW) -> list[str]:
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        return [f"cannot read release workflow {path}: {exc}"]

    jobs = _job_blocks(text)
    errors: list[str] = []
    if DEFAULT_RELEASE_WORKFLOW.name != "publish.yaml":
        errors.append(
            "release workflow filename must be publish.yaml to match the PyPI "
            "trusted publisher for project xyg (CurateLabs/xyg#13)"
        )
    stale_release = ROOT / ".github" / "workflows" / "release.yml"
    if stale_release.exists():
        errors.append(
            "stale .github/workflows/release.yml is present; PyPI trusted "
            "publishing is bound to publish.yaml and a second workflow would drift"
        )
    _require_unique_workflow_structure(errors, text, "release", REQUIRED_RELEASE_JOBS)
    _require_pipefail_for_piped_steps(errors, text, "release")
    _require_trigger_with_direct_option(
        errors,
        text,
        "release",
        "push",
        "tags",
        '["xyg-v*"]',
    )
    if _workflow_trigger_block(text, "workflow_dispatch") is None:
        errors.append("release workflow missing workflow_dispatch trigger")
    _require_unshallow_checkouts(errors, text, "release")
    missing_jobs = sorted(REQUIRED_RELEASE_JOBS - set(jobs))
    if missing_jobs:
        errors.append(f"release workflow missing required jobs: {missing_jobs}")

    _require_job_contains(
        errors,
        jobs,
        "wheels",
        "release",
        "cross-platform wheel matrix (glibc+musl, macOS, Windows), verification, and upload",
        "dtolnay/rust-toolchain@",
        "astral-sh/setup-uv@",
        "actions/setup-node@",
        'node-version: "22"',
        "npm ci",
        "cargo-zigbuild",
        "uv build --wheel",
        "XYG_REQUIRE_CARGO",
        "XYG_WHEEL_PLATFORM",
        "musllinux_1_2_x86_64",
        "win_arm64",
        "scripts/verify_wheel.py",
        "--expect-native",
        "Install-size budget (<= 15 MB)",
        "import importlib.metadata as m, xyg",
        "assert xyg.__version__ == m.version('xyg')",
        "assert k.BACKEND=='native'",
        "scripts/plain_python_smoke.py",
        "actions/upload-artifact@",
        "dist/*.whl",
    )
    wheels_job = jobs.get("wheels", "")
    plain_smoke_name = "Prove plain Python wheel needs no optional host framework"
    plain_smoke_steps = []
    for step in _step_sequence_blocks(wheels_job):
        names, names_unsafe = _step_direct_key_values(step, "name")
        if not names_unsafe and names == [plain_smoke_name]:
            plain_smoke_steps.append(step)
    if len(plain_smoke_steps) != 1:
        errors.append(
            "release wheels job must contain exactly one active named plain-Python wheel smoke step"
        )
    else:
        plain_smoke = plain_smoke_steps[0]
        conditions, conditions_unsafe = _step_direct_key_values(plain_smoke, "if")
        if conditions_unsafe or conditions != ["matrix.native"]:
            errors.append(
                "plain-Python wheel smoke step must use exact if: matrix.native condition"
            )
        expected_commands = [
            "uv venv plain-smoke",
            "uv pip install -p plain-smoke dist/*.whl",
            'cp scripts/plain_python_smoke.py "$RUNNER_TEMP/plain-python-smoke.py"',
            '(cd "$RUNNER_TEMP" && "$GITHUB_WORKSPACE/plain-smoke/bin/python" -I plain-python-smoke.py) \\',
            '|| (cd "$RUNNER_TEMP" && "$GITHUB_WORKSPACE/plain-smoke/Scripts/python.exe" -I plain-python-smoke.py)',
        ]
        if _step_run_lines(plain_smoke) != expected_commands:
            errors.append(
                "plain-Python wheel smoke step must run the exact isolated installed-wheel commands"
            )
    if "continue-on-error:" in wheels_job:
        errors.append(
            "release wheels job must block publishing when any native wheel build or "
            "verification fails"
        )
    _require_job_contains(
        errors,
        jobs,
        "wasm",
        "release",
        "runtime-verified, PyPI-published PyEmscripten WASM wheel",
        "permissions:",
        "contents: read",
        "toolchain: 1.96.0",
        "wasm32-unknown-emscripten",
        'RUSTFLAGS="-C panic=abort"',
        "pypa/cibuildwheel@294735312765b09d24a2fbec22660ce817587d55",
        "CIBW_PLATFORM: pyodide",
        "CIBW_BUILD: cp314-pyodide_wasm32",
        'CIBW_PYODIDE_VERSION: "314.0.0"',
        "CIBW_BEFORE_BUILD_PYODIDE",
        "CIBW_ENVIRONMENT_PYODIDE",
        "XYG_REQUIRE_WASM=1",
        "pyemscripten_2026_0_wasm32",
        "pyodide@314.0.0",
        "scripts/pyodide_load_smoke.py",
        "scripts/verify_wheel.py",
        "--expect-native",
        "wheelhouse/*.whl",
        "name: dist-pyemscripten",
    )
    _require_wasm_asset_contract(errors, jobs)
    wasm_job = jobs.get("wasm", "")
    if "continue-on-error:" in wasm_job:
        errors.append("release wasm job must block publishing when the Pyodide runtime probe fails")
    _require_job_contains(
        errors,
        jobs,
        "browser-package",
        "release",
        "exact-version host-neutral browser package staging (#53)",
        "toolchain: 1.96.0",
        "wasm32-unknown-unknown",
        'node-version: "24"',
        "node js/build.mjs",
        "needs: wasm-assets",
        "scripts/stage_browser_package.py",
        "--dist packages/xy-client/dist",
        "npm pack ./staged/xyg-browser",
        "npm publish ./packed/*.tgz --dry-run --tag next --provenance=false",
        'XYG_BROWSER_DIST="$PWD/unpacked-browser/package" node scripts/wasm_foundation_smoke.mjs',
        "name: browser-package",
    )
    _require_job_contains(
        errors,
        jobs,
        "sdist",
        "release",
        "sdist build, content verification, Rust-backed install smoke, and upload",
        "astral-sh/setup-uv@",
        "dtolnay/rust-toolchain@",
        "actions/setup-node@",
        'node-version: "22"',
        "npm ci",
        "uv build --sdist",
        "scripts/verify_sdist.py",
        "actions/upload-artifact@",
        "dist/*.tar.gz",
    )
    release_sdist = jobs.get("sdist", "")
    _require_step_contains(
        errors,
        release_sdist,
        "Build and load native core from sdist",
        "Rust-backed release sdist install contract",
        "XYG_REQUIRE_CARGO",
        "uv pip install --no-cache",
        "import xyg\n",
        "import xyg.kernels as kernels",
        'kernels.BACKEND == "native"',
    )
    _require_step_contains(
        errors,
        release_sdist,
        "Verify coreless sdist imports xyg",
        "coreless release sdist import contract",
        "XYG_SKIP_CARGO",
        "uv pip install --no-cache",
        "import xyg\n",
        "assert xyg.__version__ == version",
        "native Rust core",
    )
    _require_job_contains(
        errors,
        jobs,
        "publish",
        "release",
        "trusted PyPI publishing from downloaded artifacts, gated by a dry-run switch, "
        "a tag/version/CHANGELOG agreement gate, and the fork publish guards (#13)",
        "needs: [wheels, sdist, wasm, browser-package, node-native-packages, node-facade, node-clean-install, node-unsupported-windows-arm64, release-cohort-linux-x64]",
        "environment: pypi",
        "contents: read",
        "id-token: write",
        "scripts/check_release_version.py",
        "actions/download-artifact@",
        "pattern: dist-*",
        "merge-multiple: true",
        "dry_run",
        "Fork publish guard (refuse upstream's PyPI package name)",
        "Refusing to publish distribution 'xy'",
        "pypa/gh-action-pypi-publish@",
        "packages-dir: dist/",
        "skip-existing: true",
        'scripts/publish_node_packages.py npm-dist --tag "$GITHUB_REF_NAME" --check',
        "Verify complete npm cohort before PyPI",
        "path: npm-dist/browser",
        "name: browser-package",
    )
    npm_preflight = _named_step_blocks(jobs.get("publish", "")).get(
        "Verify complete npm cohort before PyPI", ""
    )
    preflight_gate, preflight_unsafe = _step_direct_key_values(npm_preflight, "if")
    if (
        preflight_unsafe
        or preflight_gate != ["startsWith(github.ref, 'refs/tags/xyg-v')"]
        or _step_run_lines(npm_preflight)
        != ['python3 scripts/publish_node_packages.py npm-dist --tag "$GITHUB_REF_NAME" --check']
    ):
        errors.append(
            "release PyPI must validate the complete tagged seven-package npm cohort before upload"
        )
    _require_job_contains(
        errors,
        jobs,
        "node-native-packages",
        "release",
        "exact-wheel Node native package staging and dry publication (#52)",
        "needs: [wheels]",
        "dist-${{ matrix.wheel }}",
        "scripts/stage_node_packages.py",
        '--platform "${{ matrix.platform }}"',
        "--wheel wheel/*.whl",
        "npm pack",
        "npm publish ./packed/*.tgz --dry-run --tag next --provenance=false",
        "node-platform-${{ matrix.platform }}",
    )
    _require_job_contains(
        errors,
        jobs,
        "node-facade",
        "release",
        "offline-client Node facade staging and dry publication (#52)",
        "node js/build.mjs",
        "scripts/stage_node_packages.py",
        "--facade",
        "--client packages/xy-client/dist/standalone.js",
        "client/standalone.js",
        "npm pack",
        "node-facade",
    )
    _require_job_contains(
        errors,
        jobs,
        "node-clean-install",
        "release",
        "native supported-platform clean-install/load/export conformance (#52)",
        "needs: [node-native-packages, node-facade]",
        "darwin-arm64",
        "groundbox-macos-6vcpu",
        "darwin-x64",
        "linux-arm64",
        "groundbox-4vcpu-ubuntu-2404-arm",
        "linux-x64",
        "groundbox-4vcpu-ubuntu-2404",
        "win32-x64",
        "groundbox-windows-4vcpu",
        "node-platform-${{ matrix.platform }}",
        "npm install --no-audit --no-fund",
        "Expected optional dependency @curatelabs/xyg-node-",
        "scripts/node_release_smoke.mjs",
        "XYG_EXPECTED_ABI",
    )
    _require_job_contains(
        errors,
        jobs,
        "node-unsupported-windows-arm64",
        "release",
        "Windows-host simulated-arm64 unsupported-platform conformance (#52)",
        "needs: [node-facade]",
        "runs-on: groundbox-windows-4vcpu",
        'resolveNativeLibrary({ platform: "win32", arch: "arm64", env: {}, requireFn })',
        "optional package resolution must not run",
        "XYG Node does not support Windows arm64",
        "Remediation:",
    )
    _require_job_contains(
        errors,
        jobs,
        "release-cohort-linux-x64",
        "release",
        "exact Python, Node, browser, and clean-consumer release cohort (#54)",
        "needs: [wheels, browser-package, node-native-packages, node-facade, node-clean-install]",
        "dist-manylinux_2_17_x86_64",
        "node-platform-linux-x64",
        "scripts/verify_release_cohort.py",
        "if: startsWith(github.ref, 'refs/tags/xyg-v')",
        '--commit "$GITHUB_SHA"',
        "python3 -m venv",
        "npm install --no-audit --no-fund",
        "@curatelabs/xyg/xyg-wasm.wasm",
        "release-conformance-linux-x64",
        "retention-days: 30",
    )
    _require_job_contains(
        errors,
        jobs,
        "publish-npm",
        "release",
        "complete guarded npm trusted-publishing set (#52)",
        "needs: [node-native-packages, node-facade, browser-package, publish]",
        "runs-on: ubuntu-latest",
        "environment: npm",
        "id-token: write",
        "actions/checkout@",
        "npm@^11.5.1",
        "pattern: node-*",
        "python3 scripts/publish_node_packages.py node-dist --check",
        "name: browser-package",
        "XYG_ALLOW_NPM_PUBLISH",
        "XYG_ALLOW_PYPI_PUBLISH",
        "refs/tags/xyg-v",
        'scripts/publish_node_packages.py node-dist --tag "$GITHUB_REF_NAME"',
    )
    npm_publish = _named_step_blocks(jobs.get("publish-npm", "")).get(
        "Publish native and browser packages before the facade (OIDC)", ""
    )
    npm_gate, npm_gate_unsafe = _step_direct_key_values(npm_publish, "if")
    if npm_gate_unsafe or npm_gate != [GITHUB_RELEASE_GATE]:
        errors.append(
            "release npm upload must use both registry opt-ins, the XYG tag, and the non-dry-run gate"
        )
    if not _has_safe_release_dry_run_input(text):
        errors.append(
            "release workflow missing a unique boolean workflow_dispatch dry-run input "
            "defaulting to true, so a manual run never accidentally publishes"
        )
    publish = jobs.get("publish", "")
    _require_step_contains(
        errors,
        publish,
        "Real publish must run from an XYG release tag",
        "real-publish tag guard",
        REAL_PUBLISH_STEP_GATE,
        "refs/tags/xyg-v*) ;;",
        "exit 1",
    )
    _require_step_contains(
        errors,
        publish,
        "Release version gate (tag == CHANGELOG)",
        "real-publish changelog gate",
        REAL_PUBLISH_STEP_GATE,
        "scripts/check_release_version.py",
    )
    repo_guard_values, repo_guard_unsafe = _direct_yaml_key_values(publish, "if", indent=4)
    if repo_guard_unsafe or repo_guard_values != [PUBLISH_REPOSITORY_GUARD]:
        errors.append(
            "release publish job must carry the fork repository guard "
            f"(`if: {PUBLISH_REPOSITORY_GUARD}`) as its only job-level condition — "
            "this fork publishes PyPI project `xyg` from CurateLabs/xyg only, so no "
            "other repository slug may reach the PyPI upload (#13)"
        )
    if "password:" in publish or "api-token" in publish:
        errors.append("release publish job should use trusted publishing, not a PyPI token")
    if "pypa/gh-action-pypi-publish@" in publish and not _step_carries_publish_gate(
        publish, "pypa/gh-action-pypi-publish@"
    ):
        errors.append(
            "release publish job's PyPI upload step is not gated by the dry-run "
            f"predicate on the step itself (`{PYPI_PUBLISH_GATE}`) — a missing or "
            "unrelated condition (e.g. `if: always()`) would let a manual "
            "dispatch publish unintentionally"
        )
    github_release = jobs.get("github-release", "")
    _require_job_contains(
        errors,
        jobs,
        "github-release",
        "post-PyPI/npm GitHub Release with browser artifacts",
        "needs: [publish, publish-npm]",
        "contents: write",
        "actions/download-artifact@",
        "pattern: dist-pyemscripten",
        "pattern: browser-package",
        "merge-multiple: true",
        "gh release create",
        "release-dist/*.whl release-dist/*.tgz",
        "--verify-tag",
        "--generate-notes",
        'parse_tag(os.environ["GITHUB_REF_NAME"]).stage',
        'if [ "$prerelease" = "true" ]; then',
        "release_args=(--prerelease --latest=false)",
        '"${release_args[@]}"',
    )
    if github_release.count("merge-multiple: true") < 2:
        errors.append(
            "release GitHub Release must flatten both the PyEmscripten wheel and browser "
            "package downloads with merge-multiple"
        )
    release_gate_values, release_gate_unsafe = _direct_yaml_key_values(
        github_release, "if", indent=4
    )
    if release_gate_unsafe or release_gate_values != [GITHUB_RELEASE_GATE]:
        errors.append(
            "release GitHub Release job must use both registry opt-ins, the XYG tag, "
            f"and the non-dry-run gate (`if: {GITHUB_RELEASE_GATE}`)"
        )
    return errors


def validate_workflow_hosting_policy(
    workflows_dir: Path = DEFAULT_WORKFLOWS_DIR,
) -> list[str]:
    """Keep workflows on pinned groundbox runners and browser installs off apt mirrors."""
    errors: list[str] = []
    for path in sorted((*workflows_dir.glob("*.yml"), *workflows_dir.glob("*.yaml"))):
        try:
            text = path.read_text(encoding="utf-8")
        except OSError as exc:
            errors.append(f"cannot read workflow {path}: {exc}")
            continue
        normalized_shell = re.sub(r"\\\s*\n\s*", " ", text)
        if re.search(
            r"playwright\s+install(?:\s+[^\n]*?)?\s+--with-deps(?:\s|$)",
            normalized_shell,
        ):
            errors.append(
                f"{path} Playwright install must not use --with-deps; "
                "install bounded browser-specific runtime dependencies separately"
            )
        if sum(line == "jobs:" for line in _yaml_code_lines(text)) != 1:
            errors.append(f"{path} must define one canonical block-style top-level jobs mapping")
            continue
        jobs_block = _unique_mapping_block(text, "jobs", indent=0)
        if jobs_block is None:
            errors.append(f"{path} must define one canonical block-style top-level jobs mapping")
            continue
        job_mappings = [
            parsed
            for line in _yaml_code_lines(jobs_block)
            if (parsed := _direct_yaml_mapping(line)) is not None and parsed[0] == 2
        ]
        job_keys = [entry for entry in _yaml_mapping_keys(jobs_block) if entry[0] == 2]
        if (
            not job_mappings
            or len(job_keys) != len(job_mappings)
            or any(unsafe or job_name is None for _indent, job_name, unsafe in job_keys)
            or any(
                unsafe or job_name is None or value.strip()
                for _indent, job_name, unsafe, value in job_mappings
            )
        ):
            errors.append(f"{path} every job must use a canonical block-style mapping")
            continue
        job_blocks = _job_blocks(text)
        if len(job_blocks) != len(job_mappings):
            errors.append(f"{path} every job must be structurally visible to runner validation")
            continue
        for job_name, block in job_blocks.items():
            runner_values, runner_unsafe = _direct_yaml_key_values(block, "runs-on", indent=4)
            if runner_unsafe or len(runner_values) != 1:
                errors.append(f"{path} job {job_name} must declare one direct runs-on value")
                continue
            runner = runner_values[0]
            codspeed_hosted = (
                path.name == "codspeed.yml"
                and job_name == "benchmarks"
                and runner == CODSPEED_HOSTED_RUNNER
            )
            # npm trusted publishing only accepts GitHub-hosted runners. Keep
            # this exception pinned to the OIDC-only release job; build/test
            # work remains on the approved groundbox fleet (#52).
            npm_trusted_hosted = (
                path.name == "publish.yaml"
                and job_name == "publish-npm"
                and _is_structural_npm_trusted_job(block, runner)
            )
            if (
                runner != "${{ matrix.os }}"
                and runner not in ALLOWED_RUNNERS
                and not codspeed_hosted
                and not npm_trusted_hosted
            ):
                errors.append(
                    f"{path} job {job_name} must use an approved groundbox runner or the "
                    f"dedicated CodSpeed hosted runner, got {runner}"
                )
            if runner != "${{ matrix.os }}":
                continue
            matrix_runners, dynamic_axis = _matrix_os_values(block)
            if dynamic_axis:
                errors.append(
                    f"{path} job {job_name} matrix.os must be a static list, not an expression"
                )
            if not matrix_runners and not dynamic_axis:
                errors.append(
                    f"{path} job {job_name} uses matrix.os without statically "
                    "enumerated runner values"
                )
            for runner in matrix_runners:
                if runner not in ALLOWED_RUNNERS:
                    errors.append(
                        f"{path} job {job_name} matrix runner must use an approved "
                        f"groundbox label, got {runner}"
                    )
        publish_npm_block = job_blocks.get("publish-npm", "")
        publish_npm_runners, publish_npm_runner_unsafe = _direct_yaml_key_values(
            publish_npm_block, "runs-on", indent=4
        )
        trusted_npm_alias = (
            path.name == "publish.yaml"
            and not publish_npm_runner_unsafe
            and publish_npm_runners == ["ubuntu-latest"]
            and _is_structural_npm_trusted_job(publish_npm_block, publish_npm_runners[0])
            and sum(line.strip() == "runs-on: ubuntu-latest" for line in _yaml_code_lines(text))
            == 1
        )
        for lineno, line in enumerate(text.splitlines(), start=1):
            code = line.split("#", 1)[0]
            if re.search(
                r"(?:^|[\s,{\[\"'])"
                r"(?:ubuntu-latest|ubuntu-slim|ubuntu-\d+\.\d+(?:-arm)?|windows-latest"
                r"|windows-\d+(?:-[a-z0-9]+)*|macos-latest|macos-\d+(?:-[a-z]+)?)"
                r"(?=$|[\s,}\]\"'])",
                code,
            ):
                if trusted_npm_alias and code.strip() == "runs-on: ubuntu-latest":
                    continue
                errors.append(
                    f"{path}:{lineno} workflow contains a GitHub-hosted runner alias; "
                    "use an explicit groundbox label"
                )
    return errors


def validate_all(
    release_path: Path = DEFAULT_RELEASE_WORKFLOW, ruleset_path: Path = DEFAULT_RULESET
) -> list[str]:
    return [
        *validate_workflow_hosting_policy(),
        *validate_merge_queue_ruleset(ruleset_path),
        *validate_release_workflow(release_path),
    ]


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--release-workflow", type=Path, default=DEFAULT_RELEASE_WORKFLOW)
    parser.add_argument("--ruleset", type=Path, default=DEFAULT_RULESET)
    parser.add_argument(
        "--live-readback",
        metavar="OWNER/REPO",
        help="also compare the live ruleset and branch protection (read-only `gh api`) "
        "with the checked-in contract",
    )
    args = parser.parse_args(argv)

    errors = validate_all(args.release_workflow, args.ruleset)
    if args.live_readback:
        try:
            errors += validate_live_readback(_gh_api_fetch(args.live_readback), args.ruleset)
        except (OSError, subprocess.CalledProcessError, ValueError) as exc:
            errors.append(f"live read-back of {args.live_readback} failed: {exc}")

    if errors:
        print("Workflow verification failed:", file=sys.stderr)
        for error in errors:
            print(f"- {error}", file=sys.stderr)
        return 1
    print(f"Workflow verification OK: {args.release_workflow}, {args.ruleset}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
