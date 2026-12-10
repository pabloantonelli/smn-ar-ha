"""How far ahead does sliding the infrared along its motion still work?

For past storm situations (GIBS keeps ~90 days), take the frames the
nowcast would have had at t0, estimate the motion like the integration
does (nowcast.estimate_motion), slide the t0 frame along it and compare
with what the satellite actually showed 10..120 min later. Persistence
(the t0 frame left where it is) is the baseline to beat.

Scores, summed over all cases, for cold tops >= -58 °C (rain) and
>= -62 °C (storm):
- CSI: hits / (hits + misses + false alarms), pixel by pixel.
- FSS at 20 and 40 km: same, but forgiving a miss by less than the
  neighborhood. FSS above 0.5 + f/2 (f: the share of pixels that are
  cold) is the usual "useful" mark.

Run (tiles are cached in --cache, so a second run is fast):
  PYTHONPATH=. uv run --python 3.13 --with pytest-homeassistant-custom-component \
      --with numpy --with pillow python scripts/backtest_ir_extrapolation.py
"""
from __future__ import annotations

import argparse
import asyncio
import io
import json
import math
import os
import random
from datetime import datetime, timedelta, timezone

import aiohttp
import numpy as np
from PIL import Image

from custom_components.smn_ar.const import (
    GIBS_LAYER_INFRARED,
    GIBS_MATRIX_SET_INFRARED,
    GIBS_MAX_ZOOM_INFRARED,
    GIBS_TILE_URL_TEMPLATE,
    NOWCAST_AREA_RADIUS_KM,
    RADAR_TILE_SIZE,
)
from custom_components.smn_ar.nowcast import (
    IR_RAIN_COLDNESS,
    IR_STORM_COLDNESS,
    _IR_WEAK_COLDNESS,
    SOURCE_SATELLITE,
    Field,
    decode_infrared,
    estimate_motion,
    km_per_pixel,
)
from custom_components.smn_ar.motion_field import advect, estimate_motion_field
from custom_components.smn_ar.radar import _deg2pixel

ZOOM = GIBS_MAX_ZOOM_INFRARED
LOCATIONS = {
    "Córdoba": (-31.42, -64.18),
    "Rosario": (-32.95, -60.65),
    "Buenos Aires": (-34.60, -58.40),
    "Resistencia": (-27.45, -58.99),
    "Tucumán": (-26.80, -65.20),
    "Santa Rosa": (-36.62, -64.29),
}
PAST_SLOTS = 8  # what fetch_infrared_field looks back over
LEADS = list(range(10, 121, 10))
THRESHOLDS = {"lluvia (-58 °C)": IR_RAIN_COLDNESS, "tormenta (-62 °C)": IR_STORM_COLDNESS}
SCALES_KM = (20, 40)
METHODS = ("campo", "desplazado", "quieto")


