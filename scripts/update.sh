#!/bin/bash
# 以 git 為唯一事實來源部署：拉取 CI 通過的 commit、備份、套用、檢查，失敗時回復。
# 用法：scripts/update.sh             由人在伺服器上執行：allowed_signers 指明誰可簽版本時取最新的已簽章版本，
#                                      否則取分支最新 commit
#       scripts/update.sh --release   最新的版本 tag（v1.2.3），且須由受信任者簽章；
#                                      `update` launchd job 執行的就是它（settings.env 中的 AUTO_UPDATE）
#       scripts/update.sh --main      分支最新的 commit，不論是否簽章：越過版本的品質關卡
source "$(dirname "$0")/env.sh"

# 誰可簽版本，採 ssh-keygen 的 allowed signers 格式。清單不放進 repository：放進去的話，任何能推送的人都能把自己加進去。
SIGNERS="$(dirname "$SETTINGS_FILE")/allowed_signers"
RESULT="$ROOT/var/release-result"   # 上一次 --release 執行的結果；service.sh status 會顯示
# 已啟動但尚未成功的版本："applying <tag> <id of the tag> <commit before it>" 直到確認伺服器恢復正常，之後為 "failed
# <tag> <id of the tag>"
ATTEMPT="$ROOT/var/release-attempt"

tag=""
# 在執行結果另有說明前一律視為失敗：被訊號中止時，EXIT trap 中的 $? 仍可能是 0
verdict=failed
outcome="stopped, see $LOG_DIR/update.log"
say() { # 順利完成的執行如何結束
  verdict=ok
  outcome="$*"
  echo "$*"
}
die() {
  outcome="$*"
  echo "error: $*" >&2
  exit 1
}
report() { echo "$1 $(date '+%F %T') ${tag:+$tag: }$outcome" >"$RESULT"; }

remote_name() { git config "branch.$(git symbolic-ref --short HEAD).remote"; }

# 只部署 `ci` job 在 GitHub Actions 上通過的 commit（.github/workflows/ci.yml）。
# repository 是公開的，查詢不需要 token。REQUIRE_CI=false 可略過此查詢。
verified() { # <commit>
  [ "$REQUIRE_CI" = true ] || return 0
  local remote url slug runs
  remote="$(remote_name)"
  url="$(git config "remote.$remote.url")"
  case "$url" in
  https://github.com/* | git@github.com:* | ssh://git@github.com/*) ;;
  *) die "$remote is not on GitHub, so its CI result cannot be checked; REQUIRE_CI=false in settings.env skips the check" ;;
  esac
  slug="${url#*github.com[:/]}"
  slug="${slug%.git}"
  # app 15368 是 GitHub Actions：其他 app 的同名檢查不算數
  runs="$(curl -sfL -m 20 -H 'Accept: application/vnd.github+json' \
    "https://api.github.com/repos/$slug/commits/$1/check-runs?check_name=ci&app_id=15368&filter=latest")" ||
    die "cannot read the CI result of ${1:0:7} from GitHub; try again later"
  printf '%s' "$runs" | python3 -c '
import json, sys
results = [run["conclusion"] for run in json.load(sys.stdin)["check_runs"]]
sys.exit(0 if results and all(result == "success" for result in results) else 1)' ||
    die "CI has not passed for ${1:0:7} (still running, failed or never ran): https://github.com/$slug/commits"
}

