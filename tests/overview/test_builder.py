"""The Project Overview, built through its entry point on real project data.

As in ``test_check_headlines.py``, every DuckDB database and settings file
lives in a temporary cache, so the overview reads pages the way their check
pages do: the check_config table, saved page settings and the survey data.
"""

import json
from datetime import date, datetime, time, timedelta
from types import SimpleNamespace
from unittest.mock import patch

import polars as pl
import pytest

from datasure.checks import catalogue
from datasure.checks.backchecks.attribution import (
    ATTRIBUTION_LOG_SCHEMA,
    attribution_table,
)
from datasure.checks.context import CheckContext
from datasure.checks.enumerator.attention import IssueCounts
from datasure.checks.health import clear_headline_cache
from datasure.checks.health_deltas import comparison_window
from datasure.checks.health_period import ComparisonPeriod, Weekday
from datasure.checks.page_loading import load_check_data, load_page_config
from datasure.checks.progress import resolve_progress
from datasure.checks.progress_tracking import UnitRow
from datasure.overview.breakdowns import (
    NO_VALUE,
    Hidden,
    breakdown_choices,
    page_breakdown,
)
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
from datasure.overview.details import page_details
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


# --- Effort and weekly activity -------------------------------------------- #


def _corrections(*entries: tuple) -> pl.DataFrame:
    """Correction log entries: (date, action, source, user)."""
    rows = [
        {
            "date": datetime.combine(day, time(9)),
            "KEY": f"k{i}",
            "action": action,
            "column": "age",
            "source": source,
            "check_type": source if action == "accept" else None,
            "user": user,
            "status": "Successful",
        }
        for i, (day, action, source, user) in enumerate(entries, start=1)
    ]
    return pl.DataFrame(rows, schema_overrides={"date": pl.Datetime("us")})


def _attributions(*entries: tuple) -> pl.DataFrame:
    """Attribution log entries: (date, user)."""
    return pl.DataFrame(
        [
            {
                "survey_key": f"k{i}",
                "backcheck_key": f"b{i}",
                "column_name": "age",
                "survey_value": "30",
                "backcheck_value": "99",
                "source": "Enumerator",
                "note": None,
                "user": user,
                "date": datetime.combine(day, time(9)),
            }
            for i, (day, user) in enumerate(entries, start=1)
        ],
        schema=ATTRIBUTION_LOG_SCHEMA,
    )


@pytest.fixture
def logged(two_pages):
    """Household: 3 corrections over 2 days, 2 reviewers, 1 attribution.

    Individual: 1 correction today by a third reviewer.
    """
    duckdb_save_table(
        PROJECT_ID,
        _corrections(
            (LAST_WEEK, "modify value", "corrections_page", "Ama"),
            (TODAY, "accept", "outliers", "Kofi"),
            (TODAY, "remove row", "duplicates", "Ama"),
        ),
        "corr_log_household",
        "logs",
    )
    duckdb_save_table(
        PROJECT_ID,
        _corrections((TODAY, "remove value", "corrections_page", "Esi")),
        "corr_log_individual",
        "logs",
    )
    duckdb_save_table(
        PROJECT_ID,
        _attributions((TODAY, "Kofi")),
        attribution_table("household"),
        "logs",
    )


class TestEffort:
    def test_effort_counts_the_logs_across_pages(self, logged):
        overview = build_overview(
            PROJECT_ID, _include("household", "individual"), COMPARISON
        )

        effort = overview.activity.effort
        assert effort.corrections == 4
        assert effort.attributions == 1
        assert effort.reviewers == 3
        assert effort.review_days == 2

    def test_changes_count_what_was_logged_in_the_period(self, logged):
        effort = build_overview(
            PROJECT_ID, _include("household", "individual"), COMPARISON
        ).activity.effort

        assert effort.corrections_change == 3
        assert effort.attributions_change == 1
        # Ama reviewed last week; Kofi and Esi are new since yesterday.
        assert effort.reviewers_change == 2
        assert effort.review_days_change == 1

    def test_reviewers_are_counted_never_named(self, logged):
        overview = build_overview(
            PROJECT_ID, _include("household", "individual"), COMPARISON
        )

        assert not any(name in repr(overview) for name in ("Ama", "Kofi", "Esi"))

    def test_only_included_pages_count(self, logged):
        effort = build_overview(
            PROJECT_ID, _include("individual"), COMPARISON
        ).activity.effort

        assert (effort.corrections, effort.attributions, effort.reviewers) == (1, 0, 1)

    def test_no_logs_is_no_effort(self, two_pages):
        effort = build_overview(
            PROJECT_ID, _include("household"), COMPARISON
        ).activity.effort

        assert (effort.corrections, effort.reviewers, effort.review_days) == (0, 0, 0)
        assert effort.corrections_change == 0

    def test_no_page_logs_could_be_read_is_no_effort(self, logged):
        with patch(
            "datasure.overview.builder.page_logs", side_effect=OSError("locked")
        ):
            activity = build_overview(
                PROJECT_ID, _include("household", "individual"), COMPARISON
            ).activity

        assert activity.unavailable == ("Household", "Individual")
        assert (activity.effort.corrections, activity.effort.reviewers) == (0, 0)
        assert activity.fieldwork is None


