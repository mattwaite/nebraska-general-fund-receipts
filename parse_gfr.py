"""
Parse the monthly "Comparison of Actual and Projected General Fund Receipts"
table out of every Nebraska DOR General Fund Receipts PDF in pdf/, and write
one long-format CSV to data/.

WHY THIS IS NOT A SIMPLE "GRAB THE FIRST TABLE ON PAGE 2" SCRIPT:

1. Table position drifts. The table is a fiscal-year-to-date table (one row
   per month, July through the report month) that grows by one row each
   month. Early in the fiscal year it's short enough to fit at the bottom of
   page 1; by mid-year it starts on page 1 and spills onto page 2; late in
   the fiscal year it starts cleanly at the top of page 2. So this script
   finds the table by its row pattern (month name + numeric fields) across
   the concatenated text of pages 1-2, not by page/table index.

2. Units are NOT consistently "thousands of dollars" despite the PDF's own
   footnote claiming so on recent releases. Comparing releases directly:
   recent PDFs print "$ 306,436" for ~$306 million (thousands), but PDFs from
   roughly 2018-2023 print "$279,849,780" for the same kind of figure
   (already full dollars). Scale is detected per PDF from magnitude, not
   assumed from the footnote text (which is also glued to page-break digits
   in some PDFs, e.g. "Fiscal Year 2024-20251").

3. The table has appeared in at least two column layouts:
     - 8 columns: Actual, Projected, Difference, %Difference,
       Cumulative Actual, Cumulative Projected, Cumulative Difference,
       Cumulative %Difference (most releases)
     - 4 columns: Actual, Projected, Cumulative Actual, Cumulative
       Projected only -- seen in several 2023-2026 releases, typically
       when the forecast board revised the estimate mid-cycle and the
       release skipped printing a "vs. forecast" delta.
   Since Difference and %Difference are always exactly derivable from
   Actual - Projected, this script never trusts the source's printed
   difference columns (in the 8-column case they're discarded) -- it
   always computes them itself. This also sidesteps a real extraction
   error found in one 8-column PDF where a digit was dropped from a
   printed cumulative-projected figure (e.g. "$ 75,531,943" for what
   should have been "$275,531,943") -- an error a naive parse would have
   silently written into the dataset.

4. Before roughly 2021, a fiscal year's first release (July data alone)
   doesn't carry this table at all -- a single month has nothing to
   accumulate, so the release only shows a by-tax-type breakdown instead.
   Those releases are downloaded but skipped by this parser (July's own
   figures still end up in the dataset via the following August release's
   table, which always includes a July row). From 2021 on, July releases
   do carry the table, as one real row plus eleven forecast-only
   placeholders for the rest of the fiscal year (see point 5's "2-token"
   layout). A handful of other PDFs are skipped for genuinely
   missing/malformed tables; see data/skipped_pdfs.csv for the specific
   reason per file.

5. pdfplumber's text extraction inserts a stray space in the middle of some
   digit groups (e.g. "$ 8 32,993" for $832,993, sometimes landing right
   before the comma instead: "$ 1 ,633,602,268") inconsistently across
   rows and PDFs. Fixing this with a blanket regex on the raw line is
   unsafe -- it can also merge two adjacent, complete, legitimate numbers
   whenever the first happens to end in a bare 1-3 digit group. Instead,
   tokens are split naively first, and only repaired (by merging a lone
   '$'/'-$'/'-' or a bare digit fragment into the following token) when
   that doesn't already yield a valid row. Months after the report month
   appear as 2-token forecast-only placeholder rows (Projected and
   Cumulative Projected only, no Actual yet); these are recognized and
   used as the signal that real data has ended, not treated as data.

VALIDATION: for every row, cumulative_actual[i] must equal
cumulative_actual[i-1] + actual[i] (and the same for projected), within a
small tolerance. This catches digit-drop/extraction errors that a bare
range check would miss. Any PDF that fails this check is skipped rather
than risk publishing a silently wrong number.

Output: data/nebraska_general_fund_receipts.csv, one row per
(release, fiscal-month) pair. Because each release re-prints the full
fiscal-year-to-date table, the same calendar month appears in multiple
releases (once as the newest month, then again in every subsequent release
through the end of that fiscal year) -- letting you track revisions to a
given month's figures over time.
"""

import csv
import re
from pathlib import Path

