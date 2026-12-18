"""Build the Project Overview: one summary per included HFC page and the totals.

`build_overview` is the entry point: it takes the project, its Summary Report
settings and the comparison, and returns a `ProjectOverview`: the cards, the
totals, and the review effort and the daily fieldwork heatmap
(`project_activity`, from the logs in `overview.activity` and the grid in
`overview.fieldwork`). The view draws each page's card as it is
computed, so it calls the steps itself: `overview_pages`, `page_summary`,
`project_totals` and `project_activity`. One page's details, for the Survey
details section, are built on their own by `overview.details`.

Nothing here computes a check. A page is read the way its check page reads
it (`page_loading`), its numbers are Summary's check health rows
(`catalogue.check_health_rows`, cached on the page's data and settings) and
its progress is `resolve_progress`, so every figure matches the page's own
Summary and Progress check. Checks that are not ready, such as one not set
up, are left out of a page's figures rather than counted as zero.

Only aggregates leave this module: no rows, identifiers, column names,
free text or reviewer names. No Streamlit.
"""

import logging
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from datetime import date

import polars as pl
from pydantic import ValidationError

from datasure.checks import catalogue
from datasure.checks.context import CheckContext
from datasure.checks.health import HealthRow, RowState
from datasure.checks.health_deltas import comparison_window, latest_submission
from datasure.checks.health_period import (
    DEFAULT_PERIOD,
    DEFAULT_WEEK_START,
    ComparisonPeriod,
    DeltaWindow,
    Weekday,
    period_start,
    since_label,
)
from datasure.checks.page_loading import load_check_data, load_page_config
from datasure.checks.progress import (
    ProgressSeries,
    resolve_progress,
    resolve_progress_series,
)
from datasure.overview.activity import (
    Effort,
    PageLogs,
    daily_corrections,
    daily_counts,
    effort,
    page_logs,
)
from datasure.overview.fieldwork import FieldworkGrid, PageFieldwork, fieldwork_grid
from datasure.overview.settings import SummaryReportSettings
from datasure.utils.config_utils import ConfigurationService
from datasure.utils.dataframe_utils import TableState, get_df_columns, get_table_state
from datasure.utils.names import name_id
from datasure.utils.navigation import CheckStatus

logger = logging.getLogger(__name__)

PROGRESS = "progress"
BACKCHECKS = "backchecks"

# Shown on a card whose figures could not be computed. The page is shown to
# people outside the field team, so the reason (which can name columns) is
# only logged.
PAGE_ERROR = "Could not compute this page's figures. Open the page to see why."


@dataclass(frozen=True)
class Comparison:
    """The comparison period the changes are measured over.

    Attributes
    ----------
    period : ComparisonPeriod
        Summary's saved comparison period.
    week_start : Weekday
        The first day of the week, for the Week period.
    today : date
        Today, from the computer clock.
    """

    today: date
    period: ComparisonPeriod = DEFAULT_PERIOD
    week_start: Weekday = DEFAULT_WEEK_START

    @property
    def since(self) -> str:
        """Where the period starts, to follow "since", as in "since yesterday"."""
        return since_label(self.period, self.today, self.week_start)

    @property
    def start(self) -> date:
        """The period's start: what is dated after it is in the period."""
        return period_start(self.period, self.today, self.week_start)


@dataclass(frozen=True)
class PageRef:
    """An HFC page the overview includes.

    Attributes
    ----------
    page_number : int
        Its position among the project's pages, from 1, as its page file uses.
    page_name : str
        Its name.
    page_name_id : str
        Its stable ID, which the Summary Report settings include it by.
    """

    page_number: int
    page_name: str
    page_name_id: str


@dataclass(frozen=True)
class Progress:
    """A page's progress, as its Progress check has it.

    Attributes
    ----------
    achieved : int
        Completed interviews, or unique IDs without a completion condition.
    target : int | None
        The target; None when none is set.
    basis : str
        What `achieved` counts: "completed interviews" or "unique IDs".
    change : int | None
        Completions in the comparison period; None without a date column.
    """

    achieved: int
    target: int | None
    basis: str
    change: int | None = None

    @property
    def percent(self) -> float | None:
        """Achieved as a percentage of the target; None without a target."""
        if not self.target:
            return None
        return self.achieved / self.target * 100


