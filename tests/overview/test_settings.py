"""The Summary Report settings: what turns Project Overview on, and its pages."""

import pytest
from pydantic import ValidationError

from datasure.overview.settings import (
    DEFAULT_SUPPRESSION_THRESHOLD,
    MAX_BREAKDOWNS,
    TITLE_MAX_LENGTH,
    SummaryReportSettings,
    load_summary_report,
    merge_summary_report,
    save_summary_report,
)

PAGES = ["household", "individual"]


class TestShowsOverview:
    def test_off_by_default(self):
        assert not SummaryReportSettings().shows_overview(PAGES)

    def test_enabled_with_an_included_page(self):
        settings = SummaryReportSettings(enabled=True, included_pages=["individual"])

        assert settings.shows_overview(PAGES)

    def test_enabled_with_no_page_included(self):
        assert not SummaryReportSettings(enabled=True).shows_overview(PAGES)

    def test_an_include_for_a_removed_page_does_not_count(self):
        settings = SummaryReportSettings(enabled=True, included_pages=["midline"])

        assert not settings.shows_overview(PAGES)

    def test_included_pages_follow_the_navigation_order(self):
        settings = SummaryReportSettings(included_pages=["individual", "household"])

        assert settings.included(PAGES) == ["household", "individual"]


class TestWithIncludes:
    def test_toggles_set_each_page_and_keep_pages_not_shown(self):
        # Midline was removed but its include is kept, so it doesn't move.
        settings = SummaryReportSettings(included_pages=["midline", "household"])

        updated = settings.with_includes({"household": False, "individual": True})

        assert updated.included_pages == ["midline", "individual"]


class TestModel:
    def test_title_and_description_are_trimmed(self):
        settings = SummaryReportSettings(title="  Endline  ", description=" Text \n")

        assert (settings.title, settings.description) == ("Endline", "Text")

    def test_a_title_too_long_is_rejected(self):
        with pytest.raises(ValidationError):
            SummaryReportSettings(title="x" * (TITLE_MAX_LENGTH + 1))

    def test_included_pages_are_kept_once(self):
        settings = SummaryReportSettings(included_pages=["a", "b", "a"])

        assert settings.included_pages == ["a", "b"]


class TestFile:
    def test_saved_settings_load_back(self, tmp_path):
        path = tmp_path / "settings" / "summary_report_settings.json"
        settings = SummaryReportSettings(
            enabled=True,
            title="Endline",
            description="Three districts",
            included_pages=["household"],
        )

        save_summary_report(path, settings)

        assert load_summary_report(path) == settings

    def test_a_missing_file_gives_the_defaults(self, tmp_path):
        assert load_summary_report(tmp_path / "none.json") == SummaryReportSettings()

    @pytest.mark.parametrize(
        "content", ["not json", '{"enabled": "maybe"}', '{"title": 5}']
    )
    def test_an_unreadable_file_gives_the_defaults(self, tmp_path, content):
        path = tmp_path / "summary_report_settings.json"
        path.write_text(content)

        assert load_summary_report(path) == SummaryReportSettings()

    def test_a_file_that_is_not_utf8_gives_the_defaults(self, tmp_path):
        path = tmp_path / "summary_report_settings.json"
        # 0x81 is invalid in UTF-8 and in cp1252, the Windows default.
        path.write_bytes(b'{"title": "\x81"}')

        assert load_summary_report(path) == SummaryReportSettings()


class TestMerge:
    def test_an_unconfigured_project_takes_the_bundles_settings(self):
        incoming = SummaryReportSettings(
            enabled=True, title="Endline", included_pages=["household"]
        )

        merged = merge_summary_report(None, incoming)

        assert merged == incoming

    def test_a_project_saved_off_keeps_its_own_and_adds_the_bundles_pages(self):
        local = SummaryReportSettings(included_pages=["individual"])
        incoming = SummaryReportSettings(
            enabled=True, title="Theirs", description="d", included_pages=["household"]
        )

        merged = merge_summary_report(local, incoming)

        assert (merged.enabled, merged.title, merged.description) == (False, "", "")
        assert merged.included_pages == ["individual", "household"]

    def test_a_configured_project_keeps_its_own_and_adds_the_bundles_pages(self):
        local = SummaryReportSettings(title="Ours", included_pages=["individual"])
        incoming = SummaryReportSettings(
            enabled=True, title="Theirs", included_pages=["household"]
        )

        merged = merge_summary_report(local, incoming)

        assert (merged.enabled, merged.title) == (False, "Ours")
        assert merged.included_pages == ["individual", "household"]


class TestBreakdowns:
    def test_no_breakdowns_and_a_threshold_of_5_by_default(self):
        settings = SummaryReportSettings()

        assert settings.breakdown_columns("household") == []
        assert settings.suppression_threshold == DEFAULT_SUPPRESSION_THRESHOLD == 5

    def test_up_to_three_columns_per_page(self):
        settings = SummaryReportSettings(
            breakdowns={"household": ["district", "arm", "district", "region"]}
        )

        assert MAX_BREAKDOWNS == 3
        assert settings.breakdown_columns("household") == [
            "district",
            "arm",
            "region",
        ]

    def test_more_than_three_columns_are_rejected(self):
        with pytest.raises(ValidationError):
            SummaryReportSettings(breakdowns={"household": ["a", "b", "c", "d"]})

    def test_a_page_with_no_columns_is_dropped(self):
        assert SummaryReportSettings(breakdowns={"household": []}).breakdowns == {}

    @pytest.mark.parametrize("threshold", [0, 1])
    def test_a_threshold_below_2_is_rejected(self, threshold):
        with pytest.raises(ValidationError):
            SummaryReportSettings(suppression_threshold=threshold)

    def test_with_breakdowns_sets_the_given_pages_and_keeps_the_others(self):
        settings = SummaryReportSettings(
            breakdowns={"midline": ["arm"], "household": ["district"]}
        )

        updated = settings.with_breakdowns({"household": [], "individual": ["arm"]})

        assert updated.breakdowns == {"midline": ["arm"], "individual": ["arm"]}

    def test_saved_breakdowns_load_back(self, tmp_path):
        path = tmp_path / "summary_report_settings.json"
        settings = SummaryReportSettings(
            breakdowns={"household": ["district"]}, suppression_threshold=10
        )

        save_summary_report(path, settings)

        assert load_summary_report(path) == settings

    def test_merge_adds_the_bundles_breakdowns_for_pages_without_any(self):
        local = SummaryReportSettings(
            title="Ours",
            breakdowns={"household": ["district"]},
            suppression_threshold=10,
        )
        incoming = SummaryReportSettings(
            title="Theirs",
            breakdowns={"household": ["arm"], "individual": ["arm"]},
            suppression_threshold=3,
        )

        merged = merge_summary_report(local, incoming)

        assert merged.breakdowns == {
            "household": ["district"],
            "individual": ["arm"],
        }
        assert merged.suppression_threshold == 10

    def test_merge_keeps_the_stricter_threshold(self):
        local = SummaryReportSettings(title="Ours", suppression_threshold=5)
        incoming = SummaryReportSettings(suppression_threshold=10)

        assert merge_summary_report(local, incoming).suppression_threshold == 10
