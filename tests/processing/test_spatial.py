"""GPS displacement and aggregation. Synthetic points only."""

import json

import numpy as np
import polars as pl
import pytest

from datasure.processing import spatial as sp
from datasure.processing.spatial import SpatialSettings

PROJECT = "p"
SEED = "not-a-real-salt"


@pytest.fixture(autouse=True)
def mock_database_functions():
    """Use real DuckDB files (overrides the suite-wide mock)."""


@pytest.fixture(autouse=True)
def project_dirs(isolated_cache):
    (isolated_cache / PROJECT / "settings").mkdir(parents=True)


def _points(n: int, lat: float = 9.4, lon: float = -0.85):
    return [lat] * n, [lon] * n, [f"k{i}" for i in range(n)]


def _moved_km(lat, lon, new_lat, new_lon) -> np.ndarray:
    return sp.distance_km(
        np.array(lat), np.array(lon), np.array(new_lat), np.array(new_lon)
    )


class TestGeometry:
    def test_destination_is_the_distance_asked_for(self):
        for bearing in (0, 1, 2.5, 4, 6):
            lat, lon = sp.destination(9.4, -0.85, bearing, 5)
            assert sp.distance_km(9.4, -0.85, lat, lon) == pytest.approx(5, abs=1e-6)

    def test_destination_wraps_the_date_line(self):
        _, lon = sp.destination(0, 179.99, np.pi / 2, 5)
        assert -180 <= lon < -179.9


class TestDisplace:
    def test_urban_points_move_up_to_2_km(self):
        lat, lon, keys = _points(2000)
        new_lat, new_lon, report = sp.displace(lat, lon, [True] * 2000, keys, seed=SEED)
        km = _moved_km(lat, lon, new_lat, new_lon)
        assert km.min() > 0 and km.max() <= 2.001
        assert report.moved == 2000 and report.max_km <= 2.001
        assert 0.8 < report.median_km < 1.2  # uniform in distance

    def test_rural_points_move_up_to_5_km_and_a_few_up_to_10(self):
        lat, lon, keys = _points(20000)
        new_lat, new_lon, _ = sp.displace(lat, lon, [False] * 20000, keys, seed=SEED)
        km = _moved_km(lat, lon, new_lat, new_lon)
        assert km.max() <= 10.001
        # 1% may go up to 10 km, half of those beyond 5 km.
        assert 0.002 < (km > 5.001).mean() < 0.009

    def test_a_record_moves_the_same_way_every_time(self):
        lat, lon, keys = _points(50)
        first = sp.displace(lat, lon, [False] * 50, keys, seed=SEED)
        again = sp.displace(lat, lon, [False] * 50, keys, seed=SEED)
        assert first[:2] == again[:2]
        # ...whatever rows come with it, and not with another salt.
        alone = sp.displace(lat[:1], lon[:1], [False], ["k7"], seed=SEED)
        assert (alone[0][0], alone[1][0]) == (first[0][7], first[1][7])
        other = sp.displace(lat, lon, [False] * 50, keys, seed="another")
        assert other[:2] != first[:2]
        assert len(set(zip(first[0], first[1], strict=True))) == 50

    def test_a_minimum_distance_leaves_a_hole(self):
        lat, lon, keys = _points(500)
        settings = SpatialSettings(min_km=1.0)
        new_lat, new_lon, _ = sp.displace(
            lat, lon, [True] * 500, keys, seed=SEED, settings=settings
        )
        assert _moved_km(lat, lon, new_lat, new_lon).min() >= 0.999

    def test_missing_and_impossible_points_stay_missing(self):
        new_lat, new_lon, report = sp.displace(
            [None, 95.0, 9.4], [1.0, 1.0, None], [False] * 3, list("abc"), seed=SEED
        )
        assert new_lat == [None] * 3 and new_lon == [None] * 3
        assert (report.points, report.missing, report.moved) == (3, 3, 0)


def _square(west, south, east, north, name):
    ring = [[west, south], [east, south], [east, north], [west, north], [west, south]]
    return {
        "type": "Feature",
        "properties": {"name": name},
        "geometry": {"type": "Polygon", "coordinates": [ring]},
    }


