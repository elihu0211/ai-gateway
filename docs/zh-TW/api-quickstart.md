# API 介面規格

本文件規定文件辨識與個資遮蔽服務的 HTTP 介面。文中「必須」為強制要求，「得」為可選行為。範例使用的主機名稱 `ai.example.com` 與金鑰皆為示意值。

## 通訊協定

| 項目 | 規定 |
| :--- | :--- |
| 傳輸協定 | HTTPS（HTTP/1.1） |
| 基底位址 | `https://ai.example.com`，實際位址由服務提供者給定 |
| 字元編碼 | UTF-8 |
| 請求主體 | 文件上傳必須使用 `multipart/form-data`；個資遮蔽必須使用 `application/json` |
| 回應主體 | `application/json`；另依端點回傳 `text/plain`、`text/markdown` 或 `text/event-stream` |
| 時間欄位 | Unix 時間（秒） |

用戶端必須忽略回應中本文件未列出的欄位。

## 認證

每個請求必須以 Bearer Token 攜帶 API 金鑰：

```http
Authorization: Bearer <API 金鑰>
```

金鑰由服務提供者核發，遺失時必須重新申請。金鑰僅得保存於伺服器端，不得置入網頁或行動應用程式。金鑰缺漏或無效時回傳 `401`；金鑰不得執行該操作時回傳 `403`。

文件僅上傳者的金鑰（或同一使用者的金鑰）得存取；其他金鑰查詢時回傳 `404`。

## 訊息標頭

### 請求標頭

