import datetime
from email.message import EmailMessage
import pytest
from mail_fetcher import (
    MailFetcher,
    get_search_cutoff_date,
    is_excluded_email,
    matches_email_filter,
    should_save_attachment,
    extract_fubon_statement_links,
    write_pdf_atomic,
    prune_history_records,
    encode_imap_folder,
    decode_imap_folder,
)
from io import BytesIO
from pypdf import PdfWriter
from pathlib import Path
import yaml


@pytest.mark.parametrize("subject,sender,allowed", [
    ("國泰世華銀行信用卡2026年8月電子帳單", "國泰世華銀行 <notice@example.com>", False),
    ("國泰世華銀行信用卡2026年9月電子帳單", "notice@cathaybk.com.tw", True),
    ("國泰世華銀行信用卡2027年01月電子帳單", "notice@cathaybk.com.tw", True),
    ("國泰世華銀行信用卡2027年12月電子帳單", "notice@cathaybk.com.tw", True),
    ("國泰世華銀行信用卡2027年13月電子帳單", "notice@cathaybk.com.tw", False),
    ("國泰世華銀行信用卡2027年0月電子帳單", "notice@cathaybk.com.tw", False),
    ("國泰世華銀行信用卡2027年1月電子帳單通知", "notice@cathaybk.com.tw", False),
    ("Re: 國泰世華銀行信用卡2026年8月電子帳單", "notice@cathaybk.com.tw", False),
    ("國泰世華銀行貸款通知", "notice@cathaybk.com.tw", False),
    ("本期電子對帳單", "國泰世華銀行 <notice@cathaybk.com.tw>", False),
    ("電子對帳單", "notice@bill.cathaybk.com.tw", False),
    ("彰化銀行2026年9月份信用卡帳單", "notice@bill.chb.com.tw", True),
])
def test_cathay_subject_requires_statement_title_with_valid_year_month(subject, sender, allowed):
    config = yaml.safe_load((Path(__file__).parents[1] / "config.yaml").read_text())
    assert matches_email_filter(subject, sender, config["mail"]["local_filters"]) is allowed


def test_rejected_cathay_message_never_fetches_body(monkeypatch):
    config = yaml.safe_load((Path(__file__).parents[1] / "config.yaml").read_text())
    message = EmailMessage()
    message["Subject"] = "國泰世華銀行信用卡活動通知"
    message["From"] = "notice@cathaybk.com.tw"
    calls = []
    class Mail:
        def uid(self, command, *args):
            calls.append((command, args))
            if command == "search":
                return "OK", [b"123"]
            assert args[-1] == "(RFC822.HEADER)", "Excluded message body must not be fetched"
            return "OK", [(b"1 (UID 123)", message.as_bytes())]
    fetcher = MailFetcher.__new__(MailFetcher)
    fetcher.config, fetcher.history, fetcher.mail = config, {}, Mail()
    monkeypatch.setattr(fetcher, "connect", lambda: None)
    monkeypatch.setattr(fetcher, "disconnect", lambda: None)
    monkeypatch.setattr(fetcher, "save_history", lambda: None)
    assert fetcher.fetch_statements() == 0
    assert fetcher.history["01_財務帳單:123"]["excluded"] is True
    assert len(calls) == 2


def test_get_search_cutoff_date_latest_month():
    today = datetime.date.today()
    current_month_start = today.replace(day=1)
    previous_month_last_day = current_month_start - datetime.timedelta(days=1)
    expected = previous_month_last_day.replace(day=1).strftime("%d-%b-%Y")

    assert get_search_cutoff_date({"search_mode": "latest_month"}) == expected


def test_get_search_cutoff_date_search_days():
    days = 45
    expected = (datetime.date.today() - datetime.timedelta(days=days)).strftime("%d-%b-%Y")
    assert get_search_cutoff_date({"search_days": days}) == expected


def test_matches_email_filter_with_ctbc_subject():
    subject = "中國信託信用卡電子帳單 - 7月"
    sender = "ctbcbank@example.com"
    local_filters = {
        "subjects": ["中國信託信用卡電子帳單", "信用卡對帳單"],
        "banks": ["中國信託"]
    }

    assert matches_email_filter(subject, sender, local_filters)


