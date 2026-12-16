"""Comprehensive tests for config_view.py module."""

import sys
from unittest.mock import MagicMock, Mock, patch

import polars as pl
import pytest


@pytest.fixture(autouse=True)
def reset_streamlit_mocks():
    """Reset streamlit mocks between tests to avoid call count accumulation."""
    import streamlit as st

    # Reset before test (clears leftover calls from module imports)
    st.info.reset_mock()
    st.warning.reset_mock()
    st.error.reset_mock()
    st.success.reset_mock()
    st.title.reset_mock()
    st.markdown.reset_mock()
    st.caption.reset_mock()
    st.subheader.reset_mock()
    st.write.reset_mock()
    st.divider.reset_mock()
    st.columns.reset_mock()
    st.button.reset_mock()
    st.stop.reset_mock()

    yield

    # Reset after test
    st.info.reset_mock()
    st.warning.reset_mock()
    st.error.reset_mock()
    st.success.reset_mock()
    st.title.reset_mock()
    st.markdown.reset_mock()
    st.caption.reset_mock()
    st.subheader.reset_mock()
    st.write.reset_mock()
    st.divider.reset_mock()
    st.columns.reset_mock()
    st.button.reset_mock()
    st.stop.reset_mock()


class TestGetProjectId:
    """Test _get_project_id function."""

    def test_returns_project_id_when_present(self):
        """Test that project ID is returned when present in session state."""
        import streamlit as st

        from datasure.views.config_view import _get_project_id

        st.session_state.st_project_id = "project_123"

        result = _get_project_id()

        assert result == "project_123"
        st.info.assert_not_called()
        st.stop.assert_not_called()

    def test_shows_info_and_stops_when_no_project_id(self):
        """Test that info message is shown and execution stops when no project ID."""
        import streamlit as st

        from datasure.views.config_view import _get_project_id

        st.session_state.st_project_id = ""
        st.stop.side_effect = StopIteration

        with pytest.raises(StopIteration):
            _get_project_id()

        st.info.assert_called_once()
        call_args = st.info.call_args[0][0]
        assert "Select a project from the Start page" in call_args
        st.stop.assert_called_once()

    def test_shows_info_and_stops_when_none_project_id(self):
        """Test that info message is shown when project ID is None."""
        import streamlit as st

        from datasure.views.config_view import _get_project_id

        st.session_state.st_project_id = None
        st.stop.side_effect = StopIteration

        with pytest.raises(StopIteration):
            _get_project_id()

        st.info.assert_called_once()
        st.stop.assert_called_once()


class TestRenderHeader:
    """Test _render_header function."""

    def test_renders_title_and_subtitle(self):
        """Test that the page header title and subtitle are rendered."""
        import streamlit as st

        from datasure.views.config_view import _render_header

        _render_header()

        st.title.assert_called_once_with("Configure Checks")
        st.caption.assert_called_once_with(
            "Set up the quality checks DataSure will run on your survey data."
        )


