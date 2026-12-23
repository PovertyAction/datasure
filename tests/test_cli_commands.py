"""Tests for the datasure subcommands (cli_commands.py, utils/projects.py)."""

import json
import re
import shlex
import time
from argparse import Namespace
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import ClassVar
from unittest.mock import MagicMock

import polars as pl
import pytest

from datasure import cli_commands
from datasure.cli import main
from datasure.cli_commands import COMMANDS, GROUPS, VERBS, _all_args
from datasure.connectors.local import FileConfig
from datasure.utils import (
    app_server,
    dataset_profile,  # noqa: F401
    import_log,
    projects,
    report_results,  # noqa: F401
    report_setup,
    surveycto_setup,
)

# Loaded here, before any test runs: conftest fakes the DuckDB functions during
# tests, and a module first loaded then would keep the fakes.
from datasure.utils.config_utils import ConfigurationService  # noqa: F401
from datasure.utils.duckdb_utils import duckdb_save_table
from datasure.utils.project_config import parse_project_config
from datasure.utils.project_registry import try_lock


@pytest.fixture(autouse=True)
def cache(tmp_path, monkeypatch):
    """Run every command against an empty cache in a temp folder."""
    (tmp_path / "pyproject.toml").touch()
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("DATASURE_PROJECT", raising=False)
    return tmp_path / "cache"


@pytest.fixture
def run(monkeypatch, capsys):
    """Run a command line and return (exit code, stdout, stderr)."""

    def _run(line: str) -> tuple[int, str, str]:
        monkeypatch.setattr("sys.argv", ["datasure", *shlex.split(line)])
        with pytest.raises(SystemExit) as exit_info:
            main()
        out, err = capsys.readouterr()
        return exit_info.value.code, out, err

    return _run


@pytest.fixture
def run_json(run):
    def _run(line: str):
        code, out, err = run(f"{line} --json")
        assert code == 0, err
        return json.loads(out)

    return _run


# === HELP === #


@pytest.mark.parametrize("command", COMMANDS, ids=lambda c: " ".join(c.path))
class TestEveryCommandIsExplained:
    def test_help_shows_purpose_options_and_examples(self, command, run):
        code, out, _ = run(" ".join(("help", *command.path)))
        assert code == 0
        assert command.description[:20] in out
        for arg in command.args:
            assert arg.options.get("help"), arg.flags
        for example in command.examples:
            assert example in out

    def test_help_flag_says_the_same(self, command, run):
        path = " ".join(command.path)
        assert run(f"{path} --help")[1] == run(f"help {path}")[1]

    def test_examples_parse(self, command, run, monkeypatch):
        """An example that DataSure itself would reject as mistyped is a bug."""
        monkeypatch.setattr("datasure.cli.run_command", lambda args: 0)
        for example in command.examples:
            code, _, err = run(example.removeprefix("datasure "))
            assert code == 0, err


