"""由一個行程持有 CoreML session，worker 行程把準備好的資料送給它。

Core ML 為行程建立的每個 session 保留 GPU 記憶體（數 GB），因此每個 worker 都建每種形狀的 session 在小 Mac 上放不下。
worker 保留解碼、前後處理與各自的 CPU session；本行程每個形狀建一次。已在等同一寬度的行請求合併執行；不會為了湊更多而等
待。

陣列經由共享記憶體傳遞，每個 worker 一個區段：一頁是 38 MB 的浮點數，經 socket 傳送要超過 100 ms。旁邊的訊息很小，經由只
有持有服務金鑰的行程能開啟的 Unix socket 傳送。此處出任何問題，worker 就用自己的 CPU session 讀該輸入。
"""
from __future__ import annotations

import collections
import multiprocessing
import os
import shutil
import tempfile
import threading
import time
from collections.abc import Callable, Sequence
from multiprocessing import shared_memory
from multiprocessing.connection import Client, Connection, Listener
from pathlib import Path
from typing import Any

import numpy as np
import onnxruntime

from config import Config, Coreml
from pipeline import fixed_shapes
from pipeline.fixed_shapes import FixedShapes, Shape, smallest

SOCKET = "OCR_INFERENCE_SOCKET"  # 由執行推論行程的服務設定；其 worker 繼承
READY_WAIT = 600  # 首次啟動編譯每個形狀，冷快取時需數分鐘
REPLY_WAIT = 120  # 一次執行不到一秒；這一個不會回來了
MERGE_LINES = 64  # 等待中請求合併讀取的行數
FLASH_MPS_CACHE_LIMIT = 2 * 1024 * 1024 * 1024  # Flash MPS 高水位（2 GB），避免每批強制同步排空 GPU 管線


def key() -> bytes:
    """socket 的金鑰。服務衍生的行程繼承它，其他人不知道。"""
    return bytes(multiprocessing.current_process().authkey)


# 推論行程


class _Request:
    """worker 的一次呼叫：`op` 為 run（已建形狀的張量）或 read（行，附禁用類別）。伺服器本身會在已消失 worker 的最後一次呼
    叫之後加上 `close`。"""

    def __init__(self, op: str, kind: str, array: np.ndarray, extra: tuple[Any, ...], peer: "_Peer") -> None:
        self.op, self.kind, self.array, self.extra, self.peer = op, kind, array, extra, peer


class _Peer:
    """已連線的 worker，以及其陣列所在的區段。"""

    def __init__(self, connection: Connection) -> None:
        self.connection = connection
        self.segment: shared_memory.SharedMemory | None = None
        self.lane: _Lane | None = None  # 其上一個請求送到哪裡

    def view(self, name: str, shape: Shape) -> np.ndarray:
        if self.segment is None or self.segment.name != name:
            self.close()
            # worker 得知我們拿到後即 unlink 名稱，在此之前持續追蹤
            self.segment = shared_memory.SharedMemory(name, track=False)
        return np.ndarray(shape, np.float32, buffer=self.segment.buf)

    def reply(self, arrays: Sequence[np.ndarray]) -> None:
        """把答案放回輸入所在處，輸入此時已讀完。"""
        assert self.segment is not None
        places, offset = [], 0
        for array in arrays:
            np.ndarray(array.shape, array.dtype, buffer=self.segment.buf, offset=offset)[...] = array
            places.append((array.shape, array.dtype.str, offset))
            offset += array.nbytes
        self.send(("ok", places))

    def send(self, message: object) -> None:
        try:
            self.connection.send(message)
        except OSError:  # worker 已消失
            pass

    def close(self) -> None:
        """取消區段映射。其上的陣列不會阻止此操作，事後讀取會終止行程：僅在此 worker 沒有請求等待或執行中時呼叫。"""
        if self.segment is not None:
            self.segment.close()
            self.segment = None


class _Lane:
    """一個執行緒回答的請求，依到達順序。"""

    def __init__(self) -> None:
        self.requests: collections.deque[_Request] = collections.deque()
        self.arrived = threading.Condition()
        self.busy_since: float | None = None


