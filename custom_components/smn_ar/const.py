"""Constants for the SMN integration."""
from typing import Final

from homeassistant.components.weather import (
    ATTR_CONDITION_CLEAR_NIGHT,
    ATTR_CONDITION_CLOUDY,
    ATTR_CONDITION_FOG,
    ATTR_CONDITION_LIGHTNING_RAINY,
    ATTR_CONDITION_PARTLYCLOUDY,
    ATTR_CONDITION_POURING,
    ATTR_CONDITION_RAINY,
    ATTR_CONDITION_SNOWY,
    ATTR_CONDITION_SNOWY_RAINY,
    ATTR_CONDITION_SUNNY,
    ATTR_CONDITION_WINDY,
    ATTR_FORECAST_CONDITION,
    ATTR_FORECAST_NATIVE_PRECIPITATION,
    ATTR_FORECAST_NATIVE_TEMP,
    ATTR_FORECAST_NATIVE_TEMP_LOW,
    ATTR_FORECAST_NATIVE_WIND_SPEED,
    ATTR_FORECAST_TIME,
)

DOMAIN: Final = "smn_ar"

# Fired whenever the set of avisos a muy corto plazo for the configured
# location changes (a new one appears, or an existing one is lifted) — lets
# automations react immediately instead of polling the summary sensor.
EVENT_SHORTTERM_ALERT_CHANGED: Final = f"{DOMAIN}_shortterm_alert_changed"

# Config keys
CONF_PROXY_URL: Final = "proxy_url"
CONF_LOCATION_ID: Final = "location_id"
# Options: radius around the configured location within which a short-term
# warning (aviso a muy corto plazo) turns on the proximity-based alerts.
CONF_ALERT_RADIUS_KM: Final = "alert_radius_km"
DEFAULT_ALERT_RADIUS_KM: Final = 30
# Older option (only "Granizo cercano" used it), still honored as a fallback.
CONF_HAIL_RADIUS_KM: Final = "hail_radius_km"

# Default local address of the "smn-proxy" HA add-on (see addons/smn_proxy).
# The add-on solves SMN's Cloudflare challenge and forwards requests to ws1
# with a valid JWT, since ws1.smn.gob.ar rejects unauthenticated requests
# (the old ws2.smn.gob.ar token endpoint used by earlier versions of this
# integration was decommissioned and no longer resolves).
DEFAULT_PROXY_URL: Final = "http://localhost:6942"

# API paths, relative to the configured proxy base URL (proxy exposes them
# under /smn/v1/... mirroring https://ws1.smn.gob.ar/v1/...)
API_PATH_PREFIX: Final = "/smn/v1"
API_COORD_PATH: Final = f"{API_PATH_PREFIX}/georef/location/coord"
API_FORECAST_PATH: Final = f"{API_PATH_PREFIX}/forecast/location"
API_WEATHER_PATH: Final = f"{API_PATH_PREFIX}/weather/location"
API_ALERT_PATH: Final = f"{API_PATH_PREFIX}/warning/alert/location"
API_SHORTTERM_ALERT_PATH: Final = f"{API_PATH_PREFIX}/warning/shortterm/location"
# Nationwide avisos a muy corto plazo (no location filter) — same data as
# smn.gob.ar's "Resumen por provincia", each aviso already includes a
# structured "provinces" field to group by.
API_SHORTTERM_NATIONWIDE_PATH: Final = f"{API_PATH_PREFIX}/warning/shortterm/"
API_HEAT_WARNING_PATH: Final = f"{API_PATH_PREFIX}/warning/heat/area"
API_COLD_WARNING_PATH: Final = f"{API_PATH_PREFIX}/warning/cold/area"
API_SUN_PATH: Final = f"{API_PATH_PREFIX}/sun/location"
API_GEOREF_PATH: Final = f"{API_PATH_PREFIX}/georef/location"