@dataclass(frozen=True)
class Issues:
    """Issues found by a page's checks: still open and resolved.

    Counted over the checks whose headline counts issues it can resolve
    (Duplicates, Outliers & Constraints, GPS Checks and Backchecks): the
    outstanding and resolved numbers on their Summary rows.

    Attributes
    ----------
    open : int
        Issues still open.
    resolved : int
        Issues resolved through corrections, acceptances or attributions.
    open_change : int | None
        New issues still open on submissions in the period; None when a
        counted check has no change.
    resolved_change : int | None
        Issues resolved in the period; None when a counted check has no change.
    """

    open: int = 0
    resolved: int = 0
    open_change: int | None = None
    resolved_change: int | None = None

    @property
    def found(self) -> int:
        """Every issue found: still open plus resolved."""
        return self.open + self.resolved


@dataclass(frozen=True)
class Backcheck:
    """A page's backcheck figures.

    Attributes
    ----------
    configured : bool
        Whether the Backchecks check is ready on the page.
    error_rate : float | None
        The total error rate as a percentage; None when it is not configured
        or no values were compared.
    """

    configured: bool = False
    error_rate: float | None = None


@dataclass(frozen=True)
class PageSummary:
    """One included HFC page's figures, for its card.

    Attributes
    ----------
    page : PageRef
        The page.
    has_data : bool
        Whether the page's survey data has rows. Without, the card says no
        data is loaded and the other figures are empty.
    progress : Progress | None
        Its progress; None without data or when it could not be computed.
    latest_submission : date | None
        The latest submission date; None without a date column.
    issues : Issues | None
        Open and resolved issues; None when no check that counts issues is
        ready.
    backcheck : Backcheck
        Its backcheck error rate.
    unavailable : tuple[str, ...]
        The labels of checks whose numbers could not be computed, which are
        left out of the figures.
    has_dates : bool
        Whether the page has a date column, so its figures have changes.
    error : str
        Why the page's figures could not be computed; empty when they could.
    fieldwork : PageFieldwork | None
        Interviews first completed per day, by the Progress check's survey
        date, with the submission range and field end date; None without
        data or when progress did not compute.
    """

    page: PageRef
    has_data: bool = False
    progress: Progress | None = None
    latest_submission: date | None = None
    issues: Issues | None = None
    backcheck: Backcheck = field(default_factory=Backcheck)
    unavailable: tuple[str, ...] = ()
    has_dates: bool = False
    error: str = ""
    fieldwork: PageFieldwork | None = None


@dataclass(frozen=True)
class Totals:
    """The project totals across the included pages.

    Attributes
    ----------
    interviews : int
        Achieved across the pages with data.
    interviews_change : int | None
        Completions in the period; None when a page has no change.
    target : int | None
        The combined target; None unless every included page has data, a
        target and the same progress basis.
    percent : float | None
        Interviews as a percentage of the combined target, under the same
        condition.
    percent_change : float | None
        The change in `percent`, in percentage points.
    issues : Issues | None
        The pages' issues added up; None when no page counts issues.
    """

    interviews: int = 0
    interviews_change: int | None = None
    target: int | None = None
    percent: float | None = None
    percent_change: float | None = None
    issues: Issues | None = None


@dataclass(frozen=True)
class Activity:
    """The review effort across the included pages and their daily fieldwork.

    Attributes
    ----------
    effort : Effort
        Corrections, attributions, reviewers and review days, with their
        changes over the comparison period.
    fieldwork : FieldworkGrid | None
        Interviews by survey date and correction-log entries by the date
        logged, per day, laid out by week; None with neither.
    unavailable : tuple[str, ...]
        The pages whose logs could not be read, which are left out.
    """

    effort: Effort = field(default_factory=Effort)
    fieldwork: FieldworkGrid | None = None
    unavailable: tuple[str, ...] = ()


