"""Shared helpers: paths, time, JSON IO, HTTP fetching and text normalisation."""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import logging
import re
import threading
import time
import unicodedata
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import requests

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data"
CONFIG_DIR = ROOT / "config"
STATE_DIR = ROOT / "state"

MAYORS_PATH = DATA_DIR / "mayors.json"
CHANGELOG_PATH = DATA_DIR / "changelog.json"
SCHEMA_PATH = DATA_DIR / "schema" / "mayors.schema.json"
SOURCES_PATH = CONFIG_DIR / "sources.json"
AGENT_CONFIG_PATH = CONFIG_DIR / "agent.json"
SEEN_PATH = STATE_DIR / "seen.json"
PENDING_PATH = STATE_DIR / "pending.json"
FEED_HEALTH_PATH = STATE_DIR / "feed_health.json"
REVIEW_QUEUE_PATH = STATE_DIR / "review_queue.json"
REVIEW_LOG_PATH = STATE_DIR / "review_log.md"  # human-readable: media reports awaiting confirmation + recent decisions
RUN_LOG_PATH = STATE_DIR / "last_run.json"

TW_TZ = dt.timezone(dt.timedelta(hours=8))

STATUS_ORDER = ["NOT_STARTED", "PLANNING", "LEGISLATION_PROCUREMENT", "PARTIAL_PILOT", "COMPLETED"]
STATUS_PROGRESS = {"NOT_STARTED": 0, "PLANNING": 25, "LEGISLATION_PROCUREMENT": 50, "PARTIAL_PILOT": 75, "COMPLETED": 100}

USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0 Safari/537.36 PromiseTrackerTW/1.0 "
    "(+https://github.com/BrianC0715/election-promise-tracker)"
)

log = logging.getLogger("agent")


def setup_logging(verbose: bool = False) -> None:
    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        datefmt="%H:%M:%S",
    )


# --------------------------------------------------------------------------- time
def now_tw() -> dt.datetime:
    return dt.datetime.now(TW_TZ)


def today_tw() -> dt.date:
    return now_tw().date()


def iso_now() -> str:
    return now_tw().isoformat(timespec="seconds")


# --------------------------------------------------------------------------- json
def load_json(path: Path, default: Any = None) -> Any:
    if not path.exists():
        return default
    with path.open(encoding="utf-8") as f:
        return json.load(f)


