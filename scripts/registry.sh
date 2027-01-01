#!/bin/bash
# 更新賣方登記名資料（docs/zh-TW/seller-registry-spec.md）。launchd 每天 06:30 與安裝時執行，也可手動跑。
source "$(dirname "$0")/env.sh"
cd "$ROOT"
PYTHONPATH="$ROOT/lib" exec "$ROOT/gateway/.venv/bin/python" -m aigw.registry
