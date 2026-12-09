"""AppTest coverage of data dictionaries on the import page.

The Dictionary dialog, the add dialog's Dictionary step, and each row's
dictionary badge and menu item.
"""

import io
from unittest.mock import Mock

import polars as pl
import pytest
from openpyxl import load_workbook
from polars_readstat import write_readstat
from streamlit.testing.v1 import AppTest

from datasure.connectors.local import FileConfig, import_local_file
from datasure.connectors.scto import FormConfig
from datasure.processing import data_dictionary as dd
from datasure.utils import dictionary_ui
from datasure.utils.import_log import (
    dataset_entry,
    save_dictionary_settings,
    save_local_dataset,
    save_surveycto_dataset,
)
from datasure.utils.scto_api import SurveyCTOAPIError
from tests.processing.test_data_dictionary import (
    CHOICES_HEADER,
    HEADER,
    _import_farm,
    workbook,
)
from tests.surveycto.farm_form import XML

PROJECT = "proj"
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"

CLEAN = workbook([HEADER, ["sex", "Sex"]])
WARNS = workbook([HEADER, ["sex", "Sex"], ["ghost", "Not in the data"]])
ERRS = workbook(
    [HEADER, ["sex", "Sex", "", "sex"]],
    [CHOICES_HEADER, ["sex", 1, "Male"], ["sex", 1, "Female"]],
)


@pytest.fixture(autouse=True)
def project_dirs(isolated_cache):
    for folder in ("settings", "data"):
        (isolated_cache / PROJECT / folder).mkdir(parents=True)


@pytest.fixture(autouse=True)
def form_xml(monkeypatch):
    """The farm form's XML for any form a template is filled from, so no
    test reaches a SurveyCTO server.
    """
    download = Mock(return_value=XML.encode())
    monkeypatch.setattr(dictionary_ui, "download_saved_form_xml", download)
    return download


@pytest.fixture
def dta_file(tmp_path):
    """A .dta file with variable and value labels."""
    path = tmp_path / "baseline.dta"
    write_readstat(
        pl.DataFrame({"hhid": [1, 2], "sex": [1, 2]}),
        str(path),
        value_labels={"sex": {1: "Male", 2: "Female"}},
        variable_labels={"hhid": "Household ID", "sex": "Sex of respondent"},
    )
    return str(path)


@pytest.fixture
def upload(tmp_path):
    """A CSV registered and imported as the alias ``hh``."""
    path = tmp_path / "hh.csv"
    path.write_text("hhid,sex\n1,1\n2,2\n")
    save_local_dataset(PROJECT, FileConfig(alias="hh", filename=str(path)))
    import_local_file(PROJECT, "hh", str(path))
    return str(path)


def _button(at, label):
    matches = [b for b in at.get("button") if b.label == label]
    assert matches, f"no {label!r} button in {[b.label for b in at.get('button')]}"
    return matches[0]


def _click(at, label) -> AppTest:
    _button(at, label).click().run()
    assert not at.exception, at.exception
    return at


def _mode(at):
    return next(b for b in at.get("button_group") if b.label == "Dictionary")


def _upload(at, data: bytes) -> AppTest:
    at.get("file_uploader")[0].set_value(("template.xlsx", data, XLSX)).run()
    assert not at.exception, at.exception
    return at


# --- The Dictionary dialog ---------------------------------------------------


def _dictionary_app(project_id, alias):
    import streamlit as st

    from datasure.utils.dictionary_ui import (
        open_dictionary_dialog,
        show_open_dictionary_dialog,
    )

    if st.button("Open"):
        open_dictionary_dialog(project_id, alias)
    else:
        show_open_dictionary_dialog(project_id)


def _open_dictionary(alias: str) -> AppTest:
    at = AppTest.from_function(
        _dictionary_app, args=(PROJECT, alias), default_timeout=30
    )
    at.run()
    _click(at, "Open")
    return at


