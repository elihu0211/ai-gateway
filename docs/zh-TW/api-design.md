# OCR API 設計提案：讓第三方照一份契約就能接

狀態：2026-12-30 提案；第 1、2 批已實作，第 3 批待決定。給要決定對外 API 走向的人。現行用法以[串接規格書](integration-spec.md)為準；三批都定案後，內容併回規格書，本檔刪除。

## 結論

**不另做一套新 API。** 現有的三個入口就是業界的標準分工，缺的是一致：同一把金鑰在不同入口，會遇到不同的頁碼起點、錯誤代碼與選項寫法。提案是把三個入口收斂成同一份契約，分三批做，路徑維持 `/v1`。第 1 批已統一錯誤與選項寫法，第 2 批補齊長文件的選項，兩個入口都收從 1 起算的 `page_range`。

| 入口 | 角色 | 同樣做法的服務 |
| :--- | :--- | :--- |
| `POST /v1/ocr` | 同步，5 頁內，**第三方的主要入口** | Mistral OCR；LiteLLM、Albert API、LLM Gateway 也用這個形狀 |
| `/v1/documents` | 非同步，長文件：`202`、查狀態、取結果、刪除、webhook | Azure Document Intelligence、LlamaParse、Mathpix、Upstage；其中有 webhook 的是 LlamaParse 與 Mathpix |
| `POST /v1/chat/completions` | 相容層，給已經用 OpenAI SDK 的程式 | OpenAI |

選 Mistral 的形狀當同步入口，是因為它在 AI 閘道之間已經是事實標準，但它不是正式標準。Google、AWS、Azure 的格式綁著各自的簽章、儲存空間或版本參數，照抄也接不上它們的 SDK。

## 主流服務怎麼做

