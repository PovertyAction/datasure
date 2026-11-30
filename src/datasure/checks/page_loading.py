"""Load a check page's configuration and data, without Streamlit.

The check page template and the Project Overview both read a page through
these, so the overview sees exactly the data and settings the page does.
"""

import polars as pl

from datasure.checks.context import CheckData, PageConfig
from datasure.utils.cache_utils import get_cache_path
from datasure.utils.config_utils import CheckConfiguration
from datasure.utils.duckdb_utils import duckdb_get_table, duckdb_table_exists
from datasure.utils.names import STORED_NAME, name_id
from datasure.utils.settings_utils import get_check_config_settings


def load_data_with_fallback(
    project_id: str,
    data_name: str,
    db_names: tuple[str, ...] = ("corrected", "prep", "raw"),
) -> pl.DataFrame:
    """
    Load data with cascading fallback through multiple databases.

    Attempts to load data from databases in the specified order, returning the
    first table that exists. A table with no rows counts as found: a prep step
    or correction that dropped every record must not fall back to older data.

    Parameters
    ----------
    project_id : str
        The project identifier.
    data_name : str
        The name/alias of the data table to load.
    db_names : tuple[str, ...]
        Database names to try in order (default: corrected -> prep -> raw).

    Returns
    -------
    pl.DataFrame
        The loaded data, or a DataFrame with no columns if none found.
    """
    for db_name in db_names:
        if duckdb_table_exists(project_id=project_id, alias=data_name, db_name=db_name):
            return duckdb_get_table(
                project_id=project_id,
                alias=data_name,
                db_name=db_name,
            )

    # Return empty DataFrame if all attempts fail
    return pl.DataFrame()


def load_page_config(project_id: str, page_number: int) -> PageConfig:
    """
    Load all configuration data for a specific output page.

    Parameters
    ----------
    project_id : str
        The project identifier.
    page_number : int
        The page number to load configuration for.

    Returns
    -------
    PageConfig
        Complete configuration data for the page.

    Raises
    ------
    ValueError
        If the page configuration cannot be loaded.
    """
    page_data_index = page_number - 1

    # Get configuration from check_config table
    check_config_info: dict = get_check_config_settings(
        project_id=project_id,
        page_row_index=page_data_index,
    )

    # A page saved before the name rule keeps its name.
    check_config = CheckConfiguration.model_validate(
        check_config_info, context=STORED_NAME
    )

    # Validate configuration
    page_name = check_config.page_name

    # Generate page name ID for file naming
    page_name_id = name_id(page_name)

    # Set up setting file paths
    cache_settings_base = get_cache_path(project_id, "settings")
    setting_file = cache_settings_base / f"page_{page_name_id}_settings.json"
    missing_setting_file = (
        cache_settings_base / f"page_{page_name_id}_missing_settings.json"
    )

    return PageConfig(
        page_number=page_number,
        page_name=page_name,
        page_name_id=page_name_id,
        survey_data_name=check_config.survey_data_name,
        survey_key=check_config.survey_key,
        survey_id=check_config.survey_id,
        survey_date=check_config.survey_date,
        enumerator=check_config.enumerator,
        team=check_config.team,
        formversion=check_config.formversion,
        duration=check_config.duration,
        survey_target=check_config.survey_target,
        backcheck_data_name=check_config.backcheck_data_name,
        backcheck_date=check_config.backcheck_date,
        backchecker=check_config.backchecker,
        backchecker_team=check_config.backchecker_team,
        backcheck_target_percent=check_config.backcheck_target_percent,
        tracking_data_name=check_config.tracking_data_name,
        setting_file=setting_file,
        missing_setting_file=missing_setting_file,
    )


def load_check_data(project_id: str, config: PageConfig) -> CheckData:
    """
    Load all data required for running checks.

    Parameters
    ----------
    project_id : str
        The project identifier.
    config : PageConfig
        Page configuration containing data source information.

    Returns
    -------
    CheckData
        Loaded data for running checks.
    """
    # Load main survey data
    page_data = load_data_with_fallback(project_id, config.survey_data_name)

    # Load backcheck data if configured
    backcheck_data = None
    if config.backcheck_data_name:
        backcheck_data = load_data_with_fallback(project_id, config.backcheck_data_name)

    # Load the tracking file or master list if configured
    tracking_data = None
    if config.tracking_data_name:
        tracking_data = load_data_with_fallback(project_id, config.tracking_data_name)

    return CheckData(
        page_data=page_data,
        backcheck_data=backcheck_data,
        tracking_data=tracking_data,
    )