class TestDictionaryDialog:
    def test_an_upload_starts_at_none_and_saves_without_a_template(self, upload):
        at = _open_dictionary("hh")
        assert _mode(at).value == dd.NONE
        assert not at.get("file_uploader")
        assert not _button(at, "Save").disabled

    def test_a_template_mode_needs_a_template_before_save(self, upload):
        at = _open_dictionary("hh")
        _mode(at).set_value(dd.TEMPLATE).run()
        assert at.get("file_uploader")
        assert _button(at, "Save").disabled

    def test_save_is_disabled_while_the_template_has_errors(self, upload):
        at = _open_dictionary("hh")
        _mode(at).set_value(dd.TEMPLATE).run()
        _upload(at, ERRS)

        errors = [e.value for e in at.get("error")]
        assert errors == [
            "**Choices row 3**: Code `1` is repeated in list `sex` (first on row 2)."
        ]
        assert _button(at, "Save").disabled

    def test_save_is_enabled_with_warnings_only_and_stores_the_template(self, upload):
        at = _open_dictionary("hh")
        _mode(at).set_value(dd.TEMPLATE).run()
        _upload(at, WARNS)

        assert [w.value for w in at.get("warning")] == [
            "**Variables row 3**: `ghost` isn't in the data or the form, so it "
            "has no summary stats."
        ]
        assert not at.get("error")
        _click(at, "Save")

        assert dataset_entry(PROJECT, "hh")["dictionary"] == dd.TEMPLATE
        assert dd.dataset_dictionary(PROJECT, "hh").variables[0].label == "Sex"

    def test_a_clean_template_says_so_and_previews_the_dictionary(self, upload):
        at = _open_dictionary("hh")
        _mode(at).set_value(dd.TEMPLATE).run()
        _upload(at, CLEAN)

        assert any("no problems" in s.value for s in at.get("success"))
        preview = at.dataframe[0].value
        assert preview["variable"].tolist() == ["sex"]

    def test_reopening_shows_the_saved_template(self, upload):
        at = _open_dictionary("hh")
        _mode(at).set_value(dd.TEMPLATE).run()
        _upload(at, CLEAN)
        _click(at, "Save")

        at = _open_dictionary("hh")
        assert _mode(at).value == dd.TEMPLATE
        assert not _button(at, "Save").disabled


# --- The add dialog's Dictionary step ----------------------------------------


def _add_app(project_id):
    import streamlit as st

    from datasure.utils.import_ui import open_add_dialog, show_open_dialog

    if st.button("Open"):
        open_add_dialog(project_id)
    else:
        show_open_dialog(project_id)


def _to_dictionary_step(path: str) -> AppTest:
    at = AppTest.from_function(_add_app, args=(PROJECT,), default_timeout=30)
    at.run()
    _click(at, "Open")
    at.get("radio")[0].set_value("local storage").run()
    _click(at, "Next")
    next(t for t in at.get("text_input") if t.label == "Alias").input("hh").run()
    next(t for t in at.get("text_input") if t.label == "File path").input(path).run()
    _click(at, "Next")
    assert at.session_state["import_dataset_dialog"]["step"] == "dictionary"
    return at


class TestAddDialogDictionaryStep:
    @pytest.fixture
    def csv_file(self, tmp_path):
        path = tmp_path / "hh.csv"
        path.write_text("hhid,sex\n1,1\n")
        return str(path)

    def test_defaults_to_none_for_a_file_and_says_so_at_review(self, csv_file):
        at = _to_dictionary_step(csv_file)
        assert _mode(at).value == dd.NONE
        _click(at, "Next: review")
        assert any("Dictionary" in m.value for m in at.get("markdown"))
        _click(at, "Add dataset")
        assert dd.stored_mode(PROJECT, "hh") == dd.NONE

    def test_a_template_with_errors_blocks_next(self, csv_file):
        at = _to_dictionary_step(csv_file)
        _mode(at).set_value(dd.TEMPLATE).run()
        _upload(at, ERRS)
        assert _button(at, "Next: review").disabled

    def test_a_template_is_saved_with_the_new_dataset(self, csv_file):
        at = _to_dictionary_step(csv_file)
        _mode(at).set_value(dd.TEMPLATE).run()
        _upload(at, CLEAN)
        _click(at, "Next: review")
        assert any("Template · template.xlsx" in m.value for m in at.get("markdown"))
        _click(at, "Add dataset")

        assert dd.stored_mode(PROJECT, "hh") == dd.TEMPLATE
        assert dd.load_overlay(PROJECT, "hh").variables[0]["label"] == "Sex"

    def test_the_uploaded_template_survives_going_back(self, csv_file):
        at = _to_dictionary_step(csv_file)
        _mode(at).set_value(dd.TEMPLATE).run()
        _upload(at, CLEAN)
        _click(at, "Back")
        _click(at, "Next")

        assert not _button(at, "Next: review").disabled
        _click(at, "Next: review")
        assert any("Template · template.xlsx" in m.value for m in at.get("markdown"))

    def test_changing_the_file_starts_the_dictionary_step_again(
        self, csv_file, dta_file
    ):
        at = _to_dictionary_step(csv_file)
        assert _mode(at).value == dd.NONE
        _click(at, "Back")
        path = next(t for t in at.get("text_input") if t.label == "File path")
        path.input(dta_file).run()
        _click(at, "Next")

        assert _mode(at).value == dd.AUTO

    def test_changing_the_source_starts_the_dictionary_step_again(self, csv_file):
        at = _to_dictionary_step(csv_file)
        _mode(at).set_value(dd.TEMPLATE).run()
        _click(at, "Back")
        _click(at, "Back")
        at.get("radio")[0].set_value("SurveyCTO").run()
        _click(at, "Next")

        assert "dictionary" not in at.session_state["import_dataset_dialog"]


