"""A dataset's data dictionary: modes, templates, overlays and workbooks.

Real DuckDB files, with the farm form imported from a mocked SurveyCTO server.
"""

import io
from dataclasses import replace
from unittest.mock import Mock

import duckdb
import polars as pl
import pytest
from openpyxl import Workbook, load_workbook
from polars_readstat import write_readstat

from datasure.connectors.local import FileConfig, import_local_file
from datasure.connectors.scto import FormConfig, SurveyCTOClient
from datasure.processing import data_dictionary as dd
from datasure.utils.duckdb_utils import (
    add_missing_code,
    database_path,
    duckdb_get_table,
)
from datasure.utils.import_log import (
    remove_dataset,
    save_dictionary_settings,
    save_local_dataset,
    save_surveycto_dataset,
)
from tests.surveycto.farm_form import ROWS, XML

PROJECT = "proj"


@pytest.fixture(autouse=True)
def mock_database_functions():
    """Use real DuckDB files instead of the conftest mocks."""


@pytest.fixture(autouse=True)
def project_dirs(isolated_cache):
    for folder in ("settings", "data"):
        (isolated_cache / PROJECT / folder).mkdir(parents=True)


def _import_farm(xml: str = XML, rows: list[dict] = ROWS) -> None:
    client = SurveyCTOClient(PROJECT)
    client._scto_client = Mock()
    client._scto_client.list_datasets.return_value = []
    client._scto_client.download_form_xml.return_value = xml.encode()
    client._scto_client.download_form_data_json.return_value = rows
    client.import_data(
        FormConfig(alias="farm", form_id="farm", server="srv", username="a@b.org")
    )


@pytest.fixture
def farm():
    """The farm form registered and imported as the alias ``farm``."""
    save_surveycto_dataset(
        PROJECT,
        FormConfig(alias="farm", form_id="farm", server="srv", username="a@b.org"),
    )
    _import_farm()
    return "farm"


def workbook(variables: list[list] | None, choices: list[list] | None = None) -> bytes:
    """A template workbook; the first row of each sheet is its header."""
    book = Workbook()
    book.remove(book.active)
    if variables is not None:
        sheet = book.create_sheet("Variables")
        for row in variables:
            sheet.append(row)
    if choices is not None:
        sheet = book.create_sheet("Choices")
        for row in choices:
            sheet.append(row)
    buffer = io.BytesIO()
    book.save(buffer)
    return buffer.getvalue()


def _by_name(dictionary: dd.DataDictionary) -> dict[str, dd.Variable]:
    return {v.variable: v for v in dictionary.variables}


class TestAuto:
    def test_surveycto_defaults_to_auto_with_the_forms_dictionary(self, farm):
        dictionary = dd.dataset_dictionary(PROJECT, farm)

        assert dictionary.mode == dd.AUTO
        variables = _by_name(dictionary)
        assert variables["owner"].label == "Owner"
        assert variables["owner"].type == "text"
        assert variables["owner"].pii == "yes"
        assert variables["village"].pii == "no"
        assert variables["area"].relevance == "${plots} > 0"
        assert variables["crop"].choices == "crop"
        assert dictionary.lists()["crop"] == (("01", "Maize"), ("02", "Rice"))
        assert not any(v.from_template for v in dictionary.variables)


def _issues(report: dd.CheckReport, level: str) -> list[tuple]:
    return [(i.sheet, i.row, i.message) for i in report.issues if i.level == level]


HEADER = ["variable", "label", "type", "choices", "relevance", "pii"]
CHOICES_HEADER = ["list_name", "value", "label"]


