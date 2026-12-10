"""Whole-country map of SMN's active short-term warnings (avisos a muy corto plazo).

Same idea as the radar camera's alert polygons, zoomed out to all of
Argentina: our own dark map (basemap.draw_country_base: Natural Earth,
bundled, nothing fetched), province borders, and every active
warning/shortterm polygon nationwide (SMN's own geometry), with the
configured location pinned. Reuses the region framing/overlay pipeline from
satellite.py (see the comment at the top of its region section).
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import io
import logging
from typing import Any

from .basemap import OUTSIDE, draw_country_base
from .boundaries import draw_region_overlay, get_all_province_rings, get_country_rings
from .radar import _draw_storm_icon
from .satellite import (
    _REGION_SUPERSAMPLE,
    _RegionView,
    _draw_caption,
    _draw_location_pin,
    _REGION_UI_SCALE,
)

_LOGGER = logging.getLogger(__name__)

# The framing's zoom (the map is drawn, so this only sets its proportions).
_VIEW_ZOOM = 5
# Light: the map is dark.
_PROVINCE_LINE = (200, 204, 212, 170)
_ALERT_FILL = (230, 30, 30, 70)
_ALERT_OUTLINE = (210, 20, 20, 255)
_ARG_TZ = timezone(timedelta(hours=-3))


def _render(
    view: _RegionView,
    alerts: list[dict[str, Any]],
    pin: tuple[float, float],
) -> bytes:
    from PIL import Image, ImageDraw

    frame = Image.new("RGBA", view.output_size, OUTSIDE + (255,))
    frame.alpha_composite(draw_country_base(view.output_size, lambda lat, lon: view.to_output(lat, lon)))

    ss = _REGION_SUPERSAMPLE
    overlay = Image.new("RGBA", (frame.width * ss, frame.height * ss), (0, 0, 0, 0))
    to_px = lambda lat, lon: view.to_output(lat, lon, ss)  # noqa: E731
    draw_region_overlay(
        overlay,
        get_country_rings(),
        to_px,
        0,
        0,
        darken_alpha=0,  # the map already sets Argentina apart
        subdivision_rings=get_all_province_rings(),
        scale=ss * frame.width / 400,
        subdivision_color=_PROVINCE_LINE,
    )

    draw = ImageDraw.Draw(overlay, "RGBA")
    icons = []
    for alert in alerts:
        for ring in (alert.get("geometry") or {}).get("coordinates") or []:
            points = [to_px(lat, lon) for lon, lat in ring]
            if len(points) < 3:
                continue
            draw.polygon(points, fill=_ALERT_FILL, outline=_ALERT_OUTLINE, width=3 * ss)
            icons.append(
                (sum(p[0] for p in points) / len(points), sum(p[1] for p in points) / len(points))
            )
    for cx, cy in icons:
        _draw_storm_icon(draw, cx, cy, size=18 * ss)
    frame.alpha_composite(overlay.resize(frame.size, Image.LANCZOS))

    _draw_location_pin(
        frame,
        pin[0],
        pin[1],
        view.zoom,
        view.px0 - view.pad_x / view.scale,
        view.py0,
        None,  # no temperature label: it would cover nearby warning polygons
        coord_scale=view.scale,
        scale=_REGION_UI_SCALE,
    )

    now = datetime.now(_ARG_TZ).strftime("%H:%M")
    if not alerts:
        caption = f"Sin avisos vigentes · {now}"
    elif len(alerts) == 1:
        caption = f"1 aviso vigente · {now}"
    else:
        caption = f"{len(alerts)} avisos vigentes · {now}"
    _draw_caption(frame, caption)

    buffer = io.BytesIO()
    frame.convert("RGB").save(buffer, format="JPEG", quality=90)
    return buffer.getvalue()


async def build_country_alerts_jpeg(
    alerts: list[dict[str, Any]],
    pin: tuple[float, float],
) -> bytes | None:
    """JPEG of Argentina with every active nationwide short-term warning polygon."""
    rings = get_country_rings()
    if not rings:
        return None
    view = _RegionView(rings, layer="", matrix_set="", max_zoom=_VIEW_ZOOM)
    return await asyncio.get_running_loop().run_in_executor(None, _render, view, alerts, pin)
