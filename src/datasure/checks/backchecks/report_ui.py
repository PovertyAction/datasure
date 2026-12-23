"""Report-rendering UI for the backchecks report."""

import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any, Literal

import duckdb
import polars as pl
import streamlit as st
from pydantic import ValidationError

from datasure.checks.backchecks.attribution import (
    ERROR_SOURCE_COL,
    ErrorSource,
    attributed_share,
    attribution_history,
    backcheck_key_col,
    build_attribution_entries,
    count_error_sources,
    excused_mismatches,
    is_mismatch,
    load_attribution_log,
    mark_error_sources,
    note_required,
    rows_to_review,
    save_attributions,
)
from datasure.checks.backchecks.compute import (
    compute_backcheck_analysis,
    compute_backchecker_productivity,
    compute_column_stats,
    compute_enumerator_backchecker_stats,
    compute_overall_error_rates,
    expand_col_names,
    in_total_categories,
    load_saved_backchecks_settings,
)
from datasure.checks.backchecks.coverage import (
    BackcheckCoverage,
    compute_backcheck_coverage,
    compute_staff_coverage,
    effective_target_percent,
    settings_from_page_config,
)
from datasure.checks.backchecks.models import (
    TAB_NAME,
    WEEKDAY_NAMES,
    WEEKDAY_OFFSET_MAP,
    BackcheckSettings,
    BackcheckTestOptions,
    OkRangeOptions,
    OkRangeType,
    OkRangeValues,
    SearchType,
    merged_backcheck_name,
)
from datasure.checks.backchecks.scope import (
    ComparisonScope,
    comparison_scope,
    id_problem_counts,
    id_problem_warning,
    scope_captions,
)
from datasure.checks.backchecks.settings_ui import backchecks_report_settings
from datasure.checks.headline import (
    CheckDelta,
    CheckHeadline,
    EnumeratorScope,
    settings_no_longer_fit,
)
from datasure.checks.health_period import DeltaWindow, logged_after, on_or_before
from datasure.utils.dataframe_utils import (
    ColumnByType,
    TableState,
    get_table_state,
    no_rows_message,
)
from datasure.utils.duckdb_utils import (
    BACKCHECKS_TABLE,
    check_table_name,
    duckdb_get_table,
    duckdb_save_table,
)
from datasure.utils.navigation import READY, CheckStatus, StatusResult
from datasure.utils.navigations_utils import demo_callout
from datasure.utils.onboarding_utils import (
    DEMO_ATTRIBUTION_NO_NOTE,
    DEMO_ATTRIBUTION_WITH_NOTE,
    DemoBackcheckColumn,
)
from datasure.utils.reviewer import get_reviewer_name
from datasure.utils.ui_utils import (
    metric_row,
    queue_notice,
    show_queued_notices,
    styled_dataframe,
)
from datasure.utils.view_state import (
    ViewState,
    bind_widget,
    reset_filters_beside,
    view_factory,
)

logger = logging.getLogger(__name__)

# Saved view state scope: the check's catalogue slug. The productivity period
# and week start and the staff statistics view are personal view state; older
# versions saved them in the check's settings and they move on first load.
VIEW_SCOPE = "backchecks"
check_view = view_factory(
    VIEW_SCOPE,
    legacy=(
        TAB_NAME,
        {
            "time_period_backchecker_productivity_key": (
                "time_period_backchecker_productivity"
            ),
            "week_start_day_backchecker_productivity_key": (
                "weekstartday_backchecker_productivity"
            ),
            "enum_bcer_stats_view_key": "enum_bcer_stats_view",
        },
    ),
)

# ==============================================================================
# COLUMN CONFIGURATION FUNCTIONS
# ==============================================================================


def _get_ok_range_value(ok_range_type: OkRangeType) -> OkRangeValues:
    """Get the OK range value based on the selected type."""
    okr1, okr2 = st.columns(2)
    if ok_range_type == "number":
        okr_neg = okr1.number_input(
            "Negative Range Value",
            max_value=0.0,
            value=0.0,
            step=1.0,
            help="Enter the negative range value",
        )
        okr_pos = okr2.number_input(
            "Positive Range Value",
            min_value=0.0,
            value=0.0,
            step=1.0,
            help="Enter the positive range value",
        )

    else:
        okr_neg = okr1.number_input(
            "Negative Range Value (%)",
            min_value=-100.0,
            max_value=0.0,
            value=0.0,
            step=1.0,
            help="Enter the negative range percentage",
        )
        okr_pos = okr2.number_input(
            "Positive Range Value (%)",
            min_value=0.0,
            max_value=100.0,
            value=0.0,
            step=1.0,
            help="Enter the positive range percentage",
        )

    return OkRangeValues(ok_range_neg=okr_neg, ok_range_pos=okr_pos)


def _render_backchecks_column_actions(
    project_id: str,
    page_name_id: str,
    survey_data,
    backcheck_data,
    common_columns: list[str],
) -> None:
    """Render the backcheck column configuration UI.

    Parameters
    ----------
    project_id : str
        Project identifier.
    page_name_id : str
        Page name identifier.
    common_columns : list[str]
        List of columns common to both survey and backcheck data.
    """
    backcheck_settings = duckdb_get_table(
        project_id,
        check_table_name(BACKCHECKS_TABLE, page_name_id),
        "logs",
    )

    os1, os2, _ = st.columns([0.4, 0.3, 0.3])
    with os1:
        st.button(
            "Add Backcheck Column",
            key="add_backcheck_column",
            help="Add a new backcheck column configuration.",
            width="stretch",
            type="primary",
            on_click=_add_backcheck_column,
            args=(
                project_id,
                page_name_id,
                survey_data,
                backcheck_data,
                common_columns,
            ),
        )
    with os2:
        _delete_backcheck_column(project_id, page_name_id, backcheck_settings)

    if backcheck_settings.is_empty():
        st.info(
            "Use the :material/add: button to add columns for backcheck comparison and the "
            ":material/delete: button to remove columns."
        )
    else:
        _render_backcheck_settings_table(backcheck_settings)


@st.dialog("Add Backcheck Column(s)", width="medium")
def _add_backcheck_column(
    project_id: str,
    page_name_id: str,
    survey_data: pl.DataFrame,
    backcheck_data: pl.DataFrame,
    common_columns: list[str],
) -> None:
    """Dialog to add a new backcheck column configuration.

    Parameters
    ----------
    project_id : str
        Project identifier.
    page_name_id : str
        Page name identifier.
    common_columns : list[str]
        List of columns common to both survey and backcheck data.
    """
    # Render search type selection
    search_type, pattern, backcheck_cols, _lock_cols_initial = (
        _render_search_type_selection(common_columns)
    )

    if backcheck_cols:
        # Render backcheck category
        backcheck_category = _render_backcheck_category_options()

        if backcheck_category:
            # Render OK range options
            # Check if columns are numeric in both datasets
            cols_numeric_in_survey = all(
                survey_data.schema[col].is_numeric()
                for col in backcheck_cols
                if col in survey_data.columns
            )

            cols_numeric_in_backcheck = all(
                backcheck_data.schema[col].is_numeric()
                for col in backcheck_cols
                if col in backcheck_data.columns
            )

            # Only show OK range options for numeric columns
            if cols_numeric_in_survey and cols_numeric_in_backcheck:
                ok_range_options: OkRangeOptions = _render_ok_range_options()
                backcheck_test_options: BackcheckTestOptions = (
                    _render_backcheck_test_options(backcheck_category)
                )
            else:
                ok_range_options = OkRangeOptions(
                    ok_range_type=None, ok_range_values=None
                )
                backcheck_test_options = BackcheckTestOptions(
                    ttest=False, prtest=False, signrank=False, reliability=False
                )

            if st.button(
                "Add Backcheck Column Configuration",
                key="confirm_add_backcheck_column",
                type="primary",
                width="stretch",
                disabled=not backcheck_cols or not backcheck_category,
            ):
                _update_backcheck_column_config(
                    project_id,
                    page_name_id,
                    search_type,
                    pattern,
                    backcheck_cols,
                    backcheck_category,
                    ok_range_options,
                    backcheck_test_options,
                )

                st.success("Backcheck column configuration added successfully.")
                st.rerun()


def _update_backcheck_column_config(
    project_id: str,
    page_name_id: str,
    search_type: str,
    pattern: str | None,
    backcheck_cols: list[str],
    backcheck_category: int,
    ok_range_options: OkRangeOptions,
    backcheck_test_options: BackcheckTestOptions,
) -> None:
    """Update the backcheck column configuration in the database.

    Parameters
    ----------
    project_id : str
        Project identifier.
    page_name_id : str
        Page name identifier.
    search_type : str
        Search type used.
    pattern : str | None
        Pattern for column matching.
    backcheck_cols : list[str]
        Selected columns.
    category : int
        Backcheck category (1, 2, or 3).
    ok_range : str
        OK range value.
    comparison_condition : str
        Comparison condition.
    """
    # Get existing config
    existing_config = duckdb_get_table(
        project_id=project_id,
        alias=check_table_name(BACKCHECKS_TABLE, page_name_id),
        db_name="logs",
    )

    # Prepare new configuration
    new_config = {
        "search_type": search_type,
        "pattern": pattern,
        "column_name": [backcheck_cols],
        "category": backcheck_category,
        "ok_range_type": ok_range_options.ok_range_type if ok_range_options else None,
        "ok_range_values": ok_range_options.ok_range_values
        if ok_range_options
        else None,
        "ttest": backcheck_test_options.ttest,
        "prtest": backcheck_test_options.prtest,
        "signrank": backcheck_test_options.signrank,
        "reliability": backcheck_test_options.reliability,
    }

    schema = {
        "search_type": pl.Utf8,
        "pattern": pl.Utf8,
        "column_name": pl.List(pl.Utf8),
        "category": pl.Int64,
        "ok_range_type": pl.Utf8,
        "ok_range_values": pl.List(pl.Float64),
        "ttest": pl.Boolean,
        "prtest": pl.Boolean,
        "signrank": pl.Boolean,
        "reliability": pl.Boolean,
    }

    # Append new configuration to existing polars DataFrame
    new_config_df = pl.DataFrame(new_config, schema=schema)
    if not existing_config.is_empty():
        updated_config = pl.concat([existing_config, new_config_df], how="vertical")
    else:
        updated_config = new_config_df

    # Save updated configuration back to the database
    duckdb_save_table(
        project_id,
        updated_config,
        check_table_name(BACKCHECKS_TABLE, page_name_id),
        db_name="logs",
    )


