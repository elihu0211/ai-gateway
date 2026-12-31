"""給第三方的整套公開 API 描述：閘道公開的每一條路徑，含錯誤與 webhook。
由 export_openapi.py 寫到 docs/openapi/gateway.yaml。

/v1/documents 與 /v1/ocr 取自 OCR 服務的程式碼。Chat Completions 與 /v1/models 由三個服務經閘道回應，所以寫在
這裡；測試會比對這裡的選項與那些服務實際接受的選項。
"""
import copy
import json

OCR_CHAT_OPTIONS = ("task", "banned_chars", "char_boxes", "dewarp")  # worker.ChatRequest 中超出 OpenAI 的欄位
MLX_MODELS = ("paddleocr-vl", "uzhi-ocr")
SERVER = {"url": "https://{host}", "description": "管理者提供給你的位址",
          "variables": {"host": {"default": "ai.example.com"}}}
DESCRIPTION = """一個閘道提供 OCR、整份文件處理與去識別化，格式依 OpenAI 的 Chat Completions、Mistral 的 OCR API 與
Standard Webhooks。每個請求都需要虛擬金鑰，以 `Authorization: Bearer <key>` 送出；只有 `/health/liveliness` 不需要。
檔案以內嵌或上傳方式傳送：任何請求都不會指定讓伺服器去抓取的 URL。

不論由閘道或後端服務回應，錯誤都是同一格式（Error）：跨版本不變的 `code`、同一請求之後能否成功，以及要等幾秒。

指南：docs/zh-TW/integration-spec.md。"""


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
    "RequestId": {"description": "回報問題時請附上。錯誤回應也有，金鑰被拒時除外",
                  "schema": {"type": "string"}},
    "RetryAfter": {"description": "重試前要等待的秒數", "schema": {"type": "integer"}},
    "Limit": {"description": "金鑰每分鐘的請求上限；團隊的另見 `x-ratelimit-team-limit-requests`。串流回應沒有",
              "schema": {"type": "integer"}},
    "Remaining": {"description": "本分鐘剩餘次數；另有 `x-ratelimit-team-remaining-requests`。串流回應沒有",
                  "schema": {"type": "integer"}},
}
RATE_HEADERS = {"x-request-id": header("RequestId"), "x-ratelimit-api_key-limit-requests": header("Limit"),
                "x-ratelimit-api_key-remaining-requests": header("Remaining")}


PASSING = (429, 503)


