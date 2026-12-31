#!/bin/bash
# 產生交給呼叫端的 API 介面規格 PDF，把範例位址換成實際位址。實際位址不進版控：寫在 settings.env，或只在執行時帶入。
#   DOCS_BASE_URL       對外位址，換掉範例的 https://ai.example.com
#   DOCS_INTERNAL_URL   內部網路的固定位址（選用）；有填時 PDF 多一節說明
# 用法：scripts/api-pdf.sh    產出 docs/_output/pdf/api-reference.pdf
source "$(dirname "$0")/env.sh"

base="${DOCS_BASE_URL:-https://ai.example.com}"
internal="${DOCS_INTERNAL_URL:-}"
for url in "$base" ${internal:+"$internal"}; do
  [[ "$url" =~ ^https://[A-Za-z0-9.-]+(:[0-9]+)?$ ]] || die "not an https:// address without a path: $url"
done

# 在副本上替換，版控裡的原稿不動
work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT
(cd "$ROOT" && git ls-files -z --cached --others --exclude-standard | xargs -0 tar -cf -) | tar -xf - -C "$work"

python3 -I - "$work/docs/zh-TW/api-quickstart.md" "$base" "$internal" <<'PY'
import pathlib
import sys

page, base, internal = pathlib.Path(sys.argv[1]), sys.argv[2], sys.argv[3]
text = page.read_text(encoding="utf-8")


def swap(old, new):
    global text
    if old not in text:  # 原稿改了字句：寧可停下，也不要交出沒換到的 PDF
        sys.exit(f"error: {page.name} no longer contains: {old}")
    text = text.replace(old, new)


if base != "https://ai.example.com":
    swap("範例使用的主機名稱 `ai.example.com` 與金鑰皆為示意值。", "範例中的金鑰為示意值。")
    swap("，實際位址由服務提供者給定 |", " |")
    swap("https://ai.example.com", base)
    text = text.replace("ai.example.com", base.removeprefix("https://"))
if internal:
    swap("### 認證\n", f"""### 內部位址

內部網路的呼叫端可以改用固定位址 `{internal}`，路徑與本文件相同。

| 項目 | 內容 |
| :--- | :--- |
| 可以呼叫的範圍 | 服務提供者放行的內部網段；其他來源回 `404` |
| 加密 | 只接受 TLS 1.3 |
| 憑證 | 由服務提供者的內部 CA 簽發。呼叫端要指定提供者給的根憑證 `root.crt`，不可關閉憑證驗證 |

```bash
curl --cacert root.crt {internal}/v1/models -H "Authorization: Bearer $API_KEY"
```

### 認證
""")
page.write_text(text, encoding="utf-8")
PY

(cd "$work/docs" && quarto render pdf/api-reference.qmd)
mkdir -p "$ROOT/docs/_output/pdf"
cp "$work/docs/_output/pdf/api-reference.pdf" "$ROOT/docs/_output/pdf/"
echo "wrote $ROOT/docs/_output/pdf/api-reference.pdf"