class FlashGpu:
    """在 Apple GPU 上以 PyTorch MPS 用 BF16 執行 SikaDeer-Flash-OCR（視覺 encoder + CTC head）。"""

    def __init__(self, folder: Path, full_folder: Path | None, vocab_size: int) -> None:
        import torch
        from recognizers.sikadeer_flash_reader import load_torch

        self.dtype = torch.bfloat16
        model = load_torch(folder, vocab_size, fallback=full_folder)
        self.model = model.to("mps", dtype=self.dtype)

    def read(self, tensor: np.ndarray, sizes: np.ndarray, vertical: np.ndarray,
             banned: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        return self.read_together([(tensor, sizes, vertical, banned)])[0]

    def read_together(self, groups: Sequence[tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]],
                      ) -> list[tuple[np.ndarray, np.ndarray, np.ndarray]]:
        """以單次 MPS forward pass 執行一或多個 Flash 批次，各請求套用自己的禁用遮罩。"""
        import torch

        if len(groups) == 1:
            tensor, sizes, vertical, banned = groups[0]
            tensors_np, sizes_np, vert_np = tensor, np.asarray(sizes, np.int64), np.asarray(vertical, np.bool_)
        else:
            max_h = max(g[0].shape[2] for g in groups)
            max_w = max(g[0].shape[3] for g in groups)
            total = sum(g[0].shape[0] for g in groups)
            tensors_np = np.ones((total, 3, max_h, max_w), np.float32)  # 白色補白，與 to_tensor() 一致
            offset = 0
            for tensor, _, _, _ in groups:
                b, _, h, w = tensor.shape
                tensors_np[offset:offset + b, :, :h, :w] = tensor
                offset += b
            sizes_np = np.concatenate([np.asarray(g[1], np.int64) for g in groups], axis=0)
            vert_np = np.concatenate([np.asarray(g[2], np.bool_) for g in groups], axis=0)
        try:
            with torch.inference_mode():
                x = torch.from_numpy(tensors_np).to("mps", dtype=self.dtype)
                sz = torch.from_numpy(sizes_np).to("mps")
                vert = torch.from_numpy(vert_np).to("mps")
                log_probs_t, lengths_t = self.model(x, sz, vert)
                log_probs_all = log_probs_t.float().cpu().numpy()
                lengths_all = lengths_t.cpu().numpy()
        finally:
            allocated = getattr(torch.mps, "driver_allocated_memory", None)
            if allocated is None or allocated() >= FLASH_MPS_CACHE_LIMIT:
                torch.mps.empty_cache()
        out: list[tuple[np.ndarray, np.ndarray, np.ndarray]] = []
        offset = 0
        for tensor, _, _, banned in groups:
            b = tensor.shape[0]
            log_probs = log_probs_all[:, offset:offset + b, :]
            lengths = lengths_all[offset:offset + b]
            offset += b
            if len(banned):
                log_probs = log_probs.copy()
                log_probs[:, :, banned] = -np.inf
            best = log_probs.argmax(2).T
            score = np.exp(np.take_along_axis(log_probs, best.T[:, :, None], axis=2)[..., 0].T)
            out.append((best.astype(np.int32), score.astype(np.float32), lengths.astype(np.int32)))
        return out


def build_flash_from(folder: Path, full_folder: Path | None, vocab_size: int) -> FlashGpu | None:
    """可用且權重存在時把 SikaDeer-Flash 以 BF16 載入 MPS；否則為 None。"""
    try:
        import torch

        if not torch.backends.mps.is_available():
            return None
        has_own = (folder / "model.safetensors").is_file()
        has_full = full_folder is not None and (full_folder / "model.safetensors").is_file()
        if not has_own and not has_full:
            return None
        return FlashGpu(folder, full_folder, vocab_size)
    except Exception as error:  # worker 保留其 CPU ONNX session
        print(f"inference: flash on GPU disabled: {error}", flush=True)
        return None


def build_flash(config: Config) -> FlashGpu | None:
    """依設定在 MPS 上以 BF16 建立 SikaDeer-Flash；無法使用時為 None。"""
    import json

    charset = config.models.sikadeer / "charset.json"
    if not charset.is_file():
        return None
    try:
        vocab_size = 1 + len(json.loads(charset.read_text(encoding="utf-8")))
    except (OSError, ValueError) as error:
        print(f"inference: cannot read flash charset: {error}", flush=True)
        return None
    return build_flash_from(config.models.sikadeer, config.models.sikadeer_full, vocab_size)


