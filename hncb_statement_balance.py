"""Extract TWD deposit balance from Hua Nan Bank consolidated statement PDFs (EBMA*.pdf)."""

from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
import re

from pdf_processor import PDFProcessor

_EBMA_FILENAME = re.compile(r"ebma(\d{8})\d*\.pdf$", re.IGNORECASE)
_TWD_DEPOSIT_LINE = re.compile(r"1\.\s*[台臺]幣存款\s+([0-9,]+(?:\.\d+)?|-)")
_AS_OF_DATE = re.compile(r"餘額基準日\s*[：:]\s*(\d{3,4})年(\d{1,2})月(\d{1,2})日")


def is_hncb_consolidated_statement(filename: str) -> bool:
    return bool(_EBMA_FILENAME.search(filename))


def parse_hncb_consolidated_balance(text: str) -> tuple[Decimal, str | None] | None:
    """Return (twd_deposit_balance, as_of_iso_date) from an HNCB EBMA statement text."""
    match = _TWD_DEPOSIT_LINE.search(text)
    if not match:
        return None
    raw_amount = match.group(1)
    amount = Decimal("0.00") if raw_amount == "-" else Decimal(raw_amount.replace(",", "")).quantize(Decimal("0.01"))
    as_of = None
    date_match = _AS_OF_DATE.search(text)
    if date_match:
        year, month, day = map(int, date_match.groups())
        if year < 1911:
            year += 1911
        try:
            as_of = date(year, month, day).isoformat()
        except ValueError:
            as_of = None
    return amount, as_of


def read_latest_hncb_statement_balance(
    download_dir: Path,
    *,
    password: str | None = None,
    processor: PDFProcessor | None = None,
) -> dict | None:
    """Read TWD deposit balance from the latest EBMA*.pdf in download_dir."""
    candidates = [
        path for path in Path(download_dir).glob("*.pdf")
        if is_hncb_consolidated_statement(path.name)
    ]
    if not candidates:
        return None

    def sort_key(path: Path):
        m = _EBMA_FILENAME.search(path.name)
        date_stamp = m.group(1) if m else ""
        return (date_stamp, path.stat().st_mtime, path.name)

    latest_pdf = max(candidates, key=sort_key)
    proc = processor or PDFProcessor()
    text = proc.extract_text(latest_pdf, use_pdfplumber=False, password=password)
    parsed = parse_hncb_consolidated_balance(text)
    if parsed is None:
        text = proc.extract_text(latest_pdf, use_pdfplumber=True, password=password)
        parsed = parse_hncb_consolidated_balance(text)
    if parsed is None:
        return None

    amount, as_of = parsed
    queried_at = datetime.now().astimezone().isoformat(timespec="seconds")
    result = {
        "bank": "hncb",
        "bank_name": "華南銀行",
        "status": "success",
        "balance": str(amount),
        "currency": "TWD",
        "scope": "twd_deposit_total",
        "source": "consolidated_statement_pdf",
        "source_filename": latest_pdf.name,
        "queried_at": queried_at,
        "duration_seconds": 0.0,
    }
    if as_of:
        result["statement_as_of"] = as_of
    return result