def chat_schemas(worker) -> dict:
    flag, strings = {"type": "boolean"}, {"type": "array", "items": {"type": "string"}}
    part = thing({"type": text(enum=["text", "image_url"]), "text": text(),
                  "image_url": thing({"url": text("`data:...;base64,` URI；不抓取其他 URL")}, "url")},
                 "type")
    request = thing({
        "model": text("金鑰可用的模型由 GET /v1/models 列出",
                      enum=[*worker.MODELS, *MLX_MODELS, "redact"]),
        "messages": {"type": "array", "items": thing({
            "role": text(example="user"),
            "content": {"anyOf": [text(), {"type": "array", "items": part}]}}, "role"),
            "description": "整個請求恰好一張影像；`redact` 則是一張影像或一個 PDF。文字部分不讀取"},
        "stream": {"type": "boolean", "default": False, "description": (
            "以 Server-Sent Events 回應。先讀完整頁，文字再以一個區塊送達，所以不會更早收到；"
            "錯誤仍有自己的 HTTP 狀態碼")},
        "stream_options": thing({"include_usage": flag}),
        "response_format": thing({"type": text(enum=["text", "json_object", "json_schema"]),
                                  "json_schema": thing({"name": text(), "schema": {"type": "object"}}, "schema")},
                                 "type", description=(
                                     "OCR 模型。json_object：`content` 是整份讀取結果的 JSON。json_schema："
                                     "`content` 是所要求欄位的物件，依頁面上的標籤尋找，"
                                     "找不到的欄位為 null；限 hybrid-ocr、pp-ocr 或 sikadeer-ocr")),
        "task": text("OCR 模型；省略時為 text。kv：hybrid-ocr 與 sikadeer-ocr。table：paddleocr-vl",
                     enum=["text", "markdown", "json", "kv", "table"]),
        "banned_chars": text("pp-ocr 與 hybrid-ocr：任何讀取器都不得寫出的字元", maxLength=worker.MAX_BANNED),
        "char_boxes": {**flag, "description": "pp-ocr 與 hybrid-ocr：每個字元一個多邊形"},
        "dewarp": {"type": "boolean", "default": True, "description":
                   "pp-ocr 與 hybrid-ocr：false 時，拍照的頁面照原樣讀取，不先攤平"},
        "max_tokens": {"type": "integer", "description": "僅 paddleocr-vl 與 uzhi-ocr"},
        "entities": {**strings, "description": "redact：要抹除的文字種類；省略時全部，[] 表示不抹"},
        "visual": {**strings, "description": "redact：seal、image、red_seal、faces、barcodes"},
        "ocr_model": text("redact：由誰讀頁面", enum=["pp-ocr", "hybrid-ocr", "apple-vision"],
                          default="pp-ocr"),
        "mask_review": {**flag, "description": "redact 搭配 hybrid-ocr：待覆核的行也一併抹除"},
        "pad": {"type": "integer", "minimum": 0, "maximum": 64, "default": 4},
        "fill": text("redact：black、background 或 #RRGGBB", default="black"),
        "dpi": {"type": "integer", "minimum": 72, "maximum": 300, "description": "redact：僅 PDF"},
        "dry_run": {**flag, "description": "redact：只回報會抹除什麼"},
    }, "model", "messages", description="使用 OpenAI SDK 時，非 OpenAI 的欄位放在 `extra_body`")
    usage = thing({name: {"type": "integer"} for name in ("prompt_tokens", "completion_tokens", "total_tokens")},
                  description="一律為 0：沒有任何東西以 token 計算")
    head = {"id": text(), "created": {"type": "integer"}, "model": text()}
    finish = text("length：輸出可能被截斷，請核對頁面", enum=["stop", "length"])
    completion = thing({
        **head, "object": {"const": "chat.completion"},
        "choices": {"type": "array", "items": thing({
            "index": {"type": "integer"}, "finish_reason": finish,
            "message": thing({"role": {"const": "assistant"}, "content": text(
                "辨識出的文字；response_format 為 json_object 或 json_schema 時，以及 redact，為 JSON 字串")},
                "role", "content")}, "index", "message", "finish_reason")},
        "usage": usage,
        "warnings": {"type": "array", "items": {"type": "object"},
                     "description": "僅 json_schema：需要人工核對的欄位"},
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
            "tags": ["chat"], "summary": "讀取一張影像，或將一張影像或 PDF 去識別化",
            "operationId": "chat_completions", "security": secured,
            "requestBody": {"required": True, "content": {"application/json": {
                "schema": ref("ChatRequest"),
                "example": {"model": "pp-ocr", "messages": [{"role": "user", "content": [image]}]}}}},
            "responses": {
                "200": {"description": "回應；使用 `stream` 時為其事件，以 `data: [DONE]` 結束",
                        "headers": RATE_HEADERS, "content": {
                            "application/json": {"schema": ref("ChatCompletion")},
                            "text/event-stream": {"schema": ref("ChatCompletionChunk")}}},
                **gateway_errors({400: "請求或影像有問題", 401: "API 金鑰無效",
                                  403: "金鑰不得使用此模型，或沒有這個模型",
                                  413: "過大", 422: "欄位無效",
                                  429: "達到金鑰或團隊的上限，或佇列已滿",
                                  503: "缺少模型檔案，或 worker 正在替換"})}}},
        "/v1/models": {"get": {
            "tags": ["models"], "summary": "這把金鑰可用的模型", "operationId": "list_models",
            "security": secured,
            "responses": {"200": answer("ModelList", "模型清單"),
                          **gateway_errors({401: "API 金鑰無效"})}}},
        "/health/liveliness": {"get": {
            "tags": ["health"], "summary": "閘道是否啟動", "operationId": "liveliness", "security": [],
            "responses": {"200": {"description": "已啟動；不代表模型可用",
                                  "content": {"application/json": {"schema": text()}}}}}},
    }