class _Server:
    """每個 session 一個執行緒，使不同形狀的執行能重疊：若全部共用一個執行緒，相同頁面約慢 15 %（M5 Max 實測）。"""

    def __init__(self, gpu: dict[str, FixedShapes], flash: Any = None) -> None:
        self.gpu = gpu
        self.flash = flash
        self.lanes: dict[object, _Lane] = {None: _Lane()}  # None：沒有 session 的項目
        self.ready = threading.Event()
        self.reads = self.merged = 0

    def accept(self, listener: Listener) -> None:
        while True:
            try:
                connection = listener.accept()
            except (OSError, EOFError, multiprocessing.AuthenticationError):
                time.sleep(0.1)  # 連線途中死掉的 worker，或持續發生且不得佔用核心的錯誤
                continue
            threading.Thread(target=self.receive, args=(_Peer(connection),), daemon=True).start()

    def receive(self, peer: _Peer) -> None:
        """每個 worker 一個執行緒。worker 會等答案，因此同時只有一個請求在此。"""
        self.ready.wait()
        try:
            shapes: dict[str, list[Shape]] = {kind: sorted(gpu.sessions) for kind, gpu in self.gpu.items()}
            if self.flash is not None:
                shapes["flash"] = [()]
            peer.connection.send(("ready", shapes))
            while True:
                op, kind, name, shape, *extra = peer.connection.recv()
                self.put(_Request(op, kind, peer.view(name, shape), tuple(extra), peer))
        except (EOFError, OSError):
            pass
        finally:  # 被終止的 worker 可能有請求在等：讀它的執行緒會關閉區段
            self.put(_Request("close", "", np.empty(0, np.float32), (), peer))

    def lane(self, request: _Request) -> _Lane:
        """worker 同時只有一個請求在此，因此關閉其區段者只需排在最後一個之後。"""
        if request.op == "close":
            return request.peer.lane or self.lanes[None]
        if request.op == "flash":
            return self.lanes.get("flash", self.lanes[None])
        return self.lanes.get((request.kind, self.bucket(request)), self.lanes[None])

    def put(self, request: _Request) -> None:
        lane = request.peer.lane = self.lane(request)
        with lane.arrived:
            lane.requests.append(request)
            lane.arrived.notify()

    def bucket(self, request: _Request) -> Shape | None:
        gpu = self.gpu.get(request.kind)
        return gpu.fit((1, *request.array.shape[1:])) if gpu else None

    def take(self, lane: _Lane) -> list[_Request]:
        """下一個請求；對行／Flash 則包含可合併的等待中請求。"""
        with lane.arrived:
            while not lane.requests:
                lane.arrived.wait()
            group = [lane.requests.popleft()]
            if group[0].op == "read":
                bucket, lines = self.bucket(group[0]), len(group[0].array)
                for request in list(lane.requests):
                    if (request.op == "read" and lines + len(request.array) <= MERGE_LINES
                            and self.bucket(request) == bucket):
                        lane.requests.remove(request)
                        group.append(request)
                        lines += len(request.array)
            elif group[0].op == "flash":
                lines = len(group[0].array)
                max_h, max_w = group[0].array.shape[2], group[0].array.shape[3]
                if max_h * max_w <= 512 * 512:
                    for request in list(lane.requests):
                        if request.op != "flash":
                            continue
                        rh, rw = request.array.shape[2], request.array.shape[3]
                        if rh * rw > 512 * 512 or lines + len(request.array) > MERGE_LINES:
                            continue
                        nh, nw = max(max_h, rh), max(max_w, rw)
                        if (lines + len(request.array)) * nh * nw > 16 * 64 * 1280:
                            continue
                        lane.requests.remove(request)
                        group.append(request)
                        lines += len(request.array)
                        max_h, max_w = nh, nw
            return group

    def answer(self, group: list[_Request]) -> None:
        """回答 `group` 的請求，回答一個即移出一個：收到第二個答案（結果之後又收到錯誤）的 worker，會把後者當成下一次呼叫的
        答案。"""
        if group[0].op == "close":
            peer = group.pop().peer
            peer.close()
            peer.connection.close()  # 仍在那裡者（因其請求無法接收）停止等待
            return
        if group[0].op == "flash":
            if self.flash is None:
                raise RuntimeError("flash is not built")
            if len(group) == 1:
                sizes, vertical, banned = group[0].extra
                best, score, lengths = self.flash.read(group[0].array, sizes, vertical, banned)
                group[0].peer.reply([best.astype(np.int32), score.astype(np.float32), lengths.astype(np.int32)])
                group.pop()
                return
            if hasattr(self.flash, "read_together"):
                results = self.flash.read_together([(r.array, r.extra[0], r.extra[1], r.extra[2]) for r in group])
            else:
                results = [self.flash.read(r.array, r.extra[0], r.extra[1], r.extra[2]) for r in group]
            for best, score, lengths in results:
                group[0].peer.reply([best.astype(np.int32), score.astype(np.float32), lengths.astype(np.int32)])
                group.pop(0)
            return
        gpu = self.gpu[group[0].kind]
        if group[0].op == "run":
            group[0].peer.reply([gpu.run(group[0].array)])
            group.pop()
            return
        results = gpu.read_together([(request.array, request.extra[0]) for request in group])
        before = self.reads
        self.reads += len(group)
        self.merged += len(group) - 1
        for best, score in results:
            group[0].peer.reply([best.astype(np.int32), score.astype(np.float32)])
            group.pop(0)
        if before // 500 != self.reads // 500:
            print(f"inference: {self.reads} requests for lines, {self.merged} of them read with another", flush=True)

    def start(self) -> None:
        """從現在起回答抵達的內容。"""
        self.lanes.update({(kind, shape): _Lane() for kind, gpu in self.gpu.items() for shape in gpu.sessions})
        if self.flash is not None:
            self.lanes["flash"] = _Lane()
        for lane in self.lanes.values():
            threading.Thread(target=self.work, args=(lane,), daemon=True).start()
        self.ready.set()

    def work(self, lane: _Lane) -> None:
        while True:
            group = self.take(lane)
            kind = group[0].kind
            lane.busy_since = time.monotonic()
            try:
                self.answer(group)
            except Exception as error:  # worker 在 CPU 上讀取
                print(f"inference: {kind} failed: {error}", flush=True)
                for request in group:
                    request.peer.send(("error", str(error)))
            lane.busy_since = None

    def watch(self, limit: float) -> None:
        """永不返回的 Core ML 呼叫會卡住所有 worker：結束行程，由服務啟動新的。"""
        while True:
            time.sleep(5)
            for lane in list(self.lanes.values()):
                started = lane.busy_since
                if started is not None and time.monotonic() - started > limit:
                    print(f"inference: a run has taken over {limit:.0f} s, giving up", flush=True)
                    os._exit(1)


