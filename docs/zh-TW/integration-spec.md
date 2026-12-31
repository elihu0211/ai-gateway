# 第三方串接規格書

[English](../en/integration-spec.md) · **繁體中文**

給要從自己的系統串接這組 API 的第三方開發者。這一份就能完成串接；機器可讀的完整定義在 [`gateway.yaml`](../openapi/gateway.yaml)（OpenAPI 3.1，含 webhook），可以匯入的範例在 [Postman 集合](postman.md)。

![第三方串接的整體架構](../assets/integration.zh-TW.png)

## 開始之前

向服務提供者拿下列資料。管理員交付本文件前先填好：

| 項目 | 說明 | 由提供者填寫 |
| :--- | :--- | :--- |
| 服務位址 | 本文件的 `https://ai.example.com` 換成它 | |
| 虛擬金鑰 | 向管理者取得，遺失重新申請 | |
| 可用模型 | 也可以呼叫 `GET /v1/models` 查 | |
| 每分鐘請求數與併發上限 | 按團隊與金鑰 | |
| 文件 API 權限 | 金鑰預設沒有，要開通 | |
| Webhook | 提供你的 `https://` 接收網址，取得簽章密鑰 | |
| 淘汰通知期 | 建議至少 6 個月，見[版本與相容性](#版本與相容性) | |
| 聯絡窗口 | 問題回報附上 `x-request-id` | |

## 選哪個端點

| 要做什麼 | 端點 | 特性 |
| :--- | :--- | :--- |
| 讀一張影像或 5 頁內的文件 | `POST /v1/ocr` | 同步；座標、版面、表單欄位、Markdown |
| 程式已經用 OpenAI SDK | `POST /v1/chat/completions` | 同步；一次一張影像 |
| 塗掉影像或 PDF 上的個資 | `POST /v1/chat/completions`，`model` 是 `redact` | 同步；PDF 最多 20 頁 |
| 讀整份長文件 | `/v1/documents` | 非同步；輪詢、SSE 或 webhook |
| 查可用模型 | `GET /v1/models` | |
| 確認服務活著 | `GET /health/liveliness` | 不需金鑰；不代表模型可用 |

建議新系統用 `/v1/ocr`，超過 5 頁改用 `/v1/documents`。

```mermaid
sequenceDiagram
    autonumber
    participant C as 你的系統
    participant G as API 閘道
    C->>G: POST /v1/ocr（影像或短文件）
    G-->>C: 200 辨識結果
    C->>G: POST /v1/documents（整份 PDF）
    G-->>C: 202 工作 ID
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
| 逾時 | 含排隊可能要數分鐘，客戶端逾時設 600 秒。經 Cloudflare 時單一請求超過 125 秒會回 524，長文件改用文件 API |
| 請求編號 | 回應標頭 `x-request-id`，回報問題時附上；`x-litellm-call-id` 是同一個值。被金鑰或上限擋下的 401、403、429 與 `/v1/models` 沒有 |
| 用量上限標頭 | `x-ratelimit-api_key-limit-requests`、`-remaining-requests`，以及 `team` 版本（`/v1/ocr` 與不串流的 Chat Completions；串流回應沒有） |
| 多餘的欄位 | 忽略回應裡不認得的欄位 |

## 模型

| 模型 | 適用 |
| :--- | :--- |
| `hybrid-ocr` | 預設建議：印刷、手寫、表單、混排。拿不定的字以 `⟦甲\|乙⟧` 標記 |
| `pp-ocr` | 大量清晰印刷頁，求快 |
| `sikadeer-ocr` | 抽欄位、手寫便條；較慢 |
| `apple-vision` | 印刷頁；直書與手寫較差 |
| `auto-ocr` | 難度不一的頁面；只做純文字 |
| `paddleocr-vl`、`uzhi-ocr` | 複雜表格與跨欄；只收單張影像，會生成整頁文字，重要數字要交叉覆核 |
| `redact` | 去識別化 |

你的金鑰只能用提供者開給你的模型。細節見[模型怎麼選](ocr-models.md)。

## `GET /v1/models`

```bash
curl -s https://ai.example.com/v1/models -H "Authorization: Bearer $API_KEY"
```

```json
{"object": "list", "data": [{"id": "pp-ocr", "object": "model", "created": 1677610602, "owned_by": "openai"}]}
```

只列出這把金鑰可用的模型。`created` 與 `owned_by` 只是格式需要，沒有意義。

## `POST /v1/ocr`

相容 [Mistral OCR API](https://docs.mistral.ai/api/endpoint/ocr)。

```bash
curl -s https://ai.example.com/v1/ocr -H "Authorization: Bearer $API_KEY" -F model=hybrid-ocr -F file=@form.png
```

| 欄位 | 內容 |
| :--- | :--- |
| `model` | 必填 |
| `file` | multipart 上傳：PNG、JPEG、TIFF、WebP、BMP、HEIC（單張）或 PDF |
| `document` | JSON 用：`{"type": "document_url", "document_url": "data:application/pdf;base64,…"}`，影像用 `image_url`，值是字串或 `{"url": "…"}` |
| `pages` | 要讀的頁，**從 0 起算**，`[0, 1]` 或 `"0-2,4"` |
| `document_annotation_format` | 要取回的表單欄位（JSON Schema），結果在 `document_annotation`，是 JSON 字串 |
| `task` | `markdown`、`text`、`json`、`kv` |
| `dpi` | 72 到 300 |
| `stamp_fields`、`redact_entities` | 陣列；上傳時用逗號分開，或重複這個欄位 |
| `banned_chars`、`char_boxes`、`dewarp` | 見 [API](api.md#請求) |

所有欄位都放在最外層；原本包在 `extra_body` 裡的寫法繼續有效，兩處都給時以 `extra_body` 為準。這裡沒有的選項與打錯字的欄位不會讓請求失敗，而是列在 `warnings`：`ignored_<名稱>`。例外是 `bbox_annotation_format`，回 400。

一次最多 5 頁，超過回 413。任一頁讀不成，整個請求回錯誤。回應是 [`document.v1`](document-format.md#結構) 加上 Mistral 的欄位（`pages[].index`、`markdown`、`dimensions`、`usage_info`）；`review` 不是空的時，那些行要由人看過。`paddleocr-vl` 與 `uzhi-ocr` 的回應只有 Mistral 的欄位、`warnings` 與 `seconds`，選項也只有 `task`（`markdown`、`text`、`table`）與 `max_tokens`。

欄位、警告代碼與檢查漏蓋章的完整規則見 [API](api.md#ocr-端點)。

## `POST /v1/chat/completions`

相容 OpenAI Chat Completions。**每個請求恰好一張影像**（`redact` 可以是一份 PDF）；訊息裡的文字部分不會被讀。

```python
import base64, json
from openai import OpenAI

client = OpenAI(base_url="https://ai.example.com/v1", api_key="虛擬金鑰", max_retries=8, timeout=600)
url = "data:image/png;base64," + base64.b64encode(open("form.png", "rb").read()).decode()
reply = client.chat.completions.create(
    model="hybrid-ocr",
    messages=[{"role": "user", "content": [{"type": "image_url", "image_url": {"url": url}}]}],
    response_format={"type": "json_object"},
)
result = json.loads(reply.choices[0].message.content)
```

| 欄位 | 內容 |
| :--- | :--- |
| `model`、`messages` | 必填 |
| `response_format` | OCR 模型：`text`（預設）、`json_object`（`content` 是整頁結果的 JSON 字串）、`json_schema`（`content` 是照 schema 取回的欄位，找不到是 `null`） |
| `stream`、`stream_options` | 以 SSE 回應。整頁讀完才送出，文字在一個區塊裡，不會比較快；錯誤仍以 HTTP 狀態回報 |
| `task` | `text`（預設）、`markdown`、`json`、`kv`（`paddleocr-vl` 另有 `table`） |
| `banned_chars`、`char_boxes`、`dewarp` | `pp-ocr`、`hybrid-ocr` |

非 OpenAI 的欄位在 OpenAI SDK 放 `extra_body`。`finish_reason` 是 `length` 表示輸出可能不完整，該頁要人看。`usage` 的 token 數固定是 0。

`json_schema` 的回應在最外層可能有 `warnings`，列出要人核對的欄位。

### 去識別化（`redact`）

```python
reply = client.chat.completions.create(
    model="redact",
    messages=[{"role": "user", "content": [{"type": "image_url", "image_url": {"url": url}}]}],
    extra_body={"entities": ["tw_id", "phone", "email"], "visual": ["seal", "barcodes"]},
)
result = json.loads(reply.choices[0].message.content)  # image 或 pdf、findings、counts、review、name_model、address_model
```

它是一組偵測器，不是保證：可能漏掉。重要文件要由人看過結果。欄位與檢查方式見[去識別化 API](redact-api.md)。

## 文件 API

| 方法與路徑 | 作用 |
| :--- | :--- |
| `POST /v1/documents` | 上傳，回 `202` |
| `GET /v1/documents` | 自己的文件清單 |
| `GET /v1/documents/{id}` | 進度與各頁狀態 |
| `GET /v1/documents/{id}/events` | SSE 進度事件 |
| `GET /v1/documents/{id}/result` | 結果：`format=json`、`text`、`markdown`、`document.v1` |
| `DELETE /v1/documents/{id}` | 取消並刪除，回傳刪除紀錄 |
| `GET /v1/documents/{id}/deletion-record` | 已刪除文件的簽章紀錄 |

### 上傳

```bash
curl -s https://ai.example.com/v1/documents -H "Authorization: Bearer $API_KEY" -H "Idempotency-Key: $(uuidgen)" -F file=@scan.pdf -F model=hybrid-ocr -F 'metadata={"order":"A-1001"}'
```

| 欄位 | 內容 | 預設 |
| :--- | :--- | :--- |
| `file` | PDF（不可加密碼）、PNG、JPEG、TIFF、WebP、BMP；不收 HEIC | 必填 |
| `model` | `hybrid-ocr`、`pp-ocr`、`sikadeer-ocr`、`apple-vision`、`auto-ocr` | `hybrid-ocr` |
| `task` | `text`、`markdown`、`json`、`kv` | `text` |
| `dpi` | 72 到 300 | 200 |
| `page_range`（或 `pages`） | **從 1 起算**，例如 `1-3,5` | 全部 |
| `document_annotation_format`、`stamp_fields`、`redact_entities`、`banned_chars`、`char_boxes`、`dewarp` | 寫法與限制同 `/v1/ocr`；欄位、蓋章檢查與個資位置在 `format=document.v1` 的結果 | 無 |
| `metadata` | 最多 16 組字串（鍵 64 字、值 512 字），原樣回在文件與 webhook | 無 |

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
 "data": {"id": "doc_…", "object": "document", "status": "completed", "model": "hybrid-ocr", "task": "text",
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

**先看 HTTP 狀態，要細分就依 `code` 分支，不要比對 `message`。** `code` 是各版本固定的字串，全部列在[代碼表](document-format.md#錯誤)。`retryable` 是 `true` 時一定有 `Retry-After` 標頭，值與 `retry_after` 相同；OpenAI 的 SDK 會照它等待，Mistral 的 SDK 要先設定 `retry_config`。Cloudflare 自己回的 52x 與 530 不是這個格式。

| 狀態 | 意義 | 重試 |
| :--- | :--- | :--- |
| 400、413、415、422 | 請求、檔案或欄位有問題；太大；格式不支援 | 否，修正後再送 |
| 401 | 金鑰無效、停用、過期；以 ID 查文件時也可能是沒有文件權限 | 否 |
| 403 | 不准用該模型，或沒有文件權限 | 否 |
| 404 | 沒有這份文件（含別人的） | 否 |
| 408 | 閘道等服務等到逾時 | 否，縮小、分批，或改用文件 API |
| 409 | 還沒完成、整份讀不了，或還沒刪所以沒有紀錄 | 完成後再取 |
| 429 | 速率或併發上限、佇列滿、未完成文件太多 | 是：照 `Retry-After` 等，再次失敗就逐次加長並加隨機抖動 |
| 500 | 服務出錯；`code` 是 `unavailable` 時，是閘道暫時連不到服務 | `retryable` 是 `true` 就重送；否則試一兩次，持續就回報 |
| 502、503、520 至 523、530 | 暫時不可用 | 是，退避後重送 |
| 524 | 請求超過 125 秒 | 否，改用文件 API |

網路逾時或斷線：OCR 與去識別化的請求沒有副作用，可以重送；上傳文件用同一個 `Idempotency-Key` 重送。

## 上限

提供者可以調整，以他們給你的值為準。

| 項目 | 預設 |
| :--- | :--- |
| 請求內文（base64 後） | 32 MB，即檔案約 24 MB |
| 影像像素 | 5,000 萬 |
| `/v1/ocr` 頁數 | 5 |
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
- 模型版本由部署固定，不能指定；結果帶 `model_versions` 可查是哪一版讀的。模型更新可能改變辨識結果。
- 沒有沙箱環境，也沒有可用性承諾；另有約定以約定為準。

## 上線檢查清單

- [ ] 金鑰只在伺服器端，不在版本庫與前端
- [ ] 客戶端逾時 600 秒；429 與 503 有退避重試
- [ ] 上傳帶 `Idempotency-Key`
- [ ] Webhook 有驗章、檢查時間戳、用 `webhook-id` 去重
- [ ] `review`、`warnings`、`finish_reason: length` 有人工覆核流程
- [ ] 需要的結果在 24 小時內取回並自行保存
- [ ] 回報問題時附 `x-request-id`、時間、端點與狀態碼，**不要附檔案內容或金鑰**

## 尚未提供

網址輸入、批次推送到你的儲存空間、手寫旗標、指定模型版本、真串流（逐字）、沙箱環境。
