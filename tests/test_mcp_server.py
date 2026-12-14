"""Local MCP server tools, in process (spec/design/mcp-server.md, #1125).

Skips cleanly without the optional ``mcp`` extra. The stdio round trip lives in
``test_mcp_stdio.py`` and the sandboxed-iframe render in
``test_mcp_view_browser.py``.
"""

from __future__ import annotations

import asyncio
import base64
import json
import os
from pathlib import Path
from typing import Any

import numpy as np
import pytest

pytest.importorskip("mcp.server.apps")

from mcp import Client  # noqa: E402
from mcp.client import advertise  # noqa: E402
from mcp.server.apps import APP_MIME_TYPE, EXTENSION_ID  # noqa: E402

from xyg._cli import main as cli_main  # noqa: E402
from xyg.mcp import ServerConfig, create_server  # noqa: E402
from xyg.mcp._view import CHUNK_TOOL, VIEW_META_KEY, VIEW_URI  # noqa: E402

APPS = advertise(EXTENSION_ID, {"mimeTypes": [APP_MIME_TYPE]})


def _write_csv(path: Path, header: list[str], rows: list[list[Any]]) -> Path:
    path.write_text(
        ",".join(header) + "\n" + "".join(",".join(str(v) for v in row) + "\n" for row in rows),
        encoding="utf-8",
    )
    return path


@pytest.fixture
def data_root(tmp_path: Path) -> Path:
    root = tmp_path / "data"
    root.mkdir()
    rng = np.random.default_rng(3)
    _write_csv(
        root / "points.csv",
        ["x", "y", "group", "when"],
        [
            [i, round(float(rng.normal()), 6), "ab"[i % 2], f"2024-01-{1 + i % 28:02d}"]
            for i in range(400)
        ],
    )
    _write_csv(root / "sales.csv", ["region", "total"], [["north", 3], ["south", 5], ["west", 2]])
    _write_csv(
        root / "big.csv", ["x", "y"], [[float(v), float(w)] for v, w in rng.normal(size=(6000, 2))]
    )
    return root


def _config(root: Path, tmp_path: Path, **kwargs: Any) -> ServerConfig:
    return ServerConfig.from_options(roots=[root], output_dir=tmp_path / "out", **kwargs)


def _call(config: ServerConfig, tool: str, args: dict[str, Any], *, apps: bool = True) -> Any:
    async def go() -> Any:
        extensions = [APPS] if apps else []
        async with Client(create_server(config), extensions=extensions) as client:
            return await client.call_tool(tool, args)

    return asyncio.run(go())


def _text(result: Any) -> str:
    return "\n".join(block.text for block in result.content if block.type == "text")


def _view(result: Any) -> dict[str, Any]:
    assert result.meta is not None
    return result.meta[VIEW_META_KEY]


def _decoded_len(record: dict[str, Any]) -> int:
    return sum(len(base64.b64decode(chunk)) for chunk in record["chunks"])


def test_tools_and_view_resource_follow_the_mcp_apps_contract(
    data_root: Path, tmp_path: Path
) -> None:
    async def go() -> tuple[Any, Any, Any]:
        async with Client(create_server(_config(data_root, tmp_path)), extensions=[APPS]) as client:
            return (
                await client.list_tools(),
                await client.list_resources(),
                await client.read_resource(VIEW_URI),
            )

    tools, resources, read = asyncio.run(go())
    by_name = {tool.name: tool for tool in tools.tools}
    assert set(by_name) == {"chart_file", "chart_spec", CHUNK_TOOL}
    for name in ("chart_file", "chart_spec"):
        assert by_name[name].meta == {"ui": {"resourceUri": VIEW_URI}}
        # They write the saved HTML chart, so they are not read-only.
        assert by_name[name].annotations.read_only_hint is False
        assert by_name[name].annotations.open_world_hint is False
    assert by_name[CHUNK_TOOL].meta == {"ui": {"visibility": ["app"]}}
    kind = by_name["chart_file"].input_schema["properties"]["kind"]
    assert set(kind["enum"]) == {"scatter", "line", "area", "bar", "histogram", "density"}
    assert [str(r.uri) for r in resources.resources] == [VIEW_URI]
    content = read.contents[0]
    assert content.mime_type == APP_MIME_TYPE == "text/html;profile=mcp-app"
    html = content.text
    # The template is the offline standalone client: same CSP, no network.
    assert "connect-src 'none'" in html and "'wasm-unsafe-eval'" in html
    assert "ui/initialize" in html and "ui/notifications/tool-result" in html
    assert "renderStandalone" in html
    assert "<script src=" not in html and "https://" not in html.split("<script>")[0]


