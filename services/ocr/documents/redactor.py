"""task=redact 的文件：一頁交給去識別化服務，收回塗好的頁面與塗了什麼。

偵測與塗抹全在那個服務（services/redact），這裡只負責送與收。回傳的內容不含頁面上的原文。
"""
from __future__ import annotations

import asyncio
import base64
import json

import httpx

from aigw.queueing import Rejected

# 一頁的工作上限（REDACT_JOB_TIMEOUT 900 秒）加上排隊；超過就讓排程器重試
TIMEOUT = 1000.0
MAX_WAIT = 30.0  # 兩次詢問之間最多等待的秒數
# 文件工作在佇列裡讓互動請求先走
PRIORITY = "low"
# 塗法的欄位，名稱與同步端點相同；沒有給的照去識別化服務的預設
FIELDS = ("mask_review", "pad", "fill", "dry_run")
# 每頁結果中由去識別化服務決定的欄位
REPORTED = ("findings", "width", "height", "review", "truncated", "name_model", "address_model")


def request_body(picture: bytes, media_type: str, ocr_model: str, asked: dict) -> dict:
    """`asked` 是隨工作保留的上傳欄位。"""
    uri = f"data:{media_type};base64," + base64.b64encode(picture).decode("ascii")
    body: dict[str, object] = {
        "model": "redact",
        "messages": [{"role": "user", "content": [{"type": "image_url", "image_url": {"url": uri}}]}],
        "ocr_model": ocr_model,
        **{name: asked[name] for name in FIELDS if name in asked},
    }
    if "redact_entities" in asked:  # 省略是全部，空清單是不找文字
        body["entities"] = asked["redact_entities"]
    if "redact_visual" in asked:
        body["visual"] = asked["redact_visual"]
    return body


def pause(reply: httpx.Response) -> float:
    given = reply.headers.get("retry-after", "")
    return min(float(given), MAX_WAIT) if given.isdecimal() else 5.0


async def redact(client: httpx.AsyncClient, body: dict, tenant: str) -> tuple[dict, bytes | None]:
    """-> (這一頁的結果, 塗好的 PNG；dry_run 時為 None)。服務忙碌時等待，那不算一次失敗。"""
    headers = {"X-Priority": PRIORITY, "X-Tenant-Id": tenant}
    loop = asyncio.get_running_loop()
    deadline = loop.time() + TIMEOUT
    while True:
        reply = await client.post("/v1/chat/completions", json=body, headers=headers, timeout=TIMEOUT)
        if reply.status_code not in (429, 503) or loop.time() >= deadline:
            break
        await asyncio.sleep(pause(reply))
    if reply.status_code in (400, 413, 422):  # 問題出在頁面或要求本身：重試沒有幫助
        raise Rejected(reply.status_code, reply.json()["error"]["message"])
    reply.raise_for_status()
    found = json.loads(reply.json()["choices"][0]["message"]["content"])
    result = {name: found[name] for name in REPORTED}
    image = found["image"]
    return result, None if image is None else base64.b64decode(image.partition(",")[2])
