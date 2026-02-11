import re
import time
import random
from urllib.parse import urljoin

import requests
from bs4 import BeautifulSoup
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

BASE = "https://new.kenyalaw.org"

# Pages that *list* courts/tribunals and link to /judgments/<CODE>/
SEED_URLS = [
    f"{BASE}/judgments/",  # may redirect or be minimal, but keep it
    f"{BASE}/judgments/all/",
    f"{BASE}/judgments/court-class/superior-courts/",
    f"{BASE}/judgments/court-class/subordinate-courts/",
    f"{BASE}/judgments/court-class/small-claims-court/",
    f"{BASE}/judgments/court-class/tribunals/",
    f"{BASE}/judgments/court-class/civil-and-human-rights-tribunals/",
    f"{BASE}/judgments/court-class/commercial-tribunals/",
    f"{BASE}/judgments/court-class/environment-and-land-tribunals/",
    f"{BASE}/judgments/court-class/intellectual-property-tribunals/",
    f"{BASE}/judgments/court-class/regional-and-international-courts/",
    f"{BASE}/judgments/court-class/elections/",
]

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/121.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
    "Connection": "keep-alive",
}

# Match /judgments/<CODE>/ where CODE is usually A-Z letters, sometimes mixed (keep permissive)
CODE_FROM_JUDGMENTS_PATH = re.compile(r"/judgments/([^/?#]+)/?$", re.I)


def make_session() -> requests.Session:
    s = requests.Session()
    retries = Retry(
        total=6,
        backoff_factor=2,
        status_forcelist=[429, 500, 502, 503, 504],
        allowed_methods=["GET"],
        raise_on_status=False,
        respect_retry_after_header=True,
    )
    s.mount("https://", HTTPAdapter(max_retries=retries))
    return s


def fetch(session: requests.Session, url: str) -> str | None:
    try:
        t0 = time.time()
        r = session.get(url, headers=HEADERS, timeout=(20, 240))
        dt = time.time() - t0
        print(f"HTTP {r.status_code} in {dt:.1f}s | {url}")
        if r.status_code == 200 and r.text and len(r.text) > 1000:
            return r.text
        return None
    except requests.RequestException as e:
        print(f"ERR {url}: {e}")
        return None


def extract_codes_from_html(html: str, base_url: str) -> set[str]:
    soup = BeautifulSoup(html, "html.parser")
    codes: set[str] = set()

    for a in soup.select("a[href]"):
        href = a.get("href")
        if not href:
            continue
        full = urljoin(base_url, href)

        # Only look at same-host /judgments/ links
        if "new.kenyalaw.org" not in full:
            continue
        if "/judgments/" not in full:
            continue

        # Normalize: strip query/fragment by splitting
        full_clean = full.split("#")[0]

        m = CODE_FROM_JUDGMENTS_PATH.search(full_clean)
        if not m:
            continue

        code = m.group(1).strip().lower()

        # Filter out non-code “directory” pages
        if code in {
            "all", "court-class", "search", "advanced-search", "years", "topics"
        }:
            continue

        # Some pages might be nested like /judgments/court-class/... which we don't want as codes
        if "/" in code:
            continue

        # Keep permissive: many are alpha; some could be mixed
        if len(code) < 2:
            continue

        codes.add(code)

    return codes


def normalize_user_list(raw: str) -> set[str]:
    # split on commas / whitespace, normalize, drop empties
    parts = re.split(r"[,\s]+", raw.strip())
    out = set()
    for p in parts:
        p = p.strip()
        if not p:
            continue
        out.add(p.lower())
    return out


def main(user_codes_raw: str):
    session = make_session()
    discovered: set[str] = set()

    for url in SEED_URLS:
        html = fetch(session, url)
        if html:
            found = extract_codes_from_html(html, url)
            print(f"  ↳ found {len(found)} codes on {url}")
            discovered |= found

        time.sleep(2.0 + random.uniform(0, 1.5))  # politeness

    user_codes = normalize_user_list(user_codes_raw)

    missing_from_user = sorted(discovered - user_codes)
    extra_in_user = sorted(user_codes - discovered)

    print("\n================ RESULTS ================")
    print("Discovered codes (from site):", len(discovered))
    print("Your codes:", len(user_codes))

    print("\nMissing from your list (site has, you don’t):")
    for c in missing_from_user:
        print("  -", c)

    print("\nExtra in your list (you have, not found via these index pages):")
    for c in extra_in_user:
        print("  -", c)

    print("\nTip: if 'extra' items still appear in /akn/ URLs, they may be valid even if not linked in nav.")


if __name__ == "__main__":
    # Paste your list here (raw). This is your message list (as-is).
    USER_CODES_RAW = """
    KESC, KECA, KEHC, KEELRC, KEELC, KEIC, KEMC, KEKC, SCC, kesdt, ketat, kelat, cpt, afchpr, CT, KECMAT,
    KEEAT, KEHAT, KELEAT, KEPPDT, KESDT, KESCAT, KECMT, KECT, KECPT, KEIAT, KEMSET, KENCCART, KEST, KETAT,
    KETLABT, KEBPRT, KEET, KELAT, KENET, KERRT, WAT, CPT, KEIPT
    """
    main(USER_CODES_RAW)
