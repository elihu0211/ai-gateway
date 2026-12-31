# 文件 API：影像與 PDF 的非同步辨識與去識別化

給要讀影像或 PDF、或把上面的個資塗掉的呼叫端；讀檔案只需要上傳 `file`，塗個資再加 [`task=redact`](#去識別化taskredact)。上傳後立刻拿到工作 ID，伺服器在背景拆頁併發辨識，你查進度、取結果、刪除，也能列出自己的文件、在完成時收到 [webhook](#webhook)。頁碼從 1 起算。`paddleocr-vl` 與 `uzhi-ocr` 不在這裡提供，只能經 [Chat Completions](api.md#chat-completions)。前提：服務已依[伺服器部署](deploy-server.md)裝好，OCR 權重已下載。欄位級的完整定義見 [OpenAPI 規格](../openapi/documents.yaml)。

位址與其他端點相同：本機是 `http://127.0.0.1:4000`，其他機器用[對外公開](deploy-server.md#10-讓其他機器連入)的 `https://` 位址。

| 方法與路徑 | 作用 |
| :--- | :--- |
| `POST /v1/documents` | 上傳，回 `202` 與工作 ID |
| `GET /v1/documents` | [列出自己的文件](#列出自己的文件) |
| `GET /v1/documents/{id}` | 進度與各頁狀態 |
| `GET /v1/documents/{id}/events` | 以 SSE 推送進度 |
| `GET /v1/documents/{id}/result` | 取結果，`format=json`、`text`、`markdown`、`document.v1` 或 `redacted` |
| `DELETE /v1/documents/{id}` | 取消並刪除檔案與結果，回傳刪除紀錄 |
| `GET /v1/documents/{id}/deletion-record` | 不在了的文件的[簽章刪除紀錄](#刪除紀錄) |

## 從頭跑一次

用 repo 附的 `samples/hello.png` 走完上傳到刪除。前提：照[快速上手](getting-started.md)建好環境；指令都在 repo 根目錄執行。

**1. 啟動服務**，兩個終端機各跑一個：

```bash
services/ocr/run.sh
```

```bash
gateway/run.sh
```

**2. 開第三個終端機**，在[管理介面](admin-manual.md#4-發金鑰)建一把虛擬金鑰，放進環境變數。以下指令都在同一個終端機執行：

```bash
export OCR_API_KEY=sk-換成剛印出的金鑰
```

**3. 上傳**，記下工作 ID：

```bash
ID=$(curl -sS http://127.0.0.1:4000/v1/documents -H "Authorization: Bearer $OCR_API_KEY" -F file=@samples/hello.png | plutil -extract id raw -o - -) && echo "$ID"
```

**4. 等到做完**。印出 `completed` 或 `failed` 就停；印出別的或出錯，多半是金鑰或服務的問題，見[錯誤](#錯誤)：

```bash
while :; do
  STATUS=$(curl -sS http://127.0.0.1:4000/v1/documents/$ID -H "Authorization: Bearer $OCR_API_KEY" | plutil -extract status raw -o - -)
  echo "$STATUS"
  case "$STATUS" in queued | processing) sleep 2 ;; *) break ;; esac
done
```

**5. 取結果**：

```bash
curl -sS "http://127.0.0.1:4000/v1/documents/$ID/result?format=document.v1" -H "Authorization: Bearer $OCR_API_KEY"
```

印出的是 [`document.v1`](document-format.md#結構)：文字在 `pages[].text`，要人看的地方在 `review`。

**6. 刪除**。不刪的話，結果在 24 小時後自動刪除：

```bash
curl -sS -X DELETE http://127.0.0.1:4000/v1/documents/$ID -H "Authorization: Bearer $OCR_API_KEY"
```

## 1. 金鑰

不用開通：能呼叫 API 的虛擬金鑰就能用文件 API，主金鑰也可以。

- 工作歸屬於金鑰的 `user_id`：同一使用者的金鑰互相看得到，沒有使用者的金鑰只看得到自己的工作。別人的工作回 `404`。
- 發給不同客戶的金鑰要分屬不同使用者。
- 金鑰可用的模型限制照樣生效。刻意限定成只能呼叫特定路徑的金鑰不能用。

## 2. 上傳

```bash
curl -s http://127.0.0.1:4000/v1/documents -H "Authorization: Bearer $OCR_API_KEY" -H "Idempotency-Key: $(uuidgen)" -F file=@scan.pdf
```

| 欄位 | 值 | 預設 |
| :--- | :--- | :--- |
| `file` | PDF（不可加密碼）、PNG、JPEG、TIFF（可多頁）、WebP、BMP、HEIC | 必填 |
| `model` | `hybrid-ocr`、`pp-ocr`、`sikadeer-ocr`、`apple-vision`、`auto-ocr`（[怎麼選](ocr-models.md)） | `hybrid-ocr` |
| `task` | `text`、`markdown`、`json`、`kv`、[`redact`](#去識別化taskredact)；`apple-vision` 與 `auto-ocr` 只有 `text`，`pp-ocr` 不做 `kv`。`markdown`、`json` 在 `pp-ocr` 與 `hybrid-ocr` 是版面與表格模型組合辨識出的行 | `text`；有 `document_annotation_format` 或 `stamp_fields` 時是 `markdown`（該模型只有 `kv` 能取欄位時是 `kv`） |
| `dpi` | PDF 頁面渲染解析度，72 到 300 | 200 |
| `pages` | 只讀這些頁，例如 `1-3,5`；頁碼維持原檔的。超出檔案頁數時工作 `failed` | 全部 |
| `document_annotation_format` | 要取回的表單欄位，JSON 字串，寫法見[取回表單欄位](api.md#取回表單欄位) | 無 |
| `stamp_fields` | 要[檢查漏蓋章](api.md#檢查漏蓋章)的欄位標籤；用逗號分開或重複這個欄位 | 無 |
| `redact_entities` | 要找位置的[個資種類](redact-api.md#entities)，寫法同上。只回報位置；要塗掉用 [`task=redact`](#去識別化taskredact) | 無 |
| `banned_chars`、`char_boxes`、`dewarp` | 和 [Chat Completions](api.md#請求) 相同，只有 `pp-ocr` 與 `hybrid-ocr` 能做 | 無、`false`、`true` |
| `metadata` | 字串的 JSON 物件，最多 16 組（鍵 64 字、值 512 字）；原樣回在文件、結果、清單與 webhook，用來對回你的資料 | 無 |

`document_annotation`、`stamp_checks` 與 `redactions` 只在 `format=document.v1` 的結果裡。模型做不到的選項在上傳時回 `400`；沒有作用或打錯字的欄位不擋上傳，列在該結果的 `warnings`：`ignored_<名稱>`。

回應是 `202`，`Location` 標頭指向工作，`Retry-After` 是多久後再問，內容是工作狀態：

```json
{"id": "doc_5785a2f700069d093cfe87c0", "object": "document", "status": "queued",
 "task": "text", "filename": "scan.pdf", "bytes": 202394, "metadata": {}, "pages": {"total": null, "completed": 0, "failed": 0},
 "page_status": [], "review_lines": 0, "error": null, "created_at": 1797652000, "updated_at": 1797652000,
 "expires_at": 1797738400}
```

`model`、各頁的 `model_versions`、引擎名稱與 `readings` 只回給主金鑰；一般金鑰的回應、SSE 事件與 webhook 都沒有，錯誤訊息裡的引擎名稱也換成 the reader。上面是一般金鑰看到的樣子。

**重送不重做**：帶 `Idempotency-Key`（最長 255 字元）時，同一個鍵配同一份檔案與欄位會回原來那個工作，標頭多 `Idempotent-Replayed: true`；配不同內容回 `422`。鍵只在工作存在期間有效，各呼叫者互不影響。

### 去識別化（`task=redact`）

把整份文件的個資塗掉，偵測與塗法和同步的[去識別化 API](redact-api.md) 相同，逐頁在背景做，所以不受單一請求的逾時與 20 頁上限限制。金鑰要有 `redact` 模型的權限。

```bash
curl -s http://127.0.0.1:4000/v1/documents -H "Authorization: Bearer $OCR_API_KEY" -F file=@scan.pdf -F task=redact
```

| 欄位 | 值 | 預設 |
| :--- | :--- | :--- |
| `redact_entities` | 要塗的[文字種類](redact-api.md#entities)；空字串是不找文字 | 全部 |
| `redact_visual` | `seal`、`image`、`red_seal`、`faces`、`barcodes` | 無 |
| `model` | 誰讀頁面：`pp-ocr`、`hybrid-ocr`、`apple-vision` | `pp-ocr` |
| `mask_review`、`pad`、`fill`、`dry_run` | 和[同步端點](redact-api.md#請求)相同 | `false`、4、`black`、`false` |
| `dpi`、`pages`、`metadata` | 同上表。指定 `pages` 時，結果只含那幾頁 | |

讀取欄位（`banned_chars`、`char_boxes`、`dewarp`、`stamp_fields`、`document_annotation_format`）在這裡回 `400`。

做完後下載塗好的檔案：

```bash
curl -s "http://127.0.0.1:4000/v1/documents/$ID/result?format=redacted" -H "Authorization: Bearer $OCR_API_KEY" -o redacted.pdf
```

- 一頁的影像回 PNG，其他回 PDF（沒有文字層）。PDF 頁面超過 5000 萬像素、或頁面影像超過去識別化服務的請求上限（32 MB）時，該頁失敗。
- **任一頁失敗就沒有檔案**（`409`）：部分塗好的文件不交出去。`dry_run` 也沒有檔案。
- `format=json`（預設）回 `findings`（`type`、`source`、`box`、`page`）、`counts`，以及每頁的 `review`、`truncated`、`name_model`、`address_model`，意義同[同步端點的回應](redact-api.md#回應)；交出去之前照[檢查結果](redact-api.md#檢查結果)看一遍。
- `text`、`markdown`、`document.v1` 回 `422`：去識別化工作不回傳原文。
- 塗好的各頁和結果一樣加密存放，到期或刪除時一起清掉。

### 分段續傳

大檔或不穩的網路改用 `/v1/documents/uploads`（[tus 1.0](https://tus.io/protocols/resumable-upload)）。最後一段到齊就自動建立工作，回應標頭 `Document-Id` 是文件編號。標頭與行為見 [API 介面規格](api-quickstart.md#分段續傳)。

```python
from tusclient import client  # pip install tuspy

tus = client.TusClient("http://127.0.0.1:4000/v1/documents/uploads", headers={"Authorization": f"Bearer {key}"})
uploader = tus.uploader("scan.pdf", chunk_size=4 << 20, retries=5, metadata={"filename": "scan.pdf"})
uploader.upload()
print(uploader.request.response_headers["document-id"])
```

```js
import * as tus from "tus-js-client"; // npm install tus-js-client

new tus.Upload(file, {
  endpoint: "/v1/documents/uploads",
  headers: { Authorization: `Bearer ${key}` },
  metadata: { filename: file.name },
  chunkSize: 4 * 1024 * 1024,
  onAfterResponse: (req, res) => res.getHeader("Document-Id") && console.log(res.getHeader("Document-Id")),
}).start();
```

```mermaid
sequenceDiagram
    autonumber
    participant C as 呼叫端
    participant G as 閘道
    participant O as OCR 服務
    participant T as tusd（記憶體磁碟）
    C->>G: POST /v1/documents/uploads
    G->>O: 原樣串流
    O->>G: 驗金鑰
    O->>T: 建立
    O-->>C: 201 Location
    C->>O: PATCH（經閘道，可分多次）
    O->>T: 寫入片段
    O->>O: 到齊後加密建立文件
    O->>T: 刪除明文
    O-->>C: 204 Document-Id
```

### 列出自己的文件

```bash
curl -s "http://127.0.0.1:4000/v1/documents?limit=20&status=completed" -H "Authorization: Bearer $OCR_API_KEY"
```

| 參數 | 值 | 預設 |
| :--- | :--- | :--- |
| `limit` | 1 到 100 | 20 |
| `order` | `desc`（新的在前）或 `asc`，依上傳時間 | `desc` |
| `after` | 上一頁的 `last_id` | 從頭 |
| `status` | `queued`、`processing`、`completed`、`failed` | 全部 |

回 `{"object": "list", "data": [...], "first_id", "last_id", "has_more"}`；`data` 的每一項與單一文件相同，但沒有 `page_status`。只列出這把金鑰看得到、還沒到期的工作。

## 3. 看進度

```bash
curl -sN http://127.0.0.1:4000/v1/documents/$ID/events -H "Authorization: Bearer $OCR_API_KEY"
```

| 事件 | 內容 |
| :--- | :--- |
| `page` | 一頁完成或失敗：`page`、`status`、`review_lines`、`error` |
| `progress` | 整體狀態與頁數有變化 |
| `done` | 最終的工作狀態，串流隨即結束 |
| `deleted` | 工作被刪除或到期 |

斷線後直接重連，已完成的頁會先重播一次。沒有事件時每 15 秒送一行 `: keepalive`。

也可以輪詢 `GET /v1/documents/{id}`。工作還沒結束時回應帶 `Retry-After`（秒，目前是 2），照它的間隔再問；結束後不帶。這個標頭經閘道原樣到達（以本專案鎖定的 LiteLLM 1.114.3 接替身服務實測，2026-12）。工作狀態是 `queued`、`processing`、`completed`、`failed`；任一頁失敗整份就是 `failed`，其他頁的結果仍可取。金鑰有 RPM 上限時，輪詢會計入並回 `429`，用 SSE 只算一次。

## 4. 取結果

```bash
curl -s "http://127.0.0.1:4000/v1/documents/$ID/result?format=document.v1" -H "Authorization: Bearer $OCR_API_KEY"
```

| `format` | 內容 |
| :--- | :--- |
| `document.v1`（建議） | [通用文件格式](document-format.md) |
| `json`（預設） | `status`、`error`、逐頁結果 `pages[]`、待覆核清單 `review[]` |
| `text` | 純文字，頁與頁之間是換頁字元 `\f`；失敗的頁留空 |
| `redacted` | 塗好的 PDF 或 PNG，只限 [`task=redact`](#去識別化taskredact) |
| `markdown` | 每頁一節，附待覆核與失敗註記；`auto-ocr` 由模型寫出的頁另註明 |

新程式用 `document.v1`。下面的待覆核清單與逐頁欄位是 `format=json` 的；它是不加 `format` 時的預設，保留給既有程式。

工作還沒結束回 `409`；整份讀不了（檔案損壞、超過頁數）也回 `409` 並附原因。

`pages[]` 的每一項有 `page`、`status`、`error`、`text`、`width`、`height`，其餘欄位與 [Chat Completions 的回應](api.md#response_format-為-json_object-時)相同，另有：

| 欄位 | 意義 |
| :--- | :--- |
| `decoder` | `hybrid-ocr` 的爭議行怎麼處理：`used`（送了解碼器）、`not-needed`、`off`（設定關閉）、`absent`（沒有完整版權重） |
| `parse_status` | 結構化 `task` 的解析結果，`repaired` 表示拿掉了不完整的欄位，`invalid` 表示 `text` 不是合法結構 |
| `review` | 這一頁要人工看的處數 |

主金鑰另看得到逐頁的 [`model_versions`](api.md#模型版本)：讀到一半時服務更新過的文件，各頁的版本可能不同。沒讀成的頁沒有這個欄位。

### 待覆核

`review[]` 列出爭議與被蓋住的地方，信心值低的行不在其中（`review_lines` 也不算），要看 [`format=document.v1` 的 `review`](document-format.md#爭議與覆核)。不確定的字寫成 `⟦甲|乙⟧`；[被印章壓到](ocr-models.md#印章壓到的字)、被另一張紙蓋住或[金額日期對不上](document-format.md#核對的警告)的行整行列入，不一定有標記：

```json
{"page": 2, "line": 7, "text": "無機⟦懂泥|護藻⟧", "bbox": [458, 414, 790, 504]}
```

`sikadeer-ocr` 與 `kv` 沒有行框，`bbox` 是 `null`；讀取沒有正常結束的頁列一筆 `line: 0`。**清單是空的不代表全對**：[實測](ocr-evaluation.md)有自信但讀錯的情況很少，但重要欄位仍要抽驗。

## 5. 刪除

```bash
curl -s -X DELETE http://127.0.0.1:4000/v1/documents/$ID -H "Authorization: Bearer $OCR_API_KEY"
```

進行中的工作會停下，原始檔與結果一併刪除。`"deleted": true` 表示檔案已經不在資料夾裡，`record` 是這次刪除的簽章紀錄。

磁碟拒絕刪檔時回 `500`：結果已刪除、工作也查不到了，但原始檔還在。服務每分鐘再試一次；重送同一個 `DELETE`，回 `200` 或 `404` 就是刪掉了。紀錄要等檔案真的刪掉才有。

### 刪除紀錄

每份不在了的文件都留一筆紀錄，不論是呼叫端刪的還是到期刪的，保存 1825 天（`DOCUMENTS_RECORD_DAYS`）。刪掉之後隨時可以取：

```bash
curl -s http://127.0.0.1:4000/v1/documents/$ID/deletion-record -H "Authorization: Bearer $OCR_API_KEY" > record.json
```

```json
{"statement": "{\"bytes\":48213,…}", "signature": "-----BEGIN SSH SIGNATURE-----\n…", "key_id": "SHA256:…"}
```

`statement` 是被簽的原文，本身是 JSON：

| 欄位 | 內容 |
| :--- | :--- |
| `id` | 文件編號 |
| `sha256`、`bytes` | 原始檔的雜湊與大小；升級到有紀錄的版本之前收的文件，`sha256` 是 `null` |
| `reason` | `requested`（呼叫端要求）或 `expired`（到期） |
| `created_at`、`file_deleted_at`、`results_deleted_at` | Unix 時間：收件、原始檔已不在、結果刪除 |
| `covers`、`not_covered` | 這筆紀錄涵蓋與不涵蓋什麼 |

簽章內容不含檔名與呼叫者；伺服器在旁邊另存擁有者代號（金鑰的使用者 ID，沒有就是金鑰的雜湊），只用來讓送件的呼叫者才取得到。還沒刪的文件回 `409`。

**驗證**不需要連伺服器。公鑰 `record-key.pub` 要另外向管理員索取，不要從拿到紀錄的同一條管道拿。`jq` 是 macOS 15 起內建的：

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

看到 `Good "deletion-record" signature` 才算通過。

**它不是銷毀證明。** 簽章表示持有這台伺服器私鑰的人聲明過這段內容，而且之後沒被改過。它不能證明沒有備份、快照或人工複本，也不能證明 SSD 上的區塊已清除；時間是伺服器自己的時鐘。紀錄內容在刪除當下寫定，簽章是在取用時做的。

**管理員**用下面的指令取出公鑰交給呼叫端。私鑰 `record-key` 在同一個資料夾，服務第一次啟動時產生，不進 Time Machine；遺失時會產生新的一把，之後取的紀錄要用新公鑰驗。

```bash
cat "$HOME/Library/Application Support/macos-ai-gateway/documents/record-key.pub"
```

## Webhook

文件做完（`completed` 或 `failed`）時，伺服器 `POST` 一則事件到呼叫者登記的網址，依 [Standard Webhooks](https://github.com/standard-webhooks/standard-webhooks) 簽章，OpenAI SDK 的 `client.webhooks.verify_signature` 可以直接驗。事件只說哪份文件、結果如何與你的 `metadata`，**不含檔名與辨識文字**；格式與驗章範例見[串接規格書](integration-spec.md#webhooks)。

網址由管理員在伺服器上登記，請求裡不能指定。一個 `user_id` 一個網址，所以金鑰要帶 `user_id`（建法見[管理員手冊](admin-manual.md#5-文件共用與通知)）：

```bash
scripts/webhook.sh set alice https://hooks.example.com/ocr
```

```bash
scripts/webhook.sh test alice
```

`set` 不直接印出簽章密鑰（免得留在終端機紀錄與日誌），而是印出一行讀取它的 `jq` 指令；執行後把密鑰經安全管道交給接收端。再 `set` 一次只改網址，加 `--rotate` 換密鑰。`list` 列出、`remove alice` 移除。登記不用重啟服務，只對之後完成的文件生效。

- 網址要 `https://`（只有本機測試可用 `http://127.0.0.1`）；不跟隨轉址，不走系統 proxy。
- 沒回 `2xx` 時在 5 秒、30 秒、2 分、10 分、1 小時、3 小時後重送，之後放棄並記一行警告。服務重啟不會遺失。
- 文件被刪除或到期後不再送。同一事件可能收到多次，用 `webhook-id` 去重。

## 可執行的範例

| 檔案 | 需要 |
| :--- | :--- |
| [`services/ocr/examples/documents.py`](../../services/ocr/examples/documents.py) | Python 標準函式庫；含冪等鍵、SSE 重連、`429` 退避 |
| [`services/ocr/examples/documents.sh`](../../services/ocr/examples/documents.sh) | 只用 macOS 內建的 `curl` 與 `plutil` |

```bash
OCR_API_KEY=sk-... python3 services/ocr/examples/documents.py scan.pdf --format markdown
```

## 伺服器怎麼處理

- **排隊**：批次頁面等到有空的工作程序才進場，最多佔一個等待位置，不會把即時請求擠掉。完整版佇列滿時批次工作**等待**，不會跳過爭議行解碼。
- **公平**：多個呼叫者輪流，一份長文件不會擋住別人。
- **重試**：工作程序當掉、逾時或用太多記憶體，該頁再試 1 次；連續兩頁都這樣，就不再讀這份文件其餘的頁，已讀完的頁保留結果。其他未預期的錯誤最多試 3 次；檔案本身的問題不重試。
- **續跑**：服務重啟後接著做，已完成的頁不重讀。
- **保存**：原始檔在工作結束時刪除；結果保存 24 小時（自完成起算）後自動刪除，未完成超過時限也刪除。服務沒在跑時不會刪，下次啟動才補做。
- **紀錄**：刪除紀錄留在同一個資料庫，超過 `DOCUMENTS_RECORD_DAYS` 才清掉。
- **隱私**：檔案與結果只存在 OCR 服務自己的資料夾（[位置](configuration.md)），不寫進閘道資料庫與日誌。`scripts/backup.sh` 不備份它們，服務啟動時也把這個資料夾排除在 Time Machine 備份之外。寫進硬碟的內容以每份文件自己的金鑰加密，接收中的檔案只在記憶體，見[落地加密](security.md#文件-api-的落地加密)。刪除是清掉金鑰與檔案，不是抹除 SSD 上的區塊。

## 限制

| 項目 | 預設 | 超過時 |
| :--- | :--- | :--- |
| 檔案大小 | 50 MB | `413` |
| 頁數 | 200 | 工作 `failed` |
| 每個呼叫者未完成的工作 | 20 | `429` 與 `Retry-After` |
| 全部未完成的工作 | 100 | `429` 與 `Retry-After` |

可調整，見[設定](configuration.md#settingsenv)。另外：

- 上傳（`POST`）與清單（`GET /v1/documents`）不套用閘道的速率與預算限制，上傳由上表的上限把關；指定 `{id}` 的查詢與刪除會套用 RPM 限制。
- 停用或撤銷的金鑰最多再有效 30 秒。
- 一台伺服器一份工作資料庫，不支援多台分攤。

## 錯誤

格式是 `{"error": {"message": "...", "type": "...", "param": null, "code": "...", "retryable": false, "retry_after": null}}`，依 `code` 分支（[代碼表](document-format.md#錯誤)）。

| 狀態 | 意義 |
| :--- | :--- |
| 400 | 檔案是空的，或模型不支援該 `task` |
| 401 | 沒有金鑰、金鑰無效、停用或過期 |
| 403 | 金鑰沒有文件權限（見第 1 節），或不准用該模型（`task=redact` 要 `redact`） |
| 404 | 沒有這個工作（含別人的） |
| 409 | 還沒完成、整份讀不了，或還沒刪所以沒有紀錄 |
| 413 | 檔案太大 |
| 415 | 不是支援的格式 |
| 422 | 欄位值（含 `metadata`）不合法，或 `Idempotency-Key` 配了不同的請求 |
| 429 | 未完成的工作太多，或超過金鑰的 RPM |
| 500 | 閘道連不到 OCR 服務；`DELETE` 時是原始檔還刪不掉 |
| 503 | 缺模型權重、閘道暫時無法確認金鑰，或紀錄暫時簽不了 |