def _delete_backcheck_column(
    project_id: str, page_name_id: str, backcheck_settings: pl.DataFrame
) -> None:
    """Render delete backcheck column button and handle deletion.

    Parameters
    ----------
    project_id : str
        Project identifier.
    page_name_id : str
        Page name identifier.
    backcheck_settings : pl.DataFrame
        Current backcheck settings.
    """
    with st.popover(
        label=":material/delete: Delete backcheck column",
        width="stretch",
    ):
        st.markdown("#### Remove backcheck columns")

        if backcheck_settings.is_empty():
            st.info("No backcheck columns have been added yet.")
        else:
            backcheck_settings_indexed = (
                backcheck_settings.with_row_index().with_columns(
                    (
                        pl.col("index").cast(pl.Utf8)
                        + " - "
                        + pl.col("search_type")
                        + " - "
                        + pl.col("pattern").fill_null("")
                    ).alias("composite_index")
                )
            )

            unique_index = (
                backcheck_settings_indexed["composite_index"]
                .unique(maintain_order=True)
                .to_list()
            )

            selected_index = st.selectbox(
                label="Select backcheck column to remove",
                options=unique_index,
                help="Select the backcheck column to remove from the list.",
            )

            if st.button(
                label="Confirm deletion",
                type="primary",
                width="stretch",
                key="confirm_delete_backcheck_column",
                help="Click to remove the selected backcheck column configuration.",
                disabled=not selected_index,
            ):
                updated_settings = backcheck_settings_indexed.filter(
                    pl.col("composite_index") != selected_index
                ).drop("composite_index", "index")

                duckdb_save_table(
                    project_id,
                    updated_settings,
                    check_table_name(BACKCHECKS_TABLE, page_name_id),
                    "logs",
                )

                st.rerun()


def _render_backcheck_settings_table(backcheck_settings: pl.DataFrame) -> None:
    """Render the backcheck settings table in Streamlit.

    Parameters
    ----------
    backcheck_settings : pl.DataFrame
        Backcheck settings configuration.
    """
    with st.expander("Backcheck Column Settings", expanded=False):
        st.dataframe(
            backcheck_settings,
            width="stretch",
            hide_index=True,
            column_config={
                "search_type": st.column_config.Column("Search Type"),
                "pattern": st.column_config.Column("Pattern"),
                "column_name": st.column_config.Column("Column Name(s)"),
                "category": st.column_config.NumberColumn("Category"),
                "ok_range_type": st.column_config.Column("OK Range Type"),
                "ok_range_values": st.column_config.Column("OK Range Values"),
                "ttest": st.column_config.CheckboxColumn("t-test"),
                "prtest": st.column_config.CheckboxColumn("prtest"),
                "signrank": st.column_config.CheckboxColumn("Sign Rank Test"),
                "reliability": st.column_config.CheckboxColumn("Reliability Analysis"),
            },
        )


# =============================================================================
# Backcheck Column Actions - UI Configuration
# =============================================================================


def _render_search_type_selection(
    common_columns: list[str],
) -> tuple[str, str | None, list[str], bool]:
    """Render search type selection UI for backcheck columns.

    Parameters
    ----------
    common_columns : list[str]
        List of columns common to both survey and backcheck data.

    Returns
    -------
    tuple[str, str | None, list[str], bool]
        Search type, pattern, selected columns, and lock_cols flag.
    """
    search_type_options = [e.value for e in SearchType]
    search_type = st.selectbox(
        label="Search type",
        options=search_type_options,
        index=0,
        help="Select the type of search to perform on the column names.",
    )

    if search_type == SearchType.EXACT.value:
        backcheck_cols_sel = st.multiselect(
            label="Select columns to configure for backcheck",
            options=common_columns,
            default=None,
            help="Select column or group of columns to configure for backcheck comparison.",
        )
        pattern, lock_cols = None, None
        return search_type, pattern, backcheck_cols_sel, lock_cols
    else:
        pattern = st.text_input(
            label="Enter pattern to match column names",
            placeholder="Enter pattern to match column names",
            help="Enter the pattern to match column names based on the "
            "selected search type.",
        )
        if pattern:
            backcheck_cols_patt = expand_col_names(
                common_columns, pattern, search_type=search_type
            )
        else:
            backcheck_cols_patt = []

        st.write(
            "**Columns Selected:** ",
            ", ".join(backcheck_cols_patt) if backcheck_cols_patt else "None",
        )
        return search_type, pattern, backcheck_cols_patt, None


def _render_backcheck_category_options() -> int:
    """Render backcheck category selection UI.

    Returns
    -------
    int
        Selected category (1, 2, or 3).
    """
    with st.container(border=True):
        st.markdown("##### Backcheck Category Selection")
        options_map = {
            1: ":material/looks_one: Category 1",
            2: ":material/looks_two: Category 2",
            3: ":material/looks_3: Category 3",
        }

        category = st.pills(
            "Select Backcheck Category",
            options=options_map.keys(),
            format_func=lambda x: options_map[x],
            selection_mode="single",
            default=None,
            help="Select the backcheck category for the column(s).",
        )
    return category


def _render_ok_range_options() -> OkRangeOptions:
    """Render OK range options UI.

    Returns
    -------
    tuple[str, str]
        OK range type and OK range value.
    """
    with st.container(border=True):
        st.markdown("##### OK Range Selection")
        options_map = {
            "number": ":material/123: Value Range",
            "percentage": ":material/percent: Percentage Range",
        }
        ok_range_type = st.pills(
            "Select OK Range Type",
            options=options_map.keys(),
            format_func=lambda x: options_map[x],
            selection_mode="single",
            default=None,
            help="Select the type of OK range condition for the column(s).",
            key="ok_range_type_backchecks_pills",
        )
        if ok_range_type:
            ok_range_value: OkRangeValues = _get_ok_range_value(
                OkRangeType(ok_range_type)
            )
        else:
            ok_range_value = OkRangeValues(ok_range_neg=0.0, ok_range_pos=0.0)

    return OkRangeOptions(ok_range_type=ok_range_type, ok_range_value=ok_range_value)


def _render_backcheck_test_options(backcheck_category: int) -> BackcheckTestOptions:
    """Render backcheck test condition selection UI.

    Returns
    -------
    str
        Selected Back Check Test
    """
    with st.container(border=True):
        st.markdown("##### Statistical Test")
        with st.expander("Statisical Test Information", expanded=False):
            st.write(
                """
                Select the statistical test to apply for backcheck comparisons.

                - **ttest**: run paired two-sample mean-comparison tests for values in the back check and survey data.
                - **prtest**: run two-sample test of equality of proportions in the back check and survey data for dichotmous variables.
                - **signrank**: run Wilcoxon signed-rank tests for values in the back check and survey data.
                - **reliability**: calculate the simple response variance (SRV) and reliability ratio for type 2 and 3 variables.
                """
            )
        options_map = {
            "ttest": "t-test",
            "prtest": "prtest",
            "signrank": "sign rank test",
            "reliability": "reliability analysis",
        }

        # dont show reliability if category 1 is selected
        if backcheck_category == 1:
            options_map.pop("reliability")

        backcheck_test = st.pills(
            "Select Backcheck Statistical Test",
            options=options_map.keys(),
            format_func=lambda x: options_map[x],
            selection_mode="multi",
            default="ttest",
            help="Select the statistical test to apply for backcheck comparisons.",
            key="backcheck_test_backchecks_pills",
        )

    return BackcheckTestOptions(
        ttest="ttest" in backcheck_test,
        prtest="prtest" in backcheck_test,
        signrank="signrank" in backcheck_test,
        reliability="reliability" in backcheck_test,
    )


# ==============================================================================
# RESULTS DISPLAY RENDER FUNCTIONS
# ==============================================================================


def _render_backcheck_summary(
    survey_data: pl.DataFrame,
    backcheck_data: pl.DataFrame,
    backcheck_settings: BackcheckSettings,
    backcheck_analysis: pl.DataFrame | None = None,
) -> None:
    """Render summary metrics and progress against the backcheck target.

    Parameters
    ----------
    survey_data : pl.DataFrame
        Survey dataset.
    backcheck_data : pl.DataFrame
        Backcheck dataset.
    backcheck_settings : BackcheckSettings
        Backcheck settings including the staff columns and targets.
    backcheck_analysis : pl.DataFrame | None
        Comparison results marked with their error sources, for the share of
        mismatches attributed.
    """
    coverage = compute_backcheck_coverage(
        survey_data, backcheck_data, backcheck_settings
    )

    # Count unique enumerators and back checkers
    enumerator_col = backcheck_settings.enumerator
    backchecker_col = backcheck_settings.backchecker

    if enumerator_col and enumerator_col in survey_data.columns:
        n_enumerators = survey_data[enumerator_col].n_unique()
    else:
        n_enumerators = 0

    if backchecker_col and backchecker_col in backcheck_data.columns:
        n_backcheckers = backcheck_data[backchecker_col].n_unique()
    else:
        n_backcheckers = 0

    share = attributed_share(
        backcheck_analysis if backcheck_analysis is not None else pl.DataFrame()
    )
    metric_row(
        [
            ("Survey Observations", f"{len(survey_data):,}"),
            ("Backcheck Observations", f"{len(backcheck_data):,}"),
            (
                "Total Enumerators",
                f"{n_enumerators:,}" if n_enumerators > 0 else "N/A",
            ),
            (
                "Total Back Checkers",
                f"{n_backcheckers:,}" if n_backcheckers > 0 else "N/A",
            ),
            (
                "Mismatches Attributed",
                f"{share:.1f}%" if share is not None else "N/A",
                "Share of mismatches attributed to the enumerator, backchecker "
                "or respondent in Comparison Results Details.",
            ),
        ]
    )

    st.markdown("##### Targets")
    tc1, tc2 = st.columns(2)

    with tc1, st.container(border=True):
        _render_coverage_metric(coverage)

    if coverage is not None:
        with tc2:
            _render_expected_backchecks(coverage)

    _render_overall_error_rates(
        backcheck_analysis if backcheck_analysis is not None else pl.DataFrame()
    )


def _scoped_backcheck_analysis(
    project_id: str,
    page_name_id: str,
    scope: ComparisonScope,
    settings: BackcheckSettings,
) -> pl.DataFrame:
    """Compare the records in `scope` on the page's backcheck columns.

    Shared by the Backchecks tab and the Summary tab's error rate, so the
    two compare the same values.
    """
    column_settings = duckdb_get_table(
        project_id, check_table_name(BACKCHECKS_TABLE, page_name_id), "logs"
    )
    return compute_backcheck_analysis(
        scope.survey.data, scope.backcheck.data, settings, column_settings
    )


