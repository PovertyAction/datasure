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
from plotly.subplots import make_subplots

from datasure.checks.health import saved_comparison_period
from datasure.overview.activity import ActionCounts, Effort
from datasure.overview.breakdowns import (
    NO_NUMBER,
    Breakdown,
    page_breakdown,
)
from datasure.overview.builder import (
    PAGE_ERROR,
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
    CheckResolution,
    CheckRow,
    PageDetails,
    safe_page_details,
)
from datasure.overview.fieldwork import CellState, FieldworkGrid
from datasure.overview.layout import card_rows
from datasure.overview.projection import Projection
from datasure.overview.settings import (
    SummaryReportSettings,
    load_summary_report,
    summary_report_path,
)
from datasure.utils.cache_utils import get_cache_path
from datasure.utils.config_utils import ConfigurationService
from datasure.utils.names import name_id
from datasure.utils.nav_ui import PROJECT_VIEW_FILE
from datasure.utils.ui_utils import (
    metric_row,
    page_header,
    section_header,
    stat_list,
)

logger = logging.getLogger(__name__)

# IPA orange for interviews and what is still open; IPA green for
# corrections, the schedule and what is resolved.
ORANGE = "#f26529"
GREEN = "#155240"
GREY = "#8c8c8c"
# Heatmap cells: in range with none, and after the last submission.
ZERO_CELL = "#e4e4e4"
AFTER_CELL = "#f7f7f7"
# Sequential scales, light to the brand color, for the heatmap's two bands.
INTERVIEW_SCALE = [[0.0, "#fde3d6"], [1.0, ORANGE]]
CORRECTION_SCALE = [[0.0, "#d4e5de"], [1.0, GREEN]]
# Heatmap cell size in pixels, for the figure height.
CELL_PX = 18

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
        return "Not set up"
    if backcheck.error_rate is None:
        return NO_NUMBER
    return f"{backcheck.error_rate:.1f}%"


def _short_date(day: date | None, today: date) -> str:
    """A date without its year when it is this year, such as "14 Dec"."""
    if day is None:
        return NO_NUMBER
    return f"{day:%d %b}" if day.year == today.year else f"{day:%d %b %Y}"


def _note(value: int | None, since: str | None) -> str:
    """A change as a card's short grey note, such as "+2"; empty without one.

    The period it is measured over is named in the caption above the cards.
    """
    if value is None or since is None or value == 0:
        return ""
    return f"{value:+,}"