def test_chart_file_returns_inline_view_preview_and_saved_html(
    data_root: Path, tmp_path: Path
) -> None:
    result = _call(
        _config(data_root, tmp_path),
        "chart_file",
        {
            "path": "points.csv",
            "kind": "scatter",
            "x": "x",
            "y": "y",
            "color": "group",
            "title": "Pts",
        },
    )
    assert not result.is_error, _text(result)
    assert "Charted 400 rows from points.csv" in _text(result)
    images = [block for block in result.content if block.type == "image"]
    assert len(images) == 1 and images[0].mime_type == "image/png"
    assert base64.b64decode(images[0].data).startswith(b"\x89PNG\r\n\x1a\n")
    record = _view(result)
    assert record["version"] == 2 and record["spec"]["traces"]
    assert (
        _decoded_len(record) == record["byteLength"] == result.structured_content["payload_bytes"]
    )
    # §29: data travels as base64 typed buffers, never as JSON number arrays.
    assert not any(isinstance(v, list) and len(v) > 16 for v in record["spec"].values())
    saved = Path(result.structured_content["html_path"])
    assert (
        saved.parent == (tmp_path / "out" / "charts").resolve() and saved.stat().st_size > 100_000
    )
    if os.name == "posix":
        assert saved.parent.stat().st_mode & 0o777 == 0o700
        assert saved.parent.parent.stat().st_mode & 0o777 == 0o700
    assert "renderStandalone" in saved.read_text(encoding="utf-8")
    assert len(json.dumps(result.model_dump(by_alias=True, mode="json"))) < 120_000


@pytest.mark.parametrize(
    ("args", "kinds"),
    [
        ({"path": "points.csv", "kind": "line", "x": "x", "y": "y", "color": "group"}, ["line"]),
        ({"path": "points.csv", "kind": "area", "x": "x", "y": "y", "color": "#336699"}, ["area"]),
        ({"path": "points.csv", "kind": "histogram", "x": "y", "bins": 20}, ["histogram"]),
        ({"path": "points.csv", "kind": "line", "x": "when", "y": "y"}, ["line"]),
        ({"path": "sales.csv", "kind": "bar", "x": "region", "y": "total"}, ["bar"]),
        ({"path": "big.csv", "kind": "density", "x": "x", "y": "y"}, ["density"]),
    ],
)
def test_chart_file_kinds(
    data_root: Path, tmp_path: Path, args: dict[str, Any], kinds: list[str]
) -> None:
    result = _call(_config(data_root, tmp_path), "chart_file", args)
    assert not result.is_error, _text(result)
    assert result.structured_content["kinds"] == kinds
    assert Path(result.structured_content["html_path"]).is_file()
    assert result.meta[VIEW_META_KEY]["chartId"] == result.structured_content["chart_id"]


