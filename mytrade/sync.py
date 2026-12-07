"""My Trading Log 페이지를 매매일기·매매일지 DB와 일치시키는 동기화.

- 매매일기·매매일지 DB: 읽기만 한다 (Notion 클라이언트에서 쓰기를 차단).
- 보유주식 DB: 없으면 처음 실행 때 만들고, 이후에는 행만 추가/수정/제거한다.
- 페이지 본문: 상단 요약 두 줄, 최근 매매일기, 그 매매일지 표, 보유주식 표를 갱신한다.
  표 블록은 없을 때만 만들고, 이미 있으면 표 안의 행 내용만 바꾼다.
"""
from __future__ import annotations

import logging
from datetime import date
from typing import Optional

from . import holdings as H
from .kst import now_kst, to_kst, fmt_kst
from .notion_api import (
    Notion, chunk_rt, norm_id, plain, prop_date, prop_number, prop_relation,
    prop_select, prop_text, rich_sig, rt,
)
from .prices import PriceProvider, fetch_prices

log = logging.getLogger(__name__)

DIARY_DB = "매매일기"
JOURNAL_DB = "매매일지"
HOLDINGS_DB = "보유주식"
HOLDINGS_HEADING = "📦 보유주식"

CATEGORIES = ["국내종목", "국내ETF", "해외종목", "국내ETF-해외", "해외ETF"]
_CATEGORY_COLORS = ["green", "blue", "orange", "purple", "pink"]

# 열 구성 (순서 고정): 종목이름·티커·평가금액·수익·수익률·보유수량·매입가·평가단가·분류
HOLDINGS_COLUMNS = ["종목이름", "티커", "평가금액", "수익", "수익률", "보유수량", "매입가", "평가단가", "분류"]
HOLDINGS_PROPS = {
    "종목이름": {"title": {}},
    "티커": {"rich_text": {}},
    "평가금액": {"number": {"format": "won"}},
    "수익": {"number": {"format": "won"}},
    "수익률": {"number": {"format": "percent"}},
    "보유수량": {"number": {"format": "number"}},
    "매입가": {"number": {"format": "won"}},
    "평가단가": {"number": {"format": "won"}},
    "분류": {"select": {"options": [
        {"name": n, "color": c} for n, c in zip(CATEGORIES, _CATEGORY_COLORS)]}},
}
JOURNAL_COLUMNS = ["날짜", "종목이름", "티커", "매수/매도", "수량", "단가", "분류", "사유"]


class SetupError(RuntimeError):
    pass


# =============================================================================
# 읽기: 매매일기 / 매매일지
# =============================================================================

def discover_databases(blocks: list) -> dict:
    return {b["child_database"]["title"]: b["id"] for b in blocks if b["type"] == "child_database"}


def load_trades(client: Notion, db_id: str) -> tuple[list, list]:
    trades, warnings = [], []
    for page in client.query_db(db_id):
        client.protect(page["id"])
        p = page["properties"]
        name = prop_text(p.get("종목이름"))
        ticker = prop_text(p.get("티커")).strip().upper()
        if not ticker:
            ticker = name
            warnings.append(f"티커가 비어 있어 종목이름으로 대신함: {name}")
        qty, price = prop_number(p.get("수량")), prop_number(p.get("단가"))
        if qty is None or price is None or not prop_date(p.get("날짜")):
            warnings.append(f"날짜/수량/단가가 비어 있어 건너뜀: {name} ({page['url']})")
            continue
        trades.append(H.Trade(
            date=prop_date(p.get("날짜")),
            created=to_kst(page["created_time"]).isoformat(),
            name=name, ticker=ticker, side=prop_select(p.get("매수/매도")),
            qty=H.frac(qty), price=H.frac(price),
            category=prop_select(p.get("분류")), reason=prop_text(p.get("사유")),
            page_id=page["id"], diary_ids=tuple(norm_id(i) for i in prop_relation(p.get("매매일기"))),
        ))
    return trades, warnings


