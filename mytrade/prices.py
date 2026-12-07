"""현재 1주당 가격(평가단가) 조회 — FinanceDataReader 사용.

pip 패키지 이름은 `finance-datareader`, import 이름은 `FinanceDataReader`로 서로 다르다.
`DataReader(티커, 시작일)`의 마지막 종가(Close)를 최신 가격으로 쓴다. 장중에는 직전 체결가가,
휴장일에는 마지막 거래일 종가가 들어온다. 조회에 실패한 종목은 None을 돌려주고,
sync 단계에서 보유주식 DB의 이전 평가단가 -> 매입가 순으로 대체한다.
"""
from __future__ import annotations

import logging
import time
from datetime import timedelta
from fractions import Fraction
from typing import Optional, Protocol

from .kst import today_kst

log = logging.getLogger(__name__)


class PriceProvider(Protocol):
    def get(self, ticker: str) -> Optional[Fraction]: ...


def _parse_price(raw) -> Optional[Fraction]:
    if raw is None:
        return None
    text = str(raw).replace(",", "").strip()
    try:
        value = Fraction(text)
    except (ValueError, ZeroDivisionError):
        return None
    return value if value > 0 else None


class FdrProvider:
    """FinanceDataReader로 최신 종가를 조회한다."""

    def __init__(self, lookback_days: int = 20, retries: int = 3):
        self.lookback_days = lookback_days   # 연휴가 길어도 직전 거래일이 들어오도록 넉넉히
        self.retries = retries

    def get(self, ticker: str) -> Optional[Fraction]:
        import FinanceDataReader as fdr      # pip 이름(finance-datareader)과 import 이름이 다름

        start = (today_kst() - timedelta(days=self.lookback_days)).isoformat()
        for attempt in range(1, self.retries + 1):
            try:
                df = fdr.DataReader(ticker, start)
                if df is not None and not df.empty:
                    close = df["Close"].dropna()
                    if not close.empty:
                        return _parse_price(float(close.iloc[-1]))
                return None
            except Exception as exc:  # 네트워크/파싱 오류는 재시도 후 포기
                log.debug("시세 조회 실패(%s, %d/%d): %s", ticker, attempt, self.retries, exc)
                time.sleep(min(2 ** attempt, 8) * 0.5)
        return None


def fetch_prices(provider: PriceProvider, tickers) -> dict:
    prices: dict[str, Optional[Fraction]] = {}
    for ticker in tickers:
        price = provider.get(ticker)
        if price is None:
            log.warning("현재가를 가져오지 못함: %s", ticker)
        prices[ticker] = price
    return prices
