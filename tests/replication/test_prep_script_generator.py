"""Tests for the Stata prep script generator."""

from __future__ import annotations

import json

import polars as pl
import pytest

from datasure.processing.row_index import parse_row_indices, resolve_row_positions
from datasure.replication.prep_script_generator import (
    _col_list,
    _cols,
    _fmt_val,
    _is_numeric_val,
    _stata_add_column,
    _stata_remove_columns,
    _stata_remove_rows,
    _stata_str_literal,
    _stata_transform_column,
    _UntranslatableStepError,
    _val,
    _val_list,
    generate_prepare_data_script,
    prep_log_source_names,
)

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


class TestCols:
    def test_list_source_columns(self):
        assert _cols({"source_columns": ["a", "b"]}) == ["a", "b"]

    def test_string_source_columns(self):
        assert _cols({"source_columns": "x"}) == ["x"]

    def test_missing_key_returns_empty(self):
        assert _cols({}) == []

    def test_none_returns_empty(self):
        assert _cols({"source_columns": None}) == []


class TestVal:
    def test_returns_value(self):
        assert _val({"value": 42}) == 42

    def test_missing_returns_none(self):
        assert _val({}) is None


class TestValList:
    def test_list_value(self):
        assert _val_list({"value": [1, 2]}) == [1, 2]

    def test_scalar_wrapped_in_list(self):
        assert _val_list({"value": 5}) == [5]

    def test_none_returns_empty(self):
        assert _val_list({}) == []

    def test_explicit_none_returns_empty(self):
        assert _val_list({"value": None}) == []


class TestIsNumericVal:
    def test_integer_string(self):
        assert _is_numeric_val("1") is True

    def test_float_string(self):
        assert _is_numeric_val("3.14") is True

    def test_int(self):
        assert _is_numeric_val(5) is True

    def test_alpha_string(self):
        assert _is_numeric_val("abc") is False


class TestFmtVal:
    def test_numeric_string_unquoted(self):
        assert _fmt_val("42") == "42"

    def test_text_string_quoted(self):
        assert _fmt_val("hello") == '"hello"'

    def test_numeric_int(self):
        assert _fmt_val(10) == "10"


class TestColList:
    def test_single_col(self):
        assert _col_list(["age"]) == "age"

    def test_multiple_cols(self):
        assert _col_list(["a", "b", "c"]) == "a b c"

    def test_empty(self):
        assert _col_list([]) == ""


# ---------------------------------------------------------------------------
# Stata emitters
# ---------------------------------------------------------------------------


class TestStataRemoveColumns:
    def test_single_column(self):
        lines = _stata_remove_columns({"source_columns": ["age"]}, "")
        assert lines == ["drop age"]

    def test_multiple_columns(self):
        lines = _stata_remove_columns({"source_columns": ["a", "b"]}, "")
        assert lines == ["drop a b"]


