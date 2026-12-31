#!/bin/bash
# 登記 documents API 呼叫端在文件完成時要被通知的位置（在伺服器上執行）。
#
#   scripts/webhook.sh set USER_ID URL [--rotate]   登記或變更；印出如何讀取簽章秘密
#   scripts/webhook.sh list
#   scripts/webhook.sh remove USER_ID
#   scripts/webhook.sh test USER_ID                 立即送出 webhook.test 事件
#
# USER_ID 是呼叫端金鑰的 `user_id`（scripts/documents-key.sh new ALIAS USER_ID）。不需重啟。
source "$(dirname "$0")/env.sh"

python="$ROOT/services/ocr/.venv/bin/python"
[ -x "$python" ] || die "not installed, run scripts/setup.sh first"
export DOCUMENTS_DIR
PYTHONPATH="$ROOT/lib:$ROOT/services/ocr" exec "$python" -m documents.webhooks "$@"
