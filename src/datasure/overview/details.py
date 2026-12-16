"""One included page's details, for Project Overview's Survey details section.

`page_details` is the entry point. Only the page picked on the overview is
computed. Like the page cards, it reads the page the way its check page
does and takes its numbers from Summary's check health rows, the Progress
check (`resolve_progress`, `resolve_progress_series`) and the Backchecks
check, so they match those pages. Review effort comes from the page's
correction and attribution logs (`overview.activity`).

Only aggregates leave this module: no rows, identifiers, free text or
reviewer names, and no column names but the page's chosen breakdown
columns. No Streamlit.
"""

import logging
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date

from datasure.checks.backchecks.report_ui import (
    backchecks_coverage,
    backchecks_rate_change,
)
from datasure.checks.check_configs import backcheck_config
from datasure.checks.health import NO_NUMBER, HealthRow, RowState
from datasure.overview.activity import (
    ActionCounts,
    PageLogs,
    action_counts,
    corrections_by_check,
    page_logs,
)
from datasure.overview.breakdowns import allowed_columns
from datasure.overview.builder import (
    BACKCHECKS,
    PAGE_ERROR,
    Comparison,
    LoadedPage,
    PageRef,
    Progress,
    load_page,
    page_progress,
    safe_progress_series,
)
from datasure.utils.navigation import CheckStatus

logger = logging.getLogger(__name__)

UNIQUE_IDS = "unique IDs"


@dataclass(frozen=True)
class CheckRow:
    """A configured check on the page's checks table, as Summary shows it.

    Attributes
    ----------
    label : str
        The check's name.
    still_open : str
        The outstanding number as Summary shows it, such as "14" or "12.5%".
    resolved : str
        Issues resolved, as Summary shows them; "—" for checks that resolve
        nothing.
    flagged : str
        Every issue flagged, still open plus resolved; "—" when the check
        does not count both.
    change : str
        The change over the comparison period, as Summary shows it; empty
        without one.
    resolved_change : str
        The resolutions in the period; empty without a count.
    failed : bool
        Whether the numbers could not be computed. The reason, which can
        name columns, is not kept.
    """

    label: str
    still_open: str
    resolved: str = NO_NUMBER
    flagged: str = NO_NUMBER
    change: str = ""
    resolved_change: str = ""
    failed: bool = False


@dataclass(frozen=True)
class BackcheckDetails:
    """The page's backcheck figures, when Backchecks is configured.

    Attributes
    ----------
    error_rate : float | None
        The total error rate, as on Summary's Backchecks row; None when no
        values were compared.
    error_rate_change : float | None
        Its change over the comparison period in percentage points; None
        without a backcheck date column or earlier backchecks.
    coverage_percent : float | None
        Eligible surveys backchecked, as a percentage; None without eligible
        surveys or a survey ID in both datasets.
    target_percent : float | None
        The backcheck target percentage.
    backchecked : int
        Eligible surveys with a backcheck.
    eligible : int
        Eligible surveys.
    expected : int | None
        Backchecks expected across the survey target; None without one.
    mismatches : int
        Mismatches found.
    attributed : int
        Mismatches attributed to an error source.
    failed : bool
        Whether a figure could not be computed.
    """

    error_rate: float | None = None
    error_rate_change: float | None = None
    coverage_percent: float | None = None
    target_percent: float | None = None
    backchecked: int = 0
    eligible: int = 0
    expected: int | None = None
    mismatches: int = 0
    attributed: int = 0
    failed: bool = False


@dataclass(frozen=True)
class PageDetails:
    """Everything Survey details shows for one page.

    Attributes
    ----------
    page : PageRef
        The page.
    has_data : bool
        Whether the page's survey data has rows.
    progress : Progress | None
        Its progress; None without data or when it could not be computed.
    cumulative : tuple[tuple[date, int], ...]
        Completions to date at the start of each day with data, for the
        cumulative chart; empty without a Progress date column.
    target_path : tuple[tuple[date, float], ...]
        The cumulative target line; empty without a target.
    corrections_by_check : tuple[tuple[str, int], ...]
        Correction-log entries by the page that logged them, most first.
    checks : tuple[CheckRow, ...]
        The configured checks that count issues, in Summary's order.
    backcheck : BackcheckDetails | None
        None when Backchecks is not configured.
    actions : ActionCounts
        Review effort by the kind of action.
    since : str | None
        Where the comparison period starts; None without a date column.
    error : str
        Why the details could not be computed; empty when they could.
    logs_unavailable : bool
        Whether the page's logs could not be read, so the effort figures are
        empty.
    breakdown_columns : tuple[str, ...]
        The saved breakdown columns still allowed (`allowed_columns`), for
        the "Break down by" selector.
    """

    page: PageRef
    has_data: bool = False
    progress: Progress | None = None
    cumulative: tuple[tuple[date, int], ...] = ()
    target_path: tuple[tuple[date, float], ...] = ()
    corrections_by_check: tuple[tuple[str, int], ...] = ()
    checks: tuple[CheckRow, ...] = ()
    backcheck: BackcheckDetails | None = None
    actions: ActionCounts = field(default_factory=ActionCounts)
    since: str | None = None
    error: str = ""
    logs_unavailable: bool = False
    breakdown_columns: tuple[str, ...] = ()

    @property
    def counts_submissions(self) -> bool:
        """Whether progress counts submitted IDs, having no completion condition."""
        return self.progress is not None and self.progress.basis == UNIQUE_IDS


