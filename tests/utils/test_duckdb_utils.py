"""Tests for the DuckDB utilities module."""

import threading
from unittest.mock import MagicMock, patch

import duckdb
import pandas as pd
import polars as pl
import pytest

from datasure.utils import duckdb_utils
from datasure.utils.duckdb_utils import (
    CHECK_TABLE_PREFIXES,
    _validate_column_name,
    _validate_table_name,
    alias_clash,
    check_table_name,
    duckdb_delete_rows,
    duckdb_get_aliases,
    duckdb_get_columns,
    duckdb_get_imported_datasets,
    duckdb_get_table,
    duckdb_save_table,
    duckdb_table_exists,
    load_form_definition,
    missing_codes_table_name,
    name_id,
    save_form_definition,
)


class TestNameId:
    """name_id gives the shared identifier of a page or dataset name."""

    @pytest.mark.parametrize(
        ("name", "expected"),
        [
            ("Household Survey", "household_survey"),
            ("Follow-up 2", "follow_up_2"),
            ("already_an_id", "already_an_id"),
        ],
    )
    def test_lowercases_and_replaces_spaces_and_hyphens(self, name, expected):
        assert name_id(name) == expected

    def test_settings_file_uses_the_same_id(self):
        from datasure.utils.settings_utils import page_settings_file

        path = page_settings_file("abcd1234", "Follow-up 2")
        assert path.name == f"page_{name_id('Follow-up 2')}_settings.json"


class TestCheckTableNames:
    """Check table names are built in one place for checks and exports."""

    @pytest.mark.parametrize("page", ["Follow-up 2", "follow_up_2"])
    def test_check_table_name_accepts_page_name_or_id(self, page):
        assert check_table_name("duplicates", page) == "duplicates_follow_up_2"

    def test_registered_prefixes(self):
        assert set(CHECK_TABLE_PREFIXES) == {
            "duplicates",
            "outliers",
            "gps_columns",
            "backchecks",
            "descriptive_columns",
            "bc_attribution",
        }

    def test_missing_codes_table_name(self):
        assert missing_codes_table_name("abcd1234") == "missing_codes_abcd1234"


class TestValidateTableName:
    """Test the _validate_table_name function."""

    def test_valid_table_name(self):
        """Test with a valid table name."""
        result = _validate_table_name("valid_table_name")
        assert result == "valid_table_name"

    def test_table_name_with_spaces(self):
        """Test table name with spaces gets sanitized."""
        result = _validate_table_name("table with spaces")
        assert result == "table_with_spaces"

    def test_table_name_with_special_chars(self):
        """Test table name with special characters gets sanitized."""
        result = _validate_table_name("table-name.with@special#chars!")
        assert result == "table_name_with_special_chars_"

    def test_table_name_starts_with_number(self):
        """Test table name starting with number gets prefixed."""
        result = _validate_table_name("123_table")
        assert result == "table_123_table"

    def test_table_name_sql_keyword(self):
        """Test table name that's a SQL keyword gets suffixed."""
        result = _validate_table_name("select")
        assert result == "select_table"

    def test_table_name_uppercase_keyword(self):
        """Test uppercase SQL keyword gets handled."""
        result = _validate_table_name("SELECT")
        assert result == "SELECT_table"

    def test_table_name_mixed_case_keyword(self):
        """Test mixed case SQL keyword gets handled."""
        result = _validate_table_name("Select")
        assert result == "Select_table"

    def test_empty_table_name(self):
        """Test empty table name gets prefixed."""
        result = _validate_table_name("")
        assert result == "table_"

    def test_table_name_starting_with_underscore(self):
        """Test table name starting with underscore is valid."""
        result = _validate_table_name("_valid_name")
        assert result == "_valid_name"


