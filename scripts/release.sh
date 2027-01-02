#!/bin/bash
# Release the newest commit of main: sign a version tag, push it and, with a server given, have it deployed now.
# Run by a person on the development machine that holds the signing key. Signing is the approval: the server
# deploys nothing on its own that this key has not signed (docs/zh-TW/operations.md).
# Usage: scripts/release.sh v1.2.3 [user@server]   without a server, its `update` job takes the release at 04:30
# A release that changes how pages are read or painted over first has to be no worse on the question bank (ai-gateway-evals,
# a repository of its own beside this one, or GOLDEN_DIR) than the one before: docs/zh-TW/operations.md#品質關卡
source "$(dirname "$0")/env.sh"

usage="usage: scripts/release.sh v1.2.3 [user@server]"

# 由伺服器上的 bash 讀取，伺服器上可能是較舊版本的 repository：只使用舊版也有的東西。
# launchd 在登入工作階段啟動 job，keychain 已開啟，所以沒有東西會要它的密碼。
DEPLOY='
job="gui/$(id -u)/local.macos-ai-gateway.update"
script="$(launchctl print "$job" 2>/dev/null | grep -o "/.*/scripts/update\.sh")" || {
  echo "error: the update job is not installed on this server; set AUTO_UPDATE=true first" >&2
  exit 1
}
result="${script%/scripts/update.sh}/var/release-result"
before="$(cat "$result" 2>/dev/null)"
launchctl kickstart -p "$job" >/dev/null || exit 1 # -p：一取得 pid 就返回
while launchctl print "$job" | grep -q "^	pid = "; do sleep "${POLL:-3}"; done
now="$(cat "$result" 2>/dev/null)"
[ "$now" != "$before" ] || now="failed: the job ended without a result, see update.log on the server"
echo "$now"
case "$now" in "ok "*) ;; *) exit 1 ;; esac
'

# 哪些東西會改變讀取結果，依需要用什麼量測分類：模型服務的程式碼與鎖定的相依套件，不含其測試與文字，也不含 lib/ 中從不接
# 觸頁面的部分
ENGINE_GROUPS="ocr redact vlm"
NOT_READING=(':(exclude)services/*/tests/*' ':(exclude)services/*/examples/*' ':(exclude)services/ocr/docs' ':(exclude)*.md'
  ':(exclude)lib/aigw/settings.py' ':(exclude)lib/aigw/queueing.py' ':(exclude)lib/aigw/errors.py')
paths_of() { # <group>：設定 PATHS
  case "$1" in
  ocr) PATHS=(services/ocr lib) ;;
  redact) PATHS=(services/redact services/ocr lib) ;; # 它經由 OCR 服務讀頁面
  vlm) PATHS=(services/mlx-ocr lib/aigw/images.py) ;;
  esac
  PATHS+=("${NOT_READING[@]}")
}
engines_of() {
  case "$1" in
  ocr) echo pp-ocr,hybrid-ocr ;;
  redact) echo pp-ocr ;; # 以去識別化讀取器的身分
  vlm) echo paddleocr-vl,uzhi-ocr ;;
  esac
}

# 某群組量測所用的題庫 suite：含未保留（`test`）題目的那些，去識別化用自己的，沒有框的模型用以整段文字計分的那些。印出它
# 們；若帶版本，則印出該版本缺少的部分：比較本身會略過從未讀過的內容，而失敗的頁面會拉低前一版本的門檻。
bank() { # <folder> <group> [version]
  python3 -I - "$@" "$(engines_of "$2")" <<'PY'
import json
import pathlib
import sys

root, group, engines = pathlib.Path(sys.argv[1]), sys.argv[2], sys.argv[-1].split(",")
wanted = {"ocr": {"lines", "text", "edit", "fields"}, "redact": {"values"}, "vlm": {"text"}}[group]
suites = []
for about in sorted(root.glob("bank/*/suite.json")):
    with (about.parent / "items.jsonl").open(encoding="utf-8") as rows:
        if (json.loads(about.read_text(encoding="utf-8"))["measure"] in wanted
                and any(json.loads(row)["split"] in ("dev", "open") for row in rows if row.strip())):
            suites.append(about.parent.name)
if len(sys.argv) == 4:
    print(",".join(suites))
else:
    def unread(path):
        if not path.is_file():
            return True
        with path.open(encoding="utf-8") as rows:  # 同一張圖以最後一個答案為準
            last = {row["image"]: row for row in map(json.loads, filter(str.strip, rows))}
        # 去識別化的讀數若沒有 Apple 模型看過（量測的那台沒編譯輔助程式），姓名與地址那一段等於沒量
        return any("error" in row or False in (row.get("name_model"), row.get("address_model")) for row in last.values())

    print(" ".join(f"{suite}/{engine}" for suite in suites for engine in engines
                   if unread(root / "runs" / sys.argv[3] / suite / f"{engine}.jsonl")))
PY
}

