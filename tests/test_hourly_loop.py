"""수집이 다음 정각을 넘겨 끝나면 그 시간 몫을 바로 수집하는지 (2026-11-20 17시 몫이 18:00을 넘겨 18시가 빠졌음)."""

import importlib.util
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "run_hourly_component_prices.py"
KST = timezone(timedelta(hours=9))


def load_script():
    spec = importlib.util.spec_from_file_location("run_hourly_component_prices_loop", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class HourlyLoopTests(unittest.TestCase):
    def test_hour_that_started_during_a_long_collection_is_collected(self):
        module = load_script()
        clock = [datetime(2026, 11, 20, 17, 55, tzinfo=KST)]
        collected = []

        def fake_collect(day, hour, categories, use_git):
            collected.append(hour)
            clock[0] += timedelta(minutes=6)   # 17:55 시작 -> 18:01 끝

        with mock.patch.object(module, "now_kst", lambda: clock[0]), \
                mock.patch.object(module, "slot_done", lambda *args, **kwargs: False), \
                mock.patch.object(module, "collect", fake_collect), \
                mock.patch.object(module.time, "sleep"), \
                mock.patch.object(sys, "argv", ["run_hourly_component_prices.py", "--no-git"]):
            self.assertEqual(module.main(), 0)
        self.assertEqual(collected, [17, 18])

    def test_failed_collection_makes_the_run_fail_but_still_hands_over(self):
        # 2026-11-24~ 목록 수집이 매번 실패했는데 작업은 '성공'으로 끝나 1주일 동안 몰랐다
        module = load_script()
        clock = [datetime(2026, 11, 30, 17, 0, tzinfo=KST)]
        handed = []

        def fake_collect(day, hour, categories, use_git):
            return False

        def fake_wait(seconds, use_git):   # sleep_with_watchdog 는 time.monotonic 으로 재서 시계를 직접 넘긴다
            clock[0] += timedelta(seconds=seconds)

        with mock.patch.object(module, "now_kst", lambda: clock[0]), \
                mock.patch.object(module, "slot_done", lambda *args, **kwargs: False), \
                mock.patch.object(module, "collect", fake_collect), \
                mock.patch.object(module, "run"), \
                mock.patch.object(module, "sleep_with_watchdog", fake_wait), \
                mock.patch.object(module, "hand_over", lambda: handed.append(True)), \
                mock.patch.object(module.time, "sleep"), \
                mock.patch.object(sys, "argv", ["run_hourly_component_prices.py", "--max-minutes", "90"]):
            self.assertEqual(module.main(), 1)
        self.assertEqual(handed, [True])


if __name__ == "__main__":
    unittest.main()
