"""동행 채널 대화 → 일정 변화 감지 (#119). 코드 규칙으로만 읽고 AI는 부르지 않는다.

channel_filter가 민감 정보·사적 대화·예약 변경 지시를 먼저 거른 뒤, 통과한 메시지만 여기로 온다.
- 시각: "8시", "저녁 7시 반", "내일 10시", "모레", "30분 늦게", "1시간 일찍"을 메시지 시각과 tz로 파이썬이 계산
- 항목: 약속·밥·식사 → 약속 항목, 박물관·입장·전시 → 입장권. 다른 날짜이거나 장소가 있으면 새 일정
- 상태: 물음·'어때'·전한 말(하재) → 제안, '하자'·'로 해'·'정했어' → 확정, 추측(할 듯)·애매한 것 → 단서
- 원문 대신 시각 부분만 짧게 인용한다(quote). 장소 이름은 일반 장소 말(카페·식당…)만 남긴다
감지만 한다. 일정을 실제로 바꾸는 일은 #33 확인 카드(edit_item·add_item)가 맡는다.
예문과 기대 결과는 tests/schedule_cases.py. 규칙을 고치기 전에 거기 예문부터 늘린다.
"""

import re
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from korean_datetime import Ambiguity, Grain, Kind, parse_all

from reroute.gates import utterance
from reroute.tools import clock
from reroute.tools.timeutil import parse_aware
from reroute.types import Event, Item, ScheduleChange, TripState

# ponytail: 예제 대화 수준의 규칙. 표현이 늘면 목록을 늘리고, 못 읽는 말은 단서로 남긴다
# 묻는 말(…할까·볼까·어때)과 "…할지 생각해 보자"는 제안. "괜찮아 8시로 하자"의 괜찮아는 묻는 말이 아니라 넣지 않는다
PROPOSED = re.compile(r"\?|면\s*안\s*(?:되나|돼|될까)|해도\s*(?:될까|되나|돼)|어때|어떠|[가-힣](?<![니아])까(?:요)?(?=[\s?!.~]|$)|생각해\s*보|고민해\s*보|[가-힣]지\s*(?:생각|고민|얘기)")
REPORTED = re.compile(r"(?:뤘|겼|꿨|됐|했|잡았)대(?=[\s.!~]|$)|(?<=[하루기꾸보나])자(?:는|네|더라|대|던)|자고\s*(?:해\s*볼|말해|얘기해)|자\s*하면|(?:하|미루|당기|옮기|바꾸|보|만나)재(?=[\s.!~]|$)|자고\s*(?:했|하던|하더)|하자고|보자고|만나자고|자던데|라던데|다던데")  # 남이 한 말 → 제안
HEDGE = re.compile(r"모르겠|농담|장난|할\s*듯|할\s*것\s*같|해야\s*할|해야\s*하|해야겠|면\s*좋겠|[가-힣]\s*듯(?=[\s.!~]|$)")  # 추측 → 단서
UNSETTLED = re.compile(r"미확정|확정\s*(?:안|아니|전)|안\s*정했|못\s*정했|미정|보류|"
                       r"(?:확정|결정)\s*(?:은|는)?\s*아직|아직\s*모르겠|고민\s*(?:중|좀)|ㄴㄴ|(?<![가-힣])아직\s*(?:몰라|모름|미정)")  # 확정이라는 말이 있어도 아직 아님
CONFIRMED = re.compile(r"하자|로 해|로 하|바꾸자|로 바꿔|바꿨|정했|(?<!미)확정|미루자|당기자|옮기자|늦추자|보자|만나자|만나(?=[\s.!~]|$)"
                       r"|취소됐|취소했|봐(?=[\s.!~]|$)|(?:보는|하는)\s*걸로|미뤘|옮겼|당겼|로\s*됐"
                       r"|없던\s*(?:일로|걸로|것으로)"
                       # 끝낸 일을 짧게 알리는 말("취소함", "변경완료", "바꿈"): 대화로 바꾼 예약도 잡는다(#119, 오타·줄임말 감안)
                       r"|(?:취소|캔슬|변경|예약)\s*(?:완료|함|됨)|바꿈|미룸|옮김|당김"
                       # ko-chrono(MIT)의 어간 묶음 방식: 말끝이 바뀌어도("미뤄요"·"옮길게요"·"변경") 잡는다
                       r"|(?:미뤄|옮겨|바꿔|당겨|땡겨|늦춰)(?:요|줘|주세요|주라)?(?=[\s.!~]|$)"
                       r"|(?:미룰|옮길|바꿀|당길|취소할|캔슬할)게|땡기자|앞당기자"
                       r"|(?:연기|변경|조정|취소|캔슬)(?:하자|해요|해|할게요|합시다|하죠|요)?(?=[\s.!~]|$)"
                       r"|(?:늦게|일찍)\s*시작(?:하자|해|합시다)?(?=[\s.!~]|$)"
                       r"|\d\s*시[^\s]*\s*(?:은|는)?\s*(?:말고|대신)"
                       # 정해진 결과를 전하는 말끝: "미루기로 했어", "반납하는걸로 정했다", "6시 20분으로 바뀜", "미룸"
                       r"|기로\s*(?:했|함|해|됐)|걸로\s*(?:정했|했|함)|변경\s*(?:됐|됨|함|했)|바뀜|바뀌었|미룸")
CANCEL = re.compile(r"(?:취소|캔슬)(?!선|된\s|\s*수수료|\s*표|되면|하면(?!\s*안\s*(?:되|돼|될))|\s*각|될\s*수도|될까)|없던\s*(?:일로|걸로|것으로)|못 가겠|못 갈|안 갈래|안 가기로")
MOVE = re.compile(r"미룸|바뀜|바뀌었|바뀌어|미루|미뤄|미뤘|미룰|미룹|당기|당겨|당겼|당김|당길|옮기|옮겨|옮겼|옮김|옮길|옮깁|"
                  r"바꾸|바꿔|바꿨|바꿈|바꿀|변경|늦추|늦춰|늦췄|늦춤|연기|조정|땡기|땡겨|땡겼|앞당")  # 과거형("옮겼어", "바꿈")도 옮기는 말
MEET = re.compile(r"보자|만나자|만나(?=[\s.!~]|$)|약속 잡|추가")
LATE_CLUE = re.compile(r"(?<!안)(?<!안\s)(?:늦을|늦어|늦겠)|못 맞출")
# "버스 40분 늦어"처럼 지연 시간을 알리는 말은 #28 지연 계산(extract_fact)이 맡는다
DELAY_REPORT = re.compile(r"\d+\s*분\s*(?:정도\s*)?(?:연착|지연|늦(?:어|을|는|겠|대|었)|늦게\s*도착)")
# 우리 일정에 없는 탈것·가게 이야기는 일정 변경으로 읽지 않는다(#28 단서·지시 규칙으로).
# 우리가 예약한 렌터카·숙소·비행기는 REFERS로 그 항목을 가리킨다
OTHER_BOOKING = re.compile(r"기차|열차|KTX|버스|택시|배편|페리|공연|마감|영업|오픈|회의|회식|수업|알바|출장")
NOT_MEETING = re.compile(r"출발|일어나|자자|잠들|기상|나가자|들어가|퇴근|출근")  # "30분 일찍 출발하자"는 약속 변경 아님
PAST = re.compile(r"어제|그제|그저께|아까|지난번|지난주")  # 지난 일 이야기는 일정 변화가 아니다
PAST_AS_REF = re.compile(r"(?:어제|그제|아까|지난번|지난주)\s*(?:말한|정한|얘기한|말했던|정했던)?\s*(?:대로|처럼)")  # "아까 말한 대로"
# 부정을 읽는 곳(모두 "부정된 변화는 제안·확정하지 않는다", tests/test_schedule_change.py NEGATED)
#   NEG_MOVE        바꾸는 말의 부정: "미루지 말자", "미루진 말자", "안 미뤄", "못 바꿔" → 뒤에 새 시각이 없으면 변화 없음
#   MUST            부정의 부정: "안 미룰 수가 없어" → 바꾸자는 말(단서)
#   CANCEL_NEGATED  취소의 부정: "취소 안 함", "취소 못 해", "취소할까 했는데", "취소 무르자", "취소 아님"
#   UNCANCEL        취소된 항목을 되돌림: "취소 취소", "취소 철회" → 단서(이미 취소된 항목이면 "취소 무르자"도)
#   UNSETTLED       아직 안 정함: "확정 아님", "미정", "ㄴㄴ", "고민 중" → 단서
#   WITHDRAW        제안을 거둠: "8시로 미루자는 거 취소" → 단서
#   LATE_CLUE       늦는다는 말에서 "안 늦어"는 뺀다
#   channel_filter.GIVE_UP  제안 뒤의 단념: "그냥 가자", "취소할까 했는데" → 제안을 닫고 일정 그대로
#   utterance.negated  낱말 바로 앞뒤의 부정("안 아파", "지연 없이", "확정 아님")을 모든 규칙이 같이 쓴다
NEG_MOVE = re.compile(r"(?:미루|당기|옮기|바꾸|취소하|연기하|변경하|하)(?:지|진)\s*(?:말|마|않)"
                      r"|(?:안|못)\s*(?:미뤄|미루|미룰|당겨|당기|옮겨|옮기|바꿔|바꾸|늦춰|늦추|땡겨|땡기|연기|변경)")  # "8시로 하지 말자", "8시로 안 미뤄"
MUST = re.compile(r"[가-힣]?\s*수\s*(?:가|는|도)?\s*(?:없|밖에)")
# 바꾸자던 말을 거두는 말: "8시로 미루자는 거 취소"는 약속 취소가 아니다
WITHDRAW = re.compile(r"(?:자는|자고\s*한|자고\s*했던|자던|는|던|한)\s*(?:거|건|것|얘기|말|안)(?:은|는|도)?\s*"
                      r"(?:취소|캔슬|없던|철회)")
