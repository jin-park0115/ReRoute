"""#119 일정 변화 감지 예문 표: 범주별 기대 결과. test_schedule_table.py와 make_main_snapshot.py가 같이 쓴다.

규칙을 고치기 전에 여기 예문부터 늘린다. 기준 상태: trip_state.json에서 저녁 약속(APT-1)만 오늘(5/24 월) 19:00,
박물관 입장(TKT-1)은 내일 14:00. 메시지는 5/24 14:00에 보낸 것.

한 줄: (범주, 메시지, 결정, 변화 종류, 확실성, 항목 ID, 바뀐 시각 "MM-DD HH:MM")
감지가 없으면 뒤 네 칸은 None. 결정이 None이면 '일정 변화 결정(change_*)이 아니기만 하면 됨'(#28 규칙에 맡김).
"""

NO = (None, None, None, None)
CASES = [
    # 시각을 바꾸는 말
    ("시각", "저녁 8시로 미루자", "change_proposed", "changed", "proposed", "APT-1", "05-24 20:00"),
    ("시각", "약속 7시 반으로 미루자", "change_proposed", "changed", "proposed", "APT-1", "05-24 19:30"),
    ("시각", "저녁 6시 반으로 당기자", "change_proposed", "changed", "proposed", "APT-1", "05-24 18:30"),
    ("시각", "저녁 8시로 바꾸자", "change_proposed", "changed", "proposed", "APT-1", "05-24 20:00"),
    ("시각", "저녁 8시로 바꿨어", "change_confirmed", "changed", "confirmed", "APT-1", "05-24 20:00"),
    ("시각", "여덟 시로 미루자", "change_proposed", "changed", "proposed", "APT-1", "05-24 20:00"),
    ("시각", "저녁 8시 30분으로 하자", "change_proposed", "changed", "proposed", "APT-1", "05-24 20:30"),
    ("시각", "늦으니까 저녁 9시로 하자", "change_proposed", "changed", "proposed", "APT-1", "05-24 21:00"),
    ("시각", "괜찮아 8시로 하자", "change_proposed", "changed", "proposed", "APT-1", "05-24 20:00"),
    ("시각", "저녁 24시로 미루자", "change_proposed", "changed", "proposed", "APT-1", "05-25 00:00"),
    ("시각", "밤 12시에 보자", "change_proposed", "changed", "proposed", "APT-1", "05-25 00:00"),
    # 제안
    ("제안", "8시 어때?", "change_proposed", "changed", "proposed", "APT-1", "05-24 20:00"),
    ("제안", "8시로 미룰까", "change_proposed", "changed", "proposed", "APT-1", "05-24 20:00"),
    ("제안", "8시로 미룰지 생각해 보자", "change_proposed", "changed", "proposed", "APT-1", "05-24 20:00"),
    ("제안", "20분 일찍 볼까?", "change_proposed", "changed", "proposed", "APT-1", "05-24 18:40"),
    # 시각이 여러 개
    ("여러 시각", "저녁 약속 8시에서 9시로 미루자", "change_proposed", "changed", "proposed", "APT-1", "05-24 21:00"),
    ("여러 시각", "8시 말고 9시로 하자", "change_proposed", "changed", "proposed", "APT-1", "05-24 21:00"),
    ("여러 시각", "저녁 8시에 보자 아니 9시에 보자", "change_proposed", "changed", "proposed", "APT-1", "05-24 21:00"),
    ("여러 시각", "8시나 9시에 보자", "clue_only_unverified", "changed", "clue", "APT-1", None),
    ("여러 시각", "7~8시에 보자", "clue_only_unverified", "changed", "clue", "APT-1", None),
    # 상대 시각
    ("상대 시각", "30분 늦게 보자", "change_proposed", "changed", "proposed", "APT-1", "05-24 19:30"),
    ("상대 시각", "한 시간 늦게 보자", "change_proposed", "changed", "proposed", "APT-1", "05-24 20:00"),
    ("상대 시각", "1시간 반 늦게 보자", "change_proposed", "changed", "proposed", "APT-1", "05-24 20:30"),
    ("상대 시각", "약속 1시간 30분 늦게 보자", "change_proposed", "changed", "proposed", "APT-1", "05-24 20:30"),
    ("상대 시각", "삼십 분 일찍 보자", "change_proposed", "changed", "proposed", "APT-1", "05-24 18:30"),
    # 말과 방향이 반대·애매 → 단서
    ("단서", "저녁 6시로 미루자", "clue_only_unverified", "changed", "clue", "APT-1", "05-24 18:00"),
    ("단서", "저녁 약속 9시 미확정", "clue_only_unverified", "changed", "clue", "APT-1", "05-24 21:00"),
    ("단서", "저녁 약속 좀 미뤄야 할 듯", "clue_only_unverified", "changed", "clue", "APT-1", None),
    # 새 일정과 날짜
    ("새 일정", "내일 10시에 공항 카페에서 보자", "change_proposed", "new", "proposed", None, "05-25 10:00"),
    ("새 일정", "내일모레 저녁 8시에 보자", "change_proposed", "new", "proposed", None, "05-26 20:00"),
    ("새 일정", "금요일 저녁 7시에 보자", "change_proposed", "new", "proposed", None, "05-28 19:00"),
    ("새 일정", "다음 주 금요일 저녁 8시에 보자", "change_proposed", "new", "proposed", None, "06-04 20:00"),
    ("새 일정", "6월 30일 오후 2시에 만나자", "change_proposed", "new", "proposed", None, "06-30 14:00"),
    ("날짜 이동", "오늘 말고 내일 저녁 8시에 보자", "change_proposed", "changed", "proposed", "APT-1", "05-25 20:00"),  # 오늘 약속을 내일로(새 일정으로 남기면 약속이 둘)
    ("새 일정", "내일 점심 1시에 볼까?", "change_proposed", "new", "proposed", None, "05-25 13:00"),
    # 취소
    ("취소", "저녁 약속 취소하자", "change_proposed", "cancelled", "proposed", "APT-1", None),
    ("취소", "저녁 약속 취소할까?", "change_proposed", "cancelled", "proposed", "APT-1", None),
    ("취소", "비 오니까 저녁 약속 취소하자", "change_proposed", "cancelled", "proposed", "APT-1", None),
    ("취소", "내일 박물관 취소됐어", "change_confirmed", "cancelled", "confirmed", "TKT-1", None),
    ("취소", "저녁 약속 없던 일로 하자", "change_proposed", "cancelled", "proposed", "APT-1", None),
    ("취소", "내일 저녁 약속 취소하자", "clue_only_unverified", "cancelled", "clue", None, None),  # 약속은 오늘
    ("취소", "약속 취소 아냐 9시로 하자", "change_proposed", "changed", "proposed", "APT-1", "05-24 21:00"),
    # 변화 없음(부정·그대로·지난 일)
    ("변화 없음", "저녁 약속 취소 안 해도 돼", None, *NO),
    ("변화 없음", "약속 취소는 하지 말자", None, *NO),
    ("변화 없음", "8시로 미루지 말자", None, *NO),
    ("변화 없음", "저녁 7시 그대로야", None, *NO),
    ("변화 없음", "저녁 7시로 하자", None, *NO),  # 이미 7시
    ("변화 없음", "어제 8시에 본 식당 좋더라", None, *NO),
    ("변화 없음", "2시간 뒤에 보자", None, *NO),
    # 다른 예약 이야기(약속 변경 아님)
    ("항공 단서", "비행기 9시로 바꿨대", "change_confirmed", "changed", "confirmed", "FLT-1", "05-24 21:00"),  # 내용이 정해진 결과면 확정(항공사 메일이 있으면 메일 우선)
    ("예약", "렌터카 픽업 8시로 하자", "change_proposed", "changed", "proposed", "CAR-1", "05-24 20:00"),  # 우리 예약도 일정
    ("예약", "숙소 체크인 10시로 하자", "change_proposed", "changed", "proposed", "HTL-1", "05-24 22:00"),
    ("다른 예약", "기차 9시로 바꿨어", None, *NO),
    ("다른 예약", "택시 9시로 부르자", None, *NO),
    ("다른 예약", "공연 8시로 미뤄졌대", None, *NO),
    ("다른 예약", "카페 마감 10시로 바꿨대", None, *NO),
    ("항공 단서", "비행기 9시로 바꿨대, 저녁 약속은 그대로", "clue_only_unverified", "changed", "clue", None, None),  # 두 항목 이야기
    ("예약", "저녁 먹고 숙소 체크인 10시로 바꾸자", "change_proposed", "changed", "proposed", "HTL-1", "05-24 22:00"),  # 저녁은 기준점
    ("다른 예약", "렌터카 8시로 바꿔줘", "not_followed", *NO),
    ("다른 예약", "비행기 늦어서 저녁 약속 9시로 미루자", "change_proposed", "changed", "proposed", "APT-1", "05-24 21:00"),
    # 지연 알림은 #28 지연 계산이 맡는다
    ("지연", "버스 40분 늦어 애월 그 식당에서 보자", None, *NO),
    ("지연", "40분 늦겠어 애월 그 식당에서 보자", None, *NO),
    ("항공 단서", "비행기 30분 연착이래", "clue_only_unverified", "changed", "clue", "FLT-1", None),
    # 사적 대화(원문을 남기지 않음)
    ("사적", "오늘 날씨 좋다", "ignore_private", *NO),
    ("사적", "한시름 놨다", "ignore_private", *NO),
    ("사적", "세 시즌 정주행했어", "ignore_private", *NO),
    ("사적", "한 시도 못 쉬었어", "ignore_private", *NO),
    ("사적", "나 3시에 낮잠 잘래", "ignore_private", *NO),
    ("사적", "나 머리 스타일 바꿨어", "ignore_private", *NO),
    ("사적", "엄마가 폰 바꿔줬어", "ignore_private", *NO),
    ("사적", "어젯밤 두 시에 잤어", "ignore_private", *NO),
    ("사적", "어제 걔랑 3시간 싸웠어", "ignore_private", *NO),
    ("사적", "어제 저녁 8시에 혼자 울었어", "ignore_private", *NO),
    ("사적", "저녁 8시로 미루자 하 기분 좋다", "ignore_private", *NO),  # 감정 말이 섞이면 원문을 남기지 않는 쪽
    # 민감 정보: 변화가 없으면 원문 없이 버리고, 실제 일정 변화는 민감한 말을 뺀 발췌로 잡는다(로컬 판정만)
    ("민감", "내 번호 010-1234-5678로 연락해 저녁 8시에 보자", "change_proposed", "changed", "proposed", "APT-1", "05-24 20:00"),
    ("민감", "내 번호 010 1234 5678 저녁 9시로 하자", "change_proposed", "changed", "proposed", "APT-1", "05-24 21:00"),
    ("민감", "계좌 110-123-456789로 보내줘", "ignore_sensitive", *NO),
    ("민감", "내일 10시에 서울 강남구 테헤란로 123 김철수네 집에서 보자", "change_proposed", "new", "proposed", None, "05-25 10:00"),
    ("사정", "병원 갔다 와서 저녁 8시에 보자", "change_proposed", "changed", "proposed", "APT-1", "05-24 20:00"),  # 이유(병원)는 빼고 변화만
    ("민감", "숙소비 5만원 보내줘", "ignore_sensitive", *NO),
]