def overall_error_rate_percent(
    project_id: str,
    page_name_id: str,
    survey_data: pl.DataFrame,
    backcheck_data: pl.DataFrame,
    setting_file: str,
    config: dict,
) -> float | None:
    """Return the total error rate shown on the Backchecks tab, in percent.

    Uses the saved settings, backcheck columns and Records to Include
    filters, so it matches the tab. Computed without rendering the tab, for
    the Summary tab.

    Parameters
    ----------
    project_id : str
        Project identifier.
    page_name_id : str
        Page name identifier.
    survey_data : pl.DataFrame
        Survey data.
    backcheck_data : pl.DataFrame
        Backcheck data.
    setting_file : str
        Path to the page settings file.
    config : dict
        The page configuration the Backchecks tab starts from.

    Returns
    -------
    float | None
        The error rate, or None when no backcheck columns are configured,
        no values were compared, or the saved settings no longer fit the data.
    """
    try:
        total = _total_errors(
            project_id, page_name_id, survey_data, backcheck_data, setting_file, config
        )
    except ValueError:
        logger.warning(
            "Could not compute the backcheck error rate for page %s",
            page_name_id,
            exc_info=True,
        )
        return None
    return None if total is None else total.error_rate


@dataclass(frozen=True)
class _TotalErrors:
    """The comparisons behind the Backchecks tab's "Error Rate (Total)".

    Attributes
    ----------
    comparisons : pl.DataFrame
        The compared values in `TOTAL_CATEGORIES`.
    error_rate : float
        The total error rate, in percent.
    survey_key : str
        The saved Survey KEY column, which attributions are logged by.
    """

    comparisons: pl.DataFrame
    error_rate: float
    survey_key: str


def _total_errors(
    project_id: str,
    page_name_id: str,
    survey_data: pl.DataFrame,
    backcheck_data: pl.DataFrame,
    setting_file: str,
    config: dict,
) -> _TotalErrors | None:
    """Compare the values the Backchecks tab compares, without rendering it.

    Returns None when no backcheck columns are configured or no values were
    compared.

    Raises
    ------
    ValueError
        If the saved settings no longer fit the data (see
        `settings_no_longer_fit`).
    """
    try:
        settings = load_saved_backchecks_settings(
            setting_file, settings_from_page_config(config)
        )
        analysis = _scoped_backcheck_analysis(
            project_id,
            page_name_id,
            comparison_scope(survey_data, backcheck_data, setting_file),
            settings,
        )
    except (pl.exceptions.PolarsError, ValidationError, ValueError) as exc:
        raise settings_no_longer_fit("Backchecks", exc) from exc
    rates = compute_overall_error_rates(analysis)
    if not rates or rates[0].error_rate is None:
        return None
    return _TotalErrors(
        in_total_categories(analysis), rates[0].error_rate, settings.survey_key
    )


def _marked_errors(
    project_id: str, page_name_id: str, total: _TotalErrors
) -> pl.DataFrame:
    """Add each mismatch's attributed error source to the comparisons."""
    return mark_error_sources(
        total.comparisons,
        load_attribution_log(project_id, page_name_id),
        total.survey_key,
    )


def unattributed_mismatches(
    project_id: str,
    page_name_id: str,
    survey_data: pl.DataFrame,
    backcheck_data: pl.DataFrame,
    setting_file: str,
    config: dict,
) -> pl.DataFrame:
    """Return the mismatches `backchecks_headline` counts as outstanding.

    Takes its parameters. One row per value, with the columns ``survey_key``
    (as text), ``column_name``, ``survey_value`` and ``backcheck_value``.
    """
    total = _total_errors(
        project_id, page_name_id, survey_data, backcheck_data, setting_file, config
    )
    names = ("survey_key", "column_name", "survey_value", "backcheck_value")
    if total is None:
        return pl.DataFrame(schema=dict.fromkeys(names, pl.String))
    marked = _marked_errors(project_id, page_name_id, total)
    return marked.filter(
        pl.col(ERROR_SOURCE_COL) == ErrorSource.UNATTRIBUTED.value
    ).select(
        pl.col(total.survey_key).cast(pl.String).alias("survey_key"),
        *(pl.col(name).cast(pl.String) for name in names[1:]),
    )


def backchecks_headline(
    project_id: str,
    page_name_id: str,
    survey_data: pl.DataFrame,
    backcheck_data: pl.DataFrame,
    setting_file: str,
    config: dict,
) -> CheckHeadline | None:
    """Return the backchecks headline for Summary's check health row.

    Outstanding: the mismatches with no error source attributed. Resolved:
    the mismatches attributed to the enumerator, backchecker or respondent.
    Both count the mismatches behind the check's "Error Rate (Total)", which
    the detail shows and `rate` holds. Takes the parameters of
    `overall_error_rate_percent`.

    The error rate is above 0 on nearly every project, so the outstanding
    number is the unattributed mismatches rather than the rate.

    Returns
    -------
    CheckHeadline | None
        For example 3 outstanding, "4.25% error rate", or None when no values
        were compared.

    Raises
    ------
    ValueError
        If the saved settings no longer fit the data, so Summary shows the
        row as an error with the reason.
    """
    total = _total_errors(
        project_id, page_name_id, survey_data, backcheck_data, setting_file, config
    )
    if total is None:
        return None
    sources = count_error_sources(_marked_errors(project_id, page_name_id, total))
    unattributed = sources[ErrorSource.UNATTRIBUTED]
    return CheckHeadline(
        f"{unattributed:,}",
        f"{total.error_rate:.2f}% error rate",
        outstanding=unattributed,
        resolved=sum(sources.values()) - unattributed,
        rate=total.error_rate,
    )


@dataclass(frozen=True)
class EnumeratorMismatches:
    """Each enumerator's backcheck mismatches and values compared.

    Attributes
    ----------
    mismatches : dict[str, int]
        Mismatches by enumerator, less those attributed to the backchecker
        or the respondent, as the enumerator-adjusted error rate counts them.
    compared : dict[str, int]
        Values compared by enumerator.
    unattributed : int
        Mismatches, counted the same way, on submissions with no enumerator
        or whose KEY is not in the survey data.
    """

    mismatches: dict[str, int]
    compared: dict[str, int]
    unattributed: int = 0


def backcheck_mismatches_by_enumerator(
    project_id: str,
    page_name_id: str,
    survey_data: pl.DataFrame,
    backcheck_data: pl.DataFrame,
    setting_file: str,
    config: dict,
    scope: EnumeratorScope,
) -> EnumeratorMismatches | None:
    """Return each enumerator's mismatches behind the total error rate.

    The comparisons are those of the Backchecks tab's "Error Rate (Total)",
    with the saved settings, columns and Records to Include filters. Each is
    matched to the survey submission's enumerator, and its team, by the
    Survey KEY. Takes the parameters of `backchecks_headline` and the
    scope: the page's enumerator column, which may differ from the one the
    Backchecks settings name, and the team to count in, if any. With a
    team chosen, only comparisons on that team's submissions count.

    Returns
    -------
    EnumeratorMismatches | None
        None when no values were compared or the Survey KEY or enumerator
        column is not in the survey data.

    Raises
    ------
    ValueError
        If the saved settings no longer fit the data.
    """
    total = _total_errors(
        project_id, page_name_id, survey_data, backcheck_data, setting_file, config
    )
    key = None if total is None else total.survey_key
    enumerator = scope.enumerator
    if total is None or not {key, enumerator} <= set(survey_data.columns):
        return None
    if key not in total.comparisons.columns:
        return None
    in_scope = scope.keep(survey_data)
    owners = (
        in_scope.select(
            pl.col(key).cast(pl.String),
            pl.col(enumerator).cast(pl.String).alias("_enumerator"),
        )
        .drop_nulls()
        .unique(subset=key)
    )
    marked = mark_error_sources(
        total.comparisons, load_attribution_log(project_id, page_name_id), key
    ).with_columns(pl.col(key).cast(pl.String))
    if scope.narrowed:
        team_keys = in_scope[key].cast(pl.String).drop_nulls()
        marked = marked.filter(pl.col(key).is_in(team_keys.implode()))
    mismatches: dict[str, int] = {}
    compared: dict[str, int] = {}
    for (name,), rows in marked.join(owners, on=key, how="inner").group_by(
        "_enumerator"
    ):
        rates = compute_overall_error_rates(rows)
        if not rates or not rates[0].compared:
            continue
        compared[name] = rates[0].compared
        mismatches[name] = _enumerator_mismatches(rates[0].mismatches, rows)
    unowned = marked.join(owners, on=key, how="anti")
    rates = compute_overall_error_rates(unowned) if not unowned.is_empty() else []
    unattributed = _enumerator_mismatches(rates[0].mismatches, unowned) if rates else 0
    return EnumeratorMismatches(mismatches, compared, unattributed)


def _enumerator_mismatches(mismatches: int, rows: pl.DataFrame) -> int:
    """Leave out the mismatches attributed to the backchecker or respondent."""
    return mismatches - excused_mismatches(rows, "enumerator")


def _unattributed(
    comparisons: pl.DataFrame, log: pl.DataFrame, survey_key: str
) -> tuple[int, int]:
    """Count the mismatches `log` leaves unattributed and those it attributes."""
    sources = count_error_sources(mark_error_sources(comparisons, log, survey_key))
    unattributed = sources[ErrorSource.UNATTRIBUTED]
    return unattributed, sum(sources.values()) - unattributed


def backchecks_delta(
    project_id: str,
    page_name_id: str,
    survey_data: pl.DataFrame,
    backcheck_data: pl.DataFrame,
    setting_file: str,
    config: dict,
    window: DeltaWindow,
) -> CheckDelta | None:
    """Return the backchecks row's change over the comparison period.

    Outstanding: the unattributed mismatches `backchecks_headline` counts,
    less those on the backchecks dated on or before the period start.
    Resolved: the mismatches attributed now that were unattributed at the
    period start, so re-attributing a mismatch does not count it again.
    Takes the parameters of
    `backchecks_headline`, plus the window, whose backcheck date column the
    backchecks are dated by.

    Returns
    -------
    CheckDelta | None
        None when the backcheck date column is not set or not in the
        backcheck data, or no values were compared.

    Raises
    ------
    ValueError
        If the saved settings no longer fit the data.
    """
    date_col, as_of = window.backcheck_date, window.as_of
    if not date_col or date_col not in backcheck_data.columns:
        return None
    total = _total_errors(
        project_id, page_name_id, survey_data, backcheck_data, setting_file, config
    )
    if total is None:
        return None
    log = load_attribution_log(project_id, page_name_id)
    key = total.survey_key
    unattributed, _ = _unattributed(total.comparisons, log, key)
    earlier = on_or_before(backcheck_data, date_col, as_of)
    then = (
        None
        if earlier.is_empty()
        else _total_errors(
            project_id, page_name_id, survey_data, earlier, setting_file, config
        )
    )
    before = 0 if then is None else _unattributed(then.comparisons, log, key)[0]
    return CheckDelta(
        max(unattributed - before, 0),
        resolved=_attributed_since(total.comparisons, log, key, as_of),
    )


