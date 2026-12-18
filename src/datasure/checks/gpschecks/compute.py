from __future__ import annotations

import re
from typing import Any

import numpy as np
import pandas as pd
import polars as pl
import pydeck
import streamlit as st
from sklearn.neighbors import LocalOutlierFactor

from datasure.checks.gpschecks.models import _CATEGORY_COLORS, TAB_NAME
from datasure.models.enums import DelimiterType, GPSFormatType
from datasure.models.schemas import GPSSettings
from datasure.utils.duckdb_utils import (
    GPS_COLUMNS_TABLE,
    check_table_name,
    duckdb_get_table,
    duckdb_save_table,
)
from datasure.utils.settings_utils import load_check_settings


def _get_mapbox_key() -> str | None:
    """Resolve Mapbox API key from pydeck settings or Streamlit secrets.

    Returns
    -------
    str | None
        Mapbox API key if found, None otherwise.
    """
    mapbox_key = pydeck.settings.mapbox_key
    if mapbox_key:
        return mapbox_key
    if "mapbox_custom_key" in st.secrets:
        return st.secrets["mapbox_custom_key"]
    if "default_mapbox_api_key" in st.secrets:
        return st.secrets["default_mapbox_api_key"]
    return None


def _build_tooltip_config(fields: list[str]) -> dict:
    """Build pydeck tooltip configuration from a list of field names.

    Parameters
    ----------
    fields : list[str]
        Field names to include in the tooltip.

    Returns
    -------
    dict
        Tooltip configuration for pydeck.
    """
    return {
        "html": "<br>".join([f"<b>{field}:</b> {{{field}}}" for field in fields]),
        # Wrap long values (such as an outlier reason) so they stay on the map.
        "style": {
            "backgroundColor": "steelblue",
            "color": "white",
            "maxWidth": "360px",
            "whiteSpace": "normal",
        },
    }


def _stringify_temporal_columns(map_pd):
    """Return a copy of map_pd with datetime and timedelta columns as text.

    pydeck serializes pandas Timestamps as JSON objects, which the deck.gl
    tooltip renders as "[object Object]". Formatting them as strings first
    makes the tooltip show the actual value.

    Parameters
    ----------
    map_pd : pd.DataFrame
        Data passed to the pydeck layer.

    Returns
    -------
    pd.DataFrame
        The same data with temporal columns converted to strings (missing
        values become empty strings). Other columns are unchanged.
    """
    temporal_cols = [
        col
        for col in map_pd.columns
        if pd.api.types.is_datetime64_any_dtype(map_pd[col])
        or pd.api.types.is_timedelta64_dtype(map_pd[col])
    ]
    if not temporal_cols:
        return map_pd
    map_pd = map_pd.copy()
    for col in temporal_cols:
        series = map_pd[col]
        map_pd[col] = series.astype(str).where(series.notna(), "")
    return map_pd


def load_default_gpschecks_settings(
    settings_file: str, config: GPSSettings
) -> GPSSettings:
    """Load and merge saved settings with default configuration.

    Loads previously saved gps report settings from the settings file
    and merges them with the provided default configuration. Saved settings
    take precedence over defaults.

    Not cached: the check page rebuilds a check's widgets from these
    settings whenever the check is opened, so they must be current.

    Parameters
    ----------
    settings_file : str
        Path to the settings file containing saved configurations.
    config : DuplicatesSettings
        Default configuration to use as fallback for missing settings.

    Returns
    -------
    DuplicatesSettings
        Merged settings combining saved and default configurations.
    """
    saved_settings = load_check_settings(settings_file, TAB_NAME)

    default_settings: dict = dict(config)
    default_settings.update(saved_settings)

    return GPSSettings(**default_settings)


def _get_gps_column_settings(project_id: str, page_name_id: str) -> pl.DataFrame:
    """Load the saved GPS column configuration table for a project/page.

    Parameters
    ----------
    project_id : str
        Project identifier.
    page_name_id : str
        Page name identifier.

    Returns
    -------
    pl.DataFrame
        Saved GPS column configurations (empty if none exist).
    """
    return duckdb_get_table(
        project_id,
        check_table_name(GPS_COLUMNS_TABLE, page_name_id),
        "logs",
    )


# The fields SurveyCTO splits a geopoint column into, as "<column>-Latitude".
_GEOPOINT_PARTS = ("Latitude", "Longitude", "Altitude", "Accuracy")
_GPS_SETTING_COLUMNS = (
    "gps_column",
    "latitude_column",
    "longitude_column",
    "altitude_column",
    "accuracy_column",
)