def build(config: Config) -> dict[str, FixedShapes]:
    """偵測器與讀取器 A 的 GPU session，每個形狀一個。"""
    from pipeline.detector import cpu_session  # 偵測器匯入本模組

    options, ppocr = config.coreml, config.models.ppocr
    wanted: dict[str, tuple[int, list[Shape]]] = {
        "det": (config.cpu.det_threads, [(1, 3, h, w) for h, w in options.det_shapes]),
        "rec": (config.cpu.reader_a_threads,
                [(options.rec_batch, 3, config.recognizer.a_height, w) for w in options.rec_widths]),
    }
    built = {}
    for kind, (threads, shapes) in wanted.items():
        model = ppocr / kind / "inference.onnx"
        gpu = fixed_shapes.on_gpu(model, cpu_session(model, threads), shapes, options)
        if gpu:
            built[kind] = gpu
    return built


def serve(address: str, config: Config) -> None:
    """推論行程。"""
    parent = multiprocessing.parent_process()
    if parent is not None:  # 不得在服務被終止後還存活
        threading.Thread(target=lambda: (parent.join(), os._exit(1)), daemon=True).start()
    Path(address).unlink(missing_ok=True)  # 由本行程所取代的行程遺留
    server = _Server({})
    with Listener(address, family="AF_UNIX", backlog=64, authkey=key()) as listener:
        # 編譯形狀期間 worker 可能連線；完成後回應
        threading.Thread(target=server.accept, args=(listener,), daemon=True).start()
        server.gpu = build(config)
        server.flash = build_flash(config)
        server.start()
        server.watch(REPLY_WAIT)


