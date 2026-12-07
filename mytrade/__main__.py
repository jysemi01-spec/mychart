"""실행: python -m mytrade [--dry-run] [-v]

환경변수
  NOTION_TOKEN    Notion 내부 통합(Integration) 토큰
  NOTION_PAGE_ID  My Trading Log 페이지 id (URL 끝의 32자리)
"""
from __future__ import annotations

import argparse
import logging
import os
import sys

from . import holdings as H
from .kst import KstFormatter
from .notion_api import Notion, NotionError
from .prices import FdrProvider
from .sync import SetupError, run


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="mytrade", description="My Trading Log 보유주식 동기화")
    parser.add_argument("--dry-run", action="store_true", help="Notion에 쓰지 않고 계산 결과만 출력")
    parser.add_argument("-v", "--verbose", action="store_true")
    args = parser.parse_args(argv)

    handler = logging.StreamHandler()
    handler.setFormatter(KstFormatter("%(asctime)s %(levelname)s %(message)s"))
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO, handlers=[handler])

    token = (os.environ.get("NOTION_TOKEN") or "").strip()
    page_id = (os.environ.get("NOTION_PAGE_ID") or "").strip()
    if not token or not page_id:
        logging.error("NOTION_TOKEN 과 NOTION_PAGE_ID 환경변수가 필요합니다.")
        return 2
    for name, value in (("NOTION_TOKEN", token), ("NOTION_PAGE_ID", page_id)):
        if not value.isascii():   # 토큰 자리에 설명 문구·한글 등을 붙여넣은 경우
            logging.error("%s 값에 영문·숫자가 아닌 문자가 들어 있습니다. 실제 값을 다시 복사해 "
                          "GitHub Secrets를 수정해 주세요.", name)
            return 2
    try:
        result = run(Notion(token, dry_run=args.dry_run), FdrProvider(), page_id.strip())
    except (SetupError, NotionError) as exc:
        logging.error("%s", exc)
        return 1

    if args.dry_run:
        for r in result["rows"]:
            print(f"{r.name}({r.ticker}) {H.fmt_qty(r.qty)} 매입가 {H.fmt_won(r.avg)} "
                  f"평가단가 {H.fmt_won(r.price)} 평가금액 {H.fmt_won(r.value)} "
                  f"수익 {H.fmt_won(r.profit, True)} ({H.fmt_pct(r.rate)}) [{r.category}]")
    return 0


if __name__ == "__main__":
    sys.exit(main())
