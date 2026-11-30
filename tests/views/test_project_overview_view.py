"""The Project Overview page draws the overview the builder returns."""

from datetime import date
from unittest.mock import Mock, patch

import pytest

from datasure.overview.activity import WeeklyCount
from datasure.overview.builder import (
    PAGE_ERROR,
    Backcheck,
    Issues,
    PageRef,
    PageSummary,
    Progress,
    Totals,
)
from datasure.views import project_overview_view as view

PAGE = PageRef(1, "Household", "household")


@pytest.fixture
def st(monkeypatch):
    import streamlit

    for name in ("info", "error", "progress", "caption", "markdown"):
        monkeypatch.setattr(streamlit, name, Mock())
    return streamlit


@pytest.fixture
def metric_row():
    with patch.object(view, "metric_row") as mocked:
        yield mocked


def _labels(metric_row) -> list[str]:
    return [metric[0] for metric in metric_row.call_args[0][0]]


def _values(metric_row) -> dict[str, str]:
    return {metric[0]: metric[1] for metric in metric_row.call_args[0][0]}


class TestCard:
    def test_a_page_with_no_data_says_so_instead_of_zeros(self, st, metric_row):
        view._render_card(PageSummary(PAGE), None)

        st.info.assert_called_once()
        assert st.info.call_args[0][0] == "No data loaded yet"
        metric_row.assert_not_called()

    def test_a_page_that_failed_shows_the_error(self, st, metric_row):
        view._render_card(PageSummary(PAGE, error=PAGE_ERROR), None)

        assert st.error.call_args[0][0] == PAGE_ERROR
        metric_row.assert_not_called()

    def test_the_figures_and_their_changes(self, st, metric_row):
        summary = PageSummary(
            PAGE,
            has_data=True,
            progress=Progress(30, 100, "completed interviews", change=4),
            latest_submission=date(2026, 11, 29),
            issues=Issues(open=3, resolved=7, open_change=1, resolved_change=2),
            backcheck=Backcheck(configured=True, error_rate=4.256),
            has_dates=True,
        )

        view._render_card(summary, "yesterday")

        assert st.progress.call_args[0][0] == pytest.approx(0.3)
        assert "30 of 100" in st.progress.call_args.kwargs["text"]
        assert "completed interviews" in st.progress.call_args.kwargs["text"]
        assert _values(metric_row) == {
            "Latest submission": "29 Nov 2026",
            "Issues still open": "3",
            "Issues resolved": "7",
            "Backcheck error rate": "4.26%",
        }
        notes = {m[0]: m[3] for m in metric_row.call_args[0][0] if len(m) > 3}
        assert notes == {
            "Issues still open": "+1 since yesterday",
            "Issues resolved": "+2 since yesterday",
        }

    def test_backchecks_not_configured(self, st, metric_row):
        summary = PageSummary(PAGE, has_data=True, progress=Progress(3, None, "x"))

        view._render_card(summary, None)

        assert _values(metric_row)["Backcheck error rate"] == "Not configured"
        assert _values(metric_row)["Issues still open"] == "—"

    def test_checks_left_out_are_named_without_their_reason(self, st, metric_row):
        summary = PageSummary(
            PAGE,
            has_data=True,
            progress=Progress(3, None, "unique IDs"),
            unavailable=("GPS Checks",),
        )

        view._render_card(summary, None)

        captions = " ".join(c[0][0] for c in st.caption.call_args_list)
        assert "GPS Checks" in captions


class TestTotals:
    def test_the_combined_percentage_shows_with_a_combined_target(self, st, metric_row):
        totals = Totals(interviews=50, target=200, percent=25.0, percent_change=1.5)

        view._render_totals(totals, pages=2, since="yesterday")

        assert _labels(metric_row) == [
            "Interviews",
            "% of combined target",
            "Issues found",
            "Issues resolved",
            "Issues still open",
        ]
        assert _values(metric_row)["% of combined target"] == "25.0%"

    def test_the_combined_percentage_is_hidden_without_one(self, st, metric_row):
        view._render_totals(Totals(interviews=50), pages=2, since=None)

        assert "% of combined target" not in _labels(metric_row)
        captions = " ".join(c[0][0] for c in st.caption.call_args_list)
        assert "count progress the same way" in captions


class TestPeriodCaption:
    def test_says_when_a_page_has_no_date_column(self):
        dated = PageSummary(PAGE, has_data=True, has_dates=True)
        undated = PageSummary(PageRef(2, "Individual", "individual"), has_data=True)

        caption = view._period_caption("yesterday", [dated, undated])

        assert caption.startswith("Changes since yesterday")
        assert "every page has a date column" in caption

    def test_without_dates_it_says_how_to_get_changes(self):
        caption = view._period_caption(None, [PageSummary(PAGE, has_data=True)])

        assert "Set a date column" in caption

    def test_a_zero_change_reads_as_no_change(self):
        assert view._change(0, "yesterday") == "No change since yesterday"
        assert view._change(-2, "yesterday") == "-2 since yesterday"


class TestWeeklyChart:
    MONDAY = date(2026, 11, 23)
    NEXT_MONDAY = date(2026, 11, 30)

    def test_one_page_is_orange_without_a_legend(self):
        fig = view._weekly_figure([WeeklyCount(self.MONDAY, "Household", 4)])

        (bar,) = fig.data
        assert bar.marker.color == view.ORANGE
        assert fig.layout.showlegend is False

    def test_pages_stack_with_the_first_in_orange(self):
        fig = view._weekly_figure(
            [
                WeeklyCount(self.MONDAY, "Household", 4),
                WeeklyCount(self.MONDAY, "Individual", 2),
                WeeklyCount(self.NEXT_MONDAY, "Household", 1),
            ]
        )

        assert [bar.name for bar in fig.data] == ["Household", "Individual"]
        assert fig.data[0].marker.color == view.ORANGE
        assert fig.data[1].marker.color != view.ORANGE
        assert list(fig.data[0].y) == [4, 1]
        assert fig.layout.barmode == "stack"

    def test_the_count_axis_never_goes_below_zero(self):
        fig = view._weekly_figure([WeeklyCount(self.MONDAY, "Household", 1)])

        assert fig.layout.yaxis.rangemode == "nonnegative"
