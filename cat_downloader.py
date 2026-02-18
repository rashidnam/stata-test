#!/usr/bin/env python3
"""
CAT Judgements Downloader
Downloads judgement PDFs from the Competition Appeal Tribunal website.
https://www.catribunal.org.uk/judgments
"""

import argparse
import os
import re
import sys
import time
from pathlib import Path
from urllib.parse import urljoin, urlparse

import requests
from bs4 import BeautifulSoup
from tqdm import tqdm

BASE_URL = "https://www.catribunal.org.uk"
JUDGMENTS_URL = f"{BASE_URL}/judgments"

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/120.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-GB,en;q=0.9",
}


def make_session() -> requests.Session:
    session = requests.Session()
    session.headers.update(HEADERS)
    return session


def fetch_page(session: requests.Session, url: str, retries: int = 3) -> BeautifulSoup | None:
    """Fetch a URL and return a BeautifulSoup object, with retry logic."""
    for attempt in range(retries):
        try:
            resp = session.get(url, timeout=30)
            resp.raise_for_status()
            return BeautifulSoup(resp.text, "lxml")
        except requests.exceptions.HTTPError as e:
            print(f"  HTTP error fetching {url}: {e}", file=sys.stderr)
            return None
        except requests.exceptions.RequestException as e:
            wait = 2 ** attempt
            print(f"  Error fetching {url}: {e}. Retrying in {wait}s...", file=sys.stderr)
            time.sleep(wait)
    print(f"  Failed to fetch {url} after {retries} attempts.", file=sys.stderr)
    return None


def get_total_pages(soup: BeautifulSoup) -> int:
    """Determine the number of pages in the paginated judgments listing."""
    # Drupal pager: look for the last page link
    pager = soup.find("nav", {"aria-label": re.compile(r"pagination", re.I)})
    if not pager:
        pager = soup.find("ul", class_=re.compile(r"pager"))
    if pager:
        page_links = pager.find_all("a", href=True)
        page_nums = []
        for link in page_links:
            href = link["href"]
            m = re.search(r"[?&]page=(\d+)", href)
            if m:
                page_nums.append(int(m.group(1)))
        if page_nums:
            return max(page_nums) + 1  # pages are 0-indexed
    return 1


def extract_judgment_links(soup: BeautifulSoup) -> list[dict]:
    """
    Extract judgment entries from a listing page.
    Returns a list of dicts with 'title', 'url', and optionally 'date'.
    """
    entries = []

    # The CAT site lists judgments as article/view rows or list items.
    # Try several common Drupal patterns.

    # Pattern 1: <h3> or <h2> inside a views-row with a link
    rows = soup.find_all(class_=re.compile(r"views-row|views-result"))
    if not rows:
        # Pattern 2: article tags
        rows = soup.find_all("article")
    if not rows:
        # Pattern 3: list items with links (fallback)
        rows = soup.find_all("li", class_=re.compile(r"judgment|case|item"))

    for row in rows:
        link_tag = row.find("a", href=True)
        if not link_tag:
            continue
        href = link_tag["href"]
        if not href.startswith("/judgments/") and not href.startswith(JUDGMENTS_URL):
            continue
        url = urljoin(BASE_URL, href)
        title = link_tag.get_text(strip=True)

        # Try to extract a date
        date = None
        date_el = row.find(class_=re.compile(r"date|published|field-date"))
        if date_el:
            date = date_el.get_text(strip=True)

        entries.append({"title": title, "url": url, "date": date})

    # If no rows found via container divs, look for any /judgments/ links on page
    if not entries:
        for link_tag in soup.find_all("a", href=re.compile(r"/judgments/\S+")):
            href = link_tag["href"]
            url = urljoin(BASE_URL, href)
            title = link_tag.get_text(strip=True)
            if title and url not in [e["url"] for e in entries]:
                entries.append({"title": title, "url": url, "date": None})

    return entries


