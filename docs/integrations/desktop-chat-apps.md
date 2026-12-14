---
title: Desktop Chat Apps (MCP)
description: Show interactive XYG charts of local files inside Claude Desktop and ChatGPT Desktop with the local xyg mcp server.
---

# Desktop Chat Apps (MCP)

`xyg mcp` is a local [Model Context Protocol](https://modelcontextprotocol.io)
server. A desktop chat app starts it on your computer, and the assistant can
then chart CSV, TSV, Parquet, and Arrow files from the folders you name with
`--root`. XYG hosts nothing and files are read and compiled on your machine.
Each tool result goes to your chat app, which may send it to its model
provider. A result includes a summary with the file name, row count and column
names, the chart's data, and a preview image. Only allow folders whose
contents you are willing to share that way.

Each chart result contains:

- an interactive chart shown inline, in apps that support
  [MCP Apps](https://modelcontextprotocol.io/extensions/apps/overview);
- a preview image, for apps that show only text and images;
- the path of a saved standalone HTML file with the full chart.

**Status:** new and not yet verified inside Claude Desktop or ChatGPT
Desktop. Rendering has been tested against the MCP Apps protocol in a sandboxed
browser frame. Whether axis tick labels appear depends on whether the app's
frame allows WebAssembly (see [Limits](#limits)). `xyg mcp` ships in the first
release after this page; until then, run it from a source checkout (below).

## Install

The server needs the optional `mcp` extra. With [uv](https://docs.astral.sh/uv/)
no separate install step is needed:

~~~bash
uvx --from "xyg[mcp]" xyg mcp --root ~/data
~~~

Or install it into an environment with `pip install "xyg[mcp]"` and run
`xyg mcp --root ~/data`. From a source checkout, use
`uv run --directory /path/to/xyg --extra mcp xyg mcp --root ~/data`.

Options:

| Option | Default | Meaning |
| --- | --- | --- |
| `--root DIR` | required | Absolute path of a folder the tools may read (`~` works). Repeat for several. File paths given relative resolve against the first. Filesystem roots and network paths are refused. |
| `--allow-hidden` | off | Also allow hidden files and folders (names starting with `.`) inside a root. |
| `--output-dir DIR` | `~/.cache/xyg/mcp` | Saved HTML charts go to its `charts` subfolder. A `charts` folder the server creates is made readable only by you; choose a private folder here, since an existing output folder keeps its permissions. |
| `--keep-html N` | `50` | Saved charts kept; older charts in that `charts` subfolder are deleted. Nothing else is touched, and a `charts` folder that existed before the server created it is never pruned. |
| `--max-file-mb MB` | `256` | Largest file a tool reads. |
| `--inline-budget CHARS` | `120000` | Largest result that carries chart data inline. Larger charts load in chunks. |

Choose a narrow `--root`, such as a data folder, rather than your home
directory. A chart request can come from text the assistant read, such as a
web page or document, so any file the server can read could end up in a
result.

## Claude Desktop

Open **Settings → Developer → Edit Config** and add the server to
`claude_desktop_config.json`, then restart Claude Desktop:

~~~json
{
  "mcpServers": {
    "xyg": {
      "command": "uvx",
      "args": ["--from", "xyg[mcp]", "xyg", "mcp", "--root", "/Users/you/data"]
    }
  }
}
~~~

On Windows use a path such as `"C:\\Users\\you\\data"`. If Claude Desktop
cannot find `uvx`, give its full path (`which uvx` or `where uvx`).

Then ask, for example: "Plot `sales.csv` as a line chart of `date` vs
`revenue`, colored by `region`." Allow the tool and the app display when asked.

## ChatGPT Desktop

ChatGPT Desktop reads local MCP servers from its Codex configuration,
`~/.codex/config.toml`:

~~~toml
[mcp_servers.xyg]
command = "uvx"
args = ["--from", "xyg[mcp]", "xyg", "mcp", "--root", "/Users/you/data"]
~~~

This route is **unverified**: it has not been tested with ChatGPT Desktop.
Reports say local servers configured this way appear in Codex sessions but may
not appear in ordinary chats. If the tools are missing, use Codex or Claude
Desktop.

## Tools

`chart_file` charts one file:

| Argument | Required | Meaning |
| --- | --- | --- |
| `path` | yes | File inside an allowed root (hidden names refused unless `--allow-hidden`) |
| `kind` | yes | `scatter`, `line`, `area`, `bar`, `histogram`, or `density` |
| `x` | yes | X column (histogram: the values) |
| `y` | except histogram | Y column |
| `color` | no | A column (categories or a colormap; line/area split into series) or a CSS color |
| `title`, `x_label`, `y_label` | no | Text; axis labels default to the column names |
| `bins` | no | Histogram bin count, 1–1000 |

`chart_spec` takes a small description with several marks:

~~~json
{
  "data": {"path": "measurements.csv"},
  "marks": [
    {"type": "line", "x": "t", "y": "mean", "name": "mean"},
    {"type": "scatter", "x": "t", "y": "value", "color": "#888"}
  ],
  "title": "Measurements",
  "height": 360
}
~~~

`data` may instead be `{"columns": {"name": [values]}}` for up to 20,000 inline
values; larger data should be saved to a file. Use `density` for scatter data
with very many points.

## Limits

- The inline chart is a [static page](/docs/xy/guides/static-html-vs-live-hosts/):
  pan, zoom, hover, legend, and selection work; there are no Python callbacks
  and no re-decimation on zoom.
- Axis tick labels and density zoom refinement use WebAssembly. If the chat
  app's frame does not allow it, the chart appears without tick labels. The
  saved HTML file always has them in a normal browser.
- Results are kept under about 120,000 characters, because Claude stops
  passing larger results to the app. Larger charts stream to the view in
  chunks, and the preview image is dropped first when space runs out.
- Modebar downloads may do nothing inside the app frame
  ([#1124](https://github.com/CurateLabs/xyg/issues/1124)); open the saved HTML
  instead.
- Only stdio is supported. A self-hosted HTTP mode for ChatGPT on the web and a
  one-click Claude Desktop bundle are future work.

## Related

- [Static HTML vs Live Hosts](/docs/xy/guides/static-html-vs-live-hosts/)
- [Display and Export](/docs/xy/guides/display-and-export/)
- [Serving, CSP, and Offline Use](/docs/xy/guides/serving-csp-and-offline-use/)
