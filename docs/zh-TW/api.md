# API

[English](../en/api.md) · **繁體中文**

給寫呼叫端程式的人：選哪個端點、送什麼、回什麼、錯誤怎麼處理。可以直接匯入的範例在 [Postman 集合](postman.md)，機器可讀的定義在 [OpenAPI](../openapi/)（整套對外 API 是 [`gateway.yaml`](../openapi/gateway.yaml)）。要交給第三方的一份文件是[串接規格書](integration-spec.md)。

## 選哪個端點

都在閘道上，用同一把金鑰：

| 要做什麼 | 端點 | 輸入 | 結果 |
| :--- | :--- | :--- | :--- |
| 讀影像或短文件，要座標、版面、[表單欄位](#取回表單欄位)或 Markdown | [`POST /v1/ocr`](#ocr-端點) | 選檔上傳或 base64；影像、PDF、多頁 TIFF，預設最多 5 頁 | 當下回 [`document.v1`](document-format.md) |
| 程式已經用 OpenAI SDK，一次一張影像 | [`POST /v1/chat/completions`](#chat-completions) | base64，一張影像 | 當下回文字，或每行一筆的 JSON |
| 讀長文件，不想掛著連線 | [`/v1/documents`](documents-api.md) | 選檔上傳；整份 PDF 或多頁 TIFF | 先回工作 ID，再輪詢或收事件 |
| 把影像或 PDF 上的個資塗掉 | [`POST /v1/chat/completions`，`model` 是 `redact`](redact-api.md) | base64，一張影像或 20 頁內的 PDF | 塗好的檔案與位置 |

新程式建議用 `/v1/ocr`：不用自己拆頁或轉 base64，結果的欄位也和文件 API 的 `document.v1` 相同。用哪個模型見[模型怎麼選](ocr-models.md)。

## 連線與金鑰

| | |
| :--- | :--- |
| 位址 | 伺服器本機是 `http://127.0.0.1:4000`；其他機器用[對外公開](deploy-server.md#10-讓其他機器連入)的 `https://` 位址。OpenAI SDK 的 `base_url` 要加 `/v1` |
| 金鑰 | `Authorization: Bearer <虛擬金鑰>`。在管理介面的 **Virtual Keys** 建立，可限定模型、預算、速率與到期日；要用文件 API 時以 [`scripts/documents-key.sh`](documents-api.md#1-讓金鑰可以用文件-api) 建立 |
| 可用的模型 | `GET /v1/models`。金鑰綁了還沒在管理介面建立的使用者時，清單是空的，但模型照樣能用 |
| 逾時 | 含排隊可能要數分鐘，呼叫端的逾時請設 600 秒 |

對外位址用公開憑證，程式不用另外設定。經 Cloudflare Tunnel 的請求要在 125 秒內有回應，更久的工作用[文件 API](documents-api.md)。經 WireGuard 時沒有這個限制，位址是 `http://` 加伺服器的 VPN 位址。

### 用 Postman 試

匯入檔案、設定金鑰、上傳圖片與取回表單欄位的步驟，見[用 Postman 呼叫](postman.md)。

## OCR 端點

`POST /v1/ocr` 讀一個檔案，當下回結果。請求與 Mistral 的 OCR API 相容。`apple-vision`、`pp-ocr`、`hybrid-ocr`、`sikadeer-ocr` 與 `auto-ocr` 的回應是 `document.v1` 加上該 API 的欄位。`paddleocr-vl` 與 `uzhi-ocr` 由 MLX OCR 服務回答：只收一張影像，不拆 PDF，選項只有 `task`（`markdown`、`text`、`table`）與 `max_tokens`。回應只有該 API 的欄位（`pages[].markdown`、`dimensions`、`usage_info`、`warnings`）與耗時 `seconds`，不是 `document.v1`；輸出碰到上限時 `warnings` 有 `truncated`。

```bash
curl -s http://127.0.0.1:4000/v1/ocr -H "Authorization: Bearer $OCR_API_KEY" -F model=apple-vision -F file=@samples/form.png
```

### 送什麼

選檔上傳（`multipart/form-data`）或 JSON，二選一：

| 欄位 | 上傳 | JSON | 內容 |
| :--- | :--- | :--- | :--- |
| `model` | 必填 | 必填 | `apple-vision`、`pp-ocr`、`hybrid-ocr`、`sikadeer-ocr`、`auto-ocr`、`paddleocr-vl`、`uzhi-ocr` |
| `file` | 必填 | | PNG、JPEG、TIFF、WebP、BMP、HEIC 或 PDF，依內容辨認。HEIC 只在單張影像時由 OCR 服務解碼；PDF 與多頁 TIFF 的頁面渲染不解 HEIC。`paddleocr-vl` 與 `uzhi-ocr` 只收影像，不解 HEIC |
| `document` | | 必填 | `{"type": "document_url", "document_url": "data:application/pdf;base64,…"}`；影像用 `image_url`，值是字串或 `{"url": "…"}`。不收 `http(s)` 網址 |
| `page_range` | 選填 | 選填 | 要讀哪幾頁，**從 1 起算**的字串：`1-3,5`，和 `/v1/documents` 相同。新程式用這個；不能和 `pages` 一起給 |
| `pages` | 選填 | 選填 | 要讀哪幾頁，**從 0 起算**：`0-2,4` 或 `[0, 1]`，最多 1,000 個字元或 1,000 個數字；不給是全部 |
| `document_annotation_format` | 選填，內容是 JSON 字串 | 選填，物件 | 要取回的表單欄位，見[取回表單欄位](#取回表單欄位) |
| `extra_body` | 選填，內容是 JSON 字串 | 選填，物件 | 下表的選項也可以放在這裡；兩處都給時以這裡為準 |

辨識選項，和其他欄位一樣放在最外層：

| 選項 | 值 | 作用 |
| :--- | :--- | :--- |
| `task` | `markdown`、`text`、`json`、`kv` | 不給是 `markdown`，`apple-vision` 與 `auto-ocr` 是 `text`。`apple-vision` 在 macOS 26+ 且已編譯 `vision-docs-native` 時可做 `markdown` 與 `json`，否則只有 `text`。`auto-ocr` 只有 `text`。各引擎支援哪些見[下面](#請求) |
| `dpi` | 72 到 300，預設 200 | PDF 渲染成影像的解析度 |
| `banned_chars`、`char_boxes`、`dewarp` | | 和 [Chat Completions](#請求) 相同 |
| `stamp_fields` | 1 至 50 個標籤的陣列；上傳時用逗號分開，或重複這個欄位 | 檢查這些欄位有沒有蓋紅章或藍章，見[檢查漏蓋章](#檢查漏蓋章) |
| `redact_entities` | [個資種類](redact-api.md#entities)的陣列，例如 `["tw_id", "arc", "passport"]`；上傳時的寫法同上 | 同時回傳這些個資在頁面上的位置，見[個資的位置](#個資的位置) |

> [!NOTE]
> 這裡沒有的選項與打錯字的欄位不會讓請求失敗，而是列在 `warnings`：`ignored_<名稱>`。例外是 `bbox_annotation_format`，回 400。v2.0.3 以前的閘道會無聲丟掉最外層的選項，要放進 `extra_body` 才有效。

```bash
curl -s http://127.0.0.1:4000/v1/ocr -H "Authorization: Bearer $OCR_API_KEY" -F model=pp-ocr -F file=@scan.pdf -F pages=0-2 -F task=json -F dpi=300
```

一次最多 `OCR_SYNC_MAX_PAGES`（[5](configuration.md#settingsenv)）頁，超過回 413：用 `pages` 分批，或整份交給[文件 API](documents-api.md)。同一個請求的各頁同時讀，最多同時讀的頁數等於讀它的那組程序數，回應仍依頁碼排；每一頁各自排隊，有一頁排不進去或讀不出來，整個請求就回那個錯誤。請求上限 32 MB，以 base64 後的大小計，所以上傳的檔案約在 24 MB 以內。

### 回什麼

```json
{
  "schema": "document.v1",
  "status": "completed",
  "model": "apple-vision",
  "source": {"media_type": "image/png", "sha256": "2f2858cb…", "page_count": 1},
  "pages": [{
    "index": 0, "page": 1, "status": "ok", "width": 900, "height": 420, "rotation": 0,
    "text": "清運登記表（虛構資料）\n姓名\n王小明…",
    "markdown": "清運登記表（虛構資料）\n姓名\n王小明…",
    "lines": [{"id": "p1-l1", "text": "清運登記表（虛構資料）", "confidence": 0.5, "status": null, "review": false,
               "bbox": [296, 22, 616, 60], "polygon": null, "writing": null}],
    "blocks": [], "fields": [],
    "dimensions": {"dpi": 200, "width": 900, "height": 420}
  }],
  "review": [], "warnings": [],
  "usage_info": {"pages_processed": 1, "doc_size_bytes": 20960}
}
```

（節錄。）每個欄位的意義見 [`document.v1`](document-format.md#結構)；讀的時候注意：

- 任何一頁讀不成，整個請求就回錯誤，不給部分結果；要逐頁的成敗就用[文件 API](documents-api.md)。
- `review` 不是空的時，那些行要由人看過，`text` 不能當成已確認的內容。
- `page` 從 1 起算，是原檔的頁碼；`index` 從 0 起算，等於請求裡的 `pages`。

和 `document.v1` 相比，多了 Mistral 格式的欄位：

| 欄位 | 內容 |
| :--- | :--- |
| `pages[].index`、`dimensions` | 頁的索引；寬、高與 `dpi`（影像檔沒有解析度，`dpi` 只對 PDF 有意義） |
| `pages[].markdown` | 一定有值；`task` 不是 `markdown` 時是純文字 |
| `pages[].images` | 固定是空陣列，不回傳裁切的圖 |
| `blocks[].top_left_x` 等四個座標、`content`、`image_id` | 同一個 `bbox` 與內容的另一種寫法 |
| `usage_info` | 讀了幾頁、檔案大小 |
| `document_annotation` | 要求欄位時是一個 JSON 物件的字串，見下節；否則是 `null` |

### 取回表單欄位

`document_annotation_format` 收一份 JSON Schema，把表單欄位填成一個 JSON 物件，回在 `document_annotation`。寫法與 [Mistral OCR 的 document annotation](https://docs.mistral.ai/studio/document-processing/annotations) 相同，所以回來的是**字串**，要再解析一次。

```bash
cat > format.json <<'EOF'
{"type": "json_schema", "json_schema": {"name": "waste_form", "schema": {
  "type": "object",
  "properties": {
    "name": {"type": "string", "title": "姓名"},
    "weight_kg": {"type": "number", "title": "重量"},
    "plate": {"type": "string", "title": "車號"}
  }
}}}
EOF
curl -s http://127.0.0.1:4000/v1/ocr -H "Authorization: Bearer $OCR_API_KEY" -F model=hybrid-ocr -F file=@samples/form.png -F 'document_annotation_format=<format.json' | jq -c '(.document_annotation | fromjson), .warnings'
```

```json
{"name": "王小明", "weight_kg": 230, "plate": null}
[{"page": 1, "code": "annotation_missing", "field": "plate"}]
```

不知道表單上有哪些欄位時，schema 不列屬性就會取回全部，鍵是表單上的標籤：

```json
{"type": "json_schema", "json_schema": {"name": "form", "schema": {"type": "object", "additionalProperties": {"type": "string"}}}}
```

和 Mistral 不同的是值怎麼來：那裡由語言模型寫，這裡只取頁面上讀到的欄位（`pages[].fields`），用標籤對應，不推論也不改寫。

| 規則 | 內容 |
| :--- | :--- |
| 欄位從哪裡來 | 表格裡標籤右邊那一格，以及「標籤：內容」這樣的行。標籤在上、內容在下的表格，以及品項清單，都不會變成欄位 |
| 怎麼對應 | 拿屬性名稱、`title`、`description` 去比標籤：先找相同的，再找一方包含另一方的，最後找差一兩個字的。後兩種會列出 `annotation_label` |
| 同一標籤出現在兩組 | 鍵前面加上那一組的標題，例如 `產出單位／名稱` |
| 支援的 schema | `string`、`number`、`integer`、`enum`、巢狀的 `object`、可為 `null`（含 SDK 產生的 `anyOf`）、`$ref`；最多 200 個屬性、5 層。陣列與布林值回 400。`format`、`pattern` 等其他關鍵字不檢查 |
| 數字 | 取內容裡唯一的數字，`230 公斤` 是 `230`；有好幾個數字（例如日期）就是 `null` |
| 找不到、或有兩種答案 | `null`，schema 寫必填也一樣 |

要人注意的欄位列在 `warnings`，`field` 是屬性的路徑：

| `code` | 意義 |
| :--- | :--- |
| `annotation_review` | 有值，但辨識器彼此不同意、信心值低於 0.5，[被印章壓到](ocr-models.md#印章壓到的字)，或[和別的金額對不上](document-format.md#核對的警告)，要由人核對 |
| `annotation_label` | 頁面上的標籤和要求的不完全相同，實際用的在 `labels` |
| `annotation_missing` | 頁面上沒有這個標籤 |
| `annotation_ambiguous` | 有好幾個欄位都符合而且內容不同，列在 `labels` |
| `annotation_type` | 有內容，但不是要求的數字或 `enum` 裡的值 |
| `annotation_repeated` | 沒列屬性時，同一標籤又出現一次；全部的值在 `pages[].fields` |

用 `hybrid-ocr`：兩個辨識器互相核對，不一致就有 `annotation_review`。`pp-ocr` 較快但只讀一次，只有信心值低於 0.5 或被印章壓到的欄位會有提示，其他讀錯而信心值高的不會。沒有表格也沒有冒號的表單改用 `task=kv`，由完整模型找欄位；`sikadeer-ocr` 固定用這種。`apple-vision` 不能取回欄位。

### 個資的位置

要文字、也要知道哪些地方該遮，就加上 `redact_entities`：頁面只讀一次，位置在 `redactions`。規則與 [`redact` 模型](redact-api.md)是同一套。適用 `pp-ocr` 與 `hybrid-ocr` 的 `text`、`markdown` 與 `json`，其他組合回 400。

```bash
curl -s http://127.0.0.1:4000/v1/ocr -H "Authorization: Bearer $OCR_API_KEY" -F model=pp-ocr -F file=@scan.pdf -F redact_entities=tw_id,arc,passport | jq '{redact_entities, redactions}'
```

```json
{
  "redact_entities": ["tw_id", "arc", "passport"],
  "redactions": [{"page": 1, "type": "tw_id", "source": "text", "bbox": [863, 83, 1159, 147]}]
}
```

- **只給位置，不遮也不刪。** `text`、`lines` 與 `markdown` 仍有原來的內容，要不要留由呼叫端決定。要直接拿到塗好的檔案，用 `redact` 模型。
- **先看 `redact_entities` 在不在。** 回應列出找過的種類；沒有這個欄位表示服務版本太舊、根本沒找，不能當成「頁面上沒有個資」。
- **姓名與地址只用規則找**，不問 Apple 模型：姓名要有標籤，地址要有路名與門牌。所以要求 `name` 時每頁都有警告 `names_unchecked`，要求 `address` 時是 `addresses_unchecked`。
- **攤平過的翻拍頁只讀一次**，`redact` 模型會讀兩次，兩次找到的都塗。這種頁面用 `redact` 比較不會漏。

### 檢查漏蓋章

把該蓋章的欄位寫進 `stamp_fields`，用表單上印的標籤。適用 `pp-ocr` 與 `hybrid-ocr` 的 `markdown`（這裡的預設）與 `json`，其他組合回 400。

```bash
curl -s http://127.0.0.1:4000/v1/ocr -H "Authorization: Bearer $OCR_API_KEY" -F model=pp-ocr -F file=@samples/form.png -F stamp_fields=姓名,收受單位確認章 | jq '{stamps, stamp_checks}'
```

第一欄有章、第二欄沒有章的表單，回應像這樣：

```json
{
  "stamps": [{"id": "p1-s1", "page": 1, "bbox": [354, 419, 505, 572], "color": "red", "confidence": null}],
  "stamp_checks": [
    {"field": "姓名", "status": "stamped", "page": 1, "label": "姓名", "bbox": [43, 458, 1058, 535], "stamp_ids": ["p1-s1"], "review": false},
    {"field": "收受單位確認章", "status": "missing", "page": 1, "label": "收受單位確認章", "bbox": [4, 305, 267, 342], "stamp_ids": [], "review": true}
  ]
}
```

| `status` | 意思 | `review` |
| :--- | :--- | :--- |
| `stamped` | 這一欄有紅章或藍章，顏色在 `stamps` 的 `color` | `false` |
| `missing` | 頁面上有這個標籤，欄內沒有找到紅章或藍章 | `true` |
| `unknown` | 找不到這個標籤（`page` 是 `null`），或分不清章屬於哪一欄 | `true` |

| 規則 | 內容 |
| :--- | :--- |
| 欄位的範圍 | 表格裡是標籤那格與右邊那格，標籤在上方時是下面那格；表格外是同一行標籤之後，或緊接在標籤下方 |
| 怎麼找標籤 | 和[表單欄位](#取回表單欄位)相同，`label` 是實際找到的文字。只是在句子裡提到的不算 |
| 同一標籤出現多處 | 合成一筆，每一處都有章才是 `stamped` |
| 怎樣算章 | 紅色或藍色、外框大致完整，裡面還有同色的內容；紅色的整塊實心也算。只看顏色與形狀，不用模型，所以 `confidence` 是 `null` |
| 疊放的單據與便利貼 | 章只算給同一張單據上的欄位；便利貼上的章不算 |

它只回答有沒有章，**不判斷是誰的章，也不驗真偽**。黑章、整塊實心的藍章、沒有外框的章與灰階掃描都會回 `missing`；印刷的紅框或藍框裡有同色的字，或很大的紅字、藍字，可能被當成章；兩個章互相重疊時常找不到。[實測結果](ocr-evaluation.md#檢查漏蓋章)。

### 用 Mistral 的 SDK

把 `server_url` 指到閘道，不加 `/v1`：

```python
import base64
from mistralai.client import Mistral

client = Mistral(api_key="虛擬金鑰", server_url="http://127.0.0.1:4000", timeout_ms=600_000)
data = base64.b64encode(open("scan.pdf", "rb").read()).decode()
reply = client.ocr.process(
    model="pp-ocr",
    document={"type": "document_url", "document_url": f"data:application/pdf;base64,{data}"},
    pages=[0, 1],
)
for page in reply.pages:
    print(page.index, page.markdown)
```

該 API 有、這裡沒有的選項：

| 選項 | 行為 |
| :--- | :--- |
| `bbox_annotation_format` | 回 400，不描述圖片 |
| `document_annotation_prompt` | 沒有作用，會列在 `warnings`；要哪個欄位用 `title` 或 `description` 說明 |
| `include_image_base64`、`table_format`、`confidence_scores_granularity` 等 | 照常讀，並在 `warnings` 列出 `ignored_<選項>` |
| `include_blocks` | 不需要，有版面時一定回 `blocks` |

## Chat Completions

`POST /v1/chat/completions` 是 OpenAI 相容的介面，任何 OpenAI SDK 都能用。

### 請求

每個請求恰好一張影像，以 base64 data URI 放在 `image_url`。不抓網址，不收 PDF。

| 欄位 | 值 | 作用 |
| :--- | :--- | :--- |
| `model` | `apple-vision`、`pp-ocr`、`hybrid-ocr`、`sikadeer-ocr`、`auto-ocr`、`paddleocr-vl`、`uzhi-ocr` | 挑引擎（[怎麼選](ocr-models.md)） |
| `task`（OpenAI SDK 放 `extra_body`） | `text`（預設）、`markdown`、`json`、`kv` | `markdown`、`json`：`pp-ocr` 與 `hybrid-ocr` 用版面與表格模型組合辨識出的行，不經語言模型；`sikadeer-ocr` 由完整版整頁處理；`apple-vision` 在 macOS 26+ 且已編譯 `vision-docs-native` 時走原生文件辨識。`kv` 只限 `hybrid-ocr` 與 `sikadeer-ocr`。`auto-ocr` 只有 `text` |
| `banned_chars`（放 `extra_body`） | 字串，最長 20,000 字 | `pp-ocr`、`hybrid-ocr`（`text`、`markdown`、`json`）：所有讀取器都不寫這些字，疊加在 `OCR_LANGUAGES` 已排除的簡體字之上。用於模型會混淆的地區用字，例如臺灣的「凈」。字表由呼叫端持有，閘道不內建任何地區字表。給爭議行第三讀的解碼器是逐字生成，無法限定字表：讀法含禁字時視同沒有讀到，該行維持標記 |
| `char_boxes`（放 `extra_body`） | `true` 或 `false`（預設） | `pp-ocr`、`hybrid-ocr`（`text`、`markdown`、`json`）：加上 `lines[].chars`，見下 |
| `dewarp`（放 `extra_body`） | `true`（預設）或 `false` | `pp-ocr`、`hybrid-ocr`（`text`、`markdown`、`json`）：翻拍的頁面先[攤平](ocr-models.md#翻拍的頁面)再讀；`false` 照原樣讀 |
| `response_format` | `{"type": "json_object"}` 或 `{"type": "json_schema", "json_schema": {…}}` | `content` 改為 JSON 字串：整份辨識結果，或照你的 Schema 填好的欄位，見下 |
| `stream` | `true` 或 `false`（預設） | 以 SSE 回應，見下 |
| `stream_options` | `{"include_usage": true}` | 串流最後多一個帶 `usage` 的區塊 |

OCR 服務的影像格式為 PNG、JPEG、TIFF、WebP、BMP，以及經 macOS ImageIO 解碼的 HEIC；其他格式回 400。`paddleocr-vl`、`uzhi-ocr` 與 `redact` 不解 HEIC。會先依 EXIF 轉正。透明的部分鋪上白底，內容是淺色字時鋪黑底；16 位元與浮點的灰階降到 8 位元；CMYK、調色盤、1 位元照常轉換。請求上限 32 MB，影像上限 5000 萬像素（[可調](configuration.md#settingsenv)）。

### 回應

標準的 `chat.completion`，辨識結果在 `choices[0].message.content`。

- `finish_reason` 為 `length` 代表模型輸出重複或超長，該頁要人工看。
- `usage` 的 token 數固定是 0。

#### 串流

`stream: true` 時回 `chat.completion.chunk` 事件，最後一行是 `data: [DONE]`，OpenAI SDK 照一般串流讀即可。整頁讀完才開始送，文字在一個區塊裡，**不會比較快看到字**；它的用途是配合只會讀串流的客戶端。錯誤仍以 HTTP 狀態回報，不會出現在串流中途。`redact` 與 MLX OCR 的兩個模型也支援。

#### `response_format` 為 `json_schema` 時

`content` 是照 Schema 填好的物件（JSON 字串），寫法、支援的型別與限制同 `/v1/ocr` 的[取回表單欄位](#取回表單欄位)；警告列在回應最外層的 `warnings`。

- 模型要能找欄位：`pp-ocr`、`hybrid-ocr` 或 `sikadeer-ocr`。`apple-vision`、`auto-ocr` 回 400，`paddleocr-vl` 與 `uzhi-ocr` 不接受。
- 不給 `task` 時，`pp-ocr` 與 `hybrid-ocr` 用 `markdown`，`sikadeer-ocr` 用 `kv`。

```python
reply = client.chat.completions.create(
    model="hybrid-ocr", messages=messages,
    response_format={"type": "json_schema", "json_schema": {"name": "form", "schema": {
        "type": "object", "properties": {"name": {"type": "string", "title": "姓名"}}}}},
)
```

#### `response_format` 為 `json_object` 時

`content` 是 JSON 字串，解開後：

```json
{
  "text": "Delivery note No.2026-1219\nWeight 230 kg, checked\n覆核完成",
  "lines": [
    {"text": "Delivery note No.2026-1219", "confidence": 0.5, "bbox": [37, 44, 649, 98]},
    {"text": "Weight 230 kg, checked", "confidence": 0.5, "bbox": [37, 142, 544, 199]},
    {"text": "覆核完成", "confidence": 0.5, "bbox": [641, 143, 819, 191]}
  ],
  "model_versions": {"apple_vision": "macOS 27.3, revision 3"},
  "engine": "apple-vision",
  "width": 900,
  "height": 240,
  "seconds": 0.054
}
```

| 欄位 | 內容 | 出現在 |
| :--- | :--- | :--- |
| `text`、`engine`、`width`、`height`、`seconds` | 全文、引擎、影像尺寸、耗時 | 全部 |
| `model_versions` | 讀這一頁的模型與版本，見[模型版本](#模型版本) | 全部 |
| `lines[].text`、`confidence`、`bbox` | 單行文字、信心值、像素框 `[x0, y0, x1, y1]`（左上原點） | `apple-vision`、`pp-ocr`、`hybrid-ocr` |
| `lines[].polygon`、`vertical` | 四點多邊形、是否直書。[攤平過的頁面](ocr-models.md#翻拍的頁面)上行在原圖是彎的：`polygon` 是它的四個角，`bbox` 包住整條 | `pp-ocr`、`hybrid-ocr` |
| `lines[].chars` | 有 `char_boxes` 時：該行每個字一筆 `{text, confidence, polygon}`，依閱讀順序，座標是原圖的。`chars` 與該行最終的 `text` 逐字對應，不論文字來自哪個讀取器。位置由 PP-OCRv6 讀法中各字的位置沿行的多邊形切出：仲裁換掉的字取被換掉那個字的位置，PP-OCRv6 漏掉的字與相鄰的字平分那一段（其 `confidence` 是該行的） | `pp-ocr`、`hybrid-ocr` |
| `lines[].marked`、`status`、`agreement` | 覆核標記、`agreed`／`resolved`／`review`、兩讀一致度 | `hybrid-ocr`；`pp-ocr` 只有被印章壓到、或被另一張紙蓋住的行有 `marked` 與 `status: review` |
| `lines[].stamp` | `over`：[印章壓在這行上](ocr-models.md#印章壓到的字)，`status` 一律是 `review`；`text`：這行是那個章自己的字。其他行沒有這個欄位 | `pp-ocr`、`hybrid-ocr` |
| `lines[].sheet`、`cut_off`、`note`、`upward` | [疊在一起的單據](ocr-models.md#疊在一起的單據與便利貼)中的第幾張（1 是最下面）、`true` 表示另一張紙蓋住這行的一部分（`status` 一律是 `review`）、第幾張便利貼、`true` 表示[由下往上的行](ocr-models.md#側躺的行)。不適用的行沒有這些欄位 | `pp-ocr`、`hybrid-ocr` |
| `lines[].contradicted` | 這行的數字與別處不一致，值是[核對的代碼](document-format.md#核對的警告) | `pp-ocr`、`hybrid-ocr` 的 `markdown`、`json` |
| `sheets`、`notes` | 壓在上面的單據與便利貼的位置：`{sheet, polygon}`、`{note, polygon}`；沒有就沒有這個欄位 | `pp-ocr`、`hybrid-ocr` |
| `warnings` | 核對出的不一致：`{code, labels}`；沒有就沒有這個欄位 | `pp-ocr`、`hybrid-ocr` 的 `markdown`、`json` |
| `lines[].readings` | 各讀取器的原始讀法：`pp_ocrv6`、`sikadeer_flash`（含不確定字的位置），送第三讀的行另有 `sikadeer_decoder` | `hybrid-ocr` |
| `lines[].differences` | 不一致的片段與兩邊信心 | `hybrid-ocr` |
| `review`、`escalated` | 仍需覆核的行數、送解碼器的行數 | `hybrid-ocr`；`pp-ocr` 只有 `review` |
| `decoder` | 爭議行怎麼處理：`used`、`not-needed`（沒有要送第三讀的行）、`off`、`absent`、`busy`（完整版佇列滿，爭議行保留標記）、`failed` | `hybrid-ocr` |
| `skew_degrees`、`rotation` | 前處理校正的傾斜角度（斜放的頁面依找到的行轉正，最多 45 度）；整頁轉正時逆時針轉了幾度（0、90、180、270）；`kv` 的 `bbox` 相對於轉正後的頁面 | `rotation`：`apple-vision` 以外全部 |
| `quality` | 這一頁好不好讀：`score`、`defects` 與各項量測，欄位見[影像品質](document-format.md#影像品質)；空白頁是 `null` | `apple-vision`、`pp-ocr`、`hybrid-ocr` |
| `regions` | 版面區塊，依閱讀順序：`type`（`doc_title`、`paragraph_title`、`text`、`table`、`seal`、`image`，便利貼是 `note` 等）、`bbox`、`text`，表格另有 `html` | `pp-ocr`、`hybrid-ocr` 的 `markdown`、`json` |
| `fields` | 表單欄位：`key`、`value`、`confidence`、`bbox`、`review`，規則見[取回表單欄位](#取回表單欄位) | `pp-ocr`、`hybrid-ocr` 的 `markdown`、`json` |
| `stop`、`status` | `eos` 正常，`cap`、`loop` 代表被中止；`repaired` 代表拿掉了不完整的欄位，`invalid` 代表結構化輸出不符 schema | `sikadeer-ocr` 與 `kv` |

上面三行都正確，分數全是 0.5。Vision 只回報 0.3、0.5、1.0 三檔，不能拿 `confidence` 當及格線。

`⟦…⟧` 是要人工核對的位置。`hybrid-ocr`：爭議寫成 `⟦PP-OCRv6|Flash⟧`。解碼器與 PP-OCRv6 讀得相同時該行定案、去掉標記；讀得不同時標記不變，它的讀法在 `readings.sikadeer_decoder`。`kv` 的欄位值對不上時為 `⟦值|?⟧`，其 `bbox` 用 0 到 999 的相對座標。`pp-ocr` 與 `sikadeer-ocr` 的 `text` 任務不帶標記。被印章壓到、或被另一張紙蓋住的行在文字裡也不一定有標記，要看 `lines[].status`。

### 範例

curl：

```bash
{ printf '{"model":"apple-vision","messages":[{"role":"user","content":[{"type":"image_url","image_url":{"url":"data:image/png;base64,'; base64 -i samples/hello.png | tr -d '\n'; printf '"}}]}]}'; } | curl -s http://127.0.0.1:4000/v1/chat/completions -H "Authorization: Bearer $OCR_API_KEY" -H "Content-Type: application/json" -d @-
```

Python：

```python
import base64
import json
from openai import OpenAI

client = OpenAI(base_url="http://127.0.0.1:4000/v1", api_key="虛擬金鑰", max_retries=8, timeout=600)
url = "data:image/png;base64," + base64.b64encode(open("samples/hello.png", "rb").read()).decode()
reply = client.chat.completions.create(
    model="apple-vision",
    messages=[{"role": "user", "content": [{"type": "image_url", "image_url": {"url": url}}]}],
    response_format={"type": "json_object"},
)
for line in json.loads(reply.choices[0].message.content)["lines"]:
    print(line["bbox"], line["confidence"], line["text"])
```

`max_retries` 讓 SDK 在 429 時自動退避重送。

`client.py` 把 PDF 逐頁渲染成影像送出：

```bash
uv run --project services/ocr --group client python services/ocr/client.py hybrid-ocr document.pdf
```

已有文字層的頁面不需要 OCR。

## 結果怎麼解讀

兩個端點相同。

### 模型版本

`model_versions` 記下讀這一頁的模型，事後查得出是哪一版權重讀的：

```json
"model_versions": {"pp_ocrv6_det": "sha256:eb13b44b25bb", "pp_ocrv6_rec": "sha256:9c09abf0957f",
                   "orientation": "sha256:af9a0a4f317f", "sikadeer_flash": "sha256:145af5f643f9"}
```

| 鍵 | 模型 | 出現在 |
| :--- | :--- | :--- |
| `pp_ocrv6_det`、`pp_ocrv6_rec` | PP-OCRv6 行偵測、行辨識 | `pp-ocr`、`hybrid-ocr` |
| `sikadeer_flash` | SikaDeer-Flash-OCR | `hybrid-ocr` |
| `sikadeer_full` | 完整版 SikaDeer-OCR | 整頁由完整版讀的請求，以及 `decoder` 為 `used` 的 `hybrid-ocr` |
| `orientation` | 頁面方向 | `apple-vision` 以外，方向模型有裝且啟用時 |
| `dewarp` | UVDoc，[翻拍頁面攤平](ocr-models.md#翻拍的頁面) | `pp-ocr`、`hybrid-ocr`、`auto-ocr` 把這一頁攤平時 |
| `layout`、`table` | 版面、表格 | `pp-ocr`、`hybrid-ocr` 的 `markdown`、`json` |
| `apple_vision` | Apple Vision | `apple-vision` |
| `paddleocr_vl` | PaddleOCR-VL；值是 `null`，它的服務不回報權重 | `auto-ocr` 由它寫出的頁 |

整頁由完整版讀的請求（`sikadeer-ocr`、`kv` 等）只有 `sikadeer_full` 與 `orientation`。

- `sha256:` 之後是權重檔 SHA-256 的前 12 碼，服務載入模型時算的。[`fetch.sh`](../../services/ocr/fetch.sh) 下載的檔案，對得上腳本裡寫的雜湊；更早的版本用 `git log -S 9c09abf0957f -- services/ocr/fetch.sh` 這樣找。完整版的雜湊在它自己的 `models/sikadeer-ocr/SHA256SUMS`，腳本固定的是這個檔案的雜湊。
- 換成自己微調的權重時，回的是那個檔案自己的雜湊，不會顯示成官方版本。
- `apple_vision` 沒有可下載的權重，值是 macOS 版本與 Vision 的 revision。
- `null` 代表用了這個模型但查不出版本。
- 版本相同只代表權重相同；程式版本或 `ocr_config.yaml` 不同，結果仍可能不同。

### 閱讀順序

`lines` 與 `text` 依列排：由上到下，同一列由左到右。直書為主的頁面由右到左。

有框線的表格逐格讀：格子由上到下、由左到右，同一格的多行連在一起，不會被隔壁格的字拆開。只看影像上的框線，不需要版面模型，只有 `pp-ocr` 與 `hybrid-ocr` 這樣做。格線沒有圍成完整的格子、表格旁有同高度的其他文字、直書為主的頁面，以及分成多張單據或有便利貼的頁面，仍依列排。

分欄的頁面逐欄讀，橫跨欄位的標題與頁尾留在原位。只有每一欄都像連續的內文才會這樣做：至少 3 行、各欄寬度相近、多數行寫滿欄寬且不少於 10 個字、行距不大。表單、表格、單據不符合，仍依列排。

**一張影像上左右並排兩份文件**（掃描器上的兩頁、兩張收據）時，`pp-ocr` 與 `hybrid-ocr` 讀完一份再讀另一份，左邊先讀；直書的跨頁先讀右頁。判斷依據有兩個：中間有一條從上到下沒有任何行或框線表格跨過的空白，而且兩邊的列對不起來。表單和表格的空白再寬，兩邊的列仍然對齊，不會被拆開。兩頁都是連續內文時，列對齊也算兩份（[實測](ocr-evaluation.md#一張影像上有兩份文件)）。

這是依座標做的判斷，有四種情況會錯：

- **欄距很窄時**，`pp-ocr` 與 `hybrid-ocr` 可能把左右兩欄偵測成同一行，順序就救不回來；實測欄距約 1.4 個字時會發生，`apple-vision` 不會。
- **兩欄都是長句、列距又緊的表格**會被當成分欄，整欄整欄地讀。
- **兩張收據或表單的列剛好對齊**（例如同一台收銀機印的兩張貼齊擺放）時，會當成一份逐列讀。請一份文件送一張影像。
- **有一行從一份跨到另一份**，或兩份上方有共同的標題時，會當成同一頁。

## 錯誤

```json
{"error": {"message": "queue full (1 jobs), retry later", "type": "rate_limit_error", "param": null,
           "code": "queue_full", "retryable": true, "retry_after": 7}}
```

每個端點都是這個格式，不論是閘道還是後面的服務回的。先看 HTTP 狀態碼，要細分就依 `code` 分支（[代碼表](document-format.md#錯誤)），不要比對 `message`。`retryable` 是 `true` 時一定有 `Retry-After` 標頭，OpenAI 的 SDK 會照它等待；Mistral 的 SDK 要先設定 `retry_config`。

| 狀態 | 意義 | 重試？ | 呼叫端怎麼做 |
| :--- | :--- | :--- | :--- |
| 400 | 請求或影像有問題、`pages` 超出範圍，或模型名稱不存在（金鑰沒有限定模型時） | 否 | 修正後再送 |
| 401 | 金鑰無效 | 否 | 換金鑰 |
| 403 | 金鑰不准用該模型，或模型名稱不存在（金鑰限定了模型時） | 否 | 改模型名或金鑰權限 |
| 408 | 閘道等服務等到逾時 | 否 | 縮小、分批，或改用文件 API |
| 413 | 請求、影像或頁數超過上限 | 否 | 縮小、分批，或改用文件 API |
| 415 | `/v1/ocr`：不是支援的檔案格式 | 否 | 換格式 |
| 422 | `/v1/ocr`：欄位的值不對，例如 `task` 拼錯 | 否 | 修正後再送 |
| 429 | 佇列已滿或排隊太久、沒有記憶體可放請求內文，或金鑰到了上限 | 是 | 退避後重送，並降低併發 |
| 500 | `internal`：服務處理這份檔案時出錯；`unavailable`：閘道連不到服務，例如正在重啟 | 看 `retryable` | 重試一兩次；持續就找維運 |
| 502、503 | 缺權重、工作程序換新中、`redact` 背後的 OCR 服務不通、或資料庫不通 | 是 | 稍後重送；持續就找維運 |
| 503 `Worker at capacity`，或上傳途中斷線 | 閘道手上的請求已達[上限](configuration.md#閘道與存取) | 是 | 退避後重送，並降低併發 |
| 520 至 523、530 | Cloudflare 連不到閘道或通道中斷 | 是 | 退避後重送 |
| 524 | 經 Cloudflare Tunnel 時請求超過 125 秒 | 否 | 改用文件 API |

Cloudflare 自己回的 52x 與 530 不是這個格式。請求編號在回應標頭 `x-request-id`（與 `x-litellm-call-id` 同值），OpenAI 的 SDK 會放進例外的 `request_id`；被金鑰或上限擋下的 401、403、429 沒有編號。

原因與解法見[故障排除](troubleshooting.md#呼叫時的狀態碼)。

## 端點總表

| 位址 | 路徑 | 金鑰 | 說明 |
| :--- | :--- | :--- | :--- |
| 閘道 `:4000` | `POST /v1/ocr` | 要 | [讀影像或短文件](#ocr-端點) |
| | `POST /v1/chat/completions` | 要 | [讀一張影像](#chat-completions)，或[去識別化](redact-api.md) |
| | `/v1/documents` | 要 | 整份 PDF 的非同步辨識與清單，完成時可發 webhook，見[文件 API](documents-api.md) |
| | `GET /v1/models` | 要 | 這把金鑰可用的模型 |
| | `/ui` | 帳密 | 管理介面 |
| | `GET /health/readiness` | 否 | 含資料庫狀態；經 Tunnel 不公開 |
| | `GET /health/liveliness` | 否 | 行程是否活著 |
| | `GET /health` | 管理者 | 向每個模型送真實請求；一般金鑰得到 `403` |
| OCR 服務 `127.0.0.1:8001` | `GET /health` | 否 | 工作程序與佇列；有一組啟動失敗回 503 |
| | `POST /v1/ocr`、`/v1/chat/completions` | 否 | 給閘道與本機除錯；[直連時的差別](document-format.md#怎麼要求) |
| 去識別化服務 `127.0.0.1:8002` | `GET /health` | 否 | 工作程序與佇列；工作程序啟動失敗回 503 |
| | `POST /v1/redact`、`/v1/chat/completions` | 否 | 給閘道與本機除錯；`/v1/redact` 只有直連才有 |
| MLX OCR 服務 `127.0.0.1:8004` | `GET /health` | 否 | 各模型權重是否在 |
| | `POST /v1/ocr`、`/v1/chat/completions` | 否 | `paddleocr-vl`、`uzhi-ocr`；給閘道與本機除錯 |

### 服務健康狀態

```json
{"status": "ok", "fast": "ready", "dual": "ready", "full": "ready",
 "lanes": {"fast": {"slots": 4, "queue": 64, "pending": 0, "done": 0, "rejected": 0, "seconds": 1.0},
           "dual": {"slots": 2, "queue": 32, "pending": 0, "done": 0, "rejected": 0, "seconds": 1.0},
           "full": {"slots": 1, "queue": 16, "pending": 0, "done": 0, "rejected": 0, "seconds": 1.0}},
 "cores": {"total": 8, "used": 0},
 "bodies": {"budget_mb": 2048, "used_mb": 0, "requests": 0, "rejected": 0},
 "merged_jobs": 0}
```

| 欄位 | 意義 |
| :--- | :--- |
| `fast`、`dual`、`full` | 三個行程池：`ready`、`loading`、`absent`（沒有權重）或 `failed` |
| `slots`、`queue` | 工作程序數與可等待的位置 |
| `pending`、`done`、`rejected` | 目前在服務內的數量；啟動以來完成與退回的數量 |
| `seconds` | 單一工作的移動平均耗時 |
| `cores` | `fast` 與 `dual` 共用的核心數，以及目前的工作算占用幾個；每一組隨時都能跑一件，所以 `used` 可能大於 `total` |
| `bodies` | 為請求內文預留的記憶體、占用它的請求數，以及啟動以來退回的數量 |
| `merged_jobs` | 爭議行併進同一次解碼的請求數 |
| `inference` | 只有開啟 `OCR_COREML` 時出現：持有 GPU session 的行程是 `running` 或 `down`。它不在時工作行程用自己的 CPU 讀，所以狀態仍是 `ok` |

工作程序啟動時載入模型失敗，服務 5 秒後換一個新程序再試，再失敗就隔 30 秒試最後一次；同一組一次只換一個。一組裡沒有任何程序是 `ready` 或 `loading` 時，那一組才是 `failed`、`/health` 回 503：可能是正在等下一次重試，也可能是次數用完了。等待重試的程序，在同一組還有別的程序是 `ready` 或 `loading` 時不接工作；整組都失敗時請求照樣送給它們，成功一次就回到 `ready`。次數用完的程序照常接工作。去識別化服務的 `workers` 也一樣。
