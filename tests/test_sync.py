import unittest
from fractions import Fraction

from mytrade import sync as S
from mytrade.notion_api import Notion, ProtectedError, plain, rt, rt_date

from fake_notion import FakeNotion


class StubPrices:
    def __init__(self, prices):
        self.prices = prices

    def get(self, ticker):
        v = self.prices.get(ticker)
        return None if v is None else Fraction(v)


def trade_props(day, name, ticker, side, qty, price, cat, reason, diary_id):
    return {
        "종목이름": {"title": [rt(name)]}, "날짜": {"date": {"start": day}},
        "티커": {"rich_text": [rt(ticker)]}, "매수/매도": {"select": {"name": side}},
        "수량": {"number": qty}, "단가": {"number": price}, "분류": {"select": {"name": cat}},
        "사유": {"rich_text": [rt(reason)]}, "매매일기": {"relation": [{"id": diary_id}]},
    }


def build_page():
    n = FakeNotion()
    P = n.page_id
    n.add_block(P, "paragraph", {"rich_text": [rt("📅 작성일자", bold=True), rt_date("2026-12-04")]})
    n.add_block(P, "paragraph", {"rich_text": [rt("💰 총평가금액  957,080원")]})
    n.add_block(P, "heading_2", {"rich_text": [rt("📝 매매일기 (2026-12-04)  "), rt("more", link="https://x/more")]})
    n.add_block(P, "paragraph", {"rich_text": [rt("옛 일기")]})
    n.add_block(P, "heading_2", {"rich_text": [rt("📋 매매일지")]})
    table = n.add_block(P, "table", {"table_width": 8})
    n.kids[table] = []
    n.more_page = n.add_block(P, "child_page", {"title": "more"})
    diary_db = n.add_database("매매일기", {})
    journal_db = n.add_database("매매일지", {})
    d1 = n.add_row(diary_db, {"제목": {"title": [rt("매매일기 (2026-12-01)")]}, "날짜": {"date": {"start": "2026-12-01"}},
                              "내용": {"rich_text": [rt("첫 일기")]}}, created="2026-12-01T01:00:00.000Z")
    d2 = n.add_row(diary_db, {"제목": {"title": [rt("매매일기 (2026-12-04)")]}, "날짜": {"date": {"start": "2026-12-04"}},
                              "내용": {"rich_text": [rt("둘째 일기")]}}, created="2026-12-04T01:00:00.000Z")
    rows = [
        ("2026-12-01", d1, "삼성전자우", "005935", 1, 157900, "국내종목", "월 정기 적립식 매수"),
        ("2026-12-01", d1, "TIGER 200", "102110", 1, 82880, "국내ETF", "월 정기 적립식 매수"),
        ("2026-12-01", d1, "TIGER 미국S&P500", "360750", 6, 24130, "국내ETF-해외", "월 정기 적립식 매수"),
        ("2026-12-01", d1, "ACE 미국나스닥100", "367380", 4, 27250, "국내ETF-해외", "월 정기 적립식 매수"),
        ("2026-12-04", d2, "삼성전자우", "005935", 1, 156000, "국내종목", "추가 분할 매수"),
        ("2026-12-04", d2, "TIGER 200", "102110", 1, 82075, "국내ETF", "추가 분할 매수"),
        ("2026-12-04", d2, "TIGER 미국S&P500", "360750", 5, 23990, "국내ETF-해외", "추가 분할 매수"),
        ("2026-12-04", d2, "ACE 미국나스닥100", "367380", 4, 27130, "국내ETF-해외", "추가 분할 매수"),
    ]
    for day, d, *rest in rows:
        n.add_row(journal_db, trade_props(day, rest[0], rest[1], "매수", *rest[2:], d), created=f"{day}T01:00:00.000Z")
    n.diary_db, n.journal_db = diary_db, journal_db
    return n


PRICES = StubPrices({"005935": 160000, "102110": 83000, "360750": 24000, "367380": 27000})


def block_texts(n):
    return [(n.blocks[i]["type"], plain((n.blocks[i].get(n.blocks[i]["type"]) or {}).get("rich_text", [])))
            for i in n.kids[n.page_id]]


