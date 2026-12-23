"""Data-preparation script generator for Stata replication packages.

Translates the prep log (recorded in the Prepare Data section) into a
reproducible Stata do-file.

Each row in the prep log stores a ``prep_args`` JSON dict that matches the
``PrepActionResult`` dataclass.  The generator parses those dicts and emits
Stata statements that reproduce every recorded step.
"""

from __future__ import annotations

import ast
import json
import logging
from collections.abc import Callable, Mapping
from typing import Any

import polars as pl

from datasure.processing.column_names import stata_name_map
from datasure.processing.rename_plan import describe_pattern, spec_from_args
from datasure.processing.row_index import parse_row_indices
from datasure.replication.script_generators import (
    _C,
    _LOG_CLOSE,
    _header,
    _mapped_name_labels,
    _stata_names,
)

logger = logging.getLogger(__name__)


class _UntranslatableStepError(Exception):
    """A prep step DataSure ran but that has no Stata translation.

    Raised by emitters for expected gaps (an unsupported method or condition),
    so `_emit_prep_step` writes a NOTE and warns without logging a traceback.
    """


# ---------------------------------------------------------------------------
# String constants mirroring enum values (avoids importing the full app stack)
# ---------------------------------------------------------------------------

_ACT_REMOVE_COL = "remove column(s)"
_ACT_REMOVE_ROW = "remove row(s)"
_ACT_TRANSFORM = "transform column(s)"
_ACT_ADD_COL = "add new column"
_ACT_RENAME = "rename column(s)"

_METH_BY_INDEX = "by row index"
_METH_COPY = "copy of column"

_COND_MISSING = "value is missing"
_COND_NOT_MISSING = "value is not missing"
_COND_EQ = "value is equal to"
_COND_NEQ = "value is not equal to"
_COND_GT = "value is greater than"
_COND_GTE = "value is greater than or equal to"
_COND_LT = "value is less than"
_COND_LTE = "value is less than or equal to"
_COND_BETWEEN = "value is between"
_COND_NOT_BETWEEN = "value is not between"
_COND_LIKE = "value is like"
_COND_NOT_LIKE = "value is not like"

# Comparison conditions map to the operator of the condition itself
# e.g. "remove where col > val" → drop if col > val
_DROP_OP: dict[str, str] = {
    _COND_GT: ">",
    _COND_GTE: ">=",
    _COND_LT: "<",
    _COND_LTE: "<=",
}

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _cols(args: dict) -> list[str]:
    src = args.get("source_columns") or []
    if isinstance(src, str):
        return [src]
    return list(src)


def _val(args: dict) -> Any:
    return args.get("value")


def _val_list(args: dict) -> list:
    v = _val(args)
    if v is None:
        return []
    return v if isinstance(v, list) else [v]


def _is_numeric_val(v: Any) -> bool:
    try:
        float(str(v))
    except (ValueError, TypeError):
        return False
    else:
        return True


def _fmt_val(v: Any) -> str:
    """Format a value for a Stata expression."""
    if _is_numeric_val(v):
        return str(v)
    return f'"{v}"'


def _col_list(cols: list[str]) -> str:
    """Space-separated column list for Stata."""
    return " ".join(cols)


# ---------------------------------------------------------------------------
# Stata emitters
# ---------------------------------------------------------------------------


def _stata_remove_columns(args: dict, _desc: str) -> list[str]:
    cols = _cols(args)
    return [f"drop {_col_list(cols)}"]


def _stata_pos(index: int) -> str:
    """Stata expression for a DataSure row position, for use with ``_n``."""
    if index >= 0:
        return str(index + 1)
    return "_N" if index == -1 else f"_N - {-index - 1}"


def _drop_by_index(values: list) -> list[str]:
    spans = parse_row_indices(values)
    if not spans:
        return [f"{_C} NOTE: no row indices provided for drop by row index"]
    # Always `drop if` over `_n`, never `drop in`: Stata's `in` stops with
    # r(198) when a position falls outside 1.._N or a range is reversed, while
    # resolve_row_positions ignores such positions. One condition also keeps
    # every value referring to positions before the step.
    conditions = " | ".join(
        f"_n == {_stata_pos(span.start)}"
        if span.is_single
        else f"inrange(_n, {_stata_pos(span.start)}, {_stata_pos(span.end)})"
        for span in spans
    )
    return [f"drop if {conditions}"]