class TestRenderConfigurationActions:
    """Test _render_configuration_actions function."""

    @patch("datasure.views.config_view.remove_check_configuration_form")
    @patch("datasure.views.config_view.edit_check_configuration_form")
    @patch("datasure.views.config_view.add_check_configuration_form")
    def test_renders_forms_in_columns(
        self, mock_add_form, mock_edit_form, mock_remove_form
    ):
        """Test that forms are rendered in columns."""
        import streamlit as st

        from datasure.views.config_view import _render_configuration_actions

        # Mock columns - use MagicMock to support context manager protocol
        mock_col1 = MagicMock()
        mock_col2 = MagicMock()
        mock_col3 = MagicMock()
        st.columns.return_value = [mock_col1, mock_col2, mock_col3]

        project_id = "test_project"
        alias_list = ["alias1", "alias2"]

        _render_configuration_actions(project_id, alias_list)

        # Verify columns created with correct proportions
        st.columns.assert_called_once_with([0.4, 0.3, 0.3])

        # Verify two buttons created (add + edit)
        assert st.button.call_count == 2
        add_call_kwargs = st.button.call_args_list[0][1]
        assert add_call_kwargs["on_click"] == mock_add_form
        assert add_call_kwargs["args"] == (project_id, alias_list)
        assert add_call_kwargs["type"] == "primary"

        edit_call_kwargs = st.button.call_args_list[1][1]
        assert edit_call_kwargs["on_click"] == mock_edit_form
        assert edit_call_kwargs["args"] == (project_id, alias_list)

        # Verify remove form called with correct parameter
        mock_remove_form.assert_called_once_with(project_id)

    @patch("datasure.views.config_view.remove_check_configuration_form")
    @patch("datasure.views.config_view.edit_check_configuration_form")
    @patch("datasure.views.config_view.add_check_configuration_form")
    def test_empty_alias_list(self, mock_add_form, mock_edit_form, mock_remove_form):
        """Test with empty alias list."""
        import streamlit as st

        from datasure.views.config_view import _render_configuration_actions

        mock_col1 = MagicMock()
        mock_col2 = MagicMock()
        mock_col3 = MagicMock()
        st.columns.return_value = [mock_col1, mock_col2, mock_col3]

        _render_configuration_actions("project_id", [])

        # Verify two buttons created
        assert st.button.call_count == 2

        # Verify add button callback and args
        add_call_kwargs = st.button.call_args_list[0][1]
        assert add_call_kwargs["on_click"] == mock_add_form
        assert add_call_kwargs["args"] == ("project_id", [])

        # Verify edit button callback and args
        edit_call_kwargs = st.button.call_args_list[1][1]
        assert edit_call_kwargs["on_click"] == mock_edit_form
        assert edit_call_kwargs["args"] == ("project_id", [])

        mock_remove_form.assert_called_once_with("project_id")

    @patch("datasure.views.config_view.remove_check_configuration_form")
    @patch("datasure.views.config_view.edit_check_configuration_form")
    @patch("datasure.views.config_view.add_check_configuration_form")
    def test_edit_button_label(self, mock_add_form, mock_edit_form, mock_remove_form):
        """Test that edit button has correct label."""
        import streamlit as st

        from datasure.views.config_view import _render_configuration_actions

        st.columns.return_value = [MagicMock(), MagicMock(), MagicMock()]

        _render_configuration_actions("project_id", ["alias1"])

        edit_call_args = st.button.call_args_list[1]
        assert ":material/edit:" in edit_call_args[0][0]
        assert "Edit Check Configuration" in edit_call_args[0][0]


class TestRenderConfigurationsDisplay:
    """Test _render_configurations_display function."""

    def test_shows_info_when_empty_configurations(self):
        """Test that info message is shown when no configurations exist."""
        import streamlit as st

        from datasure.views.config_view import _render_configurations_display

        mock_service = Mock()
        empty_df = pl.DataFrame()
        mock_service.get_all_configurations.return_value = empty_df

        _render_configurations_display(mock_service)

        mock_service.get_all_configurations.assert_called_once()
        st.info.assert_called_once_with(
            "No check configurations found. Please add a check configuration to start."
        )

    @patch("datasure.views.config_view.render_configuration_table")
    def test_renders_table_when_configurations_exist(self, mock_render_table):
        """Test that table is rendered when configurations exist."""
        import streamlit as st

        from datasure.views.config_view import _render_configurations_display

        mock_service = Mock()
        config_df = pl.DataFrame([{"page_name": "Test", "survey_key": "key"}])
        mock_service.get_all_configurations.return_value = config_df

        _render_configurations_display(mock_service)

        mock_service.get_all_configurations.assert_called_once()
        mock_render_table.assert_called_once()
        # Verify the dataframe passed to render_table
        call_args = mock_render_table.call_args[0][0]
        assert call_args.equals(config_df)
        st.info.assert_not_called()