def load_diaries(client: Notion, db_id: str) -> list:
    diaries = []
    for page in client.query_db(db_id):
        client.protect(page["id"])
        p = page["properties"]
        diaries.append({
            "id": page["id"],
            "date": prop_date(p.get("날짜")),
            "created": to_kst(page["created_time"]).isoformat(),
            "title": prop_text(p.get("제목")),
            "content": prop_text(p.get("내용")),
        })
    return sorted(diaries, key=lambda d: (d["date"], d["created"]))


def trades_of_diary(diary: dict, trades: list) -> list:
    linked = [t for t in trades if norm_id(diary["id"]) in t.diary_ids]
    if not linked:
        linked = [t for t in trades if t.date == diary["date"]]
    return sorted(linked, key=H.Trade.sort_key)


# =============================================================================
# 보유주식 DB
# =============================================================================

def _prop_type(spec: dict) -> str:
    return next(iter(spec))


def ensure_holdings_schema(client: Notion, db_id: str) -> None:
    """열이 다 있는지 확인하고 빠진 열을 채운다.

    '종목이름'은 새 열로 추가하지 않고, 기본 제목 열의 이름을 바꾸는 방식으로 맞춘다.
    """
    db = client.retrieve_db(db_id)
    props = db["properties"]
    title_name = next(n for n, p in props.items() if p["type"] == "title")
    patch: dict = {}

    if title_name != "종목이름":
        if "종목이름" in props:
            raise SetupError("'종목이름' 열이 제목 열이 아닙니다. 보유주식 DB를 확인해 주세요.")
        patch[title_name] = {"name": "종목이름"}

    for name, spec in HOLDINGS_PROPS.items():
        if name == "종목이름":
            continue
        if name not in props:
            patch[name] = spec
        elif props[name]["type"] != _prop_type(spec):
            log.warning("보유주식 DB의 '%s' 열 형식이 다릅니다(%s). 직접 확인해 주세요.", name, props[name]["type"])

    if not patch:
        return
    log.info("보유주식 DB에 빠진 열을 채웁니다: %s", ", ".join(patch))
    client.update_db(db_id, patch)
    if client.dry_run:
        return
    props = client.retrieve_db(db_id)["properties"]
    missing = [n for n in HOLDINGS_COLUMNS if n not in props]
    if missing:
        raise SetupError(f"보유주식 DB에 열이 아직 없습니다: {', '.join(missing)}")


def ensure_holdings_db(client: Notion, page_id: str, existing_id: Optional[str]) -> Optional[str]:
    if existing_id:
        ensure_holdings_schema(client, existing_id)
        return existing_id
    log.info("보유주식 DB가 없어 새로 만듭니다.")
    created = client.create_db(page_id, HOLDINGS_DB, HOLDINGS_PROPS)
    if client.dry_run:
        return None
    ensure_holdings_schema(client, created["id"])   # 만든 직후 열이 모두 생겼는지 확인
    return created["id"]


def holdings_props(r: H.Row) -> dict:
    return {
        "종목이름": {"title": [rt(r.name)]},
        "티커": {"rich_text": [rt(r.ticker)]},
        "평가금액": {"number": H.to_number(r.value)},
        "수익": {"number": H.to_number(r.profit)},
        "수익률": {"number": float(r.rate)},
        "보유수량": {"number": int(r.qty) if r.qty.denominator == 1 else float(r.qty)},
        "매입가": {"number": H.to_number(r.avg)},
        "평가단가": {"number": H.to_number(r.price)},
        "분류": {"select": {"name": r.category} if r.category else None},
    }


