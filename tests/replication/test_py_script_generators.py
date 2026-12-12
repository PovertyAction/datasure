"""Tests for Python script generators (corrections, master).

The parity tests run the generated ``4_corrections.py`` and compare what it
writes with what the app's own correction code returns.
"""

from __future__ import annotations

import ast
import runpy

import polars as pl
import pytest
from polars.testing import assert_frame_equal

from datasure.processing.corrections import CorrectionProcessor
from datasure.replication.py_script_generators import (
    SCRIPT_EXT_PY,
    _emit_py,
    generate_corrections_script_py,
    generate_master_script_py,
)


def test_script_ext():
    assert SCRIPT_EXT_PY == "py"


# ---------------------------------------------------------------------------
# _emit_py
# ---------------------------------------------------------------------------


class TestEmitPy:
    def test_modify_value_is_written_as_text(self):
        lines = _emit_py("modify value", "key", "k1", "age", "26", "typo")
        assert lines[1] == "df = _set_value(df, 'k1', 'age', '26')"

    def test_remove_value(self):
        lines = _emit_py("remove value", "key", "k1", "age", None, "bad data")
        joined = "\n".join(lines)
        assert ".then(None)" in joined

    def test_remove_row(self):
        lines = _emit_py("remove row", "key", "k1", None, None, "duplicate")
        joined = "\n".join(lines)
        assert "df = df.filter(pl.col(KEY) != 'k1')" in joined

    def test_unknown_action_returns_empty(self):
        assert _emit_py("unknown action", "key", "k1", None, None, "") == []

    def test_accept_returns_empty(self):
        assert _emit_py("accept", "key", "k1", "age", None, "verified") == []

    def test_modify_value_without_new_value_returns_empty(self):
        assert _emit_py("modify value", "key", "k1", "age", None, "") == []

    def test_a_reason_with_a_line_break_stays_a_comment(self):
        lines = _emit_py("remove row", "key", "k1", None, None, "dup\nimport os")
        assert lines[0] == "# remove row: key=='k1' | dup import os"


# ---------------------------------------------------------------------------
# generate_corrections_script_py
# ---------------------------------------------------------------------------

_PREPPED = pl.DataFrame(
    {
        "key": ["k1", "k2", "k3", "k4"],
        "phone": ["0700000001", "0700000002", "0700000003", "0700000004"],
        "age": [30, 41, 52, 63],
        "weight": [60.5, 70.0, 80.25, None],
    }
)


def _log(*rows: tuple) -> pl.DataFrame:
    """Correction log from (action, KEY, column, new_value[, status]) rows."""
    return pl.DataFrame(
        {
            "action": [r[0] for r in rows],
            "KEY": [r[1] for r in rows],
            "column": [r[2] for r in rows],
            "new_value": [r[3] for r in rows],
            "reason": ["" for _ in rows],
            "status": [r[4] if len(r) > 4 else "Successful" for r in rows],
        },
        schema_overrides={"column": pl.String, "new_value": pl.String},
    )


def _run(tmp_path, log: pl.DataFrame) -> pl.DataFrame:
    """Run the generated 4_corrections.py on ``_PREPPED``; return what it writes."""
    script = generate_corrections_script_py(log, "key", "P", "S", "1.0.0")
    pkg = tmp_path / "pkg"
    for folder in ("2_scripts", "3_data/2_intermediate", "3_data/3_final"):
        (pkg / folder).mkdir(parents=True)
    _PREPPED.write_parquet(
        pkg / "3_data" / "2_intermediate" / "s_prepped_replicated.parquet"
    )
    path = pkg / "2_scripts" / "4_corrections.py"
    path.write_text(script, encoding="utf-8")
    runpy.run_path(str(path))
    return pl.read_parquet(
        pkg / "3_data" / "3_final" / "s_corrected_replicated.parquet"
    )


