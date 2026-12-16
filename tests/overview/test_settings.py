"""The Summary Report settings: what turns Project Overview on, and its pages."""

import pytest
from pydantic import ValidationError

from datasure.overview.settings import (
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
