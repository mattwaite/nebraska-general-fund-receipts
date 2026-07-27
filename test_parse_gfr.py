"""
Tests for parse_gfr.py
Run: pytest test_parse_gfr.py -v

This project doesn't fit the usual single-PDF-roster test shape: it parses
~100+ PDFs across three format eras into one long-format CSV. Tests are
organized as (1) unit tests for the tricky parsing primitives -- especially
the digit-spacing repair logic, which has a real failure mode of merging
two separate legitimate numbers -- and (2) integration tests against the
actual CSV the parser produces from everything in pdf/.
"""

import csv
import re
from pathlib import Path

import pytest

from parse_gfr import (
    CONSISTENCY_TOLERANCE,
    check_consistency,
    detect_scale,
    extract_monthly_rows,
    parse_number,
    tokenize_row,
)

PDF_DIR = Path(__file__).parent / "pdf"
CSV_PATH = Path(__file__).parent / "data" / "nebraska_general_fund_receipts.csv"
SKIPPED_PATH = Path(__file__).parent / "data" / "skipped_pdfs.csv"

EXPECTED_COLUMNS = [
    "release_year", "release_month", "fiscal_year", "data_year", "data_month",
    "data_month_name", "actual_net_receipts", "projected_net_receipts",
    "difference", "percent_difference", "cumulative_actual_net_receipts",
    "cumulative_projected_net_receipts", "cumulative_difference",
    "cumulative_percent_difference", "units_scale_factor", "source_pdf",
]


@pytest.fixture(scope="module")
def rows():
    assert CSV_PATH.exists(), "Run `python parse_gfr.py` before testing"
    with open(CSV_PATH, newline="") as f:
        return list(csv.DictReader(f))


# ---------------------------------------------------------------------------
# Unit tests: tokenize_row / parse_number
# ---------------------------------------------------------------------------

class TestTokenizeRow:
    """These strings are taken directly from real PDFs encountered during
    development (see CLAUDE.md). Each one previously broke a naive
    approach; they stay here as regression tests."""

    def test_clean_8column_row_no_repair_needed(self):
        rest = "410,484,016 408,951,000 1,533,016 0.4 645,069,230 662,717,000 -17,647,770 -2.7"
        tokens, layout = tokenize_row(rest)
        assert layout == "diff"
        assert tokens == [
            "410,484,016", "408,951,000", "1,533,016", "0.4",
            "645,069,230", "662,717,000", "-17,647,770", "-2.7",
        ]

    def test_does_not_merge_two_separate_complete_numbers(self):
        """The original bug: a blanket space-collapsing regex merged the
        tail of one column ('...,016') into the head of the next
        ('408,951,000'), destroying two good numbers. Confirms the fix."""
        rest = "410,484,016 408,951,000 1,533,016 0.4 645,069,230 662,717,000 -17,647,770 -2.7"
        tokens, _ = tokenize_row(rest)
        values = [parse_number(t) for t in tokens]
        assert values[0] == 410484016
        assert values[1] == 408951000

    def test_repairs_stray_space_after_dollar_sign(self):
        rest = "$ 306,436 $ 306,436 $0 0.0% $ 3 06,436 $ 306,436 $0 0.0%"
        tokens, layout = tokenize_row(rest)
        assert layout == "diff"
        assert [parse_number(t) for t in tokens] == [
            306436, 306436, 0, 0.0, 306436, 306436, 0, 0.0,
        ]

    def test_repairs_stray_space_mid_digit_group(self):
        rest = "$ 526,557 $ 526,558 -$1 0.0% $ 8 32,993 $ 832,994 -$1 0.0%"
        tokens, layout = tokenize_row(rest)
        assert layout == "diff"
        values = [parse_number(t) for t in tokens]
        assert values[4] == 832993

    def test_does_not_mangle_legitimate_short_field(self):
        """'$0 0.0%' must survive untouched -- '0' followed by '0.0%' has
        no comma-group continuation, so no merge should be attempted."""
        rest = "$0 0.0% $0 0.0% $0 0.0% $0 0.0%"
        tokens, layout = tokenize_row(rest)
        assert layout == "diff"
        assert [parse_number(t) for t in tokens] == [0, 0.0, 0, 0.0, 0, 0.0, 0, 0.0]

    def test_4column_layout_detected(self):
        rest = "$320,430,026 $320,435,000 $320,430,026 $320,435,000"
        tokens, layout = tokenize_row(rest)
        assert layout == "nodiff"
        assert len(tokens) == 4

    def test_2column_forecast_placeholder_detected(self):
        rest = "$ 498,011 $ 3,892,559"
        tokens, layout = tokenize_row(rest)
        assert layout == "forecast_only"

    def test_repairs_stray_space_before_comma(self):
        """Regression test: a real bug shipped where a split landing right
        before the comma (rather than mid-digit-group) fell through every
        merge rule, returned None, and silently truncated the table for
        the release this came from (2023-10, September row) -- the
        release wasn't even flagged as skipped until a row-count check
        was added. See TestCSVOutput for that check."""
        rest = "$ 673,137,658 $ 673,137,658 $ 1 ,633,602,268 $ 1,633,602,268"
        tokens, layout = tokenize_row(rest)
        assert layout == "nodiff"
        assert [parse_number(t) for t in tokens] == [
            673137658, 673137658, 1633602268, 1633602268,
        ]

    def test_unparseable_row_returns_none(self):
        rest = "Tax Refunds: Tax refunds for July were $59 million, which is 13.1% below forecast."
        tokens, layout = tokenize_row(rest)
        assert tokens is None
        assert layout is None


