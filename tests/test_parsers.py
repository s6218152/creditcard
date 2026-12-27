import pytest
from parsers.general import GeneralParser
from parsers.fubon import FubonParser
from parsers.ctbc import CtbcParser
from parsers.dbs import DbsParser
from parsers.shanghai import ShanghaiParser
from parsers.cathay import CathayParser
from parsers.first_bank import FirstBankParser
from parsers.esun import EsunParser
from parsers.sinopac import SinopacParser
from parsers.skbank import SkbankParser
from parsers.feib import FeibParser
from parsers.ubot import UbotParser
from parsers.chb import ChbParser

def test_parse_amount():
    parser = GeneralParser()
    assert parser.parse_amount("12,345") == 12345
    assert parser.parse_amount("$1,200.50") == 1200.50
    assert parser.parse_amount("NT$ -500") == -500
    assert parser.parse_amount("abc") == 0

def test_parse_total_amount():
    parser = GeneralParser()
    
    # 測試中文格式一
    text_zh1 = "本期應繳總金額：$15,680\n隨便其他文字"
    assert parser.parse(text_zh1)["total_amount"] == 15680
    
    # 測試中文格式二
    text_zh2 = "應繳金額 5,230\n本期應繳總金額 0"
    # 一般會抓到非 0 的金額或者是第一個匹配項目
    assert parser.parse(text_zh2)["total_amount"] == 5230

    # 測試英文格式
    text_en = "Statement Date: 2026/07/01\nTotal Amount Due: $10,500.50"
    assert parser.parse(text_en)["total_amount"] == 10500.50

def test_parse_total_amount_no_payment_due():
    parser = GeneralParser()
    text = "本期應繳總額 無須繳款\n本期最低應繳金額 NT$ 200,000"
    assert parser.parse(text)["total_amount"] == 0

def test_parse_transaction_details():
    parser = GeneralParser()
    
    text = """
    卡片明細
    消費日 入帳日 消費說明 金額
    07/08 07/09 蝦皮購物-台北市 1,200
    07/10 07/11 麥當勞餐廳 150
    07/12 07/12 國泰世華銀行 100
    客服專線：0800-818-001 (應被過濾)
    說明：此帳款已經入帳
    """
    
    res = parser.parse(text)
    details = res["details"]
    
    # 預期抓到三筆：蝦皮、麥當勞與國泰世華銀行 (客服專線與說明應被過濾或不匹配)
    assert len(details) == 3
    
    assert details[0]["date"] == "07/08"
    assert details[0]["post_date"] == "07/09"
    assert details[0]["description"] == "蝦皮購物-台北市"
    assert details[0]["amount"] == 1200
    
    assert details[1]["date"] == "07/10"
    assert details[1]["post_date"] == "07/11"
    assert details[1]["description"] == "麥當勞餐廳"
    assert details[1]["amount"] == 150

    assert details[2]["date"] == "07/12"
    assert details[2]["post_date"] == "07/12"
    assert details[2]["description"] == "國泰世華銀行"
    assert details[2]["amount"] == 100

def test_parse_transaction_details_single_date():
    parser = GeneralParser()
    
    text = """
    交易明細
    07/08 蘋果在線商店 32,900
    07/09 台灣電力公司 1,850
    說明：此帳款
    """
    
    res = parser.parse(text)
    details = res["details"]
    
    assert len(details) == 2
    
    assert details[0]["date"] == "07/08"
    assert details[0]["post_date"] == ""
    assert details[0]["description"] == "蘋果在線商店"
    assert details[0]["amount"] == 32900
    
    assert details[1]["date"] == "07/09"
    assert details[1]["post_date"] == ""
    assert details[1]["description"] == "台灣電力公司"
    assert details[1]["amount"] == 1850


@pytest.mark.parametrize("dates,post_date", [
    ("09/01 09/03", "09/03"),
    ("09/01", ""),
])
@pytest.mark.parametrize("merchant", ["PChome 24h購物", "商店 7 ELEVEN", "商城 2026 活動"])
def test_transaction_amount_comes_from_final_column(dates, post_date, merchant):
    result = GeneralParser().parse(f"消費明細\n{dates} {merchant} NT$ -1,234.50")

    assert result["details"] == [{
        "date": "09/01", "post_date": post_date,
        "description": merchant, "amount": -1234.50,
    }]

def test_parse_due_date():
    parser = GeneralParser()
    text = "繳款截止日：2026/08/20\n本期應繳總金額：$5,000"
    assert parser.parse(text)["due_date"] == "2026/08/20"


def test_parse_due_date_with_roc_year():
    parser = GeneralParser()
    text = "繳款截止日 115/10/12\n本期應繳總金額：$3,159"
    assert parser.parse(text)["due_date"] == "115/10/12"