# Radar imagery: NOT sourced from SMN. mapa.smn.gob.ar sits behind a
# separate Cloudflare bot-management challenge that couldn't be solved
# reliably from a headless browser (see addons/smn_proxy/README.md), and
# smn.gob.ar's robots.txt explicitly disallows Claude/Anthropic bots.
# Instead this uses RainViewer's public Weather Maps API (no key needed,
# free for personal/community use per https://www.rainviewer.com/api.html,
# requires attribution "Weather data by RainViewer" — shown as the
# radar camera's attribution). It only covers precipitation radar, not
# satellite imagery.
RAINVIEWER_INDEX_URL: Final = "https://api.rainviewer.com/public/weather-maps.json"
# Basemap tiles so the radar mosaic shows a recognizable map underneath
# instead of a blank square when there's no precipitation. CARTO's free
# anonymous basemap CDN was retired (now requires an API key), so this uses
# OpenStreetMap's standard tile server directly instead — no key needed,
# but their usage policy requires a proper identifying User-Agent (set in
# radar.py) and discourages heavy automated use. Volume here is low (9
# tiles, only fetched lazily when the camera is actually viewed, cached
# for RADAR_UPDATE_INTERVAL), consistent with light personal-project use.
BASEMAP_TILE_URL_TEMPLATE: Final = "https://tile.openstreetmap.org/{z}/{x}/{y}.png"
BASEMAP_USER_AGENT: Final = (
    "smn-ar-ha-radar/1.0 (+https://github.com/pabloantonelli/smn-ar-ha)"
)
# The radar camera's basemap has no place names: the clouds would cover
# them. radar.py draws its own names (GeoNames, data/ar_localidades.json)
# on top of everything. Esri's light gray canvas, without its reference
# (labels) layer; no key needed. CARTO's no-labels tiles now need one.
RADAR_BASEMAP_TILE_URL_TEMPLATE: Final = (
    "https://server.arcgisonline.com/ArcGIS/rest/services/Canvas/"
    "World_Light_Gray_Base/MapServer/tile/{z}/{y}/{x}"
)
RADAR_CAMERA_ATTRIBUTION: Final = (
    "Imagery by NASA GIBS / NOAA GOES-East · Map: Esri, HERE, Garmin, © OpenStreetMap contributors"
    " · Places: GeoNames"
)
# Spanish labels for HA condition strings, used to caption the radar
# snapshot image (drawn with Pillow, not HA's own translation system —
# HA core's own condition strings are Lokalise-managed and can't be
# localized by files in this repo, see the README's translations note).
CONDITION_LABELS_ES: Final = {
    ATTR_CONDITION_CLEAR_NIGHT: "Despejado",
    ATTR_CONDITION_CLOUDY: "Nublado",
    ATTR_CONDITION_FOG: "Niebla",
    ATTR_CONDITION_LIGHTNING_RAINY: "Tormenta",
    ATTR_CONDITION_PARTLYCLOUDY: "Parcialmente nublado",
    ATTR_CONDITION_POURING: "Lluvias fuertes",
    ATTR_CONDITION_RAINY: "Lluvia",
    ATTR_CONDITION_SNOWY: "Nieve",
    ATTR_CONDITION_SNOWY_RAINY: "Lluvia y nieve",
    ATTR_CONDITION_SUNNY: "Despejado",
    ATTR_CONDITION_WINDY: "Ventoso",
}

