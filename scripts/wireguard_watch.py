"""執行 wireproxy，只有重新啟動才能讓 tunnel 恢復時把它結束。launchd 隨後再啟動該 job。

    wireguard_watch.py <configuration>    由 scripts/wireguard.sh 呼叫，私鑰放在環境變數中

wireproxy 執行期間會自行重試，所以網路中斷或 peer 暫時離開不需要任何處理。它不會做的是第二次查詢 `Endpoint` 的主機
名：換到其他位址的 peer 會一直失聯。重新啟動也能解決其他讓它停住的問題。但那會讓所有 peer 的 tunnel 暫時中斷，連同
進行中的呼叫，因此單一 peer 沒有聲音不足以作為理由。
"""
from __future__ import annotations

import http.client
import ipaddress
import re
import signal
import socket
import subprocess
import sys
import threading
import time
from typing import NamedTuple

EVERY = 60  # 兩次查看之間的秒數
# 啟用 PersistentKeepalive 時，兩端大約每 2 分鐘協商新金鑰，超過 3 分鐘的金鑰會被拒絕：5 分鐘沒有 handshake 就什麼都過不
# 去。
SILENT = 300

Address = tuple[str, int]


class Peer(NamedTuple):
    address: Address | None  # 使用中的那一個，peer 從其他位址傳送時跟著改
    handshake: int  # 自 1970 起的秒數；第一次之前為 0


def address(host: str, port: str | int) -> Address:
    """每個位址只有一種寫法，讓兩者可以比較。"""
    ip = ipaddress.ip_address(host.strip("[]").partition("%")[0])
    return str(getattr(ip, "ipv4_mapped", None) or ip), int(port)


def read(metrics: str) -> list[Peer]:
    """wireproxy 回應中的 peer，格式為 WireGuard 自己的設定協定。"""
    peers: list[Peer] = []
    for line in metrics.splitlines():
        name, _, value = line.partition("=")
        if name == "public_key":
            peers.append(Peer(None, 0))
        elif name == "endpoint":
            host, _, port = value.rpartition(":")
            peers[-1] = peers[-1]._replace(address=address(host, port))
        elif name == "last_handshake_time_sec":
            peers[-1] = peers[-1]._replace(handshake=int(value))
    return peers


def ask(port: int) -> list[Peer] | None:
    """None：沒有回應。"""
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        connection.request("GET", "/metrics")
        return read(connection.getresponse().read().decode())
    except (OSError, ValueError, http.client.HTTPException):
        return None
    finally:
        connection.close()


def addresses(configuration: str) -> set[Address] | None:
    """peer 目前的位置，以設定中的名稱查得。None：並非每個名稱都查得到。"""
    found: set[Address] = set()
    try:
        with open(configuration, encoding="utf-8", errors="replace") as file:
            text = file.read()
        for host, port in re.findall(r"^\s*Endpoint\s*=\s*([^\s#;]+):(\d+)", text, re.IGNORECASE | re.MULTILINE):
            answers = socket.getaddrinfo(host.strip("[]"), port, type=socket.SOCK_DGRAM)
            found.update(address(str(answer[4][0]), port) for answer in answers)
    except OSError:
        return None
    return found


def why_restart(peers: list[Peer], since: float, now: float, configuration: str) -> str | None:
    """`since` 是 wireproxy 啟動的時間。None：讓它繼續執行。"""
    if now - since <= SILENT:
        return None
    silent = [peer for peer in peers if now - peer.handshake > SILENT]
    if len(silent) == len(peers):
        return f"no peer has answered for {SILENT} seconds"
    if silent and (now_at := addresses(configuration)) is not None:
        if any(peer.address and peer.address not in now_at for peer in silent):
            return "a peer that no longer answers has moved to another address"
    return None


def can_start(configuration: str) -> bool:
    """遇到查不到的名稱或檔案中有錯，wireproxy 就無法啟動。那樣一來，正常的 tunnel，或網路恢復後會自行回復的 tunnel，
    也會一併失去。"""
    return subprocess.run(["wireproxy", "-n", "-c", configuration], stdout=subprocess.DEVNULL,
                          stderr=subprocess.DEVNULL).returncode == 0


def run(configuration: str) -> int:
    with socket.create_server(("127.0.0.1", 0)) as free:
        port = free.getsockname()[1]
    child = subprocess.Popen(["wireproxy", "-i", f"127.0.0.1:{port}", "-c", configuration])
    for number in (signal.SIGTERM, signal.SIGINT):
        signal.signal(number, lambda *_: child.terminate())
    since = time.time()
    ended = threading.Thread(target=child.wait, daemon=True)
    ended.start()
    peers: list[Peer] = []
    while True:
        ended.join(EVERY)
        if not ended.is_alive():
            return child.returncode if child.returncode >= 0 else 128 - child.returncode
        peers = ask(port) or peers  # 沒有回應時沿用上一次的值，它會越來越舊
        reason = why_restart(peers, since, time.time(), configuration)
        if reason and can_start(configuration):
            print(f"{time.strftime('%Y/%m/%d %H:%M:%S')} {reason}; starting again", file=sys.stderr, flush=True)
            child.terminate()
            ended.join(10)
            child.kill()
            return 1


if __name__ == "__main__":
    sys.exit(run(sys.argv[1]))
