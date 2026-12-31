#!/bin/bash
# What the `monitor` launchd job runs every MONITOR_MINUTES (docs/en/operations.md#alerts): is this server still doing
# its job? An external heartbeat is told only whether it is; which check failed is in monitor.log. The checks of the
# machine are not part of healthcheck.sh, whose failure makes update.sh roll back.
# Usage: scripts/monitor.sh    exit status 1 when a check failed
source "$(dirname "$0")/env.sh"

failed=0
fail() {
  echo "failed: $*" >&2
  failed=1
}

# Is an update, an install or a restart under way (take_lock in env.sh)? They stop the services, so nothing is said
# then: one that hangs stops the heartbeat, which the other end notices by itself.
busy() {
  mkdir -p "$ROOT/var"
  ! python3 -c 'import fcntl; fcntl.flock(9, fcntl.LOCK_EX | fcntl.LOCK_NB)' 9>>"$ROOT/var/update.lock" 2>/dev/null
}

! busy || exit 0
echo "== $(date '+%F %T')"

HEALTH_TRIES=1 "$ROOT/scripts/healthcheck.sh" || fail "the health check"

# the service stays up without it, reading on the CPU at a fraction of the speed
! curl -sf -m 5 "http://127.0.0.1:$(port_of ocr)/health" | grep -q '"inference": *"down"' ||
  fail "the GPU inference process is down"

# The way a caller comes, which the health check does not take: through the gateway, with a virtual key that may call
# apple-vision and nothing else. The key goes to curl on stdin too
if key="$(kc_get MONITOR_API_KEY 2>/dev/null)"; then
  printf 'header = "Authorization: Bearer %s"\n' "$key" | curl -sf -m 150 -K - -o /dev/null \
    -F model=apple-vision -F "file=@$ROOT/samples/hello.png" "$GATEWAY_URL/v1/ocr" ||
    fail "a call through the gateway with MONITOR_API_KEY"
fi

free_gb="$(df -Pk "$HOME" | awk 'NR == 2 { print int($4 / 1048576) }')"
[ "$free_gb" -ge "$MONITOR_MIN_FREE_GB" ] || fail "$free_gb GB of disk left, MONITOR_MIN_FREE_GB is $MONITOR_MIN_FREE_GB"

# daily at 03:30, so a day and two hours
[ -n "$(find "$BACKUP_DIR" -name 'litellm-*.dump' -mmin -1560 2>/dev/null)" ] ||
  fail "no database backup in the last 26 hours, see $LOG_DIR/backup.log"

# `unfinished` without the lock: the update was cut off
if [ "$AUTO_UPDATE" = true ]; then
  case "$(cat "$ROOT/var/release-result" 2>/dev/null || true)" in
  failed* | unfinished*) fail "the last automatic update did not succeed, see scripts/service.sh status" ;;
  esac
fi

# one that began during the checks
! busy || exit 0

# The address lets whoever has it report for this server, so it is a secret: in the Keychain, and given to curl on
# stdin, not as an argument that every process can read. `/fail` is how Healthchecks takes a failure.
if url="$(kc_get HEARTBEAT_URL 2>/dev/null)"; then
  [ "$failed" = 0 ] || url="${url%/}/fail"
  printf 'url = "%s"\n' "$url" | curl -sf -m 20 --retry 3 -o /dev/null -K - || echo "the heartbeat did not arrive" >&2
else
  echo "no HEARTBEAT_URL in the Keychain, so nobody is told (docs/en/operations.md)"
fi
[ "$failed" = 0 ] || exit 1
echo "all well"
