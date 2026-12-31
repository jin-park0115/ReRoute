"""#161. Slack 합의는 앱 일정의 사본으로만 계산하고, 확인 순간에 다시 검사한다."""

import re
from contextlib import nullcontext
from datetime import datetime, timedelta
from uuid import uuid4
from zoneinfo import ZoneInfo

from reroute.gates import channel_filter, resolver
from reroute.pipeline import slack_evidence, slack_guide, slack_watch
from reroute.tools import resolve, schedule, weather
from reroute.tools.timeutil import as_utc, parse_aware

PREFIX = "SLK-"
CHOICE = "SLQ-"  # 루티 질문의 고르기 버튼. 원문 ID 대신 서버에만 둔 번호를 보낸다
STALE = "대화 근거나 일정이 달라져서 적용하지 않았어요. 최신 알림을 확인해 주세요."
WEATHER_HOLD = "날씨 때문에 시간 변경을 보류해요"
RULINGS = 100  # 세션에 남기는 Conflict Resolver 판정 기록(나중에 저장소로, #209 4단계)


def _weather(state, item, change, after, now):
    """일반 채팅과 같은 날씨 검사(#266): 옮길 시각에 이동 제한이면 (사유, True). 취소·새 약속은 보지 않는다."""
    if not item or change != "changed" or not after:
        return "", False
    return weather.option_check(state, item, after, now)


def _trial(state, item, change, after, title, now):
    """허용된 작업을 서버가 결정한다. 채널 메시지나 브라우저에서 실행 명령을 받지 않는다."""
    if change == "new" and not item and after:
        return schedule.add_item(state, {"name": title, "at": after.isoformat()}, now)
    if not item or change not in ("changed", "cancelled"):
        return schedule.Result(False, "어느 약속인지 확인해야 해요.")
    if item.type != "appointment":
        return schedule.Result(False, "업체 예약은 Slack 대화로 변경할 수 없어요.")
    if item.status == "cancelled":
        return schedule.Result(False, "앱에서 이미 취소한 약속이에요.")
    if item.id in state.traveler.get("must_keep", []):
        return schedule.Result(False, "꼭 지킬 일정이라 그대로 두었어요.")
    if not getattr(item, "at", None) or as_utc(parse_aware(item.at)) <= as_utc(now):
        return schedule.Result(False, "시작 시각이 지났거나 확인되지 않는 약속이에요.")
    if change == "cancelled":
        return schedule.remove_item(state, item.id)
    if not after:
        return schedule.Result(False, "바꿀 시각을 확인해야 해요.")
    if as_utc(parse_aware(item.at)) == as_utc(after):
        return schedule.Result(False, "이미 앱 일정과 같아요.")
    return schedule.edit_item(state, item.id, {"at": after.isoformat()}, now, item.revision)


def _preview(result, change):
    if change == "cancelled":
        return "앱에서 이 약속만 취소해요. 다른 일정과 업체 예약은 그대로예요."
    notes = [] if result.state.schedule_log[-1]["item_id"] in result.at_risk else ["겹치는 일정은 없어요."]
    if result.risk_note:
        notes.append(result.risk_note.strip())
    notes.extend(c.step for c in result.conflicts)
    if result.knock_on:
        notes.append(result.knock_on.strip().replace("\n", " "))
    return " ".join(notes)


def _half_note(evidence, item, after, now):
    """대화에 오전·오후 말이 없는데 한쪽으로 읽었으면 승인 카드에서 묻는다. 원래 시각 근처로 옮기거나 다른 쪽이 이미 지났으면 분명하다."""
    if re.search(r"오전|오후|새벽|아침|점심|낮|저녁|밤", evidence):
        return ""
    said = {int(m[1]) for m in re.finditer(r"(?<![\d:])([1-9]|1[01])\s*시(?!간)", evidence)}
    other = after + timedelta(hours=12 if after.hour < 12 else -12)
    if after.hour % 12 not in said or as_utc(other) <= as_utc(now):
        return ""
    at = getattr(item, "at", None)
    if at and abs(as_utc(after) - as_utc(parse_aware(at))) <= timedelta(hours=3):
        return ""
    return f"{slack_guide.spoken(after)}인가요, {slack_guide.spoken(other)}인가요? 대화에 오전·오후 말이 없어 {slack_guide.spoken(after)}로 읽었어요. 맞을 때만 승인해 주세요. "


