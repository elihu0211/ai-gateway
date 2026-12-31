"""SQLite 中的工作與其頁面，讓工作能撐過重新啟動。
資料庫由一個行程擁有。代呼叫端做的每個查詢都帶擁有者，因此呼叫端永遠碰不到別人的工作。上傳的檔案在工作結束時立即移除；結
果保留到工作過期。內容以每份文件自己的金鑰加密（encryption.py），移除工作時先清掉那把金鑰。磁碟拒絕刪除的檔案會回報，並在每次清掃時重試。工作消失後，對它所做的事會以刪除紀錄（records.py）保留一
段自己的期限。
"""
from __future__ import annotations

import json
import logging
import secrets
import shutil
import sqlite3
import threading
import time
from collections.abc import Callable, Sequence
from pathlib import Path

from cryptography.exceptions import InvalidTag

from documents import encryption
from documents.records import statement

QUEUED, PROCESSING, COMPLETED, FAILED = "queued", "processing", "completed", "failed"
PENDING = "pending"
ACTIVE = (QUEUED, PROCESSING)
MAX_ATTEMPTS = 3

log = logging.getLogger("uvicorn.error")

SCHEMA = """
pragma journal_mode = wal;
pragma synchronous = full;
pragma foreign_keys = on;
pragma secure_delete = on;
create table if not exists jobs (
  id text primary key, owner text not null, status text not null, lane text not null,
  model text not null, task text not null, dpi integer not null,
  filename text not null, media_type text not null, bytes integer not null, fingerprint text not null,
  pages integer, splits integer not null default 0, error text, idempotency_key text,
  created real not null, updated real not null, expires real not null,
  sha256 text, file_deleted real, results_deleted real, delete_reason text, page_selection text,
  unique (owner, idempotency_key)
);
create table if not exists pages (
  job_id text not null references jobs (id) on delete cascade, number integer not null,
  status text not null, attempts integer not null default 0, review integer not null default 0,
  result text, error text, updated real not null, output blob,
  primary key (job_id, number)
);
create index if not exists pages_by_status on pages (status, job_id);
create table if not exists deletions (
  job_id text primary key, owner text not null, deleted real not null, statement text not null
);
-- finished documents a webhook has not yet been told about
create table if not exists events (
  id text primary key, job_id text not null, owner text not null, type text not null,
  created real not null, attempts integer not null default 0, next_attempt real not null
);
"""
# 較早版本建立的資料庫缺少的欄位；較早版本會忽略它們，因此可以退回舊版
ADDED = {"sha256": "text", "file_deleted": "real", "results_deleted": "real", "delete_reason": "text",
         "page_selection": "text", "metadata": "text", "options": "text", "wrapped_key": "blob"}
ADDED_TO_PAGES = {"output": "blob"}  # 塗好的頁面（task=redact）
# output 可能很大，只在取檔案時讀
PAGE_COLUMNS = "job_id, number, status, attempts, review, result, error, updated"
SEALED = ("filename", "metadata", "options")  # jobs 中以文件金鑰加密的欄位


class IdempotencyConflict(Exception):
    """同一個 Idempotency-Key 帶著不同的請求。"""


class NotDeleted(Exception):
    """上傳的檔案仍在磁碟上。清掃會再試，另一次刪除也會。"""


