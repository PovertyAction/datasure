"""Tests for replication_view.py."""

import importlib
import sys
from contextlib import ExitStack, suppress
from pathlib import Path
from unittest.mock import MagicMock, patch

import polars as pl
import pytest

from datasure.utils.scto_api import SurveyCTOAPIError

# ---------------------------------------------------------------------------
# Module-level mock setup — must happen before replication_view is imported
# so that module-level Streamlit calls don't fail during test collection.
# ---------------------------------------------------------------------------

_st = sys.modules["streamlit"]
_orig_stop = _st.stop
_orig_columns = _st.columns

_st.stop = MagicMock()
_st.session_state["st_project_id"] = "test_project"


# columns must return the correct number of items to support unpacking (e.g.
# `page_name_col, _ = st.columns(2)`). Use side_effect so call-count matches arg.
def _columns_factory(n, *_a, **_kw):
    return [MagicMock() for _ in range(n if isinstance(n, int) else len(n))]


_st.columns = MagicMock(side_effect=_columns_factory)

_import_configs_df = pl.DataFrame(
    {
        "page_name": ["Household HFCs"],
        "survey_data_name": ["hh_survey"],
        "backcheck_data_name": [""],
        "survey_key": ["SubmissionDate"],
        "survey_id": ["hh_form"],
        "survey_date": ["date"],
        "enumerator": ["enum_col"],
    }
)

with (
    patch("datasure.utils.config_utils.ConfigurationService") as _mock_cs_cls,
    patch("datasure.utils.navigations_utils.demo_sidebar_help"),
    patch("datasure.utils.navigations_utils.add_demo_navigation"),
    patch("datasure.utils.navigations_utils.demo_callout"),
):
    _mock_cs_cls.return_value.get_all_configurations.return_value = _import_configs_df
    from datasure.views.replication_view import (
        _fetch_scto_assets,
        _get_import_log_row,
        _has_dictionary_mode,
        _on_progress,
        _package_tree,
        _questionnaire_status,
        _render_config_details,
        _render_package_preview,
        _render_stata_names,
        _resolve_page_config,
        _zip_filename,
    )

# Module reference for reload-based tests — safe to import now that the module
# is already cached in sys.modules from the import block above.
import datasure.views.replication_view as _rv_mod  # noqa: E402

# Restore mutated mock attributes so they don't leak into other test files.
_st.session_state["st_project_id"] = None
_st.stop = _orig_stop
_st.columns = _orig_columns


# ---------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------


def _make_configs_df(**overrides) -> pl.DataFrame:
    data = {
        "page_name": ["My Page"],
        "survey_data_name": ["my_survey"],
        "backcheck_data_name": [""],
        "survey_key": ["key_col"],
        "survey_id": ["form_id"],
        "survey_date": ["date_col"],
        "enumerator": ["enum"],
    }
    data.update(overrides)
    return pl.DataFrame(data)


@pytest.fixture(autouse=True)
def _reset_mocks():
    """Reset frequently-used mock call counts before and after each test."""
    for attr in ("write", "expander", "code", "dataframe", "info", "warning", "error"):
        getattr(_st, attr).reset_mock()
    yield
    for attr in ("write", "expander", "code", "dataframe", "info", "warning", "error"):
        getattr(_st, attr).reset_mock()


# ---------------------------------------------------------------------------
# _zip_filename
# ---------------------------------------------------------------------------


class TestZipFilename:
    def test_spaces_replaced_with_underscores(self):
        assert (
            _zip_filename("My Project", "My Page")
            == "replication_my_project_my_page.zip"
        )

    def test_already_lowercase_no_spaces(self):
        assert _zip_filename("project", "page") == "replication_project_page.zip"

    def test_deidentified_package_says_so(self):
        assert (
            _zip_filename("project", "page", include_pii=False)
            == "replication_project_page_deidentified.zip"
        )

    def test_mixed_case_multiword(self):
        result = _zip_filename("ORS Zinc Trial", "Household HFCs")
        assert result == "replication_ors_zinc_trial_household_hfcs.zip"


# ---------------------------------------------------------------------------
# _package_tree
# ---------------------------------------------------------------------------


