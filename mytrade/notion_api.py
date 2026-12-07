"""Notion API 클라이언트 (필요한 호출만 얇게 감쌈).

매매일기·매매일지 데이터베이스는 읽기 전용이다. 해당 DB와 그 안의 페이지 id를
`protect()`로 등록하면, 이후 그 id를 대상으로 하는 모든 쓰기 호출은
ProtectedError로 막힌다.
"""
from __future__ import annotations

import logging
import time
from typing import Iterator, Optional

import requests

log = logging.getLogger(__name__)

BASE_URL = "https://api.notion.com/v1"
NOTION_VERSION = "2022-06-28"


class ProtectedError(RuntimeError):
    """읽기 전용으로 보호된 대상을 수정/삭제하려 할 때 발생."""


class NotionError(RuntimeError):
    pass


def norm_id(value: str) -> str:
    return (value or "").replace("-", "").lower()


class Notion:
    def __init__(self, token: str, session: Optional[requests.Session] = None, dry_run: bool = False):
        self.session = session or requests.Session()
        self.session.headers.update({
            "Authorization": f"Bearer {token}",
            "Notion-Version": NOTION_VERSION,
            "Content-Type": "application/json",
        })
        self.dry_run = dry_run
        self._protected: set[str] = set()

    # ---- 보호 --------------------------------------------------------------
    def protect(self, *ids: str) -> None:
        self._protected.update(norm_id(i) for i in ids if i)

    def _guard(self, target_id: str) -> None:
        if norm_id(target_id) in self._protected:
            raise ProtectedError(f"읽기 전용 대상은 수정할 수 없음: {target_id}")

    # ---- 공통 요청 ---------------------------------------------------------
    def _request(self, method: str, path: str, json: Optional[dict] = None) -> dict:
        url = f"{BASE_URL}{path}"
        for attempt in range(1, 6):
            resp = self.session.request(method, url, json=json, timeout=30)
            if resp.status_code == 429 or resp.status_code >= 500:
                wait = float(resp.headers.get("Retry-After", min(2 ** attempt, 20)))
                log.warning("Notion %s %s -> %s, %.0f초 후 재시도(%d/5)", method, path, resp.status_code, wait, attempt)
                time.sleep(wait)
                continue
            if resp.status_code >= 400:
                raise NotionError(f"Notion {method} {path} -> {resp.status_code}: {resp.text[:500]}")
            return resp.json()
        raise NotionError(f"Notion {method} {path}: 재시도 초과")

    def _write(self, method: str, path: str, json: Optional[dict] = None) -> dict:
        if self.dry_run:
            log.info("[dry-run] %s %s", method, path)
            return {"id": "dry-run", "results": []}
        return self._request(method, path, json)

    # ---- 읽기 --------------------------------------------------------------
    def children(self, block_id: str) -> list:
        out, cursor = [], None
        while True:
            qs = f"?page_size=100" + (f"&start_cursor={cursor}" if cursor else "")
            data = self._request("GET", f"/blocks/{block_id}/children{qs}")
            out.extend(data["results"])
            if not data.get("has_more"):
                return out
            cursor = data["next_cursor"]

    def query_db(self, db_id: str) -> Iterator[dict]:
        cursor = None
        while True:
            body = {"page_size": 100}
            if cursor:
                body["start_cursor"] = cursor
            data = self._request("POST", f"/databases/{db_id}/query", body)  # 조회 전용 POST
            yield from data["results"]
            if not data.get("has_more"):
                return
            cursor = data["next_cursor"]

    def retrieve_db(self, db_id: str) -> dict:
        return self._request("GET", f"/databases/{db_id}")

    # ---- 블록 쓰기 ---------------------------------------------------------
    def update_block(self, block_id: str, payload: dict) -> dict:
        self._guard(block_id)
        return self._write("PATCH", f"/blocks/{block_id}", payload)

    def append_children(self, block_id: str, children: list, after: Optional[str] = None) -> dict:
        self._guard(block_id)
        body = {"children": children}
        if after:
            body["after"] = after
        return self._write("PATCH", f"/blocks/{block_id}/children", body)

    def delete_block(self, block_id: str) -> dict:
        self._guard(block_id)
        return self._write("DELETE", f"/blocks/{block_id}")

    # ---- 데이터베이스/페이지 쓰기 -------------------------------------------
    def create_db(self, parent_page_id: str, title: str, properties: dict) -> dict:
        self._guard(parent_page_id)
        body = {
            "parent": {"type": "page_id", "page_id": parent_page_id},
            "title": [{"type": "text", "text": {"content": title}}],
            "is_inline": True,
            "properties": properties,
        }
        return self._write("POST", "/databases", body)

    def update_db(self, db_id: str, properties: dict) -> dict:
        self._guard(db_id)
        return self._write("PATCH", f"/databases/{db_id}", {"properties": properties})

    def create_page(self, db_id: str, properties: dict) -> dict:
        self._guard(db_id)
        return self._write("POST", "/pages", {"parent": {"database_id": db_id}, "properties": properties})

    def update_page(self, page_id: str, properties: dict) -> dict:
        self._guard(page_id)
        return self._write("PATCH", f"/pages/{page_id}", {"properties": properties})

    def archive_page(self, page_id: str) -> dict:
        self._guard(page_id)
        return self._write("PATCH", f"/pages/{page_id}", {"archived": True})


