"""Python/Polars script generator for replication packages.

Translates the prep log (recorded in the Prepare Data section) into a
reproducible, standalone Polars script. Unlike the Stata translation in
``prep_script_generator.py`` (which approximates some operations because
Stata has no direct equivalent), this generator mirrors the real semantics
implemented in ``datasure.processing.prep`` as closely as possible — e.g.
transforms overwrite the source column in place, row-removal conditions
support multiple source columns, ``get dummies`` and ``uuid`` translate
directly instead of falling back to a "could not be translated" note.
"""

from __future__ import annotations

import logging
from collections.abc import Callable

import polars as pl

from datasure.models.enums import DATETIME_FORMATS
from datasure.processing.row_index import parse_row_indices
from datasure.replication.prep_script_generator import (
    _ACT_ADD_COL,
    _ACT_REMOVE_COL,
    _ACT_REMOVE_ROW,
    _ACT_RENAME,
    _ACT_TRANSFORM,
    _COND_BETWEEN,
    _COND_EQ,
    _COND_GT,
    _COND_GTE,
    _COND_LIKE,
    _COND_LT,
    _COND_LTE,
    _COND_MISSING,
    _COND_NEQ,
    _COND_NOT_BETWEEN,
    _COND_NOT_LIKE,
    _COND_NOT_MISSING,
    _METH_BY_INDEX,
    _METH_COPY,
    _cols,
    _parse_prep_args,
    _UntranslatableStepError,
    _val_list,
)
from datasure.replication.py_script_generators import (
    REPLICATED_SUFFIX,
    _py_comment,
    _py_header,
    _safe_survey,
)

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Helpers embedded in the generated script. Each mirrors the code the app
# itself runs (datasure.processing.prep and row_index) and is included only
# when a step calls it.
# ---------------------------------------------------------------------------


def _datetime_helper_src() -> str:
    """``_parse_flexible_datetime`` with the app's own format list."""
    formats = "\n".join(
        f"    ({fmt['format']!r}, {fmt['validator']!r})," for fmt in DATETIME_FORMATS
    )
    return f'''
_DATETIME_FORMATS = [
{formats}
]


def _parse_flexible_datetime(frame: pl.DataFrame, col_name: str) -> pl.Expr:
    """Parse with the first format every non-missing value matches."""
    for fmt, validator in _DATETIME_FORMATS:
        ok = (
            frame.filter(pl.col(col_name).is_not_null())
            .select(pl.col(col_name).str.contains(f"^{{validator.strip('^$')}}$").all())
            .item()
        )
        if ok:
            return pl.col(col_name).str.to_datetime(format=fmt, strict=False)
    raise ValueError(f"Failed to parse datetime for column '{{col_name}}'.")
'''


_REMOVE_ROWS_HELPER_SRC = '''
def _bound(frame: pl.DataFrame, col: str, raw):
    """A comparison bound in the column's type; date bounds are saved as text."""
    dtype = frame.schema[col]
    if dtype.is_temporal():
        return pl.lit(raw).str.strptime(dtype) if isinstance(raw, str) else raw
    return float(raw)


def _remove_rows(frame: pl.DataFrame, cols: list[str], mask) -> pl.DataFrame:
    """Drop rows where ``mask`` is true in any of ``cols``, as DataSure does.

    A row whose condition is unknown because of a missing value is kept, and
    an empty string counts as missing.
    """
    view = frame.select(
        pl.col(c).replace("", None) if frame.schema[c] == pl.String else pl.col(c)
        for c in dict.fromkeys(cols)
    )
    hit = view.select(pl.any_horizontal([mask(c) for c in cols])).to_series()
    return frame.filter(~hit.fill_null(False))
'''

_DROP_BY_INDEX_HELPER_SRC = '''
def _drop_rows_by_index(frame: pl.DataFrame, spans: list) -> pl.DataFrame:
    """Drop inclusive spans of 0-based row positions.

    A negative position counts back from the end (-1 is the last row), and
    positions outside the table are ignored.
    """
    n = frame.height
    drop: set[int] = set()
    for start, end in spans:
        start = start + n if start < 0 else start
        end = end + n if end < 0 else end
        drop.update(range(max(start, 0), min(end, n - 1) + 1))
    return (
        frame.with_row_index("__row_idx__")
        .filter(~pl.col("__row_idx__").is_in(list(drop)))
        .drop("__row_idx__")
    )
'''