# Hourly forecast from Open-Meteo (open-meteo.com, free, no key, CC BY 4.0):
# SMN's own forecast only comes in 6-hour periods, too coarse for the
# weather entity's hourly forecast or to say when rain starts. Also gives
# the 700 hPa wind, the steering flow storms move with (the nowcast's
# fallback motion). Not through the proxy either.
OPEN_METEO_URL: Final = "https://api.open-meteo.com/v1/forecast"
OPEN_METEO_FORECAST_DAYS: Final = 3
OPEN_METEO_ATTRIBUTION: Final = "Hourly forecast by Open-Meteo.com"
# Our key in each hourly entry -> Open-Meteo's hourly variable.
OPEN_METEO_HOURLY_FIELDS: Final = {
    "probability": "precipitation_probability",
    "precipitation": "precipitation",
    "weather_code": "weather_code",
    "is_day": "is_day",
    "temperature": "temperature_2m",
    "apparent_temperature": "apparent_temperature",
    "humidity": "relative_humidity_2m",
    "wind_speed": "wind_speed_10m",
    "wind_gust_speed": "wind_gusts_10m",
    "wind_bearing": "wind_direction_10m",
    "cloud_coverage": "cloud_cover",
    "wind_speed_700hpa": "wind_speed_700hPa",
    "wind_direction_700hpa": "wind_direction_700hPa",
    "cape": "cape",
}
# Two more models' rain, in a second request (with several models Open-Meteo
# suffixes every variable): ECMWF's AIFS and the UK Met Office's. Scored
# against a year of METARs at 12 Argentine airports, they add the most to
# best_match's probability, and AIFS is the best single model for whole days
# (see DAILY_RAIN_CALIBRATION). AIFS comes in 6-hour steps spread over the
# hours. 5 days so the whole of the day after tomorrow's next is covered.
OPEN_METEO_MODELS: Final = {
    "precipitation_aifs": "precipitation_ecmwf_aifs025_single",
    "precipitation_ukmo": "precipitation_ukmo_seamless",
}
OPEN_METEO_MODELS_FORECAST_DAYS: Final = 5
# WMO weather code (Open-Meteo's weather_code) -> HA condition. Clear sky
# at night becomes clear-night in weather.py (with Open-Meteo's is_day).
WMO_CONDITION_MAP: Final = {
    0: ATTR_CONDITION_SUNNY,
    1: ATTR_CONDITION_PARTLYCLOUDY,
    2: ATTR_CONDITION_PARTLYCLOUDY,
    3: ATTR_CONDITION_CLOUDY,
    45: ATTR_CONDITION_FOG,
    48: ATTR_CONDITION_FOG,
    51: ATTR_CONDITION_RAINY,
    53: ATTR_CONDITION_RAINY,
    55: ATTR_CONDITION_RAINY,
    56: ATTR_CONDITION_SNOWY_RAINY,
    57: ATTR_CONDITION_SNOWY_RAINY,
    61: ATTR_CONDITION_RAINY,
    63: ATTR_CONDITION_RAINY,
    65: ATTR_CONDITION_POURING,
    66: ATTR_CONDITION_SNOWY_RAINY,
    67: ATTR_CONDITION_SNOWY_RAINY,
    71: ATTR_CONDITION_SNOWY,
    73: ATTR_CONDITION_SNOWY,
    75: ATTR_CONDITION_SNOWY,
    77: ATTR_CONDITION_SNOWY,
    80: ATTR_CONDITION_RAINY,
    81: ATTR_CONDITION_RAINY,
    82: ATTR_CONDITION_POURING,
    85: ATTR_CONDITION_SNOWY,
    86: ATTR_CONDITION_SNOWY,
    95: ATTR_CONDITION_LIGHTNING_RAINY,
    96: ATTR_CONDITION_LIGHTNING_RAINY,
    99: ATTR_CONDITION_LIGHTNING_RAINY,
}

RADAR_ZOOM: Final = 9
RADAR_TILE_GRID: Final = 5  # 5x5 tiles around the configured location (~300km across)
RADAR_TILE_SIZE: Final = 256
RADAR_COLOR_SCHEME: Final = 2  # "Universal Blue"
# RainViewer's radar tiles top out here — zoom 8+ returns a "Zoom Level Not
# Supported" placeholder (verified directly against their tile server). When
# RADAR_ZOOM is higher (for a more detailed basemap), radar.py fetches at
# this zoom instead and scales the result up to fit.
RAINVIEWER_MAX_ZOOM: Final = 7
RADAR_UPDATE_INTERVAL: Final = 600  # 10 min, matches RainViewer's frame cadence
RADAR_ANIMATION_FRAMES: Final = 10  # last ~100 min (RainViewer keeps ~2h)

