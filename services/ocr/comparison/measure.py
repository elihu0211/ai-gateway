"""比較程式從 Mac 讀取的資料：測試行程的記憶體、記憶體壓力，以及還有誰在忙。

記憶體：每半秒加總服務中每個行程的 phys_footprint，每 5 秒對所有行程執行一次 `footprint` 工具（共享記憶體只計一次）。每
半秒的執行緒是守衛：當 Mac 記憶體不足，或它無法判斷時，就終止測試服務的行程群組，其他一概不動。
"""
from __future__ import annotations

import ctypes
import json
import os
import subprocess
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

# 直接詢問本機服務，不受 shell 所設任何 proxy 影響
CURVE_EVERY = 10  # 記憶體曲線兩點間隔秒數
LOCAL = urllib.request.build_opener(urllib.request.ProxyHandler({}))


class Usage(ctypes.Structure):
    """<sys/resource.h> 的 rusage_info_v4。"""

    _fields_ = [("uuid", ctypes.c_uint8 * 16)] + [(n, ctypes.c_uint64) for n in (
        "user_time system_time pkg_wkups interrupt_wkups pageins wired_size resident_size phys_footprint proc_start "
        "proc_exit child_user child_system child_pkg child_intr child_pageins child_elapsed diskio_r diskio_w "
        "cpu_default cpu_maint cpu_bg cpu_util cpu_legacy cpu_ui cpu_uint billed serviced logical_writes "
        "lifetime_max_phys_footprint instructions cycles billed_energy serviced_energy interval_max runnable").split()]


_libc = ctypes.CDLL(None)


def footprint_of(pid: int) -> int | None:
    """phys_footprint（位元組）；行程已消失時回傳 None。"""
    usage = Usage()
    if _libc.proc_pid_rusage(pid, 4, ctypes.byref(usage)) != 0:
        return None
    return int(usage.phys_footprint)


def _sysctl(name: str) -> str:
    return subprocess.run(["sysctl", "-n", name], capture_output=True, text=True).stdout.strip()


def sysctl_int(name: str, default: int = 0) -> int:
    text = _sysctl(name)
    return int(text) if text.isdigit() else default


def pressure() -> int:
    """1 正常、2 警告、4 危急。"""
    return sysctl_int("kern.memorystatus_vm_pressure_level", 1)


def free_percent() -> int:
    """`memory_pressure -Q` 所稱的系統整體可用記憶體百分比。"""
    return sysctl_int("kern.memorystatus_level", 100)


def host() -> dict[str, Any]:
    return {"chip": _sysctl("machdep.cpu.brand_string"), "model": _sysctl("hw.model"),
            "cores": sysctl_int("hw.ncpu"), "performance_cores": sysctl_int("hw.perflevel0.physicalcpu"),
            "ram_gb": round(sysctl_int("hw.memsize") / 1024 ** 3), "macos": _sysctl("kern.osproductversion")}


def parse_processes(text: str) -> list[tuple[int, int, float, str]]:
    """`ps -Ao pid=,ppid=,pcpu=,comm=` 的輸出行 -> (pid, parent, 單一核心百分比, 程式)。"""
    rows = []
    for line in text.splitlines():
        parts = line.split(None, 3)
        if len(parts) >= 3:
            rows.append((int(parts[0]), int(parts[1]), float(parts[2]), parts[3] if len(parts) > 3 else ""))
    return rows


def processes() -> list[tuple[int, int, float, str]]:
    # 用 comm 而非 command：絕不讀取他人行程的參數
    out = subprocess.run(["ps", "-Ao", "pid=,ppid=,pcpu=,comm="], capture_output=True, text=True,
                         errors="replace").stdout
    return parse_processes(out)