class TestCorrectionsScriptMatchesApp:
    """The script's result equals what the app's own correction code gives."""

    @pytest.mark.parametrize(
        ("column", "new_value"),
        [
            ("phone", "0712345678"),  # leading zero kept in a text column
            ("phone", "007"),
            ("phone", "5.50"),
            ("phone", "nan"),  # was written as the bare name: NameError
            ("phone", "inf"),
            ("phone", "hello"),
            ("age", "26"),
            ("weight", "61.5"),
            ("weight", "70"),
        ],
    )
    def test_modify_value(self, tmp_path, column, new_value):
        expected = CorrectionProcessor._apply_modify_value(
            None, _PREPPED, "key", "k1", column, new_value
        )
        result = _run(tmp_path, _log(("modify value", "k1", column, new_value)))
        assert_frame_equal(result, expected)
        assert result.schema == _PREPPED.schema

    def test_text_value_is_not_turned_into_a_number(self, tmp_path):
        result = _run(tmp_path, _log(("modify value", "k1", "phone", "007")))
        assert result["phone"][0] == "007"

    def test_remove_value_and_remove_row(self, tmp_path):
        log = _log(
            ("remove value", "k1", "age", None), ("remove row", "k2", None, None)
        )
        result = _run(tmp_path, log)
        assert result["key"].to_list() == ["k1", "k3", "k4"]
        assert result["age"].to_list() == [None, 52, 63]

    def test_failed_corrections_are_skipped(self, tmp_path):
        """A correction DataSure could not apply changed nothing there.

        One names a column prep removed, which would stop the script.
        """
        log = _log(
            ("modify value", "k1", "removed_column", "1", "Failed"),
            ("modify value", "k2", "age", "99", "Failed"),
            ("remove row", "k3", None, None, "Failed"),
            ("modify value", "k4", "age", "64"),
        )
        result = _run(tmp_path, log)
        assert result["key"].to_list() == ["k1", "k2", "k3", "k4"]
        assert result["age"].to_list() == [30, 41, 52, 64]

    def test_a_skipped_correction_is_named_in_the_script(self):
        log = _log(("modify value", "k2", "age", "99", "Failed"))
        script = generate_corrections_script_py(log, "key", "P", "S", "1.0.0")
        ast.parse(script)
        assert "# modify value: key=='k2' | age" in script
        assert "Skipped: this correction failed" in script
        assert "_set_value(" not in script

    def test_accept_rows_change_nothing(self, tmp_path):
        result = _run(tmp_path, _log(("accept", "k1", "age", None)))
        assert_frame_equal(result, _PREPPED)

    def test_a_log_without_a_status_column_is_applied(self, tmp_path):
        log = _log(("modify value", "k1", "age", "26")).drop("status")
        assert _run(tmp_path, log)["age"][0] == 26


class TestGenerateCorrectionsScriptPy:
    def test_no_key_col_is_noop(self):
        script = generate_corrections_script_py(pl.DataFrame(), "", "P", "S", "1.0.0")
        ast.parse(script)
        assert "no-op" in script

    def test_empty_log_returns_valid_script(self):
        script = generate_corrections_script_py(
            pl.DataFrame(), "key", "P", "S", "1.0.0"
        )
        ast.parse(script)
        assert "No corrections recorded" in script

    def test_corrections_translated(self):
        log = _log(
            ("modify value", "k1", "age", "26"), ("remove row", "k2", None, None)
        )
        script = generate_corrections_script_py(log, "key", "P", "S", "1.0.0")
        ast.parse(script)
        assert "KEY = 'key'" in script
        assert "df = _set_value(df, 'k1', 'age', '26')" in script
        assert "df = df.filter(pl.col(KEY) != 'k2')" in script

    def test_names_with_line_breaks_stay_in_the_header_comment(self):
        script = generate_corrections_script_py(
            pl.DataFrame(), "key", "P\nimport os", "S\r\nprint(1)", "1.0.0"
        )
        header = script[: script.index("from pathlib")]
        ast.parse(header)
        assert "# Project: P import os\n" in header
        assert "# Survey: S print(1)\n" in header

    def test_reads_and_writes_the_replicated_files(self):
        """It never overwrites the bundled copies of DataSure's own data."""
        script = generate_corrections_script_py(
            pl.DataFrame(), "key", "P", "S", "1.0.0"
        )
        code = script[script.index("PREPPED = (") :]
        assert '"s_prepped_replicated.parquet"' in code
        assert '"s_corrected_replicated.parquet"' in code
        assert '"s_corrected.parquet"' not in code
        assert '"s_prepped.parquet"' not in code


# ---------------------------------------------------------------------------
# generate_master_script_py
# ---------------------------------------------------------------------------


class TestGenerateMasterScriptPy:
    @pytest.fixture()
    def script(self):
        return generate_master_script_py("Test Project", "Baseline Survey", "1.0.0")

    def test_returns_string(self, script):
        assert isinstance(script, str)

    def test_parses_as_valid_python(self, script):
        ast.parse(script)

    def test_runs_steps_in_order(self, script):
        steps_block = script[script.index("STEPS = [") :]
        idx_prepare = steps_block.index("3_prepare_data.py")
        idx_corrections = steps_block.index("4_corrections.py")
        assert idx_prepare < idx_corrections

    def test_no_import_step(self, script):
        # The raw dataset is already bundled as a correctly-typed Parquet
        # file, so there's nothing for a Python import step to do.
        steps_block = script[script.index("STEPS = [") :]
        assert "2_import_data" not in steps_block

    def test_no_install_packages_step(self, script):
        assert "install_packages" not in script

    def test_steps_invoked_via_uv_run(self, script):
        # Each step must go through `uv run` (not the current interpreter)
        # so its own PEP 723 inline dependencies are honored.
        assert '["uv", "run", str(SCRIPTS_DIR / step)]' in script
        assert "sys.executable" not in script

    def test_does_not_import_unused_sys(self, script):
        assert "import sys" not in script