# Satellite imagery: NASA GIBS (Global Imagery Browse Services), a public
# WMTS/XYZ tile service (no API key) built on the same GOES-East ABI data
# NOAA STAR publishes, but exposed as a real zoomable tile pyramid in
# standard Web Mercator — unlike NOAA STAR's cdn.star.nesdis.noaa.gov,
# which only serves a handful of fixed-size full-sector JPEGs with no
# lat/lon georeference. GIBS updates every ~10 min. GeoColor includes its own
# night view; Band13 clean infrared (cloud-top temperature) is the separate
# "Infrarrojo" view.
GIBS_TILE_URL_TEMPLATE: Final = (
    "https://gibs.earthdata.nasa.gov/wmts/epsg3857/best/"
    "{layer}/default/{time}/{matrix_set}/{z}/{y}/{x}.png"
)
GIBS_LAYER_GEOCOLOR: Final = "GOES-East_ABI_GeoColor"
GIBS_LAYER_INFRARED: Final = "GOES-East_ABI_Band13_Clean_Infrared"
GIBS_MATRIX_SET_GEOCOLOR: Final = "GoogleMapsCompatible_Level7"
GIBS_MATRIX_SET_INFRARED: Final = "GoogleMapsCompatible_Level6"
GIBS_ATTRIBUTION: Final = "Imagery by NASA GIBS / NOAA GOES-East"
# GIBS' max zoom level per layer (same numbers as GIBS_MATRIX_SET_*).
GIBS_MAX_ZOOM_GEOCOLOR: Final = 7
GIBS_MAX_ZOOM_INFRARED: Final = 6
SATELLITE_TILE_SIZE: Final = 256
# How many past 10-min frames each satellite animation stitches together.
SATELLITE_ANIMATION_FRAMES: Final = 10  # last ~100 min
# Extra older candidate timestamps fetched beyond SATELLITE_ANIMATION_FRAMES,
# so a few incomplete frames (GIBS still publishing some of a timestamp's
# tiles) don't shrink the animation below its target frame count; the most
# recent SATELLITE_ANIMATION_FRAMES *complete* ones are kept.
SATELLITE_ANIMATION_LOOKBACK_BUFFER: Final = 6
SATELLITE_ANIMATION_UPDATE_INTERVAL: Final = 1200  # 20 min

# Default onboarding locations (Buenos Aires)
DEFAULT_HOME_LATITUDE: Final = -34.6037
DEFAULT_HOME_LONGITUDE: Final = -58.3816

# Update intervals, matched to SMN's real update cadence
DEFAULT_SCAN_INTERVAL: Final = 1800  # 30 min, weather/forecast update cadence
SHORTTERM_SCAN_INTERVAL: Final = 600  # 10 min, avisos a muy corto plazo

# Weather condition ID mappings - SMN ID to HA condition
# Based on SMN's official weather icon reference table
CONDITION_ID_MAP: Final = {
    3: ATTR_CONDITION_SUNNY,  # Despejado (día)
    5: ATTR_CONDITION_CLEAR_NIGHT,  # Despejado (noche)
    13: ATTR_CONDITION_SUNNY,  # Ligeramente nublado (día)
    14: ATTR_CONDITION_CLEAR_NIGHT,  # Ligeramente nublado (noche)
    19: ATTR_CONDITION_SUNNY,  # Algo nublado (día)
    20: ATTR_CONDITION_CLEAR_NIGHT,  # Algo nublado (noche)
    25: ATTR_CONDITION_PARTLYCLOUDY,  # Parcialmente nublado (día)
    26: ATTR_CONDITION_PARTLYCLOUDY,  # Parcialmente nublado (noche)
    37: ATTR_CONDITION_CLOUDY,  # Mayormente nublado (día)
    38: ATTR_CONDITION_CLOUDY,  # Mayormente nublado (noche)
    43: ATTR_CONDITION_CLOUDY,  # Nublado
    51: ATTR_CONDITION_WINDY,  # Ventoso
    61: ATTR_CONDITION_FOG,  # Neblina
    67: ATTR_CONDITION_FOG,  # Niebla
    69: ATTR_CONDITION_FOG,  # Niebla helada
    71: ATTR_CONDITION_RAINY,  # Llovizna
    72: ATTR_CONDITION_RAINY,  # Lluvias aisladas
    73: ATTR_CONDITION_RAINY,  # Lluvias
    74: ATTR_CONDITION_POURING,  # Chaparrones (día)
    75: ATTR_CONDITION_POURING,  # Chaparrones (noche)
    76: ATTR_CONDITION_LIGHTNING_RAINY,  # Tormentas aisladas
    77: ATTR_CONDITION_SNOWY_RAINY,  # Lluvias y Nevadas
    79: ATTR_CONDITION_SNOWY,  # Nevadas
    81: ATTR_CONDITION_LIGHTNING_RAINY,  # Tormentas
    83: ATTR_CONDITION_POURING,  # Lluvias fuertes
    85: ATTR_CONDITION_SNOWY,  # Nevadas fuertes
    89: ATTR_CONDITION_LIGHTNING_RAINY,  # Tormentas fuertes
    92: ATTR_CONDITION_SNOWY,  # Ventisca alta
    94: ATTR_CONDITION_SNOWY,  # Ventisca
    96: ATTR_CONDITION_SNOWY,  # Ventisca baja
}

