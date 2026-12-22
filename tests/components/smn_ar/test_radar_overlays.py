"""The radar camera: aviso zones, town names and forecast frames."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from PIL import Image

from custom_components.smn_ar.nowcast import Motion
from custom_components.smn_ar.radar import (
    RADAR_FORECAST_MINUTES,
    RADAR_FORECAST_STEP_MINUTES,
    RADAR_TILE_GRID,
    RADAR_TILE_SIZE,
    RADAR_ZOOM,
    RadarFrame,
    RadarLayers,
    _deg2tile,
    _duration,
    alert_polygons_layer,
    forecast_confidence,
    infrared_motion,
    nearby_alerts,
    place_labels_layer,
    render_radar_frames,
)

LAT, LON = -31.48, -64.27
SIZE = RADAR_TILE_SIZE * RADAR_TILE_GRID
CENTER = _deg2tile(LAT, LON, RADAR_ZOOM)
AVISO = {
    "geometry": {
        "type": "Polygon",
        "coordinates": [[[-64.9, -31.0], [-64.2, -30.8], [-63.9, -31.3], [-64.5, -31.6]]],
    }
}


def test_aviso_zone_is_drawn() -> None:
    layer = alert_polygons_layer(SIZE, [AVISO], *CENTER)
    assert layer is not None
    assert layer.size == (SIZE, SIZE)
    assert layer.getchannel("A").getbbox() is not None


def test_caption_only_for_nearby_avisos() -> None:
    """An aviso in view but beyond the radius gets drawn, not captioned."""
    far = {
        "title": "LEJOS",
        "geometry": {
            "type": "Polygon",
            "coordinates": [[[-65.2, -32.0], [-64.4, -32.0], [-64.4, -32.3], [-65.2, -32.3]]],
        },
    }
    near = {**AVISO, "title": "CERCA"}
    assert nearby_alerts([far, near], LAT, LON, 20) == [near]
    assert nearby_alerts([far], LAT, LON, 20) == []
    assert nearby_alerts([far, near], LAT, LON, None) == [far, near]


def test_no_aviso_geometry_no_layer() -> None:
    assert alert_polygons_layer(SIZE, [{"title": "sin geometría"}], *CENTER) is None


def test_town_names_are_drawn() -> None:
    layer = place_labels_layer(SIZE, *CENTER, location=(LAT, LON))
    assert layer is not None
    assert layer.getchannel("A").getbbox() is not None


def test_town_names_stay_off_the_panels() -> None:
    reserved = Image.new("L", (SIZE, SIZE), 0)
    reserved.paste(255, (0, 0, SIZE, SIZE // 2))
    layer = place_labels_layer(SIZE, *CENTER, reserved=reserved)
    assert layer is not None
    assert layer.getchannel("A").crop((0, 0, SIZE, SIZE // 2)).getbbox() is None


def test_everything_reserved_no_names() -> None:
    reserved = Image.new("L", (SIZE, SIZE), 255)
    assert place_labels_layer(SIZE, *CENTER, reserved=reserved) is None


# Forecast frames.

LATEST = datetime(2026, 11, 14, 9, 0, tzinfo=timezone.utc)
PAD = 64  # map pixels, a whole number of infrared ones (8)
FORECAST_FRAMES = RADAR_FORECAST_MINUTES // RADAR_FORECAST_STEP_MINUTES


def _layers() -> RadarLayers:
    """Three observed frames; a storm (saturated red) in the infrared's top-left corner."""
    ir_size = SIZE // 8
    padded = Image.new("RGBA", (ir_size + 2 * PAD // 8,) * 2, (200, 200, 200, 255))
    padded.paste((255, 0, 0, 255), (PAD // 8, PAD // 8, PAD // 8 + 20, PAD // 8 + 20))
    inner = padded.crop((PAD // 8, PAD // 8, PAD // 8 + ir_size, PAD // 8 + ir_size))
    return RadarLayers(
        *CENTER,
        basemap=Image.new("RGBA", (SIZE, SIZE), (240, 240, 240, 255)),
        frames=[RadarFrame(LATEST - timedelta(minutes=10 * i), inner) for i in (2, 1, 0)],
        latest_padded=padded,
        pad=PAD,
    )


def test_forecast_frames_follow_the_observed_ones() -> None:
    frames = render_radar_frames(
        _layers(), LAT, LON, motion=Motion(speed_kmh=40, toward_deg=135, source="t"), now=LATEST
    )
    assert len(frames) == 3 + FORECAST_FRAMES
    # The storm moved to the SE: its old corner is clear in the last forecast frame.
    corner = (80, 120)  # below the top banner
    assert frames[2].getpixel(corner) != frames[-1].getpixel(corner)


def test_clouds_move_by_their_own_motion() -> None:
    """The infrared, not the radar's rain, sets where the forecast slides the clouds."""
    ir_size = (SIZE + 2 * PAD) // 8
    padded = []
    for i in range(6):
        raster = Image.new("RGBA", (ir_size, ir_size), (100, 100, 100, 255))  # warm gray
        x = 40 + 2 * i  # drifting east
        raster.paste((255, 0, 0, 255), (x, 70, x + 25, 95))  # -61 °C
        padded.append((LATEST - timedelta(minutes=10 * (5 - i)), raster))
    layers = RadarLayers(*CENTER, basemap=None, frames=[], padded=padded)
    motion = infrared_motion(layers, LAT)
    assert motion is not None
    assert 80 <= motion.toward_deg <= 100  # east
    assert motion.speed_kmh > 10


def test_no_clouds_no_motion() -> None:
    assert infrared_motion(RadarLayers(*CENTER, basemap=None, frames=[]), LAT) is None


def test_forecast_frames_follow_each_regions_motion() -> None:
    import numpy as np

    from custom_components.smn_ar.motion_field import MotionField

    layers = _layers()
    shape = (layers.latest_padded.height, layers.latest_padded.width)
    # 40 km/h to the SE everywhere, as a field.
    flow = MotionField(
        east=np.full(shape, 28.3), north=np.full(shape, -28.3), km_per_px=2.1, tracked=1, windows=1
    )
    frames = render_radar_frames(layers, LAT, LON, flow=flow, now=LATEST)
    assert len(frames) == 3 + FORECAST_FRAMES
    corner = (80, 120)
    assert frames[2].getpixel(corner) != frames[-1].getpixel(corner)


def test_no_motion_no_forecast() -> None:
    assert len(render_radar_frames(_layers(), LAT, LON, now=LATEST)) == 3


def test_confidence_drops_with_lead() -> None:
    bars = [forecast_confidence(lead)[0] for lead in range(10, RADAR_FORECAST_MINUTES + 1, 10)]
    assert bars == sorted(bars, reverse=True)
    assert forecast_confidence(10) == (5, "alta")
    assert forecast_confidence(RADAR_FORECAST_MINUTES) == (1, "baja")


def test_duration() -> None:
    assert _duration(25) == "25 min"
    assert _duration(60) == "1 h"
    assert _duration(115) == "1 h 55 min"


def test_camera_redraws_when_the_motion_arrives() -> None:
    """Right after a restart the camera draws before the nowcast has a motion."""
    import sys
    from types import ModuleType, SimpleNamespace
    from unittest.mock import MagicMock

    # HA's camera component imports turbojpeg, a native library the test
    # environment may lack; nothing here encodes a JPEG.
    stub = ModuleType("turbojpeg")
    stub.TurboJPEG = MagicMock
    sys.modules.setdefault("turbojpeg", stub)
    from custom_components.smn_ar.camera import SMNRadarCamera

    camera = SMNRadarCamera.__new__(SMNRadarCamera)
    camera.coordinator = SimpleNamespace(nowcast=SimpleNamespace(data=None), data=None)
    camera._layers = _layers()
    camera._drawn_motion = None
    camera._async_start_refresh = MagicMock()

    camera._handle_nowcast_update()  # still no motion
    camera._async_start_refresh.assert_not_called()

    motion = Motion(speed_kmh=33, toward_deg=90, source="satélite infrarrojo")
    camera.coordinator.nowcast.data = SimpleNamespace(motion=motion)
    camera._handle_nowcast_update()
    camera._async_start_refresh.assert_called_once()

    camera._drawn_motion = motion  # drawn with it: nothing new
    camera._handle_nowcast_update()
    camera._async_start_refresh.assert_called_once()

    # Once the map's own clouds give a motion, the nowcast's (the radar's
    # rain, here to the S) no longer moves them.
    camera._layers.motion = Motion(speed_kmh=50, toward_deg=90, source="satélite infrarrojo")
    camera.coordinator.nowcast.data = SimpleNamespace(motion=Motion(speed_kmh=17, toward_deg=170, source="radar"))
    assert camera._motion() is camera._layers.motion

    # Without it, never the radar's: the 700 hPa wind instead.
    camera._layers.motion = None
    assert camera._motion() is None
    hour = {"when": datetime.now(timezone.utc) - timedelta(minutes=5), "wind_speed_700hpa": 30, "wind_direction_700hpa": 270}
    camera.coordinator.data = SimpleNamespace(open_meteo_hourly=[hour])
    wind = camera._motion()
    assert wind.source == "viento en 700 hPa" and wind.toward_deg == 90


def test_inbetweens_move_the_clouds() -> None:
    """With a field, the MP4's frames in between carry the clouds there, observed ones too."""
    import numpy as np

    from custom_components.smn_ar.motion_field import MotionField
    from custom_components.smn_ar.radar import render_radar_animation

    layers = _layers()
    # The storm drifts east across the observed frames, as published.
    ir = layers.latest_padded.width
    padded = []
    for i, minutes in enumerate((20, 10, 0)):
        raster = Image.new("RGBA", (ir, ir), (200, 200, 200, 255))
        x = 10 + 4 * i
        raster.paste((255, 0, 0, 255), (x, 20, x + 20, 40))
        padded.append((LATEST - timedelta(minutes=minutes), raster))
    inner = (PAD // 8, PAD // 8, PAD // 8 + SIZE // 8, PAD // 8 + SIZE // 8)
    layers.padded = padded
    layers.frames = [RadarFrame(when, raster.crop(inner)) for when, raster in padded]
    layers.latest_padded = padded[-1][1]
    shape = (ir, ir)
    flow = MotionField(east=np.full(shape, 50.0), north=np.zeros(shape), km_per_px=2.1, tracked=1, windows=1)

    frames, tweens = render_radar_animation(layers, LAT, LON, flow=flow, now=LATEST, inbetweens=3)
    assert len(frames) == 3 + FORECAST_FRAMES
    assert sorted(tweens) == list(range(len(frames) - 1))
    for between in tweens.values():
        made = list(between())
        assert len(made) == 3 and made[0].size == frames[0].size
    # Without asking, none; without a field, none (the MP4 fades instead).
    assert render_radar_animation(layers, LAT, LON, flow=flow, now=LATEST)[1] == {}
    motion = Motion(speed_kmh=40, toward_deg=90, source="t")
    assert render_radar_animation(layers, LAT, LON, motion=motion, now=LATEST, inbetweens=3)[1] == {}


def test_own_map_layers() -> None:
    """The map under the clouds is Grafito's, and the roads go in the lines over them."""
    from custom_components.smn_ar.basemap import LAND, ROAD
    from custom_components.smn_ar.radar import _deg2pixel, draw_map_layers

    half = 2
    origin = ((CENTER[0] - half) * 256, (CENTER[1] - half) * 256)
    osm = {"roads": [["motorway", [[LON - 0.3, LAT], [LON + 0.3, LAT]]]], "water": [], "rivers": []}
    base, reference = draw_map_layers(*CENTER, osm)
    assert base.size == reference.size == (1280, 1280)
    x, y = _deg2pixel(LAT, LON, 9)
    x, y = round(x - origin[0]), round(y - origin[1])
    assert base.getpixel((x, y))[:3] == LAND
    r, g, b, a = reference.getpixel((x, y))
    assert a > 150 and abs(r - ROAD[0]) < 30 and abs(b - ROAD[2]) < 30
    # Without OSM's, still the land and the lines.
    assert draw_map_layers(*CENTER, None)[0].getpixel((x, y))[:3] == LAND


async def test_camera_keeps_the_map_data(hass) -> None:
    """OSM's roads are asked once, in the background, then come from storage."""
    import sys
    from types import ModuleType
    from unittest.mock import AsyncMock, MagicMock, patch

    stub = ModuleType("turbojpeg")
    stub.TurboJPEG = MagicMock
    sys.modules.setdefault("turbojpeg", stub)
    from homeassistant.helpers.storage import Store

    from custom_components.smn_ar.camera import SMNRadarCamera

    def camera() -> SMNRadarCamera:
        cam = SMNRadarCamera.__new__(SMNRadarCamera)
        cam.hass = hass
        cam._latitude, cam._longitude = LAT, LON
        cam._osm_store = Store(hass, 1, "smn_ar.radar_map_test")
        cam._osm, cam._osm_loaded, cam._osm_fresh = None, False, False
        cam._osm_failed_at, cam._osm_task = None, None
        cam._layers_fetched_at = 1.0
        cam._async_start_refresh = MagicMock()
        return cam

    osm = {"roads": [["motorway", [[LON, LAT], [LON + 0.1, LAT]]]], "water": [], "rivers": []}
    fetch = AsyncMock(return_value=osm)
    with patch("custom_components.smn_ar.camera.fetch_osm_features", fetch):
        first = camera()
        await first._async_osm_features()  # asked in the background
        await first._osm_task
        assert first._osm == osm
        first._async_start_refresh.assert_called_once()  # drawn again with them
        assert first._layers_fetched_at == 0.0

        again = camera()  # after a restart
        assert await again._async_osm_features() == osm
        assert again._osm_task is None
    fetch.assert_awaited_once()

    failing = AsyncMock(return_value=None)
    with patch("custom_components.smn_ar.camera.fetch_osm_features", failing):
        cam = camera()
        cam._osm_store = Store(hass, 1, "smn_ar.radar_map_other")
        await cam._async_osm_features()
        await cam._osm_task
        await cam._async_osm_features()  # failed a moment ago: not asked again yet
    failing.assert_awaited_once()