class TestCheckErrors:
    """Each error blocks saving; every issue names its sheet and row."""

    @pytest.fixture
    def auto(self, farm):
        return dd.dataset_dictionary(PROJECT, farm)

    def check(self, auto, variables, choices=None):
        return dd.check_template(workbook(variables, choices), auto.data.schema, auto)

    def test_a_clean_template_has_no_issues(self, auto):
        report = self.check(auto, [HEADER, ["owner", "Farm owner"]])
        assert report.issues == ()
        assert report.ok

    def test_no_variable_column(self, auto):
        report = self.check(auto, [["label"], ["Farm owner"]])
        assert _issues(report, "error") == [
            ("Variables", 1, "The Variables sheet has no `variable` column.")
        ]
        assert not report.ok

    def test_no_variables_sheet(self, auto):
        report = self.check(auto, None, [CHOICES_HEADER])
        assert _issues(report, "error") == [
            ("Variables", None, "The template has no Variables sheet.")
        ]

    def test_not_a_workbook(self, auto):
        report = dd.check_template(b"not a workbook", auto.data.schema, auto)
        assert [i.level for i in report.issues] == ["error"]
        assert report.template is None

    def test_duplicate_variables(self, auto):
        report = self.check(auto, [HEADER, ["owner"], ["phone"], ["owner", "x"]])
        assert _issues(report, "error") == [
            ("Variables", 4, "`owner` is listed more than once (first on row 2).")
        ]

    def test_a_choice_list_used_but_not_defined(self, auto):
        report = self.check(auto, [HEADER, ["owner", "", "", "owners"]])
        assert _issues(report, "error") == [
            ("Variables", 2, "Choice list `owners` isn't in the Choices sheet.")
        ]

    def test_an_auto_list_counts_as_defined(self, auto):
        report = self.check(auto, [HEADER, ["owner", "", "", "crop"]])
        assert _issues(report, "error") == []

    def test_a_code_repeated_within_a_list(self, auto):
        report = self.check(
            auto,
            [HEADER],
            [CHOICES_HEADER, ["yn", 1, "Yes"], ["yn", 0, "No"], ["yn", 1, "Y"]],
        )
        assert _issues(report, "error") == [
            ("Choices", 4, "Code `1` is repeated in list `yn` (first on row 2).")
        ]

    def test_non_numeric_codes_on_a_numeric_variable(self, auto):
        report = self.check(
            auto,
            [HEADER, ["plots", "", "", "size"]],
            [CHOICES_HEADER, ["size", 1, "One"], ["size", "many", "Many"]],
        )
        assert _issues(report, "error") == [
            (
                "Choices",
                3,
                "Code `many` in list `size` isn't a number, but numeric "
                "variable `plots` uses the list.",
            )
        ]

    def test_an_empty_template(self, auto):
        report = self.check(auto, [HEADER], [CHOICES_HEADER])
        assert _issues(report, "error") == [
            ("Variables", None, "The template has no variables or lists.")
        ]

    def test_text_codes_on_a_select_multiples_binary_columns(self, auto):
        # tools_1 holds 0 or 1, whatever the tools list's codes are.
        report = self.check(
            auto,
            [HEADER, ["tools_1", "", "", "tools"]],
            [CHOICES_HEADER, ["tools", "hoe", "Hoe"], ["tools", "plough", "Plough"]],
        )
        assert _issues(report, "error") == []

    def test_columns_of_one_question_with_different_relevance(self, auto):
        report = self.check(
            auto,
            [
                HEADER,
                ["plot_size_1", "", "", "", "${plots} > 1"],
                ["plot_size_2", "", "", "", "${plots} > 2"],
            ],
        )
        assert _issues(report, "error") == [
            (
                "Variables",
                3,
                "`plot_size_2` and `plot_size_1` (row 2) are columns of the "
                "question `plot_size`, so they need the same relevance.",
            )
        ]

    def test_an_unchanged_sibling_does_not_conflict(self, auto):
        # A pre-filled row left as it was keeps the form's value.
        report = self.check(
            auto,
            [
                HEADER,
                ["plot_size_1", "", "", "", "${plots} > 1"],
                ["plot_size_2", "", "", "", "${plots} > 0"],
            ],
        )
        assert _issues(report, "error") == []

    def test_every_issue_is_reported_at_once(self, auto):
        report = self.check(
            auto,
            [HEADER, ["owner", "", "", "nope"], ["owner"], ["ghost"]],
            [CHOICES_HEADER, ["yn", 1, "Yes"], ["yn", 1, "No"]],
        )
        assert [(i.level, i.sheet, i.row) for i in report.issues] == [
            ("error", "Variables", 2),
            ("error", "Variables", 3),
            ("error", "Choices", 3),
            ("warning", "Variables", 4),
        ]


