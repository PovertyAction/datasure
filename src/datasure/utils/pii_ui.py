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
from datasure.utils.ui_utils import metric_row, queue_notice, show_queued_notices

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
NOTICE_SCOPE = "pii_review"
_ACTION_HELP = (
    "What a de-identified package does with the column. **(default)** masks "
    "a flagged column and keeps the others. See **Which action to choose** "
    "above the table."
)
_ACTION_GUIDE = """
| The column holds | Choose | A value becomes |
| --- | --- | --- |
| Names, phone numbers, addresses nobody will analyse | **(default)** or **mask**, or **drop** to remove the column | a label for what it holds, such as `[PERSON]`, or `*****` |
| An identifier that links records or datasets | **study id** | `S48392017` |
| A category you analyse whose labels identify, such as enumerator or village | **code** | `VILLAGE_001` |
| The same, when the value must match in other columns or datasets | **hash** | `PERSON_3fa1b9c2` |
| Free-text answers | **text** | `met [PERSON] at the clinic` |
| No personal data | **keep** | itself |
"""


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

    ``groups`` gives the ID group picked for a column. Unless another
    action was chosen, it sets the ``study id`` action, and it is saved only
    when it is not the column's own default, so an identifier of a check
    page, whose action is not a choice, keeps a group picked for it.
    """
    review = pii.load_review(project_id, alias)
    for column, action in actions.items():
        old = review.get(column, pii.Review())
        chosen = "" if action == DEFAULT_CHOICE else action
        label = old.label
        group = ((groups or {}).get(column) or "").strip()
        # Another action chosen outright wins over a group left in the row.
        if chosen in ("", pii.STUDY_ID) and group and group != pii.id_group(column):
            chosen, label = pii.STUDY_ID, group
        elif chosen == pii.STUDY_ID:
            label = ""
        review[column] = pii.Review(
            chosen, label, old.source, old.entity, old.hit_rate, old.scanned_at
        )
    pii.save_review(project_id, alias, review)


def known_groups(project_id: str, alias: str, table: pl.DataFrame) -> list[str]:
    """Return the ID groups a column of ``alias`` can join: those of the
    project's check pages, of its crosswalk and of this dataset's study IDs.
    """
    groups = {pii.id_group(c) for c in pii.id_columns(project_id, alias)}
    groups |= set(pii.load_study_ids(project_id))
    groups |= set(table[GROUP].drop_nulls())
    return sorted(groups - {""})


def _direct_status(table: pl.DataFrame) -> str:
    masked = table.filter(
        (pl.col(ACTION) == DEFAULT_CHOICE) & (pl.col(EXPORT) == pii.MASK)
    ).height
    study = table.filter(pl.col(EXPORT) == pii.STUDY_ID).height
    chosen = table.filter(pl.col(ACTION) != DEFAULT_CHOICE).height
    return (
        f"**Direct identifiers:** {masked} flagged column(s) masked by default, "
        f"{study} identifier column(s) given study IDs, {chosen} with an action "
        "you chose."
    )


def _indirect_status(
    project_id: str, alias: str, data: pl.DataFrame
) -> tuple[bool, str]:
    saved = disclosure.load_settings(project_id, alias)
    head = "**Indirect identifiers:**"
    if not saved.qis and disclosure.reviewed(project_id, alias):
        return True, (
            f"{head} reviewed, no columns chosen. A package checks no "
            "combination of columns."
        )
    if not saved.qis:
        return False, (
            f"{head} not reviewed. A package does not check whether columns "
            "such as age, village and occupation single someone out together."
        )
    if not set(saved.qis) <= set(data.columns):
        return False, f"{head} a saved column is no longer in the data. Review again."
    after, _ = disclosure.apply(data, saved)
    below = disclosure.risk(after, list(saved.qis), saved.k).below_k
    if not below:
        return True, (
            f"{head} no record below k={saved.k} on {len(saved.qis)} column(s), "
            "in the prepared data."
        )
    if saved.accepted_by:
        return True, (
            f"{head} {below:,} record(s) below k={saved.k}, accepted by "
            f"{saved.accepted_by}."
        )
    return False, (
        f"{head} {below:,} record(s) below k={saved.k}. No package is built "
        "until you group values, blank them or accept the risk."
    )


def readiness(
    project_id: str, alias: str, data: pl.DataFrame
) -> list[tuple[bool, str]]:
    """Return where ``alias`` stands for a de-identified package: one
    (settled, sentence) per part of the review. Holds counts only.
    """
    table = review_table(project_id, alias, data, key_columns(project_id, alias))
    lines = [(True, _direct_status(table)), _indirect_status(project_id, alias, data)]
    gps = spatial.load_settings(project_id, alias)
    if gps.active:
        lines.append((True, f"**GPS:** coordinates {gps.describe()}."))
    elif _guess(data.columns, ("latitude", "longitude")):
        lines.append(
            (
                True,
                "**GPS:** not displaced. Coordinate columns follow their action "
                "under Direct identifiers, masked unless you chose another.",
            )
        )
    return lines


def render_readiness(project_id: str, alias: str, data: pl.DataFrame) -> None:
    """Show ``readiness`` as a short list."""
    for settled, sentence in readiness(project_id, alias, data):
        icon = ":material/check_circle:" if settled else ":material/error:"
        st.markdown(f"{icon} {sentence}")


def _saved(message: str) -> None:
    """Confirm a save and redraw the dialog, which stays open."""
    queue_notice(NOTICE_SCOPE, "success", message)
    st.rerun(scope="fragment")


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
    model_ready = _model_controls(key)
    if st.button(
        ":material/search: Scan for PII",
        key=f"{key}_scan",
        help="Saves what the scan finds. A flagged column you don't decide on is masked.",
    ):
        try:
            with st.spinner("Scanning..."):
                count = _scan(project_id, alias, data, model_ready)
            unread = (
                ""
                if model_ready
                else " Names and places inside text were not read: the name "
                "and place model is not installed."
            )
            st.success(
                f"Scan complete: {count} column(s) flagged by name or value "
                f"pattern.{unread}"
            )
        except Exception as e:
            # UI boundary: a failed scan must not close the dialog.
            logger.exception("PII scan failed for %s", alias)
            st.error(f"The scan failed: {e}")

    with st.expander("Which action to choose"):
        st.markdown(_ACTION_GUIDE)
    table = review_table(project_id, alias, data, key_columns(project_id, alias))
    edited = st.data_editor(
        table,
        height=220,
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
            GROUP: st.column_config.SelectboxColumn(
                "ID group",
                # ponytail: only groups the project already has. A group
                # of two columns that are on no check page needs free text.
                options=["", *known_groups(project_id, alias, table)],
                help=(
                    "For **study id**: identifier columns in the same group "
                    "share study IDs, in every dataset of the project, so "
                    "datasets still link. By default a column's group is its "
                    "name. Pick another group when the same identifier has a "
                    "different name in this dataset. This sets **study id**."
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
    locked = table.filter(pl.col(FLAGGED_BY) == pii.STUDY_ID_REASON)[COLUMN].to_list()
    if locked:
        st.caption(
            "Identifiers of a check page always get study IDs, so their "
            "Action is not a choice."
        )
    if st.button("Save", type="primary", key=f"{key}_save"):
        # A cleared cell comes back empty: that is the default, not an action.
        saved = pl.DataFrame(edited).with_columns(
            pl.col(ACTION).fill_null(DEFAULT_CHOICE)
        )
        actions = dict(saved.select(COLUMN, ACTION).iter_rows())
        ignored = [
            c for c in locked if actions[c] not in (DEFAULT_CHOICE, pii.STUDY_ID)
        ]
        save_actions(
            project_id,
            alias,
            actions | dict.fromkeys(ignored, DEFAULT_CHOICE),
            dict(saved.select(COLUMN, GROUP).fill_null("").iter_rows()),
        )
        if ignored:
            queue_notice(
                NOTICE_SCOPE,
                "warning",
                f"{', '.join(f'`{c}`' for c in ignored)}: an identifier of a "
                "check page always gets study IDs. The action chosen for it "
                "was not saved.",
            )
        _saved("Direct identifiers saved.")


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
        "Some columns identify someone only together: a village, an age and "
        "an occupation can single out one person. Choose those columns and "
        "k, the smallest group a record may be in. DataSure counts the "
        "records in a smaller group, and builds no de-identified package "
        "while any remain, unless you accept that. Only counts are shown."
    )
    saved = disclosure.load_settings(project_id, alias)
    reviewed = disclosure.reviewed(project_id, alias)
    keys = key_columns(project_id, alias)
    # GPS coordinates are moved on the GPS tab, not grouped here.
    moved = spatial.load_settings(project_id, alias).columns
    options = [c for c in data.columns if c not in {*keys, *moved}]
    qis = st.multiselect(
        "Columns that identify together (quasi-identifiers)",
        options,
        # Suggested until a review is saved; an empty saved review stays empty.
        default=[q for q in saved.qis if q in options]
        if reviewed
        else disclosure.suggest_quasi_identifiers(data, exclude={*keys, *moved}),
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
            help=(
                "With k = 5, every record looks like at least 4 others on "
                "the chosen columns. 5 is a common choice; use a higher k "
                "for sensitive data."
            ),
        )
    )
    if qis and not reviewed:
        st.warning(
            "Not saved yet. These columns are a suggestion: a package checks "
            "them only after you save.",
            icon=":material/error:",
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
        metric_row(
            [
                (f"Records below k={k}", f"{before.below_k:,}"),
                ("After grouping and blanking", f"{after.below_k:,}"),
                ("Values blanked", f"{cells:,}"),
            ]
        )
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
        _saved("Indirect identifiers saved.")


NO_COLUMN = "(none)"
PREVIEW_ROWS = 2000  # the GPS tab redraws on every change
_METHOD_LABELS = {
    "": "Don't move: use the action under Direct identifiers (masked by default)",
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
        moves = [
            ("Median move", f"{report.median_km:.1f} km"),
            ("Longest move", f"{report.max_km:.1f} km"),
        ]
        metric_row(
            [
                ("Points", f"{report.moved:,}"),
                ("Without coordinates", f"{report.missing:,}"),
                *(moves if method == spatial.DISPLACE else []),
            ]
        )
        if report.blanked or report.outside:
            st.warning(
                f"{report.blanked:,} points can't be moved within their unit "
                f"and would be removed; {report.outside:,} are outside every "
                "unit and move freely."
            )
    if st.button("Save", type="primary", key=f"{key}_save"):
        spatial.save_settings(project_id, alias, settings)
        _saved("GPS settings saved.")


@st.dialog("PII review", width="large")
def pii_review_dialog(project_id: str, alias: str, data: pl.DataFrame) -> None:
    """Review which columns of ``alias`` hold personal data and what to do."""
    st.caption(
        f"What a de-identified package of `{alias}` does today. Each tab "
        "saves on its own. Your data in DataSure is not changed."
    )
    render_readiness(project_id, alias, data)
    show_queued_notices(NOTICE_SCOPE)
    # Keyed: a Save redraws the dialog, which must stay on its tab.
    direct, indirect, gps = st.tabs(
        ["Direct identifiers", "Indirect identifiers", "GPS"],
        key=f"pii_review_tabs_{alias}",
    )
    with direct:
        _direct_tab(project_id, alias, data)
    with indirect:
        _indirect_tab(project_id, alias, data)
    with gps:
        _gps_tab(project_id, alias, data)
