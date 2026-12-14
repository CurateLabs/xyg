from __future__ import annotations

import base64
import hashlib
import importlib.util
import subprocess
import sys
import zipfile
from pathlib import Path
from typing import Optional, Union

import pytest

INIT_PY = """
__version__ = "0.0.1"
_EXPORTS = {"Selection": "._figure"}
__all__ = ["Selection", "__version__"]
def __getattr__(name):
    raise AttributeError(name)
"""
FIGURE_PY = """
from . import marks as _marks
class Figure:
    line = _marks.line
    scatter = _marks.scatter
    def to_html(self): ...
    def to_svg(self): ...
    def to_png(self): ...
"""
MARKS_PY = """
def line(self, x, y): ...
def scatter(self, x, y): ...
def heatmap(self, z): ...
"""
COMPONENTS_PY = """
from typing import Any
class Chart:
    props: dict[str, Any]
    def figure(self): ...
    def to_html(self): ...
    def to_svg(self): ...
    def to_png(self): ...
"""
EXPORT_PY = """
XYG_CHROMIUM = "XYG_CHROMIUM"
def _bundled_js(which): ...
def _json_for_inline_script(value): ...
def _javascript_for_inline_script(source): ...
def html_to_png(html, width, height): ...
def to_png(fig): ...
"""
KERNELS_PY = """
try:
    from . import _native as _impl
except ImportError as err:
    raise ImportError("native core required") from err
BACKEND = "native"
"""
# Shaped like the real minified vite bundles: export aliases in the ESM,
# a `var xy` IIFE namespace in the standalone build.
INDEX_JS = (
    "var C=class{};function r(){}function s(){}function d(){}"
    "var p=`" + ("x" * 1000) + "`;"
    "export{C as ChartView,d as decodeFrame,r as render,s as renderStandalone};"
)
STANDALONE_JS = (
    "var xy=(function(e){var p=`" + ("x" * 1000) + "`;"
    "return e.ChartView=class{},e.decodeFrame=()=>{},e.render=()=>{},"
    "e.renderStandalone=()=>{},e})({});"
)
DEFAULT_METADATA = "\n".join(
    [
        "Metadata-Version: 2.4",
        "Name: xyg",
        "Version: 0.0.1",
        "Requires-Python: >=3.11",
        "Requires-Dist: anywidget>=0.9",
        "Requires-Dist: numpy>=1.24",
    ]
)


