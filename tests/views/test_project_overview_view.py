"""The Project Overview page draws the overview the builder returns."""

from datetime import date
from unittest.mock import Mock, patch

import pytest

from datasure.checks.health_period import Weekday
from datasure.overview.builder import (
    PAGE_ERROR,
    Backcheck,
    Issues,
    PageRef,
    PageSummary,
    Progress,
    Totals,
)
from datasure.overview.details import CheckResolution
from datasure.overview.fieldwork import PageFieldwork, fieldwork_grid
from datasure.overview.projection import projection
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


TODAY = date(2026, 11, 30)


@pytest.fixture
def stat_list():
    with patch.object(view, "stat_list") as mocked:
        yield mocked


class TestCard:
    def test_a_page_with_no_data_says_so_instead_of_zeros(self, st, stat_list):
        view._render_card(PageSummary(PAGE), None, TODAY)

        st.info.assert_called_once()
        assert st.info.call_args[0][0] == "No data loaded yet"
        stat_list.assert_not_called()

    def test_a_page_that_failed_shows_the_error(self, st, stat_list):
        view._render_card(PageSummary(PAGE, error=PAGE_ERROR), None, TODAY)

        assert st.error.call_args[0][0] == PAGE_ERROR
        stat_list.assert_not_called()

    def test_the_figures_as_short_lines_with_their_changes(self, st, stat_list):
        summary = PageSummary(
            PAGE,
            has_data=True,
            progress=Progress(30, 100, "completed interviews", change=4),
            latest_submission=date(2026, 11, 29),
            issues=Issues(open=3, resolved=7, open_change=1, resolved_change=0),
            backcheck=Backcheck(configured=True, error_rate=68.826),
            has_dates=True,
        )

        view._render_card(summary, "yesterday", TODAY)

        assert st.progress.call_args[0][0] == pytest.approx(0.3)
        assert "30 of 100" in st.progress.call_args.kwargs["text"]
        assert "completed interviews" in st.progress.call_args.kwargs["text"]
        assert _values(stat_list) == {
            "Latest submission": "29 Nov",
            "Issues still open": "3",
            "Issues resolved": "7",
            "Backcheck error rate": "68.8%",
        }
        notes = {m[0]: m[3] for m in stat_list.call_args[0][0] if len(m) > 3}
        # No change shows no note; the period is in the caption above.
        assert notes == {"Issues still open": "+1", "Issues resolved": ""}

    def test_a_date_from_another_year_keeps_its_year(self, st, stat_list):
        summary = PageSummary(PAGE, has_data=True, latest_submission=date(2025, 12, 30))

        view._render_card(summary, None, TODAY)

        assert _values(stat_list)["Latest submission"] == "30 Dec 2025"

    def test_backchecks_not_set_up(self, st, stat_list):
        summary = PageSummary(PAGE, has_data=True, progress=Progress(3, None, "x"))

        view._render_card(summary, None, TODAY)

        assert _values(stat_list)["Backcheck error rate"] == "Not set up"
        assert _values(stat_list)["Issues still open"] == "—"
        notes = {m[0]: m[3] for m in stat_list.call_args[0][0] if len(m) > 3}
        assert set(notes.values()) == {""}

    def test_checks_left_out_are_named_without_their_reason(self, st, stat_list):
        summary = PageSummary(
            PAGE,
            has_data=True,
            progress=Progress(3, None, "unique IDs"),
            unavailable=("GPS Checks",),
        )

        view._render_card(summary, None, TODAY)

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


# Wednesday 4 to Tuesday 17 November 2026.
FIRST, LAST = date(2026, 11, 4), date(2026, 11, 17)


def _grid(end=None, corrections=None):
    page = PageFieldwork("Household", {FIRST: 3, LAST: 1}, FIRST, LAST, end)
    return fieldwork_grid([page], corrections or {FIRST: 2}, Weekday.MONDAY)


class TestFieldworkHeatmap:
    def test_two_bands_in_orange_and_green(self):
        fig = view._fieldwork_figure(_grid())

        shaded = [
            trace for trace in fig.data if trace.name in {"Interviews", "Corrections"}
        ]
        assert [trace.name for trace in shaded] == ["Interviews", "Corrections"]
        assert shaded[0].colorscale[-1][1] == view.ORANGE
        assert shaded[1].colorscale[-1][1] == view.GREEN

    def test_cells_are_counts_with_weekdays_down_and_weeks_across(self):
        fig = view._fieldwork_figure(_grid())

        interviews = next(t for t in fig.data if t.name == "Interviews")
        # Wednesday is the third row; the first week the first column.
        assert interviews.z[2][0] == 3
        assert interviews.z[0][0] is None
        assert interviews.text[2][0] == "Wed 04 Nov 2026<br>3 interviews"

    def test_the_colour_scale_ignores_counts_outside_the_weeks(self):
        grid = _grid(corrections={FIRST: 2, date(2026, 12, 30): 50})

        fig = view._fieldwork_figure(grid)

        corrections = next(t for t in fig.data if t.name == "Corrections")
        assert corrections.zmax == 2

    def test_cell_states_shade_grey_and_near_white(self):
        fig = view._fieldwork_figure(_grid())

        states = fig.data[0]
        # Thursday 5 November: in range with none; Wednesday 18: after.
        assert states.z[3][0] == 0
        assert states.z[2][2] == 1
        # Monday 2 November: before the first submission, blank.
        assert states.z[0][0] is None
        assert states.text[0][0] == ""

    def test_an_end_date_draws_a_dashed_line_naming_its_pages(self):
        fig = view._fieldwork_figure(_grid(end=date(2026, 11, 20)))

        lines = [shape for shape in fig.layout.shapes if shape.type == "line"]
        assert len(lines) == 1
        assert lines[0].line.dash == "dash"
        # The right edge of the third week's column.
        assert lines[0].x0 == 2.5
        assert "Household" in fig.layout.annotations[-1].text

    def test_the_side_figures(self):
        figures = {
            label: (value, note)
            for label, value, _, note in view._fieldwork_figures(_grid())
        }

        assert figures["Fieldwork days"] == ("2", "of 14 days in range")
        assert figures["Interviews per fieldwork day"][0] == "2.0"
        assert figures["Busiest day"] == ("Wed 04 Nov", "3 interviews")

    def test_the_caption_counts_corrections_outside_the_weeks(self):
        caption = view._fieldwork_caption(_grid(corrections={date(2026, 12, 30): 2}))

        assert "2 corrections logged outside these weeks" in caption


