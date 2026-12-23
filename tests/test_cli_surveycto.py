"""Tests for ``datasure connection`` and ``datasure dataset add scto``."""

import io
import json
import shlex
from concurrent.futures import ThreadPoolExecutor

import keyring
import polars as pl
import pytest

from datasure import cli_commands
from datasure.cli import main

# Loaded here, before any test runs: conftest fakes the DuckDB functions during
# tests, and a module first loaded then would keep the fakes.
from datasure.connectors import scto
from datasure.connectors.scto_key_check import KeyCheck
from datasure.utils import (
    import_log,
    project_config,
    projects,
    secure_credentials,
    surveycto_setup,
)
from datasure.utils.duckdb_utils import duckdb_get_table, duckdb_save_table
from datasure.utils.scto_api import SurveyCTOAPIClient, SurveyCTOAPIError

PROJECT = projects.get_project_id("Baseline")
PASSWORD = "not-a-real-password"
FORMS = [
    {"id": "households", "title": "Household survey", "encrypted": False},
    {"id": "secret", "title": "Encrypted survey", "encrypted": True},
]
ADD = "dataset add scto households -p Baseline"
CONNECT = "connection add ipa --username me@example.org --password-stdin -p Baseline"


@pytest.fixture(autouse=True)
def server(tmp_path, monkeypatch):
    """A folder with one project, a fake keyring and a fake SurveyCTO server."""
    (tmp_path / "pyproject.toml").touch()
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("DATASURE_PROJECT", raising=False)
    saved = {}
    monkeypatch.setattr(
        keyring, "set_password", lambda s, u, p: saved.update({(s, u): p})
    )
    monkeypatch.setattr(keyring, "get_password", lambda s, u: saved.get((s, u)))
    monkeypatch.setattr(keyring, "delete_password", lambda s, u: saved.pop((s, u)))
    monkeypatch.setattr(surveycto_setup, "keyring_backend_problem", lambda: None)

    def _list_forms(self):
        if self.config.password != PASSWORD:
            raise SurveyCTOAPIError("no", 401)
        return FORMS

    def _import(self, config):
        data = pl.DataFrame({"KEY": ["uuid:1", "uuid:2"]})
        duckdb_save_table(self.project_id, data, config.alias, "raw")
        return 2

    monkeypatch.setattr(SurveyCTOAPIClient, "list_forms", _list_forms)
    monkeypatch.setattr(scto.SurveyCTOClient, "import_data", _import)
    projects.create_project("Baseline")
    return saved


@pytest.fixture
def run(monkeypatch, capsys):
    def _run(line: str, typed: str = "") -> tuple[int, dict | list]:
        monkeypatch.setattr("sys.stdin", io.StringIO(typed))
        monkeypatch.setattr("sys.argv", ["datasure", *shlex.split(line), "--json"])
        with pytest.raises(SystemExit) as exit_info:
            main()
        out, err = capsys.readouterr()
        assert PASSWORD not in out + err
        return exit_info.value.code, json.loads(out or err)

    return _run


@pytest.fixture
def connected(run):
    assert run(CONNECT, f"{PASSWORD}\n")[0] == 0


def _datasets() -> list[str]:
    return import_log.dataset_aliases(PROJECT)


class TestConnection:
    def test_a_working_password_goes_to_the_keyring_only(self, run, server, tmp_path):
        code, result = run(CONNECT, f"{PASSWORD}\n")
        assert (code, result["forms"]) == (0, 2)
        assert list(server.values()) == [PASSWORD]
        for file in (tmp_path / "cache").rglob("*"):
            assert not file.is_file() or PASSWORD.encode() not in file.read_bytes()
        assert run("connection list -p Baseline")[1] == [
            {"server": "ipa", "username": "me@example.org"}
        ]

    def test_a_wrong_password_is_not_saved(self, run, server):
        code, result = run(CONNECT, "wrong\n")
        assert code == 1
        assert "didn't accept" in result["error"]
        assert not server
        assert run("connection list -p Baseline")[1] == []

    def test_an_existing_connection_is_not_replaced(self, run, connected, server):
        code, result = run(CONNECT, "another\n")
        assert code == 1
        assert "already connected" in result["error"]
        assert list(server.values()) == [PASSWORD]

    @pytest.mark.parametrize(
        ("line", "says"),
        [
            ("https://ipa.surveycto.com --username me@example.org", "myserver"),
            ("ipa --username me", "email address"),
        ],
    )
    def test_mistyped_account(self, line, says, run):
        code, result = run(f"connection add {line} -p Baseline")
        assert code == 1
        assert says in result["error"]

    def test_without_a_person_it_fails_instead_of_waiting(self, run):
        code, result = run(CONNECT.replace("--password-stdin ", ""))
        assert code == 2
        assert "--password-stdin" in result["error"]

    def test_empty_input_is_not_a_person(self, monkeypatch):
        # On Windows, isatty() is true for it, and a prompt would wait forever
        with open(cli_commands.os.devnull) as nothing:
            monkeypatch.setattr("sys.stdin", nothing)
            assert not cli_commands._person_at_terminal()

    def test_a_person_is_asked_without_showing_it(self, run, server, monkeypatch):
        monkeypatch.setattr(cli_commands, "_person_at_terminal", lambda: True)
        monkeypatch.setattr("getpass.getpass", lambda prompt: PASSWORD)
        assert run(CONNECT.replace("--password-stdin ", ""))[0] == 0
        assert list(server.values()) == [PASSWORD]

    def test_remove_needs_the_project_and_yes(self, run, connected, server):
        assert run("connection remove ipa --yes")[0] == 2
        assert run("connection remove ipa -p Baseline")[0] == 2
        assert server
        assert run("connection remove ipa -p Baseline --yes")[0] == 0
        assert not server
        assert run("connection list -p Baseline")[1] == []

    def test_a_password_that_stopped_working(self, run, connected, server):
        server.update(dict.fromkeys(server, "changed"))
        code, result = run("connection list-forms -p Baseline")
        assert code == 1
        assert "didn't accept" in result["error"]