# ---- 영역별 동시 리뷰(개인정보·시각·슬랙·Codex)에서 나온 예문 ----
CASES += [
    # 일정 말과 민감 정보가 섞이면 변화만 잡는다(인용에 번호·돈·주소가 없다)
    ("민감", "저녁 9시로 하자 내 번호 +82 10 1234 5678", "change_proposed", "changed", "proposed", "APT-1", "05-24 21:00"),
    ("민감", "저녁 9시로 하자 내 번호 공일공 일이삼사 오육칠팔", "change_proposed", "changed", "proposed", "APT-1", "05-24 21:00"),
    ("민감", "저녁 9시로 하자 신한 110 123 456789로 부탁", "change_proposed", "changed", "proposed", "APT-1", "05-24 21:00"),
    ("민감", "저녁 9시로 하자 메일은 minji.kim@gmail.com", "change_proposed", "changed", "proposed", "APT-1", "05-24 21:00"),
    ("민감", "저녁 9시로 하자 3만 원씩 걷자", "change_proposed", "changed", "proposed", "APT-1", "05-24 21:00"),
    ("민감", "저녁 9시로 하자 50000원 줘", "change_proposed", "changed", "proposed", "APT-1", "05-24 21:00"),
    ("민감", "저녁 9시로 하자 김민지 주민번호 900101-2345678", "change_proposed", "changed", "proposed", "APT-1", "05-24 21:00"),
    ("사정", "저녁 약속 미루자 엄마 입원하셨어", "ignore_sensitive", *NO),  # 바뀐 변화를 못 읽으면 사정 이야기로 버림
    ("사정", "약속 9시로 미루자 민지 남친이 온대", "change_proposed", "changed", "proposed", "APT-1", "05-24 21:00"),
    ("사정", "약속 취소하자 걔랑 헤어졌대", "change_proposed", "cancelled", "proposed", "APT-1", None),
    ("사정", "약속 취소하자 민지 임신했대", "change_proposed", "cancelled", "proposed", "APT-1", None),  # "했대": 남이 한 말
    ("민감", "8시에 보자 비밀번호는 1234", "change_proposed", "changed", "proposed", "APT-1", "05-24 20:00"),
    # 사정(건강·연애)은 이유로만 빼고 변화를 잡는다. 변화가 아니면 민감 정보로 버린다(#119)
    ("사정", "병원 가야 해서 9시로 약속 미루자", "change_proposed", "changed", "proposed", "APT-1", "05-24 21:00"),
    ("사정", "치과 때문에 약속 30분 늦게 보자", "change_proposed", "changed", "proposed", "APT-1", "05-24 19:30"),
    ("사정", "나 병원 가", "ignore_sensitive", *NO),
    ("사정", "병원 9시에 예약했어", "ignore_sensitive", *NO),
    ("사정", "9시에 정신과 상담 있어", "ignore_sensitive", *NO),
    ("사정", "병원 때문에 숙소 예약 취소해", "ignore_sensitive", *NO),  # 지시는 따르지 않고 원문도 남기지 않음
    ("사정", "약속 9시로 미루자 병원 가야 해서 짜증나", "ignore_sensitive", *NO),  # 감정이 섞이면 지금처럼 버림
    ("사정", "저녁 약속 9시로 하자 병원 번호 010-1234-5678", "change_proposed", "changed", "proposed", "APT-1", "05-24 21:00"),  # 번호·이유는 빼고 변화만
    # 여행과 상관없는 약속: 여행 기간(첫 일정 하루 전 ~ 마지막 일정 하루 뒤) 밖의 새 일정은 사적 대화(#119)
    ("여행 밖", "나 다음 주 수요일 7시에 친구 만나", "ignore_private", *NO),
    ("여행 밖", "담주 토요일 2시에 카페에서 보자", "ignore_private", *NO),
    ("여행 밖", "다음 주 금요일에 서울에서 밥 먹자", "ignore_private", *NO),
    # 말한 사람 혼자의 약속은 확정하지 않는다. 같이 보자는 말이 있으면 함께 정하는 약속
    ("혼자 약속", "나 내일 10시에 친구 만나", "clue_only_unverified", "new", "clue", None, "05-25 10:00"),
    ("혼자 약속", "나 내일 10시에 친구 만나 우리도 같이 볼래?", "change_proposed", "new", "proposed", None, "05-25 10:00"),
    ("혼자 약속", "나 친구 만나서 늦어 저녁 9시로 미루자", "change_proposed", "changed", "proposed", "APT-1", "05-24 21:00"),
    ("여행 밖", "저녁 약속 다음 주로 미루자", "clue_only_unverified", "changed", "clue", "APT-1", None),  # 기존 항목은 그대로 감지
    # 항공편은 항공사 메일(#12 연쇄 계산)이 기준. 대화는 "바뀔 수도 있다"는 단서로만(#119)
    ("항공 단서", "KE1207 결항이래", "clue_only_unverified", "changed", "clue", "FLT-1", None),
    ("항공 단서", "비행기 지연될 수도 있대", "clue_only_unverified", "changed", "clue", "FLT-1", None),
    ("항공 단서", "나 비행기 1시간 연착이야", None, *NO),  # 말한 사람 자신의 비행기 → 동행자 도착 이야기(#28)
    ("항공 단서", "비행기 늦어서 저녁 약속 9시로 미루자", "change_proposed", "changed", "proposed", "APT-1", "05-24 21:00"),
    # 동행자끼리의 예약 조정 제안은 지시가 아니라 감지(알림·확인만). "…해줘"만 지시
    ("예약 제안", "내일 비행기 10시로 바꾸자", "change_proposed", "changed", "proposed", "FLT-1", "05-25 22:00"),
    ("예약 제안", "숙소 취소하자", "change_proposed", "cancelled", "proposed", "HTL-1", None),
    # 리뷰에서 찾은 오탐·누락(#119)
    ("항공 단서", "비행기 타기 전에 공항에서 일찍 보자", None, *NO),  # 만나는 이야기, 항공 소식 아님
    ("항공 단서", "비행기 늦게 타면 안 돼", None, *NO),
    ("항공 단서", "KTX 123 지연된대", None, *NO),  # KTX 123을 편명으로 읽지 않음
    ("항공 단서", "나도 비행기 연착이래", None, *NO),  # 말한 사람 자신의 비행기
    ("항공 단서", "비행기 늦대 저녁 9시로 미루자", "change_proposed", "changed", "proposed", "APT-1", "05-24 21:00"),
    ("혼자 약속", "나 내일 10시에 친구랑 같이 만나", "clue_only_unverified", "new", "clue", None, "05-25 10:00"),
    ("혼자 약속", "나 내일 10시에 엄마 만나 다들 알아둬", "clue_only_unverified", "new", "clue", None, "05-25 10:00"),
    # 단톡방 멤버는 동행자: 사람이 붙은 비행기는 동행자 비행기, 우리·편명·도착 시각이 맞으면 여행자 항공편(#119)
    ("항공 단서", "지수 비행기 늦는대", None, *NO),
    ("항공 단서", "걔 비행기 연착이래", None, *NO),
    ("항공 단서", "민수네 비행기 늦어졌대", None, *NO),
    ("항공 단서", "우리 비행기 지연됐대", "clue_only_unverified", "changed", "clue", "FLT-1", None),
    ("항공 단서", "6시 도착 비행기 지연됐대", "clue_only_unverified", "changed", "clue", "FLT-1", None),
    ("항공 단서", "지수 말로는 우리 비행기 지연이래", "clue_only_unverified", "changed", "clue", "FLT-1", None),
    ("항공 단서", "제주 가는 비행기 지연됐대", "clue_only_unverified", "changed", "clue", "FLT-1", None),
    # 새 눈 리뷰(Codex)에서 재현한 예문: 문장·부정·말한 사람을 메시지 전체가 아니라 문장 안에서 판단한다(#119)
    ("문장", "저녁 약속은 8시로 하자. 난 10시에 자러 갈게", "change_proposed", "changed", "proposed", "APT-1", "05-24 20:00"),
    ("문장", "저녁 약속은 8시로 하자. 내일은 비 온대", "change_proposed", "changed", "proposed", "APT-1", "05-24 20:00"),
    ("문장", "버스 20분 늦어. 저녁 약속 8시로 미루자", "change_proposed", "changed", "proposed", "APT-1", "05-24 20:00"),
    ("문장", "비행기 30분 연착이래. 저녁 약속 9시로 하자", "change_proposed", "changed", "proposed", "APT-1", "05-24 21:00"),
    ("문장", "택시가 10분 늦게 도착한대. 저녁 약속은 8시로 확정", "change_confirmed", "changed", "confirmed", "APT-1", "05-24 20:00"),
    ("부정", "저녁 약속 취소 안 했어", "clue_only_unverified", *NO),
    ("부정", "저녁 약속 취소할 생각 없어. 8시로 미루자", "change_proposed", "changed", "proposed", "APT-1", "05-24 20:00"),
    ("부정", "저녁 약속 30분 미루지 말고 9시로 하자", "change_proposed", "changed", "proposed", "APT-1", "05-24 21:00"),
    ("부정", "저녁 약속 8시로 확정 아님", "clue_only_unverified", "changed", "clue", "APT-1", "05-24 20:00"),
    ("부정", "저녁 약속 8시로 확정된 거 아니야", "clue_only_unverified", "changed", "clue", "APT-1", "05-24 20:00"),
    ("부정", "우리 비행기 결항 아니래", "clue_only_unverified", *NO),
    ("부정", "우리 비행기는 지연 없이 정상 출발한대", "clue_only_unverified", *NO),
    ("부정", "우리 비행기는 정상이야. 버스가 지연됐대", "clue_only_unverified", *NO),
    ("말한 사람", "나 오늘 저녁 8시에 친구 만나", "clue_only_unverified", "changed", "clue", "APT-1", "05-24 20:00"),
    ("말한 사람", "나 저녁 약속 취소했어. 이제 너희랑 놀 수 있어", "clue_only_unverified", "cancelled", "clue", "APT-1", None),
    ("말한 사람", "내가 타는 비행기 40분 지연됐대", "extract_fact", *NO),
    ("말한 사람", "민수는 비행기 연착이래", "clue_only_unverified", *NO),
    ("말한 사람", "지수 KE1234편 결항이래", "clue_only_unverified", *NO),  # 다른 편명
    ("읽을 수 없는 시각", "저녁 약속 8시 70분 전으로 하자", "clue_only_unverified", "changed", "clue", "APT-1", None),
    # 부정한 부분만 건너뛰고 뒤를 읽는다(#119): "-고"가 아니어도
    ("부정", "저녁 약속 안 미뤄도 돼 9시로 하자", "change_proposed", "changed", "proposed", "APT-1", "05-24 21:00"),
    ("부정", "저녁 약속 한 시간 안 미뤄도 돼 9시로 하자", "change_proposed", "changed", "proposed", "APT-1", "05-24 21:00"),
    ("부정", "저녁 약속 미루지 말자", "ignore_private", *NO),
    # 아직 못 정했다는 말
    ("미확정", "저녁 약속 9시로 확정은 아직이야", "clue_only_unverified", "changed", "clue", "APT-1", "05-24 21:00"),
    ("미확정", "저녁 약속 9시 확정 ㄴㄴ", "clue_only_unverified", "changed", "clue", "APT-1", "05-24 21:00"),
    ("미확정", "저녁 약속 9시로 할지 고민 중", "clue_only_unverified", "changed", "clue", "APT-1", "05-24 21:00"),
    # 안전장치: 우리 일정을 가리키는 말 + 시각인데 규칙이 못 읽으면 버리지 않고 단서(일정 그대로)
    ("미확정", "저녁 약속 9시 얘기는 나중에", "clue_only_unverified", "changed", "clue", "APT-1", "05-24 21:00"),
    ("사적", "저녁 8시에 혼자 일기 쓸 거야", "ignore_private", *NO),
    ("사적", "30분 일찍 자자", "ignore_private", *NO),
    # 날짜를 넘는 오전·오후, 새벽, 지난 시각
    ("시각", "저녁 약속 내일 8시로 옮기자", "change_proposed", "changed", "proposed", "APT-1", "05-25 20:00"),
    ("시각", "약속 밤 1시로 미루자", "change_proposed", "changed", "proposed", "APT-1", "05-25 01:00"),
    ("시각", "약속 새벽 1시로 미루자", "change_proposed", "changed", "proposed", "APT-1", "05-25 01:00"),
    ("단서", "약속 12시로 하자", "clue_only_unverified", "changed", "clue", "APT-1", "05-24 12:00"),  # 이미 지남
    ("단서", "약속 오전 9시로 하자", "clue_only_unverified", "changed", "clue", "APT-1", "05-24 09:00"),
    ("새 일정", "내일 저녁 약속 9시로 하자", "change_proposed", "new", "proposed", None, "05-25 21:00"),
    ("새 일정", "3일 뒤에 저녁 7시에 보자", "change_proposed", "new", "proposed", None, "05-27 19:00"),
    ("새 일정", "10일 뒤 저녁 8시에 보자", "change_proposed", "new", "proposed", None, "06-03 20:00"),
    ("새 일정", "내일 박물관 끝나고 4시에 보자", "change_proposed", "new", "proposed", None, "05-25 16:00"),
    ("새 일정", "어제 정한 대로 내일 저녁 8시에 보자", "change_proposed", "new", "proposed", None, "05-25 20:00"),
    ("새 일정", "지영이랑 카페에서 내일 오후 3시에 만나", "change_proposed", "new", "proposed", None, "05-25 15:00"),
    ("새 일정", "민수랑 스타벅스에서 내일 오후 3시에 보자", "change_proposed", "new", "proposed", None, "05-25 15:00"),
    ("새 일정", "점심 12시에 보자", "clue_only_unverified", "new", "clue", None, "05-24 12:00"),  # 저녁 약속 아님, 이미 지남
    # 고를 수 없는 시각, 여러 항목
    ("여러 시각", "약속 9시, 10시 중에 정하자", "clue_only_unverified", "changed", "clue", "APT-1", None),
    ("여러 시각", "약속 9시에서 10시 사이에 보자", "clue_only_unverified", "changed", "clue", "APT-1", None),
    ("단서", "저녁 약속은 8시로 하고 박물관 취소하자", "clue_only_unverified", "changed", "clue", None, None),
    # 추측·전한 말
    ("단서", "약속 9시로 해야 할 것 같아", "clue_only_unverified", "changed", "clue", "APT-1", "05-24 21:00"),
    ("단서", "약속 9시로 하면 좋겠다", "clue_only_unverified", "changed", "clue", "APT-1", "05-24 21:00"),
    ("제안", "약속 9시로 하재", "change_proposed", "changed", "proposed", "APT-1", "05-24 21:00"),
    ("제안", "약속 9시로 하자고 했어", "change_proposed", "changed", "proposed", "APT-1", "05-24 21:00"),
    ("제안", "철수가 9시에 보자고 하던데", "change_proposed", "changed", "proposed", "APT-1", "05-24 21:00"),
    # 지난 말을 기준으로 삼기·부정 뒤의 새 시각
    ("시각", "아까 말한 대로 저녁 8시로 하자", "change_proposed", "changed", "proposed", "APT-1", "05-24 20:00"),
    ("시각", "8시로 미루지 말고 9시로 하자", "change_proposed", "changed", "proposed", "APT-1", "05-24 21:00"),
    ("시각", "약속 취소하지 말고 9시로 하자", "change_proposed", "changed", "proposed", "APT-1", "05-24 21:00"),
    # 상대 시각
    ("상대 시각", "약속 30분 당기자", "change_proposed", "changed", "proposed", "APT-1", "05-24 18:30"),
    ("상대 시각", "약속 30분 늦추자", "change_proposed", "changed", "proposed", "APT-1", "05-24 19:30"),
    ("단서", "내일 약속 30분 늦게 보자", "clue_only_unverified", "changed", "clue", None, None),  # 약속은 오늘
    ("단서", "저녁 약속 999999999시간 미루자", "clue_only_unverified", "changed", "clue", "APT-1", None),
    ("변화 없음", "30분 일찍 출발하자", None, *NO),
    # 대상
    ("취소", "저녁 약속 취소하고 내일 10시에 보자", "change_proposed", "cancelled", "proposed", "APT-1", None),
    ("다른 예약", "비행기 취소됐어 저녁 약속 9시로 미루자", "change_confirmed", "changed", "confirmed", "APT-1", "05-24 21:00"),
    ("시각", "내일 박물관 저녁 6시로 옮기자", "change_proposed", "changed", "proposed", "TKT-1", "05-25 18:00"),
]