@dataclass(frozen=True)
class ProjectOverview:
    """Everything the Project Overview page shows.

    Attributes
    ----------
    title : str
        The project title; empty when none is set.
    description : str
        The project description.
    since : str | None
        Where the comparison period starts; None when no page has a date
        column, so nothing has a change.
    pages : tuple[PageSummary, ...]
        One summary per included page, in navigation order.
    totals : Totals
        The project totals.
    activity : Activity
        The review effort and the daily fieldwork.
    """

    title: str
    description: str
    since: str | None
    pages: tuple[PageSummary, ...]
    totals: Totals
    activity: Activity = field(default_factory=Activity)


def overview_pages(
    settings: SummaryReportSettings, page_names: Sequence[str]
) -> tuple[PageRef, ...]:
    """Return the HFC pages the overview includes, in navigation order.

    Parameters
    ----------
    settings : SummaryReportSettings
        The project's Summary Report settings.
    page_names : Sequence[str]
        The project's page names in navigation order.
    """
    chosen = set(settings.included_pages)
    return tuple(
        PageRef(number, page_name, name_id(page_name))
        for number, page_name in enumerate(page_names, start=1)
        if name_id(page_name) in chosen
    )


def _sum_or_none(values: Iterable[int | float | None]) -> int | float | None:
    """Add the values up; None if any is None, so a part is never shown as all."""
    values = list(values)
    if any(value is None for value in values):
        return None
    return sum(values)


def _counts_issues(row: HealthRow) -> bool:
    headline = row.headline
    return (
        row.state is not RowState.ERROR
        and headline is not None
        and not headline.informational
        and headline.outstanding is not None
        and headline.resolved is not None
    )


def _issues(rows: Sequence[HealthRow], has_dates: bool) -> Issues | None:
    counted = [row for row in rows if _counts_issues(row)]
    if not counted:
        return None

    def change(value: Callable[[HealthRow], float | None]) -> int | None:
        if not has_dates:
            return None
        total = _sum_or_none(
            None if row.delta is None else value(row) for row in counted
        )
        return None if total is None else int(total)

    return Issues(
        open=int(sum(row.headline.outstanding for row in counted)),
        resolved=sum(row.headline.resolved for row in counted),
        open_change=change(lambda row: row.delta.outstanding),
        resolved_change=change(lambda row: row.delta.resolved),
    )


def _backcheck(row: HealthRow | None) -> Backcheck:
    if row is None or row.item.status is not CheckStatus.READY:
        return Backcheck()
    if row.state is RowState.ERROR or row.headline is None:
        return Backcheck(configured=True)
    return Backcheck(configured=True, error_rate=row.headline.rate)


def _progress(ctx: CheckContext, row: HealthRow | None) -> Progress | None:
    """The page's progress, or None when its Progress row could not compute."""
    if row is None or row.state is not RowState.NO_ISSUES:
        return None
    try:
        resolved = resolve_progress(ctx)
    except (pl.exceptions.PolarsError, ValidationError, TypeError, ValueError):
        # The Progress row computed, so this is unexpected; the card leaves
        # progress out and names the check as unavailable.
        logger.exception("Could not resolve the progress of %r", ctx.config.page_name)
        return None
    change = None if row.delta is None else row.delta.outstanding
    return Progress(
        achieved=resolved.achieved,
        target=resolved.target,
        basis=resolved.basis,
        change=None if change is None else int(change),
    )


def safe_progress_series(ctx: CheckContext, today: date) -> ProgressSeries:
    """Return `resolve_progress_series`, or an empty series if it raises.

    Called once Progress has resolved, so a failure is unexpected: the
    charts leave the page's series out and the reason is only logged.
    """
    try:
        return resolve_progress_series(ctx, today)
    except (pl.exceptions.PolarsError, ValidationError, TypeError, ValueError):
        logger.exception(
            "Could not compute the progress series of %r", ctx.config.page_name
        )
        return ProgressSeries()


