"""Project Overview: aggregate figures across the included HFC pages.

Built for PIs and donors, so it shows totals only: never rows, respondent
or enumerator IDs, GPS points, free text, column names or reviewer names.
The one exception is a breakdown: the column a field data manager chose to
break a page down by, and its values as group labels, with small groups
suppressed.
The figures come from `overview.builder`; this page only draws them.
"""

import logging
import sys
from collections.abc import Sequence
from datetime import date

import plotly.graph_objects as go
import polars as pl
import streamlit as st

from datasure.checks.health import saved_comparison_period
from datasure.checks.progress import LINE_COLOR, TARGET_COLOR
from datasure.overview.activity import ActionCounts, Effort, WeeklyCount
from datasure.overview.breakdowns import (
    NO_NUMBER,
    Breakdown,
    Hidden,
    page_breakdown,
)
from datasure.overview.builder import (
    PAGE_ERROR,
    Activity,
    Comparison,
    Issues,
    PageRef,
    PageSummary,
    Totals,
    overview_pages,
    project_activity,
    project_totals,
    safe_page_summary,
)
from datasure.overview.details import (
    BackcheckDetails,
    CheckRow,
    PageDetails,
    safe_page_details,
)
from datasure.overview.settings import (
    SummaryReportSettings,
    load_summary_report,
    summary_report_path,
)
from datasure.utils.cache_utils import get_cache_path
from datasure.utils.config_utils import ConfigurationService
from datasure.utils.names import name_id
from datasure.utils.nav_ui import PROJECT_VIEW_FILE
from datasure.utils.ui_utils import metric_row, page_header, section_header

logger = logging.getLogger(__name__)

TITLE = "Project Overview"
DETAILS_KEY = "project_overview_details_page"
BREAKDOWN_KEY = "project_overview_breakdown"
NO_DATA = "No data loaded yet"


def _change(value: float | None, since: str | None, unit: str = "") -> str | None:
    """A change as shown under a metric, such as "+12 since yesterday"."""
    if value is None or since is None:
        return None
    if round(value, 1) == 0:
        return f"No change since {since}"
    if unit == "pp":
        return f"{value:+.1f} pp since {since}"
    return f"{int(value):+,} since {since}"


def _count(value: int | None) -> str:
    return NO_NUMBER if value is None else f"{value:,}"


def _render_progress(summary: PageSummary, since: str | None) -> None:
    progress = summary.progress
    if progress is None:
        st.caption("Progress could not be computed.")
        return
    change = _change(progress.change, since)
    suffix = f" · {change}" if change else ""
    if progress.percent is None:
        st.markdown(f"**{progress.achieved:,}** {progress.basis}")
        st.caption(f"No target set{suffix}")
        return
    st.progress(
        min(progress.percent / 100, 1.0),
        text=f"**{progress.achieved:,} of {progress.target:,}** {progress.basis} "
        f"({progress.percent:.1f}%)",
    )
    if change:
        st.caption(change)


def _backcheck_value(summary: PageSummary) -> str:
    backcheck = summary.backcheck
    if not backcheck.configured:
        return "Not configured"
    if backcheck.error_rate is None:
        return NO_NUMBER
    return f"{backcheck.error_rate:.2f}%"


def _render_card(summary: PageSummary, since: str | None) -> None:
    """Draw one page's card from its summary."""
    st.markdown(f"**{summary.page.page_name}**")
    if summary.error:
        st.error(summary.error, icon=":material/error:")
        return
    if not summary.has_data:
        st.info(NO_DATA, icon=":material/hourglass_empty:")
        return
    _render_progress(summary, since)
    issues = summary.issues or Issues()
    latest = summary.latest_submission
    metric_row(
        [
            (
                "Latest submission",
                NO_NUMBER if latest is None else f"{latest:%d %b %Y}",
            ),
            (
                "Issues still open",
                _count(summary.issues and issues.open),
                "Duplicates, outliers, constraint violations, GPS outliers and "
                "backcheck mismatches not yet resolved.",
                _change(issues.open_change, since),
            ),
            (
                "Issues resolved",
                _count(summary.issues and issues.resolved),
                "Corrected, accepted or attributed.",
                _change(issues.resolved_change, since),
            ),
            ("Backcheck error rate", _backcheck_value(summary)),
        ]
    )
    if summary.unavailable:
        st.caption(
            f":material/error: Left out of these figures: "
            f"{', '.join(summary.unavailable)} (could not be computed)."
        )


