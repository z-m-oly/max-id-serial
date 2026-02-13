import json
import os
import random
import time
from typing import Optional, Tuple

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

BASE = "https://new.kenyalaw.org"

# Validated Kenya Law court codes (lowercase)
COURT_CODES = sorted({
    "kesc", "keca", "kehc", "keelrc", "keelc", "keic", "kemc", "kekc", "scc", "kesdt", "ketat",
    "kelat", "cpt", "afchpr", "ct", "kecmat", "keeat", "kehat", "keleat", "keppdt", "kescat",
    "kecmt", "kect", "kecpt", "keiat", "kemset", "kenccart", "kest", "ketlabt", "kebprt",
    "keet", "kenet", "kerrt", "wat", "keipt"
})

# --- Configure your year range here ---
START_YEAR = 2020
END_YEAR = 2024

OUTFILE = "max_serial_by_court_year.json"
STATEFILE = "max_serial_state.json"

# Politeness: robots.txt crawl-delay is commonly 5s; keep >= 5 seconds.
BASE_SLEEP = 2.5
JITTER = 2.0

# Max-finding logic
MISS_WINDOW = 60        # "past end" = 60 consecutive misses (404/410)
EXP_START = 64          # first exponential step
EXP_CAP = 200000        # safety ceiling; adjust upward if ever needed

# Rotate a realistic UA per *session* (not per request)
USER_AGENTS = [
    # Chrome (Windows)
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/120.0.0.0 Safari/537.36",

    # Chrome (Linux)
    "Mozilla/5.0 (X11; Linux x86_64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/119.0.0.0 Safari/537.36",

    # Firefox (Windows)
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:121.0) "
    "Gecko/20100101 Firefox/121.0",

    # Firefox (Linux)
    "Mozilla/5.0 (X11; Ubuntu; Linux x86_64; rv:120.0) "
    "Gecko/20100101 Firefox/120.0",

    # Edge (Windows)
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/120.0.0.0 Safari/537.36 "
    "Edg/120.0.0.0",
]


def nap(extra: float = 0.0) -> None:
    """Polite delay with jitter."""
    time.sleep(extra + BASE_SLEEP + random.uniform(0, JITTER))


def make_session() -> requests.Session:
    """
    Create a requests Session with:
    - retry/backoff for transient errors
    - a single realistic browser-ish header set per session
    """
    s = requests.Session()

    ua = random.choice(USER_AGENTS)
    s.headers.update({
        "User-Agent": ua,
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "en-US,en;q=0.9",
        "Connection": "keep-alive",
    })

    retries = Retry(
        total=5,
        backoff_factor=2,
        status_forcelist=[429, 500, 502, 503, 504],
        allowed_methods=["GET", "HEAD"],
        raise_on_status=False,
        respect_retry_after_header=True,
    )
    s.mount("https://", HTTPAdapter(max_retries=retries))
    return s


def load_json(path: str, default):
    if not os.path.exists(path):
        return default
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def save_json(path: str, obj) -> None:
    with open(path, "w", encoding="utf-8") as f:
        json.dump(obj, f, indent=2)


def probe_exists(session: requests.Session, court: str, year: int, serial: int) -> Tuple[Optional[int], Optional[str]]:
    """
    Probe short ID URL. Kenya Law often redirects to canonical eng@date.
    Returns (status_code, final_url).
    """
    url = f"{BASE}/akn/ke/judgment/{court}/{year}/{serial}/"
    try:
        r = session.head(url, timeout=(15, 60), allow_redirects=True)
        if r.status_code in (405, 403):
            r = session.get(url, timeout=(15, 120), allow_redirects=True)
        return r.status_code, r.url
    except requests.RequestException:
        return None, None


def is_hit(status: Optional[int]) -> bool:
    return status in (200, 301, 302)


def is_miss(status: Optional[int]) -> bool:
    return status in (404, 410)


