"""The Radar's faint layer with the clouds that aren't cold enough to be colored."""
import numpy as np
from PIL import Image

from custom_components.smn_ar.satellite import thin_clouds_layer, thin_clouds_start_level

HOT_GROUND = 60  # about +34 °C in GIBS' Band13 grays
MID_CLOUD = 190  # about -16 °C
CYAN = (0, 191, 220)  # -22 °C, a colored "Nubes sin lluvia"


def _raster(cloud: tuple[int, int, int], ground: int = HOT_GROUND) -> Image.Image:
    pixels = np.empty((60, 60, 4), dtype=np.uint8)
    pixels[:] = (ground, ground, ground, 255)
    pixels[20:40, 20:40, :3] = cloud
    return Image.fromarray(pixels, "RGBA")


def test_mid_clouds_show_and_hot_ground_doesnt() -> None:
    layer = thin_clouds_layer(_raster((MID_CLOUD,) * 3), 120)
    alpha = np.array(layer.getchannel("A"))
    assert alpha[60, 60] > 80  # the cloud's center
    assert alpha[5, 5] == 0  # the ground


def test_colored_clouds_get_the_layer_under_them() -> None:
    alpha = np.array(thin_clouds_layer(_raster(CYAN), 120).getchannel("A"))
    assert alpha[60, 60] > 80


def test_clear_sky_has_no_layer() -> None:
    pixels = np.full((40, 40, 4), (HOT_GROUND, HOT_GROUND, HOT_GROUND, 255), dtype=np.uint8)
    assert thin_clouds_layer(Image.fromarray(pixels, "RGBA"), 80) is None


def test_a_cold_night_ground_isnt_taken_for_clouds() -> None:
    cold_ground = 145  # about +1 °C
    raster = _raster((MID_CLOUD,) * 3, ground=cold_ground)
    assert thin_clouds_start_level(raster) > cold_ground
    alpha = np.array(thin_clouds_layer(raster, 120).getchannel("A"))
    assert alpha[5, 5] == 0
    assert alpha[60, 60] > 40


def test_low_clouds_show_against_the_clear_ground() -> None:
    """A low cloud as warm as the ground elsewhere, colder than its own clear ground."""
    from custom_components.smn_ar.satellite import clear_ground_levels

    low_cloud = 120  # about +11 °C, far below the thin clouds' start
    today = _raster((low_cloud,) * 3)
    clear_days = [_raster((HOT_GROUND,) * 3) for _ in range(5)]
    ground = clear_ground_levels(clear_days)
    alpha = np.array(thin_clouds_layer(today, 120, ground=ground).getchannel("A"))
    assert alpha[60, 60] > 30
    assert alpha[5, 5] == 0
    assert thin_clouds_layer(today, 120) is None  # without the ground they can't be seen


def test_cold_patch_every_day_is_no_ground() -> None:
    from custom_components.smn_ar.satellite import clear_ground_levels

    ground = clear_ground_levels([_raster(CYAN) for _ in range(5)])
    assert ground[30, 30] > 250  # always cloudy there: no low clouds drawn against it
