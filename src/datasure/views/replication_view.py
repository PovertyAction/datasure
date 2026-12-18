"""Replication Package Export view.

Exports a self-contained Stata replication package (raw CSV, do-files,
audit logs, README) as a zip file for download to the local drive.
"""

import io
import logging

import polars as pl
import streamlit as st

from datasure.processing.column_names import stata_name_edit_errors, stata_name_map
from datasure.processing.data_dictionary import NONE, dataset_mode
from datasure.processing.disclosure import DisclosureRiskError
from datasure.processing.pii import (
    StudyIdError,
    import_study_ids,
    study_id_crosswalk,
)
from datasure.replication.package_builder import build_replication_package
from datasure.replication.stata_names import (
    PACKAGE_VARIABLES,
    load_stata_name_edits,
    package_column_names,
    save_stata_name_edits,
    updated_stata_name_edits,
)
from datasure.utils.cache_utils import get_cache_path
from datasure.utils.config_utils import ConfigurationService
from datasure.utils.dataset_list import SURVEYCTO_SOURCE
from datasure.utils.duckdb_utils import duckdb_get_columns, duckdb_get_table
from datasure.utils.names import name_id
from datasure.utils.navigations_utils import (
    add_demo_navigation,
    demo_sidebar_help,
    show_demo_completion_message,
)
from datasure.utils.pii_ui import render_readiness
from datasure.utils.project_registry import read_registry
from datasure.utils.scto_api import (
    SurveyCTOAPIClient,
    SurveyCTOAPIConfig,
    SurveyCTOAPIError,
)
from datasure.utils.secure_credentials import retrieve_scto_credentials
from datasure.utils.ui_utils import (
    page_header,
    queue_notice,
    section_header,
    show_queued_notices,
)

_PROJECTS_FILE = "projects.json"

logger = logging.getLogger(__name__)


# ── Data access ───────────────────────────────────────────────────────────────


@st.cache_data(ttl=60)
def _get_project_name(project_id: str) -> str:
    """Return the human-readable project name, falling back to project_id."""
    projects = read_registry(get_cache_path(_PROJECTS_FILE))
    return projects.get(project_id, {}).get("name", project_id)


def _get_import_log_row(project_id: str, alias: str) -> dict | None:
    """Return the import_log row for *alias*, or None if not found."""
    try:
        import_log = duckdb_get_table(project_id, "import_log", "logs")
        row_df = import_log.filter(pl.col("alias") == alias)
        if row_df.is_empty():
            return None
        return row_df.row(0, named=True)
    except Exception:
        return None


def _get_package_column_names(project_id: str, alias: str) -> list[str]:
    """Return every column name the package for *alias* uses.

    Not cached: the build reads the names fresh, so the names table and its
    checks must too, or a recent Prep step or re-import would be missing.
    """
    raw_columns = duckdb_get_columns(project_id, alias, "raw")
    prep_log = duckdb_get_table(project_id, f"prep_log_{alias}", "logs")
    return package_column_names(raw_columns, prep_log)


# ── Configuration helpers (pure) ──────────────────────────────────────────────


def _resolve_page_config(
    configs: pl.DataFrame, page_name: str
) -> tuple[str, str] | None:
    """Return ``(alias, key_col)`` for *page_name*, or None if not found.

    Parameters
    ----------
    configs:
        DataFrame returned by ``ConfigurationService.get_all_configurations()``.
    page_name:
        The selected page / check-configuration name.
    """
    page_configs = configs.filter(pl.col("page_name") == page_name)
    if page_configs.is_empty():
        return None
    alias = page_configs[0, "survey_data_name"] or ""
    key_col = page_configs[0, "survey_key"] or ""
    return alias, key_col


def _zip_filename(project_name: str, page_name: str, include_pii: bool = True) -> str:
    """Return the download filename for the replication package zip.

    Example: ``replication_ors_zinc_community_hfc_deidentified.zip``
    """
    safe_p = project_name.lower().replace(" ", "_")
    suffix = "" if include_pii else "_deidentified"
    return f"replication_{safe_p}_{name_id(page_name)}{suffix}.zip"


