"""IMSLP score search and download via the MediaWiki API.

IMSLP requires accepting a disclaimer before file downloads. This module
handles the multi-step download gate:
  1. Search for the work via opensearch
  2. Parse the wiki page to find PDF file entries (via we_file_download
     elements with we_file_info containing "PDF")
  3. Navigate the "friendly redirect" interstitial by setting the
     redirectPassed cookie
  4. Accept the per-file disclaimer via Special:IMSLPDisclaimerAccept/{id}
  5. Download the actual PDF file

This is the most fragile part of the pipeline — IMSLP's page structure
changes occasionally. All scraping logic is wrapped in try/except with
clear diagnostics so failures point at what needs updating.
"""

import logging
import random
import re
import threading
import time
from pathlib import Path
from urllib.parse import quote, unquote, urljoin

import requests
from bs4 import BeautifulSoup

from config import IMSLP_API_URL, IMSLP_REQUEST_DELAY
from models import Score

logger = logging.getLogger(__name__)

_SCRAPE_OUTDATED_MSG = (
    "IMSLP scraping logic may be outdated. The page structure might have "
    "changed. Please check fetcher.py and update the selectors/URL patterns. "
    "Error: %s"
)

# Realistic browser User-Agent — IMSLP blocks bot-like UAs on downloads
_USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10.15; rv:128.0) "
    "Gecko/20100101 Firefox/128.0"
)

_DISCLAIMER_WAIT: float = 5.0  # seconds to wait before download

SESSION = requests.Session()
SESSION.headers.update({"User-Agent": _USER_AGENT})
# Cookies needed for IMSLP downloads
SESSION.cookies.set("imslpdisclaimer", "agreed", domain="imslp.org")
SESSION.cookies.set("redirectPassed", "1", domain="imslp.org")

_last_request_time: float = 0.0
_rate_lock = threading.Lock()


def _rate_limit() -> None:
    """Enforce minimum delay between IMSLP requests (thread-safe)."""
    global _last_request_time
    with _rate_lock:
        elapsed = time.time() - _last_request_time
        if elapsed < IMSLP_REQUEST_DELAY:
            time.sleep(IMSLP_REQUEST_DELAY - elapsed)
        _last_request_time = time.time()


# ---------------------------------------------------------------------------
# Step 1: Search for the work
# ---------------------------------------------------------------------------

def _normalize_piece_for_imslp(piece: str) -> str:
    """Normalize a piece name to match IMSLP's wiki page naming convention.

    IMSLP uses "No." without a trailing space (e.g. "Symphony No.5")
    and omits key descriptions from the base title.
    """
    # "No. 5" -> "No.5"
    normalized = re.sub(r"No\.\s+", "No.", piece)
    # Strip "in X major/minor" key descriptions
    normalized = re.sub(
        r"\s+in\s+[A-G][-#b]*(?:-flat|-sharp)?(?:\s+(?:major|minor|Major|Minor))?",
        "", normalized,
    )
    return normalized.strip()


def _opensearch(query: str) -> list[str]:
    """Run a single IMSLP opensearch and return matching page titles.

    IMSLP's opensearch returns [query, [titles]] (2 elements), unlike
    Wikipedia which returns [query, [titles], [descriptions], [urls]].
    """
    _rate_limit()
    params = {
        "action": "opensearch",
        "search": query,
        "limit": 10,
        "format": "json",
    }
    try:
        resp = SESSION.get(IMSLP_API_URL, params=params, timeout=15)
        resp.raise_for_status()
        data = resp.json()
    except (requests.RequestException, ValueError) as exc:
        logger.error("IMSLP opensearch failed for '%s': %s", query, exc)
        return []

    if len(data) < 2 or not data[1]:
        return []
    return data[1]


