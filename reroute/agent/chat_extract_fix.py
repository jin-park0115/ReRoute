"""사용자가 직접 말한 지각 시간과 위탁 수하물 여부를 읽는다."""

import re

_HOURS = {"한": 1, "두": 2, "세": 3, "네": 4}


def delay_minutes(text: str) -> int | None:
    """시간과 분을 합산한다. 기간을 말하지 않으면 다시 묻는다."""
    hours = re.search(r"(\d+|한|두|세|네)\s*시간", text)
    minutes = re.search(r"(\d+)\s*분", text)
    total = int(minutes[1]) if minutes else 0
    if hours:
        number = hours[1]
        total += 60 * (int(number) if number.isdigit() else _HOURS[number])
    if re.search(r"반\s*시간|시간\s*반", text):
        total += 30
    return total or None


def checked_bag(text: str) -> bool | None:
    """위탁 여부가 명시된 답변만 처리하고 규정·소요 시간 질문은 건너뛴다."""
    t = re.sub(r"\s+", "", text).rstrip(".!~")
    if re.search(r"[?？]|얼마|몇분|걸려|걸리|나요$|까요$|해도|하면|있으면|없으면", t):
        return None
    bag = r"(?:수하물|짐|캐리어)"
    if re.search(bag + r"[을를은는]?(?:위탁안해|안부쳐|안맡겨|위탁하지않|부치지않)", t):
        return False
    if re.search(bag + r"[을를은는]?(?:부칠거|맡길거|위탁할거)(?:가|는|은)?(?:아니|아닙)", t):
        return False
    if re.search(bag + r"[을를은는]?(?:(?:부칠거|맡길거|위탁할거)(?:예요|에요|야|다)?|부쳐요|위탁해요)$", t):
        return True
    if match := re.search(r"(?:수하물|짐)[은는이가]?(?:하나|한개|두개|\d+개)?(있|없)(?:어|어요|습니다|다|음)?$", t):
        return match[1] == "있"
    return None
