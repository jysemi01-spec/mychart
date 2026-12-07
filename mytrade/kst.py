"""시간 처리 모듈. 이 프로그램의 모든 시각 표기는 한국 표준시(KST, UTC+9) 기준이다."""
from __future__ import annotations

import logging
from datetime import date, datetime, timedelta, timezone

KST = timezone(timedelta(hours=9), "KST")


def now_kst() -> datetime:
    return datetime.now(KST)


def today_kst() -> date:
    return now_kst().date()


def to_kst(iso: str) -> datetime:
    """Notion이 돌려주는 ISO 8601 문자열(UTC 'Z' 포함)을 KST 시각으로 바꾼다."""
    dt = datetime.fromisoformat(iso.replace("Z", "+00:00"))
    if dt.tzinfo is None:  # 시간대 없는 값은 KST로 간주
        return dt.replace(tzinfo=KST)
    return dt.astimezone(KST)


def fmt_kst(dt: datetime) -> str:
    return dt.astimezone(KST).strftime("%Y-%m-%d %H:%M:%S KST")


class KstFormatter(logging.Formatter):
    """로그 시각도 KST로 출력한다."""

    def formatTime(self, record, datefmt=None):  # noqa: N802
        dt = datetime.fromtimestamp(record.created, KST)
        return dt.strftime(datefmt or "%Y-%m-%d %H:%M:%S") + " KST"
