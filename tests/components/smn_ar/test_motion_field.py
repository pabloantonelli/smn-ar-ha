"""A motion that varies across the map."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import numpy as np

from custom_components.smn_ar.motion_field import advect, estimate_motion_field
from custom_components.smn_ar.nowcast import SOURCE_SATELLITE, Field, Motion, estimate_motion

T0 = datetime(2026, 12, 1, 18, 0, tzinfo=timezone.utc)
SIZE = 200
KM_PX = 2.0


def _blob(cx: float, cy: float, radius: float = 10) -> np.ndarray:
    y, x = np.mgrid[0:SIZE, 0:SIZE]
    return np.where((x - cx) ** 2 + (y - cy) ** 2 <= radius**2, 60.0, 0.0)


def _field(frames: list[np.ndarray]) -> Field:
    return Field(
        source=SOURCE_SATELLITE,
        times=[T0 - timedelta(minutes=10 * (len(frames) - 1 - i)) for i in range(len(frames))],
        frames=frames,
        km_per_px=KM_PX,
        location=(SIZE / 2, SIZE / 2),
        rain=58,
        storm=62,
        weak=40,
    )


def test_two_cells_moving_apart_each_keep_their_own_motion() -> None:
    """West cell to the E at 36 km/h, east cell to the N at 36 km/h (3 px per 10 min)."""
    frames = [_blob(40 + 3 * i, 100) + _blob(150, 120 - 3 * i) for i in range(6)]
    field = _field(frames)
    motion = estimate_motion(field)
    flow = estimate_motion_field(field, motion)
    assert flow is not None and flow.tracked >= 2
    # Near each cell, its own heading.
    assert flow.east[100, 55] > abs(flow.north[100, 55])
    assert flow.north[105, 150] > abs(flow.east[105, 150])


def test_uniform_field_is_a_plain_shift() -> None:
    frame = _blob(100, 100)
    flow = estimate_motion_field(_field([frame, frame]), Motion(speed_kmh=0, toward_deg=0, source="t"))
    assert flow is None  # 10 min apart: no pair to measure on

    flow = estimate_motion_field(_field([frame] * 4), Motion(speed_kmh=60, toward_deg=90, source="t"))
    flow.east[:] = 60.0  # 30 px/h to the E
    flow.north[:] = 0.0
    moved, valid = advect(frame, flow, 60)
    assert moved[100, 130] == 60 and moved[100, 100] == 0
    assert not valid[:, :25].any() and valid[:, 40:].all()


def test_advect_image_moves_by_fractions_of_a_pixel() -> None:
    """The video's frames in between: a cloud moves a bit each, not in whole-pixel jerks."""
    import numpy as np
    from PIL import Image

    from custom_components.smn_ar.motion_field import MotionField, advect_image

    pixels = np.zeros((20, 40, 4), np.uint8)
    pixels[8:12, 10:14] = (255, 0, 0, 255)
    image = Image.fromarray(pixels, "RGBA")
    shape = (20, 40)
    # One pixel every 10 minutes, to the east.
    field = MotionField(east=np.full(shape, 6.0), north=np.zeros(shape), km_per_px=1.0, tracked=1, windows=1)

    def centroid(img: Image.Image) -> float:
        red = np.asarray(img)[..., 0].astype(float)
        return float((red.sum(0) * np.arange(red.shape[1])).sum() / red.sum())

    positions = [centroid(advect_image(image, field, minutes)) for minutes in (0, 2.5, 5, 7.5, 10)]
    steps = np.diff(positions)
    assert np.allclose(steps, 0.25, atol=0.05)


def test_traces_reuse_their_whole_steps() -> None:
    """Every lead gives the same path whether the field already took its steps or not."""
    import numpy as np

    from custom_components.smn_ar.motion_field import MotionField, _trace_float

    rng = np.random.default_rng(1)
    shape = (40, 50)

    def fresh() -> MotionField:
        return MotionField(
            east=rng.normal(40, 15, shape), north=rng.normal(-10, 15, shape), km_per_px=2.1, tracked=1, windows=1
        )

    field = fresh()
    leads = (120, 7.5, 0, 35, -6, -10, 100, 2.5)
    shared = [_trace_float(shape, field, minutes, 10) for minutes in leads]
    for minutes, (y, x, valid) in zip(leads, shared):
        alone = MotionField(east=field.east, north=field.north, km_per_px=2.1, tracked=1, windows=1)
        y2, x2, valid2 = _trace_float(shape, alone, minutes, 10)
        assert np.array_equal(y, y2) and np.array_equal(x, x2) and np.array_equal(valid, valid2)