class TestStataRemoveRows:
    @pytest.mark.parametrize(
        ("value", "expected"),
        [
            # DataSure counts rows from 0, Stata from 1
            ([5], "drop if _n == 6"),
            (["0"], "drop if _n == 1"),
            (["0:30"], "drop if inrange(_n, 1, 31)"),
            # Negative positions count back from _N
            (["-1"], "drop if _n == _N"),
            (["-5"], "drop if _n == _N - 4"),
            (["5:-2"], "drop if inrange(_n, 6, _N - 1)"),
            (["-3:-2"], "drop if inrange(_n, _N - 2, _N - 1)"),
            # Several values all refer to positions before the step
            ([1, 3], "drop if _n == 2 | _n == 4"),
            (["1", "-1"], "drop if _n == 2 | _n == _N"),
            (
                ["2:4", "-3:-2"],
                "drop if inrange(_n, 3, 5) | inrange(_n, _N - 2, _N - 1)",
            ),
            ([1, "7:-1"], "drop if _n == 2 | inrange(_n, 8, _N)"),
            # Prep logs from earlier versions
            (["0", ",", None, "2"], "drop if _n == 1 | _n == 3"),
        ],
    )
    def test_by_index(self, value, expected):
        lines = _stata_remove_rows({"method": "by row index", "value": value}, "")
        assert lines == [expected]

    @pytest.mark.parametrize(
        ("value", "expected_drop"),
        [
            # Range past the end: DataSure keeps it to the rows it has
            (["0:30"], set(range(10))),
            (["100:99999"], set()),
            # Mixed-sign span that resolves reversed: nothing
            (["-3:5"], set()),
            # Single value outside the data: nothing
            (["-20"], set()),
            (["20"], set()),
            (["8:-1"], {8, 9}),
        ],
    )
    def test_by_index_matches_datasure_out_of_range(self, value, expected_drop):
        # Stata's `in` stops with r(198) on these; `drop if` must select the
        # same rows DataSure does. Evaluate the emitted condition in Python.
        n_rows = 10
        assert resolve_row_positions(parse_row_indices(value), n_rows) == expected_drop
        (line,) = _stata_remove_rows({"method": "by row index", "value": value}, "")
        assert line.startswith("drop if ")
        assert "drop in" not in line
        expr = (
            line.removeprefix("drop if ")
            .replace("|", " or ")
            .replace("_N", str(n_rows))
            .replace("inrange", "_inrange")
        )
        dropped = {
            n - 1
            for n in range(1, n_rows + 1)
            if eval(expr, {"_inrange": lambda x, a, b: a <= x <= b, "_n": n})
        }
        assert dropped == expected_drop

    def test_by_index_no_values_is_note(self):
        lines = _stata_remove_rows({"method": "by row index", "value": [","]}, "")
        assert lines[0].startswith("* NOTE")

    def test_missing_condition(self):
        lines = _stata_remove_rows(
            {"source_columns": ["col"], "condition": "value is missing"}, ""
        )
        assert lines == ["drop if missing(col)"]

    def test_not_missing_condition(self):
        lines = _stata_remove_rows(
            {"source_columns": ["col"], "condition": "value is not missing"}, ""
        )
        assert lines == ["drop if !missing(col)"]

    def test_like_condition(self):
        lines = _stata_remove_rows(
            {
                "source_columns": ["name"],
                "condition": "value is like",
                "value": ["^test"],
            },
            "",
        )
        assert lines == ['drop if regexm(name, "^test") & !missing(name)']

    def test_not_like_condition(self):
        lines = _stata_remove_rows(
            {
                "source_columns": ["name"],
                "condition": "value is not like",
                "value": ["^test"],
            },
            "",
        )
        assert lines == ['drop if !regexm(name, "^test") & !missing(name)']

    def test_between_condition(self):
        lines = _stata_remove_rows(
            {
                "source_columns": ["age"],
                "condition": "value is between",
                "value": [18, 65],
            },
            "",
        )
        assert lines == ["drop if inrange(age, 18, 65) & !missing(age)"]

    def test_not_between_condition(self):
        lines = _stata_remove_rows(
            {
                "source_columns": ["age"],
                "condition": "value is not between",
                "value": [18, 65],
            },
            "",
        )
        assert lines == ["drop if !inrange(age, 18, 65) & !missing(age)"]

    @pytest.mark.parametrize(
        ("condition", "op"),
        [
            ("value is greater than", ">"),
            ("value is greater than or equal to", ">="),
            ("value is less than", "<"),
            ("value is less than or equal to", "<="),
            ("value is equal to", "=="),
            ("value is not equal to", "!="),
        ],
    )
    def test_comparison_conditions(self, condition, op):
        lines = _stata_remove_rows(
            {
                "source_columns": ["score"],
                "condition": condition,
                "value": [100],
            },
            "",
        )
        assert lines == [f"drop if score {op} 100 & !missing(score)"]

    def test_equal_condition_text_value(self):
        lines = _stata_remove_rows(
            {
                "source_columns": ["status"],
                "condition": "value is equal to",
                "value": ["active"],
            },
            "",
        )
        assert lines == ['drop if status == "active" & !missing(status)']

    def test_equal_condition_several_values(self):
        lines = _stata_remove_rows(
            {
                "source_columns": ["code"],
                "condition": "value is equal to",
                "value": [1, 3],
            },
            "",
        )
        assert lines == ["drop if (code == 1 | code == 3) & !missing(code)"]

    def test_not_equal_condition_several_values(self):
        lines = _stata_remove_rows(
            {
                "source_columns": ["code"],
                "condition": "value is not equal to",
                "value": [1, 3],
            },
            "",
        )
        assert lines == ["drop if !(code == 1 | code == 3) & !missing(code)"]

    def test_one_line_per_column(self):
        lines = _stata_remove_rows(
            {
                "source_columns": ["a", "b"],
                "condition": "value is greater than",
                "value": [60],
            },
            "",
        )
        assert lines == [
            "drop if a > 60 & !missing(a)",
            "drop if b > 60 & !missing(b)",
        ]

    def test_one_line_per_column_missing(self):
        lines = _stata_remove_rows(
            {"source_columns": ["a", "b"], "condition": "value is not missing"},
            "",
        )
        assert lines == ["drop if !missing(a)", "drop if !missing(b)"]

    def test_no_cols_no_condition_is_untranslatable(self):
        with pytest.raises(_UntranslatableStepError):
            _stata_remove_rows({}, "")

    def test_unknown_condition_is_untranslatable(self):
        with pytest.raises(_UntranslatableStepError, match="something weird"):
            _stata_remove_rows(
                {"source_columns": ["col"], "condition": "something weird"}, ""
            )