def test_large_payload_streams_through_the_app_only_chunk_tool(
    data_root: Path, tmp_path: Path
) -> None:
    config = _config(data_root, tmp_path, inline_budget=8_000)

    async def go() -> tuple[Any, list[Any], Any]:
        async with Client(create_server(config), extensions=[APPS]) as client:
            result = await client.call_tool(
                "chart_file", {"path": "big.csv", "kind": "scatter", "x": "x", "y": "y"}
            )
            handle = result.meta[VIEW_META_KEY]
            pieces = [
                await client.call_tool(CHUNK_TOOL, {"chart_id": handle["chartId"], "index": i})
                for i in range(handle["chunkCount"])
            ]
            bad = await client.call_tool(CHUNK_TOOL, {"chart_id": "0" * 32, "index": 0})
            return result, pieces, bad

    result, pieces, bad = asyncio.run(go())
    handle = _view(result)
    assert "chunks" not in handle and handle["chunkTool"] == CHUNK_TOOL
    assert result.structured_content["inline_payload"] is False
    assert result.structured_content["xyg"] == handle
    assert len(json.dumps(result.model_dump(by_alias=True, mode="json"))) < 8_000
    assert handle["chunkCount"] >= 2 and all(not p.is_error for p in pieces)
    # Every chunk result, spec slices included, stays within the inline budget.
    assert all(len(json.dumps(p.model_dump(by_alias=True, mode="json"))) < 8_000 for p in pieces)
    parts = [p.structured_content["part"] for p in pieces]
    assert parts[0] == "spec" and parts[-1] == "data" and parts == sorted(parts, reverse=True)
    spec = json.loads(
        "".join(
            p.structured_content["text"] for p in pieces if p.structured_content["part"] == "spec"
        )
    )
    assert spec["traces"]
    data = [p.structured_content["text"] for p in pieces if p.structured_content["part"] == "data"]
    total = sum(len(base64.b64decode(chunk)) for chunk in data)
    assert total == handle["byteLength"] == 6000 * 2 * 4
    assert bad.is_error and "expired" in _text(bad)


