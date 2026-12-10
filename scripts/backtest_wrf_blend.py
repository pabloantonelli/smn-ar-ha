"""Does blending in the SMN's WRF help the radar forecast frames?

Same cases and scores as backtest_ir_extrapolation.py: for each past
storm situation, the infrared at t0 is carried ahead along its motion
field (motion_field.advect) and compared with what the satellite showed
10..120 min later. Here the WRF-SMN 4 km forecast (AWS Open Data,
bucket smn-ar-wrf, CC BY 2.5 AR) joins in:

- wrf: the WRF's rain in the hour around the valid time (mm/h above a
  threshold) where the cold tops will be. Only runs already published at
  t0 (init at least 4 h before), like the camera would have had them.
- mezcla τ: smoothed probabilities, extrapolation weight exp(-lead/τ),
  the WRF's the rest. "campo liso" is the same with weight 1: the fair
  baseline (same smoothing and cut).

The WRF has no clouds, only rain: comparing its rain with cold tops is
rough, so several rain thresholds are tried.

Run after backtest_ir_extrapolation.py (its tile cache):
  PYTHONPATH=. uv run --python 3.13 --with pytest-homeassistant-custom-component \\
      --with numpy --with pillow --with h5py --with fsspec --with requests --with aiohttp --with scipy \\
      python scripts/backtest_wrf_blend.py
"""
from __future__ import annotations

import argparse
import asyncio
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import math
import os
import sys

import aiohttp
import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import backtest_ir_extrapolation as ir  # noqa: E402

from custom_components.smn_ar.const import NOWCAST_AREA_RADIUS_KM  # noqa: E402
from custom_components.smn_ar.motion_field import advect  # noqa: E402
from custom_components.smn_ar.nowcast import km_per_pixel  # noqa: E402
from custom_components.smn_ar.radar import _deg2pixel  # noqa: E402

WRF_URL = (
    "https://smn-ar-wrf.s3.us-west-2.amazonaws.com/DATA/WRF/DET/"
    "{init:%Y/%m/%d/%H}/WRFDETAR_01H_{init:%Y%m%d_%H}_{lead:03d}.nc"
)
WRF_INITS_H = (0, 6, 12, 18)
WRF_DELAY = timedelta(hours=4)
RAIN_MM_H = (0.1, 0.5, 1.0, 2.0, 5.0)
TAUS = (60, 120)
SMOOTH_KM = 20
CUT = 0.5


def wrf_init_for(t0: datetime) -> datetime:
    ready = t0 - WRF_DELAY
    init = ready.replace(minute=0, second=0, microsecond=0)
    while init.hour not in WRF_INITS_H:
        init -= timedelta(hours=1)
    return init


class Wrf:
    def __init__(self, cache: str) -> None:
        self.cache = cache
        os.makedirs(cache, exist_ok=True)

    def _read(self, url: str, names: tuple[str, ...]) -> list[np.ndarray] | None:
        import fsspec
        import h5py

        try:
            with fsspec.filesystem("http").open(url, block_size=512 * 1024, cache_type="readahead") as f:
                with h5py.File(f, "r") as h:
                    return [np.asarray(h[name][0] if h[name].ndim == 3 else h[name][:], dtype=np.float32) for name in names]
        except (FileNotFoundError, OSError):
            return None

    def latlon(self, init: datetime) -> tuple[np.ndarray, np.ndarray]:
        path = os.path.join(self.cache, "latlon.npz")
        if os.path.exists(path):
            data = np.load(path)
            return data["lat"], data["lon"]
        lat, lon = self._read(WRF_URL.format(init=init, lead=1), ("lat", "lon"))
        np.savez_compressed(path, lat=lat, lon=lon)
        return lat, lon

    def hourly(self, init: datetime, lead_h: int) -> np.ndarray | None:
        """Rain in the hour ending init + lead_h (mm), the whole grid."""
        path = os.path.join(self.cache, f"{init:%Y%m%d%H}_{lead_h:03d}.npz")
        if os.path.exists(path):
            data = np.load(path)
            return data["pp"] if data["pp"].size else None
        got = self._read(WRF_URL.format(init=init, lead=lead_h), ("PP",))
        pp = got[0] if got else np.zeros(0, dtype=np.float32)
        np.savez_compressed(path, pp=pp)
        return pp if pp.size else None


def area_latlon(lat: float, lon: float) -> tuple[np.ndarray, np.ndarray]:
    """Lat/lon of each pixel of the nowcast area around a point (as Tiles.area crops it)."""
    zoom = ir.ZOOM
    half = math.ceil(NOWCAST_AREA_RADIUS_KM / km_per_pixel(lat, zoom))
    cx, cy = _deg2pixel(lat, lon, zoom)
    left, top = round(cx) - half, round(cy) - half
    n = 256 * 2.0**zoom
    xs = (left + np.arange(2 * half) + 0.5) / n
    ys = (top + np.arange(2 * half) + 0.5) / n
    lons = xs * 360 - 180
    lats = np.degrees(np.arctan(np.sinh(np.pi * (1 - 2 * ys))))
    return np.meshgrid(lats, lons, indexing="ij")