def _helpers_for(step_lines: list[str]) -> list[str]:
    """Source of each embedded helper the step lines call."""
    helpers = {
        "_parse_flexible_datetime(": _datetime_helper_src(),
        "_remove_rows(": _REMOVE_ROWS_HELPER_SRC,
        "_drop_rows_by_index(": _DROP_BY_INDEX_HELPER_SRC,
    }
    code = [line for line in step_lines if not line.startswith("#")]
    return [src for call, src in helpers.items() if any(call in line for line in code)]


# ---------------------------------------------------------------------------
# Row-removal translation (mirrors RemoveRowsOperation)
# ---------------------------------------------------------------------------


def _drop_by_index_py(values: list) -> list[str]:
    """Spans are parsed here and resolved against the row count at run time."""
    try:
        spans = parse_row_indices(values)
    except ValueError as e:
        raise _UntranslatableStepError(str(e)) from e
    if not spans:
        return ["# No row indices recorded: nothing to remove."]
    return [f"df = _drop_rows_by_index(df, {[(s.start, s.end) for s in spans]!r})"]


_COMPARE_OP = {_COND_GT: ">", _COND_GTE: ">=", _COND_LT: "<", _COND_LTE: "<="}


def _remove_mask_py(condition: str, values: list) -> str:
    """Expression that is true where column ``c`` meets the remove condition.

    These are the remove-masks of ``RemoveRowsOperation._remove_by_condition``;
    the embedded ``_remove_rows`` combines them exactly as the app does.
    """
    if condition == _COND_MISSING:
        return "pl.col(c).is_null()"
    if condition == _COND_NOT_MISSING:
        return "pl.col(c).is_not_null()"
    if condition in _COMPARE_OP:
        if not values:
            raise _UntranslatableStepError("the comparison has no value")
        return f"pl.col(c) {_COMPARE_OP[condition]} _bound(df, c, {values[0]!r})"

    if condition in (_COND_EQ, _COND_NEQ):
        mask = f"pl.col(c).is_in({values!r})"
    elif condition in (_COND_BETWEEN, _COND_NOT_BETWEEN):
        bounds = values * 2 if len(values) == 1 else values
        if len(bounds) != 2:
            raise _UntranslatableStepError("a range needs exactly two values")
        lo, hi = bounds
        mask = f"pl.col(c).is_between(_bound(df, c, {lo!r}), _bound(df, c, {hi!r}))"
    elif condition in (_COND_LIKE, _COND_NOT_LIKE):
        mask = f"pl.col(c).str.contains({(values[0] if values else '')!r})"
    else:
        raise _UntranslatableStepError(f"unknown condition '{condition}'")

    negated = condition in (_COND_NEQ, _COND_NOT_BETWEEN, _COND_NOT_LIKE)
    return f"~{mask}" if negated else mask


def _drop_by_condition_py(cols: list[str], condition: str, values: list) -> list[str]:
    mask = _remove_mask_py(condition, values)
    return [f"df = _remove_rows(df, {cols!r}, lambda c: {mask})"]


def _py_remove_columns(args: dict, _desc: str) -> list[str]:
    cols = _cols(args)
    return [f"df = df.drop({cols!r})"]


def _py_remove_rows(args: dict, _desc: str) -> list[str]:
    method = args.get("method", "")
    cols = _cols(args)
    condition = args.get("condition", "")
    values = _val_list(args)

    if method == _METH_BY_INDEX:
        return _drop_by_index_py(values)

    if not cols or not condition:
        raise _UntranslatableStepError("the step has no columns or no condition")

    return _drop_by_condition_py(cols, condition, values)


# ---------------------------------------------------------------------------
# Transform-column translation (mirrors TransformColumnsOperation)
# ---------------------------------------------------------------------------

_DATETIME_EXTRACT_PY = {
    "day of month": "dt.day()",
    "day of week": "dt.weekday()",
    "day of year": "dt.ordinal_day()",
    "date": "dt.date()",
    "week of year": "dt.week()",
    "month of year": "dt.month()",
    "year": "dt.year()",
    "quarter of year": "dt.quarter()",
    "hour": "dt.hour()",
    "minute": "dt.minute()",
    "second": "dt.second()",
}

_MATH_OPS_PY = {
    "floor": "floor()",
    "ceil": "ceil()",
    "round": "round(0)",
    "absolute value": "abs()",
}