def search_imslp(piece: str, composer: str) -> str | None:
    """Search IMSLP for a work and return the page title (wiki page name).

    Tries multiple query formats because IMSLP's opensearch is very
    literal — it matches against wiki page titles which follow a strict
    convention like "Symphony No.5 (Beethoven, Ludwig van)".
    """
    normalized = _normalize_piece_for_imslp(piece)
    composer_lower = composer.lower()

    queries = [
        f"{normalized} ({composer}",
        f"{piece} ({composer}",
        f"{normalized}",
    ]
    seen: set[str] = set()
    unique_queries: list[str] = []
    for q in queries:
        if q not in seen:
            seen.add(q)
            unique_queries.append(q)

    for query in unique_queries:
        titles = _opensearch(query)
        if not titles:
            logger.debug("No IMSLP results for '%s'", query)
            continue

        for title in titles:
            if composer_lower in title.lower():
                logger.info("Found IMSLP page: %s (query: '%s')", title, query)
                return title

        if composer_lower in query.lower():
            logger.info("Using first IMSLP result: %s (query: '%s')", titles[0], query)
            return titles[0]

    logger.warning("No IMSLP results for '%s' by %s after all query variants", piece, composer)
    return None


# ---------------------------------------------------------------------------
# Step 2: Scrape the wiki page for PDF file identifiers
# ---------------------------------------------------------------------------

def _scrape_pdf_ids(page_title: str) -> list[tuple[str, str]]:
    """Scrape the IMSLP wiki page and return (index_id, label) pairs for PDFs.

    Uses the MediaWiki parse API to get the page HTML, then looks for
    we_file_download elements whose sibling we_file_info contains "PDF".
    Returns only PDF entries, sorted with "Complete Score" first.
    """
    _rate_limit()

    params = {
        "action": "parse",
        "page": page_title,
        "prop": "text",
        "format": "json",
        "redirects": "true",
    }

    try:
        resp = SESSION.get(IMSLP_API_URL, params=params, timeout=30)
        resp.raise_for_status()
        data = resp.json()
    except (requests.RequestException, ValueError) as exc:
        logger.error("Failed to fetch IMSLP page '%s': %s", page_title, exc)
        return []

    html = data.get("parse", {}).get("text", {}).get("*", "")

    # Handle redirect stubs (short HTML with a link to the real page)
    if not html or len(html) < 1000:
        redirect_match = re.search(r'title="([^"]+)"', html or "")
        if redirect_match:
            redirect_title = redirect_match.group(1)
            logger.info("Following IMSLP redirect: %s -> %s", page_title, redirect_title)
            return _scrape_pdf_ids(redirect_title)
        if not html:
            logger.warning("Empty page content for '%s'", page_title)
            return []

    try:
        return _extract_pdf_ids_from_html(html, page_title)
    except Exception as exc:
        logger.error(_SCRAPE_OUTDATED_MSG, exc)
        return []


def _extract_pdf_ids_from_html(
    html: str, page_title: str
) -> list[tuple[str, str]]:
    """Parse IMSLP page HTML and extract (index_id, label) for PDF files.

    IMSLP pages structure file entries as:
      <div class="we_file_download">
        <a href=".../Special:ImagefromIndex/{id}">Label</a>
        ...
      </div>
    with a sibling <div class="we_file_info"> containing the file type.

    We filter to only entries where we_file_info contains "PDF".
    """
    soup = BeautifulSoup(html, "html.parser")
    results: list[tuple[str, str]] = []
    seen_ids: set[str] = set()

    file_downloads = soup.find_all(class_="we_file_download")

    for fd in file_downloads:
        # Check if this entry is a PDF by looking at sibling info
        parent = fd.parent
        if not parent:
            continue

        info_text = ""
        for cls in ("we_file_info", "we_file_info2"):
            info_el = parent.find(class_=cls)
            if info_el:
                info_text += " " + info_el.get_text(strip=True)

        if "PDF" not in info_text.upper():
            continue

        # Extract ImagefromIndex ID from the download link
        for a_tag in fd.find_all("a", href=True):
            href = a_tag["href"]
            match = re.search(r"ImagefromIndex/(\d+)", href)
            if match:
                idx = match.group(1)
                if idx not in seen_ids:
                    seen_ids.add(idx)
                    label = a_tag.get_text(strip=True)
                    results.append((idx, label))
                break

    # If the structured approach found nothing, fall back to regex
    if not results:
        # Look for any ImagefromIndex IDs in the raw HTML
        for m in re.finditer(r"ImagefromIndex/(\d+)", html):
            idx = m.group(1)
            if idx not in seen_ids:
                seen_ids.add(idx)
                results.append((idx, "Unknown"))

    # Sort: prefer "Complete Score" entries first
    def _sort_key(item: tuple[str, str]) -> tuple[int, str]:
        label = item[1].lower()
        if "complete score" in label:
            return (0, label)
        elif "complete" in label:
            return (1, label)
        elif "score" in label:
            return (2, label)
        return (3, label)

    results.sort(key=_sort_key)

    if results:
        logger.info(
            "Found %d PDF entry/entries on '%s' (first: %s — %s)",
            len(results), page_title, results[0][1], results[0][0],
        )
    else:
        logger.warning(
            "No PDF entries found on '%s'. "
            "IMSLP page structure may have changed — check fetcher.py selectors.",
            page_title,
        )

    return results


