"""Local stdio MCP server: interactive XYG charts in desktop chat apps (#1125).

``xyg mcp --root DIR`` (or ``uvx --from "xyg[mcp]" xyg mcp --root DIR``)
serves chart tools to Claude Desktop, ChatGPT Desktop, and other MCP Apps
hosts. Files in the allowed folders are read and compiled on the user's
machine and XYG hosts nothing; tool results go to the chat app, which may send
them to its model provider. Needs the optional
``mcp`` extra (``pip install "xyg[mcp]"``). Design and protocol contract:
spec/design/mcp-server.md.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from ._config import ServerConfig

if TYPE_CHECKING:
    from mcp.server import MCPServer

__all__ = ["ServerConfig", "create_server", "require_sdk", "run_stdio"]

_INSTALL_HINT = 'the MCP server needs the optional extra: pip install "xyg[mcp]"'


def require_sdk() -> None:
    """Raise ImportError with an install hint when the ``mcp`` SDK is missing."""
    try:
        import mcp.server.apps  # noqa: F401, PLC0415  # optional extra
    except ImportError as exc:
        raise ImportError(_INSTALL_HINT) from exc


def create_server(config: ServerConfig) -> "MCPServer":
    """Build the XYG MCP server (tools + ``ui://xyg/chart``) for ``config``."""
    require_sdk()
    from ._server import create_server as build  # noqa: PLC0415

    return build(config)


def run_stdio(config: ServerConfig) -> None:
    """Run the server over stdin/stdout until the client disconnects."""
    require_sdk()
    from ._server import run_stdio as run  # noqa: PLC0415

    run(config)
