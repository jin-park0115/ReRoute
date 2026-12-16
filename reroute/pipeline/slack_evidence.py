"""Slack 알림과 근거 답변. 감지 결과를 읽을 때마다 현재 앱 일정과 대조한다."""

import re
from datetime import datetime
from zoneinfo import ZoneInfo

LABELS = {
    "confirmed": "명시적 합의", "proposed": "제안", "clue": "확인 전 단서",
    "inferred": "동의 미확인", "withdrawn": "제안 철회", "conflict": "의견 충돌",
}
# 동행자의 이름이나 사적인 설명을 포함할 수 있는 인용은 일정에 관한 부분만 잘라 쓴다.
_FRAGMENT = re.compile(
    r"(?<![\d-])(?:(?:오전|오후|저녁|밤)\s*)?(?:[01]?\d|2[0-3])(?:시(?:\s*[0-5]?\d분| 반)?|:[0-5]\d)"
    r"(?![\d-])(?:로\s*(?:미루자|하자|정하자))?|취소하지\s*말자|취소하자|그냥\s*가자|원래대로|반대|좋아|좋다|ㅇㅋ|늦게\s*보자|미뤄|오케이|찬성"
)
_VENUE = re.compile(r"(?:(?:공항|호텔|숙소)\s*)?(?:공항|카페|식당|역|터미널|로비|정류장|광장|해변|시장|항구|입구|주차장|편의점)")
_TOPIC = re.compile(r"저녁|점심|아침|카페|식당|항공|비행기|숙소|호텔|렌터카|박물관|공항")
_QUERY = re.compile(r"몇\s*시|언제|어디|장소|정했|정해졌|바뀌|바뀐|바뀌었|바꼈|변경|취소|합의|근거|누가|확정|어떻게\s*됐|무슨\s*일|무슨\s*얘기")


def question(text: str, *, implicit=False) -> bool:
    """기존 일정 편집 명령과 채널 선택은 가로채지 않는다."""
    if re.search(r"읽어\s*줘|지정해|연결해|감지\s*시작|바꿔|추가해|(?:변경|취소|승인|거절)\s*(?:해|할게|하자|해줘)", text):
        return False
    if implicit and not re.search(r"정했|정해졌|합의|어디서\s*(?:만나|보기)|(?:약속|저녁|카페|점심|아침).*(?:몇\s*시|언제|어디|취소됐|바뀌|변경됐)", text):
        return False
    return bool(_QUERY.search(text))


def display_question(text):
    """대화창에는 일정 질문만 남긴다. 이름·링크·붙여 넣은 대화는 저장하지 않는다."""
    safe = re.fullmatch(
        r"(?:(?:슬랙|Slack)(?:에서|으로)?\s*)?(?:(?:저녁|아침|점심|카페|약속|일정|공항|장소)(?:은|는|을|이)?\s*){0,3}"
        r"(?:몇\s*시(?:로|에|야|예요)?\s*(?:정했어|정해졌어|만나|보기로 했어)?|어디(?:야|서 만나|로 정했어)?|"
        r"언제(?:야|로 정했어)?|취소됐어|변경됐어|바뀌었어|누가 정했어)(?:요)?[?？.]?",
        text.strip(), re.IGNORECASE,
    )
    return safe[0] if safe else None


def evidence(event, decision):
    """원문 전체와 외부 사용자 ID는 저장하지 않는다."""
    change = getattr(decision, "schedule_change", None)
    quote = change.quote if change else ""
    text = getattr(event, "text", "") or ""
    hit = _FRAGMENT.search(quote) if quote and quote in text else None
    author = getattr(event, "author", "") or ""
    alias = author if re.fullmatch(r"동행자(?:[A-Z]|-[0-9a-f]{4})", author) else "동행자"
    # "좋아" 같은 짧은 인용이 별개 주제에 붙어 있으면 직접 동의로 볼 수 없다.
    short = re.fullmatch(r"좋아|좋다|좋지|좋음|좋네|굿|괜찮아|괜찮음|괜찮지|괜춘|상관\s*없", quote)
    unrelated = bool(short and text.strip(" !.~ㅋㅎ👍") != quote and
                     not re.search(r"\d+\s*시|\d+:\d+|약속|일정|시간|나도|나는|난\s|그렇게|그때", text))
    return {"alias": alias, "quote": hit[0] if hit and not unrelated else "", "at": event.occurred_at,
            "source": event.source_record_id, "uncertain": unrelated}