def _remove_expr(col: str, condition: str, values: list) -> str | None:
    """Stata expression that is true where the row should be removed."""
    if condition in (_COND_LIKE, _COND_NOT_LIKE):
        pattern = values[0] if values else ""
        expr = f'regexm({col}, "{pattern}")'
        return expr if condition == _COND_LIKE else f"!{expr}"
    if condition in (_COND_BETWEEN, _COND_NOT_BETWEEN) and len(values) >= 2:
        expr = f"inrange({col}, {values[0]}, {values[1]})"
        return expr if condition == _COND_BETWEEN else f"!{expr}"
    if condition in (_COND_EQ, _COND_NEQ) and values:
        if len(values) == 1:
            op = "==" if condition == _COND_EQ else "!="
            return f"{col} {op} {_fmt_val(values[0])}"
        expr = "(" + " | ".join(f"{col} == {_fmt_val(v)}" for v in values) + ")"
        return expr if condition == _COND_EQ else f"!{expr}"
    op = _DROP_OP.get(condition)
    if op and values:
        return f"{col} {op} {_fmt_val(values[0])}"
    return None


def _drop_by_condition(col: str, condition: str, values: list) -> list[str]:
    if condition == _COND_MISSING:
        return [f"drop if missing({col})"]
    if condition == _COND_NOT_MISSING:
        return [f"drop if !missing({col})"]
    expr = _remove_expr(col, condition, values)
    if expr is None:
        raise _UntranslatableStepError(f"condition '{condition}' is not supported")
    # A missing value makes the condition unknown, so the row is kept
    return [f"drop if {expr} & !missing({col})"]


def _stata_remove_rows(args: dict, _desc: str) -> list[str]:
    method = args.get("method", "")
    cols = _cols(args)
    condition = args.get("condition", "")
    values = _val_list(args)

    if method == _METH_BY_INDEX:
        return _drop_by_index(values)

    if not cols or not condition:
        raise _UntranslatableStepError("no columns or condition recorded")

    # One drop per column: a row is removed if any selected column matches
    lines: list[str] = []
    for col in cols:
        lines.extend(_drop_by_condition(col, condition, values))
    return lines


def _restore_label(col: str) -> str:
    """Line giving ``col`` back the label saved in the ``ds_label`` local.

    ``gen`` + ``drop`` + ``rename`` rebuilds a variable without its label,
    which for a mapped column is its DataSure name. ``macval`` keeps a ``$``
    or backtick in the label from being expanded.
    """
    return f"    label variable {col} `\"`macval(ds_label)'\"'"


def _stata_to_string(col: str) -> list[str]:
    """Convert a column to text the way DataSure's ``to string`` does.

    The CSV import keeps every column as text, so a text column is fixed up
    as text rather than destrung, which would round large IDs through a
    double. A column of numbers drops a whole float's ".0" ("12.0" becomes
    "12"), and a column of CSV timestamps swaps the "T" for DataSure's
    space. SurveyCTO dates and datetimes are both datetimes in DataSure, so
    they get its full timestamp text. Missing values become "" instead of
    ".", and Stata's ".5" gets DataSure's leading zero. The code avoids "$",
    which a do-file would expand as a global macro.
    """
    return [
        f"capture confirm string variable {col}",
        "if !_rc {",
        f"    quietly count if !missing({col}) & missing(real({col}))",
        "    if r(N) == 0 {",
        (
            f"        quietly replace {col} = substr({col}, 1, strlen({col}) - 2) "
            f'if substr({col}, -2, 2) == ".0"'
        ),
        "    }",
        (
            f"    quietly count if !missing({col}) & "
            f'!ustrregexm({col}, "^[0-9]{{4}}-[0-9]{{2}}-[0-9]{{2}}T[0-9]")'
        ),
        "    if r(N) == 0 {",
        (
            f'        quietly replace {col} = substr({col}, 1, 10) + " " '
            f"+ substr({col}, 12, .) if !missing({col})"
        ),
        "    }",
        "}",
        f"capture confirm numeric variable {col}",
        "if !_rc {",
        "    tempvar s",
        f"    local ds_label : variable label {col}",
        f"    local fmt : format {col}",
        '    if strpos("`fmt\'", "%td") {',
        (
            f'        gen `s\' = string({col}, "%tdCCYY-NN-DD") '
            f'+ " 00:00:00.000000" if !missing({col})'
        ),
        "    }",
        '    else if strpos("`fmt\'", "%tc") {',
        (
            f'        gen `s\' = string({col}, "%tcCCYY-NN-DD_HH:MM:SS.sss") '
            f'+ "000" if !missing({col})'
        ),
        "    }",
        "    else {",
        f'        gen `s\' = string({col}, "%17.0g") if !missing({col})',
        '        replace `s\' = "0" + `s\' if substr(`s\', 1, 1) == "."',
        (
            "        replace `s' = \"-0\" + substr(`s', 2, .) "
            'if substr(`s\', 1, 2) == "-."'
        ),
        "    }",
        f"    order `s', after({col})",
        f"    drop {col}",
        f"    rename `s' {col}",
        _restore_label(col),
        "}",
    ]


