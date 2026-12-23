"""Tests for ``datasure dataset show`` and the skill that chooses checks."""

import json
import re
import shlex
from pathlib import Path
from unittest.mock import Mock

import polars as pl
import pytest

from datasure.cli import main
from datasure.cli_commands import CommandParser, add_commands
from datasure.connectors.local import FileConfig
from datasure.connectors.scto import FormConfig, SurveyCTOClient

# Loaded here, before any test runs: conftest fakes the DuckDB functions during
# tests, and a module first loaded then would keep the fakes.
from datasure.utils import (  # noqa: F401
    dataset_profile,
    import_log,
    project_apply,
    projects,
)
from datasure.utils.duckdb_utils import duckdb_save_table, missing_codes_table_name
from tests.surveycto.farm_form import ROWS, XML

PROJECT = projects.get_project_id("Farms")
SKILL = Path(__file__).parents[1] / ".claude" / "skills" / "choose-checks"
RULES = SKILL / "references" / "setup-file.md"


@pytest.fixture(autouse=True)
def mock_database_functions():
    """Use real DuckDB files instead of the conftest mocks."""


@pytest.fixture
def run(monkeypatch, capsys):
    def _run(line: str, *, as_json: bool = True):
        argv = ["datasure", *shlex.split(line), *(["--json"] if as_json else [])]
        monkeypatch.setattr("sys.argv", argv)
        with pytest.raises(SystemExit) as exit_info:
            main()
        out, err = capsys.readouterr()
        text = out or err
        return exit_info.value.code, json.loads(text) if as_json else text

    return _run


@pytest.fixture(autouse=True)
def project(tmp_path, monkeypatch):
    (tmp_path / "pyproject.toml").touch()
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("DATASURE_PROJECT", raising=False)
    projects.create_project("Farms")


@pytest.fixture
def farm():
    """Load a SurveyCTO form from a mocked server."""
    client = SurveyCTOClient(PROJECT)
    client._scto_client = Mock()
    client._scto_client.list_datasets.return_value = []
    client._scto_client.download_form_xml.return_value = XML.encode()
    client._scto_client.download_form_data_json.return_value = ROWS
    form = FormConfig(alias="farm", form_id="farm", server="srv", username="a@b.org")
    import_log.save_surveycto_dataset(PROJECT, form)
    client.import_data(form)


def _columns(result: dict) -> dict:
    return {c["column"]: c for c in result["columns"]}


class TestDatasetShow:
    def test_what_the_form_says(self, farm, run):
        code, result = run("dataset show farm -p Farms")
        assert code == 0, result
        columns = _columns(result)
        area = columns["area"]
        assert area["label"] == "Area"
        assert area["type"] == "decimal"
        assert area["holds"] == "numbers"
        assert ">= 0" in area["constraint"]
        assert "plots" in area["asked_when"]
        assert area["asked"] <= result["rows"] == len(ROWS)
        assert [c["label"] for c in columns["crop"]["choices"]] == ["Maize", "Rice"]

    def test_nothing_that_identifies_people(self, farm, run):
        for option in ("", " --column owner"):
            for as_json in (True, False):
                _, result = run(f"dataset show farm -p Farms{option}", as_json=as_json)
                for secret in ("Gomez", "3104567890", "Jorge"):
                    assert secret not in str(result)

    def test_numbers_that_may_identify_are_left_out(self, run, monkeypatch):
        self._local(pl.DataFrame({"phone": [3104567890, 3104567891]}))
        known = dataset_profile._NO_QUESTION | {"may_identify": True}
        monkeypatch.setattr(dataset_profile, "_questions", lambda _: {"phone": known})
        monkeypatch.setattr(
            dataset_profile, "dataset_dictionary", lambda *_: Mock(mode="auto")
        )
        phone = _columns(run("dataset show survey -p Farms")[1])["phone"]
        assert (phone["answered"], phone["min"], phone["mean"]) == (2, None, None)

    def test_a_location_has_no_numbers(self, run):
        self._local(pl.DataFrame({"home_latitude": [10.123], "acres": [1.0]}))
        columns = _columns(run("dataset show survey -p Farms")[1])
        assert columns["home_latitude"]["may_identify"] is True
        assert columns["home_latitude"]["min"] is None
        assert columns["acres"]["min"] == 1

    def test_missing_codes_are_not_answers(self, run):
        self._local(pl.DataFrame({"acres": [1.0, 2.0, 3.0, -99.0, None]}))
        assert _columns(run("dataset show survey -p Farms")[1])["acres"]["min"] == -99
        codes = pl.DataFrame({"label": ["Don't know"], "codes": ["-99"]})
        duckdb_save_table(
            PROJECT, codes, alias=missing_codes_table_name(PROJECT), db_name="logs"
        )
        _, result = run("dataset show survey -p Farms")
        acres = _columns(result)["acres"]
        assert (acres["min"], acres["answered"]) == (1, 3)
        assert result["missing_codes"] == [{"label": "Don't know", "codes": ["-99"]}]

    def test_without_a_form(self, run):
        self._local(pl.DataFrame({"acres": [1.0]}))
        _, result = run("dataset show survey -p Farms")
        assert result["dictionary"] is None
        assert result["columns"][0]["label"] is None
        assert "aren't known" in run("dataset show survey -p Farms", as_json=False)[1]

    @pytest.mark.parametrize(
        ("line", "says"),
        [
            ("dataset show survy", "Did you mean 'survey'?"),
            ("dataset show survey --column acre", "Did you mean 'acres'?"),
            ("dataset show empty", "no data yet"),
        ],
    )
    def test_mistakes(self, line, says, run):
        self._local(pl.DataFrame({"acres": [1.0]}))
        self._local(None, "empty")
        code, result = run(f"{line} -p Farms")
        assert code == 1
        assert says in result["error"]

    @staticmethod
    def _local(data: pl.DataFrame | None, alias: str = "survey") -> None:
        Path("x.csv").touch()
        file = FileConfig(alias=alias, filename=str(Path("x.csv").resolve()))
        import_log.save_local_dataset(PROJECT, file)
        if data is not None:
            duckdb_save_table(PROJECT, data, alias=alias, db_name="raw")


