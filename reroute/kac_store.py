"""공항 감시 상태와 일일 호출권. 메일 본문, 회원 ID, 여행 설정은 저장하지 않는다."""

import json
import os
import sqlite3
from contextlib import closing
from pathlib import Path

import httpx

from reroute.kac import KST


class Supabase:
    def __init__(self):
        url = os.environ["SUPABASE_URL"].rstrip("/")
        if not url.startswith("https://"):
            raise ValueError("Supabase HTTPS 주소가 필요합니다.")
        self.url = url + "/rest/v1/rpc/kac_monitor"
        self.key = os.environ["SUPABASE_PUBLISHABLE_KEY"]
        self.token = os.environ["KAC_DB_TOKEN"]

    def call(self, op, now, **fields):
        r = httpx.post(
            self.url,
            headers={"apikey": self.key},
            timeout=5,
            follow_redirects=False,
            json={"op": op, "p_token": self.token, **fields},
        )
        r.raise_for_status()
        return r.json()


class Local:
    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.path)) as db:
            db.executescript("""
              create table if not exists watch(id text primary key, value text);
              create table if not exists budget(day text primary key, used integer, last_call real);
            """)

    def call(self, op, now, **fields):
        day = now.astimezone(KST).strftime("%Y%m%d")
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("begin immediate")
            if op == "save":
                db.execute(
                    "insert or replace into watch values(?,?)",
                    (fields["flight_id"], json.dumps(fields["payload"])),
                )
                return True
            row = db.execute("select used,last_call from budget where day=?", (day,)).fetchone()
            used, last = row or (0, 0)
            if op == "load":
                db.execute("delete from watch where substr(id,1,8) < ?", (day,))
                db.execute("delete from budget where day < ?", (day,))
                return {
                    "used": used,
                    "watches": [json.loads(r[0]) for r in db.execute("select value from watch")],
                }
            if op != "reserve":
                raise ValueError(op)
            allowed = used < fields["cap"] and now.timestamp() - last >= 1
            if allowed:
                used += 1
                db.execute("insert or replace into budget values(?,?,?)", (day, used, now.timestamp()))
            return {"used": used, "reserved": allowed}