class TestPackageTree:
    def test_is_scto_includes_questionnaire_line(self):
        tree = _package_tree("proj", "page", is_scto=True)
        assert "page_questionnaire.xlsx" in tree

    def test_not_scto_uses_generic_surveys_line(self):
        tree = _package_tree("proj", "page", is_scto=False)
        assert "1_surveys/" in tree
        assert "questionnaire.xlsx" not in tree

    def test_tree_starts_with_replication_prefix(self):
        tree = _package_tree("my_proj", "my_page", is_scto=False)
        assert tree.startswith("replication_my_proj_my_page/")

    def test_tree_contains_expected_directories(self):
        tree = _package_tree("p", "s", is_scto=False)
        for d in ["1_docs/", "2_scripts/", "3_data/", "4_output/"]:
            assert d in tree

    def test_tree_contains_stata_scripts(self):
        tree = _package_tree("p", "s", is_scto=False)
        for script in ["0_main.do", "1_install_packages.do", "2_import_data.do"]:
            assert script in tree

    def test_raw_data_file_uses_safe_page_name(self):
        tree = _package_tree("proj", "hh_survey", is_scto=False)
        assert "hh_survey_raw.csv" in tree

    def test_tree_contains_codebook_without_data_dict_by_default(self):
        tree = _package_tree("p", "s", is_scto=False)
        assert "codebook.csv" in tree
        assert "data-dict" not in tree

    def test_tree_lists_data_dict_when_included(self):
        tree = _package_tree("p", "s", is_scto=False, include_data_dict=True)
        assert "│   │   ├── data-dict.yaml\n" in tree

    def test_tree_names_the_dictionary_workbook_when_there_is_one(self):
        tree = _package_tree("p", "hh", is_scto=True, has_dictionary=True)
        assert "│   │   ├── hh_dictionary.xlsx" in tree
        assert "├── codebook.csv" not in tree

    def test_tree_contains_parquet_files(self):
        tree = _package_tree("proj", "hh_survey", is_scto=False)
        assert "hh_survey_raw.parquet" in tree
        assert "hh_survey_prepped.parquet" in tree
        assert "hh_survey_corrected.parquet" in tree

    def test_tree_contains_python_scripts(self):
        tree = _package_tree("p", "s", is_scto=False)
        for script in [
            "0_main.py",
            "3_prepare_data.do / .py",
            "4_corrections.do / .py",
        ]:
            assert script in tree

    def test_import_script_is_stata_only(self):
        tree = _package_tree("p", "s", is_scto=False)
        assert "2_import_data.do" in tree
        assert "2_import_data.do / .py" not in tree


class TestHasDictionaryMode:
    def test_no_import_row(self):
        assert _has_dictionary_mode(None) is False

    def test_surveycto_defaults_to_a_dictionary(self):
        assert _has_dictionary_mode({"source": "SurveyCTO"}) is True

    def test_csv_upload_defaults_to_no_dictionary(self):
        row = {"source": "local", "filename": "hh.csv"}
        assert _has_dictionary_mode(row) is False

    def test_csv_upload_with_a_template_has_a_dictionary(self):
        row = {"source": "local", "filename": "hh.csv", "dictionary": "template"}
        assert _has_dictionary_mode(row) is True


# ---------------------------------------------------------------------------
# _resolve_page_config
# ---------------------------------------------------------------------------


class TestResolvePageConfig:
    def test_empty_configs_returns_none(self):
        configs = pl.DataFrame(
            {"page_name": [], "survey_data_name": [], "survey_key": []}
        )
        assert _resolve_page_config(configs, "Any Page") is None

    def test_page_not_found_returns_none(self):
        configs = _make_configs_df()
        assert _resolve_page_config(configs, "Nonexistent Page") is None

    def test_page_found_returns_alias_and_key(self):
        configs = _make_configs_df()
        result = _resolve_page_config(configs, "My Page")
        assert result == ("my_survey", "key_col")

    def test_page_found_with_null_values_returns_empty_strings(self):
        configs = pl.DataFrame(
            {
                "page_name": ["Empty Page"],
                "survey_data_name": pl.Series([None], dtype=pl.Utf8),
                "survey_key": pl.Series([None], dtype=pl.Utf8),
            }
        )
        result = _resolve_page_config(configs, "Empty Page")
        assert result == ("", "")


# ---------------------------------------------------------------------------
# _get_import_log_row
# ---------------------------------------------------------------------------


