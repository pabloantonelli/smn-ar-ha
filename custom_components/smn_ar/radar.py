"""The "Radar" camera: storm clouds around the location, plus the radar tile helpers.

The camera shows the infrared satellite's cold cloud tops, over a faint
white layer with the rest of the clouds, low ones included
(satellite.thin_clouds_layer, clear_ground_levels), for
the last RADAR_ANIMATION_FRAMES 10-min slots, as a small map mosaic around a lat/lon,
with SMN's own active alert zones, town names and a short weather/forecast
caption on top, then up to RADAR_FORECAST_MINUTES of forecast frames (the
latest infrared slid along the clouds' own motion, see infrared_motion).
camera.py encodes the frames like the satellite cameras: a GIF as the
camera image and an MP4 for the dashboard card.

It used to draw the precipitation radar (RainViewer, then SINARAME) too,
but next to the infrared it muddled the map; the radars now only feed the
next-rain nowcast (nowcast.py), which also uses this module's RainViewer
helpers (_fetch_frame_paths, _fetch_tile).

Fetching (fetch_radar_layers) and drawing (render_radar_frames) are split
so a change in the avisos only redraws the frames, without fetching again.
"""
from __future__ import annotations

import asyncio
import functools
import io
import json
import logging
import math
import os
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from collections.abc import Callable, Iterator
from typing import Any

import aiohttp
import async_timeout

_FONT_PATH = os.path.join(os.path.dirname(__file__), "fonts", "DejaVuSans.ttf")
_PLACES_PATH = os.path.join(os.path.dirname(__file__), "data", "ar_localidades.json")

from .boundaries import draw_region_overlay, get_country_rings
from .const import (
    CONDITION_ID_MAP,
    CONDITION_LABELS_ES,
    RADAR_ANIMATION_FRAMES,
    RADAR_TILE_GRID,
    RADAR_TILE_SIZE,
    RADAR_ZOOM,
    RAINVIEWER_INDEX_URL,
)

_LOGGER = logging.getLogger(__name__)


def _deg2tile(lat: float, lon: float, zoom: int) -> tuple[int, int]:
    """Convert lat/lon to slippy-map tile x/y at the given zoom (Web Mercator)."""
    lat_rad = math.radians(lat)
    n = 2.0**zoom
    x = int((lon + 180.0) / 360.0 * n)
    y = int(
        (1.0 - math.log(math.tan(lat_rad) + 1 / math.cos(lat_rad)) / math.pi)
        / 2.0
        * n
    )
    return x, y


def _deg2pixel(lat: float, lon: float, zoom: int) -> tuple[float, float]:
    """Convert lat/lon to fractional world-pixel coordinates at the given zoom."""
    lat_rad = math.radians(lat)
    n = 2.0**zoom
    px = (lon + 180.0) / 360.0 * n * RADAR_TILE_SIZE
    py = (
        (1.0 - math.log(math.tan(lat_rad) + 1 / math.cos(lat_rad)) / math.pi)
        / 2.0
        * n
        * RADAR_TILE_SIZE
    )
    return px, py


def _tile2deg(x: int, y: int, zoom: int) -> tuple[float, float]:
    """Convert slippy-map tile x/y to the lat/lon of its NW corner."""
    n = 2.0**zoom
    lon = x / n * 360.0 - 180.0
    lat_rad = math.atan(math.sinh(math.pi * (1 - 2 * y / n)))
    lat = math.degrees(lat_rad)
    return lat, lon


def _viewport_bounds(
    center_x: int, center_y: int
) -> tuple[float, float, float, float]:
    """Return (min_lat, min_lon, max_lat, max_lon) currently visible on the mosaic."""
    half = RADAR_TILE_GRID // 2
    lat_nw, lon_nw = _tile2deg(center_x - half, center_y - half, RADAR_ZOOM)
    lat_se, lon_se = _tile2deg(center_x + half + 1, center_y + half + 1, RADAR_ZOOM)
    return min(lat_se, lat_nw), min(lon_nw, lon_se), max(lat_se, lat_nw), max(lon_nw, lon_se)


def filter_alerts_in_view(
    alerts: list[dict[str, Any]], center_x: int, center_y: int
) -> list[dict[str, Any]]:
    """Keep only alerts whose zone polygon overlaps the visible map area.

    SMN's own per-location warning/shortterm filtering is a strict
    point-in-polygon test against one exact coordinate, which is often
    empty even when a relevant alert's zone clearly covers the map the
    camera is showing (a station can be textually "in" an affected
    province/city per the zones list without its exact point falling
    inside the drawn polygon). Filtering by viewport overlap instead shows
    anything actually visible on the map, which is what matters for a
    picture — pass in the *nationwide* alerts list, not the per-location one.
    """
    min_lat, min_lon, max_lat, max_lon = _viewport_bounds(center_x, center_y)
    visible = []
    for alert in alerts:
        coordinates = (alert.get("geometry") or {}).get("coordinates") or []
        lats = [lat for ring in coordinates for _, lat in ring]
        lons = [lon for ring in coordinates for lon, _ in ring]
        if not lats or not lons:
            continue
        overlaps = (
            min(lats) <= max_lat
            and max(lats) >= min_lat
            and min(lons) <= max_lon
            and max(lons) >= min_lon
        )
        if overlaps:
            visible.append(alert)
    return visible


def nearby_alerts(
    alerts: list[dict[str, Any]], latitude: float, longitude: float, radius_km: float | None
) -> list[dict[str, Any]]:
    """The alerts within `radius_km` of the point, nearest first (all of them, as given, without a radius)."""
    if radius_km is None:
        return alerts
    from .alert_levels import distance_to_aviso_km

    ranked = []
    for alert in alerts:
        found = distance_to_aviso_km(latitude, longitude, alert)
        if found is not None and found[0] <= radius_km:
            ranked.append((found[0], alert))
    return [alert for _, alert in sorted(ranked, key=lambda item: item[0])]


# The aviso zone, legible over any cloud color: a hatched tint inside, and
# a red line between a white and a dark one (red alone vanishes over the
# red/purple storm tops).
_ALERT_RED = (230, 20, 30)
_ALERT_FILL_ALPHA = 40
_ALERT_HATCH_ALPHA = 110
_ALERT_HATCH_SPACING = 14  # px, at the reference 768-px frame


def _alert_rings_px(
    alerts: list[dict[str, Any]], origin_x: int, origin_y: int
) -> list[list[tuple[float, float]]]:
    rings = []
    for alert in alerts:
        geometry = alert.get("geometry") or {}
        for ring in geometry.get("coordinates") or []:
            points = []
            for lon, lat in ring:
                px, py = _deg2pixel(lat, lon, RADAR_ZOOM)
                points.append((px - origin_x, py - origin_y))
            if len(points) >= 3:
                rings.append(points)
    return rings