def _build(session, now):
    """미리 본 내용이 같을 때만 카드 번호를 재사용한다. 계산 사본은 요청 밖에 보관하지 않는다."""
    targets = []
    panel = slack_watch.snapshot(session, targets)
    state = session["state"]
    watch = session.get("slack_watch")
    channel = panel["channel_id"]
    if panel["ticket"]:
        clock = datetime.now(ZoneInfo(state.tz)) if panel["live"] else now.astimezone(ZoneInfo(state.tz))
        panel.update(today=clock.date().isoformat(), timezone=state.tz)
    generation = watch.generation if watch else "replay"
    previous = session.get("slack_pending", {})
    pending, trials = {}, {}
    old_choices = {v: k for k, v in session.get("slack_choices", {}).items()}
    held = {}  # 날씨 때문에 거둔 카드 번호 → 사유(승인 버튼을 누른 카드에 이유를 알려 주려고)
    choices = {}
    versions = tuple((i.id, i.revision, i.status, getattr(i, "at", None), getattr(i, "pickup_at", None),
                      getattr(i, "arrive", None), getattr(i, "checkin_until", None)) for i in state.items)
    for notice, (row, proof, anchor) in zip(panel["notices"], targets, strict=True):
        for option in notice.get("options", ()):
            key = (state.trip_id, generation, row["event_id"], option.pop("value"))
            option["choice_id"] = old_choices.get(key) or CHOICE + uuid4().hex
            choices[option["choice_id"]] = key
        if notice["phase"] != "confirmed":
            continue
        item = next((i for i in state.items if i.id == row["item_id"]), None)
        change = row["change"]
        after = parse_aware(row["after"]).astimezone(ZoneInfo(state.tz)) if row["after"] else None
        target = row["item_id"] or (notice["place"], after)
        outcome = (channel, target, change, after, anchor)
        resolved = session.get("slack_resolved", {}).get(outcome)
        if watch and watch.recovery and anchor in watch.recovery.declined:
            resolved = "declined"
        if resolved:
            notice["resolution"] = resolved
            continue
        if panel["error"] or (watch and not panel["active"]):
            notice["blocked"] = "감지 상태를 다시 확인해 주세요."
            continue
        if not proof or (change == "new" and row["item_id"]):
            notice["blocked"] = "원문과 일정의 연결을 확인해야 해요."
            continue
        reason, blocked = _weather(state, item, change, after, now)
        if blocked:
            # 이동 제한 중에는 Slack 합의라도 카드를 띄우지 않는다. 다른 시각을 권하지 않고 사유만 보여 준다
            notice["blocked"] = f"{reason}. {WEATHER_HOLD}."
            held.update({cid: notice["blocked"] for sig, cid in previous.items() if sig[3] == outcome})
            continue
        ruling = resolver.slack_change(item, row, after, now)
        if ruling is not None:
            _remember(session, ruling, now)
        vendor = None
        if item and item.type in ("rental", "flight", "hotel") and change == "changed" and after:
            if item.status == "cancelled" or as_utc(after) <= as_utc(now):
                notice["blocked"] = "취소된 예약이나 지난 시각은 문의할 수 없어요."
                continue
            vendor = resolve.vendor_inquiry(state, item, after, now)
            if not vendor:
                notice["blocked"] = "업체에 문의할 수 있는 시각을 다시 확인해 주세요."
                continue
            result = schedule.Result(True, vendor["text"], vendor=True)
            summary = vendor["text"]
        else:
            result = _trial(state, item, change, after, notice["title"], now)
            if not result.ok:
                notice["blocked"] = result.message
                continue
            summary = _preview(result, change)
            if after and change != "cancelled":
                summary = _half_note(notice["evidence"], item, after, now) + summary
            if ruling is not None and ruling.outcome == "ask_user":
                # Slack 합의 뒤 앱에서 따로 바꾼 값이 있다: 바꾸기 전에 어느 쪽이 맞는지 사용자가 고른다(승인 = 선택)
                summary = f"{summary} Slack 합의 뒤에 앱에서 따로 바꾼 시각이 있어요. 어느 쪽이 맞는지 확인하고 승인해 주세요."
            if reason:  # 제한은 아니지만 날씨 근거가 있으면(강수 확률 등) 함께 보여 준다
                summary = f"{summary} {reason}.".strip()
        sources = frozenset(row[k] for k in ("event_id", "proposal_event_id", "settled_by") if row.get(k))
        signature = (session.get("instance_id"), state.trip_id, generation, outcome, sources,
                     proof["source"], notice["evidence"], versions, summary,
                     tuple(result.at_risk))
        card_id = previous.get(signature) or PREFIX + uuid4().hex
        pending[signature] = card_id
        trials[card_id] = (outcome, result, notice, vendor, sources)
        notice["card"] = {"card_id": card_id, "impact": summary}
        if watch and (check := watch.card_check(card_id)) and not check.invalid:
            if not check.done.is_set():
                notice["card"]["impact"] += " Slack 대화를 다시 확인하고 있어요."
            elif check.until > slack_watch.monotonic():
                notice["card"]["impact"] += " 대화 확인이 끝났어요. 반영하려면 다시 승인해 주세요."
        if vendor:
            notice["card"]["type"] = "vendor_request"
    session["slack_pending"] = pending
    session["slack_choices"] = choices
    session["slack_weather_held"] = held
    return panel, trials


