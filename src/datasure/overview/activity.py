"""Review effort and weekly activity across the Project Overview's pages.

Read from the logs reviewers write as they work: each page's correction log
(``corr_log_{alias}``) and backcheck attribution log. Corrections are counted
as logged, whatever their action, and attributions as entries.

Reviewer names are read only to count distinct reviewers; they never leave
this module. No Streamlit.
"""

import logging
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import date

import polars as pl

from datasure.checks.backchecks.attribution import load_attribution_log
from datasure.checks.health_period import logged_after
from datasure.checks.page_loading import load_page_config
from datasure.processing.correction_log import Action, ensure_log_columns
from datasure.utils.duckdb_utils import duckdb_get_table

logger = logging.getLogger(__name__)

# What each correction-log source is called on the overview: the check
# page that logged the entry, or the Corrections page.
SOURCE_LABELS = {
    "corrections_page": "Corrections page",
    "duplicates": "Duplicates",
    "outliers": "Outliers",
    "constraints": "Constraints",
    "gps": "GPS Checks",
}

# Weeks start on Monday, as on the Progress check's weekly chart.
_WEEK = "1w"


@dataclass(frozen=True)
class PageLogs:
    """One page's correction and attribution logs, as read from the logs db.

    Holds reviewer names, so it stays inside the overview package: only
    counts built from it leave the package.
    """

    page_name: str
    alias: str
    corrections: pl.DataFrame
    attributions: pl.DataFrame


@dataclass(frozen=True)
class Effort:
    """The review effort across the included pages.

    Attributes
    ----------
    corrections : int
        Correction-log entries, of any action.
    attributions : int
        Backcheck attribution-log entries.
    reviewers : int
        Distinct reviewers who made an entry in either log. Entries without
        a reviewer, from before reviewers were recorded, are not counted.
    review_days : int
        Distinct days with a correction-log entry.
    corrections_change, attributions_change, reviewers_change, review_days_change
        The change over the comparison period: entries logged after the period
        start, and for reviewers and days, the count now less the count at the
        period start.
    """

    corrections: int = 0
    attributions: int = 0
    reviewers: int = 0
    review_days: int = 0
    corrections_change: int = 0
    attributions_change: int = 0
    reviewers_change: int = 0
    review_days_change: int = 0


@dataclass(frozen=True)
class WeeklyCount:
    """A page's count in one week, for a weekly chart stacked by page.

    Attributes
    ----------
    week : date
        The Monday the week starts on.
    page : str
        The page's name.
    count : int
        What was counted in the week.
    """

    week: date
    page: str
    count: int


@dataclass(frozen=True)
class ActionCounts:
    """Review effort on one page, by the kind of action taken."""

    values_corrected: int = 0
    flags_accepted: int = 0
    values_removed: int = 0
    rows_removed: int = 0
    backcheck_attributions: int = 0


def load_correction_log(project_id: str, alias: str) -> pl.DataFrame:
    """Return a survey's correction log, with every column; empty without one."""
    return ensure_log_columns(duckdb_get_table(project_id, f"corr_log_{alias}", "logs"))


def page_logs(project_id: str, page_number: int) -> PageLogs:
    """Read one page's correction and attribution logs."""
    config = load_page_config(project_id, page_number)
    return PageLogs(
        page_name=config.page_name,
        alias=config.survey_data_name,
        corrections=load_correction_log(project_id, config.survey_data_name),
        attributions=load_attribution_log(project_id, config.page_name_id),
    )


def _entries(log: pl.DataFrame) -> pl.DataFrame:
    """The log's `date` and `user`, with a date column even when it is empty."""
    if log.is_empty() or "date" not in log.columns:
        return pl.DataFrame(schema={"date": pl.Datetime("us"), "user": pl.String})
    return log.select(
        pl.col("date").cast(pl.Datetime("us")),
        pl.col("user").cast(pl.String)
        if "user" in log.columns
        else pl.lit(None, dtype=pl.String).alias("user"),
    )


