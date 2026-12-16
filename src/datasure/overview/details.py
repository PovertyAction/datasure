"""One included page's details, for Project Overview's Survey details section.

`page_details` is the entry point. Only the page picked on the overview is
computed. Like the page cards, it reads the page the way its check page
does and takes its numbers from Summary's check health rows, the Progress
check (`resolve_progress`, `resolve_progress_series`) and the Backchecks
check, so they match those pages. Review effort comes from the page's
correction and attribution logs (`overview.activity`). The progress chart's
schedule and projection come from `overview.projection`.

Only aggregates leave this module: no rows, identifiers, free text or
reviewer names, and no column names but the page's chosen breakdown
columns. No Streamlit.
"""

import logging
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date, timedelta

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
from datasure.overview.projection import Projection, projection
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
    open_count, resolved_count : int | None
        Issues still open and resolved as numbers, for the resolution chart;
        None when the check does not count both.
    """

    label: str
    still_open: str
    resolved: str = NO_NUMBER
    flagged: str = NO_NUMBER
    change: str = ""
    resolved_change: str = ""
    failed: bool = False
    open_count: int | None = None
    resolved_count: int | None = None


@dataclass(frozen=True)
class CheckResolution:
    """One check's issues, resolved and still open, for the resolution chart."""

    label: str
    resolved: int
    still_open: int

    @property
    def resolved_percent(self) -> float:
        """Resolved as a percentage of every issue flagged."""
        return self.resolved / (self.resolved + self.still_open) * 100


def resolution_by_check(checks: Sequence[CheckRow]) -> tuple[CheckResolution, ...]:
    """Each check's resolved and still-open issues, the most still open first.

    Checks that failed, that do not count both numbers, or that flagged
    nothing are left out; the checks table still lists them. Ties keep
    Summary's order.
    """
    counted = [
        CheckResolution(check.label, check.resolved_count, check.open_count)
        for check in checks
        if not check.failed
        and check.open_count is not None
        and check.resolved_count is not None
        and check.open_count + check.resolved_count > 0
    ]
    return tuple(sorted(counted, key=lambda row: -row.still_open))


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
        Completions to date by day, from the first submission to the last,
        for the progress chart; empty without a Progress date column.
    field_end_date : date | None
        The day fieldwork should finish, from the Progress settings.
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
    field_end_date: date | None = None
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

    @property
    def projection(self) -> Projection | None:
        """The schedule, pace and projection; None without a cumulative series."""
        target = None if self.progress is None else self.progress.target
        return projection(self.cumulative, target, self.field_end_date)

    @property
    def resolution(self) -> tuple[CheckResolution, ...]:
        """The checks' resolved and still-open issues, the most still open first."""
        return resolution_by_check(self.checks)


def _check_row(row: HealthRow, since: str | None) -> CheckRow:
    if row.state is RowState.ERROR:
        return CheckRow(row.item.label, NO_NUMBER, failed=True)
    headline = row.headline
    flagged = NO_NUMBER
    open_count = resolved_count = None
    if headline.outstanding is not None and headline.resolved is not None:
        open_count, resolved_count = int(headline.outstanding), headline.resolved
        flagged = f"{open_count + resolved_count:,}"
    # A change that failed shows nothing rather than its reason.
    show_change = since is not None and not row.delta_error
    return CheckRow(
        row.item.label,
        row.value,
        resolved=row.resolved,
        flagged=flagged,
        change=row.change(since) if show_change else "",
        resolved_change=row.resolved_change(since) if show_change else "",
        open_count=open_count,
        resolved_count=resolved_count,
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
) -> tuple[tuple[tuple[date, int], ...], date | None]:
    """The cumulative completions by day and the field end date.

    The series starts at the first completion; a submission before it,
    one that did not complete, starts the line at 0 there, so the schedule
    runs from the first submission.
    """
    progress = safe_progress_series(loaded.ctx, today)
    points = [(point.start, point.cumulative) for point in progress.series]
    lead = _lead_in(points, progress.first_submission, progress.last_submission)
    return (*lead, *points), progress.field_end_date


def _lead_in(
    points: Sequence[tuple[date, int]], first: date | None, last: date | None
) -> tuple[tuple[date, int], ...]:
    """The zero points before the first completion, from the first submission.

    The line stays at 0 until the day before the first completion, so it
    does not climb across days nothing completed. Without any completion it
    runs flat at 0 from the first submission to the last.
    """
    if first is None:
        return ()
    if not points:
        if last is not None and last > first:
            return ((first, 0), (last, 0))
        return ((first, 0),)
    start = points[0][0]
    if first >= start:
        return ()
    eve = start - timedelta(days=1)
    return ((first, 0), (eve, 0)) if eve > first else ((first, 0),)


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
    actions = ActionCounts() if logs is None else action_counts(logs)
    loaded = load_page(project_id, page, comparison)
    if loaded is None:
        return PageDetails(
            page,
            actions=actions,
            logs_unavailable=logs is None,
        )
    since = comparison.since if loaded.window.has_dates else None
    cumulative, field_end_date = _cumulative(loaded, comparison.today)
    return PageDetails(
        page,
        has_data=True,
        progress=page_progress(loaded),
        cumulative=cumulative,
        field_end_date=field_end_date,
        checks=tuple(
            _check_row(row, since) for row in loaded.rows.values() if _lists(row)
        ),
        backcheck=_backcheck(loaded),
        since=since,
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
