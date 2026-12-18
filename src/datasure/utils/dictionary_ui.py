"""Import page UI for data dictionaries: the controls, dialog and preview tab.

The same controls (mode, pre-filled template, upload, check report, preview)
appear in the Dictionary dialog from a dataset's row and in the add dialog's
Dictionary step. Everything about a dictionary comes from
:mod:`datasure.processing.data_dictionary`; saving goes through
:func:`datasure.utils.import_log.save_dictionary_settings`.
"""

import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass

import duckdb
import polars as pl
import pyarrow as pa
import streamlit as st

from datasure.connectors.local import read_data_sample, read_stata_labels
from datasure.connectors.scto import download_saved_form_xml
from datasure.processing.data_dictionary import (
    AUTO,
    AUTO_TEMPLATE,
    MODE_LABELS,
    NONE,
    TEMPLATE,
    TEMPLATE_MODES,
    CheckReport,
    DataDictionary,
    Template,
    check_overlay,
    check_template,
    dataset_dictionary,
    dataset_mode,
    dictionary_for,
    dictionary_workbook,
    form_template_dictionary,
    has_auto,
    is_stata_file,
    load_overlay,
    modes_for,
    preview_frames,
    stata_dictionary,
    stored_mode,
    template_workbook,
    upload_dictionary,
)
from datasure.utils.dataset_list import SURVEYCTO_SOURCE
from datasure.utils.duckdb_utils import duckdb_get_table, load_stata_labels
from datasure.utils.import_log import dataset_entry, save_dictionary_settings
from datasure.utils.scto_api import SurveyCTOAPIError

logger = logging.getLogger(__name__)

DIALOG_STATE = "import_dictionary_dialog"

# Errors building a dataset's dictionary that the page reports and survives.
BUILD_ERRORS = (ValueError, KeyError, pa.ArrowException, duckdb.Error)

MODE_HELP = {
    AUTO: "DataSure builds the dictionary from the SurveyCTO form.",
    AUTO_TEMPLATE: (
        "The form's dictionary with your template on top: a filled cell "
        "replaces DataSure's value, a blank cell keeps it."
    ),
    TEMPLATE: "Your template is the dictionary.",
    NONE: "This dataset has no dictionary.",
}
# A .dta file's Auto modes describe its labels, not a form.
STATA_MODE_HELP = {
    AUTO: "DataSure builds the dictionary from the file's variable and value labels.",
    AUTO_TEMPLATE: (
        "The file's labels with your template on top: a filled cell replaces "
        "DataSure's value, a blank cell keeps it."
    ),
}
UPLOAD_HELP = (
    "An Excel workbook with a Variables sheet (variable, label, type, choices, "
    "relevance, pii) and an optional Choices sheet (list_name, value, label). "
    "Start from the pre-filled template."
)


def mode_badge(
    source: str, stored: str | None, filename: str | None = None
) -> tuple[str, str, bool]:
    """Return a dataset's dictionary badge text and color, and whether it has
    a dictionary (any mode but None).
    """
    mode = dataset_mode(source, stored, filename)
    has_one = mode != NONE
    color = "green" if has_one else "gray"
    return f"Dictionary: {MODE_LABELS[mode]}", color, has_one


# --- What the controls check against -----------------------------------------


@dataclass
class DictionaryContext:
    """What a dataset's dictionary controls need, worked out once per opening.

    ``filename`` is a local file's path. ``columns`` maps the data's columns
    to their types and ``auto`` is the form's (or .dta file's) dictionary;
    both are ``None`` before the dataset is loaded (the add dialog).
    ``stored`` is the template saved for the dataset, ``base`` what the
    pre-filled template is filled from, and ``problem`` why the form's
    dictionary couldn't be built. Before the data loads, ``read_base``
    reads ``base`` from the file or the form, once, when the controls first
    show; ``base_problem`` says why that failed.
    """

    source: str
    name: str
    mode: str
    filename: str | None = None
    columns: Mapping | None = None
    data: pl.DataFrame | None = None
    auto: DataDictionary | None = None
    stored: Template | None = None
    base: DataDictionary | None = None
    problem: str | None = None
    read_base: Callable[[], DataDictionary] | None = None
    base_problem: str | None = None


def _file_base(filename: str, sheet_name: str | None) -> DataDictionary:
    """Return a local file's template base: its columns, inferred types and,
    for a .dta file, its labels.
    """
    data = read_data_sample(filename, sheet_name)
    labels = read_stata_labels(filename) if is_stata_file(filename) else None
    return upload_dictionary(data, labels)