def _fieldwork(
    ctx: CheckContext, page: PageRef, progress: Progress | None, today: date
) -> PageFieldwork | None:
    """Interviews first completed per day; None when progress did not compute."""
    if progress is None:
        return None
    series = safe_progress_series(ctx, today)
    return PageFieldwork(
        page=page.page_name,
        interviews=daily_counts(pl.Series("date", series.completions, pl.Date)),
        first=series.first_submission,
        last=series.last_submission,
        end=series.field_end_date,
    )


@dataclass(frozen=True)
class LoadedPage:
    """A page read the way its check page reads it, with its Summary rows.

    Holds the page's data, so it stays inside the overview package.
    """

    ctx: CheckContext
    window: DeltaWindow
    rows: dict[str, HealthRow]


def load_context(project_id: str, page: PageRef) -> CheckContext | None:
    """Read a page the way its check page reads it; None when it has no rows.

    Raises
    ------
    Exception
        Whatever loading the page's configuration or data raises.
    """
    config = load_page_config(project_id, page.page_number)
    data = load_check_data(project_id, config)
    if get_table_state(data.page_data) is not TableState.HAS_ROWS:
        return None
    return CheckContext(
        project_id=project_id,
        config=config,
        data=data,
        survey_columns=get_df_columns(data.page_data),
    )


def load_page(
    project_id: str, page: PageRef, comparison: Comparison
) -> LoadedPage | None:
    """Read a page and compute its Summary rows; None when it has no rows.

    Raises
    ------
    Exception
        Whatever loading the page's configuration or data raises.
    """
    ctx = load_context(project_id, page)
    if ctx is None:
        return None
    window = comparison_window(
        ctx, comparison.period, comparison.today, comparison.week_start
    )
    rows = catalogue.check_health_rows(ctx, catalogue.nav_items(ctx), window)
    return LoadedPage(ctx, window, {row.item.slug: row for row in rows})


def page_progress(loaded: LoadedPage) -> Progress | None:
    """The page's progress; None when its Progress row did not compute."""
    return _progress(loaded.ctx, loaded.rows.get(PROGRESS))


def page_summary(project_id: str, page: PageRef, comparison: Comparison) -> PageSummary:
    """Return one page's figures, from its Summary rows and its progress.

    Parameters
    ----------
    project_id : str
        The project.
    page : PageRef
        The page, from `overview_pages`.
    comparison : Comparison
        The comparison period.

    Raises
    ------
    Exception
        Whatever loading the page's configuration or data raises; see
        `safe_page_summary`.
    """
    loaded = load_page(project_id, page, comparison)
    if loaded is None:
        return PageSummary(page)
    ctx, window, by_slug = loaded.ctx, loaded.window, loaded.rows
    rows = list(by_slug.values())
    progress_row = by_slug.get(PROGRESS)
    progress = page_progress(loaded)
    unavailable = [row.item.label for row in rows if row.state is RowState.ERROR]
    if progress is None and progress_row and progress_row.state is RowState.NO_ISSUES:
        # The row computed but resolve_progress did not (see `_progress`).
        unavailable.insert(0, progress_row.item.label)
    return PageSummary(
        page,
        has_data=True,
        progress=progress,
        latest_submission=latest_submission(ctx, window),
        issues=_issues(rows, window.has_dates),
        backcheck=_backcheck(by_slug.get(BACKCHECKS)),
        unavailable=tuple(unavailable),
        has_dates=window.has_dates,
        fieldwork=_fieldwork(ctx, page, progress, comparison.today),
    )


def safe_page_summary(
    project_id: str, page: PageRef, comparison: Comparison
) -> PageSummary:
    """Return `page_summary`, or a summary holding `PAGE_ERROR` if it raises.

    One page that can't be read must not stop the others.
    """
    try:
        return page_summary(project_id, page, comparison)
    # UI boundary: one page's failure must not stop the overview. The error
    # is shown on the page's card by the Project Overview view (deferred
    # display, see CONTRIBUTING "Error Handling Conventions"); the details
    # are only logged, since the page is shown outside the field team.
    except Exception:
        logger.exception("Could not summarise page %r", page.page_name)
        return PageSummary(page, error=PAGE_ERROR)