def test_matches_email_filter_with_chb_credit_card_statement():
    filters = {"subjects": ["信用卡帳單"], "banks": ["彰化銀行", "彰銀"]}
    assert matches_email_filter(
        "彰化銀行2026年9月份信用卡帳單", "彰化銀行 <service@bill.chb.com.tw>", filters
    )


def test_matches_email_filter_with_wildcard_subject():
    subject = "中國信託信用卡電子帳單2026"
    sender = "ctbcbank@example.com"
    local_filters = {
        "subjects": ["中國信託信用卡電子帳單*"],
        "banks": []
    }

    assert matches_email_filter(subject, sender, local_filters)


def test_english_mail_and_attachment_patterns_ignore_case():
    filters = {"subjects": ["Statement"], "banks": []}
    assert matches_email_filter("YOUR MONTHLY STATEMENT", "x", filters)
    config = {"bank_attachment_patterns": {"台新銀行": ["TSB_Creditcard_Estatement_*.pdf"]}}
    assert should_save_attachment("tsb_creditcard_estatement_1.pdf", "台新銀行", "", config)


def test_untrusted_sender_is_rejected_when_policy_enabled():
    filters = {
        "require_trusted_sender": True,
        "trusted_sender_domains": ["ctbcbank.com"],
        "subjects": ["信用卡帳單"],
    }
    assert not matches_email_filter("信用卡帳單", "attacker@example.com", filters)
    assert matches_email_filter("信用卡帳單", "notice@mail.ctbcbank.com", filters)


def test_named_bank_subject_must_match_that_banks_domain():
    filters = {
        "require_trusted_sender": True,
        "trusted_sender_domains": ["ctbcbank.com", "cathaybk.com.tw"],
        "bank_sender_domains": {"中國信託": ["ctbcbank.com"]},
        "subjects": ["信用卡帳單"],
    }
    assert not matches_email_filter("中國信託信用卡帳單", "notice@cathaybk.com.tw", filters)
    assert matches_email_filter("中國信託信用卡帳單", "notice@ctbcbank.com", filters)


@pytest.mark.parametrize("subject,sender,filename", [
    ("第一銀行信用卡電子對帳單2026年09月03日",
     "第一銀行 <service@ebill.firstbank.tw>", "第一銀行電子對帳單2026年09月.pdf"),
    ("永豐銀行信用卡2026年09月份電子帳單通知",
     "永豐銀行 <ebillservice@newebill.banksinopac.com.tw>", "永豐銀行信用卡帳單.pdf"),
    ("遠東商銀115年09月信用卡消費明細及帳單",
     "遠東商銀客服中心 <service@feib-ecard.com.tw>", "202609cycle-statement.pdf"),
])
def test_observed_statement_sender_domains_are_trusted(subject, sender, filename):
    config = yaml.safe_load((Path(__file__).parents[1] / "config.yaml").read_text())["mail"]
    assert matches_email_filter(subject, sender, config["local_filters"])
    assert should_save_attachment(filename, subject, sender, config)


def test_unmatched_pdf_is_rejected_by_strict_attachment_policy():
    assert not should_save_attachment("unknown.pdf", "信用卡帳單", "notice@example.com", {
        "bank_attachment_patterns": {}, "allow_unmatched_pdf_attachments": False,
    })


def test_chb_attachment_filter_keeps_card_statement_only():
    config = {"bank_attachment_patterns": {"彰化銀行": ["*信用卡對帳單.pdf"]}}
    subject = "彰化銀行2026年9月份信用卡帳單"
    assert should_save_attachment("彰化銀行2026年9月份信用卡對帳單.pdf", subject, "", config)
    assert not should_save_attachment("彰銀綜合對帳單.pdf", subject, "彰化銀行", config)


def test_write_pdf_atomic_preserves_previous_file_on_bad_payload(tmp_path):
    target = tmp_path / "bill.pdf"
    writer = PdfWriter()
    writer.add_blank_page(width=72, height=72)
    buffer = BytesIO()
    writer.write(buffer)
    write_pdf_atomic(target, buffer.getvalue())
    original = target.read_bytes()
    with pytest.raises(Exception):
        write_pdf_atomic(target, b"%PDF invalid")
    assert target.read_bytes() == original
    assert target.stat().st_mode & 0o077 == 0


