#!/bin/bash
# 讓一把 virtual key 可以使用 documents API（/v1/documents）。
#
#   scripts/documents-key.sh new ALIAS [USER_ID]   建立金鑰並印出一次
#   scripts/documents-key.sh grant                 把存取權加到既有金鑰，從終端機讀入
#
# 同一 USER_ID 的金鑰看得到彼此的文件；沒有使用者的金鑰只看得到自己的。
source "$(dirname "$0")/env.sh"

usage="usage: scripts/documents-key.sh new ALIAS [USER_ID] | grant"
case "${1:-}" in
  new) [ -n "${2:-}" ] || die "$usage" ;;
  grant)
    # 用打字或 pipe 傳入，絕不當參數：參數會出現在 shell 歷史與 `ps` 中
    [ -t 0 ] && printf 'API key to grant: ' >&2
    IFS= read -rs KEY || true
    [ -t 0 ] && echo >&2
    [ -n "${KEY:-}" ] || die "no key given"
    ;;
  *) die "$usage" ;;
esac

MASTER_KEY="$(kc_get LITELLM_MASTER_KEY)"
export MASTER_KEY KEY="${KEY:-}" GATEWAY="$GATEWAY_URL"

exec python3 - "$@" <<'EOF'
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request

ACCESS = ["llm_api_routes", "info_routes", "/v1/documents", "/v1/documents/*"]
opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def call(path, body=None):
    request = urllib.request.Request(os.environ["GATEWAY"] + path, data=json.dumps(body).encode() if body else None,
                                     headers={"Authorization": "Bearer " + os.environ["MASTER_KEY"],
                                              "Content-Type": "application/json"})
    try:
        with opener.open(request, timeout=30) as reply:
            return json.load(reply)
    except urllib.error.HTTPError as error:
        sys.exit(f"error: {path.split('?')[0]} answered {error.code}: {error.read().decode()[:300]}")
    except OSError as error:
        sys.exit(f"error: cannot reach the gateway at {os.environ['GATEWAY']}: {error}")


if sys.argv[1] == "new":
    body = {"key_alias": sys.argv[2], "allowed_routes": ACCESS}
    if len(sys.argv) > 3:
        body["user_id"] = sys.argv[3]
    print(call("/key/generate", body)["key"])
else:
    key = os.environ["KEY"]
    info = call("/key/info?key=" + urllib.parse.quote(key))["info"]
    before = info.get("allowed_routes") or []
    call("/key/update", {"key": key, "allowed_routes": before + [r for r in ACCESS if r not in before]})
    print("granted. The key can now use: " + ", ".join(before + [r for r in ACCESS if r not in before]))
    if not before:
        print("Note: it had no route list before; it is now limited to these.")
EOF