def _has_dictionary_mode(import_row: dict | None) -> bool:
    """Whether the dataset's dictionary mode asks for a data dictionary.

    Read from the import log so the preview does not build the dictionary on
    every rerun; an auto mode whose form cannot be read still ships
    codebook.csv, which the preview says.
    """
    if import_row is None:
        return False
    mode = dataset_mode(
        import_row.get("source") or SURVEYCTO_SOURCE,
        import_row.get("dictionary"),
        import_row.get("filename"),
    )
    return mode != NONE


def _package_tree(
    safe_project: str,
    safe_page: str,
    is_scto: bool,
    include_data_dict: bool = False,
    has_dictionary: bool = False,
    include_pii: bool = False,
) -> str:
    """Return the zip contents as a plain-text directory tree."""
    last_log = "├" if include_pii else "└"
    decisions_line = "\n        └── pii_decisions.csv" if include_pii else ""
    codebook_line = (
        f"│   │   ├── {safe_page}_dictionary.xlsx"
        "  (codebook.csv if it cannot be built)\n"
        if has_dictionary
        else "│   │   ├── codebook.csv\n"
    )
    surveys_line = (
        f"│   ├── 1_surveys/{safe_page}_questionnaire.xlsx\n"
        if is_scto
        else "│   ├── 1_surveys/\n"
    )
    data_dict_line = "│   │   ├── data-dict.yaml\n" if include_data_dict else ""
    return (
        f"replication_{safe_project}_{safe_page}/\n"
        f"├── README.md\n"
        f"├── 1_docs/\n"
        f"{surveys_line}"
        f"│   ├── 2_codebooks/\n"
        f"{codebook_line}"
        f"{data_dict_line}"
        f"│   │   └── codebook.xlsx      (generated when scripts are run)\n"
        f"│   └── 3_notes/\n"
        f"├── 2_scripts/\n"
        f"│   ├── 0_main.do / 0_main.py\n"
        f"│   ├── 1_install_packages.do\n"
        f"│   ├── 2_import_data.do       (Stata only)\n"
        f"│   ├── 3_prepare_data.do / .py\n"
        f"│   └── 4_corrections.do / .py\n"
        f"├── 3_data/\n"
        f"│   ├── 1_raw/{safe_page}_raw.csv, {safe_page}_raw.parquet\n"
        f"│   ├── 2_intermediate/{safe_page}_prepped.parquet\n"
        f"│   │                  (+ .dta when scripts are run)\n"
        f"│   └── 3_final/{safe_page}_corrected.parquet\n"
        f"│                      (+ .dta when scripts are run)\n"
        f"└── 4_output/\n"
        f"    ├── 1_tables/\n"
        f"    ├── 2_figures/\n"
        f"    └── 3_logs/\n"
        f"        ├── <date>/\n"
        f"        │   ├── 0_main.log\n"
        f"        │   └── ...per-script logs\n"
        f"        ├── correction_log.csv\n"
        f"        {last_log}── prep_log.csv"
        f"{decisions_line}"
    )


# ── SurveyCTO integration ─────────────────────────────────────────────────────


def _fetch_scto_assets(
    project_id: str, alias: str
) -> tuple[bytes | None, dict | None, str, str]:
    """Fetch the SurveyCTO questionnaire XLS and form definition for *alias*.

    Returns
    -------
    tuple[bytes | None, dict | None, str, str]
        ``(xlsx_bytes, form_def, form_id, error_msg)``.
        *error_msg* is an empty string on success or for non-SurveyCTO datasets.
        Both *xlsx_bytes* and *form_def* are ``None`` when the download failed.
    """
    row = _get_import_log_row(project_id, alias)
    if row is None or row.get("source") != "SurveyCTO":
        return None, None, "", ""

    server = row.get("server", "")
    username = row.get("username", "")
    form_id = row.get("form_id", "") or ""

    if not (server and form_id):
        return None, None, form_id, "Server or form ID missing from import log."

    cred = retrieve_scto_credentials(project_id, server)
    if not cred.get("success"):
        return (
            None,
            None,
            form_id,
            (
                f"Could not retrieve stored credentials for server **{server}**: "
                f"{cred.get('error', 'unknown error')}. "
                "Try re-importing the dataset to refresh your credentials."
            ),
        )

    password = cred.get("credentials", {}).get("password", "")
    if not password:
        return (
            None,
            None,
            form_id,
            (f"Password not found in keyring for server **{server}**."),
        )

    try:
        api_config = SurveyCTOAPIConfig(
            server_name=server,
            username=username or cred["credentials"].get("username", ""),
            password=password,
        )
        xlsx_bytes, form_def = SurveyCTOAPIClient(api_config).download_form_xlsx(
            form_id
        )
        return xlsx_bytes, form_def, form_id, ""  # noqa: TRY300
    except SurveyCTOAPIError as exc:
        return (
            None,
            None,
            form_id,
            (
                f"Could not download the questionnaire from SurveyCTO: {exc}  \n"
                "The package will be built without the questionnaire file."
            ),
        )
    except Exception as exc:
        return (
            None,
            None,
            form_id,
            (
                f"Unexpected error fetching questionnaire: {exc}  \n"
                "The package will be built without the questionnaire file."
            ),
        )


