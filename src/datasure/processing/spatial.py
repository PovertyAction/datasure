"""GPS coordinates: displacement and aggregation for de-identified exports.

A household's coordinates identify it as surely as its address. This module
moves each point a random distance in a random direction, the way the DHS
Program displaces its survey clusters and the World Bank's
Spatial-Anonymization tool (GOST) implements for household surveys:

- an urban point moves up to 2 km;
- a rural point moves up to 5 km, and 1 in 100 rural points up to 10 km;
- with administrative boundaries, a point stays in the unit it was in, so
  it can still be linked to district-level data.

The alternative, ``aggregate``, replaces a point with the centre of its
grid cell.

A point's move is drawn from the project's secret salt and the record's
key, so the same record moves the same way in every table and on every
export: averaging several exports does not recover the true point. The
boundary check needs the optional ``spatial`` extra (shapely); everything
else uses numpy alone. Nothing here imports Streamlit, and a report holds
counts and distances only.
"""

from __future__ import annotations

import hashlib
import hmac
import importlib.util
import json
import math
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import asdict, dataclass

import numpy as np
import polars as pl

from datasure.processing.disclosure import delete_json, load_json, save_json

EARTH_RADIUS_KM = 6371.0088
KM_PER_DEGREE = 111.32
COORDINATE_DECIMALS = 6
DISPLACE, AGGREGATE = "displace", "aggregate"
METHODS = (DISPLACE, AGGREGATE)
RURAL, URBAN = "rural", "urban"


def boundaries_available() -> bool:
    """Return whether the optional ``spatial`` extra (shapely) is installed."""
    return importlib.util.find_spec("shapely") is not None


# --- Settings ----------------------------------------------------------------------

SETTINGS_TABLE = "spatial_settings"


@dataclass(frozen=True)
class SpatialSettings:
    """What a dataset's de-identified exports do with its GPS point.

    ``method`` is ``""`` (nothing chosen), ``displace`` or ``aggregate``.
    ``urban_column`` and ``urban_values`` say which records are urban; with
    no column every record is ``default_area``. ``boundaries`` is the
    GeoJSON text of the administrative units points must stay in, or ``""``.
    """

    latitude: str = ""
    longitude: str = ""
    method: str = ""
    urban_column: str = ""
    urban_values: tuple[str, ...] = ()
    default_area: str = RURAL
    urban_km: float = 2.0
    rural_km: float = 5.0
    rural_far_km: float = 10.0
    rural_far_share: float = 0.01
    min_km: float = 0.0
    grid_km: float = 5.0
    boundaries: str = ""

    @property
    def active(self) -> bool:
        """Whether an export changes the coordinates."""
        return bool(self.method and self.latitude and self.longitude)

    @property
    def columns(self) -> tuple[str, ...]:
        """The coordinate columns an export changes."""
        return (self.latitude, self.longitude) if self.active else ()

    def describe(self) -> str:
        """Return the method in words, for the package README."""
        if self.method == AGGREGATE:
            return f"replaced by the centre of a {self.grid_km:g} km grid cell"
        within = ", within its administrative unit" if self.boundaries else ""
        return (
            f"displaced up to {self.urban_km:g} km (urban) or {self.rural_km:g} km "
            f"(rural; {self.rural_far_share:.0%} up to {self.rural_far_km:g} km)"
            f"{within}"
        )

    def for_columns(
        self, columns: Iterable[str], sources: Mapping[str, str | None] | None = None
    ) -> SpatialSettings:
        """Return the settings under the names ``columns`` uses (see
        ``disclosure.Settings.for_columns``).
        """
        columns = set(columns)

        def name(column: str) -> str:
            source = (sources or {}).get(column)
            return source if column not in columns and source in columns else column

        values = asdict(self) | {
            "latitude": name(self.latitude),
            "longitude": name(self.longitude),
            "urban_column": name(self.urban_column),
        }
        return SpatialSettings(**values)


def check_settings(settings: SpatialSettings) -> None:
    """Raise ValueError for settings that can't be applied."""
    if settings.method and settings.method not in METHODS:
        raise ValueError(f"Unknown GPS method: {settings.method}")
    if settings.method and not (settings.latitude and settings.longitude):
        raise ValueError("Choose the latitude and the longitude column.")
    if settings.method and settings.latitude == settings.longitude:
        raise ValueError("Latitude and longitude must be two different columns.")
    distances = (settings.urban_km, settings.rural_km, settings.rural_far_km)
    if min(distances) <= 0 or settings.grid_km <= 0:
        raise ValueError("Distances must be above 0.")
    if not 0 <= settings.min_km < min(distances):
        raise ValueError("The minimum distance must be below every maximum.")
    if not 0 <= settings.rural_far_share <= 1:
        raise ValueError("The share of rural points moved further must be 0% to 100%.")
    if settings.boundaries:
        _polygons(settings.boundaries)


