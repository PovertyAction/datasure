"""Integration smoke tests for build_replication_package."""

from __future__ import annotations

import zipfile
from io import BytesIO
from unittest.mock import patch

import polars as pl
import pytest
import yaml

from datasure.processing.correction_log import CORRECTION_LOG_SCHEMA
from datasure.processing.disclosure import Settings
from datasure.processing.spatial import SpatialSettings
from datasure.replication.package_builder import (
    NO_FORM_DICTIONARY,
    NO_FORM_DICTIONARY_BUILD,
    _action_summary,
    _load_corrected,
    _load_correction_log,
    _load_dataset,
    _load_prep_log,
    _serialize_prep_args,
    _to_parquet_bytes,
    build_replication_package,
)

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

_RAW = pl.DataFrame({"key": ["k1", "k2"], "age": ["25", "30"]})
_PREP_LOG = pl.DataFrame(
    schema={
        "action": pl.String,
        "description": pl.String,
        "prep_args": pl.String,
        "action_index": pl.Int64,
    }
)
_CORR_LOG = pl.DataFrame(
    schema={
        "date": pl.String,
        "KEY": pl.String,
        "ID": pl.String,
        "action": pl.String,
        "column": pl.String,
        "current_value": pl.String,
        "new_value": pl.String,
        "reason": pl.String,
    }
)


def _mock_loader(project_id, alias, db_name):
    tables = {
        "raw": _RAW,
        "prep": _RAW,
        "corrected": pl.DataFrame(),
    }
    return tables.get(db_name, pl.DataFrame())


# ---------------------------------------------------------------------------
# Loader helpers
# ---------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def no_form_dictionary():
    """Aliases here have no stored SurveyCTO form, unless a test says so."""
    with (
        patch(
            "datasure.replication.package_builder.load_missing_codes_from_db",
            return_value=pl.DataFrame(),
        ),
        patch(
            "datasure.replication.package_builder.dataset_dictionary",
            return_value=None,
        ) as build,
        patch(
            "datasure.replication.package_builder.pii_decisions",
            return_value={},
        ),
        patch(
            "datasure.replication.package_builder.disclosure.load_settings",
            return_value=Settings(),
        ),
        patch(
            "datasure.replication.package_builder.spatial.load_settings",
            return_value=SpatialSettings(),
        ),
        # Study IDs need the project's logs database (tests/processing/test_pii).
        patch("datasure.replication.package_builder.id_columns", return_value=[]),
        patch(
            "datasure.replication.package_builder.survey_id_columns",
            return_value=[],
        ),
    ):
        yield build


class TestLoadDataset:
    def test_returns_dataframe_on_success(self):
        with patch(
            "datasure.replication.package_builder.duckdb_get_table",
            return_value=_RAW,
        ):
            df = _load_dataset("proj", "alias", "raw")
        assert df.height == 2

    def test_returns_empty_on_exception(self):
        with patch(
            "datasure.replication.package_builder.duckdb_get_table",
            side_effect=RuntimeError("table not found"),
        ):
            df = _load_dataset("proj", "alias", "raw")
        assert df.is_empty()


class TestLoadCorrected:
    def test_returns_corrected_when_non_empty(self):
        corrected = pl.DataFrame({"key": ["k1"], "age": ["25"]})
        with patch(
            "datasure.replication.package_builder.duckdb_get_table",
            return_value=corrected,
        ):
            df, applied = _load_corrected("proj", "alias")
        assert applied is True
        assert df.height == 1

    def test_keeps_corrected_table_with_no_rows(self):
        """Corrections that removed every record do not ship the prepped data."""
        corrected = pl.DataFrame(schema={"key": pl.String, "age": pl.String})
        prep = pl.DataFrame({"key": ["k1", "k2"], "age": ["25", "30"]})

        def _side_effect(project_id, alias, db_name):
            return corrected if db_name == "corrected" else prep

        with patch(
            "datasure.replication.package_builder.duckdb_get_table",
            side_effect=_side_effect,
        ):
            df, applied = _load_corrected("proj", "alias")
        assert applied is True
        assert df.height == 0
        assert df.columns == ["key", "age"]

    def test_falls_back_to_prep_when_corrected_table_missing(self):
        prep = pl.DataFrame({"key": ["k1", "k2"], "age": ["25", "30"]})

        def _side_effect(project_id, alias, db_name):
            return pl.DataFrame() if db_name == "corrected" else prep

        with patch(
            "datasure.replication.package_builder.duckdb_get_table",
            side_effect=_side_effect,
        ):
            df, applied = _load_corrected("proj", "alias")
        assert applied is False
        assert df.height == 2

    def test_duckdb_error_returns_empty(self):
        with patch(
            "datasure.replication.package_builder.duckdb_get_table",
            side_effect=RuntimeError("db error"),
        ):
            df, applied = _load_corrected("proj", "alias")
        assert df.is_empty()
        assert applied is False


