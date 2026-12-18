"""The replication package's dictionary workbook for uploads and overlays.

Real DuckDB files: a SurveyCTO form with a template overlaid, and uploads
with and without a template.
"""

import io
import json
import zipfile
from unittest.mock import Mock

import polars as pl
import pytest
import yaml
from openpyxl import load_workbook

from datasure.connectors.local import FileConfig, import_local_file
from datasure.connectors.scto import FormConfig, SurveyCTOClient
from datasure.processing import data_dictionary as dd
from datasure.replication.package_builder import build_replication_package
from datasure.utils.duckdb_utils import duckdb_get_table, duckdb_save_table
from datasure.utils.import_log import (
    save_dictionary_settings,
    save_local_dataset,
    save_surveycto_dataset,
)
from tests.processing.test_data_dictionary import CHOICES_HEADER, HEADER, workbook
from tests.surveycto.farm_form import ROWS, XML

PROJECT = "proj"


@pytest.fixture(autouse=True)
def mock_database_functions():
    """Use real DuckDB files instead of the conftest mocks."""


@pytest.fixture(autouse=True)
def project_dirs(isolated_cache):
    for folder in ("settings", "data"):
        (isolated_cache / PROJECT / folder).mkdir(parents=True)


@pytest.fixture
def farm():
    config = FormConfig(alias="farm", form_id="farm", server="srv", username="a@b.org")
    save_surveycto_dataset(PROJECT, config)
    client = SurveyCTOClient(PROJECT)
    client._scto_client = Mock()
    client._scto_client.list_datasets.return_value = []
    client._scto_client.download_form_xml.return_value = XML.encode()
    client._scto_client.download_form_data_json.return_value = ROWS
    client.import_data(config)
    return "farm"


@pytest.fixture
def upload(tmp_path):
    path = tmp_path / "hh.csv"
    path.write_text("hhid,sex\n1,1\n2,2\n")
    save_local_dataset(PROJECT, FileConfig(alias="hh", filename=str(path)))
    import_local_file(PROJECT, "hh", str(path))
    return "hh"


def _save_template(alias: str, mode: str, variables, choices=None) -> None:
    template, issues = dd.read_template(workbook(variables, choices))
    assert template is not None, issues
    save_dictionary_settings(PROJECT, alias, mode, template)


def _package(
    alias: str, form_id: str = "", include_data_dict: bool = False
) -> zipfile.ZipFile:
    data = build_replication_package(
        project_id=PROJECT,
        project_name="P",
        survey_name="S",
        alias=alias,
        key_col="KEY",
        form_id=form_id,
        include_data_dict=include_data_dict,
    )
    return zipfile.ZipFile(io.BytesIO(data))


def _variables(package: zipfile.ZipFile) -> dict[str, dict]:
    path = next(
        n for n in package.namelist() if n.endswith("2_codebooks/s_dictionary.xlsx")
    )
    sheet = load_workbook(io.BytesIO(package.read(path)), read_only=True)["Variables"]
    header, *rows = sheet.iter_rows(values_only=True)
    padded = [(*row, *[None] * (len(header) - len(row))) for row in rows]
    return {row[0]: dict(zip(header, row, strict=True)) for row in padded}


def test_an_upload_with_a_template_gets_the_template_as_its_workbook(upload):
    _save_template(
        upload,
        dd.TEMPLATE,
        [HEADER, ["hhid", "Household"], ["sex", "Sex", "", "sex", "", "no"]],
        [CHOICES_HEADER, ["sex", 1, "Male"], ["sex", 2, "Female"]],
    )
    package = _package(upload)

    variables = _variables(package)
    assert variables["sex"]["label"] == "Sex"
    assert variables["sex"]["value_labels"] == "1 = Male; 2 = Female"
    assert not any(n.endswith("codebook.csv") for n in package.namelist())


def test_an_upload_without_a_dictionary_keeps_codebook_csv(upload):
    names = _package(upload).namelist()
    assert any(n.endswith("2_codebooks/codebook.csv") for n in names)
    assert not any(n.endswith("_dictionary.xlsx") for n in names)


def test_a_surveycto_workbook_has_the_overlay_applied(farm):
    _save_template(
        farm, dd.AUTO_TEMPLATE, [HEADER, ["owner", "Farm owner", "", "", "", "no"]]
    )
    variables = _variables(_package(farm, form_id="farm"))
    assert variables["owner"]["label"] == "Farm owner"
    assert variables["owner"]["pii_status"] == "cleared_by_template"
    assert variables["village"]["label"] == "Village"