def load_settings(project_id: str, alias: str) -> SpatialSettings:
    """Return a dataset's saved settings, the defaults when it has none."""
    saved = load_json(project_id, SETTINGS_TABLE, alias)
    if saved is None:
        return SpatialSettings()
    return SpatialSettings(
        **{**saved, "urban_values": tuple(saved.get("urban_values", ()))}
    )


def save_settings(project_id: str, alias: str, settings: SpatialSettings) -> None:
    """Keep a dataset's settings, replacing those it had."""
    check_settings(settings)
    save_json(project_id, SETTINGS_TABLE, alias, asdict(settings))


def delete_settings(project_id: str, alias: str) -> None:
    """Delete a dataset's settings, if it has any."""
    delete_json(project_id, SETTINGS_TABLE, alias)


# --- Geometry ----------------------------------------------------------------------


def destination(
    lat: float, lon: float, bearing: float, km: float
) -> tuple[float, float]:
    """Return the point ``km`` from (lat, lon) along ``bearing`` (radians),
    on a sphere.
    """
    phi, lam, delta = math.radians(lat), math.radians(lon), km / EARTH_RADIUS_KM
    phi2 = math.asin(
        math.sin(phi) * math.cos(delta)
        + math.cos(phi) * math.sin(delta) * math.cos(bearing)
    )
    lam2 = lam + math.atan2(
        math.sin(bearing) * math.sin(delta) * math.cos(phi),
        math.cos(delta) - math.sin(phi) * math.sin(phi2),
    )
    return math.degrees(phi2), (math.degrees(lam2) + 540) % 360 - 180


def distance_km(lat1, lon1, lat2, lon2) -> np.ndarray:
    """Return the great-circle distance between points (haversine)."""
    phi1, phi2 = np.radians(lat1), np.radians(lat2)
    a = (
        np.sin((phi2 - phi1) / 2) ** 2
        + np.cos(phi1)
        * np.cos(phi2)
        * np.sin((np.radians(lon2) - np.radians(lon1)) / 2) ** 2
    )
    return 2 * EARTH_RADIUS_KM * np.arcsin(np.sqrt(a))


def _polygons(geojson: str) -> list:
    """Return the polygons of a GeoJSON text. Needs the ``spatial`` extra."""
    if not boundaries_available():
        raise ValueError(
            "Administrative boundaries need the spatial extra: "
            'uv tool install "datasure[spatial]"'
        )
    from shapely.geometry import shape

    try:
        data = json.loads(geojson)
        features = data.get("features", [data])
        found = [shape(f.get("geometry", f)) for f in features]
    except (ValueError, KeyError, TypeError, AttributeError) as e:
        raise ValueError(f"DataSure can't read the boundaries as GeoJSON: {e}") from e
    polygons = [g for g in found if g.geom_type in ("Polygon", "MultiPolygon")]
    if not polygons:
        raise ValueError("The boundaries file has no polygons.")
    return polygons


def _unit_of(polygons: Sequence, lat: float, lon: float):
    """Return the polygon holding a point, ``None`` when none does.

    A point on a unit's edge is in it (the first, when two share the edge).
    """
    from shapely.geometry import Point

    point = Point(lon, lat)
    return next((p for p in polygons if p.covers(point)), None)


# --- Displacement ------------------------------------------------------------------


@dataclass(frozen=True)
class DisplacementReport:
    """What happened to a table's points. Counts and distances only.

    ``blanked`` points could not be kept in their administrative unit and
    were removed; ``outside`` points were in no unit to begin with and moved
    freely.
    """

    points: int = 0
    moved: int = 0
    missing: int = 0
    blanked: int = 0
    outside: int = 0
    median_km: float = 0.0
    max_km: float = 0.0


def _rng(seed: str, record: object) -> np.random.Generator:
    """Return the generator of one record's move: the same for the same
    seed and record, unrelated for any other.
    """
    digest = hmac.new(seed.encode(), str(record).encode(), hashlib.sha256).digest()
    return np.random.default_rng(int.from_bytes(digest[:16], "big"))


def _move(
    lat: float,
    lon: float,
    urban: bool,
    rng: np.random.Generator,
    settings: SpatialSettings,
    polygons: Sequence | None,
    max_attempts: int,
) -> tuple[float | None, float | None, bool]:
    """Return one point moved: (lat, lon, was outside every unit).

    (None, None) when no draw stayed in the point's unit.
    """
    limit = settings.urban_km
    if not urban:
        far = rng.random() < settings.rural_far_share
        limit = settings.rural_far_km if far else settings.rural_km
    unit = _unit_of(polygons, lat, lon) if polygons else None
    for _ in range(max_attempts):
        km = settings.min_km + (limit - settings.min_km) * (1 - rng.random())
        new_lat, new_lon = destination(lat, lon, rng.random() * 2 * math.pi, km)
        if unit is None or _unit_of([unit], new_lat, new_lon) is not None:
            return new_lat, new_lon, bool(polygons) and unit is None
    return None, None, False


