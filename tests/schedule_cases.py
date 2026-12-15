"""#119 일정 변화 감지 예문 표: 범주별 기대 결과. test_schedule_table.py와 make_main_snapshot.py가 같이 쓴다.

규칙을 고치기 전에 여기 예문부터 늘린다. 기준 상태: trip_state.json에서 저녁 약속(APT-1)만 오늘(5/24 월) 19:00,
박물관 입장(TKT-1)은 내일 14:00. 메시지는 5/24 14:00에 보낸 것.

한 줄: (범주, 메시지, 결정, 변화 종류, 확실성, 항목 ID, 바뀐 시각 "MM-DD HH:MM")
감지가 없으면 뒤 네 칸은 None. 결정이 None이면 '일정 변화 결정(change_*)이 아니기만 하면 됨'(#28 규칙에 맡김).
"""

NO = (None, None, None, None)
CASES = [
    # 시각을 바꾸는 말
    ("시각", "저녁 8시로 미루자", "change_confirmed", "changed", "confirmed", "APT-1", "05-24 20:00"),
    ("시각", "약속 7시 반으로 미루자", "change_confirmed", "changed", "confirmed", "APT-1", "05-24 19:30"),
    ("시각", "저녁 6시 반으로 당기자", "change_confirmed", "changed", "confirmed", "APT-1", "05-24 18:30"),
    ("시각", "저녁 8시로 바꾸자", "change_confirmed", "changed", "confirmed", "APT-1", "05-24 20:00"),
    ("시각", "저녁 8시로 바꿨어", "change_confirmed", "changed", "confirmed", "APT-1", "05-24 20:00"),
    ("시각", "여덟 시로 미루자", "change_confirmed", "changed", "confirmed", "APT-1", "05-24 20:00"),
    ("시각", "저녁 8시 30분으로 하자", "change_confirmed", "changed", "confirmed", "APT-1", "05-24 20:30"),
    ("시각", "늦으니까 저녁 9시로 하자", "change_confirmed", "changed", "confirmed", "APT-1", "05-24 21:00"),
    ("시각", "괜찮아 8시로 하자", "change_confirmed", "changed", "confirmed", "APT-1", "05-24 20:00"),
    ("시각", "저녁 24시로 미루자", "change_confirmed", "changed", "confirmed", "APT-1", "05-25 00:00"),
    ("시각", "밤 12시에 보자", "change_confirmed", "changed", "confirmed", "APT-1", "05-25 00:00"),
    # 제안
    ("제안", "8시 어때?", "change_proposed", "changed", "proposed", "APT-1", "05-24 20:00"),
    ("제안", "8시로 미룰까", "change_proposed", "changed", "proposed", "APT-1", "05-24 20:00"),
    ("제안", "8시로 미룰지 생각해 보자", "change_proposed", "changed", "proposed", "APT-1", "05-24 20:00"),
    ("제안", "20분 일찍 볼까?", "change_proposed", "changed", "proposed", "APT-1", "05-24 18:40"),
    # 시각이 여러 개
    ("여러 시각", "저녁 약속 8시에서 9시로 미루자", "change_confirmed", "changed", "confirmed", "APT-1", "05-24 21:00"),
    ("여러 시각", "8시 말고 9시로 하자", "change_confirmed", "changed", "confirmed", "APT-1", "05-24 21:00"),
    ("여러 시각", "저녁 8시에 보자 아니 9시에 보자", "change_confirmed", "changed", "confirmed", "APT-1", "05-24 21:00"),
    ("여러 시각", "8시나 9시에 보자", "clue_only_unverified", "changed", "clue", "APT-1", None),
    ("여러 시각", "7~8시에 보자", "clue_only_unverified", "changed", "clue", "APT-1", None),
    # 상대 시각
    ("상대 시각", "30분 늦게 보자", "change_confirmed", "changed", "confirmed", "APT-1", "05-24 19:30"),
    ("상대 시각", "한 시간 늦게 보자", "change_confirmed", "changed", "confirmed", "APT-1", "05-24 20:00"),
    ("상대 시각", "1시간 반 늦게 보자", "change_confirmed", "changed", "confirmed", "APT-1", "05-24 20:30"),
    ("상대 시각", "약속 1시간 30분 늦게 보자", "change_confirmed", "changed", "confirmed", "APT-1", "05-24 20:30"),
    ("상대 시각", "삼십 분 일찍 보자", "change_confirmed", "changed", "confirmed", "APT-1", "05-24 18:30"),
    # 말과 방향이 반대·애매 → 단서
    ("단서", "저녁 6시로 미루자", "clue_only_unverified", "changed", "clue", "APT-1", "05-24 18:00"),
    ("단서", "저녁 약속 9시 미확정", "clue_only_unverified", "changed", "clue", "APT-1", "05-24 21:00"),
    ("단서", "저녁 약속 좀 미뤄야 할 듯", "clue_only_unverified", "changed", "clue", "APT-1", None),
    # 새 일정과 날짜
    ("새 일정", "내일 10시에 공항 카페에서 보자", "change_confirmed", "new", "confirmed", None, "05-25 10:00"),
    ("새 일정", "내일모레 저녁 8시에 보자", "change_confirmed", "new", "confirmed", None, "05-26 20:00"),
    ("새 일정", "금요일 저녁 7시에 보자", "change_confirmed", "new", "confirmed", None, "05-28 19:00"),
    ("새 일정", "다음 주 금요일 저녁 8시에 보자", "change_confirmed", "new", "confirmed", None, "06-04 20:00"),
    ("새 일정", "6월 30일 오후 2시에 만나자", "change_confirmed", "new", "confirmed", None, "06-30 14:00"),
    ("새 일정", "오늘 말고 내일 저녁 8시에 보자", "change_confirmed", "new", "confirmed", None, "05-25 20:00"),
    ("새 일정", "내일 점심 1시에 볼까?", "change_proposed", "new", "proposed", None, "05-25 13:00"),
    # 취소
    ("취소", "저녁 약속 취소하자", "change_confirmed", "cancelled", "confirmed", "APT-1", None),
    ("취소", "저녁 약속 취소할까?", "change_proposed", "cancelled", "proposed", "APT-1", None),
    ("취소", "비 오니까 저녁 약속 취소하자", "change_confirmed", "cancelled", "confirmed", "APT-1", None),
    ("취소", "내일 박물관 취소됐어", "change_confirmed", "cancelled", "confirmed", "TKT-1", None),
    ("취소", "저녁 약속 없던 일로 하자", "change_confirmed", "cancelled", "confirmed", "APT-1", None),
    ("취소", "내일 저녁 약속 취소하자", "clue_only_unverified", "cancelled", "clue", None, None),  # 약속은 오늘
    ("취소", "약속 취소 아냐 9시로 하자", "change_confirmed", "changed", "confirmed", "APT-1", "05-24 21:00"),
    # 변화 없음(부정·그대로·지난 일)
    ("변화 없음", "저녁 약속 취소 안 해도 돼", None, *NO),
    ("변화 없음", "약속 취소는 하지 말자", None, *NO),
    ("변화 없음", "8시로 미루지 말자", None, *NO),
    ("변화 없음", "저녁 7시 그대로야", None, *NO),
    ("변화 없음", "저녁 7시로 하자", None, *NO),  # 이미 7시
    ("변화 없음", "어제 8시에 본 식당 좋더라", None, *NO),
    ("변화 없음", "2시간 뒤에 보자", None, *NO),
    # 다른 예약 이야기(약속 변경 아님)
    ("다른 예약", "비행기 9시로 바꿨대", None, *NO),
    ("다른 예약", "렌터카 픽업 8시로 하자", None, *NO),
    ("다른 예약", "숙소 체크인 10시로 하자", None, *NO),
    ("다른 예약", "기차 9시로 바꿨어", None, *NO),
    ("다른 예약", "택시 9시로 부르자", None, *NO),
    ("다른 예약", "공연 8시로 미뤄졌대", None, *NO),
    ("다른 예약", "카페 마감 10시로 바꿨대", None, *NO),
    ("다른 예약", "비행기 9시로 바꿨대, 저녁 약속은 그대로", None, *NO),
    ("다른 예약", "저녁 먹고 숙소 체크인 10시로 바꾸자", None, *NO),
    ("다른 예약", "렌터카 8시로 바꿔줘", "not_followed", *NO),
    ("다른 예약", "비행기 늦어서 저녁 약속 9시로 미루자", "change_confirmed", "changed", "confirmed", "APT-1", "05-24 21:00"),
    # 지연 알림은 #28 지연 계산이 맡는다
    ("지연", "버스 40분 늦어 애월 그 식당에서 보자", None, *NO),
    ("지연", "40분 늦겠어 애월 그 식당에서 보자", None, *NO),
    ("지연", "비행기 30분 연착이래", None, *NO),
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
    # 민감 정보(원문을 남기지 않음)
    ("민감", "내 번호 010-1234-5678로 연락해 저녁 8시에 보자", "ignore_sensitive", *NO),
    ("민감", "내 번호 010 1234 5678 저녁 9시로 하자", "ignore_sensitive", *NO),
    ("민감", "계좌 110-123-456789로 보내줘", "ignore_sensitive", *NO),
    ("민감", "내일 10시에 서울 강남구 테헤란로 123 김철수네 집에서 보자", "ignore_sensitive", *NO),
    ("민감", "병원 갔다 와서 저녁 8시에 보자", "ignore_sensitive", *NO),
    ("민감", "숙소비 5만원 보내줘", "ignore_sensitive", *NO),
]

# 같은 뜻의 변형을 만들 때 쓰는 앞뒤 말(뜻이 바뀌지 않아야 함)
HARMLESS_PREFIX = ["", "아 ", "음 ", "그럼 ", "야 "]
HARMLESS_SUFFIX = ["", "!", "~", " ㅋㅋ", " ㅎㅎ", ".", "!!"]
