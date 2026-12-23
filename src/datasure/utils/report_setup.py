"""Set up a report's identification columns (no Streamlit page needed).

A report is one page under DQA Reports: a full set of checks on one survey.
The ``datasure report`` commands add, change and remove its setup through the
same service as the Configure Checks page, so the app shows the result as is.
"""

import difflib
from dataclasses import dataclass

from pydantic import ValidationError

from datasure.models.schemas import CheckConfiguration
from datasure.utils.config_utils import ConfigurationService, DatasetService
from datasure.utils.dataframe_utils import ColumnByType, get_df_columns
from datasure.utils.duckdb_utils import duckdb_get_aliases
from datasure.utils.names import STORED_NAME, validation_message
from datasure.utils.projects import ProjectError, hold_project
from datasure.utils.report_fields import REPORT_FIELDS, ReportField
from datasure.utils.settings_utils import page_settings_file
from datasure.utils.view_state import read_settings

# What each kind of field needs, for its error message
_NEEDS = {
    "category": "a column of text or whole numbers",
    "date": "a date column",
    "numeric": "a number column",
}
# Checks whose settings section isn't named after the check
_CHECK_NAMES = {
    "enumerators": "enumerator",
    "gpschecks": "gps",
    "descriptive_stats": "descriptive",
}


@dataclass(frozen=True)
class FieldProblem:
    """Why one field of a report can't work on the project's data."""

    field: ReportField
    reason: str


# --- Checking --- #


def suggest(value: str, options: list[str]) -> str:
    """Return a hint naming the option closest to a mistyped value, or nothing."""
    by_lower = {o.lower(): o for o in options}
    close = difflib.get_close_matches(value.lower(), by_lower, n=1)
    return f" Did you mean '{by_lower[close[0]]}'?" if close else ""


def field_problems(project_id: str, values: dict) -> list[FieldProblem]:
    """Check a report's datasets, and that each column exists and has a fitting type.

    ``values`` are keyed as in ``CheckConfiguration``. The types are those the
    Configure Checks form offers, so the form can show everything saved here.
    """
    aliases = duckdb_get_aliases(project_id, to_load=False)
    problems = []
    columns: dict[str, ColumnByType] = {}
    used: dict[str, ReportField] = {}
    for f in REPORT_FIELDS:
        alias = values.get(f.saved_as)
        if f.holds != "dataset" or not alias:
            continue
        if alias not in aliases:
            hint = suggest(alias, aliases) or f" It has: {', '.join(aliases)}."
            reason = f"'{alias}' isn't a dataset in the project."
            problems.append(FieldProblem(f, reason + (hint if aliases else "")))
        elif alias in used:
            reason = f"'{alias}' is already the {used[alias].name} dataset."
            problems.append(FieldProblem(f, reason))
        else:
            used[alias] = f
            columns[f.saved_as] = get_df_columns(DatasetService(project_id).read(alias))
            if not columns[f.saved_as].all_columns:
                reason = f"'{alias}' has no data yet. Load it in the app first."
                problems.append(FieldProblem(f, reason))
    for f in REPORT_FIELDS:
        value = values.get(f.saved_as)
        # Columns of a dataset that is itself a problem can't be checked
        have = columns.get(f.dataset or "")
        if f.holds not in _NEEDS or not value or not have or not have.all_columns:
            continue
        if reason := _column_problem(f, value, values[f.dataset], have):
            problems.append(FieldProblem(f, reason))
    return problems


def _column_problem(
    f: ReportField, column: str, alias: str, have: ColumnByType
) -> str | None:
    fitting = {
        "category": have.categorical_columns,
        "date": have.datetime_columns,
        "numeric": have.numeric_columns,
    }[f.holds]
    if column in fitting:
        return None
    if column not in have.all_columns:
        hint = suggest(column, have.all_columns)
        return f"'{alias}' has no column '{column}'.{hint}"
    if column in have.datetime_columns:
        holds = "a date"
    elif column in have.numeric_columns:
        holds = "a number with decimals or blanks"
    elif column in have.string_columns:
        holds = "text"
    else:
        holds = "another type of value"
    hint = " Convert it in Prepare Data first." if f.holds != "category" else ""
    return f"'{column}' holds {holds}, but this needs {_NEEDS[f.holds]}.{hint}"


def _checked(
    project_id: str, values: dict, saved_name: str | None = None
) -> CheckConfiguration:
    """Return the setup if all of it works; raise listing every problem."""
    problems = [
        (f.option, f"needs a backcheck dataset too: add {parent.option}.")
        for f in REPORT_FIELDS
        for parent in REPORT_FIELDS
        if f.dataset == parent.saved_as
        and values.get(f.saved_as)
        and not values.get(parent.saved_as)
    ]
    found = field_problems(project_id, values)
    problems += [(p.field.option, p.reason) for p in found]
    if not found:
        ok, reason = DatasetService(project_id).validate_key_column(
            values["survey_data_name"], values["survey_key"]
        )
        if not ok:
            problems.append(("--key", reason))
    if problems:
        lines = "\n".join(f"  {option}: {reason}" for option, reason in problems)
        raise ProjectError(
            f"This report wouldn't work, so nothing was changed.\n{lines}",
            problems=[{"option": o, "reason": r} for o, r in problems],
        )
    try:
        return CheckConfiguration.model_validate(
            values, context=STORED_NAME if saved_name else None
        )
    except ValidationError as e:
        raise ProjectError(validation_message(e)) from e