# 題庫中代表 `commit` 的 run 名稱：某個讀取結果相同、且含該群組所需全部內容的 commit。squash 合併與此處沒有任何改動的版
# 本不需要第二次量測。使用 PATHS。
read_as() { # <folder> <group> <commit>
  local run name
  for run in "$1"/runs/*/; do
    name="$(basename "$run")"
    git rev-parse --quiet --verify "$name^{commit}" >/dev/null || continue
    git diff --quiet "$name" "$3" -- "${PATHS[@]}" || continue
    [ -n "$(bank "$1" "$2" "$name")" ] || { echo "$name" && return 0; }
  done
  return 1
}

quality_gate() { # <newest release> <new commit>
  local newest="$1" new="$2" last golden group suites before after
  last="$(git rev-parse "refs/releases/$newest^{commit}")"
  golden="${GOLDEN_DIR:-$ROOT/../ai-gateway-evals}"
  for group in $ENGINE_GROUPS; do
    paths_of "$group"
    ! git diff --quiet "$last" "$new" -- "${PATHS[@]}" || continue
    [ -d "$golden/bank" ] ||
      die "what reads a page changed since $newest, and there is no question bank at $golden to measure it (GOLDEN_DIR)"
    suites="$(bank "$golden" "$group")"
    [ -n "$suites" ] || die "the question bank at $golden has nothing to measure $group with"
    before="$(read_as "$golden" "$group" "$last")" ||
      die "the bank has not been read by $newest (${last:0:7}): $(bank "$golden" "$group" "${last:0:7}")"
    after="$(read_as "$golden" "$group" "$new")" ||
      die "the bank has not been read by ${new:0:7}: $(bank "$golden" "$group" "${new:0:7}")"
    echo "quality gate, $group: $before (released) against $after"
    uv run --locked --directory "$golden" golden compare "$before" "$after" --engines "$(engines_of "$group")" \
      --suites "$suites" || die "${new:0:7} is not shown to read as well as ${last:0:7}, see above"
  done
}

main() {
  local version="${1:-}" server="${2:-}" remote=origin new newest passed
  [[ $# -le 2 && "$version" =~ ^v[0-9]+\.[0-9]+\.[0-9]+$ ]] || die "$usage"
  cd "$ROOT"
  # git 會用 PGP 金鑰簽章或根本不簽，伺服器會拒絕該 tag；已推送的 tag 則永遠留著
  [ "$(git config gpg.format)" = ssh ] && [ -n "$(git config user.signingKey)" ] ||
    die "no key to sign with: git config gpg.format ssh && git config user.signingKey ~/.ssh/aigw_release"

  # 由 remote 決定 main 與各版本是什麼，不論這裡簽出的是什麼
  git fetch --quiet --no-tags --prune "$remote" "+refs/heads/main:refs/remotes/$remote/main" '+refs/tags/v*:refs/releases/v*'
  new="$(git rev-parse "refs/remotes/$remote/main")"
  newest="$(git for-each-ref --sort=version:refname --format='%(refname:lstrip=2)' refs/releases |
    { grep -xE 'v[0-9]+\.[0-9]+\.[0-9]+' || true; } | tail -n 1)"
  if [ -n "$newest" ]; then
    [ "$(printf '%s\n' "$newest" "$version" | sort -V | tail -n 1)" = "$version" ] && [ "$newest" != "$version" ] ||
      die "$version is not above $newest, the newest release"
    [ "$(git rev-parse "refs/releases/$newest^{commit}")" != "$new" ] || die "main has nothing new since $newest"
  fi

  # 伺服器會再問一次；這裡也問，因為 tag 收不回來。15368 是 GitHub Actions。
  passed="$(gh api "repos/{owner}/{repo}/commits/$new/check-runs?check_name=ci&app_id=15368&filter=latest" \
    --jq '[.check_runs[].conclusion] | length > 0 and all(. == "success")')" || die "cannot read the CI result from GitHub"
  [ "$passed" = true ] || die "CI has not passed for ${new:0:7}, the newest commit of main (still running, failed or never ran)"

  [ -z "$newest" ] || quality_gate "$newest" "$new"

  echo "$version, commit ${new:0:7}. New since ${newest:-the first commit}:"
  git --no-pager log -n 30 --oneline --first-parent "${newest:+refs/releases/$newest..}$new"
  git tag -s -m "$version" "$version" "$new"
  git push --quiet "$remote" "refs/tags/$version" || {
    git tag -d "$version" >/dev/null
    die "the tag was not pushed"
  }
  echo "released $version"
  if [ -z "$server" ]; then
    echo "The server's update job deploys it at 04:30."
    return
  fi
  echo "deploying on $server; the services stop for a few minutes ..."
  ssh "$server" bash -s <<<"$DEPLOY"
}

main "$@"
exit
