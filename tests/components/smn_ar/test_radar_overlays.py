"""The radar camera's overlays: aviso zones and town names."""
from __future__ import annotations

from PIL import Image

from custom_components.smn_ar.radar import (
    RADAR_TILE_GRID,
    RADAR_TILE_SIZE,
    RADAR_ZOOM,
    _deg2tile,
    alert_polygons_layer,
    place_labels_layer,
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