import pdfplumber

PDF_DIR = Path(__file__).parent / "pdf"
DATA_DIR = Path(__file__).parent / "data"
OUTPUT_CSV = DATA_DIR / "nebraska_general_fund_receipts.csv"
SKIPPED_CSV = DATA_DIR / "skipped_pdfs.csv"
WARNINGS_CSV = DATA_DIR / "warnings.csv"

FISCAL_MONTH_ORDER = [
    "July", "August", "September", "October", "November", "December",
    "January", "February", "March", "April", "May", "June",
]
MONTH_NUM = {
    "January": 1, "February": 2, "March": 3, "April": 4, "May": 5, "June": 6,
    "July": 7, "August": 8, "September": 9, "October": 10, "November": 11,
    "December": 12,
}

ROW_RE = re.compile(
    r"^(?P<month>" + "|".join(FISCAL_MONTH_ORDER) + r")\d{0,2}\s+(?P<rest>.+)$"
)
FISCAL_YEAR_RE = re.compile(r"Fiscal Year (\d{4})-\d{2,5}")

NUMERIC_TOKEN_RE = re.compile(r"^\(?-?\$?-?[\d,]+(?:\.\d+)?%?\)?$")
FRAGMENT_RE = re.compile(r"^[\$\-]*\d{1,3}$")       # bare 1-3 digit core, no comma yet
# A token that continues a split comma-grouped number, either because the
# split landed right before a full "ddd,ddd" group (e.g. "8" | "32,993") or
# right before the comma itself (e.g. "1" | ",633,602,268").
CONTINUATION_RE = re.compile(r"^\d{1,3},\d{3}")
CONTINUATION_COMMA_RE = re.compile(r"^,\d{3}")

FISCAL_POSITION = {7: 1, 8: 2, 9: 3, 10: 4, 11: 5, 12: 6, 1: 7, 2: 8, 3: 9, 4: 10, 5: 11, 6: 12}

SCALE_THRESHOLD = 50_000_000  # below this, the raw printed number is in thousands

# Tolerance for the cumulative-consistency check. The PDFs themselves note
# "totals may not add up due to rounding" -- observed rounding noise across
# the archive runs up to ~$8,000 on cumulative totals in the billions. A
# dropped/garbled digit (the one confirmed case found during development)
# produces an error of ~$200,000,000 -- five orders of magnitude larger --
# so a generous-looking but still tiny (relative to receipts) tolerance
# safely separates real rounding from real extraction errors.
CONSISTENCY_TOLERANCE = 25_000  # in the PDF's native (pre-scaling) units


def tokenize_row(rest: str):
    """Split a table row's text into 8, 4, or 2 numeric tokens. 8/4 are the
    two observed layouts for real data rows (see module docstring point 3).
    2 means this is a forecast-only placeholder for a future month within
    the same fiscal year (no actual figure yet -- just Projected and
    Cumulative Projected), which signals the natural end of real data.
    Returns (tokens, layout) or (None, None) if the row can't be parsed
    cleanly at all."""
    naive = rest.split()
    for n, layout in ((8, "diff"), (4, "nodiff"), (2, "forecast_only")):
        if len(naive) == n and all(NUMERIC_TOKEN_RE.match(t) for t in naive):
            return naive, layout

    # Repair pass: merge a lone '$'/'-$'/'-' with the following token, then
    # merge a bare comma-less 1-3 digit fragment into an immediately
    # following token that continues its comma group -- whether the split
    # landed before a full "ddd,ddd" group (e.g. "8" | "32,993") or right
    # before the comma itself (e.g. "$1" | ",633,602,268"). See
    # tokenize_row's callers for why this is safe against merging two
    # separate, complete numbers.
    tokens = []
    i = 0
    while i < len(naive):
        if naive[i] in ("$", "-$", "-") and i + 1 < len(naive):
            tokens.append(naive[i] + naive[i + 1])
            i += 2
        else:
            tokens.append(naive[i])
            i += 1

    merged = []
    i = 0
    while i < len(tokens):
        if i + 1 < len(tokens) and FRAGMENT_RE.match(tokens[i]) and (
            CONTINUATION_RE.match(tokens[i + 1]) or CONTINUATION_COMMA_RE.match(tokens[i + 1])
        ):
            merged.append(tokens[i] + tokens[i + 1])
            i += 2
        else:
            merged.append(tokens[i])
            i += 1
    tokens = merged

    for n, layout in ((8, "diff"), (4, "nodiff"), (2, "forecast_only")):
        if len(tokens) == n and all(NUMERIC_TOKEN_RE.match(t) for t in tokens):
            return tokens, layout
    return None, None


