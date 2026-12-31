#!/bin/bash
# OCR 服務。僅限 loopback：它沒有身分驗證。
source "$(dirname "$0")/../../scripts/env.sh"
source "$ROOT/services/ocr/service.env"
cd "$ROOT"
venv="$ROOT/services/ocr/.venv"
[ -x "$venv/bin/uvicorn" ] || die "not installed, run scripts/setup.sh first"

# 上傳與結果會在數小時內刪除，但 Time Machine 備份中的副本會留下。排除設定屬於資料夾本身，因此只需執行一次（約十秒）。
mkdir -p "$DOCUMENTS_DIR"
chmod 700 "$DOCUMENTS_DIR"
no_backup "$DOCUMENTS_DIR" || tmutil addexclusion "$DOCUMENTS_DIR" ||
  echo "warning: could not exclude $DOCUMENTS_DIR from Time Machine" >&2

# 文件 API 加密落地資料用的主金鑰
DOCUMENTS_KEY="$(kc_get DOCUMENTS_KEY)"
export DOCUMENTS_KEY

# 行程與執行緒數：services/ocr/config/ocr_config.yaml
# 個資規則即去識別化服務的規則：/v1/documents 的 `redact_entities`
export PYTHONPATH="$ROOT/lib:$ROOT/clients/python/src:$ROOT/services/redact/src:$ROOT/services/ocr/src:$ROOT/services/ocr"
exec "$venv/bin/uvicorn" worker:app --host 127.0.0.1 --port "$PORT"
