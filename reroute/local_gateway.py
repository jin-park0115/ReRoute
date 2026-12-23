"""내 컴퓨터의 Gemma(Ollama)를 우리 서버에만 빌려주는 문지기(#165). Ollama에는 인증이 없어 인터넷에 바로 열 수 없다.

켜기:  python -m reroute.local_gateway              → http://127.0.0.1:8790 (이 컴퓨터 안에서만 열린다)
점검:  python -m reroute.local_gateway --check https://…  → 밖에서 보이는 주소로 Gemma까지 닿는지 본다
밖으로 여는 일은 터널(cloudflared·Tailscale Funnel)이 한다. 순서는 docs/manual/local-model.md '실제 서버에서 쓰기'.

- REROUTE_LOCAL_SLACK_KEY(32자 이상)가 맞는 요청만 받는다. 암호가 없거나 짧으면 켜지지 않는다.
- 정해 둔 모델의 답하기(chat)와 모델 올리기(generate)만 넘긴다. 모델 받기·지우기 같은 다른 기능은 열지 않는다.
- 대화 원문과 암호는 기록하지 않는다.
"""

import argparse
import hmac
import json
import os
import time

import httpx
import uvicorn
from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse

from reroute.gates import local_slack

PORT = 8790
MAX_BODY = 256 * 1024  # 판정 설명과 앞 대화 몇 줄이면 충분하다
MAX_TOKENS = 400
CHAT_KEYS = ("think", "format", "keep_alive", "messages")
app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)


def _client() -> httpx.AsyncClient:
    return httpx.AsyncClient(base_url=local_slack.DEFAULT_URL, trust_env=False)


def _check_key(request: Request) -> None:
    want = local_slack.key()
    given = request.headers.get("authorization", "")
    if want is None or not hmac.compare_digest(given.encode(), f"Bearer {want}".encode()):
        raise HTTPException(401, "암호가 맞지 않아요.")


async def _read(request: Request) -> dict:
    body = b""
    async for chunk in request.stream():
        body += chunk
        if len(body) > MAX_BODY:
            raise HTTPException(413, "요청이 너무 커요.")
    try:
        data = json.loads(body)
    except ValueError:
        raise HTTPException(400, "JSON이 아니에요.") from None
    if not isinstance(data, dict) or data.get("model") != local_slack.model():
        raise HTTPException(403, "정해 둔 모델만 쓸 수 있어요.")
    return data


async def _forward(path: str, payload: dict, timeout: float) -> JSONResponse:
    try:
        async with _client() as client:
            response = await client.post(path, json=payload, timeout=timeout)
            return JSONResponse(response.json(), response.status_code)
    except (httpx.HTTPError, ValueError):
        raise HTTPException(503, "Gemma가 답하지 않아요.") from None


@app.post("/api/chat")
async def chat(request: Request):
    _check_key(request)
    data = await _read(request)
    options = data.get("options") if isinstance(data.get("options"), dict) else {}
    asked = options.get("num_predict")
    limit = min(asked, MAX_TOKENS) if type(asked) is int and asked > 0 else MAX_TOKENS
    payload = {"model": local_slack.model(), "stream": False,
               "options": {k: options[k] for k in ("temperature", "seed") if k in options} | {"num_predict": limit}}
    # 부르는 쪽이 포기한 답을 계속 만들지 않게 같은 시간 제한을 쓴다
    return await _forward("/api/chat", payload | {k: data[k] for k in CHAT_KEYS if k in data}, local_slack.TIMEOUT)


@app.post("/api/generate")
async def load(request: Request):
    """모델 올리기만(local_slack.warm). 글은 만들지 않는다."""
    _check_key(request)
    await _read(request)
    return await _forward("/api/generate", {"model": local_slack.model(), "keep_alive": -1}, local_slack.WARM_TIMEOUT)


def _ready() -> bool:
    """Ollama가 켜져 있고 모델이 있는지 보고, 메모리에 미리 올린다."""
    try:
        response = httpx.post(f"{local_slack.DEFAULT_URL}/api/generate", json={"model": local_slack.model(), "keep_alive": -1},
                              timeout=local_slack.WARM_TIMEOUT, trust_env=False)
    except httpx.HTTPError:
        print("Ollama가 켜져 있지 않아요. Ollama를 켠 뒤 다시 실행해 주세요.")
        return False
    if response.status_code != 200:
        print(f"모델을 열지 못했어요. 먼저 받아 주세요: ollama pull {local_slack.model()}")
        return False
    return True


def _check(url: str) -> bool:
    """실제 서버와 같은 길(local_slack)로 한 번 물어본다."""
    os.environ["REROUTE_LOCAL_SLACK_URL"] = url
    where = local_slack.server()
    if where is None or not where[0]:
        print("https 주소를 넣어 주세요.")
        return False
    started = time.monotonic()
    answer = local_slack._chat(json.dumps({
        "model": local_slack.model(), "stream": False, "think": False, "keep_alive": -1,
        "options": {"temperature": 0, "num_predict": 20}, "messages": [{"role": "user", "content": "한 낱말로 답해: 안녕"}]}))
    if answer is None:
        print("Gemma까지 닿지 못했어요. 이 창의 안내, 터널 주소, 양쪽 암호가 같은지 확인해 주세요.")
        return False
    print(f"연결됐어요. {time.monotonic() - started:.1f}초 걸렸어요.")
    return True


def main() -> int:
    parser = argparse.ArgumentParser(description="내 컴퓨터의 Gemma를 암호로 지켜 우리 서버에 빌려준다")
    parser.add_argument("--check", metavar="주소", help="밖에서 보이는 https 주소가 Gemma까지 닿는지 확인")
    args = parser.parse_args()
    load_dotenv()
    if local_slack.key() is None:
        print("REROUTE_LOCAL_SLACK_KEY가 없거나 짧아요. 영문·숫자·-·_ 32자 이상으로 .env에 넣어 주세요.\n"
              '만들기: python -c "import secrets; print(secrets.token_urlsafe(32))"')
        return 1
    if args.check:
        return 0 if _check(args.check) else 1
    if not _ready():
        return 1
    print(f"Gemma 준비 완료. http://127.0.0.1:{PORT} 에서 암호가 맞는 요청만 받아요. 끄려면 Ctrl+C.")
    uvicorn.run(app, host="127.0.0.1", port=PORT, access_log=False, log_level="warning")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