class TestGetImportLogRow:
    def test_exception_returns_none(self):
        with patch(
            "datasure.views.replication_view.duckdb_get_table",
            side_effect=Exception("DB error"),
        ):
            result = _get_import_log_row("proj", "alias")
        assert result is None

    def test_empty_filter_returns_none(self):
        mock_df = MagicMock()
        mock_df.filter.return_value.is_empty.return_value = True
        with patch(
            "datasure.views.replication_view.duckdb_get_table", return_value=mock_df
        ):
            result = _get_import_log_row("proj", "alias")
        assert result is None

    def test_row_found_returns_dict(self):
        expected = {"alias": "hh_survey", "source": "SurveyCTO"}
        mock_df = MagicMock()
        mock_df.filter.return_value.is_empty.return_value = False
        mock_df.filter.return_value.row.return_value = expected
        with patch(
            "datasure.views.replication_view.duckdb_get_table", return_value=mock_df
        ):
            result = _get_import_log_row("proj", "hh_survey")
        assert result == expected


# ---------------------------------------------------------------------------
# _fetch_scto_assets
# ---------------------------------------------------------------------------


class TestFetchSctoAssets:
    def _row(self, **overrides):
        defaults = {
            "source": "SurveyCTO",
            "server": "myserver",
            "username": "user@test.com",
            "form_id": "hh_form",
        }
        defaults.update(overrides)
        return defaults

    def _good_cred(self):
        pw_key = "pass" + "word"
        return {
            "success": True,
            "credentials": {pw_key: "test-cred", "username": "user"},
        }

    def test_no_import_log_row_returns_empty(self):
        with patch(
            "datasure.views.replication_view._get_import_log_row", return_value=None
        ):
            result = _fetch_scto_assets("proj", "alias")
        assert result == (None, None, "", "")

    def test_non_scto_source_returns_empty(self):
        row = self._row(source="CSV")
        with patch(
            "datasure.views.replication_view._get_import_log_row", return_value=row
        ):
            result = _fetch_scto_assets("proj", "alias")
        assert result == (None, None, "", "")

    def test_missing_server_returns_error(self):
        row = self._row(server="")
        with patch(
            "datasure.views.replication_view._get_import_log_row", return_value=row
        ):
            xlsx, _, _fid, error = _fetch_scto_assets("proj", "alias")
        assert xlsx is None
        assert "missing" in error.lower()

    def test_missing_form_id_returns_error(self):
        row = self._row(form_id="")
        with patch(
            "datasure.views.replication_view._get_import_log_row", return_value=row
        ):
            xlsx, _, _fid, error = _fetch_scto_assets("proj", "alias")
        assert xlsx is None
        assert error

    def test_credential_failure_returns_error(self):
        row = self._row()
        with (
            patch(
                "datasure.views.replication_view._get_import_log_row", return_value=row
            ),
            patch(
                "datasure.views.replication_view.retrieve_scto_credentials",
                return_value={"success": False, "error": "keyring unavailable"},
            ),
        ):
            xlsx, _fd, _fid, error = _fetch_scto_assets("proj", "alias")
        assert xlsx is None
        assert "keyring unavailable" in error

    def test_missing_password_returns_error(self):
        row = self._row()
        with (
            patch(
                "datasure.views.replication_view._get_import_log_row", return_value=row
            ),
            patch(
                "datasure.views.replication_view.retrieve_scto_credentials",
                return_value={"success": True, "credentials": {"password": ""}},
            ),
        ):
            xlsx, _fd, _fid, error = _fetch_scto_assets("proj", "alias")
        assert xlsx is None
        assert "Password not found" in error

    def test_scto_api_error_returns_error(self):
        row = self._row()
        mock_client = MagicMock()
        mock_client.download_form_xlsx.side_effect = SurveyCTOAPIError("timeout")
        with (
            patch(
                "datasure.views.replication_view._get_import_log_row", return_value=row
            ),
            patch(
                "datasure.views.replication_view.retrieve_scto_credentials",
                return_value=self._good_cred(),
            ),
            patch("datasure.views.replication_view.SurveyCTOAPIConfig"),
            patch(
                "datasure.views.replication_view.SurveyCTOAPIClient",
                return_value=mock_client,
            ),
        ):
            xlsx, _fd, _fid, error = _fetch_scto_assets("proj", "alias")
        assert xlsx is None
        assert "timeout" in error

    def test_unexpected_exception_returns_error(self):
        row = self._row()
        mock_client = MagicMock()
        mock_client.download_form_xlsx.side_effect = RuntimeError("unexpected")
        with (
            patch(
                "datasure.views.replication_view._get_import_log_row", return_value=row
            ),
            patch(
                "datasure.views.replication_view.retrieve_scto_credentials",
                return_value=self._good_cred(),
            ),
            patch("datasure.views.replication_view.SurveyCTOAPIConfig"),
            patch(
                "datasure.views.replication_view.SurveyCTOAPIClient",
                return_value=mock_client,
            ),
        ):
            xlsx, _fd, _fid, error = _fetch_scto_assets("proj", "alias")
        assert xlsx is None
        assert "unexpected" in error.lower()

    def test_success_returns_all_assets(self):
        row = self._row()
        mock_client = MagicMock()
        mock_xlsx = b"xlsx_bytes"
        mock_form_def = {"fields": []}
        mock_client.download_form_xlsx.return_value = (mock_xlsx, mock_form_def)
        with (
            patch(
                "datasure.views.replication_view._get_import_log_row", return_value=row
            ),
            patch(
                "datasure.views.replication_view.retrieve_scto_credentials",
                return_value=self._good_cred(),
            ),
            patch("datasure.views.replication_view.SurveyCTOAPIConfig"),
            patch(
                "datasure.views.replication_view.SurveyCTOAPIClient",
                return_value=mock_client,
            ),
        ):
            xlsx, form_def, form_id, error = _fetch_scto_assets("proj", "alias")
        assert xlsx == mock_xlsx
        assert form_def == mock_form_def
        assert form_id == "hh_form"
        assert error == ""