class TestDuckdbSaveTable:
    """Test the duckdb_save_table function."""

    @patch("datasure.utils.duckdb_utils.get_cache_path")
    @patch("duckdb.connect")
    def test_save_table_logs_database(
        self, mock_connect, mock_get_cache_path, tmp_path
    ):
        """Test saving table to logs database."""
        db_path = tmp_path / "logs.duckdb"
        mock_get_cache_path.return_value = db_path

        mock_conn = MagicMock()
        mock_connect.return_value.__enter__.return_value = mock_conn

        # Mock table doesn't exist initially
        mock_conn.execute.return_value.fetchall.return_value = [(0,)]

        test_df = pl.DataFrame({"col1": [1, 2, 3], "col2": ["a", "b", "c"]})

        duckdb_save_table("test_project", test_df, "test_alias", "logs")

        mock_get_cache_path.assert_called_with(
            "test_project", "settings", "logs.duckdb"
        )
        mock_connect.assert_called_with(db_path)
        # Should call CREATE TABLE since table doesn't exist
        assert any(
            "CREATE TABLE" in str(call) for call in mock_conn.execute.call_args_list
        )

    @patch("datasure.utils.duckdb_utils.get_cache_path")
    @patch("duckdb.connect")
    def test_save_table_data_database(
        self, mock_connect, mock_get_cache_path, tmp_path
    ):
        """Test saving table to data database."""
        db_path = tmp_path / "raw.duckdb"
        mock_get_cache_path.return_value = db_path

        mock_conn = MagicMock()
        mock_connect.return_value.__enter__.return_value = mock_conn

        # Mock table exists
        mock_conn.execute.return_value.fetchall.return_value = [(1,)]

        test_df = pd.DataFrame({"col1": [1, 2, 3], "col2": ["a", "b", "c"]})

        duckdb_save_table("test_project", test_df, "test_alias", "raw")

        mock_get_cache_path.assert_called_with("test_project", "data", "raw.duckdb")
        mock_connect.assert_called_with(db_path)
        # Should call CREATE OR REPLACE TABLE since table exists
        assert any(
            "CREATE OR REPLACE TABLE" in str(call)
            for call in mock_conn.execute.call_args_list
        )

    @patch("datasure.utils.duckdb_utils.get_cache_path")
    @patch("duckdb.connect")
    def test_save_table_with_special_alias(
        self, mock_connect, mock_get_cache_path, tmp_path
    ):
        """Test saving table with alias that needs sanitization."""
        db_path = tmp_path / "test.duckdb"
        mock_get_cache_path.return_value = db_path

        mock_conn = MagicMock()
        mock_connect.return_value.__enter__.return_value = mock_conn
        mock_conn.execute.return_value.fetchall.return_value = [(0,)]

        test_df = pl.DataFrame({"col1": [1, 2, 3]})

        duckdb_save_table("test_project", test_df, "Test-Alias With Spaces!", "data")

        # Verify the table name was sanitized
        calls = [str(call) for call in mock_conn.execute.call_args_list]
        sanitized_calls = [call for call in calls if "test_alias_with_spaces_" in call]
        assert len(sanitized_calls) > 0


class TestDuckdbGetTable:
    """Test the duckdb_get_table function."""

    @patch("datasure.utils.duckdb_utils.get_cache_path")
    @patch("duckdb.connect")
    def test_get_table_exists(self, mock_connect, mock_get_cache_path, tmp_path):
        """Test getting table that exists."""
        db_path = tmp_path / "logs.duckdb"
        mock_get_cache_path.return_value = db_path

        mock_conn = MagicMock()
        mock_connect.return_value.__enter__.return_value = mock_conn

        # Mock table exists
        mock_conn.execute.return_value.fetchall.return_value = [(1,)]

        # Mock the table data
        expected_df = pl.DataFrame({"col1": [1, 2, 3], "col2": ["a", "b", "c"]})
        mock_conn.sql.return_value.pl.return_value = expected_df

        duckdb_get_table("test_project", "test_alias", "logs")

        mock_get_cache_path.assert_called_with(
            "test_project", "settings", "logs.duckdb"
        )
        mock_connect.assert_called_with(db_path)

        # Verify the SELECT query was called
        select_calls = [
            call
            for call in mock_conn.sql.call_args_list
            if "SELECT * FROM" in str(call)
        ]
        assert len(select_calls) > 0

    @patch("datasure.utils.duckdb_utils.get_cache_path")
    @patch("duckdb.connect")
    def test_get_table_not_exists(self, mock_connect, mock_get_cache_path, tmp_path):
        """Test getting table that doesn't exist."""
        db_path = tmp_path / "data.duckdb"
        mock_get_cache_path.return_value = db_path

        mock_conn = MagicMock()
        mock_connect.return_value.__enter__.return_value = mock_conn

        # Mock table doesn't exist
        mock_conn.execute.return_value.fetchall.return_value = [(0,)]

        result = duckdb_get_table("test_project", "nonexistent_alias", "data")

        # Should return empty DataFrame
        assert isinstance(result, pl.DataFrame)
        assert result.is_empty()

    @patch("datasure.utils.duckdb_utils.get_cache_path")
    @patch("duckdb.connect")
    def test_get_table_data_database(self, mock_connect, mock_get_cache_path, tmp_path):
        """Test getting table from data database (not logs)."""
        db_path = tmp_path / "raw.duckdb"
        mock_get_cache_path.return_value = db_path

        mock_conn = MagicMock()
        mock_connect.return_value.__enter__.return_value = mock_conn
        mock_conn.execute.return_value.fetchall.return_value = [(1,)]

        expected_df = pl.DataFrame({"col1": [1, 2, 3]})
        mock_conn.sql.return_value.pl.return_value = expected_df

        duckdb_get_table("test_project", "test_alias", "raw")

        mock_get_cache_path.assert_called_with("test_project", "data", "raw.duckdb")


