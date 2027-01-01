# 第三方串接規格書

本文件供第三方開發者將自有系統與本服務介接。介面的正式定義見 [API 介面規格](api-quickstart.md)；機器可讀的完整定義在 [`gateway.yaml`](../openapi/gateway.yaml)（OpenAPI 3.1，含 webhook），可以匯入的範例在 [Postman 集合](postman.md)。

![第三方串接的整體架構](../assets/integration.zh-TW.png)

## 開始之前

向服務提供者拿下列資料。管理員交付本文件前先填好：

| 項目 | 說明 | 由提供者填寫 |
| :--- | :--- | :--- |
| 服務位址 | 本文件的 `https://ai.example.com` 換成它 | |
| 虛擬金鑰 | 向管理者取得，遺失重新申請 | |
| 每分鐘請求數與併發上限 | 按團隊與金鑰 | |
| Webhook | 提供你的 `https://` 接收網址，取得簽章密鑰 | |
| 淘汰通知期 | 建議至少 6 個月，見[版本與相容性](#版本與相容性) | |
| 聯絡窗口 | 問題回報附上 `x-request-id` | |

## 端點

| 用途 | 端點 | 特性 |
| :--- | :--- | :--- |
| 讀取影像或 PDF | `/v1/documents` | 非同步；輪詢、SSE 或 webhook。只需上傳檔案 |
| 遮蔽影像或 PDF 上的個資 | `POST /v1/chat/completions`，`model` 固定為 `redact` | 同步；PDF 最多 20 頁 |
| 遮蔽長文件 | `/v1/documents`，`task` 為 `redact` | 非同步；最多 200 頁 |
| 確認服務存活 | `GET /health/liveliness` | 不需金鑰；不代表可受理工作 |

```mermaid
sequenceDiagram
    autonumber
    participant C as 你的系統
    participant G as API 閘道
    C->>G: POST /v1/documents（影像或 PDF）
    G-->>C: 202 文件 ID
    Note over G: 背景逐頁辨識
    alt 有登記 webhook
        G->>C: POST 你的網址（document.completed 或 failed）
        C-->>G: 2xx
    else 輪詢或 SSE
        C->>G: GET /v1/documents/{id}
        G-->>C: 狀態與進度
    end
    C->>G: GET /v1/documents/{id}/result
    G-->>C: 辨識結果
    C->>G: DELETE /v1/documents/{id}
    G-->>C: 簽章刪除紀錄
```

## 通則

| 項目 | 規定 |
| :--- | :--- |
| 傳輸 | HTTPS。不要關掉憑證驗證 |
| 認證 | `Authorization: Bearer <虛擬金鑰>`。金鑰只放在你的伺服器端，不要放進瀏覽器或行動 App |
| 內容型別 | `application/json`，或上傳檔案用 `multipart/form-data`。回應是 UTF-8 |
| 檔案 | 只收請求裡的內容（上傳，或 `data:...;base64,` URI）。**不接受網址**，服務不會替你下載 |
| 逾時 | 遮蔽是同步請求，含排隊可能要數分鐘，客戶端逾時設 600 秒；經 Cloudflare 時單一請求超過 125 秒會回 524。文件 API 不受此限 |
| 請求編號 | 回應標頭 `x-request-id`，回報問題時附上；`x-litellm-call-id` 是同一個值。被金鑰或上限擋下的 401、403、429 沒有 |
| 用量上限標頭 | `x-ratelimit-api_key-limit-requests`、`-remaining-requests`，以及 `team` 版本（不串流的 Chat Completions） |
| 多餘的欄位 | 忽略回應裡不認得的欄位 |

## 去識別化

`POST /v1/chat/completions`，相容 OpenAI Chat Completions。**每個請求恰好一張影像或一份 PDF**，以 base64 data URI 放入；`model` 固定為 `redact`，訊息裡的文字部分不會被讀。

```python
import base64, json
from openai import OpenAI

client = OpenAI(base_url="https://ai.example.com/v1", api_key="虛擬金鑰", max_retries=8, timeout=600)
url = "data:image/png;base64," + base64.b64encode(open("form.png", "rb").read()).decode()
reply = client.chat.completions.create(
    model="redact",
    messages=[{"role": "user", "content": [{"type": "image_url", "image_url": {"url": url}}]}],
)
result = json.loads(reply.choices[0].message.content)  # image 或 pdf、findings、counts、review、name_model、address_model
```

預設遮蔽全部文字個資類型。需要限定類型、加塗印章等非文字內容或只回報位置時，用 `extra_body` 指定 `entities`、`visual`、`fill`、`dry_run`，定義見[介面規格](api-quickstart.md#個資遮蔽)。

它是一組偵測器，不是保證：可能漏掉。重要文件要由人看過結果。

## 文件 API

| 方法與路徑 | 作用 |
| :--- | :--- |
| `POST /v1/documents` | 上傳，回 `202` |
| `POST /v1/documents/uploads`，之後 `HEAD`、`PATCH`、`DELETE` 同路徑加 `/{id}` | [分段續傳](api-quickstart.md#分段續傳)（tus 1.0），傳完自動建立文件 |
| `GET /v1/documents` | 自己的文件清單 |
| `GET /v1/documents/{id}` | 進度與各頁狀態 |
| `GET /v1/documents/{id}/events` | SSE 進度事件 |
| `GET /v1/documents/{id}/result` | 結果：`format=json`、`text`、`markdown`、`document.v1`、`redacted` |
| `DELETE /v1/documents/{id}` | 取消並刪除，回傳刪除紀錄 |
| `GET /v1/documents/{id}/deletion-record` | 已刪除文件的簽章紀錄 |

### 上傳

```bash
curl -s https://ai.example.com/v1/documents -H "Authorization: Bearer $API_KEY" -H "Idempotency-Key: $(uuidgen)" -F file=@scan.pdf
```

只需上傳 `file`，辨識方式由服務決定。`Idempotency-Key` 標頭選用，建議一律帶上。

| 欄位 | 內容 |
| :--- | :--- |
| `file` | 必填。PDF（不可加密碼）、PNG、JPEG、TIFF、WebP、BMP、HEIC |
| `pages` | 只讀部分頁時指定，**從 1 起算**，例如 `1-3,5`；省略時全部 |
| `metadata` | 最多 16 組字串（鍵 64 字、值 512 字），原樣回在文件與 webhook |
| `document_annotation_format` | 要取回的表單欄位（JSON Schema） |
| `stamp_fields` | 要檢查是否漏蓋章的欄位標籤 |
| `redact_entities` | 要回報位置的個資類型（只回報，不塗改檔案；`task=redact` 時是要塗的類型） |
| `task` | `redact`：塗掉個資，見下方 |

`document_annotation_format`、`stamp_fields` 與 `redact_entities` 的結果在 `format=document.v1`。

**發票與收據：** 讀到時 `format=document.v1` 多一個 `invoices`（欄位、品項與覆核標記），不需任何參數，見[發票與收據擷取](invoice-receipt.md)。

**遮蔽（`task=redact`）：** 另收 `redact_visual`、`mask_review`、`pad`、`fill`、`dry_run`，意義同遮蔽的同步請求。完成後 `GET /v1/documents/{id}/result?format=redacted` 回塗好的檔案（單頁影像為 PNG，其他為 PDF），`format=json` 回塗了什麼、在哪裡，不含原文。任一頁失敗就沒有檔案。金鑰要有 `redact` 權限。

回應 `202`，`Location` 指向工作，`Retry-After` 是多久後再問。**重送**同一個 `Idempotency-Key` 配同樣的檔案與欄位，回原來的工作並帶 `Idempotent-Replayed: true`；配不同內容回 `422`。網路不確定有沒有送到時，用同一個鍵重送。

### 清單

`GET /v1/documents?limit=20&order=desc&status=completed&after=<last_id>`：`limit` 1 到 100（預設 20）。回應 `{"object": "list", "data": [...], "first_id", "last_id", "has_more"}`；`has_more` 為 `true` 時把 `last_id` 放進 `after`。

### 進度

狀態是 `queued`、`processing`、`completed`、`failed`。任一頁失敗整份就是 `failed`，讀完的頁仍可取。三種取得方式，擇一：

| 方式 | 怎麼用 | 適合 |
| :--- | :--- | :--- |
| Webhook | 見[下一節](#webhooks) | 有公開 HTTPS 接收端的系統 |
| SSE | `GET …/events`，事件 `page`、`progress`、`done`、`deleted`；每 15 秒一行 `: keepalive`；斷線重連會重播已完成的頁 | 要即時進度 |
| 輪詢 | `GET …/{id}`，照 `Retry-After`（秒）間隔 | 最簡單 |

以 ID 查詢的請求計入每分鐘請求數；上傳與清單不計。

### 結果、刪除與保存

- 沒完成取結果回 `409`。
- 結果從完成起保存 24 小時（依提供者設定），到期自動刪除；原始檔在工作結束時就刪除。需要留的結果由你自己存。
- `DELETE` 回 `{"deleted": true, "record": {...}}`。`record` 是伺服器簽章的刪除紀錄，驗法見[刪除紀錄](documents-api.md#刪除紀錄)。
- 你只看得到自己的文件，別人的回 `404`。同一個使用者 ID 的金鑰互看得到。

## Webhooks

由提供者在伺服器上登記你的網址，依 [Standard Webhooks](https://github.com/standard-webhooks/standard-webhooks) 簽章。API 請求裡不能指定網址。

```json
{"id": "evt_…", "object": "event", "type": "document.completed", "created_at": 1798515801,
 "data": {"id": "doc_…", "object": "document", "status": "completed", "task": "text",
          "pages": {"total": 3, "completed": 3, "failed": 0}, "review_lines": 0,
          "metadata": {"order": "A-1001"}, "error": null}}
```

事件**不含檔名與辨識文字**：收到後用你的金鑰呼叫 `…/result`。

| 項目 | 規定 |
| :--- | :--- |
| 事件 | `document.completed`、`document.failed`；`webhook.test` 是管理員測試用 |
| 標頭 | `webhook-id`、`webhook-timestamp`、`webhook-signature` |
| 回應 | 10 秒內回 `2xx`，工作放到回應之後做。不跟隨轉址 |
| 重送 | 失敗後隔 5 秒、30 秒、2 分、10 分、1 小時、3 小時再送，共 7 次後放棄 |
| 重複與順序 | 可能重複，順序不保證：用 `webhook-id` 去重 |
| 漏接 | 文件被刪除或到期後不再送。要保證不漏，再加一個低頻的清單查詢 |

驗章（只用標準函式庫）：

```python
import base64, hashlib, hmac, json, time

def verify(secret: str, headers, body: bytes) -> dict:
    """secret: whsec_…；headers: 不分大小寫的標頭；body: 原始位元組，不要先解析再重組。"""
    event_id, sent = headers["webhook-id"], headers["webhook-timestamp"]
    if abs(time.time() - int(sent)) > 300:
        raise ValueError("timestamp too old")
    key = base64.b64decode(secret.removeprefix("whsec_"))
    signed = f"{event_id}.{sent}.".encode() + body
    expected = "v1," + base64.b64encode(hmac.new(key, signed, hashlib.sha256).digest()).decode()
    if not any(hmac.compare_digest(expected, given) for given in headers["webhook-signature"].split()):
        raise ValueError("bad signature")
    return json.loads(body)
```

也可以用 Standard Webhooks 的函式庫，或 OpenAI SDK 的 `client.webhooks.verify_signature(body, headers, secret=...)`。

## 錯誤與重試

每個端點都是同一種格式：

```json
{"error": {"message": "…", "type": "rate_limit_error", "param": null, "code": "queue_full", "retryable": true, "retry_after": 7}}
```

**先看 HTTP 狀態，要細分就依 `code` 分支，不要比對 `message`。** `code` 是各版本固定的字串，全部列在[狀態碼](api-quickstart.md#狀態碼)。`retryable` 是 `true` 時一定有 `Retry-After` 標頭，值與 `retry_after` 相同；OpenAI 的 SDK 會照它等待。Cloudflare 自己回的 52x 與 530 不是這個格式。

| 狀態 | 意義 | 重試 |
| :--- | :--- | :--- |
| 400、413、415、422 | 請求、檔案或欄位有問題；太大；格式不支援 | 否，修正後再送 |
| 401 | 金鑰無效、停用、過期；以 ID 查文件時也可能是沒有文件權限 | 否 |
| 403 | 金鑰不得執行此操作 | 否 |
| 404 | 沒有這份文件（含別人的） | 否 |
| 408 | 閘道等服務等到逾時 | 否，縮小後再送 |
| 409 | 還沒完成、整份讀不了，或還沒刪所以沒有紀錄 | 完成後再取 |
| 429 | 速率或併發上限、佇列滿、未完成文件太多 | 是：照 `Retry-After` 等，再次失敗就逐次加長並加隨機抖動 |
| 500 | 服務出錯；`code` 是 `unavailable` 時，是閘道暫時連不到服務 | `retryable` 是 `true` 就重送；否則試一兩次，持續就回報 |
| 502、503、520 至 523、530 | 暫時不可用 | 是，退避後重送 |
| 524 | 遮蔽請求超過 125 秒 | 否，分割 PDF 後再送 |

網路逾時或斷線：去識別化的請求沒有副作用，可以重送；上傳文件用同一個 `Idempotency-Key` 重送。

## 上限

提供者可以調整，以他們給你的值為準。

| 項目 | 預設 |
| :--- | :--- |
| 請求內文（base64 後） | 32 MB，即檔案約 24 MB |
| 影像像素 | 5,000 萬 |
| `redact` PDF 頁數 | 20 |
| 文件 API 檔案大小、頁數 | 50 MB、200 頁 |
| 未完成的文件（每個呼叫者） | 20 |
| 每把金鑰的每分鐘請求數、併發 | 600、16 |

## 資料處理

- 辨識在提供者自己的主機上完成。
- 檔案與辨識結果不寫入閘道的資料庫與日誌，只留用量與狀態；保存時間見[上面](#結果刪除與保存)。
- **經 Cloudflare Tunnel 時，TLS 在 Cloudflare 解開，Cloudflare 看得到內容。** 不能讓第三方看到的文件，向提供者申請改走 [WireGuard](deploy-server.md#改用-wireguard)。
- 沒有端到端加密，也沒有防毒掃描。其餘做到哪裡見[資安與穩定性問答](security.md)。

## 版本與相容性

- 路徑 `/v1`。同一版內只新增欄位、端點、事件類型與錯誤代碼，不刪除、不改意義；請忽略不認得的欄位與事件類型。
- 淘汰任何公開的欄位或端點前先書面通知，通知期見[開始之前](#開始之前)的表，淘汰期間回應加上 `Deprecation`（[RFC 9745](https://www.rfc-editor.org/rfc/rfc9745)）與 `Sunset`（[RFC 8594](https://www.rfc-editor.org/rfc/rfc8594)）標頭。
- 辨識方式由服務決定並可能更新，辨識結果可能因此改變。
- 沒有沙箱環境，也沒有可用性承諾；另有約定以約定為準。

## 上線檢查清單

- [ ] 金鑰只在伺服器端，不在版本庫與前端
- [ ] 客戶端逾時 600 秒；429 與 503 有退避重試
- [ ] 上傳帶 `Idempotency-Key`
- [ ] Webhook 有驗章、檢查時間戳、用 `webhook-id` 去重
- [ ] `review`、`warnings`、`truncated` 有人工覆核流程
- [ ] 需要的結果在 24 小時內取回並自行保存
- [ ] 回報問題時附 `x-request-id`、時間、端點與狀態碼，**不要附檔案內容或金鑰**

## 尚未提供

網址輸入、批次推送到你的儲存空間、手寫旗標、真串流（逐字）、沙箱環境。
