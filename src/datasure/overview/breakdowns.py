"""Break one included page down by a column, with small cells suppressed.

`page_breakdown` is the entry point: for one page and one of its saved
breakdown columns it returns the submissions and open issues of each group of
the column's values, suppression already applied. `group_table` does the
folding and suppression on counts alone, and `breakdown_choices` gives the
columns the Summary Report settings may offer.

Groups are the 15 largest by submissions; the rest are folded into "Other".
Suppression runs after folding, so "Other" can be suppressed too:

- primary: a group with fewer submissions than the threshold has every value
  hidden, shown as "<N";
- secondary: when exactly one group is suppressed, the next-smallest group is
  hidden too, shown as "hidden", so the first can't be worked out from the
  page total.

A suppressed group's numbers are dropped here, so they never reach the view.
Page totals are never suppressed.

Issues by group are the open issues the Duplicates, Outliers & Constraints
and GPS Checks find in the group's rows, counted as the Enumerator page
counts them by enumerator (`catalogue.enumerator_other_checks`), with the
breakdown column in place of the enumerator column: a record holding a
duplicated ID counts once. Missing Values is left out. No Streamlit.
"""

import enum
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass

import polars as pl

from datasure.checks import catalogue
from datasure.checks.context import CheckContext
from datasure.checks.enumerator.attention import IssueCounts
from datasure.checks.gpschecks.compute import gps_setting_columns
from datasure.checks.headline import EnumeratorScope
from datasure.overview.builder import PageRef, load_context

OTHER = "Other"
HIDDEN = "hidden"
NO_NUMBER = "—"
# The group of records with no value in the column.
NO_VALUE = "(no value)"
MAX_GROUPS = 15
# A column with more distinct values than this may be free text or close to
# an identifier, so the picker warns about it.
MANY_VALUES = 50
# The checks whose open issues are counted by group, in catalogue order.
ISSUE_CHECKS = ("duplicates", "outliers", "gps")


class Hidden(enum.Enum):
    """Whether a group's values are hidden, and why."""

    NONE = "none"
    # Fewer submissions than the threshold.
    PRIMARY = "primary"
    # The next-smallest group, hidden when exactly one group is suppressed.
    SECONDARY = "secondary"


@dataclass(frozen=True)
class Group:
    """One row of a breakdown table.

    Attributes
    ----------
    label : str
        The column's value, or "Other".
    count : int | None
        Submissions in the group; None when hidden.
    share : float | None
        Its share of the page's submissions, as a percentage; None when hidden.
    issues : int | None
        Open issues found in the group's rows; None when hidden or when no
        check counts issues on the page.
    hidden : Hidden
        Whether its values are suppressed.
    threshold : int
        The suppression threshold, for the "<N" a suppressed group shows.
    """

    label: str
    count: int | None
    share: float | None
    issues: int | None
    hidden: Hidden = Hidden.NONE
    threshold: int = 0

    def cells(self) -> tuple[str, str, str]:
        """The count, share and issues as the table shows them."""
        if self.hidden is Hidden.PRIMARY:
            return (f"<{self.threshold}",) * 3
        if self.hidden is Hidden.SECONDARY:
            return (HIDDEN,) * 3
        issues = NO_NUMBER if self.issues is None else f"{self.issues:,}"
        return (f"{self.count:,}", f"{self.share:.1f}%", issues)


def _folded(
    counts: Mapping[str, int], issues: Mapping[str, int] | None
) -> list[tuple[str, int, int | None]]:
    """The largest groups, largest first then by label, and "Other" last."""
    ordered = sorted(counts.items(), key=lambda item: (-item[1], item[0]))
    shown, rest = ordered[:MAX_GROUPS], ordered[MAX_GROUPS:]

    def issues_in(labels: list[str]) -> int | None:
        if issues is None:
            return None
        return sum(issues.get(label, 0) for label in labels)

    groups = [(label, count, issues_in([label])) for label, count in shown]
    if rest:
        labels = [label for label, _ in rest]
        groups.append((OTHER, sum(count for _, count in rest), issues_in(labels)))
    return groups


def group_table(
    counts: Mapping[str, int],
    issues: Mapping[str, int] | None,
    threshold: int,
) -> tuple[Group, ...]:
    """Fold the groups into the 15 largest and "Other", then suppress.

    Parameters
    ----------
    counts : Mapping[str, int]
        Submissions by group; every group has at least one.
    issues : Mapping[str, int] | None
        Open issues by group; a group not listed has none. None when no
        check counts issues on the page.
    threshold : int
        Groups with fewer submissions are suppressed.

    Returns
    -------
    tuple[Group, ...]
        The rows, largest first and "Other" last, with suppressed values
        dropped.
    """
    folded = _folded(counts, issues)
    total = sum(counts.values())
    hidden = [
        Hidden.PRIMARY if count < threshold else Hidden.NONE for _, count, _ in folded
    ]
    primary = hidden.count(Hidden.PRIMARY)
    shown = [i for i, state in enumerate(hidden) if state is Hidden.NONE]
    if primary == 1 and shown:
        # The smallest shown group; on a tie, the one listed last.
        smallest = min(shown, key=lambda i: (folded[i][1], -i))
        hidden[smallest] = Hidden.SECONDARY
    return tuple(
        Group(label, count, count / total * 100, group_issues, threshold=threshold)
        if state is Hidden.NONE
        else Group(label, None, None, None, state, threshold)
        for (label, count, group_issues), state in zip(folded, hidden, strict=True)
    )