# Weather condition text mappings - SMN text to HA condition (fallback)
CONDITIONS_MAP: Final = {
    ATTR_CONDITION_CLEAR_NIGHT: ["despejado noche", "clear night"],
    ATTR_CONDITION_CLOUDY: ["nublado", "cubierto", "cloudy", "overcast", "mayormente nublado"],
    ATTR_CONDITION_FOG: ["niebla", "fog", "neblina"],
    ATTR_CONDITION_PARTLYCLOUDY: [
        "parcialmente nublado",
        "partly cloudy",
        "algo nublado",
        "ligeramente nublado",
    ],
    ATTR_CONDITION_RAINY: [
        "lluvia",
        "llovizna",
        "rain",
        "drizzle",
        "lluvias aisladas",
    ],
    ATTR_CONDITION_POURING: ["chaparron", "lluvias fuertes"],
    ATTR_CONDITION_LIGHTNING_RAINY: ["tormenta"],
    ATTR_CONDITION_SNOWY: ["nieve", "snow", "nevada", "ventisca"],
    ATTR_CONDITION_SNOWY_RAINY: ["lluvias y nevadas"],
    ATTR_CONDITION_WINDY: ["ventoso"],
    ATTR_CONDITION_SUNNY: ["despejado", "soleado", "clear", "sunny"],
}

# Forecast attribute mappings
FORECAST_MAP: Final = {
    ATTR_FORECAST_CONDITION: "condition",
    ATTR_FORECAST_NATIVE_PRECIPITATION: "precipitation",
    ATTR_FORECAST_NATIVE_TEMP: "temperature",
    ATTR_FORECAST_NATIVE_TEMP_LOW: "templow",
    ATTR_FORECAST_NATIVE_WIND_SPEED: "wind_speed",
    ATTR_FORECAST_TIME: "datetime",
}

# Current weather attribute mappings (from weather endpoint)
ATTR_MAP: Final = {
    "temp": "temp",
    "st": "st",  # Sensación térmica (feels like)
    "humidity": "humidity",
    "pressure": "pressure",
    "wind_speed": "wind_speed",
    "wind_deg": "wind_deg",
    "visibility": "visibility",
    "weather": "weather",
    "description": "description",
}

# Alert event ID mappings - SMN event ID to event name
ALERT_EVENT_MAP: Final = {
    37: "lluvia",  # Rain
    39: "viento",  # Wind
    40: "niebla",  # Fog
    41: "tormenta",  # Thunderstorm
    42: "nevada",  # Snow
    43: "altas_temperaturas",  # High temperatures
    44: "bajas_temperaturas",  # Low temperatures
    45: "ceniza_volcanica",  # Volcanic ash
    46: "polvo",  # Dust
    47: "viento_zonda",  # Zonda wind
    54: "humo",  # Smoke
}

# Alert event icon mappings - event name to MDI icon
ALERT_EVENT_ICONS: Final = {
    "lluvia": "mdi:weather-rainy",
    "viento": "mdi:weather-windy",
    "niebla": "mdi:weather-fog",
    "tormenta": "mdi:weather-lightning",
    "nevada": "mdi:weather-snowy",
    "altas_temperaturas": "mdi:thermometer-high",
    "bajas_temperaturas": "mdi:thermometer-low",
    "ceniza_volcanica": "mdi:volcano",
    "polvo": "mdi:weather-dust",
    "viento_zonda": "mdi:weather-windy-variant",
    "humo": "mdi:smoke",
}