class TestStataTransformColumn:
    def test_trim(self):
        lines = _stata_transform_column(
            {"source_columns": ["name"], "method": "trim"}, ""
        )
        assert "strtrim" in lines[0]

    def test_lowercase(self):
        lines = _stata_transform_column(
            {"source_columns": ["col"], "method": "lowercase"}, ""
        )
        assert "lower(" in lines[0]

    def test_uppercase(self):
        lines = _stata_transform_column(
            {"source_columns": ["col"], "method": "uppercase"}, ""
        )
        assert "upper(" in lines[0]

    def test_absolute_value(self):
        lines = _stata_transform_column(
            {"source_columns": ["col"], "method": "absolute value"}, ""
        )
        assert "abs(" in lines[0]

    def test_add_arithmetic(self):
        lines = _stata_transform_column(
            {"source_columns": ["col"], "method": "add", "value": [5]}, ""
        )
        assert "col + 5" in lines[0]

    def test_subtract_arithmetic(self):
        lines = _stata_transform_column(
            {"source_columns": ["col"], "method": "subtract", "value": [2]}, ""
        )
        assert "col - 2" in lines[0]

    def test_replace_method(self):
        lines = _stata_transform_column(
            {"source_columns": ["col"], "method": "replace", "value": ["old", "new"]},
            "",
        )
        assert lines == ['replace col = subinstr(col, "old", "new", .)']

    def test_replace_a_quote(self):
        lines = _stata_transform_column(
            {"source_columns": ["col"], "method": "replace", "value": ['"', "x"]}, ""
        )
        assert lines == ['replace col = subinstr(col, char(34), "x", .)']

    def test_strip(self):
        lines = _stata_transform_column(
            {"source_columns": ["col"], "method": "strip", "value": ["#]a"]}, ""
        )
        assert lines == [r'replace col = ustrregexra(col, "^[\#\]a]+|[\#\]a]+\z", "")']

    def test_substring_method(self):
        lines = _stata_transform_column(
            {"source_columns": ["col"], "method": "substring", "value": [0, 5]}, ""
        )
        assert "substr" in lines[0]

    def test_extract_pattern(self):
        lines = _stata_transform_column(
            {
                "source_columns": ["col"],
                "method": "extract pattern",
                "value": ["[0-9]+"],
            },
            "",
        )
        assert "regexm" in lines[0]

    def test_get_dummies(self):
        lines = _stata_transform_column(
            {"source_columns": ["cat"], "method": "get dummies"}, ""
        )
        assert "tabulate" in lines[0]

    def test_unknown_method_is_untranslatable(self):
        with pytest.raises(_UntranslatableStepError, match="unknown_method"):
            _stata_transform_column(
                {"source_columns": ["col"], "method": "unknown_method"}, ""
            )

    def test_string_to_number(self):
        lines = _stata_transform_column(
            {"source_columns": ["col"], "method": "string to number"}, ""
        )
        assert "destring" in lines[0]

    def test_to_string_drops_whole_float_suffix_in_text_columns(self):
        # The CSV import keeps "12.0" as text; DataSure would show "12".
        lines = _stata_transform_column(
            {"source_columns": ["hhid"], "method": "to string"}, ""
        )
        assert lines[0] == "capture confirm string variable hhid"
        assert "    quietly count if !missing(hhid) & missing(real(hhid))" in lines
        assert (
            "        quietly replace hhid = substr(hhid, 1, strlen(hhid) - 2) "
            'if substr(hhid, -2, 2) == ".0"'
        ) in lines

    def test_to_string_does_not_destring_text_columns(self):
        # destring would round IDs above 2^53 through a double.
        text = "\n".join(
            _stata_transform_column(
                {"source_columns": ["hhid"], "method": "to string"}, ""
            )
        )
        assert "destring" not in text

    def test_to_string_formats_csv_datetimes_like_datasure(self):
        # write_csv gives "2025-08-18T19:49:00.000000"; DataSure uses a space.
        lines = _stata_transform_column(
            {"source_columns": ["t"], "method": "to string"}, ""
        )
        assert (
            "    quietly count if !missing(t) & "
            '!ustrregexm(t, "^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]")'
        ) in lines
        assert (
            '        quietly replace t = substr(t, 1, 10) + " " '
            "+ substr(t, 12, .) if !missing(t)"
        ) in lines

    def test_to_string_avoids_global_macro_syntax(self):
        # A do-file would expand "$..." as a global macro.
        text = "\n".join(
            _stata_transform_column(
                {"source_columns": ["t"], "method": "to string"}, ""
            )
        )
        assert "$" not in text

    def test_to_string_formats_dates_like_datasure(self):
        # SurveyCTO dates are datetimes in DataSure, not day counts.
        text = "\n".join(
            _stata_transform_column(
                {"source_columns": ["d"], "method": "to string"}, ""
            )
        )
        assert '"%tdCCYY-NN-DD") + " 00:00:00.000000"' in text
        assert '"%tcCCYY-NN-DD_HH:MM:SS.sss") + "000"' in text

    def test_to_string_keeps_missing_values_empty(self):
        # tostring would turn missing into ".", which concat then joins.
        text = "\n".join(
            _stata_transform_column(
                {"source_columns": ["n"], "method": "to string"}, ""
            )
        )
        assert "tostring" not in text
        assert 'string(n, "%17.0g") if !missing(n)' in text

    def test_to_string_keeps_column_position(self):
        lines = _stata_transform_column(
            {"source_columns": ["n"], "method": "to string"}, ""
        )
        assert "    order `s', after(n)" in lines

    def test_to_number_maps_true_false_text(self):
        # The raw CSV holds booleans as "true"/"false" text.
        lines = _stata_transform_column(
            {"source_columns": ["consent"], "method": "to number"}, ""
        )
        assert lines[0] == "capture confirm string variable consent"
        assert '    gen byte `n\' = 1 if consent == "true"' in lines
        assert '    replace `n\' = 0 if consent == "false"' in lines

    def test_to_number_keeps_column_name_and_position(self):
        lines = _stata_transform_column(
            {"source_columns": ["consent"], "method": "to number"}, ""
        )
        assert "    order `n', after(consent)" in lines
        assert "    drop consent" in lines
        assert "    rename `n' consent" in lines

    @pytest.mark.parametrize(
        ("method", "tmp"), [("to string", "`s'"), ("to number", "`n'")]
    )
    def test_rebuilt_column_keeps_its_label(self, method, tmp):
        # A mapped column's label is its DataSure name; gen + rename drops it.
        lines = _stata_transform_column(
            {"source_columns": ["visit_date"], "method": method}, ""
        )
        saved = lines.index("    local ds_label : variable label visit_date")
        dropped = lines.index("    drop visit_date")
        renamed = lines.index(f"    rename {tmp} visit_date")
        restored = lines.index("    label variable visit_date `\"`macval(ds_label)'\"'")
        assert saved < dropped < renamed < restored

    def test_floor(self):
        lines = _stata_transform_column(
            {"source_columns": ["col"], "method": "floor"}, ""
        )
        assert "floor(" in lines[0]

    def test_year(self):
        lines = _stata_transform_column(
            {"source_columns": ["dob"], "method": "year"}, ""
        )
        assert "year(" in lines[0]