def gps_setting_columns(project_id: str, page_name_id: str) -> set[str]:
    """Return every column the page's GPS configurations name.

    A single GPS column also brings the parts SurveyCTO splits it into,
    such as ``gps-Latitude``.

    Parameters
    ----------
    project_id : str
        Project identifier.
    page_name_id : str
        Page name identifier.
    """
    columns: set[str] = set()
    for row in _get_gps_column_settings(project_id, page_name_id).to_dicts():
        named = {row.get(field) for field in _GPS_SETTING_COLUMNS} - {None, ""}
        columns |= named
        if gps := row.get("gps_column"):
            columns |= {f"{gps}-{part}" for part in _GEOPOINT_PARTS}
    return columns


def has_usable_gps_config(gps_config: pl.DataFrame, columns: list[str]) -> bool:
    """Return whether a saved GPS column configuration fits the data.

    A configuration fits when its single GPS column, or both its latitude
    and longitude columns, are in ``columns``.
    """
    present = set(columns)
    for row in gps_config.to_dicts():
        if row.get("gps_column") in present:
            return True
        if {row.get("latitude_column"), row.get("longitude_column")} <= present:
            return True
    return False


def _save_gps_column_settings(
    project_id: str, page_name_id: str, settings: pl.DataFrame
) -> None:
    """Persist the GPS column configuration table for a project/page.

    Parameters
    ----------
    project_id : str
        Project identifier.
    page_name_id : str
        Page name identifier.
    settings : pl.DataFrame
        GPS column configurations to save.
    """
    duckdb_save_table(
        project_id,
        settings,
        check_table_name(GPS_COLUMNS_TABLE, page_name_id),
        "logs",
    )


def _parse_gps_data(
    data: pl.DataFrame,
    gps_config: dict,
) -> pl.DataFrame:
    """Parse GPS data based on configuration.

    Extracts latitude and longitude from either single column (delimited)
    or separate columns format.

    Parameters
    ----------
    data : pl.DataFrame
        Input dataframe containing GPS data.
    gps_config : dict
        GPS configuration dictionary with format_type, delimiter, and columns.

    Returns
    -------
    pl.DataFrame
        DataFrame with added 'latitude' and 'longitude' columns.
    """
    result_df = data.clone()

    if gps_config["format_type"] == GPSFormatType.SINGLE_COLUMN.value:
        # Single column format - split by delimiter
        gps_col = gps_config["gps_column"]
        delimiter = gps_config["delimiter"]

        separator = " " if delimiter == DelimiterType.SPACE.value else ","

        # Check if column exists
        if gps_col not in result_df.columns:
            # Return empty lat/lon columns if GPS column doesn't exist
            result_df = result_df.with_columns(
                [
                    pl.lit(None).cast(pl.Float64).alias("latitude"),
                    pl.lit(None).cast(pl.Float64).alias("longitude"),
                ]
            )
        else:
            # Convert to string first (in case column is numeric or other type)
            # Then split GPS column and extract lat/lon
            result_df = result_df.with_columns(
                [
                    pl.col(gps_col)
                    .cast(pl.Utf8, strict=False)
                    .str.split(separator)
                    .list.get(0)
                    .cast(pl.Float64, strict=False)
                    .alias("latitude"),
                    pl.col(gps_col)
                    .cast(pl.Utf8, strict=False)
                    .str.split(separator)
                    .list.get(1)
                    .cast(pl.Float64, strict=False)
                    .alias("longitude"),
                ]
            )
    else:
        # Separate columns format
        lat_col = gps_config["latitude_column"]
        lon_col = gps_config["longitude_column"]

        # Check if columns exist
        if lat_col not in result_df.columns or lon_col not in result_df.columns:
            # Return empty lat/lon columns if either column doesn't exist
            result_df = result_df.with_columns(
                [
                    pl.lit(None).cast(pl.Float64).alias("latitude"),
                    pl.lit(None).cast(pl.Float64).alias("longitude"),
                ]
            )
        else:
            result_df = result_df.with_columns(
                [
                    pl.col(lat_col).cast(pl.Float64, strict=False).alias("latitude"),
                    pl.col(lon_col).cast(pl.Float64, strict=False).alias("longitude"),
                ]
            )

    return result_df


