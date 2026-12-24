"""다나와가 접속을 막은 날: 스펙 수집은 초반에 멈추고 파일을 건드리지 않으며, 실패를 실패로 알린다 (2026-12-24)."""

import csv
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from danawa_crawler import component_specs, keyboard_specs, laptop_specs, monitor_specs, tv_specs
from danawa_crawler.daily_watchdog import pick_retry
from danawa_crawler.spec_run import STOP_AFTER

KST = timezone(timedelta(hours=9))
NOW = datetime(2026, 12, 24, 15, 0, tzinfo=KST)
CRAWLERS = [
    (monitor_specs, monitor_specs.crawl_monitor_specs),
    (tv_specs, tv_specs.crawl_tv_specs),
    (keyboard_specs, keyboard_specs.crawl_keyboard_specs),
    (laptop_specs, laptop_specs.crawl_laptop_specs),
]


def write_input(path: Path, count: int) -> None:
    with path.open("w", encoding="utf-8-sig", newline="") as file:
        writer = csv.writer(file)
        writer.writerow(["product_code", "product_name"])
        writer.writerows([[str(i), f"상품 {i}"] for i in range(1, count + 1)])


def run(minutes_ago: int, conclusion: str = "failure") -> dict:
    stamp = (NOW - timedelta(minutes=minutes_ago)).astimezone(timezone.utc).isoformat()
    return {"status": "completed", "conclusion": conclusion, "createdAt": stamp, "updatedAt": stamp}


class BlockedSpecCrawlTests(unittest.TestCase):
    def crawl(self, module, crawl, count, ok_codes=()):
        asked = []

        def fake(item, collected_at, timeout, retries):
            asked.append(item.product_code)
            status = "ok" if item.product_code in ok_codes else "error"
            return module.empty_row(item, collected_at, status, "" if status == "ok" else "HTTP Error 403")

        with tempfile.TemporaryDirectory() as tmp:
            source, output = Path(tmp) / "in.csv", Path(tmp) / "out.csv"
            write_input(source, count)
            output.write_bytes(b"before")
            patches = [mock.patch.object(module, "fetch_one", fake)]
            if module is monitor_specs:
                patches.append(mock.patch.object(module, "display_tech_by_code", lambda timeout: {}))
            for patch in patches:
                patch.start()
                self.addCleanup(patch.stop)
            result = crawl(source, output, 4, 1, 0, None)
            for patch in patches:
                patch.stop()
            return result, asked, output.read_bytes()

    def test_stops_early_and_leaves_the_file_untouched(self):
        for module, crawl in CRAWLERS:
            with self.subTest(module.__name__):
                result, asked, content = self.crawl(module, crawl, STOP_AFTER * 5)
                self.assertEqual((STOP_AFTER * 5, STOP_AFTER * 5), result)
                self.assertEqual(STOP_AFTER, len(asked))
                self.assertEqual(b"before", content)

    def test_small_list_that_fails_completely_leaves_the_file_untouched(self):
        for module, crawl in CRAWLERS:
            with self.subTest(module.__name__):
                result, _, content = self.crawl(module, crawl, 3)
                self.assertEqual((3, 3), result)
                self.assertEqual(b"before", content)

    def test_one_success_keeps_the_crawl_going(self):
        for module, crawl in CRAWLERS:
            with self.subTest(module.__name__):
                count = STOP_AFTER * 3
                result, asked, content = self.crawl(module, crawl, count, ok_codes={"1"})
                self.assertEqual((count, count - 1), result)
                self.assertEqual(count, len(asked))
                self.assertNotEqual(b"before", content)


class ComponentSpecExitCodeTests(unittest.TestCase):
    def exit_code(self, total, errors):
        with mock.patch.object(component_specs, "crawl_component_specs", lambda **kwargs: (total, errors)):
            return component_specs.main(["--category", "gpu", "--fail-on-error", "--max-error-share", "0.05"])

    def test_blocked_is_a_failure(self):
        self.assertEqual(2, self.exit_code(100, 100))

    def test_a_few_failures_are_tolerated(self):
        self.assertEqual(0, self.exit_code(100, 5))


class BlockedWatchdogTests(unittest.TestCase):
    def runs(self, **others):
        # 모니터 가격은 오늘 두 번 실패, 다른 수집은 하루 몫을 다 씀
        return {"update-danawa-prices.yml": [run(300), run(100)], **others}

    def test_retries_stop_after_two_runs_while_everything_fails(self):
        self.assertIsNone(pick_retry(self.runs(**{"update-tv-prices.yml": [run(m) for m in (290, 200, 90)]}), NOW))

    def test_recent_success_of_another_crawl_keeps_the_normal_limit(self):
        runs = self.runs(**{"update-tv-prices.yml": [run(290), run(200), run(60, "success")]})
        self.assertEqual("update-danawa-prices.yml", pick_retry(runs, NOW))

    def test_a_few_failures_are_not_a_block(self):
        self.assertEqual("update-danawa-prices.yml", pick_retry(self.runs(), NOW))

    def test_a_crawl_that_ran_once_still_gets_its_second_try(self):
        runs = self.runs(**{"update-tv-prices.yml": [run(290), run(200)], "update-laptop-prices.yml": [run(90)]})
        self.assertEqual("update-laptop-prices.yml", pick_retry(runs, NOW))


if __name__ == "__main__":
    unittest.main()
