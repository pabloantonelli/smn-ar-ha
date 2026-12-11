"""Solve SMN's Cloudflare challenge with a headless browser and harvest the
JWT used to authenticate requests to ws1.smn.gob.ar.

Adapted from nixietab/OpenSMN's tokenext.py (GPL-2.0).

KNOWN LIMITATION (validated with a real spike, see plan Phase 0): this only
reliably unlocks ws1.smn.gob.ar (the JSON API). mapa.smn.gob.ar and
estaticos.smn.gob.ar (map tiles / satellite images) enforce a separate,
per-hostname Cloudflare challenge that this doesn't pass, and that is not
pursued (see addons/smn_proxy/README.md).

Every browser step has a time limit, and every run starts clean: on
2026-12-11 a "tab crashed" at 09:43 was followed by "Chrome instance
exited" on every later try, until the add-on was restarted by hand at
14:01. Whatever a crashed Chromium leaves (processes, its profile in /tmp)
kept the next ones from starting. So each run gets its own profile folder,
deleted afterwards, and leftovers are cleaned before launching
(clean_browser_leftovers). browser_diagnostics says what the container
looked like when it fails.
"""
from __future__ import annotations

import glob
import logging
import os
import re
import shutil
import signal
import tempfile
import time
from dataclasses import dataclass, field

from selenium import webdriver
from selenium.webdriver.chrome.options import Options

SMN_URL = "https://www.smn.gob.ar/"

# The most a page load may take before it's given up, and how long to let
# the challenge's own JavaScript run after it.
PAGE_LOAD_TIMEOUT_SECONDS = 45
CHALLENGE_WAIT_SECONDS = 12
CHALLENGE_EXTRA_WAIT_SECONDS = 10

_TOKEN_PATTERNS = [
    r"localStorage\.setItem\(\s*['\"]token['\"]\s*,\s*['\"]([^'\"]+)['\"]\s*\)",
    r"localStorage\.token\s*=\s*['\"]([^'\"]+)['\"]",
    r'["\']token["\']\s*:\s*["\']([^"\']+)["\']',
]
_BROWSER_PROCESS_NAMES = ("chromium", "chromedriver", "chrome_crashpad")

log = logging.getLogger("smn_proxy.sesion")


class SessionError(Exception):
    """The browser ran but didn't get a usable session."""


@dataclass
class SmnSession:
    """Everything needed to make authenticated requests to ws1.smn.gob.ar."""

    token: str | None = None
    cookies: dict[str, str] = field(default_factory=dict)
    fetched_at: float = 0.0

    @property
    def is_valid(self) -> bool:
        return bool(self.token) and bool(self.cookies)


# Chromium's own temporary folders (profiles, crash dumps), all under /tmp.
_BROWSER_TMP_PATTERNS = (".org.chromium.Chromium.*", ".com.google.Chrome.*", "smn-chromium-*")


