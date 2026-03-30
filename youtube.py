"""YouTube search and timestamp estimation for musical excerpts."""

import logging
from typing import Optional

import requests

from config import DEFAULT_BPM, YOUTUBE_API_KEY
from models import YouTubeCandidate

logger = logging.getLogger(__name__)

_SESSION = requests.Session()
_SESSION.headers.update({
    "User-Agent": "excerpt-pipeline/1.0 (educational tool)",
})


def _search_youtube_api(query: str, max_results: int = 3) -> list[dict]:
    """Search YouTube using the Data API v3. Requires YOUTUBE_API_KEY."""
    if not YOUTUBE_API_KEY:
        return []

    url = "https://www.googleapis.com/youtube/v3/search"
    params = {
        "part": "snippet",
        "q": query,
        "type": "video",
        "maxResults": max_results,
        "key": YOUTUBE_API_KEY,
    }

    try:
        resp = _SESSION.get(url, params=params, timeout=10)
        resp.raise_for_status()
        data = resp.json()
    except (requests.RequestException, ValueError) as exc:
        logger.error("YouTube API search failed: %s", exc)
        return []

    results = []
    for item in data.get("items", []):
        vid_id = item.get("id", {}).get("videoId")
        title = item.get("snippet", {}).get("title", "")
        if vid_id:
            results.append({
                "url": f"https://youtube.com/watch?v={vid_id}",
                "title": title,
            })
    return results


def _search_youtube_fallback(query: str, max_results: int = 3) -> list[dict]:
    """Fallback YouTube search by scraping YouTube search results page.

    Used when no YOUTUBE_API_KEY is set. Parses the initial JSON data
    embedded in YouTube's search results HTML.
    """
    import json as _json
    import re as _re
    from urllib.parse import quote_plus

    search_url = f"https://www.youtube.com/results?search_query={quote_plus(query)}"
    try:
        resp = _SESSION.get(search_url, timeout=15)
        resp.raise_for_status()
    except requests.RequestException as exc:
        logger.error("YouTube fallback search request failed: %s", exc)
        return []

    # YouTube embeds initial data as JSON in a script tag
    # Look for: var ytInitialData = {...};
    match = _re.search(r"var\s+ytInitialData\s*=\s*(\{.+?\});\s*</script>", resp.text)
    if not match:
        logger.warning(
            "Could not parse YouTube search results page. "
            "YouTube may have changed its page structure."
        )
        return []

    try:
        yt_data = _json.loads(match.group(1))
    except _json.JSONDecodeError as exc:
        logger.error("Failed to parse YouTube initial data JSON: %s", exc)
        return []

    # Navigate the nested structure to find video renderers
    results: list[dict] = []
    try:
        contents = (
            yt_data["contents"]["twoColumnSearchResultsRenderer"]
            ["primaryContents"]["sectionListRenderer"]["contents"]
        )
        for section in contents:
            items = (
                section.get("itemSectionRenderer", {})
                .get("contents", [])
            )
            for item in items:
                renderer = item.get("videoRenderer")
                if not renderer:
                    continue
                vid_id = renderer.get("videoId")
                title_runs = renderer.get("title", {}).get("runs", [])
                title = title_runs[0]["text"] if title_runs else ""
                if vid_id:
                    results.append({
                        "url": f"https://youtube.com/watch?v={vid_id}",
                        "title": title,
                    })
                if len(results) >= max_results:
                    return results
    except (KeyError, IndexError, TypeError) as exc:
        logger.warning("Failed to extract videos from YouTube data: %s", exc)

    return results


def search_youtube(
    piece: str, composer: str, max_results: int = 3
) -> list[dict]:
    """Search YouTube for performances. Tries API first, then fallback."""
    query = f"{composer} {piece} full performance"

    results = _search_youtube_api(query, max_results)
    if not results:
        results = _search_youtube_fallback(query, max_results)

    logger.info("Found %d YouTube result(s) for '%s'", len(results), query)
    return results


# Rough average duration per movement in seconds for multi-movement works.
# Used when movement > 1 to offset the timestamp into the video.
# These are very rough — a typical classical symphony movement is 8-12 min.
_AVG_MOVEMENT_DURATION_S = 540  # 9 minutes


def estimate_timestamp(
    start_measure: int,
    bpm: Optional[int] = None,
    beats_per_measure: int = 4,
    movement: Optional[int] = None,
) -> tuple[int, str]:
    """Estimate the timestamp in seconds for a given measure number.

    Uses a simple heuristic: seconds = (start_measure - 1) * beats_per_measure * 60 / bpm

    If a movement number > 1 is provided, we add a rough offset for
    prior movements (using _AVG_MOVEMENT_DURATION_S per movement).
    This is very approximate — multi-movement works vary widely.

    Returns (estimated_seconds, confidence) where confidence is "low"
    for all heuristic estimates.
    """
    effective_bpm = bpm or DEFAULT_BPM
    seconds_per_beat = 60.0 / effective_bpm
    seconds_per_measure = seconds_per_beat * beats_per_measure

    # Estimate: (measure - 1) measures of music, plus ~15s intro buffer
    # for live performance recordings (applause, tuning, silence)
    intro_offset = 15
    estimated = int((start_measure - 1) * seconds_per_measure) + intro_offset

    # Add offset for prior movements if applicable
    if movement is not None and movement > 1:
        prior_movements = movement - 1
        estimated += prior_movements * _AVG_MOVEMENT_DURATION_S
        logger.info(
            "Added ~%ds offset for %d prior movement(s)",
            prior_movements * _AVG_MOVEMENT_DURATION_S,
            prior_movements,
        )

    return (estimated, "low")


def find_youtube_candidates(
    piece: str,
    composer: str,
    start_measure: int,
    bpm: Optional[int] = None,
    beats_per_measure: int = 4,
    movement: Optional[int] = None,
) -> list[YouTubeCandidate]:
    """Search YouTube and attach timestamp estimates to each result."""
    raw_results = search_youtube(piece, composer)
    if not raw_results:
        return []

    timestamp, confidence = estimate_timestamp(
        start_measure, bpm, beats_per_measure, movement=movement,
    )

    candidates = []
    for r in raw_results:
        candidates.append(YouTubeCandidate(
            url=r["url"],
            title=r["title"],
            estimated_timestamp_seconds=timestamp,
            confidence=confidence,
        ))

    return candidates
