"""
A second opinion on trail lines from BRouter, a router of its own that reads
OpenStreetMap: whether it can walk a line at the length we have it, and for a way to a
place, whether it would rather go a longer way than ours. What it doubts is kept with
the trail, and nothing else changes.

Needs a BRouter server at BROUTER_URL: see scripts/with-brouter.sh.
"""

import hashlib
import math
import uuid
from contextlib import suppress
from typing import Optional

import requests
from shapely.geometry import LineString

from app.core.config import settings
from app.services.osm_files import MAPS
from app.services.trail_line import TrailLine

PROFILE = "hiking-mountain"
TILE_URL = "https://brouter.de/brouter/segments4/{name}.rd5"
TILES = MAPS / "brouter" / "segments4"
HEADERS = {"User-Agent": "OmettoApp/1.0"}
TIMEOUT_SECONDS = 120
# Points along a line that BRouter is made to pass, so that it walks the same way
VIAS = 5
# Lengths this far apart are the same: a share, and metres for short lines
OFF_SHARE = 0.10
OFF_M = 200.0
# Longer lines take it minutes and aren't day hikes
MAX_M = 80_000.0


class Unreachable(Exception):
    """No server at BROUTER_URL, or one without the map squares to answer with."""


class Unanswered(Exception):
    """A request that failed, which says nothing about the line."""


def tile_names(points: list) -> set[str]:
    """The five degree squares that hold these (lon, lat), named as BRouter does."""
    found = set()
    for lon, lat in points:
        x, y = math.floor(lon / 5) * 5, math.floor(lat / 5) * 5
        east = f"E{x}" if x >= 0 else f"W{-x}"
        north = f"N{y}" if y >= 0 else f"S{-y}"
        found.add(f"{east}_{north}")
    return found


def fetch_tiles(points: list) -> None:
    """Downloads the squares that aren't here yet, and says how big each is."""
    for name in sorted(tile_names(points)):
        path = TILES / f"{name}.rd5"
        if path.exists():
            continue
        # Its own name, as another run may be downloading the same file
        part = TILES / f"{name}.{uuid.uuid4().hex}.part"
        try:
            TILES.mkdir(parents=True, exist_ok=True)
            with requests.get(
                TILE_URL.format(name=name),
                headers=HEADERS,
                timeout=TIMEOUT_SECONDS,
                stream=True,
            ) as response:
                response.raise_for_status()
                with part.open("wb") as file:
                    for chunk in response.iter_content(1 << 20):
                        file.write(chunk)
            part.replace(path)
            size = path.stat().st_size / 1_048_576
            print(f"Downloaded BRouter square {name}, {size:.0f} MB", flush=True)
        except (requests.RequestException, OSError) as e:
            with suppress(OSError):
                part.unlink(missing_ok=True)
            print(f"Couldn't download BRouter square {name}: {e}", flush=True)


def length_m(points: list) -> Optional[float]:
    """How far BRouter walks through these (lon, lat). None if it finds no way."""
    try:
        response = requests.get(
            f"{settings.BROUTER_URL}/brouter",
            params={
                "lonlats": "|".join(f"{x:.6f},{y:.6f}" for x, y in points),
                "profile": PROFILE,
                "alternativeidx": 0,
                "format": "geojson",
            },
            timeout=TIMEOUT_SECONDS,
        )
    except requests.ConnectionError as e:
        raise Unreachable(f"no server at {settings.BROUTER_URL}") from e
    except requests.RequestException as e:
        raise Unanswered from e
    # It gives up on a request that takes too long, and says so in its own words
    if response.status_code >= 500 or "watchdog" in response.text:
        raise Unanswered
    # Said of every line, so it would pass for a fault in all of them
    if ".rd5 not found" in response.text:
        raise Unreachable(f"its server says {response.text.strip()[:100]}")
    try:
        return float(response.json()["features"][0]["properties"]["track-length"])
    except (ValueError, KeyError, IndexError, TypeError):
        return None


def _differs(theirs: float, ours: float) -> bool:
    return abs(theirs - ours) > max(OFF_SHARE * ours, OFF_M)


def _miles(metres: float) -> str:
    return f"{metres / 1609.344:.1f} mi"


def doubts(line: LineString, to_place: bool = False) -> Optional[list[str]]:
    """
    What BRouter makes of a line of (lon, lat) differently. `to_place` also asks for its
    own way between the ends, which says something only of a way to a summit or such.
    None for a line that couldn't be asked about.
    """
    ours = TrailLine.of(line).length
    if not ours or ours > MAX_M:
        return None
    points = list(line.coords)
    fetch_tiles(points)
    along = [line.interpolate(i / (VIAS + 1), normalized=True) for i in range(VIAS + 2)]
    try:
        walked = length_m([(p.x, p.y) for p in along])
        own = length_m([points[0], points[-1]]) if to_place else None
    except Unanswered:
        return None
    found = []
    if walked is None:
        found.append("BRouter finds no way along it")
    elif _differs(walked, ours):
        found.append(f"BRouter walks it as {_miles(walked)}, not {_miles(ours)}")
    if own is not None and own > ours and _differs(own, ours):
        found.append(
            f"BRouter goes {_miles(own)} instead of {_miles(ours)}: "
            "check for a shortcut"
        )
    return found


def _line_key(line: LineString) -> str:
    points = ";".join(f"{x:.6f},{y:.6f}" for x, y in line.coords)
    return hashlib.sha256(points.encode()).hexdigest()[:16]


def opinion(line: LineString, to_place: bool = False) -> Optional[dict]:
    """What is kept with a trail, if it could be asked about. See doubts."""
    found = doubts(line, to_place)
    if found is None:
        return None
    kept = {"line": _line_key(line), "doubts": found}
    return {**kept, "to_place": True} if to_place else kept


def is_current(kept: Optional[dict], line: LineString) -> bool:
    """Whether what is kept was said of this line."""
    return bool(kept) and kept.get("line") == _line_key(line)