@st.fragment
def _page_card(project_id: str, page: PageRef, comparison: Comparison) -> PageSummary:
    """Compute and draw one page's card, so each card shows once it is ready."""
    summary = safe_page_summary(project_id, page, comparison)
    with st.container(border=True):
        _render_card(summary, comparison.since if summary.has_dates else None)
    return summary


def _render_totals(totals: Totals, pages: int, since: str | None) -> None:
    """Draw the project totals row."""
    issues = totals.issues
    metrics = [
        (
            "Interviews",
            f"{totals.interviews:,}",
            "Completed interviews (or unique IDs) across the included pages.",
            _change(totals.interviews_change, since),
        )
    ]
    if totals.percent is not None:
        metrics.append(
            (
                "% of combined target",
                f"{totals.percent:.1f}%",
                f"Of a combined target of {totals.target:,}.",
                _change(totals.percent_change, since, unit="pp"),
            )
        )
    metrics += [
        ("Issues found", _count(issues and issues.found)),
        (
            "Issues resolved",
            _count(issues and issues.resolved),
            None,
            _change(issues and issues.resolved_change, since),
        ),
        (
            "Issues still open",
            _count(issues and issues.open),
            None,
            _change(issues and issues.open_change, since),
        ),
    ]
    metric_row(metrics)
    if totals.percent is None and pages > 1:
        st.caption(
            "The combined % of target shows when every page has data and a "
            "target, and all count progress the same way."
        )


def main() -> None:
    """Draw the Project Overview page."""
    page_header(
        TITLE,
        "Fieldwork progress and data quality across the project's surveys.",
    )
    project_id = st.session_state.get("st_project_id")
    if not project_id:
        st.info("Select a project from the Start page.")
        st.stop()

    settings = load_summary_report(summary_report_path(project_id))
    page_names = ConfigurationService(project_id).get_page_names()
    pages = overview_pages(settings, page_names)
    if not settings.shows_overview([name_id(name) for name in page_names]):
        st.info(
            "Project Overview is off. Turn it on and include pages in the "
            "Summary Report section of Configure Checks."
        )
        st.stop()

    if settings.title:
        st.subheader(settings.title, anchor=False)
    if settings.description:
        st.markdown(settings.description)

    period, week_start = saved_comparison_period(
        get_cache_path(project_id, "settings", PROJECT_VIEW_FILE), project_id
    )
    comparison = Comparison(today=date.today(), period=period, week_start=week_start)

    section_header("Across all surveys", icon=":material/public:")
    totals_slot = st.container()
    caption_slot = st.empty()
    summaries = [_page_card(project_id, page, comparison) for page in pages]
    since = comparison.since if any(s.has_dates for s in summaries) else None
    with totals_slot:
        _render_totals(project_totals(summaries), len(summaries), since)
    caption_slot.caption(_period_caption(since, summaries))

    activity = project_activity(project_id, pages, comparison, summaries)
    section_header("Review effort", icon=":material/fact_check:")
    _render_effort(activity.effort, comparison.since)
    if activity.unavailable:
        st.caption(
            f":material/error: Left out: {', '.join(activity.unavailable)} "
            "(their logs could not be read)."
        )

    section_header("Weekly activity", icon=":material/bar_chart:")
    _render_weekly(activity)

    section_header("Survey details", icon=":material/insights:")
    _survey_details(project_id, pages, comparison, settings)


def _render_effort(effort: Effort, since: str) -> None:
    """Draw the review effort row, each figure with its change."""
    metric_row(
        [
            (
                "Corrections logged",
                f"{effort.corrections:,}",
                "Entries in the correction logs: values corrected or removed, "
                "rows removed and flags accepted.",
                _change(effort.corrections_change, since),
            ),
            (
                "Backcheck attributions",
                f"{effort.attributions:,}",
                "Backcheck mismatches attributed to an error source.",
                _change(effort.attributions_change, since),
            ),
            (
                "Reviewers",
                f"{effort.reviewers:,}",
                "People who logged a correction or an attribution.",
                _change(effort.reviewers_change, since),
            ),
            (
                "Days with review activity",
                f"{effort.review_days:,}",
                "Days with at least one correction logged.",
                _change(effort.review_days_change, since),
            ),
        ]
    )