class TestDuckdbGetAliases:
    """Test the duckdb_get_aliases function."""

    @patch("datasure.utils.duckdb_utils.get_cache_path")
    @patch("duckdb.connect")
    def test_get_aliases_with_data(self, mock_connect, mock_get_cache_path, tmp_path):
        """Test getting aliases when import_log has data."""
        db_path = tmp_path / "logs.duckdb"
        mock_get_cache_path.return_value = db_path

        mock_conn = MagicMock()
        mock_connect.return_value.__enter__.return_value = mock_conn

        # Mock the fetchall result for to_load=True
        mock_conn.execute.return_value.fetchall.return_value = [
            ("dataset1",),
            ("dataset3",),
        ]

        result = duckdb_get_aliases("test_project", to_load=True)

        # Should return only aliases where load=True
        expected = ["dataset1", "dataset3"]
        assert result == expected

        # Verify the query was called
        query_calls = [str(call) for call in mock_conn.execute.call_args_list]
        load_query_calls = [call for call in query_calls if "WHERE load = TRUE" in call]
        assert len(load_query_calls) > 0

    @patch("datasure.utils.duckdb_utils.get_cache_path")
    @patch("duckdb.connect")
    def test_get_aliases_all(self, mock_connect, mock_get_cache_path, tmp_path):
        """Test getting all aliases regardless of load status."""
        db_path = tmp_path / "logs.duckdb"
        mock_get_cache_path.return_value = db_path

        mock_conn = MagicMock()
        mock_connect.return_value.__enter__.return_value = mock_conn

        # Mock the fetchall result for to_load=False
        mock_conn.execute.return_value.fetchall.return_value = [
            ("dataset1",),
            ("dataset2",),
            ("dataset3",),
        ]

        result = duckdb_get_aliases("test_project", to_load=False)

        # Should return all aliases
        expected = ["dataset1", "dataset2", "dataset3"]
        assert result == expected

        # Verify the query was called without WHERE clause for load
        query_calls = [str(call) for call in mock_conn.execute.call_args_list]
        all_query_calls = [
            call
            for call in query_calls
            if "SELECT DISTINCT alias FROM import_log" in call
            and "WHERE load" not in call
        ]
        assert len(all_query_calls) > 0

    @patch("datasure.utils.duckdb_utils.get_cache_path")
    @patch("duckdb.connect")
    def test_get_aliases_empty_log(self, mock_connect, mock_get_cache_path, tmp_path):
        """Test getting aliases when import_log is empty."""
        db_path = tmp_path / "logs.duckdb"
        mock_get_cache_path.return_value = db_path

        mock_conn = MagicMock()
        mock_connect.return_value.__enter__.return_value = mock_conn

        # Mock empty result
        mock_conn.execute.return_value.fetchall.return_value = []

        result = duckdb_get_aliases("test_project")

        assert result == []


@pytest.fixture
def project(tmp_path):
    """A project whose DuckDB databases live in a temporary folder."""

    def fake_cache_path(*parts):
        path = tmp_path.joinpath(*map(str, parts))
        path.parent.mkdir(parents=True, exist_ok=True)
        return path

    with patch("datasure.utils.duckdb_utils.get_cache_path", fake_cache_path):
        yield "proj"


