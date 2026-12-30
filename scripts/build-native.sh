#!/bin/bash
# Compile the image operations of the OCR service (services/ocr/native) into the library its processes load. The
# service does not start without it, so a failure here is one of setup.sh too. Safe to repeat: a library that was
# built from the sources beside it stays.
# Usage: scripts/build-native.sh [--check]    --check builds tests/native_check.cpp with the operations and the
#        sanitizers, into var/, and prints its path
source "$(dirname "$0")/env.sh"
cd "$ROOT/services/ocr/native"

library="$ROOT/var/ocr-native.dylib"
# the same sum as source_id() in src/pipeline/native.py. The flags are part of it: -ffp-contract, for one, changes the
# last bit of some results
build_id="$(cat ./*.cpp ./*.h ./*.hpp ./compile_flags.txt | shasum -a 256 | cut -d' ' -f1)"
if [ $# = 0 ] && [ -f "$library" ] && grep -q "$build_id" "$library"; then exit; fi

# the Command Line Tools leave a clang++ behind that only asks to install them
xcrun --find clang++ >/dev/null 2>&1 || die "no C++ compiler: run xcode-select --install, then this again"
mkdir -p "$ROOT/var"
flags=(@compile_flags.txt "-DOCR_BUILD_ID=\"$build_id\"")

case "${1:-}" in
  "") ;;
  --check)
    clang++ -O1 -g -fsanitize=address,undefined -fno-sanitize-recover=all "${flags[@]}" ./*.cpp "$ROOT/tests/native_check.cpp" -o "$ROOT/var/ocr-native-check"
    echo "$ROOT/var/ocr-native-check"
    exit
    ;;
  *) die "usage: scripts/build-native.sh [--check]" ;;
esac

echo "== building the image operations (${library#"$ROOT/"})"
# into place in one step: a process that starts meanwhile finds the old library or the new one, never half of one
clang++ -O3 -shared -fPIC "${flags[@]}" ./*.cpp -o "$library.new"
mv "$library.new" "$library"
