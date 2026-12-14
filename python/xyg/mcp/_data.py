"""Local data access for the MCP tools: path policy and table loading.

A model-supplied path is resolved (symlinks included) and must lie inside one
of the configured roots *before* the server reveals whether it exists. Hidden
names (a component starting with ``.``) under a root are refused unless the
server runs with ``--allow-hidden``. The file is then opened once, without
following a final symlink, and its identity is compared with the checked one,
so a swap between check and read is refused. Errors name the problem in words a
chat user can act on; they never echo file contents.
"""

from __future__ import annotations

import csv
import io
import math
import os
import stat
from array import array
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path, PureWindowsPath
from typing import Any, BinaryIO, Optional

import numpy as np

from ._config import ServerConfig

CSV_SUFFIXES = {".csv": ",", ".tsv": "\t"}
ARROW_SUFFIXES = {".parquet", ".pq", ".arrow", ".feather", ".ipc"}
SUPPORTED_SUFFIXES = tuple(sorted({*CSV_SUFFIXES, *ARROW_SUFFIXES}))
_MISSING = frozenset({"", "na", "n/a", "nan", "null", "none", "-"})
_MAX_PATH_CHARS = 4096
_MAX_LISTED_COLUMNS = 30

Table = dict[str, np.ndarray]


class DataError(ValueError):
    """A data request the server refuses, with a user-facing reason."""


@dataclass(frozen=True)
class DataFile:
    """A checked data file: its resolved path and the identity that was checked."""

    path: Path
    device: int
    inode: int
    size: int


def refuse_special_path(text: str, *, windows: bool) -> None:
    """Refuse paths that could reach the network or a device before any I/O.

    On Windows, merely resolving ``\\\\host\\share\\x.csv`` contacts the host
    (and can leak NTLM credentials), so UNC and ``\\\\?\\`` / ``\\\\.\\``
    device paths, drive-relative paths (``C:data.csv``), and root-relative
    paths (``\\data.csv``) are refused from the text alone. On POSIX a leading
    ``//`` (implementation-defined) is refused with its own message.
    """
    if windows:
        pure = PureWindowsPath(text)
        if text.startswith(("\\\\", "//")) or pure.drive.startswith(("\\\\", "//")):
            raise DataError("network and device paths are not allowed")
        if pure.drive and not pure.root:
            raise DataError("drive-relative paths are not allowed; use an absolute path")
        if pure.root and not pure.drive:
            raise DataError("root-relative paths are not allowed; use an absolute path")
    elif text.startswith("//"):
        # POSIX leaves a leading "//" implementation-defined; refuse it plainly.
        raise DataError("paths starting with '//' are not allowed; use a single leading '/'")


def _containing_root(path: Path, roots: Sequence[Path]) -> Optional[Path]:
    """The most specific (longest) root containing ``path``."""
    inside = [root for root in roots if path.is_relative_to(root)]
    return max(inside, key=lambda root: len(root.parts)) if inside else None


def resolve_data_path(raw: object, config: ServerConfig) -> DataFile:
    """Check a model-supplied path against the root, hidden-name, type, and size policy."""
    if not isinstance(raw, str) or not raw.strip():
        raise DataError("path must be a non-empty string")
    if len(raw) > _MAX_PATH_CHARS or "\x00" in raw:
        raise DataError("path is not a valid file path")
    text = raw.strip()
    refuse_special_path(text, windows=os.name == "nt")
    candidate = Path(text).expanduser()
    if not candidate.is_absolute():
        candidate = config.roots[0] / candidate
    allowed = ", ".join(str(r) for r in config.roots)
    outside = DataError(
        f"{raw} is outside the allowed data roots ({allowed}); "
        "start the server with --root to allow another directory"
    )
    # Lexical containment first: nothing outside a root is ever resolved, so
    # resolving cannot touch a foreign host or probe for existence.
    lexical = Path(os.path.normpath(candidate))
    if _containing_root(lexical, config.root_spellings or config.roots) is None:
        raise outside
    try:
        # Non-strict: follows existing symlinks but never fails on a missing
        # file, so containment is re-decided before existence is revealed.
        resolved = candidate.resolve(strict=False)
    except (OSError, RuntimeError) as exc:
        raise DataError(f"cannot resolve path: {raw}") from exc
    root = _containing_root(resolved, config.roots)
    if root is None:
        raise outside
    if not config.allow_hidden and any(
        part.startswith(".") for part in resolved.relative_to(root).parts
    ):
        raise DataError(
            f"{raw} is a hidden file or inside a hidden folder; "
            "start the server with --allow-hidden to read those"
        )
    suffix = resolved.suffix.lower()
    if suffix not in SUPPORTED_SUFFIXES:
        raise DataError(
            f"unsupported file type {suffix or '(none)'}; supported: {', '.join(SUPPORTED_SUFFIXES)}"
        )
    try:
        info = os.lstat(resolved)
    except FileNotFoundError as exc:
        raise DataError(f"file not found: {raw}") from exc
    except OSError as exc:
        raise DataError(f"cannot read {raw}") from exc
    if not stat.S_ISREG(info.st_mode):
        raise DataError(f"{raw} is not a regular file")
    if info.st_size > config.max_file_bytes:
        raise DataError(
            f"{raw} is {info.st_size / 2**20:.1f} MB, above the "
            f"{config.max_file_bytes / 2**20:.0f} MB limit; start the server with a larger --max-file-mb"
        )
    return DataFile(resolved, info.st_dev, info.st_ino, info.st_size)