def miss_window(session: requests.Session, court: str, year: int, start_serial: int, window: int) -> bool:
    """
    True if [start_serial, start_serial+window-1] are all misses (404/410).
    If any hit occurs, returns False.
    """
    for s in range(start_serial, start_serial + window):
        status, _ = probe_exists(session, court, year, s)
        if is_hit(status):
            return False
        # Unknown/transient: not safe to declare past end
        if status is None or (not is_miss(status) and not is_hit(status)):
            return False
        nap(0.0)
    return True


def find_any_hit_near_start(session: requests.Session, court: str, year: int) -> Optional[int]:
    """
    Find a first "anchor" hit without scanning from 1 forever.
    Expand this ladder if older years have higher minimum serials.
    """
    candidates = [1, 5, 10, 25, 50, 100, 200, 400, 800,
                  1200, 2000, 4000, 8000, 12000, 20000, 40000]
    for c in candidates:
        status, _ = probe_exists(session, court, year, c)
        if is_hit(status):
            return c
        nap(0.0)
    return None


def find_max_serial(session: requests.Session, court: str, year: int) -> int:
    """
    Robust max finder:
    1) anchor hit (if none, return 0)
    2) exponential search to bracket end (miss-window handles gaps)
    3) binary search for last hit within bracket
    4) forward polish until miss-window triggers
    """
    anchor = find_any_hit_near_start(session, court, year)
    if anchor is None:
        return 0

    lo = anchor
    hi = anchor
    step = EXP_START

    # Exponential bracketing
    while True:
        hi = min(EXP_CAP, lo + step)
        print(f"  ↗ bracket {court} {year}: lo={lo} hi={hi} step={step}")

        status, _ = probe_exists(session, court, year, hi)

        if is_hit(status):
            lo = hi
            step *= 2
            nap(0.1)
            if lo >= EXP_CAP:
                break
            continue

        if miss_window(session, court, year, hi, MISS_WINDOW):
            break

        # gaps: keep expanding
        lo = hi
        step *= 2
        nap(0.1)
        if lo >= EXP_CAP:
            break

    # Binary search for last hit in [anchor, hi]
    left = anchor
    right = hi
    best = anchor

    while left <= right:
        mid = (left + right) // 2
        status, _ = probe_exists(session, court, year, mid)

        if is_hit(status):
            best = max(best, mid)
            left = mid + 1
        else:
            right = mid - 1

        nap(0.0)

    # Forward polish: walk forward until a miss-window
    s = best + 1
    while s <= hi:
        status, _ = probe_exists(session, court, year, s)
        if is_hit(status):
            best = s
            s += 1
            nap(0.0)
            continue

        if is_miss(status) and miss_window(session, court, year, s, MISS_WINDOW):
            break

        s += 1
        nap(0.0)

    return best


def main():
    session = make_session()
    print(f" Session User-Agent: {session.headers.get('User-Agent')}")

    out = load_json(OUTFILE, {})  # out[year][court] = max_serial
    state = load_json(STATEFILE, {"year": START_YEAR, "court_idx": 0})

    #  Reset resume pointer if it's outside this run's year range
    if state["year"] < START_YEAR or state["year"] > END_YEAR:
        print(
            f" State year {state['year']} outside {START_YEAR}-{END_YEAR}; resetting resume state.")
        state = {"year": START_YEAR, "court_idx": 0}
        save_json(STATEFILE, state)

    for year in range(state["year"], END_YEAR + 1):
        if str(year) not in out:
            out[str(year)] = {}

        start_court_idx = state["court_idx"] if year == state["year"] else 0

        for i in range(start_court_idx, len(COURT_CODES)):
            court = COURT_CODES[i]

            # Skip if already computed
            if court in out[str(year)]:
                continue

            print(f"\n=== Finding max: {court} {year} ===")
            mx = find_max_serial(session, court, year)

            out[str(year)][court] = mx
            save_json(OUTFILE, out)

            # update resume state
            state = {"year": year, "court_idx": i + 1}
            save_json(STATEFILE, state)

            print(f" max_serial[{court}][{year}] = {mx}")
            nap(0.5)

        # year done; reset court index for next year
        state = {"year": year + 1, "court_idx": 0}
        save_json(STATEFILE, state)

    print(f"\n Done. Wrote {OUTFILE}")


if __name__ == "__main__":
    main()