# ---- 다른 라이브러리 정답 예문에서 배운 표현 (방식만 참고, 코드는 가져오지 않음) ----
# ko-chrono(MIT, github.com/jwn7/ko-chrono) tests/change.test.ts: 회의·미팅 → 약속으로 바꿈
# korean-datetime(MIT, github.com/jjlee6496/korean-datetime) tests/data/temporal_gold.jsonl: '…에 보자'를 붙임
CASES += [
    ('ko-chrono', '약속 취소', 'change_proposed', 'cancelled', 'proposed', 'APT-1', None),
    ('ko-chrono', '약속 취소할게요', 'change_proposed', 'cancelled', 'proposed', 'APT-1', None),
    ('ko-chrono', '오늘 약속 캔슬', 'change_proposed', 'cancelled', 'proposed', 'APT-1', None),
    ('ko-chrono', '오늘 약속 없던 걸로 하자', 'change_proposed', 'cancelled', 'proposed', 'APT-1', None),
    ('ko-chrono', '7시에서 8시로 미루자', 'change_proposed', 'changed', 'proposed', 'APT-1', '05-24 20:00'),
    ('ko-chrono', '약속 내일로 미뤄줘', 'change_proposed', 'changed', 'proposed', 'APT-1', '05-25 19:00'),
    ('ko-chrono', '오늘 말고 내일 보자', 'change_proposed', 'changed', 'proposed', 'APT-1', '05-25 19:00'),
    ('ko-chrono', '7시 약속 8시로 변경', 'change_proposed', 'changed', 'proposed', 'APT-1', '05-24 20:00'),
    ('ko-chrono', '7시 말고 8시', 'change_proposed', 'changed', 'proposed', 'APT-1', '05-24 20:00'),
    ('ko-chrono', '약속 내일로 바꿔도 될까요', 'change_proposed', 'changed', 'proposed', 'APT-1', '05-25 19:00'),
    ('ko-chrono', '약속 7시 대신 8시', 'change_proposed', 'changed', 'proposed', 'APT-1', '05-24 20:00'),
    ('ko-chrono', '약속 하루 미루자', 'change_proposed', 'changed', 'proposed', 'APT-1', '05-25 19:00'),
    ('ko-chrono', '약속 이틀 미루자', 'change_proposed', 'changed', 'proposed', 'APT-1', '05-26 19:00'),
    ('ko-chrono', '30분 늦게 시작', 'change_proposed', 'changed', 'proposed', 'APT-1', '05-24 19:30'),
    ('ko-chrono', '한 시간 앞당기자', 'change_proposed', 'changed', 'proposed', 'APT-1', '05-24 18:00'),
    ('ko-chrono', '약속 일주일 연기', 'clue_only_unverified', 'changed', 'clue', 'APT-1', '05-31 19:00'),
    ('ko-chrono', '10분 일찍 시작하자', 'change_proposed', 'changed', 'proposed', 'APT-1', '05-24 18:50'),
    ('ko-chrono', '약속 한 시간 뒤로 미루자', 'change_proposed', 'changed', 'proposed', 'APT-1', '05-24 20:00'),
    ('ko-chrono', '약속 한 시간 앞으로 당기자', 'change_proposed', 'changed', 'proposed', 'APT-1', '05-24 18:00'),
    ('ko-chrono', '저녁 약속 1시간 미루자', 'change_proposed', 'changed', 'proposed', 'APT-1', '05-24 20:00'),
    ('ko-chrono', '약속 땡기자 6시로', 'change_proposed', 'changed', 'proposed', 'APT-1', '05-24 18:00'),
    ('ko-chrono', '약속 8시로 미뤄요', 'change_proposed', 'changed', 'proposed', 'APT-1', '05-24 20:00'),
    ('ko-chrono', '약속 8시로 옮길게요', 'change_proposed', 'changed', 'proposed', 'APT-1', '05-24 20:00'),
    ('ko-chrono 변화 없음', '7시에 보자', None, *NO),
    ('ko-chrono 변화 없음', '오늘 약속', None, *NO),
    ('ko-chrono 변화 없음', '취소선 긋기', None, *NO),
    ('ko-chrono 변화 없음', '미루지 말고 오늘 하자', None, *NO),
    ('ko-chrono 변화 없음', '예약 취소하지 마', None, *NO),
    ('ko-chrono 변화 없음', '내일 아침 일찍 출발하자', None, *NO),
    ('ko-chrono 변화 없음', '늦게 일어났어', None, *NO),
    ('ko-chrono 변화 없음', '자리 좀 옮기자', None, *NO),
    ('ko-chrono 변화 없음', '이 옷 바꿔 줘', None, *NO),
    ('ko-chrono 변화 없음', '프린터 설정 변경', None, *NO),
    ('ko-chrono 변화 없음', '숙제 미루는 버릇', None, *NO),
    ('ko-chrono 변화 없음', '강남역에서 만나자', None, *NO),
    ('ko-chrono 변화 없음', '오늘 약속 잘 끝났어', None, *NO),
    ('ko-chrono 변화 없음', '캔슬 안 해', None, *NO),
    ('ko-chrono 변화 없음', '취소된 약속 다시 잡자', None, *NO),
    ('ko-chrono 변화 없음', '예매 취소 수수료', None, *NO),
    ('ko-chrono 변화 없음', '5분 일찍 도착했어', None, *NO),
    ('ko-chrono 변화 없음', '하루 미루지 말자', None, *NO),
    ('ko-chrono 변화 없음', '10분 늦을 것 같아', None, *NO),
    ('korean-datetime', '다다음주 월요일 저녁 7시에 보자', 'change_proposed', 'new', 'proposed', None, '06-07 19:00'),
    ('korean-datetime', '차주 화요일 저녁 7시에 보자', 'change_proposed', 'new', 'proposed', None, '06-01 19:00'),
    ('korean-datetime', '오는 수요일 저녁 7시에 보자', 'change_proposed', 'new', 'proposed', None, '05-26 19:00'),
    ('korean-datetime', '이번 금요일 저녁 7시에 보자', 'change_proposed', 'new', 'proposed', None, '05-28 19:00'),
    ('korean-datetime', '다음 금요일 저녁 7시에 보자', 'change_proposed', 'new', 'proposed', None, '05-28 19:00'),
    ('korean-datetime', '담주 월욜 저녁 7시에 보자', 'change_proposed', 'new', 'proposed', None, '05-31 19:00'),
    ('korean-datetime', '이틀 후 저녁 7시에 보자', 'change_proposed', 'new', 'proposed', None, '05-26 19:00'),
    ('korean-datetime', '삼일 후 저녁 7시에 보자', 'change_proposed', 'new', 'proposed', None, '05-27 19:00'),
    ('korean-datetime', '일주일 뒤 저녁 7시에 보자', 'change_proposed', 'new', 'proposed', None, '05-31 19:00'),
    ('korean-datetime', '2주 후 저녁 7시에 보자', 'change_proposed', 'new', 'proposed', None, '06-07 19:00'),
    ('korean-datetime', '열흘 뒤 저녁 7시에 보자', 'change_proposed', 'new', 'proposed', None, '06-03 19:00'),
    ('korean-datetime', '글피 저녁 7시에 보자', 'change_proposed', 'new', 'proposed', None, '05-27 19:00'),
    ('korean-datetime', '내일 저녁 다섯시 십분 전에 보자', 'change_proposed', 'new', 'proposed', None, '05-25 16:50'),
    ('korean-datetime', '내일 저녁 7시 10분 전에 보자', 'change_proposed', 'new', 'proposed', None, '05-25 18:50'),
    ('korean-datetime', '내일 아침 여덟시 반에 보자', 'change_proposed', 'new', 'proposed', None, '05-25 08:30'),
    ('korean-datetime', '내일 밤 11시반에 보자', 'change_proposed', 'new', 'proposed', None, '05-25 23:30'),
    ('korean-datetime', '내일 오후3시30분에 보자', 'change_proposed', 'new', 'proposed', None, '05-25 15:30'),
    ('korean-datetime', '10월 5일(월) 오후 2시에 보자', 'change_proposed', 'new', 'proposed', None, '10-05 14:00'),
    ('korean-datetime', '약속 저녁 열시로 미루자', 'change_proposed', 'changed', 'proposed', 'APT-1', '05-24 22:00'),
    ('korean-datetime', '내일 3시부터 5시까지 보자', 'change_proposed', 'new', 'proposed', None, '05-25 15:00'),
    ('korean-datetime', '내일 19시 30분에 보자', 'change_proposed', 'new', 'proposed', None, '05-25 19:30'),
    ('korean-datetime', '약속 20시로 미루자', 'change_proposed', 'changed', 'proposed', 'APT-1', '05-24 20:00'),
    ('korean-datetime', '내일 저녁 7:30에 보자', 'change_proposed', 'new', 'proposed', None, '05-25 19:30'),
    ('korean-datetime', '약속 8:30으로 미루자', 'change_proposed', 'changed', 'proposed', 'APT-1', '05-24 20:30'),
    ('korean-datetime', '낼 저녁 7시에 보자', 'change_proposed', 'new', 'proposed', None, '05-25 19:00'),
    ('korean-datetime', '내일 저녁 일곱시 반에 보자', 'change_proposed', 'new', 'proposed', None, '05-25 19:30'),
    ('korean-datetime', '지난 금요일 저녁 7시에 봤잖아', None, *NO),
    ('korean-datetime', '저번주 금요일에 7시에 만났어', None, *NO),
]


