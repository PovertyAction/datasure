"""The PII review dialog of the Prepare Data page.

Lists each column with what flagged it and what an export will do with it,
and saves the action chosen per column (``processing/pii.py``). Nothing here
changes the project's data: actions apply when data leaves DataSure.
"""

import json
import logging
from collections.abc import Iterable
from dataclasses import asdict, replace
from datetime import datetime

import polars as pl
import streamlit as st

from datasure.processing import disclosure, pii, spatial
from datasure.utils.reviewer import get_reviewer_name

logger = logging.getLogger(__name__)

DEFAULT_CHOICE = "(default)"
COLUMN, FLAGGED_BY, ENTITY, ACTION, EXPORT = (
    "column",
    "flagged by",
    "entity",
    "action",
    "export does",
)
RULE, VALUE = "rule", "value"
GROUP = "id group"
_ACTION_HELP = (
    "What a de-identified export does with the column. **keep**: nothing. "
    "**drop**: removes it. **mask**: replaces every value with a label. "
    "**hash**: a stable pseudonym per value, so counts and joins still work. "
    "**code**: a numbered code per value. **study id**: a new random ID per "
    "value, the same in every dataset of the project. **text**: replaces the names, phone "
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
    """Return the key and ID column of every check page on ``alias``, which
    an export keeps and gives new study IDs.
    """
    return pii.id_columns(project_id, alias)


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
                GROUP: d.label if d.action == pii.STUDY_ID else "",
                EXPORT: d.action,
            }
            for column, d in decisions.items()
        ],
        schema=dict.fromkeys(
            [COLUMN, FLAGGED_BY, ENTITY, ACTION, GROUP, EXPORT], pl.String
        ),
    ).sort(pl.col(EXPORT) == pii.KEEP, maintain_order=True)


