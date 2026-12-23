"""Tests for the ``datasure report`` commands with real data."""

import json
import shlex
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime

import polars as pl
import pytest

from datasure.cli import main
from datasure.connectors.local import FileConfig
from datasure.models.schemas import CheckConfiguration

# Loaded here, before any test runs: conftest fakes the DuckDB functions during
# tests, and a module first loaded then would keep the fakes.
from datasure.utils import import_log, projects, report_setup
from datasure.utils.config_utils import ConfigurationService, DatasetService
from datasure.utils.duckdb_utils import duckdb_save_table
from datasure.utils.settings_utils import page_settings_file

PROJECT = projects.get_project_id("Baseline")
SURVEY = pl.DataFrame(
    {
        "KEY": ["uuid:1", "uuid:2", "uuid:3"],
        "hhid": [1, 2, 2],
        "day": [datetime(2026, 1, d) for d in (1, 2, 3)],
        "day_text": ["2026-01-01", "2026-01-02", "2026-01-03"],
        "enum_name": ["ana", "ben", "ana"],
        "minutes": [30.5, 41.0, 12.0],
        "blank_key": ["a", None, "c"],
    }
)
BACKCHECK = SURVEY.head(1).select("KEY", "hhid", "day", bcer="enum_name")
ADD = 'report add "Main HFC" --survey survey --key KEY -p Baseline'
FULL = (
    f"{ADD} --id hhid --date day --enumerator enum_name --duration minutes "
    "--target 150 --backcheck backcheck --backcheck-date day --backchecker bcer "
    "--backcheck-target 10"
)


@pytest.fixture(autouse=True)
def project(tmp_path, monkeypatch):
    """Make a project with survey, backcheck and tracking data, never prepared."""
    (tmp_path / "pyproject.toml").touch()
    (tmp_path / "x.csv").touch()
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("DATASURE_PROJECT", raising=False)
    projects.create_project("Baseline")
    for alias, data in (("survey", SURVEY), ("backcheck", BACKCHECK), ("areas", None)):
        file = FileConfig(alias=alias, filename=str(tmp_path / "x.csv"))
        import_log.save_local_dataset(PROJECT, file)
        if data is not None:
            duckdb_save_table(PROJECT, data, alias=alias, db_name="raw")


@pytest.fixture
def run(monkeypatch, capsys):
    def _run(line: str) -> tuple[int, dict | list]:
        monkeypatch.setattr("sys.argv", ["datasure", *shlex.split(line), "--json"])
        with pytest.raises(SystemExit) as exit_info:
            main()
        out, err = capsys.readouterr()
        try:
            return exit_info.value.code, json.loads(out or err)
        except json.JSONDecodeError:  # a mistyped command is always plain text
            return exit_info.value.code, {"error": err}

    return _run


def _saved(name="Main HFC") -> dict:
    return ConfigurationService(PROJECT).get_configuration_by_page_name(name)


def _names() -> list[str]:
    return ConfigurationService(PROJECT).get_page_names()


