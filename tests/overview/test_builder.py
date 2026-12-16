"""The Project Overview, built through its entry point on real project data.

As in ``test_check_headlines.py``, every DuckDB database and settings file
lives in a temporary cache, so the overview reads pages the way their check
pages do: the check_config table, saved page settings and the survey data.
"""

import json
from datetime import date, timedelta
from unittest.mock import patch

import polars as pl
import pytest

from datasure.checks import catalogue
from datasure.checks.context import CheckContext
from datasure.checks.health import clear_headline_cache
from datasure.checks.health_deltas import comparison_window
from datasure.checks.health_period import ComparisonPeriod
from datasure.checks.page_loading import load_check_data, load_page_config
from datasure.checks.progress import resolve_progress
from datasure.overview.builder import (
    PAGE_ERROR,
    Comparison,
    Issues,
    PageRef,
    PageSummary,
    Progress,
    build_overview,
    overview_pages,
    project_totals,
)
from datasure.overview.settings import SummaryReportSettings
from datasure.utils.config_utils import CONFIG_SCHEMA
from datasure.utils.dataframe_utils import get_df_columns
from datasure.utils.duckdb_utils import duckdb_save_table

PROJECT_ID = "overview1"
TODAY = date(2026, 11, 30)
YESTERDAY = TODAY - timedelta(days=1)
LAST_WEEK = TODAY - timedelta(days=7)
COMPARISON = Comparison(today=TODAY, period=ComparisonPeriod.DAY)


@pytest.fixture(autouse=True)
def mock_database_functions():
    """Override the autouse fixture from conftest to use real DuckDB files."""


@pytest.fixture(autouse=True)
def cache_dir(tmp_path):
    """Point every DuckDB database and settings file at a temporary cache."""

    def fake_cache_path(*parts):
        path = tmp_path.joinpath(*map(str, parts))
        path.parent.mkdir(parents=True, exist_ok=True)
        return path

    clear_headline_cache()
    with (
        patch("datasure.utils.duckdb_utils.get_cache_path", fake_cache_path),
        patch("datasure.checks.page_loading.get_cache_path", fake_cache_path),
    ):
        yield tmp_path
    clear_headline_cache()


def _survey(ids: list[str], dates: list[date] | None = None) -> pl.DataFrame:
    """Survey rows, keyed k1, k2, ..., with an ID and an optional date."""
    data = {"key": [f"k{i}" for i in range(1, len(ids) + 1)], "hhid": ids}
    if dates is not None:
        data["when"] = dates
    return pl.DataFrame(data)


def _page(name: str, alias: str, **config) -> dict:
    row = dict.fromkeys(CONFIG_SCHEMA)
    row.update(
        page_name=name, survey_data_name=alias, survey_key="key", survey_id="hhid"
    )
    row.update(config)
    return row


def _save_pages(*pages: dict) -> None:
    duckdb_save_table(
        PROJECT_ID,
        pl.DataFrame(list(pages), schema=CONFIG_SCHEMA),
        "check_config",
        "logs",
    )


def _save_page_settings(tmp_path, page_id: str, settings: dict) -> None:
    path = tmp_path / PROJECT_ID / "settings" / f"page_{page_id}_settings.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(settings))


def _include(*page_ids: str, **fields) -> SummaryReportSettings:
    return SummaryReportSettings(enabled=True, included_pages=list(page_ids), **fields)


# Household: h2 and h3 are duplicated, 3 unique IDs of a target of 10.
HOUSEHOLD = _survey(["h1", "h2", "h2", "h3", "h3"])
# Individual: h9 is duplicated, 2 unique IDs of a target of 5.
INDIVIDUAL = _survey(["h8", "h9", "h9"])


@pytest.fixture
def two_pages():
    _save_pages(
        _page("Household", "household", survey_target=10),
        _page("Individual", "individual", survey_target=5),
    )
    duckdb_save_table(PROJECT_ID, HOUSEHOLD, "household", "raw")
    duckdb_save_table(PROJECT_ID, INDIVIDUAL, "individual", "raw")


def _summary_rows(page_number: int):
    """The rows Summary shows on the page, for comparing with the overview."""
    config = load_page_config(PROJECT_ID, page_number)
    data = load_check_data(PROJECT_ID, config)
    ctx = CheckContext(PROJECT_ID, config, data, get_df_columns(data.page_data))
    window = comparison_window(ctx, COMPARISON.period, TODAY)
    rows = catalogue.check_health_rows(ctx, catalogue.nav_items(ctx), window)
    return ctx, {row.item.slug: row for row in rows}