# ---------------------------------------------------------------------------
# _on_progress
# ---------------------------------------------------------------------------


class TestQuestionnaireStatus:
    def test_downloaded(self):
        """A questionnaire from the design is reported as downloaded."""
        assert _questionnaire_status({"title": "Farm"}) == "Questionnaire downloaded"

    def test_rebuilt_from_the_form_xml(self):
        """A rebuilt questionnaire says so, and why."""
        status = _questionnaire_status({"rebuilt_from_xml": True})
        assert status.startswith("Questionnaire rebuilt from the compiled form")
        assert "not optimized" in status


class TestOnProgress:
    def test_calls_st_write_with_checkmark_prefix(self):
        _on_progress("Processing data")
        _st.write.assert_called_once()
        arg = _st.write.call_args[0][0]
        assert "Processing data" in arg
        assert ":material/check_circle:" in arg


# ---------------------------------------------------------------------------
# _render_config_details
# ---------------------------------------------------------------------------


class TestRenderConfigDetails:
    def test_calls_expander_and_dataframe(self):
        configs = _make_configs_df()
        _render_config_details(configs)
        _st.expander.assert_called_once()
        _st.dataframe.assert_called_once()

    def test_expander_label_mentions_details(self):
        configs = _make_configs_df()
        _render_config_details(configs)
        label = _st.expander.call_args[0][0]
        assert "details" in label.lower() or "page" in label.lower()

    def test_dataframe_receives_selected_columns(self):
        configs = _make_configs_df()
        _render_config_details(configs)
        passed_df = _st.dataframe.call_args[0][0]
        assert isinstance(passed_df, pl.DataFrame)
        assert "survey_data_name" in passed_df.columns


# ---------------------------------------------------------------------------
# _render_package_preview
# ---------------------------------------------------------------------------


class TestRenderPackagePreview:
    def test_calls_expander_and_code(self):
        _render_package_preview("project", "page", is_scto=False)
        _st.expander.assert_called_once()
        _st.code.assert_called_once()

    def test_code_block_contains_project_and_page(self):
        _render_package_preview("myproj", "mypage", is_scto=True)
        code_arg = _st.code.call_args[0][0]
        assert "myproj" in code_arg
        assert "mypage" in code_arg

    def test_is_scto_true_includes_questionnaire(self):
        _render_package_preview("proj", "page", is_scto=True)
        code_arg = _st.code.call_args[0][0]
        assert "questionnaire.xlsx" in code_arg

    def test_is_scto_false_omits_questionnaire(self):
        _render_package_preview("proj", "page", is_scto=False)
        code_arg = _st.code.call_args[0][0]
        assert "questionnaire.xlsx" not in code_arg