class TestCheckWarnings:
    """Each warning still allows saving."""

    @pytest.fixture
    def auto(self, farm):
        return dd.dataset_dictionary(PROJECT, farm)

    def warnings_for(self, auto, row):
        report = dd.check_template(workbook([HEADER, row]), auto.data.schema, auto)
        assert report.ok
        return _issues(report, "warning")

    def test_a_variable_not_in_the_data_or_form(self, auto):
        assert self.warnings_for(auto, ["ghost", "Ghost"]) == [
            (
                "Variables",
                2,
                "`ghost` isn't in the data or the form, so DataSure leaves it out.",
            )
        ]

    def test_an_unknown_type(self, auto):
        assert self.warnings_for(auto, ["owner", "", "person"]) == [
            (
                "Variables",
                2,
                "Type `person` isn't one DataSure knows; it's kept as written.",
            )
        ]

    @pytest.mark.parametrize(
        ("relevance", "reason"),
        [
            ("${plots} >>> 0", "unsupported '>' in '${plots} >>> 0'"),
            ("${nope} = 1", "${nope} isn't a question in the form"),
            (
                "${plot_size} > 0",
                "${plot_size} sits in a repeat that doesn't enclose `owner`",
            ),
        ],
    )
    def test_relevance_it_cannot_read(self, auto, relevance, reason):
        assert self.warnings_for(auto, ["owner", "", "", "", relevance]) == [
            (
                "Variables",
                2,
                f"DataSure can't read this relevance ({reason}), so summary "
                "stats count every row for `owner`.",
            )
        ]

    def test_relevance_reads_questions_not_their_columns(self, auto):
        # The stats read a repeat's question, not one instance's column.
        assert (
            self.warnings_for(auto, ["plot_size_2", "", "", "", "${plot_size} > 0"])
            == []
        )
        assert self.warnings_for(
            auto, ["plot_size_2", "", "", "", "${plot_size_1} > 0"]
        ) == [
            (
                "Variables",
                2,
                "DataSure can't read this relevance (${plot_size_1} isn't a "
                "question in the form), so summary stats count every row for "
                "`plot_size_2`.",
            )
        ]


def _template(variables, choices=None) -> dd.Template:
    template, issues = dd.read_template(workbook(variables, choices))
    assert template is not None, issues
    return template


def _overlay(alias: str, variables, choices=None, mode=dd.AUTO_TEMPLATE) -> None:
    save_dictionary_settings(PROJECT, alias, mode, _template(variables, choices))


def _sheet(data: bytes, name: str) -> dict[str, dict]:
    """A workbook sheet's rows by their first cell, as {header: value}."""
    header, *rows = load_workbook(io.BytesIO(data), read_only=True)[name].iter_rows(
        values_only=True
    )
    padded = [(*row, *[None] * (len(header) - len(row))) for row in rows]
    return {row[0]: dict(zip(header, row, strict=True)) for row in padded}


class TestOverlayStorage:
    def test_saved_loaded_and_deleted_by_alias(self, farm):
        template = _template([HEADER, ["owner", "Farm owner"]], [CHOICES_HEADER])
        dd.save_overlay(PROJECT, farm, template)
        assert dd.load_overlay(PROJECT, farm) == template
        assert dd.load_overlay(PROJECT, "other") is None

        dd.delete_overlay(PROJECT, farm)
        assert dd.load_overlay(PROJECT, farm) is None

    def test_kept_in_the_dictionary_overlays_table(self, farm):
        _overlay(farm, [HEADER, ["owner", "Farm owner"]])
        with duckdb.connect(database_path(PROJECT, "logs")) as conn:
            aliases = conn.execute(
                "SELECT DISTINCT alias FROM dictionary_overlays"
            ).fetchall()
        assert aliases == [("farm",)]

    def test_removing_the_dataset_deletes_its_overlay(self, farm):
        _overlay(farm, [HEADER, ["owner", "Farm owner"]])
        remove_dataset(PROJECT, farm)
        assert dd.load_overlay(PROJECT, farm) is None

    def test_switching_back_to_auto_drops_the_overlay(self, farm):
        _overlay(farm, [HEADER, ["owner", "Farm owner"]])
        save_dictionary_settings(PROJECT, farm, dd.AUTO, None)
        assert dd.load_overlay(PROJECT, farm) is None
        assert dd.dataset_dictionary(PROJECT, farm).mode == dd.AUTO


