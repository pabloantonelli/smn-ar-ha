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