class Tiles:
    def __init__(self, session: aiohttp.ClientSession, cache: str) -> None:
        self.session = session
        self.cache = cache
        self.semaphore = asyncio.Semaphore(12)
        os.makedirs(cache, exist_ok=True)

    async def get(self, when: datetime, x: int, y: int) -> Image.Image | None:
        stamp = when.strftime("%Y-%m-%dT%H:%M:%SZ")
        path = os.path.join(self.cache, f"{stamp.replace(':', '')}_{ZOOM}_{x}_{y}.png")
        if os.path.exists(path):
            if os.path.getsize(path) == 0:
                return None
            return Image.open(path).convert("RGBA")
        url = GIBS_TILE_URL_TEMPLATE.format(
            layer=GIBS_LAYER_INFRARED, time=stamp, matrix_set=GIBS_MATRIX_SET_INFRARED, z=ZOOM, x=x, y=y
        )
        data = b""
        for attempt in range(3):
            try:
                async with self.semaphore:
                    async with self.session.get(url, timeout=aiohttp.ClientTimeout(total=20)) as resp:
                        if resp.status == 200:
                            data = await resp.read()
                        break
            except (aiohttp.ClientError, asyncio.TimeoutError):
                await asyncio.sleep(1 + attempt)
        image = None
        if data:
            image = Image.open(io.BytesIO(data)).convert("RGBA")
            if not image.getchannel("A").getbbox():  # GIBS' empty tile: no data at that time
                image, data = None, b""
        with open(path, "wb") as f:
            f.write(data)
        return image

    async def area(self, when: datetime, lat: float, lon: float) -> np.ndarray | None:
        """Coldness over the nowcast's square around a point, like _fetch_area + decode_infrared."""
        half = math.ceil(NOWCAST_AREA_RADIUS_KM / km_per_pixel(lat, ZOOM))
        cx, cy = _deg2pixel(lat, lon, ZOOM)
        left, top = round(cx) - half, round(cy) - half
        tx0, tx1 = left // RADAR_TILE_SIZE, (left + 2 * half) // RADAR_TILE_SIZE
        ty0, ty1 = top // RADAR_TILE_SIZE, (top + 2 * half) // RADAR_TILE_SIZE
        positions = [(tx, ty) for tx in range(tx0, tx1 + 1) for ty in range(ty0, ty1 + 1)]
        tiles = await asyncio.gather(*(self.get(when, tx, ty) for tx, ty in positions))
        if any(t is None for t in tiles):
            return None
        raw = Image.new("RGBA", ((tx1 - tx0 + 1) * RADAR_TILE_SIZE, (ty1 - ty0 + 1) * RADAR_TILE_SIZE))
        for (tx, ty), tile in zip(positions, tiles):
            raw.paste(tile, ((tx - tx0) * RADAR_TILE_SIZE, (ty - ty0) * RADAR_TILE_SIZE))
        ox, oy = left - tx0 * RADAR_TILE_SIZE, top - ty0 * RADAR_TILE_SIZE
        return decode_infrared(raw.crop((ox, oy, ox + 2 * half, oy + 2 * half)))


def shift(frame: np.ndarray, dx: int, dy: int) -> tuple[np.ndarray, np.ndarray]:
    """(frame moved by dx, dy pixels, mask of the pixels that came from inside it)."""
    h, w = frame.shape
    out = np.zeros_like(frame)
    valid = np.zeros(frame.shape, dtype=bool)
    ys, yd = (slice(0, h - dy), slice(dy, h)) if dy >= 0 else (slice(-dy, h), slice(0, h + dy))
    xs, xd = (slice(0, w - dx), slice(dx, w)) if dx >= 0 else (slice(-dx, w), slice(0, w + dx))
    if abs(dx) < w and abs(dy) < h:
        out[yd, xd] = frame[ys, xs]
        valid[yd, xd] = True
    return out, valid


def box_mean(binary: np.ndarray, size: int) -> np.ndarray:
    """Share of 1s in the size×size window around each pixel (edges padded with 0)."""
    pad = size // 2
    padded = np.pad(binary.astype(np.float64), pad)
    s = padded.cumsum(0).cumsum(1)
    s = np.pad(s, ((1, 0), (1, 0)))
    h, w = binary.shape
    total = s[size : size + h, size : size + w] - s[:h, size : size + w] - s[size : size + h, :w] + s[:h, :w]
    return total / (size * size)