class TestLoadPrepLog:
    def test_returns_empty_on_exception(self):
        with patch(
            "datasure.replication.package_builder.duckdb_get_table",
            side_effect=Exception("missing"),
        ):
            df = _load_prep_log("proj", "alias")
        assert df.is_empty()


class TestLoadCorrectionLog:
    def test_returns_empty_on_exception(self):
        with patch(
            "datasure.replication.package_builder.duckdb_get_table",
            side_effect=Exception("missing"),
        ):
            df = _load_correction_log("proj", "alias")
        assert df.is_empty()


# ---------------------------------------------------------------------------
# Helper functions
# ---------------------------------------------------------------------------


class TestActionSummary:
    def test_empty_log_returns_empty_dict(self):
        assert _action_summary(pl.DataFrame()) == {}

    def test_counts_by_action(self):
        log = pl.DataFrame({"action": ["modify value", "modify value", "remove row"]})
        result = _action_summary(log)
        assert result["modify value"] == 2
        assert result["remove row"] == 1

    def test_corrections_that_failed_in_datasure_are_not_counted(self):
        """The README counts only corrections the package applies (#480)."""
        log = pl.DataFrame(
            {
                "action": ["modify value", "modify value", "accept"],
                "status": ["Failed", "Successful", "Successful"],
            }
        )
        assert _action_summary(log) == {"modify value": 1}


class TestToParquetBytes:
    def test_columnless_dataframe_returns_empty_bytes(self):
        assert _to_parquet_bytes(pl.DataFrame()) == b""

    def test_empty_but_schema_dataframe_returns_valid_parquet(self):
        df = pl.DataFrame(schema={"key": pl.String, "age": pl.Int64})
        result = _to_parquet_bytes(df)
        assert result != b""
        read_back = pl.read_parquet(BytesIO(result))
        assert read_back.schema == df.schema
        assert read_back.height == 0

    def test_non_empty_dataframe_round_trips(self):
        df = pl.DataFrame({"key": ["k1", "k2"], "age": [25, 30]})
        result = _to_parquet_bytes(df)
        read_back = pl.read_parquet(BytesIO(result))
        assert read_back.equals(df)


class TestSerializePrepArgs:
    def test_none_returns_none(self):
        assert _serialize_prep_args(None) is None

    def test_dict_returns_json_string(self):
        result = _serialize_prep_args({"key": "val"})
        assert result == '{"key": "val"}'

    def test_non_serializable_falls_back_to_str(self):
        class Unserializable:
            def __repr__(self):
                return "Unserializable()"

        result = _serialize_prep_args(Unserializable())
        assert isinstance(result, str)


# ---------------------------------------------------------------------------
# build_replication_package smoke test
# ---------------------------------------------------------------------------