class TestPageSummaries:
    def test_each_card_matches_its_pages_summary_rows(self, two_pages):
        overview = build_overview(
            PROJECT_ID, _include("household", "individual"), COMPARISON
        )

        assert [p.page.page_name for p in overview.pages] == ["Household", "Individual"]
        for number, page in enumerate(overview.pages, start=1):
            ctx, rows = _summary_rows(number)
            resolved = resolve_progress(ctx)
            assert page.has_data
            assert (page.progress.achieved, page.progress.target) == (
                resolved.achieved,
                resolved.target,
            )
            assert page.progress.achieved == rows["progress"].headline.count
            assert page.issues.open == rows["duplicates"].headline.outstanding
            assert page.issues.resolved == rows["duplicates"].headline.resolved

    def test_figures_on_household(self, two_pages):
        overview = build_overview(PROJECT_ID, _include("household"), COMPARISON)

        (page,) = overview.pages
        assert (page.progress.achieved, page.progress.target) == (3, 10)
        assert page.progress.basis == "unique IDs"
        assert page.progress.percent == pytest.approx(30)
        assert (page.issues.open, page.issues.resolved, page.issues.found) == (2, 0, 2)

    def test_checks_that_are_not_set_up_are_left_out(self, two_pages):
        # No outlier columns, no GPS columns and no backcheck dataset: only
        # Duplicates counts issues, and the backcheck rate is not configured.
        _, rows = _summary_rows(1)
        assert rows["outliers"].headline is None
        assert rows["backchecks"].headline is None

        (page,) = build_overview(PROJECT_ID, _include("household"), COMPARISON).pages

        assert page.issues.open == rows["duplicates"].headline.outstanding
        assert not page.backcheck.configured
        assert page.backcheck.error_rate is None
        assert page.unavailable == ()

    def test_a_page_with_no_data_is_empty(self, two_pages):
        _save_pages(
            _page("Household", "household", survey_target=10),
            _page("Endline", "endline", survey_target=8),
        )

        overview = build_overview(PROJECT_ID, _include("endline"), COMPARISON)

        (page,) = overview.pages
        assert not page.has_data
        assert (page.progress, page.issues) == (None, None)
        assert overview.totals.interviews == 0
        assert overview.totals.percent is None

    def test_a_page_that_fails_shows_an_error_and_the_others_still_build(
        self, two_pages
    ):
        real = load_check_data

        def failing(project_id, config):
            if config.page_name == "Household":
                raise OSError("database is locked")
            return real(project_id, config)

        with patch("datasure.overview.builder.load_check_data", failing):
            overview = build_overview(
                PROJECT_ID, _include("household", "individual"), COMPARISON
            )

        household, individual = overview.pages
        assert household.error == PAGE_ERROR
        assert "locked" not in household.error
        assert individual.has_data
        assert overview.totals.interviews == individual.progress.achieved

    def test_the_backcheck_error_rate_is_the_summary_rows(self, two_pages):
        _save_pages(
            _page(
                "Household",
                "household",
                survey_target=10,
                backcheck_data_name="backcheck",
                backcheck_target_percent=10,
            )
        )
        survey = pl.DataFrame(
            {"key": ["k1", "k2", "k3"], "hhid": ["h1", "h2", "h3"], "age": [30, 31, 33]}
        )
        backcheck = pl.DataFrame(
            {"key": ["b1", "b2", "b3"], "hhid": ["h1", "h2", "h3"], "age": [30, 99, 33]}
        )
        duckdb_save_table(PROJECT_ID, survey, "household", "raw")
        duckdb_save_table(PROJECT_ID, backcheck, "backcheck", "raw")
        duckdb_save_table(
            PROJECT_ID,
            pl.DataFrame(
                {
                    "search_type": ["exact"],
                    "pattern": ["age"],
                    "column_name": [["age"]],
                    "category": [1],
                    "ok_range_type": [None],
                    "ok_range_values": [None],
                    "ttest": [False],
                    "prtest": [False],
                    "signrank": [False],
                    "reliability": [False],
                },
                schema_overrides={
                    "ok_range_type": pl.String,
                    "ok_range_values": pl.List(pl.Float64),
                },
            ),
            "backchecks_household",
            "logs",
        )
        _, rows = _summary_rows(1)

        (page,) = build_overview(PROJECT_ID, _include("household"), COMPARISON).pages

        assert page.backcheck.configured
        assert page.backcheck.error_rate == rows["backchecks"].headline.rate == 33.33
        # The unattributed mismatch is an open issue, like the duplicates.
        assert page.issues.open == 1


