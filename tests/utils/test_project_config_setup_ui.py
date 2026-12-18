"""AppTest tests for the configuration setup step (issue #513).

The seam is ``render_config_resolution_and_apply``: what the person sees and
can do between loading a configuration file and applying it.
"""

import pytest
from streamlit.testing.v1 import AppTest

from datasure.models.schemas import ImportSourceEntry, ProjectConfigBundle
from datasure.utils import project_config

PROJECT = "setup_ui_project"


def _setup_app(project_id: str, bundle_json: str) -> None:
    import streamlit as st

    from datasure.models.schemas import ProjectConfigBundle
    from datasure.utils.project_config import render_config_resolution_and_apply

    # The step always runs inside a dialog, which is a fragment.
    @st.fragment
    def _dialog_body() -> None:
        render_config_resolution_and_apply(
            project_id,
            ProjectConfigBundle.model_validate_json(bundle_json),
            lambda: None,
        )

    _dialog_body()


def _bundle(*datasets: ImportSourceEntry) -> ProjectConfigBundle:
    return ProjectConfigBundle(
        bundle_version=2,
        exported_from_project="ACME Endline 2026",
        exported_at="2026-08-28T10:15:00",
        datasets=list(datasets),
    )


def _scto(alias: str, server: str, **extra) -> ImportSourceEntry:
    return ImportSourceEntry(
        alias=alias, source="SurveyCTO", server=server, form_id=f"{alias}_v1", **extra
    )


@pytest.fixture
def signed_in(monkeypatch):
    """Servers the project has saved credentials for; starts with none."""
    servers: dict[str, str] = {}
    monkeypatch.setattr(
        project_config,
        "list_stored_credentials",
        lambda _pid: {
            "credentials": {
                f"scto_{s}": {"server": s, "username": u} for s, u in servers.items()
            }
        },
    )
    return servers


@pytest.fixture(autouse=True)
def server_forms(monkeypatch):
    """Forms each server lists, as ``(form_id, title, encrypted)``."""
    forms: dict[str, list[tuple[str, str, bool]]] = {}
    monkeypatch.setattr(
        project_config,
        "list_saved_server_forms",
        lambda _pid, server, _user: forms.get(server, []),
    )
    return forms


def _open(bundle: ProjectConfigBundle) -> AppTest:
    return AppTest.from_function(
        _setup_app, args=(PROJECT, bundle.model_dump_json()), default_timeout=30
    ).run()


class TestSignIn:
    def test_two_servers_each_get_a_sign_in_form_naming_the_server(self, signed_in):
        at = _open(_bundle(_scto("household", "acme"), _scto("roster", "beta")))

        assert not at.exception
        server_fields = [t for t in at.text_input if t.label.startswith("Server")]
        assert [t.value for t in server_fields] == ["acme", "beta"]


def _import_button(at: AppTest):
    return next(b for b in at.button if b.label == "Import, Prep & Configure")


def _key_input(at: AppTest, alias: str):
    return next(t for t in at.text_input if t.key == f"cfg_private_key_{alias}")


class TestRequiredKey:
    def test_flagged_dataset_asks_for_its_key_once_its_server_is_signed_in(
        self, signed_in
    ):
        bundle = _bundle(_scto("household", "acme", encrypted=True))
        assert not any(
            t.key == "cfg_private_key_household" for t in _open(bundle).text_input
        )

        signed_in["acme"] = "k@example.com"
        at = _open(bundle)

        assert not at.exception
        assert _key_input(at, "household").label == "Private key file"
        assert _import_button(at).disabled
        assert any("household" in c.value for c in at.caption)

    def test_a_pem_file_unblocks_import_and_another_file_does_not(
        self, signed_in, tmp_path
    ):
        signed_in["acme"] = "k@example.com"
        at = _open(_bundle(_scto("household", "acme", encrypted=True)))
        not_pem = tmp_path / "key.txt"
        not_pem.write_text("x")
        pem = tmp_path / "hh_PRIVATEKEY.pem"
        pem.write_text("x")

        _key_input(at, "household").set_value(str(not_pem)).run()
        assert _import_button(at).disabled
        assert any(".pem" in e.value for e in at.error)

        _key_input(at, "household").set_value(str(pem)).run()
        assert not _import_button(at).disabled