def webhooks(backoff: tuple) -> dict:
    waits = ", ".join(f"{seconds} s" for seconds in backoff)
    sent = [{"name": name, "in": "header", "required": True, "schema": {"type": "string"}, "description": meaning}
            for name, meaning in (("webhook-id", "同一事件的每次傳送都相同：用它去除重複"),
                                  ("webhook-timestamp", "本次傳送的 Unix 時間；太舊的應拒絕"),
                                  ("webhook-signature", "v1,<base64 HMAC-SHA256 of `id.timestamp.body`>"))]
    operation = {
        "parameters": sent,
        "requestBody": {"required": True, "content": {"application/json": {"schema": ref("WebhookEvent")}}},
        "responses": {
            "2XX": {"description": "已收到。請在 10 秒內回應，之後再處理"},
            "default": {"description": f"在 {waits} 後重送，之後放棄。不跟隨重新導向"}}}
    summaries = {"completed": "文件已讀取完成", "failed": "文件無法讀取，或無法全部讀取"}
    return {f"document.{status}": {"post": {"summary": summary, "operationId": f"document_{status}", **operation}}
            for status, summary in summaries.items()}


def gateway_spec(documents: dict, ocr: dict, worker, backoff: tuple) -> dict:
    """`documents`、`ocr`：那兩份規格；`backoff`：webhook 各次重試之間的等待時間。"""
    documents, ocr = copy.deepcopy(documents), copy.deepcopy(ocr)
    schemas = {**documents["components"]["schemas"], **ocr["components"]["schemas"], **chat_schemas(worker)}
    pages = {"type": "object", "properties": {name: {"type": ["integer", "null"]}
                                              for name in ("total", "completed", "failed")}}
    schemas["WebhookEvent"] = thing({
        "id": text(), "object": {"const": "event"},
        "type": text("webhook.test 是管理者用來測試位址時送出的事件",
                     enum=["document.completed", "document.failed", "webhook.test"]),
        "created_at": {"type": "integer"},
        "data": thing({"id": text(), "object": {"const": "document"},
                       "status": text(enum=["completed", "failed"]), "model": text(), "task": text(), "pages": pages,
                       "review_lines": {"type": "integer"},
                       "metadata": {"type": "object", "additionalProperties": {"type": "string"}},
                       "error": {"type": ["string", "null"]}},
                      description="不含檔名與辨識文字：請用你的金鑰取結果")},
        "id", "object", "type", "created_at", "data")

    # POST /v1/ocr 也接受 MLX 模型，回應它們時只有 Mistral API 的欄位
    for name in ("OcrRequest", "OcrUpload"):
        schemas[name]["properties"]["model"] = text("paddleocr-vl 與 uzhi-ocr 只接受一張影像，"
                                                    "選項只有 `task`（text、markdown 或 table）與 `max_tokens`，"
                                                    "回應沒有行、框與 `review`",
                                                    enum=[*worker.MODELS, *MLX_MODELS])
    read = ocr["paths"]["/v1/ocr"]["post"]["responses"]
    read["200"]["headers"] = RATE_HEADERS
    for code in PASSING:
        read[str(code)]["headers"] = {"Retry-After": header("RetryAfter")}

    for path, item in documents["paths"].items():
        for operation in item.values():
            responses = operation["responses"]
            # 閘道自己檢查每個帶 id 路徑的金鑰，並計入速率限制
            if "{document_id}" in path:
                responses.update(gateway_errors({401: "API 金鑰無效，或不得使用文件功能",
                                                 429: "達到金鑰或團隊的速率限制"}))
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
                                                          "description": "閘道的虛擬金鑰"}}},
    }
    return json.loads(json.dumps(spec))  # 各部分不共用物件，YAML 才不會出現 anchor