_STRING_OPS_PY = {
    "trim": "str.strip_chars()",
    "lowercase": "str.to_lowercase()",
    "uppercase": "str.to_uppercase()",
}

_ARITH_OPS_PY = {"add": "+", "subtract": "-", "multiply": "*", "divide": "/"}


def _py_transform_column(args: dict, _desc: str) -> list[str]:
    cols = _cols(args)
    method = (args.get("method") or "").lower()
    values = _val_list(args)
    col = cols[0] if cols else ""
    col_src = repr(col)

    if method in _DATETIME_EXTRACT_PY:
        return [
            f"df = df.with_columns(pl.col({col_src})"
            f".{_DATETIME_EXTRACT_PY[method]}.alias({col_src}))"
        ]

    if method in _MATH_OPS_PY:
        return [
            f"df = df.with_columns(pl.col({col_src})"
            f".{_MATH_OPS_PY[method]}.alias({col_src}))"
        ]

    if method in _STRING_OPS_PY:
        return [
            f"df = df.with_columns(pl.col({col_src})"
            f".{_STRING_OPS_PY[method]}.alias({col_src}))"
        ]

    if method == "string to number":
        return [
            f"df = df.with_columns(pl.col({col_src})"
            f".cast(pl.Float64, strict=False).alias({col_src}))"
        ]

    if method in _ARITH_OPS_PY and values:
        op = _ARITH_OPS_PY[method]
        return [
            f"df = df.with_columns((pl.col({col_src}) {op} {values[0]!r})"
            f".alias({col_src}))"
        ]

    if method in ("string to date", "string to datetime"):
        return [
            f"df = df.with_columns(_parse_flexible_datetime(df, {col_src}).alias({col_src}))"
        ]

    if method == "to string":
        # Whole-number floats drop the trailing ".0" (12.0 -> "12"), as in the app
        return [
            f"_text = pl.col({col_src}).cast(pl.String)",
            f"if df.schema[{col_src}].is_float():",
            r'    _text = _text.str.replace(r"\.0$", "")',
            f"df = df.with_columns(_text.alias({col_src}))",
        ]

    if method == "to number":
        return [f"df = df.with_columns(pl.col({col_src}).cast(pl.Int64))"]

    if method == "get dummies":
        return [f"df = df.to_dummies(columns=[{col_src}])"]

    if method == "replace" and len(values) >= 2:
        old, new = values[0], values[1]
        return [
            f"df = df.with_columns(pl.col({col_src})"
            f".str.replace_all({old!r}, {new!r}, literal=True).alias({col_src}))"
        ]

    if method == "strip" and values:
        return [
            f"df = df.with_columns(pl.col({col_src})"
            f".str.strip_chars({values[0]!r}).alias({col_src}))"
        ]

    if method == "substring" and len(values) >= 2:
        start, end = int(values[0]), int(values[1])
        return [
            f"df = df.with_columns(pl.col({col_src})"
            f".str.slice({start}, {end - start}).alias({col_src}))"
        ]

    if method.startswith("extract pattern") and values:
        pattern = values[0]
        return [
            f"df = df.with_columns(pl.col({col_src})"
            f".str.extract({pattern!r}).alias({col_src}))"
        ]

    raise _UntranslatableStepError(f"transform '{method}' on '{col}' is not supported")


# ---------------------------------------------------------------------------
# Add-column translation (mirrors AddNewColumnOperation)
# ---------------------------------------------------------------------------

_AGG_FUNCS_PY = {
    "sum": lambda c: f"pl.sum_horizontal({c!r})",
    "mean": lambda c: f"pl.mean_horizontal({c!r})",
    "median": lambda c: f"pl.concat_list({c!r}).list.median()",
    "max": lambda c: f"pl.max_horizontal({c!r})",
    "min": lambda c: f"pl.min_horizontal({c!r})",
    "std": lambda c: f"pl.concat_list({c!r}).list.std()",
    "var": lambda c: f"pl.concat_list({c!r}).list.var()",
    "first": lambda c: f"pl.concat_list({c!r}).list.first()",
    "last": lambda c: f"pl.concat_list({c!r}).list.last()",
    "count": lambda c: f"pl.concat_list({c!r}).list.drop_nulls().list.len()",
    "nunique": lambda c: f"pl.concat_list({c!r}).list.unique().list.len()",
    "product": lambda c: (
        f"pl.fold(acc=pl.lit(1), function=lambda acc, x: acc * x, exprs={c!r})"
    ),
}


