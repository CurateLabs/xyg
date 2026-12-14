"""Server configuration for the local MCP server (spec/design/mcp-server.md §5)."""

from __future__ import annotations

import math
import os
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

DEFAULT_MAX_FILE_MB = 256.0
# Claude writes a tool result larger than ~150,000 characters to its code
# sandbox instead of passing it inline, and the app then never hydrates
# (spec/design/mcp-server.md §3). The default leaves headroom for the text,
# structured summary, and JSON framing around the inline parts.
DEFAULT_INLINE_BUDGET = 120_000
MIN_INLINE_BUDGET = 4_096
MAX_INLINE_BUDGET = 64 * 2**20
# Values a chart_spec may carry inline in its arguments. Model-written JSON
# numbers are the protocol's only route for such data, so keep it small and
# send real data by file path.
MAX_INLINE_VALUES = 20_000
# Rows a Parquet/Arrow file may expand to: a small compressed file can hold far
# more rows than its byte size suggests.
MAX_TABLE_ROWS = 50_000_000
# Charts whose view payload stays retrievable for chunked delivery.
VIEW_CACHE_CHARTS = 16
VIEW_CACHE_BYTES = 512 * 2**20
# Saved HTML charts kept in the output directory before the oldest are pruned.
DEFAULT_KEEP_HTML = 50


def _default_output_dir() -> Path:
    return Path.home() / ".cache" / "xyg" / "mcp"


@dataclass(frozen=True)
class ServerConfig:
    """Validated settings for one server process."""

    roots: tuple[Path, ...]
    output_dir: Path
    # Absolute, normalized roots as given and as resolved, for the lexical
    # containment check that runs before a model path is ever resolved.
    root_spellings: tuple[Path, ...] = ()
    max_file_bytes: int = int(DEFAULT_MAX_FILE_MB * 2**20)
    inline_budget: int = DEFAULT_INLINE_BUDGET
    max_inline_values: int = MAX_INLINE_VALUES
    max_table_rows: int = MAX_TABLE_ROWS
    allow_hidden: bool = False
    keep_html: int = DEFAULT_KEEP_HTML

    @classmethod
    def from_options(
        cls,
        *,
        roots: Optional[Sequence[str | Path]],
        output_dir: Optional[str | Path] = None,
        max_file_mb: Optional[float] = None,
        inline_budget: Optional[int] = None,
        allow_hidden: bool = False,
        keep_html: Optional[int] = None,
    ) -> "ServerConfig":
        """Build a config from CLI-style options, resolving and checking paths.

        At least one data root is required: the server never defaults to the
        home directory or the filesystem root, so a prompt cannot reach files
        the user did not choose to share (spec/design/mcp-server.md §5).
        """
        if not roots:
            raise ValueError("--root is required: name the data folder(s) the chart tools may read")
        resolved: list[Path] = []
        given: list[Path] = []
        for raw in roots:
            root = Path(raw).expanduser()
            if not root.is_absolute():
                raise ValueError(f"data root {str(raw)!r} must be an absolute path")
            if str(raw).startswith(("\\\\", "//")) or root.drive.startswith("\\\\"):
                raise ValueError(f"data root {str(raw)!r} is a network or device path")
            spelled = Path(os.path.normpath(root))
            try:
                root = root.resolve(strict=True)
            except (OSError, RuntimeError) as exc:
                raise ValueError(f"data root {str(raw)!r} does not exist") from exc
            if not root.is_dir():
                raise ValueError(f"data root {str(raw)!r} is not a directory")
            if root == Path(root.anchor):
                raise ValueError(
                    f"data root {str(raw)!r} is a filesystem root; name a data folder instead"
                )
            if root not in resolved:
                resolved.append(root)
            # Both spellings: the lexical pre-check (before any resolve) must
            # accept paths written through a symlinked root such as /tmp.
            for spelling in (spelled, root):
                if spelling not in given:
                    given.append(spelling)
        out = Path(output_dir).expanduser() if output_dir is not None else _default_output_dir()
        size_mb = DEFAULT_MAX_FILE_MB if max_file_mb is None else float(max_file_mb)
        if not math.isfinite(size_mb) or size_mb <= 0:
            raise ValueError("--max-file-mb must be a positive number")
        budget = DEFAULT_INLINE_BUDGET if inline_budget is None else int(inline_budget)
        if not MIN_INLINE_BUDGET <= budget <= MAX_INLINE_BUDGET:
            raise ValueError(
                f"--inline-budget must be between {MIN_INLINE_BUDGET} and {MAX_INLINE_BUDGET}"
            )
        keep = DEFAULT_KEEP_HTML if keep_html is None else int(keep_html)
        if keep < 1:
            raise ValueError("--keep-html must be at least 1")
        return cls(
            roots=tuple(resolved),
            root_spellings=tuple(given),
            output_dir=out.resolve(),
            max_file_bytes=int(size_mb * 2**20),
            inline_budget=budget,
            allow_hidden=bool(allow_hidden),
            keep_html=keep,
        )
