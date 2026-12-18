"""How Project Overview lays out its page cards. No Streamlit."""


def card_rows(count: int, most: int = 3) -> list[int]:
    """Split `count` cards into balanced rows of at most `most`, longer rows first.

    Every row is then drawn with as many columns as the first, so all cards
    are the same width and a short last row sits to the left.

    Parameters
    ----------
    count : int
        The number of cards.
    most : int
        The most cards in a row.

    Examples
    --------
    >>> card_rows(7)
    [3, 2, 2]
    """
    if count <= 0:
        return []
    rows = -(-count // most)
    short, extra = divmod(count, rows)
    return [short + 1] * extra + [short] * (rows - extra)
