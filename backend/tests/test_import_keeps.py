"""What importing an area again keeps: joined pieces, whole lines, and other names."""

import pytest
from geoalchemy2.shape import from_shape, to_shape
from shapely.geometry import LineString, box
from sqlmodel import select

from app.models.models import CanonicalRoute
from app.services import osm
from app.services.osm_lines import named_trails


def points(line):
    return [{"lon": lon, "lat": lat} for lon, lat in line]


def way(id, name, line):
    tags = {"name": name, "highway": "path"}
    return {"type": "way", "id": id, "tags": tags, "geometry": points(line)}


# 0.01 degrees of longitude is 715 m here, and of latitude 1112 m
WEST = [(6.0, 50.0), (6.01, 50.0)]


@pytest.mark.parametrize(
    "gap, count",
    [(0.0012, 1), (0.0016, 2)],  # 86 m, which counts as a gap of the map, and 115 m
)
def test_pieces_of_one_name_go_together_across_a_small_gap(gap, count):
    east = [(6.01 + gap, 50.0), (6.02 + gap, 50.0)]
    ways = [way(7, "Blackhawk Trail", WEST), way(8, "Blackhawk Trail", east)]
    found = named_trails(ways, [])
    assert len(found) == count
    assert found[0]["id"] == -7
    if count == 1:
        assert [member["ref"] for member in found[0]["members"]] == [7, 8]


def test_pieces_beside_each_other_stay_apart():
    beside = [(x, 50.0011) for x, _ in WEST]
    ways = [way(7, "Blackhawk Trail", WEST), way(8, "Blackhawk Trail", beside)]
    assert len(named_trails(ways, [])) == 2


@pytest.fixture
def creek(session):
    """A trail from the import of two areas, whose border is at 50.02."""

    def load(line, read=None):
        run = osm.ImportRun(read=read)
        elements = named_trails([way(7, "Slough Creek Trail", line)], [])
        osm.import_trails(elements, None, session, run=run)
        query = select(CanonicalRoute).execution_options(populate_existing=True)
        (trail,) = session.exec(query).all()
        return to_shape(trail.geometry).bounds[3], run

    return load


WHOLE = [(6.0, 50.0), (6.0, 50.01), (6.0, 50.02), (6.0, 50.03), (6.0, 50.04)]
SOUTH = box(5.9, 49.9, 6.1, 50.02)


def test_a_trail_is_not_cut_where_the_area_ends(creek):
    assert creek(WHOLE)[0] == 50.04
    north, run = creek(WHOLE[:3], SOUTH)
    assert north == 50.04
    assert len(run.unchanged) == 1


def test_two_areas_with_another_half_keep_the_longer_one(creek):
    """Or each import would bring back its own."""
    assert creek(WHOLE)[0] == 50.04
    other_half = [(6.0, 49.995), *WHOLE[:3]]
    assert creek(other_half, SOUTH)[0] == 50.04


def test_a_trail_grows_with_the_area_next_door(creek):
    assert creek(WHOLE[:3], SOUTH)[0] == 50.02
    assert creek(WHOLE, box(5.9, 50.02, 6.1, 50.1))[0] == 50.04


def test_a_trail_that_is_shorter_on_the_map_gets_shorter(creek):
    """The map has all of it: nothing was cut."""
    assert creek(WHOLE)[0] == 50.04
    assert creek(WHOLE[:3], box(5.9, 49.9, 6.1, 50.1))[0] == 50.02
    # Nor is the rest of it past the edge, if only a little of our line was
    creek(WHOLE)
    assert creek(WHOLE[:3], box(5.9, 49.9, 6.1, 50.038))[0] == 50.02


def test_a_trail_that_moved_follows_the_map(creek):
    creek(WHOLE)
    moved = [(6.01, lat) for _, lat in WHOLE[:3]]
    assert creek(moved, SOUTH)[0] == 50.02


