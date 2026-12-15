"""KeycloakAuthProvider's startup call to Keycloak fails instead of hanging."""

import socket
import time

import pytest
import requests

from src.auth.auth_provider import keycloak_auth_provider
from src.auth.auth_provider.keycloak_auth_provider import KeycloakAuthProvider
from tests.mocks.mock_user_dao import MockUserDao


def test_silent_keycloak_fails_within_the_timeout(monkeypatch):
    # A server that accepts connections but never answers, like a stuck Keycloak.
    silent = socket.socket()
    silent.bind(("127.0.0.1", 0))
    silent.listen(1)
    port = silent.getsockname()[1]
    monkeypatch.setattr(keycloak_auth_provider, "OIDC_CONFIG_TIMEOUT_SECONDS", 0.5)
    try:
        started = time.monotonic()
        with pytest.raises(requests.Timeout):
            KeycloakAuthProvider(
                f"http://127.0.0.1:{port}/realms/ragdoll",
                None,
                "ragdoll-config",
                user_db=MockUserDao(),
            )
        assert time.monotonic() - started < 5
    finally:
        silent.close()


def test_error_answer_fails_with_the_http_error(monkeypatch):
    class NotFound:
        def raise_for_status(self):
            raise requests.HTTPError("404 Not Found")

    monkeypatch.setattr(
        keycloak_auth_provider.requests, "get", lambda *a, **k: NotFound()
    )

    with pytest.raises(requests.HTTPError):
        KeycloakAuthProvider(
            "http://keycloak.invalid/realms/ragdoll",
            None,
            "ragdoll-config",
            user_db=MockUserDao(),
        )