class TestParseNumber:
    @pytest.mark.parametrize("tok,expected", [
        ("$306,436", 306436),
        ("-$82,308", -82308),
        ("$0", 0),
        ("0.0%", 0.0),
        ("-14.4%", -14.4),
        ("(3,547,906)", -3547906),
        ("-2.7", -2.7),
    ])
    def test_values(self, tok, expected):
        assert parse_number(tok) == expected


# ---------------------------------------------------------------------------
# Unit tests: consistency check (the guard against digit-drop errors)
# ---------------------------------------------------------------------------

class TestCheckConsistency:
    def test_clean_table_has_no_problems(self):
        table = [
            ("July", 100, 100, 100, 100),
            ("August", 200, 190, 300, 290),
        ]
        assert check_consistency(table) == []

    def test_detects_dropped_digit(self):
        """Reproduces the confirmed real-world error: July's cumulative
        projected printed as 75,531,943 instead of 275,531,943."""
        table = [("July", 267909749, 275531943, 267909749, 75531943)]
        problems = check_consistency(table)
        assert any("cumulative_projected" in p for p in problems)

    def test_tolerates_small_rounding_noise(self):
        """The state's own footnote: 'totals may not add up due to
        rounding'. Observed noise in the archive runs up to ~$8,000 on
        multi-billion-dollar cumulative totals."""
        table = [("July", 4_000_000_000, 4_000_000_000, 4_000_000_000, 4_000_000_000 - (CONSISTENCY_TOLERANCE - 1))]
        assert check_consistency(table) == []


# ---------------------------------------------------------------------------
# Integration tests against the real archive in pdf/
# ---------------------------------------------------------------------------

class TestKnownPdf:
    """Spot-check a specific, stable release against values read directly
    from the PDF during development."""

    PDF = PDF_DIR / "2025-06.pdf"

    def test_pdf_present(self):
        assert self.PDF.exists(), "Expected pdf/2025-06.pdf -- run download_pdfs.py"

    def test_july_row_matches_known_values(self):
        import pdfplumber
        with pdfplumber.open(self.PDF) as pdf:
            text = "\n".join(p.extract_text() for p in pdf.pages[:2] if p.extract_text())
        table = extract_monthly_rows(text)
        assert table[0][0] == "July"
        scale = detect_scale(table)
        assert scale == 1000.0
        _, actual, projected, cum_actual, cum_projected = table[0]
        assert actual * scale == 306_436_000
        assert projected * scale == 306_436_000

    def test_full_table_is_12_months(self):
        import pdfplumber
        with pdfplumber.open(self.PDF) as pdf:
            text = "\n".join(p.extract_text() for p in pdf.pages[:2] if p.extract_text())
        table = extract_monthly_rows(text)
        assert len(table) == 12
        assert [m for m, *_ in table][0] == "July"
        assert [m for m, *_ in table][-1] == "June"


class TestRowCountValidation:
    """A mid-year release must produce exactly as many rows as its position
    in the fiscal year. This is the check that caught a real truncation bug
    (2023-10 was silently written with 2 rows instead of 4 before the
    tokenizer fix above) -- a bare range check on the final CSV can't see a
    single release short a row or two."""

    def test_2023_10_has_all_4_months(self):
        import pdfplumber
        from parse_gfr import process_pdf
        pdf_path = PDF_DIR / "2023-10.pdf"
        assert pdf_path.exists()
        rows, reason = process_pdf(pdf_path, 2023, 10)
        assert reason is None, f"2023-10.pdf was skipped: {reason}"
        assert len(rows) == 4
        assert [r["data_month_name"] for r in rows] == ["July", "August", "September", "October"]

    def test_every_parsed_row_count_matches_fiscal_position(self, rows):
        from collections import Counter
        from parse_gfr import FISCAL_POSITION
        counts = Counter((r["source_pdf"], int(r["release_month"])) for r in rows)
        for (source_pdf, release_month), n in counts.items():
            assert n == FISCAL_POSITION[release_month], (
                f"{source_pdf}: got {n} rows, expected {FISCAL_POSITION[release_month]}"
            )