def test_inline_budget_order_depends_on_mcp_apps_support(
    data_root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A fixed 15,000-character preview against a ~6,000-character view and a
    # 20,000 budget: only the part each client type needs first can fit.
    from xyg.mcp import _server

    preview = _server.Preview(b"\x89PNG\r\n\x1a\n" + b"0" * 11_000, "image/png")
    monkeypatch.setattr(
        _server.ChartService, "_preview", lambda self, chart, budget: _server._fit(preview, budget)
    )
    config = _config(data_root, tmp_path, inline_budget=20_000)
    args = {"path": "points.csv", "kind": "scatter", "x": "x", "y": "y"}
    plain = _call(config, "chart_file", args, apps=False)
    apps = _call(config, "chart_file", args, apps=True)
    assert [b.type for b in plain.content] == ["text", "image"]
    assert "chunks" not in _view(plain) and _view(plain)["chunkTool"] == CHUNK_TOOL
    assert [b.type for b in apps.content] == ["text"]
    assert "omitted to keep the result under the inline size budget" in _text(apps)
    assert _decoded_len(_view(apps)) == 400 * 2 * 4


def test_chart_spec_inline_columns_and_mixed_marks(data_root: Path, tmp_path: Path) -> None:
    result = _call(
        _config(data_root, tmp_path),
        "chart_spec",
        {
            "data": {"columns": {"t": [1, 2, 3, 4], "a": [1.5, 2.0, None, 3.5], "b": [4, 3, 2, 1]}},
            "marks": [
                {"type": "line", "x": "t", "y": "a", "name": "A"},
                {"type": "scatter", "x": "t", "y": "b", "color": "tomato", "name": "B"},
            ],
            "title": "Mixed",
            "x_label": "time",
            "height": 300,
        },
    )
    assert not result.is_error, _text(result)
    assert result.structured_content["kinds"] == ["line", "scatter"]
    assert "Charted 4 rows from inline data" in _text(result)
    from_file = _call(
        _config(data_root, tmp_path),
        "chart_spec",
        {"data": {"path": "points.csv"}, "marks": [{"type": "scatter", "x": "x", "y": "y"}]},
    )
    assert not from_file.is_error, _text(from_file)


@pytest.mark.parametrize(
    ("args", "message"),
    [
        (
            {
                "data": {"columns": {"a": list(range(20_001))}},
                "marks": [{"type": "histogram", "x": "a"}],
            },
            "limited to 20000",
        ),
        (
            {
                "data": {"columns": {"a": [1, 2], "b": [1]}},
                "marks": [{"type": "line", "x": "a", "y": "b"}],
            },
            "same length",
        ),
        (
            {"data": {"columns": {"a": [1]}}, "marks": [{"type": "pie", "x": "a"}]},
            "type must be one of",
        ),
        (
            {
                "data": {"columns": {"a": [1]}},
                "marks": [{"type": "line", "x": "a", "y": "a", "z": 1}],
            },
            "unknown field",
        ),
        ({"data": {"columns": {"a": [1]}}, "marks": []}, "non-empty list"),
        (
            {
                "data": {"columns": {"a": [1]}, "path": "x.csv"},
                "marks": [{"type": "histogram", "x": "a"}],
            },
            "exactly",
        ),
        (
            {"data": {"columns": {"a": [{"n": 1}]}}, "marks": [{"type": "histogram", "x": "a"}]},
            "numbers, strings",
        ),
        (
            {
                "data": {"columns": {"a": [1, 2]}},
                "marks": [{"type": "line", "x": "a", "y": "nope"}],
            },
            "unknown column",
        ),
        (
            {
                "data": {"columns": {"a": [1, 2]}},
                "marks": [{"type": "line", "x": "a", "y": "a", "color": "url(x)"}],
            },
            "CSS color",
        ),
    ],
)
def test_chart_spec_rejects_bad_descriptions(
    data_root: Path, tmp_path: Path, args: dict[str, Any], message: str
) -> None:
    result = _call(_config(data_root, tmp_path), "chart_spec", args)
    assert result.is_error
    assert message in _text(result)


def test_path_policy(data_root: Path, tmp_path: Path) -> None:
    outside = _write_csv(tmp_path / "outside.csv", ["x", "y"], [[1, 2]])
    (data_root / "link.csv").symlink_to(outside)
    (data_root / "notes.txt").write_text("x,y\n1,2\n")
    (data_root / "folder.csv").mkdir()
    config = _config(data_root, tmp_path)
    cases = {
        str(outside): "outside the allowed data roots",
        "../outside.csv": "outside the allowed data roots",
        "link.csv": "outside the allowed data roots",
        # Containment is decided before existence: no probing outside roots.
        str(tmp_path / "absent.csv"): "outside the allowed data roots",
        "missing.csv": "file not found",
        "notes.txt": "unsupported file type",
        ".": "unsupported file type",
        "folder.csv": "is not a regular file",
        "": "non-empty string",
    }
    for path, message in cases.items():
        result = _call(config, "chart_file", {"path": path, "kind": "line", "x": "x", "y": "y"})
        assert result.is_error, path
        assert message in _text(result), (path, _text(result))
    tiny = _config(data_root, tmp_path, max_file_mb=0.001)
    result = _call(tiny, "chart_file", {"path": "big.csv", "kind": "scatter", "x": "x", "y": "y"})
    assert result.is_error and "--max-file-mb" in _text(result)


def test_hidden_names_need_allow_hidden(data_root: Path, tmp_path: Path) -> None:
    (data_root / ".private").mkdir()
    _write_csv(data_root / ".private" / "a.csv", ["x", "y"], [[1, 2], [2, 3]])
    _write_csv(data_root / ".env.csv", ["x", "y"], [[1, 2], [2, 3]])
    args = {"kind": "line", "x": "x", "y": "y"}
    config = _config(data_root, tmp_path)
    for path in (".private/a.csv", ".env.csv", str(data_root / ".private" / "a.csv")):
        result = _call(config, "chart_file", {"path": path, **args})
        assert result.is_error and "--allow-hidden" in _text(result), path
    allowed = _config(data_root, tmp_path, allow_hidden=True)
    assert not _call(allowed, "chart_file", {"path": ".private/a.csv", **args}).is_error
    # A root may itself live under a hidden folder; only names below it count.
    hidden_root = tmp_path / ".data"
    hidden_root.mkdir()
    _write_csv(hidden_root / "a.csv", ["x", "y"], [[1, 2], [2, 3]])
    assert not _call(
        _config(hidden_root, tmp_path), "chart_file", {"path": "a.csv", **args}
    ).is_error


def test_roots_are_explicit_and_never_a_filesystem_root(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="--root is required"):
        ServerConfig.from_options(roots=None)
    with pytest.raises(ValueError, match="filesystem root"):
        ServerConfig.from_options(roots=["/"])


def test_file_swapped_after_the_check_is_refused(data_root: Path, tmp_path: Path) -> None:
    from xyg.mcp import _data

    config = _config(data_root, tmp_path)
    checked = _data.resolve_data_path("sales.csv", config)
    outside = _write_csv(tmp_path / "secret.csv", ["region", "total"], [["x", 1]])
    target = data_root / "sales.csv"
    target.unlink()
    target.symlink_to(outside)
    with pytest.raises(_data.DataError, match=r"cannot open|changed"):
        _data.load_columns(checked, ["region"], [], config)
    target.unlink()
    _write_csv(target, ["region", "total"], [["north", 3], ["south", 5]])
    with pytest.raises(_data.DataError, match="changed"):
        _data.load_columns(checked, ["region"], [], config)


def test_long_text_cells_and_mixed_columns_stay_compact(data_root: Path, tmp_path: Path) -> None:
    from xyg.mcp import _data

    rows = [[f"c{i % 3}", i, i * 2] for i in range(200)]
    rows[5][0] = "x" * 100_000
    rows[7][2] = "n/a"
    _write_csv(data_root / "wide.csv", ["label", "v", "w"], rows)
    config = _config(data_root, tmp_path)
    table, count = _data.load_columns(
        _data.resolve_data_path("wide.csv", config), ["label", "v", "w"], [], config
    )
    assert count == 200
    assert table["label"].dtype == object and table["label"].nbytes == 200 * 8
    assert table["w"].dtype == np.float64 and np.isnan(table["w"][7])
    # A numeric prefix followed by text becomes a text column without loss of rows.
    mixed = _data.column_array([1, 2.5, "north", None])
    assert mixed.dtype == object and list(mixed) == ["1", "2.5", "north", ""]
    with pytest.raises(_data.DataError, match="true/false"):
        _data.column_array([1, True])
    with pytest.raises(_data.DataError, match="too large"):
        _data.column_array([10**400])


def _bar_calls(config: ServerConfig, path: str, n: int) -> list[Any]:
    async def go() -> list[Any]:
        async with Client(create_server(config), extensions=[APPS]) as client:
            return [
                await client.call_tool(
                    "chart_file", {"path": path, "kind": "bar", "x": "region", "y": "total"}
                )
                for _ in range(n)
            ]

    return asyncio.run(go())


def test_saved_html_is_pruned_to_keep_html(data_root: Path, tmp_path: Path) -> None:
    out = tmp_path / "out"
    out.mkdir()
    # Files the server did not create are never pruned, even if they look like
    # saved charts: pruning is confined to its own marked charts/ folder.
    (out / "mine.html").write_text("user file")
    (out / "xyg-report-bar-0123abcd.html").write_text("user file")
    charts = out / "charts"
    charts.mkdir()
    (charts / ".xyg-mcp-charts").write_text("owned")
    outside = tmp_path / "keep-me.html"
    outside.write_text("link target")
    (charts / "xyg-link-bar-deadbeef.html").symlink_to(outside)
    config = _config(data_root, tmp_path, keep_html=2)
    results = _bar_calls(config, "sales.csv", 4)
    assert all(not r.is_error for r in results)
    saved = sorted(p.name for p in charts.glob("xyg-sales-*.html"))
    assert len(saved) == 2
    assert Path(results[-1].structured_content["html_path"]).name in saved
    assert (out / "mine.html").read_text() == "user file"
    assert (out / "xyg-report-bar-0123abcd.html").read_text() == "user file"
    assert (
        charts / "xyg-link-bar-deadbeef.html"
    ).is_symlink() and outside.read_text() == "link target"


def test_unmarked_charts_folder_is_never_pruned(data_root: Path, tmp_path: Path) -> None:
    charts = tmp_path / "out" / "charts"
    charts.mkdir(parents=True)
    charts.chmod(0o755)
    (charts / "xyg-old-bar-0123abcd.html").write_text("user file")
    results = _bar_calls(_config(data_root, tmp_path, keep_html=1), "sales.csv", 2)
    assert all(not r.is_error for r in results)
    assert (charts / "xyg-old-bar-0123abcd.html").read_text() == "user file"
    assert len(list(charts.glob("xyg-sales-*.html"))) == 2
    assert not (charts / ".xyg-mcp-charts").exists()
    text = " ".join(c.text for c in results[-1].content if getattr(c, "type", "") == "text")
    assert "Old charts are not deleted" in text and ".xyg-mcp-charts" in text
    if os.name == "posix":
        # A folder the server does not own keeps the user's permissions.
        assert charts.stat().st_mode & 0o777 == 0o755


@pytest.mark.skipif(os.name != "posix", reason="POSIX permission bits")
def test_owned_charts_folder_is_made_private(data_root: Path, tmp_path: Path) -> None:
    charts = tmp_path / "out" / "charts"
    charts.mkdir(parents=True)
    (charts / ".xyg-mcp-charts").write_text("owned")
    charts.chmod(0o755)
    results = _bar_calls(_config(data_root, tmp_path, keep_html=5), "sales.csv", 1)
    assert not results[0].is_error
    assert charts.stat().st_mode & 0o777 == 0o700
    text = " ".join(c.text for c in results[0].content if getattr(c, "type", "") == "text")
    assert "not deleted" not in text


def test_non_ascii_file_names_are_saved_with_ascii_names_and_pruned(
    data_root: Path, tmp_path: Path
) -> None:
    _write_csv(data_root / "données_ventes.csv", ["region", "total"], [["nord", 3], ["sud", 5]])
    results = _bar_calls(_config(data_root, tmp_path, keep_html=1), "données_ventes.csv", 3)
    assert all(not r.is_error for r in results)
    names = [p.name for p in (tmp_path / "out" / "charts").glob("xyg-*.html")]
    assert len(names) == 1 and names[0].isascii() and names[0].startswith("xyg-donn_es_ventes-bar-")


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("\\\\attacker\\share\\x.csv", "network"),
        ("//attacker/share/x.csv", "network"),
        ("\\\\?\\C:\\data\\x.csv", "network"),
        ("\\\\.\\PhysicalDrive0", "network"),
        ("C:data.csv", "drive-relative"),
        ("\\data\\x.csv", "root-relative"),
    ],
)
def test_windows_network_and_relative_forms_are_refused_before_io(text: str, message: str) -> None:
    from xyg.mcp import _data

    with pytest.raises(_data.DataError, match=message):
        _data.refuse_special_path(text, windows=True)