def save_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with tmp.open("w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
        f.write("\n")
    tmp.replace(path)


# --------------------------------------------------------------------------- http
_local = threading.local()
_last_hit: dict[str, float] = {}
_host_lock = threading.Lock()


def http() -> requests.Session:
    s = getattr(_local, "session", None)
    if s is None:
        s = requests.Session()
        s.headers.update(
            {
                "User-Agent": USER_AGENT,
                "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,application/json;q=0.8,*/*;q=0.5",
                "Accept-Language": "zh-TW,zh;q=0.9,en;q=0.5",
            }
        )
        _local.session = s
    return s


def _polite_wait(host: str, delay: float) -> None:
    with _host_lock:
        now = time.monotonic()
        slot = max(now, _last_hit.get(host, 0.0) + delay)
        _last_hit[host] = slot
    if slot > now:
        time.sleep(slot - now)


def fetch(url: str, *, timeout: int = 25, retries: int = 2, polite_delay: float = 0.8) -> requests.Response:
    """GET with retries and a small per-host delay so we stay polite to gov sites."""
    host = urlparse(url).hostname or ""
    last_exc: Exception | None = None
    for attempt in range(retries + 1):
        _polite_wait(host, polite_delay)
        try:
            resp = http().get(url, timeout=timeout, allow_redirects=True)
            if resp.status_code >= 500 and attempt < retries:
                time.sleep(2 * (attempt + 1))
                continue
            return resp
        except requests.RequestException as exc:  # network error, retry
            last_exc = exc
            time.sleep(2 * (attempt + 1))
    assert last_exc is not None
    raise last_exc


def response_text(resp: requests.Response) -> str:
    """Decode a response, fixing the common 'no charset => ISO-8859-1' guess."""
    enc = resp.encoding
    if not enc or enc.lower() in ("iso-8859-1", "latin-1", "ascii"):
        head = resp.content[:4096].decode("ascii", errors="ignore")
        m = re.search(r'charset=["\']?([A-Za-z0-9_\-]+)', head)
        enc = m.group(1) if m else (resp.apparent_encoding or "utf-8")
    try:
        return resp.content.decode(enc, errors="replace")
    except LookupError:
        return resp.content.decode("utf-8", errors="replace")


def sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


# --------------------------------------------------------------------------- text
_QUOTE_CHARS = "「」『』“”‘’\"'《》〈〉【】"
_STRIP_TABLE = str.maketrans("", "", _QUOTE_CHARS)


def normalize_text(s: str) -> str:
    """Normalise text for exact-quote verification.

    Lenient only about presentation (width, whitespace, quote marks, 臺/台),
    never about wording, so fabricated quotes still fail.
    """
    s = unicodedata.normalize("NFKC", s or "")
    s = s.translate(_STRIP_TABLE)
    s = s.replace("臺", "台")
    s = re.sub(r"\s+", "", s)
    return s


def quote_in_text(quote: str, text: str) -> bool:
    q = normalize_text(quote)
    return bool(q) and q in normalize_text(text)


# --------------------------------------------------------------------------- dates
_ISO_RE = re.compile(r"(20\d{2})\s*[-/.年]\s*(\d{1,2})\s*[-/.月]\s*(\d{1,2})\s*日?")
_ROC_RE = re.compile(r"(?<!\d)(1[01]\d)\s*[-/.年]\s*(\d{1,2})\s*[-/.月]\s*(\d{1,2})\s*日?")


def _mk(y: int, m: int, d: int) -> dt.date | None:
    try:
        return dt.date(y, m, d)
    except ValueError:
        return None


def find_dates(text: str) -> list[dt.date]:
    """All plausible dates in text (Gregorian or ROC/民國 years), in order of appearance."""
    found: list[tuple[int, dt.date]] = []
    for m in _ISO_RE.finditer(text or ""):
        d = _mk(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        if d:
            found.append((m.start(), d))
    for m in _ROC_RE.finditer(text or ""):
        d = _mk(int(m.group(1)) + 1911, int(m.group(2)), int(m.group(3)))
        if d:
            found.append((m.start(), d))
    found.sort(key=lambda t: t[0])
    return [d for _, d in found]


def parse_date(value: str | None) -> dt.date | None:
    if not value:
        return None
    try:
        return dt.date.fromisoformat(value[:10])
    except ValueError:
        ds = find_dates(value)
        return ds[0] if ds else None


# --------------------------------------------------------------------------- sources
def host_of(url: str) -> str:
    return (urlparse(url).hostname or "").lower()


def source_tier(url: str, sources_cfg: dict) -> str:
    """'A' = government domain, 'B' = mainstream media, 'C' = everything else."""
    host = host_of(url)
    tiers = sources_cfg.get("tiers", {})
    for suffix in tiers.get("A", {}).get("domainSuffixes", []):
        suffix = suffix.lower().lstrip(".")
        if host == suffix or host.endswith("." + suffix):
            return "A"
    for domain in tiers.get("B", {}).get("domains", []):
        domain = domain.lower().lstrip(".")
        if host == domain or host.endswith("." + domain):
            return "B"
    return "C"


COVERAGE_NOTES = {
    "full": "每日讀取縣市政府新聞稿。",
    "partial": ("縣市政府主網站無法自動讀取（封鎖境外連線或設有機器人驗證，本站不會繞過），目前只讀得到部分局處網站"
                "（{names}）與媒體線索，其他局處的施政可能漏記。"),
    "leads": ("縣市政府網站無法自動讀取（封鎖境外連線或設有機器人驗證，本站不會繞過），目前只能以媒體報導為線索，"
              "且媒體報導須有政府官方文件證實才會更新；顯示「尚未啟動」不代表沒有進度。"),
}


def coverage_for(county: str, sources_cfg: dict, down_urls: set[str] | frozenset[str] = frozenset()) -> dict:
    """How much of a county's official news the daily run can read (shown on the site).

    full    = the government-wide press-release list is configured and enabled
    partial = only bureau-level official sites (the county has a coverage note in sources.json)
    leads   = no tier-A feed at all: media / government-run newspapers, which need official confirmation
    Probe feeds (not yet verified from GitHub's network) do not count until confirmed, and neither do
    feeds that failed in consecutive daily runs (``down_urls``, see run_daily.update_feed_health).
    """
    feeds = [f for f in sources_cfg.get("feeds", {}).get(county, []) if not f.get("disabled") and f["url"] not in down_urls]
    official = [f for f in feeds if not f.get("probe") and not f.get("leads")
                and source_tier(f["url"], sources_cfg) == "A" and f.get("tier", "A") == "A"]
    if not official:
        return {"level": "leads", "note": COVERAGE_NOTES["leads"]}
    if county in sources_cfg.get("notes", {}):
        return {"level": "partial", "note": COVERAGE_NOTES["partial"].format(names="、".join(f["name"] for f in official))}
    return {"level": "full", "note": COVERAGE_NOTES["full"]}