def parse_number(tok: str) -> float:
    tok = tok.strip()
    neg = tok.startswith("(") and tok.endswith(")")
    tok = tok.strip("()").replace("$", "").replace(",", "").replace("%", "")
    if tok.startswith("-"):
        neg = True
        tok = tok[1:]
    if tok in ("", "-"):
        return 0.0
    val = float(tok)
    return -val if neg else val


def extract_monthly_rows(text: str):
    """Scan every line of the (page 1 + page 2) text for month-comparison
    rows, in strict fiscal-year order starting at July. Returns a list of
    (month_name, actual, projected, cum_actual, cum_projected) tuples, using
    whichever column layout (8- or 4-token) the table's real data rows use.

    A line that names the next expected month but doesn't tokenize into a
    recognized layout is NOT treated as fatal: month names appear in prose
    ("July Tax Refunds: ...") and table headers too, so we just keep
    scanning for a later line that's the real data row. Hitting a 2-token
    "forecast_only" row (a future month with no actual yet -- just
    Projected/Cumulative Projected placeholders) means we've reached the
    end of real data for this release and stop cleanly, keeping whatever
    was already collected. Returns [] if no real data row is ever found
    (e.g. a fiscal year's first release, which has only one month and so
    doesn't carry this table at all).
    """
    rows = []
    layout = None
    expected_idx = 0
    for raw_line in text.splitlines():
        if expected_idx == len(FISCAL_MONTH_ORDER):
            break
        m = ROW_RE.match(raw_line.strip())
        if not m or m.group("month") != FISCAL_MONTH_ORDER[expected_idx]:
            continue  # not the next expected month -- prose, header, or an unrelated table
        tokens, row_layout = tokenize_row(m.group("rest").strip())
        if tokens is None or row_layout == "forecast_only" or (layout and row_layout != layout):
            if row_layout == "forecast_only":
                break  # real data for this release ends here
            continue  # doesn't match a data-row shape (or the table's established layout) -- keep looking
        layout = row_layout
        values = [parse_number(t) for t in tokens]
        if layout == "diff":
            actual, projected, _, _, cum_actual, cum_projected, _, _ = values
        else:
            actual, projected, cum_actual, cum_projected = values
        rows.append((m.group("month"), actual, projected, cum_actual, cum_projected))
        expected_idx += 1
    return rows


def detect_scale(rows) -> float:
    """Return 1000.0 if the table is printed in thousands, else 1.0."""
    max_val = max(abs(v) for row in rows for v in row[1:])
    return 1000.0 if max_val < SCALE_THRESHOLD else 1.0


def fiscal_year_start(text: str, fallback_year: int, fallback_month: int) -> int:
    m = FISCAL_YEAR_RE.search(text)
    if m:
        return int(m.group(1))
    return fallback_year if fallback_month >= 7 else fallback_year - 1


def check_consistency(rows):
    """Verify cumulative_actual/projected accumulate correctly month over
    month. Returns a list of problem descriptions (empty if all good)."""
    problems = []
    running_actual = 0.0
    running_projected = 0.0
    for month, actual, projected, cum_actual, cum_projected in rows:
        running_actual += actual
        running_projected += projected
        if abs(cum_actual - running_actual) > CONSISTENCY_TOLERANCE:
            problems.append(
                f"{month}: cumulative_actual {cum_actual:.0f} != running total {running_actual:.0f}"
            )
        if abs(cum_projected - running_projected) > CONSISTENCY_TOLERANCE:
            problems.append(
                f"{month}: cumulative_projected {cum_projected:.0f} != running total {running_projected:.0f}"
            )
    return problems


