"""Tests for ``datasure project apply`` and ``export`` with real data."""

import hashlib
import json
import shlex
from pathlib import Path

import pytest

from datasure.cli import main
from datasure.connectors import scto
from datasure.processing.corrections import CorrectionProcessor

# Loaded here, before any test runs: conftest fakes the DuckDB functions during
# tests, and a module first loaded then would keep the fakes.
from datasure.utils import (
    app_server,
    import_log,
    project_apply,
    project_config,
    projects,
    report_results,  # noqa: F401
)
from datasure.utils.config_utils import ConfigurationService
from datasure.utils.duckdb_utils import duckdb_get_table

DROP_NOTES = {
    "action": "remove column(s)",
    "source_columns": ["notes"],
    "column_names": ["notes"],
    "method": "by name",
}
DROP_AGE = DROP_NOTES | {"source_columns": ["age"], "column_names": ["age"]}
FIX_AGE = {
    "date": "2026-12-01T10:00:00",
    "KEY": "uuid:2",
    "ID": None,
    "action": "modify value",
    "column": "age",
    "current_value": "200",
    "new_value": "20",
    "reason": "typing error",
}


def _page(name="HFC", **config) -> dict:
    return {
        "config": {
            "page_name": name,
            "survey_data_name": "survey",
            "survey_key": "KEY",
            "enumerator": "enum",
        }
        | config
    }


def _setup(**parts) -> dict:
    return {
        "bundle_version": 2,
        "exported_from_project": "Baseline",
        "exported_at": "2026-12-22T09:00:00",
        "datasets": [
            {"alias": "survey", "source": "local storage", "filename": "C:/x/old.csv"}
        ],
        "prep_steps": {"survey": [DROP_NOTES]},
        "pages": [_page()],
    } | parts


@pytest.fixture(autouse=True)
def folder(tmp_path, monkeypatch):
    (tmp_path / "pyproject.toml").touch()
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("DATASURE_PROJECT", raising=False)
    (tmp_path / "data.csv").write_text(
        "KEY,enum,age,notes\nuuid:1,a,30,x\nuuid:2,b,200,y\n"
    )
    return tmp_path


@pytest.fixture
def run(monkeypatch, capsys):
    def _run(line: str) -> tuple[int, dict | list]:
        monkeypatch.setattr("sys.argv", ["datasure", *shlex.split(line), "--json"])
        with pytest.raises(SystemExit) as exit_info:
            main()
        out, err = capsys.readouterr()
        return exit_info.value.code, json.loads(out or err)

    return _run


@pytest.fixture
def apply(run, folder):
    """Write a setup file and apply it to a project."""

    def _apply(setup: dict, options="--yes", project="Endline") -> tuple[int, dict]:
        (folder / "setup.json").write_text(json.dumps(setup))
        return run(f'project apply setup.json -p "{project}" {options}')

    run("project create Endline")
    return _apply


NEW = "--data survey=data.csv --yes"
ENDLINE = projects.get_project_id("Endline")


def _actions(result: dict) -> dict:
    return {(c["part"], c["item"]): c["action"] for c in result["changes"]}


def _steps() -> int:
    return duckdb_get_table(ENDLINE, "prep_log_survey", "logs").height


def _no_copies_left(folder: Path) -> bool:
    return not list((folder / "cache").glob(".apply-*"))


