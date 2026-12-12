"""Breakdowns: groups folded into "Other" and small cells suppressed."""

import pytest

from datasure.overview.breakdowns import (
    HIDDEN,
    OTHER,
    OTHER_REMAINING,
    Hidden,
    group_table,
)


def _counts(n: int, size: int = 10) -> dict[str, int]:
    """`n` groups g01, g02, ... of `size` interviews each."""
    return {f"g{i:02}": size for i in range(1, n + 1)}


def _by_label(groups):
    return {group.label: group for group in groups}


class TestFolding:
    def test_the_15_largest_groups_are_shown_largest_first(self):
        counts = {f"g{i:02}": 100 - i for i in range(1, 16)}

        groups = group_table(counts, {}, threshold=5)

        assert [g.label for g in groups] == [f"g{i:02}" for i in range(1, 16)]
        assert [g.count for g in groups][:2] == [99, 98]

    def test_the_rest_are_folded_into_other_shown_last(self):
        counts = {**_counts(15, size=50), "small1": 8, "small2": 7}
        issues = {"g01": 2, "small1": 1, "small2": 3}

        groups = group_table(counts, issues, threshold=5)

        assert len(groups) == 16
        other = groups[-1]
        assert (other.label, other.count, other.issues) == (OTHER, 15, 4)
        assert _by_label(groups)["g01"].issues == 2

    def test_the_folded_row_is_told_apart_from_a_group_called_other(self):
        counts = {**_counts(14, size=50), OTHER: 40, "small1": 8, "small2": 7}

        groups = group_table(counts, {}, threshold=5)

        labels = [g.label for g in groups]
        assert labels.count(OTHER) == 1
        assert (groups[-1].label, groups[-1].count) == (OTHER_REMAINING, 15)

    def test_ties_are_ordered_by_label(self):
        groups = group_table({"b": 10, "a": 10, "c": 20}, {}, threshold=5)

        assert [g.label for g in groups] == ["c", "a", "b"]

    def test_share_is_of_all_interviews(self):
        groups = group_table({"a": 30, "b": 10}, {}, threshold=5)

        assert [g.share for g in groups] == [pytest.approx(75), pytest.approx(25)]

    def test_groups_without_issues_have_zero(self):
        (group,) = group_table({"a": 30}, {}, threshold=5)

        assert group.issues == 0

    def test_without_issue_counts_the_issues_column_is_empty(self):
        (group,) = group_table({"a": 30}, None, threshold=5)

        assert group.issues is None
        assert group.cells() == ("30", "100.0%", "—")


class TestPrimarySuppression:
    def test_groups_below_the_threshold_hide_every_value(self):
        groups = _by_label(
            group_table({"a": 30, "b": 20, "c": 4, "d": 3}, {"c": 1}, threshold=5)
        )

        for label in ("c", "d"):
            group = groups[label]
            assert group.hidden is Hidden.PRIMARY
            assert (group.count, group.share, group.issues) == (None, None, None)
            assert group.cells() == ("<5", "<5", "<5")
        assert groups["a"].hidden is Hidden.NONE
        assert groups["b"].hidden is Hidden.NONE

    def test_a_group_at_the_threshold_is_shown(self):
        (group,) = group_table({"a": 5}, {}, threshold=5)

        assert group.hidden is Hidden.NONE
        assert group.cells() == ("5", "100.0%", "0")

    def test_other_is_suppressed_after_folding(self):
        counts = {**_counts(15), "tiny1": 1, "tiny2": 1}

        groups = group_table(counts, {}, threshold=5)

        assert groups[-1].label == OTHER
        assert groups[-1].hidden is Hidden.PRIMARY

    def test_other_folded_above_the_threshold_is_shown(self):
        counts = {**_counts(15), "tiny1": 3, "tiny2": 3}

        groups = group_table(counts, {}, threshold=5)

        assert (groups[-1].label, groups[-1].count) == (OTHER, 6)
        assert groups[-1].hidden is Hidden.NONE


class TestSecondarySuppression:
    def test_one_suppressed_group_hides_the_next_smallest(self):
        groups = _by_label(
            group_table({"a": 30, "b": 20, "c": 9, "d": 2}, {}, threshold=5)
        )

        assert groups["d"].hidden is Hidden.PRIMARY
        assert groups["c"].hidden is Hidden.SECONDARY
        assert (groups["c"].count, groups["c"].share, groups["c"].issues) == (
            None,
            None,
            None,
        )
        assert groups["c"].cells() == (HIDDEN, HIDDEN, HIDDEN)
        assert groups["a"].hidden is groups["b"].hidden is Hidden.NONE

    def test_a_suppressed_other_hides_the_next_smallest(self):
        counts = {**_counts(14, size=20), "g15": 6, "tiny": 2}

        groups = _by_label(group_table(counts, {}, threshold=5))

        assert groups[OTHER].hidden is Hidden.PRIMARY
        assert groups["g15"].hidden is Hidden.SECONDARY

    def test_two_suppressed_groups_hide_nothing_else(self):
        groups = group_table({"a": 30, "b": 9, "c": 2, "d": 1}, {}, threshold=5)

        assert [g.hidden for g in groups] == [
            Hidden.NONE,
            Hidden.NONE,
            Hidden.PRIMARY,
            Hidden.PRIMARY,
        ]

    def test_nothing_suppressed_hides_nothing(self):
        groups = group_table({"a": 30, "b": 9}, {}, threshold=5)

        assert all(g.hidden is Hidden.NONE for g in groups)
