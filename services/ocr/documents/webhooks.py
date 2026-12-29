"""Tell a caller's own server that a document has finished, as Standard Webhooks describes it, which is also what
OpenAI sends: https://github.com/standard-webhooks/standard-webhooks

Addresses are registered on the server by the administrator, one for a user of the gateway:

    scripts/webhook.sh set|list|remove|test

No request can name one, so a caller cannot make this service call anything. An event says which document and what
became of it, never what was read. Standard library only.
"""
from __future__ import annotations

import asyncio
import base64
import collections
import hashlib
import hmac
import json
import logging
import os
import secrets
import shlex
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path

from documents.results import document
from documents.store import Store

FILE = "webhooks.json"  # in the documents folder: it holds the signing secrets, and only its owner reads it
# seconds before each further try; after the last one the event is given up, the document can still be asked about
BACKOFF = (5, 30, 120, 600, 3600, 10800)
TIMEOUT = 10.0
AT_ONCE, EACH = 8, 2  # deliveries of one round, and of those the most for one user, so a dead address holds up few
log = logging.getLogger("uvicorn.error")


def check_url(url: str) -> str:
    """https, or http to this machine for a test."""
    try:
        parts = urllib.parse.urlsplit(url)
        host = parts.hostname
        parts.port  # raises for one that is no number
    except ValueError:
        raise ValueError(f"not an address: {url}") from None
    local = host in ("127.0.0.1", "::1", "localhost")
    if not host or parts.username or parts.password or parts.scheme not in ("https", "http") \
            or (parts.scheme == "http" and not local):
        raise ValueError("the address must be https://... without a user name (http only for 127.0.0.1)")
    return url


def signature(secret: str, event_id: str, timestamp: int, body: bytes) -> str:
    key = base64.b64decode(secret.removeprefix("whsec_"))
    signed = f"{event_id}.{timestamp}.".encode() + body
    return "v1," + base64.b64encode(hmac.new(key, signed, hashlib.sha256).digest()).decode()


class Endpoints:
    """The registrations. Read again when the file changes, so that registering needs no restart."""

    def __init__(self, path: Path):
        self.path = Path(path)
        self.read: tuple[int, dict[str, dict[str, str]]] = (-1, {})

    def all(self) -> dict[str, dict[str, str]]:
        try:
            changed = self.path.stat().st_mtime_ns
        except FileNotFoundError:
            return {}
        if changed != self.read[0]:
            try:
                found = json.loads(self.path.read_text(encoding="utf-8"))
                entries = {user: {"url": check_url(entry["url"]), "secret": str(entry["secret"])}
                           for user, entry in found.items()}
            except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
                log.error("%s cannot be used, no webhook is sent: %s", self.path, type(error).__name__)
                entries = {}
            self.read = (changed, entries)
        return self.read[1]

    def of(self, owner: str) -> dict[str, str] | None:
        """`owner`: as a job names it. A key without a user of its own has no webhook."""
        return self.all().get(owner.removeprefix("user:")) if owner.startswith("user:") else None

    def _write(self, entries: Mapping[str, Mapping[str, str]]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        handle, name = tempfile.mkstemp(dir=self.path.parent)  # made readable by its owner only
        with os.fdopen(handle, "w", encoding="utf-8") as file:
            json.dump(entries, file, indent=2)
        os.replace(name, self.path)

    def _entries(self) -> dict[str, dict[str, str]]:
        """What the file holds, to change it. A broken one is an error here, not an empty list to write over it."""
        return json.loads(self.path.read_text(encoding="utf-8")) if self.path.exists() else {}

    def set(self, user: str, url: str, rotate: bool = False) -> str:
        """Returns the secret to give to the receiver. A changed address keeps it unless `rotate`."""
        entries = self._entries()
        kept = None if rotate else entries.get(user, {}).get("secret")
        secret = kept or "whsec_" + base64.b64encode(secrets.token_bytes(32)).decode()
        entries[user] = {"url": check_url(url), "secret": secret}
        self._write(entries)
        return secret

    def remove(self, user: str) -> bool:
        entries = self._entries()
        if entries.pop(user, None) is None:
            return False
        self._write(entries)
        return True


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *_args, **_more):
        return None  # a signed event goes to the registered address and nowhere it points


# no proxy from the environment either: the address is the one that was registered
_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect)


def send(url: str, headers: Mapping[str, str], body: bytes, timeout: float = TIMEOUT) -> int:
    """The status of the answer, whose body is not read; 0 when there was none."""
    request = urllib.request.Request(url, data=body, headers=dict(headers), method="POST")
    try:
        with _OPENER.open(request, timeout=timeout) as reply:
            return reply.status
    except urllib.error.HTTPError as error:
        return error.code
    except Exception:  # a name that does not resolve, a refused or reset connection, a bad certificate
        return 0


