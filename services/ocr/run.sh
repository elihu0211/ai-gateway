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

# 分段續傳的片段是明文，只放記憶體磁碟：最多 1 GiB，用多少佔多少，重開機即消失。它掛在只有本使用者能進的資料夾下，服務
# 重啟後沿用。做不出來時服務照常啟動，只是不提供續傳。
uploads="$DOCUMENTS_DIR/uploads"
mkdir -p "$uploads"
if ! mounted "$uploads"; then
  device="$(hdiutil attach -nomount ram://2097152 2>/dev/null | awk '{ print $1 }')"
  if [ -n "$device" ] && ! { newfs_hfs -v ai-gateway-uploads "$device" >/dev/null &&
    diskutil mount -mountOptions nobrowse -mountPoint "$uploads" "$device" >/dev/null; }; then
    hdiutil detach "$device" >/dev/null 2>&1 || true
  fi
fi
if mounted "$uploads"; then
  export UPLOADS_DIR="$uploads"
else
  echo "warning: no memory disk, resumable upload is off" >&2
fi

# 文件 API 加密落地資料用的主金鑰
DOCUMENTS_KEY="$(kc_get DOCUMENTS_KEY)"
export DOCUMENTS_KEY

# 行程與執行緒數：services/ocr/config/ocr_config.yaml
# 個資規則即去識別化服務的規則：/v1/documents 的 `redact_entities`
export PYTHONPATH="$ROOT/lib:$ROOT/clients/python/src:$ROOT/services/redact/src:$ROOT/services/ocr/src:$ROOT/services/ocr"
exec "$venv/bin/uvicorn" worker:app --host 127.0.0.1 --port "$PORT"