class Score:
    def __init__(self) -> None:
        self.hits = self.misses = self.false = 0
        self.fss_num = {s: 0.0 for s in SCALES_KM}
        self.fss_den = {s: 0.0 for s in SCALES_KM}
        self.observed = 0
        self.pixels = 0

    def add(self, forecast: np.ndarray, observed: np.ndarray, valid: np.ndarray, km_px: float) -> None:
        f, o = forecast & valid, observed & valid
        self.hits += int((f & o).sum())
        self.misses += int((~f & o).sum())
        self.false += int((f & ~o).sum())
        self.observed += int(o.sum())
        self.pixels += int(valid.sum())
        for scale in SCALES_KM:
            size = max(1, round(scale / km_px)) | 1
            pf, po = box_mean(f, size)[valid], box_mean(o, size)[valid]
            self.fss_num[scale] += float(((pf - po) ** 2).sum())
            self.fss_den[scale] += float((pf**2).sum() + (po**2).sum())

    def csi(self) -> float:
        total = self.hits + self.misses + self.false
        return self.hits / total if total else float("nan")

    def fss(self, scale: int) -> float:
        den = self.fss_den[scale]
        return 1 - self.fss_num[scale] / den if den else float("nan")

    def useful(self) -> float:
        return 0.5 + (self.observed / self.pixels) / 2 if self.pixels else float("nan")


async def screen(tiles: Tiles, start: datetime, end: datetime, step_h: int) -> dict[str, list[tuple[datetime, float]]]:
    """Each location's share of rain-cold pixels every step_h hours."""
    times = []
    t = start
    while t <= end:
        times.append(t)
        t += timedelta(hours=step_h)
    found: dict[str, list[tuple[datetime, float]]] = {name: [] for name in LOCATIONS}

    async def one(when: datetime) -> None:
        for name, (lat, lon) in LOCATIONS.items():
            area = await tiles.area(when, lat, lon)
            if area is not None:
                found[name].append((when, float((area >= IR_RAIN_COLDNESS).mean())))

    for i in range(0, len(times), 24):
        await asyncio.gather(*(one(when) for when in times[i : i + 24]))
        print(f"  cribado {min(i + 24, len(times))}/{len(times)}", flush=True)
    return found


def pick_cases(found: dict[str, list[tuple[datetime, float]]], min_share: float, per_location: int) -> list[tuple[str, datetime]]:
    rng = random.Random(1)
    cases = []
    for name, rows in found.items():
        candidates = [when for when, share in rows if share >= min_share]
        rng.shuffle(candidates)
        chosen: list[datetime] = []
        for when in candidates:
            if all(abs((when - other).total_seconds()) >= 6 * 3600 for other in chosen):
                chosen.append(when)
            if len(chosen) >= per_location:
                break
        cases += [(name, when) for when in sorted(chosen)]
    return cases


async def run_case(tiles: Tiles, name: str, t0: datetime) -> dict | None:
    lat, lon = LOCATIONS[name]
    past_times = [t0 - timedelta(minutes=10 * i) for i in reversed(range(PAST_SLOTS))]
    future_times = [t0 + timedelta(minutes=lead) for lead in LEADS]
    areas = await asyncio.gather(*(tiles.area(t, lat, lon) for t in past_times + future_times))
    past = [(t, a) for t, a in zip(past_times, areas[:PAST_SLOTS]) if a is not None]
    future = dict(zip(LEADS, areas[PAST_SLOTS:]))
    if not past or past[-1][0] != t0:
        return None
    km_px = km_per_pixel(lat, ZOOM)
    field = Field(
        source=SOURCE_SATELLITE,
        times=[t for t, _ in past],
        frames=[a for _, a in past],
        km_per_px=km_px,
        location=(0, 0),
        rain=IR_RAIN_COLDNESS,
        storm=IR_STORM_COLDNESS,
        weak=_IR_WEAK_COLDNESS,
    )
    motion = estimate_motion(field)
    flow = estimate_motion_field(field, motion)
    return {"name": name, "t0": t0, "motion": motion, "flow": flow, "last": past[-1][1], "future": future, "km_px": km_px}


