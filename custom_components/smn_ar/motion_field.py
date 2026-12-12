"""A motion that varies across the map: each region's clouds or echoes, not one vector for all.

nowcast.estimate_motion gives the area one motion. Big systems don't move
as a block: one side can head E while the other turns NE, or a line can
rotate. Here the area is split into overlapping windows; each one's
shift is found by cross-correlation near the area's motion, and the
window vectors are smoothed and interpolated to every pixel. A window
with too little to track keeps the area's motion.

The forecast then moves each pixel back along the field, step by step
(semi-Lagrangian, as in radar nowcasting): the clouds can follow curves,
not only straight lines.

numpy only. CPU only, run it in an executor.
"""
from __future__ import annotations

from dataclasses import dataclass, field as dataclass_field
import math
import threading
from typing import Any

from .nowcast import (
    _MAX_MOTION_GAP_MINUTES,
    _MIN_MOTION_GAP_MINUTES,
    _MIN_MOTION_SCORE,
    _downsample,
    _subpixel,
    Field,
    Motion,
)

# Window side and how far from the area's motion a window may differ.
_WINDOW_KM = 130
_SEARCH_KMH = 30
# Without an area motion (its pairs disagreed: often regions that move
# differently), each window searches this far around standing still.
_SEARCH_KMH_ALONE = 80
# A window needs this share of active pixels to be tracked on its own.
_MIN_ACTIVE_SHARE = 0.05
_MAX_GRID_PX = 120  # bigger fields are block-averaged down first


@dataclass
class MotionField:
    """km/h towards the east and the north, one value per pixel of the field's frames."""

    east: Any
    north: Any
    km_per_px: float
    tracked: int  # windows with their own motion
    windows: int
    # _trace_float's whole steps, already taken: see there.
    _paths: dict[Any, list[tuple[Any, Any]]] = dataclass_field(default_factory=dict, init=False, repr=False, compare=False)
    # The GIF's and the MP4's drawings can take them at the same time.
    _paths_lock: threading.Lock = dataclass_field(
        default_factory=threading.Lock, init=False, repr=False, compare=False
    )


def _window_starts(size: int, window: int) -> list[int]:
    if size <= window:
        return [0]
    count = max(2, math.ceil((size - window) / (window / 2)) + 1)
    return [round(i * (size - window) / (count - 1)) for i in range(count)]


def _window_shift(
    a: Any, b: Any, y0: int, x0: int, window: int, guess: tuple[float, float], radius: int
) -> tuple[float, float] | None:
    """(dx, dy) px that moves `a` onto `b`'s window at (y0, x0), searched around `guess`."""
    import numpy as np

    block = b[y0 : y0 + window, x0 : x0 + window]
    if (block > 0).mean() < _MIN_ACTIVE_SHARE:
        return None
    block = block - block.mean()
    block_norm = float((block * block).sum())
    if block_norm == 0:
        return None
    pad = radius + int(max(abs(guess[0]), abs(guess[1]))) + 2
    padded = np.pad(a, pad)
    gx, gy = round(guess[0]), round(guess[1])
    scores: dict[tuple[int, int], float] = {}
    for dy in range(gy - radius, gy + radius + 1):
        for dx in range(gx - radius, gx + radius + 1):
            # b(x) = a(x - d): the older frame's block sits d behind.
            ys, xs = pad + y0 - dy, pad + x0 - dx
            part = padded[ys : ys + window, xs : xs + window]
            part = part - part.mean()
            norm = math.sqrt(float((part * part).sum()) * block_norm)
            scores[(dx, dy)] = float((part * block).sum()) / norm if norm else 0.0
    (dx, dy), score = max(scores.items(), key=lambda item: item[1])
    if score < _MIN_MOTION_SCORE:
        return None
    fx = dx + _subpixel(scores.get((dx - 1, dy), score), score, scores.get((dx + 1, dy), score))
    fy = dy + _subpixel(scores.get((dx, dy - 1), score), score, scores.get((dx, dy + 1), score))
    return fx, fy


def _interpolate(grid: Any, centers_y: list[float], centers_x: list[float], shape: tuple[int, int]) -> Any:
    """Bilinear from window centers to every pixel (flat beyond the outer centers)."""
    import numpy as np

    rows = np.array([np.interp(np.arange(shape[1]), centers_x, row) for row in grid])
    return np.array([np.interp(np.arange(shape[0]), centers_y, col) for col in rows.T]).T