# ── UI helpers ────────────────────────────────────────────────────────────────


def _questionnaire_status(form_def: dict | None) -> str:
    """Return the build step's line for a fetched questionnaire."""
    if form_def and form_def.get("rebuilt_from_xml"):
        return (
            "Questionnaire rebuilt from the compiled form, as SurveyCTO has not "
            "optimized the form's design. It lists every field, but only the "
            "default language, and each select gets a choice list named after it"
        )
    return "Questionnaire downloaded"


def _on_progress(msg: str) -> None:
    st.write(f":material/check_circle: {msg}")


def _render_config_details(page_configs: pl.DataFrame) -> None:
    """Show an expanded table of configuration fields for the selected page."""
    with st.expander("Selected page details", expanded=True):
        st.write("**Configurations for this page:**")
        st.dataframe(
            page_configs.select(
                "survey_data_name",
                "backcheck_data_name",
                "survey_key",
                "survey_id",
                "survey_date",
                "enumerator",
            ),
            hide_index=True,
            width="stretch",
            column_config={
                "survey_data_name": "Dataset name",
                "backcheck_data_name": "Backcheck dataset name",
                "survey_key": "Key column",
                "survey_id": "Survey ID",
                "survey_date": "Survey date column",
                "enumerator": "Enumerator column",
            },
        )


def _render_stata_names(project_id: str, alias: str) -> bool:
    """List the column names that change in Stata and let people edit them.

    Valid edits are saved with the project at once; the build uses them.
    Shows nothing when every name works in Stata.

    Returns
    -------
    bool
        True when an edited name can't be used, so the build must wait.
    """
    # UI boundary: the build must not go ahead with names nobody has seen.
    try:
        names = _get_package_column_names(project_id, alias)
    except Exception:
        logger.exception("Could not list the column names of %s", alias)
        st.error(
            "Could not read this dataset's column names to check them against "
            "Stata's rules. Try reloading the page.",
            icon=":material/error:",
        )
        return True
    proposals = stata_name_map(names, reserved=PACKAGE_VARIABLES)
    if not proposals:
        return False
    saved = load_stata_name_edits(project_id, alias)
    shown = stata_name_map(names, saved, PACKAGE_VARIABLES)

    section_header("Stata variable names", icon=":material/edit_note:")
    st.caption(
        "Stata can't use these column names, so the package renames them "
        "right after import and uses the new names in every script and the "
        "codebook. Each variable keeps its DataSure name as its label. Edit a "
        "Stata name to choose your own; it is saved with the project."
    )
    edited = st.data_editor(
        pl.DataFrame(
            {"datasure_name": list(shown), "stata_name": list(shown.values())}
        ).to_pandas(),
        key=f"_replication_stata_names_{alias}",
        disabled=["datasure_name"],
        hide_index=True,
        width="stretch",
        num_rows="fixed",
        column_config={
            "datasure_name": "DataSure name",
            "stata_name": st.column_config.TextColumn("Stata name", required=True),
        },
    )
    # A saved name can stop working, for example when a re-import adds a
    # column with that name; say so before it is replaced.
    for name, error in stata_name_edit_errors(names, saved, PACKAGE_VARIABLES).items():
        st.warning(
            f"The saved Stata name for **{name}** can't be used any more: "
            f"{error} The proposed name is used instead.",
            icon=":material/warning:",
        )

    typed = dict(zip(edited["datasure_name"], edited["stata_name"], strict=True))
    edits = updated_stata_name_edits(typed, shown, names, saved, PACKAGE_VARIABLES)
    errors = stata_name_edit_errors(names, edits, PACKAGE_VARIABLES)
    for name, error in errors.items():
        st.error(f"**{name}**: {error}", icon=":material/error:")
    # Saved names stay as they are until every edit can be used.
    if not errors and edits != saved:
        save_stata_name_edits(project_id, alias, edits)
        # A package built before the edit used the old names.
        st.session_state.pop("_replication_zip", None)
    return bool(errors)