# 把 `tag` 與 `new` 設為最新版本；沒有可部署的內容時結束本次執行。
pick_release() { # <deployed commit>
  local ref state="" attempted="" id="" before=""
  if [ -f "$ATTEMPT" ]; then
    read -r state attempted id before <"$ATTEMPT" || true
    # 目前執行中的版本從未被檢查過，所以不是可回復的版本：也不再嘗試其他版本。
    [ "$state" = failed ] ||
      die "the update to ${attempted:-a release} was cut off, or going back failed, and nothing has checked the server since${before:+ (the version before it: ${before:0:7})}. Finish by hand: scripts/setup.sh && scripts/service.sh install && scripts/healthcheck.sh && rm var/release-attempt"
  fi
  # remote 版本 tag 的鏡像，與本 checkout 自己的 tag 分開：那邊移動或刪除的 tag 這裡也跟著移動或刪除，在這裡建立的不算數。
  git fetch --quiet --no-tags --prune "$(remote_name)" '+refs/tags/v*:refs/releases/v*'
  git fetch --quiet --no-tags
  tag="$(git for-each-ref --sort=version:refname --format='%(refname:lstrip=2)' refs/releases |
    { grep -xE 'v[0-9]+\.[0-9]+\.[0-9]+' || true; } | tail -n 1)"
  if [ -z "$tag" ]; then
    say "no release yet"
    exit 0
  fi
  ref="refs/releases/$tag"

  # 簽章先查，讓未簽章的 tag 即使不會造成任何改變也會被回報。
  [ -s "$SIGNERS" ] || die "nobody is trusted to sign releases: $SIGNERS is missing or empty"
  # 只接受 SSH 簽章：git 也會接受本使用者 keyring 中任何金鑰的 PGP 簽章。
  git -c gpg.program=false -c gpg.x509.program=false -c gpg.ssh.allowedSignersFile="$SIGNERS" verify-tag "$ref" ||
    die "not signed by anyone in $SIGNERS"
  # 已簽章的 tag 可以用另一個名稱再推一次；簽章涵蓋的是 tag 內部的名稱。
  [ "$(git for-each-ref --format='%(tag)' "$ref")" = "$tag" ] || die "the signature belongs to a tag of another name"
  new="$(git rev-parse --verify "$ref^{commit}")"

  [ "$(git rev-parse "$ref")" != "$id" ] ||
    die "it failed before and is not tried again, see $LOG_DIR/update.log. Release a newer version, or remove var/release-attempt to retry"
  if git merge-base --is-ancestor "$new" "$1"; then
    say "already up to date (${1:0:7})"
    exit 0
  fi
  git merge-base --is-ancestor "$1" "$new" || die "${new:0:7} does not descend from the deployed ${1:0:7}"
  # pull request 上的 `ci` 只做 lint。落到分支本身的 commit 才跑全部：即它的 first parent。
  [ -n "$(git rev-list --first-parent '@{upstream}' | grep -x "$new")" ] ||
    die "${new:0:7} did not land on $(git rev-parse --abbrev-ref '@{upstream}') itself, so CI has not run all its jobs for it"
  echo "newest release: $tag (${new:0:7})"
}

# 9>&-：其中某個程序若在背景留下程序，不可讓它繼續持有鎖
apply() {
  "$ROOT/scripts/setup.sh" 9>&- &&
    UPDATE_RUNNING=yes "$ROOT/scripts/service.sh" install 9>&- &&
    "$ROOT/scripts/healthcheck.sh" 9>&-
}

# 包在函式裡：bash 執行前會整段讀完，因此拉下本檔新版本是安全的
main() {
  local release=""
  case "$*" in
  # 知道誰簽版本的伺服器只接受已簽章者，讓手動執行的更新無法繞過
  "") [ ! -s "$SIGNERS" ] || release=yes ;;
  --release) release=yes ;;
  --main) ;;
  *) die "usage: scripts/update.sh [--release | --main]" ;;
  esac
  cd "$ROOT"
  take_lock
  if [ -n "$release" ]; then
    trap 'report "$verdict"' EXIT
    echo "== $(date '+%F %T')"
  fi
  [ -z "$(git status --porcelain)" ] ||
    die "the checkout has local changes. Put machine settings in settings.env and commit everything else"
  # 最先做：下面會讀 REQUIRE_CI，而 install 要到更新套用後才會拒絕錯誤設定
  check_settings
  # false 是給已親自看過的人用的；排程執行沒有人在看
  [ -z "$release" ] || REQUIRE_CI=true
  local old new
  old="$(git rev-parse HEAD)"
  if [ -n "$release" ]; then
    pick_release "$old"
  else
    git fetch --quiet
    new="$(git rev-parse '@{upstream}')"
  fi
  if [ "$old" = "$new" ]; then
    echo "already up to date (${old:0:7})"
    return
  fi
  git merge-base --is-ancestor "$old" "$new" || die "local and remote histories diverged; resolve by hand"
  verified "$new"

  echo "applying:"
  git --no-pager log --oneline "$old..$new"
  "$ROOT/scripts/backup.sh" || die "no backup, so nothing was changed"
  if [ -n "$release" ]; then
    # 在任何東西改變前先寫下，讓斷電也留下痕跡
    echo "applying $tag $(git rev-parse "refs/releases/$tag") $old" >"$ATTEMPT"
    outcome="being applied"
    report unfinished
  fi
  if ! git merge --ff-only --quiet "$new"; then
    [ -z "$release" ] || rm -f "$ATTEMPT"
    die "git could not switch to ${new:0:7}, so it was not applied"
  fi
  if apply; then
    rm -f "$ATTEMPT" "$RESULT"
    say "updated to ${new:0:7}"
    return
  fi
  echo "apply failed, rolling back to ${old:0:7}" >&2
  git reset --quiet --keep "$old"
  apply || die "still unhealthy after rolling back, see $LOG_DIR"
  [ -z "$release" ] || echo "failed $tag $(git rev-parse "refs/releases/$tag")" >"$ATTEMPT"
  die "rolled back to ${old:0:7}. If the new version migrated tables, restore the backup made above"
}

main "$@"
exit