def _stata_to_number(col: str) -> list[str]:
    """Convert a true/false column to 1/0 the way DataSure's ``to number`` does.

    The raw CSV holds booleans as "true"/"false" text. Any other value,
    including "", becomes missing. A numeric column is left as it is.
    """
    return [
        f"capture confirm string variable {col}",
        "if !_rc {",
        "    tempvar n",
        f"    local ds_label : variable label {col}",
        f'    gen byte `n\' = 1 if {col} == "true"',
        f'    replace `n\' = 0 if {col} == "false"',
        f"    order `n', after({col})",
        f"    drop {col}",
        f"    rename `n' {col}",
        _restore_label(col),
        "}",
    ]


def _stata_transform_column(args: dict, _desc: str) -> list[str]:
    cols = _cols(args)
    method = (args.get("method") or "").lower()
    values = _val_list(args)
    col = cols[0] if cols else ""

    simple_stata: dict[str, str] = {
        "trim": f"replace {col} = strtrim({col})",
        "lowercase": f"replace {col} = lower({col})",
        "uppercase": f"replace {col} = upper({col})",
        "absolute value": f"replace {col} = abs({col})",
        "floor": f"replace {col} = floor({col})",
        "ceil": f"replace {col} = ceil({col})",
        "round": f"replace {col} = round({col})",
        "string to number": f"destring {col}, replace",
        "string to date": (f'gen {col}_date = date({col}, "DMY")  // adjust format'),
        "string to datetime": (
            f'gen {col}_dt = clock({col}, "DMYhms")  // adjust format'
        ),
        "day of month": f"gen {col}_day = day({col})",
        "day of week": f"gen {col}_dow = dow({col})",
        "day of year": f"gen {col}_doy = doy({col})",
        "week of year": f"gen {col}_week = week({col})",
        "month of year": f"gen {col}_month = month({col})",
        "year": f"gen {col}_year = year({col})",
        "quarter of year": f"gen {col}_quarter = quarter({col})",
        "hour": f"gen {col}_hour = hh({col})",
        "minute": f"gen {col}_minute = mm({col})",
        "second": f"gen {col}_second = ss({col})",
    }

    arith_ops: dict[str, str] = {
        "add": "+",
        "subtract": "-",
        "multiply": "*",
        "divide": "/",
    }

    if method in simple_stata:
        return [simple_stata[method]]

    if method == "to string":
        return _stata_to_string(col)

    if method == "to number":
        return _stata_to_number(col)

    if method in arith_ops and values:
        op = arith_ops[method]
        fv = _fmt_val(values[0])
        return [f"replace {col} = {col} {op} {fv}"]

    if method == "replace" and len(values) >= 2:
        old, new = values[0], values[1]
        return [
            f"replace {col} = subinstr({col}, {_stata_str_literal(old)}, "
            f"{_stata_str_literal(new)}, .)"
        ]

    if method == "strip" and values:
        return [_stata_strip(col, values[0])]

    if method == "substring" and len(values) >= 2:
        start, end = int(values[0]) + 1, int(values[1])
        length = end - (start - 1)
        return [f"replace {col} = substr({col}, {start}, {length})"]

    if method == "extract pattern" and values:
        pattern = values[0]
        return [f'gen {col}_extract = regexs(0) if regexm({col}, "{pattern}")']

    if method == "get dummies":
        return [f"tabulate {col}, gen({col}_)  // creates dummy columns"]

    raise _UntranslatableStepError(f"transform '{method}' on '{col}' is not supported")


