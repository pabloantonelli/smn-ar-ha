"""HTTP proxy exposing SMN's JSON API to the local Home Assistant network.

Solves the Cloudflare challenge in the background with a headless browser
(see cloudflare_session.py), then proxies:
  - GET /smn/v1/<path> -> https://ws1.smn.gob.ar/v1/<path> (Authorization: JWT)

Adapted from nixietab/OpenSMN's server.py (GPL-2.0): same caching/proxy
shape, refreshing the session on a timer instead of lazily on first 401.

It doesn't proxy mapa.smn.gob.ar / estaticos.smn.gob.ar (see README.md).

Staying up on its own (it used to hang, rarely, until restarted by hand):
  - Each session refresh runs with a time limit; a hung browser is killed
    and the refresh retried within minutes, not at the next 20-min turn.
  - A 401/403 from the SMN asks for a new session right away.
  - If the SMN fails, the last good answer (up to STALE_MAX) is served, so
    a short outage doesn't make the integration fail.
  - /smn/health answers 503 when the proxy isn't working; the Supervisor's
    watchdog (config.yaml) restarts the add-on then. If it stays broken
    for SELF_RESTART_AFTER, the process exits and run.sh starts it again,
    with or without the Supervisor's watchdog.

The logs are in Spanish, one line per thing that happened, plus a summary
every SUMMARY_EVERY: the user follows them from the add-on's Log tab.
"""
from __future__ import annotations

import hashlib
import logging
import os
import threading
import time
from collections import Counter
from datetime import timedelta
from urllib.parse import urljoin

import requests
from flask import Flask, Response, jsonify, request

from .cloudflare_session import (
    SmnSession,
    browser_diagnostics,
    clean_browser_leftovers,
    fetch_session,
    kill_browser_processes,
)

LOG_LEVEL = os.getenv("LOG_LEVEL", "info").upper()
for _level, _name in ((logging.WARNING, "AVISO"), (logging.CRITICAL, "CRÍTICO")):
    logging.addLevelName(_level, _name)
logging.basicConfig(level=LOG_LEVEL, format="[%(asctime)s] %(levelname)s %(message)s", datefmt="%Y-%m-%d %H:%M:%S")
# Werkzeug logs every request in English: ours (one line per problem, plus the summary) replace it.
logging.getLogger("werkzeug").setLevel(logging.WARNING)
log = logging.getLogger("smn_proxy")

PORT = int(os.getenv("PORT", "6942"))
CACHE_DIR = os.getenv("CACHE_DIR", "cache")
CACHE_TTL = timedelta(minutes=int(os.getenv("CACHE_TTL_MINUTES", "15")))
# Avisos a muy corto plazo last 1-2h and the integration polls them every
# 10 min, so they get a much shorter cache than the rest of the API.
SHORTTERM_CACHE_TTL = min(CACHE_TTL, timedelta(minutes=2))
SHORTTERM_PATH_PREFIX = "warning/shortterm"
# How old a cached answer may be and still be served when the SMN fails.
STALE_MAX = timedelta(hours=6)
TOKEN_REFRESH_SECONDS = int(os.getenv("TOKEN_REFRESH_MINUTES", "20")) * 60

# The most a whole session refresh (browser included) may take.
REFRESH_TIMEOUT_SECONDS = 150
# After a failed refresh, the next try is this much later (then the last one, repeated).
RETRY_DELAYS_SECONDS = (60, 120, 300, 600)
# A 401/403 asks for a new session, at most this often.
FORCED_REFRESH_MIN_GAP_SECONDS = 120
# The session is considered lost when the last good one is older than this.
SESSION_MAX_AGE_SECONDS = 3 * TOKEN_REFRESH_SECONDS + REFRESH_TIMEOUT_SECONDS
SELF_RESTART_AFTER_SECONDS = 20 * 60
# After this many failed refreshes in a row the proxy restarts itself: on
# 2026-12-11 Chromium couldn't start again after crashing until a restart.
RESTART_AFTER_FAILED_REFRESHES = 3
SUMMARY_EVERY_SECONDS = 60 * 60

UPSTREAM_API = "https://ws1.smn.gob.ar/v1"
UPSTREAM_TIMEOUT_SECONDS = 15
UPSTREAM_RETRY_DELAY_SECONDS = 2

app = Flask(__name__)

_session_lock = threading.Lock()
_session = SmnSession()
_refresh_now = threading.Event()
_state_lock = threading.Lock()
_state = {
    "refresh_started_at": None,  # monotonic, while a refresh runs
    "last_refresh_ok_at": None,  # wall clock
    "last_refresh_error": None,
    "consecutive_failures": 0,
    "last_forced_refresh_at": 0.0,
    "unhealthy_since": None,  # monotonic
}
_stats: Counter[str] = Counter()
_started_at = time.monotonic()
# The first session takes up to REFRESH_TIMEOUT_SECONDS: /smn/health doesn't fail before that.
STARTUP_GRACE_SECONDS = REFRESH_TIMEOUT_SECONDS + 60


