"""The daily fieldwork heatmap's grid: weeks, cells, end dates and figures."""

from datetime import date

import pytest

from datasure.checks.health_period import Weekday
from datasure.overview.fieldwork import CellState, PageFieldwork, fieldwork_grid

# Wednesday 4 to Tuesday 17 November 2026.
FIRST, LAST = date(2026, 11, 4), date(2026, 11, 17)


def _page(name="Household", interviews=None, first=FIRST, last=LAST, end=None):
    return PageFieldwork(
        page=name,
        interviews=interviews if interviews is not None else {FIRST: 3, LAST: 1},
        first=first,
        last=last,
        end=end,
    )


class TestWeeks:
    def test_monday_weeks_run_from_the_first_to_the_last_submission(self):
        grid = fieldwork_grid([_page()], {}, Weekday.MONDAY)

        assert grid.weeks == (date(2026, 11, 2), date(2026, 11, 9), date(2026, 11, 16))
        assert grid.weekdays == ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
        assert grid.day_at(row=2, column=0) == FIRST

    def test_sunday_weeks_start_on_sunday(self):
        grid = fieldwork_grid([_page()], {}, Weekday.SUNDAY)

        assert grid.weeks == (date(2026, 11, 1), date(2026, 11, 8), date(2026, 11, 15))
        assert grid.weekdays[0] == "Sun"
        assert grid.labelled_rows == ((1, "Mon"), (3, "Wed"), (5, "Fri"))

    def test_the_range_spans_every_page(self):
        later = _page("Individual", {date(2026, 11, 25): 2}, last=date(2026, 11, 25))

        grid = fieldwork_grid([_page(), later], {}, Weekday.MONDAY)

        assert (grid.first, grid.last) == (FIRST, date(2026, 11, 25))
        assert grid.weeks[-1] == date(2026, 11, 23)

    def test_the_grid_extends_to_a_later_field_end_date(self):
        grid = fieldwork_grid([_page(end=date(2026, 12, 2))], {}, Weekday.MONDAY)

        assert grid.weeks[-1] == date(2026, 11, 30)
        assert grid.last == LAST

    def test_months_label_the_column_their_first_day_falls_in(self):
        grid = fieldwork_grid([_page(end=date(2026, 12, 2))], {}, Weekday.MONDAY)

        assert grid.month_labels == ((0, "Nov"), (4, "Dec"))

    def test_a_month_starting_in_the_first_week_shares_its_label(self):
        # Monday 30 November; 1 December is the Tuesday of the same week.
        start = date(2026, 11, 30)
        page = _page(interviews={start: 1}, first=start, last=date(2026, 12, 9))

        grid = fieldwork_grid([page], {}, Weekday.MONDAY)

        assert grid.month_labels == ((0, "Nov/Dec"),)

    def test_nothing_to_draw_without_dates(self):
        undated = _page(interviews={}, first=None, last=None)

        assert fieldwork_grid([undated], {}, Weekday.MONDAY) is None


class TestCells:
    @pytest.fixture
    def grid(self):
        return fieldwork_grid([_page()], {date(2026, 11, 5): 2}, Weekday.MONDAY)

    def test_interviews_are_summed_across_pages_by_day(self):
        other = _page("Individual", {FIRST: 4})

        grid = fieldwork_grid([_page(), other], {}, Weekday.MONDAY)

        assert grid.interviews[FIRST] == 7

    def test_cell_states(self, grid):
        assert grid.state(date(2026, 11, 3), grid.interviews) is CellState.BEFORE
        assert grid.state(FIRST, grid.interviews) is CellState.COUNT
        assert grid.state(date(2026, 11, 5), grid.interviews) is CellState.ZERO
        assert grid.state(date(2026, 11, 18), grid.interviews) is CellState.AFTER

    def test_corrections_have_their_own_counts(self, grid):
        assert grid.state(date(2026, 11, 5), grid.corrections) is CellState.COUNT
        assert grid.state(FIRST, grid.corrections) is CellState.ZERO

    def test_a_count_after_the_last_submission_is_still_shaded(self):
        grid = fieldwork_grid([_page()], {date(2026, 11, 20): 1}, Weekday.MONDAY)

        assert grid.state(date(2026, 11, 20), grid.corrections) is CellState.COUNT

    def test_corrections_outside_the_grid_are_counted(self):
        corrections = {date(2026, 10, 1): 2, FIRST: 1, date(2026, 12, 25): 3}

        grid = fieldwork_grid([_page()], corrections, Weekday.MONDAY)

        assert grid.corrections_outside == 5

    def test_corrections_alone_set_the_range_without_interview_dates(self):
        undated = _page(interviews={}, first=None, last=None)

        grid = fieldwork_grid([undated], {FIRST: 1, LAST: 1}, Weekday.MONDAY)

        assert (grid.first, grid.last) == (FIRST, LAST)


class TestEndDates:
    def test_one_line_per_distinct_end_date_naming_its_pages(self):
        end = date(2026, 11, 20)
        pages = [
            _page("Household", end=end),
            _page("Individual", end=end),
            _page("Market", end=date(2026, 11, 27)),
            _page("Listing"),
        ]

        grid = fieldwork_grid(pages, {}, Weekday.MONDAY)

        assert [(line.day, line.pages) for line in grid.end_lines] == [
            (end, ("Household", "Individual")),
            (date(2026, 11, 27), ("Market",)),
        ]
        # Friday 20 November: the third week's column, the fifth row.
        assert (grid.end_lines[0].column, grid.end_lines[0].row) == (2, 4)


class TestFigures:
    def test_fieldwork_days_pace_and_busiest_day(self):
        interviews = {FIRST: 3, date(2026, 11, 6): 6, LAST: 1}

        grid = fieldwork_grid([_page(interviews=interviews)], {}, Weekday.MONDAY)

        assert (grid.fieldwork_days, grid.days_in_range) == (3, 14)
        assert grid.per_fieldwork_day == pytest.approx(10 / 3)
        assert grid.busiest == (date(2026, 11, 6), 6)

    def test_no_interviews_have_no_busiest_day(self):
        undated = _page(interviews={}, first=None, last=None)

        grid = fieldwork_grid([undated], {FIRST: 1}, Weekday.MONDAY)

        assert grid.fieldwork_days == 0
        assert grid.per_fieldwork_day is None
        assert grid.busiest is None
