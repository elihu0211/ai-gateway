# 發票與收據擷取

給要拿本服務接會計系統的人。端點見[文件 API](documents-api.md)：以 `format=document.v1` 取回的結果帶 `invoices`。

## 分工

本服務負責**讀出單據上寫了什麼，並指出哪裡不可信**。入帳的判斷留在會計系統。

| 本服務 | 會計系統 |
| :--- | :--- |
| 讀發票、收據的表頭、金額與品項 | 重複發票比對 |
| 單據內部的核對：金額加總、統一編號檢查碼 | 與採購單、驗收單的三方比對 |
| 標示要人覆核的欄位 | 會計科目、部門與專案歸屬 |
| 回報每個值的來源 | 營業稅申報、付款、簽核流程 |

## 何時出現

讀到符合電子發票格式的 QR Code，或頁面同時有單據名稱（統一發票、電子發票證明聯、收據）與總額標籤時，`document.v1` 多一個 `invoices` 陣列。**不加開關，也不用給 schema**；其他文件的回應不變。

- 一頁上的每張單據各一項；跨頁的單據不合併。
- `/v1/ocr` 與文件 API 的 `format=document.v1` 相同。
- 沒有逐行結果的讀法（完整模型、`kv`）不產生 `invoices`。

## 回應

```json
{
  "page": 1,
  "kind": "tw_einvoice",
  "number": {"value": "AB11223344", "source": "qr", "bbox": [97, 224, 358, 258], "review": false},
  "date": {"value": "2026-12-01", "source": "qr", "bbox": null, "review": false},
  "seller": {"name": {"value": "虛構文具行", "source": "text", "bbox": [148, 36, 308, 75], "review": false},
             "tax_id": {"value": "04595257", "source": "qr", "bbox": null, "review": false},
             "registered_name": {"value": "虛構商業股份有限公司", "source": "registry", "as_of": "2026-12-31"}},
  "buyer": {"name": null, "tax_id": null},
  "net_amount": null,
  "tax_amount": null,
  "total_amount": {"value": 154, "source": "qr", "bbox": [325, 308, 428, 331], "review": false},
  "items": [{"description": "原子筆", "quantity": 2, "unit_price": 30, "amount": 60, "source": "text", "review": false}],
  "warnings": []
}
```