class TestRenderNavigation:
    """Test _render_navigation function."""

    @patch("datasure.views.config_view.show_demo_next_action")
    @patch("datasure.views.config_view.demo_expander")
    @patch("datasure.views.config_view.ImportDemoInfo")
    @patch("datasure.views.config_view.is_demo_project")
    def test_demo_navigation_with_configs(
        self, mock_is_demo, mock_info, mock_expander, mock_next_action
    ):
        """Test demo navigation when configurations exist."""
        import streamlit as st

        from datasure.views.config_view import _render_navigation

        mock_is_demo.return_value = True
        mock_service = Mock()
        config_df = pl.DataFrame([{"page_name": "Test"}])
        mock_service.get_all_configurations.return_value = config_df
        mock_info.get_info_message.return_value = "Proceed info"

        _render_navigation(mock_service)

        mock_is_demo.assert_called_once()
        st.divider.assert_called_once()
        mock_expander.assert_called_once_with(
            "Proceed to Quality Reports",
            "Proceed info",
            expanded=False,
        )
        mock_next_action.assert_called_once_with(
            4, "st_output_page1", "View Quality Reports"
        )

    @patch("datasure.views.config_view.demo_callout")
    @patch("datasure.views.config_view.is_demo_project")
    def test_demo_navigation_without_configs(self, mock_is_demo, mock_callout):
        """Test demo navigation when no configurations exist shows a warning callout."""
        import streamlit as st

        from datasure.views.config_view import _render_navigation

        mock_is_demo.return_value = True
        mock_service = Mock()
        empty_df = pl.DataFrame()
        mock_service.get_all_configurations.return_value = empty_df

        _render_navigation(mock_service)

        mock_is_demo.assert_called_once()
        st.divider.assert_called_once()
        mock_callout.assert_called_once()
        callout_args = mock_callout.call_args
        assert "View Quality Reports" in callout_args[0][0]
        assert callout_args[0][1] == "warning"

    @patch("datasure.views.config_view.page_navigation")
    @patch("datasure.views.config_view.is_demo_project")
    def test_regular_navigation(self, mock_is_demo, mock_page_nav):
        """Test regular navigation for non-demo projects."""
        import streamlit as st

        from datasure.views.config_view import _render_navigation

        mock_is_demo.return_value = False
        mock_service = Mock()
        mock_service.get_all_configurations.return_value = pl.DataFrame()
        st.session_state.st_prep_data_page = "prep_page"
        st.session_state.st_output_pages = ["output_page"]

        _render_navigation(mock_service)

        mock_is_demo.assert_called_once()
        mock_page_nav.assert_called_once()
        call_args = mock_page_nav.call_args
        assert call_args[1]["prev"]["page_name"] == "prep_page"
        assert call_args[1]["prev"]["label"] == "← Back: Prepare Data"
        assert call_args[1]["next"]["page_name"] == "output_page"
        assert call_args[1]["next"]["label"] == "Next: Output Page →"

    @patch("datasure.views.config_view.page_navigation")
    @patch("datasure.views.config_view.is_demo_project")
    def test_regular_navigation_no_output_pages(self, mock_is_demo, mock_page_nav):
        """Test regular navigation when no output pages exist."""
        import streamlit as st

        from datasure.views.config_view import _render_navigation

        mock_is_demo.return_value = False
        mock_service = Mock()
        mock_service.get_all_configurations.return_value = pl.DataFrame()
        st.session_state.st_prep_data_page = "prep_page"
        st.session_state.st_output_pages = []

        _render_navigation(mock_service)

        mock_is_demo.assert_called_once()
        mock_page_nav.assert_called_once()
        call_args = mock_page_nav.call_args
        assert call_args[1]["prev"]["page_name"] == "prep_page"
        assert call_args[1]["prev"]["label"] == "← Back: Prepare Data"
        assert call_args[1]["next"] is None