def _render_package_preview(
    safe_project: str,
    safe_page: str,
    is_scto: bool,
    include_data_dict: bool = False,
    has_dictionary: bool = False,
    include_pii: bool = False,
) -> None:
    """Render the collapsible zip-contents preview."""
    with st.expander("What's inside the zip?", expanded=False):
        st.code(
            _package_tree(
                safe_project,
                safe_page,
                is_scto,
                include_data_dict=include_data_dict,
                has_dictionary=has_dictionary,
                include_pii=include_pii,
            ),
            language="text",
        )


_CROSSWALK_SCOPE = "replication_crosswalk"
_RESTORES = "_replication_crosswalk_restores"
_BUILT_KEYS = ("_replication_zip", "_replication_filename", "_replication_warnings")


def _render_crosswalk(project_id: str, safe_project: str) -> None:
    """Offer the link between the original identifiers and the study IDs,
    to back up and to restore. Shown before a build: a restore must come
    before the build draws new study IDs.
    """
    crosswalk = study_id_crosswalk(project_id)
    state = st.session_state
    # A new key after each restore empties the uploader, so the file just
    # restored is not left on offer.
    upload_key = f"_replication_crosswalk_upload_{state.get(_RESTORES, 0)}"
    # Outside the expander, which closes once the uploader is emptied.
    show_queued_notices(_CROSSWALK_SCOPE)
    with st.expander(
        "Study ID crosswalk: back up or restore",
        # Stay open while in use: a rerun would otherwise close it.
        expanded=bool(state.get("_replication_crosswalk_confirmed"))
        or state.get(upload_key) is not None,
    ):
        st.markdown(
            "Identifier columns in a de-identified package hold random study "
            "IDs. The crosswalk links them to the original identifiers, for "
            "every dataset of the project.\n"
            "- It re-identifies the package and is never in the zip.\n"
            "- **Back it up** once you share a package. Keep it encrypted "
            "with the project's PII, never with the de-identified data.\n"
            "- **Restore it before the first build** in a project set up "
            "again. Otherwise the same records get new study IDs and stop "
            "linking to packages already shared."
        )
        if crosswalk.is_empty():
            st.caption(
                "This project has no study IDs yet. The first de-identified "
                "build draws them."
            )
        elif st.checkbox(
            "I will store the crosswalk encrypted, apart from the de-identified data.",
            key="_replication_crosswalk_confirmed",
        ):
            st.download_button(
                label=f"Download study ID crosswalk ({crosswalk.height:,} IDs, .csv)",
                data=crosswalk.write_csv().encode("utf-8"),
                file_name=f"study_id_crosswalk_{safe_project}.csv",
                mime="text/csv",
                icon=":material/key:",
            )
        uploaded = st.file_uploader(
            "Restore a saved crosswalk",
            type=["csv"],
            key=upload_key,
            help=(
                "Adds a crosswalk downloaded earlier, so records keep the "
                "study IDs already shared. Refused if it disagrees with the "
                "project's."
            ),
        )
        if uploaded is not None and st.button(
            "Restore crosswalk", key="_replication_crosswalk_restore"
        ):
            try:
                saved = pl.read_csv(
                    io.BytesIO(uploaded.getvalue()), infer_schema_length=0
                )
                count = import_study_ids(project_id, saved)
            except (StudyIdError, pl.exceptions.PolarsError, TypeError) as error:
                st.error(
                    f"Not restored: {error} Nothing was changed. A crosswalk "
                    "can only be restored into a project whose study IDs "
                    "agree with it."
                )
            else:
                # A package built before the restore may hold other study
                # IDs, and the download above was drawn before it.
                for stale in _BUILT_KEYS:
                    st.session_state.pop(stale, None)
                state[_RESTORES] = state.get(_RESTORES, 0) + 1
                queue_notice(
                    _CROSSWALK_SCOPE,
                    "success",
                    f"Crosswalk restored: {count:,} study IDs added. Build "
                    "the package again.",
                )
                st.rerun()


