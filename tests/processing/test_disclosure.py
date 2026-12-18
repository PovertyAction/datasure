"""Indirect identifiers: k-anonymity, recoding and suppression.

Synthetic data only. The nurses are the example from the NCHS
confidentiality training: three pediatric nurses in one county, one of them
born abroad, who is therefore the only record with her combination.
"""

from datetime import date

import polars as pl
import pytest

from datasure.processing import disclosure as dc
from datasure.processing.disclosure import Settings

PROJECT = "p"


@pytest.fixture(autouse=True)
def mock_database_functions():
    """Use real DuckDB files (overrides the suite-wide mock)."""


@pytest.fixture(autouse=True)
def project_dirs(isolated_cache):
    (isolated_cache / PROJECT / "settings").mkdir(parents=True)


QIS = ["county", "age_band", "occupation", "birthplace"]
NURSES = pl.DataFrame(
    {
        "KEY": ["k1", "k2", "k3", "k4", "k5", "k6"],
        "county": ["Ames"] * 6,
        "age_band": ["30-39"] * 6,
        "occupation": ["pediatric nurse"] * 3 + ["teacher"] * 3,
        "birthplace": ["USA", "USA", "Philippines", "USA", "USA", "USA"],
        "income": [41, 44, 47, 38, 39, 40],
    }
)


class TestRisk:
    def test_the_nurse_born_abroad_is_unique(self):
        report = dc.risk(NURSES, QIS, k=2)
        assert (report.rows, report.below_k, report.unique) == (6, 1, 1)
        # Without birthplace she is one of three nurses; the other columns
        # change nothing on their own.
        assert report.contribution == {
            "county": 0,
            "age_band": 0,
            "occupation": 0,
            "birthplace": 1,
        }

    def test_a_higher_k_asks_for_more(self):
        assert dc.risk(NURSES, QIS, k=3).below_k == 3  # both nurse groups
        assert dc.risk(NURSES, ["county"], k=5).below_k == 0

    def test_missing_columns_and_no_data(self):
        assert dc.risk(NURSES, ["nope"]).below_k == 0
        assert dc.risk(NURSES.clear(), QIS).rows == 0

    def test_suggestions_read_names_and_skip_the_key(self):
        df = NURSES.with_columns(resp_age=pl.Series([31, 32, 33, 34, 35, 36]))
        suggested = dc.suggest_quasi_identifiers(df, exclude=["county"])
        assert suggested == ["age_band", "occupation", "birthplace", "resp_age"]


class TestGeneralize:
    def test_number_rules(self):
        df = pl.DataFrame({"age": [7, 34, 39, 91, None], "w": [1.2, 2.6, 5.0, 7.4, 0]})
        out = dc.generalize(
            df,
            {
                "age": {"kind": dc.BINS, "value": 10},
                "w": {"kind": dc.BINS, "value": 2.5},
            },
        )
        assert out["age"].to_list() == ["0-9", "30-39", "30-39", "90-99", None]
        assert out["w"].to_list()[:3] == ["0.0-2.5", "2.5-5.0", "5.0-7.5"]
        top = dc.generalize(df, {"age": {"kind": dc.TOP, "value": 80}})
        assert top["age"].to_list() == ["7", "34", "39", "80+", None]
        bottom = dc.generalize(df, {"age": {"kind": dc.BOTTOM, "value": 18}})
        assert bottom["age"].to_list() == ["<=18", "34", "39", "91", None]

    def test_date_rules_read_dates_and_text(self):
        df = pl.DataFrame(
            {"dob": [date(1990, 5, 17), None], "visit": ["2026-01-09", "n/a"]}
        )
        out = dc.generalize(
            df, {"dob": {"kind": dc.YEAR}, "visit": {"kind": dc.MONTH}, "x": {}}
        )
        assert out["dob"].to_list() == ["1990", None]
        assert out["visit"].to_list() == ["2026-01", None]

    def test_an_unknown_rule_is_refused(self):
        with pytest.raises(ValueError, match="Unknown rule"):
            dc.generalize(NURSES, {"income": {"kind": "round"}})