def save_actions(
    project_id: str,
    alias: str,
    actions: dict[str, str],
    groups: dict[str, str] | None = None,
) -> None:
    """Save the action chosen for each column, keeping what flagged it.

    ``groups`` gives the ID group typed for a column. It is saved with the
    ``study id`` action only when it is not the column's own default, so
    an identifier of a check page, whose action is not a choice, keeps a
    group typed for it.
    """
    review = pii.load_review(project_id, alias)
    for column, action in actions.items():
        old = review.get(column, pii.Review())
        chosen = "" if action == DEFAULT_CHOICE else action
        label = old.label
        group = (groups or {}).get(column, "").strip()
        if group and group != pii.id_group(column):
            chosen, label = pii.STUDY_ID, group
        elif chosen == pii.STUDY_ID:
            label = ""
        review[column] = pii.Review(
            chosen, label, old.source, old.entity, old.hit_rate, old.scanned_at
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


def _direct_tab(project_id: str, alias: str, data: pl.DataFrame) -> None:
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
            GROUP: st.column_config.TextColumn(
                "ID group",
                help=(
                    "For **study id**: identifier columns in the same group "
                    "share study IDs, in every dataset of the project, so "
                    "datasets still link. By default a column's group is its "
                    "name. Type another column's group here when the same "
                    "identifier has a different name in this dataset."
                ),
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
        saved = pl.DataFrame(edited)
        save_actions(
            project_id,
            alias,
            dict(saved.select(COLUMN, ACTION).iter_rows()),
            dict(saved.select(COLUMN, GROUP).fill_null("").iter_rows()),
        )
        st.rerun()


def rules_from_rows(rows: Iterable[dict]) -> tuple[dict[str, dict], list[str]]:
    """Return the rules of the editor's rows, and what is wrong with them."""
    rules, errors = {}, []
    for row in rows:
        kind, value = row.get(RULE) or "", row.get(VALUE)
        if not kind:
            continue
        if kind in disclosure.NUMBER_RULES and not (value and value > 0):
            errors.append(f"`{row[COLUMN]}`: {kind} needs a value above 0.")
        else:
            rules[row[COLUMN]] = {"kind": kind} | (
                {"value": value} if kind in disclosure.NUMBER_RULES else {}
            )
    return rules, errors


def _rules_editor(qis: list[str], saved: dict[str, dict], key: str):
    rows = pl.DataFrame(
        [
            {
                COLUMN: q,
                RULE: saved.get(q, {}).get("kind", ""),
                VALUE: saved.get(q, {}).get("value"),
            }
            for q in qis
        ],
        schema={COLUMN: pl.String, RULE: pl.String, VALUE: pl.Float64},
    )
    edited = st.data_editor(
        rows,
        column_config={
            COLUMN: st.column_config.TextColumn("Quasi-identifier"),
            RULE: st.column_config.SelectboxColumn(
                "Group values",
                options=["", *disclosure.RULES],
                help=(
                    "**bins**: bands of the width given (age 34 becomes 30-39). "
                    "**top-code** / **bottom-code**: everything at or beyond the "
                    "value becomes one group (80+). **month** / **year**: a date "
                    "keeps only its month or year."
                ),
            ),
            VALUE: st.column_config.NumberColumn(
                "Value", help="Band width, or the top or bottom bound", min_value=0
            ),
        },
        disabled=[COLUMN],
        hide_index=True,
        width="stretch",
        key=f"{key}_rules_{'_'.join(qis)}",
    )
    return rules_from_rows(pl.DataFrame(edited).iter_rows(named=True))


def _indirect_tab(project_id: str, alias: str, data: pl.DataFrame) -> None:
    key = f"pii_indirect_{alias}"
    st.caption(
        "Quasi-identifiers are columns that identify someone only together: "
        "a village, an age and an occupation can single out one person. "
        "DataSure counts the records that share their combination with fewer "
        "than k - 1 others, and a de-identified package is not built while "
        "any remain, unless you accept that. Only counts are shown."
    )
    saved = disclosure.load_settings(project_id, alias)
    keys = key_columns(project_id, alias)
    # GPS coordinates are moved on the GPS tab, not grouped here.
    moved = spatial.load_settings(project_id, alias).columns
    options = [c for c in data.columns if c not in {*keys, *moved}]
    qis = st.multiselect(
        "Quasi-identifiers",
        options,
        default=[q for q in saved.qis if q in options]
        or disclosure.suggest_quasi_identifiers(data, exclude={*keys, *moved}),
        key=f"{key}_qis",
        help="Suggested from the column names. Add or remove as you know the data.",
    )
    k = int(
        st.number_input(
            "k: the fewest records that must share a combination",
            min_value=2,
            value=saved.k,
            step=1,
            key=f"{key}_k",
        )
    )
    if not qis:
        st.info("Choose the quasi-identifiers to see the risk.")
        rules, errors, suppress = {}, [], False
    else:
        rules, errors = _rules_editor(qis, saved.rules, key)
        suppress = st.checkbox(
            "Blank values in the records that are still too few alike",
            value=saved.suppress,
            key=f"{key}_suppress",
            help=(
                "Local suppression: after grouping, quasi-identifier values "
                "are blanked in the records below k, and in enough similar "
                "records that a blank does not single anyone out."
            ),
        )
    for error in errors:
        st.error(error)
    settings = disclosure.Settings(tuple(qis), k, rules, suppress)
    accept = False
    if qis and not errors:
        before = disclosure.risk(data, qis, k)
        after_data, cells = disclosure.apply(data, settings)
        after = disclosure.risk(after_data, qis, k)
        c1, c2, c3 = st.columns(3)
        c1.metric(f"Records below k={k}", f"{before.below_k:,}")
        c2.metric("After grouping and blanking", f"{after.below_k:,}")
        c3.metric("Values blanked", f"{cells:,}")
        st.dataframe(
            pl.DataFrame(
                {
                    "Quasi-identifier": list(before.contribution),
                    "Records below k because of it": list(before.contribution.values()),
                }
            ),
            hide_index=True,
            width="stretch",
        )
        if after.below_k:
            # Keyed by the settings: changing them asks again.
            kept = saved.accepted_by and settings.accepted(saved, "-", "") == saved
            accept = st.checkbox(
                f"Export anyway: I accept that {after.below_k:,} records could "
                "be re-identified",
                value=bool(kept),
                key=f"{key}_accept_{hash(json.dumps(asdict(settings), sort_keys=True))}",
            )
    if st.button("Save", type="primary", key=f"{key}_save", disabled=bool(errors)):
        if accept:
            try:
                settings = settings.accepted(
                    saved,
                    get_reviewer_name(),
                    datetime.now().isoformat(timespec="seconds"),
                )
            except ValueError as error:
                st.error(str(error))
                return
        disclosure.save_settings(project_id, alias, settings)
        st.rerun()


NO_COLUMN = "(none)"
PREVIEW_ROWS = 2000  # the GPS tab redraws on every change
_METHOD_LABELS = {
    "": "Leave as it is",
    spatial.DISPLACE: "Displace each point",
    spatial.AGGREGATE: "Replace with the centre of a grid cell",
}


def _column_choice(label: str, options: list[str], saved: str, guess: str, key: str):
    choices = [NO_COLUMN, *options]
    start = saved if saved in options else guess
    chosen = st.selectbox(
        label, choices, index=choices.index(start) if start in options else 0, key=key
    )
    return "" if chosen == NO_COLUMN else chosen


def _guess(columns: list[str], words: tuple[str, ...]) -> str:
    return next((c for c in columns if any(w in c.lower() for w in words)), "")


def _displacement_inputs(
    saved: spatial.SpatialSettings, data: pl.DataFrame, key: str
) -> dict:
    """Return the displacement fields chosen in the tab."""
    urban_column = _column_choice(
        "Urban or rural column", data.columns, saved.urban_column, "", f"{key}_area"
    )
    chosen: dict = {"urban_column": urban_column}
    if urban_column:
        values = data[urban_column].cast(pl.String).drop_nulls().unique().sort()
        chosen["urban_values"] = tuple(
            st.multiselect(
                "Values that mean urban",
                values.to_list()[:200],
                default=[v for v in saved.urban_values if v in values],
                key=f"{key}_urban_{urban_column}",
            )
        )
    else:
        areas = [spatial.RURAL, spatial.URBAN]
        chosen["default_area"] = st.radio(
            "Every point is",
            areas,
            index=areas.index(saved.default_area),
            horizontal=True,
            key=f"{key}_default_area",
        )
    c1, c2, c3, c4 = st.columns(4)
    chosen["urban_km"] = c1.number_input(
        "Urban, up to (km)", 0.1, value=saved.urban_km, key=f"{key}_urban_km"
    )
    chosen["rural_km"] = c2.number_input(
        "Rural, up to (km)", 0.1, value=saved.rural_km, key=f"{key}_rural_km"
    )
    chosen["rural_far_km"] = c3.number_input(
        "Some rural, up to (km)", 0.1, value=saved.rural_far_km, key=f"{key}_far_km"
    )
    chosen["rural_far_share"] = (
        c4.number_input(
            "Share of rural (%)",
            0.0,
            100.0,
            value=saved.rural_far_share * 100,
            key=f"{key}_far_share",
        )
        / 100
    )
    chosen["boundaries"] = saved.boundaries
    if not spatial.boundaries_available():
        st.caption(
            "To keep each point inside its district or other administrative "
            "unit, install DataSure with the `spatial` extra: "
            "`uv tool install 'datasure[spatial]'`."
        )
        return chosen
    if saved.boundaries and st.checkbox(
        "Keep points inside the saved administrative boundaries",
        value=True,
        key=f"{key}_keep_bounds",
    ):
        return chosen
    uploaded = st.file_uploader(
        "Administrative boundaries (GeoJSON, WGS 84)",
        type=["geojson", "json"],
        key=f"{key}_bounds",
        help="A displaced point stays in the unit it was in.",
    )
    chosen["boundaries"] = uploaded.getvalue().decode("utf-8") if uploaded else ""
    return chosen


def _gps_tab(project_id: str, alias: str, data: pl.DataFrame) -> None:
    key = f"pii_gps_{alias}"
    st.caption(
        "Coordinates identify a household as surely as its address. A "
        "de-identified package can move each point a random distance, as the "
        "DHS Program does (up to 2 km urban, 5 km rural, 1% of rural up to "
        "10 km), or replace it with the centre of a grid cell. Your data in "
        "DataSure is not changed, and a record moves the same way on every "
        "export."
    )
    saved = spatial.load_settings(project_id, alias)
    c1, c2 = st.columns(2)
    with c1:
        latitude = _column_choice(
            "Latitude column",
            data.columns,
            saved.latitude,
            _guess(data.columns, ("latitude", "lat")),
            f"{key}_lat",
        )
    with c2:
        longitude = _column_choice(
            "Longitude column",
            data.columns,
            saved.longitude,
            _guess(data.columns, ("longitude", "lon", "lng")),
            f"{key}_lon",
        )
    methods = list(_METHOD_LABELS)
    method = st.radio(
        "In a de-identified package",
        methods,
        index=methods.index(saved.method),
        format_func=_METHOD_LABELS.get,
        key=f"{key}_method",
    )
    chosen: dict = {}
    if method == spatial.DISPLACE:
        chosen = _displacement_inputs(saved, data, key)
    elif method == spatial.AGGREGATE:
        chosen["grid_km"] = st.number_input(
            "Grid cell size (km)", 0.1, value=saved.grid_km, key=f"{key}_grid"
        )
    settings = replace(
        saved, latitude=latitude, longitude=longitude, method=method, **chosen
    )
    try:
        spatial.check_settings(settings)
    except ValueError as error:
        st.error(str(error))
        return
    if settings.active:
        # An estimate on a sample: the export draws each record's move from
        # the project's own secret and the record's key.
        sample = data.head(PREVIEW_ROWS)
        _, report = spatial.apply(sample, settings, seed="preview")
        st.caption(
            f"Estimate from the first {sample.height:,} of {data.height:,} rows. "
            "The export draws its own moves, so its figures will differ a little."
        )
        c1, c2, c3, c4 = st.columns(4)
        c1.metric("Points", f"{report.moved:,}")
        c2.metric("Without coordinates", f"{report.missing:,}")
        if method == spatial.DISPLACE:
            c3.metric("Median move", f"{report.median_km:.1f} km")
            c4.metric("Longest move", f"{report.max_km:.1f} km")
        if report.blanked or report.outside:
            st.warning(
                f"{report.blanked:,} points can't be moved within their unit "
                f"and would be removed; {report.outside:,} are outside every "
                "unit and move freely."
            )
    if st.button("Save", type="primary", key=f"{key}_save"):
        spatial.save_settings(project_id, alias, settings)
        st.rerun()


@st.dialog("PII review", width="large")
def pii_review_dialog(project_id: str, alias: str, data: pl.DataFrame) -> None:
    """Review which columns of ``alias`` hold personal data and what to do."""
    direct, indirect, gps = st.tabs(
        ["Direct identifiers", "Indirect identifiers", "GPS"]
    )
    with direct:
        _direct_tab(project_id, alias, data)
    with indirect:
        _indirect_tab(project_id, alias, data)
    with gps:
        _gps_tab(project_id, alias, data)
