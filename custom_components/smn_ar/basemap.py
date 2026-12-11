"""Our own dark map ("Grafito"), drawn from vector data instead of fetched tiles.

The Radar draws it in two layers: the base under the clouds (outside
Argentina, its land, lakes and rivers) and the reference over them
(department and province lines, main roads), so the Circunvalación and the
departments stay visible through any cloud. The colors are picked to stay
out of the cloud palette's way: neutral grays and a warm sand for the
roads, against the clouds' cyan, green, yellow and reds.

The Radar's roads and water are OpenStreetMap's, from the Overpass API:
asked once per location and kept in Home Assistant's storage (see
camera.py), never per refresh. The country avisos map uses Natural Earth
instead (bundled, data/sudamerica_ne.json): at that scale it's all it
needs.
"""
from __future__ import annotations

import asyncio
import functools
import json
import logging
import math
import os
from typing import Any, Callable

import aiohttp
import async_timeout

from .boundaries import _load_departments, get_all_province_rings, get_country_rings

_LOGGER = logging.getLogger(__name__)

_NE_PATH = os.path.join(os.path.dirname(__file__), "data", "sudamerica_ne.json")

# Grafito.
LAND = (44, 46, 50)
OUTSIDE = (30, 31, 34)
OCEAN = (16, 26, 40)
NEIGHBORS = (36, 37, 41)  # the avisos map's other countries
WATER = (36, 60, 88)
RIVER = (62, 96, 134)
DEPARTMENT_LINE = (150, 155, 165, 80)
PROVINCE_LINE = (220, 222, 228, 190)
ROAD = (222, 196, 140)
# Width (at the 1280-px Radar) and opacity by OSM highway class.
_ROAD_STYLE = {"motorway": (3, 235), "trunk": (2, 200), "primary": (1, 140)}
# The clouds over this dark map: at the satellite views' 0.5 they turn muddy.
CLOUD_OPACITY = 0.75
OSM_ATTRIBUTION = "© OpenStreetMap"

OVERPASS_URL = "https://overpass-api.de/api/interpreter"
_OVERPASS_TIMEOUT = 180
# Simplification tolerance, in degrees: ~70 m, under a third of a Radar pixel.
_SIMPLIFY_DEG = 0.0007
# Lakes smaller than this (km²) are dropped: a few pixels, and many of them.
_MIN_WATER_KM2 = 0.3

ToPx = Callable[[float, float], tuple[float, float]]


# --- OpenStreetMap features (the Radar) --------------------------------------


def _overpass_query(bbox: tuple[float, float, float, float]) -> str:
    south, west, north, east = bbox
    box = f"({south:.3f},{west:.3f},{north:.3f},{east:.3f})"
    return (
        "[out:json][timeout:150];("
        f'way["highway"~"^(motorway|trunk|primary)$"]{box};'
        f'way["natural"="water"]{box};'
        f'relation["natural"="water"]{box};'
        f'way["waterway"="river"]{box};'
        ");out geom qt;"
    )


async def fetch_osm_features(
    session: aiohttp.ClientSession, bbox: tuple[float, float, float, float], user_agent: str
) -> dict[str, Any] | None:
    """Main roads, lakes and rivers in `bbox` (south, west, north, east), or None on failure.

    Simplified and rounded: a few hundred KB to keep, from several MB.
    """
    try:
        async with async_timeout.timeout(_OVERPASS_TIMEOUT):
            resp = await session.post(
                OVERPASS_URL, data={"data": _overpass_query(bbox)}, headers={"User-Agent": user_agent}
            )
            resp.raise_for_status()
            payload = await resp.json(content_type=None)
    except (aiohttp.ClientError, asyncio.TimeoutError, ValueError) as err:
        _LOGGER.warning("No se pudieron bajar las rutas y el agua del mapa desde OpenStreetMap: %s", err)
        return None
    return await asyncio.get_running_loop().run_in_executor(None, parse_osm_elements, payload.get("elements") or [])


