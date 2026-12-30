"""The whole public API in one description, for a third party: every path the gateway publishes, with its errors and
the webhooks. export_openapi.py writes it to docs/openapi/gateway.yaml.

/v1/documents and /v1/ocr come from the code of the OCR service. Chat Completions and /v1/models are answered through
the gateway by three services, so they are written here; the tests compare the options with what those services take.
"""
import copy
import json

OCR_CHAT_OPTIONS = ("task", "banned_chars", "char_boxes", "dewarp")  # worker.ChatRequest, beyond OpenAI's fields
MLX_MODELS = ("paddleocr-vl", "uzhi-ocr")
SERVER = {"url": "https://{host}", "description": "The address your administrator gives you",
          "variables": {"host": {"default": "ai.example.com"}}}
DESCRIPTION = """OCR, document processing and de-identification behind one gateway, in the shapes of OpenAI's Chat
Completions, Mistral's OCR API and Standard Webhooks. Every request needs a virtual key, sent as
`Authorization: Bearer <key>`; only `/health/liveliness` needs none. Files are sent inline or uploaded: no request
names a URL the server would fetch.

Every error has one shape (Error), whether the gateway or a service behind it answers: a `code` that does not change
between releases, whether the same request can work later, and after how many seconds.

Guide: docs/en/integration-spec.md and docs/zh-TW/integration-spec.md."""


def text(description: str = "", **more) -> dict:
    return {"type": "string", **({"description": description} if description else {}), **more}


def thing(properties: dict, *required: str, **more) -> dict:
    return {"type": "object", **({"required": list(required)} if required else {}), "properties": properties, **more}


def ref(name: str) -> dict:
    return {"$ref": f"#/components/schemas/{name}"}


def answer(schema: str, description: str, **headers) -> dict:
    return {"description": description, **({"headers": headers} if headers else {}),
            "content": {"application/json": {"schema": ref(schema)}}}


def header(name: str) -> dict:
    return {"$ref": f"#/components/headers/{name}"}


HEADERS = {
    "RequestId": {"description": "Quote it when you report a problem. An error has it too, unless the key was refused",
                  "schema": {"type": "string"}},
    "RetryAfter": {"description": "Seconds to wait before trying again", "schema": {"type": "integer"}},
    "Limit": {"description": "Requests a minute of the key; also `x-ratelimit-team-limit-requests` for the team. Not on a streamed reply",
              "schema": {"type": "integer"}},
    "Remaining": {"description": "What is left this minute; also `x-ratelimit-team-remaining-requests`. Not on a streamed reply",
                  "schema": {"type": "integer"}},
}
RATE_HEADERS = {"x-request-id": header("RequestId"), "x-ratelimit-api_key-limit-requests": header("Limit"),
                "x-ratelimit-api_key-remaining-requests": header("Remaining")}


PASSING = (429, 503)