# Alert types SMN also issues as avisos a muy corto plazo, which come with a
# polygon: these alerts turn on by distance to the nearest matching aviso
# instead of by the zone-wide forecast. Each maps to (keywords any of which
# must appear in the aviso title, keywords that exclude it) — titles are
# matched upper-cased and without accents, e.g. "TORMENTAS FUERTES CON
# LLUVIAS INTENSAS, RAFAGAS Y OCASIONAL CAIDA DE GRANIZO." matches storm,
# rain, wind and hail. The remaining event types (temperatures, fog, dust,
# smoke, volcanic ash) only exist as zone forecasts.
ALERT_EVENT_NEARBY_KEYWORDS: Final = {
    "tormenta": (("TORMENTA",), ()),
    "lluvia": (("LLUVIA",), ()),
    "viento": (("RAFAGA", "VIENTO"), ("ZONDA",)),
    "nevada": (("NEVADA", "NIEVE"), ()),
    "viento_zonda": (("ZONDA",), ()),
}
HAIL_NEARBY_KEYWORDS: Final = (("GRANIZO",), ())

# Human-readable names (Spanish) used in the "criterio" attribute.
ALERT_EVENT_LABELS_ES: Final = {
    "lluvia": "lluvia",
    "viento": "viento",
    "niebla": "niebla",
    "tormenta": "tormenta",
    "nevada": "nevada",
    "altas_temperaturas": "altas temperaturas",
    "bajas_temperaturas": "bajas temperaturas",
    "ceniza_volcanica": "ceniza volcánica",
    "polvo": "polvo",
    "viento_zonda": "viento zonda",
    "humo": "humo",
}

WIND_CARDINAL_DIRECTIONS: Final = [
    "N", "NNE", "NE", "ENE", "E", "ESE", "SE", "SSE",
    "S", "SSW", "SW", "WSW", "W", "WNW", "NW", "NNW",
]