def _form_base(project_id: str, values: Mapping) -> DataDictionary:
    """Return a SurveyCTO form's template base, from its compiled XML."""
    xml = download_saved_form_xml(
        project_id,
        values["server"],
        values.get("username") or "",
        values["form_id"],
    )
    return form_template_dictionary(xml)


def _base_reader(
    project_id: str, source: str, values: Mapping
) -> Callable[[], DataDictionary] | None:
    """Return how to read a dataset's template base before its data loads:
    from its local file, or its SurveyCTO form. ``None`` when ``values``
    don't say where the data is.
    """
    if source == SURVEYCTO_SOURCE:
        if not (values.get("server") and values.get("form_id")):
            return None
        return lambda: _form_base(project_id, values)
    filename = values.get("filename")
    if not filename:
        return None
    return lambda: _file_base(filename, values.get("sheet_name"))


def new_dataset_context(
    project_id: str, source: str, values: Mapping
) -> DictionaryContext:
    """Return the context of a dataset being added from its answers so far:
    no data yet, but its file or form fills the template.
    """
    filename = values.get("filename") if source != SURVEYCTO_SOURCE else None
    return DictionaryContext(
        source=source,
        name=values.get("alias") or "dataset",
        mode=modes_for(source, filename)[0],
        filename=filename,
        read_base=_base_reader(project_id, source, values),
    )


def dataset_context(project_id: str, alias: str) -> DictionaryContext:
    """Return a registered dataset's context, read from the project."""
    entry = dataset_entry(project_id, alias) or {}
    source = entry.get("source") or SURVEYCTO_SOURCE
    filename = entry.get("filename") if source != SURVEYCTO_SOURCE else None
    mode = stored_mode(project_id, alias)
    context = DictionaryContext(source=source, name=alias, mode=mode, filename=filename)
    try:
        data = duckdb_get_table(project_id, alias, "raw")
    except duckdb.Error:
        logger.exception("Could not read the imported data of %s", alias)
        data = pl.DataFrame()
    context.stored = load_overlay(project_id, alias)
    if not data.columns:
        context.read_base = _base_reader(project_id, source, entry)
        return context
    context.data, context.columns = data, data.schema
    if is_stata_file(filename):
        context.auto = stata_dictionary(data, load_stata_labels(project_id, alias))
    elif source == SURVEYCTO_SOURCE:
        try:
            context.auto = dataset_dictionary(project_id, alias, data, mode=AUTO)
        except BUILD_ERRORS as e:
            # UI boundary: say why, and still allow a template.
            logger.exception("Could not build the dictionary of %s", alias)
            context.problem = str(e) or type(e).__name__
    context.base = dictionary_for(mode, context.auto, context.stored, data) or (
        upload_dictionary(data, load_stata_labels(project_id, alias))
    )
    return context


# --- The controls ------------------------------------------------------------


def _form_unknown(context: DictionaryContext) -> bool:
    """Whether the dataset's own lists aren't known: a SurveyCTO form or .dta
    file, not loaded.
    """
    return has_auto(context.source, context.filename) and context.columns is None


def _mode_help(context: DictionaryContext, mode: str) -> str:
    if is_stata_file(context.filename):
        return STATA_MODE_HELP.get(mode, MODE_HELP[mode])
    return MODE_HELP[mode]


# Why a file or form couldn't fill the template, which then starts blank.
_BASE_ERRORS = (
    OSError,
    ValueError,
    KeyError,
    SurveyCTOAPIError,
    pl.exceptions.PolarsError,
)


def _template_base(context: DictionaryContext) -> DataDictionary | None:
    """Return what the pre-filled template is filled from, reading the file
    or form once before the data loads.
    """
    if context.base is None and context.read_base is not None:
        reader, context.read_base = context.read_base, None
        try:
            with st.spinner("Reading the dataset's columns and labels..."):
                context.base = reader()
        except _BASE_ERRORS as e:
            # UI boundary: say why, and still offer a blank template.
            logger.exception("Could not fill the template of %s", context.name)
            context.base_problem = str(e) or type(e).__name__
    return context.base


def _stored_report(context: DictionaryContext) -> CheckReport | None:
    if context.stored is None:
        return None
    issues = check_overlay(
        context.stored,
        context.columns,
        context.auto,
        form_unknown=_form_unknown(context),
    )
    return CheckReport(issues, context.stored)