class InferenceProcess:
    """啟動推論行程，其死亡時重新啟動，並隨服務停止。"""

    def __init__(self, config: Config) -> None:
        self.config = config
        self.folder = tempfile.mkdtemp(prefix="ocr-")  # 只有此使用者能進入
        self.address = os.path.join(self.folder, "inference")
        os.environ[SOCKET] = self.address
        self.closing = threading.Event()
        self.process = self._start()
        threading.Thread(target=self._keep, daemon=True).start()

    def _start(self) -> Any:
        process = multiprocessing.get_context("spawn").Process(target=serve, args=(self.address, self.config),
                                                                daemon=True)
        process.start()
        return process

    def _keep(self) -> None:
        delay = 1.0
        while not self.closing.is_set():
            started = time.monotonic()
            self.process.join()
            if self.closing.is_set():
                return
            # 一啟動就死掉的行程不會毫無間隔地一再重啟
            delay = 1.0 if time.monotonic() - started > 300 else min(60.0, delay * 2)
            print(f"inference process exited ({self.process.exitcode}), starting another in {delay:.0f} s", flush=True)
            if self.closing.wait(delay):
                return
            self.process = self._start()

    def alive(self) -> bool:
        return self.process.is_alive()

    def close(self) -> None:
        self.closing.set()
        self.process.kill()
        self.process.join(10)
        os.environ.pop(SOCKET, None)
        shutil.rmtree(self.folder, ignore_errors=True)


# worker


class Link:
    """一個 worker 行程到推論行程的連線及其共享記憶體。"""

    def __init__(self, address: str) -> None:
        self.address = address
        self.lock = threading.RLock()  # 偵測器與讀取器 A 在不同執行緒中執行
        self.connection: Connection | None = None
        self.shapes: dict[str, list[Shape]] | None = None
        self.segment: shared_memory.SharedMemory | None = None
        self.named = False  # 區段還有名稱嗎？

    def built(self, wait: float = 0) -> dict[str, list[Shape]] | None:
        """推論行程已建立的形狀，不在時為 None。最多等 `wait` 秒。"""
        if self.shapes is not None:
            return self.shapes
        deadline = time.monotonic() + wait
        with self.lock:
            try:
                while self.connection is None:
                    try:
                        self.connection = Client(self.address, family="AF_UNIX", authkey=key())
                    except (FileNotFoundError, ConnectionRefusedError):  # 尚未開始監聽
                        if time.monotonic() >= deadline:
                            return None
                        time.sleep(0.1)
                if self.shapes is None:
                    if not self.connection.poll(max(0.0, deadline - time.monotonic())):
                        return None
                    _, self.shapes = self.connection.recv()
            except (EOFError, OSError, multiprocessing.AuthenticationError) as error:
                self._drop(error)
            return self.shapes

    def call(self, op: str, kind: str, array: np.ndarray, *extra: object) -> list[np.ndarray] | None:
        """送出 float32 `array`；回傳答案的陣列，沒有時為 None。"""
        with self.lock:
            if self.built() is None:
                return None
            assert self.connection is not None
            try:
                segment = self._segment(array.nbytes)
                np.ndarray(array.shape, np.float32, buffer=segment.buf)[...] = array
                self.connection.send((op, kind, segment.name, array.shape, *extra))
                if not self.connection.poll(REPLY_WAIT):
                    raise TimeoutError(f"no answer in {REPLY_WAIT} s")
                status, value = self.connection.recv()
                self._unname()  # 雙方都持有它了：任一方被終止都不留下任何東西
                if status != "ok":
                    print(f"inference: {kind} {array.shape} goes to the CPU: {value}", flush=True)
                    return None
                return [np.ndarray(shape, dtype, buffer=segment.buf, offset=offset).copy()
                        for shape, dtype, offset in value]
            except (EOFError, OSError, TimeoutError) as error:
                self._drop(error)
                return None

    def _segment(self, size: int) -> shared_memory.SharedMemory:
        if self.segment is None or self.segment.size < size:
            self._release()
            self.segment = shared_memory.SharedMemory(create=True, size=size)
            self.named = True
        return self.segment

    def _unname(self) -> None:
        if self.named and self.segment is not None:
            self.segment.unlink()
            self.named = False

    def _release(self) -> None:
        if self.segment is not None:
            self._unname()
            self.segment.close()
            self.segment = None

    def _drop(self, error: BaseException) -> None:
        print(f"inference: lost ({type(error).__name__}: {error}), the CPU reads until it is back", flush=True)
        if self.connection is not None:
            self.connection.close()
        self.connection = self.shapes = None
        self._release()  # 新行程無法開啟沒有名稱的區段


