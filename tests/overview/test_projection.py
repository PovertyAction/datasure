"""Schedule, pace and projection for the Survey details progress chart."""

from datetime import date, timedelta

import pytest

from datasure.overview.projection import PACE_DAYS, projection

START = date(2026, 11, 1)


def _daily(per_day: list[int], start: date = START) -> list[tuple[date, int]]:
    """Cumulative completions from `start`, one day per count."""
    total, points = 0, []
    for offset, count in enumerate(per_day):
        total += count
        points.append((start + timedelta(days=offset), total))
    return points


class TestPace:
    def test_pace_is_completions_per_calendar_day_over_the_last_14_days(self):
        # 30 in the first 6 days, then 2 a day for 14 days.
        result = projection(_daily([5] * 6 + [2] * PACE_DAYS), target=100)

        assert result.pace == pytest.approx(2.0)

    def test_a_short_fieldwork_is_paced_over_its_own_days(self):
        result = projection(_daily([3, 0, 3, 0]), target=100)

        assert result.pace == pytest.approx(1.5)
        assert result.pace_days == 4

    def test_a_long_fieldwork_is_paced_over_14_days(self):
        assert projection(_daily([1] * 30), target=100).pace_days == PACE_DAYS

    def test_no_series_is_no_projection(self):
        assert projection([], target=100) is None


class TestWithAnEndDate:
    # 11 days at 2 a day: 22 done on 11 Nov, target 100 by 30 Nov.
    END = date(2026, 11, 30)

    @pytest.fixture
    def result(self):
        return projection(_daily([2] * 11), target=100, end=self.END)

    def test_the_schedule_rises_from_zero_to_the_target_by_the_end_date(self, result):
        assert result.schedule_at(START) == 0
        assert result.schedule_at(self.END) == 100
        assert result.schedule_at(date(2026, 11, 15)) == pytest.approx(100 * 14 / 29)
        assert result.schedule_at(date(2026, 12, 5)) == 100

    def test_how_far_behind_the_schedule(self, result):
        # The schedule is at 100 * 10 / 29 on 11 Nov.
        assert result.ahead == pytest.approx(22 - 100 * 10 / 29)

    def test_the_projection_at_the_current_pace(self, result):
        # 19 days left at 2 a day.
        assert result.projected == pytest.approx(22 + 2 * 19)
        assert result.projected_percent == pytest.approx(60.0)
        assert result.finish is None

    def test_an_end_date_already_passed_projects_what_is_done(self):
        result = projection(_daily([2] * 11), target=100, end=date(2026, 11, 5))

        assert result.projected == 22
        assert not result.pace_line

    def test_an_end_date_before_fieldwork_starts_has_no_schedule(self):
        result = projection(_daily([2] * 11), target=100, end=date(2026, 10, 1))

        assert result.schedule_at(START) is None
        assert result.ahead is None


class TestWithoutAnEndDate:
    def test_the_estimated_finish_at_the_current_pace(self):
        # 22 done at 2 a day: 78 to go takes 39 days.
        result = projection(_daily([2] * 11), target=100)

        assert result.finish == date(2026, 11, 11) + timedelta(days=39)
        assert result.pace_line == (
            (date(2026, 11, 11), 22),
            (result.finish, 100),
        )

    def test_a_partial_day_rounds_the_finish_up(self):
        result = projection(_daily([3, 0]), target=10)

        # 1.5 a day: 7 to go takes 4.67 days.
        assert result.finish == date(2026, 11, 2) + timedelta(days=5)

    def test_zero_pace_has_no_finish(self):
        result = projection(_daily([5] + [0] * PACE_DAYS), target=100)

        assert result.pace == 0
        assert result.finish is None
        assert not result.pace_line

    def test_a_target_reached_has_no_finish(self):
        result = projection(_daily([5, 5]), target=10)

        assert result.reached
        assert result.finish is None

    def test_without_a_target_there_is_only_the_pace(self):
        result = projection(_daily([2] * 5), target=None)

        assert result.pace == pytest.approx(2.0)
        assert result.finish is None
        assert result.schedule_at(START) is None
