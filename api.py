import json
import os
import random
import time
from dataclasses import dataclass
from typing import Optional
from urllib.parse import urljoin, urlparse, parse_qs, urlencode, urlunparse

import requests
from bs4 import BeautifulSoup
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

BASE_LIST_URL = "https://new.kenyalaw.org/judgments/all/"
OUTFILE = "kenyalaw_all_judgment_urls.txt"
STATE_FILE = "harvest_state.json"

# Set MAX_PAGES=None for full crawl
MAX_PAGES: Optional[int] = None

# Politeness: base delay between successful pages
BASE_SLEEP_SECONDS = 2.0
JITTER_SECONDS = 1.5  # random extra sleep [0..JITTER_SECONDS]

# Per-page retry policy
MAX_PAGE_ATTEMPTS = 5          # retries for the same page number
CONSECUTIVE_EMPTY_PAGES_STOP = 3  # stop only after N truly empty pages in a row

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/121.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
    "Connection": "keep-alive",
}


@dataclass
class HarvestState:
    page_num: int = 1
    empty_pages_in_a_row: int = 0


def load_state(path: str) -> HarvestState:
    if not os.path.exists(path):
        return HarvestState()
    try:
        data = json.loads(open(path, "r", encoding="utf-8").read())
        return HarvestState(
            page_num=int(data.get("page_num", 1)),
            empty_pages_in_a_row=int(data.get("empty_pages_in_a_row", 0)),
        )
    except Exception:
        return HarvestState()


def save_state(path: str, state: HarvestState) -> None:
    with open(path, "w", encoding="utf-8") as f:
        json.dump(
            {"page_num": state.page_num,
                "empty_pages_in_a_row": state.empty_pages_in_a_row},
            f,
            indent=2,
        )


def make_session() -> requests.Session:
    s = requests.Session()
    # This handles some transient errors at the transport layer,
    # but we'll still implement our own per-page retries/backoff.
    retries = Retry(
        total=3,
        backoff_factor=1,
        status_forcelist=[429, 500, 502, 503, 504],
        allowed_methods=["GET"],
        raise_on_status=False,
        respect_retry_after_header=True,
    )
    s.mount("https://", HTTPAdapter(max_retries=retries))
    return s


def load_seen(path: str) -> set[str]:
    if not os.path.exists(path):
        return set()
    with open(path, "r", encoding="utf-8") as f:
        return {line.strip() for line in f if line.strip()}


def looks_like_judgment(url: str) -> bool:
    u = url.lower()
    return "new.kenyalaw.org" in u and "/akn/ke/judgment/" in u


def set_page_param(url: str, page_num: int) -> str:
    parts = urlparse(url)
    q = parse_qs(parts.query)
    q["page"] = [str(page_num)]
    new_query = urlencode(q, doseq=True)
    return urlunparse((parts.scheme, parts.netloc, parts.path, parts.params, new_query, parts.fragment))


def extract_judgment_links(html: str, base_url: str) -> set[str]:
    soup = BeautifulSoup(html, "html.parser")
    links = set()
    for a in soup.select("a[href]"):
        href = a.get("href")
        if not href:
            continue
        full = urljoin(base_url, href)
        if looks_like_judgment(full):
            links.add(full)
    return links


def backoff_sleep(attempt: int, base: float = 5.0, cap: float = 180.0) -> None:
    """
    Exponential backoff with jitter.
    attempt starts at 1.
    """
    exp = min(cap, base * (2 ** (attempt - 1)))
    jitter = random.uniform(0, min(10.0, exp * 0.2))
    time.sleep(exp + jitter)


def polite_sleep() -> None:
    time.sleep(BASE_SLEEP_SECONDS + random.uniform(0, JITTER_SECONDS))


def fetch_page_with_retries(session: requests.Session, url: str) -> Optional[str]:
    """
    Returns HTML text if successful, else None after retries.
    Retries on:
      - timeouts
      - 429/5xx
      - empty body
    """
    for attempt in range(1, MAX_PAGE_ATTEMPTS + 1):
        try:
            t0 = time.time()
            r = session.get(url, headers=HEADERS, timeout=(
                20, 300))  # (connect, read)
            dt = time.time() - t0
            status = r.status_code
            size = len(r.text) if r.text else 0
            print(
                f"HTTP {status} in {dt:.1f}s | bytes={size} | attempt {attempt}/{MAX_PAGE_ATTEMPTS}")

            # Success
            if status == 200 and r.text and size > 2000:
                return r.text

            # Rate limit / transient errors
            if status in (429, 500, 502, 503, 504):
                print(" Transient status, backing off...")
                backoff_sleep(attempt)
                continue

            # Other statuses: treat as failure but retry a couple times
            print(" Unexpected status/body, backing off...")
            backoff_sleep(attempt)
        except (requests.exceptions.ReadTimeout, requests.exceptions.ConnectTimeout):
            print(" Timeout, backing off...")
            backoff_sleep(attempt)
        except requests.exceptions.RequestException as e:
            print(f" Request error: {str(e)[:200]} | backing off...")
            backoff_sleep(attempt)

    return None


def harvest():
    session = make_session()

    seen = load_seen(OUTFILE)
    if not os.path.exists(OUTFILE):
        open(OUTFILE, "a", encoding="utf-8").close()

    state = load_state(STATE_FILE)
    print(
        f" Starting at page={state.page_num} | already have {len(seen)} URLs | empty_streak={state.empty_pages_in_a_row}")

    while True:
        if MAX_PAGES is not None and state.page_num > MAX_PAGES:
            print(" Test limit reached. Stopping.")
            break

        url = set_page_param(BASE_LIST_URL, state.page_num)
        print(f"\n Fetching page={state.page_num}: {url}")

        html = fetch_page_with_retries(session, url)
        if html is None:
            print(" Failed to fetch this page after retries. Stopping to be safe.")
            break

        links = extract_judgment_links(html, url)
        new_links = [u for u in links if u not in seen]

        if new_links:
            with open(OUTFILE, "a", encoding="utf-8") as f:
                for u in sorted(new_links):
                    f.write(u + "\n")
            seen.update(new_links)

        print(
            f" On-page judgments: {len(links)} | New: {len(new_links)} | Total unique: {len(seen)}")

        # Empty-page logic (don’t stop on one bad page)
        if len(links) == 0:
            state.empty_pages_in_a_row += 1
            print(
                f" Empty page streak: {state.empty_pages_in_a_row}/{CONSECUTIVE_EMPTY_PAGES_STOP}")
        else:
            state.empty_pages_in_a_row = 0

        save_state(STATE_FILE, state)

        if state.empty_pages_in_a_row >= CONSECUTIVE_EMPTY_PAGES_STOP:
            print(" Reached consecutive empty page threshold. Likely end of listings.")
            break

        # Move forward
        state.page_num += 1
        save_state(STATE_FILE, state)

        polite_sleep()

    print(f"\n Done. URLs saved in: {OUTFILE}")
    print(f" Resume state saved in: {STATE_FILE}")


if __name__ == "__main__":
    harvest()
