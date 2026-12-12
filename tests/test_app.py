"""Tests for datasure/app.py.

app.py is entirely module-level Streamlit code. Tests re-import it under
controlled mocks to exercise all branches without running a real server.
"""

import importlib
import json
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, call, patch

import pytest

from datasure.utils import cache_utils

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


class MockSessionState:
    """Mimics st.session_state: supports the ``in`` operator and attribute access."""

    def __init__(self, initial: dict | None = None) -> None:
        object.__setattr__(self, "_data", dict(initial or {}))

    def __contains__(self, key: str) -> bool:
        return key in object.__getattribute__(self, "_data")

    def __getattr__(self, key: str):
        return object.__getattribute__(self, "_data").get(key)

    def __setattr__(self, key: str, value) -> None:
        object.__getattribute__(self, "_data")[key] = value

    def __getitem__(self, key: str):
        return object.__getattribute__(self, "_data")[key]

    def as_dict(self) -> dict:
        return dict(object.__getattribute__(self, "_data"))


def _import_app(
    session_state: dict | None = None,
    page_names: list[str] | None = None,
    assets_dir_exists: bool = True,
    logo_exists: bool = True,
    footer_assets_exist: bool = True,
    summary_report=None,
    distinct_pages: bool = False,
    query_params: dict | None = None,
    sync_error: Exception | None = None,
) -> tuple:
    """Remove datasure.app from sys.modules, then re-import under controlled mocks.

    Returns (st_mock, session_state, config_service_cls, nav_mock).
    """
    sys.modules.pop("datasure.app", None)

    # A MockSessionState is used as-is so a test can inspect it after a raise.
    ss = (
        session_state
        if isinstance(session_state, MockSessionState)
        else MockSessionState(session_state or {})
    )
    st_mock = MagicMock()
    st_mock.session_state = ss
    st_mock.query_params = dict(query_params or {})

    nav_mock = MagicMock()
    st_mock.navigation.return_value = nav_mock
    if distinct_pages:
        # Each page its own object, so the navigation's order can be read.
        st_mock.Page.side_effect = lambda **kwargs: SimpleNamespace(**kwargs)

    _original_exists = Path.exists
    _original_read_text = Path.read_text

    def _mock_exists(self: Path) -> bool:
        if self.name == "assets":
            return assets_dir_exists
        if self.name == "datasure-icon.svg":
            return logo_exists
        if self.name in ("datasure-horizontal.svg", "IPA-primary-color-RGB.png"):
            return footer_assets_exist
        return _original_exists(self)

    def _mock_read_text(self: Path, *args, **kwargs) -> str:
        # The favicon reads datasure-icon.svg; keep it hermetic so the
        # fallback-assets-dir case does not touch a path that is absent on disk.
        if self.name == "datasure-icon.svg":
            return "<svg></svg>"
        return _original_read_text(self, *args, **kwargs)

    from datasure.overview.settings import SummaryReportSettings

    report = summary_report or SummaryReportSettings()
    with (
        patch.dict(sys.modules, {"streamlit": st_mock}),
        patch(
            "datasure.overview.settings.load_summary_report",
            return_value=report,
        ),
        patch("datasure.utils.config_utils.ConfigurationService") as cs_cls,
        patch.object(Path, "exists", _mock_exists),
        patch.object(Path, "read_text", _mock_read_text),
    ):
        cs_cls.return_value.get_page_names.return_value = list(page_names or [])
        cs_cls.return_value.sync_output_view_files.side_effect = sync_error
        importlib.import_module("datasure.app")

    return st_mock, ss, cs_cls, nav_mock


# ---------------------------------------------------------------------------
# Session state initialisation
# ---------------------------------------------------------------------------


