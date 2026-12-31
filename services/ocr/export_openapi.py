"""依呼叫端經閘道看到的樣子寫出 OpenAPI 描述：文件 API、/v1/ocr，以及整套公開 API（openapi_gateway.py）。

    services/ocr/.venv/bin/python services/ocr/export_openapi.py

docs/openapi/*.yaml 與程式碼不一致時，測試會失敗。
"""
import copy
import json
import pathlib
import sys

import yaml

ROOT = pathlib.Path(__file__).resolve().parents[2]
TARGET = ROOT / "docs" / "openapi" / "documents.yaml"
OCR_TARGET = ROOT / "docs" / "openapi" / "ocr.yaml"
GATEWAY_TARGET = ROOT / "docs" / "openapi" / "gateway.yaml"
SERVERS = [{"url": "http://127.0.0.1:4000", "description": "閘道，位於伺服器本機"}]
DESCRIPTION = """上傳 PDF 或影像、追蹤進度並取回文字。頁面在背景讀取。
每個請求都需要閘道的虛擬金鑰；呼叫端只看得到自己的文件。
指南：docs/zh-TW/documents-api.md。"""


def public_spec(app) -> dict:
    """/v1/documents 路由與它們用到的 schema；服務的其他部分不公開。"""
    full = copy.deepcopy(app.openapi())
    paths = {path: item for path, item in full["paths"].items() if path.startswith("/v1/documents")}
    for item in paths.values():
        for operation in item.values():
            # FastAPI 會為無效欄位加上自己的格式；服務實際回的是 Error
            operation["responses"] = {code: response for code, response in operation["responses"].items()
                                      if "HTTPValidationError" not in json.dumps(response)}
            for response in operation["responses"].values():
                if response.get("description") == "Successful Response":  # FastAPI 的預設值
                    response["description"] = "成功"
    schemas, wanted = full["components"]["schemas"], {}
    pending = [paths]
    while pending:
        node = pending.pop()
        if isinstance(node, dict):
            name = str(node.get("$ref", "")).rsplit("/", 1)[-1]
            if name and name not in wanted:
                wanted[name] = schemas[name]
                pending.append(schemas[name])
            pending.extend(node.values())
        elif isinstance(node, list):
            pending.extend(node)
    return {
        "openapi": full["openapi"],
        "info": {"title": "macos-ai-gateway Documents API", "version": full["info"]["version"],
                 "description": DESCRIPTION, "license": {"name": "MIT"}},
        "servers": SERVERS,
        "paths": paths,
        "components": {"schemas": dict(sorted(wanted.items())),
                       "securitySchemes": full["components"]["securitySchemes"]},
    }


OCR_DESCRIPTION = """呼叫端等待期間讀取一張影像或短 PDF。請求採 Mistral OCR API 的格式，或上傳檔案；回應是
document.v1 物件，加上該 API 的欄位。較長的檔案請用文件 API。
每個請求都需要閘道的虛擬金鑰，並套用其模型、上限與用量。
指南：docs/zh-TW/api.md。"""
OCR_ERRORS = {400: "請求或檔案有問題，或不支援某個選項", 401: "API 金鑰無效",
              403: "金鑰不得使用此模型，或沒有這個模型", 413: "檔案過大，或頁數過多",
              415: "不是 PDF 或支援的影像", 422: "欄位無效",
              429: "佇列已滿，或達到金鑰上限", 503: "缺少模型檔案，或 worker 正在替換"}


