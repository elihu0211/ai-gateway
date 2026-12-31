# API 介面規格

本文件規定文件辨識與個資遮蔽服務的 HTTP 介面。範例使用的主機名稱 `ai.example.com` 與金鑰皆為示意值。

## 總覽

### 通訊協定

| 項目 | 內容 |
| :--- | :--- |
| 傳輸協定 | HTTPS（HTTP/1.1） |
| 基底位址 | `https://ai.example.com`，實際位址由服務提供者給定 |
| 字元編碼 | UTF-8 |
| 請求主體 | 文件上傳使用 `multipart/form-data`；個資遮蔽使用 `application/json` |
| 回應主體 | `application/json`；另依端點回傳 `text/plain`、`text/markdown` 或 `text/event-stream` |
| 時間欄位 | Unix 時間（秒） |

回應中出現本文件未列出的欄位時，請忽略。

### 認證

每個請求都要以 Bearer Token 攜帶 API 金鑰：

```http
Authorization: Bearer <API 金鑰>
```

金鑰由服務提供者核發，遺失時請重新申請。金鑰只能保存在伺服器端，不可放進網頁或行動應用程式。金鑰缺漏或無效時回傳 `401`；金鑰沒有該操作的權限時回傳 `403`。

文件只有上傳者的金鑰（或同一使用者的金鑰）可以存取；其他金鑰查詢時回傳 `404`。

### 端點

| 方法 | 路徑 | 功能 | 成功狀態碼 |
| :--- | :--- | :--- | :--- |
| `POST` | `/v1/documents` | 上傳文件並建立辨識工作 | `202` |
| `POST` | `/v1/documents/uploads` | 建立分段續傳 | `201` |
| `HEAD` | `/v1/documents/uploads/{id}` | 查詢已傳到哪裡 | `200` |
| `PATCH` | `/v1/documents/uploads/{id}` | 傳送一段 | `204` |
| `DELETE` | `/v1/documents/uploads/{id}` | 放棄上傳 | `204` |
| `GET` | `/v1/documents` | 列出文件 | `200` |
| `GET` | `/v1/documents/{id}` | 查詢狀態 | `200` |
| `GET` | `/v1/documents/{id}/events` | 訂閱進度事件 | `200` |
| `GET` | `/v1/documents/{id}/result` | 取得辨識結果 | `200` |
| `DELETE` | `/v1/documents/{id}` | 取消並刪除文件 | `200` |
| `GET` | `/v1/documents/{id}/deletion-record` | 取得刪除紀錄 | `200` |
| `POST` | `/v1/chat/completions` | 個資遮蔽 | `200` |

### 共通標頭

