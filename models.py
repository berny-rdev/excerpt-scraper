"""Dataclasses for the excerpt pipeline."""

from dataclasses import dataclass, field
from typing import Optional


@dataclass
class Excerpt:
    """A single excerpt request from the input CSV."""
    piece: str
    composer: str
    instrument: str
    start_measure: int
    end_measure: int
    movement: Optional[int] = None  # 1-indexed movement number, if known


@dataclass
class Score:
    """A downloaded IMSLP score."""
    title: str
    composer: str
    imslp_url: str
    pdf_path: str
    total_pages: int


@dataclass
class YouTubeCandidate:
    """A YouTube video candidate for a given excerpt."""
    url: str
    title: str
    estimated_timestamp_seconds: Optional[int] = None
    confidence: str = "low"

    def to_dict(self) -> dict:
        return {
            "url": self.url,
            "title": self.title,
            "estimated_timestamp_seconds": self.estimated_timestamp_seconds,
            "confidence": self.confidence,
        }


@dataclass
class Result:
    """The final output for one processed excerpt."""
    piece: str
    composer: str
    instrument: str
    measures: list[int] = field(default_factory=list)
    image: Optional[str] = None
    youtube_candidates: list[YouTubeCandidate] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "piece": self.piece,
            "composer": self.composer,
            "instrument": self.instrument,
            "measures": self.measures,
            "image": self.image,
            "youtube_candidates": [c.to_dict() for c in self.youtube_candidates],
        }
