#!/bin/bash
# 把測試主機需要的東西打包成單一檔案：main（有 origin 的就用 origin 的）與本分支的 git bundle，以及測試頁。
# 測試頁不進 git。請先 commit：bundle 只包含 commit。
# 用法：services/ocr/comparison/make_kit.sh PAGES_DIR OUT.tar      PAGES_DIR 內含 pages/ 與 pages80/
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
root="$(cd "$here/../../.." && pwd)"
[ $# = 2 ] || { echo "usage: make_kit.sh PAGES_DIR OUT.tar" >&2; exit 2; }
pages="$1" out="$2"
for file in pages/gt.json pages80/truth.json; do
  [ -f "$pages/$file" ] || { echo "error: no $pages/$file" >&2; exit 1; }
done
[ -z "$(git -C "$root" status --porcelain)" ] || { echo "error: commit your changes first" >&2; exit 1; }
branch="$(git -C "$root" symbolic-ref --short HEAD)"

stage="$(mktemp -d)"
trap 'rm -rf "$stage"' EXIT
main=refs/remotes/origin/main
git -C "$root" rev-parse -q --verify "$main" >/dev/null || main=refs/heads/main
# 透過另建的 repository，讓 origin 的 main 能使用 clone 時會尋找的名稱
git init -q --bare "$stage/repo"
git -C "$stage/repo" fetch -q "$root" "$main:refs/heads/main" "refs/heads/$branch:refs/heads/$branch"
git -C "$stage/repo" bundle create -q "$stage/repo.bundle" refs/heads/main "refs/heads/$branch"
# 不含 AppleDouble 檔案或延伸屬性：封存檔只放測試頁，不帶任何關於這台 Mac 的資訊
COPYFILE_DISABLE=1 tar --no-xattrs --uid 0 --gid 0 --uname "" --gname "" -czf "$stage/pages.tar.gz" \
  -C "$pages" --exclude .DS_Store pages pages80
cp "$here/start.sh" "$stage/start.sh"
echo "$branch" >"$stage/branch"
COPYFILE_DISABLE=1 tar --no-xattrs --uid 0 --gid 0 --uname "" --gname "" -cf "$out" \
  -C "$stage" repo.bundle pages.tar.gz start.sh branch
shasum -a 256 "$out"
