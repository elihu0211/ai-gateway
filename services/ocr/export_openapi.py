"""Write the OpenAPI descriptions, as callers see the API through the gateway: the Documents API, /v1/ocr, and the whole
public API (openapi_gateway.py).

    services/ocr/.venv/bin/python services/ocr/export_openapi.py

The tests fail when docs/openapi/*.yaml no longer match the code.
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
SERVERS = [{"url": "http://127.0.0.1:4000", "description": "The gateway, on the server itself"}]
DESCRIPTION = """Upload a PDF or an image, follow its progress and fetch the text. Pages are read in the background.
Every request needs a virtual key of the gateway; a caller only ever sees their own documents.
Guides: docs/en/documents-api.md and docs/zh-TW/documents-api.md."""


def public_spec(app) -> dict:
    """The /v1/documents routes and the schemas they use; the rest of the service is not public."""
    full = copy.deepcopy(app.openapi())
    paths = {path: item for path, item in full["paths"].items() if path.startswith("/v1/documents")}
    for item in paths.values():
        for operation in item.values():
            # FastAPI adds its own shape for invalid fields; the service answers with Error instead
            operation["responses"] = {code: response for code, response in operation["responses"].items()
                                      if "HTTPValidationError" not in json.dumps(response)}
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


OCR_DESCRIPTION = """Read an image or a short PDF while the caller waits. The request is that of Mistral's OCR API, or
a file upload; the answer is a document.v1 object with the fields of that API added. Longer files go to the Documents API.
Every request needs a virtual key of the gateway, and its models, limits and usage apply.
Guides: docs/en/api.md and docs/zh-TW/api.md."""
OCR_ERRORS = {400: "The request or the file has a problem, or an option is not supported", 401: "Invalid API key",
              403: "The key may not use this model, or there is no such model", 413: "Too large, or too many pages",
              415: "Not a PDF or a supported image", 422: "Invalid field",
              429: "Queue full, or a limit of the key reached", 503: "Model files missing, or a worker being replaced"}


def ocr_spec(worker) -> dict:
    """POST /v1/ocr. An option may be at the top level or in `extra_body` (gateway/api_contract.py)."""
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
        "index": {**whole, "description": "Counted from 0; `page` counts from 1"},
        "markdown": {**text, "description": "Never null here: a task without Markdown gives the plain text"},
        "images": {"type": "array", "maxItems": 0, "description": "Always empty: pictures are not cut out"},
        "dimensions": thing({"dpi": {**whole, "description": "As asked for; an image is not rescaled to it"},
                             "width": whole, "height": whole}),
        "blocks": {"type": "array", "items": thing({**corners, "content": {
            **text, "description": "The text of its lines, or the HTML of a table"}})}}, "index", "markdown")
    schemas = {
        "Source": request["$defs"]["Source"],
        "ExtraBody": thing(options, description="The same options as at the top level, where older versions of the "
                                                "gateway dropped them. What is given here wins"),
        "OcrRequest": thing({"model": model, "document": {"$ref": "#/components/schemas/Source"}, **shared},
                            "model", "document"),
        "OcrUpload": thing({"model": model, "file": {"type": "string", "format": "binary",
                                                     "description": "PDF, PNG, JPEG, TIFF, WebP, BMP, or a single HEIC image"}, **shared},
                           "model", "file"),
        "DocumentV1": {name: value for name, value in result.items() if name != "$schema"},
        "OcrAnswer": {"allOf": [{"$ref": "#/components/schemas/DocumentV1"}, thing({
            "pages": {"type": "array", "items": page},
            "document_annotation": {"anyOf": [text, {"type": "null"}], "description": (
                "The object that `document_annotation_format` asked for, as a JSON string; a field not found is null")},
            "usage_info": thing({"pages_processed": whole, "doc_size_bytes": whole})}, "usage_info")]},
    }
    error = Error.model_json_schema(ref_template="#/components/schemas/{model}")
    schemas |= {**error.pop("$defs"), "Error": error}
    failures = {str(code): {"description": meaning, "content": {
        "application/json": {"schema": {"$ref": "#/components/schemas/Error"}}}} for code, meaning in OCR_ERRORS.items()}
    uri = {"type": "document_url", "document_url": "data:application/pdf;base64,JVBERi0xLjQK..."}
    operation = {
        "tags": ["ocr"], "summary": "Read an image or a short PDF", "operationId": "ocr", "security": [{"HTTPBearer": []}],
        "description": "Up to 5 pages a request, unless the server sets OCR_SYNC_MAX_PAGES. An option that had no "
                       "effect, a misspelt one included, is in `warnings` as `ignored_<name>`.",
        "requestBody": {"required": True, "content": {
            "application/json": {"schema": {"$ref": "#/components/schemas/OcrRequest"},
                                 "example": {"model": "pp-ocr", "document": uri, "pages": [0, 1],
                                             "task": "markdown"}},
            "multipart/form-data": {"schema": {"$ref": "#/components/schemas/OcrUpload"},
                                    "encoding": {name: {"contentType": "application/json"}
                                                 for name in ("document_annotation_format", "extra_body")}}}},
        "responses": {"200": {"description": "What was read", "content": {
            "application/json": {"schema": {"$ref": "#/components/schemas/OcrAnswer"}}}}, **failures}}
    spec = {
        "openapi": "3.1.0",
        "info": {"title": "macos-ai-gateway OCR API", "version": worker.app.version, "description": OCR_DESCRIPTION,
                 "license": {"name": "MIT"}},
        "servers": SERVERS, "paths": {"/v1/ocr": {"post": operation}},
        "components": {"schemas": schemas, "securitySchemes": {"HTTPBearer": {
            "type": "http", "scheme": "bearer", "description": "A virtual key of the gateway"}}},
    }
    return json.loads(json.dumps(spec))  # no part shared, so the YAML has no anchors


def whole_spec(worker) -> dict:
    """Everything a third party may call, and what the server sends back to them."""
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