class TestBuildReplicationPackage:
    @pytest.fixture()
    def zip_bytes(self):
        def _loader(project_id, alias, db_name):
            return _mock_loader(project_id, alias, db_name)

        def _log_loader(project_id, table, db_name):
            return _PREP_LOG if "prep_log" in table else _CORR_LOG

        def _duckdb_get(project_id, table, db_name):
            if "prep_log" in table or "corr_log" in table:
                return _log_loader(project_id, table, db_name)
            return _mock_loader(project_id, table, db_name)

        with patch(
            "datasure.replication.package_builder.duckdb_get_table",
            side_effect=_duckdb_get,
        ):
            return build_replication_package(
                project_id="test-proj",
                project_name="Test Project",
                survey_name="Baseline Survey",
                alias="baseline",
                key_col="key",
            )

    def test_returns_bytes(self, zip_bytes):
        assert isinstance(zip_bytes, bytes)
        assert len(zip_bytes) > 0

    def test_is_valid_zip(self, zip_bytes):
        with zipfile.ZipFile(BytesIO(zip_bytes)) as zf:
            assert zf.testzip() is None

    def test_zip_contains_readme(self, zip_bytes):
        with zipfile.ZipFile(BytesIO(zip_bytes)) as zf:
            names = zf.namelist()
        assert any("README.md" in n for n in names)

    def test_zip_contains_all_scripts(self, zip_bytes):
        with zipfile.ZipFile(BytesIO(zip_bytes)) as zf:
            names = zf.namelist()
        for script in [
            "0_main.do",
            "1_install_packages.do",
            "2_import_data.do",
            "3_prepare_data.do",
            "4_corrections.do",
        ]:
            assert any(script in n for n in names), f"{script} missing from zip"

    def test_zip_contains_raw_csv(self, zip_bytes):
        with zipfile.ZipFile(BytesIO(zip_bytes)) as zf:
            names = zf.namelist()
        assert any("_raw.csv" in n for n in names)

    def test_zip_contains_codebook(self, zip_bytes):
        with zipfile.ZipFile(BytesIO(zip_bytes)) as zf:
            names = zf.namelist()
        assert any("codebook.csv" in n for n in names)

    def test_zip_leaves_out_data_dict_yaml_by_default(self, zip_bytes):
        with zipfile.ZipFile(BytesIO(zip_bytes)) as zf:
            names = zf.namelist()
            readme = zf.read(next(n for n in names if n.endswith("README.md")))
        assert not any("data-dict" in n for n in names)
        assert b"data-dict" not in readme

    def test_zip_contains_raw_parquet(self, zip_bytes):
        with zipfile.ZipFile(BytesIO(zip_bytes)) as zf:
            names = zf.namelist()
        assert any("_raw.parquet" in n for n in names)

    def test_zip_contains_python_scripts(self, zip_bytes):
        with zipfile.ZipFile(BytesIO(zip_bytes)) as zf:
            names = zf.namelist()
        for script in [
            "0_main.py",
            "3_prepare_data.py",
            "4_corrections.py",
        ]:
            assert any(script in n for n in names), f"{script} missing from zip"

    def test_zip_has_no_python_import_script(self, zip_bytes):
        # Unlike Stata, the Python pipeline reads the already-bundled,
        # correctly-typed raw Parquet directly — no import step needed.
        with zipfile.ZipFile(BytesIO(zip_bytes)) as zf:
            names = zf.namelist()
        assert not any("2_import_data.py" in n for n in names)

    def test_zip_contains_audit_logs(self, zip_bytes):
        with zipfile.ZipFile(BytesIO(zip_bytes)) as zf:
            names = zf.namelist()
        assert any("correction_log.csv" in n for n in names)
        assert any("prep_log.csv" in n for n in names)

    def test_zip_leaves_out_personal_view_state(self, zip_bytes):
        """Saved filters and selections are not part of the data processing."""
        with zipfile.ZipFile(BytesIO(zip_bytes)) as zf:
            for name in zf.namelist():
                assert "settings" not in name.lower()
                assert b"view_state" not in zf.read(name)

    def test_master_script_has_correct_pkg_path(self, zip_bytes):
        with zipfile.ZipFile(BytesIO(zip_bytes)) as zf:
            main_do = zf.read(
                "replication_test_project_baseline_survey/2_scripts/0_main.do"
            ).decode()
        assert "replication_test_project_baseline_survey" in main_do

    def test_progress_callback_called(self):
        progress_messages = []

        def _duckdb_get(project_id, table, db_name):
            if "prep_log" in table or "corr_log" in table:
                return _PREP_LOG if "prep_log" in table else _CORR_LOG
            return _mock_loader(project_id, table, db_name)

        with patch(
            "datasure.replication.package_builder.duckdb_get_table",
            side_effect=_duckdb_get,
        ):
            build_replication_package(
                project_id="p",
                project_name="P",
                survey_name="S",
                alias="s",
                key_col="key",
                on_progress=progress_messages.append,
            )
        assert len(progress_messages) > 0

    @pytest.mark.parametrize(
        ("action", "prep_args", "languages"),
        [
            # Neither generator can read the value
            (
                "remove row(s)",
                '{"method": "by row index", "value": ["abc"]}',
                ["Stata", "Python"],
            ),
            # No Stata translation; the Python script translates it
            ("add new column", '{"column_names": "uid", "method": "uuid"}', ["Stata"]),
        ],
    )
    def test_untranslatable_prep_step_warns_and_still_builds(
        self, action, prep_args, languages
    ):
        """One warning per script that has a NOTE in the step's place."""
        warnings: list[str] = []
        bad_log = pl.DataFrame(
            {
                "action": [action],
                "description": ["Bad step"],
                "prep_args": [prep_args],
                "action_index": [1],
            }
        )

        def _duckdb_get(project_id, table, db_name):
            if "prep_log" in table:
                return bad_log
            if "corr_log" in table:
                return _CORR_LOG
            return _mock_loader(project_id, table, db_name)

        with patch(
            "datasure.replication.package_builder.duckdb_get_table",
            side_effect=_duckdb_get,
        ):
            zip_bytes = build_replication_package(
                project_id="p",
                project_name="P",
                survey_name="S",
                alias="s",
                key_col="key",
                on_warning=warnings.append,
            )
        with zipfile.ZipFile(BytesIO(zip_bytes)) as zf:
            name = next(n for n in zf.namelist() if n.endswith("prepare_data.do"))
            prepare_do = zf.read(name).decode()
            name = next(n for n in zf.namelist() if n.endswith("prepare_data.py"))
            prepare_py = zf.read(name).decode()
        assert "* NOTE: step 1 could not be translated" in prepare_do
        assert ("# NOTE: step 1 could not be translated" in prepare_py) == (
            "Python" in languages
        )
        untranslated = [w for w in warnings if "could not be translated" in w]
        assert len(untranslated) == len(languages)
        for language, warning in zip(languages, untranslated, strict=True):
            assert f"could not be translated to {language}" in warning
        # The Python uuid translation also says its values will differ
        uuid_warnings = [w for w in warnings if "adds a UUID column" in w]
        assert len(uuid_warnings) == ('"uuid"' in prep_args)