class TestAutoPlusTemplate:
    def test_blank_keeps_filled_replaces_and_left_out_keeps_auto(self, farm):
        _overlay(
            farm,
            [
                HEADER,
                ["owner", "Farm owner", "", "", "", ""],
                ["plots", "", "", "", ""],
            ],
        )
        dictionary = dd.dataset_dictionary(PROJECT, farm)
        variables = _by_name(dictionary)

        assert dictionary.mode == dd.AUTO_TEMPLATE
        assert variables["owner"].label == "Farm owner"
        assert variables["owner"].type == "text"  # blank: kept
        assert variables["owner"].from_template == {"label"}
        assert variables["plots"] == replace(variables["plots"], from_template=set())
        assert variables["plots"].label == "Plots"
        assert variables["village"].label == "Village"  # not in the template
        assert [v.variable for v in dictionary.variables] == [
            v.variable
            for v in dd.dataset_dictionary(PROJECT, farm, mode=dd.AUTO).variables
        ]

    def test_a_template_list_replaces_the_auto_list_of_that_name(self, farm):
        _overlay(
            farm,
            [HEADER],
            [CHOICES_HEADER, ["crop", "01", "Corn"], ["crop", "03", "Beans"]],
        )
        dictionary = dd.dataset_dictionary(PROJECT, farm)
        crop = next(cl for cl in dictionary.choice_lists if cl.name == "crop")
        assert crop.options == (("01", "Corn"), ("03", "Beans"))
        assert crop.from_template
        tools = next(cl for cl in dictionary.choice_lists if cl.name == "tools")
        assert not tools.from_template

    def test_template_values_are_marked_in_the_preview(self, farm):
        _overlay(farm, [HEADER, ["owner", "Farm owner", "", "", "", "no"]])
        variables, _ = dd.preview_frames(dd.dataset_dictionary(PROJECT, farm))
        owner = variables.filter(pl.col("variable") == "owner").row(0, named=True)
        assert owner["from_template"] == "label, pii"
        village = variables.filter(pl.col("variable") == "village").row(0, named=True)
        assert village["from_template"] == ""

    def test_template_relevance_feeds_skip_aware_counts(self, farm):
        _overlay(farm, [HEADER, ["plot_code", "", "", "", "${plots} > 0"]])
        stats = _sheet(
            dd.dictionary_workbook(dd.dataset_dictionary(PROJECT, farm)),
            "Summary stats",
        )
        assert stats["plot_code"]["relevance"] == "${plots} > 0"
        assert stats["plot_code"]["eligible"] == 1
        assert stats["plot_code"]["skipped_by_logic"] == 1

    def test_a_questions_relevance_applies_to_all_its_columns(self, farm):
        _overlay(farm, [HEADER, ["plot_size_1", "", "", "", "${plots} > 5"]])
        dictionary = dd.dataset_dictionary(PROJECT, farm)
        sibling = _by_name(dictionary)["plot_size_2"]
        assert sibling.relevance == "${plots} > 5"
        assert sibling.from_template == {"relevance"}

        data = dd.dictionary_workbook(dictionary)
        assert _sheet(data, "Variables")["plot_size_2"]["relevance"] == "${plots} > 5"
        assert _sheet(data, "Summary stats")["plot_size_2"]["eligible"] == 0

    def test_relevance_it_cannot_read_counts_every_row(self, farm):
        _overlay(farm, [HEADER, ["plot_code", "", "", "", "${plots} >>> 0"]])
        stats = _sheet(
            dd.dictionary_workbook(dd.dataset_dictionary(PROJECT, farm)),
            "Summary stats",
        )
        assert stats["plot_code"]["eligible"] == 2
        assert stats["plot_code"]["eligibility_evaluated"] is False
        assert "counted over all rows" in stats["plot_code"]["eligibility_note"]

    def test_template_pii_overrides_the_rule_based_flag(self, farm):
        _overlay(
            farm,
            [
                HEADER,
                ["owner", "", "", "", "", "no"],
                ["village", "", "", "", "", "yes"],
            ],
        )
        dictionary = dd.dataset_dictionary(PROJECT, farm)
        assert _by_name(dictionary)["owner"].pii == "no"
        variables = _sheet(dd.dictionary_workbook(dictionary), "Variables")
        assert variables["owner"]["pii_status"] == "cleared_by_template"
        assert variables["owner"]["pii_basis"] == "template"
        assert variables["village"]["pii_status"] == "contains_pii"
        # A flagged column shows counts only in Summary stats.
        stats = _sheet(dd.dictionary_workbook(dictionary), "Summary stats")
        assert stats["village"]["n_distinct"] is None
        assert stats["owner"]["n_distinct"] == 1  # one row names an owner

    def test_a_new_form_version_reapplies_by_name_and_warns_on_the_gone(self, farm):
        _overlay(
            farm,
            [HEADER, ["owner", "Farm owner"], ["plot_code", "Plot ID"]],
        )
        xml = XML.replace('version="3"', 'version="4"').replace("<plot_code/>", "")
        xml = xml.replace(
            '<bind nodeset="/farm/plot_code" type="string"/>', ""
        ).replace('<input ref="/farm/plot_code"><label>Plot code</label></input>', "")
        _import_farm(
            xml, [{k: v for k, v in r.items() if k != "plot_code"} for r in ROWS]
        )

        dictionary = dd.dataset_dictionary(PROJECT, farm)
        variables = _by_name(dictionary)
        assert variables["owner"].label == "Farm owner"
        assert "plot_code" not in variables
        assert [(i.level, i.row, i.message) for i in dictionary.issues] == [
            (
                "warning",
                3,
                "`plot_code` isn't in the data or the form, so DataSure leaves it out.",
            )
        ]


