"""Slack 알림과 근거 답변. 감지 결과를 읽을 때마다 현재 앱 일정과 대조한다."""

import re
from datetime import datetime
from zoneinfo import ZoneInfo

from reroute.gates import local_slack
from reroute.pipeline import slack_guide

LABELS = {
    "confirmed": "명시적 합의", "proposed": "제안", "clue": "확인 전 단서",
    "inferred": "동의 미확인", "withdrawn": "제안 철회", "conflict": "의견 충돌",
}
# 동행자의 이름이나 사적인 설명을 포함할 수 있는 인용은 일정에 관한 부분만 잘라 쓴다.
_FRAGMENT = re.compile(
    r"싫어|싫은데|싫음|안\s*돼|ㄴㄴ|"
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


def evidence(event, decision, rows=()):
    """원문 전체와 외부 사용자 ID는 저장하지 않는다."""
    change = getattr(decision, "schedule_change", None)
    quote = change.quote if change else ""
    text = getattr(event, "text", "") or ""
    hit = _FRAGMENT.search(quote) if quote and quote in text else None
    # 재합의 답변은 필터가 "그래"만 인용하거나 같은 제안에 settled_by만 붙일 수 있다.
    settled = any(r.get("settled_by") == event.event_id and r["status"] == "confirmed" for r in rows)
    if not hit and (settled or (change and getattr(change, "status", None) == "confirmed")):
        hit = re.fullmatch(r"그래|응|네|맞아|알겠어", quote) if quote and quote in text else None
        if not hit and settled:
            hit = _FRAGMENT.search(text)
    author = getattr(event, "author", "") or ""
    alias = author if re.fullmatch(r"동행자(?:[A-Z]|-[0-9a-f]{4})", author) else "동행자"
    # "좋아" 같은 짧은 인용이 별개 주제에 붙어 있으면 직접 동의로 볼 수 없다.
    short = re.fullmatch(r"좋아|좋다|좋지|좋음|좋네|굿|괜찮아|괜찮음|괜찮지|괜춘|상관\s*없", quote)
    unrelated = bool(short and text.strip(" !.~ㅋㅎ👍") != quote and
                     not re.search(r"\d+\s*시|\d+:\d+|약속|일정|시간|나도|나는|난\s|그렇게|그때", text))
    return {"alias": alias, "quote": hit[0] if hit and not unrelated else "", "at": event.occurred_at,
            "source": event.source_record_id, "thread": getattr(event, "thread", None), "uncertain": unrelated}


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
    if row.get("user_pick"):
        return "confirmed"  # 루티 안내에서 사용자가 직접 고른 변경: 확인 카드를 띄운다(승인해야 반영)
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
        app = _time(getattr(item, "at", None) or getattr(item, "pickup_at", None)
                    or getattr(item, "arrive", None) or getattr(item, "checkin_until", None), zone)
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
        if row.get("trip_check"):
            summary += f" · {row['trip_check']}"
        citation = f"#{channel} · {proof['alias']} · {at:%Y-%m-%d %H:%M} ({state.tz})"
        if proof["quote"]:
            citation += f" · “{proof['quote']}”"
        if phase not in ("conflict", "withdrawn") and _email(session, item, after):
            citation += " · 검증된 메일과 일치"
        label = LABELS[phase]
        if row["change"] == "cancelled" and phase in ("confirmed", "proposed", "clue", "inferred"):
            label = "취소 · " + label
        if shown := local_slack.note(row):  # 로컬 모델이 바꾸거나 새로 읽은 판단은 그렇다고 알린다
            label += f" · {shown}"
        latest.pop(key, None)
        notice = {"title": title, "phase": phase, "change": row["change"], "label": label,
                  "summary": summary, "evidence": citation, "place": place}
        if row.get("kept"):
            notice["label"] += " · 그대로 두기로 함"
        elif row.get("user_pick"):
            notice["label"] += " · 사용자가 고름"
        if row.get("answered"):
            notice["label"] += " · 사용자가 시각을 고름"
        elif row.get("question") and phase in ("clue", "proposed", "inferred"):
            # 결정이 필요한 것은 루티가 사용자에게 묻는다(시각 후보가 있으면 고르기). 고른 값도 확인 카드를 거친다
            notice["question"] = row["question"]
            notice["options"] = [{"value": v, "label": _time(v, zone).strftime("%m/%d %H:%M")} for v in row.get("options", ())]
        # 합의되지 않은 제안(대답 없음·반대·단서·철회)은 화면에서 침묵한다. 채팅으로 물으면 답할 수 있게 기록은 둔다.
        # 합의했는데 시각만 고르는 질문(confirm)과 항공편 소식 질문(제안이 아님)은 보인다
        notice["quiet"] = phase != "confirmed" and not (row.get("question") and (row.get("confirm") or not row.get("options")))
        if not row.get("kept") and not row.get("answered") and "question" not in notice:
            _guide(notice, row, proofs, origin, proof, app_text, after, item, prev)
        latest[key] = (notice, row, proofs.get(row.get("settled_by", row["event_id"])))
    if targets is not None:
        # 원문 ID는 서버에서만 사용한다. 표시할 최신 알림과 같은 순서로 검증 대상을 넘긴다.
        targets.extend((row, proof, anchors[key]) for key, (_, row, proof) in reversed(latest.items()))
    return [notice for notice, _, _ in reversed(latest.values())]


def _guide(notice, row, proofs, origin, proof, app_text, after, item, prev=None):
    """루티가 이 알림을 자연스러운 말로 알리고(Gemma, 없으면 틀 문장) 아직 결정되지 않았으면 고를 거리를 붙인다.
    반대·의견 충돌 줄은 반대한 사람의 줄이라 제안한 사람은 같은 일정의 앞 줄(prev)에서 찾는다."""
    proposer = row.get("proposal_event_id") or (prev["event_id"] if prev and notice["phase"] == "conflict" else None)
    first = proofs.get(proposer) or origin
    later = proof if proof is not first else (origin if origin is not first else None)
    who, responder = first["alias"], (later or {}).get("alias")
    if item is not None and item.type in ("rental", "flight", "hotel"):
        notice["card_kind"] = "vendor"
    picks = slack_guide.options(row, item, after) if notice["phase"] in slack_guide.OPEN else []
    # 고를 것이 있을 때만 묻는다: 확정 카드(승인·거절)나 "바꾸기·취소하기" 버튼. "확인했어요"만 있으면 묻지 않는다
    asks = notice["phase"] == "confirmed" or any(p["value"] != slack_guide.KEEP for p in picks)
    told = slack_guide.facts(notice, row, who, responder, app_text, after)
    fallback = slack_guide.template(notice, row, who, responder, after, asks)
    key = (row["event_id"], row.get("settled_by"), notice["phase"], row.get("after"), row.get("user_pick"))
    notice["question"] = slack_guide.text(key, told, fallback, row.get("settled_by") or row["event_id"], asks)
    if notice["phase"] == "confirmed":  # 루티 채팅에서 GPT가 물을 때 쓸 판정 값(원문 없음)
        notice["_ask"] = (slack_guide.ask_facts(notice, row, app_text, after), slack_guide.ask_template(notice, row, after))
    notice["guided"] = True
    notice.pop("card_kind", None)
    if picks:
        notice["options"] = picks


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
        lines.append("의견이 엇갈려 앱 일정은 그대로예요. 대화를 확인해 주세요.")
    elif n["phase"] == "inferred":
        lines.append("반대 없이 화제가 바뀌었지만 명시적인 동의는 없어요. 합의한 내용이 맞나요?")
    elif n["phase"] == "withdrawn":
        lines.append("앞선 제안은 더 이상 유효하지 않아요.")
    elif n["phase"] != "confirmed":
        lines.append("아직 합의가 확인되지 않았어요.")
    if n.get("question") and not n.get("guided"):  # 루티 안내 문장은 화면 알림에만(채팅 답은 근거 한 사람만 인용)
        lines.append(n["question"])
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
    invalidate_source(rows, proofs, event.source_record_id)


def invalidate_source(rows, proofs, source_id):
    old = {key for key, proof in proofs.items() if proof["source"] == source_id}
    invalidate_events(rows, old)


def invalidate_events(rows, old):
    """사라지거나 바뀐 근거에 기대는 합의도 함께 거둔다."""
    if not old:
        return
    keep = []
    invalid = set()
    for row in rows:
        key = (row["item_id"], row["after"], row["change"])
        if row["event_id"] in old or row.get("settled_by") in old or row.get("proposal_event_id") in old:
            invalid.add(key)
        elif key not in invalid:
            keep.append(row)
    rows[:] = keep
