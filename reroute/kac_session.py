"""#188의 소유자 격리와 revision을 이용하는 단일 감시 서버 전용 저장소."""

import json
import os
import tempfile
import time
from pathlib import Path
from uuid import uuid4

import httpx
from dotenv import load_dotenv

from reroute.kac import KST

SCENARIO = "kac-monitor-v1"


class SessionStore:
    def __init__(self, path):
        self.path = Path(path)
        self.url = os.environ["SUPABASE_URL"].rstrip("/")
        self.key = os.environ["SUPABASE_PUBLISHABLE_KEY"]
        if not self.url.startswith("https://") or not self.key.startswith("sb_publishable_"):
            raise ValueError("Supabase 설정을 확인하세요.")
        self.rows = {}
        self.free = []

    def _auth(self, previous=None):
        route = "token?grant_type=refresh_token" if previous else "signup"
        body = {"refresh_token": previous["refresh"]} if previous else {"data": {}}
        r = httpx.post(self.url + "/auth/v1/" + route, headers={"apikey": self.key}, json=body, timeout=10)
        r.raise_for_status()
        data = r.json()
        owner = data["user"]["id"]
        if not data["user"].get("is_anonymous") or (previous and owner != previous["owner"]):
            raise ValueError("감시 계정이 일치하지 않습니다.")
        session = {
            "url": self.url,
            "owner": owner,
            "refresh": data["refresh_token"],
            "access": data["access_token"],
            "expires": data["expires_at"],
        }
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(mode="w", dir=self.path.parent, delete=False) as f:
            json.dump(session, f)
        os.replace(f.name, self.path)
        return session

    def _request(self, method, params, body=None):
        session = json.loads(self.path.read_text())
        if session["url"] != self.url:
            raise ValueError("감시 세션의 프로젝트가 다릅니다.")
        if session["expires"] <= time.time() + 90:
            session = self._auth(session)
        headers = {
            "apikey": self.key,
            "Authorization": "Bearer " + session["access"],
            "Prefer": "return=representation",
        }
        r = httpx.request(
            method,
            self.url + "/rest/v1/trip_memory",
            params=params,
            headers=headers,
            json=body,
            timeout=8,
            follow_redirects=False,
        )
        r.raise_for_status()
        result = r.json()
        if any(row["user_id"] != session["owner"] or row["scenario_id"] != SCENARIO for row in result):
            raise ValueError("감시 저장소 소유자를 확인하세요.")
        return result

    def provision(self):
        # 서버 설치 시 명시적으로 한 번만 실행한다. 갱신 실패로 계정을 교체하지 않는다.
        if self.path.exists():
            rows = self._request("GET", {"scenario_id": "eq." + SCENARIO, "limit": 1})
            if rows:
                return
        else:
            self._auth()
        self._request("POST", {}, {"scenario_id": SCENARIO, "memory": {"key": "budget", "used": 0}})

    def _load(self, day, *, clean=True):
        rows = {}
        offset = 0
        while True:
            page = self._request(
                "GET", {"scenario_id": "eq." + SCENARIO, "order": "id", "offset": offset, "limit": 200}
            )
            for row in page:
                key = row["memory"]["key"]
                if key in rows:
                    raise ValueError("감시 저장소에 중복 행이 있습니다.")
                rows[key] = row
            if len(page) < 200:
                break
            offset += len(page)
        budget = rows["budget"]["memory"]
        self.rows = rows
        # 삭제 권한 없이 지난 운항편의 식별자와 내용을 비우고 다음 예약 때 행을 재사용한다.
        expired = [k for k in rows if k != "budget" and k[:8] < day]
        if clean:
            for key in expired:
                self._save(key, {"key": "free-" + uuid4().hex}, day)
        self.free = [k for k in rows if k.startswith("free-")]
        return {
            "used": budget["used"] if budget.get("day") == day else 0,
            "watches": [
                v["memory"]["watch"] for k, v in rows.items() if "watch" in v["memory"] and k[:8] >= day
            ],
        }

    def _save(self, key, memory, day):
        old = self.rows.get(key)
        if not old:
            result = self._request("POST", {}, {"scenario_id": SCENARIO, "memory": memory})
        else:
            result = self._request(
                "PATCH",
                {
                    "id": "eq." + old["id"],
                    "scenario_id": "eq." + SCENARIO,
                    "revision": f"eq.{old['revision']}",
                },
                {"memory": memory, "revision": old["revision"] + 1},
            )
        if len(result) != 1:
            self._load(day, clean=False)
            raise ValueError("감시 서버의 저장 버전이 변경됐습니다.")
        self.rows.pop(key, None)
        self.rows[memory["key"]] = result[0]

    def call(self, op, now, **fields):
        day = now.astimezone(KST).strftime("%Y%m%d")
        if op == "load":
            return self._load(day)
        if op == "save":
            key = fields["flight_id"]
            slot = self.free[-1] if self.free and key not in self.rows else key
            self._save(slot, {"key": key, "watch": fields["payload"]}, day)
            if slot != key:
                self.free.pop()
            return True
        if op != "reserve":
            raise ValueError(op)
        b = self.rows["budget"]["memory"]
        used = b["used"] if b.get("day") == day else 0
        allowed = used < fields["cap"] and now.timestamp() - b.get("last", 0) >= 1
        if allowed:
            used += 1
            self._save("budget", {"key": "budget", "day": day, "used": used, "last": now.timestamp()}, day)
        return {"used": used, "reserved": allowed}


if __name__ == "__main__":
    load_dotenv()
    store = SessionStore(os.environ.get("KAC_SESSION_FILE") or "runs/gmail/kac-session.json")
    store.provision()
    print("감시 계정과 호출량 저장소가 준비됐습니다.")
