"""Break one included page down by a column, with small cells suppressed.

`page_breakdown` is the entry point: for one page and one of its saved
breakdown columns it returns the submissions and open issues of each group of
the column's values, suppression already applied. `group_table` does the
folding and suppression on counts alone, and `breakdown_choices` gives the
columns the Summary Report settings may offer.

A column is offered only when its values can safely be shown as group labels
(`excluded_columns`, `_offerable`): never an identifier or GPS column, never a
column with more than 50 distinct values, and never a text column where most
distinct answers were each given by only one submission, which is how free
text such as names and comments looks. A suppressed group still shows its
label, so this filter, not suppression, is what keeps free text off the page.

Blank answers (null or an empty string) form the "(no value)" group. Groups
are the 15 largest by submissions; the rest are folded into "Other" (or
"Other (all remaining)" when a shown group is itself labelled "Other").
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
from datasure.checks.gpschecks.compute import find_gps_columns, gps_setting_columns
from datasure.checks.headline import EnumeratorScope
from datasure.overview.builder import PageRef, load_context

OTHER = "Other"
# The folded row's label when a shown group is itself labelled "Other".
OTHER_REMAINING = "Other (all remaining)"
HIDDEN = "hidden"
NO_NUMBER = "—"
# The group of records with no value in the column.
NO_VALUE = "(no value)"
MAX_GROUPS = 15
# A column with more distinct values than this may be free text or close to
# an identifier, so it is never offered.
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
        other = OTHER_REMAINING if any(g[0] == OTHER for g in groups) else OTHER
        groups.append((other, sum(count for _, count in rest), issues_in(labels)))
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
    unplaced : int
        Open issues no group shows: those on records the check could not
        place (a KEY no longer in the survey, say) when the data has no
        "(no value)" group to put them in. They are in `issues`.
    """

    column: str
    groups: tuple[Group, ...]
    submissions: int
    issues: int | None
    threshold: int
    counted: tuple[str, ...] = ()
    unavailable: tuple[str, ...] = ()
    unplaced: int = 0

    @property
    def suppressed(self) -> bool:
        """Whether any group is hidden, so the privacy notice is shown."""
        return any(group.hidden is not Hidden.NONE for group in self.groups)


def excluded_columns(ctx: CheckContext) -> set[str]:
    """The page's identifier and GPS columns, which are never offered.

    The identifiers are those mapped in the page's configuration: Survey
    KEY, ID, enumerator, team, backchecker and backchecker team. The GPS
    columns are those set up in GPS Checks and any column that looks like
    GPS data (`find_gps_columns`), set up or not.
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
    gps |= set(find_gps_columns(ctx.data.page_data))
    return (identifiers | gps) - {None, ""}


def _values(column: str) -> pl.Expr:
    """The column as text, with blanks (null or empty) as "(no value)"."""
    as_text = pl.col(column).cast(pl.String)
    blank = as_text.is_null() | (as_text.str.strip_chars() == "")
    return pl.when(blank).then(pl.lit(NO_VALUE)).otherwise(as_text).alias(column)


def _offerable(data: pl.DataFrame, names: Sequence[str]) -> tuple[ColumnChoice, ...]:
    """The columns, of those named, whose values may be shown as group labels.

    A column is left out when it has more than `MANY_VALUES` distinct
    non-blank values, or when it is a text column where more than half of
    its distinct non-blank answers were each given by only one submission,
    as names and comments are.
    """
    if not names:
        return ()
    answers = [_values(name).filter(_values(name) != NO_VALUE) for name in names]
    stats = data.select(
        *(
            a.n_unique().alias(f"distinct:{n}")
            for a, n in zip(answers, names, strict=True)
        ),
        *(
            (a.value_counts().struct.field("count") == 1).sum().alias(f"single:{n}")
            for a, n in zip(answers, names, strict=True)
        ),
    ).row(0, named=True)
    choices = []
    for name in names:
        distinct = int(stats[f"distinct:{name}"])
        # Free text: most answers were given by only one submission.
        mostly_single = 2 * int(stats[f"single:{name}"] or 0) > distinct
        if distinct > MANY_VALUES or (data.schema[name] == pl.String and mostly_single):
            continue
        choices.append(ColumnChoice(name, distinct))
    return tuple(choices)


def _choices(ctx: CheckContext) -> tuple[ColumnChoice, ...]:
    excluded = excluded_columns(ctx)
    data = ctx.data.page_data
    return _offerable(data, [name for name in data.columns if name not in excluded])


def breakdown_choices(project_id: str, page: PageRef) -> tuple[ColumnChoice, ...]:
    """Return the columns a page may be broken down by, in the data's order.

    Every column of the page's survey data but its identifier and GPS
    columns (`excluded_columns`) and the columns whose values could be free
    text (`_offerable`). Empty when the page has no data.

    Raises
    ------
    Exception
        Whatever loading the page's configuration or data raises.
    """
    ctx = load_context(project_id, page)
    return () if ctx is None else _choices(ctx)


def allowed_columns(ctx: CheckContext, saved: Iterable[str]) -> tuple[str, ...]:
    """The saved breakdown columns that may still be shown.

    A column no longer in the data, mapped as an identifier, set up for or
    looking like GPS data, or whose values now look like free text after it
    was chosen is never shown. Only the saved columns are checked, so a page
    with none saved reads nothing.
    """
    saved = list(dict.fromkeys(saved))
    if not saved:
        return ()
    data = ctx.data.page_data
    excluded = excluded_columns(ctx)
    present = [c for c in saved if c in data.columns and c not in excluded]
    allowed = {choice.name for choice in _offerable(data, present)}
    return tuple(column for column in saved if column in allowed)


def _group_counts(data: pl.DataFrame, column: str) -> dict[str, int]:
    values = data.select(_values(column))
    return dict(values.group_by(column).len().iter_rows())


def _group_issues(
    found: Sequence[IssueCounts], groups: Mapping[str, int]
) -> tuple[dict[str, int], int, int]:
    """Open issues by group, on the whole page, and in no group.

    Issues on records with no value (or that the check could not place) go
    to the "(no value)" group when the data has one; otherwise they are
    returned as unplaced, so the page can say no group shows them.
    """
    by_group: dict[str, int] = {}
    total = 0
    for counts in found:
        for label, count in counts.counts.items():
            key = NO_VALUE if label is None or not str(label).strip() else label
            by_group[key] = by_group.get(key, 0) + count
        by_group[NO_VALUE] = by_group.get(NO_VALUE, 0) + counts.unattributed
        total += sum(counts.counts.values()) + counts.unattributed
    placed = {label: n for label, n in by_group.items() if label in groups}
    return placed, total, total - sum(placed.values())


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
    issues, total_issues, unplaced = _group_issues(by_group.counts, counts)
    counted = tuple(c.check for c in by_group.counts)
    return Breakdown(
        column=column,
        groups=group_table(counts, issues if counted else None, threshold),
        submissions=ctx.data.page_data.height,
        issues=total_issues if counted else None,
        threshold=threshold,
        counted=counted,
        unavailable=tuple(item.check for item in by_group.errors),
        unplaced=unplaced if counted else 0,
    )