def _make_chrome_options(profile_dir: str) -> Options:
    opts = Options()
    opts.add_argument(f"--user-data-dir={profile_dir}")
    opts.add_argument("--headless=new")
    opts.add_argument("--no-sandbox")
    opts.add_argument("--disable-dev-shm-usage")
    opts.add_argument("--disable-gpu")
    opts.add_argument("--window-size=1920,1080")
    opts.add_argument("--disable-blink-features=AutomationControlled")
    opts.add_experimental_option("excludeSwitches", ["enable-automation"])
    opts.add_experimental_option("useAutomationExtension", False)
    opts.add_argument(
        "--user-agent=Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    )
    return opts


def _extract_token(driver) -> str | None:
    try:
        token = driver.execute_script("return window.localStorage.getItem('token');")
        if token:
            return token
    except Exception:  # noqa: BLE001
        pass

    for pattern in _TOKEN_PATTERNS:
        match = re.search(pattern, driver.page_source)
        if match:
            return match.group(1)
    return None


def kill_browser_processes() -> int:
    """Kill every Chromium/chromedriver process in the container; how many it killed.

    Only this proxy runs a browser in the add-on's container, so any left
    is a hung or orphaned one from an earlier refresh. Reads /proc: the
    slim image has no pkill.
    """
    killed = 0
    own_pid = os.getpid()
    try:
        pids = [int(entry) for entry in os.listdir("/proc") if entry.isdigit()]
    except OSError:
        return 0
    for pid in pids:
        if pid == own_pid:
            continue
        try:
            with open(f"/proc/{pid}/cmdline", "rb") as f:
                cmdline = f.read().replace(b"\0", b" ").decode("utf-8", "replace").lower()
        except OSError:
            continue
        if any(name in cmdline for name in _BROWSER_PROCESS_NAMES):
            try:
                os.kill(pid, signal.SIGKILL)
                killed += 1
            except OSError:
                pass
    return killed


def clean_browser_leftovers() -> str | None:
    """Kill leftover browsers and delete their /tmp folders; what it cleaned, or None."""
    killed = kill_browser_processes()
    removed = 0
    tmp = tempfile.gettempdir()
    for pattern in _BROWSER_TMP_PATTERNS:
        for path in glob.glob(os.path.join(tmp, pattern)):
            shutil.rmtree(path, ignore_errors=True)
            removed += 1
    parts = []
    if killed:
        parts.append(f"{killed} procesos de Chromium")
    if removed:
        parts.append(f"{removed} carpetas temporales")
    return " y ".join(parts) or None


def browser_diagnostics() -> str:
    """Free memory and /tmp space, and how many processes are left: why Chromium may not start."""
    parts = []
    try:
        with open("/proc/meminfo", encoding="utf-8") as f:
            info = {line.split(":")[0]: line.split()[1] for line in f}
        parts.append(f"memoria libre {int(info['MemAvailable']) // 1024} MB")
    except (OSError, KeyError, ValueError, IndexError):
        pass
    try:
        usage = shutil.disk_usage(tempfile.gettempdir())
        parts.append(f"/tmp libre {usage.free // (1024 * 1024)} MB")
    except OSError:
        pass
    browsers = zombies = 0
    for entry in os.listdir("/proc") if os.path.isdir("/proc") else []:
        if not entry.isdigit():
            continue
        try:
            with open(f"/proc/{entry}/stat", encoding="utf-8", errors="replace") as f:
                stat = f.read()
        except OSError:
            continue
        name = stat[stat.find("(") + 1 : stat.rfind(")")].lower()
        state = stat[stat.rfind(")") + 2 : stat.rfind(")") + 3]
        if state == "Z":
            zombies += 1
        elif any(n in name for n in _BROWSER_PROCESS_NAMES) or name.startswith("chrome"):
            browsers += 1
    parts.append(f"{browsers} procesos de Chromium vivos, {zombies} zombis")
    return ", ".join(parts)


def fetch_session() -> SmnSession:
    """Load the SMN homepage, solve the challenge, and harvest token+cookies.

    Raises SessionError (or the browser's own error) if there's no token:
    the caller keeps the previous session and retries sooner.
    """
    started = time.monotonic()
    leftovers = clean_browser_leftovers()
    if leftovers:
        log.info("Antes de abrir el navegador se limpiaron %s que habían quedado", leftovers)
    profile_dir = tempfile.mkdtemp(prefix="smn-chromium-")
    try:
        driver = webdriver.Chrome(options=_make_chrome_options(profile_dir))
    except Exception:
        shutil.rmtree(profile_dir, ignore_errors=True)
        raise
    try:
        driver.set_page_load_timeout(PAGE_LOAD_TIMEOUT_SECONDS)
        driver.set_script_timeout(10)
        log.debug("Abriendo %s en el navegador para pasar el control de Cloudflare", SMN_URL)
        driver.get(SMN_URL)
        time.sleep(CHALLENGE_WAIT_SECONDS)

        page = driver.page_source.lower()
        if "just a moment" in page or "checking your browser" in page:
            log.info("Cloudflare pidió verificación; esperando %d s más", CHALLENGE_EXTRA_WAIT_SECONDS)
            time.sleep(CHALLENGE_EXTRA_WAIT_SECONDS)

        token = _extract_token(driver)
        cookies = {c["name"]: c["value"] for c in driver.get_cookies()}
    finally:
        try:
            driver.quit()
        except Exception as err:  # noqa: BLE001
            log.warning("El navegador no se cerró bien (%s); se fuerza el cierre", err)
            kill_browser_processes()
        shutil.rmtree(profile_dir, ignore_errors=True)

    elapsed = time.monotonic() - started
    if not token:
        raise SessionError(f"la página del SMN cargó pero no tenía el token (tardó {elapsed:.0f} s)")
    if "cf_clearance" not in cookies:
        log.warning("Falta la cookie de Cloudflare (cf_clearance); el SMN podría rechazar los pedidos")
    log.debug("Navegador listo en %.0f s (%d cookies)", elapsed, len(cookies))
    return SmnSession(token=token, cookies=cookies, fetched_at=time.time())