| 標頭 | 必要性 | 規定 |
| :--- | :--- | :--- |
| `Authorization` | 必須 | `Bearer <API 金鑰>` |
| `Content-Type` | 有主體時必須 | 依[通訊協定](#通訊協定) |
| `Idempotency-Key` | 得 | 僅用於文件上傳；1 至 255 字元的唯一字串 |

### 回應標頭

| 標頭 | 出現時機 | 內容 |
| :--- | :--- | :--- |
| `Location` | 上傳成功 | 文件資源的路徑 |
| `Retry-After` | 文件尚未完成，或可重試的錯誤 | 下次請求前必須等待的秒數 |
| `Idempotent-Replayed` | 重送的上傳命中既有文件 | `true` |
| `x-request-id` | 多數回應 | 請求識別碼，回報問題時引用 |

## 資源與端點

| 方法 | 路徑 | 功能 | 成功狀態碼 |
| :--- | :--- | :--- | :--- |
| `POST` | `/v1/documents` | 上傳文件並建立辨識工作 | `202` |
| `GET` | `/v1/documents` | 列出文件 | `200` |
| `GET` | `/v1/documents/{id}` | 查詢狀態 | `200` |
| `GET` | `/v1/documents/{id}/events` | 訂閱進度事件 | `200` |
| `GET` | `/v1/documents/{id}/result` | 取得辨識結果 | `200` |
| `DELETE` | `/v1/documents/{id}` | 取消並刪除文件 | `200` |
| `GET` | `/v1/documents/{id}/deletion-record` | 取得刪除紀錄 | `200` |
| `POST` | `/v1/chat/completions` | 個資遮蔽 | `200` |

文件辨識為非同步作業：上傳後回傳文件識別碼，用戶端以查詢、事件訂閱或通知得知完成，再取得結果。影像與 PDF 適用同一流程，頁數多寡不影響呼叫方式。連線中斷不影響已受理的工作。

## 請求欄位

### 上傳文件

`POST /v1/documents` 僅要求 `file`；辨識方式由服務依內容決定。

```http
POST /v1/documents HTTP/1.1
Host: ai.example.com
Authorization: Bearer <API 金鑰>
Idempotency-Key: order-1001
Content-Type: multipart/form-data; boundary=BOUNDARY

--BOUNDARY
Content-Disposition: form-data; name="file"; filename="scan.pdf"
Content-Type: application/pdf

<檔案內容>
--BOUNDARY--
```

```bash
curl https://ai.example.com/v1/documents -H "Authorization: Bearer $API_KEY" -H "Idempotency-Key: order-1001" -F file=@scan.pdf
```

| 欄位 | 必要性 | 規定 |
| :--- | :--- | :--- |
| `file` | 必須 | PDF（不得加密）、PNG、JPEG、TIFF、WebP、BMP 或 HEIC；格式依內容判定 |
| `pages` | 得 | 僅辨識指定頁，頁碼自 1 起，例如 `1-3,5`；省略時辨識全部 |
| `metadata` | 得 | 字串值的 JSON 物件，隨文件與通知原樣回傳；至多 16 組，鍵至多 64 字元，值至多 512 字元 |
| `document_annotation_format` | 得 | 指定擷取欄位的 JSON Schema，至多 65,536 字元 |
| `stamp_fields` | 得 | 應蓋紅色或藍色印章的欄位標籤；得重複給定或以逗號分隔 |
| `redact_entities` | 得 | 回報位置的[個資類型](#個資類型)；得重複給定或以逗號分隔。僅回報位置，不塗改檔案 |

後三項的結果僅出現於 `format=document.v1`。

### 清單查詢

| 參數 | 預設值 | 規定 |
| :--- | :--- | :--- |
| `limit` | `20` | 1 至 100 |
| `after` | 無 | 前一頁回應的 `last_id` |
| `order` | `desc` | `desc` 或 `asc`，依上傳時間 |
| `status` | 無 | 僅列出指定狀態 |

### 取得結果

| 參數 | 預設值 | 回傳內容 |
| :--- | :--- | :--- |
| `format=json` | 是 | 逐頁結果與覆核清單 |
| `format=text` | 否 | 純文字，頁與頁之間以換頁字元（U+000C）分隔 |
| `format=markdown` | 否 | Markdown |
| `format=document.v1` | 否 | 版面、欄位、印章與個資位置的結構化文件 |

### 個資遮蔽

`POST /v1/chat/completions` 一次處理一份影像或 PDF，以 base64 data URI 內嵌；服務不得也不會擷取外部網址。此端點為同步作業。

```json
{
  "model": "redact",
  "messages": [{"role": "user", "content": [
    {"type": "image_url", "image_url": {"url": "data:image/png;base64,<內容>"}}
  ]}]
}
```

| 欄位 | 必要性 | 規定 |
| :--- | :--- | :--- |
| `model` | 必須 | 固定值 `"redact"` |
| `messages` | 必須 | 恰含一個 `image_url`；PDF 使用 `data:application/pdf;base64,` |
| `entities` | 得 | 要遮蔽的[個資類型](#個資類型)陣列；省略時全部，`[]` 表示不尋找文字個資 |
| `visual` | 得 | 另行遮蔽的非文字內容：`seal`、`image`、`red_seal`、`faces`、`barcodes`；預設無 |
| `fill` | 得 | `black`（預設）、`#RRGGBB` 或 `background`（仿周圍紙張） |
| `dry_run` | 得 | `true` 時僅回報位置，不回傳檔案 |

影像格式限 PNG、JPEG、TIFF、WebP、BMP。

### 個資類型

| 值 | 類型 | 值 | 類型 |
| :--- | :--- | :--- | :--- |
| `tw_id` | 身分證字號 | `passport` | 護照號碼 |
| `arc` | 居留證號 | `health_card` | 健保卡號 |
| `phone` | 電話號碼 | `account` | 帳號 |
| `email` | 電子郵件地址 | `name` | 姓名 |
| `card` | 支付卡號 | `address` | 地址 |

## 回應格式

### 文件物件

```json
{
  "id": "<文件識別碼>",
  "object": "document",
  "status": "processing",
  "task": "text",
  "filename": "scan.pdf",
  "bytes": 482113,
  "metadata": {},
  "pages": {"total": 3, "completed": 1, "failed": 0},
  "review_lines": 0,
  "error": null,
  "created_at": 1798675200,
  "updated_at": 1798675204,
  "expires_at": 1798761600,
  "page_status": [{"page": 1, "status": "completed", "review_lines": 0, "error": null}]
}
```

| 欄位 | 說明 |
| :--- | :--- |
| `status` | `queued`、`processing`、`completed` 或 `failed` |
| `task` | 服務決定的輸出型態 |
| `pages` | 頁數統計；`total` 於檔案開啟前為 `null` |
| `review_lines` | 需人工核對的處數 |
| `error` | 失敗原因；任一頁失敗時文件狀態為 `failed`，已完成頁面的結果仍得取得 |
| `expires_at` | 文件與結果的刪除時間 |
| `page_status` | 逐頁狀態：`pending`、`processing`、`completed`、`failed`；清單回應不含此欄位 |

清單回應為 `{"object": "list", "data": [文件物件], "first_id", "last_id", "has_more"}`。

### 辨識結果

`format=json` 回傳：

| 欄位 | 說明 |
| :--- | :--- |
| `id`、`status`、`task`、`metadata`、`error` | 同文件物件 |
| `object` | `document.result` |
| `pages[]` | 逐頁結果：`page`、`status`、`error`、`text`；得另含 `lines[]`（文字與邊界框） |
| `review[]` | 待覆核項目：`page`、`line`、`text`、`bbox`（得為 `null`）；不確定的字以 U+27E6 與 U+27E7 括住兩種讀法，中間以直線字元分隔 |

`format=document.v1` 回傳的頂層欄位為 `schema`（固定值 `document.v1`）、`id`、`status`、`source`、`pages`、`review`、`redactions`、`output`、`warnings`。指定 `document_annotation_format` 時另含 `document_annotation`（JSON 字串）；指定 `stamp_fields` 時另含 `stamps` 與 `stamp_checks`。欄位得增加，既有欄位語意不變。

文件尚未完成，或未讀出任何頁面時，回傳 `409`。

### 進度事件

`GET /v1/documents/{id}/events` 回傳 `text/event-stream`：

| 事件 | 資料 |
| :--- | :--- |
| `page` | 一頁完成或失敗時的逐頁狀態 |
| `progress` | `id`、`status`、`pages`、`review_lines` |
| `done` | 最終的文件物件；串流隨即結束 |
| `deleted` | 文件已刪除；串流隨即結束 |

服務每 15 秒以註解行 `: keepalive` 維持連線。重新連線時，服務從頭重送已發生的事件。

### 完成通知（Webhooks）

本功能為選用。不使用通知時，用戶端得以 `GET /v1/documents/{id}` 查詢，或以 `GET /v1/documents/{id}/events` 訂閱進度，即可完成整合。通知的接收端必須使用公開信任憑證的 `https://` 位址。

通知位址由服務提供者依使用者登記，請求中不得指定。文件完成或失敗時，服務依 [Standard Webhooks](https://github.com/standard-webhooks/standard-webhooks) 以 `POST` 傳送：

```json
{
  "id": "evt_0123456789abcdef01234567",
  "object": "event",
  "type": "document.completed",
  "created_at": 1798675210,
  "data": {"id": "<文件識別碼>", "object": "document", "status": "completed", "task": "text",
           "pages": {"total": 3, "completed": 3, "failed": 0}, "review_lines": 0, "metadata": {}, "error": null}
}
```

- `type` 為 `document.completed` 或 `document.failed`。通知不含辨識內容。
- 接收端必須驗證標頭 `webhook-id`、`webhook-timestamp`、`webhook-signature`。簽章為 `v1,` 加上以簽署密鑰（`whsec_` 之後的 base64 解碼值）對 `{webhook-id}.{webhook-timestamp}.{原始主體}` 所作 HMAC-SHA256 的 base64 值。
- 接收端必須於 10 秒內回傳 `2xx`。否則服務於 5、30、120、600、3600、10800 秒後重送，之後放棄。服務不跟隨重新導向。

### 刪除回應

`DELETE` 回傳 `{"id", "object": "document", "deleted": true, "record"}`。`record` 含 `statement`、`signature`（SSH 簽章，namespace 為 `deletion-record`）與 `key_id`；暫時無法簽署時為 `null`，得稍後以 `deletion-record` 端點取得。

### 遮蔽結果

回應為 `chat.completion` 物件，`choices[0].message.content` 是 JSON 字串：

| 欄位 | 說明 |
| :--- | :--- |
| `image` | 影像輸入的結果，PNG data URI；PDF 或 `dry_run` 時為 `null` |
| `pdf` | PDF 輸入的結果，data URI；每頁為影像，不含原文字層 |
| `findings[]` | `type`、`source`、`box`（像素座標 `[x0, y0, x1, y1]`），PDF 另含 `page`；不含個資內容 |
| `counts` | 各類型數量 |
| `width`、`height` | 影像尺寸；PDF 時為 `null` |
| `pages`、`dpi` | 僅 PDF：逐頁尺寸與解析度 |
| `review` | 辨識不確定的行數 |
| `truncated` | `true` 表示內容可能未讀完整 |
| `name_model`、`address_model` | `false` 表示姓名或地址僅依標籤與格式比對，`null` 表示未要求 |

遮蔽不保證找出全部個資。用戶端於用途重要時必須安排人工覆核。

### 錯誤物件

```json
{
  "error": {
    "message": "too many unfinished documents, retry later",
    "type": "rate_limit_error",
    "param": null,
    "code": "queue_full",
    "retryable": true,
    "retry_after": 30
  }
}
```

用戶端必須依 `code` 判斷錯誤種類，不得依 `message`。`param` 指出錯誤欄位，得為 `null`。

## 狀態碼

| 狀態碼 | `code` | 意義 | 得重試 |
| :--- | :--- | :--- | :--- |
| `200`、`202` | 無 | 成功、已受理 | 不適用 |
| `400`、`422` | `invalid_request` | 請求、欄位或檔案無效 | 否 |
| `401` | `unauthenticated` | 金鑰缺漏或無效 | 否 |
| `403` | `permission_denied` | 金鑰不得執行此操作 | 否 |
| `404` | `not_found` | 資源不存在 | 否 |
| `408` | `timeout` | 請求逾時 | 否 |
| `409` | `conflict` | 文件尚未完成、未讀出內容或尚未刪除 | 否 |
| `413` | `too_large` | 超過大小上限 | 否 |
| `415` | `unsupported_media` | 不支援的檔案格式 | 否 |
| `429` | `rate_limited`、`queue_full` | 超過速率，或未完成工作過多 | 是 |
| `500` | `internal`、`unavailable` | 服務內部錯誤 | 依 `retryable` |
| `502`、`503` | `unavailable` | 服務暫時無法使用 | 是 |

## 冪等與重試

- `retryable` 為 `true` 時，用戶端得於 `Retry-After` 秒後重送；為 `false` 時不得原樣重送。
- 查詢未完成的文件時，用戶端必須遵守 `Retry-After`。
- 上傳帶 `Idempotency-Key` 時，以相同金鑰、相同鍵值與相同內容重送，回傳原文件並附 `Idempotent-Replayed: true`，不重複辨識。
- 相同鍵值用於不同內容時回傳 `422`。
- 鍵值的效力隨文件刪除而終止。
- 未帶 `Idempotency-Key` 時，每次上傳建立一份新文件。用戶端在不確定上傳是否成功時需要重送，建議一律帶此標頭。

## 限制

| 項目 | 上限 |
| :--- | :--- |
| 上傳檔案大小 | 50 MB |
| 文件頁數 | 200 頁 |
| 每一呼叫者的未完成文件 | 20 份 |
| 遮蔽請求主體 | 32 MB（檔案約 24 MB） |
| 遮蔽的 PDF 頁數 | 20 頁 |
| 遮蔽的單頁像素 | 5,000 萬 |
| 每一金鑰的請求速率 | 每分鐘 600 次，同時 16 個 |
| 文件與結果保存期限 | 完成後 24 小時 |

超過期限的文件與結果會刪除，用戶端必須自行保存所需內容。遮蔽請求的用戶端逾時建議設為 10 分鐘。上列數值為預設值，實際上限以服務提供者公告為準。

## 加密與數位簽章

本節說明內容在傳送與保存時如何保護，以及用戶端如何查驗服務發出的資料。**加密**使沒有金鑰的人讀不到內容；**簽章**使接收者能確認內容的來源且未被修改，不隱藏內容。

| 對象 | 機制 | 性質 | 用戶端的義務 |
| :--- | :--- | :--- | :--- |
| 傳輸中的請求與回應 | TLS | 加密與伺服器身分驗證 | 必須驗證憑證 |
| 文件 API 保存的檔案與結果 | AES-256-GCM 信封加密 | 落地加密 | 無 |
| 刪除紀錄 | Ed25519 | 數位簽章（非對稱） | 得以公鑰離線驗證 |
| 完成通知 | HMAC-SHA256 | 訊息認證碼（對稱） | 必須驗證 |

### 傳輸加密

- 用戶端必須使用 `https://`，不得關閉憑證驗證。
- 內部網路的 HTTPS 入口只接受 TLS 1.3，憑證由服務提供者的內部 CA 簽發。
- 傳輸加密以外沒有另一層內容加密。服務必須讀到影像才能辨識；部署若經第三方代理（例如 Cloudflare），TLS 在該處解開，第三方看得到內容。

### 落地加密

文件 API 寫進硬碟的內容以每份文件各自的金鑰加密。

```mermaid
flowchart LR
  U["上傳檔"] -->|"以 DEK 加密"| F[("硬碟<br/>密文與包好的 DEK")]
  K["主金鑰 KEK<br/>Keychain"] -->|"包住 DEK"| F
  F -->|"記憶體解密"| R["轉頁與辨識"]
  X["DELETE 或到期"] -->|"先清除 DEK"| F
```

| 項目 | 規格 |
| :--- | :--- |
| 演算法 | AES-256-GCM（NIST SP 800-38D），密文被修改即無法解開 |
| 文件金鑰（DEK） | 每份文件隨機產生 256 位元，不重複使用 |
| 主金鑰（KEK） | 256 位元，保存於伺服器的 Keychain，不進資料庫與設定檔 |
| 加密範圍 | 上傳檔、辨識結果、檔名、`metadata`、讀取選項 |
| 不加密 | 文件識別碼、擁有者代號、狀態、頁數、時間、格式、大小、原始檔的 SHA-256 |
| 刪除 | 先清除包好的 DEK，再刪除密文 |

個資遮蔽與單張影像的辨識請求不寫成檔案。

清除金鑰不構成可證明的銷毀：固態硬碟可能保留舊區塊。能以服務帳號登入伺服器的管理者可以取得主金鑰。

### 刪除紀錄的數位簽章

文件刪除或到期後，服務留存一筆紀錄。`GET /v1/documents/{id}/deletion-record` 回傳：

```json
{"statement": "{\"bytes\":48213,…}", "signature": "-----BEGIN SSH SIGNATURE-----\n…", "key_id": "SHA256:…"}
```

| 項目 | 規格 |
| :--- | :--- |
| 簽章演算法 | Ed25519，格式為 SSH 簽章，namespace `deletion-record` |
| 簽署內容 | `statement` 字串的原始位元組 |
| `statement` | `id`、`sha256`、`bytes`、`reason`、`created_at`、`file_deleted_at`、`results_deleted_at`、`covers`、`not_covered`；不含檔名與呼叫者 |
| 公鑰 | 向服務提供者索取；不得與紀錄經同一管道取得 |
| `key_id` | 簽署公鑰的指紋 |
| 保存期限 | 1825 天 |

驗證不需要連線到服務（`jq` 為 macOS 15 起內建）：

```bash
jq -j .statement record.json > statement.json
```

```bash
jq -r .signature record.json > statement.sig
```

```bash
echo "documents $(cat record-key.pub)" > signers
```

```bash
ssh-keygen -Y verify -f signers -I documents -n deletion-record -s statement.sig < statement.json
```

輸出 `Good "deletion-record" signature` 才算通過。簽章表示持有伺服器私鑰者聲明過這段內容且之後未被修改；它不能證明不存在其他複本，時間取自伺服器時鐘，沒有第三方時間戳記。

### 完成通知的簽章

通知以雙方共有的簽署密鑰計算 HMAC-SHA256，算法與標頭見[完成通知（Webhooks）](#完成通知webhooks)。接收端必須以固定時間比較驗證簽章，並應拒絕時間戳記過舊的通知。因密鑰為雙方共有，它只能向接收端證明來源，不能作為向第三人舉證的數位簽章。
