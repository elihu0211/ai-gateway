# Tenant guide: you were given a key

**English** · [繁體中文](../zh-TW/tenant-guide.md)

For someone who was just handed an API key: make a first call within a minute, then read images, read whole documents or paint out personal data. You do not need to know how the server is built.

| Task | Section |
| :--- | :--- |
| Check that you have everything | [1. What you receive](#1-what-you-receive) |
| Check that the key works | [2. Your first call](#2-your-first-call) |
| Work on screen, without code | [3. Work in Postman](#3-work-in-postman) |
| Decide on an endpoint and a model | [4. Choose an endpoint and a model](#4-choose-an-endpoint-and-a-model) |
| Start integrating | [5. Read an image or a short document](#5-read-an-image-or-a-short-document), [6. Read a long document](#6-read-a-long-document), [7. Paint out personal data](#7-paint-out-personal-data) |
| Handle errors and limits | [8. Errors and retries](#8-errors-and-retries), [9. Limits](#9-limits) |
| Keep the key safe, report a problem | [10. Keep the key safe](#10-keep-the-key-safe), [11. Report a problem](#11-report-a-problem) |

Every field and rule is defined in the [integration specification](integration-spec.md).

## 1. What you receive

Ask the administrator for anything that is missing:

| Item | Example | Note |
| :--- | :--- | :--- |
| Service address | `https://ai.example.com` | Without `/v1` |
| Key | A string that starts with `sk-` | Given once; if you lose it, ask for a new one |
| Models you may use | `pp-ocr`, `hybrid-ocr`, `redact` | You can also [look them up](#2-your-first-call) |
| Limits and expiry | 60 requests a minute, 90 days | See [Limits](#9-limits) |
| Documents API access | Yes or no | Needed only for documents over 5 pages; off by default |

## 2. Your first call

Run this in a terminal on macOS or Linux. Set the address and the key first; every example below uses these two variables. The key is not shown while you paste it and does not stay in the command history:

```bash
export GATEWAY=https://ai.example.com
```

```bash
printf 'Key: ' && read -rs API_KEY && export API_KEY && echo
```

**List your models.** When models are listed, the address and the key are both right:

```bash
curl -sS "$GATEWAY/v1/models" -H "Authorization: Bearer $API_KEY"
```

```json
{"data": [{"id": "pp-ocr", "object": "model", "created": 1677610602, "owned_by": "openai"}], "object": "list"}
```

**Read an image.** Download the sample form (invented data, in Chinese), then send it:

```bash
curl -sSO https://raw.githubusercontent.com/elihu0211/macos-ai-gateway/main/samples/form.png
```

```bash
curl -sS "$GATEWAY/v1/ocr" -H "Authorization: Bearer $API_KEY" -F model=pp-ocr -F file=@form.png
```

The answer is JSON, with the text in `pages[0].text`:

```text
清運登記表（虛構資料）
姓名
王小明
身分證字號
A123456789
…
```

If it did not work, see [Errors and retries](#8-errors-and-retries).

## 3. Work in Postman

This service has **no web interface for tenants**. The nearest thing on screen is [Postman](https://www.postman.com/downloads/): the requests are ready made, so you pick a file, send it and read the result.

1. Import the collection and the `server` environment as in [Which files to import](postman.md#which-files-to-import).
2. Select the imported environment at the top right, open it and fill in two values:

   | Variable | Value |
   | :--- | :--- |
   | `gateway` | The service address, without `/v1` |
   | `api_key` | Your key |

3. Open folder 0 (確認連線, check the connection) and send 這把金鑰可用的模型 (models this key may use). A 200 means the setup is right.
4. Pick the request for your task, choose your own file in **Body** and click **Send**. The names in the collection are in Chinese:

   | Task | Folder → request |
   | :--- | :--- |
   | Read an image or a short document | 1. OCR → 直接選檔上傳 (upload a file) |
   | Get the fields of a form | 1. OCR → 上傳表單，取回所有欄位 (upload a form, all fields) |
   | Read a long document | 3. 文件 API → 1. 上傳 (upload), then requests 2 and 4 |
   | Find where personal data stands | 1. OCR → 上傳檔案，取回文字與個資的位置 (upload a file, text and positions of personal data) |

> [!WARNING]
> Do not click **Share** on the environment: it syncs the key to Postman's cloud.

In Postman a painted image comes back as a long base64 string; to get a file, use the program in [section 7](#7-paint-out-personal-data). The table of fields, missing stamps and fixing problems are in [Call the API from Postman](postman.md).

## 4. Choose an endpoint and a model

### Endpoints

| Task | Endpoint | Per request | Result |
| :--- | :--- | :--- | :--- |
| Read an image or a short document | [`POST /v1/ocr`](#5-read-an-image-or-a-short-document) | Up to 5 pages | In the answer |
| Read a long document | [`/v1/documents`](#6-read-a-long-document) | Up to 200 pages and 50 MB | An ID first, the result when it is done |
| Paint out personal data | [`POST /v1/chat/completions`](#7-paint-out-personal-data) with the model `redact` | One image, or a PDF of up to 20 pages | The painted file, in the answer |
| Read an image with your OpenAI SDK code | [`POST /v1/chat/completions`](integration-spec.md#post-v1chatcompletions) | One image | In the answer |

### Models

| Model | Use it for |
| :--- | :--- |
| `hybrid-ocr` | **When in doubt, this one.** Print, handwriting and forms; characters it is unsure of are marked `⟦A\|B⟧` |
| `pp-ocr` | Many clear printed pages, fast |
| `redact` | Painting out personal data |
| Others | See [Models](integration-spec.md#models) |

You can use only the models the administrator opened for you; the others answer 403.

## 5. Read an image or a short document

It takes PNG, JPEG, TIFF, WebP, BMP, HEIC (a single image) and PDF. Send the file itself, not a URL.

```bash
curl -sS "$GATEWAY/v1/ocr" -H "Authorization: Bearer $API_KEY" -F model=hybrid-ocr -F file=@form.png
```

Python (`pip install requests` first):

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

Look at these fields first:

| Field | Contents |
| :--- | :--- |
| `pages[].text` | The plain text of the page |
| `pages[].markdown` | The same page, with tables kept as tables |
| `pages[].lines[]` | Each line's `text`, position `bbox` and `confidence` |
| `review` | **When it is not empty, a person has to check the places it lists** |

### Common options

| Task | Add |
| :--- | :--- |
| Read some pages only, **counted from 0** | `-F pages=0-1` |
| Get plain text only | `-F task=text` |
| Also get the positions of personal data | `-F redact_entities=tw_id,phone` |

A misspelt option gives no error; it is in `warnings` of the answer as `ignored_<name>`.

### Get the fields of a form

```bash
curl -sS "$GATEWAY/v1/ocr" -H "Authorization: Bearer $API_KEY" -F model=hybrid-ocr -F file=@form.png -F 'document_annotation_format={"type": "json_schema", "json_schema": {"name": "form", "schema": {"type": "object", "additionalProperties": {"type": "string"}}}}'
```

The result is in `document_annotation`. It is a JSON **string**, so parse it once more:

```json
{"姓名": "王小明", "身分證字號": "A123456789", "聯絡電話": "0912-345-678", "地址": "臺北市信義區松仁路100號7樓", "重量": "230 公斤"}
```

To name the fields and their types, or to check for missing stamps, see the [API reference](api.md#fields-of-a-form).

## 6. Read a long document

Your key needs access to the documents API; without it you get a 403. Upload, wait until it is done, fetch the result, delete.

**Upload**, and note the `id` in the answer:

```bash
curl -sS "$GATEWAY/v1/documents" -H "Authorization: Bearer $API_KEY" -H "Idempotency-Key: $(uuidgen)" -F file=@scan.pdf -F model=hybrid-ocr
```

```bash
ID=paste_the_id
```

**Follow the progress.** It has ended when `status` is `completed` or `failed`:

```bash
curl -sS "$GATEWAY/v1/documents/$ID" -H "Authorization: Bearer $API_KEY"
```

**Fetch the result.** `format` can be `text`, `markdown`, `json` or `document.v1`:

```bash
curl -sS "$GATEWAY/v1/documents/$ID/result?format=markdown" -H "Authorization: Bearer $API_KEY"
```

**Delete**:

```bash
curl -sS -X DELETE "$GATEWAY/v1/documents/$ID" -H "Authorization: Bearer $API_KEY"
```

The same in one Python program:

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

| Good to know | Explanation |
| :--- | :--- |
| How long results are kept | They are deleted 24 hours after the document is done; store what you need |
| Page numbers | `pages` **counts from 1**, unlike `/v1/ocr` |
| The connection broke and you do not know whether it arrived | Send it again with the same `Idempotency-Key`; it is not processed twice |
| One page failed | The whole document is `failed`; the pages that were read can still be fetched |
| You do not want to poll | Ask the administrator to register your HTTPS address, and you are told when it is done: [Webhooks](integration-spec.md#webhooks) |

## 7. Paint out personal data

Send an image and get it back painted. This program saves `form.png` as `form.redacted.png`:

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

| You send | You get |
| :--- | :--- |
| ![Sample form with invented data](../../samples/form.png) | ![Name, ID number, phone number and address painted black](../assets/tenant/form.redacted.png) |

- Leave out `entities` to look for every kind; see the [list of kinds](redact-api.md#entities).
- When `name_model` or `address_model` is `false`, only names and addresses with a label or a fixed form were looked for, so more may be missed.
- For a PDF use `data:application/pdf;base64,`; the result is in `pdf` instead of `image`.

> [!IMPORTANT]
> It can miss things. Have a person look at every document that matters before it leaves your hands: [Checking the result](redact-api.md#checking-the-result).

With curl you build the base64 yourself; examples are in the [de-identification API](redact-api.md#examples) and in Postman's folder 4 (去識別化).

## 8. Errors and retries

Go by the HTTP status; for more, `error.code` is a [string that does not change](document-format.md#errors). Do not match on the error text.

| Status | Meaning | What to do | Retry |
| :--- | :--- | :--- | :--- |
| 400, 422 | The request or a field is wrong | Correct it as the message says | No |
| 401 | The key is mistyped, expired or blocked | Check that you pasted all of it; when the message says `Expired` or `blocked`, ask the administrator | No |
| 403 | You may not use this model, or have no documents access | Use [one of your models](#2-your-first-call), or ask the administrator for access | No |
| 404 | No such document, or a wrong address | Check the `id`; `GATEWAY` must not end in `/v1` | No |
| 408 | It took too long | Send it in batches with `pages`, or use the documents API | No |
| 409 | The document is not done yet | Wait until its status is `completed` | When done |
| 413 | The file is too large or has too many pages | Send it in batches with `pages`, or use the documents API | No |
| 415 | Unsupported format | Convert it to PNG, JPEG or PDF | No |
| 429 | Too fast, or the service is busy | Wait as long as `Retry-After` says; without it 1, 2, 4, 8 seconds and so on | Yes |
| 500 | The service failed | When `retryable` is `true`, the same; else try once or twice, then report it | See `retryable` |
| 502, 503, 520 to 523, 530 | Unavailable for now | As for 429 | Yes |
| 524 | No answer within 125 seconds | Use the [documents API](#6-read-a-long-document) | No |

`requests` can retry by itself and waits as `Retry-After` says. Use this `session` in place of `requests` in the examples above:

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

When you retry the upload of a document, always send an `Idempotency-Key`; without one it may be processed twice.

## 9. Limits

| Item | Default | Beyond it |
| :--- | :--- | :--- |
| Requests a minute and at a time | Set on your key | 429 |
| Size of a request | 32 MB, a file of about 24 MB | 413 |
| Pages for `/v1/ocr` | 5 | 413 |
| Pages of a PDF for `redact` | 20 | 413 |
| Documents API | 50 MB, 200 pages, 20 unfinished at a time | 413, the document is `failed`, 429 |

The limits of your key and what is left of them are in the response headers of `/v1/ocr`:

```bash
curl -sS -D - -o /dev/null "$GATEWAY/v1/ocr" -H "Authorization: Bearer $API_KEY" -F model=pp-ocr -F file=@form.png | grep -i x-ratelimit
```

Those with `api_key` belong to this key; those with `team` are shared by all keys of your organization. Whichever runs out first stops you. If they are too low, ask the administrator.

## 10. Keep the key safe

Whoever has the key can use up your quota and, with documents access, read your documents.

| Do | Do not |
| :--- | :--- |
| Keep it in an environment variable or a secret manager on your server | Put it in code, a repository, a web page or a mobile app |
| Use a different key for each system | Share one key among systems |
| Pass it on through a password manager | Paste it into email, chat or a ticket |
| Mask the `Authorization` header in logs | Log whole requests as they are |

**When you suspect a leak, ask the administrator at once to block the key and issue another**; do not wait until you are sure. For a planned change, ask for the new key first and have the old one deleted after you have switched, so nothing is interrupted.

## 11. Report a problem

The ID of a request is in the response header `x-request-id`, for example:

```bash
curl -sS -D - -o /dev/null "$GATEWAY/v1/ocr" -H "Authorization: Bearer $API_KEY" -F model=pp-ocr -F file=@form.png | grep -i x-request-id
```

Give the administrator four things: the ID, the time, the endpoint and the status code. **Do not include the key or the contents of a document.**

Answers refused because of the key or its limits (401, 403, 429) and `/v1/models` carry no ID; send the error message instead.