def backchecks_rate_change(
    project_id: str,
    page_name_id: str,
    survey_data: pl.DataFrame,
    backcheck_data: pl.DataFrame,
    setting_file: str,
    config: dict,
    window: DeltaWindow,
) -> float | None:
    """Return the change in the total error rate over the comparison period.

    The rate now less the rate on the backchecks dated on or before the
    period start, in percentage points. Takes the parameters of
    `backchecks_delta`.

    Returns
    -------
    float | None
        None when the backcheck date column is not set or not in the
        backcheck data, or no values were compared then or now.

    Raises
    ------
    ValueError
        If the saved settings no longer fit the data.
    """
    date_col = window.backcheck_date
    if not date_col or date_col not in backcheck_data.columns:
        return None
    now = _total_errors(
        project_id, page_name_id, survey_data, backcheck_data, setting_file, config
    )
    earlier = on_or_before(backcheck_data, date_col, window.as_of)
    if now is None or earlier.is_empty():
        return None
    then = _total_errors(
        project_id, page_name_id, survey_data, earlier, setting_file, config
    )
    return None if then is None else now.error_rate - then.error_rate


def backchecks_coverage(
    survey_data: pl.DataFrame,
    backcheck_data: pl.DataFrame,
    setting_file: str,
    config: dict,
) -> BackcheckCoverage | None:
    """Return the backcheck coverage the Backchecks Summary shows, without its UI.

    On the records the saved Records to Include filters keep, with the saved
    settings. None if either dataset lacks the survey ID column.

    Raises
    ------
    ValueError
        If the saved settings no longer fit the data.
    """
    try:
        settings = load_saved_backchecks_settings(
            setting_file, settings_from_page_config(config)
        )
        scope = comparison_scope(survey_data, backcheck_data, setting_file)
        return compute_backcheck_coverage(
            scope.survey.data, scope.backcheck.data, settings
        )
    except (pl.exceptions.PolarsError, ValidationError, ValueError) as exc:
        raise settings_no_longer_fit("Backchecks", exc) from exc


def _attributed_since(
    comparisons: pl.DataFrame, log: pl.DataFrame, survey_key: str, as_of: date
) -> int:
    """Count the mismatches attributed now that were unattributed at `as_of`.

    A mismatch attributed by `as_of` and attributed again in the period was
    already resolved, so it does not count.
    """
    if comparisons.is_empty():
        return 0
    unattributed = str(ErrorSource.UNATTRIBUTED)
    now = mark_error_sources(comparisons, log, survey_key)[ERROR_SOURCE_COL]
    then = mark_error_sources(
        comparisons, log.filter(~logged_after(log, as_of)), survey_key
    )[ERROR_SOURCE_COL]
    return ((now != unattributed) & (then == unattributed)).fill_null(False).sum()


def _render_overall_error_rates(backcheck_analysis: pl.DataFrame) -> None:
    """Render one card per error rate, total then by category.

    Each card shows the regular error rate, with the enumerator adjusted
    rate as a grey delta; the backchecker adjusted rate is in the help.
    """
    st.markdown("##### Error Rates")
    rates = compute_overall_error_rates(backcheck_analysis)
    if not rates:
        st.info(
            "Error rates appear here once backcheck columns are configured in "
            "the Backchecks Columns Configuration section above."
        )
        return

    # Bordered columns stretch to the tallest card, and every card has a
    # delta line, so the cards in the row are the same height.
    for col, rate in zip(st.columns(len(rates), border=True), rates, strict=True):
        compared = rate.error_rate is not None
        with col:
            st.metric(
                f"Error Rate ({rate.label})",
                f"{rate.error_rate:.2f}%" if compared else "N/A",
                delta=f"{rate.enumerator_adjusted:.2f}% adjusted"
                if compared
                else "No values compared",
                delta_color="off",
                delta_arrow="off",
                help=f"{rate.mismatches:,} mismatches out of {rate.compared:,} "
                "values compared. The delta is the adjusted error rate for "
                "enumerators, which leaves out mismatches attributed to the "
                "backchecker or respondent. Adjusted error rate for "
                f"backcheckers: {rate.backchecker_adjusted:.2f}%."
                if compared
                else "No values compared in this category.",
            )


def _render_coverage_metric(coverage: BackcheckCoverage | None) -> None:
    """Render the on-track coverage card with its delta against the target."""
    if coverage is None or coverage.on_track_percent is None:
        st.metric(
            "Backcheck Coverage",
            "N/A",
            help="Needs the survey ID column in both the survey and backcheck "
            "data, and at least one eligible survey.",
        )
        return

    target_percent = coverage.target_percent
    st.metric(
        "Backcheck Coverage",
        f"{coverage.on_track_percent:.1f}%",
        delta=f"{coverage.points_vs_target:+.1f} pts vs {target_percent:g}%",
        help=f"{coverage.backchecked:,} of {coverage.eligible:,} eligible unique "
        f"surveys have been backchecked. Target: {target_percent:g}%.",
    )


def _render_expected_backchecks(coverage: BackcheckCoverage) -> None:
    """Render backchecks done against expected, with the deviation as a delta."""
    if coverage.expected_backchecks is None:
        st.info(
            "Set the target number of responses for the survey in the page "
            "configuration to track progress towards the expected total "
            "number of backchecks."
        )
        return

    deviation = coverage.backchecked - coverage.expected_backchecks
    value = f"{coverage.backchecked:,} / {coverage.expected_backchecks:,}"
    # A 0% target expects no backchecks, so there is no percentage to show.
    if coverage.expected_progress_percent is not None:
        value += f" ({coverage.expected_progress_percent:.0f}%)"
    with st.container(border=True):
        st.metric(
            "Backchecks vs Expected",
            value,
            delta=f"{deviation:+,} backchecks vs target",
            help=f"Expected backchecks: {coverage.target_percent:g}% of the "
            "survey target, rounded up.",
        )


def _render_backchecker_productivity(
    data: pl.DataFrame,
    date: str,
    backchecker: str,
    settings_file: str,
) -> None:
    """Display backchecker productivity table.

    Shows backcheck submission counts by backchecker over time with configurable
    time periods (daily, weekly, monthly).

    Parameters
    ----------
    data : pl.DataFrame
        DataFrame containing backcheck data.
    date : str
        Date column name.
    backchecker : str
        Backchecker column name.
    settings_file : str
        Path to settings file for saving/loading configurations.
    """
    if not (backchecker and date):
        st.info(
            "Backchecker productivity requires a date and backchecker column to be selected. "
            "Go to the :material/settings: settings section above to select them."
        )
        return

    _render_backchecker_productivity_table(data, date, backchecker, settings_file)


@st.fragment
def _render_backchecker_productivity_table(
    data: pl.DataFrame,
    date: str,
    backchecker: str,
    settings_file: str,
) -> None:
    """Display backchecker productivity table.

    Shows backcheck submission counts by backchecker over time with configurable
    time periods (daily, weekly, monthly).

    Parameters
    ----------
    data : pl.DataFrame
        DataFrame containing backcheck data.
    date : str
        Date column name.
    backchecker : str
        Backchecker column name.
    settings_file : str
        Path to settings file for saving/loading configurations.
    """
    time_period = _render_time_period_selector_backchecks(settings_file)
    if time_period == "Week":
        weekstartday = _render_weekday_selector_backchecks(settings_file)
    else:
        weekstartday = "MON"  # Default value, not used for non-weekly periods

    group_by_cols = [backchecker]
    productivity_df = compute_backchecker_productivity(
        data, date, group_by_cols, time_period, weekstartday
    )

    column_config = {
        backchecker: st.column_config.TextColumn("Back Checker", pinned=True),
    }

    column_config.update(
        {
            col: st.column_config.NumberColumn(col, format="%d")
            for col in productivity_df.columns
            if col not in group_by_cols
        }
    )

    st.dataframe(
        productivity_df,
        hide_index=True,
        width="stretch",
        column_config=column_config,
    )


def _render_time_period_selector_backchecks(
    settings_file: str,
) -> Literal["Day", "Week", "Month"]:
    """Render time period selector widget using pills interface for backchecks.

    Displays a pills widget allowing users to choose the time aggregation period
    for backchecker productivity analysis (Day, Week, or Month).

    Parameters
    ----------
    settings_file : str
        Path to settings file for saving/loading configurations.

    Returns
    -------
    Literal["Day", "Week", "Month"]
        Selected time period.
    """
    options_map = {
        "Day": ":material/event: Daily",
        "Week": ":material/date_range: Weekly",
        "Month": ":material/calendar_month: Monthly",
    }

    with st.container(horizontal_alignment="left"):
        time_period = st.pills(
            label="Time Period",
            options=options_map.keys(),
            format_func=lambda x: options_map[x],
            help="Select time period for aggregating backchecker productivity",
            selection_mode="single",
            **check_view(settings_file).bind(
                "time_period_backchecker_productivity_key",
                options=list(options_map),
                default="Day",
            ),
        )

    return time_period or "Day"


def _render_weekday_selector_backchecks(
    settings_file: str,
) -> str:
    """Render weekday selector widget for backchecker productivity analysis.

    Displays a selectbox allowing users to choose the first day of the week
    for weekly productivity calculations.

    Parameters
    ----------
    settings_file : str
        Path to settings file for saving/loading configurations.

    Returns
    -------
    str
        Weekday offset code (e.g., "SUN", "MON") for calculations.
    """
    cl1, _ = st.columns([1, 3])
    with cl1:
        weekstartday_sel = st.selectbox(
            label="Select the first day of the week",
            options=WEEKDAY_NAMES,
            help="Select the first day of the week",
            **check_view(settings_file).bind(
                "week_start_day_backchecker_productivity_key",
                options=WEEKDAY_NAMES,
                index=WEEKDAY_NAMES.index("Monday"),
            ),
        )

    return WEEKDAY_OFFSET_MAP[weekstartday_sel]


def _render_enum_bcer_stats(
    survey_data: pl.DataFrame,
    backcheck_data: pl.DataFrame,
    backcheck_analysis: pl.DataFrame,
    backcheck_settings: BackcheckSettings,
    settings_file: str,
) -> None:
    """Render enumerator and backchecker coverage and error rate statistics.

    Displays per-staff backcheck coverage, plus error rates by category once
    backcheck columns are configured, with a pills selector to switch
    between enumerators and backcheckers.

    Parameters
    ----------
    survey_data : pl.DataFrame
        Survey dataset.
    backcheck_data : pl.DataFrame
        Backcheck dataset.
    backcheck_analysis : pl.DataFrame
        Results from compute_backcheck_analysis.
    backcheck_settings : BackcheckSettings
        Backcheck settings.
    settings_file : str
        Path to settings file for saving/loading configurations.
    """
    # Check if required columns are configured
    enumerator_col = backcheck_settings.enumerator
    backchecker_col = backcheck_settings.backchecker

    if not enumerator_col and not backchecker_col:
        st.info(
            "Enumerator and backchecker columns are required. "
            "Go to the :material/settings: settings section above to configure them."
        )
        return

    _render_enum_bcer_stats_table(
        survey_data,
        backcheck_data,
        backcheck_analysis,
        backcheck_settings,
        settings_file,
    )