def extract_pdf_links(soup: BeautifulSoup, page_url: str) -> list[dict]:
    """
    Extract PDF download links from an individual judgment page.
    Returns a list of dicts with 'url' and 'filename'.
    """
    pdfs = []
    seen = set()

    for link in soup.find_all("a", href=True):
        href = link["href"]
        # CAT PDFs are under /sites/cat/files/
        if not re.search(r"\.pdf", href, re.I):
            continue
        url = urljoin(BASE_URL, href) if href.startswith("/") else href
        if url in seen:
            continue
        seen.add(url)

        # Derive a clean filename from the URL
        raw_name = urlparse(url).path.rstrip("/").split("/")[-1]
        # URL-decode the filename
        from urllib.parse import unquote
        filename = unquote(raw_name)
        # Sanitise: replace characters not allowed in filenames
        filename = re.sub(r'[\\/:*?"<>|]', "_", filename)

        pdfs.append({"url": url, "filename": filename})

    return pdfs


def sanitise_dirname(name: str) -> str:
    """Make a string safe for use as a directory name."""
    name = re.sub(r'[\\/:*?"<>|]', "_", name)
    name = re.sub(r"\s+", " ", name).strip()
    return name[:120]  # limit length


def download_pdf(
    session: requests.Session,
    pdf_url: str,
    dest_path: Path,
    overwrite: bool = False,
) -> bool:
    """Download a PDF file to dest_path. Returns True on success."""
    if dest_path.exists() and not overwrite:
        print(f"  Skipping (already exists): {dest_path.name}")
        return True

    try:
        with session.get(pdf_url, stream=True, timeout=60) as resp:
            resp.raise_for_status()
            total = int(resp.headers.get("Content-Length", 0))
            with open(dest_path, "wb") as f:
                with tqdm(
                    total=total,
                    unit="B",
                    unit_scale=True,
                    desc=dest_path.name[:50],
                    leave=False,
                ) as bar:
                    for chunk in resp.iter_content(chunk_size=8192):
                        f.write(chunk)
                        bar.update(len(chunk))
        return True
    except requests.exceptions.RequestException as e:
        print(f"  Error downloading {pdf_url}: {e}", file=sys.stderr)
        if dest_path.exists():
            dest_path.unlink()
        return False


def matches_filter(entry: dict, year: str | None, keyword: str | None) -> bool:
    """Check whether a judgment entry passes the user's filters."""
    text = f"{entry['title']} {entry.get('date', '') or ''} {entry['url']}"
    if year and year not in text:
        return False
    if keyword and keyword.lower() not in text.lower():
        return False
    return True


