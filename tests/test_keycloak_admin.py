"""KeycloakAdminClient: token request, user update and role members (mocked HTTP)."""

import pytest
import requests

from src.auth import keycloak_admin
from src.auth.keycloak_admin import KeycloakAdminClient, KeycloakAdminError
from src.config import Config


BASE = "http://keycloak:8080"


class _Response:
    def __init__(self, status_code: int, body=None):
        self.status_code = status_code
        self._body = body

    def json(self):
        return self._body


class _FakeHttp:
    """Records calls and answers them from queued responses or exceptions."""

    def __init__(self, monkeypatch):
        self.calls: list[tuple[str, str, dict]] = []
        self.token = _Response(200, {"access_token": "tok-123"})
        self.put_response: _Response | Exception = _Response(204)
        self.get_responses: list[_Response | Exception] = []
        monkeypatch.setattr(keycloak_admin.requests, "post", self._post)
        monkeypatch.setattr(keycloak_admin.requests, "put", self._put)
        monkeypatch.setattr(keycloak_admin.requests, "get", self._get)

    @staticmethod
    def _answer(response):
        if isinstance(response, Exception):
            raise response
        return response

    def _post(self, url, **kwargs):
        self.calls.append(("POST", url, kwargs))
        return self._answer(self.token)

    def _put(self, url, **kwargs):
        self.calls.append(("PUT", url, kwargs))
        return self._answer(self.put_response)

    def _get(self, url, **kwargs):
        self.calls.append(("GET", url, kwargs))
        return self._answer(self.get_responses.pop(0))


@pytest.fixture
def http(monkeypatch):
    return _FakeHttp(monkeypatch)


def _client() -> KeycloakAdminClient:
    return KeycloakAdminClient(
        base_url=BASE + "/",
        realm="ragdoll",
        client_id="ragdoll-admin-api",
        client_secret="s3cret",
        timeout=7,
    )


def test_set_user_enabled_gets_token_then_puts_enabled_flag(http):
    _client().set_user_enabled("kc-user-1", False)

    (m1, url1, kw1), (m2, url2, kw2) = http.calls
    assert m1 == "POST"
    assert url1 == f"{BASE}/realms/ragdoll/protocol/openid-connect/token"
    assert kw1["data"] == {
        "grant_type": "client_credentials",
        "client_id": "ragdoll-admin-api",
        "client_secret": "s3cret",
    }
    assert kw1["timeout"] == 7
    assert m2 == "PUT"
    assert url2 == f"{BASE}/admin/realms/ragdoll/users/kc-user-1"
    assert kw2["json"] == {"enabled": False}
    assert kw2["headers"]["Authorization"] == "Bearer tok-123"
    assert kw2["timeout"] == 7


def test_set_user_enabled_true(http):
    _client().set_user_enabled("kc-user-1", True)
    assert http.calls[1][2]["json"] == {"enabled": True}


def test_timeout_raises_keycloak_admin_error(http):
    http.put_response = requests.Timeout("slow")
    with pytest.raises(KeycloakAdminError) as err:
        _client().set_user_enabled("kc-user-1", False)
    assert "time" in err.value.message.lower()


def test_token_timeout_raises_keycloak_admin_error(http):
    http.token = requests.Timeout("slow")
    with pytest.raises(KeycloakAdminError):
        _client().set_user_enabled("kc-user-1", False)
    assert [c[0] for c in http.calls] == ["POST"]


def test_unreachable_raises_keycloak_admin_error(http):
    http.token = requests.ConnectionError("refused")
    with pytest.raises(KeycloakAdminError) as err:
        _client().set_user_enabled("kc-user-1", False)
    assert "reach" in err.value.message.lower()


def test_user_not_found_raises_keycloak_admin_error(http):
    http.put_response = _Response(404, {"error": "User not found"})
    with pytest.raises(KeycloakAdminError) as err:
        _client().set_user_enabled("kc-user-1", False)
    assert "not found" in err.value.message.lower()


def test_http_error_raises_keycloak_admin_error(http):
    http.put_response = _Response(403, {"error": "forbidden"})
    with pytest.raises(KeycloakAdminError) as err:
        _client().set_user_enabled("kc-user-1", False)
    assert "403" in err.value.message


