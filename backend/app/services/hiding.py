"""Hiding trails that few people would hike. See CanonicalRoute.is_inactive."""

from collections import defaultdict
from collections.abc import Callable
from typing import Any, Dict, Iterator, Optional

from geoalchemy2.shape import to_shape
from shapely.geometry import LineString, Point
from sqlalchemy.orm import defer
from sqlmodel import Session, or_, select

from app.models.models import (
    Activity,
    Bookmark,
    CanonicalRoute,
    OfficialTrail,
    UserRouteRating,
)
from app.services import osm_files
from app.services.osm_lines import named_trails
from app.services.trail_names import without_via
from app.services.trail_rules import (
    MOST_OF_TRAIL,
    is_numbered_or_campsite,
    why_left_out,
    why_not_a_walk,
)

# Degrees. A trail's own points are in the line of each other way to it, but for rounding
SAME_PLACE = 1e-4


def is_liked(route: CanonicalRoute, session: Session) -> bool:
    """
    Whether somebody hiked, rated or saved a trail or a part of it, or it is known
    elsewhere.
    """
    if route.images or route.article_views or route.description_source:
        return True
    return is_used(route, session)


def is_used(route: CanonicalRoute, session: Session) -> bool:
    """Whether somebody hiked, rated or saved a trail or a part of it."""
    whole_or_part = select(CanonicalRoute.id).where(
        or_(CanonicalRoute.id == route.id, CanonicalRoute.parent_id == route.id)
    )
    return any(
        session.exec(select(column).where(column.in_(whole_or_part)).limit(1)).first()
        for column in (
            Activity.canonical_route_id,
            UserRouteRating.canonical_route_id,
            Bookmark.canonical_route_id,
        )
    )


def may_hide(route: CanonicalRoute, unless_liked: bool, session: Session) -> bool:
    """Not if it is hidden already, or somebody said that it is fine."""
    if route.is_inactive is not None:
        return False
    return not (unless_liked and is_liked(route, session))


def _name(route: CanonicalRoute) -> str:
    """As imports compare names."""
    return without_via(route.map_name or route.name).strip().casefold()


def _other_ways_to(route: CanonicalRoute, copies: list) -> Iterator[CanonicalRoute]:
    """The same trail from other starts, which the map has no entry for."""
    line = to_shape(route.geometry)
    ends = [Point(line.coords[0]), Point(line.coords[-1])]
    for copy in copies:
        other = to_shape(copy.geometry)
        if copy.area != route.area or all(
            other.distance(end) >= SAME_PLACE for end in ends
        ):
            continue
        apart = line.difference(other.buffer(SAME_PLACE)).length
        if apart <= MOST_OF_TRAIL * line.length:
            yield copy


# Why a trail is hidden, if it is, given the ids of the ways that hiking routes use
Rule = Callable[[Dict[str, Any], set], Optional[str]]


def bikes_and_skis(session: Session) -> list[tuple[CanonicalRoute, str]]:
    """
    The shown trails that an import would hide now, and why, by the downloaded maps. Each
    with the other ways to it.
    """
    return _by_the_maps(session, lambda name: True, lambda e, _: why_not_a_walk(e))


def roads_and_networks(session: Session) -> list[tuple[CanonicalRoute, str]]:
    """
    The shown trails that an import would leave out now: roads that only have a number,
    the ways to campsites, and the routes that are every path of a park. Roads with a name
    aren't among them, since people do hike some of those.
    """
    return _by_the_maps(
        session, is_numbered_or_campsite, why_left_out, mapped_hikes=True
    )


def _runs_along(route: CanonicalRoute, way: Dict[str, Any]) -> bool:
    """Whether a trail goes along most of a way."""
    points = [(p["lon"], p["lat"]) for p in way.get("geometry", []) if p]
    if len(points) < 2:
        return False
    line = LineString(points)
    apart = line.difference(to_shape(route.geometry).buffer(SAME_PLACE)).length
    return apart <= MOST_OF_TRAIL * line.length


def _by_the_maps(
    session: Session,
    is_wanted: Callable[[str], bool],
    rule: Rule,
    mapped_hikes: bool = False,
) -> list[tuple[CanonicalRoute, str]]:
    """
    Trails put together from paths, or from one, by a rule, whose name `is_wanted`. Also
    the ways to those hidden already, which an import that hides a trail leaves as they
    are. `mapped_hikes` also looks at the hiking routes somebody mapped.
    """
    routes = session.exec(
        select(CanonicalRoute).where(
            CanonicalRoute.parent_id.is_(None),
            or_(
                CanonicalRoute.is_inactive.is_(None),
                CanonicalRoute.is_inactive.is_(True)
                & CanonicalRoute.osm_id.is_not(None),
            ),
        )
        # All lines at once take too much memory. Few are needed
        .options(defer(CanonicalRoute.geometry))
    ).all()
    official = set(session.exec(select(OfficialTrail.route_id)).all())
    by_id: Dict[int, CanonicalRoute] = {}
    copies: Dict[str, list] = defaultdict(list)
    # Whatever their names, as a network of paths can be called anything
    numbered = {route.osm_id: route for route in routes if (route.osm_id or 0) > 0}
    for route in routes:
        if route.osm_id is not None:
            if is_wanted(_name(route)):
                by_id[route.osm_id] = route
        elif route.id not in official:
            copies[_name(route)].append(route)
    # Paths of one name, and single paths. A positive number can also be a route's
    names = {_name(route) for route in by_id.values()}
    found: Dict[int, tuple[CanonicalRoute, str]] = {}
    walks: set[int] = set()
    for map_file in sorted(osm_files.MAPS.glob(f"*{osm_files.MAP_SUFFIX}")):
        ways, relations = osm_files.paths_named(map_file, names)
        on_routes = osm_files.hiking_way_ids(map_file)
        for way in ways:
            route = by_id.get(way["id"])
            if not route or route.id in found:
                continue
            if _name(route) != way["tags"]["name"].strip().casefold():
                continue
            # A hiking route can have the same number as a way somewhere else
            if not _runs_along(route, way):
                continue
            why = rule(way, on_routes)
            if why and (route.is_inactive or not is_liked(route, session)):
                found[route.id] = (route, why)
        for trail in named_trails(ways, relations):
            why = rule(trail, on_routes)
            # Its number changes when a path is added that has a lower one
            for way in trail["members"]:
                route = by_id.get(-way["ref"])
                if route and not why:
                    walks.add(route.id)
                elif route and route.id not in found:
                    if route.is_inactive or not is_liked(route, session):
                        found[route.id] = (route, why)
    # Two files each have a part of a trail that crosses a border
    found = {id: hidden for id, hidden in found.items() if id not in walks}
    if mapped_hikes:
        for map_file in sorted(osm_files.MAPS.glob(f"*{osm_files.MAP_SUFFIX}")):
            for element in osm_files.hiking_routes(map_file):
                route = numbered.get(element["id"])
                # Its number can also be that of the way a trail was imported from
                if not route or not any(
                    _runs_along(route, member)
                    for member in element["members"]
                    if member["type"] == "way"
                ):
                    continue
                why = why_not_a_walk(element)
                if why and (route.is_inactive or not is_liked(route, session)):
                    found[route.id] = (route, why)
    for route, why in list(found.values()):
        for copy in _other_ways_to(route, copies[_name(route)]):
            if not is_liked(copy, session):
                found[copy.id] = (copy, why)
    return [(route, why) for route, why in found.values() if not route.is_inactive]