def test_parse_ctbc_payment_summary_with_unreadable_labels():
    # The labels in the CTBC PDF's embedded font are not extractable, but the
    # payment summary preserves this sequence and the numbers.
    text = """
    115/09
    115/10/10
    / 60,000/ 60,000
    ( ) 5,770 7.7%
    1,000 ( )
    """
    result = CtbcParser().parse(text)
    assert result["due_date"] == "115/10/10"
    assert result["total_amount"] == 5770
    assert result["total_amount_found"] is True


def test_parse_dbs_payment_slip_overrides_explanatory_amount():
    text = """
    應繳納總金額為新台幣6,524元
    繳交截止日：2026年09月14日
    應繳總金額
    6,343
    最低應繳金額
    """
    result = DbsParser().parse(text)
    assert result["due_date"] == "2026/09/14"
    assert result["total_amount"] == 6343
    assert result["total_amount_found"] is True


def test_parse_shanghai_payment_slip_overrides_explanatory_zero():
    text = """
    應繳納總金額為新台幣為0元
    115/09/23
    S85541****
    林睿弘
    $68
    $68
    □繳交應繳總額
    """
    result = ShanghaiParser().parse(text)
    assert result["due_date"] == "115/09/23"
    assert result["total_amount"] == 68
    assert result["total_amount_found"] is True


def test_parse_cathay_no_payment_required():
    text = """
    本期應繳總額 0
    無須繳款
    手續費 NT$100
    """
    result = CathayParser().parse(text)
    assert result["due_date"] == "無須繳款"
    assert result["total_amount"] == 0
    assert result["total_amount_found"] is True


def test_cathay_payment_summary_overrides_revolving_credit_explanation():
    text = '''115/10/18
115/11/06
41,234
4,000
正卡本期消費 41,234
本期應繳總額 41,234
最低應繳金額，繳清本期帳款所需期間為20期，應繳納總金額為30,000元。
□ 新臺幣應繳總額
因便利商店代收金額以2萬元為限，此項目恕無法使用便利商店繳款。
□ 新臺幣最低應繳
$4,000元
115/11/06
測試用戶
41,234
4,000'''
    result = CathayParser().parse(text)
    assert result['total_amount'] == 41234
    assert result['total_amount_found'] is True
    assert result['due_date'] == '115/11/06'


def test_cathay_explanatory_numbers_are_not_bill_amounts():
    result = CathayParser().parse('最低應繳金額，繳清本期帳款所需期間為20期，應繳納總金額為30,000元。')
    assert result['total_amount_found'] is False


def test_cathay_positive_summary_is_not_zeroed_by_unrelated_no_payment_text():
    result = CathayParser().parse('本期應繳總額 4,321\n繳款截止日：115/11/06\n若折抵足額則無須繳款。')
    assert result['total_amount'] == 4321
    assert result['due_date'] == '115/11/06'


def test_cathay_conflicting_summary_amounts_require_review():
    result = CathayParser().parse('本期應繳總額 4,321\n本期應繳總額 5,432')
    assert result['total_amount_found'] is False


def test_cathay_invalid_payment_date_is_not_accepted():
    result = CathayParser().parse('本期應繳總額 4,321\n繳款截止日：115/02/30')
    assert result['due_date'] == ''


def test_parse_first_bank_no_payment_required_with_due_date():
    text = """
    115/09/18
    本期應繳總額 您已辦妥自動扣繳 無須繳款
    應繳總額：-50
    """
    result = FirstBankParser().parse(text)
    assert result["due_date"] == "115/09/18"
    assert result["total_amount"] == 0
    assert result["total_amount_found"] is True


def test_parse_esun_statement_summary_overrides_notice_amount():
    text = """
    紙本帳單當期臺幣應繳總金額為「1,500元（含）以下」
    2,100 元
    115/10/13
    本期應繳總金額： TWD 2,100
    """
    result = EsunParser().parse(text)
    assert result["due_date"] == "115/10/13"
    assert result["total_amount"] == 2100
    assert result["total_amount_found"] is True


def test_parse_sinopac_payment_summary_overrides_repayment_illustration():
    text = """
    您的繳款截止日2026/10/13
    您的預定扣款金額 13,954 元將於2026/10/13透過永豐銀行帳號自動扣款
    應繳納總金額為臺幣14,853元，以上僅供參考
    """
    result = SinopacParser().parse(text)
    assert result["due_date"] == "2026/10/13"
    assert result["total_amount"] == 13954
    assert result["total_amount_found"] is True


def test_parse_skbank_spaced_payment_summary():
    text = """
    ○繳 款 截 止 日 115/09/30
    ○本 期 應 繳 總 金 額 2,000
    """
    result = SkbankParser().parse(text)
    assert result["due_date"] == "115/09/30"
    assert result["total_amount"] == 2000
    assert result["total_amount_found"] is True


