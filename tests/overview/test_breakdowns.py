"""Breakdowns: groups folded into "Other" and small cells suppressed."""

import pytest

from datasure.checks.progress import GroupTargets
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


def _targets(**units: tuple[int, int]) -> GroupTargets:
    """Targets where each value names its own unit: value=(target, completed)."""
    return GroupTargets(
        level="village",
        keys={label: label for label in units},
        targets={label: target for label, (target, _) in units.items()},
        completed={label: done for label, (_, done) in units.items()},
        target=sum(target for target, _ in units.values()),
        achieved=sum(done for _, done in units.values()),
    )


class TestTargets:
    def test_each_group_has_its_target_and_completed_share_of_it(self):
        targets = _targets(a=(40, 20), b=(10, 10))

        groups = _by_label(group_table({"a": 30, "b": 12}, {}, 5, targets))

        assert (groups["a"].target, groups["a"].percent) == (40, pytest.approx(50))
        assert groups["a"].cells(with_targets=True) == (
            "30",
            "71.4%",
            "0",
            "40",
            "50.0%",
        )
        assert (groups["b"].target, groups["b"].percent) == (10, pytest.approx(100))

    def test_a_value_the_tracking_dataset_has_no_target_for_shows_none(self):
        groups = _by_label(group_table({"a": 30, "z": 9}, {}, 5, _targets(a=(40, 20))))

        assert (groups["z"].target, groups["z"].percent) == (None, None)
        assert groups["z"].cells(with_targets=True)[3:] == ("—", "—")

    def test_other_sums_its_groups_targets_counting_each_unit_once(self):
        counts = {**_counts(15, size=50), "x1": 8, "x2": 7}
        targets = _targets(**{label: (60, 30) for label in counts})
        # Two spellings of one unit, as with leading zeros stripped.
        targets.keys["x2"] = "x1"

        other = group_table(counts, {}, 5, targets)[-1]

        assert (other.label, other.target) == (OTHER, 60)
        # The unit's 30 completed IDs, once.
        assert other.percent == pytest.approx(50)

    def test_other_with_no_targeted_group_has_no_target(self):
        counts = {**_counts(15, size=50), "x1": 8, "x2": 7}
        targets = _targets(**{label: (60, 30) for label in _counts(15)})

        other = group_table(counts, {}, 5, targets)[-1]

        assert (other.target, other.percent) == (None, None)

    def test_suppressed_groups_hide_their_target_figures_too(self):
        targets = _targets(a=(40, 20), b=(30, 9), c=(30, 9), d=(5, 2))

        groups = _by_label(
            group_table({"a": 30, "b": 20, "c": 9, "d": 2}, {}, 5, targets)
        )

        assert (groups["d"].target, groups["d"].percent) == (None, None)
        assert groups["d"].cells(with_targets=True) == ("<5",) * 5
        assert (groups["c"].target, groups["c"].percent) == (None, None)
        assert groups["c"].cells(with_targets=True) == (HIDDEN,) * 5

    def test_a_suppressed_group_with_a_target_hides_the_smallest_targeted_one(self):
        # The page's completed IDs show on its progress card. Hiding "c", which
        # has no target, would leave "d"'s completed IDs as that total minus
        # the shown groups' completed IDs.
        targets = _targets(a=(40, 20), b=(30, 9), d=(5, 2))

        groups = _by_label(
            group_table({"a": 30, "b": 20, "c": 9, "d": 2}, {}, 5, targets)
        )

        assert groups["d"].hidden is Hidden.PRIMARY
        assert groups["b"].hidden is Hidden.SECONDARY
        assert groups["c"].hidden is Hidden.NONE

    def test_a_suppressed_group_without_a_target_hides_the_smallest(self):
        targets = _targets(a=(40, 20), b=(30, 9))

        groups = _by_label(
            group_table({"a": 30, "b": 20, "c": 9, "d": 2}, {}, 5, targets)
        )

        assert groups["c"].hidden is Hidden.SECONDARY

    def test_values_naming_one_unit_share_a_row(self):
        # "01" and "1" name one unit, as with leading zeros stripped.
        targets = _targets(**{"1": (40, 20), "2": (30, 9)})
        targets.keys["01"] = "1"

        groups = group_table({"01": 2, "1": 30, "2": 20}, {"01": 1}, 5, targets)

        assert [(g.label, g.count, g.issues, g.target) for g in groups] == [
            ("01 / 1", 32, 1, 40),
            ("2", 20, 0, 30),
        ]
        assert groups[0].percent == pytest.approx(50)

    def test_a_shared_row_never_takes_the_place_of_a_value_with_its_label(self):
        # The column also holds the literal value "01 / 1", which has no target.
        targets = _targets(**{"1": (40, 20), "2": (30, 9)})
        targets.keys["01"] = "1"
        counts = {"01": 2, "1": 30, "01 / 1": 7, "2": 20}

        groups = group_table(counts, {"01 / 1": 3}, 5, targets)

        assert [(g.label, g.count, g.issues, g.target) for g in groups] == [
            ("01 / 1 (same unit)", 32, 0, 40),
            ("2", 20, 0, 30),
            ("01 / 1", 7, 3, None),
        ]
        assert sum(g.count for g in groups) == sum(counts.values())

    def test_a_value_with_its_own_target_keeps_its_label_too(self):
        # The literal value "01 / 1" names a unit of its own, with a target.
        targets = _targets(**{"1": (40, 20), "01 / 1": (10, 5)})
        targets.keys["01"] = "1"

        groups = _by_label(group_table({"01": 2, "1": 30, "01 / 1": 7}, {}, 5, targets))

        assert (groups["01 / 1"].count, groups["01 / 1"].target) == (7, 10)
        shared = groups["01 / 1 (same unit)"]
        assert (shared.count, shared.target) == (32, 40)

    def test_without_targets_values_keep_their_own_rows(self):
        groups = group_table({"01": 6, "1": 30}, {}, 5)

        assert [g.label for g in groups] == ["1", "01"]

    def test_without_targets_groups_have_three_cells(self):
        (group,) = group_table({"a": 30}, {}, 5)

        assert group.target is None
        assert group.cells() == ("30", "100.0%", "0")