def _py_add_constant_column(new_col_src: str, values: list, args: dict) -> list[str]:
    raw = values[0] if values else (args.get("value") or "")
    if isinstance(raw, str):
        try:
            lit_val: object = float(raw) if "." in raw else int(raw)
        except ValueError:
            lit_val = raw
    else:
        lit_val = raw
    return [f"df = df.with_columns(pl.lit({lit_val!r}).alias({new_col_src}))"]


def _py_add_special_column(method: str, new_col_src: str, seed: str) -> list[str]:
    if method == "index":
        return [f"df = df.with_row_index({new_col_src})"]

    if method == "random":
        return [
            "import random",
            "df = df.with_columns(",
            "    pl.Series([random.random() for _ in range(df.height)])",
            f"    .alias({new_col_src})",
            ")",
        ]

    if method == "uuid":
        return [
            "import hashlib",
            'df = df.with_row_index("__temp_idx__")',
            "df = df.with_columns(",
            '    pl.col("__temp_idx__")',
            "    .map_elements(",
            "        lambda idx: hashlib.sha256("
            f"({seed!r} + '_' + str(idx)).encode()"
            ").hexdigest(),",
            "        return_dtype=pl.Utf8,",
            "    )",
            f"    .alias({new_col_src})",
            ")",
            'df = df.drop("__temp_idx__")',
            "# NOTE: uuid values are seeded on the survey name (DataSure's",
            "# internal project id isn't available outside the app), so exact",
            "# hash values will differ from the in-app output.",
        ]

    raise _UntranslatableStepError(f"add column method '{method}' is not supported")


def _py_add_column(args: dict, _desc: str, seed: str = "") -> list[str]:
    new_col = args.get("column_names") or ""
    method = (args.get("method") or "").lower()
    src_cols = _cols(args)
    values = _val_list(args)
    new_col_src = repr(new_col)

    if method == "constant":
        return _py_add_constant_column(new_col_src, values, args)

    if method in ("index", "uuid", "random"):
        return _py_add_special_column(method, new_col_src, seed)

    if method == _METH_COPY and len(src_cols) == 1:
        # The copy goes right after its source, as in the app
        src = repr(src_cols[0])
        return [
            f"df = df.insert_column(df.get_column_index({src}) + 1, "
            f"df[{src}].alias({new_col_src}))"
        ]

    if method in _AGG_FUNCS_PY and src_cols:
        expr = _AGG_FUNCS_PY[method](src_cols)
        return [f"df = df.with_columns(({expr}).alias({new_col_src}))"]

    if method in ("quotient", "diff") and len(src_cols) == 2:
        op = "/" if method == "quotient" else "-"
        return [
            f"df = df.with_columns((pl.col({src_cols[0]!r}) {op} "
            f"pl.col({src_cols[1]!r})).alias({new_col_src}))"
        ]

    raise _UntranslatableStepError(
        f"add column '{new_col}' ({method}) is not supported"
    )


def _py_rename_columns(args: dict, _desc: str) -> list[str]:
    """One ``rename`` from the pairs the step last renamed, applied at once."""
    old_names = _cols(args)
    new_cols = args.get("column_names") or []
    new_names = [new_cols] if isinstance(new_cols, str) else list(new_cols)
    if not old_names or len(old_names) != len(new_names):
        raise _UntranslatableStepError("the step has no recorded renames")
    return [f"df = df.rename({dict(zip(old_names, new_names, strict=True))!r})"]


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def generate_prepare_data_script_py(
    prep_log: pl.DataFrame,
    project_name: str,
    survey_name: str,
    datasure_version: str,
    on_warning: Callable[[str], None] | None = None,
) -> str:
    """Generate a Python prepare_data script from the prep log.

    Parameters
    ----------
    prep_log : pl.DataFrame
        Prep log with columns: action, description, prep_args, action_index.
    project_name : str
        Human-readable project name.
    survey_name : str
        Human-readable survey name.
    datasure_version : str
        Version of DataSure.
    on_warning : Callable[[str], None] | None
        Called with a message for each step that could not be translated, and
        for each uuid step, which translates but gives values that differ
        from DataSure's.

    Returns
    -------
    str
        Python script content as a string.
    """
    header = _py_header(
        "Data Preparation Script (Python)",
        project_name,
        survey_name,
        datasure_version,
        ["polars"],
    )
    safe_survey = _safe_survey(survey_name)

    step_lines: list[str] = []
    for i, row in enumerate(prep_log.iter_rows(named=True), start=1):
        step_lines += _py_emit_prep_step(i, row, survey_name, on_warning)
    if prep_log.is_empty():
        step_lines = ["# No preparation steps recorded."]

    lines = [
        header,
        "from pathlib import Path",
        "",
        "import polars as pl",
        "",
        "PKG_ROOT = Path(__file__).resolve().parents[1]",
        f'RAW = PKG_ROOT / "3_data" / "1_raw" / "{safe_survey}_raw.parquet"',
        "# DataSure's own prepped data is bundled in the same folder as",
        f"# {safe_survey}_prepped.parquet; this script never overwrites it.",
        "OUT = (",
        '    PKG_ROOT / "3_data" / "2_intermediate"',
        f'    / "{safe_survey}_prepped{REPLICATED_SUFFIX}.parquet"',
        ")",
        "",
        *_helpers_for(step_lines),
        "df = pl.read_parquet(RAW)",
        "",
        *step_lines,
        "df.write_parquet(OUT)",
        'print(f"Wrote {OUT} — {df.height:,} rows")',
    ]
    return "\n".join(lines) + "\n"


