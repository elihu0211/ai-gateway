#!/bin/bash
# Register where a caller of the documents API is told that a document has finished (run on the server).
#
#   scripts/webhook.sh set USER_ID URL [--rotate]   register or change; prints how to read the signing secret
#   scripts/webhook.sh list
#   scripts/webhook.sh remove USER_ID
#   scripts/webhook.sh test USER_ID                 send a webhook.test event now
#
# USER_ID is the `user_id` of the caller's keys (scripts/documents-key.sh new ALIAS USER_ID). No restart needed.
source "$(dirname "$0")/env.sh"

python="$ROOT/services/ocr/.venv/bin/python"
[ -x "$python" ] || die "not installed, run scripts/setup.sh first"
export DOCUMENTS_DIR
PYTHONPATH="$ROOT/lib:$ROOT/services/ocr" exec "$python" -m documents.webhooks "$@"
