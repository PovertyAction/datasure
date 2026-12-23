"""Compute the results of a report's checks (no Streamlit page needed).

The numbers come from the same functions as the check health rows on the
app's Summary, and the flagged records from what those functions counted, so
the app and the commands show the same thing.
"""

from collections import Counter
from collections.abc import Callable, Iterator
from datetime import date

import polars as pl

from datasure.checks.backchecks.report_ui import unattributed_mismatches
from datasure.checks.catalogue import check_health_rows, get_check, nav_items
from datasure.checks.check_configs import backcheck_config
from datasure.checks.context import CheckContext
from datasure.checks.gpschecks.compute import OUTLIER_REASON_COL
from datasure.checks.health import NO_NUMBER, HealthRow, RowState
from datasure.checks.health_period import DeltaWindow
from datasure.checks.id_duplicates import find_duplicate_groups
from datasure.checks.missing import columns_all_missing
from datasure.checks.outliers.review import COLUMN_NAME_COL, flagged_only
from datasure.checks.page_loading import (
    load_check_data,
    load_data_with_fallback,
    load_page_config,
)
from datasure.utils.column_references import (
    DESCRIPTIVE,
    NUMERIC_CHECK,
    find_page_references,
)
from datasure.utils.config_utils import ConfigurationService
from datasure.utils.dataframe_utils import get_df_columns
from datasure.utils.navigation import NavItem
from datasure.utils.report_fields import DATASET_FIELDS
from datasure.utils.report_setup import suggest


def _context(project_id: str, report: str) -> CheckContext:
    """Load a report's setup and data, as its page in the app does."""
    number = ConfigurationService(project_id).get_page_names().index(report) + 1
    config = load_page_config(project_id, number)
    data = load_check_data(project_id, config)
    return CheckContext(project_id, config, data, get_df_columns(data.page_data))


def _results(ctx: CheckContext, items: tuple[NavItem, ...]) -> list[dict]:
    # No dates to compare with, so no changes are computed
    rows = check_health_rows(ctx, items, DeltaWindow(date.today()))
    return [_result(row) for row in rows]


def _result(row: HealthRow) -> dict:
    headline = row.headline
    detail = row.detail
    if row.state is RowState.READY:
        detail = "No result yet. Its settings choose nothing it can use in the data."
    elif headline and headline.value == NO_NUMBER:
        detail = "Describes the data; there is nothing to flag."
    return {
        "check": row.item.slug,
        "state": row.state.value,
        "value": headline.value if headline and headline.value != NO_NUMBER else None,
        "detail": detail,
        "outstanding": headline.outstanding if headline else None,
        "resolved": headline.resolved if headline else None,
    }


def check_results(project_id: str, report: str) -> list[dict]:
    """Return the state and numbers of each check, in the app's order.

    A check that fails is a result too: its state is ``error`` and its
    ``detail`` says why.
    """
    ctx = _context(project_id, report)
    return _results(ctx, nav_items(ctx))


def check_records(project_id: str, report: str, check: str) -> dict:
    """Return one check's result, and in ``records`` what it still flags.

    Every record has the same names, null where one means nothing: ``key``,
    ``id`` and ``enumerator`` say which interview, ``column`` and ``value``
    which answer, and ``reason`` why. The check's accepted flags are left out,
    as in its number.
    """
    ctx = _context(project_id, report)
    items = tuple(item for item in nav_items(ctx) if item.slug == check)
    result = _results(ctx, items)[0]
    flagged = result["state"] == RowState.FLAGGED
    return result | {"records": list(_RECORDS[check](ctx)) if flagged else []}


def flag_counts(project_id: str, report: str) -> dict[tuple[str, str | None], int]:
    """Count the answers each check flags, by check and column.

    An answer that breaks two rules counts once here, and twice in the number
    of the Outliers check. Missing counts columns with no answers, all together.
    """
    ctx = _context(project_id, report)
    items = tuple(item for item in nav_items(ctx) if item.slug in _RECORDS)
    flagged = dict.fromkeys(
        (result["check"], r["column"], r["key"])
        for result in _results(ctx, items)
        if result["state"] == RowState.FLAGGED
        for r in _RECORDS[result["check"]](ctx)
    )
    return Counter(
        (check, None if key is None else column) for check, column, key in flagged
    )