class FirstRunTests(unittest.TestCase):
    def setUp(self):
        self.n = build_page()
        self.result = S.run(self.n, PRICES, self.n.page_id)

    def test_holdings_db_created_with_all_columns_and_title_renamed(self):
        hid = next(i for i, b in self.n.blocks.items()
                   if b["type"] == "child_database" and b["child_database"]["title"] == "보유주식")
        props = self.n.dbs[hid]["properties"]
        self.assertEqual(set(props), set(S.HOLDINGS_COLUMNS))          # 빠진 열 없음
        self.assertEqual(props["종목이름"]["type"], "title")            # 기본 제목 열 이름을 바꿈
        self.assertNotIn("Name", props)

    def test_holdings_rows(self):
        hid = next(i for i, b in self.n.blocks.items()
                   if b["type"] == "child_database" and b["child_database"]["title"] == "보유주식")
        rows = {p["properties"]["티커"]["rich_text"][0]["plain_text"]: p["properties"] for p in self.n.db_pages[hid]}
        self.assertEqual(set(rows), {"005935", "102110", "360750", "367380"})
        sp = rows["360750"]
        self.assertEqual(sp["보유수량"]["number"], 11)
        self.assertAlmostEqual(sp["매입가"]["number"], 24066.36)
        self.assertEqual(rows["102110"]["매입가"]["number"], 82477.5)
        self.assertEqual(self.result["totals"].profit, 4895)

    def test_layout_order_and_table_created_once(self):
        kinds = block_texts(self.n)
        types = [k for k, _ in kinds]
        i_heading = next(i for i, (k, t) in enumerate(kinds) if k == "heading_2" and "보유주식" in t)
        i_journal = next(i for i, (k, t) in enumerate(kinds) if k == "heading_2" and "매매일지" in t)
        i_first_db = types.index("child_database")
        self.assertLess(i_journal, i_heading)           # 기록 섹션보다 아래
        self.assertEqual(types[i_heading + 1], "table")
        self.assertLess(i_heading, i_first_db)          # 데이터베이스보다 위
        self.assertEqual(types[-1], "child_database")   # 보유주식 DB는 맨 아래

    def test_page_content_follows_latest_diary(self):
        texts = [t for _, t in block_texts(self.n)]
        self.assertIn("📝 매매일기 (2026-12-04)  more", texts)
        self.assertIn("둘째 일기", texts)
        heading = self.n.blocks[self.n.kids[self.n.page_id][2]]["heading_2"]["rich_text"]
        self.assertEqual(heading[-1]["text"]["link"]["url"], "https://x/more")   # more 링크 유지
        self.assertIn("+4,895원", texts[1])
        self.assertIn("총평가금액  966,000원", texts[1])
        self.assertIn("+0.51%", texts[1])
        self.assertRegex(texts[0], r"^📅 작성일자  \d{4}-\d{2}-\d{2} \d{2}:\d{2} KST$")   # 작성일자(갱신 시각)

    def test_source_databases_never_written(self):
        sources = {self.n.diary_db, self.n.journal_db}
        for pages in (self.n.db_pages[d] for d in sources):
            self.assertEqual(len(pages), 2 if pages is self.n.db_pages[self.n.diary_db] else 8)
        for method, path in self.n.writes:
            self.assertFalse(any(d in path for d in sources), (method, path))
            self.assertFalse(any(p["id"] in path for d in sources for p in self.n.db_pages[d]), (method, path))


class SecondRunTests(unittest.TestCase):
    def test_table_blocks_are_reused_and_rows_only_updated(self):
        n = build_page()
        S.run(n, PRICES, n.page_id)
        tables_before = [i for i in n.kids[n.page_id] if n.blocks[i]["type"] == "table"]
        n.writes.clear()
        # 새 매매기록: 삼성전자우 전량 매도 + 신규 종목 매수
        n.add_row(n.journal_db, trade_props("2026-12-07", "삼성전자우", "005935", "매도", 2, 161000, "국내종목", "정리", n.db_pages[n.diary_db][1]["id"]))
        n.add_row(n.journal_db, trade_props("2026-12-07", "KODEX 200", "069500", "매수", 3, 40000, "국내ETF", "신규", n.db_pages[n.diary_db][1]["id"]))
        S.run(n, StubPrices({**PRICES.prices, "069500": 41000}), n.page_id)
        tables_after = [i for i in n.kids[n.page_id] if n.blocks[i]["type"] == "table"]
        self.assertEqual(tables_before, tables_after)                     # 표 블록은 그대로
        self.assertFalse(any(m == "DELETE" and p.split("/")[-1] in tables_after for m, p in n.writes))
        hid = next(i for i, b in n.blocks.items() if b["type"] == "child_database" and b["child_database"]["title"] == "보유주식")
        tickers = {p["properties"]["티커"]["rich_text"][0]["plain_text"] for p in n.db_pages[hid]}
        self.assertEqual(tickers, {"102110", "360750", "367380", "069500"})   # 0주가 된 종목은 제거, 신규는 추가
        holdings_table = [i for i in tables_after if len(n.kids[i]) == 5][0]  # 머리글 + 4종목
        self.assertEqual(len(n.kids[holdings_table]), 5)

    def test_second_run_without_changes_writes_nothing_to_tables_or_db(self):
        n = build_page()
        S.run(n, PRICES, n.page_id)
        n.writes.clear()
        S.run(n, PRICES, n.page_id)
        self.assertEqual([w for w in n.writes if w[0] in ("POST", "DELETE")], [])


class GuardTests(unittest.TestCase):
    def test_protected_ids_cannot_be_written(self):
        c = Notion("x")
        c.protect("aaaa-bbbb")
        with self.assertRaises(ProtectedError):
            c.update_page("aaaabbbb", {})
        with self.assertRaises(ProtectedError):
            c.archive_page("aaaa-bbbb")
        with self.assertRaises(ProtectedError):
            c.create_page("AAAABBBB", {})


if __name__ == "__main__":
    unittest.main()