def _prepare(alias: str) -> None:
    """Save the raw data as the prepped data, as a project that ran Prep has."""
    duckdb_save_table(PROJECT, duckdb_get_table(PROJECT, alias, "raw"), alias, "prep")


def _data_dict(package: zipfile.ZipFile) -> dict[str, dict]:
    path = next(
        n for n in package.namelist() if n.endswith("2_codebooks/data-dict.yaml")
    )
    doc = yaml.safe_load(package.read(path))
    return {c["name"]: c for c in doc["tables"][0]["columns"]}


def _value_labels(column: dict) -> str:
    """The YAML's enum values in the workbook's ``value_labels`` format."""
    return "; ".join(f"{code} = {label}" for code, label in column["values"].items())


def test_data_dict_yaml_is_left_out_by_default(farm):
    names = _package(farm, form_id="farm").namelist()
    assert not any(n.endswith("data-dict.yaml") for n in names)


def test_data_dict_yaml_matches_the_surveycto_workbook_with_template_edits(farm):
    _save_template(
        farm, dd.AUTO_TEMPLATE, [HEADER, ["owner", "Farm owner", "", "", "", "no"]]
    )
    _prepare(farm)
    package = _package(farm, form_id="farm", include_data_dict=True)
    variables = _variables(package)
    columns = _data_dict(package)

    assert columns["owner"]["label"] == "Farm owner"  # the template edit
    labelled = [n for n, c in columns.items() if "label" in c]
    enums = [n for n, c in columns.items() if c.get("type") == "enum"]
    assert len(labelled) > 1, columns
    assert enums, columns
    for name in labelled:
        assert columns[name]["label"] == variables[name]["label"], name
    for name in enums:
        assert _value_labels(columns[name]) == variables[name]["value_labels"], name


def test_data_dict_yaml_marks_the_workbooks_pii_columns_restricted(farm):
    _prepare(farm)
    package = _package(farm, form_id="farm", include_data_dict=True)
    variables = _variables(package)
    columns = _data_dict(package)
    flagged = {
        name
        for name, row in variables.items()
        if row["pii_status"] in ("contains_pii", "may_contain_pii")
    }
    assert flagged
    restricted = {n for n, c in columns.items() if c.get("display") == "restricted"}
    assert flagged & set(columns) <= restricted


def test_data_dict_yaml_follows_a_prep_rename_back_to_the_dictionary(upload):
    """A renamed column keeps its label and PII flag from the template."""
    _save_template(
        upload,
        dd.TEMPLATE,
        [HEADER, ["hhid", "Household"], ["sex", "Sex", "", "sex", "", "yes"]],
        [CHOICES_HEADER, ["sex", 1, "Male"], ["sex", 2, "Female"]],
    )
    raw = duckdb_get_table(PROJECT, upload, "raw")
    duckdb_save_table(PROJECT, raw.rename({"sex": "gender"}), upload, "prep")
    rename = {
        "action": "rename column(s)",
        "method": "by name",
        "source_columns": ["sex"],
        "column_names": ["gender"],
    }
    prep_log = pl.DataFrame(
        {
            "action": ["rename column(s)"],
            "description": ["rename sex"],
            "prep_args": [json.dumps(rename)],
            "action_index": [1],
        }
    )
    duckdb_save_table(PROJECT, prep_log, f"prep_log_{upload}", "logs")

    columns = _data_dict(_package(upload, include_data_dict=True))
    assert columns["gender"]["label"] == "Sex"
    assert columns["gender"]["display"] == "restricted"


def test_data_dict_yaml_takes_an_upload_templates_choice_labels(upload):
    _save_template(
        upload,
        dd.TEMPLATE,
        [
            HEADER,
            ["hhid", "Household"],
            ["sex", "Sex", "select_one sex", "sex", "", "no"],
        ],
        [CHOICES_HEADER, ["sex", 1, "Male"], ["sex", 2, "Female"]],
    )
    _prepare(upload)
    columns = _data_dict(_package(upload, include_data_dict=True))
    assert columns["hhid"]["label"] == "Household"
    # sex is numeric in the data, so its choices go in the description.
    assert "`1` Male; `2` Female" in columns["sex"]["description"]


def test_data_dict_yaml_for_mode_none_has_types_only(upload):
    save_dictionary_settings(PROJECT, upload, dd.NONE, None)
    _prepare(upload)
    columns = _data_dict(_package(upload, include_data_dict=True))
    assert columns == {
        "hhid": {"name": "hhid", "description": "Type: number."},
        "sex": {"name": "sex", "description": "Type: number."},
    }
