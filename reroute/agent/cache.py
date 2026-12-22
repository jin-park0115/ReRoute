"""LLM 응답 기록·재생 (#11).

replay/live: 실제 모델을 부르고 응답을 runs/cache/에 기록만 한다(입력 해시 → 응답). 기록을 읽지 않으므로
    llm_calls·평가 호출 수는 실제 요청 수다(#267: 예전엔 캐시 적중이 조용히 응답돼 실측에 섞였다).
cached: 기록된 응답만 재생한다. 기록이 없으면 유료 호출로 넘어가지 않고 에러를 낸다.
입력 해시에는 프롬프트 전체와 모델·파라미터(llm_string)가 들어가므로,
입력·상태·모델·프롬프트 중 하나라도 바뀌면 기록이 없는 것으로 나온다.
"""

import hashlib
import json
import os
import re
import shutil
from pathlib import Path

from dotenv import dotenv_values
from langchain_core.caches import BaseCache
from langchain_core.load import dumpd, load
from langchain_core.messages import AIMessage, AIMessageChunk
from langchain_core.outputs import ChatGeneration, ChatGenerationChunk, Generation

from reroute.tools.loader import load_all_scenarios

CACHE_DIR = Path("runs/cache")
_ROOT = Path(__file__).resolve().parents[2]
# 저장소에 넣는 검토한 예제 응답. 새 클론(키 없음)에서 runs/cache가 없을 때 cached 모드가 읽는다
SHIPPED_DIR = _ROOT / "sample-data" / "cache"
# 기록 파일은 공유될 수 있으니 응답 형식 클래스만 복원 허용
_ALLOWED = [Generation, ChatGeneration, ChatGenerationChunk, AIMessage, AIMessageChunk]


def _normalize(prompt: str) -> str:
    """메시지의 역할·내용·도구 호출만 남긴다.

    응답 ID·호출 ID·토큰 수·시각 같은 부가 정보는 실행마다 다르거나 복원 때 달라져서
    그대로 해시하면 같은 대화인데도 기록을 못 찾는다.
    """
    try:
        messages = json.loads(prompt)
    except ValueError:
        return prompt
    out = []
    for m in messages:
        kw = m.get("kwargs", {})
        content = kw.get("content")
        if isinstance(content, list):
            content = [b.get("text") for b in content if isinstance(b, dict) and b.get("text")]
        calls = [(c.get("name"), c.get("args")) for c in kw.get("tool_calls") or []]
        out.append([m.get("id", [None])[-1], content, kw.get("name"), calls])
    return json.dumps(out, ensure_ascii=False, sort_keys=True)


# 실제 응답 출처(#268): 기록에서 꺼낸 응답 수. 모델 호출 수에서 이것을 뺀 나머지가 실제로 모델을 부른 응답이다
# (캐시 없는 로컬 모델 포함). 모드 이름(replay)만으로는 캐시를 채운 뒤 다시 돌린 실행을 실측과 구분할 수 없다
ORIGIN = {"cache": 0}


class CacheMiss(LookupError):
    """cached 모드에서 같은 입력의 기록이 없을 때."""


class FileLLMCache(BaseCache):
    def __init__(self, cache_dir: Path = CACHE_DIR, read_only: bool = False, shipped_dir: Path = SHIPPED_DIR):
        self.dir = Path(cache_dir)
        self.read_only = read_only
        self.shipped_dir = Path(shipped_dir)

    def _path(self, prompt: str, llm_string: str) -> Path:
        key = hashlib.sha256(f"{llm_string}\n{_normalize(prompt)}".encode()).hexdigest()
        return self.dir / f"{key}.json"

    def lookup(self, prompt: str, llm_string: str):
        if not self.read_only:  # 녹화(replay/live)는 쓰기 전용: 같은 입력이 있어도 실제 모델을 부른다
            return None
        path = self._path(prompt, llm_string)
        if not path.exists():
            # 재생은 로컬 녹화 → 저장소 예제 순서
            path = self.shipped_dir / path.name
            if not path.exists():
                raise CacheMiss(f"기록된 응답 없음: {path.name} (입력·모델·프롬프트가 기록 때와 다름)")
        ORIGIN["cache"] += 1
        return [load(g, allowed_objects=_ALLOWED) for g in json.loads(path.read_text(encoding="utf-8"))]

    def update(self, prompt: str, llm_string: str, return_val) -> None:
        if self.read_only:
            return
        path = self._path(prompt, llm_string)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps([dumpd(g) for g in return_val], ensure_ascii=False), encoding="utf-8")

    def clear(self, **kwargs) -> None:
        for p in self.dir.glob("*.json"):
            p.unlink()