class TestPackageKeepsAcceptancesInAuditLog:
    def test_correction_log_csv_keeps_accept_rows(self):
        corr_log = pl.DataFrame(
            {
                "date": ["2026-01-01", "2026-01-02"],
                "KEY": ["k1", "k2"],
                "ID": [None, None],
                "action": ["accept", "modify value"],
                "column": ["age", "age"],
                "current_value": ["25", "30"],
                "new_value": [None, "31"],
                "reason": ["verified", "typo"],
                "source": ["outliers", "corrections_page"],
                "check_type": ["outliers", None],
                "user": ["ama", "kofi"],
            }
        )

        def _duckdb_get(project_id, table, db_name):
            if "prep_log" in table:
                return _PREP_LOG
            if "corr_log" in table:
                return corr_log
            return _mock_loader(project_id, table, db_name)

        with patch(
            "datasure.replication.package_builder.duckdb_get_table",
            side_effect=_duckdb_get,
        ):
            zip_bytes = build_replication_package(
                project_id="p",
                project_name="P",
                survey_name="S",
                alias="s",
                key_col="key",
                include_pii=True,
            )

        with zipfile.ZipFile(BytesIO(zip_bytes)) as zf:
            log_csv = zf.read("replication_p_s/4_output/3_logs/correction_log.csv")
            corrections_do = zf.read("replication_p_s/2_scripts/4_corrections.do")

        audit = pl.read_csv(BytesIO(log_csv))
        assert audit.select("KEY", "action", "check_type", "user").rows() == [
            ("k1", "accept", "outliers", "ama"),
            ("k2", "modify value", None, "kofi"),
        ]
        assert b'"k1"' not in corrections_do
        assert b'"k2"' in corrections_do

    def test_empty_correction_log_csv_has_full_header(self):
        def _duckdb_get(project_id, table, db_name):
            if "prep_log" in table:
                return _PREP_LOG
            return _mock_loader(project_id, table, db_name)

        with patch(
            "datasure.replication.package_builder.duckdb_get_table",
            side_effect=_duckdb_get,
        ):
            zip_bytes = build_replication_package(
                project_id="p",
                project_name="P",
                survey_name="S",
                alias="s",
                key_col="key",
            )

        with zipfile.ZipFile(BytesIO(zip_bytes)) as zf:
            header = (
                zf.read("replication_p_s/4_output/3_logs/correction_log.csv")
                .decode()
                .strip()
            )
        assert header == (
            "date,KEY,ID,action,column,current_value,new_value,reason,"
            "status,status_reason,source,check_type,severity,user"
        )


