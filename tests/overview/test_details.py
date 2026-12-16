"""Survey details' issues resolved by check, read from the checks table rows."""

from datasure.overview.details import CheckRow, resolution_by_check


def _row(label, still_open, resolved, **fields):
    return CheckRow(
        label,
        f"{still_open:,}",
        resolved=f"{resolved:,}",
        open_count=still_open,
        resolved_count=resolved,
        **fields,
    )


def test_the_check_with_the_most_still_open_comes_first():
    checks = [_row("Duplicates", 2, 8), _row("Outliers", 9, 1), _row("GPS", 5, 5)]

    assert [r.label for r in resolution_by_check(checks)] == [
        "Outliers",
        "GPS",
        "Duplicates",
    ]


def test_resolved_and_still_open_with_their_share():
    (row,) = resolution_by_check([_row("Duplicates", 1, 3)])

    assert (row.resolved, row.still_open) == (3, 1)
    assert row.resolved_percent == 75.0


def test_checks_that_failed_or_count_nothing_are_left_out():
    checks = [
        CheckRow("Outliers", "—", failed=True),
        CheckRow("Missing Values", "12.5%"),
        _row("GPS", 0, 0),
        _row("Duplicates", 1, 0),
    ]

    assert [r.label for r in resolution_by_check(checks)] == ["Duplicates"]