def _time(value, zone):
    if not value:
        return None
    t = value if isinstance(value, datetime) else datetime.fromisoformat(value)
    return t.astimezone(zone) if t.tzinfo else t.replace(tzinfo=zone)


def _email(session, item, after):
    """이 여행에서 이미 처리한 동일 항목·시각의 검증된 변경 메일만 연결한다."""
    if not item or not after:
        return False
    for step in reversed(session.get("steps", [])):
        event = session.get("events", {}).get(step["after_event"])
        if not event or event.source != "email" or not event.sender_verified:
            continue
        if event.trip_id != session["state"].trip_id or step["decision"] in ("hold", "ignore_sensitive", "ignore_private"):
            continue
        target = getattr(event, "item_id", None)
        if not target and event.type == "flight_arrival_changed" and event.flight:
            flights = [i.id for i in session["state"].items
                       if i.type == "flight" and getattr(i, "flight", None) == event.flight]
            target = flights[0] if len(flights) == 1 else None
        if target == item.id:
            return event.after == after
    return False


def _phase(row, previous, proof):
    why = row.get("why") or ""
    if "거둠" in why or "단념" in why:
        return "withdrawn"
    if "반대" in why or proof.get("ambiguous"):
        return "conflict"
    if row.get("ask") or proof.get("uncertain"):
        return "inferred"
    if (previous and previous["status"] == "proposed"
            and row["status"] == "proposed" and previous.get("who") != row.get("who")
            and (previous["change"], previous["after"]) != (row["change"], row["after"])):
        return "conflict"
    return row["status"]


def notices(session, rows, proofs, channel, targets=None):
    """한 항목의 현재 판단 한 건만 보인다. 같은 제안의 ask·settled_by 갱신도 재평가한다."""
    state = session["state"]
    zone = ZoneInfo(state.tz)
    items = {i.id: i for i in state.items}
    latest = {}
    prior, anchors = {}, {}
    for row in rows:
        origin = proofs.get(row["event_id"])
        if not origin:
            continue
        item = items.get(row["item_id"])
        if row["item_id"] and not item:
            continue
        place = row.get("place") or (row["item"] if row["change"] == "new" else "")
        place = place if _VENUE.fullmatch(place) else ""
        after = _time(row["after"], zone)
        key = item.id if item else (place, after)
        proof = origin if row.get("ask") else proofs.get(row.get("settled_by"), origin)
        phase = _phase(row, prior.get(key), proof)
        # 같은 합의를 반복한 동안만 처리 결과를 공유한다. 정정 뒤 재합의는 다시 확인한다.
        prev = prior.get(key)
        if (not prev or phase != "confirmed" or latest[key][0]["phase"] != "confirmed"
                or (prev["change"], prev["after"]) != (row["change"], row["after"])):
            anchors[key] = row["event_id"]
        prior[key] = row
        if row["change"] == "new" and item is None:
            item = items.get(session.get("slack_added", {}).get(key))
        title = getattr(item, "name", None) or place or "새 약속"
        if item and item.type == "flight":
            title = "항공편 " + (getattr(item, "flight", "") or "")
        app = _time(getattr(item, "at", None) or getattr(item, "arrive", None), zone)
        at = _time(proof["at"], zone)
        date = app or after
        different = bool(date and at.date() != date.date())
        app_text = app.strftime("%H:%M") if app else ("미등록" if not item else "시각 미상")
        if item and item.status == "cancelled":
            app_text = "취소됨"
        if phase == "withdrawn":
            value = "철회됨"
        elif phase == "conflict":
            value = "재확인 필요"
        elif row["change"] == "cancelled":
            value = "취소"
        elif after:
            value = after.strftime("%Y/%m/%d %H:%M" if not app or app.date() != after.date() else "%H:%M")
        else:
            value = "시각 미확인"
        summary = f"Slack {value} / 앱 {app_text}"
        if different and app:
            summary += f" · 앱 기준일 {app:%Y-%m-%d}"
        citation = f"#{channel} · {proof['alias']} · {at:%Y-%m-%d %H:%M} ({state.tz})"
        if proof["quote"]:
            citation += f" · “{proof['quote']}”"
        if phase not in ("conflict", "withdrawn") and _email(session, item, after):
            citation += " · 검증된 메일과 일치"
        label = LABELS[phase]
        if row["change"] == "cancelled" and phase in ("confirmed", "proposed", "clue", "inferred"):
            label = "취소 · " + label
        latest.pop(key, None)
        notice = {"title": title, "phase": phase, "change": row["change"], "label": label,
                  "summary": summary, "evidence": citation, "place": place}
        latest[key] = (notice, row, proofs.get(row.get("settled_by", row["event_id"])))
    if targets is not None:
        # 원문 ID는 서버에서만 사용한다. 표시할 최신 알림과 같은 순서로 검증 대상을 넘긴다.
        targets.extend((row, proof, anchors[key]) for key, (_, row, proof) in reversed(latest.items()))
    return [notice for notice, _, _ in reversed(latest.values())]