# ---------------------------------------------------------------------------
# Step 3: Download through the disclaimer gate
# ---------------------------------------------------------------------------

def _extract_cdn_url(index_id: str) -> str | None:
    """Get the CDN download URL for a file by visiting the ImageHandler page.

    IMSLP's download flow:
      1. Accept disclaimer -> redirects to Special:IMSLPImageHandler/{id}
      2. ImageHandler page contains a JS timer that eventually redirects
         to the actual CDN file URL (e.g. //s9.imslp.org/files/...).
      3. The CDN URL is embedded in the page HTML — we extract it directly.
    """
    _rate_limit()

    # Step 1: Accept disclaimer to get the imslpdisclaimeraccepted cookie
    accept_url = f"https://imslp.org/wiki/Special:IMSLPDisclaimerAccept/{index_id}"
    try:
        SESSION.get(accept_url, timeout=20, allow_redirects=False)
    except requests.RequestException:
        pass  # We just need the cookie set; the redirect itself may fail

    # Step 2: Visit the ImageHandler page to find the CDN URL
    _rate_limit()
    handler_url = f"https://imslp.org/wiki/Special:IMSLPImageHandler/{index_id}"
    try:
        resp = SESSION.get(handler_url, timeout=20)
        resp.raise_for_status()
    except requests.RequestException as exc:
        logger.error("Failed to load ImageHandler for ID %s: %s", index_id, exc)
        return None

    # Step 3: Extract CDN URL from the page
    # Pattern: //s{N}.imslp.org/files/imglnks/.../{filename}.pdf
    match = re.search(
        r"((?:https?:)?//[a-z0-9]+\.imslp\.org/files/imglnks/[^\s\"'<>]+\.pdf)",
        resp.text,
    )
    if match:
        cdn_url = match.group(1)
        if cdn_url.startswith("//"):
            cdn_url = "https:" + cdn_url
        logger.info("Found CDN URL for ID %s: %s", index_id, cdn_url)
        return cdn_url

    # Fallback: check data attributes (HTML-encoded URLs)
    match = re.search(
        r"(https?&#58;//[a-z0-9]+\.imslp\.org/files/imglnks/[^\s\"'<>]+\.pdf)",
        resp.text,
    )
    if match:
        import html as html_mod
        cdn_url = html_mod.unescape(match.group(1))
        logger.info("Found CDN URL (html-escaped) for ID %s: %s", index_id, cdn_url)
        return cdn_url

    logger.warning(
        "Could not find CDN URL for ID %s in ImageHandler page. "
        "IMSLP's download page structure may have changed.",
        index_id,
    )
    return None