def _remember(session, ruling, now):
    """같은 판정은 한 번만 남긴다(화면을 다시 그릴 때마다 쌓이지 않게)."""
    trip = session["state"].trip_id
    line = ruling.record(trip, now)
    log = session.setdefault("conflict_log", [])
    key = (tuple(line["subject"]), tuple(c["event_id"] for c in line["claims"]), line["outcome"])
    if all((tuple(r["subject"]), tuple(c["event_id"] for c in r["claims"]), r["outcome"]) != key for r in log):
        log.append(line)
        del log[:-RULINGS]


def answer(session, choice_id, now):
    """루티 질문에 사용자가 고른 시각을 기억한다. 일정은 바꾸지 않는다: 확정이면 반영 전 확인 카드가 새로 뜬다."""
    _build(session, now)  # 지금 보이는 질문의 버튼만 받는다
    key = session.get("slack_choices", {}).get(choice_id)
    if key is None:
        return "이미 지난 질문이에요. 최신 알림을 확인해 주세요.", 404
    _, _, event_id, value = key
    watch = session.get("slack_watch")
    with watch.lock if watch else nullcontext():
        # 감지 기록 자체에 고른 시각을 넣는다: 뒤이은 대답("원래대로 하자", "싫어")도 이 시각에 대한 말로 이어 읽어
        # 철회·반대면 카드가 사라지고 승인은 409가 된다(#288 리뷰). 화면용 사본만 바꾸면 후속 판정이 이 시각을 모른다
        rows = watch.changes if watch else channel_filter.changes(session["state"])
        row = next((r for r in rows if r["event_id"] == event_id and value in r.get("options", ())), None)
        if row is None:
            # 루티 안내의 고르기(slack_guide): 사용자가 정한 것이므로 바꾸기·취소는 확인 카드로, 그대로 두기는 알림만 접는다
            row = next((r for r in rows if r["event_id"] == event_id
                        and value in slack_guide.allowed(r, session["state"])), None)
            if row is None:
                return "이미 지난 질문이에요. 최신 알림을 확인해 주세요.", 404
            if value == slack_guide.KEEP:
                row["kept"] = True
                return "알겠어요. 앱 일정은 그대로 둘게요.", 200
            if value != slack_guide.CANCEL:
                row["after"] = value
            row.update(user_pick=True, status="confirmed")
            return "확인 카드를 띄웠어요. 승인하면 앱에 반영해요. 앱 일정은 아직 그대로예요.", 200
        for name in ("question", "options"):
            row.pop(name, None)
        row.update(after=value, answered=True, status="confirmed" if row.get("confirm") else row["status"])
    at = parse_aware(value).astimezone(ZoneInfo(session["state"].tz))
    return f"{at:%m/%d %H:%M}로 볼게요. 확정된 변경이면 반영 전 확인 카드를 띄워 드릴게요. 앱 일정은 아직 그대로예요.", 200


def judged(session, now: datetime):
    """판정한 알림 전부(합의되지 않은 제안 포함). 화면에는 panel()만 보낸다."""
    shown = _build(session, now)[0]
    for n in shown["notices"]:
        n.pop("_ask", None)
    return shown


