#!/bin/bash
# 在測試主機上、解開 kit 的資料夾中執行：clone 程式碼、解開測試頁、安裝、比較。
# 可安全重複執行，已完成的步驟會保留。只寫入本資料夾（以及 uv 自己的快取）。
# 用法：bash start.sh [compare.py 選項，例如 --models ~/macos-ai-gateway/models]
set -euo pipefail
kit="$(cd "$(dirname "$0")" && pwd)"
export PATH="$PATH:/opt/homebrew/bin:$HOME/.local/bin"
command -v uv >/dev/null || { echo "error: uv is not installed" >&2; exit 1; }

branch="$(cat "$kit/branch")"
if [ -d "$kit/repo/.git" ]; then
  git -C "$kit/repo" pull -q --ff-only # 較新的 kit 覆蓋解壓到舊的上面
else
  git clone -q -b "$branch" "$kit/repo.bundle" "$kit/repo"
fi
if [ ! -f "$kit/data/pages80/truth.json" ]; then
  mkdir -p "$kit/data"
  tar -xzf "$kit/pages.tar.gz" -C "$kit/data"
fi
uv sync --locked --project "$kit/repo/services/ocr" --group client

# caffeinate：Mac 不得在中途睡眠
exec caffeinate -i "$kit/repo/services/ocr/.venv/bin/python" -B "$kit/repo/services/ocr/comparison/compare.py" \
  --pages "$kit/data" --work "$kit/work" --out "$kit/results.md" "$@"