class TestNoTwoCommandsCanBeConfused:
    """The rules in docs/CLI.md, "Names". They hold for every later command."""

    def test_each_command_exists_once(self):
        paths = [c.path for c in COMMANDS]
        assert len(paths) == len(set(paths))

    def test_a_group_name_is_never_also_a_command(self):
        assert not {c.path[0] for c in COMMANDS if len(c.path) == 1} & set(GROUPS)

    def test_only_listed_verbs(self):
        # The second word, as in "dataset add scto", or the only one
        assert {c.path[:2][-1] for c in COMMANDS} == set(VERBS)

    def test_delete_is_only_for_projects(self):
        assert [c.path for c in COMMANDS if c.path[-1] == "delete"] == [
            ("project", "delete")
        ]

    def test_deleting_needs_a_name_and_yes(self):
        for command in COMMANDS:
            if command.effect == "deletes":
                flags = [arg.flags[0] for arg in command.args]
                assert "--yes" in flags, command.path
                # A project is named in the command itself. Anything inside a
                # project needs -p, which the next test covers.
                assert "name" in flags or command.uses_project, command.path

    def test_deleting_inside_a_project_ignores_the_current_one(self, run, monkeypatch):
        run("project create Baseline")
        run("project use Baseline")
        monkeypatch.setenv("DATASURE_PROJECT", "Baseline")
        delete = Namespace(effect="deletes")
        with pytest.raises(cli_commands.UsageError, match="add -p"):
            cli_commands._selected_project(Namespace(command=delete, project=None))
        _, info = cli_commands._selected_project(
            Namespace(command=delete, project="Baseline")
        )
        assert info["name"] == "Baseline"

    def test_an_option_means_the_same_everywhere(self):
        kinds = {}
        for command in COMMANDS:
            for arg in _all_args(command):
                if arg.flags[0].startswith("-"):
                    kind = (arg.flags, arg.options.get("action"))
                    for flag in arg.flags:
                        assert kinds.setdefault(flag, kind) == kind, flag

    def test_at_most_one_unnamed_value(self):
        # Two could be typed in the wrong order, so the others are options
        for command in COMMANDS:
            unnamed = [a for a in command.args if not a.flags[0].startswith("-")]
            assert len(unnamed) <= 1, command.path

    def test_shortened_names_are_rejected(self, run):
        run("project create First")
        for line in (
            "project del First --yes",
            "proj list",
            "project delete First --y",
        ):
            assert run(line)[0] == 2

    def test_every_command_is_in_the_design_document(self):
        text = (Path(__file__).parents[1] / "docs" / "CLI.md").read_text("utf-8")
        for command in COMMANDS:
            assert f"| `{' '.join(command.path)}` | Built |" in text, command.path


class TestHelp:
    def test_overview_lists_every_command_group(self, run):
        _, out, _ = run("help")
        for command in COMMANDS:
            assert re.search(rf"^ +{command.path[0]} ", out, re.MULTILINE)

    def test_unknown_command_is_a_usage_error(self, run):
        code, _, err = run("help project explode")
        assert code == 2
        assert "no command 'project explode'" in err

    def test_commands_json_covers_every_command(self, run_json):
        listed = {row["command"] for row in run_json("commands")}
        assert listed == {" ".join(("datasure", *c.path)) for c in COMMANDS}


# === CREATE, LIST, CHOOSE === #


class TestCreateAndList:
    def test_empty_list_is_an_empty_json_list(self, run_json):
        assert run_json("project list") == []

    def test_create_registers_the_project_the_app_would(self, run_json, cache):
        row = run_json('project create "Baseline 2026"')
        assert row["id"] == projects.get_project_id("Baseline 2026")
        assert (cache / row["id"] / "settings" / "project_info.json").exists()
        assert [r["name"] for r in run_json("project list")] == ["Baseline 2026"]

    def test_create_does_not_change_the_current_project(self, run, run_json):
        run("project create First --use")
        run("project create Second")
        current = [r["name"] for r in run_json("project list") if r["current"]]
        assert current == ["First"]

    def test_existing_project_is_left_alone(self, run):
        run("project create First")
        code, _, err = run("project create First")
        assert code == 1
        assert "already exists" in err

    def test_unregistered_folder_is_not_adopted(self, run, cache):
        (cache / projects.get_project_id("First")).mkdir(parents=True)
        code, _, err = run("project create First")
        assert code == 1
        assert "isn't in the project list" in err

    @pytest.mark.parametrize("name", ["ab", "bad!name"])
    def test_bad_name(self, run, name):
        assert run(f"project create {name}")[0] == 1


