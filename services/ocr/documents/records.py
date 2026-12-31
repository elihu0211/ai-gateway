"""刪除紀錄：服務對自己已不再持有的文件所能陳述的內容，以及其上的簽章。

陳述以本伺服器的 Ed25519 金鑰簽署，透過 ssh-keygen（如同 release tag），讓收到的人能用公鑰離線查驗。這是伺服器自己的陳述：
不能證明沒有其他副本存在，紀錄本身也如此寫明。僅用標準函式庫。
"""
from __future__ import annotations

import json
import subprocess
from pathlib import Path

NAMESPACE = "deletion-record"  # 為某一用途做的簽章不適用於另一用途
NOT_COVERED = ("backups and snapshots", "swap", "copies made outside this service", "physical blocks of the disk")


class SigningError(Exception):
    """無法簽章：金鑰遺失或無法讀取，或 ssh-keygen 失敗。"""


def statement(job: dict, gone: float) -> str:
    """簽署的文字，取自檔案已刪除的工作資料列。不含檔名也不含擁有者，且為 ASCII，因此任何工具都能原封不動地傳遞簽署的
    位元組。"""
    return json.dumps({
        "object": "document.deletion_record", "version": 1, "id": job["id"], "sha256": job["sha256"],
        "bytes": job["bytes"], "reason": job["delete_reason"], "created_at": int(job["created"]),
        "file_deleted_at": int(job["file_deleted"] or gone), "results_deleted_at": int(job["results_deleted"]),
        "covers": "the documents service's own copy of the uploaded file and of its results",
        "not_covered": list(NOT_COVERED),
    }, sort_keys=True, separators=(",", ":"))


class Signer:
    def __init__(self, key: Path):
        self.key, self.key_id = Path(key), ""

    def _keygen(self, *arguments: str, text: str | None = None) -> str:
        try:
            # 絕不使用服務自己的 stdin：沒有東西可簽時拿到的是空的，不會卡著等人回答
            done = subprocess.run(["ssh-keygen", *arguments], input=text or "", capture_output=True, text=True,
                                  timeout=30)
        except (OSError, subprocess.TimeoutExpired) as error:
            raise SigningError(f"ssh-keygen could not run: {error}") from None
        if done.returncode:
            raise SigningError(done.stderr.strip() or f"ssh-keygen ended with status {done.returncode}")
        return done.stdout

    def prepare(self) -> None:
        """首次使用時產生金鑰。金鑰會保留：公鑰部分用來查驗先前的紀錄。"""
        if not self.key.exists():
            self._keygen("-q", "-t", "ed25519", "-N", "", "-C", "document-deletion-records", "-f", str(self.key))
        self.key_id = self._keygen("-l", "-f", f"{self.key}.pub").split()[1]

    def sign(self, text: str) -> str:
        return self._keygen("-q", "-Y", "sign", "-f", str(self.key), "-n", NAMESPACE, text=text)