class TestBoundaries:
    @pytest.fixture(autouse=True)
    def _shapely(self):
        pytest.importorskip("shapely")

    def test_points_stay_in_their_unit(self):
        # Two districts side by side; the points sit 200 m from their border.
        districts = json.dumps(
            {
                "type": "FeatureCollection",
                "features": [
                    _square(-1.0, 9.0, -0.85, 10.0, "west"),
                    _square(-0.85, 9.0, 0.0, 10.0, "east"),
                ],
            }
        )
        lat, lon, keys = _points(300, lon=-0.852)
        settings = SpatialSettings(boundaries=districts)
        _, new_lon, report = sp.displace(
            lat, lon, [False] * 300, keys, seed=SEED, settings=settings
        )
        assert max(new_lon) < -0.85
        assert (report.moved, report.blanked, report.outside) == (300, 0, 0)
        free = sp.displace(lat, lon, [False] * 300, keys, seed=SEED)
        assert max(free[1]) > -0.85  # without boundaries some cross it

    def test_a_point_that_cannot_stay_is_blanked_and_one_outside_moves_freely(self):
        tiny = json.dumps(_square(-0.8501, 9.3999, -0.8499, 9.4001, "plot"))
        settings = SpatialSettings(boundaries=tiny, min_km=1.0)
        new_lat, _, report = sp.displace(
            [9.4, 5.0],
            [-0.85, 5.0],
            [False] * 2,
            ["in", "out"],
            seed=SEED,
            settings=settings,
        )
        assert new_lat[0] is None and new_lat[1] is not None
        assert (report.blanked, report.outside, report.moved) == (1, 1, 1)

    def test_a_point_on_an_edge_belongs_to_a_unit(self):
        district = json.dumps(_square(-1.0, 9.0, -0.85, 10.0, "west"))
        settings = SpatialSettings(boundaries=district)
        _, new_lon, report = sp.displace(
            [9.4] * 50,
            [-0.85] * 50,
            [False] * 50,
            range(50),
            seed=SEED,
            settings=settings,
        )
        assert report.outside == 0 and max(new_lon) <= -0.85

    def test_boundaries_that_are_not_polygons_are_refused(self):
        with pytest.raises(ValueError, match="GeoJSON"):
            sp.check_settings(SpatialSettings(boundaries="not json"))
        point = json.dumps({"type": "Point", "coordinates": [0, 0]})
        with pytest.raises(ValueError, match="no polygons"):
            sp.check_settings(SpatialSettings(boundaries=point))


class TestAggregate:
    def test_points_of_a_cell_share_its_centre(self):
        lat, lon = sp.aggregate(
            [9.401, 9.402, 9.9, None], [-0.851, -0.852, -0.85, 1.0], 5
        )
        assert (lat[0], lon[0]) == (lat[1], lon[1])
        assert (lat[2], lon[2]) != (lat[0], lon[0])
        assert lat[3] is None and lon[3] is None
        assert sp.distance_km(9.401, -0.851, lat[0], lon[0]) < 5

    def test_cells_stop_at_the_poles_and_the_date_line(self):
        lat, lon = sp.aggregate([89.99, -89.99, 0.0], [10.0, 10.0, 179.999], 500)
        assert all(-90 <= value <= 90 for value in lat)
        assert all(-180 <= value <= 180 for value in lon)


class TestTables:
    DATA = pl.DataFrame(
        {
            "KEY": ["k1", "k2", "k3"],
            "lat": [9.4, 9.41, None],
            "lon": ["-0.85", "-0.86", "-0.87"],
            "area": ["1", "2", "2"],
        }
    )
    SETTINGS = SpatialSettings(
        "lat", "lon", sp.DISPLACE, urban_column="area", urban_values=("1",)
    )

    def test_apply_moves_the_same_record_alike_in_every_table(self):
        out, report = sp.apply(self.DATA, self.SETTINGS, SEED, "KEY")
        assert (report.moved, report.missing) == (2, 1)
        assert out["lat"][2] is None and out["lon"][2] is None
        assert out.schema["lon"] == pl.Float64
        assert sp.distance_km(9.4, -0.85, out["lat"][0], out["lon"][0]) <= 2.001
        later = self.DATA.filter(pl.col("KEY") != "k1").rename({"lat": "gps_lat"})
        renamed = self.SETTINGS.for_columns(later.columns, {"lat": "gps_lat"})
        other, _ = sp.apply(later, renamed, SEED, "KEY")
        assert other["gps_lat"][0] == out["lat"][1]

    def test_apply_blanks_half_a_point_and_leaves_other_tables_alone(self):
        half, report = sp.apply(self.DATA.drop("lon"), self.SETTINGS, SEED, "KEY")
        assert half["lat"].to_list() == [None] * 3
        assert report.moved == 0
        df = self.DATA.drop("lat", "lon")
        assert sp.apply(df, self.SETTINGS, SEED, "KEY")[0].equals(df)
        assert sp.apply(self.DATA, SpatialSettings(), SEED)[0].equals(self.DATA)

    def test_aggregate_through_apply(self):
        settings = SpatialSettings("lat", "lon", sp.AGGREGATE, grid_km=50)
        out, report = sp.apply(self.DATA, settings, SEED)
        assert out["lat"][0] == out["lat"][1]
        assert (report.points, report.missing) == (3, 1)
        assert "50 km grid" in settings.describe()

    def test_settings_round_trip_and_checks(self):
        assert sp.load_settings(PROJECT, "hh") == SpatialSettings()
        sp.save_settings(PROJECT, "hh", self.SETTINGS)
        assert sp.load_settings(PROJECT, "hh") == self.SETTINGS
        assert self.SETTINGS.columns == ("lat", "lon")
        assert "2 km (urban) or 5 km" in self.SETTINGS.describe()
        sp.delete_settings(PROJECT, "hh")
        assert not sp.load_settings(PROJECT, "hh").active
        for bad, message in [
            (SpatialSettings(method="blur", latitude="a", longitude="b"), "Unknown"),
            (SpatialSettings(method=sp.DISPLACE), "latitude"),
            (SpatialSettings("gps", "gps", sp.DISPLACE), "two different"),
            (SpatialSettings(urban_km=0), "above 0"),
            (SpatialSettings(min_km=3), "minimum"),
            (SpatialSettings(rural_far_share=2), "share"),
        ]:
            with pytest.raises(ValueError, match=message):
                sp.save_settings(PROJECT, "hh", bad)