def _check_row(row: HealthRow, since: str | None) -> CheckRow:
    if row.state is RowState.ERROR:
        return CheckRow(row.item.label, NO_NUMBER, failed=True)
    headline = row.headline
    flagged = NO_NUMBER
    if headline.outstanding is not None and headline.resolved is not None:
        flagged = f"{int(headline.outstanding) + headline.resolved:,}"
    # A change that failed shows nothing rather than its reason.
    show_change = since is not None and not row.delta_error
    return CheckRow(
        row.item.label,
        row.value,
        resolved=row.resolved,
        flagged=flagged,
        change=row.change(since) if show_change else "",
        resolved_change=row.resolved_change(since) if show_change else "",
    )


def _lists(row: HealthRow) -> bool:
    """Whether the checks table lists the row: a configured check counting issues."""
    if row.item.status is not CheckStatus.READY:
        return False
    if row.state is RowState.ERROR:
        return True
    return row.headline is not None and not row.headline.informational


def _cumulative(
    loaded: LoadedPage, today: date
) -> tuple[tuple[tuple[date, int], ...], tuple[tuple[date, float], ...]]:
    """The cumulative completions by day and the target line."""
    progress = safe_progress_series(loaded.ctx, today)
    return (
        tuple((point.start, point.cumulative) for point in progress.series),
        tuple(progress.target_path),
    )


def _backcheck(loaded: LoadedPage) -> BackcheckDetails | None:
    row = loaded.rows.get(BACKCHECKS)
    if row is None or row.item.status is not CheckStatus.READY:
        return None
    headline = row.headline
    if row.state is RowState.ERROR:
        return BackcheckDetails(failed=True)
    ctx = loaded.ctx
    args = (
        ctx.data.page_data,
        ctx.data.backcheck_data,
        str(ctx.config.setting_file),
        backcheck_config(ctx),
    )
    try:
        coverage = backchecks_coverage(*args)
        change = backchecks_rate_change(
            ctx.project_id, ctx.config.page_name_id, *args, loaded.window
        )
    except ValueError:
        # Summary's row computed, so this is unexpected; the reason can name
        # columns, so it is only logged.
        logger.exception("Could not compute the backcheck figures")
        return BackcheckDetails(failed=True)
    outstanding = 0 if headline is None else int(headline.outstanding or 0)
    attributed = 0 if headline is None else headline.resolved or 0
    return BackcheckDetails(
        error_rate=None if headline is None else headline.rate,
        error_rate_change=change,
        coverage_percent=coverage and coverage.on_track_percent,
        target_percent=coverage and coverage.target_percent,
        backchecked=coverage.backchecked if coverage else 0,
        eligible=coverage.eligible if coverage else 0,
        expected=coverage and coverage.expected_backchecks,
        mismatches=outstanding + attributed,
        attributed=attributed,
    )


def _safe_page_logs(project_id: str, page: PageRef) -> PageLogs | None:
    try:
        return page_logs(project_id, page.page_number)
    # UI boundary: the logs only feed the effort figures, which must not stop
    # the rest of the details. PageDetails.logs_unavailable is shown by
    # project_overview_view._render_details (deferred display, see
    # CONTRIBUTING "Error Handling Conventions"); the details are only logged.
    except Exception:
        logger.exception("Could not read the logs of page %r", page.page_name)
        return None


def page_details(
    project_id: str,
    page: PageRef,
    comparison: Comparison,
    breakdowns: Sequence[str] = (),
) -> PageDetails:
    """Return one page's details for the Survey details section.

    Parameters
    ----------
    project_id : str
        The project.
    page : PageRef
        The page, from `overview_pages`.
    comparison : Comparison
        The comparison period.
    breakdowns : Sequence[str]
        The page's saved breakdown columns.

    Raises
    ------
    Exception
        Whatever loading the page's configuration, data or logs raises; see
        `safe_page_details`.
    """
    logs = _safe_page_logs(project_id, page)
    by_check = () if logs is None else corrections_by_check(logs)
    actions = ActionCounts() if logs is None else action_counts(logs)
    loaded = load_page(project_id, page, comparison)
    if loaded is None:
        return PageDetails(
            page,
            corrections_by_check=by_check,
            actions=actions,
            logs_unavailable=logs is None,
        )
    since = comparison.since if loaded.window.has_dates else None
    cumulative, target_path = _cumulative(loaded, comparison.today)
    return PageDetails(
        page,
        has_data=True,
        progress=page_progress(loaded),
        cumulative=cumulative,
        target_path=target_path,
        checks=tuple(
            _check_row(row, since) for row in loaded.rows.values() if _lists(row)
        ),
        backcheck=_backcheck(loaded),
        since=since,
        corrections_by_check=by_check,
        actions=actions,
        logs_unavailable=logs is None,
        breakdown_columns=allowed_columns(loaded.ctx, breakdowns),
    )


def safe_page_details(
    project_id: str,
    page: PageRef,
    comparison: Comparison,
    breakdowns: Sequence[str] = (),
) -> PageDetails:
    """Return `page_details`, or details holding `PAGE_ERROR` if it raises."""
    try:
        return page_details(project_id, page, comparison, breakdowns)
    # UI boundary: the error is shown in the Survey details section by the
    # Project Overview view (deferred display, see CONTRIBUTING "Error
    # Handling Conventions"); the details are only logged, since the page is
    # shown outside the field team.
    except Exception:
        logger.exception("Could not compute the details of page %r", page.page_name)
        return PageDetails(page, error=PAGE_ERROR)
