"""
Trails the map gives no name are shown only if they reach a peak, waterfall or
viewpoint, and are named after it. The rest are hidden. Their paths can still be
walked by routes to places.

    python -m app.name_unnamed [--bbox 34.2,-117.7,34.35,-117.6] [--dry-run]

Needs the map files of the areas: see app.get_map. Trails in no map file are left.
"""

import argparse
import logging
import math
import re
import sys
from collections import defaultdict
from typing import Optional

import numpy as np
import shapely
from geoalchemy2.shape import to_shape
from sqlmodel import Session, func, select

from app.core.db import engine
from app.models.models import CanonicalRoute
from app.services.hiding import is_used
from app.services.osm_files import find_map
from app.services.place_hikes import Goal, _goals
from app.services.renaming import rename
from app.services.trail_names import UNNAMED
from app.services.trail_line import (
    METERS_PER_DEGREE,
    in_metres,
    metres_per_degree,
)
from app.services.trail_lock import TrailsBusy, changing_trails

# A place this near a trail is reached by it, in metres
AT_M = 90.0
# Which place names a trail that reaches several
RANK = {"peak": 0, "waterfall": 1, "viewpoint": 2}
# A trail of the same name this near is the same hike, in degrees
SAME_NAME_NEAR = 0.05


def _reached(line, goals: list[Goal], tree: shapely.STRtree) -> Optional[Goal]:
    """The place a line of (lon, lat) reaches, if any."""
    latitude = line.coords[0][1]
    flat = in_metres(line, latitude)
    # Generous in degrees, then measured in metres
    reach = AT_M * 2 / (METERS_PER_DEGREE * math.cos(math.radians(latitude)))
    near = tree.query(line, "dwithin", distance=reach)
    found = []
    for i in near:
        goal = goals[i]
        away = flat.distance(
            shapely.Point(np.array(goal.at) * metres_per_degree(latitude))
        )
        if away <= AT_M:
            found.append((RANK.get(goal.kind, 3), away, goal.name, goal))
    # Places themselves don't sort
    return min(found, key=lambda f: f[:3])[3] if found else None


def _has_one(name: str, goal: Goal, session: Session) -> bool:
    return bool(
        session.exec(
            select(CanonicalRoute.id)
            .where(
                CanonicalRoute.parent_id.is_(None),
                CanonicalRoute.is_inactive.is_not(True),
                func.lower(CanonicalRoute.name) == name.lower(),
                func.ST_DWithin(
                    CanonicalRoute.geometry,
                    func.ST_SetSRID(func.ST_MakePoint(*goal.at), 4326),
                    SAME_NAME_NEAR,
                ),
            )
            .limit(1)
        ).first()
    )


def name_unnamed(
    session: Session, bbox: Optional[str] = None, dry_run: bool = False
) -> dict[str, int]:
    """How many were named, hidden, or left as they are."""
    query = select(CanonicalRoute).where(
        CanonicalRoute.parent_id.is_(None),
        CanonicalRoute.is_inactive.is_(None),
        CanonicalRoute.name.op("~")(UNNAMED),
    )
    if bbox:
        south, west, north, east = (float(value) for value in bbox.split(","))
        query = query.where(
            func.ST_Intersects(
                CanonicalRoute.geometry,
                func.ST_MakeEnvelope(west, south, east, north, 4326),
            )
        )
    by_map = defaultdict(list)
    counts = {"named": 0, "hidden": 0, "left": 0}
    # Given in this run, which a dry run has nowhere else to look up
    given: list[tuple[str, tuple]] = []
    for route in session.exec(query.order_by(CanonicalRoute.id)).all():
        line = to_shape(route.geometry)
        west, south, east, north = line.bounds
        map_file = find_map(f"{south},{west},{north},{east}")
        if map_file:
            by_map[map_file].append((route, line))
        else:
            counts["left"] += 1
    for map_file, trails in sorted(by_map.items()):
        goals = _goals(map_file)
        tree = shapely.STRtree([shapely.Point(goal.at) for goal in goals])
        reaching = defaultdict(list)
        places = {}
        hide = []
        for route, line in trails:
            goal = _reached(line, goals, tree) if goals else None
            if goal:
                places[goal.name, goal.at] = goal
                reaching[goal.name, goal.at].append(route)
            else:
                hide.append(route)
        for key, routes in reaching.items():
            goal = places[key]
            name = goal.name if re.search(r"\btrail\b", goal.name, re.I) else None
            name = name or f"{goal.name} Trail"
            # One of a name: the longest, unless a trail is called that already
            routes.sort(key=lambda route: -(route.length_m or 0))
            taken = any(
                other == name and math.dist(at, goal.at) <= SAME_NAME_NEAR
                for other, at in given
            )
            if not taken and not _has_one(name, goal, session):
                route = routes.pop(0)
                counts["named"] += 1
                given.append((name, goal.at))
                print(f"{route.id} {route.name} -> {name}", flush=True)
                if not dry_run:
                    # Its sections follow, and imports keep the new name
                    rename(route, name, session)
                    session.add(route)
                    session.flush()
            hide += routes
        for route in hide:
            # Not one somebody hiked, rated or saved. Its photos alone don't count,
            # as those are of the area
            if is_used(route, session):
                counts["left"] += 1
                continue
            counts["hidden"] += 1
            if not dry_run:
                route.is_inactive = True
                session.add(route)
        if not dry_run:
            session.flush()
    if not dry_run:
        session.commit()
    return counts


def main() -> None:
    logging.basicConfig(level=logging.ERROR)
    parser = argparse.ArgumentParser(description="Name or hide unnamed trails.")
    parser.add_argument("--bbox", help="south,west,north,east; all if left out")
    parser.add_argument("--dry-run", action="store_true", help="Only say what would")
    args = parser.parse_args()
    if args.dry_run:  # Reads only, so it needn't wait for an import
        with Session(engine) as session:
            counts = name_unnamed(session, args.bbox, dry_run=True)
    else:
        try:
            with changing_trails() as connection, Session(connection) as session:
                counts = name_unnamed(session, args.bbox)
        except TrailsBusy as e:
            sys.exit(str(e))
    print(
        f"Unnamed trails {'would be ' if args.dry_run else ''}"
        f"named {counts['named']}, hidden {counts['hidden']}, left {counts['left']}"
    )


if __name__ == "__main__":
    main()
