#!/bin/bash
# Release the newest commit of main: sign a version tag, push it and, with a server given, have it deployed now.
# Run by a person on the development machine that holds the signing key. Signing is the approval: the server
# deploys nothing on its own that this key has not signed (docs/en/operations.md).
# Usage: scripts/release.sh v1.2.3 [user@server]   without a server, its `update` job takes the release at 04:30
# A release that changes how pages are read or painted over first has to be no worse on the question bank (ocr-golden,
# a repository of its own beside this one, or GOLDEN_DIR) than the one before: docs/en/operations.md#quality-gate
source "$(dirname "$0")/env.sh"

usage="usage: scripts/release.sh v1.2.3 [user@server]"

# Read by bash on the server, which may run an older version of this repository: only what that has is used.
# launchd starts the job in the login session, where the keychain is open, so nothing asks for its password.
DEPLOY='
job="gui/$(id -u)/local.macos-ai-gateway.update"
script="$(launchctl print "$job" 2>/dev/null | grep -o "/.*/scripts/update\.sh")" || {
  echo "error: the update job is not installed on this server; set AUTO_UPDATE=true first" >&2
  exit 1
}
result="${script%/scripts/update.sh}/var/release-result"
before="$(cat "$result" 2>/dev/null)"
launchctl kickstart -p "$job" >/dev/null || exit 1 # -p: returns once it has a pid
while launchctl print "$job" | grep -q "^	pid = "; do sleep "${POLL:-3}"; done
now="$(cat "$result" 2>/dev/null)"
[ "$now" != "$before" ] || now="failed: the job ended without a result, see update.log on the server"
echo "$now"
case "$now" in "ok "*) ;; *) exit 1 ;; esac
'

# What can change a reading, by what it has to be measured with: the code and the locked dependencies of the model
# services, not their tests and texts, nor the parts of lib/ that never see a page
ENGINE_GROUPS="ocr redact vlm"
NOT_READING=(':(exclude)services/*/tests/*' ':(exclude)services/*/examples/*' ':(exclude)services/ocr/docs' ':(exclude)*.md'
  ':(exclude)lib/aigw/settings.py' ':(exclude)lib/aigw/queueing.py' ':(exclude)lib/aigw/errors.py')
paths_of() { # <group>: sets PATHS
  case "$1" in
  ocr) PATHS=(services/ocr lib) ;;
  redact) PATHS=(services/redact services/ocr lib) ;; # it reads pages through the OCR service
  vlm) PATHS=(services/mlx-ocr lib/aigw/images.py) ;;
  esac
  PATHS+=("${NOT_READING[@]}")
}
engines_of() {
  case "$1" in
  ocr) echo pp-ocr,hybrid-ocr ;;
  redact) echo pp-ocr ;; # as the reader of de-identification
  vlm) echo paddleocr-vl,uzhi-ocr ;;
  esac
}

# The suites of the bank a group is measured on: those with questions that are not held back (`test`), de-identification
# its own, the models without boxes those scored as a whole text. Prints them, or with a version what it lacks of them:
# a comparison by itself passes over what was never read, and a page that failed lowers the bar of the release before.
bank() { # <folder> <group> [version]
  python3 -I - "$@" "$(engines_of "$2")" <<'PY'
import json
import pathlib
import sys

root, group, engines = pathlib.Path(sys.argv[1]), sys.argv[2], sys.argv[-1].split(",")
wanted = {"ocr": {"lines", "text", "edit"}, "redact": {"values"}, "vlm": {"text"}}[group]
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
        with path.open(encoding="utf-8") as rows:  # the last answer for a picture counts
            last = {row["image"]: row for row in map(json.loads, filter(str.strip, rows))}
        return any("error" in row for row in last.values())

    print(" ".join(f"{suite}/{engine}" for suite in suites for engine in engines
                   if unread(root / "runs" / sys.argv[3] / suite / f"{engine}.jsonl")))
PY
}

# The name of a run in the bank that stands for `commit`: of a commit that reads the same, with all the group needs.
# A squash merge and a release that changed nothing here need no second measurement. Uses PATHS.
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
  golden="${GOLDEN_DIR:-$ROOT/../ocr-golden}"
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
  # git would sign with a PGP key, or not at all, and the server would refuse the tag; a pushed one stays for good
  [ "$(git config gpg.format)" = ssh ] && [ -n "$(git config user.signingKey)" ] ||
    die "no key to sign with: git config gpg.format ssh && git config user.signingKey ~/.ssh/aigw_release"

  # the remote decides what main and the releases are, whatever is checked out here
  git fetch --quiet --no-tags --prune "$remote" "+refs/heads/main:refs/remotes/$remote/main" '+refs/tags/v*:refs/releases/v*'
  new="$(git rev-parse "refs/remotes/$remote/main")"
  newest="$(git for-each-ref --sort=version:refname --format='%(refname:lstrip=2)' refs/releases |
    { grep -xE 'v[0-9]+\.[0-9]+\.[0-9]+' || true; } | tail -n 1)"
  if [ -n "$newest" ]; then
    [ "$(printf '%s\n' "$newest" "$version" | sort -V | tail -n 1)" = "$version" ] && [ "$newest" != "$version" ] ||
      die "$version is not above $newest, the newest release"
    [ "$(git rev-parse "refs/releases/$newest^{commit}")" != "$new" ] || die "main has nothing new since $newest"
  fi

  # The server asks again; asked here too, because a tag cannot be taken back. 15368 is GitHub Actions.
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