class TestDailyActivity:
    @pytest.fixture
    def dated_pages(self, logged):
        _save_pages(
            _page("Household", "household", survey_target=10, survey_date="when"),
            _page("Individual", "individual", survey_target=5, survey_date="when"),
        )
        # h2 is resubmitted today but was first completed last week.
        household = _survey(
            ["h1", "h2", "h2", "h3"], [LAST_WEEK, LAST_WEEK, TODAY, TODAY]
        )
        individual = _survey(["h8"], [TODAY])
        duckdb_save_table(PROJECT_ID, household, "household", "raw")
        duckdb_save_table(PROJECT_ID, individual, "individual", "raw")

    def test_interviews_per_day_by_survey_date_across_pages(self, dated_pages):
        fieldwork = build_overview(
            PROJECT_ID, _include("household", "individual"), COMPARISON
        ).activity.fieldwork

        assert fieldwork.interviews == {LAST_WEEK: 2, TODAY: 2}
        assert (fieldwork.first, fieldwork.last) == (LAST_WEEK, TODAY)

    def test_corrections_per_day_by_log_date(self, dated_pages):
        fieldwork = build_overview(
            PROJECT_ID, _include("household", "individual"), COMPARISON
        ).activity.fieldwork

        assert sum(fieldwork.corrections.values()) == 4
        assert fieldwork.corrections[LAST_WEEK] == 1

    def test_weeks_follow_the_saved_week_start(self, dated_pages):
        comparison = Comparison(today=TODAY, week_start=Weekday.MONDAY)

        fieldwork = build_overview(
            PROJECT_ID, _include("household"), comparison
        ).activity.fieldwork

        # Monday 23 and Monday 30 November 2026.
        assert fieldwork.weeks == (LAST_WEEK, TODAY)

    def test_field_end_dates_by_page(self, dated_pages, tmp_path):
        end = TODAY + timedelta(days=10)
        _save_page_settings(
            tmp_path, "household", {"progress": {"field_end_date": end.isoformat()}}
        )

        fieldwork = build_overview(
            PROJECT_ID, _include("household", "individual"), COMPARISON
        ).activity.fieldwork

        assert [(line.day, line.pages) for line in fieldwork.end_lines] == [
            (end, ("Household",))
        ]

    def test_no_interviews_without_a_survey_date(self, logged):
        fieldwork = build_overview(
            PROJECT_ID, _include("household"), COMPARISON
        ).activity.fieldwork

        assert fieldwork.interviews == {}


# --- One page's details ------------------------------------------------------ #