def _rows(data: bytes, name: str) -> list[tuple]:
    return list(
        load_workbook(io.BytesIO(data), read_only=True)[name].iter_rows(
            values_only=True
        )
    )


def _values(dictionary: dd.DataDictionary) -> list[tuple]:
    """A dictionary's values, without the template marks."""
    return [
        tuple(getattr(v, f) for f in dd.VARIABLE_FIELDS) for v in dictionary.variables
    ], dictionary.lists()


class TestPrefilledTemplate:
    def test_holds_variables_choices_and_instructions(self, farm):
        data = dd.prefilled_template(PROJECT, farm)
        sheets = load_workbook(io.BytesIO(data), read_only=True).sheetnames
        assert sheets == ["Variables", "Choices", "Instructions"]
        header, *rows = _rows(data, "Variables")
        assert list(header) == list(dd.VARIABLE_FIELDS)
        owner = next(r for r in rows if r[0] == "owner")
        assert owner == ("owner", "Owner", "text", None, None, "yes")
        assert ("crop", "01", "Maize") in _rows(data, "Choices")

    def test_uploading_it_unchanged_gives_the_same_dictionary(self, farm):
        auto = dd.dataset_dictionary(PROJECT, farm)
        report = dd.check_template(
            dd.prefilled_template(PROJECT, farm), auto.data.schema, auto
        )
        assert report.ok, report.issues
        assert _values(dd.apply_overlay(auto, report.template)) == _values(auto)

    def test_round_trip_keeps_an_overlay(self, farm):
        _overlay(
            farm,
            [HEADER, ["owner", "Farm owner", "", "", "${plots} > 0", "no"]],
            [CHOICES_HEADER, ["crop", "01", "Corn"]],
        )
        current = dd.dataset_dictionary(PROJECT, farm)
        report = dd.check_template(
            dd.prefilled_template(PROJECT, farm), current.data.schema, current
        )
        auto = dd.dataset_dictionary(PROJECT, farm, mode=dd.AUTO)
        assert _values(dd.apply_overlay(auto, report.template)) == _values(current)


