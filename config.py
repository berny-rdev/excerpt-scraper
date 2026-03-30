"""Configuration loaded from .env file and defaults."""

import os
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()

YOUTUBE_API_KEY: str | None = os.getenv("YOUTUBE_API_KEY")
OUTPUT_DIR: Path = Path(os.getenv("OUTPUT_DIR", "output"))
DEFAULT_BPM: int = int(os.getenv("DEFAULT_BPM", "100"))
IMSLP_API_URL: str = "https://imslp.org/api.php"
IMSLP_REQUEST_DELAY: float = 2.5  # seconds between IMSLP requests
DPI: int = 300