class TestSessionStateInit:
    """Session state keys are initialised when absent, not overwritten when present."""

    def test_project_id_initialised_to_empty_string(self):
        _, ss, *_ = _import_app(session_state={})
        assert ss.st_project_id == ""

    def test_output_pages_initialised_to_empty_list_without_project(self):
        _, ss, *_ = _import_app(session_state={})
        assert ss.st_output_pages == []

    def test_existing_project_id_not_overwritten(self):
        _, ss, *_ = _import_app(
            session_state={"st_project_id": "abc12345"},
            page_names=[],
        )
        assert ss.st_project_id == "abc12345"

    def test_static_pages_stored_in_session_state(self):
        _, ss, *_ = _import_app(session_state={})
        assert ss.st_start_page is not None
        assert ss.st_import_data_page is not None
        assert ss.st_prep_data_page is not None
        assert ss.st_config_checks_page is not None

    def test_output_page1_and_corr_default_none_without_pages(self):
        _, ss, *_ = _import_app(
            session_state={"st_project_id": "abc12345"},
            page_names=[],
        )
        assert ss.st_output_page1 is None
        assert ss.st_corr_page is None


# ---------------------------------------------------------------------------
# Navigation - no project ID
# ---------------------------------------------------------------------------


class TestNavigationNoProject:
    """When st_project_id is empty only the start-page nav is built."""

    def test_navigation_called_once(self):
        st_mock, *_ = _import_app(session_state={})
        st_mock.navigation.assert_called_once()

    def test_nav_dict_has_single_unnamed_section(self):
        st_mock, *_ = _import_app(session_state={})
        nav_arg = st_mock.navigation.call_args[0][0]
        assert list(nav_arg.keys()) == [""]

    def test_nav_single_section_contains_one_page(self):
        st_mock, *_ = _import_app(session_state={})
        nav_arg = st_mock.navigation.call_args[0][0]
        assert len(nav_arg[""]) == 1

    def test_config_service_not_called(self):
        _st, _ss, cs_cls, _nav = _import_app(session_state={})
        cs_cls.assert_not_called()

    def test_nav_run_is_called(self):
        _st, _ss, _cs, nav_mock = _import_app(session_state={})
        nav_mock.run.assert_called_once()

    def test_output_pages_remain_empty(self):
        _, ss, *_ = _import_app(session_state={})
        assert ss.st_output_pages == []


# ---------------------------------------------------------------------------
# Navigation - project ID set, no pages configured
# ---------------------------------------------------------------------------


class TestNavigationProjectNoPages:
    """With a project ID but no configured check pages."""

    @pytest.fixture
    def result(self):
        return _import_app(
            session_state={"st_project_id": "abc12345"},
            page_names=[],
        )

    def test_config_service_called_with_project_id(self, result):
        _st, _ss, cs_cls, _nav = result
        cs_cls.assert_called_once_with("abc12345")

    def test_navigation_has_single_section(self, result):
        st_mock, *_ = result
        nav_arg = st_mock.navigation.call_args[0][0]
        assert list(nav_arg.keys()) == [""]

    def test_navigation_section_has_four_pages(self, result):
        st_mock, *_ = result
        nav_arg = st_mock.navigation.call_args[0][0]
        assert len(nav_arg[""]) == 4

    def test_no_dqa_reports_section(self, result):
        st_mock, *_ = result
        nav_arg = st_mock.navigation.call_args[0][0]
        assert "DQA Reports" not in nav_arg

    def test_output_page1_remains_none(self, result):
        _, ss, *_ = result
        assert ss.st_output_page1 is None

    def test_corr_page_remains_none(self, result):
        _, ss, *_ = result
        assert ss.st_corr_page is None

    def test_nav_run_is_called(self, result):
        _st, _ss, _cs, nav_mock = result
        nav_mock.run.assert_called_once()


# ---------------------------------------------------------------------------
# Navigation - project ID set, pages configured
# ---------------------------------------------------------------------------