class TestApplyToAnEmptyProject:
    def test_without_yes_it_only_tests(self, apply, folder):
        project = folder / "cache" / ENDLINE
        apply(_setup(datasets=[], prep_steps={}, pages=[]), "")  # settle the files
        before = projects.folder_state(project)
        code, result = apply(_setup(), "--data survey=data.csv")
        assert code == 0
        assert result["applied"] is False
        assert _actions(result) == {
            ("data", "survey"): "add",
            ("prep", "survey"): "add",
            ("reports", "HFC"): "add",
        }
        assert projects.folder_state(project) == before
        assert _no_copies_left(folder)

    def test_with_yes_it_sets_everything_up(self, apply, folder):
        code, result = apply(_setup(corrections={"survey": [FIX_AGE]}), NEW)
        assert (code, result["applied"]) == (0, True), result
        assert duckdb_get_table(ENDLINE, "survey", "raw").height == 2
        prepped = duckdb_get_table(ENDLINE, "survey", "prep")
        assert prepped.columns == ["KEY", "enum", "age"]
        corrected = duckdb_get_table(ENDLINE, "survey", "corrected")
        assert corrected["age"].to_list() == [30, 20]
        assert ConfigurationService(ENDLINE).get_page_names() == ["HFC"]
        assert _no_copies_left(folder)

    def test_the_app_shows_when_the_data_was_loaded(self, apply):
        apply(_setup(), NEW)
        info = import_log.get_load_info(ENDLINE, ["survey"])["survey"]
        assert info.loaded_at is not None

    def test_an_export_sets_up_another_project_the_same(self, apply, run):
        apply(_setup(corrections={"survey": [FIX_AGE]}), NEW)
        run("project create Copy")
        run("project export -p Endline -o e.json --with-corrections")
        code, result = run(f"project apply e.json -p Copy {NEW}")
        assert code == 0, result
        run("project export -p Copy -o c.json --with-corrections")
        first, second = (json.loads(Path(f).read_text()) for f in ("e.json", "c.json"))
        for part in ("datasets", "prep_steps", "pages", "corrections"):
            assert first[part] == second[part]

    def test_a_step_that_adds_ids_works_without_the_app(self, apply):
        add_id = {
            "action": "add new column",
            "method": "uuid",
            "column_names": "row_id",
            "source_columns": [],
        }
        code, result = apply(_setup(prep_steps={"survey": [add_id]}), NEW)
        assert code == 0, result
        ids = duckdb_get_table(ENDLINE, "survey", "prep")["row_id"]
        assert ids[0] == hashlib.sha256(f"{ENDLINE}_0".encode()).hexdigest()

    def test_the_running_app_page_files_are_not_touched(self, apply, monkeypatch):
        def _touched(*args, **kwargs):
            raise AssertionError("page files are shared by every project")

        monkeypatch.setattr(ConfigurationService, "_add_page_file", _touched)
        monkeypatch.setattr(ConfigurationService, "sync_output_view_files", _touched)
        assert apply(_setup(), NEW)[0] == 0


class TestExportLeavesOutCorrections:
    @pytest.mark.parametrize(
        ("option", "kept"), [("", False), ("--with-corrections", True)]
    )
    def test_unless_asked(self, option, kept, apply, run):
        apply(_setup(corrections={"survey": [FIX_AGE]}), NEW)
        _, result = run(f"project export -p Endline -o e.json {option}")
        assert result["record_level"] is kept
        assert ("uuid:2" in Path("e.json").read_text()) is kept


class TestApplyToAProjectWithASetup:
    @pytest.fixture(autouse=True)
    def _first(self, apply):
        setup = _setup(corrections={"survey": [FIX_AGE]})
        assert apply(setup, NEW)[0] == 0

    def test_replaces_what_differs_and_keeps_the_rest(self, apply):
        # The second file drops this column, so no report may use it
        assert apply(_setup(pages=[_page(enumerator=None)]))[0] == 0
        setup = _setup(
            prep_steps={"survey": [DROP_NOTES, DROP_AGE | {"column_names": ["enum"]}]},
            pages=[_page("Second", enumerator=None)],
        )
        setup["prep_steps"]["survey"][1]["source_columns"] = ["enum"]
        code, result = apply(setup)
        assert code == 0, result
        assert _actions(result) == {
            ("data", "survey"): "keep",
            ("prep", "survey"): "replace",
            ("reports", "HFC"): "keep",
            ("reports", "Second"): "add",
            ("corrections", "survey"): "keep",
        }
        assert _steps() == 2
        # The project's own correction was replayed on the newly prepared data
        corrected = duckdb_get_table(ENDLINE, "survey", "corrected")
        assert corrected.columns == ["KEY", "age"]
        assert corrected["age"].to_list() == [30, 20]

    def test_replaced_page_keeps_its_place_and_takes_the_files_settings(self, apply):
        service = ConfigurationService(ENDLINE)
        apply(
            _setup(pages=[_page() | {"settings": {"outliers": {"sd": 3}}}, _page("B")])
        )
        code, result = apply(_setup(pages=[_page(enumerator=None)]))
        assert code == 0
        assert _actions(result)[("reports", "HFC")] == "replace"
        assert service.get_page_names() == ["HFC", "B"]
        assert service.get_configuration_by_page_name("HFC")["enumerator"] is None
        exported = project_config.export_project_config(ENDLINE, "")
        assert exported.pages[0].settings == {}

    def test_the_same_file_again_changes_nothing(self, apply, run):
        in_trash = len(run("project list --trash")[1])
        code, result = apply(_setup())
        assert (code, result["applied"]) == (0, False)
        assert set(_actions(result).values()) <= {"same", "keep"}
        assert len(run("project list --trash")[1]) == in_trash

    def test_undo_brings_back_the_exact_project(self, apply, run):
        _, result = apply(_setup(prep_steps={"survey": [DROP_NOTES, DROP_NOTES]}))
        assert "problems" in result  # the second step has nothing left to drop
        _, result = apply(_setup(pages=[_page("Second")]))
        run("project delete Endline --yes")
        code, _ = run(f"project restore {result['undo_trash_id']}")
        assert code == 0
        assert ConfigurationService(ENDLINE).get_page_names() == ["HFC"]

    def test_a_file_for_another_form_uses_this_projects_data(self, apply):
        other = {
            "alias": "survey",
            "source": "SurveyCTO",
            "server": "ipa",
            "form_id": "baseline_v1",
        }
        code, result = apply(_setup(datasets=[other]), "")
        assert code == 0
        assert result["changes"][0]["detail"] == (
            "2 rows from data.csv; the file used form baseline_v1 on ipa"
        )