def test_posix_double_slash_paths_get_a_clear_message(data_root: Path, tmp_path: Path) -> None:
    from xyg.mcp import _data

    with pytest.raises(_data.DataError, match="single leading '/'"):
        _data.refuse_special_path("//etc/passwd", windows=False)
    if os.name == "posix":
        config = _config(data_root, tmp_path)
        with pytest.raises(_data.DataError, match="single leading '/'"):
            _data.resolve_data_path("/" + str(data_root / "sales.csv"), config)


def test_windows_absolute_and_relative_paths_pass_the_text_check() -> None:
    from xyg.mcp import _data

    for text in ("C:\\data\\x.csv", "data\\x.csv", "x.csv"):
        _data.refuse_special_path(text, windows=True)
    _data.refuse_special_path("/home/me/data/x.csv", windows=False)


def test_symlinked_folders_and_links_to_hidden_files(data_root: Path, tmp_path: Path) -> None:
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    _write_csv(elsewhere / "a.csv", ["x", "y"], [[1, 2], [2, 3]])
    (data_root / "via").symlink_to(elsewhere, target_is_directory=True)
    inner = data_root / "inner"
    inner.mkdir()
    _write_csv(inner / "b.csv", ["x", "y"], [[1, 2], [2, 3]])
    (data_root / "alias").symlink_to(inner, target_is_directory=True)
    _write_csv(data_root / ".hidden.csv", ["x", "y"], [[1, 2], [2, 3]])
    (data_root / "visible.csv").symlink_to(data_root / ".hidden.csv")
    config = _config(data_root, tmp_path)
    args = {"kind": "line", "x": "x", "y": "y"}
    escaped = _call(config, "chart_file", {"path": "via/a.csv", **args})
    assert escaped.is_error and "outside the allowed data roots" in _text(escaped)
    assert not _call(config, "chart_file", {"path": "alias/b.csv", **args}).is_error
    hidden = _call(config, "chart_file", {"path": "visible.csv", **args})
    assert hidden.is_error and "--allow-hidden" in _text(hidden)