class TestNavigationProjectWithPages:
    """With a project ID and check pages configured."""

    @pytest.fixture
    def two_pages(self):
        return _import_app(
            session_state={"st_project_id": "abc12345"},
            page_names=["Household HFC", "Individual HFC"],
        )

    def test_navigation_has_three_sections(self, two_pages):
        st_mock, *_ = two_pages
        nav_arg = st_mock.navigation.call_args[0][0]
        assert len(nav_arg) == 3

    def test_dqa_reports_section_present(self, two_pages):
        st_mock, *_ = two_pages
        nav_arg = st_mock.navigation.call_args[0][0]
        assert "DQA Reports" in nav_arg

    def test_dqa_reports_page_count_matches(self, two_pages):
        st_mock, *_ = two_pages
        nav_arg = st_mock.navigation.call_args[0][0]
        assert len(nav_arg["DQA Reports"]) == 2

    def test_correction_section_present(self, two_pages):
        st_mock, *_ = two_pages
        nav_arg = st_mock.navigation.call_args[0][0]
        assert "---" in nav_arg

    def test_correction_section_has_two_pages(self, two_pages):
        st_mock, *_ = two_pages
        nav_arg = st_mock.navigation.call_args[0][0]
        assert len(nav_arg["---"]) == 2

    def test_output_pages_stored_in_session_state(self, two_pages):
        _st, ss, *_ = two_pages
        assert len(ss.st_output_pages) == 2

    def test_output_page1_stored_in_session_state(self, two_pages):
        _st, ss, *_ = two_pages
        assert ss.st_output_page1 is not None

    def test_corr_page_stored_in_session_state(self, two_pages):
        _st, ss, *_ = two_pages
        assert ss.st_corr_page is not None

    def test_output_page_files_named_sequentially(self, two_pages):
        st_mock, *_ = two_pages
        output_calls = [
            c
            for c in st_mock.Page.call_args_list
            if "output_view_" in c.kwargs.get("page", "")
        ]
        assert len(output_calls) == 2
        assert "output_view_1.py" in output_calls[0].kwargs["page"]
        assert "output_view_2.py" in output_calls[1].kwargs["page"]

    def test_single_configured_page(self):
        st_mock, ss, *_ = _import_app(
            session_state={"st_project_id": "abc12345"},
            page_names=["Single HFC"],
        )
        assert len(ss.st_output_pages) == 1
        nav_arg = st_mock.navigation.call_args[0][0]
        assert len(nav_arg["DQA Reports"]) == 1

    def test_nav_run_is_called(self, two_pages):
        _st, _ss, _cs, nav_mock = two_pages
        nav_mock.run.assert_called_once()

    def test_output_pages_list_reset_before_population(self, two_pages):
        """st_output_pages is always reset to [] before pages are appended."""
        _st, ss, *_ = two_pages
        # Result should contain exactly the configured pages, not accumulate
        assert len(ss.st_output_pages) == 2


# ---------------------------------------------------------------------------
# Navigation - Project Overview
# ---------------------------------------------------------------------------


class TestNavigationProjectOverview:
    """Project Overview is first under DQA Reports only when it has a page."""

    def _report_titles(self, **settings) -> list[str]:
        from datasure.overview.settings import SummaryReportSettings

        st_mock, *_ = _import_app(
            session_state={"st_project_id": "abc12345"},
            page_names=["Household HFC", "Individual HFC"],
            summary_report=SummaryReportSettings(**settings),
            distinct_pages=True,
        )
        nav_arg = st_mock.navigation.call_args[0][0]
        return [page.title for page in nav_arg["DQA Reports"]]

    def test_first_when_enabled_with_an_included_page(self):
        titles = self._report_titles(enabled=True, included_pages=["individual_hfc"])

        assert titles == ["Project Overview", "Household HFC", "Individual HFC"]

    @pytest.mark.parametrize(
        "settings",
        [
            {},
            {"enabled": True},
            {"enabled": False, "included_pages": ["household_hfc"]},
            {"enabled": True, "included_pages": ["removed_page"]},
        ],
        ids=["default", "no_page", "disabled", "removed_page"],
    )
    def test_absent_otherwise(self, settings):
        assert self._report_titles(**settings) == ["Household HFC", "Individual HFC"]


# ---------------------------------------------------------------------------
# Static pages always created
# ---------------------------------------------------------------------------