# 이미 정해진 결과를 전하는 말만 그 메시지 하나로 확정이다. "8시로 미루자"는 한 사람의 제안이라
# 다른 사람이 동의하거나, 반대 없이 다른 이야기로 넘어가야 확정된다(channel_filter._settle)
# 메시지 안에서 동의까지 전함: "9시로 늦추자고 했고 걔도 오케이함"
AGREED_REPORT = re.compile(r"(?:오케이|ㅇㅋ|좋다|좋대|괜찮대|동의)\s*(?:함|했|해|래|대|하더라)")
RESULT_HEARSAY = re.compile(r"(?:뤘|겼|꿨|됐|했|잡았)대(?=[\s.!~ㅠㅜㅋ]|$)")
DECLARED = re.compile(r"오케이함|ㅇㅋ함|동의함|바꿨|정했|(?<!미)확정|취소됐|취소했|미뤘|옮겼|당겼|로\s*됐|기로\s*(?:했|함|해)|로\s*했"
                      r"|(?:취소|캔슬|처리|변경|결정)\s*(?:함|됨|했|됐|완료)|(?:미룸|바뀜|바뀌었|옮김|바꿈|당김)")


def suggestion(text: str) -> bool:
    """"8시로 미루자"처럼 묻지 않고 하자고 하는 제안. 반대 없이 이야기가 넘어가면 확정으로 본다."""
    return bool(CONFIRMED.search(text)) and not (PROPOSED.search(text) or REPORTED.search(text)
                                                 or HEDGE.search(text) or DECLARED.search(text))


STAY = re.compile(r"(?:그대로|원래대로)\s*(?:하자|가자|보자)|원래대로(?=[\s.!~]|$)|그대로(?:야|임|이야|예요|에요|래|다)?(?=[\s.!~]|$)")
# 취소를 부정하는 말: 취소로 읽지 않고("약속 취소 아냐 9시로 하자" → 9시 변경) 나머지는 그대로 읽는다
CANCEL_NEGATED = re.compile(r"(?:취소|캔슬)(?:는|를|가|도)?\s*(?:하려\s*(?:고\s*)?했|하려다|할까\s*(?:했|하다|생각)|(?:안|못)\s*(?:해|하|됐|돼|할|함)"
                            r"|하지\s*(?:마|말|않)|아냐|아니|아님|없|취소|캔슬|철회|번복|무르|물러|되돌)")
REFERS = {  # 기존 항목을 가리키는 말 → 항목 종류. "저녁 8시"의 저녁은 때를 말하는 것이라 빼고 "저녁 약속"·"저녁 먹고"만
    "appointment": re.compile(r"저녁(?!\s*\d)|약속|밥|식사"),
    "ticket": re.compile(r"박물관|입장|전시"),
    "rental": re.compile(r"렌터카|렌트카|렌트|렌카|차\s*(?:반납|픽업)|반납"),
    "hotel": re.compile(r"숙소|호텔|숙박|체크인|체크아웃|스테이|방\s*빼|퇴실"),
    "flight": re.compile(r"비행기|항공편|항공|(?<![가-힣])편(?=\s*(?:결항|취소|지연|시간))"),
}
# 예약 항목에 적힌 시각과 메시지가 말하는 시각이 다른 때: 렌터카는 받는 시각만, 숙소는 체크인만, 비행기는 도착만 안다
TIME_FIELD = {"appointment": "at", "ticket": "at", "rental": "pickup_at", "hotel": "checkin_until", "flight": "arrive"}
OTHER_ASPECT = {"rental": re.compile(r"반납"), "hotel": re.compile(r"체크아웃|방\s*빼|퇴실"),
                "flight": re.compile(r"출발|이륙|뜨는")}
ASPECT_NAME = {"rental": "반납", "hotel": "체크아웃", "flight": "출발"}
UNCANCEL = re.compile(r"(?:취소|캔슬)\s*(?:취소|캔슬)|(?:취소|캔슬)\s*(?:철회|번복)")
# "8시로 하자", "7시 말고 8시": 지금 시각을 바꾸자는 말
TIME_TO = re.compile(r"(?:시|분|반|정오|자정|:\d\d)\s*(?:(?:으)?로(?![가-힣])|(?:은|는)?\s*(?:말고|대신))")
PLACE_AFTER = re.compile(r"\s*(?:앞|입구|근처|옆|건너편|주차장)")
ANCHOR = re.compile(r"\s*(?:먹고|먹은\s*(?:뒤|후|다음)|끝나고|끝나면|끝난\s*(?:뒤|후|다음)|후에|뒤에|다음에|전에|보고\s*나서)")  # "박물관 끝나고 4시" → 기준점
_ANCHORED = re.compile(r"(?:\s*(?:약속|밥|식사|입장|전시))?" + ANCHOR.pattern)  # "저녁 약속 끝나고"의 저녁도 기준점
DAY_WORDS = {"오늘": 0, "내일": 1, "낼": 1, "모레": 2, "내일모레": 2, "낼모레": 2, "글피": 3}
DAY_RE = re.compile(r"(?:내일|낼)\s*모레|오늘|내일|낼(?=\s)|모레|글피")
_DAY_WORD = r"(?:(?:내일|낼)\s*모레|오늘|내일|모레|글피|(?:다음\s*주\s*|담주\s*)?[월화수목금토일]요일)"
# 날짜만 옮기는 말(ko-chrono의 방식): "내일로 미뤄줘"(새 날짜 + 로 + 옮기는 말), "오늘 말고 내일 보자"
DAY_TO = re.compile(_DAY_WORD + r"\s*(?:으)?로(?![가-힣])")
DAY_INSTEAD = re.compile("(" + _DAY_WORD + r")\s*(?:은|는)?\s*(?:말고|대신(?:에)?)\s*" + _DAY_WORD)
DAYS_LATER = re.compile(r"(?<![가-힣\d])(\d{1,3}\s*일|\d{1,2}\s*주|[이삼사오육칠팔구]일|하루|이틀|사흘|나흘|닷새|엿새|이레|여드레|아흐레"
                        r"|열흘|보름|일주일)\s*(?:뒤|후)")
DAYS_LATER_WORDS = {"하루": 1, "이틀": 2, "사흘": 3, "나흘": 4, "닷새": 5, "엿새": 6, "이레": 7, "여드레": 8, "아흐레": 9,
                    "열흘": 10, "보름": 15, "일주일": 7}
KOR_DIGIT = {"이": 2, "삼": 3, "사": 4, "오": 5, "육": 6, "칠": 7, "팔": 8, "구": 9}
# korean-datetime(MIT) 정답셋에서 배운 말: 다다음주·차주·내주·금주·오는, "월욜"
WEEKDAY = re.compile(r"(다다음\s*주|다음\s*주|담주|차주|내주|이번\s*주|금주|오는|이번|다음)?\s*([월화수목금토일])(?:요일|욜)")
MONTH_DAY = re.compile(r"(?:(\d{1,2})\s*월\s*)?(\d{1,2})\s*일(?!요일|\s*(?:뒤|후|동안|간))")
# 시각이 둘 이상: "8시나 9시", "7~8시", "9시, 10시 중에", "9시에서 10시 사이"는 고르지 못해 단서로만.
# "8시 말고 9시"·"8시에서 9시로"는 마지막(고친) 시각
RANGE = re.compile(r"\d{1,2}\s*(?:시\s*)?[~\-]\s*\d{1,2}\s*시")
ALTERNATIVE = re.compile(r"^\s*(?:에\s*)?이?나(?:\s|$)|^\s*,|또는|아니면|아님|vs|VS")
CHOICE = re.compile(r"중에|중\s*(?:하나|아무)|사이")
# 시각만 있고 가리키는 말이 없을 때, 약속 이야기로 볼 만한 말(없으면 "3시에 낮잠 잘래" 같은 사적 대화)
MEETISH = re.compile(r"보자|봐(?![가-힣])|보는\s*걸로|미뤘|만나|볼까|어때|어떠|하자|로 해|로 하|미루|미뤄|미룰|당기|당겨|당길|옮기|옮겨|옮길|바꾸|바꿔|바꿨|바꿀|약속"
                     r"|늦추|늦춰|연기|변경|조정|땡기|땡겨|말고|대신")
# "3시간"은 시각 아님. "7:30"도 시각. "7시 10분 전"(18:50)은 _clock_time에서 읽는다
CLOCK = re.compile(r"(오전|오후|아침|점심|저녁|밤|새벽)?\s*(?:(?<!\d)(\d{1,2})\s*시(?!간)\s*(반|(\d{1,2})\s*분)?|(?<![\d:])(\d{1,2}):([0-5]\d)(?![\d:])"
                   r"|(정오|자정)(?=\s|$|[에으로까지쯤,.!?~]))")
MINUTES_BEFORE = re.compile(r"\s*전(?:에|으로|까지)?(?![가-힣])")
# 이동량 + (앞으로·뒤로) + 미루는 말. 날짜 단위(하루·이틀·일주일·3일)도 읽는다(ko-chrono의 방식)
SHIFT = re.compile(r"(?:(\d+)\s*시간\s*(?:(반)|(\d+)\s*분)?|(\d+)\s*분"
                   r"|(?<![가-힣\d])(?<!월\s)(?:(\d+)\s*(일|주일|주)|(하루|이틀|사흘|나흘|닷새|일주일)))"
                   r"\s*(?:(?:정도|쯤|더|만|좀)\s*)*(?:(뒤|앞)\s*(?:으)?로\s*)?"
                   r"(늦게|늦추|늦춰|미루|미뤄|미룰|연기|일찍|먼저|당겨|당기|당길|앞당|땡기|땡겨|(?<=로\s)|(?<=로))")
