"""賣方登記名：財政部全國營業(稅籍)登記資料集。見 docs/zh-TW/seller-registry-spec.md。

`python -m aigw.registry` 下載並建表（scripts/registry.sh 每天執行）；`name_of` 供服務依統一編號查詢。
排程語意比照 Kubernetes CronJob：不重疊（檔案鎖）、重試與時限（curl）、可重跑（來源沒變就不做）、整檔換上。"""
import csv
import datetime
import fcntl
import io
import os
import pathlib
import re
import sqlite3
import subprocess
import sys
import zipfile
from collections.abc import Callable, Iterator

ROOT = pathlib.Path(__file__).resolve().parents[2]
DATABASE = ROOT / "var" / "registry.db"
JOBS = ROOT / "config" / "jobs.env"  # 網址、門檻與重試都寫在這裡，不寫在程式裡
MAXIMUM_BYTES = 2 << 30  # 解壓後上限
_TAX_ID = re.compile(r"\d{8}")


def settings(path: pathlib.Path = JOBS) -> dict[str, str]:
    """config/jobs.env 的 NAME=value。缺項目時在用到的地方報錯，不用程式裡的預設值頂替。"""
    lines = path.read_text(encoding="utf-8").splitlines()
    return dict(line.split("=", 1) for line in lines if line and not line.startswith("#") and "=" in line)


def name_of(tax_id: str, database: pathlib.Path = DATABASE) -> dict[str, str] | None:
    """統一編號的登記名與資料日期；沒有資料檔或查不到是 None，不讓讀單據失敗。"""
    if not database.is_file():
        return None
    try:
        connection = sqlite3.connect(f"{database.as_uri()}?mode=ro", uri=True)
        try:
            found = connection.execute("SELECT names.name, meta.as_of FROM names, meta WHERE tax_id = ?",
                                       (tax_id,)).fetchone()
        finally:
            connection.close()
    except sqlite3.Error:
        return None
    return {"value": found[0], "source": "registry", "as_of": found[1]} if found else None


def _rows(archive: pathlib.Path) -> Iterator[tuple[str, str]]:
    with zipfile.ZipFile(archive) as packed:
        member = next((one for one in packed.infolist() if one.filename.lower().endswith(".csv")), None)
        if member is None or member.file_size > MAXIMUM_BYTES:
            raise ValueError("no CSV of a usable size in the archive")
        with packed.open(member) as raw:  # 直接串流，不解到磁碟
            reader = csv.DictReader(io.TextIOWrapper(raw, encoding="utf-8-sig", newline=""))
            if not {"統一編號", "營業人名稱"} <= set(reader.fieldnames or ()):
                raise ValueError(f"unexpected columns: {reader.fieldnames}")
            for row in reader:
                tax_id, name = (row["統一編號"] or "").strip(), (row["營業人名稱"] or "").strip()
                if _TAX_ID.fullmatch(tax_id) and name:  # 略過資料日期等非資料列
                    yield tax_id, name


def _count(database: pathlib.Path) -> int:
    try:
        connection = sqlite3.connect(f"{database.as_uri()}?mode=ro", uri=True)
        try:
            return connection.execute("SELECT rows FROM meta").fetchone()[0]
        finally:
            connection.close()
    except (sqlite3.Error, TypeError):
        return 0


def build(archive: pathlib.Path, database: pathlib.Path, as_of: float, minimum: int, keep_percent: int) -> int:
    """建在旁邊，檢查過才改名換上；任何失敗都保留舊檔。回傳筆數。"""
    draft = database.with_suffix(".tmp")
    draft.unlink(missing_ok=True)
    try:
        connection = sqlite3.connect(draft)
        try:
            with connection:
                connection.execute("CREATE TABLE names (tax_id TEXT PRIMARY KEY, name TEXT NOT NULL) WITHOUT ROWID")
                connection.execute("CREATE TABLE meta (as_of TEXT NOT NULL, rows INTEGER NOT NULL)")
                connection.executemany("INSERT OR REPLACE INTO names VALUES (?, ?)", _rows(archive))
                rows = connection.execute("SELECT count(*) FROM names").fetchone()[0]
                day = datetime.datetime.fromtimestamp(as_of).date().isoformat()
                connection.execute("INSERT INTO meta VALUES (?, ?)", (day, rows))
        finally:
            connection.close()
        needed = max(minimum, _count(database) * keep_percent // 100)
        if rows < needed:
            raise ValueError(f"only {rows} rows, need {needed}")
        os.utime(draft, (as_of, as_of))  # 檔案時間即資料日期：下次下載的條件與過期檢查都看它
        os.replace(draft, database)
    finally:
        draft.unlink(missing_ok=True)
    return rows


def download(target: pathlib.Path, newer_than: pathlib.Path, config: dict[str, str]) -> bool:
    """來源比 `newer_than` 新才下載；沒變回 False。暫時性錯誤由 curl 退避重試。"""
    command = ["curl", "--fail", "--silent", "--show-error", "--location", "--proto", "=https",
               "--retry", config["REGISTRY_RETRIES"], "--retry-connrefused",
               "--max-time", config["REGISTRY_ATTEMPT_SECONDS"], "--retry-max-time", config["REGISTRY_TOTAL_SECONDS"],
               "--remote-time", "--output", str(target)]
    if newer_than.is_file():
        command += ["--time-cond", str(newer_than)]
    subprocess.run([*command, config["REGISTRY_URL"]], check=True)
    return target.is_file() and target.stat().st_size > 0


def update(database: pathlib.Path = DATABASE,
           fetch: Callable[[pathlib.Path, pathlib.Path, dict[str, str]], bool] = download,
           config: dict[str, str] | None = None) -> str:
    config = settings() if config is None else config
    database.parent.mkdir(parents=True, exist_ok=True)
    failed, archive = database.with_suffix(".failed"), database.with_suffix(".zip")
    with open(database.with_suffix(".lock"), "w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return "skipped: another run holds the lock"
        try:
            archive.unlink(missing_ok=True)
            if not fetch(archive, database, config):
                result = "unchanged"
            else:
                rows = build(archive, database, archive.stat().st_mtime,
                             int(config["REGISTRY_MIN_ROWS"]), int(config["REGISTRY_KEEP_PERCENT"]))
                result = f"updated: {rows} rows"
        except Exception:
            failed.touch()
            raise
        finally:
            archive.unlink(missing_ok=True)
        failed.unlink(missing_ok=True)
        return result


if __name__ == "__main__":
    try:
        print(datetime.datetime.now().isoformat(timespec="seconds"), update())
    except Exception as error:  # noqa: BLE001  保留舊檔，原因寫進 job 日誌
        sys.exit(f"registry update failed, the previous file stays: {type(error).__name__}: {error}")