class TestStataStrLiteral:
    def test_plain_text(self):
        assert _stata_str_literal("_") == '"_"'

    def test_empty(self):
        assert _stata_str_literal("") == '""'

    def test_local_macro_syntax(self):
        assert _stata_str_literal("`v'") == 'char(96) + "v\'"'

    def test_global_macro_syntax(self):
        assert _stata_str_literal("$raw") == 'char(36) + "raw"'

    def test_quotes(self):
        assert _stata_str_literal("a\"'b") == '"a" + char(34) + "\'b"'


class TestStataAddColumn:
    def test_constant_numeric(self):
        lines = _stata_add_column(
            {"column_names": "new_col", "method": "constant", "value": [5]}, ""
        )
        assert "gen new_col = 5" in lines[0]

    def test_constant_string(self):
        lines = _stata_add_column(
            {"column_names": "new_col", "method": "constant", "value": ["hello"]}, ""
        )
        assert 'gen new_col = "hello"' in lines[0]

    def test_index(self):
        lines = _stata_add_column({"column_names": "idx", "method": "index"}, "")
        assert "gen idx = _n" in lines[0]

    def test_concat_joins_columns_skipping_empty_values(self):
        lines = _stata_add_column(
            {
                "column_names": "uid",
                "method": "concat",
                "source_columns": ["region", "hhid"],
                "value": "_",
            },
            "",
        )
        assert lines == [
            'gen uid = ""',
            "foreach v in region hhid {",
            '    replace uid = uid + cond(uid == "" | `v\' == "", "", "_") + `v\'',
            "}",
        ]

    def test_concat_without_separator(self):
        lines = _stata_add_column(
            {
                "column_names": "uid",
                "method": "concat",
                "source_columns": ["a", "b"],
                "value": None,
            },
            "",
        )
        assert 'cond(uid == "" | `v\' == "", "", "")' in lines[2]

    def test_concat_separator_is_not_expanded_as_a_macro(self):
        lines = _stata_add_column(
            {
                "column_names": "uid",
                "method": "concat",
                "source_columns": ["a", "b"],
                "value": "`v'",
            },
            "",
        )
        assert 'cond(uid == "" | `v\' == "", "", char(96) + "v\'")' in lines[2]

    def test_uuid_is_untranslatable(self):
        with pytest.raises(_UntranslatableStepError, match="uid"):
            _stata_add_column({"column_names": "uid", "method": "uuid"}, "")

    def test_random(self):
        lines = _stata_add_column({"column_names": "rnd", "method": "random"}, "")
        assert "runiform()" in lines[0]

    def test_sum_aggregation(self):
        lines = _stata_add_column(
            {"column_names": "total", "method": "sum", "source_columns": ["a", "b"]},
            "",
        )
        assert "gen total = a+b" in lines[0]

    def test_mean_aggregation(self):
        lines = _stata_add_column(
            {"column_names": "avg", "method": "mean", "source_columns": ["a", "b"]},
            "",
        )
        assert "gen avg = " in lines[0]
        assert "+ b)" in lines[0]

    def test_first(self):
        lines = _stata_add_column(
            {
                "column_names": "first_col",
                "method": "first",
                "source_columns": ["a", "b"],
            },
            "",
        )
        assert "gen first_col = a" in lines[0]

    def test_last(self):
        lines = _stata_add_column(
            {
                "column_names": "last_col",
                "method": "last",
                "source_columns": ["a", "b"],
            },
            "",
        )
        assert "gen last_col = b" in lines[0]

    def test_diff(self):
        lines = _stata_add_column(
            {"column_names": "d", "method": "diff", "source_columns": ["a", "b"]}, ""
        )
        assert "gen d = a - b" in lines[0]

    def test_quotient(self):
        lines = _stata_add_column(
            {"column_names": "q", "method": "quotient", "source_columns": ["a", "b"]},
            "",
        )
        assert "gen q = a / b" in lines[0]

    def test_unknown_method_is_untranslatable(self):
        with pytest.raises(_UntranslatableStepError, match="unknown"):
            _stata_add_column({"column_names": "nc", "method": "unknown"}, "")

    def test_min_aggregation(self):
        lines = _stata_add_column(
            {"column_names": "mn", "method": "min", "source_columns": ["a", "b"]},
            "",
        )
        assert "min(a, b)" in lines[0]

    def test_max_aggregation(self):
        lines = _stata_add_column(
            {"column_names": "mx", "method": "max", "source_columns": ["a", "b"]},
            "",
        )
        assert "max(a, b)" in lines[0]


