"""The daily fieldwork heatmap on Project Overview: interviews and corrections.

`fieldwork_grid` lays the included pages' daily interviews and the daily
correction-log entries out as weeks (columns) by weekday (rows), from the
week of the first submission to the week of the last, or of a later field
end date. Only daily counts go in: no IDs. No Streamlit.
"""

from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, timedelta
from enum import StrEnum

from datasure.checks.health_period import Weekday

# Weekdays as `date.weekday()` counts them, from Monday.
_DAY_NAMES = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
# The rows labelled down the side, by `date.weekday()`.
_LABELLED = (0, 2, 4)


class CellState(StrEnum):
    """How a cell is shaded."""

    COUNT = "count"  # shaded by its count
    ZERO = "zero"  # in range, with none: light grey
    AFTER = "after"  # after the last submission: near-white
    BEFORE = "before"  # before the first submission: blank


@dataclass(frozen=True)
class PageFieldwork:
    """One page's daily interviews and fieldwork dates.

    Attributes
    ----------
    page : str
        The page's name.
    interviews : Mapping[date, int]
        Interviews by the day of their first completion.
    first, last : date | None
        The first and last submission dates; None without a survey date.
    end : date | None
        The page's field end date; None without one.
    """

    page: str
    interviews: Mapping[date, int] = field(default_factory=dict)
    first: date | None = None
    last: date | None = None
    end: date | None = None


@dataclass(frozen=True)
class EndLine:
    """A field end date, drawn on the right edge of its week's column.

    Attributes
    ----------
    day : date
        The field end date.
    column, row : int
        Its cell in the grid.
    pages : tuple[str, ...]
        The pages that end on it, in the order given.
    """

    day: date
    column: int
    row: int
    pages: tuple[str, ...]


@dataclass(frozen=True)
class FieldworkGrid:
    """The heatmap's weeks, its two bands' daily counts and its end dates.

    Attributes
    ----------
    weeks : tuple[date, ...]
        The first day of each column's week.
    first, last : date
        The first and last submission across the pages: the range.
    interviews, corrections : Mapping[date, int]
        Each band's counts by day.
    end_lines : tuple[EndLine, ...]
        One per distinct field end date, in date order.
    """

    weeks: tuple[date, ...]
    first: date
    last: date
    interviews: Mapping[date, int]
    corrections: Mapping[date, int]
    end_lines: tuple[EndLine, ...] = ()

    @property
    def weekdays(self) -> tuple[str, ...]:
        """The rows' weekday names, from the week start."""
        start = self.weeks[0].weekday()
        return tuple(_DAY_NAMES[(start + row) % 7] for row in range(7))

    @property
    def labelled_rows(self) -> tuple[tuple[int, str], ...]:
        """The rows labelled down the side, Mon, Wed and Fri, with their names."""
        start = self.weeks[0].weekday()
        return tuple(
            (row, _DAY_NAMES[(start + row) % 7])
            for row in range(7)
            if (start + row) % 7 in _LABELLED
        )

    @property
    def month_labels(self) -> tuple[tuple[int, str], ...]:
        """Month names over the columns their first day in the grid falls in."""
        labels, seen = [], set()
        for column, week in enumerate(self.weeks):
            for offset in range(7):
                day = week + timedelta(days=offset)
                month = (day.year, day.month)
                if (column == 0 and day >= self.first) or day.day == 1:
                    if month not in seen:
                        seen.add(month)
                        labels.append((column, f"{day:%b}"))
                    break
        return tuple(labels)

    def day_at(self, row: int, column: int) -> date:
        """The day of a cell."""
        return self.weeks[column] + timedelta(days=row)

    def state(self, day: date, counts: Mapping[date, int]) -> CellState:
        """How a band's cell for `day` is shaded.

        A count is shaded wherever it falls, so corrections logged after the
        last submission still show.
        """
        if counts.get(day, 0) > 0:
            return CellState.COUNT
        if day < self.first:
            return CellState.BEFORE
        if day > self.last:
            return CellState.AFTER
        return CellState.ZERO

    @property
    def corrections_outside(self) -> int:
        """Corrections logged on days the grid does not show."""
        start, stop = self.weeks[0], self.weeks[-1] + timedelta(days=6)
        return sum(n for day, n in self.corrections.items() if not start <= day <= stop)

    @property
    def fieldwork_days(self) -> int:
        """Days with interviews in the range."""
        return sum(
            1
            for day, n in self.interviews.items()
            if n and self.first <= day <= self.last
        )

    @property
    def days_in_range(self) -> int:
        """Days from the first submission to the last, both counted."""
        return (self.last - self.first).days + 1

    @property
    def per_fieldwork_day(self) -> float | None:
        """Interviews per fieldwork day; None without fieldwork days."""
        if not self.fieldwork_days:
            return None
        return sum(self.interviews.values()) / self.fieldwork_days

    @property
    def busiest(self) -> tuple[date, int] | None:
        """The day with the most interviews, the earliest on a tie."""
        if not any(self.interviews.values()):
            return None
        day = max(sorted(self.interviews), key=lambda d: self.interviews[d])
        return day, self.interviews[day]


def _week_of(day: date, week_start: Weekday) -> date:
    """The first day of the week holding `day`."""
    # Weekday is listed from Sunday; date.weekday() counts from Monday.
    start = (list(Weekday).index(Weekday(week_start)) - 1) % 7
    return day - timedelta(days=(day.weekday() - start) % 7)


def _range(
    pages: Sequence[PageFieldwork], corrections: Mapping[date, int]
) -> tuple[date, date] | None:
    """The first and last submission; the corrections' days without any."""
    firsts = [page.first for page in pages if page.first is not None]
    lasts = [page.last for page in pages if page.last is not None]
    if firsts and lasts:
        return min(firsts), max(lasts)
    logged = [day for day, n in corrections.items() if n]
    if logged:
        return min(logged), max(logged)
    return None


def fieldwork_grid(
    pages: Sequence[PageFieldwork],
    corrections: Mapping[date, int],
    week_start: Weekday = Weekday.MONDAY,
) -> FieldworkGrid | None:
    """Lay the pages' fieldwork out as weeks by weekday.

    Parameters
    ----------
    pages : Sequence[PageFieldwork]
        The included pages' daily interviews and dates.
    corrections : Mapping[date, int]
        Correction-log entries by the day logged, each survey counted once.
    week_start : Weekday
        The first day of the week: the top row and each column's first day.

    Returns
    -------
    FieldworkGrid | None
        None when no page has submission dates and no correction is logged.
    """
    span = _range(pages, corrections)
    if span is None:
        return None
    first, last = span
    ends: dict[date, list[str]] = {}
    for page in pages:
        if page.end is not None:
            ends.setdefault(page.end, []).append(page.page)
    stop = max([last, *ends])
    week, weeks = _week_of(first, week_start), []
    while week <= stop:
        weeks.append(week)
        week += timedelta(days=7)
    interviews: Counter[date] = Counter()
    for page in pages:
        interviews.update(page.interviews)
    end_lines = []
    for day in sorted(ends):
        if day < weeks[0]:
            continue  # before the grid: nothing to draw it on
        offset = (day - weeks[0]).days
        end_lines.append(EndLine(day, offset // 7, offset % 7, tuple(ends[day])))
    return FieldworkGrid(
        weeks=tuple(weeks),
        first=first,
        last=last,
        interviews=dict(interviews),
        corrections=dict(corrections),
        end_lines=tuple(end_lines),
    )
