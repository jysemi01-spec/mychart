import unittest
from decimal import Decimal
from fractions import Fraction

from mytrade import holdings as H


def trade(day, ticker, side, qty, price, name=None, category="국내ETF", created=None, pid=None):
    return H.Trade(date=day, created=created or f"{day}T09:00:00+09:00", name=name or ticker,
                   ticker=ticker, side=side, qty=H.frac(qty), price=H.frac(price),
                   category=category, page_id=pid or f"{day}-{ticker}-{side}-{qty}")


class BuyTests(unittest.TestCase):
    def test_new_ticker_adds_row(self):
        pos, warn = H.apply_trades([trade("2026-12-01", "A", "매수", 3, 1000)])
        self.assertEqual(warn, [])
        self.assertEqual((pos["A"].qty, pos["A"].avg), (3, 1000))

    def test_weighted_average(self):
        # 12-01 / 12-04 실제 기록: TIGER 미국S&P500 6주@24,130 + 5주@23,990
        pos, _ = H.apply_trades([
            trade("2026-12-01", "360750", "매수", 6, 24130),
            trade("2026-12-04", "360750", "매수", 5, 23990),
        ])
        self.assertEqual(pos["360750"].qty, 11)
        self.assertEqual(pos["360750"].avg, Fraction(264730, 11))
        self.assertEqual(H.round_half_up(pos["360750"].avg, 2), Decimal("24066.36"))

    def test_total_invested_matches_diary(self):
        records = [
            ("005935", 1, 157900, 1, 156000), ("102110", 1, 82880, 1, 82075),
            ("360750", 6, 24130, 5, 23990), ("ACE", 4, 27250, 4, 27130),
        ]
        trades = []
        for tk, q1, p1, q2, p2 in records:
            trades += [trade("2026-12-01", tk, "매수", q1, p1), trade("2026-12-04", tk, "매수", q2, p2)]
        pos, _ = H.apply_trades(trades)
        invested = sum(p.qty * p.avg for p in pos.values())
        self.assertEqual(invested, 961105)    # 일기: 총 961,105원 투자


class SellTests(unittest.TestCase):
    def test_partial_sell_keeps_average(self):
        pos, _ = H.apply_trades([
            trade("2026-12-01", "A", "매수", 10, 1000),
            trade("2026-12-02", "A", "매수", 10, 2000),
            trade("2026-12-03", "A", "매도", 5, 9999),
        ])
        self.assertEqual(pos["A"].qty, 15)
        self.assertEqual(pos["A"].avg, 1500)

    def test_sell_to_zero_removes_row(self):
        pos, _ = H.apply_trades([trade("2026-12-01", "A", "매수", 2, 1000), trade("2026-12-02", "A", "매도", 2, 1500)])
        self.assertNotIn("A", pos)

    def test_rebuy_after_zero_starts_fresh(self):
        pos, _ = H.apply_trades([
            trade("2026-12-01", "A", "매수", 2, 1000), trade("2026-12-02", "A", "매도", 2, 1500),
            trade("2026-12-03", "A", "매수", 1, 3000),
        ])
        self.assertEqual((pos["A"].qty, pos["A"].avg), (1, 3000))

    def test_oversell_and_unknown_are_skipped_with_warning(self):
        pos, warn = H.apply_trades([
            trade("2026-12-01", "A", "매수", 1, 1000),
            trade("2026-12-02", "A", "매도", 5, 1000),
            trade("2026-12-03", "Z", "매도", 1, 1000),
        ])
        self.assertEqual(pos["A"].qty, 1)
        self.assertEqual(len(warn), 2)

    def test_same_day_order_uses_created_time(self):
        pos, warn = H.apply_trades([
            trade("2026-12-01", "A", "매도", 1, 1000, created="2026-12-01T10:00:00+09:00", pid="2"),
            trade("2026-12-01", "A", "매수", 1, 1000, created="2026-12-01T09:00:00+09:00", pid="1"),
        ])
        self.assertEqual(warn, [])
        self.assertNotIn("A", pos)

    def test_replay_is_idempotent(self):
        ts = [trade("2026-12-01", "A", "매수", 3, 1000), trade("2026-12-04", "A", "매수", 2, 1100)]
        a, _ = H.apply_trades(ts)
        b, _ = H.apply_trades(list(reversed(ts)))
        self.assertEqual((a["A"].qty, a["A"].avg), (b["A"].qty, b["A"].avg))


class ValuationTests(unittest.TestCase):
    def test_diary_numbers(self):
        # 12-04 일기: 투자 961,105원 / 평가 957,080원 / 수익률 -0.42%
        pos, _ = H.apply_trades([trade("2026-12-01", "A", "매수", 1, 961105)])
        rows, totals = H.value_positions(pos, {"A": Fraction(957080)})
        self.assertEqual(totals.profit, Decimal(-4025))
        self.assertEqual(H.fmt_pct(totals.rate), "-0.42%")
        self.assertEqual(rows[0].profit, Decimal(-4025))

    def test_missing_price_falls_back_to_average(self):
        pos, _ = H.apply_trades([trade("2026-12-01", "A", "매수", 2, 1000)])
        rows, totals = H.value_positions(pos, {"A": None})
        self.assertEqual((rows[0].value, rows[0].profit), (Decimal(2000), Decimal(0)))

    def test_formats(self):
        self.assertEqual(H.fmt_won(Decimal("156950")), "156,950원")
        self.assertEqual(H.fmt_won(Decimal("82477.50")), "82,477.5원")
        self.assertEqual(H.fmt_won(Decimal("4895"), signed=True), "+4,895원")
        self.assertEqual(H.fmt_pct(Decimal("0.0051")), "+0.51%")
        self.assertEqual(H.fmt_qty(Fraction(6)), "6주")


if __name__ == "__main__":
    unittest.main()