def _collect_optional_fields(
    df, field_pairs: list[tuple[str | None, str]]
) -> list[str]:
    """Collect field names that are non-None and present in the dataframe.

    Parameters
    ----------
    df : pd.DataFrame or pl.DataFrame
        DataFrame to check column presence against.
    field_pairs : list[tuple[str | None, str]]
        Pairs of (column_name, tooltip_label). If column_name is truthy and
        present in df.columns, tooltip_label is included in the result.

    Returns
    -------
    list[str]
        List of tooltip field names.
    """
    fields: list[str] = []
    for col, label in field_pairs:
        if col and col in df.columns:
            fields.append(label)
    return fields


def _identity_optional_fields(df, columns: list[str | None]) -> list[str]:
    """Collect present columns from df, using each column name as its own label.

    Equivalent to calling `_collect_optional_fields` with (name, name) pairs,
    which is the common case for tooltip/display field lists keyed by survey
    identifiers (survey key/id, date, enumerator, etc.).

    Parameters
    ----------
    df : pd.DataFrame or pl.DataFrame
        DataFrame to check column presence against.
    columns : list[str | None]
        Column names to include if truthy and present in df.columns.

    Returns
    -------
    list[str]
        List of column names present in df.
    """
    return _collect_optional_fields(df, [(col, col) for col in columns])


def _build_map_dataframe(
    data: pl.DataFrame,
    survey_key: str | None,
    survey_date: str | None,
    enumerator: str | None,
    team: str | None,
    color_by: str | None,
) -> tuple[object, list[str]]:
    """Build a pandas DataFrame and tooltip fields for pydeck visualization.

    Parameters
    ----------
    data : pl.DataFrame
        Filtered data with latitude and longitude columns.
    survey_key : str | None
        Survey key column name.
    survey_date : str | None
        Survey date column name.
    enumerator : str | None
        Enumerator column name.
    team : str | None
        Team column name.
    color_by : str | None
        Column name to color points by.

    Returns
    -------
    tuple[pd.DataFrame, list[str]]
        Pandas DataFrame for pydeck and list of tooltip field names.
    """
    map_df = data.select(
        pl.col("latitude").alias("lat"),
        pl.col("longitude").alias("lon"),
    )

    # Map source column -> tooltip alias for hover labels
    column_aliases = [
        (survey_key, "ID"),
        (survey_date, "Date"),
        (enumerator, "Enumerator"),
        (team, "Team"),
    ]

    tooltip_fields: list[str] = []
    for col, alias in column_aliases:
        if col:
            map_df = map_df.with_columns(data[col].alias(alias))
            tooltip_fields.append(alias)

    tooltip_fields.extend(["lat", "lon"])

    if color_by:
        map_df = map_df.with_columns(data[color_by].alias("color_group"))
        # The tooltip reads {field} from the layer data, so the color column
        # must exist under the name it is listed by.
        if color_by not in map_df.columns:
            map_df = map_df.with_columns(data[color_by].alias(color_by))
        tooltip_fields.append(color_by)

    map_pd = map_df.to_pandas()

    if color_by:
        unique_vals = map_pd["color_group"].unique()
        color_map = {
            val: _CATEGORY_COLORS[i % len(_CATEGORY_COLORS)]
            for i, val in enumerate(unique_vals)
        }
        map_pd["color"] = map_pd["color_group"].map(color_map)

    return map_pd, tooltip_fields


EARTH_RADIUS_METERS = 6_371_008.8
"""Mean Earth radius (IUGG) used by `haversine_meters`."""


def haversine_meters(
    lat_1: str | pl.Expr,
    lon_1: str | pl.Expr,
    lat_2: str | pl.Expr,
    lon_2: str | pl.Expr,
) -> pl.Expr:
    """Great-circle distance in metres between two points, as a Polars expression.

    Treats the Earth as a sphere, so it differs from the WGS-84 ellipsoidal
    geodesic by at most about 0.6%, well within phone GPS error. It stays
    vectorized, where a per-row geodesic does not.

    Parameters
    ----------
    lat_1, lon_1, lat_2, lon_2 : str | pl.Expr
        Column names or expressions holding coordinates in decimal degrees.

    Returns
    -------
    pl.Expr
        Distance in metres; null where any coordinate is null.
    """
    lat_1, lon_1, lat_2, lon_2 = (
        (pl.col(c) if isinstance(c, str) else c).radians()
        for c in (lat_1, lon_1, lat_2, lon_2)
    )
    half_chord = ((lat_2 - lat_1) / 2).sin().pow(2) + lat_1.cos() * lat_2.cos() * (
        (lon_2 - lon_1) / 2
    ).sin().pow(2)
    # Clip guards arcsin against rounding just above 1 for antipodal points.
    return 2 * EARTH_RADIUS_METERS * half_chord.clip(0.0, 1.0).sqrt().arcsin()