class TestStaticPages:
    """Start, Import, Prep, and Config pages are always created."""

    def test_start_page_is_default(self):
        st_mock, *_ = _import_app()
        first_call = st_mock.Page.call_args_list[0]
        assert first_call.kwargs.get("default") is True

    def test_start_page_uses_start_view(self):
        st_mock, *_ = _import_app()
        assert "start_view.py" in st_mock.Page.call_args_list[0].kwargs["page"]

    def test_import_page_uses_import_view(self):
        st_mock, *_ = _import_app()
        assert "import_view.py" in st_mock.Page.call_args_list[1].kwargs["page"]

    def test_prep_page_uses_prep_view(self):
        st_mock, *_ = _import_app()
        assert "prep_view.py" in st_mock.Page.call_args_list[2].kwargs["page"]

    def test_config_page_uses_config_view(self):
        st_mock, *_ = _import_app()
        assert "config_view.py" in st_mock.Page.call_args_list[3].kwargs["page"]

    def test_correction_page_uses_correction_view(self):
        st_mock, *_ = _import_app(
            session_state={"st_project_id": "abc12345"},
            page_names=["HFC"],
        )
        correction_calls = [
            c
            for c in st_mock.Page.call_args_list
            if "correction_view.py" in c.kwargs.get("page", "")
        ]
        assert len(correction_calls) == 1


# ---------------------------------------------------------------------------
# Assets directory and logo
# ---------------------------------------------------------------------------


class TestAssetsAndLogo:
    """Logo is loaded conditionally based on file existence."""

    def test_logo_called_when_logo_exists(self):
        st_mock, *_ = _import_app(assets_dir_exists=True, logo_exists=True)
        st_mock.logo.assert_called_once()

    def test_logo_not_called_when_logo_missing(self):
        st_mock, *_ = _import_app(assets_dir_exists=True, logo_exists=False)
        st_mock.logo.assert_not_called()

    def test_logo_arg_is_svg_string(self):
        st_mock, *_ = _import_app(assets_dir_exists=True, logo_exists=True)
        logo_arg = st_mock.logo.call_args[0][0]
        assert isinstance(logo_arg, str)
        assert logo_arg.endswith(".svg")

    def test_logo_loaded_with_fallback_assets_dir(self):
        """Logo is still loaded when the assets dir falls back to cwd."""
        st_mock, *_ = _import_app(assets_dir_exists=False, logo_exists=True)
        st_mock.logo.assert_called_once()

    def test_logo_not_loaded_when_fallback_and_missing(self):
        st_mock, *_ = _import_app(assets_dir_exists=False, logo_exists=False)
        st_mock.logo.assert_not_called()


# ---------------------------------------------------------------------------
# Sidebar footer
# ---------------------------------------------------------------------------


class TestSidebarFooter:
    """The footer renders branding when assets exist and degrades gracefully."""

    def test_footer_rendered_when_assets_exist(self):
        st_mock, *_ = _import_app(footer_assets_exist=True)

        # Divider, version + license captions are always rendered.
        st_mock.divider.assert_called()
        st_mock.caption.assert_called()

        # Horizontal logo is rendered via st.image with the SVG path.
        image_args = [c.args[0] for c in st_mock.image.call_args_list if c.args]
        assert any(a.endswith("datasure-horizontal.svg") for a in image_args)

        # IPA logo is rendered as a clickable outbound link (raw HTML).
        assert any(
            c.kwargs.get("unsafe_allow_html") is True
            for c in st_mock.markdown.call_args_list
        )

    def test_footer_renders_before_navigation(self):
        """Footer is rendered before nav_menu.run() so st.stop() cannot skip it."""
        st_mock, _ss, _cs, nav_mock = _import_app(footer_assets_exist=True)
        nav_mock.run.assert_called_once()

        # The footer divider must be recorded before the navigation run() call.
        call_names = [str(c) for c in st_mock.mock_calls]
        divider_idx = next(
            i for i, name in enumerate(call_names) if name.startswith("call.divider")
        )
        run_idx = next(i for i, name in enumerate(call_names) if ".run(" in name)
        assert divider_idx < run_idx

    def test_footer_assets_missing_does_not_crash(self):
        # Import must succeed (no FileNotFoundError) and skip the missing images.
        st_mock, *_ = _import_app(footer_assets_exist=False)
        image_args = [c.args[0] for c in st_mock.image.call_args_list if c.args]
        assert not any(a.endswith("datasure-horizontal.svg") for a in image_args)
        # Captions still render even when branding assets are absent.
        st_mock.caption.assert_called()