def ocr_spec(worker) -> dict:
    """POST /v1/ocr。選項可放在最上層或 `extra_body`（gateway/api_contract.py）。"""
    from documents.api import Error

    request = worker.OcrRequest.model_json_schema(ref_template="#/components/schemas/{model}")
    fields = request["properties"]
    result = json.loads((ROOT / "docs" / "document.v1.schema.json").read_text())
    text, whole = {"type": "string"}, {"type": "integer"}

    def thing(properties: dict, *required: str, **more) -> dict:
        return {"type": "object", **({"required": list(required)} if required else {}), "properties": properties, **more}

    model = {"type": "string", "enum": list(worker.MODELS)}
    wanted = thing({"type": {"const": "json_schema"}, "json_schema": thing({"name": text, "schema": {"type": "object"}},
                                                                             "schema")},
                   "type", "json_schema", description=fields["document_annotation_format"]["description"])
    options = {name: fields[name] for name in ("task", "dpi", "banned_chars", "char_boxes", "dewarp", "stamp_fields",
                                               "redact_entities")}
    shared = {"pages": fields["pages"], "page_range": fields["page_range"], "document_annotation_format": wanted, **options,
              "extra_body": {"$ref": "#/components/schemas/ExtraBody"}}
    corners = {name: whole for name in ("top_left_x", "top_left_y", "bottom_right_x", "bottom_right_y")}
    page = thing({
        "index": {**whole, "description": "從 0 起算；`page` 從 1 起算"},
        "markdown": {**text, "description": "這裡絕不為 null：沒有 Markdown 的 task 給純文字"},
        "images": {"type": "array", "maxItems": 0, "description": "一律為空：不裁出圖片"},
        "dimensions": thing({"dpi": {**whole, "description": "照請求的值；影像不會依它重新縮放"},
                             "width": whole, "height": whole}),
        "blocks": {"type": "array", "items": thing({**corners, "content": {
            **text, "description": "其各行的文字，或表格的 HTML"}})}}, "index", "markdown")
    schemas = {
        "Source": request["$defs"]["Source"],
        "ExtraBody": thing(options, description="與最上層相同的選項，供舊版閘道會丟掉它們時使用。"
                                                "此處給的值優先"),
        "OcrRequest": thing({"model": model, "document": {"$ref": "#/components/schemas/Source"}, **shared},
                            "model", "document"),
        "OcrUpload": thing({"model": model, "file": {"type": "string", "format": "binary",
                                                     "description": "PDF、PNG、JPEG、TIFF、WebP、BMP，或單張 HEIC 影像"}, **shared},
                           "model", "file"),
        "DocumentV1": {name: value for name, value in result.items() if name != "$schema"},
        "OcrAnswer": {"allOf": [{"$ref": "#/components/schemas/DocumentV1"}, thing({
            "pages": {"type": "array", "items": page},
            "document_annotation": {"anyOf": [text, {"type": "null"}], "description": (
                "`document_annotation_format` 要求的物件，以 JSON 字串表示；找不到的欄位為 null")},
            "usage_info": thing({"pages_processed": whole, "doc_size_bytes": whole})}, "usage_info")]},
    }
    error = Error.model_json_schema(ref_template="#/components/schemas/{model}")
    schemas |= {**error.pop("$defs"), "Error": error}
    failures = {str(code): {"description": meaning, "content": {
        "application/json": {"schema": {"$ref": "#/components/schemas/Error"}}}} for code, meaning in OCR_ERRORS.items()}
    uri = {"type": "document_url", "document_url": "data:application/pdf;base64,JVBERi0xLjQK..."}
    operation = {
        "tags": ["ocr"], "summary": "讀取一張影像或短 PDF", "operationId": "ocr", "security": [{"HTTPBearer": []}],
        "description": "每個請求最多 5 頁，除非伺服器設定了 OCR_SYNC_MAX_PAGES。沒有作用的選項（含拼錯的）"
                       "會以 `ignored_<name>` 列在 `warnings`。",
        "requestBody": {"required": True, "content": {
            "application/json": {"schema": {"$ref": "#/components/schemas/OcrRequest"},
                                 "example": {"model": "pp-ocr", "document": uri, "pages": [0, 1],
                                             "task": "markdown"}},
            "multipart/form-data": {"schema": {"$ref": "#/components/schemas/OcrUpload"},
                                    "encoding": {name: {"contentType": "application/json"}
                                                 for name in ("document_annotation_format", "extra_body")}}}},
        "responses": {"200": {"description": "讀取結果", "content": {
            "application/json": {"schema": {"$ref": "#/components/schemas/OcrAnswer"}}}}, **failures}}
    spec = {
        "openapi": "3.1.0",
        "info": {"title": "macos-ai-gateway OCR API", "version": worker.app.version, "description": OCR_DESCRIPTION,
                 "license": {"name": "MIT"}},
        "servers": SERVERS, "paths": {"/v1/ocr": {"post": operation}},
        "components": {"schemas": schemas, "securitySchemes": {"HTTPBearer": {
            "type": "http", "scheme": "bearer", "description": "閘道的虛擬金鑰"}}},
    }
    return json.loads(json.dumps(spec))  # 各部分不共用物件，YAML 才不會出現 anchor


def whole_spec(worker) -> dict:
    """第三方可呼叫的全部內容，以及伺服器回傳給他們的內容。"""
    from documents import webhooks
    from openapi_gateway import gateway_spec

    return gateway_spec(public_spec(worker.app), ocr_spec(worker), worker, webhooks.BACKOFF)


def as_yaml(spec: dict) -> str:
    return str(yaml.safe_dump(spec, sort_keys=False, allow_unicode=True, width=110))


def dump(app) -> str:
    return as_yaml(public_spec(app))


if __name__ == "__main__":
    sys.path[:0] = [str(ROOT / "lib"), str(ROOT / "services" / "ocr" / "src"), str(ROOT / "services" / "ocr")]
    import worker

    TARGET.parent.mkdir(parents=True, exist_ok=True)
    for target, text in ((TARGET, dump(worker.app)), (OCR_TARGET, as_yaml(ocr_spec(worker))),
                         (GATEWAY_TARGET, as_yaml(whole_spec(worker)))):
        target.write_text(text)
        print(f"wrote {target.relative_to(ROOT)}")
