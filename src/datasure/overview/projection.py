"""Where a page's progress is heading, for the Survey details progress chart.

`projection` takes the page's cumulative completions by day and works out
the schedule to the field end date, the current pace and where that pace
leads: the share of the target by the end date or, without one, the day the
target is reached. No Streamlit.
"""

import math
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, timedelta

# The pace is the mean completions per calendar day over this many days up
# to the last submission.
PACE_DAYS = 14


@dataclass(frozen=True)
class Projection:
    """A page's progress, its schedule and where the current pace leads.

    Attributes
    ----------
    first : date
        The first day of the series: the first completion.
    last : date
        The last day of the series: the last submission.
    completed : int
        Completions by `last`.
    target : int | None
        The target; None without one.
    end : date | None
        The field end date; None without one.
    pace : float
        Completions per calendar day over the `pace_days` days up to `last`.
    pace_days : int
        The days the pace is measured over: `PACE_DAYS`, or the days since
        `first` when fewer.
    """

    first: date
    last: date
    completed: int
    target: int | None
    end: date | None
    pace: float
    pace_days: int = PACE_DAYS

    @property
    def has_schedule(self) -> bool:
        """Whether there is a schedule: a target and an end date after `first`."""
        return bool(self.target) and self.end is not None and self.end > self.first

    def schedule_at(self, day: date) -> float | None:
        """Where the schedule stands on `day`; None without a schedule.

        It rises in a straight line from 0 on `first` to the target on the
        end date, and stays at the target after it.
        """
        if not self.has_schedule:
            return None
        share = (day - self.first).days / (self.end - self.first).days
        return self.target * min(max(share, 0.0), 1.0)

    @property
    def ahead(self) -> float | None:
        """Completions ahead of the schedule on `last`, negative when behind."""
        scheduled = self.schedule_at(self.last)
        return None if scheduled is None else self.completed - scheduled

    @property
    def reached(self) -> bool:
        """Whether the target is reached."""
        return bool(self.target) and self.completed >= self.target

    @property
    def projected(self) -> float | None:
        """Completions by the end date at the current pace; None without one."""
        if self.end is None:
            return None
        return self.completed + self.pace * max((self.end - self.last).days, 0)

    @property
    def projected_percent(self) -> float | None:
        """`projected` as a percentage of the target; None without both."""
        if self.projected is None or not self.target:
            return None
        return self.projected / self.target * 100

    @property
    def finish(self) -> date | None:
        """The day the target is reached at the current pace, without an end date.

        None with an end date, without a target, once the target is reached,
        or at zero pace.
        """
        if self.end is not None or not self.target or self.reached or not self.pace:
            return None
        days = math.ceil((self.target - self.completed) / self.pace)
        return self.last + timedelta(days=days)

    @property
    def pace_line(self) -> tuple[tuple[date, float], ...]:
        """The "at current pace" line from `last`; empty when it goes nowhere.

        To the end date and `projected` with an end date; otherwise to
        `finish` and the target.
        """
        if self.end is not None and self.end > self.last:
            return ((self.last, self.completed), (self.end, self.projected))
        if self.finish is not None:
            return ((self.last, self.completed), (self.finish, self.target))
        return ()


def _completed_by(cumulative: Sequence[tuple[date, int]], day: date) -> int:
    """Completions by the end of `day`: 0 before the series starts."""
    done = 0
    for point, count in cumulative:
        if point > day:
            break
        done = count
    return done


def projection(
    cumulative: Sequence[tuple[date, int]],
    target: int | None,
    end: date | None = None,
) -> Projection | None:
    """Work out a page's schedule, pace and projection.

    Parameters
    ----------
    cumulative : Sequence[tuple[date, int]]
        Completions to date by day, in date order, from the first completion
        to the last submission.
    target : int | None
        The page's target.
    end : date | None
        The field end date.

    Returns
    -------
    Projection | None
        None when there is no series.
    """
    if not cumulative:
        return None
    first, last = cumulative[0][0], cumulative[-1][0]
    completed = cumulative[-1][1]
    window = min(PACE_DAYS, (last - first).days + 1)
    before = _completed_by(cumulative, last - timedelta(days=window))
    return Projection(
        first=first,
        last=last,
        completed=completed,
        target=target or None,
        end=end,
        pace=(completed - before) / window,
        pace_days=window,
    )