def valid_coordinates(lat: str | pl.Expr, lon: str | pl.Expr) -> pl.Expr:
    """Whether a latitude is in [-90, 90] and a longitude in [-180, 180].

    Parameters
    ----------
    lat, lon : str | pl.Expr
        Column names or expressions holding coordinates in decimal degrees.

    Returns
    -------
    pl.Expr
        False for out-of-range or NaN values; null where a value is null, so
        `DataFrame.filter` drops those rows too.
    """
    lat, lon = (pl.col(c) if isinstance(c, str) else c for c in (lat, lon))
    return lat.is_between(-90, 90) & lon.is_between(-180, 180)


def _has_parsed_coords(parsed_data: pl.DataFrame) -> bool:
    """Check whether a parsed GPS DataFrame contains latitude and longitude columns."""
    return "latitude" in parsed_data.columns and "longitude" in parsed_data.columns


# Columns the detection functions add to their input.
OUTLIER_REASON_COL = "outlier_reason"
_CLUSTER_OUTPUT_COLUMNS = ("distance_from_centroid", "Outlier", OUTLIER_REASON_COL)


def _cluster_reason(
    distance: float,
    lower: float,
    upper: float,
    clustering_col: str | None,
    group: Any,
) -> str:
    """Explain why a point is a cluster outlier.

    Parameters
    ----------
    distance : float
        The point's distance from its group's center, in metres.
    lower, upper : float
        The group's IQR fences on that distance.
    clustering_col : str | None
        The clustering column, or None when all points form one group.
    group : Any
        The point's value in `clustering_col`; may be missing.
    """
    usual = "points in this group are usually"
    if not clustering_col:
        where, usual = "the center of all points", "points are usually"
    elif pd.isna(group):
        where = f"the center of points with no {clustering_col}"
    else:
        # A whole-number column with missing values arrives as floats: 1.0.
        if isinstance(group, float) and group.is_integer():
            group = int(group)
        where = f"the {group} group center"
    if distance > upper:
        limit = f"within {upper:,.0f} m"
    else:
        limit = f"at least {lower:,.0f} m away"
    return f"{distance:,.0f} m from {where}; {usual} {limit}"