BEFORE = re.compile(r"\s*(\d{1,2})\s*분" + MINUTES_BEFORE.pattern)
DAY_UNITS = {"하루": 1, "이틀": 2, "사흘": 3, "나흘": 4, "닷새": 5, "일주일": 7}
MAX_SHIFT_MIN = 24 * 60  # 시간·분 이동이 하루보다 크면 잘못 읽은 것으로 보고 단서로만
MAX_SHIFT_DAYS = 7  # 날짜 이동은 일주일까지
# 말한 사람 혼자의 약속("나 7시에 친구 만나", "저 내일 회식 있어요")과 함께 정하는 약속("우리 7시에 보자")
PERSONAL = re.compile(r"(?:^|\s)(?:나|난|내가|저|전|제가)\s.*(?:친구|동생|언니|오빠|누나|형|엄마|아빠|부모님|가족|선배|후배|"
                      r"동기|회사\s*사람|거래처|손님|회식|모임|동창|약속\s*있)")
TOGETHER = re.compile(r"우리|같이|보자|만나자|볼래|만날래|볼까|만날까|모이자|가자|(?:하|미루|바꾸|옮기|당기|늦추|땡기)자(?![가-힣])")
_WITH_THEM = re.compile(r"(?:랑|이랑|하고|와|과)\s*같이")  # "친구랑 같이 만나"의 같이는 그 사람과 함께
PLACE = re.compile(r"([가-힣A-Za-z]{1,15}(?:\s[가-힣A-Za-z]{1,15})?)\s*에서\s*(?:보자|만나)")
# 새 일정 이름으로 남기는 일반 장소 말. 그 밖의 말(사람 이름·동네·건물 이름)은 남기지 않는다
VENUES = ("공항", "카페", "식당", "역", "터미널", "로비", "정류장", "광장", "해변", "시장", "항구", "입구", "주차장", "편의점")
PM = ("오후", "저녁", "밤")
LATER = re.compile(r"미루|미뤄|미룰|늦게|늦추|늦춰|뒤로")
EARLIER = re.compile(r"당기|당겨|당길|일찍|앞당|먼저")
PART_OF_DAY = {"저녁": (17, 24), "밤": (17, 24), "점심": (11, 15), "아침": (5, 11), "오전": (0, 12), "오후": (12, 24)}
_LONG_NUMBER = re.compile(r"\d[\d\s.\-]{4,}\d")  # 인용 발췌에 긴 숫자(번호·계좌)가 섞이면 가린다


_digits = clock.digits


def _past(text: str) -> bool:
    """지난 일 이야기인지. "아까 말한 대로 8시로 하자"처럼 지난 말을 기준으로 삼는 건 지난 일이 아니다."""
    return bool(PAST.search(PAST_AS_REF.sub(" ", text)))


# 과거형 판단(ko-chrono의 방식): 일정 말 뒤의 절이 ㅆ받침 어미로 끝나면 지난 일("5분 일찍 도착했어").
# 다만 정한 말("바꿨어"·"취소됐어"), 약속·전한 말("보기로 했어"·"하자고 했어"), "있어·하겠어"는 지난 일이 아니다
_SENTENCE_END = re.compile(r"[.!?\n…]")
_DECIDED = re.compile(r"^\s*(?:으로|로)(?![가-힣])|로\s*됐|바뀜|바뀌었|미룸|예약|잡았|잡혔|정했|정해졌|확정|바꿨|바꾸었|미뤘|미루었|옮겼|당겼|변경|연기|"
                      r"취소|캔슬|맞췄")
_NOT_PAST = re.compile(r"기로\s*(?:했|하였|됐|되었)|(?:다|라|자|냐|래|재|대)고\s*(?:했|그랬|말했|들었)|깜빡|까먹|잊|알았|"
                       r"려고\s*했|어야\s*(?:했|됐)")
_PAST_ENDING = re.compile(r"([가-힣])(?:어|어요|다|습니다|음|지|죠|네|네요|는데|거든|잖아|더라|던데|나|냐|니|구나|대|대요)"
                          r"[^가-힣]*$")
_SSANG_SIOT = 20


def _past_clause(tail: str) -> bool:
    stop = _SENTENCE_END.search(tail)
    clause = tail[:stop.start()] if stop else tail
    if _DECIDED.search(clause) or _NOT_PAST.search(clause):
        return False
    m = _PAST_ENDING.search(clause)
    if not m or not ("가" <= m.group(1) <= "힣"):
        return False
    stem = m.group(1)
    return (ord(stem) - 0xAC00) % 28 == _SSANG_SIOT and stem not in "있겠밌댔랬쟀"


def has_schedule_words(text: str) -> bool:
    """channel_filter가 '일정 단서 없음(사적 대화)'으로 버리기 전에 쓰는 검사."""
    text = _digits(text)
    if _past(text):  # 지난 일 이야기는 감지하지 않으니 통과시키지 않는다(#28 단서 규칙으로)
        return False
    refers = any(r.search(text) for r in REFERS.values())
    # "머리 바꿨어"(바꾸다만)·"3시에 낮잠 잘래"(시각만)는 일정 이야기가 아니다
    return bool(SHIFT.search(text) or (CLOCK.search(text) and (refers or MEETISH.search(text)))
                or (refers and (MOVE.search(text) or CANCEL.search(text) or STAY.search(text) or DAY_INSTEAD.search(text))))


# 사유는 원문을 잘라 쓰지 않고 정해 둔 말로만 남긴다(#119). 어디가 어떻게 아픈지는 "아파서"로만
_SICK = re.compile(r"아파(?!트)|아퍼|아프(?!리카)|아팠|감기|몸살|(?<![가-힣])열(?:이)?\s*나(?![가-힣]?\?)|배탈|다쳤|다쳐|입원|수술|"
                   r"진료|약\s*먹|임신|생리|우울증|검사\s*결과|응급실")
_CLINICS = ("병원", "치과", "약국", "한의원", "정신과", "산부인과", "피부과", "안과", "이비인후과", "응급실")
_ERRANDS = ("회사", "학교", "학원", "집", "공항", "은행", "마트", "시장", "우체국", "주민센터", "구청", "도서관",
            "미용실", "헬스장", "알바", "출장", "면접", "회의")
_GOING = r"\s*(?:에|엘|을|를)?\s*(?:가야|가\s*봐야|가봐야|들러야|들려야|다녀와야|갔다\s*와야|갔다\s*와서|다녀와서|가느라|가는\s*바람에)"
# "맛집"·"술집"의 집은 집이 아니다
_REASON_PLACE = re.compile("(" + "|".join(w if w != "집" else r"(?<![맛술빵찜횟밥])집"
                                         for w in sorted(_CLINICS + _ERRANDS, key=len, reverse=True)) + ")(?:" + _GOING
                           + "|\\s*(때문에|땜에|땜))")


# 큰 주제(날씨·늦어짐)는 그 말로 남긴다
_WEATHER = re.compile(r"(?<![가-힣])비\s*(?:가\s*)?(?:오|와|온|올|많이)|(?<![가-힣])눈\s*(?:이\s*)?(?:오|와|온|올)|태풍|폭우|폭설|날씨|미세\s*먼지|우천")
_DELAYED = re.compile(r"차\s*(?:가\s*)?막|길\s*(?:이\s*)?막|막혀|연착|지연|늦어(?:서|져|(?![가-힣?]))|늦는대|늦대|늦으니까|늦을\s*것\s*같|늦게\s*끝나")
# 연애 이야기, 그리고 큰 주제가 아닌 이유는 무슨 일인지 남기지 않고 "개인 사정으로"만
_PRIVATE = re.compile(r"사귀|헤어|썸(?![가-힣])|애인|연애|남친|여친|남자\s*친구|여자\s*친구|(?<!업)데이트|키스|소개팅|고백")
_CAUSE = re.compile(r"때문에|땜에|땜(?![가-힣])|(?<!로\s)(?<!로)해서|돼서|라서|느라|(?<!괜찮으)(?<!좋으)니까|바람에|가지고|생겨서|생겼|있어서|없어서|바빠|바쁘|급한\s*일|볼일|사정|많아서|힘들어서|못\s*가|못\s*갈")
PRIVATE_REASON = "개인 사정으로"


# 몸이 나았다는 말(몸 이야기일 때만: "날씨 좋아졌다"·"와이파이 회복됐다"는 아니다)
RECOVERED = re.compile(r"(?<![가-힣])다\s*나았|(?<![가-힣])나았(?:어|다|대|음|네)|나아졌|"
                       r"(?:몸|컨디션|감기|몸살|배|머리|목|허리|다리)\s*(?:이|가|은|는|도)?\s*(?:좀\s*|다\s*|많이\s*)?"
                       r"(?:괜찮아졌|좋아졌|회복|나았|나아졌|멀쩡)|열\s*(?:이\s*)?(?:내렸|떨어졌)|(?<![가-힣])안\s*아파")


