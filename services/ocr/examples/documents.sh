#!/bin/bash
# 上傳 PDF 或圖片、等待、印出文字並刪除，只用 curl 與 plutil（兩者都內附於 macOS）。
#
#   export OCR_API_KEY=sk-...    可使用文件功能的金鑰：scripts/documents-key.sh
#   services/ocr/examples/documents.sh scan.pdf [text|markdown|json]
# OCR_MODEL 選擇引擎（預設 hybrid-ocr），OCR_BASE_URL 指定閘道。若只要信任單一根憑證，請用 documents.py --ca-file：
# macOS 的 curl 不論 --cacert 怎麼寫，也接受系統信任的憑證。
set -euo pipefail

base="${OCR_BASE_URL:-http://127.0.0.1:4000}"
base="${base%/v1}" # client.py 接收帶 /v1 的位址，因此兩種都接受
file="${1:?usage: documents.sh FILE [text|markdown|json]}"
: "${OCR_API_KEY:?set OCR_API_KEY}"

# 金鑰透過 stdin 傳給 curl，因此不會出現在 `ps` 中
api() { printf 'header = "Authorization: Bearer %s"\n' "$OCR_API_KEY" | curl -sS --fail-with-body -K - "$@"; }
field() { plutil -extract "$1" raw -o - -; }

document="$(api -F "file=@\"$file\"" -F "model=${OCR_MODEL:-hybrid-ocr}" "$base/v1/documents")" || { echo "$document" >&2; exit 1; }
id="$(echo "$document" | field id)"
trap 'api -X DELETE "$base/v1/documents/$id" >/dev/null' EXIT

while :; do
  status="$(api "$base/v1/documents/$id" | field status)"
  [ "$status" = completed ] || [ "$status" = failed ] && break
  sleep 2
done

api "$base/v1/documents/$id/result?format=${2:-text}"
echo
[ "$status" = completed ]