def _row_matches(page: dict, r: H.Row) -> bool:
    p = page["properties"]
    want = holdings_props(r)
    same_text = (prop_text(p.get("종목이름")) == r.name and prop_text(p.get("티커")) == r.ticker
                 and prop_select(p.get("분류")) == r.category)
    if not same_text:
        return False
    for col in ("평가금액", "수익", "수익률", "보유수량", "매입가", "평가단가"):
        have, need = prop_number(p.get(col)), want[col]["number"]
        if have is None or abs(have - need) > 1e-6:
            return False
    return True


def read_previous_prices(client: Notion, db_id: str) -> dict:
    out = {}
    for page in client.query_db(db_id):
        p = page["properties"]
        price = prop_number(p.get("평가단가"))
        ticker = prop_text(p.get("티커")).strip().upper()
        if ticker and price:
            out[ticker] = H.frac(price)
    return out


def sync_holdings_db(client: Notion, db_id: str, rows: list) -> dict:
    existing: dict[str, list] = {}
    for page in client.query_db(db_id):
        ticker = prop_text(page["properties"].get("티커")).strip().upper()
        existing.setdefault(ticker, []).append(page)

    stats = {"created": 0, "updated": 0, "archived": 0}
    wanted = {r.ticker for r in rows}
    for r in rows:
        pages = existing.get(r.ticker, [])
        if not pages:
            client.create_page(db_id, holdings_props(r))
            stats["created"] += 1
            continue
        keep, dupes = pages[0], pages[1:]
        if not _row_matches(keep, r):
            client.update_page(keep["id"], holdings_props(r))
            stats["updated"] += 1
        for d in dupes:                      # 같은 티커가 중복이면 하나만 남긴다
            client.archive_page(d["id"])
            stats["archived"] += 1
    for ticker, pages in existing.items():   # 보유수량 0 등으로 사라진 종목은 행 제거
        if ticker not in wanted:
            for pg in pages:
                client.archive_page(pg["id"])
                stats["archived"] += 1
    return stats


# =============================================================================
# 페이지 본문
# =============================================================================

def _block_text(block: dict) -> str:
    return plain((block.get(block["type"]) or {}).get("rich_text", []))


def _find_heading(blocks: list, needle: str) -> int:
    for i, b in enumerate(blocks):
        if b["type"] in ("heading_1", "heading_2", "heading_3") and needle in _block_text(b):
            return i
    return -1


def _row_block(cells: list) -> dict:
    return {"object": "block", "type": "table_row", "table_row": {"cells": cells}}


def _table_block(header: list, rows: list) -> dict:
    return {"object": "block", "type": "table", "table": {
        "table_width": len(header), "has_column_header": True, "has_row_header": False,
        "children": [_row_block([[rt(h)] for h in header])] + [_row_block(r) for r in rows],
    }}


def sync_table_rows(client: Notion, table_id: str, rows: list) -> dict:
    """표 블록은 그대로 두고 행 내용만 맞춘다 (머리글 행은 건드리지 않음)."""
    stats = {"updated": 0, "added": 0, "removed": 0}
    children = client.children(table_id)
    body = children[1:]
    for i, cells in enumerate(rows):
        if i < len(body):
            have = body[i]["table_row"]["cells"]
            if len(have) != len(cells):
                log.warning("표의 열 수(%d)가 예상(%d)과 달라 이 표는 건너뜁니다.", len(have), len(cells))
                return stats
            if any(rich_sig(a) != rich_sig(b) for a, b in zip(have, cells)):
                client.update_block(body[i]["id"], {"table_row": {"cells": cells}})
                stats["updated"] += 1
    extra_new = rows[len(body):]
    if extra_new:
        client.append_children(table_id, [_row_block(c) for c in extra_new])
        stats["added"] = len(extra_new)
    for old in body[len(rows):]:
        client.delete_block(old["id"])
        stats["removed"] += 1
    return stats


