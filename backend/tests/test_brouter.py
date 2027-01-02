import pytest
import requests
from shapely.geometry import LineString

from app.services import brouter
from app.services.trail_line import TrailLine

LINE = LineString([(-117.65, 34.27), (-117.65, 34.29)])
LENGTH = TrailLine.of(LINE).length


@pytest.fixture
def answers(monkeypatch):
    """What BRouter says: along the line, then its own way between the ends."""
    said = {}

    def length_m(points):
        return said["own"] if len(points) == 2 else said["along"]

    monkeypatch.setattr(brouter, "length_m", length_m)
    monkeypatch.setattr(brouter, "fetch_tiles", lambda points: None)
    return said


def test_agreeing_says_nothing(answers):
    answers.update(along=LENGTH * 1.05, own=LENGTH)
    assert brouter.doubts(LINE, to_place=True) == []


def test_no_way_along_the_line(answers):
    answers.update(along=None)
    assert brouter.doubts(LINE) == ["BRouter finds no way along it"]


def test_another_length_along_the_line(answers):
    answers.update(along=LENGTH * 1.5)
    assert "BRouter walks it as" in brouter.doubts(LINE)[0]


def test_a_longer_way_of_its_own_is_a_doubt_only_for_a_way_to_a_place(answers):
    answers.update(along=LENGTH, own=LENGTH * 1.3)
    assert brouter.doubts(LINE) == []
    assert "check for a shortcut" in brouter.doubts(LINE, to_place=True)[0]


def test_a_shorter_way_of_its_own_is_not(answers):
    answers.update(along=LENGTH, own=LENGTH / 2)
    assert brouter.doubts(LINE, to_place=True) == []


def test_squares_are_named_by_their_south_west_corner():
    assert brouter.tile_names([(-117.65, 34.27), (-68.9, 45.9)]) == {
        "W120_N30",
        "W70_N45",
    }


def test_no_server_is_told_apart_from_no_way(monkeypatch):
    def refused(*args, **kwargs):
        raise requests.ConnectionError

    monkeypatch.setattr(brouter.requests, "get", refused)
    with pytest.raises(brouter.Unreachable):
        brouter.length_m([(0, 0), (1, 1)])


def test_a_server_without_the_square_is_not_a_fault_in_the_line(monkeypatch):
    class Answer:
        status_code = 200
        text = "datafile W120_N30.rd5 not found\n"

    monkeypatch.setattr(brouter.requests, "get", lambda *args, **kwargs: Answer())
    with pytest.raises(brouter.Unreachable):
        brouter.length_m([(0, 0), (1, 1)])


def test_an_opinion_stands_until_the_line_is_redrawn(answers):
    answers.update(along=LENGTH, own=LENGTH)
    kept = brouter.opinion(LINE)
    assert kept["doubts"] == []
    assert brouter.is_current(kept, LINE)
    assert not brouter.is_current(kept, LineString([(-117.65, 34.27), (-117.6, 34.3)]))
    assert not brouter.is_current(None, LINE)


def test_a_failed_request_is_not_no_way(monkeypatch, answers):
    def unanswered(points):
        raise brouter.Unanswered

    monkeypatch.setattr(brouter, "length_m", unanswered)
    assert brouter.doubts(LINE) is None
    assert brouter.opinion(LINE) is None


def test_a_line_too_long_to_ask_about_is_not_checked(answers):
    assert brouter.opinion(LineString([(-117.65, 34.0), (-117.65, 35.0)])) is None


def test_a_way_to_a_place_is_remembered_as_one(answers):
    answers.update(along=LENGTH, own=LENGTH)
    assert brouter.opinion(LINE, to_place=True)["to_place"] is True
