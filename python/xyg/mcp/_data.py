"""Local data access for the MCP tools: path policy and table loading.

Every path a model names is resolved (symlinks included) and must land on a
regular file inside one of the configured roots, with an allowed suffix and
under the size limit. Errors name the problem in words a chat user can act on;
they never echo file contents.
"""

from __future__ import annotations

import csv
import math
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any

import numpy as np

from ._config import ServerConfig

CSV_SUFFIXES = {".csv": ",", ".tsv": "\t"}
ARROW_SUFFIXES = {".parquet", ".pq", ".arrow", ".feather", ".ipc"}
SUPPORTED_SUFFIXES = tuple(sorted({*CSV_SUFFIXES, *ARROW_SUFFIXES}))
_MISSING = frozenset({"", "na", "n/a", "nan", "null", "none", "-"})
_MAX_PATH_CHARS = 4096

Table = dict[str, np.ndarray]


class DataError(ValueError):
    """A data request the server refuses, with a user-facing reason."""


def resolve_data_path(raw: object, config: ServerConfig) -> Path:
    """Resolve a model-supplied path to an allowed, readable data file."""
    if not isinstance(raw, str) or not raw.strip():
        raise DataError("path must be a non-empty string")
    if len(raw) > _MAX_PATH_CHARS or "\x00" in raw:
        raise DataError("path is not a valid file path")
    candidate = Path(raw.strip()).expanduser()
    if not candidate.is_absolute():
        candidate = config.roots[0] / candidate
    try:
        resolved = candidate.resolve(strict=True)
    except FileNotFoundError as exc:
        raise DataError(f"file not found: {raw}") from exc
    except (OSError, RuntimeError) as exc:
        raise DataError(f"cannot resolve path: {raw}") from exc
    if not any(resolved.is_relative_to(root) for root in config.roots):
        allowed = ", ".join(str(root) for root in config.roots)
        raise DataError(
            f"{raw} is outside the allowed data roots ({allowed}); "
            "start the server with --root to allow another directory"
        )
    if not resolved.is_file():
        raise DataError(f"{raw} is not a regular file")
    suffix = resolved.suffix.lower()
    if suffix not in SUPPORTED_SUFFIXES:
        raise DataError(
            f"unsupported file type {suffix or '(none)'}; supported: {', '.join(SUPPORTED_SUFFIXES)}"
        )
    size = resolved.stat().st_size
    if size > config.max_file_bytes:
        raise DataError(
            f"{raw} is {size / 2**20:.1f} MB, above the {config.max_file_bytes / 2**20:.0f} MB "
            "limit; start the server with a larger --max-file-mb"
        )
    return resolved


def load_columns(
    path: Path, required: Sequence[str], optional: Sequence[str], config: ServerConfig
) -> tuple[Table, int]:
    """Read only the referenced columns of a validated data file.

    ``required`` names must exist; ``optional`` names (a color that may be a
    column or a CSS color) are read only when present. Returns the columns and
    the row count. CSV/TSV use the standard library; Parquet/Arrow need the
    optional ``pyarrow`` package.
    """
    required = list(dict.fromkeys(required))
    optional = [name for name in dict.fromkeys(optional) if name not in required]
    suffix = path.suffix.lower()
    if suffix in CSV_SUFFIXES:
        return _load_csv(path, required, optional, CSV_SUFFIXES[suffix], config)
    return _load_arrow(path, required, optional, suffix, config)


def _missing_columns(wanted: Iterable[str], available: Sequence[str]) -> None:
    missing = [name for name in wanted if name not in available]
    if missing:
        shown = ", ".join(available[:50]) + (" ..." if len(available) > 50 else "")
        raise DataError(f"unknown column(s) {', '.join(missing)}; available: {shown}")


def _load_csv(
    path: Path, required: list[str], optional: list[str], delimiter: str, config: ServerConfig
) -> tuple[Table, int]:
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.reader(handle, delimiter=delimiter)
        try:
            header = [name.strip() for name in next(reader)]
        except StopIteration as exc:
            raise DataError(f"{path.name} is empty") from exc
        except (csv.Error, UnicodeDecodeError) as exc:
            raise DataError(f"{path.name} is not readable as UTF-8 delimited text") from exc
        _missing_columns(required, header)
        wanted = required + [name for name in optional if name in header]
        index = {name: header.index(name) for name in wanted}
        cells: dict[str, list[str]] = {name: [] for name in wanted}
        rows = 0
        try:
            for record in reader:
                if not record:
                    continue
                rows += 1
                if rows > config.max_table_rows:
                    raise DataError(f"{path.name} has more than {config.max_table_rows} rows")
                for name, position in index.items():
                    cells[name].append(record[position] if position < len(record) else "")
        except (csv.Error, UnicodeDecodeError) as exc:
            raise DataError(f"{path.name} line {reader.line_num}: {exc}") from exc
    return {name: column_array(values) for name, values in cells.items()}, rows