# (min_cols, expr) — expr receives the source-column list.
_ADD_COL_EXPRS: dict[str, tuple[int, Callable[[list[str]], str]]] = {
    "index": (0, lambda _: "_n"),
    "random": (0, lambda _: "runiform()"),
    "sum": (1, lambda c: "+".join(c)),
    "mean": (1, lambda c: f"({' + '.join(c)}) / {len(c)}"),
    "min": (1, lambda c: f"min({', '.join(c)})"),
    "max": (1, lambda c: f"max({', '.join(c)})"),
    "first": (1, lambda c: c[0]),
    "last": (1, lambda c: c[-1]),
    "diff": (2, lambda c: f"{c[0]} - {c[1]}"),
    "quotient": (2, lambda c: f"{c[0]} / {c[1]}"),
}


# Characters Stata would read as macro syntax or a quote delimiter, even
# inside compound quotes.
_STATA_UNSAFE_CHARS = frozenset('`$"')


def _stata_str_literal(text: str) -> str:
    """Stata string expression that evaluates to exactly ``text``.

    Runs of unsafe characters become ``char()`` calls so a separator like
    ``"`v'"`` or ``"$raw"`` is not expanded as a macro.
    """
    parts: list[str] = []
    run = ""
    for ch in text:
        if ch in _STATA_UNSAFE_CHARS:
            if run:
                parts.append(f'"{run}"')
                run = ""
            parts.append(f"char({ord(ch)})")
        else:
            run += ch
    if run or not parts:
        parts.append(f'"{run}"')
    return " + ".join(parts)


def _stata_strip(col: str, chars: str) -> str:
    """Remove any of ``chars`` from both ends of a string column."""
    char_class = "".join(
        ch if ch.isalnum() or ch.isspace() else f"\\{ch}" for ch in chars
    )
    pattern = _stata_str_literal(rf"^[{char_class}]+|[{char_class}]+\z")
    return f'replace {col} = ustrregexra({col}, {pattern}, "")'


def _stata_concat(new_col: str, src_cols: list[str], separator: str) -> list[str]:
    """Join string columns, skipping empty values like DataSure's concat.

    ``egen concat()`` would keep a separator for every empty value, so the
    columns are joined one at a time instead. Stata has no string missing
    value apart from "", so a value that was an empty string (not missing)
    in DataSure is skipped here too.
    """
    sep = _stata_str_literal(separator)
    return [
        f'gen {new_col} = ""',
        f"foreach v in {_col_list(src_cols)} {{",
        f"    replace {new_col} = {new_col} + "
        f'cond({new_col} == "" | `v\' == "", "", {sep}) + `v\'',
        "}",
    ]


def _stata_add_column(args: dict, _desc: str) -> list[str]:
    new_col = args.get("column_names") or ""
    method = (args.get("method") or "").lower()
    src_cols = _cols(args)
    values = _val_list(args)

    if method == "constant":
        raw = values[0] if values else (args.get("value") or "")
        return [f"gen {new_col} = {_fmt_val(raw)}"]

    if method == _METH_COPY and src_cols:
        source = src_cols[0]
        # clonevar keeps the storage type, labels and missing values, and
        # order puts the copy right after its source, as DataSure does.
        return [f"clonevar {new_col} = {source}", f"order {new_col}, after({source})"]

    if method == "concat" and len(src_cols) >= 2:
        return _stata_concat(new_col, src_cols, args.get("value") or "")

    if method == "uuid":
        raise _UntranslatableStepError(
            f"uuid column '{new_col}' has no direct Stata equivalent"
        )

    entry = _ADD_COL_EXPRS.get(method)
    if entry and len(src_cols) >= entry[0]:
        _, expr_fn = entry
        return [f"gen {new_col} = {expr_fn(src_cols)}"]

    raise _UntranslatableStepError(
        f"add column '{new_col}' ({method}) is not supported"
    )