def _ago(seconds: float) -> str:
    seconds = max(0, int(seconds))
    if seconds < 90:
        return f"{seconds} s"
    if seconds < 90 * 60:
        return f"{round(seconds / 60)} min"
    return f"{seconds / 3600:.1f} h"


def _short_path(subpath: str) -> str:
    return subpath.rstrip("/") or "/"


# --- Session -----------------------------------------------------------------


def _get_session() -> SmnSession:
    with _session_lock:
        return _session


def _refresh_once() -> bool:
    """One session refresh, with REFRESH_TIMEOUT_SECONDS at most. True if it got one."""
    global _session
    result: dict[str, object] = {}

    def run() -> None:
        try:
            result["session"] = fetch_session()
        except Exception as err:  # noqa: BLE001
            result["error"] = err

    with _state_lock:
        _state["refresh_started_at"] = time.monotonic()
    started = time.monotonic()
    worker = threading.Thread(target=run, name="renovar-sesion", daemon=True)
    worker.start()
    worker.join(REFRESH_TIMEOUT_SECONDS)
    elapsed = time.monotonic() - started

    if worker.is_alive():
        killed = kill_browser_processes()
        worker.join(15)
        error = (
            f"el navegador se colgó: no terminó en {REFRESH_TIMEOUT_SECONDS} s "
            f"(se cerraron {killed} procesos de Chromium)"
        )
    elif "session" in result:
        error = None
    else:
        error = _describe_browser_error(result["error"])
        kill_browser_processes()

    with _state_lock:
        _state["refresh_started_at"] = None
        if error is None:
            _state["last_refresh_ok_at"] = time.time()
            _state["last_refresh_error"] = None
            _state["consecutive_failures"] = 0
        else:
            _state["last_refresh_error"] = error
            _state["consecutive_failures"] += 1
        failures = _state["consecutive_failures"]

    if error is None:
        new_session = result["session"]
        with _session_lock:
            _session = new_session
        _stats["refresh_ok"] += 1
        log.info("Sesión del SMN renovada en %.0f s (%d cookies)", elapsed, len(new_session.cookies))
        return True

    _stats["refresh_failed"] += 1
    current = _get_session()
    if current.is_valid:
        still = f"se sigue usando la anterior, de hace {_ago(time.time() - current.fetched_at)}"
    else:
        still = "todavía no hay ninguna sesión: los pedidos van a fallar"
    log.error("No se pudo renovar la sesión del SMN (intento %d seguido): %s; %s", failures, error, still)
    log.info("Estado del contenedor: %s", browser_diagnostics())
    if failures >= RESTART_AFTER_FAILED_REFRESHES:
        _restart(f"falló {failures} veces seguidas la renovación de la sesión")
    return False


def _describe_browser_error(err: BaseException) -> str:
    """The browser's error in one line (Selenium adds a long stack trace)."""
    text = str(err).replace("Message:", "").strip().splitlines()[0] if str(err).strip() else type(err).__name__
    lowered = text.lower()
    if "tab crashed" in lowered:
        return "se cerró de golpe la pestaña del navegador (suele ser falta de memoria)"
    if "chrome instance exited" in lowered or "session not created" in lowered:
        return "Chromium no pudo arrancar"
    if "read timed out" in lowered:
        return "el navegador dejó de responder"
    return f"{type(err).__name__}: {text[:200]}"


def _restart(reason: str) -> None:
    """Exit with an error: run.sh starts the proxy again, fresh."""
    log.critical("Se reinicia el proxy solo: %s", reason)
    clean_browser_leftovers()
    logging.shutdown()
    os._exit(1)


def _refresh_session_loop() -> None:
    while True:
        ok = _refresh_once()
        if ok:
            delay = TOKEN_REFRESH_SECONDS
        else:
            with _state_lock:
                failures = _state["consecutive_failures"]
            delay = min(TOKEN_REFRESH_SECONDS, RETRY_DELAYS_SECONDS[min(failures, len(RETRY_DELAYS_SECONDS)) - 1])
            log.info("Próximo intento de renovar la sesión en %s", _ago(delay))
        if _refresh_now.wait(delay):
            _refresh_now.clear()


def _ask_for_new_session(reason: str) -> None:
    now = time.monotonic()
    with _state_lock:
        if now - _state["last_forced_refresh_at"] < FORCED_REFRESH_MIN_GAP_SECONDS:
            return
        if _state["refresh_started_at"] is not None:
            return
        _state["last_forced_refresh_at"] = now
    log.warning("%s: se pide una sesión nueva ya", reason)
    _refresh_now.set()