def chat_schemas(worker) -> dict:
    flag, strings = {"type": "boolean"}, {"type": "array", "items": {"type": "string"}}
    part = thing({"type": text(enum=["text", "image_url"]), "text": text(),
                  "image_url": thing({"url": text("A `data:...;base64,` URI; no other URL is fetched")}, "url")},
                 "type")
    request = thing({
        "model": text("The models a key may use are listed by GET /v1/models",
                      enum=[*worker.MODELS, *MLX_MODELS, "redact"]),
        "messages": {"type": "array", "items": thing({
            "role": text(example="user"),
            "content": {"anyOf": [text(), {"type": "array", "items": part}]}}, "role"),
            "description": "Exactly one image in all, or for `redact` one image or PDF. Text parts are not read"},
        "stream": {"type": "boolean", "default": False, "description": (
            "Answer as Server-Sent Events. The page is read first and the text then arrives in one chunk, so it does "
            "not arrive sooner; an error still has its HTTP status")},
        "stream_options": thing({"include_usage": flag}),
        "response_format": thing({"type": text(enum=["text", "json_object", "json_schema"]),
                                  "json_schema": thing({"name": text(), "schema": {"type": "object"}}, "schema")},
                                 "type", description=(
                                     "OCR models. json_object: `content` is the whole reading as JSON. json_schema: "
                                     "`content` is the object of fields asked for, found by their labels on the page, "
                                     "a field not found is null; hybrid-ocr, pp-ocr or sikadeer-ocr")),
        "task": text("OCR models; omitted: text. kv: hybrid-ocr and sikadeer-ocr. table: paddleocr-vl",
                     enum=["text", "markdown", "json", "kv", "table"]),
        "banned_chars": text("pp-ocr and hybrid-ocr: characters no reader may write", maxLength=worker.MAX_BANNED),
        "char_boxes": {**flag, "description": "pp-ocr and hybrid-ocr: a polygon for every character"},
        "dewarp": {"type": "boolean", "default": True, "description":
                   "pp-ocr and hybrid-ocr: false reads a photographed page as sent, without making it flat first"},
        "max_tokens": {"type": "integer", "description": "paddleocr-vl and uzhi-ocr only"},
        "entities": {**strings, "description": "redact: kinds of text to erase; omitted: all, []: none"},
        "visual": {**strings, "description": "redact: seal, image, red_seal, faces, barcodes"},
        "ocr_model": text("redact: who reads the page", enum=["pp-ocr", "hybrid-ocr", "apple-vision"],
                          default="pp-ocr"),
        "mask_review": {**flag, "description": "redact with hybrid-ocr: erase the lines left for review too"},
        "pad": {"type": "integer", "minimum": 0, "maximum": 64, "default": 4},
        "fill": text("redact: black, background or #RRGGBB", default="black"),
        "dpi": {"type": "integer", "minimum": 72, "maximum": 300, "description": "redact: PDF only"},
        "dry_run": {**flag, "description": "redact: only report what would be erased"},
    }, "model", "messages", description="With an OpenAI SDK, send what is not an OpenAI field in `extra_body`")
    usage = thing({name: {"type": "integer"} for name in ("prompt_tokens", "completion_tokens", "total_tokens")},
                  description="Always 0: nothing is counted in tokens")
    head = {"id": text(), "created": {"type": "integer"}, "model": text()}
    finish = text("length: the output may be cut off, check the page", enum=["stop", "length"])
    completion = thing({
        **head, "object": {"const": "chat.completion"},
        "choices": {"type": "array", "items": thing({
            "index": {"type": "integer"}, "finish_reason": finish,
            "message": thing({"role": {"const": "assistant"}, "content": text(
                "The recognised text; a JSON string with response_format json_object or json_schema and for redact")},
                "role", "content")}, "index", "message", "finish_reason")},
        "usage": usage,
        "warnings": {"type": "array", "items": {"type": "object"},
                     "description": "Only with json_schema: fields a person should check"},
    }, "id", "object", "created", "model", "choices", "usage")
    chunk = thing({
        **head, "object": {"const": "chat.completion.chunk"},
        "choices": {"type": "array", "items": thing({
            "index": {"type": "integer"}, "delta": thing({"role": text(), "content": text()}),
            "finish_reason": {"anyOf": [finish, {"type": "null"}]}})},
        "usage": usage,
    }, "id", "object", "created", "model", "choices")
    model = thing({"id": text(), "object": {"const": "model"}, "created": {"type": "integer"}, "owned_by": text()},
                  "id", "object")
    return {"ChatRequest": request, "ChatCompletion": completion, "ChatCompletionChunk": chunk,
            "ModelList": thing({"object": {"const": "list"}, "data": {"type": "array", "items": model}},
                               "object", "data")}


def gateway_errors(codes: dict) -> dict:
    return {str(code): answer("Error", meaning, **({"Retry-After": header("RetryAfter")} if code in PASSING else {}))
            for code, meaning in codes.items()}


def chat_paths() -> dict:
    secured = [{"HTTPBearer": []}]
    image = {"type": "image_url", "image_url": {"url": "data:image/png;base64,iVBORw0KGgo..."}}
    return {
        "/v1/chat/completions": {"post": {
            "tags": ["chat"], "summary": "Read one image, or de-identify one image or PDF",
            "operationId": "chat_completions", "security": secured,
            "requestBody": {"required": True, "content": {"application/json": {
                "schema": ref("ChatRequest"),
                "example": {"model": "pp-ocr", "messages": [{"role": "user", "content": [image]}]}}}},
            "responses": {
                "200": {"description": "The answer, or with `stream` its events, ending with `data: [DONE]`",
                        "headers": RATE_HEADERS, "content": {
                            "application/json": {"schema": ref("ChatCompletion")},
                            "text/event-stream": {"schema": ref("ChatCompletionChunk")}}},
                **gateway_errors({400: "The request or the image has a problem", 401: "Invalid API key",
                                  403: "The key may not use this model, or there is no such model",
                                  413: "Too large", 422: "Invalid field",
                                  429: "A limit of the key or team, or the queue is full",
                                  503: "Model files missing, or a worker being replaced"})}}},
        "/v1/models": {"get": {
            "tags": ["models"], "summary": "The models this key may use", "operationId": "list_models",
            "security": secured,
            "responses": {"200": answer("ModelList", "The models"),
                          **gateway_errors({401: "Invalid API key"})}}},
        "/health/liveliness": {"get": {
            "tags": ["health"], "summary": "Whether the gateway is up", "operationId": "liveliness", "security": [],
            "responses": {"200": {"description": "Up; it says nothing about the models",
                                  "content": {"application/json": {"schema": text()}}}}}},
    }