def panel(session, now: datetime):
    """화면용: 합의되지 않은 제안은 빼고(침묵) 보여 준다. 계산·승인 검사는 _build 전체로 한다."""
    shown = _build(session, now)[0]
    shown["notices"] = [n for n in shown["notices"] if not n.pop("quiet", False)]
    # 확인 카드가 뜬 변경은 루티 채팅에서 물어본다(api가 GPT로 문장을 쓴다). 판정 값은 화면에 보내지 않는다
    session["slack_asks"] = {n["card"]["card_id"]: (*n["_ask"], n["title"], n["card"].get("impact", ""))
                             for n in shown["notices"] if n.get("card") and n.get("_ask")}
    for n in shown["notices"]:
        n.pop("_ask", None)
    return shown


def pending_item(session, card_id):
    """검토용 합의 카드의 기존 일정만 연결한다. 새 약속의 장소는 반환하지 않는다."""
    for signature, cid in session.get("slack_pending", {}).items():
        if cid == card_id:
            target = signature[3][1]
            return target if isinstance(target, str) else None
    return None


def confirm(session, card_id, ok, now):
    """여행 잠금 안에서 호출한다. 다시 읽기부터 적용까지 감지 작업의 갱신도 잠시 막는다."""
    signature = next((sig for sig, cid in session.get("slack_pending", {}).items() if cid == card_id), None)
    if signature is None:
        return "이미 처리했거나 이 여행에서 유효하지 않은 카드예요.", 404
    watch = session.get("slack_watch")
    verified = set()
    if ok and watch and not watch.refresh_before_approval(session["state"], verified=verified, sources=signature[4],
                                                         card=card_id):
        if (check := watch.recheck) and not check.done.is_set():
            if check.card != card_id:
                return "다른 카드의 Slack 대화를 확인 중이에요. 확인이 끝난 뒤 이 카드를 다시 눌러 주세요.", 409
            return "Slack 대화를 확인 중이라 일정은 그대로예요. 확인이 끝나면 같은 카드에서 다시 승인해 주세요.", 409
        return "Slack의 최신 대화를 확인할 수 없어 적용을 보류했어요. 감지 상태를 확인해 주세요.", 409
    with watch.lock if watch else nullcontext():
        _, trials = _build(session, now)  # 승인 직전에 날씨·일정·근거를 다시 검사한다
        if card_id not in trials:
            held = session.get("slack_weather_held", {}).get(card_id)
            return (f"{held} 이전 카드는 적용하지 않았어요." if held else STALE), 409
        outcome, result, notice, vendor, sources = trials[card_id]
        if ok and watch and watch.channel and watch.channel.live and (missing := sources - verified):
            # 이번 조회에서 제안·합의를 모두 확인하지 못하면 예전 카드로 적용할 수 없다.
            slack_evidence.invalidate_events(watch.changes, missing)
            _build(session, now)
            return "Slack에서 제안 또는 합의 원문을 다시 확인할 수 없어 적용을 보류했어요.", 409
        if ok and watch and not watch.remember_approval(session, outcome[1], sources):
            return "Slack 복구 정보를 갱신하지 못해 적용을 보류했어요. 잠시 후 다시 확인해 주세요.", 409
        resolution = "declined"
        if ok and vendor:
            state = session["state"]
            action = vendor["action"]
            state.vendor_requests = [*getattr(state, "vendor_requests", []), {
                "item_id": action["item_id"], "text": action["text"], "simulated": True, "at": now.isoformat()}]
            message = "업체 문의를 시연용으로 기록했어요. 실제 발송은 없으며 예약은 그대로예요."
            resolution = "simulated"
        elif ok:
            resolution = "applied"
            session["state"] = result.state
            if notice["change"] == "new":
                session.setdefault("slack_added", {})[outcome[1]] = result.state.schedule_log[-1]["item_id"]
            message = "앱에 반영했어요. " + result.message
        else:
            message = f"{notice['title']} 변경을 거절했어요. 앱 일정은 그대로예요."
            if watch and not watch.remember_decline(outcome[-1]):
                message += " 거절 기록을 저장하지 못해 다시 열면 같은 카드가 나올 수 있어요."
        session.setdefault("slack_resolved", {})[outcome] = resolution
        session["slack_pending"] = {k: v for k, v in session["slack_pending"].items() if v != card_id}
        return message, 200