class TestProblemsChangeNothing:
    @pytest.mark.parametrize(
        ("parts", "options", "part", "says"),
        [
            ({}, "", "data", "needs its file on this computer: --data survey=PATH"),
            ({}, "--data survey=gone.csv", "data", "gone.csv"),
            ({}, f"{NEW} --data other=data.csv", "data", "doesn't take --data"),
            ({}, f"{NEW} --key-file survey=k.pem", "data", "doesn't take --key-file"),
            (
                {
                    "prep_steps": {
                        "survey": [DROP_NOTES | {"source_columns": ["income"]}]
                    }
                },
                NEW,
                "prep",
                "income",
            ),
            ({"prep_steps": {"survey": [{"action": "?"}]}}, NEW, "prep", "survey"),
            ({"prep_steps": {"other": [DROP_NOTES]}}, NEW, "prep", "isn't a dataset"),
            ({"pages": [_page(team="team")]}, NEW, "reports", "no column 'team'"),
            (
                {"pages": [_page(survey_data_name="other")]},
                NEW,
                "reports",
                "isn't a dataset in the project",
            ),
            (
                {"corrections": {"survey": [FIX_AGE | {"KEY": "uuid:9"}]}},
                NEW,
                "corrections",
                "uuid:9",
            ),
            (
                {"corrections": {"survey": [{"KEY": "uuid:2", "action": "accept"}]}},
                NEW,
                "corrections",
                "ID, column, current_value",
            ),
            (
                {"missing_codes": [{"label": "Refused", "codes": -88}]},
                NEW,
                "missing codes",
                "both text",
            ),
        ],
    )
    def test_each_part(self, parts, options, part, says, apply, run, folder):
        code, result = apply(_setup(**parts), options)
        assert code == 1
        found = [p for p in result["problems"] if p["part"] == part]
        assert says in " ".join(f"{p['item']} {p['reason']}" for p in found)
        assert run("project show -p Endline")[1]["datasets"] == []
        assert run("project list --trash")[1] == []
        assert _no_copies_left(folder)

    def test_a_surveycto_server_needs_a_sign_in(self, apply):
        form = {
            "alias": "survey",
            "source": "SurveyCTO",
            "server": "ipa",
            "form_id": "baseline",
        }
        code, result = apply(_setup(datasets=[form]))
        assert code == 1
        assert "sign-in to the SurveyCTO server 'ipa'" in result["error"]

    def test_a_failed_download_is_not_counted_as_loaded(self, apply, monkeypatch):
        form = {
            "alias": "survey",
            "source": "SurveyCTO",
            "server": "ipa",
            "form_id": "baseline",
            "username": "me@example.org",
        }

        def _fails(self, form_config):
            raise ConnectionError("server is down")

        monkeypatch.setattr(project_config, "missing_credentials", lambda *a: [])
        monkeypatch.setattr(scto.SurveyCTOClient, "import_data", _fails)
        code, result = apply(_setup(datasets=[form]))
        assert code == 1
        assert "server is down" in result["error"]

    @pytest.mark.parametrize(
        ("text", "says"),
        [
            ("not json", "isn't a DataSure setup file"),
            ("[]", "isn't a DataSure setup file"),
            ('{"datasets": []}', "exported_from_project"),
            (json.dumps(_setup(bundle_version=99)), "newer version"),
        ],
    )
    def test_not_a_setup_file(self, text, says, apply, run, folder):
        (folder / "bad.json").write_text(text)
        code, result = run("project apply bad.json -p Endline --yes")
        assert code == 1
        assert says in result["error"]


