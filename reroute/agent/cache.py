"""LLM 응답 기록·재생 (#11).

replay/live: 실제 모델을 부르고 응답을 runs/cache/에 기록한다(입력 해시 → 응답).
cached: 기록된 응답만 재생한다. 기록이 없으면 유료 호출로 넘어가지 않고 에러를 낸다.
입력 해시에는 프롬프트 전체와 모델·파라미터(llm_string)가 들어가므로,
입력·상태·모델·프롬프트 중 하나라도 바뀌면 기록이 없는 것으로 나온다.
"""

import hashlib
import json
from pathlib import Path

from langchain_core.caches import BaseCache
from langchain_core.load import dumpd, load
from langchain_core.messages import AIMessage, AIMessageChunk
from langchain_core.outputs import ChatGeneration, ChatGenerationChunk, Generation

CACHE_DIR = Path("runs/cache")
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


class CacheMiss(LookupError):
    """cached 모드에서 같은 입력의 기록이 없을 때."""


class FileLLMCache(BaseCache):
    def __init__(self, cache_dir: Path = CACHE_DIR, read_only: bool = False):
        self.dir = Path(cache_dir)
        self.read_only = read_only

    def _path(self, prompt: str, llm_string: str) -> Path:
        key = hashlib.sha256(f"{llm_string}\n{_normalize(prompt)}".encode()).hexdigest()
        return self.dir / f"{key}.json"

    def lookup(self, prompt: str, llm_string: str):
        path = self._path(prompt, llm_string)
        if not path.exists():
            if self.read_only:
                raise CacheMiss(f"기록된 응답 없음: {path.name} (입력·모델·프롬프트가 기록 때와 다름)")
            return None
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