class TestAdd:
    def test_it_saves_what_the_app_reads(self, run):
        code, result = run(FULL)
        assert code == 0, result
        assert result["added"] is True
        saved = _saved()
        assert saved["survey_data_name"] == "survey"
        assert saved["enumerator"] == "enum_name"
        assert saved["survey_target"] == 150
        assert saved["backchecker"] == "bcer"
        assert saved["team"] is None
        assert result["fields"]["backcheck_target"] == 10

    def test_dry_run_changes_nothing(self, run):
        code, result = run(f"{FULL} --dry-run")
        assert (code, result["added"]) == (0, False)
        assert _names() == []

    @pytest.mark.parametrize(
        ("options", "says"),
        [
            ("--enumerator enum_nam", "Did you mean 'enum_name'?"),
            ("--date day_text", "'day_text' holds text, but this needs a date"),
            ("--duration enum_name", "holds text, but this needs a number"),
            ("--id minutes", "holds a number with decimals"),
            ("--backcheck other", "It has: areas, backcheck, survey"),
            ("--backcheck survey", "already the survey dataset"),
            ("--tracking survey", "already the survey dataset"),
            ("--backcheck areas", "no data yet"),
            ("--backchecker bcer", "add --backcheck"),
            ("--backcheck backcheck --backchecker enum_name", "'backcheck' has no"),
        ],
    )
    def test_a_field_that_would_not_work(self, options, says, run):
        code, result = run(f"{ADD} {options}")
        assert code == 1
        assert says in result["error"]
        assert result["problems"][0]["option"] in options
        assert _names() == []

    @pytest.mark.parametrize(("key", "says"), [("hhid", "1 dup"), ("blank_key", "1 m")])
    def test_a_key_with_repeats_or_blanks(self, key, says, run):
        code, result = run(ADD.replace("KEY", key))
        assert code == 1
        assert says in result["error"]
        assert _names() == []

    def test_every_problem_is_listed_at_once(self, run):
        _, result = run(f"{ADD} --enumerator x --date day_text --backcheck other")
        assert [p["option"] for p in result["problems"]] == [
            "--backcheck",
            "--date",
            "--enumerator",
        ]

    @pytest.mark.parametrize("options", ["--target -5", "--backcheck-target 101"])
    def test_impossible_target(self, options, run):
        assert run(f"{FULL} {options}")[0] == 2

    @pytest.mark.parametrize("name", ["Main HFC", "main-hfc", "1st", ""])
    def test_a_name_that_is_taken_or_not_allowed(self, name, run):
        run(ADD)
        code, _ = run(ADD.replace("Main HFC", name))
        assert code == 1
        assert _names() == ["Main HFC"]


class TestShow:
    def test_list(self, run):
        assert run("report list -p Baseline") == (0, [])
        run(FULL)
        _, rows = run("report list -p Baseline")
        assert rows == [
            {
                "report": "Main HFC",
                "survey": "survey",
                "backcheck": "backcheck",
                "tracking": None,
            }
        ]

    def test_a_check_with_its_own_setting_is_listed(self, run):
        run(FULL)
        file = page_settings_file(PROJECT, "Main HFC")
        saved = {
            "outliers": {"enumerator": "hhid", "survey_id": "hhid"},
            "view_state": {"selected": "outliers"},
        }
        file.write_text(json.dumps(saved))
        _, result = run('report show "main hfc" -p Baseline')
        assert result["report"] == "Main HFC"
        assert result["overrides"] == [
            {"check": "outliers", "field": "enumerator", "value": "hhid"}
        ]

    def test_unknown_report(self, run):
        run(ADD)
        code, result = run("report show Main -p Baseline")
        assert code == 1
        assert "Main HFC" in result["error"]


class TestEdit:
    def test_only_the_given_fields_change(self, run):
        run(FULL)
        before = _saved()
        code, result = run('report edit "Main HFC" --target 200 -p Baseline')
        assert (code, result["changed"]) == (0, True)
        assert result["changes"] == [{"field": "target", "was": 150, "now": 200}]
        assert _saved() == before | {"survey_target": 200}

    def test_clearing_the_backcheck_clears_its_columns(self, run):
        run(FULL)
        code, result = run('report edit "Main HFC" --clear backcheck -p Baseline')
        assert code == 0, result
        saved = _saved()
        assert not any(v for k, v in saved.items() if k.startswith("backcheck"))
        assert saved["enumerator"] == "enum_name"

    @pytest.mark.parametrize(
        ("options", "code"),
        [
            ("--survey backcheck", 1),  # it lacks enum_name and minutes
            ("--enumerator nobody", 1),
            ("--clear key", 2),
            ("--clear id --id KEY", 2),
            ("", 2),
            ("--target 200 --dry-run", 0),
            ("--target 150", 0),
        ],
    )
    def test_nothing_is_changed(self, options, code, run):
        run(FULL)
        before = _saved()
        assert run(f'report edit "Main HFC" {options} -p Baseline')[0] == code
        assert _saved() == before

    def test_it_keeps_its_place(self, run):
        run(ADD)
        run(ADD.replace("Main HFC", "Second"))
        run('report edit "Main HFC" --id hhid -p Baseline')
        assert _names() == ["Main HFC", "Second"]