# ---------------------------------------------------------------------------
# Module-level page code branches (covered via importlib.reload)
# ---------------------------------------------------------------------------


def _base_reload_patches(configs=None, extra_patches=()):
    """Return an ExitStack with all patches needed to reload replication_view."""
    if configs is None:
        configs = _import_configs_df
    mock_cs = MagicMock()
    mock_cs.return_value.get_all_configurations.return_value = configs
    stack = ExitStack()
    stack.enter_context(
        patch("datasure.utils.config_utils.ConfigurationService", mock_cs)
    )
    stack.enter_context(patch("datasure.utils.navigations_utils.demo_sidebar_help"))
    stack.enter_context(patch("datasure.utils.navigations_utils.add_demo_navigation"))
    stack.enter_context(patch("datasure.utils.navigations_utils.demo_callout"))
    stack.enter_context(
        patch(
            "datasure.utils.cache_utils.get_cache_path",
            return_value=Path("/nonexistent"),
        )
    )
    stack.enter_context(
        patch(
            "datasure.utils.duckdb_utils.duckdb_get_table",
            side_effect=Exception("no db"),
        )
    )
    # The de-identification section reads the review and the crosswalk.
    stack.enter_context(patch("datasure.utils.pii_ui.render_readiness"))
    stack.enter_context(
        patch(
            "datasure.processing.pii.study_id_crosswalk",
            return_value=pl.DataFrame(
                schema=dict.fromkeys(["id_group", "original", "study_id"], pl.String)
            ),
        )
    )
    stack.enter_context(
        patch(
            "datasure.replication.package_builder.build_replication_package",
            return_value=b"zip",
        )
    )
    for p in extra_patches:
        stack.enter_context(p)
    return stack


class _ReloadHarness:
    """Run the page's module-level code via importlib.reload."""

    @pytest.fixture(autouse=True)
    def _restore_module(self):
        """After each test, reload to a clean baseline so later tests are unaffected."""
        orig_checkbox = _st.checkbox
        yield
        _st.stop.side_effect = None
        _st.session_state["st_project_id"] = "test_project"
        _st.selectbox = MagicMock(return_value=None)
        _st.button = MagicMock(return_value=False)
        _st.checkbox = orig_checkbox
        orig_cd = _st.cache_data
        orig_cols = _st.columns
        _st.cache_data = lambda ttl=None, **kw: lambda f: f
        _st.columns = MagicMock(side_effect=_columns_factory)
        try:
            with _base_reload_patches():
                importlib.reload(_rv_mod)
        finally:
            _st.cache_data = orig_cd
            _st.columns = orig_cols
            _st.session_state["st_project_id"] = None

    def _reload(
        self,
        project_id="test_project",
        configs=None,
        selectbox_val=None,
        button_val=False,
        stop_raises=False,
        checkbox_val=False,
        extra_patches=(),
    ):
        _st.session_state["st_project_id"] = project_id
        _st.selectbox = MagicMock(return_value=selectbox_val)
        _st.button = MagicMock(return_value=button_val)
        # A callable answers each checkbox by its label.
        _st.checkbox = (
            MagicMock(side_effect=checkbox_val)
            if callable(checkbox_val)
            else MagicMock(return_value=checkbox_val)
        )
        if stop_raises:
            _st.stop.side_effect = StopIteration
        orig_cd = _st.cache_data
        orig_cols = _st.columns
        _st.cache_data = lambda ttl=None, **kw: lambda f: f
        _st.columns = MagicMock(side_effect=_columns_factory)
        try:
            with (
                _base_reload_patches(configs=configs, extra_patches=extra_patches),
                suppress(StopIteration),
            ):
                importlib.reload(_rv_mod)
        finally:
            _st.cache_data = orig_cd
            _st.columns = orig_cols
            _st.stop.side_effect = None


