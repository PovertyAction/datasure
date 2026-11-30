"""The Project Overview page, run through AppTest on real project data.

The view is run from its file in a fresh namespace with the real Streamlit:
tests/views imports view modules against a mock Streamlit. Its collaborators
are patched where they are defined, which the fresh namespace imports from.
Every DuckDB database and settings file lives in a temporary cache.
"""

from datetime import date, datetime
from unittest.mock import patch

import polars as pl
import pytest
from streamlit.testing.v1 import AppTest

from datasure.checks.health import clear_headline_cache
from datasure.overview import details as overview_details
from datasure.overview.settings import SummaryReportSettings
from datasure.utils.config_utils import CONFIG_SCHEMA
from datasure.utils.duckdb_utils import duckdb_save_table

PROJECT_ID = "overview_view"
PAGE_NAMES = ["Household", "Individual", "Endline"]
DETAILS_KEY = "project_overview_details_page"


class _Included(list):
    """The included page IDs each test fills, and their breakdown columns."""

    def __init__(self):
        super().__init__()
        self.breakdowns: dict[str, list[str]] = {}

    def __eq__(self, other):
        if isinstance(other, _Included):
            return list.__eq__(self, other) and self.breakdowns == other.breakdowns
        return list.__eq__(self, other)

    __hash__ = None


def _overview_app():
    import runpy
    from pathlib import Path

    import datasure

    path = Path(datasure.__file__).parent / "views" / "project_overview_view.py"
    runpy.run_path(str(path), run_name="project_overview_page")["main"]()


@pytest.fixture(autouse=True)
def mock_database_functions():
    """Override the autouse fixture from conftest to use real DuckDB files."""


@pytest.fixture
def included(tmp_path):
    """Three dated pages and a correction log in a temp cache.

    Yields the list of included page IDs, which each test fills, with
    their breakdown columns in ``.breakdowns``.
    """

    def fake_cache_path(*parts):
        path = tmp_path.joinpath(*map(str, parts))
        path.parent.mkdir(parents=True, exist_ok=True)
        return path

    pages = _Included()
    clear_headline_cache()
    with (
        patch("datasure.utils.cache_utils.get_cache_path", fake_cache_path),
        patch("datasure.utils.duckdb_utils.get_cache_path", fake_cache_path),
        patch("datasure.checks.page_loading.get_cache_path", fake_cache_path),
        patch(
            "datasure.overview.settings.load_summary_report",
            lambda _path: SummaryReportSettings(
                enabled=True,
                title="Endline 2026",
                included_pages=pages,
                breakdowns=pages.breakdowns,
                suppression_threshold=2,
            ),
        ),
    ):
        rows = []
        for name in PAGE_NAMES:
            row = dict.fromkeys(CONFIG_SCHEMA)
            row.update(
                page_name=name,
                survey_data_name=name.lower(),
                survey_key="key",
                survey_id="hhid",
                survey_date="when",
                survey_target=10,
            )
            rows.append(row)
            survey = pl.DataFrame(
                {
                    "key": ["k1", "k2", "k3"],
                    "hhid": ["h1", "h2", "h2"],
                    "when": [date(2026, 11, 20), date(2026, 11, 27), date.today()],
                    "district": ["North", "North", "South"],
                }
            )
            duckdb_save_table(PROJECT_ID, survey, name.lower(), "raw")
        duckdb_save_table(
            PROJECT_ID,
            pl.DataFrame(rows, schema=CONFIG_SCHEMA),
            "check_config",
            "logs",
        )
        duckdb_save_table(
            PROJECT_ID,
            pl.DataFrame(
                {
                    "date": [datetime(2026, 11, 27, 9)],
                    "KEY": ["k1"],
                    "action": ["modify value"],
                    "source": ["corrections_page"],
                    "user": ["Ama"],
                }
            ),
            "corr_log_household",
            "logs",
        )
        yield pages
    clear_headline_cache()


def _run(included: list[str], pages: list[str]) -> AppTest:
    included[:] = pages
    at = AppTest.from_function(_overview_app, default_timeout=60)
    at.session_state["st_project_id"] = PROJECT_ID
    return at.run()


def _text(at: AppTest) -> str:
    return " ".join(
        str(element.value)
        for kind in ("markdown", "caption", "subheader", "metric", "info")
        for element in getattr(at, kind)
    )


@pytest.mark.parametrize(
    "pages", [["household"], ["household", "individual", "endline"]]
)
def test_renders_without_errors(included, pages):
    at = _run(included, pages)

    assert not at.exception
    assert not at.error
    assert "Survey details" in _text(at)
    assert "Corrections logged" in [metric.label for metric in at.metric]


