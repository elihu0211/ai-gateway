"""從發票與收據讀出固定欄位與品項。只用規則與標準函式庫，不用模型。

兩個來源：電子發票證明聯左右兩個 QR Code 的位元組（財政部《電子發票證明聯一維及二維條碼規格說明》1.9 版），與辨識出的行。
兩者都有而不一致時取條碼的值並標記覆核。沒有的值給 None，不推論。條碼原文不回傳：營業人自行使用區與加密驗證資訊不是欄位。

分工：config/invoices.yaml 宣告單據種類、標籤、版面比例與各欄位依序用哪些做法；strategies/ 是登記成插件的做法；
einvoice.py 解條碼（格式由規格固定，不是設定）；page.py 依模板組裝。
"""
from pipeline.invoices.einvoice import Code, Einvoice, Item, parse_codes
from pipeline.invoices.page import Registered, looks_like, of_page, valid_tax_id
from pipeline.invoices.template import Template, load

__all__ = ["Code", "Einvoice", "Item", "Registered", "Template", "load", "looks_like", "of_page", "parse_codes",
           "valid_tax_id"]