class TestModuleLevelCodeCoverage(_ReloadHarness):
    """Cover module-level page execution branches via importlib.reload."""

    def test_page_selected_covers_selector_config_and_preview(self):
        """Reload with a selected page covers session-state cleanup (324-326),
        config details (329-337), and package preview (419-421).
        """
        self._reload(selectbox_val="Household HFCs", button_val=False)

    def test_build_button_covers_build_and_download_sections(self):
        """Reload with button=True covers build block (353-377) and download
        section (384-406) including the PII confirmation branch.
        """
        self._reload(selectbox_val="Household HFCs", button_val=True)

    @pytest.mark.parametrize("exclude", [False, True])
    def test_exclude_reviewer_names_passed_to_builder(self, exclude):
        """The Exclude reviewer names checkbox is forwarded to the builder."""
        build = MagicMock(return_value=b"zip")
        self._reload(
            selectbox_val="Household HFCs",
            button_val=True,
            checkbox_val=exclude,
            extra_patches=(
                patch(
                    "datasure.replication.package_builder.build_replication_package",
                    build,
                ),
            ),
        )
        build.assert_called_once()
        assert build.call_args.kwargs["exclude_reviewer_names"] is exclude
        labels = [c.args[0] for c in _st.checkbox.call_args_list]
        assert "Exclude reviewer names" in labels

    @pytest.mark.parametrize("include", [False, True])
    def test_include_data_dict_passed_to_builder(self, include):
        """The Include data-dict.yaml checkbox is forwarded to the builder."""
        build = MagicMock(return_value=b"zip")
        self._reload(
            selectbox_val="Household HFCs",
            button_val=True,
            checkbox_val=include,
            extra_patches=(
                patch(
                    "datasure.replication.package_builder.build_replication_package",
                    build,
                ),
            ),
        )
        assert build.call_args.kwargs["include_data_dict"] is include

    def test_include_data_dict_is_off_by_default_with_its_caption(self):
        self._reload(selectbox_val="Household HFCs")
        box = next(
            c
            for c in _st.checkbox.call_args_list
            if c.args[0] == "Include data-dict.yaml"
        )
        assert box.kwargs["value"] is False
        captions = [str(c.args[0]) for c in _st.caption.call_args_list]
        assert any(
            "Adds a machine-readable data dictionary (data-dict.yaml) for the "
            "Python route, built from this dataset's dictionary." in c
            for c in captions
        )

    @pytest.mark.parametrize("include", [False, True])
    def test_zip_preview_follows_include_data_dict(self, include):
        _st.code = MagicMock()
        self._reload(selectbox_val="Household HFCs", checkbox_val=include)
        shown = "".join(str(c.args[0]) for c in _st.code.call_args_list)
        assert "codebook.csv" in shown
        assert ("data-dict.yaml" in shown) is include

    def test_toggling_include_data_dict_clears_built_zip(self):
        """A zip built without the YAML is not offered once the box is ticked."""
        ticked = MagicMock(
            side_effect=lambda label, **_: label == "Include data-dict.yaml"
        )
        self._reload(selectbox_val="Household HFCs", checkbox_val=False)
        _st.session_state["_replication_zip"] = b"old"
        _st.session_state["_replication_filename"] = "old.zip"
        try:
            self._reload(
                selectbox_val="Household HFCs",
                extra_patches=(patch.object(_st, "checkbox", ticked),),
            )
            assert "_replication_zip" not in _st.session_state
        finally:
            _st.session_state.pop("_replication_zip", None)
            _st.session_state.pop("_replication_filename", None)

    def test_toggling_exclude_reviewer_names_clears_built_zip(self):
        """A zip built with the other setting is not offered for download."""
        self._reload(selectbox_val="Household HFCs", checkbox_val=False)
        _st.session_state["_replication_zip"] = b"old"
        _st.session_state["_replication_filename"] = "old.zip"
        try:
            self._reload(selectbox_val="Household HFCs", checkbox_val=True)
            assert "_replication_zip" not in _st.session_state
        finally:
            _st.session_state.pop("_replication_zip", None)
            _st.session_state.pop("_replication_filename", None)

    def test_no_project_id_covers_first_guard(self):
        """Empty project_id covers st.info + st.stop guard (249-250)."""
        self._reload(project_id="", stop_raises=True)

    def test_empty_configs_covers_second_guard(self):
        """Empty configs DataFrame covers the no-configs guard (255-259)."""
        empty = pl.DataFrame(
            {
                "page_name": pl.Series([], dtype=pl.Utf8),
                "survey_data_name": pl.Series([], dtype=pl.Utf8),
                "backcheck_data_name": pl.Series([], dtype=pl.Utf8),
                "survey_key": pl.Series([], dtype=pl.Utf8),
                "survey_id": pl.Series([], dtype=pl.Utf8),
                "survey_date": pl.Series([], dtype=pl.Utf8),
                "enumerator": pl.Series([], dtype=pl.Utf8),
            }
        )
        self._reload(configs=empty, stop_raises=True)


