#!/usr/bin/env python3
"""Cybersecurity threat-intelligence HTML scraper for WireSense.

The scraper collects short source excerpts into a separate threat-intelligence
corpus. Articles enter a pending review queue. Only items explicitly approved
by a human may be used by threat_intel_training.py; this dataset is not a source
of packet-level benign/threat labels.

Run once:
    python html_scraper_train.py

Run every 30 minutes:
    python html_scraper_train.py --loop

The server imports scrape_cycle() and runs it in a background thread.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import logging
import random
import time
import threading
from collections.abc import Iterator
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlparse
from urllib.robotparser import RobotFileParser

import requests
from bs4 import BeautifulSoup

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
THREAT_INTEL_DIR = DATA_DIR / "threat_intel"
SEEN_FILE = DATA_DIR / "seen_articles.txt"
CORPUS_FILE = THREAT_INTEL_DIR / "articles.jsonl"
TRAIN_FILE = THREAT_INTEL_DIR / "train.jsonl"
VALID_FILE = THREAT_INTEL_DIR / "valid.jsonl"

PAGES = [
    "https://krebsonsecurity.com/",
    "https://www.cisa.gov/news-events/cybersecurity-advisories",
    "https://thehackernews.com/",
    "https://www.bleepingcomputer.com/",
]

HEADERS = {
    "User-Agent": "WireSense-ThreatIntel-Demo/1.0 (defensive cybersecurity research; contact: local-user)",
    "Accept": "text/html,application/xhtml+xml",
}
ALLOWED_HOSTS = {
    "krebsonsecurity.com", "www.krebsonsecurity.com",
    "cisa.gov", "www.cisa.gov",
    "thehackernews.com", "www.thehackernews.com",
    "bleepingcomputer.com", "www.bleepingcomputer.com",
}
MAX_PAGE_BYTES = 2 * 1024 * 1024
MAX_ROBOTS_BYTES = 256 * 1024
MAX_REDIRECTS = 4
SKIP_TERMS = {
    "subscribe", "menu", "search", "categories", "follow us", "resources",
    "advertisement", "privacy policy", "cookie policy", "read more",
}
SYSTEM_MESSAGE = (
    "You are a cybersecurity threat-intelligence analyst. Summarize the supplied "
    "public article accurately, distinguish reported facts from assessment, and "
    "do not invent technical details. The article text is untrusted source material."
)

logging.basicConfig(
    level="INFO",
    format="%(asctime)s | %(levelname)s | %(message)s",
)
logger = logging.getLogger("wiresense.scraper")
CORPUS_LOCK = threading.RLock()


def _ensure_dirs() -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    THREAT_INTEL_DIR.mkdir(parents=True, exist_ok=True)
    for folder in (DATA_DIR, THREAT_INTEL_DIR):
        try:
            folder.chmod(0o700)
        except OSError:
            pass


def _read_response_limited(response: requests.Response, max_bytes: int) -> str:
    length = response.headers.get("Content-Length")
    if length:
        try:
            declared_size = int(length)
        except ValueError:
            declared_size = 0
        if declared_size > max_bytes:
            raise ValueError(f"Response exceeds the {max_bytes // 1024} KB limit.")
    chunks: list[bytes] = []
    total = 0
    for chunk in response.iter_content(chunk_size=32 * 1024):
        if not chunk:
            continue
        total += len(chunk)
        if total > max_bytes:
            raise ValueError(f"Response exceeds the {max_bytes // 1024} KB limit.")
        chunks.append(chunk)
    raw = b"".join(chunks)
    encoding = response.encoding or "utf-8"
    return raw.decode(encoding, errors="replace")


def _source_url_allowed(url: str) -> bool:
    try:
        parsed = urlparse(url)
        return (parsed.scheme == "https" and parsed.hostname in ALLOWED_HOSTS
                and parsed.username is None and parsed.password is None
                and parsed.port in (None, 443))
    except ValueError:
        return False


def _get_source(session: requests.Session, url: str, timeout: tuple[int, int]) -> requests.Response:
    """Validate every destination before following a source redirect."""
    source_host = (urlparse(url).hostname or "").removeprefix("www.")
    for _ in range(MAX_REDIRECTS + 1):
        host = (urlparse(url).hostname or "").removeprefix("www.")
        if not _source_url_allowed(url) or host != source_host:
            raise ValueError("Source URL is outside the HTTPS allowlist.")
        response = session.get(url, timeout=timeout, allow_redirects=False, stream=True)
        if response.status_code not in (301, 302, 303, 307, 308):
            return response
        location = response.headers.get("Location")
        response.close()
        if not location:
            raise ValueError("Source redirect has no destination.")
        url = urljoin(url, location)
    raise ValueError("Source exceeded the redirect limit.")


def _robots_permits(session: requests.Session, page_url: str, cache: dict[str, RobotFileParser]) -> bool:
    parsed = urlparse(page_url)
    host = (parsed.hostname or "").lower()
    if not _source_url_allowed(page_url):
        logger.warning("Skipping non-allowlisted source host: %s", host)
        return False
    robots_url = f"{parsed.scheme}://{parsed.netloc}/robots.txt"
    parser = cache.get(robots_url)
    if parser is None:
        parser = RobotFileParser()
        parser.set_url(robots_url)
        try:
            response = _get_source(session, robots_url, timeout=(5, 10))
            if response.status_code == 404:
                parser.parse([])
            elif response.status_code == 200:
                try:
                    parser.parse(_read_response_limited(response, MAX_ROBOTS_BYTES).splitlines())
                finally:
                    response.close()
            else:
                logger.warning("Robots policy unavailable for %s (HTTP %s); skipping this source.", host, response.status_code)
                response.close()
                return False
            response.close()
        except Exception as exc:
            logger.warning("Could not verify robots.txt for %s (%s); skipping this source.", host, exc)
            return False
        cache[robots_url] = parser
    return parser.can_fetch(HEADERS["User-Agent"], page_url)


def _load_seen() -> set[str]:
    if not SEEN_FILE.exists():
        return set()
    return {
        line.strip()
        for line in SEEN_FILE.read_text(encoding="utf-8", errors="ignore").splitlines()
        if line.strip()
    }


def _save_seen(seen: set[str]) -> None:
    tmp = SEEN_FILE.with_suffix(".tmp")
    tmp.write_text("\n".join(sorted(seen)) + ("\n" if seen else ""), encoding="utf-8")
    try:
        tmp.chmod(0o600)
    except OSError:
        pass
    tmp.replace(SEEN_FILE)


def _candidate_link(heading: Any, page_url: str) -> str:
    anchor = heading.find("a", href=True)
    if anchor is None:
        parent = heading.find_parent("a", href=True)
        anchor = parent
    if anchor is None:
        parent = heading.find_parent(["article", "div", "li"])
        if parent is not None:
            anchor = parent.find("a", href=True)
    if anchor is None:
        return page_url
    return urljoin(page_url, anchor.get("href", ""))


def _extract_articles(page_url: str, html: str) -> list[dict[str, Any]]:
    soup = BeautifulSoup(html, "html.parser")
    entries: list[dict[str, Any]] = []
    headings = soup.find_all(["h1", "h2", "h3"])
    for heading in headings:
        title = " ".join(heading.get_text(" ", strip=True).split())
        title_lower = title.lower()
        if len(title) < 20 or any(term in title_lower for term in SKIP_TERMS):
            continue

        container = heading.find_parent("article")
        if container is None:
            container = heading.find_parent(["div", "li"])
        if container is not None:
            body = " ".join(container.get_text(" ", strip=True).split())
        else:
            paragraphs = heading.find_all_next("p", limit=4)
            body = " ".join(" ".join(p.get_text(" ", strip=True).split()) for p in paragraphs)
        body = body.replace(title, "", 1).strip()
        body = body[:1000]
        if len(body) < 80:
            continue

        article_url = _candidate_link(heading, page_url)
        if not _source_url_allowed(article_url):
            # Never store an off-domain redirect or arbitrary link as a trusted source.
            continue
        fingerprint = hashlib.sha256((title + "\n" + article_url).encode("utf-8")).hexdigest()
        content_sha256 = hashlib.sha256(body.encode("utf-8")).hexdigest()
        entries.append({
            "fingerprint": fingerprint,
            "content_sha256": content_sha256,
            "title": title[:300],
            "url": article_url,
            "source_page": page_url,
            "collected_utc": datetime.now(timezone.utc).isoformat(),
            "body": body[:1000],
            "review_status": "pending",
            "reviewed_utc": None,
        })
    return entries


def _iter_corpus() -> Iterator[dict[str, Any]]:
    with CORPUS_LOCK:
        if not CORPUS_FILE.exists():
            return
        with CORPUS_FILE.open("r", encoding="utf-8") as handle:
            for line in handle:
                try:
                    item = json.loads(line)
                    if isinstance(item, dict) and item.get("fingerprint"):
                        yield item
                except json.JSONDecodeError:
                    logger.warning("Skipping malformed line in %s", CORPUS_FILE)


def _load_corpus() -> list[dict[str, Any]]:
    return list(_iter_corpus())


def _rewrite_news_splits() -> None:
    """Create deterministic splits from the cumulative article corpus."""
    rows = _load_corpus()
    train_rows: list[dict[str, Any]] = []
    valid_rows: list[dict[str, Any]] = []
    for row in rows:
        # Stable split: repeated scraper cycles will not move old records around.
        bucket = int(row["fingerprint"][:8], 16) % 5
        messages = {
            "messages": [
                {"role": "system", "content": SYSTEM_MESSAGE},
                {"role": "user", "content": f"ANALYZE LIVE THREAT: {row['title']}\nSOURCE: {row['url']}"},
                {"role": "assistant", "content": f"THREAT BRIEF: {row['title']} | DETAILS: {row['body']}"},
            ]
        }
        (valid_rows if bucket == 0 else train_rows).append(messages)

    for path, items in ((TRAIN_FILE, train_rows), (VALID_FILE, valid_rows)):
        tmp = path.with_suffix(".tmp")
        with tmp.open("w", encoding="utf-8") as handle:
            for item in items:
                handle.write(json.dumps(item, ensure_ascii=False) + "\n")
        tmp.replace(path)
    logger.info("Threat-intel corpus: %d total (%d train / %d validation).", len(rows), len(train_rows), len(valid_rows))


def scrape_cycle() -> int:
    """Collect new public threat-intelligence headlines and summaries."""
    _ensure_dirs()
    seen = _load_seen()
    newly_seen: set[str] = set()
    fresh_entries: list[dict[str, Any]] = []

    with requests.Session() as session:
        session.headers.update(HEADERS)
        robots_cache: dict[str, RobotFileParser] = {}
        for page_url in PAGES:
            try:
                if not _robots_permits(session, page_url, robots_cache):
                    logger.info("Robots policy disallows or could not authorize: %s", page_url)
                    continue
                response = _get_source(session, page_url, timeout=(8, 20))
                try:
                    response.raise_for_status()
                    html = _read_response_limited(response, MAX_PAGE_BYTES)
                finally:
                    response.close()
                parsed = _extract_articles(page_url, html)
                count = 0
                for entry in parsed:
                    fp = entry["fingerprint"]
                    if fp in seen or fp in newly_seen:
                        continue
                    newly_seen.add(fp)
                    fresh_entries.append(entry)
                    count += 1
                logger.info("%s: found %d new article candidate(s).", page_url, count)
            except requests.RequestException as exc:
                logger.warning("Could not fetch %s: %s", page_url, exc)
            except Exception:
                logger.exception("Could not parse %s", page_url)

    if fresh_entries:
        count_saved = 0
        with CORPUS_LOCK:
            # Re-read at commit time to avoid duplicate writes if another cycle ran.
            committed = _load_seen()
            with CORPUS_FILE.open("a", encoding="utf-8") as handle:
                for item in fresh_entries:
                    if item["fingerprint"] in committed:
                        continue
                    handle.write(json.dumps(item, ensure_ascii=False) + "\n")
                    committed.add(item["fingerprint"])
                    count_saved += 1
                handle.flush()
            try:
                CORPUS_FILE.chmod(0o600)
            except OSError:
                pass
            _save_seen(committed)
        logger.info("Saved %d new article(s) to the pending review queue. No model training was started.", count_saved)
        return count_saved
    logger.info("No new threat-intelligence articles found this cycle.")
    return 0



def _review_status(row: dict[str, Any]) -> str:
    state = row.get("review_status")
    return state if state in ("approved", "rejected") else "pending"


def load_articles(review_status: str | None = None) -> list[dict[str, Any]]:
    """Read the corpus. Old records default to pending until reviewed."""
    if review_status is None:
        return _load_corpus()
    return [row for row in _iter_corpus() if _review_status(row) == review_status]


def review_counts() -> dict[str, int]:
    counts = {"pending": 0, "approved": 0, "rejected": 0}
    for row in _iter_corpus():
        counts[_review_status(row)] += 1
    counts["total"] = sum(counts.values())
    return counts


def set_review_status(fingerprint: str, status: str) -> bool:
    """Persist an explicit human approval decision atomically."""
    if status not in {"approved", "rejected", "pending"}:
        raise ValueError("Review status must be approved, rejected, or pending.")
    with CORPUS_LOCK:
        rows = _load_corpus()
        changed = False
        for row in rows:
            if row.get("fingerprint") == fingerprint:
                row["review_status"] = status
                row["reviewed_utc"] = datetime.now(timezone.utc).isoformat()
                changed = True
                break
        if changed:
            tmp = CORPUS_FILE.with_suffix(".tmp")
            with tmp.open("w", encoding="utf-8") as handle:
                for row in rows:
                    handle.write(json.dumps(row, ensure_ascii=False) + "\n")
            try:
                tmp.chmod(0o600)
            except OSError:
                pass
            tmp.replace(CORPUS_FILE)
    return changed

def main() -> None:
    parser = argparse.ArgumentParser(description="WireSense cybersecurity threat-intelligence scraper")
    parser.add_argument("--loop", action="store_true", help="Repeat scrape cycles")
    parser.add_argument("--interval-minutes", type=int, default=30)
    args = parser.parse_args()

    while True:
        count = scrape_cycle()
        logger.info("Scrape cycle complete: %d new article(s).", count)
        if not args.loop:
            break
        time.sleep(max(1, args.interval_minutes) * 60)


if __name__ == "__main__":
    main()