def _daily(per_day, start=date(2026, 11, 1)):
    total, points = 0, []
    for offset, count in enumerate(per_day):
        total += count
        points.append((date.fromordinal(start.toordinal() + offset), total))
    return points


class TestProgressChart:
    END = date(2026, 11, 30)

    def test_completed_schedule_and_pace_with_an_end_date(self):
        cumulative = _daily([2] * 11)
        fig = view._progress_figure(cumulative, projection(cumulative, 100, self.END))

        named = {trace.name: trace for trace in fig.data if trace.name}
        assert named["Completed"].mode == "lines"
        assert named["Completed"].line.color == view.ORANGE
        assert named["Schedule"].line.dash == "dash"
        assert named["At current pace"].line.dash == "dot"
        assert list(named["At current pace"].y) == [22, 60]
        assert any("<b>60</b> by 30 Nov" in a.text for a in fig.layout.annotations)
        assert any(a.text == "Target 100" for a in fig.layout.annotations)

    def test_the_gap_is_shaded_orange_behind_and_green_ahead(self):
        cumulative = _daily([2] * 11)
        fig = view._progress_figure(cumulative, projection(cumulative, 100, self.END))

        fills = [trace.fillcolor for trace in fig.data if trace.fill == "tonexty"]
        assert fills == [view._fill(view.ORANGE), view._fill(view.GREEN)]

    def test_without_an_end_date_the_pace_runs_to_the_target(self):
        cumulative = _daily([2] * 11)
        projected = projection(cumulative, 100)
        fig = view._progress_figure(cumulative, projected)

        assert "Schedule" not in {trace.name for trace in fig.data}
        assert any(
            "At this pace: 20 Dec 2026" in a.text for a in fig.layout.annotations
        )
        assert "No field end date" in view._projection_caption(projected)

    def test_the_caption_says_how_far_behind(self):
        cumulative = _daily([2] * 11)

        caption = view._projection_caption(projection(cumulative, 100, self.END))

        assert caption.startswith("12 behind schedule")
        assert "60% of the target" in caption
        assert "over the last 11 days" in caption

    def test_the_caption_names_the_pace_window(self):
        cumulative = _daily([1] * 30)

        caption = view._projection_caption(projection(cumulative, 100))

        assert "1.0 a day over the last 14 days" in caption

    def test_past_the_end_date_the_total_is_dated_by_the_last_submission(self):
        cumulative = _daily([2] * 11)  # 1 to 11 November

        caption = view._projection_caption(
            projection(cumulative, 100, date(2026, 11, 5))
        )

        assert "22 (22% of the target) by 11 Nov 2026" in caption
        assert "after the field end date of 05 Nov 2026" in caption
        assert caption.startswith("78 behind schedule")

    def test_zero_pace_says_there_is_no_finish(self):
        cumulative = _daily([5] + [0] * 14)

        caption = view._projection_caption(projection(cumulative, 100))

        assert "no finish date" in caption


class TestResolutionChart:
    def test_resolved_and_still_open_as_100_percent_bars(self):
        rows = [CheckResolution("Outliers", 1, 9), CheckResolution("GPS", 5, 5)]

        fig = view._resolution_figure(rows)

        resolved, still_open = fig.data
        assert (resolved.name, resolved.marker.color) == ("Resolved", view.GREEN)
        assert (still_open.name, still_open.marker.color) == ("Still open", view.ORANGE)
        assert fig.layout.barnorm == "percent"
        assert list(still_open.text) == ["9", "5"]
        # The first check, with the most still open, at the top.
        assert list(resolved.y) == ["Outliers", "GPS"]
        assert fig.layout.yaxis.autorange == "reversed"

    def test_the_hover_shows_counts_not_shares(self):
        rows = [CheckResolution("Outliers", 1, 9)]

        resolved, still_open = view._resolution_figure(rows).data

        assert list(resolved.customdata) == [1]
        assert list(still_open.customdata) == [9]
        assert "%{customdata:,}" in still_open.hovertemplate
