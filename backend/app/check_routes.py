"""
Asks BRouter, a second router, about trails it hasn't seen, and keeps what it doubts
with each trail in second_opinion. Changes nothing else.

    python -m app.check_routes --bbox 34.2,-117.7,34.35,-117.6 [--again] [--dry-run]

Needs BROUTER_URL: run it through scripts/with-brouter.sh. Imports do this themselves.
"""

import argparse
import sys

from geoalchemy2.shape import to_shape
from sqlmodel import Session, func, select

from app.core.config import settings
from app.core.db import engine
from app.models.models import CanonicalRoute
from app.services import brouter

# Saved as it goes, so that a run that stops keeps what it found
SAVE_EVERY = 50


def check_routes(
    session: Session, bbox: str, again: bool = False, dry_run: bool = False
) -> tuple[int, int]:
    """How many trails in the box were checked, and how many BRouter doubts."""
    south, west, north, east = (float(value) for value in bbox.split(","))
    ids = session.exec(
        select(CanonicalRoute.id)
        .where(
            CanonicalRoute.parent_id.is_(None),
            func.ST_Intersects(
                CanonicalRoute.geometry,
                func.ST_MakeEnvelope(west, south, east, north, 4326),
            ),
        )
        .order_by(CanonicalRoute.id)
    ).all()
    checked = doubted = 0
    for route_id in ids:
        trail = session.get(CanonicalRoute, route_id)
        line = to_shape(trail.geometry)
        # Asked again once an import has redrawn it
        if not again and brouter.is_current(trail.second_opinion, line):
            continue
        # A way to a summit or such is compared with BRouter's own way every time
        to_place = bool((trail.second_opinion or {}).get("to_place"))
        opinion = brouter.opinion(line, to_place)
        if opinion is None:
            print(f"{route_id} {trail.name}: not checked", flush=True)
            continue
        checked += 1
        if opinion["doubts"]:
            doubted += 1
            print(
                f"{route_id} {trail.name}: {'; '.join(opinion['doubts'])}", flush=True
            )
        if not dry_run:
            trail.second_opinion = opinion
            session.add(trail)
            if checked % SAVE_EVERY == 0:
                session.commit()
    if not dry_run:
        session.commit()
    return checked, doubted


def main() -> None:
    parser = argparse.ArgumentParser(description="Check trails against BRouter.")
    parser.add_argument("--bbox", required=True, help="south,west,north,east")
    parser.add_argument("--again", action="store_true", help="Also those already asked")
    parser.add_argument("--dry-run", action="store_true", help="Only list them")
    args = parser.parse_args()
    if not settings.BROUTER_URL:
        sys.exit("BROUTER_URL isn't set: run this through scripts/with-brouter.sh")
    try:
        with Session(engine) as session:
            checked, doubted = check_routes(
                session, args.bbox, args.again, args.dry_run
            )
    except brouter.Unreachable as e:
        sys.exit(f"Not checked: {e}")
    print(f"BRouter doubts {doubted} of {checked} trails")


if __name__ == "__main__":
    main()