class TestChoosingTheProject:
    @pytest.fixture(autouse=True)
    def _two_projects(self, run):
        run("project create First")
        run("project create Second")

    def test_none_chosen_stops_and_lists_them(self, run):
        code, out, err = run("project show")
        assert (code, out) == (2, "")
        assert "First, Second" in err

    def test_order_is_flag_then_variable_then_current(self, run_json, monkeypatch):
        run_json("project create Third")
        run_json("project use First")
        assert run_json("project show")["name"] == "First"
        monkeypatch.setenv("DATASURE_PROJECT", "Second")
        assert run_json("project show")["name"] == "Second"
        assert run_json("project show -p Third")["name"] == "Third"
        assert run_json("-p Third project show")["name"] == "Third"

    def test_name_ignores_case_and_id_works(self, run_json):
        assert run_json("project show -p first")["name"] == "First"
        project_id = projects.get_project_id("First")
        assert run_json(f"project show -p {project_id}")["name"] == "First"

    def test_ambiguous_name_stops(self, run):
        # Can't be created any more, but older projects may differ only by case
        projects.save_project("FIRST", projects.get_project_id("FIRST"))
        code, _, err = run("project show -p first")
        assert code == 1
        assert "matches several projects" in err
        assert run("project show -p First")[0] == 0

    @pytest.mark.parametrize(
        "line",
        [
            "-p First project delete Second --yes",
            "-p First",
            "--port 9000 project list",
            "--host x open",
            "project list --tras",
        ],
    )
    def test_options_that_would_be_ignored_are_rejected(self, run, run_json, line):
        assert run(line)[0] == 2
        assert len(run_json("project list")) == 2

    def test_json_error(self, run):
        code, out, err = run("project show -p Nope --json")
        assert (code, out) == (1, "")
        assert "No project named 'Nope'" in json.loads(err)["error"]


# === DELETE AND RESTORE === #


class TestDeleteAndRestore:
    def test_needs_yes(self, run, run_json):
        run("project create First")
        code, _, err = run("project delete First")
        assert code == 2
        assert "Nothing was changed" in err
        assert len(run_json("project list")) == 1

    def test_only_the_named_project_goes_and_comes_back(self, run_json, cache):
        kept = run_json("project create Second --use")
        gone = run_json("project create First")
        data = cache / gone["id"] / "data" / "raw.duckdb"
        data.write_text("rows")
        before = projects.load_projects()

        run_json("project delete First --yes")
        assert not data.exists()
        assert [r["id"] for r in run_json("project list")] == [kept["id"]]

        run_json("project restore First")
        assert data.read_text() == "rows"
        assert projects.load_projects() == before
        assert run_json("project list --trash") == []

    def test_deleting_the_current_project_clears_it(self, run):
        run("project create First --use")
        run("project delete First --yes")
        assert run("project show")[0] == 2

    def test_restore_never_overwrites(self, run):
        run("project create First")
        run("project delete First --yes")
        run("project create First")
        code, _, err = run("project restore First")
        assert code == 1
        assert "already exists" in err

    def test_deleted_twice_needs_the_trash_id(self, run, run_json):
        for _ in range(2):
            run("project create First")
            run("project delete First --yes")
        assert run("project restore First")[0] == 1
        newest = run_json("project list --trash")[0]["trash_id"]
        assert run(f"project restore {newest}")[0] == 0

    def test_refused_while_the_app_runs(self, run, run_json, monkeypatch):
        run("project create First")
        app = {"pid": 1, "host": "localhost", "port": 8501}
        monkeypatch.setattr(app_server, "_list_apps", lambda: [app])
        code, _, err = run("project delete First --yes")
        assert code == 1
        assert "datasure stop" in err
        assert len(run_json("project list")) == 1

    def test_folder_in_use_changes_nothing(self, run, run_json, monkeypatch):
        run("project create First")

        def _locked(self, target):
            raise PermissionError("in use")

        monkeypatch.setattr(Path, "rename", _locked)
        code, _, err = run("project delete First --yes")
        assert code == 1
        assert "nothing was changed" in err
        folder = projects.get_cache_path(projects.get_project_id("First"))
        assert sorted(p.name for p in folder.iterdir()) == ["data", "settings"]
        assert len(run_json("project list")) == 1

    def test_read_only_project_is_refused(self, run, cache):
        run("project create First")
        marker = cache / projects.get_project_id("First") / "settings" / ".readonly"
        marker.touch()
        assert run("project delete First --yes")[0] == 1