def process_pdf(path: Path, release_year: int, release_month: int):
    with pdfplumber.open(path) as pdf:
        pages_text = []
        for page in pdf.pages[:2]:
            t = page.extract_text()
            if t:
                pages_text.append(t)
        text = "\n".join(pages_text)

    rows = extract_monthly_rows(text)
    if not rows:
        return None, "no monthly comparison table found in first two pages (pre-2021 July release, or unexpected layout)"

    # A release reporting on fiscal month N must show exactly N rows
    # (July=1 ... June=12). Fewer than that means the row scanner stopped
    # early -- e.g. a tokenization gap it silently treated as "table ended"
    # -- and a partial table is worse than no table, so this is a hard skip.
    expected_row_count = FISCAL_POSITION[release_month]
    if len(rows) != expected_row_count:
        return None, f"table truncated: got {len(rows)} rows, expected {expected_row_count} for a {FISCAL_MONTH_ORDER[expected_row_count - 1]} release"

    problems = check_consistency(rows)
    if problems:
        return None, "cumulative consistency check failed -- " + "; ".join(problems)

    scale = detect_scale(rows)
    fy_start = fiscal_year_start(text, release_year, release_month)

    out_rows = []
    for month, actual, projected, cum_actual, cum_projected in rows:
        actual *= scale
        projected *= scale
        cum_actual *= scale
        cum_projected *= scale
        difference = actual - projected
        cum_difference = cum_actual - cum_projected
        data_year = fy_start if MONTH_NUM[month] >= 7 else fy_start + 1

        percent_difference = (difference / projected * 100) if projected else 0.0
        cum_percent_difference = (cum_difference / cum_projected * 100) if cum_projected else 0.0

        out_rows.append({
            "release_year": release_year,
            "release_month": release_month,
            "fiscal_year": f"{fy_start}-{fy_start + 1}",
            "data_year": data_year,
            "data_month": MONTH_NUM[month],
            "data_month_name": month,
            # Rounded to the nearest whole dollar: the source data itself
            # is only precise to the nearest $1,000 in the "thousands" era,
            # so cent-level precision would be false. Rounding also avoids
            # writing floating-point noise (e.g. "2.5577060364253913e-06"
            # from 0.0/projected*100) into a CSV meant to be read by hand.
            "actual_net_receipts": round(actual),
            "projected_net_receipts": round(projected),
            "difference": round(difference),
            "percent_difference": round(percent_difference, 4),
            "cumulative_actual_net_receipts": round(cum_actual),
            "cumulative_projected_net_receipts": round(cum_projected),
            "cumulative_difference": round(cum_difference),
            "cumulative_percent_difference": round(cum_percent_difference, 4),
            "units_scale_factor": scale,
            "source_pdf": path.name,
        })

    return out_rows, None


def main():
    DATA_DIR.mkdir(exist_ok=True)
    pdf_paths = sorted(PDF_DIR.glob("*.pdf"))

    all_rows = []
    skipped = []

    for path in pdf_paths:
        m = re.match(r"(\d{4})-(\d{2})\.pdf$", path.name)
        if not m:
            continue  # e.g. manifest.csv living alongside the PDFs
        release_year, release_month = int(m.group(1)), int(m.group(2))

        try:
            rows, reason = process_pdf(path, release_year, release_month)
        except Exception as e:
            skipped.append({"file": path.name, "reason": f"parse error: {e}"})
            continue

        if rows is None:
            skipped.append({"file": path.name, "reason": reason})
            continue

        all_rows.extend(rows)

    all_rows.sort(key=lambda r: (r["release_year"], r["release_month"], r["data_year"], r["data_month"]))

    fieldnames = [
        "release_year", "release_month", "fiscal_year", "data_year", "data_month",
        "data_month_name", "actual_net_receipts", "projected_net_receipts",
        "difference", "percent_difference", "cumulative_actual_net_receipts",
        "cumulative_projected_net_receipts", "cumulative_difference",
        "cumulative_percent_difference", "units_scale_factor", "source_pdf",
    ]
    with open(OUTPUT_CSV, "w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(all_rows)

    with open(SKIPPED_CSV, "w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=["file", "reason"])
        writer.writeheader()
        writer.writerows(skipped)

    total_pdfs = len([p for p in pdf_paths if re.match(r"\d{4}-\d{2}\.pdf$", p.name)])
    print(f"Parsed {total_pdfs - len(skipped)} of {total_pdfs} PDFs")
    print(f"Wrote {len(all_rows)} rows to {OUTPUT_CSV}")
    print(f"Skipped {len(skipped)} PDFs -- see {SKIPPED_CSV}")


if __name__ == "__main__":
    main()