def project_totals(pages: Sequence[PageSummary]) -> Totals:
    """Add the pages' figures up into the project totals.

    The combined target and percentage are given only when every page has
    a progress target and all count the same thing, so a percentage never
    mixes completed interviews with unique IDs.

    Parameters
    ----------
    pages : Sequence[PageSummary]
        Every included page's summary.
    """
    progress = [page.progress for page in pages if page.progress is not None]
    interviews = sum(p.achieved for p in progress)
    # A page without a date column has no change, so neither has the total.
    # Every page counts, so a page without progress makes the total partial.
    interviews_change = (
        _sum_or_none(page.progress.change if page.progress else None for page in pages)
        if progress
        else None
    )

    target = percent = percent_change = None
    combinable = (
        pages
        and len(progress) == len(pages)
        and all(p.target for p in progress)
        and len({p.basis for p in progress}) == 1
    )
    if combinable:
        target = sum(p.target for p in progress)
        percent = interviews / target * 100
        if interviews_change is not None:
            percent_change = interviews_change / target * 100

    counted = [page.issues for page in pages if page.issues is not None]
    issues = None
    if counted:
        # Changes only when every page counts issues, so none is partial.
        every_page = len(counted) == len(pages)
        issues = Issues(
            open=sum(i.open for i in counted),
            resolved=sum(i.resolved for i in counted),
            open_change=(
                _sum_or_none(i.open_change for i in counted) if every_page else None
            ),
            resolved_change=(
                _sum_or_none(i.resolved_change for i in counted) if every_page else None
            ),
        )
    return Totals(
        interviews=interviews,
        interviews_change=interviews_change,
        target=target,
        percent=percent,
        percent_change=percent_change,
        issues=issues,
    )


def _safe_page_logs(project_id: str, page: PageRef) -> PageLogs | None:
    try:
        return page_logs(project_id, page.page_number)
    # UI boundary: one page's logs must not stop the overview. The page is
    # named in Activity.unavailable, which project_overview_view.main shows
    # under the Review effort row (deferred display, see CONTRIBUTING "Error
    # Handling Conventions"); the details are only logged.
    except Exception:
        logger.exception("Could not read the logs of page %r", page.page_name)
        return None


def project_activity(
    project_id: str,
    pages: Sequence[PageRef],
    comparison: Comparison,
    summaries: Sequence[PageSummary],
) -> Activity:
    """Return the review effort and daily fieldwork across the included pages.

    Parameters
    ----------
    project_id : str
        The project.
    pages : Sequence[PageRef]
        The included pages, from `overview_pages`.
    comparison : Comparison
        The comparison period the effort's changes are measured over; its
        week start sets the heatmap's weeks.
    summaries : Sequence[PageSummary]
        The pages' summaries, whose daily interviews are added up.
    """
    read = [(page, _safe_page_logs(project_id, page)) for page in pages]
    logs = [page_log for _, page_log in read if page_log is not None]
    return Activity(
        effort=effort(logs, comparison.start),
        fieldwork=fieldwork_grid(
            [s.fieldwork for s in summaries if s.fieldwork is not None],
            daily_corrections(logs),
            comparison.week_start,
        ),
        unavailable=tuple(page.page_name for page, logs in read if logs is None),
    )


def build_overview(
    project_id: str, settings: SummaryReportSettings, comparison: Comparison
) -> ProjectOverview:
    """Build the Project Overview of a project.

    Parameters
    ----------
    project_id : str
        The project.
    settings : SummaryReportSettings
        Its Summary Report settings: title, description and included pages.
    comparison : Comparison
        The comparison period the changes are measured over.

    Returns
    -------
    ProjectOverview
        One summary per included page, in navigation order, and the totals.
    """
    page_names = ConfigurationService(project_id).get_page_names()
    refs = overview_pages(settings, page_names)
    pages = tuple(safe_page_summary(project_id, page, comparison) for page in refs)
    return ProjectOverview(
        title=settings.title,
        description=settings.description,
        since=comparison.since if any(page.has_dates for page in pages) else None,
        pages=pages,
        totals=project_totals(pages),
        activity=project_activity(project_id, refs, comparison, pages),
    )
