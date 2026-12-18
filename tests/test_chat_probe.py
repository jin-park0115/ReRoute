from unittest.mock import Mock

import pytest
from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage

from eval.chat_probe import run_case
from eval.chat_routing import NOW
from reroute.agent import agent, chat
from reroute.tools.loader import load_trip_state


class Fake(GenericFakeChatModel):
    def with_structured_output(self, schema, **kwargs):
        return self


@pytest.mark.parametrize("mode,local,upper", [
    ("rules", 0, 0), ("upper", 0, 1), ("auto", 1, 1),
])
def test_attempts(monkeypatch, mode, local, upper):
    local_factory = Mock(side_effect=lambda: Fake(messages=iter([])))
    msg = AIMessage(content="", usage_metadata={"input_tokens": 4, "output_tokens": 2, "total_tokens": 6})
    upper_factory = Mock(return_value=Fake(messages=iter([msg])))
    monkeypatch.setattr(agent, "local_model", local_factory)
    monkeypatch.setattr(agent, "make_model", upper_factory)
    out, metrics = run_case("저녁 걸로 갈 수 있어?", load_trip_state("S1"), NOW, mode)
    assert out["by"] == "rules"
    assert metrics == {"local_calls": local, "upper_calls": upper, "input_tokens": 4 if upper else None,
                           "output_tokens": 2 if upper else None, "local_input_tokens": None, "local_output_tokens": None}
    assert upper_factory.call_count == upper
    if upper:
        upper_factory.assert_called_once_with("live", ambiguous=True, timeout=chat.CHAT_TIMEOUT, max_retries=0)
    if not local:
        local_factory.assert_not_called()
    assert agent.make_model is upper_factory

@pytest.mark.parametrize("available", [False, True])
def test_unavailable_local_never_escalates(monkeypatch, available):
    upper = Mock()
    monkeypatch.setattr(agent, "make_model", upper)
    monkeypatch.setattr(agent, "local_model", lambda: Fake(messages=iter([])) if available else None)
    with pytest.raises(RuntimeError, match="Local model|LOCAL_MODEL"):
        run_case("저녁 걸로 갈 수 있어?", load_trip_state("S1"), NOW, "local")
    upper.assert_not_called()