def column_problems(project_id: str, report: str) -> list[dict]:
    """Return the columns the checks use that are missing or can't work.

    The checks don't always fail on these: Backchecks skips a column that
    isn't there, and GPS Checks only says it isn't set up.
    """
    config = ConfigurationService(project_id).get_configuration_by_page_name(report)
    problems = []
    for field in DATASET_FIELDS:
        if not (alias := config.get(field)):
            continue
        schema = load_data_with_fallback(project_id, alias).schema
        for ref in find_page_references(project_id, alias, report):
            # Descriptive Stats leaves out what isn't there, on purpose
            if ref.by_pattern or ref.detail == DESCRIPTIVE:
                continue
            if ref.column not in schema:
                reason = f"'{alias}' has no column '{ref.column}'."
                reason += suggest(ref.column, list(schema))
            elif ref.detail == NUMERIC_CHECK and not schema[ref.column].is_numeric():
                reason = f"'{ref.column}' doesn't hold numbers."
            else:
                continue
            problems.append(
                {
                    "used_by": ref.detail,
                    "dataset": alias,
                    "column": ref.column,
                    "reason": reason,
                }
            )
    return problems


def report_problems(project_id: str, report: str) -> list[str]:
    """Return why a report's checks can't work: wrong columns, else what failed."""
    if columns := column_problems(project_id, report):
        return [f"{p['used_by']}: {p['reason']}" for p in columns]
    return [
        f"{c['check']} check: {c['detail']}"
        for c in check_results(project_id, report)
        if c["state"] == RowState.ERROR
    ]


# --- What each check flags --- #


def _record(
    interview: dict, column: str | None, value: object, reason: str
) -> dict[str, str | None]:
    text = None if value is None else str(value)
    return interview | {"column": column, "value": text, "reason": reason}


def _interviews(ctx: CheckContext, key_col: str) -> Callable[[object], dict]:
    """Return a function giving who a key belongs to, by the report's columns."""
    data, config = ctx.data.page_data, ctx.config
    columns = {
        "key": key_col,
        "id": config.survey_id,
        "enumerator": config.enumerator,
    }
    who = data.select(
        (pl.col(column) if column else pl.lit(None)).cast(pl.String).alias(name)
        for name, column in columns.items()
    )
    by_key = {row["key"]: row for row in who.iter_rows(named=True)}
    return lambda key: by_key.get(
        str(key), {"key": str(key), "id": None, "enumerator": None}
    )


def _missing(ctx: CheckContext) -> Iterator[dict]:
    nobody = {"key": None, "id": None, "enumerator": None}
    for column in columns_all_missing(ctx.project_id, ctx.data.page_data):
        yield _record(nobody, column, None, "No interview has an answer")


def _duplicates(ctx: CheckContext) -> Iterator[dict]:
    basis = get_check("duplicates").headline(ctx).basis
    key_col = ctx.config.survey_key
    interview = _interviews(ctx, key_col)
    groups = find_duplicate_groups(basis.records, basis.id_col, None, None)
    for group in groups.iter_rows(named=True):
        for row in group["rows"]:
            yield _record(
                interview(basis.records[key_col][row]),
                basis.id_col,
                group["id"],
                f"{group['n_records']} interviews have this ID",
            )


def _outliers(ctx: CheckContext) -> Iterator[dict]:
    reviewed = get_check("outliers").headline(ctx).basis.reviewed
    interview = _interviews(ctx, reviewed.survey_key)
    for flags, check in reviewed.results:
        if flags.is_empty():
            continue
        for row in flagged_only(flags, check).iter_rows(named=True):
            yield _record(
                interview(row[reviewed.survey_key]),
                row[COLUMN_NAME_COL],
                row["column value"],
                row[check.reason_col],
            )


def _gps(ctx: CheckContext) -> Iterator[dict]:
    points = get_check("gps").headline(ctx).basis.unreviewed()
    key_col = ctx.config.survey_key
    interview = _interviews(ctx, key_col)
    for key, reason in zip(points[key_col], points[OUTLIER_REASON_COL], strict=True):
        # The key finds the point; a home's location isn't printed
        yield _record(interview(key), None, None, reason)


def _backchecks(ctx: CheckContext) -> Iterator[dict]:
    interview = _interviews(ctx, ctx.config.survey_key)
    mismatches = unattributed_mismatches(
        ctx.project_id,
        ctx.config.page_name_id,
        ctx.data.page_data,
        ctx.data.backcheck_data,
        ctx.config.setting_file,
        backcheck_config(ctx),
    )
    for row in mismatches.iter_rows(named=True):
        yield _record(
            interview(row["survey_key"]),
            row["column_name"],
            row["survey_value"],
            f"The backcheck has {row['backcheck_value']}",
        )


_RECORDS: dict[str, Callable[[CheckContext], Iterator[dict]]] = {
    "missing": _missing,
    "duplicates": _duplicates,
    "outliers": _outliers,
    "gps": _gps,
    "backchecks": _backchecks,
}
