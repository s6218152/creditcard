import re

from parsers.base import BaseParser
from parsers.general import GeneralParser


class HncbParser(BaseParser):
    """Parser for Hua Nan Bank (CREDITA) credit-card statements."""

    _amount_before_label = re.compile(r"(?m)^\s*(-?[\d,]+)\s+本期應繳總額[：:]")
    _amount_after_label = re.compile(r"本期應繳總額[：:]\s*(-?[\d,]+)")

    def parse(self, text: str) -> dict:
        generic = GeneralParser().parse(text)
        result = {
            "total_amount": generic["total_amount"],
            "total_amount_found": generic["total_amount_found"],
            "details": generic["details"],
            "due_date": generic["due_date"],
        }
        amount_match = self._amount_before_label.search(text) or self._amount_after_label.search(text)
        if amount_match:
            result["total_amount"] = int(amount_match.group(1).replace(",", ""))
            result["total_amount_found"] = True
        if not result["due_date"] and "無須繳款" in text and result["total_amount_found"] and result["total_amount"] == 0:
            result["due_date"] = "無須繳款"
        return result
