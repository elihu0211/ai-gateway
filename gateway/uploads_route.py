"""把 /v1/documents/uploads 原樣串流給 OCR 服務（tus 分段續傳）。

LiteLLM 的 pass-through 轉不了它：沒有 HEAD，非 JSON、非 multipart 的主體會換成 `{}`。這裡不驗金鑰，和
POST /v1/documents 一樣由服務向閘道查驗。gateway/run.sh 在 LITELLM_WORKER_STARTUP_HOOKS 指定 `install`。
"""
import os
import re
import sys

import httpx
from starlette.requests import ClientDisconnect, Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from aigw import errors

PATH = "/v1/documents/uploads"
METHODS = ["OPTIONS", "POST", "HEAD", "PATCH", "DELETE"]
# 只屬於單一段連線的標頭不轉送
HOP = {"connection", "keep-alive", "proxy-authorization", "proxy-connection", "te", "trailer", "transfer-encoding",
       "upgrade", "host"}


def route(target: str, client: httpx.AsyncClient):
    """`target`：服務的 /v1/documents 位址。"""

    async def forward(request: Request) -> Response:
        upload_id = request.path_params.get("upload_id")
        if upload_id is not None and not re.fullmatch(r"[0-9a-f]+", upload_id):  # `..` 會讓轉送指到別的路徑
            said, sent = errors.answer(404, "no such upload")
            return JSONResponse(said, 404, sent)
        headers = [(name, value) for name, value in request.headers.items()
                   if name not in HOP and name != "x-gateway-route"]
        headers.append(("x-gateway-route", "documents"))
        body = request.stream() if request.method in ("POST", "PATCH") else None
        url = target + request.url.path[len("/v1/documents"):]
        try:
            reply = await client.request(request.method, url, headers=headers, content=body)
        except ClientDisconnect:  # 呼叫端斷線：服務留著已收到的部分
            return Response(status_code=499)
        except httpx.HTTPError:
            said, sent = errors.answer(503, "the service cannot be reached, retry later")
            return JSONResponse(said, 503, sent)
        kept = {name: value for name, value in reply.headers.items()
                if name not in HOP and name not in ("content-length", "server", "date")}
        return Response(reply.content, reply.status_code, kept)

    return forward


def install() -> None:
    app = sys.modules["litellm.proxy.proxy_server"].app
    client = httpx.AsyncClient(timeout=httpx.Timeout(3600, connect=10), trust_env=False)
    forward = route(os.environ["OCR_DOCUMENTS_URL"], client)
    # 放在最前面：LiteLLM 的 /v1/documents pass-through 也涵蓋子路徑
    app.router.routes[:0] = [Route(path, forward, methods=METHODS) for path in (PATH, PATH + "/{upload_id}")]