def test_matches_email_filter_with_sender_bank_name():
    subject = "本期帳單通知"
    sender = "中國信託信用卡客服 <service@ctbcbank.com>"
    local_filters = {
        "subjects": ["信用卡對帳單"],
        "banks": ["中國信託"]
    }

    assert matches_email_filter(subject, sender, local_filters)


def test_excludes_bank_of_taiwan_deposit_statement():
    filters = {"exclude_subjects": ["*臺灣銀行存款電子對帳單*"]}
    assert is_excluded_email("臺灣銀行存款電子對帳單", filters)
    assert not matches_email_filter(
        "臺灣銀行存款電子對帳單", "service@example.com", filters
    )


def test_matches_email_filter_with_skbank_subject():
    filters = {"subjects": [], "banks": ["新光銀行"]}
    assert matches_email_filter(
        "新光銀行2026年9月信用卡電子帳單(HTML5)", "service@example.com", filters
    )


def test_matches_email_filter_with_feib_subject():
    filters = {"subjects": [], "banks": ["遠東商銀"]}
    assert matches_email_filter(
        "遠東商銀115年09月信用卡消費明細及帳單", "service@example.com", filters
    )


def test_matches_email_filter_with_ubot_subject():
    filters = {"subjects": [], "banks": ["聯邦銀行"]}
    assert matches_email_filter(
        "聯邦銀行信用卡電子帳單(2026年09月)", "service@example.com", filters
    )


def test_should_save_attachment_taishin_pattern():
    mail_config = {
        "bank_attachment_patterns": {
            "台新銀行": ["TSB_Creditcard_Estatement_*.pdf"]
        }
    }

    assert should_save_attachment("TSB_Creditcard_Estatement_202608.pdf", "台新銀行電子帳單", "", mail_config)
    assert not should_save_attachment("Other_Attachment.pdf", "台新銀行電子帳單", "", mail_config)


def test_should_save_attachment_esun_pattern():
    mail_config = {
        "bank_attachment_patterns": {
            "玉山銀行": ["ESUN_Estatement_*.pdf"]
        }
    }

    assert should_save_attachment("ESUN_Estatement_202608.pdf", "玉山銀行電子帳單", "", mail_config)
    assert not should_save_attachment("Other_Attachment.pdf", "玉山銀行電子帳單", "", mail_config)


def test_should_save_attachment_sinopac_pattern():
    mail_config = {
        "bank_attachment_patterns": {
            "永豐銀行": ["永豐銀行信用卡帳單.pdf"]
        }
    }

    subject = "永豐銀行信用卡2026年09月份電子帳單通知"
    assert should_save_attachment("永豐銀行信用卡帳單.pdf", subject, "", mail_config)
    assert not should_save_attachment("Other_Attachment.pdf", subject, "", mail_config)


def test_extract_fubon_statement_links_from_html_email():
    message = EmailMessage()
    message.set_content("請使用電子帳單連結")
    message.add_alternative(
        '<a href="https://fbmbill.taipeifubon.com.tw/client/pdf/abcdef123456">下載帳單明細（PDF）</a>',
        subtype="html",
    )

    assert extract_fubon_statement_links(message) == [
        "https://fbmbill.taipeifubon.com.tw/client/pdf/abcdef123456"
    ]


def test_mark_fubon_link_downloaded_is_persisted_once(monkeypatch):
    fetcher = MailFetcher.__new__(MailFetcher)
    link = "https://fbmbill.taipeifubon.com.tw/client/pdf/abcdef123456"
    fetcher.history = {
        "123": {"fubon_links": [link], "fubon_downloaded_links": []}
    }
    saves = []
    monkeypatch.setattr(fetcher, "save_history", lambda: saves.append(True))

    fetcher.mark_fubon_link_downloaded(link)
    fetcher.mark_fubon_link_downloaded(link)

    assert fetcher.history["123"]["fubon_downloaded_links"] == [link]
    assert saves == [True]


def test_history_retention_prunes_only_dated_old_records():
    history = {
        "_uidvalidity": "1",
        "old": {"date": "Tue, 01 Jan 2019 00:00:00 +0000"},
        "invalid": {"date": "not-a-date"},
        "undated": {},
    }
    now = datetime.datetime(2026, 1, 1, tzinfo=datetime.timezone.utc).timestamp()
    assert prune_history_records(history, 365, now=now) == ["old"]
    assert set(history) == {"_uidvalidity", "invalid", "undated"}