# === COMMANDS THAT OVERLAP === #


def _all_at_once(action, times: int = 4) -> list:
    """Run ``action`` in several threads; return each result or error."""

    def _attempt(_):
        try:
            return action()
        except projects.ProjectError as e:
            return e

    with ThreadPoolExecutor(times) as pool:
        return list(pool.map(_attempt, range(times)))


class TestOverlap:
    def test_one_create_wins(self):
        results = _all_at_once(lambda: projects.create_project("First"))
        assert sum(isinstance(r, str) for r in results) == 1

    def test_deleting_a_project_that_just_went(self):
        with pytest.raises(projects.ProjectError, match="already deleted"):
            projects.trash_project("abcd1234")

    def test_one_restore_wins(self, run):
        run("project create First")
        run("project delete First --yes")
        results = _all_at_once(lambda: projects.restore_project("First"))
        assert sum(isinstance(r, tuple) for r in results) == 1

    def test_an_app_cannot_start_during_a_delete(self):
        with ThreadPoolExecutor(1) as pool:
            with app_server.no_app_running() as safe:
                assert safe
                starting = pool.submit(app_server.register_app, "localhost", 8600)
                time.sleep(0.3)
                assert app_server._list_apps() == []
            starting.result(timeout=15)
        assert len(app_server.running_apps()) == 1
        app_server._held_lock.close()

    def test_two_starts_share_one_app(self, monkeypatch):
        launched = []

        def _launch(port):
            launched.append(port)
            return MagicMock(poll=lambda: None)

        monkeypatch.setattr(app_server, "_launch", _launch)
        monkeypatch.setattr(app_server, "_port_is_free", lambda port: True)
        monkeypatch.setattr(app_server, "_is_ready", lambda app: True)
        monkeypatch.setattr(
            app_server,
            "running_apps",
            lambda: [{"pid": 1, "host": "localhost", "port": p} for p in launched],
        )
        results = _all_at_once(lambda: app_server.find_or_start_app(None), 2)
        assert launched == [8501]
        assert sorted(started for _, started in results) == [False, True]


# === MISTAKES THE REVIEW FOUND === #


