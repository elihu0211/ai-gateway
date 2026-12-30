# 租戶手冊：拿到金鑰之後

[English](../en/tenant-guide.md) · **繁體中文**

給剛拿到一把 API 金鑰的人：一分鐘打通第一次呼叫，再依需要讀影像、讀整份文件或塗掉個資。不需要知道伺服器怎麼架的。

| 要做的事 | 章節 |
| :--- | :--- |
| 確認手上的資料齊全 | [1. 你會拿到什麼](#1-你會拿到什麼) |
| 確認金鑰能用 | [2. 第一次呼叫](#2-第一次呼叫) |
| 不寫程式，用畫面操作 | [3. 用 Postman 操作](#3-用-postman-操作) |
| 決定用哪個端點與模型 | [4. 選端點與模型](#4-選端點與模型) |
| 開始串接 | [5. 讀影像或短文件](#5-讀影像或短文件)、[6. 讀整份長文件](#6-讀整份長文件)、[7. 塗掉個資](#7-塗掉個資) |
| 處理錯誤與上限 | [8. 錯誤與重試](#8-錯誤與重試)、[9. 上限](#9-上限) |
| 保管金鑰、回報問題 | [10. 保管金鑰](#10-保管金鑰)、[11. 回報問題](#11-回報問題) |

每個欄位與規則的完整定義在[串接規格書](integration-spec.md)。

## 1. 你會拿到什麼

缺哪一項就向管理員要：

| 項目 | 例子 | 說明 |
| :--- | :--- | :--- |
| 服務位址 | `https://ai.example.com` | 不含 `/v1` |
| 金鑰 | `sk-` 開頭的一串字 | 只給一次，遺失就請管理員重發 |
| 可用模型 | `pp-ocr`、`hybrid-ocr`、`redact` | 也可以[自己查](#2-第一次呼叫) |
| 上限與到期日 | 每分鐘 60 次、90 天 | 見[上限](#9-上限) |
| 文件 API 權限 | 有或沒有 | 要讀超過 5 頁的文件才需要，預設沒有 |

## 2. 第一次呼叫

在 macOS 或 Linux 的終端機執行。先設定位址與金鑰，以下所有範例都用這兩個變數。貼上金鑰時畫面不會顯示，也不會留在指令紀錄：

```bash
export GATEWAY=https://ai.example.com
```

```bash
printf '金鑰: ' && read -rs API_KEY && export API_KEY && echo
```

**查可用的模型。** 列出模型就代表位址與金鑰都對了：

```bash
curl -sS "$GATEWAY/v1/models" -H "Authorization: Bearer $API_KEY"
```

```json
{"data": [{"id": "pp-ocr", "object": "model", "created": 1677610602, "owned_by": "openai"}], "object": "list"}
```

**讀一張圖。** 下載範例表單（虛構資料），再送出去：

```bash
curl -sSO https://raw.githubusercontent.com/elihu0211/macos-ai-gateway/main/samples/form.png
```

```bash
curl -sS "$GATEWAY/v1/ocr" -H "Authorization: Bearer $API_KEY" -F model=pp-ocr -F file=@form.png
```

回應是 JSON，文字在 `pages[0].text`：

```text
清運登記表（虛構資料）
姓名
王小明
身分證字號
A123456789
…
```

沒有成功就看[錯誤與重試](#8-錯誤與重試)。

## 3. 用 Postman 操作

這項服務**沒有給租戶的網頁介面**。想用畫面操作，最接近的是 [Postman](https://www.postman.com/downloads/)：現成的請求都寫好了，選檔、按送出就能看結果。

1. 匯入集合與 `server` 環境檔，步驟見[匯入哪些檔案](postman.md#匯入哪些檔案)。
2. 在右上角選用匯入的環境，打開它填兩個值：

   | 變數 | 填什麼 |
   | :--- | :--- |
   | `gateway` | 服務位址，不加 `/v1` |
   | `api_key` | 你的金鑰 |

3. 打開「0. 確認連線」，送出「這把金鑰可用的模型」。得到 200 就設定好了。
4. 依要做的事選請求，在 **Body** 換成自己的檔案，按 **Send**：

   | 要做什麼 | 資料夾 → 請求 |
   | :--- | :--- |
   | 讀一張圖或短文件 | 1. OCR → 直接選檔上傳 |
   | 取回表單欄位 | 1. OCR → 上傳表單，取回所有欄位 |
   | 讀整份長文件 | 3. 文件 API → 1. 上傳，再依序送 2、4 |
   | 找出個資的位置 | 1. OCR → 上傳檔案，取回文字與個資的位置 |

> [!WARNING]
> 不要按環境的 **Share**，它會把金鑰同步到 Postman 的雲端。

塗好的影像在 Postman 裡是一長串 base64，要直接得到檔案請用[第 7 節](#7-塗掉個資)的程式。欄位表、漏蓋章檢查與排除問題見[用 Postman 呼叫](postman.md)。

## 4. 選端點與模型

### 端點

| 要做什麼 | 端點 | 一次的量 | 結果 |
| :--- | :--- | :--- | :--- |
| 讀影像或短文件 | [`POST /v1/ocr`](#5-讀影像或短文件) | 5 頁內 | 當下回 |
| 讀整份長文件 | [`/v1/documents`](#6-讀整份長文件) | 200 頁、50 MB 內 | 先回編號，做完再取 |
| 塗掉個資 | [`POST /v1/chat/completions`](#7-塗掉個資)，模型 `redact` | 一張影像或 20 頁內的 PDF | 當下回塗好的檔案 |
| 沿用 OpenAI SDK 讀圖 | [`POST /v1/chat/completions`](integration-spec.md#post-v1chatcompletions) | 一張影像 | 當下回 |

### 模型

| 模型 | 什麼時候用 |
| :--- | :--- |
| `hybrid-ocr` | **不確定就用它。** 印刷、手寫、表單都可以，拿不定的字會標成 `⟦甲\|乙⟧` |
| `pp-ocr` | 大量清晰的印刷頁，要快 |
| `redact` | 塗掉個資 |
| 其他 | 見[模型](integration-spec.md#模型) |

只能用管理員開給你的模型，其他的回 403。

## 5. 讀影像或短文件

收 PNG、JPEG、TIFF、WebP、BMP、HEIC（單張）與 PDF。只收檔案內容，不收網址。

```bash
curl -sS "$GATEWAY/v1/ocr" -H "Authorization: Bearer $API_KEY" -F model=hybrid-ocr -F file=@form.png
```

Python（先 `pip install requests`）：

```python
import os
import requests

with open("form.png", "rb") as file:
    reply = requests.post(
        os.environ["GATEWAY"] + "/v1/ocr",
        headers={"Authorization": "Bearer " + os.environ["API_KEY"]},
        data={"model": "hybrid-ocr"},
        files={"file": file},
        timeout=600,
    )
reply.raise_for_status()
result = reply.json()
print(result["pages"][0]["text"])
print("review:", len(result["review"]))
```

先看這幾個欄位：

| 欄位 | 內容 |
| :--- | :--- |
| `pages[].text` | 這一頁的純文字 |
| `pages[].markdown` | 同一頁，表格保留成表格 |
| `pages[].lines[]` | 每一行的 `text`、位置 `bbox` 與 `confidence` |
| `review` | **不是空的時，列出的地方要由人看過** |

### 常用選項

| 要做什麼 | 加上 |
| :--- | :--- |
| 只讀某幾頁，**從 0 起算** | `-F pages=0-1` |
| 只要純文字 | `-F task=text` |
| 同時取得個資的位置 | `-F redact_entities=tw_id,phone` |

打錯名稱的選項不會報錯，而是列在回應的 `warnings`：`ignored_<名稱>`。

### 取回表單欄位

```bash
curl -sS "$GATEWAY/v1/ocr" -H "Authorization: Bearer $API_KEY" -F model=hybrid-ocr -F file=@form.png -F 'document_annotation_format={"type": "json_schema", "json_schema": {"name": "form", "schema": {"type": "object", "additionalProperties": {"type": "string"}}}}'
```

結果在 `document_annotation`，它是 JSON **字串**，要再解析一次：

```json
{"姓名": "王小明", "身分證字號": "A123456789", "聯絡電話": "0912-345-678", "地址": "臺北市信義區松仁路100號7樓", "重量": "230 公斤"}
```

指定欄位名稱與型別、檢查漏蓋章，見 [API](api.md#取回表單欄位)。

## 6. 讀整份長文件

要先有文件 API 權限，沒有時會回 403。流程是上傳、等它做完、取結果、刪除。

**上傳**，記下回應裡的 `id`：

```bash
curl -sS "$GATEWAY/v1/documents" -H "Authorization: Bearer $API_KEY" -H "Idempotency-Key: $(uuidgen)" -F file=@scan.pdf -F model=hybrid-ocr
```

```bash
ID=貼上id
```

**看進度**，`status` 變成 `completed` 或 `failed` 就是結束了：

```bash
curl -sS "$GATEWAY/v1/documents/$ID" -H "Authorization: Bearer $API_KEY"
```

**取結果**，`format` 可以是 `text`、`markdown`、`json` 或 `document.v1`：

```bash
curl -sS "$GATEWAY/v1/documents/$ID/result?format=markdown" -H "Authorization: Bearer $API_KEY"
```

**刪除**：

```bash
curl -sS -X DELETE "$GATEWAY/v1/documents/$ID" -H "Authorization: Bearer $API_KEY"
```

同一件事用 Python 一次做完：

```python
import os
import time
import uuid
import requests

url = os.environ["GATEWAY"] + "/v1/documents"
auth = {"Authorization": "Bearer " + os.environ["API_KEY"]}

with open("scan.pdf", "rb") as file:
    reply = requests.post(url, headers=auth | {"Idempotency-Key": str(uuid.uuid4())},
                          files={"file": file}, data={"model": "hybrid-ocr"}, timeout=600)
reply.raise_for_status()
document = f"{url}/{reply.json()['id']}"

while True:
    reply = requests.get(document, headers=auth, timeout=60)
    reply.raise_for_status()
    if reply.json()["status"] in ("completed", "failed"):
        break
    time.sleep(int(reply.headers.get("Retry-After", 2)))

result = requests.get(document + "/result", params={"format": "markdown"}, headers=auth, timeout=60)
result.raise_for_status()
print(result.text)
requests.delete(document, headers=auth, timeout=60).raise_for_status()
```

| 要知道的事 | 說明 |
| :--- | :--- |
| 保存時間 | 結果在完成後 24 小時自動刪除，需要的自己存 |
| 頁碼 | `pages` **從 1 起算**，和 `/v1/ocr` 不同 |
| 網路中斷，不確定有沒有送到 | 用同一個 `Idempotency-Key` 重送，不會重複處理 |
| 任一頁失敗 | 整份是 `failed`，讀完的頁仍取得到 |
| 不想輪詢 | 請管理員登記你的 HTTPS 網址，做完時會收到通知，見 [Webhooks](integration-spec.md#webhooks) |

## 7. 塗掉個資

送一張影像，拿回塗好的影像。這支程式把 `form.png` 存成 `form.redacted.png`：

```python
import base64
import json
import os
import requests

with open("form.png", "rb") as file:
    page = "data:image/png;base64," + base64.b64encode(file.read()).decode()

reply = requests.post(
    os.environ["GATEWAY"] + "/v1/chat/completions",
    headers={"Authorization": "Bearer " + os.environ["API_KEY"]},
    json={
        "model": "redact",
        "messages": [{"role": "user", "content": [{"type": "image_url", "image_url": {"url": page}}]}],
        "entities": ["tw_id", "phone", "name", "address"],
    },
    timeout=900,
)
reply.raise_for_status()
result = json.loads(reply.json()["choices"][0]["message"]["content"])
with open("form.redacted.png", "wb") as file:
    file.write(base64.b64decode(result["image"].partition(",")[2]))
print(result["counts"], result["name_model"], result["address_model"])
```

| 送出 | 拿回 |
| :--- | :--- |
| ![範例表單，資料是虛構的](../../samples/form.png) | ![姓名、身分證字號、電話與地址已塗黑](../assets/tenant/form.redacted.png) |

- `entities` 不給就是全部種類都找，[種類列表](redact-api.md#entities)。
- `name_model` 或 `address_model` 是 `false` 時，只找了有標籤或固定格式的姓名與地址，漏掉的機會較高。
- PDF 改用 `data:application/pdf;base64,`，結果在 `pdf` 而不是 `image`。

> [!IMPORTANT]
> 它可能漏掉。重要的文件一定要由人看過再外流，見[檢查結果](redact-api.md#檢查結果)。

curl 要自己組 base64，範例見[去識別化 API](redact-api.md#範例)與 Postman 的「4. 去識別化」。

## 8. 錯誤與重試

看 HTTP 狀態碼判斷；要細分就看 `error.code`，它是[固定的字串](document-format.md#錯誤)。不要比對錯誤文字。

| 狀態 | 意思 | 怎麼辦 | 重試 |
| :--- | :--- | :--- | :--- |
| 400、422 | 請求或欄位有問題 | 照訊息修正 | 否 |
| 401 | 金鑰打錯、過期或被停用 | 檢查有沒有貼完整；訊息有 `Expired` 或 `blocked` 就找管理員 | 否 |
| 403 | 不能用這個模型，或沒有文件 API 權限 | 用[可用的模型](#2-第一次呼叫)，或請管理員開通 | 否 |
| 404 | 沒有這份文件，或網址不對 | 檢查 `id`；`GATEWAY` 不要加 `/v1` | 否 |
| 408 | 等太久 | 用 `pages` 分批，或改用文件 API | 否 |
| 409 | 文件還沒做完 | 等狀態變成 `completed` | 完成後 |
| 413 | 檔案太大或頁數太多 | 用 `pages` 分批，或改用文件 API | 否 |
| 415 | 不支援的格式 | 轉成 PNG、JPEG 或 PDF | 否 |
| 429 | 太快，或服務正忙 | 照 `Retry-After` 等；沒有就 1、2、4、8 秒逐次加長 | 是 |
| 500 | 服務出錯 | `retryable` 是 `true` 就同上；不是就試一兩次，持續就回報 | 看 `retryable` |
| 502、503、520 至 523、530 | 暫時不可用 | 同 429 | 是 |
| 524 | 超過 125 秒沒有回應 | 改用[文件 API](#6-讀整份長文件) | 否 |

`requests` 可以自動重試，並照 `Retry-After` 等待。用這個 `session` 代替上面範例的 `requests`：

```python
import os
import requests
from requests.adapters import HTTPAdapter
from urllib3.util import Retry

retry = Retry(total=6, backoff_factor=1, backoff_jitter=1, status_forcelist=[429, 502, 503], allowed_methods=None)
session = requests.Session()
session.headers["Authorization"] = "Bearer " + os.environ["API_KEY"]
session.mount("https://", HTTPAdapter(max_retries=retry))
```

重試上傳文件時一定要帶 `Idempotency-Key`，否則可能重複處理。

## 9. 上限

| 項目 | 預設 | 超過時 |
| :--- | :--- | :--- |
| 每分鐘請求數、同時請求數 | 依你的金鑰 | 429 |
| 請求大小 | 32 MB，檔案約 24 MB | 413 |
| `/v1/ocr` 頁數 | 5 | 413 |
| `redact` 的 PDF 頁數 | 20 | 413 |
| 文件 API | 50 MB、200 頁、同時 20 份未完成 | 413、工作 `failed`、429 |

金鑰的上限與剩餘次數寫在 `/v1/ocr` 的回應標頭：

```bash
curl -sS -D - -o /dev/null "$GATEWAY/v1/ocr" -H "Authorization: Bearer $API_KEY" -F model=pp-ocr -F file=@form.png | grep -i x-ratelimit
```

`api_key` 開頭的是這把金鑰的，`team` 開頭的是你的組織全部金鑰共用的，先用完的先擋。不夠用時請管理員調整。

## 10. 保管金鑰

拿到金鑰的人就能用你的額度；有文件 API 權限時，還能讀你的文件。

| 要 | 不要 |
| :--- | :--- |
| 放在伺服器端的環境變數或密鑰管理服務 | 寫進程式碼、版本庫、網頁前端或手機 App |
| 每個系統用不同的金鑰 | 多個系統共用一把 |
| 用密碼管理器傳遞 | 貼到 email、聊天室或工單 |
| 日誌裡遮掉 `Authorization` 標頭 | 把整個請求原樣記下來 |

**懷疑外洩時，立刻請管理員停用並換一把**，不用等確認。換新金鑰時，請管理員先給新的、你換上之後再刪舊的，服務就不會中斷。

## 11. 回報問題

請求的編號在回應標頭 `x-request-id`，例如：

```bash
curl -sS -D - -o /dev/null "$GATEWAY/v1/ocr" -H "Authorization: Bearer $API_KEY" -F model=pp-ocr -F file=@form.png | grep -i x-request-id
```

給管理員這四項：編號、時間、端點與狀態碼。**不要附金鑰或文件內容。**

被金鑰或上限擋下的回應（401、403、429）與 `/v1/models` 沒有編號，改附錯誤訊息。