def why(text: str) -> str | None:
    """일정이 바뀐 사유를 정해 둔 말로. 큰 주제(아파서·병원·회사 같은 장소·날씨·늦어짐)는 그 말로,
    그 밖의 이유("…때문에", "…해서")는 무슨 일인지 남기지 않고 "개인 사정으로". 이유를 말하지 않았으면 None.
    나았다는 문장("감기 다 나았어!")과 부정된 말("안 아파")은 사유가 아니다(utterance)."""
    text = " ".join(p.text for p in utterance.sentences(text) if not RECOVERED.search(p.text))
    if any(not utterance.negated(text, m.start(), m.end()) for m in _SICK.finditer(text)):
        return "아파서"
    if _PRIVATE.search(text):
        return PRIVATE_REASON
    hit = _REASON_PLACE.search(text)
    if hit is None:
        if _WEATHER.search(text):
            return "날씨 때문에"
        if _DELAYED.search(text):
            return "늦어져서"
        if not _CAUSE.search(text):
            return None
        place = next((w for w in _ERRANDS if re.search(w + r"\s*(?:일|업무)", text)), None)  # "회사 일이 많아서"
        return f"{place} 일 때문에" if place else PRIVATE_REASON
    place = "병원" if hit.group(1) in _CLINICS else hit.group(1)
    return f"{place} 때문에" if hit.group(2) else f"{place}에 가야 해서"


def relative_shift(text: str) -> int | None:
    """"30분 더 늦게"처럼 이미 확정된 변경 위에 더하는 이동(분). 같은 말의 맞장구를 반복으로 보려고 쓴다."""
    m = SHIFT.search(_digits(text))
    return _shift_minutes(m) if m and "더" in m.group(0) else None


def place_key(text: str) -> str | None:
    """새 일정의 장소 구분: 일반 장소 말만("카페", 그 밖은 "새 약속"). 장소를 말하지 않았으면 None."""
    place = PLACE.search(_digits(text))
    # 해시는 후보 이름("김민지집")을 넣어 보면 되찾을 수 있어 쓰지 않는다. 일반 장소 말(카페·공항…)만 남긴다
    return _label(place) if place else None


def detect(event: Event, state: TripState, agreed: dict[str, datetime | None] | None = None,
           last: str | None = None) -> ScheduleChange | None:
    """일정 변화가 있으면 결과, 없으면 None(기존 #28 처리로 넘어감). 문장마다 따로 읽는다(utterance).

    "저녁 약속은 8시로 하자. 난 10시에 자러 갈게"는 첫 문장만 약속 이야기, "버스 20분 늦어. 8시로 미루자"는
    둘째 문장만. 행동 없이 가리키는 말만 있는 문장("저녁 약속 말이야.")은 다음 문장의 맥락으로 넘긴다.
    여러 문장이 서로 다른 일정을 바꾸면 단서로만, 같은 일정이면 마지막 말(고쳐 말한 것)을 따른다.
    인용은 원문에 실제로 있는 연속 구간으로 맞춘다(utterance.quote_in).
    """
    original = getattr(event, "text", None) or ""
    parts = utterance.sentences(original)
    if len(parts) <= 1:
        found = [_one(event, original, state, agreed, last)]
    else:
        found, carry, unsure = [], "", False
        for part in parts:
            change = _one(event, carry + part.text, state, agreed, last)
            acts = change is not None or _acts(part.text)
            carry = "" if acts else carry + " ".join(_refer_words(part.text)) + " "
            unsure = unsure or (not acts and bool(HEDGE.search(part.text) or UNSETTLED.search(part.text)))
            if change is not None:
                found.append(change)
        if unsure:  # "8시로 하자 ㅋㅋ 농담": 뒤 문장이 앞 말을 거둔다
            found = [c.model_copy(update={"status": "clue"}) for c in found]
    found = [c for c in found if c is not None]
    if not found:
        return None
    if any(c.status != "clue" for c in found):  # "비행기 30분 연착이래. 저녁 약속 9시로 하자": 시각 없는 단서는 이유
        found = [c for c in found if c.status != "clue" or c.after is not None]
    ids = {c.item_id for c in found}
    if len(ids) > 1:
        return ScheduleChange(change="changed", status="clue", item="여러 일정(어느 것을 바꾸는지 불분명)",
                              who=found[0].who, quote=utterance.quote_in(original, found[0].quote) or "")
    change = _mail_first(found[-1], state)
    return change.model_copy(update={"quote": utterance.quote_in(original, change.quote) or ""})


MAIL_FIRST = "항공사 메일과 다름(메일 우선)"


def _mail_first(change: ScheduleChange, state: TripState) -> ScheduleChange:
    """비행기는 항공사가 정한다. 항공사 메일(#142)로 이미 바뀐 항공편과 대화가 다르면 메일을 따르고 대화는 단서로."""
    item = next((i for i in state.items if i.id == change.item_id), None)
    if item is None or item.type != "flight" or item.revision <= 1 or change.status == "clue":
        return change
    mail_cancelled = item.status == "cancelled"
    same = (change.change == "cancelled") == mail_cancelled and (
        mail_cancelled or change.after is None or change.after == _at(item, ZoneInfo(state.tz)))
    return change if same else change.model_copy(update={"status": "clue", "why": MAIL_FIRST})


UNREAD = "읽지 못한 일정 이야기"
SIT_OUT = "일부 인원만 빠짐"
# 말한 사람만 빠지는 말: 모두의 일정(저녁 약속)은 그대로 두고 그 사람만 숙소에 남는다. 이유(몸이 안 좋아서)는 남기지 않는다
_SIT_OUT = re.compile(
    r"빠질게|빠질래|빠져야\s*(?:할|겠)|빠질\s*(?:듯|것\s*같)|불참|"
    r"(?:숙소|방|호텔)(?:에|에서)\s*(?:좀\s*)?(?:있을게|있을래|있을\s*(?:듯|것\s*같)|쉴게|쉴래|쉬고\s*있을게|자고\s*있을게|누워\s*있을게)|"
    r"먼저\s*(?:숙소\s*)?(?:들어갈게|들어갈래|갈게|가\s*있을게)|"
    r"(?:너네|너희|니네|다들)\s*(?:들)?끼리\s*(?:가|다녀와|갔다\s*와|먹어|먹고\s*와|놀아|즐겨)|"
    r"(?:^|\s)(?:나|난|나는|저|전|저는)\s+(?:\S+\s+){0,3}?(?:못|안)\s*(?:갈게|갈래|갈\s*(?:듯|것\s*같)|가겠)")


def sit_out(event: Event, state: TripState, last_item: str | None = None) -> ScheduleChange | None:
    """말한 사람만 빠지는 말("나 몸이 안 좋아서 숙소에 있을게", "너네끼리 다녀와") → 일정은 그대로 두는 단서.
    모두의 일정을 바꾸자는 말("몸이 안 좋아서 저녁 약속 취소하자")은 detect가 먼저 읽는다(여기 오지 않는다).
    어느 일정인지: 가리키는 말이 있으면 그 항목, 없으면 방금 이야기하던 항목(last_item), 그것도 없으면 None."""
    text = getattr(event, "text", None) or ""
    hit = _SIT_OUT.search(text)
    if hit is None or _past(text):
        return None
    zone = ZoneInfo(state.tz)
    live = [i for i in state.items if i.status != "cancelled"]
    item = None
    rest = text[:hit.start()] + " " * len(hit.group(0)) + text[hit.end():]  # "숙소에 있을게"의 숙소는 머물 곳
    for kind, words in REFERS.items():
        if words.search(rest) and len(cands := [i for i in live if i.type == kind]) == 1:
            item = cands[0]
            break
    if item is None and last_item:
        item = next((i for i in live if i.id == last_item), None)
    if item is None:
        return None  # 어느 일정에서 빠지는지 모르면("미용실 가야 돼서 먼저 들어갈게") 개인 이야기로 둔다
    return ScheduleChange(change="changed", status="clue", item_id=item.id, item=_name(item), before=_at(item, zone),
                          who=getattr(event, "author", None), why=SIT_OUT, quote=hit.group(0).strip())


def unread_mention(event: Event, state: TripState) -> ScheduleChange | None:
    """우리 일정을 가리키는 말(저녁 약속·박물관…)과 시각·이동이 같은 문장에 있는데 감지 규칙이 못 읽었을 때의 단서.
    규칙이 처음 보는 말투를 놓쳐도 시간 이야기가 조용히 사라지지 않게 한다. 일정은 바꾸지 않고 사람이 확인한다.
    지난 일·혼자의 일은 단서로도 남기지 않는다."""
    zone = ZoneInfo(state.tz)
    for part in utterance.sentences(getattr(event, "text", None) or ""):
        text = _digits(part.text)
        if _past(text) or _personal(text) or NEG_MOVE.search(text) or not (CLOCK.search(text) or SHIFT.search(text)):
            continue  # 지난 일, 혼자의 일, "8시로 못 미뤄"처럼 바꾸지 않는다고 분명히 한 말은 단서도 아니다
        for kind, words in REFERS.items():
            ref = next((m for m in words.finditer(text) if not _ANCHORED.match(text, m.end())), None)
            if ref is None or (kind == "appointment" and not re.search(r"약속|밥|식사", text)):
                continue  # "저녁 8시"의 저녁은 때를 말할 뿐: 약속·밥·식사를 함께 말할 때만
            live = [i for i in state.items if i.type == kind and i.status != "cancelled"]
            item = live[0] if len(live) == 1 else None
            return ScheduleChange(change="changed", status="clue", item_id=item.id if item else None,
                                  item=_name(item) if item else "일정(어느 것인지 불분명)",
                                  before=_at(item, zone) if item else None, who=getattr(event, "author", None),
                                  why=UNREAD, quote=ref.group(0))
    return None


def _acts(text: str) -> bool:
    """시각·이동·취소·옮기는 말이 있는 문장인지(없으면 가리키는 말만 있는 맥락 문장)."""
    text = _digits(text)
    return bool(CLOCK.search(text) or SHIFT.search(text) or CANCEL.search(text) or MOVE.search(text))


def _refer_words(text: str) -> list[str]:
    return [m.group(0) for words in REFERS.values() for m in words.finditer(text)]