def tree(root: int, rows: Iterable[tuple[int, int, float, str]]) -> dict[int, str]:
    """`root` 及其底下所有行程，各附程式名稱。"""
    children: dict[int, list[int]] = {}
    programs: dict[int, str] = {}
    for pid, parent, _, path in rows:
        children.setdefault(parent, []).append(pid)
        programs[pid] = path
    found, todo = [], [root]
    while todo:
        pid = todo.pop()
        found.append(pid)
        todo += children.get(pid, [])
    return {pid: programs.get(pid, "") for pid in found}


def program(path: str) -> str:
    """只取名稱，不含所在資料夾：它會寫進結果檔。"""
    return path.strip().rsplit("/", 1)[-1][:40] or "?"


def roles(root: int, fast: int, inference: bool) -> dict[int, str]:
    """服務就緒後的 pid -> front、inference、fast 或 dual：依啟動順序排列。"""
    pids = sorted(tree(root, processes()))
    out = subprocess.run(["ps", "-o", "pid=,command=", "-p", ",".join(map(str, pids))], capture_output=True,
                         text=True, errors="replace").stdout
    commands = {int(line.split(None, 1)[0]): line for line in out.splitlines() if line.strip()}
    return assign(root, commands, fast, inference)


def assign(root: int, commands: dict[int, str], fast: int, inference: bool) -> dict[int, str]:
    spawned = sorted(pid for pid, command in commands.items() if pid != root and "spawn_main" in command)
    names = (["inference"] if inference else []) + ["fast"] * fast
    found = {root: "front"}
    found.update({pid: names[i] if i < len(names) else "dual" for i, pid in enumerate(spawned)})
    return found


def others_cpu(rows: list[tuple[int, int, float, str]], own_root: int) -> tuple[float, list[str]]:
    """測試以外的行程所用的單一核心百分比，以及其中最忙的三個。"""
    own = tree(own_root, rows)
    others = sorted(((cpu, path) for pid, _, cpu, path in rows if pid not in own), reverse=True)
    return sum(cpu for cpu, _ in others), [f"{program(path)} {cpu:.0f}%" for cpu, path in others[:3] if cpu >= 20]


def footprint_tool(pids: Iterable[int], scratch: Path) -> int | None:
    """`footprint` 對各行程加總的位元組數，共享記憶體只計一次。"""
    args = ["footprint", "--noCategories", "-j", str(scratch)]
    for pid in pids:
        args += ["-p", str(pid)]
    scratch.unlink(missing_ok=True)
    subprocess.run(args, capture_output=True)
    try:
        return int(json.loads(scratch.read_text())["total footprint"])
    except (OSError, ValueError, KeyError):  # 讀取期間有行程結束
        return None


def served(health: dict[str, Any]) -> tuple[int, int]:
    """取自某 OCR 服務的 /health：歷來完成或拒絕的請求數，以及目前持有的請求數。"""
    lanes = health.get("lanes", {}).values()
    finished = sum(lane.get("done", 0) + lane.get("rejected", 0) for lane in lanes)
    return finished, sum(lane.get("pending", 0) for lane in lanes)


def health(port: int) -> dict[str, Any] | None:
    try:
        with LOCAL.open(f"http://127.0.0.1:{port}/health", timeout=10) as answer:
            return json.load(answer)
    except urllib.error.HTTPError as error:  # 故障的池回 503，內容相同
        try:
            return json.load(error)
        except ValueError:
            return None
    except (OSError, ValueError):
        return None


class Neighbour:
    """已安裝的 OCR 服務，只觀察、絕不碰觸：上次查看之後它有沒有工作？"""

    def __init__(self, port: int) -> None:
        self.port = port
        self.last: int | None = None
        self.look()

    def look(self) -> tuple[int, bool]:
        """上次查看後完成的請求數或目前持有的數量；以及它是否有回應。"""
        state = health(self.port)
        if state is None:
            self.last = None
            return 0, False
        finished, pending = served(state)
        new = 0 if self.last is None else max(0, finished - self.last)
        self.last = finished
        return new + pending, True


