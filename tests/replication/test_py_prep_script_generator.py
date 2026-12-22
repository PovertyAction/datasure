"""Tests for the Python/Polars prep script generator.

The parity tests run the generated ``3_prepare_data.py`` and compare what it
writes with what the app's own prep operation returns for the same step, so
a translation that parses but keeps the wrong rows fails.
"""

from __future__ import annotations

import ast
import json
import runpy
from datetime import date

import polars as pl
import pytest
from polars.testing import assert_frame_equal

from datasure.processing.prep import (
    AddNewColumnOperation,
    RemoveRowsOperation,
    RenameColumnsOperation,
    TransformColumnsOperation,
)
from datasure.replication.prep_script_generator import _UntranslatableStepError
from datasure.replication.py_prep_script_generator import (
    _py_add_column,
    _py_remove_columns,
    _py_remove_rows,
    _py_transform_column,
    generate_prepare_data_script_py,
)
from datasure.utils.prep_utils import PrepActionResult

_OPERATIONS = {
    "remove row(s)": RemoveRowsOperation,
    "transform column(s)": TransformColumnsOperation,
    "add new column": AddNewColumnOperation,
    "rename column(s)": RenameColumnsOperation,
}


def _prep_log(*steps: dict, status: str | None = None) -> pl.DataFrame:
    log = pl.DataFrame(
        {
            "action": [s["action"] for s in steps],
            "description": [s.get("description", "") for s in steps],
            "prep_args": [json.dumps(s, default=str) for s in steps],
            "action_index": list(range(len(steps))),
        }
    )
    if status is not None:
        log = log.with_columns(pl.lit(status).alias("status"))
    return log


def _run_script(tmp_path, raw: pl.DataFrame, script: str) -> pl.DataFrame:
    """Run ``script`` as the package's 3_prepare_data.py and return its output."""
    pkg = tmp_path / "pkg"
    for folder in ("2_scripts", "3_data/1_raw", "3_data/2_intermediate"):
        (pkg / folder).mkdir(parents=True)
    raw.write_parquet(pkg / "3_data" / "1_raw" / "s_raw.parquet")
    path = pkg / "2_scripts" / "3_prepare_data.py"
    path.write_text(script, encoding="utf-8")
    runpy.run_path(str(path))
    return pl.read_parquet(
        pkg / "3_data" / "2_intermediate" / "s_prepped_replicated.parquet"
    )


def _assert_same_as_app(tmp_path, raw: pl.DataFrame, step: dict) -> pl.DataFrame:
    """The generated script and the app agree on ``step``; returns the result."""
    warnings: list[str] = []
    script = generate_prepare_data_script_py(
        _prep_log(step), "P", "S", "1.0.0", on_warning=warnings.append
    )
    assert warnings == []
    expected, _ = _OPERATIONS[step["action"]]().execute(raw, PrepActionResult(**step))
    result = _run_script(tmp_path, raw, script)
    assert_frame_equal(result, expected)
    return result


# ---------------------------------------------------------------------------
# Remove columns
# ---------------------------------------------------------------------------


class TestPyRemoveColumns:
    def test_drops_listed_columns(self):
        lines = _py_remove_columns({"source_columns": ["a", "b"]}, "")
        assert lines == ["df = df.drop(['a', 'b'])"]


# ---------------------------------------------------------------------------
# Remove rows: the script removes the rows the app removes
# ---------------------------------------------------------------------------

_RAW = pl.DataFrame(
    {
        "age": [10, 65, None, 70, 20, 65],
        "score": [65, 1, 2, None, 15, 99],
        "name": ["foo", "", None, "food", "bar", "Foo"],
        "seen": [
            date(2026, 1, 1),
            date(2026, 2, 1),
            None,
            date(2026, 3, 1),
            date(2026, 4, 1),
            date(2026, 5, 1),
        ],
    }
)


class TestRemoveRowsByIndexMatchesApp:
    @pytest.mark.parametrize(
        "value",
        [[2], ["1:3"], ["-2"], ["3:-1"], ["-3:-2"], ["0", "4:99"], [","], []],
    )
    def test_same_rows_as_the_app(self, tmp_path, value):
        """Negative positions count back from the end, as in the app (KI-034)."""
        step = {"action": "remove row(s)", "method": "by row index", "value": value}
        _assert_same_as_app(tmp_path, _RAW, step)

    def test_negative_index_removes_the_last_rows(self, tmp_path):
        step = {"action": "remove row(s)", "method": "by row index", "value": ["-2:-1"]}
        assert _assert_same_as_app(tmp_path, _RAW, step).height == _RAW.height - 2

    def test_a_value_that_is_not_a_row_index_is_untranslatable(self):
        with pytest.raises(_UntranslatableStepError, match="not a valid row index"):
            _py_remove_rows({"method": "by row index", "value": ["1.5"]}, "")


