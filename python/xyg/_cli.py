"""The ``xyg`` console command.

Each subcommand imports its own optional dependencies only when it runs, so
``xyg --help`` works on the core install and the core package keeps no import
of an optional extra.
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from typing import Optional


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="xyg", description="XYG charting engine command line.")
    commands = parser.add_subparsers(dest="command", metavar="COMMAND")
    mcp = commands.add_parser(
        "mcp",
        help="run the local stdio MCP server for desktop chat apps (needs xyg[mcp])",
        description=(
            "Serve XYG chart tools over MCP stdio so Claude Desktop, ChatGPT Desktop, "
            "and other MCP Apps hosts can show interactive charts of files in the --root "
            "folders. Files are read and compiled on this machine and XYG hosts nothing; "
            "each tool result (summary, column names, chart data, preview image) goes to "
            "the chat app, which may send it to its model provider."
        ),
    )
    mcp.add_argument(
        "--root",
        action="append",
        default=None,
        metavar="DIR",
        required=True,
        help="data folder the tools may read (required; repeatable; never a filesystem root)",
    )
    mcp.add_argument(
        "--output-dir",
        default=None,
        metavar="DIR",
        help="where saved HTML charts are written (default: ~/.cache/xyg/mcp)",
    )
    mcp.add_argument(
        "--allow-hidden",
        action="store_true",
        help="also allow hidden files and folders (names starting with '.') under a root",
    )
    mcp.add_argument(
        "--keep-html",
        type=int,
        default=None,
        metavar="N",
        help="saved HTML charts kept in the output folder; older ones are deleted (default: 50)",
    )
    mcp.add_argument(
        "--max-file-mb",
        type=float,
        default=None,
        metavar="MB",
        help="largest data file a tool will read (default: 256)",
    )
    mcp.add_argument(
        "--inline-budget",
        type=int,
        default=None,
        metavar="CHARS",
        help=(
            "largest tool result, in characters, that carries chart data inline "
            "(default: 120000; larger charts stream to the view in chunks)"
        ),
    )
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    """Entry point for the ``xyg`` console script."""
    parser = _parser()
    args = parser.parse_args(argv)
    if args.command == "mcp":
        from .mcp import ServerConfig, require_sdk, run_stdio  # noqa: PLC0415

        try:
            require_sdk()
            config = ServerConfig.from_options(
                roots=args.root,
                output_dir=args.output_dir,
                max_file_mb=args.max_file_mb,
                inline_budget=args.inline_budget,
                allow_hidden=args.allow_hidden,
                keep_html=args.keep_html,
            )
        except (ImportError, ValueError) as exc:
            # stdout is the MCP stream; diagnostics go to stderr only.
            print(f"xyg mcp: {exc}", file=sys.stderr)
            return 2
        run_stdio(config)
        return 0
    parser.print_help()
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
