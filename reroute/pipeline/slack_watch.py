"""루티의 Slack 감지 제어. 여행마다 별도 작업 한 개만 유지한다."""

import logging
import re
from copy import deepcopy
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, timedelta
from hashlib import sha256
from threading import Event, Lock, RLock, Thread
from time import monotonic
from uuid import uuid4
from zoneinfo import ZoneInfo

from reroute.gates import channel_filter, trip_plan
from reroute.pipeline import slack_events, slack_guide, slack_recovery
from reroute.pipeline import slack_evidence as evidence
from reroute.pipeline import slack_source as source
from reroute.pipeline.slack_oauth import Account
from reroute.tools.timeutil import as_utc

logger = logging.getLogger("uvicorn.error").getChild("slack_watch")
# 읽은 메시지가 멈춘 곳: 여행 기간 밖이라 건너뜀 · 일정 이야기 아님 · 일정 변경을 찾음 · 그 밖(따르지 않는 지시 등)
TALLY = {"skipped": 0, "ignored": 0, "found": 0, "planned": 0, "other": 0}

_PRESETS = {"24h": (1, "최근 24시간"), "3d": (3, "최근 3일"), "7d": (7, "최근 7일")}


def _agreement_key(item_id, at):
    """일정과 합의 시각을 비교하되 복구 정보에 이름이나 시각을 그대로 남기지 않는다."""
    return sha256(f"{item_id}\n{as_utc(at).isoformat()}".encode()).hexdigest()


def _reflected(state, agreements):
    """실제 저장된 약속과 같은 합의의 근거만 복원 시 대화 경계로 쓴다."""
    matched = set()
    if agreements:
        for item in state.items:
            if item.type != "appointment" or item.status == "cancelled" or not getattr(item, "at", None):
                continue
            matched.update(agreements.get(_agreement_key(item.id, item.at), ()))
    return matched


def _history(lookback, start, tz):
    """기간은 감지 시작 순간에 고정한다. 직접 고른 날은 여행지의 자정부터다."""
    if lookback == "now":
        return None, "지금부터"
    if lookback in _PRESETS:
        days, label = _PRESETS[lookback]
        return start.astimezone(UTC) - timedelta(days=days), label
    try:
        day = date.fromisoformat(lookback)
    except ValueError:
        raise source.ReadError("조회 시작일을 확인해 주세요.") from None
    zone = ZoneInfo(tz)
    if not date(1970, 1, 1) <= day <= start.astimezone(zone).date():
        raise source.ReadError("조회 시작일은 1970년부터 여행지의 오늘까지 선택할 수 있어요.")
    return datetime.combine(day, datetime.min.time(), zone).astimezone(UTC), f"{day} 00시부터 ({tz})"


def command(text: str):
    """채널 제어와 링크는 모델에 전달하지 않는다."""
    t = text.strip().rstrip("?!？. ").strip()
    if re.fullmatch(r"(?:지금\s*)?(?:어느|어떤|무슨)\s*채널\s*읽고\s*있어(?:요)?", t):
        return "status", ""
    if not re.search(r"슬랙|slack\b|\.slack\.com/", t, re.IGNORECASE):
        return None
    if re.search(r"중지|그만|멈춰|읽지\s*마|꺼\s*줘", t):
        return "stop", ""
    if evidence.question(t) and not re.search(r"https://|#\S+\s*(?:채널|읽어|연결)", t):
        return "ask", text.strip()
    if re.search(r"상태|어느\s*채널|어떤\s*채널|무슨\s*채널|읽고\s*있", t):
        return "status", ""
    t = re.sub(r"^(?:슬랙|slack)\s*", "", t, flags=re.IGNORECASE)
    t = re.sub(r"\s*(?:채널(?:을|로)?\s*)?(?:읽어\s*줘|감지\s*시작|연결해\s*줘|지정해\s*줘|연결|지정)$", "", t)
    return ("select", t.strip()) if t.strip() else ("status", "")


def release(session):
    if session and (watch := session.get("slack_watch")):
        watch.stop()
        watch.account.clear()


def saved_plans(session):
    """저장된 기획은 표시만 한다. 새 감지의 답글을 이전 방의 제안에 연결하지 않는다."""
    saved = session.get("slack_plans", [])
    if watch := session.get("slack_watch"):
        with watch.lock:
            archive = watch.archive if watch.archive is not None else saved
            return trip_plan.validated([*archive, *watch.plans], reconnected_at=watch.archive_at)
    return trip_plan.validated([*saved, *trip_plan.plans(session["state"])])