def parse_osm_elements(elements: list[dict[str, Any]]) -> dict[str, Any]:
    """Overpass `out geom` elements -> {"roads": [[class, line]], "water": [ring], "rivers": [line]}.

    Lines and rings are [lon, lat] lists.
    """
    roads: list[list[Any]] = []
    water: list[list[list[float]]] = []
    rivers: list[list[list[float]]] = []
    for element in elements:
        tags = element.get("tags") or {}
        if element.get("type") == "way":
            line = _line(element.get("geometry"))
            if len(line) < 2:
                continue
            if tags.get("highway") in _ROAD_STYLE:
                roads.append([tags["highway"], _simplify(line)])
            elif tags.get("waterway") == "river":
                rivers.append(_simplify(line))
            elif tags.get("natural") == "water" and len(line) > 3 and _area_km2(line) >= _MIN_WATER_KM2:
                water.append(_simplify(line))
        elif element.get("type") == "relation" and tags.get("natural") == "water":
            outers = [
                _line(member.get("geometry"))
                for member in element.get("members") or []
                if member.get("role") == "outer"
            ]
            for ring in _stitch([line for line in outers if len(line) > 1]):
                if len(ring) > 3 and _area_km2(ring) >= _MIN_WATER_KM2:
                    water.append(_simplify(ring))
    return {"roads": roads, "water": water, "rivers": rivers}


def _line(geometry: list[dict[str, float]] | None) -> list[list[float]]:
    return [[round(p["lon"], 4), round(p["lat"], 4)] for p in geometry or [] if "lat" in p and "lon" in p]


def _stitch(segments: list[list[list[float]]]) -> list[list[list[float]]]:
    """Join a relation's outer ways, end to end, into rings."""
    rings = []
    segments = list(segments)
    while segments:
        ring = segments.pop(0)
        joined = True
        while joined and ring[0] != ring[-1]:
            joined = False
            for i, segment in enumerate(segments):
                if segment[0] == ring[-1]:
                    ring = ring + segment[1:]
                elif segment[-1] == ring[-1]:
                    ring = ring + segment[::-1][1:]
                elif segment[-1] == ring[0]:
                    ring = segment + ring[1:]
                elif segment[0] == ring[0]:
                    ring = segment[::-1] + ring[1:]
                else:
                    continue
                segments.pop(i)
                joined = True
                break
        rings.append(ring)
    return rings


def _area_km2(ring: list[list[float]]) -> float:
    k = 111.32
    shrink = math.cos(math.radians(ring[0][1]))
    twice = sum(ring[i][0] * ring[i + 1][1] - ring[i + 1][0] * ring[i][1] for i in range(len(ring) - 1))
    return abs(twice) / 2 * k * k * shrink


def _simplify(points: list[list[float]], tolerance: float = _SIMPLIFY_DEG) -> list[list[float]]:
    """Douglas-Peucker, iterative (a long road would overflow the recursion)."""
    if len(points) < 3:
        return points
    keep = [False] * len(points)
    keep[0] = keep[-1] = True
    stack = [(0, len(points) - 1)]
    while stack:
        first, last = stack.pop()
        (x1, y1), (x2, y2) = points[first], points[last]
        dx, dy = x2 - x1, y2 - y1
        length = math.hypot(dx, dy)
        worst, index = 0.0, -1
        for i in range(first + 1, last):
            x, y = points[i]
            if length == 0:
                distance = math.hypot(x - x1, y - y1)
            else:
                distance = abs(dy * (x - x1) - dx * (y - y1)) / length
            if distance > worst:
                worst, index = distance, i
        if worst > tolerance:
            keep[index] = True
            stack.append((first, index))
            stack.append((index, last))
    return [point for point, kept in zip(points, keep) if kept]


# --- Drawing -----------------------------------------------------------------


def _pixels(points: list[Any], to_px: ToPx) -> list[tuple[float, float]]:
    return [to_px(lat, lon) for lon, lat in points]


def _near(points: list[tuple[float, float]], size: tuple[int, int], margin: float = 50) -> bool:
    width, height = size
    xs = [x for x, _ in points]
    ys = [y for _, y in points]
    return max(xs) >= -margin and min(xs) < width + margin and max(ys) >= -margin and min(ys) < height + margin


def _supersampled(size: tuple[int, int], supersample: int, background: tuple[int, ...]) -> tuple[Any, Any]:
    from PIL import Image, ImageDraw

    image = Image.new("RGBA", (size[0] * supersample, size[1] * supersample), background)
    return image, ImageDraw.Draw(image, "RGBA")


