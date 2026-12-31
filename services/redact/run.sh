#!/bin/bash
# 去識別化服務。只監聽 loopback：它沒有驗證。它透過 OCR 服務讀頁面，
# 所以那個服務也要啟動（services/ocr/run.sh）。
source "$(dirname "$0")/../../scripts/env.sh"
source "$ROOT/services/redact/service.env"
cd "$ROOT"
venv="$ROOT/services/redact/.venv"
[ -x "$venv/bin/uvicorn" ] || die "not installed, run scripts/setup.sh first"

export PYTHONPATH="$ROOT/lib:$ROOT/clients/python/src:$ROOT/services/redact/src:$ROOT/services/redact"
exec "$venv/bin/uvicorn" worker:app --host 127.0.0.1 --port "$PORT"