def statement_fetcher(monkeypatch, tmp_path, messages, history=None):
    class Mail:
        def uid(self, command, *args):
            if command == "search":
                return "OK", [" ".join(messages).encode()]
            uids = args[0].split(",")
            return "OK", [
                (f"1 (UID {uid})".encode(), messages[uid].as_bytes())
                for uid in uids
            ]

    fetcher = MailFetcher.__new__(MailFetcher)
    fetcher.config = {"mail": {"local_filters": {"subjects": ["信用卡帳單"]}}}
    fetcher.history = history or {}
    fetcher.mail = Mail()
    fetcher.download_dir = tmp_path
    monkeypatch.setattr(fetcher, "connect", lambda: None)
    monkeypatch.setattr(fetcher, "disconnect", lambda: None)
    monkeypatch.setattr(fetcher, "save_history", lambda: None)
    return fetcher


def statement_message(*payloads):
    message = EmailMessage()
    message["Subject"] = "信用卡帳單"
    message["From"] = "notice@example.com"
    message["Date"] = "Tue, 01 Sep 2026 00:00:00 +0000"
    message.set_content("Statement")
    for payload in payloads:
        message.add_attachment(payload, maintype="application", subtype="pdf", filename="statement.pdf")
    return message


def test_identically_named_attachments_from_distinct_emails_are_all_saved(monkeypatch, tmp_path):
    second_message = statement_message(b"second")
    second_message.replace_header("Date", "Wed, 02 Sep 2026 00:00:00 +0000")
    fetcher = statement_fetcher(monkeypatch, tmp_path, {
        "1": statement_message(b"first"), "2": second_message,
    })
    saved = {}
    monkeypatch.setattr("mail_fetcher.write_pdf_atomic", lambda path, payload: saved.setdefault(path, payload))

    assert fetcher.fetch_statements() == 2
    assert set(saved.values()) == {b"first", b"second"}


def test_same_email_attachment_filename_collision_preserves_both_payloads(monkeypatch, tmp_path):
    fetcher = statement_fetcher(monkeypatch, tmp_path, {"1": statement_message(b"first", b"second")})
    saved = {}
    monkeypatch.setattr("mail_fetcher.write_pdf_atomic", lambda path, payload: saved.__setitem__(path, payload))

    assert fetcher.fetch_statements() == 2
    assert len(fetcher.history["01_財務帳單:1"]["attachments"]) == 2
    assert set(saved.values()) == {b"first", b"second"}


def test_legacy_selection_history_rescans_once_and_preserves_download_state(monkeypatch, tmp_path):
    link = "https://fbmbill.taipeifubon.com.tw/client/pdf/abcdef123456"
    legacy = {"attachments": ["prior.pdf"], "fubon_downloaded_links": [link]}
    fetcher = statement_fetcher(monkeypatch, tmp_path, {"1": statement_message(b"pdf")}, {"1": legacy})
    monkeypatch.setattr("mail_fetcher.write_pdf_atomic", lambda path, payload: None)

    assert fetcher.fetch_statements() == 1
    assert "prior.pdf" in fetcher.history["1"]["attachments"]
    assert fetcher.history["1"]["fubon_downloaded_links"] == [link]
    assert fetcher.fetch_statements() == 0


def test_failed_selection_migration_preserves_history_for_retry(monkeypatch, tmp_path):
    legacy = {"attachments": ["prior.pdf"]}
    fetcher = statement_fetcher(monkeypatch, tmp_path, {"1": statement_message(b"pdf")}, {"1": legacy})
    attempts = []
    def fail_write(path, payload):
        attempts.append(path)
        raise OSError("synthetic write failure")
    monkeypatch.setattr("mail_fetcher.write_pdf_atomic", fail_write)

    assert fetcher.fetch_statements() == 0
    assert len(attempts) == 1
    assert fetcher.history["1"] == legacy
    monkeypatch.setattr("mail_fetcher.write_pdf_atomic", lambda path, payload: None)
    assert fetcher.fetch_statements() == 1
    assert fetcher.fetch_statements() == 0