class TestRemoveRowsByConditionMatchesApp:
    @pytest.mark.parametrize(
        ("condition", "value", "cols"),
        [
            ("value is missing", None, ["age"]),
            ("value is missing", None, ["age", "score"]),
            ("value is missing", None, ["name"]),  # "" counts as missing
            ("value is not missing", None, ["age"]),
            ("value is not missing", None, ["age", "score"]),
            ("value is equal to", [65], ["age"]),
            ("value is equal to", [65], ["age", "score"]),
            ("value is equal to", ["foo", "bar"], ["name"]),
            ("value is not equal to", [65], ["age"]),
            ("value is not equal to", [65], ["age", "score"]),
            ("value is greater than", [20], ["age"]),
            ("value is greater than", [20], ["age", "score"]),
            ("value is greater than or equal to", [65], ["age"]),
            ("value is less than", [65], ["age"]),
            ("value is less than or equal to", [65], ["age", "score"]),
            ("value is greater than", ["2026-02-15"], ["seen"]),
            ("value is between", [15, 65], ["age"]),
            ("value is between", [15, 65], ["age", "score"]),
            ("value is between", ["2026-02-01", "2026-04-01"], ["seen"]),
            ("value is not between", [15, 65], ["age"]),
            ("value is not between", [15, 65], ["age", "score"]),
            ("value is like", "foo", ["name"]),
            ("value is like", "^[Ff]oo", ["name", "name"]),
            ("value is not like", "foo", ["name"]),
        ],
    )
    def test_same_rows_as_the_app(self, tmp_path, condition, value, cols):
        step = {
            "action": "remove row(s)",
            "method": "by condition",
            "condition": condition,
            "source_columns": cols,
            "value": value,
        }
        _assert_same_as_app(tmp_path, _RAW, step)

    def test_equal_to_removes_the_matching_rows(self, tmp_path):
        """It used to keep only the rows it was asked to remove."""
        step = {
            "action": "remove row(s)",
            "method": "by condition",
            "condition": "value is equal to",
            "source_columns": ["age"],
            "value": [65],
        }
        result = _assert_same_as_app(tmp_path, _RAW, step)
        assert result["age"].to_list() == [10, None, 70, 20]

    def test_unknown_condition_is_untranslatable(self):
        args = {
            "method": "by condition",
            "condition": "value is unknowable",
            "source_columns": ["age"],
            "value": [1],
        }
        with pytest.raises(_UntranslatableStepError, match="unknown condition"):
            _py_remove_rows(args, "")

    def test_missing_cols_or_condition_is_untranslatable(self):
        with pytest.raises(_UntranslatableStepError):
            _py_remove_rows({"method": "by condition"}, "")


# ---------------------------------------------------------------------------
# Transform columns
# ---------------------------------------------------------------------------


class TestTransformMatchesApp:
    def _step(self, column: str, method: str) -> dict:
        return {
            "action": "transform column(s)",
            "source_columns": [column],
            "method": method,
        }

    @pytest.mark.parametrize(
        ("column", "values"),
        [
            ("whole", [12.0, 3.5, None]),  # 12.0 -> "12"
            ("count", [1, 2, None]),
            ("flag", [True, False, None]),
        ],
    )
    def test_to_string(self, tmp_path, column, values):
        raw = pl.DataFrame({column: values})
        result = _assert_same_as_app(tmp_path, raw, self._step(column, "to string"))
        assert result.schema[column] == pl.String

    @pytest.mark.parametrize(
        ("method", "value"),
        [("replace", [".", "$1"]), ("replace", ['"', "'"]), ("strip", ['-."'])],
    )
    def test_replace_and_strip(self, tmp_path, method, value):
        raw = pl.DataFrame({"code": ['-a.b.c."', "plain", None]})
        step = self._step("code", method) | {"value": value}
        result = _assert_same_as_app(tmp_path, raw, step)
        assert result["code"][0] != raw["code"][0]

    def test_to_number(self, tmp_path):
        raw = pl.DataFrame({"n": ["1", "20", None]})
        result = _assert_same_as_app(tmp_path, raw, self._step("n", "to number"))
        assert result["n"].to_list() == [1, 20, None]

    @pytest.mark.parametrize(
        "values",
        [
            ["3/15/2026 17:28", "12/1/2026 9:05"],  # no seconds
            ["18aug2025 19:49", None],
            ["2025-08-18 19:49", "2025-08-19 07:01"],
            ["18-aug-2025 19:49:00"],
            ["2025-08-18"],
        ],
    )
    def test_string_to_datetime(self, tmp_path, values):
        """Every format the app parses, including those without seconds."""
        raw = pl.DataFrame({"when": values})
        result = _assert_same_as_app(
            tmp_path, raw, self._step("when", "string to datetime")
        )
        assert result["when"].null_count() == raw["when"].null_count()


