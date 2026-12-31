#!/bin/bash
# 單元測試與型別檢查，在本機 Mac 上執行。pull request 不會在 GitHub 的 macOS runner 上跑它們（runner 很難排到，分鐘費用
# 是 Linux 的好幾倍）：推送前請先跑這個。CI 在 main、每週與手動觸發時執行同一腳本，所以這裡通過的就是那裡必須通過的。
# 用法：scripts/test.sh [--live]    --live 另外對每個已啟動的服務執行 smoke test
source "$(dirname "$0")/env.sh"
cd "$ROOT"

case "${1:-}" in
  "" | --live) ;;
  *) die "usage: scripts/test.sh [--live]" ;;
esac

run() {
  echo "==> $*"
  "$@"
}

run scripts/build-native.sh
run services/ocr/tusd.sh
# 佇列、仲裁器與部署腳本；經 HTTP 的 Documents API；去識別化
run uv run --locked --project services/ocr python -m unittest discover -s tests
run uv run --locked --project services/ocr python -m unittest discover -s services/ocr/tests
run uv run --locked --project services/redact python -m unittest discover -s services/redact/tests
run uv run --locked --project services/mlx-ocr python -m unittest discover -s services/mlx-ocr/tests
run scripts/typecheck.sh

if [ "${1:-}" = "--live" ]; then
  # 只試幾次：服務預期已在執行（scripts/service.sh install）
  HEALTH_TRIES="${HEALTH_TRIES:-5}" run scripts/healthcheck.sh
fi
echo "all passed"
