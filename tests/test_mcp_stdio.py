"""`xyg mcp` over real stdio: launch, initialize, list, call, read (#1125)."""

from __future__ import annotations

import asyncio
import base64
import os
import sys
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("mcp.server.apps")

from mcp import Client, StdioServerParameters  # noqa: E402
from mcp.client import advertise  # noqa: E402
from mcp.server.apps import APP_MIME_TYPE, EXTENSION_ID  # noqa: E402

import xyg  # noqa: E402
from xyg.mcp._view import VIEW_META_KEY, VIEW_URI  # noqa: E402


def test_stdio_round_trip(tmp_path: Path) -> None:
    root = tmp_path / "data"
    root.mkdir()
    (root / "series.csv").write_text(
        "t,value\n" + "".join(f"{i},{(i * 7) % 13}\n" for i in range(200)), encoding="utf-8"
    )
    # The SDK passes only a small default environment to the subprocess; give
    # it this interpreter's environment and the source tree explicitly so the
    # server imports the same `xyg` (and native core) under test.
    source = str(Path(xyg.__file__).resolve().parents[1])
    env = {
        **os.environ,
        "PYTHONPATH": os.pathsep.join(p for p in (source, os.environ.get("PYTHONPATH", "")) if p),
    }
    params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "xyg._cli", "mcp", "--root", str(root), "--output-dir", str(tmp_path / "out")],
        env=env,
        cwd=str(tmp_path),
    )

    async def go() -> dict[str, Any]:
        # The handshake-era initialize exchange desktop hosts use today.
        async with Client(
            params,
            mode="legacy",
            extensions=[advertise(EXTENSION_ID, {"mimeTypes": [APP_MIME_TYPE]})],
            read_timeout_seconds=120,
        ) as client:
            tools = await client.list_tools()
            result = await client.call_tool(
                "chart_file", {"path": "series.csv", "kind": "line", "x": "t", "y": "value"}
            )
            view = await client.read_resource(VIEW_URI)
            return {"tools": tools, "result": result, "view": view}

    out = asyncio.run(go())
    assert {tool.name for tool in out["tools"].tools} >= {"chart_file", "chart_spec"}
    result = out["result"]
    assert not result.is_error, result.content
    record = result.meta[VIEW_META_KEY]
    assert (
        sum(len(base64.b64decode(c)) for c in record["chunks"])
        == record["byteLength"]
        == 200 * 2 * 4
    )
    assert Path(result.structured_content["html_path"]).is_file()
    assert any(block.type == "image" for block in result.content)
    content = out["view"].contents[0]
    assert content.mime_type == APP_MIME_TYPE
    assert "ui/notifications/tool-result" in content.text
