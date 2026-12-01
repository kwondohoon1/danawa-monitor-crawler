import csv
import tempfile
import unittest
from unittest import mock
from datetime import datetime, timedelta
from pathlib import Path

from danawa_crawler.core import REQUEST_RETRIES, make_session, now_kst_iso, Product, write_history, write_latest
from danawa_crawler.price_merge import merge_price_parts


class PriceCsvTests(unittest.TestCase):
    def test_price_collection_timestamp_uses_kst(self):
        timestamp = now_kst_iso()

        self.assertTrue(timestamp.endswith("+09:00"))
        self.assertEqual(timedelta(hours=9), datetime.fromisoformat(timestamp).utcoffset())

    def test_make_session_retries_get_and_post_requests(self):
        # 2026-12 부터 curl_cffi 세션(session.py)이 requests 의 재시도 어댑터 대신 직접 다시 시도한다
        session = make_session()
        self.assertEqual(session.retries, REQUEST_RETRIES)
        busy, ok = mock.Mock(status_code=503, headers={}), mock.Mock(status_code=200, headers={}, encoding="utf-8")
        with mock.patch.object(session._session, "request", side_effect=[busy, busy, ok]) as request,                 mock.patch("danawa_crawler.session.time.sleep"):
            self.assertIs(session.post("https://prod.danawa.com/x", data=b"{}"), ok)
            self.assertEqual(request.call_count, 3)
            self.assertEqual(request.call_args.args[0], "POST")
        with mock.patch.object(session._session, "request", side_effect=[busy] * (REQUEST_RETRIES + 1)) as request,                 mock.patch("danawa_crawler.session.time.sleep"):
            self.assertIs(session.get("https://prod.danawa.com/x"), busy)   # 마지막 응답은 그대로 (raise_for_status 는 부르는 쪽)
            self.assertEqual(request.call_count, REQUEST_RETRIES + 1)

    def test_session_retries_connection_errors_then_gives_up(self):
        from curl_cffi.requests.exceptions import ConnectionError as CffiConnectionError
        from danawa_crawler.session import RequestException, make_session as make_browser_session
        session = make_browser_session(retries=2)
        with mock.patch.object(session._session, "request", side_effect=CffiConnectionError("reset")) as request,                 mock.patch("danawa_crawler.session.time.sleep"):
            with self.assertRaises(RequestException):
                session.get("https://prod.danawa.com/x")
            self.assertEqual(request.call_count, 3)

    def test_write_latest_keeps_only_base_and_recent_date_columns(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            output_dir = Path(tmp_dir) / "data"
            latest_dir = output_dir / "latest"
            latest_dir.mkdir(parents=True)
            dates = [f"2026-05-{day:02d}" for day in range(10, 18)]

            with (latest_dir / "monitor.csv").open("w", encoding="utf-8-sig", newline="") as file:
                writer = csv.DictWriter(file, fieldnames=["product_code", "product_name", *dates])
                writer.writeheader()
                writer.writerow(
                    {
                        "product_code": "100",
                        "product_name": "Alpha",
                        **{date: str(100 + index) for index, date in enumerate(dates)},
                    }
                )

            write_latest(
                output_dir,
                {
                    "monitor": [
                        Product(
                            category="monitor",
                            product_code="100",
                            product_name="Alpha",
                            price=200,
                            price_text="200원",
                            product_url="",
                            collected_at="2026-05-18T09:00:00+09:00",
                        ),
                        Product(
                            category="monitor",
                            product_code="200",
                            product_name="Beta",
                            price=None,
                            price_text="",
                            product_url="",
                            collected_at="2026-05-18T09:00:00+09:00",
                        ),
                    ]
                },
                "2026-05-18",
                history_days=8,
            )

            with (latest_dir / "monitor.csv").open("r", encoding="utf-8-sig", newline="") as file:
                reader = csv.DictReader(file)
                rows = list(reader)

            self.assertEqual(
                reader.fieldnames,
                [
                    "product_code",
                    "product_name",
                    "2026-05-18",
                    "2026-05-17",
                    "2026-05-16",
                    "2026-05-15",
                    "2026-05-14",
                    "2026-05-13",
                    "2026-05-12",
                    "2026-05-11",
                ],
            )
            self.assertEqual(rows[0]["product_code"], "100")
            self.assertEqual(rows[0]["2026-05-17"], "107")
            self.assertEqual(rows[0]["2026-05-18"], "200")
            self.assertEqual(rows[1]["product_code"], "200")
            self.assertEqual(rows[1]["2026-05-18"], "")

    def test_write_latest_creates_fixed_date_columns_starting_today(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            output_dir = Path(tmp_dir) / "data"
            write_latest(
                output_dir,
                {
                    "monitor": [
                        Product(
                            category="monitor",
                            product_code="100",
                            product_name="Alpha",
                            price=200,
                            price_text="200원",
                            product_url="",
                            collected_at="2026-05-18T09:00:00+09:00",
                        )
                    ]
                },
                "2026-05-18",
                history_days=8,
                write_combined=False,
            )

            with (output_dir / "latest" / "monitor.csv").open("r", encoding="utf-8-sig", newline="") as file:
                reader = csv.DictReader(file)
                rows = list(reader)

            self.assertEqual(
                reader.fieldnames,
                [
                    "product_code",
                    "product_name",
                    "2026-05-18",
                    "2026-05-17",
                    "2026-05-16",
                    "2026-05-15",
                    "2026-05-14",
                    "2026-05-13",
                    "2026-05-12",
                    "2026-05-11",
                ],
            )
            self.assertEqual(rows[0]["2026-05-11"], "")
            self.assertEqual(rows[0]["2026-05-18"], "200")

    def test_write_history_keeps_sixty_days_in_one_file(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            output_dir = Path(tmp_dir) / "data"
            write_history(
                output_dir,
                {
                    "monitor": [
                        Product(
                            category="monitor",
                            product_code="100",
                            product_name="Alpha",
                            price=200,
                            price_text="200원",
                            product_url="",
                            collected_at="2026-05-18T09:00:00+09:00",
                        )
                    ]
                },
                "2026-05-18",
            )

            with (output_dir / "history" / "monitor_price_history.csv").open(
                "r", encoding="utf-8-sig", newline=""
            ) as file:
                reader = csv.DictReader(file)
                rows = list(reader)

            self.assertEqual(len(reader.fieldnames), 62)
            self.assertEqual(reader.fieldnames[:3], ["product_code", "product_name", "2026-05-18"])
            self.assertEqual(reader.fieldnames[-1], "2026-03-20")
            self.assertEqual(rows[0]["2026-05-18"], "200")
            self.assertEqual(rows[0]["2026-03-20"], "")

    def test_write_latest_can_skip_combined_csv(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            output_dir = Path(tmp_dir) / "data"
            write_latest(
                output_dir,
                {
                    "monitor": [
                        Product(
                            category="monitor",
                            product_code="100",
                            product_name="Alpha",
                            price=200,
                            price_text="200원",
                            product_url="",
                            collected_at="2026-05-18T09:00:00+09:00",
                        )
                    ]
                },
                "2026-05-18",
                write_combined=False,
            )

            self.assertTrue((output_dir / "latest" / "monitor.csv").exists())
            self.assertFalse((output_dir / "latest" / "danawa_products.csv").exists())

    def test_merge_price_parts_preserves_existing_history(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            parts_dir = root / "parts"
            output_dir = root / "data"
            (parts_dir / "part1").mkdir(parents=True)
            (parts_dir / "part2").mkdir(parents=True)
            (output_dir / "latest").mkdir(parents=True)
            (output_dir / "history").mkdir(parents=True)

            with (parts_dir / "part1" / "laptop.csv").open("w", encoding="utf-8-sig", newline="") as file:
                writer = csv.DictWriter(file, fieldnames=["product_code", "product_name", "2026-05-29"])
                writer.writeheader()
                writer.writerow({"product_code": "100", "product_name": "Alpha", "2026-05-29": "200"})
                writer.writerow({"product_code": "200", "product_name": "Beta", "2026-05-29": "300"})

            with (parts_dir / "part2" / "laptop.csv").open("w", encoding="utf-8-sig", newline="") as file:
                writer = csv.DictWriter(file, fieldnames=["product_code", "product_name", "2026-05-29"])
                writer.writeheader()
                writer.writerow({"product_code": "100", "product_name": "Alpha", "2026-05-29": "190"})

            with (output_dir / "history" / "laptop_price_history.csv").open(
                "w", encoding="utf-8-sig", newline=""
            ) as file:
                writer = csv.DictWriter(file, fieldnames=["product_code", "product_name", "2026-05-28"])
                writer.writeheader()
                writer.writerow({"product_code": "100", "product_name": "Alpha", "2026-05-28": "180"})

            collected_date, count = merge_price_parts("laptop", parts_dir, output_dir, 2, 2)

            with (output_dir / "history" / "laptop_price_history.csv").open(
                "r", encoding="utf-8-sig", newline=""
            ) as file:
                reader = csv.DictReader(file)
                rows = {row["product_code"]: row for row in reader}

            self.assertEqual(collected_date, "2026-05-29")
            self.assertEqual(count, 2)
            self.assertEqual(rows["100"]["2026-05-29"], "190")
            self.assertEqual(rows["100"]["2026-05-28"], "180")
            self.assertEqual(rows["200"]["2026-05-29"], "300")


if __name__ == "__main__":
    unittest.main()