def answer(text, entries):
    topic = _TOPIC.search(text)
    if topic:
        word = {"비행기": "항공", "호텔": "숙소"}.get(topic[0], topic[0])
        entries = [n for n in entries if word in n["title"] or word in n["place"] or f"“{word} " in n["evidence"]]
    if not entries:
        return "Slack에서 확인한 근거가 없어요. 채널과 약속 이름을 알려 주실래요?"
    if len(entries) != 1:
        names = ", ".join(n["title"] for n in entries[:3])
        return f"{names} 중 어떤 약속을 말씀하시나요?"
    n = entries[0]
    lines = [f"{n['title']} · {n['label']}", n["summary"]]
    if n["phase"] == "conflict":
        lines.append("의견이 엇갈려요. 마지막으로 합의한 내용을 확인해 주실래요?")
    elif n["phase"] == "inferred":
        lines.append("반대 없이 화제가 바뀌었지만 명시적인 동의는 없어요. 합의한 내용이 맞나요?")
    elif n["phase"] == "withdrawn":
        lines.append("앞선 제안은 더 이상 유효하지 않아요.")
    elif n["phase"] != "confirmed":
        lines.append("아직 합의가 확인되지 않았어요.")
    if "취소" in text and n["phase"] not in ("conflict", "withdrawn"):
        if n["change"] != "cancelled":
            lines.append("취소에 합의한 근거는 없어요.")
        elif n["phase"] == "confirmed":
            lines.append("Slack에서 취소에 합의했어요.")
        else:
            lines.append("취소 이야기는 나왔지만 확정되지는 않았어요.")
    if re.search(r"어디|장소", text):
        lines.append(f"대화에 나온 장소는 {n['place']}예요." if n["place"] else "장소 근거가 없어요. 어디서 만나기로 했나요?")
    lines.append(n["evidence"])
    return "\n".join(lines)


def invalidate_edit(rows, proofs, event):
    """같은 원문이 수정되면 그 글과 해당 제안에 이어진 동의는 다시 판단한다."""
    old = {key for key, proof in proofs.items() if proof["source"] == event.source_record_id}
    if not old:
        return
    keep = []
    invalid = set()
    for row in rows:
        key = (row["item_id"], row["after"], row["change"])
        if row["event_id"] in old or row.get("settled_by") in old:
            invalid.add(key)
        elif key not in invalid:
            keep.append(row)
    rows[:] = keep


def check_agreement(rows, event, proofs):
    """시간이 다르거나 어느 제안에 답했는지 모호하면 확정으로 표시하지 않는다."""
    if not rows:
        return
    row = next((r for r in reversed(rows) if r.get("settled_by", r["event_id"]) == event.event_id), None)
    if not row or row["status"] != "confirmed":
        return
    proof = proofs[event.event_id]
    text = event.text or ""
    time = re.search(r"(?<!\d)([01]?\d|2[0-3]):([0-5]\d)(?!\d)", text)
    if time and row["after"]:
        after = datetime.fromisoformat(row["after"])
        if (int(time[1]), int(time[2])) != (after.hour, after.minute):
            proof.update(ambiguous=True, quote="")
    # #141과 같은 기준으로 본문 답변은 본문만, 스레드 답변은 원글과 같은 스레드만 비교한다.
    thread = getattr(event, "thread", None)
    candidates = set()
    for prior in rows:
        if prior is row:
            break
        if prior.get("thread") != thread and not (thread and prior.get("root") == thread):
            continue
        key = (prior["item_id"], prior["change"], prior["after"], prior.get("place"))
        if prior["status"] == "proposed":
            candidates.add(key)
        elif prior["status"] == "confirmed" or any(w in (prior.get("why") or "") for w in ("거둠", "단념")):
            candidates.discard(key)
    if len(candidates) > 1 and not re.search(r"\d+\s*시|\d+:\d+", text):
        proof["ambiguous"] = True
    if row.get("settled_by") and not proof["quote"] and not proof.get("ambiguous") and not proof.get("uncertain"):
        fragment = proofs.get(row["event_id"], {}).get("quote")
        if fragment and fragment in text:
            proof["quote"] = fragment
