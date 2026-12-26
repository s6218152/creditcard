from decimal import Decimal

import ctbc_balance
import sinopac_balance
from bank_balances import run_queries


def test_queries_both_banks_and_reports_time(monkeypatch, capsys):
    calls = []
    monkeypatch.setattr(ctbc_balance, "query_balance", lambda selector: calls.append(selector) or Decimal("100.50"))
    monkeypatch.setattr(sinopac_balance, "query_balance", lambda selector: calls.append(selector) or Decimal("200"))
    assert run_queries({"balance_query": {
        "ctbc": {"enabled": True, "balance_selector": "#ctbc"},
        "sinopac": {"enabled": True, "balance_selector": "#sinopac"},
    }})
    assert calls == ["#ctbc", "#sinopac"]
    output = capsys.readouterr().out
    assert "中國信託臺幣存款餘額：NT$ 100.50" in output
    assert "永豐銀行帳戶餘額：200.00" in output
    assert "查詢時間：" in output


def test_failed_bank_does_not_block_next_bank(monkeypatch, capsys):
    def fail(selector):
        raise ValueError("銀行維修")
    monkeypatch.setattr(ctbc_balance, "query_balance", fail)
    monkeypatch.setattr(sinopac_balance, "query_balance", lambda selector: Decimal("200"))
    assert not run_queries({"balance_query": {"ctbc": {"enabled": True}, "sinopac": {"enabled": True}}})
    output = capsys.readouterr().out
    assert "銀行維修" in output
    assert "永豐銀行帳戶餘額：200.00" in output


def test_cancellation_preserves_prior_results(monkeypatch, capsys):
    def cancel(selector):
        raise KeyboardInterrupt
    monkeypatch.setattr(ctbc_balance, "query_balance", lambda selector: Decimal("100"))
    monkeypatch.setattr(sinopac_balance, "query_balance", cancel)
    assert not run_queries({"balance_query": {"ctbc": {"enabled": True}, "sinopac": {"enabled": True}}})
    assert "中國信託臺幣存款餘額：NT$ 100.00" in capsys.readouterr().out


def test_visible_otp_input_is_reported_even_after_browser_timeout(monkeypatch):
    from bank_login import BankQueryError
    def fail(selector):
        error = BankQueryError("頁面操作逾時", "browser_action_failed")
        error.diagnostics = [{"verification_input_visible": True, "frames": []}]
        raise error
    monkeypatch.setattr(ctbc_balance, "query_balance", fail)
    rows = []
    assert not run_queries({"balance_query": {"ctbc": {"enabled": True}}}, on_result=rows.append)
    assert rows[0]["error_code"] == "verification_required"
    assert rows[0]["diagnostics"][0]["verification_input_visible"] is True


def test_private_diagnostics_use_separate_callback(monkeypatch):
    import bank_balances
    from datetime import datetime
    from types import SimpleNamespace
    from bank_login import BankQueryError
    def fail(selector):
        error = BankQueryError("頁面操作失敗", "browser_action_failed")
        error.private_diagnostics = [{"visible_text": "private-bank-notice"}]
        raise error
    monkeypatch.setattr(ctbc_balance, "query_balance", fail)
    rows, private = [], []
    # Saving the private file can cross a second boundary. Both records must
    # still identify the same query so the ZIP can match them reliably.
    monkeypatch.setattr(bank_balances, "datetime", SimpleNamespace(now=lambda:
        datetime.fromisoformat("2026-10-06T19:11:01+08:00" if private else "2026-10-06T19:11:00+08:00")))
    assert not run_queries({"balance_query": {"ctbc": {"enabled": True}}},
                           on_result=rows.append, on_private_diagnostics=private.append)
    assert "private_diagnostics" not in rows[0]
    assert private[0]["private_diagnostics"][0]["visible_text"] == "private-bank-notice"
    assert rows[0]["queried_at"] == private[0]["queried_at"]


def test_parallel_queries_collect_all_results_thread_safely(monkeypatch):
    monkeypatch.setattr(ctbc_balance, "query_balance", lambda selector: Decimal("10"))
    monkeypatch.setattr(sinopac_balance, "query_balance", lambda selector: Decimal("20"))
    rows = []
    assert run_queries(
        {
            "balance_query_max_workers": 2,
            "balance_query": {"ctbc": {"enabled": True}, "sinopac": {"enabled": True}},
        },
        on_result=rows.append,
    )
    assert {row["bank"] for row in rows} == {"ctbc", "sinopac"}
    assert {row["balance"] for row in rows} == {"10", "20"}