# ---------------------------------------------------------------------------
# Opening a project from the URL
# ---------------------------------------------------------------------------


class TestProjectFromUrl:
    """``?project=<id>`` opens a registered project at the start of a session."""

    def _import(self, tmp_path, project, session_state=None, sync_error=None):
        registry = tmp_path / "projects.json"
        registry.write_text(
            json.dumps({"abc12345": {"name": "P", "last_used": "2025-01-01 00:00:00"}})
        )
        with patch("datasure.utils.cache_utils.get_cache_path", return_value=registry):
            _, ss, cs_cls, _ = _import_app(
                session_state=session_state,
                query_params={"project": project},
                sync_error=sync_error,
            )
        return ss, cs_cls, json.loads(registry.read_text())

    def test_failed_sync_shows_error_and_leaves_no_project_open(self, tmp_path):
        ss = MockSessionState({})
        registry = tmp_path / "projects.json"
        registry.write_text(
            json.dumps({"abc12345": {"name": "P", "last_used": "2025-01-01 00:00:00"}})
        )
        with patch("datasure.utils.cache_utils.get_cache_path", return_value=registry):
            st_mock, ss, _, _ = _import_app(
                session_state=ss,
                query_params={"project": "abc12345"},
                sync_error=OSError("boom"),
            )
        assert ss.st_project_id == ""
        assert ss.st_url_project_applied is True
        st_mock.error.assert_called_once()
        st_mock.navigation.assert_called()
        assert (
            json.loads(registry.read_text())["abc12345"]["last_used"]
            == "2025-01-01 00:00:00"
        )

    def test_unreadable_registry_shows_error_and_loads_page(self, tmp_path):
        with patch(
            "datasure.utils.project_registry.read_registry",
            side_effect=OSError("locked"),
        ):
            ss, *_ = self._import(tmp_path, "abc12345")
        assert ss.st_project_id == ""

    @staticmethod
    def _registry_path_patch(registry_error: Exception | None = None):
        """Patch get_cache_path for projects.json; other paths resolve as usual."""
        real_get_cache_path = cache_utils.get_cache_path

        def _get_cache_path(*parts):
            if parts == ("projects.json",) and registry_error is not None:
                raise registry_error
            return real_get_cache_path(*parts)

        return patch(
            "datasure.utils.cache_utils.get_cache_path", side_effect=_get_cache_path
        )

    def test_unavailable_cache_dir_shows_error_and_loads_page(self):
        with self._registry_path_patch(OSError("read-only")):
            st_mock, ss, _, _ = _import_app(query_params={"project": "abc12345"})
        assert ss.st_project_id == ""
        st_mock.error.assert_called_once()
        st_mock.navigation.assert_called()

    def test_no_link_does_not_resolve_the_registry(self):
        with self._registry_path_patch() as get_path:
            st_mock, ss, _, _ = _import_app()
        assert call("projects.json") not in get_path.call_args_list
        assert ss.st_url_project_applied is True
        st_mock.error.assert_not_called()

    def test_registered_project_is_opened_and_stamped(self, tmp_path):
        ss, cs_cls, registry = self._import(tmp_path, "abc12345")
        assert ss.st_project_id == "abc12345"
        assert registry["abc12345"]["last_used"] > "2025-01-01 00:00:00"
        cs_cls.return_value.sync_output_view_files.assert_called_once()

    def test_unknown_project_is_ignored(self, tmp_path):
        ss, _, registry = self._import(tmp_path, "../../etc")
        assert ss.st_project_id == ""
        assert registry["abc12345"]["last_used"] == "2025-01-01 00:00:00"

    def test_url_does_not_override_a_later_choice(self, tmp_path):
        ss, *_ = self._import(
            tmp_path,
            "abc12345",
            session_state={"st_url_project_applied": True, "st_project_id": ""},
        )
        assert ss.st_project_id == ""