def displace(
    lat: Sequence[float | None],
    lon: Sequence[float | None],
    urban: Sequence[bool],
    records: Sequence[object],
    *,
    seed: str,
    settings: SpatialSettings | None = None,
    max_attempts: int = 50,
) -> tuple[list[float | None], list[float | None], DisplacementReport]:
    """Return points moved as DHS displaces clusters, and a report.

    ``records`` names each point's record (its key): with ``seed`` it fixes
    the move, so a record moves the same way wherever it appears. The
    distance is uniform between ``min_km`` and the maximum of the point's
    area. A missing or impossible coordinate stays missing.
    """
    settings = settings or SpatialSettings()
    polygons = _polygons(settings.boundaries) if settings.boundaries else None
    new_lat: list[float | None] = []
    new_lon: list[float | None] = []
    moved_km, missing, blanked, outside = [], 0, 0, 0
    for a, b, is_urban, record in zip(lat, lon, urban, records, strict=True):
        if a is None or b is None or not (-90 <= a <= 90 and -180 <= b <= 180):
            new_lat.append(None)
            new_lon.append(None)
            missing += 1
            continue
        moved = _move(
            a, b, is_urban, _rng(seed, record), settings, polygons, max_attempts
        )
        if moved[0] is None:
            blanked += 1
        else:
            moved_km.append(float(distance_km(a, b, moved[0], moved[1])))
            outside += moved[2]
        new_lat.append(
            None if moved[0] is None else round(moved[0], COORDINATE_DECIMALS)
        )
        new_lon.append(
            None if moved[1] is None else round(moved[1], COORDINATE_DECIMALS)
        )
    return (
        new_lat,
        new_lon,
        DisplacementReport(
            points=len(new_lat),
            moved=len(moved_km),
            missing=missing,
            blanked=blanked,
            outside=outside,
            median_km=float(np.median(moved_km)) if moved_km else 0.0,
            max_km=max(moved_km, default=0.0),
        ),
    )


def aggregate(
    lat: Sequence[float | None], lon: Sequence[float | None], grid_km: float
) -> tuple[list[float | None], list[float | None]]:
    """Return each point as the centre of its ``grid_km`` grid cell.

    Cells are ``grid_km`` tall everywhere and ``grid_km`` wide at the
    latitude of their centre.
    """
    step = grid_km / KM_PER_DEGREE
    new_lat: list[float | None] = []
    new_lon: list[float | None] = []
    for a, b in zip(lat, lon, strict=True):
        if a is None or b is None or not (-90 <= a <= 90 and -180 <= b <= 180):
            new_lat.append(None)
            new_lon.append(None)
            continue
        # A cell that runs past a pole or the date line is cut off there.
        centre = min(max((math.floor(a / step) + 0.5) * step, -90.0), 90.0)
        wide = step / max(math.cos(math.radians(centre)), 0.01)
        across = min(max((math.floor(b / wide) + 0.5) * wide, -180.0), 180.0)
        new_lat.append(round(centre, COORDINATE_DECIMALS))
        new_lon.append(round(across, COORDINATE_DECIMALS))
    return new_lat, new_lon


# --- Tables ------------------------------------------------------------------------


def _numbers(df: pl.DataFrame, column: str) -> list[float | None]:
    return df[column].cast(pl.Float64, strict=False).to_list()


def apply(
    df: pl.DataFrame, settings: SpatialSettings, seed: str, key: str = ""
) -> tuple[pl.DataFrame, DisplacementReport]:
    """Return ``df`` with its GPS point as an export leaves it, and a report.

    A table with neither coordinate column is returned as it is; one with
    only one of them (a prep step removed the other) has it blanked, since
    half a point can't be moved. ``key`` names the column that identifies a
    record; without it a point's move is fixed by its coordinates, so the
    same point always moves the same way.
    """
    present = [c for c in settings.columns if c in df.columns]
    if len(present) == 1:
        blank = pl.lit(None, dtype=pl.Float64).alias(present[0])
        return df.with_columns(blank), DisplacementReport(df.height, 0, df.height)
    if not present:
        return df, DisplacementReport()
    lat, lon = _numbers(df, settings.latitude), _numbers(df, settings.longitude)
    if settings.method == AGGREGATE:
        new_lat, new_lon = aggregate(lat, lon, settings.grid_km)
        missing = sum(value is None for value in new_lat)
        report = DisplacementReport(len(lat), len(lat) - missing, missing)
    else:
        if settings.urban_column in df.columns:
            area = df[settings.urban_column].cast(pl.String).to_list()
            urban = [value in settings.urban_values for value in area]
        else:
            urban = [settings.default_area == URBAN] * df.height
        records = (
            df[key].to_list() if key in df.columns else list(zip(lat, lon, strict=True))
        )
        new_lat, new_lon, report = displace(
            lat, lon, urban, records, seed=seed, settings=settings
        )
    return (
        df.with_columns(
            pl.Series(settings.latitude, new_lat, dtype=pl.Float64),
            pl.Series(settings.longitude, new_lon, dtype=pl.Float64),
        ),
        report,
    )