def regrid_index(wrf_lat: np.ndarray, wrf_lon: np.ndarray, lats: np.ndarray, lons: np.ndarray) -> np.ndarray:
    """Flat index of the nearest WRF cell for each area pixel."""
    from scipy.spatial import cKDTree

    box = (
        (wrf_lat > lats.min() - 0.5) & (wrf_lat < lats.max() + 0.5)
        & (wrf_lon > lons.min() - 0.5) & (wrf_lon < lons.max() + 0.5)
    )
    flat = np.flatnonzero(box)
    coslat = math.cos(math.radians(float(lats.mean())))
    tree = cKDTree(np.column_stack([wrf_lat.ravel()[flat], wrf_lon.ravel()[flat] * coslat]))
    _, nearest = tree.query(np.column_stack([lats.ravel(), lons.ravel() * coslat]))
    return flat[nearest].reshape(lats.shape)


def wrf_rain_for(wrf: Wrf, case: dict, index: np.ndarray) -> dict[int, np.ndarray]:
    """{lead minutes: WRF rain (mm/h) on the area}, for the hour that holds each valid time."""
    init = wrf_init_for(case["t0"])
    out = {}
    for lead in ir.LEADS:
        valid = case["t0"] + timedelta(minutes=lead)
        hour_end = valid.replace(minute=0, second=0, microsecond=0) + (timedelta(hours=1) if valid.minute else timedelta())
        lead_h = round((hour_end - init).total_seconds() / 3600)
        pp = wrf.hourly(init, lead_h)
        if pp is not None:
            out[lead] = pp.ravel()[index]
    return out


def evaluate(cases: list[dict]) -> dict:
    results: dict = {}

    def score(key: tuple) -> ir.Score:
        return results.setdefault(key, ir.Score())

    for case in cases:
        km_px = case["km_px"]
        size = max(1, round(SMOOTH_KM / km_px)) | 1
        for lead in ir.LEADS:
            observed = case["future"].get(lead)
            rain = case["wrf"].get(lead)
            if observed is None or rain is None or case["flow"] is None:
                continue
            flowed, valid = advect(case["last"], case["flow"], lead)
            for label, threshold in ir.THRESHOLDS.items():
                obs = observed >= threshold
                p_ext = ir.box_mean(flowed >= threshold, size)
                score((label, "campo", lead)).add(flowed >= threshold, obs, valid, km_px)
                score((label, "campo liso", lead)).add(p_ext >= CUT, obs, valid, km_px)
                for mm in RAIN_MM_H:
                    p_wrf = ir.box_mean(rain >= mm, size)
                    score((label, f"wrf {mm}", lead)).add(rain >= mm, obs, valid, km_px)
                    for tau in TAUS:
                        w = math.exp(-lead / tau)
                        blend = w * p_ext + (1 - w) * p_wrf
                        score((label, f"mezcla τ{tau} {mm}", lead)).add(blend >= CUT, obs, valid, km_px)
    return results


def report(results: dict) -> None:
    methods = sorted({k[1] for k in results}, key=lambda m: (not m.startswith("campo"), m))
    for label in ir.THRESHOLDS:
        print(f"\n== {label}: FSS 20 km (CSI) por minutos de anticipación ==")
        shown = [lead for lead in ir.LEADS if lead in (10, 30, 60, 90, 120)]
        print(f"{'método':22s} " + " ".join(f"{lead:>13d}" for lead in shown))
        for method in methods:
            cells = []
            for lead in shown:
                s = results.get((label, method, lead))
                cells.append(f"{s.fss(20):.3f} ({s.csi():.2f})" if s else " " * 13)
            print(f"{method:22s} " + " ".join(cells))


async def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--days", type=int, default=85)
    parser.add_argument("--per-location", type=int, default=40)
    parser.add_argument("--min-share", type=float, default=0.02)
    parser.add_argument("--cache", default=os.path.expanduser("~/.cache/smn_ar_gibs_ir"))
    parser.add_argument("--wrf-cache", default=os.path.expanduser("~/.cache/smn_ar_wrf"))
    args = parser.parse_args()

    end = datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=0) - timedelta(hours=3)
    start = end - timedelta(days=args.days)
    async with aiohttp.ClientSession(headers={"User-Agent": "smn-ar-ha-backtest"}) as session:
        tiles = ir.Tiles(session, args.cache)
        found = await ir.screen(tiles, start, end, 3)
        picked = ir.pick_cases(found, args.min_share, args.per_location)
        cases = []
        for i in range(0, len(picked), 8):
            batch = await asyncio.gather(*(ir.run_case(tiles, n, t) for n, t in picked[i : i + 8]))
            cases += [c for c in batch if c]
    print(f"{len(cases)} casos; WRF…", flush=True)

    wrf = Wrf(args.wrf_cache)
    wrf_lat, wrf_lon = wrf.latlon(wrf_init_for(cases[0]["t0"]))
    indexes = {name: regrid_index(wrf_lat, wrf_lon, *area_latlon(lat, lon)) for name, (lat, lon) in ir.LOCATIONS.items()}
    with ThreadPoolExecutor(8) as pool:
        rains = list(pool.map(lambda c: wrf_rain_for(wrf, c, indexes[c["name"]]), cases))
    for case, rain in zip(cases, rains):
        case["wrf"] = rain
    print(f"con WRF: {sum(1 for c in cases if c['wrf'])}", flush=True)
    report(evaluate(cases))


if __name__ == "__main__":
    asyncio.run(main())