class TestMain:
    """Test main function."""

    @patch("datasure.views.config_view._render_summary_report")
    @patch("datasure.views.config_view._render_navigation")
    @patch("datasure.views.config_view._render_configurations_display")
    @patch("datasure.views.config_view._render_configuration_actions")
    @patch("datasure.views.config_view.ConfigurationService")
    @patch("datasure.views.config_view.duckdb_get_aliases")
    @patch("datasure.views.config_view._render_header")
    @patch("datasure.views.config_view._get_project_id")
    def test_main_orchestration(
        self,
        mock_get_id,
        mock_header,
        mock_get_aliases,
        mock_service_class,
        mock_config_actions,
        mock_config_display,
        mock_navigation,
        mock_summary_report,
    ):
        """Test that main function orchestrates all components correctly."""
        from datasure.views.config_view import main

        # Setup mocks
        mock_get_id.return_value = "test_project"
        mock_get_aliases.return_value = ["alias1", "alias2"]
        mock_service = Mock()
        mock_service_class.return_value = mock_service

        # Call main
        main()

        # Verify correct call sequence
        mock_get_id.assert_called_once()
        mock_get_aliases.assert_called_once_with(project_id="test_project")
        mock_service_class.assert_called_once_with("test_project")
        mock_header.assert_called_once()
        mock_config_actions.assert_called_once_with(
            "test_project", ["alias1", "alias2"]
        )
        mock_config_display.assert_called_once_with(mock_service)
        mock_summary_report.assert_called_once_with("test_project", mock_service)
        mock_navigation.assert_called_once_with(mock_service)

    @patch("datasure.views.config_view._render_summary_report")
    @patch("datasure.views.config_view._render_navigation")
    @patch("datasure.views.config_view._render_configurations_display")
    @patch("datasure.views.config_view._render_configuration_actions")
    @patch("datasure.views.config_view.ConfigurationService")
    @patch("datasure.views.config_view.duckdb_get_aliases")
    @patch("datasure.views.config_view._render_header")
    @patch("datasure.views.config_view._get_project_id")
    def test_main_with_empty_aliases(
        self,
        mock_get_id,
        mock_header,
        mock_get_aliases,
        mock_service_class,
        mock_config_actions,
        mock_config_display,
        mock_navigation,
        mock_summary_report,
    ):
        """Test main function with empty alias list."""
        from datasure.views.config_view import main

        mock_get_id.return_value = "test_project"
        mock_get_aliases.return_value = []
        mock_service = Mock()
        mock_service_class.return_value = mock_service

        main()

        mock_config_actions.assert_called_once_with("test_project", [])

    @patch("datasure.views.config_view._render_header")
    @patch("datasure.views.config_view._get_project_id")
    def test_main_stops_when_no_project_id(self, mock_get_id, mock_header):
        """Test that main stops when no project ID is available."""
        from datasure.views.config_view import main

        # Make _get_project_id raise exception (simulating st.stop())
        mock_get_id.side_effect = StopIteration

        with pytest.raises(StopIteration):
            main()

        # Verify that subsequent functions are not called
        mock_header.assert_not_called()


class TestModuleLevelExecution:
    """Test module-level code execution."""

    def test_module_level_functions_exist(self):
        """Test that module-level functions exist and are callable."""
        from datasure.views import config_view

        assert hasattr(config_view, "add_demo_navigation")
        assert hasattr(config_view, "demo_sidebar_help")
        assert hasattr(config_view, "main")

    def test_pytest_module_check(self):
        """Test that pytest check prevents module-level execution."""
        # Verify pytest is in sys.modules during tests
        assert "pytest" in sys.modules