class TestReviewFindings:
    def test_repeating_a_delete_never_takes_a_similar_name(self, run, run_json):
        for name in ("First", "FIRST"):
            projects.save_project(name, projects.get_project_id(name))
        assert run("project delete FIRST --yes")[0] == 0
        code, _, err = run("project delete FIRST --yes")
        assert code == 1
        assert "exactly 'FIRST'" in err
        assert [r["name"] for r in run_json("project list")] == ["First"]

    @pytest.mark.parametrize("name", ["first", "FIRST", "' First'", "'First '"])
    def test_lookalike_names_cannot_be_created(self, run, name):
        run("project create First")
        assert run(f"project create {name}")[0] == 1

    def test_empty_project_is_never_the_current_one(self, run, monkeypatch):
        run("project create First --use")
        assert run('project show -p ""')[0] == 2
        assert run('-p "" project show')[0] == 2
        monkeypatch.setenv("DATASURE_PROJECT", "")
        assert run("project show")[0] == 2

    def test_two_different_projects_in_one_command(self, run):
        run("project create First")
        run("project create Second")
        assert run("-p First project show -p Second")[0] == 2
        assert run("-p First project show -p First")[0] == 0

    def test_interrupted_delete_can_be_undone_or_finished(self, run, monkeypatch):
        def _interrupted(mutate):
            raise OSError("disk full")

        for retry in ("project restore First", "project delete First --yes"):
            run("project create First")
            with monkeypatch.context() as m:
                m.setattr(projects, "update_projects", _interrupted)
                assert run("project delete First --yes")[0] == 1
            assert "interrupted" in run("project show -p First")[2]
            assert run(retry)[0] == 0
            projects_left = "First" in run("project list")[1]
            assert projects_left == ("restore" in retry)
            if projects_left:
                run("project delete First --yes")
        assert len(projects.list_trash()) == 2

    @pytest.mark.parametrize("line", ["project list", "project create Second"])
    def test_damaged_project_list_stops(self, run, cache, line):
        run("project create First")
        (cache / "projects.json").write_text('{"abc')
        code, _, err = run(line)
        assert code == 1
        assert "damaged" in err
        assert (cache / "projects.json").read_text() == '{"abc'

    def test_damaged_current_project(self, run, cache):
        run("project create First")
        (cache / "cli.json").write_text("")
        code, _, err = run("project show")
        assert code == 1
        assert "project use" in err
        assert run("project use First")[0] == 0

    @pytest.mark.parametrize("line", ["open --port -5", "--port 99999 open"])
    def test_impossible_port(self, run, line):
        run("project create First --use")
        assert run(line)[0] == 2

    def test_variable_that_wins_over_use_is_mentioned(self, run, monkeypatch):
        run("project create First")
        monkeypatch.setenv("DATASURE_PROJECT", "First")
        for line in ("create Second --use", "use Second", "list"):
            assert "uses 'First' instead" in run(f"project {line}")[1]

    def test_a_delete_inside_a_project_needs_p(self, run):
        """For later commands such as `dataset remove`: the current project won't do."""
        run("project create First --use")
        args = Namespace(command=MagicMock(effect="deletes"), project=None)
        with pytest.raises(cli_commands.UsageError, match="-p"):
            cli_commands._selected_project(args)
        args.project = "First"
        assert cli_commands._selected_project(args)[1]["name"] == "First"

    @pytest.mark.parametrize(
        ("typed", "suggested"),
        [("projects list", "project"), ("project delte First", "delete")],
    )
    def test_typo_is_suggested_not_run(self, run, typed, suggested):
        code, out, err = run(typed)
        assert (code, out) == (2, "")
        assert f"Did you mean '{suggested}'?" in err

    def test_unexpected_error_keeps_the_details(self, run, monkeypatch, cache):
        def _bug():
            raise ZeroDivisionError("oops")

        monkeypatch.setattr(projects, "load_projects", _bug)
        code, _, err = run("project list")
        assert code == 1
        assert "report it at https://github.com" in err
        assert "oops" in (cache / "cli-error.log").read_text()

    # === SHOW, EXPORT, OPEN === #

    def test_interrupted_restore_can_be_finished(self, run, run_json, monkeypatch):
        run("project create First")
        run("project delete First --yes")

        def _stops(*args):
            raise OSError("stopped here")

        with monkeypatch.context() as m:
            m.setattr(Path, "rename", _stops)
            assert run("project restore First")[0] == 1
        assert run("project restore First")[0] == 0
        assert run_json("project show -p First")["name"] == "First"
        assert run_json("project list --trash") == []

    def test_open_stops_if_the_project_went_meanwhile(self, run, monkeypatch):
        run("project create First")

        def _start(port):
            projects.trash_project(projects.get_project_id("First"))
            return {"pid": 1, "host": "localhost", "port": 8501}, True

        opened, stopped = [], []
        monkeypatch.setattr("webbrowser.open", opened.append)
        monkeypatch.setattr(app_server, "find_or_start_app", _start)
        monkeypatch.setattr(app_server, "stop_app", stopped.append)
        assert run("open -p First")[0] == 1
        assert opened == []
        assert [app["port"] for app in stopped] == [8501]

    def test_clearing_keeps_a_newer_choice(self, run, run_json):
        run("project create First --use")
        run("project create Second --use")
        cli_commands._clear_current(projects.get_project_id("First"))
        assert run_json("project show")["name"] == "Second"

    def test_clearing_holds_the_lock_while_it_checks(self, run, cache, monkeypatch):
        run("project create First --use")
        read, others = cli_commands._read_current, []

        def _read(path):
            others.append(try_lock(cache / "cli.json.lock"))
            return read(path)

        monkeypatch.setattr(cli_commands, "_read_current", _read)
        cli_commands._clear_current(projects.get_project_id("First"))
        assert others == [None]  # another command would have had to wait

    def test_project_list_of_the_wrong_kind_is_damaged(self, run, cache):
        run("project create First")
        (cache / "projects.json").write_text("[]")
        code, _, err = run("project list")
        assert code == 1
        assert "damaged" in err

    def test_help_works_with_a_damaged_project_list(self, run, cache):
        run("project create First")
        (cache / "projects.json").write_text("{")
        assert run("help")[0] == 0
        assert run("commands")[0] == 0
        assert run("stop")[0] == 0