class TestSuppress:
    def test_blanks_until_every_record_has_company(self):
        df = pl.DataFrame(
            {
                "village": ["a", "a", "a", "b", "b", "c"],
                "sex": ["f", "f", "m", "f", "f", "m"],
            }
        )
        out, cells = dc.suppress(df, ["village", "sex"], k=2)
        assert cells > 0
        assert dc.risk(out, ["village", "sex"], k=2).below_k == 0
        again, _ = dc.suppress(df, ["village", "sex"], k=2)
        assert again.equals(out)

    def test_the_nurse_born_abroad_gets_company(self):
        # A blank of her own would still be unique, so a neighbour's
        # birthplace is blanked with hers. Greedy: 4 cells, where 3 could do.
        out, cells = dc.suppress(NURSES, QIS, k=2)
        assert cells == 4
        assert out["birthplace"][2] is None
        assert out.null_count().sum_horizontal()[0] == cells
        assert out.select("KEY", "income").equals(NURSES.select("KEY", "income"))
        assert dc.risk(out, QIS, k=2).below_k == 0

    def test_a_record_nobody_resembles_stays_below_k(self):
        df = pl.DataFrame({"village": ["a", "a", "b"], "sex": ["f", "f", "m"]})
        out, _ = dc.suppress(df, ["village", "sex"], k=2)
        assert dc.risk(out, ["village", "sex"], k=2).below_k > 0

    def test_nothing_to_do(self):
        out, cells = dc.suppress(NURSES, ["county"], k=5)
        assert cells == 0
        assert out.equals(NURSES)


class TestSettings:
    def test_round_trip_and_delete(self):
        assert dc.load_settings(PROJECT, "hh") == Settings()
        settings = Settings(
            qis=("age", "village"),
            k=3,
            rules={"age": {"kind": dc.BINS, "value": 10}},
            suppress=True,
            accepted_by="A. Reviewer",
            accepted_at="2026-12-17T10:00:00",
        )
        dc.save_settings(PROJECT, "hh", settings)
        dc.save_settings(PROJECT, "other", Settings(qis=("sex",)))
        assert dc.load_settings(PROJECT, "hh") == settings
        dc.delete_settings(PROJECT, "hh")
        assert dc.load_settings(PROJECT, "hh") == Settings()
        assert dc.load_settings(PROJECT, "other").qis == ("sex",)

    def test_bad_settings_are_refused(self):
        with pytest.raises(ValueError, match="Unknown rule"):
            dc.save_settings(PROJECT, "hh", Settings(rules={"age": {"kind": "x"}}))
        with pytest.raises(ValueError, match="at least 2"):
            dc.save_settings(PROJECT, "hh", Settings(k=1))

    def test_a_renamed_column_keeps_its_rule_in_the_raw_data(self):
        settings = Settings(
            qis=("age", "village"), rules={"age": {"kind": dc.BINS, "value": 10}}
        )
        raw = settings.for_columns(["resp_age", "village"], {"age": "resp_age"})
        assert raw.qis == ("resp_age", "village")
        assert list(raw.rules) == ["resp_age"]
        assert settings.for_columns(["age", "village"], {"age": "resp_age"}) == settings

    def test_acceptance_belongs_to_the_settings_it_was_given_for(self):
        settings = Settings(qis=("age",), k=2)
        first = settings.accepted(Settings(), "A. Reviewer", "t1")
        assert (first.accepted_by, first.accepted_at) == ("A. Reviewer", "t1")
        assert settings.accepted(first, "B. Other", "t2") == first
        changed = Settings(qis=("age",), k=3).accepted(first, "B. Other", "t2")
        assert (changed.accepted_by, changed.accepted_at) == ("B. Other", "t2")
        with pytest.raises(ValueError, match="under Reviewer"):
            settings.accepted(Settings(), " ", "t1")

    def test_tables_of_the_same_records_lose_the_same_cells(self):
        raw = NURSES.rename({"birthplace": "born"})
        final = NURSES.filter(pl.col("KEY") != "k6")
        settings = Settings(qis=tuple(QIS), k=2, suppress=True)
        each = [
            settings.for_columns(raw.columns, {"birthplace": "born"}),
            settings.for_columns(final.columns),
        ]
        raw_out, final_out = dc.apply_together([raw, final], each, "KEY")
        for q, q_raw in zip(QIS, each[0].qis, strict=True):
            blank = final_out.filter(pl.col(q).is_null())["KEY"].to_list()
            still = raw_out.filter(pl.col(q_raw).is_not_null())["KEY"].to_list()
            assert not set(blank) & set(still), q
        assert dc.risk(raw_out, each[0].qis, 2).below_k == 0
        assert dc.risk(final_out, QIS, 2).below_k == 0

    def test_apply_recodes_then_suppresses(self):
        df = NURSES.with_columns(age=pl.Series([31, 33, 38, 30, 35, 39]))
        qis = ("occupation", "birthplace", "age")
        assert dc.risk(df, qis, k=2).below_k == 6
        settings = Settings(
            qis=qis, k=2, rules={"age": {"kind": dc.BINS, "value": 10}}, suppress=True
        )
        out, cells = dc.apply(df, settings)
        assert out["age"].unique().to_list() == ["30-39"]
        assert cells == 4
        assert dc.risk(out, qis, k=2).below_k == 0
        assert settings.changed_columns == {"occupation", "birthplace", "age"}
