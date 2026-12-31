"""透過閘道讀取一張影像或整份 PDF：具型別的結果，遇到暫時性的狀態碼會重試。"""
from __future__ import annotations

import base64
import http.client
import json
import os
import random
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from collections.abc import Callable, Collection, Iterable, Mapping
from dataclasses import dataclass
from email.message import Message
from typing import IO, Any

# 520 到 524 與 530 是 Cloudflare 的：它從後方的閘道拿不到可用的回應，或它的 tunnel 斷了（530）。
# 不含 525 與 526：後方的 TLS 交握或憑證失敗是必須有人修正的設定
RETRY_STATUS = frozenset({429, 502, 503, 504, 520, 521, 522, 523, 524, 530})
# 閘道送出時會把服務的 Retry-After 改名
RETRY_AFTER = ("Retry-After", "llm_provider-retry-after")


class GatewayError(Exception):
    """任何讓頁面沒能讀成的情況。

    status：HTTP 狀態，沒有任何回應時為 None；str() 以它開頭，`message` 則不含它。retry_after：閘道要求等待的秒數。"""

    def __init__(self, message: str, status: int | None = None, retry_after: float | None = None):
        super().__init__(message)
        self.message, self.status, self.retry_after = message, status, retry_after

    def __str__(self) -> str:
        return self.message if self.status is None else f"HTTP {self.status}: {self.message}"


class RateLimited(GatewayError):
    """429：佇列已滿。"""


class Unavailable(GatewayError):
    """閘道或其 worker 無法回應：502、503、504、520 到 524、530、無法連線、逾時，或回應在途中被截斷。"""


class Untrusted(GatewayError):
    """憑證驗證失敗：根憑證缺少或不是同一張，或路徑上有東西拆開了 TLS。

    什麼都沒送出，金鑰和頁面都沒有，重試也不會改變結果。"""


class Unauthorized(GatewayError):
    """401 或 403：金鑰錯誤或無權使用該模型。或沒有 HTTP 狀態：閘道不接受用戶端憑證，或要求憑證但沒有提供。"""


class Rejected(GatewayError):
    """要求被拒絕，而且再送仍會被拒絕：請修正它。重新導向（3xx）屬於此類：不會跟隨，所以必須改 base_url 或閘道前方的
    設定。"""


class Unread(GatewayError):
    """整份文件的讀取失敗，或有頁面讀不出來：`message` 是服務說的原因。"""


class InvalidResponse(GatewayError):
    """回 200 但內容不是文件所載的結果。"""


@dataclass(frozen=True)
class Char:
    text: str
    confidence: float
    polygon: tuple[tuple[int, int], ...]


@dataclass(frozen=True)
class Word:
    text: str  # 行文字中以空白分開的一段：line.text[start:end]
    start: int
    end: int
    confidence: float
    polygon: tuple[tuple[int, int], ...]  # 左上、右上、右下、左下（依閱讀方向），影像像素


@dataclass(frozen=True)
class Line:
    text: str
    confidence: float
    bbox: tuple[int, int, int, int]
    polygon: tuple[tuple[int, int], ...]
    vertical: bool
    status: str | None  # hybrid-ocr：agreed | resolved | review；pp-ocr：被印章或另一張紙壓住的行標 review
    marked: str | None  # hybrid-ocr：需要人工查看處以 ⟦…⟧ 標示的文字
    chars: tuple[Char, ...] | None  # 讀取時要求 char_boxes 則 `text` 每個字元一個，否則為 None
    alternatives: tuple[str, ...] = ()  # hybrid-ocr：各讀取器對這一行讀到的內容，僅在與 `text` 不同時提供
    words: tuple[Word, ...] = ()  # 閘道尚未提供詞框時為空


@dataclass(frozen=True)
class Region:
    type: str  # doc_title、paragraph_title、text、table、seal、image、header_image、……
    bbox: tuple[int, int, int, int]  # [x0, y0, x1, y1]，以送出影像的座標表示
    score: float
    text: str