class TestAliasOrder:
    """Dataset names come back sorted, so lists built from them stay stable."""

    @pytest.mark.parametrize("to_load", [True, False])
    def test_aliases_are_sorted_whatever_order_they_were_added(self, project, to_load):
        # "household" twice: one dataset logged more than once is listed once.
        aliases = [
            "zeta",
            "household",
            "Back-check",
            "alpha",
            "monitoring",
            "household",
        ]
        log = pl.DataFrame(
            {"refresh": [True] * 6, "load": [True] * 6, "alias": aliases}
        )
        duckdb_save_table(project, log, "import_log", "logs")

        assert duckdb_get_aliases(project, to_load=to_load) == [
            "Back-check",
            "alpha",
            "household",
            "monitoring",
            "zeta",
        ]


class TestImportedDatasetsPreviewList:
    """Every imported dataset appears in the preview list, whatever its alias."""

    def test_aliases_whose_table_names_are_cleaned_appear(self, project):
        aliases = ["baseline-1", "Household Survey", "select", "2024 HH"]
        log = pl.DataFrame(
            {"refresh": [True] * 4, "load": [True] * 4, "alias": aliases}
        )
        duckdb_save_table(project, log, "import_log", "logs")
        for alias in aliases:
            duckdb_save_table(project, pl.DataFrame({"x": [1]}), alias, "raw")

        assert sorted(duckdb_get_imported_datasets(project)) == sorted(aliases)

    def test_alias_without_a_table_is_left_out(self, project):
        log = pl.DataFrame(
            {"refresh": [True, True], "load": [True, True], "alias": ["a-1", "b"]}
        )
        duckdb_save_table(project, log, "import_log", "logs")
        duckdb_save_table(project, pl.DataFrame({"x": [1]}), "a-1", "raw")

        assert duckdb_get_imported_datasets(project) == ["a-1"]


class TestAliasClash:
    """Aliases clash when they would be stored in the same DuckDB table."""

    @pytest.mark.parametrize(
        ("new", "existing"),
        [
            ("select_table", "select"),
            ("select", "select_table"),
            ("baseline_1", "baseline.1"),
            ("baseline-1", "baseline_1"),
        ],
    )
    def test_aliases_sharing_a_table_clash(self, new, existing):
        assert alias_clash(new, [existing]) == (
            f"'{new}' is too similar to existing alias '{existing}'. "
            "Please choose a different name."
        )

    def test_aliases_with_their_own_tables_do_not_clash(self):
        assert alias_clash("baseline_2", ["baseline_1", "select"]) is None


class TestDuckdbGetImportedDatasets:
    """Test the duckdb_get_imported_datasets function."""

    @patch("datasure.utils.duckdb_utils.get_cache_path")
    @patch("duckdb.connect")
    @patch("datasure.utils.duckdb_utils.duckdb_get_aliases")
    def test_get_imported_datasets_with_data(
        self, mock_get_aliases, mock_connect, mock_get_cache_path, tmp_path
    ):
        """Test getting imported datasets when import_log has data."""
        # Mock path
        db_path = tmp_path / "raw.duckdb"
        mock_get_cache_path.return_value = db_path

        # Mock database connection - return tables that exist in DB
        mock_conn = MagicMock()
        mock_connect.return_value.__enter__.return_value = mock_conn
        mock_conn.execute.return_value.fetchall.return_value = [
            ("dataset1",),
            ("dataset3",),
        ]

        # Mock aliases that are loaded (from import log)
        mock_get_aliases.return_value = ["dataset1", "dataset2", "dataset3"]

        result = duckdb_get_imported_datasets("test_project")

        # Should return aliases that exist in both import log and database
        expected = ["dataset1", "dataset3"]
        assert result == expected
        mock_get_aliases.assert_called_once_with("test_project", to_load=True)

    @patch("datasure.utils.duckdb_utils.get_cache_path")
    @patch("duckdb.connect")
    @patch("datasure.utils.duckdb_utils.duckdb_get_aliases")
    def test_get_imported_datasets_empty_log(
        self, mock_get_aliases, mock_connect, mock_get_cache_path, tmp_path
    ):
        """Test getting imported datasets when import_log is empty."""
        # Mock path
        db_path = tmp_path / "raw.duckdb"
        mock_get_cache_path.return_value = db_path

        # Mock database connection
        mock_conn = MagicMock()
        mock_connect.return_value.__enter__.return_value = mock_conn
        mock_conn.execute.return_value.fetchall.return_value = []

        mock_get_aliases.return_value = []

        result = duckdb_get_imported_datasets("test_project")

        assert result == []

    @patch("datasure.utils.duckdb_utils.get_cache_path")
    @patch("duckdb.connect")
    @patch("datasure.utils.duckdb_utils.duckdb_get_aliases")
    def test_get_imported_datasets_no_tables_in_db(
        self, mock_get_aliases, mock_connect, mock_get_cache_path, tmp_path
    ):
        """Test getting imported datasets when no tables exist in database."""
        # Mock path
        db_path = tmp_path / "raw.duckdb"
        mock_get_cache_path.return_value = db_path

        # Mock database connection - no tables in DB
        mock_conn = MagicMock()
        mock_connect.return_value.__enter__.return_value = mock_conn
        mock_conn.execute.return_value.fetchall.return_value = []

        # But aliases exist in import log
        mock_get_aliases.return_value = ["dataset1", "dataset2"]

        result = duckdb_get_imported_datasets("test_project")

        # Should return empty list since no tables exist in DB
        assert result == []


