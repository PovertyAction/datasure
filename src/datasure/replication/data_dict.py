"""data-dict.yaml generation from a dataset's data dictionary.

Emits a data dictionary that follows the data-dict.yaml specification
(https://data-dict.tidyverse.org/spec.html), describing one table: the
corrected Parquet file. Labels, types, choice lists and PII flags come from
the ``DataDictionary`` that ``{survey}_dictionary.xlsx`` is built from
(``processing.data_dictionary.dataset_dictionary``), so the two agree.

No value from the data is written, except the ``range`` of a numeric or date
column the dictionary describes and does not mark ``pii: yes``. The spec
requires ``examples`` (sample values) for ``string``, ``number`` and
``number(id)`` columns, so such a column is written without ``type`` and its
type is given in ``description`` instead.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date, datetime

import polars as pl
import yaml

from datasure.processing.data_dictionary import DataDictionary, Variable

_SPEC_VERSION = "0.1.0"
_LEARN_MORE = "https://data-dict.tidyverse.org/"

# Dictionary types whose choice list describes the column's codes.
_SELECT_ONE = "select_one"
_SELECT_MULTIPLE = "select_multiple"


def _parquet_kind(dtype: pl.DataType) -> str:
    """Return the data-dict type family of a Parquet column of ``dtype``."""
    if dtype.is_numeric():
        return "number"
    if dtype == pl.Boolean:
        return "boolean"
    if dtype == pl.Date:
        return "date"
    if isinstance(dtype, pl.Datetime):
        return "datetime"
    if dtype in (pl.String, pl.Categorical, pl.Enum):
        return "string"
    return str(dtype).lower()


def _bound(value: object) -> object:
    if isinstance(value, date | datetime):
        return value.isoformat()
    return value


def _range(series: pl.Series) -> list | None:
    """Return ``[min, max]`` of the column's values, or ``None`` without any."""
    values = series.drop_nulls()
    if values.dtype.is_float():
        values = values.drop_nans()
    if values.is_empty():
        return None
    return [_bound(values.min()), _bound(values.max())]


def _base_type(variable: Variable | None) -> str:
    """Return the dictionary type's first word (``select_one`` of ``select_one yn``)."""
    if variable is None or not variable.type:
        return ""
    return variable.type.split()[0]


def _enum_values(options: tuple[tuple[str, str], ...]) -> dict[str, str]:
    """Return a choice list as data-dict ``values``: each code with its label."""
    return {str(code): str(label) or str(code) for code, label in options}


def _choices_text(options: tuple[tuple[str, str], ...]) -> str:
    return "; ".join(f"`{code}` {label}".rstrip() for code, label in options)


def _describe_column(
    series: pl.Series,
    variable: Variable | None,
    options: tuple[tuple[str, str], ...] | None,
    is_key: bool,
) -> dict:
    kind = _parquet_kind(series.dtype)
    base = _base_type(variable)
    pii = variable is not None and variable.pii == "yes"
    # A range is the only value taken from the data: only for a column the
    # dictionary describes, so one with no dictionary row (or no dictionary)
    # never shows a value whose PII status is unknown.
    range_allowed = variable is not None and not pii and not is_key

    column: dict = {"name": series.name}
    if variable is not None and variable.label:
        column["label"] = variable.label

    col_type: str | None = None
    notes: list[str] = []
    if kind == "boolean":
        col_type = "boolean"
    elif options and base == _SELECT_ONE and kind == "string":
        col_type = "enum"
        column["values"] = _enum_values(options)
    elif kind in ("number", "date", "datetime") and range_allowed and not options:
        bounds = _range(series)
        if bounds is not None:
            col_type = "number(quantity)" if kind == "number" else kind
            column["range"] = bounds

    if col_type is not None:
        column["type"] = col_type
    else:
        notes.append(f"Type: {variable.type if base else kind}.")
    if options and col_type != "enum":
        separator = " (codes separated by spaces)" if base == _SELECT_MULTIPLE else ""
        notes.append(f"Choices{separator}: {_choices_text(options)}.")
    if notes:
        column["description"] = " ".join(notes)
    if pii:
        column["display"] = "restricted"
    if is_key:
        column["constraints"] = ["primary_key"]
    return column


def generate_data_dict(
    df: pl.DataFrame,
    dictionary: DataDictionary | None,
    *,
    table_name: str,
    label: str,
    description: str,
    key_col: str,
    parquet_path: str,
    datasure_version: str,
    source_names: Mapping[str, str | None] | None = None,
) -> str:
    """Generate a data-dict.yaml for ``df`` from its data dictionary.

    Parameters
    ----------
    df : pl.DataFrame
        The dataset the YAML describes: the corrected dataset, as written to
        ``parquet_path``. Its column names are the YAML's.
    dictionary : DataDictionary | None
        The dataset's dictionary in its mode, template values applied, as
        ``{survey}_dictionary.xlsx`` uses it. ``None`` (dictionary mode
        None, or no dictionary could be built) gives each column its type
        only.
    table_name : str
        Machine-readable name for the table (and top-level ``name``).
    label : str
        Human-readable dataset/table title.
    description : str
        Short summary of the dataset.
    key_col : str
        The survey key column name; marked with a ``primary_key`` constraint.
    parquet_path : str
        Path to the Parquet file, relative to the YAML file's location.
    datasure_version : str
        Version of DataSure that generated this file (used in a comment).
    source_names : Mapping[str, str | None] | None
        Imported name of each column whose name a prep step changed, keyed by
        its name in ``df``; ``None`` for a column prep added. The dictionary
        describes imported names, so a renamed column keeps its label,
        choices and PII flag, and an added one gets its type only.

    Returns
    -------
    str
        YAML content as a string.
    """
    today = date.today().isoformat()
    variables = (
        {v.variable: v for v in dictionary.variables} if dictionary is not None else {}
    )
    lists = dictionary.lists() if dictionary is not None else {}

    source_names = source_names or {}
    columns = []
    for col in df.columns:
        source = source_names.get(col, col)
        variable = variables.get(source) if source is not None else None
        options = lists.get(variable.choices) if variable and variable.choices else None
        columns.append(
            _describe_column(
                df[col], variable, options, is_key=bool(key_col) and col == key_col
            )
        )

    doc = {
        "$version": _SPEC_VERSION,
        "$learn_more": _LEARN_MORE,
        "name": table_name,
        "label": label,
        "description": description,
        "version": {"date": today},
        "tables": [
            {
                "name": table_name,
                "source": {"parquet": parquet_path},
                "columns": columns,
            }
        ],
    }

    header = (
        f"# Generated by DataSure {datasure_version} on {today}\n"
        f"# Spec: {_LEARN_MORE}\n"
    )
    return header + yaml.safe_dump(
        doc, sort_keys=False, allow_unicode=True, default_flow_style=False
    )
