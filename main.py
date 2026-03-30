#!/usr/bin/env python3
"""CLI entrypoint for the excerpt pipeline."""

import csv
import json
import logging
import sys
from pathlib import Path

import click

from config import OUTPUT_DIR
from cropper import extract_excerpt
from fetcher import fetch_score
from models import Excerpt, Result
from youtube import find_youtube_candidates

# ---------------------------------------------------------------------------
# Logging setup
# ---------------------------------------------------------------------------

_logging_configured = False


def setup_logging(output_dir: Path) -> None:
    global _logging_configured
    if _logging_configured:
        return
    _logging_configured = True

    root = logging.getLogger()
    root.setLevel(logging.INFO)

    # Console handler
    console = logging.StreamHandler(sys.stderr)
    console.setLevel(logging.INFO)
    console.setFormatter(logging.Formatter("%(levelname)s: %(message)s"))
    root.addHandler(console)

    # File handler for errors — write next to the output, not CWD
    error_log_path = output_dir / "errors.log"
    file_handler = logging.FileHandler(str(error_log_path), mode="a")
    file_handler.setLevel(logging.WARNING)
    file_handler.setFormatter(
        logging.Formatter("%(asctime)s %(levelname)s [%(name)s] %(message)s")
    )
    root.addHandler(file_handler)


logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# CSV parsing
# ---------------------------------------------------------------------------

def load_excerpts(csv_path: str) -> list[Excerpt]:
    excerpts: list[Excerpt] = []
    with open(csv_path, newline="", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        for row in reader:
            try:
                movement_raw = row.get("movement", "").strip()
                excerpts.append(Excerpt(
                    piece=row["piece"].strip(),
                    composer=row["composer"].strip(),
                    instrument=row["instrument"].strip(),
                    start_measure=int(row["start_measure"]),
                    end_measure=int(row["end_measure"]),
                    movement=int(movement_raw) if movement_raw else None,
                ))
            except (KeyError, ValueError) as exc:
                logger.error("Skipping malformed CSV row %s: %s", row, exc)
    return excerpts


# ---------------------------------------------------------------------------
# Core processing
# ---------------------------------------------------------------------------

def process_excerpt(
    excerpt: Excerpt,
    index: int,
    output_dir: Path,
    dry_run: bool = False,
) -> Result:
    """Process a single excerpt: fetch score, crop image, find YouTube."""
    safe_piece = excerpt.piece.replace(" ", "_").replace("/", "_")
    safe_composer = excerpt.composer.replace(" ", "_").replace("/", "_")
    base_dir = output_dir / f"{safe_composer}_{safe_piece}" / f"excerpt_{index}"
    base_dir.mkdir(parents=True, exist_ok=True)

    result = Result(
        piece=excerpt.piece,
        composer=excerpt.composer,
        instrument=excerpt.instrument,
        measures=[excerpt.start_measure, excerpt.end_measure],
    )

    # --- Step 1: Fetch score from IMSLP ---
    if dry_run:
        logger.info("[DRY RUN] Would fetch score for '%s' by %s",
                     excerpt.piece, excerpt.composer)
    else:
        score = fetch_score(excerpt.piece, excerpt.composer, base_dir)
        if score:
            # --- Step 2: Extract excerpt image ---
            image_path = base_dir / "image.png"
            success = extract_excerpt(
                pdf_path=score.pdf_path,
                start_measure=excerpt.start_measure,
                end_measure=excerpt.end_measure,
                total_pages=score.total_pages,
                output_path=image_path,
            )
            if success:
                result.image = "image.png"
            else:
                logger.error("Failed to extract excerpt image for '%s'",
                             excerpt.piece)
        else:
            logger.error("Score not found on IMSLP for '%s' by %s",
                         excerpt.piece, excerpt.composer)

    # --- Step 3: YouTube search + timestamp estimation ---
    if dry_run:
        logger.info("[DRY RUN] Would search YouTube for '%s' by %s",
                     excerpt.piece, excerpt.composer)
    else:
        try:
            candidates = find_youtube_candidates(
                piece=excerpt.piece,
                composer=excerpt.composer,
                start_measure=excerpt.start_measure,
                movement=excerpt.movement,
            )
            result.youtube_candidates = candidates
        except Exception as exc:
            logger.error("YouTube search failed for '%s': %s", excerpt.piece, exc)

    # --- Write meta.json ---
    meta_path = base_dir / "meta.json"
    with open(meta_path, "w", encoding="utf-8") as f:
        json.dump(result.to_dict(), f, indent=2, ensure_ascii=False)
    logger.info("Wrote %s", meta_path)

    return result


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

@click.command()
@click.argument("csv_file", type=click.Path(exists=True))
@click.option("--dry-run", is_flag=True, help="Fetch metadata only, skip downloads.")
@click.option("--excerpt", "excerpt_filter", type=str, default=None,
              help="Process only the row matching this piece name.")
@click.option("--output", "output_dir", type=click.Path(), default=None,
              help="Output directory (overrides OUTPUT_DIR from .env).")
def main(csv_file: str, dry_run: bool, excerpt_filter: str | None,
         output_dir: str | None) -> None:
    """Process musical score excerpts from a CSV file.

    CSV columns: piece, composer, instrument, start_measure, end_measure
    """
    out = Path(output_dir) if output_dir else OUTPUT_DIR
    out.mkdir(parents=True, exist_ok=True)

    setup_logging(out)

    excerpts = load_excerpts(csv_file)
    if not excerpts:
        click.echo("No valid excerpts found in CSV.", err=True)
        sys.exit(1)

    if excerpt_filter:
        excerpts = [e for e in excerpts if excerpt_filter.lower() in e.piece.lower()]
        if not excerpts:
            click.echo(f"No excerpts matching '{excerpt_filter}'.", err=True)
            sys.exit(1)

    click.echo(f"Processing {len(excerpts)} excerpt(s)...")

    # Track per-piece excerpt index so multiple excerpts from the same
    # piece get distinct folders (excerpt_1, excerpt_2, ...) scoped to
    # that piece rather than using a global counter.
    piece_counters: dict[str, int] = {}

    for i, exc in enumerate(excerpts, start=1):
        piece_key = f"{exc.composer}_{exc.piece}".lower()
        piece_counters[piece_key] = piece_counters.get(piece_key, 0) + 1
        excerpt_index = piece_counters[piece_key]

        click.echo(f"\n[{i}/{len(excerpts)}] {exc.composer} — {exc.piece} "
                    f"(mm. {exc.start_measure}–{exc.end_measure}, {exc.instrument})")
        try:
            process_excerpt(exc, excerpt_index, out, dry_run=dry_run)
        except Exception as e:
            logger.error("Unhandled error processing '%s': %s", exc.piece, e)
            continue

    click.echo("\nDone.")


if __name__ == "__main__":
    main()