def _load_verify_module():
    path = Path(__file__).resolve().parents[1] / "scripts" / "verify_wheel.py"
    spec = importlib.util.spec_from_file_location("verify_wheel", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


verify_wheel = _load_verify_module()


def test_installed_export_probe_is_isolated_and_version_bound(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[list[str]] = []

    def fake_run(args: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
        calls.append(args)
        return subprocess.CompletedProcess(args, 0, stdout="", stderr="")

    monkeypatch.setattr(verify_wheel.subprocess, "run", fake_run)

    verify_wheel.verify_installed_export_surface(Path("/venv/python"), "1.2.3")

    assert len(calls) == 1
    assert calls[0][:3] == ["/venv/python", "-I", "-c"]
    assert calls[0][-1] == "1.2.3"
    probe = calls[0][3]
    assert 'importlib.metadata.version("xyg")' in probe
    assert probe.index('importlib.metadata.version("xyg")') < probe.index("import xyg")


def _record_hash(data: bytes) -> str:
    digest = hashlib.sha256(data).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


def _record_text(
    files: dict[str, bytes],
    record_name: str,
    *,
    omit: Optional[set[str]] = None,
    overrides: Optional[dict[str, tuple[str, str]]] = None,
) -> str:
    omit = omit or set()
    overrides = overrides or {}
    rows: list[str] = []
    for name, data in files.items():
        if name in omit:
            continue
        digest, size = overrides.get(name, (f"sha256={_record_hash(data)}", str(len(data))))
        rows.append(f"{name},{digest},{size}")
    if record_name not in omit:
        rows.append(f"{record_name},,")
    return "\n".join(rows) + "\n"


def _write_wheel(
    path: Path,
    *,
    tag: str = "py3-none-macosx_11_0_arm64",
    root_is_purelib: bool = False,
    native: bool = True,
    metadata: Optional[str] = DEFAULT_METADATA,
    omit: Optional[set[str]] = None,
    extra: Optional[dict[str, bytes]] = None,
    replacements: Optional[dict[str, Union[bytes, str]]] = None,
    record_omit: Optional[set[str]] = None,
    record_overrides: Optional[dict[str, tuple[str, str]]] = None,
    record_override: Optional[str] = None,
) -> None:
    omit = omit or set()
    extra = extra or {}
    replacements = replacements or {}
    files: dict[str, bytes] = {}

    def write(zf: zipfile.ZipFile, name: str, data: bytes | str) -> None:
        data_bytes = data.encode("utf-8") if isinstance(data, str) else data
        zf.writestr(name, data_bytes)
        files[name] = data_bytes

    with zipfile.ZipFile(path, "w") as zf:
        for name in sorted(verify_wheel.REQUIRED_FILES - omit):
            data: bytes | str = replacements.get(name, "")
            if name == "xyg/__init__.py" and name not in replacements:
                data = INIT_PY
            elif name == "xyg/_figure.py" and name not in replacements:
                data = FIGURE_PY
            elif name == "xyg/marks.py" and name not in replacements:
                data = MARKS_PY
            elif name == "xyg/components.py" and name not in replacements:
                data = COMPONENTS_PY
            elif name == "xyg/export.py" and name not in replacements:
                data = EXPORT_PY
            elif name == "xyg/kernels.py" and name not in replacements:
                data = KERNELS_PY
            elif name == "xyg/static/index.js" and name not in replacements:
                data = INDEX_JS
            elif name == "xyg/static/standalone.js" and name not in replacements:
                data = STANDALONE_JS
            elif name == "xyg/static/wasm-worker.js" and name not in replacements:
                data = b"export {};"
            write(zf, name, data)
        if native:
            write(zf, "xyg/_native_lib/libxyg_core.dylib", b"native")
        for name, data in extra.items():
            write(zf, name, data)
        wheel_name = "xyg-0.0.1.dist-info/WHEEL"
        write(
            zf,
            wheel_name,
            (f"Wheel-Version: 1.0\nRoot-Is-Purelib: {str(root_is_purelib).lower()}\nTag: {tag}\n"),
        )
        if metadata is not None:
            write(zf, "xyg-0.0.1.dist-info/METADATA", metadata)
        record_name = "xyg-0.0.1.dist-info/RECORD"
        record_data = (
            record_override
            if record_override is not None
            else _record_text(
                files,
                record_name,
                omit=record_omit,
                overrides=record_overrides,
            )
        )
        zf.writestr(record_name, record_data)


def test_verify_native_wheel_accepts_required_artifact_shape(tmp_path: Path) -> None:
    whl = tmp_path / "xyg-0.0.1-py3-none-macosx_11_0_arm64.whl"
    _write_wheel(whl)

    verify_wheel.verify_wheel(whl, expect_native=True)


def test_verify_pure_wheel_accepts_required_artifact_shape(tmp_path: Path) -> None:
    whl = tmp_path / "xyg-0.0.1-py3-none-any.whl"
    _write_wheel(whl, tag="py3-none-any", root_is_purelib=True, native=False)

    verify_wheel.verify_wheel(whl, expect_native=False)


def test_verify_wheel_accepts_normalized_metadata_spacing(tmp_path: Path) -> None:
    whl = tmp_path / "xyg-0.0.1-py3-none-macosx_11_0_arm64.whl"
    metadata = DEFAULT_METADATA.replace(
        "Requires-Dist: anywidget>=0.9", "Requires-Dist: anywidget >= 0.9"
    ).replace("Requires-Dist: numpy>=1.24", "Requires-Dist: numpy >= 1.24")
    _write_wheel(whl, metadata=metadata)

    verify_wheel.verify_wheel(whl, expect_native=True)


def test_verify_wheel_accepts_the_mcp_extra(tmp_path: Path) -> None:
    # The one optional extra, exactly as hatchling emits it (#1125).
    whl = tmp_path / "xyg-0.0.1-py3-none-macosx_11_0_arm64.whl"
    for requirement in ("mcp<3,>=2.3; extra == 'mcp'", 'mcp >=2.3, <3 ; extra == "mcp"'):
        metadata = DEFAULT_METADATA + f"\nProvides-Extra: mcp\nRequires-Dist: {requirement}"
        _write_wheel(whl, metadata=metadata)
        verify_wheel.verify_wheel(whl, expect_native=True)


def test_verify_wheel_accepts_zero_padded_dependency_floors(tmp_path: Path) -> None:
    whl = tmp_path / "xyg-0.0.1-py3-none-macosx_11_0_arm64.whl"
    metadata = DEFAULT_METADATA.replace("anywidget>=0.9", "anywidget>=0.9.0").replace(
        "numpy>=1.24", "numpy>=1.24.0"
    )
    _write_wheel(whl, metadata=metadata)

    verify_wheel.verify_wheel(whl, expect_native=True)


def test_verify_native_wheel_rejects_filename_tag_mismatch(tmp_path: Path) -> None:
    whl = tmp_path / "xyg-0.0.1-py3-none-any.whl"
    _write_wheel(whl, tag="py3-none-macosx_11_0_arm64")

    with pytest.raises(AssertionError, match="filename tag"):
        verify_wheel.verify_wheel(whl, expect_native=True)


def test_verify_pure_wheel_rejects_filename_tag_mismatch(tmp_path: Path) -> None:
    whl = tmp_path / "xyg-0.0.1-py3-none-macosx_11_0_arm64.whl"
    _write_wheel(whl, tag="py3-none-any", root_is_purelib=True, native=False)

    with pytest.raises(AssertionError, match="filename tag"):
        verify_wheel.verify_wheel(whl, expect_native=False)


def test_verify_wheel_rejects_missing_metadata_file(tmp_path: Path) -> None:
    whl = tmp_path / "xyg-0.0.1-py3-none-macosx_11_0_arm64.whl"
    _write_wheel(whl, metadata=None)

    with pytest.raises(AssertionError, match="METADATA"):
        verify_wheel.verify_wheel(whl, expect_native=True)


@pytest.mark.parametrize(
    ("metadata", "match"),
    [
        (
            DEFAULT_METADATA.replace("Name: xyg", "Name: othercharts"),
            "Name: xyg",
        ),
        (
            DEFAULT_METADATA.replace("Version: 0.0.1", "Version: 0.2.0"),
            "Version: 0.0.1",
        ),
        (
            DEFAULT_METADATA.replace("Requires-Python: >=3.11", "Requires-Python: >=3.10"),
            r"Requires-Python: >=3\.11",
        ),
        (
            DEFAULT_METADATA.replace("Requires-Dist: anywidget>=0.9", ""),
            r"anywidget>=0\.9",
        ),
        (
            DEFAULT_METADATA.replace("Requires-Dist: numpy>=1.24", "Requires-Dist: numpy>=1.20"),
            r"numpy>=1\.24",
        ),
        (
            DEFAULT_METADATA.replace(
                "Requires-Dist: anywidget>=0.9", "Requires-Dist: anywidget>=999"
            ),
            r"anywidget>=0\.9",
        ),
        (
            DEFAULT_METADATA.replace("Requires-Dist: numpy>=1.24", "Requires-Dist: numpy>=999"),
            r"numpy>=1\.24",
        ),
        (
            DEFAULT_METADATA.replace(
                "Requires-Dist: anywidget>=0.9",
                "Requires-Dist: anywidget>=\u0660.\u0669",
            ),
            r"anywidget>=0\.9",
        ),
        (
            DEFAULT_METADATA.replace(
                "Requires-Dist: numpy>=1.24",
                "Requires-Dist: numpy>=\u0661.\u0662\u0664",
            ),
            r"numpy>=1\.24",
        ),
        (
            DEFAULT_METADATA.replace(
                "Requires-Dist: anywidget>=0.9", "Requires-Dist: anywidget>=0.9.dev0"
            ),
            r"anywidget>=0\.9",
        ),
        (
            DEFAULT_METADATA.replace(
                "Requires-Dist: numpy>=1.24", "Requires-Dist: numpy>=1.24.dev0"
            ),
            r"numpy>=1\.24",
        ),
        (
            DEFAULT_METADATA.replace(
                "Requires-Dist: anywidget>=0.9", "Requires-Dist: anywidget[dev]>=0.9"
            ),
            r"anywidget>=0\.9",
        ),
        (
            DEFAULT_METADATA.replace(
                "Requires-Dist: numpy>=1.24", "Requires-Dist: numpy[typing]>=1.24"
            ),
            r"numpy>=1\.24",
        ),
        (
            DEFAULT_METADATA + "\nRequires-Dist: numpy<2",
            "exactly one requirement",
        ),
        (
            DEFAULT_METADATA.replace("Requires-Dist: numpy>=1.24", "Requires-Dist: numpy>=1.24,<3"),
            "with no conflicts",
        ),
        (
            DEFAULT_METADATA + "\nRequires-Dist: reflex>=0.9.6; extra == 'reflex'",
            "only XYG base dependencies",
        ),
        (DEFAULT_METADATA + "\nRequires-Dist: streamlit>=1.56", "only XYG base dependencies"),
        (DEFAULT_METADATA + "\nProvides-Extra: reflex", "no Provides-Extra"),
        (
            DEFAULT_METADATA
            + "\nProvides-Extra: mcp\nRequires-Dist: starlette>=0.36; extra == 'mcp'",
            "only XYG base dependencies",
        ),
        (
            DEFAULT_METADATA + "\nRequires-Dist: mcp<3,>=2.3",
            "only XYG base dependencies",
        ),
        (
            DEFAULT_METADATA
            + "\nRequires-Dist: mcp<3,>=2.3; extra == 'mcp' and python_version < '3.12'",
            "only XYG base dependencies",
        ),
        (
            DEFAULT_METADATA + "\nProvides-Extra: mcp\nRequires-Dist: mcp; extra == 'mcp'",
            "only XYG base dependencies",
        ),
        (
            DEFAULT_METADATA
            + "\nProvides-Extra: mcp\nRequires-Dist: mcp[cli,ws]<3,>=2.3; extra == 'mcp'",
            "only XYG base dependencies",
        ),
        (
            DEFAULT_METADATA + "\nProvides-Extra: mcp\nRequires-Dist: mcp<3,>=2.0; extra == 'mcp'",
            "only XYG base dependencies",
        ),
        (
            DEFAULT_METADATA + "\nProvides-Extra: mcp\nRequires-Dist: mcp>=2.3; extra == 'mcp'",
            "only XYG base dependencies",
        ),
        (
            DEFAULT_METADATA + "\nProvides-Extra: mcp\nRequires-Dist: mcp<3,>=2.3; extra == 'cli'",
            "only XYG base dependencies",
        ),
        (
            DEFAULT_METADATA
            + "\nRequires-Dist: plotly>=5; extra == 'bench'\nProvides-Extra: bench",
            "only XYG base dependencies",
        ),
    ],
)
def test_verify_wheel_rejects_invalid_metadata(tmp_path: Path, metadata: str, match: str) -> None:
    whl = tmp_path / "xyg-0.0.1-py3-none-macosx_11_0_arm64.whl"
    _write_wheel(whl, metadata=metadata)

    with pytest.raises(AssertionError, match=match):
        verify_wheel.verify_wheel(whl, expect_native=True)


def test_verify_wheel_rejects_missing_type_marker(tmp_path: Path) -> None:
    whl = tmp_path / "xyg-0.0.1-py3-none-macosx_11_0_arm64.whl"
    _write_wheel(whl, omit={"xyg/py.typed"})

    with pytest.raises(AssertionError, match="py\\.typed"):
        verify_wheel.verify_wheel(whl, expect_native=True)


def test_verify_wheel_rejects_partial_type_marker(tmp_path: Path) -> None:
    whl = tmp_path / "xyg-0.0.1-py3-none-macosx_11_0_arm64.whl"
    _write_wheel(whl, replacements={"xyg/py.typed": "partial\n"})

    with pytest.raises(AssertionError, match="full-package PEP 561 marker"):
        verify_wheel.verify_wheel(whl, expect_native=True)


def test_verify_wheel_rejects_corrupt_python_module(tmp_path: Path) -> None:
    whl = tmp_path / "xyg-0.0.1-py3-none-macosx_11_0_arm64.whl"
    _write_wheel(whl, replacements={"xyg/__init__.py": ""})

    with pytest.raises(AssertionError, match=r"__init__\.py"):
        verify_wheel.verify_wheel(whl, expect_native=True)


def test_verify_wheel_rejects_stale_figure_export_surface(tmp_path: Path) -> None:
    whl = tmp_path / "xyg-0.0.1-py3-none-macosx_11_0_arm64.whl"
    _write_wheel(
        whl,
        replacements={
            "xyg/_figure.py": """
from . import marks as _marks
class Figure:
    line = _marks.line
    scatter = _marks.scatter
    def to_html(self): ...
    def to_svg(self): ...
"""
        },
    )

    with pytest.raises(AssertionError, match=r"figure\.py.*to_png"):
        verify_wheel.verify_wheel(whl, expect_native=True)


def test_verify_wheel_rejects_stale_marks_export_surface(tmp_path: Path) -> None:
    whl = tmp_path / "xyg-0.0.1-py3-none-macosx_11_0_arm64.whl"
    _write_wheel(
        whl,
        replacements={
            "xyg/marks.py": """
def line(self, x, y): ...
"""
        },
    )

    with pytest.raises(AssertionError, match=r"marks\.py"):
        verify_wheel.verify_wheel(whl, expect_native=True)


def test_verify_wheel_rejects_stale_component_export_surface(tmp_path: Path) -> None:
    whl = tmp_path / "xyg-0.0.1-py3-none-macosx_11_0_arm64.whl"
    _write_wheel(
        whl,
        replacements={
            "xyg/components.py": """
from typing import Any
class Chart:
    props: dict[str, Any]
    def figure(self): ...
    def to_html(self): ...
    def to_svg(self): ...
"""
        },
    )

    with pytest.raises(AssertionError, match=r"components\.py.*to_png"):
        verify_wheel.verify_wheel(whl, expect_native=True)


def test_verify_wheel_accepts_export_methods_bound_from_internal_module(tmp_path: Path) -> None:
    whl = tmp_path / "xyg-0.0.1-py3-none-macosx_11_0_arm64.whl"
    _write_wheel(
        whl,
        replacements={
            "xyg/_figure.py": """
from . import marks as _marks
from . import _figure_export as _export
class Figure:
    line = _marks.line
    scatter = _marks.scatter
    to_html = _export.to_html
    to_svg = _export.to_svg
    to_png = _export.to_png
""",
            "xyg/_figure_export.py": """
def to_html(self): ...
def to_svg(self): ...
def to_png(self): ...
""",
        },
    )

    verify_wheel.verify_wheel(whl, expect_native=True)


def test_verify_wheel_rejects_stale_html_export_safety_surface(tmp_path: Path) -> None:
    whl = tmp_path / "xyg-0.0.1-py3-none-macosx_11_0_arm64.whl"
    _write_wheel(
        whl,
        replacements={
            "xyg/export.py": """
XYG_CHROMIUM = "XYG_CHROMIUM"
def _json_for_inline_script(value): ...
def html_to_png(html, width, height): ...
def to_png(fig): ...
"""
        },
    )

    with pytest.raises(AssertionError, match=r"export\.py.*_bundled_js"):
        verify_wheel.verify_wheel(whl, expect_native=True)


def test_verify_wheel_rejects_missing_static_bundle(tmp_path: Path) -> None:
    whl = tmp_path / "xyg-0.0.1-py3-none-macosx_11_0_arm64.whl"
    _write_wheel(whl, omit={"xyg/static/standalone.js"})

    with pytest.raises(AssertionError, match="required package files"):
        verify_wheel.verify_wheel(whl, expect_native=True)


def test_verify_wheel_rejects_corrupt_static_bundle(tmp_path: Path) -> None:
    whl = tmp_path / "xyg-0.0.1-py3-none-macosx_11_0_arm64.whl"
    _write_wheel(whl, replacements={"xyg/static/standalone.js": "not the client"})

    with pytest.raises(AssertionError, match=r"standalone\.js"):
        verify_wheel.verify_wheel(whl, expect_native=True)


def test_verify_wheel_rejects_unexpected_native_artifact(tmp_path: Path) -> None:
    whl = tmp_path / "xyg-0.0.1-py3-none-macosx_11_0_arm64.whl"
    _write_wheel(whl, extra={"xyg/bad_extension.so": b"native"})

    with pytest.raises(AssertionError, match="unexpected native artifacts"):
        verify_wheel.verify_wheel(whl, expect_native=True)


@pytest.mark.parametrize(
    "extra_name",
    [
        "spec/api/api-examples.md",
        "tests/test_view_state.py",
        "benchmarks/bench_vs.py",
        "examples/reflex/xy_reflex_demo/xy_reflex_demo.py",
    ],
)
def test_verify_wheel_rejects_sdist_only_files(tmp_path: Path, extra_name: str) -> None:
    whl = tmp_path / "xyg-0.0.1-py3-none-macosx_11_0_arm64.whl"
    _write_wheel(whl, extra={extra_name: b"sdist only"})

    with pytest.raises(AssertionError, match="sdist only"):
        verify_wheel.verify_wheel(whl, expect_native=True)


def test_verify_pure_wheel_rejects_native_library(tmp_path: Path) -> None:
    whl = tmp_path / "xyg-0.0.1-py3-none-any.whl"
    _write_wheel(whl, tag="py3-none-any", root_is_purelib=True, native=True)

    with pytest.raises(AssertionError, match="must not contain native libs"):
        verify_wheel.verify_wheel(whl, expect_native=False)


def test_verify_wheel_rejects_missing_record(tmp_path: Path) -> None:
    whl = tmp_path / "xyg-0.0.1-py3-none-macosx_11_0_arm64.whl"
    _write_wheel(whl)
    with zipfile.ZipFile(whl) as zf:
        entries = [
            (info.filename, zf.read(info.filename))
            for info in zf.infolist()
            if not info.filename.endswith(".dist-info/RECORD")
        ]
    with zipfile.ZipFile(whl, "w") as zf:
        for filename, data in entries:
            zf.writestr(filename, data)

    with pytest.raises(AssertionError, match="RECORD"):
        verify_wheel.verify_wheel(whl, expect_native=True)


def test_verify_wheel_rejects_empty_record(tmp_path: Path) -> None:
    whl = tmp_path / "xyg-0.0.1-py3-none-macosx_11_0_arm64.whl"
    _write_wheel(whl, record_override="")

    with pytest.raises(AssertionError, match="does not list archive files"):
        verify_wheel.verify_wheel(whl, expect_native=True)


def test_verify_wheel_rejects_incomplete_record(tmp_path: Path) -> None:
    whl = tmp_path / "xyg-0.0.1-py3-none-macosx_11_0_arm64.whl"
    _write_wheel(whl, record_omit={"xyg/widget.py"})

    with pytest.raises(AssertionError, match="does not match archive files"):
        verify_wheel.verify_wheel(whl, expect_native=True)


def test_verify_wheel_rejects_record_hash_mismatch(tmp_path: Path) -> None:
    whl = tmp_path / "xyg-0.0.1-py3-none-macosx_11_0_arm64.whl"
    _write_wheel(whl, record_overrides={"xyg/widget.py": ("sha256=bad", "6559")})

    with pytest.raises(AssertionError, match="hash mismatch"):
        verify_wheel.verify_wheel(whl, expect_native=True)


def test_verify_wheel_rejects_record_size_mismatch(tmp_path: Path) -> None:
    whl = tmp_path / "xyg-0.0.1-py3-none-macosx_11_0_arm64.whl"
    init_hash = f"sha256={_record_hash(INIT_PY.encode('utf-8'))}"
    _write_wheel(whl, record_overrides={"xyg/__init__.py": (init_hash, "1")})

    with pytest.raises(AssertionError, match="size mismatch"):
        verify_wheel.verify_wheel(whl, expect_native=True)


def test_verify_wheel_rejects_duplicate_archive_entries(tmp_path: Path) -> None:
    whl = tmp_path / "xyg-0.0.1-py3-none-macosx_11_0_arm64.whl"
    with pytest.warns(UserWarning, match="Duplicate name"):
        _write_wheel(whl, extra={"xyg/widget.py": b"duplicate"})

    with pytest.raises(AssertionError, match="duplicate archive entries"):
        verify_wheel.verify_wheel(whl, expect_native=True)


def _wasm_members(*, tamper: bool = False) -> dict[str, bytes]:
    wasm = b"\0asm\x01\0\0\0fixture"
    digest = hashlib.sha256(wasm).hexdigest()
    meta = f'{{"sha256": "{"0" * 64 if tamper else digest}", "bytes": {len(wasm)}}}'
    return {
        "xyg/static/xyg-wasm.wasm": wasm,
        "xyg/static/xyg-wasm-inline.js": (
            f'globalThis.__xygInlineWasm={{sha256:"{digest}",base64:"{base64.b64encode(wasm).decode()}",'
            'classicWorkerSource:"x"};\n'
        ).encode(),
        "xyg/static/xyg-wasm.manifest.json": meta.encode(),
    }


def test_verify_wheel_require_wasm_accepts_verified_assets(tmp_path: Path) -> None:
    whl = tmp_path / "xyg-0.0.1-py3-none-macosx_11_0_arm64.whl"
    _write_wheel(whl, extra=_wasm_members())

    verify_wheel.verify_wheel(whl, expect_native=True, require_wasm=True)


def test_verify_wheel_require_wasm_rejects_missing_and_stale_assets(tmp_path: Path) -> None:
    """A wheel built without the single WASM producer step must not pass (#1005)."""
    whl = tmp_path / "xyg-0.0.1-py3-none-macosx_11_0_arm64.whl"
    _write_wheel(whl)
    verify_wheel.verify_wheel(whl, expect_native=True)  # not required: unchanged behaviour
    with pytest.raises(AssertionError, match=r"xyg/static: missing xyg-wasm\.wasm"):
        verify_wheel.verify_wheel(whl, expect_native=True, require_wasm=True)

    stale = tmp_path / "stale" / "xyg-0.0.1-py3-none-macosx_11_0_arm64.whl"
    stale.parent.mkdir()
    _write_wheel(stale, extra=_wasm_members(tamper=True))
    with pytest.raises(AssertionError, match="does not match its manifest"):
        verify_wheel.verify_wheel(stale, expect_native=True, require_wasm=True)


@pytest.mark.parametrize("name", ["reflex_xy/__init__.py", "reflex_xy/assets/XYChart.jsx"])
def test_verify_wheel_rejects_retired_reflex_package(tmp_path: Path, name: str) -> None:
    whl = tmp_path / "xyg-0.0.1-py3-none-macosx_11_0_arm64.whl"
    _write_wheel(whl, extra={name: b"retired adapter"})
    with pytest.raises(AssertionError, match="non-package"):
        verify_wheel.verify_wheel(whl, expect_native=True)
