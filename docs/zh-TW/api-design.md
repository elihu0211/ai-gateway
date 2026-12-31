# 對外 API 的設計決定

給要決定對外 API 走向的人。現行用法以[串接規格書](integration-spec.md)與 [API 介面規格](api-quickstart.md)為準。

## 現行設計

| 用途 | 端點 | 理由 |
| :--- | :--- | :--- |
| 讀影像與 PDF | `/v1/documents` | 只有一條路，上傳檔案即可；長短文件同一套流程。做法同 Azure Document Intelligence 與多家文件解析服務 |
| 已經用 OpenAI SDK 的程式 | `POST /v1/chat/completions` | 相容層，一次一張影像 |
| 去識別化 | `POST /v1/chat/completions`，`model` 是 `redact` | 金鑰、速率與用量由閘道套用 |

一般金鑰的文件 API 回應不含引擎名稱與模型版本，呼叫端不依賴任何一個模型，換模型不影響串接。

## 尚未決定

下面兩項要先各寫一份設計。

| 能力 | 要先解決 |
| :--- | :--- |
| 可搜尋的 PDF | 上傳時要求 `output=pdf`，完成後以 `format=pdf` 取回。原始檔在工作結束時就刪除，不能等取結果時才產生；這份 PDF 含原始頁面的影像，保存說明要跟著改 |
| 去識別化自己的 REST 入口 | 轉送路由要自己驗金鑰，也套不到速率限制與用量（[文件格式](document-format.md#尚未做)） |

另有 `document_annotation_format` 支援陣列（取品項清單）可以做。

## 已排定、尚未實作

- [發票與收據擷取](invoice-receipt.md)：固定欄位、QR Code 解碼、品項明細。

## 不做的事

| 不做 | 理由 |
| :--- | :--- |
| 收 `http(s)` 網址 | 伺服器會被指使去連內網 |
| 請求裡指定 webhook 網址 | 同樣的風險。由管理員登記 |
| 另一個同步讀檔端點 | 兩套入口就有兩套欄位、頁碼與錯誤行為 |
| [RFC 9457](https://www.rfc-editor.org/rfc/rfc9457) 的錯誤格式 | 查過的 AI 與 OCR 廠商都沒有用，SDK 也讀不懂 |
| `RateLimit` 標頭草案 | 語法還不穩定 |
| hOCR、ALTO、PAGE XML | 圖書館與檔案館才需要，等有人要再做 |