def _weekly_frame(counts: Sequence[WeeklyCount]) -> pl.DataFrame:
    """The counts as a frame for a bar chart stacked by page."""
    return pl.DataFrame(
        {
            "Week": [c.week for c in counts],
            "Page": [c.page for c in counts],
            "Count": [c.count for c in counts],
        },
        schema={"Week": pl.Date, "Page": pl.String, "Count": pl.Int64},
    )


def _render_weekly_chart(title: str, counts: Sequence[WeeklyCount], empty: str) -> None:
    st.markdown(f"**{title}**")
    if not counts:
        st.caption(empty)
        return
    st.bar_chart(
        _weekly_frame(counts),
        x="Week",
        y="Count",
        color="Page",
        stack=True,
        x_label="Week starting",
        y_label="",
    )


def _render_weekly(activity: Activity) -> None:
    """Draw the weekly interviews and corrections, stacked by page."""
    left, right = st.columns(2)
    with left:
        _render_weekly_chart(
            "Interviews per week",
            activity.weekly_interviews,
            "Set a survey date on the Progress check to see interviews per week.",
        )
    with right:
        _render_weekly_chart(
            "Corrections per week",
            activity.weekly_corrections,
            "No corrections logged yet.",
        )
    st.caption(
        "Interviews by the week of their first completion (survey date); "
        "corrections by the week they were logged. Weeks start on Monday."
    )


@st.fragment
def _survey_details(
    project_id: str,
    pages: Sequence[PageRef],
    comparison: Comparison,
    settings: SummaryReportSettings,
) -> None:
    """Pick one included page and draw its details; only that page is computed."""
    by_name = {page.page_name: page for page in pages}
    chosen = st.segmented_control(
        "Survey",
        options=list(by_name),
        default=next(iter(by_name)),
        key=DETAILS_KEY,
        label_visibility="collapsed",
    )
    if chosen is None:
        st.caption("Pick a survey to see its details.")
        return
    page = by_name[chosen]
    with st.spinner("Computing the survey's details..."):
        details = safe_page_details(
            project_id,
            page,
            comparison,
            settings.breakdown_columns(page.page_name_id),
        )
    _render_details(details)
    if details.breakdown_columns:
        _breakdown_section(
            project_id, page, details.breakdown_columns, settings.suppression_threshold
        )


def _render_details(details: PageDetails) -> None:
    """Draw one page's details."""
    if details.error:
        st.error(details.error, icon=":material/error:")
        return
    if not details.has_data:
        st.info(NO_DATA, icon=":material/hourglass_empty:")
        return
    _render_detail_progress(details)
    _render_checks_table(details.checks, details.since)
    if details.backcheck is not None:
        _render_backcheck(details.backcheck, details.since)
    if details.logs_unavailable:
        st.error(
            "Could not read this page's correction or attribution log, so its "
            "review effort is not shown.",
            icon=":material/error:",
        )
        return
    _render_corrections_by_check(details.corrections_by_check)
    _render_actions(details.actions)


@st.fragment
def _breakdown_section(
    project_id: str, page: PageRef, columns: Sequence[str], threshold: int
) -> None:
    """Break the page down by one of its columns, chosen with a selector.

    A fragment, so choosing another column computes only the breakdown.
    """
    st.markdown("**Breakdown**")
    column = st.selectbox(
        "Break down by",
        options=list(columns),
        key=f"{BREAKDOWN_KEY}__{page.page_name_id}",
    )
    try:
        with st.spinner("Computing the breakdown..."):
            breakdown = page_breakdown(project_id, page, column, threshold)
    # UI boundary: one breakdown's failure must not stop the rest of Survey
    # details. The error is shown in its place; the details are only logged,
    # since the page is shown outside the field team (see CONTRIBUTING
    # "Error Handling Conventions").
    except Exception:
        logger.exception("Could not break page %r down", page.page_name)
        st.error(PAGE_ERROR, icon=":material/error:")
        return
    if breakdown is None:
        st.caption("This column can't be broken down now.")
        return
    _render_breakdown(breakdown)


