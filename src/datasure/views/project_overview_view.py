"""Project Overview: aggregate figures across the included HFC pages.

Built for PIs and donors, so it shows totals only: never rows, respondent
or enumerator IDs, GPS points, free text, column names or reviewer names.
The figures come from `overview.builder`; this page only draws them.
"""

import sys
from datetime import date

import streamlit as st

from datasure.checks.health import saved_comparison_period
from datasure.overview.builder import (
    Comparison,
    Issues,
    PageRef,
    PageSummary,
    Totals,
    overview_pages,
    project_totals,
    safe_page_summary,
)
from datasure.overview.settings import load_summary_report, summary_report_path
from datasure.utils.cache_utils import get_cache_path
from datasure.utils.config_utils import ConfigurationService
from datasure.utils.names import name_id
from datasure.utils.nav_ui import PROJECT_VIEW_FILE
from datasure.utils.ui_utils import metric_row, page_header, section_header

TITLE = "Project Overview"
NO_DATA = "No data loaded yet"
NO_NUMBER = "—"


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