@dataclass(frozen=True)
class Reading:
    text: str
    lines: tuple[Line, ...]
    width: int
    height: int
    engine: str
    seconds: float
    review: int  # 仍待複查的行
    decoder: str | None  # 有爭議的行怎麼處理（hybrid-ocr）
    truncated: bool  # 模型輸出過長：請複查該頁
    regions: tuple[Region, ...] = ()  # 版面區域，依閱讀順序：markdown 與 json 任務才有，否則為空
    dewarped: bool = False  # 頁面被判定為拍照影像，讀取前已先壓平


@dataclass(frozen=True)
class DocumentLine:
    text: str
    confidence: float | None  # None：引擎不提供
    bbox: tuple[int, int, int, int]  # [x0, y0, x1, y1]，以送出頁面的像素表示，為旋轉前的座標
    review: bool  # 需要人工檢查
    alternatives: tuple[str, ...]  # 各讀取器對該行意見不一時，各自讀到的內容
    # hybrid-ocr：agreed | resolved | review，兩個讀取器比較的結果；它不取代 `review`。
    # None：只有一個讀取器，或閘道尚未提供
    status: str | None = None
    words: tuple[Word, ...] = ()  # 閘道尚未提供詞框時為空
    chars: tuple[Char, ...] | None = None  # 讀取時要求 char_boxes 才有
    polygon: tuple[tuple[int, int], ...] = ()  # 同 Line.polygon；引擎沒給時為空


@dataclass(frozen=True)
class Page:
    page: int  # 在送出檔案中的頁碼，從 1 起算
    width: int
    height: int
    rotation: int  # 為轉正而逆時針旋轉的角度
    text: str  # 任務為 kv 時為空，它只讀欄位
    lines: tuple[DocumentLine, ...]  # 引擎沒有行時為空（sikadeer-ocr）
    review: bool  # 整頁需要人工檢查：疑點沒有對應的行，或讀取被截斷


@dataclass(frozen=True)
class Redaction:
    page: int  # 在送出檔案中的頁碼，從 1 起算
    type: str  # tw_id、arc、passport、phone、……
    bbox: tuple[int, int, int, int]  # 需遮蓋的範圍，以送出頁面的像素表示，為旋轉前的座標


@dataclass(frozen=True)
class Document:
    model: str | None  # 讀取它的引擎；只有主金鑰的回應有
    pages: tuple[Page, ...]
    redactions: tuple[Redaction, ...] = ()  # 所要求的個人資料位置；沒有任何內容被遮蓋或省略


# 服務送來的是 JSON：下面的值在讀取時逐一檢查，形狀不對就是 InvalidResponse
def _points(value: Iterable[Any]) -> tuple[tuple[int, int], ...]:
    return tuple((int(x), int(y)) for x, y in value)


def _box(value: Iterable[Any]) -> tuple[int, int, int, int]:
    x0, y0, x1, y1 = (int(v) for v in value)
    return x0, y0, x1, y1


def _chars(raw: Mapping[str, Any]) -> tuple[Char, ...] | None:
    chars = raw.get("chars")
    return None if chars is None else tuple(Char(c["text"], float(c["confidence"]), _points(c["polygon"])) for c in chars)


def _words(raw: Mapping[str, Any]) -> tuple[Word, ...]:
    return tuple(Word(w["text"], int(w["start"]), int(w["end"]), float(w["confidence"]), _points(w["polygon"]))
                 for w in raw.get("words", ()))


def _line(raw: Mapping[str, Any]) -> Line:
    read = (reading.get("text", "") for reading in raw.get("readings", {}).values())
    return Line(text=raw["text"], confidence=float(raw.get("confidence", 0.0)), bbox=_box(raw["bbox"]),
                polygon=_points(raw.get("polygon", ())), vertical=bool(raw.get("vertical", False)),
                status=raw.get("status"), marked=raw.get("marked"),
                chars=_chars(raw),
                alternatives=tuple(dict.fromkeys(text for text in read if text and text != raw["text"])),
                words=_words(raw))