def alert_polygons_layer(
    size: int, alerts: list[dict[str, Any]], center_x: int, center_y: int
) -> Any | None:
    """SMN's avisos-a-muy-corto-plazo zones as a transparent `size`-px layer, or None.

    Uses the "geometry" field already returned by warning/shortterm — not an
    external data source, just visualizing data this integration already
    fetches from SMN. The same avisos are on every frame, so it's drawn
    once and composited onto each.
    """
    from PIL import Image, ImageChops, ImageDraw

    half = RADAR_TILE_GRID // 2
    rings = _alert_rings_px(
        alerts, (center_x - half) * RADAR_TILE_SIZE, (center_y - half) * RADAR_TILE_SIZE
    )
    if not rings:
        return None
    scale = size / 768

    # Inside: a light red tint plus dark diagonal hatching (dark reads over
    # the red/purple tops too), clipped to the zones.
    inside = Image.new("L", (size, size), 0)
    inside_draw = ImageDraw.Draw(inside)
    for points in rings:
        inside_draw.polygon(points, fill=255)
    layer = Image.new("RGBA", (size, size), _ALERT_RED + (0,))
    layer.putalpha(inside.point(lambda v: v * _ALERT_FILL_ALPHA // 255))
    lines = Image.new("L", (size, size), 0)
    lines_draw = ImageDraw.Draw(lines)
    spacing = max(8, round(_ALERT_HATCH_SPACING * scale))
    for offset in range(-size, size, spacing):
        lines_draw.line([(offset, size), (offset + size, 0)], fill=_ALERT_HATCH_ALPHA, width=max(2, round(2 * scale)))
    hatch = Image.new("RGBA", (size, size), (20, 20, 20, 0))
    hatch.putalpha(ImageChops.multiply(inside, lines))
    layer.alpha_composite(hatch)

    # The border: dark halo, white, red.
    draw = ImageDraw.Draw(layer, "RGBA")
    for color, width in (((20, 20, 20, 200), 11), ((255, 255, 255, 255), 7), (_ALERT_RED + (255,), 4)):
        for points in rings:
            draw.line(points + [points[0]], fill=color, width=max(2, round(width * scale)), joint="curve")
    for points in rings:
        centroid_x = sum(p[0] for p in points) / len(points)
        centroid_y = sum(p[1] for p in points) / len(points)
        _draw_storm_icon(draw, centroid_x, centroid_y, size=max(22, round(26 * scale)))
    return layer


@functools.lru_cache(maxsize=1)
def _load_places() -> list[tuple[str, float, float, int]]:
    """Argentina's towns (GeoNames, 5000+ inhabitants or provincial capitals), biggest first."""
    try:
        with open(_PLACES_PATH, encoding="utf-8") as f:
            return [tuple(place) for place in json.load(f)["places"]]
    except (OSError, ValueError, KeyError) as err:
        _LOGGER.warning("No se pudieron leer los nombres de localidades (%s): %s", _PLACES_PATH, err)
        return []


def place_labels_layer(
    size: int,
    center_x: int,
    center_y: int,
    reserved: Any | None = None,
    location: tuple[float, float] | None = None,
) -> Any | None:
    """The towns' names as a transparent `size`-px layer, drawn over the clouds.

    Biggest towns first, each one only where it doesn't touch a name
    already placed, nor the panels (`reserved`: an "L" image, non-zero
    where they are), nor the location's pin. White text with a dark
    outline: legible on the gray map and on any cloud color.
    """
    from PIL import Image, ImageDraw, ImageFont

    places = _load_places()
    if not places:
        return None
    half = RADAR_TILE_GRID // 2
    origin_x = (center_x - half) * RADAR_TILE_SIZE
    origin_y = (center_y - half) * RADAR_TILE_SIZE
    scale = size / 768
    sizes = ((500_000, 17), (100_000, 15), (30_000, 13), (0, 11))
    fonts: dict[int, Any] = {}
    layer = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(layer, "RGBA")
    taken: list[tuple[float, float, float, float]] = []
    if location:
        px, py = _deg2pixel(location[0], location[1], RADAR_ZOOM)
        x, y = px - origin_x, py - origin_y
        taken.append((x - 10 * scale, y - 10 * scale, x + 10 * scale, y + 10 * scale))
    margin = 3 * scale
    placed = 0
    for name, lat, lon, population in places:
        px, py = _deg2pixel(lat, lon, RADAR_ZOOM)
        x, y = px - origin_x, py - origin_y
        if not (0 <= x < size and 0 <= y < size):
            continue
        font_size = round(next(pt for minimum, pt in sizes if population >= minimum) * scale)
        if font_size not in fonts:
            try:
                fonts[font_size] = ImageFont.truetype(_FONT_PATH, size=font_size)
            except OSError:
                return None
        font = fonts[font_size]
        dot = max(2.0, 2.5 * scale)
        left, top, right, bottom = draw.textbbox((0, 0), name, font=font, stroke_width=2)
        width, height = right - left, bottom - top
        # The name to the right of the dot; to its left if that's taken.
        for text_x in (x + dot + 3 * scale, x - dot - 3 * scale - width):
            box = (min(text_x, x - dot), y - height / 2, max(text_x + width, x + dot), y + height / 2)
            if box[0] < 0 or box[2] > size or box[1] < 0 or box[3] > size:
                continue
            padded = (box[0] - margin, box[1] - margin, box[2] + margin, box[3] + margin)
            if any(
                padded[0] < t[2] and padded[2] > t[0] and padded[1] < t[3] and padded[3] > t[1]
                for t in taken
            ):
                continue
            if reserved is not None and reserved.crop(tuple(round(v) for v in box)).getbbox():
                continue
            taken.append(box)
            draw.ellipse(
                [(x - dot, y - dot), (x + dot, y + dot)], fill=(255, 255, 255, 255), outline=(20, 20, 20, 255)
            )
            draw.text(
                (text_x - left, y - height / 2 - top),
                name,
                font=font,
                fill=(255, 255, 255, 255),
                stroke_width=2,
                stroke_fill=(20, 20, 20, 255),
            )
            placed += 1
            break
        if placed >= 30:
            break
    return layer if placed else None


def _draw_location_pin(
    frame: Any, latitude: float, longitude: float, center_x: int, center_y: int
) -> None:
    """Mark the exact configured lat/lon with a small pin.

    No label — the forecast panel already shows temperature/condition at
    the top of this frame. Drawn at the *exact* point rather than assumed
    to be the frame's center: the center tile is only an approximation of
    where the configured coordinate actually falls within it.
    """
    from PIL import ImageDraw

    half = RADAR_TILE_GRID // 2
    origin_x = (center_x - half) * RADAR_TILE_SIZE
    origin_y = (center_y - half) * RADAR_TILE_SIZE
    px, py = _deg2pixel(latitude, longitude, RADAR_ZOOM)
    x, y = px - origin_x, py - origin_y

    draw = ImageDraw.Draw(frame, "RGBA")
    scale = frame.width / 768
    radius = max(4.0, 5 * scale)
    halo = radius + max(2.0, 2 * scale)
    draw.ellipse([(x - halo, y - halo), (x + halo, y + halo)], fill=(20, 20, 20, 230))
    draw.ellipse(
        [(x - radius, y - radius), (x + radius, y + radius)],
        fill=(255, 220, 60, 255),
        outline=(255, 255, 255, 255),
        width=max(1, round(scale)),
    )


def _draw_storm_icon(draw: Any, cx: float, cy: float, size: int = 22) -> None:
    """Draw a small storm-cloud-with-lightning marker at (cx, cy)."""
    half = size / 2
    cloud_color = (255, 255, 255, 230)
    outline_color = (60, 60, 60, 230)
    bolt_color = (255, 199, 44, 255)

    # Cloud: three overlapping ellipses + a rounded base.
    draw.ellipse(
        [cx - half, cy - half * 0.2, cx - half * 0.15, cy + half * 0.55],
        fill=cloud_color, outline=outline_color,
    )
    draw.ellipse(
        [cx - half * 0.35, cy - half * 0.75, cx + half * 0.55, cy + half * 0.35],
        fill=cloud_color, outline=outline_color,
    )
    draw.ellipse(
        [cx + half * 0.1, cy - half * 0.35, cx + half, cy + half * 0.55],
        fill=cloud_color, outline=outline_color,
    )

    # Lightning bolt.
    bolt = [
        (cx + half * 0.05, cy - half * 0.05),
        (cx - half * 0.25, cy + half * 0.75),
        (cx - half * 0.05, cy + half * 0.75),
        (cx - half * 0.3, cy + half * 1.35),
        (cx + half * 0.3, cy + half * 0.45),
        (cx + half * 0.05, cy + half * 0.45),
    ]
    draw.polygon(bolt, fill=bolt_color, outline=outline_color)


def _wrap_text(text: str, font: Any, draw: Any, max_width: int) -> list[str]:
    """Word-wrap text to fit max_width, using the given font."""
    words = text.split()
    lines: list[str] = []
    current = ""
    for word in words:
        candidate = f"{current} {word}".strip()
        if draw.textlength(candidate, font=font) <= max_width:
            current = candidate
        else:
            if current:
                lines.append(current)
            current = word
    if current:
        lines.append(current)
    return lines


def _draw_alert_caption(frame: Any, alerts: list[dict[str, Any]], bottom: int = 0) -> None:
    """Draw the SMN aviso's own text (title + validity) as a caption banner.

    `bottom` leaves that many pixels free under it (the timeline bar).

    Same text already shown by the short_term_summary sensor, burned into
    the image itself so it reads like SMN's/other providers' map popups
    without needing to open the entity's attributes.
    """
    from PIL import ImageDraw, ImageFont

    if not alerts:
        return

    alert = alerts[0]
    title = (alert.get("title") or "").strip().rstrip(".").capitalize()
    end_time = None
    end_date = alert.get("end_date")
    if end_date and "T" in end_date:
        end_time = end_date.split("T", 1)[1][:5]

    caption = title
    if end_time:
        caption += f" (válido hasta las {end_time})"

    try:
        # Pillow's ImageFont.load_default() bitmap font lacks glyphs for
        # Spanish accents (á, é, í, ó, ú, ñ) — they render as tofu boxes.
        # DejaVuSans is bundled with this integration specifically for that.
        font = ImageFont.truetype(_FONT_PATH, size=round(15 * frame.width / 768))
    except OSError:
        _LOGGER.warning("No se encontró la tipografía incluida en %s; se usa la de por defecto", _FONT_PATH)
        try:
            font = ImageFont.load_default(size=16)
        except TypeError:
            font = ImageFont.load_default()

    draw = ImageDraw.Draw(frame, "RGBA")
    padding = round(8 * frame.width / 768)
    max_text_width = frame.width - 2 * padding
    lines = _wrap_text(caption, font, draw, max_text_width)

    line_height = font.size + 4 if hasattr(font, "size") else 18
    banner_height = len(lines) * line_height + 2 * padding

    bottom_y = frame.height - bottom
    draw.rectangle(
        [(0, bottom_y - banner_height), (frame.width, bottom_y)],
        fill=(0, 0, 0, 170),
    )
    for i, line in enumerate(lines):
        draw.text(
            (padding, bottom_y - banner_height + padding + i * line_height),
            line,
            font=font,
            fill=(255, 255, 255, 255),
        )


def _condition_label_es(weather: dict[str, Any] | None) -> str | None:
    """Map an SMN weather condition dict to a short Spanish label.

    Reuses CONDITION_ID_MAP (SMN id -> HA condition constant) and then
    CONDITION_LABELS_ES (HA condition constant -> Spanish text) so this
    stays consistent with the weather entity's own condition, without
    depending on HA core's Lokalise-managed translations (unavailable to
    a Pillow-drawn image anyway).
    """
    if not isinstance(weather, dict):
        return None
    ha_condition = CONDITION_ID_MAP.get(weather.get("id"))
    if not ha_condition:
        return None
    return CONDITION_LABELS_ES.get(ha_condition)


_TOWARD_ES = ("el norte", "el noreste", "el este", "el sureste", "el sur", "el suroeste", "el oeste", "el noroeste")


def _draw_top_panel(
    frame: Any,
    current_weather: dict[str, Any] | None,
    headline: str | None,
    motion: Any | None,
) -> int:
    """The top banner; its height.

    First row: the current temperature and sky, and where the clouds are
    heading (an arrow, "nubes hacia el este · 33 km/h"). Second row: the
    Próxima lluvia sensor's title. The hourly chance of rain is on the
    timeline instead.
    """
    from PIL import ImageDraw

    from .satellite import _load_font

    current = []
    temperature = (current_weather or {}).get("temperature")
    if temperature is not None:
        current.append(f"{temperature:.0f}°C")
    condition_label = _condition_label_es((current_weather or {}).get("weather"))
    if condition_label:
        current.append(condition_label)
    if not current and not headline and motion is None:
        return 0

    draw = ImageDraw.Draw(frame, "RGBA")
    width = frame.width
    scale = width / 768
    pad = round(8 * scale)
    big = _load_font(round(20 * scale))
    small = _load_font(round(15 * scale))
    row1 = round(26 * scale)
    row2 = round(20 * scale) if headline else 0
    height = 2 * pad + row1 + (round(4 * scale) + row2 if headline else 0)
    draw.rectangle([(0, 0), (width, height)], fill=(0, 0, 0, 255))

    def centered(text: str, font: Any, x: float, top: float, row: int, fill: tuple) -> None:
        left, t, _, b = draw.textbbox((0, 0), text, font=font)
        draw.text((x - left, top + (row - (b - t)) / 2 - t), text, font=font, fill=fill)

    if current:
        centered(" · ".join(current), big, pad, pad, row1, (255, 255, 255, 255))
    if motion is not None:
        sector = round(motion.toward_deg / 45) % 8
        text = f"nubes hacia {_TOWARD_ES[sector]} · {motion.speed_kmh:.0f} km/h"
        tw = draw.textlength(text, font=small)
        centered(text, small, width - pad - tw, pad, row1, (255, 255, 255, 230))
        # The arrow, pointing where they go.
        r = row1 * 0.42
        cx, cy = width - pad - tw - pad - r, pad + row1 / 2
        dx, dy = math.sin(math.radians(motion.toward_deg)), -math.cos(math.radians(motion.toward_deg))
        tip = (cx + dx * r, cy + dy * r)
        tail = (cx - dx * r, cy - dy * r)
        line_w = max(2, round(2.5 * scale))
        draw.line([tail, tip], fill=_AMBER + (255,), width=line_w)
        head = r * 0.7
        for side in (-1, 1):
            angle = math.atan2(dy, dx) + math.pi + side * 0.5
            draw.line([tip, (tip[0] + head * math.cos(angle), tip[1] + head * math.sin(angle))], fill=_AMBER + (255,), width=line_w)
    if headline:
        centered(headline, small, pad, pad + row1 + round(4 * scale), row2, _AMBER + (255,))
    return height


async def _fetch_frame_paths(
    session: aiohttp.ClientSession,
) -> tuple[str, list[tuple[datetime, str]]]:
    """Return (tile_host, [(UTC time, frame_path), ...]) for the most recent frames, oldest first."""
    async with async_timeout.timeout(10):
        response = await session.get(RAINVIEWER_INDEX_URL)
        response.raise_for_status()
        data = await response.json()

    host = data["host"]
    past = data.get("radar", {}).get("past", [])
    frames = [
        (datetime.fromtimestamp(f["time"], timezone.utc), f["path"])
        for f in past[-RADAR_ANIMATION_FRAMES:]
    ]
    return host, frames


_MAX_CONCURRENT_TILE_FETCHES = 16
_TILE_SEMAPHORE: asyncio.Semaphore | None = None


def _tile_semaphore() -> asyncio.Semaphore:
    """Cap on in-flight radar/basemap tile requests.

    An animation fetches well over a hundred tiles at once; queued in the
    connection pool, their timeout would run out before they were even
    sent (see satellite.py's _tile_semaphore). Separate from that one so
    the radar camera never waits behind a satellite animation.
    """
    global _TILE_SEMAPHORE  # noqa: PLW0603
    if _TILE_SEMAPHORE is None:
        _TILE_SEMAPHORE = asyncio.Semaphore(_MAX_CONCURRENT_TILE_FETCHES)
    return _TILE_SEMAPHORE


async def _fetch_tile(
    session: aiohttp.ClientSession, url: str, headers: dict[str, str] | None = None
):
    """Fetch a single tile image, returning a transparent tile on failure."""
    from PIL import Image

    try:
        async with _tile_semaphore(), async_timeout.timeout(6):
            resp = await session.get(url, headers=headers)
            resp.raise_for_status()
            tile_bytes = await resp.read()
        return Image.open(io.BytesIO(tile_bytes)).convert("RGBA")
    except (aiohttp.ClientError, OSError, asyncio.TimeoutError) as err:
        _LOGGER.debug("No se pudo bajar el mosaico %s: %s", url, err)
        return Image.new("RGBA", (RADAR_TILE_SIZE, RADAR_TILE_SIZE), (0, 0, 0, 0))


@dataclass
class RadarFrame:
    """One animation frame's data, before anything is drawn on it."""

    when: datetime  # UTC
    cloud_tops: Any | None  # infrared raster (see satellite.cold_cloud_tops_layer)


@dataclass
class RadarLayers:
    """Everything fetch_radar_layers downloads for one animation."""

    center_x: int
    center_y: int
    basemap: Any  # the map under the clouds (basemap.draw_radar_base)
    frames: list[RadarFrame]  # oldest first, observed only (the latest is the newest GIBS has)
    # The latest frame's infrared over a wider square, `pad` map pixels
    # more on each side: what slides into view in the forecast frames.
    latest_padded: Any | None = None
    pad: int = 0
    # Each distinct infrared over that wider square, (time, raster), oldest
    # first: what infrared_motion measures.
    padded: list[tuple[datetime, Any]] = field(default_factory=list)
    # Where the clouds on the map are heading, once measured (measure_infrared):
    # the area's motion (the banner's arrow) and each region's, over `padded`.
    motion: Any | None = None
    flow: Any | None = None
    # The map's lines over the clouds (basemap.draw_radar_reference).
    reference: Any | None = None
    # Each pixel of `latest_padded` with a clear sky (satellite.clear_ground_levels):
    # what the low clouds are told from.
    ground: Any | None = None


# Forecast frames: the latest infrared slid along its own motion, up
# to RADAR_FORECAST_MINUTES past it. scripts/backtest_ir_extrapolation.py
# (133 storm situations, Sep-Dec 2026) found it beats leaving the clouds in
# place at every lead, and still useful at 100-120 min.
RADAR_FORECAST_MINUTES = 120
RADAR_FORECAST_STEP_MINUTES = 10
# How far around the map the latest infrared is fetched, so clouds coming
# from outside slide in instead of a clear band. 2 h at 120 km/h: fronts
# here often run at 70-100 km/h, and 120 km emptied the upwind corner
# after about an hour.
_FORECAST_PAD_KM = 240
# Extra slots looked back: GIBS publishes 10-40 min late, and the animation
# keeps RADAR_ANIMATION_FRAMES of the ones that exist.
_LOOKBACK_EXTRA_SLOTS = 5
_IR_ZOOM_STEP = 8  # radar map pixels per GIBS infrared pixel (zoom 9 vs 6)
# The clear ground, by (center_x, center_y, half-hour slot): fetched once
# per half hour, not on every camera refresh.
_GROUND_SLOT_MINUTES = 30
_ground_cache: dict[tuple[int, int, datetime], Any] = {}


async def _fetch_clear_ground(
    session: aiohttp.ClientSession, center_x: int, center_y: int, origin_x: float, origin_y: float, size: int, when: datetime
) -> Any | None:
    """satellite.clear_ground_levels for the padded square at `when`'s time of day, cached."""
    from .satellite import CLEAR_GROUND_DAYS, clear_ground_levels, fetch_cold_cloud_tops_rasters

    slot = when.replace(minute=when.minute // _GROUND_SLOT_MINUTES * _GROUND_SLOT_MINUTES, second=0, microsecond=0)
    key = (center_x, center_y, slot)
    if key in _ground_cache:
        return _ground_cache[key]
    times = [slot - timedelta(days=days) for days in range(CLEAR_GROUND_DAYS, 0, -1)]
    rasters = await fetch_cold_cloud_tops_rasters(session, origin_x, origin_y, size, RADAR_ZOOM, times)
    # A missing day comes back as the previous one: keep each image once.
    distinct = list({id(raster): raster for raster in rasters if raster is not None}.values())
    ground = (
        await asyncio.get_running_loop().run_in_executor(None, clear_ground_levels, distinct)
        if len(distinct) >= 3
        else None
    )
    _ground_cache.clear()
    _ground_cache[key] = ground
    return ground


def radar_view_bbox(latitude: float, longitude: float, margin_deg: float = 0.1) -> tuple[float, float, float, float]:
    """(south, west, north, east) of the Radar's map around a location, plus a margin."""
    center_x, center_y = _deg2tile(latitude, longitude, RADAR_ZOOM)
    half = RADAR_TILE_GRID // 2
    north, west = _tile2deg(center_x - half, center_y - half, RADAR_ZOOM)
    south, east = _tile2deg(center_x + half + 1, center_y + half + 1, RADAR_ZOOM)
    return (south - margin_deg, west - margin_deg, north + margin_deg, east + margin_deg)


def draw_map_layers(center_x: int, center_y: int, osm: dict[str, Any] | None) -> tuple[Any, Any]:
    """(the map under the clouds, its lines over them) for a Radar centered on that tile.

    CPU only, run it in an executor. `osm` is basemap.fetch_osm_features'
    roads and water; without it, the land and the lines only.
    """
    from .basemap import draw_radar_base, draw_radar_reference

    half = RADAR_TILE_GRID // 2
    origin_x = (center_x - half) * RADAR_TILE_SIZE
    origin_y = (center_y - half) * RADAR_TILE_SIZE
    size = RADAR_TILE_SIZE * RADAR_TILE_GRID

    def to_px(lat: float, lon: float) -> tuple[float, float]:
        x, y = _deg2pixel(lat, lon, RADAR_ZOOM)
        return x - origin_x, y - origin_y

    return draw_radar_base(size, to_px, osm), draw_radar_reference(size, to_px, osm)


async def fetch_radar_layers(
    session: aiohttp.ClientSession, latitude: float, longitude: float, osm: dict[str, Any] | None = None
) -> RadarLayers:
    """Draw the map (with `osm`'s roads and water, see draw_map_layers), plus fetch the infrared of the last RADAR_ANIMATION_FRAMES published slots."""
    # Imported here: satellite.py imports this module's tile math.
    from .nowcast import km_per_pixel
    from .satellite import fetch_cold_cloud_tops_rasters

    now = datetime.now(timezone.utc)
    aligned = now.replace(minute=now.minute // 10 * 10, second=0, microsecond=0)
    slots = RADAR_ANIMATION_FRAMES + _LOOKBACK_EXTRA_SLOTS
    times = [aligned - timedelta(minutes=10 * i) for i in reversed(range(slots))]

    center_x, center_y = _deg2tile(latitude, longitude, RADAR_ZOOM)
    half = RADAR_TILE_GRID // 2
    size = RADAR_TILE_SIZE * RADAR_TILE_GRID
    # A whole number of infrared pixels, so the map's own square is an
    # exact crop of the padded one.
    pad = round(_FORECAST_PAD_KM / km_per_pixel(latitude, RADAR_ZOOM) / _IR_ZOOM_STEP) * _IR_ZOOM_STEP
    (basemap, reference), padded = await asyncio.gather(
        asyncio.get_running_loop().run_in_executor(None, draw_map_layers, center_x, center_y, osm),
        fetch_cold_cloud_tops_rasters(
            session,
            (center_x - half) * RADAR_TILE_SIZE - pad,
            (center_y - half) * RADAR_TILE_SIZE - pad,
            size + 2 * pad,
            RADAR_ZOOM,
            times,
        ),
    )
    # fetch_cold_cloud_tops_rasters repeats the previous raster for a slot
    # GIBS hasn't published: keep each raster at its own (first) slot only.
    inner = (pad // _IR_ZOOM_STEP, pad // _IR_ZOOM_STEP, (pad + size) // _IR_ZOOM_STEP, (pad + size) // _IR_ZOOM_STEP)
    crops: dict[int, Any] = {}
    observed: list[RadarFrame] = []
    distinct: list[tuple[datetime, Any]] = []
    previous = None
    for when, raster in zip(times, padded):
        if raster is None or raster is previous:
            if raster is not None:
                observed.append(RadarFrame(when, crops[id(raster)]))  # a gap: the earlier image
            continue
        previous = raster
        distinct.append((when, raster))
        crops[id(raster)] = raster.crop(inner)
        observed.append(RadarFrame(when, crops[id(raster)]))
    # Drop the trailing repeats (not published yet), then keep the newest.
    while len(observed) > 1 and observed[-1].cloud_tops is observed[-2].cloud_tops:
        observed.pop()
    observed = observed[-RADAR_ANIMATION_FRAMES:]
    if not observed:
        observed = [RadarFrame(when, None) for when in times[-RADAR_ANIMATION_FRAMES:]]
    ground = None
    if previous is not None:
        try:
            ground = await _fetch_clear_ground(
                session,
                center_x,
                center_y,
                (center_x - half) * RADAR_TILE_SIZE - pad,
                (center_y - half) * RADAR_TILE_SIZE - pad,
                size + 2 * pad,
                distinct[-1][0],
            )
        except (aiohttp.ClientError, asyncio.TimeoutError) as err:
            _LOGGER.debug("Sin el suelo despejado para las nubes bajas: %s", err)
    return RadarLayers(
        center_x,
        center_y,
        basemap,
        observed,
        latest_padded=previous,
        pad=pad,
        padded=[(when, raster) for when, raster in distinct if when >= observed[0].when],
        reference=reference,
        ground=ground,
    )


def infrared_motion(layers: RadarLayers, latitude: float) -> Any | None:
    """Where the clouds the animation shows are heading (nowcast.Motion), or None.

    See measure_infrared, which also gives each region's motion.
    """
    return measure_infrared(layers, latitude)[0]


def measure_infrared(layers: RadarLayers, latitude: float) -> tuple[Any | None, Any | None]:
    """(the clouds' motion, nowcast.Motion; each region's, motion_field.MotionField), either None.

    The area's motion is measured on the observed infrared around the map, like the next-rain nowcast
    measures its frames (nowcast.estimate_motion) and like
    scripts/backtest_ir_extrapolation.py scored sliding it. Not the
    nowcast's motion: that one usually comes from the radar, whose rain
    can go elsewhere than the cloud tops above it (seen live: radar echoes
    to the S at 17 km/h, high clouds to the E with the 500 hPa wind) — the
    forecast frames then turned the clouds abruptly.

    Each region's motion (motion_field.estimate_motion_field) is what the
    forecast frames follow: big systems don't move as a block.
    scripts/backtest_ir_extrapolation.py (143 situations, Sep-Dec 2026):
    storms located within ~20 km 0.63 vs 0.60 at 60 min, 0.48 vs 0.44 at
    120 min. It also works where the area's motion can't be measured (cells
    heading different ways); the arrow then shows the field's average.

    CPU only, run it in an executor.
    """
    from .motion_field import estimate_motion_field, mean_motion
    from .nowcast import (
        _IR_WEAK_COLDNESS,
        IR_RAIN_COLDNESS,
        IR_STORM_COLDNESS,
        SOURCE_SATELLITE,
        Field,
        decode_infrared,
        estimate_motion,
        km_per_pixel,
    )

    # The wider square: more clouds to follow than the map's own, and the
    # same picture the forecast frames slide.
    times = [when for when, _ in layers.padded]
    frames = [decode_infrared(raster) for _, raster in layers.padded]
    if len(frames) < 2:
        return None, None
    size = frames[-1].shape[1]
    ir_field = Field(
        source=SOURCE_SATELLITE,
        times=times,
        frames=frames,
        km_per_px=km_per_pixel(latitude, RADAR_ZOOM) * _IR_ZOOM_STEP,
        location=(size / 2, size / 2),
        rain=IR_RAIN_COLDNESS,
        storm=IR_STORM_COLDNESS,
        weak=_IR_WEAK_COLDNESS,
    )
    motion = estimate_motion(ir_field)
    flow = estimate_motion_field(ir_field, motion)
    if motion is None and flow is not None:
        motion = mean_motion(flow, SOURCE_SATELLITE)
    return motion, flow


# How much to trust a forecast frame, by minutes past the latest image:
# storm tops located within ~20 km (FSS 20 km in the backtest) 0.89 at 20
# min, 0.78 at 40, 0.68 at 60, 0.57 at 90, 0.48 at 120.
_CONFIDENCE_LEVELS = ((20, 5, "alta"), (40, 4, "alta"), (60, 3, "media"), (90, 2, "baja"), (10**6, 1, "baja"))


def forecast_confidence(lead_minutes: int) -> tuple[int, str]:
    """(bars out of 5, word) for a forecast frame `lead_minutes` past the latest image."""
    return next((bars, word) for limit, bars, word in _CONFIDENCE_LEVELS if lead_minutes <= limit)


@dataclass
class _TimelineFrame:
    when: datetime
    lead: int | None  # minutes past the latest image; None: observed


_AMBER = (255, 190, 40)


def _duration(minutes: int) -> str:
    """"25 min", "1 h", "1 h 55 min"."""
    hours, rest = divmod(minutes, 60)
    if not hours:
        return f"{rest} min"
    return f"{hours} h" if not rest else f"{hours} h {rest} min"


def _timeline_height(size: int) -> int:
    scale = size / 768
    return round(26 * scale) + round(22 * scale) + round(16 * scale) + 2 * round(8 * scale)


def _draw_timeline(
    frame: Any,
    timeline: list[_TimelineFrame],
    index: int,
    now: datetime,
    hourly_rain: dict[datetime, int] | None = None,
) -> None:
    """The bottom bar: this frame's time and kind, and the scrubber.

    Observed frames are white dots on a solid line; forecast ones amber
    rings on a dashed line, after an "ahora" tick at the current time. A
    forecast frame says so in an amber tag, with how far ahead it is and
    the confidence as signal bars: fewer the farther ahead.

    Under the line, each hour: from the current one on, with its chance
    of rain (`hourly_rain`, by the hour's UTC start: the weather entity's
    measured hourly odds). The hour the frame is in stands out.
    """
    from PIL import ImageDraw

    from .satellite import _load_font

    draw = ImageDraw.Draw(frame, "RGBA")
    width, height = frame.size
    scale = width / 768
    pad = round(8 * scale)
    bar_top = height - _timeline_height(width)
    draw.rectangle([(0, bar_top), (width, height)], fill=(0, 0, 0, 190))

    # First row: tag, time, and for a forecast the confidence.
    current = timeline[index]
    font = _load_font(round(22 * scale))
    small = _load_font(round(14 * scale))
    tag_font = _load_font(round(15 * scale))
    row_y = bar_top + pad
    row_h = round(26 * scale)
    local = current.when + timedelta(hours=-3)
    minutes = round((current.when - now).total_seconds() / 60)
    if current.lead is None:
        tag, tag_fill, tag_text = "OBSERVADO", None, (255, 255, 255, 255)
        relative = "recién" if minutes >= -1 else f"hace {_duration(-minutes)}"
    else:
        tag, tag_fill, tag_text = "PRONÓSTICO", _AMBER + (255,), (0, 0, 0, 255)
        relative = f"en {_duration(minutes)}" if minutes > 0 else "estimado, sin imagen aún"
    tag_w = draw.textlength(tag, font=tag_font) + 2 * pad
    # Opaque colors only: drawing on an RGBA frame replaces, it doesn't blend.
    draw.rounded_rectangle(
        [(pad, row_y), (pad + tag_w, row_y + row_h)],
        radius=round(5 * scale),
        fill=tag_fill,
        outline=None if tag_fill else (255, 255, 255, 255),
        width=max(1, round(1.5 * scale)),
    )
    tl, tt, tr, tb = draw.textbbox((0, 0), tag, font=tag_font)
    draw.text((pad + pad - tl, row_y + (row_h - (tb - tt)) / 2 - tt), tag, font=tag_font, fill=tag_text)
    text = f"{local:%H:%M} · {relative}"
    fl, ft, fr, fb = draw.textbbox((0, 0), text, font=font)
    draw.text(
        (pad + tag_w + pad - fl, row_y + (row_h - (fb - ft)) / 2 - ft),
        text,
        font=font,
        fill=_AMBER + (255,) if current.lead is not None else (255, 255, 255, 255),
    )
    if current.lead is not None:
        bars, word = forecast_confidence(current.lead)
        label = f"confianza {word}"
        bar_w, gap = round(6 * scale), round(3 * scale)
        bars_w = 5 * bar_w + 4 * gap
        label_w = draw.textlength(label, font=small)
        x = width - pad - bars_w
        for i in range(5):
            h = row_h * (0.35 + 0.65 * (i + 1) / 5)
            draw.rectangle(
                [(x + i * (bar_w + gap), row_y + row_h - h), (x + i * (bar_w + gap) + bar_w, row_y + row_h)],
                fill=_AMBER + (255,) if i < bars else (80, 80, 80, 255),
            )
        sl, st, sr, sb = draw.textbbox((0, 0), label, font=small)
        draw.text((x - pad - label_w - sl, row_y + (row_h - (sb - st)) / 2 - st), label, font=small, fill=(255, 255, 255, 230))

    # Second row: the scrubber, by time.
    margin = round(24 * scale)
    line_y = row_y + row_h + round(14 * scale)
    first, last = timeline[0].when, timeline[-1].when
    span = (last - first).total_seconds() or 1

    def x_at(when: datetime) -> float:
        return margin + (width - 2 * margin) * (when - first).total_seconds() / span

    line_w = max(2, round(2 * scale))
    observed_end = max((f.when for f in timeline if f.lead is None), default=first)
    draw.line([(x_at(first), line_y), (x_at(observed_end), line_y)], fill=(255, 255, 255, 200), width=line_w)
    if any(f.lead is not None for f in timeline):
        dash, x = round(8 * scale), x_at(observed_end)
        while x < x_at(last):
            draw.line([(x, line_y), (min(x + dash, x_at(last)), line_y)], fill=_AMBER + (220,), width=line_w)
            x += 2 * dash
    if first <= now <= last:
        nx = x_at(now)
        draw.line([(nx, line_y - round(10 * scale)), (nx, line_y + round(10 * scale))], fill=(255, 255, 255, 255), width=line_w)
    r = 4 * scale
    for i, f in enumerate(timeline):
        cx = x_at(f.when)
        if f.lead is None:
            draw.ellipse([(cx - r, line_y - r), (cx + r, line_y + r)], fill=(255, 255, 255, 220))
        else:
            draw.ellipse([(cx - r, line_y - r), (cx + r, line_y + r)], fill=(0, 0, 0, 255), outline=_AMBER + (255,), width=line_w)
    cx, big = x_at(current.when), 8 * scale
    draw.ellipse(
        [(cx - big, line_y - big), (cx + big, line_y + big)],
        fill=(255, 220, 60, 255) if current.lead is None else _AMBER + (255,),
        outline=(0, 0, 0, 255),
        width=line_w,
    )
    # Under the line: "ahora", then each hour (with its chance of rain
    # from the current hour on) where it doesn't run into what's there.
    taken: list[tuple[float, float]] = []
    label_y = line_y + round(11 * scale)
    if first <= now <= last:
        label = "ahora"
        lw = draw.textlength(label, font=small)
        nx = x_at(now)
        draw.text((nx - lw / 2, label_y), label, font=small, fill=(255, 255, 255, 255))
        taken.append((nx - lw / 2, nx + lw / 2))
    frame_hour = current.when.replace(minute=0, second=0, microsecond=0)
    hour = first.replace(minute=0, second=0, microsecond=0)
    if hour < first:
        hour += timedelta(hours=1)
    gap = 6 * scale
    while hour <= last:
        text = f"{hour + timedelta(hours=-3):%H} h"
        chance = (hourly_rain or {}).get(hour)
        upcoming = hour + timedelta(hours=1) > now
        if upcoming and chance is not None:
            text += f" · {chance}% lluvia"
        tw = draw.textlength(text, font=small)
        x = min(max(x_at(hour) - tw / 2, 0), width - tw)
        if all(x + tw + gap < a or x - gap > b for a, b in taken):
            taken.append((x, x + tw))
            draw.line(
                [(x_at(hour), line_y - round(4 * scale)), (x_at(hour), line_y + round(4 * scale))],
                fill=(255, 255, 255, 255),
                width=max(1, round(scale)),
            )
            if hour == frame_hour:
                color = _AMBER + (255,) if current.lead is not None else (255, 220, 60, 255)
            else:
                color = (255, 255, 255, 230) if upcoming else (150, 150, 150, 255)
            draw.text((x, label_y), text, font=small, fill=color)
        hour += timedelta(hours=1)


def render_radar_frames(
    layers: RadarLayers,
    latitude: float,
    longitude: float,
    alerts: list[dict[str, Any]] | None = None,
    current_weather: dict[str, Any] | None = None,
    hourly_rain: dict[datetime, int] | None = None,
    motion: Any | None = None,
    headline: str | None = None,
    now: datetime | None = None,
    flow: Any | None = None,
    caption_radius_km: float | None = None,
) -> list[Any]:
    """Draw every animation frame (oldest first): layers, then overlays on top.

    With a `flow` (motion_field.MotionField over layers.latest_padded, see
    measure_infrared), forecast frames follow the observed ones: the
    latest infrared carried along each region's motion every
    RADAR_FORECAST_STEP_MINUTES, up to RADAR_FORECAST_MINUTES ahead.
    Without one, a `motion` (nowcast.Motion: the clouds' own, or a
    fallback) slides it as a block. `motion` is also the banner's arrow. The
    clouds keep their colors: the bar at the bottom says it's a forecast,
    and how confident.

    CPU only, run it in an executor. Encode with satellite.encode_gif /
    encode_mp4, like the satellite cameras; render_radar_animation also
    gives the MP4's in-between frames.

    `alerts` should be the *nationwide* avisos a muy corto plazo list (SMN's
    own, with their "geometry" field) — not the per-location one. This
    function filters it down to whatever overlaps the visible map itself
    (see filter_alerts_in_view), which is more useful here than SMN's
    per-location exact-point filtering: a station can be textually "in" an
    affected zone without its exact coordinate falling inside the drawn
    polygon, leaving the per-location list empty even when the map clearly
    shows an active alert nearby. The avisos are the current ones, drawn on
    every frame. The caption under the map is only for the ones within
    `caption_radius_km` of the location (all visible ones without it): an
    aviso at the edge of the map doesn't concern the place itself.

    `current_weather` (coordinator.data's) and `headline` (the Próxima
    lluvia sensor's title) go in the top banner, `hourly_rain` (chance of
    rain by the hour's UTC start) on the timeline: the image is useful
    standalone.
    """
    return render_radar_animation(
        layers, latitude, longitude, alerts, current_weather, hourly_rain, motion, headline, now, flow,
        caption_radius_km=caption_radius_km,
    )[0]


def _bracketing_rasters(layers: RadarLayers, when: datetime) -> tuple[tuple[datetime, Any], tuple[datetime, Any]] | None:
    """The distinct padded infrared at or just before `when`, and at or just after it."""
    before = [item for item in layers.padded if item[0] <= when]
    after = [item for item in layers.padded if item[0] >= when]
    return (before[-1], after[0]) if before and after else None


def render_radar_animation(
    layers: RadarLayers,
    latitude: float,
    longitude: float,
    alerts: list[dict[str, Any]] | None = None,
    current_weather: dict[str, Any] | None = None,
    hourly_rain: dict[datetime, int] | None = None,
    motion: Any | None = None,
    headline: str | None = None,
    now: datetime | None = None,
    flow: Any | None = None,
    inbetweens: int = 0,
    caption_radius_km: float | None = None,
) -> tuple[list[Any], dict[int, Callable[[], Iterator[Any]]]]:
    """(render_radar_frames' frames, `inbetweens` frames between frame i and i + 1, by i).

    Each transition's frames in between come from calling its entry, one
    at a time, so encode_mp4 never holds more than one of them.

    With a `flow`, the frames in between move the clouds along it instead
    of fading one image into the next (satellite.encode_mp4's default),
    which at 70-100 km/h shows every cloud twice. Forecast ones are the
    latest infrared carried to the minutes in between; observed ones carry
    each image forward and the next one back to meet halfway, then blend
    them. Without a flow there are none: encode_mp4 fades as usual.
    """
    from PIL import Image

    from .basemap import CLOUD_OPACITY, OSM_ATTRIBUTION
    from .nowcast import km_per_pixel
    from .satellite import (
        STORM_LEGEND,
        THIN_CLOUDS_LEGEND,
        cold_cloud_tops_layer,
        draw_storm_legend,
        thin_clouds_layer,
        thin_clouds_start_level,
    )

    now = now or datetime.now(timezone.utc)
    center_x, center_y = layers.center_x, layers.center_y
    size = layers.basemap.width
    half = RADAR_TILE_GRID // 2
    origin_x = (center_x - half) * RADAR_TILE_SIZE
    origin_y = (center_y - half) * RADAR_TILE_SIZE

    # One start for the whole video, from the latest image: see thin_clouds_layer.
    thin_start = thin_clouds_start_level(layers.latest_padded) if layers.latest_padded is not None else None

    def ground_for(raster: Any) -> Any | None:
        """layers.ground for `raster`: the padded square, or the map's own inside it."""
        ground = layers.ground
        if ground is None:
            return None
        if raster.size == (ground.shape[1], ground.shape[0]):
            return ground
        inner_px = layers.pad // _IR_ZOOM_STEP
        if raster.size == (size // _IR_ZOOM_STEP,) * 2:
            return ground[inner_px : inner_px + raster.height, inner_px : inner_px + raster.width]
        return None

    def clouds_of(raster: Any, side: int = size) -> Any | None:
        """The thin and low clouds, with the cold tops' colors over them."""
        thin = thin_clouds_layer(raster, side, start_level=thin_start, ground=ground_for(raster))
        cold = cold_cloud_tops_layer(raster, side, CLOUD_OPACITY)
        if thin is None or cold is None:
            return thin or cold
        thin.alpha_composite(cold)
        return thin

    # A gap repeats the earlier raster: process each distinct one once.
    processed: dict[int, Any] = {}
    cloud_layers: list[Any | None] = []
    timeline: list[_TimelineFrame] = []
    for frame_data in layers.frames:
        raster = frame_data.cloud_tops
        if raster is not None and id(raster) not in processed:
            processed[id(raster)] = clouds_of(raster)
        cloud_layers.append(processed.get(id(raster)) if raster is not None else None)
        timeline.append(_TimelineFrame(frame_data.when, None))
    observed_count = len(cloud_layers)

    leads = list(range(RADAR_FORECAST_STEP_MINUTES, RADAR_FORECAST_MINUTES + 1, RADAR_FORECAST_STEP_MINUTES))
    inner = layers.pad // _IR_ZOOM_STEP
    side = size // _IR_ZOOM_STEP
    use_flow = (
        flow is not None
        and layers.latest_padded is not None
        and layers.frames
        and flow.east.shape == (layers.latest_padded.height, layers.latest_padded.width)
    )

    def crop_inner(image: Any) -> Any:
        return image.crop((inner, inner, inner + side, inner + side))

    if use_flow:
        from .motion_field import advect_image

        # Each region along its own motion, at the infrared's resolution;
        # then the map's own square, drawn like the observed frames.
        latest = layers.frames[-1].when
        for lead in leads:
            cloud_layers.append(clouds_of(crop_inner(advect_image(layers.latest_padded, flow, lead))))
            timeline.append(_TimelineFrame(latest + timedelta(minutes=lead), lead))
    elif motion is not None and layers.latest_padded is not None and layers.frames:
        latest = layers.frames[-1].when
        pad = layers.pad
        padded_layer = clouds_of(layers.latest_padded, size + 2 * pad)
        east, north = motion.east_north_kmh
        km_px = km_per_pixel(latitude, RADAR_ZOOM)
        for lead in leads:
            dx = round(east * lead / 60 / km_px)
            dy = round(-north * lead / 60 / km_px)
            cloud_layers.append(
                padded_layer.crop((pad - dx, pad - dy, pad - dx + size, pad - dy + size))
                if padded_layer is not None
                else None
            )
            timeline.append(_TimelineFrame(latest + timedelta(minutes=lead), lead))

    def observed_at(when: datetime) -> Any | None:
        """The padded infrared at `when`, between two published ones: each carried to it, blended."""
        from .motion_field import advect_image

        bracket = _bracketing_rasters(layers, when)
        if bracket is None:
            return None
        (first_at, first), (second_at, second) = bracket
        if first is second:
            return first
        span = (second_at - first_at).total_seconds() / 60
        weight = (when - first_at).total_seconds() / 60 / span
        return Image.blend(
            advect_image(first, flow, weight * span), advect_image(second, flow, -(1 - weight) * span), weight
        )

    if use_flow:
        # A slot GIBS skipped repeats the earlier image: the clouds would
        # stop, then jump. Halfway between its neighbors instead.
        published = {when for when, _ in layers.padded}
        for i, frame_data in enumerate(layers.frames):
            if frame_data.cloud_tops is not None and frame_data.when not in published:
                between = observed_at(frame_data.when)
                if between is not None:
                    cloud_layers[i] = clouds_of(crop_inner(between))

    # The padded infrared of each frame in between, by the transition's
    # first frame: made only when encode_mp4 gets to it (see below).
    tween_rasters: dict[int, Callable[[float], Any | None]] = {}
    fractions: list[float] = []
    if use_flow and inbetweens > 0:
        from .motion_field import advect_image

        fractions = [step / (inbetweens + 1) for step in range(1, inbetweens + 1)]
        for i in range(observed_count - 1):
            start, stop = layers.frames[i].when, layers.frames[i + 1].when
            # Published images on both sides of the first and the last one
            # in between, so of all of them.
            if any(_bracketing_rasters(layers, start + (stop - start) * f) is None for f in (fractions[0], fractions[-1])):
                continue
            tween_rasters[i] = functools.partial(
                lambda f, start, stop: observed_at(start + (stop - start) * f), start=start, stop=stop
            )
        frame_leads = [0] + leads
        for j in range(len(leads)):
            tween_rasters[observed_count - 1 + j] = functools.partial(
                lambda f, a, b: advect_image(layers.latest_padded, flow, a + f * (b - a)),
                a=frame_leads[j],
                b=frame_leads[j + 1],
            )

    # Always the national outline here, not the province's: this camera is
    # zoomed in tight around one lat/lon (a fixed ~area, no zoom control),
    # so a province boundary would usually run off-frame or be
    # unrecognizable — the country outline reads better as a "where in
    # Argentina is this" reference at this scale.
    rings = get_country_rings()
    visible_alerts = filter_alerts_in_view(alerts, center_x, center_y) if alerts else []
    timeline_height = _timeline_height(size)
    alerts_layer = (
        alert_polygons_layer(size, visible_alerts, center_x, center_y) if visible_alerts else None
    )
    caption_alerts = nearby_alerts(visible_alerts, latitude, longitude, caption_radius_km)

    def draw_panels(frame: Any, index: int) -> None:
        _draw_attribution(frame, OSM_ATTRIBUTION, bottom=timeline_height)
        if caption_alerts:
            _draw_alert_caption(frame, caption_alerts, bottom=timeline_height)
        panel_height = _draw_top_panel(frame, current_weather, headline, motion)
        # Always there, even without clouds: then the map has none of its colors.
        draw_storm_legend(frame, panel_height, [THIN_CLOUDS_LEGEND, *STORM_LEGEND])
        if timeline:
            _draw_timeline(frame, timeline, index, now, hourly_rain)

    # The names go where no panel is: draw the panels once on a blank layer
    # to know where they land.
    panels = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw_panels(panels, 0)
    labels_layer = place_labels_layer(
        size, center_x, center_y, reserved=panels.getchannel("A"), location=(latitude, longitude)
    )

    def compose(clouds: Any | None, index: int) -> Any:
        frame = layers.basemap.copy()
        if clouds is not None:
            frame.alpha_composite(clouds)
        if layers.reference is not None:
            frame.alpha_composite(layers.reference)
        if rings:
            draw_region_overlay(
                frame, rings, lambda lat, lon: _deg2pixel(lat, lon, RADAR_ZOOM), origin_x, origin_y
            )
        if alerts_layer is not None:
            frame.alpha_composite(alerts_layer)
        if labels_layer is not None:
            frame.alpha_composite(labels_layer)
        _draw_location_pin(frame, latitude, longitude, center_x, center_y)
        draw_panels(frame, index)
        return frame.convert("RGB")

    frames = [compose(clouds, i) for i, clouds in enumerate(cloud_layers)]
    del cloud_layers, processed

    def tween_frames(i: int) -> Iterator[Any]:
        """Transition i's frames in between, one at a time.

        Lazy on purpose: ~100 of them at full size, all at once, took
        Home Assistant past 1.5 GB and the kernel killed it (OOM).
        """
        raster_at = tween_rasters[i]
        for f in fractions:
            raster = raster_at(f)
            clouds = clouds_of(crop_inner(raster)) if raster is not None else None
            # The bar (time, timeline) of whichever real frame is nearer,
            # like encode_mp4's fades.
            yield compose(clouds, i if f < 0.5 else i + 1)

    tweens = {
        i: functools.partial(tween_frames, i) for i in tween_rasters if i + 1 < len(frames)
    }
    return frames, tweens


def _draw_attribution(frame: Any, text: str, bottom: int = 0) -> None:
    """The map data's credit, small, in the map's bottom right corner."""
    from PIL import ImageDraw, ImageFont

    try:
        font = ImageFont.truetype(_FONT_PATH, size=max(8, round(10 * frame.width / 768)))
    except OSError:
        return
    draw = ImageDraw.Draw(frame, "RGBA")
    left, top, right, bottom_px = draw.textbbox((0, 0), text, font=font)
    margin = round(4 * frame.width / 768)
    x = frame.width - margin - (right - left)
    y = frame.height - bottom - margin - (bottom_px - top)
    draw.text((x - left, y - top), text, font=font, fill=(220, 220, 220, 170))
