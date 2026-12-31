"""依呼叫端經閘道看到的樣子寫出 OpenAPI 描述：文件 API，以及整套公開 API（openapi_gateway.py）。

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


def whole_spec(worker) -> dict:
    """第三方可呼叫的全部內容，以及伺服器回傳給他們的內容。"""
    from documents import webhooks
    from openapi_gateway import gateway_spec

    return gateway_spec(public_spec(worker.app), worker, webhooks.BACKOFF)


def as_yaml(spec: dict) -> str:
    return str(yaml.safe_dump(spec, sort_keys=False, allow_unicode=True, width=110))


def dump(app) -> str:
    return as_yaml(public_spec(app))


if __name__ == "__main__":
    sys.path[:0] = [str(ROOT / "lib"), str(ROOT / "services" / "ocr" / "src"), str(ROOT / "services" / "ocr")]
    import worker

    TARGET.parent.mkdir(parents=True, exist_ok=True)
    for target, text in ((TARGET, dump(worker.app)), (GATEWAY_TARGET, as_yaml(whole_spec(worker)))):
        target.write_text(text)
        print(f"wrote {target.relative_to(ROOT)}")