# ── Page ──────────────────────────────────────────────────────────────────────

project_id: str = st.session_state.get("st_project_id", "")
if not project_id:
    st.info("Select a project from the Start Here page before exporting.")
    st.stop()

config_service = ConfigurationService(project_id)
configs: pl.DataFrame = config_service.get_all_configurations()
if configs.is_empty():
    st.info(
        "No check configurations found. "
        "Set up your checks in **Configure Checks** before exporting."
    )
    st.stop()

# ── Header ────────────────────────────────────────────────────────────────────

demo_sidebar_help()
add_demo_navigation("replication_view.py", step=7)

page_header(
    "Export Replication Package",
    "Bundle a self-contained Stata replication package so anyone can reproduce "
    "your corrected dataset from the raw source data.",
)

include_pii = bool(
    st.checkbox(
        "Include personal data (PII)",
        value=False,
        key="_replication_include_pii",
        help=(
            "Off: columns flagged as PII are masked, or handled the way you "
            "chose in Prepare Data > PII review, in every file of the package."
        ),
    )
)
if include_pii:
    st.error(
        "**This package contains personally identifiable information (PII).** "
        "The zip file includes raw survey data with respondent PII. "
        "You must download it only to an **encrypted, access-controlled storage location** "
        "in compliance with IPA data security and confidentiality policies. "
        "Do not store this package on unencrypted drives, shared folders, or cloud services "
        "that are not approved for confidential data.",
        icon=":material/lock:",
    )
else:
    st.info(
        "**This package is de-identified.** Columns flagged as PII are masked "
        "unless you chose another action in **Prepare Data > PII review**. "
        "De-identified is not anonymous: combinations of the remaining "
        "columns can still identify someone, so review the data before "
        "sharing it.",
        icon=":material/shield_person:",
    )
st.divider()

# ── Page selector ─────────────────────────────────────────────────────────────

section_header("Configure export")

page_name_col, _ = st.columns(2)
with page_name_col:
    selected_page: str | None = st.selectbox(
        "Page Name",
        # Keep the order stable: if the options reorder between reruns,
        # Streamlit treats the selectbox as new and the choice resets.
        options=[None] + configs["page_name"].unique(maintain_order=True).to_list(),
        index=0,
        key="_replication_selected_page",
        help=(
            "Select the check configuration to export. "
            "The associated dataset will be included as raw data in the package."
        ),
    )
    exclude_reviewer_names = bool(
        st.checkbox(
            "Exclude reviewer names",
            value=False,
            key="_replication_exclude_reviewer_names",
        )
    )
    st.caption(
        "`correction_log.csv` records who made each correction: the Reviewer "
        "name, or the computer login if no name was set. Check this to leave "
        "that column blank in the package. A de-identified package always "
        "leaves it blank. The project's own log is not changed."
    )
    include_data_dict = bool(
        st.checkbox(
            "Include data-dict.yaml",
            value=False,
            key="_replication_include_data_dict",
        )
    )
    st.caption(
        "Adds a machine-readable data dictionary (data-dict.yaml) for the "
        "Python route, built from this dataset's dictionary. It has labels, "
        "choice lists and PII flags only when the dataset has a dictionary "
        "(Import page); otherwise it lists each column's type."
    )

alias: str = ""
key_col: str = ""

# Clear any previously built zip when the page or export options change.
build_settings = (
    selected_page,
    exclude_reviewer_names,
    include_data_dict,
    include_pii,
)
if st.session_state.get("_replication_build_settings") != build_settings:
    st.session_state.pop("_replication_zip", None)
    st.session_state.pop("_replication_filename", None)
    st.session_state.pop("_replication_warnings", None)
    st.session_state["_replication_build_settings"] = build_settings

if selected_page:
    resolved = _resolve_page_config(configs, selected_page)
    if not resolved:
        st.warning(
            "No configurations found for the selected page. "
            "The package will be built without a key column."
        )
    else:
        alias, key_col = resolved
        _render_config_details(configs.filter(pl.col("page_name") == selected_page))