def open_data_file(file: DataFile) -> BinaryIO:
    """Open the checked file once and refuse it if it changed since the check."""
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
    try:
        fd = os.open(file.path, flags)
    except OSError as exc:
        raise DataError(f"cannot open {file.path.name}") from exc
    try:
        info = os.fstat(fd)
        same = stat.S_ISREG(info.st_mode) and (info.st_dev, info.st_ino, info.st_size) == (
            file.device,
            file.inode,
            file.size,
        )
        if not same:
            raise DataError(f"{file.path.name} changed while it was being opened; try again")
        return os.fdopen(fd, "rb")
    except BaseException:
        os.close(fd)
        raise


def load_columns(
    file: DataFile, required: Sequence[str], optional: Sequence[str], config: ServerConfig
) -> tuple[Table, int]:
    """Read only the referenced columns of a checked data file.

    ``required`` names must exist; ``optional`` names (a color that may be a
    column or a CSS color) are read only when present. Returns the columns and
    the row count. CSV/TSV use the standard library; Parquet/Arrow need the
    optional ``pyarrow`` package.
    """
    required = list(dict.fromkeys(required))
    optional = [name for name in dict.fromkeys(optional) if name not in required]
    suffix = file.path.suffix.lower()
    with open_data_file(file) as handle:
        if suffix in CSV_SUFFIXES:
            return _load_csv(
                handle, file.path.name, required, optional, CSV_SUFFIXES[suffix], config
            )
        return _load_arrow(handle, file.path.name, required, optional, suffix, config)


def _missing_columns(wanted: Iterable[str], available: Sequence[str]) -> None:
    missing = [name for name in wanted if name not in available]
    if missing:
        shown = ", ".join(available[:_MAX_LISTED_COLUMNS])
        if len(available) > _MAX_LISTED_COLUMNS:
            shown += " ..."
        raise DataError(f"unknown column(s) {', '.join(missing)}; available: {shown}")


class _ColumnBuilder:
    """Streams one column: packed float64 while every cell is numeric, then
    Python strings. Peak memory for a numeric column is 8 bytes per row."""

    __slots__ = ("numbers", "texts")

    def __init__(self) -> None:
        self.numbers: Optional[array] = array("d")
        self.texts: Optional[list[str]] = None

    def _to_text(self) -> list[str]:
        assert self.numbers is not None
        texts = ["" if math.isnan(v) else format(v, ".15g") for v in self.numbers]
        self.numbers = None
        self.texts = texts
        return texts

    def add_text(self, cell: str) -> None:
        text = cell.strip()
        if self.texts is not None:
            self.texts.append(text)
            return
        assert self.numbers is not None
        if text.lower() in _MISSING:
            self.numbers.append(math.nan)
            return
        try:
            self.numbers.append(float(text))
        except ValueError:
            self._to_text().append(text)

    def add_number(self, value: float) -> None:
        if self.texts is not None:
            self.texts.append(format(value, ".15g"))
        else:
            assert self.numbers is not None
            self.numbers.append(value)

    def finish(self) -> np.ndarray:
        if self.texts is None:
            assert self.numbers is not None
            values = np.frombuffer(self.numbers, dtype=np.float64).copy()
            values[~np.isfinite(values)] = np.nan
            return values
        texts = self.texts
        missing = [text.lower() in _MISSING for text in texts]
        present = [text for text, m in zip(texts, missing, strict=True) if not m]
        if present and all(_looks_like_date(text) for text in present):
            try:
                return np.array(
                    ["NaT" if m else t for t, m in zip(texts, missing, strict=True)],
                    dtype="datetime64[ns]",
                )
            except ValueError:
                pass
        # Object dtype: a fixed-width str array would size every cell to the
        # longest one, so one long cell could request gigabytes.
        out = np.empty(len(texts), dtype=object)
        out[:] = ["" if m else t for t, m in zip(texts, missing, strict=True)]
        return out