class Store:
    def __init__(self, folder: Path, ttl: float, clock: Callable[[], float] = time.time,
                 record_ttl: float = float("inf"), *, key: bytes):
        self.folder, self.ttl, self.clock = Path(folder), ttl, clock
        self.key = key  # 只用來包各文件的金鑰
        self.record_ttl = record_ttl
        self.notifies: Callable[[str], bool] = lambda owner: False  # 是否通知此擁有者文件完成
        self.files, self.incoming = self.folder / "files", self.folder / "incoming"
        for path in (self.folder, self.files, self.incoming):
            path.mkdir(parents=True, exist_ok=True)
            path.chmod(0o700)
        self.leftovers: list[Path] = []  # 先前執行留下的半成品上傳
        self.lock = threading.RLock()
        self.db = sqlite3.connect(self.folder / "documents.db", check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)
        for table, added in (("jobs", ADDED), ("pages", ADDED_TO_PAGES)):
            columns = {row["name"] for row in self.db.execute(f"pragma table_info({table})")}
            for name, kind in added.items():
                if name not in columns:
                    self.db.execute(f"alter table {table} add column {name} {kind}")

    def close(self) -> None:
        self.db.close()

    def source(self, job_id: str) -> Path:
        return self.files / job_id / "source"

    def _all(self, sql: str, *values) -> list[dict]:
        with self.lock:
            return [dict(row) for row in self.db.execute(sql, values)]

    def _one(self, sql: str, *values) -> dict | None:
        rows = self._all(sql, *values)
        return rows[0] if rows else None

    def _total(self, sql: str, *values) -> dict:
        """必定回傳一列的查詢（例如彙總）的那一列。"""
        row = self._one(sql, *values)
        if row is None:
            raise RuntimeError("an aggregate query gave no row")
        return row

    # 加解密。沒有 wrapped_key 的列是升級前建立的明文列

    def _key_of(self, job_id: str) -> bytes:
        row = self._one("select wrapped_key from jobs where id = ?", job_id)
        return self._unwrap(job_id, row["wrapped_key"]) if row and row["wrapped_key"] else b""

    def _unwrap(self, job_id: str, wrapped: bytes) -> bytes:
        return encryption.unseal(self.key, wrapped, f"key:{job_id}")

    def _found(self, job: dict | None) -> dict | None:
        return self._opened(job) if job else None

    def _opened(self, job: dict) -> dict:
        """解密後的工作列；`key` 是它的文件金鑰，交給讀上傳檔的行程。"""
        wrapped = job.pop("wrapped_key", None)
        job["key"] = self._unwrap(job["id"], wrapped) if wrapped else b""
        for name in SEALED:
            if isinstance(job[name], bytes):
                job[name] = encryption.unseal(job["key"], job[name], name).decode()
        return job

    # 呼叫端看到的

    def get(self, job_id: str, owner: str) -> dict | None:
        return self._found(self._one("select * from jobs where id = ? and owner = ? and expires > ?",
                                      job_id, owner, self.clock()))

    def list(self, owner: str, limit: int, after: str | None = None, order: str = "desc",
             status: str | None = None) -> tuple[list[dict], bool]:
        """依 id（以時間開頭）取此擁有者的一頁工作，以及後面是否還有。`after`：前一頁的最後一個 id；它不必仍然存在。"""
        sql, values = "select * from jobs where owner = ? and expires > ?", [owner, self.clock()]
        if status:
            sql += " and status = ?"
            values.append(status)
        if after:
            sql += " and id < ?" if order == "desc" else " and id > ?"
            values.append(after)
        sql += " order by id desc limit ?" if order == "desc" else " order by id limit ?"
        rows = self._all(sql, *values, limit + 1)
        return [self._opened(row) for row in rows[:limit]], len(rows) > limit

    def page_counts(self, job_ids: Sequence[str]) -> dict[str, tuple[int, int, int]]:
        """每個有頁面的工作的 (completed, failed, 待複核行數)，整份清單只用一次查詢。"""
        if not job_ids:
            return {}
        marks = ",".join("?" * len(job_ids))
        rows = self._all("select job_id, sum(status = 'completed') as completed, sum(status = 'failed') as failed,"
                         f" sum(review) as review from pages where job_id in ({marks}) group by job_id", *job_ids)
        return {row["job_id"]: (row["completed"], row["failed"], row["review"]) for row in rows}

    def pages(self, job_id: str) -> list[dict]:
        with self.lock:
            rows = self._all(f"select {PAGE_COLUMNS} from pages where job_id = ? order by number", job_id)
            key = self._key_of(job_id)
        for row in rows:
            if isinstance(row["result"], bytes):
                row["result"] = encryption.unseal(key, row["result"], f"result:{row['number']}").decode()
        return rows

    def outputs(self, job_id: str) -> list[bytes]:
        """塗好的各頁，依頁碼；沒有輸出的工作是空清單。"""
        with self.lock:
            rows = self._all("select number, output from pages where job_id = ? and output is not null order by number",
                             job_id)
            key = self._key_of(job_id)
        return [encryption.unseal(key, row["output"], f"output:{row['number']}") for row in rows]

    def page_states(self, job_id: str) -> list[dict]:
        """不含結果的 pages()，供頻繁的進度詢問使用。"""
        return self._all("select number, status, review, error from pages where job_id = ? order by number", job_id)

    def active(self, owner: str | None = None) -> int:
        """尚未完成的工作，單一擁有者的或所有人的。"""
        sql = "select count(*) as n from jobs where status in ('queued', 'processing') and expires > ?"
        if owner is None:
            return self._total(sql, self.clock())["n"]
        return self._total(sql + " and owner = ?", self.clock(), owner)["n"]

    def record(self, job_id: str, owner: str) -> str | None:
        """關於此擁有者已消失文件的陳述。"""
        row = self._one("select statement from deletions where job_id = ? and owner = ?", job_id, owner)
        return row["statement"] if row else None

    def pending_deletion(self, job_id: str, owner: str) -> bool:
        """擁有者有此工作而尚無紀錄：它還活著，或檔案仍在。"""
        return self._one("select id from jobs where id = ? and owner = ?", job_id, owner) is not None

    def replay(self, owner: str, key: str, fingerprint: str) -> dict | None:
        """先前帶此 Idempotency-Key 的請求所建立的工作。"""
        job = self._one("select * from jobs where owner = ? and idempotency_key = ? and expires > ?",
                        owner, key, self.clock())
        if job and job["fingerprint"] != fingerprint:
            raise IdempotencyConflict
        return self._found(job)

    def create(self, owner: str, upload: Path, *, lane: str, model: str, task: str, dpi: int, filename: str,
               media_type: str, size: int, sha256: str, fingerprint: str,
               idempotency_key: str | None, key: bytes, page_selection: str | None = None,
               metadata: str | None = None, options: str | None = None) -> tuple[dict, bool]:
        """接手以 `key` 加密的上傳檔。回傳 (job, created)；重播時 created 為 False。"""
        with self.lock:
            if idempotency_key:
                existing = self.replay(owner, idempotency_key, fingerprint)
                if existing:
                    upload.unlink(missing_ok=True)
                    return existing, False
                # 過期工作在下次清掃前仍可能佔著這個 key
                for row in self._all("select id from jobs where owner = ? and idempotency_key = ?",
                                     owner, idempotency_key):
                    self._remove(row["id"], "expired")
            now = self.clock()
            # 毫秒放在最前面，讓依 id 排序的清單即為上傳順序
            job_id = f"doc_{int(now * 1000):012x}{secrets.token_hex(6)}"
            target = self.source(job_id)
            target.parent.mkdir(mode=0o700)
            upload.replace(target)
            sealed = {name: None if value is None else encryption.seal(key, value.encode(), name)
                      for name, value in zip(SEALED, (filename, metadata, options), strict=True)}
            wrapped = encryption.seal(self.key, key, f"key:{job_id}")
            with self.db:
                self.db.execute(
                    "insert into jobs (id, owner, status, lane, model, task, dpi, filename, media_type, bytes,"
                    " sha256, fingerprint, idempotency_key, created, updated, expires, page_selection, metadata, options,"
                    " wrapped_key) values (?, ?, 'queued', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (job_id, owner, lane, model, task, dpi, sealed["filename"], media_type, size, sha256, fingerprint,
                     idempotency_key, now, now, now + self.ttl, page_selection, sealed["metadata"], sealed["options"],
                     wrapped))
            created = self.get(job_id, owner)
            if created is None:
                raise RuntimeError("the job that was just inserted is gone")
            return created, True

    def delete(self, job_id: str, owner: str) -> bool:
        """呼叫端沒有此工作時為 False。檔案無法移除時丟 NotDeleted。"""
        with self.lock:
            # 不用 get()：檔案刪不掉的工作已經過期，在這裡找到它以便重試
            if not self._one("select id from jobs where id = ? and owner = ?", job_id, owner):
                return False
            if not self._remove(job_id, "requested"):
                raise NotDeleted
            return True

    def _remove(self, job_id: str, reason: str) -> bool:
        """先清掉文件金鑰與結果，再處理檔案，只有檔案消失後才刪列：expire() 找的就是它。紀錄取代該列。其原因為第一次嘗試時的原
        因。"""
        with self.lock:
            with self.db:
                self.db.execute("delete from pages where job_id = ?", (job_id,))
                self.db.execute("delete from events where job_id = ?", (job_id,))
                self.db.execute("update jobs set expires = 0, idempotency_key = null, wrapped_key = null,"
                                " results_deleted = coalesce(results_deleted, ?),"
                                " delete_reason = coalesce(delete_reason, ?) where id = ?",
                                (self.clock(), reason, job_id))
            with self.db:
                gone = self._discard(job_id)
                if gone:
                    job = self._one("select * from jobs where id = ?", job_id)
                    if job:
                        now = self.clock()
                        self.db.execute("insert into deletions (job_id, owner, deleted, statement) values (?, ?, ?, ?)",
                                        (job_id, job["owner"], now, statement(job, now)))
                        self.db.execute("delete from jobs where id = ?", (job_id,))
            # write-ahead log 在截斷前仍保有已刪除的列
            self.db.execute("pragma wal_checkpoint(truncate)")
        return gone

    def _discard(self, job_id: str) -> bool:
        """刪除上傳檔並記下它消失的時間；磁碟拒絕時回傳 False。由呼叫端 commit。"""
        try:
            shutil.rmtree(self.files / job_id)
        except FileNotFoundError:
            pass
        except OSError as error:
            log.error("the file of document %s could not be deleted: %s", job_id, error.strerror)
            return False
        self.db.execute("update jobs set file_deleted = coalesce(file_deleted, ?) where id = ?",
                        (self.clock(), job_id))
        return True

    def _discard_unneeded(self) -> None:
        """不屬於任何未完成工作的檔案：當機遺留的，以及工作結束時刪不掉的。"""
        with self.lock, self.db:
            needed = {row["id"] for row in self._all("select id from jobs where status in ('queued', 'processing')")}
            for folder in self.files.iterdir():
                if folder.is_dir() and folder.name not in needed:
                    self._discard(folder.name)

    def _discard_leftovers(self) -> None:
        """依名稱處理，而非整個 incoming/：此刻可能正有上傳抵達那裡。"""
        kept = []
        for path in self.leftovers:
            try:
                path.unlink(missing_ok=True)
            except OSError as error:
                log.error("half an upload, %s, could not be deleted: %s", path.name, error.strerror)
                kept.append(path)
        self.leftovers = kept

    # 排程器做的事

    def claim(self, lane: str) -> tuple[str, dict, int | None] | None:
        """一條佇列道的下一個工作單位：("split", job, None) 或 ("page", job, number)。

        進行中頁面最少的擁有者，其頁面先走，因此一份長文件不會拖住其他所有人。
        """
        with self.lock, self.db:
            now = self.clock()
            if lane == "fast":
                job = self._one("select * from jobs where status = 'queued' and expires > ? order by created, rowid limit 1",
                                now)
                if job:
                    self.db.execute("update jobs set status = 'processing', splits = splits + 1, updated = ?"
                                    " where id = ?", (now, job["id"]))
                    job.update(status=PROCESSING, splits=job["splits"] + 1)
                    return "split", self._opened(job), None
            row = self._one(
                "select p.number, j.* from pages p join jobs j on j.id = p.job_id"
                " where p.status = 'pending' and j.status = 'processing' and j.lane = ? and j.expires > ?"
                " order by (select count(*) from pages q join jobs k on k.id = q.job_id"
                "           where q.status = 'processing' and k.owner = j.owner), j.created, j.rowid, p.number limit 1",
                lane, now)
            if not row:
                return None
            number = row.pop("number")
            self.db.execute("update pages set status = 'processing', attempts = attempts + 1, updated = ?"
                            " where job_id = ? and number = ?", (now, row["id"], number))
            return "page", self._opened(row), number

    def set_pages(self, job_id: str, pages: int | Sequence[int]) -> None:
        """`pages`：頁數（從 1 起），或呼叫端選定的頁碼。"""
        numbers = range(1, pages + 1) if isinstance(pages, int) else pages
        with self.lock, self.db:
            if not self._one("select id from jobs where id = ?", job_id):
                return
            now = self.clock()
            self.db.executemany("insert or ignore into pages (job_id, number, status, updated) values (?, ?, 'pending', ?)",
                                [(job_id, number, now) for number in numbers])
            self.db.execute("update jobs set pages = ?, updated = ? where id = ?", (len(numbers), now, job_id))

    def page_done(self, job_id: str, number: int, result: dict) -> None:
        with self.lock, self.db:
            output = result.get("output")
            written = json.dumps({name: value for name, value in result.items() if name != "output"}, ensure_ascii=False)
            key = self._key_of(job_id)
            if output is not None:
                if not key:
                    raise RuntimeError("a painted page is stored only under a document key")
                self.db.execute("update pages set output = ? where job_id = ? and number = ?",
                                (encryption.seal(key, output, f"output:{number}"), job_id, number))
            self.db.execute(
                "update pages set status = 'completed', result = ?, review = ?, error = null, updated = ?"
                " where job_id = ? and number = ?",
                (encryption.seal(key, written.encode(), f"result:{number}") if key else written, int(result.get("review", 0)), self.clock(), job_id, number))
            self._settle(job_id)

    def page_failed(self, job_id: str, number: int, error: str, retry: bool) -> bool:
        """頁面退回佇列時為 True。"""
        with self.lock, self.db:
            page = self._one("select attempts from pages where job_id = ? and number = ?", job_id, number)
            if not page:
                return False
            again = retry and page["attempts"] < MAX_ATTEMPTS
            self.db.execute("update pages set status = ?, error = ?, updated = ? where job_id = ? and number = ?",
                            (PENDING if again else FAILED, None if again else error, self.clock(), job_id, number))
            if not again:
                self._settle(job_id)
            return again

    def give_up(self, job_id: str, error: str) -> None:
        """讓剩下的頁面失敗。已讀過的保留結果。"""
        with self.lock, self.db:
            left = self.db.execute("update pages set status = ?, error = ?, updated = ?"
                                   " where job_id = ? and status in (?, ?)",
                                   (FAILED, error, self.clock(), job_id, PENDING, PROCESSING))
            if left.rowcount:
                self._settle(job_id)

    def split_failed(self, job_id: str, error: str, retry: bool) -> None:
        """檔案無法開啟或無法計算頁數。"""
        with self.lock, self.db:
            job = self._one("select splits from jobs where id = ?", job_id)
            if not job:
                return
            if retry and job["splits"] < MAX_ATTEMPTS:
                self.db.execute("update jobs set status = 'queued', updated = ? where id = ?", (self.clock(), job_id))
            else:
                self._finish(job_id, FAILED, error)

    def release(self, job_id: str, number: int | None) -> None:
        """交回因關機而中斷的工作；中斷不算一次嘗試。"""
        with self.lock, self.db:
            if number is None:
                self.db.execute("update jobs set status = 'queued', splits = splits - 1"
                                " where id = ? and pages is null", (job_id,))
            else:
                self.db.execute("update pages set status = 'pending', attempts = attempts - 1"
                                " where job_id = ? and number = ? and status = 'processing'", (job_id, number))

    def _settle(self, job_id: str) -> None:
        counts = self._total(
            "select sum(status in ('pending', 'processing')) as open, sum(status = 'failed') as failed"
            " from pages where job_id = ?", job_id)
        if counts["open"] == 0:
            failed = counts["failed"]
            self._finish(job_id, FAILED if failed else COMPLETED, f"{failed} page(s) failed" if failed else None)
        else:
            self.db.execute("update jobs set updated = ? where id = ?", (self.clock(), job_id))

    def _finish(self, job_id: str, status: str, error: str | None) -> None:
        now = self.clock()
        self.db.execute("update jobs set status = ?, error = ?, updated = ?, expires = ? where id = ?",
                        (status, error, now, now + self.ttl, job_id))
        job = self._one("select owner from jobs where id = ?", job_id)
        if job and self.notifies(job["owner"]):  # 在完成它的同一筆交易中，因此當機兩者都不會遺失
            self.db.execute("insert into events (id, job_id, owner, type, created, next_attempt) values (?, ?, ?, ?, ?, ?)",
                            (f"evt_{secrets.token_hex(12)}", job_id, job["owner"], f"document.{status}", now, now))
        self._discard(job_id)

    # webhook 做的事

    def due_events(self, limit: int) -> list[dict]:
        return self._all("select * from events where next_attempt <= ? order by next_attempt limit ?", self.clock(), limit)

    def forget_event(self, event_id: str) -> None:
        with self.lock, self.db:
            self.db.execute("delete from events where id = ?", (event_id,))

    def retry_event(self, event_id: str, next_attempt: float) -> None:
        with self.lock, self.db:
            self.db.execute("update events set attempts = attempts + 1, next_attempt = ? where id = ?",
                            (next_attempt, event_id))

    def recover(self) -> None:
        """重新啟動後：原本進行中的重新回到等待，零散檔案移除。刪不掉的檔案不會阻止服務啟動。"""
        with self.lock, self.db:
            self.db.execute("update pages set status = 'pending' where status = 'processing'")
            self.db.execute("update jobs set status = 'queued' where status = 'processing' and pages is null")
        self._remove_unreadable()
        self._discard_unneeded()
        self.leftovers = list(self.incoming.iterdir())
        self._discard_leftovers()

    def _remove_unreadable(self) -> None:
        """主金鑰換過或遺失時，舊文件解不開：移除它們，而不是讓每次查詢都出錯。"""
        for row in self._all("select id, wrapped_key from jobs where wrapped_key is not null"):
            try:
                self._unwrap(row["id"], row["wrapped_key"])
            except InvalidTag:
                log.error("document %s was stored under another DOCUMENTS_KEY and is removed", row["id"])
                self._remove(row["id"], "expired")

    def expire(self) -> list[str]:
        expired = [row["id"] for row in self._all("select id from jobs where expires <= ?", self.clock())]
        for job_id in expired:
            self._remove(job_id, "expired")
        with self.lock, self.db:
            self.db.execute("delete from deletions where deleted < ?", (self.clock() - self.record_ttl,))
        self._discard_unneeded()
        self._discard_leftovers()
        return expired