def summary_lines(stamp: str, totals: H.Totals) -> tuple[list, list]:
    """stamp: 갱신 시각 문구 (예: '2026-12-07 13:30 KST')."""
    color = "red" if totals.profit > 0 else "blue" if totals.profit < 0 else "default"
    icon = "📉" if totals.profit < 0 else "🚀"
    line1 = [rt("📅 작성일자", bold=True), rt("  "), rt(stamp)]
    line2 = [
        rt("💰 총평가금액", bold=True), rt(f"  {H.fmt_won(totals.value)}   |   "),
        rt("📊 총수익", bold=True), rt("  "), rt(H.fmt_won(totals.profit, signed=True), color=color),
        rt("   |   "),
        rt(f"{icon} 총수익률", bold=True), rt("  "), rt(H.fmt_pct(totals.rate), color=color),
    ]
    return line1, line2


def journal_cells(t: H.Trade) -> list:
    return [[rt(t.date)], [rt(t.name)], [rt(t.ticker)], [rt(t.side)], [rt(H.fmt_qty(t.qty))],
            [rt(H.fmt_won(H.round_half_up(t.price, 2)))], [rt(t.category)], [rt(t.reason)]]


def holdings_cells(r: H.Row) -> list:
    color = "red" if r.profit > 0 else "blue" if r.profit < 0 else "default"
    return [[rt(r.name)], [rt(r.ticker)], [rt(H.fmt_won(r.value))],
            [rt(H.fmt_won(r.profit, signed=True), color=color)], [rt(H.fmt_pct(r.rate), color=color)],
            [rt(H.fmt_qty(r.qty))], [rt(H.fmt_won(r.avg))], [rt(H.fmt_won(r.price))], [rt(r.category)]]


def _update_rich(client: Notion, block: dict, new_rich: list) -> bool:
    kind = block["type"]
    if rich_sig(block[kind]["rich_text"]) == rich_sig(new_rich):
        return False
    client.update_block(block["id"], {kind: {"rich_text": new_rich}})
    return True


def sync_page(client: Notion, page_id: str, *, stamp: str, totals: H.Totals, rows: list,
              diary: Optional[dict], diary_trades: list) -> None:
    blocks = client.children(page_id)

    # 1) 상단 두 줄 (작성일자 / 총평가금액·총수익·총수익률)
    first_heading = next((i for i, b in enumerate(blocks) if b["type"].startswith("heading_")), len(blocks))
    paragraphs = [b for b in blocks[:first_heading] if b["type"] == "paragraph"]
    if len(paragraphs) >= 2:
        l1, l2 = summary_lines(stamp, totals)
        _update_rich(client, paragraphs[0], l1)
        _update_rich(client, paragraphs[1], l2)
    else:
        log.warning("페이지 상단의 요약 두 줄을 찾지 못해 건너뜁니다.")

    # 2) 최근 매매일기 (제목 줄의 'more' 링크는 그대로 유지)
    if diary:
        i = _find_heading(blocks, "매매일기")
        if i >= 0:
            heading = blocks[i]
            # 제목 줄의 링크('more')나 멘션은 원본 그대로 다시 넣어 유지한다
            kept = [x for x in heading[heading["type"]]["rich_text"]
                    if (x.get("text") or {}).get("link") or x.get("type") == "mention"]
            _update_rich(client, heading, [rt(f"📝 매매일기 ({diary['date']})  ")] + kept)
            if i + 1 < len(blocks) and blocks[i + 1]["type"] == "paragraph":
                _update_rich(client, blocks[i + 1], chunk_rt(diary["content"]))
        else:
            log.warning("'매매일기' 제목을 찾지 못해 일기 본문 갱신을 건너뜁니다.")

        # 3) 그 일기의 매매일지 표
        j = _find_heading(blocks, "매매일지")
        if j >= 0:
            cells = [journal_cells(t) for t in diary_trades]
            _sync_or_create_table(client, page_id, blocks, j, JOURNAL_COLUMNS, cells)
        else:
            log.warning("'매매일지' 제목을 찾지 못해 표 갱신을 건너뜁니다.")

    # 4) 보유주식 표 (기록 섹션보다 아래, 데이터베이스보다 위)
    cells = [holdings_cells(r) for r in rows]
    k = _find_heading(blocks, "보유주식")
    if k >= 0:
        _sync_or_create_table(client, page_id, blocks, k, HOLDINGS_COLUMNS, cells)
    else:
        first_db = next((i for i, b in enumerate(blocks) if b["type"] == "child_database"), None)
        after = None
        if first_db is None and blocks:
            after = blocks[-1]["id"]
        elif first_db:
            after = blocks[first_db - 1]["id"]
        log.info("보유주식 제목과 표를 처음 만듭니다.")
        heading = {"object": "block", "type": "heading_2",
                   "heading_2": {"rich_text": [rt(HOLDINGS_HEADING)]}}
        client.append_children(page_id, [heading, _table_block(HOLDINGS_COLUMNS, cells)], after=after)


