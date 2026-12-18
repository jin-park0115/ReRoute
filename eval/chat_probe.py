"""Sequential evaluation only. The model factories are patched during each case."""
from unittest.mock import patch

from langchain_core.callbacks import BaseCallbackHandler

from reroute.agent import agent, chat


class _Usage(BaseCallbackHandler):
    def __init__(self, metrics, tier):
        self.metrics = metrics
        self.tier = tier

    def on_llm_error(self, error, **kwargs):
        self.error = error

    def on_chat_model_start(self, serialized, messages, **kwargs):
        self.metrics[self.tier + "_calls"] += len(messages)

    def on_llm_end(self, response, **kwargs):
        prefix = "local_" if self.tier == "local" else ""
        for group in response.generations:
            usage = getattr(group[0].message, "usage_metadata", None)
            if usage:
                for key in ("input_tokens", "output_tokens"):
                    if usage.get(key) is not None:
                        name = prefix + key
                        self.metrics[name] = (self.metrics[name] or 0) + usage[key]


class _RulesFallback:
    def with_structured_output(self, schema):
        return self

    def invoke(self, messages):
        raise chat.CacheMiss()


def run_case(text, state, now, mode):
    """Return reply and LangChain attempt counts. Only upper/auto may spend API credits."""
    if mode not in ("rules", "local", "upper", "auto"):
        raise ValueError(mode)
    metrics = {"local_calls": 0, "upper_calls": 0, "input_tokens": None, "output_tokens": None,
                   "local_input_tokens": None, "local_output_tokens": None}
    if mode == "rules":
        return chat.reply(text, state, None, now), metrics

    local_usage = _Usage(metrics, "local")

    def tracked(model, tier):
        if model is not None:
            model.cache = False
            usage = local_usage if tier == "local" else _Usage(metrics, tier)
            model.callbacks = [*(model.callbacks or []), usage]
        return model

    local_factory, upper_factory = agent.local_model, agent.make_model

    def local():
        model = None if mode == "upper" else local_factory()
        if mode == "local" and model is None:
            raise RuntimeError("LOCAL_MODEL is not configured")
        return tracked(model, "local")

    def upper(requested, ambiguous=False, **limits):
        if mode == "local":
            return _RulesFallback()
        return tracked(upper_factory(requested, ambiguous=mode == "upper" or ambiguous, **limits), "upper")

    chat_factory = agent._chat_model

    def no_retry(name, **kwargs):
        return chat_factory(name, **{**kwargs, "max_retries": 0})

    with (patch.object(agent, "local_model", local), patch.object(agent, "make_model", upper),
          patch.object(agent, "_chat_model", no_retry)):
        out = chat.reply(text, state, "live", now)
        if mode == "local" and hasattr(local_usage, "error"):
            raise RuntimeError("Local model invocation failed") from local_usage.error
        return out, metrics
