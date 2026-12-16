"""Check configuration view for DataSure application."""

import logging
import sys

import streamlit as st

from datasure.overview.breakdowns import MANY_VALUES, breakdown_choices
from datasure.overview.builder import PageRef
from datasure.overview.settings import (
    DESCRIPTION_MAX_LENGTH,
    MAX_BREAKDOWNS,
    MAX_SUPPRESSION_THRESHOLD,
    MIN_SUPPRESSION_THRESHOLD,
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


logger = logging.getLogger(__name__)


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
    breakdowns: dict[str, list[str]],
    threshold: int,
) -> SummaryReportSettings:
    """Return the settings the Summary Report form sets.

    Includes and breakdown columns are keyed by each page's
    ``page_name_id``; pages not on the form keep their saved choices.
    """
    return (
        SummaryReportSettings(
            enabled=enabled,
            title=title,
            description=description,
            included_pages=saved.included_pages,
            breakdowns=saved.breakdowns,
            suppression_threshold=threshold,
        )
        .with_includes(includes)
        .with_breakdowns(breakdowns)
    )


def _breakdown_picker(project_id: str, page: PageRef, saved: list[str]) -> list[str]:
    """Draw a page's "Break down by" picker; return the columns chosen.

    Offers the page's columns whose values may be shown as group labels:
    not identifier or GPS columns, nor ones that could be free text
    (`breakdown_choices`). A saved column no longer offered stays chosen,
    marked "(not shown now)". When the columns can't be read the saved ones
    are kept.
    """
    try:
        choices = breakdown_choices(project_id, page)
    # UI boundary: one page's data must not stop the dialog. The error is
    # shown in place of the page's picker and its saved columns are kept, so
    # the rest of the dialog still saves (see CONTRIBUTING "Error Handling
    # Conventions").
    except Exception:
        logger.exception("Could not read the columns of page %r", page.page_name)
        st.error(
            "Could not read this page's data, so its breakdown columns can't "
            "be changed now.",
            icon=":material/error:",
        )
        return saved
    if not choices:
        st.caption("Load this page's data to choose breakdown columns.")
        return saved
    names = [choice.name for choice in choices]
    # Saved columns the page's data no longer allows, such as a categorical
    # column that looks like free text with few submissions so far. They
    # stay saved, and Project Overview shows them once the data allows.
    withheld = [column for column in saved if column not in names]
    if withheld:
        st.caption(
            f"Not shown on Project Overview now: {', '.join(withheld)}. The "
            "page's current data makes them look like identifiers, GPS or "
            "free text, or they are no longer in it. They stay chosen and "
            "show again once the data allows; remove them to drop them."
        )
    chosen = st.multiselect(
        f"Break {page.page_name} down by",
        options=names + withheld,
        default=saved,
        format_func=lambda c: f"{c} (not shown now)" if c in withheld else c,
        max_selections=MAX_BREAKDOWNS,
        key=f"summary_report_breakdowns__{project_id}__{page.page_name_id}",
        help=f"Up to {MAX_BREAKDOWNS} columns, such as district or treatment "
        "arm. Identifier and GPS columns are never offered, nor are columns "
        f"with more than {MANY_VALUES} distinct values or text columns where "
        "most answers were given by only one submission, since they may be "
        "free text.",
    )
    return list(chosen)


def _summary_report_status(saved: SummaryReportSettings, page_names: list[str]) -> str:
    """One line saying whether Project Overview is on and which pages it has."""
    included = [name for name in page_names if name_id(name) in saved.included_pages]
    pages = f"{len(included)} of {len(page_names)} pages included" + (
        f": {', '.join(included)}" if included else ""
    )
    if saved.shows_overview([name_id(name) for name in page_names]):
        return f":green[:material/check_circle:] **On**, {pages}."
    if saved.enabled:
        return f":orange[:material/warning:] **On, but hidden**: {pages}."
    return f":gray[:material/do_not_disturb_on:] **Off**, {pages}."


def _summary_report_dialog_body(project_id: str, page_names: list[str]) -> None:
    """Draw the Project Overview setup: the toggle, title, description and pages.

    Starts from the saved settings, so it both sets up and edits them.
    Saving reruns the app, which closes the dialog and shows or hides
    Project Overview in the navigation at once.

    Args:
        project_id: Current project ID
        page_names: The project's check pages, in navigation order
    """
    path = summary_report_path(project_id)
    saved = load_summary_report(path)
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
    breakdowns = {}
    for page_number, page_name in enumerate(page_names, start=1):
        page_id = name_id(page_name)
        includes[page_id] = st.toggle(
            page_name,
            value=page_id in saved.included_pages,
            key=f"summary_report_include__{project_id}__{page_id}",
        )
        if includes[page_id]:
            breakdowns[page_id] = _breakdown_picker(
                project_id,
                PageRef(page_number, page_name, page_id),
                saved.breakdown_columns(page_id),
            )
    threshold = st.number_input(
        "Suppression threshold",
        min_value=MIN_SUPPRESSION_THRESHOLD,
        max_value=MAX_SUPPRESSION_THRESHOLD,
        value=saved.suppression_threshold,
        step=1,
        key=f"summary_report_threshold__{project_id}",
        help="Breakdown groups with fewer submissions than this are hidden to "
        "protect respondent privacy.",
    )

    save_col, cancel_col = st.columns(2)
    if cancel_col.button("Cancel", width="stretch", key="summary_report_cancel"):
        st.rerun()
    if not save_col.button(
        "Save", type="primary", width="stretch", key="summary_report_save"
    ):
        return
    settings = _summary_report_from_form(
        saved,
        bool(enabled),
        title or "",
        description or "",
        includes,
        breakdowns,
        int(threshold),
    )
    save_summary_report(path, settings)
    if settings.enabled and not settings.included(list(includes)):
        queue_notice(
            SUMMARY_REPORT_NOTICES,
            "warning",
            "Saved. Include at least one page to show Project Overview.",
        )
    else:
        queue_notice(SUMMARY_REPORT_NOTICES, "success", "Project Overview saved.")
    # The navigation is built at the start of a run, so rerun to update it.
    st.rerun()


summary_report_dialog = st.dialog("Project Overview Setup", width="medium")(
    _summary_report_dialog_body
)


def _render_summary_report(
    project_id: str, config_service: ConfigurationService
) -> None:
    """Render the Summary Report section: Project Overview's status and setup.

    A line says whether Project Overview is on and which pages it includes,
    and a button opens the setup dialog: "Set up" before anything is saved,
    "Edit" after.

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
    st.markdown(_summary_report_status(saved, page_names))
    st.button(
        ":material/edit: Edit Project Overview"
        if path.exists()
        else ":material/add: Set Up Project Overview",
        on_click=summary_report_dialog,
        args=(project_id, page_names),
        key=f"summary_report_open__{project_id}",
    )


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