def _region(raw: Mapping[str, Any]) -> Region:
    return Region(type=raw["type"], bbox=_box(raw["bbox"]), score=float(raw.get("score", 0.0)),
                  text=raw.get("text", ""))


def _check_boxes(lines: Iterable[Line | DocumentLine], char_boxes: bool, word_boxes: bool) -> None:
    """要求了框卻對不上行文字的回應是壞的。訊息絕不含頁面文字：呼叫端會把它寫進日誌。"""
    for line in lines:
        if char_boxes and (line.chars is None or "".join(c.text for c in line.chars) != line.text):
            raise InvalidResponse("char_boxes asked for, but the boxes do not match a line")
        if word_boxes and ("".join("".join(w.text.split()) for w in line.words) != "".join(line.text.split())
                           or any(line.text[w.start:w.end] != w.text for w in line.words)):
            raise InvalidResponse("word_boxes asked for, but the words do not cover a line")


def parse(body: Mapping[str, Any], char_boxes: bool = False, word_boxes: bool = False) -> Reading:
    """以 response_format json_object 做的 chat completion 內容 -> Reading。

    有 char_boxes 時，每一行的文字每個字元都必須有一個框：框屬於文字，缺框的行代表回應損壞，不在這裡補救。
    word_boxes 同理：每個非空白字元都必須屬於某個詞。"""
    try:
        choice = body["choices"][0]
        result = json.loads(choice["message"]["content"])
        truncated = choice.get("finish_reason") == "length"
    except (KeyError, IndexError, TypeError, ValueError) as error:
        raise InvalidResponse(f"not the documented result: {error!r}") from error
    return parse_result(result, char_boxes, truncated, word_boxes)


def parse_result(result: Mapping[str, Any], char_boxes: bool = False, truncated: bool = False,
                 word_boxes: bool = False) -> Reading:
    """結果本身，即該 chat completion 內容所含的物件 -> Reading。"""
    try:
        lines = tuple(_line(raw) for raw in result["lines"])
        _check_boxes(lines, char_boxes, word_boxes)
        return Reading(
            text=result["text"], lines=lines, width=int(result["width"]),
            height=int(result["height"]), engine=result["engine"], seconds=float(result["seconds"]),
            review=int(result.get("review", 0)), decoder=result.get("decoder"),
            truncated=truncated,
            regions=tuple(_region(raw) for raw in result.get("regions", ())),
            dewarped="dewarp" in result.get("model_versions", {}))
    except (KeyError, IndexError, TypeError, ValueError) as error:
        raise InvalidResponse(f"not the documented result: {error!r}") from error


def _get(raw: Mapping[str, Any], name: str, *kinds: type) -> Any:
    """document.v1 的一個欄位。錯誤訊息只指出欄位名稱，絕不含其值，因為值可能是頁面文字。"""
    value = raw[name]
    if not isinstance(value, kinds):
        raise TypeError(f"{name} is not {' or '.join(kind.__name__ for kind in kinds)}")
    return value


def _document_line(raw: Mapping[str, Any], alternatives: Mapping[str, tuple[str, ...]]) -> DocumentLine:
    confidence = _get(raw, "confidence", int, float, type(None))
    x0, y0, x1, y1 = (round(at) for at in _get(raw, "bbox", list))
    return DocumentLine(text=_get(raw, "text", str), confidence=None if confidence is None else float(confidence),
                        bbox=(x0, y0, x1, y1), review=_get(raw, "review", bool),
                        alternatives=alternatives.get(_get(raw, "id", str), ()),
                        status=_get(raw, "status", str, type(None)) if "status" in raw else None,
                        words=_words(raw), chars=_chars(raw),
                        polygon=_points(raw.get("polygon") or ()))