_PY_EMITTERS = {
    _ACT_REMOVE_COL: _py_remove_columns,
    _ACT_REMOVE_ROW: _py_remove_rows,
    _ACT_TRANSFORM: _py_transform_column,
    _ACT_RENAME: _py_rename_columns,
}


def _py_step_body(action: str, description: str, args: dict, seed: str) -> list[str]:
    """Return the Python lines for one prep step, or raise if it has none."""
    if action == _ACT_ADD_COL:
        return _py_add_column(args, description, seed=seed)
    if action not in _PY_EMITTERS:
        raise _UntranslatableStepError(f"unknown action '{action}'")
    return _PY_EMITTERS[action](args, description)


def _py_emit_prep_step(
    i: int,
    row: dict,
    survey_name: str,
    on_warning: Callable[[str], None] | None = None,
) -> list[str]:
    """Return the Python lines for one prep-log row.

    As in the Stata generator, a step that failed in DataSure is skipped, and
    a step that cannot be translated, or raises while being translated, gets
    a ``NOTE`` line and ``on_warning`` is told, so one bad step does not stop
    the whole package.
    """
    action = str(row.get("action") or "")
    description = str(row.get("description") or "")
    args = _parse_prep_args(row.get("prep_args") or "{}")

    comment = [_py_comment(f"Step {i}: {description or action}")]
    if row.get("status") == "Failed":
        return [
            *comment,
            "# Skipped: this step failed the last time DataSure applied it, "
            "so it changed nothing.",
            "",
        ]
    try:
        body = _py_step_body(action, description, args, survey_name)
        _warn_if_uuid(i, action, description, args, on_warning)
    except _UntranslatableStepError as e:
        body = _untranslated_step_py(i, action, description, e, on_warning)
    except Exception as e:
        logger.exception("Could not translate prep step %d (%s)", i, action)
        body = _untranslated_step_py(i, action, description, e, on_warning)
    return [*comment, *body, ""]


def _warn_if_uuid(
    i: int,
    action: str,
    description: str,
    args: dict,
    on_warning: Callable[[str], None] | None,
) -> None:
    """Tell on_warning that a uuid column will not match DataSure's values.

    DataSure seeds the hashes on the internal project ID, which the package
    leaves out, so the script seeds them on the survey name instead.
    """
    if on_warning is None or action != _ACT_ADD_COL:
        return
    if (args.get("method") or "").lower() != "uuid":
        return
    on_warning(
        f"Step {i} ({description or action}) adds a UUID column. "
        "`3_prepare_data.py` seeds the UUIDs on the survey name, not "
        "DataSure's internal project ID, so its values differ from the "
        "prepped data, and corrections keyed on that column will not match."
    )


def _untranslated_step_py(
    i: int,
    action: str,
    description: str,
    error: Exception,
    on_warning: Callable[[str], None] | None,
) -> list[str]:
    """NOTE line for a step with no Python translation; also tells on_warning."""
    if on_warning is not None:
        on_warning(
            f"Step {i} ({description or action}) could not be "
            f"translated to Python: {error}. `3_prepare_data.py` has a NOTE "
            "in its place."
        )
    return [
        _py_comment(
            f"NOTE: step {i} could not be translated ({error}). Reproduce it by hand."
        )
    ]