# ---------------------------------------------------------------------------
# generate_prepare_data_script
# ---------------------------------------------------------------------------


class TestGeneratePrepareDataScript:
    def test_empty_log_returns_no_steps_message(self):
        log = pl.DataFrame(
            schema={
                "action": pl.String,
                "description": pl.String,
                "prep_args": pl.String,
                "action_index": pl.Int64,
            }
        )
        result = generate_prepare_data_script(log, "Proj", "Survey", "1.0")
        assert "No preparation steps recorded" in result

    def test_empty_log_has_header(self):
        log = pl.DataFrame(
            schema={
                "action": pl.String,
                "description": pl.String,
                "prep_args": pl.String,
                "action_index": pl.Int64,
            }
        )
        result = generate_prepare_data_script(log, "Proj", "Survey", "1.0")
        assert "Data Preparation Script" in result

    def test_remove_column_step(self):
        log = pl.DataFrame(
            {
                "action": ["remove column(s)"],
                "description": ["Drop age column"],
                "prep_args": ['{"source_columns": ["age"]}'],
                "action_index": [1],
            }
        )
        result = generate_prepare_data_script(log, "P", "S", "0.1")
        assert "drop age" in result

    def test_unknown_action_returns_note(self):
        log = pl.DataFrame(
            {
                "action": ["mystery action"],
                "description": ["Some step"],
                "prep_args": ["{}"],
                "action_index": [1],
            }
        )
        result = generate_prepare_data_script(log, "P", "S", "0.1")
        assert "unknown action" in result

    def test_dict_prep_args(self):
        log = pl.DataFrame(
            {
                "action": ["remove column(s)"],
                "description": ["Drop col"],
                "prep_args": ['{"source_columns": ["x"]}'],
                "action_index": [1],
            }
        )
        result = generate_prepare_data_script(log, "P", "S", "0.1")
        assert "drop x" in result

    def test_invalid_json_falls_back_to_empty_args(self):
        log = pl.DataFrame(
            {
                "action": ["remove column(s)"],
                "description": ["Drop col"],
                "prep_args": ["NOT_VALID_JSON"],
                "action_index": [1],
            }
        )
        # Should not crash — just emit a note since cols list will be empty
        result = generate_prepare_data_script(log, "P", "S", "0.1")
        assert isinstance(result, str)

    def test_step_comment_included(self):
        log = pl.DataFrame(
            {
                "action": ["remove column(s)"],
                "description": ["Removes old column"],
                "prep_args": ['{"source_columns": ["old"]}'],
                "action_index": [1],
            }
        )
        result = generate_prepare_data_script(log, "P", "S", "0.1")
        assert "Removes old column" in result

    def test_untranslatable_step_is_note_and_warning(self):
        log = pl.DataFrame(
            {
                "action": ["remove row(s)", "remove column(s)"],
                "description": ["Remove rows", "Drop col"],
                "prep_args": [
                    '{"method": "by row index", "value": ["abc"]}',
                    '{"source_columns": ["x"]}',
                ],
                "action_index": [1, 2],
            }
        )
        warnings: list[str] = []
        result = generate_prepare_data_script(
            log, "P", "S", "0.1", on_warning=warnings.append
        )
        assert "* NOTE: step 1 could not be translated" in result
        assert "drop x" in result
        assert len(warnings) == 1
        assert "Step 1" in warnings[0]

    @pytest.mark.parametrize(
        ("action", "prep_args", "reason"),
        [
            (
                "add new column",
                '{"column_names": "uid", "method": "uuid"}',
                "no direct Stata equivalent",
            ),
            (
                "transform column(s)",
                '{"source_columns": ["c"], "method": "unknown_method"}',
                "not supported",
            ),
            (
                "remove row(s)",
                '{"source_columns": ["c"], "condition": "something weird"}',
                "not supported",
            ),
            ("mystery action", "{}", "unknown action 'mystery action'"),
        ],
    )
    def test_unsupported_step_without_error_still_warns(
        self, action, prep_args, reason
    ):
        log = pl.DataFrame(
            {
                "action": [action, "remove column(s)"],
                "description": ["Step one", "Drop col"],
                "prep_args": [prep_args, '{"source_columns": ["x"]}'],
                "action_index": [1, 2],
            }
        )
        warnings: list[str] = []
        result = generate_prepare_data_script(
            log, "P", "S", "0.1", on_warning=warnings.append
        )
        assert "* NOTE: step 1 could not be translated" in result
        assert reason in result
        assert "drop x" in result
        assert len(warnings) == 1
        assert "Step 1 (Step one)" in warnings[0]
        assert reason in warnings[0]

    def test_empty_row_index_step_is_note_without_warning(self):
        log = pl.DataFrame(
            {
                "action": ["remove row(s)"],
                "description": ["Remove rows"],
                "prep_args": ['{"method": "by row index", "value": [","]}'],
                "action_index": [1],
            }
        )
        warnings: list[str] = []
        result = generate_prepare_data_script(
            log, "P", "S", "0.1", on_warning=warnings.append
        )
        assert "NOTE: no row indices provided" in result
        assert warnings == []

    def test_range_step_end_to_end(self):
        log = pl.DataFrame(
            {
                "action": ["remove row(s)"],
                "description": ["Remove rows"],
                "prep_args": ['{"method": "by row index", "value": ["0:30"]}'],
                "action_index": [1],
            }
        )
        result = generate_prepare_data_script(log, "P", "S", "0.1")
        assert "drop if inrange(_n, 1, 31)" in result

    def test_returns_string(self):
        log = pl.DataFrame(
            schema={
                "action": pl.String,
                "description": pl.String,
                "prep_args": pl.String,
                "action_index": pl.Int64,
            }
        )
        assert isinstance(generate_prepare_data_script(log, "P", "S", "1.0"), str)