def test_parse_feib_payment_slip_with_unicode_glyph_names():
    text = """
    /UNIC0031/UNIC0031/UNIC0035/UNIC002F/UNIC0031/UNIC0030/UNIC002F/UNIC0031/UNIC0033
    /UNIC0035/UNIC002C/UNIC0036/UNIC0030/UNIC0039
    """
    result = FeibParser().parse(text)
    assert result["due_date"] == "115/10/13"
    assert result["total_amount"] == 5609
    assert result["total_amount_found"] is True


def test_parse_ubot_payment_slip():
    text = """
    115/09/21
    40
    40
    □應繳總金額
    """
    result = UbotParser().parse(text)
    assert result["due_date"] == "115/09/21"
    assert result["total_amount"] == 40
    assert result["total_amount_found"] is True


def test_parse_chb_payment_summary_with_legacy_glyphs():
    text = """帳單資訊
結帳日 繳款截止日
請於繳款截止日前一日將款項存入。2026/09/30 2026/10/19
本期應繳總額 最低應繳金額 本期現金回饋 本月循環利率
= 6,437 1,048 0 4.26%
消費明細
09/03 09/04 商店 6,483
"""
    result = ChbParser().parse(text)
    assert result["due_date"] == "2026/10/19"
    assert result["total_amount"] == 6437
    assert result["total_amount_found"] is True
def test_fubon_parser_extracts_negative_balance_and_transactions():
    text = """本期應繳總額 -19,529元
年度累計利息/費用帳單結帳日國內預借現金額度 循環信用利率 帳單分期利率繳款截止日帳單年月 信用額度
42,000 115/09/26 無需繳款 6.46% ---% 0/25
115/09/14 自動扣繳 115/09/15 -28,153
115/09/02 代扣繳Costco續期會員年費 115/09/02 TWD 1,349
115/09/06 好市多新竹店                (退貨) 115/09/07 TWD -1,636
"""

    parser = FubonParser()
    result = parser.parse(text)

    assert result["total_amount"] == -19529
    assert result["total_amount_found"] is True
    assert result["due_date"] == "無需繳款"
    assert result["details"] == [
        {
            "date": "115/09/14",
            "post_date": "115/09/15",
            "description": "自動扣繳",
            "amount": -28153,
        },
        {
            "date": "115/09/02",
            "post_date": "115/09/02",
            "description": "代扣繳Costco續期會員年費",
            "amount": 1349,
        },
        {
            "date": "115/09/06",
            "post_date": "115/09/07",
            "description": "好市多新竹店                (退貨)",
            "amount": -1636,
        },
    ]
    assert parser.validation_errors(result, text) == []


def test_esun_accepts_gregorian_due_date_before_closing_date():
    text = "1,825 元\n2027/11/15\n1,000 元\n2027/10/28\n本期應繳總金額： TWD 1,825"
    assert EsunParser().parse(text)["due_date"] == "2027/11/15"


def test_hncb_parses_zero_total_and_no_payment_required():
    from parsers.hncb import HncbParser
    text = (
        "11 月份信用卡電子帳單115年\n"
        "無須繳款\n"
        "115/11/23 16,261 上期應繳總額：\n"
        "0 本期應繳總額：\n"
    )
    result = HncbParser().parse(text)
    assert result["total_amount"] == 0
    assert result["total_amount_found"] is True
    assert result["due_date"] == "無須繳款"


def test_first_bank_parses_due_date_before_non_zero_total():
    from parsers.first_bank import FirstBankParser
    text = (
        "115/12/03\n"
        "115/12/18\n"
        "本期應繳總額 您已辦妥自動扣繳 49\n"
        "最低應繳金額 49\n"
    )
    result = FirstBankParser().parse(text)
    assert result["total_amount"] == 49
    assert result["total_amount_found"] is True
    assert result["due_date"] == "115/12/18"


def test_sinopac_parses_zero_amount_no_payment_required():
    from parsers.sinopac import SinopacParser
    from statement_report import statement_identity
    text = (
        "2026年11月     信用卡電子帳單\n"
        "您的結帳日2026/11/26        您的繳款截止日臺幣金額無需繳款\n"
        "您的預定扣款金額 0 元將於2026/12/11透過 永豐銀行帳號自動扣款\n"
    )
    result = SinopacParser().parse(text)
    assert result["total_amount"] == 0
    assert result["total_amount_found"] is True
    assert result["due_date"] == "無須繳款"
    identity = statement_identity(text, "永豐銀行", "2844_永豐銀行信用卡帳單.pdf")
    assert identity["statement_period"] == "2026-11"


def test_dbs_and_feib_statement_periods_detected():
    from statement_filter import _period_and_group
    from statement_report import statement_identity
    dbs_identity = statement_identity("  2026年11月信用卡帳單\n", "星展", "CBGCC-DAILYSTMT_123.pdf")
    assert dbs_identity["statement_period"] == "2026-11"
    assert _period_and_group("2846_Sat_28_Nov_2026_1604_202611cycle-statement.pdf") == ((2026, 11), "{period}cycle-statement.pdf")