_ADJUSTED_RATE_HELP = {
    "enumerator": "Mismatches not attributed to the backchecker or respondent, "
    "divided by values compared.",
    "backchecker": "Mismatches not attributed to the enumerator or respondent, "
    "divided by values compared.",
}


def _highlight_where(off_target: Callable[[float], bool]):
    """Return a Styler cell function that flags numbers `off_target` accepts."""

    def style(value: object) -> str:
        if isinstance(value, int | float) and off_target(value):
            return "background-color: #f8d7da; color: #842029"
        return ""

    return style


def _highlight_below_target(target_percent: float):
    """Return a Styler cell function that flags coverage below the target."""
    return _highlight_where(lambda value: value < target_percent)


def _highlight_above_target(target_percent: float):
    """Return a Styler cell function that flags error rates above the target."""
    return _highlight_where(lambda value: value > target_percent)


def _error_rate_columns(columns: list[str]) -> list[str]:
    """Return the regular and adjusted error rate columns of a stats table."""
    return [
        col
        for col in columns
        if col.startswith(("Error Rate % (", "Adjusted Error Rate % ("))
    ]


@st.fragment
def _render_enum_bcer_stats_table(
    survey_data: pl.DataFrame,
    backcheck_data: pl.DataFrame,
    backcheck_analysis: pl.DataFrame,
    backcheck_settings: BackcheckSettings,
    settings_file: str,
) -> None:
    """Render enumerator and backchecker statistics table with pills selector.

    Parameters
    ----------
    survey_data : pl.DataFrame
        Survey dataset.
    backcheck_data : pl.DataFrame
        Backcheck dataset.
    backcheck_analysis : pl.DataFrame
        Results from compute_backcheck_analysis.
    backcheck_settings : BackcheckSettings
        Backcheck settings.
    settings_file : str
        Path to settings file for saving/loading configurations.
    """
    # Determine available options
    enumerator_col = backcheck_settings.enumerator
    backchecker_col = backcheck_settings.backchecker

    options = ["Enumerator", "Backchecker"]

    # Pills selector
    view_selection = st.pills(
        label="View Statistics",
        options=options,
        help="Select which statistics to view",
        selection_mode="single",
        **check_view(settings_file).bind(
            "enum_bcer_stats_view_key", options=options, default=options[0]
        ),
    )

    # Compute and display statistics
    staff_type = "enumerator" if view_selection == "Enumerator" else "backchecker"
    stats_df = compute_staff_coverage(
        survey_data, backcheck_data, backcheck_settings, staff_type
    )

    if stats_df.is_empty():
        st.info(f"No {view_selection.lower()} statistics available.")
        return

    # Get staff column name for display
    staff_col = enumerator_col if staff_type == "enumerator" else backchecker_col

    if backcheck_analysis.is_empty():
        st.info(
            "Error rates appear here once backcheck columns are configured in "
            "the Backchecks Columns Configuration section above."
        )
    else:
        error_stats = compute_enumerator_backchecker_stats(
            survey_data,
            backcheck_data,
            backcheck_analysis,
            backcheck_settings,
            staff_type,
        )
        if not error_stats.is_empty():
            stats_df = stats_df.join(error_stats, on=staff_col, how="left")

    # Configure columns for wide format
    column_config = {
        staff_col: st.column_config.TextColumn(view_selection, pinned=True),
        "Surveys": st.column_config.NumberColumn(
            "Surveys", format="%d", help="Eligible unique submissions"
        ),
        "Backchecks": st.column_config.NumberColumn(
            "Backchecks", format="%d", help="Unique submissions backchecked"
        ),
        "Coverage %": st.column_config.NumberColumn("Coverage %"),
        "vs target": st.column_config.NumberColumn(
            "vs target", help="Coverage minus the target, in percentage points"
        ),
        "Avg Days": st.column_config.NumberColumn("Avg Days", format="%.1f"),
    }

    # Add category-specific columns
    for category in [1, 2, 3]:
        column_config[f"Non-Missing Survey (Cat {category})"] = (
            st.column_config.NumberColumn(
                f"Survey Values (Cat {category})", format="%d"
            )
        )
        column_config[f"Non-Missing Backcheck (Cat {category})"] = (
            st.column_config.NumberColumn(
                f"Backcheck Values (Cat {category})", format="%d"
            )
        )
        column_config[f"Values Compared (Cat {category})"] = (
            st.column_config.NumberColumn(f"Compared (Cat {category})", format="%d")
        )
        column_config[f"Mismatches (Cat {category})"] = st.column_config.NumberColumn(
            f"Mismatches (Cat {category})", format="%d"
        )
        column_config[f"Error Rate % (Cat {category})"] = st.column_config.NumberColumn(
            f"Error % (Cat {category})", format="%.2f"
        )
        column_config[f"Adjusted Error Rate % (Cat {category})"] = (
            st.column_config.NumberColumn(
                f"Adjusted Error % (Cat {category})",
                format="%.2f",
                help=_ADJUSTED_RATE_HELP[staff_type],
            )
        )

    # Add total columns
    column_config["Non-Missing Survey (Total)"] = st.column_config.NumberColumn(
        "Survey Values (Total)", format="%d"
    )
    column_config["Non-Missing Backcheck (Total)"] = st.column_config.NumberColumn(
        "Backcheck Values (Total)", format="%d"
    )
    column_config["Values Compared (Total)"] = st.column_config.NumberColumn(
        "Compared (Total)", format="%d"
    )
    column_config["Mismatches (Total)"] = st.column_config.NumberColumn(
        "Mismatches (Total)", format="%d"
    )
    column_config["Error Rate % (Total)"] = st.column_config.NumberColumn(
        "Error % (Total)", format="%.2f"
    )
    column_config["Adjusted Error Rate % (Total)"] = st.column_config.NumberColumn(
        "Adjusted Error % (Total)",
        format="%.2f",
        help=_ADJUSTED_RATE_HELP[staff_type],
    )

    error_target = backcheck_settings.error_rate_target_percent
    if staff_type == "backchecker" and error_target is None:
        st.dataframe(
            stats_df, hide_index=True, width="stretch", column_config=column_config
        )
        return

    # st.dataframe shows a Styler's formatted text, so format every cell here:
    # plain text by default, blank error rates for unbackchecked enumerators.
    formatters = {col: str for col in stats_df.columns}
    styler = stats_df.to_pandas(use_pyarrow_extension_array=True).style
    if staff_type == "enumerator":
        target_percent = effective_target_percent(backcheck_settings)
        formatters.update({"Coverage %": "{:.1f}%", "vs target": "{:+.1f}"})
        styler = styler.map(
            _highlight_below_target(target_percent), subset=["Coverage %"]
        )
    # Each rate column is compared with the target on its own, so a rate can
    # be over it while its adjusted rate is not.
    rate_columns = _error_rate_columns(stats_df.columns)
    formatters.update(dict.fromkeys(rate_columns, "{:.2f}"))
    if error_target is not None and rate_columns:
        styler = styler.map(_highlight_above_target(error_target), subset=rate_columns)
    styled_dataframe(
        styler.format(formatters, na_rep=""),
        hide_index=True,
        width="stretch",
        column_config=column_config,
    )


def _render_column_stats(
    survey_data: pl.DataFrame,
    backcheck_analysis: pl.DataFrame,
) -> None:
    """Render column statistics for backcheck analysis.

    Displays a table showing statistics for each column configured
    for backcheck analysis.

    Parameters
    ----------
    survey_data : pl.DataFrame
        Survey dataset.
    backcheck_analysis : pl.DataFrame
        Results from compute_backcheck_analysis.
    """
    if backcheck_analysis.is_empty():
        st.info(
            "No backcheck analysis results available. Configure backcheck columns in the settings section above."
        )
        return

    # Compute column statistics
    stats_df = compute_column_stats(survey_data, backcheck_analysis)

    if stats_df.is_empty():
        st.info("No column statistics available.")
        return

    # Configure columns
    column_config = {
        "Column Name": st.column_config.TextColumn("Column Name", pinned=True),
        "Category": st.column_config.NumberColumn("Category", format="%d"),
        "Data Type": st.column_config.TextColumn("Data Type"),
        "# of Values": st.column_config.NumberColumn("# of Values", format="%d"),
        "Values Compared": st.column_config.NumberColumn(
            "Values Compared", format="%d"
        ),
        "Mismatches": st.column_config.NumberColumn("Mismatches", format="%d"),
        "Error Rate (%)": st.column_config.NumberColumn(
            "Error Rate (%)", format="%.2f"
        ),
        **{
            f"{source} Mismatches": st.column_config.NumberColumn(
                f"{source} Mismatches", format="%d"
            )
            for source in ErrorSource
        },
        "Test Results": st.column_config.TextColumn("Test Results", width="large"),
    }

    st.dataframe(
        stats_df, hide_index=True, width="stretch", column_config=column_config
    )


@st.fragment
def _get_available_additional_columns(
    data: pl.DataFrame,
    survey_key: str,
    survey_id: str,
    backcheck_analysis: pl.DataFrame,
) -> list[str]:
    """Get available additional columns for display.

    Parameters
    ----------
    data : pl.DataFrame
        Source data (survey or backcheck).
    survey_key : str
        Survey key column name.
    survey_id : str
        Survey ID column name.
    backcheck_analysis : pl.DataFrame
        Backcheck analysis results.

    Returns
    -------
    list[str]
        List of available additional columns.
    """
    excluded_columns = {
        survey_key,
        survey_id,
        "column_name",
        "survey_value",
        "backcheck_value",
        "match_status",
        "category",
        ERROR_SOURCE_COL,
    }

    return sorted(
        [
            col
            for col in data.columns
            if col not in excluded_columns and col not in backcheck_analysis.columns
        ]
    )


def _render_additional_columns_selector(
    survey_data: pl.DataFrame,
    backcheck_data: pl.DataFrame,
    survey_key: str,
    survey_id: str,
    backcheck_analysis: pl.DataFrame,
    view: ViewState | None = None,
) -> tuple[list[str], list[str]]:
    """Render additional columns selector UI.

    The columns chosen are saved to ``view``.

    Parameters
    ----------
    survey_data : pl.DataFrame
        Survey dataset.
    backcheck_data : pl.DataFrame
        Backcheck dataset.
    survey_key : str
        Survey key column name.
    survey_id : str
        Survey ID column name.
    backcheck_analysis : pl.DataFrame
        Backcheck analysis results.

    Returns
    -------
    tuple[list[str], list[str]]
        Selected survey and backcheck extra columns.
    """
    with st.expander("Show Additional Columns", expanded=False):
        col1, col2 = st.columns(2)

        survey_additional_cols = _get_available_additional_columns(
            survey_data, survey_key, survey_id, backcheck_analysis
        )
        backcheck_additional_cols = _get_available_additional_columns(
            backcheck_data, survey_key, survey_id, backcheck_analysis
        )

        with col1:
            survey_extra_cols = st.multiselect(
                "Additional Survey Columns",
                options=survey_additional_cols,
                help="Select additional columns from survey data to display",
                **bind_widget(
                    view,
                    "bc_survey_extra_cols",
                    options=survey_additional_cols,
                    multi=True,
                ),
            )

        with col2:
            backcheck_extra_cols = st.multiselect(
                "Additional Backcheck Columns",
                options=backcheck_additional_cols,
                help="Select additional columns from backcheck data to display",
                **bind_widget(
                    view,
                    "bc_backcheck_extra_cols",
                    options=backcheck_additional_cols,
                    multi=True,
                ),
            )

    return survey_extra_cols, backcheck_extra_cols