def _breakdown_frame(breakdown: Breakdown) -> pl.DataFrame:
    """The breakdown table: each group's cells, then the page total.

    Target and % of target are shown when the groups have targets.
    """
    targets = breakdown.has_targets
    rows = [(group.label, *group.cells(targets)) for group in breakdown.groups]
    issues = NO_NUMBER if breakdown.issues is None else f"{breakdown.issues:,}"
    total = ["All submissions", f"{breakdown.submissions:,}", "100.0%", issues]
    schema = ["Group", "Submissions", "Share", "Open issues"]
    if targets:
        total += [_count(breakdown.target), _percent(breakdown.percent, 1)]
        schema += ["Target", "% of target"]
    rows.append(tuple(total))
    return pl.DataFrame(rows, schema=schema, orient="row")


def _render_breakdown(breakdown: Breakdown) -> None:
    if breakdown.suppressed:
        st.info(
            "Some values are hidden to protect respondent privacy. Groups with "
            f"fewer than {breakdown.threshold} submissions show "
            f'"<{breakdown.threshold}", and when only one group is hidden, '
            'the next smallest shows "hidden".',
            icon=":material/lock:",
        )
    st.dataframe(_breakdown_frame(breakdown), hide_index=True, width="stretch")
    shown = [g for g in breakdown.groups if g.hidden is Hidden.NONE]
    if shown:
        st.bar_chart(
            pl.DataFrame(
                {
                    "Group": [g.label for g in shown],
                    "Submissions": [g.count for g in shown],
                }
            ),
            x="Group",
            y="Submissions",
            horizontal=True,
            sort=False,
            x_label="",
            y_label="",
        )
    st.caption(_breakdown_caption(breakdown))
    st.caption(_targets_caption(breakdown))


# Why a breakdown's groups have no targets, by `Breakdown.no_targets`.
_NO_TARGETS = {
    "no tracking dataset": "This page's target doesn't come from a tracking "
    "file or master list, so groups have no targets.",
    "tracking dataset unusable": "The page's tracking dataset can't be used "
    "now (the Progress page says why), so groups have no targets.",
    "no match": "**{column}** isn't a unit or parent column of the page's "
    "tracking dataset, so groups have no targets.",
}


def _targets_caption(breakdown: Breakdown) -> str:
    """Say where group targets come from, or why there are none."""
    if breakdown.has_targets:
        return (
            "Targets come from the page's tracking dataset, as on the Progress "
            "page; % of target counts completed IDs. A group the tracking "
            f"dataset has no target for shows {NO_NUMBER}."
        )
    return _NO_TARGETS[breakdown.no_targets].format(column=breakdown.column)


def _breakdown_caption(breakdown: Breakdown) -> str:
    """Say which issues are counted by group; Missing Values never is."""
    if not breakdown.counted:
        caption = "No check that counts issues by group is set up on this page."
    else:
        caption = (
            f"Open issues are those {', '.join(breakdown.counted)} found in "
            "each group's rows; a record with a duplicated ID counts once."
        )
    caption += " Missing Values is left out."
    if breakdown.unplaced:
        caption += (
            f" {breakdown.unplaced:,} open issue"
            f"{'s are' if breakdown.unplaced != 1 else ' is'} on records no "
            "group shows, so they count only in All submissions."
        )
    if breakdown.unavailable:
        caption += (
            f" Left out: {', '.join(breakdown.unavailable)}, whose issues "
            "could not be counted."
        )
    return caption


def _render_detail_progress(details: PageDetails) -> None:
    st.markdown("**Progress**")
    progress = details.progress
    if progress is None:
        st.caption("Progress could not be computed.")
        return
    metric_row(
        [
            (f"Achieved ({progress.basis})", f"{progress.achieved:,}"),
            ("Target", _count(progress.target)),
            (
                "% of target",
                NO_NUMBER if progress.percent is None else f"{progress.percent:.1f}%",
            ),
        ]
    )
    if details.counts_submissions:
        st.info(
            "Progress counts unique IDs submitted, since no completion "
            "condition is set. Set one on the Progress check to count "
            "completed interviews.",
            icon=":material/info:",
        )
    if details.cumulative:
        st.plotly_chart(_cumulative_figure(details), width="stretch")
    else:
        st.caption("Set a survey date on the Progress check to see progress over time.")


