"""The replication package's dictionary workbook for uploads and overlays.

Real DuckDB files: a SurveyCTO form with a template overlaid, and uploads
with and without a template.
"""

import io
import zipfile
from unittest.mock import Mock

import pytest
from openpyxl import load_workbook

from datasure.connectors.local import FileConfig, import_local_file
from datasure.connectors.scto import FormConfig, SurveyCTOClient
from datasure.processing import data_dictionary as dd
from datasure.replication.package_builder import build_replication_package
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


def _package(alias: str, form_id: str = "") -> zipfile.ZipFile:
    data = build_replication_package(
        project_id=PROJECT,
        project_name="P",
        survey_name="S",
        alias=alias,
        key_col="KEY",
        form_id=form_id,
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
