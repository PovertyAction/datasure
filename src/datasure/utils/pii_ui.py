"""The PII review dialog of the Prepare Data page.

Lists each column with what flagged it and what an export will do with it,
and saves the action chosen per column (``processing/pii.py``). Nothing here
changes the project's data: actions apply when data leaves DataSure.
"""

import logging
from collections.abc import Iterable

import polars as pl
import streamlit as st

from datasure.processing import pii
from datasure.utils.config_utils import ConfigurationService

logger = logging.getLogger(__name__)

DEFAULT_CHOICE = "(default)"
COLUMN, FLAGGED_BY, ENTITY, ACTION, EXPORT = (
    "column",
    "flagged by",
    "entity",
    "action",
    "export does",
)
_ACTION_HELP = (
    "What a de-identified export does with the column. **keep**: nothing. "
    "**drop**: removes it. **mask**: replaces every value with a label. "
    "**hash**: a stable pseudonym per value, so counts and joins still work. "
    "**code**: a numbered code per value. **text**: replaces the names, phone "
    "numbers and emails found inside each value and keeps the rest. "
    "**(default)** masks a flagged column and keeps the others."
)


def _model_controls(key: str) -> bool:
    """Show the value-scan model's status; return whether it can be used."""
    if not pii.value_scan_available():
        st.caption(
            "Scans read column names and value patterns (phone numbers, emails, "
            "card numbers). To also find names and places in text, install "
            "DataSure with the `pii` extra: `uv tool install 'datasure[pii]'`."
        )
        return False
    if pii.model_downloaded():
        st.caption(":material/check_circle: Name and place model installed.")
        return True
    st.caption(
        f"The name and place model ({pii.PII_MODEL_SIZE}, downloaded once from "
        "Hugging Face) is not installed. Scans read column names and value "
        "patterns only."
    )
    if st.button(":material/download: Download model", key=f"{key}_download"):
        with st.spinner(f"Downloading {pii.PII_MODEL_ID}..."):
            success, message = pii.download_model()
        if not success:
            st.error(message)
            return False
        st.rerun(scope="fragment")
    return False


def key_columns(project_id: str, alias: str) -> list[str]:
    """Return the key column of every check page on ``alias``, which an
    export always keeps.
    """
    configs = ConfigurationService(project_id).get_all_configurations()
    if not {"survey_data_name", "survey_key"} <= set(configs.columns):
        return []
    keys = configs.filter(pl.col("survey_data_name") == alias)["survey_key"]
    return keys.drop_nulls().unique(maintain_order=True).to_list()


def review_table(
    project_id: str, alias: str, data: pl.DataFrame, protect: Iterable[str] = ()
) -> pl.DataFrame:
    """Return one row per column: what flagged it, the action saved and the
    action an export applies. Holds no values.
    """
    review = pii.load_review(project_id, alias)
    decisions = pii.pii_decisions(project_id, alias, data, protect=protect)
    return pl.DataFrame(
        [
            {
                COLUMN: column,
                FLAGGED_BY: "" if d.basis == pii.NOT_FLAGGED else d.reason,
                ENTITY: d.entity,
                ACTION: review.get(column, pii.Review()).action or DEFAULT_CHOICE,
                EXPORT: d.action,
            }
            for column, d in decisions.items()
        ],
        schema=dict.fromkeys([COLUMN, FLAGGED_BY, ENTITY, ACTION, EXPORT], pl.String),
    ).sort(pl.col(EXPORT) == pii.KEEP, maintain_order=True)


def save_actions(project_id: str, alias: str, actions: dict[str, str]) -> None:
    """Save the action chosen for each column, keeping what flagged it."""
    review = pii.load_review(project_id, alias)
    for column, action in actions.items():
        old = review.get(column, pii.Review())
        chosen = "" if action == DEFAULT_CHOICE else action
        review[column] = pii.Review(
            chosen, old.label, old.source, old.entity, old.hit_rate, old.scanned_at
        )
    pii.save_review(project_id, alias, review)


def _scan(project_id: str, alias: str, data: pl.DataFrame, use_model: bool) -> int:
    model = pii.load_model() if use_model else None
    found = pii.detect(data, model)
    # Only a model scan reads text for names, so only it records a column
    # as read and clean.
    scanned = data.columns if use_model else list(found)
    review = pii.merge_scan(found, pii.load_review(project_id, alias), scanned)
    pii.save_review(project_id, alias, review)
    return len(found)


@st.dialog("PII review", width="large")
def pii_review_dialog(project_id: str, alias: str, data: pl.DataFrame) -> None:
    """Review which columns of ``alias`` hold personal data and what to do."""
    key = f"pii_review_{alias}"
    st.caption(
        "Choose what happens to each column when data leaves DataSure in a "
        "de-identified replication package. Your data in DataSure is not "
        "changed. A flagged column you don't decide on is masked."
    )
    model_ready = _model_controls(key)
    if st.button(":material/search: Scan for PII", key=f"{key}_scan"):
        try:
            with st.spinner("Scanning..."):
                count = _scan(project_id, alias, data, model_ready)
            st.success(f"Scan complete: {count} column(s) flagged.")
        except Exception as e:
            # UI boundary: a failed scan must not close the dialog.
            logger.exception("PII scan failed for %s", alias)
            st.error(f"The scan failed: {e}")

    table = review_table(project_id, alias, data, key_columns(project_id, alias))
    edited = st.data_editor(
        table,
        column_config={
            COLUMN: st.column_config.TextColumn("Column"),
            FLAGGED_BY: st.column_config.TextColumn("Flagged by"),
            ENTITY: st.column_config.TextColumn("Looks like"),
            ACTION: st.column_config.SelectboxColumn(
                "Action",
                options=[DEFAULT_CHOICE, *pii.ACTIONS],
                required=True,
                help=_ACTION_HELP,
            ),
            EXPORT: st.column_config.TextColumn(
                "Export does", help="What a de-identified export does today"
            ),
        },
        disabled=[COLUMN, FLAGGED_BY, ENTITY, EXPORT],
        hide_index=True,
        width="stretch",
        key=f"{key}_editor",
    )
    st.warning(
        "De-identified is not anonymous. Combinations of the remaining "
        "columns, such as age, location and occupation, can still identify "
        "someone. Review the data before sharing it.",
        icon=":material/warning:",
    )
    if st.button("Save", type="primary", key=f"{key}_save"):
        rows = pl.DataFrame(edited).select(COLUMN, ACTION).iter_rows()
        save_actions(project_id, alias, dict(rows))
        st.rerun()