def _page(raw: Mapping[str, Any], review: Iterable[Mapping[str, Any]], truncated: bool) -> Page:
    """review：本頁的項目。"""
    if raw["status"] != "ok":  # 不可把讀不出的頁當成空白頁
        raise ValueError("a page was not read")
    alternatives: dict[str, tuple[str, ...]] = {}
    for entry in review:
        line = _get(entry, "line_id", str, type(None))
        texts = tuple(_get(reading, "text", str) for reading in _get(entry, "alternatives", list))
        if line is None:
            truncated = True
        else:
            alternatives[line] = alternatives.get(line, ()) + texts
    return Page(page=_get(raw, "page", int), width=_get(raw, "width", int), height=_get(raw, "height", int),
                rotation=_get(raw, "rotation", int), text=_get(raw, "text", str, type(None)) or "",
                lines=tuple(_document_line(line, alternatives) for line in _get(raw, "lines", list)), review=truncated)


def _redaction(raw: Mapping[str, Any]) -> Redaction:
    x0, y0, x1, y1 = (round(at) for at in _get(raw, "bbox", list))
    return Redaction(page=_get(raw, "page", int), type=_get(raw, "type", str), bbox=(x0, y0, x1, y1))


def parse_document(body: Mapping[str, Any], redact: Collection[str] = (), char_boxes: bool = False,
                   word_boxes: bool = False) -> Document:
    """GET /v1/documents/{id}/result?format=document.v1 的回應 -> Document。

    redact：所要求的個人資料種類。回應若沒有說找過它們，空清單會被當成頁面沒有任何個資：那是損壞的回應。"""
    try:
        if redact and set(_get(body, "redact_entities", list)) != set(redact):
            raise ValueError("the personal data asked for was not looked for")
        if body["schema"] != "document.v1":
            raise ValueError("schema is not document.v1")
        review = [(_get(entry, "page", int), entry) for entry in _get(body, "review", list)]
        truncated = {_get(entry, "page", int) for entry in _get(body, "warnings", list) if entry["code"] == "truncated"}
        pages = tuple(_page(raw, [entry for at, entry in review if at == raw["page"]], raw["page"] in truncated)
                      for raw in _get(body, "pages", list))
        if not pages:
            raise ValueError("no pages")
        _check_boxes((line for page in pages for line in page.lines), char_boxes, word_boxes)
        return Document(model=_get(body, "model", str) if "model" in body else None, pages=pages,
                        redactions=tuple(map(_redaction, _get(body, "redactions", list))) if redact else ())
    except (KeyError, TypeError, ValueError, OverflowError) as error:
        raise InvalidResponse(f"not the documented result: {error!r}") from error


def retry_after(headers: Mapping[str, str] | Message[str, str] | None) -> float | None:
    for name in RETRY_AFTER:
        value = (headers or {}).get(name)
        if value:
            try:
                return max(0.0, float(value))
            except ValueError:
                return None
    return None


class NoRedirect(urllib.request.HTTPRedirectHandler):
    """重新導向是要回報的回應，不是要前往的位址。urllib 會帶著收到的所有 header 在那裡重送要求，金鑰與 service token
    就會送到沒人設定過的主機，而該主機回的任何內容都會被當成閘道的讀取結果。"""

    def http_error_302(self, req: urllib.request.Request, fp: IO[bytes], code: int, msg: str,
                       headers: http.client.HTTPMessage) -> None:
        # 沒有人接手，因此 urllib 會拋出重新導向本身的 HTTPError，且從不讀取它指向何處
        return None

    http_error_301 = http_error_303 = http_error_307 = http_error_308 = http_error_302


def redirected(status: int, location: str | None) -> str:
    """重新導向時要怎麼說。指向的位置只提主機名：位址其餘部分可能帶有發出它的 proxy 的 token。"""
    try:
        host = urllib.parse.urlsplit(location or "").hostname
    except ValueError:
        host = None
    where = f" to {host}" if host else ""
    return (f"the gateway answered with a redirect ({status}{where}), which is not followed: the key would go with it. "
            "Check base_url and what stands in front of the gateway")


NO_CLIENT_CERTIFICATE = "the gateway did not accept the client certificate, or none was given"