def _render_card(summary: PageSummary, since: str | None, today: date) -> None:
    """Draw one page's card from its summary, as label-value lines.

    A card can be a third of the page wide, or narrower on a small screen,
    so it uses `stat_list`, whose lines wrap, not `metric_row` tiles.
    """
    st.markdown(f"**{summary.page.page_name}**")
    if summary.error:
        st.error(summary.error, icon=":material/error:")
        return
    if not summary.has_data:
        st.info(NO_DATA, icon=":material/hourglass_empty:")
        return
    _render_progress(summary, since)
    issues = summary.issues or Issues()
    stat_list(
        [
            (
                "Latest submission",
                _short_date(summary.latest_submission, today),
            ),
            (
                "Issues still open",
                _count(summary.issues and issues.open),
                "Duplicates, outliers, constraint violations, GPS outliers and "
                "backcheck mismatches not yet resolved.",
                _note(issues.open_change, since),
            ),
            (
                "Issues resolved",
                _count(summary.issues and issues.resolved),
                "Corrected, accepted or attributed.",
                _note(issues.resolved_change, since),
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
        _render_card(
            summary,
            comparison.since if summary.has_dates else None,
            comparison.today,
        )
    return summary


def _page_cards(
    project_id: str, pages: Sequence[PageRef], comparison: Comparison
) -> list[PageSummary]:
    """Draw the cards in balanced rows of at most three, all the same width."""
    rows = card_rows(len(pages))
    remaining = iter(pages)
    summaries = []
    for count in rows:
        columns = st.columns(rows[0])
        for column, page in zip(columns[:count], remaining, strict=False):
            with column:
                summaries.append(_page_card(project_id, page, comparison))
    return summaries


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
    summaries = _page_cards(project_id, pages, comparison)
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

    section_header("Fieldwork activity", icon=":material/calendar_month:")
    _render_fieldwork(activity.fieldwork)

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


# The state band's value for a grey and a near-white cell.
_STATE_Z = {CellState.ZERO: 0, CellState.AFTER: 1}


def _band(
    grid: FieldworkGrid, counts: dict, noun: str
) -> tuple[list[list], list[list], list[list]]:
    """One band's count and state matrices (rows by columns) and hover text.

    Counts are kept only on shaded cells; states are 0 for a grey cell
    and 1 for a near-white one, None elsewhere.
    """
    shade, state, hover = [], [], []
    for row in range(7):
        shade_row, state_row, hover_row = [], [], []
        for column in range(len(grid.weeks)):
            day = grid.day_at(row, column)
            cell = grid.state(day, counts)
            count = counts.get(day, 0)
            shade_row.append(count if cell is CellState.COUNT else None)
            state_row.append(_STATE_Z.get(cell))
            hover_row.append(
                ""
                if cell is CellState.BEFORE
                else f"{day:%a %d %b %Y}<br>{count:,} {noun}"
            )
        shade.append(shade_row)
        state.append(state_row)
        hover.append(hover_row)
    return shade, state, hover


def _fieldwork_figure(grid: FieldworkGrid) -> go.Figure:
    """Interviews and corrections per day: weeks across, weekdays down.

    Each field end date is a dashed line on the right edge of its week's
    column, through both bands, with its cell outlined.
    """
    fig = make_subplots(
        rows=2,
        cols=1,
        shared_xaxes=True,
        vertical_spacing=0.08,
        row_titles=("Interviews", "Corrections"),
    )
    columns = list(range(len(grid.weeks)))
    bands = (
        (grid.interviews, "interviews", INTERVIEW_SCALE),
        (grid.corrections, "corrections", CORRECTION_SCALE),
    )
    for number, (counts, noun, scale) in enumerate(bands, start=1):
        shade, state, hover = _band(grid, counts, noun)
        common = {
            "x": columns,
            "y": list(range(7)),
            "xgap": 2,
            "ygap": 2,
            "showscale": False,
            "text": hover,
            "hovertemplate": "%{text}<extra></extra>",
        }
        fig.add_trace(
            go.Heatmap(
                z=state,
                colorscale=[[0.0, ZERO_CELL], [1.0, AFTER_CELL]],
                zmin=0,
                zmax=1,
                name=f"{noun} (none)",
                **common,
            ),
            row=number,
            col=1,
        )
        fig.add_trace(
            go.Heatmap(
                z=shade,
                colorscale=scale,
                zmin=0,
                # From the cells drawn: a count outside these weeks would
                # wash out the shading of every day shown.
                zmax=max((n for row in shade for n in row if n), default=1),
                name=noun.capitalize(),
                **common,
            ),
            row=number,
            col=1,
        )
        fig.update_yaxes(
            tickvals=[row for row, _ in grid.labelled_rows],
            ticktext=[name for _, name in grid.labelled_rows],
            autorange="reversed",
            scaleanchor=f"x{'' if number == 1 else number}",
            constrain="domain",
            showgrid=False,
            zeroline=False,
            row=number,
            col=1,
        )
        for line in grid.end_lines:
            fig.add_shape(
                type="rect",
                x0=line.column - 0.5,
                x1=line.column + 0.5,
                y0=line.row - 0.5,
                y1=line.row + 0.5,
                line={"color": GREY, "width": 2},
                row=number,
                col=1,
            )
    for line in grid.end_lines:
        fig.add_shape(
            type="line",
            x0=line.column + 0.5,
            x1=line.column + 0.5,
            xref="x",
            y0=0,
            y1=1,
            yref="paper",
            line={"color": GREY, "dash": "dash", "width": 1.5},
        )
        fig.add_annotation(
            x=line.column + 0.5,
            xref="x",
            y=-0.04,
            yref="paper",
            yanchor="top",
            showarrow=False,
            font={"size": 11, "color": GREY},
            text=f"Ends {line.day:%d %b}: {', '.join(line.pages)}",
        )
    fig.update_xaxes(
        tickvals=[column for column, _ in grid.month_labels],
        ticktext=[name for _, name in grid.month_labels],
        side="top",
        showgrid=False,
        zeroline=False,
        row=1,
        col=1,
    )
    fig.update_xaxes(showticklabels=False, showgrid=False, zeroline=False, row=2)
    fig.update_layout(
        height=2 * 7 * CELL_PX + 140,
        margin={"l": 0, "r": 40, "t": 30, "b": 40 if grid.end_lines else 10},
        plot_bgcolor="rgba(0,0,0,0)",
    )
    return fig


def _fieldwork_figures(
    grid: FieldworkGrid,
) -> list[tuple[str, str, str | None, str | None]]:
    """The side figures: fieldwork days, interviews per fieldwork day, busiest day."""
    per_day = grid.per_fieldwork_day
    busiest = grid.busiest
    return [
        (
            "Fieldwork days",
            f"{grid.fieldwork_days:,}",
            "Days with interviews, of the days from the first submission to the last.",
            f"of {grid.days_in_range:,} days in range",
        ),
        (
            "Interviews per fieldwork day",
            NO_NUMBER if per_day is None else f"{per_day:,.1f}",
            None,
            None,
        ),
        (
            "Busiest day",
            NO_NUMBER if busiest is None else f"{busiest[0]:%a %d %b}",
            None,
            None if busiest is None else f"{busiest[1]:,} interviews",
        ),
    ]


def _fieldwork_caption(grid: FieldworkGrid) -> str:
    """The legend for the cell states and lines, and what the grid leaves out."""
    caption = (
        "Interviews by the day of their first completion (survey date); "
        "corrections by the day they were logged. Darker cells have more. "
        "Grey: none that day. Near-white: after the last submission. "
        "Blank: before the first submission."
    )
    if grid.end_lines:
        caption += " Dashed line: a field end date, its day outlined."
    outside = grid.corrections_outside
    if outside:
        caption += (
            f" {outside:,} correction{'s' if outside != 1 else ''} logged "
            "outside these weeks are not shown."
        )
    return caption


def _render_fieldwork(grid: FieldworkGrid | None) -> None:
    """Draw the daily heatmap with its side figures and legend."""
    if grid is None:
        st.caption(
            "Set a survey date on the Progress check, or log corrections, to "
            "see fieldwork activity."
        )
        return
    chart, side = st.columns([5, 1])
    with chart:
        st.plotly_chart(_fieldwork_figure(grid), width="stretch")
    with side:
        stat_list(_fieldwork_figures(grid))
    st.caption(_fieldwork_caption(grid))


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
    _render_checks_table(details)
    if details.backcheck is not None:
        _render_backcheck(details.backcheck, details.since)
    if details.logs_unavailable:
        st.error(
            "Could not read this page's correction or attribution log, so its "
            "review effort is not shown.",
            icon=":material/error:",
        )
        return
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
    projected = details.projection
    if projected is None:
        st.caption("Set a survey date on the Progress check to see progress over time.")
        return
    st.plotly_chart(_progress_figure(details.cumulative, projected), width="stretch")
    st.caption(_projection_caption(projected))


def _fill(color: str) -> str:
    """`color`, a #rrggbb hex, as a faint fill."""
    red, green, blue = (int(color[i : i + 2], 16) for i in (1, 3, 5))
    return f"rgba({red},{green},{blue},0.18)"


def _gap_traces(
    cumulative: Sequence[tuple[date, int]], projected: Projection
) -> list[go.Scatter]:
    """Shade the gap between Completed and Schedule: orange behind, green ahead.

    Each shade fills from a hidden base line up to the higher of the two,
    which is only above the base where that side leads.
    """
    days = [day for day, _ in cumulative]
    done = [count for _, count in cumulative]
    scheduled = [projected.schedule_at(day) for day in days]
    upper = [max(a, b) for a, b in zip(done, scheduled, strict=True)]
    hidden = {"mode": "lines", "line": {"width": 0}, "hoverinfo": "skip"}
    traces = []
    for base, color in ((done, ORANGE), (scheduled, GREEN)):
        traces.append(go.Scatter(x=days, y=base, showlegend=False, **hidden))
        traces.append(
            go.Scatter(
                x=days,
                y=upper,
                fill="tonexty",
                fillcolor=_fill(color),
                showlegend=False,
                **hidden,
            )
        )
    return traces


def _progress_figure(
    cumulative: Sequence[tuple[date, int]], projected: Projection
) -> go.Figure:
    """Completed against the target, the schedule and where the pace leads."""
    fig = go.Figure()
    if projected.has_schedule:
        for trace in _gap_traces(cumulative, projected):
            fig.add_trace(trace)
        fig.add_trace(
            go.Scatter(
                x=[projected.first, projected.end],
                y=[0, projected.target],
                mode="lines",
                name="Schedule",
                line={"color": GREEN, "dash": "dash", "width": 2},
            )
        )
    fig.add_trace(
        go.Scatter(
            x=[day for day, _ in cumulative],
            y=[count for _, count in cumulative],
            mode="lines",
            name="Completed",
            line={"color": ORANGE, "width": 3},
        )
    )
    line = projected.pace_line
    if line:
        (_, _), (end, value) = line
        label = (
            f"<b>{value:,.0f}</b> by {end:%d %b}"
            if projected.end is not None
            else f"At this pace: {end:%d %b %Y}"
        )
        fig.add_trace(
            go.Scatter(
                x=[day for day, _ in line],
                y=[count for _, count in line],
                mode="lines",
                name="At current pace",
                line={"color": ORANGE, "dash": "dot", "width": 2},
            )
        )
        fig.add_annotation(
            x=end, y=value, text=label, showarrow=False, xanchor="left", xshift=4
        )
    if projected.target:
        fig.add_hline(
            y=projected.target,
            line={"color": GREY, "dash": "dot", "width": 1.5},
            annotation_text=f"Target {projected.target:,}",
            annotation_position="top left",
        )
    fig.update_layout(
        height=320,
        margin={"l": 0, "r": 90, "t": 10, "b": 0},
        legend={"orientation": "h", "y": -0.15},
        yaxis_title="Completed to date",
    )
    fig.update_yaxes(rangemode="nonnegative", tickformat=",d")
    return fig


def _projection_caption(projected: Projection) -> str:
    """Say how far behind or ahead, the pace and where it leads."""
    days = projected.pace_days
    pace = f"{projected.pace:,.1f} a day over the last {days} day{'s' * (days != 1)}"
    if projected.reached:
        return f"The target of {projected.target:,} is reached. Pace: {pace}."
    if not projected.target:
        return f"Pace: {pace}. Set a target on the Progress check to see a projection."
    if projected.end is not None:
        caption = _end_caption(projected, pace)
        if not projected.has_schedule:
            return caption
        ahead = projected.ahead
        position = (
            "On schedule"
            if round(ahead) == 0
            else f"{abs(ahead):,.0f} {'ahead of' if ahead > 0 else 'behind'} schedule"
        )
        return f"{position}. {caption}"
    if projected.finish is None:
        return (
            f"No completions over the last {days} days, so there is no finish "
            "date to project. Set a field end date on the Progress check to "
            "see a schedule."
        )
    return (
        f"No field end date is set. At {pace}, the target is reached around "
        f"{projected.finish:%d %b %Y}. Set a field end date on the Progress "
        "check to see a schedule."
    )


def _end_caption(projected: Projection, pace: str) -> str:
    """Where the pace leads by the field end date, or, past it, the total.

    Past the end date the total includes completions after it, so it is
    dated by the last submission rather than presented as the end date's.
    """
    if projected.end < projected.last:
        share = projected.completed / projected.target * 100
        return (
            f"{projected.completed:,} ({share:.0f}% of the target) by "
            f"{projected.last:%d %b %Y}, after the field end date of "
            f"{projected.end:%d %b %Y}. Pace: {pace}."
        )
    return (
        f"At {pace}, about {projected.projected:,.0f} "
        f"({projected.projected_percent:.0f}% of the target) by "
        f"{projected.end:%d %b %Y}."
    )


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


def _resolution_figure(rows: Sequence[CheckResolution]) -> go.Figure:
    """One 100% bar per check, resolved then still open, most open at the top."""
    labels = [row.label for row in rows]
    fig = go.Figure()
    for name, color, counts in (
        ("Resolved", GREEN, [row.resolved for row in rows]),
        ("Still open", ORANGE, [row.still_open for row in rows]),
    ):
        fig.add_trace(
            go.Bar(
                y=labels,
                x=counts,
                name=name,
                orientation="h",
                marker_color=color,
                text=[f"{count:,}" if count else "" for count in counts],
                textposition="inside",
                insidetextanchor="middle",
                # barnorm="percent" turns %{x} into a share; show the count.
                customdata=counts,
                hovertemplate=f"%{{y}}<br>{name}: %{{customdata:,}}<extra></extra>",
            )
        )
    fig.update_layout(
        barmode="stack",
        barnorm="percent",
        height=60 + 40 * len(rows),
        margin={"l": 0, "r": 0, "t": 10, "b": 0},
        legend={"orientation": "h", "y": -0.2},
    )
    fig.update_xaxes(ticksuffix="%", range=[0, 100])
    fig.update_yaxes(autorange="reversed")
    return fig


def _render_checks_table(details: PageDetails) -> None:
    checks = details.checks
    st.markdown("**Issues resolved by check**")
    if not checks:
        st.caption("No checks that count issues are set up on this page.")
        return
    resolution = details.resolution
    if resolution:
        st.plotly_chart(_resolution_figure(resolution), width="stretch")
    else:
        st.caption("No issues flagged yet.")
    st.dataframe(_checks_frame(checks, details.since), hide_index=True, width="stretch")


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