# detect outliers using a clustering column
@st.cache_data
def detect_outliers_with_clusters(df, gps_lat_col, gps_lon_col, clustering_col):
    """
    Detect outliers using clustering and visualize them on a map.

    Parameters
    ----------
    df : pd.DataFrame
        The input dataframe containing GPS data.
    gps_lat_col : str
        The name of the latitude column.
    gps_lon_col : str
        The name of the longitude column.
    clustering_col : str
        The name of the column to group data for clustering.

    Returns
    -------
    pd.DataFrame
        The rows with valid coordinates, ordered by group, with
        ``distance_from_centroid``, ``Outlier`` and ``outlier_reason`` (None
        for points that are not outliers) added. The clustering column is
        kept with its source values, unless it has the name of one of those
        output columns.
    """
    outlier_df = df.copy(deep=True)

    # Drop rows with missing or out-of-range coordinates.
    outlier_df = outlier_df.dropna(subset=[gps_lat_col, gps_lon_col])
    in_range = outlier_df[gps_lat_col].between(-90, 90) & outlier_df[
        gps_lon_col
    ].between(-180, 180)
    outlier_df = outlier_df[in_range]

    # No clustering column: the whole frame is one group.
    groups = (
        outlier_df[clustering_col].astype(object)
        if clustering_col
        else pd.Series("all", index=outlier_df.index, dtype=object)
    )
    # Missing values form their own group, ordered as "Unknown". The filled
    # copy is only for grouping: the output keeps the source values, so a
    # numeric column doesn't end up mixing numbers and text.
    # sort=True numbers the groups in the order pandas groupby sorts them,
    # whatever the column's type.
    group_codes, _ = pd.factorize(groups.fillna("Unknown"), sort=True)

    # Only the group code and coordinates go through Polars, so the other
    # columns keep their pandas dtypes untouched.
    points = pl.DataFrame(
        {
            "group": group_codes,
            "lat": outlier_df[gps_lat_col].to_numpy(dtype=float),
            "lon": outlier_df[gps_lon_col].to_numpy(dtype=float),
        }
    )
    distance = pl.col("distance")
    # Linear interpolation matches pandas' quantile; Polars defaults to nearest.
    q1 = distance.quantile(0.25, interpolation="linear").over("group")
    q3 = distance.quantile(0.75, interpolation="linear").over("group")
    iqr = q3 - q1
    flags = (
        points.with_columns(
            pl.col("lat").mean().over("group").alias("centroid_lat"),
            pl.col("lon").mean().over("group").alias("centroid_lon"),
        )
        .with_columns(
            haversine_meters("lat", "lon", "centroid_lat", "centroid_lon").alias(
                "distance"
            )
        )
        .with_columns(
            # Groups with fewer than 4 points, or with every point the same
            # distance from the centroid (IQR 0), have no outliers.
            (q1 - 1.5 * iqr).alias("lower"),
            (q3 + 1.5 * iqr).alias("upper"),
            pl.when((pl.len().over("group") < 4) | (iqr == 0))
            .then(False)
            .otherwise((distance < q1 - 1.5 * iqr) | (distance > q3 + 1.5 * iqr))
            .alias("Outlier"),
        )
    )

    # Reasons are built only for the outliers, which are few.
    is_outlier = flags["Outlier"].to_numpy().astype(bool)
    reasons = np.full(len(flags), None, dtype=object)
    group_values = groups.to_numpy()
    distances, lowers, uppers = (
        flags[c].to_numpy() for c in ("distance", "lower", "upper")
    )
    for i in np.flatnonzero(is_outlier):
        reasons[i] = _cluster_reason(
            distances[i],
            lowers[i],
            uppers[i],
            clustering_col,
            group_values[i],
        )

    # Keep the clustering column so the table and map can show each point's
    # group. Drop it before adding the outputs if it is named like one, so it
    # can't replace the results.
    if clustering_col in _CLUSTER_OUTPUT_COLUMNS:
        outlier_df = outlier_df.drop(columns=clustering_col)
    outlier_df = outlier_df.assign(
        distance_from_centroid=distances,
        Outlier=is_outlier,
        **{OUTLIER_REASON_COL: reasons},
    )
    # Rows ordered by group, then by original position.
    order = np.argsort(group_codes, kind="stable")
    return outlier_df.iloc[order].reset_index(drop=True)


# automatically detect outliers using Local Outlier Factor (LOF)
@st.cache_data
def detect_outliers_with_lof(df, gps_lat_col, gps_lon_col, n_neighbors, contamination):
    """
    Automatically detect GPS outliers using Local Outlier Factor (LOF).

    Parameters
    ----------
    df : pd.DataFrame
        The input dataframe containing GPS data.
    gps_lat_col : str
        The name of the latitude column.
    gps_lon_col : str
        The name of the longitude column.
    n_neighbors : int
        Number of neighbors to use for LOF.
    contamination : float
        The proportion of outliers in the data.

    Returns
    -------
    pd.DataFrame
        The rows with both coordinates, with ``Outlier`` and ``outlier_reason``
        (None for points that are not outliers) added.
    """
    # Drop rows with missing latitude or longitude values
    df = df.dropna(subset=[gps_lat_col, gps_lon_col])

    # Check if we have enough samples for LOF
    n_samples = len(df)
    if n_samples < 2:
        # Not enough data for outlier detection
        df["Outlier"] = False
        df[OUTLIER_REASON_COL] = None
        return df

    # Adjust n_neighbors if necessary
    # LOF requires n_neighbors < n_samples
    adjusted_n_neighbors = min(n_neighbors, n_samples - 1)

    # Convert coordinates to a numpy array
    coords = df[[gps_lat_col, gps_lon_col]].values

    # Apply Local Outlier Factor
    lof = LocalOutlierFactor(
        n_neighbors=adjusted_n_neighbors, contamination=contamination
    )
    df["Outlier"] = lof.fit_predict(coords) == -1  # LOF assigns -1 to outliers

    # LOF score: how much sparser a point's neighborhood is than its
    # neighbors' (about 1 for typical points).
    scores = -lof.negative_outlier_factor_
    reasons = np.full(n_samples, None, dtype=object)
    for i in np.flatnonzero(df["Outlier"].to_numpy()):
        reasons[i] = (
            f"More isolated than its {adjusted_n_neighbors} nearest neighbors "
            f"(LOF score {scores[i]:.1f})"
        )
    df[OUTLIER_REASON_COL] = reasons

    return df