class TestIntegrationScenarios:
    """Integration tests for common scenarios."""

    @patch("datasure.views.config_view._render_summary_report")
    @patch("datasure.views.config_view._render_navigation")
    @patch("datasure.views.config_view.render_configuration_table")
    @patch("datasure.views.config_view.remove_check_configuration_form")
    @patch("datasure.views.config_view.add_check_configuration_form")
    @patch("datasure.views.config_view.demo_expander")
    @patch("datasure.views.config_view.is_demo_project")
    @patch("datasure.views.config_view.ConfigurationService")
    @patch("datasure.views.config_view.duckdb_get_aliases")
    @patch("datasure.views.config_view._get_project_id")
    def test_full_flow_with_existing_configs(
        self,
        mock_get_id,
        mock_get_aliases,
        mock_service_class,
        mock_is_demo,
        mock_expander,
        mock_add_form,
        mock_remove_form,
        mock_render_table,
        mock_navigation,
        mock_summary_report,
    ):
        """Test complete flow with existing configurations."""
        import streamlit as st

        from datasure.views.config_view import main

        # Setup
        mock_get_id.return_value = "project_123"
        mock_get_aliases.return_value = ["survey_1", "survey_2"]
        mock_is_demo.return_value = False

        mock_service = Mock()
        config_df = pl.DataFrame(
            [
                {"page_name": "Page 1", "survey_key": "key1"},
                {"page_name": "Page 2", "survey_key": "key2"},
            ]
        )
        mock_service.get_all_configurations.return_value = config_df
        mock_service_class.return_value = mock_service

        st.columns.return_value = [MagicMock(), MagicMock(), MagicMock()]

        # Execute
        main()

        # Verify
        assert mock_render_table.called
        # Should not show info message for empty configs
        info_calls = [
            call for call in st.info.call_args_list if call[0][0].startswith("No check")
        ]
        assert len(info_calls) == 0
        assert mock_get_aliases.called
        assert mock_service_class.called

    @patch("datasure.views.config_view._render_summary_report")
    @patch("datasure.views.config_view._render_navigation")
    @patch("datasure.views.config_view.remove_check_configuration_form")
    @patch("datasure.views.config_view.add_check_configuration_form")
    @patch("datasure.views.config_view.ConfigurationService")
    @patch("datasure.views.config_view.duckdb_get_aliases")
    @patch("datasure.views.config_view._get_project_id")
    def test_full_flow_with_empty_configs(
        self,
        mock_get_id,
        mock_get_aliases,
        mock_service_class,
        mock_add_form,
        mock_remove_form,
        mock_navigation,
        mock_summary_report,
    ):
        """Test complete flow with no existing configurations."""
        import streamlit as st

        from datasure.views.config_view import main

        mock_get_id.return_value = "project_123"
        mock_get_aliases.return_value = ["survey_1"]

        mock_service = Mock()
        empty_df = pl.DataFrame()
        mock_service.get_all_configurations.return_value = empty_df
        mock_service_class.return_value = mock_service

        st.columns.return_value = [MagicMock(), MagicMock(), MagicMock()]

        main()

        # Verify info message shown for empty configs
        st.info.assert_called()
        call_args = st.info.call_args[0][0]
        assert "No check configurations found" in call_args


class TestEdgeCases:
    """Test edge cases and error handling."""

    def test_get_project_id_with_whitespace_only(self):
        """Test _get_project_id with whitespace-only string."""
        import streamlit as st

        from datasure.views.config_view import _get_project_id

        st.session_state.st_project_id = "   "

        # Whitespace-only string should be truthy but might need trimming
        # The actual behavior depends on how the code treats this
        result = _get_project_id()

        assert result == "   "

    @patch("datasure.views.config_view._render_summary_report")
    @patch("datasure.views.config_view._render_navigation")
    @patch("datasure.views.config_view._render_configurations_display")
    @patch("datasure.views.config_view._render_configuration_actions")
    @patch("datasure.views.config_view._render_header")
    @patch("datasure.views.config_view.ConfigurationService")
    @patch("datasure.views.config_view.duckdb_get_aliases")
    @patch("datasure.views.config_view._get_project_id")
    def test_main_with_special_characters_in_project_id(
        self,
        mock_get_id,
        mock_get_aliases,
        mock_service_class,
        mock_header,
        mock_config_actions,
        mock_config_display,
        mock_navigation,
        mock_summary_report,
    ):
        """Test main with special characters in project ID."""
        from datasure.views.config_view import main

        mock_get_id.return_value = "project-with-special_chars@123"
        mock_get_aliases.return_value = []
        mock_service = Mock()
        mock_service_class.return_value = mock_service

        main()

        mock_service_class.assert_called_once_with("project-with-special_chars@123")


