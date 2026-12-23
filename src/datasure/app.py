import base64
import logging
import os
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path

import streamlit as st

from datasure.overview.settings import load_summary_report, summary_report_path
from datasure.utils.cache_utils import get_cache_path, read_only_reason
from datasure.utils.config_utils import ConfigurationService
from datasure.utils.names import name_id
from datasure.utils.project_registry import read_registry, stamp_last_used
from datasure.utils.reviewer import render_reviewer_setting
from datasure.utils.session_defaults import init_app_session_state

# Set to "top" by a host to move the page menu out of the sidebar.
NAV_POSITION_ENV_VAR = "DATASURE_NAV_POSITION"


@st.cache_data
def _image_data_uri(path: str) -> str:
    """Return a base64 data URI for an image, cached so it is encoded once."""
    encoded = base64.b64encode(Path(path).read_bytes()).decode()
    return f"data:image/png;base64,{encoded}"


# Root logging config belongs to the application entry point, not to
# library modules. No-op if the root logger is already configured.
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

# Get the directory where this module is located
_package_dir = Path(__file__).parent
_views_dir = _package_dir / "views"

# --- PAGE SETUP --- #

# Resolve assets (package first, then fallback to project root for dev)
_assets_dir = _package_dir / "assets"
if not _assets_dir.exists():
    _assets_dir = Path.cwd() / "assets"

# set_page_config must be the first Streamlit command and run only once.
# page_icon accepts what st.image accepts: SVG is supported as an inline
# string (not a .svg file path), so read the markup and pass it directly.
_favicon_file = _assets_dir / "datasure-icon.svg"
_favicon = _favicon_file.read_text() if _favicon_file.exists() else ":material/home:"
st.set_page_config(
    page_title="DataSure",
    page_icon=_favicon,
    layout="wide",
)

# initialize session states
init_app_session_state()

# Where the page menu goes. A host that shows DataSure inside its own page,
# beside its own side menu, sets DATASURE_NAV_POSITION=top to move DataSure's
# menu to a bar across the top. Every page stays reachable either way, and
# the sidebar keeps the rest of its content.
_nav_position = (
    "top"
    if os.environ.get(NAV_POSITION_ENV_VAR, "").strip().lower() == "top"
    else "sidebar"
)
# The last group is a divider in the sidebar. A top bar shows each group as a
# drop-down, which needs a name to be usable.
_last_group = "---" if _nav_position == "sidebar" else "Corrections and export"

# A host that embeds DataSure opens a project by URL (?project=<id>): every
# page load starts a new session, which would otherwise land on Start Here
# with no project. Applied once per session, so choosing another project in
# the app is not undone by a URL that still names the first one.
if "st_url_project_applied" not in st.session_state:
    st.session_state.st_url_project_applied = True
    _url_project = st.query_params.get("project", "")
    # UI boundary: a link that can't be opened (a cache folder that can't be
    # created, an unreadable registry, or a view sync that fails on a
    # read-only or damaged folder) must not stop the page from loading. Log
    # it, say so, and continue to Start Here with no project. The link is not
    # retried this session: the user opens the project from Start Here
    # instead. Sessions without a link skip this block entirely.
    try:
        if _url_project:
            _projects_file = get_cache_path("projects.json")
            if _url_project in read_registry(_projects_file):
                # Sync before activating, so a failure leaves no project open
                # whose views never synced.
                ConfigurationService(_url_project).sync_output_view_files()
                st.session_state.st_project_id = _url_project
                stamp_last_used(_projects_file, _url_project)
    except Exception:
        logger.exception("Could not open project %r from the URL", _url_project)
        st.error(
            "DataSure couldn't open the project in this link. "
            "Open it from **Start Here** instead.",
            icon=":material/error:",
        )

# start page
start_page = st.Page(
    page=str(_views_dir / "start_view.py"),
    title="Start Here",
    icon=":material/home:",
    default=True,
)

st.session_state.st_start_page = start_page

# config data import page
import_data_page = st.Page(
    page=str(_views_dir / "import_view.py"),
    title="Import Data",
    icon=":material/sync:",
)

st.session_state.st_import_data_page = import_data_page

# config data prep page
prep_data_page = st.Page(
    page=str(_views_dir / "prep_view.py"),
    title="Prepare Data",
    icon=":material/rule_settings:",
)

st.session_state.st_prep_data_page = prep_data_page

# config data checks config page
config_checks_page = st.Page(
    page=str(_views_dir / "config_view.py"),
    title="Configure Checks",
    icon=":material/manufacturing:",
)

st.session_state.st_config_checks_page = config_checks_page

if not st.session_state.st_project_id:
    # --- NAVIGATION MENU WITH START PAGE ONLY #
    _pages = {"": [start_page]}
