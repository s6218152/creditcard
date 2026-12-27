import os
import imaplib
import email
from email.header import decode_header
import json
import yaml
from pathlib import Path
from dotenv import load_dotenv
import datetime
import re
import fnmatch
import html
import tempfile
import hashlib
import io
import binascii
import pypdf
from email.utils import parsedate_to_datetime, parseaddr
from statement_filter import latest_statement_flags, STATEMENT_SELECTION_VERSION
from config_validation import validate_config
from storage_utils import private_directory, private_file
from bank_specs import BANK_SPECS

FUBON_PDF_LINK = re.compile(
    r"https://fbmbill\.taipeifubon\.com\.tw/client/pdf/[0-9a-f]+",
    re.IGNORECASE,
)

def encode_imap_folder(name: str) -> str:
    """
    依據 RFC 3501 Section 5.1.3 將信件夾名稱編碼為 modified UTF-7。
    """
    if not name:
        return ""
    res = []
    b64_buffer = []

    def flush_b64():
        if b64_buffer:
            s = "".join(b64_buffer).encode("utf-16-be")
            b64 = binascii.b2a_base64(s).decode("ascii").strip().rstrip("=").replace("/", ",")
            res.append(f"&{b64}-")
            b64_buffer.clear()

    for c in name:
        if 0x20 <= ord(c) <= 0x7e:
            flush_b64()
            if c == "&":
                res.append("&-")
            else:
                res.append(c)
        else:
            b64_buffer.append(c)
    flush_b64()
    return "".join(res)


def decode_imap_folder(name: str) -> str:
    """
    依據 RFC 3501 Section 5.1.3 將 modified UTF-7 信件夾名稱解碼為 Unicode。
    """
    if not name:
        return ""
    res = []
    parts = name.split("&")
    res.append(parts[0])
    for part in parts[1:]:
        if "-" in part:
            b64, rest = part.split("-", 1)
            if b64 == "":
                res.append("&")
            else:
                b64 = b64.replace(",", "/")
                pad = len(b64) % 4
                if pad:
                    b64 += "=" * (4 - pad)
                raw = binascii.a2b_base64(b64)
                res.append(raw.decode("utf-16-be"))
            res.append(rest)
        else:
            res.append("&" + part)
    return "".join(res)

def decode_mime_header(header_value):
    """
    解碼郵件的 MIME 標頭內容（如主旨、寄件者、檔名等）。
    """
    if not header_value:
        return ""
    try:
        decoded = decode_header(header_value)
    except Exception:
        return str(header_value)
        
    parts = []
    for text, charset in decoded:
        if isinstance(text, bytes):
            if charset:
                try:
                    parts.append(text.decode(charset))
                except Exception:
                    parts.append(text.decode('utf-8', errors='ignore'))
            else:
                parts.append(text.decode('utf-8', errors='ignore'))
        else:
            parts.append(str(text))
    return "".join(parts)

def sender_is_trusted(sender, local_filters, subject=""):
    if not local_filters.get("require_trusted_sender", False):
        return True
    sender_domain = parseaddr(sender or "")[1].rpartition("@")[2].casefold()
    if not sender_domain:
        return False
    for bank, domains in local_filters.get("bank_sender_domains", {}).items():
        if bank in (subject or "") or bank.removesuffix("銀行") in (subject or ""):
            return any(sender_domain == domain.casefold()
                       or sender_domain.endswith("." + domain.casefold()) for domain in domains)
    return any(
        sender_domain == domain.casefold() or sender_domain.endswith("." + domain.casefold())
        for domain in local_filters.get("trusted_sender_domains", [])
    )


def matches_email_filter(subject, sender, local_filters):
    """
    判斷郵件是否符合本地過濾條件。
    支援純文字包含檢查與簡單的通配符模式（例如 * 和 ?）。
    """
    subject = subject or ""
    sender = sender or ""

    if is_excluded_email(subject, local_filters, sender):
        return False

    def matches_any(text, patterns):
        text = text.casefold()
        for pattern in patterns:
            pattern = pattern.casefold()
            if any(wild in pattern for wild in "*?"):
                if fnmatch.fnmatch(text, pattern):
                    return True
            elif pattern in text:
                return True
        return False

    if matches_any(subject, local_filters.get("subjects", [])):
        return True
    if matches_any(subject, local_filters.get("banks", [])):
        return True
    if matches_any(sender, local_filters.get("banks", [])):
        return True
    return False


