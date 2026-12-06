"""
gamethumbs cache warmer

Downloads the Dispatcharr XMLTV guide, collects every channel logo and programme
icon URL that points at game-thumbs, and requests them so game-thumbs renders and
caches them before Dispatcharr / clients ask for them.

game-thumbs keys its cache on md5(path + query string), so URLs are requested with
the same percent-encoding clients use (spaces -> %20). The hostname is not part of
the key, which is why GAMETHUMBS_INTERNAL_URL can point at the container directly.

GAMETHUMBS_URL may list several addresses (comma separated) for guides where different
tools (e.g. Teamarr and EPG Alligator) reach the same game-thumbs by different names.
"""

import os
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone


def env_int(name, default):
    try:
        return int(os.environ.get(name, default))
    except ValueError:
        sys.exit(f"Invalid integer for {name}: {os.environ.get(name)!r}")


EPG_URL = os.environ.get("EPG_URL", "").strip()
GAMETHUMBS_URLS = [u.strip().rstrip("/") for u in os.environ.get("GAMETHUMBS_URL", "").split(",") if u.strip()]
GAMETHUMBS_INTERNAL_URL = os.environ.get("GAMETHUMBS_INTERNAL_URL", "").strip().rstrip("/")
RUN_AT_MINUTES = os.environ.get("RUN_AT_MINUTES", "25")
RUN_ON_STARTUP = os.environ.get("RUN_ON_STARTUP", "true").lower() in ("1", "true", "yes")
CONCURRENCY = env_int("CONCURRENCY", 6)
LOOKAHEAD_HOURS = env_int("LOOKAHEAD_HOURS", 24)
REQUEST_TIMEOUT = env_int("REQUEST_TIMEOUT", 120)
MAX_RETRIES = env_int("MAX_RETRIES", 3)
CACHED_THRESHOLD_MS = env_int("CACHED_THRESHOLD_MS", 500)

# Characters left as-is when encoding; matches what browsers / requests send.
SAFE_CHARS = "!#$%&'()*+,/:;=?@[]~"
USER_AGENT = "gamethumbs-warmer/1.0.0"


def log(msg):
    print(f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] {msg}", flush=True)


def parse_minutes(spec):
    minutes = sorted({int(m) for m in spec.replace(" ", "").split(",") if m != ""})
    if not minutes or any(m < 0 or m > 59 for m in minutes):
        sys.exit(f"RUN_AT_MINUTES must be a comma-separated list of 0-59, got {spec!r}")
    return minutes


def parse_xmltv_time(value):
    # XMLTV format: "20261001190000 +0000" (offset optional)
    value = (value or "").strip()
    try:
        if " " in value:
            return datetime.strptime(value, "%Y%m%d%H%M%S %z")
        return datetime.strptime(value[:14], "%Y%m%d%H%M%S").replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def gamethumbs_base(url):
    """The GAMETHUMBS_URL entry this URL is under, or None."""
    for base in sorted(GAMETHUMBS_URLS, key=len, reverse=True):  # most specific first
        if url.lower().startswith(base.lower() + "/"):
            return base
    return None


def is_gamethumbs(url):
    return gamethumbs_base(url) is not None


def image_path(url):
    """The part of the URL after the game-thumbs address ("/nhl/.../thumb.png?...")."""
    return url[len(gamethumbs_base(url)):]


def fetch_epg():
    req = urllib.request.Request(EPG_URL, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=REQUEST_TIMEOUT) as resp:
        return resp.read()


def collect_urls(xml_bytes):
    """Return (channel_urls, programme_urls) in guide order, deduplicated."""
    root = ET.fromstring(xml_bytes)
    now = datetime.now(timezone.utc)
    horizon = now + timedelta(hours=LOOKAHEAD_HOURS)

    channel_urls, programme_urls = [], []
    seen = set()

    def add(target, url):
        if url and is_gamethumbs(url) and url not in seen:
            seen.add(url)
            target.append(url)

    for ch in root.iter("channel"):
        for icon in ch.findall("icon"):
            add(channel_urls, icon.get("src"))

    for prog in root.iter("programme"):
        icons = [i.get("src") for i in prog.findall("icon")]
        if not any(u and is_gamethumbs(u) for u in icons):
            continue
        start = parse_xmltv_time(prog.get("start"))
        stop = parse_xmltv_time(prog.get("stop"))
        # Skip programmes that already ended or start beyond the look-ahead window.
        if stop and stop <= now:
            continue
        if start and start > horizon:
            continue
        for url in icons:
            add(programme_urls, url)

    return channel_urls, programme_urls


def to_request_url(url):
    if GAMETHUMBS_INTERNAL_URL:
        url = GAMETHUMBS_INTERNAL_URL + image_path(url)
    return urllib.parse.quote(url, safe=SAFE_CHARS)