def test_other_names_stay(session):
    elements = named_trails([way(7, "Ridge Loop", WHOLE)], [])
    osm.import_trails(elements, None, session)
    trail = session.exec(select(CanonicalRoute)).one()
    trail.aliases = "Ridge Loop Trail\nThe View"
    session.commit()
    elements[0]["tags"] = {**elements[0]["tags"], "alt_name": "High Loop;The View"}
    for _ in range(2):
        osm.import_trails(elements, None, session)
        session.refresh(trail)
        assert trail.aliases == "High Loop\nThe View\nRidge Loop Trail"


def test_a_piece_of_a_trail_is_no_new_trail(session):
    """The rest of it can be mapped as a road since, which isn't read."""
    osm.import_trails(
        named_trails([way(7, "Coast Ridge Road", WHOLE)], []), None, session
    )
    piece = named_trails([way(9, "Coast Ridge Road", WHOLE[:3])], [])
    osm.import_trails(piece, None, session)
    trail = session.exec(select(CanonicalRoute)).one()
    assert trail.osm_id == -7
    assert to_shape(trail.geometry).bounds[3] == 50.04
    # One that only starts on it is another
    spur = [*WHOLE[:2], (6.01, 50.01), (6.02, 50.01)]
    osm.import_trails(
        named_trails([way(9, "Coast Ridge Road", spur)], []), None, session
    )
    assert len(session.exec(select(CanonicalRoute)).all()) == 2


def test_a_joined_loop_stays_while_its_halves_are_mapped(session):
    """Both halves have the same ends, so their paths alone don't say how to go on."""
    left = [(6.0, 50.0), (5.99, 50.01), (6.0, 50.02)]
    right = [(6.0, 50.0), (6.01, 50.01), (6.0, 50.02)]
    osm.import_trails(named_trails([way(7, "Church Rocks", left)], []), None, session)
    trail = session.exec(select(CanonicalRoute)).one()
    trail.geometry = from_shape(LineString([*left, *right[::-1][1:]]), 4326)
    trail.length_m = 2 * trail.length_m
    session.commit()

    def again(ways):
        elements = [e for w in ways for e in named_trails([w], [])]
        osm.import_trails(elements, None, session)
        session.expire_all()
        query = select(CanonicalRoute).where(CanonicalRoute.osm_id == -7)
        return len(to_shape(session.exec(query).one().geometry).coords)

    halves = [way(7, "Church Rocks", left), way(8, "Church Rocks Trail", right)]
    assert again(halves) == 5
    # The other half is gone from the map
    assert again(halves[:1]) == 3


def test_a_path_with_another_number_isnt_a_piece_of_a_trail(session):
    left = [(6.0, 50.0), (5.99, 50.01), (6.0, 50.02)]
    right = [(6.0, 50.0), (6.01, 50.01), (6.0, 50.02)]
    first = way(7, "Creek Trail #1", left)
    osm.import_trails(named_trails([first], []), None, session)
    trail = session.exec(select(CanonicalRoute)).one()
    trail.geometry = from_shape(LineString([*left, *right[::-1][1:]]), 4326)
    trail.length_m = 2 * trail.length_m
    session.commit()

    ways = [first, way(8, "Creek Trail #2", right)]
    elements = [e for w in ways for e in named_trails([w], [])]
    osm.import_trails(elements, None, session)
    session.expire_all()
    query = select(CanonicalRoute).where(CanonicalRoute.osm_id == -7)
    assert len(to_shape(session.exec(query).one().geometry).coords) == 3


def test_a_piece_brings_its_other_names(session):
    whole = named_trails([way(7, "Coast Ridge Road", WHOLE)], [])
    osm.import_trails(whole, None, session)
    piece = named_trails([way(9, "Coast Ridge Road", WHOLE[:3])], [])
    piece[0]["tags"] = {**piece[0]["tags"], "alt_name": "Old Coast Road"}
    osm.import_trails(piece, None, session)
    trail = session.exec(select(CanonicalRoute)).one()
    assert trail.aliases == "Old Coast Road"