def estimate_motion_field(field: Field, motion: Motion | None) -> MotionField | None:
    """Each region's motion, around the area's `motion` (nowcast.estimate_motion's), if any.

    None when there's no frame pair to measure on, or, without an area
    motion, no window could be tracked.
    """
    import numpy as np

    frames = [np.clip(frame - field.weak, 0, None) for frame in field.frames]
    if field.motion_mask is not None:
        frames = [np.where(field.motion_mask, 0, frame) for frame in frames]
    full_shape = frames[-1].shape
    factor = max(1, math.ceil(max(full_shape) / _MAX_GRID_PX))
    frames = [_downsample(frame, factor) for frame in frames]
    km_px = field.km_per_px * factor
    h, w = frames[-1].shape
    window = max(8, round(_WINDOW_KM / km_px))
    starts_y, starts_x = _window_starts(h, window), _window_starts(w, window)
    east0, north0 = motion.east_north_kmh if motion else (0.0, 0.0)
    search_kmh = _SEARCH_KMH if motion else _SEARCH_KMH_ALONE

    pairs = []
    for older, when in enumerate(field.times[:-1]):
        gap = (field.times[-1] - when).total_seconds() / 60
        if _MIN_MOTION_GAP_MINUTES <= gap <= _MAX_MOTION_GAP_MINUTES:
            pairs.append((older, gap / 60))
    if not pairs:
        return None

    grid_e = np.full((len(starts_y), len(starts_x)), east0)
    grid_n = np.full((len(starts_y), len(starts_x)), north0)
    own = np.zeros(grid_e.shape, dtype=bool)
    for iy, y0 in enumerate(starts_y):
        for ix, x0 in enumerate(starts_x):
            vectors = []
            for older, hours in pairs:
                guess = (east0 * hours / km_px, -north0 * hours / km_px)
                radius = max(2, math.ceil(search_kmh * hours / km_px))
                found = _window_shift(frames[older], frames[-1], y0, x0, min(window, h, w), guess, radius)
                if found is not None:
                    vectors.append((found[0] * km_px / hours, -found[1] * km_px / hours))
            # Most pairs must agree, as for the area's motion.
            if vectors and len(vectors) * 2 > len(pairs):
                grid_e[iy, ix] = float(np.median([e for e, _ in vectors]))
                grid_n[iy, ix] = float(np.median([n for _, n in vectors]))
                own[iy, ix] = True

    if motion is None:
        if not own.any():
            return None
        # The untracked windows take the tracked ones' mean.
        grid_e[~own], grid_n[~own] = grid_e[own].mean(), grid_n[own].mean()

    # Smooth: each window with its neighbors (a 3x3 mean), so one bad
    # match doesn't tear the clouds apart.
    def smooth(grid: Any) -> Any:
        padded = np.pad(grid, 1, mode="edge")
        return sum(padded[dy : dy + grid.shape[0], dx : dx + grid.shape[1]] for dy in range(3) for dx in range(3)) / 9

    grid_e, grid_n = smooth(grid_e), smooth(grid_n)
    centers_y = [(y0 + min(window, h) / 2) * factor for y0 in starts_y]
    centers_x = [(x0 + min(window, w) / 2) * factor for x0 in starts_x]
    if len(centers_y) == 1:
        centers_y, grid_e, grid_n = centers_y * 2, np.vstack([grid_e] * 2), np.vstack([grid_n] * 2)
        centers_y[1] += 1
    if len(centers_x) == 1:
        centers_x, grid_e, grid_n = centers_x * 2, np.hstack([grid_e] * 2), np.hstack([grid_n] * 2)
        centers_x[1] += 1
    return MotionField(
        east=_interpolate(grid_e, centers_y, centers_x, full_shape),
        north=_interpolate(grid_n, centers_y, centers_x, full_shape),
        km_per_px=field.km_per_px,
        tracked=int(own.sum()),
        windows=own.size,
    )