def _one(event: Event, original: str, state: TripState, agreed: dict[str, datetime | None] | None = None,
         last: str | None = None) -> ScheduleChange | None:
    """한 문장(또는 맥락을 붙인 문장)의 일정 변화.

    agreed: 대화에서 이미 확정됐지만 아직 반영(#33) 전인 결과 {항목 ID: 바뀐 시각, 취소면 None}.
    "30분 더 늦게"는 그 시각 기준으로 계산하고, 취소된 항목에 대한 말은 단서로만 남긴다.
    last: 바로 앞에 감지한 변화의 항목 ID(새 일정이면 "new"). 가리키는 말 없는 맞장구("ㅇㅇ 3시로 하자")가
    앞 대화와 다른 항목을 바꾸지 않게 쓴다.
    """
    text = _digits(original)
    if _past(text) or DELAY_REPORT.search(text):
        return None
    agreed = agreed or {}
    clock_text = text
    neg = NEG_MOVE.search(text)
    if neg and MUST.match(text, neg.end()):
        neg = None  # "안 미룰 수가 없어", "못 바꿀 수밖에": 부정을 다시 부정 → 바꾸자는 말
    if neg:
        # 부정한 부분만 건너뛰고 뒤를 읽는다: "미루지 말고 9시로 하자", "안 미뤄도 돼 9시로 하자" → 9시.
        # 뒤에 시각·이동이 없으면("미루지 말자", "안 미뤄") 변화 없음
        if not (CLOCK.search(text, neg.end()) or SHIFT.search(text, neg.end())):
            return None
        clock_text = text[neg.end():]
    stay = bool(STAY.search(text))  # "그대로야" → 원래 시각으로 되돌리는 말일 때만 남긴다
    clock, part, unsure = _pick_clock(clock_text, text)
    shift = SHIFT.search(text, neg.end() if neg else 0)  # "30분 미루지 말고 9시로": 부정한 이동은 읽지 않는다
    if shift and utterance.negated(text, shift.start(), shift.end()):
        shift = None
    withdraw = WITHDRAW.search(text)
    if withdraw:  # "8시로 미루자는 거 취소": 앞의 제안을 거두는 말 → 시각·취소로 읽지 않고 단서만
        clock = shift = None
    uncancel = CANCEL_NEGATED.search(text)  # 취소된 항목에 "취소하지 말자"는 되돌리는 말
    cancel = None if neg or withdraw else CANCEL.search(text)
    if cancel and (CANCEL_NEGATED.search(text) or utterance.negated(text, cancel.start(), cancel.end())
                   or _about_other_booking(text, cancel.start()) or _reason_cancel(text, cancel.start())):
        cancel = None  # "취소 안 해도 돼", "비행기 취소됐어 저녁 약속 9시로"
    action = clock or shift or cancel or MOVE.search(text)
    if action and _past_clause(text[action.start():]):  # 취소·변경 같은 말 자체도 정한 말로 본다
        return None  # "5분 일찍 도착했어", "8시에 만났어": 지난 일 이야기
    if OTHER_BOOKING.search(text) and _about_other_booking(text, action.start() if action else len(text)):
        return None
    zone = ZoneInfo(state.tz)
    sent = parse_aware(event.occurred_at).astimezone(zone)
    # "8시로 확정 아님", "확정된 거 아니야"처럼 부정된 정하는 말은 빼고 본다("취소 아냐 9시로 하자"는 하자로)
    decided = next((m for m in CONFIRMED.finditer(text) if not (
        _NOUN_DECISION.fullmatch(m.group(0)) and utterance.negated(text, m.start(), m.end()))), None)
    status = ("clue" if UNSETTLED.search(text) or HEDGE.search(text)
              else "confirmed" if decided and AGREED_REPORT.search(text)
              else "proposed" if PROPOSED.search(text) or (REPORTED.search(text) and not RESULT_HEARSAY.search(text))
              else "confirmed" if decided else "clue")
    if _personal(text):
        status = "clue"  # "나 8시에 친구 만나": 말한 사람 혼자의 일 → 우리 일정으로 확정하지 않는다
    if stay and status == "clue":
        status = "confirmed"  # "약속 그대로 7시야": 원래대로 하자는 확정
    if withdraw or vague_day(text, sent):
        status = "clue"  # 제안을 거둠, "이번 주말"(토·일), 없는 날짜("6월 31일")
    if status == "confirmed" and decided and not DECLARED.search(text):
        status = "proposed"  # "8시로 미루자"는 한 사람의 제안: 대답(동의)이나 반대 없는 넘어감을 기다린다
    day = _day(text[:shift.start()] + " " * len(shift.group(0)) + text[shift.end():] if shift else text, sent)
    who = getattr(event, "author", None)
    quote = _excerpt(text, action) or ""
    instead = DAY_INSTEAD.search(text)
    if day is not None and abs((day - sent.date()).days) > 366:
        day, status = None, "clue"  # "99주 뒤" 같은 먼 날짜는 잘못 읽었을 수 있다
    target, unclear = _target(text, state, sent, _day(instead.group(1), sent) if instead else day, last)
    target = _aspect(target, text)
    if shift and _shift_in_clock(shift, target and _at(target, zone), day):
        shift = None  # "21시 30분 미루자"는 30분이 아니라 21:30으로
    if unclear:  # 같은 날 약속이 여러 개이거나 항목 여러 개를 한 번에 말함 → 단서로만, 아무것도 바꾸지 않는다
        return ScheduleChange(change="changed", status="clue", item=unclear, who=who, quote=quote)
    if (status == "confirmed" and target is not None and not _explicit(text, target)
            and not PLACE.search(text) and not any(w in text for w in PART_OF_DAY)  # "저녁 8시에 보자"는 그 시간대 일정 이야기
            and not (MOVE.search(text) or TIME_TO.search(text) or shift or LATE_CLUE.search(text) or instead or cancel)):
        status = "proposed"  # 가리키는 말·바꾸자는 말 없이 시각만("4시에 보자") → 어느 일정인지 확정하지 않는다
    cancelled = target is not None and target.id in agreed and agreed[target.id] is None
    if cancelled:
        status = "clue"  # 이미 취소하기로 한 항목에 대한 말(취소를 되돌리는 말도 사람이 확인)
    back = cancelled and clock and not cancel and (
        _clock_time(clock, day or sent.date(), zone, _at(target, zone), part, sent) == _at(target, zone))
    if target is not None and (((UNCANCEL.search(text) or (cancelled and uncancel)) and not clock and not shift) or back):
        # "취소 취소", 취소 뒤 "다시 7시로 하자"(원래 시각): 취소를 되돌리는 말 → 단서로 남긴다(사라지지 않게)
        return ScheduleChange(change="changed", status="clue", item_id=target.id, item=_name(target),
                              before=_at(target, zone), who=who, quote=quote)
    if target is not None and stay and not clock and not shift and agreed.get(target.id):
        # "원래대로 하자": 확정된 변경(8시)을 원래 시각(7시)으로 되돌림
        before = _at(target, zone)
        return _change(target, before, before, status, who, quote, sent, text, start=agreed[target.id])

    if cancel and target is not None:
        when = _at(target, zone)
        cancel_day = _day(text[:cancel.end()], sent)  # "저녁 약속 취소하고 내일 10시에 보자"의 내일은 취소와 무관
        if cancel_day is not None and when is not None and when.date() != cancel_day:  # 약속은 오늘인데 "내일 약속 취소"
            return ScheduleChange(change="cancelled", status="clue", item=f"{_name(target)}(말한 날짜와 다름)",
                                  who=who, quote=quote)
        return ScheduleChange(change="cancelled", status=status, item_id=target.id, item=_name(target),
                              before=when, who=who, quote=quote)

    if target is not None and shift:
        if stay:
            return None
        before = _at(target, zone)  # 기록에 남는 '전'은 지금 일정
        if day is not None and before is not None and before.date() != day:  # "내일 약속 30분 늦게"인데 약속은 오늘
            return ScheduleChange(change="changed", status="clue", item=f"{_name(target)}(말한 날짜와 다름)",
                                  who=who, quote=quote)
        # "30분 더 늦게"만 이미 확정된 변경 위에 더한다. "30분 늦게 보자"를 되풀이·맞장구쳐도 같은 변화 1건
        start = (agreed.get(target.id) if "더" in shift.group(0) else None) or before
        minutes = _shift_minutes(shift)
        after = start + timedelta(minutes=minutes) if start and _shift_ok(shift, minutes) else None
        return _change(target, before, after, status, who, quote, sent, start=start)

    if clock:
        place = PLACE.search(text)
        before = _at(target, zone) if target is not None else None
        start = (agreed.get(target.id) or before) if target is not None else None
        if stay and not (before is not None and start != before):
            return None  # "8시 그대로야"는 변화 없음. 확정된 변경을 원래 시각으로 되돌리는 말만 남긴다
        # 새 일정: 가리키는 항목이 없거나, 옮기자는 말 없이 다른 날짜·다른 장소를 말할 때
        other_day = day is not None and before is not None and day != before.date()
        other_place = place is not None and not _explicit(text, target)
        if target is None or (not (MOVE.search(text) or instead) and (other_day or other_place)):
            if not (MEET.search(text) or PROPOSED.search(text) or CONFIRMED.search(text) or REPORTED.search(text)):
                return None
            when = None if unsure else _clock_time(clock, day or sent.date(), zone, None, part, sent)
            if when is not None and when < sent:
                status = "clue"  # 이미 지난 시각
            if last == "new" and MOVE.search(text) and not _explicit(text, target):
                status = "clue"  # 방금 잡은 새 일정을 옮기자는 말("내일 11시로 미루자") → 또 하나의 새 일정이 아니다
            elif target is None and MOVE.search(text):
                status = "clue"  # "식당 8시로 바꿈": 옮긴다는 말은 있는 일정을 가리킨다. 어느 일정인지 몰라 새 일정으로 확정하지 않는다
            return ScheduleChange(change="new", status=status if when else "clue", item=_label(place), after=when,
                                  who=who, quote=quote)
        if status == "clue" and not (MOVE.search(text) or MEETISH.search(text) or LATE_CLUE.search(text)
                                     or UNSETTLED.search(text) or HEDGE.search(text)):
            return None  # "저녁 8시에 혼자 일기 쓸 거야": 시각만 있고 약속을 바꾸는 말이 없음
        # 날짜는 원래 일정 기준("24시"를 두 번 말해도 같은 날 자정), 오전·오후 판단은 확정된 변경 기준
        when = None if unsure else _clock_time(clock, day or (before.date() if before else sent.date()), zone,
                                               start, part, sent)
        return _change(target, before, when, status, who, quote, sent, text, start=start)

    if target is not None and day is not None and not stay and (
            instead or (DAY_TO.search(text) and MOVE.search(text, DAY_TO.search(text).end()))):
        # 날짜만 옮김: 시각은 그대로("내일로 미뤄줘" → 내일 같은 시각)
        before = _at(target, zone)
        start = agreed.get(target.id) or before
        after = start.replace(year=day.year, month=day.month, day=day.day) if start else None
        return _change(target, before, after, status, who, quote, sent, text, start=start)

    if target is not None and not stay and (MOVE.search(text) or LATE_CLUE.search(text)):
        # 바뀐다는 말은 있는데 시각을 못 읽음 → 단서로만 남기고 일정은 건드리지 않는다
        return ScheduleChange(change="changed", status="clue", item_id=target.id, item=_name(target),
                              before=_at(target, zone), who=who, quote=quote)
    return None