@pytest.fixture
def upload(tmp_path):
    """A CSV registered and imported as the alias ``hh``."""
    path = tmp_path / "hh.csv"
    path.write_text("hhid,sex,consent,age\n1,1,1,34\n2,2,0,\n3,1,1,51\n")
    save_local_dataset(PROJECT, FileConfig(alias="hh", filename=str(path)))
    import_local_file(PROJECT, "hh", str(path))
    return "hh"


class TestUploads:
    def test_default_to_none(self, upload):
        assert dd.stored_mode(PROJECT, upload) == dd.NONE
        assert dd.dataset_dictionary(PROJECT, upload) is None

    def test_the_prefilled_template_has_columns_and_inferred_types(self, upload):
        _, *rows = _rows(dd.prefilled_template(PROJECT, upload), "Variables")
        assert [r[:3] for r in rows] == [
            ("hhid", None, "integer"),
            ("sex", None, "integer"),
            ("consent", None, "integer"),
            ("age", None, "integer"),
        ]

    def test_with_a_template_the_dictionary_is_the_template(self, upload):
        _overlay(
            upload,
            [
                HEADER,
                ["sex", "Sex", "select_one", "sex", "", "no"],
                ["age", "Age", "integer", "", "${consent} = 1", ""],
                ["hhid", "Household"],
            ],
            [CHOICES_HEADER, ["sex", 1, "Male"], ["sex", 2, "Female"]],
            mode=dd.TEMPLATE,
        )
        dictionary = dd.dataset_dictionary(PROJECT, upload)
        assert dictionary.mode == dd.TEMPLATE
        assert [v.variable for v in dictionary.variables] == ["sex", "age", "hhid"]
        assert _by_name(dictionary)["sex"].label == "Sex"
        assert dictionary.lists() == {"sex": (("1", "Male"), ("2", "Female"))}

        data = dd.dictionary_workbook(dictionary)
        stats = _sheet(data, "Summary stats")
        # age is asked only with consent: 2 rows, one of them unanswered.
        assert stats["age"]["eligible"] == 2
        assert stats["age"]["missing_when_eligible"] == 0
        variables = _sheet(data, "Variables")
        assert variables["sex"]["value_labels"] == "1 = Male; 2 = Female"
        assert variables["age"]["pii_status"] == "not_checked"

    def test_missing_codes_are_counted_apart_from_answers(self, tmp_path):
        path = tmp_path / "ages.csv"
        path.write_text("hhid,age\n1,34\n2,-99\n3,51\n")
        save_local_dataset(PROJECT, FileConfig(alias="ages", filename=str(path)))
        import_local_file(PROJECT, "ages", str(path))
        add_missing_code(PROJECT, "Don't know", "-99")
        _overlay("ages", [HEADER, ["age", "Age", "integer"]], mode=dd.TEMPLATE)

        stats = _sheet(
            dd.dictionary_workbook(dd.dataset_dictionary(PROJECT, "ages")),
            "Summary stats",
        )
        assert stats["age"]["answered"] == 2
        assert stats["age"]["n_valid"] == 2
        assert stats["age"]["sentinel"] == 1
        assert stats["age"]["sentinel_detail"] == "-99 Don't know: 1"


@pytest.fixture
def stata_upload(tmp_path):
    """A .dta file with variable and value labels, imported as ``bl``."""
    path = tmp_path / "baseline.dta"
    write_readstat(
        pl.DataFrame({"hhid": [1, 2], "sex": [1, 2], "name": ["a", "b"]}),
        str(path),
        value_labels={"sex": {1: "Male", 2: "Female"}},
        variable_labels={"hhid": "Household ID", "sex": "Sex of respondent"},
    )
    save_local_dataset(PROJECT, FileConfig(alias="bl", filename=str(path)))
    import_local_file(PROJECT, "bl", str(path))
    return "bl"