2026-12-30 查了 16 個服務的官方文件或 OpenAPI 檔，連結在[最後](#依據)。表中的「專門廠商」是那裡列的 8 家文件解析廠商。

| 設計點 | 業界做法 | 本專案 |
| :--- | :--- | :--- |
| 認證 | Bearer 最常見；AWS、騰訊、阿里要簽章 | 符合 |
| 送檔 | 8 家專門廠商都收 multipart，5 家另收網址；三大雲收 base64 | 符合，刻意[不收網址](#不做的事) |
| 長文件 | 先回工作 ID 再查：專門廠商 7 家、三大雲都有 | 符合，`202`＋`Location`＋`Retry-After` |
| 頁碼 | 多數從 **1** 起算：Google、[Azure](https://learn.microsoft.com/en-us/rest/api/aiservices/document-models/analyze-document)、Mathpix、Reducto；[LlamaParse 第 2 版從 0 改成 1](https://developers.llamaindex.ai/llamaparse/parse/guides/migration-v1-to-v2/)。從 0 起算的是 Mistral、Datalab | **不一致**：同名的 `pages`，`/v1/ocr` 從 0，`/v1/documents` 從 1 |
| 座標 | 沒有共識：像素、0 到 1 的比例、點、英寸都有 | 原圖像素、左上原點，附寬高可換算 |
| 信心值 | 多數 0 到 1；Textract、騰訊、阿里是 0 到 100 | 符合，0 到 1 |
| 輸出 | Markdown（專門廠商 7 家）加分類的版面區塊，表格給 HTML（6 家） | 符合 |
| 取欄位 | 用 JSON Schema 指定（專門廠商 5 家） | `/v1/ocr` 有，**`/v1/documents` 沒有** |
| 刪除 | 有非同步工作的 7 家專門廠商都有 `DELETE` | 符合，另有簽章紀錄 |
| 防重送 | 專門廠商的解析端點都沒有；Textract 有 `ClientRequestToken` | 領先，`Idempotency-Key` 照 [IETF 草案](https://datatracker.ietf.org/doc/draft-ietf-httpapi-idempotency-key-header/)回 `422` |
| Webhook | [Standard Webhooks](https://github.com/standard-webhooks/standard-webhooks) 有 OpenAI、Anthropic、Google Gemini 採用；OCR 廠商各簽各的 | 符合 |
| 錯誤 | 沒有共識；OpenAI、Upstage 用 `{"error": {message, type, param, code}}` | 符合，另加 `retryable` 與 `retry_after` |
| 可搜尋的 PDF | Azure（`output=pdf`）、OCR.space、Tesseract | 沒有 |

## 第三方會踩到的問題

第 1 至 4 項與第 9 項已由第 1 批解決，下表是改之前的樣子。這五項改前改後都用鎖定的 LiteLLM 1.114.3 接替身服務實測，SDK 是 Mistral Python 3.14.0 與 OpenAI Python；替身只模擬回應的形狀；改後另接真的模型跑過（M4 Pro，2026-12-30，`uzhi-ocr` 沒有權重，未測）。第 5 至 7 項由原始碼讀出，已由第 2 批解決；第 8 項仍然存在。

| # | 問題 | 第三方看到什麼 | 原因 |
| :--- | :--- | :--- | :--- |
| 1 | 選項無聲消失 | 送 `task=json`、`dpi=300`，回 200，但兩個都沒生效 | LiteLLM 丟掉它不認得的最外層欄位，一定要包進 `extra_body` |
| 2 | `/v1/ocr` 與 Chat Completions 的錯誤無法用程式分支 | `code` 是 `"429"`，真正的 `queue_full` 埋在 `message` 的一段跳脫字串裡 | LiteLLM 重新包裝服務的錯誤 |
| 3 | 佇列滿時，SDK 不知道要等多久 | 服務回的 429 沒有 `Retry-After`，只有 `llm_provider-retry-after`；金鑰上限的 429 本來就有 | 同上。MLX OCR 服務則根本沒給，它的錯誤也沒有固定代碼 |
| 4 | `paddleocr-vl`、`uzhi-ocr` 用 Mistral SDK 會丟例外 | `ResponseValidationError`：缺 `images`、`usage_info` | MLX OCR 服務只回 `pages`、`model`、`seconds` |
| 5 | 6 頁以上的表單要自己分批，才能指定欄位 | `/v1/documents` 沒有 `document_annotation_format`、`stamp_fields`、`redact_entities`、`char_boxes`、`banned_chars`、`dewarp` | 上傳只收 `model`、`task`、`dpi`、`pages`、`metadata` |
| 6 | 頁碼差一頁 | 把 `/v1/ocr` 的 `pages=0-2` 搬到 `/v1/documents` 就錯 | 同名欄位，起點不同 |
| 7 | 兩套結果格式 | `/v1/documents` 預設的 `format=json` 不是 `document.v1` | 較早的格式留作預設 |
| 8 | 去識別化要從聊天訊息裡解 JSON | 塗好的 PDF 是 `content` 字串裡的 base64 | 服務有 `/v1/redact`，閘道沒有公開 |
| 9 | Mistral 的 `image_url: {"url": …}` 寫法被拒 | `400` | LiteLLM 只收字串 |

## 目標契約

### 請求：兩個 OCR 入口用同一組辨識欄位

所有欄位放最外層。`extra_body` 的寫法繼續有效；兩處都給時以 `extra_body` 為準。

| 欄位 | 值 | 現況 |
| :--- | :--- | :--- |
| `model` | 金鑰可用的模型 | 有 |
| `file` 或 `document` | multipart 上傳，或 JSON 的 data URI（只有 `/v1/ocr` 收 JSON） | 有 |
| `page_range` | **新增**，字串，從 1 起算：`"1-3,5"` | 兩個入口的文件只教這個；`pages` 照舊相容，兩者同時給回 `400`。Datalab 有同名欄位但從 0 起算，文件要寫明 |
| `task` | 不變。`/v1/documents` 不給時仍是 `text`，但有 `document_annotation_format` 或 `stamp_fields` 時改用 `markdown`（`sikadeer-ocr` 取欄位時用 `kv`） | 有，第 1 批起可放最外層 |
| `dpi` | 不變 | 同上 |
| `document_annotation_format` | JSON Schema，要取回的欄位 | `/v1/documents` 要補 |
| `stamp_fields`、`redact_entities`、`char_boxes`、`banned_chars`、`dewarp` | 不變 | `/v1/ocr` 有，`/v1/documents` 要補 |
| `metadata`、`Idempotency-Key` | 只有 `/v1/documents` | 有 |

不認得的欄位不報錯，列進 `warnings`（`ignored_<名稱>`），打錯字也看得到；`/v1/ocr` 已經如此。例外是 `bbox_annotation_format`，照舊回 `400`。

仍有兩處差別：`/v1/documents` 不收 HEIC，也不能用 `paddleocr-vl` 與 `uzhi-ocr`。

```bash
curl -s https://ai.example.com/v1/ocr -H "Authorization: Bearer $API_KEY" -F model=hybrid-ocr -F file=@form.pdf -F page_range=1-3 -F dpi=300
```

```bash
curl -s https://ai.example.com/v1/documents -H "Authorization: Bearer $API_KEY" -H "Idempotency-Key: $(uuidgen)" -F model=hybrid-ocr -F file=@contract.pdf -F page_range=1-40 -F 'document_annotation_format=<format.json'
```

### 回應：只教 `document.v1`

`/v1/ocr` 已經是 [`document.v1`](document-format.md) 加上 Mistral 的欄位，不變。`/v1/documents` 的 `format=json` 保留，文件改為只教 `format=document.v1`。預設值不改，因為同一版內不能改既有欄位的意義。

### 錯誤：一種外形，`code` 一種意義（已實作）

```json
{"error": {"message": "queue full (1 jobs), retry later", "type": "rate_limit_error", "param": null,
           "code": "queue_full", "retryable": true, "retry_after": 7}}
```

- 所有入口，包括閘道自己回的 401、403 與 429，都用這個外形。`code` 是固定字串，沿用[現有的代碼表](document-format.md#錯誤)，另加 `rate_limited`（金鑰或團隊到達上限）與 `timeout`（閘道等服務等到逾時）。
- `message` 是服務原本的訊息，不再包 `litellm.…Exception`。
- `retryable` 是 `true` 的錯誤都帶標準的 `Retry-After`，包括閘道連不到服務時的 500。OpenAI 的 SDK 預設就會照它等待，Mistral 的要先設定 `retry_config`。
- `type` 在 429 時一律是 `rate_limit_error`。

### 標頭（已實作）

| 標頭 | 提案 | 依據 |
| :--- | :--- | :--- |
| `x-request-id` | 值與 `x-litellm-call-id` 相同；舊的保留。被金鑰擋下的請求與 `/v1/models` 兩個都沒有，因為 LiteLLM 那時還沒編號 | OpenAI 的 SDK 讀這個名稱，放進例外物件 |
| `Retry-After`、`Location`、`Idempotent-Replayed` | 不變，`Retry-After` 每個入口都有 | RFC 9110 |
| `Deprecation`、`Sunset` | 淘汰時才用，規格書已寫 | RFC 9745、RFC 8594 |

## 分三批做

| 批次 | 內容 | 解決 | 改哪裡 |
| :--- | :--- | :--- | :--- |
| 1. 補相容性漏洞（已實作） | 最外層選項、`image_url` 的物件寫法、統一的錯誤、`Retry-After`、`x-request-id`；MLX 兩個模型補齊必要欄位、改用共用的錯誤格式，不支援的選項列進 `warnings` | 1 至 4、9 | `gateway/api_contract.py`、`services/mlx-ocr/worker.py`、`lib/aigw/errors.py`、`lib/aigw/options.py` |
| 2. 兩個入口對齊 | `/v1/documents` 補齊辨識選項；不認得的欄位列進 `warnings`；兩邊加 `page_range`；文件只教 `document.v1` | 5 至 7 | `services/ocr/documents/`、`services/ocr/worker.py`、`services/ocr/mistral.py` |
| 3. 補常見能力 | 可搜尋的 PDF；去識別化自己的 REST 入口；`document_annotation_format` 支援陣列，用來取品項清單 | 8，其餘是主流服務有而這裡沒有的 | 各自另寫設計 |

每一批都要同時更新 OpenAPI、Postman 集合、中英文規格書與 Python 客戶端。

**第 1 批的兩個決定：**

- **`error.code` 直接改成固定字串，不另加欄位。** 規格書在 2026-12-29 才寫明舊的值，原本也要求先看 HTTP 狀態；另加 `error.reason` 會永遠留著兩個意義相近的欄位。代價是比對 `code == "429"` 的程式會失效。
- **選項在 LiteLLM 讀請求的地方搬，不用公開的 hook。** 公開的 `async_pre_call_hook` 拿到的表單已經解析過：重複的欄位只剩最後一個，`banned_chars=1e5` 變成數字。所以改包私有的 `_parse_ocr_request`；升級後它若變了，閘道不啟動，不會無聲丟掉選項（[升級 LiteLLM](development.md#升級-litellm)）。

**第 3 批的兩項要先另寫設計。** 去識別化的入口先前刻意不做，因為轉送路由要自己驗金鑰，也套不到速率限制與用量（[文件格式](document-format.md#尚未做)），要先解決這三點。可搜尋 PDF 建議照 Azure：上傳時要求 `output=pdf`，完成後以 `format=pdf` 取回。原始檔在工作結束時就刪除，所以不能等到取結果時才產生。這份 PDF 含原始頁面的影像，會跟結果一起保存 24 小時，規格書的保存說明要跟著改。

## 要你決定

**第 3 批要不要做。** 兩項要先各寫一份設計。

## 不做的事

| 不做 | 理由 |
| :--- | :--- |
| 收 `http(s)` 網址 | 伺服器會被指使去連內網。Textract、Document AI、Upstage、Unstructured、ABBYY FineParser 也不收任意網址。代價是 Mistral 官方用網址的範例要改成上傳 |
| 請求裡指定 webhook 網址 | 同樣的風險。維持由管理員登記 |
| `Prefer: wait=N` 之類的同步／非同步合一 | Unstructured 與 Replicate 有，但 `/v1/ocr` 已經負責同步 |
| [RFC 9457](https://www.rfc-editor.org/rfc/rfc9457) 的錯誤格式 | 查過的 AI 與 OCR 廠商都沒有用，SDK 也讀不懂 |
| `RateLimit` 標頭草案 | [第 12 版](https://datatracker.ietf.org/doc/draft-ietf-httpapi-ratelimit-headers/)剛改了參數名稱，語法還不穩定 |
| hOCR、ALTO、PAGE XML | 圖書館與檔案館才需要，等有人要再做 |
| 把版面區塊的 `type` 改成 Mistral 的名稱 | 會改掉既有的值。Mistral SDK 遇到 `doc_title` 等名稱不會壞，但會變成 `UnknownBlock`，要改從 `block.raw["content"]` 讀 |
| `/v2` | 上面的改動都不需要 |

## 依據

| 服務 | 官方資料 |
| :--- | :--- |
| Mistral OCR | [OpenAPI](https://docs.mistral.ai/openapi.yaml) · [限制](https://docs.mistral.ai/resources/known-limitations.md) |
| Google | [Cloud Vision](https://vision.googleapis.com/$discovery/rest?version=v1) · [Document AI](https://documentai.googleapis.com/$discovery/rest?version=v1) |
| AWS Textract | [StartDocumentAnalysis](https://docs.aws.amazon.com/textract/latest/APIReference/API_StartDocumentAnalysis.html) · [非同步作業](https://docs.aws.amazon.com/textract/latest/dg/api-async.html) |
| Azure Document Intelligence | [分析文件](https://learn.microsoft.com/en-us/rest/api/aiservices/document-models/analyze-document) · [規格原始檔](https://github.com/Azure/azure-rest-api-specs/blob/main/specification/ai/data-plane/DocumentIntelligence/routes.tsp) |
| 專門廠商 | [Mathpix](https://docs.mathpix.com/reference/post-v3-pdf) · [LlamaParse](https://api.cloud.llamaindex.ai/api/openapi.json) · [Reducto](https://docs.reducto.ai/openapi.json) · [Datalab](https://www.datalab.to/openapi.json) · [Unstructured](https://docs.unstructured.io/transform/api/parseRun) · [Upstage](https://console.upstage.ai/api/parse/document-parsing) · [ABBYY FineParser](https://docs.abbyy.com/fine-parser/concepts/rest-api) · [OCR.space](https://ocr.space/ocrapi) |
| 中文服務 | [百度](https://cloud.baidu.com/doc/OCR/s/tk3h7y2aq) · [騰訊](https://cloud.tencent.com/document/api/866/33526) · [阿里](https://help.aliyun.com/zh/ocr/developer-reference/api-ocr-api-2021-07-07-recognizealltext) · [PaddleOCR 託管服務](https://ai.baidu.com/ai-doc/AISTUDIO/fml7mozw5) |
| LiteLLM 的 `/ocr` | [說明](https://docs.litellm.ai/docs/ocr) |

臺灣的 OCR 廠商沒有找到公開的 REST 文件。