class TestPackageCountsAndLegacyLogs:
    def _build(self, corr_log: pl.DataFrame) -> zipfile.ZipFile:
        def _duckdb_get(project_id, table, db_name):
            if "prep_log" in table:
                return _PREP_LOG
            if "corr_log" in table:
                return corr_log
            return _mock_loader(project_id, table, db_name)

        with patch(
            "datasure.replication.package_builder.duckdb_get_table",
            side_effect=_duckdb_get,
        ):
            zip_bytes = build_replication_package(
                project_id="p",
                project_name="P",
                survey_name="S",
                alias="s",
                key_col="key",
            )
        return zipfile.ZipFile(BytesIO(zip_bytes))

    def test_readme_counts_exclude_acceptances(self):
        corr_log = pl.DataFrame(
            {
                "date": ["2026-01-01"] * 3,
                "KEY": ["k1", "k2", "k3"],
                "ID": [None] * 3,
                "action": ["accept", "accept", "remove row"],
                "column": ["age", "age", None],
                "current_value": ["25", "30", None],
                "new_value": [None] * 3,
                "reason": ["ok"] * 3,
            }
        )

        with self._build(corr_log) as zf:
            readme = zf.read("replication_p_s/README.md").decode()

        assert "Corrections applied          |       1 |" in readme
        assert "accept" not in readme

    def test_legacy_log_exports_with_backfilled_columns(self):
        with self._build(
            pl.DataFrame(
                {
                    "date": ["2026-01-01"],
                    "KEY": ["k1"],
                    "ID": [None],
                    "action": ["remove row"],
                    "column": [None],
                    "current_value": [None],
                    "new_value": [None],
                    "reason": ["dup"],
                }
            )
        ) as zf:
            audit = pl.read_csv(
                BytesIO(zf.read("replication_p_s/4_output/3_logs/correction_log.csv"))
            )

        assert audit["source"].to_list() == ["corrections_page"]
        assert audit["status"].to_list() == ["Successful"]
        assert "check_type" in audit.columns
        assert audit["user"].to_list() == [None]