class TestDtaFiles:
    def test_the_add_dialog_defaults_to_auto_from_the_labels(self, dta_file):
        at = _to_dictionary_step(dta_file)
        assert _mode(at).value == dd.AUTO
        assert _mode(at).options == [
            dd.MODE_LABELS[dd.AUTO],
            dd.MODE_LABELS[dd.AUTO_TEMPLATE],
        ]
        assert any("variable and value labels" in c.value for c in at.caption)
        _click(at, "Next: review")
        _click(at, "Add dataset")

        assert dd.stored_mode(PROJECT, "hh") == dd.AUTO

    def test_once_loaded_the_dialog_previews_the_labels(self, dta_file):
        save_local_dataset(PROJECT, FileConfig(alias="bl", filename=dta_file))
        import_local_file(PROJECT, "bl", dta_file)
        at = _open_dictionary("bl")
        variables = at.dataframe[0].value.set_index("variable")
        assert variables.loc["sex", "label"] == "Sex of respondent"

    def test_its_row_badge_says_auto(self, dta_file):
        save_local_dataset(PROJECT, FileConfig(alias="bl", filename=dta_file))
        at = AppTest.from_function(_rows_app, args=(PROJECT,), default_timeout=30)
        at.run()
        assert any("Dictionary: Auto" in m.value for m in at.get("markdown"))
        assert not [b for b in at.get("button") if b.label == "Add one"]


def _template_variables(context) -> list[tuple]:
    """The pre-filled template's Variables rows: variable, label, type, choices."""
    data = dd.template_workbook(dictionary_ui._template_base(context))
    sheet = load_workbook(io.BytesIO(data), read_only=True)["Variables"]
    return [row[:4] for row in list(sheet.iter_rows(values_only=True))[1:]]


class TestTemplateBeforeTheDataLoads:
    """The add dialog's template names the dataset's columns and labels."""

    def test_a_csv_files_columns_and_types(self, tmp_path):
        path = tmp_path / "hh.csv"
        path.write_text("hhid,name\n1,a\n")
        context = dictionary_ui.new_dataset_context(
            PROJECT, "local storage", {"alias": "hh", "filename": str(path)}
        )
        assert _template_variables(context) == [
            ("hhid", None, "integer", None),
            ("name", None, "text", None),
        ]

    def test_a_dta_files_labels(self, dta_file):
        context = dictionary_ui.new_dataset_context(
            PROJECT, "local storage", {"alias": "bl", "filename": dta_file}
        )
        assert _template_variables(context) == [
            ("hhid", "Household ID", "integer", None),
            ("sex", "Sex of respondent", "integer", "sex"),
        ]

    def test_a_surveycto_forms_questions(self, form_xml):
        values = {"alias": "farm", "server": "srv", "form_id": "farm", "username": "u"}
        context = dictionary_ui.new_dataset_context(PROJECT, "SurveyCTO", values)
        rows = {r[0]: r for r in _template_variables(context)}

        form_xml.assert_called_once_with(PROJECT, "srv", "u", "farm")
        assert rows["owner"] == ("owner", "Owner", "text", None)
        assert rows["tools"] == ("tools", "Tools", "select_multiple", "tools")

    def test_the_file_or_form_is_read_once(self, form_xml):
        values = {"alias": "farm", "server": "srv", "form_id": "farm"}
        context = dictionary_ui.new_dataset_context(PROJECT, "SurveyCTO", values)
        dictionary_ui._template_base(context)
        dictionary_ui._template_base(context)
        form_xml.assert_called_once()

    def test_a_form_it_cant_get_gives_a_blank_template_and_says_why(self, form_xml):
        form_xml.side_effect = SurveyCTOAPIError("404 Not Found")
        values = {"alias": "ds", "server": "srv", "form_id": "a_dataset"}
        context = dictionary_ui.new_dataset_context(PROJECT, "SurveyCTO", values)

        assert dictionary_ui._template_base(context) is None
        assert "404 Not Found" in context.base_problem

    def test_a_file_it_cant_read_gives_a_blank_template(self, tmp_path):
        values = {"alias": "hh", "filename": str(tmp_path / "gone.csv")}
        context = dictionary_ui.new_dataset_context(PROJECT, "local storage", values)

        assert dictionary_ui._template_base(context) is None
        assert context.base_problem

    def test_a_registered_dataset_not_loaded_yet_reads_its_file(self, dta_file):
        save_local_dataset(PROJECT, FileConfig(alias="bl", filename=dta_file))
        context = dictionary_ui.dataset_context(PROJECT, "bl")
        assert _template_variables(context)[0] == (
            "hhid",
            "Household ID",
            "integer",
            None,
        )


