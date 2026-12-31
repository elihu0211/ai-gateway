# macos-ai-gateway-client

給透過閘道讀頁面的應用程式用的 OCR 介面客戶端。它只使用 [API](../../docs/zh-TW/api.md)：回傳有型別的結果、退避重試，以及呼叫端可以分支處理的錯誤。只用標準函式庫，需要 Python 3.11 以上。

```python
from aigw_client import OcrClient

client = OcrClient("https://ocr.example.org", api_key)
reading = client.read(png_bytes, banned_chars="凈", char_boxes=True, word_boxes=True)
for line in reading.lines:
    print(line.text, line.status, [c.polygon for c in line.chars])
```

每行的 `words` 是以空白分開的詞與它們的框（[詞框](../../docs/zh-TW/api.md#詞框)），把字配進表格時用它。`word_boxes=True` 表示沒有詞框就算錯（舊版閘道拋 `InvalidResponse`）。

`pp-ocr` 與 `hybrid-ocr` 讀翻拍頁前會先攤平，`reading.dewarped` 會標明；`dewarp=False` 照原樣讀。

在 `pp-ocr` 或 `hybrid-ocr` 用 `task="json"`（或 `"markdown"`）時，`reading.regions` 列出版面區域（`text`、`table`、`seal`、`image` 等）與它們在原送出影像上的框。

安裝時固定到某個標籤：`macos-ai-gateway-client @ git+https://github.com/<owner>/macos-ai-gateway@<tag>#subdirectory=clients/python`。

下列事情留在應用程式裡，因為取決於它自己的資料與政策：以影像雜湊做快取、每個案件的預算、斷路器、讀不出的頁面代表什麼，以及稽核紀錄。

## 整份 PDF

`read_file` 把檔案原樣上傳到[文件 API](../../docs/zh-TW/documents-api.md)，等它讀完再回傳。伺服器把頁面轉成圖再讀；除了 `apple-vision`，每個引擎還會先把頁面轉正：

```python
document = client.read_file(pdf_bytes)  # 影像：client.read_file(png_bytes, "image/png")
for page in document.pages:
    if page.review:
        print(page.page, "整頁要看")
    for line in page.lines:
        if line.review:
            print(page.page, line.bbox, line.text, line.alternatives)
```

| 型別 | 欄位 |
| :--- | :--- |
| `Document` | `model`：讀它的引擎，一般金鑰是 `None`；`pages`；`redactions`，沒給 `redact` 時是空的 |
| `Redaction` | `page`；`type`，例如 `tw_id`；`bbox`：要遮的範圍，以原送出頁面的像素計 |
| `Page` | `page`：在檔案中的頁碼，從 1 起算；`width`、`height`、`rotation`；`text`；`lines`；`review`：有疑慮但指不出是哪一行，或讀取被截斷時為真 |
| `DocumentLine` | `text`；`confidence`，引擎沒給時是 `None`；`bbox`：轉正前、原送出頁面上的像素；`review`；`alternatives`：兩個讀取器不一致時各自讀到的內容；`status`：`hybrid-ocr` 兩個讀取器的比對結果 `agreed`、`resolved` 或 `review`，只有一個讀取器或閘道還不提供時是 `None`；`words`：同 `Line.words`；`chars`：要求 `char_boxes` 時同 `Line.chars`，否則 `None`；`polygon`：同 `Line.polygon`，引擎沒給時是空的 |

- 讀法由閘道決定，不用指定模型；要指定時才給 `OcrClient(model=…)`。`read()` 走的 Chat Completions 規定要有模型，沒給時送 `hybrid-ocr`。
- `banned_chars`、`char_boxes`、`word_boxes` 與 `read()` 相同，逐行結果在 `page.lines`。
- `redact=("tw_id", "arc", "passport")` 會用同一次讀取指出這類資料的位置，文字與行仍然保留原內容。太舊、不會找的閘道會拋出 `InvalidResponse`，不會當成乾淨的頁面放過。
- `task` 預設 `text`；`dpi`（72 到 300，預設 200）是 PDF 轉圖的解析度。
- 客戶端代你輪詢直到完成，取回結果後刪除伺服器上的文件。`timeout` 是整個呼叫的等待上限。
- 一份最多 200 頁、50 MB，超過時以 `Rejected` 或 `Unread` 回報。客戶端不會自動拆檔。
- 只要有一頁讀不出來，整個呼叫以 `Unread` 失敗。
- `sikadeer-ocr` 沒有行，`lines` 是空的。任務 `kv` 的 `text` 是空的，它的欄位這個客戶端不回傳。
- 頁面或其中一行有 `review` 時，`page.text` 不算確認過。
- 要不要人看，看 `line.review`，不是 `line.status`。`agreed` 不代表正確，`resolved` 的行也可能錯：見[各值的意思](../../docs/zh-TW/document-format.md#行的-status)。

## 從別台機器呼叫

用透過 [Cloudflare Tunnel](../../docs/zh-TW/deploy-server.md#10-讓其他機器連入) 公開的位址：

```python
client = OcrClient("https://ai.example.com", api_key)
```

它的憑證是公開憑證，以系統信任庫驗證；驗不過時，在送出金鑰或頁面之前就拋出 `Untrusted`。若閘道在你自己的代理後面，`ca_file` 指定唯一信任的根憑證，`client_cert` 與 `client_key` 是要出示的用戶端憑證。

金鑰與 `headers` 只送到這個位址。轉址一律不跟隨：當規則把 `http://` 轉到 `https://`，或前面的代理要求先登入時，呼叫以轉址的狀態碼拋出 `Rejected`，不會把任何東西送到轉址目標。

走 [WireGuard](../../docs/zh-TW/deploy-server.md#改用-wireguard) 時用伺服器的 VPN 位址，例如 `http://192.0.2.1:4000`：VPN 已經加密，不需要憑證。

## 錯誤

| 類別 | 狀態 | 是否重試 |
| :--- | :--- | :--- |
| `RateLimited` | 429 | 是，照回應的 `Retry-After` 等待 |
| `Unavailable` | 502、503、504；Cloudflare 的 520 到 524 與 530；連不上、逾時、回應中途斷掉 | 是 |
| `Untrusted` | 憑證驗證失敗，什麼都沒送出 | 否 |
| `Unauthorized` | 401、403；或用戶端憑證不被接受 | 否 |
| `Rejected` | 其他 4xx 與 5xx，包括 Cloudflare 的 525、526；轉址（3xx） | 否 |
| `InvalidResponse` | 200 但內容不是文件所述的結果 | 否 |

全部繼承自 `GatewayError`，帶有 `status`（沒有 HTTP 回應時是 `None`）。HTTP 錯誤的 `str()` 以狀態開頭，例如 `HTTP 530: <none>`；`message` 是閘道回的訊息，不含狀態。

重試前的等待不超過 `max_wait`（未設定時 60 秒），不論 `Retry-After` 要求多久。
