"""scripts/monitor.sh: what counts as a failure and what the heartbeat is told.

A checkout of its own with stand-ins for the health check, curl and the Keychain.
"""
import fcntl
import os
import time
import unittest

from test_scripts import ROOT, Scripts

URL = "https://heartbeat.example/ping/invented"
# the heartbeat's address and the key of the call through the gateway come on stdin
CURL = """#!/bin/bash
case "$*" in
*/v1/ocr) echo "args: $*" >>"$HOME/curl.log"; cat >>"$HOME/key"; [ -z "${REFUSED:-}" ] ;;
*"-K -"*) echo "args: $*" >>"$HOME/curl.log"; cat >>"$HOME/sent" ;;
*) printf '{"status": "ok", "inference": "%s"}' "${INFERENCE:-running}" ;;
esac
"""


class Monitor(Scripts):
    def setUp(self):
        super().setUp()
        for name in ("scripts/env.sh", "scripts/monitor.sh", "config/defaults.env"):
            self.write(name, (ROOT / name).read_text())
        self.write("scripts/healthcheck.sh", '#!/bin/bash\n[ "$HEALTH_TRIES" = 1 ] && [ -z "${UNHEALTHY:-}" ]\n')
        self.write("services/ocr/service.env", "PORT=1\n")
        self.write("gateway/.venv/bin/curl", CURL)
        self.write("gateway/.venv/bin/security", """#!/bin/bash
case "$*" in
*HEARTBEAT_URL*) value="$STORED" ;;
*MONITOR_API_KEY*) value="${MONITOR_KEY:-}" ;;
esac
[ -n "$value" ] && echo "$value"
""")
        self.backup = self.write("backups/litellm-20260101-033000.dump", "x")
        self.env.update(BACKUP_DIR=str(self.backup.parent), MONITOR_MIN_FREE_GB="0", STORED=URL)

    def write(self, name, text):
        path = self.tmp / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        path.chmod(0o755)
        return path

    def monitor(self, **extra):
        (self.tmp / "sent").unlink(missing_ok=True)
        code, output = self.run_script(self.tmp / "scripts/monitor.sh", **extra)
        sent = (self.tmp / "sent").read_text() if (self.tmp / "sent").exists() else ""
        return code, sent, output

    def test_all_well_is_reported_without_the_address_being_an_argument(self):
        code, sent, output = self.monitor()
        self.assertEqual((code, sent), (0, f'url = "{URL}"\n'), output)
        self.assertNotIn("invented", (self.tmp / "curl.log").read_text() + output)

    def test_each_failed_check_is_reported_and_named(self):
        old = time.time() - 27 * 3600
        for said, extra in (("the health check", {"UNHEALTHY": "1"}),
                            ("GPU inference process", {"INFERENCE": "down"}),
                            ("of disk left", {"MONITOR_MIN_FREE_GB": "99999999"}),
                            ("no database backup", {"BACKUP_DIR": str(self.tmp / "none")})):
            with self.subTest(said):
                code, sent, output = self.monitor(**extra)
                self.assertEqual((code, sent), (1, f'url = "{URL}/fail"\n'), output)
                self.assertEqual(output.count("failed:"), 1, output)
                self.assertIn(said, output)
        os.utime(self.backup, (old, old))
        self.assertIn("no database backup", self.monitor()[2])

    def test_the_last_automatic_update_counts_only_where_updates_are_automatic(self):
        for result, fails in (("ok 2026-01-01 v1.0.0: updated", False), ("failed 2026-01-01 v1.0.0: rolled back", True),
                              ("unfinished 2026-01-01 v1.0.0: being applied", True)):
            with self.subTest(result):
                self.write("var/release-result", result + "\n")
                self.assertEqual(self.monitor(AUTO_UPDATE="true")[0], int(fails))
                self.assertEqual(self.monitor()[0], 0)

    def test_calls_through_the_gateway_with_a_key_of_its_own_when_it_has_one(self):
        self.monitor()
        self.assertFalse((self.tmp / "key").exists())
        code, sent, output = self.monitor(MONITOR_KEY="sk-invented")
        self.assertEqual((code, (self.tmp / "key").read_text()), (0, 'header = "Authorization: Bearer sk-invented"\n'), output)
        self.assertNotIn("sk-invented", (self.tmp / "curl.log").read_text() + output)
        code, sent, output = self.monitor(MONITOR_KEY="sk-invented", REFUSED="1")
        self.assertEqual((code, sent), (1, f'url = "{URL}/fail"\n'), output)
        self.assertIn("through the gateway", output)

    def test_without_an_address_the_checks_still_run(self):
        code, sent, output = self.monitor(STORED="", UNHEALTHY="1")
        self.assertEqual((code, sent), (1, ""), output)
        self.assertIn("HEARTBEAT_URL", output)

    def test_says_nothing_while_an_update_holds_the_lock(self):
        with self.write("var/update.lock", "").open() as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            self.assertEqual(self.monitor(UNHEALTHY="1"), (0, "", ""))

    def test_the_job_is_installed_once_there_is_an_address_to_report_to(self):
        self.write("scripts/service.sh", (ROOT / "scripts/service.sh").read_text())
        self.write("gateway/.venv/bin/litellm", "#!/bin/bash\n")
        self.write("gateway/.venv/bin/python", "#!/bin/bash\n")  # stands for the check of the settings
        self.write("gateway/.venv/bin/launchctl", '#!/bin/bash\n[ "$1" != print ]\n')
        plist = self.tmp / "agents/local.macos-ai-gateway.monitor.plist"
        for stored, installed in ((URL, True), ("", False)):
            with self.subTest(installed=installed):
                code, output = self.run_script(self.tmp / "scripts/service.sh", "install", STORED=stored)
                self.assertEqual((code, plist.exists()), (0, installed), output)
                if installed:
                    self.assertIn("<key>StartInterval</key><integer>900</integer>", plist.read_text())
                    self.assertNotIn("KeepAlive", plist.read_text())


if __name__ == "__main__":
    unittest.main()