def run(
    output_dir: Path,
    max_pages: int | None,
    year: str | None,
    keyword: str | None,
    overwrite: bool,
    delay: float,
    flat: bool,
    dry_run: bool,
) -> None:
    output_dir.mkdir(parents=True, exist_ok=True)
    session = make_session()

    print(f"Fetching judgments listing from {JUDGMENTS_URL} ...")
    first_page = fetch_page(session, JUDGMENTS_URL)
    if first_page is None:
        print("Failed to load the judgments listing page.", file=sys.stderr)
        sys.exit(1)

    total_pages = get_total_pages(first_page)
    if max_pages is not None:
        total_pages = min(total_pages, max_pages)
    print(f"Found {total_pages} page(s) to process.")

    all_entries: list[dict] = []

    for page_num in range(total_pages):
        if page_num == 0:
            soup = first_page
        else:
            url = f"{JUDGMENTS_URL}?page={page_num}"
            print(f"\nFetching listing page {page_num + 1}/{total_pages} ...")
            soup = fetch_page(session, url)
            if soup is None:
                print(f"  Skipping page {page_num + 1} due to fetch error.", file=sys.stderr)
                continue
            time.sleep(delay)

        entries = extract_judgment_links(soup)
        filtered = [e for e in entries if matches_filter(e, year, keyword)]
        all_entries.extend(filtered)
        print(f"  Page {page_num + 1}: {len(entries)} judgments found, {len(filtered)} match filters.")

    print(f"\nTotal judgments to process: {len(all_entries)}")

    downloaded = 0
    skipped = 0
    errors = 0

    for idx, entry in enumerate(all_entries, 1):
        title = entry["title"] or f"judgment_{idx}"
        print(f"\n[{idx}/{len(all_entries)}] {title}")

        # Fetch the individual judgment page to find PDFs
        judgment_soup = fetch_page(session, entry["url"])
        if judgment_soup is None:
            print(f"  Could not fetch judgment page: {entry['url']}", file=sys.stderr)
            errors += 1
            time.sleep(delay)
            continue

        pdfs = extract_pdf_links(judgment_soup, entry["url"])
        if not pdfs:
            print("  No PDF links found on this page.")
            skipped += 1
            time.sleep(delay)
            continue

        # Determine save directory
        if flat:
            save_dir = output_dir
        else:
            save_dir = output_dir / sanitise_dirname(title)
            save_dir.mkdir(parents=True, exist_ok=True)

        for pdf in pdfs:
            dest = save_dir / pdf["filename"]
            print(f"  PDF: {pdf['filename']}")
            if dry_run:
                print(f"    [dry-run] Would download: {pdf['url']}")
                downloaded += 1
            else:
                success = download_pdf(session, pdf["url"], dest, overwrite=overwrite)
                if success:
                    downloaded += 1
                else:
                    errors += 1

        time.sleep(delay)

    print(f"\n{'=' * 60}")
    print(f"Done. Downloaded: {downloaded}  Skipped: {skipped}  Errors: {errors}")
    print(f"Output directory: {output_dir.resolve()}")


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Download judgement PDFs from the Competition Appeal Tribunal (CAT) website.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  # Download all judgments to ./judgments/
  python cat_downloader.py

  # Filter by year
  python cat_downloader.py --year 2024

  # Filter by keyword (case name or neutral citation)
  python cat_downloader.py --keyword "Apple"

  # Only fetch the first 3 listing pages (useful for testing)
  python cat_downloader.py --max-pages 3

  # Save all PDFs flat (no sub-folders per judgment)
  python cat_downloader.py --flat

  # Preview what would be downloaded without saving files
  python cat_downloader.py --dry-run
        """,
    )
    parser.add_argument(
        "-o", "--output",
        default="judgments",
        metavar="DIR",
        help="Directory to save PDFs (default: ./judgments)",
    )
    parser.add_argument(
        "--max-pages",
        type=int,
        default=None,
        metavar="N",
        help="Maximum number of listing pages to scrape (default: all)",
    )
    parser.add_argument(
        "--year",
        default=None,
        metavar="YYYY",
        help="Only download judgments containing this year (e.g. 2024)",
    )
    parser.add_argument(
        "--keyword",
        default=None,
        metavar="TEXT",
        help="Only download judgments whose title/URL contains this keyword",
    )
    parser.add_argument(
        "--overwrite",
        action="store_true",
        help="Re-download PDFs that already exist locally",
    )
    parser.add_argument(
        "--delay",
        type=float,
        default=1.0,
        metavar="SECONDS",
        help="Delay between requests in seconds (default: 1.0)",
    )
    parser.add_argument(
        "--flat",
        action="store_true",
        help="Save all PDFs directly in the output directory (no per-judgment sub-folders)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="List what would be downloaded without saving any files",
    )

    args = parser.parse_args()

    run(
        output_dir=Path(args.output),
        max_pages=args.max_pages,
        year=args.year,
        keyword=args.keyword,
        overwrite=args.overwrite,
        delay=args.delay,
        flat=args.flat,
        dry_run=args.dry_run,
    )


if __name__ == "__main__":
    main()