def _once_per_survey(logs: Iterable[PageLogs]) -> list[PageLogs]:
    """Each survey's logs once, under the first page that uses the survey.

    Pages can share a survey, and so its correction log.
    """
    by_alias: dict[str, PageLogs] = {}
    for page in logs:
        by_alias.setdefault(page.alias, page)
    return list(by_alias.values())


def _stack(frames: Sequence[pl.DataFrame]) -> pl.DataFrame:
    """The logs' entries in one frame; empty when no log could be read."""
    if not frames:
        return _entries(pl.DataFrame())
    return pl.concat([_entries(frame) for frame in frames], how="vertical")


def _until(log: pl.DataFrame, as_of: date) -> pl.DataFrame:
    """The entries logged on or before `as_of`: the log at the period start."""
    return log.filter(~logged_after(log, as_of))


def _reviewers(log: pl.DataFrame) -> int:
    return log["user"].drop_nulls().n_unique()


def _days(log: pl.DataFrame) -> int:
    return log["date"].dt.date().drop_nulls().n_unique()


def effort(logs: Sequence[PageLogs], as_of: date) -> Effort:
    """Count the review effort in the logs, with its change since `as_of`.

    Parameters
    ----------
    logs : Sequence[PageLogs]
        The included pages' logs.
    as_of : date
        The comparison period's start.
    """
    corrections = _stack([page.corrections for page in _once_per_survey(logs)])
    attributions = _stack([page.attributions for page in logs])
    both = pl.concat([corrections, attributions], how="vertical")
    corrections_then = _until(corrections, as_of)
    return Effort(
        corrections=corrections.height,
        attributions=attributions.height,
        reviewers=_reviewers(both),
        review_days=_days(corrections),
        corrections_change=corrections.height - corrections_then.height,
        attributions_change=attributions.height - _until(attributions, as_of).height,
        reviewers_change=_reviewers(both) - _reviewers(_until(both, as_of)),
        review_days_change=_days(corrections) - _days(corrections_then),
    )


def weekly_counts(page: str, dates: pl.Series) -> tuple[WeeklyCount, ...]:
    """Count `dates` per week, from Monday, for one page's chart series.

    Dates may be dates or datetimes; nulls are not counted.
    """
    if dates.is_empty():
        return ()
    weeks = (
        dates.cast(pl.Date)
        .drop_nulls()
        .dt.truncate(_WEEK)
        .value_counts(name="count")
        .sort(dates.name)
    )
    return tuple(WeeklyCount(week, page, count) for week, count in weeks.iter_rows())


def weekly_corrections(logs: Sequence[PageLogs]) -> tuple[WeeklyCount, ...]:
    """Correction-log entries per week by the date they were logged, by page.

    A survey shared by pages is counted once, under the first of them, so
    the weeks add up to `Effort.corrections`.
    """
    return tuple(
        count
        for page in _once_per_survey(logs)
        for count in weekly_counts(page.page_name, _entries(page.corrections)["date"])
    )


def action_counts(logs: PageLogs) -> ActionCounts:
    """Count one page's review actions by kind."""
    actions = (
        logs.corrections["action"].value_counts(name="n")
        if "action" in logs.corrections.columns
        else pl.DataFrame({"action": [], "n": []})
    )
    by_action = dict(actions.iter_rows())
    return ActionCounts(
        values_corrected=by_action.get(Action.MODIFY_VALUE, 0),
        flags_accepted=by_action.get(Action.ACCEPT, 0),
        values_removed=by_action.get(Action.REMOVE_VALUE, 0),
        rows_removed=by_action.get(Action.REMOVE_ROW, 0),
        backcheck_attributions=logs.attributions.height,
    )


def corrections_by_check(logs: PageLogs) -> tuple[tuple[str, int], ...]:
    """Count one page's correction-log entries by the page that logged them.

    Most first, then by label.
    """
    log = logs.corrections
    if log.is_empty() or "source" not in log.columns:
        return ()
    counts = log["source"].fill_null("corrections_page").value_counts(name="n")
    labelled = [
        (SOURCE_LABELS.get(source, source.replace("_", " ").capitalize()), n)
        for source, n in counts.iter_rows()
    ]
    return tuple(sorted(labelled, key=lambda item: (-item[1], item[0])))