def _download_via_disclaimer(index_id: str, dest: Path) -> bool:
    """Download a PDF by navigating IMSLP's full disclaimer + timer flow.

    The flow is:
      1. Visit DisclaimerAccept/{id} and ImageHandler/{id} to find
         the actual CDN download URL
      2. Wait 5 seconds (mimicking the JS countdown timer)
      3. Download the PDF from the CDN URL

    Returns True if a valid PDF was saved to dest.
    """
    global _last_request_time

    cdn_url = _extract_cdn_url(index_id)
    if not cdn_url:
        return False

    # Wait for IMSLP's timer
    logger.info(
        "Waiting %.0fs for IMSLP download timer (ID %s)...",
        _DISCLAIMER_WAIT, index_id,
    )
    time.sleep(_DISCLAIMER_WAIT)
    with _rate_lock:
        _last_request_time = time.time()

    try:
        resp = SESSION.get(cdn_url, timeout=120, stream=True)
        resp.raise_for_status()

        first_chunk = b""
        dest.parent.mkdir(parents=True, exist_ok=True)
        with open(dest, "wb") as f:
            for i, chunk in enumerate(resp.iter_content(chunk_size=8192)):
                if i == 0:
                    first_chunk = chunk
                f.write(chunk)

        # Verify we got a PDF
        if not first_chunk.startswith(b"%PDF"):
            content_type = resp.headers.get("Content-Type", "")
            logger.warning(
                "Downloaded file for ID %s does not look like a PDF "
                "(Content-Type: %s, starts with %r). "
                "The download gate logic in fetcher.py may need updating.",
                index_id, content_type, first_chunk[:30],
            )
            dest.unlink(missing_ok=True)
            return False

        logger.info("Downloaded PDF to %s (ID %s)", dest, index_id)
        return True

    except requests.RequestException as exc:
        logger.error("Download failed for ID %s: %s", index_id, exc)
        return False


# ---------------------------------------------------------------------------
# Orchestration
# ---------------------------------------------------------------------------

_score_cache: dict[tuple[str, str], Score | None] = {}


def fetch_score(piece: str, composer: str, output_dir: Path) -> Score | None:
    """End-to-end: search IMSLP, find a PDF, download it, return a Score.

    Picks the first available "Complete Score" PDF from the IMSLP page.
    Returns None on failure.

    The entire operation is wrapped in a top-level try/except because
    IMSLP's page structure changes occasionally.
    """
    cache_key = (composer.lower(), piece.lower())
    if cache_key in _score_cache:
        cached = _score_cache[cache_key]
        if cached is not None:
            logger.info("Using cached score for '%s' by %s", piece, composer)
        return cached

    try:
        result = _fetch_score_inner(piece, composer, output_dir)
    except Exception as exc:
        logger.error(_SCRAPE_OUTDATED_MSG, exc)
        result = None

    _score_cache[cache_key] = result
    return result


def _fetch_score_inner(piece: str, composer: str, output_dir: Path) -> Score | None:
    """Inner implementation of fetch_score, without the safety wrapper."""
    page_title = search_imslp(piece, composer)
    if not page_title:
        return None

    pdf_entries = _scrape_pdf_ids(page_title)
    if not pdf_entries:
        logger.warning("No PDF files found on IMSLP page '%s'", page_title)
        return None

    safe_name = re.sub(r"[^\w\-]", "_", f"{composer}_{piece}")
    pdf_path = output_dir / f"{safe_name}.pdf"

    # Try each PDF entry until one downloads successfully
    for index_id, label in pdf_entries[:5]:
        logger.info("Attempting download: ID %s (%s)", index_id, label)

        if _download_via_disclaimer(index_id, pdf_path):
            try:
                from pypdf import PdfReader
                reader = PdfReader(str(pdf_path))
                total_pages = len(reader.pages)
            except Exception:
                total_pages = 0

            wiki_url = (
                "https://imslp.org/wiki/"
                + page_title.replace(" ", "_")
            )
            return Score(
                title=page_title,
                composer=composer,
                imslp_url=wiki_url,
                pdf_path=str(pdf_path),
                total_pages=total_pages,
            )

    logger.error("Could not download any PDF for '%s' by %s", piece, composer)
    return None
