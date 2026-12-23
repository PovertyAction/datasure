"""Describe a dataset's columns: what the form asks and what the data holds.

It joins the dataset's dictionary (for a SurveyCTO form: question, choices,
skip logic, constraint) with a summary of the data the checks read. It gives
totals only, and nothing about the values of a column that may identify someone.
"""

import math

import polars as pl

from datasure.checks.descriptive import compute_summary_stats
from datasure.checks.gpschecks.compute import find_gps_columns
from datasure.checks.page_loading import load_data_with_fallback
from datasure.processing.data_dictionary import DataDictionary, dataset_dictionary
from datasure.utils.column_references import find_page_references
from datasure.utils.config_utils import ConfigurationService
from datasure.utils.duckdb_utils import duckdb_get_aliases, load_missing_codes_from_db
from datasure.utils.missing_codes import codes_by_label
from datasure.utils.projects import ProjectError
from datasure.utils.report_setup import suggest

_NUMBERS = ("mean", "std", "min", "q1", "median", "q3", "max")


def show_dataset(project_id: str, alias: str, column: str | None = None) -> dict:
    """Return a dataset's columns with their question and summary.

    ``column`` keeps only that one. A question's values are null when the
    dataset has no form or dictionary.
    """
    aliases = duckdb_get_aliases(project_id, to_load=False)
    if alias not in aliases:
        hint = suggest(alias, aliases) or f" It has: {', '.join(aliases) or 'none'}."
        raise ProjectError(f"There is no dataset '{alias}' in this project.{hint}")
    data = load_data_with_fallback(project_id, alias)
    if not data.columns:
        raise ProjectError(f"'{alias}' has no data yet. Load it in the app first.")
    if column and column not in data.columns:
        raise ProjectError(
            f"'{alias}' has no column '{column}'.{suggest(column, data.columns)}"
        )
    codes = load_missing_codes_from_db(project_id)
    dictionary = dataset_dictionary(project_id, alias)
    questions = _questions(dictionary) if dictionary else {}
    names = [column] if column else data.columns
    reports = [
        row["page_name"]
        for row in ConfigurationService(project_id).get_all_configurations().to_dicts()
        if alias in (row["survey_data_name"], row.get("backcheck_data_name"))
    ]
    locations = {
        ref.column
        for report in reports
        for ref in find_page_references(project_id, alias, report)
        if ref.detail.startswith("GPS check")
    }
    for name in locations.union(find_gps_columns(data.select(names))):
        # Where a home is identifies the family, even if no form says so
        questions[name] = questions.get(name, _NO_QUESTION) | {"may_identify": True}
    summaries = _summaries(data.select(names), codes)
    return {
        "dataset": alias,
        "rows": data.height,
        "dictionary": dictionary.mode if dictionary else None,
        "reports": reports,
        "missing_codes": [
            {"label": label, "codes": list(values)}
            for label, values in codes_by_label(codes).items()
        ],
        "columns": [
            _column(name, questions.get(name, _NO_QUESTION), summaries[name])
            for name in names
        ],
    }


_NO_QUESTION = {
    "label": None,
    "type": None,
    "choices": None,
    "required": None,
    "asked_when": None,
    "constraint": None,
    "may_identify": None,
    "asked": None,
    "blank_when_asked": None,
}


def _column(name: str, question: dict, summary: dict) -> dict:
    if question["may_identify"]:
        summary = summary | dict.fromkeys(_NUMBERS)
    return {"column": name} | question | summary


def _questions(dictionary: DataDictionary) -> dict[str, dict]:
    """Return what the dictionary says about each column, by column."""
    lists = dictionary.lists()
    form = dictionary.form
    built = form.dictionary["variables"] if form else {}
    stats = {row["variable"]: row for row in form.stats} if form else {}
    by_name = {q["variable_name"]: q for q in form.questions} if form else {}
    questions = {}
    for v in dictionary.variables:
        asked = by_name.get(built.get(v.variable, {}).get("question"), {})
        counts = stats.get(v.variable, {})
        # Without rules that can be worked out, nobody knows who was asked
        known = counts.get("eligibility_evaluated") and asked
        questions[v.variable] = {
            "label": v.label or None,
            "type": v.type or None,
            "choices": [
                {"value": value, "label": label}
                for value, label in lists.get(v.choices, ())
            ]
            or None,
            "required": asked.get("required"),
            "asked_when": v.relevance or None,
            "constraint": asked.get("constraint"),
            "may_identify": {"yes": True, "no": False}.get(v.pii),
            "asked": counts["eligible"] if known else None,
            "blank_when_asked": _number(counts["missing_when_eligible"])
            if known
            else None,
        }
    return questions


def _number(value: int | str) -> int | None:
    """Return a count from the form's stats, which hold "" for none."""
    return None if value == "" else value


def _summaries(data: pl.DataFrame, codes: pl.DataFrame) -> dict[str, dict]:
    """Summarize each column as Descriptive Stats does, with missing codes out."""
    numeric = [name for name, kind in data.schema.items() if kind.is_numeric()]
    numbers = compute_summary_stats(data, numeric, codes)
    by_column = {row["column"]: row for row in numbers.to_dict("records")}
    result = {}
    for name, kind in data.schema.items():
        blank = data[name].null_count()
        stats = by_column.get(name)
        result[name] = {
            "holds": _holds(kind),
            "answered": stats["count"] if stats else data.height - blank,
            "blank": blank,
            "different_values": data[name].drop_nulls().n_unique(),
        } | {n: _finite(stats[n]) if stats else None for n in _NUMBERS}
    return result


def _finite(value: float | None) -> float | None:
    return None if value is None or math.isnan(value) else value


def _holds(kind: pl.DataType) -> str:
    if kind.is_numeric():
        return "numbers"
    if kind.is_temporal():
        return "dates"
    return "text" if kind == pl.String else "other"
