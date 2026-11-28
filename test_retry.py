"""Автономные проверки повторной попытки, без сети и ожиданий."""
import unittest
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime
from itertools import count
from unittest.mock import Mock
from urllib.error import HTTPError

import scan


class RetryTests(unittest.TestCase):
    def run_scan(self, fail_again):
        calls = []
        attempts = count()
        target = (77, "откачка", scan.PAGE_SIZE)
        now = datetime(2026, 11, 28, tzinfo=scan.MOSCOW)
        row = {"purchase_number": "0" * 19, "region": 77, "stage": 1,
               "object_info": "Поставка бумаги"}

        def page(region, term, offset, since):
            request = (region, term, offset)
            calls.append(request)
            if request == (77, "откачка", 0):
                return [row] * scan.PAGE_SIZE
            if request != target:
                return []
            if next(attempts) == 0 or fail_again:
                raise scan.RateLimited("HTTP 429")
            return [dict(row, purchase_number="1" * 19, object_info="Откачка воды из подвала",
                         collecting_finished_at="2026-12-02T12:00:00+03:00")]

        result = scan.scan(Mock(page=page), now)
        self.assertEqual(calls.count((77, "откачка", 0)), 1)
        self.assertEqual(calls.count(target), 2)
        self.assertEqual(calls[-1], target)
        return result

    def test_deferred_page_recovers_candidate(self):
        report, incomplete = self.run_scan(False)
        self.assertFalse(incomplete)
        self.assertIn("Возможных заказов: 1", report)
        self.assertIn("после HTTP 429: 1 из 1", report)
        self.assertIn("12 из 12", report)

    def test_persistent_limit_is_incomplete(self):
        report, incomplete = self.run_scan(True)
        self.assertTrue(incomplete)
        self.assertIn("11 из 12", report)
        self.assertIn("после HTTP 429: 0 из 1", report)
        self.assertIn("HTTP 429 после повторной попытки", report)

    def test_retry_after_and_time_budget(self):
        self.assertEqual(scan.retry_seconds("42"), 42)
        self.assertEqual(scan.retry_seconds(None), 61)
        future = datetime.now(timezone.utc) + timedelta(seconds=75)
        self.assertTrue(73 < scan.retry_seconds(format_datetime(future, usegmt=True)) <= 75)
        client = scan.Client(True)
        client.opener = Mock()
        client.opener.open.side_effect = HTTPError("https://example.invalid", 429, "limit",
                                                   {"Retry-After": "3600"}, None)
        with self.assertRaises(scan.RateLimited):
            client.page(50, "сушка", 0, "2026-11-01T00:00:00+03:00")
        with self.assertRaisesRegex(scan.SourceError, "Retry-After"):
            client.page(77, "сушка", 0, "2026-11-01T00:00:00+03:00")
        self.assertEqual(client.opener.open.call_count, 1)


if __name__ == "__main__":
    unittest.main()