@dataclass(frozen=True)
class ColumnChoice:
    """A column the Summary Report settings may offer to break a page down by.

    Attributes
    ----------
    name : str
        The column.
    distinct : int
        Its distinct values, not counting blanks.
    """

    name: str
    distinct: int

    @property
    def many_values(self) -> bool:
        """Whether it has more than `MANY_VALUES` distinct values."""
        return self.distinct > MANY_VALUES


@dataclass(frozen=True)
class Breakdown:
    """A page broken down by one column, suppression already applied.

    Attributes
    ----------
    column : str
        The column.
    groups : tuple[Group, ...]
        The rows: the largest groups first, then "Other".
    submissions : int
        The page's submissions; never suppressed.
    issues : int | None
        The page's open issues across the counted checks, including those
        on records with no value; never suppressed. None when no check is
        counted.
    threshold : int
        The suppression threshold.
    counted : tuple[str, ...]
        The checks whose issues are counted, such as "Duplicates".
    unavailable : tuple[str, ...]
        The checks whose issues could not be counted, which are left out.
    """

    column: str
    groups: tuple[Group, ...]
    submissions: int
    issues: int | None
    threshold: int
    counted: tuple[str, ...] = ()
    unavailable: tuple[str, ...] = ()

    @property
    def suppressed(self) -> bool:
        """Whether any group is hidden, so the privacy notice is shown."""
        return any(group.hidden is not Hidden.NONE for group in self.groups)


def excluded_columns(ctx: CheckContext) -> set[str]:
    """The page's identifier and GPS columns, which are never offered.

    The identifiers are those mapped in the page's configuration: Survey
    KEY, ID, enumerator, team, backchecker and backchecker team.
    """
    config = ctx.config
    identifiers = {
        config.survey_key,
        config.survey_id,
        config.enumerator,
        config.team,
        config.backchecker,
        config.backchecker_team,
    }
    gps = gps_setting_columns(ctx.project_id, config.page_name_id)
    return (identifiers | gps) - {None, ""}


def _choices(ctx: CheckContext) -> tuple[ColumnChoice, ...]:
    excluded = excluded_columns(ctx)
    data = ctx.data.page_data
    names = [name for name in data.columns if name not in excluded]
    if not names:
        return ()
    distinct = data.select(pl.col(name).drop_nulls().n_unique() for name in names)
    return tuple(ColumnChoice(name, int(distinct[name][0])) for name in names)


def breakdown_choices(project_id: str, page: PageRef) -> tuple[ColumnChoice, ...]:
    """Return the columns a page may be broken down by, in the data's order.

    Every column of the page's survey data but its identifier and GPS
    columns (`excluded_columns`). Empty when the page has no data.

    Raises
    ------
    Exception
        Whatever loading the page's configuration or data raises.
    """
    ctx = load_context(project_id, page)
    return () if ctx is None else _choices(ctx)


def allowed_columns(ctx: CheckContext, saved: Iterable[str]) -> tuple[str, ...]:
    """The saved breakdown columns still in the data and not identifiers.

    A column mapped as an identifier, or set up for GPS Checks, after it was
    chosen is never shown.
    """
    allowed = {choice.name for choice in _choices(ctx)}
    return tuple(column for column in saved if column in allowed)


def _group_counts(data: pl.DataFrame, column: str) -> dict[str, int]:
    values = data.select(pl.col(column).cast(pl.String).fill_null(NO_VALUE))
    return dict(values.group_by(column).len().iter_rows())


def _group_issues(
    found: Sequence[IssueCounts], groups: Mapping[str, int]
) -> tuple[dict[str, int], int]:
    """Open issues by group, and on the whole page.

    Issues on records with no value (or that the check could not place) go
    to the "(no value)" group when the data has one.
    """
    by_group: dict[str, int] = {}
    total = 0
    for counts in found:
        for label, count in counts.counts.items():
            by_group[label] = by_group.get(label, 0) + count
        by_group[NO_VALUE] = by_group.get(NO_VALUE, 0) + counts.unattributed
        total += sum(counts.counts.values()) + counts.unattributed
    return {label: n for label, n in by_group.items() if label in groups}, total


def page_breakdown(
    project_id: str, page: PageRef, column: str, threshold: int
) -> Breakdown | None:
    """Break one page down by one column, with small groups suppressed.

    Parameters
    ----------
    project_id : str
        The project.
    page : PageRef
        The page, from `overview_pages`.
    column : str
        One of the page's saved breakdown columns.
    threshold : int
        Groups with fewer submissions are suppressed.

    Returns
    -------
    Breakdown | None
        None when the page has no data, or when the column is no longer in
        it or is an identifier or GPS column (see `allowed_columns`).

    Raises
    ------
    Exception
        Whatever loading the page's configuration or data raises.
    """
    ctx = load_context(project_id, page)
    if ctx is None or not allowed_columns(ctx, [column]):
        return None
    counts = _group_counts(ctx.data.page_data, column)
    # The checks count by enumerator; the breakdown column stands in for it.
    by_group = catalogue.enumerator_other_checks(
        ctx, EnumeratorScope(enumerator=column), slugs=ISSUE_CHECKS
    )
    issues, total_issues = _group_issues(by_group.counts, counts)
    counted = tuple(c.check for c in by_group.counts)
    return Breakdown(
        column=column,
        groups=group_table(counts, issues if counted else None, threshold),
        submissions=ctx.data.page_data.height,
        issues=total_issues if counted else None,
        threshold=threshold,
        counted=counted,
        unavailable=tuple(item.check for item in by_group.errors),
    )