def _finish(image: Any, size: tuple[int, int]) -> Any:
    from PIL import Image

    return image if image.size == size else image.resize(size, Image.LANCZOS)


def draw_radar_base(size: int, to_px: ToPx, osm: dict[str, Any] | None, supersample: int = 2) -> Any:
    """The Radar's map under the clouds: outside Argentina, its land, lakes and rivers."""
    ss = supersample
    image, draw = _supersampled((size, size), ss, OUTSIDE + (255,))
    scaled = lambda lat, lon: tuple(v * ss for v in to_px(lat, lon))  # noqa: E731
    for ring in get_country_rings():
        points = _pixels(ring, scaled)
        if len(points) > 2:
            draw.polygon(points, fill=LAND + (255,))
    if osm:
        for line in osm.get("rivers") or []:
            points = _pixels(line, scaled)
            if _near(points, image.size):
                draw.line(points, fill=RIVER + (255,), width=ss)
        for ring in osm.get("water") or []:
            points = _pixels(ring, scaled)
            if len(points) > 2 and _near(points, image.size):
                draw.polygon(points, fill=WATER + (255,))
    return _finish(image, (size, size))


def draw_radar_reference(size: int, to_px: ToPx, osm: dict[str, Any] | None, supersample: int = 2) -> Any:
    """The Radar's lines over the clouds: departments, provinces and main roads."""
    ss = supersample
    image, draw = _supersampled((size, size), ss, (0, 0, 0, 0))
    scaled = lambda lat, lon: tuple(v * ss for v in to_px(lat, lon))  # noqa: E731
    for rings in _load_departments().values():
        for ring in rings:
            points = _pixels(ring, scaled)
            if _near(points, image.size):
                draw.line(points + points[:1], fill=DEPARTMENT_LINE, width=ss)
    for ring in get_all_province_rings():
        points = _pixels(ring, scaled)
        if _near(points, image.size):
            draw.line(points + points[:1], fill=PROVINCE_LINE, width=2 * ss, joint="curve")
    if osm:
        # Minor ones first, so the motorways go on top.
        for kind in ("primary", "trunk", "motorway"):
            width, alpha = _ROAD_STYLE[kind]
            for road_kind, line in osm.get("roads") or []:
                if road_kind != kind:
                    continue
                points = _pixels(line, scaled)
                if _near(points, image.size):
                    draw.line(points, fill=ROAD + (alpha,), width=width * ss, joint="curve")
    return _finish(image, (size, size))


def _in_malvinas(ring: list[list[float]]) -> bool:
    lon = sum(p[0] for p in ring) / len(ring)
    lat = sum(p[1] for p in ring) / len(ring)
    return -61.8 <= lon <= -57.4 and -52.6 <= lat <= -50.8


@functools.lru_cache(maxsize=1)
def _natural_earth() -> dict[str, Any]:
    try:
        with open(_NE_PATH, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        _LOGGER.warning("No se pudieron leer los datos del mapa incluidos (%s)", _NE_PATH)
        return {}


def draw_country_base(size: tuple[int, int], to_px: ToPx, supersample: int = 2) -> Any:
    """The avisos map's background: ocean, neighbors, Argentina, big lakes and rivers."""
    ss = supersample
    image, draw = _supersampled(size, ss, OCEAN + (255,))
    scaled = lambda lat, lon: tuple(v * ss for v in to_px(lat, lon))  # noqa: E731
    data = _natural_earth()
    for ring in data.get("land") or []:
        points = _pixels(ring, scaled)
        if len(points) > 2:
            # The bundled boundaries leave out the Malvinas: Argentina's color too.
            draw.polygon(points, fill=(LAND if _in_malvinas(ring) else NEIGHBORS) + (255,))
    for ring in get_country_rings():
        points = _pixels(ring, scaled)
        if len(points) > 2:
            draw.polygon(points, fill=LAND + (255,))
    for line in data.get("rivers") or []:
        draw.line(_pixels(line, scaled), fill=RIVER + (255,), width=ss, joint="curve")
    for ring in data.get("lakes") or []:
        points = _pixels(ring, scaled)
        if len(points) > 2:
            draw.polygon(points, fill=WATER + (255,))
    return _finish(image, size)
