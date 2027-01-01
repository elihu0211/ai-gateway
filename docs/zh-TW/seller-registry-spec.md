# 賣方登記名規格書

給實作與審查這項功能的人：用單據上的統一編號查財政部稅籍資料，補上賣方的登記名稱。程式與排程已寫好，2027-01-01 在開發機用實際資料跑過；還沒部署。排程的配置見[維運](operations.md#排程)。

## 要解決什麼

賣方名稱印在標誌、抬頭或發票章上，位置不固定，只能靠版面猜，猜出來的一律要人覆核。統一編號則可以從 QR Code 解出、有檢查碼可驗，用它查官方資料不必猜版面。

登記名和印出來的名稱常常不同（品牌名、門市名），所以兩者都要給，不能互相覆蓋。

## 財政部與其他官方來源

2027-01-01 查閱。

| 來源 | 給什麼 | 條件 | 採用 |
| :--- | :--- | :--- | :--- |
| [全國營業(稅籍)登記資料集][bgm] | 統一編號、總機構統一編號、營業人名稱、地址、組織別、行業代號等；只含營業中 | 免費、[政府資料開放授權條款第 1 版][license]、每日更新、整包下載，不必申請 | **是** |
| [電子發票應用 API][einvoice] 的查詢發票表頭 | 依發票號碼回開立日期、賣方名稱、發票狀態 | 要向財政資訊中心申請 AppID；有[流量管制][limit]；發票號碼會送出本機 | 否 |
| [營業人應用 API][biz] 的「查詢該統一編號是否為營業人」 | 只回 `Y`／`N`，沒有名稱 | 要 AppID | 否 |
| [商工行政資料開放 API][gcis] | 公司與商業的登記資料 | 逐筆查詢；存取限制未查到 | 否 |

整包資料集是唯一不必申請、查詢時不把任何內容送出本機的來源，符合本服務「資料不離開這台機器」的做法。

電子發票應用 API 能查驗發票是否存在與作廢，屬於會計系統的[驗真工作](invoice-receipt.md#分工)。個人能否申請 AppID、現行規格版本，本次沒有從官方來源核實。

## 主流做法

| 服務 | 賣方名稱 |
| :--- | :--- |
| [Azure Document Intelligence][azure] | 一個 `VendorName`，另有 `VendorTaxId`；不比對主檔 |
| [AWS Textract AnalyzeExpense][textract] | 一個 `VENDOR_NAME`；不比對主檔 |
| [Rossum][rossum] | 兩個欄位：`sender_name` 是單據上讀到的名稱，`sender_match` 是對供應商主檔的比對結果 |

只做辨識的服務回讀到的名稱；接了主檔的服務**兩者分開保留**。本功能屬於後者。

## 回應欄位

`seller.name` 的意義不變（單據上印的），另加 `seller.registered_name`。只新增欄位，既有串接不用改。

```json
"seller": {
  "name": {"value": "虛構超商", "source": "text", "bbox": [148, 36, 308, 75], "review": true},
  "tax_id": {"value": "04595257", "source": "qr", "bbox": null, "review": false},
  "registered_name": {"value": "虛構商業股份有限公司", "source": "registry", "as_of": "2026-12-31"}
}
```

| 情況 | 行為 |
| :--- | :--- |
| 統編有效且查得到 | 給 `registered_name` |
| 統編缺少、檢查碼不符或要覆核 | 不查，給 `null`：錯的統編會配到別家公司 |
| 查不到（停歇業、境外、新設立） | 給 `null`，不加警告 |
| 沒有資料檔 | 給 `null`；擷取照常 |
| `name` | 一律是頁面讀到的值與它原本的覆核標記，不被登記名改寫 |

`as_of` 是資料檔的日期。會計系統做主檔比對時用 `tax_id` 當主鍵，名稱只用來顯示。

## 資料更新與排程

```mermaid
flowchart LR
    job["launchd：每天 06:30"] --> get["下載 BGMOPEN1.zip"]
    get --> check["檢查欄位與筆數"]
    check --> build["建 SQLite 暫存檔"]
    build --> swap["改名換上"]
    swap --> file["var/registry.db"]
    file --> ocr["OCR 服務依統編查詢"]
    check -->|不合格| keep["保留舊檔，記錄錯誤"]
```

| 項目 | 規定 |
| :--- | :--- |
| 排程 | `scripts/service.sh` 的定時工作，和 `backup`（03:30）、`update`（04:30）同一套；06:30 執行，晚於 2026-12-31 觀察到的發布時間（臺北時間 05:12） |
| 首次 | `scripts/service.sh install` 載入工作時就跑一次（`RunAtLoad`）；在背景執行，不擋安裝 |
| 下載 | 只連 `eip.fia.gov.tw`，HTTPS 驗證憑證；壓縮檔約 67 MB |
| 驗證 | 必要欄位齊全，筆數不少於上一版的九成；不合格就不換 |
| 換檔 | 同一個磁碟上建好再改名，查詢中的程序不受影響 |
| 保存 | 只存統一編號、營業人名稱與資料日期；地址、資本額等不存 |
| 過期 | 超過 7 天沒更新，`scripts/healthcheck.sh` 報警告 |
| 開關 | 不設；有資料檔就用 |
| 參數 | 時間、網址、門檻、重試與過期天數都在 `config/jobs.env`，隨[簽章版本套用](operations.md#配置) |

資料檔每天變、沒有固定雜湊，不能照模型的方式固定版本，所以用上表的欄位與筆數檢查代替。

## 模組

| 部分 | 放哪裡 | 做什麼 |
| :--- | :--- | :--- |
| 建表 | `scripts/registry.sh` 呼叫 `lib/aigw/registry.py` | 下載、檢查、建 SQLite |
| 查詢 | `lib/aigw/registry.py` | `name_of(tax_id)`，唯讀開檔 |
| 併入 | `services/ocr/jobs.py` | 把 `name_of` 交給擷取；`pipeline/invoices.py` 不自己讀檔 |

## 驗證

| # | 驗證 |
| :--- | :--- |
| V1 | 單元測試用虛構的小型 CSV：查得到、查不到、統編無效、沒有資料檔 |
| V2 | 壞掉的下載（欄位缺少、筆數大減）不會換掉舊檔 |
| V3 | 用實際資料量建表時間、檔案大小與查詢時間 |
| V4 | `commons-invoice` 題組：`name` 的分數不變；另量有效統編查得到登記名的比例 |

## 實際資料的結果

2027-01-01 在開發機下載當天的資料集。

| 項目 | 結果 |
| :--- | :--- |
| 建表 | 1,717,183 筆，SQLite 檔 70 MB |
| 查詢 | 1,000 次約 0.05 秒 |
| 來源沒變時再跑一次 | 不下載，0.05 秒 |
| `commons-invoice` 標準答案裡的賣方統編 | 44 個都通過檢查碼，查到 36 個（82%） |

查不到的 8 個沒有逐一查原因；資料集只含營業中的營業人。

分公司與門市查到的是分公司全名，例如印連鎖品牌的發票，查到的是「某某股份有限公司某某分公司」。小店查到的可能和招牌完全不同（招牌是連鎖品牌，登記名是加盟店自己的商號）。所以 `registered_name` 不能取代 `name`。

[bgm]: https://data.gov.tw/dataset/9400
[license]: https://data.gov.tw/license
[einvoice]: https://www.einvoice.nat.gov.tw/static/ptl/ein_upload/attachments/1693297176294_0.pdf
[limit]: https://www.einvoice.nat.gov.tw/static/ptl/ein_upload/download/5540.pdf
[biz]: https://www.einvoice.nat.gov.tw/static/ptl/ein_upload/download/17.pdf
[gcis]: https://data.gov.tw/dataset/22197
[azure]: https://github.com/Azure-Samples/document-intelligence-code-samples/blob/main/schema/2024-11-30-ga/invoice.md
[textract]: https://docs.aws.amazon.com/textract/latest/dg/invoices-receipts.html
[rossum]: https://knowledge-base.rossum.ai/docs/supplier-statement-reconciliation-schema-documentation.md