def _apply_backcheck_filters(
    backcheck_analysis: pl.DataFrame,
    match_filter: str,
    selected_columns: list[str],
) -> pl.DataFrame:
    """Apply filters to backcheck analysis data.

    Parameters
    ----------
    backcheck_analysis : pl.DataFrame
        Backcheck analysis results.
    match_filter : str
        Match status filter option.
    selected_columns : list[str]
        Selected column names.

    Returns
    -------
    pl.DataFrame
        Filtered data.
    """
    filtered_data = backcheck_analysis.clone()

    # Filter by match status
    if match_filter == "Mismatches Only":
        filtered_data = filtered_data.filter(pl.col("match_status") == "mismatch")

    # Filter by selected columns
    if selected_columns:
        filtered_data = filtered_data.filter(
            pl.col("column_name").is_in(selected_columns)
        )

    return filtered_data


def _join_extra_columns(
    filtered_data: pl.DataFrame,
    source_data: pl.DataFrame,
    survey_key: str,
    join_key: str,
    extra_cols: list[str],
    suffix_label: str,
) -> pl.DataFrame:
    """Join extra display columns from survey or backcheck data onto results.

    Shared by `_add_extra_survey_columns` and `_add_extra_backcheck_columns`,
    which both select extra columns keyed by `survey_key` from a source
    dataset, suffix them with a label identifying their origin, and left-join
    them onto the filtered comparison results - differing only in which
    dataset they read from, which key they join on, and the suffix label.

    Parameters
    ----------
    filtered_data : pl.DataFrame
        Filtered backcheck analysis data.
    source_data : pl.DataFrame
        Source dataset to pull extra columns from (survey or backcheck).
    survey_key : str
        Survey key column name, used to look up rows in `source_data`.
    join_key : str
        Column name in `filtered_data` to join on (the survey key for
        survey columns, or the suffixed backcheck key for backcheck columns).
    extra_cols : list[str]
        Extra columns to add from `source_data`.
    suffix_label : str
        Label appended to each extra column name, e.g. "Survey" or
        "Backcheck".

    Returns
    -------
    pl.DataFrame
        Data with extra columns added.
    """
    if not extra_cols or join_key not in filtered_data.columns:
        return filtered_data

    # Prepare extra columns with unique names
    cols_to_add = source_data.select([survey_key] + extra_cols).unique(
        subset=[survey_key]
    )

    # Rename to match the target join key if it differs from survey_key
    if join_key != survey_key:
        cols_to_add = cols_to_add.rename({survey_key: join_key})

    # Suffix columns to avoid conflicts
    rename_map = {col: f"{col} ({suffix_label})" for col in extra_cols}
    cols_to_add = cols_to_add.rename(rename_map)

    return filtered_data.join(cols_to_add, on=join_key, how="left")


def _add_extra_survey_columns(
    filtered_data: pl.DataFrame,
    survey_data: pl.DataFrame,
    survey_key: str,
    survey_extra_cols: list[str],
) -> pl.DataFrame:
    """Add extra survey columns to filtered data.

    Parameters
    ----------
    filtered_data : pl.DataFrame
        Filtered backcheck analysis data.
    survey_data : pl.DataFrame
        Survey dataset.
    survey_key : str
        Survey key column name.
    survey_extra_cols : list[str]
        Extra columns to add from survey.

    Returns
    -------
    pl.DataFrame
        Data with extra survey columns added.
    """
    return _join_extra_columns(
        filtered_data, survey_data, survey_key, survey_key, survey_extra_cols, "Survey"
    )


def _add_extra_backcheck_columns(
    filtered_data: pl.DataFrame,
    backcheck_data: pl.DataFrame,
    survey_key: str,
    backcheck_key: str,
    backcheck_extra_cols: list[str],
) -> pl.DataFrame:
    """Add extra backcheck columns to filtered data.

    Parameters
    ----------
    filtered_data : pl.DataFrame
        Filtered backcheck analysis data.
    backcheck_data : pl.DataFrame
        Backcheck dataset.
    survey_key : str
        Survey key column name.
    backcheck_key : str
        Backcheck key column name.
    backcheck_extra_cols : list[str]
        Extra columns to add from backcheck.

    Returns
    -------
    pl.DataFrame
        Data with extra backcheck columns added.
    """
    return _join_extra_columns(
        filtered_data,
        backcheck_data,
        survey_key,
        backcheck_key,
        backcheck_extra_cols,
        "Backcheck",
    )


def _build_display_columns(
    filtered_data: pl.DataFrame,
    survey_key: str,
    survey_id: str,
    backcheck_key: str,
) -> list[str]:
    """Build list of columns to display.

    Parameters
    ----------
    filtered_data : pl.DataFrame
        Filtered data.
    survey_key : str
        Survey key column name.
    survey_id : str
        Survey ID column name.
    backcheck_key : str
        Backcheck key column name.

    Returns
    -------
    list[str]
        Ordered list of columns to display.
    """
    display_columns = [
        "column_name",
        "survey_value",
        "backcheck_value",
        "match_status",
        ERROR_SOURCE_COL,
        "category",
    ]

    # Add survey_id if it exists
    if survey_id and survey_id in filtered_data.columns:
        display_columns.insert(0, survey_id)

    # Add survey_key if it exists
    if survey_key in filtered_data.columns:
        display_columns.insert(1 if survey_id in display_columns else 0, survey_key)

    # Add backcheck_key if it exists
    if backcheck_key in filtered_data.columns:
        display_columns.insert(2 if survey_id in display_columns else 1, backcheck_key)

    # Add any additional columns requested
    for col in filtered_data.columns:
        if col not in display_columns and (
            col.endswith("(Survey)") or col.endswith("(Backcheck)")
        ):
            display_columns.append(col)

    # Filter to only include columns that exist in the data
    return [col for col in display_columns if col in filtered_data.columns]


def _prepare_display_data(
    filtered_data: pl.DataFrame, display_columns: list[str]
) -> pl.DataFrame:
    """Prepare data for display by selecting columns and removing empty rows.

    Parameters
    ----------
    filtered_data : pl.DataFrame
        Filtered data.
    display_columns : list[str]
        Columns to display.

    Returns
    -------
    pl.DataFrame
        Prepared display data.
    """
    # Select only the display columns
    display_data = filtered_data.select(display_columns)

    # Remove rows where both survey_value and backcheck_value are null
    display_data = display_data.filter(
        ~(pl.col("survey_value").is_null() & pl.col("backcheck_value").is_null())
    )

    return display_data


# Header of the error source column in the comparison table and the log
ERROR_SOURCE_LABEL = "Error Source"


def _error_source_column(*, pinned: bool = False) -> Any:
    """Return the column config of the Error Source column."""
    return st.column_config.TextColumn(
        ERROR_SOURCE_LABEL,
        help="Who caused the mismatch, as attributed by a reviewer.",
        pinned=pinned,
    )


def _build_column_config(
    survey_key: str,
    survey_id: str | None,
    backcheck_key: str,
    filtered_data: pl.DataFrame,
) -> dict:
    """Build column configuration for dataframe display.

    Parameters
    ----------
    survey_key : str
        Survey key column name.
    survey_id : str
        Survey ID column name.
    backcheck_key : str
        Backcheck key column name.
    filtered_data : pl.DataFrame
        Filtered data.

    Returns
    -------
    dict
        Column configuration dictionary.
    """
    column_config = {
        "column_name": st.column_config.TextColumn("Column Name"),
        "survey_value": st.column_config.TextColumn("Survey Value"),
        "backcheck_value": st.column_config.TextColumn("Backcheck Value"),
        "match_status": st.column_config.TextColumn("Match Status"),
        ERROR_SOURCE_COL: _error_source_column(),
        "category": st.column_config.NumberColumn("Category", format="%d"),
    }

    # Add survey_id to config if it exists (pinned)
    if survey_id and survey_id in filtered_data.columns:
        column_config[survey_id] = st.column_config.TextColumn(survey_id, pinned=True)

    # Add survey_key to config if it exists
    if survey_key in filtered_data.columns:
        column_config[survey_key] = st.column_config.TextColumn("Survey Key")

    # Add backcheck key to config if it exists
    if backcheck_key in filtered_data.columns:
        column_config[backcheck_key] = st.column_config.TextColumn("Backcheck Key")

    return column_config


@st.fragment
def _render_comparison_results_section(
    survey_data: pl.DataFrame,
    backcheck_data: pl.DataFrame,
    backcheck_analysis: pl.DataFrame,
    backcheck_settings: BackcheckSettings,
    review: "AttributionContext | None",
    view: ViewState | None = None,
) -> None:
    """Render Comparison Results Details as a fragment.

    Filtering, selecting rows and opening the Review dialog rerun only this
    section, not the whole report. Saving an attribution reruns the whole app
    so the rates elsewhere on the page are refreshed.
    """
    _render_backcheck_comparison_results(
        survey_data,
        backcheck_data,
        backcheck_analysis,
        backcheck_settings,
        review,
        view=view,
    )