def _log(*steps: tuple[str, dict]) -> pl.DataFrame:
    """A prep log of (action, prep_args) steps, as the Prep page saves it."""
    return pl.DataFrame(
        {
            "action": [action for action, _ in steps],
            "description": [f"step {i}" for i, _ in enumerate(steps, 1)],
            "prep_args": [json.dumps(args) for _, args in steps],
            "action_index": list(range(1, len(steps) + 1)),
        }
    )


def _copy_args(source: str, new_name: str) -> dict:
    return {
        "action": "add new column",
        "column_names": new_name,
        "method": "copy of column",
        "source_columns": [source],
    }


class TestDuplicateColumnScript:
    """A duplicate step becomes clonevar + order in prepare_data.do."""

    def test_duplicate_uses_clonevar_then_order_after_source(self):
        warnings: list[str] = []
        script = generate_prepare_data_script(
            _log(("add new column", _copy_args("age", "age_copy"))),
            "P",
            "S",
            "0.1",
            on_warning=warnings.append,
        )
        lines = [line.strip() for line in script.splitlines()]
        clone = lines.index("clonevar age_copy = age")
        assert lines[clone + 1] == "order age_copy, after(age)"
        assert warnings == []
        assert "NOTE" not in script

    def test_each_duplicate_step_is_translated(self):
        script = generate_prepare_data_script(
            _log(
                ("add new column", _copy_args("age", "age_copy")),
                ("add new column", _copy_args("hhid", "hhid_raw")),
            ),
            "P",
            "S",
            "0.1",
        )
        assert "clonevar hhid_raw = hhid" in script
        assert "order hhid_raw, after(hhid)" in script

    def test_duplicate_without_a_source_is_a_warning(self):
        warnings: list[str] = []
        args = _copy_args("age", "age_copy") | {"source_columns": []}
        script = generate_prepare_data_script(
            _log(("add new column", args)), "P", "S", "0.1", on_warning=warnings.append
        )
        assert "clonevar" not in script
        assert len(warnings) == 1

    @pytest.mark.parametrize(
        ("name", "stata"),
        [
            ("age copy", "age_copy"),
            ("1age", "_1age"),
            ("in", "in_"),
            ("x" * 33, "x" * 32),
        ],
    )
    def test_name_stata_cannot_use_gets_its_mapped_name_and_a_label(self, name, stata):
        warnings: list[str] = []
        script = generate_prepare_data_script(
            _log(("add new column", _copy_args("age", name))),
            "P",
            "S",
            "0.1",
            on_warning=warnings.append,
        )
        lines = [line.strip() for line in script.splitlines()]
        clone = lines.index(f"clonevar {stata} = age")
        assert lines[clone + 1] == f"order {stata}, after(age)"
        assert lines[clone + 2] == f'label variable {stata} "{name}"'
        assert warnings == []
        assert "NOTE" not in script

    def test_other_add_column_methods_use_the_mapped_name(self):
        warnings: list[str] = []
        args = {"column_names": "visit date", "method": "constant", "value": "1"}
        script = generate_prepare_data_script(
            _log(("add new column", args)), "P", "S", "0.1", on_warning=warnings.append
        )
        assert "gen visit_date = 1" in script
        assert warnings == []

    def test_a_given_map_is_used_for_sources_and_new_names(self):
        script = generate_prepare_data_script(
            _log(("add new column", _copy_args("visit date", "copy 1"))),
            "P",
            "S",
            "0.1",
            name_map={"visit date": "vdate", "copy 1": "vcopy"},
        )
        assert "clonevar vcopy = vdate" in script
        assert "order vcopy, after(vdate)" in script

    def test_label_text_cannot_break_out_of_its_quotes_or_expand_macros(self):
        script = generate_prepare_data_script(
            _log(("add new column", _copy_args("age", 'a "b" $c `d\''))),
            "P",
            "S",
            "0.1",
        )
        assert "label variable a__b___c__d_ \"a 'b' \\$c \\`d'\"" in script

    def test_names_stata_accepts_get_no_label(self):
        script = generate_prepare_data_script(
            _log(("add new column", _copy_args("age", "age_copy"))), "P", "S", "0.1"
        )
        assert "label variable" not in script


