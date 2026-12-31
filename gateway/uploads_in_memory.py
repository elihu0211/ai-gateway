"""上傳檔在閘道裡只放記憶體。Starlette 超過 1 MiB 就把 multipart 的檔案寫到系統暫存區，是明文；LiteLLM 轉送文件上傳時本來就
整份讀進記憶體。gateway/run.sh 在 LITELLM_WORKER_STARTUP_HOOKS 指定 `install`。
"""
import sys

LIMIT = 64 * 1024 * 1024  # 大於預設的文件上限 50 MB；更大的照舊寫暫存檔


def install() -> None:
    sys.modules["starlette.formparsers"].MultiPartParser.spool_max_size = LIMIT