class TestAddForm:
    def test_it_is_listed_loaded_and_dated(self, run, connected):
        code, result = run(f"{ADD} --alias survey")
        assert code == 0, result
        assert (result["dataset"], result["rows"]) == ("survey", 2)
        entry = import_log.dataset_entry(PROJECT, "survey")
        assert (entry["form_id"], entry["server"]) == ("households", "ipa")
        info = import_log.get_load_info(PROJECT, ["survey"])["survey"]
        assert info.rows == 2
        assert info.loaded_at is not None

    def test_dry_run_changes_nothing(self, run, connected):
        code, result = run(f"{ADD} -n")
        assert (code, result["added"], result["rows"]) == (0, False, None)
        assert _datasets() == []

    @pytest.mark.parametrize(
        ("line", "says"),
        [
            ("dataset add scto household", "Did you mean: households"),
            ("dataset add scto secret", "--private-key"),
            ("dataset add scto secret --private-key no.pem", "There is no file"),
            ("dataset add scto households --private-key no.pem", "isn't encrypted"),
            ("dataset add scto households --server other", "connected to: ipa"),
            ("dataset add scto households --alias '***'", "--alias"),
        ],
    )
    def test_problems_add_nothing(self, line, says, run, connected):
        code, result = run(f"{line} -p Baseline")
        assert code == 1
        assert says in result["error"]
        assert _datasets() == []

    def test_needs_a_connection(self, run):
        code, result = run(ADD)
        assert code == 1
        assert "datasure connection add" in result["error"]

    def test_several_servers_need_a_choice(self, run, connected):
        run(CONNECT.replace("add ipa", "add two"), f"{PASSWORD}\n")
        code, result = run(ADD)
        assert code == 1
        assert "--server with one of: ipa, two" in result["error"]
        assert run(f"{ADD} --server two")[0] == 0

    @pytest.mark.parametrize(
        ("outcome", "code"),
        [(KeyCheck.WRONG_KEY, 1), (KeyCheck.DECRYPTS, 0), (KeyCheck.UNTESTED, 0)],
    )
    def test_the_key_is_tried_first(
        self, outcome, code, run, connected, tmp_path, monkeypatch
    ):
        (tmp_path / "key.pem").write_text("key")
        monkeypatch.setattr(project_config, "check_private_key", lambda *args: outcome)
        line = "dataset add scto secret --private-key key.pem -p Baseline"
        got, result = run(line)
        assert got == code
        assert _datasets() == ([] if code else ["secret"])
        if outcome == KeyCheck.UNTESTED:
            assert "couldn't be tested" in result["warning"]
            assert "saved" not in result["warning"]  # untrue after a --dry-run

    @pytest.mark.parametrize("error", [ConnectionError("down"), KeyboardInterrupt()])
    def test_a_failed_download_leaves_nothing(self, error, run, connected, monkeypatch):
        def _fails(self, config):
            raise error

        monkeypatch.setattr(scto.SurveyCTOClient, "import_data", _fails)
        code, _ = run(ADD)
        assert code == (130 if isinstance(error, KeyboardInterrupt) else 1)
        assert _datasets() == []

    def test_an_existing_dataset_is_left_alone(self, run, connected):
        run(f"{ADD} --alias survey")
        code, result = run(f"{ADD} --alias Survey")
        assert code == 1
        assert "similar" in result["error"]
        assert _datasets() == ["survey"]


class TestOverlap:
    def test_datasets_added_together_are_all_kept(self):
        """The app and a command both change the list; neither may lose a row."""
        names = [f"form{i}" for i in range(6)]

        def _save(name):
            config = scto.FormConfig(alias=name, form_id=name, server="ipa")
            import_log.save_surveycto_dataset(PROJECT, config)

        with ThreadPoolExecutor(6) as pool:
            list(pool.map(_save, names))
        assert sorted(_datasets()) == names

    def test_connections_added_together_are_all_kept(self):
        servers = [f"server{i}" for i in range(6)]
        with ThreadPoolExecutor(6) as pool:
            list(
                pool.map(
                    lambda s: secure_credentials.store_scto_credentials(
                        PROJECT, "me@example.org", PASSWORD, s
                    ),
                    servers,
                )
            )
        assert sorted(surveycto_setup.connections(PROJECT)) == servers

    def test_no_delete_during_a_download(self, run, connected, monkeypatch):
        real = scto.SurveyCTOClient.import_data

        def _delete_meanwhile(self, config):
            with pytest.raises(projects.ProjectError, match="Another command"):
                projects.trash_project(PROJECT)
            return real(self, config)

        monkeypatch.setattr(scto.SurveyCTOClient, "import_data", _delete_meanwhile)
        assert run(ADD)[0] == 0
        assert duckdb_get_table(PROJECT, "households", "raw").height == 2

    def test_a_project_deleted_meanwhile_is_not_made_again(self, tmp_path):
        projects.trash_project(PROJECT)
        with (
            pytest.raises(projects.ProjectError, match="deleted"),
            projects.hold_project(PROJECT),
        ):
            pass
        assert not (tmp_path / "cache" / PROJECT).exists()