def _render_backcheck_comparison_results(
    survey_data: pl.DataFrame,
    backcheck_data: pl.DataFrame,
    backcheck_analysis: pl.DataFrame,
    backcheck_settings: BackcheckSettings,
    review: "AttributionContext | None" = None,
    *,
    view: ViewState | None = None,
) -> None:
    """Render detailed backcheck comparison results with filtering options.

    The column, extra column and match status filters are saved to ``view``.

    Displays a table showing each individual comparison with options to filter
    by match status, select specific columns, and add additional data columns.
    With `review`, mismatches can be attributed to an error source.

    Parameters
    ----------
    survey_data : pl.DataFrame
        Survey dataset.
    backcheck_data : pl.DataFrame
        Backcheck dataset.
    backcheck_analysis : pl.DataFrame
        Results from compute_backcheck_analysis.
    backcheck_settings : BackcheckSettings
        Backcheck configuration settings.
    review : AttributionContext | None
        Where attributions are saved; None for a read-only table.
    """
    if backcheck_analysis.is_empty():
        st.info(
            "No backcheck comparison results available. Configure backcheck columns in the settings section above."
        )
        return

    # Extract settings
    survey_key = backcheck_settings.survey_key
    survey_id = backcheck_settings.survey_id
    backcheck_key = merged_backcheck_name(survey_key)

    # Get available columns from backcheck_analysis
    available_columns = sorted(
        backcheck_analysis["column_name"].unique().drop_nulls().to_list()
    )

    if not available_columns:
        st.info("No comparison results available.")
        return

    # Render filter controls
    selected_columns = st.multiselect(
        "Filter by Columns",
        available_columns,
        help="Select which columns to show comparison results for",
        **bind_widget(
            view,
            "bc_filter_columns",
            options=available_columns,
            multi=True,
            default=available_columns,
        ),
    )

    survey_extra_cols, backcheck_extra_cols = _render_additional_columns_selector(
        survey_data, backcheck_data, survey_key, survey_id, backcheck_analysis, view
    )

    match_options = ["All Results", "Mismatches Only"]
    match_filter = st.pills(
        "Filter by Match Status",
        options=match_options,
        selection_mode="single",
        **bind_widget(
            view, "bc_match_filter", options=match_options, default="All Results"
        ),
    )

    # Apply filters and add extra columns
    filtered_data = _apply_backcheck_filters(
        backcheck_analysis, match_filter, selected_columns
    )

    if filtered_data.is_empty():
        st.info("No results match the selected filters.")
        return

    filtered_data = _add_extra_survey_columns(
        filtered_data, survey_data, survey_key, survey_extra_cols
    )
    filtered_data = _add_extra_backcheck_columns(
        filtered_data, backcheck_data, survey_key, backcheck_key, backcheck_extra_cols
    )

    # Build display columns and prepare data
    display_columns = _build_display_columns(
        filtered_data, survey_key, survey_id, backcheck_key
    )
    display_data = _prepare_display_data(filtered_data, display_columns)

    if display_data.is_empty():
        st.info("No results match the selected filters.")
        return

    # A stable order, so a row position reported by a Review click resolves
    # to the same comparison on the rerun it triggers.
    sort_cols = [
        col
        for col in ("column_name", survey_key, backcheck_key)
        if col in display_data.columns
    ]
    display_data = display_data.sort(sort_cols, nulls_last=True, maintain_order=True)

    # Display results
    st.caption(f"Showing {len(display_data):,} comparison records")
    if review is not None:
        st.caption(
            "Click **Review** on a mismatch to attribute it to the enumerator, "
            "backchecker or respondent. To attribute several at once, select "
            "their rows, then click **Review** on one of them. Attribution "
            "never changes the data or the regular error rate."
        )

    column_config = _build_column_config(
        survey_key, survey_id, backcheck_key, display_data
    )

    _render_comparison_table(display_data, column_config, survey_key, review)


# ==============================================================================
# MISMATCH ATTRIBUTION
# ==============================================================================

# `queue_notice` scope of the confirmation shown after the post-save rerun.
_NOTICE_SCOPE = "backchecks_attribution"

# First column of the comparison table: a button that opens the dialog.
REVIEW_BUTTON_COL = "_review"
REVIEW_BUTTON_LABEL = ":material/edit_note: Review"
# Pixels that fit the label; left unset, the button column is sized too wide.
REVIEW_BUTTON_WIDTH = 100
_REVIEW_CLICK_KEY = "backchecks_attribution_review_click"
_COMPARISON_TABLE_KEY = "backchecks_comparison_table"


@dataclass(frozen=True)
class AttributionContext:
    """Where the Backchecks page saves attributions, and the current log."""

    project_id: str
    page_name_id: str
    log: pl.DataFrame


def _render_comparison_table(
    display_data: pl.DataFrame,
    column_config: dict[str, Any],
    survey_key: str,
    review: AttributionContext | None,
) -> None:
    """Render the comparison table; with `review`, mismatches can be reviewed.

    Each mismatch row has a pinned Review button, and rows can be selected.
    Clicking Review opens the attribution dialog for that row, or for every
    selected mismatch if the row is selected.
    """
    if review is None:
        st.dataframe(
            display_data, hide_index=True, width="stretch", column_config=column_config
        )
        return

    # Survey and backcheck fields can be added to the table, so avoid their names.
    button_col = REVIEW_BUTTON_COL
    while button_col in display_data.columns:
        button_col = f"_{button_col}"
    # Review and Error Source come first and stay pinned while scrolling.
    shown = display_data.select(
        pl.when(is_mismatch()).then(pl.lit(REVIEW_BUTTON_LABEL)).alias(button_col),
        pl.col(ERROR_SOURCE_COL),
        pl.all().exclude(ERROR_SOURCE_COL),
    )
    column_config = {
        **column_config,
        button_col: st.column_config.ButtonColumn(
            "",
            type="tertiary",
            pinned=True,
            width=REVIEW_BUTTON_WIDTH,
            key=_REVIEW_CLICK_KEY,
            help="Attribute this mismatch, or every selected one, to an error source.",
        ),
        ERROR_SOURCE_COL: _error_source_column(pinned=True),
    }
    event = st.dataframe(
        shown,
        hide_index=True,
        width="stretch",
        column_config=column_config,
        key=_COMPARISON_TABLE_KEY,
        on_select="rerun",
        selection_mode="multi-row",
    )

    # The click is only present during the rerun it triggers, so the dialog
    # opens once per click; widgets inside the dialog rerun just the dialog.
    click = st.session_state.get(_REVIEW_CLICK_KEY)
    if not click:
        return
    selected = list(event.selection.rows) if event is not None else []
    rows = rows_to_review(display_data, click["row"], selected)
    if not rows.is_empty():
        _attribution_dialog(rows, survey_key, review)


@st.dialog("Attribute mismatches to an error source", width="large")
def _attribution_dialog(
    rows: pl.DataFrame, survey_key: str, review: AttributionContext
) -> None:
    """Show the attribution form for `rows` in a dialog."""
    _render_attribution_form(rows, survey_key, review)


_SOURCE_HELP = {
    ErrorSource.ENUMERATOR: "The survey value is wrong.",
    ErrorSource.BACKCHECKER: "The backcheck value is wrong.",
    ErrorSource.RESPONDENT: "The respondent gave different answers.",
    ErrorSource.UNATTRIBUTED: "Clear an earlier attribution.",
}


def _plural_mismatches(n: int) -> str:
    return f"{n:,} mismatch{'es' if n != 1 else ''}"


def _render_attribution_form(
    rows: pl.DataFrame, survey_key: str, review: AttributionContext
) -> None:
    """Render the attribution form for mismatch `rows` and save on submit.

    The values are shown read-only: attribution never changes the data. A
    note is required for Backchecker and Respondent. A successful save
    reruns the page so the tables and rates reflect it.
    """
    st.markdown(
        f"Attribute **{_plural_mismatches(rows.height)}** to an error source. "
        "This changes only the adjusted error rate: the data, the mismatch "
        "counts and the regular error rate stay as they are."
    )
    backcheck_key = backcheck_key_col(rows, survey_key)
    # When the survey KEY is the merge ID, it is also the backcheck KEY.
    shown_cols = [
        col
        for col in dict.fromkeys(
            (
                survey_key,
                backcheck_key,
                "column_name",
                "survey_value",
                "backcheck_value",
                ERROR_SOURCE_COL,
            )
        )
        if col in rows.columns
    ]
    st.dataframe(
        rows.select(shown_cols),
        hide_index=True,
        width="stretch",
        column_config=_build_column_config(survey_key, None, backcheck_key, rows),
    )

    sources = list(ErrorSource)
    current = (
        rows[ERROR_SOURCE_COL].unique().to_list()
        if ERROR_SOURCE_COL in rows.columns
        else []
    )
    default = sources.index(ErrorSource(current[0])) if len(current) == 1 else 0
    source = st.radio(
        "Error source",
        options=sources,
        index=default,
        horizontal=True,
        captions=[_SOURCE_HELP[option] for option in sources],
        key="backchecks_attribution_source",
    )
    needs_note = note_required(source)
    note = st.text_area(
        "Note (required)" if needs_note else "Note (optional)",
        key="backchecks_attribution_note",
        placeholder="Why the mismatch has this source",
    )
    missing_note = needs_note and not note.strip()
    if missing_note:
        st.caption(f"A note is required to attribute a mismatch to {source}.")

    if not st.button(
        "Save attribution",
        type="primary",
        width="stretch",
        disabled=missing_note,
        key="backchecks_attribution_save",
    ):
        return

    try:
        entries = build_attribution_entries(
            rows, survey_key, source, note, get_reviewer_name(), datetime.now()
        )
        save_attributions(review.project_id, review.page_name_id, entries)
    except ValueError as e:
        st.error(str(e))
        return
    except (OSError, duckdb.Error, pl.exceptions.PolarsError):
        logger.exception("Could not save backcheck attributions")
        st.error("Could not save the attribution. Check the cache folder.")
        return

    # A full rerun closes the dialog and refreshes the tables and rates. The
    # dialog opens from a fragment, so ask for the whole app explicitly.
    queue_notice(
        _NOTICE_SCOPE,
        "toast",
        f"Attributed {_plural_mismatches(rows.height)} to {source}.",
    )
    st.rerun(scope="app")


def _attribution_guidance() -> str:
    """Return the demo steps that attribute two mismatches to error sources."""
    first, second = DEMO_ATTRIBUTION_NO_NOTE, DEMO_ATTRIBUTION_WITH_NOTE
    return (
        "**Attribute mismatches to an error source.** A mismatch is not always "
        "the enumerator's fault. Select **Mismatches Only**, then:\n\n"
        f"1. Find the **{first.column}** mismatch for KEY **{first.record.key}** "
        f"(survey **{first.survey_value}**, backcheck **{first.backcheck_value}**). "
        f"Click **{REVIEW_BUTTON_LABEL}** in its first column. The "
        "**Attribute mismatches to an error source** dialog opens.\n"
        f"2. Choose **{first.source}** under **Error source** (the survey value "
        "is wrong). The **Note (optional)** can stay blank. Click **Save "
        "attribution**.\n"
        f"3. Review the **{second.column}** mismatch for KEY **{second.record.key}** "
        f"(survey **{second.survey_value}**, backcheck "
        f"**{second.backcheck_value}**) and choose **{second.source}**. This "
        "source needs a reason, so enter one under **Note (required)** (e.g., "
        "*A member moved in after the survey*) and click **Save attribution**.\n\n"
        f"The pinned **{ERROR_SOURCE_LABEL}** column shows each attribution. "
        "Attribution never changes the data or the regular error rate: it only "
        "feeds the adjusted error rate on the **Error Rates** cards and the "
        "**Mismatches Attributed** metric. To attribute several mismatches at "
        "once, select their rows and click **Review** on one of them; choose "
        "**Unattributed** to clear an attribution."
    )


