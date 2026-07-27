# Nebraska General Fund Receipts

Every month, the Nebraska Department of Revenue publishes a "General Fund
Receipts" news release PDF comparing actual tax receipts to what was
forecast. The state does not publish this as structured data anywhere --
each release is a standalone PDF, and there is no historical archive of the
figures in a form you could chart. This repo downloads every release it can
find and extracts the actual-vs-projected table into one long-format CSV.

**Source:** https://revenue.nebraska.gov/about/news-releases/general-fund-receipts-news-releases
**Update frequency:** Monthly (a new release typically appears around the 15th, reporting the prior month)

## Usage

```bash
pip install -r requirements.txt
python download_pdfs.py   # crawls the archive, saves new PDFs to pdf/
python parse_gfr.py       # (re)parses every PDF in pdf/, writes data/nebraska_general_fund_receipts.csv
```

`parse_gfr.py` re-parses the entire `pdf/` folder and rewrites the CSV from
scratch every run, so it's always reproducible directly from the source
PDFs -- there's no incremental/append state to get out of sync.

## Output: `data/nebraska_general_fund_receipts.csv`

One row per (release, fiscal-month) pair. Each release re-prints a running
fiscal-year-to-date table (July through the report month), so a given
calendar month shows up in *every* release from when it's first reported
through the end of that fiscal year -- which is what lets you track
revisions to a month's figures over time (the state does sometimes revise
its own forecast, and occasionally its reported actuals, without saying so
in the narrative text).