class TestPyTransformColumn:
    def test_trim(self):
        lines = _py_transform_column({"source_columns": ["name"], "method": "trim"}, "")
        assert "str.strip_chars()" in lines[0]
        assert "alias('name')" in lines[0]

    def test_uppercase(self):
        lines = _py_transform_column(
            {"source_columns": ["name"], "method": "uppercase"}, ""
        )
        assert "str.to_uppercase()" in lines[0]

    def test_floor(self):
        lines = _py_transform_column({"source_columns": ["x"], "method": "floor"}, "")
        assert "floor()" in lines[0]

    def test_day_of_month(self):
        lines = _py_transform_column(
            {"source_columns": ["dob"], "method": "day of month"}, ""
        )
        assert "dt.day()" in lines[0]

    def test_string_to_number(self):
        lines = _py_transform_column(
            {"source_columns": ["x"], "method": "string to number"}, ""
        )
        assert "cast(pl.Float64, strict=False)" in lines[0]

    def test_add_arithmetic(self):
        lines = _py_transform_column(
            {"source_columns": ["x"], "method": "add", "value": [5]}, ""
        )
        assert "+ 5" in lines[0]

    def test_string_to_date_uses_helper(self):
        lines = _py_transform_column(
            {"source_columns": ["dob"], "method": "string to date"}, ""
        )
        assert "_parse_flexible_datetime(df, 'dob')" in lines[0]

    def test_get_dummies(self):
        lines = _py_transform_column(
            {"source_columns": ["cat"], "method": "get dummies"}, ""
        )
        assert lines == ["df = df.to_dummies(columns=['cat'])"]

    def test_substring(self):
        lines = _py_transform_column(
            {"source_columns": ["x"], "method": "substring", "value": [0, 3]}, ""
        )
        assert "str.slice(0, 3)" in lines[0]

    def test_unknown_method_is_untranslatable(self):
        with pytest.raises(_UntranslatableStepError, match="teleport"):
            _py_transform_column({"source_columns": ["x"], "method": "teleport"}, "")


# ---------------------------------------------------------------------------
# Add and rename columns
# ---------------------------------------------------------------------------