APPROVAL_WAIT = 2  # 화면 요청 안에서 기다릴 최대 초
APPROVAL_TTL = 45  # 화면이 15초마다 갱신되는 동안 같은 카드에서 한 번만 사용


@dataclass
class _Recheck:
    card: str
    done: Event = field(default_factory=Event)
    verified: set[str] = field(default_factory=set)
    until: float = 0
    invalid: bool = False


class Watch:
    """여행마다 개인 연결과 감지 작업을 하나씩 관리한다."""

    def __init__(self):
        self.lock = RLock()
        self.reader = Lock()
        self.recheck = None
        self.ready: dict[str, _Recheck] = {}
        self.judging = Lock()  # 판정은 한 번에 하나. lock보다 먼저 잡는다
        self.reading = None  # 처음 켜고 지난 대화를 읽는 동안만 (읽은 수, 전체 수)
        self.cursor = self.started_at = self.since = self.latest = None
        self.retry_at = 0.0
        self.account = Account()
        self.recovery = None
        self.resume_context = frozenset()
        self.applied_context = set()
        self.direct_context = set()
        self.approving = None
        self.verifying = False
        self.generation = None
        self.channel = self.ticket = self.signal = None
        self.error = self.last_ok = None
        self.count = self.history_count = 0
        self.tally = dict(TALLY)
        self.range_label = None
        self.changes = []
        self.proofs = {}
        self.plans = []
        self.archive = self.archive_at = self.write_plans = None
        self.persisted = []
        self.save_failed = False
        self.push = False
        self.checkpoint = None
        self.pending = {}
        self.deleted = {}
        self.last_push = None

    def _persist(self):
        """감지 잠금 안에서 순서대로 기록한다. 일시 장애 시 같은 결과를 다시 쓴다."""
        if not self.write_plans:
            return
        current = [p for p in self.plans if not (isinstance(p, dict) and p.get("dated"))]
        plans = trip_plan.validated([*self.archive, *current], reconnected_at=self.archive_at)
        if plans == self.persisted and not self.save_failed:
            return
        self.save_failed = not self.write_plans(plans)
        if not self.save_failed:
            self.persisted = plans

    def __deepcopy__(self, memo):
        # trip_memory.journey가 같은 여행의 요청마다 상태를 복사해도 작업은 한 개다.
        return self

    def status(self, session=None, targets=None):
        with self.lock:
            active = self.signal is not None
            error = self.error or ("여행 기획 저장이 지연되고 있어요. 다시 시도할게요." if self.save_failed else None)
            phase = "error" if error else "ready" if self.ticket else "running" if active else "stopped"
            return {
                "notices": evidence.notices(session, self.changes, self.proofs, self.channel.name, targets)
                if session and self.channel and self.changes else [],
                "phase": phase, "active": active, "ticket": self.ticket, "error": error,
                "channel": self.channel.name if self.channel else None,
                "channel_id": self.channel.id if self.channel else None,
                "connected": self.account.connected,
                "can_remember": bool(session and session.get("instance_id") and self.account.user and slack_recovery.enabled()),
                "remembered": bool(self.recovery and self.recovery.confirmed),
                "checkpoint_failed": bool(self.recovery and self.recovery.failed),
                "events_enabled": self.push if active else slack_events.enabled(), "last_push": self.last_push,
                "live": self.channel.live if self.channel else source.live_enabled(),
                "last_ok": self.last_ok, "received": self.count,
                "history_count": self.history_count, "range_label": self.range_label, "tally": dict(self.tally),
                "reading": dict(zip(("done", "total"), self.reading, strict=True)) if self.reading and active and not error else None,
                # 여행 기간이 없는 여행의 기획 기록(trip_plan). 원문 없이 뽑은 값만
                # 아무도 동의하지 않은 기획은 저장만 하고 보이지 않는다(침묵). 동의가 붙으면 그때 보인다
                "plans": [{**p.display(), "guide": slack_guide.plan_text(p.model_dump(mode="json"))}
                          for p in saved_plans(session) if p.agreed] if session else [],
            }

    def prepare(self, target, talk=()):
        if self.signal:
            raise source.ReadError("현재 감지를 먼저 중지한 뒤 채널을 선택해 주세요.")
        self.stop()
        self.channel = None
        self.count = self.history_count = 0
        self.tally = dict(TALLY)
        self.range_label = None
        self.last_ok = None
        try:
            channel = source.select(target, self.account)
            self.channel = channel if channel.live else replace(channel, talk=tuple(e for e in talk if e.channel == channel.id))
        except source.ReadError as exc:
            self.error = str(exc)
            return self.error
        self.ticket = uuid4().hex
        note = "기본값은 지금부터예요." if self.channel.live else "예제이며 실제 Slack에는 연결하지 않아요."
        return f"{self.channel.label}에서 읽을 범위를 선택하고 감지 시작을 눌러 주세요. {note}"

    def stop(self):
        with self.lock:
            self._unsubscribe()
            if self.signal:
                self.signal.set()
            self.signal = self.ticket = self.error = self.reading = None
            if self.save_failed:
                self._persist()
                if self.save_failed:
                    self.error = "마지막 여행 기획 변경을 저장하지 못했어요. 다시 연결해 같은 기간을 조회해 주세요."
            self.write_plans = self.recovery = None
            self.resume_context = frozenset()
            self.applied_context.clear()
            self.direct_context.clear()
            self.approving = None
            self.verifying = False
            self.save_failed = False
            self.cursor = self.started_at = self.since = self.latest = None
            self.retry_at = 0.0
            self.changes = []
            self.proofs = {}
            return f" {self.error}" if self.error else ""

    def _invalidate_checks(self):
        if self.recheck:
            self.recheck.invalid = True
        self.ready.clear()

    def _unsubscribe(self):
        self._invalidate_checks()
        self.recheck = None
        slack_events.unsubscribe(self)
        self.push = False
        self.checkpoint = self.last_push = None
        self.pending.clear()
        self.deleted.clear()

    def start(self, ticket, state, scenario_time=None, lookback="now", open_plans=None, remember=False):
        with self.lock:
            if not self.ticket or self.ticket != ticket:
                raise source.ReadError("시작 요청이 만료됐어요. 채널을 다시 확인해 주세요.")
            if self.channel.live and self.channel.account:
                self.account.token_for(self.channel.id)
            # 날짜 검증에 실패해도 같은 확인 화면에서 다시 선택할 수 있다.
            start = datetime.now(UTC) if self.channel.live or scenario_time is None else scenario_time
            since, self.range_label = _history(lookback, start, state.tz)
            if remember and (not open_plans or not self.channel.live or not slack_recovery.enabled()):
                raise source.ReadError("이 여행에서는 연결 유지를 사용할 수 없어요.")
            if open_plans:
                self.archive, self.write_plans = open_plans(self, start, since) if remember else open_plans()
                self.archive_at = start  # 감지를 멈춘 뒤에도 과거 답글과 새 의견을 구분한다.
                self.persisted = self.archive
            self._launch(state, start, since)

    def resume(self, state, saved, recovery, archive, write):
        """최초 동의 시각과 날짜 경계를 그대로 사용하고, Slack 확인 전에는 이벤트를 받지 않는다."""
        with self.lock:
            self.account.restore(saved)
            self.channel = source.Channel(saved.room, "그룹 DM", True, self.account)
            self.recovery, self.cursor, self.range_label = recovery, deepcopy(saved.cursor), saved.label
            self.archive = self.persisted = archive
            self.write_plans, self.archive_at = write, saved.start
            # 앱에서 직접 바꾼 직후에는 다음 Slack 조회 없이 재시작할 수 있다.
            agreements = self.cursor.pop("agreements", {}) if self.cursor else {}
            self.direct_context = set(self.cursor.pop("direct", ())) if self.cursor else set()
            self.direct_context.update(_reflected(state, agreements))
            self.resume_context = frozenset(saved.context)
            self.verifying = True
            self._launch(state, saved.start, saved.since)

    def _launch(self, state, start, since):
        self.generation = uuid4().hex
        signal = self.signal = Event()
        self.ticket = None
        self.started_at, self.since = start, since
        self.reading = (0, 0)
        self.plans = []
        self.update(state)
        self.push = not self.verifying and slack_events.subscribe(self)
        args = (signal, self.channel, self.latest, start, since)
        Thread(target=self._run, args=args, name="slack-watch", daemon=True).start()

    def direct_receipts(self, state, previous):
        """읽기 위치가 저장되기 전 앱에서 직접 반영한 합의만 일정과 함께 기록한다."""
        with self.lock:
            if (not self.recovery or self.approving is not None or not self.latest
                    or not (self.pending or self.recovery.failed or self.save_failed)):
                return previous
            agreements = self._agreements()
            matched = _reflected(state, agreements) - _reflected(self.latest, agreements)
            receipts = [self.recovery.receipt(key) for key in sorted(matched)]
            # 최근 변경 100건의 제안·동의·확정 근거까지 보관한다.
            return list(dict.fromkeys(previous + receipts))[-300:]

    def update(self, state, *, applied=None):
        """승인·메일 반영 후의 여행 사본을 사용하고 대화 이력은 감지 작업에만 둔다."""
        with self.lock:
            if self.signal:
                self.latest = state.model_copy(deep=True)
                if self.recovery and applied is not None:
                    self.recovery.applied = frozenset(applied)
                if self.recovery and self.changes:
                    self.direct_context.update(_reflected(state, self._agreements()))

    def _apply(self, state, events, start, checkpoint=None):
        self._commit(self._judge(state, events, start, checkpoint or (self.changes, self.proofs, self.plans)))

    def _judge(self, state, events, start, base, signal=None):
        """원문 대신 제한된 근거와 판정만 남긴다. 조회로 복구할 때도 같은 필터를 쓴다.
        메시지마다 모델을 부를 수 있어 오래 걸린다. 감지 상태는 바꾸지 않고 결과만 돌려준다. 중지되면 None."""
        rows, proofs, plans = base
        batch = state.model_copy(deep=True)
        batch._slack_scope = self.generation or state.trip_id
        live = [p for p, _ in trip_plan.valid_rows(plans) if isinstance(p, dict) and "root" in p and "thread" in p]
        trip_plan.bind(batch, deepcopy(live))
        changes = channel_filter.changes(batch)
        changes[:] = deepcopy(rows)
        incoming = proofs.copy()
        added = history = 0
        tally = dict(TALLY)
        recovery = self.recovery
        direct = self.direct_context.copy()
        for done, event in enumerate(events):
            if signal and signal.is_set():
                return None
            if signal and self.reading:
                self.reading = (done, len(events))
            if (event.event_id in incoming or event.trip_id != batch.trip_id or event.channel != self.channel.id
                    or event.source_record_id in self.deleted):
                continue
            if event.event_id in direct or (recovery and recovery.already_applied(event.event_id)):
                channel_filter.close_applied_talk(event, batch)
                continue
            evidence.invalidate_edit(changes, incoming, event)
            # 조회 시작일은 source.read에서 적용했다. 여행 전 대화도 새 글과 같은 기준으로 판정한다.
            before = len(changes)
            decision = channel_filter.handle(event, batch)
            incoming[event.event_id] = evidence.evidence(event, decision, changes)
            if event.event_id not in self.pending and event.event_id not in self.resume_context:
                added += 1
                history += event.occurred_at <= start
                # 읽은 메시지가 어디서 멈췄는지 센다(원문 없이): 화면이 "찾은 일정 없음"과 그 이유를 말할 수 있게
                tally["found" if len(changes) > before
                      else "skipped" if decision.reason in channel_filter.OUT_OF_TRIP
                      else "planned" if decision.reason.startswith(trip_plan.LABEL) or trip_plan.has(batch, event.event_id)
                      else "ignored" if decision.decision.startswith("ignore") else "other"] += 1
        records = changes[-100:]
        retained = {r[key] for r in records for key in ("event_id", "settled_by") if key in r}
        recent = set(list(incoming)[-200:])
        kept = {k: v for k, v in incoming.items() if k in retained or k in recent}
        return records, kept, trip_plan.plans(batch), added, history, tally

    def _commit(self, judged):
        self.changes, self.proofs, self.plans, added, history, tally = judged
        self._persist()
        self.count += added
        self.history_count += history
        for key, n in tally.items():
            self.tally[key] += n
        if added:
            logger.info("slack_watch read=%d history=%d skipped=%d ignored=%d found=%d planned=%d other=%d",
                        added, history, tally["skipped"], tally["ignored"], tally["found"], tally["planned"], tally["other"])

    def remember_approval(self, session, target, sources):
        """승인한 변경과 같은 일정의 옛 제안을 다음 복구에서 다시 계산하지 않는다."""
        if not self.recovery:
            return True
        if self.save_failed or self.pending:
            return False
        # 새 약속은 아직 일정 ID가 없다. 다른 새 약속까지 일괄 제거하지 않는다.
        consumed = set(sources)
        if isinstance(target, str):
            consumed.update(self._change_ids(row for row in self.changes if row.get("item_id") == target))
        context = set(self._context_ids())
        approval = uuid4()
        try:
            self.recovery.checkpoint(self._recovery_cursor(), sorted(context - consumed), approval=approval,
                                     held=sorted(context & consumed))
        except source.ReadError as error:
            self._read_error(self.signal, error)
            return False
        if self.recovery.failed:
            return False
        session["slack_approval"] = approval
        self.approving = consumed
        return True

    def finish_approval(self):
        """여행과 승인 번호를 함께 저장한 뒤에만 옛 제안을 제외한다."""
        with self.lock:
            if self.approving is not None:
                self.applied_context.update(self.approving)
                self.approving = None

    def remember_decline(self, anchor):
        """감지 잠금 안에서 거절한 합의의 시작 메시지만 즉시 저장한다."""
        if not self.recovery:
            return True
        self.recovery.declined = [*self.recovery.declined, anchor][-100:]
        try:
            self.recovery.checkpoint()
        except source.ReadError as error:
            self._read_error(self.signal, error)
            return False
        return not self.recovery.failed

    def receive(self, signal, msg):
        """서명 확인 후의 작업. 이벤트는 복구 조회의 커서를 앞당기지 않는다."""
        with self.judging, self.lock:
            if signal is not self.signal or signal.is_set() or not self.push:
                return
            if self.recovery:
                try:
                    self.recovery.check_access()
                except source.ReadError as error:
                    self._read_error(signal, error)
                    return
            channel = self.channel
            try:
                self.account.token_for(channel.id)
                source_id = f"{channel.id}/{msg['ts']}"
                if msg.get("edited") or msg.get("deleted"):
                    self._invalidate_checks()
                if msg.get("deleted"):
                    self._delete(source_id)
                    return
                events = source._adapter().to_events([msg], channel.id, self.latest)
            except (source.ReadError, ValueError, TypeError, OverflowError, OSError, AttributeError):
                self._invalidate_checks()
                return
            if not events or source_id in self.deleted:
                return
            event = events[0]
            if len(self.pending) >= 500:
                self._invalidate_checks()
                return
            if event.occurred_at <= self.started_at or event.event_id in self.pending or event.event_id in self.proofs:
                return
            # 이미 조회한 버전과 뒤늦게 배달된 수정 전 원문은 반영하지 않는다.
            cursor = self.cursor or {}
            seen = (cursor.get("threads", {}).get(msg["thread_ts"]) if getattr(event, "thread", None)
                    else cursor.get("ts"))
            edited = cursor.get("edits", {}).get(msg["ts"])
            if msg.get("edited") and getattr(event, "thread", None):
                seen = cursor.get("scans", {}).get(msg["thread_ts"], seen)
            if event.occurred_at.timestamp() <= max(float(seen or 0), float(edited or 0)):
                return
            if any(p["source"] == source_id and p["at"] >= event.occurred_at for p in self.proofs.values()):
                return
            if self.pending and event.occurred_at < max(self.pending.values()):
                self._invalidate_checks()
                return  # 순서가 역전되면 복구 조회에서 시각순으로 다시 판정한다.
            before = self.changes, self.proofs, self.plans
            judged = self._judge(self.latest, events, self.started_at, before)
            self._commit(judged)
            self.last_push = self.last_ok = datetime.now(UTC).isoformat()
            # 무관하다고 판정한 새 글은 커서를 앞당기지 않고, 원래 합의의 재확인을 계속한다.
            if ((self.recheck or self.ready) and not self.checkpoint and not msg.get("edited")
                    and judged[-1]["ignored"] == 1 and self.changes == before[0] and self.plans == before[2]):
                return
            self._invalidate_checks()
            if self.checkpoint is None:
                self.checkpoint = before
            self.pending[event.event_id] = event.occurred_at

    def _delete(self, source_id):
        if self.archive:
            removed = {p.get("event_id") for p in self.plans if isinstance(p, dict) and p.get("root") == source_id}
            self.archive = [p for p in self.archive if p.event_id not in removed]
        self.deleted[source_id] = True
        if len(self.deleted) > 500:
            self.deleted.pop(next(iter(self.deleted)))
        for rows, proofs, plans in [(self.changes, self.proofs, self.plans), self.checkpoint or ([], {}, [])]:
            plans[:] = [p for p in plans if isinstance(p, dict) and p.get("root") != source_id]
            evidence.invalidate_source(rows, proofs, source_id)
            for key in [k for k, p in proofs.items() if p["source"] == source_id]:
                proofs.pop(key)
                self.pending.pop(key, None)
        self._persist()

    def _poll(self, signal, channel, state, start, since, *, approval=False, verified=None):
        """정기 조회와 승인 직전 조회가 한 커서를 순서대로 사용한다. 호출자가 reader를 잡는다."""
        with self.lock:
            if signal is not self.signal or signal.is_set():
                return None
            cursor = self.cursor
            trip = self.latest or state
            before = set(self.pending)
            recovery = self.recovery
        if recovery:
            recovery.check_access()
            if signal.is_set():
                return None
        if self.verifying:
            channel.account.verify(channel.id)
            with self.lock:
                if signal is not self.signal or signal.is_set():
                    return None
                self.verifying = False
                self.push = slack_events.subscribe(self)
        options = {"approval": True} if approval and source.deployed() else {}
        if self.resume_context:
            options["context"] = self.resume_context
        if verified is not None:
            options["verified"] = verified
        # 연결 유지 기능이 있는 경우, 외부 설치의 긴 조회 중에도 매 요청 전에 권한을 확인한다.
        if (guard := getattr(self, "recovery", None)) and channel.limited:
            channel = replace(channel, check_access=guard.check_access)
        events, nxt = source.read(channel, trip, cursor, start, signal, since, **options)
        with self.judging:
            return self._take(signal, channel, state, start, events, nxt, before)

    @staticmethod
    def _change_ids(rows):
        return {row[k] for row in rows for k in ("event_id", "proposal_event_id", "settled_by") if row.get(k)}

    def _agreements(self):
        """일정별 마지막 합의까지 묶고 그 뒤의 새 제안은 남긴다."""
        groups, latest = {}, {}
        for row in reversed(self.changes):
            target = row.get("item_id")
            if not target:
                continue
            if target not in latest and row.get("status") == "confirmed":
                latest[target] = row.get("after") if row.get("change") == "changed" else None
            if latest.get(target):
                groups.setdefault(target, []).append(row)
        return {_agreement_key(target, latest[target]): sorted(ids) for target, rows in groups.items()
                if (ids := self._change_ids(rows) - self.applied_context - self.direct_context)}

    def _boundaries(self):
        return {key for row in self.changes for key in row.get("closed_by", ())}

    def _recovery_cursor(self):
        """기존 암호화된 읽기 위치와 함께 저장한다. Slack 조회에는 전달하지 않는다."""
        if not self.cursor:
            return self.cursor
        cursor = self.cursor.copy()
        if agreements := self._agreements():
            cursor["agreements"] = agreements
        # 승인 전의 다른 제안이 남아 있으면 다음 재시작 때도 답변의 경계를 복원한다.
        if direct := (self.direct_context & self._change_ids(self.changes)) | self._boundaries():
            cursor["direct"] = sorted(direct)
        return cursor

    def _context_ids(self):
        """변경은 최근 100건의 합의·번복까지, 기획은 최근 대화와 연결되는 묶음을 복구한다."""
        ids = self._change_ids(self.changes) | self._boundaries()
        self.direct_context.intersection_update(ids)
        cutoff = datetime.now(UTC) - channel_filter.REPLY_WINDOW
        for plan in self.plans:
            if not isinstance(plan, dict) or plan.get("dated"):
                continue
            group = {plan["event_id"], (plan.get("again") or {}).get("event_id"), *plan.get("answers", ())}
            if any(k in self.proofs and self.proofs[k]["at"] >= cutoff for k in group):
                ids.update(group)
        self.applied_context.intersection_update(ids)
        return sorted(k for k in ids - self.applied_context if k and re.fullmatch(r"SLK-\d+(?:\.\d+)?(?:-e\d+(?:\.\d+)?)?", k))

    def _take(self, signal, channel, state, start, events, nxt, before):
        """읽어 온 대화를 판정해 반영한다. 판정하는 동안에는 lock을 놓아 화면의 상태 조회가 기다리지 않게 한다."""
        with self.lock:
            if signal is not self.signal or signal.is_set():
                return None
            trip, base = self.latest or state, None
            if self.checkpoint:
                ids = [e.event_id for e in events if e.source_record_id not in self.deleted]
                # 수정 전 본문이 조회에 잠시 남더라도 최신 버전을 되돌리지 않는다.
                versions = {e.source_record_id: e.occurred_at for e in events}
                stale = any(versions.get(p["source"], p["at"]) < p["at"]
                            for key, p in self.proofs.items() if key in self.pending)
                if stale or self.pending.keys() - before - set(ids):
                    # 조회 도중 도착한 글을 이전 응답으로 지우지 않는다. 승인도 다음 조회까지 보류한다.
                    raise source.ReadError("새 대화가 도착했어요. 최신 내용을 다시 확인할게요.", 90 if channel.limited else 3)
                if ids != list(self.pending):
                    base = self.checkpoint
            else:
                base = self.changes, self.proofs, self.plans
            frozen = deepcopy(base)
        judged = self._judge(trip, events, start, frozen, signal) if base else None
        with self.lock:
            if signal is not self.signal or signal.is_set():
                return None
            if self.approving is not None:
                return 3  # 일정 저장 전까지 승인 대기 정보를 덮어쓰지 않는다.
            if base:
                if base != frozen:  # 판정하는 사이 사용자가 시각을 골랐다: 그 선택 위에서 다시 판정한다
                    judged = self._judge(trip, events, start, base)
                self._commit(judged)
            elif self.save_failed:
                self._persist()
            self.checkpoint = self.reading = None
            if events and base and (self.changes != base[0] or self.plans != base[2]):
                self.ready.clear()
            self.pending.clear()
            self.resume_context = frozenset()
            self.cursor = nxt
            if self.recovery and not self.save_failed:
                self.recovery.checkpoint(self._recovery_cursor(), self._context_ids())
            self.last_ok = datetime.now(UTC).isoformat()
            self.error = None
            self.retry_at = 0.0
            if self.push:
                return slack_events.RECOVERY_SECONDS
            if channel.limited:
                return 90  # 분당 한 번인 외부 설치에서 승인 직전 재조회할 여유를 둔다.
            return 30 if channel.live or not events else 3

    def _read(self, signal, channel, state, start, since, *, approval=False, verified=None):
        try:
            return self._poll(signal, channel, state, start, since, approval=approval, verified=verified)
        except Exception as exc:  # noqa: BLE001 - SDK 오류에는 원문이 포함될 수 있다.
            error = exc if isinstance(exc, source.ReadError) else source.ReadError("메시지를 처리하지 못했어요.")
            return self._read_error(signal, error)

    def _read_error(self, signal, error):
        with self.lock:
            if signal is not self.signal:
                return None
            self.error = str(error)
            self._invalidate_checks()
            if error.retry is None:
                self._unsubscribe()
                if self.recovery:
                    self.account.clear()
                signal.set()
                self.signal = None
            else:
                self.retry_at = monotonic() + error.retry
            return error.retry

    def _approval_since(self, sources):
        """카드 근거의 첫 원글과 미처 읽지 못한 새 글을 모두 포함한다."""
        with self.lock:
            if not self.since or not sources or not self.cursor or self.pending:
                return self.since
            try:
                stamps = [float(self.cursor["ts"])]
                for key in sources:
                    proof = self.proofs[key]
                    root = proof.get("thread") or proof["source"]
                    stamps.append(float(root.rsplit("/", 1)[-1]))
                return max(self.since, datetime.fromtimestamp(min(stamps), UTC))
            except (KeyError, ValueError, TypeError, OverflowError, OSError):
                return self.since  # 경계를 모르면 기존 범위를 그대로 검증한다.

    def _check_pages(self, check, signal, channel, state, start, sources):
        """여행 잠금을 놓은 뒤에도 페이지를 끝까지 읽는다. 이 작업은 일정에 쓰지 않는다."""
        try:
            with self.reader:
                if signal.is_set() or check.invalid:
                    return
                found = set()
                channel = replace(channel, approval_sources=frozenset(sources))
                delay = self._read(signal, channel, state, start, self._approval_since(sources), verified=found)
                with self.lock:
                    if (delay is not None and not self.error and not self.pending and not check.invalid
                            and signal is self.signal and not signal.is_set()):
                        if missing := sources - found:
                            evidence.invalidate_events(self.changes, missing)
                        else:
                            check.verified = sources
                            check.until = monotonic() + APPROVAL_TTL
        finally:
            with self.lock:
                if self.recheck is check:
                    self.recheck = None
                    if check.verified and not check.invalid:
                        self.ready[check.card] = check
                check.done.set()

    def card_check(self, card):
        with self.lock:
            if self.recheck and self.recheck.card == card:
                return self.recheck
            return self.ready.get(card)

    def _limited_approval(self, state, card, sources, verified):
        with self.lock:
            if not self.signal or self.signal.is_set() or not self.started_at:
                return False
            if self.error:
                return False
            now = monotonic()
            self.ready = {key: result for key, result in self.ready.items() if result.until > now}
            check = self.ready.get(card)
            if not check:
                if self.recheck:
                    return False
                self.update(state)
                self.recheck = check = _Recheck(card)
                args = (check, self.signal, self.channel, self.latest, self.started_at, sources)
                Thread(target=self._check_pages, args=args, name="slack-recheck", daemon=True).start()
        if not check.done.wait(APPROVAL_WAIT):
            return False
        with self.lock:
            if self.ready.get(card) is not check:
                return False
            del self.ready[card]
            if check.invalid or self.error or self.pending or monotonic() >= check.until or check.verified != sources:
                return False
            verified.update(check.verified)
            return True

    def refresh_before_approval(self, state, *, verified=None, sources=(), card=None):
        """실제 방을 다시 읽을 수 없으면 이전 합의로 실행하지 않는다."""
        if not self.channel or not self.channel.live:
            return True
        if card and self.channel.limited:
            return self._limited_approval(state, card, sources, verified)
        started = monotonic()
        if not self.signal or not self.started_at or not self.reader.acquire(timeout=2):
            return False
        try:
            if self.error or not self.signal:
                return False
            self.update(state)
            delay = self._read(self.signal, self.channel, state, self.started_at, self._approval_since(sources),
                               approval=True, verified=verified)
            # 화면의 요청 제한(15초)을 넘긴 뒤 일정이 뒤늦게 바뀌지 않도록 한다.
            return delay is not None and not self.error and monotonic() - started < 10
        finally:
            self.reader.release()

    def _run(self, signal, channel, state, start, since=None):
        while not signal.is_set():
            with self.reader:
                remaining = 0 if self.recovery and self.recovery.expired() else self.retry_at - monotonic()
                delay = remaining if remaining > 0 else self._read(signal, channel, state, start, since)
            if delay is None:
                return
            if recovery := self.recovery:
                delay = min(delay, max(0, (recovery.expires - datetime.now(UTC)).total_seconds()))
            signal.wait(delay)