else:
    st.info("Select a page to see its details here.")

stata_name_errors = False
if selected_page and alias:
    stata_name_errors = _render_stata_names(project_id, alias)

project_name = _get_project_name(project_id)
safe_project = project_name.lower().replace(" ", "_")

if selected_page and alias and not include_pii:
    section_header("De-identification")
    st.caption(
        f"What this package does with `{alias}`. Change it in **Prepare Data "
        "> PII review**."
    )
    try:
        render_readiness(project_id, alias, duckdb_get_table(project_id, alias, "prep"))
    except Exception:
        # UI boundary: the status is a summary; the build runs its own checks.
        logger.exception("PII review status failed for %s", alias)
        st.caption("The status could not be read. The build still applies it.")
    _render_crosswalk(project_id, safe_project)

# ── Build ─────────────────────────────────────────────────────────────────────

st.divider()

if st.button(
    "Build Replication Package",
    type="primary",
    disabled=not selected_page or not alias or stata_name_errors,
    help="Fix the Stata names above first." if stata_name_errors else None,
):
    build_warnings: list[str] = []
    with st.status("Building replication package…", expanded=True) as build_status:
        st.write("Fetching SurveyCTO questionnaire…")
        scto_xlsx, scto_form_def, scto_form_id, scto_error = _fetch_scto_assets(
            project_id, alias
        )
        if scto_error:
            st.warning(f"Questionnaire not included: {scto_error}")
        elif scto_xlsx:
            st.write(f":material/check_circle: {_questionnaire_status(scto_form_def)}")

        try:
            zip_bytes = build_replication_package(
                project_id=project_id,
                project_name=project_name,
                survey_name=selected_page,
                alias=alias,
                key_col=key_col,
                scto_form_xlsx=scto_xlsx,
                form_def=scto_form_def,
                form_id=scto_form_id,
                on_progress=_on_progress,
                exclude_reviewer_names=exclude_reviewer_names,
                on_warning=build_warnings.append,
                stata_name_edits=load_stata_name_edits(project_id, alias),
                include_data_dict=include_data_dict,
                include_pii=include_pii,
            )
        except (DisclosureRiskError, StudyIdError) as risk:
            zip_bytes = None
            # A package built before the refusal must not stay on offer.
            for stale in _BUILT_KEYS:
                st.session_state.pop(stale, None)
            build_status.update(label="Not built", state="error", expanded=True)
            st.error(str(risk), icon=":material/shield_person:")
        else:
            build_status.update(
                label="Package ready!", state="complete", expanded=False
            )

    if zip_bytes is not None:
        st.session_state["_replication_warnings"] = build_warnings
        st.session_state["_replication_zip"] = zip_bytes
        st.session_state["_replication_filename"] = _zip_filename(
            project_name, selected_page, include_pii
        )

# ── Download ──────────────────────────────────────────────────────────────────

if "_replication_zip" in st.session_state:
    for warning in st.session_state.get("_replication_warnings", []):
        st.warning(warning, icon=":material/warning:")
    if include_pii:
        st.success("Package ready — confirm the PII notice above, then download.")
        pii_confirmed = st.checkbox(
            "I confirm I am downloading this package to an encrypted, "
            "access-controlled storage location.",
            key="_replication_pii_confirmed",
        )
    else:
        st.success(
            "De-identified package ready. Before you share it, back up the "
            "study ID crosswalk under **De-identification** above."
        )
        pii_confirmed = True
    st.download_button(
        label="Download replication package (.zip)",
        data=st.session_state["_replication_zip"],
        file_name=st.session_state["_replication_filename"],
        mime="application/zip",
        icon=":material/download:",
        type="primary",
        disabled=not pii_confirmed,
    )

    if pii_confirmed:
        # Replication is the demo's last step, so the demo ends here.
        show_demo_completion_message()

# ── Preview ───────────────────────────────────────────────────────────────────

if selected_page and alias:
    import_row = _get_import_log_row(project_id, alias)
    is_scto = import_row is not None and import_row.get("source") == "SurveyCTO"
    _render_package_preview(
        safe_project,
        name_id(selected_page),
        is_scto,
        include_data_dict,
        has_dictionary=_has_dictionary_mode(import_row),
        include_pii=include_pii,
    )
