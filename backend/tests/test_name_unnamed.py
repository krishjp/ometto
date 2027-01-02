from pathlib import Path

import pytest
from geoalchemy2.shape import from_shape
from shapely.geometry import LineString

from app import name_unnamed as module
from app.models.models import CanonicalRoute
from app.services.place_hikes import Goal

FALLS = Goal("Quiet Falls", "waterfall", (10.001, 47.010))


def trail(session, name, lon=10.001, south=47.000, north=47.010):
    route = CanonicalRoute(
        name=name,
        geometry=from_shape(LineString([(lon, south), (lon, north)]), srid=4326),
        length_m=(north - south) * 111_000,
    )
    session.add(route)
    session.flush()
    return route


@pytest.fixture(autouse=True)
def places(monkeypatch):
    monkeypatch.setattr(module, "find_map", lambda bbox: Path("map"))
    monkeypatch.setattr(module, "_goals", lambda map_file: [FALLS])


def test_one_reaching_a_place_is_named_after_it(session):
    route = trail(session, "Unnamed Trail 5")
    assert module.name_unnamed(session)["named"] >= 1
    assert (route.name, route.map_name) == ("Quiet Falls Trail", "Unnamed Trail 5")
    assert route.is_inactive is None


def test_one_reaching_nothing_is_hidden(session):
    route = trail(session, "Unnamed Trail 6", lon=10.5)
    module.name_unnamed(session)
    assert route.is_inactive is True
    assert route.name == "Unnamed Trail 6"


def test_only_the_longest_takes_the_name(session):
    short = trail(session, "Unnamed Trail 7", south=47.008)
    long = trail(session, "Unnamed Trail 8")
    module.name_unnamed(session)
    assert long.name == "Quiet Falls Trail"
    assert short.is_inactive is True


def test_named_and_fine_trails_are_left(session):
    named = trail(session, "Creek Path", lon=10.5)
    fine = trail(session, "Unnamed Trail 9", lon=10.5)
    fine.is_inactive = False
    session.add(fine)
    module.name_unnamed(session)
    assert named.is_inactive is None
    assert fine.is_inactive is False


def test_a_dry_run_changes_nothing(session):
    route = trail(session, "Unnamed Trail 10")
    module.name_unnamed(session, dry_run=True)
    assert (route.name, route.is_inactive) == ("Unnamed Trail 10", None)


def test_photos_alone_dont_keep_one_shown(session):
    route = trail(session, "unnamed trail", lon=10.5)
    route.images = ["https://example.com/a.jpg"]
    session.add(route)
    module.name_unnamed(session)
    assert route.is_inactive is True


def test_two_places_of_one_name_and_rank(session, monkeypatch):
    twins = [FALLS, Goal("Quiet Falls", "waterfall", (10.001, 47.005))]
    monkeypatch.setattr(module, "_goals", lambda map_file: twins)
    trail(session, "Unnamed Trail 11")
    assert module.name_unnamed(session, dry_run=True)["named"] == 1


def test_a_place_is_reached_as_far_north_as_alaska(session, monkeypatch):
    # 85 m east of the trail
    place = Goal("Far Falls", "waterfall", (10.0021, 69.0))
    monkeypatch.setattr(module, "_goals", lambda map_file: [place])
    route = trail(session, "Unnamed Trail 12", south=68.99, north=69.01)
    route.geometry = from_shape(LineString([(9.99988, 68.99), (9.99988, 69.01)]), 4326)
    module.name_unnamed(session)
    assert route.name == "Far Falls Trail"