class TestRemove:
    def test_needs_the_project_the_exact_name_and_yes(self, run):
        run(ADD)
        for line in (
            'report remove "Main HFC" --yes',
            'report remove "main hfc" -p Baseline --yes',
            'report remove "Main HFC" -p Baseline',
        ):
            assert run(line)[0] in (1, 2)
            assert _names() == ["Main HFC"]
        assert run('report remove "Main HFC" -p Baseline --yes')[0] == 0
        assert _names() == []

    def test_only_that_report_goes(self, run):
        run(ADD)
        run(ADD.replace("Main HFC", "Second"))
        run('report remove "Main HFC" -p Baseline --yes')
        assert _names() == ["Second"]
        assert run(ADD)[0] == 0


class TestOverlap:
    """The app and a command both change the list; neither may undo the other."""

    @staticmethod
    def _report(name: str) -> CheckConfiguration:
        return CheckConfiguration(
            page_name=name, survey_data_name="survey", survey_key="KEY"
        )

    def test_reports_added_together_are_all_kept(self):
        names = [f"report{i}" for i in range(6)]
        with ThreadPoolExecutor(6) as pool:
            list(
                pool.map(
                    lambda n: ConfigurationService(PROJECT).save_new(self._report(n)),
                    names,
                )
            )
        assert sorted(_names()) == names

    def test_an_edit_does_not_undo_one_made_meanwhile(self, run, monkeypatch):
        run(ADD)
        real = DatasetService.validate_key_column
        in_app = self._report("Main HFC").model_copy(update={"team": "enum_name"})

        def _app_saves_meanwhile(self, *args):
            ConfigurationService(PROJECT).save_edit("Main HFC", in_app)
            return real(self, *args)

        monkeypatch.setattr(DatasetService, "validate_key_column", _app_saves_meanwhile)
        code, result = run('report edit "Main HFC" --target 9 -p Baseline')
        assert code == 1
        assert "Try again" in result["error"]
        assert (_saved()["team"], _saved()["survey_target"]) == ("enum_name", None)


def test_a_project_from_an_older_version(run):
    """Its saved list lacks the columns added since."""
    old = pl.DataFrame(
        {"page_name": ["Old"], "survey_data_name": ["survey"], "survey_key": ["KEY"]}
    )
    duckdb_save_table(PROJECT, old, alias="check_config", db_name="logs")
    assert run(ADD)[0] == 0
    assert run("report edit Old --target 9 -p Baseline")[0] == 0
    assert _names() == ["Old", "Main HFC"]
    assert _saved("Old")["survey_target"] == 9


def test_the_app_makes_missing_page_files(tmp_path, monkeypatch):
    """A report added by a command has no file until the app needs it."""
    made = []
    monkeypatch.setattr(
        ConfigurationService, "_add_page_file", lambda self, n: made.append(n)
    )
    ConfigurationService(PROJECT).add_missing_page_files(2)
    assert made == [1, 2]


def test_types_match_the_configure_checks_form():
    """Everything accepted here must be a choice in the app's edit form."""
    dates, numbers, categories = DatasetService(PROJECT).get_dataset_columns("survey")
    offered = {"date": dates, "numeric": numbers, "category": categories}
    base = {"survey_data_name": "survey", "survey_key": "KEY"}
    for field in report_setup.REPORT_FIELDS:
        if field.dataset == "survey_data_name" and field.holds in offered:
            for column in SURVEY.columns:
                values = base | {field.saved_as: column}
                accepted = not report_setup.field_problems(PROJECT, values)
                assert accepted == (column in offered[field.holds]), (field, column)
