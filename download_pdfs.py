"""
Crawl the Nebraska DOR "General Fund Receipts" news release archive and
download every linked PDF into pdf/.

The archive is paginated (?page=0, 1, 2, ...) and lists releases newest-first,
mixed in with unrelated documents (gaming reports, tax incentive reports,
IRS publications, etc). We filter on the link TEXT ("General Fund Receipts"),
not the URL, because the site has published the same kind of release under at
least two different URL path conventions over the years (e.g. some 2022-2023
releases live at /sites/default/files/doc/... instead of the usual
/sites/default/files/doc/news-release/gen-fund/YYYY/...).

Files are saved using a normalized name derived from the release title
(e.g. "General Fund Receipts - January 2023" -> 2023-01.pdf) rather than the
source filename, because source filenames are inconsistent (nr0117.pdf,
General_Fund_Receipts_April_2020.pdf, General_Fund_Receipts_News_Release_
April_2023_final_0.pdf, ...) and don't reliably sort or identify the release.

A manifest (pdf/manifest.csv) records the mapping of year_month -> title,
source URL, and local filename, for traceability.
"""

import csv
import re
import sys
import time
from pathlib import Path
from urllib.parse import urljoin

import requests

BASE = "https://revenue.nebraska.gov"
ARCHIVE_PATH = "/about/news-releases/general-fund-receipts-news-releases"
PDF_DIR = Path(__file__).parent / "pdf"
MANIFEST_PATH = PDF_DIR / "manifest.csv"
HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; nebraska-gfr-archiver/1.0)"}

MONTHS = {
    "january": 1, "february": 2, "march": 3, "april": 4, "may": 5, "june": 6,
    "july": 7, "august": 8, "september": 9, "october": 10, "november": 11,
    "december": 12,
}

LINK_RE = re.compile(
    r'<a href="([^"]+\.pdf)"[^>]*>([^<]*)</a>', re.IGNORECASE
)


def fetch_page(page_num: int) -> str:
    url = f"{BASE}{ARCHIVE_PATH}?page={page_num}"
    resp = requests.get(url, headers=HEADERS, timeout=30)
    resp.raise_for_status()
    return resp.text


def find_last_page(html: str) -> int:
    """Read the pager's 'last page' link to know when to stop."""
    m = re.search(r'title="Go to last page"[^>]*rel="last"[^>]*>', html)
    if not m:
        return 0
    href_m = re.search(r'href="\?page=(\d+)"', html[max(0, m.start() - 200):m.start() + 50])
    return int(href_m.group(1)) if href_m else 0


def parse_release_title(title: str):
    """
    Extract (year, month_num) from a release title like:
      "General Fund Receipts - January 2023"
      "General Fund Receipts — December 2023"
    Returns None if the title doesn't match a monthly release.
    """
    title = title.strip()
    if "general fund receipts" not in title.lower():
        return None
    m = re.search(r"([A-Za-z]+)\s+(\d{4})", title)
    if not m:
        return None
    month_name, year = m.group(1).lower(), int(m.group(2))
    if month_name not in MONTHS:
        return None
    return year, MONTHS[month_name]


def collect_releases(max_pages: int = 30):
    """Walk every archive page and return {(year, month): (title, url)}."""
    releases = {}
    html = fetch_page(0)
    last_page = find_last_page(html)
    if last_page == 0:
        last_page = max_pages  # fallback safety net
    print(f"Archive has {last_page + 1} pages")

    for page_num in range(0, last_page + 1):
        if page_num > 0:
            html = fetch_page(page_num)
        for href, text in LINK_RE.findall(html):
            parsed = parse_release_title(text)
            if not parsed:
                continue
            year, month = parsed
            url = urljoin(BASE, href)
            if (year, month) in releases and releases[(year, month)][1] != url:
                print(f"  note: duplicate listing for {year}-{month:02d}, keeping first seen")
                continue
            releases[(year, month)] = (text.strip(), url)
        time.sleep(0.3)  # be polite to the state server

    return releases


def download_releases(releases: dict):
    PDF_DIR.mkdir(exist_ok=True)
    rows = []
    for (year, month), (title, url) in sorted(releases.items()):
        local_name = f"{year}-{month:02d}.pdf"
        local_path = PDF_DIR / local_name
        if local_path.exists():
            print(f"  skip (already have) {local_name}")
        else:
            print(f"  downloading {local_name}  <-  {url}")
            resp = requests.get(url, headers=HEADERS, timeout=30)
            resp.raise_for_status()
            local_path.write_bytes(resp.content)
            time.sleep(0.5)
        rows.append({
            "year": year, "month": month, "local_file": local_name,
            "title": title, "source_url": url,
        })

    with open(MANIFEST_PATH, "w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=["year", "month", "local_file", "title", "source_url"])
        writer.writeheader()
        writer.writerows(rows)
    print(f"\nManifest written to {MANIFEST_PATH} ({len(rows)} releases)")


def main():
    print("Crawling archive listing...")
    releases = collect_releases()
    print(f"Found {len(releases)} monthly General Fund Receipts releases")
    if not releases:
        print("No releases found -- site structure may have changed.", file=sys.stderr)
        sys.exit(1)

    years = sorted({y for y, _ in releases})
    print(f"Coverage: {years[0]} - {years[-1]}")

    download_releases(releases)


if __name__ == "__main__":
    main()
