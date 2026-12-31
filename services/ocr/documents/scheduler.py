"""把等待中文件的頁面分批少量送給讀取器。僅用標準函式庫。

每條佇列道（fast、dual、full）有自己的 runner，因此慢的文件不會拖住快的。由讀取器決定頁面怎麼讀，並等待服務佇列出現空位。
"""
from __future__ import annotations

import asyncio
import collections
import contextlib
import logging
from typing import Protocol

from aigw.queueing import JobFailed, Rejected, WorkerFailed
from documents.render import select_pages

from documents.store import Store

log = logging.getLogger("uvicorn.error")

# 拖垮 worker 行程的頁面（當機、逾時、記憶體過多）會再試一次。連續這麼多頁如此之後，文件其餘部分便放棄：每一頁都可能佔
# 住一個行程直到逾時。
MAX_LOST = 2


class Reader(Protocol):
    async def count_pages(self, job: dict) -> int: ...

    async def read_page(self, job: dict, number: int) -> dict: ...


class Scheduler:
    def __init__(self, store: Store, reader: Reader, runners: dict[str, int], max_pages: int,
                 sweep: float = 60.0, backoff: float = 2.0):
        self.store, self.reader, self.runners = store, reader, runners
        self.max_pages, self.sweep, self.backoff = max_pages, sweep, backoff
        self.work: dict[str, asyncio.Event] = {}
        self.watchers: dict[str, asyncio.Event] = {}
        self.running: dict[str, set[asyncio.Task]] = {}
        self.crashed: dict[str, set[int]] = {}  # 依工作記錄，曾讓 worker 行程倒下一次的頁面
        self.lost: collections.Counter[str] = collections.Counter()  # 依工作記錄，自上次成功讀到一頁後以此方式損失的頁數
        self.tasks: list[asyncio.Task] = []
        self.stopping = False

    async def start(self) -> None:
        self.stopping = False
        await asyncio.to_thread(self.store.recover)
        self.work = {lane: asyncio.Event() for lane in self.runners}
        self.tasks = [asyncio.create_task(self._serve(lane)) for lane, count in self.runners.items() for _ in range(count)]
        self.tasks.append(asyncio.create_task(self._sweep()))

    async def stop(self) -> None:
        self.stopping = True
        running = [task for tasks in self.running.values() for task in tasks]
        for task in [*self.tasks, *running]:
            task.cancel()
        await asyncio.gather(*self.tasks, *running, return_exceptions=True)

    def wake(self) -> None:
        for event in self.work.values():
            event.set()

    def changed(self, job_id: str) -> asyncio.Event:
        """在工作下次變動時設定。讀取狀態前先取得它，才不會漏掉。"""
        return self.watchers.setdefault(job_id, asyncio.Event())

    def notify(self, job_id: str) -> None:
        event = self.watchers.pop(job_id, None)
        if event:
            event.set()

    def cancel(self, job_id: str) -> None:
        """丟棄已刪除工作的排隊中工作。已在 worker 行程中的頁面會在那裡跑完，其結果丟棄。"""
        for task in self.running.get(job_id, ()):
            task.cancel()
        self.crashed.pop(job_id, None)
        self.lost.pop(job_id, None)
        self.notify(job_id)

    async def _serve(self, lane: str) -> None:
        while True:
            self.work[lane].clear()
            item = self.store.claim(lane)
            if item is None:
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(self.work[lane].wait(), 5)
                continue
            job_id = item[1]["id"]
            self.notify(job_id)
            task = asyncio.create_task(self._run(*item))
            self.running.setdefault(job_id, set()).add(task)
            try:
                # 等待但不與該任務同生死：取消工作不得讓 runner 停下
                await asyncio.wait([task])
            finally:
                if task.done():
                    self.running[job_id].discard(task)
                    if not self.running[job_id]:
                        del self.running[job_id]

    async def _run(self, kind: str, job: dict, number: int | None) -> None:
        job_id = job["id"]
        page = number if number is not None else 0  # 切分沒有自己的頁面
        try:
            if kind == "split":
                count = await self.reader.count_pages(job)
                numbers = select_pages(job.get("page_selection"), count)
                if not 0 < len(numbers) <= self.max_pages:
                    raise Rejected(413, f"{len(numbers)} pages; a document may have 1 to {self.max_pages}")
                self.store.set_pages(job_id, numbers)
            else:
                self.store.page_done(job_id, page, await self.reader.read_page(job, page))
                self.lost.pop(job_id, None)
        except asyncio.CancelledError:
            if self.stopping:
                self.store.release(job_id, number)
            raise
        except Rejected as error:  # 問題出在檔案本身：重試沒有幫助
            if kind == "split":
                self.store.split_failed(job_id, error.message, retry=False)
            else:
                self.store.page_failed(job_id, page, error.message, retry=False)
        except Exception as error:
            # 非預期錯誤的訊息可能引用文件內容，因此只記錄其型別
            name = error.kind if isinstance(error, JobFailed) else type(error).__name__
            log.warning("document %s page %s: %s", job_id, number, name)
            crash = isinstance(error, WorkerFailed)
            again = not (crash and page in self.crashed.get(job_id, ()))
            if crash:
                self.crashed.setdefault(job_id, set()).add(page)
            await asyncio.sleep(self.backoff)
            if kind == "split":
                self.store.split_failed(job_id, "the file could not be processed", retry=again)
            elif not self.store.page_failed(job_id, page, "the page could not be processed", retry=again) and crash:
                self._page_lost(job_id)
        finally:
            self.notify(job_id)
            self.wake()

    def _page_lost(self, job_id: str) -> None:
        self.lost[job_id] += 1
        if self.lost[job_id] < MAX_LOST:
            return
        log.warning("document %s: %s pages in a row took their worker process down, the rest is not read",
                    job_id, self.lost[job_id])
        self.store.give_up(job_id, "not read, because other pages of this file made the worker process fail")
        for task in self.running.get(job_id, ()):
            if task is not asyncio.current_task():
                task.cancel()

    async def _sweep(self) -> None:
        while True:
            try:
                for job_id in await asyncio.to_thread(self.store.expire):
                    self.cancel(job_id)
            except Exception:
                log.exception("expiring documents failed")
            await asyncio.sleep(self.sweep)
