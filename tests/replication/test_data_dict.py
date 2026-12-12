"""Tests for the data-dict.yaml generator (#506).

The YAML is built from the dataset's ``DataDictionary``, the one the
``{survey}_dictionary.xlsx`` workbook is built from, and holds no value from
the data except the ``range`` of numeric and date columns that are not PII.
"""

from __future__ import annotations

import datetime
from typing import ClassVar

import polars as pl
import yaml

from datasure.processing.data_dictionary import (
    AUTO,
    ChoiceList,
    DataDictionary,
    Variable,
)
from datasure.replication.data_dict import generate_data_dict


def _generate(
    df: pl.DataFrame,
    dictionary: DataDictionary | None,
    key_col: str = "key",
    source_names: dict[str, str] | None = None,
) -> dict:
    text = generate_data_dict(
        df,
        dictionary,
        table_name="baseline",
        label="Baseline Survey",
        description="Test dataset.",
        key_col=key_col,
        parquet_path="../../3_data/3_final/baseline_corrected.parquet",
        datasure_version="1.2.3",
        source_names=source_names,
    )
    assert isinstance(text, str)
    return yaml.safe_load(text)


def _column(doc: dict, name: str) -> dict:
    return next(c for c in doc["tables"][0]["columns"] if c["name"] == name)


def _dictionary(*variables: Variable, lists: tuple = ()) -> DataDictionary:
    return DataDictionary(AUTO, variables, lists)


class TestLabels:
    def test_variable_label_from_the_dictionary(self):
        df = pl.DataFrame({"key": ["k1"], "age": [25]})
        dictionary = _dictionary(
            Variable("key", label="Unique key", pii="no"),
            Variable("age", label="Age in years", type="integer", pii="no"),
        )
        doc = _generate(df, dictionary)
        assert _column(doc, "age")["label"] == "Age in years"
        assert _column(doc, "key")["label"] == "Unique key"


class TestChoiceLists:
    def test_select_one_text_column_is_an_enum_with_choice_labels(self):
        df = pl.DataFrame({"key": ["k1", "k2"], "consent": ["1", "0"]})
        dictionary = _dictionary(
            Variable("consent", type="select_one yn", choices="yn", pii="no"),
            lists=(ChoiceList("yn", (("1", "Yes"), ("0", "No"), ("-99", "Refused"))),),
        )
        col = _column(_generate(df, dictionary), "consent")
        assert col["type"] == "enum"
        # Every code of the list, even one the data does not hold.
        assert col["values"] == {"1": "Yes", "0": "No", "-99": "Refused"}

    def test_codes_are_strings_in_the_yaml(self):
        """The spec needs enum values that look like numbers quoted."""
        df = pl.DataFrame({"consent": ["1"]})
        dictionary = _dictionary(
            Variable("consent", type="select_one yn", choices="yn", pii="no"),
            lists=(ChoiceList("yn", (("1", "Yes"),)),),
        )
        text = generate_data_dict(
            df,
            dictionary,
            table_name="t",
            label="T",
            description="",
            key_col="",
            parquet_path="t.parquet",
            datasure_version="x",
        )
        assert "'1': 'Yes'" in text or "'1': Yes" in text

    def test_a_blank_choice_label_falls_back_to_the_code(self):
        df = pl.DataFrame({"q": ["a"]})
        dictionary = _dictionary(
            Variable("q", type="select_one l", choices="l", pii="no"),
            lists=(ChoiceList("l", (("a", ""),)),),
        )
        assert _column(_generate(df, dictionary), "q")["values"] == {"a": "a"}

    def test_numeric_select_one_lists_its_choices_in_the_description(self):
        """An enum must be backed by text data, so a numeric code column is not one."""
        df = pl.DataFrame({"consent": [1, 0]})
        dictionary = _dictionary(
            Variable("consent", type="select_one yn", choices="yn", pii="no"),
            lists=(ChoiceList("yn", (("1", "Yes"), ("0", "No"))),),
        )
        col = _column(_generate(df, dictionary), "consent")
        assert "type" not in col
        assert "range" not in col
        assert col["description"] == ("Type: select_one yn. Choices: `1` Yes; `0` No.")

    def test_select_multiple_lists_its_choices_in_the_description(self):
        df = pl.DataFrame({"crops": ["1 2", "2"]})
        dictionary = _dictionary(
            Variable("crops", type="select_multiple crop", choices="crop", pii="no"),
            lists=(ChoiceList("crop", (("1", "Maize"), ("2", "Beans"))),),
        )
        col = _column(_generate(df, dictionary), "crops")
        assert "type" not in col
        assert "values" not in col
        assert "`1` Maize; `2` Beans" in col["description"]
        assert "separated by spaces" in col["description"]


