"""Tests for the results in ``datasure report show``, computed from real data."""

import json
import math
import shlex
from datetime import datetime, timedelta

import polars as pl
import pytest

from datasure.cli import main
from datasure.connectors.local import FileConfig

# Loaded here, before any test runs: conftest fakes the DuckDB functions during
# tests, and a module first loaded then would keep the fakes.
from datasure.checks.catalogue import CHECK_CATALOGUE, DEFAULT_CHECK
from datasure.utils import import_log, projects, report_results
from datasure.utils.duckdb_utils import duckdb_save_table
from datasure.utils.report_fields import REPORT_CHECKS

PROJECT = projects.get_project_id("Baseline")
ROWS = 40
_ANGLES = [2 * math.pi * i / ROWS for i in range(ROWS)]
GPS_FLAGS = ROWS // 10  # the default method always flags the farthest 10%
# The last two interviews share an ID; the first has an impossible acreage and
# is far away; nobody answered "unasked"
SURVEY = pl.DataFrame(
    {
        "KEY": [f"uuid:{i}" for i in range(ROWS)],
        "hhid": [f"h{min(i, ROWS - 2)}" for i in range(ROWS)],
        "day": [datetime(2026, 1, 1) + timedelta(days=i % 9) for i in range(ROWS)],
        "enum_name": ["ana", "ben"] * (ROWS // 2),
        "acres": [500.0] + [2 + i % 5 / 10 for i in range(1, ROWS)],
        "age": list(range(20, 20 + ROWS)),
        "unasked": pl.Series([None] * ROWS, dtype=pl.String),
        "lat": [40.0] + [10 + math.cos(a) / 100 for a in _ANGLES[1:]],
        "lon": [40.0] + [10 + math.sin(a) / 100 for a in _ANGLES[1:]],
    }
)
BACKCHECK = SURVEY.head(4).select(
    "KEY", "hhid", "day", age=pl.Series([20, 21, 99, 23]), bcer=pl.lit("eva")
)
ADD = (
    'report add "Main HFC" --survey survey --key KEY --id hhid --date day '
    "--enumerator enum_name --target 80 --backcheck backcheck --backcheck-date day "
    "--backchecker bcer -p Baseline"
)
SHOW = 'report show "Main HFC" -p Baseline'
# The rules inside each check, as the app saves them
RULES = {
    "outliers_main_hfc": pl.DataFrame(
        {
            "search_type": ["exact"],
            "pattern": pl.Series([None], dtype=pl.String),
            "column_name": [["acres"]],
            "grouped_columns": [False],
            "locked": [True],
            "outlier_enabled": [True],
            "outlier_method": ["Interquartile Range (IQR)"],
            "outlier_multiplier": [1.5],
            "outlier_threshold": [20],
            "hard_min": [0.0],
            "soft_min": pl.Series([None], dtype=pl.Float64),
            "soft_max": [50.0],
            "hard_max": pl.Series([None], dtype=pl.Float64),
        }
    ),
    "gps_columns_main_hfc": pl.DataFrame(
        {
            "alias": ["home"],
            "format_type": ["separate"],
            "delimiter": pl.Series([None], dtype=pl.String),
            "gps_column": pl.Series([None], dtype=pl.String),
            "latitude_column": ["lat"],
            "longitude_column": ["lon"],
            "altitude_column": pl.Series([None], dtype=pl.String),
            "accuracy_column": pl.Series([None], dtype=pl.String),
        }
    ),
    "backchecks_main_hfc": pl.DataFrame(
        {
            "search_type": ["exact"],
            "pattern": pl.Series([None], dtype=pl.String),
            "column_name": [["age"]],
            "category": [1],
            "ok_range_type": pl.Series([None], dtype=pl.String),
            "ok_range_values": pl.Series([None], dtype=pl.List(pl.Float64)),
            "ttest": [False],
            "prtest": [False],
            "signrank": [False],
            "reliability": [False],
        }
    ),
}


@pytest.fixture
def run(monkeypatch, capsys):
    def _run(line: str, *, as_json: bool = True):
        argv = ["datasure", *shlex.split(line), *(["--json"] if as_json else [])]
        monkeypatch.setattr("sys.argv", argv)
        with pytest.raises(SystemExit) as exit_info:
            main()
        out, err = capsys.readouterr()
        assert exit_info.value.code == 0, err
        return json.loads(out) if as_json else out

    return _run


@pytest.fixture(autouse=True)
def report(tmp_path, monkeypatch, run):
    """Make a project with one report, whose checks have no rules yet."""
    (tmp_path / "pyproject.toml").touch()
    (tmp_path / "x.csv").touch()
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("DATASURE_PROJECT", raising=False)
    projects.create_project("Baseline")
    for alias, data in (("survey", SURVEY), ("backcheck", BACKCHECK)):
        file = FileConfig(alias=alias, filename=str(tmp_path / "x.csv"))
        import_log.save_local_dataset(PROJECT, file)
        duckdb_save_table(PROJECT, data, alias=alias, db_name="raw")
    run(ADD)


@pytest.fixture
def rules():
    for table, data in RULES.items():
        duckdb_save_table(PROJECT, data, alias=table, db_name="logs")


def _checks(run) -> dict:
    return {c["check"]: c for c in run(SHOW)["checks"]}


def test_every_check_of_the_app_has_a_result_and_a_description(run):
    slugs = [entry.slug for entry in CHECK_CATALOGUE if entry.slug != DEFAULT_CHECK]
    assert [c["check"] for c in run(SHOW)["checks"]] == slugs
    assert [c.name for c in REPORT_CHECKS] == slugs
    assert {c.name for c in REPORT_CHECKS if c.lists} == set(report_results._RECORDS)


def test_a_check_without_rules_says_so(run):
    checks = _checks(run)
    assert checks["outliers"]["state"] == "not_set_up"
    assert checks["gps"]["state"] == "not_set_up"
    assert checks["backchecks"]["state"] == "ready"
    assert "Choose what to check" in checks["backchecks"]["detail"]
    assert checks["descriptive"]["value"] is None
    for check in ("outliers", "gps", "backchecks"):
        assert run(f"{SHOW} --check {check}")["records"] == []


def test_the_numbers(run, rules):
    checks = _checks(run)
    assert {name: c["outstanding"] for name, c in checks.items()} == {
        "progress": None,
        "missing": pytest.approx(100 / SURVEY.width),
        "duplicates": 1,
        "outliers": 2,  # one value, both unusual and over the limit
        "gps": GPS_FLAGS,
        "enumerator": None,
        "backchecks": 1,
        "descriptive": None,
    }
    assert checks["progress"]["value"] == "39 / 80"  # an ID counts once


@pytest.mark.parametrize(
    ("check", "expected"),
    [
        ("missing", [(None, None, None, "unasked", None)]),
        (
            "duplicates",
            [
                ("uuid:38", "h38", "ana", "hhid", "h38"),
                ("uuid:39", "h38", "ben", "hhid", "h38"),
            ],
        ),
        ("outliers", [("uuid:0", "h0", "ana", "acres", "500.0")] * 2),
        ("backchecks", [("uuid:2", "h2", "ana", "age", "22")]),
    ],
)
def test_what_a_check_flags(check, expected, run, rules):
    result = run(f"{SHOW} --check {check}")
    names = ("key", "id", "enumerator", "column", "value")
    assert [tuple(r[n] for n in names) for r in result["records"]] == expected
    assert all(r["reason"] for r in result["records"])
    assert result["outstanding"] == _checks(run)[check]["outstanding"]


def test_gps_flags_the_far_home_without_its_location(run, rules):
    records = run(f"{SHOW} --check gps")["records"]
    assert len(records) == GPS_FLAGS
    far = next(r for r in records if r["key"] == "uuid:0")
    assert (far["id"], far["enumerator"]) == ("h0", "ana")
    assert "isolated" in far["reason"]
    assert all((r["column"], r["value"]) == (None, None) for r in records)


def test_a_failing_check_does_not_hide_the_others(run, rules, monkeypatch):
    def _fail(*_args, **_kwargs):
        raise ValueError("it broke")

    monkeypatch.setattr("datasure.checks.catalogue.outliers_headline", _fail)
    checks = _checks(run)
    assert checks["outliers"]["state"] == "error"
    assert "it broke" in checks["outliers"]["detail"]
    assert checks["duplicates"]["outstanding"] == 1


def test_the_text_for_people(run, rules):
    text = run(SHOW, as_json=False)
    assert "not set up" not in text
    assert "--check missing" in text
    assert "500" not in text  # totals only
    text = run(f"{SHOW} --check outliers", as_json=False)
    assert "500.0" in text
    assert "not an error" in text


def test_help_checks(run):
    text = run("help checks")["help"]
    assert all(c.name in text and c.needs in text for c in REPORT_CHECKS)