| Field | Description |
|---|---|
| `release_year`, `release_month` | Which PDF this row came from (the release date's subject month, e.g. the "June 2025" release) |
| `fiscal_year` | e.g. `2024-2025` (Nebraska's fiscal year runs July-June) |
| `data_year`, `data_month`, `data_month_name` | The calendar month this row's figures describe |
| `actual_net_receipts` | Actual net General Fund receipts for `data_month`, in dollars |
| `projected_net_receipts` | Forecast net receipts for `data_month`, in dollars |
| `difference` | `actual - projected` (computed by this script, not read from the PDF -- see Methodology) |
| `percent_difference` | `difference / projected * 100` |
| `cumulative_actual_net_receipts` | Actual net receipts, fiscal-year-to-date through `data_month` |
| `cumulative_projected_net_receipts` | Forecast net receipts, fiscal-year-to-date through `data_month` |
| `cumulative_difference`, `cumulative_percent_difference` | Same as above, computed on the cumulative columns |
| `units_scale_factor` | `1` or `1000` -- whether this PDF printed the table in full dollars or thousands (see Methodology). Already applied to all dollar columns above; kept for transparency. |
| `source_pdf` | Which file in `pdf/` this row was extracted from |

All dollar figures are full dollars (not thousands), regardless of how the
source PDF printed them.

## Methodology and known quirks

This was not a simple "grab the first table on page 2" extraction, because
the source PDFs are not that consistent. Worth knowing before you build on
this data:

- **Units are not consistent across the archive.** Recent PDFs (Feb 2024
  onward) print the table in thousands of dollars; PDFs from Aug 2016
  through Jan 2024 print full dollars, despite some of them carrying a
  footnote claiming otherwise. This script detects scale per PDF from
  magnitude (a printed value under $50M is assumed to be thousands) rather
  than trusting the footnote text, and records which applied in
  `units_scale_factor`.
- **The table's position on the page drifts.** It's a fiscal-year-to-date
  table that grows by one row a month, so depending on how much narrative
  text precedes it, it can start on page 1, spill from page 1 into page 2,
  or start cleanly at the top of page 2. This script finds it by row
  pattern (month name + numeric columns) across the concatenated text of
  pages 1-2, not by page position.
- **The table has appeared in at least two column layouts.** Most releases
  print 8 columns (Actual, Projected, Difference, % Difference, and the
  same four cumulative). Several releases in 2023-2026 print only 4
  (Actual, Projected, Cumulative Actual, Cumulative Projected), typically
  when the forecast board had just revised the estimate mid-cycle. Since
  Difference and % Difference are always exactly derivable from
  Actual - Projected, this script **never uses the source's printed
  difference columns** -- it always computes them itself, from whichever
  layout is present. This also means a real transcription error found in
  one PDF (a dropped digit in a printed cumulative-projected figure) has no
  way to corrupt the output, since that column isn't trusted in the first
  place.
- **Months after the report month appear as forecast-only placeholders**
  (2 bare numbers: Projected and Cumulative Projected, no Actual yet, since
  they haven't happened). These are recognized and dropped, not treated as
  data.
- **Validation:** a release reporting on fiscal month N must produce
  exactly N rows (July=1 ... June=12) -- fewer means the row scanner
  stopped early, which is treated as truncation, not a shorter table.
  Separately, `cumulative_actual[month]` must equal the running sum of
  `actual` through that month (and the same for projected), within a small
  tolerance for the state's own rounding noise (the PDFs say "totals may
  not add up due to rounding"). Any PDF that fails either check is skipped
  rather than risk publishing a silently wrong or partial table -- see
  `data/skipped_pdfs.csv`.

## Coverage and gaps

- Archive goes back to August 2016 (July 2016 data). 118 releases were
  found and downloaded; 110 were parsed into 753 rows.
- **Pre-2021 July releases are skipped (2016-07, 2017-07, 2018-07,
  2019-07, 2020-07).** A single month has nothing to accumulate, so those
  releases only show a by-tax-type breakdown instead of the month-row
  table this script targets. No data is actually lost: each July figure
  reappears (and is captured) in that year's August release, which always
  includes a July row. From 2021 onward, July releases do carry the table
  (one real row for July, plus eleven forecast-only placeholder rows for
  the rest of the fiscal year) and parse normally.
- **Two releases -- `2017-08.pdf` and `2017-09.pdf` (August and September
  2017 data) -- are skipped**: pdfplumber extracts a cumulative-projected
  figure from these two PDFs about $200,000,000 short of what it should be
  (caught by the consistency check above). The same underlying July figure
  extracts correctly from every later release (October 2017 onward), so
  this looks like an extraction artifact specific to these two files
  rather than the state having published a wrong number -- and either way,
  FY2017-18's July/August/September actuals are still in the dataset via
  the October 2017 release; only these two releases' own snapshots are
  missing from the revision history.
- **One release, `2023-03.pdf` (March 2023 data), is skipped**: one number
  in its January row is fragmented across 5+ tokens by pdfplumber (e.g.
  `'3', ',', '6', '7', '5,904,000'` for what should read as
  `3,675,904,000`) -- a one-off, more severe case of the stray-space issue
  described above. Repairing arbitrary N-way fragmentation generically
  risks wrongly merging separate, legitimate numbers elsewhere in the
  archive, so this single file is skipped rather than special-cased.
  March 2023's own figures still appear in the dataset via the April, May,
  and June 2023 releases.
- **September and November 2022** releases were not found in the archive
  listing at all -- they appear to be genuinely missing from the state's
  site, not a scraping gap. September 2022's figures are still captured
  via the October 2022 release, and November 2022's via the December 2022
  release.
- See `data/skipped_pdfs.csv` for the full list with reasons, and
  `pdf/manifest.csv` for every release the crawler found (title, source
  URL, local filename).

## Testing

```bash
pytest test_parse_gfr.py -v
```

## Repo layout

- `download_pdfs.py` -- crawls the paginated archive listing (by link text,
  since the site has used at least two different URL path conventions for
  the same kind of release over the years) and downloads every PDF into
  `pdf/`, named `YYYY-MM.pdf` by the calendar month it reports on.
- `parse_gfr.py` -- parses every PDF in `pdf/` and writes
  `data/nebraska_general_fund_receipts.csv`.
- `pdf/manifest.csv` -- crawler output: every release found, its title,
  source URL, and local filename.
- `data/skipped_pdfs.csv` -- every PDF the parser couldn't extract, with a
  reason.

## License

The code in this repo (the download/parse scripts and tests) is MIT
licensed -- see `LICENSE`. The data itself is a matter of public record,
published by a state government agency; facts and figures aren't subject
to copyright, so the CSV and the archived source PDFs carry no additional
restriction beyond that.