class TestStoredTemplateBeforeFirstLoad:
    def test_a_form_list_in_a_saved_template_is_not_undefined(self):
        save_surveycto_dataset(
            PROJECT,
            FormConfig(alias="farm", form_id="farm", server="srv", username="a@b.org"),
        )
        template, _ = dd.read_template(
            workbook([HEADER, ["crop", "Main crop", "", "crop"]])
        )
        save_dictionary_settings(PROJECT, "farm", dd.AUTO_TEMPLATE, template)

        at = _open_dictionary("farm")
        assert not at.get("error")
        assert not _button(at, "Save").disabled


# --- Rows --------------------------------------------------------------------


def _rows_app(project_id):
    import streamlit as st

    from datasure.utils.dataset_list import build_dataset_list
    from datasure.utils.duckdb_utils import duckdb_get_table
    from datasure.utils.import_ui import render_dataset_row

    def opened(alias):
        st.session_state["opened"] = alias

    log = duckdb_get_table(project_id, "import_log", "logs")
    for row in build_dataset_list(log, {}).rows:
        render_dataset_row(
            project_id, row, on_edit=print, on_remove=print, on_dictionary=opened
        )


class TestRowDictionary:
    @pytest.fixture
    def rows(self, upload):
        save_surveycto_dataset(
            PROJECT,
            FormConfig(alias="household", form_id="hh_main", server="ipa-training"),
        )
        at = AppTest.from_function(_rows_app, args=(PROJECT,), default_timeout=30)
        at.run()
        assert not at.exception, at.exception
        return at

    def test_badges_show_each_datasets_mode(self, rows):
        badges = [m.value for m in rows.get("markdown") if "Dictionary:" in m.value]
        assert any("Dictionary: None" in b for b in badges)
        assert any("Dictionary: Auto" in b for b in badges)

    def test_add_one_appears_only_without_a_dictionary_and_opens_it(self, rows):
        add = [b for b in rows.get("button") if b.label == "Add one"]
        assert [b.key for b in add] == ["import_dict_add_hh"]
        add[0].click().run()
        assert rows.session_state["opened"] == "hh"

    def test_the_menu_has_a_dictionary_item(self, rows):
        item = next(
            b for b in rows.get("button") if b.key == "import_dictionary_household"
        )
        item.click().run()
        assert rows.session_state["opened"] == "household"


# --- The preview's Dictionary tab --------------------------------------------


def _tab_app(project_id, alias):
    from datasure.utils.dictionary_ui import render_dictionary_tab

    render_dictionary_tab(project_id, alias)


def _tab(alias: str) -> AppTest:
    at = AppTest.from_function(_tab_app, args=(PROJECT, alias), default_timeout=30)
    at.run()
    assert not at.exception, at.exception
    return at


class TestDictionaryTab:
    @pytest.fixture
    def farm(self):
        save_surveycto_dataset(
            PROJECT,
            FormConfig(alias="farm", form_id="farm", server="srv", username="a@b.org"),
        )
        _import_farm()
        return "farm"

    def test_surveycto_shows_the_auto_dictionary_with_its_download(self, farm):
        at = _tab(farm)
        assert any("Auto" in c.value for c in at.caption)
        assert "owner" in at.dataframe[0].value["variable"].tolist()
        assert at.get("download_button")[0].label == "Download dictionary (.xlsx)"

    def test_template_values_are_marked(self, farm):
        template, _ = dd.read_template(workbook([HEADER, ["owner", "Farm owner"]]))
        save_dictionary_settings(PROJECT, farm, dd.AUTO_TEMPLATE, template)
        at = _tab(farm)
        variables = at.dataframe[0].value.set_index("variable")
        assert variables.loc["owner", "label"] == "Farm owner"
        assert variables.loc["owner", "from_template"] == "label"
        assert variables.loc["village", "from_template"] == ""

    def test_an_upload_without_one_points_to_the_menu(self, upload):
        at = _tab("hh")
        assert "Add one from the dataset's menu" in at.info[0].value