class TestSummaryReportSection:
    """The Summary Report section opens a dialog that sets up Project Overview."""

    @pytest.fixture
    def report_file(self, tmp_path):
        path = tmp_path / "settings" / "summary_report_settings.json"
        with patch("datasure.views.config_view.summary_report_path", return_value=path):
            yield path

    @pytest.fixture(autouse=True)
    def _st(self, monkeypatch):
        import streamlit as st

        self.monkeypatch = monkeypatch
        self.st = st

    @staticmethod
    def _service(*page_names):
        service = Mock()
        service.get_page_names.return_value = list(page_names)
        return service

    def _fill(
        self,
        page_names,
        toggles,
        title="",
        description="",
        clicked=None,
        *,
        choices=(),
        picked=(),
        threshold=5,
    ):
        """Draw the dialog filled in; ``clicked`` is "Save", "Cancel" or None.

        ``choices`` are the columns each included page offers to break down
        by, and ``picked`` what each picker returns, in turn.

        Returns st.rerun, which saving and cancelling call to close it.
        """
        from datasure.views.config_view import _summary_report_dialog_body

        save, cancel = Mock(), Mock()
        save.button.return_value = clicked == "Save"
        cancel.button.return_value = clicked == "Cancel"
        widgets = {
            "toggle": Mock(side_effect=toggles),
            "text_input": Mock(return_value=title),
            "text_area": Mock(return_value=description),
            "multiselect": Mock(side_effect=list(picked) or None, return_value=[]),
            "number_input": Mock(return_value=threshold),
            "warning": Mock(),
            "columns": Mock(return_value=[save, cancel]),
            "rerun": Mock(),
        }
        for name, widget in widgets.items():
            self.monkeypatch.setattr(self.st, name, widget)
        self.monkeypatch.setattr(
            "datasure.views.config_view.breakdown_choices",
            Mock(return_value=tuple(choices)),
        )
        _summary_report_dialog_body("project_1", list(page_names))
        return widgets["rerun"]

    def test_saving_sets_the_toggle_title_description_and_includes(self, report_file):
        from datasure.overview.settings import load_summary_report

        rerun = self._fill(
            ["Household HFC", "Individual HFC"],
            [True, False, True],
            title="Endline 2026",
            description="Three districts.",
            clicked="Save",
        )

        saved = load_summary_report(report_file)
        assert saved.enabled
        assert (saved.title, saved.description) == ("Endline 2026", "Three districts.")
        assert saved.included_pages == ["individual_hfc"]
        rerun.assert_called_once()

    def test_editing_starts_from_the_saved_settings(self, report_file):
        from datasure.overview.settings import (
            SummaryReportSettings,
            save_summary_report,
        )

        save_summary_report(
            report_file,
            SummaryReportSettings(
                enabled=True, title="Endline", included_pages=["endline"]
            ),
        )

        self._fill(["Household HFC", "Endline"], [True, False, True])

        toggles = [c.kwargs["value"] for c in self.st.toggle.call_args_list]
        assert toggles == [True, False, True]
        assert self.st.text_input.call_args.kwargs["value"] == "Endline"

    def test_an_edit_saves_over_the_previous_settings(self, report_file):
        from datasure.overview.settings import (
            SummaryReportSettings,
            load_summary_report,
            save_summary_report,
        )

        save_summary_report(
            report_file,
            SummaryReportSettings(
                enabled=True, title="Old", included_pages=["household_hfc"]
            ),
        )

        self._fill(
            ["Household HFC", "Endline"], [True, False, True], "New", clicked="Save"
        )

        saved = load_summary_report(report_file)
        assert saved.title == "New"
        assert saved.included_pages == ["endline"]

    def test_includes_are_keyed_by_page_id_so_a_removed_page_moves_nothing(
        self, report_file
    ):
        from datasure.overview.settings import (
            SummaryReportSettings,
            load_summary_report,
            save_summary_report,
        )

        # Midline (between the two) was included and has been removed.
        save_summary_report(
            report_file,
            SummaryReportSettings(enabled=True, included_pages=["midline"]),
        )

        self._fill(["Household HFC", "Endline"], [True, False, False], clicked="Save")

        saved = load_summary_report(report_file)
        assert saved.included_pages == ["midline"]
        assert not saved.shows_overview(["household_hfc", "endline"])

    def test_saving_sets_each_included_pages_breakdowns_and_the_threshold(
        self, report_file
    ):
        from datasure.overview.breakdowns import ColumnChoice
        from datasure.overview.settings import load_summary_report

        self._fill(
            ["Household HFC", "Individual HFC"],
            [True, True, True],
            clicked="Save",
            choices=[ColumnChoice("district", 3), ColumnChoice("arm", 2)],
            picked=[["district", "arm"], ["arm"]],
            threshold=10,
        )

        saved = load_summary_report(report_file)
        assert saved.breakdowns == {
            "household_hfc": ["district", "arm"],
            "individual_hfc": ["arm"],
        }
        assert saved.suppression_threshold == 10

    def test_the_picker_offers_the_pages_choices_up_to_three(self, report_file):
        from datasure.overview.breakdowns import ColumnChoice
        from datasure.overview.settings import (
            SummaryReportSettings,
            save_summary_report,
        )

        save_summary_report(
            report_file,
            SummaryReportSettings(
                included_pages=["household_hfc"],
                breakdowns={"household_hfc": ["district", "gone"]},
            ),
        )

        self._fill(
            ["Household HFC"],
            [False, True],
            choices=[ColumnChoice("district", 3), ColumnChoice("arm", 2)],
        )

        picker = self.st.multiselect.call_args.kwargs
        assert picker["options"] == ["district", "arm", "gone"]
        assert picker["default"] == ["district", "gone"]
        assert picker["max_selections"] == 3

    def test_a_saved_column_the_data_withholds_stays_chosen_and_is_explained(
        self, report_file
    ):
        # With few submissions a real categorical column can look like free
        # text; dropping it on the next save would lose the user's choice.
        from datasure.overview.breakdowns import ColumnChoice
        from datasure.overview.settings import (
            SummaryReportSettings,
            load_summary_report,
            save_summary_report,
        )

        save_summary_report(
            report_file,
            SummaryReportSettings(
                included_pages=["household_hfc"],
                breakdowns={"household_hfc": ["district", "arm"]},
            ),
        )
        self.monkeypatch.setattr(self.st, "caption", Mock())

        self._fill(
            ["Household HFC"],
            [False, True],
            clicked="Save",
            choices=[ColumnChoice("arm", 2)],
            picked=[["district", "arm"]],
        )

        picker = self.st.multiselect.call_args.kwargs
        assert picker["format_func"]("district") == "district (not shown now)"
        assert picker["format_func"]("arm") == "arm"
        assert "district" in self.st.caption.call_args.args[0]
        saved = load_summary_report(report_file)
        assert saved.breakdowns == {"household_hfc": ["district", "arm"]}

    def test_a_page_left_out_has_no_picker(self, report_file):
        self._fill(["Household HFC"], [True, False])

        self.st.multiselect.assert_not_called()

    @pytest.mark.parametrize("clicked", [None, "Cancel"])
    def test_nothing_is_saved_without_save(self, report_file, clicked):
        rerun = self._fill(["Household HFC"], [True, True], clicked=clicked)

        assert not report_file.exists()
        assert rerun.called == (clicked == "Cancel")

    def _section(self, *page_names):
        from datasure.views.config_view import _render_summary_report

        for name in ("button", "markdown"):
            self.monkeypatch.setattr(self.st, name, Mock())
        _render_summary_report("project_1", self._service(*page_names))

    def test_the_section_offers_set_up_before_anything_is_saved(self, report_file):
        from datasure.views.config_view import summary_report_dialog

        self._section("Household HFC")

        button = self.st.button.call_args
        assert "Set Up Project Overview" in button.args[0]
        assert button.kwargs["on_click"] is summary_report_dialog
        assert button.kwargs["args"] == ("project_1", ["Household HFC"])
        assert "**Off**" in self.st.markdown.call_args[0][0]

    def test_the_section_offers_edit_and_the_status_once_saved(self, report_file):
        from datasure.overview.settings import (
            SummaryReportSettings,
            save_summary_report,
        )

        save_summary_report(
            report_file,
            SummaryReportSettings(enabled=True, included_pages=["endline"]),
        )

        self._section("Household HFC", "Endline")

        assert "Edit Project Overview" in self.st.button.call_args.args[0]
        status = self.st.markdown.call_args[0][0]
        assert "**On**" in status
        assert "1 of 2 pages included: Endline" in status

    def test_the_status_says_when_it_is_on_but_hidden(self, report_file):
        from datasure.overview.settings import (
            SummaryReportSettings,
            save_summary_report,
        )

        save_summary_report(report_file, SummaryReportSettings(enabled=True))

        self._section("Household HFC")

        assert "On, but hidden" in self.st.markdown.call_args[0][0]

    def test_without_pages_it_says_to_add_one(self, report_file):
        self._section()

        assert "Add a check configuration" in self.st.info.call_args[0][0]
        self.st.button.assert_not_called()