PROJECT_FIELDS = {"name", "id", "created_at", "last_used", "folder"}
REPORT_FIELDS = {"name", "id", "report", "fields", "overrides"}
CHECK_FIELDS = {"check", "state", "value", "detail", "outstanding", "resolved"}


class TestJsonIsAContract:
    """Scripts depend on these names: add new ones, never rename or remove one."""

    @pytest.mark.parametrize(
        ("line", "fields"),
        [
            ("project list", PROJECT_FIELDS | {"current"}),
            ("project list --trash", {"name", "id", "trash_id"}),
            ("project create Third", {"name", "id", "folder", "current"}),
            ("project use First", PROJECT_FIELDS | {"overridden_by"}),
            ("project show -p First", PROJECT_FIELDS | {"datasets", "reports"}),
            ("project export -p First", {"name", "id", "file", "record_level"}),
            (
                "project delete First --yes",
                {"name", "id", "trash_folder", "passwords_kept"},
            ),
            ("project restore Gone", PROJECT_FIELDS),
            (
                "project apply first.json -p First",
                {
                    "name",
                    "id",
                    "file",
                    "applied",
                    "changes",
                    "flags",
                    "undo_trash_id",
                    "warning",
                },
            ),
            (
                "connection add other --username me@example.org -p First",
                {"name", "id", "server", "username", "forms"},
            ),
            ("connection list -p First", {"server", "username"}),
            ("connection list-forms -p First", {"form_id", "title", "encrypted"}),
            (
                "connection remove ipa -p First --yes",
                {"name", "id", "server", "username"},
            ),
            (
                "dataset add scto baseline -p First",
                {
                    "name",
                    "id",
                    "dataset",
                    "server",
                    "form_id",
                    "title",
                    "encrypted",
                    "added",
                    "rows",
                    "warning",
                },
            ),
            (
                "dataset show survey -p First",
                {
                    "name",
                    "id",
                    "dataset",
                    "rows",
                    "dictionary",
                    "reports",
                    "missing_codes",
                    "columns",
                },
            ),
            ("report list -p First", {"report", "survey", "backcheck", "tracking"}),
            ("report show HFC -p First", REPORT_FIELDS | {"checks", "column_problems"}),
            (
                "report show HFC --check duplicates -p First",
                {"name", "id", "report", "records"} | CHECK_FIELDS,
            ),
            (
                "report add New --survey survey --key KEY -p First",
                REPORT_FIELDS | {"added"},
            ),
            (
                "report edit HFC --target 5 -p First",
                REPORT_FIELDS | {"changes", "changed"},
            ),
            ("report remove HFC -p First --yes", {"name", "id", "report"}),
            ("open -p First", {"name", "id", "url", "started"}),
            ("stop", {"stopped", "port"}),
            (
                "commands",
                {
                    "command",
                    "summary",
                    "description",
                    "effect",
                    "uses_project",
                    "options",
                    "examples",
                },
            ),
            ("help", {"help"}),
        ],
    )
    def test_fields(self, line, fields, run, run_json, monkeypatch):
        run("project create First")
        run("project create Gone")
        run("project delete Gone --yes")
        run("project export -p First -o first.json")
        app = {"pid": 1, "host": "localhost", "port": 8501}
        monkeypatch.setattr("webbrowser.open", lambda url: True)
        monkeypatch.setattr(app_server, "find_or_start_app", lambda port: (app, True))
        self._fake_surveycto(monkeypatch)
        if line.startswith(("report", "dataset show")):
            self._add_a_report()
        result = run_json(line)
        for row in result if isinstance(result, list) else [result]:
            assert set(row) == fields

    def test_report_fields(self, run, run_json):
        run("project create First")
        self._add_a_report()
        assert set(run_json("report show HFC -p First")["fields"]) == {
            "survey",
            "key",
            "id",
            "date",
            "enumerator",
            "team",
            "form_version",
            "duration",
            "target",
            "backcheck",
            "backcheck_date",
            "backchecker",
            "backchecker_team",
            "backcheck_target",
            "tracking",
        }

    def test_dataset_column_fields(self, run, run_json):
        run("project create First")
        self._add_a_report()
        columns = run_json("dataset show survey -p First")["columns"]
        assert [set(c) for c in columns] == [
            {
                "column",
                "label",
                "type",
                "choices",
                "required",
                "asked_when",
                "constraint",
                "may_identify",
                "asked",
                "blank_when_asked",
                "holds",
                "answered",
                "blank",
                "different_values",
                "mean",
                "std",
                "min",
                "q1",
                "median",
                "q3",
                "max",
            }
        ]

    def test_check_fields(self, run, run_json):
        run("project create First")
        self._add_a_report()
        checks = run_json("report show HFC -p First")["checks"]
        assert all(set(check) == CHECK_FIELDS for check in checks)

    def test_column_problem_fields(self, run, run_json):
        run("project create First")
        self._add_a_report()
        data = pl.DataFrame({"KEY": ["a"]})
        project_id = projects.get_project_id("First")
        duckdb_save_table(project_id, data.rename({"KEY": "K"}), "survey", "raw")
        problems = run_json("report show HFC -p First")["column_problems"]
        assert [set(p) for p in problems] == [
            {"used_by", "dataset", "column", "reason"}
        ]

    def test_record_fields(self, run, run_json):
        run("project create First")
        self._add_a_report()
        data = pl.DataFrame({"KEY": ["a"], "empty": pl.Series([None], dtype=pl.String)})
        duckdb_save_table(projects.get_project_id("First"), data, "survey", "raw")
        records = run_json("report show HFC --check missing -p First")["records"]
        assert [set(r) for r in records] == [
            {"key", "id", "enumerator", "column", "value", "reason"}
        ]

    @staticmethod
    def _add_a_report():
        """Give the project First a dataset and a report on it."""
        project_id = projects.get_project_id("First")
        Path("survey.csv").write_text("KEY\na\n")
        import_log.save_local_dataset(
            project_id,
            FileConfig(alias="survey", filename=str(Path("survey.csv").resolve())),
        )
        duckdb_save_table(project_id, pl.DataFrame({"KEY": ["a"]}), "survey", "raw")
        values = {"survey_data_name": "survey", "survey_key": "KEY"}
        report_setup.add_report(project_id, "HFC", values, dry_run=False)

    @staticmethod
    def _fake_surveycto(monkeypatch):
        """Connect every project to one server with one form."""
        form = {"form_id": "baseline", "title": "Baseline", "encrypted": False}
        fakes = {
            "connections": lambda pid: {"ipa": "me@example.org"},
            "check_new_connection": lambda *args: None,
            "add_connection": lambda *args: 1,
            "remove_connection": lambda *args: None,
            "list_forms": lambda *args: [form],
            "_load_new_form": lambda *args: (2, None),
        }
        for name, fake in fakes.items():
            monkeypatch.setattr(surveycto_setup, name, fake)
        monkeypatch.setattr(cli_commands, "_read_password", lambda args: "x")

    def test_every_command_is_covered(self):
        marks = type(self).test_fields.pytestmark
        lines = [case[0] for mark in marks for case in mark.args[1]]
        for command in COMMANDS:
            path = " ".join(command.path)
            assert any(f"{line} ".startswith(f"{path} ") for line in lines), path

    def test_errors(self, run):
        code, out, err = run("project show -p Nothing --json")
        assert (code, out) == (1, "")
        assert set(json.loads(err)) == {"error"}