class TestTypes:
    def test_numeric_non_pii_column_has_its_range(self):
        df = pl.DataFrame({"age": [40, 25, None]})
        dictionary = _dictionary(Variable("age", type="integer", pii="no"))
        col = _column(_generate(df, dictionary), "age")
        assert col["type"] == "number(quantity)"
        assert col["range"] == [25, 40]

    def test_float_range_skips_nan(self):
        df = pl.DataFrame({"x": [1.5, float("nan"), 3.0]})
        dictionary = _dictionary(Variable("x", type="decimal", pii="no"))
        assert _column(_generate(df, dictionary), "x")["range"] == [1.5, 3.0]

    def test_date_non_pii_column_has_its_range(self):
        df = pl.DataFrame({"d": [datetime.date(2024, 3, 1), datetime.date(2024, 1, 1)]})
        dictionary = _dictionary(Variable("d", type="date", pii="no"))
        col = _column(_generate(df, dictionary), "d")
        assert col["type"] == "date"
        assert col["range"] == ["2024-01-01", "2024-03-01"]

    def test_datetime_non_pii_column_has_its_range(self):
        df = pl.DataFrame({"t": [datetime.datetime(2024, 1, 1, 8, 30)]})
        dictionary = _dictionary(Variable("t", type="datetime", pii="no"))
        col = _column(_generate(df, dictionary), "t")
        assert col["type"] == "datetime"
        assert col["range"] == ["2024-01-01T08:30:00", "2024-01-01T08:30:00"]

    def test_boolean_column_has_its_type_and_nothing_else(self):
        df = pl.DataFrame({"flag": [True, False]})
        col = _column(_generate(df, _dictionary(Variable("flag", pii="no"))), "flag")
        assert col == {"name": "flag", "type": "boolean"}

    def test_text_column_gives_its_dictionary_type_in_the_description(self):
        """The spec needs `examples` for a `string` column; DataSure writes none."""
        df = pl.DataFrame({"comment": ["fine"]})
        dictionary = _dictionary(Variable("comment", type="text", pii="no"))
        col = _column(_generate(df, dictionary), "comment")
        assert "type" not in col
        assert col["description"] == "Type: text."

    def test_column_without_a_dictionary_type_falls_back_to_the_parquet_type(self):
        df = pl.DataFrame({"note": ["x"]})
        col = _column(_generate(df, _dictionary(Variable("note", pii="no"))), "note")
        assert col["description"] == "Type: string."

    def test_numeric_column_with_no_values_gives_its_type_in_the_description(self):
        df = pl.DataFrame({"n": pl.Series([None, None], dtype=pl.Int64)})
        dictionary = _dictionary(Variable("n", type="integer", pii="no"))
        col = _column(_generate(df, dictionary), "n")
        assert "type" not in col
        assert col["description"] == "Type: integer."


class TestUnmappedTypes:
    def test_a_time_column_names_its_type(self):
        df = pl.DataFrame({"t": [datetime.time(8, 30)]})
        col = _column(_generate(df, None), "t")
        assert col == {"name": "t", "description": "Type: time."}


class TestKeyColumn:
    def test_key_column_keeps_its_primary_key_constraint(self):
        df = pl.DataFrame({"key": ["uuid:1", "uuid:2"]})
        col = _column(_generate(df, _dictionary(Variable("key", pii="no"))), "key")
        assert col["constraints"] == ["primary_key"]

    def test_numeric_key_has_no_range(self):
        df = pl.DataFrame({"hhid": [101, 102]})
        dictionary = _dictionary(Variable("hhid", type="integer", pii="no"))
        col = _column(_generate(df, dictionary, key_col="hhid"), "hhid")
        assert "range" not in col
        assert col["constraints"] == ["primary_key"]