# calculate gps accuracy statistics
@st.cache_data
def calculate_gps_accuracy_statistics(
    df, gps_accuracy, accuracy_cluster_col, accuracy_stats_list
):
    """
    Calculate GPS accuracy statistics grouped by a specified column.

    Parameters
    ----------
    data : pd.DataFrame
        The input dataframe containing GPS data.
    gps_accuracy : str
        The name of the GPS accuracy column.
    accuracy_cluster_col : str
        The name of the column to group data for calculating statistics.
    accuracy_stats_list : list
        List of statistics to calculate (e.g., ['min', 'median', 'mean', 'max', 'std']).

    Returns
    -------
    pd.DataFrame
        A dataframe containing grouped GPS accuracy statistics.
    """
    allowed_stats = [
        "min",
        "median",
        "mean",
        "max",
        "std",
        "25th percentile",
        "75th percentile",
        "95th percentile",
    ]
    # Validate the accuracy_stats_list
    accuracy_stats_list = [
        stat for stat in accuracy_stats_list if stat in allowed_stats
    ]
    # update percentile statistics with numpy percentile function
    percentile_map = {
        "25th percentile": lambda x: np.percentile(x, 25),
        "75th percentile": lambda x: np.percentile(x, 75),
        "95th percentile": lambda x: np.percentile(x, 95),
    }

    accuracy_stats_list = [
        percentile_map.get(stat, stat) for stat in accuracy_stats_list
    ]

    # Group GPS accuracy statistics by the selected column
    gps_accuracy_stats = df.groupby(accuracy_cluster_col)[gps_accuracy].agg(
        accuracy_stats_list
    )
    # Rename lambda_* columns back to their correct percentile names if present
    for col in gps_accuracy_stats.columns:
        if "lambda" in col:
            for percentile_name, func in percentile_map.items():
                if gps_accuracy_stats[col].equals(
                    df.groupby(accuracy_cluster_col)[gps_accuracy].agg(func)
                ):
                    gps_accuracy_stats = gps_accuracy_stats.rename(
                        columns={col: percentile_name}
                    )
                    break

    return gps_accuracy_stats


# Words in a column name that suggest GPS data, as in "gps_lat" or "hh_lon".
_GPS_NAME_WORDS = {"lat", "lon", "lng", "gps", "geo", "geopoint", "coords"}
_GPS_NAME_PREFIXES = ("latitude", "longitude", "geopoint", "coordinate")
# A SurveyCTO geopoint value: "latitude longitude [altitude [accuracy]]".
_GEOPOINT_VALUE = r"^-?\d+(\.\d+)?( -?\d+(\.\d+)?){1,3}$"
# Rows read at a time while looking for a text column's first values.
_SCAN_CHUNK_ROWS = 1_000


def _looks_like_gps_name(name: str) -> bool:
    # Split snake_case, kebab-case, camelCase and UPPER_CASE names into
    # lower-case words; an upper-case run is one word ("GPSLat": gps, lat).
    words = [word.lower() for word in re.findall(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+", name)]
    return any(
        word in _GPS_NAME_WORDS or word.startswith(_GPS_NAME_PREFIXES) for word in words
    )


def _first_values(column: pl.Series, count: int) -> pl.Series:
    """Return up to ``count`` of ``column``'s first non-null values.

    Reads the column a chunk at a time and stops once enough are found, so
    a large column is not copied whole. The null count is stored with the
    column, so an all-null column returns at once.
    """
    if column.null_count() == column.len():
        return column.clear()
    found = column.clear()
    for offset in range(0, column.len(), _SCAN_CHUNK_ROWS):
        found = found.append(column.slice(offset, _SCAN_CHUNK_ROWS).drop_nulls())
        if found.len() >= count:
            break
    return found.head(count)


def find_gps_columns(data: pl.DataFrame, sample_size: int = 20) -> list[str]:
    """Return columns that look like GPS data.

    A column counts when its name suggests GPS data (for example
    ``gps_lat`` or ``household_longitude``), or when it is a text column
    whose first non-empty values are SurveyCTO geopoints
    ("latitude longitude altitude accuracy").

    Parameters
    ----------
    data : pl.DataFrame
        The survey data.
    sample_size : int
        How many non-empty values of each text column to check.

    Returns
    -------
    list[str]
        The matching column names, in data order.
    """
    found = []
    for name, dtype in data.schema.items():
        if _looks_like_gps_name(name):
            found.append(name)
        elif dtype == pl.String:
            sample = _first_values(data[name], sample_size).str.strip_chars()
            if len(sample) and sample.str.contains(_GEOPOINT_VALUE).all():
                found.append(name)
    return found
