"""A model that does not answer gives a clear 504, once, instead of a long wait and a vague error.

On 2026-12-15 an IDUN model accepted requests and never answered. RAGdoll reported it as a
generic generation failure (503), the OpenAI SDK would have retried the whole timeout twice,
and the proxy in front gave up first with an empty 504.
"""

from unittest.mock import MagicMock

import httpx
import pytest
import requests
from openai import APITimeoutError

from src import llm as llm_module
from src.config import Config
from src.models.errors import LLMGenerationError, LLMTimeoutError
from src.routes import chat as chat_routes
from tests.endpoints.conftest import sample_agent


def test_idun_timeout_is_llm_timeout_error(monkeypatch):
    def post(*_args, **_kwargs):
        raise requests.ReadTimeout("Read timed out. (read timeout=60)")

    monkeypatch.setattr(llm_module.requests, "post", post)

    with pytest.raises(LLMTimeoutError) as raised:
        llm_module.IdunLLM(model="Inferact/GLM-5.3", api_key="k").generate("prompt")

    error = raised.value
    assert error.status_code == 504
    assert "Inferact/GLM-5.3" in str(error)
    assert f"{Config().LLM_TIMEOUT_SECONDS:g} seconds" in str(error)
    # Still a generation error, so existing handlers keep catching it.
    assert isinstance(error, LLMGenerationError)


def test_idun_other_network_errors_stay_generation_errors(monkeypatch):
    def post(*_args, **_kwargs):
        raise requests.ConnectionError("connection refused")

    monkeypatch.setattr(llm_module.requests, "post", post)

    with pytest.raises(LLMGenerationError) as raised:
        llm_module.IdunLLM(api_key="k").generate("prompt")

    assert not isinstance(raised.value, LLMTimeoutError)
    assert raised.value.status_code == 503


def test_openai_client_does_not_retry(monkeypatch):
    factory = MagicMock()
    monkeypatch.setattr(llm_module, "OpenAI", factory)

    llm_module.OpenAILLM(api_key="k")

    assert factory.call_args.kwargs["max_retries"] == 0


def test_openai_timeout_is_llm_timeout_error(monkeypatch):
    client = MagicMock()
    client.chat.completions.create.side_effect = APITimeoutError(
        request=httpx.Request("POST", "https://api.openai.com/v1/chat/completions")
    )
    monkeypatch.setattr(llm_module, "OpenAI", MagicMock(return_value=client))

    with pytest.raises(LLMTimeoutError) as raised:
        llm_module.OpenAILLM(model="gpt-4o-mini", api_key="k").generate("prompt")

    assert raised.value.status_code == 504
    assert "gpt-4o-mini" in str(raised.value)


def test_chat_answers_504_with_the_message(auth_env, monkeypatch):
    agent = auth_env.agent_dao.add_agent(sample_agent("Shop"))
    _, token = auth_env.add_user("owner-sub", owned_agents=[agent.id])

    def slow(*_args, **_kwargs):
        raise LLMTimeoutError("idun", "Inferact/GLM-5.3", 60)

    monkeypatch.setattr(chat_routes, "assemble_prompt_with_agent", slow)

    response = auth_env.client.post(
        "/api/chat/ask",
        json={"agent_id": agent.id, "chat_log": [], "include_progress": False},
        headers={"Authorization": f"Bearer {token}"},
    )

    assert response.status_code == 504, response.text
    assert "did not answer within 60 seconds" in response.json()["detail"]