def post(endpoint: Mapping[str, str], event: Mapping, clock: Callable[[], float] = time.time,
         deliver: Callable[..., int] = send) -> int:
    body = json.dumps(event, ensure_ascii=False, separators=(",", ":")).encode()
    now = int(clock())
    return deliver(endpoint["url"], {
        "content-type": "application/json", "user-agent": "macos-ai-gateway-webhooks/1",
        "webhook-id": event["id"], "webhook-timestamp": str(now),
        "webhook-signature": signature(endpoint["secret"], event["id"], now, body),
    }, body)


class Notifier:
    """Sends what the store has queued, until it is received or given up."""

    def __init__(self, store: Store, endpoints: Endpoints, deliver: Callable[..., int] = send,
                 interval: float = 2.0, backoff: Sequence[float] = BACKOFF):
        self.store, self.endpoints, self.deliver = store, endpoints, deliver
        self.interval, self.backoff = interval, tuple(backoff)
        self.task: asyncio.Task | None = None
        store.notifies = lambda owner: endpoints.of(owner) is not None

    async def start(self) -> None:
        self.task = asyncio.create_task(self._serve())

    async def stop(self) -> None:
        if self.task:
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)

    async def _serve(self) -> None:
        while True:
            try:
                await self.round()
            except Exception:
                log.exception("sending webhooks failed")
            await asyncio.sleep(self.interval)

    async def round(self) -> None:
        taken: collections.Counter[str] = collections.Counter()
        chosen = []
        for event in self.store.due_events(100):
            if len(chosen) < AT_ONCE and taken[event["owner"]] < EACH:
                taken[event["owner"]] += 1
                chosen.append(event)
        await asyncio.gather(*(self._one(event) for event in chosen))

    async def _one(self, event: dict) -> None:
        endpoint = self.endpoints.of(event["owner"])
        job = self.store.get(event["job_id"], event["owner"])
        if not endpoint or not job:  # no longer registered, or the document is gone
            self.store.forget_event(event["id"])
            return
        status = await asyncio.to_thread(post, endpoint, self._body(event, job), self.store.clock, self.deliver)
        if 200 <= status < 300:
            self.store.forget_event(event["id"])
        elif event["attempts"] < len(self.backoff):
            self.store.retry_event(event["id"], self.store.clock() + self.backoff[event["attempts"]])
        else:
            log.warning("webhook %s of document %s was not delivered (last status %s), given up",
                        event["id"], event["job_id"], status)
            self.store.forget_event(event["id"])

    def _body(self, event: dict, job: dict) -> dict:
        state = document(job, self.store.page_states(job["id"]))
        return {"id": event["id"], "object": "event", "type": event["type"], "created_at": int(event["created"]),
                "data": {name: state[name] for name in
                         ("id", "object", "status", "model", "task", "pages", "review_lines", "metadata", "error")}}


def main(arguments: Sequence[str]) -> int:
    from aigw.settings import Ocr, load

    usage = "usage: scripts/webhook.sh set USER_ID URL [--rotate] | list | remove USER_ID | test USER_ID"
    endpoints = Endpoints(load(Ocr).documents_dir / FILE)
    try:
        match list(arguments):
            case ["set", user, url, *more] if more in ([], ["--rotate"]):
                if user in ("", "default_user_id"):
                    raise ValueError("give the user_id of the caller's keys")
                endpoints.set(user, url, rotate=bool(more))
                # the secret itself is not printed: it would stay in scrollback and in whatever records this output
                print("registered. Read the signing secret with this and give it to the receiver over a safe channel:\n"
                      f"jq -r --arg user {shlex.quote(user)} '.[$user].secret' {shlex.quote(str(endpoints.path))}")
            case ["list"]:
                for user, entry in endpoints._entries().items():
                    print(f"{user}\t{entry['url']}")
            case ["remove", user]:
                if not endpoints.remove(user):
                    print(f"error: {user} has no webhook", file=sys.stderr)
                    return 1
                print("removed")
            case ["test", user]:
                endpoint = endpoints.of(f"user:{user}")
                if not endpoint:
                    print(f"error: {user} has no webhook", file=sys.stderr)
                    return 1
                status = post(endpoint, {"id": f"evt_{secrets.token_hex(12)}", "object": "event",
                                         "type": "webhook.test", "created_at": int(time.time()), "data": {}})
                print(f"the receiver answered {status}" if status else "no answer")
                return 0 if 200 <= status < 300 else 1
            case _:
                print(usage, file=sys.stderr)
                return 2
    except (OSError, ValueError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