def _load_arrow(
    path: Path, required: list[str], optional: list[str], suffix: str, config: ServerConfig
) -> tuple[Table, int]:
    try:
        import pyarrow as pa  # noqa: PLC0415  # optional input format
    except ImportError as exc:
        raise DataError(
            f"reading {suffix} files needs the optional pyarrow package (pip install pyarrow)"
        ) from exc
    try:
        if suffix in {".parquet", ".pq"}:
            import pyarrow.parquet as pq  # noqa: PLC0415

            parquet = pq.ParquetFile(path)
            names = parquet.schema_arrow.names
            _missing_columns(required, names)
            wanted = required + [name for name in optional if name in names]
            if parquet.metadata.num_rows > config.max_table_rows:
                raise DataError(f"{path.name} has more than {config.max_table_rows} rows")
            table = parquet.read(columns=wanted)
        else:
            import pyarrow.feather as feather  # noqa: PLC0415

            table = feather.read_table(path, columns=None, memory_map=True)
            _missing_columns(required, table.column_names)
            wanted = required + [name for name in optional if name in table.column_names]
            if table.num_rows > config.max_table_rows:
                raise DataError(f"{path.name} has more than {config.max_table_rows} rows")
            table = table.select(wanted)
    except DataError:
        raise
    except (OSError, pa.ArrowException) as exc:
        raise DataError(f"{path.name} is not a readable {suffix} file: {exc}") from exc
    out: Table = {}
    for name in wanted:
        column = table.column(name)
        kind = column.type
        if pa.types.is_integer(kind) or pa.types.is_floating(kind) or pa.types.is_boolean(kind):
            out[name] = column.to_numpy(zero_copy_only=False).astype(np.float64)
        elif pa.types.is_timestamp(kind) or pa.types.is_date(kind):
            out[name] = column.to_numpy(zero_copy_only=False).astype("datetime64[ns]")
        else:
            out[name] = column_array(
                ["" if value is None else str(value) for value in column.to_pylist()]
            )
    return out, table.num_rows


def column_array(values: Sequence[Any]) -> np.ndarray:
    """Type one column: float64 when every present value is numeric, then
    ISO datetimes, else strings. Missing cells become NaN / NaT / ""."""
    present = []
    for value in values:
        if value is None or (isinstance(value, float) and math.isnan(value)):
            continue
        if isinstance(value, str) and value.strip().lower() in _MISSING:
            continue
        present.append(value)
    if all(isinstance(value, (int, float)) and not isinstance(value, bool) for value in present):
        return _finite(
            [
                float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else np.nan
                for v in values
            ]
        )
    texts = ["" if value is None else str(value).strip() for value in values]
    missing = [text.lower() in _MISSING for text in texts]
    try:
        return _finite([np.nan if m else float(t) for t, m in zip(texts, missing, strict=True)])
    except ValueError:
        pass
    if present and all(
        _looks_like_date(text) for text, m in zip(texts, missing, strict=True) if not m
    ):
        try:
            return np.array(
                ["NaT" if m else t for t, m in zip(texts, missing, strict=True)],
                dtype="datetime64[ns]",
            )
        except ValueError:
            pass
    return np.array(["" if m else t for t, m in zip(texts, missing, strict=True)], dtype=str)


def _finite(values: list[float]) -> np.ndarray:
    """float64 column with infinities treated as missing (NaN never paints, §19)."""
    array = np.array(values, dtype=np.float64)
    array[~np.isfinite(array)] = np.nan
    return array


def _looks_like_date(text: str) -> bool:
    return len(text) >= 8 and text[:4].isdigit() and text[4] == "-"


def inline_table(columns: object, config: ServerConfig) -> tuple[Table, int]:
    """Validate a chart_spec's inline ``columns`` mapping."""
    if not isinstance(columns, Mapping) or not columns:
        raise DataError("data.columns must be an object mapping column names to value lists")
    total = 0
    lengths = set()
    out: Table = {}
    for name, values in columns.items():
        if not isinstance(name, str) or not name:
            raise DataError("column names must be non-empty strings")
        if not isinstance(values, list):
            raise DataError(f"column {name!r} must be a list of values")
        for value in values:
            if value is not None and not isinstance(value, (str, int, float)):
                raise DataError(f"column {name!r} may hold only numbers, strings, or null")
        total += len(values)
        if total > config.max_inline_values:
            raise DataError(
                f"inline data is limited to {config.max_inline_values} values; "
                "save larger data to a CSV/Parquet file and pass its path"
            )
        lengths.add(len(values))
        out[name] = column_array(values)
    if len(lengths) != 1:
        raise DataError("inline columns must all have the same length")
    rows = lengths.pop()
    if rows == 0:
        raise DataError("inline columns are empty")
    return out, rows