class TestExcludeReviewerNames:
    _LOG_PATH = "replication_p_s/4_output/3_logs/correction_log.csv"

    @staticmethod
    def _corr_log() -> pl.DataFrame:
        return pl.DataFrame(
            {
                "date": ["2026-01-01", "2026-01-02"],
                "KEY": ["k1", "k2"],
                "ID": [None, None],
                "action": ["accept", "modify value"],
                "column": ["age", "age"],
                "current_value": ["25", "30"],
                "new_value": [None, "31"],
                "reason": ["verified", "typo"],
                "source": ["outliers", "corrections_page"],
                "check_type": ["outliers", None],
                "user": ["Ama Mensah", "kofi"],
            }
        )

    @staticmethod
    def _duckdb_get(corr_log: pl.DataFrame):
        def _get(project_id, table, db_name):
            if "prep_log" in table:
                return _PREP_LOG
            if "corr_log" in table:
                return corr_log
            return _mock_loader(project_id, table, db_name)

        return _get

    def _build(self, corr_log: pl.DataFrame, **kwargs) -> pl.DataFrame:
        with patch(
            "datasure.replication.package_builder.duckdb_get_table",
            side_effect=self._duckdb_get(corr_log),
        ):
            zip_bytes = build_replication_package(
                project_id="p",
                project_name="P",
                survey_name="S",
                alias="s",
                key_col="key",
                **kwargs,
            )
        with zipfile.ZipFile(BytesIO(zip_bytes)) as zf:
            return pl.read_csv(BytesIO(zf.read(self._LOG_PATH)), infer_schema_length=0)

    def test_names_kept_in_a_package_with_pii(self):
        audit = self._build(self._corr_log(), include_pii=True)
        assert audit["user"].to_list() == ["Ama Mensah", "kofi"]

    def test_names_kept_when_option_off(self):
        audit = self._build(
            self._corr_log(), exclude_reviewer_names=False, include_pii=True
        )
        assert audit["user"].to_list() == ["Ama Mensah", "kofi"]

    def test_a_de_identified_package_names_no_reviewer(self):
        audit = self._build(self._corr_log())
        assert audit["user"].to_list() == [None, None]

    def test_names_blanked_when_option_on(self):
        audit = self._build(self._corr_log(), exclude_reviewer_names=True)
        assert audit["user"].to_list() == [None, None]

    def test_blanked_export_keeps_full_schema_and_other_columns(self):
        audit = self._build(self._corr_log(), exclude_reviewer_names=True)
        assert set(audit.columns) == set(CORRECTION_LOG_SCHEMA)
        assert audit.select("KEY", "action", "reason").rows() == [
            ("k1", "accept", "verified"),
            ("k2", "modify value", "typo"),
        ]

    def test_blanking_an_empty_log_keeps_full_header(self):
        audit = self._build(pl.DataFrame(), exclude_reviewer_names=True)
        assert audit.is_empty()
        assert audit.columns == list(CORRECTION_LOG_SCHEMA)

    def test_stored_log_not_modified(self):
        stored = self._corr_log()
        with (
            patch("datasure.utils.duckdb_utils.duckdb_save_table") as save,
            patch("datasure.utils.duckdb_utils.duckdb_remove_table") as remove,
            patch("datasure.utils.duckdb_utils.duckdb_delete_rows") as delete,
        ):
            self._build(stored, exclude_reviewer_names=True)
        assert stored["user"].to_list() == ["Ama Mensah", "kofi"]
        save.assert_not_called()
        remove.assert_not_called()
        delete.assert_not_called()


class TestBuildReplicationPackageNoRawData:
    """Regression test: a truly columnless raw table must not produce an
    invalid 0-byte "_raw.parquet" entry (see _to_parquet_bytes).
    """

    @pytest.fixture()
    def zip_bytes(self):
        def _duckdb_get(project_id, table, db_name):
            return pl.DataFrame()

        with patch(
            "datasure.replication.package_builder.duckdb_get_table",
            side_effect=_duckdb_get,
        ):
            return build_replication_package(
                project_id="test-proj",
                project_name="Test Project",
                survey_name="Baseline Survey",
                alias="baseline",
                key_col="key",
            )

    def test_is_valid_zip(self, zip_bytes):
        with zipfile.ZipFile(BytesIO(zip_bytes)) as zf:
            assert zf.testzip() is None

    def test_no_raw_parquet_written(self, zip_bytes):
        with zipfile.ZipFile(BytesIO(zip_bytes)) as zf:
            names = zf.namelist()
        assert not any("_raw.parquet" in n for n in names)
        assert any("_raw.csv" in n for n in names)


