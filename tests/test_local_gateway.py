"""내 컴퓨터의 Gemma를 실제 서버에 빌려주는 길(#165): 공개 서버 스위치, 암호, 꺼졌을 때 쉬기, 문지기."""

import json

import httpx
import pytest
from fastapi.testclient import TestClient
from test_local_slack import NOW, _answer, _ollama, _state

from reroute import local_gateway
from reroute.gates import local_slack

KEY = "test-key-" + "a" * 32
TEXT = "저녁 약속 8시로 미루자"


@pytest.fixture(autouse=True)
def clean(monkeypatch):
    for name in ("CI", "REROUTE_PUBLIC", "RENDER_EXTERNAL_URL", "RENDER", "REROUTE_LOCAL_SLACK_MODEL", "REROUTE_LOCAL_SLACK_URL"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("REROUTE_LOCAL_SLACK_KEY", KEY)
    monkeypatch.setattr(local_slack, "_rest_until", 0.0)


@pytest.mark.parametrize("public", ["REROUTE_PUBLIC", "RENDER_EXTERNAL_URL", "RENDER"])
def test_public_server_needs_switch_https_and_key(monkeypatch, public):
    monkeypatch.setenv(public, {"REROUTE_PUBLIC": "1", "RENDER": "true"}.get(public, "https://x.onrender.com"))
    on = {"REROUTE_LOCAL_SLACK": "1", "REROUTE_LOCAL_SLACK_PUBLIC": "1", "REROUTE_LOCAL_SLACK_URL": "https://gemma.example.com"}
    for name, value in on.items():
        monkeypatch.setenv(name, value)
    assert local_slack.enabled()
    for name, value in [("REROUTE_LOCAL_SLACK", "0"), ("REROUTE_LOCAL_SLACK_PUBLIC", ""), ("REROUTE_LOCAL_SLACK_URL", ""),
                        ("REROUTE_LOCAL_SLACK_URL", "http://100.101.102.103:11434"), ("REROUTE_LOCAL_SLACK_KEY", ""),
                        ("REROUTE_LOCAL_SLACK_KEY", "short"), ("REROUTE_LOCAL_SLACK_KEY", "가" * 40), ("CI", "true")]:
        with monkeypatch.context() as m:
            m.setenv(name, value)
            assert not local_slack.enabled(), (name, value)


def test_own_computer_needs_no_key(monkeypatch):
    monkeypatch.setenv("REROUTE_LOCAL_SLACK", "1")
    monkeypatch.delenv("REROUTE_LOCAL_SLACK_KEY")
    assert local_slack.enabled() and "Authorization" not in local_slack._headers()


def _count(monkeypatch):
    calls = []
    connect = local_slack._connect
    monkeypatch.setattr(local_slack, "_connect", lambda timeout: calls.append(timeout) or connect(timeout))
    return calls


@pytest.mark.parametrize("error", [ConnectionRefusedError(), TimeoutError("timed out")])
def test_unreachable_remote_model_rests_instead_of_waiting_every_message(monkeypatch, error):
    monkeypatch.setenv("REROUTE_LOCAL_SLACK_URL", "https://gemma.example.com")
    clock = [1000.0]
    monkeypatch.setattr(local_slack.time, "monotonic", lambda: clock[0])
    _ollama(monkeypatch, error=error)
    calls = _count(monkeypatch)
    assert [local_slack.ask(TEXT, _state(), NOW) for _ in range(3)] == [None] * 3
    assert len(calls) == 1  # 두 번째 메시지부터는 바로 규칙 결과
    clock[0] += local_slack.REST + 1
    _ollama(monkeypatch, _answer())
    assert local_slack.ask(TEXT, _state(), NOW) is not None  # 다시 켜지면 돌아온다


def test_own_computer_is_asked_every_time(monkeypatch):
    _ollama(monkeypatch, error=ConnectionRefusedError())
    calls = _count(monkeypatch)
    for _ in range(3):
        local_slack.ask(TEXT, _state(), NOW)
    assert len(calls) == 3


@pytest.fixture
def gate(monkeypatch):
    """문지기 뒤의 Ollama 자리에 받은 요청을 적어 두는 가짜를 둔다."""
    seen = []

    def ollama(request):
        seen.append((request.url.path, json.loads(request.content), dict(request.headers)))
        return httpx.Response(200, json={"message": {"content": "ok"}})

    monkeypatch.setattr(local_gateway, "_client", lambda: httpx.AsyncClient(
        base_url=local_slack.DEFAULT_URL, transport=httpx.MockTransport(ollama)))
    return TestClient(local_gateway.app), seen


BODY = {"model": local_slack.DEFAULT_MODEL, "messages": [{"role": "user", "content": TEXT}]}
AUTH = {"Authorization": f"Bearer {KEY}"}


@pytest.mark.parametrize("headers", [{}, {"Authorization": "Bearer wrong"}, {"Authorization": KEY}])
@pytest.mark.parametrize("path", ["/api/chat", "/api/generate"])
def test_gateway_refuses_without_the_key(gate, headers, path):
    client, seen = gate
    assert client.post(path, json=BODY, headers=headers).status_code == 401
    assert not seen


def test_gateway_without_a_key_setting_refuses_everything(gate, monkeypatch):
    client, seen = gate
    monkeypatch.setenv("REROUTE_LOCAL_SLACK_KEY", "")
    for value in ("Bearer ", "Bearer None"):
        assert client.post("/api/chat", json=BODY, headers={"Authorization": value}).status_code == 401
    assert not seen


def test_gateway_passes_only_what_judging_needs(gate):
    client, seen = gate
    sent = BODY | {"stream": True, "tools": [1], "options": {"temperature": 0, "num_predict": 99999, "num_ctx": 999999}}
    assert client.post("/api/chat", json=sent, headers=AUTH).json() == {"message": {"content": "ok"}}
    path, payload, headers = seen[0]
    assert path == "/api/chat" and payload == BODY | {
        "stream": False, "options": {"temperature": 0, "num_predict": local_gateway.MAX_TOKENS}}
    assert "authorization" not in headers  # 암호는 문지기에서 끝난다
    client.post("/api/generate", json=BODY | {"prompt": "글 써 줘"}, headers=AUTH)
    assert seen[1][:2] == ("/api/generate", {"model": local_slack.DEFAULT_MODEL, "keep_alive": -1})


def test_gateway_closes_everything_else(gate):
    client, seen = gate
    assert client.post("/api/chat", json=BODY | {"model": "other"}, headers=AUTH).status_code == 403
    assert client.post("/api/chat", content="아님".encode(), headers=AUTH).status_code == 400
    assert client.post("/api/chat", content=b"x" * (local_gateway.MAX_BODY + 1), headers=AUTH).status_code == 413
    for path in ("/api/pull", "/api/delete", "/api/tags", "/docs", "/openapi.json", "/"):
        assert client.post(path, json=BODY, headers=AUTH).status_code == 404
    assert not seen


def test_gateway_says_503_when_ollama_is_off(monkeypatch):
    def off(request):
        raise httpx.ConnectError("off")

    monkeypatch.setattr(local_gateway, "_client", lambda: httpx.AsyncClient(
        base_url=local_slack.DEFAULT_URL, transport=httpx.MockTransport(off)))
    assert TestClient(local_gateway.app).post("/api/chat", json=BODY, headers=AUTH).status_code == 503


def test_judging_request_goes_through_the_gateway_unchanged(gate, monkeypatch):
    """서버가 보내는 진짜 요청이 문지기를 지나도 판정에 쓰는 값(형식·설명·온도)이 그대로다."""
    client, seen = gate
    sent = {}

    def capture(payload):
        sent.update(json.loads(payload))
        assert client.post("/api/chat", content=payload, headers=local_slack._headers()).status_code == 200

    monkeypatch.setattr(local_slack, "_chat", capture)
    local_slack.ask(TEXT, _state(), NOW)
    assert seen[0][1] == sent


def test_gateway_does_not_start_without_a_key(monkeypatch, capsys):
    monkeypatch.setattr("sys.argv", ["local_gateway"])
    monkeypatch.setattr(local_gateway, "load_dotenv", lambda: None)
    monkeypatch.setattr(local_gateway.uvicorn, "run", lambda *a, **kw: pytest.fail("암호 없이 켜지 않는다"))
    monkeypatch.setenv("REROUTE_LOCAL_SLACK_KEY", "short")
    assert local_gateway.main() == 1
    assert "REROUTE_LOCAL_SLACK_KEY" in capsys.readouterr().out
