"""Check configuration view for DataSure application."""

import sys

import streamlit as st

from datasure.overview.settings import (
    DESCRIPTION_MAX_LENGTH,
    TITLE_MAX_LENGTH,
    SummaryReportSettings,
    load_summary_report,
    save_summary_report,
    summary_report_path,
)
from datasure.utils.config_utils import (
    ConfigurationService,
    add_check_configuration_form,
    edit_check_configuration_form,
    remove_check_configuration_form,
    render_configuration_table,
)
from datasure.utils.duckdb_utils import duckdb_get_aliases
from datasure.utils.names import name_id
from datasure.utils.navigations_utils import (
    add_demo_navigation,
    demo_callout,
    demo_sidebar_help,
    page_navigation,
    show_demo_next_action,
)
from datasure.utils.onboarding_utils import (
    ImportDemoInfo,
    demo_expander,
    is_demo_project,
)
from datasure.utils.ui_utils import (
    page_header,
    queue_notice,
    section_header,
    show_queued_notices,
)

# Add demo navigation and guidance (skip during tests)
if "pytest" not in sys.modules:
    add_demo_navigation("config_view.py", step=4)
    demo_sidebar_help()


def _get_project_id() -> str:
    """
    Get project ID from session state.

    Returns
    -------
        Project ID string

    Raises
    ------
        Stops execution if no project ID found
    """
    project_id: str = st.session_state.st_project_id

    if not project_id:
        st.info(
            "Select a project from the Start page and import data. "
            "You can also create a new project from the Start page."
        )
        st.stop()

    return project_id


def _render_header() -> None:
    """Render page header and description."""
    page_header(
        "Configure Checks",
        "Set up the quality checks DataSure will run on your survey data.",
    )


def _render_configuration_actions(project_id: str, alias_list: list[str]) -> None:
    """
    Render add and remove configuration actions.

    Args:
        project_id: Current project ID
        alias_list: List of available dataset aliases
    """
    col1, col2, col3 = st.columns([0.4, 0.3, 0.3])

    with col1:
        st.button(
            ":material/add: Add New Check Configuration",
            on_click=add_check_configuration_form,
            args=(project_id, alias_list),
            width="stretch",
            type="primary",
        )

    with col2:
        st.button(
            ":material/edit: Edit Check Configuration",
            on_click=edit_check_configuration_form,
            args=(project_id, alias_list),
            width="stretch",
        )

    with col3:
        remove_check_configuration_form(project_id)


def _render_configurations_display(config_service: ConfigurationService) -> None:
    """
    Display existing check configurations.

    Args:
        config_service: Service instance for configuration operations
    """
    check_config_log = config_service.get_all_configurations()

    if check_config_log.is_empty():
        st.info(
            "No check configurations found. Please add a check configuration to start."
        )
    else:
        render_configuration_table(check_config_log)


SUMMARY_REPORT_NOTICES = "summary_report"


def _summary_report_from_form(
    saved: SummaryReportSettings,
    enabled: bool,
    title: str,
    description: str,
    includes: dict[str, bool],
) -> SummaryReportSettings:
    """Return the settings the Summary Report form sets.

    Includes are keyed by each page's ``page_name_id``; pages not on the
    form keep their saved choice.
    """
    return SummaryReportSettings(
        enabled=enabled,
        title=title,
        description=description,
        included_pages=saved.included_pages,
    ).with_includes(includes)


def _render_summary_report(
    project_id: str, config_service: ConfigurationService
) -> None:
    """Render the Summary Report section: the Project Overview page's settings.

    The enable toggle, the project title and description, and an include
    toggle per HFC page. Saving reruns the app so the navigation shows or
    hides Project Overview at once.

    Args:
        project_id: Current project ID
        config_service: Service instance for configuration operations
    """
    st.divider()
    section_header("Summary Report", icon=":material/summarize:")
    st.caption(
        "Project Overview sums up the included pages for PIs and donors. It "
        "shows totals only, never individual records, IDs, names or column names."
    )
    show_queued_notices(SUMMARY_REPORT_NOTICES)
    page_names = config_service.get_page_names()
    if not page_names:
        st.info("Add a check configuration to include its page in the summary report.")
        return

    path = summary_report_path(project_id)
    saved = load_summary_report(path)
    with st.form(f"summary_report__{project_id}"):
        enabled = st.toggle(
            "Show Project Overview",
            value=saved.enabled,
            key=f"summary_report_enabled__{project_id}",
            help="Adds Project Overview at the top of DQA Reports when at least "
            "one page is included.",
        )
        title = st.text_input(
            "Project title",
            value=saved.title,
            max_chars=TITLE_MAX_LENGTH,
            key=f"summary_report_title__{project_id}",
        )
        description = st.text_area(
            "Description",
            value=saved.description,
            max_chars=DESCRIPTION_MAX_LENGTH,
            key=f"summary_report_description__{project_id}",
        )
        st.markdown("**Pages to include**")
        includes = {}
        for page_name in page_names:
            page_id = name_id(page_name)
            includes[page_id] = st.toggle(
                page_name,
                value=page_id in saved.included_pages,
                key=f"summary_report_include__{project_id}__{page_id}",
            )
        submitted = st.form_submit_button("Save Summary Report", type="primary")

    if not submitted:
        return
    settings = _summary_report_from_form(
        saved, bool(enabled), title or "", description or "", includes
    )
    save_summary_report(path, settings)
    if settings.enabled and not settings.included(list(includes)):
        queue_notice(
            SUMMARY_REPORT_NOTICES,
            "warning",
            "Saved. Include at least one page to show Project Overview.",
        )
    else:
        queue_notice(SUMMARY_REPORT_NOTICES, "success", "Summary Report saved.")
    # The navigation is built at the start of a run, so rerun to update it.
    st.rerun()


def _render_navigation(config_service: ConfigurationService) -> None:
    """
    Render page navigation or demo next action.

    Args:
        config_service: Service instance for configuration operations
    """
    check_config_log = config_service.get_all_configurations()

    if is_demo_project():
        st.divider()

        if check_config_log.is_empty():
            demo_callout(
                "Create a check configuration above to unlock the **View Quality Reports** button.",
                "warning",
            )
        else:
            demo_expander(
                "Proceed to Quality Reports",
                ImportDemoInfo.get_info_message("proceed_to_hfcs_info"),
                expanded=False,
            )
            show_demo_next_action(4, "st_output_page1", "View Quality Reports")
    else:
        if len(st.session_state.st_output_pages) > 0:
            next_page = {
                "page_name": st.session_state.st_output_pages[0],
                "label": "Next: Output Page →",
            }
        else:
            next_page = None
        page_navigation(
            prev={
                "page_name": st.session_state.st_prep_data_page,
                "label": "← Back: Prepare Data",
            },
            next=next_page,
        )


def main() -> None:
    """Main entry point for the configuration view."""
    # Get project context
    project_id = _get_project_id()
    alias_list = duckdb_get_aliases(project_id=project_id)

    # Initialize services
    config_service = ConfigurationService(project_id)

    # Render page sections
    _render_header()

    section_header("Check Configurations")

    _render_configuration_actions(project_id, alias_list)
    _render_configurations_display(config_service)
    _render_summary_report(project_id, config_service)
    _render_navigation(config_service)


# Execute main function (skip during tests)
if "pytest" not in sys.modules:
    main()