class TestPackageUsesStataNames:
    """Names Stata can't use are mapped once and used across the package (#449)."""

    _RAW = pl.DataFrame(
        {
            "key": ["k1"],
            "visit date": ["2026-01-01"],
            "2nd_visit": ["no"],
            "âge": ["30"],
            "in": ["1"],
        }
    )
    _PREP = pl.DataFrame(
        {
            "action": ["add new column"],
            "description": ["copy"],
            "prep_args": [
                '{"column_names": "age copy", "method": "copy of column",'
                ' "source_columns": ["\u00e2ge"]}'
            ],
            "action_index": [1],
        }
    )
    _CORR = pl.DataFrame(
        {
            "action": ["modify value"],
            "KEY": ["k1"],
            "column": ["visit date"],
            "new_value": ["2026-01-02"],
            "reason": [""],
        }
    )

    def _build(self, edits=None) -> dict[str, str]:
        def _get(project_id, table, db_name):
            if "prep_log" in table:
                return self._PREP
            if "corr_log" in table:
                return self._CORR
            return self._RAW if db_name in ("raw", "prep") else pl.DataFrame()

        warnings: list[str] = []
        with patch(
            "datasure.replication.package_builder.duckdb_get_table", side_effect=_get
        ):
            zip_bytes = build_replication_package(
                project_id="p",
                project_name="P",
                survey_name="S",
                alias="s",
                key_col="key",
                on_warning=warnings.append,
                stata_name_edits=edits,
            )
        assert warnings == []
        with zipfile.ZipFile(BytesIO(zip_bytes)) as zf:
            return {
                n.rsplit("/", 1)[-1]: zf.read(n).decode("utf-8")
                for n in zf.namelist()
                if n.endswith((".do", ".csv"))
            }

    def test_every_script_and_the_codebook_use_the_stata_names(self):
        files = self._build()
        assert (
            "local ds_names key visit_date _2nd_visit age in_"
            in files["2_import_data.do"]
        )
        assert 'label variable age "âge"' in files["2_import_data.do"]
        assert "clonevar age_copy = age" in files["3_prepare_data.do"]
        assert 'label variable age_copy "age copy"' in files["3_prepare_data.do"]
        assert 'replace visit_date = "2026-01-02"' in files["4_corrections.do"]
        codebook = files["codebook.csv"].splitlines()
        variables = [line.split(",")[0] for line in codebook[1:]]
        assert variables == ["key", "visit_date", "_2nd_visit", "age", "in_"]

    def test_saved_edits_are_used(self):
        files = self._build(edits={"visit date": "vdate"})
        assert (
            "local ds_names key vdate _2nd_visit age in_" in files["2_import_data.do"]
        )
        assert "replace vdate =" in files["4_corrections.do"]


class TestFormDictionary:
    """A SurveyCTO alias's data dictionary goes into 1_docs/2_codebooks."""

    def _build(
        self, form_id: str = "", warnings: list[str] | None = None
    ) -> zipfile.ZipFile:
        with patch(
            "datasure.replication.package_builder.duckdb_get_table",
            side_effect=_mock_loader,
        ):
            zip_bytes = build_replication_package(
                project_id="p",
                project_name="P",
                survey_name="S",
                alias="s",
                key_col="key",
                form_id=form_id,
                on_warning=None if warnings is None else warnings.append,
            )
        return zipfile.ZipFile(BytesIO(zip_bytes))

    def test_included_with_its_readme_line(self, no_form_dictionary):
        no_form_dictionary.return_value = object()
        with patch(
            "datasure.replication.package_builder.dictionary_workbook",
            return_value=b"xlsx",
        ):
            zf = self._build()
        names = zf.namelist()
        path = next(n for n in names if n.endswith("2_codebooks/s_dictionary.xlsx"))
        assert zf.read(path) == b"xlsx"
        readme = zf.read(next(n for n in names if n.endswith("README.md")))
        assert b"s_dictionary.xlsx" in readme

    def test_it_replaces_codebook_csv(self, no_form_dictionary):
        """One codebook: the workbook gets the final data's Stata names and counts."""
        no_form_dictionary.return_value = object()
        with patch(
            "datasure.replication.package_builder.dictionary_workbook",
            return_value=b"xlsx",
        ) as write:
            names = self._build().namelist()
        assert not any(n.endswith("codebook.csv") for n in names)
        final = write.call_args[0][1]
        assert set(final) == set(_RAW.columns)  # no corrections: the prep data
        assert all(
            set(f) == {"stata_name", "final_missing_rate", "final_unique"}
            for f in final.values()
        )

    def test_left_out_without_a_form_definition(self):
        names = self._build().namelist()
        assert not any(n.endswith("_dictionary.xlsx") for n in names)
        assert any(n.endswith("codebook.csv") for n in names)

    def test_a_surveycto_dataset_without_one_gets_a_note(self):
        warnings: list[str] = []
        self._build(form_id="farm", warnings=warnings)
        assert NO_FORM_DICTIONARY in warnings

    def test_no_note_for_a_dataset_not_from_surveycto(self):
        warnings: list[str] = []
        self._build(warnings=warnings)
        assert NO_FORM_DICTIONARY not in warnings

    def test_a_form_it_cannot_read_leaves_it_out_with_a_note(self, no_form_dictionary):
        """One unreadable form does not stop the package (it used to abort it)."""
        no_form_dictionary.side_effect = ValueError("node 'x': no XLSForm type")
        warnings: list[str] = []
        names = self._build(form_id="farm", warnings=warnings).namelist()
        assert not any(n.endswith("_dictionary.xlsx") for n in names)
        assert any(n.endswith("codebook.csv") for n in names)
        assert warnings == [f"{NO_FORM_DICTIONARY_BUILD} (node 'x': no XLSForm type)"]

    def test_no_note_when_the_dictionary_is_built(self, no_form_dictionary):
        no_form_dictionary.return_value = object()
        warnings: list[str] = []
        with patch(
            "datasure.replication.package_builder.dictionary_workbook",
            return_value=b"xlsx",
        ):
            self._build(form_id="farm", warnings=warnings)
        assert NO_FORM_DICTIONARY not in warnings