def _load_csv(
    handle: BinaryIO,
    name: str,
    required: list[str],
    optional: list[str],
    delimiter: str,
    config: ServerConfig,
) -> tuple[Table, int]:
    text = io.TextIOWrapper(handle, encoding="utf-8-sig", newline="")
    reader = csv.reader(text, delimiter=delimiter)
    try:
        header = [column.strip() for column in next(reader)]
    except StopIteration as exc:
        raise DataError(f"{name} is empty") from exc
    except (csv.Error, UnicodeDecodeError) as exc:
        raise DataError(f"{name} is not readable as UTF-8 delimited text") from exc
    _missing_columns(required, header)
    wanted = required + [column for column in optional if column in header]
    positions = [(header.index(column), _ColumnBuilder()) for column in wanted]
    rows = 0
    try:
        for record in reader:
            if not record:
                continue
            rows += 1
            if rows > config.max_table_rows:
                raise DataError(f"{name} has more than {config.max_table_rows} rows")
            width = len(record)
            for position, builder in positions:
                builder.add_text(record[position] if position < width else "")
    except (csv.Error, UnicodeDecodeError) as exc:
        # Parser messages can quote file contents; report only the kind.
        raise DataError(
            f"{name} line {reader.line_num} is not valid delimited UTF-8 text "
            f"({type(exc).__name__})"
        ) from exc
    finally:
        text.detach()
    return {
        column: builder.finish() for column, (_, builder) in zip(wanted, positions, strict=True)
    }, rows


def _load_arrow(
    handle: BinaryIO,
    name: str,
    required: list[str],
    optional: list[str],
    suffix: str,
    config: ServerConfig,
) -> tuple[Table, int]:
    try:
        import pyarrow as pa  # noqa: PLC0415  # optional input format
    except ImportError as exc:
        raise DataError(
            f"reading {suffix} files needs the optional pyarrow package (pip install pyarrow)"
        ) from exc

    def select(names: Sequence[str]) -> list[str]:
        _missing_columns(required, names)
        return required + [column for column in optional if column in names]

    try:
        if suffix in {".parquet", ".pq"}:
            import pyarrow.parquet as pq  # noqa: PLC0415

            parquet = pq.ParquetFile(handle)
            wanted = select(parquet.schema_arrow.names)
            if parquet.metadata.num_rows > config.max_table_rows:
                raise DataError(f"{name} has more than {config.max_table_rows} rows")
            table = parquet.read(columns=wanted)
        else:
            # Read the schema first, then only the referenced columns: the IPC
            # file format through the Feather reader, the stream format batch
            # by batch.
            try:
                schema = pa.ipc.open_file(handle).schema
                stream = False
            except pa.ArrowInvalid:
                handle.seek(0)
                schema = pa.ipc.open_stream(handle).schema
                stream = True
            wanted = select(schema.names)
            handle.seek(0)
            if stream:
                batches = [batch.select(wanted) for batch in pa.ipc.open_stream(handle)]
                table = (
                    pa.Table.from_batches(
                        batches, schema=pa.schema([schema.field(c) for c in wanted])
                    )
                    if batches
                    else None
                )
            else:
                import pyarrow.feather as feather  # noqa: PLC0415

                table = feather.read_table(handle, columns=wanted)
            if table is None:
                raise DataError(f"{name} has no data rows")
            if table.num_rows > config.max_table_rows:
                raise DataError(f"{name} has more than {config.max_table_rows} rows")
    except DataError:
        raise
    except (OSError, pa.ArrowException) as exc:
        raise DataError(f"{name} is not a readable {suffix} file ({type(exc).__name__})") from exc
    out: Table = {}
    for column_name in wanted:
        column = table.column(column_name)
        kind = column.type
        if pa.types.is_integer(kind) or pa.types.is_floating(kind) or pa.types.is_boolean(kind):
            values = column.to_numpy(zero_copy_only=False).astype(np.float64)
            values[~np.isfinite(values)] = np.nan
            out[column_name] = values
        elif pa.types.is_timestamp(kind) or pa.types.is_date(kind):
            out[column_name] = column.to_numpy(zero_copy_only=False).astype("datetime64[ns]")
        else:
            builder = _ColumnBuilder()
            for value in column.to_pylist():
                builder.add_text("" if value is None else str(value))
            out[column_name] = builder.finish()
    return out, table.num_rows


def column_array(values: Sequence[Any]) -> np.ndarray:
    """Type one column: float64 when every present value is numeric, then
    ISO datetimes, else strings. Missing cells become NaN / NaT / ""."""
    builder = _ColumnBuilder()
    for value in values:
        if value is None:
            builder.add_text("")
        elif isinstance(value, bool):
            raise DataError("columns may hold numbers, strings, or null, not true/false")
        elif isinstance(value, (int, float)):
            try:
                builder.add_number(float(value))
            except OverflowError as exc:
                raise DataError("a number in the data is too large") from exc
        else:
            builder.add_text(str(value))
    return builder.finish()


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
            if value is not None and (
                isinstance(value, bool) or not isinstance(value, (str, int, float))
            ):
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
