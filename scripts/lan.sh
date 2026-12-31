#!/bin/bash
# 內部網路經 HTTPS 呼叫。Caddy 在 LAN_ADDRESS 用內部 CA 的憑證監聽，只把呼叫路徑轉給閘道，閘道仍只監聽
# loopback。可以和 Cloudflare Tunnel、WireGuard 同時使用。設定方式：docs/zh-TW/deploy-server.md，步驟 10。
# 用法：scripts/lan.sh [--check]    --check 只檢查設定
source "$(dirname "$0")/env.sh"

case "${1:-}" in
"" | --check) ;;
*) die "usage: scripts/lan.sh [--check]" ;;
esac

[ -n "${LAN_ADDRESS:-}" ] || die "set LAN_ADDRESS in $SETTINGS_FILE to this Mac's address on the network"
check_settings
command -v caddy >/dev/null || die "caddy not found: brew install caddy"
[ -z "${LAN_CLIENT_CA:-}" ] || [ -r "$LAN_CLIENT_CA" ] || die "cannot read LAN_CLIENT_CA $LAN_CLIENT_CA"

# 根憑證與私鑰放在這裡：固定的位置，換版本與重開機都不變
export LAN_STORAGE
LAN_STORAGE="$(dirname "$SETTINGS_FILE")/caddy"
mkdir -p "$ROOT/var" "$LAN_STORAGE"
chmod 700 "$LAN_STORAGE"

export LAN_CLIENT_AUTH="$ROOT/var/lan-client-auth.caddy"
if [ -n "${LAN_CLIENT_CA:-}" ]; then
  printf 'client_auth {\n\tmode require_and_verify\n\ttrust_pool file "%s"\n}\n' "$LAN_CLIENT_CA" >"$LAN_CLIENT_AUTH"
else
  echo "# 未設 LAN_CLIENT_CA：不要求用戶端憑證" >"$LAN_CLIENT_AUTH"
fi

export LAN_ADDRESS LAN_PORT LAN_ALLOW
export LAN_UPSTREAM="$GATEWAY_LOCAL_HOST:$GATEWAY_PORT"
[ "${1:-}" != --check ] || exec caddy validate --adapter caddyfile --config "$ROOT/deploy/Caddyfile"
exec caddy run --adapter caddyfile --config "$ROOT/deploy/Caddyfile"