# ---------------------------------------------------------------------------
# Dispatch table
# ---------------------------------------------------------------------------


def _stata_rename_columns(args: dict, _desc: str) -> list[str]:
    """One group ``rename`` built from the pairs the step last renamed.

    Stata applies a group rename all at once, as DataSure does, so swaps and
    chains come out the same. A pattern step gets a comment with its pattern.
    """
    old_names = _cols(args)
    new_cols = args.get("column_names") or []
    new_names = [new_cols] if isinstance(new_cols, str) else list(new_cols)
    if not old_names or len(old_names) != len(new_names):
        raise _UntranslatableStepError("the step has no recorded renames")

    lines = []
    try:
        pattern = describe_pattern(spec_from_args(args.get("method"), _val(args)))
    except ValueError:
        logger.warning("Rename step has an unreadable pattern: %r", _val(args))
        pattern = ""
    if pattern:
        lines.append(f"{_C} Pattern: {pattern}")
    lines.append(f"rename ({_col_list(old_names)}) ({_col_list(new_names)})")
    return lines


_EMITTERS = {
    _ACT_REMOVE_COL: _stata_remove_columns,
    _ACT_REMOVE_ROW: _stata_remove_rows,
    _ACT_TRANSFORM: _stata_transform_column,
    _ACT_ADD_COL: _stata_add_column,
    _ACT_RENAME: _stata_rename_columns,
}

# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def _parse_prep_args(raw: object) -> dict:
    """Parse prep_args — may arrive as a JSON string, a dict, or a Polars struct."""
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str):
        try:
            return json.loads(raw)
        except json.JSONDecodeError:
            try:
                return ast.literal_eval(raw)  # type: ignore[return-value]
            except Exception:
                return {}
    return {}


def _names(value: object) -> list[str]:
    """A ``source_columns`` or ``column_names`` value as a list of names."""
    if not value:
        return []
    return [value] if isinstance(value, str) else [str(v) for v in value]


def prep_log_column_names(prep_log: pl.DataFrame) -> list[str]:
    """Every column name the prep steps use or create, in step order."""
    names: list[str] = []
    if prep_log.is_empty():
        return names
    for row in prep_log.iter_rows(named=True):
        args = _parse_prep_args(row.get("prep_args") or "{}")
        names += _names(args.get("source_columns"))
        names += _names(args.get("column_names"))
    return list(dict.fromkeys(names))


def prep_log_source_names(prep_log: pl.DataFrame) -> dict[str, str | None]:
    """The imported name behind each column name the prep steps changed.

    Follows the steps in order, so ``a`` renamed to ``b`` then ``c`` maps
    ``c`` to ``a``. A name a step removed or added maps to ``None``: a column
    added under it later has no imported source, even when an earlier column
    had that name. Steps that failed in DataSure changed nothing and are
    skipped. Names no step changed are left out.
    """
    origin: dict[str, str | None] = {}
    if prep_log.is_empty():
        return origin
    for row in prep_log.iter_rows(named=True):
        if row.get("status") == "Failed":
            continue
        action = row.get("action")
        args = _parse_prep_args(row.get("prep_args") or "{}")
        if action == _ACT_RENAME:
            old_names = _cols(args)
            new_names = _names(args.get("column_names"))
            if not old_names or len(old_names) != len(new_names):
                continue
            # A step renames its columns at once, so read every source first
            sources = [origin.pop(old, old) for old in old_names]
            origin.update(zip(new_names, sources, strict=True))
        elif action == _ACT_REMOVE_COL:
            origin.update(dict.fromkeys(_cols(args)))
        elif action == _ACT_ADD_COL:
            origin.update(dict.fromkeys(_names(args.get("column_names"))))
    return {name: source for name, source in origin.items() if name != source}


def _map_step_args(args: dict, name_map: Mapping[str, str]) -> dict:
    """``args`` with its column names replaced by their Stata names."""
    mapped = dict(args)
    for key in ("source_columns", "column_names"):
        value = args.get(key)
        if isinstance(value, str):
            mapped[key] = name_map.get(value, value)
        elif value:
            mapped[key] = _stata_names(_names(value), name_map)
    return mapped