class TestPII:
    def _pii_doc(self) -> tuple[dict, str]:
        df = pl.DataFrame(
            {
                "key": ["k1", "k2"],
                "name": ["Ama Mensah", "Kofi Boateng"],
                "phone": [244123456, 209876543],
                "dob": [datetime.date(1980, 5, 17), datetime.date(1991, 2, 3)],
                "village": ["Asante Akim", "Kwahu"],
            }
        )
        dictionary = _dictionary(
            Variable("key", pii="no"),
            Variable("name", label="Respondent name", type="text", pii="yes"),
            Variable("phone", type="integer", pii="yes"),
            Variable("dob", type="date", pii="yes"),
            Variable("village", type="select_one v", choices="v", pii="yes"),
            lists=(ChoiceList("v", (("Asante Akim", "Asante Akim"),)),),
        )
        text = generate_data_dict(
            df,
            dictionary,
            table_name="t",
            label="T",
            description="",
            key_col="key",
            parquet_path="t.parquet",
            datasure_version="x",
        )
        return yaml.safe_load(text), text

    def test_pii_columns_are_restricted(self):
        doc, _ = self._pii_doc()
        for name in ("name", "phone", "dob", "village"):
            assert _column(doc, name)["display"] == "restricted"
        assert "display" not in _column(doc, "key")

    def test_pii_numeric_and_date_columns_have_no_range(self):
        doc, _ = self._pii_doc()
        assert "range" not in _column(doc, "phone")
        assert "range" not in _column(doc, "dob")

    def test_no_pii_value_from_the_data_appears(self):
        _, text = self._pii_doc()
        for value in ("Mensah", "Boateng", "244123456", "209876543", "1980", "1991"):
            assert value not in text
        # Kwahu is in the data but not the choice list.
        assert "Kwahu" not in text

    def test_no_examples_anywhere(self):
        doc, _ = self._pii_doc()
        assert all("examples" not in c for c in doc["tables"][0]["columns"])


class TestNoDataValues:
    def test_only_range_comes_from_the_data(self):
        df = pl.DataFrame(
            {
                "key": ["k-secret-1"],
                "comment": ["a secret comment"],
                "district": ["Secretville"],
                "age": [33],
            }
        )
        dictionary = _dictionary(
            Variable("key", pii="no"),
            Variable("comment", type="text", pii="no"),
            Variable("district", type="select_one d", choices="d", pii="no"),
            Variable("age", type="integer", pii="no"),
            lists=(ChoiceList("d", (("1", "North"),)),),
        )
        text = generate_data_dict(
            df,
            dictionary,
            table_name="t",
            label="T",
            description="",
            key_col="key",
            parquet_path="t.parquet",
            datasure_version="x",
        )
        assert "secret" not in text.lower()
        assert yaml.safe_load(text)["tables"][0]["columns"][3]["range"] == [33, 33]


class TestNoDictionary:
    """Dictionary mode None: each column with its type only."""

    def test_columns_have_their_type_only(self):
        df = pl.DataFrame(
            {
                "key": ["k1"],
                "age": [25],
                "d": [datetime.date(2024, 1, 1)],
                "flag": [True],
                "name": ["Ama"],
            }
        )
        doc = _generate(df, None)
        assert [c["name"] for c in doc["tables"][0]["columns"]] == df.columns
        assert _column(doc, "age") == {"name": "age", "description": "Type: number."}
        assert _column(doc, "d") == {"name": "d", "description": "Type: date."}
        assert _column(doc, "flag") == {"name": "flag", "type": "boolean"}
        assert _column(doc, "name") == {"name": "name", "description": "Type: string."}
        assert _column(doc, "key")["constraints"] == ["primary_key"]

    def test_no_value_from_the_data(self):
        df = pl.DataFrame({"age": [25], "name": ["Ama"]})
        text = generate_data_dict(
            df,
            None,
            table_name="t",
            label="T",
            description="",
            key_col="",
            parquet_path="t.parquet",
            datasure_version="x",
        )
        assert "25" not in text.split("# Spec")[1]
        assert "Ama" not in text

    def test_columns_not_in_the_dictionary_get_their_type_only(self):
        """A column prep added has no dictionary row, so its PII status is unknown."""
        df = pl.DataFrame({"age": [25], "age_months": [300]})
        dictionary = _dictionary(Variable("age", type="integer", pii="no"))
        col = _column(_generate(df, dictionary), "age_months")
        assert col == {"name": "age_months", "description": "Type: number."}