def _render_attribution_log(log: pl.DataFrame) -> None:
    """Render the attribution history, newest first, in an expander."""
    with st.expander("Attribution log", icon=":material/history:"):
        if log.is_empty():
            st.info("No mismatches have been attributed yet.")
            return
        st.caption(
            "Every attribution, newest first. The latest one for a mismatch "
            "applies while its survey and backcheck values are unchanged."
        )
        st.dataframe(
            attribution_history(log),
            hide_index=True,
            width="stretch",
            column_config={
                "survey_key": st.column_config.TextColumn("Survey Key"),
                "backcheck_key": st.column_config.TextColumn("Backcheck Key"),
                "column_name": st.column_config.TextColumn("Column Name"),
                "survey_value": st.column_config.TextColumn("Survey Value"),
                "backcheck_value": st.column_config.TextColumn("Backcheck Value"),
                "source": st.column_config.TextColumn(ERROR_SOURCE_LABEL),
                "note": st.column_config.TextColumn("Note"),
                "user": st.column_config.TextColumn("User"),
                "date": st.column_config.DatetimeColumn("Date"),
            },
        )


# ==============================================================================
# MAIN ENTRY POINT
# ==============================================================================


def _render_comparison_scope(scope: ComparisonScope) -> None:
    """State which records are compared, and any filter that failed."""
    for records in (scope.survey, scope.backcheck):
        if records.error:
            st.error(
                f"The {records.label} Records to Include filter on the "
                f"Duplicates check could not be applied, so no {records.label} "
                f"records are compared: {records.error}"
            )
    lines = scope_captions(scope)
    if lines:
        hint = "Change Records to Include in the Duplicates check settings."
        # Two trailing spaces make a Markdown line break.
        st.caption("  \n".join([*lines, hint]))


def _render_id_problem_warning(
    scope: ComparisonScope, survey_data: pl.DataFrame, survey_id: str | None
) -> None:
    """Warn about duplicate and unmatched IDs left out of the comparison."""
    warning = id_problem_warning(id_problem_counts(scope, survey_data, survey_id))
    if warning:
        st.warning(warning, icon=":material/content_copy:")


def backchecks_settings_section(
    project_id: str,
    survey_data: pl.DataFrame,
    backcheck_data: pl.DataFrame,
    setting_file: str,
    config: dict,
    survey_columns: ColumnByType,
    backcheck_columns: ColumnByType,
) -> BackcheckSettings:
    """Draw the check's settings panel and return the settings.

    The report starts with it; the check page also shows it alone under the
    empty state when the backcheck data has no rows, so it stays reachable.
    """
    with reset_filters_beside(check_view(setting_file)):
        return backchecks_report_settings(
            project_id,
            setting_file,
            survey_data,
            backcheck_data,
            settings_from_page_config(config),
            survey_columns.categorical_columns,
            survey_columns.datetime_columns,
            backcheck_columns.categorical_columns,
            backcheck_columns.datetime_columns,
        )


def backchecks_report(
    project_id: str,
    page_name_id: str,
    survey_data: pl.DataFrame,
    backcheck_data: pl.DataFrame,
    setting_file: str,
    config: dict,
    survey_columns: ColumnByType,
    backcheck_columns: ColumnByType,
) -> None:
    """
    Generate and display backchecks report.

    Parameters
    ----------
    project_id : str
        Project identifier.
    page_name_id : str
        Page name identifier.
    survey_data : pl.DataFrame
        Survey data.
    backcheck_data : pl.DataFrame
        Backcheck data.
    setting_file : str
        Path to the settings file.
    config : dict
        Configuration dictionary.
    """
    st.title("Backchecks Report")
    show_queued_notices(_NOTICE_SCOPE)

    demo_callout(
        """
        This check compares original survey responses against back check responses to
        identify discrepancies.

        It has five sections:
        - **Backchecks Columns Configuration**: Define which columns to compare and
          how to categorise them.
        - **Backchecks Summary**: High-level metrics on coverage and backchecker
          productivity.
        - **Enumerator Backchecker Error Statistics**: Error rates broken down by
          enumerator and backchecker.
        - **Column Statistics**: Per-column comparison results and error rates.
        - **Comparison Results Details**: Row-level table of every comparison made.

        **Start here**: Open the :material/settings: settings panel above to confirm
        your column selections, then configure your backcheck columns below.
        """
    )

    backcheck_settings = backchecks_settings_section(
        project_id,
        survey_data,
        backcheck_data,
        setting_file,
        config,
        survey_columns,
        backcheck_columns,
    )

    # The comparison and coverage use the records the Duplicates tab's
    # Records to Include filters keep; the settings above list every column.
    all_survey_data = survey_data
    scope = comparison_scope(survey_data, backcheck_data, setting_file)
    _render_comparison_scope(scope)
    survey_data = scope.survey.data

    # Outlier columns configuration
    st.subheader("Backchecks Columns Configuration")

    demo_callout(
        f"""
        ##### Backchecks Columns Configuration
        Use the :material/add: **Add Backcheck Column** button to configure which
        columns to compare between the survey and backcheck datasets. For each column
        you can set:
        - **Select Backcheck Category**: A numeric group (e.g., 1 for critical questions,
          2 for secondary questions) used to aggregate error rates in the summary.
        - **Select OK Range Type**: An acceptable difference for numeric columns, as a
          **Value Range** or a **Percentage Range**.
        - **Select Backcheck Statistical Test**: An optional test comparing the survey
          and backcheck values.

        ##### Instructions for Demo:
        Add the following columns using the :material/add: **Add Backcheck Column** button.
        Columns with the same settings can be added together in one configuration.

        | Column | Category | OK Range |
        |--------|----------|----------|
        | {DemoBackcheckColumn.AGE} | 1 | Value Range, -1 to 1 |
        | {DemoBackcheckColumn.HOUSEHOLD_COUNT} | 2 | None |
        | {DemoBackcheckColumn.MINC_PRI} | 1 | None |
        | {DemoBackcheckColumn.NPINC_OUT} | 1 | None |
        | {DemoBackcheckColumn.NO_SAVE} | 1 | None |
        | {DemoBackcheckColumn.PRI_GOVT_SCH} | 1 | None |
        """
    )

    common_columns = list(
        set(survey_columns.categorical_columns).intersection(
            set(backcheck_columns.categorical_columns)
        )
    )
    _render_backchecks_column_actions(
        project_id, page_name_id, all_survey_data, backcheck_data, common_columns
    )

    # Compute backcheck analysis
    _backcheck_analysis = _scoped_backcheck_analysis(
        project_id, page_name_id, scope, backcheck_settings
    )
    review = AttributionContext(
        project_id, page_name_id, load_attribution_log(project_id, page_name_id)
    )
    _backcheck_analysis = mark_error_sources(
        _backcheck_analysis, review.log, backcheck_settings.survey_key
    )

    st.subheader("Backchecks Summary")

    demo_callout(
        """
        ##### Backchecks Summary
        Five metrics appear here: Survey Observations, Backcheck Observations,
        Total Enumerators, Total Back Checkers, and Mismatches Attributed (the
        share of mismatches you have attributed to an error source in
        Comparison Results Details below). Below them, the **Targets**
        section shows Backcheck Coverage, the share of eligible unique surveys
        that have been backchecked, with how far it is above or below the
        backcheck target. When the survey's target number of responses is set
        in the page configuration, it also shows backchecks done against the
        total number of backchecks expected, with how many above or below.
        Under **Error Rates**, one card each shows the total error rate and the
        error rate for each category, with the adjusted error rate for
        enumerators as the delta.

        Below the metrics, a **Backchecker Productivity** table shows submission
        counts per backchecker over time. Use the **Daily / Weekly / Monthly** pills
        to change the time granularity.
        """
    )

    _render_backcheck_summary(
        survey_data, scope.backcheck.data, backcheck_settings, _backcheck_analysis
    )

    _render_backchecker_productivity(
        backcheck_data,
        backcheck_settings.backcheck_date,
        backcheck_settings.backchecker,
        setting_file,
    )

    st.subheader("Enumerator Backchecker Error Statistics")

    demo_callout(
        """
        ##### Enumerator Backchecker Error Statistics
        Use the **Enumerator / Backchecker** pills to switch between two views.
        The enumerator view shows each enumerator's eligible surveys, how many
        were backchecked, and their coverage against the target, with coverage
        below target highlighted. The backchecker view shows backchecks done.
        Once backcheck columns are configured, both views also show values
        compared, number of mismatches, and error rate, broken down by category.
        """
    )

    _render_enum_bcer_stats(
        survey_data,
        scope.backcheck.data,
        _backcheck_analysis,
        backcheck_settings,
        setting_file,
    )

    st.subheader("Column Statistics")

    demo_callout(
        """
        ##### Column Statistics
        A table showing per-column comparison results for every column you configured
        above. Columns include: Column Name, Category, Data Type, # of Values,
        Values Compared, Mismatches, Error Rate (%), and Test Results.
        """
    )

    _render_column_stats(survey_data, _backcheck_analysis)

    st.subheader("Comparison Results Details")

    demo_callout(
        """
        ##### Comparison Results Details
        A row-level table of every comparison made between the survey and backcheck
        datasets. Use the **Filter by Columns** multiselect to focus on specific
        columns, and the **Filter by Match Status** pills to show all results or
        mismatches only. You can also add extra columns from the survey or backcheck
        dataset to provide more context alongside each comparison.
        """
    )
    demo_callout(_attribution_guidance())

    _render_id_problem_warning(scope, all_survey_data, backcheck_settings.survey_id)
    _render_comparison_results_section(
        survey_data,
        scope.backcheck.data,
        _backcheck_analysis,
        backcheck_settings,
        review,
        check_view(setting_file),
    )
    demo_callout(
        "Expand **Attribution log** to see every attribution you saved, newest "
        f"first, with its **{ERROR_SOURCE_LABEL}**, **Note**, **User** and **Date**."
    )
    _render_attribution_log(review.log)

    st.write("---")
    demo_callout(
        "**Next**: :material/arrow_upward: Scroll up and select "
        "**Exploration → Descriptive Stats**."
    )


def backchecks_status(
    backcheck_data_name: str | None, backcheck_data: pl.DataFrame | None
) -> StatusResult:
    """Return the backchecks check's status for the check page navigation.

    Parameters
    ----------
    backcheck_data_name : str | None
        The page's backcheck dataset, if one is selected.
    backcheck_data : pl.DataFrame | None
        The backcheck data as loaded, or None.
    """
    if not backcheck_data_name:
        return StatusResult(
            CheckStatus.NOT_SET_UP,
            "No backcheck dataset is selected for this page. Choose one on the "
            "Configure Checks page.",
        )
    state = (
        TableState.MISSING
        if backcheck_data is None
        else get_table_state(backcheck_data)
    )
    if state is TableState.MISSING:
        return StatusResult(
            CheckStatus.NOT_SET_UP,
            f"No data found for **{backcheck_data_name}**. Import it on the "
            "Import Data page.",
        )
    if state is TableState.NO_ROWS:
        return StatusResult(
            CheckStatus.NOT_APPLICABLE,
            no_rows_message(backcheck_data_name, "analyze"),
        )
    return READY