class TestShowAndExport:
    def test_show_empty_project(self, run, run_json):
        run("project create First --use")
        row = run_json("project show")
        assert (row["datasets"], row["reports"]) == ([], [])

    def test_export_writes_a_file_datasure_reads(self, run, tmp_path):
        run("project create First --use")
        assert run("project export -o out.json")[0] == 0
        bundle = parse_project_config((tmp_path / "out.json").read_bytes())
        assert bundle.exported_from_project == "First"

    def test_export_does_not_overwrite(self, run, tmp_path):
        run("project create First --use")
        (tmp_path / "out.json").write_text("mine")
        assert run("project export -o out.json")[0] == 1
        assert (tmp_path / "out.json").read_text() == "mine"
        assert run("project export -o out.json --force")[0] == 0


class TestOpen:
    APP: ClassVar = {"pid": 1, "host": "localhost", "port": 8501}

    @pytest.fixture(autouse=True)
    def _app(self, run, monkeypatch):
        run("project create First --use")
        self.opened, self.asked = [], []
        monkeypatch.setattr("webbrowser.open", self.opened.append)

        def _find_or_start(port):
            self.asked.append(port)
            return self.APP, True

        monkeypatch.setattr(app_server, "find_or_start_app", _find_or_start)

    def test_opens_the_page(self, run_json):
        row = run_json("open --page prep")
        project_id = projects.get_project_id("First")
        url = f"http://localhost:8501/prep_view?project={project_id}"
        assert (row["url"], row["started"]) == (url, True)
        assert self.opened == [url]

    def test_no_browser(self, run):
        run("open --no-browser")
        assert self.opened == []

    @pytest.mark.parametrize("line", ["open --port 9000", "--port 9000 open"])
    def test_port_on_either_side(self, run, line):
        run(line)
        assert self.asked == [9000]