def _rename_args(method: str, value: list, pairs: list[tuple[str, str]]) -> dict:
    return {
        "action": "rename column(s)",
        "method": method,
        "value": value,
        "source_columns": [old for old, _ in pairs],
        "column_names": [new for _, new in pairs],
    }


def _script(*steps: tuple[str, dict], status: str | None = None) -> tuple[str, list]:
    warnings: list[str] = []
    log = _log(*steps)
    if status:
        log = log.with_columns(pl.lit(status).alias("status"))
    script = generate_prepare_data_script(
        log, "P", "S", "0.1", on_warning=warnings.append
    )
    return script, warnings


class TestPrepLogSourceNames:
    """The imported name of each column a rename step changed."""

    def test_empty_log(self):
        assert prep_log_source_names(pl.DataFrame()) == {}

    def test_one_rename(self):
        log = _log(("rename column(s)", _rename_args("by name", [], [("a", "b")])))
        assert prep_log_source_names(log) == {"b": "a"}

    def test_chained_renames_map_back_to_the_imported_name(self):
        log = _log(
            ("rename column(s)", _rename_args("by name", [], [("a", "b")])),
            ("rename column(s)", _rename_args("by name", [], [("b", "c")])),
        )
        assert prep_log_source_names(log) == {"c": "a"}

    def test_a_swap_in_one_step(self):
        log = _log(
            ("rename column(s)", _rename_args("by name", [], [("a", "b"), ("b", "a")]))
        )
        assert prep_log_source_names(log) == {"b": "a", "a": "b"}

    def test_renaming_back_leaves_the_column_out(self):
        log = _log(
            ("rename column(s)", _rename_args("by name", [], [("a", "b")])),
            ("rename column(s)", _rename_args("by name", [], [("b", "a")])),
        )
        assert prep_log_source_names(log) == {}

    def test_failed_steps_are_skipped(self):
        log = _log(
            ("rename column(s)", _rename_args("by name", [], [("a", "b")])),
            ("add new column", _copy_args("a", "a_copy")),
        ).with_columns(pl.Series("status", ["Failed", "Failed"]))
        assert prep_log_source_names(log) == {}

    def test_an_added_column_has_no_source(self):
        log = _log(("add new column", _copy_args("a", "a_copy")))
        assert prep_log_source_names(log) == {"a_copy": None}

    def test_a_name_reused_after_a_remove_has_no_source(self):
        """Rename age to x, remove x, add a new x: the new x is not age."""
        log = _log(
            ("rename column(s)", _rename_args("by name", [], [("age", "x")])),
            (
                "remove column(s)",
                {"action": "remove column(s)", "source_columns": ["x"]},
            ),
            ("add new column", _copy_args("phone", "x")),
        )
        assert prep_log_source_names(log) == {"x": None}

    def test_a_removed_imported_name_has_no_source(self):
        log = _log(
            (
                "remove column(s)",
                {"action": "remove column(s)", "source_columns": ["a"]},
            )
        )
        assert prep_log_source_names(log) == {"a": None}