class TestStataLabels:
    def test_the_prefilled_template_has_variable_and_value_labels(self, stata_upload):
        data = dd.prefilled_template(PROJECT, stata_upload)
        _, *rows = _rows(data, "Variables")
        assert [r[:4] for r in rows] == [
            ("hhid", "Household ID", "integer", None),
            ("sex", "Sex of respondent", "integer", "sex"),
            ("name", None, "text", None),
        ]
        assert _rows(data, "Choices")[1:] == [
            ("sex", "1", "Male"),
            ("sex", "2", "Female"),
        ]

    def test_the_template_saves_as_the_dictionary_without_errors(self, stata_upload):
        raw = duckdb_get_table(PROJECT, stata_upload, "raw")
        auto = dd.dataset_dictionary(PROJECT, stata_upload)
        report = dd.check_template(
            dd.prefilled_template(PROJECT, stata_upload), raw.schema, auto
        )
        assert report.ok, report.issues

        save_dictionary_settings(
            PROJECT, stata_upload, dd.AUTO_TEMPLATE, report.template
        )
        dictionary = dd.dataset_dictionary(PROJECT, stata_upload)
        assert dictionary.mode == dd.AUTO_TEMPLATE
        assert _by_name(dictionary)["sex"].label == "Sex of respondent"
        assert dictionary.lists() == {"sex": (("1", "Male"), ("2", "Female"))}
        assert not any(v.from_template for v in dictionary.variables)

    def test_a_dta_file_defaults_to_auto_from_its_labels(self, stata_upload):
        assert dd.stored_mode(PROJECT, stata_upload) == dd.AUTO
        dictionary = dd.dataset_dictionary(PROJECT, stata_upload)

        assert dictionary.mode == dd.AUTO
        variables = _by_name(dictionary)
        assert variables["hhid"] == dd.Variable("hhid", "Household ID", "integer")
        assert variables["sex"] == dd.Variable(
            "sex", "Sex of respondent", "integer", "sex"
        )
        assert dictionary.lists() == {"sex": (("1", "Male"), ("2", "Female"))}

    def test_its_auto_dictionary_has_a_workbook(self, stata_upload):
        data = dd.dictionary_workbook(dd.dataset_dictionary(PROJECT, stata_upload))
        assert "Sex of respondent" in str(_rows(data, "Variables"))

    def test_a_template_overlays_its_labels(self, stata_upload):
        _overlay(stata_upload, [HEADER, ["hhid", "Household number"]])
        variables = _by_name(dd.dataset_dictionary(PROJECT, stata_upload))
        assert variables["hhid"].label == "Household number"
        assert variables["hhid"].from_template == {"label"}
        assert variables["sex"].label == "Sex of respondent"

    def test_dta_files_use_the_auto_modes_and_other_files_do_not(self):
        local = "local storage"
        assert dd.modes_for(local, "C:/data/Baseline.DTA") == (
            dd.AUTO,
            dd.AUTO_TEMPLATE,
        )
        assert dd.modes_for(local, "C:/data/baseline.csv") == (dd.NONE, dd.TEMPLATE)
        assert dd.modes_for(local) == (dd.NONE, dd.TEMPLATE)
        assert dd.dataset_mode(local, dd.TEMPLATE, "b.dta") == dd.AUTO
        assert dd.dataset_mode(local, None, "b.dta") == dd.AUTO


class TestFormTemplate:
    """A SurveyCTO form's template, filled from its XML before its data loads."""

    @pytest.fixture
    def dictionary(self):
        return dd.form_template_dictionary(XML.encode())

    def test_one_row_per_question_with_label_type_list_and_relevance(self, dictionary):
        variables = _by_name(dictionary)
        assert variables["owner"] == dd.Variable("owner", "Owner", "text")
        assert variables["crop"].choices == "crop"
        assert variables["tools"].type == "select_multiple"
        assert variables["plot_size"].relevance == "${plots} > 0"
        assert "plot_count" not in variables
        assert all(v.pii == "" for v in dictionary.variables)

    def test_the_forms_choice_lists(self, dictionary):
        assert dictionary.lists()["tools"] == (
            ("1", "Hoe"),
            ("2", "Plough"),
            ("77", "Other"),
        )

    def test_uploaded_unchanged_after_the_load_it_changes_nothing(
        self, dictionary, farm
    ):
        raw = duckdb_get_table(PROJECT, farm, "raw")
        auto = dd.dataset_dictionary(PROJECT, farm)
        report = dd.check_template(dd.template_workbook(dictionary), raw.schema, auto)
        assert report.ok, report.issues
        assert not report.warnings, report.warnings

        save_dictionary_settings(PROJECT, farm, dd.AUTO_TEMPLATE, report.template)
        overlaid = dd.dataset_dictionary(PROJECT, farm)
        assert not any(v.from_template for v in overlaid.variables)
        assert _values(overlaid) == _values(auto)