# ---------------------------------------------------------------------------
# Read-only notice
# ---------------------------------------------------------------------------


class TestReadOnlyNotice:
    """A host-provided read-only marker shows a warning above every page."""

    def _import(self, reason):
        with patch(
            "datasure.utils.cache_utils.read_only_reason", return_value=reason
        ) as mock_reason:
            st_mock, *_ = _import_app(session_state={"st_project_id": "abc12345"})
        return st_mock, mock_reason

    def test_warning_shown_with_reason(self):
        st_mock, mock_reason = self._import("Being edited by someone else")
        mock_reason.assert_called_once_with("abc12345")
        st_mock.warning.assert_called_once_with(
            "Being edited by someone else", icon=":material/lock:"
        )

    def test_no_warning_when_writable(self):
        st_mock, _ = self._import(None)
        st_mock.warning.assert_not_called()


# ---------------------------------------------------------------------------
# Menu position
# ---------------------------------------------------------------------------


class TestNavPosition:
    """A host can move the page menu to a top bar; nothing is lost either way."""

    def _nav_call(self, monkeypatch, value):
        if value is None:
            monkeypatch.delenv("DATASURE_NAV_POSITION", raising=False)
        else:
            monkeypatch.setenv("DATASURE_NAV_POSITION", value)
        st_mock, *_ = _import_app(
            session_state={"st_project_id": "abc12345"},
            page_names=["Page A", "Page B"],
        )
        return st_mock.navigation.call_args

    @pytest.mark.parametrize("value", [None, "", "sidebar", "hidden", "left"])
    def test_menu_stays_in_the_sidebar_by_default(self, monkeypatch, value):
        call = self._nav_call(monkeypatch, value)
        assert call.kwargs["position"] == "sidebar"
        assert len(call.args[0]["---"]) == 2

    @pytest.mark.parametrize("value", ["top", " TOP "])
    def test_host_can_move_the_menu_to_the_top(self, monkeypatch, value):
        call = self._nav_call(monkeypatch, value)
        assert call.kwargs["position"] == "top"

    def test_top_menu_keeps_every_page_and_names_the_last_group(self, monkeypatch):
        sidebar = self._nav_call(monkeypatch, None).args[0]
        top = self._nav_call(monkeypatch, "top").args[0]
        assert "---" not in top
        assert len(top["Corrections and export"]) == len(sidebar["---"]) == 2
        assert [len(pages) for pages in top.values()] == [
            len(pages) for pages in sidebar.values()
        ]

    def test_no_project_menu_follows_the_position_too(self, monkeypatch):
        monkeypatch.setenv("DATASURE_NAV_POSITION", "top")
        st_mock, *_ = _import_app(session_state={})
        assert st_mock.navigation.call_args.kwargs["position"] == "top"


# ---------------------------------------------------------------------------
# Navigation - Load data running
# ---------------------------------------------------------------------------


class TestNavigationWhileLoading:
    """While Load data runs, the app has only the Import page, menu hidden."""

    def test_only_the_import_page_is_registered(self):
        st_mock, ss, *_ = _import_app(
            session_state={"st_project_id": "abc12345", "st_import_running": True},
            page_names=["Household HFC"],
        )
        nav_arg = st_mock.navigation.call_args[0][0]
        # One page: nothing to navigate to, and the logo is no home link.
        assert nav_arg == [ss.st_import_data_page]
        assert st_mock.navigation.call_args.kwargs["position"] == "hidden"

    def test_menu_is_shown_when_no_load_runs(self):
        st_mock, *_ = _import_app(
            session_state={"st_project_id": "abc12345"}, page_names=[]
        )
        assert st_mock.navigation.call_args.kwargs["position"] == "sidebar"

    def test_a_stale_flag_without_a_project_does_not_lock(self):
        """With no project the Import page can't load, so it must not trap."""
        st_mock, *_ = _import_app(session_state={"st_import_running": True})
        nav_arg = st_mock.navigation.call_args[0][0]
        assert list(nav_arg.keys()) == [""]
        assert st_mock.navigation.call_args.kwargs["position"] == "sidebar"