def _save_backchecks(survey_target: int = 10, **config) -> None:
    """Household with a backcheck of h1-h3 whose age mismatches on h2."""
    _save_pages(
        _page(
            "Household",
            "household",
            survey_target=survey_target,
            backcheck_data_name="backcheck",
            backcheck_target_percent=10,
            **config,
        )
    )
    survey = pl.DataFrame(
        {"key": ["k1", "k2", "k3"], "hhid": ["h1", "h2", "h3"], "age": [30, 31, 33]}
    )
    backcheck = pl.DataFrame(
        {
            "key": ["b1", "b2", "b3"],
            "hhid": ["h1", "h2", "h3"],
            "age": [30, 99, 33],
            "bcdate": [LAST_WEEK, LAST_WEEK, TODAY],
        }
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


HOUSEHOLD_REF = PageRef(1, "Household", "household")
INDIVIDUAL_REF = PageRef(2, "Individual", "individual")


class TestPageDetails:
    def test_progress_with_its_basis(self, two_pages):
        details = page_details(PROJECT_ID, HOUSEHOLD_REF, COMPARISON)

        assert details.has_data
        assert (details.progress.achieved, details.progress.target) == (3, 10)
        assert details.progress.basis == "unique IDs"
        # Without a completion condition, progress counts submitted IDs.
        assert details.counts_submissions

    def test_details_for_each_page(self, two_pages):
        for number, ref in enumerate((HOUSEHOLD_REF, INDIVIDUAL_REF), start=1):
            ctx, _ = _summary_rows(number)

            details = page_details(PROJECT_ID, ref, COMPARISON)

            assert details.page == ref
            assert details.progress.achieved == resolve_progress(ctx).achieved

    def test_cumulative_progress_against_the_target(self, two_pages, tmp_path):
        _save_pages(
            _page("Household", "household", survey_target=10, survey_date="when")
        )
        survey = _survey(["h1", "h2", "h3"], [LAST_WEEK, LAST_WEEK, TODAY])
        duckdb_save_table(PROJECT_ID, survey, "household", "raw")
        end = TODAY + timedelta(days=7)
        _save_page_settings(
            tmp_path, "household", {"progress": {"field_end_date": end.isoformat()}}
        )

        details = page_details(PROJECT_ID, HOUSEHOLD_REF, COMPARISON)

        assert details.cumulative[0] == (LAST_WEEK, 2)
        assert details.cumulative[-1] == (TODAY, 3)
        assert details.projection.target == 10
        assert details.projection.end == end

    def test_progress_starts_at_the_first_submission(self, two_pages, tmp_path):
        _save_pages(
            _page("Household", "household", survey_target=10, survey_date="when")
        )
        survey = _survey(["h1", "h2", "h3"], [LAST_WEEK, YESTERDAY, TODAY])
        survey = survey.with_columns(
            outcome=pl.Series(["refused", "complete", "complete"])
        )
        duckdb_save_table(PROJECT_ID, survey, "household", "raw")
        _save_page_settings(
            tmp_path,
            "household",
            {"progress": {"outcome": "outcome", "outcome_vals": ["complete"]}},
        )

        details = page_details(PROJECT_ID, HOUSEHOLD_REF, COMPARISON)

        # h1, last week's submission, did not complete.
        assert details.cumulative[0] == (LAST_WEEK, 0)
        # The line stays at 0 until the day before the first completion.
        assert details.cumulative[1] == (YESTERDAY - timedelta(days=1), 0)
        assert details.cumulative[2] == (YESTERDAY, 1)
        assert details.cumulative[-1] == (TODAY, 2)
        assert details.projection.first == LAST_WEEK

    def test_progress_runs_flat_before_any_completion(self, two_pages, tmp_path):
        _save_pages(
            _page("Household", "household", survey_target=10, survey_date="when")
        )
        survey = _survey(["h1", "h2"], [LAST_WEEK, TODAY])
        survey = survey.with_columns(outcome=pl.Series(["refused", "refused"]))
        duckdb_save_table(PROJECT_ID, survey, "household", "raw")
        _save_page_settings(
            tmp_path,
            "household",
            {"progress": {"outcome": "outcome", "outcome_vals": ["complete"]}},
        )

        details = page_details(PROJECT_ID, HOUSEHOLD_REF, COMPARISON)

        assert details.cumulative == ((LAST_WEEK, 0), (TODAY, 0))
        assert details.projection.completed == 0

    def test_no_cumulative_chart_without_a_survey_date(self, two_pages):
        details = page_details(PROJECT_ID, HOUSEHOLD_REF, COMPARISON)

        assert details.cumulative == ()

    def test_effort_by_action_type(self, logged):
        actions = page_details(PROJECT_ID, HOUSEHOLD_REF, COMPARISON).actions

        assert actions.values_corrected == 1
        assert actions.flags_accepted == 1
        assert actions.values_removed == 0
        assert actions.rows_removed == 1
        assert actions.backcheck_attributions == 1

    def test_the_checks_table_lists_configured_checks_as_summary_shows_them(
        self, two_pages
    ):
        _, rows = _summary_rows(1)

        details = page_details(PROJECT_ID, HOUSEHOLD_REF, COMPARISON)

        # Outliers, GPS Checks and Backchecks are not set up; Progress and
        # Enumerator Stats describe the data rather than count issues.
        assert [check.label for check in details.checks] == [
            "Missing Values",
            "Duplicates",
        ]
        duplicates = details.checks[1]
        assert duplicates.still_open == rows["duplicates"].value == "2"
        assert duplicates.resolved == rows["duplicates"].resolved == "0"
        assert duplicates.flagged == "2"

    def test_no_backcheck_metrics_without_backchecks(self, two_pages):
        details = page_details(PROJECT_ID, HOUSEHOLD_REF, COMPARISON)

        assert details.backcheck is None

    def test_backcheck_metrics(self, two_pages):
        _save_backchecks()
        _, rows = _summary_rows(1)

        backcheck = page_details(PROJECT_ID, HOUSEHOLD_REF, COMPARISON).backcheck

        assert backcheck.error_rate == rows["backchecks"].headline.rate == 33.33
        # 3 of 3 surveys backchecked against a 10% target; 10% of a survey
        # target of 10 is 1 backcheck expected.
        assert (backcheck.backchecked, backcheck.eligible) == (3, 3)
        assert backcheck.coverage_percent == pytest.approx(100)
        assert backcheck.target_percent == 10
        assert backcheck.expected == 1
        assert (backcheck.attributed, backcheck.mismatches) == (0, 1)
        assert backcheck.error_rate_change is None

    def test_the_error_rate_change_by_backcheck_date(self, two_pages):
        _save_backchecks(backcheck_date="bcdate")

        backcheck = page_details(PROJECT_ID, HOUSEHOLD_REF, COMPARISON).backcheck

        # Last week: 1 mismatch of 2 compared (50%); now 1 of 3 (33.33%).
        assert backcheck.error_rate_change == pytest.approx(33.33 - 50, abs=0.01)

    def test_a_page_with_no_data(self, two_pages):
        _save_pages(_page("Household", "endline"))

        details = page_details(PROJECT_ID, HOUSEHOLD_REF, COMPARISON)

        assert not details.has_data
        assert details.checks == ()

    def test_pages_sharing_a_survey_count_its_corrections_once(self, logged):
        _save_pages(
            _page("Household", "household", survey_target=10),
            _page("Household revisit", "household", survey_target=10),
        )

        activity = build_overview(
            PROJECT_ID, _include("household", "household_revisit"), COMPARISON
        ).activity

        assert activity.effort.corrections == 3
        assert sum(activity.fieldwork.corrections.values()) == 3

    def test_a_log_that_cannot_be_read_leaves_the_rest_of_the_details(self, two_pages):
        with patch(
            "datasure.overview.details.page_logs", side_effect=OSError("locked")
        ):
            details = page_details(PROJECT_ID, HOUSEHOLD_REF, COMPARISON)

        assert details.logs_unavailable
        assert not details.error
        assert details.progress.achieved == 3
        assert [check.label for check in details.checks][-1] == "Duplicates"


# Household by district: h2 (k2, k3 in A) and h5 (k6, k7 in B) are duplicated.
DISTRICTS = pl.DataFrame(
    {
        "key": [f"k{i}" for i in range(1, 10)],
        "hhid": ["h1", "h2", "h2", "h3", "h4", "h5", "h5", "h6", "h7"],
        "district": ["A", "A", "A", "A", "A", "B", "B", None, "C"],
        "enum": ["e1"] * 9,
        "team": ["t1"] * 9,
        "lat": [6.6] * 9,
        "lon": [-0.2] * 9,
        "income": [1.0, 2.0, 3.0, 2.0, 1.0, 100.0, 2.0, 3.0, 1.0],
    }
)
GPS_COLUMNS = pl.DataFrame(
    {
        "alias": ["home"],
        "format_type": ["Separate Columns"],
        "delimiter": [None],
        "gps_column": [None],
        "latitude_column": ["lat"],
        "longitude_column": ["lon"],
        "altitude_column": [None],
        "accuracy_column": [None],
    },
    schema_overrides={
        "delimiter": pl.String,
        "gps_column": pl.String,
        "altitude_column": pl.String,
        "accuracy_column": pl.String,
    },
)
# income's 100 (k6, district B) is an IQR outlier and above the soft maximum.
OUTLIER_COLUMNS = pl.DataFrame(
    {
        "search_type": ["exact"],
        "pattern": [None],
        "column_name": [["income"]],
        "grouped_columns": [False],
        "locked": [False],
        "outlier_enabled": [True],
        "outlier_method": ["Interquartile Range (IQR)"],
        "outlier_multiplier": [1.5],
        "outlier_threshold": [3],
        "hard_min": [None],
        "soft_min": [0.0],
        "soft_max": [50.0],
        "hard_max": [None],
    }
)


@pytest.fixture
def districts():
    _save_pages(
        _page(
            "Household",
            "household",
            survey_target=10,
            enumerator="enum",
            team="team",
        )
    )
    duckdb_save_table(PROJECT_ID, DISTRICTS, "household", "raw")
    duckdb_save_table(PROJECT_ID, GPS_COLUMNS, "gps_columns_household", "logs")


class TestBreakdownChoices:
    def test_identifier_and_gps_columns_are_never_offered(self, districts):
        names = [choice.name for choice in breakdown_choices(PROJECT_ID, HOUSEHOLD_REF)]

        assert names == ["district", "income"]

    def test_a_column_with_more_than_50_values_is_not_offered(self, districts):
        survey = pl.DataFrame(
            {
                "key": [f"k{i}" for i in range(102)],
                "hhid": [f"h{i}" for i in range(102)],
                "village": [f"v{i % 51}" for i in range(102)],
                "arm": [f"a{i % 50}" for i in range(102)],
            }
        )
        duckdb_save_table(PROJECT_ID, survey, "household", "raw")

        choices = {c.name: c for c in breakdown_choices(PROJECT_ID, HOUSEHOLD_REF)}

        assert "village" not in choices
        assert choices["arm"].distinct == 50

    def test_a_text_column_that_looks_like_free_text_is_not_offered(self, districts):
        # Most names and comments were given by one submission each; a
        # district with one rare value is still offered.
        survey = DISTRICTS.with_columns(
            pl.Series(
                "name", ["Ama", "Kofi", "Esi", "Yaw", "Abena", "Kwame", "Ama", None, ""]
            ),
            pl.Series(
                "comment", ["", "", "", "", "", "", "", "", "called John at home"]
            ),
        )
        duckdb_save_table(PROJECT_ID, survey, "household", "raw")

        names = [c.name for c in breakdown_choices(PROJECT_ID, HOUSEHOLD_REF)]

        assert names == ["district", "income"]

    def test_a_column_that_looks_like_gps_is_never_offered(self, districts):
        survey = DISTRICTS.with_columns(
            pl.Series("home_gps", ["6.6 -0.2 10 5"] * 5 + ["6.7 -0.3 10 5"] * 4),
            pl.Series("household_latitude", [6.6] * 9),
        )
        duckdb_save_table(PROJECT_ID, survey, "household", "raw")

        names = [c.name for c in breakdown_choices(PROJECT_ID, HOUSEHOLD_REF)]

        assert names == ["district", "income"]

    def test_a_page_with_no_data_offers_nothing(self, districts):
        _save_pages(_page("Household", "endline"))

        assert breakdown_choices(PROJECT_ID, HOUSEHOLD_REF) == ()

    def test_details_offer_only_saved_columns_still_allowed(self, districts):
        details = page_details(
            PROJECT_ID,
            HOUSEHOLD_REF,
            COMPARISON,
            breakdowns=["hhid", "gone", "district", "lat"],
        )

        assert details.breakdown_columns == ("district",)


class TestPageBreakdown:
    def test_interviews_and_issues_by_group(self, districts):
        breakdown = page_breakdown(PROJECT_ID, HOUSEHOLD_REF, "district", threshold=2)

        groups = {group.label: group for group in breakdown.groups}
        # Each record holding a duplicated ID counts once.
        assert (groups["A"].count, groups["A"].issues) == (5, 2)
        assert (groups["B"].count, groups["B"].issues) == (2, 2)
        assert groups["A"].share == pytest.approx(5 / 9 * 100)
        # Missing Values is left out; GPS is set up but flags nothing here.
        assert breakdown.counted == ("Duplicates", "GPS")

    def test_page_totals_are_never_suppressed(self, districts):
        breakdown = page_breakdown(PROJECT_ID, HOUSEHOLD_REF, "district", threshold=2)

        assert (breakdown.submissions, breakdown.issues) == (9, 4)

    def test_small_groups_are_suppressed_and_flagged_for_the_notice(self, districts):
        breakdown = page_breakdown(PROJECT_ID, HOUSEHOLD_REF, "district", threshold=2)

        hidden = {g.label: g.hidden for g in breakdown.groups}
        assert hidden == {
            "A": Hidden.NONE,
            "B": Hidden.NONE,
            "C": Hidden.PRIMARY,
            NO_VALUE: Hidden.PRIMARY,
        }
        assert breakdown.suppressed

    def test_a_breakdown_with_no_small_group_is_not_suppressed(self, districts):
        survey = DISTRICTS.with_columns(
            pl.Series("arm", ["T", "T", "T", "T", "C", "C", "C", "C", "C"])
        )
        duckdb_save_table(PROJECT_ID, survey, "household", "raw")

        breakdown = page_breakdown(PROJECT_ID, HOUSEHOLD_REF, "arm", threshold=2)

        assert not breakdown.suppressed
        assert [(g.label, g.count) for g in breakdown.groups] == [("C", 5), ("T", 4)]

    def test_outliers_and_constraints_count_in_their_records_group(self, districts):
        duckdb_save_table(PROJECT_ID, OUTLIER_COLUMNS, "outliers_household", "logs")

        breakdown = page_breakdown(PROJECT_ID, HOUSEHOLD_REF, "district", threshold=2)

        groups = {group.label: group for group in breakdown.groups}
        # k6 (B) is a duplicate, an outlier and a constraint violation.
        assert groups["B"].issues == 4
        assert groups["A"].issues == 2
        assert breakdown.counted == ("Duplicates", "Outliers", "Constraints", "GPS")

    def test_a_page_with_no_data_has_no_breakdown(self, districts):
        _save_pages(_page("Household", "endline"))

        assert page_breakdown(PROJECT_ID, HOUSEHOLD_REF, "district", 5) is None

    def test_an_identifier_column_is_refused(self, districts):
        assert page_breakdown(PROJECT_ID, HOUSEHOLD_REF, "hhid", 5) is None

    def test_empty_strings_are_grouped_as_no_value(self, districts):
        survey = DISTRICTS.with_columns(
            pl.Series("district", ["A", "A", "A", "A", "A", "B", "B", "", " "])
        )
        duckdb_save_table(PROJECT_ID, survey, "household", "raw")

        breakdown = page_breakdown(PROJECT_ID, HOUSEHOLD_REF, "district", threshold=1)

        counts = {g.label: g.count for g in breakdown.groups}
        assert counts == {"A": 5, "B": 2, NO_VALUE: 2}

    def test_issues_no_group_shows_are_reported_as_unplaced(self, districts):
        # No record lacks a district, so there is no "(no value)" group.
        survey = DISTRICTS.with_columns(
            pl.Series("district", ["A", "A", "A", "A", "A", "B", "B", "C", "C"])
        )
        duckdb_save_table(PROJECT_ID, survey, "household", "raw")
        unattributed = IssueCounts(
            check="Duplicates",
            singular="record",
            plural="records",
            counts={"A": 1},
            unattributed=2,
        )

        with patch(
            "datasure.overview.breakdowns.catalogue.enumerator_other_checks",
            return_value=SimpleNamespace(counts=[unattributed], errors=[]),
        ):
            breakdown = page_breakdown(
                PROJECT_ID, HOUSEHOLD_REF, "district", threshold=1
            )

        assert breakdown.issues == 3
        assert sum(g.issues or 0 for g in breakdown.groups) == 1
        assert breakdown.unplaced == 2

    def test_details_skip_breakdown_checks_when_none_are_saved(self, districts):
        with patch("datasure.overview.breakdowns._offerable") as offerable:
            details = page_details(PROJECT_ID, HOUSEHOLD_REF, COMPARISON)

        assert details.breakdown_columns == ()
        offerable.assert_not_called()


# Districts as tracked units, synthetic: A and B in region R1, C and D in R2.
DISTRICT_TARGETS = pl.DataFrame(
    {
        "district_code": ["A", "B", "C", "D"],
        "region": ["R1", "R1", "R2", "R2"],
        "target": [8, 4, 3, 5],
    }
)
TRACKING_FILE_SETTINGS = {
    "tracking_target": "target",
    "tracking_unit": "district_code",
    "survey_unit": "district",
    "tracking_parents": ["region"],
}
# A master list: h1-h4 expected in A, h5 and h6 in B, h7 and h8 in C.
MASTER_LIST = pl.DataFrame(
    {
        "resp": [f"h{i}" for i in range(1, 9)],
        "district": ["A", "A", "A", "A", "B", "B", "C", "C"],
    }
)


def _track(tmp_path, tracking: pl.DataFrame, settings: dict) -> None:
    """Give the districts page a tracking dataset and its progress settings."""
    _save_pages(
        _page(
            "Household",
            "household",
            enumerator="enum",
            team="team",
            tracking_data_name="tracking",
        )
    )
    duckdb_save_table(PROJECT_ID, tracking, "tracking", "raw")
    _save_page_settings(tmp_path, "household", {"progress": settings})


def _by_unit(level: str) -> dict[str, UnitRow]:
    """The Progress check's By unit rows at one level, by unit."""
    config = load_page_config(PROJECT_ID, 1)
    data = load_check_data(PROJECT_ID, config)
    ctx = CheckContext(PROJECT_ID, config, data, get_df_columns(data.page_data))
    (rows,) = [
        lv.rows for lv in resolve_progress(ctx).unit_levels if lv.column == level
    ]
    return {row.unit: row for row in rows}


def _unit_targets(level: str) -> dict[str, int | None]:
    """The targets the Progress check's By unit gives at one level."""
    return {unit: row.target for unit, row in _by_unit(level).items()}


class TestBreakdownTargets:
    def test_a_tracking_files_unit_column_gives_unit_targets(
        self, districts, cache_dir
    ):
        _track(cache_dir, DISTRICT_TARGETS, TRACKING_FILE_SETTINGS)

        breakdown = page_breakdown(PROJECT_ID, HOUSEHOLD_REF, "district", threshold=2)

        groups = {group.label: group for group in breakdown.groups}
        assert breakdown.no_targets is None
        # A has h1-h4 of 8; B has h5 of 4.
        assert (groups["A"].target, groups["A"].percent) == (8, pytest.approx(50))
        assert (groups["B"].target, groups["B"].percent) == (4, pytest.approx(25))
        by_unit = _unit_targets("district_code")
        assert (groups["A"].target, groups["B"].target) == (by_unit["A"], by_unit["B"])
        # C has one submission, below the threshold of 2.
        assert (groups["C"].target, groups["C"].percent) == (None, None)
        assert groups["C"].cells(with_targets=True) == ("<2",) * 5
        assert groups[NO_VALUE].target is None
        # The page total: A, B and C's completed IDs of the file's 20.
        assert (breakdown.target, breakdown.achieved) == (20, 6)

    def test_a_tracking_files_parent_column_sums_its_units_targets(
        self, districts, cache_dir
    ):
        survey = DISTRICTS.with_columns(pl.Series("region", ["R1"] * 7 + [None, "R2"]))
        duckdb_save_table(PROJECT_ID, survey, "household", "raw")
        _track(cache_dir, DISTRICT_TARGETS, TRACKING_FILE_SETTINGS)

        breakdown = page_breakdown(PROJECT_ID, HOUSEHOLD_REF, "region", threshold=2)

        groups = {group.label: group for group in breakdown.groups}
        # R1 is A and B: 12, with 5 completed IDs.
        assert groups["R1"].target == 12 == _unit_targets("region")["R1"]
        assert groups["R1"].percent == pytest.approx(5 / 12 * 100)

    def test_parent_values_match_as_whole_numbers_and_trimmed_text(
        self, districts, cache_dir
    ):
        # The tracking file's regions are integers; the survey's are floats,
        # as a spreadsheet import can make them, or padded text.
        tracking = DISTRICT_TARGETS.with_columns(pl.Series("region", [1, 1, 2, 2]))
        _track(cache_dir, tracking, TRACKING_FILE_SETTINGS)
        floats = DISTRICTS.with_columns(pl.Series("region", [1.0] * 7 + [None, 2.0]))
        padded = DISTRICTS.with_columns(pl.Series("region", [" 1"] * 7 + [None, "2 "]))

        for survey, label in ((floats, "1.0"), (padded, " 1")):
            duckdb_save_table(PROJECT_ID, survey, "household", "raw")
            breakdown = page_breakdown(PROJECT_ID, HOUSEHOLD_REF, "region", threshold=1)

            groups = {group.label: group for group in breakdown.groups}
            # Region 1 is A and B: 12, as in By unit.
            assert groups[label].target == 12 == _unit_targets("region")["1"]

    def test_a_master_lists_unit_column_counts_its_respondents(
        self, districts, cache_dir
    ):
        _track(
            cache_dir,
            MASTER_LIST,
            {"tracking_id": "resp", "tracking_unit": "district"},
        )

        breakdown = page_breakdown(PROJECT_ID, HOUSEHOLD_REF, "district", threshold=2)

        groups = {group.label: group for group in breakdown.groups}
        assert breakdown.no_targets is None
        assert (groups["A"].target, groups["A"].percent) == (4, pytest.approx(100))
        # h5 and h6, both completed: h6 has no district in the survey, but the
        # master list places it in B, as By unit does.
        assert (groups["B"].target, groups["B"].percent) == (2, pytest.approx(100))
        assert (groups["A"].target, groups["B"].target) == (
            _unit_targets("district")["A"],
            _unit_targets("district")["B"],
        )

    def test_completions_count_where_the_progress_check_places_them(
        self, districts, cache_dir
    ):
        # k1 (h1) says R2, but the tracking file puts its district A in R1.
        survey = DISTRICTS.with_columns(
            pl.Series("region", ["R2"] + ["R1"] * 6 + [None, "R2"])
        )
        duckdb_save_table(PROJECT_ID, survey, "household", "raw")
        _track(cache_dir, DISTRICT_TARGETS, TRACKING_FILE_SETTINGS)

        breakdown = page_breakdown(PROJECT_ID, HOUSEHOLD_REF, "region", threshold=1)

        groups = {group.label: group for group in breakdown.groups}
        by_region = _by_unit("region")
        # R1 is A and B: h1-h5 of 12, though the survey puts h1 in R2.
        assert groups["R1"].percent == pytest.approx(5 / 12 * 100)
        assert groups["R1"].percent == pytest.approx(by_region["R1"].percentage)
        assert groups["R2"].percent == pytest.approx(by_region["R2"].percentage)

    def test_a_master_list_places_completions_by_its_own_units(
        self, districts, cache_dir
    ):
        # The survey says h5 is in A; the master list expects it in B.
        survey = DISTRICTS.with_columns(pl.Series("district", ["A"] * 7 + [None, "C"]))
        duckdb_save_table(PROJECT_ID, survey, "household", "raw")
        _track(
            cache_dir,
            MASTER_LIST,
            {"tracking_id": "resp", "tracking_unit": "district"},
        )

        breakdown = page_breakdown(PROJECT_ID, HOUSEHOLD_REF, "district", threshold=1)

        groups = {group.label: group for group in breakdown.groups}
        by_unit = _by_unit("district")
        # A's own h1-h4, all completed; h5's completion counts in B.
        assert groups["A"].percent == pytest.approx(100)
        assert groups["A"].percent == pytest.approx(by_unit["A"].percentage)
        assert groups["C"].percent == pytest.approx(by_unit["C"].percentage)

    def test_a_column_that_is_no_unit_or_parent_has_no_targets(
        self, districts, cache_dir
    ):
        survey = DISTRICTS.with_columns(
            pl.Series("arm", ["T", "T", "T", "T", "C", "C", "C", "C", "C"])
        )
        duckdb_save_table(PROJECT_ID, survey, "household", "raw")
        _track(cache_dir, DISTRICT_TARGETS, TRACKING_FILE_SETTINGS)

        breakdown = page_breakdown(PROJECT_ID, HOUSEHOLD_REF, "arm", threshold=2)

        assert breakdown.no_targets == "no match"
        assert breakdown.target is None
        assert all(group.target is None for group in breakdown.groups)

    def test_a_page_without_a_tracking_dataset_has_no_targets(self, districts):
        breakdown = page_breakdown(PROJECT_ID, HOUSEHOLD_REF, "district", threshold=2)

        assert breakdown.no_targets == "no tracking dataset"
        assert all(group.target is None for group in breakdown.groups)

    def test_an_unusable_tracking_dataset_gives_no_targets(self, districts, cache_dir):
        _track(
            cache_dir,
            DISTRICT_TARGETS,
            {**TRACKING_FILE_SETTINGS, "survey_unit": "gone"},
        )

        breakdown = page_breakdown(PROJECT_ID, HOUSEHOLD_REF, "district", threshold=2)

        assert breakdown.no_targets == "tracking dataset unusable"
