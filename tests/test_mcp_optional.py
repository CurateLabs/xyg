"""The MCP server stays an optional extra (#1125): no SDK import from the core,
and a clear install hint when ``xyg mcp`` runs without it. Runs with or
without the ``mcp`` package installed."""

from __future__ import annotations

import subprocess
import sys


def _run(code: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=False)


def test_core_import_does_not_load_the_mcp_sdk() -> None:
    out = _run(
        "import sys, xyg, xyg.components, xyg.export, xyg._cli\n"
        "print('mcp' in sys.modules, 'xyg.mcp' in sys.modules)"
    )
    assert out.returncode == 0, out.stderr
    assert out.stdout.split() == ["False", "False"]


def test_xyg_mcp_without_the_extra_prints_an_install_hint() -> None:
    # A None entry makes `import mcp` raise ImportError, as if not installed.
    out = _run(
        "import sys\n"
        "sys.modules['mcp'] = None\n"
        "import tempfile\n"
        "from xyg._cli import main\n"
        "raise SystemExit(main(['mcp', '--root', tempfile.gettempdir()]))"
    )
    assert out.returncode == 2
    assert out.stdout == ""
    assert 'pip install "xyg[mcp]"' in out.stderr


def test_xyg_without_a_command_prints_help() -> None:
    out = _run("from xyg._cli import main\nraise SystemExit(main([]))")
    assert out.returncode == 0 and "mcp" in out.stdout


def test_xyg_mcp_package_imports_without_the_sdk() -> None:
    out = _run(
        "import sys\n"
        "sys.modules['mcp'] = None\n"
        "import tempfile, xyg.mcp\n"
        "xyg.mcp.ServerConfig.from_options(roots=[tempfile.gettempdir()])\n"
        "try:\n"
        "    xyg.mcp.require_sdk()\n"
        "except ImportError as exc:\n"
        "    print('hint', 'xyg[mcp]' in str(exc))\n"
    )
    assert out.returncode == 0, out.stderr
    assert out.stdout.split() == ["hint", "True"]
    plain = _run("import sys, xyg.mcp; print('mcp' in sys.modules)")
    assert plain.returncode == 0, plain.stderr
    assert plain.stdout.split() == ["False"]


def test_xyg_mcp_requires_an_explicit_root() -> None:
    out = _run("from xyg._cli import main\nraise SystemExit(main(['mcp']))")
    assert out.returncode == 2
    assert out.stdout == "" and "--root" in out.stderr
