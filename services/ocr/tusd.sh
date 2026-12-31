#!/bin/bash
# tusd（MIT）：分段續傳的官方伺服器，固定版本與雜湊，放在 var/tusd/。fetch.sh 與 scripts/test.sh 呼叫。
source "$(dirname "$0")/../../scripts/env.sh"
cd "$ROOT"

version=v2.10.4
sum=6d9ca29fee6a4280f628567e50efbb49a1c466cd7fa8fbd9dc4e7bd929fd9f5e
[ "$(var/tusd/tusd -version 2>/dev/null | awk 'NR == 1 { print $2 }')" != "$version" ] || exit 0
mkdir -p var/tusd
echo "downloading tusd $version"
curl -fsSL --retry 5 -o var/tusd/tusd.zip "https://github.com/tus/tusd/releases/download/$version/tusd_darwin_arm64.zip"
echo "$sum  var/tusd/tusd.zip" | shasum -a 256 -c - >/dev/null || die "checksum mismatch: tusd"
unzip -oqj var/tusd/tusd.zip tusd_darwin_arm64/tusd LICENSE.txt -d var/tusd
rm var/tusd/tusd.zip
