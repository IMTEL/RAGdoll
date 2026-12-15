"""A provider rejecting an API key never answers 401/403.

401 and 403 mean "not logged in" / "not allowed", and RAGdollConfig logs the user out on
any 401. A provider (OpenAI, Gemini, IDUN) refusing a key is a different problem:
listing models answers 400 with the provider's message, chat answers 502.
"""

import pytest

from src.models.errors.embedding_error import EmbeddingAPIError
from src.models.errors.llm_error import LLMAPIError
from src.models.users.api_key import UserAPIKey
from src.routes import chat as chat_routes
from src.routes import providers as provider_routes
from src.utils.provider_errors import provider_error_status
from tests.endpoints.conftest import sample_agent


def _h(token):
    return {"Authorization": f"Bearer {token}"}


def _llm_error(status_code):
    return LLMAPIError(
        "openai", "*", "authentication", "Incorrect API key", status_code
    )


def _raise(error):
    def fail(*_args, **_kwargs):
        raise error

    return fail


@pytest.mark.parametrize(
    ("status", "key_from", "expected"),
    [
        (401, "caller", 400),
        (403, "caller", 400),
        (401, "agent", 502),
        (403, "agent", 502),
        (402, "caller", 402),
        (429, "agent", 429),
        (404, "caller", 404),
        (500, "agent", 500),
    ],
)
def test_provider_error_status(status, key_from, expected):
    assert provider_error_status(status, key_from=key_from) == expected


@pytest.mark.parametrize("provider_status", [401, 403])
def test_rejected_key_when_listing_models_is_400_and_keeps_the_user_logged_in(
    auth_env, monkeypatch, provider_status
):
    _, token = auth_env.add_user("user-sub")
    monkeypatch.setattr(
        provider_routes, "list_llm_models", _raise(_llm_error(provider_status))
    )

    response = auth_env.client.post(
        "/get_models",
        json={"provider": "openai", "api_key": "sk-wrong"},
        headers=_h(token),
    )

    assert response.status_code == 400, response.text
    assert "Authentication failed for openai" in response.json()["detail"]
    # The user's own login still works.
    assert auth_env.client.get("/providers", headers=_h(token)).status_code == 200


def test_rate_limit_when_listing_models_stays_429(auth_env, monkeypatch):
    _, token = auth_env.add_user("user-sub")
    monkeypatch.setattr(provider_routes, "list_llm_models", _raise(_llm_error(429)))

    response = auth_env.client.post(
        "/get_models",
        json={"provider": "openai", "api_key": "sk-limited"},
        headers=_h(token),
    )

    assert response.status_code == 429


def test_rejected_stored_key_when_listing_models_is_400(auth_env, monkeypatch):
    key = UserAPIKey(
        label="IDUN",
        provider="idun",
        usage="llm",
        key_encrypted="encrypted",
        redacted_key="sk-...abcd",
    )
    _, token = auth_env.add_user("user-sub", api_keys=[key])
    monkeypatch.setattr(provider_routes, "decrypt_value", lambda _value: "sk-idun")
    monkeypatch.setattr(provider_routes, "list_llm_models", _raise(_llm_error(401)))

    response = auth_env.client.get(f"/models/llm/{key.id}", headers=_h(token))

    assert response.status_code == 400, response.text


@pytest.mark.parametrize(
    "original_error",
    [
        "Error code: 401 - Incorrect API key provided",
        "403 Forbidden: permission denied",
        "unauthorized",
    ],
)
def test_rejected_key_when_listing_embedding_models_is_400(
    auth_env, monkeypatch, original_error
):
    _, token = auth_env.add_user("user-sub")
    monkeypatch.setattr(
        provider_routes,
        "list_embedding_models",
        _raise(EmbeddingAPIError("openai", "*", original_error)),
    )

    response = auth_env.client.post(
        "/get_embedding_models",
        json={"provider": "openai", "api_key": "sk-wrong"},
        headers=_h(token),
    )

    assert response.status_code == 400, response.text


def test_embedding_rate_limit_stays_429(auth_env, monkeypatch):
    _, token = auth_env.add_user("user-sub")
    monkeypatch.setattr(
        provider_routes,
        "list_embedding_models",
        _raise(EmbeddingAPIError("openai", "*", "Rate limit reached")),
    )

    response = auth_env.client.post(
        "/get_embedding_models",
        json={"provider": "openai", "api_key": "sk-busy"},
        headers=_h(token),
    )

    assert response.status_code == 429


@pytest.mark.parametrize(
    "error",
    [
        _llm_error(401),
        _llm_error(403),
        EmbeddingAPIError("openai", "text-embedding-3-small", "401 Unauthorized"),
    ],
)
def test_agent_key_rejected_during_chat_is_502(auth_env, monkeypatch, error):
    agent = auth_env.agent_dao.add_agent(sample_agent("Shop"))
    _, owner_token = auth_env.add_user("owner-sub", owned_agents=[agent.id])
    monkeypatch.setattr(chat_routes, "assemble_prompt_with_agent", _raise(error))

    response = auth_env.client.post(
        "/api/chat/ask",
        json={"agent_id": agent.id, "chat_log": [], "include_progress": False},
        headers=_h(owner_token),
    )

    assert response.status_code == 502, response.text
    assert response.json()["detail"]


def test_deleting_another_agents_document_is_404_not_401(auth_env, monkeypatch):
    from types import SimpleNamespace

    from src.routes import upload as upload_routes
    from src.utils import path_dependencies

    mine = auth_env.agent_dao.add_agent(sample_agent("Mine"))
    theirs = auth_env.agent_dao.add_agent(sample_agent("Theirs"))
    _, token = auth_env.add_user("owner-sub", owned_agents=[mine.id])
    documents = SimpleNamespace(
        get_by_id=lambda _id: SimpleNamespace(agent_id=theirs.id),
        delete=lambda _id: pytest.fail("must not delete another agent's document"),
    )
    monkeypatch.setattr(upload_routes, "agent_dao", auth_env.agent_dao)
    monkeypatch.setattr(upload_routes, "auth_service", path_dependencies.auth_service)
    monkeypatch.setattr(upload_routes, "get_document_dao", lambda: documents)

    response = auth_env.client.delete(
        "/documents/",
        params={"document_id": "their-doc", "agent_id": mine.id},
        headers=_h(token),
    )

    assert response.status_code == 404, response.text
