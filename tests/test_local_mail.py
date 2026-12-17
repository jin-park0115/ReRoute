import json

import pytest
from test_mail_read import ARROW, TIME_CHANGE, notice, reader

from reroute.agent import local_mail


@pytest.mark.parametrize(("quote", "accepted"), [
    ("제주 도착 예정 18:00 → 20:30", True),
    ("제주 도착 예정 18:00 → 23:00", False),
])
def test_local_request_masks_reference_and_checks_quote(monkeypatch, quote, accepted):
    class Connection:
        status = 200

        def __init__(self, host, port, timeout):
            assert (host, port) == ("127.0.0.1", 11434)
            assert timeout > 0

        def request(self, method, path, payload, headers):
            assert (method, path) == ("POST", "/api/chat")
            assert "ZX9Q1A" not in payload
            assert "예약번호: ***" in json.loads(payload)["messages"][1]["content"]

        def getresponse(self):
            return self

        def read(self, _limit):
            return json.dumps({"message": {"content": json.dumps({"kind": "time_change", "quote": quote})}})

        def close(self):
            pass

    monkeypatch.setattr(local_mail, "HTTPConnection", Connection)
    assert bool(local_mail.classify(notice(ARROW))) is accepted
    assert local_mail.classify(notice(ARROW, verified=False)) is None


def test_reader_observes_each_mail_once_without_changing_result():
    read = reader(TIME_CHANGE)
    observed = []
    read.observer = lambda mail, kind: observed.append((mail.record_id, kind))
    mail = notice(ARROW)
    first = read(mail)
    assert read(mail) == first
    assert first[0].kind == "time_change"
    assert observed == [(mail.record_id, "time_change")]


def test_public_server_skips_observation(monkeypatch):
    monkeypatch.setenv("REROUTE_LOCAL_MAIL_SHADOW", "1")
    monkeypatch.setenv("REROUTE_PUBLIC", "1")

    def unexpected(*_args):
        raise AssertionError("local model called on public server")

    monkeypatch.setattr(local_mail, "classify", unexpected)
    local_mail.observe(notice(ARROW), "time_change")