else:
    # get list of current config page_names
    _config_service = ConfigurationService(st.session_state.st_project_id)
    page_names = _config_service.get_page_names()
    page_count = len(page_names)
    # A command may have added a page while the app was open
    _config_service.add_missing_page_files(page_count)

    if page_count >= 1:
        st.session_state.st_output_pages = []
        for i in range(0, page_count):
            page_name = page_names[i]
            page_number = i + 1
            output_page = st.Page(
                page=str(_views_dir / f"output_view_{page_number}.py"),
                title=page_name,
                icon=f":material/counter_{page_number}:",
            )

            st.session_state.st_output_pages.append(output_page)

        corr_page = st.Page(
            page=str(_views_dir / "correction_view.py"),
            title="Correct Data",
            icon=":material/cleaning_services:",
        )

        replication_page = st.Page(
            page=str(_views_dir / "replication_view.py"),
            title="Export Replication Package",
            icon=":material/package_2:",
        )

        st.session_state.st_output_page1 = st.session_state.st_output_pages[
            0
        ]  # for demo

        # Project Overview goes first under DQA Reports, only when the
        # Summary Report is enabled with at least one existing page included.
        _report_pages = list(st.session_state.st_output_pages)
        _summary_report = load_summary_report(
            summary_report_path(st.session_state.st_project_id)
        )
        if _summary_report.shows_overview([name_id(name) for name in page_names]):
            _report_pages.insert(
                0,
                st.Page(
                    page=str(_views_dir / "project_overview_view.py"),
                    title="Project Overview",
                    icon=":material/summarize:",
                ),
            )
        st.session_state.st_corr_page = corr_page
        st.session_state.st_replication_page = replication_page

        # --- NAVIGATION MENU WITH CHECK OUTPUTS AND CORRECTION PAGES--- #
        _pages = {
            "": [start_page, import_data_page, prep_data_page, config_checks_page],
            "DQA Reports": _report_pages,
            _last_group: [corr_page, replication_page],
        }
    else:
        # --- NAVIGATION MENU WITHOUT CHECK OUTPUTS AND CORRECTION PAGES--- #
        _pages = {
            "": [start_page, import_data_page, prep_data_page, config_checks_page],
        }

# While Load data runs, the app has only the Import page, and hides its menu.
# Opening another page starts a new script run, which stops the load partway
# through a dataset; with one page there is none to open, and the sidebar
# logo, which links home only when the app has several pages, is no link.
_import_running = bool(
    st.session_state.st_import_running and st.session_state.st_project_id
)
if _import_running:
    nav_menu = st.navigation([import_data_page], position="hidden")
else:
    nav_menu = st.navigation(_pages, position=_nav_position)


# --- GLOBAL ASSETS --- #

_logo_path = _assets_dir / "datasure-icon.svg"
if _logo_path.exists():
    st.logo(str(_logo_path))

# --- SIDEBAR FOOTER --- #
# Rendered before nav_menu.run() so it is never skipped when the active page
# calls st.stop() (which unwinds the whole run). It therefore sits under the
# nav menu and above any sidebar content the active page adds during its run
# (e.g. the demo Help section).

try:
    _app_version = version("DataSure")
except PackageNotFoundError:
    _app_version = "dev"

with st.sidebar:
    st.divider()
    # A widget here would also start a new run and stop a load in progress.
    # During a load an st.empty() takes its place: it replaces the widget
    # left from the previous run, and keeps the footer the same length so
    # the page's own sidebar content (the demo help) stays in its slot.
    if _import_running:
        st.empty()
    else:
        render_reviewer_setting()
    _horizontal_logo = _assets_dir / "datasure-horizontal.svg"
    if _horizontal_logo.exists():
        st.image(str(_horizontal_logo), width="stretch")
    st.caption(
        f"Version {_app_version} | [Documentation](https://data.poverty-action.org/data-quality/datasure/)"
    )
    st.caption(
        "Released under the "
        "[MIT License](https://github.com/PovertyAction/datasure/blob/main/LICENSE) by"
    )
    _ipa_logo_path = _assets_dir / "IPA-primary-color-RGB.png"
    if _ipa_logo_path.exists():
        _ipa_logo_uri = _image_data_uri(str(_ipa_logo_path))
        st.markdown(
            f'<a href="https://www.poverty-action.org" target="_blank" rel="noopener noreferrer">'
            f'<img src="{_ipa_logo_uri}" alt="Innovations for Poverty Action (IPA) logo" style="width:60%;"></a>',
            unsafe_allow_html=True,
        )

    st.caption(
        ":material/bug_report: [Report an issue](https://github.com/PovertyAction/datasure/issues)"
    )

# --- READ-ONLY NOTICE --- #
# Shown above every page of a project that the host opened read-only (see
# cache_utils.READ_ONLY_MARKER), so viewers learn why edits won't stick
# before they hit a write error.

_read_only = read_only_reason(st.session_state.st_project_id)
if _read_only:
    st.warning(_read_only, icon=":material/lock:")

# --- RUN NAVIGATION --- #

nav_menu.run()