# ---------------------------------------------------------------------------
# CSV output tests
# ---------------------------------------------------------------------------

class TestCSVOutput:
    def test_csv_exists_and_nonempty(self):
        assert CSV_PATH.exists()
        assert CSV_PATH.stat().st_size > 0

    def test_expected_columns(self, rows):
        assert list(rows[0].keys()) == EXPECTED_COLUMNS

    def test_row_count_in_expected_range(self, rows):
        # 111 source PDFs successfully parsed as of last full run, averaging
        # ~6-7 fiscal months each (fewer early in a fiscal year, up to 12
        # near June) -- generous band to tolerate future archive growth.
        assert 500 <= len(rows) <= 2000

    def test_units_scale_factor_is_only_1_or_1000(self, rows):
        scales = {row["units_scale_factor"] for row in rows}
        assert scales <= {"1.0", "1000.0"}

    def test_no_exact_duplicate_rows(self, rows):
        seen = set()
        for row in rows:
            key = (row["source_pdf"], row["data_year"], row["data_month"])
            assert key not in seen, f"Duplicate row for {key}"
            seen.add(key)

    def test_dollar_fields_are_numeric(self, rows):
        numeric_fields = [
            "actual_net_receipts", "projected_net_receipts", "difference",
            "percent_difference", "cumulative_actual_net_receipts",
            "cumulative_projected_net_receipts", "cumulative_difference",
            "cumulative_percent_difference",
        ]
        for field in numeric_fields:
            bad = [row[field] for row in rows[:50] if not re.match(r"^-?\d+(\.\d+)?$", row[field])]
            assert not bad, f"Non-numeric values in {field}: {bad[:5]}"

    def test_actual_receipts_in_sane_dollar_range(self, rows):
        """Nebraska's monthly General Fund net receipts have historically
        run roughly $150M-$1.3B. A units-scaling bug would put these off
        by 1000x in one direction or the other."""
        for row in rows:
            val = float(row["actual_net_receipts"])
            assert 50_000_000 <= val <= 2_000_000_000, (
                f"{row['source_pdf']} {row['data_month_name']} {row['data_year']}: "
                f"actual_net_receipts={val} looks unscaled or corrupted"
            )

    def test_cumulative_never_exceeds_15_billion(self, rows):
        for row in rows:
            val = float(row["cumulative_actual_net_receipts"])
            assert val <= 15_000_000_000, (
                f"{row['source_pdf']}: cumulative_actual_net_receipts={val} implausibly large"
            )

    def test_fiscal_year_format(self, rows):
        pattern = re.compile(r"^\d{4}-\d{4}$")
        bad = [row["fiscal_year"] for row in rows if not pattern.match(row["fiscal_year"])]
        assert not bad, f"Malformed fiscal_year values: {bad[:5]}"

    def test_data_month_in_valid_range(self, rows):
        bad = [row["data_month"] for row in rows if not (1 <= int(row["data_month"]) <= 12)]
        assert not bad

    def test_revision_tracking_example(self, rows):
        """July 2024's projected figure is known (from manual inspection)
        to have been revised between the Sept 2024 and Oct 2024 releases,
        while the actual figure stayed fixed -- confirms revisions really
        do show up as distinct rows rather than being silently overwritten."""
        july_2024 = [r for r in rows if r["data_year"] == "2024" and r["data_month"] == "7"]
        assert len(july_2024) >= 2, "Expected July 2024 to appear in multiple releases"
        projected_values = {r["projected_net_receipts"] for r in july_2024}
        assert len(projected_values) >= 2, "Expected at least one revision to July 2024's projected figure"
        actual_values = {r["actual_net_receipts"] for r in july_2024}
        assert len(actual_values) == 1, "July 2024's actual figure should not have been revised"


# ---------------------------------------------------------------------------
# Skip log sanity
# ---------------------------------------------------------------------------

class TestSkippedLog:
    def test_skipped_log_exists(self):
        assert SKIPPED_PATH.exists()

    def test_skip_count_is_small(self, rows):
        with open(SKIPPED_PATH, newline="") as f:
            skipped = list(csv.DictReader(f))
        # Expect roughly one skip per fiscal year (the July-only release)
        # plus a couple of confirmed source data errors -- not a large
        # fraction of the archive.
        assert len(skipped) <= 15, f"Unexpectedly high skip count: {len(skipped)}"