class TestPyAddColumn:
    def test_constant_numeric(self):
        lines = _py_add_column(
            {"column_names": "flag", "method": "constant", "value": ["1"]}, ""
        )
        assert lines == ["df = df.with_columns(pl.lit(1).alias('flag'))"]

    def test_constant_string(self):
        lines = _py_add_column(
            {"column_names": "note", "method": "constant", "value": ["hi"]}, ""
        )
        assert "pl.lit('hi')" in lines[0]

    def test_index(self):
        lines = _py_add_column({"column_names": "idx", "method": "index"}, "")
        assert lines == ["df = df.with_row_index('idx')"]

    def test_sum(self):
        lines = _py_add_column(
            {
                "column_names": "total",
                "method": "sum",
                "source_columns": ["a", "b"],
            },
            "",
        )
        joined = "\n".join(lines)
        assert "pl.sum_horizontal(['a', 'b'])" in joined

    def test_diff(self):
        lines = _py_add_column(
            {
                "column_names": "delta",
                "method": "diff",
                "source_columns": ["a", "b"],
            },
            "",
        )
        joined = "\n".join(lines)
        assert "pl.col('a') - pl.col('b')" in joined

    def test_uuid_seeded_on_survey_name(self):
        lines = _py_add_column(
            {"column_names": "uid", "method": "uuid"}, "", seed="Baseline Survey"
        )
        joined = "\n".join(lines)
        assert "'Baseline Survey'" in joined
        assert "hashlib" in joined

    def test_uuid_keeps_a_column_named_idx(self, tmp_path):
        """The temporary index uses the app's name, so ``__idx__`` survives."""
        raw = pl.DataFrame({"__idx__": ["a", "b"]})
        step = {"action": "add new column", "column_names": "uid", "method": "uuid"}
        script = generate_prepare_data_script_py(_prep_log(step), "P", "S", "1.0.0")
        result = _run_script(tmp_path, raw, script)
        assert result.columns == ["__idx__", "uid"]
        assert result["__idx__"].to_list() == ["a", "b"]
        assert result["uid"].n_unique() == 2

    def test_random(self):
        lines = _py_add_column({"column_names": "r", "method": "random"}, "")
        joined = "\n".join(lines)
        assert "random.random()" in joined

    def test_unknown_method_is_untranslatable(self):
        args = {"column_names": "x", "method": "levitate", "source_columns": ["a"]}
        with pytest.raises(_UntranslatableStepError, match="levitate"):
            _py_add_column(args, "")

    def test_copy_of_column_matches_app(self, tmp_path):
        step = {
            "action": "add new column",
            "method": "copy of column",
            "column_names": "age_copy",
            "source_columns": ["age"],
        }
        result = _assert_same_as_app(tmp_path, _RAW, step)
        assert result.columns[:2] == ["age", "age_copy"]

    def test_count_skips_missing_values_as_the_app_does(self, tmp_path):
        raw = pl.DataFrame({"a": [1, None, None], "b": [2, 3, None]})
        step = {
            "action": "add new column",
            "method": "count",
            "column_names": "n",
            "source_columns": ["a", "b"],
        }
        result = _assert_same_as_app(tmp_path, raw, step)
        assert result["n"].to_list() == [2, 1, 0]


class TestRenameMatchesApp:
    def test_by_name_swap(self, tmp_path):
        """Renames apply at once, so a swap comes out as in the app."""
        step = {
            "action": "rename column(s)",
            "method": "by name",
            "value": [["age", "score"], ["score", "age"]],
            "source_columns": ["age", "score"],
            "column_names": ["score", "age"],
        }
        result = _assert_same_as_app(tmp_path, _RAW, step)
        assert result.columns[:2] == ["score", "age"]


# ---------------------------------------------------------------------------
# generate_prepare_data_script_py
# ---------------------------------------------------------------------------


class TestGeneratePrepareDataScriptPy:
    def test_empty_log_returns_valid_script(self):
        script = generate_prepare_data_script_py(pl.DataFrame(), "P", "S", "1.0.0")
        ast.parse(script)
        assert "No preparation steps recorded" in script

    def test_empty_log_copies_raw(self, tmp_path):
        script = generate_prepare_data_script_py(pl.DataFrame(), "P", "S", "1.0.0")
        assert_frame_equal(_run_script(tmp_path, _RAW, script), _RAW)

    def test_output_does_not_overwrite_the_bundled_prepped_file(self):
        script = generate_prepare_data_script_py(pl.DataFrame(), "P", "S", "1.0.0")
        out = script[script.index("OUT = (") : script.index("df = pl.read_parquet")]
        assert '"s_prepped_replicated.parquet"' in out
        assert '"s_prepped.parquet"' not in out

    def test_file_names_use_the_package_builders_survey_id(self):
        """A hyphen becomes an underscore, as in the bundled file names."""
        script = generate_prepare_data_script_py(
            pl.DataFrame(), "P", "Round-2 Survey", "1.0.0"
        )
        assert '"round_2_survey_raw.parquet"' in script

    def test_full_log_parses_and_contains_steps(self):
        prep_log = _prep_log(
            {"action": "remove column(s)", "source_columns": ["junk"]},
            {
                "action": "remove row(s)",
                "method": "by condition",
                "condition": "value is greater than",
                "source_columns": ["age"],
                "value": [65],
            },
            {
                "action": "transform column(s)",
                "source_columns": ["name"],
                "method": "trim",
            },
            {
                "action": "add new column",
                "column_names": "total",
                "method": "sum",
                "source_columns": ["a", "b"],
            },
            {
                "action": "transform column(s)",
                "source_columns": ["cat"],
                "method": "get dummies",
            },
        )
        script = generate_prepare_data_script_py(prep_log, "P", "S", "1.0.0")
        ast.parse(script)
        assert "df = df.drop(['junk'])" in script
        assert "to_dummies(columns=['cat'])" in script

    def test_helpers_only_included_when_needed(self):
        trim = {
            "action": "transform column(s)",
            "source_columns": ["name"],
            "method": "trim",
        }
        script = generate_prepare_data_script_py(_prep_log(trim), "P", "S", "1.0.0")
        assert "def _" not in script

        parse_date = {**trim, "source_columns": ["dob"], "method": "string to date"}
        script = generate_prepare_data_script_py(
            _prep_log(parse_date), "P", "S", "1.0.0"
        )
        ast.parse(script)
        assert "def _parse_flexible_datetime(" in script
        assert "def _remove_rows(" not in script

    def test_a_failed_step_is_skipped(self, tmp_path):
        """A step that failed in DataSure changed nothing there."""
        step = {"action": "remove column(s)", "source_columns": ["gone"]}
        script = generate_prepare_data_script_py(
            _prep_log(step, status="Failed"), "P", "S", "1.0.0"
        )
        assert "df.drop" not in script
        assert "Skipped: this step failed" in script
        assert_frame_equal(_run_script(tmp_path, _RAW, script), _RAW)

    def test_a_description_with_a_line_break_stays_a_comment(self):
        step = {
            "action": "remove column(s)",
            "source_columns": ["a"],
            "description": "drop a\nimport os",
        }
        script = generate_prepare_data_script_py(_prep_log(step), "P", "S", "1.0.0")
        assert "# Step 1: drop a import os" in script
        assert "\nimport os" not in script


