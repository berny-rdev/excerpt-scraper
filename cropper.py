"""PDF excerpt extraction: select pages, render to PNG, crop margins."""

import logging
from pathlib import Path

from pdf2image import convert_from_path
from PIL import Image, ImageOps

from config import DPI

logger = logging.getLogger(__name__)


def estimate_page_range(
    start_measure: int,
    end_measure: int,
    total_pages: int,
    first_music_page: int = 2,
) -> tuple[int, int]:
    """Estimate which PDF pages contain the requested measures.

    Heuristic: assume music starts on `first_music_page` (1-indexed,
    page 1 is usually the title page) and measures are distributed
    roughly evenly across the remaining pages.

    When total_pages is known, we scale measures-per-page based on the
    score length.  When total_pages is 0 (unknown), we fall back to
    returning all pages by using a safe default.

    Returns a (start_page, end_page) tuple, 1-indexed, inclusive,
    with a 1-page buffer on each side.
    """
    if total_pages <= 0:
        # Page count unknown — caller should have logged a warning.
        # Return a wide range; extract_excerpt will still clamp to
        # whatever pages actually exist in the PDF.
        logger.warning(
            "total_pages is 0 (unknown) — cannot estimate page range, "
            "will attempt to render pages around the default heuristic"
        )
        # Use the default heuristic with a generous assumed page count
        total_pages_assumed = max(50, end_measure // 10)
        return estimate_page_range(
            start_measure, end_measure, total_pages_assumed,
            first_music_page=first_music_page,
        )

    music_pages = total_pages - (first_music_page - 1)
    if music_pages <= 0:
        return (1, total_pages)

    # Scale measures-per-page based on score length.
    # Short scores (parts) have more measures per page (~30-40).
    # Long orchestral scores have fewer (~10-20).
    # We estimate total measures from page count and use that to
    # compute a proportional position.
    if music_pages <= 5:
        measures_per_page = 35  # likely a part
    elif music_pages <= 30:
        measures_per_page = 25  # chamber or short orchestral
    else:
        measures_per_page = 15  # full orchestral score

    start_page = first_music_page + max(0, (start_measure - 1) // measures_per_page)
    end_page = first_music_page + max(0, (end_measure - 1) // measures_per_page)

    # Add buffer and clamp
    start_page = max(1, start_page - 1)
    end_page = min(total_pages, end_page + 1)

    logger.info(
        "Estimated pages %d-%d for measures %d-%d "
        "(of %d total pages, ~%d measures/page)",
        start_page, end_page, start_measure, end_measure,
        total_pages, measures_per_page,
    )
    return (start_page, end_page)


def _trim_whitespace(img: Image.Image, padding: int = 40) -> Image.Image:
    """Crop surrounding whitespace from a rendered score page.

    Converts to grayscale, finds the bounding box of non-white content,
    and crops with `padding` pixels of margin on all sides.
    """
    # Convert to RGB first to handle RGBA/palette modes, then to grayscale
    grayscale = img.convert("RGB").convert("L")
    # Invert so that content is white and background is black, then get bbox
    inverted = ImageOps.invert(grayscale)
    bbox = inverted.getbbox()
    if bbox is None:
        return img  # entirely blank page

    left, upper, right, lower = bbox
    left = max(0, left - padding)
    upper = max(0, upper - padding)
    right = min(img.width, right + padding)
    lower = min(img.height, lower + padding)

    return img.crop((left, upper, right, lower))


def render_pages(
    pdf_path: str,
    start_page: int,
    end_page: int,
) -> list[Image.Image]:
    """Render a range of PDF pages to PIL Images at configured DPI.

    Pages are 1-indexed. Returns a list of rendered images.
    """
    images = convert_from_path(
        pdf_path,
        dpi=DPI,
        first_page=start_page,
        last_page=end_page,
        fmt="png",
    )
    logger.info("Rendered %d page(s) from %s", len(images), pdf_path)
    return images


# Maximum combined image height in pixels before we downscale.
# At 300dpi an A4 page is ~3508px tall, so 10 pages ≈ 35000px.
# We cap at 20000px (~6 pages) to avoid OOM on low-RAM machines.
_MAX_STITCH_HEIGHT = 20_000


def stitch_and_crop(images: list[Image.Image]) -> Image.Image:
    """Combine multiple page images vertically and trim whitespace.

    Each page is individually trimmed, then they are stacked vertically
    with a small gap, producing a single clean excerpt image on a white
    background.

    If the combined height exceeds _MAX_STITCH_HEIGHT, the result is
    downscaled proportionally to fit.
    """
    if not images:
        raise ValueError("No images to stitch")

    gap = 30  # pixels between pages
    trimmed = [_trim_whitespace(img) for img in images]

    total_width = max(img.width for img in trimmed)
    total_height = sum(img.height for img in trimmed) + gap * (len(trimmed) - 1)

    result = Image.new("RGB", (total_width, total_height), "white")
    y_offset = 0
    for img in trimmed:
        # Center horizontally
        x_offset = (total_width - img.width) // 2
        result.paste(img, (x_offset, y_offset))
        y_offset += img.height + gap

    # Downscale if the stitched image is excessively tall
    if result.height > _MAX_STITCH_HEIGHT:
        scale = _MAX_STITCH_HEIGHT / result.height
        new_w = max(1, int(result.width * scale))
        new_h = max(1, int(result.height * scale))
        logger.warning(
            "Stitched image is %dpx tall — downscaling to %dx%d",
            result.height, new_w, new_h,
        )
        result = result.resize((new_w, new_h), Image.LANCZOS)

    return result


def extract_excerpt(
    pdf_path: str,
    start_measure: int,
    end_measure: int,
    total_pages: int,
    output_path: Path,
) -> bool:
    """Full pipeline: estimate pages, render, crop, save.

    Returns True on success, False on failure.
    """
    try:
        start_page, end_page = estimate_page_range(
            start_measure, end_measure, total_pages
        )
        pages = render_pages(pdf_path, start_page, end_page)
        if not pages:
            logger.error("No pages rendered from %s", pdf_path)
            return False

        final = stitch_and_crop(pages)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        final.save(str(output_path), "PNG")
        logger.info("Saved excerpt image to %s", output_path)
        return True
    except Exception as exc:
        logger.error("Excerpt extraction failed for %s: %s", pdf_path, exc)
        return False
