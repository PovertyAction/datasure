"""What identifies the data in a report: one row per field.

The ``datasure report`` options, their checks and their ``--json`` names all
come from ``REPORT_FIELDS``. It is apart from ``report_setup`` so that showing
help doesn't load the data libraries.
"""

from dataclasses import dataclass
from typing import Literal


@dataclass(frozen=True)
class ReportField:
    """One field: where it is saved, its option, and what may go in it.

    ``holds`` is the kind of value: a dataset, a number, or a column of
    ``dataset`` (the saved name of another field) with a given type.
    """

    saved_as: str
    option: str
    holds: Literal["dataset", "number", "percent", "category", "date", "numeric"]
    help: str
    dataset: str | None = None
    required: bool = False

    @property
    def name(self) -> str:
        """Return the field's ``--json`` name."""
        return self.option.removeprefix("--").replace("-", "_")


_SURVEY = "survey_data_name"
_BACKCHECK = "backcheck_data_name"

REPORT_FIELDS: tuple[ReportField, ...] = (
    ReportField(
        _SURVEY, "--survey", "dataset", "Dataset with the survey data", required=True
    ),
    ReportField(
        "survey_key",
        "--key",
        "category",
        "Column that is different in every row, such as KEY; no blanks or repeats",
        _SURVEY,
        required=True,
    ),
    ReportField(
        "survey_id",
        "--id",
        "category",
        "Column with the respondent's or household's ID",
        _SURVEY,
    ),
    ReportField(
        "survey_date", "--date", "date", "Column with the interview date", _SURVEY
    ),
    ReportField(
        "enumerator", "--enumerator", "category", "Column with the enumerator", _SURVEY
    ),
    ReportField(
        "team", "--team", "category", "Column with the enumerator's team", _SURVEY
    ),
    ReportField(
        "formversion",
        "--form-version",
        "numeric",
        "Column with the form version (a number)",
        _SURVEY,
    ),
    ReportField(
        "duration",
        "--duration",
        "numeric",
        "Column with the interview's duration (a number)",
        _SURVEY,
    ),
    ReportField(
        "survey_target", "--target", "number", "Number of interviews expected in total"
    ),
    ReportField(
        _BACKCHECK, "--backcheck", "dataset", "Dataset with the backcheck data"
    ),
    ReportField(
        "backcheck_date",
        "--backcheck-date",
        "date",
        "Backcheck column with the date",
        _BACKCHECK,
    ),
    ReportField(
        "backchecker",
        "--backchecker",
        "category",
        "Backcheck column with the backchecker",
        _BACKCHECK,
    ),
    ReportField(
        "backchecker_team",
        "--backchecker-team",
        "category",
        "Backcheck column with the backchecker's team",
        _BACKCHECK,
    ),
    ReportField(
        "backcheck_target_percent",
        "--backcheck-target",
        "percent",
        "Percent of interviews to backcheck, 0 to 100",
        _BACKCHECK,
    ),
    ReportField(
        "tracking_data_name",
        "--tracking",
        "dataset",
        "Dataset with the targets per area, or the list of expected respondents",
    ),
)
DATASET_FIELDS = tuple(f.saved_as for f in REPORT_FIELDS if f.holds == "dataset")


@dataclass(frozen=True)
class ReportCheck:
    """One check of a report, as the commands describe it.

    ``name`` is the check's name in the app's address (``?check=outliers``).
    ``lists`` says what ``report show --check`` lists, or None when the check
    describes the data and flags nothing.
    """

    name: str
    covers: str
    needs: str
    lists: str | None = None


REPORT_CHECKS: tuple[ReportCheck, ...] = (
    ReportCheck(
        "progress",
        "Interviews done, against the target and over time",
        "Nothing; --target and --date show more",
    ),
    ReportCheck(
        "missing",
        "Questions with no answer, counting your missing codes as no answer",
        "Nothing",
        "columns that are empty in every interview",
    ),
    ReportCheck(
        "duplicates",
        "Several interviews with the same ID",
        "--id",
        "interviews that share an ID",
    ),
    ReportCheck(
        "outliers",
        "Unusual numbers, and numbers outside limits you set (constraints)",
        "Columns chosen in the check's settings",
        "values that are unusual or outside a limit",
    ),
    ReportCheck(
        "gps",
        "Interviews located far from the others",
        "GPS columns chosen in the check's settings",
        "interviews far from the others",
    ),
    ReportCheck(
        "enumerator",
        "Work and answer patterns of each enumerator",
        "--enumerator and --date",
    ),
    ReportCheck(
        "backchecks",
        "Answers that differ between the survey and the backcheck",
        "--backcheck, and columns chosen in the check's settings",
        "answers that differ, with no cause recorded yet",
    ),
    ReportCheck(
        "descriptive",
        "Summary of the values in each column",
        "Nothing",
    ),
)
