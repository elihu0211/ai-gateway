"""賣方登記名：建表、查詢與更新工作的排程語意。資料是虛構的。"""
import fcntl
import pathlib
import sys
import tempfile
import unittest
import zipfile

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "lib"))

from aigw import registry  # noqa: E402

HEADER = "營業地址,統一編號,總機構統一編號,營業人名稱\n"


def source(*rows, header=HEADER):
    def fetch(target, newer_than, config):
        with zipfile.ZipFile(target, "w") as packed:
            packed.writestr("BGMOPEN1.csv", "\ufeff" + header + "31-DEC-26,,,\n"
                            + "".join(f"虛構路,{tax_id},,{name}\n" for tax_id, name in rows))
        return True

    return fetch


class Registry(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.database = pathlib.Path(folder.name) / "registry.db"

    def update(self, fetch):
        return registry.update(self.database, fetch, {**registry.settings(), "REGISTRY_MIN_ROWS": "1"})

    def name(self, tax_id="04595257"):
        found = registry.name_of(tax_id, self.database)
        return found and found["value"]

    def test_a_downloaded_set_answers_by_tax_id(self):
        self.assertIsNone(self.name())  # 還沒有資料檔
        self.assertEqual(self.update(source(("04595257", "虛構商業股份有限公司"))), "updated: 1 rows")
        self.assertEqual(self.name(), "虛構商業股份有限公司")
        self.assertIsNone(self.name("23189032"))

    def test_an_unchanged_source_changes_nothing(self):
        self.update(source(("04595257", "虛構商行")))
        before = self.database.stat().st_mtime_ns
        self.assertEqual(self.update(lambda target, newer_than, config: False), "unchanged")
        self.assertEqual(self.database.stat().st_mtime_ns, before)

    def test_a_bad_download_keeps_the_previous_file(self):
        self.update(source(*[(f"{at:08d}", "虛構商行") for at in range(20)], ("04595257", "虛構商行")))
        for broken in (source(("04595257", "別家")), source(("04595257", "別家"), header="a,b,c,d\n")):
            with self.assertRaises(ValueError):
                self.update(broken)
            self.assertEqual(self.name(), "虛構商行")
        self.assertTrue(self.database.with_suffix(".failed").exists())
        self.assertFalse(self.database.with_suffix(".tmp").exists())
        self.assertFalse(self.database.with_suffix(".zip").exists())

    def test_the_versioned_file_names_everything_the_job_needs(self):
        config = registry.settings()
        self.assertTrue(config["REGISTRY_URL"].startswith("https://"))
        for name in ("MIN_ROWS", "KEEP_PERCENT", "RETRIES", "ATTEMPT_SECONDS", "TOTAL_SECONDS", "STALE_DAYS"):
            self.assertGreater(int(config[f"REGISTRY_{name}"]), 0, name)

    def test_runs_do_not_overlap(self):
        with open(self.database.with_suffix(".lock"), "w") as held:
            fcntl.flock(held, fcntl.LOCK_EX)
            self.assertTrue(self.update(source(("04595257", "虛構商行"))).startswith("skipped"))


if __name__ == "__main__":
    unittest.main()