class TestRenamedColumns:
    """A column a prep step renamed keeps what the dictionary says about it."""

    def test_renamed_pii_column_stays_restricted_with_its_label(self):
        df = pl.DataFrame({"key": ["k1"], "respondent_name": ["Ama"]})
        dictionary = _dictionary(
            Variable("name", label="Respondent name", type="text", pii="yes")
        )
        col = _column(
            _generate(df, dictionary, source_names={"respondent_name": "name"}),
            "respondent_name",
        )
        assert col["display"] == "restricted"
        assert col["label"] == "Respondent name"

    def test_renamed_pii_number_has_no_range(self):
        df = pl.DataFrame({"phone_no": [712345678]})
        dictionary = _dictionary(Variable("phone", type="integer", pii="yes"))
        col = _column(
            _generate(df, dictionary, source_names={"phone_no": "phone"}), "phone_no"
        )
        assert "range" not in col
        assert col["display"] == "restricted"

    def test_renamed_select_one_keeps_its_choices(self):
        df = pl.DataFrame({"agreed": ["1"]})
        dictionary = _dictionary(
            Variable("consent", type="select_one yn", choices="yn", pii="no"),
            lists=(ChoiceList("yn", (("1", "Yes"), ("0", "No"))),),
        )
        col = _column(
            _generate(df, dictionary, source_names={"agreed": "consent"}), "agreed"
        )
        assert col["values"] == {"1": "Yes", "0": "No"}


class TestAddedColumns:
    def test_a_column_added_under_a_dictionary_name_gets_its_type_only(self):
        """Prep replaced ``age``: the new column is not the imported ``age``."""
        df = pl.DataFrame({"age": [712345678]})
        dictionary = _dictionary(
            Variable("age", label="Age in years", type="integer", pii="no")
        )
        col = _column(_generate(df, dictionary, source_names={"age": None}), "age")
        assert col == {"name": "age", "description": "Type: number."}


class TestSpecShape:
    """Rules of the data-dict spec's validator (validate_spec.rs, S07/S16/S64)."""

    _ALLOWED_COLUMN_KEYS: ClassVar[set[str]] = {
        "name",
        "type",
        "label",
        "description",
        "values",
        "range",
        "display",
        "constraints",
    }

    def _doc(self) -> dict:
        df = pl.DataFrame(
            {
                "key": ["k1", "k2"],
                "age": [25, 40],
                "consent": ["1", "0"],
                "crops": ["1 2", "2"],
                "name": ["A", "B"],
                "flag": [True, False],
                "d": [datetime.date(2024, 1, 1), datetime.date(2024, 2, 1)],
            }
        )
        dictionary = _dictionary(
            Variable("key", pii="no"),
            Variable("age", type="integer", pii="no"),
            Variable("consent", type="select_one yn", choices="yn", pii="no"),
            Variable("crops", type="select_multiple c", choices="c", pii="no"),
            Variable("name", type="text", pii="yes"),
            Variable("flag", pii="no"),
            Variable("d", type="date", pii="no"),
            lists=(
                ChoiceList("yn", (("1", "Yes"), ("0", "No"))),
                ChoiceList("c", (("1", "Maize"), ("2", "Beans"))),
            ),
        )
        return _generate(df, dictionary)

    def test_top_level(self):
        doc = self._doc()
        assert doc["$version"] == "0.1.0"
        assert doc["$learn_more"] == "https://data-dict.tidyverse.org/"
        assert doc["name"] == "baseline"
        assert doc["label"] == "Baseline Survey"
        assert "date" in doc["version"]

    def test_single_table_points_to_the_corrected_parquet(self):
        tables = self._doc()["tables"]
        assert len(tables) == 1
        assert tables[0]["source"] == {
            "parquet": "../../3_data/3_final/baseline_corrected.parquet"
        }
        # S16: a single-table dictionary keeps its label and description on top.
        assert "label" not in tables[0]
        assert "description" not in tables[0]

    def test_only_keys_the_spec_defines(self):
        for col in self._doc()["tables"][0]["columns"]:
            assert set(col) <= self._ALLOWED_COLUMN_KEYS, col

    def test_each_type_carries_the_representation_it_requires(self):
        for col in self._doc()["tables"][0]["columns"]:
            col_type = col.get("type")
            if col_type == "enum":
                assert col["values"] and "range" not in col
                assert all(isinstance(k, str) and k for k in col["values"])
            elif col_type in ("number(quantity)", "date", "datetime"):
                assert len(col["range"]) == 2
                assert col["range"][0] <= col["range"][1]
            elif col_type == "boolean":
                assert not {"values", "range"} & set(col)
            else:
                # string, number, number(id) need examples, which DataSure
                # never writes, so those columns carry no type.
                assert col_type is None, col

    def test_empty_dataframe_has_no_columns(self):
        assert _generate(pl.DataFrame(), None)["tables"][0]["columns"] == []