class TestIntegration:
    """Integration tests for DuckDB utilities."""

    def test_save_and_get_table_integration(self, tmp_path):
        """Test the full workflow of saving and retrieving a table."""
        # Create a temporary database
        project_id = "test_project"

        with patch("datasure.utils.duckdb_utils.get_cache_path") as mock_path:
            db_file = tmp_path / "test.duckdb"
            mock_path.return_value = db_file

            # Create test data
            test_df = pl.DataFrame(
                {
                    "id": [1, 2, 3],
                    "name": ["Alice", "Bob", "Charlie"],
                    "score": [85.5, 92.0, 78.5],
                }
            )

            # Save the table
            duckdb_save_table(project_id, test_df, "test_data", "raw")

            # Retrieve the table
            retrieved_df = duckdb_get_table(project_id, "test_data", "raw")

            # Compare the data
            assert retrieved_df.shape == test_df.shape
            assert list(retrieved_df.columns) == list(test_df.columns)

            # Compare values (convert to pandas for easier comparison)
            test_pd = test_df.to_pandas().sort_values("id").reset_index(drop=True)
            retrieved_pd = (
                retrieved_df.to_pandas().sort_values("id").reset_index(drop=True)
            )
            pd.testing.assert_frame_equal(test_pd, retrieved_pd)

    def test_get_columns_lists_names_in_order_without_rows(self, tmp_path):
        with patch("datasure.utils.duckdb_utils.get_cache_path") as mock_path:
            mock_path.return_value = tmp_path / "test.duckdb"
            df = pl.DataFrame({"visit date": [1], "b": ["x"], "a": [2.0]})
            duckdb_save_table("p", df, "survey", "raw")

            assert duckdb_get_columns("p", "survey", "raw") == ["visit date", "b", "a"]
            assert duckdb_get_columns("p", "missing", "raw") == []


class TestValidateColumnName:
    """Test the _validate_column_name function."""

    def test_valid_column_name(self):
        assert _validate_column_name("alias") == "alias"

    def test_valid_column_name_with_underscore(self):
        assert _validate_column_name("_my_column2") == "_my_column2"

    def test_invalid_column_name_with_space(self):
        with pytest.raises(ValueError, match="Invalid column name"):
            _validate_column_name("my column")

    def test_invalid_column_name_with_quote(self):
        with pytest.raises(ValueError, match="Invalid column name"):
            _validate_column_name("alias' OR '1'='1")

    def test_invalid_column_name_starting_with_digit(self):
        with pytest.raises(ValueError, match="Invalid column name"):
            _validate_column_name("1column")