def is_excluded_email(subject, local_filters, sender=""):
    original_subject = subject or ""
    sender_domain = parseaddr(sender or "")[1].rpartition("@")[2].casefold()
    if not sender_is_trusted(sender, local_filters, original_subject):
        return True
    for bank, rule in local_filters.get("bank_subject_rules", {}).items():
        domains = rule.get("sender_domains", [])
        belongs_to_bank = (bank in original_subject or bank in (sender or "") or
                           any(sender_domain == domain or sender_domain.endswith("." + domain)
                               for domain in domains))
        allowed = (original_subject in rule.get("exact_subjects", []) or
                   any(re.fullmatch(pattern, original_subject)
                       for pattern in rule.get("subject_regexes", [])))
        if belongs_to_bank and not allowed:
            return True
    subject = (subject or "").casefold()
    for pattern in local_filters.get("exclude_subjects", []):
        pattern = pattern.casefold()
        if any(wild in pattern for wild in "*?"):
            if fnmatch.fnmatchcase(subject, pattern):
                return True
        elif pattern in subject:
            return True
    return False

def get_search_cutoff_date(mail_config):
    """
    根據 mail 設定計算 IMAP 搜尋的起始日期。
    支援最新月份模式（latest_month）與固定天數模式。
    """
    today = datetime.date.today()
    if mail_config.get("search_mode") == "latest_month":
        # 以 "最新月份" 為基準，從上個月份的第一天開始搜尋，避免在月初時遺漏前一個月的帳單。
        current_month_start = today.replace(day=1)
        previous_month_last_day = current_month_start - datetime.timedelta(days=1)
        cutoff_date = previous_month_last_day.replace(day=1)
    else:
        search_days = mail_config.get("search_days", 90)
        cutoff_date = today - datetime.timedelta(days=search_days)
    return cutoff_date.strftime("%d-%b-%Y")


def extract_fubon_statement_links(message) -> list[str]:
    links = []
    for part in message.walk():
        if part.get_content_type() not in ("text/plain", "text/html"):
            continue
        payload = part.get_payload(decode=True)
        if not payload:
            continue
        charset = part.get_content_charset() or "utf-8"
        body = payload.decode(charset, errors="ignore")
        links.extend(FUBON_PDF_LINK.findall(html.unescape(body)))
    return list(dict.fromkeys(links))