def evaluate(cases: list[dict]) -> dict:
    results: dict = {}
    for label, threshold in THRESHOLDS.items():
        for group in ("con movimiento", "todos"):
            for method in METHODS:
                for lead in LEADS:
                    results[(label, group, method, lead)] = Score()
    for case in cases:
        motion = case["motion"]
        east, north = motion.east_north_kmh if motion else (0.0, 0.0)
        for lead in LEADS:
            observed = case["future"].get(lead)
            if observed is None:
                continue
            dx = round(east * lead / 60 / case["km_px"])
            dy = round(-north * lead / 60 / case["km_px"])
            moved, valid = shift(case["last"], dx, dy)
            flowed = moved
            if case["flow"] is not None:
                flowed, flow_valid = advect(case["last"], case["flow"], lead)
                valid = valid & flow_valid  # the same pixels for every method
            for label, threshold in THRESHOLDS.items():
                for method, forecast in (("campo", flowed), ("desplazado", moved), ("quieto", case["last"])):
                    groups = ["todos"] + (["con movimiento"] if motion else [])
                    for group in groups:
                        results[(label, group, method, lead)].add(
                            forecast >= threshold, observed >= threshold, valid, case["km_px"]
                        )
    return results


def report(cases: list[dict], results: dict) -> None:
    with_motion = [c for c in cases if c["motion"]]
    speeds = sorted(c["motion"].speed_kmh for c in with_motion)
    print(f"\nCasos: {len(cases)}; con movimiento medido: {len(with_motion)}", end="")
    if speeds:
        print(f" (velocidad mediana {speeds[len(speeds) // 2]:.0f} km/h)")
    flows = [c["flow"] for c in cases if c["flow"] is not None]
    if flows:
        tracked = sum(f.tracked for f in flows) / sum(f.windows for f in flows)
        print(f"Ventanas con movimiento propio: {tracked:.0%}")
    for label in THRESHOLDS:
        for group in ("con movimiento", "todos"):
            print(f"\n== {label}, {group} ==")
            print("lead | CSI campo desp quieto | FSS20 campo desp quieto | FSS40 campo desp quieto | útil≥")
            for lead in LEADS:
                c, m, p = (results[(label, group, method, lead)] for method in METHODS)
                print(
                    f"{lead:4d} | {c.csi():9.3f} {m.csi():.3f} {p.csi():6.3f}"
                    f" | {c.fss(20):11.3f} {m.fss(20):.3f} {p.fss(20):6.3f}"
                    f" | {c.fss(40):11.3f} {m.fss(40):.3f} {p.fss(40):6.3f} | {m.useful():.3f}"
                )


async def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--days", type=int, default=85)
    parser.add_argument("--per-location", type=int, default=40)
    parser.add_argument("--min-share", type=float, default=0.02)
    parser.add_argument("--cache", default=os.path.expanduser("~/.cache/smn_ar_gibs_ir"))
    parser.add_argument("--json", help="write the per-lead scores here")
    args = parser.parse_args()

    end = datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=0) - timedelta(hours=3)
    start = end - timedelta(days=args.days)
    async with aiohttp.ClientSession(headers={"User-Agent": "smn-ar-ha-backtest"}) as session:
        tiles = Tiles(session, args.cache)
        print(f"Cribando {start:%Y-%m-%d} → {end:%Y-%m-%d} cada 3 h…", flush=True)
        found = await screen(tiles, start, end, 3)
        picked = pick_cases(found, args.min_share, args.per_location)
        print(f"{len(picked)} situaciones con nubes de lluvia en el área", flush=True)
        cases = []
        for i in range(0, len(picked), 8):
            batch = await asyncio.gather(*(run_case(tiles, n, t) for n, t in picked[i : i + 8]))
            cases += [c for c in batch if c]
            print(f"  casos {min(i + 8, len(picked))}/{len(picked)}", flush=True)
    results = evaluate(cases)
    report(cases, results)
    if args.json:
        rows = [
            {"umbral": k[0], "grupo": k[1], "método": k[2], "lead": k[3], "csi": s.csi(),
             "fss20": s.fss(20), "fss40": s.fss(40), "útil": s.useful()}
            for k, s in results.items()
        ]
        with open(args.json, "w") as f:
            json.dump(rows, f, ensure_ascii=False, indent=1)


if __name__ == "__main__":
    asyncio.run(main())