class TestPageSelector(_ReloadHarness):
    """Choosing a page holds across reruns when there is more than one page (#502)."""

    _PAGES = ("Household HFCs", "Agriculture HFCs", "Backcheck HFCs", "Market HFCs")

    def _multi_page_configs(self):
        # Repeat a page, as a page with several configurations does.
        pages = [*self._PAGES, self._PAGES[0]]
        return _make_configs_df(
            page_name=pages,
            survey_data_name=[f"survey_{i}" for i in range(len(pages))],
            backcheck_data_name=[""] * len(pages),
            survey_key=["key"] * len(pages),
            survey_id=["id"] * len(pages),
            survey_date=["date"] * len(pages),
            enumerator=["enum"] * len(pages),
        )

    def _selectbox_call(self):
        return next(c for c in _st.selectbox.call_args_list if c.args[0] == "Page Name")

    def test_options_keep_configured_order_on_every_rerun(self):
        """A keyless widget resets when its options reorder, so they must not."""
        configs = self._multi_page_configs()
        for _ in range(20):
            self._reload(configs=configs)
            assert self._selectbox_call().kwargs["options"] == [None, *self._PAGES]

    def test_selectbox_has_a_key(self):
        """A key keeps the selection even if the options change."""
        self._reload(configs=self._multi_page_configs())
        assert self._selectbox_call().kwargs.get("key")


class TestDemoCompletion(_ReloadHarness):
    """The demo ends here: a de-identified package ends it once built, a
    package with PII once the PII box is ticked.
    """

    def _reload_with_package(self, pii_confirmed):
        """Build the package; return the completion message mock."""
        completion = MagicMock()
        try:
            self._reload(
                selectbox_val="Household HFCs",
                button_val=True,
                checkbox_val=pii_confirmed,
                extra_patches=(
                    patch(
                        "datasure.utils.navigations_utils.show_demo_completion_message",
                        completion,
                    ),
                ),
            )
        finally:
            _st.session_state.pop("_replication_zip", None)
            _st.session_state.pop("_replication_filename", None)
        return completion

    def test_confirmed_package_shows_completion_message(self):
        """Ticking the PII box after building ends the demo."""
        completion = self._reload_with_package(pii_confirmed=True)

        completion.assert_called_once_with()

    def test_deidentified_package_ends_the_demo_without_confirmation(self):
        completion = self._reload_with_package(pii_confirmed=False)

        completion.assert_called_once_with()

    def test_unconfirmed_package_with_pii_does_not_end_the_demo(self):
        """Without the PII confirmation the demo is not over yet."""
        completion = self._reload_with_package(
            pii_confirmed=lambda label, **_: label.startswith("Include personal")
        )

        completion.assert_not_called()


class TestIncludePii(_ReloadHarness):
    """Packages are de-identified unless the user asks for PII."""

    @pytest.mark.parametrize("include", [False, True])
    def test_choice_reaches_the_builder_and_the_filename(self, include):
        build = MagicMock(return_value=b"zip")
        try:
            self._reload(
                selectbox_val="Household HFCs",
                button_val=True,
                checkbox_val=include,
                extra_patches=(
                    patch(
                        "datasure.replication.package_builder.build_replication_package",
                        build,
                    ),
                ),
            )
            filename = _st.session_state["_replication_filename"]
        finally:
            _st.session_state.pop("_replication_zip", None)
            _st.session_state.pop("_replication_filename", None)
        assert build.call_args.kwargs["include_pii"] is include
        assert filename.endswith("_deidentified.zip") is not include