| 請求標頭 | 是否必填 | 說明 |
| :--- | :--- | :--- |
| `Authorization` | 必填 | `Bearer <API 金鑰>` |
| `Content-Type` | 有主體時必填 | 依[通訊協定](#通訊協定) |
| `Idempotency-Key` | 選填 | 僅用於文件上傳；1 至 255 字元的唯一字串 |

| 回應標頭 | 出現時機 | 內容 |
| :--- | :--- | :--- |
| `Location` | 上傳成功 | 文件資源的路徑 |
| `Retry-After` | 文件尚未完成，或可重試的錯誤 | 下次請求前要等待的秒數 |
| `Idempotent-Replayed` | 重送的上傳命中既有文件 | `true` |
| `x-request-id` | 多數回應 | 請求識別碼，回報問題時引用 |

## 文件辨識

文件辨識為非同步作業：上傳後回傳文件識別碼，呼叫端以查詢、事件訂閱或通知得知完成，再取得結果。影像與 PDF 適用同一流程，頁數多寡不影響呼叫方式。連線中斷不影響已受理的工作。

### 上傳文件

`POST /v1/documents` 只有 `file` 必填；辨識方式由服務依內容決定。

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

| 欄位 | 是否必填 | 說明 |
| :--- | :--- | :--- |
| `file` | 必填 | PDF（不可加密）、PNG、JPEG、TIFF、WebP、BMP 或 HEIC；格式依內容判定 |
| `pages` | 選填 | 只辨識指定頁，頁碼自 1 起，例如 `1-3,5`；省略時辨識全部 |
| `task` | 選填 | 輸出型態：`text`（純文字）、`markdown` 或 `json`（含版面與表格）、`kv`（表單欄位）。省略時為 `text`；給定 `document_annotation_format` 或 `stamp_fields` 時，預設值依該功能所需決定 |
| `metadata` | 選填 | 字串值的 JSON 物件，隨文件與通知原樣回傳；至多 16 組，鍵至多 64 字元，值至多 512 字元 |
| `document_annotation_format` | 選填 | 指定擷取欄位的 JSON Schema，至多 65,536 字元 |
| `stamp_fields` | 選填 | 應蓋紅色或藍色印章的欄位標籤；可重複給定或以逗號分隔 |
| `redact_entities` | 選填 | [個資類型](#個資類型)；可重複給定或以逗號分隔。預設只回報位置；`task=redact` 時是要塗的類型 |
| `task` | 選填 | `redact`：塗掉個資，以 `format=redacted` 下載；另收 `redact_visual`、`mask_review`、`pad`、`fill`、`dry_run`。不回傳原文 |

後三項的結果只出現在 `format=document.v1`。

### 分段續傳

網路不穩或檔案較大時，可以分段上傳，中斷後從已收到的位置接著傳。協定是 [tus 1.0](https://tus.io/protocols/resumable-upload)（擴充 `creation`、`termination`），可以直接使用官方用戶端 [tus-js-client](https://github.com/tus/tus-js-client) 或 [tus-py-client](https://github.com/tus/tus-py-client)。最後一段到齊時自動建立文件，之後的流程與一次上傳相同。

```http
POST /v1/documents/uploads HTTP/1.1
Authorization: Bearer <API 金鑰>
Tus-Resumable: 1.0.0
Upload-Length: 7354839
Upload-Metadata: filename c2Nhbi5wZGY=,pages MS0z
```

```http
PATCH /v1/documents/uploads/<id> HTTP/1.1
Authorization: Bearer <API 金鑰>
Tus-Resumable: 1.0.0
Upload-Offset: 0
Content-Type: application/offset+octet-stream

<從 Upload-Offset 起的位元組>
```

| 標頭 | 方向 | 說明 |
| :--- | :--- | :--- |
| `Tus-Resumable` | 請求與回應 | 固定 `1.0.0`；缺少時回 `412` |
| `Upload-Length` | 建立時必填 | 檔案位元組數 |
| `Upload-Metadata` | 建立時選填 | 逗號分隔的「欄位名稱 Base64 值」。欄位為 `filename` 與[上傳文件](#上傳文件)中 `file` 以外的欄位，多值欄位以逗號分隔 |
| `Location` | 建立的回應 | 上傳資源的路徑 |
| `Upload-Offset` | `PATCH` 必填；回應 | 已收到的位元組數 |
| `Document-Id` | 傳完後的回應 | 建立的文件識別碼；`Content-Location` 為其路徑 |

- 欄位在建立時就檢查，錯誤不會等到傳完才回報。
- 中斷後用 `HEAD` 取得 `Upload-Offset`，從該位置接著 `PATCH`。位置不符回 `409`。
- 傳完但回應遺失時，`HEAD` 會回 `Document-Id`。
- 傳完時佇列已滿回 `429`；依 `Retry-After` 之後送 `HEAD` 即可建立文件，不需重傳。
- 超過 1 小時沒有新片段的上傳會丟棄，服務主機重新開機也會丟棄；之後 `HEAD` 回 `404`，請重新建立。
- 上傳只有建立者的金鑰（或同一使用者的金鑰）可以存取。
- `DELETE` 只丟棄未完成的上傳；已建立的文件以 `DELETE /v1/documents/{id}` 刪除。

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
| `task` | 本文件的輸出型態 |
| `pages` | 頁數統計；檔案開啟前 `total` 為 `null` |
| `review_lines` | 需人工核對的處數 |
| `error` | 失敗原因；任一頁失敗時文件狀態為 `failed`，已完成頁面的結果仍可取得 |
| `expires_at` | 文件與結果的刪除時間 |
| `page_status` | 逐頁狀態：`pending`、`processing`、`completed`、`failed`；清單回應不含此欄位 |

### 列出文件

`GET /v1/documents`

| 參數 | 預設值 | 說明 |
| :--- | :--- | :--- |
| `limit` | `20` | 1 至 100 |
| `after` | 無 | 前一頁回應的 `last_id` |
| `order` | `desc` | `desc` 或 `asc`，依上傳時間 |
| `status` | 無 | 只列出指定狀態 |

回應為 `{"object": "list", "data": [文件物件], "first_id", "last_id", "has_more"}`。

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

本功能為選用。不使用通知時，以查詢狀態或訂閱進度事件即可完成整合。

接收端要使用公開信任憑證的 `https://` 位址。通知位址由服務提供者依使用者登記，請求中不能指定。文件完成或失敗時，服務依 [Standard Webhooks](https://github.com/standard-webhooks/standard-webhooks) 以 `POST` 傳送：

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
- 接收端要驗證通知的[訊息認證碼](#通知的訊息認證碼)。
- 接收端要在 10 秒內回傳 `2xx`。否則服務在 5、30、120、600、3600、10800 秒後重送，之後放棄。服務不跟隨重新導向。

### 取得結果

`GET /v1/documents/{id}/result`

| 參數 | 是否預設 | 回傳內容 |
| :--- | :--- | :--- |
| `format=json` | 是 | 逐頁結果與覆核清單 |
| `format=text` | 否 | 純文字，頁與頁之間以換頁字元（U+000C）分隔 |
| `format=markdown` | 否 | Markdown |
| `format=document.v1` | 否 | 版面、欄位、印章與個資位置的結構化文件 |

文件尚未完成，或沒有讀出任何頁面時，回傳 `409`。

`format=json` 的欄位：

| 欄位 | 說明 |
| :--- | :--- |
| `id`、`status`、`task`、`metadata`、`error` | 同文件物件 |
| `object` | `document.result` |
| `pages[]` | 逐頁結果：`page`、`status`、`error`、`text`；可能另含 `lines[]`（文字與邊界框） |
| `review[]` | 待覆核項目：`page`、`line`、`text`、`bbox`（可能為 `null`）；不確定的字以 U+27E6 與 U+27E7 括住兩種讀法，中間以直線字元分隔 |

`format=document.v1` 的頂層欄位為 `schema`（固定值 `document.v1`）、`id`、`status`、`source`、`pages`、`review`、`redactions`、`output`、`warnings`。指定 `document_annotation_format` 時另含 `document_annotation`（JSON 字串）；指定 `stamp_fields` 時另含 `stamps` 與 `stamp_checks`。欄位可能增加，既有欄位的意義不變。

### 刪除文件

`DELETE /v1/documents/{id}` 回傳 `{"id", "object": "document", "deleted": true, "record"}`。`record` 是[刪除紀錄](#刪除紀錄的數位簽章)；暫時無法簽署時為 `null`，可稍後以 `deletion-record` 端點取得。

## 個資遮蔽

`POST /v1/chat/completions` 一次處理一份影像或 PDF，以 base64 data URI 內嵌；服務不會擷取外部網址。此端點為同步作業。

### 請求

```json
{
  "model": "redact",
  "messages": [{"role": "user", "content": [
    {"type": "image_url", "image_url": {"url": "data:image/png;base64,<內容>"}}
  ]}]
}
```

| 欄位 | 是否必填 | 說明 |
| :--- | :--- | :--- |
| `model` | 必填 | 固定值 `"redact"` |
| `messages` | 必填 | 恰含一個 `image_url`；PDF 使用 `data:application/pdf;base64,` |
| `entities` | 選填 | 要遮蔽的[個資類型](#個資類型)陣列；省略時全部，`[]` 表示不尋找文字個資 |
| `visual` | 選填 | 另行遮蔽的非文字內容：`seal`、`image`、`red_seal`、`faces`、`barcodes`；預設無 |
| `fill` | 選填 | `black`（預設）、`#RRGGBB` 或 `background`（仿周圍紙張） |
| `dry_run` | 選填 | `true` 時只回報位置，不回傳檔案 |

影像格式限 PNG、JPEG、TIFF、WebP、BMP。

### 個資類型

| 值 | 類型 | 值 | 類型 |
| :--- | :--- | :--- | :--- |
| `tw_id` | 身分證字號 | `passport` | 護照號碼 |
| `arc` | 居留證號 | `health_card` | 健保卡號 |
| `phone` | 電話號碼 | `account` | 帳號 |
| `email` | 電子郵件地址 | `name` | 姓名 |
| `card` | 支付卡號 | `address` | 地址 |

### 回應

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
| `truncated` | `true` 表示內容可能沒有讀完整 |
| `name_model`、`address_model` | `false` 表示姓名或地址只依標籤與格式比對，`null` 表示未要求 |

遮蔽不保證找出全部個資。用途重要時，請安排人工覆核。

## 錯誤與重試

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

請依 `code` 判斷錯誤種類，不要依 `message`。`param` 指出錯誤欄位，可能為 `null`。

### 狀態碼

| 狀態碼 | `code` | 意義 | 可否重試 |
| :--- | :--- | :--- | :--- |
| `200`、`202` | 無 | 成功、已受理 | 不適用 |
| `400`、`422` | `invalid_request` | 請求、欄位或檔案無效 | 否 |
| `401` | `unauthenticated` | 金鑰缺漏或無效 | 否 |
| `403` | `permission_denied` | 金鑰沒有此操作的權限 | 否 |
| `404` | `not_found` | 資源不存在 | 否 |
| `408` | `timeout` | 請求逾時 | 否 |
| `409` | `conflict` | 文件尚未完成、沒有讀出內容或尚未刪除；續傳的位置不符 | 否 |
| `412` | `invalid_request` | 缺少 `Tus-Resumable` | 否 |
| `413` | `too_large` | 超過大小上限 | 否 |
| `415` | `unsupported_media` | 不支援的檔案格式 | 否 |
| `429` | `rate_limited`、`queue_full` | 超過速率，或未完成工作過多 | 可 |
| `500` | `internal`、`unavailable` | 服務內部錯誤 | 依 `retryable` |
| `502`、`503` | `unavailable` | 服務暫時無法使用 | 可 |

### 重試

- `retryable` 為 `true` 時，可以在 `Retry-After` 秒後重送；為 `false` 時不要原樣重送。
- 查詢未完成的文件時，請遵守 `Retry-After`。

### 冪等

- 上傳帶 `Idempotency-Key` 時，以相同金鑰、相同鍵值與相同內容重送，回傳原文件並附 `Idempotent-Replayed: true`，不重複辨識。
- 相同鍵值用於不同內容時回傳 `422`。
- 鍵值的效力隨文件刪除而終止。
- 沒帶 `Idempotency-Key` 時，每次上傳建立一份新文件。不確定上傳是否成功時需要重送，建議一律帶此標頭。

## 安全

| 對象 | 機制 | 呼叫端要做的事 |
| :--- | :--- | :--- |
| 傳輸中的請求與回應 | TLS 加密 | 使用 `https://` 並驗證憑證 |
| 服務保存的文件與結果 | 加密保存（AES-256-GCM） | 無 |
| 傳到一半的分段續傳 | 只存在記憶體，不寫入儲存裝置 | 無 |
| 刪除紀錄 | 數位簽章（Ed25519） | 需要舉證時以公鑰驗證 |
| 完成通知 | 訊息認證碼（HMAC-SHA256） | 一律驗證 |

### 傳輸加密

不可關閉憑證驗證。服務要讀到影像才能辨識，因此 TLS 以外沒有另一層內容加密；連線經第三方代理時，TLS 在代理處解開，代理方看得到內容。

### 刪除紀錄的數位簽章

文件刪除或到期後，服務保留一筆紀錄 1825 天。`GET /v1/documents/{id}/deletion-record` 回傳：

```json
{"statement": "{\"bytes\":48213,…}", "signature": "-----BEGIN SSH SIGNATURE-----\n…", "key_id": "SHA256:…"}
```

| 欄位 | 說明 |
| :--- | :--- |
| `statement` | 被簽署的字串，內含 `id`、`sha256`、`bytes`、`reason`、`created_at`、`file_deleted_at`、`results_deleted_at`、`covers`、`not_covered`；不含檔名與呼叫者 |
| `signature` | 對 `statement` 原始位元組的 Ed25519 數位簽章（SSH 簽章格式），namespace `deletion-record` |
| `key_id` | 簽署公鑰的指紋 |

公鑰向服務提供者索取，不可和紀錄經同一管道取得。驗證不需要連線到服務：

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

輸出 `Good "deletion-record" signature` 才算通過。數位簽章證明持有服務私鑰者聲明過這段內容，且之後沒有被修改；它不能證明沒有其他複本，也不能證明儲存裝置上的資料已清除。時間取自服務的時鐘，沒有第三方時間戳記。

### 通知的訊息認證碼

通知帶有標頭 `webhook-id`、`webhook-timestamp`、`webhook-signature`。`webhook-signature` 的值為 `v1,` 加上 HMAC-SHA256 的 base64 值：金鑰是簽署密鑰中 `whsec_` 之後的 base64 解碼值，內容是 `{webhook-id}.{webhook-timestamp}.{原始主體}`。

接收端要以固定時間比較驗證，並拒絕時間戳記過舊的通知。密鑰由雙方共有，因此它只能向接收端證明來源，不是數位簽章，不能用來向第三人舉證。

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

超過期限的文件與結果會刪除，請自行保存所需內容。遮蔽請求的逾時建議設為 10 分鐘。上列數值為預設值，實際上限以服務提供者公告為準。