def _outliers(column: str) -> dict:
    """Return the outliers rules of a report, as an export writes them."""
    rule = {
        "search_type": "exact",
        "pattern": None,
        "column_name": [column],
        "grouped_columns": False,
        "locked": True,
        "outlier_enabled": True,
        "outlier_method": "Interquartile Range (IQR)",
        "outlier_multiplier": 1.5,
        "outlier_threshold": 1,
        "hard_min": 0.0,
        "soft_min": None,
        "soft_max": 120.0,
        "hard_max": None,
    }
    return {"check_tables": {"outliers": [rule]}}


class TestTheChecksMustWork:
    @pytest.mark.parametrize(
        ("rules", "says"),
        [
            (_outliers("agee"), "no column 'agee'. Did you mean 'age'?"),
            (_outliers("enum"), "'enum' doesn't hold numbers"),
            (
                {"settings": {"duplicates": {"survey_id": "hhid"}}},
                "Duplicates settings: survey ID: 'survey' has no column 'hhid'",
            ),
        ],
    )
    def test_a_column_that_would_not_work(self, rules, says, apply, run):
        code, result = apply(_setup(pages=[_page() | rules]), NEW)
        assert code == 1
        assert says in result["problems"][0]["reason"]
        assert run("project show -p Endline")[1]["reports"] == []

    def test_rules_that_work(self, apply, run):
        assert apply(_setup(pages=[_page() | _outliers("age")]), NEW)[0] == 0
        checks = run("report show HFC -p Endline")[1]["checks"]
        assert next(c for c in checks if c["check"] == "outliers")["outstanding"]

    def test_an_unlocked_pattern_is_looked_up_in_this_data(self, apply):
        """Its saved columns are those of the form it was made on."""
        rule = {
            "search_type": "contains",
            "pattern": "ag",
            "column_name": ["age_old"],
            "locked": False,
        }
        rules = {"check_tables": {"duplicates": [rule]}}
        assert apply(_setup(pages=[_page() | rules]), NEW)[0] == 0

    def test_a_check_that_fails(self, apply, monkeypatch):
        def _fail(*_args, **_kwargs):
            raise ValueError("it broke")

        monkeypatch.setattr("datasure.checks.catalogue.missing_headline", _fail)
        code, result = apply(_setup(), NEW)
        assert code == 1
        assert "missing check" in result["problems"][0]["reason"]
        assert "it broke" in result["problems"][0]["reason"]

    def test_a_file_can_not_break_a_report_it_does_not_have(self, apply):
        other = _page("Other") | _outliers("age")
        assert apply(_setup(pages=[other]), NEW)[0] == 0
        code, result = apply(_setup(prep_steps={"survey": [DROP_AGE]}))
        assert code == 1
        assert [p["item"] for p in result["problems"]] == ["Other"]

    def test_nor_break_it_through_its_tracking_data(self, apply):
        targets = _setup()["datasets"][0] | {"alias": "targets"}
        other = _page("Other", tracking_data_name="targets") | {
            "settings": {"progress": {"tracking_target": "age"}}
        }
        setup = _setup(
            datasets=[*_setup()["datasets"], targets], prep_steps={}, pages=[other]
        )
        code, result = apply(setup, f"--data targets=data.csv {NEW}")
        assert code == 0, result
        code, result = apply(_setup(prep_steps={"targets": [DROP_AGE]}))
        assert code == 1
        assert [p["item"] for p in result["problems"]] == ["Other"]

    def test_a_report_already_broken_does_not_block_the_file(self, apply, monkeypatch):
        with monkeypatch.context() as m:
            m.setattr(project_apply, "report_problems", lambda *_: [])
            other = _page("Other") | _outliers("agee")
            assert apply(_setup(pages=[other]), NEW)[0] == 0
        assert apply(_setup(prep_steps={"survey": [DROP_AGE]}))[0] == 0