class TestTheSkill:
    """The skill is instructions; these keep them true as the commands change."""

    def test_its_commands_exist(self):
        blocks = re.findall(
            r"```bash\n(.*?)```", (SKILL / "SKILL.md").read_text(), re.S
        )
        lines = [
            line
            for block in blocks
            for line in block.splitlines()
            if line.startswith("datasure ")
        ]
        assert len(lines) > 8
        parser = CommandParser()
        add_commands(parser)
        for line in lines:
            if not line.endswith("--help"):
                parser.parse_args(shlex.split(line)[1:])

    def test_its_rules_work(self, run):
        """Every example in the reference is applied to data with its columns."""
        examples = re.findall(r"```json\n(.*?)```", RULES.read_text(), re.S)
        _, outliers, gps, backchecks, codes = map(json.loads, examples)
        rows = range(30)
        survey = pl.DataFrame(
            {
                "KEY": [f"k{i}" for i in rows],
                "hhid": [f"h{i}" for i in rows],
                "age": [20 + i for i in rows],
                "land_acre": [2.0 + i % 4 for i in rows][:-1] + [90.0],
                "gps_latitude": [10 + i / 1000 for i in rows],
                "home_x": [10 + i / 1000 for i in rows],
                "gps_longitude": [10 + i % 7 / 1000 for i in rows],
            }
        )
        survey.write_csv("survey.csv")
        survey.head(3).with_columns(pl.col("age") + 2).write_csv("back.csv")
        page = {
            "config": {
                "page_name": "HFC",
                "survey_data_name": "survey",
                "survey_key": "KEY",
                "survey_id": "hhid",
                "backcheck_data_name": "back",
            },
            "check_tables": {
                "outliers": [outliers],
                "gps_columns": [gps, gps | {"alias": "x", "latitude_column": "home_x"}],
                "backchecks": [backchecks],
            },
        }
        setup = {
            "bundle_version": 2,
            "exported_from_project": "x",
            "exported_at": "2026-12-23T00:00:00",
            "datasets": [
                {"alias": a, "source": "local storage", "filename": f"{a}.csv"}
                for a in ("survey", "back")
            ],
            "pages": [page],
        } | codes
        Path("setup.json").write_text(json.dumps(setup))
        data = "--data survey=survey.csv --data back=back.csv"
        code, result = run(f"project apply setup.json -p Farms {data} --yes")
        assert code == 0, result
        _, shown = run("report show HFC -p Farms")
        states = {c["check"]: c["state"] for c in shown["checks"]}
        assert [states[c] for c in ("outliers", "gps", "backchecks")] == ["flagged"] * 3
        columns = _columns(run("dataset show survey -p Farms")[1])
        assert columns["age"]["min"] == 20
        # Its name says nothing, but the report uses it as a location
        assert (columns["home_x"]["may_identify"], columns["home_x"]["min"]) == (
            True,
            None,
        )