_NOUN_DECISION = re.compile(r"확정|변경|연기|조정|취소|캔슬")  # 부정이 붙는 이름씨("확정 아님"). "보자 아니 9시"의 아니는 고쳐 말함
# 말한 사람이 혼자 한 일을 알리는 말: "나 저녁 약속 취소했어", "저 8시로 바꿨어요"
_SELF_DONE = re.compile(r"취소했|캔슬했|바꿨|미뤘|옮겼|당겼|잡았|정했|확정했")


def _personal(text: str) -> bool:
    """말한 사람 혼자의 일(친구·가족 약속, 혼자 바꾼 일). "우리 7시에 보자"처럼 함께 정하는 말이 있으면 아니다."""
    if TOGETHER.search(_WITH_THEM.sub(" ", text)):
        return False
    return bool(PERSONAL.search(text) or (utterance.self_subject(text) and _SELF_DONE.search(text)))


def _change(target: Item, before, after, status, who, quote, sent, text: str = "", start=None) -> ScheduleChange | None:
    start = start or before  # 방향 검사 기준: 이미 확정된 변경 시각(없으면 지금 일정)
    if after is None:
        status = "clue"
    elif before is not None and after == before:
        if start == before:
            return None  # 이미 그 시각 → 변화 없음
        # 확정된 변경(예: 9시)을 원래 시각(8시 45분)으로 되돌림 → 그것도 변화로 남겨야 다음 계산이 맞다
    elif start is not None and after != start and (
            (LATER.search(text) and after < start) or (EARLIER.search(text) and after > start) or clock.against(text, after, start)):
        status = "clue"  # "미루자"인데 더 이른 시각처럼 말과 방향이 반대 → 잘못 읽었을 수 있어 단서로만
    if after is not None and after < sent:
        status = "clue"  # 이미 지난 시각으로 바꾸자는 말 → 잘못 읽었을 수 있다
        if after.date() < sent.date():
            after = None  # 어제 이전("하루 앞당기자"인데 약속이 오늘)은 시각도 남기지 않는다
    return ScheduleChange(change="changed", status=status, item_id=target.id, item=_name(target),
                          before=before, after=after, who=who, quote=quote)


def _target(text: str, state: TripState, sent: datetime, day, last: str | None = None) -> tuple[Item | None, str | None]:
    """(가리키는 기존 항목, 고를 수 없으면 그 이유). 명시한 말이 없으면 그날 약속 하나를 고른다."""
    zone = ZoneInfo(state.tz)
    found = [(k, m) for k, words in REFERS.items() for m in words.finditer(text)]
    theirs = [(k, m) for k, m in found if _NOT_OURS.search(text[:m.start()])]
    found = [(k, m) for k, m in found if (k, m) not in theirs and not _reason(text, k, m, found)]
    if theirs and not found:
        return None, None  # "민수네 비행기 늦어졌대": 다른 사람의 예약 이야기
    # "약속 끝나고 10시에 보자"·"박물관 앞에서 보자": 기준점·장소로 말한 항목은 바꾸는 대상이 아니다
    kinds = {k for k, m in found if not (_ANCHORED.match(text, m.end()) or PLACE_AFTER.match(text, m.end()))}
    if not kinds and found:
        return None, None
    if len(kinds) > 1:
        kinds = _without_reasons(text, [(k, m) for k, m in found if k in kinds])
    if len(kinds) > 1:
        return None, "여러 항목(어느 것을 바꾸는지 불분명)"  # "저녁 약속은 8시로 하고 박물관 취소하자"
    kind = next(iter(kinds), None)
    if kind is None and (NOT_MEETING.search(text) or not (
            SHIFT.search(text) or LATE_CLUE.search(text) or (CLOCK.search(text) and MEETISH.search(text))
            or DAY_INSTEAD.search(text))):
        return None, None
    live = [i for i in state.items if i.type == (kind or "appointment") and i.status != "cancelled"]
    on_day = [i for i in live if (t := _at(i, zone)) and t.date() == (day or sent.date())]
    cands = (on_day or live) if kind else on_day  # 명시한 말이 있으면 다른 날 항목도 후보(새 일정·날짜 다름 판단용)
    part = next((v for w, v in PART_OF_DAY.items() if w in text), None)
    if part and (len(cands) > 1 or kind is None):  # "저녁"·"점심"처럼 때를 말했으면 그 시간대 항목만
        timed = [i for i in cands if (t := _at(i, zone)) and part[0] <= t.hour < part[1]]
        cands = timed if kind is None else (timed or cands)  # 가리키는 말 없이 "점심 12시"면 저녁 약속이 아니다
    if len(cands) == 1 and kind is None and last is not None and last != cands[0].id and not PLACE.search(text):
        # 가리키는 말이 없는데 앞 대화가 다른 항목 이야기("박물관 3시로" → "ㅇㅇ 3시로 하자") → 단정하지 않는다
        return None, f"{_name(cands[0])}(앞 대화는 다른 일정)"
    if len(cands) == 1:
        return cands[0], None
    return None, ("약속(여러 개 중 어느 것인지 불분명)" if len(cands) > 1 else None)


BOOKINGS = ("rental", "hotel", "flight")
# "민수네 비행기", "걔 숙소": 다른 사람의 예약
_NOT_OURS = re.compile(r"(?:[가-힣]{1,4}네|걔|쟤|친구|엄마|아빠|동생|언니|오빠|누나)(?:\s*(?:가|의|도))?\s*$")


def _reason(text: str, kind: str, m, found: list) -> bool:
    """이유로만 말한 예약: "비행기 늦대 저녁 9시로 미루자", "비행기 취소됐어 저녁 약속 9시로 미루자".
    가리키는 말 뒤에 바꾸는 말 없이 절이 끝나고, 바꾸는 말은 그 뒤에 있으면 이유다.
    비행기는 항공사가 정하므로(메일이 근거) 다른 항목의 시각 변경과 같이 나오면 이유로 본다."""
    if kind not in BOOKINGS:
        return False
    nxt = min((o.start() for k, o in found if k != kind and o.start() > m.start()), default=len(text))
    seg = text[m.end():nxt]
    if kind == "flight" and nxt < len(text) and not (CLOCK.search(seg) or SHIFT.search(seg)):
        return True
    end = _CLAUSE_END.search(seg)
    if end is None:
        return False
    head = seg[:end.start()]
    if CLOCK.search(head) or SHIFT.search(head) or CANCEL.search(head) or MOVE.search(head):
        return False
    tail = text[m.end() + end.end():]
    return bool(CLOCK.search(tail) or SHIFT.search(tail) or CANCEL.search(tail) or MOVE.search(tail))


def _reason_cancel(text: str, pos: int) -> bool:
    """"비행기 취소됐어 저녁 약속 9시로 미루자": 취소는 이유로 말한 비행기 것이고 저녁 약속은 옮긴다."""
    found = [(k, m) for k, words in REFERS.items() for m in words.finditer(text)]
    before = [(k, m) for k, m in found if m.end() <= pos]
    if not before:
        return False
    kind, m = max(before, key=lambda f: f[1].start())
    return _reason(text, kind, m, found)


def _without_reasons(text: str, found: list) -> set[str]:
    """"비행기 늦어서 저녁 약속 9시로 미루자": 앞 절의 비행기는 이유일 뿐 → 저녁 약속만.
    앞 절에도 시각·취소·옮기는 말이 있으면("저녁 약속은 8시로 하고 박물관 취소하자") 두 항목 그대로 둔다."""
    kinds = {k for k, _ in found}
    last_kind, last = max(found, key=lambda f: f[1].start())
    ends = [e.end() for e in _CLAUSE_END.finditer(text, 0, last.start())]
    if not ends:
        return kinds
    head = text[:ends[-1]]
    if any(m.start() >= ends[-1] for k, m in found if k != last_kind) or \
            CLOCK.search(head) or SHIFT.search(head) or CANCEL.search(head) or MOVE.search(head):
        return kinds
    return {last_kind}