class MailFetcher:
    def __init__(self, config_path="config.yaml"):
        self.config_path = Path(config_path).resolve()
        load_dotenv(self.config_path.parent / ".env", override=False)
        # 讀取設定檔
        with open(self.config_path, "r", encoding="utf-8") as f:
            self.config = yaml.safe_load(f)
        base_dir = self.config_path.parent
        validate_config(self.config, base_dir)
        env_path = base_dir / ".env"
        if env_path.exists():
            private_file(env_path)
            
        # 建立下載與輸出目錄
        self.download_dir = base_dir / self.config["storage"]["download_dir"]
        private_directory(self.download_dir)
        
        self.output_dir = base_dir / self.config["storage"]["output_dir"]
        private_directory(self.output_dir)
        
        self.history_file = base_dir / self.config["storage"]["history_file"]
        private_directory(self.history_file.parent)
        if self.history_file.exists():
            private_file(self.history_file)
        
        # 載入下載歷史紀錄
        self.history = self.load_history()
        removed = prune_history_records(
            self.history, self.config["storage"].get("retention_days", 730))
        if removed:
            self.save_history()
        self.current_folder = None
        self.current_mailbox = None
        
    def load_history(self):
        if self.history_file.exists():
            try:
                with open(self.history_file, "r", encoding="utf-8") as f:
                    return json.load(f)
            except Exception as e:
                print(f"警告: 無法載入歷史紀錄檔案 {self.history_file}，錯誤: {e}")
        return {}
        
    def save_history(self):
        try:
            with tempfile.NamedTemporaryFile(
                "w",
                encoding="utf-8",
                dir=self.history_file.parent,
                prefix=f".{self.history_file.name}.",
                suffix=".tmp",
                delete=False,
            ) as temp_file:
                json.dump(self.history, temp_file, ensure_ascii=False, indent=2)
                temp_path = Path(temp_file.name)
            temp_path.replace(self.history_file)
            private_file(self.history_file)
        except Exception as e:
            if "temp_path" in locals():
                temp_path.unlink(missing_ok=True)
            raise OSError(f"無法儲存歷史紀錄至 {self.history_file}: {e}") from e

    def resolve_mailbox_name(self, folder_name: str) -> str:
        """
        將信件夾名稱轉換為 IMAP 伺服器識別的 mailbox 名稱。
        若包含非 ASCII 字元，則依據 RFC 3501 modified UTF-7 進行編碼。
        """
        if not folder_name:
            return "INBOX"
        return encode_imap_folder(folder_name)

    def select_folder(self, folder_name: str) -> bool:
        """
        選擇指定的信件夾。支援中文信件夾名稱（自動進行 modified UTF-7 編碼）。
        同時維護各信件夾各自的 UIDVALIDITY。
        """
        if not hasattr(self, "mail") or self.mail is None:
            self.current_folder = folder_name
            return True
        if not hasattr(self.mail, "select"):
            self.current_folder = folder_name
            return True

        mailbox_name = self.resolve_mailbox_name(folder_name)
        try:
            status, data = self.mail.select(f'"{mailbox_name}"')
            if status != "OK":
                status, data = self.mail.select(mailbox_name)
        except Exception as e:
            print(f"選擇信件夾 '{folder_name}' ({mailbox_name}) 發生異常: {e}")
            return False

        if status != "OK":
            print(f"無法選擇信件夾 '{folder_name}' ({mailbox_name})，狀態: {status}")
            return False

        self.current_folder = folder_name
        self.current_mailbox = mailbox_name

        if hasattr(self.mail, "response"):
            status, uidvalidity = self.mail.response("UIDVALIDITY")
            if status == "UIDVALIDITY" and uidvalidity and uidvalidity[0]:
                current_uidvalidity = uidvalidity[0].decode("ascii", errors="ignore")
                validity_key = f"_uidvalidity_{folder_name}"
                previous_validity = self.history.get(validity_key)
                if not previous_validity and folder_name == "INBOX":
                    previous_validity = self.history.get("_uidvalidity")

                if previous_validity and previous_validity != current_uidvalidity:
                    print(f"信件夾 '{folder_name}' 的 UIDVALIDITY 已變更 ({previous_validity} -> {current_uidvalidity})，重置該信件夾歷史紀錄。")
                    self._invalidate_folder_history(folder_name)

                self.history[validity_key] = current_uidvalidity
                if folder_name == "INBOX":
                    self.history["_uidvalidity"] = current_uidvalidity
                self.save_history()

        print(f"已選擇信件夾: {folder_name}")
        return True

    def _invalidate_folder_history(self, folder_name: str) -> None:
        for k in list(self.history.keys()):
            if k.startswith("_uidvalidity"):
                continue
            rec = self.history[k]
            if not isinstance(rec, dict):
                continue
            if rec.get("folder") == folder_name or (folder_name == "INBOX" and not rec.get("folder")):
                del self.history[k]

    def connect(self):
        """
        連線並登入 IMAP 伺服器
        """
        imap_server = self.config["mail"]["imap_server"]
        port = self.config["mail"]["port"]
        
        email_user = os.getenv("YAHOO_EMAIL")
        email_password = os.getenv("YAHOO_APP_PASSWORD")
        
        if not email_user or not email_password:
            raise ValueError("請在 .env 檔案中設定 YAHOO_EMAIL 與 YAHOO_APP_PASSWORD")
            
        print(f"連線至 IMAP 伺服器: {imap_server}:{port}...")
        self.mail = imaplib.IMAP4_SSL(imap_server, port)
        
        print(f"登入帳號: {email_user}...")
        self.mail.login(email_user, email_password)
        
        folder = self.config.get("mail", {}).get("folder", "01_財務帳單")
        if not self.select_folder(folder):
            fallback = self.config.get("mail", {}).get("fallback_folder")
            if fallback and fallback != folder:
                print(f"嘗試切換至備用信件夾: {fallback}...")
                self.select_folder(fallback)
        
    def disconnect(self):
        """
        關閉連線
        """
        try:
            self.mail.close()
            self.mail.logout()
            print("已登出並中斷連線")
        except Exception:
            pass

    def _history_key(self, folder_name: str, uid: str) -> str:
        return f"{folder_name}:{uid}"

    def _get_history_record(self, folder_name: str, uid: str):
        key = self._history_key(folder_name, uid)
        if key in self.history:
            return self.history[key]
        legacy = self.history.get(uid)
        if isinstance(legacy, dict) and (
            legacy.get("folder") == folder_name
            or (not legacy.get("folder") and folder_name == "INBOX")
        ):
            return legacy
        return None

    def _set_history_record(self, folder_name: str, uid: str, record: dict) -> None:
        self.history[self._history_key(folder_name, uid)] = record
        legacy = self.history.get(uid)
        if isinstance(legacy, dict) and (
            legacy.get("folder") == folder_name
            or (not legacy.get("folder") and folder_name == "INBOX")
        ):
            self.history.pop(uid, None)

    def _fetch_from_single_folder(self, folder_name: str) -> int:
        """
        在單一信件夾內搜尋並下載符合條件的帳單 PDF 附件。
        """
        if getattr(self, "current_folder", None) != folder_name:
            if not self.select_folder(folder_name):
                return 0

        date_cutoff = get_search_cutoff_date(self.config.get("mail", {}))
        
        print(f"[{folder_name}] 第一階段：伺服器端搜尋自 {date_cutoff} 以來的所有郵件...")
        status, search_data = self.mail.uid('search', None, 'SINCE', date_cutoff)
        if status != 'OK':
            print(f"[{folder_name}] 伺服器搜尋失敗。狀態: {status}")
            return 0
            
        all_uids = [u.decode('utf-8') for u in search_data[0].split()]
        print(f"[{folder_name}] 伺服器端共找到 {len(all_uids)} 封郵件。")

        local_filters = self.config.get("mail", {}).get("local_filters", {})
        filter_fingerprint = hashlib.sha256(
            json.dumps(local_filters, ensure_ascii=False, sort_keys=True).encode("utf-8")
        ).hexdigest()

        # 過濾掉已經下載過的 UID（依信件夾區分，避免不同資料夾 UID 碰撞）
        new_uids = []
        for uid in all_uids:
            record = self._get_history_record(folder_name, uid)
            if not isinstance(record, dict):
                new_uids.append(uid)
            elif ((record.get("matched") is False or record.get("excluded") is True)
                  and record.get("filter_fingerprint") != filter_fingerprint):
                new_uids.append(uid)
            elif (record.get("matched") is not False and record.get("excluded") is not True
                  and record.get("attachment_selection_version") != STATEMENT_SELECTION_VERSION):
                # Revisit legacy matches once: the old filename-only policy
                # may have skipped a distinct account's attachment.
                new_uids.append(uid)
        print(f"[{folder_name}] 排除已下載歷史紀錄後，尚有 {len(new_uids)} 封新郵件待檢查標頭。")
        
        if not new_uids:
            print(f"[{folder_name}] 沒有需要檢查的新郵件。")
            return 0
            
        # 批次獲取信件標頭以優化效能 (一次抓 50 筆)
        matched_emails = [] # 儲存 (uid, subject, sender, date_str)
        chunk_size = 50
        
        history_changed = False
        for i in range(0, len(new_uids), chunk_size):
            chunk = new_uids[i:i+chunk_size]
            id_str = ",".join(chunk)
            
            status, fetch_data = self.mail.uid('fetch', id_str, '(RFC822.HEADER)')
            if status != 'OK':
                print(f"[{folder_name}] 批次獲取標頭失敗 (UID: {id_str})，跳過此批次。")
                continue
                
            for item in fetch_data:
                if not isinstance(item, tuple):
                    continue
                
                # 從項目的第一部分提取 UID
                envelope_info = item[0].decode('utf-8', errors='ignore')
                match = re.search(r'UID\s+(\d+)', envelope_info)
                if not match:
                    continue
                uid_str = match.group(1)
                
                # 解析標頭內容
                msg = email.message_from_bytes(item[1])
                subject = decode_mime_header(msg.get('Subject', ''))
                sender = decode_mime_header(msg.get('From', ''))
                date_str = msg.get('Date', '')

                if is_excluded_email(subject, local_filters, sender):
                    self._set_history_record(folder_name, uid_str, {
                        "subject": subject,
                        "sender": sender,
                        "date": date_str,
                        "attachments": [],
                        "excluded": True,
                        "folder": folder_name,
                        "filter_fingerprint": filter_fingerprint,
                    })
                    history_changed = True
                    continue
                
                # 本地過濾：主旨或寄件者
                if matches_email_filter(subject, sender, local_filters):
                    print(f"[{folder_name}] 發現符合郵件! 主旨: {subject} | 寄件者: {sender} | 日期: {date_str} (UID: {uid_str})")
                    matched_emails.append((uid_str, subject, sender, date_str))
                else:
                    self._set_history_record(folder_name, uid_str, {
                        "subject": subject,
                        "sender": sender,
                        "date": date_str,
                        "attachments": [],
                        "matched": False,
                        "folder": folder_name,
                        "filter_fingerprint": filter_fingerprint,
                    })
                    history_changed = True

        if history_changed:
            self.save_history()
        
        print(f"[{folder_name}] 第二階段篩選完成：本地共找到 {len(matched_emails)} 封符合條件的帳單郵件。")
        
        downloaded_count = 0
        pending_attachments = []
        used_filenames = set()
        scanned_emails = {}
        
        # 開始下載符合條件的完整信件並提取 PDF
        for uid_str, subject, sender, date_str in matched_emails:
            status, full_data = self.mail.uid('fetch', uid_str, '(RFC822)')
            if status != 'OK' or not full_data:
                print(f"[{folder_name}] 無法下載郵件 UID: {uid_str}")
                continue
            
            raw_email = None
            for part in full_data:
                if isinstance(part, tuple):
                    raw_email = part[1]
                    break
                    
            if not raw_email:
                continue
                
            full_msg = email.message_from_bytes(raw_email)
            
            # 搜尋並儲存 PDF 附件
            previous_record = self._get_history_record(folder_name, uid_str) or {}
            if not isinstance(previous_record, dict):
                previous_record = {}
            attachments = list(previous_record.get("attachments", []))
            attachment_failed = False
            scanned_emails[uid_str] = {
                "subject": subject,
                "sender": sender,
                "date": date_str,
                "attachments": attachments,
                "failed": False,
                "folder": folder_name,
                "fubon_links": [],
                "fubon_links_scanned": False,
                "fubon_downloaded_links": list(previous_record.get("fubon_downloaded_links", [])),
            }
            for part in full_msg.walk():
                if part.get_content_maintype() == 'multipart':
                    continue
                if part.get('Content-Disposition') is None:
                    continue
                
                filename = part.get_filename()
                if filename:
                    filename = decode_mime_header(filename)
                    if filename.lower().endswith('.pdf'):
                        if not should_save_attachment(filename, subject, sender, self.config.get("mail", {})):
                            continue
                        # 檔名處理：[UID]_[日期]_[原檔名]
                        safe_date = date_str.replace(' ', '_').replace(':', '').replace(',', '')
                        safe_date = safe_date[:20]
                        save_filename = f"{uid_str}_{safe_date}_{filename}"
                        save_filename = "".join(c for c in save_filename if c.isalnum() or c in "._-")
                        
                        payload = part.get_payload(decode=True)
                        if not payload:
                            attachment_failed = True
                            print(f"  附件內容為空，稍後重試: {filename}")
                            continue
                        stem, suffix = Path(save_filename).stem, Path(save_filename).suffix
                        unique_filename = save_filename
                        counter = 2
                        while unique_filename in used_filenames:
                            unique_filename = f"{stem}_{counter}{suffix}"
                            counter += 1
                        save_filename = unique_filename
                        used_filenames.add(save_filename)
                        try:
                            received_at = parsedate_to_datetime(date_str).timestamp()
                        except (TypeError, ValueError, OverflowError):
                            received_at = 0
                        pending_attachments.append({
                            "filename": save_filename,
                            "original_filename": filename,
                            "payload": payload,
                            "rank": received_at,
                            "email": scanned_emails[uid_str],
                        })

            fubon_links = extract_fubon_statement_links(full_msg)
            scanned_emails[uid_str]["fubon_links"] = list(dict.fromkeys(
                previous_record.get("fubon_links", []) + fubon_links))
            scanned_emails[uid_str]["fubon_links_scanned"] = True
            
            if attachment_failed:
                scanned_emails[uid_str]["failed"] = True
                continue

        existing_hashes = {}
        if pending_attachments and getattr(self, "download_dir", None) and self.download_dir.exists():
            for existing_pdf in self.download_dir.glob("*.pdf"):
                try:
                    existing_hashes[hashlib.sha256(existing_pdf.read_bytes()).hexdigest()] = existing_pdf
                except OSError:
                    continue

        keep_attachments = latest_statement_flags(
            [item["original_filename"] for item in pending_attachments],
            [item["rank"] for item in pending_attachments],
        )
        for attachment, should_download in zip(pending_attachments, keep_attachments):
            if not should_download:
                print(f"  略過較舊帳單附件: {attachment['original_filename']}")
                continue
            payload_hash = hashlib.sha256(attachment["payload"]).hexdigest()
            if payload_hash in existing_hashes:
                duplicate_of = existing_hashes[payload_hash]
                print(f"  略過重複內容附件: {attachment['original_filename']}（與 {duplicate_of.name} 相同）")
                if str(duplicate_of) not in attachment["email"]["attachments"]:
                    attachment["email"]["attachments"].append(str(duplicate_of))
                continue
            save_path = self.download_dir / attachment["filename"]
            try:
                write_pdf_atomic(save_path, attachment["payload"])
            except Exception as exc:
                attachment["email"]["failed"] = True
                print(f"  附件驗證或儲存失敗，稍後重試: {save_path.name}: {exc}")
                continue
            existing_hashes[payload_hash] = save_path
            print(f"  已下載附件: {save_path.name}")
            if str(save_path) not in attachment["email"]["attachments"]:
                attachment["email"]["attachments"].append(str(save_path))
            downloaded_count += 1

        history_changed = False
        for uid_str, record in scanned_emails.items():
            if record.pop("failed"):
                continue
            record["attachment_selection_version"] = STATEMENT_SELECTION_VERSION
            self._set_history_record(folder_name, uid_str, record)
            history_changed = True
        if history_changed:
            self.save_history()
            
        print(f"[{folder_name}] 下載完成。本信件夾共下載 {downloaded_count} 個 PDF 帳單附件。")
        return downloaded_count

    def fetch_statements(self):
        """
        搜尋並下載符合條件的帳單 PDF 附件。
        會搜尋指定的信件夾（預設為 01_財務帳單），並同時搜尋備用信件夾（預設為 INBOX 收件夾）。
        """
        try:
            self.connect()
            mail_config = self.config.get("mail", {})
            primary_folder = mail_config.get("folder", "01_財務帳單")
            fallback_folder = mail_config.get("fallback_folder", "INBOX")

            print(f"=== 搜尋信件夾: '{primary_folder}' ===")
            downloaded = self._fetch_from_single_folder(primary_folder)

            # 同時搜尋備用信件夾（若具備切換信件夾能力且名稱不同）
            if hasattr(self.mail, "select") and fallback_folder and fallback_folder != primary_folder:
                print(f"=== 同時搜尋備用信件夾: '{fallback_folder}' ===")
                downloaded += self._fetch_from_single_folder(fallback_folder)

            print(f"所有信件夾處理完成。共下載 {downloaded} 個 PDF 帳單附件。")
            return downloaded
        finally:
            self.disconnect()

    def fetch_fubon_statement_links(self) -> list[str]:
        """Find Taipei Fubon action links in recent statement emails."""
        links = [
            link
            for record in self.history.values()
            if isinstance(record, dict)
            for link in record.get("fubon_links", [])
            if link not in record.get("fubon_downloaded_links", [])
        ]
        pending_items = [
            (history_key, history_key.split(":", 1)[1] if ":" in history_key else history_key,
             record.get("folder") or self.config.get("mail", {}).get("folder", "01_財務帳單"))
            for history_key, record in self.history.items()
            if not history_key.startswith("_uidvalidity")
            and isinstance(record, dict)
            and "台北富邦銀行" in record.get("subject", "")
            and "信用卡帳單" in record.get("subject", "")
            and not record.get("fubon_links_scanned", False)
        ]
        if not pending_items:
            return list(dict.fromkeys(links))

        try:
            self.connect()
            history_changed = False
            for history_key, uid, folder in pending_items:
                if getattr(self, "current_folder", None) != folder:
                    self.select_folder(folder)
                status, fetch_data = self.mail.uid("fetch", uid, "(RFC822)")
                if status != "OK":
                    continue
                raw_email = next((item[1] for item in fetch_data if isinstance(item, tuple)), None)
                if not raw_email:
                    continue
                message = email.message_from_bytes(raw_email)
                found_links = extract_fubon_statement_links(message)
                record = self.history.get(history_key)
                if not isinstance(record, dict):
                    continue
                record["fubon_links"] = found_links
                record["fubon_links_scanned"] = True
                links.extend(found_links)
                history_changed = True
            if history_changed:
                self.save_history()
            return list(dict.fromkeys(links))
        finally:
            self.disconnect()

    def mark_fubon_link_downloaded(self, link: str):
        changed = False
        for record in self.history.values():
            if not isinstance(record, dict) or link not in record.get("fubon_links", []):
                continue
            downloaded = record.setdefault("fubon_downloaded_links", [])
            if link not in downloaded:
                downloaded.append(link)
                changed = True
        if changed:
            self.save_history()