def _sample(array: Any, x: Any, y: Any) -> Any:
    """Bilinear sample of `array` at float pixel positions (clamped at the edges)."""
    import numpy as np

    h, w = array.shape
    x = np.clip(x, 0, w - 1)
    y = np.clip(y, 0, h - 1)
    x0, y0 = np.floor(x).astype(int), np.floor(y).astype(int)
    x1, y1 = np.minimum(x0 + 1, w - 1), np.minimum(y0 + 1, h - 1)
    fx, fy = x - x0, y - y0
    top = array[y0, x0] * (1 - fx) + array[y0, x1] * fx
    bottom = array[y1, x0] * (1 - fx) + array[y1, x1] * fx
    return top * (1 - fy) + bottom * fy


def _trace_float(shape: tuple[int, int], motion: MotionField, minutes: float, step_minutes: float) -> tuple[Any, Any, Any]:
    """(row, column of where each pixel's cloud was `minutes` earlier, as floats; mask of those inside the frame).

    Backward: each pixel looks where its cloud was, one step at a time
    along the motion found there.
    """
    import numpy as np

    h, w = shape
    # Whole steps, then what's left: the same path for every lead, so the
    # video's frames in between don't wobble as the step size changes.
    # Negative minutes trace forward: where each pixel's cloud will be.
    sign = 1 if minutes >= 0 else -1
    whole, rest = divmod(abs(minutes), step_minutes)
    whole = int(whole)
    # The whole steps are the same for every lead: each one is taken once
    # per field and kept (a video asks for ~100 leads, and redoing them
    # every time was most of the Radar's CPU).
    px_per_min_x = motion.east / 60 / motion.km_per_px
    px_per_min_y = -motion.north / 60 / motion.km_per_px

    def step(x: Any, y: Any, dt: float) -> tuple[Any, Any]:
        u = _sample(px_per_min_x, x, y)
        v = _sample(px_per_min_y, x, y)
        return x - u * dt, y - v * dt

    with motion._paths_lock:
        paths = motion._paths.setdefault((shape, step_minutes, sign), [])
        if not paths:
            y, x = np.mgrid[0:h, 0:w].astype(np.float64)
            paths.append((x, y))
        while len(paths) <= whole:
            paths.append(step(*paths[-1], sign * step_minutes))
        x, y = paths[whole]
    if rest > 1e-9:
        x, y = step(x, y, sign * rest)
    valid = (x >= 0) & (x <= w - 1) & (y >= 0) & (y <= h - 1)
    return y, x, valid


def _trace(shape: tuple[int, int], motion: MotionField, minutes: float, step_minutes: float) -> tuple[Any, Any, Any]:
    """_trace_float, rounded to whole pixels."""
    import numpy as np

    h, w = shape
    y, x, valid = _trace_float(shape, motion, minutes, step_minutes)
    xi = np.clip(np.rint(x).astype(int), 0, w - 1)
    yi = np.clip(np.rint(y).astype(int), 0, h - 1)
    return yi, xi, valid


def advect(frame: Any, motion: MotionField, minutes: float, step_minutes: float = 10) -> tuple[Any, Any]:
    """(`frame` carried `minutes` ahead along the field, mask of pixels that came from inside it)."""
    import numpy as np

    yi, xi, valid = _trace(frame.shape, motion, minutes, step_minutes)
    return np.where(valid, frame[yi, xi], 0), valid


def advect_image(image: Any, motion: MotionField, minutes: float, step_minutes: float = 10) -> Any:
    """A PIL image carried `minutes` ahead along the field; transparent where nothing came from.

    Sampled between pixels (bilinear), not rounded to whole ones: the
    video's frames in between move the clouds a fraction of a pixel each,
    and rounding made them advance in jerks.
    """
    import numpy as np
    from PIL import Image

    pixels = np.asarray(image.convert("RGBA")).astype(np.float64)
    y, x, valid = _trace_float(pixels.shape[:2], motion, minutes, step_minutes)
    moved = np.stack([_sample(pixels[..., c], x, y) for c in range(4)], axis=-1)
    moved[~valid] = 0
    return Image.fromarray(np.clip(np.rint(moved), 0, 255).astype(np.uint8), "RGBA")


def mean_motion(motion: MotionField, source: str) -> Motion:
    """The field's average, as one motion (the banner's arrow)."""
    east, north = float(motion.east.mean()), float(motion.north.mean())
    return Motion(
        speed_kmh=round(math.hypot(east, north), 1),
        toward_deg=round(math.degrees(math.atan2(east, north)) % 360),
        source=source,
    )