# --- Reading --- #


def _find(service: ConfigurationService, name: str, *, exact: bool = False) -> dict:
    """Return a report's saved setup by name; capitals matter only if ``exact``."""
    names = service.get_page_names()
    same = [n for n in names if n == name] or [
        n for n in names if not exact and n.lower() == name.strip().lower()
    ]
    if not same:
        hint = suggest(name, names)
        if not hint:
            hint = f" It has: {', '.join(names)}." if names else " It has none yet."
        raise ProjectError(f"There is no report '{name}' in this project.{hint}")
    return service.get_configuration_by_page_name(same[0])


def _fields(setup: dict) -> dict:
    return {f.name: setup.get(f.saved_as) for f in REPORT_FIELDS}


def list_reports(project_id: str) -> list[dict]:
    """List a project's reports, in the order the app shows them."""
    rows = ConfigurationService(project_id).get_all_configurations().to_dicts()
    return [
        {"report": row["page_name"]}
        | {f.name: row.get(f.saved_as) for f in REPORT_FIELDS if f.holds == "dataset"}
        for row in rows
    ]


def show_report(project_id: str, name: str) -> dict:
    """Return a report's fields, and the checks that use others instead."""
    setup = _find(ConfigurationService(project_id), name)
    return {
        "report": setup["page_name"],
        "fields": _fields(setup),
        "overrides": _overrides(project_id, setup),
    }


def _overrides(project_id: str, setup: dict) -> list[dict]:
    """Return where a check's own saved setting differs from the report's.

    The settings panel of a check can choose another column. It wins over the
    report's, also after the report is changed.
    """
    saved = read_settings(page_settings_file(project_id, setup["page_name"]))
    return [
        {
            "check": _CHECK_NAMES.get(section, section),
            "field": f.name,
            "value": settings[f.saved_as],
        }
        for section, settings in saved.items()
        for f in REPORT_FIELDS
        if f.saved_as in settings
        # The app saves an empty target as 0
        and (settings[f.saved_as] or None) != (setup.get(f.saved_as) or None)
    ]


# --- Changing --- #


def add_report(project_id: str, name: str, values: dict, dry_run: bool) -> dict:
    """Add a report; ``values`` are keyed as in ``CheckConfiguration``."""
    service = ConfigurationService(project_id)
    with hold_project(project_id):
        if problem := service.page_name_problem(name):
            raise ProjectError(problem.replace("Page name", "The report's name"))
        report = _checked(project_id, values | {"page_name": name})
        setup = report.to_dict()
        if not dry_run:
            try:
                service.save_new(report)
            except ValueError as e:
                raise ProjectError(str(e)) from e
    return {
        "report": report.page_name,
        "fields": _fields(setup),
        # Settings outlive a removed report, and one with its name gets them back
        "overrides": _overrides(project_id, setup),
        "added": not dry_run,
    }


def edit_report(
    project_id: str, name: str, values: dict, clear: list[str], dry_run: bool
) -> dict:
    """Change the given fields of a report and empty those in ``clear``."""
    service = ConfigurationService(project_id)
    with hold_project(project_id):
        old = _find(service, name)
        emptied = {
            f.saved_as: None
            for f in REPORT_FIELDS
            # A backcheck column means nothing without the backcheck data
            if f.saved_as in clear or f.dataset in clear
        }
        report = _checked(project_id, old | emptied | values, old["page_name"])
        setup = report.to_dict()
        was, now = _fields(old), _fields(setup)
        changes = [
            {"field": field, "was": was[field], "now": now[field]}
            for field in now
            if was[field] != now[field]
        ]
        save = bool(changes) and not dry_run
        if save and not service.save_edit(old["page_name"], report, expected=old):
            raise ProjectError(
                f"'{old['page_name']}' was changed by something else at the same "
                "moment, probably the app. Nothing was changed. Try again."
            )
    return {
        "report": report.page_name,
        "fields": now,
        "overrides": _overrides(project_id, setup),
        "changes": changes,
        "changed": save,
    }


def check_removal(project_id: str, name: str) -> None:
    """Raise unless the project has a report with exactly this name."""
    _find(ConfigurationService(project_id), name, exact=True)


def remove_report(project_id: str, name: str) -> None:
    """Take a report off the project, as the app does; its settings stay."""
    service = ConfigurationService(project_id)
    with hold_project(project_id):
        check_removal(project_id, name)
        service.save_removal(name)
