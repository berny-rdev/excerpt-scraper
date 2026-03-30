# excerpt-pipeline

A CLI tool that automates finding and packaging musical score excerpts from IMSLP, with YouTube performance links and timestamp estimates.

## Setup

```bash
# Install poppler (required by pdf2image)
# macOS:
brew install poppler
# Ubuntu/Debian:
# sudo apt-get install poppler-utils

# Install Python dependencies
pip install -r requirements.txt

# Configure
cp .env.example .env
# Edit .env with your YOUTUBE_API_KEY (optional — falls back to scraping)
```

## Usage

```bash
# Process all excerpts in a CSV
python main.py excerpts.csv

# Dry run (metadata only, no downloads)
python main.py excerpts.csv --dry-run

# Process a single excerpt by piece name
python main.py excerpts.csv --excerpt "Symphony No. 5"

# Custom output directory
python main.py excerpts.csv --output ./my_output
```

### CSV format

```csv
piece,composer,instrument,start_measure,end_measure,movement
Symphony No. 5 in C minor,Beethoven,Horn,59,65,1
```

The `movement` column is optional. When provided, it improves YouTube timestamp estimates for multi-movement works.

## Output structure

```
output/
  Beethoven_Symphony_No._5_in_C_minor/
    excerpt_1/
      image.png     # Cropped score excerpt at 300dpi
      meta.json     # Metadata including YouTube candidates
      *.pdf         # Downloaded score (gitignored)
```

## How it works

1. **IMSLP fetch** — Searches IMSLP via the MediaWiki API opensearch, parses the wiki page for PDF file entries (filtering by the `we_file_download` / `we_file_info` CSS classes), navigates the disclaimer + friendly redirect gate, extracts the CDN download URL from the ImageHandler page, and downloads the PDF
2. **Excerpt crop** — Estimates which pages contain the requested measures (heuristic based on score length), renders at 300dpi via poppler, trims whitespace, stitches into a single PNG
3. **YouTube search** — Finds performances via YouTube Data API v3 (or HTML scraping as a no-key fallback), estimates timestamps using BPM heuristics with optional movement offset

## Notes

- IMSLP requests are rate-limited to one every 2.5 seconds, with a 5-second wait before each download (matching the browser disclaimer timer)
- IMSLP scraping is inherently fragile — if downloads stop working, check `fetcher.py` (the error messages will point you at what changed)
- Timestamp estimates are rough heuristics — they assume constant tempo and don't account for repeats, tempo changes, or fermatas. All estimates are flagged as `"confidence": "low"` in the output
- All errors are non-fatal and logged to `output/errors.log`

## Contributing

Contributions are welcome! Some areas that could use improvement:

- **YouTube timestamp estimation** — The current heuristic (BPM × measure count + movement offset) is very rough. PRs that improve accuracy — e.g. by parsing time signatures from the score, using rehearsal mark data, or cross-referencing multiple recordings — are especially welcome.
- **Score page detection** — The measure-to-page estimation could be improved with OCR or music notation parsing.
- **Instrument-specific part extraction** — Currently downloads the full score; extracting individual instrument parts would reduce file sizes and improve excerpt accuracy.

## License

MIT — see [LICENSE](LICENSE).