| 規則 | 內容 |
| :--- | :--- |
| `kind` | `tw_einvoice`、`tw_uniform_invoice`（三聯式與二聯式）、`receipt` |
| 值 | 金額是數字，日期是西元 `YYYY-MM-DD`；沒有的給 `null`，不推論 |
| `source` | `qr` 或 `text` |
| 兩個來源不一致 | 取 `qr` 的值，設 `review`，加警告 `qr_text_differ` |
| 統一編號檢查碼不符 | 保留讀到的值，設 `review`，加警告 `tax_id_invalid` |
| 金額核對 | 未稅加稅額、品項加總、中文大寫與總額不符時，沿用現有的[核對警告](document-format.md#核對的警告)的代碼 |
| 條碼記不下全部品項 | 頁面上讀到的品項少於總筆數時加警告 `items_incomplete` |
| 位置 | `bbox` 是原圖座標；值來自條碼而頁面文字沒有時，是條碼的框 |
| 條碼原文 | 不回傳：營業人自行使用區與加密驗證資訊不屬於欄位 |

## 處理流程

```mermaid
flowchart LR
    page["原始解析度頁面"] --> qr["QR Code 解碼"]
    page --> ocr["現有辨識<br/>行、框、表格"]
    qr --> extract["欄位與品項擷取<br/>固定規則"]
    ocr --> extract
    extract --> check["核對與標示覆核"]
    check --> out["document.v1 invoices"]
```

| 部分 | 做法 |
| :--- | :--- |
| QR Code | [zxing-cpp](https://github.com/zxing-cpp/zxing-cpp)，在攤平與縮圖之前讀原始頁面；條碼原文不存進頁面結果 |
| 欄位 | 依標籤與相對位置的固定規則，不用語言模型 |
| 品項 | 品名、數量、單價、金額欄位下的各列，沿用金額核對的找法；沒有表格時，只有條碼筆數等於總筆數才用條碼的品項 |
| 程式位置 | 擷取與核對是 `services/ocr/src/pipeline/invoices/` 的純函式（見[模板與插件](#模板與插件)），結果隨頁面存下，`lib/aigw/document.py` 併成 `invoices` |

解碼器的選擇依 2027-01-01 在開發機上的比較：虛構發票的 16 張合成影像（UTF-8 與 Big5、四種大小、清晰與模擬拍攝）。

| 解碼器 | 左側條碼位元組完全相同 | 備註 |
| :--- | ---: | :--- |
| zxing-cpp | 12／16 | Python 套件，直接給位元組 |
| Apple Vision | 12／16 | 另需 Swift 輔助程式；Big5 的字串是亂碼，要自己解 QR 位元流 |
| OpenCV | 4／16 | |

zxing-cpp 與 Apple Vision 沒讀到的是同樣 4 張：最小兩種尺寸的模擬拍攝。真實照片與熱感紙尚未量。

## 模板與插件

單據種類、標籤、版面比例，以及各欄位依序用哪些做法，都寫在 [`services/ocr/config/invoices.yaml`](../../services/ocr/config/invoices.yaml)。

| 要改的事 | 改哪裡 |
| :--- | :--- |
| 新的標籤寫法、版面比例、單據種類 | 只改模板 |
| 某類單據多一組例外（例如收銀機） | 模板的 `variants`：只寫要蓋過的鍵 |
| 新的判讀做法 | `pipeline/invoices/strategies/` 寫一個函式並以名稱登記，再由模板取用 |

- 模板用 pydantic 驗證，打錯的鍵、沒登記的做法、壞掉的規則在載入時就報錯。
- QR Code 的位元組格式與統一編號檢查碼由官方規格固定，留在程式裡。
- 模板放在 `services/ocr/` 之下，改它一樣要過發版的品質關卡。

### 沒有採用的套件

| 套件 | 不採用的原因 |
| :--- | :--- |
| [invoice2data](https://pypi.org/project/invoice2data) | 以供應商為單位的文字正規式模板；查到的文件沒有框座標，本服務每個欄位要回框、來源與覆核標記，也要讀 QR Code |
| [python-stdnum](https://arthurdejong.org/python-stdnum/) 的 `tw.ubn` | 2.2 版仍要求總和被 10 整除，會拒絕現行被 5 整除的統一編號 |
| [pluggy](https://pluggy.readthedocs.io/)、entry points | 用於跨套件發現或掛鉤呼叫；這裡的做法都在同一個服務內、由模板點名，一個登記表就夠 |

## 目前的限制

| 項目 | 限制 |
| :--- | :--- |
| 正確率 | 自製的虛構版面只表示規則符合這些版面。公開的真實照片（題庫 `commons-invoice`，55 題幾乎同一位上傳者、沒有保留不看的測試集）欄位正確約七成半，缺漏多在收銀機發票與舊式紙本電子發票；**手開單據未量** |
| 收銀機發票 | 收銀機統一發票與紙本電子發票讀不到「總計」時，用「小計」「金額」「實收」代替並標記覆核；連這些也沒有，只要認得字軌號碼仍回傳單據，`total_amount` 為 `null`。它們的「小計」不當未稅金額 |
| QR Code | 小尺寸的模擬拍攝讀不出來時，改用文字 |
| 三聯式的賣方 | 只印在發票章裡時給 `null` |
| 品項 | 認得有欄標題的表格、「單價 x 數量」的明細，與金額帶課稅別（`TX`、`T`）的收銀機明細。只憑版面位置認出的賣方名稱一律標記覆核。電子發票取最上面那個「電子發票證明聯」標題的上一行，標誌在一個辨識器只讀出一個字時改用另一個的讀法；讀到的可能是品牌名，不是登記的營業人名稱；統編可信時另在 `seller.registered_name` 給[財政部稅籍登記名](seller-registry-spec.md) |
| 自訂欄位 | `document_annotation_format` 不收陣列，見[取回表單欄位](api.md#取回表單欄位) |

## 主流服務提供什麼

[Azure Document Intelligence 的發票模型][azure]與 [Amazon Textract AnalyzeExpense][textract] 都是固定欄位、不必自己寫 schema（2026-12 查）。

| 類別 | 兩家共有的欄位 | 本服務 |
| :--- | :--- | :--- |
| 單據 | 號碼、日期、到期日、採購單號、付款條件 | 號碼、日期 |
| 雙方 | 賣方與買方的名稱、地址、稅籍編號 | 名稱、統一編號 |
| 金額 | 未稅、稅額、折扣、總額、應付 | 未稅、稅額、總額 |
| 品項 | 品名、數量、單價、金額、品號 | 品名、數量、單價、金額 |
| 位置與信心 | 每個欄位的框與信心值 | 框與覆核標記 |

[azure]: https://github.com/Azure-Samples/document-intelligence-code-samples/blob/main/schema/2024-11-30-ga/invoice.md
[textract]: https://docs.aws.amazon.com/textract/latest/dg/invoices-receipts.html

## 臺灣單據可以確定解出的部分

### 電子發票證明聯的 QR Code

依財政部[電子發票證明聯一維及二維條碼規格說明][qr] 1.9 版。左方條碼的前 77 碼是固定寬度：

| 順序 | 欄位 | 寬度 | 寫法 |
| ---: | :--- | ---: | :--- |
| 1 | 發票字軌號碼 | 10 | |
| 2 | 開立日期 | 7 | 民國年 3 碼、月 2 碼、日 2 碼 |
| 3 | 隨機碼 | 4 | B2B 發票為 4 個空白 |
| 4 | 銷售額（未稅） | 8 | 十六進位。買方非營業人且系統無法分離稅額時為 `00000000` |
| 5 | 總計額（含稅） | 8 | 十六進位 |
| 6 | 買方統一編號 | 8 | 一般消費者為 `00000000` |
| 7 | 賣方統一編號 | 8 | |
| 8 | 加密驗證資訊 | 24 | AES 後 Base64 |

其後以 `:` 分隔：營業人自行使用區、條碼內記載的品目筆數、交易品目總筆數、中文編碼參數（0 Big5、1 UTF-8、2 Base64），接著逐項為品名、數量、單價。放不下的接在右方條碼，以 `**` 開頭。

[qr]: https://www.einvoice.nat.gov.tw/static/ptl/ein_upload/download/20.pdf

這對設計的意義：

- 號碼、日期、金額、雙方統編可以**解碼取得，沒有辨識錯字**。
- 條碼記載的品目筆數可能少於總筆數，**品項不能只靠條碼**，仍要讀表格。
- 加密驗證資訊用賣方自己的金鑰，本服務**不能驗證發票真偽**，解出的值只代表「條碼上這樣寫」。
- 境外電商發票的欄位配置不同，要另外處理。

### 統一編號檢查碼

依財政部財政資訊中心[營利事業統一編號檢查碼邏輯修正說明][ban]：

1. 8 碼依序乘以 `1 2 1 2 1 2 4 1`。
2. 每個乘積的十位與個位相加，再全部加總。
3. 總和能被 5 整除即符合。
4. 第 7 碼是 7 時，該位的和（10）取 1 或 0 都可以，任一種符合即可。

[ban]: https://www.fia.gov.tw/singlehtml/3?cntId=c4d9cff38c8642ef8872774ee9987283

檢查碼只能抓出讀錯，抓不出號碼屬於別家公司。

