"""Map a small, validated chart description onto the public composition API.

``chart_file`` and ``chart_spec`` both land here, so there is one mapping from
tool arguments to ``xyg`` marks. Only ``xyg.components`` (the public
chart-building surface) is used; the Rust core compiles and lowers the result.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Optional

import numpy as np

from .. import components as xc
from ._data import DataError, Table

MARK_KINDS = ("scatter", "line", "area", "bar", "histogram", "density")
MAX_MARKS = 8
MAX_LINE_GROUPS = 24
MAX_TEXT = 200
DEFAULT_HEIGHT = 420
_CSS_COLOR = re.compile(r"^(#[0-9a-fA-F]{3,8}|[a-zA-Z]{3,20}|(rgb|rgba|hsl|hsla)\([0-9.,%\s]+\))$")
_CHART_FOR_KIND = {
    "scatter": xc.scatter_chart,
    "density": xc.scatter_chart,
    "line": xc.line_chart,
    "area": xc.area_chart,
    "bar": xc.bar_chart,
    "histogram": xc.histogram_chart,
}


@dataclass(frozen=True)
class MarkSpec:
    kind: str
    x: Optional[str]
    y: Optional[str]
    color: Optional[str]
    name: Optional[str]
    bins: Optional[int]


@dataclass(frozen=True)
class ChartSpec:
    marks: tuple[MarkSpec, ...]
    title: Optional[str]
    x_label: Optional[str]
    y_label: Optional[str]
    height: int

    def required_columns(self) -> list[str]:
        """x/y column names; they must exist in the data."""
        names = [v for mark in self.marks for v in (mark.x, mark.y) if v is not None]
        return list(dict.fromkeys(names))

    def color_names(self) -> list[str]:
        """Colors, each a column name when the data has one, else a CSS color."""
        return list(dict.fromkeys(mark.color for mark in self.marks if mark.color is not None))


def _text(value: object, label: str) -> Optional[str]:
    if value is None:
        return None
    if not isinstance(value, str):
        raise DataError(f"{label} must be a string")
    value = value.strip()
    if len(value) > MAX_TEXT:
        raise DataError(f"{label} is limited to {MAX_TEXT} characters")
    return value or None


def parse_mark(raw: object, index: int = 0) -> MarkSpec:
    if not isinstance(raw, Mapping):
        raise DataError(f"marks[{index}] must be an object")
    unknown = set(raw) - {"type", "x", "y", "color", "name", "bins"}
    if unknown:
        raise DataError(
            f"marks[{index}] has unknown field(s): {', '.join(sorted(str(key) for key in unknown))}"
        )
    kind = raw.get("type")
    if not isinstance(kind, str) or kind not in MARK_KINDS:
        raise DataError(f"marks[{index}].type must be one of {', '.join(MARK_KINDS)}")
    x = _text(raw.get("x"), f"marks[{index}].x")
    y = _text(raw.get("y"), f"marks[{index}].y")
    if x is None:
        raise DataError(f"marks[{index}] ({kind}) needs an x column")
    if kind != "histogram" and y is None:
        raise DataError(f"marks[{index}] ({kind}) needs a y column")
    if kind == "histogram" and y is not None:
        raise DataError(f"marks[{index}] (histogram) takes only x, the values to bin")
    bins = raw.get("bins")
    if bins is not None:
        if kind != "histogram":
            raise DataError(f"marks[{index}].bins applies only to histogram marks")
        if isinstance(bins, bool) or not isinstance(bins, int) or not 1 <= bins <= 1000:
            raise DataError(f"marks[{index}].bins must be an integer from 1 to 1000")
    return MarkSpec(
        kind=kind,
        x=x,
        y=y,
        color=_text(raw.get("color"), f"marks[{index}].color"),
        name=_text(raw.get("name"), f"marks[{index}].name"),
        bins=bins,
    )


def parse_chart(
    marks: object,
    *,
    title: object = None,
    x_label: object = None,
    y_label: object = None,
    height: object = None,
) -> ChartSpec:
    if not isinstance(marks, list) or not marks:
        raise DataError("marks must be a non-empty list")
    if len(marks) > MAX_MARKS:
        raise DataError(f"at most {MAX_MARKS} marks per chart")
    if height is None:
        resolved_height = DEFAULT_HEIGHT
    elif isinstance(height, bool) or not isinstance(height, int) or not 200 <= height <= 1200:
        raise DataError("height must be an integer from 200 to 1200 pixels")
    else:
        resolved_height = height
    return ChartSpec(
        marks=tuple(parse_mark(mark, i) for i, mark in enumerate(marks)),
        title=_text(title, "title"),
        x_label=_text(x_label, "x_label"),
        y_label=_text(y_label, "y_label"),
        height=resolved_height,
    )


def _numeric(table: Table, name: str, role: str) -> np.ndarray:
    values = table[name]
    if values.dtype.kind not in "fiu" and values.dtype.kind != "M":
        raise DataError(f"column {name!r} is not numeric or datetime, so it cannot be the {role}")
    return values


def _color_constant(value: str) -> str:
    if not _CSS_COLOR.match(value):
        raise DataError(f"color {value!r} is neither a column nor a CSS color")
    return value


def _mark_components(mark: MarkSpec, table: Table) -> list[xc.Component]:
    assert mark.x is not None
    color_column = mark.color if mark.color is not None and mark.color in table else None
    color_constant = (
        _color_constant(mark.color) if mark.color is not None and color_column is None else None
    )
    name = mark.name
    if mark.kind == "histogram":
        if color_column is not None:
            raise DataError("histogram marks take a constant color, not a color column")
        bins: Any = mark.bins if mark.bins is not None else "auto"
        return [
            xc.histogram(
                _numeric(table, mark.x, "histogram x"), bins=bins, name=name, color=color_constant
            )
        ]
    assert mark.y is not None
    y = _numeric(table, mark.y, f"{mark.kind} y")
    if mark.kind == "bar":
        if color_column is not None:
            raise DataError("bar marks take a constant color, not a color column")
        x = table[mark.x]
        return [xc.bar(x, y, name=name, color=color_constant)]
    x = _numeric(table, mark.x, f"{mark.kind} x")
    if mark.kind in ("scatter", "density"):
        density = mark.kind == "density"
        if density and color_column is not None:
            raise DataError("density marks aggregate counts and take no color column")
        color: Any = table[color_column] if color_column is not None else color_constant
        return [xc.scatter(x, y, color=color, name=name, density=True if density else None)]
    builder = xc.line if mark.kind == "line" else xc.area
    if color_column is None:
        return [builder(x, y, name=name, color=color_constant)]
    groups = table[color_column]
    # Missing group values (NaN, NaT, empty text) form one "(missing)" series.
    if groups.dtype.kind == "f":
        missing = np.isnan(groups)
    elif groups.dtype.kind == "M":
        missing = np.isnat(groups)
    else:
        missing = groups == ""
    keys = list(dict.fromkeys(groups[~missing]))
    count = len(keys) + (1 if missing.any() else 0)
    if count > MAX_LINE_GROUPS:
        raise DataError(
            f"color column {color_column!r} has {count} distinct values; "
            f"{mark.kind} marks split into at most {MAX_LINE_GROUPS} series"
        )
    out: list[xc.Component] = []
    for key in keys:
        mask = (groups == key) & ~missing
        label = format(float(key), "g") if groups.dtype.kind == "f" else str(key)
        out.append(builder(x[mask], y[mask], name=label))
    if missing.any():
        out.append(builder(x[missing], y[missing], name="(missing)"))
    return out


def build_chart(spec: ChartSpec, table: Table) -> xc.Chart:
    """Compose the chart; raises DataError for column/type problems."""
    available = set(table)
    for column in spec.required_columns():
        if column not in available:
            raise DataError(f"unknown column {column!r}; available: {', '.join(sorted(available))}")
    children: list[xc.Component] = []
    for mark in spec.marks:
        children.extend(_mark_components(mark, table))
    if spec.x_label:
        children.append(xc.x_axis(label=spec.x_label))
    if spec.y_label:
        children.append(xc.y_axis(label=spec.y_label))
    kinds = {mark.kind for mark in spec.marks}
    factory = _CHART_FOR_KIND[kinds.pop()] if len(kinds) == 1 else xc.chart
    return factory(*children, title=spec.title, width="100%", height=spec.height)