# % — minimum middle of SMN's rain_prob_range for a forecast period to count
# (the top of the range is too optimistic: "10-30%" rarely rains).
NEXT_RAIN_PROBABILITY_THRESHOLD: Final = 40
# Open-Meteo's hourly forecast (see OPEN_METEO_URL): an hour counts as rain
# with this probability and amount. Checked against a year of METARs at 15
# airports: rain within 3 h of an hour that passes comes ~64% of the time;
# 40% and 0.2 mm caught fewer rains with more false alarms.
NEXT_RAIN_HOURLY_PROBABILITY: Final = 60  # %
NEXT_RAIN_HOURLY_MIN_PRECIPITATION: Final = 0.1  # mm
# Chance of a thunderstorm (TS or VCTS in a METAR) in the 3 hours from an
# hour: logit = c0 + c1*p + c2*log1p(AIFS mm) + c3*log1p(UKMO mm)
# + c4*log1p(CAPE) + c5*sin(h) + c6*cos(h), with p best_match's highest
# probability (0-1) in the 3 hours, the mm their sum, CAPE their highest
# (J/kg) and h the UTC hour of day as an angle. STORM_ODDS_FALLBACK, without
# the two models, when that request fails: c0 + c1*p + c4.. as above.
# Fitted on 12 Argentine airports, Nov 2025-Nov 2026; tested on Jul-Nov
# with a fit on the earlier months: Brier skill 35% (25% without the two
# models), against weather codes 95-99 that caught 22% of the storms with
# 57% false alarms.
STORM_ODDS_CALIBRATION: Final = (-6.686, 1.519, 1.101, 0.622, 0.404, 0.041, 0.254)
STORM_ODDS_FALLBACK: Final = (-7.085, 3.858, 0.442, 0.236, 0.248)
# An hour with some rain (NEXT_RAIN_REFINE_*) counts as "tormenta" from this
# chance on: there, as many storms are forecast as come (53% caught, 46%
# false alarms, for the 3 h windows alone).
NEXT_RAIN_STORM_ODDS: Final = 25  # %
# The weather entity's hourly forecast shows a "drizzle" hour under both
# of these as clouds instead (a trace the model gives little chance to).
HOURLY_TRACE_PROBABILITY: Final = 40  # %
HOURLY_TRACE_PRECIPITATION: Final = 0.2  # mm
# Chance of rain within 1, 2... 6 hours, the forecast sources' `probabilidad`.
# q = 1 - product(1 - HOURLY_RAIN_ODDS of each hour) would be right if hours
# were independent, but rainy hours come together (a q of 64% over 3 h rained
# 47% of the time), so each window corrects it: logit(P) = a + b * logit(q).
# (a, b) fitted on a year of Open-Meteo vs METARs at 15 airports (Oct 2025-Oct
# 2026), Brier skill 31-43% with each airport held out.
NEXT_RAIN_CURVE_CALIBRATION: Final = (
    (0.103, 0.942), (-0.433, 0.889), (-0.713, 0.848), (-0.888, 0.818), (-1.007, 0.795), (-1.095, 0.776),
)
# The same with the AIFS and UKMO rain in the window (see OPEN_METEO_MODELS):
# logit(P) = a + b * logit(q) + c * log1p(AIFS mm) + d * log1p(UKMO mm).
# The curve above is the fallback when they're missing. Fitted on 12
# airports (Nov 2025-Nov 2026); tested on Jul-Nov with a fit on the earlier
# months, Brier skill 30-41% against 28-40% without them.
NEXT_RAIN_CURVE_BLEND: Final = (
    (-0.86, 0.699, 1.15, 0.822), (-1.311, 0.63, 0.843, 0.762), (-1.539, 0.58, 0.744, 0.743),
    (-1.685, 0.539, 0.726, 0.726), (-1.786, 0.506, 0.734, 0.716), (-1.858, 0.478, 0.753, 0.699),
)
# Chance of rain on the day after today (then the next two), from the AIFS
# rain over the whole Argentine day: logit = a + b * log1p(mm). Fitted
# against METARs at 5 airports on what AIFS said 1, 2 and 3 days before
# (Nov 2025-Nov 2026): Brier skill 49%, 46%, 46%, better than every other
# model at 4 of the 5 airports.
DAILY_RAIN_CALIBRATION: Final = ((-2.331, 2.633), (-2.332, 2.426), (-2.235, 2.292))
# Cold cloud tops over the location (see nowcast.IR_RAIN_COLDNESS).
NEXT_RAIN_SATELLITE_ODDS: Final = 80
# The radar: (echo dBZ, % it rained within 2 h), from 11 days of SINARAME
# Córdoba in a real install against the airport's METARs (see
# nowcast.RADAR_RAIN_DBZ). One radar and few days: rough.
NEXT_RAIN_RADAR_ODDS: Final = ((33, 58), (0, 42))
# The weather entity's hourly forecast shows this instead of Open-Meteo's
# own probability: (its probability, % it rained in that very hour).
HOURLY_RAIN_ODDS: Final = (
    (90, 64), (80, 41), (70, 34), (60, 29), (50, 25), (40, 18), (30, 15), (20, 12), (10, 8), (0, 1)
)
# An SMN period or zone alert that says rain only counts with an hour in it
# where Open-Meteo gives at least this much (that hour being when it
# starts): in the same METARs, a 6-hour period with no such hour rained 2%
# of the time, one with it 62%.
NEXT_RAIN_REFINE_PROBABILITY: Final = 30  # %
NEXT_RAIN_REFINE_MIN_PRECIPITATION: Final = 0.1  # mm

# Nowcast (nowcast.py): how far ahead it extrapolates the radar/infrared,
# how far around the location it looks, and how close counts as "here".
NOWCAST_HORIZON_MINUTES: Final = 120
NOWCAST_AREA_RADIUS_KM: Final = 220
NOWCAST_LOCATION_RADIUS_KM: Final = 5
NOWCAST_UPDATE_INTERVAL: Final = 600  # 10 min, the infrared/radar cadence
# Frames older than this don't count (SINARAME's arrive ~25-35 min late).
NOWCAST_MAX_AGE_MINUTES: Final = 75


def wind_cardinal(degrees: float | int | None) -> str | None:
    """Convert a wind bearing in degrees to a 16-point compass direction."""
    if degrees is None:
        return None
    index = round(degrees / 22.5) % 16
    return WIND_CARDINAL_DIRECTIONS[index]


# Alert level mappings - SMN alert level to severity
ALERT_LEVEL_MAP: Final = {
    1: {"name": "none", "color": "white", "severity": "info"},
    2: {"name": "advertencia", "color": "violeta", "severity": "warning"},  # Advisory
    3: {"name": "amarillo", "color": "amarillo", "severity": "warning"},  # Yellow alert
    4: {"name": "naranja", "color": "naranja", "severity": "error"},  # Orange alert
    5: {"name": "rojo", "color": "rojo", "severity": "error"},  # Red alert
}