# 공유 자료에 섞이면 안 되는 키 모양(OpenAI·LangSmith·슬랙·구글)
_KEY_PATTERNS = re.compile(r"sk-[A-Za-z0-9_-]{16,}|lsv2_[A-Za-z0-9_]{16,}|xox[abprs]-[A-Za-z0-9-]{10,}|AIza[0-9A-Za-z_-]{30,}")


def _secrets() -> list[str]:
    """.env와 환경변수 중 키·토큰 이름의 값. 모델 이름은 응답 메타데이터에 정상으로 들어가므로 뺀다."""
    pairs = list(dotenv_values(_ROOT / ".env").items()) + list(os.environ.items())
    return [v for k, v in pairs if v and len(v) >= 12 and re.search(r"KEY|TOKEN|SECRET|CREDENTIAL", k)]


def _answer_strings(scenarios: list[dict]) -> list[str]:
    """평가 정답(expected)의 문장들 중 입력(사건·상태)에 없는 것.

    shortcut: 띄어쓰기가 있는 15자 이상 문장만 본다. 결정값·ID·시각처럼 짧은 값은 모델이 정상적으로
    답하는 말이라 막으면 녹화 자체가 안 된다. 짧은 정답 유출이 문제 되면 시나리오별로 따로 검사한다.
    """
    out = []
    for sc in scenarios:
        inputs = json.dumps({k: v for k, v in sc.items() if k != "expected"}, ensure_ascii=False)
        out += [s for s in _strings(sc.get("expected")) if " " in s and len(s) >= 15 and s not in inputs]
    return out


def _strings(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for v in value.values():
            yield from _strings(v)
    elif isinstance(value, list):
        for v in value:
            yield from _strings(v)


def export_cache(src: Path = CACHE_DIR, dest: Path = SHIPPED_DIR, events_path: Path | None = None) -> list[Path]:
    """로컬 녹화를 저장소 예제 폴더로 옮긴다. 키·.env 값·평가 정답이 하나라도 있으면 아무것도 옮기지 않는다.

    src 폴더 전체를 옮기므로 최종 녹화 전에 runs/cache를 비우고 S1~S5만 돌린다.
    """
    files = sorted(Path(src).glob("*.json"))
    if not files:
        raise FileNotFoundError(f"옮길 기록이 없음: {src}")
    # 기본: 개발·평가 시나리오 전부의 정답(트랙 파일 포함). 녹화 재생은 E 시나리오(E14·E15 등)도 쓴다
    rows = (json.loads(events_path.read_text(encoding="utf-8"))["scenarios"] if events_path
            else [*load_all_scenarios("dev"), *load_all_scenarios("eval")])
    secrets, answers = _secrets(), _answer_strings(rows)
    problems = []
    for f in files:
        text = f.read_text(encoding="utf-8")
        decoded = json.dumps(json.loads(text), ensure_ascii=False)  # \uXXXX로 저장된 한글도 비교되게
        if _KEY_PATTERNS.search(re.sub(r'"encrypted_content": "[^"]*"', "", decoded)):  # 암호화된 추론 덩어리는 우연히 sk-가 섞인다
            problems.append(f"{f.name}: API 키 모양")
        if any(s in decoded for s in secrets):
            problems.append(f"{f.name}: .env·환경변수 값")
        if any(a in decoded for a in answers):
            problems.append(f"{f.name}: 평가 정답 문장")
    if problems:
        raise ValueError("공유 금지 내용이 있어 옮기지 않음: " + "; ".join(problems))
    Path(dest).mkdir(parents=True, exist_ok=True)
    return [Path(shutil.copy2(f, Path(dest) / f.name)) for f in files]