class TestApplyIsSafe:
    def test_needs_the_project_in_the_command(self, apply, run):
        run("project use Endline")
        code, result = run(f"project apply setup.json {NEW}")
        assert code == 2
        assert 'add -p "NAME"' in result["error"]

    def test_yes_is_refused_while_the_app_runs(self, apply, monkeypatch):
        app = {"pid": 1, "host": "localhost", "port": 8501}
        monkeypatch.setattr(app_server, "_list_apps", lambda: [app])
        assert apply(_setup(), "--data survey=data.csv")[0] == 0  # testing is fine
        code, result = apply(_setup(), NEW)
        assert code == 1
        assert "datasure stop" in result["error"]

    def test_a_change_made_meanwhile_is_not_lost(self, apply, folder, monkeypatch):
        compare = project_apply._compare

        def _someone_else_saves(*args):
            (folder / "cache" / ENDLINE / "settings" / "other.json").write_text("{}")
            return compare(*args)

        monkeypatch.setattr(project_apply, "_compare", _someone_else_saves)
        code, result = apply(_setup(), NEW)
        assert code == 1
        assert "changed by something else" in result["error"]
        assert (folder / "cache" / ENDLINE / "settings" / "other.json").exists()

    def test_a_failed_swap_puts_the_project_back(self, apply, run, monkeypatch):
        rename = Path.rename

        def _copy_is_stuck(self, target):
            if ".apply-" in str(self):
                raise PermissionError("stuck")
            return rename(self, target)

        monkeypatch.setattr(Path, "rename", _copy_is_stuck)
        assert apply(_setup(), NEW)[0] == 1
        assert run("project show -p Endline")[1]["datasets"] == []
        assert run("project list --trash")[1] == []

    def test_cached_corrections_of_the_real_project_are_not_used(self, apply):
        apply(_setup(), NEW)
        assert CorrectionProcessor(ENDLINE).get_correction_log("survey").is_empty()
        code, result = apply(_setup(corrections={"survey": [FIX_AGE]}))
        assert (code, _actions(result)[("corrections", "survey")]) == (0, "add")
        assert CorrectionProcessor(ENDLINE).get_correction_log("survey").height == 1


RULE = {
    "search_type": "exact",
    "pattern": None,
    "column_name": ["age"],
    "grouped_columns": False,
    "locked": True,
    "outlier_enabled": False,
    "outlier_method": None,
    "outlier_multiplier": None,
    "outlier_threshold": None,
    "hard_min": None,
    "soft_min": None,
    "soft_max": 100.0,
    "hard_max": None,
}


def _ruled(rule: dict, kind: str = "outliers") -> dict:
    return _setup(pages=[_page() | {"check_tables": {kind: [rule]}}])


class TestRules:
    @pytest.fixture(autouse=True)
    def mock_database_functions(self):
        """Use real DuckDB files instead of the conftest mocks."""

    @pytest.fixture
    def exported(self, apply, run, folder):
        """A project with one limit, and its export."""
        code, result = apply(_ruled(RULE), NEW)
        assert code == 0, result
        assert _counts(result) == {("outliers", "age"): (None, 1)}
        run("project export -p Endline -o out.json")
        return json.loads((folder / "out.json").read_text())

    def test_the_first_value_of_an_empty_setting(self, apply, exported):
        """Even if the file says the empty column holds text."""
        page = exported["pages"][0]
        page["check_table_schemas"]["outliers"]["soft_min"] = "String"
        page["check_tables"]["outliers"][0]["soft_min"] = 40
        code, result = apply(exported, "")
        assert code == 0, result
        assert _counts(result) == {("outliers", "age"): (1, 2)}

    def test_a_rule_that_stops_flagging_shows_zero(self, apply, exported):
        exported["pages"][0]["check_tables"]["outliers"][0]["soft_max"] = 300
        _, result = apply(exported, "")
        assert _counts(result) == {("outliers", "age"): (1, 0)}

    @pytest.mark.parametrize(
        ("change", "says"),
        [
            ({"soft_mn": 18}, "no setting 'soft_mn'. Did you mean 'soft_min'?"),
            ({"soft_min": "18"}, "'soft_min' can't be \"18\"; it takes a number."),
            ({"column_name": "age"}, "it takes a list of names."),
            ({"locked": 1}, "it takes true or false."),
        ],
    )
    def test_a_rule_it_cannot_read_is_a_problem(self, apply, exported, change, says):
        exported["pages"][0]["check_tables"]["outliers"][0] |= change
        code, result = apply(exported, "")
        assert code == 1
        assert says in result["error"]

    def test_a_kind_of_rule_that_does_not_exist(self, apply):
        code, result = apply(_ruled(RULE, "outlier"), NEW)
        assert code == 1
        assert "Did you mean 'outliers'?" in result["error"]


def _counts(result: dict) -> dict:
    return {(f["check"], f["column"]): (f["was"], f["now"]) for f in result["flags"]}