class TestDuckdbDeleteRows:
    """Test the duckdb_delete_rows function."""

    @patch("datasure.utils.duckdb_utils.get_cache_path")
    @patch("duckdb.connect")
    def test_delete_rows_uses_parameterized_query(
        self, mock_connect, mock_get_cache_path
    ):
        """The value must be passed as a prepared-statement parameter."""
        mock_get_cache_path.return_value = "/fake/path/logs.duckdb"
        mock_conn = MagicMock()
        mock_connect.return_value.__enter__.return_value = mock_conn

        duckdb_delete_rows(
            "test_project", "import_log", "logs", column="alias", value="my_data"
        )

        mock_get_cache_path.assert_called_with(
            "test_project", "settings", "logs.duckdb"
        )
        mock_conn.execute.assert_called_once_with(
            "DELETE FROM import_log WHERE alias = ?", ["my_data"]
        )

    @patch("datasure.utils.duckdb_utils.get_cache_path")
    @patch("duckdb.connect")
    def test_delete_rows_sanitizes_table_alias(self, mock_connect, mock_get_cache_path):
        """Aliases with spaces/dashes are normalized and validated."""
        mock_get_cache_path.return_value = "/fake/path/raw.duckdb"
        mock_conn = MagicMock()
        mock_connect.return_value.__enter__.return_value = mock_conn

        duckdb_delete_rows(
            "test_project", "My Test-Data", "raw", column="id", value="1"
        )

        mock_conn.execute.assert_called_once_with(
            "DELETE FROM my_test_data WHERE id = ?", ["1"]
        )

    @patch("datasure.utils.duckdb_utils.get_cache_path")
    @patch("duckdb.connect")
    def test_delete_rows_rejects_invalid_column(
        self, mock_connect, mock_get_cache_path
    ):
        """A malicious column name raises instead of reaching SQL."""
        mock_get_cache_path.return_value = "/fake/path/raw.duckdb"

        with pytest.raises(ValueError, match="Invalid column name"):
            duckdb_delete_rows(
                "test_project",
                "users",
                "raw",
                column="alias = 'x' OR 1=1 --",
                value="x",
            )

    def test_delete_rows_integration(self, tmp_path):
        """Delete rows from a real DuckDB table by column value."""
        with patch("datasure.utils.duckdb_utils.get_cache_path") as mock_path:
            mock_path.return_value = tmp_path / "logs.duckdb"

            test_df = pl.DataFrame(
                {
                    "alias": ["data_one", "data_two", "data_three"],
                    "source": ["local storage", "SurveyCTO", "local storage"],
                }
            )
            duckdb_save_table("test_project", test_df, "import_log", "logs")

            duckdb_delete_rows(
                "test_project", "import_log", "logs", column="alias", value="data_two"
            )

            remaining = duckdb_get_table("test_project", "import_log", "logs")
            assert remaining.shape[0] == 2
            assert "data_two" not in remaining["alias"].to_list()

    def test_delete_rows_injection_value_is_inert(self, tmp_path):
        """A quote-laden value must not delete unrelated rows (regression)."""
        with patch("datasure.utils.duckdb_utils.get_cache_path") as mock_path:
            mock_path.return_value = tmp_path / "logs.duckdb"

            test_df = pl.DataFrame({"alias": ["safe_row", "other_row"]})
            duckdb_save_table("test_project", test_df, "import_log", "logs")

            duckdb_delete_rows(
                "test_project",
                "import_log",
                "logs",
                column="alias",
                value="x' OR '1'='1",
            )

            remaining = duckdb_get_table("test_project", "import_log", "logs")
            assert remaining.shape[0] == 2