def should_save_attachment(filename: str, subject: str, sender: str, mail_config: dict) -> bool:
    if not filename.lower().endswith(".pdf"):
        return False

    source_text = f"{subject} {sender}".casefold()
    sender_domain = parseaddr(sender or "")[1].rpartition("@")[2].casefold()
    attachment_patterns = mail_config.get("bank_attachment_patterns", {})

    for bank_name, patterns in attachment_patterns.items():
        bank_key = bank_name.casefold()
        bank_domains = next((spec.domains for spec in BANK_SPECS.values()
                             if spec.name == bank_name), ())
        domain_matches = any(sender_domain == domain or sender_domain.endswith("." + domain)
                             for domain in bank_domains)
        if bank_key in source_text or bank_key.replace("銀行", "") in source_text or domain_matches:
            return any(fnmatch.fnmatchcase(filename.casefold(), pat.casefold()) for pat in patterns)

    return bool(mail_config.get("allow_unmatched_pdf_attachments", True))


def prune_history_records(history: dict, retention_days: int, *, now: float | None = None) -> list[str]:
    if retention_days <= 0:
        return []
    cutoff = (datetime.datetime.now().timestamp() if now is None else now) - retention_days * 86400
    removed = []
    for uid, record in list(history.items()):
        if uid.startswith("_uidvalidity") or not isinstance(record, dict) or not record.get("date"):
            continue
        try:
            received_at = parsedate_to_datetime(record["date"]).timestamp()
        except (TypeError, ValueError, OverflowError):
            continue
        if received_at < cutoff:
            del history[uid]
            removed.append(uid)
    return removed


def write_pdf_atomic(path: Path, payload: bytes) -> None:
    if not payload.startswith(b"%PDF"):
        raise ValueError("附件不是 PDF")
    reader = pypdf.PdfReader(io.BytesIO(payload))
    if not reader.is_encrypted and len(reader.pages) < 1:
        raise ValueError("PDF 沒有頁面")
    private_directory(path.parent)
    temp_path = None
    try:
        with tempfile.NamedTemporaryFile("wb", dir=path.parent,
                                         prefix=f".{path.name}.", suffix=".tmp",
                                         delete=False) as temp_file:
            temp_file.write(payload)
            temp_path = Path(temp_file.name)
        temp_path.replace(path)
        private_file(path)
    finally:
        if temp_path is not None:
            temp_path.unlink(missing_ok=True)

if __name__ == "__main__":
    fetcher = MailFetcher()
    try:
        fetcher.fetch_statements()
    except Exception as e:
        print(f"執行時發生錯誤: {e}")