class TestQuestionRows:
    """A row naming a question applies to each of its columns."""

    def test_a_question_row_labels_each_column(self, farm):
        _overlay(
            farm,
            [HEADER, ["tools", "Tools owned"], ["plot_size", "Plot size (acres)"]],
        )
        variables = _by_name(dd.dataset_dictionary(PROJECT, farm))
        for name in ("tools_1", "tools_2", "tools_77"):
            assert variables[name].label == "Tools owned"
            assert variables[name].from_template == {"label"}
        assert variables["plot_size_1"].label == "Plot size (acres)"
        assert variables["plot_size_2"].label == "Plot size (acres)"

    def test_a_columns_own_row_wins(self, farm):
        _overlay(farm, [HEADER, ["tools", "Tools owned"], ["tools_77", "Other tool"]])
        variables = _by_name(dd.dataset_dictionary(PROJECT, farm))
        assert variables["tools_1"].label == "Tools owned"
        assert variables["tools_77"].label == "Other tool"

    def test_a_question_row_is_not_reported_as_missing(self, farm):
        raw = duckdb_get_table(PROJECT, farm, "raw")
        auto = dd.dataset_dictionary(PROJECT, farm)
        report = dd.check_template(
            workbook([HEADER, ["plot_size", "Size"]]), raw.schema, auto
        )
        assert report.issues == ()

    def test_a_question_rows_relevance_applies_to_its_columns(self, farm):
        _overlay(farm, [HEADER, ["plot_size", "", "", "", "${plots} > 1"]])
        variables = _by_name(dd.dataset_dictionary(PROJECT, farm))
        assert variables["plot_size_1"].relevance == "${plots} > 1"
        assert variables["plot_size_2"].relevance == "${plots} > 1"

    def test_a_question_row_and_a_column_row_that_disagree_is_an_error(self, farm):
        raw = duckdb_get_table(PROJECT, farm, "raw")
        auto = dd.dataset_dictionary(PROJECT, farm)
        report = dd.check_template(
            workbook(
                [
                    HEADER,
                    ["plot_size", "", "", "", "${plots} > 1"],
                    ["plot_size_2", "", "", "", "${plots} > 2"],
                ]
            ),
            raw.schema,
            auto,
        )
        assert report.errors


class TestReviewFollowUps:
    def test_before_a_forms_first_load_its_lists_are_not_undefined(self):
        data = workbook([HEADER, ["crop", "Main crop", "", "crop"]])
        assert dd.check_template(data).errors  # an upload: the list is missing
        assert dd.check_template(data, form_unknown=True).issues == ()

    def test_an_upload_template_keeps_variables_not_in_the_data(self, upload):
        raw = duckdb_get_table(PROJECT, upload, "raw")
        report = dd.check_template(workbook([HEADER, ["ghost", "Ghost"]]), raw.schema)
        assert _issues(report, "warning") == [
            (
                "Variables",
                2,
                "`ghost` isn't in the data or the form, so it has no summary stats.",
            )
        ]
        save_dictionary_settings(PROJECT, upload, dd.TEMPLATE, report.template)
        assert [
            v.variable for v in dd.dataset_dictionary(PROJECT, upload).variables
        ] == ["ghost"]

    def test_relevance_naming_an_unknown_column_counts_every_row(self, farm):
        _overlay(farm, [HEADER, ["plot_code", "", "", "", "${nope} = 1"]])
        stats = _sheet(
            dd.dictionary_workbook(dd.dataset_dictionary(PROJECT, farm)),
            "Summary stats",
        )
        assert stats["plot_code"]["eligible"] == 2
        assert stats["plot_code"]["eligibility_evaluated"] is False