def test_encode_and_decode_imap_folder():
    test_cases = [
        "",
        "INBOX",
        "Sent",
        "01_財務帳單",
        "02_交易通知",
        "05_進修與作業/TSMC週報",
        "Tom & Jerry",
        "理財&投資",
        "測試 123 !@#",
    ]
    for s in test_cases:
        encoded = encode_imap_folder(s)
        assert all(ord(c) < 128 for c in encoded), f"Encoded folder name must be ASCII: {encoded}"
        decoded = decode_imap_folder(encoded)
        assert decoded == s, f"Roundtrip failed for {s!r}: got {decoded!r}"

    assert encode_imap_folder("01_財務帳單") == "01_&jKFS2V4zVa4-"
    assert decode_imap_folder("01_&jKFS2V4zVa4-") == "01_財務帳單"


def test_select_folder_with_chinese_name(monkeypatch):
    selected = []
    class MockMail:
        def select(self, name):
            selected.append(name)
            return "OK", [b"10"]
        def response(self, name):
            if name == "UIDVALIDITY":
                return "UIDVALIDITY", [b"1728545933"]
            return "OK", []

    fetcher = MailFetcher.__new__(MailFetcher)
    fetcher.config = {"mail": {"folder": "01_財務帳單", "fallback_folder": "INBOX"}}
    fetcher.history = {}
    fetcher.mail = MockMail()
    monkeypatch.setattr(fetcher, "save_history", lambda: None)

    assert fetcher.select_folder("01_財務帳單") is True
    assert selected == ['"01_&jKFS2V4zVa4-"']
    assert fetcher.history.get("_uidvalidity_01_財務帳單") == "1728545933"


def test_multi_folder_fallback_searches_inbox_when_primary_has_no_statements(monkeypatch, tmp_path):
    class MultiFolderMail:
        def __init__(self):
            self.current = "01_財務帳單"
            self.folder_selects = []

        def select(self, name):
            self.folder_selects.append(name)
            if "01_" in name:
                self.current = "01_財務帳單"
            else:
                self.current = "INBOX"
            return "OK", [b"1"]

        def response(self, name):
            if name == "UIDVALIDITY":
                return "UIDVALIDITY", [b"100" if self.current == "01_財務帳單" else b"1"]
            return "OK", []

        def uid(self, command, *args):
            if command == "search":
                if self.current == "01_財務帳單":
                    return "OK", [b""]  # 01_財務帳單 沒有任何信件
                return "OK", [b"999"]   # INBOX 有信件 999
            if command == "fetch":
                if args[-1] == "(RFC822.HEADER)":
                    msg = EmailMessage()
                    msg["Subject"] = "信用卡帳單"
                    msg["From"] = "notice@example.com"
                    msg["Date"] = "Fri, 20 Nov 2026 12:00:00 +0000"
                    return "OK", [(b"1 (UID 999)", msg.as_bytes())]
                elif args[-1] == "(RFC822)":
                    msg = statement_message(b"inbox_statement_pdf")
                    return "OK", [(b"1 (UID 999)", msg.as_bytes())]
            return "OK", []

    fetcher = MailFetcher.__new__(MailFetcher)
    fetcher.config = {
        "mail": {
            "folder": "01_財務帳單",
            "fallback_folder": "INBOX",
            "local_filters": {"subjects": ["信用卡帳單"]},
        }
    }
    fetcher.history = {}
    mock_mail = MultiFolderMail()
    fetcher.mail = mock_mail
    fetcher.download_dir = tmp_path
    monkeypatch.setattr(fetcher, "connect", lambda: None)
    monkeypatch.setattr(fetcher, "disconnect", lambda: None)
    monkeypatch.setattr(fetcher, "save_history", lambda: None)
    saved = {}
    monkeypatch.setattr("mail_fetcher.write_pdf_atomic", lambda path, payload: saved.setdefault(path, payload))

    downloaded = fetcher.fetch_statements()
    assert downloaded == 1
    assert set(saved.values()) == {b"inbox_statement_pdf"}
    assert '"01_&jKFS2V4zVa4-"' in mock_mail.folder_selects
    assert '"INBOX"' in mock_mail.folder_selects
    assert "INBOX:999" in fetcher.history
    assert fetcher.history["INBOX:999"]["folder"] == "INBOX"