def test_the_segmented_control_computes_only_the_chosen_page(included):
    with patch.object(
        overview_details,
        "safe_page_details",
        wraps=overview_details.safe_page_details,
    ) as details:
        at = _run(included, ["household", "individual", "endline"])
        first = [call.args[1].page_name for call in details.call_args_list]

        details.reset_mock()
        at.button_group(key=DETAILS_KEY).set_value("Endline").run()
        second = [call.args[1].page_name for call in details.call_args_list]

    assert not at.exception
    assert first == ["Household"]
    assert second == ["Endline"]


def test_a_survey_without_data_shows_only_that_it_has_no_data(included):
    duckdb_save_table(PROJECT_ID, pl.DataFrame({"key": []}), "household", "raw")

    at = _run(included, ["household"])

    assert not at.exception
    assert [info.value for info in at.info][-1] == "No data loaded yet"
    assert "Corrections logged" in [metric.label for metric in at.metric]
    assert "Effort by action" not in _text(at)
    assert "Values corrected" not in [metric.label for metric in at.metric]


def test_reviewer_names_are_never_shown(included):
    at = _run(included, ["household"])

    assert "Ama" not in _text(at)


def test_no_breakdown_without_breakdown_columns(included):
    at = _run(included, ["household"])

    assert not at.selectbox


def test_a_breakdown_with_its_privacy_notice_and_caption(included):
    included.breakdowns["household"] = ["district", "hhid"]

    at = _run(included, ["household"])

    assert not at.exception
    (selector,) = at.selectbox
    # hhid is the page's survey ID, so it is never offered.
    assert selector.options == ["district"]
    table = at.dataframe[-1].value
    assert table["Group"].to_list() == ["North", "South", "All submissions"]
    # South has 1 submission, below the threshold of 2; North is then the
    # only other group, so it is hidden too.
    assert table["Submissions"].to_list() == ["hidden", "<2", "3"]
    assert "hidden to protect respondent privacy" in _text(at)
    assert "Missing Values is left out" in _text(at)


@pytest.mark.parametrize(
    ("unplaced", "said"),
    [
        (0, None),
        (1, "1 open issue is on records no group shows"),
        (3, "3 open issues are on records no group shows"),
    ],
)
def test_the_caption_says_how_many_issues_no_group_shows(unplaced, said):
    from datasure.overview.breakdowns import Breakdown
    from datasure.views.project_overview_view import _breakdown_caption

    breakdown = Breakdown(
        column="district",
        groups=(),
        submissions=9,
        issues=4,
        threshold=5,
        no_targets="no tracking dataset",
        counted=("Duplicates",),
        unplaced=unplaced,
    )

    caption = _breakdown_caption(breakdown)

    if said is None:
        assert "no group shows" not in caption
    else:
        assert said in caption


def test_a_breakdown_without_a_tracking_dataset_says_why_there_are_no_targets(
    included,
):
    included.breakdowns["household"] = ["district"]

    at = _run(included, ["household"])

    assert "Target" not in at.dataframe[-1].value.columns
    assert "doesn't come from a tracking file or master list" in _text(at)


def test_a_breakdown_by_a_tracked_unit_shows_its_targets(included, tmp_path):
    import json

    from datasure.utils.duckdb_utils import duckdb_get_table

    config = duckdb_get_table(PROJECT_ID, "check_config", "logs").with_columns(
        tracking_data_name=pl.lit("tracking")
    )
    duckdb_save_table(PROJECT_ID, config, "check_config", "logs")
    tracking = pl.DataFrame({"area": ["North", "South"], "target": [4, 6]})
    duckdb_save_table(PROJECT_ID, tracking, "tracking", "raw")
    settings = tmp_path / PROJECT_ID / "settings" / "page_household_settings.json"
    settings.parent.mkdir(parents=True, exist_ok=True)
    settings.write_text(
        json.dumps(
            {
                "progress": {
                    "tracking_target": "target",
                    "tracking_unit": "area",
                    "survey_unit": "district",
                }
            }
        )
    )
    included.breakdowns["household"] = ["district"]

    at = _run(included, ["household"])

    assert not at.exception
    table = at.dataframe[-1].value
    # North and South are hidden (South has 1 submission); the total is not.
    assert table["Target"].to_list() == ["hidden", "<2", "10"]
    assert table["% of target"].to_list() == ["hidden", "<2", "20.0%"]
    assert "Targets come from the page's tracking dataset" in _text(at)