class RateLimitGate:
    """Shared pause so all workers back off together when game-thumbs returns 429."""

    def __init__(self):
        self._lock = threading.Lock()
        self._resume_at = 0.0

    def pause(self, seconds):
        with self._lock:
            self._resume_at = max(self._resume_at, time.monotonic() + seconds)

    def wait(self):
        while True:
            with self._lock:
                delay = self._resume_at - time.monotonic()
            if delay <= 0:
                return
            time.sleep(delay)


def retry_after_seconds(headers):
    for name in ("Retry-After", "RateLimit-Reset"):
        value = headers.get(name)
        if value:
            try:
                return max(1, int(float(value))) + 1
            except ValueError:
                pass
    return 30


def warm_one(url, gate):
    """Return (status, elapsed_ms, attempts). status is 'cached', 'generated' or 'failed:<reason>'."""
    request_url = to_request_url(url)
    reason = "unknown"
    for attempt in range(1, MAX_RETRIES + 2):
        gate.wait()
        started = time.monotonic()
        try:
            req = urllib.request.Request(request_url, headers={"User-Agent": USER_AGENT})
            with urllib.request.urlopen(req, timeout=REQUEST_TIMEOUT) as resp:
                resp.read()
            elapsed = int((time.monotonic() - started) * 1000)
            status = "cached" if elapsed < CACHED_THRESHOLD_MS else "generated"
            return status, elapsed, attempt
        except urllib.error.HTTPError as e:
            if e.code == 429:
                wait = retry_after_seconds(e.headers)
                log(f"  rate limited by game-thumbs, pausing {wait}s")
                gate.pause(wait)
                reason = "HTTP 429"
                continue
            reason = f"HTTP {e.code}"
            if e.code == 404 or (400 <= e.code < 500 and e.code != 408):
                break  # bad team/league name etc. - retrying won't help
        except Exception as e:  # timeouts, connection resets
            reason = type(e).__name__
        if attempt <= MAX_RETRIES:
            time.sleep(min(5 * attempt, 30))
    return f"failed:{reason}", 0, attempt


def short(url):
    path = urllib.parse.unquote(image_path(url))
    return path if len(GAMETHUMBS_URLS) == 1 else f"{gamethumbs_base(url)}{path}"


def run_once():
    started = time.monotonic()
    log(f"Fetching EPG: {EPG_URL}")
    try:
        xml_bytes = fetch_epg()
        channel_urls, programme_urls = collect_urls(xml_bytes)
    except Exception as e:
        log(f"ERROR: could not load EPG ({type(e).__name__}: {e})")
        return

    urls = channel_urls + programme_urls
    log(f"Found {len(channel_urls)} channel logo(s) and {len(programme_urls)} programme image(s) "
        f"within {LOOKAHEAD_HOURS}h; warming with concurrency {CONCURRENCY}")
    if not urls:
        return

    gate = RateLimitGate()
    counts = {"cached": 0, "generated": 0, "failed": 0}
    with ThreadPoolExecutor(max_workers=CONCURRENCY) as pool:
        results = pool.map(lambda u: (u, *warm_one(u, gate)), urls)
        for url, status, elapsed, attempts in results:
            if status.startswith("failed"):
                counts["failed"] += 1
                log(f"  FAILED ({status.split(':', 1)[1]}, {attempts} attempt(s)): {short(url)}")
            else:
                counts[status] += 1
                if status == "generated":
                    log(f"  generated in {elapsed / 1000:.1f}s: {short(url)}")

    log(f"Done in {time.monotonic() - started:.0f}s: {counts['generated']} generated, "
        f"{counts['cached']} already cached, {counts['failed']} failed")


def seconds_until_next(minutes):
    now = datetime.now()
    for m in minutes:
        candidate = now.replace(minute=m, second=0, microsecond=0)
        if candidate > now:
            return (candidate - now).total_seconds(), candidate
    candidate = (now + timedelta(hours=1)).replace(minute=minutes[0], second=0, microsecond=0)
    return (candidate - now).total_seconds(), candidate


def main():
    if not EPG_URL or not GAMETHUMBS_URLS:
        sys.exit("EPG_URL and GAMETHUMBS_URL must be set")
    minutes = parse_minutes(RUN_AT_MINUTES)
    log(f"gamethumbs-warmer starting: runs at minute(s) {minutes} past each hour, "
        f"concurrency {CONCURRENCY}, look-ahead {LOOKAHEAD_HOURS}h"
        + (f", requests via {GAMETHUMBS_INTERNAL_URL}" if GAMETHUMBS_INTERNAL_URL else ""))
    log(f"Warming images under: {', '.join(GAMETHUMBS_URLS)}")

    if RUN_ON_STARTUP:
        run_once()
    while True:
        delay, when = seconds_until_next(minutes)
        log(f"Next run at {when.strftime('%H:%M')}")
        time.sleep(delay)
        run_once()


if __name__ == "__main__":
    main()