def start_state(context: DictionaryContext) -> dict:
    """Return the controls' starting state: the dataset's mode and template."""
    return {
        "mode": context.mode,
        "template": context.stored,
        "template_name": "saved template" if context.stored else None,
        "report": _stored_report(context),
        "upload_id": None,
    }


def _take_upload(
    context: DictionaryContext, state: dict, uploaded, mode: str, cleared: bool
) -> None:
    """Check a newly uploaded template once, or go back to the stored one.

    ``cleared`` says the uploader was emptied by the user. An uploader that
    is empty because it was just drawn again (after Back, or another mode)
    keeps the upload.
    """
    if uploaded is None:
        if cleared and state["upload_id"] is not None:
            state.update(start_state(context) | {"mode": mode})
        return
    if uploaded.file_id == state["upload_id"]:
        return
    auto = context.auto if mode == AUTO_TEMPLATE else None
    # Before its first load, a SurveyCTO form's own lists aren't known.
    form_unknown = mode == AUTO_TEMPLATE and _form_unknown(context)
    report = check_template(
        uploaded.getvalue(), context.columns, auto, form_unknown=form_unknown
    )
    state.update(
        upload_id=uploaded.file_id,
        template=report.template,
        template_name=uploaded.name,
        report=report,
    )


def _render_report(report: CheckReport | None) -> None:
    """Show every issue at once, each with its sheet and row."""
    if report is None:
        return
    for issue in report.errors:
        st.error(f"**{issue.location}**: {issue.message}", icon=":material/error:")
    for issue in report.warnings:
        st.warning(f"**{issue.location}**: {issue.message}", icon=":material/warning:")
    if not report.issues:
        st.success("The template has no problems.", icon=":material/check_circle:")


def render_preview(dictionary: DataDictionary | None, empty: str) -> None:
    """Show a dictionary's variables and choices, template values marked."""
    if dictionary is None:
        st.caption(empty)
        return
    variables, choices = preview_frames(dictionary)
    st.dataframe(variables, hide_index=True, width="stretch")
    if variables["from_template"].str.len_chars().sum():
        st.caption("**from_template** lists the values that come from the template.")
    if not choices.is_empty():
        with st.expander(f"Choices · {choices['list_name'].n_unique()} lists"):
            st.dataframe(choices, hide_index=True, width="stretch")


def _template_help(context: DictionaryContext, base: DataDictionary | None) -> str:
    if base is None:
        return "A blank template: DataSure couldn't read the dataset's columns."
    if context.columns is not None:
        return "The dataset's current dictionary as a template to edit and upload."
    if context.source == SURVEYCTO_SOURCE:
        return (
            "The form's questions, labels and choices as a template to edit and "
            "upload. A row for a question applies to all its columns."
        )
    return "The file's columns and any labels as a template to edit and upload."


def _preview_note(context: DictionaryContext, mode: str) -> str:
    if mode == NONE:
        return MODE_HELP[NONE]
    if mode == TEMPLATE:
        return "Upload a template to see the dictionary."
    if context.columns is None:
        return "The dictionary appears once the dataset is loaded."
    return (
        "This dataset has no stored SurveyCTO form definition: refresh it to build one."
    )


def render_controls(
    context: DictionaryContext, state: dict, key: Callable[[str], str]
) -> bool:
    """Render the dictionary controls; return whether the choice can be saved.

    ``state`` (from :func:`start_state`) keeps the mode and template across
    reruns; ``key`` makes widget keys. Saving is blocked while the template
    has errors, and in a template mode without a template.
    """
    modes = modes_for(context.source, context.filename)
    mode = st.segmented_control(
        "Dictionary",
        options=modes,
        format_func=MODE_LABELS.__getitem__,
        default=state["mode"] if state["mode"] in modes else modes[0],
        required=True,
        key=key("dict_mode"),
    )
    state["mode"] = mode
    st.caption(_mode_help(context, mode))
    if context.problem:
        st.warning(
            f"DataSure couldn't build the form's dictionary: {context.problem}",
            icon=":material/warning:",
        )
    base = _template_base(context)
    st.download_button(
        "Download pre-filled template",
        data=lambda: template_workbook(base),
        file_name=f"{context.name}_dictionary_template.xlsx",
        mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        icon=":material/download:",
        key=key("dict_download"),
        help=_template_help(context, base),
    )
    if context.base_problem:
        st.caption(
            ":material/warning: The template starts blank: DataSure couldn't "
            f"read the dataset's columns ({context.base_problem})."
        )
    template = None
    if mode in TEMPLATE_MODES:
        # Streamlit drops an uploader's state when a run doesn't draw it, so
        # one missing from session state is new, not cleared by the user.
        drawn_before = key("dict_upload") in st.session_state
        uploaded = st.file_uploader(
            "Template", type="xlsx", key=key("dict_upload"), help=UPLOAD_HELP
        )
        _take_upload(context, state, uploaded, mode, cleared=drawn_before)
        template = state["template"]
        if uploaded is None and template is not None:
            st.caption(f":material/description: Using the {state['template_name']}.")
        _render_report(state["report"])
    report = state["report"] if mode in TEMPLATE_MODES else None
    st.markdown("**Preview**")
    render_preview(
        dictionary_for(mode, context.auto, template, context.data),
        _preview_note(context, mode),
    )
    blocked = report is not None and bool(report.errors)
    return not blocked and (mode not in TEMPLATE_MODES or template is not None)