class TestRenderStataNames:
    """The Replication page lists names that change in Stata and saves edits."""

    @pytest.fixture(autouse=True)
    def _restore_data_editor(self):
        orig = _st.data_editor
        yield
        _st.data_editor = orig

    def _render(self, names, saved=None, typed=None):
        save = MagicMock()

        def _editor(df, **_kw):
            if typed:
                df["stata_name"] = [
                    typed.get(n, v)
                    for n, v in zip(df["datasure_name"], df["stata_name"], strict=True)
                ]
            return df

        _st.data_editor = MagicMock(side_effect=_editor)
        with (
            patch.object(_rv_mod, "_get_package_column_names", return_value=names),
            patch.object(_rv_mod, "load_stata_name_edits", return_value=saved or {}),
            patch.object(_rv_mod, "save_stata_name_edits", save),
        ):
            blocked = _render_stata_names("p", "survey")
        return blocked, save

    def test_shows_nothing_when_every_name_works_in_stata(self):
        blocked, save = self._render(["key", "age"])
        assert blocked is False
        _st.data_editor.assert_not_called()
        save.assert_not_called()

    def test_lists_only_the_names_that_change(self):
        blocked, save = self._render(["key", "visit date", "in"])
        shown = _st.data_editor.call_args.args[0]
        assert shown["datasure_name"].tolist() == ["visit date", "in"]
        assert shown["stata_name"].tolist() == ["visit_date", "in_"]
        assert blocked is False
        save.assert_not_called()

    def test_a_valid_edit_is_saved(self):
        blocked, save = self._render(["visit date"], typed={"visit date": "vdate"})
        save.assert_called_once_with("p", "survey", {"visit date": "vdate"})
        assert blocked is False

    def test_an_edit_stata_cant_use_is_shown_blocks_the_build_and_isnt_saved(self):
        blocked, save = self._render(["visit date", "age"], typed={"visit date": "age"})
        assert blocked is True
        _st.error.assert_called_once()
        assert "visit date" in _st.error.call_args.args[0]
        save.assert_not_called()

    def test_a_saved_name_that_no_longer_works_is_reported(self):
        blocked, save = self._render(
            ["visit date", "vdate"], saved={"visit date": "vdate"}
        )
        _st.warning.assert_called_once()
        assert "visit date" in _st.warning.call_args.args[0]
        save.assert_called_once_with("p", "survey", {})
        assert blocked is False

    def test_an_unreadable_dataset_blocks_the_build(self):
        _st.data_editor = MagicMock()
        with patch.object(
            _rv_mod, "_get_package_column_names", side_effect=RuntimeError("db")
        ):
            assert _render_stata_names("p", "survey") is True
        _st.error.assert_called_once()
        _st.data_editor.assert_not_called()

    def test_typing_a_name_another_edit_took_blocks_the_build(self):
        # The saved edit took 2nd_visit's proposal, which moved to _2nd_visit_2;
        # typing the old proposal back is a clash, not a silent no-op.
        blocked, save = self._render(
            ["visit date", "2nd_visit"],
            saved={"visit date": "_2nd_visit"},
            typed={"2nd_visit": "_2nd_visit"},
        )
        assert blocked is True
        assert _st.error.call_count == 2
        save.assert_not_called()

    def test_column_names_are_read_fresh_on_every_render(self):
        # The build reads the names fresh, so the table must not lag behind
        # a Prep step or re-import.
        empty_log = pl.DataFrame()
        with (
            patch.object(
                _rv_mod, "duckdb_get_columns", side_effect=[["a"], ["a", "b c"]]
            ),
            patch.object(_rv_mod, "duckdb_get_table", return_value=empty_log),
        ):
            first = _rv_mod._get_package_column_names("p", "fresh")
            second = _rv_mod._get_package_column_names("p", "fresh")
        assert first == ["a"]
        assert second == ["a", "b c"]


def test_package_tree_lists_pii_decisions_only_with_pii():
    from datasure.views.replication_view import _package_tree

    assert "pii_decisions.csv" in _package_tree("p", "s", False, include_pii=True)
    assert "pii_decisions.csv" not in _package_tree("p", "s", False)


class TestRefusedBuild(_ReloadHarness):
    def test_a_refused_build_withdraws_the_earlier_package(self):
        from datasure.processing.disclosure import DisclosureRiskError

        _st.session_state["_replication_zip"] = b"old"
        _st.session_state["_replication_filename"] = "old.zip"
        try:
            self._reload(
                selectbox_val="Household HFCs",
                button_val=True,
                extra_patches=(
                    patch(
                        "datasure.replication.package_builder.build_replication_package",
                        MagicMock(side_effect=DisclosureRiskError("2 records")),
                    ),
                ),
            )
            assert "_replication_zip" not in _st.session_state
            assert "_replication_filename" not in _st.session_state
        finally:
            _st.session_state.pop("_replication_zip", None)
            _st.session_state.pop("_replication_filename", None)