def test_nested_roots_use_the_most_specific_root(data_root: Path, tmp_path: Path) -> None:
    from xyg.mcp import _data

    nested = data_root / ".inner"
    nested.mkdir()
    _write_csv(nested / "c.csv", ["x", "y"], [[1, 2]])
    config = ServerConfig.from_options(roots=[data_root, nested], output_dir=tmp_path / "out")
    # Hidden-name rules apply below the most specific root, here `.inner`.
    assert (
        _data.resolve_data_path(str(nested / "c.csv"), config).path == (nested / "c.csv").resolve()
    )


def test_roots_must_be_absolute(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="absolute"):
        ServerConfig.from_options(roots=["relative/data"])


def test_parser_errors_do_not_echo_file_contents(data_root: Path, tmp_path: Path) -> None:
    (data_root / "bad.csv").write_bytes(b"x,y\n1,2\nSECRET-TOKEN-123,\xff\xfe\n")
    (data_root / "bad.parquet").write_bytes(b"SECRET-TOKEN-123 not parquet")
    config = _config(data_root, tmp_path)
    for name in ("bad.csv", "bad.parquet"):
        result = _call(config, "chart_file", {"path": name, "kind": "line", "x": "x", "y": "y"})
        assert result.is_error, name
        assert "SECRET" not in _text(result), _text(result)