class TestSharedAccess:
    """Reads open read-only and every open waits for a busy database."""

    @pytest.fixture
    def db_path(self, tmp_path):
        path = tmp_path / "logs.duckdb"
        with patch("datasure.utils.duckdb_utils.get_cache_path", return_value=path):
            duckdb_save_table("p", pl.DataFrame({"a": [1, 2]}), "t", "logs")
            yield path

    def test_reads_work_beside_another_reader(self, db_path):
        with duckdb.connect(db_path, read_only=True):
            assert duckdb_get_table("p", "t", "logs").height == 2
            assert duckdb_table_exists("p", "t", "logs")

    def test_saving_to_an_existing_database_still_works(self, db_path):
        duckdb_save_table("p", pl.DataFrame({"a": [1, 2, 3]}), "t", "logs")
        assert duckdb_get_table("p", "t", "logs").height == 3

    def test_read_waits_for_a_writer_to_finish(self, db_path):
        writer = duckdb.connect(db_path)
        threading.Timer(0.2, writer.close).start()
        assert duckdb_get_table("p", "t", "logs").height == 2

    def test_save_waits_for_a_reader_to_finish(self, db_path):
        reader = duckdb.connect(db_path, read_only=True)
        threading.Timer(0.2, reader.close).start()
        duckdb_save_table("p", pl.DataFrame({"a": [9]}), "t", "logs")
        assert duckdb_get_table("p", "t", "logs").height == 1

    def test_gives_up_when_the_database_stays_busy(self, db_path, monkeypatch):
        monkeypatch.setattr(duckdb_utils, "_BUSY_TIMEOUT_SECONDS", 0.1)
        with (
            duckdb.connect(db_path),
            pytest.raises(duckdb.ConnectionException),
        ):
            duckdb_get_table("p", "t", "logs")

    def test_aliases_create_the_import_log_when_it_is_missing(self, db_path):
        assert duckdb_get_aliases("p") == []
        assert duckdb_table_exists("p", "import_log", "logs")

    def test_aliases_read_beside_another_reader(self, db_path):
        duckdb_save_table(
            "p", pl.DataFrame({"alias": ["x"], "load": [True]}), "import_log", "logs"
        )
        with duckdb.connect(db_path, read_only=True):
            assert duckdb_get_aliases("p") == ["x"]

    def test_reading_a_database_that_does_not_exist_yet(self, tmp_path):
        path = tmp_path / "new.duckdb"
        with patch("datasure.utils.duckdb_utils.get_cache_path", return_value=path):
            assert duckdb_get_table("p", "t", "logs").is_empty()
            assert not duckdb_table_exists("p", "t", "logs")
            assert duckdb_get_aliases("p") == []

    def test_columns_read_beside_another_reader(self, db_path):
        with duckdb.connect(db_path, read_only=True):
            assert duckdb_get_columns("p", "t", "logs") == ["a"]


class TestFormDefinitions:
    """SurveyCTO form XML stored per alias and form version in logs."""

    @pytest.fixture(autouse=True)
    def logs_in_tmp(self, tmp_path):
        with patch(
            "datasure.utils.duckdb_utils.get_cache_path",
            return_value=tmp_path / "logs.duckdb",
        ):
            yield

    def test_no_definition_is_none(self):
        assert load_form_definition("p", "farm") is None

    def test_round_trip(self):
        save_form_definition("p", "farm", "farm", "3", b"<v3/>", b"s-v3")

        assert load_form_definition("p", "farm") == (b"<v3/>", b"s-v3")
        assert load_form_definition("p", "other") is None

    def test_latest_version_wins(self):
        save_form_definition("p", "farm", "farm", "3", b"<v3/>", b"s-v3")
        save_form_definition("p", "farm", "farm", "4", b"<v4/>", b"s-v4")

        assert load_form_definition("p", "farm") == (b"<v4/>", b"s-v4")

    def test_same_version_replaces_its_row(self):
        save_form_definition("p", "farm", "farm", "3", b"<old/>", b"s-old")
        save_form_definition("p", "farm", "farm", "3", b"<new/>", b"s-new")

        assert load_form_definition("p", "farm") == (b"<new/>", b"s-new")

    def test_loads_beside_another_reader(self, tmp_path):
        save_form_definition("p", "farm", "farm", "3", b"<v3/>", b"s-v3")

        with duckdb.connect(tmp_path / "logs.duckdb", read_only=True):
            assert load_form_definition("p", "farm") == (b"<v3/>", b"s-v3")

    def test_a_1_3_0a4_table_is_upgraded(self, tmp_path):
        """1.3.0a4's table has no arrow_schema; its rows load with no schema."""
        import duckdb

        with duckdb.connect(str(tmp_path / "logs.duckdb")) as conn:
            conn.execute(
                "CREATE TABLE form_definitions (alias VARCHAR, form_id VARCHAR, "
                "formdef_version VARCHAR, xml BLOB, downloaded_at TIMESTAMP, "
                "PRIMARY KEY (alias, formdef_version))"
            )
            conn.execute(
                "INSERT INTO form_definitions VALUES "
                "('farm', 'farm', '3', '<v3/>'::BLOB, '2026-11-19 00:00:00')"
            )

        assert load_form_definition("p", "farm") == (b"<v3/>", None)

        save_form_definition("p", "farm", "farm", "4", b"<v4/>", b"s-v4")
        assert load_form_definition("p", "farm") == (b"<v4/>", b"s-v4")