def _explicit(text: str, target: Item | None) -> bool:
    if target is None:
        return False
    words = REFERS.get(target.type)
    return bool(words and words.search(text))


def _day_rules(text: str, sent: datetime):
    """말한 날짜. 여러 번 말하면 마지막("오늘 말고 내일" → 내일)."""
    found = []  # (위치, 날짜)
    for m in DAY_RE.finditer(text):
        found.append((m.start(), (sent + timedelta(days=DAY_WORDS[re.sub(r"\s", "", m.group(0))])).date()))
    for m in DAYS_LATER.finditer(text):  # "3일 뒤", "이틀 후", "2주 뒤"
        w = re.sub(r"\s", "", m.group(1))
        n = (DAYS_LATER_WORDS.get(w) or KOR_DIGIT.get(w[0])
             or int(w[:-1]) * (7 if w.endswith("주") else 1))
        found.append((m.start(), (sent + timedelta(days=n)).date()))
    for m in WEEKDAY.finditer(text):
        want, today = "월화수목금토일".index(m.group(2)), sent.date()
        monday = today - timedelta(days=today.weekday())
        mod = re.sub(r"\s", "", m.group(1) or "")
        if mod == "다다음주":
            found.append((m.start(), monday + timedelta(days=14 + want)))
        elif mod in ("다음주", "담주", "차주", "내주"):
            found.append((m.start(), monday + timedelta(days=7 + want)))
        elif mod in ("이번주", "금주"):
            found.append((m.start(), monday + timedelta(days=want)))
        else:  # 요일만: 오늘 이후 가장 가까운 그 요일
            found.append((m.start(), today + timedelta(days=(want - today.weekday()) % 7)))
    for m in MONTH_DAY.finditer(text):
        day, year = int(m.group(2)), sent.year
        if m.group(1):  # "6월 30일". 이미 지난 달이면 내년
            month = int(m.group(1))
            if (month, day) < (sent.month, sent.day):
                year += 1
        else:
            month = sent.month
            if day < sent.day:  # 이미 지난 날짜면 다음 달 ("31일에 3일 보자" → 다음 달 3일)
                year, month = (year + 1, 1) if month == 12 else (year, month + 1)
        try:
            found.append((m.start(), sent.date().replace(year=year, month=month, day=day)))
        except ValueError:
            pass
    return max(found)[1] if found else None


def _pick_clock(text: str, whole: str):
    """(쓸 시각, 오전·오후 말, 고를 수 없는지). 여러 시각이면 마지막(고친 시각).
    오전·오후 말은 앞 시각이나 메시지의 '저녁·밤·오후'(없으면 '오전·아침·새벽')에서 물려받는다("내일 저녁 약속 9시" → 21시)."""
    clocks = list(CLOCK.finditer(text))
    if not clocks:
        return None, None, False
    last = clocks[-1]
    if len(clocks) > 1 and re.match(r"\s*(?:에서|부터)\s*", text[clocks[-2].end():last.start()]) and \
            re.match(r"\s*까지", text[last.end():]):
        last = clocks[-2]  # "3시부터 5시까지 보자" → 시작 시각. ("8시에서 9시로"는 고친 시각)
    part = next((c.group(1) for c in reversed(clocks) if c.group(1)), None)
    if part is None:
        part = next((w for w in (*PM, "오전", "아침", "새벽") if w in whole), None)  # "내일 아침 … 7시10분" → 07:10
        if part is None and "조식" in whole and 5 <= int(last.group(2) or last.group(5) or 0) <= 11:
            part = "아침"  # "9시에 조식" → 09:00. "조식 먹고 3시에 보자"는 조식 시각이 아니다
    gap = text[clocks[0].end():last.start()]
    unsure = bool(RANGE.search(text) or (len(clocks) > 1 and (ALTERNATIVE.search(gap) or CHOICE.search(
        text, clocks[0].end()))))
    return last, part, unsure


_CLAUSE_END = re.compile(r"(?:대|래|서|고|니까|는데|던데)(?=[\s,.!~])|[,.!?~]")


def _about_other_booking(text: str, pos: int) -> bool:
    """시각·취소 말 바로 앞의 주어가 다른 예약(비행기·숙소…)이면 True. "비행기 늦어서 저녁 약속 9시로"는 저녁 약속."""
    before = text[:pos]
    other = max((m.end() for m in OTHER_BOOKING.finditer(before)), default=-1)
    ours = max((m.end() for r in REFERS.values() for m in r.finditer(before)), default=-1)
    if other < 0 and ours < 0:  # 앞에 주어가 없으면 문장 전체로
        return bool(OTHER_BOOKING.search(text)) and not any(r.search(text) for r in REFERS.values())
    if other > ours and _CLAUSE_END.search(text[other:pos]) and (MOVE.search(text[pos:]) or any(r.search(text[pos:]) for r in REFERS.values())):
        return False  # "비행기 늦대 저녁 9시로 미루자": 다른 예약 이야기는 이유이고, 뒤 문장이 우리 일정을 옮긴다
    return other > ours


def _minutes_before(m: re.Match, after: str) -> int:
    """"7시 10분 전"·"자정 10분 전"의 10. 그런 말이 없으면 0. after: 시각 바로 뒤의 글."""
    if m.group(4):
        return int(m.group(4)) if MINUTES_BEFORE.match(after) else 0
    said = BEFORE.match(after)
    return int(said[1]) if said else 0


def _fixed(m: re.Match, day, zone, part: str | None, sent: datetime) -> datetime | None:
    """오전·오후를 짐작할 것이 없는 시각은 채팅과 같은 규칙(tools/clock)으로 읽는다: 밤 12시·24시·0시·밤 1시·"09:30". 아니면 None."""
    minutes = _minutes_before(m, m.string[m.end():])
    if minutes > 59:
        return None
    minus = timedelta(minutes=minutes)  # "7시 10분 전": 7시를 정한 뒤에 뺀다(날짜가 넘어가도 맞게)
    if m.group(7) == "정오":
        return datetime(day.year, day.month, day.day, 12, tzinfo=zone) - minus
    text = clock.plain(m.group(0)[:m.start(4) - m.start()] if m.group(4) and minutes else m.group(0)).strip()
    if m.group(1) is None and part == "밤":
        text = f"밤 {text}"
    said = re.fullmatch(clock.CLOCK, text)
    if said is None or (read := clock.hour24(said)) is None:
        return None
    at = datetime(day.year, day.month, day.day, sent.hour if day == sent.date() else 12, tzinfo=zone)
    named = (word := _day(m.string, sent)) is not None and word > sent.date()
    if read[0] >= 24 or read[0] == 0:
        return clock.on(at, read, named) - minus
    if said[2][0] == "0" and m.group(1) is None and part not in (*PM, "점심"):
        when = clock.on(at, read) - minus
        return when if when > sent else None  # 이미 지난 "09:30"은 저녁을 뜻했을 수 있다
    return None


def _clock_rules(m: re.Match, day, zone, reference: datetime | None, part: str | None, sent: datetime) -> datetime | None:
    if (fixed := _fixed(m, day, zone, part, sent)) is not None:
        return fixed
    minus = timedelta(0)  # 정오·자정은 위(_fixed)에서 읽었다
    if m.group(5):  # "7:30"
        hour, minute = int(m.group(5)), int(m.group(6))
    else:
        hour = int(m.group(2))
        minute = 30 if m.group(3) == "반" else int(m.group(4) or 0)
        if minute > 59:
            return None  # "8시 70분 전": 읽을 수 없는 시각 → 단서로만
        if _minutes_before(m, m.string[m.end():]):  # "7시 10분 전": 7시를 정한 뒤에 뺀다
            minus, minute = timedelta(minutes=minute), 0
    part = m.group(1) or part
    if hour > 24 or minute > 59:
        return None
    if hour == 0:
        hour, part = 24, None  # "0시"는 오전·오후·저녁과 상관없이 그날 밤이 지난 자정
    small_hours = part == "새벽" or (part == "밤" and 1 <= hour <= 4)  # "밤 1시"·"새벽 1시"는 그날 밤이 지난 새벽
    if hour == 24 or (hour == 12 and part == "밤"):  # 자정은 그날 밤이 지난 다음 날 00:00
        hour, day = 0, day + timedelta(days=1)
    elif hour == 12 and part in ("새벽", "오전"):
        hour = 0
    elif small_hours:
        pass
    elif part in PM and hour < 12 or part == "점심" and hour < 6:
        hour += 12
    elif part is None and hour < 12 and reference is not None:
        # "8시"처럼 오전·오후가 없으면 기존 일정의 시각(하루 중 시각)에 가까운 쪽 (19:00 저녁 약속 → 20:00)
        ref = datetime(day.year, day.month, day.day, reference.hour, reference.minute, tzinfo=zone)
        am = datetime(day.year, day.month, day.day, hour, minute, tzinfo=zone) - minus
        return min((am, am + timedelta(hours=12)), key=lambda t: abs(t - ref))
    elif part is None and day == sent.date() and hour < 12:
        # 기준 일정 없이 오늘 "8시에 보자"(오후 2시에 보냄) → 앞으로 올 가장 가까운 8시(20:00). korean-datetime의 방식
        am = datetime(day.year, day.month, day.day, hour, minute, tzinfo=zone) - minus
        return am if am > sent else am + timedelta(hours=12) if am + timedelta(hours=12) > sent else am
    elif part is None and 1 <= hour <= 7:
        hour += 12  # 다른 날 "7시에 보자"는 새벽보다 저녁으로 읽는다
    when = datetime(day.year, day.month, day.day, hour % 24, minute, tzinfo=zone) - minus
    if small_hours and when <= sent:
        when += timedelta(days=1)
    return when