def busy_reasons(load: float, others: float, requests: int, quiet_load: float, max_others: float) -> list[str]:
    """若現在計時，結果為何不是這台 Mac 本身的表現；閒置時為空。"""
    reasons = []
    if load >= quiet_load:
        reasons.append(f"load {load:.1f} (idle is below {quiet_load:g})")
    if others >= max_others:
        reasons.append(f"other processes take {others:.0f}% of a core")
    if requests:
        reasons.append(f"the installed OCR service had {requests} requests")
    return reasons


@dataclass(frozen=True)
class Limits:
    min_free: int  # 記憶體百分比
    max_bytes: int  # 屬於測試本身的行程

    def reason(self, level: int, free: int, own: int) -> str | None:
        if level >= 4:
            return "memory pressure is critical"
        if free < self.min_free:
            return f"only {free}% of the memory is free (limit {self.min_free}%)"
        if own > self.max_bytes:
            return f"the test's own processes take {own / 1e9:.1f} GB (limit {self.max_bytes / 1e9:.1f} GB)"
        return None


class Sampler(threading.Thread):
    """自服務啟動起持續追蹤：峰值、其他最忙的行程，以及守衛。"""

    def __init__(self, root: int, limits: Limits, scratch: Path, kill: Callable[[], None], tool: bool) -> None:
        super().__init__(daemon=True)
        self.root, self.limits, self.scratch, self.kill, self.tool = root, limits, scratch, kill, tool
        self.stop = threading.Event()
        self.peak = self.tool_peak = 0
        self.each: dict[int, int] = {}  # pid -> 峰值位元組
        self.worst_pressure, self.min_free = 1, 100
        self.aborted: str | None = None
        self.watching = threading.Event()  # 計時期間設定：收集其他行程的 CPU
        self.follow = threading.Event()  # 擷取曲線期間設定
        self.curve: list[tuple[float, int, dict[int, int]]] = []  # 時間、屆時已讀頁數、pid -> 位元組
        self.pages = 0
        self.others: list[float] = []
        self.top: dict[str, float] = {}

    def sample(self) -> None:
        rows = processes()
        pids = tree(self.root, rows)
        total, taken = 0, {}
        for pid in pids:
            size = footprint_of(pid)
            if size is None:
                continue
            total += size
            taken[pid] = size
            self.each[pid] = max(self.each.get(pid, 0), size)
        self.peak = max(self.peak, total)
        if self.follow.is_set() and (not self.curve or time.monotonic() - self.curve[-1][0] >= CURVE_EVERY):
            self.curve.append((time.monotonic(), self.pages, taken))
        level, free = pressure(), free_percent()
        self.worst_pressure, self.min_free = max(self.worst_pressure, level), min(self.min_free, free)
        if reason := self.limits.reason(level, free, total):
            self.aborted = reason
            self.kill()
        if self.watching.is_set():
            cpu, top = others_cpu(rows, os.getpid())
            self.others.append(cpu)
            for entry in top:
                name, share = entry.rsplit(" ", 1)
                self.top[name] = max(self.top.get(name, 0), float(share.rstrip("%")))

    def run(self) -> None:
        # `footprint` 處理數 GB 時可能耗時數秒：給它獨立的執行緒，讓守衛持續監看
        tool = threading.Thread(target=self.run_tool, daemon=True) if self.tool else None
        if tool:
            tool.start()
        try:
            while not self.stop.is_set() and not self.aborted:
                self.sample()
                self.stop.wait(0.5)
        except Exception as error:  # 守衛若無法監看，就不得讓服務繼續執行
            self.aborted = f"the guard could not read the Mac: {error}"
            self.kill()
        if tool:
            tool.join(60)

    def run_tool(self) -> None:
        while not self.stop.is_set() and not self.aborted:
            if total := footprint_tool(list(tree(self.root, processes())), self.scratch):
                self.tool_peak = max(self.tool_peak, total)
            self.stop.wait(5)
