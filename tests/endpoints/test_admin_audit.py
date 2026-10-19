"""GET /admin/audit and record_audit."""

from src.constants import ADMIN_ROLE
from src.models.users.user import User
from src.routes import admin as admin_routes


def _h(token):
    return {"Authorization": f"Bearer {token}"}


def _actor(auth_env):
    return auth_env.add_user("admin-sub", [ADMIN_ROLE], name="Ada", email="ada@x.io")


def test_non_admin_gets_403(auth_env):
    _, token = auth_env.add_user("plain-sub", [])
    assert auth_env.client.get("/admin/audit", headers=_h(token)).status_code == 403


def test_admin_gets_filtered_page(auth_env):
    actor, token = _actor(auth_env)
    admin_routes.record_audit(
        actor, "agent.disable", "agent", "a1", "One", "Disabled agent"
    )
    admin_routes.record_audit(
        actor, "agent.enable", "agent", "a2", "Two", "Enabled agent"
    )
    r = auth_env.client.get("/admin/audit", headers=_h(token))
    assert r.status_code == 200
    body = r.json()
    assert body["total"] == 2
    assert [i["action"] for i in body["items"]] == ["agent.enable", "agent.disable"]

    r = auth_env.client.get("/admin/audit?action=agent.disable", headers=_h(token))
    assert r.json()["total"] == 1
    r = auth_env.client.get("/admin/audit?target_id=a2&limit=1", headers=_h(token))
    assert [i["target_id"] for i in r.json()["items"]] == ["a2"]


def test_limit_is_clamped(auth_env):
    actor, token = _actor(auth_env)
    for i in range(3):
        admin_routes.record_audit(actor, "agent.disable", "agent", f"a{i}", None, "s")
    r = auth_env.client.get("/admin/audit?limit=0", headers=_h(token))
    assert r.status_code == 200 and len(r.json()["items"]) == 1
    r = auth_env.client.get("/admin/audit?limit=100000", headers=_h(token))
    assert r.status_code == 200 and len(r.json()["items"]) == 3
    r = auth_env.client.get("/admin/audit?skip=-4", headers=_h(token))
    assert r.status_code == 200 and r.json()["total"] == 3


def test_record_audit_self_action(auth_env):
    actor, _ = _actor(auth_env)
    own = admin_routes.record_audit(actor, "user.disable", "user", actor.id, "Ada", "s")
    other = admin_routes.record_audit(
        actor, "user.disable", "user", "someone", "Bob", "s"
    )
    agent = admin_routes.record_audit(
        actor, "agent.disable", "agent", actor.id, "x", "s"
    )
    forced = admin_routes.record_audit(
        actor, "agent.add_collaborator", "agent", "a1", "x", "s", self_action=True
    )
    failed = admin_routes.record_audit(
        actor, "user.enable", "user", "u", None, "s", outcome="failure"
    )
    assert (own.self_action, other.self_action, agent.self_action) == (
        True,
        False,
        False,
    )
    assert forced.self_action is True
    assert failed.outcome == "failure"
    assert own.actor_id == actor.id and own.actor_email == "ada@x.io"
    assert own.timestamp.tzinfo is not None
    assert isinstance(actor, User)


def test_audit_log_is_append_only(auth_env):
    actor, token = _actor(auth_env)
    entry = admin_routes.record_audit(actor, "agent.disable", "agent", "a1", None, "s")
    for method in ("put", "patch", "delete"):
        for path in ("/admin/audit", f"/admin/audit/{entry.id}"):
            r = getattr(auth_env.client, method)(path, headers=_h(token))
            assert r.status_code in (404, 405)
    assert auth_env.client.get("/admin/audit", headers=_h(token)).json()["total"] == 1
