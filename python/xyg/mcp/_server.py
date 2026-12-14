"""MCP server wiring: tools, the ``ui://xyg/chart`` resource, stdio transport.

Imports the optional ``mcp`` SDK at module load (only ``mcp`` and its
``mcp_types`` package, the extra's declared distribution); ``xyg.mcp`` imports
this module only when a server is created. spec/design/mcp-server.md.
"""

from __future__ import annotations

import asyncio
import base64
import logging
import os
import re
import stat
import string
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, Optional

from mcp.server import MCPServer
from mcp.server.apps import Apps, client_supports_apps
from mcp.server.mcpserver import Context
from mcp_types import CallToolResult, ContentBlock, ImageContent, TextContent, ToolAnnotations

from .. import export
from ._charts import MARK_KINDS, ChartSpec, build_chart, parse_chart
from ._config import VIEW_CACHE_BYTES, VIEW_CACHE_CHARTS, ServerConfig
from ._data import DataError, DataFile, Table, inline_table, load_columns, resolve_data_path
from ._view import (
    CHUNK_TOOL,
    VIEW_META_KEY,
    VIEW_URI,
    ViewPayload,
    ViewStore,
    chunk_chars_for,
    encode_view,
    template_html,
)

log = logging.getLogger("xyg.mcp")

PNG_WIDTH = 640
PNG_HEIGHT = 400
# Fixed JSON framing, text summary, and structured record around inline parts.
_RESULT_OVERHEAD = 2_000
# Saved charts go to `<output-dir>/charts/`, a folder the server creates and
# marks; they are named `xyg-<ascii stem>-<kinds>-<id8>.html`, and pruning only
# ever touches regular files of exactly that shape in a marked folder.
_CHARTS_DIR = "charts"
_OWNER_MARKER = ".xyg-mcp-charts"
_SAVED_HTML = re.compile(r"^xyg-[A-Za-z0-9_-]+-[0-9a-f]{8}\.html$")
_STEM_CHARS = frozenset(string.ascii_letters + string.digits + "-_")

_INSTRUCTIONS = (
    "XYG draws interactive charts of data files in the folders the user allowed with "
    "--root. Use chart_file for a CSV/TSV/Parquet/Arrow path, or chart_spec for several "
    "marks or small inline data. Files are read and compiled on the user's computer and "
    "XYG hosts nothing, but each result (summary text, column names, chart data, and a "
    "preview image) is returned to the chat app, which may send it to its model provider. "
    "The chart appears inline where the app supports MCP Apps and is saved as a "
    "standalone HTML file."
)

Kind = Literal["scatter", "line", "area", "bar", "histogram", "density"]


def _chmod_private_dir(path: Path) -> None:
    """Set ``path`` to 0o700 without following a symlink swapped in after the check."""
    nofollow = getattr(os, "O_NOFOLLOW", 0)
    directory = getattr(os, "O_DIRECTORY", 0)
    if not (nofollow and directory and hasattr(os, "fchmod")):
        path.chmod(0o700)
        return
    fd = os.open(path, os.O_RDONLY | directory | nofollow)
    try:
        os.fchmod(fd, 0o700)
    finally:
        os.close(fd)


@dataclass(frozen=True)
class Preview:
    data: bytes
    mime_type: str


@dataclass(frozen=True)
class ChartOutcome:
    """Everything a chart tool returns, before MCP framing (unit-testable)."""

    summary: str
    structured: dict[str, Any]
    view: ViewPayload
    inline_view: bool
    image: Optional[Preview]
    image_note: Optional[str]
    html_path: Path