def test_multi_folder_does_not_fallback_when_primary_downloads_statements(monkeypatch, tmp_path):
    class PrimaryFolderMail:
        def __init__(self):
            self.folder_selects = []

        def select(self, name):
            self.folder_selects.append(name)
            return "OK", [b"1"]

        def response(self, name):
            return "UIDVALIDITY", [b"100"]

        def uid(self, command, *args):
            if command == "search":
                return "OK", [b"888"]
            if command == "fetch":
                if args[-1] == "(RFC822.HEADER)":
                    msg = EmailMessage()
                    msg["Subject"] = "信用卡帳單"
                    msg["From"] = "notice@example.com"
                    msg["Date"] = "Fri, 20 Nov 2026 12:00:00 +0000"
                    return "OK", [(b"1 (UID 888)", msg.as_bytes())]
                elif args[-1] == "(RFC822)":
                    msg = statement_message(b"primary_pdf")
                    return "OK", [(b"1 (UID 888)", msg.as_bytes())]
            return "OK", []

    fetcher = MailFetcher.__new__(MailFetcher)
    fetcher.config = {
        "mail": {
            "folder": "01_財務帳單",
            "fallback_folder": "INBOX",
            "local_filters": {"subjects": ["信用卡帳單"]},
        }
    }
    fetcher.history = {}
    mock_mail = PrimaryFolderMail()
    fetcher.mail = mock_mail
    fetcher.download_dir = tmp_path
    monkeypatch.setattr(fetcher, "connect", lambda: None)
    monkeypatch.setattr(fetcher, "disconnect", lambda: None)
    monkeypatch.setattr(fetcher, "save_history", lambda: None)
    saved = {}
    monkeypatch.setattr("mail_fetcher.write_pdf_atomic", lambda path, payload: saved.setdefault(path, payload))

    downloaded = fetcher.fetch_statements()
    assert downloaded == 2
    assert set(saved.values()) == {b"primary_pdf"}
    assert '"01_&jKFS2V4zVa4-"' in mock_mail.folder_selects
    assert '"INBOX"' in mock_mail.folder_selects
    assert fetcher.history["01_財務帳單:888"]["folder"] == "01_財務帳單"
    assert fetcher.history["INBOX:888"]["folder"] == "INBOX"


def test_duplicate_pdf_payload_across_folders_is_skipped(monkeypatch, tmp_path):
    existing = tmp_path / "323154_Wed_25_Nov_2026_0056_CREDITA2026112500800756586.pdf"
    existing.write_bytes(b"%PDF-1.4 identical-payload")
    fetcher = statement_fetcher(monkeypatch, tmp_path, {"2872": statement_message(b"%PDF-1.4 identical-payload")})
    written = []
    monkeypatch.setattr("mail_fetcher.write_pdf_atomic", lambda path, payload: written.append(path))
    assert fetcher.fetch_statements() == 0
    assert written == []
    assert str(existing) in fetcher.history["01_財務帳單:2872"]["attachments"]


def test_folder_uidvalidity_preserves_other_folder_history(monkeypatch):
    class DualFolderMail:
        def __init__(self):
            self.current = "01_財務帳單"
        def select(self, name):
            self.current = "01_財務帳單" if "01_" in name else "INBOX"
            return "OK", [b"1"]
        def response(self, name):
            if name == "UIDVALIDITY":
                return "UIDVALIDITY", [b"1728545933" if self.current == "01_財務帳單" else b"1"]
            return "OK", []

    fetcher = MailFetcher.__new__(MailFetcher)
    fetcher.config = {"mail": {"folder": "01_財務帳單", "fallback_folder": "INBOX"}}
    fetcher.history = {
        "_uidvalidity": "1",
        "inbox_old": {"folder": "INBOX", "subject": "舊信"},
    }
    fetcher.mail = DualFolderMail()
    monkeypatch.setattr(fetcher, "save_history", lambda: None)

    fetcher.select_folder("01_財務帳單")
    assert "inbox_old" in fetcher.history
    assert fetcher.history["_uidvalidity_01_財務帳單"] == "1728545933"

    fetcher.select_folder("INBOX")
    assert "inbox_old" in fetcher.history
    assert fetcher.history["_uidvalidity"] == "1"