def _cumulative_figure(details: PageDetails) -> go.Figure:
    """Cumulative completions against the target line."""
    fig = go.Figure()
    fig.add_trace(
        go.Scatter(
            x=[day for day, _ in details.cumulative],
            y=[count for _, count in details.cumulative],
            mode="lines+markers",
            name="Completed",
            line={"color": LINE_COLOR, "width": 2},
        )
    )
    if details.target_path:
        fig.add_trace(
            go.Scatter(
                x=[day for day, _ in details.target_path],
                y=[value for _, value in details.target_path],
                mode="lines",
                name="Target",
                line={"color": TARGET_COLOR, "dash": "dash"},
            )
        )
    fig.update_layout(
        height=300,
        margin={"l": 0, "r": 0, "t": 10, "b": 0},
        legend={"orientation": "h", "y": -0.2},
        yaxis_title="Cumulative",
    )
    return fig


def _checks_frame(checks: Sequence[CheckRow], since: str | None) -> pl.DataFrame:
    """The checks table: still open, resolved, flagged and the change."""
    frame = {
        "Check": [c.label for c in checks],
        "Still open": [
            "Could not compute" if c.failed else c.still_open for c in checks
        ],
        "Resolved": [c.resolved for c in checks],
        "Flagged": [c.flagged for c in checks],
    }
    if since is not None:
        frame["Change"] = [
            "; ".join(part for part in (c.change, c.resolved_change) if part)
            for c in checks
        ]
    return pl.DataFrame(frame)


def _render_checks_table(checks: Sequence[CheckRow], since: str | None) -> None:
    st.markdown("**Checks**")
    if not checks:
        st.caption("No checks that count issues are set up on this page.")
        return
    st.dataframe(_checks_frame(checks, since), hide_index=True, width="stretch")


def _percent(value: float | None, digits: int = 2) -> str:
    return NO_NUMBER if value is None else f"{value:.{digits}f}%"


def _render_backcheck(backcheck: BackcheckDetails, since: str | None) -> None:
    st.markdown("**Backchecks**")
    if backcheck.failed:
        st.caption("The backcheck figures could not be computed.")
        return
    target = backcheck.target_percent
    expected = backcheck.expected
    metric_row(
        [
            (
                "Error rate",
                _percent(backcheck.error_rate),
                "The total error rate, as on the Backchecks check.",
                _change(backcheck.error_rate_change, since, unit="pp"),
            ),
            (
                "Coverage",
                _percent(backcheck.coverage_percent, 1),
                "Eligible surveys backchecked.",
                None if target is None else f"Target {target:g}%",
            ),
            (
                "Backchecks done",
                f"{backcheck.backchecked:,}",
                None,
                None if expected is None else f"of {expected:,} expected",
            ),
            (
                "Mismatches attributed",
                f"{backcheck.attributed:,}",
                None,
                f"of {backcheck.mismatches:,} mismatches",
            ),
        ]
    )


def _render_corrections_by_check(counts: Sequence[tuple[str, int]]) -> None:
    st.markdown("**Corrections logged by check**")
    if not counts:
        st.caption("No corrections logged yet.")
        return
    st.bar_chart(
        pl.DataFrame(
            {"Check": [c for c, _ in counts], "Corrections": [n for _, n in counts]}
        ),
        x="Check",
        y="Corrections",
        horizontal=True,
        x_label="",
        y_label="",
    )


def _render_actions(actions: ActionCounts) -> None:
    st.markdown("**Effort by action**")
    metric_row(
        [
            ("Values corrected", f"{actions.values_corrected:,}"),
            ("Flags accepted", f"{actions.flags_accepted:,}"),
            ("Values removed", f"{actions.values_removed:,}"),
            ("Rows removed", f"{actions.rows_removed:,}"),
            ("Backcheck attributions", f"{actions.backcheck_attributions:,}"),
        ]
    )


def _period_caption(since: str | None, summaries: list[PageSummary]) -> str:
    """Say what the changes compare with, and why the totals may have none."""
    if since is None:
        return "Set a date column in a page's Summary settings to see changes."
    caption = f"Changes since {since}, the comparison period chosen on Summary."
    if not all(s.has_dates for s in summaries if s.has_data):
        caption += " Totals show a change only when every page has a date column."
    return caption


if "pytest" not in sys.modules:
    main()