class TestOptionalKey:
    def test_unflagged_form_the_server_marks_encrypted_gets_an_optional_key(
        self, signed_in, server_forms
    ):
        signed_in["acme"] = "k@example.com"
        server_forms["acme"] = [("household_v1", "Household", True)]

        at = _open(_bundle(_scto("household", "acme")))

        assert not at.exception
        assert _key_input(at, "household").label == "Private key file (optional)"
        assert any("only published fields" in w.value for w in at.warning)
        assert not _import_button(at).disabled

    def test_unflagged_unencrypted_form_gets_no_key_input(
        self, signed_in, server_forms
    ):
        signed_in["acme"] = "k@example.com"
        server_forms["acme"] = [("household_v1", "Household", False)]

        at = _open(_bundle(_scto("household", "acme")))

        assert not any(t.key == "cfg_private_key_household" for t in at.text_input)


def _save_to_input(at: AppTest, alias: str):
    return next(t for t in at.text_input if t.key == f"cfg_save_to_{alias}")


class TestSaveTo:
    def test_blank_is_fine_and_a_path_in_a_missing_folder_blocks_import(
        self, signed_in, tmp_path
    ):
        signed_in["acme"] = "k@example.com"
        at = _open(_bundle(_scto("household", "acme")))
        assert not _import_button(at).disabled

        _save_to_input(at, "household").set_value(
            str(tmp_path / "missing" / "hh.csv")
        ).run()
        assert _import_button(at).disabled
        assert any("folder" in e.value for e in at.error)

        _save_to_input(at, "household").set_value(str(tmp_path / "hh.csv")).run()
        assert not _import_button(at).disabled


# An encrypted form: `age` is publishable, `name` is encrypted.
_FORM_XML = b"""<h:html xmlns="http://www.w3.org/2002/xforms"
 xmlns:h="http://www.w3.org/1999/xhtml"><h:head><model>
<instance><household_v1 id="household_v1"><age/><name/></household_v1></instance>
<submission base64RsaPublicKey="abc"/>
<bind nodeset="/household_v1/age" type="int" publishable="true()"/>
<bind nodeset="/household_v1/name" type="string"/>
</model></h:head><h:body/></h:html>"""

# Stand-ins for key files: the fake server only compares their text.
RIGHT_KEY = "right-key-text"


class _FakeServer:
    """SurveyCTO as the #513 probe found it: a wrong key returns no rows."""

    def __init__(self, rows: list[dict]):
        self.rows = rows
        self.requests: list[tuple[int, bool]] = []
        self.closed = 0

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        self.closed += 1

    def download_form_xml(self, form_id):
        return _FORM_XML

    def download_form_data_json(self, form_id, params=None, private_key=None):
        self.requests.append((params["date"], private_key is not None))
        if private_key is None:
            return [{**r, "name": ""} for r in self.rows]
        return self.rows if private_key == RIGHT_KEY else []


@pytest.fixture(autouse=True)
def storage(monkeypatch):
    """The project's tables, kept in memory."""
    import polars as pl

    tables: dict[str, pl.DataFrame] = {}
    monkeypatch.setattr(
        project_config,
        "duckdb_get_table",
        lambda _pid, alias, db_name: tables.get(alias, pl.DataFrame()),
    )
    monkeypatch.setattr(
        project_config,
        "duckdb_save_table",
        lambda _pid, df, alias, db_name: tables.__setitem__(alias, df),
    )
    monkeypatch.setattr(project_config, "ConfigurationService", lambda _pid: _NoPages())
    return tables


class _NoPages:
    def page_name_clash(self, _name):
        return None

    def sync_output_view_files(self):
        return None


@pytest.fixture(autouse=True)
def app_scoped_reruns(monkeypatch):
    """AppTest runs a click as an app rerun, where a fragment rerun is refused."""
    import streamlit as st

    rerun = st.rerun
    monkeypatch.setattr(st, "rerun", lambda scope="app": rerun())


@pytest.fixture
def server(monkeypatch):
    """The SurveyCTO server, and the forms each apply downloaded."""
    fake = _FakeServer([{"KEY": "uuid:1", "age": "3", "name": "Ama"}])
    monkeypatch.setattr(project_config, "saved_api_client", lambda *_a: fake)
    fake.downloaded = []
    monkeypatch.setattr(
        project_config,
        "download_forms",
        lambda _pid, configs: fake.downloaded.extend(configs),
    )
    return fake


def _key_file(tmp_path, text: str = RIGHT_KEY):
    path = tmp_path / "hh_PRIVATEKEY.pem"
    path.write_text(text)
    return path


