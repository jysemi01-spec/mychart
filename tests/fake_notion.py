"""Notion API를 메모리에서 흉내 내는 테스트용 가짜 서버 (실제 Notion 클래스의 래퍼/보호 로직을 그대로 통과)."""
import itertools
import re

from mytrade.notion_api import Notion


def _norm_rich(items):
    out = []
    for it in items or []:
        it = dict(it)
        if it.get("type") == "mention":
            it["plain_text"] = it["mention"]["date"]["start"]
        else:
            it["plain_text"] = it["text"]["content"]
            it["href"] = (it["text"].get("link") or {}).get("url")
        it.setdefault("annotations", {"bold": False, "color": "default"})
        it["annotations"] = {"bold": False, "color": "default", **it["annotations"]}
        out.append(it)
    return out


class FakeNotion(Notion):
    def __init__(self, page_id="PAGE"):
        super().__init__("token")
        self.page_id = page_id
        self.seq = itertools.count(1)
        self.blocks = {}          # id -> block
        self.kids = {page_id: []}  # parent id -> [child ids]
        self.dbs = {}             # db id -> {"properties": {...}}
        self.db_pages = {}        # db id -> [page dicts]
        self.writes = []          # (method, path)

    # ---- 구성용 -------------------------------------------------------------
    def _id(self, prefix="id"):
        return f"{prefix}{next(self.seq):04d}"

    def add_block(self, parent, type_, content=None, index=None, **extra):
        bid = self._id("b")
        block = {"id": bid, "type": type_, "has_children": False}
        content = dict(content or {})
        if "rich_text" in content:
            content["rich_text"] = _norm_rich(content["rich_text"])
        block[type_] = content
        block.update(extra)
        self.blocks[bid] = block
        self.kids.setdefault(parent, [])
        self.kids[parent].insert(len(self.kids[parent]) if index is None else index, bid)
        return bid

    def add_database(self, title, properties):
        dbid = self._id("db")
        self.dbs[dbid] = {"id": dbid, "properties": properties}
        self.db_pages[dbid] = []
        self.blocks[dbid] = {"id": dbid, "type": "child_database", "child_database": {"title": title}}
        self.kids[self.page_id].append(dbid)
        return dbid

    def add_row(self, dbid, props, created="2026-12-01T00:00:00.000Z"):
        pid = self._id("pg")
        page = {"id": pid, "url": f"https://notion.so/{pid}", "created_time": created,
                "properties": self._norm_props(props)}
        self.db_pages[dbid].append(page)
        return pid

    @staticmethod
    def _norm_props(props):
        out = {}
        for k, v in props.items():
            v = dict(v)
            for key in ("title", "rich_text"):
                if key in v:
                    v[key] = _norm_rich(v[key])
            out[k] = v
        return out

    # ---- 가짜 API -----------------------------------------------------------
    def _request(self, method, path, json=None):
        m = re.match(r"/blocks/([^/?]+)/children", path)
        if method == "GET" and m:
            return {"results": [self.blocks[i] for i in self.kids.get(m.group(1), [])], "has_more": False}
        m = re.match(r"/databases/([^/]+)/query", path)
        if method == "POST" and m:
            return {"results": list(self.db_pages[m.group(1)]), "has_more": False}
        m = re.match(r"/databases/([^/]+)$", path)
        if method == "GET" and m:
            return self.dbs[m.group(1)]
        raise AssertionError(f"읽기 호출이 아님: {method} {path}")

    def _write(self, method, path, json=None):
        self.writes.append((method, path))
        m = re.match(r"/blocks/([^/]+)/children$", path)
        if method == "PATCH" and m:
            parent, after = m.group(1), json.get("after")
            index = None if not after else self.kids[parent].index(after) + 1
            for child in json["children"]:
                bid = self._id("b")
                content = dict(child[child["type"]])
                sub = content.pop("children", [])
                if "rich_text" in content:
                    content["rich_text"] = _norm_rich(content["rich_text"])
                if "cells" in content:
                    content["cells"] = [_norm_rich(c) for c in content["cells"]]
                self.blocks[bid] = {"id": bid, "type": child["type"], child["type"]: content}
                self.kids.setdefault(parent, [])
                self.kids[parent].insert(len(self.kids[parent]) if index is None else index, bid)
                if index is not None:
                    index += 1
                self.kids[bid] = []
                for row in sub:
                    rid = self._id("b")
                    cells = [_norm_rich(c) for c in row["table_row"]["cells"]]
                    self.blocks[rid] = {"id": rid, "type": "table_row", "table_row": {"cells": cells}}
                    self.kids[bid].append(rid)
            return {"results": []}
        m = re.match(r"/blocks/([^/]+)$", path)
        if method == "PATCH" and m:
            block = self.blocks[m.group(1)]
            kind = block["type"]
            for k, v in json[kind].items():
                block[kind][k] = _norm_rich(v) if k == "rich_text" else [_norm_rich(c) for c in v] if k == "cells" else v
            return block
        if method == "DELETE" and m:
            bid = m.group(1)
            for kids in self.kids.values():
                if bid in kids:
                    kids.remove(bid)
            return {}
        if method == "POST" and path == "/databases":
            dbid = self._id("db")
            title = json["title"][0]["text"]["content"]
            # 실제 Notion처럼 열이 비어(기본 제목 열 'Name'만) 만들어지는 상황을 흉내
            self.dbs[dbid] = {"id": dbid, "properties": {"Name": {"id": "title", "type": "title", "name": "Name"}}}
            self.db_pages[dbid] = []
            self.blocks[dbid] = {"id": dbid, "type": "child_database", "child_database": {"title": title}}
            self.kids[json["parent"]["page_id"]].append(dbid)
            return {"id": dbid}
        m = re.match(r"/databases/([^/]+)$", path)
        if method == "PATCH" and m:
            props = self.dbs[m.group(1)]["properties"]
            for name, spec in json["properties"].items():
                if "name" in spec and name in props:          # 열 이름 바꾸기
                    props[spec["name"]] = {**props.pop(name), "name": spec["name"]}
                else:                                          # 열 추가
                    props[name] = {"name": name, "type": next(iter(spec)), **spec}
            return self.dbs[m.group(1)]
        if method == "POST" and path == "/pages":
            dbid = json["parent"]["database_id"]
            pid = self._id("pg")
            self.db_pages[dbid].append({"id": pid, "url": f"https://notion.so/{pid}",
                                        "created_time": "2026-12-07T00:00:00.000Z",
                                        "properties": self._norm_props(json["properties"])})
            return {"id": pid}
        m = re.match(r"/pages/([^/]+)$", path)
        if method == "PATCH" and m:
            for pages in self.db_pages.values():
                for pg in pages:
                    if pg["id"] == m.group(1):
                        if json.get("archived"):
                            pages.remove(pg)
                        else:
                            pg["properties"].update(self._norm_props(json["properties"]))
                        return pg
        raise AssertionError(f"처리되지 않은 쓰기: {method} {path}")
