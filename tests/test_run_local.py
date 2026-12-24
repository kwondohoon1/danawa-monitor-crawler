"""이 PC 수집(scripts/run_local.py)의 순서·중단·하루 한 번 규칙과 스펙 --only-missing."""

import csv
import importlib.util
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

from danawa_crawler import tv_specs

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("run_local", ROOT / "scripts" / "run_local.py")
run_local = importlib.util.module_from_spec(spec)
sys.modules["run_local"] = run_local
spec.loader.exec_module(run_local)


class CollectTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.done = Path(tmp.name) / "done.json"
        self.jobs = [run_local.Job(name, "", [], []) for name in "abcd"]

    def collect(self, bad=(), day="2026-12-24", failures=0):
        ran = []

        def runner(job):
            ran.append(job.name)
            return job.name not in bad

        return run_local.collect(self.jobs, self.done, day, runner, failures), ran

    def test_done_jobs_run_once_a_day(self):
        self.assertEqual(([], list("abcd")), self.collect())
        self.assertEqual(([], []), self.collect())
        self.assertEqual(([], list("abcd")), self.collect(day="2026-12-25"))

    def test_failed_job_is_retried_next_time(self):
        self.assertEqual((["b"], list("abcd")), self.collect(bad="b"))
        self.assertEqual(([], ["b"]), self.collect())

    def test_stops_after_two_failures_in_a_row(self):
        self.assertEqual((["a", "b", "(stopped)"], ["a", "b"]), self.collect(bad="abcd"))

    def test_failed_parts_prices_count_towards_the_stop(self):
        self.assertEqual((["a", "(stopped)"], ["a"]), self.collect(bad="abcd", failures=1))


class JobTests(unittest.TestCase):
    def test_every_script_exists_and_specs_refresh_once_a_week(self):
        full = {}
        for weekday in range(7):
            for job in [run_local.hourly_job(datetime(2026, 12, 24, 15)), *run_local.daily_jobs(weekday)]:
                for step in job.steps + job.optional:
                    for command in step.python:
                        self.assertTrue((ROOT / command[0]).exists(), command[0])
                if job.name.endswith("-specs"):
                    step = job.steps[0]
                    self.assertEqual("-only-missing" in step.go, "--only-missing" in step.python[0])
                    if "-only-missing" not in step.go:
                        full.setdefault(job.name, []).append(weekday)
        self.assertEqual({"monitor-specs": [0], "tv-specs": [1], "keyboard-specs": [2], "laptop-specs": [3],
                          "component-specs": [4]}, full)


class FallbackTests(unittest.TestCase):
    """Go 가 고장 나면 파이썬이 이어받고, 다나와가 막으면(3) 이어받지 않는다."""

    def run_job(self, codes, optional=False, built=True):
        ran = []

        def fake_run(command):
            name = "go" if command[0] == str(run_local.CRAWLER) else "py" if command[0] == sys.executable else command[1]
            ran.append(name)
            return codes.get(name, 0)

        step = run_local.Step(["prices", "tv"], [["a.py"], ["b.py"]])
        job = run_local.Job("tv", "", [step], [], [step] if optional else [])
        with mock.patch.object(run_local, "run", fake_run), mock.patch.object(run_local, "build_crawler", lambda: built), \
                mock.patch.object(run_local, "commit_and_push", lambda job: ran.append("commit") or True):
            try:
                return run_local.run_job(job), ran
            except run_local.Blocked:
                return "blocked", ran

    def test_go_success_never_runs_python(self):
        self.assertEqual((True, ["go", "commit"]), self.run_job({}))

    def test_broken_go_falls_back_to_python(self):
        for code in (1, 2, 0xC0000005):
            self.assertEqual((True, ["go", "checkout", "py", "py", "commit"]), self.run_job({"go": code}))
        self.assertEqual((True, ["checkout", "py", "py", "commit"]), self.run_job({}, built=False))

    def test_both_failing_is_a_failure(self):
        self.assertEqual((False, ["go", "checkout", "py", "checkout"]), self.run_job({"go": 1, "py": 1}))

    def test_refused_by_danawa_does_not_switch_to_python(self):
        self.assertEqual(("blocked", ["go", "checkout"]), self.run_job({"go": run_local.BLOCKED}))

    def test_refusal_ends_the_whole_run(self):
        ran = []

        def runner(job):
            ran.append(job.name)
            raise run_local.Blocked

        with tempfile.TemporaryDirectory() as tmp:
            jobs = [run_local.Job(name, "", [], []) for name in "ab"]
            self.assertEqual(["a (blocked)"], run_local.collect(jobs, Path(tmp) / "done.json", "day", runner))
        self.assertEqual(["a"], ran)


class OnlyMissingTests(unittest.TestCase):
    def crawl(self, result):
        asked = []

        def fake(item, collected_at, timeout, retries):
            asked.append(item.product_code)
            return tv_specs.empty_row(item, collected_at, result)

        with tempfile.TemporaryDirectory() as tmp:
            source, output = Path(tmp) / "in.csv", Path(tmp) / "out.csv"
            with source.open("w", encoding="utf-8-sig", newline="") as file:
                csv.writer(file).writerows([["product_code", "product_name"], ["1", "새 이름"], ["2", "실패했던"], ["3", "신상품"]])
            items = tv_specs.load_tv_inputs(source)
            tv_specs.write_csv(output, [{**tv_specs.empty_row(items[0], "old", "ok"), "product_name": "옛 이름", "resolution": "4K"},
                                        tv_specs.empty_row(items[1], "old", "error")])
            with mock.patch.object(tv_specs, "fetch_one", fake):
                counts = tv_specs.crawl_tv_specs(source, output, 2, 1, 0, None, only_missing=True)
            with output.open(encoding="utf-8-sig", newline="") as file:
                return counts, sorted(asked), list(csv.DictReader(file))

    def test_known_products_are_not_requested_again(self):
        counts, asked, rows = self.crawl("ok")
        self.assertEqual(((3, 0), ["2", "3"]), (counts, asked))
        self.assertEqual(("1", "새 이름", "4K", "old"), tuple(rows[0][k] for k in ("product_code", "product_name", "resolution", "collected_at")))
        self.assertEqual(["ok"] * 3, [row["fetch_status"] for row in rows])

    def test_a_few_failing_new_products_are_not_a_block(self):
        counts, _, rows = self.crawl("error")
        self.assertEqual((3, 2), counts)
        self.assertEqual(["ok", "error", "error"], [row["fetch_status"] for row in rows])


if __name__ == "__main__":
    unittest.main()