class TestRunningApps:
    def test_nothing_running(self, run_json):
        assert app_server.running_apps() == []
        assert run_json("stop") == {"stopped": False, "port": None}

    def test_registered_app_is_found_until_it_ends(self, cache):
        app_server.register_app("0.0.0.0", 8600)
        app = app_server.running_apps()[0]
        assert app_server.app_url(app) == "http://localhost:8600"
        app_server._held_lock.close()
        assert app_server.running_apps() == []
        assert list((cache / "apps").iterdir()) == []

    def test_a_running_app_is_reused_but_not_moved(self, monkeypatch):
        app = {"pid": 1, "host": "localhost", "port": 8501}
        monkeypatch.setattr(app_server, "running_apps", lambda: [app])
        assert app_server.find_or_start_app(None) == (app, False)
        with pytest.raises(RuntimeError, match="already running"):
            app_server.find_or_start_app(9000)

    def test_stop_asks_which_of_several(self, run, monkeypatch):
        apps = [{"pid": i, "host": "localhost", "port": 8500 + i} for i in (1, 2)]
        stopped = []
        monkeypatch.setattr(app_server, "running_apps", lambda: apps)
        monkeypatch.setattr(app_server, "stop_app", stopped.append)
        code, _, err = run("stop")
        assert code == 2
        assert "8501, 8502" in err
        assert stopped == []
        run("stop --port 8502")
        assert stopped == [apps[1]]