def _sync_or_create_table(client, page_id, blocks, heading_idx, header, cells) -> None:
    nxt = blocks[heading_idx + 1] if heading_idx + 1 < len(blocks) else None
    if nxt is not None and nxt["type"] == "table":
        stats = sync_table_rows(client, nxt["id"], cells)
        log.info("표 갱신(%s): %s", _block_text(blocks[heading_idx]), stats)
    else:
        log.info("표가 없어 새로 만듭니다: %s", _block_text(blocks[heading_idx]))
        client.append_children(page_id, [_table_block(header, cells)], after=blocks[heading_idx]["id"])


# =============================================================================
# 실행
# =============================================================================

def run(client: Notion, provider: PriceProvider, page_id: str) -> dict:
    started = now_kst()
    log.info("동기화 시작: %s", fmt_kst(started))

    blocks = client.children(page_id)
    dbs = discover_databases(blocks)
    for need in (DIARY_DB, JOURNAL_DB):
        if need not in dbs:
            raise SetupError(f"페이지 아래에서 '{need}' 데이터베이스를 찾지 못했습니다.")
    client.protect(dbs[DIARY_DB], dbs[JOURNAL_DB])     # 읽기 전용

    diaries = load_diaries(client, dbs[DIARY_DB])
    trades, warnings = load_trades(client, dbs[JOURNAL_DB])
    positions, w = apply_and_warn(trades)
    warnings += w

    holdings_id = dbs.get(HOLDINGS_DB)
    if client.dry_run:
        previous = read_previous_prices(client, holdings_id) if holdings_id else {}
    else:
        holdings_id = ensure_holdings_db(client, page_id, holdings_id)
        previous = read_previous_prices(client, holdings_id)

    prices = fetch_prices(provider, list(positions))
    for ticker, price in prices.items():                 # 조회 실패 시 직전 평가단가로 대체
        if price is None and ticker in previous:
            log.warning("%s: 직전 평가단가를 그대로 사용합니다.", ticker)
            prices[ticker] = previous[ticker]
        elif price is None:
            log.warning("%s: 가격을 알 수 없어 매입가를 평가단가로 사용합니다.", ticker)
    rows, totals = H.value_positions(positions, prices)

    stats = {}
    if not client.dry_run:
        stats = sync_holdings_db(client, holdings_id, rows)
        latest = diaries[-1] if diaries else None
        sync_page(client, page_id, stamp=started.strftime("%Y-%m-%d %H:%M KST"), totals=totals, rows=rows,
                  diary=latest, diary_trades=trades_of_diary(latest, trades) if latest else [])
    for msg in warnings:
        log.warning(msg)
    log.info("보유주식 %d종목 · 총평가 %s · 총수익 %s (%s) · DB %s",
             len(rows), H.fmt_won(totals.value), H.fmt_won(totals.profit, True), H.fmt_pct(totals.rate), stats)
    return {"rows": rows, "totals": totals, "warnings": warnings, "stats": stats}


def apply_and_warn(trades: list):
    return H.apply_trades(trades)