class TestTotals:
    def test_totals_are_the_sum_of_the_cards(self, two_pages):
        overview = build_overview(
            PROJECT_ID, _include("household", "individual"), COMPARISON
        )

        totals, pages = overview.totals, overview.pages
        assert totals.interviews == sum(p.progress.achieved for p in pages) == 5
        assert totals.issues.open == sum(p.issues.open for p in pages) == 3
        assert totals.issues.resolved == sum(p.issues.resolved for p in pages) == 0
        assert totals.issues.found == 3

    def test_the_combined_percentage_when_every_page_counts_the_same(self, two_pages):
        overview = build_overview(
            PROJECT_ID, _include("household", "individual"), COMPARISON
        )

        assert overview.totals.target == 15
        assert overview.totals.percent == pytest.approx(5 / 15 * 100)

    def test_no_combined_percentage_when_the_bases_differ(self, two_pages, tmp_path):
        individual = INDIVIDUAL.with_columns(outcome=pl.lit("complete"))
        duckdb_save_table(PROJECT_ID, individual, "individual", "raw")
        _save_page_settings(
            tmp_path,
            "individual",
            {"progress": {"outcome": "outcome", "outcome_vals": ["complete"]}},
        )

        overview = build_overview(
            PROJECT_ID, _include("household", "individual"), COMPARISON
        )

        bases = {page.progress.basis for page in overview.pages}
        assert bases == {"unique IDs", "completed interviews"}
        assert overview.totals.interviews == 5
        assert (overview.totals.target, overview.totals.percent) == (None, None)

    def test_no_combined_percentage_when_a_page_has_no_target(self, two_pages):
        _save_pages(
            _page("Household", "household", survey_target=10),
            _page("Individual", "individual"),
        )

        overview = build_overview(
            PROJECT_ID, _include("household", "individual"), COMPARISON
        )

        assert overview.pages[1].progress.target is None
        assert overview.totals.percent is None


class TestChanges:
    @pytest.fixture
    def dated(self):
        # h3 was first submitted today, and h2's second record makes it a
        # duplicate today; h1 was submitted last week.
        _save_pages(
            _page("Household", "household", survey_target=10, survey_date="when")
        )
        survey = _survey(["h1", "h2", "h2", "h3"], [LAST_WEEK, LAST_WEEK, TODAY, TODAY])
        duckdb_save_table(PROJECT_ID, survey, "household", "raw")

    def test_changes_match_the_summary_rows(self, dated):
        _, rows = _summary_rows(1)

        overview = build_overview(PROJECT_ID, _include("household"), COMPARISON)

        (page,) = overview.pages
        assert overview.since == "yesterday"
        assert page.latest_submission == TODAY
        assert page.progress.change == rows["progress"].delta.outstanding == 1
        assert page.issues.open_change == rows["duplicates"].delta.outstanding == 1
        assert overview.totals.interviews_change == 1
        assert overview.totals.percent_change == pytest.approx(10)
        assert overview.totals.issues.open_change == 1

    def test_no_changes_without_a_date_column(self, two_pages):
        overview = build_overview(PROJECT_ID, _include("household"), COMPARISON)

        (page,) = overview.pages
        assert overview.since is None
        assert (page.progress.change, page.issues.open_change) == (None, None)
        assert overview.totals.interviews_change is None

    def test_no_total_change_when_a_page_has_no_progress(self):
        dated = PageSummary(
            PageRef(1, "Household", "household"),
            has_data=True,
            progress=Progress(achieved=5, target=10, basis="unique IDs", change=2),
        )
        empty = PageSummary(PageRef(2, "Individual", "individual"), has_data=False)

        totals = project_totals([dated, empty])

        assert totals.interviews == 5
        assert totals.interviews_change is None

    def test_no_issue_changes_when_a_page_has_no_issue_figures(self):
        counted = PageSummary(
            PageRef(1, "Household", "household"),
            has_data=True,
            issues=Issues(open=3, resolved=1, open_change=2, resolved_change=1),
        )
        empty = PageSummary(PageRef(2, "Individual", "individual"), has_data=False)

        totals = project_totals([counted, empty])

        assert (totals.issues.open, totals.issues.resolved) == (3, 1)
        assert totals.issues.open_change is None
        assert totals.issues.resolved_change is None


class TestIncludedPages:
    def test_pages_are_included_by_id_in_navigation_order(self):
        settings = _include("individual", "household")

        pages = overview_pages(settings, ["Household", "Midline", "Individual"])

        assert [(p.page_number, p.page_name_id) for p in pages] == [
            (1, "household"),
            (3, "individual"),
        ]

    def test_removing_a_page_keeps_the_other_pages_includes(self):
        # Midline was the second page and included; Individual was not.
        settings = _include("household", "midline")

        pages = overview_pages(settings, ["Household", "Individual"])

        assert [(p.page_number, p.page_name) for p in pages] == [(1, "Household")]

    def test_the_title_and_description_come_from_the_settings(self, two_pages):
        settings = _include(
            "household", title="Endline 2026", description="Three districts."
        )

        overview = build_overview(PROJECT_ID, settings, COMPARISON)

        assert (overview.title, overview.description) == (
            "Endline 2026",
            "Three districts.",
        )