def refused_client_certificate(error: BaseException) -> bool:
    """閘道針對我方憑證（或缺少憑證）發出的 alert。TLS 1.3 在交握之後才送出，所以可能在讀取回應時、於 URLError 之外出
    現。"""
    cause = error.reason if isinstance(error, urllib.error.URLError) else error
    alert = str(cause.reason) if isinstance(cause, ssl.SSLError) else ""
    return "ALERT" in alert and ("CERTIFICATE" in alert or "UNKNOWN_CA" in alert)


ALERT_WAIT = 2.0  # 秒；alert 緊接著交握送到，沒有 alert 的閘道什麼都不會說


class _Listener(http.client.HTTPSConnection):
    """只接聽的連線：交握後什麼都不送，連要求也不送。"""

    def connect(self) -> None:
        super().connect()
        self.sock.settimeout(ALERT_WAIT)
        self.sock.recv(1)  # 拋出該 alert
        raise ConnectionError("no alert")


class _Listen(urllib.request.HTTPSHandler):
    def __init__(self, context: ssl.SSLContext | None) -> None:
        super().__init__(context=context)
        self.given = context

    def https_open(self, req: urllib.request.Request) -> http.client.HTTPResponse:
        return self.do_open(_Listener, req, context=self.given)


class OcrClient:
    """base_url：`/v1/chat/completions` 與 `/v1/documents` 所在位置，不含路徑。

    ca_file：憑證由你自己的憑證機構簽發的閘道所用的根憑證（PEM）。此時它是唯一受信任的：不含系統憑證，也不含
    SSL_CERT_FILE 與 SSL_CERT_DIR，因此即使電腦信任防火牆自己的根憑證，檢查 TLS 的防火牆也無法冒充閘道。
    client_cert：本呼叫端的憑證（PEM），供要求憑證（mutual TLS）的閘道使用。client_key：其私鑰，除非同一個檔案兩者
    都有。
    headers：每個要求都會帶上，例如 Cloudflare Access service token 的兩個 header。
    model：讀頁面的引擎。預設不指定：read_file() 不送這個欄位、由閘道決定；read() 走的 Chat Completions 規定要有，送
    hybrid-ocr。
    max_wait：重試前最長等待秒數，不論閘道的 Retry-After 要求多久。
    sleep 與 random：可替換，讓測試不必真的等待。

    金鑰與 `headers` 只送到 base_url：重新導向從不跟隨，而是以 Rejected 拋出。"""

    def __init__(self, base_url: str, api_key: str, *, model: str | None = None, timeout: float = 600.0,
                 max_retries: int = 4, backoff: float = 1.0, max_wait: float = 60.0,
                 headers: Mapping[str, str] | None = None,
                 ca_file: str | os.PathLike[str] | None = None,
                 client_cert: str | os.PathLike[str] | None = None, client_key: str | os.PathLike[str] | None = None,
                 sleep: Callable[[float], None] = time.sleep, jitter: Callable[[], float] = random.random):
        if ca_file is not None and not base_url.lower().startswith("https://"):
            raise ValueError("ca_file needs an https:// base_url: without TLS there is no certificate to check")
        if client_cert is not None and not base_url.lower().startswith("https://"):
            raise ValueError("client_cert needs an https:// base_url: without TLS no certificate is shown")
        if client_key is not None and client_cert is None:
            raise ValueError("client_key needs client_cert")
        self.url = base_url.rstrip("/") + "/v1/chat/completions"
        self.documents_url = base_url.rstrip("/") + "/v1/documents"
        self.api_key, self.model, self.timeout = api_key, model, timeout
        self.max_retries, self.backoff, self.max_wait = max_retries, backoff, max_wait
        self.headers = dict(headers or {})
        self.context = None
        handlers: list[urllib.request.BaseHandler] = [NoRedirect()]
        if ca_file is not None or client_cert is not None:
            self.context = ssl.create_default_context(cafile=ca_file)
            if client_cert is not None:
                self.context.load_cert_chain(client_cert, client_key)
            handlers.append(urllib.request.HTTPSHandler(context=self.context))
        self.opener = urllib.request.build_opener(*handlers)
        self.listener = urllib.request.build_opener(_Listen(self.context))
        self.sleep, self.jitter = sleep, jitter

    def request(self, image: bytes, media_type: str, banned_chars: str, char_boxes: bool, task: str,
                dewarp: bool = True) -> bytes:
        body: dict[str, Any] = {
            "model": self.model or "hybrid-ocr", "temperature": 0, "response_format": {"type": "json_object"}, "task": task,
            "messages": [{"role": "user", "content": [{"type": "image_url", "image_url": {
                "url": f"data:{media_type};base64," + base64.b64encode(image).decode("ascii")}}]}],
        }
        if banned_chars:
            body["banned_chars"] = banned_chars
        if char_boxes:
            body["char_boxes"] = True
        if not dewarp:  # 否則省略，讓沒有這個欄位的舊版閘道仍接受要求
            body["dewarp"] = False
        return json.dumps(body).encode("utf-8")

    def _once(self, url: str, payload: bytes | None, method: str = "POST",
              headers: Mapping[str, str] | None = None) -> tuple[Mapping[str, Any], float | None]:
        """-> (回應, 它要求幾秒後再問)"""
        request = urllib.request.Request(url, payload, {
            "Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json",
            "User-Agent": "macos-ai-gateway-client", **self.headers, **(headers or {})}, method=method)
        try:
            with self.opener.open(request, timeout=self.timeout) as reply:
                return json.loads(reply.read()), retry_after(reply.headers)
        except urllib.error.HTTPError as error:
            with error:  # 關閉連線，重新導向也一樣，它的內容沒有人讀
                raise self._error(error) from error
        # 網路在送出與讀取回應期間可能對呼叫造成的一切狀況。urllib 只包裝回應開始前發生的事：內容被截短或狀態列不是 HTTP
        # 時，例外會原樣冒出
        except (OSError, http.client.HTTPException) as error:
            if refused_client_certificate(error):
                raise Unauthorized(NO_CLIENT_CERTIFICATE) from error
            if isinstance(getattr(error, "reason", error), (BrokenPipeError, ConnectionResetError, ssl.SSLEOFError)):
                self._ask_why(url)
            reason = getattr(error, "reason", None)
            if isinstance(reason, ssl.SSLCertVerificationError):
                raise Untrusted(f"the certificate of the gateway did not verify: {reason.verify_message}") from error
            # http.client 會在訊息中引用收到的內容：只寫例外種類名稱
            said = error if isinstance(error, OSError) else type(error).__name__
            raise Unavailable(f"no answer from the gateway: {said}") from error
        except ValueError as error:
            raise InvalidResponse(f"the answer is not JSON: {error}") from error

    def _ask_why(self, url: str) -> None:
        """拒絕用戶端憑證的閘道說完就立刻關閉。若此時我們的要求仍在傳送中，傳送會失敗，alert 就再也讀不到了。任何其他
        要求不論多小都可能發生同樣情況，所以重新連線並只接聽。"""
        if not url.lower().startswith("https://"):
            return
        try:
            self.listener.open(url, timeout=self.timeout)
        except (OSError, http.client.HTTPException) as error:
            if refused_client_certificate(error):
                raise Unauthorized(NO_CLIENT_CERTIFICATE) from error

    @staticmethod
    def _error(error: urllib.error.HTTPError) -> GatewayError:
        if 300 <= error.code < 400:
            return Rejected(redirected(error.code, error.headers.get("Location")), error.code)
        try:
            message = json.loads(error.read())["error"]["message"]
        except (ValueError, KeyError, TypeError):
            message = error.reason or "error"
        status, after = error.code, retry_after(error.headers)
        if status == 429:
            return RateLimited(message, status, after)
        if status in RETRY_STATUS:
            return Unavailable(message, status, after)
        if status in (401, 403):
            return Unauthorized(message, status)
        return Rejected(message, status)

    def _send(self, url: str, payload: bytes | None, method: str = "POST",
              headers: Mapping[str, str] | None = None) -> tuple[Mapping[str, Any], float | None]:
        """回應；遇到會自行消失的錯誤時重新要求。"""
        for attempt in range(self.max_retries + 1):
            try:
                return self._once(url, payload, method, headers)
            except (RateLimited, Unavailable) as error:
                if attempt == self.max_retries:
                    raise
                wait = error.retry_after
                if wait is None:
                    wait = self.backoff * 2 ** attempt * (0.5 + self.jitter())
                # 路徑上的 proxy 可能要求等一天，或超過 time.sleep() 能接受的值
                self.sleep(min(wait, self.max_wait))
        raise AssertionError("unreachable")  # pragma: no cover

    def read(self, image: bytes, media_type: str = "image/png", *, banned_chars: str = "",
             char_boxes: bool = False, task: str = "text", dewarp: bool = True,
             word_boxes: bool = False) -> Reading:
        """一張影像 -> 它的讀取結果。遇到 RETRY_STATUS 與沒有回應時以退避方式重試。

        word_boxes：要求每行都有詞框（`lines[].words`）；太舊、不給詞框的閘道拋 InvalidResponse。

        dewarp：拍照的頁面在讀取前先壓平，結果中的 `dewarped` 會說明。False 則照送出的樣子讀取。"""
        payload = self.request(image, media_type, banned_chars, char_boxes, task, dewarp)
        return parse(self._send(self.url, payload)[0], char_boxes, word_boxes)

    def read_file(self, file: bytes, media_type: str = "application/pdf", *, task: str = "text",
                  dpi: int = 200, redact: Collection[str] = (), banned_chars: str = "",
                  char_boxes: bool = False, word_boxes: bool = False) -> Document:
        """整份 PDF 或影像 -> 各頁。走文件 API：上傳、等它讀完、取結果，再從伺服器刪除。

        dpi：PDF 頁面算繪的解析度，72 到 300。任何一頁讀不出來，整個呼叫失敗（Unread）。上傳帶固定的
        Idempotency-Key，重試不會讀第二次；其餘重試方式同 read()。等它讀完最多 `timeout` 秒。
        redact：要尋找的個人資料種類，例如 ("tw_id", "arc", "passport")；其位置在 `redactions`。文字與行中仍保留它
        們：是否剔除由呼叫端決定。
        banned_chars、char_boxes、word_boxes：同 read()，行在 `pages[].lines`。"""
        fields = {"task": task, "dpi": str(dpi)}
        if self.model:
            fields["model"] = self.model
        if banned_chars:
            fields["banned_chars"] = banned_chars
        if char_boxes:
            fields["char_boxes"] = "true"
        if redact:
            fields["redact_entities"] = ",".join(redact)
        boundary = uuid.uuid4().hex
        parts = [f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n'.encode()
                 for name, value in fields.items()]
        parts += [f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="upload"\r\n'
                  f'Content-Type: {media_type}\r\n\r\n'.encode(), file, f"\r\n--{boundary}--\r\n".encode()]
        job, wait = self._send(self.documents_url, b"".join(parts), headers={
            "Content-Type": f"multipart/form-data; boundary={boundary}", "Idempotency-Key": uuid.uuid4().hex})
        try:
            url = f"{self.documents_url}/{urllib.parse.quote(str(job['id']), safe='')}"
        except (KeyError, TypeError) as error:
            raise InvalidResponse(f"not the documented result: {error!r}") from error
        try:
            waited = 0.0
            while (status := job.get("status")) not in ("completed", "failed"):
                if waited >= self.timeout:
                    raise Unavailable(f"the document was not read within {self.timeout:g} seconds")
                pause = min(max(wait if wait is not None else self.backoff, 0.1), self.max_wait)
                self.sleep(pause)
                waited += pause
                job, wait = self._send(url, None, "GET")
            if status == "failed":
                raise Unread(str(job.get("error") or "the document could not be read"))
            result = self._send(url + "/result?format=document.v1", None, "GET")[0]
            return parse_document(result, redact, char_boxes, word_boxes)
        finally:
            # 用完就刪：結果不必在伺服器上多留。刪不掉時伺服器到期會自己刪，不蓋掉原本的結果或錯誤
            try:
                self._once(url, None, "DELETE")
            except GatewayError:
                pass