class Remote:
    """worker 持有以代替自己的 `FixedShapes`，有相同的 `fit`、`run` 與 `read`。"""

    def __init__(self, link: Link, kind: str,
                 cpu: onnxruntime.InferenceSession | Callable[[], onnxruntime.InferenceSession],
                 declared: Sequence[object] | None = None) -> None:
        self.link, self.kind = link, kind
        if callable(cpu):
            if declared is None:
                raise ValueError("declared input shape is required for lazy CPU fallback")
            self._cpu_factory: Callable[[], onnxruntime.InferenceSession] | None = cpu
            self._cpu_session: onnxruntime.InferenceSession | None = None
            self.name: str | None = None
            self.declared = tuple(declared)
        else:
            self._cpu_factory = None
            self._cpu_session = cpu
            self.name = cpu.get_inputs()[0].name
            self.declared = tuple(cpu.get_inputs()[0].shape)

    @property
    def cpu(self) -> onnxruntime.InferenceSession:
        if self._cpu_session is None:
            assert self._cpu_factory is not None
            self._cpu_session = self._cpu_factory()
            self.name = self._cpu_session.get_inputs()[0].name
        return self._cpu_session

    def fit(self, shape: Sequence[int], waste: float | None = None) -> Shape | None:
        shapes = self.link.built()
        return smallest(shapes.get(self.kind, []), self.declared, shape, waste) if shapes else None

    def run(self, tensor: np.ndarray) -> np.ndarray:
        answer = self.link.call("run", self.kind, tensor)
        if answer is None:
            session = self.cpu
            name = self.name or session.get_inputs()[0].name
            return np.asarray(session.run(None, {name: tensor})[0])
        return answer[0]

    def read(self, lines: np.ndarray, banned: Sequence[int]) -> tuple[np.ndarray, np.ndarray] | None:
        if not self.fit((1, *lines.shape[1:])):
            return None
        answer = self.link.call("read", self.kind, lines, np.asarray(banned, np.int32))
        return None if answer is None else (answer[0], answer[1])


class RemoteFlash:
    """worker 端指向推論行程所持 SikaDeer-Flash MPS 模型的 handle。"""

    def __init__(self, link: Link) -> None:
        self.link = link

    def read(self, tensor: np.ndarray, sizes: np.ndarray, vertical: np.ndarray,
             banned: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray] | None:
        shapes = self.link.built()
        if not shapes or "flash" not in shapes:
            return None
        answer = self.link.call("flash", "flash", tensor, sizes, vertical, np.asarray(banned, np.int32))
        return None if answer is None else (answer[0], answer[1], answer[2])


# 核心路徑按通道拆開連線：CoreML（det/rec）與 Flash（MPS）各自獨立 Link 與共享記憶體，使雙讀能真正並行
_links: dict[tuple[str, str], Link] = {}


def flash_on_gpu(folder: Path, full_folder: Path | None, vocab_size: int,
                 options: Coreml | None) -> FlashGpu | RemoteFlash | None:
    """在 Apple GPU 上執行 SikaDeer-Flash 的對象：服務中為其推論行程（`RemoteFlash`）；獨立指令稿中為本機 `FlashGpu`。停用
    或無法使用時為 None。"""
    if options is None or not options.enabled:
        return None
    address = os.environ.get(SOCKET)
    if not address:
        return build_flash_from(folder, full_folder, vocab_size)
    link = _links.setdefault((address, "flash"), Link(address))
    link.built(READY_WAIT)
    return RemoteFlash(link)


def on_gpu(model: Path, cpu: onnxruntime.InferenceSession | Callable[[], onnxruntime.InferenceSession],
           shapes: Sequence[Shape], options: Coreml,
           declared: Sequence[object] | None = None) -> FixedShapes | Remote | None:
    """在 GPU 上做此模型工作的對象：服務中為其推論行程（`Remote`）；沒有推論行程的指令稿或工具則用自己的 session。全部由
    CPU 處理時為 None，見 `fixed_shapes.on_gpu`。"""
    address = os.environ.get(SOCKET)
    if not address:
        return fixed_shapes.on_gpu(model, cpu() if callable(cpu) else cpu, shapes, options)
    if not options.enabled or not shapes:
        return None
    link = _links.setdefault((address, "coreml"), Link(address))
    link.built(READY_WAIT)  # GPU 就緒時，該池才回報自己就緒
    return Remote(link, model.parent.name, cpu, declared=declared)  # 模型在 det/ 與 rec/