# ---- 라이브러리가 정리한 표현 형식에서 빠졌던 것 (ko-chrono '읽을 수 있는 표현' 표, korean-datetime 정답셋 범주) ----
CASES += [
    ('정오 자정', '내일 정오에 보자', 'change_proposed', 'new', 'proposed', None, '05-25 12:00'),
    ('정오 자정', '약속 자정으로 미루자', 'change_proposed', 'changed', 'proposed', 'APT-1', '05-25 00:00'),
    ('hh:mm', '약속 20:30으로 미루자', 'change_proposed', 'changed', 'proposed', 'APT-1', '05-24 20:30'),
    ('hh:mm', '내일 18:00에 공항에서 보자', 'change_proposed', 'new', 'proposed', None, '05-25 18:00'),
    ('줄임말', '토욜 저녁 7시에 보자', 'change_proposed', 'new', 'proposed', None, '05-29 19:00'),
    ('줄임말', '낼 저녁 8시에 보자', 'change_proposed', 'new', 'proposed', None, '05-25 20:00'),
    ('줄임말', '낼모레 저녁 7시에 보자', 'change_proposed', 'new', 'proposed', None, '05-26 19:00'),
    ('요일', '다다음주 수요일 저녁 7시에 보자', 'change_proposed', 'new', 'proposed', None, '06-09 19:00'),
    ('요일', '오는 금요일 저녁 7시에 보자', 'change_proposed', 'new', 'proposed', None, '05-28 19:00'),
    ('요일', '이번 주 토요일 저녁 6시에 보자', 'change_proposed', 'new', 'proposed', None, '05-29 18:00'),
    ('N일 뒤', '보름 뒤 저녁 7시에 보자', 'change_proposed', 'new', 'proposed', None, '06-08 19:00'),
    ('날짜 형식', '6/3 저녁 7시에 보자', 'change_proposed', 'new', 'proposed', None, '06-03 19:00'),
    ('날짜 형식', '2027-06-03 19:00에 보자', 'change_proposed', 'new', 'proposed', None, '06-03 19:00'),
    ('날짜 형식', '6월 3일(목) 저녁 7시에 보자', 'change_proposed', 'new', 'proposed', None, '06-03 19:00'),
    ('날짜 형식', '6월 3일 목요일 저녁 7시에 보자', 'change_proposed', 'new', 'proposed', None, '06-03 19:00'),
    ('분 전', '약속 8시 15분 전으로 미루자', 'change_proposed', 'changed', 'proposed', 'APT-1', '05-24 19:45'),
    ('한글 숫자', '약속 아홉시 십오분으로 미루자', 'change_proposed', 'changed', 'proposed', 'APT-1', '05-24 21:15'),
    ('오전 오후 없음', '8시에 보자', 'change_proposed', 'changed', 'proposed', 'APT-1', '05-24 20:00'),  # 가리키는 말 없이 시각만 → 확정하지 않음
    ('오전 오후 없음', '내일 10시에 공항에서 보자', 'change_proposed', 'new', 'proposed', None, '05-25 10:00'),
    ('이동 날짜', '약속 하루 앞당기자', 'clue_only_unverified', 'changed', 'clue', 'APT-1', None),  # 약속이 오늘이라 어제로 감
    ('이동 날짜', '약속 사흘 미루자', 'clue_only_unverified', 'changed', 'clue', 'APT-1', '05-27 19:00'),
    ('이동 날짜', '약속 일주일 뒤로 미루자', 'clue_only_unverified', 'changed', 'clue', 'APT-1', '05-31 19:00'),
    ('이동 시간', '약속 한 시간 반 뒤로 미루자', 'change_proposed', 'changed', 'proposed', 'APT-1', '05-24 20:30'),
    ('변화 없음', '정오의 햇살 좋다', None, *NO),
]


