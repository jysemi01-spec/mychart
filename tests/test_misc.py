import logging
import unittest
from datetime import datetime, timezone
from fractions import Fraction
from unittest import mock

import pandas as pd

from mytrade.kst import KstFormatter, fmt_kst, to_kst
from mytrade.prices import FdrProvider, _parse_price


class PriceTests(unittest.TestCase):
    def test_parse(self):
        self.assertEqual(_parse_price("157,900"), 157900)
        self.assertEqual(_parse_price(24130.0), 24130)
        self.assertIsNone(_parse_price(""))
        self.assertIsNone(_parse_price("abc"))
        self.assertIsNone(_parse_price(0))

    def test_fdr_uses_last_close_and_package_import_name(self):
        df = pd.DataFrame({"Close": [82000.0, 82880.0, float("nan")]},
                          index=pd.date_range("2026-12-01", periods=3))
        with mock.patch("FinanceDataReader.DataReader", return_value=df) as dr:
            self.assertEqual(FdrProvider().get("102110"), Fraction(82880))
        self.assertEqual(dr.call_args.args[0], "102110")

    def test_fdr_failure_returns_none(self):
        with mock.patch("FinanceDataReader.DataReader", side_effect=RuntimeError("boom")), \
                mock.patch("mytrade.prices.time.sleep"):
            self.assertIsNone(FdrProvider(retries=2).get("102110"))
        with mock.patch("FinanceDataReader.DataReader", return_value=pd.DataFrame({"Close": []})):
            self.assertIsNone(FdrProvider().get("102110"))


class MainEnvTests(unittest.TestCase):
    def run_main(self, env):
        import os
        from mytrade.__main__ import main
        with mock.patch.dict(os.environ, env, clear=True):
            return main([])

    def test_missing_env(self):
        self.assertEqual(self.run_main({}), 2)

    def test_non_ascii_token_is_rejected_before_any_request(self):
        with mock.patch("mytrade.__main__.run") as run:
            self.assertEqual(self.run_main({"NOTION_TOKEN": "토큰을 여기에", "NOTION_PAGE_ID": "abc"}), 2)
            self.assertEqual(self.run_main({"NOTION_TOKEN": "ntn_abc", "NOTION_PAGE_ID": "페이지"}), 2)
            run.assert_not_called()


class KstTests(unittest.TestCase):
    def test_utc_to_kst(self):
        dt = to_kst("2026-12-07T04:09:05.768Z")
        self.assertEqual(dt.utcoffset().total_seconds(), 9 * 3600)
        self.assertEqual(fmt_kst(dt), "2026-12-07 13:09:05 KST")

    def test_date_rolls_over_in_kst(self):
        self.assertEqual(to_kst("2026-12-03T16:30:00Z").date().isoformat(), "2026-12-04")

    def test_log_formatter_uses_kst(self):
        rec = logging.LogRecord("x", logging.INFO, "", 0, "m", (), None)
        rec.created = datetime(2026, 12, 7, 4, 0, tzinfo=timezone.utc).timestamp()
        self.assertEqual(KstFormatter("%(asctime)s").format(rec), "2026-12-07 13:00:00 KST")


if __name__ == "__main__":
    unittest.main()
