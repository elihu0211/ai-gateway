# Integration specification for third parties

**English** · [繁體中文](../zh-TW/integration-spec.md)

For developers outside your organization who connect their own system to this API. This document is enough to integrate. The full machine-readable definition is [`gateway.yaml`](../openapi/gateway.yaml) (OpenAPI 3.1, webhooks included), and the [Postman collection](postman.md) has requests to import (its texts are in Traditional Chinese).

![The integration as a whole](../assets/integration.en.png)

## Before you start

Get these from the service provider. The administrator fills the table in before handing the document over:

| Item | Note | Filled in by the provider |
| :--- | :--- | :--- |
| Service address | Replaces `https://ai.example.com` below | |
| Virtual key | Get it from the administrator; if lost, request a new one | |
| Models you may use | `GET /v1/models` lists them too | |
| Requests a minute and at a time | Per team and per key | |
| Documents API access | A key has none until it is granted | |
| Webhook | You give your `https://` receiver, you get a signing secret | |
| Deprecation notice period | At least 6 months is suggested, see [Versions and compatibility](#versions-and-compatibility) | |
| Contact | Quote `x-request-id` when you report a problem | |

## Which endpoint

| You want to | Endpoint | Notes |
| :--- | :--- | :--- |
| Read one image, or a document of up to 5 pages | `POST /v1/ocr` | Synchronous; positions, layout, form fields, Markdown |
| Keep your OpenAI SDK code | `POST /v1/chat/completions` | Synchronous; one image a request |
| Erase personal data from an image or PDF | `POST /v1/chat/completions` with `model` `redact` | Synchronous; PDF up to 20 pages |
| Read a long document | `/v1/documents` | Asynchronous; polling, SSE or webhook |
| List the models | `GET /v1/models` | |
| Check the service is up | `GET /health/liveliness` | No key; says nothing about the models |

New systems should use `/v1/ocr`, and `/v1/documents` for more than 5 pages.

```mermaid
sequenceDiagram
    autonumber
    participant C as Your system
    participant G as API gateway
    C->>G: POST /v1/ocr (image or short document)
    G-->>C: 200 what was read
    C->>G: POST /v1/documents (whole PDF)
    G-->>C: 202 job ID
    Note over G: Pages are read in the background
    alt A webhook is registered
        G->>C: POST your URL (document.completed or failed)
        C-->>G: 2xx
    else Polling or SSE
        C->>G: GET /v1/documents/{id}
        G-->>C: status and progress
    end
    C->>G: GET /v1/documents/{id}/result
    G-->>C: what was read
    C->>G: DELETE /v1/documents/{id}
    G-->>C: signed record of the deletion
```

## General rules

| Item | Rule |
| :--- | :--- |
| Transport | HTTPS. Do not turn certificate checking off |
| Authentication | `Authorization: Bearer <virtual key>`. Keep the key on your server, never in a browser or mobile app |
| Content types | `application/json`, or `multipart/form-data` for uploads. Answers are UTF-8 |
| Files | Only what is in the request (an upload, or a `data:...;base64,` URI). **URLs are not accepted**; the service downloads nothing for you |
| Timeouts | With queueing an answer can take minutes: set 600 seconds. Through Cloudflare a request over 125 seconds gets a 524, so send long files to the documents API |
| Request ID | Response header `x-request-id`; quote it when you report a problem. `x-litellm-call-id` has the same value. A 401, 403 or 429 because of the key or its limits has none, nor has `/v1/models` |
| Limit headers | `x-ratelimit-api_key-limit-requests`, `-remaining-requests`, and the `team` ones (`/v1/ocr` and Chat Completions without streaming; a streamed reply has none) |
| Unknown fields | Ignore fields of a response you do not know |

## Models

| Model | Use |
| :--- | :--- |
| `hybrid-ocr` | Recommended default: print, handwriting, forms, mixed. Uncertain characters are marked `⟦a\|b⟧` |
| `pp-ocr` | Many clean printed pages, fast |
| `sikadeer-ocr` | Field extraction, handwritten notes; slower |
| `apple-vision` | Printed pages; weak on vertical and handwritten text |
| `auto-ocr` | Pages of uneven difficulty; plain text only |
| `paddleocr-vl`, `uzhi-ocr` | Complex tables and columns; one image only, and they generate the whole page, so cross-check important numbers |
| `redact` | De-identification |

Your key may use only the models the provider grants. See [Choosing a model](ocr-models.md).

## `GET /v1/models`

```bash
curl -s https://ai.example.com/v1/models -H "Authorization: Bearer $API_KEY"
```

```json
{"object": "list", "data": [{"id": "pp-ocr", "object": "model", "created": 1677610602, "owned_by": "openai"}]}
```

It lists only what this key may use. `created` and `owned_by` are there for the format and mean nothing.

## `POST /v1/ocr`

Compatible with the [Mistral OCR API](https://docs.mistral.ai/api/endpoint/ocr).

```bash
curl -s https://ai.example.com/v1/ocr -H "Authorization: Bearer $API_KEY" -F model=hybrid-ocr -F file=@form.png
```

| Field | Content |
| :--- | :--- |
| `model` | Required |
| `file` | Multipart upload: PNG, JPEG, TIFF, WebP, BMP, HEIC (single image) or PDF |
| `document` | For JSON: `{"type": "document_url", "document_url": "data:application/pdf;base64,…"}`; `image_url` for an image, as a string or as `{"url": "…"}` |
| `pages` | Pages to read, **counted from 0**: `[0, 1]` or `"0-2,4"` |
| `document_annotation_format` | Form fields wanted (JSON Schema); the answer is in `document_annotation`, a JSON string |
| `task` | `markdown`, `text`, `json`, `kv` |
| `dpi` | 72 to 300 |
| `stamp_fields`, `redact_entities` | A list; in an upload with commas between the values, or the field repeated |
| `banned_chars`, `char_boxes`, `dewarp` | See the [API guide](api.md#request) |

Every field goes at the top level. Options wrapped in `extra_body`, as before, keep working, and what is given there wins. An option that does not exist here, or a misspelt one, does not fail the request; it is in `warnings` as `ignored_<name>`. The exception is `bbox_annotation_format`, which gets a 400.

Up to 5 pages a request; more gets a 413. If one page cannot be read, the whole request is an error. The answer is [`document.v1`](document-format.md#structure) with Mistral's fields added (`pages[].index`, `markdown`, `dimensions`, `usage_info`). When `review` is not empty, a person has to look at those lines. `paddleocr-vl` and `uzhi-ocr` answer with Mistral's fields, `warnings` and `seconds` only, and `task` (`markdown`, `text`, `table`) and `max_tokens` are their only options.

For every field, warning code and the missing-stamp check, see the [API guide](api.md#the-ocr-endpoint).

## `POST /v1/chat/completions`

Compatible with OpenAI Chat Completions. **Exactly one image a request** (`redact` also takes one PDF). Text parts of the messages are not read.

```python
import base64, json
from openai import OpenAI

client = OpenAI(base_url="https://ai.example.com/v1", api_key="virtual key", max_retries=8, timeout=600)
url = "data:image/png;base64," + base64.b64encode(open("form.png", "rb").read()).decode()
reply = client.chat.completions.create(
    model="hybrid-ocr",
    messages=[{"role": "user", "content": [{"type": "image_url", "image_url": {"url": url}}]}],
    response_format={"type": "json_object"},
)
result = json.loads(reply.choices[0].message.content)
```

| Field | Content |
| :--- | :--- |
| `model`, `messages` | Required |
| `response_format` | OCR models: `text` (default), `json_object` (`content` is the whole reading as a JSON string), `json_schema` (`content` is the object of fields asked for; a field not found is `null`) |
| `stream`, `stream_options` | Server-Sent Events. The page is read first and the text arrives in one chunk, so it is not faster; an error still has its HTTP status |
| `task` | `text` (default), `markdown`, `json`, `kv` (`paddleocr-vl` also `table`) |
| `banned_chars`, `char_boxes`, `dewarp` | `pp-ocr`, `hybrid-ocr` |

With the OpenAI SDK, send what is not an OpenAI field in `extra_body`. `finish_reason` `length` means the output may be cut off: check the page. `usage` is always 0 tokens.

With `json_schema`, `warnings` at the top level of the answer lists the fields a person should check.

### De-identification (`redact`)

```python
reply = client.chat.completions.create(
    model="redact",
    messages=[{"role": "user", "content": [{"type": "image_url", "image_url": {"url": url}}]}],
    extra_body={"entities": ["tw_id", "phone", "email"], "visual": ["seal", "barcodes"]},
)
result = json.loads(reply.choices[0].message.content)  # image or pdf, findings, counts, review, name_model, address_model
```

It is a set of detectors, not a guarantee: it can miss. Have a person look at the result of documents that matter. Fields and how to check are in the [de-identification API](redact-api.md).

## Documents API

| Method and path | What it does |
| :--- | :--- |
| `POST /v1/documents` | Upload, answers `202` |
| `GET /v1/documents` | Your documents |
| `GET /v1/documents/{id}` | Progress and the state of each page |
| `GET /v1/documents/{id}/events` | Progress as SSE |
| `GET /v1/documents/{id}/result` | Result: `format=json`, `text`, `markdown`, `document.v1` |
| `DELETE /v1/documents/{id}` | Cancel and delete, answers with the deletion record |
| `GET /v1/documents/{id}/deletion-record` | Signed record of a deleted document |

### Upload

```bash
curl -s https://ai.example.com/v1/documents -H "Authorization: Bearer $API_KEY" -H "Idempotency-Key: $(uuidgen)" -F file=@scan.pdf -F model=hybrid-ocr -F 'metadata={"order":"A-1001"}'
```

| Field | Content | Default |
| :--- | :--- | :--- |
| `file` | PDF (no password), PNG, JPEG, TIFF, WebP, BMP; no HEIC | required |
| `model` | `hybrid-ocr`, `pp-ocr`, `sikadeer-ocr`, `apple-vision`, `auto-ocr` | `hybrid-ocr` |
| `task` | `text`, `markdown`, `json`, `kv` | `text` |
| `dpi` | 72 to 300 | 200 |
| `page_range` (or `pages`) | **Counted from 1**, such as `1-3,5` | all |
| `document_annotation_format`, `stamp_fields`, `redact_entities`, `banned_chars`, `char_boxes`, `dewarp` | Written and limited as on `/v1/ocr`; the fields, stamp checks and places of personal data are in the result of `format=document.v1` | none |
| `metadata` | Up to 16 strings (names of 64 characters, values of 512), given back with the document and its webhooks | none |

The answer is `202`, `Location` points at the job and `Retry-After` says when to ask again. **Sending again** with the same `Idempotency-Key`, file and fields returns the same job with `Idempotent-Replayed: true`; a different content gets `422`. When you cannot tell whether an upload arrived, send it again with the same key.

### List

`GET /v1/documents?limit=20&order=desc&status=completed&after=<last_id>`: `limit` 1 to 100 (default 20). The answer is `{"object": "list", "data": [...], "first_id", "last_id", "has_more"}`; while `has_more` is `true`, put `last_id` in `after`.

### Progress

A status is `queued`, `processing`, `completed` or `failed`. One failed page makes the document `failed`; the pages that were read can still be fetched. Pick one of three ways:

| Way | How | Suits |
| :--- | :--- | :--- |
| Webhook | See [below](#webhooks) | Systems with a public HTTPS receiver |
| SSE | `GET …/events`: `page`, `progress`, `done`, `deleted`; a `: keepalive` line every 15 seconds; a new connection replays finished pages | Live progress |
| Polling | `GET …/{id}`, waiting `Retry-After` seconds | Simplest |

Requests by ID count against your requests a minute; uploading and listing do not.

### Results, deletion and retention

- Asking for the result before the end gets `409`.
- Results are kept 24 hours after completion (the provider may set another time), then deleted. The uploaded file is deleted as soon as the job ends. Store what you need yourself.
- `DELETE` answers `{"deleted": true, "record": {...}}`. `record` is signed by the server; see [Deletion records](documents-api.md#deletion-records) to verify it.
- You see only your own documents; anyone else's is `404`. Keys of one user ID see each other's.

## Webhooks

The provider registers your address on the server, and events are signed as [Standard Webhooks](https://github.com/standard-webhooks/standard-webhooks) describes. No API request can name an address.

```json
{"id": "evt_…", "object": "event", "type": "document.completed", "created_at": 1798515801,
 "data": {"id": "doc_…", "object": "document", "status": "completed", "model": "hybrid-ocr", "task": "text",
          "pages": {"total": 3, "completed": 3, "failed": 0}, "review_lines": 0,
          "metadata": {"order": "A-1001"}, "error": null}}
```

An event carries **no file name and no recognised text**: fetch `…/result` with your key.

| Item | Rule |
| :--- | :--- |
| Events | `document.completed`, `document.failed`; `webhook.test` is the administrator's test |
| Headers | `webhook-id`, `webhook-timestamp`, `webhook-signature` |
| Your answer | `2xx` within 10 seconds, do the work afterwards. Redirects are not followed |
| Retries | After a failure it is sent again 5 s, 30 s, 2 min, 10 min, 1 h and 3 h later, then given up after 7 tries |
| Repeats and order | An event can arrive twice and out of order: drop repeats by `webhook-id` |
| Missed events | Nothing is sent once the document is deleted or expired. To miss nothing, also list your documents now and then |

Verifying, with the standard library only:

```python
import base64, hashlib, hmac, json, time

def verify(secret: str, headers, body: bytes) -> dict:
    """secret: whsec_…; headers: case-insensitive; body: the raw bytes, not parsed and rebuilt."""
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

A Standard Webhooks library works too, as does `client.webhooks.verify_signature(body, headers, secret=...)` of the OpenAI SDK.

## Errors and retries

Every endpoint has the same shape:

```json
{"error": {"message": "…", "type": "rate_limit_error", "param": null, "code": "queue_full", "retryable": true, "retry_after": 7}}
```

**Look at the HTTP status first, branch on `code` for more, and never match on `message`.** `code` is a string that does not change between releases; all of them are in [the list of codes](document-format.md#errors). When `retryable` is `true` there is always a `Retry-After` header with the value of `retry_after`. The OpenAI SDK waits as it says; Mistral's needs a `retry_config` first. The 52x and 530 answers of Cloudflare itself do not have this shape.

| Status | Meaning | Retry |
| :--- | :--- | :--- |
| 400, 413, 415, 422 | The request, file or a field is wrong; too large; unsupported format | No, fix it first |
| 401 | Invalid, disabled or expired key; on requests by document ID also a key without documents access | No |
| 403 | The key may not use the model, or has no documents access | No |
| 404 | No such document (another caller's included) | No |
| 408 | The gateway waited too long for the service | No: make it smaller, send batches, or use the documents API |
| 409 | Not finished, nothing could be read, or not deleted yet so there is no record | Ask again when finished |
| 429 | Rate or concurrency limit, queue full, or too many unfinished documents | Yes: wait as `Retry-After` says, and longer each time it fails again, with jitter |
| 500 | The service failed; with the `code` `unavailable` the gateway cannot reach it for now | Yes when `retryable` is `true`; else once or twice, then report |
| 502, 503, 520 to 523, 530 | Unavailable for now | Yes, with backoff |
| 524 | The request took over 125 seconds | No, use the documents API |

After a network timeout or a dropped connection: OCR and de-identification requests have no side effect and can be sent again; send an upload again with the same `Idempotency-Key`.

## Limits

The provider can change them; theirs count.

| Item | Default |
| :--- | :--- |
| Request body (after base64) | 32 MB, a file of about 24 MB |
| Image pixels | 50 million |
| Pages of `/v1/ocr` | 5 |
| Pages of a `redact` PDF | 20 |
| Documents API file size, pages | 50 MB, 200 pages |
| Unfinished documents per caller | 20 |
| Requests a minute, requests at a time, per key | 600, 16 |

## Data handling

- Reading happens on the provider's own machine.
- Files and results are not written to the gateway's database or logs; only usage and status are. For how long things are kept, see [above](#results-deletion-and-retention).
- **Through Cloudflare Tunnel, TLS ends at Cloudflare, and Cloudflare can see the content.** For documents no third party may see, ask the provider for [WireGuard](deploy-server.md#use-wireguard-instead).
- There is no end-to-end encryption and no virus scanning. What is and is not covered is in the [security questions](security.md).

## Versions and compatibility

- The path is `/v1`. Within it, fields, endpoints, event types and error codes are only added, never removed or given another meaning. Ignore fields and event types you do not know.
- Anything public is announced in writing before it is deprecated, with the notice period of the table under [Before you start](#before-you-start); meanwhile answers carry `Deprecation` ([RFC 9745](https://www.rfc-editor.org/rfc/rfc9745)) and `Sunset` ([RFC 8594](https://www.rfc-editor.org/rfc/rfc8594)) headers.
- Model versions are fixed by the deployment and cannot be chosen. Results carry `model_versions`. A model update can change what is read.
- There is no sandbox and no availability commitment, unless a separate agreement says so.

## Go-live checklist

- [ ] The key is on your server only, not in a repository or frontend
- [ ] Client timeout of 600 seconds; backoff and retry on 429 and 503
- [ ] Uploads carry an `Idempotency-Key`
- [ ] The webhook checks the signature and timestamp and drops repeats by `webhook-id`
- [ ] `review`, `warnings` and `finish_reason: length` go to a person
- [ ] You fetch and store the results you need within 24 hours
- [ ] Problem reports carry `x-request-id`, time, endpoint and status, **never file content or keys**

## Not offered

URL inputs, batch delivery to your storage, a handwriting flag, choosing a model version, word-by-word streaming, a sandbox.
