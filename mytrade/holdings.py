"""매매기록 -> 보유주식 계산 (순수 로직, 네트워크 없음).

규칙
- 매수: 이미 보유 중이면 보유수량을 더하고 매입가를 수량 가중평균으로 재계산한다.
        보유 중이 아니면 새 종목으로 추가한다.
- 매도: 보유수량에서 매도수량만큼 차감한다. 매입가는 바꾸지 않는다.
        차감 후 0이 되면 그 종목은 보유주식에서 제거한다.
- 매매기록을 (날짜, 입력시각, id) 순으로 처음부터 적용하므로, 몇 번을 실행해도 결과가 같다.
  (새 기록만 순서대로 더 적용한 것과 동일한 결과)
"""
from __future__ import annotations

from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal
from fractions import Fraction
from typing import Iterable, Mapping, Optional

BUY = "매수"
SELL = "매도"


def frac(value) -> Fraction:
    """float 오차 없이 Fraction으로 바꾼다."""
    if isinstance(value, Fraction):
        return value
    return Fraction(str(value))


def round_half_up(value: Fraction, digits: int = 0) -> Decimal:
    q = Decimal(1).scaleb(-digits)
    return (Decimal(value.numerator) / Decimal(value.denominator)).quantize(q, rounding=ROUND_HALF_UP)


@dataclass(frozen=True)
class Trade:
    date: str            # YYYY-MM-DD (매매일지의 날짜)
    created: str         # 입력 시각 (ISO, 같은 날 순서 판단용)
    name: str
    ticker: str
    side: str            # 매수 / 매도
    qty: Fraction
    price: Fraction
    category: str = ""
    reason: str = ""
    page_id: str = ""
    diary_ids: tuple = ()

    def sort_key(self):
        return (self.date, self.created, self.page_id)


@dataclass
class Position:
    name: str
    ticker: str
    qty: Fraction
    avg: Fraction        # 매입가: 1주당 가중평균 매입단가
    category: str = ""


def apply_trades(trades: Iterable[Trade]) -> tuple[dict, list]:
    """매매기록을 시간순으로 적용해 {티커: Position}과 경고 목록을 돌려준다."""
    positions: dict[str, Position] = {}
    warnings: list[str] = []
    for t in sorted(trades, key=Trade.sort_key):
        if t.qty <= 0:
            warnings.append(f"수량이 0 이하라 건너뜀: {t.date} {t.name} {t.side} {t.qty}")
            continue
        if t.side == BUY:
            pos = positions.get(t.ticker)
            if pos is None:
                positions[t.ticker] = Position(t.name, t.ticker, t.qty, t.price, t.category)
            else:
                total = pos.qty + t.qty
                pos.avg = (pos.qty * pos.avg + t.qty * t.price) / total
                pos.qty = total
                pos.name = t.name or pos.name
                pos.category = t.category or pos.category
        elif t.side == SELL:
            pos = positions.get(t.ticker)
            if pos is None:
                warnings.append(f"보유하지 않은 종목의 매도라 건너뜀: {t.date} {t.name}({t.ticker})")
            elif t.qty > pos.qty:
                warnings.append(
                    f"보유수량({pos.qty})보다 많은 매도라 건너뜀: {t.date} {t.name}({t.ticker}) {t.qty}주"
                )
            else:
                pos.qty -= t.qty          # 매입가는 매도로 변경하지 않는다
                if pos.qty == 0:
                    del positions[t.ticker]
        else:
            warnings.append(f"알 수 없는 매수/매도 값 '{t.side}'라 건너뜀: {t.date} {t.name}")
    return positions, warnings


@dataclass
class Row:
    """보유주식 표의 한 행 (표시용으로 반올림된 값)."""
    name: str
    ticker: str
    value: Decimal       # 평가금액
    profit: Decimal      # 수익
    rate: Decimal        # 수익률 (0.0042 = 0.42%)
    qty: Fraction        # 보유수량
    avg: Decimal         # 매입가
    price: Decimal       # 평가단가
    category: str


@dataclass
class Totals:
    value: Decimal
    profit: Decimal
    rate: Decimal
    invested: Decimal


def value_positions(positions: Mapping[str, Position], prices: Mapping[str, Optional[Fraction]]):
    """평가단가(prices)를 적용해 행과 합계를 만든다. 합계는 반올림 전 값으로 계산한다."""
    rows: list[Row] = []
    sum_value = Fraction(0)
    sum_cost = Fraction(0)
    for p in positions.values():
        price = prices.get(p.ticker)
        if price is None:
            price = p.avg
        value = p.qty * price
        cost = p.qty * p.avg
        profit = value - cost
        rate = profit / cost if cost else Fraction(0)
        rows.append(Row(
            name=p.name, ticker=p.ticker,
            value=round_half_up(value), profit=round_half_up(profit),
            rate=round_half_up(rate, 4), qty=p.qty,
            avg=round_half_up(p.avg, 2), price=round_half_up(price, 2),
            category=p.category,
        ))
        sum_value += value
        sum_cost += cost
    total_profit = sum_value - sum_cost
    total_rate = total_profit / sum_cost if sum_cost else Fraction(0)
    totals = Totals(
        value=round_half_up(sum_value), profit=round_half_up(total_profit),
        rate=round_half_up(total_rate, 4), invested=round_half_up(sum_cost),
    )
    return rows, totals


# ---- 표시용 서식 -------------------------------------------------------------

def fmt_won(v: Decimal, signed: bool = False) -> str:
    v = Decimal(v)
    body = f"{abs(v):,.2f}".rstrip("0").rstrip(".") if v != v.to_integral_value() else f"{abs(v):,.0f}"
    sign = "-" if v < 0 else ("+" if signed and v > 0 else "")
    return f"{sign}{body}원"


def fmt_pct(rate: Decimal, signed: bool = True) -> str:
    pct = Decimal(rate) * 100
    sign = "-" if pct < 0 else ("+" if signed and pct > 0 else "")
    return f"{sign}{abs(pct):.2f}%"


def fmt_qty(q: Fraction) -> str:
    return f"{q.numerator}주" if q.denominator == 1 else f"{float(q):g}주"


def to_number(d) -> float | int:
    """Notion number 속성에 넣을 값 (정수면 int)."""
    d = Decimal(d)
    return int(d) if d == d.to_integral_value() else float(d)