def _b64_chars(data: bytes) -> int:
    return 4 * -(-len(data) // 3)


def _fit(preview: Preview, budget_chars: int) -> tuple[Optional[Preview], Optional[str]]:
    if _b64_chars(preview.data) <= budget_chars:
        return preview, None
    return None, "Preview image omitted to keep the result under the inline size budget"


class ChartService:
    """The tool logic, independent of the MCP transport."""

    def __init__(self, config: ServerConfig) -> None:
        self.config = config
        self.store = ViewStore(VIEW_CACHE_CHARTS, VIEW_CACHE_BYTES)
        self.chunk_chars = chunk_chars_for(config.inline_budget)

    def table_from_file(self, path: str, spec: ChartSpec) -> tuple[Table, int, DataFile]:
        file = resolve_data_path(path, self.config)
        table, rows = load_columns(file, spec.required_columns(), spec.color_names(), self.config)
        return table, rows, file

    def render(
        self,
        spec: ChartSpec,
        table: Table,
        rows: int,
        *,
        source: str,
        source_stem: str,
        apps_client: bool,
    ) -> ChartOutcome:
        if rows == 0:
            raise DataError(f"{source} has no data rows")
        chart = build_chart(spec, table)
        view = encode_view(chart, chunk_chars=self.chunk_chars)

        budget = self.config.inline_budget - _RESULT_OVERHEAD
        # An MCP Apps host shows the view, so its data claims the budget first
        # and the preview image takes what is left; a text/image-only host
        # gets the image first. The saved HTML always holds the full chart.
        inline_view = False
        if apps_client and view.inline_chars <= budget:
            inline_view = True
            budget -= view.inline_chars
        image, image_note = self._preview(chart, budget)
        if image is not None:
            budget -= _b64_chars(image.data)
        if not apps_client and view.inline_chars <= budget:
            inline_view = True
        if not inline_view:
            if not self.store.fits(view):
                raise DataError(
                    "this chart's data is too large for the interactive view; "
                    "use kind=density for large scatter data"
                )
            self.store.put(view)

        kinds = "-".join(dict.fromkeys(mark.kind for mark in spec.marks))
        html_path, pruned = self._save_html(chart, source_stem, kinds, view.chart_id)
        x_cols = ", ".join(dict.fromkeys(m.x for m in spec.marks if m.x))
        y_cols = ", ".join(dict.fromkeys(m.y for m in spec.marks if m.y))
        lines = [
            f"Charted {rows:,} rows from {source} ({kinds}; x: {x_cols}"
            + (f"; y: {y_cols})" if y_cols else ")"),
            f"Interactive HTML saved to {html_path}",
            "The interactive chart is shown inline where this app supports MCP Apps"
            + ("." if inline_view else "; its data loads into the view in chunks."),
        ]
        if not pruned:
            lines.append(
                f"Old charts are not deleted: {html_path.parent} was not created by "
                f"this server (it has no {_OWNER_MARKER} marker)."
            )
        if image_note:
            lines.append(image_note + ".")
        structured = {
            "chart_id": view.chart_id,
            "rows": rows,
            "kinds": kinds.split("-"),
            "html_path": str(html_path),
            "payload_bytes": view.byte_length,
            "inline_payload": inline_view,
            # The view reads its payload handle here when a host drops `_meta`.
            "xyg": view.handle_record(),
        }
        return ChartOutcome(
            summary="\n".join(lines),
            structured=structured,
            view=view,
            inline_view=inline_view,
            image=image,
            image_note=image_note,
            html_path=html_path,
        )

    def _charts_dir(self) -> tuple[Path, bool]:
        """The saved-chart folder and whether this server owns (may prune) it."""
        out = self.config.output_dir
        out.mkdir(parents=True, exist_ok=True, mode=0o700)
        charts = out / _CHARTS_DIR
        try:
            charts.mkdir(mode=0o700)
        except FileExistsError:
            pass
        else:
            (charts / _OWNER_MARKER).write_text(
                "Charts saved by `xyg mcp`; older xyg-*.html files here are pruned.\n",
                encoding="utf-8",
            )
        if charts.is_symlink() or not charts.is_dir():
            raise DataError(f"{charts} is not a folder the server can save charts in")
        owned = (charts / _OWNER_MARKER).is_file()
        if owned:
            # mkdir's mode is masked by the umask, and an older folder may predate
            # this policy: keep the folder the server manages private.
            try:
                _chmod_private_dir(charts)
            except OSError:
                log.warning("could not make %s private", charts)
        return charts, owned

    def _save_html(
        self, chart: Any, source_stem: str, kinds: str, chart_id: str
    ) -> tuple[Path, bool]:
        charts, owned = self._charts_dir()
        stem = "".join(c if c in _STEM_CHARS else "_" for c in source_stem)[:60] or "chart"
        path = charts / f"xyg-{stem}-{kinds}-{chart_id[:8]}.html"
        chart.to_html(path)
        if owned:
            self._prune_html(charts, keep=path)
        else:
            log.warning("not pruning %s: it has no %s marker", charts, _OWNER_MARKER)
        return path, owned

    def _prune_html(self, charts: Path, *, keep: Path) -> None:
        """Delete the oldest saved charts beyond ``--keep-html`` (ours only)."""
        saved = []
        for entry in charts.iterdir():
            if entry == keep or not _SAVED_HTML.match(entry.name):
                continue
            try:
                info = entry.lstat()
            except OSError:
                continue
            if stat.S_ISREG(info.st_mode):
                saved.append((info.st_mtime, entry))
        saved.sort(reverse=True)
        for _, entry in saved[self.config.keep_html - 1 :]:
            try:
                entry.unlink()
            except OSError:
                log.warning("could not prune %s", entry)

    def _preview(self, chart: Any, budget_chars: int) -> tuple[Optional[Preview], Optional[str]]:
        """A static preview for hosts that show only images, within budget.

        Native PNG first (no browser). Dense line/scatter PNGs can outgrow the
        budget; a native JPEG is then tried before the preview is dropped. The
        native rasterizer does not cover every axis type yet (datetime and
        category axes), so those use an installed Chromium when one exists.
        """
        size = {"width": PNG_WIDTH, "height": PNG_HEIGHT, "scale": 1.0}
        try:
            png = chart.to_png(**size, optimize=True)
        except RuntimeError as exc:
            if export.find_browser() is None:
                return (
                    None,
                    f"No preview image: the native renderer does not support this chart yet ({exc})",
                )
            try:
                png = chart.to_png(**size, engine=export.Engine.chromium)
            except Exception as browser_exc:  # noqa: BLE001  # the preview is best effort
                return None, f"No preview image: {browser_exc}"
            return _fit(Preview(png, "image/png"), budget_chars)
        fitted = _fit(Preview(png, "image/png"), budget_chars)
        if fitted[0] is not None:
            return fitted
        try:
            jpeg = chart.to_image("jpeg", **size, quality=75)
        except (RuntimeError, ValueError):
            return fitted
        return _fit(Preview(jpeg, "image/jpeg"), budget_chars)

    def chunk(self, chart_id: object, index: object) -> dict[str, Any]:
        if not isinstance(chart_id, str) or len(chart_id) > 64:
            raise DataError("chart_id must be the chart_id of a chart tool result")
        if isinstance(index, bool) or not isinstance(index, int):
            raise DataError("index must be an integer")
        view = self.store.get(chart_id)
        if view is None:
            raise DataError("chart data has expired; run the chart tool again")
        count = view.chunk_count
        if not 0 <= index < count:
            raise DataError(f"chunk index must be from 0 to {count - 1}")
        part, text = view.piece(index)
        return {"chartId": chart_id, "index": index, "count": count, "part": part, "text": text}


def tool_result(outcome: ChartOutcome) -> CallToolResult:
    content: list[ContentBlock] = [TextContent(type="text", text=outcome.summary)]
    if outcome.image is not None:
        content.append(
            ImageContent(
                type="image",
                data=base64.b64encode(outcome.image.data).decode("ascii"),
                mime_type=outcome.image.mime_type,
            )
        )
    view = outcome.view.inline_record() if outcome.inline_view else outcome.view.handle_record()
    return CallToolResult(
        content=content,
        structured_content=outcome.structured,
        _meta={VIEW_META_KEY: view},
    )


def _error(message: str) -> CallToolResult:
    return CallToolResult(content=[TextContent(type="text", text=message)], is_error=True)


async def _run_chart(
    service: ChartService,
    ctx: Context,
    spec: ChartSpec,
    *,
    path: Optional[str],
    columns: Optional[dict[str, Any]],
) -> CallToolResult:
    apps_client = client_supports_apps(ctx)

    def work() -> ChartOutcome:
        if path is not None:
            table, rows, file = service.table_from_file(path, spec)
            return service.render(
                spec,
                table,
                rows,
                source=file.path.name,
                source_stem=file.path.stem,
                apps_client=apps_client,
            )
        table, rows = inline_table(columns, service.config)
        return service.render(
            spec, table, rows, source="inline data", source_stem="inline", apps_client=apps_client
        )

    try:
        outcome = await asyncio.to_thread(work)
    except DataError as exc:
        return _error(str(exc))
    except (MemoryError, OverflowError):
        return _error(
            "XYG ran out of memory building this chart; use fewer rows, kind=density, "
            "or a smaller file"
        )
    except (ValueError, TypeError) as exc:
        # Engine validation (e.g. an empty or all-NaN column) in user terms.
        return _error(f"XYG could not build this chart: {exc}")
    return tool_result(outcome)


def create_server(config: ServerConfig) -> MCPServer:
    """Build the MCP server: two chart tools, one app-only chunk tool, one view."""
    service = ChartService(config)
    apps = Apps()
    # The chart tools read only allowed files, but they do write the saved
    # HTML chart, so they are not advertised as read-only.
    chart_hints = ToolAnnotations(
        read_only_hint=False, destructive_hint=False, idempotent_hint=False, open_world_hint=False
    )
    roots = ", ".join(str(root) for root in config.roots)

    @apps.tool(
        resource_uri=VIEW_URI,
        name="chart_file",
        title="Chart a local data file",
        description=(
            "Draw an interactive XYG chart from a local CSV, TSV, Parquet, or Arrow file. "
            f"path: a file inside {roots} (relative paths resolve against the first; hidden "
            "files are refused). kind: scatter (x, y, optional color column or CSS color), "
            "line/area (x, y; a color column splits series), bar (x categories, y values), "
            "histogram (x values only; optional bins 1-1000), density (x, y; aggregated scatter "
            "for very many points). title/x_label/y_label: optional text. Returns the chart "
            "view, a preview image when it fits, and the path of a saved standalone HTML file."
        ),
        annotations=chart_hints,
    )
    async def chart_file(
        ctx: Context,
        path: str,
        kind: Kind,
        x: str,
        y: Optional[str] = None,
        color: Optional[str] = None,
        title: Optional[str] = None,
        x_label: Optional[str] = None,
        y_label: Optional[str] = None,
        bins: Optional[int] = None,
    ) -> CallToolResult:
        mark: dict[str, Any] = {"type": kind, "x": x}
        for key, value in (("y", y), ("color", color), ("bins", bins)):
            if value is not None:
                mark[key] = value
        try:
            # Axis titles default to the column names the model chose.
            spec = parse_chart(
                [mark],
                title=title,
                x_label=x if x_label is None else x_label,
                y_label=y if y_label is None and kind != "histogram" else y_label,
            )
        except DataError as exc:
            return _error(str(exc))
        return await _run_chart(service, ctx, spec, path=path, columns=None)

    @apps.tool(
        resource_uri=VIEW_URI,
        name="chart_spec",
        title="Chart from a description",
        description=(
            "Draw an interactive XYG chart from a JSON description: one data source and up to "
            '8 marks. data is {"path": "..."} for a local file (same rules as chart_file) or '
            '{"columns": {"name": [values...]}} for small inline data (at most '
            f'{config.max_inline_values} values in total). marks: list of {{"type": one of '
            f'{", ".join(MARK_KINDS)}, "x": column, "y": column, "color": column or CSS '
            'color, "name": legend label, "bins": histogram bins}. Optional title, x_label, '
            "y_label, and height (200-1200 pixels)."
        ),
        annotations=chart_hints,
    )
    async def chart_spec(
        ctx: Context,
        data: dict[str, Any],
        marks: list[dict[str, Any]],
        title: Optional[str] = None,
        x_label: Optional[str] = None,
        y_label: Optional[str] = None,
        height: Optional[int] = None,
    ) -> CallToolResult:
        try:
            spec = parse_chart(marks, title=title, x_label=x_label, y_label=y_label, height=height)
            if not isinstance(data, dict) or set(data) not in ({"path"}, {"columns"}):
                raise DataError('data must be exactly {"path": ...} or {"columns": {...}}')
        except DataError as exc:
            return _error(str(exc))
        path = data.get("path")
        if "path" in data and not isinstance(path, str):
            return _error("data.path must be a string")
        return await _run_chart(service, ctx, spec, path=path, columns=data.get("columns"))

    async def xyg_view_chunk(chart_id: str, index: int) -> CallToolResult:
        try:
            piece = service.chunk(chart_id, index)
        except DataError as exc:
            return _error(str(exc))
        return CallToolResult(
            content=[TextContent(type="text", text=f"chunk {index + 1}/{piece['count']}")],
            structured_content=piece,
        )

    apps.add_html_resource(
        VIEW_URI,
        template_html(),
        name="xyg-chart",
        title="XYG chart",
        description="Interactive XYG chart view (offline client + inline Rust/WASM ticks)",
        prefers_border=True,
    )
    server = MCPServer(
        "xyg",
        title="XYG charts",
        instructions=_INSTRUCTIONS,
        version=_version(),
        extensions=[apps],
    )
    # App-only (`visibility: ["app"]`) and bound to no UI resource of its own:
    # the view calls it; the model never sees it (ext-apps McpUiToolMeta).
    server.add_tool(
        xyg_view_chunk,
        name=CHUNK_TOOL,
        title="XYG view data chunk",
        description="Internal: the XYG chart view fetches large chart payloads in slices.",
        annotations=ToolAnnotations(
            read_only_hint=True, destructive_hint=False, open_world_hint=False
        ),
        meta={"ui": {"visibility": ["app"]}},
    )
    return server


def _version() -> str:
    try:
        from importlib.metadata import version  # noqa: PLC0415

        return version("xyg")
    except Exception:  # noqa: BLE001
        return "0"


def run_stdio(config: ServerConfig) -> None:
    """Serve over stdin/stdout until the client disconnects."""
    create_server(config).run("stdio")