class TestDataDictOption:
    """``include_data_dict`` adds data-dict.yaml and its README lines only (#506)."""

    def _build(self, include_data_dict: bool) -> dict[str, bytes]:
        with patch(
            "datasure.replication.package_builder.duckdb_get_table",
            side_effect=_mock_loader,
        ):
            data = build_replication_package(
                project_id="p",
                project_name="P",
                survey_name="S",
                alias="s",
                key_col="key",
                include_data_dict=include_data_dict,
            )
        with zipfile.ZipFile(BytesIO(data)) as zf:
            return {n: zf.read(n) for n in zf.namelist()}

    def test_on_adds_the_yaml_next_to_the_codebook(self):
        files = self._build(include_data_dict=True)
        path = next(n for n in files if n.endswith("data-dict.yaml"))
        assert path.endswith("/1_docs/2_codebooks/data-dict.yaml")
        doc = yaml.safe_load(files[path])
        assert doc["$version"] == "0.1.0"
        table = doc["tables"][0]
        assert table["source"] == {
            "parquet": "../../3_data/3_final/s_corrected.parquet"
        }
        assert [c["name"] for c in table["columns"]] == _RAW.columns

    def test_on_lists_it_in_the_readme(self):
        files = self._build(include_data_dict=True)
        readme = next(v for n, v in files.items() if n.endswith("README.md"))
        assert b"1_docs/2_codebooks/data-dict.yaml" in readme

    def test_only_the_yaml_and_readme_differ(self):
        """Off, the package is what it was before the option, apart from dates."""
        off = self._build(include_data_dict=False)
        on = self._build(include_data_dict=True)
        added = set(on) - set(off)
        assert len(added) == 1 and next(iter(added)).endswith("data-dict.yaml")
        assert set(off) <= set(on)
        changed = {n for n in off if off[n] != on[n]}
        assert all(n.endswith("README.md") for n in changed), changed

    def test_it_is_built_from_the_package_dictionary(self, no_form_dictionary):
        dictionary = object()
        no_form_dictionary.return_value = dictionary
        with (
            patch(
                "datasure.replication.package_builder.dictionary_workbook",
                return_value=b"xlsx",
            ),
            patch(
                "datasure.replication.package_builder.generate_data_dict",
                return_value="yaml",
            ) as generate,
        ):
            files = self._build(include_data_dict=True)
        assert generate.call_args[0][1] is dictionary
        assert any(n.endswith("s_dictionary.xlsx") for n in files)
