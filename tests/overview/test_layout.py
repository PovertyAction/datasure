"""Page cards wrap into balanced rows of at most three."""

import pytest

from datasure.overview.layout import card_rows


@pytest.mark.parametrize(
    ("count", "rows"),
    [
        (0, []),
        (1, [1]),
        (2, [2]),
        (3, [3]),
        (4, [2, 2]),
        (5, [3, 2]),
        (6, [3, 3]),
        (7, [3, 2, 2]),
        (8, [3, 3, 2]),
        (9, [3, 3, 3]),
        (10, [3, 3, 2, 2]),
    ],
)
def test_rows_are_balanced_with_the_longer_rows_first(count, rows):
    assert card_rows(count) == rows


def test_most_cards_per_row_can_change():
    assert card_rows(5, most=2) == [2, 2, 1]