# ---- 속성/서식 도우미 ------------------------------------------------------------

def plain(rich: list) -> str:
    return "".join(x.get("plain_text") or (x.get("text") or {}).get("content", "") for x in (rich or []))


def prop_text(p: dict) -> str:
    if not p:
        return ""
    return plain(p.get("title") or p.get("rich_text") or [])


def prop_number(p: dict):
    return (p or {}).get("number")


def prop_select(p: dict) -> str:
    sel = (p or {}).get("select")
    return sel["name"] if sel else ""


def prop_date(p: dict) -> str:
    d = (p or {}).get("date")
    return d["start"][:10] if d and d.get("start") else ""


def prop_relation(p: dict) -> list:
    return [r["id"] for r in (p or {}).get("relation", [])]


def rt(text: str, *, link: Optional[str] = None, bold: bool = False, color: str = "default") -> dict:
    item = {"type": "text", "text": {"content": text}}
    if link:
        item["text"]["link"] = {"url": link}
    if bold or color != "default":
        item["annotations"] = {"bold": bold, "color": color}
    return item


def rt_date(day: str) -> dict:
    return {"type": "mention", "mention": {"type": "date", "date": {"start": day}}}


def chunk_rt(text: str, limit: int = 2000) -> list:
    """rich_text 한 조각은 2000자 제한이 있어 나눠서 만든다."""
    return [rt(text[i:i + limit]) for i in range(0, len(text), limit)] or [rt("")]


def rich_sig(items: list) -> tuple:
    """기존/신규 rich_text를 같은 기준으로 비교하기 위한 서명."""
    sig = []
    for it in items or []:
        t = it.get("type")
        link = None
        if t == "mention" and (it.get("mention") or {}).get("type") == "date":
            text = it["mention"]["date"]["start"]
        else:
            text = (it.get("text") or {}).get("content") or it.get("plain_text", "")
            link = ((it.get("text") or {}).get("link") or {}).get("url")
        ann = it.get("annotations") or {}
        sig.append((text, ann.get("color", "default"), bool(ann.get("bold")), link))
    # 같은 서식으로 이어진 조각은 하나로 합쳐 비교
    merged: list = []
    for s in sig:
        if merged and merged[-1][1:] == s[1:]:
            merged[-1] = (merged[-1][0] + s[0],) + s[1:]
        else:
            merged.append(s)
    return tuple(merged)