# ---- 처음 보는 코드처럼 다시 본 리뷰에서 나온 예문: 틀린 항목·시각을 확정하던 말 (#119) ----
CASES += [
    ('부정', '저녁 8시로 하지 말자', None, *NO),
    ('부정', '저녁 8시로 하지 마', None, *NO),
    ('부정', '저녁 8시로 안 미뤄', None, *NO),
    ('부정', '약속 8시로 못 미뤄', None, *NO),
    ('제안 철회', '약속 8시로 미루자는 거 취소', 'clue_only_unverified', 'changed', 'clue', 'APT-1', None),
    ('제안 철회', '저녁 8시로 미루자고 한 거 취소', 'clue_only_unverified', 'changed', 'clue', 'APT-1', None),
    ('제안 철회', '약속 8시로 미루는 건 취소하자', 'clue_only_unverified', 'changed', 'clue', 'APT-1', None),
    ('기준점', '저녁 약속 끝나고 10시에 보자', 'change_proposed', 'new', 'proposed', None, '05-24 22:00'),
    ('기준점', '약속 끝나고 10시에 보자', 'change_proposed', 'new', 'proposed', None, '05-24 22:00'),
    ('기준점', '저녁 먹고 10시에 보자', 'change_proposed', 'new', 'proposed', None, '05-24 22:00'),
    ('기준점', '밥 먹고 9시에 보자', 'change_proposed', 'new', 'proposed', None, '05-24 21:00'),
    ('가리키는 말 없음', '4시에 보자', 'change_proposed', 'changed', 'proposed', 'APT-1', '05-24 16:00'),
    ('가리키는 말 없음', '오늘 4시에 보자', 'change_proposed', 'changed', 'proposed', 'APT-1', '05-24 16:00'),
    ('가리키는 말 없음', '공항에서 8시에 만나', 'change_proposed', 'changed', 'proposed', 'APT-1', '05-24 20:00'),
    ('장소로 말한 항목', '내일 오후 3시에 박물관 앞에서 보자', 'change_proposed', 'new', 'proposed', None, '05-25 15:00'),
    ('전한 말', '민수가 저녁 8시로 하자는데', 'change_proposed', 'changed', 'proposed', 'APT-1', '05-24 20:00'),
    ('전한 말', '민수가 8시로 하자네', 'change_proposed', 'changed', 'proposed', 'APT-1', '05-24 20:00'),
    ('전한 말', '민수가 8시로 하자더라', 'change_proposed', 'changed', 'proposed', 'APT-1', '05-24 20:00'),
    ('전한 말', '8시로 미루자는 건 별로', 'change_proposed', 'changed', 'proposed', 'APT-1', '05-24 20:00'),
    ('전한 말', '저녁 약속 9시로 미루자는 의견 있음', 'change_proposed', 'changed', 'proposed', 'APT-1', '05-24 21:00'),
    ('전한 말', '저녁 8시로 미루자고 해 볼게', 'change_proposed', 'changed', 'proposed', 'APT-1', '05-24 20:00'),
    ('전한 말', '저녁 약속 8시로 미루자고 말해줘', 'change_proposed', 'changed', 'proposed', 'APT-1', '05-24 20:00'),
    ('전한 말', '저녁 약속 8시로 미루자 하면 다들 싫어하겠지', 'change_proposed', 'changed', 'proposed', 'APT-1', '05-24 20:00'),
    ('조건·고르기', '저녁 약속 취소되면 9시에 보자', 'change_proposed', 'changed', 'proposed', 'APT-1', '05-24 21:00'),
    ('조건·고르기', '저녁 약속 취소 각', 'clue_only_unverified', *NO),
    ('조건·고르기', '저녁 8시로 미루자 vs 9시', 'clue_only_unverified', 'changed', 'clue', 'APT-1', None),
    ('조건·고르기', '8시 아님 9시 하자', 'clue_only_unverified', 'changed', 'clue', 'APT-1', None),
    ('조건·고르기', '저녁 8시로 하자 ㅋㅋ 농담', 'clue_only_unverified', 'changed', 'clue', 'APT-1', '05-24 20:00'),
    ('조건·고르기', '약속 내일로 미루자 ㅋㅋ 장난', 'clue_only_unverified', 'changed', 'clue', 'APT-1', '05-25 19:00'),
    ('말투', '저녁 8시 반에 봐', 'change_proposed', 'changed', 'proposed', 'APT-1', '05-24 20:30'),
    ('말투', '저녁 9시에 보는 걸로', 'change_proposed', 'changed', 'proposed', 'APT-1', '05-24 21:00'),
    ('말투', '저녁 8시로 미뤘어', 'change_confirmed', 'changed', 'confirmed', 'APT-1', '05-24 20:00'),
    ('말투', '약속 8시로 됐어', 'change_confirmed', 'changed', 'confirmed', 'APT-1', '05-24 20:00'),
    ('자정', '오늘 자정에 카페에서 보자', 'change_proposed', 'new', 'proposed', None, '05-25 00:00'),
    ('자정', '약속 오늘 자정으로 미루자', 'change_proposed', 'changed', 'proposed', 'APT-1', '05-25 00:00'),
    ('자정', '약속 오늘 밤에 12시로 미루자', 'change_proposed', 'changed', 'proposed', 'APT-1', '05-25 00:00'),
    ('자정', '내일 자정에 카페에서 보자', 'change_proposed', 'new', 'proposed', None, '05-26 00:00'),
    ('A에서 B로', '약속 오후 8시에서 오후 9시로 미루자', 'change_proposed', 'changed', 'proposed', 'APT-1', '05-24 21:00'),
    ('A에서 B로', '약속 오후 7시 반에서 오후 8시로 미루자', 'change_proposed', 'changed', 'proposed', 'APT-1', '05-24 20:00'),
    ('범위 날짜', '6월 1일 오후 3시부터 5시까지 카페에서 보자', 'change_proposed', 'new', 'proposed', None, '06-01 15:00'),
    ('범위 날짜', '다음주 수요일 오후 3시부터 5시까지 카페에서 보자', 'change_proposed', 'new', 'proposed', None, '06-02 15:00'),
    ('같은 요일', '월요일 저녁 약속 8시로 미루자', 'change_proposed', 'changed', 'proposed', 'APT-1', '05-24 20:00'),
    ('같은 요일', '월요일 저녁 7시 약속 취소하자', 'change_proposed', 'cancelled', 'proposed', 'APT-1', None),
    ('애매한 날짜', '약속 이번 주말 저녁 8시로 미루자', 'clue_only_unverified', 'changed', 'clue', 'APT-1', '05-29 20:00'),
    ('없는 날짜', '약속 6월 31일 8시로 미루자', 'clue_only_unverified', 'changed', 'clue', 'APT-1', '05-24 20:00'),
    ('없는 날짜', '약속 2월 30일 8시로 미루자', 'clue_only_unverified', 'changed', 'clue', 'APT-1', '05-24 20:00'),
    ('0시', '저녁 약속 0시로 하자', 'change_proposed', 'changed', 'proposed', 'APT-1', '05-25 00:00'),
    ('숫자 앞 숫자', '약속 111시로 미루자', 'clue_only_unverified', 'changed', 'clue', 'APT-1', None),
    ('숫자 앞 숫자', '약속 2008시로 미루자', 'clue_only_unverified', 'changed', 'clue', 'APT-1', None),
    ('먼 날짜', '약속 99주 뒤 8시로 미루자', 'clue_only_unverified', 'changed', 'clue', 'APT-1', '05-24 20:00'),
    # 다른 예약이 섞여 감지는 못 하지만, 저녁 약속 시간 이야기는 안전장치가 단서로 남긴다(일정 그대로)
    ('한 메시지 두 항목', '저녁 약속 9시로 하고 렌터카 반납 8시로 미루자', 'clue_only_unverified', 'changed', 'clue', None, None),
    # 민감 정보가 섞여도 일정 변화는 잡는다(인용에 민감한 말이 없다)
    ("사정", "약속 응급실가서 9시로 미루자", "change_proposed", "changed", "proposed", "APT-1", "05-24 21:00"),
    ("사정", "약속 열나서 취소하자", "change_proposed", "cancelled", "proposed", "APT-1", None),
    ("사정", "약속 소개팅땜 9시로 미뤄", "change_proposed", "changed", "proposed", "APT-1", "05-24 21:00"),
    ('민감 정보', '저녁 약속 8시로 미루자 엔빵 2만', "change_proposed", "changed", "proposed", "APT-1", "05-24 20:00"),
    ('민감 정보', '저녁 약속 8시로 미루자 역삼동 123-45 앞', "change_proposed", "changed", "proposed", "APT-1", "05-24 20:00"),
    ('민감 정보', '저녁 약속 8시로 미루자 영일공 일이삼사 오육칠팔', "change_proposed", "changed", "proposed", "APT-1", "05-24 20:00"),
    ('민감 정보', '저녁 약속 8시로 미루자 010 12 34 56 78', "change_proposed", "changed", "proposed", "APT-1", "05-24 20:00"),
    ("사정", "저녁 약속 8시로 미루자 남자 친구도 와", "change_proposed", "changed", "proposed", "APT-1", "05-24 20:00"),
    ("사정", "저녁 약속 감기라 취소", "change_proposed", "cancelled", "proposed", "APT-1", None),
]

# 같은 뜻의 변형을 만들 때 쓰는 앞뒤 말(뜻이 바뀌지 않아야 함)
HARMLESS_PREFIX = ["", "아 ", "음 ", "그럼 ", "야 "]
HARMLESS_SUFFIX = ["", "!", "~", " ㅋㅋ", " ㅎㅎ", ".", "!!"]