class TestRenameScript:
    """A rename step becomes one rename (old …) (new …) from its recorded pairs."""

    def test_by_name_uses_the_recorded_pairs(self):
        args = _rename_args(
            "by name", [["a", "b"], ["b", "a"], ["gone", "x"]], [("a", "b"), ("b", "a")]
        )
        script, warnings = _script(("rename column(s)", args))

        lines = [line.strip() for line in script.splitlines()]
        assert "rename (a b) (b a)" in lines
        assert "gone" not in script
        assert warnings == []

    def test_pattern_step_has_a_comment_with_the_pattern(self):
        args = _rename_args(
            "by pattern", ["wildcard", "x_*", "y_*"], [("x_1", "y_1"), ("x_5", "y_5")]
        )
        script, warnings = _script(("rename column(s)", args))

        lines = [line.strip() for line in script.splitlines()]
        rename = lines.index("rename (x_1 x_5) (y_1 y_5)")
        assert lines[rename - 1] == '* Pattern: matching "x_*" to "y_*"'
        assert warnings == []

    @pytest.mark.parametrize(
        "value", [["change case", "lower", "Q*"], ["regex", r"q(\d+)", "item\1"]]
    )
    def test_case_and_regex_steps_are_translated_with_a_comment(self, value):
        args = _rename_args("by pattern", value, [("Q1", "q1")])
        script, warnings = _script(("rename column(s)", args))

        assert "rename (Q1) (q1)" in script
        assert "* Pattern: matching" in script
        assert warnings == []

    def test_step_without_recorded_pairs_is_a_note_and_warning(self):
        args = _rename_args("by pattern", ["wildcard", "x*", "y*"], [])
        script, warnings = _script(("rename column(s)", args))

        assert "rename (" not in script
        assert "NOTE" in script
        assert len(warnings) == 1

    def test_names_stata_cannot_use_get_their_mapped_names_and_labels(self):
        args = _rename_args(
            "by name",
            [["visit date", "in"], ["a", "visit date"]],
            [("visit date", "in"), ("a", "visit date")],
        )
        script, warnings = _script(("rename column(s)", args))

        lines = [line.strip() for line in script.splitlines()]
        rename = lines.index("rename (visit_date a) (in_ visit_date)")
        assert lines[rename + 1 : rename + 3] == [
            'label variable in_ "in"',
            'label variable visit_date "visit date"',
        ]
        assert warnings == []

    def test_step_that_failed_in_datasure_is_skipped(self):
        args = _rename_args("by name", [["a", "b"]], [("a", "b")])
        script, warnings = _script(("rename column(s)", args), status="Failed")

        assert "rename (" not in script
        assert "failed the last time" in script
        assert warnings == []

    def test_any_step_that_failed_in_datasure_is_skipped(self):
        # A copy whose name a re-import took fails in DataSure; writing it
        # would stop the do-file with r(110) after import took the name.
        script, warnings = _script(
            ("add new column", _copy_args("age", "age copy")), status="Failed"
        )

        assert "clonevar" not in script
        assert "failed the last time" in script
        assert warnings == []