def test_rejected_credentials_raise_without_leaking_secret(http):
    http.token = _Response(401, {"error": "unauthorized_client"})
    with pytest.raises(KeycloakAdminError) as err:
        _client().set_user_enabled("kc-user-1", False)
    assert "s3cret" not in err.value.message
    assert [c[0] for c in http.calls] == ["POST"]


def test_token_response_without_access_token_raises(http):
    http.token = _Response(200, {"nope": 1})
    with pytest.raises(KeycloakAdminError):
        _client().set_user_enabled("kc-user-1", False)


def test_list_role_members_pages_through_users(http):
    first_page = [{"id": f"u{i}", "username": f"n{i}"} for i in range(100)]
    http.get_responses = [_Response(200, first_page), _Response(200, [{"id": "u100"}])]

    ids = _client().list_role_members("ragdoll-admin")

    assert ids == [f"u{i}" for i in range(101)]
    gets = [c for c in http.calls if c[0] == "GET"]
    assert gets[0][1] == f"{BASE}/admin/realms/ragdoll/roles/ragdoll-admin/users"
    assert gets[0][2]["params"] == {"first": 0, "max": 100}
    assert gets[1][2]["params"] == {"first": 100, "max": 100}
    assert gets[0][2]["headers"]["Authorization"] == "Bearer tok-123"


def test_list_role_members_error_raises(http):
    http.get_responses = [requests.Timeout("slow")]
    with pytest.raises(KeycloakAdminError):
        _client().list_role_members("ragdoll-admin")


def test_get_client_is_none_without_credentials(monkeypatch):
    config = Config()
    monkeypatch.setattr(config, "KEYCLOAK_ADMIN_CLIENT_ID", "")
    monkeypatch.setattr(config, "KEYCLOAK_ADMIN_CLIENT_SECRET", "x")
    assert keycloak_admin.get_keycloak_admin_client() is None
    monkeypatch.setattr(config, "KEYCLOAK_ADMIN_CLIENT_ID", "ragdoll-admin-api")
    monkeypatch.setattr(config, "KEYCLOAK_ADMIN_CLIENT_SECRET", "")
    assert keycloak_admin.get_keycloak_admin_client() is None


def test_get_client_uses_config(monkeypatch):
    config = Config()
    monkeypatch.setattr(config, "KEYCLOAK_ADMIN_CLIENT_ID", "ragdoll-admin-api")
    monkeypatch.setattr(config, "KEYCLOAK_ADMIN_CLIENT_SECRET", "sec")
    monkeypatch.setattr(config, "KEYCLOAK_ADMIN_BASE_URL", "http://kc:8080")
    monkeypatch.setattr(config, "KEYCLOAK_REALM", "ragdoll")
    monkeypatch.setattr(config, "KEYCLOAK_ADMIN_TIMEOUT_SECONDS", 3.0)
    client = keycloak_admin.get_keycloak_admin_client()
    assert client is not None
    assert client.base_url == "http://kc:8080"
    assert client.realm == "ragdoll"
    assert client.client_id == "ragdoll-admin-api"
    assert client.timeout == 3.0


def test_config_defaults(monkeypatch):
    for name in (
        "KEYCLOAK_ADMIN_CLIENT_ID",
        "KEYCLOAK_ADMIN_CLIENT_SECRET",
        "KEYCLOAK_ADMIN_BASE_URL",
        "KEYCLOAK_ADMIN_TIMEOUT_SECONDS",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("KEYCLOAK_BASE_URL", "http://keycloak:8080/")
    Config._delete_instance__()
    try:
        config = Config()
        assert config.KEYCLOAK_ADMIN_CLIENT_ID == ""
        assert config.KEYCLOAK_ADMIN_CLIENT_SECRET == ""
        assert config.KEYCLOAK_ADMIN_BASE_URL == "http://keycloak:8080"
        assert config.KEYCLOAK_ADMIN_TIMEOUT_SECONDS == 10.0
    finally:
        Config._delete_instance__()
