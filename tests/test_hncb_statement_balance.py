from decimal import Decimal
import json
from types import SimpleNamespace

from hncb_statement_balance import (
    is_hncb_consolidated_statement,
    parse_hncb_consolidated_balance,
    read_latest_hncb_statement_balance,
)
from main import supplement_hncb_statement_balance


def test_is_hncb_consolidated_statement():
    assert is_hncb_consolidated_statement("EBMA202612064666428.pdf") is True
    assert is_hncb_consolidated_statement("323480_Sun_06_Dec_2026_1200_EBMA202612064666428.pdf") is True
    assert is_hncb_consolidated_statement("CREDITA2026112500800756586.pdf") is False


def test_parse_hncb_consolidated_balance_extracts_twd_and_as_of_date():
    text = (
        "[往來帳戶餘額彙整表](餘額基準日：115年11月30日)\n"
        "2026 年 11 月 綜合對帳單\n"
        "一、存款 本月餘額(折合新台幣)\n"
        "　1. 台幣存款 203.00\n"
        "　2. 外幣存款 -\n"
    )
    assert parse_hncb_consolidated_balance(text) == (Decimal("203.00"), "2026-11-30")


def test_parse_hncb_consolidated_balance_handles_dash_zero():
    text = "一、存款 本月餘額(折合新台幣)\n1. 台幣存款 -\n"
    assert parse_hncb_consolidated_balance(text) == (Decimal("0.00"), None)


def test_read_latest_hncb_statement_balance_picks_newest_ebma_file(tmp_path):
    older = tmp_path / "2778_EBMA202611064666001.pdf"
    newer = tmp_path / "323480_EBMA202612064666428.pdf"
    older.write_bytes(b"%PDF-1.4")
    newer.write_bytes(b"%PDF-1.4")
    seen = []

    def fake_extract(path, use_pdfplumber=False, password=None):
        seen.append(path.name)
        return "[往來帳戶餘額彙整表](餘額基準日：115年11月30日)\n1. 台幣存款 203.00\n"

    result = read_latest_hncb_statement_balance(
        tmp_path,
        processor=SimpleNamespace(extract_text=fake_extract),
    )
    assert seen == ["323480_EBMA202612064666428.pdf"]
    assert result["bank"] == "hncb"
    assert result["bank_name"] == "華南銀行"
    assert result["status"] == "success"
    assert result["balance"] == "203.00"
    assert result["currency"] == "TWD"
    assert result["statement_as_of"] == "2026-11-30"


def test_supplement_hncb_statement_balance_updates_latest_json(tmp_path, monkeypatch):
    output_dir = tmp_path / "output"
    download_dir = tmp_path / "downloads"
    output_dir.mkdir()
    download_dir.mkdir()
    (output_dir / "latest.json").write_text(json.dumps({"balances": []}), encoding="utf-8")
    monkeypatch.setattr(
        "main.read_latest_hncb_statement_balance",
        lambda dl, password=None: {
            "bank": "hncb",
            "bank_name": "華南銀行",
            "status": "success",
            "balance": "203.00",
            "currency": "TWD",
            "scope": "twd_deposit_total",
            "statement_as_of": "2026-11-30",
        },
    )
    supplement_hncb_statement_balance(output_dir, download_dir)
    updated = json.loads((output_dir / "latest.json").read_text(encoding="utf-8"))
    assert len(updated["balances"]) == 1
    assert updated["balances"][0]["bank"] == "hncb"
    assert updated["balances"][0]["balance"] == "203.00"