class TestUuidStepWarns:
    """A uuid column is translated, but the page says its values will differ."""

    def _warnings(self, step: dict, status: str | None = None) -> list[str]:
        warnings: list[str] = []
        generate_prepare_data_script_py(
            _prep_log(step, status=status),
            "P",
            "S",
            "1.0.0",
            on_warning=warnings.append,
        )
        return warnings

    def test_uuid_step_warns(self):
        warnings = self._warnings(
            {"action": "add new column", "column_names": "uid", "method": "uuid"}
        )
        assert len(warnings) == 1
        assert "Step 1" in warnings[0]
        assert "UUID" in warnings[0]
        assert "survey name" in warnings[0]

    def test_other_add_column_steps_do_not_warn(self):
        step = {"action": "add new column", "column_names": "i", "method": "index"}
        assert self._warnings(step) == []

    def test_failed_uuid_step_does_not_warn(self):
        step = {"action": "add new column", "column_names": "uid", "method": "uuid"}
        assert self._warnings(step, status="Failed") == []


class TestUntranslatedStepsWarn:
    """Each step left as a NOTE is reported through on_warning."""

    def _build(self, *steps: dict) -> tuple[str, list[str]]:
        warnings: list[str] = []
        script = generate_prepare_data_script_py(
            _prep_log(*steps), "P", "S", "1.0.0", on_warning=warnings.append
        )
        ast.parse(script)
        return script, warnings

    @pytest.mark.parametrize(
        "step",
        [
            {"action": "levitate row(s)"},
            {
                "action": "transform column(s)",
                "source_columns": ["x"],
                "method": "teleport",
            },
            {"action": "add new column", "column_names": "x", "method": "levitate"},
            {"action": "remove row(s)", "method": "by condition"},
            {"action": "remove row(s)", "method": "by row index", "value": ["a:b:c"]},
            {"action": "rename column(s)", "method": "by name"},
        ],
    )
    def test_note_and_warning(self, step):
        script, warnings = self._build({**step, "description": "the step"})
        assert "# NOTE: step 1 could not be translated" in script
        assert len(warnings) == 1
        assert "Step 1 (the step) could not be translated to Python" in warnings[0]
        assert "`3_prepare_data.py`" in warnings[0]

    def test_translated_steps_do_not_warn(self):
        _, warnings = self._build(
            {"action": "remove column(s)", "source_columns": ["a"]}
        )
        assert warnings == []

    def test_no_callback_still_writes_the_note(self):
        script = generate_prepare_data_script_py(
            _prep_log({"action": "levitate row(s)"}), "P", "S", "1.0.0"
        )
        assert "NOTE: step 1 could not be translated (unknown action" in script