def test_missing_line_groups_collapse_to_one_series(data_root: Path, tmp_path: Path) -> None:
    result = _call(
        _config(data_root, tmp_path),
        "chart_spec",
        {
            "data": {
                "columns": {"t": [1, 2, 3, 4, 5], "v": [1, 2, 3, 4, 5], "g": [1, None, 2, None, 1]}
            },
            "marks": [{"type": "line", "x": "t", "y": "v", "color": "g"}],
        },
    )
    assert not result.is_error, _text(result)
    names = [trace.get("name") for trace in _view(result)["spec"]["traces"]]
    assert names == ["1", "2", "(missing)"]


def test_column_errors_are_actionable(data_root: Path, tmp_path: Path) -> None:
    config = _config(data_root, tmp_path)
    missing = _call(
        config, "chart_file", {"path": "points.csv", "kind": "line", "x": "x", "y": "nope"}
    )
    assert missing.is_error and "available: x, y, group, when" in _text(missing)
    text_y = _call(
        config, "chart_file", {"path": "points.csv", "kind": "scatter", "x": "x", "y": "group"}
    )
    assert text_y.is_error and "not numeric" in _text(text_y)
    no_y = _call(config, "chart_file", {"path": "points.csv", "kind": "scatter", "x": "x"})
    assert no_y.is_error and "needs a y column" in _text(no_y)


def test_parquet_input(data_root: Path, tmp_path: Path) -> None:
    pa = pytest.importorskip("pyarrow")
    pq = pytest.importorskip("pyarrow.parquet")
    pq.write_table(
        pa.table({"x": np.arange(50.0), "y": np.arange(50.0) ** 2}), data_root / "sq.parquet"
    )
    result = _call(
        _config(data_root, tmp_path),
        "chart_file",
        {"path": "sq.parquet", "kind": "line", "x": "x", "y": "y"},
    )
    assert not result.is_error, _text(result)
    assert result.structured_content["rows"] == 50


def test_arrow_ipc_inputs_read_only_the_referenced_columns(data_root: Path, tmp_path: Path) -> None:
    pa = pytest.importorskip("pyarrow")
    feather = pytest.importorskip("pyarrow.feather")
    table = pa.table({"x": np.arange(20.0), "y": np.arange(20.0) * 3, "other": ["a"] * 20})
    feather.write_feather(table, data_root / "t.feather")
    with (
        pa.OSFile(str(data_root / "s.arrow"), "wb") as sink,
        pa.ipc.new_stream(sink, table.schema) as writer,
    ):
        writer.write_table(table)
    config = _config(data_root, tmp_path)
    for name in ("t.feather", "s.arrow"):
        result = _call(config, "chart_file", {"path": name, "kind": "scatter", "x": "x", "y": "y"})
        assert not result.is_error, (name, _text(result))
        assert result.structured_content["rows"] == 20
    missing = _call(config, "chart_file", {"path": "t.feather", "kind": "line", "x": "x", "y": "z"})
    assert missing.is_error and "available: x, y, other" in _text(missing)


def test_cli_reports_bad_options_on_stderr(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli_main(["mcp", "--root", str(tmp_path / "absent")]) == 2
    captured = capsys.readouterr()
    assert captured.out == "" and "does not exist" in captured.err
    assert cli_main(["mcp", "--root", str(tmp_path), "--inline-budget", "10"]) == 2