def snapshot(session, targets=None):
    if watch := session.get("slack_watch"):
        return watch.status(session, targets)
    status = Watch().status(session)
    error = session.get("slack_recovery_error")
    if isinstance(error, str):
        status.update(phase="error", error=error)
    elif error:
        status.update(phase="error", error="Slack 연결 유지 정보를 확인하지 못했어요. 복구를 다시 시도할게요.",
                      recovery_error=True)
    if replay := session.get("slack_replay"):
        rows = channel_filter.changes(session["state"])
        channel = source.EXAMPLES.get(replay["channel"], "시연 채널")
        status.update(channel=channel, channel_id=replay["channel"], live=False, phase="replay", received=len(replay["proofs"]),
                      notices=evidence.notices(session, rows, replay["proofs"], channel, targets))
    return status


def control(session, action, value="", scenario_time=None, lookback="now", open_plans=None, remember=False):
    if action == "ask":
        return evidence.answer(value, snapshot(session)["notices"])
    if action == "status" and "slack_watch" not in session:
        if "slack_replay" in session:
            return "예제 기록을 보고 있어요. 실제로 읽고 있는 채널은 없어요."
        return "지금 읽고 있는 Slack 채널은 없어요."
    unavailable = session.get("slack_recovery_error")
    if action in ("stop", "disconnect"):
        session.pop("slack_recovery_error", None)
        session["close_plan_writer"] = True
    if "slack_watch" not in session:
        session["slack_watch"] = Watch()
    watch = session["slack_watch"]
    if action == "select" and (watch.write_plans or watch.recovery):
        session["close_plan_writer"] = True
    # 미리보기 취소는 방만 바꿀 수 있게 한다. 실제 감지를 중지할 때는 권한도 해제한다.
    if action == "disconnect" or (action == "stop" and (watch.account.connected or watch.recovery) and not watch.ticket):
        unavailable = unavailable or (watch.recovery and not watch.account.connected)
        warning = watch.stop()
        session.pop("slack_pending", None)
        session["slack_plans"] = saved_plans(session)
        session.pop("slack_watch")
        if not watch.account.disconnect() or unavailable:
            return "ReRoute 연결은 해제했어요. Slack에서 앱 접근 권한도 직접 해제해 주세요." + warning
        return "Slack 연결을 해제하고 감지를 중지했어요." + warning
    if action == "select":
        return watch.prepare(value, session.get("slack_talk", ()))
    if action == "start":
        session["slack_plans"] = saved_plans(session)
        watch.start(value, session["state"], scenario_time, lookback, open_plans, remember)
        return f"{watch.channel.label} 감지를 시작했어요. 조회 범위는 ‘{watch.range_label}’예요."
    if action == "stop":
        return "Slack 감지를 중지했어요." + watch.stop()
    status = watch.status()
    if status["error"]:
        return status["error"]
    if status["active"]:
        t = status["tally"]
        found = f"찾은 일정 변경 {t['found']}건" if t["found"] else "찾은 일정 변경은 없어요"
        if t["planned"]:
            found += f", 여행 기획 기록 {t['planned']}건"
        return (f"{watch.channel.label} 감지 중이에요. {status['range_label']} · 이전 대화 {status['history_count']}건, "
                f"새 메시지 {status['received'] - status['history_count']}건을 확인했어요. {found}"
                f"(여행 기간 밖 {t['skipped']}건 · 일정 이야기 아님 {t['ignored']}건).")
    if status["ticket"]:
        return f"{watch.channel.label} 시작 확인을 기다리고 있어요. 화면에서 감지 시작을 눌러 주세요."
    if watch.account.connected:
        return "Slack 계정이 연결됐어요. 그룹 DM을 선택하고 감지 시작을 눌러 주세요."
    return "지금 읽고 있는 Slack 채널은 없어요."
