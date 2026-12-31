#!/bin/bash
# 像編輯器一樣，用 pyright 對整個 repository 的 Python 做型別檢查：pyrightconfig.json 保存唯一一組設定，去識別化服務、共
# 用函式庫與用戶端採 strict，OCR 服務與所有測試採 standard。每個服務對照自己的 virtualenv 檢查，它們只存在於 Mac 上（需
# 要 PyObjC），因此這在本機與 macOS CI job 執行，不在 Linux。
# 用法：scripts/typecheck.sh [pyright options]
source "$(dirname "$0")/env.sh"
cd "$ROOT"

# pyright 讀取的 virtualenv；--inexact 保留其中已安裝的其他東西，client 群組則是範例腳本的 openai 來源
uv sync --locked --inexact --project services/ocr --group client
uv sync --locked --inexact --project services/redact
uv sync --locked --inexact --project services/mlx-ocr
exec uvx pyright==1.1.414 "$@"