def _shift_in_clock(m: re.Match, at: datetime | None, day, before: str = "") -> bool:
    """이동량으로 읽은 "30분"이 "21시 30분"의 분인지. before: m의 글 앞에 있던 말."""
    return bool(m.group(4)) and clock.in_clock(before + m.string, len(before) + m.start(4), at, day)


def _shift_minutes(m: re.Match) -> int:
    if m.group(1):
        minutes = int(m.group(1)) * 60 + (30 if m.group(2) else int(m.group(3) or 0))
    elif m.group(4):
        minutes = int(m.group(4))
    else:  # 날짜 단위: "3일"·"2주"·"이틀"
        days = DAY_UNITS[m.group(7)] if m.group(7) else int(m.group(5)) * (7 if m.group(6).startswith("주") else 1)
        minutes = days * 24 * 60
    earlier = m.group(9) in ("일찍", "먼저", "당겨", "당기", "당길", "앞당", "땡기", "땡겨") or (
        not m.group(9) and m.group(8) == "앞")
    return -minutes if earlier else minutes


def _shift_ok(m: re.Match, minutes: int) -> bool:
    """이동량이 말이 되는지: 시간·분은 하루까지, 날짜는 일주일까지."""
    days_unit = m.group(5) or m.group(7)
    return abs(minutes) <= (MAX_SHIFT_DAYS * 24 * 60 if days_unit else MAX_SHIFT_MIN)


def _label(place: re.Match | None) -> str:
    """새 일정 이름: 일반 장소 말만("공항 카페"). 사람 이름·동네·건물 이름은 남기지 않는다."""
    words = [w for w in place.group(1).split() if w in VENUES] if place else []
    return " ".join(words) or "새 약속"


# 발췌에 붙여도 되는 다음 낱말: 일정을 말하는 동사·때 말만
_QUOTE_WORDS = (r"(?:보자|봐|볼|만나|미루|미뤄|미룰|당기|당겨|당길|옮기|옮겨|옮길|바꾸|바꿔|바꿀|바꿨|하자|해|할|하면|"
                r"어때|어떠|늦게|일찍|늦추|늦춰|변경|연기|조정|취소|캔슬|땡기|땡겨|앞당|시작|정하|정했|확정|그대로|말고|대신)")


def _excerpt(text: str, action: re.Match | None) -> str | None:
    """인용으로 남길 짧은 발췌: 원문의 연속 구간만(채점기가 원문과 대조한다).
    감지한 시각·이동·취소 말 + 조사 + 바로 뒤의 동사, 그리고 바로 붙은 가리키는 말("약속 8시로")만 앞에 붙인다.
    사이에 다른 말이 끼면("약속 지수랑 9시로") 가리키는 말을 빼서, 이름·병원·사연이 발췌에 들어갈 수 없다."""
    if action is None:
        return None
    text = action.string  # 부정 뒤만 읽은 경우("미루지 말고 9시로")에도 위치가 맞게 찾은 글 그대로
    start = action.start()
    lead = re.search(r"(" + "|".join(r.pattern for r in REFERS.values()) + r")(?:은|는|을|를|도)?\s*$", text[:start])
    if lead and not _LONG_NUMBER.search(lead.group(0)):
        start = lead.start()
    rest = text[action.end():]
    particle = re.match(r"(?:으로|로|에|까지|부터)", rest)
    end = action.end() + (particle.end() if particle else 0)
    verb = _VERB.match(text, end)
    if verb:
        end = verb.end()
    span = text[start:end].strip()
    return None if _LONG_NUMBER.search(span) else span[:40]


# 동사는 어간에 흔한 끝말까지만, 그 뒤에 한글이 이어지면 낱말 일부("할머니"·"해수"·"하자김민수")라 붙이지 않는다
_VERB = re.compile(r"\s*(" + _QUOTE_WORDS + r"(?:자|요|게|줘|래|까|어|야|도)?)(?![가-힣])")


def _at(item: Item, zone) -> datetime | None:
    value = getattr(item, TIME_FIELD.get(item.type, "at"), None)
    return parse_aware(value).astimezone(zone) if value else None


def _name(item: Item) -> str:
    if item.type == "flight" and getattr(item, "flight", None):
        return getattr(item, "name", None) or f"항공편 {item.flight}"
    return getattr(item, "name", None) or item.id


def _aspect(item: Item | None, text: str) -> Item | None:
    """"렌터카 반납 11시로": 항목에 적힌 시각(받는 시각)이 아닌 다른 시각 이야기 → 원래 시각은 모르는 것으로 둔다."""
    if item is None or not (rule := OTHER_ASPECT.get(item.type)) or not rule.search(text):
        return item
    return item.model_copy(update={TIME_FIELD[item.type]: None, "name": f"{_name(item)} {ASPECT_NAME[item.type]}"})


# ---- 날짜·시각 해석: korean-datetime(MIT, github.com/jjlee6496/korean-datetime)에 맡긴다 ----
# 독립 예문(ko-chrono 메신저·스트레스 231개)에서 우리 규칙 110개, korean-datetime 177개를 맞혀 해석은 라이브러리로 바꿨다.
# 오전·오후를 라이브러리가 추측한 경우(MERIDIEM)만 우리 규칙(기존 일정 시각에 가까운 쪽, 메시지의 저녁·밤)으로 정한다.
_STANDALONE_DAY = re.compile(r"(?<![가-힣])(?:(?:내일|낼)\s*모레|오늘|내일|낼|모레|글피)(?=\s|$|[에은는도,.!?~])")


def vague_day(text: str, sent: datetime) -> bool:
    """날짜를 말했는데 하나로 정할 수 없음: "이번 주말"(토·일), 없는 날짜("6월 31일")."""
    found = _kdt(text, sent)
    if any(Ambiguity.MULTI_DAY_TIME in r.ambiguities for r in found):
        return True
    return bool(MONTH_DAY.search(text) and re.search(r"\d\s*월", text)
                and not any(r.kind in (Kind.DATE, Kind.DATETIME) for r in found))


def _kdt(text: str, sent: datetime) -> list:
    return parse_all(text, now=sent.replace(tzinfo=None))


def _day(text: str, sent: datetime, *, single: bool = False):
    """말한 날짜. 여러 번 말하면 마지막("오늘 말고 내일" → 내일). 라이브러리가 못 읽으면 우리 규칙."""
    dated = [r for r in _kdt(text, sent) if r.kind in (Kind.DATE, Kind.DATETIME)
             and r.grain in (Grain.DAY, Grain.HOUR, Grain.MINUTE)]
    if single and (len(dated) != 1 or Ambiguity.MULTI_DAY_TIME in dated[0].ambiguities):
        return None  # 날짜가 여러 개거나 분명하지 않으면 별도 계획으로 단정하지 않는다.
    if dated:
        r = dated[-1]  # 범위("6월 1일 3시부터 5시까지")는 시작 날짜
        if Ambiguity.SAME_WEEKDAY in r.ambiguities:
            return sent.date()  # 월요일에 "월요일 저녁"은 오늘(라이브러리는 다음 주로 읽는다)
        if Ambiguity.DAY_ATTRIBUTION in r.ambiguities and r.start.hour < 6:
            # "오늘 자정"·"오늘 밤 1시": 라이브러리는 이미 다음 날로 옮긴다. 날짜는 말한 날, 넘기는 건 시각 계산이 한다
            return (r.start - timedelta(days=1)).date()
        if back := re.search(r"시 -(\d+)분", clock.plain(r.text)):
            # "모레 0시 10분 전": 라이브러리는 이미 전날로 옮긴다. 날짜는 말한 날, 빼는 건 시각 계산이 한다
            return (r.start + timedelta(minutes=int(back[1]))).date()
        return r.start.date()
    # 라이브러리가 문장을 통째로 못 읽은 드문 경우("내일 두시 반에 거기서 봐")만, 독립된 날짜 낱말일 때 우리 규칙.
    # "내일정 확인해줘"·"오늘의집"·"3일 연속"은 날짜가 아니다
    return _day_rules(text, sent) if _STANDALONE_DAY.search(text) else None


def _clock_time(m: re.Match, day, zone, reference: datetime | None, part: str | None, sent: datetime) -> datetime | None:
    """CLOCK 위치의 시각. 날짜(day)는 우리가 정한 날짜, 시·분은 라이브러리 해석."""
    if (fixed := _fixed(m, day, zone, part, sent)) is not None:
        return fixed
    hit = next((r for r in _kdt(m.string, sent)
                if r.kind in (Kind.TIME, Kind.DATETIME) and r.span[0] <= m.start(2) < r.span[1]), None) \
        if m.group(2) else None
    guessed = {Ambiguity.MERIDIEM, Ambiguity.NOON_OR_MIDNIGHT}
    if hit is None or hit.is_range or _minutes_before(m, m.string[m.end():]) or (m.group(1) is None and part is not None) or guessed & set(hit.ambiguities):
        return _clock_rules(m, day, zone, reference, part, sent)  # 오전·오후·정오/자정 추측은 우리 규칙으로
    start = hit.start  # 범위("3시부터 5시까지")면 시작
    when = datetime(day.year, day.month, day.day, start.hour, start.minute, tzinfo=zone)
    small_hours = (Ambiguity.DAY_ATTRIBUTION in hit.ambiguities
                   or (Ambiguity.CYCLE_SHIFTED in hit.ambiguities and re.search(r"새벽|밤", hit.text)))
    if small_hours and start.date() > sent.date() and when.date() == sent.date():
        when += timedelta(days=1)  # "밤 1시"·"새벽 1시" → 그날 밤이 지난 새벽. 다른 지난 시각은 넘기지 않는다(단서)
    return when