# --- The Dictionary dialog ---------------------------------------------------


def _key(name: str) -> str:
    return f"import_dict_{st.session_state[DIALOG_STATE]['nonce']}_{name}"


@st.dialog("Dictionary", width="large")
def _dictionary_dialog(project_id: str) -> None:
    state = st.session_state[DIALOG_STATE]
    context = state["context"]
    st.markdown(f"**{context.name}**")
    ready = render_controls(context, state["controls"], _key)
    if not st.button(
        "Save",
        type="primary",
        key=_key("save"),
        disabled=not ready,
        icon=":material/save:",
    ):
        return
    controls = state["controls"]
    template = controls["template"] if controls["mode"] in TEMPLATE_MODES else None
    try:
        save_dictionary_settings(project_id, context.name, controls["mode"], template)
    except (ValueError, duckdb.Error) as e:
        logger.exception("Could not save the dictionary of %s", context.name)
        st.error(f"Could not save the dictionary: {e}")
        return
    del st.session_state[DIALOG_STATE]
    if state["on_saved"]:
        state["on_saved"](context.name)
    st.rerun()


def open_dictionary_dialog(
    project_id: str, alias: str, on_saved: Callable[[str], None] | None = None
) -> None:
    """Open a dataset's Dictionary dialog."""
    previous = st.session_state.get(DIALOG_STATE, {}).get("nonce", 0)
    context = dataset_context(project_id, alias)
    st.session_state[DIALOG_STATE] = {
        "nonce": previous + 1,
        "context": context,
        "controls": start_state(context),
        "on_saved": on_saved,
    }
    _dictionary_dialog(project_id)


def show_open_dictionary_dialog(project_id: str) -> None:
    """Show the Dictionary dialog again if open; AppTest reruns need this."""
    if DIALOG_STATE in st.session_state:
        _dictionary_dialog(project_id)


# --- The preview's Dictionary tab --------------------------------------------


def render_dictionary_tab(project_id: str, alias: str) -> None:
    """Show a dataset's dictionary, template values marked, with its workbook."""
    try:
        dictionary = dataset_dictionary(project_id, alias)
    except BUILD_ERRORS as e:
        # UI boundary: the rest of the preview still works.
        logger.exception("Could not build the dictionary of %s", alias)
        st.error(f"DataSure couldn't build this dataset's dictionary: {e}")
        return
    if dictionary is None:
        mode = stored_mode(project_id, alias)
        st.info(
            "No dictionary: this form has no stored SurveyCTO form definition. "
            "Turn on Refresh and click **Load data** to build one."
            if mode in (AUTO, AUTO_TEMPLATE)
            else "No dictionary yet. Add one from the dataset's menu: "
            ":material/more_vert: → **Dictionary**.",
            icon=":material/menu_book:",
        )
        return
    st.caption(f"Dictionary: **{MODE_LABELS[dictionary.mode]}**")
    for issue in dictionary.issues:
        st.warning(f"**{issue.location}** of the template: {issue.message}")
    render_preview(dictionary, "")
    st.download_button(
        "Download dictionary (.xlsx)",
        data=lambda: dictionary_workbook(dictionary),
        file_name=f"{alias}_dictionary.xlsx",
        mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        icon=":material/download:",
        key=f"import_dictionary_download_{alias}",
    )
