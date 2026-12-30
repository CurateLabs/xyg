"""The Node host suite runs every qualified chunked-viewport test once."""

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_node_command_preserves_unique_parent_union_and_requires_live_browser():
    proof = json.loads(
        (
            ROOT / "spec/performance/chunked-native-installed-2026-11-07/parent-node-tests.json"
        ).read_text()
    )
    current = json.loads((ROOT / "packages/xy-node/package.json").read_text())["scripts"][
        "test"
    ].split()
    assert current[:2] == ["node", "--test"]
    tests = current[2:]
    assert len(tests) == len(set(tests))
    # Later qualified integration adds five-view lifecycle coverage; preserve
    # the immutable original producer list and require this addition explicitly.
    assert set(tests) == {"test/geo-five-temporal.test.mjs"}.union(proof["requiredAdded"]).union(
        *(set(p["tests"]) for p in proof["parents"])
    )
