"""Shared stdlib-only dependency checks for XYG release artifacts."""

from __future__ import annotations

import re
from email.message import Message

BASE_DEPENDENCY_FLOORS = (("anywidget", "0.9"), ("numpy", "1.24"))
# The one optional extra: `xyg[mcp]`, the local stdio MCP server (#1125,
# spec/design/mcp-server.md). Each extra may name only its own packages, each
# with exactly its declared version range (no bracketed extras, no other
# markers), and only under its own `extra == "..."` marker.
OPTIONAL_EXTRAS = {"mcp": {"mcp": frozenset({">=2.3", "<3"})}}
_EXTRA_REQUIREMENT = re.compile(
    r"""^\s*(?P<name>[A-Za-z0-9_.-]+)\s*(?P<spec>[<>=!~][^;\[]*?)\s*;"""
    r"""\s*extra\s*==\s*(['"])(?P<extra>[a-z0-9-]+)\3\s*$"""
)


def _dependency_name(requirement: str) -> str:
    requirement = requirement.split(";", 1)[0].strip()
    match = re.match(r"([A-Za-z0-9_.-]+)", requirement)
    return "" if match is None else match.group(1).replace("_", "-").lower()


def _optional_extra_requirement(requirement: str) -> bool:
    """True only for `<pkg><declared range>; extra == "<name>"` of an allowed extra."""
    match = _EXTRA_REQUIREMENT.match(requirement)
    if match is None:
        return False
    allowed = OPTIONAL_EXTRAS.get(match.group("extra"), {})
    expected = allowed.get(match.group("name").replace("_", "-").lower())
    specifiers = frozenset(part.replace(" ", "") for part in match.group("spec").split(","))
    return expected is not None and specifiers == expected


def _is_valid_base_requirement(requirement: str, package: str, minimum: str) -> bool:
    """Require the exact stable numeric floor, without markers or conflicts."""
    match = re.fullmatch(
        rf"\s*{re.escape(package)}\s*"
        rf">=\s*(?P<version>[0-9]+(?:\.[0-9]+)*)\s*",
        requirement,
        flags=re.IGNORECASE,
    )
    if match is None:
        return False
    version = tuple(int(part) for part in match.group("version").split("."))
    floor = tuple(int(part) for part in minimum.split("."))
    width = max(len(version), len(floor))
    return version + (0,) * (width - len(version)) == floor + (0,) * (width - len(floor))


def dependency_metadata_errors(metadata: Message) -> list[str]:
    """Return violations of XYG's framework-free dependency metadata policy."""
    requirements = metadata.get_all("Requires-Dist") or []
    errors: list[str] = []

    for package, minimum in BASE_DEPENDENCY_FLOORS:
        package_requirements = [
            requirement for requirement in requirements if _dependency_name(requirement) == package
        ]
        if len(package_requirements) != 1 or not _is_valid_base_requirement(
            package_requirements[0], package, minimum
        ):
            errors.append(
                f"Requires-Dist: {package}>={minimum} "
                "(exactly one requirement, with no conflicts; exact stable lower bound required)"
            )

    base_floors = dict(BASE_DEPENDENCY_FLOORS)
    unexpected_requirements = []
    for requirement in requirements:
        name = _dependency_name(requirement)
        base_minimum = base_floors.get(name)
        if base_minimum is not None and _is_valid_base_requirement(requirement, name, base_minimum):
            continue
        if _optional_extra_requirement(requirement):
            continue
        unexpected_requirements.append(requirement)
    if unexpected_requirements:
        errors.append(f"only XYG base dependencies in Requires-Dist ({unexpected_requirements})")

    provided_extras = {extra.strip().lower() for extra in metadata.get_all("Provides-Extra") or []}
    unknown_extras = provided_extras - OPTIONAL_EXTRAS.keys()
    if unknown_extras:
        errors.append(
            f"no Provides-Extra entries allowed except {sorted(OPTIONAL_EXTRAS)} "
            f"(got {sorted(unknown_extras)})"
        )
    return errors