class TestApply:
    def test_the_key_and_save_to_paths_reach_the_import_row_and_the_download(
        self, signed_in, storage, server, tmp_path
    ):
        signed_in["acme"] = "k@example.com"
        key = _key_file(tmp_path)
        at = _open(_bundle(_scto("household", "acme", encrypted=True)))
        _key_input(at, "household").set_value(str(key))
        _save_to_input(at, "household").set_value(str(tmp_path / "hh.csv")).run()

        _import_button(at).click().run()

        assert not at.exception
        row = storage["import_log"].row(0, named=True)
        assert row["private_key"] == str(key)
        assert row["save_to"] == str(tmp_path / "hh.csv")
        (downloaded,) = server.downloaded
        assert downloaded.private_key == str(key)
        assert downloaded.save_to == str(tmp_path / "hh.csv")
        assert server.closed == 1

    def test_a_flagged_dataset_without_a_key_is_refused_by_apply_itself(
        self, storage, server
    ):
        bundle = _bundle(_scto("household", "acme", encrypted=True))

        result = project_config.apply_project_config("p1", bundle, {})

        assert [f.step for f in result.key_failures] == ["household"]
        assert "needs its private key" in result.key_failures[0].reason
        assert storage == {}
        assert server.downloaded == []

    def test_a_wrong_key_stops_before_anything_is_written_and_names_the_dataset(
        self, signed_in, storage, server, tmp_path
    ):
        signed_in["acme"] = "k@example.com"
        wrong = _key_file(tmp_path, "wrong-key-text")
        at = _open(
            _bundle(
                _scto("household", "acme", encrypted=True),
                _scto("roster", "acme"),
            )
        )
        _key_input(at, "household").set_value(str(wrong)).run()

        _import_button(at).click().run()

        assert not at.exception
        assert storage == {}
        assert server.downloaded == []
        assert any(
            "household" in e.value and "doesn't decrypt" in e.value for e in at.error
        )
        assert _key_input(at, "household").value == str(wrong)

    def test_a_form_without_submissions_keeps_the_key_with_a_note(
        self, signed_in, storage, server, tmp_path
    ):
        signed_in["acme"] = "k@example.com"
        server.rows = []
        key = _key_file(tmp_path)
        at = _open(_bundle(_scto("household", "acme", encrypted=True)))
        _key_input(at, "household").set_value(str(key)).run()

        _import_button(at).click().run()

        assert not at.exception
        assert storage["import_log"]["private_key"].to_list() == [str(key)]
        assert any("couldn't be tested" in i.value for i in at.info)


class TestUpdateFromConfiguration:
    def test_only_the_datasets_it_adds_ask_for_a_key(self, signed_in, storage):
        import polars as pl

        signed_in["acme"] = "k@example.com"
        storage["import_log"] = pl.DataFrame(
            {"alias": ["household"], "source": ["SurveyCTO"]}
        )

        at = _open(
            _bundle(
                _scto("household", "acme", encrypted=True),
                _scto("roster", "acme", encrypted=True),
            )
        )

        keys = [t.key for t in at.text_input if t.key.startswith("cfg_private_key_")]
        assert keys == ["cfg_private_key_roster"]
        assert any(c.value.endswith("needed for: roster.") for c in at.caption)

    def test_sign_in_is_asked_only_for_servers_of_datasets_it_adds(
        self, signed_in, storage
    ):
        import polars as pl

        signed_in["acme"] = "k@example.com"
        storage["import_log"] = pl.DataFrame(
            {"alias": ["household"], "source": ["SurveyCTO"]}
        )

        at = _open(_bundle(_scto("household", "beta"), _scto("roster", "acme")))

        assert not [t for t in at.text_input if t.label.startswith("Server")]
        assert not _import_button(at).disabled


class TestSparseSubmissions:
    def test_keyed_rows_with_blank_encrypted_fields_are_not_a_wrong_key(
        self, signed_in, storage, server, tmp_path
    ):
        signed_in["acme"] = "k@example.com"
        server.rows = [{"KEY": "uuid:1", "age": "3", "name": ""}]
        key = _key_file(tmp_path)
        at = _open(_bundle(_scto("household", "acme", encrypted=True)))
        _key_input(at, "household").set_value(str(key)).run()

        _import_button(at).click().run()

        assert not at.exception
        assert storage["import_log"]["private_key"].to_list() == [str(key)]
        assert any("couldn't be tested" in i.value for i in at.info)