# --- Health ------------------------------------------------------------------


def _health() -> tuple[bool, str, dict]:
    """(healthy, why not / "ok", details)."""
    session = _get_session()
    now = time.monotonic()
    with _state_lock:
        started = _state["refresh_started_at"]
        failures = _state["consecutive_failures"]
        last_error = _state["last_refresh_error"]
    age = time.time() - session.fetched_at if session.fetched_at else None
    details = {
        "session_ready": session.is_valid,
        "has_token": bool(session.token),
        "cookie_count": len(session.cookies),
        "fetched_at": session.fetched_at,
        "session_age_seconds": round(age) if age is not None else None,
        "refreshing": started is not None,
        "consecutive_refresh_failures": failures,
        "last_refresh_error": last_error,
    }
    if not session.is_valid and now - _started_at < STARTUP_GRACE_SECONDS:
        return True, "arrancando: buscando la primera sesión del SMN", details
    if started is not None and now - started > REFRESH_TIMEOUT_SECONDS + 60:
        return False, f"la renovación de la sesión lleva {_ago(now - started)} trabada", details
    if not session.is_valid:
        return False, "no hay sesión del SMN", details
    if age is not None and age > SESSION_MAX_AGE_SECONDS:
        return False, f"la sesión tiene {_ago(age)} y no se pudo renovar", details
    return True, "ok", details


def _watchdog_loop() -> None:
    """Exit (run.sh starts the proxy again) when it stays broken for SELF_RESTART_AFTER_SECONDS."""
    time.sleep(STARTUP_GRACE_SECONDS)
    while True:
        healthy, reason, _ = _health()
        now = time.monotonic()
        with _state_lock:
            since = _state["unhealthy_since"]
            if healthy:
                _state["unhealthy_since"] = None
            elif since is None:
                _state["unhealthy_since"] = since = now
        if healthy and since is not None:
            log.info("El proxy volvió a funcionar después de %s", _ago(now - since))
        elif not healthy and since == now:
            log.warning("El proxy no está funcionando: %s", reason)
        elif not healthy and now - since > SELF_RESTART_AFTER_SECONDS:
            _restart(f"lleva {_ago(now - since)} sin funcionar ({reason})")
        time.sleep(60)


def _summary_loop() -> None:
    while True:
        time.sleep(SUMMARY_EVERY_SECONDS)
        counts = dict(_stats)
        _stats.clear()
        session = _get_session()
        age = _ago(time.time() - session.fetched_at) if session.fetched_at else "sin sesión"
        parts = [f"{counts.get('requests', 0)} pedidos"]
        for key, label in (
            ("from_smn", "del SMN"),
            ("from_cache", "de la caché"),
            ("stale", "respuestas viejas por falla del SMN"),
            ("failed", "fallidos"),
        ):
            if counts.get(key):
                parts.append(f"{counts[key]} {label}")
        renewals = f"{counts.get('refresh_ok', 0)} renovaciones de sesión"
        if counts.get("refresh_failed"):
            renewals += f" ({counts['refresh_failed']} fallidas)"
        log.info("Última hora: %s; %s; sesión actual de hace %s", ", ".join(parts), renewals, age)


# --- Cache -------------------------------------------------------------------


def _cache_path(url: str) -> str:
    digest = hashlib.sha256(url.encode()).hexdigest()
    return os.path.join(CACHE_DIR, f"{digest}.bin")


def _load_cache(url: str, ttl: timedelta = CACHE_TTL) -> tuple[bytes, str, float] | None:
    """(data, content type, age in seconds) if cached within `ttl`."""
    path = _cache_path(url)
    meta_path = path + ".ctype"
    try:
        age = time.time() - os.path.getmtime(path)
        if age > ttl.total_seconds():
            return None
        with open(path, "rb") as f:
            data = f.read()
        with open(meta_path, "r", encoding="utf-8") as f:
            content_type = f.read().strip()
    except OSError:
        return None
    return data, content_type, age


def _save_cache(url: str, data: bytes, content_type: str) -> None:
    try:
        os.makedirs(CACHE_DIR, exist_ok=True)
        path = _cache_path(url)
        with open(path + ".tmp", "wb") as f:
            f.write(data)
        with open(path + ".ctype", "w", encoding="utf-8") as f:
            f.write(content_type)
        os.replace(path + ".tmp", path)
    except OSError as err:
        log.warning("No se pudo guardar en la caché (%s)", err)