def webhooks(backoff: tuple) -> dict:
    waits = ", ".join(f"{seconds} s" for seconds in backoff)
    sent = [{"name": name, "in": "header", "required": True, "schema": {"type": "string"}, "description": meaning}
            for name, meaning in (("webhook-id", "Same for every try of one event: use it to drop repeats"),
                                  ("webhook-timestamp", "Unix time of this try; refuse an old one"),
                                  ("webhook-signature", "v1,<base64 HMAC-SHA256 of `id.timestamp.body`>"))]
    operation = {
        "parameters": sent,
        "requestBody": {"required": True, "content": {"application/json": {"schema": ref("WebhookEvent")}}},
        "responses": {
            "2XX": {"description": "Received. Answer within 10 seconds and do the work afterwards"},
            "default": {"description": f"Sent again after {waits}, then given up. Redirects are not followed"}}}
    summaries = {"completed": "A document was read", "failed": "A document could not be read, or not all of it"}
    return {f"document.{status}": {"post": {"summary": summary, "operationId": f"document_{status}", **operation}}
            for status, summary in summaries.items()}


def gateway_spec(documents: dict, ocr: dict, worker, backoff: tuple) -> dict:
    """`documents`, `ocr`: the specs of those two; `backoff`: the waits between tries of a webhook."""
    documents, ocr = copy.deepcopy(documents), copy.deepcopy(ocr)
    schemas = {**documents["components"]["schemas"], **ocr["components"]["schemas"], **chat_schemas(worker)}
    pages = {"type": "object", "properties": {name: {"type": ["integer", "null"]}
                                              for name in ("total", "completed", "failed")}}
    schemas["WebhookEvent"] = thing({
        "id": text(), "object": {"const": "event"},
        "type": text("webhook.test is what an administrator sends to try an address",
                     enum=["document.completed", "document.failed", "webhook.test"]),
        "created_at": {"type": "integer"},
        "data": thing({"id": text(), "object": {"const": "document"},
                       "status": text(enum=["completed", "failed"]), "model": text(), "task": text(), "pages": pages,
                       "review_lines": {"type": "integer"},
                       "metadata": {"type": "object", "additionalProperties": {"type": "string"}},
                       "error": {"type": ["string", "null"]}},
                      description="No file name and no recognised text: fetch the result with your key")},
        "id", "object", "type", "created_at", "data")

    # POST /v1/ocr takes the MLX models too, and answers for them with the fields of Mistral's API only
    for name in ("OcrRequest", "OcrUpload"):
        schemas[name]["properties"]["model"] = text("paddleocr-vl and uzhi-ocr take one image, with `task` "
                                                    "text, markdown or table and `max_tokens` as the only options, "
                                                    "and answer without lines, boxes and `review`",
                                                    enum=[*worker.MODELS, *MLX_MODELS])
    read = ocr["paths"]["/v1/ocr"]["post"]["responses"]
    read["200"]["headers"] = RATE_HEADERS
    for code in PASSING:
        read[str(code)]["headers"] = {"Retry-After": header("RetryAfter")}

    for path, item in documents["paths"].items():
        for operation in item.values():
            responses = operation["responses"]
            # the gateway checks the key itself on every path with an id, and counts it against the rate limit
            if "{document_id}" in path:
                responses.update(gateway_errors({401: "Invalid API key, or one that may not use documents",
                                                 429: "A rate limit of the key or team"}))
            for code in PASSING:
                if str(code) in responses:
                    responses[str(code)]["headers"] = {"Retry-After": header("RetryAfter")}
            operation["responses"] = dict(sorted(responses.items()))

    spec = {
        "openapi": "3.1.0",
        "info": {"title": "macos-ai-gateway API", "version": worker.app.version, "description": DESCRIPTION,
                 "license": {"name": "MIT"}},
        "servers": [SERVER],
        "paths": {**chat_paths(), **ocr["paths"], **documents["paths"]},
        "webhooks": webhooks(backoff),
        "components": {"schemas": dict(sorted(schemas.items())), "headers": HEADERS,
                       "securitySchemes": {"HTTPBearer": {"type": "http", "scheme": "bearer",
                                                          "description": "A virtual key of the gateway"}}},
    }
    return json.loads(json.dumps(spec))  # no part shared, so the YAML has no anchors