def _unknown_action(action: str) -> Callable[[dict, str], list[str]]:
    """Emitter for an action with no translation: always raises."""

    def emit(_args: dict, _desc: str) -> list[str]:
        raise _UntranslatableStepError(f"unknown action '{action}'")

    return emit


def _emit_prep_step(
    i: int,
    row: dict,
    on_warning: Callable[[str], None] | None = None,
    name_map: Mapping[str, str] | None = None,
) -> list[str]:
    """Return the Stata lines for one prep-log row.

    Column names are written as their Stata names from ``name_map``, and a
    column the step creates under a mapped name is labelled with its
    DataSure name. A step that cannot be translated, or raises while being
    translated, gets a ``NOTE`` line, and ``on_warning`` is told, so one bad
    step does not stop the whole script.
    """
    name_map = name_map or {}
    action = str(row.get("action") or "")
    description = str(row.get("description") or "")
    args = _parse_prep_args(row.get("prep_args") or "{}")

    comment = [f"{_C} Step {i}: {description or action}"]
    # A step that failed in DataSure left the data unchanged, but its log
    # still holds the arguments of an earlier run; running it here would
    # differ, and can stop the do-file (a copy whose name a re-import took).
    if row.get("status") == "Failed":
        return [
            *comment,
            f"{_C} Skipped: this step failed the last time DataSure applied it, "
            "so it changed nothing.",
            "",
        ]
    try:
        emit = _EMITTERS.get(action, _unknown_action(action))
        body = emit(_map_step_args(args, name_map), description)
        if action in (_ACT_ADD_COL, _ACT_RENAME):
            body += _mapped_name_labels(_names(args.get("column_names")), name_map)
    # Per-step boundary: one untranslatable step must not stop the package.
    # The reason is shown as a NOTE in prepare_data.do and, through
    # on_warning, as a warning on the Replication page.
    except _UntranslatableStepError as e:
        body = _untranslated_step(i, action, description, e, on_warning)
    except Exception as e:
        logger.exception("Could not translate prep step %d (%s)", i, action)
        body = _untranslated_step(i, action, description, e, on_warning)
    return comment + body + [""]


def _untranslated_step(
    i: int,
    action: str,
    description: str,
    error: Exception,
    on_warning: Callable[[str], None] | None,
) -> list[str]:
    """NOTE line for a step with no Stata translation; also tells on_warning."""
    if on_warning is not None:
        on_warning(
            f"Step {i} ({description or action}) could not be "
            f"translated to Stata: {error}. `prepare_data.do` has a NOTE "
            "in its place."
        )
    return [
        f"{_C} NOTE: step {i} could not be translated ({error}). Reproduce it by hand."
    ]


def generate_prepare_data_script(
    prep_log: pl.DataFrame,
    project_name: str,
    survey_name: str,
    datasure_version: str,
    on_warning: Callable[[str], None] | None = None,
    name_map: Mapping[str, str] | None = None,
) -> str:
    """Generate a Stata prepare_data do-file from the prep log.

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
        Called with a message for each step that could not be translated.
    name_map : Mapping[str, str] | None
        Stata names for the column names Stata can't use, from
        ``column_names.stata_name_map``. Without one, the map is built from
        the names in the prep log alone.

    Returns
    -------
    str
        Stata script content as a string.
    """
    h = _header(
        "Data Preparation Script",
        project_name,
        survey_name,
        datasure_version,
    )

    if prep_log.is_empty():
        return (
            h
            + 'cap log using "$logdir/3_prepare_data.log", replace text\n'
            + f"{_C} No preparation steps recorded.\n"
            + "cap log close\n"
        )

    lines: list[str] = [
        h,
        'cap log using "$logdir/3_prepare_data.log", replace text',
        "",
    ]

    if name_map is None:
        name_map = stata_name_map(prep_log_column_names(prep_log))
    for i, row in enumerate(prep_log.iter_rows(named=True), start=1):
        lines.extend(_emit_prep_step(i, row, on_warning, name_map))

    lines.append(_LOG_CLOSE)
    return "\n".join(lines) + "\n"