def _stale_or(url: str, subpath: str, problem: str, fallback: Response) -> Response:
    """The last good answer for `url`, if there's one recent enough; else `fallback`."""
    stale = _load_cache(url, STALE_MAX)
    if stale is None:
        _stats["failed"] += 1
        log.error("%s → %s; no hay una respuesta guardada para mandar en su lugar", _short_path(subpath), problem)
        return fallback
    data, content_type, age = stale
    _stats["stale"] += 1
    log.warning("%s → %s; se manda la última respuesta buena, de hace %s", _short_path(subpath), problem, _ago(age))
    response = Response(data, content_type=content_type)
    response.headers["X-SMN-Proxy-Cache"] = "stale"
    return response


# --- Routes ------------------------------------------------------------------


@app.route("/smn/v1/<path:subpath>")
def proxy_api(subpath: str):
    _stats["requests"] += 1
    url = urljoin(UPSTREAM_API + "/", subpath)
    if request.query_string:
        url += "?" + request.query_string.decode("utf-8")

    ttl = SHORTTERM_CACHE_TTL if subpath.startswith(SHORTTERM_PATH_PREFIX) else CACHE_TTL
    cached = _load_cache(url, ttl)
    if cached:
        data, content_type, age = cached
        _stats["from_cache"] += 1
        log.debug("%s → de la caché (de hace %s)", _short_path(subpath), _ago(age))
        return Response(data, content_type=content_type)

    smn_session = _get_session()
    if not smn_session.is_valid:
        return _stale_or(
            url,
            subpath,
            "todavía no hay sesión del SMN",
            Response(
                '{"error": "El proxy todavía no tiene sesión del SMN; probá de nuevo en un rato"}',
                status=503,
                content_type="application/json",
            ),
        )

    headers = {
        "Accept": "application/json",
        "User-Agent": "Mozilla/5.0",
        "Authorization": f"JWT {smn_session.token}",
    }
    resp = None
    error = None
    for attempt in range(2):
        try:
            resp = requests.get(url, headers=headers, cookies=smn_session.cookies, timeout=UPSTREAM_TIMEOUT_SECONDS)
            break
        except requests.RequestException as err:
            error = err
            if attempt == 0:
                time.sleep(UPSTREAM_RETRY_DELAY_SECONDS)

    if resp is None:
        response = jsonify({"error": "No se pudo conectar con el SMN"})
        response.status_code = 502
        problem = f"no se pudo conectar con el SMN, ni reintentando ({_describe_network_error(error)})"
        return _stale_or(url, subpath, problem, response)

    if resp.status_code in (401, 403):
        _ask_for_new_session(f"El SMN rechazó la sesión ({resp.status_code}) en {_short_path(subpath)}")
    if resp.status_code != 200:
        upstream = Response(
            resp.content, status=resp.status_code, content_type=resp.headers.get("Content-Type", "text/plain")
        )
        if resp.status_code == 404:
            _stats["failed"] += 1
            log.debug("%s → el SMN respondió 404 (no existe)", _short_path(subpath))
            return upstream
        return _stale_or(url, subpath, f"el SMN respondió {resp.status_code}", upstream)

    content_type = resp.headers.get("Content-Type", "application/json")
    _save_cache(url, resp.content, content_type)
    _stats["from_smn"] += 1
    log.debug("%s → del SMN (%d bytes)", _short_path(subpath), len(resp.content))
    return Response(resp.content, content_type=content_type)


def _describe_network_error(err: Exception | None) -> str:
    text = str(err)
    if "Name or service not known" in text or "name resolution" in text or "NameResolutionError" in text:
        return "falla de DNS: no se encontró ws1.smn.gob.ar"
    if "Network is unreachable" in text:
        return "sin conexión a internet"
    if isinstance(err, requests.Timeout):
        return f"no respondió en {UPSTREAM_TIMEOUT_SECONDS} s"
    if isinstance(err, requests.ConnectionError):
        return "se cortó la conexión"
    return type(err).__name__ if err else "error desconocido"


@app.route("/smn/health")
def health():
    healthy, reason, details = _health()
    details["status"] = reason
    response = jsonify(details)
    response.status_code = 200 if healthy else 503
    return response


def main() -> None:
    os.makedirs(CACHE_DIR, exist_ok=True)
    log.info(
        "Proxy del SMN arrancando en el puerto %d (caché %d min, renovación de sesión cada %d min, logs %s)",
        PORT,
        CACHE_TTL.total_seconds() // 60,
        TOKEN_REFRESH_SECONDS // 60,
        LOG_LEVEL.lower(),
    )
    leftovers = clean_browser_leftovers()
    if leftovers:
        log.info("Se limpiaron %s que habían quedado de antes", leftovers)

    for target, name in (
        (_refresh_session_loop, "sesion"),
        (_watchdog_loop, "vigilancia"),
        (_summary_loop, "resumen"),
    ):
        threading.Thread(target=target, name=name, daemon=True).start()

    app.run(host="0.0.0.0", port=PORT, threaded=True)


if __name__ == "__main__":
    main()
